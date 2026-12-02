// Package api HTTP 服务：查询 API + 内嵌可视化大屏（受限 POC + 二期智能增强）。
// 生产路径大屏为 Vue3+ElementPlus 管理端（设计 9.3），此处内嵌单页仅为可演示。
package api

import (
	"embed"
	"encoding/json"
	"io/fs"
	"net/http"
	"strconv"
	"time"

	"postaiops/poc/internal/baseline"
	"postaiops/poc/internal/collector"
	"postaiops/poc/internal/denoise"
	"postaiops/poc/internal/detect"
	"postaiops/poc/internal/gateway"
	"postaiops/poc/internal/model"
	"postaiops/poc/internal/store"
	"postaiops/poc/internal/topology"
)

//go:embed index.html
var indexHTML embed.FS

// currentMode 由 main 在启动时设置，用于大屏标识数据源（模拟 / 真实联调）。
var currentMode = "sim"

// SetMode 设置当前数据源模式（sim / live），供 BuildSnapshot 标注。
func SetMode(m string) {
	if m != "" {
		currentMode = m
	}
}

// Snapshot 大屏聚合快照。
type Snapshot struct {
	TS        string             `json:"ts"`
	Top10     []store.TopEntry   `json:"top10"`
	Dept      []store.DeptStat   `json:"dept"`
	Denoise   DenoiseView        `json:"denoise"`
	Baseline  BaselineView       `json:"baseline"` // 二期：动态基线
	RCA       []model.RCAResult  `json:"rca"`       // 二期：根因分析结论
	Recent    []model.AlertEvent `json:"recent"`
	Incidents []model.Incident   `json:"incidents"`
	CICount   int                `json:"ci_count"`
	DeptCount int                `json:"dept_count"`
	Mode      string             `json:"mode"` // sim（模拟）/ live（真实开源联调采集）
}

// DenoiseView 降噪统计视图。
type DenoiseView struct {
	Raw       int64   `json:"raw"`
	Dedup     int64   `json:"dedup_dropped"`
	Suppress  int64   `json:"suppress_dropped"`
	Incidents int64   `json:"incidents"`
	Rate      float64 `json:"convergence_rate"`
}

// BaselineView 动态基线视图（设计 12.3）。
type BaselineView struct {
	Trained  int   `json:"trained"`
	Breaches int64 `json:"breaches"`
}

// Serve 启动 HTTP 服务（大屏 + API + 模型网关配置中心），阻塞。
func Serve(st *store.Store, dn *denoise.Denoiser, bm *baseline.Manager, cm *gateway.ConfigManager, rm *detect.RuleManager, sm *collector.SourceManager, topo *topology.Graph, addr string) error {
	return http.ListenAndServe(addr, Handler(st, dn, bm, cm, rm, sm, topo))
}

