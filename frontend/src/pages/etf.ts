/* ETF 涨跌逻辑：33 只宽基/红利 ETF · 10% 有效波段量化。
 * 口径与行情页右列「涨跌统计」卡一致（src/updown-stats.ts）：
 *   - 拐点取日内最高 / 最低价，上一段终点 = 下一段起点；
 *   - 涨 >10% 才算一段有效上涨；随后回撤不足 10% 不否定原上涨逻辑；
 *   - 8%~10% 的反向波动是「无效线段」，页面上标为「10% 内不否定」。
 * 数据由 /api/v1/etf/updown 提供（日线 qfq 前复权，源站无复权序列的退回裸价）。 */
import { API_BASE, getToken } from "../api";
import { esc, fmt, fmtP } from "../fmt";
import { createDataTable, type DataTable } from "../table";

interface EtfRun {
  dir: 1 | -1;
  anchor_date: string; anchor_price: number;
  ext_date: string; ext_price: number;
  cur_pct: number; ext_pct: number; against_pct: number;
  confirmed: boolean; thresh: number;
}
interface EtfExtreme {
  pct: number; from_date: string; to_date: string;
  from_price: number; to_price: number;
}
interface EtfSectorDD {
  max_dd: number; from_date: string | null; to_date: string | null;
  cur_dd: number; days: number;
}
interface EtfDD {
  pct: number; pos: number; n: number;
}
interface EtfDkx {
  gold_ago: number | null; death_ago: number | null;
  above: boolean | null; right: boolean;
}
interface EtfMacd {
  hist: number | null; red: boolean | null;
}
interface EtfKdj {
  gold_ago: number | null; k: number | null; d: number | null;
}
interface EtfFlow {
  aum: number | null;      // 规模（元）
  amt: number | null;      // 今日成交额（元）
  amt5: number | null;     // 5 日日均
  amt20: number | null;    // 20 日日均
  amt60: number | null;    // 60 日日均
  amt250: number | null;   // 250 日（近一年）日均 —— 「常态」活跃度
  pos: number | null;      // 当前 20 日均额在近 3 年滚动 20 日均额中的百分位
  span: number | null;
}
interface EtfRow {
  code: string; name: string; full_name: string; group: string;
  flow?: EtfFlow | null;
  sector?: string | null; sectorDD?: EtfSectorDD | null; dd?: EtfDD | null;
  dkx?: EtfDkx | null;
  macd?: EtfMacd | null; kdj?: EtfKdj | null;
  price: number | null; chg: number | null; chg_pct: number | null;
  data_from: string | null; data_to: string | null; bars: number;
  adj: "qfq" | "hfq" | "raw" | "none";
  upN: number; downN: number; upPct: number; upAvg: number; downAvg: number;
  maxUp: EtfExtreme | null; maxDn: EtfExtreme | null;
  lastSeg: { dir: 1 | -1; pct: number; from_date: string; to_date: string } | null;
  run: EtfRun | null;
  missing?: boolean;
}
interface EtfSummary {
  total: number; covered: number; missing: number; live: number;
  logicUp: number; logicDown: number; undecided: number;
  todayUp: number; todayDown: number; todayFlat: number; todayAvg: number;
  validNow: number;
}
interface EtfGroup {
  key: string; label: string; count: number; summary: EtfSummary;
}
interface EtfPayload {
  as_of: string | null; built_at: string;
  items: EtfRow[]; groups: EtfGroup[]; summary: EtfSummary;
  stale: boolean; message?: string;
}

