# UI 体验升级 T1–T5 验收走查清单

> 阶段：T1 主题与偏好基座 → T2 统一下钻契约 → T3 配置灵活度 → T4 业务流程交互 → T5 版式与打磨
> 基线设计：`docs/前端体验升级设计与开发计划.md`
> 验收日期：2026-12-10 · 提交序列：`4d4ed84`(T1) → `df78bfc`(T2) → `e273aab`(T3) → `b2ab52b`(T4) → T5（本次）

## 一、逐阶段验收结论

### T1 主题与偏好基座 ✅
| 验收项 | 结论 | 证据 |
|---|---|---|
| user_prefs 存储 + /api/prefs | 通过 | `tests.test_ui_upgrade.UserPrefsRepoTests` 2 测试（双后端 upsert/隔离/重开保持） |
| 8 套预设主题 + RGB 自由调节 | 通过 | `ds-tokens.js` PRESETS（DesignTokenConsistencyTests 断言 ≥6 套且 hex 合法） |
| 主题链路（mode/brand/broadcast/深链） | 通过 | app.js applyThemeUI/broadcastTheme/`?theme=` 深链；theme-panel.js 外观抽屉 |

### T2 统一下钻契约 ✅
| 验收项 | 结论 | 证据 |
|---|---|---|
| summary 卡 drill 覆盖率 100% | 通过 | views.py 122 处显式 drill；76 张 TableView 卡 = 42 显式 + 34 显式 null + 0 missing（/tmp/drill_verify.py HTTP 遍历断言） |
| DrillSpec={module,sub,params} 端到端 | 通过 | DrillContractTests 4 测试 + FrontendDrillContractTests 2 静态断言 |
| drillmap 接口 | 通过 | `/api/ext/catalog/drillmap`（entries 100 / aliases 45 / titles 100） |
| hash 深链 + popstate 历史栈 + 面包屑参数 | 通过 | app.js parseHash/hashOf/pushState；crumb-params chips |
| 大屏面板下钻（设计器开关，默认关） | 通过 | screen-common.js normDrill/navigateDrill；builder drill-cfg |

### T3 配置灵活度 ✅
| 验收项 | 结论 | 证据 |
|---|---|---|
| FormEngine 类型全集（12 类）+ 校验 + when 联动 + 三档模式 | 通过 | `form-engine.js`；FormEngineStaticTests 5 断言 |
| 三套历史表单统一渲染（门户/能力页/CMDB） | 通过 | app.js openForm、ops-console.js openForm、cmdb-console.js modal 全部走 FormEngine |
| 18 类配置经统一渲染器编辑 + JSON 校验 + 失败保留输入 | 通过 | 配置中心 meta.fields → FormEngine；openForm 提交失败不关弹窗 |
| 版本历史 / diff / 回滚 | 通过 | ConfigCenterT3Tests：编辑自动快照（每对象 20 份）、字段级 diff（排除系统元数据）、回滚先快照当前值；HTTP 冒烟全链路 |
| 配置模板 + 批量导入导出 | 通过 | 行级存模板/模板管理/从模板预填新建；导出 JSON / 导入逐项校验合并 |
| fe-* 样式随引擎幂等注入 | 通过 | form-engine.js 注入（portal/ops-console/cmdb-console 三页引入即生效） |

### T4 业务流程交互 ✅
| 验收项 | 结论 | 证据 |
|---|---|---|
| 处置向导五步闭环（每步可跳过） | 通过 | alert-console：认领/指派→根因确认→抑制同类→转工单→标记恢复；WZ_STEPS + data-wz="skip"；失败不推进可重试 |
| 向导全链路复用既有接口 | 通过 | `/api/ext/v3/alert/action`（claim/assign/note/silence/ticket/resolve）冒烟 6 步全通（状态→已恢复，时间线 9 条） |
| 状态机节点条（wz-steps.js） | 通过 | WZ.steps/WZ.flow 双用；工单行内「待处理→处理中→已恢复→已关闭」 |
| 工单「来源告警」回链 | 通过 | ticket-list 行 alert_id 按钮 → ops:navigate 桥 → 告警处置台 360 |
| 值班工作台（以人为中心聚合） | 通过 | workbench.py `_wb_oncall`（当值主/备、班次至、待办、燃尽风险、簇）+ workbench.js「我的值班」卡三格直达 |
| 批量操作进度 + 失败可重试 | 通过 | alert-console batchRun（受限并发 3、逐条进度、failed 收集）；`test_batch_limited_concurrency_and_progress` |

### T5 版式与打磨 ✅（核心子集）
| 验收项 | 结论 | 证据 |
|---|---|---|
| SVG sprite 扩全集 | 通过 | icons.js 26 图标（UI 基础 + 运维域：alert/server/db/chart/user 等） |
| 新增改动处 emoji → SVG 迁移 | 通过 | alert-console 向导/批量按钮、ops-console 回链按钮（DS.icon 带 emoji 回退） |
| 全视图回归 | 通过 | 610 全量测试（约 137s）；全 JS `node --check`；`compileall` 零告警 |

## 二、整体回归证据

```bash
cd code
python3 -m compileall -q service                     # OK
python3 -m unittest discover tests                   # Ran 610 tests — OK
python3 -m unittest tests.test_ui_upgrade            # Ran 26 tests — OK（T1–T4 契约断言）
for f in web/*.js; do node --check "$f"; done        # OK
# HTTP 视图遍历（独立临时库冒烟，PORT=8112）
# /api/ext/config/*（版本/模板/导入导出）+ v3 alert 五步 + workbench oncall：全通
```

## 三、已知边界与后续项

- 别名层映射表（T5.1「组件别名层」）：R2 已完成按钮/表格/徽标权威类名收敛，本轮新增代码零旧类名；完整 alias 映射表留待后续 T5.1 全量落图。
- 存量 emoji 图标按「改动处迁移」策略执行（icons.js 26 图标已就绪），未做全页一次性替换。
- 向导「根因确认」步依赖 RCA_RULES 启发式与大模型分析页；根因为空时该步提示可跳过。
- 批量处置当前覆盖认领/静默两类高频动作；批量转工单/批量恢复按需扩展（batchRun 已预留并发与失败收集）。
