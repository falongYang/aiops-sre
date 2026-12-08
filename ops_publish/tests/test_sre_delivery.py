"""Stage 17 发布事件与交付效能 —— 失败先行测试 + 环回 HTTP 验证。

固定时钟 + 临时 SQLite + 本地环回 HTTP；不访问真实 CI / 真实部署环境。
"""
import concurrent.futures
import http.client
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from service import sre_delivery as d
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot


NOW = 1_760_000_000.0
DAY = 86400.0


def _audit_count(repo, module="sre_delivery"):
    rows = repo._q("SELECT COUNT(*) AS n FROM audit WHERE module=?", (module,))
    return rows[0]["n"]


def _delivery_rows(repo, tenant):
    return repo._q("SELECT * FROM ext_entities WHERE tenant=? AND kind=? ORDER BY id",
                   (tenant, "pilot_ci_delivery"))


class _DeliveryHTTPHandler(BaseHTTPRequestHandler):
    """测试专用环回入口：直接派发到 DeliveryService，不改共享 api.py。"""
    service = None

    def log_message(self, *args):
        pass

    def _reply(self, status, body):
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self):
        session = self.service.platform.iam.sessions.get(
            self.headers.get("Cookie", "").replace("sid=", "", 1)
            if self.headers.get("Cookie", "").startswith("sid=") else "")
        if not session:
            self._reply(401, {"error": "unauthorized"})
            return
        parsed = urlparse(self.path)
        parts = parsed.path.strip("/").split("/")
        if len(parts) < 3 or parts[0] != "api" or parts[1] != "sre":
            self._reply(404, {"error": "not_found"})
            return
        action = parts[2]
        from urllib.parse import parse_qs
        payload = {key: values[0] for key, values in
                   parse_qs(parsed.query, keep_blank_values=False).items()}
        if self.command == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
        try:
            body = self.service.handle(action, session["tenant"], session["user"], payload)
            self._reply(200, body)
        except d.DeliveryError as exc:
            self._reply(exc.status, {"error": exc.code, "detail": str(exc)})
        except Exception as exc:  # pragma: no cover - 防御性
            self._reply(500, {"error": "internal", "detail": str(exc)})

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()


