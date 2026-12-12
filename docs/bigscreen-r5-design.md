# 大屏重构 R5 设计：开源借鉴与实施级方案

- 项目：`aiops-sre`（原生 JS SPA + Python 标准库，无构建、无第三方新增依赖）。
- 目标：v1 面板列表升级为 v2 多页组件树；设计器、渲染器、展示端、后端 schema 一次成型。
- 基线：`screen-builder.html` 819 行、`screen-common.js` 1038 行、`screen_templates.py` 364 行、`screen_3d.py` 218 行、`api.py` 1632 行、`db.py` 1087 行。
- 原则：复用 40 个 `SOURCES`、现有 canvas/SVG 渲染与 `$link` 联动；保存只写 v2；不改表结构。

## 一、开源借鉴（6 个项目）

**1. DataV（网络：jsDelivr README）**
- Vue 数据可视化组件库，不是完整编辑器；提供 SVG 边框/装饰、折线、飞线、轮播表、全屏容器。
- 组件以 Vue props/slots 配置，无拖拽画布、无 schema 持久化。
- 自适应由 full-screen 容器承担，本质是固定设计稿缩放。
- 借鉴：装饰边框/标题条、轮播表、全屏缩放容器；对应 `divider`、`scroll-list`、舞台适配。

**2. GoView / dromara（网络：GitHub README）**
- Vue3+TS 低代码平台；拖拽画布、缩放、图层、对齐吸附、组件面板、右侧属性面板。
- 组件 JSON 化；数据请求支持接口配置、过滤器、高级事件；主题预设、本地记忆。
- 保存走后端项目接口，支持预览/发布。
- 借鉴：三栏编辑器、图层树、数据/样式/布局三组属性、请求过滤与主题令牌。

**3. AJ-Report（知识库：GitHub 多次超时）**
- Java 低代码报表/大屏；拖拽布局、数据源与数据集管理、图表组件、预览发布。
- 报表定义与数据集解耦，支持 JDBC/HTTP 数据源；图表基于 ECharts。
- 借鉴：`source + params` 的数据集抽象、发布前预览、按报表授权；对应 `/api/screen/sources`。

**4. vue-big-screen（知识库：仓库/README 404）**
- Vue3 + ECharts + DataV 的单页大屏示例，非完整编辑器。
- 配置驱动的面板数组；图表封装处理 init/resize/dispose；scale 适配固定比例。
- 借鉴：渲染器生命周期、缩放钩子、组件配置与 mock 数据分离。

**5. DataRoom / daidaibg（知识库：README 404）**
- Vue + ECharts 低代码大屏；拖拽组件、图层/属性面板、动画、JSON 配置、比例缩放。
- 借鉴：组件 JSON 形状、图层与属性联动、动画预设；本期只取前两项，动画后置。

**6. iDataV / yyhsong（网络：GitHub raw README）**
- ECharts 大屏案例与模板合集：地图、飞线、3D、热力、旭日图等。
- 模板优先、静态 JSON、全屏演示；无编辑器。
- 借鉴：模板库作为冷启动入口、热力/飞线/3D 数据配方；现有 `screen_3d.py` 已具备。

调研统计：网络 3（DataV、GoView、iDataV），知识库 3（AJ-Report、vue-big-screen、DataRoom）。

## 二、现状走查（真实行号）

