// Package store 受限 POC 存储层（进程内；生产路径为 SQLite/MySQL，DDL 见 code/sql/V1__core_schema.sql）。
// 提供：CI/部门注册、指标落库、告警/事件落库、TOP10、部门维度、健康度评分（设计 12.7）。
package store

import (
	"sort"
	"sync"
	"time"

	"postaiops/poc/internal/model"
)

// TopEntry 告警 TOP10 业务系统条目。
type TopEntry struct {
	CIID     string  `json:"ci_id"`
	Name     string  `json:"name"`
	DeptID   string  `json:"dept_id"`
	DeptName string  `json:"dept_name"`
	Count    int     `json:"count"`
	MaxSev   string  `json:"max_severity"`
}

// DeptStat 部门维度统计 + 健康度。
type DeptStat struct {
	DeptID    string  `json:"dept_id"`
	DeptName  string  `json:"dept_name"`
	Alerts    int     `json:"alerts"`
	Incidents int     `json:"incidents"`
	P1        int     `json:"p1"`
	Health    float64 `json:"health"` // 0~100
}

// Store 进程内存储（POC）。
type Store struct {
	mu        sync.RWMutex
	depts     map[string]model.Department
	cis       map[string]model.BusinessSystem
	alerts    []model.AlertEvent
	incidents []model.Incident
	metrics   []model.MetricPoint
	alertCnt  map[string]int    // ciID -> 告警数
	alertSev  map[string]string // ciID -> 最高严重级
	deptAlert map[string]int    // deptID -> 告警数
	deptInc   map[string]int    // deptID -> 事件数
	deptP1    map[string]int    // deptID -> P1 数
}

// New 创建存储。
func New() *Store {
	return &Store{
		depts:     map[string]model.Department{},
		cis:       map[string]model.BusinessSystem{},
		alertCnt:  map[string]int{},
		alertSev:  map[string]string{},
		deptAlert: map[string]int{},
		deptInc:   map[string]int{},
		deptP1:    map[string]int{},
	}
}

// AddDept 注册部门。
func (s *Store) AddDept(d model.Department) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.depts[d.ID] = d
}

// AddCI 注册业务系统。
func (s *Store) AddCI(c model.BusinessSystem) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.cis[c.ID] = c
}

// AddMetric 落库指标（仅保留最近 5000 条用于演示）。
func (s *Store) AddMetric(mp model.MetricPoint) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.metrics = append(s.metrics, mp)
	if len(s.metrics) > 5000 {
		s.metrics = s.metrics[len(s.metrics)-5000:]
	}
}

// AddAlert 落库收敛后保留的告警。
func (s *Store) AddAlert(a model.AlertEvent) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.alerts = append(s.alerts, a)
	s.alertCnt[a.CIID]++
	if s.alertSev[a.CIID] == "" || sevRank(a.Severity) > sevRank(s.alertSev[a.CIID]) {
		s.alertSev[a.CIID] = a.Severity
	}
	s.deptAlert[a.DeptID]++
	if a.Severity == "P1" {
		s.deptP1[a.DeptID]++
	}
}

// AddIncident 落库收敛后的事件。
func (s *Store) AddIncident(inc model.Incident) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.incidents = append(s.incidents, inc)
	s.deptInc[inc.DeptID]++
}

func sevRank(s string) int {
	switch s {
	case "P1":
		return 3
	case "P2":
		return 2
	default:
		return 1
	}
}

// Top10ByCI 告警数 TOP10 业务系统。
func (s *Store) Top10ByCI(limit int) []TopEntry {
	s.mu.RLock()
	type kv struct {
		id string
		c  int
	}
	ks := make([]kv, 0, len(s.alertCnt))
	for id, c := range s.alertCnt {
		ks = append(ks, kv{id, c})
	}
	s.mu.RUnlock()
	sort.Slice(ks, func(i, j int) bool { return ks[i].c > ks[j].c })
	if limit > len(ks) {
		limit = len(ks)
	}
	out := make([]TopEntry, 0, limit)
	for _, k := range ks[:limit] {
		s.mu.RLock()
		ci := s.cis[k.id]
		dn := s.depts[ci.DeptID].Name
		sev := s.alertSev[k.id]
		s.mu.RUnlock()
		out = append(out, TopEntry{CIID: k.id, Name: ci.Name, DeptID: ci.DeptID, DeptName: dn, Count: k.c, MaxSev: sev})
	}
	return out
}

// ByDept 部门维度统计 + 健康度（设计 12.7：基础 100，按事件/P1 扣分）。
func (s *Store) ByDept() []DeptStat {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]DeptStat, 0, len(s.depts))
	for id, d := range s.depts {
		inc := s.deptInc[id]
		p1 := s.deptP1[id]
		health := 100.0 - float64(inc)*4 - float64(p1)*8
		if health < 0 {
			health = 0
		}
		out = append(out, DeptStat{
			DeptID:    id,
			DeptName:  d.Name,
			Alerts:    s.deptAlert[id],
			Incidents: inc,
			P1:        p1,
			Health:    health,
		})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Health < out[j].Health })
	return out
}

