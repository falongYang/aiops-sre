// 数据平台整合项目 · 智能运维监控平台 · 各业务模块专业视图
//
// 设计对应《数据平台详细设计 v1.0》与用户实际智能运维场景：
//   - 65 套业务系统接入、6,157 项指标、告警 TOP10、5 个部门的统一数据底座。
//   - 模块：工作台 / 告警 / 日志 / 指标 / CMDB / 大屏 / 报表 / 平台监控 / 系统管理。
//
// 所有视图以 buildSysState 生成的统一系统状态为底座，保证跨模块数据一致（生产系统观感）。
package main

import (
	"fmt"
	"sort"
	"time"
)

// sysState 是各业务系统的统一运行状态，作为跨模块一致的数据底座
type sysState struct {
	name    string
	dept    string
	alerts  int
	metrics int
	health  float64
	status  string // 正常 | 亚健康 | 严重
	owner   string
}

func pickSys(r *rng, sys []sysState) sysState { return sys[r.i(len(sys))] }

func (s *Store) buildSysState(r *rng, n int) []sysState {
	sysNames := postSystemNames
	if n < len(sysNames) {
		sysNames = sysNames[:n]
	}
	out := make([]sysState, 0, len(sysNames))
	for i := range sysNames {
		dept := r.pick(departments)
		alerts := r.between(2, 60)
		metrics := r.between(40, 160)
		health := float64(r.between(62, 99))
		st := "正常"
		if alerts > 42 {
			st = "严重"
		} else if alerts > 26 {
			st = "亚健康"
		}
		out = append(out, sysState{
			name: sysNames[i], dept: dept, alerts: alerts, metrics: metrics,
			health: health, status: st, owner: r.pick([]string{"张开发", "李运维", "王工", "赵敏", "陈强"}),
		})
	}
	return out
}

func totalAlerts(sys []sysState) int {
	t := 0
	for _, x := range sys {
		t += x.alerts
	}
	return t
}
func totalMetrics(sys []sysState) int {
	t := 0
	for _, x := range sys {
		t += x.metrics
	}
	return t
}
func activeAlerts(sys []sysState) int {
	t := 0
	for _, x := range sys {
		if x.status != "正常" {
			t += x.alerts
		}
	}
	return t
}
func top10ByAlerts(sys []sysState) []sysState {
	cp := make([]sysState, len(sys))
	copy(cp, sys)
	sort.SliceStable(cp, func(i, j int) bool { return cp[i].alerts > cp[j].alerts })
	if len(cp) > 10 {
		cp = cp[:10]
	}
	return cp
}

// ==================== 告警管理 ====================

func (s *Store) alertListView(r *rng, sys []sysState) *TableView {
	sevPool := []string{"紧急", "重要", "次要", "提示", "重要", "次要"}
	msgPool := []string{
		"CPU 使用率持续超过 90%", "接口 P99 延迟突增 3 倍", "磁盘空间不足 10%", "核心交易失败率上升",
		"数据同步中断超过 5 分钟", "线程池耗尽", "内存泄漏疑似", "SSL 证书即将到期",
		"数据库连接池打满", "消息队列积压", "定时任务超时", "服务可用性下降至 99.2%",
	}
	rows := make([]map[string]interface{}, 0, 50)
	for i := 0; i < 50; i++ {
		s0 := pickSys(r, sys)
		sev := r.pick(sevPool)
		st := r.pick([]string{"活跃", "已确认", "处理中", "已恢复", "已关闭"})
		rows = append(rows, map[string]interface{}{
			"id":     "ALT-" + itoa(2026000+i),
			"system": s0.name,
			"dept":   s0.dept,
			"sev":    sev,
			"title":  r.pick(msgPool),
			"status": st,
			"owner":  s0.owner,
			"time":   time.Now().Add(-time.Duration(r.between(1, 1440)) * time.Minute).Format("2006-01-02 15:04"),
		})
	}
	return &TableView{
		Title: "告警列表",
		Desc:  "全量告警事件统一汇聚，支持按系统 / 级别 / 状态检索、认领与闭环处置",
		Summary: []Card{
			{Label: "告警总数(近24h)", Value: itoa(totalAlerts(sys)), Color: C_RED},
			{Label: "活跃告警", Value: itoa(activeAlerts(sys)), Color: C_ORANGE},
			{Label: "紧急", Value: itoa(countSev(rows, "紧急")), Color: C_RED},
			{Label: "已闭环", Value: itoa(countStatus(rows, "已恢复") + countStatus(rows, "已关闭")), Color: C_GREEN2},
		},
		Columns: []Column{
			{Key: "id", Label: "告警ID", Type: "text"},
			{Key: "system", Label: "业务系统", Type: "text"},
			{Key: "dept", Label: "归属部门", Type: "tag"},
			{Key: "sev", Label: "级别", Type: "status"},
			{Key: "title", Label: "告警内容", Type: "text"},
			{Key: "status", Label: "状态", Type: "status"},
			{Key: "owner", Label: "负责人", Type: "text"},
			{Key: "time", Label: "发生时间", Type: "time"},
		},
		Rows: rows,
	}
}

