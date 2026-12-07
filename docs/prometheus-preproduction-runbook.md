# Prometheus 预生产接入与回退手册

工单 #9，2026-12-03。基于 `code/service/sre_sources.py`、来源 API 及 [生产就绪矩阵](sre-production-readiness.md)。本轮仅文档和本地隔离验证，未连接真实 Prometheus、未部署或访问生产。以下预生产操作须由获授权运维在目标环境执行；列出操作不表示已经执行通过。

## 1. 开始前确认

- 确定租户、已登记服务 ID、SLI（availability/latency）、来源 ID、规则负责人及回退负责人。来源 ID 大小写敏感；每租户最多20个来源，每个服务的同一 SLI 只能配置一个来源，禁用来源仍占用该绑定。
- 固定候选版本，备份应用、配置、规则和数据库，记录恢复点；先在副本完成恢复演练。SQLite/MySQL、容器/systemd和真实通知的验证边界分别见生产就绪矩阵，不能由本地模拟推导目标环境已通过。
- 平台会话只读需要 `ext:read`；来源配置和采集需要 `ext:admin`。使用受限预生产账号，不借用超级管理员长期采集。`ext:admin` 并非只读采集权限，应限制使用者。
- 部署仅支持单进程单实例；阶段02新增worker/replica变量检查、SQLite邻接锁、MySQL本机目标锁及显式单实例声明。启动变量、锁文件处理与InnoDB前置条件见 [运行指南](sre-operations.md)。阶段02已通知代码稳定，20项必要增量已独立复测；不将本机锁当成分布式租约，MySQL目标环境仍未验收。
- Prometheus 侧使用只允许查询目标租户/服务的网关身份，允许 POST `/api/v1/query_range`，拒绝管理、删除和配置写入。普通 PromQL 标签过滤不能代替网关访问控制；没有租户隔离网关时先解决权限再接入。
- 本适配器只读查询上游，但配置来源和导入样本会写平台数据库。平台没有独立 `observation_dry_run` 接口，不应将 `observation_collect` 作为只读预检。

## 2. 先校验 Recording Rules，再启用采集

由规则负责人提供并版本化规则文件、步长、桶定义、标签、查询表达式和测试数据。先在规则测试/隔离 Prometheus 中检查，再按目标环境已批准的规则发布流程执行，随后才启用平台来源。此手册不提供未经业务验证的 `increase/rate` 模板：`increase` 可能产生小数，累计 counter、rate、百分比都不满足当前适配器契约，禁止用 round 掩盖口径不符。

上游必须保证：

| 项目 | 精确契约 |
|---|---|
| 响应 | JSON `status=success`、`data.resultType=matrix` |
| 每个 SLI 查询 | 恰好两条序列，`outcome=good` 和 `outcome=total`各一条 |
| 标签 | 每条含匹配会话租户的 tenant、目标服务 service；可保留 sli 等额外标签，不能导致多组序列 |
| 计数 | 固定、互不重叠桶，有限非负整数，每个值≤10^9，good≤total；禁止浮点取整伪造 |
| 时间 | Unix整秒，时间戳是step的整数倍；good/total成对；已发布历史桶不可变 |
| 空/缺桶 | 空数据/缺一侧/上游warnings均不能当健康；零流量不导入虚假样本 |
| 调度 | rule求值与step、桶结束时点、新鲜度对齐，不能靠Prometheus回看机制重复使用旧桶冒充新桶 |

发布顺序：准备固定桶生产逻辑→规则单元验证→备份旧规则→目标预生产发布规则→只读查询至少覆盖首次5个桶及一个后续桶→确认所有桶不可变→再启用来源。若最新桶尚未求值完，不应启用平台采集；当前适配器支持settle_seconds：默认0，只允许0或一个完整step；请求末端为floor((now-settle_seconds)/step)*step。[闭桶规则包](prometheus/README.md)使用step=60、settle=60，并配套bucket_end_queries逐点验证桶结束元数据。普通旧配置不填新字段时保持原有行为。桶口径/延迟无法保证时暂停接入，不通过修改时间标签掩盖。

