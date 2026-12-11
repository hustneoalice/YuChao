/* 全市场策略：复用既有飞书策略配置与调度，只迁移管理入口。 */
import { meApi, type LiangdianOut } from '../api';
import { esc, fmtChg, fmtP } from '../fmt';
import { getState } from '../store';
import { toast } from '../ui';
import { parsePushTimes } from '../monitor-schedule';

let generation = 0;
let scanning = false;
let result: LiangdianOut | null = null;

function renderResults(): void {
  const node = document.getElementById('ms-results');
  if (!node || !result) return;
  const status = document.getElementById('ms-scan-status');
  if (result.status === 'waiting') {
    if (status) status.textContent = '数据准备中';
    node.innerHTML = `<div class="empty"><b>全市场指标尚未就绪</b><span>${esc(result.message || '请稍后重试。')}</span></div>`;
    return;
  }
  if (status) status.textContent = `命中 ${result.total} 只 · 数据截至 ${result.as_of || '—'}${result.provisional ? ' · 盘中暂态' : ' · 日线结果'}`;
  node.innerHTML = result.items.length ? `<table><thead><tr><th>代码</th><th>名称</th><th class="n">价格</th><th class="n">涨跌幅</th><th class="n">趋势柱线</th><th></th></tr></thead><tbody>${result.items.map(r => `<tr>
    <td class="mono">${esc(r.symbol)}</td><td><button class="lnk" data-ms-open="${esc(r.symbol)}">${esc(r.name || r.symbol)}</button></td>
    <td class="num">${fmtP(r.close, r.symbol)}</td><td class="num">${r.pct_chg == null ? '—' : fmtChg(r.pct_chg) + '%'}</td>
    <td class="num">${r.trend_value == null ? '—' : r.trend_value.toFixed(2)}</td>
    <td><button class="hbtn" data-ms-add="${esc(r.symbol)}">加入个股监控</button></td></tr>`).join('')}</tbody></table>`
    : '<div class="empty"><b>当前没有命中标的</b><span>趋势柱线当日上穿零轴且中线强势时才会入选，无命中不推送。</span></div>';
}

async function scan(): Promise<void> {
  if (scanning || !getState().user) return;
  const uid = getState().user!.id;
  const gen = generation;
  const status = document.getElementById('ms-scan-status');
  const button = document.getElementById('ms-scan') as HTMLButtonElement | null;
  scanning = true;
  if (button) button.disabled = true;
  if (status) status.textContent = '正在计算全市场策略…';
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 60_000);
  try {
    const data = await meApi.scanLiangdian(controller.signal);
    if (uid !== getState().user?.id || gen !== generation) return;
    result = data;
    renderResults();
  } catch (e) {
    if (status && gen === generation) status.textContent = controller.signal.aborted ? "计算超时，首次全市场计算较慢，请稍后重试" : `计算失败：${(e as Error).message}`;
  } finally {
    clearTimeout(timer);
    scanning = false;
    if (button) button.disabled = false;
  }
}