func (s *Store) alertRuleView(r *rng) *TableView {
	dims := []string{"可用性", "性能", "容量", "错误率", "安全", "业务"}
	rows := make([]map[string]interface{}, 0, 14)
	for i := 0; i < 14; i++ {
		rows = append(rows, map[string]interface{}{
			"name":    fmt.Sprintf("%s监控规则-%02d", r.pick(dims), i+1),
			"metric":  r.pick([]string{"CPU利用率", "P99延迟", "错误率", "可用率", "队列深度", "成功率"}),
			"cond":    r.pick([]string{">90%", ">3σ", "=0", "下降>20%", "持续5m", "突增2倍"}),
			"sev":     r.pick([]string{"紧急", "重要", "次要"}),
			"notify":  r.pick([]string{"短信+邮件", "企业微信", "工单", "短信"}),
			"enabled": r.pick([]string{"启用", "启用", "停用"}),
			"hit":     r.between(0, 320),
		})
	}
	return &TableView{
		Title: "告警规则",
		Desc:  "指标阈值 / 同环比 / 智能基线规则管理，支持静默期与升级策略",
		Summary: []Card{
			{Label: "规则总数", Value: itoa(len(rows)), Color: C_GREEN},
			{Label: "启用", Value: itoa(countStatus(rows, "启用")), Color: C_GREEN2},
			{Label: "本月触发", Value: itoa(r.between(200, 1200)), Color: C_BLUE},
		},
		Columns: []Column{
			{Key: "name", Label: "规则名称", Type: "text"},
			{Key: "metric", Label: "监控指标", Type: "tag"},
			{Key: "cond", Label: "触发条件", Type: "text"},
			{Key: "sev", Label: "级别", Type: "status"},
			{Key: "notify", Label: "通知方式", Type: "tag"},
			{Key: "enabled", Label: "状态", Type: "status"},
			{Key: "hit", Label: "累计触发", Type: "number"},
		},
		Rows: rows,
	}
}

func (s *Store) alertSubView(r *rng) *TableView {
	rows := make([]map[string]interface{}, 0, 8)
	for i := 0; i < 8; i++ {
		rows = append(rows, map[string]interface{}{
			"name":   r.pick([]string{"数据库告警", "交易失败告警", "容量预警", "安全事件", "大屏推送"}),
			"target": r.pick([]string{"运行中心", "网络部", "财务部", "基础平台部", "外部租户B"}),
			"chan":   r.pick([]string{"企业微信", "邮件", "短信", "Webhook"}),
			"qps":    r.between(1, 50),
			"approve": r.pick([]string{"已批准", "待审批", "已拒绝"}),
		})
	}
	return &TableView{
		Title:   "告警订阅",
		Desc:    "按团队 / 场景订阅告警推送，支持渠道、频率与降噪配置",
		Summary: []Card{{Label: "订阅数", Value: itoa(len(rows)), Color: C_GREEN}, {Label: "已批准", Value: itoa(countStatus(rows, "已批准")), Color: C_GREEN2}},
		Columns: []Column{
			{Key: "name", Label: "订阅名称", Type: "text"}, {Key: "target", Label: "订阅方", Type: "tag"},
			{Key: "chan", Label: "渠道", Type: "tag"}, {Key: "qps", Label: "阈值/分", Type: "number"},
			{Key: "approve", Label: "审批", Type: "status"},
		},
		Rows: rows,
	}
}

func (s *Store) alertStatsView(r *rng, sys []sysState) *TableView {
	byDept := map[string]int{}
	for _, x := range sys {
		byDept[x.dept] += x.alerts
	}
	deptChart := make([]ChartItem, 0, len(byDept))
	for _, d := range departments {
		if byDept[d] > 0 {
			deptChart = append(deptChart, ChartItem{Label: d, Value: float64(byDept[d]), Color: C_GREEN})
		}
	}
	t10 := top10ByAlerts(sys)
	topChart := make([]ChartItem, 0, len(t10))
	for _, x := range t10 {
		topChart = append(topChart, ChartItem{Label: x.name, Value: float64(x.alerts), Color: C_RED})
	}
	return &TableView{
		Title: "告警统计",
		Desc:  "按部门 / 级别 / 系统的多维度告警统计与趋势分析",
		Summary: []Card{
			{Label: "告警总量", Value: itoa(totalAlerts(sys)), Color: C_RED},
			{Label: "TOP1 系统", Value: t10[0].name, Color: C_ORANGE},
			{Label: "TOP1 告警数", Value: itoa(t10[0].alerts), Color: C_RED},
			{Label: "闭环率", Value: fmt.Sprintf("%.1f", r.f()*20+75), Unit: "%", Color: C_GREEN2},
		},
		Charts: []ChartSpec{
			{Type: "bar", Title: "各部门告警分布", Unit: "条", Data: deptChart},
			{Type: "bar", Title: "告警数量 TOP10 业务系统", Unit: "条", Data: topChart},
		},
		Columns: []Column{},
		Rows:    []map[string]interface{}{},
	}
}

func (s *Store) alertTicketView(r *rng, sys []sysState) *TableView {
	rows := make([]map[string]interface{}, 0, 20)
	for i := 0; i < 20; i++ {
		s0 := pickSys(r, sys)
		rows = append(rows, map[string]interface{}{
			"tid":    "TKT-" + itoa(8000+i),
			"alert":  "ALT-" + itoa(2026000+r.between(0, 50)),
			"system": s0.name,
			"prio":   r.pick([]string{"P1", "P2", "P3", "P2", "P3"}),
			"status": r.pick([]string{"处理中", "已派单", "待验收", "已关闭"}),
			"owner":  s0.owner,
			"created": time.Now().Add(-time.Duration(r.between(1, 4000)) * time.Minute).Format("2006-01-02 15:04"),
		})
	}
	return &TableView{
		Title:   "告警处置",
		Desc:    "告警转工单 / 事件的全生命周期管理，支持 SLA 与升级",
		Summary: []Card{{Label: "在办工单", Value: itoa(countStatus(rows, "处理中") + countStatus(rows, "已派单")), Color: C_ORANGE}, {Label: "已关闭", Value: itoa(countStatus(rows, "已关闭")), Color: C_GREEN}},
		Columns: []Column{
			{Key: "tid", Label: "工单号", Type: "text"}, {Key: "alert", Label: "关联告警", Type: "text"},
			{Key: "system", Label: "业务系统", Type: "text"}, {Key: "prio", Label: "优先级", Type: "tag"},
			{Key: "status", Label: "状态", Type: "status"}, {Key: "owner", Label: "处理人", Type: "text"},
			{Key: "created", Label: "创建时间", Type: "time"},
		},
		Rows: rows,
	}
}