若目标已有 `promtool`，可在无联网条件下运行 `promtool check rules <已审查规则文件>` 和 `promtool test rules <测试定义文件>`；这些命令验证配置/规则逻辑，不执行规则发布。本轮未提供或运行真实规则文件，不宣称规则通过。

## 3. 来源配置与接口顺序

所有路径前缀为 `/api/ext/sre/pilot/`，tenant取会话，不能靠载荷覆盖。

| 动作 | 方法及路径 | 行为 |
|---|---|---|
| 查看现有配置 | GET observation_sources?service=checkout-preprod | 只读，返回sources及环境变量名 |
| 保存/启停来源 | POST observation_sources | 写配置，首次以enabled=false保存 |
| 观察状态/历史 | GET observation_health?service=checkout-preprod&source=prom-preprod | 只读，默认最近一天 |
| 手工首采 | POST observation_collect | 写样本/尝试记录，并向上游发只读查询 |

普通来源的禁用配置示例（不启用严格元数据，默认settle=0；这是接口载荷，不含URL或令牌；规则名仅示例，须替换为已审查规则）：

```json
{
  "service": "checkout-preprod",
  "source": "prom-preprod",
  "value_semantics": "bucket_counts",
  "queries": {
    "availability": "sre_bucket_events{tenant=\"hq\",service=\"checkout-preprod\",sli=\"availability\"}"
  },
  "step_seconds": 60,
  "settle_seconds": 0,
  "bucket_end_queries": {},
  "timeout_seconds": 3,
  "max_attempts": 2,
  "enabled": false,
  "token_required": true
}
```

除上述字段外不接受URL、凭据或任意额外字段；`queries` 可含 availability、latency至少一个。步长为60–3600整数秒，单次HTTP超时0.05–5秒，每查询尝试1–3次，布尔值必须为JSON布尔值。更新/禁用需要重发完整配置，不能只发 `{enabled:false}`。将不含密钥的配置保存到受控变更目录。

严格闭桶接入使用 [source-config.json](prometheus/source-config.json) 的完整载荷，默认禁用且要求令牌；不要把上述普通示例当作严格规则包配置。该包对availability和latency均提供queries与bucket_end_queries，step_seconds=60、settle_seconds=60。可在隔离环境调用 `service.sre_rule_contract.source_profile(tenant, service, source)` 生成匹配租户/服务的配置，不能仅替换顶层service而留下查询标签不变。必须保留完整表达式，不裁剪offset、逐点结束时刻、新鲜度或唯一候选约束。

bucket_end_queries可省略或为空；非空时必须覆盖queries中全部SLI，每条查询仍为1–2000字。返回两条outcome序列，结束元数据值必须逐点等于请求时间戳，不能只验证最大时间或采集时刻。该严格配置遇到任意缺桶、元数据错误、warning或歧义会整批拒绝；普通未启用元数据来源继续沿用原行为。已采集严格来源做启停、重试次数等配置更新时，必须保留原settle_seconds及全部bucket_end_queries；省略会回落默认值，进而被冻结构约束拒绝。

规则包使用闭桶gauge与桶结束metadata，逻辑时刻t的offset -60s读取t+60已结算快照，再匹配metadata==t；配合settle=60，请求不会访问当前时间之后的数据。此为项目规则设计，离线模型不解析PromQL。#7已通知代码和配置稳定，待经理独立验收；本轮不得宣称promtool或PromQL引擎验收通过。

响应中的通用实体字段enabled可能为0/1，不应只以JSON布尔类型判定成功；来源启停与健康以嵌套health.status和配置值共同核对，载荷仍必须传true/false。

