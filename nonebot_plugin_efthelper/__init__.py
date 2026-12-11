"""nonebot-plugin-efthelper

查询《逃离塔科夫》服务器状态与玩家资料。
移植自 the-hideout/stash 的 `/status` 与 `/player`（原为 Discord 斜杠命令）。

命令：
    /eftstatus                        服务器状态
    /player <pvp|pvps|pve> <角色ID>   玩家资料
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Dict, List, Optional, Tuple

from nonebot import get_driver, get_plugin_config, on_command, require
from nonebot.adapters import Message
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.permission import SUPERUSER
from nonebot.plugin import PluginMetadata

from . import circle
from . import eftforge
from . import format as fmt
from .api import (
    ALL_MODES,
    TarkovClient,
    TarkovError,
    find_level,
    level_progress,
    resolve_mode,
)
from .config import EftConfig
from .image import dim_image, make_image_segment, sniff_format, webp_to_png
from .index import NicknameIndex
from .registry import ProfileRegistry

logger = logging.getLogger("nonebot_plugin_efthelper")


def _require_plugin(name: str) -> bool:
    """先 require 再 import 依赖插件。

    NoneBot 的硬性规定：依赖其他插件提供的功能时必须先 require()，否则模块会被
    普通 import 进来却没「作为插件加载」，之后任何人再 require 它都会报
    「Module ... is not loaded as a plugin」。插件商店的自动化测试恰好会 require
    一次 apscheduler，踩的就是这个坑。
    """
    try:
        require(name)
        return True
    except Exception:  # noqa: BLE001 - 依赖缺失时允许降级
        logger.debug("依赖插件 %s 不可用，相关功能降级", name)
        return False


# 多候选时的序号选择依赖 nonebot-plugin-waiter，缺失则退化成「列出 ID 让用户自己填」
_HAS_WAITER = _require_plugin("nonebot_plugin_waiter")
if _HAS_WAITER:
    from nonebot_plugin_waiter import prompt as _waiter_prompt
else:
    _waiter_prompt = None

# 定时任务依赖 nonebot-plugin-apscheduler
_HAS_SCHEDULER = _require_plugin("nonebot_plugin_apscheduler")
if _HAS_SCHEDULER:
    from nonebot_plugin_apscheduler import scheduler

__plugin_meta__ = PluginMetadata(
    name="逃离塔科夫查询",
    description="查询 EFT 服务器状态与玩家资料（移植自 the-hideout/stash）",
    usage=(
        "/eftstatus —— 查看逃离塔科夫服务器状态\n"
        "/player <pvp|pvps|pve> <角色ID 或 昵称> —— 查看玩家资料\n"
        "　pvp = PvP 正式服，pvps = PvP 赛季，pve = PvE\n"
        "　例：/player pve 14064081\n"
        "/eftreload [模式] —— 手动刷新昵称索引（仅超管）\n"
        "/eftcircle <pvp|pve|pvps> —— 邪教圈献祭推荐（35 万/40 万两档最优解）\n"
        "　例：/eftcircle pve"
    ),
    type="application",
    homepage="https://github.com/Eastlight2008/nonebot_plugin_efthelper",
    config=EftConfig,
    supported_adapters={"~onebot.v11", "~onebot.v12"},
)

# ---------------------------------------------------------------- 日志接入
#
# 为什么必须做这一步：
#
# Python stdlib 的 root logger 默认级别是 WARNING，而第三方 logger
# （本插件、apscheduler）都用 stdlib logging 且不挂 handler，于是
# **INFO 级别会被直接丢掉**。NoneBot 自己的日志走 loguru（另一套体系），
# 所以表面上一切正常，唯独插件的 INFO 全看不见。
#
# 实测后果：`档案预热完成`、`昵称索引更新完成`、`立绘获取失败` 这些
# 关键日志从来没落过盘，导致误判成「定时任务没执行」，
# 实际上去查记录时间戳才发现任务一直跑得好好的。
#
# 修法：把插件 logger 的级别放开，并挂上 NoneBot 的 LoguruHandler 接到 loguru。


def _setup_plugin_logging() -> None:
    from nonebot.log import LoguruHandler

    level: int = logging.INFO
    try:
        raw = get_driver().config.log_level
        if isinstance(raw, int):
            level = raw
        elif isinstance(raw, str):
            resolved = logging.getLevelName(raw.upper())
            if isinstance(resolved, int):
                level = resolved
    except Exception:  # noqa: BLE001 - 拿不到就用 INFO
        pass

    pkg_logger = logging.getLogger("nonebot_plugin_efthelper")
    pkg_logger.setLevel(level)
    if not any(isinstance(h, LoguruHandler) for h in pkg_logger.handlers):
        handler = LoguruHandler()
        handler.setLevel(level)
        pkg_logger.addHandler(handler)

    # apscheduler 的 INFO（任务排期/执行）也一并放开，
    # 它自带的 handler 级别被写死成 WARNING
    aps_logger = logging.getLogger("apscheduler")
    if aps_logger.level == logging.NOTSET or aps_logger.level > level:
        aps_logger.setLevel(level)
        for h in aps_logger.handlers:
            h.setLevel(level)


_setup_plugin_logging()

_config = get_plugin_config(EftConfig)
_client: Optional[TarkovClient] = None
_index: Optional[NicknameIndex] = None
_registry: Optional[ProfileRegistry] = None


def get_client() -> TarkovClient:
    """惰性创建全局客户端（一个进程共用一个连接池和缓存）。"""
    global _client
    if _client is None:
        _client = TarkovClient(
            _config.eft_cache_dir,
            cache_ttl=_config.eft_cache_ttl,
            connect_timeout=_config.eft_connect_timeout,
            read_timeout=_config.eft_read_timeout,
            render_timeout=_config.eft_render_timeout,
            max_retries=_config.eft_max_retries,
            max_render_url=_config.eft_max_render_url,
            interactive_timeout=_config.eft_interactive_timeout,
            static_timeout=_config.eft_static_timeout,
            interactive_retries=_config.eft_interactive_retries,
            render_retries=_config.eft_render_retries,
            profile_cache_ttl=_config.eft_profile_cache_ttl,
            profile_stale_ok=_config.eft_profile_stale_ok,
            circle_ttl=_config.eft_circle_price_ttl,
            circle_exclude_types=_config.eft_circle_exclude_types,
            eftforge_base=_config.eft_eftforge_base,
            eftforge_key=_config.eft_eftforge_key,
            eftforge_ttl=_config.eft_eftforge_ttl,
            eftforge_timeout=_config.eft_eftforge_timeout,
        )
        logger.info("Tarkov 客户端已初始化，缓存目录 %s", _config.eft_cache_dir)
    return _client


def get_registry() -> ProfileRegistry:
    """最近查询过的玩家记录，供定时预热使用。"""
    global _registry
    if _registry is None:
        _registry = ProfileRegistry(
            _config.eft_cache_dir, max_entries=_config.eft_profile_track_size
        )
    return _registry


def get_index() -> NicknameIndex:
    """昵称索引。只有真正用到昵称搜索时才会下载 67MB 数据。"""
    global _index
    if _index is None:
        _index = NicknameIndex(
            _config.eft_cache_dir,
            ttl=_config.eft_index_ttl,
            download_timeout=_config.eft_index_timeout,
            max_retries=_config.eft_max_retries,
        )
    return _index


async def _send_image(matcher: Matcher, data: bytes) -> bool:
    """尝试发送立绘，失败就安静放弃（图片只是附带信息）。"""
    if not _config.eft_send_image or not data:
        return False
    if _config.eft_webp_to_png and sniff_format(data) == "webp":
        data = webp_to_png(data)
    segment = make_image_segment(data)
    if segment is None:
        logger.debug("当前适配器不支持图片消息段，跳过立绘")
        return False
    try:
        await matcher.send(segment)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("立绘发送失败：%s", exc)
        return False


# ------------------------------------------------------------------ 命令


eftstatus = on_command("eftstatus", aliases={"塔科夫状态", "eft状态"}, priority=5, block=True)


@eftstatus.handle()
async def _handle_status(matcher: Matcher) -> None:
    try:
        data = await get_client().get_status()
    except TarkovError as exc:
        logger.warning("获取服务器状态失败：%s", exc)
        await matcher.finish("❌ 获取服务器状态失败，请稍后重试")
    await matcher.finish(fmt.render_status(data))


# 手动刷新昵称索引。做成超管限定：regular 索引单次 67MB，
# 不能让群里任何人随手触发。
eftreload = on_command(
    "eftreload",
    aliases={"刷新索引", "eft刷新", "重新加载索引"},
    permission=SUPERUSER,
    priority=5,
    block=True,
)


@eftreload.handle()
async def _handle_reload(matcher: Matcher, args: Message = CommandArg()) -> None:
    parts = args.extract_plain_text().split()
    client = get_client()
    index = get_index()

    explicit = False
    if parts:
        mode = resolve_mode(parts[0])
        if mode is None:
            await matcher.finish(
                "❌ 未知模式「%s」\n\n可用：pvp（正式服）/ pve / pvps（赛季）"
                % parts[0]
            )
        targets = [mode]
        explicit = True
    else:
        targets = list(ALL_MODES)

    # 不带参数时只刷新已经建过的索引，不主动为没用的模式下 67MB
    skipped = []
    if not explicit:
        keep = []
        for mode in targets:
            if index.exists(mode):
                keep.append(mode)
            else:
                skipped.append(mode.label)
        targets = keep
        if not targets:
            await matcher.finish(
                "还没有任何昵称索引可更新。\n"
                "先随便按昵称查一次（会自动建），或者指定模式强制新建：\n"
                "　/eftreload pve"
            )

    await matcher.send(
        fmt.render_index_reload_start("、".join(m.label for m in targets))
    )

    rows = []
    for mode in targets:
        db = index.db_path(mode)
        before = db.stat().st_size / 1024 / 1024 if db.exists() else 0.0
        started = time.time()
        ok = await index.build(mode, client.fetch_raw)
        elapsed = time.time() - started
        after = db.stat().st_size / 1024 / 1024 if db.exists() else 0.0

        count = 0
        if db.exists():
            try:
                count = await asyncio.to_thread(_count_players, db)
            except Exception:  # noqa: BLE001
                count = 0
        rows.append((mode.label, ok, elapsed, before, after, count))
        logger.info(
            "手动刷新昵称索引 %s：%s（%.1fs，%d 条）",
            mode.label,
            "成功" if ok else "失败",
            elapsed,
            count,
        )

    await matcher.finish(fmt.render_index_reload_result(rows, skipped=skipped))


def _count_players(db) -> int:
    import sqlite3

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM players").fetchone()[0])
    finally:
        conn.close()


eftplayer = on_command("player", aliases={"塔科夫玩家", "eftplayer"}, priority=5, block=True)


@eftplayer.handle()
async def _handle_player(matcher: Matcher, args: Message = CommandArg()) -> None:
    parts = args.extract_plain_text().split()

    if len(parts) < 2:
        await matcher.finish(fmt.render_usage())

    mode = resolve_mode(parts[0])
    if mode is None:
        await matcher.finish(f"❌ 未知模式「{parts[0]}」\n\n{fmt.render_usage()}")

    target = parts[1]
    client = get_client()

    if target.isdigit():
        account_id = int(target)
    else:
        # 昵称搜索
        if not _config.eft_index_enabled:
            await matcher.finish(
                f"❌ 昵称搜索已被关闭，请改用角色 ID\n\n{fmt.render_usage()}"
            )
        account_id = await _resolve_by_name(matcher, client, mode, target)
        if account_id is None:
            # _resolve_by_name 已经把所有该说的话发完了
            await matcher.finish()

    await _show_profile(matcher, client, mode, account_id)


async def _resolve_by_name(
    matcher: Matcher, client: TarkovClient, mode, name: str
) -> Optional[int]:
    """把昵称解析成账号 ID。返回 None 表示已经给用户发过提示，调用方直接结束。"""
    index = get_index()

    if not index.exists(mode):
        # 首次使用：必须现下，否则没法按昵称查
        await matcher.send(fmt.render_index_building())
        if not await index.build(mode, client.fetch_raw):
            await matcher.finish(fmt.render_index_failed(name))

    rows, kind = await index.search(
        mode, name, limit=_config.eft_index_max_candidates
    )

    if not rows:
        # 目标模式的索引里没有——但别的模式的索引里可能是同一个账号。
        #
        # 实测上游两个索引的覆盖面并不一致：pve 索引里 24.9% 的账号
        # （31,780 / 127,808）不在 regular 索引里，反过来同理。
        # 而档案本身通常两个模式都存在（账号 id 是全局的），
        # 所以跨模式兜底能把这一大批「索引查不到但档案存在」的号救回来。
        #
        # 实例：/player pvp ailixiya4 查不到，但 /player pvp 13867785 能出图，
        # 因为名字只出现在 pve 索引里。
        rows, kind, found_in = await _search_other_modes(index, mode, name)
        if rows:
            logger.info(
                "「%s」在 %s 索引里没有，从 %s 索引兜底到 %d 个候选",
                name,
                mode.label,
                found_in,
                len(rows),
            )

    if not rows:
        # 上游索引每天只重建一次（实测 00:02 UTC），档案却是扫到就写。
        # 所以新账号会出现「ID 查得到、名字查不到」。我们手上的档案缓存
        # 里就有昵称，查过一次的号在这里能直接命中，不必等上游。
        local = await asyncio.to_thread(get_registry().find_by_name, name)
        if local:
            # 同模式的排前面
            local.sort(key=lambda r: r[0] != mode.players_folder)
            rows = [(aid, nm) for _, aid, nm in local]
            kind = "local"
            logger.info(
                "「%s」在索引里没有，但本地档案记录里命中 %d 个", name, len(rows)
            )

    if index.is_fresh(mode):
        pass
    elif not rows:
        # 没好结果，而索引又过期了——这时候值得等一下更新再搜一次，
        # 否则用户只会拿到一个可能是「索引太旧」导致的「查无此人」。
        rows, kind = await _refresh_index_and_research(
            matcher, client, index, mode, name
        )
    else:
        # 有结果就先给用户，顺手在后台把索引更新掉，下次查询就是新的。
        _kick_background_index_refresh(mode)

    if not rows:
        await matcher.finish(fmt.render_no_match(name, mode.label))

    if len(rows) == 1:
        logger.info("昵称「%s」唯一命中 %s（%s）", name, rows[0][0], mode.key)
        return rows[0][0]

    # 多个候选：能等用户回复就等，等不了就直接列出 ID
    can_wait = _waiter_prompt is not None and len(rows) <= 9
    await matcher.send(
        fmt.render_candidates(name, rows, mode.label, kind=kind, ask=can_wait)
    )

    if not can_wait:
        logger.info(
            "昵称「%s」命中 %d 个账号，已列出候选（waiter %s）",
            name,
            len(rows),
            "未安装" if _waiter_prompt is None else "候选过多",
        )
        await matcher.finish()

    for _ in range(2):  # 给两次机会，避免用户手滑就直接结束
        reply = await _waiter_prompt(timeout=_config.eft_name_wait_timeout)
        if reply is None:
            await matcher.finish("⌛ 等待超时，已取消。可以重新发起查询。")
        text = reply.extract_plain_text().strip()
        if text.isdigit() and 1 <= int(text) <= len(rows):
            chosen = rows[int(text) - 1]
            logger.info("昵称「%s」用户选择第 %s 项 -> %s", name, text, chosen[0])
            return chosen[0]
        if text.isdigit():
            await matcher.send(fmt.render_bad_choice(len(rows)))
            continue
        # 用户直接发了 ID，尊重它
        if text and text.isdigit():
            return int(text)
        await matcher.send(fmt.render_bad_choice(len(rows)))

    await matcher.finish()


# ------------------------------------------------------- 跨模式兜底检索
#
# 上游的 regular / pve / pvp-season 三份索引覆盖面不一样：
# 实测 pve 索引里 24.9% 的账号不在 regular 索引里。原因是索引由
# `eft_accounts` 表的 updated / updated_pve / updated_pvp-season 三个字段
# 分别筛选生成，同一个账号可能只置了其中一个。
#
# 但账号 id 是全局的，档案也往往三种模式都有。所以目标索引查不到时，
# 顺手翻一下另外两个索引，能救回相当一批「名字查不到、id 却能出图」的号。


async def _search_other_modes(index: NicknameIndex, mode, name: str):
    """在其余模式的索引里找。返回 (rows, kind, 来源模式标签)。"""
    limit = _config.eft_index_max_candidates
    best: Dict[int, str] = {}
    best_kind = ""
    best_label = ""
    # 匹配质量排序：精确 > 前缀 > 子串。跨模式结果里优先取质量高的。
    rank = {"exact": 0, "prefix": 1, "substring": 2}

    for other in ALL_MODES:
        if other.json_folder == mode.json_folder:
            continue
        if not index.exists(other):
            continue
        try:
            rows, kind = await index.search(other, name, limit=limit)
        except Exception as exc:  # noqa: BLE001 - 兜底失败不该影响主流程
            logger.debug("跨模式检索 %s 失败：%s", other.label, exc)
            continue
        if not rows:
            continue

        if not best or rank.get(kind, 9) < rank.get(best_kind, 9):
            best = {aid: nm for aid, nm in rows}
            best_kind, best_label = kind, other.label
        else:
            for aid, nm in rows:
                best.setdefault(aid, nm)

    if not best:
        return [], "", ""
    return list(best.items())[:limit], best_kind, best_label


# ------------------------------------------------------- 索引新鲜度保障
#
# 索引过期会造成两种误判：
#   1. 新账号扫进来但索引还没有 -> 查不到
#   2. 账号改了名 -> 用旧名字查不到（而且旧名字还留在索引里）
# 实测本地索引放了 4.8 天就差了 1,222 个账号，其中一个还改过名。
#
# 所以：有结果就用旧结果 + 后台更新；没结果才等更新（因为本来也没东西给用户）。

_bg_refreshing: set = set()
_bg_last_attempt: Dict[str, float] = {}


def _kick_background_index_refresh(mode) -> None:
    """后台静默更新索引，不阻塞当前查询。带冷却，避免反复下载。"""
    folder = mode.json_folder
    if folder in _bg_refreshing:
        return
    if time.time() - _bg_last_attempt.get(folder, 0) < _config.eft_index_background_cooldown:
        return

    _bg_refreshing.add(folder)
    _bg_last_attempt[folder] = time.time()

    async def _run() -> None:
        try:
            client = get_client()
            started = time.time()
            ok = await get_index().build(mode, client.fetch_raw)
            logger.info(
                "后台更新昵称索引 %s：%s（耗时 %.1fs）",
                mode.label,
                "成功" if ok else "失败，继续用旧库",
                time.time() - started,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("后台更新昵称索引失败 %s：%s", mode.label, exc)
        finally:
            _bg_refreshing.discard(folder)

    asyncio.create_task(_run())


async def _refresh_index_and_research(
    matcher: Matcher, client: TarkovClient, index: NicknameIndex, mode, name: str
):
    """没搜到 + 索引过期 -> 等更新完再搜一次。

    更新用 shield 包住：即使等超时了，下载也会在后台继续跑完，
    用户稍后重试就能命中，不会白下。
    """
    folder = mode.json_folder
    if folder in _bg_refreshing:
        # 已经有人在更新了，直接等它
        await matcher.send(fmt.render_index_refreshing_wait())
        for _ in range(int(_config.eft_index_wait_timeout)):
            if folder not in _bg_refreshing:
                break
            await asyncio.sleep(1)
        return await index.search(
            mode, name, limit=_config.eft_index_max_candidates
        )

    _bg_refreshing.add(folder)
    _bg_last_attempt[folder] = time.time()
    await matcher.send(fmt.render_index_refreshing_wait())

    task = asyncio.create_task(index.build(mode, client.fetch_raw))

    async def _watch() -> bool:
        try:
            return await task
        finally:
            _bg_refreshing.discard(folder)

    try:
        ok = await asyncio.wait_for(
            asyncio.shield(_watch()), timeout=_config.eft_index_wait_timeout
        )
    except asyncio.TimeoutError:
        # 更新还在后台跑，让用户稍后重试
        await matcher.finish(fmt.render_index_refreshing_slow())

    if not ok:
        await matcher.finish(fmt.render_index_failed(name))

    logger.info("索引更新后重搜「%s」（%s）", name, mode.key)
    return await index.search(mode, name, limit=_config.eft_index_max_candidates)


async def _show_profile_eftforge(
    matcher: Matcher, client: TarkovClient, mode, account_id: int
) -> bool:
    """试走 eftforge。整套消息发完（finish）就直接结束，拿不到返回 False。

    返回 False 时调用方接着走 tarkov.dev——两条路互不污染，
    第三条数据源以后也能照这个形状加。
    """
    if not _config.eft_eftforge_enabled:
        return False

    raw = await client.get_eftforge_profile(mode.json_folder, account_id)
    if not raw:
        return False

    try:
        profile, achievements = eftforge.to_profile(raw)
        current = eftforge.level_of(raw)
        gained, need = eftforge.progress_of(raw)
    except Exception as exc:  # noqa: BLE001 - 适配失败就回退
        logger.warning("eftforge 档案转换失败，回退 tarkov.dev：%s", exc)
        return False

    art = await client.fetch_eftforge_art(eftforge.character_path(raw))
    # 胸像压暗一档再上卡片，避免在深色背景上过亮
    character: Optional[bytes] = (
        dim_image(art, _config.eft_eftforge_art_brightness) if art else None
    )

    try:
        await asyncio.to_thread(
            get_registry().remember,
            mode.players_folder,
            account_id,
            (profile.get("info") or {}).get("nickname"),
        )
    except Exception as exc:  # noqa: BLE001 - 记录失败不该影响查询
        logger.debug("记录查询失败：%s", exc)

    text = fmt.render_player(
        profile,
        mode_label=mode.label,
        folder=mode.players_folder,
        experience_level=current,
        progress=(gained, need),
        achievements=achievements,
    )
    text += "\n　数据来源：eftforge"

    if _config.eft_card_enabled:
        card_png = _build_card_safe(
            profile,
            mode=mode,
            level_no=current.get("level", "?"),
            gained=gained,
            need=need,
            achievements=achievements,
            character=character,
        )
        if card_png:
            if _config.eft_also_send_text:
                await matcher.send(text)
            if await _send_image(matcher, card_png):
                await matcher.finish()
            logger.warning("卡片发送失败，退回文字模式 aid=%s", account_id)

    await matcher.send(text)
    if character:
        await _send_image(matcher, character)
    await matcher.finish()
    return True


async def _show_profile(
    matcher: Matcher, client: TarkovClient, mode, account_id: int
) -> None:
    """拉资料 -> 出卡片。

    优先走 eftforge（更新更快、自带全身立绘），拿不到就回退 tarkov.dev。
    """
    if await _show_profile_eftforge(matcher, client, mode, account_id):
        return

    # 首次查询要下载静态数据，先给个提示避免用户以为卡死了：
    #   等级表 json.tarkov.dev/{mode}/items   ~17MB
    #   成就表 json.tarkov.dev/{mode}/tasks   ~2MB  + tasks_en ~80KB
    missing_levels = not (client.cache_dir / "playerlevels.json").exists()
    missing_achievements = not (
        client.cache_dir / f"achievements_{mode.json_folder}.json"
    ).exists()
    if missing_levels or missing_achievements:
        await matcher.send("⏳ 首次查询需要下载游戏数据（约 20MB），请稍候…")

    try:
        profile = await client.get_profile(mode.players_folder, account_id)
    except TarkovError as exc:
        text = str(exc)
        if "404" in text or "Not Found" in text:
            await matcher.finish(fmt.render_not_found(account_id, mode.label))
        logger.warning(
            "获取玩家资料失败 aid=%s mode=%s：%s", account_id, mode.key, exc
        )
        await matcher.finish(f"❌ 获取玩家资料失败：{text[:200]}")

    # 记一笔，供定时预热使用（放在这里而不是 get_profile 内部，
    # 是为了区分「用户主动查的」和「预热任务自己拉的」）。
    #
    # 注意存的是 players_folder 而不是 json_folder：预热会拿它调用
    # get_profile()，那个接口要的是 players.tarkov.dev 的目录名。
    # 正式服在这两个 API 上叫法不同（json 叫 regular，players 叫 profile），
    # 存错了会一直 404——这个坑踩过两次了。
    try:
        await asyncio.to_thread(
            get_registry().remember,
            mode.players_folder,
            account_id,
            (profile.get("info") or {}).get("nickname"),
        )
    except Exception as exc:  # noqa: BLE001 - 记录失败不该影响查询
        logger.debug("记录查询失败：%s", exc)

    try:
        levels, achievements = await _load_static(client, mode.json_folder)
    except TarkovError as exc:
        logger.warning("获取静态数据失败：%s", exc)
        await matcher.finish(f"❌ 获取游戏数据失败：{exc}")

    experience = int((profile.get("info") or {}).get("experience") or 0)
    current, gained, need = level_progress(experience, levels)

    text = fmt.render_player(
        profile,
        mode_label=mode.label,
        folder=mode.players_folder,
        experience_level=current,
        progress=(gained, need),
        achievements=achievements,
    )

    # 立绘：先构造 URL 再下载。拿不到也不影响后面的文字/卡片
    render_url = client.build_render_url(profile)
    character: Optional[bytes] = None
    if render_url:
        character = await client.fetch_render(render_url)
        if character is None:
            logger.info("立绘获取失败 aid=%s", account_id)

    # 优先发合成卡片。
    #
    # 注意这里**不要求** character 非空：上游 imagemagic 立绘服务挂掉时
    # （实测会持续返回 503），卡片上其余信息依然是完整可用的，
    # 没道理因此退回纯文字。build_card 内部会画一个占位符。
    if _config.eft_card_enabled:
        card_png = _build_card_safe(
            profile,
            mode=mode,
            level_no=current["level"],
            gained=gained,
            need=need,
            achievements=achievements,
            character=character,
        )
        if card_png:
            if _config.eft_also_send_text:
                await matcher.send(text)
            if await _send_image(matcher, card_png):
                await matcher.finish()
            logger.warning("卡片发送失败，退回文字模式 aid=%s", account_id)

    await matcher.send(text)
    if character:
        await _send_image(matcher, character)
    await matcher.finish()


def _build_card_safe(
    profile,
    *,
    mode,
    level_no: int,
    gained: int,
    need: int,
    achievements,
    character: bytes,
) -> Optional[bytes]:
    """合成卡片。Pillow 没装或合成出错都返回 None，由调用方退回文字模式。"""
    try:
        from .card import build_card
    except ImportError:
        logger.info("未安装 Pillow，跳过卡片合成（pip install nonebot-plugin-efthelper[image]）")
        return None

    done = sorted(
        (
            (achievements.get(aid, aid), ts)
            for aid, ts in (profile.get("achievements") or {}).items()
        ),
        key=lambda x: x[1],
    )
    last_active = 0
    for skill in (profile.get("skills") or {}).get("Common") or []:
        last_active = max(last_active, int(skill.get("LastAccess") or 0))
    hours = round(
        ((profile.get("pmcStats") or {}).get("eft") or {}).get("totalInGameTime", 0) / 3600,
        1,
    )
    updated = profile.get("updated")
    ago = ""
    if updated:
        secs = time.time() - updated / 1000
        ago = f"{secs / 86400:.1f} 天前" if secs >= 172800 else f"{secs / 3600:.1f} 小时前"

    try:
        return build_card(
            profile,
            mode_key=mode.json_folder,
            mode_label=mode.label,
            level_no=level_no,
            gained=gained,
            need=need,
            achievements=done,
            character_png=character,
            hours=hours,
            last_active=last_active or None,
            updated_ago=ago,
            aid=profile.get("aid"),
            max_achievements=_config.eft_card_max_achievements,
        )
    except Exception as exc:  # noqa: BLE001 - 卡片只是展示层，不该让命令失败
        logger.exception("卡片合成失败：%s", exc)
        return None


async def _load_static(
    client: TarkovClient, json_folder: str
) -> Tuple[List[Dict], Dict[str, str]]:
    """等级表和成就表。等级曲线是全模式通用的，所以只缓存一份。"""
    levels, achievements = await asyncio.gather(
        client.get_level_table(json_folder),
        client.get_achievement_names(json_folder),
    )
    return levels, achievements


# ---------------------------------------------------------------- 档案预热


async def refresh_recent_profiles() -> Dict[str, int]:
    """把最近查询过、且缓存已过期的玩家档案重新拉一遍。

    只刷「被查过的」账号，不是全量 297 万——这样请求量可控，
    同时保证常用查询永远命中缓存。
    """
    client = get_client()
    registry = get_registry()

    entries = registry.entries(limit=_config.eft_profile_refresh_max_accounts)
    stat = {"total": len(entries), "refreshed": 0, "failed": 0, "fresh": 0, "dropped": 0}

    # 合法的 players 目录名。历史版本误存过 json_folder（正式服会变成
    # 不存在的 `regular`），这里顺手清理，避免永远刷不动。
    valid_folders = {m.players_folder for m in ALL_MODES}

    for folder, aid in entries:
        if folder not in valid_folders:
            logger.info("清理无效的查询记录 %s:%s（目录名已失效）", folder, aid)
            await asyncio.to_thread(registry.forget, folder, aid)
            stat["dropped"] += 1
            continue

        cache_path = client._profile_cache_path(folder, aid)
        if client._cache_fresh(cache_path, _config.eft_profile_cache_ttl):
            stat["fresh"] += 1
            continue

        before = cache_path.stat().st_mtime if cache_path.exists() else 0.0
        try:
            await client.get_profile(folder, aid)
        except Exception as exc:  # noqa: BLE001 - 单个失败不影响其余
            stat["failed"] += 1
            logger.debug("预热失败 %s/%s：%s", folder, aid, exc)
            await asyncio.to_thread(registry.mark_refreshed, folder, aid, success=False)
            continue

        # get_profile 在上游失败时会回退到过期缓存，所以要靠 mtime 判断真假
        after = cache_path.stat().st_mtime if cache_path.exists() else 0.0
        ok = after > before
        stat["refreshed" if ok else "failed"] += 1
        await asyncio.to_thread(registry.mark_refreshed, folder, aid, success=ok)

        # 让出事件循环，别把 CPU 和上游都占满
        await asyncio.sleep(0.5)

    if stat["total"]:
        logger.info(
            "档案预热完成：刷新 %d，失败 %d，仍然新鲜 %d，清理无效记录 %d（共记录 %d 个账号）",
            stat["refreshed"],
            stat["failed"],
            stat["fresh"],
            stat["dropped"],
            len(registry),
        )
    return stat


async def refresh_name_indexes() -> Dict[str, str]:
    """定时更新昵称索引数据库。

    只重建**已经存在**的索引——没被用过的模式不主动下 67MB。
    上游失败时 `build()` 返回 False，且旧库原封不动（构建走临时文件 + rename）。
    """
    client = get_client()
    index = get_index()
    stat: Dict[str, str] = {}

    for mode in ALL_MODES:
        if not index.exists(mode):
            stat[mode.key] = "skip:未使用"
            continue
        if index.is_fresh(mode):
            stat[mode.key] = "skip:仍新鲜"
            continue

        logger.info("开始更新昵称索引：%s", mode.label)
        ok = await index.build(mode, client.fetch_raw)
        stat[mode.key] = "ok" if ok else "failed"
        if not ok:
            logger.warning("昵称索引更新失败：%s（继续用旧库）", mode.label)

    changed = [k for k, v in stat.items() if v == "ok"]
    if changed:
        logger.info("昵称索引更新完成：%s", "，".join(f"{k}={v}" for k, v in stat.items()))
    return stat


def _setup_refresh_job() -> None:
    """注册定时预热任务。没装 apscheduler 就静默跳过。"""
    if not _config.eft_profile_refresh_enabled:
        logger.info("档案预热已关闭（EFT_PROFILE_REFRESH_ENABLED=false）")
        return

    if not _HAS_SCHEDULER:
        logger.info(
            "未安装 nonebot-plugin-apscheduler，跳过档案预热。"
            "装上即可启用：pip install nonebot-plugin-apscheduler"
        )
        return

    try:
        scheduler.add_job(
            refresh_recent_profiles,
            "interval",
            hours=_config.eft_profile_refresh_interval_hours,
            id="nonebot_plugin_efthelper_refresh_profiles",
            replace_existing=True,
            misfire_grace_time=600,
            max_instances=1,
        )
        logger.info(
            "档案预热已启用：每 %s 小时刷新一次，单轮上限 %d 个账号",
            _config.eft_profile_refresh_interval_hours,
            _config.eft_profile_refresh_max_accounts,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("注册档案预热任务失败：%s", exc)

    if not _config.eft_index_refresh_enabled:
        logger.info("昵称索引定时更新已关闭")
        return

    try:
        scheduler.add_job(
            refresh_name_indexes,
            "interval",
            hours=_config.eft_index_refresh_interval_hours,
            # 加抖动，避免和档案预热在同一时刻堆到一起
            jitter=300,
            id="nonebot_plugin_efthelper_refresh_indexes",
            replace_existing=True,
            misfire_grace_time=1800,
            max_instances=1,
        )
        logger.info(
            "昵称索引定时更新已启用：每 %s 小时检查一次",
            _config.eft_index_refresh_interval_hours,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("注册昵称索引更新任务失败：%s", exc)


_setup_refresh_job()


# ------------------------------------------------------------ 邪教圈献祭

# (json_folder, 阈值) -> (方案列表, 缓存写入时间, 行情构建时间)
# 定时任务每 10 分钟刷一次，用户查询基本都能直接命中。
_circle_cache: Dict[Tuple[str, int], Tuple[List["circle.Plan"], float, int]] = {}
_CIRCLE_CACHE_SECONDS = 600


eftcircle = on_command(
    "eftcircle",
    aliases={"邪教圈", "献祭", "仪式圈"},
    priority=5,
    block=True,
)


@eftcircle.handle()
async def _handle_circle(matcher: Matcher, args: Message = CommandArg()) -> None:
    """邪教圈献祭推荐：/eftcircle <模式>，直接给出当前模式两个阈值下的最优解。"""
    parts = args.extract_plain_text().split()
    if not parts:
        await matcher.finish(circle.render_usage())

    mode = resolve_mode(parts[0])
    if mode is None:
        await matcher.finish(f"❌ 未知模式「{parts[0]}」\n\n{circle.render_usage()}")

    # 不再支持指定件数：1-5 件全部算一遍，各自取最优
    if len(parts) > 1:
        await matcher.finish(circle.render_usage())

    # 两个目标：14 小时档起步（35 万）和高价档（40 万），分别给最优解
    targets = [
        _config.eft_circle_default_threshold,
        _config.eft_circle_high_threshold,
    ]

    client = get_client()
    groups: List[Tuple[int, List["circle.Plan"]]] = []
    stamp = ""
    showed_wait = False
    data = None

    for threshold in targets:
        key = (mode.json_folder, threshold)
        cached = _circle_cache.get(key)

        if cached is not None and (time.time() - cached[1]) < _CIRCLE_CACHE_SECONDS:
            plans, _cached_at, built = cached
        else:
            if not showed_wait:
                await matcher.send(
                    "🔮 正在计算邪教圈献祭方案（首次要下约 17MB 物品数据，稍等）…"
                )
                showed_wait = True
            if data is None:
                try:
                    data = await client.get_circle_items(mode.json_folder)
                except TarkovError as exc:
                    logger.warning("获取邪教圈物品数据失败：%s", exc)
                    await matcher.finish(f"❌ 获取物品数据失败：{str(exc)[:160]}")

            candidates = circle.make_candidates(data.get("items") or [])
            if not candidates:
                await matcher.finish("❌ 物品数据里没有可用候选（跳蚤价全为空），稍后再试")

            # 组合搜索是纯 CPU，丢线程里跑，别卡住事件循环
            plans = await asyncio.to_thread(
                circle.solve_all,
                candidates,
                threshold,
                _config.eft_circle_max_items,
                _config.eft_circle_pool,
                _config.eft_circle_max_same_item,
                _config.eft_circle_price_factor,
                _config.eft_circle_price_factor_step,
            )
            built = int((data or {}).get("built") or 0)
            _circle_cache[key] = (plans, time.time(), built)
            logger.info(
                "邪教圈计算完成：%s 阈值 %d，候选 %d 件，方案 %d 个",
                mode.label,
                threshold,
                len(candidates),
                len(plans),
            )

        groups.append((threshold, plans))
        if built:
            stamp = time.strftime("%m-%d %H:%M", time.localtime(built))

    text = circle.render_groups(groups, mode.label, now=stamp)

    if _config.eft_circle_card_enabled and any(plans for _, plans in groups):
        card_png = _build_circle_card(groups, mode, stamp)
        if card_png:
            if _config.eft_circle_also_send_text:
                await matcher.send(text)
            if await _send_image(matcher, card_png):
                await matcher.finish()
            logger.warning("邪教圈卡片发送失败，退回文字模式")

    await matcher.finish(text)


def _build_circle_card(
    groups: List[Tuple[int, List["circle.Plan"]]], mode, stamp: str
) -> Optional[bytes]:
    """合成邪教圈推荐卡片（两个目标分栏）。Pillow 缺失或合成出错返回 None。"""
    try:
        from .card import build_circle_card
    except ImportError:
        logger.info("未安装 Pillow，跳过邪教圈卡片（pip install nonebot-plugin-efthelper[image]）")
        return None

    payload = []
    for threshold, plans in groups:
        hours, note = circle.tier_of(threshold)
        payload.append(
            {
                "label": f"≥ ₽{threshold:,}",
                "hours": hours,
                "note": note,
                "rows": circle.summary_rows(plans),
            }
        )
    subtitle = "　·　".join(f"{item['label']}  {item['hours']}" for item in payload)
    try:
        return build_circle_card(
            mode_key=mode.json_folder,
            mode_label=mode.label,
            threshold=groups[0][0] if groups else 0,
            subtitle=subtitle,
            rows=[],
            built=stamp,
            groups=payload,
        )
    except Exception as exc:  # noqa: BLE001 - 卡片只是展示层，不该让命令失败
        logger.exception("邪教圈卡片合成失败：%s", exc)
        return None


# ------------------------------------------------------------ 邪教圈预热


async def warm_circle_cache() -> Dict[str, int]:
    """把三个模式的献祭方案算好放内存，用户查询直接命中。

    重算本身只要 0.1 秒，真正的开销是 17MB 物品数据的下载——那个由
    eft_circle_price_ttl 管着，这里命中磁盘缓存时不会重复下载。
    """
    client = get_client()
    threshold = _config.eft_circle_default_threshold
    stat = {"ok": 0, "failed": 0, "items": 0}

    for mode in ALL_MODES:
        try:
            data = await client.get_circle_items(mode.json_folder)
        except Exception as exc:  # noqa: BLE001 - 单个模式失败不该拖垮其余
            logger.warning("邪教圈预热拉取 %s 失败：%s", mode.label, exc)
            stat["failed"] += 1
            continue

        candidates = circle.make_candidates(data.get("items") or [])
        if not candidates:
            logger.warning("邪教圈预热：%s 没有可用候选", mode.label)
            stat["failed"] += 1
            continue

        for threshold in (
            _config.eft_circle_default_threshold,
            _config.eft_circle_high_threshold,
        ):
            plans = await asyncio.to_thread(
                circle.solve_all,
                candidates,
                threshold,
                _config.eft_circle_max_items,
                _config.eft_circle_pool,
                _config.eft_circle_max_same_item,
                _config.eft_circle_price_factor,
                _config.eft_circle_price_factor_step,
            )
            _circle_cache[(mode.json_folder, threshold)] = (
                plans,
                time.time(),
                int(data.get("built") or 0),
            )
        stat["ok"] += 1
        stat["items"] += len(candidates)

        # 让出事件循环，别把磁盘和上游一起占满
        await asyncio.sleep(0.5)

    logger.info("邪教圈预热完成：%s（阈值 %d）", stat, threshold)
    return stat


def _setup_circle_warm_job() -> None:
    """注册邪教圈预热任务。没装 apscheduler 就只保留启动预热。"""
    if not _config.eft_circle_warm_enabled:
        logger.info("邪教圈预热已关闭（EFT_CIRCLE_WARM_ENABLED=false）")
        return

    if _config.eft_circle_warm_on_start:
        async def _warm_on_start() -> None:
            try:
                await asyncio.sleep(8)  # 避开启动期的连接建立
                await warm_circle_cache()
            except Exception as exc:  # noqa: BLE001
                logger.warning("启动时邪教圈预热失败：%s", exc)

        try:
            get_driver().on_startup(_warm_on_start)
        except Exception as exc:  # noqa: BLE001
            logger.debug("注册启动预热失败：%s", exc)

    if not _HAS_SCHEDULER:
        logger.info(
            "未安装 nonebot-plugin-apscheduler，跳过邪教圈定时预热。"
            "装上即可启用：pip install nonebot-plugin-apscheduler"
        )
        return

    try:
        scheduler.add_job(
            warm_circle_cache,
            "interval",
            minutes=_config.eft_circle_warm_interval_minutes,
            jitter=30,
            id="nonebot_plugin_efthelper_warm_circle",
            replace_existing=True,
            misfire_grace_time=300,
            max_instances=1,
        )
        logger.info(
            "邪教圈预热已启用：每 %s 分钟一次",
            _config.eft_circle_warm_interval_minutes,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("注册邪教圈预热任务失败：%s", exc)


_setup_circle_warm_job()
