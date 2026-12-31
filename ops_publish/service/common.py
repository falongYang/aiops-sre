# -*- coding: utf-8 -*-
"""R7 统一工具层：时间戳 / JSON / 数值夹取的单一实现。

收敛 itsm / sre_ext / assurance 各自为政的 _now/_fmt/_j/_js 本地实现
（别名法最小 diff，调用点不动）；ext_core.py 的 _now/_fmt/_jload 为
最完整参考基准。本模块不依赖任何其他 service 模块，避免循环导入。
"""
import json
import time


def now_ts():
    """当前 Unix 时间戳（秒，float）—— time.time() 单一来源。"""
    return time.time()


def fmt_ts(v):
    """格式化为 ``YYYY-MM-DD HH:MM:SS``。

    边界行为：
    - None / 空串 → ""；
    - str → 视为已格式化文本，原样透传；
    - datetime（含子类）→ strftime（兼容 itsm._fmt 的 datetime 入参）；
    - int / float → 按本地时区格式化；
    - 溢出 / 非法数值 → 回退 str(v)，绝不抛异常。
    """
    if v is None or v == "":
        return ""
    if isinstance(v, str):
        return v
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(v)))
    except (TypeError, ValueError, OSError, OverflowError):
        return str(v)


def jload(s, default=None):
    """JSON 解析容错。

    边界行为：
    - dict / list → 原样返回；
    - str → json.loads，失败回落 default（default 未传时归一为 {}）；
    - None → 同样回落 default（default 未传时归一为 {}）；
    - 其余类型（int / float / bool 等）原样返回。
    """
    if isinstance(s, (dict, list)):
        return s
    if isinstance(s, str):
        try:
            return json.loads(s)
        except (ValueError, TypeError):
            return {} if default is None else default
    if s is None:
        return {} if default is None else default
    return s


def jdumps(v, ensure_ascii=False, default=str):
    """json.dumps 统一封装：中文直出 + default=str 兜底不可序列化对象。"""
    return json.dumps(v, ensure_ascii=ensure_ascii, default=default)


def clamp(v, lo, hi, default):
    """数值夹取到 [lo, hi]。

    边界行为：非数（含 None / NaN）→ default；否则 min(max(v, lo), hi)。
    """
    try:
        n = float(v)
    except (TypeError, ValueError):
        return default
    if n != n:  # NaN 不参与夹取
        return default
    return max(lo, min(hi, n))
