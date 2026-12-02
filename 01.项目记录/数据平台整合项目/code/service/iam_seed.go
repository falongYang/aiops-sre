package main

import (
	"fmt"
	"math"
	"sort"
	"strings"
	"time"
)

// ===== 调色板（企业绿主题） =====
const (
	C_GREEN  = "#009B4D"
	C_GREEN2 = "#00B25C"
	C_BLUE   = "#2F6FED"
	C_ORANGE = "#F5A623"
	C_RED    = "#E24A4A"
	C_PURPLE = "#7B61FF"
	C_GREY   = "#9AA5B1"
	C_TEAL   = "#13B5B1"
)

// ===== 确定性随机（保证每次启动数据一致，便于演示与验收） =====
type rng struct{ s uint64 }

func newRNG(seed string) *rng {
	var h uint64 = 1469598103934665603
	for i := 0; i < len(seed); i++ {
		h ^= uint64(seed[i])
		h *= 1099511628211
	}
	return &rng{s: h}
}
func (r *rng) f() float64 {
	r.s = r.s*6364136223846793005 + 1442695040888963407
	return float64(int64(r.s>>11)) / float64(1<<53)
}
func (r *rng) i(n int) int { return int(r.f() * float64(n)) }
func (r *rng) pick(s []string) string {
	if len(s) == 0 {
		return ""
	}
	return s[r.i(len(s))]
}
func (r *rng) between(a, b int) int {
	if b < a {
		return a
	}
	return a + r.i(b-a+1)
}

// ===== 种子：租户 / 角色 / 用户 =====

func (s *Store) seed() {
	now := time.Now().Format(time.RFC3339)
	s.db.Tenants = []Tenant{
		{ID: "t-post", Name: "中国企业集团（总部）", Code: "POST-HQ", Plan: "enterprise", Status: "active", CreatedAt: now},
		{ID: "t-prov-a", Name: "省分公司A", Code: "PROV-A", Plan: "standard", Status: "active", CreatedAt: now},
		{ID: "t-ext-b", Name: "外部合作租户B", Code: "EXT-B", Plan: "standard", Status: "active", CreatedAt: now},
	}
	// 权限约定：模块级网关用 <mod>:view；子菜单用 <mod>:<sub>:view；<mod>:* 表示模块下全部子菜单。
	s.db.Roles = []Role{
		{ID: "role-admin", Name: "平台管理员", TenantID: "", Permissions: []string{"*"}, Builtin: true, Desc: "拥有平台全部权限，含租户管理"},
		{ID: "role-tenant-admin", Name: "租户管理员", TenantID: "", Builtin: true, Desc: "管理本租户内用户/角色/审计，不可管理租户",
			Permissions: []string{"workbench:view", "workbench:*",
				"alert:view", "alert:*", "log:view", "log:*", "metric:view", "metric:*", "cmdb:view", "cmdb:*",
				"screen:view", "screen:*", "report:view", "report:*", "pm:view", "pm:*", "portal:view",
				"sys:view", "sys:user:*", "sys:tenant:view", "sys:role:*", "sys:audit:*"}},
		{ID: "role-developer", Name: "数据开发", TenantID: "", Builtin: true, Desc: "告警/日志/指标/CMDB/报表/平台监控全功能（系统只读）",
			Permissions: []string{"workbench:view", "workbench:*",
				"alert:view", "alert:*", "log:view", "log:*", "metric:view", "metric:*", "cmdb:view", "cmdb:*",
				"screen:view", "screen:*", "report:view", "report:*", "pm:view", "pm:*",
				"sys:view", "sys:user:view", "sys:role:view", "sys:audit:view"}},
		{ID: "role-operator", Name: "运维运营", TenantID: "", Builtin: true, Desc: "运维运营：告警/日志/CMDB/大屏/报表/平台监控全功能，指标看板只读",
			Permissions: []string{"workbench:view", "workbench:*",
				"alert:view", "alert:*", "log:view", "log:*", "cmdb:view", "cmdb:*",
				"screen:view", "screen:*", "report:view", "report:*", "pm:view", "pm:*",
				"metric:view", "metric:overview:view", "metric:board:view", "metric:trend:view",
				"sys:view", "sys:user:view", "sys:role:view", "sys:audit:view"}},
		{ID: "role-viewer", Name: "只读访客", TenantID: "", Builtin: true, Desc: "全部模块只读",
			Permissions: []string{"workbench:view", "workbench:*",
				"alert:view", "alert:*", "log:view", "log:*", "metric:view", "metric:*", "cmdb:view", "cmdb:*",
				"screen:view", "screen:*", "report:view", "report:*", "pm:view", "pm:*",
				"sys:view", "sys:user:view", "sys:role:view", "sys:audit:view"}},
	}
	mk := func(user, disp, pw, tid string, roles []string, email, phone string) User {
		salt, hash := hashPassword(pw)
		return User{ID: "u-" + user, Username: user, DisplayName: disp, Password: hash, Salt: salt,
			TenantID: tid, Roles: roles, Email: email, Phone: phone, Status: "active", CreatedAt: now}
	}
	s.db.Users = []User{
		mk("admin", "平台管理员", "Admin@123", "*", []string{"role-admin"}, "admin@post.com", "13800000000"),
		mk("post_admin", "企业总部管理员", "Admin@123", "t-post", []string{"role-tenant-admin"}, "admin@post.com", "13800000001"),
		mk("dev_zhang", "张开发", "Dev@123", "t-post", []string{"role-developer"}, "zhang@post.com", "13800000002"),
		mk("ops_li", "李运维", "Ops@123", "t-post", []string{"role-operator"}, "li@post.com", "13800000003"),
		mk("viewer_wang", "王访客", "View@123", "t-post", []string{"role-viewer"}, "wang@post.com", "13800000004"),
		mk("prov_admin", "省分A管理员", "Admin@123", "t-prov-a", []string{"role-tenant-admin"}, "a@post.com", "13800000005"),
		mk("ext_user", "外部B访客", "View@123", "t-ext-b", []string{"role-viewer"}, "b@ext.com", "13800000006"),
	}
	s.db.Seeded = true
}

