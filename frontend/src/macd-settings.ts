import type { Chart } from 'klinecharts';
import { ic } from './icons';

/** MACD 两条线的显隐（柱不受影响，永远跟着算出来的 MACD 值画） */
type MacdSettings = { dif: boolean; dea: boolean };
const defaults = (): MacdSettings => ({ dif: true, dea: true });
/** 与 MACDX 里 dif/dea 的线色写死同值：设置项前的色条、图上的线、图例三处对得上 */
const LINE_COLORS = ['#FF9F43', '#4DD0E1'];
const LABELS = ['DIF', 'DEA'];

export function readMacdSettings(): MacdSettings {
  try {
    const value = JSON.parse(localStorage.getItem('yc_macd_settings') || 'null');
    if (typeof value?.dif === 'boolean' && typeof value?.dea === 'boolean') return value;
  } catch { /* 旧设置无效时使用默认参数 */ }
  return defaults();
}

/** 齿轮随 MACD 窗格定位；点开的浮层只作用于当前图表的 MACDX。 */
export function mountMacdSettings(chart: Chart, el: HTMLElement) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'kl-vset kl-vpane';
  button.innerHTML = ic('gear', 13);
  button.title = 'MACD 显示设置（DIF / DEA 可分别关闭）';
  button.setAttribute('aria-label', button.title);
  button.setAttribute('aria-haspopup', 'dialog');
  el.appendChild(button);

  const pop = document.createElement('div');
  pop.className = 'vpop';
  pop.hidden = true;
  pop.setAttribute('role', 'dialog');
  pop.setAttribute('aria-label', 'MACD 显示设置');
  pop.innerHTML = `<div class="vpop-head"><b>MACD 显示</b><span class="mono">MACD</span>
      <button type="button" class="vpop-x" aria-label="关闭">${ic('x', 11)}</button></div>
    <div class="vpop-body">${LABELS.map((label, i) => `
      <div class="vpop-row">
        <span class="vpop-sw" style="--c:${LINE_COLORS[i]}"></span>
        <span class="vpop-lb">${label}</span>
        <span class="sp"></span>
        <button type="button" class="switch on" data-sw="${i}" role="switch"
          aria-checked="true" aria-label="显示 ${label}"><i></i></button>
      </div>`).join('')}</div>
    <p class="vpop-tip">关掉的线不再绘制，数值仍在轴范围内；MACD 柱不受影响。</p>
    <div class="vpop-foot">
      <button type="button" class="vpop-reset">恢复默认</button>
      <span class="sp"></span>
      <button type="button" class="hbtn" data-cancel>取消</button>
      <button type="button" class="hbtn primary" data-apply>应用</button>
    </div>`;
  document.body.appendChild(pop);

  const rows = [...pop.querySelectorAll<HTMLElement>('.vpop-row')];
  const switches = [0, 1].map((i) => pop.querySelector<HTMLButtonElement>(`[data-sw="${i}"]`)!);

  const setRow = (i: number, on: boolean): void => {
    switches[i].classList.toggle('on', on);
    switches[i].setAttribute('aria-checked', String(on));
    rows[i].classList.toggle('off', !on);
  };
  const fill = (value: MacdSettings): void => {
    setRow(0, value.dif);
    setRow(1, value.dea);
  };

  /* 定位：右对齐齿轮、下沿 6px；下方放不下换到上方（与成交量齿轮同一套规则） */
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
    fill(readMacdSettings());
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

  button.onclick = (event) => {
    event.stopPropagation();
    if (pop.hidden) open(); else close();
  };
  pop.querySelector<HTMLElement>('.vpop-x')!.onclick = () => { close(); button.focus(); };
  pop.querySelector<HTMLElement>('[data-cancel]')!.onclick = () => { close(); button.focus(); };
  pop.querySelector<HTMLElement>('.vpop-reset')!.onclick = () => fill(defaults());
  rows.forEach((row, i) => {
    row.querySelector<HTMLElement>('.switch')!.onclick = () => {
      setRow(i, !switches[i].classList.contains('on'));
    };
  });

  const apply = (value: MacdSettings): void => {
    localStorage.setItem('yc_macd_settings', JSON.stringify(value));
    chart.overrideIndicator({ name: 'MACDX', extendData: [value.dif, value.dea] });
  };

  pop.querySelector<HTMLElement>('[data-apply]')!.onclick = () => {
    apply({ dif: switches[0].classList.contains('on'), dea: switches[1].classList.contains('on') });
    close();
    button.focus();
  };

  /* 点空白 / Esc 关闭；Esc 捕获阶段拦下，别顺带清掉图上的选中与框选 */
  const onDocDown = (event: PointerEvent): void => {
    if (pop.hidden) return;
    const t = event.target as Node;
    if (!pop.contains(t) && !button.contains(t)) close();
  };
  const onKey = (event: KeyboardEvent): void => {
    if (event.key !== 'Escape' || pop.hidden) return;
    event.stopPropagation();
    close();
    button.focus();
  };
  const onViewport = (): void => reflow();
  document.addEventListener('pointerdown', onDocDown, true);
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', onViewport);
  window.addEventListener('scroll', onViewport, true);

  let applied = false;      // 首次挂上 MACD 窗格时把本地设置灌进指标，否则刷新后仍是双线
  const sync = (): void => {
    const indicator = chart.getIndicators().find((i) => i.name === 'MACDX');
    const pane = indicator ? chart.getDom(indicator.paneId) : null;
    button.style.display = pane ? 'grid' : 'none';
    if (!pane) { close(); applied = false; return; }
    if (!applied) {
      applied = true;
      const s = readMacdSettings();
      if (!s.dif || !s.dea) apply(s);
    }
    /* 横向锚在绘图区右缘：Y 轴宽度 auto 会变，锚容器右边会飘进 Y 轴；
       与 ✕（plotRight-26）并排，齿轮落在 -52 */
    const plot = indicator ? chart.getDom(indicator.paneId, 'main') : null;
    const plotRight = (plot ?? pane).getBoundingClientRect().right - el.getBoundingClientRect().left;
    button.style.left = `${Math.round(plotRight - 52)}px`;
    button.style.top = `${Math.round(pane.getBoundingClientRect().top - el.getBoundingClientRect().top + 4)}px`;
    if (plot) observer.observe(plot);
    reflow();
  };
  const observer = new ResizeObserver(sync);
  observer.observe(el);
  return {
    sync,
    destroy: () => {
      observer.disconnect();
      document.removeEventListener('pointerdown', onDocDown, true);
      document.removeEventListener('keydown', onKey, true);
      window.removeEventListener('resize', onViewport);
      window.removeEventListener('scroll', onViewport, true);
      button.remove();
      pop.remove();
    },
  };
}
