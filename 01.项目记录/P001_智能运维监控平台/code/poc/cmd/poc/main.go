// Command poc 受限 POC 入口：串起"采集 → 检测(阈值+动态基线) → 四步降噪(含同源抑制)
// → 存储 → RCA 根因分析 → 可视化大屏"端到端闭环（二期智能增强叠加在核心闭环之上）。
// 生产路径见 code/flink-jobs（Java/Flink）与 code/sql（SQLite/MySQL）。
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	"postaiops/poc/internal/api"
	"postaiops/poc/internal/baseline"
	"postaiops/poc/internal/bus"
	"postaiops/poc/internal/collector"
	"postaiops/poc/internal/denoise"
	"postaiops/poc/internal/detect"
	"postaiops/poc/internal/gateway"
	"postaiops/poc/internal/model"
	"postaiops/poc/internal/rca"
	"postaiops/poc/internal/sim"
	"postaiops/poc/internal/store"
	"postaiops/poc/internal/topology"
)

// rcaCtx RCA 证据上下文（变更/日志/知识库），线程安全。
type rcaCtx struct {
	mu      sync.Mutex
	changes []model.ChangeEvent
	logs    []model.LogEntry
	kb      []model.KBCase
}

func (c *rcaCtx) addChange(ch model.ChangeEvent) {
	c.mu.Lock()
	c.changes = append(c.changes, ch)
	c.mu.Unlock()
}
func (c *rcaCtx) addLog(l model.LogEntry) {
	c.mu.Lock()
	c.logs = append(c.logs, l)
	c.mu.Unlock()
}
func (c *rcaCtx) snapshot() ([]model.ChangeEvent, []model.LogEntry, []model.KBCase) {
	c.mu.Lock()
	defer c.mu.Unlock()
	ch := append([]model.ChangeEvent{}, c.changes...)
	lg := append([]model.LogEntry{}, c.logs...)
	kb := append([]model.KBCase{}, c.kb...)
	return ch, lg, kb
}

