# 数据开发层（Data Development Layer）骨架

> 数据平台整合项目 · 开发 E005 协同 E003
> 依据《数据平台概要设计》《数据平台详细设计》第 6 节“数据开发层”交付。
> 语言：Python 3.8+（仅标准库，可离线运行）。

本目录给出数据开发层的**可运行骨架**，覆盖设计要求的四块内容：

1. 工作流 / DAG 引擎桩
2. 低代码转换占位
3. CI/CD 目录结构样例
4. 本文档（DAG 模型、与 Git/多环境发布关系、Copilot 定位）

---

## 1. DAG 模型

**节点（Task）** 三类，与 Medallion 分层对齐（详细设计第 5 节）：

| 类型 | 含义 | 示例 |
|------|------|------|
| `INTEGRATION` | 数据接入 / 触发 Bronze 落地 | 告警原始接入（Kafka 事件触发） |
| `TRANSFORM`    | Silver/Gold 加工（低代码或 SQL） | 标准化清洗、TOP10 聚合 |
| `QUALITY`      | 质量门禁（稽核，可阻断发布） | 行数波动、主键唯一性校验 |

**边（依赖）**：`depends_on` 表达上下游；引擎做环检测 + 拓扑排序，按序执行。

**调度（Schedule）** 三类（详细设计 6.1）：

- `PERIODIC` 周期触发（cron）——离线批量，如 `*/30 * * * *`
- `EVENT` 事件触发——Kafka CDC 到达即跑（流式通道）
- `BASELINE` 基线触发——关键路径 SLA，超时即告警（智能基线）

**质量门禁语义**：`QUALITY` 节点失败时，其下游（如 Gold 发布 / API 发布）被 `skipped`，
实现“稽核门禁阻断 Gold 发布”（详细设计 7.1）。可在 `example_dag.py` 把
`quality_gate.handler` 改为 `return False` 观察阻断效果。

**示例 DAG**：`集成(ingest_bronze) → Silver(silver_clean) → Gold(gold_top10) → 质量校验(quality_gate)`。

运行一次调度模拟：

```bash
cd code/dev
python main.py
```

输出含 DAG 结构、低代码转换的 SQL 预览、逐任务执行日志与门禁阻断演示。

---

## 2. 低代码转换

`transform/lowcode.py` 定义可视化转换节点 `TransformNode`：

- 由有序 `TransformStep` 链组成，算子含 `MAP / FILTER / DEDUP / JOIN / AGG / VALIDATE`
  （即 ADF Mapping Data Flows 的拖拽算子抽象）。
- 节点可**序列化**（`to_dict`）为 JSON 存入 Git —— 即“Pipeline 即代码”。
- 执行桩 `execute_stub()` 把步骤链编译为执行计划与等价 SQL（`to_sql`），
  真实实现翻译为 Spark SQL / Flink SQL / DataFrame 作业提交到执行器。

---

## 3. 与 Git / 多环境发布的关系

设计原则：**Pipeline/模型即代码**（详细设计 6.4）。

- DAG 定义、转换节点、质量规则全部以文件形式纳入 Git 版本管理，
  变更经 **Pull Request / Merge Request 评审** 合并，天然具备评审、回滚、审计能力。
- `cicd/` 提供两套等价样例：
  - `.github/workflows/ci.yml`：PR 时 lint + DAG 冒烟测试 + DAG 定义校验。
  - `.github/workflows/deploy.yml`：顺序 `dev → test → prod` 发布；
    `prod` 配 `environment` 人工审批（**变更评审落地点**），失败可回滚到上一版本。
  - `gitlab-ci.yml`：等价实现（stages + `when: manual` 生产门禁）。
- 多环境通过 `--env` 区分配置（连接不同的 Catalog / 计算引擎），
  共享同一份 DAG/转换/质量定义，保证环境间一致、避免“有数无治”的口径漂移。

---

## 4. Copilot 智能助手定位

平台内置 Copilot（详细设计 6.2，对标 DataWorks Copilot / Data Agent），在开发层承担：

- **辅助 SQL 生成**：把可视化 `TransformNode` 的步骤链反向生成 SQL（见 `to_sql`），
  或根据自然语言/指标口径生成 Silver/Gold 加工 SQL。
- **智能排错**：DAG 调度失败、质量门禁未通过、SQL 语法/血缘异常时，
  结合元数据目录与血缘给出定位与修复建议，降低非开发人员门槛。

> 注意：Copilot 为“辅助”，最终定义与变更仍需经 Git 评审与质量门禁把关，
> 不绕过治理内建原则（概要设计 §6、详细设计 §7）。

---

## 5. 文件清单

```
code/dev/
├── README.md                    # 本文档
├── main.py                      # 入口：一次 DAG 调度模拟 + 门禁演示
├── dag/
│   ├── __init__.py
│   ├── engine.py                # DAG/Task/依赖/拓扑/模拟执行/环检测
│   ├── scheduler.py             # 调度模型：周期/事件/基线
│   └── example_dag.py           # 示例 DAG：集成→Silver→Gold→质量校验
├── transform/
│   ├── __init__.py
│   └── lowcode.py               # 低代码转换节点：数据结构 + 执行桩 + SQL 预览
└── cicd/
    ├── .github/workflows/ci.yml     # CI：lint + DAG 冒烟 + 校验
    ├── .github/workflows/deploy.yml # 多环境发布 dev/test/prod + 变更评审
    └── gitlab-ci.yml                # GitLab CI 等价样例
```

**要点（≤200 字）**：

1. DAG 引擎以 Task（集成/转换/质量）+ 依赖边 + 三类调度（周期/事件/基线）建模，
   质量门禁失败可阻断 Gold 发布，与 Medallion 分层对齐。
2. 低代码转换用可视化步骤链表达，可序列化进 Git，由 Copilot 反向生成 SQL、
   并在排错时辅助定位。
3. Pipeline 即代码：DAG/转换/质量规则全部入 Git，经 PR 评审，
   CI/CD 顺序发布 dev/test/prod，prod 人工审批保证变更可控、可回滚。
