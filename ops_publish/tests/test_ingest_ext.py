# -*- coding: utf-8 -*-
"""R6 数据接入扩展单测：通道 / 令牌 / 限流 / 归一化 / Syslog / 统计 / 告警转发。"""
import json
import os
import tempfile
import unittest

from service import alertgov as alertgov_mod
from service.db import Repo
from service.ingest_ext import IngestService, parse_syslog, sev_norm

TENANT = "hq"
BASE_TS = 1796522400.0


class Clock:
    def __init__(self, now=BASE_TS):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


class FakeAlertGov:
    """alertgov 动态探测 mock：记录调用，可选抛错 / 指定治理动作。"""

    def __init__(self, fail=False, actions=None):
        self.calls = []
        self.fail = fail
        self.actions = list(actions or [])

    def process(self, tenant, alert):
        self.calls.append({"tenant": tenant, "alert": alert})
        if self.fail:
            raise RuntimeError("alertgov down")
        return {"actions": list(self.actions), "alert": alert}


class FakePlatform:
    def __init__(self, alertgov=None):
        self.alertgov = alertgov
        self.repo = None
        self.iam = None
        self.ingest = None


class IngestTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo("sqlite:///" + os.path.join(self.tmp.name, "ingest.db"))
        self.clock = Clock()
        self.alertgov = FakeAlertGov()
        self.platform = FakePlatform(alertgov=self.alertgov)
        self.svc = IngestService(self.repo, iam=None, platform=self.platform,
                                 clock=self.clock)

    def create_channel(self, key="web-1", **overrides):
        payload = {"key": key, "name": "北向 Webhook", "protocol": "webhook",
                   "rate_per_sec": 100, "desc": "网管北向测试通道"}
        payload.update(overrides)
        return self.svc.create_channel(TENANT, payload)


class EnsureTests(IngestTestBase):
    def test_ensure_idempotent(self):
        self.svc.ensure()
        self.svc.ensure()
        rows = self.repo._q(
            "SELECT name FROM sqlite_master WHERE type='table' AND "
            "name IN ('ingest_channels','raw_events')")
        self.assertEqual(sorted(r["name"] for r in rows),
                         ["ingest_channels", "raw_events"])

    def test_two_services_share_schema(self):
        second = IngestService(self.repo, platform=self.platform, clock=self.clock)
        code, _ = second.api_get(TENANT, "channels")
        self.assertEqual(code, 200)


class ChannelTests(IngestTestBase):
    def test_create_channel_returns_plaintext_token(self):
        code, body = self.create_channel()
        self.assertEqual(code, 200)
        token = body["token"]
        self.assertEqual(len(token), 32)
        self.assertEqual(body["channel"]["key"], "web-1")
        self.assertEqual(body["channel"]["token"], token)
        self.assertEqual(body["channel"]["rate_per_sec"], 100)

    def test_create_duplicate_key_400(self):
        code, _ = self.create_channel("web-1")
        self.assertEqual(code, 200)
        code, body = self.create_channel("web-1")
        self.assertEqual(code, 400)
        self.assertIn("已存在", body["error"])

    def test_create_invalid_protocol_400(self):
        code, _ = self.create_channel(protocol="kafka")
        self.assertEqual(code, 400)

    def test_create_requires_key(self):
        code, body = self.svc.create_channel(TENANT, {"name": "无 key"})
        self.assertEqual(code, 400)

    def test_rate_default_and_clamp(self):
        _, body = self.create_channel("r0", rate_per_sec=None)
        self.assertEqual(body["channel"]["rate_per_sec"], 10)
        _, body = self.create_channel("r1", rate_per_sec=9999)
        self.assertEqual(body["channel"]["rate_per_sec"], 1000)
        _, body = self.create_channel("r2", rate_per_sec=0)
        self.assertEqual(body["channel"]["rate_per_sec"], 1)

    def test_list_channels_masks_token(self):
        _, body = self.create_channel()
        token = body["token"]
        channels = self.svc.list_channels(TENANT)
        self.assertEqual(len(channels), 1)
        self.assertEqual(channels[0]["token"], "****" + token[-4:])
        self.assertNotIn(token, channels[0]["token"])

    def test_rotate_token_invalidates_old(self):
        _, body = self.create_channel()
        old = body["token"]
        code, resp = self.svc.rotate_token(TENANT, "web-1")
        self.assertEqual(code, 200)
        self.assertNotEqual(resp["token"], old)
        self.assertEqual(self.svc.ingest(TENANT, "web-1", old, [])[0], 403)
        self.assertEqual(
            self.svc.ingest(TENANT, "web-1", resp["token"], [])[0], 200)

    def test_rotate_missing_channel_404(self):
        self.assertEqual(self.svc.rotate_token(TENANT, "ghost")[0], 404)

    def test_disable_then_enable(self):
        _, body = self.create_channel()
        token = body["token"]
        code, resp = self.svc.disable_channel(TENANT, "web-1")
        self.assertEqual(code, 200)
        self.assertEqual(resp["channel"]["enabled"], 0)
        self.assertEqual(self.svc.ingest(TENANT, "web-1", token, [])[0], 403)
        self.svc.enable_channel(TENANT, "web-1")
        self.assertEqual(self.svc.ingest(TENANT, "web-1", token, [])[0], 200)
        self.assertEqual(self.svc.disable_channel(TENANT, "ghost")[0], 404)


