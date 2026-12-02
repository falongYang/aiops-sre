package main

import (
	"encoding/json"
	"net/http"
	"strconv"
	"time"

	"github.com/dataplatform/scaffold/storage"
)

// 指标查询响应（语义层对外契约，对接详细设计 9.2 指标查询 API）。
type alertTopResponse struct {
	Metric      string                 `json:"metric"`    // 指标名，如 alert_count
	Dimension   string                 `json:"dimension"` // 维度，如 system
	Period      string                 `json:"period"`    // 统计周期
	Top         []storage.AlertTopItem `json:"top"`       // TOP N 列表
	Source      string                 `json:"source"`    // 数据来源（gold 内存桩 / 真实 Iceberg）
	GeneratedAt string                 `json:"generated_at"`
}

// handler 持有仓储依赖（依赖注入，便于替换为真实 Gold 表实现）。
type handler struct {
	repo storage.Repository
}

func newHandler(repo storage.Repository) *handler { return &handler{repo: repo} }

// GET /api/v1/metrics/alert_top10
// 设计对应 8.2/9.2：指标查询 API，口径在语义层固化，大屏/告警/自助共用。
// 示例：GET /api/v1/metrics/alert_top10?dimension=system&period=2026-10&top=10
func (h *handler) alertTop10(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	dimension := q.Get("dimension")
	if dimension == "" {
		dimension = "system"
	}
	period := q.Get("period")
	if period == "" {
		period = "2026-10"
	}
	topN := 10
	if v := q.Get("top"); v != "" {
		if n, err := strconv.Atoi(v); err == nil && n > 0 {
			topN = n
		}
	}
	items, err := h.repo.AlertTop10(dimension, period, topN)
	if err != nil {
		writeJSONError(w, http.StatusInternalServerError, "query_error", "Gold 查询失败")
		return
	}
	resp := alertTopResponse{
		Metric:      "alert_count",
		Dimension:   dimension,
		Period:      period,
		Top:         items,
		Source:      h.repo.Source(),
		GeneratedAt: time.Now().UTC().Format(time.RFC3339),
	}
	writeOK(w, resp, resp.GeneratedAt)
}

// GET /api/v1/metrics/dept_health
// 设计对应大屏“部门健康度”卡片与 7.1 五维健康分。
func (h *handler) deptHealth(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	period := q.Get("period")
	if period == "" {
		period = "2026-10"
	}
	list, err := h.repo.DeptHealthList(period)
	if err != nil {
		writeJSONError(w, http.StatusInternalServerError, "query_error", "Gold 查询失败")
		return
	}
	writeOK(w, map[string]interface{}{
		"metric": "dept_health",
		"period": period,
		"items":  list,
	}, time.Now().UTC().Format(time.RFC3339))
}

// GET /health 存活/就绪探针（供 CI、可观测与 k8s 使用）。
func (h *handler) health(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, http.StatusOK, map[string]interface{}{
		"status":     "up",
		"service":    "data-platform-api-gateway",
		"gold_fresh": h.repo.Now().UTC().Format(time.RFC3339),
	})
}

// POST /api/v1/push  （占位，设计对应 8.3 数据推送）
// 演示：接收一条推送载荷（如 TOP10 日报），校验后返回已接受。
// 生产将数据推送至监控大屏/告警中心/业务系统（Kafka/Webhook）。
type pushRequest struct {
	Target  string                 `json:"target"`  // 大屏/告警中心/业务系统
	Channel string                 `json:"channel"` // webhook/kafka
	Payload map[string]interface{} `json:"payload"`
}

func (h *handler) push(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSONError(w, http.StatusMethodNotAllowed, "method_not_allowed", "仅支持 POST")
		return
	}
	var req pushRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSONError(w, http.StatusBadRequest, "bad_request", "推送载荷 JSON 解析失败")
		return
	}
	if req.Target == "" {
		writeJSONError(w, http.StatusBadRequest, "bad_request", "target 不能为空")
		return
	}
	// 占位：此处真实实现应投递到 Kafka/Webhook；当前仅回显已接受。
	writeOK(w, map[string]interface{}{
		"accepted": true,
		"target":   req.Target,
		"channel":  orDefault(req.Channel, "webhook"),
		"note":     "占位：真实推送请对接 Kafka/Webhook（见详细设计 8.3）",
	}, time.Now().UTC().Format(time.RFC3339))
}

func orDefault(v, def string) string {
	if v == "" {
		return def
	}
	return v
}
