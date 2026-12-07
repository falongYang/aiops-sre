# 阶段08：SLI定义与目标版本增量设计（经理已批准）

工单 #14。本设计已由经理批准并创建实施委派；批准前仅写设计、未动实现。接口实际交付与验证见 [交付报告](../../sre-stage08-sli-delivery.md)，本设计本身不是验收通过声明。保留阶段01–07未提交成果；接续时未发现上一负责人留下的阶段08专用模块/测试。

## 现有证据与复用

- `sre_pilot.evaluate`已经按good/total计数计算可用性/延迟、负预算、数据质量和多窗口燃尽，保留；固定SLIS目前仅availability/latency。
- service.history已有ts、slo_version、policy_version及完整configuration，可作为已知目标历史证据，不另造过去配置；source/sample事件幂等、来源质量和最终事务/身份复查继续使用。
- 当前review用service当前目标重算月度历史；preview在没有历史配置时回退当前配置并标识recalculation。阶段08须明确区分真实历史与反事实预览，不能把新目标写回旧样本。
- 服务目录catalog_revision与SLO版本独立；目录归档/永久标识、阶段05Bearer及阶段06任务不重写。

## 1. SLI定义

每服务最多16个SLI，保留两个内置ID，自定义采用`custom.<稳定标识>`，以租户+服务+SLI隔离。记录name、kind、numerator、denominator、unit、判定说明、创建时间/操作者及definition_version。

| 类型 | 分子good | 分母total | 单位/判定 |
|---|---|---|---|
| availability | 成功且有效的请求数 | 全部有效请求数，含失败请求 | request；排除规则由定义说明 |
| latency | 在约定阈值内的有效请求数 | 同一观察集合的全部有效请求数 | request；新定义必须声明threshold_ms，原历史阈值未知则标legacy_unspecified |
| custom_count | 满足业务谓词的事件数 | 同一集合全部合格事件数 | 如job/transaction等明确计数单位；必须给出分子/分母说明 |

均为无量纲比率good/total，展示百分比；计数有限非负整数、good<=total<=10^9，不接累计counter、rate或百分比代替事件数。raw计数不可因目标变化更新。

建议同一SLI ID的分子/分母/单位/延迟阈值作为不可变语义：语义变化须新SLI ID，避免旧source冻结查询却被新定义重新标注。名称/说明修订留definition_version快照，不改变过去语义。目标变化属于下节独立SLO版本，不混为语义修改。

旧样本保留原记录，缺definition_ref不批量改写；读取时只有能从实际配置证据确定的内置口径可解释为legacy定义，并带provenance。未知延迟阈值、历史单位/目标不补造。新样本服务器绑定已登记定义及事件时刻的目标版本，迟到样本不套接收时刻新目标；未知历史目标显式target_unknown，事实计数仍可读。

## 2. 目标与生效版本

新增不可变target revision，字段包含service/sli、target_percent、min_events、window_days（1–90）、effective_at、actor、reason、request_id、expected_version、definition_ref；目标取值沿用既有1<=target<100。

- 目标发布原子追加版本，expected_version拒绝并发覆盖，request_id同内容幂等、不同内容冲突；租户与服务取授权上下文。
- 本阶段只支持服务器当前时刻立即生效，不开放追溯发布、未来调度或取消。effective_at必须晚于该SLI前一版本，拒绝同一固定时刻的歧义切换；测试显式推进时钟。
- 生效区间为[effective_at,next_effective_at)，边界事件使用新版本。查询按事件时刻切片，返回每段分子/分母、目标版本及预算；禁止整月统一套最后目标。
- 目标变更不改旧sample、旧gate snapshot或旧事故事实。内置目标发布同步当前service字段并提升全局slo_version，使已有许可按既有机制失效；policy_version不混增。
- 既有services写目标仍兼容，但在相同Pilot锁+Repo事务中追加对应目标快照。首次接入仅迁移现有history能证明的时间/配置；没有历史的区间target=null及target_unknown，不把当前配置倒填到建服之前。

建议一个SLI跨目标版本查询返回segments；同一不可变分母/单位的good/total可作事实总计，但不展示虚构的单一target。各段预算=total×(1-target/100)，剩余可为负；跨段合计只在语义相同且窗口范围一致时展示，并标mixed_targets，保留逐段证据。不同SLI/单位绝不相加。

## 3. 窗口与历史解释

