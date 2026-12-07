"use strict";
// Read-only observation health, isolated from the existing reliability workflow.
(() => {
  const get = id => document.getElementById(id);
  let sequence = 0;
  const labels = {healthy:"正常",degraded:"降级",disabled:"已停用",stale:"过期",insufficient:"样本不足",no_data:"无数据"};
  const reasons = {never_collected:"尚未采集",missing_configuration:"缺少配置",missing_credentials:"缺少凭证",invalid_configuration:"配置无效",empty_data:"返回空数据",no_data:"无数据",partial_data:"部分数据",upstream_warning:"上游警告",authentication_failed:"上游认证失败",timeout:"采集超时",connection_failed:"连接失败",upstream_unavailable:"上游不可用",invalid_response:"响应无效",invalid_counts:"事件计数无效",label_mismatch:"标签不匹配",ambiguous_series:"序列不唯一",event_conflict:"事件冲突",response_too_large:"响应过大",redirect_rejected:"重定向被拒绝",history_gap:"历史缺口",stale:"数据过期",rate_limited:"请求限频",busy:"采集中",disabled:"已停用"};
  const reason = code => code === "" ? "本轮完整成功" : reasons[code] || "未知原因";
  const value = input => input == null ? "未知" : String(input);
  const timestamp = input => input == null ? "未知" : new Date(input * 1000).toLocaleString();
  const item = (tag, text) => { const element = document.createElement(tag); element.textContent = text; return element; };
  function localDate(date) { return new Date(date.getTime() - date.getTimezoneOffset()*60000).toISOString().slice(0,16); }
  get("observation-from").value = localDate(new Date(Date.now()-86400000));
  get("observation-to").value = localDate(new Date());
  function state(text, error = false) {
    get("observation-state").textContent = text;
    get("observation-state").classList.toggle("error", error);
  }
  async function refresh() {
    const current = ++sequence;
    const service = get("services").value;
    const panel = get("observation-results"); panel.replaceChildren();
    get("observation-refresh").disabled = false; panel.setAttribute("aria-busy","false");
    if (!service) { state("请先选择服务。"); return; }
    const from = new Date(get("observation-from").value).getTime()/1000;
    const to = new Date(get("observation-to").value).getTime()/1000;
    if (!Number.isFinite(from) || !Number.isFinite(to) || from >= to || to-from > 90*86400) {
      state("请选择有效起止时间，开始应早于结束且跨度不超过90天。",true); return;
    }
    const button = get("observation-refresh"); button.disabled = true;
    get("observation-results").setAttribute("aria-busy","true");
    state("正在加载观测数据…");
    try {
      const query = new URLSearchParams({service,from:String(from),to:String(to)});
      const source = get("observation-source").value.trim(); if(source) query.set("source",source);
      const share = new URLSearchParams(location.search).get("sharecode"); if(share) query.set("sharecode",share);
      const response = await fetch("/api/ext/sre/pilot/observation_health?"+query);
      if(response.status === 401) throw Error("请先登录统一门户。");
      if(response.status === 403) throw Error("当前账号没有观测数据读取权限。");
      if(!response.ok) throw Error("观测数据读取失败，请重试。");
      const data = await response.json();
      if(current !== sequence) return;
      if(!Array.isArray(data.sources) || !Array.isArray(data.samples) || !Array.isArray(data.attempts)) throw Error("观测数据响应结构不完整，请重试。");
      state(`查询窗口：${timestamp(data.from)} 至 ${timestamp(data.to)} · 生成时间 ${timestamp(data.generated)}${data.truncated ? " · 返回记录已截断，建议缩短时间范围" : ""}`);
      if(!data.sources.length) panel.append(item("p","当前条件下没有观测来源，不能据此判断健康。"));
      for(const source of data.sources) {
        const card = document.createElement("article"), health = source.health || {};
        card.append(item("h3",`来源 ${value(source.source)} · ${labels[health.status] || "未知状态"}`));
        card.append(item("p",`配置版本 ${value(source.version)} · 提供方 ${value(source.provider)} · 桶宽 ${value(source.step_seconds)} 秒`));
        card.append(item("p",`当前健康原因：${reason(health.reason)}；当前健康不随历史查询窗口重算。`));
        card.append(item("p",`最近尝试 ${timestamp(health.last_attempt)} · 最近成功 ${timestamp(health.last_success)} · 最近样本 ${timestamp(health.latest_sample)}`));
        card.append(item("p",`延迟 ${health.lag_seconds == null ? "未知" : value(health.lag_seconds)+" 秒"} · 本轮新增样本桶 ${value(health.sample_count)} · 累计新增样本桶 ${value(health.total_samples)} · 尝试 ${value(health.attempts)} · 下次到期 ${timestamp(health.next_due)}`));
        card.append(item("p", `失败/告警：${Array.isArray(health.errors) ? health.errors.length ? health.errors.map(reason).join("；") : "本轮无错误码" : "未知"} · 请求耗时 ${health.duration_seconds == null ? "未知" : value(health.duration_seconds)+" 秒"}`));
        panel.append(card);
      }
      const details = document.createElement("details"); details.append(item("summary",`窗口样本追溯（${data.samples.length} 条）`));
      if(!data.samples.length) details.append(item("p","查询窗口内无样本。"));
      for(const sample of data.samples) details.append(item("p",`来源 ${value(sample.source_ref)} · 版本 ${value(sample.source_version)} · SLI ${value(sample.sli)} · ${timestamp(sample.ts)} · 桶宽 ${value(sample.bucket_seconds)} 秒 · 采集于 ${timestamp(sample.collected_at)} · 好事件 ${value(sample.good)} / 总事件 ${value(sample.total)}`));
      panel.append(details);
      const history = document.createElement("details"); history.append(item("summary",`窗口采集记录（${data.attempts.length} 条）`));
      if(!data.attempts.length) history.append(item("p","查询窗口内无采集记录。"));
      for(const attempt of data.attempts) {
        const health = attempt.health || {};
        history.append(item("p",`${timestamp(attempt.ts)} · 来源 ${value(attempt.source)} · 版本 ${value(attempt.source_version)} · ${labels[health.status] || "未知状态"} · ${reason(health.reason)} · 尝试 ${value(health.attempts)} · 新增桶 ${value(health.sample_count)} · ${Array.isArray(health.errors) ? health.errors.map(reason).join("；") || "无错误码" : "错误未知"}`));
      }
      panel.append(history);
    } catch(error) { if(current === sequence) state(error.message || "观测数据读取失败，请重试。",true); }
    finally { if(current === sequence) {button.disabled=false; panel.setAttribute("aria-busy","false");} }
  }
  get("observation-form").addEventListener("submit",event=>{event.preventDefault();refresh();});
  window.refreshSREObservation = refresh;
})();
