// Package reliability 提供集成层的可靠性能力（详细设计 4.5）。
// 本文件实现“脏数据隔离到 quarantine 区”，供治理层复核。
package reliability

import (
	"encoding/json"
	"os"
	"path/filepath"
	"time"
)

// DirtyRecord 被隔离的脏数据条目。
type DirtyRecord struct {
	SourceSystem string      `json:"source_system"`
	JobID        string      `json:"job_id"`
	Reason       string      `json:"reason"` // 隔离原因（校验失败等）
	Raw          interface{} `json:"raw"`    // 原始记录，保留以备复核/补录
	At           time.Time   `json:"at"`
}

// Quarantine 脏数据隔离区（落地为 JSONL，模拟对象存储 quarantine 前缀）。
type Quarantine struct {
	dir string
}

// NewQuarantine 创建隔离区（dir 如 <root>/quarantine）。
func NewQuarantine(dir string) *Quarantine {
	return &Quarantine{dir: dir}
}

// Isolate 将一条脏数据追加写入隔离区。
func (q *Quarantine) Isolate(d DirtyRecord) error {
	if d.At.IsZero() {
		d.At = time.Now()
	}
	if err := os.MkdirAll(q.dir, 0o755); err != nil {
		return err
	}
	f, err := os.OpenFile(filepath.Join(q.dir, "dirty.jsonl"),
		os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	defer f.Close()
	b, err := json.Marshal(d)
	if err != nil {
		return err
	}
	if _, err := f.Write(append(b, '\n')); err != nil {
		return err
	}
	return nil
}

// Count 统计已隔离条数（用于运行态概览）。
func (q *Quarantine) Count() (int, error) {
	data, err := os.ReadFile(filepath.Join(q.dir, "dirty.jsonl"))
	if err != nil {
		if os.IsNotExist(err) {
			return 0, nil
		}
		return 0, err
	}
	n := 0
	for _, b := range data {
		if b == '\n' {
			n++
		}
	}
	return n, nil
}
