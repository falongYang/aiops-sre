package connector

import (
	"context"
	"math"
	"time"
)

// RetryConfig 失败重试配置（详细设计 4.5 失败重试：指数退避）。
type RetryConfig struct {
	MaxAttempts int           // 最大尝试次数（含首次）
	BaseDelay   time.Duration // 初始退避
	MaxDelay    time.Duration // 退避上限
}

// DefaultRetryConfig 给出合理的默认退避参数。
func DefaultRetryConfig() RetryConfig {
	return RetryConfig{MaxAttempts: 5, BaseDelay: 100 * time.Millisecond, MaxDelay: 10 * time.Second}
}

// WithRetry 以指数退避执行 fn，直到成功或达到最大尝试次数。
// 退避序列：BaseDelay, 2*BaseDelay, 4*BaseDelay ... 上限 MaxDelay。
// ctx 取消时立即返回 ctx.Err()，不继续重试。
func WithRetry(ctx context.Context, cfg RetryConfig, fn func() error) error {
	if cfg.MaxAttempts <= 0 {
		cfg.MaxAttempts = 1
	}
	if cfg.BaseDelay <= 0 {
		cfg.BaseDelay = 100 * time.Millisecond
	}
	if cfg.MaxDelay <= 0 {
		cfg.MaxDelay = 10 * time.Second
	}

	var lastErr error
	delay := cfg.BaseDelay
	for attempt := 0; attempt < cfg.MaxAttempts; attempt++ {
		if attempt > 0 {
			select {
			case <-ctx.Done():
				if lastErr != nil {
					return lastErr
				}
				return ctx.Err()
			case <-time.After(delay):
			}
		}
		lastErr = fn()
		if lastErr == nil {
			return nil
		}
		delay = time.Duration(math.Min(float64(delay*2), float64(cfg.MaxDelay)))
	}
	return lastErr
}
