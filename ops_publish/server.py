# -*- coding: utf-8 -*-
"""智能运维监控平台 - 服务入口（Python 3 标准库 + 可选 MySQL 持久化）。"""
import os
import sys
import time
import signal
import threading
from http.server import ThreadingHTTPServer

# 确保当前目录在 sys.path，便于导入 service 包
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from service import data, iam, views, api          # noqa: E402
from service import engine, lake                   # noqa: E402
from service import db                              # noqa: E402
from service import dataflow as _df                 # noqa: E402
from service import cmdb as _cmdb                  # noqa: E402
from service import ext as _ext                    # noqa: E402
from service.runtime_topology import single_process_runtime, RuntimeTopologyError


class OpsHTTPServer(ThreadingHTTPServer):
    """公网扫描 / 浏览器取消请求造成的对端断连属于无害噪声，静默忽略；
    其他异常仍按标准库行为打印完整堆栈，避免掩盖真实故障。"""

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        return super().handle_error(request, client_address)


def _background(engine, lake, cmdb_svc=None, ext_svc=None, stop_event=None):
    """周期性：规则引擎求值 + 数据湖快照 + CMDB/扩展任务（日志规则、增量接入）。"""
    stop_event = stop_event or threading.Event()
    while not stop_event.is_set():
        try:
            engine.evaluate_all()
            lake.snapshot_all()
        except Exception:
            pass
        if cmdb_svc is not None:
            try:
                cmdb_svc.auto_discover_tick()
            except Exception:
                pass
        if ext_svc is not None:
            try:
                ext_svc.tick()
            except Exception:
                pass
        stop_event.wait(20)


def main():
    # Hold the topology guard before schema writes or background collectors.
    with single_process_runtime(os.environ.get("DATABASE_URL")):
        return _run_single_process()


