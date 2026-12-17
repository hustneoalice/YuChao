"""会员等级、权益和购买周期各自独立。老 VIP 沿用 pro。"""
import calendar
import secrets
from contextlib import closing
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ..errors import invalid_param, not_found, vip_required
from .store import get_conn

FEATURES = {
    "mainforce": "主力军情", "motion": "主力动向", "chase": "涨停追击",
    "targets": "目标筛选", "corepicks": "核心标", "factors": "三因子明细",
    "monitor": "监控任务", "resonance": "多周期共振", "etfupdown": "ETF 逻辑",
    "bt": "策略回测", "ai": "智能问股", "holder": "十大流通股东",
    "research": "个股与行业研报", "export": "筛选导出",
    "short": "短线操盘", "mid": "中线操盘", "qyjj": "钱眼掘金",
    "strongpullback": "强势调整", "trendhistogram": "趋势柱线",
    "stockoperate": "个股操盘", "accumulation": "主力吸筹", "volumeactivity": "能量活跃",
}
PUBLIC = ["mainforce", "motion", "chase", "targets", "corepicks", "monitor", "resonance",
          "etfupdown", "bt", "ai", "holder", "research", "export"]
PATHS = {
    "/market/mainforce": "mainforce", "/market/mainforce-motion": "motion",
    "/market/limit-chase": "chase", "/market/targets": "targets",
    "/market/targets/export": "export", "/corepicks": "corepicks",
    "/market/monitor": "monitor", "/me/monitor": "monitor", "/me/resonance": "resonance",
    "/me/feishu/targets/push": "targets", "/etf/updown": "etfupdown",
    "/etf/backtest": "bt", "/ai/chat": "ai", "/market/shareholders": "holder",
    "/market/reports": "research", "/market/industry-reports": "research",
}


