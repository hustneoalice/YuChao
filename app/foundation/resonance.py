"""共振条件。日线选股和实时监控共享相同指标与周期内比较。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..auth.monitor_tasks import TaskSymbol
from . import stock_monitor, ta
from .repo.market import dkx_series

# 名称、默认参数。无参数条件的值固定为 None。
CATALOG = {
    "DKX": {
        "long": ("多头状态", None),
        "dkx_recent": ("金叉后 N 根以内", 5),
        "dkx_up": ("双线向上", None),
        "dkx_gold": ("金叉", None),
        "dkx_death": ("死叉", None),
    },
    "KD": {
        "kd_below": ("死叉后仍在下方", None),
        "rising": ("K 值上升", None),
        "narrow": ("死叉后连续收窄 N 根", 2),
        "gap": ("0 < D−K ≤ N", 3),
        "k_low": ("K 值低于 N", 50),
        "kd_gold": ("金叉", None),
        "kd_death": ("死叉", None),
    },
    "MACD": {
        "red": ("红柱", None),
        "green": ("绿柱", None),
        "red_grow": ("红柱连续放大 N 根", 2),
        "red_shrink": ("红柱连续缩短 N 根", 2),
        "green_grow": ("绿柱连续放大 N 根", 2),
        "green_shrink": ("绿柱连续缩短 N 根", 2),
        "positive": ("DIF、DEA 均为正", None),
        "macd_gold": ("金叉", None),
        "macd_death": ("死叉", None),
    },
    "K线与 MACD": {
        "up_red": ("阳线＋红柱", None),
        "down_green": ("阴线＋绿柱", None),
        "up_green": ("阳线＋绿柱", None),
        "down_red": ("阴线＋红柱", None),
    },
}
LABELS = {key: spec for group in CATALOG.values() for key, spec in group.items()}
PERIODS = ("1", "5", "15", "30", "60", "D")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Condition(Model):
    key: str
    period: Literal["D", "1", "5", "15", "30", "60"] = "D"
    n: float | None = Field(default=None, gt=0, le=100)

    @model_validator(mode="after")
    def check(self):
        if self.key not in LABELS:
            raise ValueError("未知条件")
        default = LABELS[self.key][1]
        if self.n is None:
            self.n = default
        elif default is None or (self.key not in ("gap", "k_low") and not self.n.is_integer()):
            raise ValueError("请检查条件参数，根数必须为整数")
        return self


class Group(Model):
    op: Literal["all", "any"] = "all"
    conditions: list[Condition] = Field(min_length=1, max_length=30)


def compatible(keys):
    reds = {"red", "red_grow", "red_shrink", "up_red", "down_red", "macd_gold"}
    greens = {"green", "green_grow", "green_shrink", "up_green", "down_green", "macd_death"}
    conflicts = [
        (reds, greens),
        ({"up_red", "up_green"}, {"down_red", "down_green"}),
        ({"long", "dkx_gold"}, {"dkx_death"}),
        ({"kd_gold"}, {"kd_below", "gap", "kd_death", "narrow"}),
        ({"narrow", "rising"}, {"kd_death"}),
    ]
    for color, cross in [("red", "macd_gold"), ("green", "macd_death")]:
        conflicts.extend(
            [({color + "_grow"}, {color + "_shrink"}), ({cross}, {color + "_grow", color + "_shrink"})]
        )
    return not any(keys & a and keys & b for a, b in conflicts)


class Rule(Model):
    op: Literal["all", "any"] = "all"
    groups: list[Group] = Field(min_length=1, max_length=8)
    mode: Literal["live", "close", "both"] = "both"

    @property
    def periods(self):
        return {c.period for g in self.groups for c in g.conditions}

    @model_validator(mode="after")
    def check(self):
        for p in self.periods:
            required = set()
            for g in self.groups:
                keys = {c.key for c in g.conditions if c.period == p}
                if g.op == "all" or len(g.conditions) == 1:
                    if self.op == "all":
                        required.update(keys)
                    if not compatible(keys | required):
                        raise ValueError("同周期条件冲突，请取消互斥条件或改为任意满足")
        return self


class Scope(Model):
    name: str = Field(min_length=1, max_length=60)
    blocks: list[str] = Field(default_factory=list, max_length=150)
    groups: list[str] = Field(default_factory=list, max_length=20)


class Track(Scope):
    enabled: bool = True

    @model_validator(mode="after")
    def check(self):
        if not self.blocks and not self.groups:
            raise ValueError("赛道至少选择一个板块或自选分组")
        return self


class Strategy(Scope):
    tracks: list[str] = Field(default_factory=list, max_length=50)
    market: bool = False
    screen: Rule
    entry: Rule | None = None
    exit: Rule | None = None
    symbols: list[TaskSymbol] = Field(default_factory=list, max_length=500)
    enabled: bool = False
    push: bool = False

    @model_validator(mode="after")
    def check(self):
        if self.screen.periods != {"D"}:
            raise ValueError("筛选只支持日线")
        self.symbols = list({s.symbol: s for s in self.symbols}.values())
        if self.enabled and (not self.symbols or not (self.entry or self.exit)):
            raise ValueError("启用监控需要股票和至少一条进场或离场规则")
        return self


def _run(seq, test):
    count = 0
    for i in range(len(seq) - 1, 0, -1):
        if seq[i - 1] is None or not test(seq[i - 1], seq[i]):
            break
        count += 1
    return count


def _age(diff, sign):
    for i in range(len(diff) - 1, 0, -1):
        if diff[i - 1] is None:
            break
        if diff[i - 1] * sign <= 0 < diff[i] * sign:
            return len(diff) - 1 - i
    return None


def values(bars):
    if len(bars) < 35:
        return None
    close = [b["close"] for b in bars]
    kd = stock_monitor.kd_series(bars)
    k, d = kd[-1]
    delta = [x - y for x, y in kd]
    fast, slow = dkx_series(close)
    spread = [x - y for x, y in zip(fast, slow) if y is not None]
    dif, dea, h = ta.macd_series(close)
    death = _age(delta, -1)
    return {
        "date": bars[-1]["date"],
        "open": bars[-1].get("open"),
        "close": close[-1],
        "k": k,
        "d": d,
        "gap": d - k,
        "k_up": k > kd[-2][0],
        "death": death,
        "kd_gold": _age(delta, 1) == 0,
        "narrow": _run(delta, lambda x, y: x < y < 0) if death is not None else 0,
        "above": spread[-1] > 0,
        "strength": spread[-1] / slow[-1] * 100 if slow[-1] else 0,
        "dkx_up": fast[-1] > fast[-2] and slow[-1] > slow[-2],
        "dkx_age": _age(spread, 1),
        "dkx_death": _age(spread, -1) == 0,
        "hist": h[-1],
        "positive": dif[-1] > 0 and dea[-1] > 0,
        "macd_gold": h[-2] <= 0 < h[-1],
        "macd_death": h[-2] >= 0 > h[-1],
        "red_grow": _run(h, lambda a, b: 0 < a < b),
        "red_shrink": _run(h, lambda a, b: a > b > 0),
        "green_grow": _run(h, lambda a, b: b < a < 0),
        "green_shrink": _run(h, lambda a, b: a < b < 0),
    }


def check(c, v):
    if not v:
        return None
    key, n = c.key, c.n
    if key in CATALOG["K线与 MACD"]:
        if not v["open"]:
            return None
        up = v["close"] > v["open"] if key.startswith("up") else v["close"] < v["open"]
        return up and (v["hist"] > 0 if key.endswith("red") else v["hist"] < 0)
    if key == "long":
        return v["above"]
    if key == "dkx_gold":
        return v["dkx_age"] == 0
    if key == "dkx_recent":
        return v["dkx_age"] is not None and v["dkx_age"] <= n
    if key == "kd_below":
        return v["k"] < v["d"] and v["death"] is not None
    if key == "kd_death":
        return v["death"] == 0
    if key == "rising":
        return v["k_up"]
    if key == "gap":
        return 0 < v["d"] - v["k"] <= n
    if key == "k_low":
        return v["k"] < n
    if key == "red":
        return v["hist"] > 0
    if key == "green":
        return v["hist"] < 0
    return v[key] >= n if n is not None else v[key]


def _join(op, results):
    decisive = op == "any"
    if decisive in results:
        return decisive
    return None if None in results else not decisive


def matches(rule, by_period):
    return _join(
        rule.op, [_join(g.op, [check(c, by_period.get(c.period)) for c in g.conditions]) for g in rule.groups]
    )