export async function loadMonitorStrategies(): Promise<void> {
  const panel = document.getElementById('mon-strategy-panel');
  if (!panel) return;
  const gen = ++generation;
  result = null;
  if (!getState().user) {
    panel.innerHTML = '<div class="empty"><b>登录后管理全市场策略</b><span>两点乾坤、核心标早报与推送时间跟随你的账户保存。</span></div>';
    return;
  }
  panel.innerHTML = '<div class="empty">正在读取策略配置…</div>';
  const uid = getState().user!.id;
  try {
    const cfg = await meApi.feishu();
    if (gen !== generation || uid !== getState().user?.id) return;
    panel.innerHTML = `<div class="phead2"><h3>两点乾坤</h3><span class="tag">全市场 · 定时筛选</span><span class="sp"></span><button class="hbtn" id="ms-channel">飞书通道设置</button></div>
      <div class="ms-config">
        <p class="sub">趋势柱线当日从零轴下方上穿至上方，并且中线趋势为强势。按已保存的时间计算全市场，无命中不发送。</p>
        ${cfg.webhook_set ? '' : '<p class="tag warn">尚未配置飞书机器人，请先设置推送通道。</p>'}
        <div class="ms-row"><label class="mon-push-toggle"><input type="checkbox" id="ms-enabled"${cfg.push_enabled ? ' checked' : ''}>启用两点乾坤定时推送</label></div>
        <div class="ms-row"><label for="ms-times">推送时间（北京时间）</label><input class="field" id="ms-times" value="${esc(cfg.push_times.join(', '))}" placeholder="09:45, 10:30, 14:30"><span class="sub">交易日执行，最多12个时间点</span></div>
        <div class="ms-row"><label class="mon-push-toggle"><input type="checkbox" id="ms-core"${cfg.enabled ? ' checked' : ''}>核心标早报</label><span class="sub">交易日08:35推送核心标名单</span></div>
        <div class="ms-row"><button class="hbtn primary" id="ms-save">保存策略设置</button><button class="hbtn" id="ms-scan">立即计算</button><button class="hbtn" id="ms-push">立即推送两点乾坤</button><span class="sub" id="ms-save-status">已有配置已保留</span></div>
        <p class="sub">最近成功定时推送：${esc(cfg.push_last || "暂无记录")}</p>
      </div>
      <div class="phead2"><h3>本次命中</h3><span class="sub" id="ms-scan-status">点击“立即计算”查看，不会发送消息</span></div>
      <div class="mon-table" id="ms-results"><div class="empty"><span>计算后展示符合条件的股票，可加入个股监控继续跟踪。</span></div></div>`;
    document.getElementById('ms-channel')!.onclick = () => document.dispatchEvent(new CustomEvent('yc:goto-settings', { detail: 'feishu' }));
    document.getElementById('ms-scan')!.onclick = () => void scan();
    document.getElementById('ms-save')!.onclick = async (e) => {
      const button = e.currentTarget as HTMLButtonElement;
      const enabled = (document.getElementById('ms-enabled') as HTMLInputElement).checked;
      const times = parsePushTimes((document.getElementById('ms-times') as HTMLInputElement).value);
      if (times === null || (enabled && !times.length)) { toast('请填写有效的HH:MM时间点，启用时至少1个，最多12个'); return; }
      if (enabled && !cfg.webhook_set) { toast('请先在设置中配置飞书机器人'); return; }
      button.disabled = true;
      try {
        await meApi.putFeishu({ push_enabled: enabled, push_times: times, enabled: (document.getElementById('ms-core') as HTMLInputElement).checked });
        const status = document.getElementById('ms-save-status');
        if (status && gen === generation) status.textContent = '已保存 · 下个到期时段生效';
        toast('策略设置已保存');
      } catch (err) { toast((err as Error).message || '保存失败'); }
      finally { button.disabled = false; }
    };
    document.getElementById('ms-push')!.onclick = async (e) => {
      const button = e.currentTarget as HTMLButtonElement;
      button.disabled = true;
      try { const r = await meApi.pushFeishuTargets(); toast(r.message); }
      catch (err) { toast((err as Error).message || '推送失败'); }
      finally { button.disabled = false; }
    };
    document.getElementById('ms-results')!.onclick = (e) => {
      const button = (e.target as HTMLElement).closest<HTMLElement>('[data-ms-add],[data-ms-open]');
      if (!button || !result) return;
      const symbol = button.dataset.msAdd || button.dataset.msOpen;
      const row = result.items.find(r => r.symbol === symbol);
      if (!row) return;
      document.dispatchEvent(new CustomEvent(button.dataset.msAdd ? 'yc:monitor-add' : 'yc:open-stock', { detail: { symbol: row.symbol, name: row.name || row.symbol } }));
    };
  } catch (e) {
    if (gen === generation) panel.innerHTML = `<div class="empty"><b>策略配置读取失败</b><span>${esc((e as Error).message)}</span><button class="hbtn" id="ms-retry">重试</button></div>`;
    document.getElementById('ms-retry')?.addEventListener('click', () => void loadMonitorStrategies());
  }
}
