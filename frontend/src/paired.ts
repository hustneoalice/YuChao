import { createChartPanel, type ChartPanelHandle, type ChartPeriod } from "./chartpanel";
import type { KlineChartHandle } from "./pages/kline";
import type { Bar } from "./api";

let cells:ChartPanelHandle[]=[];
let source:KlineChartHandle | undefined;
let signature="";
let frame=0;

function syncRange(){
  cancelAnimationFrame(frame);
  frame=requestAnimationFrame(()=>{
    if(!source)return;
    const primary=source.chart, w=primary.getSize("candle_pane","main")?.width;
    if(!w)return;
    const size=primary.getBarSpace().bar;
    const range=primary.getVisibleRange();
    for(const cell of cells){
      const c=cell.chart.chart;
      const width=c.getSize("candle_pane","main")?.width;
      if(!width||!c.getDataList().length)continue;
      const scale=width/w;
      c.setBarSpace(Math.max(1,size*scale));
      if(range.to<primary.getDataList().length)c.scrollToDataIndex(range.to-1);
      else c.setOffsetRightDistance(primary.getOffsetRightDistance()*scale);
    }
  })
}
export function resizePairs(){
  cells.forEach(c=>c.resize());
  if(cells.length)syncRange()
}
export function clearPairs(){
  unhook?.();unhook=undefined;
  source?.chart.unsubscribeAction("onVisibleRangeChange",syncRange);
  cancelAnimationFrame(frame);
  source=undefined;signature="";
  cells.forEach(c=>c.destroy());cells=[];
  document.querySelector(".yc-subgrid")?.remove();
  document.getElementById("kl-panels")!.classList.remove("yc-paired")
}
export function pairCharts(main:KlineChartHandle, keys:string[], period:ChartPeriod, bars:Bar[], symbol:string, shares:number|null){
  const box=document.getElementById("kl-panels")!;
  const active=document.body.classList.contains("yc-split")&&!document.body.classList.contains("mobile")
    && period!=="t" && keys.length>=2 && box.clientWidth>=610;
  if(!active){
    if(source){clearPairs();main.resize()}
    return false
  }
  const sig=keys.join("|");
  if(main!==source||sig!==signature){
    clearPairs();
    source=main;signature=sig;
    const grid=document.createElement("div");grid.className="yc-subgrid";
    box.after(grid);box.classList.add("yc-paired");
    main.resize();
    cells=keys.map(key=>{
      const host=document.createElement("div");grid.append(host);
      const cell=createChartPanel(host);
      cell.setSub([key]);
      const chart=cell.chart.chart;
      const pane=chart.getIndicators().find(i=>i.paneId!=="candle_pane")?.paneId;
      if(pane)chart.setPaneOptions({id:pane,state:"maximize"});
      chart.setZoomEnabled(false);chart.setScrollEnabled(false);
      host.ondblclick=e=>{
        e.stopPropagation();
        const solo=host.classList.toggle("yc-enlarged");
        grid.classList.toggle("yc-one",solo);resizePairs()
      };
      return cell
    });
    const charts=[main.chart,...cells.map(c=>c.chart.chart)];
    let syncing=false;
    for(const current of charts) {
      const sync=(event:unknown)=>{
        if(syncing)return;
        const idx=(event as {dataIndex?:number})?.dataIndex;
        syncing=true;
        try {
          for(const chart of charts){
            if(chart===current)continue;
            const paneId=chart===main.chart?"candle_pane":chart.getIndicators().find(i=>i.paneId!=="candle_pane")?.paneId;
            const pt=idx==null?null:chart.convertToPixel({dataIndex:idx},{paneId}) as {x?:number};
            chart.executeAction("onCrosshairChange",pt?.x!=null?{x:pt.x,y:1,paneId}:{});
          }
        }finally{syncing=false}
      };
      current.subscribeAction("onCrosshairChange",sync);
      if(current===main.chart)unhook=()=>current.unsubscribeAction("onCrosshairChange",sync);
    }
    main.chart.subscribeAction("onVisibleRangeChange",syncRange)
  }
  for(const cell of cells){
    cell.setPeriod(period);cell.setData(bars,false,shares,undefined,symbol)
  }
  resizePairs();
  return true
}
let unhook:(()=>void)|undefined;
