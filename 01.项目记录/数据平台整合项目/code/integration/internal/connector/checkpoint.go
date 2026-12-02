package connector

import (
	"encoding/json"
	"os"
	"path/filepath"
	"time"
)

// CheckpointStore 将 Offset 持久化到本地文件，支撑断点续传（详细设计 4.5）。
// 恢复时读取最近一次位点，作业从断点继续，避免重复消费或丢失。
// 真实环境可替换为分布式 KV / 数据库；此处用本地文件保证离线可构建。
type CheckpointStore struct {
	path string
}

// NewCheckpointStore 按作业 ID 生成独立的位点文件：<dir>/offsets/<jobID>.json
func NewCheckpointStore(dir, jobID string) *CheckpointStore {
	return &CheckpointStore{path: filepath.Join(dir, "offsets", jobID+".json")}
}

// Load 读取已持久化的位点；不存在或损坏时返回 (零值, false)。
func (s *CheckpointStore) Load() (Offset, bool) {
	data, err := os.ReadFile(s.path)
	if err != nil {
		return Offset{}, false
	}
	var o Offset
	if err := json.Unmarshal(data, &o); err != nil {
		return Offset{}, false
	}
	return o, true
}

// Save 持久化位点（自动补写 CheckpointAt）。
func (s *CheckpointStore) Save(o Offset) error {
	o.CheckpointAt = time.Now()
	data, err := json.MarshalIndent(o, "", "  ")
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(s.path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(s.path, data, 0o644)
}
