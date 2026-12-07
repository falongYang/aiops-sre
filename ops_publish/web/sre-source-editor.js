"use strict";
(() => {
  const el = id => document.getElementById(id), form = el("source-config-form");
  const fields = ["source","step_seconds","settle_seconds","timeout_seconds","max_attempts","enabled","token_required","availability","latency","end_availability","end_latency"];
  let rows = [], selected = null, sequence = 0, writable = false;
  const pending = new Set();
  const node = (tag,text) => {const element=document.createElement(tag);element.textContent=text;return element;};
  const message = (text,error=false) => {el("source-config-message").textContent=text;el("source-config-message").classList.toggle("error",error);};
  const service = () => el("services").value;
  async function api(path,payload) {
    const url=new URL("/api/ext/sre/pilot/"+path,location.origin);
    const share=new URLSearchParams(location.search).get("sharecode");if(share)url.searchParams.set("sharecode",share);
    const response=await fetch(url,payload?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)}:{});
    if(response.status===403)throw Error("当前账号没有此操作权限。");
    if(response.status===401)throw Error("请先登录统一门户。");
    const body=await response.json();if(!response.ok)throw Error(body.error||"请求失败，请重试。");return body;
  }
  function edit(row) {
    selected=row;form.reset();
    for(const name of fields) {
      const input=form.elements[name];
      if(name.startsWith("end_"))input.value=row?.bucket_end_queries?.[name.slice(4)]||"";
      else if(["availability","latency"].includes(name))input.value=row?.queries?.[name]||"";
      else if(input.type==="checkbox")input.checked=row?Boolean(row[name]):true;
      else if(row?.[name]!=null)input.value=row[name];
    }
    form.elements.source.readOnly=Boolean(row);
    const frozen=row?.health?.last_attempt!=null;
    for(const name of ["availability","latency","end_availability","end_latency","step_seconds","settle_seconds"])form.elements[name].readOnly=frozen;
    el("source-frozen").textContent=frozen?"首次采集已尝试：查询、桶宽、结算延迟和闭桶元数据已冻结，启停保留原口径。":"首次采集前可调整桶口径；新增来源不能替代已有SLI绑定。";
    el("source-environment").textContent=row?`配置版本 ${row.version} · 环境变量名称（仅供部署者配置）：${row.environment?.url||"未知"} / ${row.environment?.token||"未知"}`:"地址与凭证仅由服务端环境提供，此处不输入。";
  }
  function payload() {
    const data={service:service(),source:form.elements.source.value.trim(),value_semantics:"bucket_counts",queries:{},bucket_end_queries:{}};
    for(const sli of ["availability","latency"]) {
      const query=form.elements[sli].value.trim(),end=form.elements["end_"+sli].value.trim();
      if(query)data.queries[sli]=query;if(end)data.bucket_end_queries[sli]=end;
    }
    for(const key of ["step_seconds","settle_seconds","timeout_seconds","max_attempts"])data[key]=Number(form.elements[key].value);
    for(const key of ["enabled","token_required"])data[key]=form.elements[key].checked;
    if(!Object.keys(data.queries).length)throw Error("至少填写一项SLI查询。");
    if(data.settle_seconds!==0&&data.settle_seconds!==data.step_seconds)throw Error("结算延迟必须为0或一个完整桶宽。");
    if(Object.keys(data.bucket_end_queries).length&&Object.keys(data.queries).sort().join()!==Object.keys(data.bucket_end_queries).sort().join())throw Error("闭桶元数据必须覆盖全部配置SLI。");
    if(selected?.health?.last_attempt!=null)for(const key of ["queries","bucket_end_queries","step_seconds","settle_seconds"])data[key]=selected[key]??(key==="settle_seconds"?0:{});
    return data;
  }
  async function refresh() {
    const stamp=++sequence,current=service();rows=[];selected=null;el("source-config-list").replaceChildren();edit(null);
    el("source-config-editor").hidden=true;
    if(!current){message("请先选择服务。");return;}
    message("正在读取来源配置…");
    try {
      const result=await api("observation_sources?"+new URLSearchParams({service:current}));
      if(stamp!==sequence)return false;
      rows=result.sources; if(!Array.isArray(rows))throw Error("来源配置响应不完整。");
      for(const row of rows) {
        const article=node("article",`来源 ${row.source} · 版本 ${row.version} · ${row.enabled?"启用":"停用"}`);
        const button=node("button","查看与维护");button.type="button";button.addEventListener("click",()=>{edit(row);form.elements.source.focus();});article.append(button);
        if(writable){const collect=node("button","手动采集");collect.type="button";collect.disabled=!row.enabled;collect.addEventListener("click",()=>mutate("collect:"+current+":"+row.source,async()=>{
          const result=await api("observation_collect",{service:current,source:row.source});
          if(service()!==current)return;
          const health=result.health||{};
          const resultMessage=(["busy","rate_limited"].includes(health.reason)?`采集未执行：${health.reason}`:`采集返回 ${health.status||"未知"} · 原因 ${health.reason||"无错误码"} · 新增桶 ${health.sample_count??"未知"}`);
          await reread(current);message(resultMessage);window.refreshSREObservation?.();
        }));article.append(collect);}
        el("source-config-list").append(article);
      }
      el("source-config-editor").hidden=!writable;
      message(rows.length?"来源配置已读取。":"当前服务尚无观测来源。");return true;
    }catch(error){if(stamp===sequence)message(error.message,true);return false;}
  }
  async function reread(current) {
    const draft=fields.map(name=>[name,form.elements[name].value,form.elements[name].checked]), previous=selected;
    const ok=await refresh();if(service()===current&&!ok){edit(previous);for(const [name,value,checked]of draft){form.elements[name].value=value;form.elements[name].checked=checked;}el("source-config-editor").hidden=!writable;throw Error("操作已提交，但重读未确认；请刷新核对，不要自动重复提交。");}
  }
  async function mutate(key,operation) {
    if(!writable||pending.size)return;
    const mutationService=service();
    pending.add(key);el("source-config-workspace").setAttribute("aria-busy","true");
    const controls=Array.from(el("source-config-workspace").querySelectorAll("input,button"));const old=controls.map(c=>c.disabled);controls.forEach(c=>c.disabled=true);
    try{await operation();}catch(error){if(service()===mutationService)message(error.message,true);}finally{pending.delete(key);controls.forEach((c,i)=>c.disabled=old[i]);el("source-config-workspace").setAttribute("aria-busy","false");}
  }
  form.addEventListener("submit",event=>{event.preventDefault();if(!form.reportValidity())return;let data;try{data=payload();}catch(error){message(error.message,true);return;}
    mutate("save",async()=>{await api("observation_sources",data);if(service()!==data.service)return;const source=data.source;await reread(data.service);const row=rows.find(r=>r.source===source);if(row)edit(row);message("保存后已重读确认。");});
  });
  el("source-config-new").addEventListener("click",()=>edit(null));
  el("source-config-refresh").addEventListener("click",()=>{if(!pending.size)refresh();});
  window.refreshSRESourceEditor=async permissions=>{writable=permissions;await refresh();};
})();
