# 微服务工程（L2 业务应用服务层）· 一期开发计划

> 负责人：E005 开发 ｜ 技术栈：SpringBoot 3 + SpringCloud + MyBatis-Plus ｜ 周期：10-29 ~ 11-20

按设计文档 3.2 领域拆分，本期（一期·基础监控）落地以下服务，全部接口遵循第七部分规范
（`/api/v1` + Bearer Token + `{code, message, data}` 统一响应 + `business_system` 强制过滤）：

| 服务 | 一期范围 | 关联接口 | 截止 |
|---|---|---|---|
| cmdb-service | CI CRUD、拓扑关系、Excel 批量导入、变更留痕 | 7.2（/cmdb/ci 等） | 11-10 |
| alert-service | 规则管理、事件生命周期（CREATED→CONFIRMED→RESOLVED→CLOSED）、静默、通知升级 | 7.6 | 11-14 |
| metric-service | 指标字典、指标查询（聚合 avg/max/p95/rate）、告警血缘查询 | 7.4 | 11-12 |
| health-service | 评分公式（资源30%+中间件35%+应用35%，扣分项见 12.7.1）、实时写 Redis、每日 00:30 落库 | 7.8 | 11-18 |
| ai-gateway（L3 骨架） | 模型网关抽象接口（多模型路由/超时熔断/降级到规则引擎）、ai_audit 审计；具体模型接入待 R2 决策 | 12.8.2 | 11-14 |

二期预排（11-28 启动）：RCA 服务（六阶段流水线 + 图查询）、动态基线服务（STL + LLM 修正）、
日志服务（NL2SPL）、知识库服务（RAG）。依赖：R2 大模型选型决策（已上报交付总）。

每个服务标准结构：

```
service/
├── src/main/java/com/post/aiops/<svc>/
│   ├── controller/   # REST 接口（第七部分字段级定义）
│   ├── service/      # 业务逻辑
│   ├── mapper/       # MyBatis-Plus（表结构见 sql/V1__core_schema.sql）
│   └── config/       # 网关鉴权、business_system 租户过滤拦截器
└── src/test/java/    # 单测（E006 用例覆盖）
```
