// Package engine 提供端到端同步引擎，把 Reader -> 校验/隔离 -> Writer
// 串成可运行的作业，并内建可靠性能力（详细设计 4.5）：
//   - 断点续传：从 CheckpointStore 恢复 Offset，提交后持久化；
//   - 失败指数退避重试：Write/Commit 经 connector.WithRetry；
//   - 脏数据隔离：逐条校验，失败落入 Quarantine。
package engine

import (
	"context"
	"fmt"
	"log"
	"time"

	"dataplatform/integration/internal/connector"
	"dataplatform/integration/internal/reliability"
)

// Validator 可选的行级校验函数；返回非 nil 表示该记录为脏数据。
type Validator func(rec connector.Record) error

// Runner 一个同步作业的运行器。
type Runner struct {
	Job        *connector.Job
	Reader     connector.Reader
	Writer     connector.Writer
	Retry      connector.RetryConfig
	Checkpoint *connector.CheckpointStore
	Quarantine *reliability.Quarantine
	Validator  Validator // 可选；为 nil 时不隔离任何记录
}

// Run 执行作业直到源读完。引擎保证：恢复位点、脏数据隔离、指数退避重试、
// 提交并持久化位点。
func (r *Runner) Run(ctx context.Context) error {
	if r.Retry == (connector.RetryConfig{}) {
		r.Retry = connector.DefaultRetryConfig()
	}

	// 断点续传：恢复上次位点。
	if off, ok := r.Checkpoint.Load(); ok {
		r.Job.Offset = off
		log.Printf("[engine] job=%s 恢复断点续传位点 position=%d watermark=%s",
			r.Job.ID, off.Position, off.Watermark.Format(time.RFC3339))
	}

	if err := r.Reader.Open(ctx, r.Job.SourceConfig); err != nil {
		return fmt.Errorf("open reader: %w", err)
	}
	defer r.Reader.Close()

	if err := r.Writer.Open(ctx, r.Job.SinkConfig); err != nil {
		return fmt.Errorf("open writer: %w", err)
	}
	defer r.Writer.Close()

	batch := &connector.Batch{}
	var processed, quarantined int

	for {
		if err := ctx.Err(); err != nil {
			return err
		}

		hasMore, err := r.Reader.Read(batch)
		if err != nil {
			return fmt.Errorf("read: %w", err)
		}

		// 脏数据隔离：clean 承载通过校验的记录。
		clean := &connector.Batch{Source: batch.Source, Schema: batch.Schema}
		for _, rec := range batch.Records {
			if verr := r.validate(rec); verr != nil {
				if qerr := r.Quarantine.Isolate(reliability.DirtyRecord{
					SourceSystem: batch.Source,
					JobID:        r.Job.ID,
					Reason:       verr.Error(),
					Raw:          rec,
				}); qerr != nil {
					return fmt.Errorf("quarantine: %w", qerr)
				}
				quarantined++
				continue
			}
			clean.Records = append(clean.Records, rec)
		}
		clean.Watermark = r.Reader.Watermark()

		if len(clean.Records) > 0 {
			// 失败指数退避重试（详细设计 4.5）。
			if werr := connector.WithRetry(ctx, r.Retry, func() error {
				return r.Writer.Write(clean)
			}); werr != nil {
				return fmt.Errorf("write after retries: %w", werr)
			}
		}

		// 提交位点并持久化（断点续传）。
		offset := r.buildOffset(batch)
		if cerr := connector.WithRetry(ctx, r.Retry, func() error {
			return r.Writer.Commit(offset)
		}); cerr != nil {
			return fmt.Errorf("commit: %w", cerr)
		}
		r.Job.Offset = offset
		if serr := r.Checkpoint.Save(offset); serr != nil {
			return fmt.Errorf("checkpoint: %w", serr)
		}
		processed += len(clean.Records)

		if !hasMore {
			break
		}
	}

	log.Printf("[engine] job=%s 完成：写入 Bronze=%d 隔离脏数据=%d",
		r.Job.ID, processed, quarantined)
	return nil
}

// validate 应用可选校验器。
func (r *Runner) validate(rec connector.Record) error {
	if r.Validator != nil {
		return r.Validator(rec)
	}
	return nil
}

// buildOffset 基于本批 Watermark 与累计位置构造新位点。
func (r *Runner) buildOffset(batch *connector.Batch) connector.Offset {
	return connector.Offset{
		Watermark: batch.Watermark,
		Position:  r.Job.Offset.Position + int64(len(batch.Records)),
	}
}
