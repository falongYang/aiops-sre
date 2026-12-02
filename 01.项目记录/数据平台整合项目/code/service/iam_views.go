package main

import (
	"fmt"
	"strings"
	"time"
)

func tenantName(s *Store, id string) string {
	if id == "*" {
		return "平台全局"
	}
	for _, t := range s.db.Tenants {
		if t.ID == id {
			return t.Name
		}
	}
	return id
}
func countUsers(s *Store, tid string) int {
	c := 0
	for _, u := range s.db.Users {
		if u.TenantID == tid {
			c++
		}
	}
	return c
}
func boolText(b bool) string {
	if b {
		return "是"
	}
	return "否"
}
func roleScope(r Role) string {
	if r.TenantID == "" {
		return "平台"
	}
	return "租户"
}

// 操作审计视图（按租户生成，满足合规留痕）
func (s *Store) auditView(r *rng) *TableView {
	actions := []string{"登录成功", "创建数据源", "修改同步任务", "发布API", "执行质量校验", "导出资产", "变更权限", "审批订阅", "删除工作流", "修改脱敏策略"}
	targets := []string{"客户管理系统", "告警TOP10 API", "dwd_cust_001", "角色:数据开发", "订阅:财务对账", "数据地图", "安全策略#3", "工作流:日终对账"}
	rows := make([]map[string]interface{}, 0, 24)
	for i := 0; i < 24; i++ {
		rows = append(rows, map[string]interface{}{
			"time":   time.Now().Add(-time.Duration(r.between(1, 3000)) * time.Minute).Format("2006-01-02 15:04"),
			"user":   r.pick([]string{"admin", "post_admin", "dev_zhang", "ops_li", "viewer_wang", "prov_admin"}),
			"action": r.pick(actions),
			"target": r.pick(targets),
			"ip":     fmt.Sprintf("10.%d.%d.%d", r.between(0, 255), r.between(0, 255), r.between(0, 255)),
			"result": r.pick([]string{"成功", "成功", "成功", "失败"}),
		})
	}
	return &TableView{
		Title:   "操作审计",
		Desc:    "全量操作留痕，满足合规审计与可追溯要求",
		Summary: []Card{{Label: "审计记录", Value: itoa(len(rows)), Color: C_GREEN}, {Label: "留存周期", Value: "180", Unit: "天", Color: C_BLUE}},
		Columns: []Column{
			{Key: "time", Label: "时间", Type: "time"}, {Key: "user", Label: "操作用户", Type: "text"},
			{Key: "action", Label: "动作", Type: "tag"}, {Key: "target", Label: "对象", Type: "text"},
			{Key: "ip", Label: "来源IP", Type: "text"}, {Key: "result", Label: "结果", Type: "status"},
		},
		Rows: rows,
	}
}

// 用户管理（按当前用户租户隔离；平台管理员可见全部）
func (s *Store) UsersView(u *User) *TableView {
	s.mu.RLock()
	defer s.mu.RUnlock()
	rows := []map[string]interface{}{}
	for _, us := range s.db.Users {
		if u.TenantID != "*" && us.TenantID != u.TenantID {
			continue
		}
		roleNames := []string{}
		for _, rid := range us.Roles {
			if r := s.role(rid); r != nil {
				roleNames = append(roleNames, r.Name)
			}
		}
		rows = append(rows, map[string]interface{}{
			"user":    us.Username,
			"name":    us.DisplayName,
			"tenant":  tenantName(s, us.TenantID),
			"roles":   strings.Join(roleNames, "、"),
			"email":   us.Email,
			"phone":   us.Phone,
			"status":  us.Status,
			"created": us.CreatedAt[:10],
		})
	}
	return &TableView{
		Title:   "用户管理",
		Desc:    "平台用户与租户归属管理，支持角色绑定与启用停用",
		Summary: []Card{{Label: "用户数", Value: itoa(len(rows)), Color: C_GREEN}, {Label: "活跃", Value: itoa(countStatus(rows, "active")), Color: C_GREEN2}},
		Columns: []Column{
			{Key: "user", Label: "账号", Type: "text"}, {Key: "name", Label: "姓名", Type: "text"},
			{Key: "tenant", Label: "租户", Type: "tag"}, {Key: "roles", Label: "角色", Type: "text"},
			{Key: "email", Label: "邮箱", Type: "text"}, {Key: "phone", Label: "手机", Type: "text"},
			{Key: "status", Label: "状态", Type: "status"}, {Key: "created", Label: "创建日期", Type: "time"},
		},
		Rows: rows,
	}
}