| 文件 | 行数 | 事实与债务 |
|---|---|---|
| `screen-builder.html` | 819 | 模板/克隆 `:267-320`；看板列表 `:323-360`；进入编辑 `:363-390`；画布重绘 `:422-506`；点击操作 `:520-544`；自动排序拖拽 `:615-647`；自由拖动/右下角缩放 `:650-690`；保存/发布 `:708-750`；添加面板 `:753-791`；预览 `:793-802`。无多选、标尺、图层、撤销、多页。 |
| `screen-common.js` | 1038 | `SOURCES` 40 个数据源 `:40-92`；`normPanel :167`、`normalizeDefinition :192`、`buildDefinition :210`；联动状态 `:97`、`:226-269`；`buildTable :280`；`renderPanel :569`；`renderBoard :703`；`topologySvg :768`；驾驶舱组件 `:818-929`；`drawChart :931`、`drawBar :941`、`drawPie :955`、`drawLine :975`；`spanColumns :994`、`defaultPos :1000`。 |
| `screen_templates.py` | 364 | 旧 schema `{panels,layout,canvas}`；`_p :13`、`TEMPLATES :32`、`list_templates :319`、`get_template :332`、`clone_definition :339-364`；`LINK_TOKEN="$link" :10`。 |
| `screen_3d.py` | 218 | 4 类 3D 数据：告警热力 `:47`、级别立方体 `:94`、指标散点 `:136`、全国飞线 `:190`；批量合并 `:205`；只读真实查询，异常降级。 |
| `api.py` | 1632 | `_norm_definition :87-135`；`_definition_of :167-175`；静态路由 `:681-686`；模板 GET `:1008-1021`；看板 GET `:1023-1048`；模板克隆 POST `:1556-1579`；看板写 POST `:1581-1625`。所有读写均要求 `screen:designer`。 |
| `db.py` | 1087 | `dashboards` 表 `:73-75`（SQLite）/`:267-270`（MySQL）；`definition TEXT` 存 JSON；读写 `:952-976`；无 schema 版本号。 |
| `views.py` | 2947 | `module=="screen"` 返回 `type:"screen"` `:475-476`；薄包装视图 `:1848-1867`（designer/templates/overall/alertTop10/deptHealth/overview）。 |
| `app.js` | 1806 | screen 视图用 iframe：designer→`/screen-builder`、templates→`?tab=templates`、其余→`/dashboard?focus=...`，`:997-1002`。 |
| `dashboard.html` | 191 | 旧静态驾驶舱，按 `focus` 拼卡片 `:131`；仅作历史入口。 |
| `dashboard-view.html` | 127 | 按 `id` 加载看板，`renderBoard :104`，每 15 秒整页重载 `:124`；无多页/全屏轮播。 |
| `ds-tokens.js` | - | 三态工厂：`DS.empty :342`、`DS.error :351`、`skeleton`，导出 `:382`；新渲染器直接复用。 |

结论：现有“自由排版”只是绝对定位，缺编辑基础设施；`definition` 在前后端各归一化一次且形状不一致；刷新是整页 15 秒重载，无法按组件调度。

## 三、Schema v2（低代码核心）

```json
{
  "version": 2,
  "name": "运维总览",
  "size": {"w": 1920, "h": 1080},
  "theme": {"bg": "#0e1b16", "panel": "#16302a", "text": "#e8f3ee", "muted": "#8fb3a6", "accent": "#2AB381", "border": "#23463c"},
  "linkage": {"enabled": false, "defaultSys": ""},
  "pages": [{
    "id": "p1", "name": "主页", "refreshSec": 15,
    "components": [{
      "id": "c1", "type": "line", "x": 24, "y": 72, "w": 600, "h": 280, "z": 1,
      "locked": false, "hidden": false,
      "style": {"title": "今日告警趋势", "showTitle": true, "bg": "", "color": "", "accent": "", "radius": 8, "opacity": 1, "fontSize": 14, "padding": 12},
      "props": {"smooth": true, "showPoints": false, "unit": "次"},
      "data": {"source": "alert_analysis_trend", "params": {}, "refreshSec": 30, "transform": {"sort": "none", "limit": 24}, "static": null},
      "link": false, "drill": null
    }]
  }]
}
```

