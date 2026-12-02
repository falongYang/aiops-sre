package main

import (
	"net/http"
	"os"
	"path/filepath"
)

// 统一门户前端：从可执行文件同级的 ../web 目录读取（构建产物 bin/service 位于 code/bin/，
// 故 ../web 即 code/service/web；亦兼容从 code/service 直接运行时的 ./web 回退）。
var (
	portalBytes    []byte
	dashboardBytes []byte
)

func init() {
	base := "web"
	cwd, _ := os.Getwd()
	exeDir := ""
	if exe, err := os.Executable(); err == nil {
		exeDir = filepath.Dir(exe)
	}
	// 依次探测 portal.html 所在目录（兼容 bin/service 与直接运行等多种启动方式）
	candidates := []string{
		filepath.Join(exeDir, "..", "service", "web"),
		filepath.Join(exeDir, "..", "web"),
		filepath.Join(cwd, "service", "web"),
		filepath.Join(cwd, "web"),
		"web",
	}
	for _, c := range candidates {
		if c == "" {
			continue
		}
		if _, e := os.Stat(filepath.Join(c, "portal.html")); e == nil {
			base = c
			break
		}
	}
	portalBytes, _ = os.ReadFile(filepath.Join(base, "portal.html"))
	dashboardBytes, _ = os.ReadFile(filepath.Join(base, "dashboard.html"))
}

func servePortal(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Write(portalBytes)
}

func serveDashboard(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Write(dashboardBytes)
}
