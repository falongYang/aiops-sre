package main

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"time"
)

type ctxKey string

const sessKey ctxKey = "sess"

func currentSession(r *http.Request) *Session {
	if s, ok := r.Context().Value(sessKey).(*Session); ok {
		return s
	}
	return nil
}

// sessionAttach 将请求中的会话注入 context（公开路径也会注入，可能为 nil）
func (s *Store) sessionAttach(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		token := ""
		if ck, err := r.Cookie("dp_session"); err == nil {
			token = ck.Value
		}
		ses := s.Session(token)
		ctx := context.WithValue(r.Context(), sessKey, ses)
		next.ServeHTTP(w, r.WithContext(ctx))
	})
}

// guard 校验登录与会话权限，失败返回 401/403
func (s *Store) guard(perm string, h func(w http.ResponseWriter, r *http.Request, ses *Session)) func(http.ResponseWriter, *http.Request) {
	return func(w http.ResponseWriter, r *http.Request) {
		ses := currentSession(r)
		if ses == nil {
			writeJSONError(w, http.StatusUnauthorized, "unauthorized", "未登录或会话已过期")
			return
		}
		u := s.User(ses.UserID)
		if u == nil {
			writeJSONError(w, http.StatusUnauthorized, "unauthorized", "用户不存在")
			return
		}
		if !s.can(u, perm) {
			writeJSONError(w, http.StatusForbidden, "forbidden", "无权限访问该资源（需要 "+perm+"）")
			return
		}
		h(w, r, ses)
	}
}

// ===== 认证 =====

func (s *Store) handleLogin(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSONError(w, http.StatusMethodNotAllowed, "method_not_allowed", "仅支持 POST")
		return
	}
	var req struct {
		Username string `json:"username"`
		Password string `json:"password"`
	}
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSONError(w, http.StatusBadRequest, "bad_request", "请求体解析失败")
		return
	}
	ses, u, err := s.Login(req.Username, req.Password)
	if err != nil {
		writeJSONError(w, http.StatusUnauthorized, "auth_failed", err.Error())
		return
	}
	http.SetCookie(w, &http.Cookie{
		Name: "dp_session", Value: ses.Token, Path: "/", HttpOnly: true,
		SameSite: http.SameSiteLaxMode, Expires: ses.ExpiresAt,
	})
	writeOK(w, map[string]interface{}{
		"token":   ses.Token,
		"user_id": u.ID, "username": u.Username, "display_name": u.DisplayName,
		"tenant_id": ses.TenantID,
	}, time.Now().UTC().Format(time.RFC3339))
}

func (s *Store) handleLogout(w http.ResponseWriter, r *http.Request) {
	if ck, err := r.Cookie("dp_session"); err == nil {
		s.Logout(ck.Value)
	}
	http.SetCookie(w, &http.Cookie{Name: "dp_session", Path: "/", MaxAge: -1})
	writeOK(w, map[string]interface{}{"logged_out": true}, time.Now().UTC().Format(time.RFC3339))
}

func (s *Store) handleMe(w http.ResponseWriter, r *http.Request) {
	ses := currentSession(r)
	if ses == nil {
		writeJSONError(w, http.StatusUnauthorized, "unauthorized", "未登录")
		return
	}
	u := s.User(ses.UserID)
	if u == nil {
		writeJSONError(w, http.StatusUnauthorized, "unauthorized", "用户不存在")
		return
	}
	roleNames := []string{}
	for _, rid := range u.Roles {
		if role := s.role(rid); role != nil {
			roleNames = append(roleNames, role.Name)
		}
	}
	perms := map[string]bool{}
	for _, rid := range u.Roles {
		if role := s.role(rid); role != nil {
			for _, p := range role.Permissions {
				perms[p] = true
			}
		}
	}
	tname := "平台全局"
	for _, t := range s.db.Tenants {
		if t.ID == ses.TenantID {
			tname = t.Name
		}
	}
	visible := []map[string]string{}
	for _, t := range s.TenantsVisibleTo(u) {
		visible = append(visible, map[string]string{"id": t.ID, "name": t.Name})
	}
	writeOK(w, map[string]interface{}{
		"user": map[string]interface{}{
			"id": u.ID, "username": u.Username, "display_name": u.DisplayName,
			"tenant_id": ses.TenantID, "tenant_name": tname, "roles": roleNames,
			"is_platform_admin": u.TenantID == "*",
		},
		"permissions": perms,
		"menu":        s.Menu(u),
		"tenants":     visible,
	}, time.Now().UTC().Format(time.RFC3339))
}

func (s *Store) handleSwitch(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSONError(w, http.StatusMethodNotAllowed, "method_not_allowed", "仅支持 POST")
		return
	}
	ses := currentSession(r)
	if ses == nil {
		writeJSONError(w, http.StatusUnauthorized, "unauthorized", "未登录")
		return
	}
	var req struct {
		TenantID string `json:"tenant_id"`
	}
	_ = json.NewDecoder(r.Body).Decode(&req)
	ns, err := s.SwitchTenant(ses.Token, req.TenantID)
	if err != nil {
		writeJSONError(w, http.StatusForbidden, "switch_failed", err.Error())
		return
	}
	writeOK(w, map[string]interface{}{"tenant_id": ns.TenantID}, time.Now().UTC().Format(time.RFC3339))
}

// ===== 通用视图路由 =====

