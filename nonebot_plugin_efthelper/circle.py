"""邪教圈（Cultist Circle）献祭推荐。

全部是纯计算与渲染，不依赖 NoneBot，方便单独跑和单测。

机制（社区/wiki 实测口径）：
  最多献祭 5 件，游戏累加每件物品的「基准价格」（basePrice，不是跳蚤价），
  合计落到哪一档决定奖励池与仪式耗时：

      0 – 350,000      12 小时
      ≥ 350,001        14 小时（稀有战利品概率大增）
      ≥ 400,000        14 小时 + 奖励池升级（工艺物/任务物概率更高）

推荐目标：给定阈值 T 和件数 k，选 k 件（允许重复）使
    Σ basePrice ≥ T   且   Σ 获取成本 最小。

可购性口径：跳蚤市场有价格即可购，不做额外白名单。
获取成本取 min(跳蚤价, 最便宜商人价)，并在结果里标注来源。

实测校准（2026-11-28，PVE）：
    4 × LM KC-130 飞机模型（单件基准 90,566，合计 362,264）→ 游戏内 14 小时。
    这一次验证了三件事：
      · basePrice 就是圈子累加的那个数（不是跳蚤价）；
      · ≥350,001 落 14 小时档没错；
      · 同一件物品重复放多份是允许的（4 份同型号照样生效）。
    注意成本口径仍不可靠：tarkov.dev 的跳蚤价常被单个低价挂单带偏
    （实测「奇怪物语海报」24h 最低 11,111 / 均价 67,443 /
    玩家实际看到 180,000 起），所以「省了多少」只能当参考量级。
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations_with_replacement
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# 献祭件数上限（游戏硬限制）
MAX_ITEMS = 5

# 推荐默认阈值：400,000 档同时拿到 6 小时和 25% 任务物加成
DEFAULT_THRESHOLD = 400_000

# 跳蚤价的垃圾值下限。tarkov.dev 里无市场的物品价格会被写成 1，
# 直接参与计算会推荐出一堆 1₽ 的假货。
MIN_SANE_PRICE = 100

# 阈值 -> (耗时描述, 一句话收益)
#
# 口径来自 SPT 4.1.2 的 configs/hideout.json → cultistCircle.craftTimeThresholds：
#   1 ~ 350,000      → 43,200 秒（12 小时）
#   350,001 ~ 399,999 → 50,400 秒（14 小时）
#   ≥ 400,000        → 50,400 秒（14 小时）
# 也就是说只有 12 小时和 14 小时两档；400,000 以上换的是奖励池（工艺物/任务物
# 概率提升），不是耗时。旧版 wiki 的 2/3/4/5/8 小时阶梯在新版里已经不存在。
TIERS: List[Tuple[int, str, str]] = [
    (400_000, "14 小时", "高价档：藏身处工艺物/任务物概率更高"),
    (350_001, "14 小时", "稀有战利品概率大增"),
    (0, "12 小时", "常规奖励"),
]

# 两个推荐目标：14 小时档的起步值和高价档的分界
LOW_TARGET = 350_001
HIGH_TARGET = 400_000


@dataclass(frozen=True)
class Candidate:
    """一件可用于献祭的物品。"""

    tpl: str
    name: str
    base: int    # 献祭可提供的基准价值
    price: int   # 实际获取成本
    source: str  # "flea" 跳蚤 / "trader" 商人

    @property
    def ratio(self) -> float:
        return self.base / self.price if self.price else 0.0


@dataclass(frozen=True)
class Plan:
    """一个 k 件方案。items 是 ((Candidate, 份数), ...)。"""

    count: int
    items: Tuple[Tuple[Candidate, int], ...]
    base_total: int
    cost_total: int

    @property
    def saved(self) -> int:
        return self.base_total - self.cost_total

    @property
    def ratio(self) -> float:
        return self.base_total / self.cost_total if self.cost_total else 0.0


# ---------------------------------------------------------------- 数据准备


def make_candidates(items: Iterable[Dict]) -> List[Candidate]:
    """把 api 层给的扁平 dict 列表转成可计算候选。

    每项需要 tpl / name / base / flea / trader 五个字段。
    跳蚤无价的物品直接丢掉（用户口径：跳蚤有价即可购）。
    """
    out: List[Candidate] = []
    seen = set()
    for it in items:
        tpl = it.get("tpl") or ""
        if not tpl or tpl in seen:
            continue
        base = int(it.get("base") or 0)
        flea = int(it.get("flea") or 0)
        trader = int(it.get("trader") or 0)
        if base <= 0 or flea < MIN_SANE_PRICE:
            continue
        prices: List[Tuple[int, str]] = [(flea, "flea")]
        if 0 < trader < flea:
            prices.append((trader, "trader"))
        price, source = min(prices)
        if price <= 0:
            continue
        seen.add(tpl)
        out.append(
            Candidate(
                tpl=tpl,
                name=str(it.get("name") or tpl),
                base=base,
                price=price,
                source=source,
            )
        )
    return out


# ---------------------------------------------------------------- 求解


def _solve_one(
    cands: Sequence[Candidate],
    target: int,
    k: int,
    pool: int,
    max_same: int = 0,
    price_factor: float = 1.0,
    price_step: float = 0.0,
) -> Optional[Plan]:
    """恰好 k 件、合计 ≥ target、成本最低的方案。

    单件必须能提供 target/k 的价值才有资格入选——否则塞满 k 件也够不着阈值，
    这个剪枝把候选从几千件压到几十件。之后在按性价比排序的前 pool 件里
    枚举可重复组合，规模可控（pool=30、k=5 时约 28 万种）。
    """
    if k <= 0 or target <= 0:
        return None
    need = -(-target // k)  # 向上取整

    # 件数越多，越要把便宜的挂单吃光，所以单价的保守系数随件数递增：
    #   factor(k) = price_factor + price_step * (k - 1)
    # 同一件数下系数是常数，不会改变候选之间的相对排序。
    factor = price_factor + price_step * (k - 1)
    if factor > 1:
        cands = [
            Candidate(
                tpl=c.tpl,
                name=c.name,
                base=c.base,
                price=max(1, int(round(c.price * factor))),
                source=c.source,
            )
            for c in cands
        ]

    usable = [c for c in cands if c.base >= need]
    if not usable:
        return None
    usable.sort(key=lambda c: c.ratio, reverse=True)
    usable = usable[:pool]
    # 允许同一件物品重复献祭，所以 k 件能凑出的上限是「最大单件基准 × k」，
    # 不是「前 k 大不同物品之和」——写错会把整档方案误判成无解。
    if max(c.base for c in usable) * k < target:
        return None

    best: Optional[Plan] = None
    for combo in combinations_with_replacement(usable, k):
        # max_same>0 时限制同一件物品最多出现几次；不限的话最优解几乎总是
        # 「同一件买 k 份」，因为重复允许时性价比最高的那件永远赢
        if max_same and _max_run(combo) > max_same:
            continue
        base_total = 0
        for c in combo:
            base_total += c.base
        if base_total < target:
            continue
        cost_total = 0
        for c in combo:
            cost_total += c.price
        if best is not None and cost_total >= best.cost_total:
            continue
        best = Plan(count=k, items=_group(combo), base_total=base_total, cost_total=cost_total)
    return best


def _max_run(combo: Sequence[Candidate]) -> int:
    """组合里同一件物品连续出现的最大长度（combinations_with_replacement 是有序的）。"""
    longest = run = 1
    for i in range(1, len(combo)):
        run = run + 1 if combo[i].tpl == combo[i - 1].tpl else 1
        longest = max(longest, run)
    return longest


def _group(combo: Sequence[Candidate]) -> Tuple[Tuple[Candidate, int], ...]:
    """把组合合并成 (物品, 份数)，保持首次出现顺序。"""
    order: List[Candidate] = []
    counts: Dict[str, int] = {}
    for c in combo:
        if c.tpl not in counts:
            order.append(c)
            counts[c.tpl] = 0
        counts[c.tpl] += 1
    return tuple((c, counts[c.tpl]) for c in order)


def solve_all(
    cands: Sequence[Candidate],
    target: int,
    max_items: int = MAX_ITEMS,
    pool: int = 30,
    max_same: int = 0,
    price_factor: float = 1.0,
    price_step: float = 0.0,
) -> List[Plan]:
    """算出 1..max_items 件的最佳方案，返回按件数升序的列表（无解的跳过）。"""
    plans: List[Plan] = []
    for k in range(1, max_items + 1):
        plan = _solve_one(cands, target, k, pool, max_same, price_factor, price_step)
        if plan is not None:
            plans.append(plan)
    return plans


def solve_k(
    cands: Sequence[Candidate],
    target: int,
    k: int,
    pool: int = 30,
    max_same: int = 0,
    price_factor: float = 1.0,
    price_step: float = 0.0,
) -> Optional[Plan]:
    """只算「恰好 k 件」这一种方案（/eftcircle 指定件数时用）。"""
    return _solve_one(cands, target, k, pool, max_same, price_factor, price_step)


def render_usage() -> str:
    return (
        "📖 /eftcircle 用法\n"
        "\n"
        "　/eftcircle <模式>\n"
        "\n"
        "模式：\n"
        "　pvp　→ PvP 正式服\n"
        "　pvps → PvP 赛季\n"
        "　pve　→ PvE\n"
        "\n"
        "直接给出两个阈值下的最优解：\n"
        "　≥ ₽350,001（14 小时档）\n"
        "　≥ ₽400,000（高价档）\n"
        "\n"
        "示例：/eftcircle pve"
    )


def best_plan(plans: Sequence[Plan]) -> Optional[Plan]:
    """成本最低的那个方案。"""
    if not plans:
        return None
    return min(plans, key=lambda p: (p.cost_total, p.count))


def best_value(plans: Sequence[Plan]) -> Optional[Plan]:
    """性价比最高的方案（基准/成本最大）。

    成本最低不等于最划算：多花一点卢布换更多基准价值往往更值，
    所以默认推荐的是这个，而不是最便宜的那个。
    """
    if not plans:
        return None
    return max(plans, key=lambda p: (p.ratio, -p.cost_total))


# ---------------------------------------------------------------- 渲染


def tier_of(base_total: int) -> Tuple[str, str]:
    """按合计价值查档位，返回 (耗时, 收益说明)。"""
    for floor, hours, note in TIERS:
        if base_total >= floor:
            return hours, note
    return TIERS[-1][1], TIERS[-1][2]


def _wan(value: int) -> str:
    """大数字加千分位。"""
    return format(int(value), ",")


def _rub(value: int) -> str:
    """卢布金额：符号在前 + 千分位。"""
    return "₽" + _wan(value)


def _render_one_group(target: int, plans: Sequence[Plan]) -> List[str]:
    """单个目标下的一段文案。"""
    hours, note = tier_of(target)
    lines: List[str] = [f"▍目标 ≥ {_rub(target)}（{hours}档 · {note}）"]
    if not plans:
        lines.append("❌ 当前数据下算不出可达标的方案")
        return lines

    top = best_value(plans)
    assert top is not None
    lines.append(f"★ 最有性价比：献祭 {top.count} 件")
    for cand, n in top.items:
        tag = "商人" if cand.source == "trader" else "跳蚤"
        lines.append(
            f"　{cand.name} ×{n}"
            f"（单件基准 {_rub(cand.base)} / {tag} {_rub(cand.price)}）"
        )
    lines.append(
        f"　合计基准 {_rub(top.base_total)} ｜ 成本 {_rub(top.cost_total)}"
        f" ｜ 省 {_rub(top.saved)}（{top.ratio:.1f} 倍）"
    )

    others = [p for p in plans if p is not top]
    if others:
        lines.append("　其他件数：")
        for plan in others:
            detail = " + ".join(f"{c.name}×{n}" for c, n in plan.items)
            lines.append(
                f"　　{plan.count} 件　成本 {_rub(plan.cost_total)}"
                f"　省 {_rub(plan.saved)}　{detail}"
            )
    return lines


def render_groups(
    groups: Sequence[Tuple[int, Sequence[Plan]]],
    mode_label: str,
    *,
    now: str = "",
) -> str:
    """把多个目标（如 35 万档 / 40 万档）分别渲染成聊天气泡文本。"""
    lines: List[str] = [f"🔮 邪教圈献祭推荐 · {mode_label}"]
    for index, (target, plans) in enumerate(groups):
        lines.append("")
        if index:
            lines.append("")
        lines.extend(_render_one_group(target, plans))

    lines.append("")
    lines.append("　同一种物品要买多件时注意跳蚤挂单量，买不到就换一批")
    if now:
        lines.append(f"　行情时间：{now}")
    return "\n".join(lines)


def render(plans: Sequence[Plan], mode_label: str, target: int, *, now: str = "") -> str:
    """单目标渲染（保留兼容）。"""
    return render_groups([(target, plans)], mode_label, now=now)


def summary_rows(plans: Sequence[Plan]) -> List[Dict[str, Any]]:
    """给卡片渲染用的扁平结构（card.py 不 import 本模块，避免循环依赖）。"""
    top = best_value(plans)
    return [
        {
            "count": p.count,
            "names": [(c.name, n) for c, n in p.items],
            "parts": [
                {"name": c.name, "n": n, "base": c.base, "cost": c.price, "source": c.source}
                for c, n in p.items
            ],
            "cost": p.cost_total,
            "base": p.base_total,
            "saved": p.saved,
            "ratio": p.ratio,
            "best": p is top,
        }
        for p in plans
    ]
