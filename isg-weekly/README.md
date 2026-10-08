# 信息系统组 · 周报看板（isg-weekly）0.1.0

小组成员填写和随时更新自己的周报，同服务器的登录成员刷新后即可阅读最新内容与看板。支持跨周续写和历史补录，继续使用 SQLite 与 React 前端。产品范围见 [ROADMAP.md](ROADMAP.md)。

## 文档导航

- [README.md](README.md)：当前行为、本地运行、测试、数据迁移与 API。
- [ROADMAP.md](ROADMAP.md)：0.1.0 产品范围、验收标准与后续需求池。
- [deploy/DEPLOY.md](deploy/DEPLOY.md)：Linux VPS 部署与日常运维。

`backup-pre-phase1/source/` 内的文档属于改造前源码快照，仅用于历史核对，不作为当前操作指南。旧“一期 / 二期”名称仍用于识别已有迁移脚本和前端目录，不代表正式版本号。

## 行为速览

- **周规则**：按北京时间（Asia/Shanghai）每周一 00:00 自动创建**空白**新周，不复制上周任何内容；周标签带年份（`2026.9.28`）。
- **录入结构**：事项 = 工作类目（必填，全组共享、只增不删）+ 标题（必填）+ 本周工作内容和进展（必填）+ 状态（进行中/已完成/停滞）+ 卡点和风险（停滞时必填）+ 下周计划（选填）+ 进度百分比（选填可空，空 ≠ 0%；已完成且非空自动记 100%）。
- **有效事项**：类目存在且标题、本周内容去空白后非空。看板、个人页、排序和 HTML 汇报导出按有效事项展示；全量 JSON 保留所有记录。历史无效记录保留在库，本人可在编辑模式底部「历史草稿」中完善或删除。
- **权限**：本人可增改删排自己的事项（含历史周），所有登录成员可读；页面显示最后更新时间（北京时间）。仅 `maintainers` 配置中的维护者可新增成员、重置密码，当前为李晓风；重置密码会撤销目标成员的已有会话。维护者也不能直接编辑他人的事项。
- **小组看板**：网站展示事项统计与分布、成员进展概览、本周需关注；统计使用独立边框容器并默认展开，成员概览显示总述、前 3 项进展及更新时间，点击可查看该成员在所选周的完整周报。概览与分布区区分「未填写 / 仅总述 / 有事项」，有事项人数不表示整份周报已经完成。导出的 HTML 小组统计页仅含统计与需关注，个人周报放在各自的姓名栏目中。
- **更新与共享**：事项、总述明确保存，排序自动保存；本人保存后自动刷新，其他成员点击统一「刷新」按钮或刷新浏览器。复制链接后，组员登录仍定位原周与成员；会话过期保留目标地址。
- **未保存保护**：返回阅读、弹窗关闭、切周、成员切换、刷新、退出登录和浏览器离开均保护未保存输入；保存失败保留输入，保存成功但刷新失败单独提示并可重试。
- **跨周续写**：「继续已有事项」带入上次标题、类目、状态和百分比；本周进展、卡点与下周计划留空，上次内容只读参考。保存后才计入本周；可跳过一周，完成后不默认推荐，历史记录可主动「继续到本周」。
- **历史回看**：北京时间业务周标明本周或历史周报；历史默认阅读，本人可以「补录／修改」。各周内容、状态独立保留，无发布、审批或封存步骤。
- **个人周报页**：无分享链接时登录默认进入我的本周编辑页；分享链接保留原周次和阅读目标。空总述缩为“添加本周概述”入口，事项按汇报顺序全文展开，即周会投屏页；编辑模式含 dnd-kit 拖拽排序 + 上移/下移自动保存。
- **填写表单**：标题和本周进展优先，保留类目、状态和下周计划；风险按需展开，停滞或已有风险时自动展开；百分比收进更多选项，已有数值时展开；新增类目改为次级入口。
- **导出**：顶部统一“导出”菜单提供当前所选周的完整汇报 HTML，包含统计与分布、关注事项及全员完整周报；头像菜单的全量 JSON 导出保留全部旧字段与历史记录。

## 快速开始（本地）

全新数据目录默认只初始化账号、类目和当前空白周，不导入历史示例周报。已有本地数据库保持原样。VPS 首次上线请按下面的「数据库初始化与 VPS 首次上线」流程执行。

