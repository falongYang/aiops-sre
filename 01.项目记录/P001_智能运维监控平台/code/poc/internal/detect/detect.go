// Package detect 端口设计 12.5 AlertDetectJob（Flink 伪代码）→ Go 可运行实现。
// 规则广播 + 动态基线降级到固定阈值（设计 5.3 冷启动降级原则）。
package detect

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"

	"postaiops/poc/internal/model"
)

// RuleSet 检测规则集（设计 12.5 规则广播状态）。
type RuleSet struct {
	Thresholds map[string]float64 // metric -> 固定阈值（冷启动期使用）
	Rules      map[string]string  // metric -> 规则名
}

// DefaultRuleSet 默认规则（POC 阈值，生产由规则广播热更新）。
func DefaultRuleSet() *RuleSet {
	return &RuleSet{
		Thresholds: map[string]float64{
			"cpu_usage":      85,
			"mem_usage":      88,
			"txn_latency_ms": 800,
			"error_rate":     5,
		},
		Rules: map[string]string{
			"cpu_usage":      "CPU_HIGH",
			"mem_usage":      "MEM_HIGH",
			"txn_latency_ms": "LATENCY_HIGH",
			"error_rate":     "ERR_RATE_HIGH",
		},
	}
}

// Evaluate 对单条指标点做阈值检测，越界则返回告警（含幂等 ID）。
// 动态基线（设计 12.5 STL）在冷启动期未就绪，降级为固定阈值（满足 R5）。
func (r *RuleSet) Evaluate(mp model.MetricPoint) *model.AlertEvent {
	thr, ok := r.Thresholds[mp.Metric]
	if !ok {
		return nil
	}
	if mp.Value <= thr {
		return nil
	}
	rule := r.Rules[mp.Metric]
	sev := "P3"
	if mp.Value > thr*1.3 {
		sev = "P2"
	}
	if mp.Value > thr*1.8 {
		sev = "P1"
	}
	msg := fmt.Sprintf("%s %s=%.1f 超过阈值 %.1f", mp.CIID, mp.Metric, mp.Value, thr)
	// 幂等键：CI+规则+分钟窗口（设计：sha256 唯一键 + Exactly-Once）
	key := fmt.Sprintf("%s|%s|%s", mp.CIID, rule, mp.TS.Format("2006-01-02T15:04"))
	h := sha256.Sum256([]byte(key))
	return &model.AlertEvent{
		ID:        hex.EncodeToString(h[:]),
		TS:        mp.TS,
		CIID:      mp.CIID,
		DeptID:    mp.DeptID,
		Rule:      rule,
		Severity:  sev,
		Metric:    mp.Metric,
		Value:     mp.Value,
		Threshold: thr,
		Msg:       msg,
		Raw:       true,
	}
}