// ===== 名称池 =====

var postSystemNames = []string{
	"客户管理系统", "订单处理中心", "邮务营业系统", "金融前置系统", "储蓄核心系统", "信贷管理系统", "清算对账系统",
	"网点终端系统", "智能柜员机", "短信平台", "邮件跟踪系统", "投递调度系统", "仓储管理系统", "运输调度系统",
	"车辆监控系统", "人力资源系统", "财务核算系统", "预算管理系统", "资产管理信息系统", "OA办公系统",
	"统一身份认证", "电子印章系统", "知识库系统", "呼叫中心系统", "客服工单系统", "营销活动系统", "会员积分系统",
	"电商商城系统", "支付网关", "风控决策引擎", "反欺诈系统", "数据交换平台", "ETL调度平台", "元数据管理系统",
	"主数据管理", "指标管理平台", "报表分析系统", "大屏可视化", "日志采集系统", "监控告警平台", "配置管理中心",
	"流程引擎", "电子合同系统", "发票管理系统", "税务申报系统", "供应链系统", "采购管理系统", "合同管理系统",
	"审计管理系统", "合规管理系统", "权限审计系统", "安全运营中心", "漏洞扫描系统", "堡垒机系统", "备份恢复系统",
	"容灾演练系统", "容量规划系统", "云平台管理", "容器编排平台", "中间件管控", "数据库管控", "消息中间件",
	"缓存集群管理", "对象存储管理", "大数据平台", "实时计算平台", "机器学习平台", "数据服务平台", "开放接口平台",
}
var departments = []string{"企业应用部", "数据平台部", "管理员应用部", "基础平台部", "运行中心"}
var components = []string{"API网关", "集成调度", "计算引擎(Spark)", "流处理(Flink)", "存储引擎(Iceberg)",
	"治理服务", "元数据中心", "消息队列(Kafka)", "对象存储(OSS)"}

// ===== 视图构建 =====

func (s *Store) buildAllViews() {
	s.views = map[string]map[string]*TableView{}
	for _, t := range s.db.Tenants {
		scale := 65
		switch t.ID {
		case "t-prov-a":
			scale = 15
		case "t-ext-b":
			scale = 8
		}
		m := s.buildTenantViews(t.ID, scale)
		s.views[t.ID] = m
	}
}

