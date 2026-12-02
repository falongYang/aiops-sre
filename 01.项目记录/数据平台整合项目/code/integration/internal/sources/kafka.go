// Package sources 提供示例源连接器。本文件为 Kafka Source 的进程内模拟实现。
// 用内存 channel 模拟从 broker 消费（详细设计 4.1/4.2 实时与增量）。
// 真实实现替换为 sarama/confluent-kafka-go 等客户端，接口保持不变。
package sources

import (
	"context"
	"time"

	"dataplatform/integration/internal/connector"
)

const kafkaBatch = 8

// KafkaSource 通过内部 channel 推送样本并拉取成批，模拟 Kafka 消费。
type KafkaSource struct {
	topic     string
	ch        chan connector.Record
	gen       []connector.Record
	watermark time.Time
	schema    *connector.Schema
}

// NewKafkaSource 构造 Kafka Source；seed 为模拟 topic 中的样本消息。
func NewKafkaSource(topic string, seed []connector.Record) *KafkaSource {
	return &KafkaSource{topic: topic, gen: seed}
}

// Open 启动“broker”推送 goroutine 并推断 Schema（自动 Schema 发现）。
func (s *KafkaSource) Open(ctx context.Context, conn connector.Config) error {
	s.ch = make(chan connector.Record, len(s.gen)+1)
	go func() {
		defer close(s.ch)
		for _, r := range s.gen {
			select {
			case <-ctx.Done():
				return
			case s.ch <- r:
			}
		}
	}()
	s.schema = connector.InferSchema("kafka:"+s.topic, s.gen)
	return nil
}

// Read 从 channel 拉取一个批次；到达 200ms 静默或 channel 关闭即返回。
func (s *KafkaSource) Read(batch *connector.Batch) (bool, error) {
	batch.Records = batch.Records[:0]
	batch.Source = "kafka:" + s.topic
	deadline := time.After(200 * time.Millisecond)
	for len(batch.Records) < kafkaBatch {
		select {
		case rec, ok := <-s.ch:
			if !ok {
				batch.Schema = s.schema
				return len(batch.Records) > 0, nil
			}
			rec["_topic"] = s.topic
			batch.Records = append(batch.Records, rec)
			s.watermark = time.Now()
		case <-deadline:
			batch.Schema = s.schema
			return len(batch.Records) > 0, nil
		}
	}
	batch.Schema = s.schema
	return true, nil
}

// Watermark 返回最近一条消息的处理时间作为增量位点。
func (s *KafkaSource) Watermark() time.Time { return s.watermark }

// Close 关闭 channel（幂等）。
func (s *KafkaSource) Close() error { return nil }
