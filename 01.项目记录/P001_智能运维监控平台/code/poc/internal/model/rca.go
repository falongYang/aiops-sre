// Package model 二期智能增强相关类型（设计 12.1 RCA / 12.3 动态基线 / 12.2 降噪增强）。
package model

import "time"

// ===== 动态基线（端口 12.3） =====

// BaselineHit 基线越界判定结果。
type BaselineHit struct {
	CIID    string    `json:"ci_id"`
	Metric  string    `json:"metric"`
	TS      time.Time `json:"ts"`
	Value   float64   `json:"value"`
	Upper   float64   `json:"upper"`
	Lower   float64   `json:"lower"`
	Sigma   float64   `json:"sigma"`
	K       float64   `json:"k"` // 当前自适应系数
	HitRate float64   `json:"hit_rate"`
	Breach  bool      `json:"breach"` // true=越过上/下界
}

// ===== 拓扑（端口 12.1.2 收敛规则） =====

// TopoEdge 拓扑边（CALLS / DEPENDS_ON）。
type TopoEdge struct {
	From string `json:"from"`
	To   string `json:"to"`
	Rel  string `json:"rel"` // CALLS | DEPENDS_ON
}

// ===== 变更 / 日志 / 知识库（六类上下文） =====

// ChangeEvent 变更事件（设计 12.1.4 changes）。
type ChangeEvent struct {
	CIID   string    `json:"ci_id"`
	Type   string    `json:"type"` // index_alter / deploy / config ...
	Time   time.Time `json:"time"`
	Detail string    `json:"detail"`
}

// LogEntry 日志片段（设计 12.1.4 logs）。
type LogEntry struct {
	TS    time.Time `json:"ts"`
	CIID  string    `json:"ci_id"`
	Level string    `json:"level"` // ERROR / WARN ...
	Msg   string    `json:"msg"`
}

// KBCase 知识库历史案例（设计 12.1.6 RAG）。
type KBCase struct {
	CaseID      string  `json:"case_id"`
	RootType    string  `json:"root_type"`
	Summary     string  `json:"summary"`
	Similarity  float64 `json:"similarity"`
}

// ===== RCA 六阶段输入输出（端口 12.1.1 / 12.1.4） =====

// ContextBundle 告警档案（六类上下文聚合，设计 12.1.4 输入结构）。
type ContextBundle struct {
	EventUUID    string         `json:"event_uuid"`
	AlertSummary []AlertSummary  `json:"alert_summary"`
	Topology     map[string][]string `json:"topology"` // ci -> 下游ci列表
	Metrics      map[string]MetricSeg `json:"metrics"`
	Logs         []LogEntry      `json:"logs"`
	Changes      []ChangeEvent   `json:"changes"`
	KBCases      []KBCase        `json:"kb_cases"`
	WindowStart  time.Time       `json:"window_start"`
	WindowEnd    time.Time       `json:"window_end"`
}

// AlertSummary 单条告警摘要。
type AlertSummary struct {
	CIID   string  `json:"ci_code"`
	Metric string  `json:"metric"`
	Value  float64 `json:"value"`
	Time   string  `json:"time"`
}

// MetricSeg 指标段趋势（设计 12.1.4 metrics）。
type MetricSeg struct {
	Start string `json:"start"`
	End   string `json:"end"`
	Trend string `json:"trend"`
}

// RootCandidate 单个根因候选（设计 12.1.4 输出 JSON Schema）。
type RootCandidate struct {
	CICode       string   `json:"ci_code"`
	RootType     string   `json:"root_type"` // config_change|resource_exhaustion|dependency_failure|unknown
	Confidence   float64  `json:"confidence"`
	EvidenceRefs []string `json:"evidence_refs"`
	Explain      string   `json:"explain"`
}

// RCAResult RCA 结论（阶段5/6 输出，落库 alert_event.root_cause）。
type RCAResult struct {
	EventUUID       string          `json:"event_uuid"`
	TopCandidates   []RootCandidate `json:"top_candidates"`
	PropagationChain []string       `json:"propagation_chain"`
	Suggestions      []string       `json:"suggestions"`
	KBMatched        string         `json:"kb_matched"` // 命中的知识库 case_id
	Reasoner         string         `json:"reasoner"`   // internal / external-llm
	ElapsedMS        int64          `json:"elapsed_ms"`
	TS               time.Time       `json:"ts"`
}
