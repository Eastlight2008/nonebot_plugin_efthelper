"""玩家资料卡片合成。

把角色立绘和文字信息合成到一张图里：
    ┌──────────────────────────────────────────────┐
    │  ┌────────┐                     [ PvE ]      │
    │  │        │   xL1gHTx                        │
    │  │  角色  │   等级 22 · USEC · 声望 0         │
    │  │  立绘  │   ██████████░░ 81.3%              │
    │  │        │   PMC          Scav              │
    │  └────────┘   场次 93      场次 9             │
    │  ──────────────────────────────────────      │
    │  成就 7 · 时长 88.7h · 更新于 13.2 天前       │
    └──────────────────────────────────────────────┘

背景配色随阵营变化：USEC 冷色调，BEAR 暖色调。
"""

from __future__ import annotations

import io
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont

try:  # 让它也能脱离包单独 import（脚本 / 单测）
    from .endings import ending_label
except ImportError:  # pragma: no cover
    from endings import ending_label

logger = logging.getLogger("nonebot_plugin_efthelper")

# ---------------------------------------------------------------- 配色

RGB = Tuple[int, int, int]


@dataclass(frozen=True)
class Palette:
    """阵营配色。"""

    top: RGB  # 渐变顶部
    bottom: RGB  # 渐变底部
    glow: RGB  # 角色背后的光晕
    accent: RGB  # 强调色（进度条、分隔线、数值）
    text: RGB
    text_dim: RGB
    panel: RGB  # 统计块底色


_TEXT = (240, 246, 252)

# 卡片背景配色由**游戏模式**决定，与阵营无关。
# 阵营改用右下角的徽章图标表示（USEC / BEAR）。
MODE_PALETTES: Dict[str, Palette] = {
    # PVP 正式服 —— 棕
    "regular": Palette(
        top=(122, 82, 46),
        bottom=(26, 16, 8),
        glow=(198, 140, 80),
        accent=(240, 178, 110),
        text=_TEXT,
        text_dim=(208, 186, 162),
        panel=(56, 38, 22),
    ),
    # PVE —— 蓝
    "pve": Palette(
        top=(38, 92, 148),
        bottom=(7, 18, 32),
        glow=(74, 148, 216),
        accent=(98, 180, 255),
        text=_TEXT,
        text_dim=(158, 186, 214),
        panel=(16, 38, 62),
    ),
    # PVPs 赛季 —— 绿
    "pvp-season": Palette(
        top=(34, 112, 78),
        bottom=(6, 24, 16),
        glow=(72, 188, 126),
        accent=(98, 226, 154),
        text=_TEXT,
        text_dim=(160, 210, 186),
        panel=(14, 46, 32),
    ),
}

DEFAULT_PALETTE = MODE_PALETTES["pve"]

# 阵营徽章配色（图标染色 + 名称）
FACTION_COLORS: Dict[str, RGB] = {
    "USEC": (126, 186, 255),
    "BEAR": (255, 148, 110),
}

# 模式徽章配色
MODE_COLORS: Dict[str, RGB] = {
    "regular": (214, 78, 58),
    "pve": (58, 160, 96),
    "pvp-season": (150, 92, 200),
}

MODE_TAG: Dict[str, str] = {
    "regular": "PVP",
    "pve": "PVE",
    "pvp-season": "PVPs",
}

ASSETS_DIR = Path(__file__).parent / "assets"

# 阵营水印在右侧信息栏里的位置。数值越大越靠左（相对卡片右边界的偏移）。
# 右栏本身是 fx(560) ~ 1156，USEC 水印按 520 高缩放后宽约 416，
# 545 大约让它居中；想更靠右就调小，更靠左就调大。
WATERMARK_LEFT_OFFSET = 545
WATERMARK_TOP = 96
WATERMARK_BOTTOM = 616

CARD_W, CARD_H = 1200, 675

# ---------------------------------------------------------------- 字体

# 常见发行版 / 容器里的 CJK 字体位置。装了 nonebot-plugin-localstore 的话
# 也可以把字体放进插件数据目录，用 EFT_FONT_PATH 指定。
_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "C:/Windows/Fonts/msyh.ttc",
]
_BOLD_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
]

_font_cache: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}


def _first_existing(paths: List[str]) -> Optional[str]:
    for p in paths:
        if p and os.path.exists(p):
            return p
    return None


def find_font(*, bold: bool = False, override: Optional[str] = None) -> Optional[str]:
    """找一个能显示中文的字体文件。找不到返回 None（会退回 Pillow 内置位图字体）。"""
    if override and os.path.exists(override):
        return override
    env = os.environ.get("EFT_FONT_BOLD_PATH" if bold else "EFT_FONT_PATH")
    if env and os.path.exists(env):
        return env
    return _first_existing(_BOLD_CANDIDATES if bold else _FONT_CANDIDATES)


def load_font(size: int, *, bold: bool = False, override: Optional[str] = None):
    path = find_font(bold=bold, override=override)
    key = (path or "__default__", size)
    if key in _font_cache:
        return _font_cache[key]
    if path:
        try:
            # index=0 对应 NotoSansCJK 里的简体中文（SC）
            font = ImageFont.truetype(path, size, index=0)
        except Exception as exc:  # noqa: BLE001
            logger.warning("加载字体 %s 失败：%s，退回内置字体", path, exc)
            font = ImageFont.load_default(size=size)
    else:
        font = ImageFont.load_default(size=size)
    _font_cache[key] = font
    return font