func main() {
	addr := flag.String("addr", ":8080", "HTTP 监听地址（大屏）")
	suppress := flag.String("suppress", "", "维护期抑制 CI 列表（逗号分隔，演示抑制步骤）")
	reasonerFlag := flag.String("reasoner", "", "RCA 推理器：空（默认，走配置文件=本地 Ollama）/ internal（规则推理）/ ollama（本机本地模型）/ openai（云端 API）")
	sourceMode := flag.String("source", "", "数据源（已废弃，请用 -mode）：sim（模拟）/ collector（采集 Agent 真采试点）")
	modeFlag := flag.String("mode", "", "运行模式：空（自动：有 enabled 联调源则 live，否则 sim）/ sim（模拟）/ live（真实开源联调采集）")
	duration := flag.Int("duration", 18, "快照模式运行时长（秒）")
	snapshotMode := flag.Bool("snapshot", false, "离线快照模式：运行导出大屏 JSON 并退出（不起 HTTP）")
	flag.Parse()

	// 运行模式判定：live = 真实接入开源联调源（调用接口）；sim = 模拟数据
	mode := *modeFlag
	if mode == "" {
		if specs, err := collector.LoadSources("config/sources.json"); err == nil && collector.HasEnabled(specs) {
			mode = "live"
		} else {
			mode = "sim"
		}
	}
	if *sourceMode == "collector" {
		mode = "live"
	}
	if *sourceMode == "sim" {
		mode = "sim"
	}
	api.SetMode(mode)
	log.Printf("[运行模式] mode=%s（联调源由 config/sources.json 驱动）", mode)

	st := store.New()
	b := bus.New()
	stop := make(chan struct{})
	rm := detect.LoadOrInit("config/alert_rules.json") // 告警规则热更新（可配置）
	dn := denoise.New()
	bm := baseline.NewManager()
	sm := collector.NewSourceManager("config/sources.json", b.Metrics, stop) // 采集源运行时管理（可配置）
	if *suppress != "" {
		dn.SetSuppress(strings.Split(*suppress, ","))
	}

	// 1) 种子：5 部门 × 多业务系统
	cis := sim.Seed(st)
	ciN, deptN := st.Counts()
	log.Printf("POC 已注册 %d 个业务系统 / %d 个部门", ciN, deptN)

	// 2) 拓扑（二期：RCA 收敛 + 同源抑制）；企业风格依赖链
	g := topology.SeedBizops()
	dn.SetTopology(g)

	// 3) 模型网关（R2 已决策：可配置后端，默认本机 Ollama；命令行 -reasoner 可覆盖）
	llmCfg := gateway.LoadLLMConfig()
	switch *reasonerFlag {
	case "":
		// 不覆盖：以配置文件为准（默认本机 Ollama 本地模型，失败自动降级 Internal）
	case "internal":
		llmCfg.Provider = gateway.ProviderInternal
		llmCfg.Enabled = true
	case "ollama":
		llmCfg.Provider = gateway.ProviderOllama
		llmCfg.Enabled = true
	case "openai", "external-llm":
		llmCfg.Provider = gateway.ProviderOpenAI
		llmCfg.Enabled = true
	}
	cm := gateway.NewConfigManager(llmCfg)
	reasoner := gateway.NewDynamic(cm)
	log.Printf("[模型网关] 推理器=%s 后端=%s 模型=%s 端点=%s 配置=%s（运行期可在配置中心切换）",
		reasoner.Name(), llmCfg.Provider, llmCfg.Model, llmCfg.BaseURL, llmCfg.ConfigPath)

	// 4) RCA 证据上下文（知识库预置历史案例，设计 12.1.6 RAG）
	ctx := &rcaCtx{kb: []model.KBCase{
		{CaseID: "K-1023", RootType: "config_change", Summary: "MySQL 索引变更 → 慢查询 → 认证服务阻塞", Similarity: 0.82},
		{CaseID: "K-0871", RootType: "resource_exhaustion", Summary: "Redis 内存耗尽 → 缓存击穿 → 鉴权超时", Similarity: 0.6},
	}}

	// 5) 检测循环：阈值 + 动态基线 → 越界告警
	go func() {
		for mp := range b.Metrics {
			// 可配置告警规则（运行期热更新，读取最新规则集）
			if a := detect.Match(rm.Current(), mp); a != nil {
				b.Alerts <- *a
			}
			// 动态基线（设计 12.3）：在线学习 + 评估；冷启动降级固定阈值
			bm.Update(mp.CIID, mp.Metric, mp.TS, mp.Value)
			if h, cold := bm.Eval(mp.CIID, mp.Metric, mp.TS, mp.Value, bm.Factor()); !cold && h != nil && h.Breach {
				sev := "P2"
				if h.Value > h.Upper*1.5 {
					sev = "P1"
				}
				b.Alerts <- model.AlertEvent{
					ID:        "BL-" + mp.CIID + "-" + mp.Metric + "-" + mp.TS.Format("20060102150405"),
					TS:        mp.TS,
					CIID:      mp.CIID,
					DeptID:    mp.DeptID,
					Rule:      "BASELINE_" + mp.Metric,
					Severity:  sev,
					Metric:    mp.Metric,
					Value:     mp.Value,
					Threshold: h.Upper,
					Msg:       "动态基线越界 " + mp.Metric,
					Raw:       true,
				}
			}
		}
	}()

	// 6) 降噪循环：四步降噪（含同源抑制）→ 落库 → RCA 触发
	rcaCh := make(chan *model.Incident, 16)
	go func() {
		for a := range b.Alerts {
			res := dn.Process(a)
			if !res.Kept {
				continue
			}
			st.AddAlert(a)
			if res.Incident == nil {
				continue
			}
			inc := *res.Incident
			st.AddIncident(inc)
			// RCA 触发（设计 12.1 入口：告警事件触发）：P1 或每累计 5 条
			if inc.Severity == "P1" || inc.Count%5 == 0 {
				select {
				case rcaCh <- &inc:
				default:
				}
			}
		}
	}()

	// 7) RCA 消费：六阶段根因分析 → 落库
	go func() {
		for inc := range rcaCh {
			ch, lg, kb := ctx.snapshot()
			res, err := rca.Analyze(inc, st, g, ch, lg, kb, reasoner)
			if err != nil {
				log.Printf("[RCA] %s 分析失败: %v", inc.ID, err)
				continue
			}
			st.AddRCA(res)
			log.Printf("[RCA] %s 根因=%v 传播链=%v 推理器=%s 耗时=%dms",
				inc.ID, topRoot(res), res.PropagationChain, res.Reasoner, res.ElapsedMS)
		}
	}()

	// 8) 数据源：采集源运行时管理（增删改/启停/测试，配置即生效）
	pushMetricsByInject := mode == "sim" // live 模式指标由真实开源联调源提供，平台仅注入变更证据
	if err := sm.Load(); err != nil {
		log.Printf("[采集] 加载 config/sources.json 失败: %v", err)
	}
	liveCIs := sm.CoveredCIs()
	sim.Start(b, st, cis, stop, liveCIs...) // sim 覆盖其余系统，但跳过被真实源接管的 CI
	for _, s := range sm.List() {
		if s.Enabled {
			log.Printf("[采集] 已接入联调源：%s（%s）-> %s", s.Name, s.Format, s.URL)
		}
	}

	// 9) 注入 CRM 鉴权雪崩"变更证据"（根因，生产件来自 CMDB/发布平台 Webhook）；
	//    sim 模式同时直推雪崩指标；live 模式指标由真实开源源提供，此处仅注入变更证据
	go injectCRMAvalanche(b, ctx, stop, pushMetricsByInject)

	// 10) 离线快照模式：真实运行闭环，导出 JSON 并退出
	if *snapshotMode {
		log.Println("[快照模式] 真实运行闭环中（含 CRM 鉴权雪崩场景与 RCA 触发）...")
		time.Sleep(time.Duration(*duration) * time.Second)
		// 等待 RCA 落地（本地大模型可能稍慢），最多再等 45s，确保快照含根因结论
		deadline := time.Now().Add(45 * time.Second)
		for len(st.RecentRCA(1)) == 0 && time.Now().Before(deadline) {
			time.Sleep(500 * time.Millisecond)
		}
		snap := api.BuildSnapshot(st, dn, bm)
		b, _ := json.MarshalIndent(snap, "", "  ")
		fmt.Println(string(b))
		close(stop)
		log.Println("[快照模式] 快照已导出并退出")
		return
	}

	// 10) 大屏 + API
	go func() {
		log.Printf("POC 大屏已启动: http://localhost%s  (Ctrl+C 停止)", *addr)
		if err := api.Serve(st, dn, bm, cm, rm, sm, g, *addr); err != nil {
			log.Fatalf("HTTP 服务失败: %v", err)
		}
	}()

	// 等待退出信号
	c := make(chan os.Signal, 1)
	signal.Notify(c, syscall.SIGINT, syscall.SIGTERM)
	<-c
	close(stop)
	log.Println("POC 已停止")
}

