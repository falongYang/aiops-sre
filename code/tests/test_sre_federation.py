"""阶段37 — 多集群/区域联邦视图单元验收。

固定时钟 + 临时 SQLite；联邦成员与资产来自显式注册（不臆造）；
聚合只读、确定性、跨租户隔离；不可见资产过滤且只记数量不泄漏存在；
重复节点按 (tenant, asset_id) 去重，指纹不同标 conflict 不合并；
成员不可达/无权限 → partial/unknown 且 impact_conclusion=None。
"""
import json
import tempfile
import unittest

from service import sre_federation as fed
from service.db import Repo
from service.ext import PlatformService
from service.iam import IAM
from service.sre_pilot import Pilot

NOW = 1_760_000_000.0
READ_PERM = "sre:health:read"
WRITE_PERM = "sre_source:configure"


class FederationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Repo("sqlite:///" + self.directory.name + "/federation.db")
        self.addCleanup(self.repo.conn.close)
        self.platform = PlatformService(self.repo, None)
        self.iam = IAM(self.repo)
        self.platform.iam = self.iam
        self.pilot = Pilot(self.platform, clock=lambda: NOW,
                           sender=lambda payload: "accepted")
        self.platform.sre_pilot = self.pilot
        self.svc = fed.FederationService(self.pilot, platform=self.platform,
                                         clock=lambda: NOW)

    def call(self, action, tenant="hq", user="admin", method="POST", **payload):
        return self.svc.handle(method, action, tenant, user, payload, NOW)

    def asset(self, asset_id, name=None, fingerprint=None, permission=READ_PERM,
              source_tenant=None):
        return {"asset_id": asset_id, "name": name or asset_id,
                "fingerprint": fingerprint or ("fp-" + asset_id),
                "required_permission": permission,
                **({"source_tenant": source_tenant} if source_tenant else {})}

    def member(self, member_id, source_tenant="prov-a", region="cn-north",
               reachable=True, permissions=None, visible_tenants=None, assets=None,
               **extra):
        return {"member_id": member_id, "source_tenant": source_tenant,
                "region": region, "reachable": reachable,
                "granted_permissions": permissions if permissions is not None else [READ_PERM],
                "visible_tenants": visible_tenants if visible_tenants is not None else ["hq"],
                "assets": assets if assets is not None else []}

    def register(self, federation_id="fed-1", name="跨区域联邦", members=None,
                 request_id=None, tenant="hq", user="admin"):
        payload = {"federation_id": federation_id, "name": name,
                   "members": members if members is not None else [
                       self.member("m-a", assets=[self.asset("svc-checkout")])]}
        if request_id is not None:
            payload["request_id"] = request_id
        return self.call("federation_register", tenant=tenant, user=user, **payload)

    def audit_rows(self):
        return self.repo._q("SELECT username,action,detail,tenant,module,target FROM audit")

    # ---------- 注册与目录 ----------
    def test_register_and_member_catalog_only_exposes_authorized_assets(self):
        members = [self.member("m-a", assets=[
            self.asset("svc-checkout", "checkout", "fp-1"),
            self.asset("svc-pay", "pay", "fp-2", permission=WRITE_PERM),
        ])]
        registered = self.register(members=members)
        self.assertEqual(registered["status"], "ok")
        self.assertEqual(registered["member_count"], 1)
        self.assertEqual(registered["actor"], "admin")

        catalog = self.call("federation_members", method="GET", federation_id="fed-1")
        self.assertEqual(catalog["status"], "ok")
        self.assertEqual(catalog["filtered_count"], 1)
        self.assertEqual(len(catalog["members"]), 1)
        member = catalog["members"][0]
        self.assertEqual(member["member_id"], "m-a")
        self.assertEqual([a["asset_id"] for a in member["assets"]], ["svc-checkout"])
        # 不可见资产的名字/指纹不得出现在任何返回字段中。
        self.assertNotIn("svc-pay", json.dumps(catalog, ensure_ascii=False))
        self.assertNotIn("fp-2", json.dumps(catalog, ensure_ascii=False))

    def test_view_dedup_conflict_not_merged(self):
        members = [
            self.member("m-a", assets=[self.asset("svc-checkout", "checkout", "fp-1")]),
            self.member("m-b", assets=[self.asset("svc-checkout", "checkout", "fp-2")]),
        ]
        self.register(members=members)
        view = self.call("federation_view", method="GET", federation_id="fed-1")
        self.assertEqual(view["status"], "ok")
        self.assertEqual(view["asset_count"], 1)
        item = view["assets"][0]
        self.assertEqual(item["asset_id"], "svc-checkout")
        self.assertEqual(item["status"], "conflict")
        self.assertEqual(len(item["occurrences"]), 2)
        self.assertEqual([o["fingerprint"] for o in item["occurrences"]], ["fp-1", "fp-2"])
        self.assertEqual(view["conflict_count"], 1)
        # 冲突节点并列保留，不得静默合并为单一指纹。
        self.assertNotEqual(item["occurrences"][0]["fingerprint"],
                            item["occurrences"][1]["fingerprint"])

    def test_view_same_fingerprint_dedup_ok(self):
        members = [
            self.member("m-a", assets=[self.asset("svc-checkout", "checkout", "fp-1")]),
            self.member("m-b", assets=[self.asset("svc-checkout", "checkout", "fp-1")]),
        ]
        self.register(members=members)
        view = self.call("federation_view", method="GET", federation_id="fed-1")
        self.assertEqual(view["asset_count"], 1)
        self.assertEqual(view["assets"][0]["status"], "ok")
        self.assertEqual(len(view["assets"][0]["occurrences"]), 2)
        self.assertEqual(view["conflict_count"], 0)

    def test_view_unreachable_member_is_partial_without_impact_conclusion(self):
        members = [
            self.member("m-a", assets=[self.asset("svc-checkout")]),
            self.member("m-b", reachable=False, assets=[self.asset("svc-pay")]),
        ]
        self.register(members=members)
        view = self.call("federation_view", method="GET", federation_id="fed-1")
        self.assertEqual(view["overall_status"], "partial")
        self.assertIsNone(view["impact_conclusion"])
        self.assertEqual(len(view["unreachable_members"]), 1)
        self.assertEqual(view["unreachable_members"][0]["member_id"], "m-b")
        self.assertEqual(view["asset_count"], 1)
        # 不可达成员资产不得出现在聚合里。
        self.assertNotIn("svc-pay", json.dumps(view, ensure_ascii=False))

    def test_view_no_reachable_member_is_unknown(self):
        members = [self.member("m-a", reachable=False, assets=[self.asset("svc-pay")])]
        self.register(members=members)
        view = self.call("federation_view", method="GET", federation_id="fed-1")
        self.assertEqual(view["overall_status"], "unknown")
        self.assertIsNone(view["impact_conclusion"])
        self.assertEqual(view["asset_count"], 0)
        self.assertNotIn("svc-pay", json.dumps(view, ensure_ascii=False))

    def test_view_unknown_federation_never_fabricates(self):
        view = self.call("federation_view", method="GET", federation_id="fed-missing")
        self.assertEqual(view["overall_status"], "unknown")
        self.assertIsNone(view["impact_conclusion"])
        self.assertEqual(view["assets"], [])
        self.assertEqual(view["asset_count"], 0)
        catalog = self.call("federation_members", method="GET", federation_id="fed-missing")
        self.assertEqual(catalog["members"], [])
        self.assertEqual(catalog["filtered_count"], 0)

    def test_visible_tenants_and_granted_permissions_are_enforced(self):
        members = [
            self.member("m-a", visible_tenants=["prov-a"],
                        assets=[self.asset("svc-hidden")]),
            self.member("m-b", permissions=[WRITE_PERM],
                        assets=[self.asset("svc-restricted", permission=WRITE_PERM)]),
        ]
        self.register(members=members)
        # viewer 有 sre:* 但不匹配 sre_source:configure；两项资产均不可见。
        view = self.call("federation_view", method="GET", user="viewer_wang",
                         federation_id="fed-1")
        self.assertEqual(view["filtered_count"], 2)
        self.assertEqual(view["asset_count"], 0)
        self.assertEqual(view["overall_status"], "unknown")
        # admin 有 '*'，但仍受 visible_tenants 约束，只能看到 m-b 的资产。
        admin_view = self.call("federation_view", method="GET", federation_id="fed-1")
        self.assertEqual(admin_view["filtered_count"], 1)
        self.assertEqual([a["asset_id"] for a in admin_view["assets"]], ["svc-restricted"])

    # ---------- 撤销与审计 ----------
    def test_register_audit_detail_is_json_string_and_replay_idempotent(self):
        self.register(request_id="req-1")
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action"], "federation_registered")
        self.assertEqual(rows[0]["tenant"], "hq")
        self.assertIsInstance(rows[0]["detail"], str)
        self.assertEqual(json.loads(rows[0]["detail"])["federation_id"], "fed-1")
        replay = self.register(request_id="req-1")
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(self.audit_rows()), 1)

    def test_revoke_member_and_federation_are_audited(self):
        members = [self.member("m-a", assets=[self.asset("svc-a")]),
                   self.member("m-b", assets=[self.asset("svc-b")])]
        self.register(members=members)
        before = len(self.audit_rows())
        revoked = self.call("federation_revoke", federation_id="fed-1", member_id="m-a")
        self.assertEqual(revoked["status"], "ok")
        rows = self.audit_rows()
        self.assertEqual(len(rows), before + 1)
        self.assertEqual(rows[-1]["action"], "federation_member_revoked")
        self.assertIsInstance(rows[-1]["detail"], str)
        catalog = self.call("federation_members", method="GET", federation_id="fed-1")
        self.assertEqual([m["member_id"] for m in catalog["members"]], ["m-b"])
        replay = self.call("federation_revoke", federation_id="fed-1", member_id="m-a")
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(self.audit_rows()), before + 1)

        whole = self.call("federation_revoke", federation_id="fed-1")
        self.assertEqual(whole["status"], "ok")
        catalog = self.call("federation_members", method="GET", federation_id="fed-1")
        self.assertEqual(catalog["members"], [])

    # ---------- 权限、身份与租户边界 ----------
    def test_permissions_and_failed_closed_iam(self):
        with self.assertRaises(fed.FederationError) as ctx:
            self.call("federation_register", user="viewer_wang")
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.assertEqual(ctx.exception.status, 403)
        with self.assertRaises(fed.FederationError) as ctx:
            # 写动作用 GET 必须被拒；读动作的 GET 是合法的（见其他用例）。
            self.call("federation_register", method="GET", federation_id="fed-1")
        self.assertEqual(ctx.exception.code, "invalid_method")
        with self.assertRaises(fed.FederationError) as ctx:
            self.call("unknown_action")
        self.assertEqual(ctx.exception.code, "unknown_action")
        self.assertEqual(ctx.exception.status, 404)
        self.platform.iam = None
        with self.assertRaises(fed.FederationError) as ctx:
            self.call("federation_view", method="GET", federation_id="fed-1")
        self.assertEqual(ctx.exception.code, "permission_denied")
        self.assertEqual(ctx.exception.status, 403)

    def test_payload_identity_and_tenant_are_not_trusted(self):
        registered = self.call(
            "federation_register", tenant="hq", user="admin",
            federation_id="fed-1", name="联邦", members=[
                self.member("m-a", assets=[self.asset("svc-a")])],
            user_override="viewer_wang", tenant_override="prov-a")
        self.assertEqual(registered["actor"], "admin")
        self.assertEqual(registered["tenant"], "hq")
        # 会话租户 prov-a 看不到 hq 联邦，且不泄漏资产。
        other = self.call("federation_view", method="GET", tenant="prov-a",
                          user="admin", federation_id="fed-1")
        self.assertEqual(other["overall_status"], "unknown")
        self.assertEqual(other["asset_count"], 0)
        self.assertNotIn("svc-a", json.dumps(other, ensure_ascii=False))

    def test_view_is_deterministic_and_read_only(self):
        self.register(members=[self.member("m-b", assets=[self.asset("svc-b")]),
                               self.member("m-a", assets=[self.asset("svc-a")])])
        before = self.repo._q("SELECT * FROM ext_entities ORDER BY id")
        first = self.call("federation_view", method="GET", federation_id="fed-1")
        second = self.call("federation_view", method="GET", federation_id="fed-1")
        after = self.repo._q("SELECT * FROM ext_entities ORDER BY id")
        self.assertEqual(before, after)
        self.assertEqual(first["assets"], second["assets"])
        self.assertEqual([a["asset_id"] for a in first["assets"]], ["svc-a", "svc-b"])


if __name__ == "__main__":
    unittest.main()
