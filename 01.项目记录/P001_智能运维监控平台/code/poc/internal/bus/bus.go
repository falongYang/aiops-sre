// Package bus 进程内消息总线（受限 POC 用 Go channel 替代生产 Kafka）。
// 生产路径：检测/降噪任务经 Kafka 主题（alert-raw / alert-detected）解耦，见 03-环境文档。
package bus

import "postaiops/poc/internal/model"

// Bus 采集指标流与告警流的发布/订阅通道。
type Bus struct {
	Metrics chan model.MetricPoint
	Alerts  chan model.AlertEvent
}

// New 创建带缓冲的进程内总线。
func New() *Bus {
	return &Bus{
		Metrics: make(chan model.MetricPoint, 8192),
		Alerts:  make(chan model.AlertEvent, 8192),
	}
}