# ---------------------------------------------------------------- 绘图工具


def _gradient(size: Tuple[int, int], top: RGB, bottom: RGB) -> Image.Image:
    """竖直渐变。用 1px 宽的图拉伸，比逐像素快得多。"""
    w, h = size
    strip = Image.new("RGB", (1, h))
    px = strip.load()
    for y in range(h):
        t = y / max(1, h - 1)
        px[0, y] = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
    return strip.resize((w, h), Image.BILINEAR)


def _radial_glow(size: Tuple[int, int], color: RGB, radius: float):
    """角色背后的一团光晕。返回 (RGB 色块, L 通道蒙版)。"""
    w, h = size
    layer = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(layer)
    cx, cy = w // 2, h // 2
    steps = 26
    for i in range(steps, 0, -1):
        r = radius * i / steps
        draw.ellipse(
            [cx - r, cy - r * 0.95, cx + r, cy + r * 0.95],
            fill=int(150 * (1 - i / steps) ** 1.6),
        )
    layer = layer.filter(ImageFilter.GaussianBlur(radius * 0.10))
    return color, layer


def _text(draw: ImageDraw.ImageDraw, xy, s: str, font, fill, anchor="la") -> None:
    draw.text(xy, s, font=font, fill=fill, anchor=anchor)


# ------------------------------------------------------------ 阵营徽章

_faction_icon_cache: Dict[str, Optional[Image.Image]] = {}


def faction_icon(faction: str) -> Optional[Image.Image]:
    """加载阵营徽章的 alpha 蒙版（L 模式，可任意染色）。

    图标来自 Escape from Tarkov 官方素材，随插件一起分发；
    文件不存在或损坏时返回 None，调用方退回纯文字徽章。
    """
    key = faction.upper()
    if key in _faction_icon_cache:
        return _faction_icon_cache[key]

    icon: Optional[Image.Image] = None
    path = ASSETS_DIR / f"{key.lower()}.png"
    if path.exists():
        try:
            with Image.open(path) as im:
                icon = im.convert("L")
        except Exception as exc:  # noqa: BLE001
            logger.warning("加载阵营图标 %s 失败：%s", path, exc)
    else:
        logger.debug("阵营图标不存在：%s", path)

    _faction_icon_cache[key] = icon
    return icon


