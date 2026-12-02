// Package connector 定义数据集成层的连接器抽象与作业模型。
// 对应《数据平台详细设计》第 4 节：4.1 连接器抽象、4.2 同步作业模型、
// 4.3 自动 Schema 发现、4.4 本地代理混合接入、4.5 可靠性。
//
// 设计原则：统一 Source/Writer 接口，新增数据源只需实现插件并注册，
// 避免“每源一套代码”（对标 DataWorks 集成 / ADF 连接器 / Glue）。
package connector

import (
	"context"
	"time"
)

// Mode 对应详细设计 4.2 的作业模式。
type Mode string

const (
	ModeOffline     Mode = "offline"     // 离线全量
	ModeIncremental Mode = "incremental" // 增量（位点/时间戳/日志位点）
	ModeRealtime    Mode = "realtime"    // 实时（CDC -> Kafka -> Flink）
)

// Valid 校验作业模式是否合法。
func (m Mode) Valid() bool {
	switch m {
	case ModeOffline, ModeIncremental, ModeRealtime:
		return true
	}
	return false
}

// Config 连接配置，键值对形式，便于插件化扩展（不绑定具体结构体）。
type Config map[string]interface{}

// Field 自动 Schema 发现推断出的字段定义（详细设计 4.3 Crawler）。
type Field struct {
	Name string `json:"name"`
	Type string `json:"type"` // string/int64/float64/bool/time/null
}

// Schema 推断出的结构，写入元数据目录供治理层消费。
type Schema struct {
	Fields      []Field  `json:"fields"`
	Source      string   `json:"source"`
	DiscoveredAt time.Time `json:"discovered_at"`
}

// Record 单行记录（弱 schema，保留原始格式落 Bronze）。
type Record map[string]interface{}

// Batch 一批读取/写入的记录。
type Batch struct {
	Records   []Record `json:"records"`
	Schema    *Schema  `json:"-"`
	Watermark time.Time `json:"watermark"`
	Source    string   `json:"source"`
}

// Offset 断点续传位点（详细设计 4.5）。持久化到本地文件后可恢复。
type Offset struct {
	Watermark    time.Time `json:"watermark"`
	Position     int64     `json:"position"` // 行号 / Kafka offset / 日志位点
	CheckpointAt time.Time `json:"checkpoint_at"`
}

// Reader 源连接器抽象（详细设计 4.1）。
// 读取支持离线/增量；Watermark 返回当前增量位点。
type Reader interface {
	Open(ctx context.Context, conn Config) error
	Read(batch *Batch) (bool, error) // 返回 (是否还有更多, error)
	Watermark() time.Time             // 增量位点
	Close() error
}

// Writer 目标连接器抽象（详细设计 4.1）。统一写入 Bronze 原始区。
type Writer interface {
	Open(ctx context.Context, conn Config) error
	Write(batch *Batch) error
	Commit(offset interface{}) error // 提交位点（幂等写入）
	Close() error
}

// Job 同步作业模型（详细设计 4.2 全增量一体）。
// 首跑全量落 Bronze，后续按 Offset 续传并自动合并（学 DataWorks）。
type Job struct {
	ID            string    `json:"id"`
	Name          string    `json:"name"`
	Mode          Mode      `json:"mode"`
	Schedule      string    `json:"schedule"`     // cron 或 "@daily"/"@every 1m"
	Source        string    `json:"source"`       // 源连接器名
	Sink          string    `json:"sink"`         // 目标连接器名
	SourceConfig  Config    `json:"source_config"`
	SinkConfig    Config    `json:"sink_config"`
	Offset        Offset    `json:"offset"`        // 断点续传位点
	ViaLocalAgent bool      `json:"via_local_agent"` // 本地代理混合接入（详细设计 4.4）
}
