# -*- coding: utf-8 -*-
"""R6 告警治理规则引擎：管道四阶段 / RCA 评分 / 静默 / 压缩 / 风暴 / API 不变量。"""
import json
import tempfile
import unittest
from types import SimpleNamespace

from service.alertgov import AlertGovService, sev_norm
from service.db import Repo


class FakeAssurance:
    """记录 annotate 调用的重保替身（三参签名，与 alertgov 管道约定一致）。"""

    def __init__(self):
        self.calls = []

    def annotate(self, alert, tenant, now=None):
        self.calls.append((tenant, now))
        alert["assurance"] = {"id": "asr-1", "name": "两会重保", "boosted": True}


class FakeCmdb:
    """只提供 find_ci / rels 的 CMDB 替身；upstreams 为 system -> 上游系统清单。"""

    def __init__(self, upstreams):
        self.upstreams = upstreams

    def find_ci(self, tenant, name, model_key=None):
        if name in self.upstreams:
            return {"id": "ci-%s" % name, "tenant": tenant, "name": name}
        return None

    def rels(self, tenant, rel_key=None, ci_id=None, limit=10000):
        if not ci_id or not ci_id.startswith("ci-"):
            return []
        return [{"rel_key": "depends_on", "src_id": ci_id,
                 "dst_id": "ci-%s" % name, "dst_name": name}
                for name in self.upstreams.get(ci_id[3:], [])]