func (s *Store) buildTenantViews(tenantID string, n int) map[string]*TableView {
	r := newRNG(tenantID)
	sysState := s.buildSysState(r, n)
	m := map[string]*TableView{}

	// 告警管理
	m["alert/list"] = s.alertListView(r, sysState)
	m["alert/rule"] = s.alertRuleView(r)
	m["alert/subscribe"] = s.alertSubView(r)
	m["alert/stats"] = s.alertStatsView(r, sysState)
	m["alert/ticket"] = s.alertTicketView(r, sysState)
	// 日志管理
	m["log/search"] = s.logSearchView(r, sysState)
	m["log/collect"] = s.logCollectView(r)
	m["log/analysis"] = s.logAnalysisView(r, sysState)
	m["log/archive"] = s.logArchiveView(r)
	// 指标管理
	m["metric/overview"] = s.metricOverviewView(r, sysState)
	m["metric/manage"] = s.metricManageView(r, sysState)
	m["metric/trend"] = s.metricTrendView(r)
	m["metric/board"] = s.metricBoardView(r, sysState)
	// CMDB
	m["cmdb/assets"] = s.cmdbAssetsView(r, sysState)
	m["cmdb/topology"] = s.cmdbTopologyView(r, sysState)
	m["cmdb/changes"] = s.cmdbChangesView(r, sysState)
	m["cmdb/appmap"] = s.cmdbAppmapView(r, sysState)
	// 报表中心
	m["report/monthlyAlert"] = s.reportMonthlyAlertView(r, sysState)
	m["report/systemAccess"] = s.reportSystemAccessView(r, sysState)
	m["report/health"] = s.reportHealthView(r, sysState)
	// 平台监控（数据平台自身监控）
	m["pm/overview"] = s.monitorOverview(tenantID, r)
	m["pm/jobs"] = s.pmJobsView(r)
	m["pm/resources"] = s.monitorResources(tenantID, r)
	m["pm/components"] = s.pmComponentsView(r)
	m["pm/logs"] = s.pmLogsView(r)
	// 系统管理：操作审计（按租户生成）
	m["system/audit"] = s.auditView(r)
	return m
}

func (s *Store) monitorOverview(tenantID string, r *rng) *TableView {
	compRows := make([]map[string]interface{}, 0, len(components))
	healthy := 0
	for _, c := range components {
		st := r.pick([]string{"健康", "健康", "健康", "降级", "异常"})
		if st == "健康" {
			healthy++
		}
		compRows = append(compRows, map[string]interface{}{
			"comp": c, "status": st, "inst": r.between(1, 12), "cpu": r.between(10, 85),
			"mem": r.between(20, 80), "latency": r.between(5, 200),
			"ver": r.pick([]string{"v2.3.1", "v2.3.0", "v2.2.5"}),
		})
	}
	return &TableView{
		Title: "平台总览", Desc: "数据平台自身的可观测总览：组件健康、资源水位、任务与告警态势",
		Summary: []Card{
			{Label: "组件健康率", Value: fmt.Sprintf("%.0f", 100*float64(healthy)/float64(len(components))), Unit: "%", Color: C_GREEN},
			{Label: "集群节点", Value: itoa(r.between(8, 32)), Color: C_BLUE},
			{Label: "活跃任务", Value: itoa(r.between(20, 120)), Color: C_PURPLE},
			{Label: "活跃告警", Value: itoa(r.between(1, 12)), Color: C_RED},
		},
		Charts: []ChartSpec{
			{Type: "donut", Title: "组件健康分布", Data: []ChartItem{
				{Label: "健康", Value: float64(healthy), Color: C_GREEN},
				{Label: "降级", Value: float64(len(components) - healthy), Color: C_ORANGE},
			}},
			{Type: "bar", Title: "近 12 点任务吞吐(个/分)", Unit: "个", Data: lineData(r, 12, 30, 120)},
		},
		Columns: []Column{
			{Key: "comp", Label: "组件", Type: "text"}, {Key: "status", Label: "状态", Type: "status"},
			{Key: "inst", Label: "实例数", Type: "number"}, {Key: "cpu", Label: "CPU%", Type: "percent"},
			{Key: "mem", Label: "内存%", Type: "percent"}, {Key: "latency", Label: "延迟(ms)", Type: "number"},
			{Key: "ver", Label: "版本", Type: "text"},
		},
		Rows: compRows,
	}
}

