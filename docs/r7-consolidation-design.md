# R7 通用智能运维工具：链路贯通与资产收敛

依据产品审计（后端 192+ 路由 / 18 Mixin / 9+ 工具重复；前端 19 页 / esc×21 / http×10 / toast×8），
本轮聚焦四项可落地收敛，**不破坏 910 测试基线**。

## A 批：告警治理链路贯通（核心功能修复）

**问题**：`alert_push`（ext_alert.py:147）直落 `ext_alert_events`，**绕过** alertgov 治理管道；
`IngestService.ingest`（ingest_ext.py:314）调 `gov.process` 但**不落表**（数据断头）；
静默双表（engine `silences` vs `silence_rules`）互不相通。

**改造**（ext_alert.py + alertgov.py + ingest_ext.py）：

1. `alert_push` 逐条过 `platform.alertgov.process`（动态探测，无 alertgov 时走旧路径）：
   - `silenced` → 不落表、不通知（丢弃计数）
   - `compressed` → **仍落表**（labels 带 `compress_group`/`gov` 标记），**跳过通知扇出**（通知去重）
   - 通过 → 落表（labels 带 `assurance`/`rca` 标记）+ notify.on_alert + sre_auto_on_alert（钩子保留）
   - 治理异常 → 整批回退旧直落路径（主链可用性优先）
2. `IngestService.ingest`：`gov.process` 放行后把 normalized 落 `ext_alert_events`
   （字段映射 id/ts/source=channel_key/system/rule→fingerprint/level→level_final/title/message/labels），
   silenced/compressed 同 A1 语义。
3. `alertgov._silence_hit` 合并判定两张表：`silence_rules` + engine `silences`
   （db silences 列：id/tenant/sys/level/start_ts/end_ts/reason/created——先读 db.py 确认），
   任一命中即静默；alert-console 创建的静默在治理管道同步生效。
4. `sev_norm` 权威版 = alertgov.py（21 项），ingest_ext.py 改 `from service.alertgov import sev_norm`
   （纯函数引用，解除 16 项旧映射）。

**测试**：test_gov_pipeline.py（新）≥15 断言：push→治理贯通（silenced 不落表/compressed 落表带标记/
通知去重）、ingest→落表、双静默表合并命中、异常回退；test_alertgov.py/test_ingest_ext.py 增补。

## B 批：后端工具层收敛 common.py

**问题**：`_fmt`×9、`_now`×10、`_j`×8、`_clamp`×6 各自为政；NotifyService/TicketWorkflow
在 server.py:140-142 与 ext.py:62-63 **双实例**。

**改造**：
1. 新建 `service/common.py`：`now_ts()` / `fmt_ts(v)`（YYYY-MM-DD HH:MM:SS，兼容 str/float/None）/
   `jload(s, default)` / `jdumps(v)` / `clamp(v, lo, hi, default)`——单一实现。
2. 替换（**别名法最小 diff**，不改调用点）：itsm.py / sre_ext.py / assurance.py / security_ext.py
   的本地 `_now/_fmt/_fmt_ts/_j/_clamp` 改为 `from service.common import ...` 别名；
   **不动** alertgov.py / ingest_ext.py（A 批领地）。
3. server.py 删除本地 NotifyService/TicketWorkflow 实例化，复用 `ext_svc.notify` / `ext_svc.tickets`
   （server.py:140-142 与 ext.py:62-63 对齐为单实例）。

**测试**：test_common.py（新）≥12 断言（fmt_ts 边界：None/str/float/int、jload 容错、clamp）。

## C 批：前端工具层收敛 ops-kit.js

**问题**：esc×21、http 封装×10、toast×8 DOM、fmtTime×6；ops-console.js `R["sys-console"]` 双定义。

**改造**：
1. 新建 `web/ops-kit.js`：`window.OpsKit = {esc, http, toast, fmtTime, $, $$, debounce}`
   （esc 单实现；http 带统一错误 toast 可关；toast 单 DOM；fmtTime 兼容 s/m/h/d 相对时间）。
2. 引入 + 替换（**本地名指向 OpsKit**，如 `var esc = OpsKit.esc`，删本地实现体）：
   ops-console.js / itsm-console.js / cmdb-console.js / console-ext.js / v2.js；
   对应 html（ops-console.html / itsm-console.html / cmdb-console.html / 各独立页若引 v2.js）
   在自身脚本前加 `<script src="ops-kit.js"></script>`。
   toast DOM 收敛：删除各页 `#toast` 专有实现，改 OpsKit.toast（样式沿用 ops-ui 风格）。
3. ops-console.js `R["sys-console"]` 双定义：删 :1796 legacy 定义，保留 :1968 包装版。
4. **不动**：app.js / ops-ui.js / ui-kit.js / platform-polish.js（门户体系复杂，记录遗留）；
   **不动** sre-console.js / telecom-console.html（D 批领地）。

**测试**：test_ops_kit_dom.cjs（新）≥12 断言（esc XSS 向量/http mock/toast DOM/fmtTime）；
全量 node --check。

## D 批：FormEngine 收敛 + 孤儿处置

**问题**：sre-console.js:1424 / telecom-console.html:1302 手写表单弹窗（itsm 已示范 FormEngine 路线）；
孤儿：dashboard-view.html（有路由无入口）、sre-knowledge.js / sre-toil.js（无页面引用）。

**改造**：
1. sre-console.html 引 form-engine.js + ops-kit.js；sre-console.js `openModal` 手写表单改
   `FormEngine.render`（schema 化：severity matrix / escalation policy / service card / postmortem
   template 的表单逐个迁移），本地 esc/http/toast/fmt 收敛到 OpsKit。
2. telecom-console.html 引 form-engine.js + ops-kit.js；内嵌 `openModal` 改 FormEngine
   （新建重保/静默规则/通道/备注表单），esc/http/toast 收敛 OpsKit。
3. 孤儿处置：
   - dashboard-view.html：顶部加 deprecated 横幅「该预览页已由 /screen-view 取代」+ 跳转按钮（保留兜底不删）。
   - sre-knowledge.js / sre-toil.js：先查证是否有动态加载（grep 加载机制）；确无引用则删除文件
     并把 verification/stage34-knowledge.cjs / stage22-toil.cjs 的断言迁移说明写入本文件「遗留记录」。
   - telecom/sre 的 DOM 测试同步更新。

**测试**：test_sre_console_dom.cjs / test_telecom_console_dom.cjs 增补（FormEngine 渲染断言、
OpsKit 引用断言、deprecated 横幅断言）。

## 验收（我执行）

1. `python3 -m unittest discover tests` 全绿（910 + 新增 ≥40）
2. `node --check` 全部改动 JS；`python3 -m compileall -q service`
3. verification/ 23 个 .cjs + tests/frontend 全过
4. 8112 冒烟：push 告警→silence 生效→compressed labels→ingest 通道→ext_alert_events 可查→
   通知去重→sre/telecom 表单可用
5. 提交 → deploy → ops_publish 同步 → push → 交付目录同步 + launchctl 重启

## 边界

- 不删任何 API 路由（兼容优先）；不动 db.py DDL；不动 app.js/ops-ui/ui-kit/platform-polish；
- 不做 console 三层 iframe 扁平化（记录为 R8 候选）；不做 ops-console.js 拆分（同上）。
