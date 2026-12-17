import type { Chart } from 'klinecharts';
import { ic } from './icons';
import { gearHost } from './chart-gears';

/** DKX（多空线）参数：N = 加权周期，M1 = 快线平滑，M2 = 慢线周期，默认 14 / 3 / 3 */
export type DkxSettings = { n: number; m1: number; m2: number };
const KEY = 'yc_dkx_settings';
const defaults = (): DkxSettings => ({ n: 14, m1: 3, m2: 3 });
const MIN = [2, 1, 1];
const MAX = [200, 50, 50];
const FIELDS: { key: keyof DkxSettings; label: string; hint: string }[] = [
  { key: 'n', label: '加权周期', hint: '最近 N 根收盘价按 N…1 加权，默认 14' },
  { key: 'm1', label: '快线平滑', hint: '加权结果再取 M1 日均线，作为 DKX 快线，默认 3' },
  { key: 'm2', label: '慢线周期', hint: 'MADKX = DKX 的 M2 日均线，默认 3' },
];
const TIP = 'DKX = N 日加权收盘价再取 M1 日均线；MADKX = DKX 的 M2 日均线。主图 / 副图共用一套参数，默认 14 / 3 / 3。';
const NAMES = ['ZY_DKX_MAIN', 'ZY_DKX'];

const clamp = (i: number, n: number): number =>
  Math.min(MAX[i], Math.max(MIN[i], Math.round(n) || MIN[i]));

export function readDkxSettings(): DkxSettings {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || 'null') as unknown;
    const s = v as DkxSettings;
    if (s && [s.n, s.m1, s.m2].every((x) => typeof x === 'number' && Number.isFinite(x))) {
      return { n: clamp(0, s.n), m1: clamp(1, s.m1), m2: clamp(2, s.m2) };
    }
  } catch { /* 旧设置无效时使用默认参数 */ }
  return defaults();
}

/** 把参数灌给当前图表上的 DKX 主图 / 副图（不存在的指标跳过） */
export function applyDkx(chart: Chart, s: DkxSettings): void {
  const names = new Set(chart.getIndicators().map((i) => i.name));
  const calcParams = [
    { key: 'n', value: s.n },
    { key: 'm1', value: s.m1 },
    { key: 'm2', value: s.m2 },
  ];
  NAMES.forEach((name) => {
    if (names.has(name)) chart.overrideIndicator({ name, calcParams } as never);
  });
}

/**
 * DKX 参数入口：
 * · 主图叠加 DKX 时，齿轮收在图表右上角的齿轮组里；
 * · 副图 DKX 自带一颗贴窗格右上的齿轮（与 KD / 成交量同位置）。
 * 两颗齿轮共用同一个参数弹层，主副图共用一套参数。
 */
