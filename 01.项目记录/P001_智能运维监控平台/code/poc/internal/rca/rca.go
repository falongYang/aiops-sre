// Package rca 端口设计 12.1.1 RCA 六阶段流水线。
// 阶段1 窗口聚合 → 阶段2 拓扑收敛 → 阶段3 时序因果DAG → 阶段4 变更加权证据
// → 阶段5 LLM 联合推理（委托 gateway.Reasoner，可插拔）→ 阶段6 知识匹配落库。
package rca

import (
	"fmt"
	"time"

	"postaiops/poc/internal/gateway"
	"postaiops/poc/internal/model"
	"postaiops/poc/internal/store"
	"postaiops/poc/internal/topology"
)

// Analyze 对触发事件执行六阶段根因分析，返回结论（含阶段5/6 结果）。
// trigger 为触发 RCA 的收敛事件（设计 12.1 入口：告警事件触发）。
func Analyze(trigger *model.Incident, st *store.Store, g *topology.Graph,
	changes []model.ChangeEvent, logs []model.LogEntry, kb []model.KBCase,
	reasoner gateway.Reasoner) (*model.RCAResult, error) {

	// 阶段1：告警窗口聚合（±15min，设计 12.1.1 阶段1）
	winStart := trigger.FirstTS.Add(-15 * time.Minute)
	winEnd := trigger.LastTS.Add(15 * time.Minute)
	alerts := st.AlertsSince(winStart)
	alerts = filterUntil(alerts, winEnd)

	// 构建告警摘要（设计 12.1.4 alert_summary）
	summary := make([]model.AlertSummary, 0, len(alerts))
	for _, a := range alerts {
		summary = append(summary, model.AlertSummary{
			CIID:   a.CIID,
			Metric: a.Metric,
			Value:  a.Value,
			Time:   a.TS.Format("15:04"),
		})
	}

	// 阶段2/3：拓扑收敛 + 时序因果（设计 12.1.2 / 12.1.3）
	// 拓扑图注入告警档案；传播方向由推理器按入度重建
	topoMap := g.TopologyMap()

	// 阶段4：变更加权与证据收集（窗口内变更/日志/指标段）
	ch := filterChanges(changes, winStart, winEnd)
	lg := filterLogs(logs, winStart, winEnd)
	metrics := metricSegments(alerts)

	bundle := &model.ContextBundle{
		EventUUID:    fmt.Sprintf("AE%s", trigger.ID),
		AlertSummary: summary,
		Topology:     topoMap,
		Metrics:      metrics,
		Logs:         lg,
		Changes:      ch,
		KBCases:      kb,
		WindowStart:  winStart,
		WindowEnd:    winEnd,
	}

	// 阶段5：LLM 多模态联合推理（模型可插拔，R2 未决用 Internal）
	res, err := reasoner.Analyze(bundle)
	if err != nil {
		return nil, fmt.Errorf("阶段5 推理失败: %w", err)
	}
	// 阶段6：知识匹配与结论落库（落库动作由主链路调用方执行；此处回填 KB 命中）
	if len(kb) > 0 {
		// reasoner 已写 KBMatched；如无则由相似度最高者补齐
		if res.KBMatched == "" {
			res.KBMatched = kb[0].CaseID
		}
	}
	return res, nil
}

func filterUntil(a []model.AlertEvent, until time.Time) []model.AlertEvent {
	out := a[:0]
	for _, x := range a {
		if x.TS.Before(until) || x.TS.Equal(until) {
			out = append(out, x)
		}
	}
	return out
}

func filterChanges(c []model.ChangeEvent, s, e time.Time) []model.ChangeEvent {
	var out []model.ChangeEvent
	for _, x := range c {
		if x.Time.After(s) && x.Time.Before(e) {
			out = append(out, x)
		}
	}
	return out
}

func filterLogs(l []model.LogEntry, s, e time.Time) []model.LogEntry {
	var out []model.LogEntry
	for _, x := range l {
		if x.TS.After(s) && x.TS.Before(e) {
			out = append(out, x)
		}
	}
	return out
}

// metricSegments 由告警聚合生成指标趋势段（POC 用计数模拟"趋势"，生产接真实指标段）。
func metricSegments(alerts []model.AlertEvent) map[string]model.MetricSeg {
	byCI := map[string]int{}
	for _, a := range alerts {
		byCI[a.CIID]++
	}
	out := map[string]model.MetricSeg{}
	for ci, n := range byCI {
		trend := "stable"
		if n >= 5 {
			trend = fmt.Sprintf("up %dx (异常集中)", n)
		} else if n >= 2 {
			trend = "rising"
		}
		out[ci] = model.MetricSeg{Start: "窗口起始", End: "窗口结束", Trend: trend}
	}
	return out
}
