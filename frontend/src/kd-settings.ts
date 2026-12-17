import type { Chart } from 'klinecharts';
import { ic } from './icons';

/** KD（随机指标）参数：N = RSV 周期，M1/M2 = K/D 平滑，标准默认 9 / 3 / 3 */
export type KdSettings = { n: number; m1: number; m2: number };
const KEY = 'yc_kd_settings';
const defaults = (): KdSettings => ({ n: 9, m1: 3, m2: 3 });
const MIN = [2, 1, 1];
const MAX = [200, 50, 50];
const FIELDS: { key: keyof KdSettings; label: string; hint: string; color: string }[] = [
  // 颜色与图上 K/D 线一致：N 同时影响两条线，用双色条表示
  { key: 'n', label: '周期 N', hint: 'RSV 回看周期，默认 9（同时影响 K、D）',
    color: 'linear-gradient(90deg,#FF9F43 0 50%,#4DD0E1 50% 100%)' },
  { key: 'm1', label: 'K 平滑', hint: 'K 的平滑系数，默认 3', color: '#FF9F43' },
  { key: 'm2', label: 'D 平滑', hint: 'D 的平滑系数，默认 3', color: '#4DD0E1' },
];
const TIP = '色条与图上 K（橙）、D（青）一一对应；N 同时影响两条线。默认 9 3 3（N 2~200，M1/M2 1~50）。';

const clamp = (i: number, n: number): number =>
  Math.min(MAX[i], Math.max(MIN[i], Math.round(n) || MIN[i]));

export function readKdSettings(): KdSettings {
  try {
    const raw = localStorage.getItem(KEY);
    const v = JSON.parse(raw || 'null') as unknown;
    const s = v as KdSettings;
    if (s && [s.n, s.m1, s.m2].every((x) => typeof x === 'number' && Number.isFinite(x))) {
      // 旧版本把 DKX 的 14/3/3 误套到 KD 上：这组按旧默认迁移回 9/3/3（只迁一次，之后手改仍会保留）
      if (s.n === 14 && s.m1 === 3 && s.m2 === 3) {
        localStorage.removeItem(KEY);
        return defaults();
      }
      return { n: clamp(0, s.n), m1: clamp(1, s.m1), m2: clamp(2, s.m2) };
    }
  } catch { /* 旧设置无效时使用默认参数 */ }
  return defaults();
}

/** 按当前设置覆盖图上的 KD；参数对象与 KDX 注册时的 calcParams 对齐 */
export function applyKd(chart: Chart): void {
  const s = readKdSettings();
  chart.overrideIndicator({
    name: 'KDX',
    calcParams: [
      { key: 'n', value: s.n },
      { key: 'm1', value: s.m1 },
      { key: 'm2', value: s.m2 },
    ],
  } as never);
}

/** 齿轮随 KD 窗格定位；弹层只作用于当前图表的 KDX。 */
/** 放大 / 退出放大：四角外扩与内收，线条风格与 ic() 一致（描边走 currentColor） */
const ICON_EXPAND = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>';
const ICON_RESTORE = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/></svg>';

/**
 * @param onSolo 单独观看回调：传窗格 id 进入放大，传空串退出；
 *               高度的重排由 kline 的 applyHeights 负责（主图高度保持不变）。
 */
