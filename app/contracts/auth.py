"""账户/license 契约（M3）。"""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class RegisterIn(BaseModel):
    email: str = Field(..., description="邮箱（登录标识）")
    password: str = Field(..., description="密码 ≥8 位（服务层校验）")
    username: Optional[str] = Field(None, description="用户名（3-20 位字母数字下划线，可空）")


class LoginIn(BaseModel):
    identifier: str = Field(..., description="邮箱或用户名")
    password: str = Field(...)
    remember: bool = Field(True, description="记住我：30 天令牌；否则 1 天")


class UserPublic(BaseModel):
    level: str
    level_name: str
    features: list[str]
    id: str
    email: str
    username: Optional[str] = None
    tier: str                                  # free | pro（实时判定，含体验期）
    role: str
    pro_starts_at: Optional[datetime] = None
    pro_expires_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    trial_until: Optional[str] = None          # 注册体验到期日（YYYY-MM-DD，体验中才非空）


class AdminTrialOut(BaseModel):
    trial_days: int                            # 全局注册体验期天数


class AdminTrialIn(BaseModel):
    trial_days: int = Field(7, ge=0, le=365)


class AdminUserOut(BaseModel):
    """管理端用户行：原始起止时间（含未生效/已过期），tier 为实时判定。"""
    id: str
    email: str
    username: Optional[str] = None
    role: str
    tier: str
    pro_starts_at: Optional[datetime] = None
    pro_expires_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


    membership_level: str = "pro"
    trial_until: str | None = None


class WindowIn(BaseModel):
    level: str | None = None
    enabled: bool = Field(True, description="False=撤销 VIP；True=按起止时间设置")
    start_at: Optional[str] = Field(None, description="生效时间（本地时间 ISO；空=立即生效）")
    end_at: Optional[str] = Field(None, description="到期时间（本地时间 ISO；空=永久）")


class TokenPair(BaseModel):
    token: str
    user: UserPublic


class RedeemIn(BaseModel):
    code: str = Field(..., description="激活码（YC-XXXX-XXXX）")


class RedeemOut(BaseModel):
    tier: str
    pro_expires_at: datetime
    plan: str
    days: int


class CodesIn(BaseModel):
    count: int = Field(1, ge=1, le=100)
    plan: str = "pro_year"
    duration_days: int = Field(365, ge=1, le=3650)


class ActivationCode(BaseModel):
    code: str
    plan: str
    duration_days: int
    status: str
    redeemed_by: Optional[str] = None
    redeemed_at: Optional[datetime] = None


# ── F04 · 按用户设置云同步 ────────────────────────────────────────────────

class PrefsIn(BaseModel):
    prefs: dict = Field(..., description="偏好键值（深合并写入）")


class PrefsOut(BaseModel):
    prefs: dict


class WatchNote(BaseModel):
    """自选标注：按日期记录操作策略 / 提醒，一只股票可有多条。"""
    id: str = Field(..., max_length=40)
    date: str = Field("", max_length=10)     # YYYY-MM-DD
    text: str = Field(..., max_length=500)


class WatchItem(BaseModel):
    symbol: str = Field(..., max_length=16)
    name: str = ""
    group: str = "默认"                      # 兼容旧字段：取 groups 首个
    groups: list[str] = Field(default_factory=list)   # 多分组（一只股票可属于多个组）
    ts: Optional[str] = None                 # ISO 时间（None 则服务端补）
    notes: list[WatchNote] = Field(default_factory=list)  # 标注（多条）


class WatchlistIn(BaseModel):
    items: list[WatchItem] = Field(..., max_length=500)


class WatchlistOut(BaseModel):
    items: list[WatchItem]


class CardItem(BaseModel):
    card_id: str = Field(..., max_length=32)
    enabled: bool = True
    sort: int = 0
    mode: str = "simple"                     # simple | detailed


class CardsIn(BaseModel):
    items: list[CardItem]


class CardsOut(BaseModel):
    items: list[CardItem]


# ── F11 · 大模型 BYOK ────────────────────────────────────────────────────

class LlmIn(BaseModel):
    base_url: Optional[str] = None           # OpenAI 兼容根地址（None=不改）
    api_key: Optional[str] = None            # None=不改；""=清除（永不回显）
    model: Optional[str] = None
    enabled: Optional[bool] = None
    prompt: Optional[str] = None             # 问答系统提示词；None=不改，""=恢复默认


class LlmOut(BaseModel):
    base_url: str = ""
    model: str = ""
    enabled: bool = False
    key_set: bool = False                    # 只回「是否已配置」，不回 key 本体
    prompt: str = ""                         # 当前自定义提示词（空=使用默认）
    prompt_default: str = ""                 # 内置默认提示词，供「恢复默认」


class LlmTestIn(BaseModel):
    """连通测试可用当前表单值（不必先保存）；缺省则用已保存的配置。"""
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None


# ── F10 · 飞书推送 ────────────────────────────────────────────────────────

class FeishuIn(BaseModel):
    webhook_url: Optional[str] = None        # 自定义机器人 webhook（None=不改）
    secret: Optional[str] = None             # 加签密钥（可选；None=不改，""=清除）
    enabled: Optional[bool] = None           # 08:35 核心标早报
    push_enabled: Optional[bool] = None      # 两点乾坤定时推送
    push_times: Optional[list[str]] = None   # 每天多个时间点 HH:MM（最多 12 个）


class FeishuOut(BaseModel):
    enabled: bool = False
    webhook_set: bool = False                # 只回是否已配置，不回 webhook 本体
    has_secret: bool = False
    push_enabled: bool = False
    push_times: list[str] = Field(default_factory=list)
    push_last: str = ""                     # 最近成功的两点乾坤定时推送时段


class TestOut(BaseModel):
    ok: bool
    message: str
