/* 日线实时监控：独立 KD / DKX 金叉与 MACD 背离，服务端每30秒检查。 */
import { marketApi, meApi, type MonitorItem as MItem } from "../api";
import { esc, fmtChg, fmtP } from "../fmt";
import { getState, subscribe } from "../store";
import { closeModals, openModal, toast } from "../ui";
import { stockSearch } from "../searchbox";
import { loadMonitorStrategies } from "./monitor-strategies";

import { loadResonance } from "./resonance";
import { initMonitorTasks, loadMonitorTasks } from "./monitor-tasks";

let activeTab = "tasks";
function selectTab(tab: string): void {
  activeTab = tab;
  document.querySelectorAll<HTMLElement>("[data-monitor-tab]").forEach(b => {
    const selected = b.dataset.monitorTab === tab;
    b.classList.toggle("on", selected);
    b.setAttribute("aria-selected", String(selected));
  });
  document.getElementById("mon-resonance-panel")!.style.display = tab === "resonance" ? "flex" : "none";
  if (tab === "resonance") void loadResonance();
  document.getElementById("mon-task-panel")!.style.display = tab === "tasks" ? "flex" : "none";
  document.getElementById("mon-stock-panel")!.style.display = tab === "stock" ? "flex" : "none";
  document.getElementById("mon-stock-actions")!.style.display = tab === "stock" ? "flex" : "none";
  document.getElementById("mon-strategy-panel")!.style.display = tab === "strategy" ? "flex" : "none";
  if (tab === "tasks") void loadMonitorTasks();
  if (tab === "strategy") void loadMonitorStrategies();
}

const LKEY = "yc_monitor";
const localKey = (): string => `${LKEY}:${getState().user?.id || "guest"}`;

interface MonRow { symbol: string; name: string; kd: boolean; dkx: boolean; macd: boolean }

const st = {
  rows: [] as MonRow[],
  push: false,
  res: new Map<string, MItem>(),
  deliveries: [] as { symbol: string; kind: string; day: string; status: string; updated_at: number }[],
  asOf: null as string | null,
  at: 0,
  scanning: false,
  error: "",
};

/** 归一化：600519.SH / sh.600519 / 600519 → 600519（与后端、搜索结果的 symbol 对齐） */
const bare = (s: string): string => String(s || "").replace(/\D/g, "").slice(-6);

function loadLocal(): void {
  st.deliveries = [];
  st.rows = []; st.push = false; st.res.clear(); st.at = 0; st.asOf = null; st.error = "";
  try {
    const v = JSON.parse(localStorage.getItem(localKey()) || (!getState().user ? localStorage.getItem(LKEY) : null) || "{}") as {
      rows?: MonRow[]; push?: boolean;
    };
    st.rows = (v.rows || []).filter((r) => r && r.symbol).map((r) => ({
      symbol: r.symbol, name: r.name || r.symbol, kd: !!r.kd, dkx: !!r.dkx, macd: !!r.macd,
    }));
    st.push = !!v.push;
  } catch { /* 坏值忽略 */ }
}

function save(): void {
  localStorage.setItem(localKey(), JSON.stringify({ rows: st.rows, push: st.push }));
  if (getState().user) {
    void meApi.putPrefs({ monitor: { items: st.rows, push: st.push } }).catch(() => toast("监控配置同步失败，服务端尚未保存本次修改，请重试"));
  }
}

/* 服务端可能存着更完整的列表（换设备/清了本地缓存）：本地为空时采纳 */
async function pullServer(): Promise<void> {
  if (!getState().user || st.rows.length) return;
  try {
    const uid = getState().user?.id;
    const p = await meApi.prefs();
    if (uid !== getState().user?.id) return;
    const m = (p.prefs || {}).monitor as { items?: MonRow[]; push?: boolean } | undefined;
    if (!m || !Array.isArray(m.items) || !m.items.length) return;
    st.rows = m.items.filter((r) => r && r.symbol).map((r) => ({
      symbol: r.symbol, name: r.name || r.symbol, kd: !!r.kd, dkx: !!r.dkx, macd: !!r.macd,
    }));
    st.push = !!m.push;
    save();
    render();
  } catch { /* 未登录/网络失败：用本地 */ }
}

