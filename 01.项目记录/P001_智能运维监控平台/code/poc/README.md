# 智能运维监控平台 · 受限 POC（Go）

端到端跑通《详细设计文档 V2.1》核心闭环：**采集 → 实时检测 → 四步降噪 → 存储 → 可视化大屏**，
使用**模拟数据**证明六层架构、RCA 流水线、告警降噪流水线的核心逻辑技术可行、可演示、可验收。

> **📊 完整演示页（自包含 HTML）**：项目根目录 [`智能运维监控平台-完整演示.html`](../../智能运维监控平台-完整演示.html)
> 内嵌真实闭环运行快照（17 系统 / 5 部门 / **采集 Agent 真采 CRM** / 收敛率 97.21% / 基线 trained 68 / **本地 Ollama 根因命中 D04-SYS1**），
> 离线双击即可打开，无需起服务，企业绿主题、黑标题，覆盖架构闭环图、实时流、TOP10、部门健康度、降噪漏斗、动态基线、RCA 根因面板与验收清单。

> 受限 POC：不背负真实接入 / 大模型合规 / 5 部门级多租户生产化 / 生产规模性能。生产路径见 `../flink-jobs`（Java/Flink）与 `../sql/V1__core_schema.sql`（SQLite/MySQL）。

## 二期·智能增强（WP-06，2026-10-29 启动）

在已验证核心闭环上叠加智能能力，A000 判定 POC 通过后"立即进入"：

- **动态基线（端口 12.3）**：趋势 EWMA + 日/周周期 + 残差 σ + 日历因子 + k 自适应；冷启动 <120 样本降级固定阈值（满足 R5）。
- **RCA 六阶段流水线（端口 12.1.1）**：窗口聚合 → 拓扑收敛 → 时序因果 → 变更加权证据 → LLM 联合推理 → 知识匹配落库。
- **模型网关可插拔（R2 已落地）**：`gateway` 支持三类后端——Internal 规则推理（默认零依赖）/ 本地 Ollama（qwen、deepseek 等）/ 云端 OpenAI 兼容 API；配置驱动（`config/llm.json` ＋ 环境变量），调用失败自动降级规则推理，保证不中断。
- **降噪增强（端口 12.2 Step3）**：拓扑同源抑制（上游未恢复抑制下游衍生告警）。
- **大屏增强**：新增动态基线 KPI 与 RCA 根因面板（Top3 根因 / 传播链 / 处置建议 / 知识库命中）。

### 模型网关配置（R2：本地 Ollama / 云端 API 可切换）

R2 大模型选型已落地为"可对接配置"：默认本机 Ollama（已装 qwen/deepseek 等），亦可一键切换到云端 OpenAI 兼容 API。
配置来源：`config/llm.json`（默认 Ollama）＋ 环境变量覆盖；推理器选择可用 `-reasoner` 命令行覆盖。
**运行期配置中心**：启动后访问大屏「模型网关配置中心」面板，可在 UI 上切换 provider（internal/ollama/openai）、填写模型/端点/密钥、测试连接并**热保存**（写回 `config/llm.json`，无需重启实时生效）；任意大模型不可达时 RCA 自动降级规则推理。

| 后端 | provider | 说明 |
|---|---|---|
| 规则推理 | internal | 零外部依赖；本地 Ollama 不可达时自动降级至此 |
| 本地 Ollama | ollama | `base_url=http://localhost:11434`，`model=qwen2.5-coder:7b-instruct` / `deepseek-coder:6.7b` 等 |
| 云端 API | openai | `base_url` 设为兼容网关，`api_key` 必填 |

启动示例（**默认即本地 Ollama**：`-reasoner` 留空走 `config/llm.json`，provider=ollama）：

```bash
go run ./cmd/poc                                    # 默认：本机 Ollama 本地模型做 RCA（零外联）
go run ./cmd/poc -reasoner internal                 # 强制规则推理
RCA_LLM_MODEL=deepseek-coder:6.7b go run ./cmd/poc  # 切换本地模型
RCA_LLM_BASE_URL=https://your-gateway/v1 RCA_LLM_API_KEY=xxx go run ./cmd/poc -reasoner openai
```

> 任意大模型调用失败（不可达 / 超时 / 解析失败）均自动降级为 Internal 规则推理并标注 `internal(fallback:...)`，演示与生产不中断。

## 真实运行入口（推荐）

平台以**真实本机 HTTP 服务**方式运行，浏览器访问大屏即真实数据流（不再是静态演示 HTML）：

```bash
./run.sh          # 一键启动：开源测试系统(testsys) + 平台(live 模式)，浏览器打开 http://localhost:8080
# 数据源：live（真实联调采集）——经 HTTP 接口从 config/sources.json 指向的开源项目拉取指标
# 大模型：本地 Ollama（默认 qwen2.5-coder:7b-instruct）做 RCA
./stop.sh         # 停止（同时结束 testsys 与平台）
```