- `size` 是设计坐标系，默认 1920×1080；`theme` 在舞台根节点映射为 CSS 变量 `--bs-bg/--bs-panel/--bs-text/--bs-muted/--bs-accent/--bs-border`；`style` 逐组件覆盖。
- `props` 只放类型专属配置；标题统一在 `style.title/showTitle`，避免与文本组件的正文混淆。
- `data.source` 指向 40 个 `SOURCES` 之一，也允许 `source:"" + data.static` 的静态数据；`data.transform` 支持 `sort/none|asc|desc`、`limit`、`filter:{field,op,value}`。
- `link` + 全局 `linkage.sys` 保留联动；`params.sys==="$link"` 作为旧数据兼容占位符，运行时仍由 `currentLinkedSys()` 覆盖。

**兼容迁移（唯一位置：后端 `screen_schema.migrate`）**
1. 支持 v1 数组、`{panels,linkage,layout,canvas}`、已 v2 三种输入；v2 幂等返回。读取在 `_definition_of`（`api.py:167`）调用，写入在 POST 看板/克隆时调用；前端只接收 v2，设计器只产出 v2。
2. v1 固定生成 `pages=[{id:"p1",name:"主页",refreshSec:15}]`；`linkage` 原样保留。
3. `layout="auto"`：12 列流式换算，margin 24、gutter 16、行高 260；`span s` 占 `4s` 列，列宽 `(1920-48-176)/12`，按行游标排布，保留“1/3、2/3、全宽”观感。
4. `layout="free"` 且有 `pos`：按 `canvas`（缺省 1600×900，见 `screen-common.js:186`）到 1920×1080 等比缩放 `x/y/w/h`，四舍五入到 8px 并夹取在画布内；无 `pos` 用与 auto 相同的兜底坐标。
5. `title→style.title`，`maxRows→props.maxRows`，`drill→drill`；`params.sys==="$link"` 时置 `link=true` 并清空占位值。
6. 按 `source` 的 `kind` 推断类型：`summary/bigkpi→metric-card`、`chart→chart`、`table→table`、`topo→topo`、`frame→iframe`、`gauge→progress`、`rank→rank`、`spark→sparkline`、`lights→lights`、`echart2d/echart3d` 同名保留；未知 source 丢弃并记录告警。
7. `layout/canvas/span/pos` 在迁移后不再写入 v2；v2 统一绝对坐标，因此“自动/自由”只是设计器行为，不是存储分支。
8. 读取时未知 `type` 降级为 `placeholder` 渲染器，避免历史数据白屏；写入时未知类型直接 400，不落库。

## 四、组件库（18 个纯 CSS/SVG/canvas 核心 + 4 扩展 + 兼容）

| type | 主要 props | 复用/实现 |
|---|---|---|
| `metric-card` | `columns,unit,prefix,suffix,showTrend` | `renderPanel` summary `:653-660`、`cockpitBigKpi :818` |
| `line` | `smooth,showPoints,unit,yMin,yMax` | `drawChart :931`、`drawLine :975` |
| `area` | `smooth,gradient,unit` | 在 `drawLine :975` 上增加闭合填充路径（约 30 行） |
| `bar` | `horizontal,showValues,maxBarWidth,gap` | `drawBar :941` |
| `hbar` | `showValues,maxItems,barHeight` | `cockpitRank :857` 的条形结构，或新增 `drawHBar` |
| `pie` | `showLegend,showLabels,rose` | `drawPie :955` |
| `donut` | `innerRadius,centerText,showLegend` | `drawPie :955` 挖孔 + `cockpitGauge :828` 圆心文本 |
| `table` | `columns,maxRows,stripe,showHeader` | `buildTable :280` |
| `scroll-list` | `rowHeight,speed,pauseOnHover,columns` | 新增 DOM+CSS 动画；行结构复用 `buildTable` |
| `text` | `text,align,lineHeight,scroll` | 新增 `renderText` |
| `clock` | `format,showDate,showWeek` | 新增定时器渲染器，cleanup 清 interval |
| `date` | `format,showWeek` | 新增 |
| `progress` | `value,max,label,ringWidth,showValue` | `cockpitGauge :828` |
| `liquid` | `variant(wave/arc),value,min,max,thresholds` | 新增 SVG 波浪；arc 复用仪表 |
| `heatmap` | `rows,cols,palette,showAxis,cellGap` | 新增 SVG 网格；数据可来自表格或 3D 批量接口 |
| `image` | `src,fit,alt` | 新增 `<img>`，仅允许 http(s)/相对路径 |
| `iframe` | `url,sandbox` | `renderPanel` frame 分支 `:590-607` |
| `divider` | `variant(line/title),text,color,thickness` | 新增 CSS/SVG 标题条 |
| `rank`（扩展） | `maxItems,showBar,medal,valueSuffix` | `cockpitRank :857` |
| `sparkline`（扩展） | `showLast,area,showAxis` | `cockpitSpark :872` |
| `lights`（扩展） | `columns,maxItems,labelKey,statusKey` | `cockpitLights :909` |
| `topo`（扩展） | `mode,depth,maxNodes` | `topologySvg :768`、`renderPanel :583-589` |
| `chart`（兼容） | v1 图表自动按 `ch.type` 分派 | `drawChart :931` |
| `echart2d/echart3d`（兼容） | 旧参数原样 | `renderEchart2D :412`、`renderEchart3D :471` |