let table: DataTable<EtfRow>;
let allRows: EtfRow[] = [];
let groupsMeta: EtfGroup[] = [];
let group = "rice";
/** 右侧 DKX 金叉分类：只过滤明细表，左侧量化汇总仍按整组统计 */
type DkxFilter = "all" | "today" | "d3" | "d10" | "d30" | "none";
let dkxFilter: DkxFilter = "all";
const DKX_FILTERS: { key: DkxFilter; label: string; title: string }[] = [
  { key: "all", label: "全部", title: "当前分组全部标的" },
  { key: "today", label: "今日金叉", title: "DKX 今日上穿 MADKX（金叉当日）" },
  { key: "d3", label: "3 日内", title: "最近 1~3 个交易日内 DKX 金叉" },
  { key: "d10", label: "10 日内", title: "最近 4~10 个交易日内 DKX 金叉" },
  { key: "d30", label: "30 日内", title: "最近 11~30 个交易日内 DKX 金叉" },
  { key: "none", label: "无金叉", title: "近 30 个交易日内没有 DKX 金叉；更早的金叉只在「全部」里显示" },
];
/** 二级信号过滤：可多选，勾选项之间为「同时满足」 */
type SignalKey = "macdRed" | "kdjGold";
const SIGNAL_FILTERS: { key: SignalKey; label: string; title: string }[] = [
  { key: "macdRed", label: "MACD 红柱", title: "最新一根日 K 的 MACD 柱线 > 0（DIF 在 DEA 上方，多头动能）" },
  { key: "kdjGold", label: "KD 金叉", title: "KDJ(9,3,3) 的 K 上穿 D，近 3 个交易日内发生" },
];
const KDJ_GOLD_DAYS = 3;
const signals = new Set<SignalKey>();
let controller: AbortController | null = null;
let initialized = false;
/** 已构建好的整页数据：启动预取 / 切页回切共用，点开直接渲染；过期后再静默回验。 */
let payload: EtfPayload | null = null;
let payloadAt = 0;
let prefetching: Promise<void> | null = null;
let quietCtl: AbortController | null = null;
const QUIET_TTL = 15_000;      // 页内缓存 15 秒内不重复请求；之后静默回验
const el = (id: string) => document.getElementById(`etf-${id}`)!;
const ADJ_LABEL: Record<string, string> = { qfq: "前复权", hfq: "后复权", raw: "不复权", none: "无数据" };

const pct = (v: number | null | undefined): string =>
  v == null ? "—" : `${v > 0 ? "+" : ""}${fmt(v)}%`;
const chgPct = (v: number | null | undefined): string =>
  v == null ? "—" : `<span class="${v > 0 ? "up" : v < 0 ? "down" : ""}">${v > 0 ? "+" : ""}${fmt(v)}%</span>`;
const dirPct = (v: number | null | undefined): string =>
  v == null ? "—" : `<span class="${v > 0 ? "up" : v < 0 ? "down" : ""}">${v > 0 ? "+" : ""}${fmt(v)}%</span>`;

/** 元 → 亿（大额不留小数，小额保留两位） */
const yi = (v: number | null | undefined): string =>
  v == null ? "—" : `${(v / 1e8).toFixed(v >= 1e10 ? 0 : v >= 1e9 ? 1 : 2)}亿`;
const FLOW_MIN = 1e8;   // 日均成交额闸门：1 亿

/** 成交额：表内写 20 日均 + 近一年日均，明细挂 data-tip 悬停看 */
function flowCell(r: EtfRow): string {
  const f = r.flow;
  if (!f || f.amt20 == null) return "—";
  const thin = (f.amt250 ?? f.amt20) < FLOW_MIN;
  const tip = [
    `规模　${yi(f.aum)}`,
    `今日　${yi(f.amt)}`,
    `5 日　${yi(f.amt5)}　20 日　${yi(f.amt20)}`,
    `60 日　${yi(f.amt60)}　近一年　${yi(f.amt250)}`,
    f.pos == null ? "" : `活跃度分位　${fmt(f.pos)}%（近 ${f.span} 个交易日）`,
  ].filter(Boolean).join("\n");
  return `<span class="etf-flow" data-tip="${esc(tip)}">` +
    `<b class="${thin ? "warn" : ""}">${yi(f.amt20)}</b>` +
    `<span class="muted">/日 · 年 ${yi(f.amt250)}</span></span>`;
}

/** 悬浮提示：表格里单元格很多，原生 title 又慢又会被滚动容器裁掉，这里自己画一个 */
function initFlowTips(): void {
  const wrap = el("wrap");
  if (wrap.dataset.tipBound) return;
  wrap.dataset.tipBound = "1";
  const tip = document.createElement("div");
  tip.className = "etf-tip";
  document.body.appendChild(tip);
  wrap.addEventListener("mouseover", (event) => {
    const hit = (event.target as HTMLElement).closest("[data-tip]") as HTMLElement | null;
    if (!hit) return;
    tip.textContent = hit.dataset.tip ?? "";
    tip.classList.add("on");
  });
  wrap.addEventListener("mousemove", (event) => {
    if (!tip.classList.contains("on")) return;
    const pad = 14;
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    let x = event.clientX + pad;
    let y = event.clientY - h - pad;
    if (x + w > window.innerWidth - 8) x = event.clientX - w - pad;
    if (y < 8) y = event.clientY + pad;
    tip.style.left = `${x}px`;
    tip.style.top = `${y}px`;
  });
  wrap.addEventListener("mouseout", (event) => {
    const hit = (event.target as HTMLElement).closest("[data-tip]");
    if (!hit) return;
    const to = event.relatedTarget as Node | null;
    if (to && hit.contains(to)) return;   // 在单元格内部换到子节点，不算移出
    tip.classList.remove("on");
  });
  wrap.addEventListener("scroll", () => tip.classList.remove("on"), true);
}

