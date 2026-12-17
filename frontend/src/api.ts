/* API 客户端：fetch 封装 + JWT 存取 + 统一错误规约 {code,message,detail} */

const BASE = "/api/v1";
export const API_BASE = BASE;
const TOKEN_KEY = "yc_token";

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}
export function setToken(t: string | null): void {
  if (t) localStorage.setItem(TOKEN_KEY, t);
  else localStorage.removeItem(TOKEN_KEY);
}

export class ApiError extends Error {
  code: string;
  status: number;
  detail: unknown;
  constructor(status: number, code: string, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

interface ReqOpts {
  method?: string;
  body?: unknown;
  signal?: AbortSignal;
  raw?: boolean;
}

export async function req<T>(path: string, init?: ReqOpts): Promise<T> {
  const headers: Record<string, string> = {};
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  let body = init?.body;
  if (body != null && typeof body !== "string") {
    body = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(BASE + path, { method: init?.method, body: body as BodyInit | null | undefined, headers, signal: init?.signal });
  if (!res.ok) {
    let code = "http_error", message = res.statusText || `HTTP ${res.status}`, detail: unknown = null;
    try {
      const j = await res.json();
      if (typeof j.code === "string") code = j.code;
      if (typeof j.message === "string") message = j.message;
      detail = j.detail ?? null;
    } catch { /* 非 JSON 错误体 */ }
    // 401 会话过期（登录/注册接口本身除外）：清令牌并广播，auth.ts 弹登录
    if (res.status === 401 && token && getToken() === token && !path.startsWith("/auth/")) {
      setToken(null);
      window.dispatchEvent(new CustomEvent("yc:auth-expired"));
    }
    throw new ApiError(res.status, code, message, detail);
  }
  if (init?.raw) return res as unknown as T;
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

/* ── auth ── */
export interface UserPublic {
  level?: string; level_name?: string; features?: string[];
  id: string; email: string; username?: string | null;
  tier: "free" | "pro"; role: string;
  pro_starts_at?: string | null; pro_expires_at?: string | null; created_at?: string | null;
  /** 注册体验到期日（YYYY-MM-DD，体验中才非空） */
  trial_until?: string | null;
}
export interface TokenPair { token: string; user: UserPublic }
export interface AdminUser {
  membership_level: string; trial_until?: string;
  id: string; email: string; username?: string | null; role: string; tier: "free" | "pro";
  pro_starts_at?: string | null; pro_expires_at?: string | null; created_at?: string | null;
}

export const authApi = {
  register: (p: { email: string; password: string; username?: string }) =>
    req<TokenPair>("/auth/register", { method: "POST", body: p }),
  login: (p: { identifier: string; password: string; remember?: boolean }) =>
    req<TokenPair>("/auth/login", { method: "POST", body: p }),
  me: () => req<UserPublic>("/auth/me"),
};

/* ── 管理端 · 用户 / VIP 时间 / 全局体验期 ── */
export const adminApi = {
  users: () => req<AdminUser[]>("/admin/users"),
  setWindow: (id: string, p: { enabled: boolean; level?: string; start_at: string | null; end_at: string | null }) =>
    req<AdminUser>(`/admin/users/${encodeURIComponent(id)}/window`, { method: "PUT", body: p }),
  trial: () => req<{ trial_days: number }>("/admin/trial"),
  setTrial: (trial_days: number) =>
    req<{ trial_days: number }>("/admin/trial", { method: "PUT", body: { trial_days } }),
};

/* ── F04 · 按用户设置云同步 ── */
export interface WatchNoteItem { id: string; date: string; text: string }
export interface WatchItem {
  symbol: string; name: string; group: string; groups?: string[];
  ts?: string | null; notes?: WatchNoteItem[];
}
export interface CardItem { card_id: string; enabled: boolean; sort: number; mode: string }
export interface MonitorTaskInput {
  name: string; source: "symbols" | "group"; group: string; groups?: string[];
  symbols: { symbol: string; name: string }[];
  rule: "kd" | "dkx" | "macd"; enabled: boolean; push: boolean;
}
export interface MonitorTask extends MonitorTaskInput {
  id: string; members: { symbol: string; name: string }[]; member_count: number;
  last_delivery?: { symbol: string; kind: string; day: string; status: string; updated_at: number } | null;
}
export const meApi = {
  monitorTasks: () => req<{ items: MonitorTask[]; groups: string[]; watchlist: WatchItem[] }>("/me/monitor/tasks"),
  createMonitorTask: (task: MonitorTaskInput) => req<MonitorTask>("/me/monitor/tasks", { method: "POST", body: task }),
  updateMonitorTask: (id: string, task: MonitorTaskInput) => req<MonitorTask>(`/me/monitor/tasks/${encodeURIComponent(id)}`, { method: "PUT", body: task }),
  deleteMonitorTask: (id: string) => req<{ ok: boolean }>(`/me/monitor/tasks/${encodeURIComponent(id)}`, { method: "DELETE" }),
  prefs: () => req<{ prefs: Record<string, unknown> }>("/me/prefs"),
  putPrefs: (prefs: Record<string, unknown>) =>
    req<{ prefs: Record<string, unknown> }>("/me/prefs", { method: "PUT", body: { prefs } }),
  watchlist: () => req<{ items: WatchItem[] }>("/me/watchlist"),
  putWatchlist: (items: WatchItem[]) =>
    req<{ items: WatchItem[] }>("/me/watchlist", { method: "PUT", body: { items } }),
  cards: () => req<{ items: CardItem[] }>("/me/cards"),
  putCards: (items: CardItem[]) =>
    req<{ items: CardItem[] }>("/me/cards", { method: "PUT", body: { items } }),
  /* F11 · 大模型 BYOK（key 永不回显，仅 key_set 布尔） */
  llm: () => req<LlmCfg>("/me/llm"),
  putLlm: (p: { base_url?: string; api_key?: string; model?: string; enabled?: boolean; prompt?: string }) =>
    req<LlmCfg>("/me/llm", { method: "PUT", body: p }),
  testLlm: (p?: { base_url?: string; api_key?: string; model?: string }) =>
    req<TestResult>("/me/llm/test", { method: "POST", body: p ?? {} }),
  /* F10 · 飞书推送（webhook/secret 永不回显） */
  feishu: () => req<FeishuCfg>("/me/feishu"),
  putFeishu: (p: {
    webhook_url?: string; secret?: string; enabled?: boolean;
    push_enabled?: boolean; push_times?: string[];
  }) => req<FeishuCfg>("/me/feishu", { method: "PUT", body: p }),
  testFeishu: () => req<TestResult>("/me/feishu/test", { method: "POST", body: {} }),
  pushFeishuTargets: () =>
    req<TestResult>("/me/feishu/targets/push", { method: "POST", body: {} }),
  /* 立即扫描监控列表并把命中信号推到飞书（列表取 prefs.monitor） */
  scanLiangdian: (signal?: AbortSignal) => req<LiangdianOut>("/me/monitor/liangdian", { signal }),
  monitorEvents: () => req<{ items: { symbol: string; kind: string; day: string; status: string; updated_at: number }[] }>("/me/monitor/events"),
  pushMonitor: () =>
    req<TestResult>("/me/monitor/push", { method: "POST", body: {} }),
};

export interface LlmCfg {
  base_url: string; model: string; enabled: boolean; key_set: boolean;
  prompt: string; prompt_default: string;
}
export interface FeishuCfg {
  enabled: boolean; webhook_set: boolean; has_secret: boolean;
  push_enabled: boolean; push_times: string[]; push_last?: string;
}
export interface TestResult { ok: boolean; message: string }

/* ── market ── */
export interface Bar {
  date: string; open: number; high: number; low: number; close: number;
  volume?: number | null; amount?: number | null; pct_chg?: number | null;
  turnover_rate?: number | null; indicators?: Record<string, number | null> | null;
}
export interface Kline { symbol: string; name?: string; period: string; adjust: string; bars: Bar[] }
export interface Quote {
  symbol: string; name?: string; market?: string; industry?: string; concept?: string; status?: string;
  date?: string; open?: number; high?: number; low?: number; close?: number;
  pct_chg?: number; volume?: number; amount?: number; turnover_rate?: number;
  /* 盘中实时兜底（后端东财 push2 快照，10s 缓存；非盘中/失败时缺省） */
  rt_price?: number; rt_time?: string; rt_date?: string; rt_live?: boolean; rt_prev_close?: number;
  valuation?: { date: string; pe_ttm?: number; pb?: number; ps_ttm?: number; total_mv?: number; circ_mv?: number } | null;
  capital_flow?: { date: string; net_main?: number; net_super?: number; net_large?: number; net_medium?: number; net_small?: number } | null;
}
export interface SearchHit {
  symbol: string; name?: string; market?: string; industry?: string; status?: string;
  kind?: "stock" | "fund" | "index" | "sector";
  sub?: string | null;                    // 板块子类 industry | concept
}

export interface IndexQuote {
  symbol: string; name: string; price?: number | null; chg?: number | null;
  pct?: number | null; amount?: number | null;
}
/* 区间资金流（K 线框选统计 → 右列资金卡）：available=false 为指数（无个股资金流） */
export interface FundFlowTotals {
  net_main?: number | null; net_super?: number | null; net_large?: number | null;
  net_medium?: number | null; net_small?: number | null;
}
export interface FundFlowRange {
  symbol: string; start?: string | null; end?: string | null;
  items: ({ date: string } & FundFlowTotals)[];
  totals?: FundFlowTotals | null;
  covered: number;
  available: boolean;
  note?: string | null;
}
export interface TargetItem {
  symbol: string; name?: string | null; close?: number | null; pct_chg?: number | null;
  vol_ma40?: number | null; vol_ratio?: number | null; vol_hit: boolean;
  short_orange: boolean; mid_orange: boolean;
  limit_up_20d: boolean; limit_up_cnt: number;
  seg: number; seg_name: string; pullback: boolean;
  trend_value?: number | null; trend_cross_date?: string | null; trend_cross_ago?: number | null;
  trend_above_days: number;
  neg_run?: number;                       // 连续负柱收窄天数（绿柱缩短）
  neg_abs?: number | null;                // 当前负柱距零轴幅度 |STICKV|（正值时为 null）
  money_date?: string | null;             // 最近一次低点反转（阶段反转·低点）日期
  money_ago?: number | null;              // 低点反转距今交易日数（0=今日；null=近20日未出现）
  money_cnt?: number;                     // 近 20 个交易日低点反转出现次数
  mine_date?: string | null;              // 最近一次高点反转（阶段反转·高点）日期
  mine_ago?: number | null;               // 高点反转距今交易日数（0=今日；null=近20日未出现）
  mine_cnt?: number;                      // 近 20 个交易日高点反转出现次数
  acc_strength?: number | null;           // 主力吸筹强度：近20日柱峰值在本股近250日的百分位(0-100)
  dkx_gold_ago?: number | null;           // DKX 金叉距今交易日数（0=今日；null=近30日未金叉）
  dkx_death_ago?: number | null;          // DKX 死叉距今交易日数（0=今日；null=近30日未死叉）
  trend_data_date: string; trend_provisional: boolean;
  tail_provisional?: boolean;             // 阶段反转信号来自尾盘估算（收盘前可能变化）
}

export interface TargetScanOut {
  scanned: number; total_hits: number; as_of: string; provisional?: boolean;
  computed_at?: string;
  values?: Record<string, number>; items: TargetItem[];
  /* 数据断更守卫：stale 为 true 时后端不计算，message 说明落后天数 */
  stale?: boolean; data_date?: string; lag?: number | null; message?: string;
  /* 尾盘估算：tail_mode=true 时阶段反转信号按快照价暂估（收盘前可能变化） */
  tail_mode?: boolean; tail_at?: string;
}

/* 目标页行内缩略图：近 N 根前复权日线 + MA45（中线趋势）+ STICKV 柱线 */
export interface TargetSpark {
  symbol: string;
  dates: string[];
  open: number[]; high: number[]; low: number[]; close: number[];
  ma45: (number | null)[];
  strong: (boolean | null)[];
  trend: (number | null)[];
}
export interface TargetSparkOut { bars: number; items: TargetSpark[] }

/* 选股条件元数据（后端 foundation/screening.CONDITIONS 下发，条件栏据此渲染） */
export interface TargetCond {
  key: string; label: string; kind: "flag" | "value" | "trend";
  default?: number | null; min?: number | null; max?: number | null;
  step?: number | null; unit?: string; op?: string | null; default_on: boolean; title?: string;
}

/* ── 2.2 全景大页（market_snapshot 派生，盘中 5 分钟刷新） ── */
export interface BoardRow {
  symbol: string; name?: string | null;
  current?: number | null; change_amount?: number | null; change_rate?: number | null;
  open?: number | null; high?: number | null; low?: number | null; pre_close?: number | null;
  volume?: number | null;               // 手
  amount?: number | null;               // 元
  turnover_rate?: number | null; vol_ratio?: number | null; amplitude?: number | null;
  bid1?: number | null; bid1_vol?: number | null; ask1?: number | null; ask1_vol?: number | null;
  outer_vol?: number | null; inner_vol?: number | null;
  market_value?: number | null; circ_value?: number | null;   // 元
  up_limit?: number | null; down_limit?: number | null;
  updated_at?: string | null;
}
export interface BoardOut { items: BoardRow[]; total: number; tab: string; as_of: string }
export interface IndexBarItem {
  symbol: string; name: string;
  current?: number | null; change_amount?: number | null;
  change_rate?: number | null; amount?: number | null;
}
export interface BreadthOut {
  up: number; down: number; flat: number;
  limit_up: number; limit_down: number;
  amount: number; updated_at?: string | null;
}
/* 众赢板块（清单 × 当日快照聚合，查询时计算不落表） */
export interface ZyBlockRow {
  block_code: string; block_name: string; type_code: number;
  parent_code?: string | null;
  total_members: number; children: number;
  members: number; up_count: number; down_count: number; flat_count: number;
  avg_change?: number | null; amount?: number | null;
  leader?: string | null; leader_change?: number | null;
}
export interface ZyBlocksOut { items: ZyBlockRow[]; total: number; type_code: number; as_of: string }
export interface ZyBlockMembersOut { items: BoardRow[]; total: number; block_code: string; block_name: string; as_of: string }

export interface ShareholderItem {
  rank: number;
  name: string;
  shares: number | null;
  ratio: number | null;
  change: "进入" | "加仓" | "减仓" | "不变" | "无法比较";
  share_change: number | null;
  ratio_change: number | null;
  is_social_security: boolean;
}
export interface ShareholdersOut {
  symbol: string;
  report_dates: string[];
  report_date: string | null;
  previous_report_date: string | null;
  notice_date: string | null;
  total_ratio: number | null;
  ratio_change: number | null;
  items: ShareholderItem[];
  source: string;
}

/* ── 盘口（五档 + 逐笔成交） ── */
export interface DepthLevel {
  price: number;
  volume: number;                 // 手
  amount?: number | null;         // 元
}
export interface DepthQuote {
  symbol: string;
  name?: string | null;
  applicable: boolean;
  time?: string | null;
  price?: number | null;
  prev_close?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  chg?: number | null;
  pct?: number | null;
  avg_price?: number | null;
  limit_up?: number | null;
  limit_down?: number | null;
  bids: DepthLevel[];
  asks: DepthLevel[];
  bid_total: number;
  ask_total: number;
  bid_ask_diff: number;
  bid_ask_ratio?: number | null;
  margin?: boolean | null;
  outer_vol?: number | null;
  inner_vol?: number | null;
  volume?: number | null;
  amount?: number | null;
  turnover_rate?: number | null;
  vol_ratio?: number | null;
  amplitude?: number | null;
}
export interface TradeItem {
  time: string;
  price: number;
  volume: number;                 // 手
  direction?: number | null;      // 1 买 / 2 卖 / 其他中性
}
export interface TradesOut { symbol: string; items: TradeItem[] }

/* ── 个股监控（DKX 金叉 / MACD 与 K 线背离） ── */
export interface LiangdianOut {
  as_of: string | null; provisional: boolean; total: number; status?: string; message?: string;
  items: { symbol: string; name?: string; close?: number; pct_chg?: number; trend_value?: number }[];
}
export interface MonitorDkx {
  gold_ago: number | null; death_ago: number | null; above: boolean | null;
  hit: boolean; date: string | null;
}
export interface MonitorDivergence {
  type: "bottom" | "top"; date: string; ago: number;
  price1: number; price2: number; dif1: number; dif2: number;
}
export interface MonitorItem {
  symbol: string; name: string; date: string | null; price: number | null;
  pct_chg: number | null; dkx: MonitorDkx | null;
  kd: { k: number | null; d: number | null; hit: boolean; params: number[] } | null;
  quote_time?: string | null;
  divergence: MonitorDivergence | null; stale?: boolean;
}
export interface MonitorOut { as_of: string | null; items: MonitorItem[]; total: number }

export const marketApi = {
  shareholders: (symbol: string, reportDate?: string) => {
    const p = new URLSearchParams({ symbol });
    if (reportDate) p.set("report_date", reportDate);
    return req<ShareholdersOut>(`/market/shareholders?${p}`);
  },
  kline: (
    q: { symbol: string; adjust?: string; with?: string; limit?: number; start?: string; end?: string; freq?: string },
    opts?: { signal?: AbortSignal },
  ) =>
    req<Kline>(`/market/kline?${new URLSearchParams(Object.entries(q).filter(([, v]) => v != null).map(([k, v]) => [k, String(v)]))}`, { signal: opts?.signal }),
  /* 当日分时（价格 + VWAP 均价 + 逐分钟量额，腾讯实时） */
  minute: (symbol: string) =>
    req<{ symbol: string; date: string; prev_close?: number; bars: (Bar & { avg: number; has_avg?: boolean })[] }>(`/market/minute?symbol=${encodeURIComponent(symbol)}`),
  /* 历史某日的日内走势（5 分钟粒度，baostock；与 K 线同复权口径） */
  histIntraday: (symbol: string, date: string, adjust = "qfq") =>
    req<{ symbol: string; date: string; prev_close?: number | null; granularity: number; adjust: string; bars: (Bar & { avg: number; has_avg?: boolean })[] }>(
      `/market/intraday?symbol=${encodeURIComponent(symbol)}&date=${encodeURIComponent(date)}&adjust=${encodeURIComponent(adjust)}`),
  quote: (symbol: string, opts?: { signal?: AbortSignal }) =>
    req<Quote>(`/market/quote?symbol=${encodeURIComponent(symbol)}`, { signal: opts?.signal }),
  /* 五档盘口（腾讯实时，后端 3s 缓存） */
  depth: (symbol: string) =>
    req<DepthQuote>(`/market/depth?symbol=${encodeURIComponent(symbol)}`),
  /* 逐笔成交明细（东财 details，后端 5s 缓存） */
  trades: (symbol: string, limit = 20) =>
    req<TradesOut>(`/market/trades?symbol=${encodeURIComponent(symbol)}&limit=${limit}`),
  /* 区间资金流：框选 [start,end] 后一次拉齐，合计由服务端代数和给出 */
  fundflow: (q: { symbol: string; start?: string; end?: string; limit?: number }) =>
    req<FundFlowRange>(`/market/fundflow?${new URLSearchParams(
      Object.entries(q).filter(([, v]) => v != null).map(([k, v]) => [k, String(v)]))}`),
  /* 批量快照（自选股卡片：N 只一次渲染，一次腾讯实时 HTTP；≤50 只） */
  quotes: (symbols: string[]) =>
    req<{ items: Quote[]; missing: string[] }>(`/market/quotes?symbols=${encodeURIComponent(symbols.join(","))}`),
  /* 个股监控扫描：DKX 金叉 + MACD 背离（前复权日线 + 当日快照，≤60 只） */
  monitor: (symbols: string[]) =>
    req<MonitorOut>(`/market/monitor?symbols=${encodeURIComponent(symbols.join(","))}`),
  targets: (conds: string, limit = 10000, trend: { mode: string; recent: number; stillAbove: boolean; aboveDays: number } = { mode: "cross", recent: 5, stillAbove: true, aboveDays: 1 }, values: Record<string, number> = {}, tail = false) =>
    req<TargetScanOut>(`/market/targets?conds=${encodeURIComponent(conds)}&limit=${limit}&trend_mode=${trend.mode}&trend_recent=${trend.recent}&trend_still_above=${trend.stillAbove}&trend_above_days=${trend.aboveDays}${tail ? "&tail=1" : ""}${Object.keys(values).length ? `&values=${encodeURIComponent(JSON.stringify(values))}` : ""}`),
  /* 目标监控导出：同条件全量命中，返回 xlsx 原始 Response（前端转 blob 下载） */
  targetExport: (conds: string, trend: { mode: string; recent: number; stillAbove: boolean; aboveDays: number } = { mode: "cross", recent: 5, stillAbove: true, aboveDays: 1 }, values: Record<string, number> = {}) =>
    req<Response>(`/market/targets/export?conds=${encodeURIComponent(conds)}&trend_mode=${trend.mode}&trend_recent=${trend.recent}&trend_still_above=${trend.stillAbove}&trend_above_days=${trend.aboveDays}${Object.keys(values).length ? `&values=${encodeURIComponent(JSON.stringify(values))}` : ""}`, { raw: true }),
  /* 选股条件元数据：新增指标（如主力吸筹）由后端登记后自动出现在条件栏 */
  targetConds: () => req<TargetCond[]>("/market/targets/conditions"),
  /* 目标页行内缩略图：批量近 N 根 K 线 + 中线趋势 + 趋势柱线（≤60 只） */
  targetSparks: (symbols: string, bars: number) =>
    req<TargetSparkOut>(`/market/targets/spark?symbols=${encodeURIComponent(symbols)}&bars=${bars}`),
  /* 全景大表：服务端排序分页（market_snapshot 毫秒级 SQL） */
  board: (q: { tab: string; sort?: string; page?: number; size?: number; q?: string }) => {
    const p = new URLSearchParams({ tab: q.tab });
    if (q.sort) p.set("sort", q.sort);
    if (q.page) p.set("page", String(q.page));
    if (q.size) p.set("size", String(q.size));
    if (q.q) p.set("q", q.q);
    return req<BoardOut>(`/market/board?${p}`);
  },
  indexBar: () => req<IndexBarItem[]>("/market/index_bar"),
  breadth: () => req<BreadthOut>("/market/breadth"),
  /* 众赢板块监测：板块清单聚合 / 板块成分 × 当日快照 */
  zyBlocks: (q: { type_code: number; sort?: string; page?: number; size?: number; q?: string; parent_code?: string }) => {
    const p = new URLSearchParams({ type_code: String(q.type_code) });
    if (q.parent_code) p.set("parent_code", q.parent_code);
    if (q.sort) p.set("sort", q.sort);
    if (q.page) p.set("page", String(q.page));
    if (q.size) p.set("size", String(q.size));
    if (q.q) p.set("q", q.q);
    return req<ZyBlocksOut>(`/market/zy_blocks?${p}`);
  },
  zyBlockMembers: (blockCode: string, q: { sort?: string; page?: number; size?: number; q?: string }) => {
    const p = new URLSearchParams();
    if (q.sort) p.set("sort", q.sort);
    if (q.page) p.set("page", String(q.page));
    if (q.size) p.set("size", String(q.size));
    if (q.q) p.set("q", q.q);
    return req<ZyBlockMembersOut>(`/market/zy_blocks/${encodeURIComponent(blockCode)}/members?${p}`);
  },
  /* 单标的当日快照（个股详情页盘口网格；无快照 → null，前端降级日线口径） */
  snapshotOne: (symbol: string) =>
    req<BoardRow | null>(`/market/snapshot_one?symbol=${encodeURIComponent(symbol)}`),
  sparks: (symbols: string[]) =>
    req<{ items: { symbol: string; prev_close: number | null; points: number[] }[]; missing: string[] }>(`/market/sparks?symbols=${encodeURIComponent(symbols.join(","))}`),
  /* remote=false：只查本地库（毫秒级）；本地结果不足时前端再补一次 remote=true 走腾讯联想 */
  search: (q: string, limit = 10, kinds?: string[], remote = true) =>
    req<{ items: SearchHit[]; total: number }>(
      `/market/search?q=${encodeURIComponent(q)}&limit=${limit}` +
      (kinds?.length ? `&kinds=${encodeURIComponent(kinds.join(","))}` : "") +
      (remote ? "" : "&allow_remote=false")),
  indices: () => req<{ items: IndexQuote[]; total_amount?: number }>("/market/indices"),
  /* 实时资讯/研报（后端东财直连 + TTL 缓存，失败降级空列表） */
  news: (symbol: string, limit = 12) => req<{ items: NewsItem[] }>(`/market/news?symbol=${encodeURIComponent(symbol)}&limit=${limit}`),
  reports: (symbol: string, limit = 12) => req<{ items: ReportItem[] }>(`/market/reports?symbol=${encodeURIComponent(symbol)}&limit=${limit}`),
  industryReports: (symbol: string, limit = 12) =>
    req<{ industry: string; items: ReportItem[]; skipped?: boolean }>(`/market/industry-reports?symbol=${encodeURIComponent(symbol)}&limit=${limit}`),
};

export interface NewsItem { time: string; source: string; title: string; summary: string; url: string; }
export interface ReportItem { date: string; org: string; rating: string; title: string; industry: string; url: string; }

/* ── sectors ── */
export interface SectorSummary {
  id: string; name: string; type: string; trade_date: string;
  close?: number; pct_change?: number; up_count?: number; down_count?: number;
  leader?: string; leader_change?: number;
  member_count?: number; main_net_today?: number | null; main_net_5d?: number | null;
}
export interface SectorMember {
  symbol: string; name?: string; last_date?: string; last_close?: number;
  lookback_pct?: number; main_net?: number;
}
export const sectorsApi = {
  list: (type: string, limit = 200) => req<SectorSummary[]>(`/sectors?type=${type}&limit=${limit}`),
  members: (id: string, lookback: 5 | 10 | 20) =>
    req<SectorMember[]>(`/sectors/${encodeURIComponent(id)}/members?lookback=${lookback}`),
};

/* ── corepicks ── */
export interface Corepick {
  date: string; pool: "chase" | "dip"; sector?: string; symbol: string; name?: string;
  rank?: number; fund_score?: number; seg?: string;
  factors?: Record<string, unknown> | null;
}
export interface RotationMoney { net: number | null; participation?: number | null; ratio?: number | null }
export interface RotationBlock { key: string; name: string; category: string; change_rate: number | null; change_rank: number; reason: string; main: RotationMoney }
export interface RotationStock { fund_rank?: number; symbol: string; name: string; rank: number; mainboard: boolean; change_rate: number | null; main: RotationMoney; sources: { code: string; name: string; category: string; change_rank: number }[] }
export interface RotationRun { id: string; date: string; created_at: string; trigger: string; status: string; message: string }
export interface RotationResult extends RotationRun { groups?: {block:RotationBlock;items:RotationStock[];eligible_stocks:number}[]; items: RotationStock[]; selected_blocks: RotationBlock[]; candidates: RotationBlock[]; note: string; previous_date: string | null; previous_available: boolean; eligible_stocks: number; excluded_stock_records: number }
export interface RotationDay { date: string; blocks: number | null; items: number | null }
export interface RotationResponse { result: RotationResult | null; latest_attempt: RotationRun | null; history: string[]; daily: RotationDay[]; runs: RotationRun[] }
export const corepicksApi = {
  runRotation: (date?: string) => req(`/corepicks/rotation/run${date ? `?date=${encodeURIComponent(date)}` : ""}`, {method:"POST"}),
  rotation: (date?: string) => req<RotationResponse>(`/corepicks/rotation${date ? `?date=${encodeURIComponent(date)}` : ""}`),
  list: (date?: string, pool?: string) => {
    const p = new URLSearchParams();
    if (date) p.set("date", date);
    if (pool) p.set("pool", pool);
    return req<Corepick[]>(`/corepicks?${p}`);
  },
  factors: (symbol: string, date?: string, pool: string = "chase") => {
    const p = new URLSearchParams({ pool });
    if (date) p.set("date", date);
    return req<Corepick>(`/corepicks/${encodeURIComponent(symbol)}/factors?${p}`);
  },
};

/* ── data 底座 ── */
export interface DataStatus {
  stage: "uninitialized" | "initializing" | "ready" | "updating" | "update_failed";
  duckdb_path: string;
  /** 是否交易日（周末 / 法定节假日为 false；后端按交易日历判定） */
  trading_day?: boolean;
  tables: { table: string; rows?: number; latest_date?: string; earliest_date?: string;
    coverage?: number | null; cycle?: string; expected?: string | null;
    fresh?: "ok" | "warn" | "bad"; fresh_badge?: string; fresh_note?: string }[];
  generated_at: string;
}
/* P1 体检报告（/data/health）：四维打分 + 分级 + 带修复动作的问题清单 */
export interface HealthReport {
  score: number;
  grade: "healthy" | "warn" | "poor";
  freshness: { score: number; items: { table: string; kind: string; latest?: string | null; expected?: string | null; lag_days: number; score: number; state?: "ok" | "warn" | "bad"; badge?: string; cycle?: string; note?: string; mode?: string }[] };
  coverage: { score: number; items: { table: string; latest?: string | null; coverage?: number | null; score: number }[] };
  gap: { score: number; items: { date: string; symbols: number; missing: boolean; drop: boolean }[] };
  ledger: { score: number; updater_alive: boolean; failed_7d: { kind: string; failed: number }[] };
  issues: { level: string; code: string; kind: string | null; message: string; action?: { kind: string; force: boolean } | null }[];
  selfheal?: { date?: string; kinds?: Record<string, { ok_at?: string; fails?: number; retries?: number; error?: string }> };
  generated_at: string;
  unavailable?: boolean;
  note?: string;
}
export interface RepairResult {
  accepted: boolean;
  submitted: { kind: string; force: boolean; reason: string; request_id?: string; error?: string }[];
  message?: string;
  score?: number;
  note?: string;
}
export interface UpdateLogItem {
  run_id?: string; data_type?: string; status?: string; started_at?: string;
  finished_at?: string; rows?: number; message?: string; [k: string]: unknown;
}
/* 更新编排快照（updater 落盘 update_progress.json，经 /data/update/state 透出） */
export interface UpTaskState {
  id: string; kind: string; label: string; trigger: string; status: string; stage?: string;
  total?: number; done?: number; succeeded?: number; failed?: number; rows?: number;
  percent?: number; elapsed_s?: number | null; message?: string; error?: string;
  queued_at?: string; started_at?: string | null; finished_at?: string | null;
  logs?: { time: string; level: string; message: string }[];
}
export interface UpdateSnapshot {
  saved_at: string | null;
  running: UpTaskState | null;
  queued: UpTaskState[];
  recent: UpTaskState[];
  error?: string;
}
export const dataApi = {
  status: () => req<DataStatus>("/data/status"),
  tasks: () => req<{ items: { kind: string; label: string; description: string }[]; schedule: { kind: string; label: string; cron: string }[]; updater_alive: boolean; note: string }>("/data/tasks"),
  state: () => req<UpdateSnapshot>("/data/update/state"),
  trigger: (kind: string, force = false) =>
    req<{ accepted: boolean; request_id: string }>("/data/update", { method: "POST", body: { kind, force } }),
  cancel: () =>
    req<{ accepted: boolean; request_id: string }>("/data/update/cancel", { method: "POST", body: {} }),
  updates: (limit = 50) => req<{ items: UpdateLogItem[]; note?: string }>(`/data/updates?limit=${limit}`),
  /* P1 体检评估 + 一键修复 */
  health: () => req<HealthReport>("/data/health"),
  repair: () => req<RepairResult>("/data/repair", { method: "POST", body: {} }),
};

/* ── license ── */
export const licenseApi = {
  redeem: (code: string) =>
    req<{ tier: string; pro_expires_at: string; plan: string; days: number }>("/license/redeem", { method: "POST", body: { code } }),
};

/* ── ai（智能助手） ── */
export interface AiToolCall {
  tool: string; args: Record<string, unknown>; ms: number;
  data_date?: string | null; rows?: number;
}
export interface AiAnswer {
  mode: "rule" | "llm"; fallback?: boolean; question: string; answer: string;
  tool_calls: AiToolCall[]; candidates: { symbol: string; name: string }[];
  missing: string[]; warnings: string[]; data_date: string | null;
}
export interface AiToolSpec {
  id: string; name: string; cat: string; desc: string;
  params: Record<string, string>; returns: string; source: string;
  freshness: string | null; readonly: boolean; needs_config: boolean;
}
export interface AiStreamMeta {
  mode: "rule" | "llm"; fallback?: boolean; missing: string[]; warnings: string[];
  data_date: string | null; candidates?: { symbol: string; name: string }[];
}
export interface AiStreamHandlers {
  onThinking?: (t: string) => void;
  onTool?: (c: AiToolCall) => void;
  onToken?: (t: string) => void;
  onAnswer?: (t: string) => void;
  onWarn?: (m: string) => void;
  onMeta?: (m: AiStreamMeta) => void;
}
export interface AiIndicator {
  key: string; label: string; where: "main" | "sub";
  aliases: string[]; supported: boolean;
}

export const aiApi = {
  chat: (q: string, symbol?: string, model?: string) =>
    req<AiAnswer>("/ai/chat", { method: "POST", body: { q, symbol: symbol || null, model: model || null } }),
  /** 指标目录：聊天框用于识别「打开/关闭/查数值」指令 */
  indicators: () =>
    req<{ items: AiIndicator[]; defaults: string[]; count: number }>("/ai/indicators"),
  /** SSE 流式问股：thinking 推理流 / tool 调用卡 / token 正文 / answer 整段 / meta 收尾 */
  chatStream: async (q: string, symbol: string | undefined,
                      h: AiStreamHandlers, model?: string,
                      signal?: AbortSignal): Promise<void> => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    const token = getToken();
    if (token) headers.Authorization = `Bearer ${token}`;
    const res = await fetch(BASE + "/ai/chat/stream", {
      method: "POST", headers, signal,
      body: JSON.stringify({ q, symbol: symbol || null, model: model || null }),
    });
    if (!res.ok || !res.body) {
      let message = res.statusText || `HTTP ${res.status}`;
      try { const j = await res.json(); if (typeof j.message === "string") message = j.message; } catch { /* 非 JSON */ }
      throw new ApiError(res.status, "stream_error", message);
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    const dispatch = (block: string): void => {
      let ev = "message";
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) ev = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
      }
      if (!data.length) return;
      let obj: Record<string, unknown>;
      try { obj = JSON.parse(data.join("\n")) as Record<string, unknown>; } catch { return; }
      if (ev === "thinking") h.onThinking?.(String(obj.t ?? ""));
      else if (ev === "tool") h.onTool?.(obj as unknown as AiToolCall);
      else if (ev === "token") h.onToken?.(String(obj.t ?? ""));
      else if (ev === "answer") h.onAnswer?.(String(obj.answer ?? ""));
      else if (ev === "warn") h.onWarn?.(String(obj.message ?? ""));
      else if (ev === "meta") h.onMeta?.(obj as unknown as AiStreamMeta);
    };
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let cut = buf.indexOf("\n\n");
      while (cut >= 0) {
        dispatch(buf.slice(0, cut));
        buf = buf.slice(cut + 2);
        cut = buf.indexOf("\n\n");
      }
    }
    if (buf.trim()) dispatch(buf);
  },
  tools: () => req<{ items: AiToolSpec[]; count: number }>("/ai/tools"),
  models: () => req<{ current: string; items: { id: string; label: string }[] }>("/ai/models"),
  health: () => req<{ llm: boolean; mode: string; model: string | null; reason: string | null }>("/ai/health"),
};