class IngestFlowTests(IngestTestBase):
    def test_ingest_stores_events(self):
        _, body = self.create_channel()
        code, resp = self.svc.ingest(TENANT, "web-1", body["token"], [
            {"system": "crm", "rule": "cpu_high", "level": "high",
             "message": "CPU 使用率 95%", "source": "webhook"},
            {"system": "boss", "rule": "mem_high", "message": "MEM 90%"},
        ])
        self.assertEqual(code, 200)
        self.assertEqual(resp["accepted"], 2)
        self.assertEqual(resp["dropped"], 0)
        self.assertEqual(resp["alerts_stored"], 2)
        rows = self.repo._q(
            "SELECT * FROM raw_events WHERE tenant=? AND status='stored'",
            (TENANT,))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["channel_key"], "web-1")
        self.assertEqual(rows[0]["drop_reason"], "")

    def test_ingest_wrong_token_403(self):
        self.create_channel()
        code, _ = self.svc.ingest(TENANT, "web-1", "wrong-token", [])
        self.assertEqual(code, 403)

    def test_ingest_disabled_channel_403(self):
        _, body = self.create_channel()
        self.svc.disable_channel(TENANT, "web-1")
        code, _ = self.svc.ingest(TENANT, "web-1", body["token"], [])
        self.assertEqual(code, 403)

    def test_ingest_missing_channel_404(self):
        code, _ = self.svc.ingest(TENANT, "ghost", "x", [])
        self.assertEqual(code, 404)

    def test_ingest_non_list_events_400(self):
        _, body = self.create_channel()
        code, _ = self.svc.ingest(TENANT, "web-1", body["token"], {"a": 1})
        self.assertEqual(code, 400)

    def test_rate_limit_drops(self):
        _, body = self.create_channel(rate_per_sec=1)
        events = [{"system": "s", "rule": "r"} for _ in range(5)]
        code, resp = self.svc.ingest(TENANT, "web-1", body["token"], events)
        self.assertEqual(code, 200)
        self.assertEqual(resp["accepted"], 1)
        self.assertEqual(resp["dropped"], 4)
        rows = self.repo._q(
            "SELECT * FROM raw_events WHERE drop_reason='rate_limited'")
        self.assertEqual(len(rows), 4)

    def test_rate_bucket_refills_after_window(self):
        _, body = self.create_channel(rate_per_sec=1)
        _, first = self.svc.ingest(
            TENANT, "web-1", body["token"], [{"system": "s", "rule": "r"}])
        self.assertEqual(first["accepted"], 1)
        self.clock.advance(1.0)
        _, second = self.svc.ingest(
            TENANT, "web-1", body["token"], [{"system": "s", "rule": "r"}])
        self.assertEqual(second["accepted"], 1)

    def test_missing_fields_dropped(self):
        _, body = self.create_channel()
        code, resp = self.svc.ingest(
            TENANT, "web-1", body["token"],
            [{"rule": "no-system"}, {"system": "s"}, "not-a-dict"])
        self.assertEqual(code, 200)
        self.assertEqual(resp["dropped"], 3)
        rows = self.repo._q(
            "SELECT * FROM raw_events WHERE drop_reason='missing_fields'")
        self.assertEqual(len(rows), 3)


