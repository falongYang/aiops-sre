// 数据平台整合项目 · 统一数据服务平台（门户 + API 网关）
//
// 对应详细设计 v1.0：
//   - 第 8 节 数据服务层：API 网关（鉴权/限流/缓存加速）、指标/语义层、数据推送。
//   - 第 12 节 安全与权限：统一登录、多租户、RBAC。
//   - 智能运维场景：门户首页、各模块专业子菜单、平台自监控。
//
// 纯标准库实现，无外部依赖。离线即可构建运行：
//
//	cd code && go build -o bin/service ./service
//	./bin/service
//	浏览器打开 http://localhost:8080/  （默认账号 admin / Admin@123）
//
// 演示凭证：
//   - 门户登录：admin / Admin@123（平台管理员，可见全部模块）
//   - 指标 API：Authorization: Bearer demo-token  或  ?apikey=demo-key
package main

import (
	"log"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/dataplatform/scaffold/storage"
)

func main() {
	addr := ":" + getenv("PORT", "8080")
	rate := atof(getenv("RATE_PER_SEC", "20"), 20)   // 每秒令牌
	capacity := atof(getenv("RATE_BURST", "40"), 40) // 桶容量
	cacheTTL := time.Duration(atoi(getenv("CACHE_TTL_SECONDS", "30"), 30)) * time.Second

	// Gold 数据源（详细设计 5/8.2）：memory 内存桩（默认）｜ file:/path 实时通道 Gold 输出。
	var repo storage.Repository
	goldSource := getenv("GOLD_SOURCE", "memory")
	if strings.HasPrefix(goldSource, "file:") {
		goldPath := strings.TrimPrefix(goldSource, "file:")
		fr, err := storage.NewFileRepository(goldPath, getenv("PERIOD", "2026-10"))
		if err != nil {
			log.Fatalf("[gateway] 加载 Gold 文件失败: %v", err)
		}
		repo = fr
		log.Printf("[gateway] Gold 数据源=文件 %s", goldPath)
	} else {
		repo = storage.NewMemoryRepository()
		log.Printf("[gateway] Gold 数据源=内存桩（演示）")
	}
	h := newHandler(repo)

	// 统一身份与租户体系（IAM）持久化目录
	runtimeDir := getenv("RUNTIME_DIR", "")
	if runtimeDir == "" {
		if exe, err := os.Executable(); err == nil {
			runtimeDir = filepath.Join(filepath.Dir(exe), "..", ".runtime")
		} else {
			runtimeDir = ".runtime"
		}
	}
	storePath := filepath.Join(runtimeDir, "portal", "iam.json")
	store := NewStore(storePath)
	log.Printf("[iam] 身份与租户体系已就绪 path=%s tenants=%d users=%d", storePath, len(store.db.Tenants), len(store.db.Users))

	mux := http.NewServeMux()
	// 公开：存活探针 + 指标 API（兼容 platform.py / 大屏） + 大屏页
	mux.HandleFunc("/health", h.health)
	mux.HandleFunc("/healthz", h.health)
	mux.HandleFunc("/api/v1/metrics/alert_top10", h.alertTop10)
	mux.HandleFunc("/api/v1/metrics/dept_health", h.deptHealth)
	mux.HandleFunc("/api/v1/push", h.push)
	mux.HandleFunc("/dashboard", serveDashboard) // 监控大屏（公开，便于投屏）
	// 统一门户 SPA（公开加载，内部 API 由会话鉴权保护）
	mux.HandleFunc("/login", servePortal)
	mux.HandleFunc("/", servePortal)
	// 门户 API（会话鉴权 + RBAC）
	store.registerPortalRoutes(mux)

	// 网关中间件链（详细设计 8.1）：缓存(仅v1) → v1令牌鉴权 → 限流 → 会话注入 → 路由
	auth := newAuthConfig()
	limiter := newRateLimiter(rate, capacity)
	cache := newResponseCache(cacheTTL)
	gateway := middlewareChain(mux,
		cache.middleware,
		auth.middleware,
		limiter.middleware,
		store.sessionAttach,
	)

	srv := &http.Server{
		Addr:         addr,
		Handler:      gateway,
		ReadTimeout:  10 * time.Second,
		WriteTimeout: 10 * time.Second,
	}
	log.Printf("[gateway] 统一数据服务平台已启动 addr=%s", addr)
	log.Printf("[gateway] 门户: http://localhost%s/   大屏: http://localhost%s/dashboard", addr, addr)
	log.Printf("[gateway] 指标示例: curl 'http://localhost%s/api/v1/metrics/alert_top10?apikey=demo-key'", addr)
	if err := srv.ListenAndServe(); err != nil {
		log.Fatalf("[gateway] 服务异常退出: %v", err)
	}
}
