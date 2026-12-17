"""个人赛道与策略。只有显式选中的股票进入实时监控，赛道变更只影响下次筛选。"""

import json
import secrets
import time
from contextlib import closing

from ..config import settings
from ..errors import invalid_param, not_found
from ..foundation import resonance as r
from ..foundation.repo.zyblock import _MEMBER_TREE
from ..foundation.symbol import is_bj
from ..updater.util import expected_asof
from . import service, store


def configs(uid, kind):
    with closing(store.get_conn()) as db:
        return [
            dict(json.loads(row["config_json"]), id=row["id"])
            for row in db.execute(
                "SELECT id,config_json FROM resonance_config WHERE user_id=? AND kind=? ORDER BY updated DESC",
                (uid, kind),
            )
        ]


def events(uid):
    with closing(store.get_conn()) as db:
        return [
            dict(row)
            for row in db.execute(
                """SELECT strategy,name,symbol,stock,phase,signal,
            detail,quote_time,status FROM resonance_events WHERE user_id=? ORDER BY id DESC LIMIT 100""",
                (uid,),
            )
        ]


def live(uid, key):
    with closing(store.get_conn()) as db:
        return {
            s: json.loads(raw).get("snapshot")
            for s, raw in db.execute(
                "SELECT symbol,state FROM resonance_state WHERE user_id=? AND strategy=?", (uid, key)
            )
        }


def _cancel(db, uid, key, symbols=None):
    sql = """UPDATE resonance_events SET status='cancelled'
        WHERE user_id=? AND strategy=? AND status IN ('pending','failed')"""
    if symbols:
        sql += " AND symbol NOT IN (" + ",".join("?" for _ in symbols) + ")"
    db.execute(sql, [uid, key, *(symbols or [])])


def overview(uid, conn):
    blocks = conn.execute(
        "SELECT block_code,block_name,type_code FROM zy_block ORDER BY type_code,sort_no"
    ).fetchall()
    latest = conn.execute("SELECT max(date) FROM daily_ohlcv").fetchone()[0]
    return {
        "date": str(latest) if latest else None,
        "expected": expected_asof(),
        "blocks": [{"code": c, "name": n, "type": t} for c, n, t in blocks],
        "groups": sorted({g for w in service.get_watchlist(uid) for g in w["groups"]}),
        "tracks": configs(uid, "tracks"),
        "strategies": configs(uid, "strategies"),
        "catalog": r.CATALOG,
        "events": events(uid),
    }


