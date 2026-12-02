"""
数据治理层 · 资产盘点与分级桩 (asset.py)
=========================================

角色: E006 测试/治理专家 ｜ WP-05
对应: 《详细设计》7.3 资产盘点与分级
      - 资产自动登记与分类标签
      - 分级分类: 公开 / 内部 / 敏感 / 机密
      - Gold 数据集登记为"数据产品"并定责 (product_flag=True)

映射 WP-02 表: data_asset(id, name, layer, classification, owner, product_flag)

说明: 占位实现。生产由 Crawler/集成层接入即登记(对应 7.2 自动发现)，
      分级可由分类规则/人工定责补全。本桩演示登记与分级落地。
"""

from __future__ import annotations

from models import Classification, DataAsset


# 分级 -> 默认脱敏/权限策略 (占位, 供安全中心联动)
CLASSIFICATION_POLICY = {
    Classification.PUBLIC:       {"mask": False, "min_clearance": 0},
    Classification.INTERNAL:     {"mask": False, "min_clearance": 1},
    Classification.SENSITIVE:    {"mask": True,  "min_clearance": 2},
    Classification.CONFIDENTIAL: {"mask": True,  "min_clearance": 3},
}


class AssetRegistry:
    """资产盘点登记簿。"""

    def __init__(self) -> None:
        self.assets: dict[str, DataAsset] = {}

    def register(self, asset: DataAsset) -> None:
        """
        资产登记 (接入即落目录的落点之一)。
        Gold 层资产默认建议登记为数据产品并定责。
        """
        # 自动补全默认分级
        if asset.classification is None:
            asset.classification = Classification.INTERNAL
        self.assets[asset.id] = asset

    def classify(self, asset_id: str, level: Classification, owner: str = "") -> DataAsset:
        """落地分级分类: 设定分级 + 定责。返回更新后的资产。"""
        a = self.assets[asset_id]
        a.classification = level
        if owner:
            a.owner = owner
        if a.layer == "gold":
            a.product_flag = True  # Gold 数据集登记为数据产品
        return a

    def as_data_product(self, asset_id: str, owner: str) -> DataAsset:
        """将某 Gold 资产显式登记为数据产品并定责。"""
        a = self.assets[asset_id]
        a.product_flag = True
        a.owner = owner
        return a

    def by_layer(self, layer: str) -> list[DataAsset]:
        return [a for a in self.assets.values() if a.layer == layer]

    def summary(self) -> dict:
        """资产盘点多维统计(对应实例化: 按分层/分级计数)。"""
        from collections import Counter
        layers = Counter(a.layer for a in self.assets.values())
        classes = Counter(a.classification.value for a in self.assets.values())
        products = sum(1 for a in self.assets.values() if a.product_flag)
        return {
            "total": len(self.assets),
            "by_layer": dict(layers),
            "by_classification": dict(classes),
            "data_products": products,
        }