```bash
npm --prefix web install    # 安装前端依赖（web/，首次或依赖变化时）
npm run build:web           # 构建前端到 web/dist（之后 node server.js 即服务新前端）
node server.js              # 需要 Node ≥ 22.13
# 打开 http://localhost:3210
# 初始账号：李晓风 / 文品 / 刘志鹏 / 陈珈佑，密码统一 0000（首次登录强制修改）
```

前端开发（热更新，/api 代理到 3210）：

```bash
node server.js            # 终端 1：API 服务
npm run dev:web           # 终端 2：Vite dev，http://localhost:5173
```

静态目录优先级：`config.json` 的 `webDir`（默认 `web/dist`）存在且含 `index.html` 时服务二期构建产物；否则回退 `public/`（一期旧前端，保留作回退）。改回退只需删掉/改名 `web/dist` 或移除 `webDir` 字段后重启。

## 数据库初始化与 VPS 首次上线

**代码和运行数据分开管理。** 本地 `data/` 与 `backup-pre-phase1/` 不提交到 Git；发布工具也不会把它们放入运行版本。VPS 使用自己的 `~/apps/isg-weekly/shared/data/isg.db`，与本机数据库没有同步关系。之后发布新版本只升级库结构，保留线上填写的数据。

这里的「空库」指**没有任何历史周报或事项**：保留 4 个初始账号和 7 个工作类目，并创建北京时间当前空白周，方便直接登录。没有个人工作重点、总述、事项、任务或会话；首次访问后可能生成空白的成员周报行，仍不包含工作内容。

### 推荐：VPS 发布时自动初始化

1. 本地提交所需代码并推送版本标签，见 [完整部署指南](deploy/DEPLOY.md)。不要上传本地数据库或备份。
2. 在 VPS 获取代码并执行首次发布：

   ```bash
   git clone git@github.com:vincent19951222/workspace.git ~/workspace
   cd ~/workspace/isg-weekly
   node deploy/release.cjs v0.1.0 --repo git@github.com:vincent19951222/workspace.git
   ```

3. 发布工具生成独立的 `shared/config.json` 和随机初始密码，通过临时库启动检查后，自动执行空库初始化并启动服务。不需要再手动运行 init。
4. 配置 HTTPS，使用李晓风账号和配置中的初始密码登录，修改密码；确认看板为当前空白周、0 项事项，再开始填写。

### 手动初始化（自定义部署或单独验证）

准备自己的配置文件，参考仓库 `config.json`；将 `dataDir` 指向一个**尚无数据库**的独立目录，VPS 使用绝对路径；设置 `host: "127.0.0.1"`、自己的 `initialPassword` 和 `includeDemoData: false`。然后在项目目录执行：

```bash
npm run init -- --config /绝对路径/config.json
ISG_CONFIG=/绝对路径/config.json node server.js
```

初始化使用指定配置的密码，不打印密码、不监听端口。命令拒绝已有 `isg.db`、WAL 或 SHM 文件，**没有覆盖、清空或强制重置选项**。正常升级不运行 init；用原配置和数据目录启动即可。若初始化失败，先检查原因与留下的文件，不要直接删库重试。已存在的本地库不会因这次修改被清空。

新库也可以由首次启动自动创建，默认不导入示例。`includeDemoData: true` 仅供本地回归测试使用，不能用于空库 init；修改此项不会清除已有的示例或线上数据。

注意：停止追踪数据文件不会清除旧 Git 提交里的副本。普通 Git clone 与发布工具的仓库缓存仍可能包含历史数据；运行版本不使用这些副本。如要求 VPS 连 Git 历史中的数据副本也不能接收，发布前须另外清理仓库历史或使用只含代码的新仓库。

## HTML 汇报导出

选择要汇报的周次，在顶部点击「导出 → 当前周完整汇报 HTML」。无论当前查看小组看板还是个人页，都下载这一周的全员汇报，文件名为 `信息系统组周报-2026.9.28.html`。

导出时重新读取全员最新已保存数据；未保存的编辑不会导出，也不会被清空。页面提供不阻挡操作的进度面板，按「读取数据 → 嵌入字体 → 生成文件 → 发起下载」展示实际完成步骤和字体数量；成功提示到浏览器下载列表查看文件，失败可在面板内重试或关闭，不下载不完整文件。文件默认显示「小组统计」，仅含统计与本周需关注；点击姓名显示该成员自己的完整周报，不在统计页汇总全员工作总结。所有成员内容仍完整内嵌在同一个文件中，不包含历史草稿；李晓风排在最后，关注事项直接打开对应成员栏目并定位事项。