function logicBadge(r: EtfRow): string {
  if (r.missing) return `<span class="etf-badge none">无数据</span>`;
  const run = r.run;
  if (!run) return `<span class="etf-badge wait">待定</span><span class="muted">尚未走出 10% 波段</span>`;
  const cls = run.dir === 1 ? "up" : "down";
  const text = run.dir === 1 ? "上涨逻辑" : "下跌逻辑";
  return `<span class="etf-badge ${cls}">${text}</span>` +
    `<span class="muted">${run.confirmed ? `已确认 ${pct(run.ext_pct)}` : `未满 10%（${pct(run.ext_pct)}）`}</span>`;
}

/** 右侧确认：DKX 在 MADKX 上方（趋势确认）。与 10% 波段逻辑相互独立。 */
function rightCell(r: EtfRow): string {
  const d = r.dkx;
  if (r.missing || !d || !d.right) return `<span class="muted">—</span>`;
  const ago = d.gold_ago;
  const when = ago == null ? "" : ago === 0 ? "今日金叉" : `${ago} 日前金叉`;
  return `<span class="etf-badge right" title="DKX 已在 MADKX 上方（趋势确认 · 右侧交易）${
    when ? `；${when}` : ""}">右侧</span>` + (when ? `<span class="muted">${when}</span>` : "");
}

function runCell(r: EtfRow, key: "ext_pct" | "cur_pct"): string {
  const run = r.run;
  if (!run) return "—";
  return dirPct(run[key]);
}

function againstCell(r: EtfRow): string {
  const run = r.run;
  if (!run) return "—";
  const keep = run.against_pct < run.thresh;
  return dirPct(run.against_pct) +
    (keep ? `<span class="muted etf-keep" title="反向波动未超过 10%，原有${run.dir === 1 ? "上涨" : "下跌"}逻辑继续有效">10% 内 · 不否定</span>`
      : `<span class="muted">已超阈值</span>`);
}

function extremeCell(e: EtfExtreme | null): string {
  if (!e) return "—";
  return `<b class="${e.pct > 0 ? "up" : "down"}">${pct(e.pct)}</b>` +
    `<span class="muted">${esc(e.from_date)}→${esc(e.to_date)}</span>`;
}

function dataCell(r: EtfRow): string {
  if (!r.data_from) return "—";
  return `${esc(r.data_from)} 起<span class="muted">${r.bars} 根 · ${ADJ_LABEL[r.adj] ?? r.adj}</span>`;
}

/** 对应板块：近 3 年最大跌幅（峰→谷）+ 板块当前回撤。 */
function sectorCell(r: EtfRow): string {
  if (!r.sector) return `<span class="muted">无对应行业</span>`;
  const s = r.sectorDD;
  if (!s) return `${esc(r.sector)}<span class="muted">板块日线缺失</span>`;
  return `${esc(r.sector)} <b class="down">${pct(s.max_dd)}</b>` +
    `<span class="muted">${esc((s.from_date ?? "").slice(2))}→${esc((s.to_date ?? "").slice(2))}` +
    ` · 当前 ${pct(s.cur_dd)}</span>`;
}

/** 当前跌幅在历史有效下跌段中的百分位。 */
function ddCell(r: EtfRow): string {
  const d = r.dd;
  if (!d) return "—";
  const cls = d.pos >= 80 ? "down" : d.pos >= 50 ? "" : "up";
  if (d.pos <= 0) return `<b>${fmt(d.pct)}%</b>` +
    `<span class="muted">未达 10% · 低于历史全部 ${d.n} 段</span>`;
  return `<b class="${cls}">${fmt(d.pct)}%</b>` +
    `<span class="muted">${d.pos} 分位 · 历史 ${d.n} 段</span>`;
}

const groupRows = (list: EtfRow[]): EtfRow[] =>
  list.filter((r) => (r.group ?? "rice") === group);

/** 金叉距今交易日 → 分类档；30 日外的更早金叉与缺数据标的不归入任何档，只在「全部」出现。 */
const dkxBucket = (r: EtfRow): Exclude<DkxFilter, "all"> | null => {
  if (r.missing) return null;
  const ago = r.dkx?.gold_ago;
  if (ago == null) return "none";
  if (ago === 0) return "today";
  if (ago <= 3) return "d3";
  if (ago <= 10) return "d10";
  if (ago <= 30) return "d30";
  return null;
};

