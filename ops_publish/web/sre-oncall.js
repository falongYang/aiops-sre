"use strict";
(() => {
  const el=id=>document.getElementById(id), form=el("oncall-plan-form");
  let snapshot=null, incidents=[], writable=false, sequence=0, pending=false;
  const node=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;return n;};
  const state=(text,error=false)=>{el("oncall-plan-state").textContent=text;el("oncall-plan-state").classList.toggle("error",error);};
  function parts(ts,zone) {
    return Object.fromEntries(new Intl.DateTimeFormat("en-CA",{timeZone:zone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23",timeZoneName:"longOffset"}).formatToParts(new Date(ts*1000)).filter(p=>p.type!=="literal").map(p=>[p.type,p.value]));
  }
  function instant(value,zone) {
    if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$/.test(value))throw Error("时间须含秒及显式UTC偏移，例如2026-11-01T01:30:00-04:00。");
    const ts=Date.parse(value)/1000;if(!Number.isFinite(ts))throw Error("时间无效。");
    const p=parts(ts,zone),wall=`${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}:${p.second}`;
    if(wall!==value.slice(0,19))throw Error("时间与所选IANA时区不一致，可能为DST不存在时刻或偏移错误。");
    return ts;
  }
  function route(config,ts) {
    const p=parts(ts,config.timezone||"UTC"),minute=Number(p.hour)*60+Number(p.minute);
    let primary=config.primary||"",backup=config.backup||"";
    if(config.shifts?.length){primary="";backup="";for(const shift of config.shifts){const a=minutes(shift.start),b=minutes(shift.end);if(a===b||(a<b?minute>=a&&minute<b:minute>=a||minute<b)){primary=shift.primary||"";backup=shift.backup||"";break;}}}
    for(const row of config.overrides||[])if(row.start<=ts&&ts<row.end){primary=row.primary??primary;backup=row.backup??backup;}
    return {primary,backup,local:`${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute} ${p.timeZoneName}`};
  }
  function minutes(value){if(!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value))throw Error("班次须为HH:MM。");const [h,m]=value.split(":").map(Number);return h*60+m;}
  function validate(shifts,overrides){const occupied=new Set();for(const row of shifts){const a=minutes(row.start),b=minutes(row.end);for(let n=0;n<1440;n++){if(a===b||(a<b?n>=a&&n<b:n>=a||n<b)){if(occupied.has(n))throw Error("班次不可重叠。");occupied.add(n);}}}const sorted=[...overrides].sort((a,b)=>a.start-b.start);for(let i=0;i<sorted.length;i++){if(!(sorted[i].end>sorted[i].start))throw Error("替班结束须晚于开始。");if(i&&sorted[i].start<sorted[i-1].end)throw Error("替班不可重叠。");}}
  async function api(path,payload){const url=new URL("/api/ext/sre/pilot/"+path,location.origin);const share=new URLSearchParams(location.search).get("sharecode");if(share)url.searchParams.set("sharecode",share);const response=await fetch(url,payload?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)}:{});if(response.status===403)throw Error("当前账号没有此操作权限。");if(response.status===401)throw Error("请先登录统一门户。");const body=await response.json();if(!response.ok)throw Error(body.error||"请求失败。");return body;}
  function row(kind,value={}) {
    const fieldset=document.createElement("fieldset");fieldset.append(node("legend",kind==="shifts"?"每日班次（起止相同表示全天）":"临时替班（半开区间）"));
    for(const name of ["start","end","primary","backup"]){const label=node("label",{start:"开始",end:"结束",primary:"主值班",backup:"备值班"}[name]);const input=document.createElement("input");input.dataset.field=name;input.required=["start","end"].includes(name);input.type=kind==="shifts"&&["start","end"].includes(name)?"time":"text";input.value=value[name]??"";if(kind==="overrides"&&typeof value[name]==="number"){const p=parts(value[name],form.elements.timezone.value);input.value=`${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}:${p.second}${p.timeZoneName==="GMT"?"Z":p.timeZoneName.replace("GMT","")}`;}label.append(input);fieldset.append(label);}
    const remove=node("button","移除此项");remove.type="button";remove.addEventListener("click",()=>fieldset.remove());fieldset.append(remove);el("oncall-"+kind).append(fieldset);
  }
  function fill(service){for(const name of ["timezone","primary","backup","escalate_seconds"])form.elements[name].value=service[name]??"";for(const kind of ["shifts","overrides"]){el("oncall-"+kind).replaceChildren();for(const value of service[kind]||[])row(kind,value);}}
  function draft(){const data={};for(const name of ["timezone","primary","backup","escalate_seconds"])data[name]=form.elements[name].value.trim();data.escalate_seconds=Number(data.escalate_seconds);parts(Date.now()/1000,data.timezone);for(const kind of ["shifts","overrides"])data[kind]=Array.from(el("oncall-"+kind).children,fieldset=>Object.fromEntries(Array.from(fieldset.querySelectorAll("input"),input=>[input.dataset.field,kind==="overrides"&&["start","end"].includes(input.dataset.field)?instant(input.value.trim(),data.timezone):input.value.trim()])));validate(data.shifts,data.overrides);return data;}
  function localDate(ts,zone) {
    const p=parts(ts,zone);return `${p.year}-${p.month}-${p.day}`;
  }
  function dateBoundary(date,zone) {
    // Find the first real instant of a local date, including midnight DST gaps.
    const nominal=Date.parse(date+"T00:00:00Z")/1000;
    let lower=nominal-48*3600,upper=nominal+48*3600;
    while(lower<upper){const middle=Math.floor((lower+upper)/2);if(localDate(middle,zone)<date)lower=middle+1;else upper=middle;}
    return lower;
  }
  function calendarDays(ts,zone) {
    const first=localDate(ts,zone),base=Date.parse(first+"T00:00:00Z");
    const dates=Array.from({length:8},(_,day)=>new Date(base+day*86400000).toISOString().slice(0,10));
    return dates.slice(0,7).map((date,index)=>({date,start:dateBoundary(date,zone),end:dateBoundary(dates[index+1],zone)}));
  }
  function preview(){try{if(!snapshot)throw Error("请先选择并加载服务。");const ts=Date.parse(el("oncall-at").value)/1000;if(!Number.isFinite(ts)||!/(?:Z|[+-]\d{2}:\d{2})$/.test(el("oncall-at").value))throw Error("预览时刻须含UTC偏移。");const config=draft(),cards=[];for(const day of calendarDays(ts,config.timezone)){const details=document.createElement("details");details.append(node("summary",`${day.date} · ${config.timezone} · 当前配置本地预览（日内重复配置，非weekday规则）`));for(let at=day.start;at<day.end;at+=3600){const value=route(config,at);details.append(node("p",`${value.local} · 主 ${value.primary||"无人值守"} · 备 ${value.backup||"无人值守"}`));}if(day.start===day.end)details.append(node("p","此本地日期因时区跳变不存在。"));cards.push(details);}el("oncall-calendar").replaceChildren(...cards);el("oncall-upgrades").replaceChildren();for(const incident of incidents){const article=document.createElement("article");const stopped=incident.state!=="open"||incident.burn_active===false;const routing=incident.routing;let text=`${incident.name||incident.ref} · ${stopped?"后续升级已停止（不会撤回在途请求）":"客户端升级投影，实际资格由后端决定"}`;if(!stopped&&routing){const projected=route(routing,ts),start=incident.timeline?.[0]?.ts;if(Number.isFinite(start)){const name=ts-start>=routing.escalate_seconds?"backup":"primary";text+=` · 快照版本 ${routing.policy_version??incident.policy_version??"未知"} · ${name==="backup"?"备值班":"主值班"} ${projected[name]||"无人值守"}`;}}else if(!stopped)text+=" · 缺少事故路由快照，不能预览";article.append(node("p",text));for(const attempt of incident.notifications||[])article.append(node("p",`实际尝试 ${attempt.route} · ${attempt.result}（不据此推断送达或已读）`));if(writable&&incident.state==="open"){const button=node("button","确认事故并停止后续升级");button.type="button";button.addEventListener("click",()=>mutate(async()=>{await api("incident",{service:snapshot.code,ref:incident.ref,state:"acknowledged",note:"值班工作台确认",expected_version:incident.version||1});}));article.append(button);}el("oncall-upgrades").append(article);}if(!incidents.length)el("oncall-upgrades").append(node("p","当前服务暂无事故。"));state("本地预览已更新；不是历史事实，不发送通知。");}catch(error){state(error.message,true);}}
  async function refresh(canWrite){writable=canWrite;const stamp=++sequence,code=el("services").value;snapshot=null;incidents=[];el("oncall-calendar").replaceChildren();el("oncall-upgrades").replaceChildren();el("oncall-plan-current").textContent="";el("oncall-plan-editor").hidden=true;if(!code){state("请先选择服务。");return false;}state("正在加载值班配置…");try{const [services,current,result]=await Promise.all([api("services"),api("oncall?"+new URLSearchParams({service:code})),api("incidents?"+new URLSearchParams({service:code}))]);if(stamp!==sequence)return false;snapshot=services.services.find(s=>s.code===code);if(!snapshot)throw Error("当前服务不可用。");incidents=result.incidents;fill(snapshot);el("oncall-plan-editor").hidden=false;form.querySelector('[type="submit"]').hidden=!writable;el("oncall-plan-current").textContent=`服务器当前：${current.quality==="assigned"?"已分配":current.quality==="unassigned"?"无人值守":"未知"} · ${current.primary||"—"} / ${current.backup||"—"} · ${current.timezone} · 策略版本 ${current.policy_version}`;preview();return true;}catch(error){if(stamp===sequence)state(error.message,true);return false;}}
  async function mutate(operation){if(!writable||pending)return;pending=true;const code=el("services").value,stamp=sequence;const controls=Array.from(el("oncall-plan").querySelectorAll("button,input"));controls.forEach(c=>c.disabled=true);try{await operation();if(code!==el("services").value||stamp!==sequence)return;const values=Array.from(form.querySelectorAll("input"),input=>[input,input.value]);if(!await refresh(writable)){for(const [input,value]of values)input.value=value;el("oncall-plan-editor").hidden=false;throw Error("操作已提交但重读未确认，请刷新核对，勿自动重提。");}}catch(error){if(code===el("services").value&&(stamp===sequence||snapshot===null))state(error.message,true);}finally{pending=false;controls.forEach(c=>c.disabled=false);}}
  form.addEventListener("submit",event=>{event.preventDefault();if(!form.reportValidity()||!snapshot)return;let config;try{config=draft();}catch(error){state(error.message,true);return;}const original=snapshot;const data={service:original.code,expected_revision:original.catalog_revision};for(const field of ["name","owner","environment","cmdb_ref","dependencies","labels","availability","latency","days","min_events","primary","backup","escalate_seconds","policy","timezone","shifts","overrides","silence_until"])if(original[field]!==undefined)data[field]=original[field];Object.assign(data,config);mutate(()=>api("services",data));});
  el("oncall-preview").addEventListener("click",preview);for(const kind of ["shifts","overrides"])el("oncall-add-"+kind).addEventListener("click",()=>row(kind));el("oncall-plan-refresh").addEventListener("click",()=>{if(!pending)refresh(writable);});el("oncall-at").value=new Date().toISOString().replace(/\.\d{3}Z$/,"Z");
  window.refreshSREOncall=refresh;
  window.SREOncallMath={parts,instant,route,validate,calendarDays};
})();
