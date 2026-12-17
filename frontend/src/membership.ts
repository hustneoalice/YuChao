import { authApi, getToken, req } from "./api";
import { esc } from "./fmt";
import { getState, setUser } from "./store";
import { closeModals, toast } from "./ui";
import { openAuth } from "./auth";

interface Level {id:string; name:string; features:string[]}
interface Plan {id:string; name:string; level:string; unit:"day"|"month"; quantity:number; cents:number; enabled:boolean}
interface Catalog {levels:Level[]; plans:Plan[]}
interface Order {id:string; plan:Plan; created_at:string; status:string; email:string; trade?:string}
interface Options {ready:boolean; features:Record<string,string>}
interface Admin extends Options {catalog:Catalog; users:number; orders:Order[]}
export const offers = () => req<Options & Catalog & {current:string}>("/membership");
const money = (n:number) => "¥" + (n/100).toFixed(2);
const status:Record<string,string> = {pending:"待付款",expired:"已过期",paid:"已开通",review:"已收款 · 待复核"};
const duration = (p:Plan) => p.quantity + (p.unit === "day" ? " 天" : " 个月");
const features = (level:Level, labels:Options["features"]) =>
  level.features.map(f => esc(labels[f])).join("、") || "基础看盘";
const history = (orders:Order[], admin = false) =>
  `<div class="yc-scroll"><table><thead><tr><th>创建时间</th><th>套餐</th><th>金额</th><th>状态</th><th>订单号${admin?" / 支付流水":""}</th></tr></thead><tbody>` +
  orders.map(o=>`<tr><td>${esc(o.created_at.slice(0,16).replace("T"," "))}${admin?"<br>"+esc(o.email):""}</td><td>${esc(o.plan.name)} · ${duration(o.plan)}</td><td>${money(o.plan.cents)}</td><td>${status[o.status]}</td><td>${esc(o.id)}${admin?"<br>"+esc(o.trade):""}</td></tr>`).join("") +
  `</tbody></table>${orders.length?"":"<p>暂无订单</p>"}</div>`;

export async function renderShop(host:HTMLElement) {
  const token = getToken();
  host.innerHTML = "<p>正在读取会员权益…</p>";
  try {
    const [data,orders] = await Promise.all([offers(), token ? req<Order[]>("/membership/orders") : Promise.resolve([])]);
    if (getToken() !== token || !host.isConnected) return;
    const current = data.levels.find(l=>l.id===data.current);
    const user = getState().user;
    const paid = data.levels.filter(l=>data.plans.some(p=>p.level===l.id));
    const until = user?.trial_until || user?.pro_expires_at?.slice(0,10);
    host.innerHTML = `<header><h3>${token?esc(current?.name || "管理员"):"未登录"} ${until?" · 至 "+esc(until):""}</h3><button class="hbtn" id="yc-refresh">${token?"刷新权益":"登录 / 注册"}</button></header>
      <p>${current?features(current,data.features):"全部功能"}</p>
      ${paid.map(l=>`<section><h3>${esc(l.name)}</h3><p>${features(l,data.features)}</p><div class="yc-plans">${data.plans.filter(p=>p.level===l.id).map(p=>
        `<button data-buy="${p.id}" ${!data.ready || data.current==="admin"?"disabled":""}><b>${esc(p.name)}</b><strong>${money(p.cents)}</strong>${duration(p)}</button>`).join("")}</div></section>`).join("")}
      <p>${!paid.length?"暂无在售套餐，可使用下方兑换码。":data.ready?"支付宝单次购买，不自动扣费。同等级续费顺延，支付后可刷新权益。":"在线收款尚未开放。"}</p>
      ${orders.length?"<h3>我的订单</h3>"+history(orders):""}`;
    const login = () => { closeModals(); openAuth(); };
    host.querySelector("#yc-refresh")!.addEventListener("click", async () => {
      if (!token || token !== getToken()) return login();
      try {
        const me = await authApi.me();
        if (token !== getToken()) return;
        setUser(me);
        void renderShop(host);
      } catch { toast("登录状态已过期，请重新登录"); }
    });
    host.querySelectorAll<HTMLButtonElement>("[data-buy]").forEach(b=>b.onclick=async()=>{
      if (!token || token !== getToken()) return login();
      const p = data.plans.find(x=>x.id===b.dataset.buy)!;
      const name = data.levels.find(l=>l.id===p.level)!.name;
      if (!confirm(`购买 ${name} · ${p.name}（${duration(p)}），共 ${money(p.cents)}。\n将前往支付宝付款，不自动续订。`)) return;
      b.disabled=true;
      try {
        const bill = await req<{url:string}>("/membership/orders",{method:"POST",body:p});
        if (getToken()===token && new URL(bill.url).origin==="https://openapi.alipay.com") location.assign(bill.url);
      } catch(e){ toast((e as Error).message); b.disabled=false; }
    });
  } catch (e) { host.textContent=(e as Error).message; }
}

