package storage

import (
	"encoding/json"
	"fmt"
	"os"
	"sort"
	"sync"
	"time"
)

// -----------------------------------------------------------------------------
// 文件型 Gold 仓储（WP-03 实时通道 → Gold 的层间集成契约落地）
//
// 设计对应（详细设计 v1.0）：
//   - 第 5 节 Medallion：实时通道将秒级告警聚合写入 Gold(alert_top10)。
//   - 第 8.2/9.3 节 指标/语义层：Service 经 Repository 接口读取 Gold，口径固化。
//   - code/INTEGRATION.md：定义 Gold JSON 与 API 信封的统一契约。
//
// 本实现从实时通道产出的 gold_alert_top10.json 加载告警 TOP10，
// 实现同一 Repository 接口，Service 业务代码零改动即可切换数据源。
// -----------------------------------------------------------------------------

// realtimeGoldFile 是实时通道（WP-03）/ 批处理（平台编排器）产出的 Gold 聚合 JSON 结构，
// 对应文件 code/realtime/gold_alert_top10.json 或 code/.runtime/gold/alert_top10.json。
// 顶层可选携带 dept_health，使大屏“部门健康度”与 TOP10 同源（同一份 65 套系统数据派生）。
type realtimeGoldFile struct {
	Latest struct {
		WindowStart   float64 `json:"window_start"`
		WindowSeconds float64 `json:"window_seconds"`
		BySystem      map[string]struct {
			Count    int64          `json:"count"`
			Severity map[string]int `json:"severity"`
		} `json:"by_system"`
	} `json:"latest"`
	// DeptHealth 可选：批处理编排器按“系统→部门”聚合派生；缺失时回退种子（演示）。
	DeptHealth []deptHealthItem `json:"dept_health"`
	History    []json.RawMessage `json:"history"`
	Alerts     []json.RawMessage `json:"alerts"`
}

// deptHealthItem 对应 Gold 表 dept_health 的一行（大屏“部门健康度”卡片）。
type deptHealthItem struct {
	Dept       string  `json:"dept"`
	Score      float64 `json:"score"`
	AlertCount int64   `json:"alert_count"`
	HealthyPct float64 `json:"healthy_pct"`
	StatPeriod string  `json:"period"`
}

// fileRepo 从实时通道产出的 Gold JSON 文件加载告警 TOP10，实现 Repository 接口。
// 部门健康度在文件未携带时使用内置种子（演示用），生产由 Gold.dept_health 表提供。
type fileRepo struct {
	mu        sync.RWMutex
	path      string
	period    string
	alerts    []AlertTopItem
	depts     []DeptHealth
	refreshed time.Time
}

// NewFileRepository 从实时 Gold JSON 文件构建仓储；文件缺失/解析失败返回 error。
func NewFileRepository(path, period string) (Repository, error) {
	r := &fileRepo{path: path, period: period}
	if err := r.reload(); err != nil {
		return nil, err
	}
	return r, nil
}

// reload 重新读取并解析 Gold JSON，刷新内存视图（供热更新扩展）。
func (r *fileRepo) reload() error {
	raw, err := os.ReadFile(r.path)
	if err != nil {
		return fmt.Errorf("读取实时 Gold 文件失败 %s: %w", r.path, err)
	}
	var g realtimeGoldFile
	if err := json.Unmarshal(raw, &g); err != nil {
		return fmt.Errorf("解析实时 Gold JSON 失败 %s: %w", r.path, err)
	}
	items := make([]AlertTopItem, 0, len(g.Latest.BySystem))
	for sys, v := range g.Latest.BySystem {
		items = append(items, AlertTopItem{
			Dimension:  "system",
			Name:       sys,
			AlertCount: v.Count,
			StatPeriod: r.period,
		})
	}
	sort.SliceStable(items, func(i, j int) bool { return items[i].AlertCount > items[j].AlertCount })
	r.alerts = items

	// 部门健康度：优先使用文件派生（与 TOP10 同源）；缺失时回退种子（演示）。
	if len(g.DeptHealth) > 0 {
		depts := make([]DeptHealth, 0, len(g.DeptHealth))
		for _, d := range g.DeptHealth {
			depts = append(depts, DeptHealth{
				Dept:       d.Dept,
				Score:      d.Score,
				AlertCount: d.AlertCount,
				HealthyPct: d.HealthyPct,
				StatPeriod: orDefaultStr(d.StatPeriod, r.period),
			})
		}
		r.depts = depts
	} else {
		r.depts = seedDeptHealth(r.period)
	}

	if fi, err := os.Stat(r.path); err == nil {
		r.refreshed = fi.ModTime().UTC()
	} else {
		r.refreshed = time.Now().UTC()
	}
	return nil
}

func (r *fileRepo) AlertTop10(dimension, period string, topN int) ([]AlertTopItem, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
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
	if topN < 0 {
		topN = 0
	}
	return pool[:topN], nil
}

func (r *fileRepo) DeptHealthList(period string) ([]DeptHealth, error) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	out := make([]DeptHealth, len(r.depts))
	copy(out, r.depts)
	return out, nil
}

func (r *fileRepo) Now() time.Time {
	r.mu.RLock()
	defer r.mu.RUnlock()
	return r.refreshed
}

// Source 标识为实时文件源，供 API/可观测区分数据源。
func (r *fileRepo) Source() string { return "gold(file:" + r.path + ")" }

// orDefaultStr 返回 v 或默认 def。
func orDefaultStr(v, def string) string {
	if v == "" {
		return def
	}
	return v
}

// seedDeptHealth 内置部门健康度种子（演示用；生产由 Gold.dept_health 表提供）。
func seedDeptHealth(period string) []DeptHealth {
	return []DeptHealth{
		{Dept: "运行中心", Score: 92.5, AlertCount: 1280, HealthyPct: 95.2, StatPeriod: period},
		{Dept: "网络部", Score: 88.0, AlertCount: 1056, HealthyPct: 91.8, StatPeriod: period},
		{Dept: "财务部", Score: 81.3, AlertCount: 932, HealthyPct: 86.4, StatPeriod: period},
		{Dept: "综管部", Score: 76.7, AlertCount: 870, HealthyPct: 82.1, StatPeriod: period},
		{Dept: "研发中心", Score: 69.4, AlertCount: 744, HealthyPct: 78.0, StatPeriod: period},
	}
}