// ==================== 日志管理 ====================

func (s *Store) logSearchView(r *rng, sys []sysState) *TableView {
	levels := []string{"INFO", "WARN", "ERROR", "DEBUG", "ERROR", "WARN"}
	rows := make([]map[string]interface{}, 0, 40)
	for i := 0; i < 40; i++ {
		s0 := pickSys(r, sys)
		rows = append(rows, map[string]interface{}{
			"time":   time.Now().Add(-time.Duration(r.between(1, 1440)) * time.Minute).Format("2006-01-02 15:04:05"),
			"level":  r.pick(levels),
			"source": s0.name,
			"host":   fmt.Sprintf("node-%02d", r.between(1, 32)),
			"msg":    r.pick([]string{"request timeout", "null pointer", "slow query 2.3s", "connection reset", "cache miss", "user login success", "token expired"}),
			"trace":  fmt.Sprintf("tr-%x", r.between(100000, 999999)),
		})
	}
	return &TableView{
		Title: "日志检索",
		Desc:  "集中式日志检索，支持全文 / 字段 / 时间范围查询与上下文追溯",
		Summary: []Card{
			{Label: "今日日志", Value: itoa(r.between(2000000, 9000000)), Unit: "条", Color: C_BLUE},
			{Label: "ERROR", Value: itoa(countStatus(rows, "ERROR")), Color: C_RED},
			{Label: "WARN", Value: itoa(countStatus(rows, "WARN")), Color: C_ORANGE},
			{Label: "索引量/日", Value: "8.6", Unit: "GB", Color: C_GREEN},
		},
		Columns: []Column{
			{Key: "time", Label: "时间", Type: "time"}, {Key: "level", Label: "级别", Type: "status"},
			{Key: "source", Label: "来源系统", Type: "text"}, {Key: "host", Label: "主机", Type: "tag"},
			{Key: "msg", Label: "日志内容", Type: "text"}, {Key: "trace", Label: "TraceID", Type: "text"},
		},
		Rows: rows,
	}
}

func (s *Store) logCollectView(r *rng) *TableView {
	rows := make([]map[string]interface{}, 0, 10)
	for i := 0; i < 10; i++ {
		rows = append(rows, map[string]interface{}{
			"name":   r.pick([]string{"应用日志采集", "中间件日志", "系统syslog", "容器stdout", "审计日志", "网络流量"}),
			"type":   r.pick([]string{"Filebeat", "Fluentd", "OTel", "Syslog"}),
			"target": r.pick([]string{"ES集群", "Kafka", "对象存储"}),
			"rate":   r.between(1000, 80000),
			"status": r.pick([]string{"采集中", "采集中", "异常"}),
		})
	}
	return &TableView{
		Title:   "采集配置",
		Desc:    "日志采集器与管道配置管理，支持断点续传与限流",
		Summary: []Card{{Label: "采集器", Value: itoa(len(rows)), Color: C_GREEN}, {Label: "在线", Value: itoa(countStatus(rows, "采集中")), Color: C_GREEN2}},
		Columns: []Column{
			{Key: "name", Label: "采集任务", Type: "text"}, {Key: "type", Label: "采集端", Type: "tag"},
			{Key: "target", Label: "输出端", Type: "tag"}, {Key: "rate", Label: "速率(条/s)", Type: "number"},
			{Key: "status", Label: "状态", Type: "status"},
		},
		Rows: rows,
	}
}

func (s *Store) logAnalysisView(r *rng, sys []sysState) *TableView {
	errRate := r.f() * 3
	rows := make([]map[string]interface{}, 0, 12)
	for i := 0; i < 12; i++ {
		rows = append(rows, map[string]interface{}{
			"svc":     pickSys(r, sys).name,
			"total":   r.between(10000, 900000),
			"err":     r.between(10, 5000),
			"errRate": fmt.Sprintf("%.2f", r.f()*4),
			"p99":     r.between(20, 800),
			"trend":   r.pick([]string{"▲ 上升", "▼ 下降", "持平"}),
		})
	}
	return &TableView{
		Title: "日志分析",
		Desc: "基于日志的错误率 / 延迟 / 调用链分析，自动识别异常服务",
		Summary: []Card{
			{Label: "平均错误率", Value: fmt.Sprintf("%.2f", errRate), Unit: "%", Color: C_RED},
			{Label: "异常服务", Value: itoa(countStatus(rows, "▲ 上升")), Color: C_ORANGE},
			{Label: "P99 均值", Value: itoa(avgInt(rows, "p99")), Unit: "ms", Color: C_BLUE},
		},
		Charts: []ChartSpec{{Type: "bar", Title: "各服务错误率(%)", Unit: "%", Data: func() []ChartItem {
			out := make([]ChartItem, 0, len(rows))
			for _, x := range rows {
				f := 0.0
				fmt.Sscanf(x["errRate"].(string), "%f", &f)
				out = append(out, ChartItem{Label: x["svc"].(string), Value: f, Color: C_RED})
			}
			return out
		}()}},
		Columns: []Column{
			{Key: "svc", Label: "服务", Type: "text"}, {Key: "total", Label: "日志量", Type: "number"},
			{Key: "err", Label: "错误数", Type: "number"}, {Key: "errRate", Label: "错误率", Type: "percent"},
			{Key: "p99", Label: "P99(ms)", Type: "number"}, {Key: "trend", Label: "趋势", Type: "tag"},
		},
		Rows: rows,
	}
}

