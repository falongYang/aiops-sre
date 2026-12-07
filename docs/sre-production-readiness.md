# 生产就绪与恢复演练

工单 #6；仅隔离验收，不执行生产发布。基线为《SRE最终交付报告》和既有 SRE 运维指南。

## 分环境方案与验收矩阵

| 环境/能力 | 前置条件 | 本轮检查 | 不代表 |
|---|---|---|---|
| SQLite 主机隔离 | Python、bash、curl、tar、rsync；临时磁盘空间 | 源码打包、包内字节、HTTP健康、停服备份恢复与完整性、失败清理 | 生产主机安装、线上恢复 |
| SQLite 容器 | Docker daemon、镜像源、Compose、持久卷权限 | 仅配置/脚本可读检查 | 镜像构建、容器运行或卷恢复已通过 |
| MySQL 主机/容器 | MySQL 8、pymysql、专用最小权限账号、独立备份工具 | 本轮不连接 | 数据库兼容、逻辑/物理恢复已通过 |
| systemd | Linux、注册服务权限、运行用户和目录权限 | 本轮不调用 systemctl | 实际停启、超时和重启策略已验证 |
| 通知模拟/回执 | 注入测试发送器、固定时钟 | 失败→重试接收、固定投递ID、未配置不报成功 | 真实供应商送达或值班员已读 |
| HTTPS webhook | 目标地址、证书、网络授权、接收端去重 | SDK边界测试，不对外发送 | DNS/TLS/供应商回执已验证 |
| Prometheus 观测源 | 服务端固定URL与令牌环境变量；query_range返回tenant/service/outcome标签及固定桶整数good/total | 本地HTTP协议、超时/重试/权限/重启等来源测试 | 真实Prometheus、TLS、生产凭据与跨网络连通已通过 |

推荐先跑本机隔离矩阵，再在授权的预生产逐项执行容器、MySQL、systemd及真实通知演练。任何未运行项保持“未验证”，不以配置检查替代运行证据。

## 一次执行

```sh
PYTHONPATH=code python3 -m unittest discover -s code/tests -p test_sre_deployment.py -v
PYTHONPATH=code python3 -m unittest discover -s code/tests -v
```

测试仅在临时目录复制部署工具与源码，用随机端口运行短生命周期 HTTP 服务，不使用8080、不读取现有运行数据库、不调用生产发布或真实外部通知。HTTP 服务均有清理回调；进程被强制终止时无法保证执行回调。通知接收为模拟，不等同于用户阅读。

## 发布前检查及回滚

1. 固定候选提交/哈希，核对包内前端和后端字节；运行全量测试和健康探针。记录 Python、数据库、应用版本，未验证环境禁止标为通过。
2. 在预生产用真实脱敏备份运行候选版，再用旧版打开备份副本，比较表结构、租户记录数、服务/事故/准入/执行记录及 SQLite integrity_check。当前没有数据迁移兼容承诺，不能假定旧版可读取新数据。
3. 维护窗口暂停采集写入、确认服务停止、保存数据库及配置；默认脚本仅备份 app/data 与 .env，MySQL必须另做数据库原生一致性备份。备份含凭据，限制权限和留存，记录校验和并验证可解包。
4. 只在已授权目标发布。出现健康探针失败、认证/租户隔离回归、数据结构不兼容、采样中断、通知失败持续或重复投递时停止放量并回滚。通知接收失败不应由“排队”掩盖。
5. 先保存失败现场，再停止候选版、恢复旧应用包；仅在确认兼容时复用当前库，否则恢复匹配版本备份。恢复会丢失备份后的写入，应先明确恢复点并暂停写入。先隔离验证，再恢复流量和采集。

运维命令及 SQLite 备份恢复步骤见 [运行指南](sre-operations.md)。默认演练不启动服务，不验证自动停启；不要对活跃SQLite使用 --no-stop。本轮不产生云资源费用，无线上停机；真实维护窗口的时长与恢复点损失需预生产测量。

