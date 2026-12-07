# 阶段06：采集任务与补采治理

2026-12-04，工单 #12。保留已有来源/闭桶/事务/身份能力，仅补任务治理；无web或部署脚本修改，无生产访问或新代理。设计与步骤见 [增量计划](superpowers/plans/2026-12-04-sre-collection-governance.md)。

## 接口与权限

所有路径以 `/api/ext/sre/pilot/` 为前缀；租户来自会话，服务必须已在本租户登记。

| 方法/后缀 | 请求 | 权限及返回 |
|---|---|---|
| GET observation_tasks | ?service=checkout | ext:read或sre_health:read；tasks列表，无查询/环境值/凭据 |
| POST observation_control | service、source、operation=pause/resume/cancel_backfill | ext:admin或sre_source:configure；返回任务投影 |
| POST observation_backfill | service、source、event_id、from、to | ext:admin或sre_source:configure；返回登记的补采实体，不立即发上游请求 |

Bearer仍只允许原sample/observation_collect/observation_health三条白名单；不能访问任务管理或登记补采，也不能给observation_collect增加from/to。拥有collect的身份可推进管理员已登记的任务，最终事务继续复查授权；撤销/轮换/范围收窄仍立即生效。普通collect细分权限没有额外获得任务管理能力。

例如登记一个十桶、每桶60秒的补采，from/to须由运维计算为真实保留内且已结算的桶时刻：

```json
{"service":"checkout","source":"prom","event_id":"replay-window-001","from":1796255400,"to":1796255940}
```

该固定日期示例仅说明格式，不应在其他时间直接提交。非法/超界请求返回400；同ID同范围在范围仍有效时返回原任务，不重开已完成任务；同ID改范围拒绝。一个来源同时仅一个活动补采，完成或cancel_backfill后才可登记新ID。取消保留已写数据与历史任务，不删除样本。

## 状态、限制与恢复

来源.task保存generation、run_id、paused、failure_count及backfill_id；任务投影另带source/service、next_due和backfill详情。waiting/running/backoff/paused/blocked/disabled明确分开；running到期投影为waiting及run_due_recheck，表示需重查，不断言进程已崩溃。next_due仍决定实际运行时间，同来源互斥保护在途请求。

每轮上限10桶，显式任务上限100桶（端点均包含），step为来源已冻结桶步长；from/to只能整数且step对齐，from不早于now-90天，to不晚于floor((now-settle)/step)*step。过期请求拒绝，等待中任务过期转blocked，不悄悄转为普通采集。普通cursor若缺失的下一桶已经超保留期，也以history_gap阻塞、不发上游请求、不跳到最新桶。

普通cursor维持原重叠回读与稳定事件ID去重；补采使用独立cursor，不倒退/改写普通cursor。每个成功批次的样本、来源健康/累计数、任务进度与attempt同事务提交。失败不推进补采cursor；进程重启保留running及next_due，到期重读未完成批次，样本不会双计数。来源任务元数据复用现有ext_entities，不新增数据库迁移。

跨轮失败退避为min(step×2^(连续失败数-1),max(step,3600))秒；首次仍一个step，成功重置。每查询已有max_attempts及超时保留，包括严格profile计数与元数据查询。暂停、恢复、取消或登记任务都不清空next_due。每租户每次tick最多执行2个到期来源，按到期时间及ID排序；不循环清空历史队列，补采多批需跨轮运行，不能承诺立即补完。单次tick整体耗时仍受各来源查询时间影响，非实时调度保证。

pause无需重发/改变来源口径，也可在上游请求在途时执行。控制变化增加generation，最终同锁事务校验generation/run_id；旧运行结果拒绝提交，已经发出的只读网络无法撤回，网络前已授权last_attempt/next_due保留。暂停显示来源degraded/paused，不能误报健康。网络始终在全局Pilot锁和事务之外，暂停和读取不会等上游完成。

历史保留外的缺口不能通过本阶段API“确认后自动跳过”。取消过期补采只取消该任务；若普通cursor也过期，其history_gap仍阻塞。需要后续经批准的数据迁移/缺口处置方案，不靠SQL删除cursor或伪造已补齐状态。来源健康为最新观测质量，补采是否完成以backfill.status为准。

## 实际文件与验证

新增service/sre_collection_tasks.py集中状态/校验/事务控制；sre_sources.py整合批次、退避、暂停与最终校验；sre_pilot.py分派及api.py权限映射。新增test_sre_collection_tasks.py，原test_sre_sources.py的连续非法URL用例按持久化next_due推进时钟，保留全部拒绝断言。

```sh
PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -p test_sre_collection_tasks.py -v
PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -v
git diff --check
```

初始新测试实际观察到未知接口、缺任务字段、过期cursor仍请求近端等红灯；实现后定位并修正HTTP GET入口注入空month/source/from/to与只读任务参数校验不匹配，另外修正新测试缺少来源环境变量导致未发HTTP的测试设置。第一轮全量117项含2失败，未掩盖；修复后中间全量121项通过38.006秒。新增退避上限和中断状态恢复用例后，任务定向12项通过6.775秒；最新全量结果以本节追加为准。

固定时钟/临时SQLite，真实本机上游HTTP覆盖断网（连接拒绝）到期恢复、10桶批次、100桶任务、90天边界、队列重启、重复任务/事件、限频/3600秒上限、两来源tick预算。真实平台HTTP覆盖权限、Bear​​er额外参数拒绝、暂停在途补采/撤销在途身份，期间GET status可响应，最终无样本/完成attempt/补采cursor写入且限频保留。running重启用例通过持久化中断状态模拟崩溃，不冒充真实故障断电测试。

最终全量123项通过，39.764秒，退出0；开启ResourceWarning的当次输出无该警告，可选客户端缺失提示不代表相应外部能力通过。语法编译与git diff --check通过。阶段05的14项身份HTTP回归、来源/闭桶及事务/拓扑旧测试均包含在本次全量中，没有跳过以掩盖失败。

### 阶段07稳定代码后的独立兼容附记

2026-12-04收到目录实现稳定通知后，仅做必要独立增量：`PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -p 'test_sre_catalog*.py' -v`，目录10项及真实平台HTTP4项共14项通过，2.517秒，退出0；阶段06任务定向命令12项通过，7.013秒，退出0。本次两组输出无ResourceWarning，diff检查通过，未修改service或重跑全部137项。

真实HTTP在途补采中归档服务，最终拒绝写样本/attempt/cursor；已有source enabled、身份绑定、job及任务generation/run_id不级联改写，public派生archived状态。归档后任务state=archived，resume或新增backfill拒绝；原历史可读。该项证明本地归档与任务相互作用，不表示真实MySQL/生产已通过。后端报告的全量137项53.005秒通过属于同事证据，不替代本节独立14+12项结果；原阶段06全量123保留为历史快照。

## 边界、观察与回退

沿用单进程/同锁域限制；真实MySQL、跨主机多副本、PromQL引擎、TLS/生产网络及真实长期补采压测未执行。本地HTTP是协议测试，不是业务Prometheus采样。没有新增线程调度器、外部资源或云费用，未部署、无线上停机。

发布后观察task.state/failure_count/next_due、补采cursor/status、health.errors及history_gap；失败先暂停并保留记录，不通过不停恢复来绕过退避。回退旧代码前停止采集、备份数据库和任务元数据；旧版本不识别task暂停或补采，会忽略这些控制，必须同时将来源完整配置enabled=false后再回退。恢复任务记录不等于恢复错误样本，不能直接删除历史或倒退普通cursor。工单由经理独立验收后关闭。
