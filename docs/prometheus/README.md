# Prometheus 闭桶计数规则接入包

对应工单 #7。状态：离线配置与契约验证包；没有访问真实 Prometheus、安装规则或配置凭证。`promtool` 当前未安装，文件解析和参考模型测试不代表 PromQL 引擎验收。

## 文件与执行边界

| 文件 | 用途 |
|---|---|
| [recording-rules.yml](recording-rules.yml) | 5 秒求值的闭桶计数及桶结束时刻记录规则 |
| [source-config.json](source-config.json) | availability/latency 查询模板，默认禁用、要求令牌 |
| [exporter.prom](exporter.prom) | 静态 exposition 样例，不是正在运行的数据生产者 |
| [fixtures.json](fixtures.json) | 整数计数、相邻窗口、标签、陈旧、缺桶、重复生产者边界 |
| [rule-tests.yml](rule-tests.yml) | 供目标环境 `promtool test rules` 使用，尚未运行 |

规则文件和测试定义使用 JSON 兼容的 YAML，标准库可解析；这不是替代 PromQL 语法检查。相同离线文件随 `code/tests/fixtures/prometheus/` 进入候选包，源码测试会比对两份文件字节。

## 真实输入契约

必须先由业务事件生产者生成真实闭桶 gauge。累计 counter、`rate()`、`increase()`、百分比和 `round()` 修补值均不能直接作为本包输入。规则不能凭空把有损采样转换成精确请求数；没有可靠闭桶生产者时应暂停接入。

- UTC 窗口为 `[end-60,end)`，结束时刻是 60 的整数倍。恰好落在 `end` 的事件属于下一桶；availability 与 latency 各自定义 good，total 是同一业务请求集合。
- 每个桶、SLI、outcome 输出 `aiops_sre_bucket_events` gauge，outcome 为 good 或 total。有限非负整数，`good <= total <= 10^9`；零请求必须显式输出两侧零值，不用缺失表示零。
- 同标签输出 `aiops_sre_bucket_end_seconds` gauge，值为桶结束 Unix 秒。标签为 tenant、service、sli、outcome、bucket；bucket 是桶结束秒的十进制字符串。
- 闭桶发布后不可修改，不能同时由副本或分片重复提供同一完整桶。本包拒绝歧义，不汇总多个实例。分片需要在可信生产者中准确去重汇总。
- 桶应在结束后 30 秒内完成发布；5 秒抓取、5 秒规则求值，并保留至少 10 分钟已闭桶系列。只有闭桶数据可暴露，不提前暴露尚在变化的桶。抓取时间使用实际抓取时刻，不把业务桶时刻写成抓取时间。
- 原始样本到记录求值、记录样本到查询快照两段年龄均须在 `[0,15]` 秒内。保留旧桶的值可以不变，但结束元数据仍是旧桶的结束时间，不会被当作新桶。

这是上游需兑现的契约；`exporter.prom` 仅帮助核对标签及指标格式，不负责计数、定时发布或留存。

## 时间映射和适配器配置

Recording Rules 每 5 秒记录新鲜输入，保留桶标识；规则不依赖求值相位恰好为整分钟。查询逻辑时刻 `t` 用 `offset -60s` 读取 `t+60` 已结算快照，再要求结束元数据等于 `time()`。每个 outcome 的候选数必须恰好为 1，最终投影成 tenant/service/outcome 两条序列；`max` 仅投影唯一候选，不相加副本。

来源配置使用 `step_seconds=60`、`settle_seconds=60`，请求末端为 `floor((now-60)/60)*60`。例如当前 241 秒，请求最后桶为 180 秒，只看已存在的 240 秒快照；不会访问当前时间之后的数据。普通来源默认 `settle_seconds=0`，保持 #4 兼容。

`queries` 返回桶计数；新增 `bucket_end_queries` 对每个 SLI 返回同一时间范围的桶结束元数据，两条序列的值都必须逐点等于各自请求时间戳。适配器独立验证时间、标签、重复、完整性；元数据缺失、错配、warning 或计数缺桶时，严格来源整批不导入，health 为 degraded。写入样本保留 `bucket_end_verified=true`。HTTP 次数包含计数和元数据查询，超时与尝试上限分别作用于每个查询。

