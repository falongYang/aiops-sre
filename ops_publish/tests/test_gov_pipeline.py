# -*- coding: utf-8 -*-
"""R7 告警治理链路贯通集成测试。

覆盖 alert_push 治理管道（放行落表+通知 / 静默丢弃 / 压缩去重通知 / 异常回退 /
重保标记合并）、ingest 通道治理放行后落 ext_alert_events（level_final 映射）、
双静默表合并命中（alertgov.silence_rules + engine silences）。
"""
import json
import os
import tempfile
import time
import unittest

from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM

TENANT = "hq"


class FakeNotify:
    """notify.on_alert 计数替身：记录每次调用的租户与告警行。"""

    def __init__(self):
        self.calls = []

    def on_alert(self, tenant, rows):
        self.calls.append((tenant, list(rows)))
        return len(rows)


class GovPipelineBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo("sqlite:///" + os.path.join(self.tmp.name, "gov.db"))
        self.addCleanup(self.repo.conn.close)
        self.iam = IAM(self.repo)
        self.platform = PlatformService(self.repo, None, iam=self.iam)
        self.notify = FakeNotify()
        self.platform.notify = self.notify
        self.platform._seed_alert_sources(TENANT)

    # ---------------- 工具 ----------------
    def push(self, events, source="webhook"):
        return self.platform.alert_push(
            TENANT, source, "ops-%s-%s" % (source, TENANT), events)

    def stored_rows(self, system=None):
        sql, args = "SELECT * FROM ext_alert_events WHERE tenant=?", [TENANT]
        if system:
            sql += " AND system=?"
            args.append(system)
        return self.repo._q(sql + " ORDER BY rowid", tuple(args))

    @staticmethod
    def labels_of(row):
        raw = row.get("labels")
        return json.loads(raw) if isinstance(raw, str) else (raw or {})

    def add_gov_silence(self, system="crm", level="all"):
        now = time.time()
        return self.platform.alertgov.create_silence(TENANT, {
            "sys": system, "level": level,
            "start_ts": now - 60, "end_ts": now + 3600,
            "reason": "维护窗口"}, "tester")

    def add_engine_silence(self, scope_type="system", scope_value="crm",
                           level_filter="all", end_offset=3600.0):
        now = time.time()
        self.repo._exec(
            "INSERT INTO silences(id,name,scope_type,scope_value,level_filter,"
            "start_ts,end_ts,reason,created_by,created) VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("sil-%d" % int(now * 1000000), "engine 静默", scope_type,
             scope_value, level_filter, now - 60, now + end_offset,
             "升级窗口", "admin", now))


