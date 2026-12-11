"""把 tarkov.dev 的数据渲染成适合聊天的文本。

全是纯函数，不依赖 NoneBot，方便单独测试。
输出刻意避开 Discord 专有语法（markdown 链接、<t:...:R> 时间戳、embed 字段），
换成 QQ 里能正常显示的纯文本。
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from .api import STATUS_LABELS
from .endings import ending_label

WIDTH = 34


def _bar(ratio: float, width: int = 12) -> str:
    """简单的进度条。"""
    ratio = max(0.0, min(1.0, ratio))
    filled = int(round(ratio * width))
    return "█" * filled + "░" * (width - filled)


def _fmt_ago(ts_seconds: float, *, now: Optional[float] = None) -> str:
    """把时间戳描述成「x 分钟前」这种相对时间（替代 Discord 的 <t:...:R>）。"""
    now = now if now is not None else time.time()
    delta = now - ts_seconds
    if delta < 0:
        return "刚刚"
    if delta < 60:
        return f"{int(delta)} 秒前"
    if delta < 3600:
        return f"{int(delta // 60)} 分钟前"
    if delta < 86400:
        return f"{delta / 3600:.1f} 小时前"
    return f"{delta / 86400:.1f} 天前"


def _fmt_ts(ts_seconds: float) -> str:
    return datetime.fromtimestamp(ts_seconds).strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ status


def render_status(data: Dict[str, Any], *, now: Optional[float] = None) -> str:
    """渲染 /eftstatus。对应 commands/status.mjs。"""
    statuses = data.get("currentStatuses") or []
    general = data.get("generalStatus") or {}

    lines: List[str] = ["🎮 逃离塔科夫 服务器状态", ""]

    if general:
        code = int(general.get("status", 0))
        label = STATUS_LABELS[code] if 0 <= code < len(STATUS_LABELS) else f"未知({code})"
        lines.append(f"🌐 整体：{label}")
        msg = (general.get("message") or "").strip()
        if msg:
            lines.append(f"　　{msg}")
        lines.append("")

    # currentStatuses 里最后一条通常是 Global，与 generalStatus 重复，去掉
    items = [s for s in statuses if s.get("name") != "Global"]
    if items:
        lines.append("📡 各项服务：")
        for item in items:
            code = int(item.get("status", 0))
            label = STATUS_LABELS[code] if 0 <= code < len(STATUS_LABELS) else f"未知({code})"
            lines.append(f"　　{label}　{item.get('name', '?')}")
        lines.append("")

    for message in data.get("messages") or []:
        content = (message or {}).get("content")
        if content:
            lines.append(f"📢 {content}")
            lines.append("")

    lines.append("🔗 status.escapefromtarkov.com")
    return "\n".join(lines).rstrip()


# ------------------------------------------------------------------ player


def _side_stats(raw: Dict[str, Any]) -> Dict[str, Any]:
    """把 profile 里 overAllCounters 那坨 Items 抽成好用的字段。

    对应 player.mjs:179-190。用「Key 里包含关键词」来匹配，
    因为原始 key 形如 "Eft/Total/Sessions"。
    """
    counters = ((raw or {}).get("overAllCounters") or {}).get("Items") or []

    def pick(keyword: str) -> int:
        for entry in counters:
            if keyword in (entry.get("Key") or ""):
                return int(entry.get("Value") or 0)
        return 0

    raids = pick("Sessions")
    survived = pick("Survived")
    died = pick("Killed")
    kills = pick("Kills")
    return {
        "raids": raids,
        "survived": survived,
        "died": died,
        "kills": kills,
        "surv_rate": survived / raids if raids else 0.0,
        "death_rate": died / raids if raids else 0.0,
        "kd": (kills / died) if died else None,  # None 表示无穷大
        "streak": pick("LongestWinStreak"),
        "hours": round((raw or {}).get("totalInGameTime", 0) / 3600, 1),
    }


def _fmt_side(label: str, icon: str, s: Dict[str, Any]) -> List[str]:
    kd = "N/A" if s["kd"] is None else f"{s['kd']:.2f}"
    return [
        f"{icon} {label}",
        f"　　场次 {s['raids']}　存活 {s['surv_rate']:.1%} ({s['survived']}/{s['raids']})"
        f"　死亡 {s['death_rate']:.1%} ({s['died']}/{s['raids']})",
        f"　　K/D {kd} ({s['kills']}杀/{s['died']}死)　最长连活 {s['streak']}",
    ]


def render_player(
    profile: Dict[str, Any],
    *,
    mode_label: str,
    folder: str,
    experience_level: Dict[str, Any],
    progress: tuple[int, int],
    achievements: Dict[str, str],
    max_achievements: int = 10,
    now: Optional[float] = None,
) -> str:
    """渲染玩家资料。对应 commands/player.mjs 的 embed 组装部分。"""
    info = profile.get("info") or {}
    nickname = (info.get("nickname") or "").strip()
    if not nickname:
        # 索引里实测有 32 个空昵称账号，做个兜底
        nickname = f"(无名账号 {profile.get('aid')})"

    level_no = experience_level.get("level", "?")
    gained, need = progress
    ratio = (gained / need) if need else 0.0

    lines: List[str] = [
        f"📋 {nickname}",
        f"模式：{mode_label}　等级 {level_no}　{info.get('side', '?')}"
        + (f"　转生 {info['prestigeLevel']}" if info.get("prestigeLevel") else ""),
        f"EXP {info.get('experience', 0):,}",
    ]
    if need:
        lines.append(f"　　{_bar(ratio)} {gained:,}/{need:,} ({ratio:.1%})")
    lines.append("")

    lines += _fmt_side("PMC", "🔫", _side_stats((profile.get("pmcStats") or {}).get("eft") or {}))
    lines.append("")
    lines += _fmt_side("Scav", "🎒", _side_stats((profile.get("scavStats") or {}).get("eft") or {}))
    lines.append("")

    # 游戏时长是账号级的，PMC/Scav 显示相同，所以只展示一次
    hours = _side_stats((profile.get("pmcStats") or {}).get("eft") or {})["hours"]
    if hours:
        lines.append(f"⏱ 游戏时长 {hours} 小时")

    # 成就
    done = [
        (achievements.get(aid, aid), ts)
        for aid, ts in (profile.get("achievements") or {}).items()
    ]
    if done:
        lines.append(f"🏅 成就 {len(done)} 个")
        for name, ts in sorted(done, key=lambda x: x[1])[:max_achievements]:
            lines.append(f"　　· {name} ({datetime.fromtimestamp(ts):%Y-%m-%d})")
        if len(done) > max_achievements:
            lines.append(f"　　… 还有 {len(done) - max_achievements} 个")
    else:
        lines.append("🏅 成就 0 个")

    lines.append("")

    # 结局：只有打通剧情线的号才有
    ending = ending_label(profile)
    if ending:
        lines.append(f"🎬 结局 {ending}")

    # 最后活跃
    last_active = 0
    for skill in (profile.get("skills") or {}).get("Common") or []:
        last_active = max(last_active, int(skill.get("LastAccess") or 0))
    if last_active:
        lines.append(f"🕐 最后活跃 {_fmt_ts(last_active)}")

    updated = profile.get("updated")
    if updated:
        lines.append(f"🔄 数据更新 {_fmt_ago(updated / 1000, now=now)}")

    equipment = (profile.get("equipment") or {}).get("Items") or []
    if equipment:
        lines.append(f"🎽 装备 {len(equipment)} 件")

    aid = profile.get("aid")
    lines.append(f"🔗 tarkov.dev/players/{folder}/{aid}")
    return "\n".join(lines).rstrip()


def render_not_found(aid: int, mode_label: str) -> str:
    return (
        f"❌ 没有找到账号 {aid} 在 {mode_label} 模式下的资料\n\n"
        "可能的原因：\n"
        "　· 角色 ID 写错了（ID 是一串纯数字）\n"
        "　· 该账号没在这个模式下玩过\n"
        "　· 资料需要在 tarkov.dev/players 上被查看过才会收录，"
        "首次查看后最长可能要 24 小时\n\n"
        f"🔗 tarkov.dev/players/{mode_label}"
    )


def render_index_reload_start(targets_desc: str) -> str:
    return (
        f"⏳ 开始更新昵称索引：{targets_desc}\n"
        "　 regular 有 67MB，可能要十几秒，稍等…"
    )


def render_index_reload_result(rows: list, *, skipped: list = None) -> str:
    """rows: [(模式标签, 是否成功, 耗时秒, 旧大小MB, 新大小MB, 条目数)]"""
    skipped = skipped or []
    ok = sum(1 for r in rows if r[1])
    lines = [f"✅ 昵称索引更新完成（成功 {ok}/{len(rows)}）", ""]
    for label, success, secs, before, after, count in rows:
        mark = "✅" if success else "❌ 失败（保留旧库）"
        size = f"{before:.1f} → {after:.1f} MB" if before != after else f"{after:.1f} MB"
        lines.append(f"　{mark}　{label}　{secs:.1f}s　{size}　{count} 条")
    if skipped:
        lines.append("")
        lines.append(f"　跳过（尚未使用过）：{'、'.join(skipped)}")
    lines.append("")
    lines.append("　提示：不带参数只刷新已存在的索引；指定模式可强制新建。")
    return "\n".join(lines)


def render_usage() -> str:
    return (
        "📖 /player 用法\n\n"
        "　/player <模式> <角色ID 或 昵称>\n\n"
        "模式：\n"
        "　pvp　→ PvP 正式服 (regular)\n"
        "　pvps → PvP 赛季 (pvp-season)\n"
        "　pve　→ PvE\n\n"
        "示例：\n"
        "　/player pve 14064081\n"
        "　/player pve xL1gHTx\n"
        "　/player pvp Buhaus\n\n"
        "角色 ID 是纯数字，可在 tarkov.dev/players 查到。\n"
        "用昵称搜索时若命中多个账号，会列出候选让你选。"
    )


# ------------------------------------------------------------ 昵称搜索


def render_index_building() -> str:
    return "⏳ 首次使用昵称搜索，需要下载玩家索引（约 67MB），可能要等十几秒…"


def render_index_refreshing_wait() -> str:
    return "🔍 本地索引有点旧，正在更新后重试…"


def render_index_refreshing_slow() -> str:
    return (
        "⏳ 本地索引正在更新，还没下完\n\n"
        "更新会在后台继续，过一会儿再发一次就行。"
    )


def render_index_failed(name: str) -> str:
    return (
        f"❌ 玩家索引下载失败，暂时没法按昵称搜索「{name}」\n\n"
        "可以直接用角色 ID 查询：\n"
        "　/player <模式> <角色ID>"
    )


def render_no_match(name: str, mode_label: str) -> str:
    return (
        f"🔍 在 {mode_label} 模式里没找到昵称含「{name}」的账号\n\n"
        "可能的原因：\n"
        "　· 昵称拼错了（大小写不敏感，但要拼对）\n"
        "　· 该账号没在这个模式下玩过\n"
        "　· **刚被扫描出来的新账号**：档案是扫到就写，但昵称索引上游"
        "每天只重建一次，所以最长要等一天才能按名字查到\n"
        "　· 资料需要在 tarkov.dev/players 上被查看过才会收录\n\n"
        "💡 如果知道角色 ID，直接用 ID 查询不受索引影响：\n"
        "　/player <模式> <角色ID>"
    )


def render_candidates(
    name: str,
    rows: list,
    mode_label: str,
    *,
    kind: str = "",
    ask: bool = True,
) -> str:
    """列出候选账号。

    rows 是 [(aid, name), ...]。`ask=True` 时提示可以回复序号。
    """
    n = len(rows)
    title = f"🔍 「{name}」在 {mode_label} 模式下找到 {n} 个账号"
    if kind == "exact":
        title += "（昵称完全相同）"
    elif kind == "prefix":
        title += "（昵称以它开头）"
    else:
        title += "（昵称包含它）"

    lines = [title, ""]
    for i, (aid, nick) in enumerate(rows, 1):
        lines.append(f"　{i}. {nick}　(ID {aid})")
    lines.append("")
    if ask:
        lines.append(f"回复序号 1-{n} 直接查看，或直接用 ID 查询：")
    else:
        lines.append("直接用 ID 查询：")
    lines.append(f"　/player <模式> {rows[0][0]}")
    return "\n".join(lines)


def render_bad_choice(n: int) -> str:
    return f"❌ 请回复 1-{n} 之间的序号"
