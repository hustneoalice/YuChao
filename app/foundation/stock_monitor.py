"""个股日线监控：KD、DKX 金叉与 MACD 背离；历史前复权价格叠加实时日线。"""
from __future__ import annotations

from datetime import date as _date
import re as _re
import logging
from functools import lru_cache
from typing import Any, Optional

from . import ta
from .repo.market import dkx_state

_BARS = 180        # 取最近 180 根：DKX 需 29 根，背离拐点最多回看 120 根
_PIVOT = 3         # 拐点确认：左右各 3 根
_WINDOW = 120      # 只在最近 120 根里找拐点
_GAP = 5           # 相邻拐点至少隔 5 根，避免把一段横盘数成两个拐点
_RECENT = 10       # 第二个拐点距今 ≤10 个交易日才算「当前背离」
_MAX_SYMBOLS = 60


def _rows(conn, sql: str, params: list[Any]) -> list[tuple]:
    try:
        return conn.execute(sql, params).fetchall()
    except Exception:
        return []


def _load(conn, symbols: list[str]) -> tuple[dict[str, list[dict]], dict[str, str]]:
    """按代码取最近 _BARS 根前复权日线与名称；实时行情另行合成。"""
    ph = ",".join("?" for _ in symbols)
    bars: dict[str, list[dict]] = {s: [] for s in symbols}
    for sym, dt, close, high, low, op in _rows(
        conn,
        f"""WITH t AS (
              SELECT symbol, date, close, high, low, open
              FROM v_daily_ohlcv_qfq
              WHERE symbol IN ({ph}) AND close IS NOT NULL AND close > 0
            ), r AS (
              SELECT *, ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) rn FROM t
            )
            SELECT symbol, date, close, high, low, open FROM r
            WHERE rn <= {_BARS} ORDER BY symbol, date""",
        symbols,
    ):
        bars[sym].append({"date": str(dt), "open": op, "close": float(close),
                          "high": float(high or close), "low": float(low or close)})

    names: dict[str, str] = {}
    for sym, name in _rows(conn, f"SELECT symbol, name FROM stock_universe WHERE symbol IN ({ph})", symbols):
        if name:
            names[sym] = str(name)

    return bars, names


def _within(a: Optional[str], b: str, days: int) -> bool:
    """a 是否在 b 之前 days 个自然日以内（停牌造成的稀疏 K 线不能只看下标）。"""
    if not a:
        return False
    try:
        return (_date.fromisoformat(b) - _date.fromisoformat(a)).days <= days
    except ValueError:
        return False


def _pivots(vals: list[float], kind: str, start: int) -> list[int]:
    """局部极值下标（左右各 _PIVOT 根都不更高/更低），只保留 start 之后。"""
    out: list[int] = []
    for i in range(max(start, _PIVOT), len(vals) - _PIVOT):
        win = vals[i - _PIVOT:i + _PIVOT + 1]
        v = vals[i]
        if (v <= min(win)) if kind == "low" else (v >= max(win)):
            out.append(i)
    return out


def _last_two(idx: list[int]) -> Optional[tuple[int, int]]:
    """最后两个间隔 ≥ _GAP 的拐点。"""
    kept: list[int] = []
    for i in idx:
        if not kept or i - kept[-1] >= _GAP:
            kept.append(i)
    return (kept[-2], kept[-1]) if len(kept) >= 2 else None


def _divergence(seq: list[dict], dif: list) -> Optional[dict]:
    """MACD 与 K 线背离：返回最近一组反向拐点（优先第二个拐点更近的一侧）。"""
    n = len(seq)
    if n < 40:
        return None
    start = max(0, n - _WINDOW)
    lows = [b["low"] for b in seq]
    highs = [b["high"] for b in seq]
    best: Optional[dict] = None

    pair = _last_two(_pivots(lows, "low", start))
    if pair:
        i1, i2 = pair
        d1, d2 = dif[i1], dif[i2]
        if (n - 1 - i2 <= _RECENT and _within(seq[i2]["date"], seq[-1]["date"], 21)
                and lows[i2] < lows[i1]
                and d1 is not None and d2 is not None and d2 > d1):
            best = {"type": "bottom", "date": seq[i2]["date"], "ago": n - 1 - i2,
                    "price1": round(lows[i1], 3), "price2": round(lows[i2], 3),
                    "dif1": round(float(d1), 4), "dif2": round(float(d2), 4)}

    pair = _last_two(_pivots(highs, "high", start))
    if pair:
        i1, i2 = pair
        d1, d2 = dif[i1], dif[i2]
        if (n - 1 - i2 <= _RECENT and _within(seq[i2]["date"], seq[-1]["date"], 21)
                and highs[i2] > highs[i1]
                and d1 is not None and d2 is not None and d2 < d1):
            cand = {"type": "top", "date": seq[i2]["date"], "ago": n - 1 - i2,
                    "price1": round(highs[i1], 3), "price2": round(highs[i2], 3),
                    "dif1": round(float(d1), 4), "dif2": round(float(d2), 4)}
            # 两侧都成立时，取拐点更近（ago 更小）的一侧
            if best is None or cand["ago"] < best["ago"]:
                best = cand
    return best


