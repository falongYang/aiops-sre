package collector

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"sync"
	"time"

	"postaiops/poc/internal/model"
)

// SourceManager 采集源运行时管理：支持增删改、启停、测试连通，并持久化到 sources.json。
// 每个启用源对应一个采集 Agent（goroutine），可单独起停，无需重启平台。
type SourceManager struct {
	mu      sync.RWMutex
	path    string
	specs   []SourceSpec
	cancels map[string]context.CancelFunc
	metrics chan model.MetricPoint
	stop    <-chan struct{}
	closing bool
}

// NewSourceManager 构造并启动后台监听：stop 关闭时统一退出所有采集 Agent。
func NewSourceManager(path string, metrics chan model.MetricPoint, stop <-chan struct{}) *SourceManager {
	if path == "" {
		path = "config/sources.json"
	}
	m := &SourceManager{
		path:    path,
		cancels: map[string]context.CancelFunc{},
		metrics: metrics,
		stop:    stop,
	}
	go func() {
		<-stop
		m.mu.Lock()
		m.closing = true
		for _, c := range m.cancels {
			c()
		}
		m.mu.Unlock()
	}()
	return m
}

// Path 返回持久化文件路径。
func (m *SourceManager) Path() string { return m.path }

// Save 将当前源列表持久化到配置文件。
func (m *SourceManager) Save() error {
	m.mu.RLock()
	specs := append([]SourceSpec{}, m.specs...)
	m.mu.RUnlock()
	b, err := json.MarshalIndent(SourcesFile{Sources: specs}, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(m.path, b, 0o644)
}

// Load 从文件读取源并启动所有启用源；文件不存在则写默认空配置。
func (m *SourceManager) Load() error {
	if b, err := os.ReadFile(m.path); err == nil {
		var f SourcesFile
		if json.Unmarshal(b, &f) == nil {
			m.mu.Lock()
			m.specs = f.Sources
			m.mu.Unlock()
		}
	} else {
		_ = m.Save()
	}
	m.mu.RLock()
	specs := append([]SourceSpec{}, m.specs...)
	m.mu.RUnlock()
	for _, s := range specs {
		if s.Enabled {
			m.startAgent(s)
		}
	}
	return nil
}

// List 返回当前源列表（副本）。
func (m *SourceManager) List() []SourceSpec {
	m.mu.RLock()
	defer m.mu.RUnlock()
	cp := make([]SourceSpec, len(m.specs))
	copy(cp, m.specs)
	return cp
}

// CoveredCIs 返回所有启用源的归属 CI（供 sim 跳过，避免重复推送）。
func (m *SourceManager) CoveredCIs() []string {
	m.mu.RLock()
	defer m.mu.RUnlock()
	var cis []string
	for _, s := range m.specs {
		if s.Enabled && s.CI != "" {
			cis = append(cis, s.CI)
		}
	}
	return cis
}

// Upsert 新增或更新一个源；enabled 变化时同步起停 Agent，并落盘。
func (m *SourceManager) Upsert(s SourceSpec) error {
	m.mu.Lock()
	idx := -1
	for i, x := range m.specs {
		if x.ID == s.ID {
			idx = i
			break
		}
	}
	if idx >= 0 {
		wasEnabled := m.specs[idx].Enabled
		m.specs[idx] = s
		if wasEnabled && !s.Enabled {
			m.stopAgent(s.ID)
		} else if !wasEnabled && s.Enabled {
			m.startAgent(s)
		} else if s.Enabled {
			// 配置变更：重启 Agent 以应用新 URL/节拍
			m.stopAgent(s.ID)
			m.startAgent(s)
		}
	} else {
		m.specs = append(m.specs, s)
		if s.Enabled {
			m.startAgent(s)
		}
	}
	specs := append([]SourceSpec{}, m.specs...)
	m.mu.Unlock()
	b, err := json.MarshalIndent(SourcesFile{Sources: specs}, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(m.path, b, 0o644)
}

// Remove 删除一个源（停 Agent + 落盘）。
func (m *SourceManager) Remove(id string) error {
	m.mu.Lock()
	out := m.specs[:0]
	for _, x := range m.specs {
		if x.ID != id {
			out = append(out, x)
		}
	}
	m.specs = out
	m.stopAgent(id)
	specs := append([]SourceSpec{}, m.specs...)
	m.mu.Unlock()
	b, err := json.MarshalIndent(SourcesFile{Sources: specs}, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(m.path, b, 0o644)
}

func (m *SourceManager) startAgent(s SourceSpec) {
	if m.closing {
		return
	}
	ctx, cancel := context.WithCancel(context.Background())
	m.cancels[s.ID] = cancel
	agent := AgentFromSpec(s)
	go func() {
		<-m.stop
		cancel()
	}()
	go func() {
		if err := agent.Run(ctx, m.metrics); err != nil && err != context.Canceled {
			// 采集 Agent 退出（多为手动停止或源不可用），静默
			_ = err
		}
	}()
}

func (m *SourceManager) stopAgent(id string) {
	if c, ok := m.cancels[id]; ok {
		c()
		delete(m.cancels, id)
	}
}

// TestResult 连通性测试结果。
type TestResult struct {
	OK      bool     `json:"ok"`
	Message string   `json:"message"`
	Format  string   `json:"format"`
	Sample  []string `json:"sample"` // 抽取到的字段样例
}

// Test 拉取一次源端点并解析，返回连通性与字段样例（不长期运行）。
func Test(s SourceSpec) TestResult {
	timeout := time.Duration(s.TimeoutMS) * time.Millisecond
	if timeout <= 0 {
		timeout = 5 * time.Second
	}
	client := &http.Client{Timeout: timeout}
	req, err := http.NewRequest("GET", s.URL, nil)
	if err != nil {
		return TestResult{OK: false, Message: "URL 非法: " + err.Error()}
	}
	for k, v := range s.Headers {
		req.Header.Set(k, v)
	}
	resp, err := client.Do(req)
	if err != nil {
		return TestResult{OK: false, Message: "连接失败: " + err.Error()}
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return TestResult{OK: false, Message: fmt.Sprintf("HTTP 状态 %d", resp.StatusCode)}
	}
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		return TestResult{OK: false, Message: "读取响应失败: " + err.Error()}
	}
	col := &HTTPPullCollector{
		Target:       Target{CIID: s.CI, DeptID: s.Dept, Host: s.URL},
		URL:          s.URL,
		Client:       client,
		Format:       Format(s.Format),
		CIOverride:   s.CI,
		DeptOverride: s.Dept,
		Units:        s.Units,
		Headers:      s.Headers,
	}
	pts, err := col.Parse(body)
	if err != nil {
		return TestResult{OK: false, Message: "解析失败: " + err.Error() + "（请检查 format 与字段映射）"}
	}
	if len(pts) == 0 {
		return TestResult{OK: false, Message: "解析成功但未抽取到指标点（请检查字段映射）"}
	}
	sample := make([]string, 0, 6)
	for i, p := range pts {
		if i >= 6 {
			break
		}
		sample = append(sample, fmt.Sprintf("%s/%s=%.1f%s", p.CIID, p.Metric, p.Value, p.Unit))
	}
	return TestResult{OK: true, Message: fmt.Sprintf("连通成功，抽取 %d 条指标", len(pts)), Format: s.Format, Sample: sample}
}
