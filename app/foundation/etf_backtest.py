"""ETF 小概率回撤策略回测（单账户 100 万 · 最多同时持有 2 只）。

规则（用户口述，口径已确认）：
  1. 建仓：现价距最近波段高点的回撤 ≥ 该 ETF 的「小概率阈值」时，买入 10 万（100 万 × 10%）。
     小概率阈值 = 历史上 10% 有效波段的下跌段中，跌幅 ≥ T 的占比 ≤ 5% 的最小 T
     （20%~60%，5% 一档）；阈值只用当日之前已完成的下跌段计算，无未来函数。
  2. 空间加仓（第二次）：跌破建仓价 × 0.95 买 5 万（每轮一次）。
  3. 空间加仓（第三次）：进入「绝对小概率区间」（回撤 ≥ 35%，且至少比建仓阈值深 5 个点）
     以后，每再跌 1% 买 1 万，累计加满 10 万；只在持仓成本浮亏 > 7% 时加，
     用来把成本压在 -7% 以内（跌 1 加 1）。
  4. 套利（与空间加仓互不干扰）：涨到建仓价 × 1.05，卖出「底仓的一半股数」；
     回落到建仓价，按同样的股数买回（约 5 万）；再涨 5% 再卖，循环做。
     股数不变，每次赚的是同一批股数的差价。
  5. 清仓：涨到建仓价 × 1.10 全部卖出。
  6. 无止损；最多同时持有 2 只，两只都占用时新信号跳过。
  7. 成交：限价触发（盘中触及即算），跳空时不优于开盘价；佣金万二、最低 5 元；
     T+1：当日买入的股数当日不能卖。同一根 K 线内先卖后买；
     套利卖与接回不在同一天完成（避免同一根日线里两头都成交的过分乐观）。

数据复用 etf_updown 的日线缓存（前复权优先，源站无复权序列的退回裸价），
不写 DuckDB、不影响行情页与 ETF 逻辑页。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from statistics import mean

from . import etf_updown

CAP = 1_000_000.0          # 初始资金
BASE_AMT = 100_000.0       # 首笔建仓金额（10%）
ADD_AMT = 50_000.0         # 第二次加仓 / 套利接回金额
ADD3_STEP = 10_000.0       # 第三次加仓：跌 1% 加 1 万
ADD3_MAX = 100_000.0       # 第三次加仓累计上限（10%）
ADD3_STEPS = 10            # 第三次加仓最多 10 档
ADD3_MIN_DD = 0.35         # 「绝对小概率区间」起点（回撤 35%）
ADD3_GAP = 0.05            # 且至少比建仓阈值深 5 个点
ADD3_STEP_DD = 0.01        # 每再跌 1% 加一档
COST_GAP = 0.07            # 只在持仓成本浮亏 > 7% 时加（把成本压在 -7% 以内）
ADD_LEVEL = 0.95           # 建仓价 × 0.95 加仓
ARB_SELL = 1.05            # 建仓价 × 1.05 套利卖（卖底仓一半）
CLEAR_LEVEL = 1.10         # 建仓价 × 1.10 清仓
MAX_SLOTS = 2              # 同时在场的标的上限
LOT = 100                  # 场内 ETF 最小 100 份
FEE_RATE = 0.0002          # 佣金万二
FEE_MIN = 5.0              # 单笔最低 5 元
UD_VALID = 0.10            # 波段阈值（与页面统计一致）
MIN_SEG = 8                # 至少 8 段历史下跌样本才允许交易
SMALL_SHARE = 0.05         # 「小概率」定义：历史占比 ≤ 5%
THRESHOLDS = tuple(round(0.20 + 0.05 * i, 2) for i in range(9))   # 0.20 ~ 0.60
MIN_BARS = 200             # 少于此根数的标的不参与
BOUNCE_CONFIRM = 0.0       # 建仓前需从波段低点反弹的比例（0=左侧直接接，>0=右侧确认）

_lock = threading.Lock()
_mem: dict | None = None
_TTL = 600                 # 回测结果缓存 10 分钟


# ── 10% ZigZag（因果版）：当天只依赖当天及之前的数据 ──
class _Zig:
    """流式 10% 波段：维护最近波段高点与已完成下跌段，供阈值校准和建仓判定。"""

    __slots__ = ("started", "dir", "wave_high", "peak", "trough", "downs")

    def __init__(self) -> None:
        self.started = False
        self.dir = 1
        self.wave_high = 0.0
        self.peak = 0.0
        self.trough = 0.0
        self.downs: list[float] = []       # 已完成下跌段幅度（负数，百分比）

    def feed(self, bar: dict) -> None:
        h, l = bar["h"], bar["l"]
        if not self.started:
            self.started = True
            self.wave_high = h
            self.trough = l
            self.dir = 1
            return
        o, c = bar.get("o"), bar.get("c")
        up_day = True if not o or not c or o <= 0 else c >= o
        # 日内先后：阳线先低后高、阴线先高后低；同日走满 10% 也换向
        events = ((l, "low"), (h, "high")) if up_day else ((h, "high"), (l, "low"))
        for p, side in events:
            if self.dir == 1:
                if side == "high":
                    if p > self.wave_high:
                        self.wave_high = p
                elif p <= self.wave_high * (1 - UD_VALID):
                    self.peak = self.wave_high
                    self.trough = p
                    self.dir = -1
            else:
                if side == "low":
                    if p < self.trough:
                        self.trough = p
                elif p >= self.trough * (1 + UD_VALID):
                    if self.peak > 0:
                        self.downs.append((self.trough / self.peak - 1) * 100)
                    self.dir = 1
                    self.wave_high = p

    def threshold(self) -> tuple[float | None, float, int]:
        """小概率阈值：返回 (阈值, 该档历史占比, 样本段数)；样本不足返回 None。"""
        n = len(self.downs)
        if n < MIN_SEG:
            return None, 0.0, n
        for t in THRESHOLDS:
            hit = sum(1 for d in self.downs if abs(d) >= t * 100)
            share = hit / n
            if share <= SMALL_SHARE:
                return t, share, n
        return THRESHOLDS[-1], 0.0, n


def _fee(amount: float) -> float:
    return max(FEE_MIN, amount * FEE_RATE)


def _buyable(cash: float, price: float, want: float) -> tuple[int, float, float]:
    """按金额买：返回 (股数, 成本, 佣金)；现金不足时按整手下调。"""
    if price <= 0 or want <= 0:
        return 0, 0.0, 0.0
    qty = int(want / price / LOT) * LOT
    while qty > 0:
        cost = qty * price
        fee = _fee(cost)
        if cost + fee <= cash + 1e-6:
            return qty, cost, fee
        qty -= LOT
    return 0, 0.0, 0.0


class _Round:
    __slots__ = ("rid", "code", "name", "group", "thr", "sample", "entry_date",
                 "entry_price", "entry_dd", "peak", "t3", "qty", "cost", "proceeds",
                 "base_qty", "arb_qty", "arb_sold", "arb_in", "arb_date",
                 "arb_cycles", "arb_profit", "add5", "add3_n", "add3_amt",
                 "clearing", "max_qty", "exit_date", "exit_price", "status", "mae")

    def __init__(self, rid: int, code: str, name: str, group: str,
                 thr: float, sample: int, date: str, price: float, dd: float,
                 peak: float, qty: int, cost: float, fee: float) -> None:
        self.rid = rid
        self.code = code
        self.name = name
        self.group = group
        self.thr = thr
        self.sample = sample
        self.entry_date = date
        self.entry_price = price
        self.entry_dd = dd
        self.peak = peak                                   # 建仓时的波段高点（回撤档位锚点）
        self.t3 = max(ADD3_MIN_DD, round(thr + ADD3_GAP, 2))  # 第三次加仓起点
        self.qty = qty
        self.cost = cost + fee
        self.proceeds = 0.0
        self.base_qty = qty                                # 底仓股数
        self.arb_qty = (qty // (2 * LOT)) * LOT            # 套利的一半股数
        self.arb_sold = False                              # 套利：底仓一半已卖出待接回
        self.arb_in = 0.0                                  # 本次套利卖出净额
        self.arb_date = ""
        self.arb_cycles = 0
        self.arb_profit = 0.0
        self.add5 = False                                  # 第二次加仓（-5% 买 5 万）
        self.add3_n = 0                                    # 第三次加仓已用档位（每档 1 万）
        self.add3_amt = 0.0
        self.clearing = False
        self.max_qty = qty
        self.exit_date = ""
        self.exit_price = 0.0
        self.status = "open"
        self.mae = 0.0                                     # 持仓期间最大浮亏（负数为亏）


def _run(bars_map: dict[str, list[dict]]) -> dict:
    meta = {code: (short, full, gkey, glabel)
            for gkey, glabel, members in etf_updown.GROUPS
            for code, short, full in members}

    codes = [c for c in bars_map if c in meta]
    series: dict[str, list[dict]] = {}
    date_set: set[str] = set()
    for code in codes:
        rows = sorted(bars_map[code], key=lambda b: b["t"])
        rows = [b for b in rows if b["c"] > 0 and b["h"] >= b["l"] > 0]
        if len(rows) < MIN_BARS:
            continue
        series[code] = rows
        date_set.update(b["t"] for b in rows)
    dates = sorted(date_set)
    pos_of = {code: {b["t"]: i for i, b in enumerate(rows)} for code, rows in series.items()}

    zig = {code: _Zig() for code in series}
    rounds: list[dict] = []
    trades: list[dict] = []
    live: dict[str, _Round] = {}
    last_close: dict[str, float] = {}
    cash = CAP
    skipped = 0
    rid = 0
    curve: list[dict] = []

    def fill(r: _Round, date: str, kind: str, price: float, qty: int,
             amount: float, fee: float) -> None:
        trades.append({"date": date, "code": r.code, "name": r.name, "group": r.group,
                       "kind": kind, "price": round(price, 4), "qty": qty,
                       "amount": round(amount, 2), "fee": round(fee, 2), "round": r.rid})

    def close_round(r: _Round, date: str, price: float) -> None:
        r.status = "closed"
        r.exit_date = date
        r.exit_price = price
        pnl = r.proceeds - r.cost
        rounds.append({
            "id": r.rid, "code": r.code, "name": r.name, "group": r.group,
            "thr": round(r.thr * 100, 0), "sample": r.sample,
            "entry_date": r.entry_date, "entry_price": round(r.entry_price, 4),
            "entry_dd": round(r.entry_dd * 100, 2),
            "exit_date": r.exit_date, "exit_price": round(r.exit_price, 4),
            "days": _days_between(r.entry_date, r.exit_date),
            "max_qty": r.max_qty, "pnl": round(pnl, 2),
            "arb_cycles": r.arb_cycles, "arb_profit": round(r.arb_profit, 2),
            "adds": (1 if r.add5 else 0) + r.add3_n,
            "ret_pct": round(pnl / BASE_AMT * 100, 2), "status": "closed",
            "mae": round(r.mae * 100, 2),
        })
        live.pop(r.code, None)

    def do_buys(r: _Round, date: str, bar: dict, cash: float) -> float:
        """空间加仓：-5% 买 5 万；绝对小概率区间内跌 1% 买 1 万（最多 10 档）。"""
        if not r.add5 and bar["l"] <= ADD_LEVEL * r.entry_price:
            px = min(bar["o"], ADD_LEVEL * r.entry_price)
            qty, cost, fee = _buyable(cash, px, ADD_AMT)
            if qty > 0:
                cash -= cost + fee
                r.qty += qty
                r.cost += cost + fee
                r.max_qty = max(r.max_qty, r.qty)
                r.add5 = True
                fill(r, date, "加仓", px, qty, cost, fee)

        while r.add3_n < ADD3_STEPS and r.add3_amt < ADD3_MAX:
            level = r.t3 + ADD3_STEP_DD * r.add3_n
            level_px = r.peak * (1 - level)
            if bar["l"] > level_px:
                break
            avg = r.cost / r.qty if r.qty else 0.0
            if avg > 0 and bar["l"] > avg * (1 - COST_GAP):
                break                      # 成本已在 -7% 以内，暂不摊
            px = min(bar["o"], level_px)
            qty, cost, fee = _buyable(cash, px, ADD3_STEP)
            if qty <= 0:
                break
            cash -= cost + fee
            r.qty += qty
            r.cost += cost + fee
            r.max_qty = max(r.max_qty, r.qty)
            r.add3_n += 1
            r.add3_amt += cost
            fill(r, date, "阶梯加", px, qty, cost, fee)
        return cash

    for date in dates:
        today: dict[str, dict] = {}
        for code, rows in series.items():
            i = pos_of[code].get(date)
            if i is not None:
                today[code] = rows[i]

        # ① 推进 ZigZag + 处理已有持仓（同一根 K 线：先卖后买，遵守 T+1）
        # ctx 里存「昨日收盘时」的阈值与波段高点：今天的高低点只用来触发，
        # 不用今天才确认的下跌段/新高来反推今天的信号（避免日内未来函数）。
        ctx: dict[str, tuple[float | None, float, int, float, float]] = {}
        for code, bar in today.items():
            last_close[code] = bar["c"]
            z = zig[code]
            thr0, share0, sample0 = z.threshold()
            ctx[code] = (thr0, share0, sample0, z.wave_high, z.trough)
            z.feed(bar)
            r = live.get(code)
            if r:
                r.mae = min(r.mae, bar["l"] / r.entry_price - 1)
            if not r:
                continue
            if r.clearing:                       # 清仓日买入的部分，次日开盘补卖
                qty = r.qty
                if qty > 0:
                    amount = qty * bar["o"]
                    fee = _fee(amount)
                    cash += amount - fee
                    r.proceeds += amount - fee
                    r.qty = 0
                    fill(r, date, "清仓", bar["o"], qty, amount, fee)
                close_round(r, date, bar["o"])
                continue

            own = r.qty                    # T+1：只能卖昨日及以前持有的股数
            p = r.entry_price

            # ① 套利卖出：涨到建仓价 ×1.05，卖出底仓的一半股数（股数不变，只赚差价）
            if (not r.arb_sold and r.arb_qty > 0 and own >= r.arb_qty
                    and bar["h"] >= ARB_SELL * p):
                px = max(bar["o"], ARB_SELL * p)
                qty = r.arb_qty
                amount = qty * px
                fee = _fee(amount)
                cash += amount - fee
                r.proceeds += amount - fee
                r.qty -= qty
                r.arb_sold = True
                r.arb_date = date
                r.arb_in = amount - fee
                fill(r, date, "套利卖", px, qty, amount, fee)

            # ② 清仓：涨到建仓价 ×1.10，全部卖出
            if bar["h"] >= CLEAR_LEVEL * p and r.qty > 0:
                px = max(bar["o"], CLEAR_LEVEL * p)
                qty = min(r.qty, own)
                if qty > 0:
                    amount = qty * px
                    fee = _fee(amount)
                    cash += amount - fee
                    r.proceeds += amount - fee
                    r.qty -= qty
                    fill(r, date, "清仓", px, qty, amount, fee)
                if r.qty > 0:
                    r.clearing = True
                else:
                    close_round(r, date, px)
                continue

            # ③ 套利接回：回落到建仓价，按卖出的股数买回（约 5 万；不与管理层同日）
            if r.arb_sold and date != r.arb_date and bar["l"] <= p:
                px = min(bar["o"], p)
                qty = r.arb_qty
                while qty > 0:             # 现金不足时按整手下调
                    cost = qty * px
                    fee = _fee(cost)
                    if cost + fee <= cash + 1e-6:
                        break
                    qty -= LOT
                if qty > 0:
                    cash -= cost + fee
                    r.qty += qty
                    r.cost += cost + fee
                    r.max_qty = max(r.max_qty, r.qty)
                    r.arb_profit += r.arb_in - (cost + fee)
                    r.arb_cycles += 1
                    r.arb_sold = False
                    fill(r, date, "接回", px, qty, cost, fee)

            # ④ 空间加仓：-5% 买 5 万 + 绝对小概率区间跌 1% 买 1 万
            cash = do_buys(r, date, bar, cash)

        # ② 建仓：距波段高点回撤达到当日的小概率阈值（按超出幅度排序抢 2 个仓位）
        free = MAX_SLOTS - len(live)
        if free > 0:
            cands: list[tuple[float, str, float, float, int, dict]] = []
            for code, bar in today.items():
                if code in live:
                    continue
                thr, _share, sample, peak, trough = ctx[code]
                if thr is None or peak <= 0:
                    continue
                dd = 1 - bar["l"] / peak
                if dd < thr:
                    continue
                # 右侧确认：从波段低点反弹到 BOUNCE_CONFIRM 才建仓，避免接飞刀
                if BOUNCE_CONFIRM > 0:
                    ref = min(trough, bar["l"]) if trough > 0 else bar["l"]
                    if bar["c"] < ref * (1 + BOUNCE_CONFIRM):
                        continue
                cands.append((dd - thr, code, thr, peak, sample, bar))
            if len(cands) > free:
                skipped += len(cands) - free
            cands.sort(key=lambda c: c[0], reverse=True)
            for _excess, code, thr, peak, sample, bar in cands[:free]:
                entry = min(bar["o"], peak * (1 - thr))
                qty, cost, fee = _buyable(cash, entry, BASE_AMT)
                if qty <= 0:
                    continue
                cash -= cost + fee
                rid += 1
                short, _full, gkey, glabel = meta[code]
                r = _Round(rid, code, short, glabel, thr, sample, date, entry,
                           1 - entry / peak, peak, qty, cost, fee)
                r.mae = min(0.0, bar["l"] / entry - 1)
                fill(r, date, "建仓", entry, qty, cost, fee)
                live[r.code] = r
                # 建仓当日如果已经处在 -5% / 绝对小概率区间，同样按点位加仓
                cash = do_buys(r, date, bar, cash)

        # ③ 收盘权益（未平仓按当日收盘价，缺数据用最近收盘）
        pos_value = sum(r.qty * last_close.get(code, r.entry_price)
                        for code, r in live.items())

        curve.append({"date": date, "equity": round(cash + pos_value, 2),
                      "cash": round(cash, 2), "pos": round(pos_value, 2)})

    # 期末未平仓：按最后收盘价记浮盈，单独标记
    for code, r in list(live.items()):
        px = last_close.get(code, r.entry_price)
        pnl = r.proceeds - r.cost + r.qty * px
        rounds.append({
            "id": r.rid, "code": r.code, "name": r.name, "group": r.group,
            "thr": round(r.thr * 100, 0), "sample": r.sample,
            "entry_date": r.entry_date, "entry_price": round(r.entry_price, 4),
            "entry_dd": round(r.entry_dd * 100, 2),
            "exit_date": "", "exit_price": round(px, 4),
            "days": _days_between(r.entry_date, dates[-1]) if dates else 0,
            "max_qty": r.max_qty, "pnl": round(pnl, 2),
            "arb_cycles": r.arb_cycles, "arb_profit": round(r.arb_profit, 2),
            "adds": (1 if r.add5 else 0) + r.add3_n,
            "ret_pct": round(pnl / BASE_AMT * 100, 2), "status": "open",
            "mae": round(r.mae * 100, 2),
        })

    summary = _summary(curve, rounds, cash)
    bench = _benchmark(series, curve)
    etf_rows = _etf_rows(meta, series, zig, rounds)
    return {
        "as_of": dates[-1] if dates else None,
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "params": {
            "capital": CAP, "base": BASE_AMT, "add": ADD_AMT, "slots": MAX_SLOTS,
            "add_level": ADD_LEVEL, "arb_sell": ARB_SELL, "clear_level": CLEAR_LEVEL,
            "add3_step": ADD3_STEP, "add3_max": ADD3_MAX, "add3_min_dd": ADD3_MIN_DD,
            "add3_gap": ADD3_GAP, "add3_step_dd": ADD3_STEP_DD, "cost_gap": COST_GAP,
            "fee_rate": FEE_RATE, "fee_min": FEE_MIN, "small_share": SMALL_SHARE,
            "thresholds": [round(t * 100) for t in THRESHOLDS], "ud_valid": UD_VALID,
        },
        "summary": summary,
        "benchmark": bench,
        "equity": _downsample(curve, 900),
        "rounds": rounds,
        "trades": trades,
        "etfs": etf_rows,
        "skipped": skipped,
        "open_slots": max(0, MAX_SLOTS - len(live)),
        "coverage": {"total": len(meta), "tested": len(series),
                     "bars": sum(len(v) for v in series.values())},
    }


def _days_between(a: str, b: str) -> int:
    try:
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).days
    except Exception:
        return 0


def _summary(curve: list[dict], rounds: list[dict], cash: float) -> dict:
    if not curve:
        return {}
    end_equity = curve[-1]["equity"]
    total_ret = (end_equity / CAP - 1) * 100
    n = len(curve)
    years = n / 252 if n else 0
    annual = ((end_equity / CAP) ** (1 / years) - 1) * 100 if years > 0 and end_equity > 0 else None

    peak = -1e18
    mdd = 0.0
    for p in curve:
        peak = max(peak, p["equity"])
        if peak > 0:
            mdd = max(mdd, (peak - p["equity"]) / peak * 100)

    closed = [r["pnl"] for r in rounds if r["status"] == "closed"]
    allp = [r["pnl"] for r in rounds]
    wins = [p for p in allp if p > 0]
    losses = [p for p in allp if p <= 0]
    avg_win = mean(wins) if wins else 0.0
    avg_loss = mean(losses) if losses else 0.0
    gross_win = sum(wins)
    gross_loss = sum(losses)
    exposure = mean(p["pos"] for p in curve) / CAP * 100 if curve else 0.0
    maes = [r["mae"] for r in rounds if r.get("mae") is not None]
    return {
        "start": curve[0]["date"], "end": curve[-1]["date"], "days": n,
        "end_equity": round(end_equity, 2), "cash": round(cash, 2),
        "total_ret": round(total_ret, 2),
        "annual_ret": round(annual, 2) if annual is not None else None,
        "max_dd": round(mdd, 2),
        "rounds": len(closed),
        "open_rounds": sum(1 for r in rounds if r["status"] == "open"),
        "open_pnl": round(sum(r["pnl"] for r in rounds if r["status"] == "open"), 2),
        "win_rate": round(sum(1 for p in closed if p > 0) / len(closed) * 100, 1) if closed else 0.0,
        "win_rate_all": round(len(wins) / len(allp) * 100, 1) if allp else 0.0,
        "avg_win": round(avg_win, 2), "avg_loss": round(avg_loss, 2),
        "pl_ratio": round(avg_win / abs(avg_loss), 2) if avg_loss < 0 else None,
        "profit_factor": round(gross_win / abs(gross_loss), 2) if gross_loss < 0 else None,
        "realized_pnl": round(sum(closed), 2),
        "arb_cycles": sum(r.get("arb_cycles", 0) for r in rounds),
        "arb_profit": round(sum(r.get("arb_profit", 0.0) for r in rounds), 2),
        "adds": sum(r.get("adds", 0) for r in rounds),
        "avg_days": round(mean([r["days"] for r in rounds if r["status"] == "closed"]), 1) if closed else 0.0,
        "avg_exposure": round(exposure, 1),
        "avg_mae": round(mean(maes), 2) if maes else 0.0,
        "worst_mae": round(min(maes), 2) if maes else 0.0,
        "mae_over7": round(sum(1 for m in maes if m <= -7) / len(maes) * 100, 1) if maes else 0.0,
        "bounce_confirm": round(BOUNCE_CONFIRM * 100, 1),
        "trades": 0,
    }


def _benchmark(series: dict[str, list[dict]], curve: list[dict]) -> dict | None:
    """基准：老牌宽基 ETF 同期买入持有（优先 50ETF，覆盖回测起点），用于判断是否有超额。"""
    pick = (("510050", "上证50ETF"), ("510300", "沪深300ETF"))
    for code, name in pick:
        rows = series.get(code)
        if not rows or not curve:
            continue
        by_date = {b["t"]: b["c"] for b in rows}
        start = curve[0]["date"]
        end = curve[-1]["date"]
        first_day = next((d for d in sorted(by_date) if d >= start), None)
        last_day = next((d for d in sorted(by_date, reverse=True) if d <= end), None)
        if not first_day or not last_day or by_date[first_day] <= 0:
            continue
        return {"code": code, "name": name, "start": first_day, "end": last_day,
                "ret": round((by_date[last_day] / by_date[first_day] - 1) * 100, 2)}
    return None


def _etf_rows(meta: dict, series: dict[str, list[dict]], zig: dict[str, _Zig],
              rounds: list[dict]) -> list[dict]:
    out = []
    for code, rows in series.items():
        short, _full, gkey, glabel = meta[code]
        mine = [r for r in rounds if r["code"] == code]
        closed = [r for r in mine if r["status"] == "closed"]
        wins = sum(1 for r in closed if r["pnl"] > 0)
        z = zig[code]
        thr, share, sample = z.threshold()
        last = rows[-1]
        px = last["c"]
        peak = z.wave_high or 0.0
        dd = (1 - px / peak) * 100 if peak > 0 else 0.0
        thr_pct = thr * 100 if thr is not None else None
        gap = dd - thr_pct if thr_pct is not None else None
        t3 = max(ADD3_MIN_DD, round(thr + ADD3_GAP, 2)) if thr is not None else None
        plan = {
            "entry": round(px, 4),
            "add5": round(px * ADD_LEVEL, 4),
            "arb": round(px * ARB_SELL, 4),
            "clear": round(px * CLEAR_LEVEL, 4),
            "add3": round(peak * (1 - t3), 4) if t3 is not None else None,
        } if thr is not None else None
        live = next((r for r in mine if r["status"] == "open"), None)
        out.append({
            "code": code, "name": short, "group": glabel,
            "from": rows[0]["t"], "to": last["t"], "bars": len(rows),
            "thr": round(thr_pct) if thr_pct is not None else None,
            "thr_share": round(share * 100, 1), "sample": sample,
            "cur_dd": round(dd, 2), "px": round(px, 4), "peak": round(peak, 4),
            "signal": gap is not None and gap >= 0, "gap": round(gap, 2) if gap is not None else None,
            "plan": plan,
            "holding": live is not None,
            "hold_price": round(live["entry_price"], 4) if live else None,
            "hold_date": live["entry_date"] if live else None,
            "hold_pnl": live["pnl"] if live else None,
            "rounds": len(mine), "closed": len(closed), "wins": wins,
            "pnl": round(sum(r["pnl"] for r in mine), 2),
        })
    out.sort(key=lambda r: (-(r["gap"] if r["gap"] is not None else -999), r["cur_dd"]), reverse=False)
    return out


def _downsample(points: list[dict], limit: int) -> list[dict]:
    if len(points) <= limit:
        return points
    step = len(points) / limit
    out = [points[int(i * step)] for i in range(limit)]
    out[-1] = points[-1]
    return out


def _state() -> dict | None:
    if _mem:
        return _mem
    return None


def run(refresh: bool = False) -> dict:
    """跑一遍回测；结果缓存 10 分钟，refresh=True 强制重算（日线仍走 6 小时缓存）。"""
    global _mem
    now = time.time()
    with _lock:
        cached = _state()
        if cached and not refresh and now - cached["_at"] < _TTL:
            return {k: v for k, v in cached.items() if k != "_at"}
    bars = etf_updown.bars_snapshot(refresh=refresh)
    if not bars:
        raise ValueError("ETF 日线取不到，无法回测")
    payload = _run(bars)
    payload["summary"]["trades"] = len(payload["trades"])
    payload["_at"] = now
    with _lock:
        _mem = payload
    return {k: v for k, v in payload.items() if k != "_at"}
