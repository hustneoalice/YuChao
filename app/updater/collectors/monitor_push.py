"""独立30秒监控：共享报价/计算，用户级持久化去重。网络期间不持有行情库连接。"""
from __future__ import annotations

import logging
import time

from ... import integrations
from ...auth import service
from ...auth.store import get_conn
from ...foundation import stock_monitor
from ...foundation.db import open_conn
from ..trading_calendar import is_trading_day
from ..util import now_cst

logger = logging.getLogger("yuchao.updater")


def claim(conn, key: tuple, now: float) -> bool:
    """原子租约；失败退避60秒，处理中租约120秒，成功永久保留。"""
    cur = conn.execute("""INSERT INTO monitor_deliveries
        (user_id,symbol,kind,day,status,updated_at,message) VALUES (?,?,?,?,'sending',?,'')
        ON CONFLICT(user_id,symbol,kind,day) DO UPDATE SET status='sending',updated_at=excluded.updated_at
        WHERE (monitor_deliveries.status='failed' AND monitor_deliveries.updated_at <= ?)
           OR (monitor_deliveries.status='sending' AND monitor_deliveries.updated_at <= ?)""",
        (*key, now, now - 60, now - 120))
    conn.commit()
    return cur.rowcount == 1


def finish(conn, key: tuple, ok: bool, message: str, now: float) -> None:
    conn.execute("""UPDATE monitor_deliveries SET status=?,message=?,updated_at=?
        WHERE user_id=? AND symbol=? AND kind=? AND day=?""",
        ("sent" if ok else "failed", message[:300], now, *key))
    conn.commit()


def in_session(now) -> bool:
    hm = now.strftime("%H:%M")
    return is_trading_day(now) and ("09:30" <= hm <= "11:30" or "13:00" <= hm <= "15:00")


def tick() -> None:
    now = now_cst()
    if not in_session(now):
        return
    try:
        users = []
        for u in service.list_users():
            cfg = integrations.monitor_config(u["id"])
            channel = integrations.get_feishu(u["id"])
            if cfg["push"] and cfg["items"] and channel.get("webhook_url"):
                users.append((u["id"], cfg["items"], channel))
        if not users:
            return
        codes = sorted({stock_monitor.normalize_code(it["symbol"]) for _, items, _ in users for it in items
                        if any(it.get(k) for k in ("kd", "dkx", "macd"))} - {""})
        if not codes:
            return
        conn = open_conn()
        try:
            bars, names = stock_monitor._load(conn, codes)
        finally:
            conn.close()
        bars = stock_monitor.complete_history(bars, now)
        quotes = stock_monitor.fetch_live_quotes(codes)
        now = now_cst()
        if not in_session(now):
            return
        result = {"items": [], "as_of": now.date().isoformat()}
        for start in range(0, len(codes), 60):
            chunk = codes[start:start + 60]
            history = ({s: bars[s] for s in chunk}, names)
            result["items"].extend(stock_monitor.scan(None, chunk, quotes, now, history)["items"])
        for uid, items, channel in users:
            for hit in stock_monitor.collect_hits(result, items):
                key = (uid, hit["symbol"], hit["kind"], now.date().isoformat())
                db = get_conn()
                try:
                    if not claim(db, key, time.time()):
                        continue
                    detail = (f"{hit['kind_text']} · 日线 · 现价 {hit.get('price')}\n"
                              f"行情时间 {hit.get('quote_time') or '—'} · 信号日期 {hit.get('date')}\n"
                              "盘中信号，收盘前可能变化；同一规则每日提醒一次。")
                    if hit.get("fast") is not None:
                        detail += f"\nK={hit['fast']:.4f} · D={hit['slow']:.4f} · 参数9/3/3"
                    payload = integrations.feishu_card("驭潮 · 个股实时监控", [
                        (f"{hit.get('name') or ''} {hit['symbol']}", detail)], "orange")
                    ok, msg = integrations.feishu_send(channel["webhook_url"], channel.get("secret") or "", payload)
                    finish(db, key, ok, msg, time.time())
                    if not ok:
                        logger.warning("[Monitor] 推送失败 user=%s symbol=%s kind=%s", *key[:3])
                finally:
                    db.close()
    except Exception:
        logger.exception("[Monitor] 实时监控扫描失败")