const dkxRows = (list: EtfRow[]): EtfRow[] =>
  dkxFilter === "all" ? list : list.filter((r) => dkxBucket(r) === dkxFilter);

/** 单个二级信号是否命中；多个信号同时勾选时要求全部命中。 */
const signalHit = (r: EtfRow, key: SignalKey): boolean =>
  key === "macdRed"
    ? r.macd?.red === true
    : r.kdj?.gold_ago != null && r.kdj.gold_ago <= KDJ_GOLD_DAYS;

const signalRows = (list: EtfRow[]): EtfRow[] =>
  signals.size === 0 ? list
    : list.filter((r) => SIGNAL_FILTERS.every((f) => !signals.has(f.key) || signalHit(r, f.key)));

const paint = (): void =>
  table.render(table.sort(signalRows(dkxRows(groupRows(allRows)))));

/** 当前筛选（一级分类 + 二级信号）后的明细行数，用于状态栏。 */
const filteredRows = (): EtfRow[] => signalRows(dkxRows(groupRows(allRows)));

/** 画右侧 DKX 金叉分类条，数量按当前分组实时统计。 */
function renderDkxFilter(): void {
  const list = groupRows(allRows);
  const counts: Record<DkxFilter, number> = { all: list.length, today: 0, d3: 0, d10: 0, d30: 0, none: 0 };
  for (const r of list) {
    const b = dkxBucket(r);
    if (b) counts[b] += 1;
  }
  el("dkx").innerHTML = `<span class="etf-dkx-lb">DKX 金叉</span>` +
    DKX_FILTERS.map((f) =>
      `<button type="button" class="etf-dkxbtn${f.key === dkxFilter ? " on" : ""}" data-dkx="${f.key}" ` +
      `aria-pressed="${f.key === dkxFilter}" title="${esc(f.title)}">${esc(f.label)} <em>${counts[f.key]}</em></button>`
    ).join("");
}

/** 画二级信号过滤条：多选、同时满足，数量按一级分类后的子集统计。 */
function renderSignalFilter(): void {
  const base = dkxRows(groupRows(allRows));
  const counts = new Map<SignalKey, number>(SIGNAL_FILTERS.map((f) => [f.key, 0]));
  for (const r of base) {
    for (const f of SIGNAL_FILTERS) {
      if (signalHit(r, f.key)) counts.set(f.key, (counts.get(f.key) ?? 0) + 1);
    }
  }
  el("signals").innerHTML = `<span class="etf-dkx-lb">二级过滤 · 多选</span>` +
    SIGNAL_FILTERS.map((f) =>
      `<button type="button" class="etf-dkxbtn${signals.has(f.key) ? " on" : ""}" data-sig="${f.key}" ` +
      `aria-pressed="${signals.has(f.key)}" title="${esc(f.title)}">${esc(f.label)} <em>${counts.get(f.key) ?? 0}</em></button>`
    ).join("");
}

/** 当前分组汇总（口径与后端 _summary 一致）。 */
function summarize(list: EtfRow[]): EtfSummary {
  const have = list.filter((i) => !i.missing);
  const live = have.filter((i) => i.run);
  const up = live.filter((i) => i.run!.dir === 1);
  const down = live.filter((i) => i.run!.dir === -1);
  const todayUp = have.filter((i) => (i.chg_pct ?? 0) > 0);
  const todayDown = have.filter((i) => (i.chg_pct ?? 0) < 0);
  const rated = have.filter((i) => i.chg_pct != null);
  const avg = rated.length ? rated.reduce((a, i) => a + (i.chg_pct ?? 0), 0) / rated.length : 0;
  return {
    total: list.length, covered: have.length, missing: list.length - have.length,
    live: live.length, logicUp: up.length, logicDown: down.length,
    undecided: have.length - live.length,
    todayUp: todayUp.length, todayDown: todayDown.length,
    todayFlat: have.length - todayUp.length - todayDown.length,
    todayAvg: Math.round(avg * 100) / 100,
    validNow: live.filter((i) => i.run!.confirmed).length,
  };
}

function renderTabs(groups?: EtfGroup[]): void {
  if (groups) groupsMeta = groups;
  const bar = el("tabs");
  if (!groupsMeta.length) return;
  bar.innerHTML = groupsMeta.map((g) =>
    `<button class="etf-tab${g.key === group ? " on" : ""}" data-group="${esc(g.key)}" ` +
    `role="tab" aria-selected="${g.key === group}">${esc(g.label)} <em>${g.count}</em></button>`
  ).join("");
}

