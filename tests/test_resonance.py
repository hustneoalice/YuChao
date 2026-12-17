from datetime import datetime

import pytest
from pydantic import ValidationError

from app.auth import store
from app.config import settings
from app.foundation import resonance as r
from app.foundation import stock_monitor
from app.updater.collectors import resonance_push as worker


def rule(*keys, period="D", op="all"):
    return {
        "op": op,
        "groups": [
            {
                "op": op,
                "conditions": [{"key": k, "period": period} if isinstance(k, str) else k for k in keys],
            }
        ],
    }


def candles():
    return [
        {"date": str(i), "open": 10 + i, "high": 12 + i, "low": 9 + i, "close": 11 + i} for i in range(80)
    ]


def test_values_match_and_direction():
    bars = candles()
    bars[-1].update(close=95.0, high=96.0)
    v = r.values(bars)
    kd = stock_monitor.kd_state(bars)
    assert (v["k"], v["d"]) == pytest.approx((kd["k"], kd["d"]))
    assert v["above"] and v["hist"] > 0
    for op, hist, key in [
        (90, 1, "up_red"),
        (90, -1, "up_green"),
        (99, -1, "down_green"),
        (99, 1, "down_red"),
    ]:
        for x in ["up_red", "down_red", "up_green", "down_green"]:
            rt = r.Rule.model_validate(rule(x))
            assert r.matches(rt, {"D": dict(v, open=op, hist=hist)}) is (x == key)
            assert not r.matches(rt, {"D": dict(v, open=95, hist=hist)})
            assert not r.matches(rt, {"D": dict(v, open=op, hist=0)})


def test_nested_and_or_conflicts_and_missing():
    v = r.values(candles())
    group = rule("long")
    group["groups"] += rule("up_green", "up_red", period="15", op="any")["groups"]
    rt = r.Rule.model_validate(group)
    assert r.matches(rt, {"D": v, "15": dict(v, hist=-1)})
    assert not r.matches(rt, {"D": dict(v, above=False), "15": dict(v, hist=-1)})
    assert r.matches(rt, {"D": v}) is None
    for keys in [("red", "green"), ("up_green", "red"), ("kd_gold", "kd_below"), ("long", "dkx_death")]:
        with pytest.raises(ValidationError):
            r.Rule.model_validate(rule(*keys))
    with pytest.raises(ValidationError):
        r.Strategy(name="test", screen=rule("long", period="15"))
    with pytest.raises(ValidationError):
        r.Rule.model_validate(rule({"key": "gap", "n": -1}))


def test_recovery_and_green_shrink():
    v = r.values(candles())
    rt = r.Rule.model_validate(
        rule(
            "kd_below",
            "rising",
            {"key": "gap", "n": 3},
            {"key": "narrow", "n": 2},
            {"key": "green_shrink", "n": 2},
        )
    )
    v.update(k=30, d=32, k_up=True, death=4, narrow=2, hist=-1, green_shrink=2)
    assert r.matches(rt, {"D": v})
    for patch in [{"d": 34}, {"narrow": 1}, {"k_up": False}, {"green_shrink": 1}, {"death": None}]:
        assert not r.matches(rt, {"D": {**v, **patch}})


@pytest.fixture
def userdb(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "userdb_path", tmp_path / "res.sqlite3")
    monkeypatch.setattr(store, "_init_for", None)


def test_api_scope_isolation_and_watch(userdb, client):
    def headers(name):
        token = client.post(
            "/api/v1/auth/register", json={"email": name + "@example.com", "password": "password8"}
        ).json()["token"]
        return {"Authorization": "Bearer " + token}

    a, b = headers("a"), headers("b")
    url = "/api/v1/me/resonance"
    assert client.get(url).status_code == 401
    client.put(
        "/api/v1/me/watchlist",
        headers=a,
        json={"items": [{"symbol": "600519", "name": "贵州茅台", "groups": ["持仓"]}]},
    )
    track = client.post(url + "/tracks", headers=a, json={"name": "观察", "groups": ["持仓"]}).json()
    data = {
        "name": "测试",
        "tracks": [track["id"]],
        "screen": rule("long"),
        "entry": rule("kd_gold", period="15"),
        "exit": rule("dkx_death"),
    }
    out = client.post(url + "/scan", headers=a, json=data).json()
    assert [s["symbol"] for s in out["items"]] == ["600519"]
    assert out["date"] == "2026-10-30"
    assert not client.post(url + "/scan", headers=b, json=data).json()["items"]
    data.update(symbols=[{"symbol": "600519"}] * 2, enabled=True)
    saved = client.post(url + "/strategies", headers=a, json=data).json()
    assert len(saved["symbols"]) == 1
    assert client.get(url, headers=b).json()["strategies"] == []
    assert client.put(url + "/strategies/" + saved["id"], headers=b, json=data).status_code == 404
    assert client.delete(url + "/strategies/" + saved["id"], headers=a).status_code == 200