/** 命中数：只统计勾选了的监控项 */
function hitCount(): number {
  let n = 0;
  for (const r of st.rows) {
    const it = st.res.get(bare(r.symbol));
    if (!it) continue;
    if (r.kd && it.kd?.hit) n++;
    if (r.dkx && it.dkx?.hit) n++;
    if (r.macd && it.divergence) n++;
  }
  return n;
}

const md = (d: string | null | undefined): string => (d ? d.slice(5).replace("-", "/") : "—");

function signalHtml(r: MonRow): string {
  const it = st.res.get(bare(r.symbol));
  if (!it) return `<span style="color:var(--faint)">未扫描</span>`;
  if (it.stale) return `<span class="tag">实时行情不可用</span>`;
  const out: string[] = [];
  if (r.kd && it.kd?.hit) out.push(`<span class="tag bad">KD 金叉 ${esc(md(it.date))}</span>`);
  if (r.dkx && it.dkx?.hit) out.push(`<span class="tag bad">DKX 金叉 ${esc(md(it.dkx.date))}</span>`);
  if (r.macd && it.divergence) {
    const d = it.divergence;
    out.push(d.type === "bottom"
      ? `<span class="tag bad">底背离 ${esc(md(d.date))}</span>`
      : `<span class="tag">顶背离 ${esc(md(d.date))}</span>`);
  }
  return out.join(" ") || `<span style="color:var(--faint)">—</span>`;
}

function render(): void {
  const wrap = document.getElementById("mon-wrap");
  const empty = document.getElementById("mon-empty");
  if (!wrap) return;
  const cnt = document.getElementById("mon-count");
  const toggle = document.getElementById("mon-push-on") as HTMLInputElement | null;
  if (toggle) toggle.checked = st.push;
  if (cnt) cnt.textContent = `共 ${st.rows.length} 只`;
  const status = document.getElementById("mon-status");
  if (status) {
    if (st.scanning) status.textContent = "扫描中…";
    else if (st.error) status.textContent = st.error;
    else if (st.at) {
      const t = new Date(st.at);
      const hh = String(t.getHours()).padStart(2, "0");
      const mm = String(t.getMinutes()).padStart(2, "0");
      status.textContent = `扫描于 ${hh}:${mm} · 命中 ${hitCount()} 项 · 数据截至 ${st.asOf || "—"}`;
    } else status.textContent = "";
  }
  if (!st.rows.length) {
    wrap.innerHTML = "";
    if (empty) empty.style.display = "flex";
    return;
  }
  if (empty) empty.style.display = "none";
  const body = st.rows.map((r) => {
    const it = st.res.get(bare(r.symbol));
    const chg = it?.pct_chg ?? null;
    const latest = st.deliveries.find((d) => d.symbol === bare(r.symbol));
    const labels: Record<string, string> = { kd: "KD", dkx: "DKX", bottom: "底背离", top: "顶背离" };
    const delivery = latest ? `${labels[latest.kind] || latest.kind} · ${latest.status === "sent" ? "已推送" : latest.status === "failed" ? "发送失败，待重试" : "发送中"} · ${new Date(latest.updated_at * 1000).toLocaleString("zh-CN", { hour12: false })}` : "暂无自动推送";
    return `<tr data-symbol="${esc(r.symbol)}">
      <td class="mono">${esc(bare(r.symbol))}</td>
      <td><b>${esc(r.name || r.symbol)}</b></td>
      <td class="num">${it ? fmtP(it.price, r.symbol) : "—"}</td>
      <td class="num ${chg == null ? "" : chg >= 0 ? "up" : "down"}">${chg == null ? "—" : fmtChg(chg) + "%"}</td>
      <td class="mon-ck"><label title="日线 KD，参数 9/3/3"><input type="checkbox" data-mon="kd" data-sym="${esc(r.symbol)}"${r.kd ? " checked" : ""}><span>KD金叉</span></label></td>
      <td class="mon-ck"><label><input type="checkbox" data-mon="dkx" data-sym="${esc(r.symbol)}"${r.dkx ? " checked" : ""}><span>金叉</span></label></td>
      <td class="mon-ck"><label><input type="checkbox" data-mon="macd" data-sym="${esc(r.symbol)}"${r.macd ? " checked" : ""}><span>背离</span></label></td>
      <td>${signalHtml(r)}<div class="sub">${it?.kd?.k != null ? `K ${it.kd.k.toFixed(2)} / D ${it.kd.d!.toFixed(2)}` : ""}</div></td>
      <td class="mono">${esc(it?.quote_time?.slice(11) || "—")}</td>
      <td class="sub">${esc(delivery)}</td>
      <td class="num"><button class="lnk" data-del="${esc(r.symbol)}" title="移出监控">移除</button></td>
    </tr>`;
  }).join("");
  wrap.innerHTML = `<table><thead><tr>
      <th>代码</th><th>名称</th><th class="n">现价</th><th class="n">涨跌幅</th>
      <th>KD · 9/3/3</th><th>DKX · 20/10</th><th>MACD</th><th>信号 / KD值</th><th>行情时间</th><th>最近推送</th><th></th>
    </tr></thead><tbody>${body}</tbody></table>`;
}

