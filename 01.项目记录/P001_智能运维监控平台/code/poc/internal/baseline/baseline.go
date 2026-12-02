// Package baseline 端口设计 12.3 指标动态基线（STL 分解 + 自适应 k）。
// 生产中需 90 天历史；本 POC 将"冷启动阈值"放宽到 MinSamples 以便秒级演示，
// 冷启动未满时返回 ColdStart=true，由 detect 降级固定阈值（满足 R5 原则）。
package baseline

import (
	"encoding/json"
	"fmt"
	"math"
	"os"
	"sync"
	"sync/atomic"
	"time"

	"postaiops/poc/internal/model"
)

const (
	minSamples   = 30 // 演示用冷启动阈值（生产=90天量级；POC 秒级演示放宽）
	maxHistory   = 5000
	seasonBuckets = 168 // 7(weekday) × 24(hour)
	alphaEWMA    = 0.05
	initK        = 3.0
)

type sample struct {
	ts  time.Time
	val float64
}

// Estimator 单指标动态基线估计器。
type Estimator struct {
	mu        sync.Mutex
	history   []sample
	ewma      float64 // 趋势项 T
	globalMu  float64 // 全局均值（用于季节项中心化）
	seasonal  [seasonBuckets]float64
	sigma     float64
	k         float64
	consec    int // 连续越界计数（满足 12.3.4 持续2点）
	breachCnt int
	total     int
}

// New 创建估计器。
func New() *Estimator {
	return &Estimator{k: initK}
}

// Update 吸收一个样本（在线学习趋势/季节/残差）。
func (e *Estimator) Update(ts time.Time, val float64) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if len(e.history) == 0 {
		e.ewma = val
	}
	e.ewma = alphaEWMA*val + (1-alphaEWMA)*e.ewma
	e.history = append(e.history, sample{ts, val})
	if len(e.history) > maxHistory {
		e.history = e.history[len(e.history)-maxHistory:]
	}
	e.recalc()
}

// recalc 重算全局均值、季节项、残差σ（持锁调用）。
func (e *Estimator) recalc() {
	n := len(e.history)
	if n < 8 {
		return
	}
	var sum float64
	for _, s := range e.history {
		sum += s.val
	}
	e.globalMu = sum / float64(n)
	// 季节项：按 (weekday,hour) 桶聚合偏差
	bucketSum := [seasonBuckets]float64{}
	bucketCnt := [seasonBuckets]int{}
	for _, s := range e.history {
		b := bucket(s.ts)
		bucketSum[b] += s.val
		bucketCnt[b]++
	}
	for i := 0; i < seasonBuckets; i++ {
		if bucketCnt[i] > 0 {
			e.seasonal[i] = bucketSum[i]/float64(bucketCnt[i]) - e.globalMu
		}
	}
	// 残差σ
	var ss float64
	for _, s := range e.history {
		b := bucket(s.ts)
		res := s.val - (e.ewma + e.seasonal[b])
		ss += res * res
	}
	e.sigma = math.Sqrt(ss / float64(n))
	if e.sigma < 1e-6 {
		e.sigma = 1e-6
	}
}

func bucket(t time.Time) int {
	return int(t.Weekday())*24 + t.Hour()
}

// Eval 评估当前值是否越过基线。返回命中与是否冷启动。
// factor 为日历因子（设计 12.3.3 Step3，生产由 LLM 生成；POC 默认 1.0）。
func (e *Estimator) Eval(ts time.Time, val, factor float64) (*model.BaselineHit, bool) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if len(e.history) < minSamples {
		return nil, true // 冷启动：交由固定阈值
	}
	if factor <= 0 {
		factor = 1.0
	}
	base := e.ewma + e.seasonal[bucket(ts)]
	upper := base*factor + e.k*e.sigma
	lower := base*factor - e.k*e.sigma
	hit := val > upper || val < lower
	e.total++
	if hit {
		e.consec++
	} else {
		e.consec = 0
	}
	// 12.3.4 持续 2 个采样点才认定越界
	confirmed := hit && e.consec >= 2
	if confirmed {
		e.breachCnt++
	}
	// 自适应 k：近窗命中率校准到 95%~99%（12.3.3 Step5）
	rate := float64(e.breachCnt) / float64(e.total)
	if e.total > 200 {
		switch {
		case rate > 0.05: // 误报偏多 → 放宽
			e.k += 0.1
		case rate < 0.01: // 过于迟钝 → 收紧
			e.k -= 0.1
		}
		if e.k < 1.5 {
			e.k = 1.5
		}
		if e.k > 6 {
			e.k = 6
		}
	}
	return &model.BaselineHit{
		CIID:    "",
		TS:      ts,
		Value:   val,
		Upper:   upper,
		Lower:   lower,
		Sigma:   e.sigma,
		K:       e.k,
		HitRate: rate,
		Breach:  confirmed,
	}, false
}

