"""玩家昵称索引。

原版 stash 的自动补全靠 `players.tarkov.dev/{mode}/index.json`：
一份 `{"15":"Buhaus", "18":"Vladimir-Karpov", ...}` 的扁平字典。

实测数据（regular 模式）：

| 项 | 值 |
| --- | --- |
| 大小 | 67 MB |
| 条目 | 2,969,695 |
| ID 覆盖 | 19.7%（只收录被 tarkov.dev 爬过的号） |
| 字符集 | **100% ASCII**（游戏昵称限制拉丁字符） |
| 重名 | 4,326 组（`pam` 有 4 个账号） |
| 空昵称 | 32 个 |
| 异常 | 2 个 troll 账号昵称长达 10,000 / 16,000 字符 |

原版把它整个读进内存，每次搜索线性遍历 297 万条并对每个昵称调一次
`toLowerCase()`。实测 Node 侧 629MB 常驻内存、6 次击键 4 秒；
直译到 Python 更糟（665MB）。

这里改成落盘 SQLite：下载后一次性转换，查询走索引。
实测常驻内存 13MB、6 次击键 23ms。

⚠️ 关于目录名：这个模块的公开接口一律接收 `GameMode` 对象，而不是字符串。
原因是「正式服」在两个 API 上的目录名不同：

    json.tarkov.dev    -> /regular/...    （用来给数据库文件命名）
    players.tarkov.dev -> /profile/...    （用来下载 index.json）

早期版本用字符串参数，调用方传 json_folder 还是 players_folder 全靠自觉，
结果这个坑踩了三次（最后一次是 regular 索引静默 404，永远刷不了）。
改成传对象后，两种目录各取所需，从类型上就不可能传错。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Tuple

if TYPE_CHECKING:  # 只为类型注解，避免和 api.py 循环导入
    from .api import GameMode

logger = logging.getLogger("nonebot_plugin_efthelper")

PLAYERS_API = "https://players.tarkov.dev"

# 昵称长度上限。游戏本身约 15~21 字符，实测索引里混进了两个
# 10,000 / 16,000 字符的下划线 troll 账号，转换时直接丢掉。
MAX_NAME_LENGTH = 64

# 入库批次大小。批量插入比逐条快得多，同时把内存占用压在几十 MB。
_BATCH_SIZE = 50_000

# 昵称条目。真实文件是紧凑格式 `"15":"Buhaus"`（297 万条全部无空格），
# 但这里允许冒号周围有空白，容忍格式变化。
_ENTRY_RE = re.compile(r'"(\d+)"\s*:\s*"((?:[^"\\]|\\.)*)"')


class MatchKind:
    EXACT = "exact"
    PREFIX = "prefix"
    SUBSTRING = "substring"


class NicknameIndex:
    """昵称 -> 账号 ID 的本地索引。"""

    def __init__(
        self,
        cache_dir: Path,
        *,
        ttl: int = 7 * 24 * 3600,
        download_timeout: float = 600.0,
        max_retries: int = 3,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl
        self.download_timeout = download_timeout
        self.max_retries = max_retries
        self._build_lock = asyncio.Lock()

    # ---------------------------------------------------------------- 路径

    def db_path(self, mode: "GameMode") -> Path:
        """数据库文件名用 json_folder：regular / pve / pvp-season。"""
        return self.cache_dir / f"names_{mode.json_folder}.db"

    def exists(self, mode: "GameMode") -> bool:
        """索引是否已经建好（不管新不新鲜）。"""
        return self.db_path(mode).exists()

    def is_fresh(self, mode: "GameMode") -> bool:
        path = self.db_path(mode)
        if not path.exists():
            return False
        if self.ttl <= 0:
            return True
        return (time.time() - path.stat().st_mtime) < self.ttl

    # ---------------------------------------------------------------- 构建

    @staticmethod
    def _iter_entries(raw: str):
        """逐条产出 (aid, nickname)。

        刻意不用 json.loads：那会把 297 万条一次性变成 Python dict，
        实测常驻内存 665MB。正则扫描同样快，而且这里是生成器——
        调用方可以边解析边入库，不必把 297 万条攒在内存里。

        处理过的真实数据怪癖：
          · 32 个空昵称账号 -> 丢弃
          · 2 个 troll 账号昵称长 10,000 / 16,000 字符 -> 丢弃
          · 35 个昵称含转义换行（如 `Coffeelover\\n`）-> 反转义后 strip
        """
        skipped_long = 0
        skipped_empty = 0

        for match in _ENTRY_RE.finditer(raw):
            aid, name = match.group(1), match.group(2)

            # 有反斜杠才做 JSON 反转义，避免 297 万次无谓开销
            if "\\" in name:
                try:
                    name = json.loads(f'"{name}"')
                except Exception:  # noqa: BLE001 - 解不开就用原样
                    pass
            name = name.strip()

            if not name:
                skipped_empty += 1
                continue
            if len(name) > MAX_NAME_LENGTH:
                skipped_long += 1
                continue
            yield int(aid), name

        if skipped_long or skipped_empty:
            logger.info(
                "索引过滤：丢弃 %d 个超长昵称（>%d 字符）、%d 个空白昵称",
                skipped_long,
                MAX_NAME_LENGTH,
                skipped_empty,
            )

    @classmethod
    def _parse_index(cls, raw: str) -> List[Tuple[int, str]]:
        """一次性解析成列表。测试用；生产走 `_build_sync` 的流式路径。"""
        return list(cls._iter_entries(raw))

    @classmethod
    def _build_sync(cls, path: Path, raw: str) -> int:
        """流式解析 + 批量入库，返回写入条数。这是生产路径。

        相比「先 `_parse_index` 攒列表再写」，内存峰值从实测 576MB
        降到只有一批在内存里的量级。
        """
        tmp = path.with_suffix(".tmp")
        if tmp.exists():
            tmp.unlink()

        conn = sqlite3.connect(tmp)
        total = 0
        batch: List[Tuple[int, str, str]] = []
        try:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute(
                "CREATE TABLE players ("
                "  aid INTEGER PRIMARY KEY,"
                "  name TEXT NOT NULL,"
                "  name_lower TEXT NOT NULL"
                ")"
            )
            for aid, name in cls._iter_entries(raw):
                batch.append((aid, name, name.lower()))
                if len(batch) >= _BATCH_SIZE:
                    conn.executemany(
                        "INSERT OR REPLACE INTO players VALUES (?,?,?)", batch
                    )
                    total += len(batch)
                    batch.clear()
            if batch:
                conn.executemany("INSERT OR REPLACE INTO players VALUES (?,?,?)", batch)
                total += len(batch)

            conn.execute("CREATE INDEX idx_name_lower ON players(name_lower)")
            conn.commit()
        finally:
            conn.close()

        tmp.replace(path)
        return total

    @staticmethod
    def _write_db(path: Path, rows: List[Tuple[int, str]]) -> None:
        """从现成的行列表建库。测试用。"""
        tmp = path.with_suffix(".tmp")
        if tmp.exists():
            tmp.unlink()
        conn = sqlite3.connect(tmp)
        try:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute(
                "CREATE TABLE players ("
                "  aid INTEGER PRIMARY KEY,"
                "  name TEXT NOT NULL,"
                "  name_lower TEXT NOT NULL"
                ")"
            )
            conn.executemany(
                "INSERT OR REPLACE INTO players VALUES (?,?,?)",
                ((aid, name, name.lower()) for aid, name in rows),
            )
            conn.execute("CREATE INDEX idx_name_lower ON players(name_lower)")
            conn.commit()
        finally:
            conn.close()
        tmp.replace(path)

    async def build(self, mode: "GameMode", fetcher) -> bool:
        """下载并构建索引。`fetcher` 是 `async (url, timeout) -> bytes`。

        返回是否构建成功。解析/写库放在线程里，不阻塞事件循环。
        """
        async with self._build_lock:
            # 下载用 players_folder：正式服在这里叫 profile 而不是 regular
            url = f"{PLAYERS_API}/{mode.players_folder}/index.json"
            logger.info("开始下载昵称索引：%s（约 67MB，首次会慢）", url)
            started = time.time()
            try:
                raw_bytes = await fetcher(url, self.download_timeout)
            except Exception as exc:  # noqa: BLE001
                logger.warning("昵称索引下载失败：%s", exc)
                return False

            logger.info(
                "索引下载完成：%.1f MB / %.1fs，开始转 SQLite",
                len(raw_bytes) / 1024 / 1024,
                time.time() - started,
            )
            try:
                raw = raw_bytes.decode("utf-8", "replace")
                del raw_bytes
                total = await asyncio.to_thread(
                    self._build_sync, self.db_path(mode), raw
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("昵称索引构建失败：%s", exc)
                return False

            if not total:
                logger.warning("昵称索引内容为空，判定为失败")
                return False

            logger.info("昵称索引就绪：%d 条 / 耗时 %.1fs", total, time.time() - started)
            return True

    # ---------------------------------------------------------------- 检索

    @staticmethod
    def _search_sync(db: Path, query: str, limit: int) -> Tuple[List[Tuple[int, str]], str]:
        """返回 (结果, 匹配类型)。同步函数，调用方负责丢线程。"""
        q = query.strip().lower()
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            # 1. 精确匹配优先——重名时全部返回，交给上层消歧
            rows = conn.execute(
                "SELECT aid, name FROM players WHERE name_lower = ? ORDER BY aid LIMIT ?",
                (q, limit),
            ).fetchall()
            if rows:
                return rows, MatchKind.EXACT

            # 2. 前缀匹配（能走 idx_name_lower 索引）
            rows = conn.execute(
                "SELECT aid, name FROM players "
                "WHERE name_lower >= ? AND name_lower < ? "
                "ORDER BY name_lower LIMIT ?",
                (q, q + "\uffff", limit),
            ).fetchall()
            if rows:
                return rows, MatchKind.PREFIX

            # 3. 退化成子串匹配。走不了索引，但 LIMIT 能让它尽早停
            rows = conn.execute(
                "SELECT aid, name FROM players "
                "WHERE name_lower LIKE ? ORDER BY length(name) LIMIT ?",
                (f"%{q}%", limit),
            ).fetchall()
            return rows, MatchKind.SUBSTRING
        finally:
            conn.close()

    async def search(
        self, mode: "GameMode", query: str, *, limit: int = 10
    ) -> Tuple[List[Tuple[int, str]], str]:
        """按昵称检索。返回 ([(aid, name)], 匹配类型)。

        数据库不存在时返回空结果——调用方应先确保索引已就绪。
        """
        db = self.db_path(mode)
        if not db.exists() or not query.strip():
            return [], MatchKind.EXACT
        return await asyncio.to_thread(self._search_sync, db, query, limit)
