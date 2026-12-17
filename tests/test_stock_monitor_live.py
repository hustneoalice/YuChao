from datetime import datetime
from zoneinfo import ZoneInfo

from app.foundation import stock_monitor as monitor


def test_kd_matches_chart_seed_and_cross():
    seq = [{"date": f"2026-12-{i+1:02}", "high": 10., "low": 0., "close": 5.} for i in range(10)]
    seq[-1]["close"] = 9.
    state = monitor.kd_state(seq)
    assert state["hit"] is True
    assert abs(state["k"] - 63.3333333333) < 1e-8
    assert abs(state["d"] - 54.4444444444) < 1e-8
    assert monitor.kd_state(seq[:-1])["hit"] is False


def test_live_bar_replaces_same_day_and_normalizes_adjustment():
    seq = [{"date": "2026-12-10", "close": 50., "high": 51., "low": 49.},
           {"date": "2026-12-11", "close": 51., "high": 52., "low": 50.}]
    q = {"date": "2026-12-11", "time": "2026-12-11 10:00:00", "price": 104.,
         "high": 106., "low": 100., "pre_close": 100.}
    now = datetime(2026, 12, 11, 10, 0, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    bars, fresh = monitor.live_bars(seq, q, now)
    assert fresh
    assert len(bars) == 2
    assert bars[-1]["close"] == 52.
    assert bars[-1]["high"] == 53.
    assert seq[-1]["close"] == 51.


def test_stale_quote_and_missing_history_do_not_trigger():
    now = datetime(2026, 12, 11, 10, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
    q = {"date": "2026-12-11", "time": "2026-12-11 10:00:00", "price": 10., "high": 10., "low": 9., "pre_close": 9.}
    assert monitor.live_bars([], q, now)[1] is False
    assert monitor.live_bars([{"date": "2026-12-10", "close": 9., "high": 9., "low": 8.}], q, now)[1] is False


def test_daily_delivery_claim_is_persistent_and_tenant_scoped():
    import sqlite3
    from app.auth.store import SCHEMA
    from app.updater.collectors import monitor_push
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    key = ("u1", "300274", "kd", "2026-12-11")
    assert monitor_push.claim(conn, key, 1000)
    assert not monitor_push.claim(conn, key, 1030)
    monitor_push.finish(conn, key, True, "已送达", 1040)
    assert not monitor_push.claim(conn, key, 5000)
    assert monitor_push.claim(conn, ("u2", *key[1:]), 1050)
    assert monitor_push.claim(conn, (key[0], key[1], "dkx", key[3]), 1050)


def test_failed_delivery_retries_after_backoff():
    import sqlite3
    from app.auth.store import SCHEMA
    from app.updater.collectors import monitor_push
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    key = ("u1", "300274", "kd", "2026-12-11")
    assert monitor_push.claim(conn, key, 1000)
    monitor_push.finish(conn, key, False, "网络错误", 1010)
    assert not monitor_push.claim(conn, key, 1030)
    assert monitor_push.claim(conn, key, 1080)


def test_kd_and_dkx_are_independent_subscriptions():
    result = {"items": [{"symbol": "300274", "date": "2026-12-11",
                          "kd": {"hit": True, "k": 60, "d": 55},
                          "dkx": {"hit": True, "date": "2026-12-11"}}]}
    assert [h["kind"] for h in monitor.collect_hits(result, [{"symbol": "300274", "kd": True}])] == ["kd"]
    assert [h["kind"] for h in monitor.collect_hits(result, [{"symbol": "300274", "kd": True, "dkx": True}])] == ["kd", "dkx"]


def test_scan_suppresses_old_signals_and_reports_live_date(monkeypatch):
    now = datetime(2026, 12, 11, 10, 0, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    from datetime import timedelta
    day = now.date() - timedelta(days=50)
    seq = [{"date": (day + timedelta(days=i)).isoformat(), "close": 5., "high": 10., "low": 0.} for i in range(50)]
    monkeypatch.setattr(monitor, "_load", lambda *args: ({"300274": seq}, {"300274": "阳光电源"}))
    q = {"date": "2026-12-11", "time": "2026-12-11 10:00:00", "price": 9.,
         "high": 10., "low": 0.1, "pre_close": 5.}
    out = monitor.scan(None, ["300274"], {"300274": q}, now)
    assert out["as_of"] == "2026-12-11"
    assert out["items"][0]["kd"]["hit"]
    old = monitor.scan(None, ["300274"], {}, now)
    assert old["items"][0]["stale"]
    assert not old["items"][0]["dkx"]["hit"]


def test_scheduler_has_independent_thirty_second_monitor():
    from app.updater.scheduler import build_scheduler
    sched = build_scheduler(object())
    job = sched.get_job("interval:stock_monitor")
    assert job.trigger.interval.total_seconds() == 30


def test_quote_parser_preserves_exchange_timestamp(monkeypatch):
    from app.updater.collectors import sources
    p = ["0"] * 55
    p[1], p[3], p[30] = "阳光电源", "100", "20261211100005"
    monkeypatch.setattr(sources, "_get_text", lambda url: 'v_sz300274="' + '~'.join(p) + '"')
    row = sources.fetch_qt_snapshot(["300274"], with_date=True, with_time=True)["300274.SZ"]
    assert row[-2:] == ("2026-12-11", "2026-12-11 10:00:05")


def test_background_tick_shares_scan_and_deduplicates_users(tmp_path, monkeypatch):
    from app.updater.collectors import monitor_push as worker
    from app.auth import store
    from app.config import settings
    monkeypatch.setattr(settings, "userdb_path", tmp_path / "monitor.sqlite3")
    monkeypatch.setattr(store, "_init_for", None)
    now = datetime(2026, 12, 11, 10, 0, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(worker, "now_cst", lambda: now)
    monkeypatch.setattr(worker.service, "can_use", lambda uid, feature: True)
    monkeypatch.setattr(worker.service, "list_users", lambda: [{"id": "a"}, {"id": "b"}])
    monkeypatch.setattr(worker.integrations, "monitor_config", lambda uid: {
        "push": True, "items": [{"symbol": "300274.SZ", "kd": True, "dkx": uid == "a"}]})
    monkeypatch.setattr(worker.integrations, "get_feishu", lambda uid: {"webhook_url": uid})
    fetched, scans, sent = [], [], []
    monkeypatch.setattr(monitor, "fetch_live_quotes", lambda codes: fetched.append(codes) or {})
    class Connection:
        def close(self): pass
    monkeypatch.setattr(worker, "open_conn", Connection)
    monkeypatch.setattr(monitor, "_load", lambda conn, codes: ({s: [] for s in codes}, {}))
    monkeypatch.setattr(monitor, "complete_history", lambda bars, now: bars)
    def scan(conn, codes, quotes, when, history):
        scans.append(codes)
        return {"items": [{"symbol": "300274", "name": "阳光电源", "date": "2026-12-11", "price": 100,
                           "kd": {"hit": True, "k": 60, "d": 55},
                           "dkx": {"hit": True, "date": "2026-12-11"}}]}
    monkeypatch.setattr(monitor, "scan", scan)
    monkeypatch.setattr(worker.integrations, "feishu_send", lambda url, secret, payload: (sent.append(url) is None, "ok"))
    worker.tick()
    worker.tick()
    assert fetched == [["300274"], ["300274"]]
    assert len(scans) == 2  # 每轮所有用户共享一次计算
    assert sent == ["a", "a", "b"]


def test_no_background_requests_outside_trading_session(monkeypatch):
    from app.updater.collectors import monitor_push as worker
    now = datetime(2026, 12, 11, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(worker, "now_cst", lambda: now)
    monkeypatch.setattr(worker.service, "list_users", lambda: (_ for _ in ()).throw(AssertionError("should not run")))
    worker.tick()


def test_incomplete_local_history_uses_cached_remote_qfq(monkeypatch):
    from app.updater.collectors import sources
    calls = []
    def fetch(code, count, fqt, end):
        calls.append((code, fqt, end))
        return [{"t": "2026-12-10", "c": 5., "h": 6., "l": 4.}]
    monkeypatch.setattr(sources, "fetch_kline_tx", fetch)
    monitor.remote_history.cache_clear()
    now = datetime(2026, 12, 11, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    bars = {"300274": [{"date": "2026-12-04", "close": 4., "high": 5., "low": 3.}]}
    for _ in range(2):
        out = monitor.complete_history(bars, now)
        assert out["300274"][-1]["date"] == "2026-12-10"
    assert calls == [("300274", "qfq", "2026-12-10")]


def test_monitor_delivery_history_is_private(tmp_path, monkeypatch, client):
    from app.auth import store
    from app.config import settings
    from app.updater.collectors import monitor_push
    monkeypatch.setattr(settings, "userdb_path", tmp_path / "private.sqlite3")
    monkeypatch.setattr(store, "_init_for", None)
    users = []
    for i in range(2):
        u = client.post("/api/v1/auth/register", json={"email": f"monitor{i}@example.com", "password": "password8"}).json()
        users.append(u)
    db = store.get_conn()
    try:
        for u in users:
            key = (u["user"]["id"], "300274", "kd", "2026-12-11")
            assert monitor_push.claim(db, key, 1000)
            monitor_push.finish(db, key, True, "ok", 1010)
    finally:
        db.close()
    assert client.get("/api/v1/me/monitor/events").status_code == 401
    for u in users:
        r = client.get("/api/v1/me/monitor/events", headers={"Authorization": f"Bearer {u['token']}"})
        assert r.status_code == 200
        assert len(r.json()["items"]) == 1
        assert r.json()["items"][0]["status"] == "sent"
