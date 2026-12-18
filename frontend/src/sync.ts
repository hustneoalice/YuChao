/* F04 · 云设置同步：登录拉取合并 · 本地变更去抖推送 · 登出冲刷。
 *
 * 合并策略（对齐「服务器为准，本地补缺」）：
 * - prefs：服务器有 → 服务器；服务器缺 → 本地补上并回推（首次登录即上传）
 * - watchlist / cards：服务器非空 → 覆盖本地；服务器为空且本地非空 → 推本地
 * - 推送统一 800ms 去抖；拉取回放期间 store.applying 抑制回推
 */
import { API_BASE, getToken, meApi, type CardItem, type WatchItem } from "./api";
import { setTrendPalette } from "./pages/kline";
import {
  CARD_DEFS, IND_FAV_DEF, beginApply, endApply, getState,
  loadAppearance, loadCardsFrom, loadWatchlistFrom,
  type CardPrefs,
} from "./store";

type Prefs = Record<string, unknown>;

/* ── 本地偏好收集 / 回放 ── */

function localPrefs(): Prefs {
  const s = getState();
  const j = <T,>(k: string, fb: T): T => {
    try { const v = localStorage.getItem(k); return v == null ? fb : JSON.parse(v) as T; } catch { return fb; }
  };
  return {
    theme: s.theme, dir: s.dir, accent: s.accent, accent_custom: s.accentCustom,
    k_layout: localStorage.getItem("yc_klayout") || "single",
    k_autoh: localStorage.getItem("yc_autoh") ?? "1",
    // 研报面板高度（0 = 默认）：行情页图表/研报分隔条，登录后跨端记住
    k_brief_h: localStorage.getItem("yc_briefh") || "0",
    trend_palette: localStorage.getItem("yc_trendpal") || "B",
    k_main: j<string[]>("yc_kmain", ["ma"]),
    k_sub: j<string[]>("yc_ksub", window.innerHeight <= 520 ? ["vol"] : window.innerWidth > 900 ? ["vol","macd","kd","dkx"] : ["vol","macd"]),
    k_indfav: j<string[]>("yc_indfav", IND_FAV_DEF),   // ★ 常显指标（工具栏两行）：换浏览器/换端也要一致
    // 偏好最后修改时间：拉取时用来判定本地/服务器谁更新（旧云端值不得覆盖刚改的指标）
    k_at: localStorage.getItem("yc_kprefsAt") || "",
    // 绘图常显：本地未配置过就不上送（否则空数组会把「默认全显」覆盖成空工具栏）
    ...(localStorage.getItem("yc_linefav") != null
      ? { k_linefav: j<string[]>("yc_linefav", []) } : {}),
  };
}

function applyPrefs(p: Prefs): void {
  beginApply();
  try {
    const theme = p.theme === "light" ? "light" : p.theme === "dark" ? "dark" : undefined;
    const dir = p.dir === "intl" ? "intl" : p.dir === "cn" ? "cn" : undefined;
    const accent = ["amber", "teal", "indigo", "rose", "custom"].includes(p.accent as string)
      ? p.accent as "amber" | "teal" | "indigo" | "rose" | "custom" : undefined;
    const accentCustom = typeof p.accent_custom === "string" ? p.accent_custom : undefined;
    loadAppearance({ theme, dir, accent, accentCustom });
    if (typeof p.k_layout === "string") localStorage.setItem("yc_klayout", p.k_layout);
    if (p.k_autoh === "0" || p.k_autoh === "1") localStorage.setItem("yc_autoh", p.k_autoh);
    if (typeof p.k_brief_h === "string") localStorage.setItem("yc_briefh", p.k_brief_h);
    if (typeof p.trend_palette === "string") setTrendPalette(p.trend_palette);
    if (Array.isArray(p.k_main)) localStorage.setItem("yc_kmain", JSON.stringify(p.k_main));
    if (Array.isArray(p.k_sub)) localStorage.setItem("yc_ksub", JSON.stringify(p.k_sub));
    if (Array.isArray(p.k_indfav)) localStorage.setItem("yc_indfav", JSON.stringify(p.k_indfav));
    if (typeof p.k_at === "string" && p.k_at) localStorage.setItem("yc_kprefsAt", p.k_at);
    // 空集合且本地从未配置过 → 保留默认（全部绘图工具常显）
    if (Array.isArray(p.k_linefav)
      && (p.k_linefav.length > 0 || localStorage.getItem("yc_linefav") != null))
      localStorage.setItem("yc_linefav", JSON.stringify(p.k_linefav));
  } finally {
    endApply();
  }
  // K线区偏好热应用（layout/指标在 boot 时才读 localStorage）
  document.dispatchEvent(new CustomEvent("yc:kprefs"));
}

