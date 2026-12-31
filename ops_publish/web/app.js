// 智能运维监控平台 - 前端 SPA（原生 JS，无框架）
/* P2：图表色板经 ds-tokens.js 统一消费 --ds-* 令牌（缺脚本时回退原固定值）
 * P3：改为惰性求值（函数），主题切换后重新读取令牌，图表可跟随暗色重绘 */
const getPalette = () => (window.DS ? DS.palette() :
  ["#0A7F4B","#2AB381","#7FD1A6","#4A90D9","#FF9F40","#E84C3D","#F2C94C","#9B59B6","#1ABC9C","#34495E"]);
const green = () => (window.DS ? (DS.get("brand") || "#0A7F4B") : "#0A7F4B");

let ME = null;
let CUR = {module:null, sub:null};
// 当前视图的 OpsUI 控制器（自由排版 / 字段排序 / 下钻），路由切换前销毁避免实例累积
let UI_CTRL = null;

// ---------- 工具 ----------
async function api(path, opts){
  const r = await fetch(path, opts || {});
  if(!r.ok){
    if(r.status === 401){ showLogin(); throw new Error("未登录"); }
    if(r.status === 403){ const j = await r.json().catch(()=>({})); throw new Error("无权限：" + (j.perm||"")); }
    throw new Error("HTTP "+r.status);
  }
  return r.json();
}

// 概览卡片图标：按业务语义归类，保证各模块概览页图标规格统一、栅格对齐
// R3.2：emoji 值改为 icons.js 图标名，由 DS.icon() 统一渲染 SVG
const OV_ICONS = [
  [/告警|事件|异常|故障/, "alert"], [/日志|检索|采集|接入/, "scroll"],
  [/指标|采样|时序|监控点/, "trending-up"], [/系统|业务|台账|配置项|CI/, "server"],
  [/健康|可用|达标|评分/, "heart"], [/部门|机构|组织/, "building"],
  [/用户|账号|人员|值班/, "user"], [/角色|权限|策略/, "key"],
  [/工单|处置|闭环|恢复/, "ticket"], [/任务|作业|调度|运行/, "clock"],
  [/报表|报告|统计|分析/, "chart"], [/归档|存储|容量|数据湖/, "archive"],
  [/渠道|通知|订阅|消息/, "mail"], [/变更|发布|部署/, "rocket"],
  [/SLO|预算|可靠性|事故/, "shield"], [/组件|服务|实例|节点/, "puzzle"],
  [/规则|配置|参数/, "settings"], [/趋势|同比|环比|增长/, "trending-down"]
];
function overviewIcon(label, module){
  for(const [re, ico] of OV_ICONS){ if(re.test(label)) return ico; }
  return ({workbench:"home", health:"heart", task:"clock", alert:"alert", log:"scroll",
    metric:"trending-up", cmdb:"archive", sre:"shield", screen:"monitor", report:"chart",
    pm:"satellite", config:"wrench", sys:"settings"})[module] || "list";
}

// R3.2：emoji → DS.icon 映射（后端菜单/命令面板图标 SVG 化；未映射时转义回退原字符）
// 键与 service/iam.py MENU 的 icon emoji 一一对应（变体选择符 U+FE0F 已剥离）
const EMOJI2ICON = {
  "🏠":"home","💚":"heart","⏱":"clock","🔔":"bell","📜":"scroll","📈":"trending-up",
  "🗂":"archive","📺":"monitor","🛡":"shield","📊":"chart","🛰":"satellite","⚙":"settings",
  "📖":"book","❓":"help-circle","🔧":"wrench","📡":"satellite"
};
function menuIcon(ico, size){
  if(ico == null || ico === "") return "";
  const name = EMOJI2ICON[String(ico).replace(/\uFE0F/g, "")];
  if(name && window.DS && DS.icon) return DS.icon(name, size || 15);
  return escHtml(ico);
}
// R3.2：按图标名取 SVG（icons.js 缺失时回退占位字符）
function dsIco(name, size, fb){
  return (window.DS && DS.icon) ? DS.icon(name, size) : (fb || "");
}

function statusClass(t){
  if(["正常","健康","启用","成功","已恢复","已达标","在线"].includes(t)) return "b-ok";
  if(["预警","降级","审批中","处理中"].includes(t)) return "b-warn";
  if(["告警","异常","失败","离线","停用","已回滚"].includes(t)) return "b-alarm";
  return "b-off";
}
function levelClass(t){
  return {"紧急":"b-alarm","严重":"b-warn","一般":"b-ok","提示":"b-ok"}[t] || "b-off";
}

// ---------- 启动 ----------
async function boot(){
  try{
    ME = await api("/api/me");
    showApp();
  }catch(e){
    showLogin();
  }
}
function showLogin(){
  document.getElementById("login").style.display="flex";
  document.getElementById("app").style.display="none";
}
function showApp(){
  document.getElementById("login").style.display="none";
  document.getElementById("app").style.display="flex";
  renderTopbar();
  renderSidebar();
  renderQuick();
  if(!window.__sbInit){ sbInit(); window.__sbInit=true; }
  loadRemotePrefs();
  // 支持 #模块/子菜单?k=v 深链接（便于分享与直接打开指定视图，params 为下钻筛选上下文）
  const h=parseHash();
  // 旧深链接（合并前的 module/sub）通过别名解析到合并入口，仍可直接打开
  const target = (ME.menu_aliases||{})[h.module+"/"+h.sub] || (h.module+"/"+h.sub);
  const tp = target.split("/");
  const hMenu = (ME.menu||[]).find(m=>m.key===tp[0]);
  if(h.sub && hMenu && hMenu.sub.some(s=>s.key===tp[1])) openSub(h.module, h.sub, false, h.params);
  else openSub("workbench","overview");
}

// ---------- 顶栏 ----------
function renderTopbar(){
  const tSel = document.getElementById("tenantSel");
  tSel.innerHTML = "";
  (ME.tenants||[]).forEach(t=>{
    const o=document.createElement("option");
    o.value=t.id; o.textContent=t.name;
    if(t.id===ME.tenant) o.selected=true;
    tSel.appendChild(o);
  });
  document.getElementById("userBox").textContent = ME.username + "（" + (ME.roles||[]).join(",") + "）";
  const scope = ME.scope || {};
  const box = document.getElementById("scopeBox");
  box.textContent = "数据范围：" + (scope.label || "全部数据");
  box.title = "生效策略：" + (scope.source || "默认规则") + "｜功能权限 " +
    (ME.perm_total||0) + " 项｜可见菜单 " + (ME.menu_subs||0) + " 个";
  // 全局命令面板入口（Ctrl/⌘ + K 也可唤起）
  const bar = document.querySelector(".topbar-right");
  if(bar && !document.getElementById("cmdkBtn")){
    const b=document.createElement("button");
    b.id="cmdkBtn"; b.className="btn-ghost"; b.title="全局检索（Ctrl/⌘ + K）";
    b.innerHTML=dsIco("search",14)+" 检索 <kbd style='font-size:10px;opacity:.7'>⌘K</kbd>";
    b.onclick=()=>cmdkOpen();
    bar.insertBefore(b, bar.firstChild);
  }
  // 只读分享入口（需 ext:admin；V4）
  const isAdmin = (ME.perms||[]).includes("ext:admin") || (ME.perms||[]).includes("*");
  if(bar && isAdmin && !document.getElementById("shareBtn")){
    const b=document.createElement("button");
    b.id="shareBtn"; b.className="btn-ghost"; b.title="为当前视图生成免登录只读分享链接";
    b.setAttribute("aria-label","生成只读分享链接");
    b.innerHTML='<span aria-hidden="true">'+dsIco("link",14)+"</span> 分享";
    b.onclick=()=>shareCurrent();
    bar.insertBefore(b, bar.firstChild);
  }
  // 暗色主题切换（快捷明暗；完整外观设置见「外观」面板）
  if(bar && !document.getElementById("themeBtn")){
    const tb=document.createElement("button");
    tb.id="themeBtn"; tb.className="btn-ghost"; tb.title="切换亮色 / 暗色主题";
    tb.setAttribute("aria-label","切换亮色 / 暗色主题");
    tb.innerHTML='<span aria-hidden="true">'+dsIco("moon",14)+"</span> 主题";
    tb.onclick=()=>{
      const cur=document.documentElement.dataset.theme==="dark"?"dark":"light";
      applyThemeMode(cur==="dark"?"light":"dark");
    };
    bar.appendChild(tb);
  }
  // 外观设置面板（T1：多主题色 + RGB 自由调节 + 明暗模式）
  if(bar && !document.getElementById("settingsBtn") && window.ThemePanel){
    const sb=document.createElement("button");
    sb.id="settingsBtn"; sb.className="btn-ghost"; sb.title="主题与外观设置（主题色 / 明暗 / 显示偏好）";
    sb.setAttribute("aria-label","打开主题与外观设置");
    sb.innerHTML='<span aria-hidden="true">'+dsIco("palette",14)+"</span> 外观";
    sb.onclick=()=>ThemePanel.open();
    bar.appendChild(sb);
  }
  // 站内信铃铛（V4）
  if(bar && !document.getElementById("bellBtn")){
    const b=document.createElement("button");
    b.id="bellBtn"; b.className="btn-ghost"; b.title="站内信";
    b.setAttribute("aria-label","站内信");
    b.style.position="relative";
    b.innerHTML='<span aria-hidden="true">'+dsIco("bell",14)+'</span><span id="bellBadge" style="display:none;position:absolute;top:-4px;right:-6px;'+
      'background:#e64545;color:#fff;font-size:10px;line-height:14px;min-width:16px;'+
      'border-radius:8px;padding:0 3px;text-align:center"></span>';
    b.onclick=()=>bellToggle();
    bar.insertBefore(b, bar.firstChild);
    bellPoll();
    if(!window.__bellTimer) window.__bellTimer = setInterval(bellPoll, 30000);
  }
}

