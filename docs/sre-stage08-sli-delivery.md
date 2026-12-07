# 阶段08：SLI定义、目标版本与历史窗口交付

2026-12-06，工单 #14。设计已由经理批准，实施仅在指定后端薄接线及新增模块/测试内完成；不改catalog/db/iam/web/部署或阶段09组合策略。设计见 [批准基线](superpowers/plans/2026-12-06-sre-sli-version-design.md)。本报告不表示生产已部署。

## 实际接口

统一前缀 `/api/ext/sre/pilot/`；服务/租户取已验证会话，读ext:read，定义/目标管理写ext:admin，preview为读权限。目录管理权限和旧sre:*不自动扩大权限。Bearer拒绝所有新增路由，只在原sample白名单中增加服务器校验的definition_ref字段。

| 方法/后缀 | 主要字段/返回 |
|---|---|
| GET sli_definitions | service；返回definitions；提供sli时返回该SLI定义修订revisions，limit/cursor分页及legacy_definition |
| POST sli_definition | service、sli、kind、name、numerator、denominator、unit、description、expected_version；latency另需threshold_ms；返回definition_ref |
| GET sli_versions | service、sli、limit/cursor；版本、effective_at/effective_to，next_cursor |
| POST sli_target | service、sli、request_id、expected_version、target、min_events、window_days、reason；返回不可变目标版本，重复请求replayed=true |
| GET sli_history | service、sli、window_mode=rolling/calendar_month、as_of；rolling用days，calendar用month及显式IANA timezone |
| POST sli_preview | 相同窗口及显式draft target/min_events；返回counterfactual=true，无持久化/通知/事故/许可/审计写入 |

历史和预览返回segments、summary、mixed_targets、definitions_comparable、interval、configuration_basis、qualification=facts_only。目标或定义无法确定时不拿当前配置倒填过去；source_quality_basis=historical_unknown，不用当前来源状态推造过去。

## 定义、采样和版本

内置availability分子为成功有效请求、分母为全部有效请求，单位request；latency分子为阈值内请求，分母为同一有效请求集合，单位request、阈值ms；custom_count使用custom.*稳定标识，明确计数分子/分母和如job的单位。不接受rate、percentage、时间单位冒充事件计数；实际业务谓词正确性仍需接入方验证。

每服务至多16个定义（含两个内置）。语义字段kind/numerator/denominator/unit/threshold_ms不可原地改，变化要新SLI ID；name/description的版本快照独立保留。API的kind是语义类型，内部实体kind仍使用原pilot命名空间，避免覆盖。GET返回的definition_ref指向不可变修订，不指向可变当前指针；客户端可重读后提交。

样本good/total必须有限非负整数且good<=total<=10^9；旧无引用sample仍total>0，显式已登记definition_ref才可记录0/0。服务器按事件ts选择定义及target_ref，拒绝其他租户/服务、错误版本或布尔版本引用。迟到/重试不换成接收时刻新版本；旧记录不会批量补写引用。pull仍不虚构零桶样本，自定义定义之前的历史桶整批拒绝并以definition_unknown记录来源降级，结算/限频/最终授权检查保持。

目标用服务端当前时刻立即生效，禁止客户端回填或未来发布；expected_version防覆盖，request_id同内容重试返回原版本且不重复审计，不同内容409。生效区间[effective_at,next_effective_at)，切换边界属于新目标。显式目标不允许同一生效时刻歧义发布。

内置目标发布同步现有service字段，并在同一事务提升全局slo_version，旧gate失效；共享days/min_events变化会同步两内置目标快照，避免旧入口口径漂移。旧services更新同锁/同事务桥接目标历史，失败全部回滚；同时间旧接口兼容更新如造成歧义会明确unknown，不悄悄套新目标。首次从legacy未知语义登记内置明确语义时，也保守使旧许可失效；已有定义纯元数据修订不改语义。

实际service.history有证据的目标转成不可变版本；没有历史的区间target/min_events=null及target_unknown。旧延迟阈值不补造，未知旧定义与新阈值不混为可比较预算；实时status也不能将此情况判为fresh。新定义/目标实体复用ext_entities，无数据库表迁移。

## 窗口和质量

新历史统一[start,end)，rolling为days×86400秒；calendar_month按显式时区本地月初转UTC，下月月初作上界，当前月裁至as_of，未来月份拒绝。已验证上海与纽约月界、春秋夏令时长度，不用30天近似日历月。