func (s *Store) logArchiveView(r *rng) *TableView {
	rows := make([]map[string]interface{}, 0, 10)
	for i := 0; i < 10; i++ {
		rows = append(rows, map[string]interface{}{
			"period": time.Now().AddDate(0, 0, -i*7).Format("2006-W") + "周",
			"size":   fmt.Sprintf("%.1f", float64(r.between(20, 200))/10),
			"unit":   "GB",
			"store":  r.pick([]string{"对象存储", "冷归档", "磁带库"}),
			"expire": time.Now().AddDate(0, r.between(3, 24), 0).Format("2006-01-02"),
		})
	}
	return &TableView{
		Title:   "归档审计",
		Desc:    "日志生命周期与合规归档管理，满足等保与审计留存要求",
		Summary: []Card{{Label: "归档总量", Value: "2.4", Unit: "TB", Color: C_BLUE}, {Label: "留存周期", Value: "365", Unit: "天", Color: C_GREEN}},
		Columns: []Column{
			{Key: "period", Label: "周期", Type: "text"}, {Key: "size", Label: "大小", Type: "number"},
			{Key: "unit", Label: "单位", Type: "tag"}, {Key: "store", Label: "存储介质", Type: "tag"},
			{Key: "expire", Label: "到期日", Type: "time"},
		},
		Rows: rows,
	}
}

// ==================== 指标管理 ====================

func (s *Store) metricOverviewView(r *rng, sys []sysState) *TableView {
	byDept := map[string]int{}
	for _, x := range sys {
		byDept[x.dept] += x.metrics
	}
	deptChart := make([]ChartItem, 0, len(byDept))
	for _, d := range departments {
		if byDept[d] > 0 {
			deptChart = append(deptChart, ChartItem{Label: d, Value: float64(byDept[d]), Color: C_GREEN})
		}
	}
	return &TableView{
		Title: "指标总览",
		Desc:  "统一指标语义层：一次定义、处处复用，覆盖 65 套系统核心运行指标",
		Summary: []Card{
			{Label: "指标总数", Value: itoa(totalMetrics(sys)), Color: C_GREEN},
			{Label: "今日采集", Value: itoa(r.between(5000, 20000)), Unit: "万点", Color: C_BLUE},
			{Label: "异常指标", Value: itoa(r.between(3, 30)), Color: C_RED},
			{Label: "采集健康率", Value: fmt.Sprintf("%.2f", r.f()*1+98.5), Unit: "%", Color: C_GREEN2},
		},
		Charts: []ChartSpec{
			{Type: "donut", Title: "各部门指标分布", Data: deptChart},
			{Type: "line", Title: "近 12 点采集量(万点)", Unit: "万", Data: lineData(r, 12, 30, 120)},
		},
		Columns: []Column{},
		Rows:    []map[string]interface{}{},
	}
}

func (s *Store) metricManageView(r *rng, sys []sysState) *TableView {
	units := []string{"%", "ms", "次", "个", "MB/s", "计数"}
	rows := make([]map[string]interface{}, 0, 40)
	names := []string{"CPU利用率", "内存使用率", "接口成功率", "P99延迟", "交易量", "活跃用户数", "队列深度", "磁盘水位", "线程数", "错误率"}
	for i := 0; i < 40; i++ {
		rows = append(rows, map[string]interface{}{
			"name":    fmt.Sprintf("%s_%03d", r.pick(names), i),
			"cnname":  r.pick(names),
			"sys":     pickSys(r, sys).name,
			"unit":    r.pick(units),
			"def":     "基于 Bronze 层原始指标，按系统+时间窗口聚合计算（口径唯一）",
			"thresh":  r.pick([]string{">90% 告警", "<99% 告警", ">300ms 告警", "=0 告警"}),
			"owner":   r.pick([]string{"张开发", "赵敏", "陈强"}),
			"updated": time.Now().Add(-time.Duration(r.between(1, 60)) * 24 * time.Hour).Format("2006-01-02"),
		})
	}
	return &TableView{
		Title: "指标管理（口径中心）",
		Desc:  "指标口径统一定义与版本管理，杜绝报表间口径漂移；覆盖 6,157 项指标",
		Summary: []Card{
			{Label: "指标总数", Value: itoa(totalMetrics(sys)), Color: C_GREEN},
			{Label: "已定口径", Value: "100", Unit: "%", Color: C_GREEN2},
			{Label: "有阈值", Value: itoa(r.between(4000, 6000)), Color: C_BLUE},
			{Label: "本月新增", Value: itoa(r.between(20, 200)), Color: C_PURPLE},
		},
		Columns: []Column{
			{Key: "name", Label: "指标编码", Type: "text"}, {Key: "cnname", Label: "指标名称", Type: "text"},
			{Key: "sys", Label: "归属系统", Type: "text"}, {Key: "unit", Label: "单位", Type: "tag"},
			{Key: "def", Label: "口径定义", Type: "text"}, {Key: "thresh", Label: "阈值", Type: "text"},
			{Key: "owner", Label: "负责人", Type: "text"}, {Key: "updated", Label: "更新", Type: "time"},
		},
		Rows: rows,
	}
}