约束：18 个核心 + 4 个扩展全部纯 CSS/SVG/canvas；`echart2d/echart3d` 只服务历史数据，不新增使用，且继续懒加载现有 `/static/libs/echarts*.js`。数据适配层统一产出 `{kind:"kpi|series|table|topo|frame", labels, values, series, columns, rows, summary, chartType}`，渲染器不再直接理解 `/api/view` 的异构响应。

## 五、设计器交互（重写 `screen-builder.html`）

- 画布：1920×1080 舞台，`fit/50%/100%` 三档；滚轮 Ctrl 缩放 25%-200%；空格拖拽平移；顶部/左侧标尺（20px 刻度）；8px 网格与吸附开关；拖动时对其他组件边/中线显示智能参考线。
- 组件面板：按 `group` 分类、搜索、拖入；`TYPE_META` 提供默认宽高（指标卡 300×140、图表 600×320、表格 600×360、文本 300×80）。
- 选择：单击选中、Shift 多选、空白处框选；选中框显示 8 向手柄；拖动移动、8 向 resize（Shift 等比例）、方向键微调 1px / Shift 10px。
- 对齐：左/中/右/上/中/下、水平/垂直等距；图层：置顶/置底/上移/下移、锁定、隐藏；图层面板按 z 倒序，支持拖拽改序。
- 属性面板三组 Tab：数据（source、参数表单、refreshSec、transform、静态 JSON、link、drill）、样式（标题、颜色、边框、圆角、透明度、字号、内边距）、布局（x/y/w/h 数字输入、z、锁定、隐藏）。
- 快捷键：`Ctrl/Cmd+C/V/D` 复制/粘贴/复制副本，`Delete/Backspace` 删除，`Ctrl/Cmd+Z` 撤销、`Shift+Ctrl/Cmd+Z`（或 `Ctrl+Y`）重做，`Ctrl/Cmd+A` 全选，`Esc` 取消选择，`Ctrl/Cmd+S` 保存，`Space` 平移。
- 撤销栈：快照式 50 步；拖动/resize 合并为一次事务；输入框编辑不入栈；新操作清空 redo；快照 JSON 总量超过 8MB 时丢弃最旧项。
- 多页：页签新增/双击重命名/删除（至少保留 1 页）/拖拽排序；每页 `refreshSec` 默认 15，可被组件 `data.refreshSec` 覆盖；`0` 表示不自动刷新。
- 保存/发布：保存 POST v2，脏标记 + 离开提醒；发布 = 保存后 `POST /publish`（仅状态位，不做快照）；预览用本地未保存 definition 在遮罩内渲染；全屏预览先保存草稿再打开 `/screen-view?id=...&page=n`；模板克隆沿用现有弹窗与 `/clone`。
- 文件拆分（必须说明）：`screen-builder.html` 仅保留壳与工具栏（约 180 行）；样式拆 `screen-builder.css`（约 320 行）；逻辑拆 `screen-builder.js`（约 1150 行）。行为全部落在这 3 个文件，不引入框架/构建。

