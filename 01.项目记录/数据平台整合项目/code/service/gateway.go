package main

import (
	"bytes"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"
)

// -----------------------------------------------------------------------------
// 数据服务层 · API 网关骨架（详细设计 8.1 节）
// 纯标准库实现：鉴权（Token/密钥占位）、限流、缓存加速占位。
// 后续可平滑替换为 APISIX/Kong（详细设计 3.3 技术栈选型“服务网关”）。
// -----------------------------------------------------------------------------

// ---- 鉴权（Token / 密钥占位） ----
// 设计对应 8.1：统一鉴权（Token/密钥）、分组授权。
// 占位实现：从环境变量读取合法凭证；离线演示默认放行 demo-token / demo-key。
type authConfig struct {
	tokens map[string]bool // Bearer token 集合
	keys   map[string]bool // apikey 集合
}

func newAuthConfig() *authConfig {
	c := &authConfig{tokens: map[string]bool{}, keys: map[string]bool{}}
	// 默认演示凭证（占位）。生产由密钥管理/KMS 注入，不落库。
	for _, t := range splitEnv("API_TOKENS", "demo-token") {
		c.tokens[t] = true
	}
	for _, k := range splitEnv("API_KEYS", "demo-key") {
		c.keys[k] = true
	}
	return c
}

func splitEnv(name, def string) []string {
	v := getenv(name, def)
	var out []string
	for _, p := range strings.Split(v, ",") {
		if p = strings.TrimSpace(p); p != "" {
			out = append(out, p)
		}
	}
	return out
}

// authMiddleware 校验 Authorization: Bearer <token> 或 ?apikey=<key>。
// 仅对 v1 指标/推送接口生效；门户类接口由会话中间件（sessionAttach + RBAC guard）负责鉴权。
func (c *authConfig) middleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// 仅对 /api/v1/ 下的指标与推送接口做 Token 校验
		if !strings.HasPrefix(r.URL.Path, "/api/v1/") {
			next.ServeHTTP(w, r)
			return
		}
		token := ""
		if ah := r.Header.Get("Authorization"); strings.HasPrefix(ah, "Bearer ") {
			token = strings.TrimSpace(strings.TrimPrefix(ah, "Bearer "))
		}
		key := r.URL.Query().Get("apikey")
		if (token != "" && c.tokens[token]) || (key != "" && c.keys[key]) {
			next.ServeHTTP(w, r)
			return
		}
		writeJSONError(w, http.StatusUnauthorized, "unauthorized", "缺少或无效的 Token/密钥（演示可用 demo-token / apikey=demo-key）")
	})
}

// ---- 限流（令牌桶，按客户端 IP） ----
// 设计对应 8.1 “限流”占位；生产可下沉至网关/Redis 计数器。
type rateLimiter struct {
	mu       sync.Mutex
	buckets  map[string]*tokenBucket
	rate     float64 // 每秒补充
	capacity float64
}

type tokenBucket struct {
	tokens float64
	last   time.Time
}

func newRateLimiter(rate, capacity float64) *rateLimiter {
	return &rateLimiter{buckets: map[string]*tokenBucket{}, rate: rate, capacity: capacity}
}

func (rl *rateLimiter) allow(ip string) bool {
	rl.mu.Lock()
	defer rl.mu.Unlock()
	b, ok := rl.buckets[ip]
	if !ok {
		b = &tokenBucket{tokens: rl.capacity, last: time.Now()}
		rl.buckets[ip] = b
	}
	now := time.Now()
	elapsed := now.Sub(b.last).Seconds()
	b.tokens = minf(rl.capacity, b.tokens+elapsed*rl.rate)
	b.last = now
	if b.tokens >= 1 {
		b.tokens--
		return true
	}
	return false
}

func (rl *rateLimiter) middleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ip := clientIP(r)
		if !rl.allow(ip) {
			w.Header().Set("Retry-After", "1")
			writeJSONError(w, http.StatusTooManyRequests, "rate_limited", "请求过于频繁，请稍后重试")
			return
		}
		next.ServeHTTP(w, r)
	})
}

func clientIP(r *http.Request) string {
	if xff := r.Header.Get("X-Forwarded-For"); xff != "" {
		return strings.TrimSpace(strings.Split(xff, ",")[0])
	}
	if xri := r.Header.Get("X-Real-IP"); xri != "" {
		return xri
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		return r.RemoteAddr
	}
	return host
}

// ---- 缓存加速占位 ----
// 设计对应 8.1 “缓存加速”：对只读 GET 按 key 缓存 TTL 秒，降低 Gold 查询压力。
// 生产可替换为 Redis/物化视图（详细设计 10 性能设计）。
type responseCache struct {
	mu      sync.RWMutex
	entries map[string]*cacheEntry
	ttl     time.Duration
}

type cacheEntry struct {
	body     []byte
	header   http.Header
	status   int
	expireAt time.Time
}

func newResponseCache(ttl time.Duration) *responseCache {
	return &responseCache{entries: map[string]*cacheEntry{}, ttl: ttl}
}

func (c *responseCache) middleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			next.ServeHTTP(w, r)
			return
		}
		// 仅缓存 v1 指标接口；门户类 API 带会话上下文，不缓存以免跨用户串数据
		if !strings.HasPrefix(r.URL.Path, "/api/v1/") {
			next.ServeHTTP(w, r)
			return
		}
		key := r.URL.RequestURI()
		if e, ok := c.get(key); ok {
			w.Header().Set("X-Cache", "HIT")
			writeFromCache(w, e)
			return
		}
		rec := &responseRecorder{ResponseWriter: w, status: http.StatusOK, buf: &bytes.Buffer{}}
		next.ServeHTTP(rec, r)
		if rec.status == http.StatusOK {
			c.set(key, rec)
		}
		// 已写入客户端，无需再写一遍（rec 同时透传）
	})
}

func (c *responseCache) get(key string) (*cacheEntry, bool) {
	c.mu.RLock()
	defer c.mu.RUnlock()
	e, ok := c.entries[key]
	if !ok || time.Now().After(e.expireAt) {
		return nil, false
	}
	return e, true
}

func (c *responseCache) set(key string, rec *responseRecorder) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.entries[key] = &cacheEntry{
		body:     append([]byte(nil), rec.buf.Bytes()...),
		header:   rec.Header().Clone(),
		status:   rec.status,
		expireAt: time.Now().Add(c.ttl),
	}
}

// responseRecorder 同时写回客户端并缓存响应体。
type responseRecorder struct {
	http.ResponseWriter
	status int
	buf    *bytes.Buffer
}

func (r *responseRecorder) WriteHeader(code int) {
	r.status = code
	r.ResponseWriter.WriteHeader(code)
}

func (r *responseRecorder) Write(b []byte) (int, error) {
	r.buf.Write(b)
	return r.ResponseWriter.Write(b)
}

func writeFromCache(w http.ResponseWriter, e *cacheEntry) {
	for k, vs := range e.header {
		if k == "Content-Length" {
			continue
		}
		for _, v := range vs {
			w.Header().Add(k, v)
		}
	}
	w.Header().Set("Content-Length", itoa(len(e.body)))
	w.WriteHeader(e.status)
	w.Write(e.body)
}

// middlewareChain 顺序：缓存 → 鉴权 → 限流 → 路由。
func middlewareChain(h http.Handler, chain ...func(http.Handler) http.Handler) http.Handler {
	for i := len(chain) - 1; i >= 0; i-- {
		h = chain[i](h)
	}
	return h
}

// 避免在标准库之外引入；minf 为内部小工具。
func minf(a, b float64) float64 {
	if a < b {
		return a
	}
	return b
}
