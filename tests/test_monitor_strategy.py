from app import integrations
from app.foundation.repo import market


def test_scan_matches_card_and_only_includes_today_cross(monkeypatch):
    rows = [{"symbol": "300274", "name": "阳光电源", "mid_orange": True, "close": 66., "seg": 3},
            {"symbol": "600000", "mid_orange": False},
            {"symbol": "600001", "mid_orange": True}]
    trends = {"300274": {"trend_data_date": "2026-12-11", "trend_cross_ago": 0, "trend_value": 2.},
              "600000": {"trend_data_date": "2026-12-11", "trend_cross_ago": 0, "trend_value": 2.},
              "600001": {"trend_data_date": "2026-12-11", "trend_cross_ago": 1, "trend_value": 2.}}
    monkeypatch.setattr(market, "stock_targets_universe", lambda conn: (rows, {"as_of": "2026-12-11"}))
    monkeypatch.setattr(market, "stock_target_trends", lambda conn: trends)
    out = integrations.liangdian_scan(None)
    assert [r["symbol"] for r in out["items"]] == ["300274"]
    card = integrations.liangdian_message(None)
    assert "300274" in str(card)
    assert "600001" not in str(card)


def test_live_strategy_calls_actual_market_module(monkeypatch):
    monkeypatch.setattr(market, "stock_targets_universe", lambda conn: ([{"symbol": "300274", "mid_orange": True}], {"as_of": "2026-12-11", "trend_as_of": "2026-12-10", "provisional": True}))
    monkeypatch.setattr(market, "stock_target_trends", lambda conn: {"300274": {"trend_value": -2}})
    monkeypatch.setattr(market, "live_trend_summaries", lambda conn, codes: {"300274": {"trend_data_date": "2026-12-11", "trend_cross_ago": 0, "trend_value": 1.}})
    out = integrations.liangdian_scan(None)
    assert out["provisional"] is True
    assert len(out["items"]) == 1


def test_channel_save_keeps_existing_strategy_and_preview_is_read_only(tmp_path, monkeypatch, client):
    from app.config import settings
    from app.auth import store, service
    monkeypatch.setattr(settings, "userdb_path", tmp_path / "strategy.sqlite3")
    monkeypatch.setattr(store, "_init_for", None)
    u = client.post("/api/v1/auth/register", json={"email": "strategy@example.com", "password": "password8"}).json()
    headers = {"Authorization": f"Bearer {u['token']}"}
    service.put_prefs(u['user']['id'], {"feishu": {"webhook_url": "https://example.com/hook", "push_enabled": True, "push_times": ["09:45", "14:30"], "enabled": True}})
    out = client.put("/api/v1/me/feishu", headers=headers, json={"secret": "new-signature"})
    assert out.status_code == 200
    assert out.json()['push_times'] == ["09:45", "14:30"]
    assert out.json()['push_enabled'] and out.json()['enabled']
    monkeypatch.setattr(integrations, "liangdian_scan", lambda conn, **kwargs: {"items": [], "total": 0, "as_of": "2026-12-11", "provisional": False})
    monkeypatch.setattr(integrations, "feishu_send", lambda *args: (_ for _ in ()).throw(AssertionError("preview must never send")))
    assert client.get("/api/v1/me/monitor/liangdian").status_code == 401
    assert client.get("/api/v1/me/monitor/liangdian", headers=headers).json()['total'] == 0


def test_preview_waits_for_ready_snapshots_without_full_recompute(monkeypatch):
    monkeypatch.setattr(market, "target_scan_snapshot", lambda conn: None)
    monkeypatch.setattr(market, "target_trend_snapshot", lambda conn: None)
    monkeypatch.setattr(market, "stock_targets_universe", lambda conn: (_ for _ in ()).throw(AssertionError("preview must not launch a full-market cold computation")))
    out = integrations.liangdian_scan(None, ready_only=True)
    assert out['status'] == 'waiting'
    assert out['items'] == []
    assert out['message']
