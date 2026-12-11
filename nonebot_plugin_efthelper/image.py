"""立绘图片处理。

imagemagic 返回的是 WebP。部分 QQ 客户端（尤其是老版本）渲染 WebP 会有问题，
所以装了 Pillow 就转成 PNG 再发。
"""

from __future__ import annotations

import io
import logging
from typing import Optional

logger = logging.getLogger("nonebot_plugin_efthelper")


def webp_to_png(data: bytes) -> bytes:
    """把 WebP 转成 PNG。没装 Pillow 或转换失败就原样返回。"""
    try:
        from PIL import Image
    except ImportError:
        logger.debug("未安装 Pillow，立绘保持 WebP 格式")
        return data

    try:
        with Image.open(io.BytesIO(data)) as img:
            buf = io.BytesIO()
            img.convert("RGBA").save(buf, format="PNG", optimize=True)
            return buf.getvalue()
    except Exception as exc:  # noqa: BLE001 - 转换失败不该影响主流程
        logger.warning("WebP 转 PNG 失败，改用原始数据：%s", exc)
        return data


def dim_image(data: bytes, factor: float = 0.72) -> bytes:
    """按比例压暗图片，保留透明通道。Pillow 缺失或失败就原样返回。

    eftforge 的胸像是游戏内直出的亮图，铺在深色卡片上会「跳」出来，
    压暗一档才能和背景的冷色调融在一起。
    """
    if not data or not (0 < factor < 1):
        return data
    try:
        from PIL import Image, ImageEnhance
    except ImportError:
        logger.debug("未安装 Pillow，跳过压暗")
        return data

    try:
        with Image.open(io.BytesIO(data)) as img:
            rgba = img.convert("RGBA")
        dimmed = ImageEnhance.Brightness(rgba).enhance(factor)
        buf = io.BytesIO()
        dimmed.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception as exc:  # noqa: BLE001 - 压暗失败不该影响出图
        logger.warning("压暗立绘失败，改用原图：%s", exc)
        return data


def make_image_segment(data: bytes):
    """构造当前适配器能识别的图片消息段。

    返回 None 表示当前适配器不支持（调用方应降级为纯文本）。
    """
    # OneBot V11（QQ 最常见）
    try:
        from nonebot.adapters.onebot.v11 import MessageSegment as V11Segment

        return V11Segment.image(data)
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        logger.debug("构造 OneBot V11 图片段失败：%s", exc)

    # OneBot V12
    try:
        from nonebot.adapters.onebot.v12 import MessageSegment as V12Segment

        return V12Segment.image(data)
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        logger.debug("构造 OneBot V12 图片段失败：%s", exc)

    return None


def sniff_format(data: bytes) -> Optional[str]:
    """从文件头猜图片格式，用于日志排查。"""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:2] == b"\xff\xd8":
        return "jpeg"
    return None