// seedTopology 构建企业风格依赖拓扑（上游 -> 下游）。
func seedTopology() *topology.Graph {
	return topology.SeedBizops()
}

// injectCRMAvalanche 注入 CRM 鉴权雪崩场景（设计 12.1.4 示例），演示 RCA 端到端。
// pushMetrics=true（sim 模式）时直推雪崩指标；false（live 模式）时仅注入变更/日志证据，
// 指标由真实开源联调源（config/sources.json）经采集 Agent 拉取提供。
func injectCRMAvalanche(b *bus.Bus, ctx *rcaCtx, stop <-chan struct{}, pushMetrics bool) {
	time.Sleep(6 * time.Second)
	t0 := time.Now()
	// 变更：MySQL 索引变更（根因证据，生产件来自 CMDB/发布平台 Webhook）
	ctx.addChange(model.ChangeEvent{CIID: "D04-SYS1", Type: "index_alter", Time: t0, Detail: "auth_token 表删除联合索引并新建单列索引"})
	// 日志：锁等待（证据）
	ctx.addLog(model.LogEntry{TS: t0.Add(2 * time.Minute), CIID: "D04-SYS1", Level: "ERROR", Msg: "Lock wait timeout exceeded; try restarting transaction"})
	log.Println("[场景注入] CRM 鉴权雪崩：D04-SYS1 索引变更 → D01-SYS2 阻塞 → D01-SYS1 雪崩")

	tick := time.NewTicker(400 * time.Millisecond)
	defer tick.Stop()
	end := t0.Add(8 * time.Second)
	for time.Now().Before(end) {
		select {
		case <-stop:
			return
		case <-tick.C:
			if !pushMetrics {
				continue
			}
			now := time.Now()
			// MySQL 慢查询 / 错误率飙升（>1.8×阈值 → P1）
			b.Metrics <- model.MetricPoint{TS: now, CIID: "D04-SYS1", DeptID: "D04", Metric: "txn_latency_ms", Value: 2500, Unit: "ms"}
			b.Metrics <- model.MetricPoint{TS: now, CIID: "D04-SYS1", DeptID: "D04", Metric: "error_rate", Value: 18, Unit: "%"}
			// 认证服务阻塞
			b.Metrics <- model.MetricPoint{TS: now, CIID: "D01-SYS2", DeptID: "D01", Metric: "txn_latency_ms", Value: 2200, Unit: "ms"}
			// CRM 鉴权雪崩
			b.Metrics <- model.MetricPoint{TS: now, CIID: "D01-SYS1", DeptID: "D01", Metric: "error_rate", Value: 16, Unit: "%"}
		}
	}
}

// startCRMCollector 已废弃：采集接入统一由 config/sources.json 驱动（见 main 步骤8）。

func topRoot(r *model.RCAResult) string {
	if len(r.TopCandidates) == 0 {
		return "无"
	}
	return fmt.Sprintf("%s(%s,%.2f)", r.TopCandidates[0].CICode, r.TopCandidates[0].RootType, r.TopCandidates[0].Confidence)
}
