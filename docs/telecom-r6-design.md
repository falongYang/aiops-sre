# R6 电信业务契合缺口补齐设计

## 一、背景与目标

针对「电信业务场景契合度」评估的 7 项缺口，按可落地性分级补齐：

| 优先级 | 缺口 | 本轮方案 | 状态 |
|---|---|---|---|
| P0 | 重保模式缺失 | assurance.py 重保全流程 | 本轮完成 |
| P0 | 告警治理（压缩/收敛/根因/风暴） | alertgov.py 规则引擎 | 本轮完成 |
| P1 | 数据接入（网管北向/多源） | ingest_ext.py 通道管理+Webhook+限流 | 本轮完成 |
| P1 | 安全合规（脱敏/登录策略/等保） | security_ext.py | 本轮完成 |
| P2 | 信创/架构承载 | SQL 方言层 + healthz + 优雅停机 + 部署文档 | 本轮基础版 |
| P2 | 4A/OAuth2、Kafka、两地三中心 | 超出零依赖约束 | 文档化预留 |

技术约束不变：Python 标准库、无第三方运行时依赖、SQLite/MySQL 双兼容、原生 JS。

## 二、包1 重保模式 assurance.py（P0）

电信重保场景：国庆/两会/春节/重大活动保障，特级/一级/二级等级，保障前报备、保障中强化监测、保障后战报。

### 表（ensure() 幂等建表）
```sql
assurances(id PK, tenant, name, level, start_ts, end_ts, systems TEXT/*json数组*/,
           status/*draft|active|closed*/, owner, baseline TEXT/*json 基线快照*/,
           report TEXT/*json 战报*/, created, updated)
assurance_logs(id PK, assurance_id, ts, actor, action, detail)
```

### 行为
- `active(tenant, now)`：判断时间窗内是否有活跃重保（tick 自动 draft→active→closed 状态流转）
- 告警进入：活跃重保时 `sev_boost(level, sev)`——特级重保 SEV 全部升 1 档（SEV4→SEV3...SEV1 封顶）；一级重保仅 SEV2→SEV1；二级不升档只标记
- `annotate(alert, tenant)`：给告警附加 `assurance:{id,name,level,boosted}` 标记（由告警治理管道调用）
- 战报 `close(id)`：窗口内告警总数/各 SEV 分布/MTTA/MTTR/重保日志时间线 vs 基线（重保前 7 天日均告警量）

### API 契约（全部 POST 需 `screen:designer` 级权限：复用 itsm:manage 权限点）
```
GET  /api/ext/assurance/plans?status=        → {plans:[...]}（含 in_window 字段）
GET  /api/ext/assurance/plan?id=             → {plan, logs}
POST /api/ext/assurance/plan                 → 创建 {name,level,start_ts,end_ts,systems,owner}
POST /api/ext/assurance/plan/close           → {plan, report}
POST /api/ext/assurance/log                  → 追加重保日志 {id, action, detail}
```

## 三、包2 告警治理 alertgov.py（P0）

规则引擎版 AIOps：新告警入库前过治理管道。

### 管道（process(tenant, alert) → {actions:[...], alert}）
1. **静默 silence**：命中静默规则（系统+级别+时间窗）→ 丢弃计数，action=silenced
2. **压缩 compress**：同 (system, rule) 滑动窗口 300s 内第 2 条起合并 → 原 alert 计数 +1，action=compressed（窗口内首条放行，附 compress_group 标记）
3. **风暴 storm**：全租户 5min 滑动窗口告警速率 > max(阈值, 3×日均均值) → 记 storm 事件（open→recovered），action=storm_tick
4. **根因 rca**：规则引擎评分——
   - 同源聚集：同 system 5min 内 ≥3 条不同 rule → +0.4
   - 拓扑传播：cmdb impact 上游有 active 告警且本告警系统依赖它 → +0.3
   - 级别权重：SEV1 +0.2 / SEV2 +0.1
   - 时间相关：与上游告警 ts 差 < 120s → +0.1
   - 评分 ≥0.6 生成/更新 rca_case（候选根因 alert_id + 置信度 + 证据链 evidence[]）
5. **重保标记**：assurance.annotate 注入 boosted

