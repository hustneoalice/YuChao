import { req, ApiError } from '../api';
import { esc } from '../fmt';
import { getState } from '../store';
import { toast } from '../ui';
import './resonance.css';

type Op = 'any' | 'all';
type Stage = 'screen' | 'entry' | 'exit';
type Page = Stage | 'tracks' | 'watch' | 'events';
type Condition = { key: string; period: string; n: number | null };
type Group = { op: Op; conditions: Condition[] };
type Rule = { op: Op; mode: string; groups: Group[] };
type Stock = { symbol: string; name: string };
type Scope = { id?: string; name: string; groups: string[]; blocks: string[]; enabled: boolean };
type Strategy = Scope & {
  market: boolean;
  tracks: string[];
  screen: Rule;
  entry: Rule | null;
  exit: Rule | null;
  symbols: Stock[];
  push: boolean;
};
type Row = Stock & {
  sources: string[];
  open: number;
  close: number;
  above: boolean;
  strength: number;
  k: number;
  d: number;
  gap: number;
  narrow: number;
  hist: number;
  death: number | null;
};
type Result = { snapshot?: boolean; date: string; total: number; evaluated: number; items: Row[] };
type Signal = {
  name: string;
  symbol: string;
  stock: string;
  phase: string;
  signal: string;
  detail: string;
  quote_time: string;
  status: string;
};
type Config = {
  date: string | null;
  expected: string;
  catalog: Record<string, Record<string, [string, number | null]>>;
  blocks: { code: string; name: string; type: number }[];
  groups: string[];
  tracks: Scope[];
  strategies: Strategy[];
  events: Signal[];
};

const base = '/me/resonance';
const panel = () => document.getElementById('mon-resonance-panel')!;
const $ = <T extends HTMLElement = HTMLElement>(selector: string) => panel().querySelector<T>(selector)!;
const checked = (v: boolean) => (v ? ' checked' : '');
const options = (values: Record<string, string>, selected: string) =>
  Object.entries(values)
    .map(([key, name]) => `<option value="${esc(key)}"${key === selected ? ' selected' : ''}>${esc(name)}</option>`)
    .join('');
const btn = (id: string, name: string, primary = false) =>
  `<button class="hbtn${primary ? ' primary' : ''}" data-act="${id}">${name}</button>`;
const logic = { all: '全部满足', any: '任意满足' };
const periods = { D: '日线', '1': '1分钟', '5': '5分钟', '15': '15分钟', '30': '30分钟', '60': '60分钟' };
const tabs = {
  screen: '日线筛选',
  entry: '进场条件',
  exit: '离场条件',
  watch: '共振监控',
  tracks: '赛道管理',
  events: '信号记录',
};
const types: Record<string, string> = { 4: '行业', 2: '概念', 1: '地域', 9: '题材', 8: '风格', 6: '指数' };
let cfg: Config, draft: Strategy, track: Scope, page: Page, owner: string | undefined;
let result: Result | undefined;
let picked = new Set<string>();
let filter = '',
  sort = 'gap',
  blockQuery = '',
  blockType = '',
  busy = false;
let revision = 0;
let poll: number | undefined;
type Snapshot = { time: string; periods: Record<string, Pick<Row, 'k' | 'd' | 'hist' | 'above' | 'close'> | null> };
let live: Record<string, Snapshot | null> = {};

