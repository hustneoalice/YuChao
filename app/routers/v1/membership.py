"""支付宝电脑网站支付（公钥模式）。只以支付宝异步通知核销。"""
import base64
import json
import re
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse

from ...auth import deps, membership as m
from ...auth.store import get_conn
from ...config import settings as cfg
from ...errors import ApiError

router = APIRouter(tags=["membership"])


def user(token=Depends(deps.resolve_token)):
    return deps.require_user(token)


def admin(u=Depends(user)):
    return deps.require_admin(u)


def gate(request: Request, token=Depends(deps.resolve_token)):
    path = request.scope["route"].path.removeprefix(cfg.api_v1_prefix)
    if path.startswith("/data/") and request.method != "GET":
        deps.require_admin(deps.require_user(token))
    if any(path == k or path.startswith(k + "/") for k in m.PATHS):
        m.check(path, deps.current_user(token))


def ready():
    if not (cfg.alipay_app_id and cfg.alipay_seller_id and cfg.alipay_notify_url.startswith("https://")
            and cfg.jwt_secret != type(cfg).model_fields["jwt_secret"].default
            and (not cfg.admin_seed or cfg.admin_password != type(cfg).model_fields["admin_password"].default)):
        return False
    try:
        from cryptography.hazmat.primitives import serialization as pem
        from cryptography.hazmat.primitives.asymmetric import rsa
        a = pem.load_pem_private_key(Path(cfg.alipay_private_key_path).read_bytes(), None)
        b = pem.load_pem_public_key(Path(cfg.alipay_public_key_path).read_bytes())
        return isinstance(a, rsa.RSAPrivateKey) and isinstance(b, rsa.RSAPublicKey) and min(a.key_size, b.key_size) >= 2048
    except (ImportError, ValueError, TypeError, OSError):
        return False


def canonical(fields):
    return "&".join(f"{k}={fields[k]}" for k in sorted(fields) if fields[k] != "").encode()


def checkout(order):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    plan = m.Plan.model_validate_json(order["snapshot"])
    end = datetime.fromisoformat(order["created_at"]) + timedelta(minutes=30)
    data = {"out_trade_no": order["id"], "product_code": "FAST_INSTANT_TRADE_PAY",
            "total_amount": f"{plan.cents/100:.2f}", "subject": "驭潮数据分析工具 · " + plan.name,
            "time_expire": end.strftime("%Y-%m-%d %H:%M:%S")}
    fields = dict(app_id=cfg.alipay_app_id, method="alipay.trade.page.pay", charset="utf-8",
                  sign_type="RSA2", timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                  version="1.0", notify_url=cfg.alipay_notify_url,
                  biz_content=json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    key = serialization.load_pem_private_key(Path(cfg.alipay_private_key_path).read_bytes(), None)
    fields["sign"] = base64.b64encode(key.sign(canonical(fields), padding.PKCS1v15(), hashes.SHA256())).decode()
    return "https://openapi.alipay.com/gateway.do?" + urlencode(fields)


@router.get("/membership")
def offers(u=Depends(deps.current_user)):
    with closing(get_conn()) as db:
        cat = m.catalog(db)
        return dict(ready=ready(), levels=cat.levels, features=m.FEATURES,
                    plans=[p for p in cat.plans if p.enabled],
                    current=u["level"] if u else "free")


@router.post("/membership/orders")
def purchase(body: m.Plan, u=Depends(user)):
    if not ready():
        raise ApiError("payment_disabled", "商户暂未开通在线支付", 503)
    if u["role"] == "admin":
        raise ApiError("admin_account", "管理员已拥有全部权限", 403)
    order = m.create(u["id"], body)
    return dict(id=order["id"], url=checkout(order))


def order_list(uid=None):
    with closing(get_conn()) as db:
        rows = db.execute("SELECT o.*,u.email FROM membership_orders o JOIN users u ON u.id=o.user_id "
                          + ("WHERE user_id=? " if uid else "") + "ORDER BY o.created_at DESC LIMIT 100",
                          (uid,) if uid else ()).fetchall()
    result = []
    for item in rows:
        row = dict(item)
        row["plan"] = json.loads(row.pop("snapshot"))
        if row["status"] == "pending" and datetime.fromisoformat(row["created_at"]) < datetime.now()-timedelta(minutes=30):
            row["status"] = "expired"
        result.append(row)
    return result


@router.get("/membership/orders")
def history(u=Depends(user)):
    return order_list(u["id"])


@router.get("/admin/membership")
def dashboard(_=Depends(admin)):
    with closing(get_conn()) as db:
        return dict(catalog=m.catalog(db), features=m.FEATURES, ready=ready(), orders=order_list(),
                    users=db.execute("SELECT count(*) FROM users WHERE role!='admin'").fetchone()[0])


@router.put("/admin/membership")
def configure(body: m.Catalog, _=Depends(admin)):
    m.save(body)
    return {"saved": True}


@router.post("/membership/alipay/notify", response_class=PlainTextResponse)
async def notify(request: Request):
    if not ready():
        return "failure"
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from starlette.concurrency import run_in_threadpool
    try:
        raw = await request.body()
        if len(raw) > 65536:
            return "failure"
        pairs = parse_qsl(raw.decode(), keep_blank_values=True, strict_parsing=True, max_num_fields=100)
        fields = dict(pairs)
        if len(fields) != len(pairs) or fields.pop("sign_type") != "RSA2":
            return "failure"
        signature = base64.b64decode(fields.pop("sign"), validate=True)
        key = serialization.load_pem_public_key(Path(cfg.alipay_public_key_path).read_bytes())
        key.verify(signature, canonical(fields), padding.PKCS1v15(), hashes.SHA256())
        if (fields["app_id"] != cfg.alipay_app_id or fields["seller_id"] != cfg.alipay_seller_id
                or not re.fullmatch(r"[0-9]{1,9}(?:[.][0-9]{1,2})?", fields["total_amount"])):
            return "failure"
        if fields["trade_status"] not in {"TRADE_SUCCESS", "TRADE_FINISHED"}:
            return "success"
        await run_in_threadpool(m.settle, fields["out_trade_no"], fields["trade_no"],
                                int(Decimal(fields["total_amount"]) * 100))
    except (KeyError, ValueError, InvalidSignature, ApiError):
        return "failure"
    return "success"
