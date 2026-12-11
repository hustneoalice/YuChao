/* 多股票任务编辑器；所有配置和分组成员以当前账户云端数据为准。 */
import { meApi, type MonitorTask, type MonitorTaskInput, type WatchItem } from '../api';
import { esc } from '../fmt';
import { allWatchGroups, getState } from '../store';
import { stockSearch } from '../searchbox';
import { toast } from '../ui';

const ruleNames = { kd: 'KD 金叉 · 日线9/3/3', dkx: 'DKX 金叉 · 日线20/10', macd: 'MACD 背离 · 日线' };
let tasks: MonitorTask[] = [];
let watchlist: WatchItem[] = [];
let groups: string[] = [];
let webhook = false;
let owner: string | undefined;
let generation = 0;
let editing = false;
let selected = new Map<string, { symbol: string; name: string }>();
let draftId: string | null = null;
const bare = (s: string): string => s.replace(/\D/g, '').slice(-6);

function render(): void {
  const panel = document.getElementById('mon-task-panel');
  if (!panel) return;
  panel.innerHTML = `<div class="phead2"><h3>监控任务</h3><span class="sub">${tasks.length}/20条</span><span class="sp"></span><button class="hbtn" id="mt-refresh">刷新</button><button class="hbtn primary" id="mt-create">新建任务</button></div>
    <div class="mon-hint"><span>一条规则监控多只股票，或动态跟随多个自选分组。</span><span>交易时段每30秒检查，逐只判断和去重；同轮多只命中合并推送，超过20条分批。</span></div>
    ${webhook ? '' : '<div class="mt-channel"><span class="tag warn">尚未配置飞书通道，任务可保存，配置后才能推送。</span><button class="lnk" id="mt-channel">去配置</button></div>'}
    <div id="mt-editor" style="display:none"></div>
    <div class="mon-table" id="mt-list">${tasks.length ? `<table><thead><tr><th>任务</th><th>规则</th><th>范围</th><th>状态</th><th>最近推送</th><th>操作</th></tr></thead><tbody>${tasks.map(task => {
      const event = task.last_delivery;
      const delivery = event ? `${event.status === 'sent' ? '已推送' : event.status === 'failed' ? '失败，待重试' : '发送中'} · ${new Date(event.updated_at * 1000).toLocaleString('zh-CN', { hour12: false })}` : '暂无记录';
      return `<tr><td><b>${esc(task.name)}</b></td><td>${ruleNames[task.rule]}</td>
        <td>${task.source === 'group' ? '自选分组 · ' + esc((task.groups?.length ? task.groups : [task.group]).join('、')) : '手动选股'} · ${task.member_count}只<div class="sub">${esc(task.members.slice(0, 5).map(m => m.name || m.symbol).join('、'))}${task.member_count > 5 ? ' 等' : ''}</div></td>
        <td>${!task.enabled ? '已暂停' : !task.member_count ? '空组，等待成员' : '已启用'}<div class="sub">${task.push ? '飞书推送开启' : '飞书推送关闭'}</div></td>
        <td class="sub">${esc(delivery)}</td><td><div class="mon-actions"><button class="lnk" data-mt-edit="${task.id}">编辑</button><button class="lnk" data-mt-toggle="${task.id}">${task.enabled ? '暂停' : '启用'}</button><button class="lnk" data-mt-delete="${task.id}">删除</button></div></td></tr>`;
    }).join('')}</tbody></table>` : '<div class="empty"><b>还没有监控任务</b><span>创建一条KD金叉任务，选择多只股票或一个自选分组。</span></div>'}</div>`;
  document.getElementById('mt-create')!.onclick = () => openEditor();
  document.getElementById('mt-refresh')!.onclick = () => void loadMonitorTasks();
  document.getElementById('mt-channel')?.addEventListener('click', () => document.dispatchEvent(new CustomEvent('yc:goto-settings', { detail: 'feishu' })));
  document.getElementById('mt-list')!.onclick = async e => {
    const button = (e.target as HTMLElement).closest<HTMLButtonElement>('[data-mt-edit],[data-mt-toggle],[data-mt-delete]');
    if (!button) return;
    const id = button.dataset.mtEdit || button.dataset.mtToggle || button.dataset.mtDelete;
    const task = tasks.find(t => t.id === id);
    if (!task) return;
    if (button.dataset.mtEdit) { openEditor(task); return; }
    if (button.dataset.mtDelete && !confirm(`删除“${task.name}”？任务将停止，历史推送记录保留。`)) return;
    button.disabled = true;
    try {
      if (button.dataset.mtDelete) await meApi.deleteMonitorTask(task.id);
      else await meApi.updateMonitorTask(task.id, { ...task, enabled: !task.enabled });
      await loadMonitorTasks();
    } catch (err) { toast((err as Error).message || '操作失败'); button.disabled = false; }
  };
}

