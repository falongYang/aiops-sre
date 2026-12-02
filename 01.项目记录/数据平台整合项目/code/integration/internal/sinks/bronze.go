// Package sinks 提供示例目标连接器。本文件为 Bronze 区 Sink 的本地文件实现。
// 用本地文件模拟对象存储（S3/OSS/MinIO 兼容），写入 Medallion 的 Bronze 层
// （不可变、追加、保留原始格式，详细设计 5.0 / 4.1）。真实实现替换为
// 对象存储 SDK 的 PutObject / multipart commit。
package sinks

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"time"

	"dataplatform/integration/internal/connector"
)

// BronzeSink 将批次以 JSONL 追加写入 Bronze 区，按 source_system/日期 分区，
// 对应 Iceberg Bronze 表的分区策略（详细设计 5.1）。
type BronzeSink struct {
	root         string
	sourceSystem string
	file         *os.File
	enc          *json.Encoder
}

// NewBronzeSink 构造 Bronze Sink（root/sourceSystem 也可在 Open 时由配置覆盖）。
func NewBronzeSink(root, sourceSystem string) *BronzeSink {
	return &BronzeSink{root: root, sourceSystem: sourceSystem}
}

// Open 解析配置并打开当日分区文件（追加模式）。
func (s *BronzeSink) Open(ctx context.Context, conn connector.Config) error {
	if r, _ := conn["root"].(string); r != "" {
		s.root = r
	}
	if src, _ := conn["source_system"].(string); src != "" {
		s.sourceSystem = src
	}
	if s.root == "" {
		s.root = "."
	}
	if s.sourceSystem == "" {
		s.sourceSystem = "unknown"
	}
	dir := filepath.Join(s.root, "bronze", s.sourceSystem)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	day := time.Now().Format("2006-01-02")
	f, err := os.OpenFile(filepath.Join(dir, "part-"+day+".jsonl"),
		os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	s.file = f
	s.enc = json.NewEncoder(f)
	return nil
}

// Write 逐条包裹 ingest 元数据后落盘，保留原始 payload（系统记录不可变）。
func (s *BronzeSink) Write(batch *connector.Batch) error {
	for _, rec := range batch.Records {
		envelope := map[string]interface{}{
			"src_system": batch.Source,
			"payload":    rec,
			"ingest_ts":  time.Now().Format(time.RFC3339),
			"schema":     schemaNames(batch.Schema),
		}
		if err := s.enc.Encode(envelope); err != nil {
			return err
		}
	}
	return nil
}

// Commit 模拟对象存储 multipart 提交（此处 flush 落盘，保证幂等可重放）。
func (s *BronzeSink) Commit(offset interface{}) error {
	if s.file != nil {
		return s.file.Sync()
	}
	return nil
}

// Close 关闭分区文件。
func (s *BronzeSink) Close() error {
	if s.file != nil {
		return s.file.Close()
	}
	return nil
}

func schemaNames(sc *connector.Schema) []string {
	if sc == nil {
		return nil
	}
	names := make([]string, 0, len(sc.Fields))
	for _, f := range sc.Fields {
		names = append(names, f.Name)
	}
	return names
}