def test_sessions_and_close():
    for hm, p, expected in [
        ("09:30", 60, "10:30"),
        ("09:59", 15, "10:00"),
        ("11:30", 60, "11:30"),
        ("13:01", 60, "14:00"),
        ("15:00", 5, "15:00"),
    ]:
        assert worker.bar_end(datetime.fromisoformat("2026-12-17 " + hm), p).strftime("%H:%M") == expected
    assert worker.bar_end(datetime.fromisoformat("2026-12-17 12:00"), 15) is None


def test_transition_dedup_and_close():
    state = {}

    def update(hit, closed=False, stamp="10:00"):
        return worker.transition(state, hit, stamp, closed, "both")

    assert update(True) == "盘中触发"
    assert not update(True)
    assert update(False) == "盘中失效"
    assert update(True) == "盘中触发"
    assert update(True, True) == "收线确认"
    assert not update(True, True)
    assert not update(True, False, "10:15")
    assert not update(True, True, "10:15")
    assert not update(False, False, "10:30")
    assert update(True, False, "10:30") == "盘中触发"


def test_stock_scope_union_and_pause(userdb, client):
    auth = client.post(
        "/api/v1/auth/register", json={"email": "tracks@sample.com", "password": "password8"}
    ).json()
    h = {"Authorization": "Bearer " + auth["token"]}
    url = "/api/v1/me/resonance"
    t = client.post(
        url + "/tracks", headers=h, json={"name": "组合", "blocks": ["G000021", "TC000001"]}
    ).json()
    data = {"name": "日线", "tracks": [t.pop("id")], "blocks": ["G000021"], "screen": rule("long")}
    assert client.post(url + "/scan", headers=h, json=data).json()["total"] == 3
    t["enabled"] = False
    assert client.put(url + "/tracks/" + data["tracks"][0], headers=h, json=t).status_code == 200
    assert client.post(url + "/scan", headers=h, json=data).json()["total"] == 2


def test_intraday_quote_cannot_use_day_high_or_stale_history():
    seq = candles()
    seq[-1]["date"] = "2026-12-17 10:30"
    seq[-2]["date"] = "2026-12-17 10:00"
    q = {"time": "2026-12-17 10:06:30", "price": 91.0, "high": 500.0, "low": 1.0}
    now = datetime.fromisoformat("2026-12-17 10:06:34")
    active, closed = worker.snapshots(seq, q, now, "30")
    assert closed["date"] == "2026-12-17 10:00"
    assert active["date"] == "2026-12-17 10:30" and active["open"] == 89
    assert active["k"] == pytest.approx(stock_monitor.kd_state(seq)["k"])
    assert worker.snapshots(seq, dict(q, time="2026-12-17 10:05:00"), now, "30") is None
    assert worker.snapshots(seq[:-1], q, now, "30") is None


def test_scheduler_and_delivery_lifecycle(userdb, monkeypatch):
    from app.auth import resonance as storage
    from app.updater.scheduler import build_scheduler
    monkeypatch.setattr(worker, "can_use", lambda uid, feature: True)

    assert build_scheduler(object()).get_job("interval:resonance").trigger.interval.total_seconds() == 5
    job = r.Strategy(
        name="共振",
        screen=rule("long"),
        entry=rule("up_red", period="15"),
        exit=rule("down_green", period="15"),
        enabled=True,
        push=True,
        symbols=[{"symbol": "300274"}],
    )
    key = storage.save("u", "strategies", job)["id"]
    data = candles()
    data[-1].update(date="2026-12-17 10:15", open=89.0, close=98.0, high=100.0)
    data[-2].update(date="2026-12-17 10:00")
    now = datetime.fromisoformat("2026-12-17 10:04:20")
    q = {"name": "阳光电源", "price": 98.0, "time": str(now)}
    monkeypatch.setattr(worker, "now_cst", lambda: now)
    monkeypatch.setattr(worker, "_cache", {("300274", "15"): (0, data)})
    monkeypatch.setattr(worker, "_history", lambda *args: None)
    monkeypatch.setattr(stock_monitor, "fetch_live_quotes", lambda symbols: {"300274": q})
    sent = []
    monkeypatch.setattr(worker.integrations, "get_feishu", lambda uid: {"webhook_url": "https://example.com"})
    monkeypatch.setattr(worker.integrations, "feishu_send", lambda u, k, p: (sent.append(p) is None, "ok"))
    worker.tick()
    worker.tick()
    worker.deliver()
    worker.deliver()
    assert len(sent) == 1 and "15分" in str(sent[0]) and "阳线" in str(sent[0])
    assert storage.events("u")[0]["status"] == "sent"
    assert storage.live("u", key)["300274"]["periods"]["15"]["close"] == 98
    assert storage.live("v", key) == {}
    assert not storage.events("v")
    q["price"] = 80.0
    worker.tick()
    assert {e["signal"] for e in storage.events("u")} == {"盘中失效", "盘中触发"}
    assert any(e["phase"] == "离场" for e in storage.events("u"))
    job.enabled = False
    storage.save("u", "strategies", job, key)
    worker.deliver()
    assert len(sent) == 1
    job.enabled = True
    storage.save("u", "strategies", job, key)
    worker.deliver()
    assert len(sent) == 1