export async function renderConsole(host:HTMLElement) {
  const data = await req<Admin>("/admin/membership");
  if (!host.isConnected || getState().user?.role !== "admin") return;
  const {levels,plans}=data.catalog;
  const newId=()=> "m"+Date.now().toString(36);
  function draw(){
    const sellable=levels.filter(l=>!["trial","free"].includes(l.id));
    host.innerHTML=`<div class="yc-metrics">
      <div>用户总数<b>${data.users}</b></div><div>会员等级<b>${levels.length}</b></div>
      <div>上架套餐<b>${plans.filter(p=>p.enabled).length}</b></div><div>支付宝配置<b>${data.ready?"已配置":"未就绪"}</b></div></div>
      <section><header><h3>等级与功能</h3><button class="hbtn" id="yc-add-level">＋ 新增等级</button></header>
      <p>注册体验天数在用户管理设置。共振依赖监控，导出依赖筛选，三因子依赖核心标。基础行情、自选和数据更新看板始终开放。</p>
      <div class="yc-scroll"><table><thead><tr><th>功能</th>${levels.map((l,i)=>`<th><input aria-label="等级名称" maxlength="24" class="field" data-level="${i}" value="${esc(l.name)}"><br>${({free:"默认",trial:"注册体验",pro:"原有 VIP"} as Record<string,string>)[l.id] || "自定义"}</th>`).join("")}</tr></thead>
      <tbody>${Object.entries(data.features).map(([k,n])=>`<tr><td>${esc(n)}</td>${levels.map((l,i)=>`<td><input type="checkbox" data-feature="${k}" data-i="${i}" aria-label="${esc(l.name+" "+n)}" ${l.features.includes(k)?"checked":""}></td>`).join("")}</tr>`).join("")}</tbody></table></div></section>
      <section><header><h3>套餐与价格</h3><button class="hbtn" id="yc-add-plan">＋ 新增套餐</button></header>
      <p>按自然月或天数设置。仅上架且收款就绪的套餐可支付。修改不会更改已生成订单的价格和时长。</p>
      <div class="yc-scroll"><table><thead><tr><th>名称</th><th>等级</th><th>时长</th><th>单位</th><th>价格（元）</th><th>上架</th></tr></thead>
      <tbody>${plans.map((p,i)=>`<tr data-plan="${i}">
      <td><input aria-label="套餐名称" class="field" maxlength="32" value="${esc(p.name)}"></td>
      <td><select aria-label="套餐等级" class="field">${sellable.map(l=>`<option value="${l.id}" ${l.id===p.level?"selected":""}>${esc(l.name)}</option>`).join("")}</select></td>
      <td><input class="field" aria-label="时长" type="number" min="1" max="${p.unit==="day"?3650:120}" value="${p.quantity}"></td>
      <td><select class="field" aria-label="单位"><option value="month">月</option><option value="day" ${p.unit==="day"?"selected":""}>天</option></select></td>
      <td><input class="field" aria-label="价格" type="number" min="0" max="100000" step=".01" placeholder="待定" value="${p.cents?p.cents/100:""}"></td>
      <td><input type="checkbox" aria-label="上架" ${p.enabled?"checked":""}></td></tr>`).join("")}</tbody></table></div></section>
      <header class="yc-save"><span id="yc-hint">保存后将影响对应等级的全部用户</span><button class="hbtn primary" id="yc-save">保存等级与套餐</button></header>
      <section><header><h3>最近订单 · 最多 100 笔</h3><button class="hbtn" id="yc-reload">刷新订单</button></header><div id="yc-history">${history(data.orders,true)}</div></section>`;
    host.querySelectorAll<HTMLInputElement>("[data-level]").forEach(el=>el.onchange=()=>{
      const l=levels[Number(el.dataset.level)];
      l.name=el.value.trim();
      host.querySelectorAll<HTMLOptionElement>(`option[value="${l.id}"]`).forEach(option=>option.text=l.name);
    });
    host.querySelectorAll<HTMLInputElement>("[data-feature]").forEach(el=>el.onchange=()=>{
      const l=levels[Number(el.dataset.i)],key=el.dataset.feature!;
      l.features=el.checked?[...l.features,key]:l.features.filter(x=>x!==key);
    });
    host.querySelectorAll<HTMLElement>("[data-plan]").forEach(row=>{
      const p=plans[Number(row.dataset.plan)];
      const [name,qty,price,enabled]=row.querySelectorAll("input");
      const [level,unit]=row.querySelectorAll("select");
      row.onchange=()=>{
        qty.max=unit.value==="month"?"120":"3650";
        Object.assign(p,{name:name.value.trim(),level:level.value,quantity:Number(qty.value),unit:unit.value,
          cents:Math.round(Number(price.value)*100),enabled:enabled.checked});
      };
    });
    host.querySelector<HTMLButtonElement>("#yc-add-level")!.onclick=()=>{
      levels.push({id:newId(),name:"新等级",features:[...levels[0].features]});draw()
    };
    host.querySelector<HTMLButtonElement>("#yc-add-plan")!.onclick=()=>{
      plans.push({id:newId(),level:"pro",name:"新套餐",unit:"month",quantity:1,cents:0,enabled:false});draw()
    };
    host.querySelector<HTMLButtonElement>("#yc-save")!.onclick=async()=>{
      const hint=host.querySelector("#yc-hint")!;
      if ([...host.querySelectorAll("input")].some(el=>!el.reportValidity()) || plans.some(p=>!p.name||p.quantity<1||(p.enabled&&!p.cents))) {
        hint.textContent="请检查套餐名称、时长和上架价格";return
      }
      try{
        await req("/admin/membership",{method:"PUT",body:{levels,plans}});
        hint.textContent="已保存 · "+new Date().toLocaleTimeString();toast("会员配置已保存")
      }catch(e){hint.textContent=(e as Error).message}
    };
    host.querySelector<HTMLButtonElement>("#yc-reload")!.onclick=async()=>{
      try{data.orders=(await req<Admin>("/admin/membership")).orders;host.querySelector("#yc-history")!.innerHTML=history(data.orders,true)}
      catch(e){toast((e as Error).message)}
    }
  }
  draw();
}
