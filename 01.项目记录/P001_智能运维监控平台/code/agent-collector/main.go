// aiops-agent · 轻量采集 Agent（Go）
// 对应设计文档 V2.1 COLLECT-04：自研轻量 Agent，兼容 Prometheus Exporter，
// 定时上报，自动采集进程/端口写入 CMDB，断线本地缓冲续传。
// 负责人：E005 开发 ｜ 骨架日期：2026-10-29 ｜ 完整插件：11-12
package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

// MetricPoint 统一指标协议（6.5）：强制打标签 business_system
type MetricPoint struct {
	Timestamp int64             `json:"timestamp"` // ms
	Metric    string            `json:"metric"`
	Value     float64           `json:"value"`
	Tags      map[string]string `json:"tags"`
}

type AgentConfig struct {
	ServerURL      string // 采集网关 http://gateway:8080
	BusinessSystem string // crm / auth_server（强制）
	Env            string // prod / test
	CiCode         string // 本机 CI 编码
	IntervalSec    int    // 采集周期：10/30/60
	BufferDir      string // 断线缓冲目录
}

var hostPlugins = []func() []MetricPoint{
	collectCPU, collectMem, collectDisk, // 主机插件（一期）
	// TODO(E005): MySQL 插件（连接数/慢查询）、Nginx 插件、自定义插件框架
}

func main() {
	cfg := &AgentConfig{}
	flag.StringVar(&cfg.ServerURL, "server", "http://127.0.0.1:8080", "采集网关地址")
	flag.StringVar(&cfg.BusinessSystem, "biz", "crm", "归属业务系统标签")
	flag.StringVar(&cfg.Env, "env", "prod", "环境标签")
	flag.StringVar(&cfg.CiCode, "ci", "", "本机CI编码（注册后自动分配）")
	flag.IntVar(&cfg.IntervalSec, "interval", 30, "采集周期秒")
	flag.StringVar(&cfg.BufferDir, "buffer", "./buffer", "断线本地缓冲目录")
	flag.Parse()

	if cfg.CiCode == "" {
		hostname, _ := os.Hostname()
		cfg.CiCode = hostname // TODO: 注册接口 /collect/agent/register 获取正式 ci_code
	}
	_ = os.MkdirAll(cfg.BufferDir, 0o755)

	log.Printf("aiops-agent 启动 biz=%s ci=%s interval=%ds", cfg.BusinessSystem, cfg.CiCode, cfg.IntervalSec)
	ticker := time.NewTicker(time.Duration(cfg.IntervalSec) * time.Second)
	for range ticker.C {
		points := collectAll(cfg)
		if len(points) == 0 {
			continue
		}
		if err := report(cfg, points); err != nil {
			log.Printf("上报失败，落盘缓冲: %v", err)
			buffer(cfg, points) // 断线缓冲，恢复后续传
		}
	}
}

func collectAll(cfg *AgentConfig) []MetricPoint {
	var all []MetricPoint
	ts := time.Now().UnixMilli()
	for _, p := range hostPlugins {
		for _, m := range p() {
			m.Timestamp = ts
			if m.Tags == nil {
				m.Tags = map[string]string{}
			}
			// 强制打标签（COLLECT-09）
			m.Tags["ci_code"] = cfg.CiCode
			m.Tags["business_system"] = cfg.BusinessSystem
			m.Tags["env"] = cfg.Env
			all = append(all, m)
		}
	}
	return all
}

// report 批量上报 POST /collect/metrics（网关限流，失败返回 error）
func report(cfg *AgentConfig, points []MetricPoint) error {
	body, _ := json.Marshal(points)
	req, err := http.NewRequest("POST", cfg.ServerURL+"/api/v1/collect/metrics", bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	client := &http.Client{Timeout: 10 * time.Second}
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return errHTTP(resp.StatusCode)
	}
	return nil
}

type httpErr int

func (e httpErr) Error() string { return "gateway http status " + string(rune(e)) }
func errHTTP(code int) error    { return httpErr(code) }

// buffer 断线时本地落盘（JSON Lines），网络恢复后由 flushBuffer 续传
func buffer(cfg *AgentConfig, points []MetricPoint) {
	data, _ := json.Marshal(points)
	name := filepath.Join(cfg.BufferDir, time.Now().Format("20060102150405")+".jsonl")
	_ = os.WriteFile(name, append(data, '\n'), 0o644)
}

// ---------- 主机插件（Linux；Windows 侧由 E008 部署时验证） ----------
// 使用 /proc 读取，避免 CGO 依赖；生产可替换 gopsutil

func collectCPU() []MetricPoint   { return readProcStat() }   // system.cpu.usage
func collectMem() []MetricPoint   { return readProcMeminfo() } // system.mem.usage
func collectDisk() []MetricPoint  { return readDiskUsage() }   // system.disk.usage
func readProcStat() []MetricPoint {
	// TODO(E005): 解析 /proc/stat 计算 CPU 使用率
	return nil
}
func readProcMeminfo() []MetricPoint {
	// TODO(E005): 解析 /proc/meminfo 计算 MemUsed%
	return nil
}
func readDiskUsage() []MetricPoint {
	// TODO(E005): 遍历挂载点计算磁盘使用率（>85% 告警联动）
	return nil
}