async function scan(force = false): Promise<void> {
  if (!st.rows.length || st.scanning) { render(); return; }
  if (!force && st.at && Date.now() - st.at < 30_000) { render(); return; }
  const owner = getState().user?.id || "guest";
  st.scanning = true;
  st.error = "";
  render();
  try {
    const out = await marketApi.monitor(st.rows.map((r) => r.symbol));
    if (owner !== (getState().user?.id || "guest")) return;
    st.res = new Map(out.items.map((i) => [i.symbol, i]));
    st.asOf = out.as_of;
    st.at = Date.now();
    if (getState().user) {
      try {
        const events = await meApi.monitorEvents();
        if (owner === getState().user?.id) st.deliveries = events.items;
      } catch { /* 行情结果仍可展示 */ }
    }
  } catch (e) {
    st.error = `扫描失败：${(e as Error).message || "网络异常"}`;
  } finally {
    st.scanning = false;
    render();
  }
}

function addRow(u: { symbol: string; name?: string }): void {
  const sym = u.symbol;
  if (st.rows.some((r) => bare(r.symbol) === bare(sym))) {
    toast("已在监控列表");
    return;
  }
  st.rows.push({ symbol: sym, name: u.name || sym, kd: true, dkx: true, macd: true });
  save();
  render();
  void scan(true);
}

function openAdd(): void {
  openModal("modal-mon");
  const input = document.getElementById("mon-search") as HTMLInputElement | null;
  if (input) { input.value = ""; input.focus(); }
}

async function pushNow(): Promise<void> {
  if (!getState().user) { toast("请先登录（右上角），并配置飞书机器人"); return; }
  try {
    const r = await meApi.pushMonitor();
    toast(r.message || (r.ok ? "已推送" : "推送失败"));
  } catch (e) {
    toast(`推送失败：${(e as Error).message || "网络异常"}`);
  }
}

export function loadMonitor(): void {
  if (activeTab === "tasks") void loadMonitorTasks();
  else if (activeTab === "resonance") void loadResonance();
  else if (activeTab === "strategy") void loadMonitorStrategies();
  else void pullServer().then(() => scan(false));
}

