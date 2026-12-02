// Package denoise 端口设计 12.6 AlertDenoiseJob（Flink 伪代码）→ Go 可运行实现。
// 四步降噪流水线：去重 → 抑制 → 关联 → 收敛（设计 12.6 图 04）。
package denoise

import (
	"encoding/json"
	"os"
	"sync"
	"time"

	"postaiops/poc/internal/model"
	"postaiops/poc/internal/topology"
)

// Stats 降噪流水线统计（用于大屏收敛率展示）。
type Stats struct {
	mu            sync.Mutex
	Raw           int64            // 进入降噪的原始告警数
	DedupDropped  int64            // 去重丢弃
	SuppressDropped int64          // 抑制丢弃（维护期）
	Incidents     int64            // 收敛后的告警（事件）数
	SuppressedCIs map[string]bool  // 维护期 CI 集合（抑制名单）
}

func (s *Stats) addRaw()          { s.mu.Lock(); s.Raw++; s.mu.Unlock() }
func (s *Stats) addDedup()        { s.mu.Lock(); s.DedupDropped++; s.mu.Unlock() }
func (s *Stats) addSuppress()     { s.mu.Lock(); s.SuppressDropped++; s.mu.Unlock() }
func (s *Stats) addIncident()     { s.mu.Lock(); s.Incidents++; s.mu.Unlock() }

// convergenceRateLocked 收敛率（调用方须已持锁）。收敛率 = (原始 - 收敛后事件) / 原始。设计验收 ≥95%。
func (s *Stats) convergenceRateLocked() float64 {
	if s.Raw == 0 {
		return 0
	}
	return float64(s.Raw-s.Incidents) / float64(s.Raw) * 100
}

// ConvergenceRate 收敛率（对外安全调用）。
func (s *Stats) ConvergenceRate() float64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.convergenceRateLocked()
}

// Snapshot 返回统计快照（单次持锁，避免重入死锁）。
func (s *Stats) Snapshot() (raw, dedup, suppress, inc int64, rate float64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.Raw, s.DedupDropped, s.SuppressDropped, s.Incidents, s.convergenceRateLocked()
}

// Denoiser 有状态降噪处理器。
type Denoiser struct {
	stats  *Stats
	mu     sync.Mutex
	seen   map[string]time.Time // 去重：CI|规则 -> 上次时间（dedupWindow 窗口）
	incMap map[string]*model.Incident
	topo   *topology.Graph // 拓扑（二期：同源抑制）
	dedupWindow time.Duration // 去重窗口（可配置，默认 60s）
	topoSuppress bool          // 同源抑制开关（可配置，默认开）
}

// New 创建降噪器。
func New() *Denoiser {
	return &Denoiser{
		stats:       &Stats{SuppressedCIs: map[string]bool{}},
		seen:        map[string]time.Time{},
		incMap:      map[string]*model.Incident{},
		dedupWindow: 60 * time.Second,
		topoSuppress: true,
	}
}

// SetSuppress 设置维护期抑制名单（设计 12.6 抑制步骤）。
func (d *Denoiser) SetSuppress(ciIDs []string) {
	d.stats.mu.Lock()
	defer d.stats.mu.Unlock()
	for _, c := range ciIDs {
		d.stats.SuppressedCIs[c] = true
	}
}

// AddSuppress 新增单个 CI 到抑制名单（运行期可配置）。
func (d *Denoiser) AddSuppress(ciID string) {
	d.stats.mu.Lock()
	defer d.stats.mu.Unlock()
	d.stats.SuppressedCIs[ciID] = true
}

// RemoveSuppress 从抑制名单移除单个 CI（运行期可配置）。
func (d *Denoiser) RemoveSuppress(ciID string) {
	d.stats.mu.Lock()
	defer d.stats.mu.Unlock()
	delete(d.stats.SuppressedCIs, ciID)
}

