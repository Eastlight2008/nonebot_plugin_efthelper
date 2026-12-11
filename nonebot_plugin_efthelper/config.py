"""插件配置。

所有配置项都可以通过 NoneBot 的 `.env` 文件或环境变量覆盖，
例如在 `.env` 里写 `EFT_CACHE_TTL=3600`。
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, Field


def _default_cache_dir() -> Path:
    """优先用 nonebot-plugin-localstore；没装就退回到 ./cache/eft。"""
    try:
        from nonebot import require

        require("nonebot_plugin_localstore")
        import nonebot_plugin_localstore as store  # type: ignore

        return Path(store.get_plugin_cache_dir("nonebot_plugin_efthelper"))
    except Exception:
        return Path(os.getcwd()) / "cache" / "eft"


class EftConfig(BaseModel):
    """插件运行配置。"""

    eft_cache_dir: Path = Field(
        default_factory=_default_cache_dir,
        description="静态数据缓存目录（等级表、成就名对照表）",
    )
    eft_cache_ttl: int = Field(
        default=7 * 24 * 3600,
        description="静态数据缓存有效期（秒）。默认 7 天；设为 0 表示永不过期",
    )
    eft_connect_timeout: float = Field(
        default=10.0,
        description="HTTP 连接超时（秒）",
    )
    eft_interactive_timeout: float = Field(
        default=25.0,
        description=(
            "交互类请求的超时（秒）：服务器状态、玩家资料。"
            "tarkov.dev 会偶发挂起，这个值直接决定用户最长等多久"
        ),
    )
    eft_static_timeout: float = Field(
        default=150.0,
        description=(
            "静态数据下载的超时（秒）。json.tarkov.dev 的 items 端点有 17MB，"
            "慢的时候要几十秒，所以给得很宽"
        ),
    )
    eft_read_timeout: float = Field(
        default=60.0,
        description="HTTP 客户端的默认读取超时（秒），上面两项没覆盖到的请求用它",
    )
    eft_max_retries: int = Field(
        default=3,
        description="请求的最大重试次数。tarkov.dev 的 CDN 偶尔会抽风",
    )
    eft_interactive_retries: int = Field(
        default=2,
        description=(
            "交互类请求的重试次数。设太大最坏情况会等很久，"
            "所以比静态下载少一次"
        ),
    )
    eft_render_timeout: float = Field(
        default=35.0,
        description=(
            "立绘渲染请求的超时（秒）。imagemagic 服务响应偏慢，"
            "但超过半分钟基本就是挂了，没必要让用户继续等"
        ),
    )
    eft_render_retries: int = Field(
        default=1,
        description="立绘请求的重试次数。拿不到图只是少张图，不值得反复重试",
    )
    eft_send_image: bool = Field(
        default=True,
        description="是否附带发送角色立绘",
    )
    eft_card_enabled: bool = Field(
        default=True,
        description=(
            "把资料文字和立绘合成一张「玩家卡片」发送（背景配色随 USEC/BEAR 阵营变化）。"
            "需要 Pillow；不可用时自动退回「文字 + 立绘」两条消息"
        ),
    )
    eft_also_send_text: bool = Field(
        default=False,
        description="卡片模式下是否额外再发一条纯文字（方便复制、也照顾读屏）",
    )
    eft_card_max_achievements: int = Field(
        default=6,
        description="卡片上最多展开几个成就名",
    )
    eft_max_render_url: int = Field(
        default=8000,
        description=(
            "立绘 URL 长度上限。原版 stash 硬编码 2048，"
            "导致装备复杂的角色（实测 2157 字符）会被静默跳过；"
            "QQ 侧没有这个限制，所以放宽"
        ),
    )
    eft_webp_to_png: bool = Field(
        default=True,
        description="把立绘从 WebP 转成 PNG 再发送（需要 Pillow）。部分 QQ 客户端不认 WebP",
    )
    eft_profile_cache_ttl: int = Field(
        default=3600,
        description=(
            "玩家资料的本地缓存有效期（秒）。上游资料靠志愿者扫描上传、更新很慢，"
            "重复查询走缓存可以秒回并减少对 tarkov.dev 的压力。设为 0 表示永不过期"
        ),
    )
    eft_profile_stale_ok: bool = Field(
        default=True,
        description=(
            "上游拉取失败时，是否回退到过期的本地缓存。"
            "开着的话上游挂了还能出旧数据，只是卡片上的「数据更新」会显示实际时间"
        ),
    )
    eft_profile_refresh_enabled: bool = Field(
        default=True,
        description=(
            "定时预热玩家档案：每小时把最近查询过的号重新拉一遍，"
            "让用户查询永远命中缓存。需要 nonebot-plugin-apscheduler"
        ),
    )
    eft_profile_refresh_interval_hours: float = Field(
        default=1.0,
        description="档案预热的间隔（小时）",
    )
    eft_profile_refresh_max_accounts: int = Field(
        default=50,
        description="每轮预热最多刷新几个账号，防止请求量失控",
    )
    eft_profile_track_size: int = Field(
        default=200,
        description="最多记住多少个最近查询过的账号",
    )
    eft_index_enabled: bool = Field(
        default=True,
        description=(
            "启用昵称搜索。首次使用会下载约 67MB 的玩家索引并转成 SQLite"
            "（约 139MB 磁盘），之后查询走本地索引。"
            "关掉则 /player 只能按角色 ID 查询"
        ),
    )
    eft_index_ttl: int = Field(
        default=24 * 3600,
        description=(
            "玩家索引超过多久算过期（秒），默认 1 天——上游就是每天更新一次。"
            "定时任务据此判断要不要重建；用户查询不会因为过期就触发下载"
        ),
    )
    eft_index_refresh_enabled: bool = Field(
        default=True,
        description=(
            "定时更新昵称索引数据库。只在空闲时后台重建，"
            "用户查询永远不等下载。需要 nonebot-plugin-apscheduler"
        ),
    )
    eft_index_refresh_interval_hours: float = Field(
        default=24.0,
        description=(
            "昵称索引的更新间隔（小时）。注意单次 regular 索引下载有 67MB，"
            "别设得太频繁"
        ),
    )
    eft_index_timeout: float = Field(
        default=600.0,
        description="玩家索引下载超时（秒）。67MB 且 CDN 时快时慢，给得比较宽",
    )
    eft_index_wait_timeout: float = Field(
        default=60.0,
        description=(
            "昵称没搜到、且本地索引已过期时，先等索引更新再重搜的超时（秒）。"
            "超时会让用户稍后重试，但更新会在后台继续跑完"
        ),
    )
    eft_index_background_cooldown: int = Field(
        default=600,
        description=(
            "后台静默更新索引的最小间隔（秒）。防止每次查询都触发一次下载"
        ),
    )
    eft_index_max_candidates: int = Field(
        default=10,
        description="昵称命中多个账号时，最多列出几个候选",
    )
    eft_name_wait_timeout: float = Field(
        default=45.0,
        description=(
            "多候选时等待用户回复序号的时间（秒）。"
            "需要 nonebot-plugin-waiter，没装则直接列出候选让用户改用 ID"
        ),
    )
    eft_circle_high_threshold: int = Field(
        default=400_000,
        description=(
            "第二个推荐目标：400,000 以上换的是奖励池（藏身处工艺物/任务物概率更高），"
            "耗时仍是 14 小时。/eftcircle 会同时给出两个阈值下的最优解"
        ),
    )
    eft_circle_exclude_types: str = Field(
        default="",
        description=(
            "仪式圈放不进去的物品类别，逗号分隔（对应 tarkov.dev 的 item.types）。"
            "默认排除 keys：实测「TerraGroup 集团公寓钥匙」放不进仪式圈。"
            "留空表示不按类别排除"
        ),
    )
    eft_circle_price_factor: float = Field(
        default=1.0,
        description=(
            "买 1 件时的额外系数。单价本身已经按 avg24h/low24h 的差距估算过，"
            "这里默认 1.0；想整体再保守一点可以调大"
        ),
    )
    eft_circle_price_factor_step: float = Field(
        default=0.02,
        description=(
            "每多买一件，单价系数再加这么多（买得越多越会把便宜挂单吃光）。"
            "实测飞机模型买 4 件实际单价 45,000，估算走 42,829 × 1.06 = 45,400"
        ),
    )
    eft_circle_price_ttl: int = Field(
        default=6 * 3600,
        description=(
            "邪教圈献祭推荐用的物品行情缓存有效期（秒）。"
            "tarkov.dev 的价格本身是按天更新的，设太短只是白下 17MB"
        ),
    )
    eft_circle_default_threshold: int = Field(
        default=350_001,
        description=(
            "邪教圈献祭阈值。默认 350001 = 14 小时档（稀有战利品概率大增）；"
            "改成 400000 就是 6 小时档 + 25% 概率出任务/藏身处物品"
        ),
    )
    eft_circle_max_same_item: int = Field(
        default=0,
        description=(
            "同一件物品最多献祭几份。0 = 不限（数学最优解几乎总是「同一件买满」）。"
            "游戏内实测重复放同一件是允许的，所以默认不限；"
            "如果嫌推荐太单调可以设成 2 或 1"
        ),
    )
    eft_circle_max_items: int = Field(
        default=5,
        description="邪教圈最多献祭几件（游戏硬上限是 5）",
    )
    eft_circle_pool: int = Field(
        default=30,
        description=(
            "组合搜索的候选池大小。越大越接近最优解，但耗时按组合数增长"
            "（30 件搜 5 件约 28 万种组合）"
        ),
    )
    eft_circle_card_enabled: bool = Field(
        default=True,
        description=(
            "把献祭推荐渲染成图片卡片（需要 Pillow）。"
            "不可用或合成失败时自动退回纯文本"
        ),
    )
    eft_circle_also_send_text: bool = Field(
        default=False,
        description="卡片模式下是否额外再发一条纯文字（方便复制）",
    )
    eft_circle_warm_enabled: bool = Field(
        default=True,
        description=(
            "定时预热邪教圈方案：提前把三个模式算好放内存，用户查询直接命中。"
            "需要 nonebot-plugin-apscheduler"
        ),
    )
    eft_circle_warm_interval_minutes: float = Field(
        default=10.0,
        description=(
            "预热间隔（分钟）。重算本身只要 0.1 秒，"
            "真正的开销是 17MB 物品数据的下载，那个由 eft_circle_price_ttl 控制"
        ),
    )
    eft_circle_warm_on_start: bool = Field(
        default=True,
        description="启动时先预热一轮，不用等第一个 10 分钟周期",
    )
    eft_eftforge_enabled: bool = Field(
        default=True,
        description=(
            "玩家卡片优先用 eftforge 的 Atlas 接口取档案。"
            "它更新更快、自带全身立绘（Kitbash! 画的），还能省掉 tarkov.dev "
            "那 2MB 的成就名字表；不可用时自动回退 tarkov.dev"
        ),
    )
    eft_eftforge_base: str = Field(
        default="https://www.eftforge.com",
        description="eftforge 站点根地址",
    )
    eft_eftforge_key: str = Field(
        default="",
        description=(
            "可选的 Atlas key（X-Atlas-Key）。带上之后配额从每 IP 30 次/分"
            "升到 40 次/分，缓存也从 60 秒升到 10 分钟"
        ),
    )
    eft_eftforge_art_brightness: float = Field(
        default=0.85,
        description=(
            "eftforge 胸像的亮度系数（0~1，越小越暗）。"
            "游戏内直出的胸像很亮，铺在深色卡片上会显得突兀"
        ),
    )
    eft_eftforge_ttl: int = Field(
        default=600,
        description="eftforge 玩家档案的本地缓存有效期（秒）",
    )
    eft_eftforge_timeout: float = Field(
        default=20.0,
        description="eftforge 请求超时（秒）。它是第三方服务，超时要压短，挂了就回退",
    )
