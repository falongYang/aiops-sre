#!/usr/bin/env bash
# =============================================================================
# 可观测指标采集脚本（DevOps E012）
#
# 设计对应《数据平台详细设计 v1.0》第 10 节“可观测”：
#   四指标 —— 新鲜度(freshness) / 质量(quality) / 失败率(failure_rate) / 成本(cost)
# 输出 Prometheus 文本格式（可被 Prometheus / 自建采集器抓取），离线时给出桩值。
#
# 用法：
#   ./collect_metrics.sh            # 探测 http://localhost:8080
#   API_BASE=http://svc:8080 ./collect_metrics.sh
#   ./collect_metrics.sh | curl --data-binary @- http://prometheus-pushgw:9091/metrics/job/dp
# =============================================================================
set -o pipefail

API_BASE="${API_BASE:-http://localhost:8080}"
API_KEY="${API_KEY:-demo-key}"
PERIOD="${PERIOD:-2026-10}"
NOW_TS="$(date +%s)"

# 工具：安全 curl（无服务时返回空，降级到桩值）
http_get() {
  curl -s --max-time 3 "$1" 2>/dev/null || true
}

echo "# HELP dp_data_freshness_seconds 数据新鲜度：Gold 最后更新距现在的秒数（越小越新鲜）"
echo "# TYPE dp_data_freshness_seconds gauge"
freshness=0
health_json="$(http_get "${API_BASE}/health?apikey=${API_KEY}")"
if gold_fresh="$(printf '%s' "$health_json" | grep -o '"gold_fresh":"[^"]*"' | sed 's/"gold_fresh":"//;s/"$//')" && [ -n "$gold_fresh" ]; then
  fresh_ts="$(TZ=UTC date -j -f '%Y-%m-%dT%H:%M:%SZ' "$gold_fresh" +%s 2>/dev/null || echo "$NOW_TS")"
  freshness=$(( NOW_TS - fresh_ts ))
  [ "$freshness" -lt 0 ] && freshness=0
fi
echo "dp_data_freshness_seconds{layer=\"gold\"} ${freshness}"

echo "# HELP dp_data_quality_score 数据质量健康分（0-100，取部门健康度均值，越高越好）"
echo "# TYPE dp_data_quality_score gauge"
quality=0
dept_json="$(http_get "${API_BASE}/api/v1/metrics/dept_health?period=${PERIOD}&apikey=${API_KEY}")"
if scores="$(printf '%s' "$dept_json" | grep -o '"score":[0-9.]*' | sed 's/.*://')"; then
  cnt=0; sum=0
  for s in $scores; do sum=$(echo "$sum + $s" | bc 2>/dev/null || awk "BEGIN{print $sum+$s}"); cnt=$((cnt+1)); done
  if [ "$cnt" -gt 0 ]; then quality=$(awk "BEGIN{printf \"%.2f\", $sum/$cnt}"); fi
fi
echo "dp_data_quality_score{period=\"${PERIOD}\"} ${quality}"

echo "# HELP dp_pipeline_failure_rate 管道/接口失败率（0-1，桩值：演示从探针估算）"
echo "# TYPE dp_pipeline_failure_rate gauge"
# 桩：对 /health 连续探测 N 次，统计失败比例；真实环境替换为调度平台/网关访问日志统计。
fail=0; total=5
for i in $(seq 1 $total); do
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "${API_BASE}/health" 2>/dev/null || echo 000)"
  [ "$code" = "200" ] || fail=$((fail+1))
done
failure_rate=$(awk "BEGIN{printf \"%.4f\", $fail/$total}")
echo "dp_pipeline_failure_rate{probe=\"health\"} ${failure_rate}"

echo "# HELP dp_cost_estimate_yuan 成本估算（元，桩值：按调用量×单价，占位）"
echo "# TYPE dp_cost_estimate_yuan gauge"
# 桩：真实环境对接云账单/资源计量；此处以“请求计数×单价”演示成本可观测。
req_count="${REQ_COUNT:-1200}"
unit_price="${UNIT_PRICE:-0.0008}"   # 元/次（占位单价）
cost=$(awk "BEGIN{printf \"%.2f\", $req_count*$unit_price}")
echo "dp_cost_estimate_yuan{period=\"${PERIOD}\"} ${cost}"

echo "# HELP dp_scrape_timestamp 采集时间戳"
echo "# TYPE dp_scrape_timestamp gauge"
echo "dp_scrape_timestamp ${NOW_TS}"

exit 0