func (s *Store) metricTrendView(r *rng) *TableView {
	return &TableView{
		Title: "指标趋势",
		Desc:  "关键指标时序趋势分析，支持同比 / 环比与异常标注",
		Summary: []Card{
			{Label: "监控指标", Value: itoa(r.between(20, 80)), Color: C_GREEN},
			{Label: "异常点", Value: itoa(r.between(0, 12)), Color: C_RED},
		},
		Charts: []ChartSpec{
			{Type: "line", Title: "告警数量(近12点)", Unit: "条", Data: lineData(r, 12, 20, 120)},
			{Type: "line", Title: "系统平均CPU(%)", Unit: "%", Data: lineData(r, 12, 30, 80)},
			{Type: "line", Title: "核心交易成功率(%)", Unit: "%", Data: lineData(r, 12, 98.5, 99.9)},
		},
		Columns: []Column{},
		Rows:    []map[string]interface{}{},
	}
}

func (s *Store) metricBoardView(r *rng, sys []sysState) *TableView {
	t10 := top10ByAlerts(sys)
	board := make([]ChartItem, 0, len(t10))
	for _, x := range t10 {
		board = append(board, ChartItem{Label: x.name, Value: float64(x.alerts), Color: C_GREEN})
	}
	rows := make([]map[string]interface{}, 0, 8)
	for _, x := range t10[:8] {
		rows = append(rows, map[string]interface{}{
			"kpi":     x.name + " 告警数",
			"value":   x.alerts,
			"target":  "<=10",
			"status":  map[string]string{"正常": "达标", "亚健康": "关注", "严重": "超标"}[x.status],
			"updated": time.Now().Add(-time.Duration(r.between(1, 60)) * time.Minute).Format("2006-01-02 15:04"),
		})
	}
	return &TableView{
		Title: "指标看板",
		Desc:  "核心 KPI 看板，红黄绿三色达标状态一目了然",
		Summary: []Card{
			{Label: "看板指标", Value: "8", Color: C_GREEN},
			{Label: "达标", Value: itoa(countStatus(rows, "达标")), Color: C_GREEN2},
			{Label: "超标", Value: itoa(countStatus(rows, "超标")), Color: C_RED},
		},
		Charts:  []ChartSpec{{Type: "bar", Title: "TOP 系统告警看板", Unit: "条", Data: board}},
		Columns: []Column{
			{Key: "kpi", Label: "KPI", Type: "text"}, {Key: "value", Label: "当前值", Type: "number"},
			{Key: "target", Label: "目标", Type: "text"}, {Key: "status", Label: "状态", Type: "status"},
			{Key: "updated", Label: "更新时间", Type: "time"},
		},
		Rows: rows,
	}
}

// ==================== CMDB ====================

func (s *Store) cmdbAssetsView(r *rng, sys []sysState) *TableView {
	envs := []string{"生产", "生产", "灾备", "测试"}
	rows := make([]map[string]interface{}, 0, len(sys))
	for _, x := range sys {
		rows = append(rows, map[string]interface{}{
			"name":   x.name,
			"type":   r.pick([]string{"应用", "数据库", "中间件", "主机", "网络设备"}),
			"env":    r.pick(envs),
			"dept":   x.dept,
			"ip":     fmt.Sprintf("10.%d.%d.%d", r.between(0, 50), r.between(0, 255), r.between(2, 254)),
			"owner":  x.owner,
			"status": x.status,
			"alerts": x.alerts,
		})
	}
	envCount := map[string]int{}
	for _, x := range sys {
		_ = x
	}
	for _, row := range rows {
		envCount[row["env"].(string)]++
	}
	envChart := make([]ChartItem, 0, len(envCount))
	for k, v := range envCount {
		envChart = append(envChart, ChartItem{Label: k, Value: float64(v), Color: C_BLUE})
	}
	return &TableView{
		Title: "资产配置",
		Desc:  "配置管理数据库：IT 资产全生命周期纳管与关联关系",
		Summary: []Card{
			{Label: "资产总数", Value: itoa(len(rows)), Color: C_GREEN},
			{Label: "生产环境", Value: itoa(envCount["生产"]), Color: C_BLUE},
			{Label: "异常资产", Value: itoa(countStatus(rows, "严重") + countStatus(rows, "亚健康")), Color: C_ORANGE},
		},
		Charts:  []ChartSpec{{Type: "donut", Title: "环境分布", Data: envChart}},
		Columns: []Column{
			{Key: "name", Label: "资产名称", Type: "text"}, {Key: "type", Label: "类型", Type: "tag"},
			{Key: "env", Label: "环境", Type: "tag"}, {Key: "dept", Label: "部门", Type: "tag"},
			{Key: "ip", Label: "IP", Type: "text"}, {Key: "owner", Label: "负责人", Type: "text"},
			{Key: "status", Label: "状态", Type: "status"}, {Key: "alerts", Label: "关联告警", Type: "number"},
		},
		Rows: rows,
	}
}

