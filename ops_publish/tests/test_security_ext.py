# -*- coding: utf-8 -*-
"""R6 安全合规扩展单测：脱敏 / 登录策略 / 锁定 / 等保清单 / 留痕 / API 路由。"""
import os
import tempfile
import unittest

from service.db import Repo
from service.security_ext import (
    SecurityService, mask_phone, mask_idcard, mask_email, mask_text)

TENANT = "hq"
BASE_TS = 1796522400.0


class Clock:
    def __init__(self, now=BASE_TS):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


class FakeIAM:
    def __init__(self, roles=None):
        self.roles = roles if roles is not None else {
            "admin": ["*"], "ops": ["ext:read"], "viewer": []}


class FakePlatform:
    def __init__(self, iam=None, ingest=None):
        self.iam = iam
        self.ingest = ingest
        self.repo = None
        self.alertgov = None


class FakeIngest:
    def __init__(self, count=2):
        self.count = count

    def list_channels(self, tenant):
        return [{"key": "ch-%d" % i} for i in range(self.count)]


class SecurityTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repo("sqlite:///" + os.path.join(self.tmp.name, "security.db"))
        self.clock = Clock()
        self.iam = FakeIAM()
        self.platform = FakePlatform(iam=self.iam)
        self.svc = SecurityService(self.repo, iam=self.iam, platform=self.platform,
                                   clock=self.clock)


class MaskFunctionTests(unittest.TestCase):
    def test_mask_phone(self):
        self.assertEqual(mask_phone("13812345678"), "138****5678")
        self.assertEqual(mask_phone("19912345678"), "199****5678")
        self.assertEqual(mask_phone("1381234567"), "1381234567")
        self.assertEqual(mask_phone("no phone here"), "no phone here")
        self.assertEqual(mask_phone(None), "")

    def test_mask_idcard(self):
        self.assertEqual(mask_idcard("110101199001011234"),
                         "110***********1234")
        self.assertEqual(mask_idcard("11010119900101123X"),
                         "110***********123X")
        self.assertEqual(mask_idcard("12345"), "12345")

    def test_mask_email(self):
        self.assertEqual(mask_email("zhangsan@example.com"),
                         "z***@example.com")
        self.assertEqual(mask_email("a@b.com"), "a***@b.com")
        self.assertEqual(mask_email("plain-text"), "plain-text")

    def test_mask_text_mixed(self):
        text = ("联系人 13812345678，证件 110101199001011234，"
                "邮箱 zhangsan@example.com")
        masked = mask_text(text)
        self.assertIn("138****5678", masked)
        self.assertIn("110***********1234", masked)
        self.assertIn("z***@example.com", masked)
        self.assertNotIn("13812345678", masked)
        self.assertNotIn("110101199001011234", masked)

    def test_mask_text_email_over_phone(self):
        self.assertEqual(mask_text("13812345678@139.com"), "1***@139.com")

    def test_mask_text_empty(self):
        self.assertEqual(mask_text(""), "")
        self.assertEqual(mask_text(None), "")


class LoginPolicyTests(SecurityTestBase):
    def test_default_policy(self):
        policy = self.svc.login_policy()
        self.assertEqual(policy["min_length"], 8)
        self.assertEqual(policy["require_complex"], 1)
        self.assertEqual(policy["lockout_threshold"], 5)
        self.assertEqual(policy["lockout_minutes"], 15)

    def test_set_login_policy_persists(self):
        policy = self.svc.set_login_policy({"min_length": 12,
                                            "lockout_threshold": 3})
        self.assertEqual(policy["min_length"], 12)
        self.assertEqual(policy["lockout_threshold"], 3)
        self.assertEqual(policy["require_complex"], 1)
        self.assertEqual(self.svc.login_policy()["min_length"], 12)

    def test_set_login_policy_clamps(self):
        policy = self.svc.set_login_policy({"min_length": 999})
        self.assertEqual(policy["min_length"], 64)

    def test_check_password_short_fails(self):
        ok, msg = self.svc.check_password_policy("Ab1")
        self.assertFalse(ok)
        self.assertIn("长度", msg)

    def test_check_password_numeric_only_fails(self):
        ok, msg = self.svc.check_password_policy("12345678")
        self.assertFalse(ok)
        self.assertIn("字母", msg)

    def test_check_password_alpha_only_fails(self):
        ok, _ = self.svc.check_password_policy("abcdefgh")
        self.assertFalse(ok)

    def test_check_password_valid(self):
        ok, msg = self.svc.check_password_policy("Admin@123")
        self.assertTrue(ok)
        self.assertIn("符合", msg)