function switchGroup(key: string): void {
  if (key === group) return;
  group = key;
  renderTabs();
  renderDkxFilter();
  renderSignalFilter();
  paint();
  renderQuant(groupRows(allRows));
  updateStatus();
}

function updateStatus(): void {
  const s = summarize(groupRows(allRows));
  const filtered = filteredRows().length;
  const screening = dkxFilter !== "all" || signals.size > 0;
  el("status").textContent = `数据截至 ${lastAsOf || "—"}` +
    (lastStale ? "（行情源暂不可用，显示上次结果）" : "") +
    ` · 覆盖 ${s.covered}/${s.total} 只` +
    (s.missing ? ` · 缺数据 ${s.missing} 只` : "") +
    (screening ? ` · 当前筛选 ${filtered} 只` : "");
  el("status").style.color = lastStale ? "var(--warn)" : "";
}

let lastAsOf: string | null = null;
let lastStale = false;

function applyPayload(result: EtfPayload): void {
  payload = result;
  payloadAt = Date.now();
  allRows = result.items;
  lastAsOf = result.as_of;
  lastStale = result.stale;
  renderTabs(result.groups);
  renderDkxFilter();
  renderSignalFilter();
  paint();
  renderQuant(groupRows(allRows));
  updateStatus();
  const qfq = allRows.filter((i) => i.adj === "qfq").length;
  const raw = allRows.filter((i) => i.adj === "raw").length;
  el("meta").textContent =
    `口径：10% 有效波段（与行情页「涨跌统计」卡一致）· 8%~10% 反向波动仅记灰线、不否定原趋势 · ` +
    `前复权 ${qfq} 只 / 不复权 ${raw} 只 · 报价缓存 60 秒 / 日线 6 小时 · ` +
    `央企100 / 中证央企 成分每 6 小时与指数样本同步 · 构建于 ${result.built_at.replace("T", " ")}`;
}

async function fetchPayload(refresh: boolean, signal: AbortSignal): Promise<EtfPayload> {
  const token = getToken();
  const response = await fetch(`${API_BASE}/etf/updown${refresh ? "?refresh=1" : ""}`, {
    signal,
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : `读取失败（${response.status}）`);
  }
  return (await response.json()) as EtfPayload;
}

/** 启动后预热：先把整页数据算好放进内存缓存，进入页面时直接上屏。
 *  失败静默，进页时 loadEtfUpdown 仍会正常重试。 */
export function prefetchEtfUpdown(): void {
  if (!initialized) initEtfUpdown();
  if (payload || prefetching || controller) return;
  const ctl = new AbortController();
  prefetching = fetchPayload(false, ctl.signal)
    .then((result) => {
      if (!payload) { payload = result; payloadAt = Date.now(); }
    })
    .catch(() => { /* 预热失败不打扰用户 */ })
    .finally(() => { prefetching = null; });
}

/** 静默回验：页面已显示旧数据时后台补一次，不切加载态、失败保留现状。 */
function refreshQuietly(): void {
  if (quietCtl) return;
  const ctl = new AbortController();
  quietCtl = ctl;
  void fetchPayload(false, ctl.signal)
    .then((result) => {
      if (document.getElementById("page-etfupdown")?.classList.contains("on")) applyPayload(result);
      else { payload = result; payloadAt = Date.now(); }
    })
    .catch(() => { /* 静默失败：保留旧数据，等下次进入再取 */ })
    .finally(() => { if (quietCtl === ctl) quietCtl = null; });
}

export async function loadEtfUpdown(refresh = false): Promise<void> {
  if (!initialized) initEtfUpdown();

  // 已预取/上次进页面缓存：立即渲染（0 等待），按 TTL 决定是否静默回验
  if (payload && !refresh) {
    const stale = Date.now() - payloadAt >= QUIET_TTL;
    applyPayload(payload);
    if (stale) refreshQuietly();
    return;
  }

  // 冷启动且预取在途：直接复用它，不重复请求
  if (!refresh && prefetching) {
    el("status").textContent = "正在读取 ETF 日线与波段统计…";
    el("status").style.color = "";
    el("wrap").setAttribute("aria-busy", "true");
    await prefetching;
    if (payload) {
      applyPayload(payload);
      el("wrap").setAttribute("aria-busy", "false");
      return;
    }
  }

  controller?.abort();
  quietCtl?.abort();
  const request = new AbortController();
  controller = request;
  el("status").textContent = refresh
    ? "正在重取全部 ETF 日线与实时报价…"
    : "正在读取 ETF 日线与波段统计…";
  el("status").style.color = "";
  el("wrap").setAttribute("aria-busy", "true");
  try {
    const result = await fetchPayload(refresh, request.signal);
    if (request !== controller) return;
    applyPayload(result);
  } catch (error) {
    if (request.signal.aborted) return;
    el("status").textContent = `加载失败：${error instanceof Error ? error.message : "请重试"}`;
    el("status").style.color = "var(--warn)";
  } finally {
    if (request === controller) {
      el("wrap").setAttribute("aria-busy", "false");
      controller = null;
    }
  }
}

