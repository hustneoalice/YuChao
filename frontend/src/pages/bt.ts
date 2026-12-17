/* 策略回测页：ETF 小概率回撤策略（100 万单账户 · 最多同时 2 只 · 无止损）。
 *
 * 规则与口径全部在后端 app/foundation/etf_backtest.py，本页只负责展示：
 *   · 汇总指标：总收益 / 年化 / 最大回撤 / 胜率 / 盈亏比 / 资金利用率 / 基准
 *   · 资金曲线（SVG 自绘，含 100 万基准线）
 *   · 逐笔成交、回合（建仓→清仓）、分标的明细
 *
 * 真实性校验写在页面底部：阈值为因果计算（只用当日之前已完成的下跌段）、
 * 限价触发不优于开盘价、佣金万二最低 5 元、T+1、同一根 K 线先卖后买。
 */
import { API_BASE, getToken } from "../api";
import { esc, fmt } from "../fmt";
import { createDataTable, type DataTable } from "../table";

interface BtParams {
  capital: number; base: number; add: number; slots: number;
  add_level: number; arb_sell: number; clear_level: number;
  add3_step: number; add3_max: number; add3_min_dd: number;
  add3_gap: number; add3_step_dd: number; cost_gap: number;
  fee_rate: number; fee_min: number; small_share: number;
  thresholds: number[]; ud_valid: number;
}
interface BtSummary {
  start?: string; end?: string; days?: number;
  end_equity?: number; cash?: number;
  total_ret?: number; annual_ret?: number | null; max_dd?: number;
  rounds?: number; open_rounds?: number; open_pnl?: number;
  win_rate?: number; win_rate_all?: number;
  avg_win?: number; avg_loss?: number;
  pl_ratio?: number | null; profit_factor?: number | null;
  realized_pnl?: number; avg_days?: number; avg_exposure?: number; trades?: number;
  arb_cycles?: number; arb_profit?: number; adds?: number;
}
interface BtRound {
  id: number; code: string; name: string; group: string;
  thr: number; sample: number;
  entry_date: string; entry_price: number; entry_dd: number;
  exit_date: string; exit_price: number; days: number;
  max_qty: number; pnl: number; ret_pct: number; status: "closed" | "open";
  arb_cycles: number; arb_profit: number; adds: number;
}
interface BtTrade {
  date: string; code: string; name: string; group: string;
  kind: string; price: number; qty: number; amount: number; fee: number; round: number;
}
interface BtEtf {
  code: string; name: string; group: string;
  from: string; to: string; bars: number;
  thr: number | null; thr_share: number; sample: number; cur_dd: number;
  rounds: number; closed: number; wins: number; pnl: number;
  px: number; peak: number; signal: boolean; gap: number | null;
  plan: { entry: number; add5: number; arb: number; clear: number; add3: number | null } | null;
  holding: boolean; hold_price: number | null; hold_date: string | null; hold_pnl: number | null;
}
interface BtPayload {
  error?: string;
  as_of?: string | null; built_at?: string;
  params?: BtParams; summary?: BtSummary;
  benchmark?: { code: string; name: string; start: string; end: string; ret: number } | null;
  equity?: { date: string; equity: number; cash: number; pos: number }[];
  rounds?: BtRound[]; trades?: BtTrade[]; etfs?: BtEtf[];
  skipped?: number; open_slots?: number;
  coverage?: { total: number; tested: number; bars: number };
}

const el = (id: string) => document.getElementById(`bt-${id}`)!;
const wan = (v: number | null | undefined): string =>
  v == null ? "—" : `${(v / 1e4).toFixed(v >= 1e6 ? 0 : 1)}万`;
const pct = (v: number | null | undefined, digits = 2): string =>
  v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;
const tone = (v: number | null | undefined): string => (v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "");

let payload: BtPayload | null = null;
let loadedAt = 0;
let busy = false;
let inited = false;
let tradesTbl: DataTable<BtTrade> | null = null;
let roundsTbl: DataTable<BtRound> | null = null;
let etfsTbl: DataTable<BtEtf> | null = null;

/** 进入页面时调用：10 分钟内复用上次结果，避免每次切页都跑一遍 */
export function loadBacktest(force = false): void {
  const wrap = document.getElementById("bt-wrap");
  if (!wrap) return;
  if (busy) return;
  if (!force && payload && Date.now() - loadedAt < 10 * 60_000) {
    el("status").textContent = `结果构建于 ${(payload.built_at || "").replace("T", " ")}（10 分钟内复用）`;
    return;
  }
  void run(force);
}

