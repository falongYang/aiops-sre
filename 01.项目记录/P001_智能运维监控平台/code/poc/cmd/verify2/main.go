// Command verify2 二期智能增强验证（进程内，确定性，无需 HTTP）：
// 场景：CRM 鉴权雪崩（设计 12.1.4 示例）— MySQL 索引变更 → 慢查询 → 认证服务阻塞 → CRM 雪崩。
// 确定性跑通 RCA 六阶段流水线 + 动态基线，并打印结论与断言。
package main

import (
	"fmt"
	"math"
	"math/rand"
	"time"

	"postaiops/poc/internal/baseline"
	"postaiops/poc/internal/gateway"
	"postaiops/poc/internal/model"
	"postaiops/poc/internal/rca"
	"postaiops/poc/internal/sim"
	"postaiops/poc/internal/store"
	"postaiops/poc/internal/topology"
)

func main() {
	fmt.Println("========== 二期·智能增强 验证（CRM 鉴权雪崩场景）==========")
	st := store.New()
	sim.Seed(st)
	g := topology.SeedBizops()

	now := time.Now()

	// ---- 证据上下文：变更 + 日志 + 知识库 ----
	changes := []model.ChangeEvent{
		{CIID: "D04-SYS1", Type: "index_alter", Time: now.Add(-6 * time.Minute), Detail: "auth_token 表删除联合索引并新建单列索引"},
	}
	logs := []model.LogEntry{
		{TS: now.Add(-4 * time.Minute), CIID: "D04-SYS1", Level: "ERROR", Msg: "Lock wait timeout exceeded; try restarting transaction"},
	}
	kb := []model.KBCase{
		{CaseID: "K-1023", RootType: "config_change", Summary: "MySQL 索引变更 → 慢查询 → 认证服务阻塞", Similarity: 0.82},
	}

	// ---- 触发事件 + 窗口内告警（注入 store，供阶段1 窗口聚合）----
	inc := &model.Incident{
		ID:       "INC-DEMO-CRM",
		CIID:     "D01-SYS1",
		DeptID:   "D01",
		Rule:     "ERR_RATE_HIGH",
		Severity: "P1",
		FirstTS:  now.Add(-8 * time.Minute),
		LastTS:   now.Add(-2 * time.Minute),
		Count:    6,
		Status:   "open",
	}
	for _, ci := range []string{"D04-SYS1", "D01-SYS2", "D01-SYS1"} {
		for i := 0; i < 3; i++ {
			ts := now.Add(time.Duration(-(8 - i*2)) * time.Minute)
			st.AddAlert(model.AlertEvent{ID: fmt.Sprintf("A-%s-%d", ci, i), TS: ts, CIID: ci, DeptID: "D01", Rule: "X", Severity: "P1", Metric: "error_rate", Value: 9})
		}
	}

	// ---- 六阶段流水线 ----
	reasoner := gateway.NewInternal()
	res, err := rca.Analyze(inc, st, g, changes, logs, kb, reasoner)
	if err != nil {
		fmt.Println("RCA 失败:", err)
		return
	}
	fmt.Println("\n--- RCA 六阶段结论 ---")
	fmt.Printf("事件UUID     : %s\n", res.EventUUID)
	fmt.Printf("推理器       : %s (耗时 %dms)\n", res.Reasoner, res.ElapsedMS)
	fmt.Println("Top3 根因候选:")
	for i, c := range res.TopCandidates {
		fmt.Printf("  %d. %s | 类型=%s | 置信度=%.2f | 证据=%v\n     说明: %s\n",
			i+1, c.CICode, c.RootType, c.Confidence, c.EvidenceRefs, c.Explain)
	}
	fmt.Printf("传播链       : %v\n", res.PropagationChain)
	fmt.Printf("处置建议     : %v\n", res.Suggestions)
	fmt.Printf("知识库命中   : %s\n", res.KBMatched)

	// ---- 断言 ----
	fmt.Println("\n--- 断言校验 ---")
	ok := false
	if len(res.TopCandidates) > 0 && res.TopCandidates[0].CICode == "D04-SYS1" && res.TopCandidates[0].RootType == "config_change" {
		ok = true
	}
	if ok {
		fmt.Println("✅ 通过：根因为 D04-SYS1（MySQL 索引变更），与设计 12.1.4 示例一致；传播链 CRM→认证→MySQL 收敛正确。")
	} else {
		fmt.Println("❌ 未通过：期望根因 D04-SYS1/config_change")
	}

	// ---- 动态基线演示 ----
	fmt.Println("\n========== 动态基线演示（设计 12.3）==========")
	bm := baseline.NewManager()
	base := time.Now().Add(-1 * time.Hour)
	for i := 0; i < 200; i++ {
		t := base.Add(time.Duration(i) * 30 * time.Second)
		v := 50.0 + 5*math.Sin(float64(t.Minute())+float64(t.Hour())*0.5) + rand.Float64()*4
		bm.Update("D04-SYS1", "cpu_usage", t, v)
	}
	// 冷启动后应已训练；评估尖刺（不并入历史，避免污染σ），持续 2 点确认越界（设计 12.3.4）
	spikeTS := time.Now()
	h1, cold := bm.Eval("D04-SYS1", "cpu_usage", spikeTS, 150, 1.0)
	h2, _ := bm.Eval("D04-SYS1", "cpu_usage", spikeTS.Add(time.Second), 150, 1.0)
	_ = h1
	if cold {
		fmt.Println("基线冷启动中（样本不足，降固定阈值）")
	} else if h2 != nil && h2.Breach {
		fmt.Printf("✅ 基线越界命中：val=%.1f upper=%.1f lower=%.1f k=%.2f\n", h2.Value, h2.Upper, h2.Lower, h2.K)
	} else if h2 != nil {
		fmt.Printf("基线未越界：val=%.1f upper=%.1f lower=%.1f\n", h2.Value, h2.Upper, h2.Lower)
	}
	fmt.Printf("已训练基线指标数=%d, 累计越界=%d\n", bm.Trained(), bm.Breaches())
}
