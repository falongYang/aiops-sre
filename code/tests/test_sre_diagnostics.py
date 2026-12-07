"""Stage 18 — read-only diagnostics and sanitized evidence packages."""
import json
import unittest

from service import sre_diagnostics as d


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.registry = d.AdapterRegistry()
        self.registry.register("metrics", lambda t, s, w, n: {"points": [1, 2, 3]})
        self.registry.register("logs", lambda t, s, w, n: [{"msg": "ok", "token": "secret-xyz"}])
        self.registry.register("topology", lambda t, s, w, n: {"nodes": ["a", "b"]})
        self.window = {"from": 100, "to": 200}

    def package(self, **kw):
        params = dict(tenant="hq", service="checkout", window=self.window, now=200, actor="viewer_wang")
        params.update(kw)
        return d.build_package(self.registry, **params)

    def test_whitelist_all_read_only_and_deterministic_digest(self):
        first = self.package()
        second = self.package()
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual([x["adapter"] for x in first["adapter_results"]],
                         ["logs", "metrics", "topology"])
        self.assertTrue(all(x["status"] == "ok" for x in first["adapter_results"]))
        self.assertEqual(first["adapter_results"][0]["data"][0]["token"], d.REDACTED)
        self.assertEqual(first["execution_mode"], "read_only")
        self.assertEqual(first["causality"], "unverified")

    def test_unknown_adapter_and_duplicate_rejected(self):
        with self.assertRaises(d.DiagnosticError):
            self.package(adapters=["metrics", "unknown"])
        with self.assertRaises(d.DiagnosticError):
            self.package(adapters=["metrics", "metrics"])
        with self.assertRaises(d.DiagnosticError):
            self.registry.register("metrics", lambda *a: None)

    def test_failure_and_timeout_recorded_as_facts(self):
        self.registry.register("flaky", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
        result = self.package(adapters=["flaky"])["adapter_results"][0]
        self.assertEqual(result["status"], "failed")
        self.assertIn("boom", result["error"])
        self.registry.register("slow", lambda *a: {"x": 1})
        result = self.package(adapters=["slow"], budget=0)["adapter_results"][0]
        self.assertEqual(result["status"], "timeout")
        self.assertIsNone(result["data"])

    def test_bad_window_and_oversized_links_rejected(self):
        for window in ({"from": 300, "to": 200}, {"from": "x", "to": 200}, {}):
            with self.assertRaises(d.DiagnosticError):
                self.package(window=window)
        with self.assertRaises(d.DiagnosticError):
            self.package(metric_links=[{"url": "/x"}] * 51)
        with self.assertRaises(d.DiagnosticError):
            self.package(log_links=[{"title": "no locator"}])
        topo = self.package(topology={"nodes": ["a"], "secret": "Bearer eyJabcdefghijklmnop"})["topology_snapshot"]
        self.assertEqual(topo["secret"], d.REDACTED)

    def test_export_permission_and_canonical_bytes(self):
        package = self.package()
        body, digest = d.export_package(package, can_export=lambda t, s: t == "hq")
        self.assertEqual(digest, package["sha256"])
        self.assertEqual(json.loads(body)["service"], "checkout")
        with self.assertRaises(d.DiagnosticError):
            d.export_package(package, can_export=lambda t, s: False)
        with self.assertRaises(d.DiagnosticError):
            d.export_package(dict(package, sha256="0" * 64), can_export=lambda t, s: True)

    def test_recursion_and_nested_redaction(self):
        payload = {"a": {"api_key": "x", "nested": [{"password": "y", "value": 7}]},
                   "url": "/x?token=secret-value&page=2"}
        cleaned = d.redact(payload)
        self.assertEqual(cleaned["a"]["api_key"], d.REDACTED)
        self.assertEqual(cleaned["a"]["nested"][0]["password"], d.REDACTED)
        self.assertEqual(cleaned["a"]["nested"][0]["value"], 7)
        self.assertEqual(cleaned["url"], "/x?token=" + d.REDACTED + "&page=2")


if __name__ == "__main__":
    unittest.main()
