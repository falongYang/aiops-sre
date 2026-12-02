// Command integrate 是数据集成层脚手架的端到端演示：
//   - 注册连接器插件；
//   - 跑通「读取 -> 脏数据校验/隔离 -> 写入 Bronze」骨架；
//   - 演示断点续传、失败指数退避重试、本地代理混合接入。
//
// 全部用内存/文件模拟，不连接真实数据库，可直接 `go run ./cmd/integrate`。
package main

import (
	"context"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"time"

	"dataplatform/integration/internal/connector"
	"dataplatform/integration/internal/engine"
	"dataplatform/integration/internal/reliability"
	"dataplatform/integration/internal/sinks"
	"dataplatform/integration/internal/sources"
)

func main() {
	workDir, err := os.MkdirTemp("", "integration-demo-")
	if err != nil {
		log.Fatalf("创建临时目录失败: %v", err)
	}
	defer os.RemoveAll(workDir)
	log.SetFlags(log.LstdFlags | log.Lmicroseconds)

	// 注册连接器插件（对应“如何新增连接器插件”）。
	registerConnectors()

	log.Printf("演示工作目录: %s", workDir)

	runKafkaToBronze(workDir)       // 用例1：Kafka 实时/增量 -> Bronze
	runMySQLToBronze(workDir)        // 用例2：MySQL 离线全量 -> Bronze（含脏数据隔离 + 本地代理）
	runRetryDemo(workDir)            // 用例3：失败指数退避重试

	printSummary(workDir)
}

func registerConnectors() {
	connector.RegisterSource("kafka", func() connector.Reader {
		return sources.NewKafkaSource("alerts", nil)
	})
	connector.RegisterSink("bronze", func() connector.Writer {
		return sinks.NewBronzeSink("", "")
	})
}

// runKafkaToBronze：实时/增量模式，进程内 channel 模拟消费。
func runKafkaToBronze(workDir string) {
	log.Println("===== 用例1：Kafka(realtime) -> Bronze =====")
	seed := []connector.Record{
		{"alert_id": "A1", "system": "SYS-A", "level": "P1", "cnt": 12},
		{"alert_id": "A2", "system": "SYS-B", "level": "P2", "cnt": 5},
		{"alert_id": "A3", "system": "SYS-A", "level": "P3", "cnt": 3},
		{"alert_id": "A4", "system": "SYS-C", "level": "P1", "cnt": 8},
	}
	src := sources.NewKafkaSource("alerts", seed)
	sink := sinks.NewBronzeSink(workDir, "kafka_alerts")

	job := &connector.Job{
		ID:       "job_kafka_bronze",
		Name:     "kafka->bronze",
		Mode:     connector.ModeRealtime,
		Schedule: "* * * * *",
		Source:   "kafka",
		Sink:     "bronze",
		SourceConfig: connector.Config{"topic": "alerts"},
		SinkConfig:   connector.Config{"root": workDir, "source_system": "kafka_alerts"},
	}
	r := &engine.Runner{
		Job:         job,
		Reader:      src,
		Writer:      sink,
		Retry:       connector.RetryConfig{MaxAttempts: 5, BaseDelay: 50 * time.Millisecond, MaxDelay: 2 * time.Second},
		Checkpoint:  connector.NewCheckpointStore(workDir, job.ID),
		Quarantine:  reliability.NewQuarantine(filepath.Join(workDir, "quarantine")),
	}
	if err := r.Run(context.Background()); err != nil {
		log.Fatalf("kafka job 失败: %v", err)
	}
}

