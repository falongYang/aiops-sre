# R4 验收报告：主题色 / 版式 / SRE 扩展 / ITSM 服务台

> 日期：2026-12-11 · 基线：`docs/r4-design.md` · 调研：`docs/opensource-benchmark.md` · 审计：`docs/r4-ui-audit.md`
> 结论：**R4.1–R4.4 四包全部交付；Python 全量 671/671；前端 9 个验收脚本全 PASS；ITSM 全链路 HTTP 冒烟通过。**

## 一、交付清单

| 包 | 交付 | 证据 |
|---|---|---|
| R4.1 主题色系统 | ds-tokens.js 11 级色阶派生（brand-50…950）+ on-brand 对比度求解 + 品牌/语义色解耦；theme-panel RGB 滑杆 + 色阶预览 + 对比度提示；37+ 前端文件品牌令牌化（.wb/.an/.hp/.rc 作用域变量、--g2/--green2 次级色、CMDB 主题桥、能力页 v2 组件、共享/大屏壳） | `ui-r4-theme.cjs` 36 断言 PASS；旧品牌绿硬编码清零（语义色豁免） |
| R4.2 版式去留白 | 版式令牌（--ds-content-max/pad-x/reading/form/grid-gap）；v2-wrap 去 1560 固定宽（7 能力页）、sre-pilot 流式、share-view min(1440,100%)、cmdb split 1280 单列 | `ui-r4-layout.cjs` 16 断言 PASS |
| R4.3 SRE 扩展 | `sre_ext.py`（1653 行）：SEV1-4 严重度矩阵（16 格可覆盖）、多级升级策略（steps/ack/幂等 tick）、服务目录聚合、SLO 卡片、复盘模板/from_ticket、workbench cards；`sre-console.html/js/css`（五分区） | `test_sre_ext.py` 14 + `test_sre_ext_http.py`；`test_sre_console_dom.cjs` 12 断言 |
| R4.4 ITSM 服务台 | `itsm.py`（1705 行）：四类型工单/优先级矩阵/队列/SLA 工作日历倒计时（暂停/顺延/breach 幂等）/状态机/时间线/CSAT/统计/旧数据迁移；`itsm-console.html/js/css`（四 tab + 详情抽屉 + SLA 双倒计时 + FormEngine 类型联动）；告警→工单、CMDB/知识/值班/工作台四向融合 | `test_itsm.py` 31 + `test_itsm_http.py`；`test_itsm_console_dom.cjs` 15 断言 |
| 平台集成 | ext.py 服务注册/分派/tick/工作台块；api.py 两条静态路由；iam.py ITSM 菜单 + SRE 子项 + itsm:view/manage；views.py 视图映射；ext_v3.py 告警转 ITSM；ops-console SRE 组；workbench 卡片 | `test_d08_menu_full_covers_menu` 等既有断言不回归 |

## 二、验收结果（实测）

```bash
cd code && python3 -m compileall -q service        # 零输出
cd code && python3 -m unittest discover tests      # Ran 671 tests — OK（基线 663 + HTTP 契约 8）
for f in code/web/*.js; do node --check "$f"; done # 全过
# 前端脚本 9/9 PASS（93 R3 断言 + 36+16 R4 + 15+12 控制台 DOM）
```

**HTTP 冒烟（PORT=8112 独立临时库）**：
- GET meta/tickets/stats/queue/sla、SRE matrix/catalog/slo/escalation 全 200
- POST severity/classify → SEV1（5/15min）✓
- ITSM 全链路 200：创建（incident 必填 system/impact_scope 校验生效）→ 开始处理 → 公开评论 → 值班主任分派 → 解决 → 关闭 → CSAT 5 星 → 统计/详情
- /itsm-console、/sre-console 静态页与 JS 200

## 三、设计偏差登记

1. ITSM/SRE 新表由各自 `ensure()` 幂等自建（保持并行开发文件独占）；`db.py` 同步补齐 9 张表 DDL 供初始化路径使用。
2. `sre_ext.py` 增加 `POST /api/ext/sre/escalation/start`（E 代理发现的 HTTP 启动缺口）；无匹配策略返回业务 404。
3. `escalation/ack` 的当值校验在服务层二次校验（接口层 ext:read）。
4. CMDB/大屏（bizops-ops-bigscreen）按设计豁免固定视觉语言。

## 四、遗留（P2，后续轮次）

- 工单附件实体上传（当前附件以描述/链接表达）；审批流引擎；问题/变更高级工作流
- 服务目录 N+1 读放大优化；复盘模板用户上下文透传
- 大屏固定品牌色按设计预期保留
