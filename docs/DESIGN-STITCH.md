# Stitch 设计流程与复现说明

## 当前生效版本 · 2026-12-15

当前权威为项目负责人提供的 [淡鹅黄设计规范原文](../design_system.md)，与最新私有 [Stitch 核心网页12页项目](https://stitch.google.com/projects/17920190138389232475) 的 DESIGN.md 一致（SHA-256 `5fd2414472ef230c562e112faf18a5730ac10c1226db66df312907bbe83fa723`）。参考 [组件贴纸页](../components/README.md) 及 [Stitch 令牌原始配置](../tailwind.config.js)。旧蓝色、深色导航、五步流程说明仅属下面的历史记录，不再指导当前 UI。

当前设计范围：01 项目列表/新建，02 项目主页，03–08 六步优化流程（materials/evaluate/baseline/optimize/verify/decide），09 运行详情，10 人工盲评，11 独立验证报告，12 全局模型设置。每页一份最新生成的 SCREEN；同页不同测试数据、移动响应式和历史状态不是新的独立设计页。辅助功能继承公用组件，不扩张产品范围。原型演示值、静态选项不得取代真实数据；现有路由、事件、标识、API、评价和安全门禁为业务真值。页面本地运行，不依赖外网 CDN。

### 第二轮：其余页面及共享交互

- 主版保留 25 种可达路由：首轮 12 核心视图不重复改造，其余 13 类（高级数据/标准/标注/评价器/提示词/试运行/实验/运行列表/验收/使用反馈、兼容学习、项目内模型设置、名词解释）共享导航、色彩、字体、标题、卡片、表单、状态标识及响应式表格。页面说明应写清业务动作，不能使用同一项目名称代替页面标题。
- 单机轻量版的 8 类页面同样使用淡鹅黄语义色、留白、主次按钮、卡片及状态摘要；保留真实运行、费用、独立验收/未验证判定与原有数据边界，不将演示数据当作业务状态。
- 320–1280px 宽布局须能自然回流，表单和表格不撑出页面。长提示词、输出及日志区域可键盘访问；不使用固定尺寸裁切关键按钮或警告。导航、异步请求与历史版本回看不得覆盖其他页面的未保存草稿。
- 设计规范原文保持不动，本节补充落地规则。复查可运行二轮专项 `scripts/browser_secondary.py` 和 `scripts/browser_dialogs.py`，以及原导航、预算、Inspector、主版协议和 Lite evidence 回归。

### 主版、单机版：统一确认弹窗

- 普通确认、费用/版本变更提示和不可逆删除共用原生 `<dialog>`。白色卡片、暖沙边框、鹅黄主按钮、同位取消按钮；不可逆删除用规范内的错误色，费用警告用语义提示色。保留动作后果与原有业务护栏，不给可撤回的归档新增步骤。
- 首焦点为取消，Tab 不跳出弹窗；关闭、Esc、从遮罩外侧完整点按都不提交操作。短屏只滚动说明区，保留底部操作；文本一律以纯文本渲染。路由变更撤销未确认弹窗，离开后才返回的请求不展示旧确认。金额和次数错误显示在输入下方，输入框回车不启动调用。
- 两个版本继续使用各自已有的静态入口。维护时同时更新 `web/index.html` 与 `prompt-lab/static/index.html` 的 `pl-dialog-core`、`pl-dialog-styles`，正文须逐字节一致；`python -m pytest tests/test_dialog_contract.py -q` 会检出漂移和原生浏览器确认/输入框回归。不要直接复制第三套弹窗。
- 交互可用 `python scripts/browser_dialogs.py --browser <Chromium> --output <输出目录>` 复跑；只创建独立临时数据库、合成测试资料与本地回环模型。提供 `--before <基线检出目录>` 可对照旧主版截图与旧单机版的原生事件；浏览器系统弹窗不在网页截图中，旧单机版截图仅是当时的后台页面，原提示和弹窗类型从 Chromium 事件记录。

---

## 历史记录（2026-10-04，仅供追溯）

日期：2026-10-04

## 用途

用 Google Stitch（MCP）为「提示词优化实验室」生成统一的 UI 设计方向，并把设计语言落地到本仓库的 `web/style.css`。所有生成的界面均为设计参考；线上运行的是本地实现，无任何 Stitch 运行时依赖。

## 连接方式

ZCode 客户端已在 `~/.zcode/cli/config.json` 配置 stitch MCP（`https://stitch.googleapis.com/mcp` + API Key）。
当会话未把 stitch 加载为原生工具时，可用仓库内的直连客户端（等价 JSON-RPC over HTTP）：

```bash
python scripts/stitch_client.py list_tools
python scripts/stitch_client.py call list_projects '{}'
```

## 本项目的设计资产

- Stitch 项目：`projects/18064636938297398645`（提示词优化实验室，PRIVATE）
- 设计系统：`assets/4194675638610718646`
  - 浅色模式，品牌蓝 `#2456D6`，成功 `#178A4C`，警示 `#B25E09`，中性底 `#F4F6FA`
  - 字体：PLUS_JAKARTA_SANS（标题）/ IBM_PLEX_SANS（正文），圆角 ROUND_EIGHT
  - 设计规范（designMd）：中文优先、卡片骨架、左侧深蓝导航、五步流程胶囊、统计小卡、提示块；禁止暴露内部编号与英文状态码
- 已生成页面（16 张，覆盖全部页面）：
  - 五步流程：`项目列表首页` 461f9ad8、`准备材料` d8a49afc、`确认怎么评` 50b2c6ba、
    `运行详情`（原始测评/自动优化共用）7b52f390、`验证与使用·报告` 967ca5c3
  - 高级功能：`案例与数据` e95ded5c、`评价标准` 3d7ec789、`人工标注` ff9a69c4、
    `评价器校准` 53041eff、`提示词版本库` 856ccd70、`试运行` 2927071e、
    `实验配置` 45403a03、`验收报告` 1037bcc6、`使用与反馈` a324ebf6
  - 全局：`模型设置` 6712d7ba、`名词解释` 68cf22ab

本地参考副本：`data/stitch_*.html`（data/ 目录不入库，可用 `get_screen` 重新下载）。

## 已落地到本仓库的设计元素

| Stitch 设计元素 | 本地实现 |
|---|---|
| 三列软彩底清单 + 头部徽标 | 首页值主张 `.vp-col.green/.orange/.blue` + `.vp-badge` |
| 流程高亮链（先测现状→…） | 首页 `.flow-chips/.flow-chip` |
| 五类结论图例卡 | 验证页 `.legend-row/.legend-chip`（中文结论+通俗解释） |
| 侧边栏「本地计算·隐私零上传」信任框 | `index.html` `.side-note` |
| 怎么看这份报告 / 建议下一步 | 报告页 `.tip` / `.next-step-box`（v1.1 已有，v1.2 保留） |
| 卡片标题蓝色竖条 | 全局 `.card > b:first-child::before` |
| 运行详情顶部三统计卡（含未锁定橙色提醒） | `.stat-hero` + `.stat.attention` |
| 材料页底部吸底操作条 + 就绪度 4 项进度 | `.action-bar` + `.ready-bar`（目标/提示词/案例/分组） |
| 数据页集合状态圆点胶囊 / 当前集合高亮 / 配比统计行 | `.pill.dot` / `.nowrap-actions button.current` / `.ratio-line` |
| 名词解释两列卡（编号+是什么/为什么需要分块） | `.gloss-grid/.gloss-card/.gloss-block` |
| 统一确认弹窗（替代原生 confirm） | `.modal-overlay/.modal` + `uiConfirm()`（删除项目=红、部分导入=橙、锁定分组=蓝） |
| 高级页统一「这一页做什么」引导头 | `advIntro()`（9 个高级页） |
| 全局设置页页头 / 验证页底部操作条 | `pageSettingsGlobal` / `.action-bar` |

注意：生成稿里的 Material Symbols 图标字体未采用——本地应用必须完全离线可用，图标一律不用外部字体。

## 复现 / 继续生成

```bash
# 列出已有屏幕
python scripts/stitch_client.py call list_screens '{"projectId": "18064636938297398645"}'
# 生成新页面（耗时数分钟，勿重试）
python scripts/stitch_client.py call generate_screen_from_text '{"projectId": "18064636938297398645", "prompt": "……", "deviceType": "DESKTOP", "designSystem": "assets/4194675638610718646", "modelId": "GEMINI_3_8_FLASH"}'
```