跨目标版本逐段保留分子分母、目标、最少样本及预算；仅语义一致的段汇总预算。多版本不提供虚构的单一目标，未知历史不借当前min_events恢复资格；分母零返回zero_traffic且actual/remaining为空，无样本missing、低样本insufficient、过期stale、不同定义definition_mismatch。负预算保留，不裁零；不同SLI单位不相加。

旧实时status/告警/gate仍是两内置SLI当前滚动策略，明确current_policy和旧(start,end]边界；自定义SLI只进入定义/采样/历史/预览，不自动加入发布门槛。旧review改用事件时间segments；旧preview保留边界但按版本解释，并不再返回按最后目标重算的burn。当前来源降级/归档或定义不合格仍不能被preview覆盖为fresh。

## 文件与验证

新增 `code/service/sre_sli.py`、`code/tests/test_sre_sli.py`、`code/tests/test_sre_sli_http.py`；薄接线仅 `sre_pilot.py`、`sre_sources.py`、`sre_collectors.py`、`ext.py`、`api.py`。source仍每来源最多两个SLI查询，不因新增定义扩大单来源查询/重试预算。原阶段01–07文件成果保留，不把整个未提交工作区都归为本阶段新写。

```sh
PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -p 'test_sre_sli*.py' -v
PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -v
git diff --check
```

最终专项24项通过，3.181秒，退出0；最终全量161项通过，44.903秒，退出0，两次开启ResourceWarning的输出计数均为0，保留可选客户端缺失提示的环境边界。diff及指定文件语法检查通过。本地固定时钟、临时SQLite及真实环回HTTP：并发发布1成功/1冲突、幂等重放、权限与跨租户、Bearer零桶引用、预览包括审计在内无写入、custom来源实际HTTP。单测覆盖版本切换旧事实不改、迟到/边界、未知历史/当前min隔离、DST、负预算、未知定义不混算、失败原子回滚、16定义上限/非法单位及输入；上海/UTC月初月末使用真实临时计数事实验证入选差异，而非只算窗口长度。没有访问生产或真实上游；故障注入用于验证事务，不冒充真实数据库故障测试。

红灯历史包含缺接口、旧preview最后目标重算、未知阈值错误汇总fresh、当前来源降级被preview覆盖、旧gate在首次语义登记后仍可用、GET定义引用指针错误、未知历史借新min_events、非计数单位和缺日历时区等；均先复现后修正。中间全量149/153通过仅为当时快照，最终全量另附，不能用历史数字替代。

最终验证文件SHA256：

| 文件 | SHA256 |
|---|---|
| code/service/sre_sli.py | bd3e7392b9e22272230a178aa3b60f9b38a503641c9abf9651d2fdda7145845a |
| code/tests/test_sre_sli.py | dc566b2ab7d89ecbf7792f99099c42423b6f30aa7b8ccfd35c040cfd025ddfc4 |
| code/tests/test_sre_sli_http.py | b4ad8b02ba7acb2ae4d30cbd3253f466b15b4f65df3d276df768299bc0f16a5a |

工作区未提交，尚未发布或重建正式dist；这些哈希定位本次源码验证，不冒充已发布包。

## 待跟进与回退

已向经理登记旧前端兼容风险：月报仍写“按当前SLO复算”，并直接budget_events.toFixed；未知目标/定义返回null时需前端做空值和版本展示。当前status在定义不合格时同样可能budget_events=null。本委派禁止改web，因此没有掩盖null为0或重算预算，也不宣称页面验收完成。应先补前端兼容再面向用户发布。

真实MySQL、Prometheus/PromQL、TLS、生产身份、跨进程/主机、长期规模压测仍未验证；版本记录保留受既有10000实体可靠读取上限约束。历史源健康缺证据标unknown。阶段09组合/日历准入、前端定义编辑与版本展示未在本阶段实现。

回退前停采并备份服务配置/定义/目标/请求记录和样本；旧版本不认识custom SLI、零桶和历史引用，不能直接复用新数据宣称兼容。先在副本验证旧版，必要时恢复匹配备份并明确恢复点损失；不要删除新版本记录或恢复旧gate来绕过资格校验。发布后观察target_unknown/definition_mismatch、定义引用拒绝、source definition_unknown、旧许可失效及空预算渲染。本次无部署、无线上停机和云费用，待经理独立验收，不自行关闭工单。