function makeRule(keys: string[], op: Op = 'all'): Rule {
  const specs = Object.assign({}, ...Object.values(cfg.catalog));
  return {
    op: 'all',
    mode: 'both',
    groups: [{ op, conditions: keys.map((key) => ({ key, period: 'D', n: specs[key][1] })) }],
  };
}
function newTrack(): Scope {
  return { name: '', blocks: [], groups: [], enabled: true };
}
function reset(s?: Strategy) {
  live = {};
  draft = s
    ? structuredClone(s)
    : {
        ...newTrack(),
        name: 'DKX 多头回调低吸',
        enabled: false,
        push: false,
        tracks: [],
        market: false,
        symbols: [],
        screen: makeRule(['long', 'kd_below', 'rising', 'narrow', 'gap']),
        entry: makeRule(['long', 'kd_gold']),
        exit: makeRule(['kd_death', 'dkx_death'], 'any'),
      };
  result = undefined;
  picked.clear();
  filter = '';
  blockQuery = '';
  blockType = '';
}
function errorText(err: unknown) {
  if (err instanceof ApiError && Array.isArray(err.detail))
    return err.detail[0]?.msg?.replace(/^Value error, /, '') || '请检查条件参数';
  return (err as Error).message;
}
function scopeHtml(scope: Scope, screening: boolean) {
  const labels = (keys: string[], kind: string) =>
    keys
      .map(
        (key) =>
          `<label><input type="checkbox" data-set="${kind}" value="${esc(key)}"${checked(scope.groups.includes(key))}>${esc(key)}</label>`,
      )
      .join('');
  return `<div class="rs-scope">
    ${
      screening
        ? `<div class="rs-row"><b>股票范围</b><label><input type="checkbox" id="rs-market"${checked(draft.market)}>全部 A 股</label>
      <span class="rs-note">多个范围取并集，重复股票只计算一次</span></div>`
        : ''
    }
    <fieldset ${screening && draft.market ? 'disabled' : ''}>
    ${
      screening
        ? `<div class="rs-row"><span>重点赛道</span>${cfg.tracks
            .filter((t) => t.enabled)
            .map(
              (t) =>
                `<label><input type="checkbox" data-set="tracks" value="${t.id}"${checked(draft.tracks.includes(t.id!))}>${esc(t.name)}</label>`,
            )
            .join('')}
      <button class="lnk" data-act="tracks">管理赛道</button></div>`
        : ''
    }
    ${cfg.groups.length ? `<div class="rs-row"><span>自选分组</span>${labels(cfg.groups, 'groups')}</div>` : ''}
    <div class="rs-row"><span>板块</span><select class="field" id="rs-type" aria-label="板块类型">${options({ '': '全部类型', ...types }, blockType)}</select>
      <input class="field" id="rs-search" placeholder="搜索行业、概念、题材…" aria-label="搜索板块" value="${esc(blockQuery)}">
      <span id="rs-count" class="rs-note"></span></div>
    <div id="rs-blocks"></div><div id="rs-chips" class="rs-row"></div>
    </fieldset></div>`;
}
function showBlocks() {
  const scope = page === 'tracks' ? track : draft;
  const data = cfg.blocks.filter(
    (b) => (!blockType || b.type === Number(blockType)) && b.name.includes(blockQuery.trim()),
  );
  $('#rs-count').textContent = `已选 ${scope.blocks.length} · 匹配 ${data.length}`;
  $('#rs-blocks').innerHTML =
    (blockQuery || blockType ? data : [])
      .map(
        (b) =>
          `<label><input type="checkbox" data-set="blocks" value="${esc(b.code)}"${checked(scope.blocks.includes(b.code))}>${esc(b.name)}<small>${types[b.type] || ''}</small></label>`,
      )
      .join('') || (blockQuery || blockType ? '<span class="rs-note">未找到匹配板块</span>' : '');
  $('#rs-chips').innerHTML = scope.blocks
    .map(
      (code) =>
        `<button class="rs-chip" data-remove="${esc(code)}">${esc(cfg.blocks.find((b) => b.code === code)?.name || code)} ×</button>`,
    )
    .join('');
}
function editor(stage: Stage) {
  const r = draft[stage] || makeRule([]);
  const screen = stage === 'screen';
  return `<div class="rs-row rs-head"><b>${tabs[stage]}</b>
    ${
      screen
        ? '<span class="rs-note">使用最新入库的前复权日线 · 已保存策略在交易日 18:30 自动筛选</span>'
        : `<select class="field" aria-label="提醒方式" id="rs-mode">${options({ both: '实时＋收线确认', live: '仅实时', close: '仅收线确认' }, r.mode)}</select>
    <span class="rs-note">每项单独选周期，收线确认仅使用各周期已收线数据。全部取消可关闭该方向。</span>`
    }
    ${r.groups.length > 1 ? `组间<select class="field" id="rs-op" aria-label="组间逻辑">${options(logic, r.op)}</select>` : ''}
    <span class="sp"></span>${btn('group', '＋ 条件组')}</div>
    ${r.groups
      .map(
        (g, i) => `<section class="rs-group">
      <div class="rs-row"><b>条件组 ${i + 1}</b><select class="field" data-op="${i}" aria-label="第${i + 1}组逻辑">${options(logic, g.op)}</select>
      <span class="rs-note">已选 ${g.conditions.length} 项</span><span class="sp"></span>
      <button class="lnk" data-clear="${i}">清空</button>${r.groups.length > 1 ? `<button class="lnk" data-drop="${i}">删除组</button>` : ''}</div>
      ${Object.entries(cfg.catalog)
        .map(
          ([title, list]) => `<div class="rs-ind"><strong>${title}</strong><div class="rs-grid">
        ${Object.entries(list)
          .map(([key, [label, n]]) => {
            const c = g.conditions.find((c) => c.key === key);
            const data = `data-index="${i}" data-key="${key}"`;
            return `<div class="rs-cond ${c ? 'selected' : ''}"><label><input type="checkbox" ${data}${checked(!!c)}>${label}</label>
            ${c && n != null ? `<input class="field" type="number" aria-label="${label}" min="${['gap', 'k_low'].includes(key) ? '0.01' : '1'}" max="100" step="${['gap', 'k_low'].includes(key) ? '0.01' : '1'}" value="${c.n}" ${data}>` : ''}
            ${c && !screen ? `<select class="field" aria-label="${label}周期" ${data}>${options(periods, c.period)}</select>` : ''}</div>`;
          })
          .join('')}</div></div>`,
        )
        .join('')}</section>`,
      )
      .join('')}`;
}
function results() {
  if (!result) return '';
  const r = result;
  return `<div class="rs-row rs-head"><b>${r.snapshot ? '收盘快照 · ' : ''}命中 ${r.items.length} 只</b><span class="rs-note">${esc(r.date || '暂无日线')} · 范围 ${r.total} 只 · 数据不足或缺当日行情 ${r.total - r.evaluated} 只</span></div>
    ${
      r.items.length
        ? `<div class="rs-row"><input class="field" id="rs-filter" aria-label="筛选结果" placeholder="搜索名称或代码" value="${esc(filter)}">
    <select class="field" id="rs-sort" aria-label="排序">${options({ gap: 'KD 距离从小到大', death: '死叉距今从小到大', strength: 'DKX 强度从高到低' }, sort)}</select>
    <span class="sp"></span>${btn('add', '加入监控列表', true)}<span id="rs-picked"></span></div><div id="rs-table" class="rs-table"></div>`
        : '<p class="rs-note">没有命中。请检查范围、行情日期或放宽筛选条件。</p>'
    }`;
}
function filtered() {
  return result!.items
    .filter((s) => (s.name + s.symbol).includes(filter.trim()))
    .sort((a, b) =>
      sort === 'gap'
        ? Math.abs(a.gap) - Math.abs(b.gap)
        : sort === 'strength'
          ? b.strength - a.strength
          : (a.death ?? 999) - (b.death ?? 999),
    );
}
function showRows() {
  const rows = filtered();
  $('#rs-picked').textContent = `已选 ${picked.size} 只`;
  $('#rs-table').innerHTML =
    `<table><thead><tr><th><input type="checkbox" id="rs-all" aria-label="全选当前结果"${checked(rows.length > 0 && rows.every((s) => picked.has(s.symbol)))}></th>
    <th>股票</th><th>来源</th><th>DKX 强度</th><th>K / D</th><th>D−K</th><th>连续收窄</th><th>死叉距今</th><th>K线 / MACD</th></tr></thead>
    <tbody>${rows
      .map(
        (
          s,
        ) => `<tr><td><input type="checkbox" aria-label="选择${esc(s.name)}" data-pick="${s.symbol}"${checked(picked.has(s.symbol))}></td>
    <td><button class="lnk" data-stock="${s.symbol}">${esc(s.name)} ${s.symbol}</button></td><td>${esc(s.sources.join('、') || '全市场')}</td>
    <td>${s.above ? '多头' : '非多头'} ${s.strength.toFixed(2)}%</td><td>${s.k.toFixed(2)} / ${s.d.toFixed(2)}</td>
    <td>${s.gap.toFixed(2)}</td><td>${s.narrow} 根</td><td>${s.death ?? '—'}</td>
    <td>${!s.open ? '—' : s.close > s.open ? '阳线' : s.close < s.open ? '阴线' : '平盘'} / ${s.hist > 0 ? '红柱' : s.hist < 0 ? '绿柱' : '零轴'}</td></tr>`,
      )
      .join('')}</tbody></table>`;
}
function conditionName(key: string) {
  return Object.entries(cfg.catalog).find(([, list]) => list[key])?.[0] || '';
}
function summary(r: Rule | null) {
  const specs = Object.assign({}, ...Object.values(cfg.catalog));
  return (
    r?.groups
      .map(
        (g) =>
          '（' +
          g.conditions
            .map(
              (c) =>
                periods[c.period as keyof typeof periods] +
                ' ' +
                conditionName(c.key) +
                ' ' +
                specs[c.key][0].replace('N', String(c.n)),
            )
            .join(g.op === 'all' ? ' 且 ' : ' 或 ') +
          '）',
      )
      .join(r.op === 'all' ? ' 且 ' : ' 或 ') || '未设置'
  );
}
function liveTable() {
  if (!draft.symbols.length || !draft.id) return '';
  return `<div class="rs-table"><table><thead><tr><th>股票</th><th>最近报价</th><th>周期</th><th>价格</th><th>DKX</th><th>K / D</th><th>MACD 柱</th></tr></thead>
    <tbody>${draft.symbols
      .map((s) => {
        const snap = live[s.symbol];
        const head = `<td>${esc(s.name)} ${s.symbol}</td><td>${esc(snap?.time || '—')}</td>`;
        if (!snap) return `<tr>${head}<td colspan="5">暂无计算记录</td></tr>`;
        return Object.entries(snap.periods)
          .map(
            ([p, v]) =>
              `<tr>${head}<td>${periods[p as keyof typeof periods]}</td>${
                v
                  ? `<td>${v.close.toFixed(2)}</td><td>${v.above ? '多头' : '非多头'}</td>
         <td>${v.k.toFixed(2)} / ${v.d.toFixed(2)}</td><td>${v.hist.toFixed(4)}</td>`
                  : '<td colspan="4">等待有效行情或历史数据</td>'
              }</tr>`,
          )
          .join('');
      })
      .join('')}</tbody></table></div>`;
}
async function refreshStatus() {
  if (!panel().offsetWidth || document.hidden || busy || !owner || owner !== getState().user?.id) return;
  const gen = revision,
    id = draft.id;
  try {
    if (page === 'events') {
      const data = await req<Signal[]>(base + '/events');
      if (gen === revision && page === 'events') {
        cfg.events = data;
        $('.rs-main').innerHTML = events();
      }
    } else if (page === 'watch' && id) {
      const data = await req<Record<string, Snapshot | null>>(base + '/live/' + id);
      if (gen === revision && page === 'watch' && id === draft.id) {
        live = data;
        const x = $('#rs-live .rs-table')?.scrollLeft || 0,
          y = $('#rs-live .rs-table')?.scrollTop || 0;
        $('#rs-live').innerHTML = liveTable();
        $('#rs-live .rs-table')?.scrollTo(x, y);
      }
    }
  } catch {
    /* 保留带时间戳的上一次记录 */
  }
}
function watch() {
  return `<div class="rs-watch"><div class="rs-row"><b>当前策略 · ${draft.symbols.length} 只</b>
    <label><input type="checkbox" id="rs-enabled"${checked(draft.enabled)}>启用监控</label>
    <label><input type="checkbox" id="rs-push"${checked(draft.push)}>推送飞书</label></div>
    <p class="rs-note">交易时段每 5 秒尝试检查，行情延迟或历史不足时跳过。开启推送需在设置中配置飞书。调整赛道不会移除已加入的股票。</p>
    <div class="rs-row"><button class="lnk" data-act="entry">进场</button>${summary(draft.entry)}</div>
    <div class="rs-row"><button class="lnk" data-act="exit">离场</button>${summary(draft.exit)}</div>
    <div class="rs-row">${draft.symbols.map((s) => `<button class="rs-chip" data-unwatch="${s.symbol}">${esc(s.name)} ${s.symbol} ×</button>`).join('') || '在日线筛选中勾选股票并加入监控。'}</div>
    <div class="rs-row">${btn('save', '保存并应用', true)}<span class="rs-note">保存后生效，点击股票旁的 × 可移除。</span></div></div>
    <div id="rs-live">${liveTable()}</div><h3>已保存策略</h3>${
      cfg.strategies
        .map(
          (s) => `<div class="rs-row rs-item"><b>${esc(s.name)}</b>
    <span>${s.enabled ? '监控已开启' : '未开启'} · ${s.symbols.length} 只 · ${s.push ? '飞书' : '仅记录'}</span><span class="sp"></span>
    <button class="lnk" data-open="${s.id}">编辑</button><button class="lnk" data-delete="${s.id}">删除</button></div>`,
        )
        .join('') || '<p class="rs-note">暂无已保存策略</p>'
    }`;
}
function tracks() {
  return `<div class="rs-row"><input class="field" id="rs-track" maxlength="60" placeholder="赛道名称" aria-label="赛道名称" value="${esc(track.name)}">
    <label><input type="checkbox" id="rs-track-on"${checked(track.enabled)}>启用</label>${btn('saveTrack', track.id ? '更新赛道' : '保存赛道', true)}${btn('newTrack', '新建')}</div>
    ${scopeHtml(track, false)}
    ${cfg.tracks
      .map(
        (
          t,
        ) => `<div class="rs-row rs-item"><b>${esc(t.name)}</b><span>${t.enabled ? '已启用' : '已暂停'} · ${t.blocks.length} 个板块 · ${t.groups.length} 个分组</span><span class="sp"></span>
      <button class="lnk" data-edit="${t.id}">编辑</button><button class="lnk" data-delete="${t.id}">删除</button></div>`,
      )
      .join('')}`;
}
function events() {
  const names: Record<string, string> = {
    local: '仅记录',
    pending: '待推送',
    sending: '发送中',
    sent: '已推送',
    failed: '失败待重试',
    unconfigured: '未配置飞书',
    cancelled: '已取消',
    expired: '已过期',
  };
  return (
    `<div class="rs-row"><b>最近 100 条信号</b><span class="rs-note">记录条件变化，不代表实际持仓</span></div>` +
    (cfg.events
      .map(
        (
          e,
        ) => `<div class="rs-item"><div class="rs-row"><b>${esc(e.stock)} ${e.symbol}</b><strong>${esc(e.phase)} · ${esc(e.signal)}</strong>
    ${esc(e.name)}<span class="sp"></span>${esc(e.quote_time)} · ${names[e.status]}</div><span class="rs-note">${esc(e.detail)}</span></div>`,
      )
      .join('') || '<p class="rs-note">还没有触发记录。监控开启后，此处会自动刷新。</p>')
  );
}