### 表
```sql
silence_rules(id PK, tenant, sys, level/*all|SEV1..*/, start_ts, end_ts, reason,
              source/*manual|assurance*/, enabled, created_by, created)
alert_storms(id PK, tenant, window_start, window_end, peak_rate, avg_rate,
             systems TEXT, status/*open|recovered*/, created)
rca_cases(id PK, tenant, ts, system, root_alert_id, confidence, evidence TEXT/*json*/,
          status/*open|confirmed|dismissed*/, confirmed_by, created)
gov_stats(id PK, tenant, ts, received, silenced, compressed, stored, stormed)
```

### API 契约
```
GET  /api/ext/alertgov/stats?days=7      → {days, series:[{ts,received,silenced,compressed,stored}], totals, storms, rcas}
POST /api/ext/alertgov/process           → 手动喂告警进管道（测试/演示）{alert} → {actions, alert}
GET  /api/ext/alertgov/storms?status=    → {storms:[...]}
POST /api/ext/alertgov/storm/ack         → {id} 确认恢复
GET  /api/ext/alertgov/rcas?status=      → {rcas:[...]}
POST /api/ext/alertgov/rca/confirm       → {id, by}
POST /api/ext/alertgov/rca/dismiss       → {id, by}
GET  /api/ext/alertgov/silences          → {silences:[...]}
POST /api/ext/alertgov/silence           → 创建静默 {sys, level, start_ts, end_ts, reason}
POST /api/ext/alertgov/silence/disable   → {id}
```

集成点：`v3_ingest_tick` / `alert_push` 接入真实告警时调 `alertgov.process`（ext.py 集成层做，alertgov 模块本身不 import assurance 以外的服务，通过 platform 引用）。

## 四、包3 数据接入 ingest_ext.py（P1）

### 表
```sql
ingest_channels(id PK, tenant, key, name, protocol/*webhook|syslog|pull*/,
                token, rate_per_sec, enabled, desc, created, rotated)
raw_events(id PK, tenant, channel_key, received_ts, payload TEXT/*json*/,
           normalized TEXT/*json*/, status/*received|stored|dropped*/, drop_reason)
```

### 行为
- 通道 CRUD + 令牌轮换（token 用 `secrets.token_urlsafe(24)`）
- `ingest(tenant, key, token, events)`：校验令牌 → 令牌桶限流（超限 drop 计数）→ 字段归一化（system/rule/level/ts/message/source 字段映射）→ raw_events 留痕 → 转发 platform.alertgov.process
- Syslog：文档说明 + `parse_syslog(line)` 纯函数（PRI/时间戳/正文解析），UDP 监听由部署方可选启用（api.py 不监听 UDP，保持零依赖单进程）

### API 契约
```
GET  /api/ext/ingest/channels            → {channels:[...]}（token 脱敏只显后 4 位）
POST /api/ext/ingest/channel             → 创建 {key,name,protocol,rate_per_sec,desc} → {channel, token}
POST /api/ext/ingest/channel/rotate      → {id} → {token}
POST /api/ext/ingest/channel/disable     → {id}
POST /api/ext/ingest/channel/test        → {id, events:[...]} 模拟推送 → {accepted, dropped}
GET  /api/ext/ingest/stats?days=1        → {series, drops, channels:[{key,received,dropped}]}
```

## 五、包4 安全合规 security_ext.py（P1）

### 表
```sql
login_attempts(id PK, ts, username, ip, ok)
compliance_notes(id PK, item_id, ts, actor, note)
```

### 行为
- **脱敏**：`mask(value, kind)`——手机号 `138****5678`、身份证 `110***********1234`、邮箱 `a***@x.com`；`mask_config`（repo config：`security.mask.enabled` 全局开关）；对 v4 站内信/工单描述中的手机号做展示层脱敏钩子 `mask_text(text)`
- **登录策略**：`login_policy`（config：min_length=8、require_complex=true、lockout_threshold=5、lockout_minutes=15）；`record_attempt(username, ip, ok)` + `is_locked(username)`（锁定窗口内连续失败达阈值）——由 api.py /api/login 集成层调用（集成层我做）
- **等保自查**：静态清单 12 项（身份鉴别×3/访问控制×3/安全审计×2/入侵防范×2/数据完整×2），每项 `{id, domain, title, required, current, status, hint}`，`checklist(tenant)` 汇总当前状态 + 支持 note 留痕

