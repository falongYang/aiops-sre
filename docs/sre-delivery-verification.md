# SRE 集成验证记录

验证日期：2026-12-02。工单：#3 SRE 集成验收与交付保障。

结论：前端通知文件稳定后，源码全量 38 项通过，重新打包解包全量 38 项通过，全部 47 个前端文件与稳定源码字节一致。发现并修复部署脚本遗漏静态地图资源及带入 macOS 元数据的问题。原先阻塞已消除。浏览器交互与真实外部部署仍未验收，提交经理审查，不关闭工单。本集成任务未新增代理或 QA Bot，未修改 `service/`、`web/` 或发布副本。

## 前端稳定后的候选包验证（最新）

2026-12-02 09:43 UTC 后，收到前端文件稳定通知，执行源码全量：38 项通过，3.992 秒，退出码 0。通知中的 jsdom 验证使用模拟响应，属于前端同事报告，不能视为本任务独立浏览器或真实页面联调证据。

首次全部前端文件比较失败，定位到 `pack.sh` 的 `--exclude=data` 同时排除了 `web/data/china.json`；归档另有 macOS `._*` 元数据。修正 `pack.sh` 与安装同步的 `install.sh`，使用根目录限定 `/data` 排除运行数据，保留静态 `web/data`；排除 `._*`，并以 `COPYFILE_DISABLE=1` 调用 tar。

重新复制当前源码和部署工具到临时目录，运行 pack.sh：退出 0。解包后全部 47 个 `web/` 文件路径集合及字节与源码相同，包含 `web/data/china.json`；无 app/data 运行数据、.env 或 `._*`。源码与包内 JS 检查通过；包内全量 38 项通过，4.072 秒，退出 0。验证后再次比较源码前端，未发生变化。`bash -n ops-deploy/pack.sh ops-deploy/install.sh` 与 `git diff --check` 通过。

| 最终前端文件 | SHA-256 |
|---|---|
| sre-pilot.js | 58fc56d901893d9bebc6fb8c4ac3fffc23dee726025fc190afb6f94b9cbc027b |
| sre-pilot.html | 3f2b4b223ed7e943b9db692b548cac2261d9be7228ca582072c61971120b8ced |
| sre-pilot.css | 07038b41bb3b12ce9579728a21e210b8bf4987c6fd43f34acee6693191263ff2 |

本次为隔离候选包验证，临时包已清理，未替换仓库已有 dist 产物；正式分发前应按这些源码版本运行 `bash ops-deploy/pack.sh`，核对上述前端哈希及包内全量。未执行安装脚本的实际生产停启。浏览器视觉、窄屏、键盘、页面接真实 API、Docker/MySQL/systemd/外部渠道仍未验收。

部署脚本回滚可仅还原两份脚本差异，但会恢复静态资源遗漏问题；不应回退已有运行数据。上线后关注地图静态资源加载、前端版本缓存及服务数据新鲜度。本轮无部署、无线上停机和新增云资源费用。

## 返工：单次隔离 HTTP 完整流程

新增 `test_frontend_api_workflow`，复现命令及流程见 [运行指南](sre-operations.md)。单项实际运行 1 项通过（0.593 秒，退出 0），随后全量 38 项通过。测试使用临时数据库、会话和随机监听端口，不依赖 8080，不访问运行数据。

清理方式由 tearDown 改为逐资源注册 `addCleanup`，包括 setUp 中途失败时也释放已注册资源。额外实际注入断言失败并以 `unittest.TestResult` 捕获：确认只有预期失败、无清理错误，HTTP 线程已停止、原端口连接失败、临时目录已删除。测试正常失败退出即可自动停服，非持久服务。

已将命令交给前端实施者用于 API 流程联调；等待稳定通知后的包验证见上文。此前中间包不作为最终候选。Docker/MySQL/systemd/真实外部边界保持未验证。

## 正式提交后的最新验证（当前结论）

2026-12-02 09:28 UTC 后，读取后端稳定提交和经理复测通知，独立运行：

```sh
PYTHONPATH=code python3 -m unittest discover -s code/tests -v
```

源码结果：37 项全部通过，3.851 秒，退出码 0；HTTP 集成 5 项、后端回归 17 项、闭环 5 项、基础计算 6 项、月度复盘 4 项。旧策略质量/双窗口、策略变更令准入失效等新增断言均通过；不再将并发开发时的失败列为当前阻塞。