class Level(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    name: str = Field(min_length=1, max_length=24)
    features: list[str]


class Plan(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    name: str = Field(min_length=1, max_length=32)
    level: str
    unit: Literal["day", "month"]
    quantity: int = Field(ge=1, le=3650)
    cents: int = Field(ge=0, le=10000000, strict=True)
    enabled: bool = False


class Catalog(BaseModel):
    levels: list[Level] = Field(max_length=20)
    plans: list[Plan] = Field(max_length=100)

    @model_validator(mode="after")
    def validate_catalog(self):
        ids = {x.id for x in self.levels}
        if len(ids) != len(self.levels) or not {"free", "trial", "pro"} <= ids:
            raise ValueError("请保留免费、体验和原 VIP 等级，编号不能重复")
        if len({p.id for p in self.plans}) != len(self.plans):
            raise ValueError("套餐编号重复")
        for level in self.levels:
            if not level.name.strip() or set(level.features) - FEATURES.keys():
                raise ValueError("请检查等级名称与功能")
            if "resonance" in level.features and "monitor" not in level.features:
                raise ValueError("多周期共振需要开放监控任务")
            if "export" in level.features and "targets" not in level.features:
                raise ValueError("筛选导出需要开放目标筛选")
            if "factors" in level.features and "corepicks" not in level.features:
                raise ValueError("明细需要开放核心标")
        for plan in self.plans:
            if (plan.level not in ids - {"free", "trial"} or not plan.name.strip()
                    or (plan.enabled and not plan.cents)
                    or (plan.unit == "month" and plan.quantity > 120)):
                raise ValueError("请检查套餐名称、等级、周期和价格")
        return self


def catalog(db) -> Catalog:
    row = db.execute("SELECT value FROM app_meta WHERE key='membership'").fetchone()
    if row:
        return Catalog.model_validate_json(row[0])
    return Catalog(levels=[
        Level(id="free", name="免费版", features=PUBLIC),
        Level(id="trial", name="体验版", features=list(FEATURES)),
        Level(id="pro", name="专业版", features=list(FEATURES)),
    ], plans=[Plan(id=k, name=n, level="pro", quantity=q, unit=u, cents=0)
              for k, n, q, u in [('week', '周卡', 7, 'day'), ('month', '月卡', 1, 'month'),
                                 ('quarter', '季卡', 3, 'month'), ('year', '年卡', 12, 'month')]])


def save(data: Catalog):
    with closing(get_conn()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if {x.id for x in catalog(db).levels} - {x.id for x in data.levels}:
            raise invalid_param("已有等级可改名，请保留原编号以保护在用权益")
        db.execute("INSERT OR REPLACE INTO app_meta(key,value) VALUES('membership',?)",
                   (data.model_dump_json(),))


def access(user: dict | None) -> dict:
    if user and user.get("role") == "admin":
        return dict(level="admin", level_name="管理员", features=list(FEATURES))
    key = "free"
    if user and user["tier"] == "pro":
        key = "trial" if user.get("trial_until") else user.get("membership_level") or "pro"
    with closing(get_conn()) as db:
        level = next(x for x in catalog(db).levels if x.id == key)
    return dict(level=level.id, level_name=level.name, features=level.features)


def check(path: str, user: dict | None):
    needed = {f for k, f in PATHS.items() if path == k or path.startswith(k + "/")}
    if path.endswith("/factors"):
        needed.add("factors")
    if needed:
        allowed = user["features"] if user else access(None)["features"]
        for key in needed:
            if key not in allowed:
                raise vip_required("当前等级未开放" + FEATURES[key])


def create(uid, quote: Plan):
    with closing(get_conn()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        plan = next((x for x in catalog(db).plans if x.id == quote.id and x.enabled), None)
        if plan != quote:
            raise invalid_param("套餐已调整，请刷新后重新选择")
        now = datetime.now()
        u = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if u["tier"] == "pro" and (not u["pro_expires_at"] or u["pro_expires_at"] > now.isoformat()):
            if not u["pro_expires_at"] or u["membership_level"] != plan.level or (u["pro_starts_at"] or "") > now.isoformat():
                raise invalid_param("永久会员、未生效会员或跨等级变更请联系管理员")
        old = db.execute("SELECT * FROM membership_orders WHERE user_id=? AND status='pending' "
                         "AND created_at>? ORDER BY created_at DESC LIMIT 1",
                         (uid, (now-timedelta(minutes=30)).isoformat())).fetchone()
        if old:
            if old["snapshot"] != plan.model_dump_json():
                raise invalid_param("已有待支付订单，请完成支付或等待 30 分钟后再切换套餐")
            return dict(old)
        oid = "YC" + secrets.token_hex(14)
        db.execute("INSERT INTO membership_orders(id,user_id,snapshot,status,created_at) "
                   "VALUES(?,?,?,'pending',?)", (oid, uid, plan.model_dump_json(), now.isoformat()))
        return dict(db.execute("SELECT * FROM membership_orders WHERE id=?", (oid,)).fetchone())


def extend(dt, plan):
    if plan.unit == 'day':
        return dt + timedelta(days=plan.quantity)
    y, m = divmod(dt.month - 1 + plan.quantity, 12)
    day = min(dt.day, calendar.monthrange(dt.year + y, m + 1)[1])
    return dt.replace(year=dt.year+y, month=m+1, day=day)


def settle(oid, trade, cents):
    """只由验签通过的通知调用，订单和权益同事务提交。"""
    from .service import _trial_days
    with closing(get_conn()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        order = db.execute("SELECT * FROM membership_orders WHERE id=?", (oid,)).fetchone()
        if not order:
            raise not_found("订单不存在")
        plan = Plan.model_validate_json(order["snapshot"])
        if plan.cents != cents or not trade:
            raise invalid_param("交易信息不匹配")
        if order["status"] != "pending":
            if order["trade"] != trade:
                raise invalid_param("交易流水不一致")
            return
        if db.execute("SELECT 1 FROM membership_orders WHERE trade=?", (trade,)).fetchone():
            raise invalid_param("流水已使用")
        uid = order["user_id"]
        u = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        now = datetime.now()
        base = now
        review = False
        if u["tier"] == "pro":
            exp = datetime.fromisoformat(u["pro_expires_at"]) if u["pro_expires_at"] else None
            review = not exp or (exp > now and (u["membership_level"] != plan.level
                                  or (u["pro_starts_at"] or "") > now.isoformat()))
            if exp:
                base = max(now, exp)
        else:
            base = max(now, datetime.fromisoformat(u["created_at"]) + timedelta(days=_trial_days()))
        if not review:
            db.execute("UPDATE users SET tier='pro',membership_level=?,pro_starts_at=NULL,"
                       "pro_expires_at=? WHERE id=?", (plan.level, extend(base, plan).isoformat(), uid))
        db.execute("UPDATE membership_orders SET trade=?,paid_at=?,status=? WHERE id=?",
                   (trade, now.isoformat(), 'review' if review else 'paid', oid))