HTML 内嵌 CSS、四种字重的字体和必要的页内导航 JS，无需登录、API、网络或其他资源。可以直接双击打开，或将这一个文件上传到静态服务器展示。导出时间按北京时间标注；这是固定快照，后续保存不会自动同步，需要重新导出。浏览器禁用 JS 时仍可通过 CSS 与目录链接切换栏目、阅读每个人的完整内容。

## 测试

```bash
npm test                  # 9 项初始化 + 102 项基础与权限 + 32 项跨周回归，全部使用临时库
npm run typecheck:web     # TypeScript 检查
npm run build:web         # 生产构建
```

浏览器验收 `node test/browser-v010.cjs` 需要环境中已有 Playwright 和 Chrome；可通过 `ISG_PLAYWRIGHT_PATH` 指定外部 Playwright 模块路径。脚本启动独立端口和临时库，验证共享、未保存保护、失败恢复、链接定位、乱序响应、键盘及响应式阅读，不写入真实成员数据。

HTML 导出专项验收：先执行 `npm run build:web`，再运行 `node test/browser-html-export.cjs`（同样支持 `ISG_PLAYWRIGHT_PATH`）。使用模拟数据和临时静态服务器，验证独立文件、离线字体、特殊文本、导出失败恢复、未保存保护及桌面/手机布局。

2026-10-08 小组试用调整验证：134 项后端回归、类型检查、生产构建和 24 项浏览器流程全部通过，另有 11 项 HTML 导出专项检查。浏览器测试覆盖默认填写入口、折叠字段、维护者菜单、HTML 下载，以及 320/390/768/1440 宽度的阅读与表单。初始化回归额外验证空白数据、防覆盖及已有库保留。构建仍提示主 JS 分包超过 500 kB；不影响功能验收。

## 数据迁移

### 0.1.0 事项身份迁移

全新库和已完成一期迁移的库在启动时，事务执行版本化、幂等的 `tasks_v010` 结构升级：新增 `tasks`，为 `items` 补 `task_id`，逐条给旧记录独立身份，不按同名合并；记录 ID、原字段和时间保持不变。唯一索引约束同一成员、同一周、同一身份仅一条记录。失败回滚整个升级。

运行库升级前先在临时副本演练并核对内容。尚未完成一期迁移的老库仍须先按下面步骤处理，不绕过原有迁移保护。0.1.0 不新增备份系统，保留现有机制。

```bash
node test/migration-copy-v010.mjs data/isg.db   # 源库只读，只升级临时一致性副本；核对原字段、外键、归属和重复迁移
```

### 一期迁移（旧库升级，先于 0.1.0 事项身份迁移执行）

> 迁移脚本不直接操作部署库：先在**备份副本**上演练，确认清单后再对真实库执行。执行前先停服务。

```bash
node scripts/migrate-phase1.mjs --db data/isg.db
node scripts/migrate-phase1.mjs --db data/isg.db --apply --json-out migrate-report.json
```

### 二期类目配色迁移（把旧彩虹色改写为低饱和色板）

颜色仅作展示，不影响任何统计口径；可重复执行（幂等，二次执行零改动）。

```bash
# 预览清单（不修改任何数据）
node scripts/migrate-phase2-colors.mjs --db data/isg.db
# 确认无误后执行（自动先做一次快照备份到 data/backups/）
node scripts/migrate-phase2-colors.mjs --db data/isg.db --apply --json-out migrate-colors-report.json
```

兜底策略：旧一期 12 色按色相映射到新色板；未映射的历史色值按色相就近取色；映射后撞色且色板有空余时顺延到最近的未占用色。

## 目录结构