// 租户管理
func (s *Store) TenantsView(u *User) *TableView {
	s.mu.RLock()
	defer s.mu.RUnlock()
	rows := []map[string]interface{}{}
	for _, t := range s.db.Tenants {
		if u.TenantID != "*" && u.TenantID != t.ID {
			continue
		}
		rows = append(rows, map[string]interface{}{
			"name":    t.Name,
			"code":    t.Code,
			"plan":    t.Plan,
			"status":  t.Status,
			"users":   countUsers(s, t.ID),
			"created": t.CreatedAt[:10],
		})
	}
	return &TableView{
		Title:   "租户管理",
		Desc:    "多租户隔离与配额管理，租户间数据、计算、权限完全隔离",
		Summary: []Card{{Label: "租户数", Value: itoa(len(rows)), Color: C_GREEN}, {Label: "企业版", Value: itoa(countStatus(rows, "enterprise")), Color: C_BLUE}},
		Columns: []Column{
			{Key: "name", Label: "租户名称", Type: "text"}, {Key: "code", Label: "编码", Type: "tag"},
			{Key: "plan", Label: "套餐", Type: "tag"}, {Key: "status", Label: "状态", Type: "status"},
			{Key: "users", Label: "用户数", Type: "number"}, {Key: "created", Label: "创建日期", Type: "time"},
		},
		Rows: rows,
	}
}

// 角色权限
func (s *Store) RolesView(u *User) *TableView {
	s.mu.RLock()
	defer s.mu.RUnlock()
	rows := []map[string]interface{}{}
	for _, r := range s.db.Roles {
		if u.TenantID != "*" && r.TenantID != "" && r.TenantID != u.TenantID {
			continue
		}
		rows = append(rows, map[string]interface{}{
			"name":    r.Name,
			"builtin": boolText(r.Builtin),
			"perms":   itoa(len(r.Permissions)),
			"scope":   roleScope(r),
			"desc":    r.Desc,
		})
	}
	return &TableView{
		Title:   "角色权限",
		Desc:    "基于 RBAC 的细粒度权限模型，支持通配与资源级授权",
		Summary: []Card{{Label: "角色数", Value: itoa(len(rows)), Color: C_GREEN}, {Label: "内置", Value: itoa(countBuiltin(s, rows)), Color: C_BLUE}},
		Columns: []Column{
			{Key: "name", Label: "角色", Type: "text"}, {Key: "scope", Label: "作用域", Type: "tag"},
			{Key: "builtin", Label: "内置", Type: "tag"}, {Key: "perms", Label: "权限项", Type: "number"},
			{Key: "desc", Label: "说明", Type: "text"},
		},
		Rows: rows,
	}
}
func countBuiltin(s *Store, rows []map[string]interface{}) int {
	c := 0
	for _, r := range rows {
		if r["builtin"] == "是" {
			c++
		}
	}
	return c
}

// 门户首页总览（聚合各模块关键指标）
func (s *Store) PortalOverview(tenant string) *TableView {
	al := s.View(tenant, "alert/list")
	mt := s.View(tenant, "metric/overview")
	cm := s.View(tenant, "cmdb/assets")
	ov := s.View(tenant, "pm/overview")
	rp := s.View(tenant, "report/monthlyAlert")

	sum := func(v *TableView, idx int) string {
		if v != nil && idx < len(v.Summary) {
			return v.Summary[idx].Value
		}
		return "-"
	}
	charts := []ChartSpec{}
	if al != nil && len(al.Charts) > 0 {
		charts = append(charts, al.Charts[1])
	}
	if mt != nil && len(mt.Charts) > 0 {
		charts = append(charts, mt.Charts[0])
	}
	if ov != nil && len(ov.Charts) > 0 {
		charts = append(charts, ov.Charts[0])
	}

	return &TableView{
		Title: "智能运维监控平台 · 运营总览",
		Desc:  "统一门户工作台：一屏掌握告警、日志、指标、CMDB、报表与平台自监控态势",
		Summary: []Card{
			{Label: "接入系统", Value: sum(cm, 0), Color: C_GREEN},
			{Label: "纳管指标", Value: sum(mt, 0), Color: C_BLUE},
			{Label: "告警总数", Value: sum(al, 0), Color: C_RED},
			{Label: "活跃告警", Value: sum(al, 1), Color: C_ORANGE},
			{Label: "月度告警", Value: sum(rp, 0), Color: C_PURPLE},
			{Label: "组件健康率", Value: sum(ov, 0), Unit: "%", Color: C_GREEN2},
		},
		Charts:  charts,
		Columns: []Column{},
		Rows:    []map[string]interface{}{},
	}
}