class AlertGovTests(unittest.TestCase):
    def setUp(self):
        self.now = 1796400000
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo("sqlite:///" + self.tmp.name + "/alertgov.db")
        self.addCleanup(self._close)
        self.svc = AlertGovService(self.repo)

    def _close(self):
        try:
            self.repo.conn.close()
        except Exception:
            pass

    def alert(self, **kw):
        payload = {"ts": self.now, "system": "crm", "rule": "cpu-high",
                   "level": "SEV3", "message": "CPU 使用率超过 90%"}
        payload.update(kw)
        return payload

    def _flood(self, count=700):
        """灌入 count 条互不相同 rule 的告警制造风暴，返回最后一条结果。"""
        last = None
        for i in range(count):
            last = self.svc.process("hq", {
                "ts": self.now, "system": "crm", "rule": "storm-%04d" % i,
                "level": "SEV3", "message": "风暴告警 %d" % i}, now=self.now)
        return last

    # ---------------------------------------------------------------- 建表 / 归一
    def test_tables_created_and_ensure_idempotent(self):
        self.svc.ensure()
        self.svc.ensure()
        names = {r["name"] for r in self.repo._q(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("silence_rules", "alert_storms", "rca_cases", "gov_stats"):
            self.assertIn(table, names)

    def test_sev_norm_mapping(self):
        self.assertEqual(sev_norm("critical"), "SEV1")
        self.assertEqual(sev_norm("high"), "SEV2")
        self.assertEqual(sev_norm("medium"), "SEV3")
        self.assertEqual(sev_norm("low"), "SEV4")
        self.assertEqual(sev_norm("SEV1"), "SEV1")
        self.assertEqual(sev_norm("sev2"), "SEV2")
        self.assertEqual(sev_norm("紧急"), "SEV1")
        self.assertEqual(sev_norm("P1"), "SEV1")
        self.assertEqual(sev_norm(None), "SEV4")
        self.assertEqual(sev_norm("unknown"), "SEV4")

    # ---------------------------------------------------------------- 静默
    def test_silence_hit_level_and_system(self):
        self.svc.create_silence("hq", {"sys": "crm", "level": "SEV1",
            "start_ts": self.now, "end_ts": self.now + 3600, "reason": "维护窗口"}, "tester")
        hit = self.svc.process("hq", self.alert(level="SEV1"), now=self.now + 10)
        self.assertEqual(hit["actions"], ["silenced"])
        self.assertEqual(hit["alert"]["level"], "SEV1")
        miss_level = self.svc.process("hq", self.alert(level="SEV3"), now=self.now + 11)
        self.assertEqual(miss_level["actions"], [])
        miss_system = self.svc.process("hq", self.alert(system="billing", level="SEV1"),
                                       now=self.now + 12)
        self.assertEqual(miss_system["actions"], [])

    def test_silence_time_window_outside_released(self):
        self.svc.create_silence("hq", {"sys": "*", "level": "all",
            "start_ts": self.now, "end_ts": self.now + 100, "reason": "演练"}, "tester")
        inside = self.svc.process("hq", self.alert(), now=self.now + 50)
        self.assertEqual(inside["actions"], ["silenced"])
        outside = self.svc.process("hq", self.alert(rule="other"), now=self.now + 200)
        self.assertEqual(outside["actions"], [])

    def test_silence_api_create_and_disable(self):
        code, body = self.svc.api_post("hq", "tester", "/api/ext/alertgov/silence",
            {"sys": "crm", "level": "SEV1", "start_ts": self.now,
             "end_ts": self.now + 600, "reason": "变更静默"})
        self.assertEqual(code, 200)
        self.assertEqual(body["silence"]["enabled"], 1)
        self.assertEqual(body["silence"]["source"], "manual")
        silenced = self.svc.process("hq", self.alert(level="SEV1"), now=self.now + 1)
        self.assertEqual(silenced["actions"], ["silenced"])
        code, body = self.svc.api_post("hq", "tester",
            "/api/ext/alertgov/silence/disable", {"id": body["silence"]["id"]})
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        after = self.svc.process("hq", self.alert(level="SEV1"), now=self.now + 2)
        self.assertEqual(after["actions"], [])
        code, body = self.svc.api_get("hq", "/api/ext/alertgov/silences", {})
        self.assertEqual(code, 200)
        self.assertEqual(len(body["silences"]), 1)
        self.assertEqual(body["silences"][0]["enabled"], 0)

    # ---------------------------------------------------------------- 双静默表（R7）
    def _add_engine_silence(self, scope_value, level_filter="all",
                            start=None, end=None):
        self.repo._exec(
            "INSERT INTO silences(id,name,scope_type,scope_value,level_filter,"
            "start_ts,end_ts,reason,created_by,created) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("sil-%s" % scope_value, "engine 静默", "system", scope_value,
             level_filter, start or (self.now - 60), end or (self.now + 3600),
             "升级窗口", "tester", self.now))

    def test_engine_silences_table_merged(self):
        self._add_engine_silence("crm")
        hit = self.svc.process("hq", self.alert(), now=self.now + 10)
        self.assertEqual(hit["actions"], ["silenced"],
                         "engine silences 命中应与 silence_rules 同效")
        miss = self.svc.process("hq", self.alert(system="billing"),
                                now=self.now + 11)
        self.assertEqual(miss["actions"], [])

    def test_engine_silences_level_filter_and_expiry(self):
        self._add_engine_silence("crm", level_filter="SEV2",
                                 end=self.now + 600)
        sev2 = self.svc.process("hq", self.alert(level="SEV2"), now=self.now + 5)
        self.assertEqual(sev2["actions"], ["silenced"])
        sev3 = self.svc.process("hq", self.alert(level="SEV3"), now=self.now + 6)
        self.assertEqual(sev3["actions"], [], "level_filter 不匹配不应静默")
        expired = self.svc.process("hq", self.alert(level="SEV2"),
                                   now=self.now + 700)
        self.assertEqual(expired["actions"], [], "窗口外静默应自动失效")

    def test_silence_rules_and_engine_table_union(self):
        self.svc.create_silence("hq", {"sys": "crm", "level": "all",
            "start_ts": self.now, "end_ts": self.now + 600, "reason": "r"}, "t")
        self._add_engine_silence("billing")
        for system in ("crm", "billing"):
            out = self.svc.process("hq", self.alert(system=system),
                                   now=self.now + 10)
            self.assertIn("silenced", out["actions"],
                          "%s 应命中任一静默表" % system)
        clean = self.svc.process("hq", self.alert(system="oss"), now=self.now + 12)
        self.assertEqual(clean["actions"], [])

    def test_engine_silences_missing_table_tolerated(self):
        self.repo._exec("DROP TABLE silences")
        out = self.svc.process("hq", self.alert(), now=self.now)
        self.assertEqual(out["actions"], [], "engine 静默表缺失应容错跳过")

    def test_sev_norm_authoritative_matrix(self):
        # 权威版（alertgov 21 项）独有映射：旧 ingest_ext 16 项版无这些键
        self.assertEqual(sev_norm("fatal"), "SEV1")
        self.assertEqual(sev_norm("error"), "SEV2")
        self.assertEqual(sev_norm("warning"), "SEV3")
        self.assertEqual(sev_norm("info"), "SEV4")
        self.assertEqual(sev_norm("debug"), "SEV4")
        self.assertEqual(sev_norm("  High  "), "SEV2")

    def test_compress_group_shared_between_leader_and_compressed(self):
        first = self.svc.process("hq", self.alert(), now=self.now)
        second = self.svc.process("hq", self.alert(), now=self.now + 5)
        self.assertEqual(second["actions"], ["compressed"])
        self.assertEqual(second["alert"]["compress_group"],
                         first["alert"]["compress_group"],
                         "压缩条应复用组长 compress_group 组键")

    # ---------------------------------------------------------------- 压缩
    def test_compress_window_merge_and_new_window(self):
        first = self.svc.process("hq", self.alert(), now=self.now)
        self.assertEqual(first["actions"], [])
        self.assertIn("compress_group", first["alert"])
        second = self.svc.process("hq", self.alert(), now=self.now + 10)
        self.assertEqual(second["actions"], ["compressed"])
        third = self.svc.process("hq", self.alert(), now=self.now + 20)
        self.assertEqual(third["actions"], ["compressed"])
        self.assertEqual(self.svc._compress_counts["hq"][("crm", "cpu-high")], 2)
        fresh = self.svc.process("hq", self.alert(), now=self.now + 310)
        self.assertEqual(fresh["actions"], [])

    def test_compress_different_rule_not_merged(self):
        self.svc.process("hq", self.alert(), now=self.now)
        other = self.svc.process("hq", self.alert(rule="mem-high"), now=self.now + 10)
        self.assertEqual(other["actions"], [])
        self.assertIn("compress_group", other["alert"])

    # ---------------------------------------------------------------- 重保标记
    def test_assurance_probe_and_annotate(self):
        fake = FakeAssurance()
        svc = AlertGovService(self.repo, platform=SimpleNamespace(assurance=fake))
        result = svc.process("hq", self.alert(), now=self.now)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0], ("hq", self.now))
        self.assertEqual(result["alert"]["assurance"]["id"], "asr-1")
        plain = self.svc.process("hq", self.alert(), now=self.now)
        self.assertNotIn("assurance", plain["alert"])
        self.assertEqual(plain["actions"], [])

    # ---------------------------------------------------------------- 风暴
    def test_storm_trigger_and_recover(self):
        last = self._flood()
        self.assertIn("storm_tick", last["actions"])
        rows = self.repo._q("SELECT * FROM alert_storms WHERE tenant='hq'")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "open")
        self.assertGreater(float(rows[0]["peak_rate"]), 2.0)
        self.assertIn("crm", rows[0]["systems"])
        summary = self.svc.tick("hq", now=self.now + 301)
        self.assertEqual(summary["open_storms"], 0)
        rows = self.repo._q("SELECT * FROM alert_storms WHERE tenant='hq'")
        self.assertEqual(rows[0]["status"], "recovered")
        self.assertEqual(float(rows[0]["window_end"]), self.now + 301)

    def test_storm_ack_api(self):
        self._flood()
        sid = self.repo._q("SELECT * FROM alert_storms WHERE tenant='hq'")[0]["id"]
        code, body = self.svc.api_post("hq", "tester", "/api/ext/alertgov/storm/ack",
                                       {"id": sid})
        self.assertEqual(code, 200)
        self.assertEqual(body["storm"]["status"], "recovered")
        self.assertIn("crm", body["storm"]["systems"])

    # ---------------------------------------------------------------- 根因评分
    def test_rca_scoring_and_case_creation(self):
        first = self.svc.process("hq", self.alert(rule="cpu-high", level="SEV1"),
                                 now=self.now)
        self.assertEqual(first["alert"]["rca_score"], 0.2)
        second = self.svc.process("hq", self.alert(rule="mem-high", level="SEV1"),
                                  now=self.now)
        self.assertEqual(second["alert"]["rca_score"], 0.2)
        third = self.svc.process("hq", self.alert(rule="disk-full", level="SEV1"),
                                 now=self.now)
        self.assertEqual(third["alert"]["rca_score"], 0.6)
        self.assertIn("rca_case", third["alert"])
        rows = self.repo._q("SELECT * FROM rca_cases WHERE tenant='hq'")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "open")
        self.assertEqual(float(rows[0]["confidence"]), 0.6)
        self.assertEqual(rows[0]["root_alert_id"], "crm|disk-full|%s" % float(self.now))
        evidence = json.loads(rows[0]["evidence"])
        self.assertEqual({e["factor"] for e in evidence}, {"同源聚集", "级别权重"})

    def test_rca_case_upsert_reuse_and_evidence_append(self):
        for rule in ("cpu-high", "mem-high", "disk-full"):
            self.svc.process("hq", self.alert(rule=rule, level="SEV1"), now=self.now)
        first_id = self.repo._q(
            "SELECT * FROM rca_cases WHERE tenant='hq'")[0]["id"]
        fourth = self.svc.process("hq", self.alert(rule="net-down", level="SEV1"),
                                  now=self.now)
        self.assertIn("rca_case", fourth["alert"])
        self.assertEqual(fourth["alert"]["rca_case"], first_id)
        rows = self.repo._q("SELECT * FROM rca_cases WHERE tenant='hq'")
        self.assertEqual(len(rows), 1)
        self.assertEqual(float(rows[0]["confidence"]), 0.6)
        evidence = json.loads(rows[0]["evidence"])
        self.assertEqual(len(evidence), 4)
        self.assertEqual([e["factor"] for e in evidence].count("同源聚集"), 2)
        self.assertEqual([e["factor"] for e in evidence].count("级别权重"), 2)

    def test_rca_upstream_topology_and_time_factors(self):
        platform = SimpleNamespace(cmdb=FakeCmdb({"crm": ["core-db"]}))
        svc = AlertGovService(self.repo, platform=platform)
        svc.process("hq", {"ts": self.now - 10, "system": "core-db", "rule": "db-down",
                           "level": "SEV3", "message": "主库不可用"}, now=self.now - 10)
        result = svc.process("hq", self.alert(rule="api-error"), now=self.now)
        # 拓扑传播 +0.3 与时间相关 +0.1；SEV3 无级别权重、无同源聚集
        self.assertEqual(result["alert"]["rca_score"], 0.4)
        self.assertEqual(self.repo._q("SELECT * FROM rca_cases WHERE tenant='hq'"), [])

    def test_rca_confirm_and_dismiss(self):
        for rule in ("cpu-high", "mem-high", "disk-full"):
            self.svc.process("hq", self.alert(rule=rule, level="SEV1"), now=self.now)
        rid = self.repo._q("SELECT * FROM rca_cases WHERE tenant='hq'")[0]["id"]
        code, body = self.svc.api_post("hq", "tester", "/api/ext/alertgov/rca/confirm",
                                       {"id": rid, "by": "ops"})
        self.assertEqual(code, 200)
        self.assertEqual(body["rca"]["status"], "confirmed")
        self.assertEqual(body["rca"]["confirmed_by"], "ops")
        self.svc.process("hq", self.alert(rule="net-down", level="SEV1"), now=self.now)
        self.assertEqual(len(self.repo._q(
            "SELECT * FROM rca_cases WHERE tenant='hq' AND status='confirmed'")), 1)
        open_rows = self.repo._q(
            "SELECT * FROM rca_cases WHERE tenant='hq' AND status='open'")
        self.assertEqual(len(open_rows), 1)
        code, body = self.svc.api_post("hq", "tester", "/api/ext/alertgov/rca/dismiss",
                                       {"id": open_rows[0]["id"], "by": "sre"})
        self.assertEqual(code, 200)
        self.assertEqual(body["rca"]["status"], "dismissed")
        code, body = self.svc.api_get("hq", "/api/ext/alertgov/rcas", {"status": "dismissed"})
        self.assertEqual(code, 200)
        self.assertEqual(len(body["rcas"]), 1)

    # ---------------------------------------------------------------- 统计 / tick
    def test_stats_empty_returns_all_zero(self):
        stat = self.svc.stats("hq", 7)
        self.assertEqual(stat["days"], 7)
        self.assertEqual(stat["series"], [])
        for key in ("received", "silenced", "compressed", "stored", "stormed"):
            self.assertEqual(stat["totals"][key], 0)
        self.assertEqual(stat["storms"], 0)
        self.assertEqual(stat["rcas"], 0)

    def test_stats_series_totals_and_tick_flush(self):
        for i in range(3):
            self.svc.process("hq", self.alert(system="sys-%d" % i), now=self.now)
        self.svc.create_silence("hq", {"sys": "crm", "level": "all",
            "start_ts": self.now, "end_ts": self.now + 600, "reason": "压测"}, "tester")
        self.svc.process("hq", self.alert(rule="other"), now=self.now + 1)
        stat = self.svc.stats("hq", 7, now=self.now + 10)
        self.assertEqual(stat["totals"]["received"], 4)
        self.assertEqual(stat["totals"]["silenced"], 1)
        self.assertEqual(stat["totals"]["stored"], 3)
        self.assertEqual(len(stat["series"]), 1)
        self.assertEqual(stat["series"][0]["received"], 4)
        summary = self.svc.tick("hq", now=self.now + 10)
        self.assertEqual(summary["tenant"], "hq")
        self.assertEqual(summary["open_storms"], 0)
        rows = self.repo._q("SELECT * FROM gov_stats WHERE tenant='hq'")
        self.assertEqual(len(rows), 1)
        self.assertEqual(int(rows[0]["received"]), 4)
        self.assertEqual(int(rows[0]["stored"]), 3)

    def test_recent_alerts_tolerates_missing_table(self):
        self.assertEqual(self.svc.recent_alerts("hq", 0, self.now), [])
        self.repo._exec("DROP TABLE ext_alert_events")
        self.assertEqual(self.svc.recent_alerts("hq", 0, self.now), [])

    # ---------------------------------------------------------------- API 路由
    def test_api_get_routes(self):
        for path in ("/api/ext/alertgov/stats", "/api/ext/alertgov/storms",
                     "/api/ext/alertgov/rcas", "/api/ext/alertgov/silences"):
            code, body = self.svc.api_get("hq", path, {})
            self.assertEqual(code, 200)
            self.assertIsInstance(body, dict)
        code, body = self.svc.api_get("hq", "/api/ext/alertgov/unknown", {})
        self.assertEqual(code, 404)

    def test_api_post_process_route(self):
        code, body = self.svc.api_post("hq", "tester", "/api/ext/alertgov/process",
                                       {"alert": self.alert(level="SEV2"),
                                        "now": self.now})
        self.assertEqual(code, 200)
        self.assertIn("actions", body)
        self.assertEqual(body["alert"]["level"], "SEV2")
        code, body = self.svc.api_post("hq", "tester", "/api/ext/alertgov/process",
                                       {"alert": "bad"})
        self.assertEqual(code, 400)
        code, body = self.svc.api_post("hq", "tester", "/api/ext/alertgov/unknown", {})
        self.assertEqual(code, 404)


if __name__ == "__main__":
    unittest.main()
