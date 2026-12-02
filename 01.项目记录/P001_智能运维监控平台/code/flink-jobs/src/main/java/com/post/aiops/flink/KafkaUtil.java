package com.post.aiops.flink;

import java.util.Properties;

import org.apache.flink.api.common.serialization.SimpleStringSchema;
import org.apache.flink.connector.base.DeliveryGuarantee;
import org.apache.flink.connector.kafka.sink.KafkaRecordSerializationSchema;
import org.apache.flink.connector.kafka.sink.KafkaSink;
import org.apache.flink.connector.kafka.source.KafkaSource;
import org.apache.flink.connector.kafka.source.enumerator.initializer.OffsetsInitializer;
import org.apache.flink.streaming.api.datastream.DataStream;
import org.apache.flink.streaming.api.environment.StreamExecutionEnvironment;
import org.apache.flink.streaming.api.windowing.time.Time;

/**
 * Kafka / JSON / Watermark 公共工具（一期骨架）。
 * 统一约定：Kafka 消费组按业务系统隔离；所有 Sink 幂等；Watermark 乱序容忍 10s。
 */
public final class KafkaUtil {

    private static final String BOOTSTRAP = "kafka-01:9092,kafka-02:9092,kafka-03:9092";

    private KafkaUtil() {}

    public static DataStream<String> source(StreamExecutionEnvironment env, String topic) {
        return env.fromSource(
                KafkaSource.<String>builder()
                        .setBootstrapServers(BOOTSTRAP)
                        .setTopics(topic)
                        .setGroupId("aiops-" + topic)
                        .setStartingOffsets(OffsetsInitializer.committedOffsets(
                                org.apache.flink.connector.kafka.source.enumerator.initializer.OffsetsInitializer.committedOffsets()))
                        .setValueOnlyDeserializer(new SimpleStringSchema())
                        .build(),
                new org.apache.flink.api.common.eventtime.WatermarkStrategy<String>() {},
                "kafka-" + topic);
    }

    public static KafkaSink<String> sink(String topic) {
        return KafkaSink.<String>builder()
                .setBootstrapServers(BOOTSTRAP)
                .setRecordSerializer(KafkaRecordSerializationSchema.builder()
                        .setTopic(topic)
                        .setValueSerializationSchema(new SimpleStringSchema())
                        .build())
                .setDeliveryGuarantee(DeliveryGuarantee.EXACTLY_ONCE)
                .build();
    }

    /** 占位工具：一期由 E005 补齐 Jackson 实现（截止 11-07） */
    public static final class JsonUtil {
        public static AlertDetectJob.MetricPoint parseMetric(String json) { throw new UnsupportedOperationException("E005: 11-07 前实现"); }
        public static AlertDetectJob.AlertRule parseRule(String json) { throw new UnsupportedOperationException("E005: 11-07 前实现"); }
        public static AlertDenoiseJob.RawAlert parseRawAlert(String json) { throw new UnsupportedOperationException("E005: 11-07 前实现"); }
    }

    public static final class Watermarks {
        public static <T extends AlertDetectJob.MetricPoint> org.apache.flink.streaming.api.functions.AssignerWithPeriodicWatermarks<T> metricWithBoundedOutOfOrderness10s() {
            throw new UnsupportedOperationException("E005: 11-07 前实现 forBoundedOutOfOrderness(Duration.ofSeconds(10))");
        }
    }
}