func (s *Store) cmdbTopologyView(r *rng, sys []sysState) *TableView {
	rows := make([]map[string]interface{}, 0, 16)
	for i := 0; i < 16; i++ {
		a := pickSys(r, sys)
		b := pickSys(r, sys)
		rows = append(rows, map[string]interface{}{
			"up":       a.name,
			"down":     b.name,
			"rel":      r.pick([]string{"调用", "依赖", "数据同步", "消息订阅", "主备"}),
			"protocol": r.pick([]string{"HTTP", "RPC", "JDBC", "Kafka", "FTP"}),
			"calls":    r.between(100, 90000),
			"status":   r.pick([]string{"正常", "正常", "延迟升高"}),
		})
	}
	return &TableView{
		Title:   "关系拓扑",
		Desc:    "资产间调用 / 依赖 / 数据关系拓扑，支撑影响分析与故障溯源",
		Summary: []Card{{Label: "关系边", Value: itoa(len(rows)), Color: C_GREEN}, {Label: "异常边", Value: itoa(countStatus(rows, "延迟升高")), Color: C_ORANGE}},
		Columns: []Column{
			{Key: "up", Label: "上游", Type: "text"}, {Key: "down", Label: "下游", Type: "text"},
			{Key: "rel", Label: "关系", Type: "tag"}, {Key: "protocol", Label: "协议", Type: "tag"},
			{Key: "calls", Label: "调用量", Type: "number"}, {Key: "status", Label: "状态", Type: "status"},
		},
		Rows: rows,
	}
}

func (s *Store) cmdbChangesView(r *rng, sys []sysState) *TableView {
	rows := make([]map[string]interface{}, 0, 14)
	for i := 0; i < 14; i++ {
		rows = append(rows, map[string]interface{}{
			"cid":    "CHG-" + itoa(5000+i),
			"sys":    pickSys(r, sys).name,
			"type":   r.pick([]string{"配置变更", "版本发布", "扩容", "网络调整", "权限变更"}),
			"applier": r.pick([]string{"张开发", "李运维", "赵敏", "陈强"}),
			"time":   time.Now().Add(-time.Duration(r.between(1, 3000)) * time.Minute).Format("2006-01-02 15:04"),
			"status": r.pick([]string{"已完成", "审批中", "已回滚", "执行中"}),
		})
	}
	return &TableView{
		Title:   "变更记录",
		Desc:    "IT 变更工单与发布记录，关联告警回溯，支撑变更影响评估",
		Summary: []Card{{Label: "变更单", Value: itoa(len(rows)), Color: C_GREEN}, {Label: "审批中", Value: itoa(countStatus(rows, "审批中")), Color: C_ORANGE}},
		Columns: []Column{
			{Key: "cid", Label: "变更单号", Type: "text"}, {Key: "sys", Label: "系统", Type: "text"},
			{Key: "type", Label: "类型", Type: "tag"}, {Key: "applier", Label: "申请人", Type: "text"},
			{Key: "time", Label: "时间", Type: "time"}, {Key: "status", Label: "状态", Type: "status"},
		},
		Rows: rows,
	}
}

func (s *Store) cmdbAppmapView(r *rng, sys []sysState) *TableView {
	domains := []string{"渠道域", "产品域", "交易域", "数据域", "管理域"}
	rows := make([]map[string]interface{}, 0, 10)
	for i := 0; i < 10; i++ {
		apps := r.between(3, 18)
		rows = append(rows, map[string]interface{}{
			"domain":  r.pick(domains),
			"apps":    apps,
			"deps":    r.between(apps, apps*4),
			"alerts":  r.between(0, 40),
			"health":  fmt.Sprintf("%d", r.between(70, 99)),
		})
	}
	return &TableView{
		Title:   "应用拓扑",
		Desc:    "按业务域聚合的应用拓扑视图，宏观掌握域间依赖与健康",
		Summary: []Card{{Label: "业务域", Value: itoa(len(rows)), Color: C_GREEN}, {Label: "应用总数", Value: itoa(sumInt(rows, "apps")), Color: C_BLUE}},
		Columns: []Column{
			{Key: "domain", Label: "业务域", Type: "text"}, {Key: "apps", Label: "应用数", Type: "number"},
			{Key: "deps", Label: "依赖边", Type: "number"}, {Key: "alerts", Label: "告警数", Type: "number"},
			{Key: "health", Label: "健康分", Type: "percent"},
		},
		Rows: rows,
	}
}

// ==================== 报表中心 ====================

func (s *Store) reportMonthlyAlertView(r *rng, sys []sysState) *TableView {
	rows := make([]map[string]interface{}, 0, len(sys))
	var total, closed int
	for _, x := range sys {
		closed0 := int(float64(x.alerts) * (r.f()*0.3 + 0.6))
		total += x.alerts
		closed += closed0
		rows = append(rows, map[string]interface{}{
			"system": x.name, "dept": x.dept, "total": x.alerts,
			"crit": r.between(0, 5), "major": r.between(0, 15), "closed": closed0,
			"rate": fmt.Sprintf("%.1f", 100*float64(closed0)/float64(x.alerts)),
		})
	}
	return &TableView{
		Title: "月度告警报表",
		Desc:  "按月汇总的各系统告警量与闭环情况，用于月度运维汇报",
		Summary: []Card{
			{Label: "月度告警总量", Value: itoa(total), Color: C_RED},
			{Label: "已闭环", Value: itoa(closed), Color: C_GREEN2},
			{Label: "闭环率", Value: fmt.Sprintf("%.1f", 100*float64(closed)/float64(total)), Unit: "%", Color: C_GREEN},
			{Label: "平均MTTR", Value: itoa(r.between(8, 40)), Unit: "min", Color: C_BLUE},
		},
		Columns: []Column{
			{Key: "system", Label: "业务系统", Type: "text"}, {Key: "dept", Label: "部门", Type: "tag"},
			{Key: "total", Label: "告警总数", Type: "number"}, {Key: "crit", Label: "紧急", Type: "number"},
			{Key: "major", Label: "重要", Type: "number"}, {Key: "closed", Label: "已闭环", Type: "number"},
			{Key: "rate", Label: "闭环率", Type: "percent"},
		},
		Rows: rows,
	}
}