class LockoutTests(SecurityTestBase):
    def test_record_attempt_and_list(self):
        self.svc.record_attempt("bob", "10.0.0.1", False)
        self.svc.record_attempt("bob", "10.0.0.1", True)
        result = self.svc.login_attempts_list()
        self.assertEqual(len(result["attempts"]), 2)
        self.assertEqual(result["failed_by_user"], {"bob": 1})
        self.assertEqual(result["attempts"][0]["ip"], "10.0.0.1")

    def test_is_locked_after_threshold(self):
        for _ in range(4):
            self.svc.record_attempt("bob", "10.0.0.1", False)
        self.assertFalse(self.svc.is_locked("bob"))
        self.svc.record_attempt("bob", "10.0.0.1", False)
        self.assertTrue(self.svc.is_locked("bob"))

    def test_success_resets_streak(self):
        for _ in range(5):
            self.svc.record_attempt("bob", "10.0.0.1", False)
        self.assertTrue(self.svc.is_locked("bob"))
        self.svc.record_attempt("bob", "10.0.0.1", True)
        self.assertFalse(self.svc.is_locked("bob"))

    def test_lock_expires_after_window(self):
        for _ in range(5):
            self.svc.record_attempt("bob", "10.0.0.1", False)
        self.assertTrue(self.svc.is_locked("bob"))
        self.clock.advance(16 * 60)
        self.assertFalse(self.svc.is_locked("bob"))

    def test_other_user_not_locked(self):
        for _ in range(5):
            self.svc.record_attempt("bob", "10.0.0.1", False)
        self.assertFalse(self.svc.is_locked("alice"))

    def test_threshold_zero_disables_lockout(self):
        self.svc.set_login_policy({"lockout_threshold": 0})
        for _ in range(10):
            self.svc.record_attempt("bob", "10.0.0.1", False)
        self.assertFalse(self.svc.is_locked("bob"))

    def test_threshold_three_locks_earlier(self):
        self.svc.set_login_policy({"lockout_threshold": 3})
        for _ in range(3):
            self.svc.record_attempt("bob", "10.0.0.1", False)
        self.assertTrue(self.svc.is_locked("bob"))


class ChecklistTests(SecurityTestBase):
    def test_checklist_structure_12_items(self):
        result = self.svc.checklist(TENANT)
        self.assertEqual(result["total"], 12)
        self.assertEqual(len(result["items"]), 12)
        ids = [item["id"] for item in result["items"]]
        self.assertEqual(len(set(ids)), 12)
        self.assertIn("sec-pwd-len", ids)
        self.assertIn("sec-rbac", ids)
        self.assertIn("sec-https", ids)
        for item in result["items"]:
            for field in ("id", "domain", "title", "required",
                          "current", "status", "hint"):
                self.assertIn(field, item)
            self.assertIn(item["status"], ("pass", "warn", "fail"))
        self.assertEqual(result["score"],
                         int(result["passed"] * 100 / result["total"]))

    def test_default_pwd_fails_by_default(self):
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-default-pwd")
        self.assertEqual(item["status"], "fail")
        self.assertIn("初始口令", item["hint"])

    def test_pwd_len_fails_when_lowered(self):
        self.svc.set_login_policy({"min_length": 6})
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-pwd-len")
        self.assertEqual(item["status"], "fail")

    def test_rbac_warns_without_iam(self):
        self.platform.iam = None
        self.svc.iam = None
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-rbac")
        self.assertEqual(item["status"], "warn")

    def test_rbac_passes_with_two_roles(self):
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-rbac")
        self.assertEqual(item["status"], "pass")

    def test_audit_log_pass_with_records(self):
        self.repo.add_audit("root", "login", tenant=TENANT)
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-audit-log")
        self.assertEqual(item["status"], "pass")

    def test_login_log_pass_with_attempts(self):
        self.svc.record_attempt("bob", "10.0.0.1", True)
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-login-log")
        self.assertEqual(item["status"], "pass")

    def test_rate_limit_pass_with_ingest_channels(self):
        self.platform.ingest = FakeIngest(2)
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-rate-limit")
        self.assertEqual(item["status"], "pass")

    def test_rate_limit_warns_without_ingest(self):
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-rate-limit")
        self.assertEqual(item["status"], "warn")

    def test_https_warn_by_default_and_pass_when_set(self):
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-https")
        self.assertEqual(item["status"], "warn")
        self.repo.set_config("security", "security.https", "1",
                             desc="HTTPS 传输加密标记")
        result = self.svc.checklist(TENANT)
        item = next(i for i in result["items"] if i["id"] == "sec-https")
        self.assertEqual(item["status"], "pass")

    def test_fixes_raise_score(self):
        before = self.svc.checklist(TENANT)
        self.repo.set_config("security", "security.default_pwd_changed", "1",
                             desc="初始口令已修改")
        self.svc.set_mask_config(True)
        after = self.svc.checklist(TENANT)
        self.assertGreaterEqual(after["passed"], before["passed"] + 2)
        self.assertGreaterEqual(after["score"], before["score"] + 15)


