package collector

import (
	"encoding/json"
	"net/http"
	"os"
	"time"
)

// SourceSpec 一个联调源（对应一个开源测试项目 / 业务系统暴露的 HTTP 指标端点）。
// 通过配置即可接入任意 GitHub 开源项目，无需改代码。
type SourceSpec struct {
	ID          string            `json:"id"`           // 源唯一标识
	Name        string            `json:"name"`         // 源名称（展示用）
	Enabled     bool              `json:"enabled"`      // 是否启用
	Format      string            `json:"format"`       // json_array | json_object
	URL         string            `json:"url"`          // 指标端点地址
	IntervalMS  int               `json:"interval_ms"`  // 采集节拍（毫秒）
	TimeoutMS   int               `json:"timeout_ms"`   // 单次拉取超时（毫秒）
	CI          string            `json:"ci"`           // json_object 单 CI 源归属
	Dept        string            `json:"dept"`         // 归属部门
	Units       map[string]string `json:"units"`        // json_object 单位（metric -> unit）
	Headers     map[string]string `json:"headers"`      // 自定义请求头（鉴权/租户）
	Note        string            `json:"note"`         // 备注（如对应哪个 GitHub 开源项目）
}

// SourcesFile sources.json 结构。
type SourcesFile struct {
	Sources []SourceSpec `json:"sources"`
}

// LoadSources 加载联调源配置。
func LoadSources(path string) ([]SourceSpec, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var f SourcesFile
	if err := json.Unmarshal(data, &f); err != nil {
		return nil, err
	}
	return f.Sources, nil
}

// HasEnabled 是否存在已启用的源。
func HasEnabled(specs []SourceSpec) bool {
	for _, s := range specs {
		if s.Enabled {
			return true
		}
	}
	return false
}

// CoveredCIs 返回所有启用源的归属 CI（用于让 sim 跳过这些 CI，避免重复推送）。
func CoveredCIs(specs []SourceSpec) []string {
	var cis []string
	for _, s := range specs {
		if !s.Enabled || s.CI == "" {
			continue
		}
		cis = append(cis, s.CI)
	}
	return cis
}

// AgentFromSpec 由源配置构造采集 Agent（可对接任意开源项目的 HTTP 指标端点）。
func AgentFromSpec(s SourceSpec) *Agent {
	timeout := time.Duration(s.TimeoutMS) * time.Millisecond
	if timeout <= 0 {
		timeout = 5 * time.Second
	}
	client := &http.Client{Timeout: timeout}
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
	iv := time.Duration(s.IntervalMS) * time.Millisecond
	if iv <= 0 {
		iv = 15 * time.Second
	}
	return &Agent{Target: col.Target, Collectors: []Collector{col}, Interval: iv}
}