## 六、渲染引擎与展示端

- `screen-common.js` 升级为“注册表 + 适配层 + 舞台”，保留旧导出以兼容 `dashboard-view.html`：
  - `RENDERERS[type](ctx)`，`ctx={el,comp,style,data,theme,scale,api,setState,onLink}`，可返回 `cleanup()`；`TYPE_META[type]={group,title,defaultSize,propsSchema}`。
  - `renderPage(stage,page,ctx)` 按 `x/y/w/h/z` 绝对定位，跳过 `hidden`，按 `locked` 禁止设计器拖动；`renderBoard(container,definition,opts)` 作为旧入口，把 v1 归一化为单页 v2 后调用 `renderPage`。
  - 数据层：`loadComponentData(comp,ctx)` 复用 `SOURCES`、`fetchView :115`、`ensure3DBatch :401`；同 `source+params` 在一次刷新周期内去重并共享 in-flight Promise。
- 自适应舞台：`scale=min(hostW/size.w,hostH/size.h)`，`transform:translate(-50%,-50%) scale(s)` + 50%/50% 定位，背景 letterbox；`ResizeObserver` + `resize` + `fullscreenchange` 防抖重算。任意窗口比例不变形，1920/2560/1440 均按比例缩放。
- Canvas 清晰度：渲染器拿到 `scale`，`canvas.width=round(w*dpr*min(scale,2))`，CSS 尺寸仍为设计尺寸；缩放变化防抖后重绘。SVG 使用 `viewBox` 天然清晰。
- 刷新调度：单 1s 时钟扫描到期组件，组件级 `refreshSec` 优先，页面级兜底；`document.hidden` 暂停，恢复时若已过期立即刷新一次；页面切换/组件删除调用 `cleanup` 并取消定时。
- 状态：加载用 `DS.skeleton`，空用 `DS.empty`，错误用 `DS.error({actLabel:"重试"})` 并委托 `[data-ds-retry]`（`ds-tokens.js:342-365`）；单个组件失败不影响整页。
- 联动：保留 `_link`、`resetLinkage :230`、`setLinkedSys :240`、`onLinkChange :238`；只有 `comp.link` 的组件订阅；翻页/刷新保留 `userPicked`。
- 新建 `code/web/screen-view.html`（全屏展示）：`?id=xx&page=n&rotate=15`；拉取 `/api/dashboards/{id}` 后渲染指定页；底部导航点 + 左右键 + 自动轮播进度条；`rotate=0` 关闭轮播；鼠标 3 秒无操作隐藏光标；`Esc` 退出全屏/返回设计器；`F` 切换全屏；草稿仅在 `screen:designer` 下可看并显示“草稿”角标。
- 展示端策略：`screen-view.html` 为新主入口；`dashboard-view.html` 保留只读兜底并标记 deprecated（旧 id 链接仍可用，下一版本移除）；`dashboard.html` 旧 `focus` 驾驶舱冻结，不再加功能；`app.js:997-1002` 不动。

## 七、后端