首次发生采集尝试后，queries、step_seconds、settle_seconds和bucket_end_queries不能修改，即使失败或当时缺凭据也会冻结；不要先随便采一次再调整规则。同一来源用原配置停用/启用可重试。当前没有来源删除/解绑接口，禁用后也不能直接创建同服务同SLI的新来源；变更桶语义须另做经批准的迁移设计。

使用受限会话 Cookie 文件发起平台操作，避免把Cookie/口令放在命令参数或日志。例如先由平台登录流程建立 `$SESSION_COOKIE_FILE`，设置 `$PLATFORM_BASE` 为已授权HTTPS预生产门户：

```sh
# 只读；以下访问目标环境，本轮未执行
curl --fail --silent --show-error --cookie "$SESSION_COOKIE_FILE" \
  "$PLATFORM_BASE/api/ext/sre/pilot/observation_sources?service=checkout-preprod"
# 配置写入：需审批后执行，source-disabled.json内容为上述已审查载荷
curl --fail --silent --show-error --cookie "$SESSION_COOKIE_FILE" \
  -H 'Content-Type: application/json' --data-binary @source-disabled.json \
  "$PLATFORM_BASE/api/ext/sre/pilot/observation_sources"
```

本手册的只读预检不调用第二条命令。配置阶段和启用/首采必须单独记录操作者、配置版本、时间及回退点。

## 4. 密钥注入与 TLS

从来源响应读取 `environment.url`、`environment.token` 两个字段：这是**变量名**而非值。名称形如 `OPS_SRE_SOURCE_<24位大写十六进制>_URL` / `_TOKEN`；命名基于租户、来源实体类型、服务及来源组合的哈希，同名来源在不同租户/服务下不同。不要把实体ID直接当变量前缀，也不要在API提交url、token、headers或CA路径。

由部署者把HTTPS基地址注入返回的URL变量，令牌注入TOKEN变量。基地址可含固定路径前缀，适配器追加 `/api/v1/query_range`；不可直接填含该后缀的完整查询地址，否则后缀重复。禁止URL内用户名/口令、查询串、fragment；不接受重定向。非HTTPS仅允许字面环回地址，用于本地测试，不能用于跨机器预生产。Bearer令牌不得含空白/控制字符，长度≤4096；生产配置保留token_required=true。

| 运行方式 | 注入位置与注意事项 |
|---|---|
| 直接Python | 由受限服务环境导出两个变量；直接运行server.py不自动读.env |
| systemd | 受限EnvironmentFile，由既有单元读取；修改环境需在授权维护窗口重启进程，重启中有服务中断 |
| Compose | 受限.env被env_file传给容器；修改后需批准重建服务，单纯restart不更新已创建容器的环境；勿输出完整compose config或docker inspect |

现有主机install流程可能重写.env，仅默认写端口/数据库/初始口令；升级/重装前保存来源变量，之后核对。含密钥文件不进入Git、发布包、报告或截图。备份.env也包含密钥，备份访问和留存同样受控。服务/容器运行身份只应能读取必要秘密，令牌由网关限制查询权限，轮换保留短暂回退期。

HTTPS使用Python默认CA验证及主机名校验，无禁用校验参数；不得用curl -k的成功替代适配器证书通过。私有CA应加入该Python运行时的信任包：本机 `ssl.get_default_verify_paths()` 返回 `SSL_CERT_FILE` / `SSL_CERT_DIR` 入口。使用包含所需根证书的只读CA文件，容器需挂载对应路径并设置环境变量；目标运行时须再次确认路径和权限。适配器没有客户端证书配置入口；强制mTLS须先经架构/网关方案适配，不在API塞证书或虚构支持。

适配器禁用环境代理，并拒绝跳转；只有依赖HTTP_PROXY/HTTPS_PROXY才能联网的环境不能直接接入，应先提供被批准的直连或固定网关。网络/TLS失败通常只返回connection_failed，不应把该码当成可唯一定位证书问题；在目标环境用相同运行身份、CA与网络做受限诊断，不打印令牌。

## 5. 只读预检与本地 dry-run