最新包验证：在临时目录复制 `ops-deploy/`（排除旧 app、.env、缓存），复制 `code/`（排除 data、.env、缓存、.ops.*），运行副本 `bash ops-deploy/pack.sh`，退出码 0；以 `tarfile` 解包并在 `ops-deploy/app/` 执行 `python3 -m unittest discover -s tests -v`，37 项全部通过，3.377 秒，退出码 0。归档含探针、后端测试和集成测试，无运行数据、.env 或缓存；比对三个后端文件、前端脚本与两份测试文件，包内字节与当前源码相同。未替换工作区已有发布包，临时包验证结束后清理。

本次包内/源码一致的 SHA-256：

| 文件 | SHA-256 |
|---|---|
| service/sre_pilot.py | 4b3a5b7905acb785affe5b18b2f328a5b1ade22361ef2c0d081aa135d4ebab2d |
| service/ext_sre.py | 9d117c979b7b263444488e8577a4fdde3262eda55ae4a19ed61b10a895f4a176 |
| service/sre_review.py | dee91bc6bfbdf9754e7ade05f1ae86524acfa638107a7225cb3faa3fa64ec79c |
| web/sre-pilot.js | 12b8da13db13c203ec1199d2be4b109abbf1df1e89f986cccfd1829597b575e1 |
| tests/test_sre_integration.py | b5fb4e1d38e183184a9395b626eea408804be8d54a3d79e71740f6d1d6a182b8 |
| tests/test_sre_backend.py | 80232a00b67422ba1907ce7c74b684ee41680a1b55ef9380c01b9d2128a8be3a |

当前前端重新核查：已调用 deployment_check/deployment_checks、oncall、timeline、action_add，按行动项传 action_id，事故操作传 expected_version；展示准入仅评估及到期时间。源码及解包脚本的 `node --check` 均退出 0。先前静态缺口结论仅为历史快照；此次未做浏览器操作，不能以语法与源码核查替代交互验收。

## 后端接口落地后的初次复测（历史快照）

收到后端交付通知后，从仓库根目录运行 `PYTHONPATH=code python3 -m unittest discover -s code/tests -v`：首次 34 项通过（2.182 秒，退出码 0），包含此前发布准入、多行动项、发送异常、模拟状态五项阻塞测试。

本任务随后在 `test_sre_integration.py` 新增两项真实 HTTP 测试：

- 准入写权限 403；同名服务不同租户不可复用许可；发布版本不符拒绝；合法事件导入；过期拒绝新事件；同一历史事件与准入重试保持幂等且不续期；只读账号可列出准入记录。
- 备注写权限、事故版本冲突、多行动项指定销项、诊断执行幂等及 `read_only/completed` 标识。

再次运行同一全量命令时，后端同时新增一项旧策略回归测试，实际 37 项：36 通过、1 失败（3.356 秒，退出码 1）。5 项 HTTP 集成全部通过；失败为 `test_legacy_policy_requires_quality_and_both_windows`，`code/tests/test_sre_backend.py:260` 期待 triggered=0，实际为 1。场景：旧策略的 stale/fresh 数据或缺少 5m 短窗口燃尽值，不应触发告警。当时已回报后端；现已在正式提交后的独立复测通过，不再阻塞。

当时前后端静态核查尚无 deployment_check、action_add、oncall 调用，销项未传 action_id。此结论已被上文当前文件核查替代；保留历史用于追踪，不能作为当前缺陷。

以下基线和部署验证保留历史证据；临时打包验证发生在本轮后端变更之前，尚不能代表最新后端源码打包通过。

## 环境与复现

macOS，本机 `python3 --version` 为 Python 3.15.1。测试使用临时 SQLite、进程内 HTTP 服务、固定求值时钟及替代通知发送器，不调用外部业务端点。此结果不等于 Python 3.12 容器、MySQL 或真实通知验收。

从仓库根目录执行：

```sh
cd code
python3 -m unittest discover -s tests -v
```

初次基线：18 项，1 失败、6 错误。修正测试自身问题后复测：18 项，13 通过、1 失败、4 错误（耗时 2.006 秒，退出码 1）。未将产品缺口跳过或标成预期失败。

修正文件：`code/tests/test_sre_integration.py` 的状态字段使用 `bad_events`；重开数据库后同时重建 IAM 并更新 HTTP 应用引用，避免访问已关闭连接。`code/tests/test_sre_closed_loop.py` 的辅助参数由 `action` 改为 `endpoint`，避免与事故整改载荷的 `action` 字段冲突。两份测试文件此前已存在于未提交工作区，本轮保留原有测试意图。

## 初次基线测试结果与边界（历史）