// ---------- V4 站内信铃铛 ----------
async function bellPoll(){
  try{
    const r = await api("/api/inbox/bell");
    const badge = document.getElementById("bellBadge");
    if(!badge) return;
    if(r.unread > 0){ badge.style.display=""; badge.textContent = r.unread > 99 ? "99+" : r.unread; }
    else badge.style.display="none";
    window.__bellTop = r.top || [];
  }catch(e){ /* 静默：铃铛不影响主流程 */ }
}
function bellToggle(){
  const old = document.getElementById("bellPanel");
  if(old){ old.remove(); return; }
  const p = document.createElement("div");
  p.id = "bellPanel";
  p.style.cssText = "position:fixed;z-index:9999;width:360px;max-height:440px;overflow:auto;"+
    "background:#fff;border:1px solid #d8e4dc;border-radius:10px;box-shadow:0 8px 30px rgba(0,60,30,.16);"+
    "padding:10px;font-size:12px";
  const top = window.__bellTop || [];
  let h = '<div style="display:flex;align-items:center;margin-bottom:6px">'+
    '<b style="flex:1;font-size:13px">📬 站内信</b>'+
    '<a href="javascript:;" id="bellReadAll" style="color:var(--ds-brand-600,#006A34);margin-right:8px">全部已读</a>'+
    '<a href="javascript:;" id="bellSub" style="color:#4a90d9">订阅设置</a></div>';
  if(!top.length) h += '<div style="color:#889;padding:16px 0;text-align:center">暂无消息</div>';
  else h += top.map(m=>{
    const dot = m.read ? "" : '<span style="display:inline-block;width:6px;height:6px;'+
      'border-radius:50%;background:#e64545;margin-right:5px"></span>';
    return '<div class="bell-item" data-mid="'+(m.id||"")+'" style="padding:7px 6px;border-bottom:1px dashed #e4ede7;'+
      'cursor:pointer;line-height:1.5">'+dot+
      '<b>'+esc(String(m.title||"站内信"))+'</b>'+
      '<div style="color:#67757c;margin-top:2px">'+esc(String(m.body||"").slice(0,80))+'</div>'+
      '<div style="color:#9aa8a0;font-size:10.5px;margin-top:2px">'+
      esc(String(m.time||""))+' · '+esc(String(m.level||""))+' · '+esc(String(m.via||""))+'</div></div>';
  }).join("");
  p.innerHTML = h;
  document.body.appendChild(p);
  const r = document.getElementById("bellBtn").getBoundingClientRect();
  p.style.top = (r.bottom + 8) + "px";
  p.style.right = Math.max(8, window.innerWidth - r.right) + "px";
  p.querySelectorAll(".bell-item").forEach(el=>{
    el.onclick = async ()=>{
      const mid = el.dataset.mid;
      const item = top.find(x=>x.id===mid) || {};
      try{ if(!item.read) await api("/api/inbox/read", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({id:mid})}); }catch(e){}
      p.remove();
      const ref = item.ref || {};
      if(ref.module && ref.sub){
        openSub(ref.module, ref.sub, false, ref.params||{});
      }else bellPoll();
    };
  });
  const ra = document.getElementById("bellReadAll");
  if(ra) ra.onclick = async ()=>{
    try{ await api("/api/inbox/read-all", {method:"POST"}); }catch(e){}
    p.remove(); bellPoll(); if(window.OpsUI) OpsUI.toast ? OpsUI.toast("已全部标记已读") : null;
  };
  const sb = document.getElementById("bellSub");
  if(sb) sb.onclick = ()=>bellSubDialog(p);
}
async function bellSubDialog(panel){
  let sub = {};
  try{ sub = (await api("/api/inbox/sub")).sub || {}; }catch(e){}
  const lv = sub.min_level || "一般";
  const p = panel || document.getElementById("bellPanel");
  const dlg = document.createElement("div");
  dlg.style.cssText = "position:fixed;z-index:10000;width:300px;background:#fff;border:1px solid #d8e4dc;"+
    "border-radius:10px;box-shadow:0 8px 30px rgba(0,60,30,.18);padding:12px;font-size:12px";
  dlg.innerHTML = '<b style="font-size:13px">站内信订阅设置</b>'+
    '<div style="margin:8px 0">最低接收级别</div>'+
    '<select id="bellSubLv" style="width:100%;padding:5px">'+
      ["紧急","严重","一般","提示"].map(x=>'<option'+(x===lv?" selected":"")+'>'+x+'</option>').join("")+
    '</select>'+
    '<div style="color:#889;margin-top:6px;line-height:1.6">紧急/严重告警始终触达当值主值班；'+
      '此处级别为站内信接收下限。</div>'+
    '<div style="margin-top:10px;text-align:right">'+
    '<button id="bellSubCancel" style="margin-right:6px;padding:4px 10px;border:1px solid #ccd;border-radius:6px;background:#fff;cursor:pointer">取消</button>'+
    '<button id="bellSubSave" style="padding:4px 10px;border:1px solid var(--ds-brand,#0A7F4B);border-radius:6px;background:var(--ds-brand,#0A7F4B);color:var(--ds-on-brand,#000);cursor:pointer">保存</button></div>';
  document.body.appendChild(dlg);
  dlg.querySelector("#bellSubCancel").onclick = ()=>dlg.remove();
  dlg.querySelector("#bellSubSave").onclick = async ()=>{
    try{
      await api("/api/inbox/sub/save", {method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({min_level:dlg.querySelector("#bellSubLv").value})});
      dlg.remove(); if(p) p.remove(); bellPoll();
    }catch(e){ alertModal("保存失败", "保存失败：" + e.message); }
  };
}
function esc(s){ const d=document.createElement("div"); d.textContent=s==null?"":String(s); return d.innerHTML; }
// 全局轻量操作反馈：替代散落的 alert，不阻塞操作
// P1 交互件收敛：统一委托 OpsUI.toast（ops-ui.js 先于本文件加载），本地实现仅作兜底
let __toastEl = null;
function toast(msg, isError){
  if (window.OpsUI && OpsUI.toast) { OpsUI.toast(msg, isError); return; }
  let el = __toastEl;
  if(!el || !el.parentNode){
    el = document.createElement("div");
    el.id = "opsToast";
    el.style.cssText = "position:fixed;z-index:10001;left:50%;bottom:38px;transform:translateX(-50%);"+
      "max-width:520px;padding:9px 16px;border-radius:8px;font-size:12.5px;box-shadow:0 6px 24px rgba(0,50,25,.18);"+
      "background:var(--ds-brand-50,#EEF6F2);color:var(--ds-brand-600,#006A34);border:1px solid var(--ds-brand-200,#C0EDD6);transition:opacity .2s";
    document.body.appendChild(el);
    __toastEl = el;
  }
  el.textContent = String(msg || "");
  el.style.background = isError ? "#fdecec" : "var(--ds-brand-50,#EEF6F2)";
  el.style.color = isError ? "#c0392b" : "var(--ds-brand-600,#006A34)";
  el.style.borderColor = isError ? "#f3c1c1" : "var(--ds-brand-200,#C0EDD6)";
  el.style.opacity = "1";
  clearTimeout(el.__timer);
  el.__timer = setTimeout(()=>{ el.style.opacity="0"; setTimeout(()=>{ if(el.parentNode) el.remove(); __toastEl=null; },220); }, 2600);
}

// ---------- V4 只读分享 ----------
async function shareCurrent(){
  try{
    const r = await api("/api/ext/v4/share/create", {method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({module:CUR.module, sub:CUR.sub, ttl_hours:72})});
    const url = location.origin + r.url;
    try{ await navigator.clipboard.writeText(url); }catch(e){}
    const dlg = document.createElement("div");
    dlg.style.cssText = "position:fixed;z-index:10000;top:56px;right:16px;width:430px;background:#fff;"+
      "border:1px solid #d8e4dc;border-radius:10px;box-shadow:0 8px 30px rgba(0,60,30,.18);padding:14px;font-size:12px";
    dlg.innerHTML = '<b style="font-size:13px">🔗 只读分享已生成（72 小时有效）</b>'+
      '<input readonly value="'+esc(url)+'" style="width:100%;margin:8px 0;padding:6px;border:1px solid #ccd;border-radius:6px;font-size:11px">'+
      '<div style="color:#889;line-height:1.6">链接已复制到剪贴板（如未成功请手动复制）。外部用户免登录查看当前视图只读数据，'+
      '可在「系统管理 → 分享链接」吊销。</div>'+
      '<div style="text-align:right"><button style="padding:4px 10px;border:1px solid #ccd;border-radius:6px;background:#fff;cursor:pointer" onclick="this.parentElement.remove()">关闭</button></div>';
    document.body.appendChild(dlg);
    setTimeout(()=>{ if(dlg.parentNode) dlg.remove(); }, 15000);
  }catch(e){ alertModal("分享失败", "分享失败：" + e.message); }
}

// 权限联动：系统管理页保存用户/角色/功能权限/数据权限后，门户即时刷新菜单与范围
async function syncPerm(){
  try{
    ME = await api("/api/me");
    renderTopbar(); renderSidebar(); renderQuick();
    const m = (ME.menu||[]).find(x=>x.key===CUR.module);
    if(!m || !m.sub.some(s=>s.key===CUR.sub)){
      openSub("workbench","overview");
    }else{
      openSub(CUR.module, CUR.sub, true);
    }
  }catch(e){ /* 会话失效时由 api() 统一处理 */ }
}
document.getElementById("syncBtn").addEventListener("click", syncPerm);
window.addEventListener("message", (e)=>{
  if(e.data && (e.data.type==="perm-changed" || e.data==="perm-changed")) syncPerm();
});
window.addEventListener("focus", ()=>{
  if(ME && sessionStorage.getItem("ops_perm_dirty")==="1"){
    sessionStorage.removeItem("ops_perm_dirty"); syncPerm();
  }
});
document.getElementById("tenantSel").addEventListener("change", async (e)=>{
  await api("/api/tenant/switch",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({tenant:e.target.value})});
  ME = await api("/api/me");
  renderTopbar(); renderQuick();
  openSub(CUR.module, CUR.sub, true);
});
document.getElementById("logoutBtn").addEventListener("click", async ()=>{
  await api("/api/logout",{method:"POST"}).catch(()=>{});
  ME=null; showLogin();
});

// ---------- 主题（T1：明暗 × 品牌色双维，模式持久化 + 账号漫游）----------
// mode：light / dark / auto（跟随系统）；实际生效值经 resolveTheme 折算为 light/dark
function themeMode(){
  try{ return localStorage.getItem("ops.theme.mode") || localStorage.getItem("opsui.theme") || "light"; }catch(e){ return "light"; }
}
function resolveTheme(m){
  m = m || themeMode();
  if(m === "auto"){
    try{ return matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"; }catch(e){ return "light"; }
  }
  return m === "dark" ? "dark" : "light";
}
function applyTheme(theme, opts){
  opts = opts || {};
  theme = theme === "dark" ? "dark" : "light";
  document.documentElement.dataset.theme = theme;
  try{ localStorage.setItem("ops.theme", theme); localStorage.setItem("opsui.theme", theme); }catch(e){}
  // 品牌色按当前明暗重新派生：内联 CSS 变量优先级高于暗色选择器，须重算注入
  if(window.DS && DS.brand()){ try{ DS.setBrand(DS.brand(), {dark: theme==="dark", persist:false}); }catch(e){} }
  if(window.DS && DS.emit){ try{ DS.emit(); }catch(e){} }
  const btn = document.getElementById("themeBtn");
  if(btn) btn.innerHTML = theme === "dark"
    ? '<span aria-hidden="true">'+dsIco("sun",14)+"</span> 主题"
    : '<span aria-hidden="true">'+dsIco("moon",14)+"</span> 主题";
  broadcastTheme();
  if(opts.savePrefs !== false) saveThemePrefs();
}
function applyThemeMode(modeSel, opts){
  try{ localStorage.setItem("ops.theme.mode", modeSel); }catch(e){}
  applyTheme(resolveTheme(modeSel), opts);
}
// 门户统一主题出口：ThemePanel / 顶栏按钮 / 深链共用（theme-panel.js 优先委托此函数）
window.applyThemeUI = function(theme, hex){
  if(hex !== undefined && hex !== null && window.DS){ try{ DS.setBrand(hex, {dark: theme==="dark"}); }catch(e){} }
  applyTheme(theme);
};
function broadcastTheme(){
  const theme = document.documentElement.dataset.theme || "light";
  const brand = (window.DS && DS.brand()) || null;
  document.querySelectorAll("iframe").forEach(fr=>{
    try{ fr.contentWindow && fr.contentWindow.postMessage({type:"ops:theme", theme, brand}, "*"); }catch(e){}
  });
}
// 明暗 / 品牌色变化合并保存到账号偏好（/api/prefs，跨设备漫游；离线时静默）
let __prefsTimer = null;
function saveThemePrefs(){
  clearTimeout(__prefsTimer);
  __prefsTimer = setTimeout(async ()=>{
    try{
      await api("/api/prefs", {method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify({prefs:{theme: themeMode(), brand: (window.DS && DS.brand()) || null}})});
      if(window.ThemePanel && ThemePanel.syncStatus) ThemePanel.syncStatus();
    }catch(e){ /* 未登录 / 离线：沿用本地存储 */ }
  }, 800);
}
// auto 模式：跟随系统明暗偏好即时切换
try{
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", ()=>{
    if(themeMode() === "auto") applyTheme(resolveTheme("auto"));
  });
}catch(e){}
(function initTheme(){
  let saved = "light";
  try{ saved = localStorage.getItem("ops.theme") || localStorage.getItem("opsui.theme") || "light"; }catch(e){}
  // 支持 ?theme=dark 深链（便于视觉验收与分享）；显式查询参数优先于本地偏好
  try{
    const q = new URLSearchParams(location.search).get("theme");
    if(q === "dark" || q === "light") saved = q;
  }catch(e){}
  document.documentElement.dataset.theme = saved === "dark" ? "dark" : "light";
  // 首屏应用本地品牌色（避免登录后闪色；账号漫游值在登录成功后再合并）
  if(window.DS && DS.initBrand){ try{ DS.initBrand(); }catch(e){} }
})();
// 登录后合并账号偏好：后端为准（多设备一致的来源），?theme= 深链仍最优先
async function loadRemotePrefs(){
  let deepLink = false;
  try{ deepLink = ["dark","light"].includes(new URLSearchParams(location.search).get("theme")); }catch(e){}
  try{
    const r = await api("/api/prefs");
    const p = r.prefs || {};
    if(p.theme && typeof p.theme === "string"){ try{ localStorage.setItem("ops.theme.mode", p.theme); }catch(e){} }
    if(window.DS && DS.colorKit){
      if(p.brand && DS.colorKit.isValidHex(p.brand)){
        try{ localStorage.setItem("ops.brand.v1", p.brand); }catch(e){}
        DS.setBrand(p.brand, {dark: resolveTheme(p.theme) === "dark"});
      }else if(p.brand === null){
        try{ localStorage.removeItem("ops.brand.v1"); }catch(e){}
        DS.setBrand(null, {dark: resolveTheme(p.theme) === "dark"});
      }
    }
    if(!deepLink) applyTheme(resolveTheme(p.theme || themeMode()), {savePrefs:false});
  }catch(e){ /* 会话失效由 api() 统一处理；离线沿用本地 */ }
}