export function initMonitor(): void {
  initMonitorTasks();
  document.querySelectorAll<HTMLElement>("[data-monitor-tab]").forEach(b => b.addEventListener("click", () => selectTab(b.dataset.monitorTab!)));
  document.addEventListener("yc:monitor-add", (e) => {
    const row = (e as CustomEvent<{symbol: string; name: string}>).detail;
    addRow(row);
    selectTab("stock");
    toast("已加入个股监控，可独立选择KD、DKX等规则");
  });
  loadLocal();
  render();
  let owner = getState().user?.id;
  subscribe(() => {
    const next = getState().user?.id;
    if (next === owner) return;
    owner = next;
    if (activeTab === "resonance") void loadResonance();
    loadLocal();
    render();
    void pullServer().then(() => scan(true));
    if (activeTab === "strategy") void loadMonitorStrategies();
    if (activeTab === "tasks") void loadMonitorTasks();
  });
  void pullServer();
  selectTab("tasks");
  setInterval(() => {
    const page = document.getElementById("page-monitor");
    if (activeTab === "stock" && !document.hidden && page && getComputedStyle(page).display !== "none") void scan(true);
  }, 30_000);

  document.getElementById("mon-add")?.addEventListener("click", openAdd);
  document.getElementById("mon-empty-add")?.addEventListener("click", openAdd);
  document.getElementById("mon-refresh")?.addEventListener("click", () => void scan(true));
  document.getElementById("mon-push")?.addEventListener("click", () => void pushNow());

  const pushOn = document.getElementById("mon-push-on") as HTMLInputElement | null;
  if (pushOn) {
    pushOn.checked = st.push;
    pushOn.addEventListener("change", () => {
      st.push = pushOn.checked;
      save();
      if (st.push) {
        toast(getState().user
          ? "已开启：交易时段每30秒检查，命中后推送飞书，同一规则每日一次"
          : "已保存；登录并配置飞书机器人后才会自动推送");
      }
    });
  }

  const wrap = document.getElementById("mon-wrap");
  wrap?.addEventListener("change", (e) => {
    const cb = e.target as HTMLInputElement;
    const kind = cb.dataset.mon;
    if (!kind) return;
    const row = st.rows.find((r) => r.symbol === cb.dataset.sym);
    if (!row) return;
    if (kind === "kd") row.kd = cb.checked;
    else if (kind === "dkx") row.dkx = cb.checked;
    else row.macd = cb.checked;
    save();
    render();
  });
  wrap?.addEventListener("click", (e) => {
    const t = e.target as HTMLElement;
    if (t.closest("input")) return;                 // 勾选时不跳行情
    const del = t.closest<HTMLElement>("[data-del]");
    if (del) {
      const sym = del.dataset.del!;
      st.rows = st.rows.filter((r) => r.symbol !== sym);
      st.res.delete(bare(sym));
      save();
      render();
      return;
    }
    const tr = t.closest<HTMLElement>("tr[data-symbol]");
    if (tr) {
      const sym = tr.dataset.symbol!;
      const row = st.rows.find((r) => r.symbol === sym);
      document.dispatchEvent(new CustomEvent("yc:open-stock", {
        detail: { symbol: sym, name: row?.name || sym, from: { page: "monitor", label: "个股监控" } },
      }));
    }
  });

  // 添加弹窗：搜索股票 → 行尾「+ 监控」
  const input = document.getElementById("mon-search") as HTMLInputElement | null;
  const list = document.getElementById("mon-list");
  if (input && list) {
    const sb = stockSearch({
      input, list, limit: 12, kinds: ["stock"],
      tail: (u) => st.rows.some((r) => bare(r.symbol) === bare(u.symbol))
        ? `<button class="hbtn" disabled style="height:26px;padding:0 10px;font-size:11.5px;flex:none">已监控</button>`
        : `<button class="hbtn" data-sb-tail="${esc(u.symbol)}" data-sb-name="${esc(u.name || "")}" style="height:26px;padding:0 10px;font-size:11.5px;flex:none">+ 监控</button>`,
      onTail: (u) => { addRow(u); closeModals(); },
      onPick: (u) => { addRow(u); closeModals(); },
    });
    list.addEventListener("click", () => setTimeout(() => sb.redraw(), 0));
  }
}