| 范围 | 结果与证据 |
|---|---|
| HTTP 身份和权限 | 3 项 HTTP 集成测试整体通过；覆盖无会话、无效会话 401，只读写入 403、跨租户服务不可读、载荷租户不可覆盖会话 |
| 空数据、预算和重复事件 | 通过；无样本为 insufficient_data，预算耗尽为 hold；相同事件返回相同 ID，变更内容、非法值、未来时间被拒绝 |
| 重启持久化 | 通过；重开 Repo、IAM、平台服务后保留样本、事故、执行记录和月度复盘；这是组件重启验证，不是完整进程/systemd 重启 |
| 基础计算与复盘 | 原有 `test_sre_pilot.py` 6 项、`test_sre_review.py` 4 项通过；覆盖事件加权、多窗口、状态迁移、整改销项、交付统计及月末截止 |
| 发布准入 | 两项错误；`deployment_check` 返回“未知 SRE 写入操作”。许可有效期、跨服务/版本复用和重启幂等尚未被验证到 |
| 多整改项、时间线与执行幂等 | 一项错误；修正测试参数冲突后推进到 `action_add`，仍为未知操作；后续 timeline、指定行动项销项和执行幂等尚未执行到 |
| 通知异常 | 一项错误；注入发送器 OSError 后异常向上抛出，没有到达预期的失败落盘及重试断言。生产默认发送器自身捕获网络错误，不能据此扩大为所有真实通知均崩溃 |
| 模拟执行标识 | 一项失败；旧剧本模拟路径返回 success，测试要求 simulated，存在用户误判真实执行的风险 |

## 部署工具验证

以下验证均在隔离临时目录完成，未触碰现有运行数据和发布包：

1. 复制 `ops-deploy/` 和排除运行数据/缓存的 `code/`，运行 `bash ops-deploy/pack.sh`：退出码 0。归档存在，含 `sre_probe.py` 和 HTTP 集成测试，未发现 data、`.env`、字节码缓存。
2. 用 Python `tarfile` 解包上述归档，在 `ops-deploy/app/` 运行 `python3 -m unittest discover -s tests -p test_sre_integration.py -v`：3 项通过，退出码 0（1.777 秒）。只证明归档中的该测试子集可运行。
3. 创建临时安装目录、SQLite evidence 表和一条记录及 `.env`，用 `INSTALL_DIR=<临时目录>` 运行 `backup.sh --out <临时备份目录>`：退出码 0。删除表中记录后执行 `restore.sh <归档> --no-start`：退出码 0；记录恢复且 `PRAGMA integrity_check` 返回 ok。服务始终停止。
4. `bash -n ops-deploy/pack.sh ops-deploy/install.sh ops-deploy/start.sh ops-deploy/scripts/backup.sh ops-deploy/scripts/restore.sh`：退出码 0，仅语法检查。
5. `docker compose -f ops-deploy/docker-compose.yml config --quiet`：配置检查通过。`docker info --format '{{.ServerVersion}}'` 无法连接守护进程。未执行 Docker build/run，不宣称容器通过。

现有 pack.sh 完成提示中的解包目录与实际归档层级不同，正确命令已写入 [运行指南](sre-operations.md)。打包仅证明当前源码可以归档，不表明归档已满足全部功能验收或归档字节完全可复现。

## 未验证与后续验收

发布准入、行动项扩展、发送异常、模拟状态及旧策略问题已通过当前测试；本次无失败遮蔽后续断言。提交项目经理独立审查，工单保持未关闭。

当前测试已覆盖新旧预算及质量门槛、策略版本、双窗口阈值、维护静默、跨午夜排班/替班、重试边界与停止升级、事故更新冲突及复盘相关路径。仍不能据此宣布所有设计项已验收：浏览器交互、键盘/窄屏、真实外部采集和通知、真实 CI/CD、容器及 MySQL、systemd 停启、生产安装与在线恢复均未验证；实际排班与故障回放需目标环境复核。Docker daemon 无法连接的结论保持为未验证。

回滚：本轮仅测试和文档修改，按文件差异回退即可；不删除工作区原有未提交文件。发布后的观察与主机备份恢复步骤见运行指南。本轮未部署、无线上停机及新增云资源费用。

## 经理反馈后的文档核查

此前按经理意见将阻塞关联到后端委派，并在正式提交后完成上文全量与最新包验证；历史失败不再作为当前阻塞。

对照 `code/server.py`、`code/sre_probe.py`、`code/service/db.py`、`ops-deploy/install.sh` 和 Compose 配置核查启动和采集说明：确认默认 SQLite 相对工作目录、探针单次执行且登录默认租户、直接 Python 启动不加载 `.env`、主机与容器的环境传入方式。补充安装脚本重写 `.env` 后需恢复自定义通知配置的说明，并修正部署资料链接与解包前创建目录步骤。此为静态核查，不新增进程启动、真实采集、通知或容器通过证据。
