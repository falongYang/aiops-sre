package collector

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"postaiops/poc/internal/model"
)

func TestHTTPPullCollector(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode([]metricDTO{
			{Metric: "txn_latency_ms", Value: 120, Unit: "ms"},
			{Metric: "error_rate", Value: 1.2, Unit: "%"},
		})
	}))
	defer srv.Close()

	col := NewHTTPPull(Target{CIID: "D04-SYS1", DeptID: "D04"}, srv.URL)
	pts, err := col.Collect()
	if err != nil {
		t.Fatal(err)
	}
	if len(pts) != 2 {
		t.Fatalf("期望 2 个指标，实际 %d", len(pts))
	}
	if pts[0].CIID != "D04-SYS1" || pts[0].DeptID != "D04" || pts[0].Metric != "txn_latency_ms" {
		t.Errorf("契约字段错误: %+v", pts[0])
	}
	if pts[1].Value != 1.2 || pts[1].Unit != "%" {
		t.Errorf("数值/单位错误: %+v", pts[1])
	}
}

func TestAgentRunForwards(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode([]metricDTO{{Metric: "cpu", Value: 50, Unit: "%"}})
	}))
	defer srv.Close()

	ag := &Agent{
		Target:     Target{CIID: "D01-SYS1", DeptID: "D01"},
		Collectors: []Collector{NewHTTPPull(Target{CIID: "D01-SYS1", DeptID: "D01"}, srv.URL)},
		Interval:   10 * time.Millisecond,
	}
	out := make(chan model.MetricPoint, 4)
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	go func() { _ = ag.Run(ctx, out) }()

	select {
	case p := <-out:
		if p.CIID != "D01-SYS1" || p.Metric != "cpu" || p.Value != 50 {
			t.Errorf("Agent 转发契约错误: %+v", p)
		}
	case <-time.After(500 * time.Millisecond):
		t.Fatal("Agent 未在超时内转发指标")
	}
}