func (s *Store) reportSystemAccessView(r *rng, sys []sysState) *TableView {
	rows := make([]map[string]interface{}, 0, len(sys))
	// 模拟真实项目：63/65 已接入，2 套接入中
	done := 0
	for i, x := range sys {
		st := "已接入"
		if i >= len(sys)-2 {
			st = "接入中"
		}
		if st == "已接入" {
			done++
		}
		rows = append(rows, map[string]interface{}{
			"system": x.name, "dept": x.dept, "status": st,
			"date":  time.Now().AddDate(0, 0, -r.between(1, 200)).Format("2006-01-02"),
			"metrics": x.metrics, "last": time.Now().Add(-time.Duration(r.between(1, 240)) * time.Minute).Format("2006-01-02 15:04"),
		})
	}
	return &TableView{
		Title: "系统接入报表",
		Desc:  "业务系统接入进度与指标纳管情况，对接部门级对接推进",
		Summary: []Card{
			{Label: "系统总数", Value: itoa(len(sys)), Color: C_GREEN},
			{Label: "已接入", Value: itoa(done), Color: C_GREEN2},
			{Label: "接入中", Value: itoa(len(sys) - done), Color: C_ORANGE},
			{Label: "接入率", Value: fmt.Sprintf("%.1f", 100*float64(done)/float64(len(sys))), Unit: "%", Color: C_BLUE},
		},
		Columns: []Column{
			{Key: "system", Label: "业务系统", Type: "text"}, {Key: "dept", Label: "部门", Type: "tag"},
			{Key: "status", Label: "接入状态", Type: "status"}, {Key: "date", Label: "接入日期", Type: "time"},
			{Key: "metrics", Label: "纳管指标", Type: "number"}, {Key: "last", Label: "最近同步", Type: "time"},
		},
		Rows: rows,
	}
}

func (s *Store) reportHealthView(r *rng, sys []sysState) *TableView {
	byDept := map[string][]sysState{}
	for _, x := range sys {
		byDept[x.dept] = append(byDept[x.dept], x)
	}
	rows := make([]map[string]interface{}, 0, len(byDept))
	chart := make([]ChartItem, 0, len(byDept))
	for _, d := range departments {
		group := byDept[d]
		if len(group) == 0 {
			continue
		}
		sumH, sumA := 0.0, 0
		for _, x := range group {
			sumH += x.health
			sumA += x.alerts
		}
		avg := sumH / float64(len(group))
		level := "优"
		if avg < 75 {
			level = "差"
		} else if avg < 90 {
			level = "良"
		}
		rows = append(rows, map[string]interface{}{
			"dept": d, "systems": len(group), "avgHealth": fmt.Sprintf("%.1f", avg),
			"alerts": sumA, "level": level,
		})
		chart = append(chart, ChartItem{Label: d, Value: avg, Color: C_GREEN})
	}
	return &TableView{
		Title: "健康度报表",
		Desc:  "按部门聚合的系统健康度评估，支撑部门级运维考核",
		Summary: []Card{
			{Label: "覆盖部门", Value: itoa(len(rows)), Color: C_GREEN},
			{Label: "平均健康分", Value: fmt.Sprintf("%.1f", avgFloat(rows, "avgHealth")), Color: C_BLUE},
			{Label: "优/良部门", Value: itoa(countStatus(rows, "优") + countStatus(rows, "良")), Color: C_GREEN2},
		},
		Charts:  []ChartSpec{{Type: "bar", Title: "各部门平均健康分", Unit: "分", Data: chart}},
		Columns: []Column{
			{Key: "dept", Label: "部门", Type: "tag"}, {Key: "systems", Label: "系统数", Type: "number"},
			{Key: "avgHealth", Label: "平均健康分", Type: "percent"}, {Key: "alerts", Label: "告警数", Type: "number"},
			{Key: "level", Label: "健康等级", Type: "status"},
		},
		Rows: rows,
	}
}

// ==================== 平台监控（对数据平台自身的监控） ====================

