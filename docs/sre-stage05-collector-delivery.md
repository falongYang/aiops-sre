# 阶段05：独立采集身份交付

工单 #11，2026-12-04。沿用经理已批准设计及原有未提交实现，由接续负责人补齐输入与命名空间边界及真实HTTP验证。不回退前序阶段，不修改前端或部署脚本，不执行生产操作。

## 身份与权限契约

| 身份 | 样本/采集/健康 | 来源配置 | 身份管理 | 事故/准入/系统/通用实体 |
|---|---|---|---|---|
| 旧会话 | ext:admin写、ext:read读保持兼容 | 原权限保持 | 仅sre_identity:manage或全局管理员 | 原权限保持 |
| 细分会话 | sre_sample:write、sre_source:collect、sre_health:read各自授权 | sre_source:configure | sre_identity:manage | 不因细分权限额外获得 |
| Bearer采集身份 | 仅绑定tenant/services及actions白名单 | 拒绝 | 拒绝 | 拒绝，即使同时带管理员Cookie |

新命名空间不被sre:*菜单权限覆盖。种子租户管理员新增sre_identity:manage，旧数据开发/值班员不因ext:admin而自动获得身份管理权。细分会话权限只限制接口，不提供服务级隔离；服务级限制应使用采集身份。

独立身份只允许：

- POST `/api/ext/sre/pilot/sample`，action=sample。
- POST `/api/ext/sre/pilot/observation_collect`，action=collect。
- GET `/api/ext/sre/pilot/observation_health`，action=health。

身份租户来自已持久化身份，不接受payload tenant/user/actor等伪造字段。未知Bearer返回401，已认证但越服务/操作/接口返回403，非法输入返回400；不回退Cookie认证。GET健康为受限投影，不含来源查询或环境配置，身份摘要不进入公共/通用实体响应或审计。

## 凭据生命周期与撤销边界

专用管理员API：GET/POST collector_identities；POST collector_activate和collector_revoke。配置含collector、同租户已登记services、sample/collect/health动作及enabled；激活/撤销只接收collector。API不收或返回秘密。

创建先返回pending_credential及credential_env变量名，可信运维注入32–256位URL安全随机秘密，再激活。Bearer格式为`srec.<返回id>.<秘密>`，不得进入命令行、日志、报告或URL。摘要绑定身份ID，存于不暴露给通用实体的sre_collector_credentials私表；ext_entities只保存公开元数据及状态。无需复用平台管理员Cookie。单进程/单实例限制仍适用。

轮换先注入新秘密再激活，旧摘要立即不匹配；撤销持久化enabled=false和revoked_at，每请求读库验证，不依赖授权缓存。已撤销秘密不能重新激活，单纯重新启用元数据也不能复活旧令牌。重启后保留活动与撤销状态。

pull网络不持全局锁或数据库事务，最终写入在与身份管理相同的Pilot锁及Repo事务内再次校验当前摘要、启用/撤销状态、租户、服务和动作。网络在途时撤销、轮换或缩小范围后，不提交最终样本、完成健康/cursor或attempt；网络前已授权请求写下的last_attempt/next_due可保留。撤销不能撤回已经发出的只读上游HTTP请求。

## 文件与接续改动

原有阶段05实现保留：sre_collectors.py身份管理/鉴权/投影；api.py独占Bearer路由及细分权限；iam.py种子权限；db.py私有摘要表及访问；sre_pilot.py专用分派；sre_sources.py最终事务授权复查；ext_core.py公开实体摘要隐藏；ext.py禁止通用实体写保留命名空间。db等文件也包含前阶段成果，不将整个工作区差异都归为本任务新写。

本次实际补充：

1. sre_collectors.py先验证actions元素为字符串，再检查白名单，非法对象/数组由500改为400。新增HTTP用例先观察到2个失败子场景，再最小修复。
2. ext.py对kind/id先裁剪空白再检查pilot保留前缀，堵住“检查前未裁剪、保存时裁剪”造成的身份记录伪造路径。新增HTTP用例先复现200而非400，再修复；未将此扩大描述成可取得有效凭据。
3. test_sre_collectors.py保留原8项，增加6项至14项；测试秘密改为secrets.token_urlsafe生成。增加活跃重启、旧秘密不可复活、细分权限、受限投影、非字符串actions、通用实体保留种类，以及在途撤销/轮换/服务/动作收窄。

## 可复现验证

```sh
PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -p test_sre_collectors.py -v
PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -v
git diff --check
```

原8项真实HTTP基线通过（4.880秒）。最终身份14项通过（8.373秒，退出0）。在途测试使用真实环回上游HTTP服务器、Event暂停响应和另一真实平台HTTP请求执行撤销/轮换/授权更新；恢复上游后断言401/403、无最终样本/attempt/cursor、限频保留。并非只mock授权函数。

全量曾110项通过（32.477秒）；之后发现并修正保留种类空白绕过，必须以最新全量结果为准，旧110不是最终通过依据。

两处修复后的最终全量：111项通过，32.745秒，退出0；开启ResourceWarning的当次输出无该警告。保留可选kafka/pyiceberg客户端缺失提示的环境边界，不称为所有输出零提示。`git diff --check`通过。未为本阶段重复执行既有主机安装/恢复演练，也未新增代理或QA。

## 环境与回退

仅本地临时SQLite、IAM会话和随机端口HTTP，无生产数据或真实令牌；没有真实MySQL、TLS终止、生产环境秘密注入、跨主机并发或前端身份管理验收。MySQL新增表DDL不是实际数据库运行证据。

迁移按“管理员登记→运维注入→激活→采集客户端切Bearer→验证→再撤回不必要的人类权限”执行，旧会话不自动失效。回退前先停止使用新身份的采集客户端并撤销身份，保留/备份摘要表和身份元数据；不要无审批删除表或还原旧数据库导致已撤销身份复活。回退应用版本后独立身份接口会不可用，旧ext权限须按原批准配置恢复。本次未部署，无线上停机、无新增云资源费用，待经理独立验收后决定关闭工单。
