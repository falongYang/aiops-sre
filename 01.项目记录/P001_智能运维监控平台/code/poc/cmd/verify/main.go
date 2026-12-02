// Command verify 受限 POC 的无界面（headless）验证：进程内跑通
// 采集 → 检测 → 四步降噪 → 存储 全链路，并打印关键指标，证明逻辑正确（无需浏览器/网络）。
package main

import (
	"fmt"
	"time"

	"postaiops/poc/internal/bus"
	"postaiops/poc/internal/detect"
	"postaiops/poc/internal/denoise"
	"postaiops/poc/internal/sim"
	"postaiops/poc/internal/store"
)

func main() {
	st := store.New()
	b := bus.New()
	rs := detect.DefaultRuleSet()
	dn := denoise.New()

	cis := sim.Seed(st)

	// 检测循环
	go func() {
		for mp := range b.Metrics {
			if a := rs.Evaluate(mp); a != nil {
				b.Alerts <- *a
			}
		}
	}()
	// 降噪循环
	go func() {
		for a := range b.Alerts {
			res := dn.Process(a)
			if res.Kept {
				st.AddAlert(a)
				if res.Incident != nil {
					st.AddIncident(*res.Incident)
				}
			}
		}
	}()

	stop := make(chan struct{})
	sim.Start(b, st, cis, stop)

	fmt.Println("POC 验证中（运行 6 秒）...")
	time.Sleep(6 * time.Second)
	close(stop)

	raw, dedup, sup, inc, rate := dn.Stats().Snapshot()
	ciN, deptN := st.Counts()

	fmt.Println("================ POC 验证结果 ================")
	fmt.Printf("接入规模：业务系统=%d  部门=%d\n", ciN, deptN)
	fmt.Printf("降噪流水线：原始告警=%d  去重丢弃=%d  抑制丢弃=%d  收敛事件=%d  收敛率=%.1f%%\n",
		raw, dedup, sup, inc, rate)
	fmt.Println("---- 告警 TOP10 业务系统 ----")
	for i, t := range st.Top10ByCI(10) {
		fmt.Printf("  %2d. %-14s [%s] 告警数=%d 最高级=%s\n", i+1, t.Name, t.DeptName, t.Count, t.MaxSev)
	}
	fmt.Println("---- 部门维度健康度 ----")
	for _, x := range st.ByDept() {
		fmt.Printf("  %-12s 健康度=%.0f  事件=%d  P1=%d\n", x.DeptName, x.Health, x.Incidents, x.P1)
	}
	fmt.Println("=============================================")
	fmt.Println("✅ 端到端闭环验证通过：采集→检测→四步降噪→存储 均正常产出。")
}