_KIND_TEXT = {"kd": "KD 金叉（9/3/3）", "dkx": "DKX 金叉", "bottom": "底背离", "top": "顶背离"}


def collect_hits(result: dict, items: list[dict]) -> list[dict]:
    """按每只勾选的监控项筛出命中（dkx=盯金叉，macd=盯背离），供飞书卡片使用。"""
    flags: dict[str, dict] = {}
    for i in items:
        s = str(i.get("symbol") or "").upper()
        code = s.split(".")[0]
        if not _re.fullmatch(r"\d{6}", code):
            m = _re.search(r"\d{6}", s)
            code = m.group(0) if m else ""
        if code:
            flags[code] = i
    out: list[dict] = []
    for it in result.get("items") or []:
        cfg = flags.get(str(it.get("symbol") or ""))
        if not cfg:
            continue
        base = {"symbol": it.get("symbol"), "name": it.get("name"),
                "price": it.get("price"), "pct_chg": it.get("pct_chg")}
        kd = it.get("kd") or {}
        if cfg.get("kd") and kd.get("hit"):
            out.append({**base, "kind": "kd", "date": it.get("date"),
                        "fast": kd.get("k"), "slow": kd.get("d"), "quote_time": it.get("quote_time")})
        dkx = it.get("dkx") or {}
        if cfg.get("dkx") and dkx.get("hit"):
            out.append({**base, "kind": "dkx", "date": dkx.get("date"), "quote_time": it.get("quote_time")})
        div = it.get("divergence")
        if cfg.get("macd") and div:
            out.append({**base, "kind": div.get("type"), "date": div.get("date"), "quote_time": it.get("quote_time")})
    for h in out:
        h["kind_text"] = _KIND_TEXT.get(str(h.get("kind")), str(h.get("kind")))
    return out


def scan(conn, symbols: list[str], quotes: dict | None = None, now=None, history=None) -> dict:
    """批量扫描监控项。symbols 为裸 6 位代码（调用方已 normalize）。"""
    codes = [s for s in dict.fromkeys(symbols) if s][:_MAX_SYMBOLS]
    if not codes:
        return {"as_of": None, "items": [], "total": 0}

    from ..updater.util import now_cst
    quotes = fetch_live_quotes(codes) if quotes is None else quotes
    now = now or now_cst()
    bars, names = history if history is not None else _load(conn, codes)
    if history is None:
        bars = complete_history(bars, now)
    items: list[dict] = []
    for sym in codes:
        seq, fresh = live_bars(bars.get(sym) or [], quotes.get(sym), now)
        quote = quotes.get(sym) or {}
        if len(seq) < 2:
            items.append({"symbol": sym, "name": names.get(sym, sym), "bars": len(seq),
                          "date": seq[-1]["date"] if seq else None, "price": None,
                          "pct_chg": None, "kd": None, "dkx": None, "divergence": None, "stale": True, "quote_time": quote.get("time")})
            continue
        closes = [b["close"] for b in seq]
        stale = not fresh
        gold, death, above = dkx_state(closes)
        kd = kd_state(seq)
        dif, _dea, _hist = ta.macd_series(closes)
        gold_date = seq[-1 - gold]["date"] if gold is not None and gold < len(seq) else None
        items.append({
            "symbol": sym,
            "name": names.get(sym) or quote.get("name") or sym,
            "date": seq[-1]["date"],
            "price": quote.get("price") if fresh else None,
            "quote_time": quote.get("time"),
            "kd": {**kd, "hit": fresh and kd["hit"]},
            "pct_chg": quote.get("pct_chg") if fresh else None,
            "dkx": {
                "gold_ago": gold,
                "death_ago": death,
                "above": above,
                "hit": (not stale) and gold == 0
                       and _within(gold_date, seq[-1]["date"], 10),
                "date": gold_date,
            },
            "divergence": None if stale else _divergence(seq, dif),
            "stale": stale,
        })
    return {"as_of": max((it["date"] for it in items if it.get("date")), default=None),
            "items": items, "total": len(items)}


