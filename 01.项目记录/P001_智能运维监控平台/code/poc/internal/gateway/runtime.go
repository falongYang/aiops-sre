// Package gateway 运行时配置管理（模型网关配置中心后端）。
// 允许在平台运行期通过 HTTP 配置接口切换推理后端（internal / ollama / openai），
// 并实时生效（DynamicReasoner 每次 RCA 调用读取最新配置），无需重启进程。
package gateway

import (
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"sync"
	"time"

	"postaiops/poc/internal/model"
)

// ConfigManager 持有可变的大模型配置，支持运行时读取/更新/持久化。
// 持久化目标为加载时使用的配置文件（ConfigPath）；若来自默认配置（无文件），则写入默认路径。
type ConfigManager struct {
	mu   sync.RWMutex
	cfg  LLMConfig
	path string
}

// NewConfigManager 由初始配置构造管理器。
func NewConfigManager(cfg LLMConfig) *ConfigManager {
	path := cfg.ConfigPath
	if path == "" {
		path = "config/llm.json"
	}
	return &ConfigManager{cfg: cfg, path: path}
}

// Get 读取当前配置（线程安全）。
func (m *ConfigManager) Get() LLMConfig {
	m.mu.RLock()
	defer m.mu.RUnlock()
	return m.cfg
}

// Set 更新内存配置（不落盘）。
func (m *ConfigManager) Set(cfg LLMConfig) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.cfg = cfg
}

// Save 将当前内存配置持久化到配置文件。
func (m *ConfigManager) Save() error {
	m.mu.RLock()
	cfg := m.cfg
	m.mu.RUnlock()
	b, err := json.MarshalIndent(cfg, "", "  ")
	if err != nil {
		return err
	}
	return os.WriteFile(m.path, b, 0o644)
}

// Path 返回持久化文件路径。
func (m *ConfigManager) Path() string {
	m.mu.RLock()
	defer m.mu.RUnlock()
	return m.path
}

// DynamicReasoner 动态推理器：每次 Analyze 依据 ConfigManager 最新配置选择
// Internal 或 ExternalLLM，使配置中心的变更实时生效。
type DynamicReasoner struct {
	cm *ConfigManager
}

// NewDynamic 创建动态推理器。
func NewDynamic(cm *ConfigManager) *DynamicReasoner {
	return &DynamicReasoner{cm: cm}
}

// Name 实现 Reasoner。
func (r *DynamicReasoner) Name() string {
	cfg := r.cm.Get()
	if !cfg.Enabled || cfg.Provider == ProviderInternal {
		return "internal"
	}
	return "external-llm:" + cfg.Provider
}

// Analyze 依据最新配置分派到具体推理器。
func (r *DynamicReasoner) Analyze(b *model.ContextBundle) (*model.RCAResult, error) {
	cfg := r.cm.Get()
	if !cfg.Enabled || cfg.Provider == ProviderInternal {
		return NewInternal().Analyze(b)
	}
	return NewExternal(cfg).Analyze(b)
}

// TestResult 连通性测试结果。
type TestResult struct {
	OK      bool   `json:"ok"`
	Message string `json:"message"`
	Model   string `json:"model"`
}

// ConfigSaveResult 配置保存结果。
type ConfigSaveResult struct {
	OK      bool   `json:"ok"`
	Path    string `json:"path"`
	Message string `json:"message"`
}

// TestConnection 检测指定后端是否可达（不触发完整 RCA）。
//   - internal：恒为可用（零外部依赖）
//   - ollama：GET {base_url}/api/tags
//   - openai：GET {base_url}/models（带 Bearer）
func TestConnection(cfg LLMConfig) TestResult {
	client := &http.Client{Timeout: 6 * time.Second}
	switch {
	case !cfg.Enabled || cfg.Provider == ProviderInternal:
		return TestResult{OK: true, Message: "规则推理（Internal）常驻可用，无需外部连接", Model: "internal"}
	case cfg.Provider == ProviderOllama:
		url := ollamaTagsURL(cfg.BaseURL)
		req, _ := http.NewRequest(http.MethodGet, url, nil)
		resp, err := client.Do(req)
		if err != nil {
			return TestResult{OK: false, Message: fmt.Sprintf("Ollama 不可达：%v", err), Model: cfg.Model}
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return TestResult{OK: false, Message: fmt.Sprintf("Ollama 返回状态 %d", resp.StatusCode), Model: cfg.Model}
		}
		return TestResult{OK: true, Message: "Ollama 已连接，本地模型可用", Model: cfg.Model}
	case cfg.Provider == ProviderOpenAI:
		url := openaiModelsURL(cfg.BaseURL)
		req, _ := http.NewRequest(http.MethodGet, url, nil)
		if cfg.APIKey != "" {
			req.Header.Set("Authorization", "Bearer "+cfg.APIKey)
		}
		resp, err := client.Do(req)
		if err != nil {
			return TestResult{OK: false, Message: fmt.Sprintf("API 不可达：%v", err), Model: cfg.Model}
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return TestResult{OK: false, Message: fmt.Sprintf("API 返回状态 %d（请检查 base_url 与 api_key）", resp.StatusCode), Model: cfg.Model}
		}
		return TestResult{OK: true, Message: "OpenAI 兼容 API 已连接", Model: cfg.Model}
	default:
		return TestResult{OK: false, Message: fmt.Sprintf("未知 provider：%s", cfg.Provider), Model: cfg.Model}
	}
}

func ollamaTagsURL(base string) string {
	base = trimTrailingSlash(base)
	return base + "/api/tags"
}

func openaiModelsURL(base string) string {
	base = trimTrailingSlash(base)
	return base + "/models"
}

func trimTrailingSlash(s string) string {
	for len(s) > 0 && s[len(s)-1] == '/' {
		s = s[:len(s)-1]
	}
	return s
}