class PushPipelineTests(GovPipelineBase):
    """alert_push 逐条过治理管道：silenced 丢弃 / compressed 去重 / 通过放行。"""

    def test_push_pass_stores_and_notifies(self):
        resp = self.push([{"system": "crm", "level": "严重",
                           "title": "CPU 使用率过高", "message": "CPU 95%"}])
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["accepted"], 1)
        rows = self.stored_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["system"], "crm")
        self.assertEqual(rows[0]["level"], "严重")
        labels = self.labels_of(rows[0])
        self.assertIn("origin", labels)
        self.assertIn("rca_score", labels, "通过告警应带 rca 评分标记")
        self.assertEqual(len(self.notify.calls), 1)
        self.assertEqual(len(self.notify.calls[0][1]), 1)

    def test_push_silenced_drops_store_and_notify(self):
        self.add_gov_silence("crm", "all")
        resp = self.push([{"system": "crm", "level": "严重",
                           "title": "T", "message": "m"}])
        self.assertEqual(resp["accepted"], 1)
        self.assertEqual(self.stored_rows(), [], "静默告警不应落表")
        self.assertEqual(self.notify.calls, [], "静默告警不应进通知")
        self.push([{"system": "billing", "level": "严重",
                    "title": "T", "message": "m"}])
        self.assertEqual(len(self.stored_rows()), 1, "未命中静默的系统正常落表")
        self.assertEqual(len(self.notify.calls), 1)

    def test_push_compressed_stores_with_group_and_dedups_notify(self):
        ts = time.time()
        event = {"system": "crm", "level": "严重", "title": "CPU 使用率过高",
                 "message": "CPU 95%", "ts": ts}
        resp = self.push([event, dict(event)])
        self.assertEqual(resp["accepted"], 2)
        rows = self.stored_rows()
        self.assertEqual(len(rows), 2, "压缩告警仍应落表")
        self.assertEqual(len(self.notify.calls), 1, "压缩条不进通知扇出")
        self.assertEqual(len(self.notify.calls[0][1]), 1)
        first = self.labels_of(rows[0])
        self.assertNotIn("gov", first, "首条放行不带压缩标记")
        second = self.labels_of(rows[1])
        self.assertEqual(second["gov"], "compressed")
        self.assertTrue(second["compress_group"], "压缩条应带 compress_group")

    def test_push_merges_assurance_marker(self):
        now = time.time()
        plan = self.platform.assurance.create_plan(TENANT, {
            "name": "两会重保", "level": "特级",
            "start_ts": now - 60, "end_ts": now + 3600,
            "systems": ["crm"]}, "tester")
        self.platform.assurance.tick(TENANT)
        self.push([{"system": "crm", "level": "严重",
                    "title": "T", "message": "m"}])
        labels = self.labels_of(self.stored_rows()[0])
        self.assertEqual(labels["assurance"]["id"], plan["id"])
        self.assertEqual(labels["assurance"]["name"], "两会重保")
        self.assertTrue(labels["assurance"]["boosted"], "特级重保 SEV2 应升档")

    def test_push_gov_exception_falls_back_to_direct_store(self):
        def boom(tenant, alert):
            raise RuntimeError("alertgov down")
        self.platform.alertgov.process = boom
        resp = self.push([
            {"system": "crm", "level": "严重", "title": "A", "message": "a"},
            {"system": "billing", "level": "一般", "title": "B", "message": "b"}])
        self.assertEqual(resp["accepted"], 2)
        self.assertEqual(len(self.stored_rows()), 2,
                         "治理异常整批回退：全部直落")
        self.assertEqual(len(self.notify.calls), 1)
        self.assertEqual(len(self.notify.calls[0][1]), 2,
                         "治理异常整批回退：全部通知")

    def test_push_without_alertgov_keeps_old_path(self):
        self.platform.alertgov = None
        resp = self.push([{"system": "crm", "level": "严重",
                           "title": "T", "message": "m"}])
        self.assertEqual(resp["accepted"], 1)
        self.assertEqual(len(self.stored_rows()), 1)
        self.assertEqual(len(self.notify.calls), 1)
        self.assertNotIn("rca_score", self.labels_of(self.stored_rows()[0]),
                         "未过治理管道不带治理标记")

    def test_sre_auto_receives_dedup_rows(self):
        seen = []

        def fake_auto(tenant, rows, user=""):
            seen.append(list(rows))
            return []
        self.platform.sre_auto_on_alert = fake_auto
        ts = time.time()
        event = {"system": "crm", "level": "严重", "title": "T",
                 "message": "m", "ts": ts}
        self.push([event, dict(event)])
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(seen[0]), 1, "自愈剧本触发应与通知同样去重")


