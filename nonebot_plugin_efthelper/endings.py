"""结局（Ending）id / systemName -> 显示名。

档案里的结局有两个身份标识：
  · id         24 位 Mongo id（tarkov.dev 和 eftforge 都会给）
  · systemName 英文系统名（目前只有 eftforge 给）

游戏本体里一共四个结局（从 EscapeFromTarkov_Data 资源包里确认，
四个名字连续存放，正好对应官方的四种收尾）：

    EscapedFromTarkovForHumanity            救世主
    EscapedFromTarkovAndSurvived            幸存者
    EscapedFromTarkovToFallInTheDarkness    陨落之人
    YouDidntEscapeFromYourself              旧债沉疴

tarkov.dev 只给 id、也不公开 id→系统名的对照表，所以 id 表只能覆盖实测
见过的那两个；systemName 表覆盖全部四个，eftforge 走的就是这条路。
补新结局时：优先补 systemName 表（一次到位），id 表按实测到的手填。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

# id -> 简短中文名（tarkov.dev 数据源用）
ENDINGS: Dict[str, str] = {
    # EscapedFromTarkovForHumanity
    "68a6e8f1a7455e5e23099ad8": "救世主",
    # YouDidntEscapeFromYourself
    "68a6028ef4c23ebbbc49da4b": "旧债沉疴",
}

# systemName -> 简短中文名（eftforge 数据源用，四个全覆盖）
ENDING_SYSTEM_NAMES: Dict[str, str] = {
    "EscapedFromTarkovForHumanity": "救世主",
    "EscapedFromTarkovAndSurvived": "幸存者",
    "EscapedFromTarkovToFallInTheDarkness": "陨落之人",
    "YouDidntEscapeFromYourself": "旧债沉疴",
}


def ending_name(
    ending_id: Optional[str], system_name: Optional[str] = None
) -> Optional[str]:
    """按 systemName 优先、id 兜底查名字，查不到给「未知结局（前 8 位）」。"""
    if system_name:
        known = ENDING_SYSTEM_NAMES.get(str(system_name).strip())
        if known:
            return known
    key = str(ending_id or "").strip()
    if key:
        known = ENDINGS.get(key)
        if known:
            return known
        return f"未知结局（{key[:8]}…）"
    if system_name:
        return str(system_name)
    return None


def ending_label(profile: Dict[str, Any]) -> Optional[str]:
    """从档案里取「当前结局」。没打通剧情线返回 None。

    结构是 {"current": id|null, "achieved": [id, ...]}，
    eftforge 适配后还会多带 systemName 和 resolved（数据源给的名字）。
    current 为空但 achieved 非空时取最后一个已达成的（防御性处理）。
    """
    ending = profile.get("ending")
    if not isinstance(ending, dict):
        return None

    system_name = ending.get("systemName")
    current = ending.get("current") or ending.get("display")
    if current or system_name:
        named = ending_name(current, system_name)
        if named:
            return named

    achieved = ending.get("achieved") or []
    if isinstance(achieved, list) and achieved:
        return ending_name(achieved[-1])

    # 数据源直接给了名字（现在只有 eftforge 会带 resolved）
    resolved = ending.get("resolved")
    if isinstance(resolved, str) and resolved.strip():
        return " ".join(resolved.split())
    return None
