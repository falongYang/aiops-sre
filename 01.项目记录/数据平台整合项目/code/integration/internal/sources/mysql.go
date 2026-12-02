// Package sources 提供示例源连接器。本文件为 MySQL Source 的占位实现。
// 用 struct + 模拟查询占位（详细设计 4.1/4.2 离线全量）。
// 真实实现替换为 database/sql + go-sql-driver/mysql，并通过 binlog/CDC
// 支持增量；接口与 Schema 发现逻辑保持不变。
package sources

import (
	"context"
	"time"

	"dataplatform/integration/internal/connector"
)

const mysqlBatch = 8

// MockRow 模拟一行 MySQL 记录（占位，真实实现由 sql.Rows 扫描得到）。
type MockRow struct {
	ID        int64     `col:"id"`
	System    string    `col:"system"`
	Metric    string    `col:"metric"`
	Value     float64   `col:"value"`
	EventTime time.Time `col:"event_time"`
}

// MySQLSource 模拟 MySQL 查询连接器，分页读取 MockRow。
type MySQLSource struct {
	table  string
	rows   []MockRow
	cursor int
	schema *connector.Schema
}

// NewMySQLSource 构造 MySQL Source；rows 为模拟查询结果集。
func NewMySQLSource(table string, rows []MockRow) *MySQLSource {
	return &MySQLSource{table: table, rows: rows}
}

// Open 执行“SELECT ... FROM table”（此处为占位）并推断 Schema。
func (s *MySQLSource) Open(ctx context.Context, conn connector.Config) error {
	s.schema = connector.InferSchema("mysql:"+s.table, s.toRecords())
	return nil
}

func (s *MySQLSource) toRecords() []connector.Record {
	recs := make([]connector.Record, 0, len(s.rows))
	for _, r := range s.rows {
		recs = append(recs, connector.Record{
			"id":         r.ID,
			"system":     r.System,
			"metric":     r.Metric,
			"value":      r.Value,
			"event_time": r.EventTime,
		})
	}
	return recs
}

// Read 分页返回一批记录；游标耗尽时 hasMore=false。
func (s *MySQLSource) Read(batch *connector.Batch) (bool, error) {
	batch.Records = batch.Records[:0]
	batch.Source = "mysql:" + s.table
	for len(batch.Records) < mysqlBatch && s.cursor < len(s.rows) {
		r := s.rows[s.cursor]
		batch.Records = append(batch.Records, connector.Record{
			"id":         r.ID,
			"system":     r.System,
			"metric":     r.Metric,
			"value":      r.Value,
			"event_time": r.EventTime,
		})
		s.cursor++
	}
	batch.Schema = s.schema
	return s.cursor < len(s.rows), nil
}

// Watermark 返回上一行事件时间作为增量位点。
func (s *MySQLSource) Watermark() time.Time {
	if s.cursor > 0 {
		return s.rows[s.cursor-1].EventTime
	}
	return time.Time{}
}

// Close 占位关闭。
func (s *MySQLSource) Close() error { return nil }
