"""
数据治理层 · 元数据/血缘采集桩 (lineage.py)
============================================

角色: E006 测试/治理专家 ｜ WP-05
对应: 《详细设计》7.2 元数据与血缘 (接入即自动采集 + 解析 SQL/DAG 生成字段级血缘)

能力(占位):
  - SQL 解析桩: 从 `INSERT ... SELECT ...` 推断 下游字段 <- 上游字段 的字段级血缘。
  - DAG 解析桩: 从任务依赖推断 表级/字段级 上下游 (占位, 演示结构)。
  - 影响/血缘追溯: 给定一个节点, 向上游(血统)与下游(影响)遍历。

说明: 真实环境应接入 SQL 解析器(如 sqlglot)与调度元数据；本桩用正则/
      简易解析演示字段级血缘的生成逻辑，可离线运行。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from models import LineageEdge, LineageType


class LineageCollector:
    """血缘采集器: 收集字段级/表级血缘边，并提供追溯查询。"""

    def __init__(self) -> None:
        self.edges: list[LineageEdge] = []

    def add(self, frm: str, to: str, ltype: LineageType = LineageType.FIELD) -> None:
        self.edges.append(LineageEdge(
            node_from=frm, node_to=to, type=ltype,
            generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        ))

    # -- SQL 解析桩 -------------------------------------------------------

    def parse_sql(self, sql: str) -> list[LineageEdge]:
        """
        极简 SQL 解析桩: 识别 `INSERT INTO <target> (c1,c2) SELECT <expr> FROM <src>`。
        为演示字段级血缘: 假设 SELECT 列表字段与 INSERT 列按顺序一一对应，
        并保留源表.列 形式(若源为 t.col)。生产应改用 sqlglot 做精确 AST 解析。
        """
        sql_one = re.sub(r"\s+", " ", sql.strip(), flags=re.S)
        m = re.match(
            r"insert\s+into\s+([\w.]+)\s*\(([^)]+)\)\s*select\s+(.+?)\s+from\s+([\w.]+)",
            sql_one, re.I,
        )
        if not m:
            return []
        target = m.group(1)
        target_cols = [c.strip() for c in m.group(2).split(",")]
        select_items = [s.strip() for s in m.group(3).split(",")]
        src = m.group(4)

        new_edges: list[LineageEdge] = []
        for tcol, sitem in zip(target_cols, select_items):
            # 若源项是 t.col 形式，直接用; 否则视为对 src 表的同名列
            src_node = sitem if "." in sitem and " " not in sitem else f"{src}.{tcol}"
            frm = src_node if src_node != sitem else f"{src}.{tcol}"
            if src_node != sitem:  # 源明确写了表.列
                frm = src_node
            else:
                frm = f"{src}.{tcol}"
            edge = LineageEdge(
                node_from=frm, node_to=f"{target}.{tcol}",
                type=LineageType.FIELD,
                generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            self.edges.append(edge)
            new_edges.append(edge)
        return new_edges

    # -- DAG 解析桩 -------------------------------------------------------

    def parse_dag(self, dag: dict) -> list[LineageEdge]:
        """
        DAG 解析桩: dag = {"tasks": {task_id: {"upstream": [...]}}。
        每个 task 视为一张表(或作业产出)，与上游产出表建立表级血缘。
        """
        new_edges: list[LineageEdge] = []
        for tid, spec in dag.get("tasks", {}).items():
            for up in spec.get("upstream", []):
                edge = LineageEdge(
                    node_from=up, node_to=tid, type=LineageType.TABLE,
                    generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                )
                self.edges.append(edge)
                new_edges.append(edge)
        return new_edges

    # -- 追溯 -------------------------------------------------------------

    @staticmethod
    def _match(edge_node: str, query: str) -> bool:
        """节点匹配: 精确相等，或 query 为表级前缀(如 t)匹配其字段(t.c)。"""
        if edge_node == query:
            return True
        return edge_node.startswith(query + ".")

    def upstream(self, node: str) -> list[str]:
        """血统: 给定节点(表或字段)，返回其所有上游节点(递归)。"""
        out, seen = [], set()

        def walk(n: str):
            for e in self.edges:
                if self._match(e.node_to, n) and e.node_from not in seen:
                    seen.add(e.node_from)
                    out.append(e.node_from)
                    walk(e.node_from)
        walk(node)
        return out

    def downstream(self, node: str) -> list[str]:
        """影响: 给定节点(表或字段)，返回其所有下游节点(递归)。"""
        out, seen = [], set()

        def walk(n: str):
            for e in self.edges:
                if self._match(e.node_from, n) and e.node_to not in seen:
                    seen.add(e.node_to)
                    out.append(e.node_to)
                    walk(e.node_to)
        walk(node)
        return out