// SuppressedList 返回当前抑制名单（去重后的 CI 列表）。
func (d *Denoiser) SuppressedList() []string {
	d.stats.mu.Lock()
	defer d.stats.mu.Unlock()
	out := make([]string, 0, len(d.stats.SuppressedCIs))
	for c := range d.stats.SuppressedCIs {
		out = append(out, c)
	}
	return out
}

// SetDedupWindow 设置去重窗口（秒）。
func (d *Denoiser) SetDedupWindow(sec int) {
	if sec <= 0 {
		sec = 60
	}
	d.mu.Lock()
	d.dedupWindow = time.Duration(sec) * time.Second
	d.mu.Unlock()
}

// DedupWindow 返回去重窗口（秒）。
func (d *Denoiser) DedupWindow() int {
	d.mu.Lock()
	defer d.mu.Unlock()
	return int(d.dedupWindow / time.Second)
}

// SetTopoSuppress 开关同源抑制。
func (d *Denoiser) SetTopoSuppress(on bool) {
	d.mu.Lock()
	d.topoSuppress = on
	d.mu.Unlock()
}

// TopoSuppress 返回同源抑制是否开启。
func (d *Denoiser) TopoSuppress() bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.topoSuppress
}

// SetTopology 注入拓扑图（二期：同源抑制，上游未恢复则抑制下游衍生告警）。
func (d *Denoiser) SetTopology(g *topology.Graph) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.topo = g
}

// Stats 返回降噪统计（供大屏收敛率展示）。
func (d *Denoiser) Stats() *Stats { return d.stats }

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

// Result 单条告警的降噪处理结果。
type Result struct {
	Alert    model.AlertEvent
	Incident *model.Incident
	Stage    string // DEDUP / SUPPRESS / CONVERGE
	Kept     bool
}

// Process 执行四步降噪，返回处理结果与是否保留。
func (d *Denoiser) Process(a model.AlertEvent) Result {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.stats.addRaw()

	// 步骤1 去重：同一 CI+规则 dedupWindow 内重复只保留首条
	key := a.CIID + "|" + a.Rule
	win := d.dedupWindow // Process 已持有 d.mu，直接读取
	if t, ok := d.seen[key]; ok && a.TS.Sub(t) < win {
		d.seen[key] = a.TS
		d.stats.addDedup()
		return Result{Alert: a, Stage: "DEDUP", Kept: false}
	}
	d.seen[key] = a.TS

	// 步骤2 抑制：维护期 CI 的告警直接丢弃
	d.stats.mu.Lock()
	suppressed := d.stats.SuppressedCIs[a.CIID]
	d.stats.mu.Unlock()
	if suppressed {
		d.stats.addSuppress()
		return Result{Alert: a, Stage: "SUPPRESS", Kept: false}
	}

	// 同源抑制（设计 12.2 Step3）：上游未恢复则抑制下游衍生告警（可配置开关）
	topoOn := d.topoSuppress // Process 已持有 d.mu，直接读取
	if topoOn && d.topo != nil {
		for _, up := range d.topo.UpstreamChain(a.CIID, 5) {
			if _, active := d.incMap[up]; active {
				d.stats.addSuppress()
				return Result{Alert: a, Stage: "SUPPRESS", Kept: false}
			}
		}
	}

	// 步骤3 关联：按 CI 归并到同一事件
	inc, ok := d.incMap[a.CIID]
	if !ok {
		inc = &model.Incident{
			ID:       "INC-" + a.CIID + "-" + a.TS.Format("20060102"),
			CIID:     a.CIID,
			DeptID:   a.DeptID,
			Rule:     a.Rule,
			Severity: a.Severity,
			FirstTS:  a.TS,
			LastTS:   a.TS,
			Count:    0,
			Status:   "open",
		}
		d.incMap[a.CIID] = inc
		d.stats.addIncident()
	}
	inc.Count++
	inc.LastTS = a.TS
	if sevRank(a.Severity) > sevRank(inc.Severity) {
		inc.Severity = a.Severity
	}

	// 步骤4 收敛：事件即收敛单元（多条原始告警 → 一个事件）
	return Result{Alert: a, Incident: inc, Stage: "CONVERGE", Kept: true}
}