## 结果

### 观测源稳定实现后的追加复测

收到 #4 后端稳定通知后，独立全量65项通过（20.341秒），但出现3条SQLite未关闭ResourceWarning。使用 `PYTHONTRACEMALLOC=5` 及 `-W always::ResourceWarning` 追踪，分配位置全部为本任务 `test_sre_deployment.py` 中备份恢复用例的3个连接，并非警告打印时所在的业务代码。SQLite连接上下文仅提交/回滚，不负责关闭；已以 `contextlib.closing` 显式关闭并保留事务上下文。

修复后执行 `PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -v`：65项通过，19.856秒，本次输出无ResourceWarning；临时打包解包后相同警告设置全量65项通过，19.904秒，本次输出无ResourceWarning。包内web48/service39/tests7文件与该次源码快照逐字节一致。这是追加复测快照，不等同于前端最终验收或真实外部数据源上线。

新增的21项来源用例使用本地HTTP模拟query_range，覆盖超时、重试、权限、重启、过滤、上限和调度等契约；源端真实计数必须为固定桶整数，不能把counter/rate当成桶计数。API不接受URL或凭据，部署环境注入固定地址和令牌。未配置生产凭据，真实网络/TLS/Prometheus/MySQL/生产部署均未验证。上一轮44项结果作为历史快照保留。

2026-12-03，本机 macOS/Python 3.15.1：

| 检查 | 实际结果 |
|---|---|
| 独立部署检查命令 | 6项通过，3.767秒，退出0 |
| 源码全量命令 | 44项通过，7.942秒，退出0 |
| 隔离最新包解包全量 | 44项通过，7.909秒，退出0 |
| 包内源码一致 | web 47文件、service 38文件、tests 6文件逐字节一致 |
| 脚本与差异 | bash -n ops-deploy/scripts/healthcheck.sh、git diff --check均退出0 |
| Docker daemon | docker info无法连接tcp://127.0.0.1:2375，未运行build/run |

实际变更：新增 `code/tests/test_sre_deployment.py` 与本指南；修正 `ops-deploy/scripts/healthcheck.sh`。修正前新回归用例实际捕获3个错误健康判断：HTTP500、非JSON、status=failed均返回0。修正后curl拒绝HTTP错误，Python校验JSON及status=ok，所有用例通过。脚本新增运行依赖python3，与平台部署要求一致。

打包复现由部署测试自动完成：在临时目录复制部署工具（排除旧app、.env、缓存）与源码（仅根data及缓存/凭据排除，保留web/data），运行该副本pack.sh；读取tar成员并逐字节比对web/service/tests。最终包内全量验证另外以tarfile在临时目录解包，进入 `ops-deploy/app` 执行 `python3 -m unittest discover -s tests -v`；部署测试同时兼容源码目录与解包目录。临时归档清理，未更新已有dist产物。

SQLite演练先创建两个租户标识的确定性记录，停服备份后删除记录，再恢复；恢复文件SHA256与原数据库相同，完整性为ok、两条记录均恢复。损坏归档被拒绝且原库哈希不变。此为停服数据副本演练，不是线上恢复；未验证当前恢复脚本对任意不可信归档的安全性，只使用受控生成归档。

HTTP演练使用真实平台Handler的/api/health；通知演练使用真实HTTP请求驱动事故求值但注入发送器，保存failed/accepted及固定delivery_id。失败清理演练故意触发断言，确认线程停止、端口关闭、临时目录删除。未运行完整server.py安装启动、真实HTTPS供应商或systemd停启。

发布前实际数据结构/旧版兼容回放仍需目标环境完成，当前仅提供检查步骤，不声称版本迁移兼容。回滚本轮可只恢复健康脚本及移除新增测试/文档，不涉及数据库变更；恢复旧健康脚本会重新引入误报健康，建议保留修复。发布后重点观察健康探针非零退出、通知失败记录、备份integrity_check及恢复前后租户记录核对。
