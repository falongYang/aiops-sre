# 数据治理层骨架（WP-05 / 角色 E006，协同 E004）

> 依据《数据平台概要设计》《数据平台详细设计 v1.0》第 7 节「数据治理层」。
> 本目录为**桩实现（stub）**：仅用 Python 标准库，可离线运行与演示，不依赖任何
> 外部存储/计算引擎。生产环境由 E010/E004 在 `code/storage`（Iceberg）与计算引擎
> （Spark/Trino/Flink）中落地，数据结构与本文 dataclass 一一对应。

## 1. 交付内容

| 文件 | 对应《详细设计》7.x | 说明 |
|---|---|---|
| `models.py` | 9.3 数据模型 | 共享结构，显式映射 WP-02 的 `quality_rule` / `data_asset` / `lineage` 表 |
| `quality_engine.py` | 7.1 数据质量 | 五类规则引擎 + 五维健康分 + 质量门禁 |
| `lineage.py` | 7.2 元数据与血缘 | SQL/DAG 解析生成字段级血缘 + 上下游追溯 |
| `security_center.py` | 7.4 安全中心 | RBAC/ABAC + 字段级脱敏 + 审计日志 |
| `asset.py` | 7.3 资产盘点与分级 | 资产登记、四级分类、Gold 数据产品定责 |
| `demo.py` | — | 示例数据演示一次质量校验 + 门禁判断 |

## 2. 质量门禁如何阻断 Gold 发布

流程（见 `quality_engine.quality_gate`）：

1. Silver→Gold 产出后，治理层对该 Gold 数据集执行绑定的质量规则（非空 / 值域 /
   唯一 / 行数波动 / 及时性）。
2. 每条规则按 `threshold`（通过率下限）判定是否违例；规则的 `action` 分两级：
   - `block_publish`：**阻断级**，违例即触发门禁失败；
   - `warn`：仅告警，不阻断。
3. 任一 `block_publish` 规则违例 → `GateDecision.passed=False` → **阻断该 Gold 数据集
   发布**，即不得进入数据服务层（API 网关 / 大屏 / 告警推送）。
4. 门禁通过后，Gold 数据集才可登记为「数据产品」并对外服务。

> 演示（`demo.py` 用例1）：脏数据命中 R1/R2/R3/R5 四条 `block_publish` 规则，
> 门禁 `passed=False` → 输出「阻断 ✋」；用例2 干净数据全部通过 → 「允许 ✅」。

## 3. 资产分级如何落地

- 资产在**接入即落目录**（Crawler 式，对应 7.2）时由 `asset.py` 自动登记为
  `DataAsset`（映射 WP-02 `data_asset` 表）。
- 分级分类四级：`public` / `internal` / `sensitive` / `confidential`，由分类规则 +
  人工定责（`classify()`）落地；分级联动安全策略（见 `CLASSIFICATION_POLICY`：
  敏感/机密强制脱敏、需更高 clearance）。
- **Gold 数据集默认登记为「数据产品」并定责**（`product_flag=True`、`owner` 必填），
  满足「产出即注册资产、定责」的设计原则。
- `summary()` 输出按分层 / 分级 / 数据产品数的盘点统计，支撑部门级对接进度视图。

## 4. 与 WP-02 中 `quality_rule` / `data_asset` 表的关系

WP-02（《数据平台工作任务分解与派工单》中由 E010 负责的「湖仓存储与数据模型」）
定义了三张核心表，本骨架的模型**字段级对齐**，可直接落库：

| WP-02 表 | 本骨架对应类 | 字段映射 |
|---|---|---|
| `quality_rule(id, dataset, type, expr, threshold, action)` | `QualityRule` | 1:1（`to_wp02_row()` 导出） |
| `data_asset(id, name, layer, classification, owner, product_flag)` | `DataAsset` | 1:1（`to_wp02_row()` 导出） |
| `lineage(node_from, node_to, type, generated_at)` | `LineageEdge` | 1:1（`to_wp02_row()` 导出） |

即：治理层运行时在内存中维护规则/资产/血缘对象，经 `to_wp02_row()` 序列化为
WP-02 表的一行，由 `code/storage` 写入 Iceberg；反之存储层读取的表行可反序列化为
本骨架对象继续参与门禁与追溯。两者是**同一份数据模型的「内存态 ↔ 表态」**关系，
依赖 WP-02 完成（派工单中 WP-05 依赖 WP-02）。

## 5. 运行演示

```bash
cd code/governance
python3 demo.py
```

输出包含：质量校验 + 五维健康分 + 门禁判断（脏数据阻断 / 干净数据放行）、
字段级血缘与影响追溯、RBAC/ABAC 鉴权与脱敏、资产分级盘点。

## 6. 生产化占位说明（待 E010/E004 补全）

- 规则执行：内存扫描 → 改为提交 Spark/Trino 批量稽核 SQL。
- 血缘解析：`lineage.parse_sql` 简易正则 → 改为 `sqlglot` 等 AST 解析器 + 调度元数据接入。
- 分级/脱敏：静态策略 → 接入分类规则引擎与统一脱敏服务。
- 健康分五维：占位常量 → 由各子系统（调度/存储/DevOps/质量/安全）回灌真实指标。

> 注：本平台计算/集成/网关首版选型为 Go（《详细设计》3.3），治理层桩先用 Python
> 便于离线演示；落地时建议按同接口改写为 Go 服务，或保留为 Python 治理脚本由
> 调度编排调用。
