# 阶段08前端空预算与历史版本兼容

2026-12-06，工单 #14。经理批准的本次生产文件仅 `code/web/sre-pilot.js`；未改后端、HTML/CSS、其他前端文件或阶段09策略，未联系/绕过停在CLI dialog中的前端成员。

## 修复内容

- 数值先检查类型及有限性，再格式化。null/undefined/NaN/Infinity/数值字符串显示“未知”，不隐式变0，不调用未知值的toFixed。合法0仍显示0，负预算保留负号；时刻缺失显示“未知时间”。
- review/status的预算、剩余比例、目标、实测、燃尽、事件数/时长等使用安全格式。数据新鲜不等于SLO达标，零流量、来源降级、定义不可比较、目标未知等明确标识。
- 月报不再固定声称“按当前SLO目标复算”。event_time_versions明确按事件时间版本分段，未知历史不回填；无口径证据时不编造说明。
- 展示目标版本、定义版本、UTC ISO区间、目标/计数/预算/质量。mixed_targets或多个目标版本不能显示虚构的单一目标；未知历史单列。缺区间边界时写“边界未记录”，不假设半开规则。
- 单SLI最多展示前100段，并说明总段数/截断；未知段总数检查完整列表，不能因未知段落在100段以后而隐藏。没有在客户端重算、合并预算或新增门槛。

## 保存的证据

| 文件 | 用途 |
|---|---|
| code/tests/frontend/export_stage08_fixture.py | 真实环回HTTP Handler、临时SQLite与会话，生成确定性业务计数场景；结束自动停服并清理 |
| code/tests/frontend/stage08-api-fixture.json | 4组真实API响应及来源SHA256；不包含Cookie/会话凭证或生产数据 |
| code/tests/frontend/test_stage08_dom.cjs | 加载实际HTML和sre-pilot.js；同严格脚本作用域追加仅测试回调，模拟fetch重放真实响应 |
| code/tests/frontend/stage08-dom-result.json | jsdom版本、JS/HTML/fixture哈希、6场景结果和真实响应场景的渲染文本 |
| code/tests/frontend/test_legacy_sre_dom.cjs | 保存既有临时DOM回归脚本并修正可移植根路径，避免依赖原临时脚本才能复现 |

4个真实响应场景：缺数据、已知负预算、多已知目标版本、混合未知历史及实时定义不合格。“多已知目标”仅指有值样本的目标已知；服务创建之前的空区间仍如实显示未知。另有2个明确合成扰动场景：非有限/缺失数值与边界；105段的截断及最后未知段。合成扰动不是服务器真实返回NaN或真实业务观测。

## 可复现命令与实际结果

当前可用环境：Node v20.20.2、已有jsdom 26.1.0（本机 `/tmp/aiops-frontend-verify/node_modules`）。复用现有测试依赖，没有联网安装或修改项目依赖。其他机器需在已批准测试环境中提供相应jsdom解析路径；脚本不会自动安装。

仓库根目录执行：

```sh
python3 code/tests/frontend/export_stage08_fixture.py
NODE_PATH=/tmp/aiops-frontend-verify/node_modules node code/tests/frontend/test_stage08_dom.cjs
NODE_PATH=/tmp/aiops-frontend-verify/node_modules node code/tests/frontend/test_legacy_sre_dom.cjs
node --check code/web/sre-pilot.js
node --check code/tests/frontend/test_stage08_dom.cjs
git diff --check
```

实际导出4组响应，server_stopped=true、temporary_data_removed=true；DOM 6场景全部通过，退出0。旧交互回归通过：初始化/无数据、值班、策略、班次增删、准入拒绝、时间线版本、服务检索及记录筛选，退出0。两份JS语法及diff检查退出0。DOM渲染发起的模拟请求均为GET，不执行真实写入。后端本轮未改动，未无故重跑已由经理验收的161项。

红灯：在实际API混合未知响应下原脚本render于null.toFixed抛TypeError；修复后通过。补充空区间边界测试又复现新helper对null.startsWith的错误，已改为明确未知边界并通过。测试工具自身先修正严格eval不可跨作用域访问函数及关闭DOM前toggle事件未排空问题；这些不是产品缺陷，不混写为后端修复。

最终文件SHA256：

| 文件 | SHA256 |
|---|---|
| code/web/sre-pilot.js | fbebb332c9fa0d2b4138668a97ff12d5fa3752ed12b6b264102bdc6c2850abad |
| stage08-api-fixture.json | 7dc2546eaa0b9bed80a1d76d78cfb04f35ab2b8e9a9f58efd074feab949fbf2a |
| stage08-dom-result.json | e0025dd961787fab2a0957b8d92b3f08fad2be0408c095283564646eb5d282d9 |

重新导出时实体更新时间等元数据可能变化，fixture哈希会随之变化；这些哈希定位本次证据，不承诺重放导出字节完全相同。

## 边界与回退

已修复原 [后端交付记录](sre-stage08-sli-delivery.md) 中登记的预算null及固定文案兼容点；本次证据仍不是浏览器真实页面接实时API的端到端测试。DOM阶段fetch为响应重放；CSS布局、视觉、窄屏、键盘和真实浏览器留待阶段28–30，未扩大真实MySQL/TLS/Prometheus/生产验证结论。

没有生产发布、线上停机或新增云资源费用。回退仅还原本次sre-pilot.js展示差异及相应测试证据，不动其他人的前序修改；若后端继续返回unknown预算，回退旧JS会重新触发渲染异常，不能单独回退后宣称兼容。发布后观察未知值是否显示为0、版本区间/未知历史、负预算显示及浏览器控制台错误。提交经理独立验收，不自行关闭工单。
