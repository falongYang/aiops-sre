// Package sim 样例数据模拟器（受限 POC 测试环境样例数据，按授权自行模拟）。
// 企业风格：5 部门 × 多业务系统，指标 CPU/内存/事务时延/错误率，随机产生越界告警。
package sim

import (
	"math/rand"
	"time"

	"postaiops/poc/internal/bus"
	"postaiops/poc/internal/model"
	"postaiops/poc/internal/store"
)

var (
	depts = []model.Department{
		{ID: "D01", Name: "企业应用部"},
		{ID: "D02", Name: "数据平台部"},
		{ID: "D03", Name: "管理员应用部"},
		{ID: "D04", Name: "基础平台部"},
		{ID: "D05", Name: "渠道业务部"},
	}
	// 每部门业务系统（名称贴近企业运维场景）
	systems = map[string][]string{
		"D01": {"CRM核心系统", "统一身份认证", "订单中心", "客户中心"},
		"D02": {"大数据平台", "实时计算集群", "数据交换平台"},
		"D03": {"运维管理门户", "权限管理中心", "流程引擎"},
		"D04": {"MySQL集群-01", "Redis缓存-01", "消息队列MQ", "对象存储OSS"},
		"D05": {"网点终端服务", "微信渠道网关", "短信网关"},
	}
	metrics = []struct {
		name  string
		unit  string
		base  float64
		jitter float64
		spike float64 // 越界概率
	}{
		{"cpu_usage", "%", 45, 25, 0.06},
		{"mem_usage", "%", 55, 20, 0.05},
		{"txn_latency_ms", "ms", 300, 200, 0.05},
		{"error_rate", "%", 1, 2, 0.07},
	}
)

// Seed 向存储注册部门与业务系统，返回 CI 列表。
func Seed(st *store.Store) []model.BusinessSystem {
	var cis []model.BusinessSystem
	for _, d := range depts {
		st.AddDept(d)
		kinds := []string{"app", "app", "mysql", "mq", "host"}
		for i, name := range systems[d.ID] {
			ci := model.BusinessSystem{
				ID:     d.ID + "-SYS" + itoa(i+1),
				Name:   name,
				DeptID: d.ID,
				Kind:   kinds[i%len(kinds)],
			}
			st.AddCI(ci)
			cis = append(cis, ci)
		}
	}
	return cis
}

// Start 持续产生指标推入总线。引入"故障持续期"：指标越界后保持若干 tick 越界，
// 以体现降噪去重/收敛的高收敛率（设计验收 ≥95%）。
// skip 为需要跳过的 CI（live 模式下由真实开源联调源覆盖的 CI，避免重复推送）。
func Start(b *bus.Bus, st *store.Store, cis []model.BusinessSystem, stop <-chan struct{}, skip ...string) {
	ticker := time.NewTicker(400 * time.Millisecond)
	faults := map[string]int{} // ciID|metric -> 剩余故障 tick 数
	skipSet := map[string]bool{}
	for _, s := range skip {
		skipSet[s] = true
	}
	go func() {
		for {
			select {
			case <-stop:
				return
			case <-ticker.C:
				for _, ci := range cis {
					if skipSet[ci.ID] {
						continue
					}
					for _, m := range metrics {
						key := ci.ID + "|" + m.name
						var v float64
						if ft, ok := faults[key]; ok && ft > 0 {
							faults[key] = ft - 1
							v = m.base * (1.4 + rand.Float64()*0.8) // 持续越界（故障期）
						} else {
							v = m.base + rand.Float64()*m.jitter
							if rand.Float64() < m.spike {
								faults[key] = 5 + rand.Intn(8) // 进入故障期
								v = m.base * (1.4 + rand.Float64()*0.8)
							}
						}
						mp := model.MetricPoint{
							TS:     time.Now(),
							CIID:   ci.ID,
							DeptID: ci.DeptID,
							Metric: m.name,
							Value:  round1(v),
							Unit:   m.unit,
						}
						st.AddMetric(mp)
						b.Metrics <- mp
					}
				}
			}
		}
	}()
}

func round1(v float64) float64 {
	return float64(int(v*10)) / 10
}

func itoa(i int) string {
	if i == 0 {
		return "0"
	}
	neg := i < 0
	if neg {
		i = -i
	}
	var b [20]byte
	pos := len(b)
	for i > 0 {
		pos--
		b[pos] = byte('0' + i%10)
		i /= 10
	}
	if neg {
		pos--
		b[pos] = '-'
	}
	return string(b[pos:])
}