class NormalizeTests(IngestTestBase):
    def test_field_mapping_snake_aliases(self):
        normalized, reason = self.svc.normalize(
            {"sys_name": "crm", "name": "cpu_high", "sev": "high", "msg": "x"})
        self.assertIsNone(reason)
        self.assertEqual(normalized["system"], "crm")
        self.assertEqual(normalized["rule"], "cpu_high")
        self.assertEqual(normalized["level"], "SEV2")

    def test_defaults_ts_and_level(self):
        normalized, _ = self.svc.normalize({"system": "s", "rule": "r"})
        self.assertEqual(normalized["ts"], BASE_TS)
        self.assertEqual(normalized["level"], "SEV4")

    def test_missing_system_returns_reason(self):
        normalized, reason = self.svc.normalize({"rule": "r"})
        self.assertIsNone(normalized)
        self.assertEqual(reason, "missing_fields")

    def test_sev_norm_matrix(self):
        self.assertEqual(sev_norm("critical"), "SEV1")
        self.assertEqual(sev_norm("high"), "SEV2")
        self.assertEqual(sev_norm("medium"), "SEV3")
        self.assertEqual(sev_norm("low"), "SEV4")
        self.assertEqual(sev_norm("SEV1"), "SEV1")
        self.assertEqual(sev_norm("unknown-sev"), "SEV4")

    def test_sev_norm_authoritative_from_alertgov(self):
        # R7：sev_norm 统一引用 alertgov 权威版（21 项），解除本地 16 项旧映射
        self.assertIs(sev_norm, alertgov_mod.sev_norm)
        self.assertEqual(sev_norm("fatal"), "SEV1")
        self.assertEqual(sev_norm("error"), "SEV2")
        self.assertEqual(sev_norm("warning"), "SEV3")
        self.assertEqual(sev_norm("info"), "SEV4")


class AlertGovForwardTests(IngestTestBase):
    def test_forwards_to_alertgov(self):
        _, body = self.create_channel()
        self.svc.ingest(TENANT, "web-1", body["token"], [
            {"system": "a", "rule": "r1"}, {"system": "b", "rule": "r2"}])
        self.assertEqual(len(self.alertgov.calls), 2)
        self.assertEqual(self.alertgov.calls[0]["tenant"], TENANT)
        self.assertEqual(self.alertgov.calls[0]["alert"]["system"], "a")

    def test_alertgov_exception_swallowed(self):
        self.alertgov.fail = True
        _, body = self.create_channel()
        code, resp = self.svc.ingest(
            TENANT, "web-1", body["token"], [{"system": "a", "rule": "r"}])
        self.assertEqual(code, 200)
        self.assertEqual(resp["accepted"], 1)
        self.assertEqual(resp["alerts_stored"], 0)

    def test_no_alertgov_still_stored(self):
        self.platform.alertgov = None
        _, body = self.create_channel()
        code, resp = self.svc.ingest(
            TENANT, "web-1", body["token"], [{"system": "a", "rule": "r"}])
        self.assertEqual(code, 200)
        self.assertEqual(resp["accepted"], 1)
        self.assertEqual(resp["alerts_stored"], 0)
        rows = self.repo._q(
            "SELECT * FROM raw_events WHERE status='stored'")
        self.assertEqual(len(rows), 1)