不联网的检查：核对来源载荷、GET配置快照中的environment名称、规则版本/桶定义、权限审批及密钥挂载路径；不要读取或展示密钥值。下列隔离用例可以直接运行，只有本机临时HTTP、临时SQLite和测试令牌：

```sh
PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -p test_sre_sources.py -v
```

它包含本地协议/鉴权、固定桶、标签失配、非法计数、超时、有限重试、重定向拒绝、权限、重启及来源质量等检查。它是本地契约验证，不连接目标Prometheus，不作为预生产接入成功证明。目标只读预检由授权运维另行查询Prometheus并检查TLS和桶数据；上游查询即使HTTP使用POST也不发布规则。

样本验收可由规则负责人把无秘密的响应样例交到隔离环境，用 `decode_matrix(body, tenant, service, start, end, step)` 验证；真实 `query_range` 的start/end应按桶边界，首次通常为end=floor((now-settle_seconds)/step)*step向前4个step（5点），每批最多10点、响应≤1MiB。不要扩大范围后把超过上限导致的拒绝误判平台损坏。

## 6. 首采与观察

规则、凭据和TLS检查获准后：以完全相同载荷只改enabled=true保存配置。启用后后台tick可能先于手动请求采集，不能承诺“手动首采之前绝不访问上游”；若需严格单次受控演练，使用隔离实例。

手采请求为 `POST observation_collect`，载荷仅需 `{"service":"checkout-preprod","source":"prom-preprod"}`。立即查看返回的嵌套health与只读历史；不要短间隔循环重试，每次尝试把next_due持久化为当前时间加step，未到期返回rate_limited，busy表示另一个采集正在执行。max_attempts是每个SLI查询次数，启用bucket_end_queries后每个SLI还增加一次元数据查询，health.attempts为本轮全部计数与元数据HTTP次数，不等同于事故通知的重试次数。

| 观察项 | 接受条件/解释 |
|---|---|
| health.status/reason/errors | 以嵌套字段为准；healthy且reason空、无errors；顶层status为通用实体状态 |
| last_attempt/last_success | 首次前null；成功应更新，不能把“有尝试”当成功 |
| latest_sample/lag_seconds | 最新桶应等于本轮end且lag≤max(120,2×step)；检查时钟偏差和规则时延 |
| sample_count/total_samples | 本轮新增/累计样本条数，不是业务请求数；幂等重读允许新增0 |
| attempts/duration_seconds/next_due | 考虑查询数×最多重试×单次超时；无无限重试，错误码不能掩盖持续失败 |
| 样本good/total/标签 | 与来源实际桶核对，保留source_ref/source_version/bucket_seconds，禁止重复推同一流量 |
| 平台status与准入 | 来源降级/禁用/过期使对应SLI不可当实时健康；旧样本不能用于新准入 |

至少观察首次5桶、下一次到期采集、一次幂等重读、一次受控重启后的cursor连续性。`GET observation_health` 支持source/from/to，时间范围最多90天；sources是当前状态，attempts和samples是时间筛选历史，各最多200项，truncated=true须缩窗，不能认定数据完整。from/to不能设未来时间。

出现authentication_failed、redirect_rejected、connection_failed、timeout、invalid_counts、label_mismatch、event_conflict、partial_data、upstream_warning、history_gap等应暂停放量并按回退清单处理。空数据或全零流量不造样本，不能仅靠健康请求200宣布可继续发布。

## 7. 失败回退清单

