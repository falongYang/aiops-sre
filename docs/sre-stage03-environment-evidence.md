# 阶段03：闭桶增量与真机环境证据

日期：2026-12-04。执行基线为 [30阶段计划](superpowers/plans/2026-12-04-sre-30-stages.md)。保留 #9 原手册验收，本次仅增加最终闭桶契约差异与实际环境核查；不修改后端/前端，不新增代理、QA或外部资源。

## 已独立核对的契约

`docs/prometheus/source-config.json`：step_seconds=60、settle_seconds=60，availability/latency均有bucket_end_queries，默认禁用并要求令牌；手册已同步首次尝试后四项口径冻结、完整启停载荷保留新字段、严格元数据整批拒绝。旧默认profile保持settle=0且metadata为空。[手册](prometheus-preproduction-runbook.md)与[规则包](prometheus/README.md)互相引用。

稳定版独立执行：

```sh
PYTHONPATH=code python3 -m service.sre_rule_contract --check docs/prometheus
PYTHONPATH=code python3 -m unittest discover -s code/tests -p test_sre_rule_contract.py -v
```

前者返回status=ok、fixtures=12、promql_engine=not_executed；后者12项通过，2.292秒，退出0。此为离线模型/适配器验证，包含真实本地HTTP fixture，不是PromQL引擎或真实业务Prometheus验收。未重复既有77项全量和部署fixture。

本次工作区HEAD为9a2dee4，尚有后续未提交实现，不能仅靠HEAD定位快照：

| 文件 | SHA-256 |
|---|---|
| docs/prometheus/source-config.json | 463ce8c7080af5cb7464212515512ebda69dca90424fa3b51201b837ef01e042 |
| code/service/sre_sources.py | fa31ca90e5ff5159d6093228638f0cbe1dc77fd004fcbc37b529e6c13f69881c |

## 现有设备只读核查矩阵

| 环境 | 实际检查与结果 | 验收状态/证据位置 |
|---|---|---|
| 用户Chrome | chrome_list_browsers返回无连接 | 真实浏览器阻塞；无截图或交互通过证据 |
| 电脑控制 | app_list返回项目未允许任何app | 未授权，未绕过 |
| 内嵌浏览器/移动设备 | 在当前工具目录搜索未找到对应枚举工具；capabilities runtime正常，tools的browser/device过滤返回未知族 | 无可执行设备路径，未启动模拟器或安装SDK |
| 远程主机 | ssh_list连接数0 | 无可选隔离Linux主机；未手写SSH |
| 数据库连接 | db_list连接数0 | 无获授权MySQL目标或凭据；不尝试本机猜测密码 |
| 本机工具 | Darwin、Python3.15.1；mysql客户端在PATH | 客户端存在不等于数据库可用；systemctl不在PATH |
| 容器 | docker info无法连接tcp://127.0.0.1:2375 | 容器构建/运行阻塞；未启动daemon或申请资源 |
| PromQL引擎 | command -v promtool/prometheus均未找到 | 引擎校验阻塞；未下载安装或以fixture代替 |
| 本机隔离安装 | 通过Dev Commands运行实际install.sh与恢复脚本 | 结果见下节；不计Linux/systemd验收 |

工具回包的browser/device“未知族”仅反映当前目录检索结果，不代表产品永久不具备这些能力。恢复真实浏览器测试需用户连接Chrome或授予相应环境；本次不要求新增设备。没有可用PromQL引擎/MySQL/容器时保持未验证，由经理安排现有目标后续接入，不虚构通过。

## 本机实际安装/恢复演练

入口：`python3 ops-deploy/scripts/isolated-host-drill.py`。通过项目可见Dev Commands执行，终端名称“阶段03隔离主机安装恢复演练”。脚本复制源码到临时目录，排除运行data、凭据与缓存；使用临时SQLite、随机环回端口、测试随机口令和ENABLE_SYSTEMD=no，运行真正install.sh、healthcheck.sh、停止、备份、恢复、重启与再次健康检查。口令只传给子进程，不打印；不复用现有业务数据或服务。

脚本使用原应用启动入口（含其演示初始化），并非替代Handler fixture；不把这些初始化记录当作真实业务采样。最终通过原安装脚本停止本次实例，确认端口关闭并删除临时目录。脚本只能证明本机主机模式，不代表生产、容器或systemd已部署。

首次路径计算错误在复制源码前退出，未安装/启动服务；修正部署工具根路径后用同一终端重跑。最终终端返回ok=true、port_closed=true、temporary_directory_removed=true，结果如下：

| 实际步骤 | 退出码 | 秒 |
|---|---|---|
| install.sh install | 0 | 13.292 |
| 健康探针 | 0 | 0.043 |
| 停服 | 0 | 0.027 |
| 停服备份 | 0 | 0.154 |
| 恢复（不启动） | 0 | 0.097 |
| integrity_check及标记记录恢复 | 0 | 不单计时 |
| 重启恢复实例 | 0 | 0.458 |
| 恢复后健康探针 | 0 | 0.092 |
| 最终停止 | 0 | 0.023 |

脚本生成的临时数据、备份与运行配置均不保留；脱敏步骤和退出码保存在本报告，不留令牌/口令。一次性终端命令完成后关闭并删除保存项；脚本保留，可在后续已授权的隔离演练中复现，长生命周期服务须由Dev Commands管理。

## 后续阻塞与证据路径

- 浏览器：需已有Chrome连接或项目允许的浏览器控制，后续证据应保存实际页面地址（去除凭据）、设备/窗口尺寸、操作步骤、截图路径和真实API结果；目前无截图，不宣称DOM模拟为真机。
- PromQL：需现有目标版本promtool/隔离Prometheus，再运行规则包README中的check/test命令，保存版本、标准输出、退出码及实际规则/查询样本。当前12项契约不是这项的替代。
- 容器：需可连接的现有Docker daemon；后续记录镜像摘要、卷隔离路径、构建/启动/恢复日志。当前仅daemon连接失败证据，不启动或申请资源。
- MySQL：需已保存且获授权的隔离数据库连接、数据库与受限账号；后续记录版本、DDL/事务差异、租户记录核对及恢复完整性。当前客户端存在不代表可测。
- systemd：需现有隔离Linux主机；后续通过已保存连接执行并记录服务用户、单元、启停与恢复。当前macOS不能覆盖。

本轮证据路径为本报告、`docs/prometheus-preproduction-runbook.md`（最终差异手册）、`ops-deploy/scripts/isolated-host-drill.py`（真实主机复现入口）。后续环境实测结果可保存为 `docs/evidence/stage03-<环境>-<日期>.md`；该约定是待采集路径，不代表文件或证据已存在。外部环境尚缺，不申请新资源，不索要明文凭据。由经理决定何时接入现有环境，不关闭工单或将全部真机项标通过。

本次无生产变更、外部新资源或云费用。隔离演练仅短暂运行本机进程，已有服务不停机；后续真实安装/恢复需按目标维护窗口批准。