// Handler 构造 HTTP 路由（便于测试与复用）。
func Handler(st *store.Store, dn *denoise.Denoiser, bm *baseline.Manager, cm *gateway.ConfigManager, rm *detect.RuleManager, sm *collector.SourceManager, topo *topology.Graph) http.Handler {
	mux := http.NewServeMux()

	// ===== 全局聚合快照（总览大屏） =====
	mux.HandleFunc("/api/snapshot", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, BuildSnapshot(st, dn, bm))
	})
	mux.HandleFunc("/api/top10", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, st.Top10ByCI(10))
	})
	mux.HandleFunc("/api/dept", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, st.ByDept())
	})
	mux.HandleFunc("/api/rca", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, st.RecentRCA(10))
	})

	// ===== 告警中心 =====
	mux.HandleFunc("/api/alert-rules", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			writeJSON(w, rm.Get())
		case http.MethodPost:
			var upd []detect.RuleConfig
			if err := json.NewDecoder(r.Body).Decode(&upd); err != nil {
				http.Error(w, "规则解析失败: "+err.Error(), http.StatusBadRequest)
				return
			}
			rm.Set(upd)
			if err := rm.Save(); err != nil {
				http.Error(w, "规则持久化失败: "+err.Error(), http.StatusInternalServerError)
				return
			}
			writeJSON(w, gateway.ConfigSaveResult{OK: true, Path: rm.Path(), Message: "告警规则已保存并实时生效"})
		default:
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		}
	})
	mux.HandleFunc("/api/alerts", func(w http.ResponseWriter, r *http.Request) {
		n := 200
		if v := r.URL.Query().Get("limit"); v != "" {
			if x, err := strconv.Atoi(v); err == nil && x > 0 {
				n = x
			}
		}
		writeJSON(w, st.RecentAlerts(n))
	})
	mux.HandleFunc("/api/incidents", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, st.RecentIncidents(50))
	})

	// ===== 指标中心 =====
	mux.HandleFunc("/api/metrics", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, st.MetricCatalog())
	})
	mux.HandleFunc("/api/baseline/config", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			writeJSON(w, map[string]interface{}{"factor": bm.Factor()})
		case http.MethodPost:
			var body struct {
				Factor float64 `json:"factor"`
			}
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				http.Error(w, "配置解析失败: "+err.Error(), http.StatusBadRequest)
				return
			}
			bm.SetFactor(body.Factor)
			writeJSON(w, gateway.ConfigSaveResult{OK: true, Path: "config/baseline.json(realtime)", Message: "基线灵敏度已更新并实时生效"})
		default:
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		}
	})

	// ===== 采集中心 =====
	mux.HandleFunc("/api/sources", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			writeJSON(w, sm.List())
		case http.MethodPost:
			var spec collector.SourceSpec
			if err := json.NewDecoder(r.Body).Decode(&spec); err != nil {
				http.Error(w, "源配置解析失败: "+err.Error(), http.StatusBadRequest)
				return
			}
			if spec.ID == "" {
				http.Error(w, "源 ID 不能为空", http.StatusBadRequest)
				return
			}
			if err := sm.Upsert(spec); err != nil {
				http.Error(w, "源持久化失败: "+err.Error(), http.StatusInternalServerError)
				return
			}
			writeJSON(w, gateway.ConfigSaveResult{OK: true, Path: sm.Path(), Message: "数据源已保存并实时生效"})
		case http.MethodDelete:
			id := r.URL.Query().Get("id")
			if id == "" {
				http.Error(w, "缺少 id 参数", http.StatusBadRequest)
				return
			}
			if err := sm.Remove(id); err != nil {
				http.Error(w, "删除失败: "+err.Error(), http.StatusInternalServerError)
				return
			}
			writeJSON(w, gateway.ConfigSaveResult{OK: true, Path: sm.Path(), Message: "数据源已删除"})
		default:
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		}
	})
	mux.HandleFunc("/api/sources/test", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}
		var spec collector.SourceSpec
		if err := json.NewDecoder(r.Body).Decode(&spec); err != nil {
			http.Error(w, "源配置解析失败: "+err.Error(), http.StatusBadRequest)
			return
		}
		writeJSON(w, collector.Test(spec))
	})

	// ===== 模型中心（复用既有配置中心） =====
	mux.HandleFunc("/api/config", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			writeJSON(w, cm.Get())
		case http.MethodPost:
			var upd gateway.LLMConfig
			if err := json.NewDecoder(r.Body).Decode(&upd); err != nil {
				http.Error(w, "配置解析失败: "+err.Error(), http.StatusBadRequest)
				return
			}
			cur := cm.Get()
			upd.ConfigPath = cur.ConfigPath
			cm.Set(upd)
			if err := cm.Save(); err != nil {
				http.Error(w, "配置持久化失败: "+err.Error(), http.StatusInternalServerError)
				return
			}
			writeJSON(w, gateway.ConfigSaveResult{OK: true, Path: cm.Path(), Message: "已保存并实时生效"})
		default:
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		}
	})
	mux.HandleFunc("/api/config/test", func(w http.ResponseWriter, r *http.Request) {
		cfg := cm.Get()
		if r.Method == http.MethodPost {
			var cand gateway.LLMConfig
			if err := json.NewDecoder(r.Body).Decode(&cand); err == nil {
				cfg = cand
			}
		}
		writeJSON(w, gateway.TestConnection(cfg))
	})

	// ===== 根因分析 / 系统配置 =====
	mux.HandleFunc("/api/rca/list", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, st.RecentRCA(50))
	})
	mux.HandleFunc("/api/topology", func(w http.ResponseWriter, r *http.Request) {
		nodes, edges := topo.Export()
		writeJSON(w, map[string]interface{}{"nodes": nodes, "edges": edges, "topo_suppress": dn.TopoSuppress()})
	})
	mux.HandleFunc("/api/denoise/config", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			writeJSON(w, map[string]interface{}{
				"suppress_cis":    dn.SuppressedList(),
				"dedup_window_s":  dn.DedupWindow(),
				"topo_suppress":   dn.TopoSuppress(),
			})
		case http.MethodPost:
			var body struct {
				SuppressCIS   []string `json:"suppress_cis"`
				DedupWindowS  int      `json:"dedup_window_s"`
				TopoSuppress  *bool    `json:"topo_suppress"`
			}
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				http.Error(w, "配置解析失败: "+err.Error(), http.StatusBadRequest)
				return
			}
			// 抑制名单整体替换（先清空再按列表设置）
			for _, c := range dn.SuppressedList() {
				dn.RemoveSuppress(c)
			}
			for _, c := range body.SuppressCIS {
				dn.AddSuppress(c)
			}
			if body.DedupWindowS > 0 {
				dn.SetDedupWindow(body.DedupWindowS)
			}
			if body.TopoSuppress != nil {
				dn.SetTopoSuppress(*body.TopoSuppress)
			}
			writeJSON(w, gateway.ConfigSaveResult{OK: true, Path: "config/denoise.json(in-memory)", Message: "降噪规则已更新并实时生效"})
		default:
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		}
	})

	// 业务系统 / 部门列表（下拉）
	mux.HandleFunc("/api/cis", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, st.CIList())
	})
	mux.HandleFunc("/api/depts", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, st.DeptList())
	})

	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		f, _ := fs.Sub(indexHTML, ".")
		http.FileServer(http.FS(f)).ServeHTTP(w, r)
	})
	return mux
}

// BuildSnapshot 聚合大屏快照（服务与离线快照模式共用，保证数据一致）。
func BuildSnapshot(st *store.Store, dn *denoise.Denoiser, bm *baseline.Manager) Snapshot {
	raw, dedup, sup, inc, rate := dn.Stats().Snapshot()
	ci, dept := st.Counts()
	return Snapshot{
		TS:        timeNow(),
		Top10:     st.Top10ByCI(10),
		Dept:      st.ByDept(),
		Denoise:   DenoiseView{Raw: raw, Dedup: dedup, Suppress: sup, Incidents: inc, Rate: rate},
		Baseline:  BaselineView{Trained: bm.Trained(), Breaches: bm.Breaches()},
		RCA:       st.RecentRCA(10),
		Recent:    st.RecentAlerts(40),
		Incidents: st.RecentIncidents(20),
		CICount:   ci,
		DeptCount: dept,
		Mode:      currentMode,
	}
}

func writeJSON(w http.ResponseWriter, v interface{}) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	_ = json.NewEncoder(w).Encode(v)
}

func timeNow() string {
	return time.Now().Format("2006-01-02 15:04:05")
}