def save(uid, kind, body, key=None):
    if not settings.bj_enabled and kind == "strategies" and any(is_bj(s.symbol) for s in body.symbols):
        raise invalid_param("北交所监控尚未开启")
    with closing(store.get_conn()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if key is None:
            if (
                db.execute(
                    "SELECT count(*) FROM resonance_config WHERE user_id=? AND kind=?", (uid, kind)
                ).fetchone()[0]
                >= 50
            ):
                raise invalid_param("每类最多保存 50 条")
            key = secrets.token_hex(10)
            db.execute(
                "INSERT INTO resonance_config VALUES(?,?,?,?,?)",
                (uid, kind, key, body.model_dump_json(), time.time()),
            )
        else:
            prev = db.execute(
                "SELECT config_json FROM resonance_config WHERE user_id=? AND kind=? AND id=?",
                (uid, kind, key),
            ).fetchone()
            if not prev:
                raise not_found("配置不存在")
            db.execute(
                "UPDATE resonance_config SET config_json=?,updated=? WHERE user_id=? AND kind=? AND id=?",
                (body.model_dump_json(), time.time(), uid, kind, key),
            )
            if kind == "strategies":
                old = r.Strategy.model_validate_json(prev[0])
                if any(
                    getattr(old, k) != getattr(body, k)
                    for k in ("market", "tracks", "blocks", "groups", "screen")
                ):
                    db.execute("DELETE FROM resonance_close WHERE user_id=? AND strategy=?", (uid, key))
                rules_changed = (old.entry, old.exit) != (body.entry, body.exit)
                keep = [s.symbol for s in body.symbols]
                _cancel(db, uid, key, keep if body.enabled and body.push and not rules_changed else None)
                if rules_changed:
                    db.execute("DELETE FROM resonance_state WHERE user_id=? AND strategy=?", (uid, key))
                else:
                    marks = ",".join("?" for _ in keep) or "''"
                    db.execute(
                        f"DELETE FROM resonance_state WHERE user_id=? AND strategy=? AND symbol NOT IN ({marks})",
                        [uid, key, *keep],
                    )
    return dict(body.model_dump(), id=key)


def delete(uid, kind, key):
    with closing(store.get_conn()) as db, db:
        if not db.execute(
            "DELETE FROM resonance_config WHERE user_id=? AND kind=? AND id=?", (uid, kind, key)
        ).rowcount:
            raise not_found("配置不存在")
        if kind == "strategies":
            _cancel(db, uid, key)
            db.execute("DELETE FROM resonance_close WHERE user_id=? AND strategy=?", (uid, key))
            db.execute("DELETE FROM resonance_state WHERE user_id=? AND strategy=?", (uid, key))
    return {"ok": True}


def universe(uid, strategy, conn):
    groups, blocks = set(strategy.groups), set(strategy.blocks)
    for track in configs(uid, "tracks"):
        if track["id"] in strategy.tracks and track["enabled"]:
            groups.update(track["groups"])
            blocks.update(track["blocks"])
    sources = {}
    if blocks:
        for symbol, name in conn.execute(
            _MEMBER_TREE
            + """
                SELECT mm.symbol,b.block_name FROM mm JOIN zy_block b ON b.block_code=mm.root_code
                WHERE mm.root_code IN (SELECT unnest(?))""",
            [sorted(blocks)],
        ).fetchall():
            sources.setdefault(symbol, set()).add(name)
    for w in service.get_watchlist(uid):
        selected = groups.intersection(w["groups"])
        if selected:
            try:
                symbol = r.TaskSymbol.model_validate(w).symbol
            except ValueError:
                continue
            sources.setdefault(symbol, set()).update(selected)
    names = {}
    for symbol, name in conn.execute(
        "SELECT symbol,name FROM stock_universe WHERE status='traded'"
    ).fetchall():
        if not strategy.market and symbol not in sources:
            continue
        if not settings.bj_enabled and is_bj(symbol):
            continue
        try:
            names[r.TaskSymbol(symbol=symbol).symbol] = name or symbol
        except ValueError:
            continue
    return names, sources


def latest(uid, key):
    with closing(store.get_conn()) as db:
        row = db.execute(
            "SELECT result_json FROM resonance_close WHERE user_id=? AND strategy=?", (uid, key)
        ).fetchone()
        return json.loads(row[0]) if row else None


def daily_values(conn, date, symbols):
    # 逐只处理前复权窗口，同一晚不同策略共享计算结果。
    where = (
        "symbol IN (SELECT unnest(?)) AND"
        if symbols is not None
        else "symbol IN (SELECT symbol FROM stock_universe WHERE status='traded') AND"
    )
    rows = conn.execute(
        f"""SELECT symbol,date,open,high,low,close FROM v_daily_ohlcv_qfq
        WHERE {where} close>0 AND high>0 AND low>0
        QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY date DESC)<=180
        ORDER BY symbol,date""",
        [symbols] if symbols is not None else [],
    )
    metrics = {}
    current, bars = None, []
    while batch := rows.fetchmany(4096):
        for symbol, day, op, h, l, c in batch:
            if symbol != current:
                current, bars = symbol, []
            bars.append({"date": str(day), "open": op, "high": h, "low": l, "close": c})
            if str(day) == date:
                metrics[symbol] = r.values(bars)
    return metrics


def select(strategy, names, sources, date, metrics):
    items = []
    evaluated = 0
    for symbol, name in names.items():
        v = metrics.get(symbol)
        hit = r.matches(strategy.screen, {"D": v})
        if hit:
            items.append(dict(symbol=symbol, name=name, sources=sorted(sources.get(symbol, [])), **v))
        evaluated += int(hit is not None)
    items.sort(key=lambda v: abs(v["gap"]))
    return {"date": date, "total": len(names), "evaluated": evaluated, "items": items}


def scan(uid, strategy, conn):
    names, sources = universe(uid, strategy, conn)
    date = conn.execute("SELECT max(date) FROM daily_ohlcv").fetchone()[0]
    date = str(date) if date else None
    metrics = daily_values(conn, date, list(names)) if names and date else {}
    return select(strategy, names, sources, date, metrics)