function renderQuant(list: EtfRow[]): void {
  const s = summarize(list);
  const covered = list.filter((i) => !i.missing);
  const byChg = covered.filter((i) => i.chg_pct != null);
  const leaders = [...byChg].sort((a, b) => (b.chg_pct ?? 0) - (a.chg_pct ?? 0));
  const topUp = [...covered].filter((i) => i.maxUp)
    .sort((a, b) => (b.maxUp?.pct ?? 0) - (a.maxUp?.pct ?? 0)).slice(0, 6);
  const topDn = [...covered].filter((i) => i.maxDn)
    .sort((a, b) => (a.maxDn?.pct ?? 0) - (b.maxDn?.pct ?? 0)).slice(0, 6);
  const logicTotal = Math.max(1, s.logicUp + s.logicDown);
  const upW = Math.round((s.logicUp / logicTotal) * 100);
  const rightN = covered.filter((i) => i.dkx?.right).length;

  const leaderRow = (r: EtfRow): string =>
    `<li><span class="etf-tc">${esc(r.code)}</span><span class="etf-tn">${esc(r.name)}</span>` +
    `<b class="${(r.chg_pct ?? 0) >= 0 ? "up" : "down"}">${pct(r.chg_pct)}</b></li>`;
  const extremeRow = (r: EtfRow, e: EtfExtreme | null): string =>
    e ? `<li><span class="etf-tc">${esc(r.code)}</span><span class="etf-tn">${esc(r.name)}</span>` +
      `<b class="${e.pct > 0 ? "up" : "down"}">${pct(e.pct)}</b>` +
      `<i>${esc(e.from_date.slice(2))}→${esc(e.to_date.slice(2))}</i></li>` : "";
  const sectorSeen = new Map<string, EtfSectorDD>();
  for (const r of covered) {
    if (r.sector && r.sectorDD && !sectorSeen.has(r.sector)) sectorSeen.set(r.sector, r.sectorDD);
  }
  const sectorList = [...sectorSeen.entries()]
    .sort((a, b) => a[1].max_dd - b[1].max_dd).slice(0, 8);
  const sectorRow = ([name, s]: [string, EtfSectorDD]): string =>
    `<li><span class="etf-tn">${esc(name)}</span>` +
    `<b class="down">${pct(s.max_dd)}</b><i>当前 ${pct(s.cur_dd)}</i></li>`;

  const flowed = covered.filter((i) => i.flow?.amt20 != null);
  const thin = flowed.filter((i) => (i.flow!.amt250 ?? i.flow!.amt20 ?? 0) < FLOW_MIN)
    .sort((a, b) => (a.flow!.amt250 ?? 0) - (b.flow!.amt250 ?? 0));
  const weak = flowed.filter((i) => (i.flow!.amt20 ?? 0) < FLOW_MIN
    && (i.flow!.amt250 ?? 0) >= FLOW_MIN)
    .sort((a, b) => (a.flow!.amt20 ?? 0) - (b.flow!.amt20 ?? 0));
  const flowRow = (r: EtfRow): string =>
    `<li><span class="etf-tc">${esc(r.code)}</span><span class="etf-tn">${esc(r.name)}</span>` +
    `<b class="warn">${yi(r.flow!.amt20)}</b>` +
    `<i>年 ${yi(r.flow!.amt250)}${r.flow!.pos == null ? "" : ` · 分位 ${fmt(r.flow!.pos)}%`}</i></li>`;

  el("quant").innerHTML =
    `<div class="etf-qcard">
      <div class="etf-qh"><b>当前逻辑分布</b><span>共 ${s.covered} 只</span></div>
      <div class="etf-kpi">
        <div><b class="up">${s.logicUp}</b><span>上涨逻辑</span></div>
        <div><b class="down">${s.logicDown}</b><span>下跌逻辑</span></div>
        <div><b>${s.undecided}</b><span>待定</span></div>
      </div>
      <div class="etf-split" title="上涨逻辑 ${s.logicUp} 只 / 下跌逻辑 ${s.logicDown} 只">
        <i class="up" style="width:${upW}%"></i><i class="down" style="width:${100 - upW}%"></i>
      </div>
      <p class="etf-note">${s.validNow}/${s.live} 只当前波段已确认超过 10%；其余仍在 8%~10% 内，原逻辑保持。
        其中 <b>${rightN}</b> 只已站上 DKX（右侧确认）。</p>
    </div>
    <div class="etf-qcard">
      <div class="etf-qh"><b>今日涨跌</b><span>平均 ${pct(s.todayAvg)}</span></div>
      <div class="etf-kpi">
        <div><b class="up">${s.todayUp}</b><span>上涨</span></div>
        <div><b class="down">${s.todayDown}</b><span>下跌</span></div>
        <div><b>${s.todayFlat}</b><span>平盘</span></div>
      </div>
      <div class="etf-tops"><div class="etf-th">领涨 / 领跌</div><ul>` +
        leaders.slice(0, 3).map(leaderRow).join("") +
        leaders.slice(-3).reverse().map(leaderRow).join("") +
      `</ul></div>
    </div>
    <div class="etf-qcard">
      <div class="etf-qh"><b>历史最大上涨段</b><span>Top ${topUp.length}</span></div>
      <ul class="etf-tops etf-ext">${topUp.map((r) => extremeRow(r, r.maxUp)).join("")}</ul>
    </div>
    <div class="etf-qcard">
      <div class="etf-qh"><b>历史最大下跌段</b><span>Top ${topDn.length}</span></div>
      <ul class="etf-tops etf-ext">${topDn.map((r) => extremeRow(r, r.maxDn)).join("")}</ul>
    </div>
    <div class="etf-qcard">
      <div class="etf-qh"><b>对应板块跌幅极值</b><span>近 3 年 · 跌幅最深</span></div>
      <ul class="etf-tops etf-ext">${sectorList.map(sectorRow).join("") || '<li class="muted">当前分组没有可对应的行业板块</li>'}</ul>
    </div>
    <div class="etf-qcard">
      <div class="etf-qh"><b>成交额 1 亿闸门</b><span>常态不足 ${thin.length} 只 · 当前低迷 ${weak.length} 只</span></div>
      <ul class="etf-tops etf-ext">${(thin.concat(weak)).map(flowRow).join("") || '<li class="muted">全部 ≥ 1 亿（近一年日均）</li>'}</ul>
      <p class="etf-note">「常态」看近一年日均成交额，避免低迷期误判；「当前低迷」是近一年够 1 亿、但最近 20 日掉到 1 亿以下。成交额跟行情热度强相关，牛市放量、熊市缩量，所以看分位更直观。</p>
    </div>
    <div class="etf-qcard etf-help">
      <div class="etf-qh"><b>怎么读</b></div>
      <p class="etf-note">低点 → 高点涨幅超过 <b>10%</b> 才计一段有效上涨；此后回撤不足 10%，上涨逻辑继续有效。
      下跌段同理。只有反向波动超过 10%，才算原逻辑被否定、切换方向。
      「对应板块」是ETF所属东财行业近 3 年最大跌幅（成分股等权合成），「回撤分位」是本轮跌幅在历史下跌段中的百分位。
      「央企100」是中证中央企业100指数（000927）的最新成分股，「中证央企」是中证央企指数（000926）的最新成分股，名单随指数样本同步（半年定期调整 + 临时调整）；
      这两个 tab 的波段统计用腾讯近 3 年前复权日线，成交额画像暂无数据。</p>
    </div>`;
}