/* ── 推送（去抖） ── */

const timers: Partial<Record<string, number>> = {};

/* 上次与云端对齐的偏好快照：推送时逐键比对，只发本次变过的键（服务端按键深合并，
 * 多端并发各改各的项时不会互相覆盖） */
let synced: Prefs | null = null;

function diffPrefs(cur: Prefs, base: Prefs | null): Prefs {
  if (!base) return cur;
  const out: Prefs = {};
  Object.keys(cur).forEach((k) => {
    if (k === "k_at") return;
    if (JSON.stringify(cur[k]) !== JSON.stringify(base[k])) out[k] = cur[k];
  });
  if (Object.keys(out).length) out.k_at = cur.k_at;
  return out;
}

function pushPrefs(): void {
  // 还没有与云端对齐过（拉取未成功）：先拉取建立基线，避免拿本地旧值整包覆盖云端
  if (!synced) { void pullOnLogin(); return; }
  const cur = localPrefs();
  const body = diffPrefs(cur, synced);
  if (!Object.keys(body).length) return;
  void meApi.putPrefs(body).then(() => { synced = cur; }).catch(() => { /* 离线静默，下次变更再试 */ });
}
function watchlistPayload(): WatchItem[] {
  return getState().watchlist.map((w) => ({
    symbol: w.symbol, name: w.name,
    group: w.groups[0] || "默认",           // 兼容旧字段（服务端单列）
    groups: w.groups,                       // 多分组（新字段）
    ts: new Date(w.ts || Date.now()).toISOString(),
    notes: w.notes.map((n) => ({ id: n.id, date: n.date, text: n.text })),  // 标注（多条）
  }));
}
function pushWatchlist(): void {
  void meApi.putWatchlist(watchlistPayload()).catch(() => { /* 静默 */ });
}
function cardsPayload(): CardItem[] {
  return Object.entries(getState().cards).map(([card_id, c]) => ({
    card_id, enabled: c.on, sort: c.order, mode: c.mode,
  }));
}
function pushCards(): void {
  void meApi.putCards(cardsPayload()).catch(() => { /* 静默 */ });
}

const PUSH: Record<string, () => void> = {
  prefs: pushPrefs, watchlist: pushWatchlist, cards: pushCards,
};

function queuePush(kind: string): void {
  if (!getToken() || !getState().user) return;
  window.clearTimeout(timers[kind]);
  timers[kind] = window.setTimeout(() => {
    delete timers[kind];
    PUSH[kind]?.();
  }, 800);
}

/** 关页/登出前冲刷未落库的变更：去抖窗口内的变更用 keepalive fetch 立即发送
 *  （普通去抖推送在 800ms 内刷新页面会丢——启动合并是 server-wins，会把本地新值覆盖回旧值） */
export function flushSync(): void {
  const pending = Object.keys(timers);
  pending.forEach((k) => { window.clearTimeout(timers[k]); delete timers[k]; });
  const token = getToken();
  if (!pending.length || !token) return;
  const headers = { "Content-Type": "application/json", Authorization: `Bearer ${token}` };
  const send = (path: string, body: unknown): void => {
    try {
      void fetch(`${API_BASE}${path}`, {
        method: "PUT", headers, body: JSON.stringify(body), keepalive: true,
      }).catch(() => { /* 尽力而为 */ });
    } catch { /* 尽力而为 */ }
  };
  if (pending.includes("prefs")) {
    const body = diffPrefs(localPrefs(), synced);
    if (Object.keys(body).length) send("/me/prefs", { prefs: body });
  }
  if (pending.includes("watchlist")) send("/me/watchlist", { items: watchlistPayload() });
  if (pending.includes("cards")) send("/me/cards", { items: cardsPayload() });
}

