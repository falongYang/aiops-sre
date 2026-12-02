// Package detect 之规则管理：告警检测规则可配置、运行期热更新、持久化。
// 设计 12.5 规则广播状态的可配置落地版（受限 POC 用文件持久化替代规则广播热更新）。
package detect

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"sync"

	"postaiops/poc/internal/model"
)

// RuleConfig 单条检测规则（可配置）。
type RuleConfig struct {
	Metric    string  `json:"metric"`     // 指标名（cpu_usage / mem_usage ...）
	Name      string  `json:"name"`       // 规则名（CPU_HIGH ...）
	Threshold float64 `json:"threshold"`  // 固定阈值（冷启动/阈值检测）
	P2Mul     float64 `json:"p2_mul"`     // P2 倍率（默认 1.3）
	P1Mul     float64 `json:"p1_mul"`     // P1 倍率（默认 1.8）
	Enabled   bool    `json:"enabled"`    // 是否启用
}

// DefaultRules 默认规则集（与历史阈值保持一致）。
func DefaultRules() []RuleConfig {
	return []RuleConfig{
		{Metric: "cpu_usage", Name: "CPU_HIGH", Threshold: 85, P2Mul: 1.3, P1Mul: 1.8, Enabled: true},
		{Metric: "mem_usage", Name: "MEM_HIGH", Threshold: 88, P2Mul: 1.3, P1Mul: 1.8, Enabled: true},
		{Metric: "txn_latency_ms", Name: "LATENCY_HIGH", Threshold: 800, P2Mul: 1.3, P1Mul: 1.8, Enabled: true},
		{Metric: "error_rate", Name: "ERR_RATE_HIGH", Threshold: 5, P2Mul: 1.3, P1Mul: 1.8, Enabled: true},
	}
}

// RuleManager 持有可变规则集（线程安全），支持读取/更新/持久化。
// 检测循环每次从 Current() 取最新规则集，配置变更即时生效。
type RuleManager struct {
	mu   sync.RWMutex
	rules []RuleConfig
	path  string
}

// NewRuleManager 由初始规则集构造；path 为空时写默认路径。
func NewRuleManager(rules []RuleConfig, path string) *RuleManager {
	if path == "" {
		path = "config/alert_rules.json"
	}
	if rules == nil {
		rules = DefaultRules()
	}
	return &RuleManager{rules: rules, path: path}
}

// LoadOrInit 优先从 path 加载；文件不存在则用默认规则并落盘。
func LoadOrInit(path string) *RuleManager {
	m := NewRuleManager(nil, path)
	if b, err := os.ReadFile(m.path); err == nil {
		var rs []RuleConfig
		if json.Unmarshal(b, &rs) == nil && len(rs) > 0 {
			m.rules = rs
			return m
		}
	}
	_ = m.Save()
	return m
}

// Current 返回当前规则集（线程安全副本）。
func (m *RuleManager) Current() []RuleConfig {
	m.mu.RLock()
	defer m.mu.RUnlock()
	cp := make([]RuleConfig, len(m.rules))
	copy(cp, m.rules)
	return cp
}

// Get 返回当前规则集（供 API）。
func (m *RuleManager) Get() []RuleConfig { return m.Current() }

// Set 整体替换规则集（不落盘）。
func (m *RuleManager) Set(rules []RuleConfig) {
	m.mu.Lock()
	m.rules = rules
	m.mu.Unlock()
}

// Save 持久化到配置路径。
func (m *RuleManager) Save() error {
	m.mu.RLock()
	cp := m.rules
	m.mu.RUnlock()
	b, err := json.MarshalIndent(cp, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(m.path, b, 0o644)
}

// Path 返回持久化路径。
func (m *RuleManager) Path() string { return m.path }

// Match 依据可配置规则集对单条指标点做阈值检测，越界且启用则返回告警（含幂等 ID）。
// 未启用或无匹配规则返回 nil。严重级按 P2/P1 倍率判定（与 RuleSet.Evaluate 语义一致）。
func Match(rules []RuleConfig, mp model.MetricPoint) *model.AlertEvent {
	var hit *RuleConfig
	for i := range rules {
		if rules[i].Metric == mp.Metric && rules[i].Enabled {
			hit = &rules[i]
			break
		}
	}
	if hit == nil {
		return nil
	}
	thr := hit.Threshold
	if mp.Value <= thr {
		return nil
	}
	p2 := hit.P2Mul
	if p2 <= 0 {
		p2 = 1.3
	}
	p1 := hit.P1Mul
	if p1 <= 0 {
		p1 = 1.8
	}
	sev := "P3"
	if mp.Value > thr*p1 {
		sev = "P1"
	} else if mp.Value > thr*p2 {
		sev = "P2"
	}
	msg := fmt.Sprintf("%s %s=%.1f 超过阈值 %.1f", mp.CIID, mp.Metric, mp.Value, thr)
	key := fmt.Sprintf("%s|%s|%s", mp.CIID, hit.Name, mp.TS.Format("2006-01-02T15:04"))
	h := sha256.Sum256([]byte(key))
	return &model.AlertEvent{
		ID:        hex.EncodeToString(h[:]),
		TS:        mp.TS,
		CIID:      mp.CIID,
		DeptID:    mp.DeptID,
		Rule:      hit.Name,
		Severity:  sev,
		Metric:    mp.Metric,
		Value:     mp.Value,
		Threshold: thr,
		Msg:       msg,
		Raw:       true,
	}
}