export function initBacktest(): void {
  if (inited) return;
  inited = true;
  el("refresh").addEventListener("click", () => {
    if (busy) return;
    void run(true);
  });
}

async function run(force: boolean): Promise<void> {
  busy = true;
  const wrap = document.getElementById("bt-wrap")!;
  wrap.setAttribute("aria-busy", "true");
  el("status").style.color = "";
  el("status").textContent = force
    ? "重跑中：按最新日线重算全部 ETF…"
    : "读取回测结果…（首次要拉全部 ETF 日线，可能要十几秒）";
  try {
    const token = getToken();
    const response = await fetch(`${API_BASE}/etf/backtest${force ? "?refresh=1" : ""}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      throw new Error(typeof detail.detail === "string" ? detail.detail : `读取失败（${response.status}）`);
    }
    const result = (await response.json()) as BtPayload;
    if (result.error) throw new Error(result.error);
    payload = result;
    loadedAt = Date.now();
    paint(result);
  } catch (error) {
    el("status").textContent = `回测失败：${error instanceof Error ? error.message : "请重试"}`;
    el("status").style.color = "var(--warn)";
  } finally {
    busy = false;
    wrap.setAttribute("aria-busy", "false");
  }
}

/* ── 当前信号：命中阈值的标的（可建仓）+ 最接近的 3 只 ── */
function signalsHtml(data: BtPayload): string {
  const etfs = (data.etfs || []).filter((e) => e.thr != null && e.plan);
  const hit = etfs.filter((e) => e.signal);
  const near = etfs
    .filter((e) => !e.signal && !e.holding)
    .sort((a, b) => (b.gap ?? -99) - (a.gap ?? -99))
    .slice(0, 3);
  const num = (v: number) => v.toFixed(4);
  const rows: string[] = [];
  for (const e of hit) {
    const tail = e.holding
      ? `<span style="color:var(--warn)">已持仓 ${e.hold_date} · 浮盈亏 ${wan(e.hold_pnl)}</span>`
      : `<span class="lv"><i>建仓 ${num(e.plan!.entry)}</i><i>加仓 ${num(e.plan!.add5)}</i><i>套利 ${num(e.plan!.arb)}</i><i>清仓 ${num(e.plan!.clear)}</i></span>`;
    rows.push(`<div class="bt-sigrow on"><b>${e.name}</b><span class="code">${e.code}</span>
      <span>回撤 <b class="num">${e.cur_dd.toFixed(2)}%</b> ≥ 阈值 ${e.thr}%</span>${tail}</div>`);
  }
  if (!hit.length) {
    rows.push(`<div class="bt-sigrow"><span class="muted">没有标的进入小概率区间，继续等。</span></div>`);
  }
  for (const e of near) {
    const gap = e.gap == null ? null : -e.gap;
    rows.push(`<div class="bt-sigrow"><b>${e.name}</b><span class="code">${e.code}</span>
      <span class="muted">回撤 ${e.cur_dd.toFixed(2)}% / 阈值 ${e.thr}%${
        gap == null ? "" : ` · 还差 ${gap.toFixed(2)} 个点`
      }</span></div>`);
  }
  return rows.join("");
}

function paint(data: BtPayload): void {
  const s = data.summary || {};
  const p = data.params;
  const bench = data.benchmark;
  el("status").style.color = "";
  el("status").textContent = s.start
    ? `回测区间 ${s.start} → ${s.end} · ${s.days} 个交易日 · 构建于 ${(data.built_at || "").replace("T", " ")}`
    : "没有可用的 ETF 日线";

  /* ── 当前信号：谁现在符合、符合了怎么做 ── */
  el("signals").innerHTML = signalsHtml(data);
  el("signote").textContent = (() => {
    const slots = data.open_slots ?? 0;
    const slotsMax = p?.slots ?? 2;
    const hit = (data.etfs || []).filter((e) => e.signal).length;
    return `可用仓位 ${slots}/${slotsMax} · ${hit ? `${hit} 只进入小概率区间` : "暂无标的进入小概率区间"}`;
  })();

  /* ── 指标卡 ── */
  const cards: string[] = [];
  const card = (label: string, value: string, sub: string, cls = "") =>
    `<div class="bt-k ${cls}"><span>${label}</span><b>${value}</b><em>${sub}</em></div>`;
  cards.push(card("总收益率", `<i class="${tone(s.total_ret)}">${pct(s.total_ret)}</i>`,
    `期末权益 ${wan(s.end_equity)} / 初始 100 万`));
  cards.push(card("年化收益", `${pct(s.annual_ret)}`, `${s.days ?? 0} 个交易日 ≈ ${((s.days ?? 0) / 252).toFixed(1)} 年`));
  cards.push(card("最大回撤", `${s.max_dd == null ? "—" : s.max_dd.toFixed(2) + "%"}`, "按每日收盘权益（含浮亏）"));
  cards.push(card("已平仓回合", `${s.rounds ?? 0}`, `未平仓 ${s.open_rounds ?? 0} 个 · 浮盈亏 ${wan(s.open_pnl)}`));
  cards.push(card("胜率（已平仓）", `${(s.win_rate ?? 0).toFixed(1)}%`, `含浮盈亏胜率 ${(s.win_rate_all ?? 0).toFixed(1)}%`));
  cards.push(card("盈亏比", s.pl_ratio == null ? "—" : s.pl_ratio.toFixed(2),
    `平均盈利 ${wan(s.avg_win)} / 平均亏损 ${wan(s.avg_loss)}`, s.pl_ratio != null && s.pl_ratio >= 1 ? "up" : "down"));
  cards.push(card("利润因子", s.profit_factor == null ? "—" : s.profit_factor.toFixed(2),
    "总盈利 ÷ 总亏损（含浮盈亏）"));
  cards.push(card("套利", `${s.arb_cycles ?? 0} 轮`,
    `纯利 ${wan(s.arb_profit)} · 加仓 ${s.adds ?? 0} 次`, (s.arb_profit ?? 0) > 0 ? "up" : ""));
  cards.push(card("平均持仓", `${(s.avg_days ?? 0).toFixed(0)} 天`, "建仓 → 清仓（自然日）"));
  cards.push(card("资金利用率", `${(s.avg_exposure ?? 0).toFixed(1)}%`, "日均持仓市值 ÷ 100 万", "warn"));
  cards.push(card("基准买入持有", bench ? pct(bench.ret) : "—",
    bench ? `${bench.name} ${bench.start}→${bench.end}` : "无基准数据"));
  cards.push(card("成交笔数", `${data.trades?.length ?? 0}`, `跳过信号 ${data.skipped ?? 0} 个（仓位已满）`));
  cards.push(card("覆盖", `${data.coverage?.tested ?? 0} 只`,
    `ETF 池 ${data.coverage?.total ?? 0} 只 · 日线 ${(data.coverage?.bars ?? 0).toLocaleString()} 根`));
  el("cards").innerHTML = cards.join("");

  /* ── 资金曲线 ── */
  const curve = data.equity || [];
  el("curve").innerHTML = curve.length > 2 ? curveSvg(curve, p?.capital ?? 1e6) : `<div class="bt-empty">暂无权益数据</div>`;
  el("legend").textContent = curve.length
    ? `最高 ${wan(Math.max(...curve.map((x) => x.equity)))} · 最低 ${wan(Math.min(...curve.map((x) => x.equity)))} · 现金 ${wan(s.cash)}`
    : "";

  /* ── 三张表 ── */
  initTables();
  const trades = data.trades || [];
  const rounds = data.rounds || [];
  const etfs = data.etfs || [];
  el("trades-n").textContent = trades.length > 400 ? `共 ${trades.length} 笔，按时间倒序显示最近 400 笔` : `共 ${trades.length} 笔`;
  el("rounds-n").textContent = `共 ${rounds.length} 个回合 · 盈亏比按全部回合（含浮盈亏）计算`;
  el("etfs-n").textContent = `${etfs.length} 只 · 阈值 = 历史下跌段中占比 ≤ ${(p?.small_share ?? 0.05) * 100}% 的最小档`;

  const tradeRows = trades.slice(-400).reverse();
  tradesTbl!.render(tradesTbl!.sort(tradeRows));
  roundsTbl!.render(roundsTbl!.sort(rounds));
  etfsTbl!.render(etfsTbl!.sort(etfs));
}

/* ── 资金曲线：自绘 SVG（不引图表库，切页/缩放都不需要重新布局） ── */
function curveSvg(points: { date: string; equity: number }[], cap: number): string {
  const W = 1000, H = 280, PL = 54, PR = 14, PT = 16, PB = 26;
  const n = points.length;
  const vals = [...points.map((p) => p.equity), cap];
  const min = Math.min(...vals), max = Math.max(...vals);
  const pad = Math.max((max - min) * 0.08, cap * 0.005);
  const lo = min - pad, hi = max + pad;
  const x = (i: number) => PL + (W - PL - PR) * (n > 1 ? i / (n - 1) : 1);
  const y = (v: number) => PT + (H - PT - PB) * (1 - (v - lo) / (hi - lo));
  const line = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(p.equity).toFixed(1)}`).join("");
  const area = `${line}L${x(n - 1).toFixed(1)} ${H - PB}L${x(0).toFixed(1)} ${H - PB}Z`;
  const grid = [hi, (hi + lo) / 2, lo]
    .map((v) => `<line x1="${PL}" y1="${y(v).toFixed(1)}" x2="${W - PR}" y2="${y(v).toFixed(1)}" class="bt-grid"/>` +
      `<text x="${PL - 8}" y="${(y(v) + 3).toFixed(1)}" class="bt-txt" text-anchor="end">${(v / 1e4).toFixed(0)}万</text>`)
    .join("");
  const mid = Math.floor(n / 2);
  const xlab = [0, mid, n - 1].map((i) =>
    `<text x="${x(i).toFixed(1)}" y="${H - 8}" class="bt-txt" text-anchor="${i === 0 ? "start" : i === n - 1 ? "end" : "middle"}">${points[i].date}</text>`).join("");
  return `<svg viewBox="0 0 ${W} ${H}" class="bt-svg" role="img" aria-label="资金曲线">` +
    `<defs><linearGradient id="bt-fill" x1="0" y1="0" x2="0" y2="1">` +
    `<stop offset="0%" stop-color="var(--accent)" stop-opacity=".28"/>` +
    `<stop offset="100%" stop-color="var(--accent)" stop-opacity="0"/></linearGradient></defs>` +
    grid +
    `<line x1="${PL}" y1="${y(cap).toFixed(1)}" x2="${W - PR}" y2="${y(cap).toFixed(1)}" class="bt-cap"/>` +
    `<path d="${area}" fill="url(#bt-fill)"/>` +
    `<path d="${line}" fill="none" stroke="var(--accent)" stroke-width="1.6" vector-effect="non-scaling-stroke"/>` +
    xlab + `</svg>`;
}

function initTables(): void {
  if (!tradesTbl) {
    tradesTbl = createDataTable<BtTrade>(el("trades"), [
      { key: "date", label: "日期", mono: true, width: 92, sort: (r) => r.date, render: (r) => esc(r.date) },
      { key: "sym", label: "标的", mono: true, width: 150, sort: (r) => r.code, render: (r) => `${esc(r.code)} <span class="muted">${esc(r.name)}</span>` },
      { key: "kind", label: "操作", width: 64, sort: (r) => r.kind, render: (r) => `<span class="bt-kind k-${kindKey(r.kind)}">${esc(r.kind)}</span>` },
      { key: "price", label: "价格", num: true, width: 76, sort: (r) => r.price, render: (r) => r.price.toFixed(3) },
      { key: "qty", label: "数量", num: true, width: 84, sort: (r) => r.qty, render: (r) => r.qty.toLocaleString() },
      { key: "amount", label: "金额", num: true, width: 84, sort: (r) => r.amount, render: (r) => wan(r.amount) },
      { key: "fee", label: "佣金", num: true, width: 62, sort: (r) => r.fee, render: (r) => fmt(r.fee) },
      { key: "round", label: "回合", num: true, width: 54, sort: (r) => r.round, render: (r) => `#${r.round}` },
    ], { tblKey: "bt-trades", defaultSort: { label: "日期", dir: -1 }, empty: "暂无成交" });
  }
  if (!roundsTbl) {
    roundsTbl = createDataTable<BtRound>(el("rounds"), [
      { key: "entry", label: "建仓日", mono: true, width: 92, sort: (r) => r.entry_date, render: (r) => esc(r.entry_date) },
      { key: "sym", label: "标的", mono: true, width: 150, sort: (r) => r.code, render: (r) => `${esc(r.code)} <span class="muted">${esc(r.name)}</span>` },
      { key: "thr", label: "阈值", num: true, width: 58, sort: (r) => r.thr, render: (r) => `${r.thr}%` },
      { key: "entry_price", label: "建仓价", num: true, width: 76, sort: (r) => r.entry_price, render: (r) => r.entry_price.toFixed(3) },
      { key: "entry_dd", label: "建仓回撤", num: true, width: 82, sort: (r) => r.entry_dd, render: (r) => `${r.entry_dd.toFixed(1)}%` },
      { key: "exit", label: "清仓日", mono: true, width: 92, sort: (r) => r.exit_date, render: (r) => esc(r.exit_date || "—") },
      { key: "exit_price", label: "清仓价", num: true, width: 76, sort: (r) => r.exit_price, render: (r) => r.exit_price.toFixed(3) },
      { key: "days", label: "天数", num: true, width: 62, sort: (r) => r.days, render: (r) => `${r.days}` },
      { key: "max_qty", label: "最大股数", num: true, width: 86, sort: (r) => r.max_qty, render: (r) => r.max_qty.toLocaleString() },
      { key: "adds", label: "加仓", num: true, width: 58, sort: (r) => r.adds, render: (r) => `${r.adds ?? 0} 次` },
      { key: "arb", label: "套利", num: true, width: 106, sort: (r) => r.arb_profit, render: (r) => `${r.arb_cycles ?? 0} 轮 <span class="muted">${wan(r.arb_profit)}</span>` },
      { key: "pnl", label: "盈亏", num: true, width: 88, sort: (r) => r.pnl, render: (r) => `<span class="${tone(r.pnl)}">${wan(r.pnl)}</span>` },
      { key: "ret", label: "回合收益", num: true, width: 82, sort: (r) => r.ret_pct, render: (r) => `<span class="${tone(r.ret_pct)}">${pct(r.ret_pct)}</span>` },
      { key: "status", label: "状态", width: 70, sort: (r) => r.status, render: (r) => (r.status === "open" ? `<span class="bt-open">持仓中</span>` : "已平仓") },
    ], { tblKey: "bt-rounds", defaultSort: { label: "建仓日", dir: -1 }, empty: "没有触发交易" });
  }
  if (!etfsTbl) {
    etfsTbl = createDataTable<BtEtf>(el("etfs"), [
      { key: "code", label: "代码", mono: true, width: 76, sort: (r) => r.code, render: (r) => esc(r.code) },
      { key: "name", label: "名称", width: 140, sort: (r) => r.name, render: (r) => esc(r.name) },
      { key: "group", label: "分组", width: 70, sort: (r) => r.group, render: (r) => esc(r.group) },
      { key: "range", label: "日线区间", mono: true, width: 176, sort: (r) => r.from, render: (r) => `${esc(r.from)} ~ ${esc(r.to)}` },
      { key: "thr", label: "小概率阈值", num: true, width: 90, sort: (r) => r.thr ?? 0, render: (r) => (r.thr == null ? "样本不足" : `${r.thr}%`) },
      { key: "share", label: "该档占比", num: true, width: 82, sort: (r) => r.thr_share, render: (r) => (r.thr == null ? "—" : `${r.thr_share.toFixed(1)}%`) },
      { key: "sample", label: "样本段", num: true, width: 68, sort: (r) => r.sample, render: (r) => `${r.sample}` },
      { key: "cur_dd", label: "当前回撤", num: true, width: 82, sort: (r) => r.cur_dd, render: (r) => `${r.cur_dd.toFixed(1)}%` },
      { key: "rounds", label: "回合", num: true, width: 58, sort: (r) => r.rounds, render: (r) => `${r.rounds}` },
      { key: "wins", label: "盈利", num: true, width: 58, sort: (r) => r.wins, render: (r) => `${r.wins}` },
      { key: "pnl", label: "累计盈亏", num: true, width: 92, sort: (r) => r.pnl, render: (r) => `<span class="${tone(r.pnl)}">${wan(r.pnl)}</span>` },
    ], { tblKey: "bt-etfs", defaultSort: { label: "累计盈亏", dir: -1 }, empty: "没有 ETF 数据" });
  }
}

function kindKey(kind: string): string {
  if (kind === "建仓") return "open";
  if (kind === "加仓" || kind === "阶梯加" || kind === "接回") return "buy";
  if (kind === "套利卖") return "cut";
  return "close";
}
