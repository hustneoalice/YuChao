import "./workspace.css";
import { ic } from "./icons";
import { getState, setUser, subscribe, hasFeature, setFreeFeatures } from "./store";
import { offers, renderShop } from "./membership";
import { authApi, getToken } from "./api";
import { klResize, renderKline, mk } from "./pages/market";
import { toast, openModal } from "./ui";
import { esc } from "./fmt";

const byId=(id:string)=>document.getElementById(id)!;
const desktop=()=>!document.body.classList.contains("mobile");
const gated=["mainforce","motion","chase","targets","corepicks","monitor","etfupdown","bt","ai"];
export function canEnter(page:string) {
  if (!gated.includes(page)||hasFeature(page)!==false) return true;
  toast("当前等级未开放此功能");
  openModal("modal-vip");
  return false;
}
export function initWorkspace(){
  const rail=byId("rail"),bar=document.querySelector<HTMLElement>(".chartbar")!;
  const fly=document.createElement("div");
  fly.id="yc-fly";fly.hidden=true;
  document.body.append(fly);
  const top=document.querySelector<HTMLElement>(".topbar")!;
  const tools=document.createElement("div");
  tools.id="yc-tools";tools.hidden=true;document.body.append(tools);
  const row=document.createElement("div");
  row.className="yc-row";bar.before(row);
  const extra=["kl-adjust","kl-view","kl-zin","kl-zout","kl-vreset","kl-range","kl-measure","kl-train","kl-pick-mode","kl-auto","kl-ipanel-btn"];
  const slots=extra.map(id=>{const el=byId(id),slot=document.createComment(id);el.before(slot);return {el,slot}});
  const mobileHome=document.createComment("symbol");
  byId("kl-symbar").before(mobileHome);
  const toggle=(id:string,title:string,label:string)=>{
    const b=document.createElement("button");b.id=id;b.className="cbtn";b.title=title;b.innerHTML=label;b.setAttribute("aria-label",title);bar.append(b);return b
  };
  const more=toggle("yc-more","更多工具","工具 ▾");
  const layout=toggle("yc-layout","切换副图排列","布局 ▾");
  const focus=toggle("yc-focus","专注看盘 · F","专注");
  const fold=toggle("yc-fold","收起或展开右栏",ic("list",16));
  const close=()=>{
    fly.hidden=tools.hidden=true;top.classList.remove("yc-search");
    document.body.classList.remove("yc-info","yc-index");
  };
  byId("kl-ipanel-btn").addEventListener("click", close);
  const menu=(anchor:HTMLElement,content:string,onPick:(k:string)=>void)=>{
    close();fly.innerHTML=content;fly.hidden=false;
    const r=anchor.getBoundingClientRect();
    fly.style.left=Math.max(6,Math.min(innerWidth-fly.offsetWidth-8,anchor.closest("nav")?r.right+10:r.left))+"px";
    fly.style.top=Math.max(6,Math.min(innerHeight-fly.offsetHeight-8,anchor.closest("nav")?r.top:r.bottom+6))+"px";
    fly.onclick=e=>{
      const item=(e.target as HTMLElement).closest<HTMLElement>("[data-key]");
      if (item){close();onPick(item.dataset.key!)}
    };
  };
  const item=(id:string,label:string)=>`<button data-key="${id}">${label}</button>`;
  const link=(key:string)=>rail.querySelector<HTMLElement>(`a[data-page="${key}"]`);
  const settings=(tab:string)=>document.dispatchEvent(new CustomEvent("yc:goto-settings",{detail:tab}));
  const shortcuts:Record<string,string[]>={
    mainforce:["mainforce","motion","chase"],targets:["targets","corepicks","sectors"],
    more:["etfupdown","bt","ai","cards"]
  };
  function entry(label:string,icon:string,anchor:Element){
    const b=document.createElement("button");b.className="yc-entry";
    b.innerHTML=ic(icon,20)+label;anchor.before(b);return b;
  }
  const search=entry("搜索","magnifying-glass",rail.firstElementChild!);
  search.title="搜索股票 · ⌘ K";
  function showSearch(){if(!desktop())return;close();top.classList.add("yc-search");byId("ginput").focus()}
  search.onclick=showSearch;
  const bottom=rail.querySelector(".bot")!;
  const updates=entry("数据","database",bottom);
  updates.onclick=()=>settings("updates");
  const all=entry("更多","squares-four",bottom);
  const account=entry("账户","user",link("settings")!);
  account.onclick=()=>byId("userchip").click();
  const annotate=()=>{
    const user=getState().user;
    account.title=user?.email||"登录或注册";
    account.lastChild!.textContent=user?"我的":"登录";
  };
  annotate();subscribe(annotate);
  rail.querySelectorAll<HTMLElement>("a[data-page]").forEach(a=>{
    const k=a.dataset.page!;
    const text=({mainforce:"资金",targets:"选股"} as Record<string,string>)[k]||a.dataset.t!;
    a.append(document.createTextNode(text));a.tabIndex=0;
    a.onkeydown=e=>{if(e.key==="Enter")a.click()};
    if(["motion","chase","corepicks","sectors",...shortcuts.more].includes(k))a.hidden=true;
  });
  for(const [id,keys] of Object.entries(shortcuts)){
    const b=id==="more"?all:link(id)!;
    b.addEventListener("click",e=>{
      e.stopImmediatePropagation();
      menu(b,keys.filter(k=>link(k)).map(k=>item(k,esc(link(k)!.dataset.t))).join(""),key=>
        document.dispatchEvent(new CustomEvent("yc:goto-page",{detail:key})))
    },true)
  }
  const settingLink=link("settings")!;
  settingLink.addEventListener("click",e=>{
    e.stopImmediatePropagation();
    menu(settingLink,item("look","外观与设备")+item("vip","会员与订单")+item("account","账户设置")+item("feishu","飞书推送")+item("llm","大模型")+
      (getState().user?.role==="admin"?"<hr>"+item("console","平台总后台")+item("users","用户管理")+item("data","数据运维"):""),settings)
  },true);
  function arrange(){
    if(desktop()){
      if (bar.parentElement !== row) row.append(byId("kl-symbar"),bar);
      const room=row.clientWidth;
      for(const {el,slot} of slots){
        if((room>1180&&["kl-zin","kl-zout","kl-range","kl-measure"].includes(el.id))||
          (room>1350&&["kl-adjust","kl-vreset"].includes(el.id)))slot.after(el);
        else tools.append(el)
      }
    }else{
      mobileHome.after(byId("kl-symbar"));row.after(bar);
      slots.forEach(({slot,el})=>slot.after(el));
      document.body.classList.remove("yc-full","yc-fold")
    }
  }
  let last="";
  const observer=new ResizeObserver(()=>{
    const sig=desktop()+":"+row.clientWidth;
    if(sig!==last){last=sig;arrange();requestAnimationFrame(klResize)}
  });
  observer.observe(byId("page-market"));observer.observe(row);
  window.addEventListener("yc:device",()=>{arrange();close();renderKline()});
  arrange();
  more.onclick=()=>{
    const on=tools.hidden;close();tools.hidden=!on;
    tools.style.left=Math.max(5,Math.min(innerWidth-tools.offsetWidth-10,more.getBoundingClientRect().left))+"px"
  };
  layout.onclick=()=>menu(layout,item("vertical","上下对齐")+item("split","双列对照")+item("auto","恢复自动高度"),key=>{
    if(key==="auto"){byId("kl-auto").classList.remove("on");byId("kl-auto").click();return}
    if(key==="split"&&(mk.panels[0]==="t"||mk.subInds.length<2)){toast("请在 K 线周期选中至少两个副图");return}
    document.body.classList.toggle("yc-split",key==="split");renderKline();klResize()
  });
  focus.onclick=()=>{
    close();focus.textContent=document.body.classList.toggle("yc-full")?"还原":"专注";requestAnimationFrame(klResize)
  };
  fold.onclick=()=>{close();document.body.classList.toggle("yc-fold");requestAnimationFrame(klResize)};
  tools.addEventListener("click",e=>{if((e.target as HTMLElement).closest("button:not(#kl-zin,#kl-zout)"))tools.hidden=true});
  const info=document.createElement("div");info.id="yc-info";info.innerHTML='<button>资讯 / 研报</button><button>市场指数</button>';
  byId("rightcol").before(info);
  info.querySelectorAll("button").forEach((b,i)=>b.onclick=()=>{
    const cls=i?"yc-index":"yc-info",on=!document.body.classList.contains(cls);
    close();document.body.classList.toggle(cls,on);
    if(on&&!i&&byId("brief-panel").classList.contains("collapsed"))byId("brief-fold").click()
  });
  document.addEventListener("pointerdown",e=>{
    const t=e.target as HTMLElement;
    if(!t.closest("#yc-tools,#yc-more,#yc-fly,#yc-info,#brief-panel,#tickerbar,.topbar"))close()
  });
  document.addEventListener("keydown",e=>{
    if(e.key==="Escape"){
      if(document.body.classList.contains("yc-full")&&fly.hidden&&tools.hidden&&!top.classList.contains("yc-search"))focus.click();
      close()
    }
    if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="k"&&desktop()){e.preventDefault();showSearch()}
    if((e.target as HTMLElement).closest("input,textarea,select,[contenteditable]")||e.ctrlKey||e.metaKey||!desktop())return;
    if(e.key==="/"){e.preventDefault();showSearch()}
    if(e.key.toLowerCase()==="f"&&byId("page-market").classList.contains("on"))focus.click()
  });
  byId("ginput").addEventListener("blur",()=>setTimeout(()=>{if(document.activeElement!==byId("ginput"))top.classList.remove("yc-search")},180));
  const modal=byId("modal-vip");
  modal.querySelector(".mdesc")!.outerHTML='<div class="yc-content" id="yc-shop"></div>';
  new MutationObserver(()=>{if(modal.classList.contains("on"))void renderShop(byId("yc-shop"))}).observe(modal,{attributeFilter:["class"]});
  void offers().then(d=>{setFreeFeatures(d.levels.find(l=>l.id==="free")?.features ?? [])}).catch(()=>{});
  window.addEventListener("storage",e=>{if(e.key==="yc_token")location.reload()});
  async function refresh(){
    const token=getToken();
    if (!token||document.hidden)return;
    try{
      const me=await authApi.me();
      if(token===getToken()&&JSON.stringify(getState().user)!==JSON.stringify(me)){
        setUser(me);renderKline();
        if(modal.classList.contains("on"))void renderShop(byId("yc-shop"))
      }
    }catch{ /* 断网保留视图，服务端继续核验 */ }
  }
  window.addEventListener("focus",()=>void refresh());setInterval(()=>void refresh(),60000);
}
