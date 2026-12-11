"""tarkov.dev 数据访问层。

职责划分与原版 stash 的对应关系：
  - `modules/json-api.mjs`  + `commands/status.mjs`  -> `get_status()`
  - `commands/player.mjs`                            -> `get_profile()` / `build_render_url()`
  - `modules/game-data.mjs` 的 playerLevels/achievements -> `get_level_table()` / `get_achievement_names()`

与原版的差异（都是刻意的）：
  1. 不下载 67MB 的玩家昵称索引 —— 按角色 ID 查询不需要它。
  2. 等级表不再每次从 17MB 的 items 端点现取，而是抽出来落盘缓存。
  3. 立绘 URL 不再受原版硬编码的 2048 字符上限限制。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from .eftforge import MODES as EFTFORGE_MODES

import httpx

logger = logging.getLogger("nonebot_plugin_efthelper")

JSON_API = "https://json.tarkov.dev"
PLAYERS_API = "https://players.tarkov.dev"
IMAGEMAGIC = "https://imagemagic.tarkov.dev"


@dataclass(frozen=True)
class GameMode:
    """一个游戏模式。

    注意两个 API 的目录命名规则**不一样**，这是原版 player.mjs:62-65 里的隐藏细节：

        json.tarkov.dev    -> /regular/...   /pve/...   /pvp-season/...
        players.tarkov.dev -> /profile/...   /pve/...   /pvp-season/...

    正式服（regular）在 json.tarkov.dev 上叫 regular，
    但在 players.tarkov.dev 上叫 profile。搞错就会一直 404。
    """

    key: str
    json_folder: str
    players_folder: str
    label: str


_PVP = GameMode("regular", "regular", "profile", "PvP")
_PVE = GameMode("pve", "pve", "pve", "PvE")
_PVP_SEASON = GameMode("pvp-season", "pvp-season", "pvp-season", "PvP 赛季")

# 用户输入 -> GameMode
MODE_ALIASES: Dict[str, GameMode] = {
    "pvp": _PVP,
    "regular": _PVP,
    "pve": _PVE,
    "pvps": _PVP_SEASON,
    "pvp-season": _PVP_SEASON,
}

# 展示用，按顺序列出所有模式
ALL_MODES: List[GameMode] = [_PVP, _PVE, _PVP_SEASON]

# stash commands/status.mjs 里的状态码表，索引即 status 字段
STATUS_LABELS = ["🟢 正常", "🔄 更新中", "🟡 不稳定", "🔴 宕机"]

# player.mjs:96-111 的装备过滤规则
_SKIP_SLOTS = {
    "FirstPrimaryWeapon",
    "SecondPrimaryWeapon",
    "Holster",
    "Scabbard",
    "Pockets",
    "SecuredContainer",
    "ArmBand",
}
_ARMOR_SLOT_PATTERNS = [
    re.compile(r"_plate$"),
    re.compile(r"^[Ss]oft_armor_"),
    re.compile(r"^Collar$"),
    re.compile(r"^Groin$"),
    re.compile(r"^[Hh]elmet_"),
]
_SKIP_PROPS = {"Repairable", "Sight", "StackObjectsCount"}


class TarkovError(Exception):
    """数据获取失败。message 可以直接展示给用户。"""


def resolve_mode(text: str) -> Optional[GameMode]:
    """把用户输入的模式别名解析成 GameMode。无法识别返回 None。"""
    return MODE_ALIASES.get(text.strip().lower())


_CIRCLE_PLACEABLE: Optional[frozenset] = None


def circle_placeable_tpls() -> frozenset:
    """能放进仪式圈的物品 tpl 白名单（包内数据）。

    来源：SPT 4.1.2 构建包的 SPT_Data/database/templates/items.json。
    仪式圈用的隐藏容器 CircleOfCultists_Stash_1（tpl 66740c3739b9da6ce402ee65）
    的网格过滤器给了 1038 条白名单，按父链继承展开后覆盖 4046 个物品模板，
    再映射到 tarkov.dev 得到 3515 个 tpl。

    采用**白名单**而不是黑名单：SPT 数据里没有的新物品（补丁后新增）一律按
    不可放入处理，宁可少推荐也不能推荐放不进去的。
    校验：TerraGroup 集团公寓钥匙 / Cardinal 公寓钥匙 → 不可放入（实测一致），
    宿舍118房间钥匙 / 工厂紧急出口钥匙 → 可放入。
    """
    global _CIRCLE_PLACEABLE
    if _CIRCLE_PLACEABLE is not None:
        return _CIRCLE_PLACEABLE
    path = Path(__file__).parent / "data" / "circle_placeable.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        _CIRCLE_PLACEABLE = frozenset(data.get("placeable") or [])
    except Exception as exc:  # noqa: BLE001 - 数据缺失就不做额外过滤
        logger.warning("仪式圈可放入物品表读取失败，跳过该过滤：%s", exc)
        _CIRCLE_PLACEABLE = frozenset()
    return _CIRCLE_PLACEABLE


def _flea_estimate(item: Dict[str, Any]) -> int:
    """买入单价的估计：直接采用 24 小时成交均价。

    为什么是均价而非最低价（2026-11-28 用 5 个游戏内样本拟合的结论）：
      · 最低价常是「已被抢掉」的幽灵挂单，按它估会系统性偏低
        （如 TerraGroup 公寓钥匙 low24 28,999 / 实际 60,000）；
      · 高价对倒会污染 high24h 与部分成交，所以也不用最高价；
      · 以 avg24h 为基准时，5 个样本的几何平均比值是 0.993，即基本无系统偏差。

    拟合对比（剔除 20 万以上的贵物，因为它们实际不会被拿去献祭）：
      SJ9        avg 40,462  实际 40,000   +1.2%
      公寓钥匙    avg 59,166  实际 60,000   -1.4%
      棘轮扳手    avg 64,320  实际 60,000   +7.2%
      平均绝对误差 3.3%——已经落在数据本身的噪声范围内（±10% 上下波动）。

    件数带来的「越买越贵」由 circle 的 price_step 处理，不在这里重复。
    """
    avg = int(item.get("avg24hPrice") or 0)
    if avg > 0:
        return avg
    last = int(item.get("lastLowPrice") or 0)
    if last > 0:
        return last
    return int(item.get("low24hPrice") or 0)


class TarkovClient:
    """带磁盘缓存的异步数据客户端。整个进程共用一个实例。"""

    def __init__(
        self,
        cache_dir: Path,
        *,
        cache_ttl: int = 7 * 24 * 3600,
        connect_timeout: float = 10.0,
        read_timeout: float = 90.0,
        render_timeout: float = 35.0,
        max_retries: int = 3,
        max_render_url: int = 8000,
        interactive_timeout: float = 25.0,
        static_timeout: float = 150.0,
        interactive_retries: int = 2,
        render_retries: int = 1,
        profile_cache_ttl: int = 3600,
        profile_stale_ok: bool = True,
        circle_ttl: int = 6 * 3600,
        circle_exclude_types: str = "keys",
        eftforge_base: str = "https://www.eftforge.com",
        eftforge_key: str = "",
        eftforge_ttl: int = 600,
        eftforge_timeout: float = 20.0,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_ttl = cache_ttl
        self.max_retries = max_retries
        self.max_render_url = max_render_url

        self._client = httpx.AsyncClient(
            follow_redirects=True,
            headers={"user-agent": "nonebot-plugin-efthelper"},
            timeout=httpx.Timeout(
                read_timeout, connect=connect_timeout, write=30.0, pool=10.0
            ),
        )
        self._render_timeout = render_timeout
        self._interactive_timeout = interactive_timeout
        self._static_timeout = static_timeout
        self._interactive_retries = interactive_retries
        self._render_retries = render_retries
        self.profile_cache_ttl = profile_cache_ttl
        self.profile_stale_ok = profile_stale_ok
        # 邪教圈用的物品行情缓存（体积大、价格按天变，单独一个 TTL）
        self.circle_ttl = circle_ttl
        # 仪式圈放不进去的物品类别（实测钥匙不行），逗号分隔
        self.circle_exclude_types = {
            t.strip() for t in (circle_exclude_types or "").split(",") if t.strip()
        }
        # eftforge：第三方玩家档案源，失败要能快速回退
        self.eftforge_base = eftforge_base.rstrip("/")
        self.eftforge_key = eftforge_key
        self.eftforge_ttl = eftforge_ttl
        self.eftforge_timeout = eftforge_timeout
        # 同一份静态数据避免并发重复下载
        self._locks: Dict[str, asyncio.Lock] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------------ 底层

    def _lock(self, key: str) -> asyncio.Lock:
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    async def _get(
        self,
        url: str,
        *,
        expect_json: bool = True,
        timeout: Optional[float] = None,
        retries: Optional[int] = None,
    ) -> Any:
        """带重试的 GET。tarkov.dev 的 CDN 会偶发抽风，重试是必要的。

        `retries` 单独可调：交互类请求要压小，否则上游挂起时
        用户会等「超时 × 重试次数」那么久。
        """
        attempts = retries if retries is not None else self.max_retries
        last: Optional[Exception] = None
        for attempt in range(1, attempts + 1):
            try:
                resp = await self._client.get(
                    url, timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT
                )
                resp.raise_for_status()
                return resp.json() if expect_json else resp.content
            except Exception as exc:  # noqa: BLE001 - 统一重试
                last = exc
                if attempt < attempts:
                    wait = 1.5 * attempt
                    logger.warning(
                        "请求失败(%s/%s) %s: %s，%.1fs 后重试",
                        attempt,
                        attempts,
                        url[:120],
                        exc,
                        wait,
                    )
                    await asyncio.sleep(wait)
        raise TarkovError(f"请求 {url[:120]} 失败：{last}") from last

    def _cache_path(self, name: str) -> Path:
        return self.cache_dir / name

    def _cache_fresh(self, path: Path, ttl: Optional[int] = None) -> bool:
        if not path.exists():
            return False
        ttl = self.cache_ttl if ttl is None else ttl
        if ttl <= 0:
            return True
        return (time.time() - path.stat().st_mtime) < ttl

    def _read_json(self, path: Path) -> Any:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)

    def _write_json(self, path: Path, data: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        tmp.replace(path)

    # ------------------------------------------------------------- status

    async def get_status(self) -> Dict[str, Any]:
        """EFT 服务器状态。对应 commands/status.mjs。"""
        payload = await self._get(
            f"{JSON_API}/status",
            timeout=self._interactive_timeout,
            retries=self._interactive_retries,
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise TarkovError("状态接口返回了意外的数据格式")
        return data

    # ------------------------------------------------------- 静态数据缓存

    async def get_level_table(self, json_folder: str) -> List[Dict[str, Any]]:
        """等级经验表（79 条）。

        原版每次都从 17MB 的 items 端点里取（game-data.mjs:565），
        这里抽出来落盘，避免每次查询都下 17MB。

        等级经验曲线是游戏全局常量，与模式无关，所以只缓存一份。
        """
        path = self._cache_path("playerlevels.json")
        async with self._lock("levels"):
            if self._cache_fresh(path):
                try:
                    table = self._read_json(path)
                    if table:
                        return table
                except Exception:  # noqa: BLE001 - 缓存损坏就重新拉
                    logger.warning("等级表缓存损坏，重新获取")

            logger.info("首次获取等级经验表：需要下载 %s/items（约 17MB）", json_folder)
            payload = await self._get(
                f"{JSON_API}/{json_folder}/items", timeout=self._static_timeout
            )
            table = (payload.get("data") or {}).get("playerLevels")
            if not table:
                raise TarkovError("items 端点里没有 playerLevels")
            self._write_json(path, table)
            logger.info("等级经验表已缓存（%d 条）", len(table))
            return table

    async def get_achievement_names(self, json_folder: str) -> Dict[str, str]:
        """成就 id -> 名称。

        坑：tasks 端点里成就的 `name` 字段是翻译占位符
        （形如 "65141c80ec10ff011f17cc3e name"），
        真实名字要用 tasks_en 这个 locale 文件查表翻译。
        这也是原版 getAchievements() 里 jsonApi.translate 干的事。
        """
        path = self._cache_path(f"achievements_{json_folder}.json")
        async with self._lock(f"ach_{json_folder}"):
            if self._cache_fresh(path):
                try:
                    names = self._read_json(path)
                    if names:
                        return names
                except Exception:  # noqa: BLE001
                    logger.warning("成就表缓存损坏，重新获取")

            logger.info("获取成就名称表：%s/tasks + %s/tasks_en", json_folder, json_folder)
            tasks, locale = await asyncio.gather(
                self._get(f"{JSON_API}/{json_folder}/tasks", timeout=self._static_timeout),
                self._get(
                    f"{JSON_API}/{json_folder}/tasks_en",
                    timeout=self._interactive_timeout,
                ),
            )
            raw = (tasks.get("data") or {}).get("achievements") or {}
            loc = locale.get("data") or {}
            names: Dict[str, str] = {}
            for ach_id, ach in raw.items():
                key = (ach or {}).get("name") or ach_id
                names[ach_id] = loc.get(key) or (ach or {}).get("normalizedName") or ach_id
            self._write_json(path, names)
            logger.info("成就名称表已缓存（%d 条）", len(names))
            return names

    # ------------------------------------------------------------ eftforge

    async def get_eftforge_profile(
        self, json_folder: str, account_id: int
    ) -> Optional[Dict[str, Any]]:
        """eftforge Atlas 的玩家档案（原始响应）。

        一律失败返回 None：它是第三方服务，不能成为单点故障，
        调用方拿到 None 就回去走 tarkov.dev。
        """
        mode = EFTFORGE_MODES.get(json_folder)
        if not mode:
            return None

        path = self._cache_path(f"eftforge_{mode}_{account_id}.json")
        if self._cache_fresh(path, self.eftforge_ttl):
            cached = self._read_json_safe(path)
            if isinstance(cached, dict) and cached.get("nickname"):
                return cached

        headers = {"X-Atlas-Key": self.eftforge_key} if self.eftforge_key else None
        try:
            resp = await self._client.get(
                f"{self.eftforge_base}/atlas/api/lookup",
                params={"accountId": account_id, "mode": mode},
                headers=headers,
                timeout=self.eftforge_timeout,
            )
            if resp.status_code == 404:
                logger.info("eftforge 查无此号 aid=%s mode=%s", account_id, mode)
                return None
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 - 第三方，失败就回退
            logger.warning("eftforge 查询失败 aid=%s mode=%s：%s", account_id, mode, exc)
            return None

        if not isinstance(data, dict) or not data.get("nickname"):
            logger.warning("eftforge 返回了意外的数据 aid=%s mode=%s", account_id, mode)
            return None
        self._write_json(path, data)
        logger.info("eftforge 命中 %s（%s）", data.get("nickname"), mode)
        return data

    async def fetch_eftforge_art(self, path: Optional[str]) -> Optional[bytes]:
        """下载 eftforge 的立绘（character.full）。拿不到返回 None。"""
        if not path:
            return None
        url = path if path.startswith("http") else f"{self.eftforge_base}{path}"
        try:
            resp = await self._client.get(url, timeout=self._render_timeout)
            resp.raise_for_status()
            return resp.content
        except Exception as exc:  # noqa: BLE001 - 图只是锦上添花
            logger.warning("eftforge 立绘下载失败：%s", exc)
            return None

    # -------------------------------------------------------- 邪教圈献祭

    async def get_circle_items(self, json_folder: str) -> Dict[str, Any]:
        """邪教圈计算用的精简物品表 + 中文名。

        items 端点有 17MB，这里只保留计算需要的字段落盘，
        再取 items_zh 把 i18n 占位名换成中文，避免每次查询都下大文件。

        可购性口径：**跳蚤市场有价格即可购**，不做额外白名单。
        另加一道下限：跳蚤价 < 100 的视为无市场（tarkov.dev 对没有挂单的
        物品会写 1），否则会推荐出一堆 1₽ 的假货。
        """
        # v2：价格口径从「24h 最低」换成鲁棒值，旧缓存直接作废
        path = self._cache_path(f"circle_items_v8_{json_folder}.json")
        async with self._lock(f"circle_{json_folder}"):
            if self._cache_fresh(path, self.circle_ttl):
                try:
                    data = self._read_json(path)
                    if data and data.get("items"):
                        return self._filter_circle_items(data)
                except Exception:  # noqa: BLE001 - 缓存坏了就重新拉
                    logger.warning("邪教圈物品缓存损坏，重新获取")

            logger.info("获取邪教圈物品数据：%s/items + items_zh", json_folder)
            payload = await self._get(
                f"{JSON_API}/{json_folder}/items", timeout=self._static_timeout
            )
            raw = (payload.get("data") or {}).get("items") or {}
            if not isinstance(raw, dict) or not raw:
                raise TarkovError("items 端点返回了意外的数据格式")

            try:
                names_payload = await self._get(
                    f"{JSON_API}/{json_folder}/items_zh", timeout=self._static_timeout
                )
                names = names_payload.get("data") or {}
            except Exception as exc:  # noqa: BLE001 - 没中文名就退回占位名
                logger.warning("中文名表获取失败，退回原始名：%s", exc)
                names = {}

            items: List[Dict[str, Any]] = []
            for tpl, it in raw.items():
                if not isinstance(it, dict):
                    continue
                base_price = int(it.get("basePrice") or 0)
                if base_price <= 0:
                    continue
                # 武器预设（types == ["preset"]）的 basePrice 是整套配件的和，
                # 而它在跳蚤上的挂价往往是裸枪价，两者对不上会算出离谱的性价比，
                # 所以这一类不参与推荐。
                item_types = it.get("types") or []
                if "preset" in item_types:
                    continue
                # 仪式圈放不进去的类别直接排除（实测钥匙无法放入）
                if self.circle_exclude_types and self.circle_exclude_types & set(item_types):
                    continue
                flea = _flea_estimate(it)
                if flea < 100:
                    continue  # 跳蚤无价 → 视为不可购
                trader = 0
                for offer in it.get("buyFromTrader") or []:
                    price = int(offer.get("priceRUB") or 0)
                    if price > 0 and (trader == 0 or price < trader):
                        trader = price
                key = it.get("name") or ""
                items.append(
                    {
                        "tpl": tpl,
                        "name": names.get(key) or key or tpl,
                        "base": base_price,
                        "flea": flea,
                        "trader": trader,
                        "types": item_types,
                    }
                )

            data = {"items": items, "built": int(time.time())}
            self._write_json(path, data)
            logger.info("邪教圈物品表已缓存（%d 件，%s）", len(items), json_folder)
            return self._filter_circle_items(data)

    def _filter_circle_items(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """只保留能放进仪式圈的物品（白名单）。

        过滤放在返回时做（而不是写缓存前），这样调整配置不用重新下载 17MB。
        """
        excluded = self.circle_exclude_types
        placeable = circle_placeable_tpls()
        items = data.get("items") or []
        if not excluded and not placeable:
            return data
        kept = [
            it
            for it in items
            if it.get("tpl") in placeable
            and not (excluded and excluded & set(it.get("types") or []))
        ]
        logger.info("仪式圈过滤：%d → %d 件（白名单）", len(items), len(kept))
        return {**data, "items": kept}

    # ------------------------------------------------------------- player

    async def get_profile(
        self, players_folder: str, account_id: int
    ) -> Dict[str, Any]:
        """玩家资料，带本地磁盘缓存。

        注意 `players_folder` 是 players.tarkov.dev 的目录名，
        正式服是 `profile` 而不是 `regular`。

        为什么要缓存：上游的玩家档案来自志愿者用 TarkovMonitor 扫描上传，
        更新很慢（实测某个账号的资料 13 天没变）。而这块数据目前是插件里
        唯一每次都要实时拉的——昵称索引、等级表、成就表都已经本地化了。

        缓存策略：
          · 新鲜（< ttl）      -> 直接用，不发请求
          · 过期               -> 拉上游；成功就更新，失败就用旧数据兜底
          · 没有缓存           -> 只能拉上游，失败就报错
        """
        cache_path = self._profile_cache_path(players_folder, account_id)

        if self._cache_fresh(cache_path, self.profile_cache_ttl):
            cached = self._read_json_safe(cache_path)
            if cached is not None:
                logger.debug("玩家资料命中缓存 aid=%s mode=%s", account_id, players_folder)
                return cached

        url = f"{PLAYERS_API}/{players_folder}/{account_id}.json"
        try:
            payload = await self._get(
                url,
                timeout=self._interactive_timeout,
                retries=self._interactive_retries,
            )
        except Exception:
            # 上游挂了：有旧数据就先用着，别让用户白等
            if self.profile_stale_ok:
                stale = self._read_json_safe(cache_path)
                if stale is not None:
                    age = self._cache_age(cache_path)
                    logger.warning(
                        "玩家资料上游失败，回退到 %.1f 小时前的缓存 aid=%s",
                        age / 3600,
                        account_id,
                    )
                    return stale
            raise

        if not isinstance(payload, dict):
            raise TarkovError("资料接口返回了意外的数据格式")
        if payload.get("err") or payload.get("errmsg"):
            raise TarkovError(str(payload.get("errmsg") or payload.get("err")))
        if "info" not in payload:
            # 「该模式没这个号」也算一种确定的结果，缓存起来免得反复问上游
            self._write_json(cache_path, payload)
            raise TarkovError("该账号在当前模式下没有资料")

        self._write_json(cache_path, payload)
        return payload

    # ------------------------------------------------------- 资料缓存工具

    def _profile_cache_path(self, players_folder: str, account_id: int) -> Path:
        # 正式服的目录名是 profile，直接拿来当文件名有点歧义，统一成 regular
        name = "regular" if players_folder == "profile" else players_folder
        d = self.cache_dir / "profiles"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{name}_{account_id}.json"

    def _read_json_safe(self, path: Path) -> Optional[Any]:
        if not path.exists():
            return None
        try:
            return self._read_json(path)
        except Exception as exc:  # noqa: BLE001 - 缓存坏了当没有
            logger.warning("缓存文件损坏，忽略：%s（%s）", path.name, exc)
            return None

    @staticmethod
    def _cache_age(path: Path) -> float:
        return time.time() - path.stat().st_mtime if path.exists() else 0.0

    # ------------------------------------------------------- 立绘

    @staticmethod
    def _build_equipment(equipment: Dict[str, Any]) -> Dict[str, Any]:
        """逐行复刻 player.mjs:96-145 的装备裁剪。

        目的：把发往 imagemagic 的 JSON 压小。原版不裁剪的话 URL 会长到不可用。
        """
        eq_id = (equipment or {}).get("Id")
        items = (equipment or {}).get("Items") or []
        by_id = {it.get("_id"): it for it in items}

        kept: List[Dict[str, Any]] = []
        for original in items:
            if original.get("_id") == eq_id:
                kept.append(dict(original))
                continue

            slot = original.get("slotId") or ""
            if any(p.search(slot) for p in _ARMOR_SLOT_PATTERNS):
                continue

            # 回溯到直接挂在根节点上的那件物品，用它的 slotId 判断
            node = original
            for _ in range(100):
                if node.get("parentId") == eq_id:
                    break
                parent = by_id.get(node.get("parentId"))
                if parent is None:
                    break
                node = parent
            if (node.get("slotId") or "") in _SKIP_SLOTS:
                continue

            item = dict(original)
            upd = item.get("upd")
            if upd:
                trimmed = {k: v for k, v in upd.items() if k not in _SKIP_PROPS}
                if trimmed:
                    item["upd"] = trimmed
                else:
                    item.pop("upd", None)
            kept.append(item)

        return {"Id": eq_id, "Items": kept}

    def build_render_url(self, profile: Dict[str, Any]) -> Optional[str]:
        """构造 imagemagic 立绘 URL。超长则返回 None（由调用方决定是否放弃）。"""
        equipment = self._build_equipment(profile.get("equipment") or {})
        payload = json.dumps(
            {
                "aid": profile.get("aid"),
                "customization": profile.get("customization") or {},
                "equipment": equipment,
            },
            separators=(",", ":"),
        )
        url = f"{IMAGEMAGIC}/player/{profile.get('aid')}.webp?data={quote(payload, safe='')}"
        if len(url) > self.max_render_url:
            logger.warning(
                "立绘 URL 长度 %d 超过上限 %d，跳过图片", len(url), self.max_render_url
            )
            return None
        return url

    async def fetch_raw(self, url: str, timeout: float = 600.0) -> bytes:
        """下载原始字节。给昵称索引（约 67MB）这类大文件用。"""
        return await self._get(
            url, expect_json=False, timeout=timeout, retries=self.max_retries
        )

    async def fetch_render(self, url: str) -> Optional[bytes]:
        """下载立绘。失败返回 None——图片只是锦上添花，不该让整条命令失败。"""
        try:
            return await self._get(
                url,
                expect_json=False,
                timeout=self._render_timeout,
                retries=self._render_retries,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("立绘下载失败：%s", exc)
            return None


# ---------------------------------------------------------------- 纯计算

def find_level(experience: int, levels: List[Dict[str, Any]]) -> Dict[str, Any]:
    """复刻 player.mjs:8-21 的 getPlayerLevel。

    levels[i]["exp"] 是「从上一级升到该级」所需经验，
    所以累加和才是到达该级的总经验。
    """
    total = 0
    for i, level_data in enumerate(levels):
        total += level_data.get("exp", 0)
        if total == experience:
            return level_data
        if total > experience:
            return levels[i - 1]
    return levels[-1]


def level_progress(
    experience: int, levels: List[Dict[str, Any]]
) -> tuple[Dict[str, Any], int, int]:
    """返回 (当前等级, 本级已获得经验, 本级所需经验)。

    与 `find_level` 保持一致：当累加到 levels[i] 时总经验超过玩家经验，
    说明玩家停在 levels[i-1]。所以本级已获得 = experience - 之前的累加和，
    升级所需 = levels[i].exp。
    """
    total = 0
    for i, level_data in enumerate(levels):
        need = level_data.get("exp", 0)
        if total + need > experience:
            current = levels[i - 1] if i > 0 else levels[0]
            return current, experience - total, need
        total += need
    return levels[-1], 0, 0
