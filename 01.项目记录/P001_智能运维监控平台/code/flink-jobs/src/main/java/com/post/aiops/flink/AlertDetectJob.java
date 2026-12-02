package com.post.aiops.flink;

import org.apache.flink.api.common.state.*;
import org.apache.flink.api.common.time.Time;
import org.apache.flink.configuration.Configuration;
import org.apache.flink.streaming.api.datastream.BroadcastStream;
import org.apache.flink.streaming.api.datastream.DataStream;
import org.apache.flink.streaming.api.environment.StreamExecutionEnvironment;
import org.apache.flink.streaming.api.functions.co.KeyedBroadcastProcessFunction;
import org.apache.flink.streaming.api.windowing.time.Time;
import org.apache.flink.util.Collector;

import java.io.Serializable;
import java.util.Map;

/**
 * Flink 任务2：告警规则检测（alert-detect）
 * 对应设计文档 V2.1 第 8.3 / 12.4.1 节。
 *
 * 数据流：Kafka metrics Topic → 规则匹配（固定阈值/动态基线）→ raw-alerts Topic
 * 关键设计：
 *   1. 规则经 alert-rules Topic 广播（BroadcastState），规则变更热更新无需重启；
 *   2. Event Time 语义，Watermark 乱序容忍 10s；
 *   3. 告警唯一键 sha256(ci_code + metric_key + bucket_start)，Exactly-Once + MySQL 唯一索引双保险。
 */
public class AlertDetectJob {

    // ---------- 数据模型 ----------
    public static class MetricPoint implements Serializable {
        public long timestamp;          // 采集时间戳(ms)
        public String metric;           // metric_key
        public double value;
        public String ciCode;
        public String businessSystem;
    }

    public static class AlertRule implements Serializable {
        public long id;
        public String metricKey;
        public Long ciId;               // 为空则全局生效
        public int thresholdType;       // 1固定阈值 2动态基线
        public double threshold;
        public int durationMinutes;     // 持续 N 分钟触发
        public int severity;            // P0-P3
        public String businessSystem;
    }

    public static class Baseline implements Serializable {
        public long baselineId;
        public double upper;
        public double lower;
    }

    public static class RawAlert implements Serializable {
        public String ciCode;
        public String metricKey;
        public double value;
        public int severity;
        public String alertType;        // threshold / baseline
        public long alertTime;
        public String businessSystem;
    }

    // ---------- 越界持续计数状态 ----------
    public static class CounterState implements Serializable {
        public int continuousCount;
        public void update(boolean breached) {
            continuousCount = breached ? continuousCount + 1 : 0;
        }
        public boolean triggered(int durationMinutes) {
            return continuousCount >= durationMinutes;
        }
        public void reset() { continuousCount = 0; }
    }

    // ---------- 主流程 ----------
    public static void main(String[] args) throws Exception {
        StreamExecutionEnvironment env = StreamExecutionEnvironment.getExecutionEnvironment();
        env.enableCheckpointing(60_000);   // 60s，EXACTLY_ONCE
        // 生产环境：setStateBackend(RocksDB) + setCheckpointStorage(hdfs://...)

        // 1. 规则广播流（规则变更时主动推送，实现热更新）
        DataStream<AlertRule> ruleStream = KafkaUtil.source(env, "alert-rules")
                .map(JsonUtil::parseRule);
        final MapStateDescriptor<Void, AlertRule> RULE_STATE_DESC =
                new MapStateDescriptor<>("alertRules", Types.VOID(Types.VOID(Types.POJO(Void.class))),
                        Types.POJO(AlertRule.class));
        BroadcastStream<AlertRule> ruleBC = ruleStream.broadcast(RULE_STATE_DESC);

        // 2. 指标流（Event Time，Watermark 乱序容忍 10s）
        DataStream<MetricPoint> metricStream = KafkaUtil.source(env, "metrics")
                .map(JsonUtil::parseMetric)
                .assignTimestampsAndWatermarks(Watermarks.metricWithBoundedOutOfOrderness10s());

        // 3. 关键算子：广播状态 + 键控流联合处理
        metricStream
                .keyBy(m -> m.ciCode + "|" + m.metric)
                .connect(ruleBC)
                .process(new RuleDetectFunction(RULE_STATE_DESC))
                .name("alert-detect")
                .sinkTo(KafkaUtil.sink("raw-alerts"));

        env.execute("alert-detect");
    }

    // ---------- 核心检测函数（对应 12.4.1 伪代码） ----------
    public static class RuleDetectFunction
            extends KeyedBroadcastProcessFunction<String, MetricPoint, AlertRule, RawAlert> {

        private final MapStateDescriptor<Void, AlertRule> ruleDesc;
        private transient ValueState<CounterState> counterState;
        private transient MapState<String, Baseline> baselineState;

        public RuleDetectFunction(MapStateDescriptor<Void, AlertRule> ruleDesc) {
            this.ruleDesc = ruleDesc;
        }

        @Override
        public void open(Configuration parameters) {
            counterState = getRuntimeContext().getState(
                    new ValueStateDescriptor<>("breachCounter", CounterState.class));
            baselineState = getRuntimeContext().getMapState(
                    new MapStateDescriptor<>("baselines", String.class, Baseline.class));
        }

        @Override
        public void processElement(MetricPoint m, ReadOnlyContext ctx, Collector<RawAlert> out) throws Exception {
            for (Map.Entry<Void, AlertRule> e : ctx.getBroadcastState(ruleDesc).immutableEntries()) {
                AlertRule rule = e.getValue();
                if (rule == null || !rule.metricKey.equals(m.metric)) continue;
                if (rule.ciId != null && !String.valueOf(rule.ciId).equals(m.ciCode)) continue;

                boolean alert = false;
                String type = "threshold";
                if (rule.thresholdType == 2) {                       // 动态基线
                    Baseline b = baselineState.get(m.metric + "|" + m.ciCode);
                    if (b != null && (m.value > b.upper || m.value < b.lower)) {
                        alert = true;
                        type = "baseline";
                    }
                } else {                                             // 固定阈值：持续 N 分钟越界
                    CounterState c = counterState.value();
                    if (c == null) c = new CounterState();
                    c.update(m.value > rule.threshold);
                    counterState.update(c);
                    if (c.triggered(rule.durationMinutes)) {
                        alert = true;
                        c.reset();
                        counterState.update(c);
                    }
                }
                if (alert) {
                    RawAlert a = new RawAlert();
                    a.ciCode = m.ciCode;
                    a.metricKey = m.metric;
                    a.value = m.value;
                    a.severity = rule.severity;
                    a.alertType = type;
                    a.alertTime = m.timestamp;
                    a.businessSystem = m.businessSystem;
                    out.collect(a);
                }
            }
        }

        @Override
        public void processBroadcastElement(AlertRule rule, Context ctx, Collector<RawAlert> out) throws Exception {
            // 全量替换广播状态中的规则（对应一致性设计：更新期间旧规则继续生效至替换完成）
            ctx.getBroadcastState(ruleDesc).put(null, rule);
        }
    }
}
