"""共振任务共享行情。分钟线按沪深实际交易时段标记结束，未收线仅发预警。"""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta

import httpx

from ... import integrations
from ...auth import store
from ...foundation import resonance as r
from ...foundation import stock_monitor
from ...foundation.db import open_conn
from ..trading_calendar import is_trading_day, last_trading_day
from ..util import now_cst
from .http import _UA, client, tx_symbol

logger = logging.getLogger("yuchao.updater")


def bar_end(now, period):
    for hour, minute in [(9, 30), (13, 0)]:
        start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if start <= now < start + timedelta(hours=2, minutes=1):
            elapsed = (now - start).total_seconds()
            # 整分边界归下一根，午休及收盘时刻除外。
            return start + timedelta(minutes=min(120, (int(elapsed // (period * 60)) + 1) * period))
    return None


def transition(state, hit, stamp, closed, mode):
    if hit is None:
        return None
    if closed:
        if state.get("closed") == stamp:
            return None
        prior = state.get("confirmed", False)
        state.update(closed=stamp, confirmed=hit)
        pending = state.pop("pending", None) == stamp
        state["live"] = hit
        if not hit and pending and mode != "close":
            return "收线失效"
        if hit and mode != "live" and (not prior or pending):
            return "收线确认"
    elif mode != "close":
        prior = state.get("live", False)
        state["live"] = hit
        if hit and not prior:
            state["pending"] = stamp
            return "盘中触发"
        if not hit and state.pop("pending", None) == stamp:
            return "盘中失效"
    return None


def _minutes(symbol, p):
    code, tag = tx_symbol(symbol), "m" + p
    resp = client.get(
        "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
        params={"param": f"{code},{tag},,180"},
        timeout=4,
        headers={"User-Agent": _UA, "Referer": "https://gu.qq.com/"},
    )
    resp.raise_for_status()
    rows = resp.json()["data"][code][tag]
    tz = now_cst().tzinfo
    return [
        {
            "date": datetime.strptime(str(row[0]), "%Y%m%d%H%M")
            .replace(tzinfo=tz)
            .strftime("%Y-%m-%d %H:%M"),
            "open": float(row[1]),
            "close": float(row[2]),
            "high": float(row[3]),
            "low": float(row[4]),
        }
        for row in rows
    ]


_pool = ThreadPoolExecutor(8, thread_name_prefix="resonance")
_cache = {}
_pending = {}


def _history(keys, now):
    """分时历史异步预热，避免某只股票网络慢阻塞其他股票。"""
    for key in list(_cache):
        if key not in keys:
            del _cache[key]
    for key, future in list(_pending.items()):
        if future.done():
            del _pending[key]
            if key not in keys:
                continue
            try:
                _cache[key] = (time.monotonic(), future.result())
            except (ValueError, KeyError, IndexError, TypeError, httpx.HTTPError, RuntimeError):
                _cache[key] = (time.monotonic(), [])
                logger.warning("共振历史暂不可用 %s", key)
    prior = last_trading_day(now).isoformat()
    missing = [s for s, p in keys if p == "D" and (s, p) not in _cache and (s, p) not in _pending]
    if missing:
        with closing(open_conn()) as conn:
            histories, _ = stock_monitor._load(conn, missing)
        for s, seq in histories.items():
            seq = [b for b in seq if b["date"] <= prior]
            if seq and seq[-1]["date"] == prior:
                _cache[s, "D"] = (time.monotonic(), seq)
    for s, p in keys:
        if (s, p) in _pending:
            continue
        at, seq = _cache.get((s, p), (-1000, []))
        age = time.monotonic() - at
        if not seq and age < 20:
            continue
        if p == "D":
            if not seq or seq[-1]["date"] != prior:
                _pending[s, p] = _pool.submit(stock_monitor.remote_history, s, prior)
        else:
            end = bar_end(now, int(p))
            if end and (age >= 30 or not seq or seq[-1]["date"] < end.strftime("%Y-%m-%d %H:%M")):
                _pending[s, p] = _pool.submit(_minutes, s, p)


def snapshots(seq, quote, now, period):
    """返回当前周期与最后一根已收线快照。分钟线不使用全天最高、最低价。"""
    if not seq or not quote or not quote.get("time") or not quote.get("price") or quote["price"] <= 0:
        return None
    try:
        qt = datetime.fromisoformat(quote["time"]).replace(tzinfo=now.tzinfo)
    except (ValueError, TypeError):
        return None
    if not 0 <= (now - qt).total_seconds() <= 20 or qt.date() != now.date():
        return None
    stamp = qt.strftime("%Y-%m-%d %H:%M")
    if period == "D":
        bars, fresh = stock_monitor.live_bars(seq, quote, now)
        if not fresh:
            return None
        bars[-1]["date"] += " 15:00"
    else:
        end = bar_end(qt, int(period))
        if not end or seq[-1]["date"] != end.strftime("%Y-%m-%d %H:%M"):
            return None
        bar = seq[-1]
        price = quote["price"]
        bars = seq[:-1] + [dict(bar, close=price, high=max(bar["high"], price), low=min(bar["low"], price))]
        seq[-1] = bars[-1]
    current = r.values(bars)
    if not current:
        return None
    if current["date"] <= stamp:
        return None, current
    closed = r.values(bars[:-1])
    if closed and period == "D":
        closed["date"] += " 15:00"
    return current, closed


def evaluate(rule, frames, state, quote_time):
    # 任意满足的独立线路分别记忆状态，避免先发生的 KD 死叉遮住后来的 DKX 死叉。
    if rule.op == "any" and len(rule.groups) > 1:
        branches = rule.groups
    elif len(rule.groups) == 1 and rule.groups[0].op == "any" and len(rule.groups[0].conditions) > 1:
        branches = [r.Group(conditions=[c]) for c in rule.groups[0].conditions]
    else:
        branches = []
    if branches:
        events = {}
        for index, group in enumerate(branches):
            sub = r.Rule(groups=[group], mode=rule.mode)
            for event, desc in evaluate(sub, frames, state.setdefault(str(index), {}), quote_time):
                events.setdefault(event, []).append(desc)
        return [(event, "、".join(descriptions)) for event, descriptions in events.items()]
    if any(not frames.get(p) for p in rule.periods):
        return []
    events = []
    active = {p: frames[p][0] for p in rule.periods}
    closed = {p: frames[p][1] for p in rule.periods}
    for confirmed, data in [(True, closed), (False, active)]:
        if not all(data.values()):
            continue
        stamps = [v["date"] for v in data.values()]
        stamp = max(stamps) if confirmed else min(stamps)
        # 初次启动不补发历史信号。收线模式在任一周期更新时仅使用各周期已完成的柱。
        if confirmed and state.get("closed") == stamp:
            continue
        if (
            confirmed
            and (datetime.fromisoformat(quote_time) - datetime.fromisoformat(stamp)).total_seconds() > 90
        ):
            state["closed"] = stamp
            continue
        hit = r.matches(rule, data)
        event = transition(state, hit, stamp, confirmed, rule.mode)
        if event:
            desc = []
            for g in rule.groups:
                for c in g.conditions:
                    if not hit or r.check(c, data[c.period]):
                        label = r.LABELS[c.key][0]
                        if c.n is not None:
                            label = label.replace("N", f"{c.n:g}")
                        prefix = "日线" if c.period == "D" else c.period + "分"
                        indicator = next(title for title, keys in r.CATALOG.items() if c.key in keys)
                        desc.append(f"{prefix} {indicator} {label}")
            events.append((event, "、".join(desc)))
    return events


def _record(uid, key, version, strategy, frames, quotes):
    with closing(store.get_conn()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            """SELECT 1 FROM resonance_config WHERE user_id=? AND kind='strategies'
                          AND id=? AND updated=?""",
            (uid, key, version),
        ).fetchone():
            return
        states = dict(
            db.execute("SELECT symbol,state FROM resonance_state WHERE user_id=? AND strategy=?", (uid, key))
        )
        periods = sorted(
            {p for rule in (strategy.entry, strategy.exit) if rule for p in rule.periods}, key=r.PERIODS.index
        )
        for stock in strategy.symbols:
            sym = stock.symbol
            q = quotes.get(sym) or {}
            state = json.loads(states.get(sym, "{}"))
            latest = {}
            for p in periods:
                frame = frames.get(sym, {}).get(p)
                if frame:
                    v = frame[0] or frame[1]
                    latest[p] = {k: v[k] for k in ("date", "above", "k", "d", "hist", "close")}
                else:
                    latest[p] = None
            state["snapshot"] = {"time": q.get("time"), "periods": latest}
            for phase, rule in [("离场", strategy.exit), ("进场", strategy.entry)]:
                if not rule or not q.get("time"):
                    continue
                changes = evaluate(rule, frames.get(sym, {}), state.setdefault(phase, {}), q["time"])
                for event, desc in changes:
                    db.execute(
                        """INSERT INTO resonance_events
                        (user_id,strategy,name,symbol,stock,phase,signal,detail,quote_time,status,updated)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            uid,
                            key,
                            strategy.name,
                            sym,
                            stock.name or q.get("name") or sym,
                            phase,
                            event,
                            f"{desc} · 现价 {q['price']}",
                            q["time"],
                            "pending" if strategy.push else "local",
                            time.time(),
                        ),
                    )
            raw = json.dumps(state, ensure_ascii=False)
            if states.get(sym) != raw:
                db.execute("INSERT OR REPLACE INTO resonance_state VALUES(?,?,?,?)", (uid, key, sym, raw))


from ...auth.service import can_use


def deliver():
    now = time.time()
    with closing(store.get_conn()) as db:
        if not db.execute(
            "SELECT 1 FROM resonance_events WHERE status IN ('pending','failed','sending') LIMIT 1"
        ).fetchone():
            return
        with db:
            db.execute(
                """UPDATE resonance_events SET status='expired'
                WHERE status IN ('pending','failed','sending') AND quote_time<?""",
                ((now_cst() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"),),
            )
        rows = db.execute(
            """SELECT e.* FROM resonance_events e JOIN resonance_config c
            ON c.user_id=e.user_id AND c.id=e.strategy AND c.kind='strategies'
            WHERE (e.status='pending' OR (e.status IN ('failed','sending') AND e.updated<?))
            AND json_extract(c.config_json,'$.enabled') AND json_extract(c.config_json,'$.push')
            ORDER BY e.id LIMIT 100""",
            (now - 60,),
        ).fetchall()
        for row in rows:
            if not can_use(row["user_id"], "resonance"):
                continue
            with db:
                if not db.execute(
                    "UPDATE resonance_events SET status='sending',updated=? WHERE id=? AND updated=? AND status=?",
                    (now, row["id"], row["updated"], row["status"]),
                ).rowcount:
                    continue
            channel = integrations.get_feishu(row["user_id"])
            status = "unconfigured"
            if channel.get("webhook_url"):
                payload = integrations.feishu_card(
                    "驭潮 · " + row["name"],
                    [
                        (
                            f"{row['stock']} {row['symbol']} · {row['phase']} · {row['signal']}",
                            f"{row['detail']}\n行情时间 {row['quote_time']}",
                        )
                    ],
                    "orange",
                )
                ok, _ = integrations.feishu_send(channel["webhook_url"], channel.get("secret") or "", payload)
                status = "sent" if ok else "failed"
            with db:
                db.execute(
                    "UPDATE resonance_events SET status=?,updated=? WHERE id=?",
                    (status, time.time(), row["id"]),
                )


def tick():
    now = now_cst()
    if not is_trading_day(now) or not (
        "09:30" <= now.strftime("%H:%M") <= "11:30" or "13:00" <= now.strftime("%H:%M") <= "15:00"
    ):
        return
    with closing(store.get_conn()) as db:
        jobs = [
            (u, k, v, r.Strategy.model_validate_json(raw))
            for u, k, v, raw in db.execute(
                """SELECT user_id,id,updated,config_json FROM resonance_config
               WHERE kind='strategies' AND json_extract(config_json,'$.enabled')"""
            ) if can_use(u, "resonance")
        ]
    keys = {
        (s.symbol, p)
        for _, _, _, job in jobs
        for s in job.symbols
        for rule in (job.entry, job.exit)
        if rule
        for p in rule.periods
    }
    _history(keys, now)
    codes = sorted({s for s, p in keys if _cache.get((s, p), (0, []))[1]})
    if not codes:
        return
    quotes = stock_monitor.fetch_live_quotes(codes)
    now = now_cst()
    frames = {}
    for s, p in keys:
        seq = _cache.get((s, p), (0, []))[1]
        frames.setdefault(s, {})[p] = snapshots(seq, quotes.get(s), now, p)
    for uid, key, version, job in jobs:
        _record(uid, key, version, job, frames, quotes)


def screen_close():
    """交易日收盘后只更新候选快照，股票监控名单由用户手动管理。"""
    from ...auth import resonance

    now = now_cst()
    if not is_trading_day(now):
        return
    with closing(store.get_conn()) as db:
        jobs = db.execute(
            "SELECT user_id,id,updated,config_json FROM resonance_config WHERE kind='strategies'"
        ).fetchall()
    if not jobs:
        return
    with closing(open_conn()) as conn:
        day = str(conn.execute("SELECT max(date) FROM daily_ohlcv").fetchone()[0])
        if day != now.date().isoformat():
            logger.warning("共振选股跳过，日线尚未更新到今日")
            return
        metrics = resonance.daily_values(conn, day, None)
        for uid, key, version, raw in jobs:
            if not can_use(uid, "resonance"):
                continue
            strategy = r.Strategy.model_validate_json(raw)
            names, sources = resonance.universe(uid, strategy, conn)
            result = resonance.select(strategy, names, sources, day, metrics)
            with closing(store.get_conn()) as db, db:
                db.execute(
                    """INSERT OR REPLACE INTO resonance_close
                    SELECT user_id,id,? FROM resonance_config
                    WHERE user_id=? AND kind='strategies' AND id=? AND updated=?""",
                    (json.dumps(result, ensure_ascii=False), uid, key, version),
                )
