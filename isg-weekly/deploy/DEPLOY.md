# VPS 版本发布与升级

使用 Git 标签发布：首次 `v0.1.0`，之后 `v0.2.0`、`v0.3.0`。每个版本独立构建，配置与 SQLite 数据放在固定目录，升级不覆盖同事填写的内容。

## 1. 服务器准备（只做一次）

适用 Linux VPS（Ubuntu / Debian），使用同一个普通用户运行发布命令和 PM2。安装 Git、tar、Node.js 22.13 或更新版本、PM2 与 Caddy。Node 需要带 npm 和内置 `node:sqlite`。

```bash
node -v
git --version
tar --version
sudo npm install -g pm2
```

域名 A 记录指向 VPS 公网 IP；云安全组与防火墙放行 80 / 443。Node 服务仅监听 `127.0.0.1:3210`，无需开放 3210。Caddy 安装参考 [官方指南](https://caddyserver.com/docs/install)。

## 2. 开发端发布版本

先完成代码验证，将根 `package.json` 和 `web/package.json` 的版本都更新到目标版本（同步前端 lockfile 中的版本），提交代码并推送，再打标签：

```bash
# 在工作区仓库根目录执行；先确认需要发布的改动已提交。
git push origin main
git tag v0.1.0
git push origin v0.1.0
```

后续换成 `v0.2.0` 即可。每个标签对应确定的提交，不移动已发布标签。发布命令会检查标签与应用 `package.json` 的版本一致。

## 3. VPS 首次发布

先获取发布工具（私有仓库需给服务器配置只读 Git SSH 权限）：

```bash
git clone git@github.com:vincent19951222/workspace.git ~/workspace
cd ~/workspace/isg-weekly
node deploy/release.cjs v0.1.0 --repo git@github.com:vincent19951222/workspace.git
```

默认部署在 `~/apps/isg-weekly`；可在首次和后续命令中一致传入 `--root /你的部署目录`。已有同名 PM2 服务使用其他配置时，脚本拒绝接管，需单独迁移已有实例。

```text
~/apps/isg-weekly/
├── repository.git/         # Git 仓库缓存
├── releases/               # 每次发布的独立代码、依赖和构建产物
├── current -> releases/... # 最后一次检查成功的版本
├── shared/
│   ├── config.json         # 固定配置（首次生成，之后不覆盖）
│   ├── data/isg.db          # 线上数据库
│   ├── data/backups/        # 应用原有定时备份
│   ├── release-backups/     # 每次升级前的 SQLite 一致性快照
│   └── logs/               # PM2 日志
├── ecosystem.config.json   # 发布工具生成的 PM2 配置
└── release.json            # 成功版本、提交、上一版和快照路径
```

发布只导出应用所需目录，排除仓库中的 `data/`、`backup-pre-phase1/` 和验收截图；线上使用自己的 `shared/data/isg.db`，不复制或同步本机数据库。

### 首次空库初始化（发布自动执行）

首次发布生成配置时固定 `includeDemoData: false`。临时库检查通过后，若 `shared/data/isg.db` 不存在，发布工具调用 `scripts/init-db.cjs --config <shared/config.json>`：创建表结构、4 个账号、7 个类目和当前空白周，**不导入历史示例、个人工作重点、总述、事项或会话**。初始账号是登录所需的基础数据，周报内容为空。

不需要另行复制数据库或手动 init。上线后登录改密，检查当前周为 0 项，再开始填写。后续发布检测到已有库，仅升级结构，保留账号、密码与所有工作内容。

如果采用自定义部署，需要在启动服务前单独初始化：

```bash
# 先准备 config.json：dataDir 使用 VPS 的绝对路径，设置自己的初始密码，includeDemoData 为 false。
npm run init -- --config /绝对路径/config.json
# 构建前端后，始终使用同一配置启动：
ISG_CONFIG=/绝对路径/config.json node server.js
```

init 不监听端口，且拒绝已有数据库或 WAL/SHM 文件，不提供覆盖选项。已有线上库不运行此命令，也不要删除线上库来升级。详细行为见 [README 初始化说明](../README.md#数据库初始化与-vps-首次上线)。

本地数据与备份已排除 Git 追踪，但旧提交中的副本仍可能被 Git clone 或仓库缓存下载；这与运行数据库分开。若要求 VPS 完全不接收历史数据副本，发布前须清理 Git 历史或使用只含代码的新仓库。

首次随机生成初始密码，保存在 `shared/config.json`（仅当前用户可读写）。默认账号为李晓风 / 文品 / 刘志鹏 / 陈珈佑，首次登录要求改密码。不要将该配置提交到 Git。后续修改 `initialPassword` 不会重置已有账号密码。

成员管理仅对 `maintainers` 中的登录姓名开放。新部署默认 `"maintainers": ["李晓风"]`；升级已有部署时请在 `shared/config.json` 补充此项并重启。缺省或空数组时所有成员均不能新增成员或重置密码，周报读写不受影响。重置密码会撤销该成员原有会话。

配置中的 `dataDir` 固定为 `shared/data` 的绝对路径，`host` 为 `127.0.0.1`，`webDir` 为 `web/dist`。端口和其他已有配置可以修改；版本新增必需配置时，按该版本说明补充，不覆盖服务器现有配置。

## 4. HTTPS 与开机自启（只做一次）

在 `/etc/caddy/Caddyfile` 中加入（替换实际域名；若已有其他站点，保留其配置）：

```caddyfile
weekly.example.com {
    encode zstd gzip
    reverse_proxy 127.0.0.1:3210
}
```

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
pm2 startup
# 执行 pm2 startup 输出的命令，然后：
pm2 save
```

Caddy 自动申请和续期 HTTPS 证书。把域名、成员账号和初始密码分别告知同事。首次上线检查登录改密、新增事项、刷新查看及历史回看。

## 5. 后续升级：一条命令

开发端完成 `0.2.0`，提交并推送 `v0.2.0` 标签后，在 VPS 执行：

```bash
node ~/apps/isg-weekly/current/deploy/release.cjs v0.2.0
```

无需再次 clone、配置域名或手工复制数据库。发布工具依次执行：

1. 拉取指定标签，导出独立代码，核对版本。
2. 安装前端依赖，运行后端回归、前端类型检查和生产构建；此时旧服务仍运行。
3. 对线上数据库取一致性副本，用新代码在临时端口启动，检查迁移、健康接口版本和前端页面；不写入线上数据库。
4. 停止旧服务，对最新线上数据重新取快照，再用新代码执行已有数据库结构升级。
5. 启动新版本，检查版本健康接口，更新 `current` 与发布记录，保存 PM2 开机状态。

这是短暂停服升级：安装、构建和副本检查期间仍可使用；停服时间主要是最终快照、迁移和重启。尚未提供零停机发布，也未连接 GitHub Actions 自动部署。

每次发布保留代码与升级快照，暂不自动清理，避免删掉需要复核或恢复的版本；长期使用需要关注磁盘空间。

## 6. 失败处理与版本恢复

拉取、测试、构建或副本启动失败时，命令返回失败，当前服务不切换。停止服务后若最终快照失败，会尝试重新启动旧服务。

一旦进入真实数据库升级或新版本启动阶段，失败时会尝试停止服务，输出上一版代码、升级前快照与日志位置。**不会自动把数据库恢复为快照，也不会猜测旧代码是否兼容新结构。** 若新版本曾短暂提供服务，快照可能不包含那段时间的新写入。

```bash
pm2 logs isg-weekly --lines 100
cat ~/apps/isg-weekly/release.json
```

优先修复并发布新标签，再运行同一发布命令。需要降级时，必须先确认数据库兼容旧版；确认兼容后可发布旧标签（仍执行检查和快照），不可直接修改软链接当作完成回滚。

若必须恢复升级前快照，应在停服状态下先保留失败后的完整 SQLite 数据，再处理数据库及 WAL 文件并恢复；这是人工恢复，不是默认升级步骤。数据行为见 [README](../README.md#数据迁移)。未完成一期迁移的遗留库需要按 README 先行迁移，新部署无需处理该历史流程。

异常断电或强制终止可能留下 `.deploy-lock`。先确认没有发布进程运行，并核对 PM2 与数据库状态，再移除锁目录重试，不应在发布期间删除它。

## 7. 日常操作与工具验证

```bash
pm2 status
pm2 logs isg-weekly
curl http://127.0.0.1:3210/api/health
```

自动建周固定按北京时间计算；备份按进程时区运行（PM2 固定为 Asia/Shanghai）。忘记密码时，仅 `maintainers` 中的登录成员可在成员管理中重置密码；若唯一维护者也无法登录，需要服务器运维介入，普通成员无重置权限。

发布工具本地回归（需先构建前端，使用临时数据库）：

```bash
npm run build:web
node test/deploy.mjs
```

工具面向 Linux。Windows 上可以运行上述辅助测试；Git 拉取、tar 导出、PM2 切换与 Caddy 公网访问仍需在 VPS 上验收。