// RecentAlerts 最近 N 条保留告警。
func (s *Store) RecentAlerts(n int) []model.AlertEvent {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if n > len(s.alerts) {
		n = len(s.alerts)
	}
	out := make([]model.AlertEvent, n)
	copy(out, s.alerts[len(s.alerts)-n:])
	return out
}

// RecentIncidents 最近 N 条事件。
func (s *Store) RecentIncidents(n int) []model.Incident {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if n > len(s.incidents) {
		n = len(s.incidents)
	}
	out := make([]model.Incident, n)
	copy(out, s.incidents[len(s.incidents)-n:])
	return out
}

// CICount / DeptCount 规模统计。
func (s *Store) Counts() (ci, dept int) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return len(s.cis), len(s.depts)
}

// AlertsSince 返回 since 之后的全部保留告警（供 RCA 阶段1 窗口聚合）。
func (s *Store) AlertsSince(since time.Time) []model.AlertEvent {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]model.AlertEvent, 0, len(s.alerts))
	for _, a := range s.alerts {
		if a.TS.After(since) {
			out = append(out, a)
		}
	}
	return out
}

// CIName 返回 CI 名称（未知返回 ID）。
func (s *Store) CIName(id string) string {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if ci, ok := s.cis[id]; ok {
		return ci.Name
	}
	return id
}

// CIList 返回全部已注册业务系统（供采集/告警模块下拉与映射）。
func (s *Store) CIList() []model.BusinessSystem {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]model.BusinessSystem, 0, len(s.cis))
	for _, c := range s.cis {
		out = append(out, c)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out
}

// DeptList 返回全部部门。
func (s *Store) DeptList() []model.Department {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]model.Department, 0, len(s.depts))
	for _, d := range s.depts {
		out = append(out, d)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out
}

// MetricRow 指标目录单行（按 ci+metric 聚合最新值）。
type MetricRow struct {
	CIID   string  `json:"ci_id"`
	Name   string  `json:"name"`
	DeptID string  `json:"dept_id"`
	Metric string  `json:"metric"`
	Unit   string  `json:"unit"`
	Value  float64 `json:"value"`
	TS     string  `json:"ts"`
	Count  int     `json:"count"`
}

// MetricCatalog 指标目录：按 (ci,metric) 聚合最近样本的最新值、单位、计数。
func (s *Store) MetricCatalog() []MetricRow {
	s.mu.RLock()
	defer s.mu.RUnlock()
	type agg struct {
		row  MetricRow
		idx  int
		last time.Time
	}
	m := map[string]*agg{}
	order := []string{}
	for _, mp := range s.metrics {
		key := mp.CIID + "|" + mp.Metric
		a, ok := m[key]
		if !ok {
			a = &agg{row: MetricRow{CIID: mp.CIID, Name: s.cis[mp.CIID].Name, DeptID: mp.DeptID, Metric: mp.Metric, Unit: mp.Unit}}
			m[key] = a
			order = append(order, key)
		}
		a.row.Count++
		if mp.TS.After(a.last) {
			a.last = mp.TS
			a.row.Value = mp.Value
			a.row.TS = mp.TS.Format("2006-01-02 15:04:05")
		}
	}
	out := make([]MetricRow, 0, len(order))
	for _, k := range order {
		out = append(out, m[k].row)
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].CIID != out[j].CIID {
			return out[i].CIID < out[j].CIID
		}
		return out[i].Metric < out[j].Metric
	})
	return out
}

// ===== RCA 结论存储（二期，设计 12.1.6 落库 alert_event.root_cause） =====

// rcaResults 最近 RCA 结论（线程安全）。
var rcaResults []model.RCAResult
var rcaMu sync.Mutex

// AddRCA 落库一条 RCA 结论（保留最近 50 条）。
func (s *Store) AddRCA(r *model.RCAResult) {
	rcaMu.Lock()
	defer rcaMu.Unlock()
	rcaResults = append(rcaResults, *r)
	if len(rcaResults) > 50 {
		rcaResults = rcaResults[len(rcaResults)-50:]
	}
}

// RecentRCA 最近 N 条 RCA 结论。
func (s *Store) RecentRCA(n int) []model.RCAResult {
	rcaMu.Lock()
	defer rcaMu.Unlock()
	if n > len(rcaResults) {
		n = len(rcaResults)
	}
	out := make([]model.RCAResult, n)
	copy(out, rcaResults[len(rcaResults)-n:])
	return out
}
