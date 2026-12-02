# -*- coding: utf-8 -*-
"""大屏 3D 数据服务：基于真实库（告警事件 / 指标样本 / CMDB）产出可直接驱动
ECharts-GL（bar3D / scatter3D / lines3D / geo3D）的数据集。

设计要点：
- 全部走 self.repo._q(...) 真实查询，按 tenant 隔离；
- 任一接口异常均 try/except 返回降级（空）数据集，保证大屏不白屏；
- 仅新增只读查询，不写入任何业务表；
- 支持按 系统 / 部门 / 级别 / 指标 过滤，便于在大屏设计器里做下钻与联动；
- 指标散点会尝试关联 CMDB 配置项名称；
- 全国飞线坐标为平台内置地理拓扑（数据中心辐射各省节点），与 bizops-ops-bigscreen 一致。
"""
import time


# 告警级别归一化顺序（柱状/立方体 Y 轴顺序固定）
LEVEL_ORDER = ["严重", "警告", "提示"]

# 全国节点（经度, 纬度, 流量权重）；北京为数据中心枢纽
HUB = [116.40, 39.90]
PROV = [
    ["北京", 116.40, 39.90, 280], ["上海", 121.47, 31.23, 260], ["广州", 113.26, 23.13, 240],
    ["深圳", 114.06, 22.55, 230], ["成都", 104.06, 30.67, 190], ["重庆", 106.55, 29.56, 180],
    ["武汉", 114.31, 30.52, 170], ["西安", 108.95, 34.27, 160], ["杭州", 120.15, 30.27, 210],
    ["南京", 118.78, 32.04, 150], ["沈阳", 123.43, 41.80, 120], ["哈尔滨", 126.53, 45.80, 110],
    ["郑州", 113.65, 34.76, 165], ["济南", 117.00, 36.65, 140], ["长沙", 112.94, 28.23, 155],
    ["福州", 119.30, 26.08, 130], ["昆明", 102.71, 25.04, 100], ["兰州", 103.73, 36.03, 90],
    ["乌鲁木齐", 87.62, 43.82, 80], ["拉萨", 91.11, 29.97, 60], ["海口", 110.35, 20.02, 95],
    ["贵阳", 106.71, 26.65, 105], ["南宁", 108.33, 22.84, 115], ["太原", 112.53, 37.87, 125],
    ["石家庄", 114.48, 38.03, 135], ["呼和浩特", 111.65, 40.82, 85], ["长春", 125.35, 43.88, 115],
    ["合肥", 117.27, 31.86, 145], ["南昌", 115.89, 28.68, 120], ["青岛", 120.33, 36.07, 150],
]


def _hours(hours, default=24):
    try:
        h = int(hours)
    except (TypeError, ValueError):
        h = default
    return h or default


