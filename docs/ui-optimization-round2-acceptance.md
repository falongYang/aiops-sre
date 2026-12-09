# UI 纵深优化（第二轮）· 验收报告

> 日期：2026-12-09 · 关联规划：[2026-12-09-ui-optimization-round2.md](superpowers/plans/2026-12-09-ui-optimization-round2.md)
> 基线：第一轮 P1–P7（commit `51c9797`）· 结论：**Q1–Q7 全部通过验收，零回归**。

---

## 1. 本轮目标与证据方法

用户要求「在整个项目的 UI 上进行优化……全面推进规划好的开发阶段，全部验收后告诉我」。第二轮以**真实截图证据驱动**：首次通过本机 headless Chrome（`visual-harness.cjs`）拿到已登录态页面截图，先定位 5 个真实视觉问题，再逐项修复与复验。

问题清单（来自截图，不靠想象）：

| # | 位置 | 现象 | 修复 |
|---|---|---|---|
| Q2 | 登录页 | 演示账号为一整段 11px 文字墙，5 账号角色混排 | 结构化角色卡（徽标 + 账号 + 密码），点击填入不自动提交 |
| Q3 | 顶栏 | 1600/1280 下 10+ 按钮单行挤压 | 响应式 icon-only（≤1400 隐藏次要按钮文字，≤1120 隐藏用户/同步/退出文字），完整标签保留在 `title` |
| Q4 | 侧栏 | 「最近访问/运维总览」与「工作台」间约 40px 空白 | `.sb-extras:empty{display:none}` + 空态容器，最近访问独立成组 |
| Q5 | KPI 卡 | `0%`/`-`/`—` 中性灰无语义；下半留白大 | flex 布局 + `.kpi-delta.none` 语义色 chip；保留「升=坏」平台语义 |
| Q6 | 暗色主题 | 全站无令牌、无切换入口 | 完整 `--ds-*` 暗色令牌 + 历史变量重绑 + 顶栏切换按钮 + iframe `ops:theme` 传播 + `?theme=dark` 深链 |

## 2. 新增/修改文件（含 SHA-256）

| 文件 | SHA-256 | 用途 |
|---|---|---|
| `code/web/app.js` | `6cf021b5f29c1a967845e4002411eff3b5d2c8affc8ff8af3124c37534dcefc7` | 主题切换/持久化/iframe 传播、演示账号填入、顶栏主题按钮 |
| `code/web/design-system.css` | `c8d124d5396aa709b9942605d8c700ccb002ed71e3f4b781c6f69e2778653b0d` | Q2–Q6 叠加式样式（+199 行） |
| `code/web/portal.html` | `91caa5826fc61893404c436fc8bbe0355d9ca9dc9f96a868070b27473e8d7fee` | 登录页演示账号结构化 |
| `code/web/verification/visual-harness.cjs` | `031540a62295647702d2a3dc5f45a669c5c1f4175567694a712a009b1db7cc32` | 真实截图 harness（sid 注入 / 亮暗 / 多分辨率） |
| `docs/superpowers/plans/2026-12-09-ui-optimization-round2.md` | `bdfbdf488073fca8d3f59364abb78a2dfe774c8ed30d6d57ebd3d47f9d14685a` | 第二轮规划文档 |

镜像：`ops_publish/web/` 下 `app.js`、`design-system.css`、`portal.html`、`verification/visual-harness.cjs` 与 `code/web/` **字节一致**（cmp 校验通过）。

## 3. 关键设计决策

- **叠加式、向后兼容**：不删历史类名、不改后端、不改 `/api/view` 数据契约；全部靠 CSS token + 少量 DOM 增强。
- **主题深链与传播**：`?theme=dark` 显式参数优先于 `localStorage`，便于视觉验收与分享；复用既有 `ops:theme` postMessage 协议向 iframe 子页同步，避免子页亮暗割裂。
- **git 提交范围**：代码/规划/验收文档与 `ops_publish/web` 运行镜像同提交（承袭第一轮 51c9797 的双目录提交惯例）；运行时副作用（`.ops.log/.ops.port`、`data/lake/*.json`、`data/ops.db`）在提交前已 `git checkout` 恢复，不入库。

## 4. 验收命令与结果

| 项目 | 命令 | 结果 |
|---|---|---|
| 语法 | `node --check code/web/app.js` | ✅ PASS |
| 差异空白 | `git diff --check` | ✅ PASS |
| 前端专项 ×11 | `NODE_PATH=…/jsdom node [-r /tmp/jsdom-crypto-shim.cjs] <test.cjs>` | ✅ 11/11 PASS |
| Python 全量 | `PYTHONPATH=code python3 -W always::ResourceWarning -m unittest discover -s code/tests -q` | ✅ **Ran 584 tests in 137.761s OK** |
| 视觉截图 | `node code/web/verification/visual-harness.cjs --out … --w 1600/1280 --path /[?theme=dark]` | ✅ 4 张关键截图人工判读通过 |
| 镜像一致性 | `cmp code/web/<f> ops_publish/web/<f>` | ✅ 3/3 字节一致 |

**视觉证据（SHA-256）**：
- 总览 1600 亮色：`affacc6e52fe3586ce4deabb7ed4b830ee632e84ad4de484688509dcec56efa0`
- 总览 1280 亮色：`1bc3595f9f5b3b90cbfe9a35cdf2e23a33174d06a725b6763e5144c36c9080d9`
- 总览 1600 暗色：`caf9808e57aab9e823f2e885db2d4ce45aebe6d646e8a55e09d3bb71af7f5a8a`
- 登录页 1000：`31f27ee27804c9b477903206cedb2e7c3f9995eb03e0fbe6799bb7554a306e42`

## 5. 已知限制

- 前端专项的 `stage14-races.cjs` 依赖 `crypto.randomUUID()`，本机 jsdom 16.7 无 `window.crypto`，通过 `-r /tmp/jsdom-crypto-shim.cjs` 注入 `node:crypto.webcrypto` 后通过（jsdom 14.1 无 `replaceChildren` 不可用）；这是**测试环境依赖问题，非产品回归**。
- Python 回归中 kafka / pyiceberg 相关的 ResourceWarning 仅为环境提示，584 测试全部 OK。
- 视觉 harness 依赖本机 Google Chrome 绝对路径 `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`；其他环境需调整脚本常量。