// Manager 多 (ci,metric) 基线管理器。
type Manager struct {
	mu       sync.Mutex
	ests     map[string]*Estimator
	breaches int64 // 累计越界数（原子）
	factor   float64 // 日历因子（可配置灵敏度，默认 1.0；调大→更易越界）
	path     string   // 灵敏度持久化路径
}

// NewManager 创建管理器。
func NewManager() *Manager {
	return &Manager{ests: map[string]*Estimator{}, factor: 1.0, path: "config/baseline.json"}
}

// SetFactor 设置基线灵敏度日历因子（可配置）。
func (m *Manager) SetFactor(f float64) {
	if f <= 0 {
		f = 1.0
	}
	m.mu.Lock()
	m.factor = f
	m.mu.Unlock()
}

// Factor 返回当前基线灵敏度因子。
func (m *Manager) Factor() float64 {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.factor
}

// Path 返回持久化路径。
func (m *Manager) Path() string {
	m.mu.Lock()
	defer m.mu.RUnlock()
	return m.path
}

// SaveConfig 持久化基线灵敏度（重启后仍生效）。
func (m *Manager) SaveConfig() error {
	m.mu.Lock()
	f := m.factor
	m.mu.Unlock()
	b, err := json.Marshal(map[string]float64{"factor": f})
	if err != nil {
		return err
	}
	return os.WriteFile(m.path, b, 0o644)
}

// LoadConfig 从持久化路径加载灵敏度（不存在则用默认 1.0）。
func (m *Manager) LoadConfig() {
	if b, err := os.ReadFile(m.path); err == nil {
		var x struct {
			Factor float64 `json:"factor"`
		}
		if json.Unmarshal(b, &x) == nil && x.Factor > 0 {
			m.SetFactor(x.Factor)
		}
	}
}

// Key 基线键。
func Key(ciID, metric string) string {
	return ciID + "|" + metric
}

// Update 吸收样本。
func (m *Manager) Update(ciID, metric string, ts time.Time, val float64) {
	m.mu.Lock()
	e, ok := m.ests[Key(ciID, metric)]
	if !ok {
		e = New()
		m.ests[Key(ciID, metric)] = e
	}
	m.mu.Unlock()
	e.Update(ts, val)
}

// Eval 评估（传入日历因子，默认 1.0）。
func (m *Manager) Eval(ciID, metric string, ts time.Time, val, factor float64) (*model.BaselineHit, bool) {
	m.mu.Lock()
	e, ok := m.ests[Key(ciID, metric)]
	m.mu.Unlock()
	if !ok {
		return nil, true
	}
	h, cold := e.Eval(ts, val, factor)
	if h != nil {
		h.CIID = ciID
		h.Metric = metric
		if h.Breach {
			atomic.AddInt64(&m.breaches, 1)
		}
	}
	return h, cold
}

// Trained 已训练基线（样本充足的指标数）。
func (m *Manager) Trained() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	n := 0
	for _, e := range m.ests {
		e.mu.Lock()
		if len(e.history) >= minSamples {
			n++
		}
		e.mu.Unlock()
	}
	return n
}

// Breaches 累计越界数。
func (m *Manager) Breaches() int64 {
	return atomic.LoadInt64(&m.breaches)
}

// String 调试用。
func String(h *model.BaselineHit) string {
	return fmt.Sprintf("baseline[%s/%s] val=%.1f upper=%.1f lower=%.1f k=%.2f rate=%.3f breach=%v",
		h.CIID, h.Metric, h.Value, h.Upper, h.Lower, h.K, h.HitRate, h.Breach)
}
