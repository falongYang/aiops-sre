package main

import (
	"encoding/json"
	"net/http"
	"os"
	"strconv"
)

// getenv 读取环境变量，缺失时返回默认值。
func getenv(name, def string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return def
}

// itoa 整型转字符串（避免引入 strconv 多处调用时的可读性噪音）。
func itoa(n int) string { return strconv.Itoa(n) }

// atoi 解析整型，失败回退默认。
func atoi(s string, def int) int {
	if v, err := strconv.Atoi(s); err == nil {
		return v
	}
	return def
}

// atof 解析浮点，失败回退默认。
func atof(s string, def float64) float64 {
	if v, err := strconv.ParseFloat(s, 64); err == nil {
		return v
	}
	return def
}

// writeJSON 以 JSON 写回响应。
func writeJSON(w http.ResponseWriter, status int, v interface{}) {
	body, err := json.Marshal(v)
	if err != nil {
		writeJSONError(w, http.StatusInternalServerError, "encode_error", "响应序列化失败")
		return
	}
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	w.Write(body)
}

// apiEnvelope 统一响应信封，便于前端/大屏与告警推送一致解析。
type apiEnvelope struct {
	Code        int         `json:"code"`
	Message     string      `json:"message"`
	Data        interface{} `json:"data,omitempty"`
	TraceID     string      `json:"trace_id,omitempty"`
	GeneratedAt string      `json:"generated_at,omitempty"`
}

func writeJSONError(w http.ResponseWriter, status int, _code, msg string) {
	writeJSON(w, status, apiEnvelope{Code: status, Message: msg})
}

func writeOK(w http.ResponseWriter, data interface{}, generatedAt string) {
	writeJSON(w, http.StatusOK, apiEnvelope{Code: 0, Message: "ok", Data: data, GeneratedAt: generatedAt})
}