```
isg-weekly/
├─ server.js               # 入口（支持 ISG_CONFIG 环境变量指定配置文件，测试用）
├─ config.json             # 端口 / 会话时长 / 初始密码 / 备份策略 / webDir（二期静态目录）
├─ src/                    # 后端、SQLite 结构升级与跨周接口
├─ public/                 # 一期旧前端（保留作回退；不再维护）
├─ web/                    # 二期前端（Vite + React 19 + Tailwind v4 + shadcn/ui）
│  ├─ src/components/ui/   # shadcn/ui 组件（new-york / zinc / CSS variables，令牌见 src/index.css）
│  ├─ src/pages/           # 登录页 / Shell / 看板 / 个人页
│  ├─ src/lib/exportHtml.tsx # 独立 HTML 汇报导出（内嵌 CSS/字体/导航 JS）
│  └─ public/fonts/        # Geist latin 子集（自托管 woff2，font-display: swap）
├─ scripts/
│  ├─ migrate-phase1.mjs        # 一期数据迁移（dry-run / --apply，幂等）
│  ├─ migrate-phase2-colors.mjs # 二期类目配色迁移（dry-run / --apply，幂等）
│  └─ backup-pre-phase1.js      # 改造前备份工具
├─ test/regression.mjs     # 回归测试（临时库 + 独立端口，npm test）
├─ data/                   # 运行时生成：isg.db + backups/（勿提交）
├─ backup-pre-phase1/      # 一期改造前备份
└─ deploy/                 # pm2 / Caddyfile / 部署指南
```

## API 概要

| 接口 | 说明 |
| --- | --- |
| `POST /api/items` | 接受 `weekId, cat_id, title, done, status, block, next, progress` 和可选 `task_id`；省略时事务创建身份，提供时续写本人事项；跨用户 403，同周重复 409 附 `existing_item_id` |
| `PUT /api/items/:id` | 仅本人；省略字段=保留，`progress:null`=清空，`progress:0`=明确的 0%；合并最终记录后整体校验 |
| `PUT /api/weeks/:id/items/order` | 排序：`{ids:[...]}` 必须恰好覆盖本人该周全部有效事项；事务写入 |
| `PUT /api/weeks/:id/entry` | 仅接受 `summary` |
| `DELETE /api/cats/:id` | 已关闭（405），类目只增不删 |
| `GET /api/weeks/:id/board` | 返回 `stats`（有效事项口径）与各成员 `items`（仅有效，按汇报顺序）；请求者本人的 `drafts` 附带历史草稿 |
| `GET /api/weeks/:id/continuations` | 本人截至选定业务周的最新有效、尚未完成事项；返回 `tasks`，包含 `source_week`、`source_item`、`current_item_id` |
| `GET /api/export` | 包含 `tasks`、`items.task_id`、各周内容与全部历史旧字段 |

`Item` 响应包含 `task_id`；修改记录不接受更换身份。候选按业务周日期判断，不按补改时间判断。所有 API 响应继续禁止缓存。

## 配置说明（config.json）

| 键 | 默认 | 说明 |
|---|---|---|
| port | 3210 | 监听端口 |
| webDir | web/dist | 二期前端构建目录；缺失或没有 index.html 时回退 public/ |
| sessionDays | 30 | 登录会话保持天数 |
| maintainers | `["李晓风"]`（仓库配置） | 可新增成员及重置密码的登录姓名列表；缺省或空数组表示无人拥有成员管理权限 |
| initialPassword | 0000 | 新库初始密码（首次登录强制改） |
| includeDemoData | false | 新库是否导入历史示例；默认只有初始账号、类目与当前空白周，VPS 保持 false |
| backupKeep / backupHour | 30 / 3 | 备份保留份数 / 每日备份时刻 |

升级已有部署时，在服务器实际使用的配置中添加 `"maintainers": ["李晓风"]` 并重启；发布工具不会覆盖已有配置。不需要数据库迁移。

（`weekAnchorDow` 已固定为北京时间周一，不再依赖服务器本地时区。）

## 部署

见 [deploy/DEPLOY.md](deploy/DEPLOY.md)。首次按 Git 标签发布并配置 HTTPS；之后在 VPS 执行 `node ~/apps/isg-weekly/current/deploy/release.cjs v0.2.0` 即可升级。发布工具先构建、测试及副本启动检查，再保存最新数据库快照、执行结构升级并重启；线上数据与配置存放在独立的 `shared/` 目录。

## 安全说明

密码 scrypt 哈希；登录失败限速；会话 cookie HttpOnly/SameSite=Lax（HTTPS 下自动 Secure）；所有动态渲染经转义防 XSS。公网部署务必走 HTTPS。