class Screen3DMixin(object):
    """3D 大屏数据集能力层，注入 PlatformService。所有方法返回 JSON 友好的 dict。"""

    # ---------------- 三维告警热力：系统 × 时段 ----------------
    def screen3d_alert_heat(self, tenant, hours=24, system=None, dept=None, top=15):
        hours = _hours(hours)
        top = _hours(top, 15) if top else 15
        try:
            since = time.time() - hours * 3600
            where = "tenant=? AND ts>=?"
            params = [tenant, since]
            if system:
                where += " AND system=?"
                params.append(system)
            if dept:
                where += " AND dept=?"
                params.append(dept)
            rows = self.repo._q(
                "SELECT system, ts FROM ext_alert_events WHERE " + where, params)
            per_sys = {}
            for r in rows:
                sys = r.get("system") or "未知"
                ts = r.get("ts") or since
                h = int((ts // 3600) % 24)
                bucket = per_sys.setdefault(sys, [0] * 24)
                bucket[h] += 1
            # 未指定单系统时，仅保留告警量 Top N 的系统，避免 3D 柱状过多
            if not system and top and top > 0:
                totals = sorted(per_sys.items(), key=lambda kv: -sum(kv[1]))
                keep = set(t for t, _ in totals[:top])
                per_sys = {k: v for k, v in per_sys.items() if k in keep}
            systems = sorted(per_sys.keys())
            data = []
            for si, sys in enumerate(systems):
                for h in range(24):
                    c = per_sys[sys][h]
                    if c > 0:
                        data.append([si, h, c])
            return {
                "ok": True, "type": "alert_heat",
                "systems": systems,
                "hours": ["%02d:00" % h for h in range(24)],
                "max": max([d[2] for d in data] + [1]),
                "data": data,
            }
        except Exception as e:
            return {"ok": False, "type": "alert_heat",
                    "systems": [], "hours": ["%02d:00" % h for h in range(24)],
                    "max": 1, "data": [], "note": str(e)}

    # ---------------- 告警级别立方体：部门 × 级别 ----------------
    def screen3d_alert_level_cube(self, tenant, hours=24, dept=None, level=None):
        hours = _hours(hours)
        try:
            since = time.time() - hours * 3600
            where = "tenant=? AND ts>=?"
            params = [tenant, since]
            if dept:
                where += " AND dept=?"
                params.append(dept)
            if level:
                where += " AND level=?"
                params.append(level)
            rows = self.repo._q(
                "SELECT dept, level FROM ext_alert_events WHERE " + where, params)
            per_dept = {}
            depts = set()
            for r in rows:
                d = r.get("dept") or "未知"
                l = r.get("level") or "提示"
                if l not in LEVEL_ORDER:
                    l = "提示"
                depts.add(d)
                per_dept.setdefault(d, {k: 0 for k in LEVEL_ORDER})[l] += 1
            depts = sorted(depts)
            data = []
            for di, d in enumerate(depts):
                for li, l in enumerate(LEVEL_ORDER):
                    c = per_dept[d][l]
                    if c > 0:
                        data.append([di, li, c])
            return {
                "ok": True, "type": "alert_level_cube",
                "depts": depts, "levels": LEVEL_ORDER,
                "max": max([d[2] for d in data] + [1]),
                "data": data,
            }
        except Exception as e:
            return {"ok": False, "type": "alert_level_cube",
                    "depts": [], "levels": LEVEL_ORDER,
                    "max": 1, "data": [], "note": str(e)}

    # ---------------- 指标三维散点：对象 均值/峰值/样本数 ----------------
    def screen3d_metric_scatter(self, tenant, hours=24, metric_key=None, top=200):
        hours = _hours(hours)
        top = _hours(top, 200) if top else 200
        try:
            since = time.time() - hours * 3600
            where = "ext_metric_samples.tenant=? AND ext_metric_samples.ts>=?"
            params = [tenant, since]
            if metric_key:
                where += " AND ext_metric_samples.metric_key=?"
                params.append(metric_key)
            # 关联 CMDB 解析配置项名称（object_id 可能对应 code 或 id）
            rows = self.repo._q(
                "SELECT ext_metric_samples.object_id AS oid, "
                "COALESCE(cmdb_cis.name, ext_metric_samples.object_id) AS oname, "
                "ext_metric_samples.value AS v "
                "FROM ext_metric_samples "
                "LEFT JOIN cmdb_cis ON (ext_metric_samples.object_id = cmdb_cis.code "
                "OR ext_metric_samples.object_id = cmdb_cis.id) AND cmdb_cis.tenant=? "
                "WHERE " + where,
                [tenant] + params)
            agg = {}
            for r in rows:
                oid = r.get("oid") or "未知对象"
                name = r.get("oname") or oid
                v = r.get("v") or 0
                a = agg.setdefault(oid, [0.0, 0.0, 0, name])
                a[0] += v
                a[1] = max(a[1], v)
                a[2] += 1
            points = []
            for oid, (s, mx, n, name) in agg.items():
                if n > 0:
                    points.append({
                        "name": name,
                        "value": [round(s / n, 2), round(mx, 2), n],
                    })
            points.sort(key=lambda p: p["value"][2], reverse=True)
            points = points[:top]
            # 列出本租户可用指标，便于设计器做下拉选择
            mks = self.repo._q(
                "SELECT DISTINCT metric_key FROM ext_metric_samples WHERE tenant=?",
                (tenant,))
            metric_keys = [r["metric_key"] for r in mks if r.get("metric_key")]
            return {
                "ok": True, "type": "metric_scatter",
                "max": max([p["value"][2] for p in points] + [1]),
                "points": points,
                "metric_keys": metric_keys,
            }
        except Exception as e:
            return {"ok": False, "type": "metric_scatter",
                    "max": 1, "points": [], "metric_keys": [], "note": str(e)}

    # ---------------- 全国飞线：数据中心辐射各省节点 ----------------
    def screen3d_flyline(self, tenant):
        try:
            nodes = [{"name": p[0], "value": [p[1], p[2], p[3]]} for p in PROV]
            lines = [{"coords": [HUB, [p[1], p[2]]]} for p in PROV]
            return {
                "ok": True, "type": "flyline",
                "hub": HUB, "nodes": nodes, "lines": lines,
                "max": max([p[3] for p in PROV] + [1]),
            }
        except Exception as e:
            return {"ok": False, "type": "flyline",
                    "hub": HUB, "nodes": [], "lines": [], "max": 1, "note": str(e)}

    # ---------------- 一次性聚合：4 类 3D 数据集合并返回 ----------------
    # 大屏查看页每 15s 自动刷新，合并返回可把 4 次请求缩减为 1 次，显著降低后端压力。
    def screen3d_multi(self, tenant, hours=24, system=None, dept=None,
                       level=None, metric_key=None):
        try:
            return {
                "ok": True,
                "alert_heat": self.screen3d_alert_heat(tenant, hours, system, dept),
                "alert_level_cube": self.screen3d_alert_level_cube(tenant, hours, dept, level),
                "metric_scatter": self.screen3d_metric_scatter(tenant, hours, metric_key),
                "flyline": self.screen3d_flyline(tenant),
            }
        except Exception as e:
            return {"ok": False, "error": str(e),
                    "alert_heat": {}, "alert_level_cube": {},
                    "metric_scatter": {}, "flyline": {}}