class NoteTests(SecurityTestBase):
    def test_add_note_and_notes(self):
        record = self.svc.add_note(TENANT, "sec-https", "已配置 Nginx TLS",
                                   actor="root")
        self.assertEqual(record["item_id"], "sec-https")
        self.assertEqual(record["actor"], "root")
        notes = self.svc.notes(TENANT)
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["note"], "已配置 Nginx TLS")

    def test_notes_scoped_by_tenant(self):
        self.svc.add_note(TENANT, "sec-mask", "开启脱敏")
        self.svc.add_note("other", "sec-mask", "另一租户")
        self.assertEqual(len(self.svc.notes(TENANT)), 1)
        self.assertEqual(len(self.svc.notes("other")), 1)


class MaskConfigTests(SecurityTestBase):
    def test_mask_config_defaults_off(self):
        self.assertFalse(self.svc.mask_config()["enabled"])

    def test_set_mask_config_toggles(self):
        result = self.svc.set_mask_config(True)
        self.assertTrue(result["enabled"])
        self.assertTrue(self.svc.mask_config()["enabled"])
        result = self.svc.set_mask_config(False)
        self.assertFalse(result["enabled"])
        self.assertFalse(self.svc.mask_config()["enabled"])


class ApiRouteTests(SecurityTestBase):
    def test_api_get_mask_config_and_text(self):
        code, body = self.svc.api_get(TENANT, "mask-config")
        self.assertEqual(code, 200)
        self.assertIn("enabled", body)
        code, body = self.svc.api_get(
            TENANT, "mask-text", {"text": "手机 13812345678"})
        self.assertEqual(code, 200)
        self.assertIn("138****5678", body["masked"])

    def test_api_get_login_policy_and_attempts(self):
        code, body = self.svc.api_get(TENANT, "login-policy")
        self.assertEqual(code, 200)
        self.assertEqual(body["min_length"], 8)
        self.svc.record_attempt("bob", "10.0.0.1", False)
        code, body = self.svc.api_get(TENANT, "login-attempts", {"days": 7})
        self.assertEqual(code, 200)
        self.assertEqual(len(body["attempts"]), 1)
        self.assertEqual(body["failed_by_user"], {"bob": 1})

    def test_api_get_checklist(self):
        code, body = self.svc.api_get(TENANT, "checklist")
        self.assertEqual(code, 200)
        self.assertEqual(body["total"], 12)
        self.assertIn("score", body)

    def test_api_get_unknown_404(self):
        code, _ = self.svc.api_get(TENANT, "nope")
        self.assertEqual(code, 404)

    def test_api_post_mask_config(self):
        code, body = self.svc.api_post(TENANT, "root", "mask-config",
                                       {"enabled": True})
        self.assertEqual(code, 200)
        self.assertTrue(body["enabled"])
        self.assertTrue(self.svc.mask_config()["enabled"])

    def test_api_post_login_policy(self):
        code, body = self.svc.api_post(TENANT, "root", "login-policy",
                                       {"min_length": 10})
        self.assertEqual(code, 200)
        self.assertEqual(body["min_length"], 10)

    def test_api_post_checklist_note(self):
        code, body = self.svc.api_post(
            TENANT, "root", "checklist/note",
            {"item_id": "sec-https", "note": "整改中"})
        self.assertEqual(code, 200)
        notes = self.svc.notes(TENANT)
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["actor"], "root")

    def test_api_post_checklist_note_requires_fields(self):
        code, _ = self.svc.api_post(TENANT, "root", "checklist/note",
                                    {"item_id": "sec-https"})
        self.assertEqual(code, 400)

    def test_api_post_unknown_404(self):
        code, _ = self.svc.api_post(TENANT, "root", "nope", {})
        self.assertEqual(code, 404)

    def test_api_routes_with_prefix(self):
        code, body = self.svc.api_get(TENANT, "api/ext/security/checklist")
        self.assertEqual(code, 200)
        self.assertEqual(body["total"], 12)


if __name__ == "__main__":
    unittest.main()