function renderSelection(): void {
  const chips = document.getElementById('mt-selected');
  if (chips) chips.innerHTML = `<span class="sub">已选${selected.size}只</span>` + [...selected.values()].map(s => `<button type="button" class="hbtn" data-mt-remove="${s.symbol}">${esc(s.name || s.symbol)} ${s.symbol} ×</button>`).join('');
  document.querySelectorAll<HTMLInputElement>('[data-mt-stock]').forEach(cb => { cb.checked = selected.has(cb.dataset.mtStock!); });
}

function openEditor(task?: MonitorTask): void {
  const editor = document.getElementById('mt-editor')!;
  editing = true;
  draftId = task?.id || null;
  selected = new Map((task?.symbols || []).map(s => [bare(s.symbol), { ...s, symbol: bare(s.symbol) }]));
  const names = [...new Set([...groups, ...allWatchGroups(), ...(task?.groups?.length ? task.groups : task?.group ? [task.group] : [])])];
  editor.style.display = 'block';
  (document.getElementById('mt-create') as HTMLButtonElement).disabled = true;
  (document.getElementById('mt-refresh') as HTMLButtonElement).disabled = true;
  editor.innerHTML = `<form id="mt-form" class="mt-form">
    <div class="phead2"><h3>${task ? '编辑任务' : '新建监控任务'}</h3><span class="sp"></span><button type="button" class="hbtn" id="mt-cancel">取消</button></div>
    <div class="mt-fields">
      <label>任务名称<input class="field" id="mt-name" required maxlength="60" value="${esc(task?.name || '')}" placeholder="例如：重点股票KD金叉"></label>
      <label>监控规则<select class="field" id="mt-rule">${Object.entries(ruleNames).map(([key, name]) => `<option value="${key}"${task?.rule === key ? ' selected' : ''}>${name}</option>`).join('')}</select></label>
      <label>股票来源<select class="field" id="mt-source"><option value="symbols">手动多选股票</option><option value="group"${task?.source === 'group' ? ' selected' : ''}>动态监控多个自选分组</option></select></label>
      <div id="mt-group-fields"><span>选择自选分组（可多选，最多20个）</span><div class="mt-watchlist" id="mt-groups">${names.map(g => `<label class="mon-push-toggle"><input type="checkbox" data-mt-group="${esc(g)}"${(task?.groups?.length ? task.groups : task?.group ? [task.group] : []).includes(g) ? ' checked' : ''}>${esc(g)}</label>`).join('')}</div><p class="sub">取所选分组的股票并集，重复股票只监控一次。自动跟随云端成员增减，仅监控A股；空组不扫描。重命名或删除分组后请重新选择。</p><div class="sub" id="mt-group-count"></div></div>
      <div id="mt-symbol-fields"><label>搜索并添加股票<input class="field" id="mt-search" placeholder="代码 / 名称，点击结果可连续添加" autocomplete="off"></label><div id="mt-search-list" class="mt-search-list"></div><div class="mon-actions" id="mt-selected"></div>
        <details><summary>从云端自选中多选（${watchlist.length}只）</summary><div class="mt-watchlist">${watchlist.map(w => `<label class="mon-push-toggle"><input type="checkbox" data-mt-stock="${bare(w.symbol)}">${esc(w.name)} ${bare(w.symbol)}</label>`).join('') || '<span class="sub">云端暂无自选，可直接搜索添加。</span>'}</div></details>
      </div>
      <div class="mon-actions"><label class="mon-push-toggle"><input type="checkbox" id="mt-enabled"${!task || task.enabled ? ' checked' : ''}>启用任务</label><label class="mon-push-toggle"><input type="checkbox" id="mt-push"${!task || task.push ? ' checked' : ''}>推送飞书</label></div>
      <p class="sub">日线盘中计算，信号可能变化。同一任务每只股票每种信号每日提醒一次；不同任务独立记录。</p>
      <div class="mon-actions"><button type="submit" class="hbtn primary" id="mt-save">保存任务</button><span class="sub" id="mt-error" role="alert"></span></div>
    </div></form>`;
  document.getElementById('mt-cancel')!.onclick = () => { editing = false; editor.style.display = 'none'; (document.getElementById('mt-create') as HTMLButtonElement).disabled = false; (document.getElementById('mt-refresh') as HTMLButtonElement).disabled = false; };
  const source = document.getElementById('mt-source') as HTMLSelectElement;
  const chosenGroups = (): string[] => [...editor.querySelectorAll<HTMLInputElement>('[data-mt-group]:checked')].map(cb => cb.dataset.mtGroup!);
  const updateSource = (): void => {
    const dynamic = source.value === 'group';
    document.getElementById('mt-group-fields')!.style.display = dynamic ? 'block' : 'none';
    document.getElementById('mt-symbol-fields')!.style.display = dynamic ? 'none' : 'block';
    document.getElementById('mt-group-count')!.textContent = `当前云端成员 ${new Set(watchlist.filter(w => (w.groups || [w.group]).some(g => chosenGroups().includes(g))).map(w => bare(w.symbol))).size} 只`;
  };
  source.onchange = updateSource;
  editor.querySelectorAll<HTMLInputElement>('[data-mt-group]').forEach(cb => { cb.onchange = updateSource; });
  updateSource();
  stockSearch({ input: document.getElementById('mt-search') as HTMLInputElement, list: document.getElementById('mt-search-list')!, kinds: ['stock'], limit: 8,
    onPick: stock => { selected.set(bare(stock.symbol), { symbol: bare(stock.symbol), name: stock.name || stock.symbol }); renderSelection(); } });
  document.getElementById('mt-selected')!.onclick = e => {
    const button = (e.target as HTMLElement).closest<HTMLElement>('[data-mt-remove]');
    if (button) { selected.delete(button.dataset.mtRemove!); renderSelection(); }
  };
  editor.querySelectorAll<HTMLInputElement>('[data-mt-stock]').forEach(cb => { cb.onchange = () => {
    const sym = cb.dataset.mtStock!;
    if (cb.checked) selected.set(sym, { symbol: sym, name: watchlist.find(w => bare(w.symbol) === sym)?.name || sym });
    else selected.delete(sym);
    renderSelection();
  }; });
  renderSelection();
  const uid = getState().user?.id;
  (document.getElementById('mt-form') as HTMLFormElement).onsubmit = async e => {
    e.preventDefault();
    const error = document.getElementById('mt-error')!;
    const data: MonitorTaskInput = {
      name: (document.getElementById('mt-name') as HTMLInputElement).value.trim(),
      source: source.value as MonitorTaskInput['source'], group: source.value === 'group' ? chosenGroups()[0] || '' : '',
      groups: source.value === 'group' ? chosenGroups() : [],
      symbols: source.value === 'symbols' ? [...selected.values()] : [],
      rule: (document.getElementById('mt-rule') as HTMLSelectElement).value as MonitorTaskInput['rule'],
      enabled: (document.getElementById('mt-enabled') as HTMLInputElement).checked,
      push: (document.getElementById('mt-push') as HTMLInputElement).checked,
    };
    if (data.source === 'group' && (!data.groups?.length || data.groups.length > 20)) { error.textContent = '请选择1～20个自选分组'; return; }
    if (!data.name || (data.source === 'symbols' && !data.symbols.length)) { error.textContent = '请填写任务名称并至少选择一只股票'; return; }
    if (getState().user?.id !== uid) { error.textContent = '账户已变化，请重新打开任务'; return; }
    const button = document.getElementById('mt-save') as HTMLButtonElement; button.disabled = true;
    try {
      if (draftId) await meApi.updateMonitorTask(draftId, data); else await meApi.createMonitorTask(data);
      editing = false; toast('监控任务已保存'); await loadMonitorTasks();
    } catch (err) { error.textContent = (err as Error).message || '保存失败'; }
    finally { button.disabled = false; }
  };
  document.getElementById('mt-name')!.focus();
}

