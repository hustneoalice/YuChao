"""F04/F10/F11 · 按用户设置端点：偏好 / 自选 / 功能卡 / 大模型 BYOK / 飞书推送。"""
from typing import Literal

from fastapi import APIRouter, Depends

from ...auth import deps, service, monitor_tasks, resonance
from ...foundation import resonance as rules
from ...auth.deps import resolve_token
from ...contracts.auth import (CardsIn, CardsOut, FeishuIn, FeishuOut, LlmIn,
                               LlmOut, LlmTestIn, PrefsIn, PrefsOut, TestOut,
                               WatchlistIn, WatchlistOut)
from ...errors import ApiError
from ...foundation.db import get_conn
from ... import integrations

router = APIRouter(tags=["me"])


def _user(token: str | None = Depends(resolve_token)) -> dict:
    return deps.require_user(token)


@router.get("/me/prefs", response_model=PrefsOut, summary="当前用户偏好")
def get_prefs(user: dict = Depends(_user)):
    return PrefsOut(prefs=service.get_prefs(user["id"]))


@router.put("/me/prefs", response_model=PrefsOut, summary="写入偏好（深合并）")
def put_prefs(body: PrefsIn, user: dict = Depends(_user)):
    try:
        stored = service.put_prefs(user["id"], body.prefs)
    except service.AuthError as e:
        raise ApiError("prefs_error", e.message, e.status_code)
    return PrefsOut(prefs=stored)


@router.get("/me/watchlist", response_model=WatchlistOut, summary="云端自选列表")
def get_watchlist(user: dict = Depends(_user)):
    return WatchlistOut(items=service.get_watchlist(user["id"]))


@router.put("/me/watchlist", response_model=WatchlistOut,
            summary="整表替换云端自选（≤500）")
def put_watchlist(body: WatchlistIn, user: dict = Depends(_user)):
    try:
        items = service.put_watchlist(user["id"], [i.model_dump() for i in body.items])
    except service.AuthError as e:
        raise ApiError("watchlist_error", e.message, e.status_code)
    return WatchlistOut(items=items)  # type: ignore[arg-type]


@router.get("/me/cards", response_model=CardsOut, summary="云端功能卡配置")
def get_cards(user: dict = Depends(_user)):
    return CardsOut(items=service.get_cards(user["id"]))


@router.put("/me/cards", response_model=CardsOut, summary="整表替换功能卡配置")
def put_cards(body: CardsIn, user: dict = Depends(_user)):
    try:
        items = service.put_cards(user["id"], [i.model_dump() for i in body.items])
    except service.AuthError as e:
        raise ApiError("cards_error", e.message, e.status_code)
    return CardsOut(items=items)


# ── F11 · 大模型 BYOK（配置挂 prefs.llm，随 F04 云同步） ─────────────────

def _llm_out(cfg: dict) -> LlmOut:
    from ...ai.service import SYSTEM_PROMPT
    return LlmOut(base_url=cfg.get("base_url") or "", model=cfg.get("model") or "",
                  enabled=bool(cfg.get("enabled")),
                  key_set=bool(cfg.get("api_key")),
                  prompt=cfg.get("prompt") or "",
                  prompt_default=SYSTEM_PROMPT)


@router.get("/me/llm", response_model=LlmOut, summary="大模型 BYOK 配置（key 不回显）")
def get_llm(user: dict = Depends(_user)):
    return _llm_out(integrations.get_llm(user["id"]))


@router.put("/me/llm", response_model=LlmOut, summary="写入大模型配置（api_key 传空串清除）")
def put_llm(body: LlmIn, user: dict = Depends(_user)):
    cfg = integrations.put_llm(user["id"], body.model_dump())
    return _llm_out(cfg)


@router.post("/me/llm/test", response_model=TestOut, summary="大模型连通测试（chat/completions）")
def test_llm(body: LlmTestIn | None = None, user: dict = Depends(_user)):
    """优先测当前表单值（不必先保存）；未传的字段回落到已保存配置。"""
    cfg = integrations.get_llm(user["id"])
    base_url = ((body.base_url if body else None) or cfg.get("base_url") or "").strip()
    model = ((body.model if body else None) or cfg.get("model") or "").strip()
    api_key = ((body.api_key if body else None) or cfg.get("api_key") or "").strip()
    if not (base_url and model and api_key):
        return TestOut(ok=False, message="请填写接口地址、模型和 API Key")
    ok, msg = integrations.llm_test(base_url, api_key, model)
    return TestOut(ok=ok, message=msg)


# ── F10 · 飞书推送（配置挂 prefs.feishu） ─────────────────────────────────

def _feishu_out(cfg: dict) -> FeishuOut:
    return FeishuOut(enabled=bool(cfg.get("enabled")),
                     webhook_set=bool(cfg.get("webhook_url")),
                     has_secret=bool(cfg.get("secret")),
                     push_enabled=bool(cfg.get("push_enabled")),
                     push_times=integrations.normalize_times(cfg.get("push_times")),
                     push_last=str(cfg.get("push_last") or ""))


@router.get("/me/feishu", response_model=FeishuOut, summary="飞书推送配置（webhook 不回显）")
def get_feishu(user: dict = Depends(_user)):
    return _feishu_out(integrations.get_feishu(user["id"]))


@router.put("/me/feishu", response_model=FeishuOut, summary="写入飞书推送配置")
def put_feishu(body: FeishuIn, user: dict = Depends(_user)):
    cfg = integrations.put_feishu(user["id"], body.model_dump())
    return _feishu_out(cfg)