class SyslogTests(unittest.TestCase):
    def test_parse_valid_rfc3164(self):
        parsed = parse_syslog(
            "<34>Oct 11 22:14:15 mymachine su: 'su root' failed for lonvick")
        self.assertEqual(parsed["pri"], 34)
        self.assertEqual(parsed["facility"], 4)
        self.assertEqual(parsed["severity"], 2)
        self.assertEqual(parsed["ts_text"], "Oct 11 22:14:15")
        self.assertEqual(parsed["host"], "mymachine")
        self.assertEqual(parsed["tag"], "su")
        self.assertEqual(parsed["msg"], "'su root' failed for lonvick")

    def test_parse_syslog_with_ip_host(self):
        parsed = parse_syslog("<13>Feb  5 17:32:18 10.0.0.99 sshd[1234]: Accepted password")
        self.assertEqual(parsed["pri"], 13)
        self.assertEqual(parsed["facility"], 1)
        self.assertEqual(parsed["severity"], 5)
        self.assertEqual(parsed["host"], "10.0.0.99")
        self.assertEqual(parsed["tag"], "sshd[1234]")
        self.assertEqual(parsed["msg"], "Accepted password")

    def test_parse_invalid_returns_raw(self):
        self.assertEqual(parse_syslog("not a syslog line"),
                         {"raw": "not a syslog line"})
        self.assertEqual(parse_syslog(""), {"raw": ""})
        self.assertEqual(parse_syslog(None), {"raw": ""})


class StatsTests(IngestTestBase):
    def test_stats_empty_tables_tolerant(self):
        stats = self.svc.stats(TENANT, days=1)
        self.assertEqual(stats["series"], [])
        self.assertEqual(stats["channels"], [])
        self.assertEqual(stats["drops_by_reason"], {})

    def test_stats_aggregation(self):
        _, body = self.create_channel(rate_per_sec=1)
        self.svc.ingest(TENANT, "web-1", body["token"],
                        [{"system": "a", "rule": "r"} for _ in range(3)])
        stats = self.svc.stats(TENANT, days=1)
        self.assertEqual(len(stats["series"]), 1)
        self.assertEqual(stats["series"][0]["received"], 3)
        self.assertEqual(stats["series"][0]["stored"], 1)
        self.assertEqual(stats["series"][0]["dropped"], 2)
        self.assertEqual(stats["drops_by_reason"], {"rate_limited": 2})
        self.assertEqual(len(stats["channels"]), 1)
        self.assertEqual(stats["channels"][0]["key"], "web-1")
        self.assertEqual(stats["channels"][0]["received"], 3)
        self.assertEqual(stats["channels"][0]["dropped"], 2)


