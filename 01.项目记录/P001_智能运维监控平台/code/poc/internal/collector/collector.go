// Package collector 生产化采集 Agent 代码骨架（设计 12.4）。
//
// 受限 POC 用 internal/sim 模拟指标；生产化由本 Agent 部署在 65 套业务系统侧，
// 真实采集指标/日志/变更并上报消息总线（Kafka）。本骨架复用 POC 已验证的数据契约
// model.MetricPoint，因此采集接入后，检测 → 动态基线 → 降噪 → RCA → 可视化 全链路零改动。
//
// 联调能力（本期增强）：采集 Agent 通过 HTTP 拉取"任意开源测试项目"暴露的指标端点，
// 支持两种常见开源格式（json_array / json_object）与自定义 Header，做到"换 GitHub 项目只改配置"。
//
// 生产件要点（注释标注，非 POC 范围）：
//   - 拉模式对接 JMX / Prometheus / 业务自定义 HTTP 指标端点（下方 HTTPPullCollector）。
//   - 推模式由业务埋点直推 Kafka（高优链路）。
//   - 变更采集对接 CMDB / 发布平台 Webhook → 写入变更事件（RCA 阶段4 证据）。
//   - 安全：内网专线 + mTLS；Agent 单二进制 <30MB，支持灰度与自监控。
package collector

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"time"

	"postaiops/poc/internal/model"
)

// Format 源数据格式。
type Format string

const (
	// FormatJSONArray 数组形态：[{ci,dept,metric,value,unit}]（多 CI 端点，指标自带归属）。
	FormatJSONArray Format = "json_array"
	// FormatJSONObject 对象形态：{metric: value, ...}（单 CI 源，所有指标归属同一业务系统）。
	FormatJSONObject Format = "json_object"
)

// Collector 单一采集源的抽象（一个业务系统可挂多个采集器）。
type Collector interface {
	Name() string
	Collect() ([]model.MetricPoint, error)
}

// Target 采集目标标识（对接 CMDB 的业务系统/部门）。
type Target struct {
	CIID   string // 配置项编码，如 D04-SYS1
	DeptID string // 部门编码，如 D04
	Host   string // 业务系统主机/服务地址
}

// HTTPPullCollector 拉模式采集器：周期抓取业务系统暴露的 JSON 指标端点。
// 生产件中替换为 Prometheus scrape 或 JMX exporter；此处用通用 HTTP JSON 演示契约。
type HTTPPullCollector struct {
	Target       Target
	URL          string            // 业务系统指标端点，如 http://host:port/metrics/json
	Client       *http.Client
	Format       Format            // 数据格式：json_array / json_object
	CIOverride   string            // json_object 格式下，所有指标的归属 CI
	DeptOverride string            // json_object 格式下，所有指标的归属部门
	Units        map[string]string // json_object 可选单位（metric -> unit）
	Headers      map[string]string // 自定义请求头（如鉴权、租户标识）
	now          func() time.Time
}

// metricDTO 业务系统上报的指标 JSON 形态（采集契约，json_array 格式）。
// ci/dept 可选：若业务系统在指标里自带归属（多 CI 端点），优先采用；否则回退到采集器 Target。
type metricDTO struct {
	CIID   string  `json:"ci,omitempty"`
	DeptID string  `json:"dept,omitempty"`
	Metric string  `json:"metric"`
	Value  float64 `json:"value"`
	Unit   string  `json:"unit"`
}

// Name 实现 Collector。
func (c *HTTPPullCollector) Name() string {
	return "http-pull:" + c.Target.CIID + "@" + c.URL
}

