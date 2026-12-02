# DevOps 脚手架（code/ops · E012）

对应《数据平台详细设计 v1.0》**第 10 节（可观测/成本）**与**技术栈选型 3.3（CI/CD）**。

## 目录
```
code/ops/
  .github/workflows/ci.yml   GitHub Actions：构建/冒烟/可观测/前端自检
  .gitlab-ci.yml              GitLab CI：build → test → package
  observability/collect_metrics.sh   四指标采集（新鲜度/质量/失败率/成本）
  cost_quota.md               成本与配额说明
  Makefile / run.sh           运行/演示脚本
  README.md                   本文件
```

## 运行/演示（需本机安装 Go ≥1.21）
```bash
cd code/ops
make build        # 构建数据服务层
make run          # 后台启动 API 网关（或 ./run.sh demo）
make test         # 指标 API 冒烟
make observe      # 四指标可观测采集
make web          # 打开前端大屏
make stop         # 停止服务
```
或一键：`bash run.sh demo`（构建→启动→自检→可观测→打开大屏→驻留，Ctrl+C 清理）。

## 可观测四指标（对应 10 节）
| 指标 | 采集脚本输出 | 含义 |
|---|---|---|
| 新鲜度 | `dp_data_freshness_seconds` | Gold 最后更新距今秒数 |
| 质量 | `dp_data_quality_score` | 部门健康度均值（0-100） |
| 失败率 | `dp_pipeline_failure_rate` | 探针/管道失败比例（桩） |
| 成本 | `dp_cost_estimate_yuan` | 成本估算（桩，受配额约束） |

输出为 Prometheus 文本格式，可由自建采集器/Pushgateway 抓取，亦可直接导入监控大屏。