function initEtfUpdown(): void {
  initialized = true;
  initFlowTips();
  renderDkxFilter();
  renderSignalFilter();
  table = createDataTable(el("wrap"), [
    { label: "序号", width: 48, render: (_r, i) => `<span class="muted">${i + 1}</span>` },
    { label: "代码", pri: 2, mono: true, sort: "code", render: (r) => esc(r.code) },
    { label: "名称", pri: 1, sort: "name", render: (r) => `<b>${esc(r.name)}</b><span class="muted">${esc(r.full_name)}</span>` },
    { label: "现价", num: true, pri: 1, sort: "price", render: (r) => fmtP(r.price, r.code) },
    { label: "今日涨跌", num: true, pri: 1, sort: "chg_pct", render: (r) => chgPct(r.chg_pct) },
    { label: "成交额·规模", num: true, pri: 1, title: "近 20 日日均成交额 / 近一年日均；悬停看 5/20/60/250 日与活跃度分位", sort: (r) => r.flow?.amt20 ?? null, render: flowCell },
    { label: "当前逻辑", pri: 1, sort: (r) => r.run?.dir ?? 0, render: logicBadge },
    { label: "右侧", pri: 1, title: "DKX 在 MADKX 上方 = 已进入右侧逻辑（趋势确认）；与 10% 波段判定相互独立", sort: (r) => (r.dkx?.right ? 1 : 0), render: rightCell },
    { label: "段内极值", num: true, pri: 2, title: "本轮波段起点 → 段内最高/最低价（带符号）", sort: (r) => r.run?.ext_pct ?? null, render: (r) => runCell(r, "ext_pct") },
    { label: "当前幅度", num: true, pri: 2, title: "本轮波段起点 → 最新价（实时价，带符号）", sort: (r) => r.run?.cur_pct ?? null, render: (r) => runCell(r, "cur_pct") },
    { label: "反向回撤", num: true, pri: 2, title: "段内极值 → 最新价的反向幅度；不足 10% 不否定原逻辑", sort: (r) => r.run?.against_pct ?? null, render: againstCell },
    { label: "有效波段", num: true, pri: 2, title: "有效上涨 / 下跌次数（每段均 >10%）：ETF 为全历史，指数成分为近 3 年", sort: (r) => r.upN + r.downN, render: (r) => `<span class="up">${r.upN}</span> / <span class="down">${r.downN}</span>` },
    { label: "最大上涨段", num: true, pri: 3, sort: (r) => r.maxUp?.pct ?? null, render: (r) => extremeCell(r.maxUp) },
    { label: "最大下跌段", num: true, pri: 3, sort: (r) => r.maxDn?.pct ?? null, render: (r) => extremeCell(r.maxDn) },
    { label: "对应板块", pri: 2, title: "ETF 对应的东财行业板块：近 3 年最大跌幅（峰→谷，日期为峰/谷）与板块当前回撤；板块指数由成分股日线等权合成", sort: (r) => r.sectorDD?.max_dd ?? null, render: sectorCell },
    { label: "回撤分位", num: true, pri: 2, title: "当前跌幅（上涨逻辑看高点回撤、下跌逻辑看起点至今）在历史全部有效下跌段中的百分位", sort: (r) => r.dd?.pos ?? null, render: ddCell },
    { label: "数据起点", pri: 3, sort: (r) => r.data_from ?? "", render: dataCell },
  ], {
    tblKey: "etf-updown",
    defaultSort: { label: "当前幅度", dir: 1 },   // 默认按波段幅度升序：从起点跌得最深的排第一
    onChange: paint,
    rowKey: (r) => r.code,
    onRow: (r) => {
      document.dispatchEvent(new CustomEvent("yc:open-stock", {
        detail: {
          symbol: r.code, name: r.full_name || r.name,
          from: { page: "etfupdown", label: "ETF逻辑" },
        },
      }));
    },
    empty: "没有符合条件的标的；可切换分组、DKX 金叉分类或二级过滤。",
  });
  el("refresh").addEventListener("click", () => void loadEtfUpdown(true));
  el("dkx").addEventListener("click", (ev) => {
    const btn = (ev.target as HTMLElement | null)?.closest(".etf-dkxbtn") as HTMLElement | null;
    const key = btn?.dataset.dkx as DkxFilter | undefined;
    if (!key || key === dkxFilter) return;
    dkxFilter = key;
    renderDkxFilter();
    renderSignalFilter();
    paint();
    updateStatus();
  });
  el("signals").addEventListener("click", (ev) => {
    const btn = (ev.target as HTMLElement | null)?.closest(".etf-dkxbtn") as HTMLElement | null;
    const key = btn?.dataset.sig as SignalKey | undefined;
    if (!key) return;
    if (signals.has(key)) signals.delete(key); else signals.add(key);
    renderSignalFilter();
    paint();
    updateStatus();
  });
  el("tabs").addEventListener("click", (ev) => {
    const btn = (ev.target as HTMLElement | null)?.closest(".etf-tab") as HTMLElement | null;
    const key = btn?.dataset.group;
    if (key) switchGroup(key);
  });
  /* 页面在前台时每 60 秒跟一次报价（后端报价缓存也是 60 秒），日线走 6 小时缓存。 */
  setInterval(() => {
    const page = document.getElementById("page-etfupdown");
    if (page?.classList.contains("on") && !document.hidden) void loadEtfUpdown(false);
  }, 60000);
}
