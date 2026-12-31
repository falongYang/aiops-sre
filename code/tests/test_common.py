# -*- coding: utf-8 -*-
"""R7 统一工具层 common 单测：fmt_ts / jload / jdumps / clamp 边界行为与别名兼容。"""
import unittest
from datetime import datetime
from time import localtime, strftime

from service import assurance, common, itsm, sre_ext

TS = 1767225600.5  # 2026-01-01 08:00:00（本地时区无关，用于对拍）


class FmtTsTests(unittest.TestCase):
    def test_none_and_empty_to_empty_string(self):
        self.assertEqual(common.fmt_ts(None), "")
        self.assertEqual(common.fmt_ts(""), "")

    def test_float_formats_19_chars(self):
        self.assertEqual(common.fmt_ts(TS),
                         strftime("%Y-%m-%d %H:%M:%S", localtime(TS)))
        self.assertEqual(len(common.fmt_ts(TS)), 19)

    def test_formatted_str_passthrough(self):
        self.assertEqual(common.fmt_ts("2026-01-01 08:00:00"),
                         "2026-01-01 08:00:00")

    def test_datetime_strftime_compat(self):
        dt = datetime(2026, 1, 1, 8, 30, 5)
        self.assertEqual(common.fmt_ts(dt), "2026-01-01 08:30:05")
        self.assertEqual(itsm.ItsmService._fmt(dt), "2026-01-01 08:30:05")

    def test_negative_and_overflow_tolerant(self):
        self.assertEqual(common.fmt_ts(-1),
                         strftime("%Y-%m-%d %H:%M:%S", localtime(-1)))
        self.assertEqual(common.fmt_ts(1e300), str(1e300))  # 溢出回退 str(v)


class JloadTests(unittest.TestCase):
    def test_none_returns_default(self):
        self.assertEqual(common.jload(None), {})
        self.assertEqual(common.jload(None, []), [])

    def test_invalid_json_returns_default(self):
        self.assertEqual(common.jload("{bad", {"x": 1}), {"x": 1})
        self.assertEqual(common.jload(""), {})

    def test_dict_and_list_passthrough(self):
        d, lst = {"a": 1}, [1, 2]
        self.assertIs(common.jload(d), d)
        self.assertIs(common.jload(lst), lst)

    def test_parse_json_string(self):
        self.assertEqual(common.jload('{"a": 1}'), {"a": 1})
        self.assertEqual(common.jload("[1, 2]"), [1, 2])


class JdumpsTests(unittest.TestCase):
    def test_dict_and_chinese_not_escaped(self):
        self.assertEqual(common.jdumps({"a": 1}), '{"a": 1}')
        self.assertEqual(common.jdumps({"名称": "告警"}), '{"名称": "告警"}')

    def test_unserializable_set_fallback_to_str(self):
        self.assertEqual(common.jdumps({"s": {1, 2}}), '{"s": "{1, 2}"}')


class ClampTests(unittest.TestCase):
    def test_clamp_normal_and_bounds(self):
        self.assertEqual(common.clamp(5, 1, 10, -1), 5)
        self.assertEqual(common.clamp(0, 1, 10, -1), 1)
        self.assertEqual(common.clamp(99, 1, 10, -1), 10)

    def test_clamp_non_numeric_returns_default(self):
        self.assertEqual(common.clamp("abc", 1, 10, -1), -1)
        self.assertEqual(common.clamp(None, 1, 10, -1), -1)


class AliasCompatTests(unittest.TestCase):
    """别名兼容：替换后模块级名称与 common 指向同一函数对象。"""

    def test_itsm_aliases(self):
        self.assertIs(itsm._j, common.jload)
        self.assertIs(itsm._js, common.jdumps)
        self.assertIs(itsm.ItsmService._fmt, common.fmt_ts)

    def test_sre_ext_alias(self):
        self.assertIs(sre_ext._json_load, common.jload)

    def test_assurance_aliases(self):
        self.assertIs(assurance._js, common.jdumps)
        self.assertIs(assurance._fmt_ts, common.fmt_ts)
        # assurance._j 保留本地实现：report 解析（default=None）须原样返回 None，
        # 统一版会归一为 {}（外部行为不等价），故不收敛。
        self.assertEqual(assurance._j('{"a": 1}', {}), {"a": 1})
        self.assertIsNone(assurance._j(None, None))


if __name__ == "__main__":
    unittest.main()