配置中的 settle 只允许 0 或一个 step。首次采集尝试后，queries、step_seconds、settle_seconds、bucket_end_queries 一同冻结，失败尝试也会冻结；更新禁用状态时须重发完整原配置，避免省略新字段被视为口径修改。

生成其他租户/服务配置可在离线 Python 中调用 `service.sre_rule_contract.source_profile(tenant, service, source)`。模板会校验标识及每条查询最多 2000 字限制；不要自行裁掉标签或新鲜度条件以缩短查询。

## 不含秘密的变量清单与预生产顺序

业务变量是 tenant、service、source、SLI 及业务 good 定义。适配器保存来源后返回 `environment.url`、`environment.token` 两个环境变量名称；仅由已获授权的运维向服务进程注入实际固定 HTTPS 基地址及只读 Bearer 令牌。包内不保存 URL、令牌、Cookie、证书私钥或真实目标。

1. 离线运行下面的契约检查和测试，再由目标环境运行 promtool。失败或未执行项不能勾选通过。
2. 用新登记的预生产服务核对上游闭桶生产者，比较业务事件原始计数、规则输出和桶结束元数据。通过已授权流程加载规则，本轮未执行加载。
3. 保存默认禁用的完整来源配置，注入固定地址、只读身份和信任链，核对租户隔离网关。PromQL 标签过滤不能替代上游权限。
4. 经批准启用，核对至少首次 5 桶、相邻边界桶、下一轮、受控重启、陈旧拒绝、失败禁用和幂等重读。当前源健康仍不能代表真实业务计数已校验。

运维步骤见 [预生产接入与回退手册](../prometheus-preproduction-runbook.md)。该手册由 #9 维护，升级到本包时需加入 settle 与元数据字段。

## 来源切换与回退

新 source 适合**新服务或尚无同 SLI 绑定的服务**，不能绕过现有单来源限制。禁用旧来源仍占绑定，没有删除来源或样本撤销 API，因此不能直接为同一服务/SLI 删除重建。

已有来源切换必须另行批准迁移：停止采集，备份数据库和完整配置，冻结恢复点；在副本审查 source 绑定、cursor、源标识和窗口内已导入样本，证明没有重叠计数后制定迁移。验证历史预算/准入及回退，再由单写者恢复。没有完成这些步骤则维持旧来源或用新隔离服务验证；本包不附自动删除历史的脚本。回退先禁用新配置，等待有界在途请求结束，再恢复经验证的匹配备份与规则，不能混用两套窗口口径。

## 可复现检查

仓库根目录执行：

```sh
PYTHONPATH=code python3 -m service.sre_rule_contract --check docs/prometheus
PYTHONPATH=code python3 -m unittest discover -s code/tests -p test_sre_rule_contract.py -v
PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -v
```

装有目标版本 promtool 的隔离环境可执行（本轮未执行）：

```sh
cd docs/prometheus
promtool check rules recording-rules.yml
promtool test rules rule-tests.yml
```

promtool 文件保留 150 秒的评估哨兵，使逻辑 60 秒的负 offset 查询有 120 秒记录快照可读；它不是业务样本。仍需由实际 PromQL 引擎校验具体版本行为。标准库 fixture 是受限参考模型，会调用真实适配器 decoder，但不会解析或执行 PromQL，不能代替上面两条命令。

本轮未验证 promtool/PromQL 引擎、真实规则发布、业务 exporter 实现、生产网络/TLS、网关租户鉴权、MySQL、多进程及目标环境计数真实性。没有生产操作、真实凭证或外部 Prometheus 请求。

参考：[查询时间与 offset](https://prometheus.io/docs/prometheus/latest/querying/basics/)、[Recording Rules](https://prometheus.io/docs/prometheus/latest/configuration/recording_rules/)、[规则单元测试](https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/)。本包的闭桶、结算和严格元数据校验是项目设计，不是 Prometheus 自动提供的业务计数保证。