/* ── 拉取（登录后 / 带 token 启动时） ── */

export async function pullOnLogin(): Promise<void> {
  const token = getToken();
  if (!token) return;
  try {
    const [prefsR, wlR, cardsR] = await Promise.all([
      meApi.prefs(), meApi.watchlist(), meApi.cards(),
    ]);
    if (token !== getToken()) return;
    // prefs：新设备/新账号一律服务器优先（本机默认值不得覆盖云端）；
    // 同一账号才按时间戳判断——本地更晚（离线改过）则以本地为准并回推
    const local = localPrefs();
    const srvPrefs = prefsR.prefs;
    const uid = getState().user?.id || "";
    const owner = localStorage.getItem("yc_sync_owner");
    const firstBind = !!uid && owner !== uid;

    if (firstBind) {
      if (Object.keys(srvPrefs).length === 0) {
        // 账号还没有云端偏好（首次登录）：把本机现有设置作为初始值上传
        applyPrefs(local);
        void meApi.putPrefs(local).catch(() => { /* 静默 */ });
      } else {
        applyPrefs(srvPrefs);
        // 本地时间戳对齐云端，避免下次被误判成「本地更新」
        if (typeof srvPrefs.k_at === "string" && srvPrefs.k_at) {
          localStorage.setItem("yc_kprefsAt", srvPrefs.k_at);
        } else {
          localStorage.removeItem("yc_kprefsAt");
        }
      }
    } else {
      const srvAt = String(srvPrefs.k_at || "");
      const locAt = String(local.k_at || "");
      const localNewer = !!locAt && (!srvAt || locAt > srvAt);
      const merged: Prefs = localNewer ? local : { ...local, ...srvPrefs };
      const missing = Object.keys(local).some((k) => !(k in srvPrefs));
      applyPrefs(merged);
      if (localNewer || missing) void meApi.putPrefs(merged).catch(() => { /* 静默 */ });
    }
    if (uid) localStorage.setItem("yc_sync_owner", uid);
    synced = localPrefs();   // 对齐基线：后续推送只带变更键

    // watchlist：服务器空且本地非空 → 推本地；否则服务器覆盖本地
    if (wlR.items.length === 0 && getState().watchlist.length > 0 && (!owner || owner === uid)) {
      pushWatchlist();
    } else if (wlR.items.length > 0) {
      beginApply();
      try {
        loadWatchlistFrom(wlR.items.map((i) => ({
          symbol: i.symbol, name: i.name || i.symbol,
          groups: i.groups?.length ? i.groups : [i.group || "默认"],
          ts: i.ts ? Date.parse(i.ts) || Date.now() : Date.now(),
          notes: (i.notes ?? []).map((n) => ({ id: n.id, date: n.date, text: n.text })),
        })));
      } finally { endApply(); }
    }

    // cards：同 watchlist 策略
    if (cardsR.items.length === 0 && Object.keys(getState().cards).length > 0) {
      pushCards();
    } else if (cardsR.items.length > 0) {
      const prefs: CardPrefs = {};
      CARD_DEFS.forEach((c, i) => {
        const r = cardsR.items.find((x) => x.card_id === c.id);
        prefs[c.id] = {
          on: r ? r.enabled : true,
          mode: r?.mode === "detailed" ? "detailed" : "simple",
          order: r ? r.sort : c.id === "shareholders" ? 0.5 : i,
        };
      });
      beginApply();
      try { loadCardsFrom(prefs); } finally { endApply(); }
    }
  } catch {
    /* 拉取失败（离线/网络）：保持本地态，不打断使用 */
  }
}

/** boot 接线：本地变更 → 去抖推送；关页/切后台 → 冲刷；带 token 启动 → 静默拉取 */
export function initSync(): void {
  document.addEventListener("yc:local", (e) => queuePush((e as CustomEvent).detail as string));
  window.addEventListener("beforeunload", flushSync);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flushSync();
  });
  if (getToken()) void pullOnLogin();
}