export function mountDkxSettings(chart: Chart, el: HTMLElement) {
  const mainButton = document.createElement('button');
  mainButton.type = 'button';
  mainButton.className = 'kl-vset';
  mainButton.innerHTML = ic('gear', 13);
  mainButton.title = 'DKX 参数设置（主图）';
  mainButton.setAttribute('aria-label', mainButton.title);
  mainButton.setAttribute('aria-haspopup', 'dialog');
  mainButton.style.display = 'none';
  gearHost(el).appendChild(mainButton);

  const subButton = document.createElement('button');
  subButton.type = 'button';
  subButton.className = 'kl-vset kl-vpane';
  subButton.innerHTML = ic('gear', 13);
  subButton.title = 'DKX 参数设置（副图）';
  subButton.setAttribute('aria-label', subButton.title);
  subButton.setAttribute('aria-haspopup', 'dialog');
  subButton.style.display = 'none';
  el.appendChild(subButton);

  const pop = document.createElement('div');
  pop.className = 'vpop';
  pop.hidden = true;
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', 'DKX 参数设置');
  pop.innerHTML = `<div class="vpop-head"><b>DKX 参数</b><span class="mono">DKX</span>
      <button type="button" class="vpop-x" aria-label="关闭">${ic('x', 11)}</button></div>
    <div class="vpop-body">${FIELDS.map((f, i) => `
      <div class="vpop-row">
        <span class="vpop-lb" style="width:64px" title="${f.hint}">${f.label}</span>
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

  const fill = (s: DkxSettings): void => {
    inputs[0].value = String(s.n);
    inputs[1].value = String(s.m1);
    inputs[2].value = String(s.m2);
    syncSteps();
  };

  let anchor: HTMLElement = mainButton;   // 当前弹层挂在哪颗齿轮下

  /* 定位同成交量参数浮层：右对齐齿轮、下方放不下换上方，两边都局促时限高内滚 */
  const place = (): void => {
    if (pop.hidden) return;
    const b = anchor.getBoundingClientRect();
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

  const open = (from: HTMLElement): void => {
    anchor = from;
    fill(readDkxSettings());
    pop.hidden = false;
    from.classList.add('on');
    from.setAttribute('aria-expanded', 'true');
    reflow();
  };
  const close = (): void => {
    if (pop.hidden) return;
    pop.hidden = true;
    mainButton.classList.remove('on');
    subButton.classList.remove('on');
    mainButton.setAttribute('aria-expanded', 'false');
    subButton.setAttribute('aria-expanded', 'false');
  };

  [mainButton, subButton].forEach((btn) => {
    btn.onclick = (event) => {
      event.stopPropagation();
      if (pop.hidden) open(btn); else close();
    };
  });
  pop.querySelector<HTMLElement>('.vpop-x')!.onclick = () => { close(); anchor.focus(); };
  pop.querySelector<HTMLElement>('[data-cancel]')!.onclick = () => { close(); anchor.focus(); };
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

  let appliedSig = '';       // 已灌进图表的参数签名
  let appliedNames = '';     // 已灌过的指标组合，主图/副图后来才加上时补灌
  const presentNames = (): string[] =>
    chart.getIndicators().filter((i) => NAMES.includes(i.name)).map((i) => i.name).sort();

  pop.querySelector<HTMLElement>('[data-apply]')!.onclick = () => {
    const s: DkxSettings = {
      n: clamp(0, Number(inputs[0].value)),
      m1: clamp(1, Number(inputs[1].value)),
      m2: clamp(2, Number(inputs[2].value)),
    };
    localStorage.setItem(KEY, JSON.stringify(s));
    appliedSig = JSON.stringify(s);
    appliedNames = presentNames().join(',');
    applyDkx(chart, s);
    close();
    anchor.focus();
  };

  const onDocDown = (event: PointerEvent): void => {
    if (pop.hidden) return;
    const t = event.target as Node;
    if (!pop.contains(t) && !mainButton.contains(t) && !subButton.contains(t)) close();
  };
  const onKey = (event: KeyboardEvent): void => {
    if (event.key !== 'Escape' || pop.hidden) return;
    event.stopPropagation();
    close();
    anchor.focus();
  };
  const onViewport = (): void => reflow();
  document.addEventListener('pointerdown', onDocDown, true);
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', onViewport);
  window.addEventListener('scroll', onViewport, true);

  /** 同步两颗齿轮的显隐/位置，并把已存参数补灌到新出现的 DKX 指标上 */
  const sync = (): void => {
    const main = chart.getIndicators().find((i) => i.name === 'ZY_DKX_MAIN');
    const sub = chart.getIndicators().find((i) => i.name === 'ZY_DKX');
    const mainPane = main ? chart.getDom(main.paneId) : null;
    const subPane = sub ? chart.getDom(sub.paneId) : null;

    mainButton.style.display = mainPane ? 'grid' : 'none';
    subButton.style.display = subPane ? 'grid' : 'none';

    if (subPane && sub) {
      const elRect = el.getBoundingClientRect();
      const plot = chart.getDom(sub.paneId, 'main');
      const plotRight = (plot ?? subPane).getBoundingClientRect().right - elRect.left;
      const top = Math.round(subPane.getBoundingClientRect().top - elRect.top + 4);
      // 和 KD 齿轮同一位：让开窗格最右的关闭 ✕
      subButton.style.left = `${Math.round(plotRight - 52)}px`;
      subButton.style.top = `${top}px`;
      if (plot) observer.observe(plot);
    }

    if (!mainPane && !subPane) {
      appliedSig = '';
      appliedNames = '';
      close();
      return;
    }

    const s = readDkxSettings();
    const sig = JSON.stringify(s);
    const names = presentNames().join(',');
    if (names && (sig !== appliedSig || names !== appliedNames)) {
      appliedSig = sig;
      appliedNames = names;
      applyDkx(chart, s);
    }
    reflow();
  };
  const observer = new ResizeObserver(sync);
  observer.observe(el);
  sync();
  return {
    sync,
    destroy: () => {
      observer.disconnect();
      document.removeEventListener('pointerdown', onDocDown, true);
      document.removeEventListener('keydown', onKey, true);
      window.removeEventListener('resize', onViewport);
      window.removeEventListener('scroll', onViewport, true);
      mainButton.remove();
      subButton.remove();
      pop.remove();
    },
  };
}
