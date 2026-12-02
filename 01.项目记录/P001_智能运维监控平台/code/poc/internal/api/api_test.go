package api

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"postaiops/poc/internal/baseline"
	"postaiops/poc/internal/collector"
	"postaiops/poc/internal/denoise"
	"postaiops/poc/internal/detect"
	"postaiops/poc/internal/gateway"
	"postaiops/poc/internal/model"
	"postaiops/poc/internal/store"
	"postaiops/poc/internal/topology"
)

func newTestServer(t *testing.T) (*httptest.Server, *gateway.ConfigManager) {
	t.Helper()
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "llm.json")
	cfg := gateway.DefaultLLMConfig()
	cfg.ConfigPath = cfgPath
	cfg.Provider = gateway.ProviderInternal // 默认内部，便于断言
	cm := gateway.NewConfigManager(cfg)
	st := store.New()
	dn := denoise.New()
	bm := baseline.NewManager()
	rm := detect.LoadOrInit(filepath.Join(dir, "alert_rules.json"))
	sm := collector.NewSourceManager(filepath.Join(dir, "sources.json"), make(chan model.MetricPoint), nil)
	g := topology.SeedBizops()
	srv := httptest.NewServer(Handler(st, dn, bm, cm, rm, sm, g))
	t.Cleanup(srv.Close)
	return srv, cm
}

func TestConfigGet(t *testing.T) {
	srv, cm := newTestServer(t)
	resp, err := http.Get(srv.URL + "/api/config")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status=%d", resp.StatusCode)
	}
	var got gateway.LLMConfig
	if err := json.NewDecoder(resp.Body).Decode(&got); err != nil {
		t.Fatal(err)
	}
	if got.Provider != gateway.ProviderInternal {
		t.Errorf("期望 internal，实际 %s", got.Provider)
	}
	_ = cm
}

func TestConfigPostUpdatesAndPersists(t *testing.T) {
	srv, cm := newTestServer(t)
	body := `{"provider":"ollama","enabled":true,"model":"qwen2.5:7b","base_url":"http://localhost:11434","timeout_seconds":45,"temperature":0.3,"max_tokens":2048}`
	resp, err := http.Post(srv.URL+"/api/config", "application/json", strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status=%d", resp.StatusCode)
	}
	var sv gateway.ConfigSaveResult
	if err := json.NewDecoder(resp.Body).Decode(&sv); err != nil {
		t.Fatal(err)
	}
	if !sv.OK {
		t.Fatalf("保存未返回成功：%s", sv.Message)
	}
	// 内存生效
	if cm.Get().Provider != gateway.ProviderOllama || cm.Get().Model != "qwen2.5:7b" {
		t.Errorf("内存配置未更新: %+v", cm.Get())
	}
	// 落盘
	b, err := os.ReadFile(cm.Path())
	if err != nil {
		t.Fatalf("未落盘: %v", err)
	}
	var onDisk gateway.LLMConfig
	if err := json.Unmarshal(b, &onDisk); err != nil {
		t.Fatal(err)
	}
	if onDisk.Provider != gateway.ProviderOllama || onDisk.Model != "qwen2.5:7b" {
		t.Errorf("落盘配置错误: %+v", onDisk)
	}
}

func TestConfigTestInternalAlwaysOK(t *testing.T) {
	srv, _ := newTestServer(t)
	body := `{"provider":"internal","enabled":true}`
	resp, err := http.Post(srv.URL+"/api/config/test", "application/json", strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	var tr gateway.TestResult
	if err := json.NewDecoder(resp.Body).Decode(&tr); err != nil {
		t.Fatal(err)
	}
	if !tr.OK {
		t.Errorf("internal 应恒为可用，实际: %s", tr.Message)
	}
}

func TestConfigTestOllamaClosedPortFails(t *testing.T) {
	srv, _ := newTestServer(t)
	// 指向一个几乎不可能在监听的端口，验证不可达时返回失败（且不影响服务）
	body := `{"provider":"ollama","enabled":true,"model":"x","base_url":"http://127.0.0.1:9","timeout_seconds":2}`
	resp, err := http.Post(srv.URL+"/api/config/test", "application/json", strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	var tr gateway.TestResult
	if err := json.NewDecoder(resp.Body).Decode(&tr); err != nil {
		t.Fatal(err)
	}
	if tr.OK {
		t.Errorf("不可达端口应返回失败，实际成功: %s", tr.Message)
	}
}