func (s *Store) handleView(perm, key string, dyn func(ses *Session) *TableView) func(http.ResponseWriter, *http.Request) {
	return s.guard(perm, func(w http.ResponseWriter, r *http.Request, ses *Session) {
		var v *TableView
		if dyn != nil {
			v = dyn(ses)
		} else {
			v = s.View(ses.TenantID, key)
		}
		if v == nil {
			writeJSONError(w, http.StatusNotFound, "not_found", "视图不存在")
			return
		}
		writeOK(w, v, time.Now().UTC().Format(time.RFC3339))
	})
}

// registerPortalRoutes 注册统一门户全部 API
func (s *Store) registerPortalRoutes(mux *http.ServeMux) {
	mux.HandleFunc("/api/auth/login", s.handleLogin)
	mux.HandleFunc("/api/auth/logout", s.handleLogout)
	mux.HandleFunc("/api/auth/me", s.handleMe)
	mux.HandleFunc("/api/auth/switch-tenant", s.handleSwitch)

	mux.HandleFunc("/api/portal/menu", s.guard("portal:view", func(w http.ResponseWriter, r *http.Request, ses *Session) {
		u := s.User(ses.UserID)
		writeOK(w, map[string]interface{}{"menu": s.Menu(u)}, time.Now().UTC().Format(time.RFC3339))
	}))

	mux.HandleFunc("/api/portal/overview", s.handleView("portal:view", "", func(ses *Session) *TableView {
		return s.PortalOverview(ses.TenantID)
	}))

	// 告警管理
	mux.HandleFunc("/api/alert/list", s.handleView("alert:list:view", "alert/list", nil))
	mux.HandleFunc("/api/alert/rule", s.handleView("alert:rule:view", "alert/rule", nil))
	mux.HandleFunc("/api/alert/subscribe", s.handleView("alert:subscribe:view", "alert/subscribe", nil))
	mux.HandleFunc("/api/alert/stats", s.handleView("alert:stats:view", "alert/stats", nil))
	mux.HandleFunc("/api/alert/ticket", s.handleView("alert:ticket:view", "alert/ticket", nil))
	// 日志管理
	mux.HandleFunc("/api/log/search", s.handleView("log:search:view", "log/search", nil))
	mux.HandleFunc("/api/log/collect", s.handleView("log:collect:view", "log/collect", nil))
	mux.HandleFunc("/api/log/analysis", s.handleView("log:analysis:view", "log/analysis", nil))
	mux.HandleFunc("/api/log/archive", s.handleView("log:archive:view", "log/archive", nil))
	// 指标管理
	mux.HandleFunc("/api/metric/overview", s.handleView("metric:overview:view", "metric/overview", nil))
	mux.HandleFunc("/api/metric/manage", s.handleView("metric:manage:view", "metric/manage", nil))
	mux.HandleFunc("/api/metric/trend", s.handleView("metric:trend:view", "metric/trend", nil))
	mux.HandleFunc("/api/metric/board", s.handleView("metric:board:view", "metric/board", nil))
	// CMDB
	mux.HandleFunc("/api/cmdb/assets", s.handleView("cmdb:assets:view", "cmdb/assets", nil))
	mux.HandleFunc("/api/cmdb/topology", s.handleView("cmdb:topology:view", "cmdb/topology", nil))
	mux.HandleFunc("/api/cmdb/changes", s.handleView("cmdb:changes:view", "cmdb/changes", nil))
	mux.HandleFunc("/api/cmdb/appmap", s.handleView("cmdb:appmap:view", "cmdb/appmap", nil))
	// 报表中心
	mux.HandleFunc("/api/report/monthlyAlert", s.handleView("report:monthlyAlert:view", "report/monthlyAlert", nil))
	mux.HandleFunc("/api/report/systemAccess", s.handleView("report:systemAccess:view", "report/systemAccess", nil))
	mux.HandleFunc("/api/report/health", s.handleView("report:health:view", "report/health", nil))
	// 平台监控（数据平台自身监控）
	mux.HandleFunc("/api/pm/overview", s.handleView("pm:overview:view", "pm/overview", nil))
	mux.HandleFunc("/api/pm/jobs", s.handleView("pm:jobs:view", "pm/jobs", nil))
	mux.HandleFunc("/api/pm/resources", s.handleView("pm:resources:view", "pm/resources", nil))
	mux.HandleFunc("/api/pm/components", s.handleView("pm:components:view", "pm/components", nil))
	mux.HandleFunc("/api/pm/logs", s.handleView("pm:logs:view", "pm/logs", nil))
	// 系统管理（动态，按当前用户租户隔离）
	mux.HandleFunc("/api/iam/users", s.handleView("sys:user:view", "", func(ses *Session) *TableView {
		return s.UsersView(s.User(ses.UserID))
	}))
	mux.HandleFunc("/api/iam/tenants", s.handleView("sys:tenant:view", "", func(ses *Session) *TableView {
		return s.TenantsView(s.User(ses.UserID))
	}))
	mux.HandleFunc("/api/iam/roles", s.handleView("sys:role:view", "", func(ses *Session) *TableView {
		return s.RolesView(s.User(ses.UserID))
	}))
	mux.HandleFunc("/api/iam/audit", s.handleView("sys:audit:view", "system/audit", nil))
}

// 兼容：把 permission map 的 key 列表作为前端隐藏/展示判据（备用）
func permList(perms map[string]bool) []string {
	out := make([]string, 0, len(perms))
	for k := range perms {
		out = append(out, k)
	}
	return out
}

var _ = strings.TrimSpace