class ApiRouteTests(IngestTestBase):
    def test_api_get_channels_and_404(self):
        self.create_channel()
        code, body = self.svc.api_get(TENANT, "api/ext/ingest/channels")
        self.assertEqual(code, 200)
        self.assertEqual(len(body["channels"]), 1)
        self.assertIn("****", body["channels"][0]["token"])
        code, _ = self.svc.api_get(TENANT, "unknown-route")
        self.assertEqual(code, 404)

    def test_api_get_stats_with_days(self):
        self.create_channel()
        code, body = self.svc.api_get(TENANT, "stats", {"days": 2})
        self.assertEqual(code, 200)
        self.assertIn("series", body)
        self.assertIn("drops_by_reason", body)

    def test_api_post_channel_lifecycle(self):
        code, body = self.svc.api_post(TENANT, "admin", "channel",
                                       {"key": "api-ch", "name": "API 通道"})
        self.assertEqual(code, 200)
        cid = body["channel"]["id"]
        self.assertEqual(len(body["token"]), 32)
        code, _ = self.svc.api_post(TENANT, "admin", "channel/rotate", {"id": cid})
        self.assertEqual(code, 200)
        code, _ = self.svc.api_post(TENANT, "admin", "channel/disable", {"id": cid})
        self.assertEqual(code, 200)
        code, _ = self.svc.api_post(TENANT, "admin", "channel/enable", {"id": cid})
        self.assertEqual(code, 200)
        code, _ = self.svc.api_post(TENANT, "admin", "bogus", {})
        self.assertEqual(code, 404)

    def test_api_post_channel_test_pushes_three_samples(self):
        code, body = self.svc.api_post(TENANT, "admin", "channel",
                                       {"key": "t-ch", "rate_per_sec": 100})
        cid = body["channel"]["id"]
        code, resp = self.svc.api_post(TENANT, "admin", "channel/test", {"id": cid})
        self.assertEqual(code, 200)
        self.assertEqual(resp["accepted"], 3)
        self.assertEqual(resp["dropped"], 0)

    def test_api_post_channel_test_custom_events(self):
        code, body = self.svc.api_post(TENANT, "admin", "channel",
                                       {"key": "t-ch", "rate_per_sec": 100})
        cid = body["channel"]["id"]
        code, resp = self.svc.api_post(
            TENANT, "admin", "channel/test",
            {"id": cid, "events": [{"system": "x", "rule": "y"}]})
        self.assertEqual(code, 200)
        self.assertEqual(resp["accepted"], 1)

    def test_api_post_channel_test_missing_channel_404(self):
        code, _ = self.svc.api_post(TENANT, "admin", "channel/test",
                                    {"id": "ghost"})
        self.assertEqual(code, 404)


class AlertEventStoreTests(IngestTestBase):
    """R7 落表修复：治理放行后 normalized 映射落 ext_alert_events。"""

    def _stored(self):
        return self.repo._q(
            "SELECT * FROM ext_alert_events WHERE tenant=?", (TENANT,))

    def test_ingest_stores_alert_event_row(self):
        _, body = self.create_channel()
        code, resp = self.svc.ingest(TENANT, "web-1", body["token"], [
            {"system": "crm", "rule": "cpu_high", "level": "high",
             "message": "CPU 使用率 95%"}])
        self.assertEqual(code, 200)
        self.assertEqual(resp["alerts_stored"], 1)
        rows = self._stored()
        self.assertEqual(len(rows), 1, "放行事件应落 ext_alert_events")
        self.assertEqual(rows[0]["level_final"], "SEV2", "level 应映射 level_final")
        self.assertEqual(rows[0]["level"], "严重")
        self.assertEqual(rows[0]["system"], "crm")
        self.assertEqual(rows[0]["source"], "web-1", "source 应为通道 key")
        self.assertEqual(rows[0]["fingerprint"], "cpu_high")
        labels = json.loads(rows[0]["labels"])
        self.assertEqual(labels["origin"], "ingest")
        self.assertEqual(labels["channel"], "web-1")

    def test_ingest_silenced_skips_alert_event_store(self):
        self.alertgov.actions = ["silenced"]
        _, body = self.create_channel()
        code, resp = self.svc.ingest(TENANT, "web-1", body["token"], [
            {"system": "crm", "rule": "cpu_high", "level": "high"}])
        self.assertEqual(code, 200)
        self.assertEqual(resp["accepted"], 1)
        self.assertEqual(resp["alerts_stored"], 0)
        self.assertEqual(self._stored(), [], "静默事件不落 ext_alert_events")

    def test_ingest_compressed_still_stores_with_group(self):
        self.alertgov.actions = ["compressed"]
        _, body = self.create_channel()
        code, resp = self.svc.ingest(TENANT, "web-1", body["token"], [
            {"system": "crm", "rule": "cpu_high", "level": "high"}])
        self.assertEqual(code, 200)
        self.assertEqual(resp["alerts_stored"], 1, "压缩条仍落表计数")
        rows = self._stored()
        self.assertEqual(len(rows), 1)
        labels = json.loads(rows[0]["labels"])
        self.assertEqual(labels["gov"], "compressed")
        self.assertIn("compress_group", labels)


if __name__ == "__main__":
    unittest.main()