func (s *Store) pmJobsView(r *rng) *TableView {
	jobTypes2 := []string{"数据集成-全量", "数据集成-增量", "DAG工作流", "质量校验", "指标计算", "数据推送", "血缘采集"}
	rows := make([]map[string]interface{}, 0, 25)
	for i := 0; i < 25; i++ {
		st := r.pick([]string{"运行中", "成功", "成功", "失败", "排队中"})
		rows = append(rows, map[string]interface{}{
			"id": "JOB-" + itoa(1000+i), "type": r.pick(jobTypes2),
			"name": r.pick(postSystemNames) + " 加工", "status": st,
			"progress": r.between(0, 100), "duration": r.between(1, 60),
			"owner": r.pick([]string{"集成调度", "计算引擎", "治理服务"}),
			"start": time.Now().Add(-time.Duration(r.between(1, 600)) * time.Minute).Format("2006-01-02 15:04"),
		})
	}
	return &TableView{
		Title: "任务监控",
		Desc: "数据平台自身调度任务的统一观测，含失败重试与基线预警",
		Summary: []Card{
			{Label: "运行中", Value: itoa(countStatus(rows, "运行中")), Color: C_BLUE},
			{Label: "排队中", Value: itoa(countStatus(rows, "排队中")), Color: C_ORANGE},
			{Label: "失败", Value: itoa(countStatus(rows, "失败")), Color: C_RED},
			{Label: "今日实例", Value: itoa(r.between(300, 1200)), Color: C_GREEN},
		},
		Columns: []Column{
			{Key: "id", Label: "任务ID", Type: "text"}, {Key: "type", Label: "类型", Type: "tag"},
			{Key: "name", Label: "名称", Type: "text"}, {Key: "status", Label: "状态", Type: "status"},
			{Key: "progress", Label: "进度", Type: "percent"}, {Key: "duration", Label: "耗时(min)", Type: "number"},
			{Key: "owner", Label: "组件", Type: "text"}, {Key: "start", Label: "开始时间", Type: "time"},
		},
		Rows: rows,
	}
}

func (s *Store) pmComponentsView(r *rng) *TableView {
	compRows := make([]map[string]interface{}, 0, len(components))
	healthy := 0
	for _, c := range components {
		st := r.pick([]string{"健康", "健康", "健康", "降级", "异常"})
		if st == "健康" {
			healthy++
		}
		compRows = append(compRows, map[string]interface{}{
			"comp": c, "status": st, "inst": r.between(1, 12), "cpu": r.between(10, 85),
			"mem": r.between(20, 80), "latency": r.between(5, 200), "ver": r.pick([]string{"v2.3.1", "v2.3.0", "v2.2.5"}),
		})
	}
	return &TableView{
		Title: "组件健康",
		Desc: "数据平台核心组件健康巡检：API网关 / 调度 / 计算 / 存储 / 治理 / 消息等",
		Summary: []Card{
			{Label: "组件数", Value: itoa(len(compRows)), Color: C_GREEN},
			{Label: "健康率", Value: fmt.Sprintf("%.0f", 100*float64(healthy)/float64(len(compRows))), Unit: "%", Color: C_GREEN2},
			{Label: "异常", Value: itoa(len(compRows) - healthy), Color: C_RED},
		},
		Charts: []ChartSpec{{Type: "donut", Title: "组件健康分布", Data: []ChartItem{
			{Label: "健康", Value: float64(healthy), Color: C_GREEN},
			{Label: "降级/异常", Value: float64(len(compRows) - healthy), Color: C_ORANGE},
		}}},
		Columns: []Column{
			{Key: "comp", Label: "组件", Type: "text"}, {Key: "status", Label: "状态", Type: "status"},
			{Key: "inst", Label: "实例数", Type: "number"}, {Key: "cpu", Label: "CPU%", Type: "percent"},
			{Key: "mem", Label: "内存%", Type: "percent"}, {Key: "latency", Label: "延迟(ms)", Type: "number"},
			{Key: "ver", Label: "版本", Type: "text"},
		},
		Rows: compRows,
	}
}

func (s *Store) pmLogsView(r *rng) *TableView {
	msgs := []string{"调度器心跳正常", "Flink 作业反压恢复", "Iceberg compaction 完成", "元数据同步延迟 2s",
		"API 网关限流触发", "质量门禁拦截一次发布", "Kafka 消费滞后恢复", "节点 CPU 峰值 92%",
		"备份任务完成", "权限变更审批通过", "对象存储配额 80%", "血缘采集完成 1,204 表"}
	rows := make([]map[string]interface{}, 0, 30)
	for i := 0; i < 30; i++ {
		rows = append(rows, map[string]interface{}{
			"time":   time.Now().Add(-time.Duration(r.between(1, 1440)) * time.Minute).Format("2006-01-02 15:04:05"),
			"level":  r.pick([]string{"INFO", "INFO", "WARN", "ERROR"}),
			"comp":   r.pick(components),
			"msg":    r.pick(msgs),
			"host":   fmt.Sprintf("platform-%02d", r.between(1, 16)),
		})
	}
	return &TableView{
		Title: "运行日志",
		Desc: "数据平台自身的运行日志，对接统一日志中心，支撑平台自运维",
		Summary: []Card{
			{Label: "今日日志", Value: itoa(r.between(50000, 300000)), Unit: "条", Color: C_BLUE},
			{Label: "ERROR", Value: itoa(countStatus(rows, "ERROR")), Color: C_RED},
			{Label: "WARN", Value: itoa(countStatus(rows, "WARN")), Color: C_ORANGE},
		},
		Columns: []Column{
			{Key: "time", Label: "时间", Type: "time"}, {Key: "level", Label: "级别", Type: "status"},
			{Key: "comp", Label: "组件", Type: "tag"}, {Key: "msg", Label: "内容", Type: "text"},
			{Key: "host", Label: "主机", Type: "tag"},
		},
		Rows: rows,
	}
}

// ==================== 小工具 ====================

func sumInt(rows []map[string]interface{}, key string) int {
	t := 0
	for _, r := range rows {
		if v, ok := r[key].(int); ok {
			t += v
		}
	}
	return t
}
func avgFloat(rows []map[string]interface{}, key string) float64 {
	if len(rows) == 0 {
		return 0
	}
	t := 0.0
	for _, r := range rows {
		if v, ok := r[key].(string); ok {
			f := 0.0
			fmt.Sscanf(v, "%f", &f)
			t += f
		}
	}
	return t / float64(len(rows))
}
