# 信息系统组 · 周报看板（isg-weekly）二期

小组成员录入、共享和回看每周工作总结，并在选定周查看小组工作看板。本版在《周工作总结系统-一期优化方案》（行为口径）基础上，按《周工作总结系统-二期前端方案》把前端重写为 React 19 + Tailwind CSS v4 + shadcn/ui（`web/`），并替换类目配色为 8 色低饱和色板。

## 行为速览（同一期，未变）

- **周规则**：按北京时间（Asia/Shanghai）每周一 00:00 自动创建**空白**新周，不复制上周任何内容；周标签带年份（`2026.9.28`）。
- **录入结构**：事项 = 工作类目（必填，全组共享、只增不删）+ 标题（必填）+ 本周工作内容和进展（必填）+ 状态（进行中/已完成/停滞）+ 卡点和风险（停滞时必填）+ 下周计划（选填）+ 进度百分比（选填可空，空 ≠ 0%；已完成且非空自动记 100%）。
- **有效事项**：类目存在且标题、本周内容去空白后非空。看板、个人页、排序、导出一律只统计有效事项；历史无效记录保留在库，本人可在编辑模式底部「历史草稿」中完善或删除。
- **权限**：本人可增改删排自己的事项（含历史周），所有登录成员可读；页面显示最后更新时间（北京时间）。
- **小组看板**：顶部数字、工作类目分布、成员周报事项分布、本周需关注、成员入口；填报不完整时琥珀徽章提示「X / Y 人已填写」。
- **个人周报页**：总述（选填）在前，事项按汇报顺序全文展开，即周会投屏页；编辑模式含 dnd-kit 拖拽排序 + 上移/下移自动保存。
- **导出**：个人页 WORD / PDF（打印）按周报结构生成；全量 JSON 导出保留全部旧字段与历史记录。

## 快速开始（本地）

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

## 测试

```bash
npm test        # 临时目录 + 随机端口 + 独立数据库，不接触真实 data/isg.db（95 项断言）
```

## 数据迁移

### 一期迁移（旧库升级，先于二期执行）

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
├─ src/                    # 后端（一期，唯一改动：配色常量）
├─ public/                 # 一期旧前端（保留作回退；不再维护）
├─ web/                    # 二期前端（Vite + React 19 + Tailwind v4 + shadcn/ui）
│  ├─ src/components/ui/   # shadcn/ui 组件（new-york / zinc / CSS variables，按 §2 定制令牌）
│  ├─ src/pages/           # 登录页 / Shell / 看板 / 个人页
│  ├─ src/lib/exportDoc.ts # WORD 导出（与一期模板同口径）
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

## API 概要（未变化）

| 接口 | 说明 |
| --- | --- |
| `POST /api/items` | 接受 `weekId, cat_id, title, done, status, block, next, progress`；`title/done` 去空白必填；状态默认进行中；旧版与未知字段返回 400 |
| `PUT /api/items/:id` | 仅本人；省略字段=保留，`progress:null`=清空，`progress:0`=明确的 0%；合并最终记录后整体校验 |
| `PUT /api/weeks/:id/items/order` | 排序：`{ids:[...]}` 必须恰好覆盖本人该周全部有效事项；事务写入 |
| `PUT /api/weeks/:id/entry` | 仅接受 `summary` |
| `DELETE /api/cats/:id` | 已关闭（405），类目只增不删 |
| `GET /api/weeks/:id/board` | 返回 `stats`（有效事项口径）与各成员 `items`（仅有效，按汇报顺序）；请求者本人的 `drafts` 附带历史草稿 |

## 配置说明（config.json）

| 键 | 默认 | 说明 |
|---|---|---|
| port | 3210 | 监听端口 |
| webDir | web/dist | 二期前端构建目录；缺失或没有 index.html 时回退 public/ |
| sessionDays | 30 | 登录会话保持天数 |
| initialPassword | 0000 | 新库初始密码（首次登录强制改） |
| backupKeep / backupHour | 30 / 3 | 备份保留份数 / 每日备份时刻 |

（`weekAnchorDow` 已固定为北京时间周一，不再依赖服务器本地时区。）

## 部署

见 [deploy/DEPLOY.md](deploy/DEPLOY.md)。VPS 流程多一步前端构建：`npm install && npm run build:web`（或本地构建后上传 `web/dist`），其余不变。

## 安全说明

密码 scrypt 哈希；登录失败限速；会话 cookie HttpOnly/SameSite=Lax（HTTPS 下自动 Secure）；所有动态渲染经转义防 XSS。公网部署务必走 HTTPS。
