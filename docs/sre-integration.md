# SRE 试点接入

所有路径以 `/api/ext/sre/pilot/` 开头。使用门户会话，读取需要 `ext:read`，写入需要 `ext:admin`。服务 ID 在租户内唯一，建议使用包含环境的稳定值，例如 `checkout-prod`。事件来源应在部署中绑定可信采集器及独立凭据。

| 操作 | 方法与后缀 | 数据 |
|---|---|---|
| 服务登记 | POST services | service、name、owner、environment、primary、backup，及可选 availability、latency、days、min_events、escalate_seconds、dependencies、cmdb_ref |
| 记录 SLI | POST sample | service、source、event_id、ts、sli（availability 或 latency）、good、total |
| 记录发布 | POST deployment | service、source、event_id、ts、version、failed，及可选 lead_seconds、recovery_seconds |
| 发布准入评估 | POST deployment_check | service、source、event_id、version；返回 allowed、decision、reasons、id、expires_at、slo_version、policy_version |
| 查询准入记录 | GET deployment_checks | 查询参数 service |
| 记录证据 | POST evidence | service、source、event_id、ts、kind（log、trace、change 或 metric）、summary、reference |
| 事故状态更新 | POST incident | service、ref、state、note。关闭需补充 owner、action、due |
| 复盘销项 | POST action_complete | service、ref、note |
| 增加整改项 | POST action_add | service、ref、action_id、owner、action、due |
| 增加时间线备注 | POST timeline | service、ref、event_id、note |
| 查询当前值班路由 | GET oncall | 查询参数 service |
| 发布结果补录 | POST deployment_outcome | service、source、event_id、可选 recovery_seconds |
| 执行诊断 | POST run | service、playbook（collect_diagnostics）、可选事故 ref |
| 手动求值 | POST evaluate | service。服务也会按后台周期求值 |
| 列出服务 | GET services | 无 |
| 查询 | GET status、incidents、delivery、diagnosis 或 runs | 查询参数 service |

时间均为 Unix 秒。采集端对同一个服务、来源和事件 ID 重试时应发送相同内容。可用性通常按成功请求数除以有效请求总数。延迟 SLI 由采集端按服务商定的阈值统计达标事件数。预算根据滚动窗口内的事件数计算。试点单服务单查询窗口支持 300,000 条 SLI 样本记录，长窗口可以由采集端先聚合短批次。

准入评估为 `evaluation_only`，不执行发布。记录绑定会话租户、服务、发布版本、SLO 版本及策略版本，300 秒有效；相同 source/event_id 重试返回原记录，不续期。新发布记录可传 `gate_id` 引用许可，版本不符、过期或配置版本变化会拒绝；不传时仅导入事件。`deployment` 的 `execution_mode=event_import` 不能作为真实 CI/CD 发布完成的证据。

事故更新、整改与备注可带 `expected_version`；发生冲突返回 400 和刷新提示。多行动项销项须指定 `action_id`，以免完成错误项目。`timeline` 使用事件 ID 去重；`run` 可提供 source/event_id 对同一事故诊断去重，返回 `execution_mode=read_only` 和状态，不执行生产写操作。以上新增能力的接口验证结果与界面接入边界见 [集成验证记录](sre-delivery-verification.md)。

`code/sre_probe.py` 可定期运行，对真实 HTTP 端点提交可用性及延迟观测。通过受限配置提供 `OPS_SRE_USER` 和 `OPS_SRE_PASSWORD`。例如：

```sh
python3 code/sre_probe.py --platform http://127.0.0.1:18080 --service checkout-prod \
  --url https://checkout.example.com/health --latency-ms 500
```

通知由部署环境设置 `OPS_SRE_WEBHOOK_URL`，要求 HTTPS。接收方按 recipient 路由，按 delivery_id 去重。2xx 表示 webhook 已接收。值班员通过事故状态更新确认处理。未配置时执行记录显示 unconfigured。

发布建议使用错误预算和最近数据新鲜度。DORA 统计使用独立发布事件和发布失败后的恢复时间。发布原始事件保持不可变，发布失败及恢复时长可按原服务、来源和事件 ID 补录。相同补录可重试。

只读诊断输出目标服务及其直接依赖最近 6 小时的观测和发布证据，按时间顺序组织，保存执行者与结果。接入业务告警渠道、CI/CD 和历史真实事故回放需要部署环境提供相应数据源。

SLO 状态同时返回数据质量、滚动日窗口样本数与达标率、坏事件数和预算事件数。事故诊断在事故开始前后一小时查找证据，并保存证据窗口和结果。

## 可靠性月度复盘

`GET /api/ext/sre/pilot/review?service=checkout-prod&month=2026-11` 返回该租户服务的 SLI、事故耗时、发布效能及期末待办。月份以 UTC 为准，省略时取当前月。缺少足够样本时达标率为空，计数仍返回。历史目标按当前配置复算，发布结果和整改状态按期末已记录事件计算。
