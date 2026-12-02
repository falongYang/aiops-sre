package connector

import (
	"context"
	"fmt"
	"time"
)

// ProxyReader 本地代理（SHIR 式）接入包装（详细设计 4.4 混合集成）。
//
// 部署于本地/IDC/国产化网络，出站加密连接，承载无法直连的数据源
// （legacy / 国产化系统）。本项目 65 套系统中剩余 2 套通过本地代理接入
// （实施 E008 负责）。真实实现中 Open 会建立到本地代理的出站加密隧道，
// 此处用打标方式演示“经本地代理中转”的语义，不引入外部依赖。
type ProxyReader struct {
	inner Reader
	agent string // 本地代理实例标识，如 "local-agent-shir-01"
}

// NewProxyReader 将任意 Reader 包装为经本地代理接入的 Reader。
func NewProxyReader(inner Reader, agent string) *ProxyReader {
	return &ProxyReader{inner: inner, agent: agent}
}

// Open 在连接配置中打标代理，再委托内部 Reader 打开。
func (p *ProxyReader) Open(ctx context.Context, conn Config) error {
	conn["_via_local_agent"] = p.agent
	return p.inner.Open(ctx, conn)
}

// Read 委托读取，并在批次来源上标注代理通道。
func (p *ProxyReader) Read(batch *Batch) (bool, error) {
	more, err := p.inner.Read(batch)
	if err == nil && batch != nil && batch.Source != "" {
		batch.Source = fmt.Sprintf("%s(proxy:%s)", batch.Source, p.agent)
	}
	return more, err
}

// Watermark 透传内部位点。
func (p *ProxyReader) Watermark() time.Time { return p.inner.Watermark() }

// Close 透传关闭。
func (p *ProxyReader) Close() error { return p.inner.Close() }
