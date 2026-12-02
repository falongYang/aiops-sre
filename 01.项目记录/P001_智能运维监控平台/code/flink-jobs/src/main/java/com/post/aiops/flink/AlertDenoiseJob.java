package com.post.aiops.flink;

import org.apache.flink.streaming.api.datastream.DataStream;
import org.apache.flink.streaming.api.environment.StreamExecutionEnvironment;
import org.apache.flink.streaming.api.functions.KeyedProcessFunction;
import org.apache.flink.util.Collector;

/**
 * Flink 任务3：告警降噪与收敛（alert-denoise）
 * 对应设计文档 V2.1 第 8.4 / 12.2.1 节。
 *
 * 四步流水线（KeyBy(ci_id) 窗口内完成）：
 *   Step1 重复抑制  KeyBy(ci_id+metric_key) 5min 窗口内去重，保留首条
 *   Step2 告警分组  同一 ci_id 30s 窗口内多指标合并为一条事件（取最高 severity）
 *   Step3 同源抑制  Broadcast(CMDB拓扑) 上游未恢复则抑制下游，标记 suppressed
 *   Step4 静默匹配  Broadcast(静默配置) 命中维护窗口/实例则丢弃
 *
 * 关键参数（可配置）：dedup_window=5min | group_window=30s | suppress_ttl=60min
 * 告警唯一键：sha256(ci_code + metric_key + bucket_start) → MySQL 唯一索引防重
 * 状态机：CREATED → CONFIRMED → RESOLVED → CLOSED | SUPPRESSED(降噪) | EXPIRED(静默)
 */
public class AlertDenoiseJob {

    public static class RawAlert {
        public String eventUuid;
        public String ciCode;
        public String metricKey;
        public double value;
        public int severity;
        public long alertTime;
        public String businessSystem;
    }

    public static class StdAlert {
        public String convergeKey;      // sha256(ci_code+metric_key+bucket_start)
        public String ciCode;
        public int severity;            // 合并组内最高
        public int mergedCount;         // 合并的原始告警数
        public boolean suppressed;      // 同源抑制标记
        public long firstAlertTime;
    }

    public static void main(String[] args) throws Exception {
        StreamExecutionEnvironment env = StreamExecutionEnvironment.getExecutionEnvironment();
        env.enableCheckpointing(60_000);

        DataStream<RawAlert> rawAlertStream = KafkaUtil.source(env, "raw-alerts")
                .map(JsonUtil::parseRawAlert);

        rawAlertStream
                .keyBy(a -> a.ciCode)                       // Step2 分组维度
                .process(new DenoiseFunction())
                .name("alert-denoise")
                .sinkTo(KafkaUtil.sink("standard-alerts")); // → 告警服务写 MySQL alert_event + 通知

        env.execute("alert-denoise");
    }

    public static class DenoiseFunction extends KeyedProcessFunction<String, RawAlert, StdAlert> {
        // 生产实现要点：
        // 1) MapState<ci+metric, lastFireTime>：5min 去重窗口，命中直接丢弃（重复抑制）
        // 2) ListState + 30s 定时器：窗口到期合并多指标告警为一条事件，取最高 severity（告警分组）
        // 3) BroadcastState(拓扑)：上游 ci 存活未恢复告警时，下游告警置 suppressed=true（同源抑制，TTL 60min）
        // 4) BroadcastState(静默配置)：命中维护窗口/实例 → 侧输出 EXPIRED 丢弃（静默匹配）
        // 5) 输出前计算 convergeKey = sha256(ci_code+metric_key+bucket_start)，Sink 侧唯一索引兜底

        @Override
        public void processElement(RawAlert a, Context ctx, Collector<StdAlert> out) {
            // TODO(E005, 截止 11-13)：按上述 5 点补齐 RocksDB 状态实现与单测
            StdAlert s = new StdAlert();
            s.ciCode = a.ciCode;
            s.severity = a.severity;
            s.mergedCount = 1;
            s.suppressed = false;
            s.firstAlertTime = a.alertTime;
            out.collect(s);
        }
    }
}