1. 记录不含秘密的配置/来源版本、错误码、时间窗口、最近成功桶、受影响SLI与准入，不复制上游含敏感信息的响应正文。
2. 先用原完整载荷改enabled=false保存；正在采集时配置更新会被拒绝，等待当前有界请求结束再禁用，核对GET来源为disabled。禁用不撤回已在途请求，不删除已导入样本，不把旧数据自动变健康。
3. 停止相关规则变更或按规则负责人流程恢复旧规则。若旧规则改变桶语义/历史值，保持来源禁用，不强行重采覆盖；查询、step、settle及元数据查询已冻结，迁移另审。存在同服务SLI来源绑定，不虚构“删除重建”能力。
4. 撤销/轮换问题令牌并恢复已批准URL/CA文件，按运行方式批准重启或重建。权限或TLS未恢复前不重新启用；仅回退密钥不等于修复历史数据。
5. 有错误样本时保留证据并评估受影响预算/准入/事故；无自动样本撤销API。先备份、审查修复或在隔离副本恢复匹配备份，禁止直接在生产SQL删除记录。恢复会丢失恢复点后的数据，需负责人确认。
6. 重新通过只读预检后，按原语义启用，检查重叠桶去重、cursor追补及下游质量。超过90天的空缺可能返回history_gap，不能把追补成功等同于恢复所有历史。

## 8. 签收记录与未验证项

- [ ] 规则负责人确认固定桶整数语义、标签、step/时延和规则版本。
- [ ] 授权运维确认只读凭据、HTTPS证书链、实际运行时CA、直连网络与租户隔离。
- [ ] 记录禁用配置、environment变量名（仅名称）、备份恢复点和审批人。
- [ ] 首采及至少下一次到期采集、重启cursor、失败禁用与重新启用均有真实目标证据。
- [ ] 核对源健康、样本计数、准入拒绝与历史上限；异常已回退。

以上勾选项本轮均未在真实目标完成，保持未验证。实际本地隔离验证结果另附于本节；真实Prometheus、Recording Rules发布、TLS/私有CA、网关最小权限、容器/systemd密钥加载、MySQL和生产回退未执行。本轮无生产变更、线上停机或新增云资源费用。将来启用需要的重启/容器重建会有中断，须由维护窗口测量，不承诺零停机。

### 本轮隔离验证证据

2026-12-03执行上述来源测试命令，21项通过，12.187秒，退出0，开启ResourceWarning后的当次输出无相关警告。没有新增实现或修改业务代码，未为文档变更重复运行无关全量测试。

另直接从本文JSON代码块解析载荷，在临时SQLite中登记示例服务并调用当前配置接口：禁用来源保存成功、返回变量名符合24位哈希契约、无采集尝试；两只读端点返回有效结果。使用两个序列、5个对齐桶的无秘密样例调用decode_matrix，得到5桶且无issues。本地文档链接及git diff --check通过。初次校验严格断言返回enabled为布尔值而失败，实际实体返回0；已据实补充0/1响应说明，修正验证后通过，未为此改动接口。

### 2026-12-04 新字段同步

已对照当前sre_sources.py与#7规则包，修正旧“无采集延迟”描述；新增settle_seconds和bucket_end_queries默认值、严格配置引用、首次尝试后四字段冻结、完整更新保留字段、严格整批拒绝及额外HTTP查询次数说明。未修改#7规则/fixture/业务代码。真实规则发布、promtool/PromQL、网络/TLS与生产仍未验证；之前21项结果仅为历史验证，不作为新增字段的引擎证据。

本次执行 `PYTHONPATH=code python3 -m service.sre_rule_contract --check docs/prometheus` 返回status=ok、fixtures=12、promql_engine=not_executed；`PYTHONPATH=code python3 -m unittest discover -s code/tests -p test_sre_rule_contract.py -v` 为11项通过，1.640秒，退出0。手册JSON、默认字段、链接及git diff --check通过。此为离线配置/适配器验证，不是promtool或真实上游验证。

后端随后报告稳定版本：契约12项通过（2.172秒）、全量77项通过（22.282秒，开启ResourceWarning且当次无警告），离线check为ok/fixtures12/promql_engine:not_executed。以上为后端报告，未在本次文档状态同步中重复执行；不替代上一段本任务独立11项的历史结果。字段已稳定，无需继续等待；经理可依据稳定版本独立验收，真实规则发布及目标环境限制保持不变。
