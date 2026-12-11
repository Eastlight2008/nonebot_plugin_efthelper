"""eftforge Atlas 玩家档案适配层。

把 eftforge 的 `/atlas/api/lookup` 响应转成 tarkov.dev 档案的结构，
这样格式化与卡片渲染完全不用改，两条数据源可以无缝切换、随时回退。

实测的结构差异：

    统计计数器   eftforge: [[["Sessions","Pmc"], 193], ...]
                 tarkov.dev: [{"Key": ["Sessions","Pmc"], "Value": 193}, ...]

    成就         eftforge: {"done": [{"id","at","ch":{"name"}, ...}]}
                 tarkov.dev: {"<id>": <timestamp>}，名字还要另查 tasks_en

    等级         eftforge 直接给 level 和 levelExp{current,next}
                 tarkov.dev 只给总经验，等级要拿 79 条经验表自己累加

    立绘         eftforge 自带 character.full（Kitbash! 画的全身图）
                 tarkov.dev 要靠 imagemagic 现算，实测常年 503

    时间         eftforge: stats.pmc.time（秒），比 tarkov.dev 的
                 totalInGameTime 更新（同一账号实测 171h vs 152h）

注意 `updated`：eftforge 的 `looked_up` 是"它什么时候查的"，不是档案本身
的更新时间，拿来当新鲜度会误导用户，所以适配后故意留空、让卡片不显示那一条。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

# tarkov.dev 的 json 目录名 -> eftforge 的 mode 参数
MODES: Dict[str, str] = {
    "regular": "pvp",
    "pve": "pve",
    "pvp-season": "season",
}


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clean_name(value: Any) -> Optional[str]:
    """eftforge 的中文名里带换行（"逃离塔科夫 \\n为了全人类"），压成一行。"""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text or None


def _side(raw: Any) -> Dict[str, Any]:
    """把一侧（pmc/scav）的统计转成 tarkov.dev 的 overAllCounters 结构。"""
    side = raw if isinstance(raw, dict) else {}
    counters: List[Dict[str, Any]] = []
    for entry in side.get("counters") or []:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        key, value = entry
        if not isinstance(key, (list, tuple)):
            continue
        counters.append({"Key": list(key), "Value": _int(value)})
    return {
        "overAllCounters": {"Items": counters},
        # tarkov.dev 里叫 totalInGameTime，单位秒
        "totalInGameTime": _int(side.get("time")),
    }


def character_path(raw: Dict[str, Any]) -> Optional[str]:
    """立绘地址（相对路径）。优先半身像 headshot，没有再退回全身 full。

    headshot 是 320×320 的胸像（透明底），比 788×1238 的全身图更适合
    卡片左栏那块接近正方形的区域，也不用为了适配大图缩得太小。
    """
    character = raw.get("character") or {}
    # 只用胸像：全身图塞进卡片左栏会被缩得很小，不如不放
    path = character.get("headshot")
    return path if isinstance(path, str) and path else None


def level_of(raw: Dict[str, Any]) -> Dict[str, Any]:
    """给 fmt.render_player / build_card 用的等级结构。"""
    level = raw.get("level")
    return {"level": _int(level, 0) if level is not None else "?"}


def progress_of(raw: Dict[str, Any]) -> Tuple[int, int]:
    """(本级已获得经验, 本级所需经验)。

    eftforge 的 levelExp 给的是 {current: 本级起点总经验, next: 下一级总经验}，
    所以本级进度 = 总经验 - current，本级长度 = next - current。
    """
    level_exp = raw.get("levelExp") or {}
    current = _int(level_exp.get("current"))
    nxt = _int(level_exp.get("next"))
    experience = _int(raw.get("experience"))
    if nxt <= current:
        return 0, 0
    return max(0, experience - current), nxt - current


def to_profile(raw: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """eftforge 原始响应 -> (tarkov.dev 结构的 profile, 成就 id->名字)。

    第二个返回值替代 tarkov.dev 的 tasks_en 名字表——eftforge 的成就
    自带中英文名，省掉 2MB 的下载。
    """
    stats = raw.get("stats") or {}
    achievements: Dict[str, int] = {}
    achievement_names: Dict[str, str] = {}
    for item in ((raw.get("achievements") or {}).get("done")) or []:
        if not isinstance(item, dict):
            continue
        aid = item.get("id")
        if not aid:
            continue
        achievements[aid] = _int(item.get("at"))
        name = _clean_name((item.get("ch") or {}).get("name")) or _clean_name(
            (item.get("en") or {}).get("name")
        )
        if name:
            achievement_names[aid] = name

    skills: List[Dict[str, Any]] = []
    for skill in ((raw.get("skills") or {}).get("common")) or []:
        if not isinstance(skill, dict):
            continue
        skills.append(
            {
                "Id": skill.get("id"),
                "LastAccess": _int(skill.get("lastAccess")),
                "Progress": skill.get("progress"),
            }
        )

    ending = raw.get("ending") or {}
    reached = [
        r.get("id")
        for r in (raw.get("endingsReached") or [])
        if isinstance(r, dict) and r.get("id")
    ]
    current_ending = ending.get("id") if isinstance(ending, dict) else None
    resolved = None
    if isinstance(ending, dict):
        resolved = _clean_name(ending.get("ch")) or _clean_name(ending.get("en"))

    slots = raw.get("slots") or []
    profile: Dict[str, Any] = {
        "aid": _int(raw.get("accountId")),
        "info": {
            "nickname": raw.get("nickname") or "",
            "side": raw.get("side") or "",
            "experience": _int(raw.get("experience")),
            "prestigeLevel": _int(raw.get("prestigeLevel")),
            "memberCategory": raw.get("memberCategory"),
            "selectedMemberCategory": raw.get("selectedMemberCategory"),
        },
        "pmcStats": {"eft": _side(stats.get("pmc"))},
        "scavStats": {"eft": _side(stats.get("scav"))},
        "achievements": achievements,
        "skills": {"Common": skills},
        # 只为让文字版能显示「装备 N 件」，明细在 slots 里
        "equipment": {"Items": [{}] * len(slots)},
        "ending": {
            "current": current_ending,
            # 系统名比 id 可靠：id→系统名的对照表拿不到，系统名能直接对上
            "systemName": (ending or {}).get("systemName") if isinstance(ending, dict) else None,
            "achieved": reached,
            "resolved": resolved,
        },
        # 明确标注来源，方便日志和后续区分
        "_source": "eftforge",
    }
    return profile, achievement_names