- 新版本查询统一输出from/to、timezone、window_mode及as_of，范围采用[start,end)；按完整桶结束时刻选择事实，不能隐式改桶标签。旧实时evaluate的(start,end]保留兼容，并在旧入口标legacy边界，不能把两种输出无说明拼接。
- rolling：固定days×86400秒，非“当地日历日”；查询结束不晚于as_of，按目标生效点分段。
- calendar_month：month=YYYY-MM与显式IANA时区确定本地月初及下月月初，再转UTC；历史整月不按30天近似。本月裁到as_of，未来月份拒绝；覆盖UTC/Asia Shanghai/月末和有夏令时地区23/25小时日。
- 阶段08提供窗口事实与版本预览，不扩大阶段09的日历预算组合/发布准入策略。旧实时status/告警/gate继续既有内置两SLI滚动策略，但明确configuration_basis=current_policy；历史月报使用分段目标，不再把当前目标称为旧期事实。
- draft预览不落库、不触发通知、不创建事故或许可，明确counterfactual=true；没有历史版本时只返回未知或明确请求的反事实结果，不暗中回退为“历史目标”。

## 4. 零流量与未知质量

- missing：没有样本或来源缺失；actual、remaining为null，不报成功。
- insufficient：计数未达min_events；保留真实计数，actual资格为空。
- stale：窗口有样本但末样本超过新鲜度；不算健康。
- zero_traffic：只有可追溯的显式零桶证据时标记；分母0不产生100%成功，不计算burn/remaining。旧source未保存零桶时只能说明“来源报告无数据”，不能据缺失样本反推零请求。
- 原sample无定义引用时继续total>0兼容；新版本化采样可在服务器验证明确definition_ref后接收good=total=0的事实标记。Bearer只在原sample端点允许这一显式引用字段，身份服务/动作不扩权。来源旧profile仍不造零流量样本；如需零桶持久化，使用独立质量事实，不绕过已有去重。
- 来源degraded/paused/blocked/archived继续覆盖实时资格；历史切片显示当时已记录证据，不能用当前健康覆盖旧期。不可恢复的来源历史状态须unknown，不能从当前状态推造过去。

## 5. 拟定接口（会审后实现）

同/api/ext/sre/pilot/前缀：

| 方法/后缀 | 内容 |
|---|---|
| GET sli_definitions | service；定义及语义版本、legacy provenance |
| POST sli_definition | service/sli/kind/numerator/denominator/unit/阈值与说明；定义登记/元数据版本，不原地改语义 |
| GET sli_versions | service/sli；分页目标版本及effective区间 |
| POST sli_target | service/sli/request_id/expected_version/target/min_events/window_days/reason；立即生效 |
| GET sli_history | service/sli/window_mode/days或month/timezone/as_of；分段事实/目标/质量 |
| POST sli_preview | 明确draft target及同查询范围；仅反事实预览，不持久化 |

读沿用ext:read，定义/目标写需ext:admin（不借sre_catalog:manage或sre:*扩大），preview需ext:read；Bearer仍拒绝全部新增管理/查询路由，原sample允许服务器校验的definition_ref扩展字段。新自定义SLI进入定义、计数采样及历史/预览；不自动加入事故策略和发布门槛，阶段09另审。

## 6. 文件责任提案与实现顺序

请经理会审时确认本阶段唯一写入范围，避免#1其他任务重叠：

- 新增 `code/service/sre_sli.py`：定义/目标实体、迁移来源证据、分段聚合、窗口/版本校验。
- 修改 `sre_pilot.py`：路由挂接、内置目标兼容桥、sample绑定、review/preview历史解释；保留既有核心evaluate与事故/任务锁。
- 修改 `sre_sources.py`：仅自定义SLI合法性和服务端事实引用，不改冻结查询、元数据验证、补采或撤销算法；原规则包不改。
- 修改 `sre_collectors.py`：仅sample扩展引用的白名单和服务器校验，不新增Bearer可访问路由。
- 修改 `ext.py`：新读查询参数；`api.py`：preview只读权限及专用路由映射。无iam新增角色、无db表迁移、无web/部署修改。
- 新增 `test_sre_sli.py`、`test_sre_sli_http.py`；必要时调整review旧“当前目标重算”断言，但不删除旧事实测试。

会审通过后：先红灯测试→模块最小实现→兼容桥/真实HTTP→阶段05/06/07及全量回归→提交经理验收；无新代理或QA，不访问生产。

## 7. 必须验证与限制

版本切换前后旧目标不变、同timestamp边界、迟到/重复/乱序、并发expected_version、变更后旧gate拒绝；滚动边界/本地月界/夏令时；零流量/缺失/不足/过期/负预算；custom跨服务/租户与Bearer伪造引用拒绝；预览无通知/事故/配置写入；迁移不发明历史。用固定时钟、临时SQLite及真实环回HTTP，未验证MySQL/TLS/Prometheus/生产继续标明。

经理已批准上述不可变SLI语义、新旧窗口边界说明、当前策略与历史版本分段、零桶证据及自定义SLI不自动加入门槛的阶段边界，并确认指定文件范围；实施及验证结果另交经理独立验收。本设计无生产交付声明。