- 新增 `code/service/screen_schema.py`（纯函数，无 IO）：
  - 常量：`VERSION=2`、`DEFAULT_SIZE`、`MAX_PAGES=20`、`MAX_COMPONENTS=200/page`、`TYPE_WHITELIST`（18+4+3 兼容）、`SOURCE_CATALOG`（40 条，key/title/group/kind/needsSys/paramSchema/refreshSec）。
  - `migrate(raw)->v2`、`normalize(raw)->v2`（补默认、夹取坐标/尺寸/refreshSec）、`validate(v2)->errors[]`、`normalize_and_validate(raw)`、`catalog()`。
  - 校验：`version/size/pages/components` 必填；`type` 白名单；`x/y/w/h/z` 必须有限数字，w≥40、h≥32，越界夹取不报错；id 唯一（重复则重生成）；`data.source` 必须在目录或为静态数据；`style/props/data` 必须是对象；错误格式 `{path:"pages[0].components[3].x",msg:"..."}`。
- `api.py` 适配：
  - `_definition_of` 改为 `screen_schema.normalize`（读取宽容，不写回）；POST 创建/更新/克隆改为 `normalize_and_validate`（写入严格，400 返回 `details`）；`db.py` 不动，`definition TEXT` 继续存 JSON。
  - 新增 `GET /api/screen/sources`：返回 `{version:2,sources:[...]}`；`paramSchema` 规则：`sys` 枚举、`hours` 整数 6/12/24/48、`depth` 整数、`metric_key` 字符串；刷新建议 KPI 30s、图表 30s、表格 60s、拓扑 60s、3D 60s。
  - 静态路由：在 `api.py:681-686` 段增加 `/screen-view`、`/screen-view.html` → `screen-view.html`。
  - 权限：写沿用 `screen:designer`；读新增 `_screen_view_allowed()`，优先 `screen:view`，并兼容现有 `screen:overall/alertTop10/deptHealth/designer`。注意当前 `iam.py:105-109` 没有 `screen:view`，实施时在菜单种子补该能力或直接按兼容分支放行，避免只读用户 403。
- API 契约：`GET /api/dashboards/{id}` 返回 v2 definition；`POST /api/dashboards`、`POST /api/dashboards/{id}` 接收 v1 或 v2（v1 自动迁移），响应 `{ok:true}`；`/publish`、`/unpublish`、`/delete` 不变；`/api/screen_templates` 仍返回 v1 摘要，`/clone` 落库前转换 v2。

## 八、开发批次与文件边界（三组并行）

| 组 | 独占文件 | 交付 | 依赖 |
|---|---|---|---|
| A 后端 | `code/service/screen_schema.py`（新）、`code/service/api.py`（仅 screen 段/静态路由）、`code/tests/test_screen_schema.py`、`code/tests/test_screen_api_contract.py` | 迁移、校验、sources、screen-view 路由 | 无；先冻结本文章节三/七契约 |
| B 渲染 | `code/web/screen-common.js`、`code/web/screen-view.html`（新）、`code/tests/test_screen_renderer_contract.py` | RENDERERS、舞台缩放、调度、展示页 | 依赖 A 的 v2 形状（可先按契约开发） |
| C 设计器 | `code/web/screen-builder.html`、`screen-builder.css`（新）、`screen-builder.js`（新）、`code/tests/test_screen_builder_dom.py` | 画布、拖拽、属性、图层、撤销、多页 | 依赖 B 的 `ScreenCommon` v2 接口 |

- 共享契约（先冻结再并行）：Schema v2 形状；`RENDERERS[type](ctx)` 与 `TYPE_META`；`ScreenCommon` 导出 `renderPage/renderBoard/loadComponentData/applyStageScale/scheduleRefresh/SOURCES/TYPE_META`；`GET /api/screen/sources` 与看板读写响应；类型白名单与 `SOURCE_CATALOG`。
- 并行关系：A、B 立即并行；C 在 B 提交“接口骨架（空渲染器也可）”后启动，避免等待全部渲染器完成；合并顺序 A→B→C，C 联调时只改自己 3 个文件。`db.py`、`views.py`、`screen_templates.py` 不改；`app.js` 不改。

## 九、验收标准

