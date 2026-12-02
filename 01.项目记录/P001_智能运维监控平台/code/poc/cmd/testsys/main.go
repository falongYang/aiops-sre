// Command testsys 开源风格测试业务系统（联调用）。
//
// 本项目模拟"从 GitHub 克隆下来的开源业务系统 / 测试项目"：通过标准 HTTP 接口
// 暴露自身运行指标，供智能运维平台以"调用接口的方式"接入数据（对应设计 12.4 采集契约）。
//
// 它不依赖任何第三方库（纯标准库），可直接替换为你从 GitHub 找来的真实开源项目——
// 只要该开源项目暴露相同契约的 /metrics 端点（json_array 或 json_object），
// 在 config/sources.json 里改一行 URL 即可完成联调，无需改动平台代码。
//
// 端点：
//   GET /metrics        -> json_array 形态指标（多 CI 端点，指标自带归属）
//   GET /metrics/object -> json_object 形态指标（单 CI 源，{metric:value,...}）
//   GET /health         -> {"status":"ok"}
//
// 场景：默认 normal（平稳）；-scenario=avalanche 时启动 delay 秒后进入"故障态"，
//       模拟 MySQL 慢查询 + 认证阻塞 + CRM 雪崩，便于演示 RCA 根因分析。
package main

import (
	"encoding/json"
	"flag"
	"log"
	"math/rand"
	"net/http"
	"sync"
	"time"
)

// metricDTO 与平台采集契约一致（internal/collector.metricDTO）。
type metricDTO struct {
	CIID   string  `json:"ci,omitempty"`
	DeptID string  `json:"dept,omitempty"`
	Metric string  `json:"metric"`
	Value  float64 `json:"value"`
	Unit   string  `json:"unit"`
}

// 本开源系统覆盖的业务系统（模拟一个 CRM 域：MySQL + 统一身份认证 + CRM 核心）
var (
	ciMySQL  = "D04-SYS1" // 基础平台部 · MySQL 集群（根因所在）
	ciAuth  = "D01-SYS2" // 企业应用部 · 统一身份认证
	ciCRM   = "D01-SYS1" // 企业应用部 · CRM 核心系统
	deptD04 = "D04"
	deptD01 = "D01"
)

func normalMetrics() []metricDTO {
	return []metricDTO{
		{CIID: ciMySQL, DeptID: deptD04, Metric: "txn_latency_ms", Value: 120 + rand.Float64()*30, Unit: "ms"},
		{CIID: ciMySQL, DeptID: deptD04, Metric: "error_rate", Value: 1.0 + rand.Float64()*0.6, Unit: "%"},
		{CIID: ciAuth, DeptID: deptD01, Metric: "txn_latency_ms", Value: 110 + rand.Float64()*25, Unit: "ms"},
		{CIID: ciCRM, DeptID: deptD01, Metric: "error_rate", Value: 0.8 + rand.Float64()*0.5, Unit: "%"},
	}
}

// avalancheMetrics 故障态：MySQL 慢查询 + 认证阻塞 + CRM 雪崩
func avalancheMetrics() []metricDTO {
	return []metricDTO{
		{CIID: ciMySQL, DeptID: deptD04, Metric: "txn_latency_ms", Value: 2400 + rand.Float64()*300, Unit: "ms"},
		{CIID: ciMySQL, DeptID: deptD04, Metric: "error_rate", Value: 16 + rand.Float64()*4, Unit: "%"},
		{CIID: ciAuth, DeptID: deptD01, Metric: "txn_latency_ms", Value: 2200 + rand.Float64()*200, Unit: "ms"},
		{CIID: ciCRM, DeptID: deptD01, Metric: "error_rate", Value: 15 + rand.Float64()*3, Unit: "%"},
	}
}

// objectMetrics 单 CI 源形态（json_object）：以 MySQL 为归属
func objectMetrics(avalanche bool) map[string]float64 {
	if avalanche {
		return map[string]float64{
			"txn_latency_ms": 2400 + rand.Float64()*300,
			"error_rate":     16 + rand.Float64()*4,
			"qps":            80 + rand.Float64()*20,
		}
	}
	return map[string]float64{
		"txn_latency_ms": 120 + rand.Float64()*30,
		"error_rate":     1.0 + rand.Float64()*0.6,
		"qps":            320 + rand.Float64()*40,
	}
}

func main() {
	addr := flag.String("addr", ":19090", "监听地址（开源测试系统）")
	scenario := flag.String("scenario", "normal", "场景：normal（平稳）/ avalanche（故障态，演示 RCA）")
	delay := flag.Int("delay", 6, "avalanche 场景：启动后多少秒进入故障态")
	faultDur := flag.Int("fault-dur", 12, "avalanche 场景：故障态持续秒数")
	flag.Parse()

	var (
		mu        sync.Mutex
		avalanche bool
	)
	if *scenario == "avalanche" {
		go func() {
			time.Sleep(time.Duration(*delay) * time.Second)
			mu.Lock()
			avalanche = true
			mu.Unlock()
			log.Printf("[testsys] 进入故障态（模拟 MySQL 慢查询 → 认证阻塞 → CRM 雪崩），持续 %ds", *faultDur)
			time.Sleep(time.Duration(*faultDur) * time.Second)
			mu.Lock()
			avalanche = false
			mu.Unlock()
			log.Println("[testsys] 故障态结束，恢复平稳")
		}()
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/metrics", func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		av := avalanche
		mu.Unlock()
		pts := normalMetrics()
		if av {
			pts = avalancheMetrics()
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(pts)
	})
	mux.HandleFunc("/metrics/object", func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		av := avalanche
		mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(objectMetrics(av))
	})
	mux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]string{"status": "ok", "scenario": *scenario})
	})

	log.Printf("[testsys] 开源测试业务系统已启动: http://localhost%s  (scenario=%s)", *addr, *scenario)
	log.Printf("[testsys] 指标端点: /metrics (json_array) | /metrics/object (json_object) | /health")
	if err := http.ListenAndServe(*addr, mux); err != nil {
		log.Fatalf("testsys 启动失败: %v", err)
	}
}
