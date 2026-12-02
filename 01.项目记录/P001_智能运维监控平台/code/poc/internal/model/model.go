// Package model 定义受限 POC 的统一数据协议（设计文档 8.2 采集 JSON 协议 / 第 12 章告警模型）。
// 生产路径见 code/flink-jobs 与 code/sql/V1__core_schema.sql。
package model

import "time"

// Department 部门（对应设计 SYS-02 数据隔离的部门维度；POC 模拟 5 部门）。
type Department struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

// BusinessSystem 业务系统 / 配置项 CI（设计 7.2 CMDB）。
type BusinessSystem struct {
	ID     string `json:"id"`
	Name   string `json:"name"`
	DeptID string `json:"dept_id"`
	Kind   string `json:"kind"` // mysql / host / app / mq ...
}

// MetricPoint 统一指标采集协议（设计 8.2）。
type MetricPoint struct {
	TS     time.Time `json:"ts"`
	CIID   string    `json:"ci_id"`
	DeptID string    `json:"dept_id"`
	Metric string    `json:"metric"` // cpu_usage / mem_usage / txn_latency_ms / error_rate / qps
	Value  float64   `json:"value"`
	Unit   string    `json:"unit"`
}

// AlertEvent 告警事件（设计 12.5/12.6）。ID 为去重幂等键（sha256）。
type AlertEvent struct {
	ID        string    `json:"id"`
	TS        time.Time `json:"ts"`
	CIID      string    `json:"ci_id"`
	DeptID    string    `json:"dept_id"`
	Rule      string    `json:"rule"`     // CPU_HIGH / MEM_HIGH / LATENCY_HIGH / ERR_RATE_HIGH
	Severity  string    `json:"severity"` // P1 / P2 / P3
	Metric    string    `json:"metric"`
	Value     float64   `json:"value"`
	Threshold float64   `json:"threshold"`
	Msg       string    `json:"msg"`
	Raw       bool      `json:"raw"` // true=降噪前
}

// Incident 关联收敛后的告警（设计 12.6 关联/收敛步骤）。
type Incident struct {
	ID       string    `json:"id"`
	CIID     string    `json:"ci_id"`
	DeptID   string    `json:"dept_id"`
	Rule     string    `json:"rule"`
	Severity string    `json:"severity"`
	FirstTS  time.Time `json:"first_ts"`
	LastTS   time.Time `json:"last_ts"`
	Count    int       `json:"count"`
	Status   string    `json:"status"` // open / resolved
}