- 大屏：`http://localhost:8080`
- 联调源（开源测试系统）：`http://localhost:19090/metrics`（纯 Go 零依赖，模拟一个暴露指标接口的开源业务系统）
- 模型网关配置中心：大屏内「模型网关配置中心」面板，可 UI 切换 Internal / 本机 Ollama / 云端 API 并热保存

## 联调 GitHub 开源项目（以调用接口方式接入数据）

采集 Agent 通过 `config/sources.json` 接入**任意开源项目的 HTTP 指标端点**，支持两种常见格式：
`json_array`（`[{ci,dept,metric,value,unit}]`，多 CI 端点）与 `json_object`（`{metric:value,...}`，单 CI 源）。
**换 GitHub 项目只改配置，不碰代码**——把某个开源项目跑起来、让其暴露 `/metrics` 接口，再把 URL 填进 `sources.json` 即可。

```json
{
  "sources": [
    { "id":"my-oss", "name":"GitHub 开源项目联调", "enabled":true,
      "format":"json_array", "url":"http://localhost:19090/metrics",
      "interval_ms":400, "timeout_ms":3000, "ci":"D04-SYS1", "dept":"D04" }
  ]
}
```

真实开源项目示例（`config/sources.example.json` 含完整映射说明）：
- **Spring Boot 开源应用**：新增一个返回 `{metric:value,...}` 的端点（如 `/actuator/custom-metrics`），以 `json_object` 接入；
- **Node.js 监控 Demo**：其 `/api/metrics` 返回 JSON 对象，同样以 `json_object` 接入。

> 注：本环境沙箱无外网，无法直接抓取 GitHub；在你本机（有网）克隆并运行任意开源项目后，仅改 `sources.json` 的 `url` 即可完成联调。架构已验证：本仓库自带 `cmd/testsys` 即是该契约的开源风格实现，可直接替换。

## 演示 / 验证命令

```bash
go run ./cmd/poc -mode sim                 # 模拟数据演示（默认已内置 CRM 鉴权雪崩场景）
go run ./cmd/poc -mode live                # 真实联调采集（等价于 ./run.sh 的平台部分）
go run ./cmd/verify2                       # 进程内确定性验证：CRM 场景跑通六阶段 + 断言根因=MySQL索引变更；动态基线越界演示
```

> 旧的 `-source collector` 标志已废弃，统一改用 `-mode live`（由 `config/sources.json` 驱动）。

## 目录

```
poc/
├── go.mod
├── Makefile
├── run.sh / stop.sh          # 一键启动 / 停止（平台 + 开源测试系统）
├── config/
│   ├── llm.json              # 模型网关配置（默认本机 Ollama）
│   ├── sources.json          # 联调源配置（指向开源项目指标端点；live 模式驱动）
│   └── sources.example.json  # 真实 GitHub 开源项目映射示例
├── cmd/poc/main.go          # 闭环编排入口（检测+基线 / 降噪 / RCA 触发 / 场景注入 / 大屏）
├── cmd/testsys/main.go      # 开源风格测试业务系统（联调靶机：暴露 /metrics 接口）
├── cmd/verify/main.go       # 核心闭环进程内验证
├── cmd/verify2/main.go      # 二期 RCA 六阶段 + 动态基线确定性验证
└── internal/
    ├── model/   统一数据协议（采集 JSON / 告警模型 / RCA / 基线 / 拓扑）
    ├── bus/     进程内总线（替代生产 Kafka）
    ├── detect/  端口 12.5 AlertDetectJob（阈值+规则广播）
    ├── denoise/ 端口 12.6（去重→抑制→关联→收敛）+ 拓扑同源抑制
    ├── baseline/ 端口 12.3 动态基线（STL 分解 + k 自适应 + 冷启动降级）
    ├── topology/ 端口 12.1.2 拓扑图（公共上游/可达，Nebula nGQL 语义转 Go）
    ├── rca/     端口 12.1.1 RCA 六阶段流水线
    ├── gateway/ 模型网关（Internal 规则 / 本地 Ollama / 云端 API，配置驱动 + 运行期热更新 + 优雅降级）
    ├── collector/ 生产化采集 Agent（WP-04，设计 12.4）：HTTPPullCollector 支持 json_array/json_object + 自定义 Header；SourceSpec 配置驱动接入任意开源项目
    ├── sim/     样例数据模拟器（5 部门 × 多系统，企业风格指标/告警）
    ├── store/   存储层（进程内；生产用 SQLite/MySQL）+ TOP10/部门维度/健康度/RCA 落库
    └── api/     HTTP API + 内嵌大屏（实时流/TOP10/降噪漏斗/部门健康度/基线/RCA + 模型网关配置中心）
```

## 验收点

- 受限 POC（对照 02-POC实施计划）：1. `make run` 大屏实时流；2. ≥30s 不崩溃；3. TOP10+部门维度；4. 四步降噪+收敛率；5. 环境可复现（03 文档）。
- 二期智能增强（对照 05-二期实施方案）：`go run ./verify2` 断言根因=D04-SYS1/config_change，与设计 12.1.4 示例一致；动态基线越界可命中。
