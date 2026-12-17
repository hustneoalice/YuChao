import { dataApi } from "../api";
import { esc } from "../fmt";
import { getState } from "../store";

const sources:Record<string,string> = {
  market_snapshot:"实时行情", stock_universe:"证券清单", daily_ohlcv:"日线行情", adjust_factor:"复权因子",
  financials:"财务报表", sector_index:"板块行情", capital_flow:"资金流向", daily_valuation:"市场估值",
  target_scan:"目标筛选", target_trend:"趋势柱线", corepicks_result:"核心标", zy_block_member:"板块成分",
  pe_percentile:"市盈率分位", stock_profile:"个股档案",fund_universe:"基金清单"
};
let version=0;
export async function renderUpdates(host:HTMLElement){
  const id=++version;
  host.innerHTML='<p>正在读取更新记录…</p>';
  try {
    const [status,tasks,state]=await Promise.all([dataApi.status(), dataApi.tasks(), dataApi.state()]);
    if(id!==version||!host.isConnected)return;
    const tables = status.tables.filter(t=>sources[t.table]);
    const ok = tables.filter(t=>t.fresh==="ok").length;
    const day = tables.find(t=>t.table==="daily_ohlcv")?.latest_date;
    const running = tasks.updater_alive && state.running;
    const time = (cron:string) => cron.match(/\d{2}:\d{2}/)?.[0] ?? "99:99";
    const tasksByTime = [...tasks.schedule].sort((a,b)=>time(a.cron).localeCompare(time(b.cron)));
    host.innerHTML=`<header><h2>数据自动更新</h2><div><button class="hbtn" id="yc-recheck">刷新状态</button>
    ${getState().user?.role==="admin"?'<button class="hbtn" id="yc-ops">更新管理</button>':""}</div></header>
    <div class="yc-metrics">
      <div>更新服务<b>${tasks.updater_alive?"在线":"未检测到心跳"}</b></div>
      <div>日线更新至<b>${esc(day || "暂无数据")}</b></div>
      <div>符合更新周期<b>${ok} / ${tables.length}</b></div>
      <div>正在执行<b>${running?esc(running.label):"—"}</b></div>
    </div>
    <section><header><h3>数据如何进入看盘页</h3><span>${status.trading_day?"交易日":"休市日"} · 北京时间</span></header>
    <div class="yc-flow">${[["行情采集","行情、资金、财报"],["数据整理","复权、估值、板块"],["指标计算","选股、趋势、核心标"],["结果使用","看盘、监控、复盘"]].map(([k,d],i)=>`<div><b>0${i+1}　${k}</b><p>${d}</p></div>`).join("")}</div></section>
    <div class="yc-cols"><section><header><h3>数据覆盖</h3><span>按各自更新周期判断</span></header>
    <div class="yc-scroll"><table><thead><tr><th>数据</th><th>最近日期</th><th>覆盖率</th><th>状态</th></tr></thead>
    <tbody>${tables.sort((a,b)=>Number(a.fresh==="ok")-Number(b.fresh==="ok")).map(t=>`<tr><td>${sources[t.table]}</td><td>${esc(t.latest_date||"—")}</td>
      <td>${t.coverage==null?"—":t.coverage.toFixed(1)+"%"}</td><td title="${esc(t.fresh_note)}" class="${t.fresh==="ok"?"":"yc-warn"}">${esc(t.fresh_badge||"待核实")}</td></tr>`).join("")}</tbody></table>${tables.length?"":"<p>暂无可用数据</p>"}</div></section>
    <section><header><h3>自动任务计划</h3></header><p>计划时间不代表已完成。交易日任务自动跳过节假日。</p>
      ${tasksByTime.map(t=>`<div class="yc-time"><span>${esc(t.cron)}</span>${esc(t.label)}</div>`).join("") || "<p>尚无计划</p>"}</section></div>`;
    host.querySelector<HTMLButtonElement>("#yc-recheck")!.onclick=()=>void renderUpdates(host);
    const ops=host.querySelector<HTMLButtonElement>("#yc-ops");
    if (ops) ops.onclick=()=>document.dispatchEvent(new CustomEvent("yc:goto-settings",{detail:"data"}));
  }catch(e){host.innerHTML=`<p>暂时无法读取更新状态 · ${esc((e as Error).message)}</p><button class="hbtn">重试</button>`;
    host.querySelector("button")!.onclick=()=>void renderUpdates(host)}
}