func (s *Store) monitorResources(tenantID string, r *rng) *TableView {
	cpu := float64(r.between(25, 70))
	mem := float64(r.between(40, 75))
	disk := float64(r.between(50, 85))
	return &TableView{
		Title: "资源监控", Desc: "计算/存储/网络资源水位实时观测，支持配额与成本计量",
		Summary: []Card{
			{Label: "CPU 使用率", Value: fmt.Sprintf("%.0f", cpu), Unit: "%", Color: C_BLUE},
			{Label: "内存使用率", Value: fmt.Sprintf("%.0f", mem), Unit: "%", Color: C_PURPLE},
			{Label: "存储水位", Value: fmt.Sprintf("%.0f", disk), Unit: "%", Color: C_TEAL},
			{Label: "本月成本", Value: itoa(r.between(8, 40)), Unit: "万元", Color: C_GREEN},
		},
		Charts: []ChartSpec{
			{Type: "line", Title: "CPU 使用率(%)", Unit: "%", Data: lineData(r, 12, cpu-15, cpu+15)},
			{Type: "line", Title: "内存使用率(%)", Unit: "%", Data: lineData(r, 12, mem-10, mem+10)},
			{Type: "bar", Title: "各组件存储占比(%)", Unit: "%", Data: []ChartItem{
				{Label: "Iceberg", Value: disk, Color: C_TEAL},
				{Label: "Kafka", Value: float64(r.between(20, 60)), Color: C_BLUE},
				{Label: "OSS", Value: float64(r.between(30, 70)), Color: C_GREEN},
				{Label: "日志", Value: float64(r.between(10, 40)), Color: C_PURPLE},
			}},
		},
		Columns: []Column{
			{Key: "pool", Label: "资源池", Type: "text"}, {Key: "type", Label: "类型", Type: "tag"},
			{Key: "used", Label: "已用", Type: "number"}, {Key: "total", Label: "总量", Type: "number"},
			{Key: "pct", Label: "使用率", Type: "percent"}, {Key: "quota", Label: "配额", Type: "text"},
		},
		Rows: []map[string]interface{}{
			{"pool": "计算集群-A", "type": "CPU", "used": int(cpu * 256), "total": 256, "pct": int(cpu), "quota": "按量"},
			{"pool": "计算集群-A", "type": "内存", "used": int(mem * 1024), "total": 1024, "pct": int(mem), "quota": "按量"},
			{"pool": "存储池-Iceberg", "type": "存储", "used": int(disk * 800), "total": 800, "pct": int(disk), "quota": "800TB"},
			{"pool": "消息-Kafka", "type": "存储", "used": r.between(20, 60), "total": 100, "pct": r.between(20, 60), "quota": "100TB"},
		},
	}
}

// ===== 小工具 =====
func countStatus(rows []map[string]interface{}, st string) int {
	c := 0
	for _, r := range rows {
		if r["status"] == st {
			c++
		}
	}
	return c
}
func countWF(rows []map[string]interface{}, st string) int {
	c := 0
	for _, r := range rows {
		if r["status"] == st {
			c++
		}
	}
	return c
}
func countQ(rows []map[string]interface{}, st string) int {
	c := 0
	for _, r := range rows {
		if r["result"] == st {
			c++
		}
	}
	return c
}
func countSev(rows []map[string]interface{}, st string) int {
	c := 0
	for _, r := range rows {
		if r["sev"] == st {
			c++
		}
	}
	return c
}
func avgInt(rows []map[string]interface{}, key string) int {
	if len(rows) == 0 {
		return 0
	}
	s := 0
	for _, r := range rows {
		if v, ok := r[key].(int); ok {
			s += v
		}
	}
	return s / len(rows)
}
func lineData(r *rng, n int, lo, hi float64) []ChartItem {
	out := make([]ChartItem, 0, n)
	for i := 0; i < n; i++ {
		v := lo + r.f()*(hi-lo)
		out = append(out, ChartItem{Label: fmt.Sprintf("T-%d", n-i), Value: math.Round(v*10) / 10, Color: C_GREEN})
	}
	sort.SliceStable(out, func(i, j int) bool { return i < j })
	return out
}

var _ = strings.TrimSpace