def test_mixed_close_ignores_incomplete_current_and_old_signal():
    cfg = r.Rule.model_validate(rule({"key": "long", "period": "D"}, {"key": "kd_gold", "period": "15"}))
    v = r.values(candles())
    frames = {
        "D": (dict(v, date="2026-12-17 15:00"), dict(v, date="2026-12-16 15:00", above=False)),
        "15": (
            dict(v, date="2026-12-17 10:15", kd_gold=True),
            dict(v, date="2026-12-17 10:00", kd_gold=False),
        ),
    }
    state = {}
    assert worker.evaluate(cfg, frames, state, "2026-12-17 10:05:00")[0][0] == "盘中触发"
    frames["15"] = (dict(v, date="2026-12-17 10:30", kd_gold=False), frames["15"][0])
    assert worker.evaluate(cfg, frames, state, "2026-12-17 10:15:05")[0][0] == "收线失效"
    assert not worker.evaluate(cfg, frames, state, "2026-12-17 10:15:10")


def test_or_exit_reports_second_risk_even_when_first_still_active():
    rule_obj = r.Rule.model_validate(rule("kd_death", "dkx_death", op="any"))
    v = dict(r.values(candles()), date="2026-12-17 15:00", death=0, dkx_death=False)
    prev = dict(v, date="2026-12-16 15:00", death=2)
    frames = {"D": (v, prev)}
    state = {}
    assert worker.evaluate(rule_obj, frames, state, "2026-12-17 10:05:00")[0][0] == "盘中触发"
    v["dkx_death"] = True
    changes = worker.evaluate(rule_obj, frames, state, "2026-12-17 10:06:00")
    assert len(changes) == 1 and "DKX" in changes[0][1]
    assert not worker.evaluate(rule_obj, frames, state, "2026-12-17 10:07:00")


def test_close_only_and_live_only():
    state = {}
    assert worker.transition(state, True, "10:30", False, "close") is None
    assert worker.transition(state, True, "10:30", True, "close") == "收线确认"
    state = {}
    assert worker.transition(state, True, "10:30", False, "live") == "盘中触发"
    assert worker.transition(state, True, "10:30", True, "live") is None


def test_after_close_only_current_day_and_user_scope(userdb, client, monkeypatch):
    from app.auth import resonance as storage
    from app.updater.scheduler import build_scheduler
    monkeypatch.setattr(worker, "can_use", lambda uid, feature: True)

    assert build_scheduler(object()).get_job("cron:resonance_close")
    job = r.Strategy(name="盘后筛选", market=True, screen=rule("long"))
    key = storage.save("u", "strategies", job)["id"]
    monkeypatch.setattr(worker, "is_trading_day", lambda dt: True)
    monkeypatch.setattr(worker, "now_cst", lambda: datetime.fromisoformat("2026-11-02 18:30:00"))
    worker.screen_close()
    assert storage.latest("u", key) is None
    monkeypatch.setattr(worker, "now_cst", lambda: datetime.fromisoformat("2026-10-30 18:30:00"))
    worker.screen_close()
    assert storage.latest("u", key)["date"] == "2026-10-30"
    assert len(storage.latest("u", key)["items"]) == 3
    assert storage.latest("v", key) is None
    assert storage.configs("u", "strategies")[0]["symbols"] == []
    job.market = False
    storage.save("u", "strategies", job, key)
    assert storage.latest("u", key) is None