class DeliveryPureTests(unittest.TestCase):
    """纯函数：口径、unknown、冒充与关联。"""

    def test_normalize_keeps_unknown_and_rejects_event_import_masquerade(self):
        event = d.normalize_event({
            "service": "checkout", "source": "gitlab-ci", "event_id": "deploy-1",
            "event_type": "deployment",
        })
        self.assertEqual(event["version"], d.UNKNOWN)
        self.assertEqual(event["environment"], d.UNKNOWN)
        self.assertEqual(event["execution_mode"], "ci_event")
        self.assertIsNone(event["ts"])
        self.assertIsNone(event["lead_seconds"])
        with self.assertRaises(d.DeliveryError) as ctx:
            d.normalize_event({
                "service": "checkout", "source": "event_import", "event_id": "x",
                "event_type": "deployment",
            })
        self.assertEqual(ctx.exception.code, "event_import_forbidden")
        with self.assertRaises(d.DeliveryError) as ctx:
            d.normalize_event({
                "service": "checkout", "source": "ci", "event_id": "x",
                "event_type": "deployment", "execution_mode": "event_import",
            })
        self.assertEqual(ctx.exception.code, "event_import_forbidden")

    def test_normalize_rejects_bad_identifiers_and_types(self):
        for bad in ({"service": "bad service!"}, {"source": ""}, {"event_id": "x" * 81}):
            payload = {"service": "checkout", "source": "ci", "event_id": "e1",
                       "event_type": "deployment"}
            payload.update(bad)
            with self.assertRaises(d.DeliveryError):
                d.normalize_event(payload)
        with self.assertRaises(d.DeliveryError) as ctx:
            d.normalize_event({"service": "checkout", "source": "ci", "event_id": "e1",
                               "event_type": "publish"})
        self.assertEqual(ctx.exception.code, "unsupported_event_type")

    def test_metrics_data_scope_unknown_and_no_event_import(self):
        events = [
            {"event_type": "deployment", "ts": NOW - 10000, "failed": False,
             "lead_seconds": 100, "execution_mode": "ci_event",
             "fingerprint": "hq:checkout:ci:d1", "service": "checkout",
             "source": "ci", "event_id": "d1", "correlation_id": "d1",
             "version": "v1", "environment": "prod", "linked_deployment": None},
            {"event_type": "deployment", "ts": NOW - 5000, "failed": True,
             "lead_seconds": None, "execution_mode": "ci_event",
             "fingerprint": "hq:checkout:ci:d2", "service": "checkout",
             "source": "ci", "event_id": "d2", "correlation_id": "d2",
             "version": d.UNKNOWN, "environment": "prod", "linked_deployment": None},
            {"event_type": "failure", "ts": NOW - 4900, "execution_mode": "ci_event",
             "fingerprint": "hq:checkout:ci:f1", "service": "checkout",
             "source": "ci", "event_id": "f1", "correlation_id": "d2",
             "linked_deployment": "hq:checkout:ci:d2"},
            {"event_type": "recovery", "ts": NOW - 1000, "recovery_seconds": 3900,
             "execution_mode": "ci_event", "fingerprint": "hq:checkout:ci:r1",
             "service": "checkout", "source": "ci", "event_id": "r1",
             "correlation_id": "d2", "linked_deployment": "hq:checkout:ci:d2"},
            {"event_type": "deployment", "ts": None, "failed": True,
             "execution_mode": "ci_event", "fingerprint": "hq:checkout:ci:d3",
             "service": "checkout", "source": "ci", "event_id": "d3",
             "correlation_id": "d3", "version": d.UNKNOWN,
             "environment": d.UNKNOWN, "linked_deployment": None},
            # 旧 event_import 数据必须被交付指标忽略
            {"event_type": "deployment", "ts": NOW - 2000, "failed": True,
             "execution_mode": "event_import", "fingerprint": "legacy",
             "service": "checkout", "source": "event_import", "event_id": "legacy"},
        ]
        result = d.delivery_metrics(events, NOW, 7)
        self.assertEqual(result["deployments"], 2)
        self.assertEqual(result["failed_deployments"], 1)
        self.assertAlmostEqual(result["change_failure_rate"], 0.5)
        self.assertAlmostEqual(result["deployment_frequency_per_week"], 2.0)
        self.assertAlmostEqual(result["lead_seconds"], 100.0)
        self.assertAlmostEqual(result["recovery_seconds"], 3900.0)
        self.assertEqual(result["unknown_time"], 1)
        self.assertEqual(result["unlinked_failures"], 0)
        self.assertEqual(result["unlinked_recoveries"], 0)
        self.assertEqual(result["unknown_fields"]["lead_seconds"], 1)
        self.assertEqual(result["unknown_fields"]["version"], 1)
        self.assertEqual(result["total_events"], 5)

    def test_correlate_handles_out_of_order_and_unlinked(self):
        events = [
            {"event_type": "recovery", "ts": NOW - 1000, "recovery_seconds": 60,
             "execution_mode": "ci_event", "fingerprint": "r", "service": "checkout",
             "source": "ci", "event_id": "r", "correlation_id": "d", "linked_deployment": None},
            {"event_type": "deployment", "ts": NOW - 2000, "failed": True,
             "execution_mode": "ci_event", "fingerprint": "d", "service": "checkout",
             "source": "ci", "event_id": "d", "correlation_id": "d", "linked_deployment": None},
            {"event_type": "failure", "ts": NOW - 1900, "execution_mode": "ci_event",
             "fingerprint": "f", "service": "checkout", "source": "ci", "event_id": "f",
             "correlation_id": "orphan", "linked_deployment": None},
        ]
        result = d.correlate(events)
        self.assertEqual(result["deployments"][0]["fingerprint"], "d")
        self.assertEqual(result["recoveries"][0]["linked_deployment"], "d")
        self.assertEqual(result["unlinked_failures"], 1)
        self.assertEqual(len(result["pairs"]), 1)
        self.assertEqual(result["pairs"][0]["recovery"]["fingerprint"], "r")


class DeliveryServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/delivery.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW, sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.service = d.DeliveryService(self.pilot, platform=self.platform, clock=lambda: NOW)
        self.pilot.put("hq", "service", "checkout",
                       {"code": "checkout", "name": "Checkout", "status": "启用"}, "admin")
        self.writer = self.iam.sessions.create("admin", "hq")
        self.viewer = self.iam.sessions.create("viewer_wang", "hq")

    def _payload(self, event_id="d1", **extra):
        payload = {"service": "checkout", "source": "gitlab-ci", "event_id": event_id,
                   "event_type": "deployment", "ts": NOW - 1000, "version": "v1",
                   "environment": "prod", "lead_seconds": 120, "correlation_id": event_id}
        payload.update(extra)
        return payload

    def test_ingest_idempotent_and_ci_event_marked(self):
        first = self.service.ingest("hq", self._payload(), "admin")
        second = self.service.ingest("hq", self._payload(), "admin")
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        self.assertEqual(first["revision"], 1)
        self.assertEqual(second["revision"], 1)
        rows = _delivery_rows(self.repo, "hq")
        self.assertEqual(len(rows), 1)
        record = json.loads(rows[0]["data"])
        self.assertEqual(record["execution_mode"], "ci_event")
        self.assertEqual(record["actor"], "admin")
        self.assertEqual(_audit_count(self.repo), 1)

    def test_ingest_conflict_and_cas(self):
        self.service.ingest("hq", self._payload(), "admin")
        with self.assertRaises(d.DeliveryError) as ctx:
            self.service.ingest("hq", self._payload(version="v2"), "admin")
        self.assertEqual(ctx.exception.code, "event_conflict")
        with self.assertRaises(d.DeliveryError) as ctx:
            self.service.ingest("hq", self._payload(), "admin", expected_revision=7)
        self.assertEqual(ctx.exception.code, "revision_conflict")
        self.assertEqual(_audit_count(self.repo), 1)

    def test_out_of_order_recovery_backlinks_and_cas_on_link(self):
        recovery = self.service.ingest("hq", {
            "service": "checkout", "source": "gitlab-ci", "event_id": "r1",
            "event_type": "recovery", "ts": NOW - 200, "correlation_id": "d1",
            "recovery_seconds": 300,
        }, "admin")
        self.assertIsNone(recovery["linked_deployment"])
        deploy = self.service.ingest("hq", self._payload(failed=True), "admin")
        rkey = d.fingerprint("hq", "checkout", "gitlab-ci", "r1")
        linked = self.pilot.get("hq", "ci_delivery", rkey)
        self.assertEqual(linked["linked_deployment"], deploy["fingerprint"])
        self.assertEqual(linked["revision"], 2)
        result = self.service.metrics("hq", "checkout", NOW, 7)
        self.assertAlmostEqual(result["recovery_seconds"], 300.0)
        self.assertGreaterEqual(_audit_count(self.repo), 3)

    def test_missing_fields_stay_unknown(self):
        event = self.service.ingest("hq", {
            "service": "checkout", "source": "gitlab-ci", "event_id": "bare",
            "event_type": "deployment",
        }, "admin")
        self.assertIsNone(event["ts"])
        self.assertEqual(event["version"], d.UNKNOWN)
        self.assertEqual(event["environment"], d.UNKNOWN)
        result = self.service.metrics("hq", "checkout", NOW, 7)
        self.assertEqual(result["deployments"], 0)
        self.assertEqual(result["unknown_time"], 1)
        self.assertIsNone(result["change_failure_rate"])
        self.assertIsNone(result["deployment_frequency_per_week"])

    def test_cross_tenant_isolation(self):
        self.service.ingest("hq", self._payload(), "admin")
        with self.assertRaises(d.DeliveryError) as ctx:
            self.service.metrics("prov-a", "checkout", NOW, 7)
        self.assertEqual(ctx.exception.status, 404)
        with self.assertRaises(d.DeliveryError) as ctx:
            self.service.ingest("prov-a", self._payload(), "admin")
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(len(_delivery_rows(self.repo, "prov-a")), 0)

    def test_permission_cas_and_payload_tenant_ignored(self):
        with self.assertRaises(d.DeliveryError) as ctx:
            self.service.handle("delivery_ingest", "hq", "viewer_wang", self._payload())
        self.assertEqual(ctx.exception.status, 403)
        payload = self._payload(tenant="prov-a")
        event = self.service.handle("delivery_ingest", "hq", "admin", payload)
        self.assertEqual(event["fingerprint"], "hq:checkout:gitlab-ci:d1")
        self.assertEqual(len(_delivery_rows(self.repo, "prov-a")), 0)
        with self.assertRaises(d.DeliveryError):
            self.service.handle("delivery_ingest", "hq", "admin", {}, expected_revision=9)

    def test_concurrent_ingest_is_idempotent(self):
        barrier = threading.Barrier(4)

        def worker():
            barrier.wait()
            return self.service.ingest("hq", self._payload(), "admin")

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: worker(), range(4)))
        self.assertEqual(len({r["fingerprint"] for r in results}), 1)
        self.assertEqual(len(_delivery_rows(self.repo, "hq")), 1)
        self.assertEqual(_audit_count(self.repo), 1)

    def test_retraceability_and_event_import_ignored(self):
        self.pilot.put("hq", "deployment", "legacy-ci",
                       {"code": "checkout", "ts": NOW - 500, "failed": True,
                        "execution_mode": "event_import"}, "admin")
        self.service.ingest("hq", self._payload(failed=True), "admin")
        result = self.service.metrics("hq", "checkout", NOW, 7)
        self.assertEqual(result["deployments"], 1)
        self.assertEqual(result["failed_deployments"], 1)
        trace = result["events"][0]
        self.assertEqual(trace["fingerprint"], "hq:checkout:gitlab-ci:d1")
        self.assertEqual(trace["actor"], "admin")
        self.assertEqual(trace["revision"], 1)
        self.assertIsNotNone(trace["ingested_at"])
        audit = self.repo._q("SELECT * FROM audit WHERE module='sre_delivery'")
        self.assertEqual(audit[0]["target"], "hq:checkout:gitlab-ci:d1")
        self.assertEqual(audit[0]["username"], "admin")


class DeliveryHTTPTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/delivery_http.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW, sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.service = d.DeliveryService(self.pilot, platform=self.platform, clock=lambda: NOW)
        self.pilot.put("hq", "service", "checkout",
                       {"code": "checkout", "name": "Checkout", "status": "启用"}, "admin")
        self.writer = self.iam.sessions.create("admin", "hq")
        self.viewer = self.iam.sessions.create("viewer_wang", "hq")
        handler = type("BoundDeliveryHandler", (_DeliveryHTTPHandler,), {"service": self.service})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.thread.join()

    def request(self, method, action, payload=None, sid=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if sid:
            headers["Cookie"] = "sid=" + sid
        connection.request(method, "/api/sre/" + action,
                           json.dumps(payload) if payload is not None else None, headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        return response.status, body

    def test_http_ingest_metrics_permissions_and_no_side_effect_reads(self):
        status, _ = self.request("POST", "delivery_ingest", {
            "service": "checkout", "source": "gitlab-ci", "event_id": "d1",
            "event_type": "deployment", "ts": NOW - 10, "failed": True,
        })
        self.assertEqual(status, 401)
        status, error = self.request("POST", "delivery_ingest", {
            "service": "checkout", "source": "gitlab-ci", "event_id": "d1",
            "event_type": "deployment",
        }, sid=self.viewer)
        self.assertEqual(status, 403)
        self.assertEqual(error["error"], "permission_denied")
        before = len(_delivery_rows(self.repo, "hq"))
        status, event = self.request("POST", "delivery_ingest", {
            "service": "checkout", "source": "gitlab-ci", "event_id": "d1",
            "event_type": "deployment", "ts": NOW - 10, "failed": True,
        }, sid=self.writer)
        self.assertEqual(status, 200)
        self.assertEqual(event["execution_mode"], "ci_event")
        status, metrics = self.request("GET", "delivery_metrics?service=checkout&days=7",
                                       sid=self.writer)
        self.assertEqual(status, 200)
        self.assertEqual(metrics["deployments"], 1)
        self.assertEqual(metrics["failed_deployments"], 1)
        self.assertAlmostEqual(metrics["change_failure_rate"], 1.0)
        self.assertEqual(len(_delivery_rows(self.repo, "hq")), before + 1)
        # GET 重复读取不产生写入或审计
        audit_before = _audit_count(self.repo)
        self.request("GET", "delivery_metrics?service=checkout&days=7", sid=self.writer)
        self.assertEqual(_audit_count(self.repo), audit_before)
        self.assertEqual(len(_delivery_rows(self.repo, "hq")), before + 1)


if __name__ == "__main__":
    unittest.main()