export async function loadMonitorTasks(): Promise<void> {
  const panel = document.getElementById('mon-task-panel');
  if (!panel) return;
  const uid = getState().user?.id;
  if (uid !== owner) { editing = false; tasks = []; watchlist = []; selected.clear(); owner = uid; }
  if (editing) return;
  const gen = ++generation;
  if (!uid) { panel.innerHTML = '<div class="empty"><b>登录后创建监控任务</b><span>一条规则可监控多只股票或多个自选分组，关闭页面仍可后台运行。</span></div>'; return; }
  try {
    const [data, channel] = await Promise.all([meApi.monitorTasks(), meApi.feishu()]);
    if (uid !== getState().user?.id || gen !== generation || editing) return;
    tasks = data.items; groups = data.groups; watchlist = data.watchlist; webhook = channel.webhook_set; render();
  } catch (e) {
    if (uid === getState().user?.id && gen === generation) {
      panel.innerHTML = `<div class="empty"><b>任务读取失败</b><span>${esc((e as Error).message)}</span><button class="hbtn" id="mt-retry">重试</button></div>`;
      document.getElementById('mt-retry')!.onclick = () => void loadMonitorTasks();
    }
  }
}

export function initMonitorTasks(): void {
  setInterval(() => {
    const panel = document.getElementById('mon-task-panel');
    if (!document.hidden && panel && panel.offsetParent !== null && !editing) void loadMonitorTasks();
  }, 30_000);
}