- Python（`cd code && python3 -m unittest discover -s tests -v`，沿用现有 unittest 风格，参考 `code/tests/test_runtime_topology.py`）：
  - 迁移 16 例：`null/[]`、v1 数组、v1 对象、v2 幂等、span 0/-1/99、pos 缺失/字符串/越界、`$link`、非法 drill、未知 source、缺 canvas、canvas 倒置、auto+pos、重复 id、未知 type。
  - 校验：非对象、size 非法、pages 空/超 20、组件超 200、type 非白名单、坐标 NaN、source 未知、refreshSec 越界；错误 path 精确。
  - API 契约：POST v1→GET v2；非法 400 + details；`/api/screen/sources` 40 条且 key 唯一；clone 落库为 v2；读取权限兼容只读角色。
- 前端 DOM 断言（标准库 `html.parser`/正则静态检查，避免新增依赖；也可在浏览器控制台执行同款断言）：
  - 设计器存在 `#palette/#viewport/#stage/#propsPanel/#layerPanel/#pageTabs`、8 个 resize 手柄、三类快捷键绑定字符串。
  - 渲染器 `RENDERERS` 18 个核心 type 齐全，存在 `applyStageScale`、`scheduleRefresh`、`TYPE_META`；`screen-view.html` 不新增第三方图表 `<script>`。
- 手工：模板克隆 → 增删组件 → 拖动/8 向缩放/对齐/锁定/隐藏 → 撤销 10 次 → 新增第 2 页 → 保存 → 预览 → `screen-view` 全屏；在 1920×1080、2560×1440、1440×900 下无变形、有 letterbox；15 秒刷新与表格行联动正常；`Esc` 退出。
- 性能：单页 30 组件 / 15 秒刷新无重复请求；同 source+params 单周期仅 1 次；3D 实例 ≤2；隐藏标签页停止请求。

## 十、关键风险与对策

- 迁移兼容：span→坐标与 1600×900→1920×1080 缩放会带来像素级偏移；用固定 golden 用例锁定 12 列公式与 free 缩放，迁移幂等，读取不写回，首次保存才升级，避免批量破坏。
- 自适应：letterbox 在超宽/竖屏留黑边；Canvas 放大到 2560 可能发虚；用 `dpr*scale`（上限 2）重设 backing store，超宽屏允许 `contain` 与主题背景，不拉伸。
- 性能：组件级定时器易造成请求风暴；中央调度 + source+params 去重 + in-flight 合并 + Page Visibility 暂停 + 单页 200 组件上限。
- 撤销内存：50 份 JSON 快照可能占数十 MB；限制快照总字节、拖动合并事务、超限丢最旧。
- 权限：现有 IAM 无 `screen:view`，只读用户可能 403；先按 `screen:overall` 等兼容，再补种子能力，并加契约测试防回归。
- 旧依赖：`echart2d/echart3d` 依赖本地 ECharts/WebGL；无 WebGL 时沿用现有降级提示，不计入新 18 组件。
- 发布模型：仅 status 位、无快照，发布期间编辑会影响线上；本期接受并在 UI 提示，后续再加版本表；多用户并发保存存在后写覆盖，本期不做乐观锁。
- 安全：`iframe.url`、`image.src` 做协议白名单；文本默认不解析 HTML；drill 仅允许内部 module/sub。

## 十一、规模预估与裁剪

| 项 | 预估行数 |
|---|---|
| `screen-builder.html/css/js` | 180 + 320 + 1150 = 1650 |
| `screen-common.js` 净增（1038→约 1388） | 350 |
| `screen-view.html` | 200 |
| `screen_schema.py` + `api.py` 增量 | 320 + 130 = 450 |
| 测试（后端 + 前端契约） | 200 |
| 合计 | 约 2850（前端 2200 / 后端 450 / 测试 200） |

超 3200 时按序裁剪：组件动画、页签拖拽排序、智能参考线、框选多选、热力图日历模式；保留迁移/校验、18 组件、舞台缩放、撤销、多页、screen-view、API 契约。