### API 契约
```
GET  /api/ext/security/mask-config      → {enabled}
POST /api/ext/security/mask-config      → {enabled}
GET  /api/ext/security/mask-text        → 演示 {text} → {masked}
GET  /api/ext/security/login-policy     → {min_length, require_complex, lockout_threshold, lockout_minutes}
POST /api/ext/security/login-policy     → 更新
GET  /api/ext/security/login-attempts?days=7 → {attempts, failed_by_user}
GET  /api/ext/security/checklist        → {items, passed, total}
POST /api/ext/security/checklist/note   → {item_id, note}
```

## 六、包5 信创与架构基础（P2）

- db.py：`dialect()` 返回 "sqlite"/"mysql"，SQL 兼容性自查脚本 `scripts/check_dialect.py`（扫描 db.py 的 DDL/SQL 中的 SQLite 专有语法并列出 MySQL 对照）——不改现有表结构
- api.py：`GET /healthz`（免认证，`{ok:true, uptime}`）+ `GET /readyz`（免认证但查 DB `SELECT 1`，`{ok, db}`）
- server.py：SIGTERM/SIGINT 优雅停机（`server.shutdown()` + 日志输出）
- docs/xinchuang-deploy.md：麒麟 OS/鲲鹏/达梦/OceanBase 适配说明（Python 3.9+ 纯解释执行天然兼容国产 CPU/OS；达梦走 MySQL 兼容模式注意项；信创清单）
- 架构说明：当前单进程定位为省/地市轻量部署单元；多活/集群需 Nginx + 共享 MySQL，文档给出拓扑图（文字版）

## 七、前端 telecom-console.html（四 Tab）

- 路由：`/telecom-console`（api.py 静态路由），标题「电信增强工作台」
- Tab1 重保：计划列表（状态徽标/时间窗/等级）+ 创建表单 + 详情抽屉（重保日志时间线 + 战报）
- Tab2 告警治理：治理统计（received/silenced/compressed/stored 曲线）+ 风暴事件列表（ack）+ RCA 候选（confirm/dismiss + 证据链）+ 静默规则管理
- Tab3 数据接入：通道列表（令牌脱敏/轮换/禁用/测试）+ 接入统计
- Tab4 安全合规：脱敏开关 + 登录策略表单 + 登录尝试记录 + 等保自查清单（状态徽标+备注）
- 样式：复用 sre-console.html 的设计令牌与骨架模式，ds-tokens.js 主题桥

## 八、集成点（我负责）

1. ext.py：注册 AssuranceService/AlertGovService/IngestService/SecurityService，tick 流转重保状态 + gov_stats 落库
2. api.py：/api/ext/assurance|alertgov|ingest|security 分派（GET→ext:read 权限、POST→ext:admin，对齐既有 /api/ext/* 权限模型）；/healthz /readyz；/telecom-console 静态路由；/api/login 接入登录策略（锁定检查+attempt 记录）
3. db.py：5 组新表 DDL（SQLite+MySQL 双写法）
4. iam.py：菜单加「电信增强」入口 telecom-console（权限点 telecom:view，授权 admin/manager 角色）
5. alert_push / v3_ingest_tick 真实告警接入 alertgov.process 管道

## 九、测试与验收

- 每包 ≥15 断言：assurance（状态流转/升档矩阵/战报）、alertgov（管道四阶段/评分/RCA 生成/静默/风暴）、ingest（令牌/限流/归一化）、security（脱敏/锁定/清单）
- 契约测试：test_telecom_http.py（HTTP 全链路：创建重保→告警进管道→风暴→RCA→战报→安全项）
- 前端：test_telecom_console_dom.cjs ≥12 断言
- 全量 unittest 不回归；8112 冒烟四 Tab 页可渲染

## 十、规模与边界

- assurance.py ≤600 行、alertgov.py ≤700 行、ingest_ext.py ≤500 行、security_ext.py ≤450 行、telecom-console.html ≤1400 行
- 不改：itsm.py/sre_ext.py/screen_*/app.js/dashboard*；不引入第三方库
- 明确不做（文档说明）：Kafka 消费、真实 SNMP/北向协议栈、4A/LDAP 真实对接、两地三中心多活
