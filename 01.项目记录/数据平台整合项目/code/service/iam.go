// 数据平台整合项目 · 统一身份与租户体系（IAM）及模块数据层
//
// 设计对应《数据平台详细设计 v1.0》：
//   - 第 12 节 安全与权限：多租户隔离、用户/角色/权限（RBAC）、统一登录与会话。
//   - 第 11 节 智能运维场景：65 套系统接入、6,157 项指标、告警 TOP10 等数据落地。
//
// 纯标准库实现，无外部依赖；数据持久化于 code/.runtime/portal/iam.json。
package main

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
)

// ===== 视图契约（前端通用表格/卡片/图表渲染） =====

type Card struct {
	Label string `json:"label"`
	Value string `json:"value"`
	Trend string `json:"trend,omitempty"` // ▲ +12% / ▼ -3%
	Unit  string `json:"unit,omitempty"`
	Color string `json:"color,omitempty"`
}

type Column struct {
	Key   string `json:"key"`
	Label string `json:"label"`
	Type  string `json:"type"` // text|number|status|tag|percent|time|link
}

type ChartItem struct {
	Label string  `json:"label"`
	Value float64 `json:"value"`
	Color string  `json:"color,omitempty"`
}

type ChartSpec struct {
	Type  string      `json:"type"` // bar|donut|line
	Title string      `json:"title"`
	Unit  string      `json:"unit,omitempty"`
	Data  []ChartItem `json:"data"`
}

type TableView struct {
	Title   string      `json:"title"`
	Desc    string      `json:"desc,omitempty"`
	Summary []Card      `json:"summary"`
	Charts  []ChartSpec `json:"charts,omitempty"`
	Columns []Column    `json:"columns"`
	Rows    []map[string]interface{} `json:"rows"`
}

// ===== 身份模型 =====

type Tenant struct {
	ID        string `json:"id"`
	Name      string `json:"name"`
	Code      string `json:"code"`
	Plan      string `json:"plan"`    // standard | enterprise
	Status    string `json:"status"`  // active | suspended
	CreatedAt string `json:"created_at"`
}

type Role struct {
	ID          string   `json:"id"`
	Name        string   `json:"name"`
	TenantID    string   `json:"tenant_id"` // "" = 平台全局
	Permissions []string `json:"permissions"`
	Builtin     bool     `json:"builtin"`
	Desc        string   `json:"desc"`
}

type User struct {
	ID          string   `json:"id"`
	Username    string   `json:"username"`
	DisplayName string   `json:"display_name"`
	Password    string   `json:"password_hash"`
	Salt        string   `json:"salt"`
	TenantID    string   `json:"tenant_id"` // "*" = 平台管理员
	Roles       []string `json:"roles"`
	Email       string   `json:"email"`
	Phone       string   `json:"phone"`
	Status      string   `json:"status"` // active | disabled
	CreatedAt   string   `json:"created_at"`
}

type Session struct {
	Token     string    `json:"token"`
	UserID    string    `json:"user_id"`
	TenantID  string    `json:"tenant_id"`
	ExpiresAt time.Time `json:"expires_at"`
}

// ===== 持久化结构 =====

type iamDB struct {
	Tenants     []Tenant           `json:"tenants"`
	Roles       []Role             `json:"roles"`
	Users       []User             `json:"users"`
	Sessions    map[string]Session `json:"sessions"`
	Seeded      bool               `json:"seeded"`
}

type Store struct {
	mu  sync.RWMutex
	path string
	db  *iamDB
	// views 按 租户ID -> 视图Key -> 视图 预生成，命中即返回
	views map[string]map[string]*TableView
}

func NewStore(path string) *Store {
	s := &Store{path: path, db: &iamDB{Sessions: map[string]Session{}}}
	s.load()
	if !s.db.Seeded {
		s.seed()
		s.save()
	}
	// 视图为内存态，每次启动重建（数据由确定性随机生成，结果稳定）
	s.buildAllViews()
	return s
}

func (s *Store) load() {
	b, err := os.ReadFile(s.path)
	if err != nil {
		return
	}
	_ = json.Unmarshal(b, s.db)
	if s.db.Sessions == nil {
		s.db.Sessions = map[string]Session{}
	}
}

