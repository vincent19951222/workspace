# 信息系统组 · 周报看板（isg-weekly）一期

小组成员录入、共享和回看每周工作总结，并在选定周查看小组工作看板。本版按《周工作总结系统-一期优化方案》（2026-09-29 定稿）完成改造。

## 一期行为速览

- **周规则**：按北京时间（Asia/Shanghai）每周一 00:00 自动创建**空白**新周，不复制上周任何内容；周标签带年份（`2026.9.28`），跨年不冲突。
- **录入结构**：事项 = 工作类目（必填，全组共享、只增不删）+ 标题（必填）+ 本周工作内容和进展（必填）+ 状态（进行中/已完成/停滞，默认进行中）+ 卡点和风险（停滞时必填）+ 下周计划（选填）+ 进度百分比（选填可空，空 ≠ 0%；已完成且非空自动记 100%）。
- **明确保存**：弹窗表单点「保存」才落库，前端即时提示 + API 独立校验（同一口径）；无自动保存、无提交/审批流。
- **有效事项**：类目存在且标题、本周内容去空白后非空。看板、个人页、排序、导出一律只统计有效事项；历史无效记录保留在库，本人可在编辑模式底部「历史草稿」中完善或删除。
- **权限**：本人可增改删排自己的事项（含历史周），所有登录成员可读；页面显示最后更新时间（北京时间）。
- **排序**：编辑模式下拖拽 ⋮⋮ 或 ↑↓ 调整，调整后自动保存；只作用于本人该周。
- **小组看板**：顶部数字（事项总数 / 已完成 / 进行中 / 停滞 / 有卡点 / X人已填写）、工作类目分布、成员周报事项分布、本周需关注（停滞或有卡点，不重复）、成员入口。
- **个人周报页**：总述（选填）在前，事项按汇报顺序默认全文展开；即周会投屏页（旧逐页演示模式已移除）。
- **导出**：个人页 WORD / PDF（打印）按周报结构生成，编号按当前汇报顺序临时生成；全量 JSON 导出保留全部旧字段与历史记录。
- **已移除**：AI 四格录入与展示、长期方向（focus）、责任人/备注/序号/宽卡等旧字段录入、板块删除、自动保存、骨架复制、演示模式。

## 快速开始（本地）

```bash
node server.js          # 需要 Node ≥ 22.13
# 打开 http://localhost:3210
# 初始账号：李晓风 / 文品 / 刘志鹏 / 陈珈佑，密码统一 0000（首次登录强制修改）
```

## 旧库升级（一期迁移）

> 迁移脚本不直接操作部署库：先在**备份副本**上演练，确认清单后再对真实库执行。
> 执行前先停服务。
> 新版服务检测到未迁移的旧库会拒绝启动，避免在备份前自动改动数据库结构；全新库会自动初始化。

```bash
# 0. 停止服务，备份（每日自动备份在 data/backups/，也可手工快照）
# 1. 预览清单（不修改任何数据）
node scripts/migrate-phase1.mjs --db data/isg.db
# 2. 确认无误后执行（自动先做一次快照备份到 data/backups/pre-phase1-*.db）
node scripts/migrate-phase1.mjs --db data/isg.db --apply --json-out migrate-report.json
# 3. 启动新版服务
node server.js
```

迁移做什么（可重复执行，幂等）：

1. 结构升级：`items.progress` 改可空、`items/entries.updated_at` 补列（ISO 8601）、`weeks.date_anchor` 唯一索引、`meta` 表；
2. 旧周标签补年份（`8.25` → `2026.8.25`，年份取自 date_anchor）；
3. 历史 `progress=0` → NULL（仅限 `updated_at IS NULL` 的旧记录 + 版本标记兜底，迁移后成员明确填写的 0% 永不被改）；
4. 输出每周×每人有效/无效事项清单（无效记录不删除，仅供人工复核）。

## 测试

```bash
npm test        # 临时目录 + 随机端口 + 独立数据库，不接触真实 data/isg.db
```