@router.post("/me/feishu/test", response_model=TestOut, summary="发送飞书测试消息")
def test_feishu(user: dict = Depends(_user)):
    cfg = integrations.get_feishu(user["id"])
    ok, msg = integrations.feishu_send(
        cfg.get("webhook_url") or "", cfg.get("secret") or "",
        integrations.feishu_text("驭潮 · 飞书推送测试消息 ✅"))
    return TestOut(ok=ok, message=msg)


@router.post("/me/feishu/targets/push", response_model=TestOut,
             summary="立即计算并推送两点乾坤")
def push_feishu_targets(user: dict = Depends(_user), conn=Depends(get_conn)):
    """用当前最新口径算一次（与定时任务同一函数），便于先看效果再开定时。"""
    cfg = integrations.get_feishu(user["id"])
    if not cfg.get("webhook_url"):
        return TestOut(ok=False, message="请先填写并保存飞书机器人地址")
    payload = integrations.liangdian_message(conn)
    if payload is None:
        return TestOut(ok=True, message="当前没有符合两点乾坤的标的，未发送")
    ok, msg = integrations.feishu_send(
        cfg["webhook_url"], cfg.get("secret") or "", payload)
    return TestOut(ok=ok, message=msg)


@router.post("/me/monitor/push", response_model=TestOut,
             summary="立即计算并推送个股监控（KD / DKX 金叉、MACD 背离）")
def push_monitor(user: dict = Depends(_user), conn=Depends(get_conn)):
    """监控列表取自 prefs.monitor（监控页保存时写入），与实时监控同一套计算；手动发送不受自动提醒去重限制。"""
    cfg = integrations.get_feishu(user["id"])
    if not cfg.get("webhook_url"):
        return TestOut(ok=False, message="请先在 设置 → 飞书推送 填写机器人地址")
    payload, hits = integrations.monitor_push_payload(conn, user["id"])
    if payload is None:
        return TestOut(ok=True, message="当前监控列表没有命中的信号，未发送")
    ok, msg = integrations.feishu_send(
        cfg["webhook_url"], cfg.get("secret") or "", payload)
    return TestOut(ok=ok, message=f"{msg}（命中 {hits} 项）" if ok else msg)


@router.get("/me/monitor/events", summary="当前用户最近监控推送记录")
def monitor_events(user: dict = Depends(_user)):
    from ...auth.store import get_conn as user_conn
    conn = user_conn()
    try:
        rows = conn.execute("""SELECT symbol,kind,day,status,updated_at
            FROM monitor_deliveries WHERE user_id=? ORDER BY updated_at DESC LIMIT 100""",
            (user["id"],)).fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


@router.get("/me/monitor/liangdian", summary="预览两点乾坤全市场命中结果，不推送")
def preview_liangdian(user: dict = Depends(_user), conn=Depends(get_conn)):
    return integrations.liangdian_scan(conn, ready_only=True)


@router.get("/me/monitor/tasks", summary="当前用户的多股票监控任务")
def get_monitor_tasks(user: dict = Depends(_user)):
    return monitor_tasks.list_tasks(user["id"])


@router.post("/me/monitor/tasks", summary="创建多股票或分组监控任务")
def create_monitor_task(body: monitor_tasks.TaskIn, user: dict = Depends(_user)):
    return monitor_tasks.save_task(user["id"], body)


@router.put("/me/monitor/tasks/{task_id}", summary="修改或暂停监控任务")
def update_monitor_task(task_id: str, body: monitor_tasks.TaskIn, user: dict = Depends(_user)):
    return monitor_tasks.save_task(user["id"], body, task_id)


@router.delete("/me/monitor/tasks/{task_id}", summary="删除监控任务，保留历史推送记录")
def delete_monitor_task(task_id: str, user: dict = Depends(_user)):
    monitor_tasks.delete_task(user["id"], task_id)
    return {"ok": True}


@router.get('/me/resonance', summary='个人赛道、共振策略及条件目录')
def resonance_overview(user: dict = Depends(_user), conn=Depends(get_conn)):
    return resonance.overview(user['id'], conn)


@router.get('/me/resonance/live/{key}', summary='共振监控最新计算状态')
def resonance_live(key: str, user: dict = Depends(_user)):
    return resonance.live(user['id'],key)


@router.get('/me/resonance/events', summary='共振监控信号记录')
def resonance_events(user: dict = Depends(_user)):
    return resonance.events(user['id'])


@router.post('/me/resonance/scan', summary='按最新日线筛选共振标的')
def resonance_scan(body: rules.Strategy, user: dict = Depends(_user), conn=Depends(get_conn)):
    return resonance.scan(user['id'], body, conn)


@router.post('/me/resonance/tracks')
def create_track(body: rules.Track, user: dict = Depends(_user)):
    return resonance.save(user['id'], 'tracks', body)


@router.put('/me/resonance/tracks/{key}')
def update_track(key: str, body: rules.Track, user: dict = Depends(_user)):
    return resonance.save(user['id'], 'tracks', body, key)


@router.post('/me/resonance/strategies')
def create_strategy(body: rules.Strategy, user: dict = Depends(_user)):
    return resonance.save(user['id'], 'strategies', body)


@router.put('/me/resonance/strategies/{key}')
def update_strategy(key: str, body: rules.Strategy, user: dict = Depends(_user)):
    return resonance.save(user['id'], 'strategies', body, key)


@router.delete('/me/resonance/{kind}/{key}')
def delete_resonance(kind: Literal['tracks','strategies'], key: str, user: dict = Depends(_user)):
    return resonance.delete(user['id'], kind, key)


@router.get('/me/resonance/close/{key}', summary='当前用户上一次收盘筛选快照')
def resonance_close(key: str, user: dict = Depends(_user)):
    return resonance.latest(user['id'],key)