def kd_series(seq: list[dict]) -> list[tuple[float, float]]:
    """与前端 kdjSeries 同口径：9根RSV、K/D从50起、3/3平滑。"""
    k = d = 50.0
    points = []
    for i in range(8, len(seq)):
        window = seq[i - 8:i + 1]
        hi, lo = max(b["high"] for b in window), min(b["low"] for b in window)
        rsv = 50.0 if hi == lo else (seq[i]["close"] - lo) / (hi - lo) * 100
        k = 2 / 3 * k + rsv / 3
        d = 2 / 3 * d + k / 3
        points.append((k, d))
    return points


def kd_state(seq: list[dict]) -> dict:
    points = kd_series(seq)
    k, d = points[-1] if points else (None, None)
    hit = len(points) > 1 and points[-2][0] <= points[-2][1] and k > d
    return {"k": k if len(seq) >= 9 else None, "d": d if len(seq) >= 9 else None,
            "hit": hit, "params": [9, 3, 3]}


def fetch_live_quotes(codes: list[str]) -> dict:
    from ..updater.collectors.sources import fetch_qt_snapshot
    rows = fetch_qt_snapshot(codes, with_date=True, with_time=True)
    return {s.split(".")[0]: {"name": r[0], "price": r[1], "open": r[4], "high": r[5], "low": r[6],
                             "pre_close": r[7], "pct_chg": r[3], "date": r[-2], "time": r[-1]}
            for s, r in rows.items()}


def live_bars(seq: list[dict], quote: dict | None, now) -> tuple[list[dict], bool]:
    """不改历史对象；按昨收将实时报价统一到历史前复权尺度，覆盖当日日线。"""
    from datetime import datetime
    from ..updater.trading_calendar import last_trading_day
    if not quote or not quote.get("time"):
        return seq, False
    try:
        qt = datetime.fromisoformat(quote["time"]).replace(tzinfo=now.tzinfo)
        age = (now - qt).total_seconds()
        if not 0 <= age <= 120 or quote.get("date") != now.date().isoformat():
            return seq, False
        history = [b for b in seq if b["date"] < quote["date"]]
        if not history or history[-1]["date"] != last_trading_day(now).isoformat():
            return seq, False
        if min(quote["price"], quote["high"], quote["low"], quote["pre_close"]) <= 0:
            return seq, False
        factor = history[-1]["close"] / quote["pre_close"]
        bar = {"date": quote["date"], "open": (quote.get("open") or 0) * factor,
               "close": quote["price"] * factor,
               "high": quote["high"] * factor, "low": quote["low"] * factor}
        return history + [bar], True
    except (ValueError, TypeError, KeyError):
        return seq, False


def normalize_code(symbol: str) -> str:
    m = _re.search(r"\d{6}", str(symbol))
    return m.group(0) if m else ""


@lru_cache(maxsize=512)
def remote_history(symbol: str, end: str) -> list[dict]:
    """本地缺行情时仅取监控标的近期前复权日线；按代码/上一交易日缓存。"""
    from ..updater.collectors.sources import fetch_kline_tx
    rows = fetch_kline_tx(symbol, count=_BARS, fqt="qfq", end=end)
    bars = [{"date": str(r["t"])[:10], "open": float(r.get("o") or 0), "close": float(r["c"]),
             "high": float(r["h"]), "low": float(r["l"])} for r in rows]
    bars = sorted((b for b in bars if b["date"] <= end), key=lambda b: b["date"])
    if not bars or bars[-1]["date"] != end:
        raise ValueError("监控日线尚未更新到上一交易日")
    return bars


def complete_history(bars: dict, now) -> dict:
    from ..updater.trading_calendar import last_trading_day
    end = last_trading_day(now).isoformat()
    out = dict(bars)
    for symbol, seq in bars.items():
        history = [b for b in seq if b["date"] <= end]
        if history and history[-1]["date"] == end:
            continue
        try:
            out[symbol] = remote_history(symbol, end)
        except Exception:
            logging.getLogger("yuchao.updater").warning("[Monitor] 历史日线不可用 symbol=%s", symbol)
    return out