// runMySQLToBronze：离线全量，经本地代理接入（剩余 2 套系统之一），
// 并带脏数据（value 为负）演示隔离。
func runMySQLToBronze(workDir string) {
	log.Println("===== 用例2：MySQL(offline, via local-agent) -> Bronze（含脏数据隔离）=====")
	rows := []sources.MockRow{
		{ID: 1, System: "SYS-D", Metric: "cpu", Value: 88.5, EventTime: time.Now()},
		{ID: 2, System: "SYS-D", Metric: "mem", Value: 60.0, EventTime: time.Now()},
		{ID: 3, System: "SYS-E", Metric: "disk", Value: -5.0, EventTime: time.Now()}, // 脏数据：负值
	}
	base := sources.NewMySQLSource("metrics", rows)
	// 本地代理混合接入（详细设计 4.4）：包装为经 local-agent 中转的 Reader。
	src := connector.NewProxyReader(base, "local-agent-shir-01")

	sink := sinks.NewBronzeSink(workDir, "mysql_metrics")
	job := &connector.Job{
		ID:            "job_mysql_bronze",
		Name:          "mysql->bronze",
		Mode:          connector.ModeOffline,
		Schedule:      "@daily",
		Source:        "mysql",
		Sink:          "bronze",
		ViaLocalAgent: true,
		SourceConfig:  connector.Config{"table": "metrics"},
		SinkConfig:    connector.Config{"root": workDir, "source_system": "mysql_metrics"},
	}
	r := &engine.Runner{
		Job:        job,
		Reader:     src,
		Writer:     sink,
		Retry:      connector.RetryConfig{MaxAttempts: 5, BaseDelay: 50 * time.Millisecond, MaxDelay: 2 * time.Second},
		Checkpoint: connector.NewCheckpointStore(workDir, job.ID),
		Quarantine: reliability.NewQuarantine(filepath.Join(workDir, "quarantine")),
		Validator: func(rec connector.Record) error {
			if v, ok := rec["value"].(float64); ok && v < 0 {
				return fmt.Errorf("value 为负数: %v", v)
			}
			return nil
		},
	}
	if err := r.Run(context.Background()); err != nil {
		log.Fatalf("mysql job 失败: %v", err)
	}
}

// runRetryDemo：用会前两次失败的 Sink 演示指数退避重试最终成功。
func runRetryDemo(workDir string) {
	log.Println("===== 用例3：失败指数退避重试（前2次失败，第3次成功）=====")
	seed := []connector.Record{{"k": "v1"}, {"k": "v2"}, {"k": "v3"}}
	src := sources.NewKafkaSource("retry_topic", seed)
	inner := sinks.NewBronzeSink(workDir, "retry_demo")
	sink := &flakySink{inner: inner, fails: 2}

	job := &connector.Job{
		ID:       "job_retry_demo",
		Name:     "retry-demo",
		Mode:     connector.ModeIncremental,
		Source:   "kafka",
		Sink:     "bronze",
		SinkConfig: connector.Config{"root": workDir, "source_system": "retry_demo"},
	}
	r := &engine.Runner{
		Job:        job,
		Reader:     src,
		Writer:     sink,
		Retry:      connector.RetryConfig{MaxAttempts: 5, BaseDelay: 20 * time.Millisecond, MaxDelay: 500 * time.Millisecond},
		Checkpoint: connector.NewCheckpointStore(workDir, job.ID),
		Quarantine: reliability.NewQuarantine(filepath.Join(workDir, "quarantine")),
	}
	if err := r.Run(context.Background()); err != nil {
		log.Fatalf("retry demo 失败: %v", err)
	}
	log.Printf("重试演示成功：内层 Write 共被调用 %d 次（前 %d 次失败）", sink.attempts, sink.fails)
}

// flakySink 演示用：前 fails 次 Write 返回瞬时错误，之后成功。
type flakySink struct {
	inner    *sinks.BronzeSink
	fails    int
	attempts int
}

func (f *flakySink) Open(ctx context.Context, conn connector.Config) error {
	return f.inner.Open(ctx, conn)
}
func (f *flakySink) Write(batch *connector.Batch) error {
	f.attempts++
	if f.attempts <= f.fails {
		return fmt.Errorf("transient error #%d", f.attempts)
	}
	return f.inner.Write(batch)
}
func (f *flakySink) Commit(offset interface{}) error { return f.inner.Commit(offset) }
func (f *flakySink) Close() error                    { return f.inner.Close() }

func printSummary(workDir string) {
	fmt.Println("\n========== 端到端骨架运行结果 ==========")
	fmt.Println("已注册源连接器 :", connector.RegisteredSources())
	fmt.Println("已注册目标连接器:", connector.RegisteredSinks())
	fmt.Println("Bronze 落地区文件:")
	_ = filepath.Walk(filepath.Join(workDir, "bronze"), func(p string, info os.FileInfo, err error) error {
		if err == nil && !info.IsDir() {
			fmt.Println("  -", p)
		}
		return nil
	})
	q := reliability.NewQuarantine(filepath.Join(workDir, "quarantine"))
	n, _ := q.Count()
	fmt.Printf("隔离脏数据条数 : %d (文件: %s)\n", n, filepath.Join(workDir, "quarantine", "dirty.jsonl"))
	fmt.Printf("断点续传位点目录: %s\n", filepath.Join(workDir, "offsets"))
}