function render() {
  const p = panel();
  p.innerHTML = `<div class="rs-wrap">
    <div class="rs-row rs-top"><select class="field" id="rs-select" aria-label="切换策略">${options({ '': '新策略', ...Object.fromEntries(cfg.strategies.map((s) => [s.id!, s.name])) }, draft.id || '')}</select>
    <input id="rs-name" class="field" aria-label="策略名称" maxlength="60" value="${esc(draft.name)}">
    ${btn('new', '新建')}${btn('copy', '复制')}${btn('save', '保存策略', true)}
    <span class="sp"></span><span class="rs-note">${draft.symbols.length} 只 · ${draft.enabled ? '启用监控' : '监控关闭'} · 保存后生效</span></div>
    <div class="rs-tabs">${Object.entries(tabs)
      .map(([key, name]) => `<button aria-pressed="${page === key}" data-act="${key}">${name}</button>`)
      .join('')}</div>
    <div class="rs-main">${
      page === 'tracks'
        ? tracks()
        : page === 'events'
          ? events()
          : page === 'watch'
            ? watch()
            : (page === 'screen'
                ? `<div class="rs-date ${!cfg.date || cfg.date < cfg.expected ? 'late' : ''}">日线截至 ${esc(cfg.date || '暂无数据')}${!cfg.date || cfg.date < cfg.expected ? ' · 未更新到 ' + esc(cfg.expected) + '，以下结果仅供历史参考' : ''}</div>` +
                  scopeHtml(draft, true)
                : '') +
              editor(page) +
              (page === 'screen'
                ? `<div class="rs-row rs-scan">${btn('scan', '开始筛选', true)}${draft.id ? btn('snapshot', '查看上次收盘快照') : ''}<span class="rs-note">十字星与零柱不计入同色。</span></div><div id="rs-results">${results()}</div>`
                : '<p class="rs-note">同一信号持续成立只提醒一次，盘中触发后可能失效。不同周期的同一条件可以分组添加。</p>')
    }</div></div>`;
  if ($('#rs-blocks')) showBlocks();
  if ($('#rs-table')) showRows();
}
function go(next: Page) {
  page = next;
  blockQuery = '';
  blockType = '';
  render();
  panel().scrollTop = 0;
  void refreshStatus();
}
function change(el: HTMLInputElement) {
  const d = el.dataset;
  if (el.id === 'rs-select') {
    reset(cfg.strategies.find((s) => s.id === el.value));
    go(page);
    return;
  }
  if (el.id === 'rs-name') {
    draft.name = el.value;
    return;
  }
  if (el.id === 'rs-track') {
    track.name = el.value;
    return;
  }
  if (el.id === 'rs-track-on') {
    track.enabled = el.checked;
    return;
  }
  if (el.id === 'rs-enabled') {
    draft.enabled = el.checked;
    render();
    return;
  }
  if (el.id === 'rs-push') {
    draft.push = el.checked;
    return;
  }
  if (el.id === 'rs-type') {
    blockType = el.value;
    showBlocks();
    return;
  }
  if (el.id === 'rs-sort') {
    sort = el.value;
    showRows();
    return;
  }
  if (d.pick || el.id === 'rs-all') {
    const codes = d.pick ? [d.pick] : filtered().map((s) => s.symbol);
    for (const code of codes) el.checked ? picked.add(code) : picked.delete(code);
    if (d.pick) {
      $('#rs-picked').textContent = `已选 ${picked.size} 只`;
      $<HTMLInputElement>('#rs-all').checked = filtered().every((x) => picked.has(x.symbol));
    } else showRows();
    return;
  }
  if (page === 'screen') {
    result = undefined;
    picked.clear();
    $('#rs-results')?.replaceChildren();
  }
  if (el.id === 'rs-market') {
    draft.market = el.checked;
    render();
    return;
  }
  if (d.set) {
    const scope = page === 'tracks' ? track : draft;
    const list = d.set === 'tracks' ? draft.tracks : scope[d.set as 'groups' | 'blocks'];
    if (el.checked) list.push(el.value);
    else list.splice(list.indexOf(el.value), 1);
    if (d.set === 'blocks') showBlocks();
    else render();

    return;
  }
  const stage = page as Stage;
  const rule = (draft[stage] ??= makeRule([]));
  if (el.id === 'rs-mode') rule.mode = el.value;
  else if (el.id === 'rs-op') rule.op = el.value as Op;
  else if (d.op) rule.groups[+d.op].op = el.value as Op;
  else if (d.key) {
    const g = rule.groups[Number(d.index)],
      key = d.key;
    const c = g.conditions.find((x) => x.key === key);
    if (el.type === 'checkbox') {
      if (el.checked)
        g.conditions.push({ key, period: 'D', n: Object.assign({}, ...Object.values(cfg.catalog))[key][1] });
      else g.conditions = g.conditions.filter((x) => x.key !== key);
    } else if (c && el.type === 'number') {
      c.n = Number(el.value);
      return;
    } else if (c) c.period = el.value;
  }
  render();
}
function payload() {
  const { id, ...body } = structuredClone(draft);
  if (!body.name.trim()) throw Error('请填写策略名称');
  for (const k of ['screen', 'entry', 'exit'] as const) {
    const r = body[k];
    if (!r) continue;
    for (const g of r.groups)
      for (const c of g.conditions) {
        if (
          c.n != null &&
          (!(c.n > 0 && c.n <= 100) || (!['gap', 'k_low'].includes(c.key) && !Number.isInteger(c.n)))
        )
          throw Error('参数应大于 0 且不超过 100，根数请填写整数');
      }
    r.groups = r.groups.filter((g) => g.conditions.length);
    if (!r.groups.length) {
      if (k === 'screen') throw Error('请至少勾选一项日线筛选条件');
      body[k] = null;
    }
  }
  return body;
}
async function action(el: HTMLButtonElement, gen: number) {
  const d = el.dataset,
    id = d.act;
  if (id && Object.hasOwn(tabs, id)) {
    go(id as Page);
    return;
  }
  if (d.stock) {
    const item = result?.items.find((x) => x.symbol === d.stock);
    document.dispatchEvent(
      new CustomEvent('yc:open-stock', {
        detail: { symbol: d.stock, name: item?.name, from: { page: 'monitor', label: '共振选股' } },
      }),
    );
    return;
  }
  if (id === 'new') {
    reset();
    go('screen');
    return;
  }
  if (id === 'copy') {
    draft.id = undefined;
    draft.name = draft.name.slice(0, 56) + ' 副本';
    draft.enabled = false;
    draft.push = false;
    render();
    return;
  }
  if (d.open) {
    reset(cfg.strategies.find((x) => x.id === d.open));
    go('watch');
    return;
  }
  if (d.remove) {
    const s = page === 'tracks' ? track : draft;
    s.blocks = s.blocks.filter((x) => x !== d.remove);
    if (page === 'screen') {
      result = undefined;
      picked.clear();
    }
    render();
    return;
  }
  if (d.unwatch) {
    draft.symbols = draft.symbols.filter((s) => s.symbol !== d.unwatch);
    if (!draft.symbols.length) draft.enabled = false;
    render();
    return;
  }
  if (id === 'newTrack' || d.edit) {
    track = structuredClone(cfg.tracks.find((t) => t.id === d.edit) || newTrack());
    go('tracks');
    return;
  }
  if (id === 'group' || d.drop || d.clear) {
    const r = (draft[page as Stage] ??= makeRule([]));
    if (id === 'group') {
      if (r.groups.length >= 8) throw Error('每个阶段最多 8 组');
      r.groups.push({ op: 'all', conditions: [] });
    }
    if (d.drop) r.groups.splice(+d.drop, 1);
    if (d.clear) r.groups[+d.clear].conditions = [];
    if (page === 'screen') {
      result = undefined;
      picked.clear();
    }
    render();
    if (id === 'group') panel().querySelector('.rs-group:last-of-type')?.scrollIntoView({ block: 'nearest' });
    return;
  }
  if (id === 'add') {
    if (!picked.size) throw Error('请先勾选股票');
    const stocks = new Map(draft.symbols.map((s) => [s.symbol, s]));
    for (const { symbol, name } of result!.items) if (picked.has(symbol)) stocks.set(symbol, { symbol, name });
    if (stocks.size > 500) throw Error('一条策略最多监控 500 只，请减少选择');
    draft.symbols = [...stocks.values()];
    draft.enabled = !!(draft.entry || draft.exit);
    go('watch');
    toast('已加入待保存列表，请核对条件后保存并应用');
    return;
  }
  if (!d.delete && !['scan', 'snapshot', 'save', 'saveTrack'].includes(id || '')) return;
  if (d.delete && !confirm('确定删除？此前的信号记录会保留。')) return;
  busy = true;
  const p = panel();
  p.inert = true;
  el.textContent = id === 'scan' ? '正在计算…' : '处理中…';
  try {
    if (id === 'snapshot') {
      const data = await req<Result | null>(base + '/close/' + draft.id);
      if (gen !== revision) return;
      if (!data) throw Error('还没有这套策略的收盘快照，可以先手动筛选');
      result = { ...data, snapshot: true };
      picked.clear();
      filter = '';
      render();
      $('.rs-scan').scrollIntoView({ block: 'nearest' });
      return;
    }
    if (id === 'scan') {
      const body = payload();
      if (!body.market && !body.blocks.length && !body.groups.length && !body.tracks.length)
        throw Error('请选择赛道、板块、自选分组或全部 A 股');
      const data = await req<Result>(base + '/scan', {
        method: 'POST',
        body: { ...body, enabled: false, symbols: [] },
      });
      if (gen !== revision) return;
      result = data;
      cfg.date = data.date;
      picked.clear();
      filter = '';
      render();
      panel().scrollTop += $('.rs-scan').getBoundingClientRect().top - panel().getBoundingClientRect().top - 10;
      return;
    }
    const isTrack = d.delete ? page === 'tracks' : id === 'saveTrack';
    const kind = isTrack ? 'tracks' : 'strategies';
    const key = d.delete || (isTrack ? track.id : draft.id);
    const { id: ignored, ...trackBody } = track;
    if (!d.delete && isTrack && !track.name.trim()) throw Error('请填写赛道名称');
    const data = await req<Strategy>(base + '/' + kind + (key ? '/' + key : ''), {
      method: d.delete ? 'DELETE' : key ? 'PUT' : 'POST',
      body: d.delete ? undefined : isTrack ? trackBody : payload(),
    });
    if (gen !== revision) return;
    if (isTrack) {
      cfg.tracks = cfg.tracks.filter((t) => t.id !== key);
      if (!d.delete) cfg.tracks.unshift(data);
      else draft.tracks = draft.tracks.filter((t) => t !== key);
      track = newTrack();
      result = undefined;
      picked.clear();
      blockQuery = '';
      blockType = '';
    } else {
      cfg.strategies = cfg.strategies.filter((s) => s.id !== key);
      if (!d.delete) {
        cfg.strategies.unshift(data);
        draft = structuredClone(data);
      } else if (key === draft.id) reset();
    }
    toast(
      d.delete
        ? '已删除'
        : isTrack
          ? '赛道已保存'
          : draft.enabled
            ? '策略已保存，监控已开启'
            : '策略已保存，监控未开启',
    );
  } finally {
    if (gen === revision) {
      busy = false;
      p.inert = false;
      render();
      void refreshStatus();
    }
  }
}