def _draw_character_placeholder(
    card: Image.Image, faction: str, box: Tuple[int, int, int, int]
) -> None:
    """立绘拿不到时的占位：淡化的大号阵营徽章 + 一行说明。

    比留一块空白强，也不至于让用户以为卡片坏了。
    """
    left, top, right, bottom = box
    width, height = right - left, bottom - top

    mask = faction_icon(faction)
    if mask is not None:
        # 徽章按角色区高度的一半左右放置，居中偏上
        icon_h = int(height * 0.52)
        scale = icon_h / mask.height
        icon_w = max(1, int(mask.width * scale))
        resized = mask.resize((icon_w, icon_h), Image.LANCZOS)

        base = FACTION_COLORS.get(faction.upper(), (235, 240, 248))
        tint = tuple(min(255, int(c + (255 - c) * 0.5)) for c in base)
        layer = Image.new("RGBA", (icon_w, icon_h), tint + (255,))
        layer.putalpha(resized.point(lambda v: int(v * 0.30)))
        card.alpha_composite(layer, (left + (width - icon_w) // 2, top + int(height * 0.16)))

    # 同样画在透明图层上，否则 (255,255,255,22) 会被写成纯白色块
    overlay = Image.new("RGBA", card.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = load_font(19)
    hint = "立绘服务暂不可用"
    tw = draw.textlength(hint, font=font)
    ty = top + int(height * 0.76)
    draw.rounded_rectangle(
        [left + (width - tw) / 2 - 14, ty - 7, left + (width + tw) / 2 + 14, ty + 25],
        radius=8,
        fill=(255, 255, 255, 22),
    )
    draw.text(
        (left + width / 2, ty + 9),
        hint,
        font=font,
        fill=(255, 255, 255, 170),
        anchor="mm",
    )
    card.alpha_composite(overlay)


def draw_faction_watermark(
    card: Image.Image,
    faction: str,
    *,
    box: Tuple[int, int, int, int],
    opacity: float = 0.20,
    whiten: float = 0.55,
) -> None:
    """把阵营徽章作为右侧信息栏的背景水印。

    图标本身是 alpha 蒙版，这里先按阵营配色染色、再往白里提亮，
    最后整体压到很低的透明度，保证压在上面的文字依然清晰可读。

    `box` 是 (left, top, right, bottom)。图标等比缩放到该高度，
    宽度按原始比例算出来，允许超出 box 右侧被卡片裁掉。
    """
    mask = faction_icon(faction)
    if mask is None:
        return

    left, top, _, bottom = box
    height = max(1, bottom - top)
    scale = height / mask.height
    width = max(1, int(mask.width * scale))
    resized = mask.resize((width, height), Image.LANCZOS)

    base = FACTION_COLORS.get(faction.upper(), (235, 240, 248))
    tint = tuple(min(255, int(c + (255 - c) * whiten)) for c in base)

    layer = Image.new("RGBA", (width, height), tint + (255,))
    layer.putalpha(resized.point(lambda v: int(v * opacity)))
    card.alpha_composite(layer, (left, top))


def _fit_text(
    draw: ImageDraw.ImageDraw,
    s: str,
    max_w: int,
    start: int,
    *,
    bold: bool = False,
    min_size: int = 18,
) -> Tuple[str, Any]:
    """让文本放进 max_w：先缩字号，缩到下限仍放不下就截断加省略号。

    返回 (要画的文本, 字体)。注意返回的文本可能和输入不同——
    实测有昵称长到 60 个字符，光缩字号是不够的。
    """
    size = start
    while size > min_size:
        font = load_font(size, bold=bold)
        if draw.textlength(s, font=font) <= max_w:
            return s, font
        size -= 2

    font = load_font(min_size, bold=bold)
    if draw.textlength(s, font=font) <= max_w:
        return s, font

    ellipsis = "…"
    ell_w = draw.textlength(ellipsis, font=font)
    out = ""
    for ch in s:
        if draw.textlength(out + ch, font=font) + ell_w > max_w:
            break
        out += ch
    return (out + ellipsis) if out else ellipsis, font


def _flow_text(
    draw: ImageDraw.ImageDraw,
    items: List[str],
    font,
    *,
    first_width: int,
    full_width: int,
    max_lines: int = 2,
    sep: str = "　·　",
) -> Tuple[List[str], int]:
    """把若干条目铺成最多 max_lines 行，尽量塞满。

    返回 (每行文本, 被省略的条目数)。第一行可用宽度是 first_width
    （因为前面要放「成就 N」标签），后续行用 full_width。
    """
    lines: List[str] = []
    cur = ""
    width = first_width
    used = 0
    for item in items:
        candidate = item if not cur else cur + sep + item
        if draw.textlength(candidate, font=font) <= width:
            cur = candidate
            used += 1
            continue
        # 当前行放不下了
        if cur:
            lines.append(cur)
            if len(lines) >= max_lines:
                return lines, len(items) - used
        width = full_width
        cur = item
        used += 1
        if len(lines) >= max_lines:
            return lines, len(items) - used + 1
    if cur:
        lines.append(cur)
    return lines, 0


# ---------------------------------------------------------------- 主流程


def build_card(
    profile: Dict[str, Any],
    *,
    mode_key: str,
    mode_label: str,
    level_no: int,
    gained: int,
    need: int,
    achievements: List[Tuple[str, float]],
    character_png: Optional[bytes] = None,
    hours: float = 0.0,
    last_active: Optional[float] = None,
    updated_ago: str = "",
    aid: Optional[int] = None,
    font_regular: Optional[str] = None,
    font_bold: Optional[str] = None,
    max_achievements: int = 6,
) -> bytes:
    """合成玩家卡片，返回 PNG 字节。"""
    info = profile.get("info") or {}
    faction = (info.get("side") or "").upper()
    faction = "BEAR" if faction == "BEAR" else "USEC"
    palette = MODE_PALETTES.get(mode_key, DEFAULT_PALETTE)
    nickname = (info.get("nickname") or "").strip() or f"(无名账号 {aid})"

    card = _gradient((CARD_W, CARD_H), palette.top, palette.bottom).convert("RGBA")

    # ---- 背景装饰：斜向条纹 ----
    stripes = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(stripes)
    for x in range(-CARD_H, CARD_W, 46):
        sdraw.polygon(
            [(x, CARD_H), (x + 22, CARD_H), (x + 22 + CARD_H, 0), (x + CARD_H, 0)],
            fill=(255, 255, 255, 6),
        )
    card = Image.alpha_composite(card, stripes)

    # 立绘区域：底边必须停在分割线之上，否则角色会压到页脚
    char_box = (36, 104, 536, 592)
    char_w = char_box[2] - char_box[0]
    char_h = char_box[3] - char_box[1]

    # 角色背后只留一团同色光晕——整个卡片已经是模式配色，不需要再铺色块
    glow_rgb, glow_mask = _radial_glow((char_w, char_h), palette.glow, char_w * 0.58)
    glow_layer = Image.new("RGBA", (char_w, char_h), glow_rgb + (255,))
    card.paste(glow_layer, char_box[:2], glow_mask)

    # ---- 角色立绘 ----
    if character_png:
        try:
            with Image.open(io.BytesIO(character_png)) as im:
                char = im.convert("RGBA")
            # 等比缩放到角色区高度
            scale = min(char_w / char.width, char_h / char.height)
            char = char.resize(
                (max(1, int(char.width * scale)), max(1, int(char.height * scale))),
                Image.LANCZOS,
            )
            px = char_box[0] + (char_w - char.width) // 2
            py = char_box[3] - char.height  # 底部对齐
            card.alpha_composite(char, (px, py))
        except Exception as exc:  # noqa: BLE001 - 没有立绘也要出卡片
            logger.warning("角色立绘合成失败：%s", exc)
            _draw_character_placeholder(card, faction, char_box)
    else:
        # 上游 imagemagic 渲染服务挂掉时会走到这里（实测 503）。
        # 卡片上其余信息都还在，绝不能因此退回纯文字。
        _draw_character_placeholder(card, faction, char_box)

    # ⚠️ 绝不能直接 ImageDraw.Draw(card, "RGBA")。
    #
    # 在 RGBA 图上 ImageDraw 不会按 alpha 混合，而是把 (r,g,b,a) 原样写进
    # 缓冲区；随后 convert("RGB") 丢掉 alpha，于是所有半透明
    # （进度条底槽、分隔线、统计块底色、描边）都会变成实色。
    #
    # 正确做法：画在一张全透明图层上，最后 alpha_composite 合回去。
    overlay = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # ---- 右侧渐隐面板，保证文字可读 ----
    panel_x = 528
    fade = Image.new("RGBA", (CARD_W - panel_x, CARD_H), (0, 0, 0, 0))
    fpx = fade.load()
    for x in range(fade.width):
        alpha = int(min(210, 40 + x * 1.9))
        for y in range(CARD_H):
            fpx[x, y] = (5, 10, 18, alpha)
    card.alpha_composite(fade, (panel_x, 0))

    fx = 560  # 右栏左边界
    right_w = CARD_W - fx - 44

    # ---- 阵营徽章作为右栏背景水印 ----
    # 必须画在所有文字之前。位置偏右下，让右上角的模式徽章和昵称保持干净。
    draw_faction_watermark(
        card,
        faction,
        box=(
            CARD_W - WATERMARK_LEFT_OFFSET,
            WATERMARK_TOP,
            CARD_W,
            WATERMARK_BOTTOM,
        ),
    )

    # ---- 模式徽章（右上角）----
    # 样式与邪教圈卡片保持一致：面板底色 + 强调色描边 + 强调色文字，
    # 靠描边和字色区分模式，而不是整块填色（填色块太重，会压过昵称）
    tag = MODE_TAG.get(mode_key, mode_label.upper())
    badge_font = load_font(19, bold=True, override=font_bold)
    bw = int(_text_width(draw, tag, badge_font)) + 36
    bh = 46
    bx, by = CARD_W - 44 - bw, 40
    draw.rounded_rectangle(
        [bx, by, bx + bw, by + bh],
        radius=14,
        fill=palette.panel,
        outline=palette.accent,
        width=2,
    )
    _text(draw, (bx + bw / 2, by + bh / 2), tag, badge_font, palette.accent, "mm")

    # ---- 昵称 ----
    y = 52
    shown_name, name_font = _fit_text(
        draw, nickname, right_w - 160, 54, bold=True, min_size=26
    )
    _text(draw, (fx, y), shown_name, name_font, palette.text)
    y += 68

    # ---- 等级 / 声望 ----
    # 阵营不再写在这里——它由下方的徽章图标表示
    meta_font = load_font(26, override=font_regular)
    meta = f"等级 {level_no}"
    if info.get("prestigeLevel"):
        meta += f"　转生 {info['prestigeLevel']}"
    _text(draw, (fx, y), meta, meta_font, palette.accent)
    y += 44

    # ---- 结局 ----
    # 只有打通剧情线的号才有这一项；没有就完全不多占一行，老布局保持原样。
    ending = ending_label(profile)
    if ending:
        # 这里不用 _fit_text：它不吃 font_override，会给这一行换成别的字体
        end_font = load_font(23, override=font_regular)
        line = f"结局 {ending}"
        while len(line) > 1 and _text_width(draw, line + "…", end_font) > right_w:
            line = line[:-1]
        if line != f"结局 {ending}":
            line += "…"
        _text(draw, (fx, y), line, end_font, palette.text_dim)
        y += 36

    # ---- 经验与进度条 ----
    exp_font = load_font(22, override=font_regular)
    _text(draw, (fx, y), f"EXP {info.get('experience', 0):,}", exp_font, palette.text_dim)
    y += 34

    bar_w = right_w
    bar_h = 14
    ratio = (gained / need) if need else 0.0
    ratio = max(0.0, min(1.0, ratio))
    draw.rounded_rectangle(
        [fx, y, fx + bar_w, y + bar_h], radius=bar_h // 2, fill=(255, 255, 255, 34)
    )
    if ratio > 0:
        draw.rounded_rectangle(
            [fx, y, fx + max(bar_h, int(bar_w * ratio)), y + bar_h],
            radius=bar_h // 2,
            fill=palette.accent + (255,),
        )
    # 与上方「EXP xxx」到进度条的间距保持一致（文字墨迹到条的净空 7px），
    # 这里只留 1px 偏移，剩下的由字形上沿吃掉。
    y += bar_h + 1
    pct_font = load_font(20, override=font_regular)
    # 右端对齐到经验条末尾，和上方进度条收在一条线上
    _text(
        draw,
        (fx + right_w, y),
        f"{gained:,} / {need:,}  ({ratio:.1%})",
        pct_font,
        palette.text_dim,
        "ra",
    )
    y += 40

    # ---- PMC / Scav 两个统计块 ----
    stats = [
        ("PMC", (profile.get("pmcStats") or {}).get("eft") or {}),
        ("SCAV", (profile.get("scavStats") or {}).get("eft") or {}),
    ]
    col_w = (right_w - 20) // 2
    # 装下 5 行统计后底部还要留出呼吸空间，172 会让「最长连活」贴边
    block_h = 184
    for idx, (label, raw) in enumerate(stats):
        s = _side_stats(raw)
        x0 = fx + idx * (col_w + 20)
        draw.rounded_rectangle(
            [x0, y, x0 + col_w, y + block_h], radius=12, fill=palette.panel + (190,)
        )
        draw.rounded_rectangle(
            [x0, y, x0 + col_w, y + block_h],
            radius=12,
            outline=palette.accent + (70,),
            width=1,
        )
        pad = 18
        _text(
            draw,
            (x0 + pad, y + 12),
            label,
            load_font(24, bold=True, override=font_bold),
            palette.accent,
        )
        rows = [
            ("场次", f"{s['raids']}"),
            # 括号用半角、且只留一个空格：双空格 + 字体侧边距会看成全角括号
            ("存活", f"{s['surv_rate']:.1%} ({s['survived']}/{s['raids']})"),
            ("死亡", f"{s['died_rate']:.1%} ({s['died']}/{s['raids']})"),
            ("K/D", "N/A" if s["kd"] is None else f"{s['kd']:.2f}"),
            ("最长连活", f"{s['streak']}"),
        ]
        ry = y + 42
        kfont = load_font(20, override=font_regular)
        vfont = load_font(21, bold=True, override=font_bold)
        for key, val in rows:
            _text(draw, (x0 + pad, ry), key, kfont, palette.text_dim)
            _text(draw, (x0 + col_w - pad, ry), val, vfont, palette.text, "ra")
            ry += 25
    y += block_h + 18

    # ---- 成就 ----
    # 可用高度：到分割线为止。分割线在 foot_y - 10，下面不能再画东西。
    ach_limit_y = CARD_H - 62 - 10 - 8
    if achievements:
        ach_label_font = load_font(23, bold=True, override=font_bold)
        ach_font = load_font(21, override=font_regular)
        label = f"成就 {len(achievements)}"
        label_w = int(draw.textlength(label, font=ach_label_font))
        _text(draw, (fx, y), label, ach_label_font, palette.accent)

        max_lines = max(1, (ach_limit_y - y) // 30)

        def flow(width: int):
            return _flow_text(
                draw,
                [n for n, _ in achievements],
                ach_font,
                first_width=width - label_w - 18,
                full_width=width,
                max_lines=max_lines,
            )

        lines, hidden = flow(right_w)
        if hidden:
            # 给结尾的省略号留出位置后重新排一遍，避免最后一行顶出右边界
            lines, hidden = flow(right_w - 34)
            if lines:
                lines[-1] += "　…"

        for i, line in enumerate(lines):
            lx = fx + label_w + 18 if i == 0 else fx
            if i == len(lines) - 1 and y + 24 > ach_limit_y:
                break  # 放不下就干脆不画，绝不压分割线
            _text(draw, (lx, y + 4), line, ach_font, palette.text_dim)
            y += 30

    # ---- 底部信息条 ----
    foot_y = CARD_H - 62
    draw.line([(44, foot_y - 10), (CARD_W - 44, foot_y - 10)], fill=(255, 255, 255, 40), width=1)
    foot_bits = []
    if hours:
        foot_bits.append(f"游戏时长 {hours} 小时")
    if last_active:
        import datetime

        foot_bits.append(f"最后活跃 {datetime.datetime.fromtimestamp(last_active):%Y-%m-%d}")
    if updated_ago:
        foot_bits.append(f"数据更新于 {updated_ago}")
    if aid:
        foot_bits.append(f"ID {aid}")
    foot_font = load_font(20, override=font_regular)
    _text(draw, (44, foot_y), "　|　".join(foot_bits), foot_font, palette.text_dim)

    # 把绘制层合回卡片，这样半透明才是真的半透明
    card.alpha_composite(overlay)

    out = io.BytesIO()
    card.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def _side_stats(raw: Dict[str, Any]) -> Dict[str, Any]:
    """和 format.py 里同名函数保持一致的口径。"""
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
        "died_rate": died / raids if raids else 0.0,
        "kd": (kills / died) if died else None,
        "streak": pick("LongestWinStreak"),
    }


def available() -> bool:
    """卡片功能是否可用（需要 Pillow）。"""
    return True


# ------------------------------------------------------------ 邪教圈卡片


def _text_width(draw: ImageDraw.ImageDraw, s: str, font) -> float:
    """兼容老版本 Pillow（没有 textlength）。"""
    try:
        return float(draw.textlength(s, font=font))
    except Exception:  # noqa: BLE001
        return float(font.getbbox(s)[2])


def _truncate(draw: ImageDraw.ImageDraw, s: str, font, max_w: int) -> str:
    """按像素宽度截断，超出补省略号。"""
    if max_w <= 0 or _text_width(draw, s, font) <= max_w:
        return s
    while len(s) > 1 and _text_width(draw, s + "…", font) > max_w:
        s = s[:-1]
    return s + "…"


def _wrap_lines(draw, s: str, font, max_w: int, max_lines: int = 2):
    """按字符折行，返回最多 max_lines 行。用于完整显示物品全名。"""
    if _text_width(draw, s, font) <= max_w:
        return [s]
    lines, cur = [], ""
    for ch in s:
        if _text_width(draw, cur + ch, font) <= max_w or not cur:
            cur += ch
            continue
        lines.append(cur)
        cur = ch
        if len(lines) == max_lines - 1:
            break
    rest = s[sum(len(x) for x in lines):]
    if rest:
        lines.append(_truncate(draw, rest, font, max_w) if len(lines) >= max_lines else rest)
    return lines[:max_lines]


def _money(v) -> str:
    try:
        return format(int(v), ",")
    except (TypeError, ValueError):
        return str(v)


_RUB_CACHE: Dict[str, bool] = {}

# 能画 ₽ 的字体。主字体（微软雅黑等 CJK 字体）往往缺这个字形，
# 所以单独找一个只用来画符号的字体，数字仍用主字体。
_RUB_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/seguisym.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/tahoma.ttf",
]
_money_font_cache: Dict[int, Any] = {}


def _rub_ok(font) -> bool:
    """这个字体有没有 ₽（U+20BD）。拿私用区字符做对照判断是不是缺字方块。"""
    key = "%s:%s" % (getattr(font, "path", "?"), getattr(font, "size", "?"))
    if key not in _RUB_CACHE:
        try:
            # ImagingCore 不吃 .tobytes()，用 bytes() 拿原始位图
            _RUB_CACHE[key] = bytes(font.getmask("₽")) != bytes(font.getmask("\ue000"))
        except Exception:  # noqa: BLE001 - 探测失败就当不支持
            _RUB_CACHE[key] = False
    return _RUB_CACHE[key]


def _rub_font(size: int):
    """挑一个能画 ₽ 的字体（按字号缓存）。找不到返回 None。"""
    if size in _money_font_cache:
        return _money_font_cache[size]
    found = None
    for path in _RUB_FONT_CANDIDATES:
        try:
            candidate = ImageFont.truetype(path, size)
        except Exception:  # noqa: BLE001 - 字体不存在就试下一个
            continue
        if _rub_ok(candidate):
            found = candidate
            break
    _money_font_cache[size] = found
    return found


def _money_rub(v) -> str:
    """卢布金额：符号在前 + 千分位。"""
    return "₽" + _money(v)


# 卢布符号固定用白色，不跟随模式配色
_RUB_COLOR = (255, 255, 255)
# 符号和数字之间留一点空，贴太紧会糊成一团
_RUB_GAP = 4


def _text_rub(draw, xy, s: str, font, fill, anchor: str = "la") -> None:
    """画可能含 ₽ 的金额文本。

    两件事：
      1. 主字体缺 ₽ 字形时，把符号切到备用字体上画；
      2. 符号固定白色，不跟随传进来的配色。

    按锚点先量出总宽再依次推进，所以右对齐、居中都不会错位。
    """
    if "₽" not in s:
        _text(draw, xy, s, font, fill, anchor)
        return

    rub_font = font if _rub_ok(font) else _rub_font(getattr(font, "size", 20))
    if rub_font is None:  # 实在找不到能画 ₽ 的字体，退回文字
        _text(draw, xy, s.replace("₽", "卢布 "), font, fill, anchor)
        return

    runs: list = []
    buf = ""
    for ch in s:
        if ch == "₽":
            if buf:
                runs.append((buf, font, fill))
                buf = ""
            runs.append((ch, rub_font, fill))
        else:
            buf += ch
    if buf:
        runs.append((buf, font, fill))

    total = sum(_text_width(draw, text, f) for text, f, _c in runs)
    total += _RUB_GAP * sum(1 for text, _f, _c in runs if text == "₽")
    x, y = xy
    horizontal, vertical = anchor[0], anchor[1] if len(anchor) > 1 else "a"
    if horizontal == "r":
        x -= total
    elif horizontal == "m":
        x -= total / 2

    # 关键：两段文字用的是不同字体，ascent 不一样。如果按「上伸部对齐」画，
    # 备用字体里的 ₽ 就会整体偏上/偏下。这里统一换算成基线，再全部按基线画，
    # 数字和符号才会落在同一条线上（这是 Linux 上符号跑高了的根因）。
    ascent, descent = font.getmetrics()
    if vertical == "a":
        baseline = y + ascent
    elif vertical == "m":
        baseline = y + (ascent - descent) / 2
    elif vertical == "s":
        baseline = y
    elif vertical == "b":
        baseline = y - descent
    else:  # "t" 等不常用锚点，按上伸部近似
        baseline = y + ascent

    for text, f, color in runs:
        _text(draw, (x, baseline), text, f, color, "ls")
        x += _text_width(draw, text, f)
        if text == "₽":
            x += _RUB_GAP


def _mix(color, other, t: float):
    """线性混色，用来从面板色里调出一层更亮的底。"""
    return tuple(int(color[i] + (other[i] - color[i]) * t) for i in range(3))


def _draw_circle_single_plan(
    draw, palette, row, *, left, right, font_regular, font_bold, f_head, f_small
) -> None:
    """只算一种件数时的版面：大标题 + 四个数据块 + 单件明细。

    只有一行的时候表格排版会让卡片空掉一大半，这里换成信息密度更高的版式。
    """
    f_name = load_font(36, bold=True, override=font_bold)
    f_count = load_font(26, bold=True, override=font_bold)
    f_label = load_font(19, override=font_regular)
    f_value = load_font(32, bold=True, override=font_bold)
    f_part = load_font(21, override=font_regular)

    top, bottom = 168, 402
    draw.rounded_rectangle(
        [left, top, right, bottom],
        radius=18,
        fill=palette.panel,
        outline=palette.accent,
        width=2,
    )

    names = row.get("names") or []
    if len(names) == 1:
        title = names[0][0]
    elif names:
        title = " + ".join(n for n, _ in names[:2])
        if len(names) > 2:
            title += " 等 %d 种" % len(names)
    else:
        title = "无解"
    # 全名优先：先缩字号，缩到下限仍在可用宽度内就保持单行
    title, title_font = _fit_text(draw, title, right - left - 170, 36, bold=True, min_size=18)
    _text(draw, (left + 32, top + 26), title, title_font, palette.text)
    _text(
        draw,
        (right - 32, top + 34),
        "×%d" % int(row.get("count") or 1),
        f_count,
        palette.accent,
        anchor="ra",
    )

    inner = _mix(palette.panel, (255, 255, 255), 0.10)
    stats = [
        ("献祭基准", _money_rub(row.get("base")), _RUB_COLOR),
        ("购买成本", _money_rub(row.get("cost")), _RUB_COLOR),
        ("节省", _money_rub(row.get("saved")), _RUB_COLOR),
        ("价值倍率", "%.1f×" % float(row.get("ratio") or 0.0), palette.text),
    ]
    gap = 16
    col_w = ((right - left) - 64 - gap * 3) // 4
    sy = top + 96
    sh = 104
    for i, (label, value, color) in enumerate(stats):
        x0 = left + 32 + i * (col_w + gap)
        draw.rounded_rectangle([x0, sy, x0 + col_w, sy + sh], radius=12, fill=inner)
        _text(draw, (x0 + 16, sy + 12), label, f_label, palette.text_dim)
        _text_rub(draw, (x0 + 16, sy + 42), value, f_value, color)

    dy = bottom + 34
    _text(draw, (left, dy), "单件明细", f_head, palette.text_dim)
    dy += 40
    for part in row.get("parts") or []:
        mark = "商人" if part.get("source") == "trader" else "跳蚤"
        line = "%s　×%d　基准 %s　%s %s" % (
            part.get("name", ""),
            int(part.get("n") or 1),
            _money_rub(part.get("base")),
            mark,
            _money_rub(part.get("cost")),
        )
        line = _truncate(draw, line, f_part, right - left - 20)
        _text_rub(draw, (left + 24, dy), line, f_part, palette.text_dim)
        dy += 34


def _draw_circle_groups(
    draw,
    palette,
    groups: List[Dict[str, Any]],
    *,
    left: int,
    right: int,
    top: int,
    bottom: int,
    font_regular: Optional[str],
    font_bold: Optional[str],
) -> None:
    """两个目标（35 万档 / 40 万档）左右分栏，各自给出最优解。"""
    f_label = load_font(22, bold=True, override=font_bold)
    f_hours = load_font(17, override=font_regular)
    f_name = load_font(21, override=font_regular)
    f_cost = load_font(30, bold=True, override=font_bold)
    f_save = load_font(20, bold=True, override=font_bold)
    f_small = load_font(16, override=font_regular)

    gap = 26
    col_w = (right - left - gap) // 2
    inner = _mix(palette.panel, (255, 255, 255), 0.08)

    for index, group in enumerate(groups[:2]):
        x0 = left + index * (col_w + gap)
        x1 = x0 + col_w
        rows = group.get("rows") or []
        draw.rounded_rectangle(
            [x0, top, x1, bottom],
            radius=18,
            fill=inner,
            outline=palette.accent,
            width=2,
        )
        _text_rub(draw, (x0 + 22, top + 16), str(group.get("label") or ""), f_label, palette.accent)
        _text(
            draw,
            (x0 + 22, top + 48),
            str(group.get("hours") or ""),
            f_hours,
            palette.text_dim,
        )

        if not rows:
            _text(draw, (x0 + 22, top + 92), "无解", f_name, palette.text_dim)
            continue

        best = next((r for r in rows if r.get("best")), rows[0])
        y = top + 84
        _text(
            draw,
            (x0 + 22, y),
            "献祭 %d 件" % int(best.get("count") or 0),
            f_label,
            palette.text,
        )
        y += 34

        names = best.get("names") or []
        label = " + ".join("%s×%d" % (n, c) for n, c in names[:2])
        if len(names) > 2:
            label += " 等 %d 种" % len(names)
        for line in _wrap_lines(draw, label, f_name, col_w - 44, 2):
            _text(draw, (x0 + 22, y), line, f_name, palette.text)
            y += 27

        y += 10
        _text(draw, (x0 + 22, y), "预计成本", f_hours, palette.text_dim)
        _text_rub(
            draw,
            (x0 + 22, y + 22),
            _money_rub(best.get("cost")),
            f_cost,
            _RUB_COLOR,
        )
        y += 66
        _text_rub(
            draw,
            (x0 + 22, y),
            "省 " + _money_rub(best.get("saved")),
            f_save,
            palette.accent,
        )
        _text_rub(
            draw,
            (x0 + 22, y + 30),
            "基准 " + _money_rub(best.get("base")) + "　%.1f 倍" % float(best.get("ratio") or 0),
            f_small,
            palette.text_dim,
        )

        y += 62
        _text(draw, (x0 + 22, y), "各件数成本", f_small, palette.text_dim)
        y += 22
        others = [r for r in rows if r is not best]
        if others:
            text_line = "　".join(
                "%d 件 %s" % (int(r.get("count") or 0), _money_rub(r.get("cost")))
                for r in others
            )
            for line in _wrap_lines(draw, text_line, f_small, col_w - 44, 3):
                _text_rub(draw, (x0 + 22, y), line, f_small, palette.text_dim)
                y += 20
        else:
            _text(draw, (x0 + 22, y), "—", f_small, palette.text_dim)


def build_circle_card(
    *,
    mode_key: str,
    mode_label: str,
    threshold: int,
    subtitle: str,
    rows: List[Dict[str, Any]],
    built: str = "",
    font_regular: Optional[str] = None,
    font_bold: Optional[str] = None,
    groups: Optional[List[Dict[str, Any]]] = None,
) -> bytes:
    """邪教圈献祭推荐卡片，返回 PNG 字节。

    rows 结构见 circle.summary_rows()：
        {"count": int, "names": [(名, 份数)], "cost": int, "base": int,
         "saved": int, "ratio": float, "best": bool}
    """
    palette = MODE_PALETTES.get(mode_key, DEFAULT_PALETTE)
    card = _gradient((CARD_W, CARD_H), palette.top, palette.bottom).convert("RGBA")

    # 斜向条纹，和玩家卡片保持同一质感
    stripes = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(stripes)
    for x in range(-CARD_H, CARD_W, 46):
        sdraw.polygon(
            [(x, CARD_H), (x + 22, CARD_H), (x + 22 + CARD_H, 0), (x + CARD_H, 0)],
            fill=(255, 255, 255, 6),
        )
    card = Image.alpha_composite(card, stripes)

    # 左上角落一团同色光晕
    glow_rgb, glow_mask = _radial_glow((560, 560), palette.glow, 300)
    glow_layer = Image.new("RGBA", (560, 560), glow_rgb + (255,))
    card.paste(glow_layer, (-150, 30), glow_mask)

    draw = ImageDraw.Draw(card)
    f_title = load_font(44, bold=True, override=font_bold)
    f_sub = load_font(21, override=font_regular)
    f_head = load_font(19, bold=True, override=font_bold)
    f_row = load_font(24, override=font_regular)
    f_num = load_font(23, bold=True, override=font_bold)
    f_small = load_font(17, override=font_regular)

    left, right = 56, CARD_W - 56

    _text(draw, (left, 44), "邪教圈献祭推荐", f_title, palette.text)
    _text_rub(draw, (left, 108), subtitle, f_sub, palette.text_dim)

    tag = MODE_TAG.get(mode_key, mode_label)
    tag_w = int(_text_width(draw, tag, f_head)) + 36
    draw.rounded_rectangle(
        [right - tag_w, 42, right, 88],
        radius=14,
        fill=palette.panel,
        outline=palette.accent,
        width=2,
    )
    _text(draw, (right - tag_w / 2, 65), tag, f_head, palette.accent, anchor="mm")

    if groups:
        _draw_circle_groups(
            draw,
            palette,
            groups,
            left=left,
            right=right,
            top=150,
            bottom=602,
            font_regular=font_regular,
            font_bold=font_bold,
        )
    elif len(rows) == 1:
        _draw_circle_single_plan(
            draw,
            palette,
            rows[0],
            left=left,
            right=right,
            font_regular=font_regular,
            font_bold=font_bold,
            f_head=f_head,
            f_small=f_small,
        )
    else:
        # 表头
        head_y = 188
        _text(draw, (96, head_y), "件数", f_head, palette.text_dim, anchor="mm")
        _text(draw, (170, head_y), "献祭物品", f_head, palette.text_dim, anchor="lm")
        _text(draw, (900, head_y), "购买成本", f_head, palette.text_dim, anchor="rm")
        _text(draw, (1128, head_y), "节省", f_head, palette.text_dim, anchor="rm")

        y = 232
        step = 74
        for row in rows:
            best = bool(row.get("best"))
            if best:
                draw.rounded_rectangle(
                    [left - 18, y - 32, right + 18, y + 32],
                    radius=16,
                    fill=palette.panel,
                    outline=palette.accent,
                    width=2,
                )
            color = palette.accent if best else palette.text
            dim = palette.accent if best else palette.text_dim

            _text(draw, (96, y), "%d 件" % int(row.get("count") or 0), f_row, color, anchor="mm")

            names = row.get("names") or []
            if len(names) == 1:
                label = "%s ×%d" % (names[0][0], names[0][1])
            elif names:
                label = " + ".join("%s×%d" % (n, c) for n, c in names[:2])
                if len(names) > 2:
                    label += " 等 %d 种" % len(names)
            else:
                label = "无解"
            # 名字完整显示：先缩字号，还放不下就折成两行
            name_font = f_row
            if _text_width(draw, label, name_font) > 560:
                if _text_width(draw, label, load_font(20, override=font_regular)) <= 560:
                    name_font = load_font(20, override=font_regular)
            name_lines = _wrap_lines(draw, label, name_font, 560, 2)
            if len(name_lines) == 1:
                _text(draw, (170, y), name_lines[0], name_font, color, anchor="lm")
            else:
                _text(draw, (170, y - 16), name_lines[0], name_font, color, anchor="lm")
                _text(draw, (170, y + 16), name_lines[1], name_font, color, anchor="lm")

            _text_rub(draw, (900, y), _money_rub(row.get("cost")), f_num, _RUB_COLOR, "rm")
            _text_rub(
                draw,
                (1128, y),
                "省 " + _money_rub(row.get("saved")),
                f_num,
                _RUB_COLOR,
                "rm",
            )
            y += step


    foot = "数据来源 tarkov.dev"
    if built:
        foot += "　·　行情 " + built
    _text(draw, (left, 634), foot, f_small, palette.text_dim)
    _text(draw, (right, 634), "节省 = 基准价值 − 购买成本", f_small, palette.text_dim, anchor="ra")

    buf = io.BytesIO()
    card.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