def _run_single_process():
    # 持久层：默认 SQLite（离线/本地），Docker 下通过 DATABASE_URL 切到 MySQL
    db_url = os.environ.get("DATABASE_URL")
    repo = db.Repo(db_url)
    print("  持久化后端: %s" % repo.kind)

    # 配置中心：首次启动写入默认配置（基础配置 / 数据流 / 功能开关）
    CONFIG_BOOTSTRAP = [
        {"grp": "general", "key": "platform_name", "value": "智能运维监控平台",
         "val_type": "text", "desc": "平台名称"},
        {"grp": "general", "key": "default_tenant", "value": "hq",
         "val_type": "text", "desc": "默认租户"},
        {"grp": "general", "key": "session_timeout", "value": "3600",
         "val_type": "int", "desc": "会话超时(秒)"},
        {"grp": "general", "key": "theme", "value": "aiops-green",
         "val_type": "text", "desc": "主题配色"},
        {"grp": "feature", "key": "enable_alert_engine", "value": "1",
         "val_type": "bool", "desc": "告警引擎"},
        {"grp": "feature", "key": "enable_cmdb", "value": "1",
         "val_type": "bool", "desc": "CMDB"},
        {"grp": "feature", "key": "enable_log", "value": "1",
         "val_type": "bool", "desc": "日志管理"},
        {"grp": "feature", "key": "enable_report", "value": "1",
         "val_type": "bool", "desc": "报表中心"},
        {"grp": "feature", "key": "enable_audit", "value": "1",
         "val_type": "bool", "desc": "操作审计"},
        {"grp": "feature", "key": "enable_selfmon", "value": "1",
         "val_type": "bool", "desc": "自监控"},
        # —— 指标采集配置（metric 模块）——
        {"grp": "metric", "key": "collect_interval", "value": "60",
         "val_type": "int", "desc": "默认采集间隔(秒)"},
        {"grp": "metric", "key": "collect_timeout", "value": "10",
         "val_type": "int", "desc": "采集超时(秒)"},
        {"grp": "metric", "key": "metric_retention_days", "value": "90",
         "val_type": "int", "desc": "指标保留天数"},
        {"grp": "metric", "key": "health_warn", "value": "75",
         "val_type": "int", "desc": "健康度预警阈值(%)"},
        {"grp": "metric", "key": "health_alarm", "value": "60",
         "val_type": "int", "desc": "健康度告警阈值(%)"},
        {"grp": "metric", "key": "auto_discovery", "value": "1",
         "val_type": "bool", "desc": "自动发现指标"},
        {"grp": "metric", "key": "enable_exporter", "value": "1",
         "val_type": "bool", "desc": "启用 Exporter 采集"},
        # —— CMDB 与大模型治理配置 ——
        {"grp": "ai", "key": "ai_provider", "value": "rules",
         "val_type": "text", "desc": "智能治理引擎（rules/llm）"},
        {"grp": "ai", "key": "ai_endpoint", "value": "",
         "val_type": "text", "desc": "OpenAI 兼容 /chat/completions 完整地址"},
        {"grp": "ai", "key": "ai_api_key", "value": "", "secret": 1,
         "val_type": "text", "desc": "大模型 API Key（密钥，不回显）"},
        {"grp": "ai", "key": "ai_model", "value": "hunyuan",
         "val_type": "text", "desc": "模型名称"},
        {"grp": "ai", "key": "ai_timeout", "value": "20",
         "val_type": "int", "desc": "大模型调用超时(秒)"},
        {"grp": "cmdb", "key": "cmdb_auto_discovery", "value": "0",
         "val_type": "bool", "desc": "定时自动发现并采纳"},
        {"grp": "cmdb", "key": "cmdb_discovery_interval", "value": "600",
         "val_type": "int", "desc": "自动发现间隔(秒)"},
        # —— 告警智能 / 日志中心 / 指标体系 ——
        {"grp": "alert", "key": "alert_compress_auto", "value": "0",
         "val_type": "bool", "desc": "告警自动压缩"},
        {"grp": "alert", "key": "alert_smart_level", "value": "1",
         "val_type": "bool", "desc": "启用智能升降级建议"},
        {"grp": "alert", "key": "alert_rca_llm", "value": "1",
         "val_type": "bool", "desc": "根因分析优先使用大模型"},
        {"grp": "log", "key": "log_retention_days", "value": "30",
         "val_type": "int", "desc": "日志保留天数"},
        {"grp": "log", "key": "log_structured", "value": "1",
         "val_type": "bool", "desc": "启用结构化字段抽取"},
        {"grp": "ext", "key": "ext_auto_ingest", "value": "0",
         "val_type": "bool", "desc": "后台自动增量接入演示数据"},
        {"grp": "metric", "key": "metric_golden_enabled", "value": "1",
         "val_type": "bool", "desc": "启用黄金交易指标"},
    ]
    repo.init_configs(list(_df.DEFAULT_CONFIG) + CONFIG_BOOTSTRAP)

    store = data.DataStore()
    iam_svc = iam.IAM(repo)
    # 实时数据流管理器（Kafka + ClickHouse + Iceberg），服务不可达时优雅降级
    dfm = _df.DataFlowManager(repo=repo, store=store, iam=iam_svc,
                              base_dir=os.path.dirname(os.path.abspath(__file__)))
    # CMDB：元模型 + 真实系统派生实例/关系（幂等，已有数据不重复播种）
    cmdb_svc = _cmdb.CMDBService(repo, store, dfm, iam_svc)
    for s in cmdb_svc.bootstrap():
        print("  CMDB 租户 %-8s 配置项 %-5s 关系 %-5s" % (
            s["tenant"], s.get("cis", "-"), s.get("rels", "-")))
    # 平台扩展：日志中心 / 指标体系 / 告警智能 / 影响面 / 系统管理（幂等播种）
    # R7：NotifyService / TicketWorkflow 不再在 server 本地实例化，
    # 统一复用 ext 内单实例（ext.py:62-63）；AlertEngine 构造依赖 notify，
    # 与 ext_svc(engine=eng) 构成环，故 ext_svc 先建、engine 随后回注。
    ext_svc = _ext.PlatformService(repo, store, cmdb=cmdb_svc, engine=None,
                                   iam=iam_svc, dataflow=dfm)
    eng = engine.AlertEngine(store, repo, ext_svc.notify)
    ext_svc.engine = eng
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "lake")
    lk = lake.Lake(store, eng, base, repo)
    _t0 = time.time()
    for _t, _s in ext_svc.bootstrap().items():
        print("  扩展 租户 %-8s 指标样本 %-6s 日志 %-5s 告警事件 %-4s (%.1fs)" % (
            _t, _s["metric_samples"], _s["logs"], _s["alert_events"],
            time.time() - _t0))
    factory = views.ViewFactory(store, iam_svc, eng, ext_svc.tickets, lk,
                                ext_svc.notify, repo, dfm,
                                cmdb=cmdb_svc, ext=ext_svc)
    # 报表中心的汇总图表接口复用视图工厂的各业务图表数据源
    ext_svc.factory = factory
    web_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
    api.APP = {"store": store, "iam": iam_svc, "factory": factory,
               "engine": eng, "tickets": ext_svc.tickets, "lake": lk,
               "notify": ext_svc.notify,
               "repo": repo, "web_dir": web_dir, "dataflow": dfm,
               "cmdb": cmdb_svc, "ext": ext_svc}

    # 初始求值 + 快照
    eng.evaluate_all()
    lk.snapshot_all()

    # 实时数据流后台管线（采集→Kafka→ClickHouse→Iceberg）
    try:
        dfm.start()
    except Exception as e:
        print("  数据流管理器启动失败(降级运行): %s" % e)

    # 后台周期任务
    stop_event = threading.Event()
    t = threading.Thread(target=_background, args=(eng, lk, cmdb_svc, ext_svc, stop_event), daemon=True)
    port = int(os.environ.get("PORT", "8080"))
    server = OpsHTTPServer((os.environ.get("OPS_BIND", "0.0.0.0"), port), api.Handler)
    t.start()
    print("=" * 56)
    print("  智能运维监控平台 (Intelligent Ops Monitoring Platform)")
    print("  运行地址: http://localhost:%d/" % port)
    print("  管理员:   admin / Admin@123")
    print("  租户管理员: ops_admin / OpsAdmin@123")
    print("  数据开发:  dev_zhang / Dev@123")
    print("  已接入: 规则引擎 / 工单流转 / Medallion 数据湖 / 多后端持久化")
    print("=" * 56)

    # R6 优雅停机：SIGTERM（容器/k8s 正常回收信号）触发 serve_forever 退出，
    # 走 finally 统一收尾（停后台线程、关数据流、关连接），避免硬杀丢数据。
    def _graceful(signum, frame):
        print("\n收到信号 %s，正在优雅停机…" % signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _graceful)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止")
    finally:
        stop_event.set()
        dfm.stop()
        # Keep the runtime guard until the final collector has finished.
        t.join()
        server.server_close()
        server.shutdown()


if __name__ == "__main__":
    try:
        main()
    except RuntimeTopologyError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