export async function loadResonance() {
  const p = panel();
  if (owner && owner === getState().user?.id && p.querySelector('.rs-wrap')) {
    void refreshStatus();
    return;
  }
  const gen = ++revision;
  window.clearInterval(poll);
  owner = getState().user?.id;
  busy = false;
  p.inert = false;
  p.textContent = owner ? '正在读取共振策略…' : '请先登录，再配置个人赛道与共振监控。';
  if (!owner) return;
  try {
    const data = await req<Config>(base);
    if (gen !== revision || owner !== getState().user?.id) return;
    cfg = data;
    reset(cfg.strategies[0]);
    track = newTrack();
    go('screen');
    p.oninput = (e) => {
      const el = e.target as HTMLInputElement;
      if (el.id === 'rs-search') {
        blockQuery = el.value;
        showBlocks();
      }
      if (el.id === 'rs-filter') {
        filter = el.value;
        showRows();
      }
      if (el.id === 'rs-name') draft.name = el.value;
      if (el.id === 'rs-track') track.name = el.value;
    };
    p.onchange = (e) => {
      const el = e.target as HTMLInputElement;
      if (!['rs-filter', 'rs-search'].includes(el.id)) change(el);
    };
    p.onclick = (e) => {
      const b = (e.target as HTMLElement).closest('button');
      if (!busy && b) void action(b, gen).catch((err) => toast(errorText(err)));
    };
    poll = window.setInterval(refreshStatus, 5000);
  } catch (err) {
    if (gen === revision) p.textContent = errorText(err);
  }
}