// ---------- 登录 ----------
// 演示账号一键填入（只填表单，不自动提交；真实登录流程不变）
document.querySelectorAll(".demo-acct").forEach(function (btn) {
  btn.addEventListener("click", function () {
    document.getElementById("username").value = btn.dataset.u || "";
    document.getElementById("password").value = btn.dataset.p || "";
    document.getElementById("loginErr").textContent = "";
    document.querySelectorAll(".demo-acct").forEach(function (b) { b.classList.remove("picked"); });
    btn.classList.add("picked");
  });
});
document.getElementById("loginForm").addEventListener("submit", async (e)=>{
  e.preventDefault();
  const u=document.getElementById("username").value;
  const p=document.getElementById("password").value;
  const err=document.getElementById("loginErr");
  err.textContent="";
  try{
    const r=await fetch("/api/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({username:u,password:p})});
    if(!r.ok){ err.textContent="用户名或密码错误"; return; }
    ME=await api("/api/me"); showApp();
  }catch(ex){ err.textContent="登录失败："+ex.message; }
});

// ---------- 最近访问 / 我的收藏 / 批量行操作 ----------
const RECENT_KEY="ops.recent.v1", FAV_KEY="ops.fav.v1";
function lsRead(k, d){ try{ return JSON.parse(localStorage.getItem(k)) ?? d; }catch(e){ return d; } }
function lsWrite(k, v){ try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){} }
function subTitle(m, s){
  const mod=(ME.menu||[]).find(x=>x.key===m);
  const it=mod && (mod.sub||[]).find(x=>x.key===s);
  return (it && it.title) || (mod && mod.title + " / " + s) || (m+"/"+s);
}
function pushRecent(){
  // T2.1：导航记录带下钻参数；同视图不同口径分别留痕，回放/收藏都能还原上下文
  const p=CUR.params||{};
  const pkey=JSON.stringify(p);
  const list=lsRead(RECENT_KEY, []).filter(x=>!(x.m===CUR.module && x.s===CUR.sub && JSON.stringify(x.p||{})===pkey));
  const label=subTitle(CUR.module,CUR.sub)+
    (Object.keys(p).filter(k=>p[k]).length?" · "+Object.keys(p).filter(k=>p[k]).map(k=>p[k]).join("/"):"");
  list.unshift({m:CUR.module, s:CUR.sub, p, t:label});
  lsWrite(RECENT_KEY, list.slice(0,8));
}
function favList(){ return lsRead(FAV_KEY, []); }
function isFav(){
  const pkey=JSON.stringify(CUR.params||{});
  return favList().some(x=>x.m===CUR.module && x.s===CUR.sub && JSON.stringify(x.p||{})===pkey);
}
function toggleFav(){
  const list=favList();
  const pkey=JSON.stringify(CUR.params||{});
  const i=list.findIndex(x=>x.m===CUR.module && x.s===CUR.sub && JSON.stringify(x.p||{})===pkey);
  if(i>=0){ list.splice(i,1); toast("已取消收藏"); }
  else{ list.push({m:CUR.module,s:CUR.sub,p:CUR.params||{},t:subTitle(CUR.module,CUR.sub)}); toast("已加入我的收藏"); }
  lsWrite(FAV_KEY, list);
  const b=document.getElementById("favBtn");
  if(b) b.textContent = isFav() ? "★ 已收藏" : "☆ 收藏本页";
  const c=document.getElementById("crumbFav");
  if(c) c.textContent = isFav() ? "★" : "☆";
  renderSbExtras();
}
// 侧栏「我的收藏 / 最近访问」区：导航后局部刷新，不重建整棵菜单
function renderSbExtras(el){
  if(!el) el=document.querySelector(".sb-extras");
  if(!el) return;
  const fav=favList();
  const favKeys=new Set(fav.map(x=>x.m+"/"+x.s+"/"+JSON.stringify(x.p||{})));
  const recent=lsRead(RECENT_KEY,[]).filter(x=>!favKeys.has(x.m+"/"+x.s+"/"+JSON.stringify(x.p||{}))).slice(0,5);
  const sec=(title, items, icon)=> items.length ? `<div class="sb-sec"><div class="sb-sec-t">${icon} ${title}</div>`+
    items.map(x=>`<div class="sb-sec-i" data-m="${escHtml(x.m)}" data-s="${escHtml(x.s)}" data-p="${escHtml(JSON.stringify(x.p||{}))}" title="${escHtml(x.t||x.s)}">${escHtml(x.t||x.s)}</div>`).join("")+`</div>` : "";
  el.innerHTML=sec("我的收藏",fav,"★")+sec("最近访问",recent,"🕘");
  el.querySelectorAll(".sb-sec-i").forEach(it=>{
    it.onclick=()=>{ let p={}; try{ p=JSON.parse(it.dataset.p||"{}"); }catch(e){} openSub(it.dataset.m,it.dataset.s,false,p); };
  });
}
function favStarHtml(){
  const star=isFav()?"★":"☆";
  return `<button class="crumb-fav" id="crumbFav" title="收藏当前视图">${star}</button>`;
}
function bindFavStar(){
  const b=document.getElementById("crumbFav");
  if(b) b.onclick=toggleFav;
}
// ---- 批量选择 ----
let BATCH_ON=false;
function batchToggle(){
  BATCH_ON=!BATCH_ON;
  document.querySelectorAll("#view table").forEach(tb=>{
    if(BATCH_ON){
      const th=document.createElement("th"); th.className="batch-col";
      th.innerHTML='<input type="checkbox" class="batch-all" title="全选本表">';
      tb.querySelector("thead tr")?.prepend(th);
      [...tb.querySelectorAll("tbody tr")].forEach((tr,i)=>{
        const td=document.createElement("td"); td.className="batch-col";
        td.innerHTML=`<input type="checkbox" class="batch-sel" data-r="${i}">`;
        tr.prepend(td);
      });
    }else{
      tb.querySelectorAll(".batch-col").forEach(x=>x.remove());
    }
  });
  const btn=document.getElementById("batchBtn");
  if(btn) btn.textContent = BATCH_ON ? "☑ 退出批量" : "☑ 批量选择";
  batchBar();
}
function batchSelected(){
  const out=[];
  document.querySelectorAll("#view table").forEach((tb,tidx)=>{
    tb.querySelectorAll(".batch-sel:checked").forEach(cb=>{
      const tr=cb.closest("tr");
      const idx=[...tb.querySelectorAll("tbody tr")].indexOf(tr);
      const rows=window.__tableRows && window.__tableRows[tidx];
      const row=rows && rows[idx];
      if(row) out.push(row);
    });
  });
  return out;
}
function batchBar(){
  let bar=document.getElementById("batchBar");
  if(!BATCH_ON){ if(bar) bar.remove(); return; }
  if(!bar){
    bar=document.createElement("div"); bar.id="batchBar"; bar.className="batch-bar";
    document.body.appendChild(bar);
  }
  bar.innerHTML=`<span class="batch-count" id="batchCount">已选 0 行</span>`+
    `<button data-b="copy">复制选中行</button>`+
    `<button data-b="csv">导出选中行 CSV</button>`+
    `<button data-b="run">批量执行首个操作</button>`+
    `<button data-b="clear">清空选择</button>`;
  bar.querySelectorAll("button").forEach(b=>b.onclick=()=>batchDo(b.dataset.b));
  batchRefresh();
}
function batchRefresh(){
  const n=batchSelected().length;
  const c=document.getElementById("batchCount");
  if(c) c.textContent="已选 "+n+" 行";
}
async function batchDo(kind){
  const rows=batchSelected();
  if(kind==="clear"){
    document.querySelectorAll(".batch-sel:checked,.batch-all:checked").forEach(c=>c.checked=false);
    batchRefresh(); return;
  }
  if(!rows.length){ toast("请先勾选数据行", true); return; }
  if(kind==="copy" || kind==="csv"){
    const flat=rows.map(r=>{
      const o={}; Object.keys(r).forEach(k=>{ if(k!=="__actions") o[k]=r[k]; }); return o;
    });
    const keys=Object.keys(flat[0]||{});
    let txt;
    if(kind==="csv"){
      const q=v=>'"'+String(v==null?"":v).replace(/"/g,'""')+'"';
      txt="\ufeff"+[keys.map(q).join(",")].concat(flat.map(r=>keys.map(k=>q(r[k])).join(","))).join("\n");
      const a=document.createElement("a");
      a.href=URL.createObjectURL(new Blob([txt],{type:"text/csv;charset=utf-8"}));
      a.download="选中行.csv"; a.click(); URL.revokeObjectURL(a.href);
      toast("已导出 "+rows.length+" 行 CSV"); return;
    }
    txt=flat.map(r=>keys.map(k=>r[k]).join("\t")).join("\n");
    try{ await navigator.clipboard.writeText(txt); toast("已复制 "+rows.length+" 行（可粘贴到 Excel）"); }
    catch(e){ toast("复制失败", true); }
    return;
  }
  if(kind==="run"){
    const jobs=rows.map(r=>(r.__actions||[]).find(a=>a.api && a.method!=="GET" &&
      !a.form && a.target!=="download" && a.target!=="goto" && a.target!=="copy" && a.target!=="open"))
      .filter(Boolean);
    if(!jobs.length){ toast("选中行没有可批量执行的操作", true); return; }
    if(!(await confirmModal("批量操作", "对 "+jobs.length+" 行执行「"+jobs[0].label+"」类批量操作？", true))) return;
    let ok=0;
    for(const a of jobs){
      try{
        const r=await fetch(a.api,{method:a.method||"POST",
          headers:{"Content-Type":"application/json"},
          body:JSON.stringify(a.body||{})});
        const j=await r.json().catch(()=>({}));
        if(r.ok && !j.error) ok++;
      }catch(e){}
    }
    toast("批量完成：成功 "+ok+" / "+jobs.length, ok<jobs.length);
    openSub(CUR.module,CUR.sub,true);
  }
}

// ---------- 侧栏收起 / 展开 ----------
const SB_MINI_KEY = "ops.sidebar.mini.v1";
function sbIsMini(){ return document.getElementById("app").classList.contains("sb-mini"); }
function sbCloseFlyout(){
  const p=document.getElementById("sbFlyout");
  if(p) p.remove();
}
function sbSetMini(on){
  const app=document.getElementById("app");
  app.classList.toggle("sb-mini", !!on);
  try{ localStorage.setItem(SB_MINI_KEY, on ? "1" : "0"); }catch(e){}
  const b=document.getElementById("sbToggle");
  if(b){ b.innerHTML = on ? dsIco("chevron-right",16) : dsIco("menu",16); b.title = on ? "展开左侧菜单（Ctrl + B）" : "收起左侧菜单（Ctrl + B）"; }
  sbCloseFlyout();
  // 收起时清掉内联展开态，避免展开后一堆菜单同时铺开
  if(on) document.querySelectorAll("#sidebar .mod.open").forEach(m=>m.classList.remove("open"));
}
function sbInit(){
  let on=false;
  try{ on = localStorage.getItem(SB_MINI_KEY)==="1"; }catch(e){}
  sbSetMini(on);
  document.getElementById("sbToggle").addEventListener("click", ()=>sbSetMini(!sbIsMini()));
  document.addEventListener("keydown",(e)=>{
    if((e.ctrlKey||e.metaKey) && (e.key==="b"||e.key==="B")){ e.preventDefault(); sbSetMini(!sbIsMini()); }
    if(e.key==="Escape") sbCloseFlyout();
  });
  document.addEventListener("click",(e)=>{
    const p=document.getElementById("sbFlyout");
    if(p && !p.contains(e.target) && !e.target.closest(".mod-head")) sbCloseFlyout();
  });
  window.addEventListener("resize", sbCloseFlyout);
}
// 收起态：点击模块图标，浮层显示其子菜单
function sbFlyout(mod, head){
  sbCloseFlyout();
  const p=document.createElement("div");
  p.id="sbFlyout"; p.className="sb-flyout";
  const items=(ME.menu||[]).find(m=>m.key===mod.dataset.key);
  const title=escHtml(items?items.title:(mod.dataset.title||""));
  p.innerHTML=`<div class="sb-fly-title">${title}</div>`+
    (items?items.sub:[]).map(s=>`<div class="sb-fly-item" data-sub="${escHtml(s.key)}">`+
      `<span class="sub-bullet"></span>${escHtml(s.title||s.key)}</div>`).join("");
  document.body.appendChild(p);
  p.querySelectorAll(".sb-fly-item").forEach(it=>{
    it.onclick=()=>{ openSub(mod.dataset.key,it.dataset.sub); sbCloseFlyout(); };
    it.classList.toggle("on", CUR && CUR.module===mod.dataset.key && CUR.sub===it.dataset.sub);
  });
  const r=head.getBoundingClientRect();
  const h=Math.min(p.offsetHeight || 300, window.innerHeight-70);
  p.style.left=(r.right+8)+"px";
  p.style.top=Math.max(62, Math.min(r.top, window.innerHeight-h-12))+"px";
}

// ---------- 侧边栏 ----------
function renderSidebar(){
  const sb=document.getElementById("sidebar");
  sb.innerHTML="";
  const U=window.OpsUI;
  const saved=(U && U.read("sidebar.open"))||{};
  // 顶部工具区：标题 + 菜单模糊搜索 + 展开/折叠
  const tools=document.createElement("div");
  tools.className="sb-tools";
  tools.innerHTML=`<div class="sb-brand"><span class="sb-dot"></span><span class="sb-brand-txt">功能导航</span>
      <button type="button" id="sbRailExpand" class="sb-rail-expand" title="展开侧栏">⇥</button></div>
    <label class="sb-search"><span class="sb-mag">⌕</span>
      <input id="sbFilter" type="text" placeholder="搜索菜单…" autocomplete="off" spellcheck="false"></label>
    <div class="sb-tools-row">
      <button type="button" id="sbExpand">全部展开</button>
      <button type="button" id="sbCollapse">全部折叠</button>
    </div>`;
  const railBtn = tools.querySelector("#sbRailExpand");
  if(railBtn) railBtn.onclick=()=>sbSetMini(false);
  sb.appendChild(tools);
  const list=document.createElement("div");
  list.className="sb-list";
  // 常用入口：我的收藏 + 最近访问（本地持久化，收起态自动隐藏）
  const extras=document.createElement("div");
  extras.className="sb-extras";
  renderSbExtras(extras);
  list.appendChild(extras);
  (ME.menu||[]).forEach(m=>{
    const mod=document.createElement("div");
    mod.className="mod";
    mod.dataset.key=m.key;
    mod.dataset.title=m.title||"";
    if(saved[m.key]) mod.classList.add("open");
    const head=document.createElement("div");
    head.className="mod-head";
    // 不再展示子菜单数量徽标，标题过长时省略并通过 title 查看全称
    head.title=m.title||"";
    // R3.6 a11y：模块头键盘可达 + 展开状态可感知
    head.setAttribute("role","button");
    head.setAttribute("tabindex","0");
    head.setAttribute("aria-expanded", saved[m.key]?"true":"false");
    head.innerHTML=`<span class="ico">${m.icon?menuIcon(m.icon):"•"}</span>`+
      `<span class="mt" title="${escHtml(m.title||"")}">${m.title}</span>`+
      `<span class="ar">›</span>`;
    head.onclick=()=>{
      if(sbIsMini()){ sbFlyout(mod, head); return; }
      mod.classList.toggle("open");
      head.setAttribute("aria-expanded", mod.classList.contains("open")?"true":"false");
      const st=(U && U.read("sidebar.open"))||{};
      st[m.key]=mod.classList.contains("open");
      if(U) U.write("sidebar.open", st);
    };
    mod.appendChild(head);
    const sub=document.createElement("div");
    sub.className="sub";
    m.sub.forEach(s=>{
      const it=document.createElement("div");
      it.className="sub-item";
      it.dataset.module=m.key; it.dataset.sub=s.key;
      it.title=s.title||"";
      // R3.6 a11y：子菜单键盘可达 + 当前视图标注
      it.setAttribute("role","button");
      it.setAttribute("tabindex","0");
      if(m.key===CUR.module && s.key===CUR.sub) it.setAttribute("aria-current","page");
      it.innerHTML=`<span class="sub-bullet"></span><span class="st">${escHtml(s.title||"")}</span>`;
      it.onclick=()=>openSub(m.key,s.key);
      sub.appendChild(it);
    });
    mod.appendChild(sub);
    list.appendChild(mod);
  });
  sb.appendChild(list);
  const foot=document.createElement("div");
  foot.className="sb-foot";
  foot.textContent="智能运维监控平台 · 全站能力已就绪";
  sb.appendChild(foot);

  const inp=tools.querySelector("#sbFilter");
  inp.addEventListener("input",()=>{
    const kw=(inp.value||"").trim().toLowerCase();
    sb.querySelectorAll(".mod").forEach(mod=>{
      let hit=0;
      mod.querySelectorAll(".sub-item").forEach(it=>{
        const ok=!kw || (it.textContent||"").toLowerCase().includes(kw) ||
          (mod.dataset.title||"").toLowerCase().includes(kw);
        it.style.display=ok?"":"none";
        if(ok) hit++;
      });
      mod.style.display=(kw && !hit)?"none":"";
      if(kw && hit) mod.classList.add("open");
    });
  });
  tools.querySelector("#sbExpand").onclick=()=>{
    const st={};
    sb.querySelectorAll(".mod").forEach(mod=>{ mod.classList.add("open"); st[mod.dataset.key]=true; });
    if(U) U.write("sidebar.open", st);
  };
  tools.querySelector("#sbCollapse").onclick=()=>{
    sb.querySelectorAll(".mod").forEach(mod=>mod.classList.remove("open"));
    if(U) U.write("sidebar.open", {});
  };
}

// ---------- 快捷入口（由 IAM 依功能权限动态下发） ----------
function renderQuick(){
  const bar=document.getElementById("quickBar");
  if(!bar) return;
  const list=ME.quick||[];
  bar.innerHTML = '<span class="quick-lab">快捷入口</span>' + list.map(q=>
    `<button class="quick-item" data-m="${q.module}" data-s="${q.sub}"`+
    `${(q.module===CUR.module&&q.sub===CUR.sub)?' aria-current="page"':""}>${menuIcon(q.icon,13)||"•"} ${q.title}</button>`
  ).join("") + `<span class="quick-meta">可见主菜单 ${ME.menu_modules||0} 个 · 子菜单 ${ME.menu_subs||0} 个 · 权限点 ${ME.perm_total||0} 项</span>`;
  bar.querySelectorAll(".quick-item").forEach(b=>{
    b.onclick=()=>openSub(b.dataset.m,b.dataset.s);
    b.classList.toggle("on", b.dataset.m===CUR.module && b.dataset.s===CUR.sub);
  });
}

// ---------- 打开子菜单 ----------
// ---------- 深链 / 历史栈（T2.1）----------
// hash 形如 #module/sub?k=v；params 由 DrillSpec 下发，随历史栈前进/后退回放
function parseHash(){
  const raw=(location.hash||"").replace(/^#/,"");
  const qIdx=raw.indexOf("?");
  const path=qIdx<0?raw:raw.slice(0,qIdx);
  const query=qIdx<0?"":raw.slice(qIdx+1);
  const parts=path.split("/");
  const params={};
  if(query) query.split("&").forEach(kv=>{
    const i=kv.indexOf("="); if(i<=0) return;
    try{ params[decodeURIComponent(kv.slice(0,i))]=decodeURIComponent(kv.slice(i+1)); }catch(e){}
  });
  return {module:parts[0]||"", sub:parts[1]||"", params};
}
function hashOf(module, sub, params){
  let h=module+"/"+sub;
  if(params){
    const q=Object.keys(params).filter(k=>params[k]!=null && params[k]!=="")
      .map(k=>encodeURIComponent(k)+"="+encodeURIComponent(params[k])).join("&");
    if(q) h+="?"+q;
  }
  return h;
}
// popstate 回放标志：回放导航只 replaceState，不再压栈
let __navFromPop=false, __navReady=false;
window.addEventListener("popstate", ()=>{
  const h=parseHash();
  if(!h.module || !h.sub) return;
  __navFromPop=true;
  openSub(h.module, h.sub, false, h.params);
});

function openSub(module, sub, keepOpen, params, noAlias){
  // 菜单合并后的兼容层：收藏 / 深链接 / 快捷入口里的旧 module/sub 自动指向合并入口，
  // 但「本页分区」切换传 noAlias=true，仍可直达被合并的原始能力页。
  const raw={module,sub};
  const alias = (!noAlias && ME && ME.menu_aliases) ? ME.menu_aliases[raw.module+"/"+raw.sub] : null;
  if(alias){ const p=alias.split("/"); module=p[0]; sub=p[1]; }
  const prev=CUR;
  CUR={module,sub,raw,params:(params||{})};
  pushRecent();
  renderSbExtras();
  BATCH_ON=false;
  const oldBar=document.getElementById("batchBar"); if(oldBar) oldBar.remove();
  // 历史栈：目标视图或参数变化时压栈，浏览器后退可回放上一视图；
  // 首次导航 / popstate 回放 / 同视图刷新仅替换当前记录
  const changed = !prev || prev.module!==module || prev.sub!==sub ||
    JSON.stringify(prev.params||{})!==JSON.stringify(CUR.params);
  const newHash=hashOf(module, sub, CUR.params);
  try{
    if(!__navReady || __navFromPop || !changed)
      history.replaceState(null,"",location.pathname+"#"+newHash);
    else
      history.pushState(null,"",location.pathname+"#"+newHash);
  }catch(e){}
  __navFromPop=false; __navReady=true;
  document.querySelectorAll(".quick-item").forEach(b=>
    b.classList.toggle("on", b.dataset.m===module && b.dataset.s===sub));
  document.querySelectorAll(".sub-item").forEach(el=>{
    el.classList.toggle("active", el.dataset.module===module && el.dataset.sub===sub);
  });
  const mod=document.querySelector(`.mod[data-key="${module}"]`);
  if(mod && !keepOpen && !sbIsMini()) mod.classList.add("open");
  renderSectionBar();
  const menuItem = (ME.menu||[]).find(m=>m.key===module);
  const subItem = menuItem && menuItem.sub.find(s=>s.key===sub);
  const rawTitle = (ME.menu_titles||{})[raw.module+"/"+raw.sub];
  const shown = rawTitle && rawTitle!==(subItem&&subItem.title) ? rawTitle
              : (subItem?subItem.title:(rawTitle||sub));
  // 参数上下文（T2.1）：下钻携带的筛选条件以 chip 呈现在面包屑，一眼可见当前口径
  const pk=Object.keys(CUR.params||{}).filter(k=>CUR.params[k]!=null && CUR.params[k]!=="");
  const paramChips = pk.length ? `<span class="crumb-params">`+
    pk.map(k=>`<span class="crumb-param">${escHtml(k)}: ${escHtml(String(CUR.params[k]))}</span>`).join("")+
    `</span>` : "";
  const crumb=document.getElementById("crumb");
  crumb.innerHTML = `${menuItem?menuItem.title:(raw.module)} <span style="color:var(--green)">/</span> ${shown}`+paramChips+favStarHtml();
  bindFavStar();
  renderView(module, sub, params);
}

// 合并入口的页内分区切换条：把被合并的能力以 chip 形式平铺在内容区上方，
// 既不丢功能，又让侧栏只保留一个入口。
function renderSectionBar(){
  const bar=document.getElementById("sectionBar");
  if(!bar || !ME || !CUR) return;
  const cur=CUR.raw||CUR;
  const key=cur.module+"/"+cur.sub;
  const target=(ME.menu_aliases&&ME.menu_aliases[key])||key;
  const p=target.split("/"), tm=p[0], ts=p[1];
  const m=(ME.menu||[]).find(x=>x.key===tm);
  const s=m&&m.sub.find(x=>x.key===ts);
  const secs=(s&&s.sections)||[];
  if(secs.length<2){ bar.innerHTML=""; bar.classList.remove("on"); return; }
  bar.classList.add("on");
  bar.innerHTML=`<span class="sec-lab">本页分区</span>`+
    secs.map(x=>`<button type="button" class="sec-chip${x.module===cur.module&&x.sub===cur.sub?" on":""}"`+
      ` data-m="${escHtml(x.module)}" data-s="${escHtml(x.sub)}" title="${escHtml(x.module+"/"+x.sub)}">`+
      `${escHtml(x.title)}</button>`).join("")+
    `<span class="sec-hint">${secs.length} 项能力已合并</span>`;
  bar.querySelectorAll(".sec-chip").forEach(b=>{
    b.onclick=()=>openSub(b.dataset.m,b.dataset.s,true,null,true);
  });
  document.querySelectorAll(".sub-item").forEach(el=>{
    const on=el.dataset.module===tm && el.dataset.sub===ts;
    el.classList.toggle("active", on);
    // R3.6 a11y：当前视图 aria-current 同步（辅助技术播报当前位置）
    if(on) el.setAttribute("aria-current","page");
    else el.removeAttribute("aria-current");
  });
}

// ---------- 页面能力层：自由排版 / 字段排序 / 卡片下钻 / 权限 ----------
// T2.3：卡片下钻目标完全由后端 DrillSpec 契约下发（views.py _apply_summary_drills），
// 前端不再保留命名猜测逻辑（模块明细子菜单猜测函数已退役）。
// 键盘可达：聚焦的可下钻卡支持 Enter / Space 激活（与整卡点击同路径）
document.addEventListener("keydown", (e)=>{
  if(e.key!=="Enter" && e.key!==" ") return;
  const el=document.activeElement;
  if(!el || !el.classList) return;
  // R3.6 a11y：侧栏模块头 / 子菜单与卡片同路径键盘激活
  if(el.classList.contains("card") && el.getAttribute("data-drill")){
    e.preventDefault();
    el.click();
  } else if(el.classList.contains("mod-head") || el.classList.contains("sub-item")){
    e.preventDefault();
    el.click();
  }
});
function attachUI(container, v, opts){
  opts=opts||{};
  const U=window.OpsUI;
  if(!U || !container) return;
  const key=`${CUR.module}/${CUR.sub}`;
  const cfg={key, applyPerm:ME, groupSelector:opts.groupSelector};
  if(opts.async){
    UI_CTRL=U.mountLater(container, cfg);
  }else{
    UI_CTRL=U.mount(container, cfg);
    U.columnOrder(container, {key:key+".col"});
  }
  U.applyPerm(container, ME);
  U.markDrillable(container);
  if(U.enhanceSelects) U.enhanceSelects(container);
  if(U.syncCombos) U.syncCombos(container);
}

// ---------- 渲染视图 ----------
// 渲染序号：快速切换菜单时，先发起的请求可能后返回，用序号丢弃过期响应，避免视图被旧数据覆盖
let RENDER_SEQ = 0;
// T1.4：当前视图的 Canvas 图表引用；主题/品牌色变化时整体重绘（视图切换时被覆盖）
let __liveCharts = [];
if(window.DS && DS.onChange && !window.__dsChartBound){
  window.__dsChartBound = true;
  DS.onChange(()=>{ __liveCharts.forEach(it=>{ if(it.canvas && it.canvas.isConnected) drawChart(it.canvas, it.ch); }); });
}
async function renderView(module, sub, params){
  const seq = ++RENDER_SEQ;
  const viewEl=document.getElementById("view");
  // 切换视图前先还原上一页的自由排版样式并卸载监听
  if(UI_CTRL && UI_CTRL.destroy){ try{ UI_CTRL.destroy(); }catch(e){} }
  UI_CTRL = null;
  viewEl.innerHTML='<div class="pt-skeleton" aria-label="正在加载">'
    +'<div class="pt-sk-line" style="width:34%;height:22px;margin:2px 0 18px"></div>'
    +'<div class="pt-sk-line" style="width:62%;height:12px"></div>'
    +'<div class="cards"><div class="pt-sk-line" style="height:76px"></div><div class="pt-sk-line" style="height:76px"></div>'
    +'<div class="pt-sk-line" style="height:76px"></div><div class="pt-sk-line" style="height:76px"></div></div>'
    +'<div class="pt-sk-line" style="width:24%;height:14px;margin:22px 0 12px"></div>'
    +'<div class="pt-sk-line" style="height:180px"></div></div>';
  let qs = `module=${encodeURIComponent(module)}&sub=${encodeURIComponent(sub)}`;
  if(params){ for(const k in params){ if(params[k]!=null && params[k]!=="") qs += `&${encodeURIComponent(k)}=${encodeURIComponent(params[k])}`; } }
  let v;
  try{ v=await api(`/api/view?`+qs); }
  catch(ex){
    if(seq!==RENDER_SEQ) return;
    // R3.5：视图加载失败统一走 DS.error 三态工厂（带重试按钮）
    if(window.DS && DS.error){
      viewEl.innerHTML=DS.error({icon:"warn", title:"加载失败", desc:ex.message, actLabel:"重试"});
      viewEl.querySelectorAll("[data-ds-retry]").forEach(b=>{
        b.onclick=()=>renderView(module, sub, params);
      });
    } else viewEl.innerHTML=`<div class="err-box">⚠ ${ex.message}</div>`;
    return;
  }
  if(seq !== RENDER_SEQ) return;   // 已有更新的视图请求，丢弃本次结果
  window.__drill = v.drill || null;

  // 独立能力页：平台字典 / 日志检索 / 指标趋势 / 接入工作台 / 告警处置台 / 帮助中心
  // 用 frame-bar 工具条承载刷新、全屏、新窗口，并把下钻参数透传给能力页。
  if(v.type==="frame"){
    const src=frameSrc(v.src||"/", params);
    viewEl.innerHTML=`<div class="frame-box">
      <div class="frame-bar">
        <span class="frame-title">${escHtml(v.title||"能力页")}</span>
        <span class="frame-state" id="frameState">加载中…</span>
        <button type="button" class="frame-btn" data-fa="refresh">↻ 刷新</button>
        <button type="button" class="frame-btn" data-fa="full">⛶ 全屏</button>
        <button type="button" class="frame-btn" data-fa="new">↗ 新窗口</button>
      </div>
      <iframe class="screen-wrap frame-wrap" src="${escHtml(src)}" frameborder="0" title="${escHtml(v.title||"")}"></iframe>
    </div>`;
    bindFrameBar(viewEl.querySelector(".frame-box"));
    return;
  }
  if(v.type==="screen"){
    const url = v.focus==="designer" ? "/screen-builder"
      : v.focus==="templates" ? "/screen-builder?tab=templates"
      : "/dashboard?focus="+v.focus;
    viewEl.innerHTML=`<iframe class="screen-wrap" src="${url}" frameborder="0"></iframe>`;
    return;
  }
  if(v.type==="cmdb"){
    const q2 = new URLSearchParams();
    q2.set("tab", v.tab || v.focus || "models");
    if(v.ci) q2.set("ci", v.ci);
    viewEl.innerHTML=`<iframe class="screen-wrap" src="/cmdb-console?${q2.toString()}" frameborder="0"></iframe>`;
    return;
  }
  if(v.type==="ops"){
    const q3 = new URLSearchParams();
    q3.set("tab", v.tab || v.focus || "sys-console");
    if(v.ci) q3.set("ci", v.ci);
    if(v.cat) q3.set("cat", v.cat);
    if(module==="sys") q3.set("solo", "系统");
    if(module==="task") q3.set("solo", "任务");
    if(module==="telecom") q3.set("solo", "电信增强");
    viewEl.innerHTML=`<iframe class="screen-wrap" src="/ops-console?${q3.toString()}" frameborder="0"></iframe>`;
    return;
  }
  if(v.type==="health"){
    viewEl.innerHTML="";
    const box=document.createElement("div");
    viewEl.appendChild(box);
    window.HEALTH.render(box, v, {
      api: (path,opts)=>api(path,opts),
      go: (m,s,params)=>openSub(m,s,false,params)
    });
    attachUI(box, v, {async:true});
    return;
  }
  if(v.type==="analysis"){
    viewEl.innerHTML="";
    const box=document.createElement("div");
    viewEl.appendChild(box);
    window.AN.render(box, v, {refresh:()=>openSub(CUR.module,CUR.sub,true)});
    attachUI(box, v, {async:true});
    return;
  }
  if(v.type==="report-charts"){
    viewEl.innerHTML="";
    const box=document.createElement("div");
    viewEl.appendChild(box);
    if(window.RC) window.RC.render(box, v, {toast, go:(m,s)=>openSub(m,s)});
    else viewEl.innerHTML='<div class="err-box">汇总图表组件未加载</div>';
    return;
  }
  if(v.type==="sre"){
    const q4 = new URLSearchParams();
    q4.set("tab", v.tab || v.focus || "sre-slo");
    q4.set("solo", "SRE");
    const shareCode = new URLSearchParams(location.search).get("sharecode");
    if(shareCode) q4.set("sharecode", shareCode);
    viewEl.innerHTML=`<iframe class="screen-wrap" src="/ops-console?${q4.toString()}" frameborder="0"></iframe>`;
    return;
  }
  if(v.type==="workbench"){
    viewEl.innerHTML="";
    const box=document.createElement("div");
    viewEl.appendChild(box);
    // 卡片下钻：目标子菜单不可见时回退到该模块第一个可见子菜单
    const go=(m,s)=>{
      const menu=(ME.menu||[]).find(x=>x.key===m);
      if(!menu || !menu.sub.length) return;
      const sub=menu.sub.some(x=>x.key===s) ? s : menu.sub[0].key;
      openSub(m, sub);
    };
    const paint=(data)=>window.WB.render(box, data, {go, reload});
    const reload=async (days, force)=>{
      const r=await api(`/api/ext/workbench/v2?days=${encodeURIComponent(days)}&force=${force?1:0}`);
      paint(r);
    };
    paint(v);
    attachUI(box, v, {async:true});
    return;
  }

  let html=`<div class="view-title">${v.title||""}</div>`;
  if(v.desc) html+=`<div class="view-desc">${v.desc}</div>`;
  if(v.charts_moved) html+=`<div class="chart-moved-tip">📊 本模块的汇总类图表已统一收拢到`+
    `<button type="button" id="chartsMovedBtn" class="link-btn">报表中心 · 汇总图表中心</button>`+
    `，此处仅保留指标卡、明细表格与状态数据。</div>`;

  // 视图级操作按钮置于内容上方；告警/指标/日志明细列表统一追加数据导出
  const EXPORT_KIND={alert:"alert", log:"log", metric:"metric"};
  const ek=EXPORT_KIND[module];
  const hasRows=!!((v.tables&&v.tables.length) || (v.rows&&v.rows.length));
  window.__lastActions = v.actions || [];
  if((v.actions && v.actions.length) || ek || hasRows){
    html+=`<div class="view-actions">`;
    (v.actions||[]).forEach((a,i)=>{
      const cap=window.OpsUI ? window.OpsUI.capOfAction(a.label, a.api) : "read";
      html+=`<button class="vact ${a.kind||'ghost'}" data-i="${i}" data-cap="${cap}"`+
        `${a.perm?` data-perm="${a.perm}"`:""}>${a.label}</button>`;
    });
    if(ek){
      html+=`<span class="vact-sep"></span>`+
        `<a class="export-btn" data-cap="read" href="/api/export?kind=${ek}&fmt=csv" download`+
        ` title="按当前视图数据导出 CSV（可用 Excel 打开）">${dsIco("download",12)} 导出 CSV</a>`+
        `<a class="export-btn" data-cap="read" href="/api/export?kind=${ek}&fmt=json" download`+
        ` title="按当前视图数据导出 JSON">${dsIco("download",12)} 导出 JSON</a>`;
    }
    if(hasRows) html+=`<span class="vact-sep"></span>`+
      `<button class="vact ghost" data-tool="batch" id="batchBtn" data-cap="read"`+
      ` title="进入批量选择模式，可对多行执行同一操作">${dsIco("list",12)} 批量选择</button>`;
    html+=`<button class="vact ghost" data-tool="fav" id="favBtn" data-cap="read"`+
      ` title="收藏 / 取消收藏当前视图">☆ 收藏本页</button>`;
    html+=`</div>`;
  }

  // 概要卡片：后端 DrillSpec 契约下发（T2），整卡点击 / Enter 键即可下钻；
  // drill:null 为纯指标卡，不渲染下钻交互（前端不再做命名猜测）
  if(v.summary && v.summary.length){
    html+=`<div class="cards ov-cards">`;
    v.summary.forEach((c,i)=>{
      const d=c.drill;
      const spec=(d && d.module && d.sub) ? window.OpsUI.esc(JSON.stringify(d)) : "";
      const attrs=spec ? ` data-drill="${spec}" tabindex="0" role="button"` : "";
      const hint=spec ? ` title="点击查看 ${c.label||""} 明细"` : "";
      const arrow=spec ? `<span class="card-arrow" aria-hidden="true">↗</span>` : "";
      html+=`<div class="card${spec?" drillable":""}" data-ou-card="1" data-ou-id="sum-${i}"${attrs}${hint}><div class="ci">${dsIco(overviewIcon(c.label||"", module), 20)}</div>
        <div class="cb"><div class="cl">${c.label||""}</div>
        <div class="cv">${c.value??""}</div>
        <div class="ct">${c.trend||""} ${c.sub?("· "+c.sub):""}</div></div>${arrow}</div>`;
    });
    html+=`</div>`;
  }
  // 图表
  if(v.charts && v.charts.length){
    html+=`<div class="charts" id="charts"></div>`;
  }
  // 表格（支持多表 v.tables 或单表 columns/rows）
  window.__tableRows = [];
  let _tidx = 0;
  function renderTable(tb){
    if(!tb.columns || !tb.rows) return "";
    // 兜底：后端若只给了 __actions 没给操作列，前端自动补一列，避免按钮丢失
    const cols = tb.columns.slice();
    if(!cols.some(c=>c.type==="action") && tb.rows.some(r=>r && r.__actions && r.__actions.length)){
      cols.push({key:"__action", title:"操作", type:"action"});
    }
    window.__tableRows.push(tb.rows);
    const idx = _tidx++;
    let h = `<div class="panel">`;
    if(tb.title) h += `<div class="panel-title">${tb.title}</div>`;
    h += `<table data-tidx="${idx}"><thead><tr>`;
    cols.forEach(col=> h+=`<th scope="col" class="col-${col.key}">${col.title}</th>`);
    h+=`</tr></thead><tbody>`;
    tb.rows.forEach(row=>{
      h+=`<tr>`;
      cols.forEach(col=>{
        const isDrill = v.drill && col.key === v.drill.key;
        const dv = isDrill ? ` class="drill col-${col.key}" data-v="${encodeURIComponent(row[col.key] ?? "")}"` : ` class="col-${col.key}"`;
        h+=`<td${dv}>${renderCell(col,row[col.key],row)}</td>`;
      });
      h+=`</tr>`;
    });
    h+=`</tbody></table></div>`;
    return h;
  }
  if(v.tables && v.tables.length){
    v.tables.forEach(tb=>{ html += renderTable(tb); });
  } else if(v.columns && v.rows && v.columns.length){
    html += renderTable({title:"", columns:v.columns, rows:v.rows});
  }
  if(v.error) html+=`<div class="err-box">视图异常：${v.error}</div>`;
  viewEl.innerHTML=html;
  const _favBtn=document.getElementById("favBtn");
  if(_favBtn) _favBtn.textContent = isFav() ? "★ 已收藏" : "☆ 收藏本页";
  const _cmBtn=document.getElementById("chartsMovedBtn");
  if(_cmBtn) _cmBtn.onclick=()=>openSub("report","charts");

  // 画图（T1.4：记录 canvas 引用，品牌色 / 明暗切换时经 DS.onChange 全量重绘）
  if(v.charts && v.charts.length){
    const box=document.getElementById("charts");
    __liveCharts=[];
    v.charts.forEach((ch,i)=>{
      const cb=document.createElement("div");
      cb.className="chart-box";
      cb.setAttribute("data-ou-id","chart-"+i);
      cb.innerHTML=`<h4>${ch.title}</h4>`;
      const cv=document.createElement("canvas");
      cb.appendChild(cv);
      box.appendChild(cb);
      drawChart(cv, ch);
      __liveCharts.push({canvas:cv, ch});
    });
  }
  // 挂载：自动/自由排版切换、字段升降级排序、卡片点击下钻、操作按钮权限
  attachUI(viewEl, v);
}

function renderCell(col, val, row){
  // 操作列没有对应字段值，必须先于空值判断，否则按钮永远不会渲染
  if(col.type==="action") return renderActions(row);
  if(val===undefined||val===null) return "";
  if(col.type==="status") return `<span class="badge ${statusClass(val)}">${val}</span>`;
  if(col.type==="level") return `<span class="badge ${levelClass(val)}">${val}</span>`;
  if(col.type==="bar"){
    let pct;
    if(typeof val==="number") pct = val<=1 ? val*100 : (val>100?100:val);
    else if(typeof val==="string" && val.endsWith("%")) pct=parseFloat(val);
    else pct = parseFloat(val)||0;
    pct=Math.max(0,Math.min(100,pct));
    const color = pct>=90?green() : pct>=75?"#FF9F40":"#E84C3D";
    return `<span class="bar"><i style="width:${pct}%;background:${color}"></i></span> <span style="font-size:12px;color:var(--muted)">${pct.toFixed(0)}%</span>`;
  }
  return val;
}

const ACT_STYLES = {
  red:   "background:#fdecec;color:#c0392b;border:1px solid #f3c1c1",
  amber: "background:#fff3e6;color:#c9740b;border:1px solid #ffd9a8",
  blue:  "background:#eaf2fd;color:#2b6cb0;border:1px solid #c3d9f5",
  green: "background:var(--ds-brand-50,#EEF6F2);color:var(--ds-brand-600,#006A34);border:1px solid var(--ds-brand-200,#C0EDD6)",
  gray:  "background:#f2f5f3;color:#5b6b62;border:1px solid #d9e2dc",
};
function renderActions(row){
  const acts = row && row.__actions;
  if(!acts || !acts.length) return "";
  return acts.map((a,i)=>{
    const style = ACT_STYLES[a.color] || ACT_STYLES.green;
    // 权限：优先用后端显式声明的 perm，否则按操作文案推断增删改查能力位
    const cap = window.OpsUI ? window.OpsUI.capOfAction(a.label, a.api) : "read";
    const permAttr = a.perm ? ` data-perm="${a.perm}"` : "";
    return `<button class="act-btn" data-i="${i}" data-cap="${cap}"${permAttr}`+
      ` title="${escHtml(a.label||"")}" style="margin:2px 6px 2px 0;padding:3px 9px;`+
      `border-radius:6px;font-size:12px;cursor:pointer;white-space:nowrap;${style}">${a.label}</button>`;
  }).join("");
}

// 绑定操作按钮事件（事件委托）
document.addEventListener("click", async (e)=>{
  // 批量选择：勾选行 / 全选本表
  const ball=e.target.closest(".batch-all");
  if(ball){ ball.closest("table").querySelectorAll(".batch-sel").forEach(c=>c.checked=ball.checked); batchRefresh(); return; }
  if(e.target.closest(".batch-sel")){ batchRefresh(); return; }
  // 表格行钻取（drill）
  const dcell = e.target.closest(".drill");
  if(dcell && window.__drill){
    const d = window.__drill;
    const val = decodeURIComponent(dcell.dataset.v || "");
    openSub(d.module, d.sub, false, {[d.param]: val});
    return;
  }
  // 卡片 / 文字点击下钻：统一后端 DrillSpec 契约 {module, sub, params}；
  // 契约不完整（缺 module/sub）一律不下钻，杜绝猜测式导航
  const dEl = e.target.closest("[data-drill]");
  if(dEl && !dEl.classList.contains("drill")){
    if(document.querySelector(".ou-dragging")) return; // 自由排版拖拽中不触发
    let p={}; const raw=dEl.getAttribute("data-drill")||"";
    try{ p=JSON.parse(raw); }catch(_){ p={}; }
    p=p||{};
    if(!p.module || !p.sub) return;
    openSub(p.module, p.sub, false, Object.assign({}, p.params||{}));
    return;
  }
  // 视图级操作（导出/预览/刷新/表单）
  const vbtn = e.target.closest(".vact");
  if(vbtn){
    if(vbtn.dataset.tool==="batch"){ batchToggle(); return; }
    if(vbtn.dataset.tool==="fav"){ toggleFav(); return; }
    const acts = window.__lastActions || [];
    const i = parseInt(vbtn.dataset.i, 10);
    const a = acts[i];
    if(!a) return;
    // 纯刷新按钮（api 为空时仅重载当前视图）
    if(a.refresh || !a.api){
      if(a.confirm && !(await confirmModal("确认", a.confirm, true))) return;
      openSub(CUR.module, CUR.sub, true);
      return;
    }
    if(a.target === "form"){
      openForm(a.label, a.form || [], (vals)=>api(a.api, {method:a.method||"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(Object.assign({}, a.body||{}, vals))}).then(()=>openSub(CUR.module,CUR.sub,true)));
      return;
    }
    if(a.confirm && !(await confirmModal("确认", a.confirm, true))) return;
    const old = vbtn.textContent; vbtn.disabled = true; vbtn.textContent = "处理中…";
    try{
      if(a.target === "open"){ window.open(a.api, "_blank"); }
      else if(a.target === "download"){
        const r = await fetch(a.api, {method: a.method || "GET", credentials: "same-origin"});
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        const x = document.createElement("a"); x.href = url; x.download = a.filename || "report.html"; x.click();
        URL.revokeObjectURL(url);
      } else {
        const res = await api(a.api, {method: a.method || "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(a.body || {})});
        if(res && res.message) alertModal("提示", res.message);
        openSub(CUR.module, CUR.sub, true);
      }
    }catch(err){ alertModal("操作失败", "操作失败：" + err.message); }
    vbtn.disabled = false; vbtn.textContent = old;
    return;
  }
  const btn = e.target.closest(".act-btn");
  if(!btn) return;
  const tr = btn.closest("tr");
  if(!tr) return;
  const table = tr.closest("table");
  const tidx = parseInt(table.dataset.tidx || "0", 10);
  const allRows = window.__tableRows && window.__tableRows[tidx];
  const rows = Array.from(table.querySelectorAll("tbody tr"));
  const idx = rows.indexOf(tr);
  const rowData = allRows && allRows[idx];
  if(!rowData) return;
  const actIdx = parseInt(btn.dataset.i,10);
  const act = rowData.__actions[actIdx];
  if(!act) return;
  // 行级跳转（如下钻到告警处置台 / 指标详情）
  if(act.target === "goto"){
    const g = act.goto || [];
    if(g.length === 2) openSub(g[0], g[1], false, act.params || {});
    return;
  }
  // 行级复制（URL 相对路径自动补全为绝对地址）
  if(act.target === "copy"){
    let txt = String(act.copy || "");
    if(txt.startsWith("/")) txt = location.origin + txt;
    try{ await navigator.clipboard.writeText(txt); toast("已复制：" + txt.slice(0, 42)); }
    catch(e){ toast("复制失败，请手动选择文本", true); }
    return;
  }
  // 表单型行操作
  if(act.target === "form"){
    openForm(act.label, act.form || [], (vals)=>{
      const body = Object.assign({}, act.body || {}, vals);
      api(act.api, {method:act.method||"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify(body)})
        .then(r=>{ toast(r && r.message ? r.message : act.label + "成功");
                   openSub(CUR.module,CUR.sub,true); })
        .catch(e=>toast(act.label + "失败：" + e.message, true));
    });
    return;
  }
  // 行级下载（如报告快照导出）
  if(act.target === "download"){
    btn.disabled = true; btn.textContent = "下载中…";
    try{
      const r = await fetch(act.api, {method: act.method || "GET", credentials: "same-origin"});
      if(!r.ok){ const j = await r.json().catch(()=>({})); alertModal("下载失败", "下载失败：" + (j.error || r.status)); }
      else{
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        const x = document.createElement("a"); x.href = url; x.download = act.filename || "download"; x.click();
        URL.revokeObjectURL(url);
      }
    }catch(err){ alertModal("下载异常", "下载异常：" + err.message); }
    btn.disabled = false; btn.textContent = act.label;
    return;
  }
  // 行级新窗口打开（如分享链接）
  if(act.target === "open"){ window.open(act.api, "_blank"); return; }
  if(act.confirm && !(await confirmModal("确认", act.confirm, true))) return;
  btn.disabled = true; btn.textContent = "处理中…";
  let ok = false, msg = "";
  try{
    const res = await fetch(act.api, {method:act.method||"POST",
      headers:{"Content-Type":"application/json"},
      body: act.body?JSON.stringify(act.body):undefined});
    const j = await res.json().catch(()=>({}));
    ok = res.ok && !j.error;
    msg = j.message || j.msg || j.error || (ok ? act.label + "成功" : "操作失败");
  }catch(err){ msg = "请求异常：" + err.message; }
  toast(msg, !ok);
  // 刷新当前视图（失败时也刷新，避免按钮停留在「处理中」）
  openSub(CUR.module, CUR.sub, true);
});

// ---------- 通用表单弹窗 ----------
function openForm(title, fields, onSubmit){
  document.getElementById("modalRoot").innerHTML = "";
  const overlay = document.createElement("div");
  overlay.className = "modal-overlay";
  const box = document.createElement("div");
  box.className = "modal-box";
  box.innerHTML = `<div class="modal-head">${title}<span class="modal-close" id="modalClose">×</span></div>`;
  const body = document.createElement("div");
  body.className = "modal-body";
  box.appendChild(body);
  const foot = document.createElement("div");
  foot.className = "modal-foot";
  foot.innerHTML = `<button class="btn-cancel" id="modalCancel">取消</button><button class="btn-ok" id="modalOk">确定</button>`;
  box.appendChild(foot);
  overlay.appendChild(box);
  document.getElementById("modalRoot").appendChild(overlay);

  // T3.2：FormEngine 统一渲染（类型全集 + required/min/max/pattern 校验 +
  // when 联动显隐，隐藏字段不提交）；引擎缺失时退回旧朴素渲染
  let ctrl = null;
  if (window.FormEngine) {
    const host = document.createElement("div");
    body.appendChild(host);
    ctrl = FormEngine.render(host, fields, {});
    if (ctrl.submitLabel && ctrl.submitLabel !== "确定") {
      const ob = document.getElementById("modalOk");
      if (ob) ob.textContent = ctrl.submitLabel;
    }
  } else {
    (fields||[]).forEach(f=>{
      const wrap = document.createElement("div");
      wrap.className = "fld";
      const lab = document.createElement("label");
      lab.textContent = f.label || f.name;
      wrap.appendChild(lab);
      let input;
      if(f.type === "select"){
        input = document.createElement("select");
        (f.options||[]).forEach(o=>{
          const op = document.createElement("option");
          op.value = (typeof o === "object") ? o.value : o;
          op.textContent = (typeof o === "object") ? o.label : o;
          if(String(op.value) === String(f.value)) op.selected = true;
          input.appendChild(op);
        });
      } else if(f.type === "textarea"){
        input = document.createElement("textarea");
        input.value = f.value != null ? f.value : "";
      } else if(f.type === "hidden"){
        input = document.createElement("input");
        input.type = "hidden";
        input.value = f.value != null ? f.value : "";
      } else {
        input = document.createElement("input");
        input.type = (f.type === "number") ? "number" : "text";
        input.value = f.value != null ? f.value : "";
      }
      input.dataset.name = f.name;
      if(f.required) input.required = true;
      wrap.appendChild(input);
      body.appendChild(wrap);
    });
  }

  const close = ()=>{ overlay.remove(); };
  document.getElementById("modalClose").onclick = close;
  document.getElementById("modalCancel").onclick = close;
  overlay.onclick = (ev)=>{ if(ev.target === overlay) close(); };
  document.getElementById("modalOk").onclick = async ()=>{
    const okBtn = document.getElementById("modalOk");
    let vals;
    if (ctrl) {
      if (!ctrl.validate()) return;
      vals = ctrl.getValues();
    } else {
      vals = {};
      body.querySelectorAll("[data-name]").forEach(el=>{
        if(el.type === "hidden"){ vals[el.dataset.name] = el.value; return; }
        const v = el.value;
        vals[el.dataset.name] = (el.type === "number") ? (v === "" ? "" : parseFloat(v)) : v;
      });
    }
    okBtn.disabled = true; okBtn.textContent = "提交中…";
    try{ await onSubmit(vals); overlay.remove(); }
    catch(err){ toast("提交失败：" + err.message, true); okBtn.disabled = false; okBtn.textContent = "确定"; }
  };
}

// 应用内确认 / 提示弹窗：替代原生 confirm/alert，避免整页被浏览器原生对话框压暗成黑底
// P1 弹窗收敛：portal.html 已在本文件前加载 confirm-modal.js（全局 confirmModal/alertModal/
// promptModal 单源实现），此处优先委托；本地实现保留为无该脚本环境下的兜底。
function __escModal(s){
  return String(s == null ? "" : s).replace(/[&<>"]/g, function(c){ return ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]); });
}
function __confirmModalLocal(title, message, danger){
  return new Promise(function(resolve){
    var root = document.getElementById("modalRoot");
    if(root) root.innerHTML = "";
    var ov = document.createElement("div");
    ov.className = "modal-overlay";
    ov.innerHTML =
      '<div class="modal-box" style="width:min(440px,94vw)">' +
        '<div class="modal-head">' + __escModal(title || "确认操作") + '<span class="modal-close" data-r="0">×</span></div>' +
        '<div class="modal-body"><div style="font-size:13px;line-height:1.75;color:#17211c;white-space:pre-wrap">' + __escModal(message || "") + '</div></div>' +
        '<div class="modal-foot">' +
          '<button class="btn-cancel" data-r="0">取消</button>' +
          '<button class="btn-ok"' + (danger ? ' style="background:#d94b3d;border-color:#d94b3d"' : '') + ' data-r="1">' + (danger ? '确认删除' : '确认') + '</button>' +
        '</div>' +
      '</div>';
    if(root) root.appendChild(ov); else document.body.appendChild(ov);
    function done(r){ ov.remove(); resolve(!!r); }
    ov.addEventListener("click", function(e){
      if(e.target === ov) return done(false);
      var b = e.target.closest("[data-r]");
      if(b) done(b.getAttribute("data-r") === "1");
    });
    ov.addEventListener("keydown", function(e){
      if(e.key === "Escape"){ e.preventDefault(); done(false); }
      else if(e.key === "Enter"){ e.preventDefault(); done(true); }
    });
    var box = ov.querySelector(".modal-box"); if(box){ box.tabIndex = -1; box.focus(); }
  });
}
function __alertModalLocal(title, message){
  return new Promise(function(resolve){
    var root = document.getElementById("modalRoot");
    if(root) root.innerHTML = "";
    var ov = document.createElement("div");
    ov.className = "modal-overlay";
    ov.innerHTML =
      '<div class="modal-box" style="width:min(420px,94vw)">' +
        '<div class="modal-head">' + __escModal(title || "提示") + '<span class="modal-close" data-r="ok">×</span></div>' +
        '<div class="modal-body"><div style="font-size:13px;line-height:1.75;color:#17211c;white-space:pre-wrap">' + __escModal(message || "") + '</div></div>' +
        '<div class="modal-foot"><button class="btn-ok" data-r="ok">确定</button></div>' +
      '</div>';
    if(root) root.appendChild(ov); else document.body.appendChild(ov);
    function done(){ ov.remove(); resolve(); }
    ov.addEventListener("click", function(e){ if(e.target === ov || e.target.closest("[data-r]")) done(); });
    ov.addEventListener("keydown", function(e){ if(e.key === "Escape" || e.key === "Enter"){ e.preventDefault(); done(); } });
    var box = ov.querySelector(".modal-box"); if(box){ box.tabIndex = -1; box.focus(); }
  });
}
// 委托出口：优先 confirm-modal.js 单源实现（P1 收敛），缺脚本时用本地兜底
var confirmModal = window.confirmModal || __confirmModalLocal;
var alertModal = window.alertModal || __alertModalLocal;

// ---------- Canvas 图表 ----------
function drawChart(canvas, ch){
  const dpr=window.devicePixelRatio||1;
  const W=340, H=200;
  canvas.width=W*dpr; canvas.height=H*dpr;
  canvas.style.width=W+"px"; canvas.style.height=H+"px";
  // R3.6 a11y：图表对辅助技术可感知（role=img + 标题播报）
  canvas.setAttribute("role","img");
  canvas.setAttribute("aria-label", ch.title||"数据图表");
  const ctx=canvas.getContext("2d");
  ctx.scale(dpr,dpr);
  ctx.clearRect(0,0,W,H);
  const vals=ch.values||[];
  if(ch.type==="bar") drawBar(ctx,W,H,ch);
  else if(ch.type==="pie") drawPie(ctx,W,H,ch);
  else if(ch.type==="line") drawLine(ctx,W,H,ch);
}

function drawBar(ctx,W,H,ch){
  const vals=ch.values, labels=ch.labels;
  const max=Math.max(1,...vals);
  const padL=8,padB=46,padT=10,padR=8;
  const cw=W-padL-padR, chh=H-padB-padT;
  const n=vals.length;
  const bw=Math.min(46, cw/n-6);
  ctx.textAlign="center";
  vals.forEach((v,i)=>{
    const x=padL + i*(cw/n) + (cw/n-bw)/2;
    const h=chh*(v/max);
    const y=padT+chh-h;
    ctx.fillStyle=ch.colors&&ch.colors[i]?ch.colors[i]:green();
    ctx.fillRect(x,y,bw,h);
    ctx.fillStyle="#333"; ctx.font="10px sans-serif";
    ctx.fillText(v, x+bw/2, y-4);
    // 标签
    let lab=(labels[i]||"").length>6?(labels[i]||"").slice(0,6):(labels[i]||"");
    ctx.fillText(lab, x+bw/2, H-30);
  });
}
function drawPie(ctx,W,H,ch){
  const vals=ch.values, labels=ch.labels;
  const total=vals.reduce((a,b)=>a+b,0)||1;
  const cx=W/2, cy=H/2, r=Math.min(W,H)/2-20;
  const PAL=getPalette();
  let ang=-Math.PI/2;
  vals.forEach((v,i)=>{
    const a2=ang + v/total*Math.PI*2;
    ctx.beginPath();
    ctx.moveTo(cx,cy);
    ctx.arc(cx,cy,r,ang,a2);
    ctx.closePath();
    ctx.fillStyle=ch.colors&&ch.colors[i]?ch.colors[i]:PAL[i%PAL.length];
    ctx.fill();
    ang=a2;
  });
  // 图例
  ctx.font="10px sans-serif"; ctx.textAlign="left";
  let ly=10;
  labels.forEach((l,i)=>{
    ctx.fillStyle=ch.colors&&ch.colors[i]?ch.colors[i]:PAL[i%PAL.length];
    ctx.fillRect(W-92, ly-8, 10,10);
    ctx.fillStyle="#333";
    ctx.fillText(l+" "+(vals[i]||0), W-78, ly);
    ly+=14;
  });
}
function drawLine(ctx,W,H,ch){
  const vals=ch.values, labels=ch.labels;
  const max=Math.max(1,...vals), min=Math.min(0,...vals);
  const padL=8,padB=30,padT=10,padR=8;
  const cw=W-padL-padR, chh=H-padB-padT;
  ctx.strokeStyle=green(); ctx.lineWidth=2; ctx.beginPath();
  vals.forEach((v,i)=>{
    const x=padL + (vals.length<=1?cw/2:i*cw/(vals.length-1));
    const y=padT+chh-((v-min)/(max-min||1))*chh;
    if(i===0) ctx.moveTo(x,y); else ctx.lineTo(x,y);
    ctx.fillStyle=green(); ctx.arc(x,y,2.5,0,Math.PI*2); ctx.fill();
  });
  ctx.stroke();
  ctx.fillStyle="#333"; ctx.font="10px sans-serif"; ctx.textAlign="center";
  labels.forEach((l,i)=>{
    const x=padL + (vals.length<=1?cw/2:i*cw/(vals.length-1));
    if(i%2===0||vals.length<=8) ctx.fillText(l, x, H-12);
  });
}

/* ==========================================================================
 * 独立能力页融合桥 + 全局命令面板（Ctrl / ⌘ + K）
 * 能力页以 iframe 承载，双方通过 postMessage 协作：
 *   子→父 ops:ready / ops:navigate / ops:openurl / ops:fullscreen / ops:toast
 *   父→子 ops:theme
 * ========================================================================== */
function escHtml(s){
  return String(s==null?"":s).replace(/[&<>"']/g,c=>({
    "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function frameSrc(url, params){
  try{
    const u=new URL(url||"/", location.origin);
    Object.keys(params||{}).forEach(k=>{
      if(params[k]!=null && params[k]!=="") u.searchParams.set(k, params[k]);
    });
    return u.pathname+(u.search||"");
  }catch(e){ return url||"/"; }
}
function bindFrameBar(box){
  if(!box) return;
  const fr=box.querySelector("iframe");
  if(fr){
    fr.addEventListener("load",()=>{
      const st=document.getElementById("frameState");
      if(st){ st.textContent="已就绪"; st.classList.add("ok"); }
      try{
        fr.contentWindow.postMessage({type:"ops:theme",
          theme:document.documentElement.dataset.theme||"light",
          brand:(window.DS && DS.brand())||null},"*");
      }catch(e){}
    });
  }
  box.querySelectorAll("[data-fa]").forEach(b=>{
    b.onclick=()=>{
      const a=b.dataset.fa;
      if(a==="refresh"&&fr){
        const st=document.getElementById("frameState");
        if(st){ st.textContent="加载中…"; st.classList.remove("ok"); }
        fr.src=fr.src;
      }else if(a==="full"){
        box.classList.toggle("frame-full");
        document.body.classList.toggle("has-frame-full");
      }else if(a==="new"&&fr){ window.open(fr.src,"_blank"); }
    };
  });
}
window.addEventListener("message",e=>{
  const d=e.data||{};
  if(!d.type||String(d.type).indexOf("ops:")!==0) return;
  if(d.type==="ops:ready"){
    const st=document.getElementById("frameState");
    if(st){ st.textContent="已就绪"; st.classList.add("ok"); }
  }else if(d.type==="ops:navigate"){
    openSub(d.module,d.sub,false,d.params||{});
  }else if(d.type==="ops:openurl"){
    if(d.url) window.open(d.url,"_blank");
  }else if(d.type==="ops:fullscreen"){
    const box=document.querySelector(".frame-box");
    if(box){ box.classList.toggle("frame-full"); document.body.classList.toggle("has-frame-full"); }
  }else if(d.type==="ops:toast"){
    portalToast(d.message||"");
  }
});
function portalToast(msg){
  if(window.OpsUI&&OpsUI.toast){ OpsUI.toast(msg); return; }
  let el=document.getElementById("portalToast");
  if(!el){
    el=document.createElement("div"); el.id="portalToast";
    el.style.cssText="position:fixed;right:20px;bottom:20px;z-index:3000;background:#11271c;"+
      "color:#eaf6ee;padding:10px 16px;border-radius:9px;font-size:12.5px;"+
      "box-shadow:0 10px 30px rgba(0,0,0,.25);opacity:0;transition:.2s";
    document.body.appendChild(el);
  }
  el.textContent=msg; el.style.opacity="1";
  clearTimeout(el._t); el._t=setTimeout(()=>{el.style.opacity="0";},2200);
}

const CM={open:false,items:[],idx:0,timer:null,seq:0,groups:[]};
function cmdkEnsure(){
  if(document.getElementById("cmdkMask")) return;
  const m=document.createElement("div");
  m.id="cmdkMask"; m.className="cmdk-mask";
  m.innerHTML='<div class="cmdk"><div class="cmdk-in"><span aria-hidden="true">'+dsIco("search",14)+"</span>"+
    '<input id="cmdkInput" autocomplete="off" placeholder="搜索菜单、业务系统、指标、术语、日志语句、接入配置…">'+
    '<kbd>Esc</kbd></div><div id="cmdkList" class="cmdk-list"></div>'+
    '<div class="cmdk-foot"><span>↑↓ 选择 · Enter 打开 · Esc 关闭</span>'+
    '<span>Ctrl / ⌘ + K 唤起</span></div></div>';
  document.body.appendChild(m);
  m.addEventListener("click",e=>{ if(e.target===m) cmdkClose(); });
  const inp=document.getElementById("cmdkInput");
  inp.addEventListener("input",()=>{
    clearTimeout(CM.timer); CM.timer=setTimeout(()=>cmdkQuery(inp.value),160);
  });
  inp.addEventListener("keydown",e=>{
    if(e.key==="Escape"){ e.preventDefault(); cmdkClose(); }
    else if(e.key==="ArrowDown"){ e.preventDefault(); cmdkMove(1); }
    else if(e.key==="ArrowUp"){ e.preventDefault(); cmdkMove(-1); }
    else if(e.key==="Enter"){ e.preventDefault(); cmdkExec(CM.items[CM.idx]); }
  });
  document.getElementById("cmdkList").addEventListener("click",e=>{
    const it=e.target.closest("[data-ci]");
    if(it) cmdkExec(CM.items[Number(it.dataset.ci)]);
  });
}
function cmdkOpen(){
  cmdkEnsure();
  document.getElementById("cmdkMask").classList.add("show");
  CM.open=true;
  const i=document.getElementById("cmdkInput");
  i.value=""; i.focus(); cmdkQuery("");
}
function cmdkClose(){
  const m=document.getElementById("cmdkMask");
  if(m) m.classList.remove("show");
  CM.open=false;
}
async function cmdkQuery(q){
  const box=document.getElementById("cmdkList"); if(!box) return;
  const kw=(q||"").trim();
  const seq=++CM.seq;
  if(!kw){
    let recent=[];
    try{ recent=JSON.parse(localStorage.getItem("opsui.cmdk.recent")||"[]"); }catch(e){}
    const quick=[
      {kind:"menu",title:"运维总览",sub:"工作台",icon:"🏠",module:"workbench",sub_key:"overview"},
      {kind:"menu",title:"告警处置台",sub:"告警管理",icon:"🔔",module:"alert",sub_key:"console"},
      {kind:"menu",title:"日志检索",sub:"日志管理",icon:"📜",module:"log",sub_key:"search"},
      {kind:"menu",title:"指标趋势",sub:"指标管理",icon:"📈",module:"metric",sub_key:"trend"},
      {kind:"menu",title:"接入运行监控",sub:"任务中心",icon:"📡",module:"task",sub_key:"ingest"},
      {kind:"menu",title:"API 文档中心",sub:"平台帮助",icon:"📚",module:"help",sub_key:"api"}
    ];
    CM.groups=[{name:recent.length?"最近访问":"快捷入口",icon:"⭐",
      items:(recent.length?recent:quick).slice(0,8)}];
  }else{
    box.innerHTML='<div class="cmdk-empty">检索中…</div>';
    try{
      const d=await api("/api/ext/v3/search?q="+encodeURIComponent(kw));
      if(seq!==CM.seq) return;
      CM.groups=d.groups||[];
    }catch(e){
      if(seq!==CM.seq) return;
      box.innerHTML='<div class="cmdk-empty">检索失败：'+escHtml(e.message)+"</div>";
      CM.groups=[]; return;
    }
  }
  if(seq!==CM.seq) return;
  CM.items=[]; CM.idx=0;
  if(!CM.groups.length){
    box.innerHTML='<div class="cmdk-empty">没有匹配结果，试试「超时」「指标」「静默」「接入」</div>';
    return;
  }
  let h="";
  CM.groups.forEach(g=>{
    h+='<div class="cmdk-group">'+menuIcon(g.icon||"", 13)+" "+escHtml(g.name)+
      ' <span>'+(g.total||0)+"</span></div>";
    (g.items||[]).forEach(it=>{
      const i=CM.items.length; CM.items.push(it);
      h+='<div class="cmdk-item'+(i===0?" on":"")+'" data-ci="'+i+'">'+
        '<span class="ic">'+(it.icon?menuIcon(it.icon,14):"▦")+"</span>"+
        '<span class="tx"><b>'+escHtml(it.title)+"</b><small>"+escHtml(it.sub||"")+"</small></span>"+
        '<span class="kd">'+escHtml(it.kind||"")+"</span></div>";
    });
  });
  box.innerHTML=h;
}
function cmdkMove(d){
  if(!CM.items.length) return;
  CM.idx=(CM.idx+d+CM.items.length)%CM.items.length;
  document.querySelectorAll("#cmdkList .cmdk-item").forEach((el,i)=>{
    el.classList.toggle("on",i===CM.idx);
    if(i===CM.idx) el.scrollIntoView({block:"nearest"});
  });
}
function cmdkExec(it){
  if(!it) return;
  cmdkClose();
  try{
    let r=JSON.parse(localStorage.getItem("opsui.cmdk.recent")||"[]");
    r=[it].concat(r.filter(x=>x.title!==it.title)).slice(0,6);
    localStorage.setItem("opsui.cmdk.recent",JSON.stringify(r));
  }catch(e){}
  let module=it.module, sub=it.sub_key;
  if(!module){
    const map={system:["metric","trend"],metric:["metric","trend"],
      query:["log","search"],term:["dict","glossary"],ingest:["alert","ingest"]};
    const t=map[it.kind]||["workbench","overview"];
    module=t[0]; sub=t[1];
  }
  const params={};
  try{
    const u=new URL(it.url||"",location.origin);
    u.searchParams.forEach((v,k)=>{ params[k]=v; });
  }catch(e){}
  openSub(module,sub,false,params);
}
document.addEventListener("keydown",e=>{
  const k=(e.key||"").toLowerCase();
  if((e.ctrlKey||e.metaKey)&&k==="k"){
    e.preventDefault(); CM.open?cmdkClose():cmdkOpen();
  }else if(k==="escape"&&CM.open){ cmdkClose(); }
});

boot();