class IngestStoreTests(GovPipelineBase):
    """ingest 通道：gov.process 放行后把 normalized 映射落 ext_alert_events。"""

    def _channel(self, key="gov-ch"):
        code, body = self.platform.ingest.create_channel(TENANT, {
            "key": key, "name": "治理验证通道", "rate_per_sec": 100})
        self.assertEqual(code, 200)
        return body["token"]

    def test_ingest_stores_alert_event_with_level_final(self):
        token = self._channel()
        code, resp = self.platform.ingest.ingest(TENANT, "gov-ch", token, [
            {"system": "crm", "rule": "cpu_high", "level": "high",
             "message": "CPU 使用率 95%"}])
        self.assertEqual(code, 200)
        self.assertEqual(resp["accepted"], 1)
        self.assertEqual(resp["alerts_stored"], 1)
        rows = self.stored_rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["level_final"], "SEV2", "level 应映射到 level_final")
        self.assertEqual(row["level"], "严重")
        self.assertEqual(row["system"], "crm")
        self.assertEqual(row["source"], "gov-ch", "source 应为通道 key")
        self.assertEqual(row["fingerprint"], "cpu_high", "rule 应映射到 fingerprint")
        labels = self.labels_of(row)
        self.assertEqual(labels["origin"], "ingest")
        self.assertEqual(labels["channel"], "gov-ch")

    def test_ingest_silenced_skips_store(self):
        token = self._channel()
        self.add_gov_silence("crm", "all")
        code, resp = self.platform.ingest.ingest(TENANT, "gov-ch", token, [
            {"system": "crm", "rule": "cpu_high", "level": "high",
             "message": "x"}])
        self.assertEqual(code, 200)
        self.assertEqual(resp["accepted"], 1)
        self.assertEqual(resp["alerts_stored"], 0)
        self.assertEqual(self.stored_rows(), [], "静默事件不落 ext_alert_events")

    def test_ingest_compressed_stores_with_group(self):
        token = self._channel()
        ts = time.time()
        event = {"system": "crm", "rule": "dup_rule", "level": "low",
                 "message": "x", "ts": ts}
        code, resp = self.platform.ingest.ingest(
            TENANT, "gov-ch", token, [event, dict(event)])
        self.assertEqual(resp["alerts_stored"], 2, "压缩条仍落表计数")
        rows = self.stored_rows()
        self.assertEqual(len(rows), 2)
        self.assertNotIn("gov", self.labels_of(rows[0]))
        second = self.labels_of(rows[1])
        self.assertEqual(second["gov"], "compressed")
        self.assertTrue(second["compress_group"])


class DualSilenceTests(GovPipelineBase):
    """双静默表合并：alertgov.silence_rules + engine silences 任一命中即静默。"""

    def test_engine_silences_table_silences_process(self):
        self.add_engine_silence("system", "crm", "all")
        hit = self.platform.alertgov.process(TENANT, {
            "system": "crm", "rule": "cpu_high", "level": "SEV3"})
        self.assertIn("silenced", hit["actions"])
        miss = self.platform.alertgov.process(TENANT, {
            "system": "billing", "rule": "cpu_high", "level": "SEV3"})
        self.assertEqual(miss["actions"], [])

    def test_engine_silence_level_filter_matches(self):
        self.add_engine_silence("system", "crm", "严重")
        sev2 = self.platform.alertgov.process(TENANT, {
            "system": "crm", "rule": "r1", "level": "SEV2"})
        self.assertIn("silenced", sev2["actions"], "level_filter=严重 应命中 SEV2")
        sev3 = self.platform.alertgov.process(TENANT, {
            "system": "crm", "rule": "r2", "level": "SEV3"})
        self.assertNotIn("silenced", sev3["actions"])

    def test_engine_silence_expired_window_released(self):
        self.add_engine_silence("system", "crm", "all", end_offset=-120)
        out = self.platform.alertgov.process(TENANT, {
            "system": "crm", "rule": "cpu", "level": "SEV3"})
        self.assertEqual(out["actions"], [], "窗口外静默应自动失效")

    def test_both_silence_tables_union(self):
        self.add_gov_silence("crm", "all")
        self.add_engine_silence("system", "billing", "all")
        for system in ("crm", "billing"):
            out = self.platform.alertgov.process(TENANT, {
                "system": system, "rule": "r", "level": "SEV3"})
            self.assertIn("silenced", out["actions"],
                          "%s 应命中任一静默表" % system)
        clean = self.platform.alertgov.process(TENANT, {
            "system": "oss", "rule": "r", "level": "SEV3"})
        self.assertEqual(clean["actions"], [])

    def test_engine_silences_missing_table_tolerated(self):
        self.repo._exec("DROP TABLE silences")
        out = self.platform.alertgov.process(TENANT, {
            "system": "crm", "rule": "cpu", "level": "SEV3"})
        self.assertEqual(out["actions"], [], "engine 静默表缺失应容错跳过")

    def test_engine_silence_blocks_alert_push(self):
        self.add_engine_silence("system", "crm", "all")
        resp = self.push([{"system": "crm", "level": "严重",
                           "title": "T", "message": "m"}])
        self.assertEqual(resp["accepted"], 1)
        self.assertEqual(self.stored_rows(), [], "engine 静默应贯通到 alert_push")
        self.assertEqual(self.notify.calls, [])


if __name__ == "__main__":
    unittest.main()
