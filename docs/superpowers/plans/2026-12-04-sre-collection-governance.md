# 阶段06采集任务增量计划

按 superpowers:writing-plans 编写，当前代理内联执行，不新增代理。设计依据为阶段06委派doc-1及30阶段计划。

目标：已有来源采集增加可解释的持久化任务、暂停、退避和受控补采，保持Bearer撤销及单进程边界。Python标准库与现有SQLite/Repository，不改web/部署。

## 接口与数据

- POST observation_control {service,source,operation:pause|resume|cancel_backfill}：管理员控制任务，取消补采用于解除失败/过期任务但不删除数据。
- POST observation_backfill {service,source,event_id,from,to}：幂等登记显式任务，最多100个对齐桶，区间在90天内且不超结算末端；每来源同时一个活动补采。相同ID不同范围拒绝，已完成ID不会重启任务。
- GET observation_tasks?service=...：无秘密任务投影；管理写需ext:admin或sre_source:configure，读需ext:read或sre_health:read。Bearer不得管理任务或改变from/to；仅推进已获批准任务。
- source.task保存generation、state、paused、failure_count、run_id及活动backfill引用；独立observation_backfill实体保存范围/进度/请求ID，保留幂等历史。
- 每次最多10桶，每来源按next_due限频；跨轮失败step指数退避，上限max(step,3600)，成功重置。每租户tick最多2来源，按到期时间排序。网络保持锁与事务外。
- 自动cursor缺失历史越过保留窗口则history_gap阻塞，不跳近端；管理员可受控补采保留内区间，但不伪造保留外完整性。显式补采不倒退普通cursor。
- 暂停/取消增generation，最终同锁事务复查；在途网络不可撤回、限频保留，禁止旧任务最终提交。重启running保留next_due，到期可重读，样本幂等。

## 执行步骤

- [x] 新增test_sre_collection_tasks.py，先观察未知接口/退避/过期跳窗等红灯；固定时钟、真实环回HTTP，不使用生产。
- [x] 新增sre_collection_tasks.py集中校验与投影，sre_sources整合状态和执行，api新增细分权限映射；保持sre_collectors白名单不扩张。
- [x] 针对暂停在途/重启/断网恢复/重复/边界与10/100/2限额验证，修复失败根因。
- [x] 来源、规则、持久化、身份相关回归及最终全量；无无条件跳过，未运行真实MySQL/TLS/生产仍明确标注。
- [x] 交付证据、回退与真实/模拟边界，提交经理独立验收，不自行关闭工单。
