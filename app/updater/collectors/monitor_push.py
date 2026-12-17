"""独立30秒监控：共享报价/计算，用户级持久化去重。网络期间不持有行情库连接。"""
from __future__ import annotations

import logging
import time

from ... import integrations
from ...auth import service, monitor_tasks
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
            if not service.can_use(u["id"], "monitor"):
                continue
            cfg = integrations.monitor_config(u["id"])
            channel = integrations.get_feishu(u["id"])
            tasks = monitor_tasks.active_tasks(u["id"])
            legacy = cfg["items"] if cfg["push"] else []
            if (legacy or tasks) and channel.get("webhook_url"):
                users.append((u["id"], legacy, channel, tasks))
        if not users:
            return
        codes = set()
        for _, items, _, tasks in users:
            codes.update(stock_monitor.normalize_code(it["symbol"]) for it in items
                         if any(it.get(k) for k in ("kd", "dkx", "macd")))
            codes.update(member["symbol"] for task in tasks for member in task["members"])
        codes = sorted(codes - {""})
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
        for uid, items, channel, tasks in users:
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
            # 发送前重新解析，暂停/删除或移出分组的成员不再发送本轮结果。
            current = {t["id"]: t for t in monitor_tasks.active_tasks(uid)} if tasks else {}
            for task in tasks:
                live_task = current.get(task["id"])
                if not live_task or live_task["rule"] != task["rule"]:
                    continue
                flags = [{**m, live_task["rule"]: True} for m in live_task["members"]]
                hits = stock_monitor.collect_hits(result, flags)
                send_task_hits(uid, live_task, hits, channel, now.date().isoformat())
    except Exception:
        logger.exception("[Monitor] 实时监控扫描失败")


def claim_task(conn, key: tuple, now: float) -> bool:
    cur = conn.execute("""INSERT INTO monitor_task_deliveries
        (user_id,task_id,symbol,kind,day,status,updated_at,message) VALUES (?,?,?,?,?,'sending',?,'')
        ON CONFLICT(user_id,task_id,symbol,kind,day) DO UPDATE SET status='sending',updated_at=excluded.updated_at
        WHERE (monitor_task_deliveries.status='failed' AND monitor_task_deliveries.updated_at <= ?)
           OR (monitor_task_deliveries.status='sending' AND monitor_task_deliveries.updated_at <= ?)""",
        (*key, now, now - 60, now - 120))
    conn.commit()
    return cur.rowcount == 1


def finish_task(conn, key: tuple, ok: bool, message: str, now: float) -> None:
    conn.execute("""UPDATE monitor_task_deliveries SET status=?,message=?,updated_at=?
        WHERE user_id=? AND task_id=? AND symbol=? AND kind=? AND day=?""",
        ("sent" if ok else "failed", message[:300], now, *key))
    conn.commit()


def send_task_hits(uid: str, task: dict, hits: list[dict], channel: dict, day: str) -> None:
    """同轮命中合并卡片，超过20条分批以适配飞书；逐股票持久化去重。"""
    for start in range(0, len(hits), 20):
        conn = get_conn()
        pending = []
        try:
            for hit in hits[start:start + 20]:
                key = (uid, task['id'], hit['symbol'], hit['kind'], day)
                if claim_task(conn, key, time.time()):
                    pending.append((key, hit))
            if not pending:
                continue
            lines = [('日线实时监控', f'本批命中{len(pending)}只 · 同一任务每只股票每种信号每日一次。盘中信号可能变化。')]
            for _, hit in pending:
                detail = f"{hit['kind_text']} · 现价 {hit.get('price')} · 信号日期 {hit.get('date')}\n行情时间 {hit.get('quote_time') or '—'}"
                if hit.get('fast') is not None:
                    detail += f" · K {hit['fast']:.4f} / D {hit['slow']:.4f}"
                lines.append((f"{hit.get('name') or ''} {hit['symbol']}", detail))
            payload = integrations.feishu_card('驭潮 · ' + task['name'], lines, 'orange')
            ok, msg = integrations.feishu_send(channel['webhook_url'], channel.get('secret') or '', payload)
            for key, _ in pending:
                finish_task(conn, key, ok, msg, time.time())
            if not ok:
                logger.warning('[MonitorTask] 推送失败 user=%s task=%s', uid, task['id'])
        finally:
            conn.close()