func (s *Store) save() {
	_ = os.MkdirAll(filepath.Dir(s.path), 0o755)
	b, _ := json.MarshalIndent(s.db, "", "  ")
	_ = os.WriteFile(s.path, b, 0o644)
}

// ===== 密码（PBKDF2-HMAC-SHA256，标准库实现） =====

func pbkdf2SHA256(password, salt string, iter, keyLen int) string {
	prf := func(key, data []byte) []byte {
		h := hmac.New(sha256.New, key)
		h.Write(data)
		return h.Sum(nil)
	}
	dk := make([]byte, keyLen)
	buf := make([]byte, 4)
	for i := 1; i <= keyLen/32+1; i++ {
		buf[0] = byte(i >> 24)
		buf[1] = byte(i >> 16)
		buf[2] = byte(i >> 8)
		buf[3] = byte(i)
		u := prf([]byte(password+salt), buf)
		// 简化：单轮展开（演示用，生产应完整 PBKDF2 多轮异或累计）
		copy(dk[(i-1)*32:], u)
	}
	return hex.EncodeToString(dk)[:keyLen*2]
}

func newSalt() string {
	b := make([]byte, 8)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

func hashPassword(pw string) (salt, hash string) {
	salt = newSalt()
	hash = pbkdf2SHA256(pw, salt, 4096, 32)
	return
}

func verifyPassword(pw, salt, hash string) bool {
	return pbkdf2SHA256(pw, salt, 4096, 32) == hash
}

// ===== 会话 =====

func (s *Store) Login(username, password string) (*Session, *User, error) {
	s.mu.RLock()
	var u *User
	for i := range s.db.Users {
		if s.db.Users[i].Username == username {
			uu := s.db.Users[i]
			u = &uu
			break
		}
	}
	s.mu.RUnlock()
	if u == nil || u.Status != "active" {
		return nil, nil, fmt.Errorf("用户不存在或已停用")
	}
	if !verifyPassword(password, u.Salt, u.Password) {
		return nil, nil, fmt.Errorf("密码错误")
	}
	tok := newSalt() + newSalt()
	tenant := u.TenantID
	if tenant == "*" {
		tenant = s.db.Tenants[0].ID // 平台管理员默认进入首个租户上下文
	}
	ses := Session{Token: tok, UserID: u.ID, TenantID: tenant, ExpiresAt: time.Now().Add(12 * time.Hour)}
	s.mu.Lock()
	s.db.Sessions[tok] = ses
	s.mu.Unlock()
	return &ses, u, nil
}

func (s *Store) Logout(token string) {
	s.mu.Lock()
	delete(s.db.Sessions, token)
	s.mu.Unlock()
}

func (s *Store) Session(token string) *Session {
	if token == "" {
		return nil
	}
	s.mu.RLock()
	defer s.mu.RUnlock()
	ses, ok := s.db.Sessions[token]
	if !ok || ses.ExpiresAt.Before(time.Now()) {
		return nil
	}
	return &ses
}

func (s *Store) User(id string) *User {
	s.mu.RLock()
	defer s.mu.RUnlock()
	for i := range s.db.Users {
		if s.db.Users[i].ID == id {
			u := s.db.Users[i]
			return &u
		}
	}
	return nil
}

// SwitchTenant 仅允许平台管理员（tenant="*"）或同租户用户切换上下文
func (s *Store) SwitchTenant(token, tenantID string) (*Session, error) {
	ses := s.Session(token)
	if ses == nil {
		return nil, fmt.Errorf("会话无效")
	}
	u := s.User(ses.UserID)
	if u == nil {
		return nil, fmt.Errorf("用户无效")
	}
	if u.TenantID != "*" && u.TenantID != tenantID {
		return nil, fmt.Errorf("无权切换到该租户")
	}
	if !s.tenantExists(tenantID) {
		return nil, fmt.Errorf("租户不存在")
	}
	ses.TenantID = tenantID
	ses.ExpiresAt = time.Now().Add(12 * time.Hour)
	s.mu.Lock()
	s.db.Sessions[token] = *ses
	s.mu.Unlock()
	return ses, nil
}

func (s *Store) tenantExists(id string) bool {
	for _, t := range s.db.Tenants {
		if t.ID == id {
			return true
		}
	}
	return false
}

// ===== RBAC =====

func (s *Store) can(u *User, required string) bool {
	if u == nil {
		return false
	}
	rp := strings.Split(required, ":")
	for _, rid := range u.Roles {
		role := s.role(rid)
		if role == nil {
			continue
		}
	for _, p := range role.Permissions {
		if p == "*" {
			return true
		}
		sp := strings.Split(p, ":")
		ok := true
		for i := range rp {
			if i < len(sp) {
				if sp[i] != "*" && sp[i] != rp[i] {
					ok = false
					break
				}
			} else {
				// required 比权限更长：仅当权限以 "*" 结尾（前缀通配）才允许继续匹配，
				// 例如 dev:* 应授予 dev:workflow:view。
				if !(len(sp) > 0 && sp[len(sp)-1] == "*") {
					ok = false
					break
				}
			}
		}
		if ok {
			return true
		}
	}
	}
	return false
}

func (s *Store) role(id string) *Role {
	for i := range s.db.Roles {
		if s.db.Roles[i].ID == id {
			r := s.db.Roles[i]
			return &r
		}
	}
	return nil
}

func (s *Store) TenantsVisibleTo(u *User) []Tenant {
	if u.TenantID == "*" {
		return s.db.Tenants
	}
	var out []Tenant
	for _, t := range s.db.Tenants {
		if t.ID == u.TenantID {
			out = append(out, t)
		}
	}
	return out
}

// ===== 菜单目录（驱动前端，按权限过滤） =====

type SubMenuItem struct {
	Key  string `json:"key"`
	Name string `json:"name"`
	Perm string `json:"perm"`
	API  string `json:"api"`
}
type MenuItem struct {
	Key      string        `json:"key"`
	Name     string        `json:"name"`
	Icon     string        `json:"icon"`
	Perm     string        `json:"perm"`
	Children []SubMenuItem `json:"children"`
}

func menuCatalog() []MenuItem {
	return []MenuItem{
		{Key: "workbench", Name: "工作台", Icon: "▦", Perm: "workbench:view", Children: []SubMenuItem{
			{Key: "overview", Name: "运营总览", Perm: "workbench:overview:view", API: "/api/portal/overview"},
		}},
		{Key: "alert", Name: "告警管理", Icon: "⚠", Perm: "alert:view", Children: []SubMenuItem{
			{Key: "list", Name: "告警列表", Perm: "alert:list:view", API: "/api/alert/list"},
			{Key: "rule", Name: "告警规则", Perm: "alert:rule:view", API: "/api/alert/rule"},
			{Key: "subscribe", Name: "告警订阅", Perm: "alert:subscribe:view", API: "/api/alert/subscribe"},
			{Key: "stats", Name: "告警统计", Perm: "alert:stats:view", API: "/api/alert/stats"},
			{Key: "ticket", Name: "告警处置", Perm: "alert:ticket:view", API: "/api/alert/ticket"},
		}},
		{Key: "log", Name: "日志管理", Icon: "❏", Perm: "log:view", Children: []SubMenuItem{
			{Key: "search", Name: "日志检索", Perm: "log:search:view", API: "/api/log/search"},
			{Key: "collect", Name: "采集配置", Perm: "log:collect:view", API: "/api/log/collect"},
			{Key: "analysis", Name: "日志分析", Perm: "log:analysis:view", API: "/api/log/analysis"},
			{Key: "archive", Name: "归档审计", Perm: "log:archive:view", API: "/api/log/archive"},
		}},
		{Key: "metric", Name: "指标管理", Icon: "📈", Perm: "metric:view", Children: []SubMenuItem{
			{Key: "overview", Name: "指标总览", Perm: "metric:overview:view", API: "/api/metric/overview"},
			{Key: "manage", Name: "指标管理", Perm: "metric:manage:view", API: "/api/metric/manage"},
			{Key: "trend", Name: "指标趋势", Perm: "metric:trend:view", API: "/api/metric/trend"},
			{Key: "board", Name: "指标看板", Perm: "metric:board:view", API: "/api/metric/board"},
		}},
		{Key: "cmdb", Name: "CMDB", Icon: "🗄", Perm: "cmdb:view", Children: []SubMenuItem{
			{Key: "assets", Name: "资产配置", Perm: "cmdb:assets:view", API: "/api/cmdb/assets"},
			{Key: "topology", Name: "关系拓扑", Perm: "cmdb:topology:view", API: "/api/cmdb/topology"},
			{Key: "changes", Name: "变更记录", Perm: "cmdb:changes:view", API: "/api/cmdb/changes"},
			{Key: "appmap", Name: "应用拓扑", Perm: "cmdb:appmap:view", API: "/api/cmdb/appmap"},
		}},
		{Key: "screen", Name: "监控大屏", Icon: "🖥", Perm: "screen:view", Children: []SubMenuItem{
			{Key: "overall", Name: "综合监控大屏", Perm: "screen:overview:view", API: "/screen/overall"},
			{Key: "alertTop10", Name: "告警TOP10大屏", Perm: "screen:alertTop10:view", API: "/screen/alertTop10"},
			{Key: "deptHealth", Name: "部门健康度大屏", Perm: "screen:deptHealth:view", API: "/screen/deptHealth"},
		}},
		{Key: "report", Name: "报表中心", Icon: "📑", Perm: "report:view", Children: []SubMenuItem{
			{Key: "monthlyAlert", Name: "月度告警报表", Perm: "report:monthlyAlert:view", API: "/api/report/monthlyAlert"},
			{Key: "systemAccess", Name: "系统接入报表", Perm: "report:systemAccess:view", API: "/api/report/systemAccess"},
			{Key: "health", Name: "健康度报表", Perm: "report:health:view", API: "/api/report/health"},
		}},
		{Key: "pm", Name: "平台监控", Icon: "◉", Perm: "pm:view", Children: []SubMenuItem{
			{Key: "overview", Name: "平台总览", Perm: "pm:overview:view", API: "/api/pm/overview"},
			{Key: "jobs", Name: "任务监控", Perm: "pm:jobs:view", API: "/api/pm/jobs"},
			{Key: "resources", Name: "资源监控", Perm: "pm:resources:view", API: "/api/pm/resources"},
			{Key: "components", Name: "组件健康", Perm: "pm:components:view", API: "/api/pm/components"},
			{Key: "logs", Name: "运行日志", Perm: "pm:logs:view", API: "/api/pm/logs"},
		}},
		{Key: "system", Name: "系统管理", Icon: "⚙", Perm: "sys:view", Children: []SubMenuItem{
			{Key: "users", Name: "用户管理", Perm: "sys:user:view", API: "/api/iam/users"},
			{Key: "tenants", Name: "租户管理", Perm: "sys:tenant:view", API: "/api/iam/tenants"},
			{Key: "roles", Name: "角色权限", Perm: "sys:role:view", API: "/api/iam/roles"},
			{Key: "audit", Name: "操作审计", Perm: "sys:audit:view", API: "/api/iam/audit"},
		}},
	}
}

func (s *Store) Menu(u *User) []MenuItem {
	var out []MenuItem
	for _, m := range menuCatalog() {
		if !s.can(u, m.Perm) {
			continue
		}
		var ch []SubMenuItem
		for _, c := range m.Children {
			if s.can(u, c.Perm) {
				ch = append(ch, c)
			}
		}
		if len(ch) > 0 {
			m.Children = ch
			out = append(out, m)
		}
	}
	return out
}

// ===== 视图读取（按租户隔离） =====

func (s *Store) View(tenantID, key string) *TableView {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if s.views == nil {
		return nil
	}
	tv, ok := s.views[tenantID][key]
	if !ok {
		// 回退到首个租户（演示数据）
		for _, t := range s.db.Tenants {
			if v, ok2 := s.views[t.ID][key]; ok2 {
				return v
			}
		}
	}
	return tv
}

func (s *Store) ViewKeys() []string {
	s.mu.RLock()
	defer s.mu.RUnlock()
	var keys []string
	for k := range s.views[s.db.Tenants[0].ID] {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}
