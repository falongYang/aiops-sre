// Package gateway 之配置模块：大模型网关可对接配置（R2 决策落地）。
// 支持两类后端：
//   - ollama ：本机本地模型（本地已装 qwen / deepseek 等，默认 http://localhost:11434）
//   - openai ：云端或兼容 OpenAI 协议 API（如 Azure OpenAI / 通义/DeepSeek 开放接口）
// 配置来源：配置文件（默认 ./config/llm.json，可用 RCA_LLM_CONFIG 指定）＋ 环境变量覆盖。
package gateway

import (
	"encoding/json"
	"os"
	"strconv"
	"time"
)

// 后端类型（provider）。
const (
	ProviderInternal = "internal" // 规则推理（零外部依赖）
	ProviderOllama   = "ollama"   // 本机 Ollama 本地模型
	ProviderOpenAI   = "openai"   // 云端 / OpenAI 兼容 API
)

// LLMConfig 模型网关配置（可对接配置功能）。
type LLMConfig struct {
	Provider       string  `json:"provider"`        // internal | ollama | openai
	Enabled        bool    `json:"enabled"`         // 是否启用外部大模型（false=走 Internal 规则推理）
	BaseURL        string  `json:"base_url"`        // Ollama: http://localhost:11434；OpenAI: https://api.openai.com/v1 或自有网关
	Model          string  `json:"model"`           // ollama: qwen2.5:7b / deepseek-r1:7b 等；openai: gpt-4o 等
	APIKey         string  `json:"api_key"`         // OpenAI 类需填；Ollama 本地一般留空
	TimeoutSeconds int     `json:"timeout_seconds"` // 单次调用超时
	Temperature    float64 `json:"temperature"`
	MaxTokens      int     `json:"max_tokens"`
	SystemPrompt   string  `json:"system_prompt"`
	ConfigPath     string  // 实际加载的配置文件路径（仅日志用）
}

// DefaultLLMConfig 默认配置：本机 Ollama + qwen2.5（本地已装 qwen/deepseek 等，按需改 model）。
func DefaultLLMConfig() LLMConfig {
	return LLMConfig{
		Provider:       ProviderOllama,
		Enabled:        true,
		BaseURL:        "http://localhost:11434",
		Model:          "qwen2.5:7b",
		APIKey:         "",
		TimeoutSeconds: 30,
		Temperature:    0.2,
		MaxTokens:      1024,
		SystemPrompt:   defaultSystemPrompt,
	}
}

const defaultSystemPrompt = `你是智能运维监控平台的根因分析助手。基于给定的告警档案（告警摘要、拓扑依赖、变更、日志、指标趋势、知识库），推断最可能的 Top3 根因、故障传播链与处置建议。严格依据档案事实，不要编造档案之外的内容；按要求的 JSON 结构输出。`

// LoadLLMConfig 加载配置：先读配置文件（RCA_LLM_CONFIG 指定，默认 ./config/llm.json 若存在），
// 再依次被环境变量覆盖。文件不存在时使用默认配置（本机 Ollama）。
func LoadLLMConfig() LLMConfig {
	cfg := DefaultLLMConfig()
	path := os.Getenv("RCA_LLM_CONFIG")
	if path == "" {
		if _, err := os.Stat("config/llm.json"); err == nil {
			path = "config/llm.json"
		}
	}
	if path != "" {
		if b, err := os.ReadFile(path); err == nil {
			// json.Unmarshal 仅覆盖文件中出现的字段，其余保留默认值
			if json.Unmarshal(b, &cfg) == nil {
				cfg.ConfigPath = path
			}
		}
	}
	applyEnv(&cfg)
	return cfg
}

// applyEnv 环境变量覆盖（兼容旧 RCA_LLM_ENDPOINT/KEY/MODEL，并新增细分项）。
func applyEnv(cfg *LLMConfig) {
	if v := os.Getenv("RCA_LLM_PROVIDER"); v != "" {
		cfg.Provider = v
	}
	if v := os.Getenv("RCA_LLM_ENABLED"); v != "" {
		if b, err := strconv.ParseBool(v); err == nil {
			cfg.Enabled = b
		}
	}
	if v := os.Getenv("RCA_LLM_BASE_URL"); v != "" {
		cfg.BaseURL = v
	} else if v := os.Getenv("RCA_LLM_ENDPOINT"); v != "" {
		cfg.BaseURL = v
	}
	if v := os.Getenv("RCA_LLM_MODEL"); v != "" {
		cfg.Model = v
	}
	if v := os.Getenv("RCA_LLM_API_KEY"); v != "" {
		cfg.APIKey = v
	} else if v := os.Getenv("RCA_LLM_KEY"); v != "" {
		cfg.APIKey = v
	}
	if v := os.Getenv("RCA_LLM_TIMEOUT"); v != "" {
		if n, err := strconv.Atoi(v); err == nil {
			cfg.TimeoutSeconds = n
		}
	}
}

// NewReasoner 依据配置选择推理器：未启用或 internal → 规则推理；否则 → 外部大模型（可降级）。
func NewReasoner(cfg LLMConfig) Reasoner {
	if !cfg.Enabled || cfg.Provider == ProviderInternal {
		return NewInternal()
	}
	return NewExternal(cfg)
}

// Timeout 返回调用超时时长。
func (c LLMConfig) Timeout() time.Duration {
	if c.TimeoutSeconds <= 0 {
		return 30 * time.Second
	}
	return time.Duration(c.TimeoutSeconds) * time.Second
}