覆盖：登录与权限、事项校验（缺类目/标题/内容、停滞缺卡点、非法进度、未知与旧版字段 400）、部分更新合并校验、progress 空值与 0 区分、已完成自动 100%、排序接口（重复/遗漏/他人事项拒绝）、历史周编辑、有效口径过滤与草稿完善、类目只增不删、总述保存、空白建周、跨年标签、周一锚点计算、迁移幂等与 `updated_at` 守卫、dry-run 零改动。

## 目录结构

```
isg-weekly/
├─ server.js               # 入口（支持 ISG_CONFIG 环境变量指定配置文件，测试用）
├─ config.json             # 端口 / 会话时长 / 初始密码 / 备份策略
├─ src/
│  ├─ db.js                # SQLite 建表（新结构）+ 事务
│  ├─ schema-upgrade.js    # 旧库结构幂等升级（可空 progress 需重建表）
│  ├─ auth.js              # scrypt 密码 / 会话 / 登录限速
│  ├─ api.js               # 全部 REST 接口（有效事项口径 / 排序 / 校验）
│  ├─ weeks.js             # 北京时间锚点 / 空白建周 / YYYY.M.D 标签
│  ├─ scheduler.js         # 每小时检查建周 + 每日备份 + 会话清理
│  ├─ backup.js            # VACUUM INTO 快照
│  ├─ seed.js              # 首次启动导入初始数据（年份标签、progress NULL）
│  ├─ initial-data.js      # 初始数据（转录自静态页 8.25 周）
│  └─ util.js              # 路由 / 请求体 / Cookie / 静态文件工具
├─ public/                 # 前端（原生 JS 单页应用，无构建）
├─ scripts/
│  ├─ migrate-phase1.mjs   # 一期数据迁移（dry-run / --apply，幂等，输出清单）
│  └─ backup-pre-phase1.js # 改造前备份工具（快照 + JSON + 源码副本 + 清单）
├─ test/regression.mjs     # 回归测试（临时库 + 独立端口，npm test）
├─ data/                   # 运行时生成：isg.db + backups/（勿提交）
├─ backup-pre-phase1/      # 一期改造前备份（数据库快照 / 原始 JSON / 旧版源码 / 迁移前清单）
└─ deploy/                 # pm2 / Caddyfile / 部署指南
```

## API 概要（变化点）

| 接口 | 说明 |
| --- | --- |
| `POST /api/items` | 接受 `weekId, cat_id, title, done, status, block, next, progress`；`title/done` 去空白必填；状态默认进行中；旧版与未知字段返回 400 |
| `PUT /api/items/:id` | 仅本人；省略字段=保留，`progress:null`=清空，`progress:0`=明确的 0%；合并最终记录后整体校验 |
| `PUT /api/weeks/:id/items/order` | 排序（新增）：`{ids:[...]}` 必须恰好覆盖本人该周全部有效事项；事务写入 |
| `PUT /api/weeks/:id/entry` | 仅接受 `summary`；AI 四格不可再写入 |
| `DELETE /api/cats/:id` | 已关闭（405），一期类目只增不删 |
| `GET /api/weeks/:id/board` | 返回 `stats`（有效事项口径）与各成员 `items`（仅有效，按汇报顺序）；请求者本人的 `drafts` 附带历史草稿 |

## 配置说明（config.json）

| 键 | 默认 | 说明 |
|---|---|---|
| port | 3210 | 监听端口 |
| sessionDays | 30 | 登录会话保持天数 |
| initialPassword | 0000 | 新库初始密码（首次登录强制改） |
| backupKeep / backupHour | 30 / 3 | 备份保留份数 / 每日备份时刻 |

（`weekAnchorDow` 已固定为北京时间周一，不再依赖服务器本地时区。）

## 部署

见 [deploy/DEPLOY.md](deploy/DEPLOY.md)。VPS 迁移流程同上文「旧库升级」，务必先备份、先演练。

## 安全说明

密码 scrypt 哈希；登录失败限速；会话 cookie HttpOnly/SameSite=Lax（HTTPS 下自动 Secure）；所有动态渲染经 HTML 转义防 XSS。公网部署务必走 HTTPS。
