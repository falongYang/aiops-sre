// Package storage 定义数据平台 Gold 业务就绪层的数据访问骨架。
//
// 设计对应（详细设计 v1.0）：
//   - 第 5 节 Medallion：Gold 层承载“业务就绪/聚合”，示例为“告警 TOP10、部门健康度”。
//   - 第 9.3 节数据模型：Gold 表 alert_top10 / dept_health 的口径固化。
//   - 第 8.2 节 指标/语义层：本包即语义层“口径中心”的只读查询落地。
//
// 当前为自包含离线脚手架：使用内存静态数据占位，结构与真实 Iceberg Gold 表一致；
// 后续可替换 NewMemoryRepository 为 NewIcebergRepository（对接 code/storage 的 Gold 表），
// Service 层通过 Repository 接口解耦，无需改动业务代码。
package storage

import (
	"sort"
	"sync"
	"time"
)

// AlertTopItem 对应 Gold 表 alert_top10 的一行：某系统/维度的告警计数。
// 口径（DDL 由 E010/E004 在完整 code/ 交付）：
//
//	CREATE TABLE gold.alert_top10 (
//	  dimension   STRING,   -- 维度，如 system / dept
//	  name       STRING,   -- 维度取值，如 SYS-A
//	  alert_count BIGINT,  -- 告警数量
//	  stat_period STRING,  -- 统计周期，如 2026-10
//	  updated_at  TIMESTAMP
//	) USING iceberg;
type AlertTopItem struct {
	Dimension  string `json:"dimension"`
	Name       string `json:"name"`
	AlertCount int64  `json:"value"`
	StatPeriod string `json:"period"`
	UpdatedAt  string `json:"updated_at"`
}

// DeptHealth 对应 Gold 表 dept_health：部门级健康度（0-100，越高越健康）。
// 口径参考详细设计 7.1 节五维健康分（计算/存储/研发/质量/安全）。
type DeptHealth struct {
	Dept       string  `json:"dept"`
	Score      float64 `json:"score"`
	AlertCount int64   `json:"alert_count"`
	HealthyPct float64 `json:"healthy_pct"` // 健康指标占比 %
	StatPeriod string  `json:"period"`
}

// Repository 是 Gold 层查询接口；Service 仅依赖该接口，便于替换为真实存储。
type Repository interface {
	// AlertTop10 返回指定维度、周期的告警 TOP N（按告警数降序）。
	AlertTop10(dimension, period string, topN int) ([]AlertTopItem, error)
	// DeptHealthList 返回指定周期的部门健康度列表。
	DeptHealthList(period string) ([]DeptHealth, error)
	// Now 返回数据新鲜度参考时间（用于可观测“新鲜度”指标）。
	Now() time.Time
	// Source 返回数据源标识，供 API 响应与可观测区分桩/实时/生产。
	Source() string
}

// memoryRepo 是自包含内存实现，内置与智能运维场景一致的静态示例数据：
// 65 套系统接入、6,157 项指标、告警数量 TOP10 监控（详细设计 8 / 11 节）。
type memoryRepo struct {
	mu        sync.RWMutex
	alerts    []AlertTopItem
	depts     []DeptHealth
	refreshed time.Time
}

// NewMemoryRepository 构造内存版 Gold 仓储（离线脚手架用）。
func NewMemoryRepository() Repository {
	now := time.Now().UTC().Truncate(time.Second)
	repo := &memoryRepo{refreshed: now}
	repo.seed()
	return repo
}

func (r *memoryRepo) seed() {
	// 告警 TOP10（dimension=system），与详细设计 9.2 示例口径一致。
	alerts := []struct {
		sys string
		c   int64
	}{
		{"SYS-A", 1280}, {"SYS-F", 1056}, {"SYS-C", 932}, {"SYS-B", 870},
		{"SYS-H", 744}, {"SYS-D", 690}, {"SYS-G", 612}, {"SYS-E", 538},
		{"SYS-J", 477}, {"SYS-I", 421},
	}
	period := "2026-10"
	items := make([]AlertTopItem, 0, len(alerts))
	for _, a := range alerts {
		items = append(items, AlertTopItem{
			Dimension:  "system",
			Name:       a.sys,
			AlertCount: a.c,
			StatPeriod: period,
			UpdatedAt:  nowStr(r.refreshed),
		})
	}
	r.alerts = items

	// 部门健康度（5 个部门），对应大屏“部门健康度”卡片。
	depts := []DeptHealth{
		{Dept: "运行中心", Score: 92.5, AlertCount: 1280, HealthyPct: 95.2, StatPeriod: period},
		{Dept: "网络部", Score: 88.0, AlertCount: 1056, HealthyPct: 91.8, StatPeriod: period},
		{Dept: "财务部", Score: 81.3, AlertCount: 932, HealthyPct: 86.4, StatPeriod: period},
		{Dept: "综管部", Score: 76.7, AlertCount: 870, HealthyPct: 82.1, StatPeriod: period},
		{Dept: "研发中心", Score: 69.4, AlertCount: 744, HealthyPct: 78.0, StatPeriod: period},
	}
	r.depts = depts
}

func nowStr(t time.Time) string { return t.Format(time.RFC3339) }

func (r *memoryRepo) AlertTop10(dimension, period string, topN int) ([]AlertTopItem, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	// 过滤维度；当前数据 dimension 均为 system，非匹配维度返回空。
	pool := make([]AlertTopItem, 0, len(r.alerts))
	for _, it := range r.alerts {
		if dimension == "" || it.Dimension == dimension {
			pool = append(pool, it)
		}
	}
	sort.SliceStable(pool, func(i, j int) bool { return pool[i].AlertCount > pool[j].AlertCount })
	if topN <= 0 || topN > len(pool) {
		topN = len(pool)
	}
	return pool[:topN], nil
}

func (r *memoryRepo) DeptHealthList(period string) ([]DeptHealth, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	out := make([]DeptHealth, len(r.depts))
	copy(out, r.depts)
	return out, nil
}

func (r *memoryRepo) Now() time.Time {
	r.mu.RLock()
	defer r.mu.RUnlock()
	return r.refreshed
}

func (r *memoryRepo) Source() string { return "gold(memory-stub)" }