// Collect 拉取并解析一批指标点。
func (c *HTTPPullCollector) Collect() ([]model.MetricPoint, error) {
	now := time.Now()
	if c.now != nil {
		now = c.now()
	}
	cl := c.Client
	if cl == nil {
		cl = &http.Client{Timeout: 5 * time.Second}
	}
	req, err := http.NewRequest(http.MethodGet, c.URL, nil)
	if err != nil {
		return nil, fmt.Errorf("构造请求失败: %w", err)
	}
	for k, v := range c.Headers {
		req.Header.Set(k, v)
	}
	resp, err := cl.Do(req)
	if err != nil {
		return nil, fmt.Errorf("采集 %s 失败: %w", c.Target.CIID, err)
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		return nil, fmt.Errorf("读取 %s 响应失败: %w", c.Target.CIID, err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("采集 %s 返回非预期状态码 %d", c.Target.CIID, resp.StatusCode)
	}
	switch c.Format {
	case FormatJSONObject:
		return c.mapObject(body, now)
	case FormatJSONArray, "":
		return c.mapArray(body, now)
	default:
		return nil, fmt.Errorf("未知源格式 %q", c.Format)
	}
}

func (c *HTTPPullCollector) mapArray(body []byte, now time.Time) ([]model.MetricPoint, error) {
	var dtos []metricDTO
	if err := json.Unmarshal(body, &dtos); err != nil {
		return nil, fmt.Errorf("解析 %s 指标(json_array)失败: %w", c.Target.CIID, err)
	}
	pts := make([]model.MetricPoint, 0, len(dtos))
	for _, d := range dtos {
		// 优先采用指标自带归属（多 CI 端点），否则回退到采集器 Target
		ci := d.CIID
		if ci == "" {
			ci = c.Target.CIID
		}
		dept := d.DeptID
		if dept == "" {
			dept = c.Target.DeptID
		}
		pts = append(pts, model.MetricPoint{
			TS:     now,
			CIID:   ci,
			DeptID: dept,
			Metric: d.Metric,
			Value:  d.Value,
			Unit:   d.Unit,
		})
	}
	return pts, nil
}

func (c *HTTPPullCollector) mapObject(body []byte, now time.Time) ([]model.MetricPoint, error) {
	var m map[string]float64
	if err := json.Unmarshal(body, &m); err != nil {
		return nil, fmt.Errorf("解析 %s 指标(json_object)失败: %w", c.Target.CIID, err)
	}
	ci := c.CIOverride
	if ci == "" {
		ci = c.Target.CIID
	}
	dept := c.DeptOverride
	if dept == "" {
		dept = c.Target.DeptID
	}
	pts := make([]model.MetricPoint, 0, len(m))
	for k, v := range m {
		pts = append(pts, model.MetricPoint{
			TS:     now,
			CIID:   ci,
			DeptID: dept,
			Metric: k,
			Value:  v,
			Unit:   c.Units[k],
		})
	}
	return pts, nil
}

// Agent 采集 Agent：聚合多个采集器，按节拍上报到总线（Kafka/进程内 chan）。
type Agent struct {
	Target     Target
	Collectors []Collector
	Interval   time.Duration
}

// Run 持续采集并写入 out 通道，直到 ctx 取消。生产件中 out 为 Kafka producer 的发送封装。
func (a *Agent) Run(ctx context.Context, out chan<- model.MetricPoint) error {
	interval := a.Interval
	if interval <= 0 {
		interval = 15 * time.Second // 生产默认 15s 采集节拍
	}
	tick := time.NewTicker(interval)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-tick.C:
			for _, col := range a.Collectors {
				pts, err := col.Collect()
				if err != nil {
					// 单采集器失败不应中断整体（生产件计入自监控/告警）
					continue
				}
				for _, p := range pts {
					select {
					case out <- p:
					case <-ctx.Done():
						return ctx.Err()
					}
				}
			}
		}
	}
}

// NewHTTPPull 便捷构造一个 HTTP 拉取采集器（json_array 默认格式）。
func NewHTTPPull(t Target, url string) *HTTPPullCollector {
	return &HTTPPullCollector{Target: t, URL: url}
}

// Parse 解析已获取的响应体为指标点（供连通性测试复用，避免重复拉取）。
func (c *HTTPPullCollector) Parse(body []byte) ([]model.MetricPoint, error) {
	now := time.Now()
	if c.now != nil {
		now = c.now()
	}
	switch c.Format {
	case FormatJSONObject:
		return c.mapObject(body, now)
	case FormatJSONArray, "":
		return c.mapArray(body, now)
	default:
		return nil, fmt.Errorf("未知源格式 %q", c.Format)
	}
}