export function mountKdSettings(chart: Chart, el: HTMLElement, onSolo?: (paneId: string) => void) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'kl-vset kl-vpane';
  button.innerHTML = ic('gear', 13);
  button.title = 'KD 参数设置';
  button.setAttribute('aria-label', button.title);
  button.setAttribute('aria-haspopup', 'dialog');
  el.appendChild(button);

  // 放大观看：把 KD 窗格设为最大化（klinecharts 原生 pane state），Esc 或再点一次退出
  const zoom = document.createElement('button');
  zoom.type = 'button';
  zoom.className = 'kl-vset kl-vpane';
  zoom.innerHTML = ICON_EXPAND;
  zoom.title = '放大观看 KD（Esc 退出）';
  zoom.setAttribute('aria-label', '放大观看 KD');
  el.appendChild(zoom);

  const pop = document.createElement('div');
  pop.className = 'vpop';
  pop.hidden = true;
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', 'KD 参数设置');
  pop.innerHTML = `<div class="vpop-head"><b>KD 参数</b><span class="mono">KD</span>
      <button type="button" class="vpop-x" aria-label="关闭">${ic('x', 11)}</button></div>
    <div class="vpop-body">${FIELDS.map((f, i) => `
      <div class="vpop-row">
        <span class="vpop-sw" style="background:${f.color}" title="${f.hint}"></span>
        <span class="vpop-lb" style="width:52px" title="${f.hint}">${f.label}</span>
        <div class="vstep">
          <button type="button" data-d="-1" aria-label="${f.label} 减一">−</button>
          <input name="${f.key}" type="number" min="${MIN[i]}" max="${MAX[i]}" step="1"
            inputmode="numeric" aria-label="${f.label}">
          <button type="button" data-d="1" aria-label="${f.label} 加一">+</button>
        </div>
      </div>`).join('')}</div>
    <p class="vpop-tip">${TIP}</p>
    <div class="vpop-foot">
      <button type="button" class="vpop-reset">恢复默认</button>
      <span class="sp"></span>
      <button type="button" class="hbtn" data-cancel>取消</button>
      <button type="button" class="hbtn primary" data-apply>应用</button>
    </div>`;
  document.body.appendChild(pop);

  const rows = [...pop.querySelectorAll<HTMLElement>('.vpop-row')];
  const inputs = FIELDS.map((f) => pop.querySelector<HTMLInputElement>(`input[name=${f.key}]`)!);
  const steps = rows.map((row) => row.querySelector<HTMLElement>('.vstep')!);

  const syncSteps = (): void => {
    steps.forEach((box, i) => {
      const n = Number(inputs[i].value) || MIN[i];
      box.querySelectorAll<HTMLButtonElement>('button').forEach((b) => {
        b.disabled = Number(b.dataset.d) < 0 ? n <= MIN[i] : n >= MAX[i];
      });
    });
  };

  const fill = (s: KdSettings): void => {
    inputs[0].value = String(s.n);
    inputs[1].value = String(s.m1);
    inputs[2].value = String(s.m2);
    syncSteps();
  };

  const place = (): void => {
    if (pop.hidden) return;
    const b = button.getBoundingClientRect();
    pop.style.maxHeight = '';
    const w = pop.offsetWidth, h = pop.offsetHeight;
    const edge = 8, gap = 6;
    const below = window.innerHeight - b.bottom - gap - edge;
    const above = b.top - gap - edge;
    const up = h > below && above > below;
    const room = up ? above : below;
    const left = Math.max(edge, Math.min(b.right - w, window.innerWidth - w - edge));
    const top = up ? Math.max(edge, b.top - gap - Math.min(h, room)) : b.bottom + gap;
    if (h > room) pop.style.maxHeight = `${Math.max(96, room)}px`;
    pop.classList.toggle('up', up);
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  };
  const reflow = (): void => { place(); requestAnimationFrame(place); };

  const open = (): void => {
    fill(readKdSettings());
    pop.hidden = false;
    button.classList.add('on');
    button.setAttribute('aria-expanded', 'true');
    reflow();
  };
  const close = (): void => {
    if (pop.hidden) return;
    pop.hidden = true;
    button.classList.remove('on');
    button.setAttribute('aria-expanded', 'false');
  };

  let solo = false;          // 是否处于单独观看（放大）状态
  let soloPaneId = '';       // 放大的是哪个窗格；窗格重建后用于识别失效
  const kdPaneId = (): string | null =>
    chart.getIndicators().find((i) => i.name === 'KDX')?.paneId ?? null;
  const zoomed = (): boolean => solo;
  const toggleZoom = (): void => {
    const id = kdPaneId();
    if (!id) return;
    solo = !solo;
    soloPaneId = solo ? id : '';
    onSolo?.(soloPaneId);
    close();
    sync();
  };
  zoom.onclick = (event) => { event.stopPropagation(); toggleZoom(); };

  button.onclick = (event) => {
    event.stopPropagation();
    if (pop.hidden) open(); else close();
  };
  pop.querySelector<HTMLElement>('.vpop-x')!.onclick = () => { close(); button.focus(); };
  pop.querySelector<HTMLElement>('[data-cancel]')!.onclick = () => { close(); button.focus(); };
  pop.querySelector<HTMLElement>('.vpop-reset')!.onclick = () => fill(defaults());

  rows.forEach((row, i) => {
    row.querySelectorAll<HTMLButtonElement>('.vstep button').forEach((b) => {
      b.onclick = () => {
        inputs[i].value = String(clamp(i, (Number(inputs[i].value) || MIN[i]) + Number(b.dataset.d)));
        syncSteps();
      };
    });
    inputs[i].oninput = syncSteps;
    inputs[i].onblur = () => { inputs[i].value = String(clamp(i, Number(inputs[i].value))); syncSteps(); };
  });

  pop.querySelector<HTMLElement>('[data-apply]')!.onclick = () => {
    const s: KdSettings = {
      n: clamp(0, Number(inputs[0].value)),
      m1: clamp(1, Number(inputs[1].value)),
      m2: clamp(2, Number(inputs[2].value)),
    };
    localStorage.setItem(KEY, JSON.stringify(s));
    chart.overrideIndicator({
      name: 'KDX',
      calcParams: [
        { key: 'n', value: s.n },
        { key: 'm1', value: s.m1 },
        { key: 'm2', value: s.m2 },
      ],
    } as never);
    close();
    button.focus();
  };

  const onDocDown = (event: PointerEvent): void => {
    if (pop.hidden) return;
    const t = event.target as Node;
    if (!pop.contains(t) && !button.contains(t)) close();
  };
  const onKey = (event: KeyboardEvent): void => {
    if (event.key !== 'Escape') return;
    if (!pop.hidden) {
      event.stopPropagation();
      close();
      button.focus();
      return;
    }
    if (zoomed()) { event.stopPropagation(); toggleZoom(); }   // 放大态下 Esc 直接退出
  };
  const onViewport = (): void => reflow();
  document.addEventListener('pointerdown', onDocDown, true);
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', onViewport);
  window.addEventListener('scroll', onViewport, true);

  let applied = false;   // 首次挂上 KD 窗格时把本地参数灌进指标
  const sync = (): void => {
    const indicator = chart.getIndicators().find((i) => i.name === 'KDX');
    const pane = indicator ? chart.getDom(indicator.paneId) : null;
    button.style.display = pane ? 'grid' : 'none';
    zoom.style.display = pane ? 'grid' : 'none';
    if (!pane) {
      if (solo) { solo = false; soloPaneId = ''; onSolo?.(''); }   // 窗格没了就解除放大，别压着其它副图
      close();
      applied = false;
      return;
    }
    // 副图被重建（窗格 id 变了）：放大状态失效，恢复常规布局
    if (solo && indicator && soloPaneId !== indicator.paneId) {
      solo = false;
      soloPaneId = '';
      onSolo?.('');
    }
    if (!applied) {
      applied = true;
      const s = readKdSettings();
      if (s.n !== 9 || s.m1 !== 3 || s.m2 !== 3) applyKd(chart);
    }
    const elRect = el.getBoundingClientRect();
    const plot = indicator ? chart.getDom(indicator.paneId, 'main') : null;
    const plotRight = (plot ?? pane).getBoundingClientRect().right - elRect.left;
    const top = Math.round(pane.getBoundingClientRect().top - elRect.top + 4);
    button.style.left = `${Math.round(plotRight - 52)}px`;
    button.style.top = `${top}px`;
    // 放大按钮排在齿轮左侧一格；放大态换成「还原」图标并常亮
    const max = zoomed();
    zoom.style.left = `${Math.round(plotRight - 76)}px`;
    zoom.style.top = `${top}px`;
    zoom.classList.toggle('on', max);
    zoom.innerHTML = max ? ICON_RESTORE : ICON_EXPAND;
    zoom.title = max ? '退出放大（Esc）' : '放大观看 KD（占满副图区，主图不变）';
    if (plot) observer.observe(plot);
    reflow();
  };
  const observer = new ResizeObserver(sync);
  observer.observe(el);
  /** 外部（如副图双击）切换放大状态时同步按钮：paneId 传空串表示退出放大 */
  const setSoloPane = (paneId: string): void => {
    const id = kdPaneId();
    const next = !!id && paneId === id;
    if (solo === next && soloPaneId === (next ? id! : '')) return;
    solo = next;
    soloPaneId = next ? id! : '';
    sync();
  };
  return {
    sync,
    setSoloPane,
    destroy: () => {
      observer.disconnect();
      document.removeEventListener('pointerdown', onDocDown, true);
      document.removeEventListener('keydown', onKey, true);
      window.removeEventListener('resize', onViewport);
      window.removeEventListener('scroll', onViewport, true);
      button.remove();
      zoom.remove();
      pop.remove();
    },
  };
}
