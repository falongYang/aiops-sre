package gateway

import (
	"os"
	"strings"
	"testing"

	"postaiops/poc/internal/model"
)

func TestLoadLLMConfigDefaults(t *testing.T) {
	os.Unsetenv("RCA_LLM_PROVIDER")
	os.Unsetenv("RCA_LLM_CONFIG")
	cfg := LoadLLMConfig()
	if cfg.Provider != ProviderOllama {
		t.Errorf("default provider = %s, want ollama", cfg.Provider)
	}
	if cfg.BaseURL != "http://localhost:11434" {
		t.Errorf("default base_url = %s", cfg.BaseURL)
	}
	if cfg.Model != "qwen2.5:7b" {
		t.Errorf("default model = %s", cfg.Model)
	}
}

func TestLoadLLMConfigEnvOverride(t *testing.T) {
	os.Setenv("RCA_LLM_PROVIDER", "openai")
	os.Setenv("RCA_LLM_MODEL", "gpt-4o")
	os.Setenv("RCA_LLM_BASE_URL", "https://api.example.com/v1")
	defer os.Unsetenv("RCA_LLM_PROVIDER")
	defer os.Unsetenv("RCA_LLM_MODEL")
	defer os.Unsetenv("RCA_LLM_BASE_URL")
	cfg := LoadLLMConfig()
	if cfg.Provider != "openai" || cfg.Model != "gpt-4o" || cfg.BaseURL != "https://api.example.com/v1" {
		t.Errorf("env override failed: %+v", cfg)
	}
}

func TestNewReasonerInternalWhenDisabled(t *testing.T) {
	cfg := DefaultLLMConfig()
	cfg.Enabled = false
	if got := NewReasoner(cfg).Name(); got != "internal" {
		t.Errorf("expected internal, got %s", got)
	}
}

func TestExternalFallbackWhenUnreachable(t *testing.T) {
	cfg := DefaultLLMConfig()
	cfg.Provider = ProviderOllama
	cfg.BaseURL = "http://127.0.0.1:1" // 必然连接失败（端口未监听）
	cfg.TimeoutSeconds = 2
	r := NewExternal(cfg)
	b := &model.ContextBundle{
		EventUUID:    "AE-TEST",
		AlertSummary: []model.AlertSummary{{CIID: "D04-SYS1"}},
	}
	res, err := r.Analyze(b)
	if err != nil {
		t.Fatalf("fallback 不应报错: %v", err)
	}
	if !strings.Contains(res.Reasoner, "fallback") {
		t.Errorf("期望降级标记，实际 reasoner=%s", res.Reasoner)
	}
	if len(res.TopCandidates) == 0 {
		t.Errorf("降级应仍产出根因候选")
	}
}

func TestBuildPromptContainsContext(t *testing.T) {
	b := &model.ContextBundle{
		EventUUID:    "AE-T1",
		AlertSummary: []model.AlertSummary{{CIID: "D04-SYS1", Metric: "error_rate", Value: 18, Time: "08:00"}},
		Changes:      []model.ChangeEvent{{CIID: "D04-SYS1", Type: "index_alter", Detail: "auth_token 索引变更"}},
	}
	p := buildPrompt(b, defaultSystemPrompt)
	if !strings.Contains(p, "D04-SYS1") || !strings.Contains(p, "index_alter") {
		t.Errorf("prompt 未包含档案上下文")
	}
}

// TestExternalOllamaLive 真实本地 Ollama 端到端 RCA（默认跳过；RUN_LLM=1 时运行）。
// 用于演示"本地环境 Ollama（qwen/deepseek 等）"已可对接模型网关。需在装有 Ollama 的机器执行。
func TestExternalOllamaLive(t *testing.T) {
	if os.Getenv("RUN_LLM") != "1" {
		t.Skip("跳过：设置 RUN_LLM=1 以执行真实本地 Ollama 调用")
	}
	modelName := os.Getenv("RCA_LLM_MODEL")
	if modelName == "" {
		modelName = "qwen2.5-coder:7b-instruct"
	}
	cfg := DefaultLLMConfig()
	cfg.Provider = ProviderOllama
	cfg.Model = modelName
	cfg.TimeoutSeconds = 90
	r := NewExternal(cfg)
	b := &model.ContextBundle{
		EventUUID: "AEINC-D04-SYS1-LIVE",
		AlertSummary: []model.AlertSummary{
			{CIID: "D04-SYS1", Metric: "txn_latency_ms", Value: 2500, Time: "08:53"},
			{CIID: "D04-SYS1", Metric: "error_rate", Value: 18, Time: "08:53"},
			{CIID: "D01-SYS2", Metric: "txn_latency_ms", Value: 2200, Time: "08:53"},
			{CIID: "D01-SYS1", Metric: "error_rate", Value: 16, Time: "08:53"},
		},
		Topology: map[string][]string{
			"D04-SYS1": {"D01-SYS2", "D01-SYS1"},
			"D01-SYS2": {"D01-SYS1"},
			"D01-SYS1": {"D01-SYS3", "D01-SYS4"},
		},
		Changes: []model.ChangeEvent{{
			CIID: "D04-SYS1", Type: "index_alter",
			Detail: "auth_token 表删除联合索引并新建单列索引",
		}},
		Logs: []model.LogEntry{{
			CIID: "D04-SYS1", Level: "ERROR",
			Msg: "Lock wait timeout exceeded; try restarting transaction",
		}},
		Metrics: map[string]model.MetricSeg{
			"D04-SYS1": {Trend: "rising"}, "D01-SYS2": {Trend: "rising"},
		},
		KBCases: []model.KBCase{{
			CaseID: "K-1023", RootType: "config_change",
			Summary: "MySQL 索引变更 → 慢查询 → 认证服务阻塞", Similarity: 0.82,
		}},
	}
	res, err := r.Analyze(b)
	if err != nil {
		t.Fatalf("Ollama RCA 失败: %v", err)
	}
	t.Logf("推理器=%s 耗时=%dms", res.Reasoner, res.ElapsedMS)
	for i, c := range res.TopCandidates {
		t.Logf("Top%d: %s | %s | %.2f | %s", i+1, c.CICode, c.RootType, c.Confidence, c.Explain)
	}
	t.Logf("传播链=%v", res.PropagationChain)
	t.Logf("处置建议=%v", res.Suggestions)
	if len(res.TopCandidates) == 0 {
		t.Errorf("Ollama 未返回根因候选")
	}
}
