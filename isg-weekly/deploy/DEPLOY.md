# 部署指南（Linux VPS · 裸跑 Node + pm2 + Caddy HTTPS）

> 前提：一台公网 Linux 服务器（Ubuntu/Debian 为例）、一个已解析到服务器 IP 的域名、80/443 端口放行。
> 整个服务**零 npm 依赖**，部署不需要 `npm install`。

## 1. 服务器初始化

```bash
# 时区（自动建周/备份按本地时间跑，必须设对）
sudo timedatectl set-timezone Asia/Shanghai

# 装 Node ≥ 22.13（内置 node:sqlite）
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt-get install -y nodejs
node -v   # 确认 v22.13+ 或更高

# 装 pm2 与 Caddy
sudo npm install -g pm2
sudo apt-get install -y debian-keyring debian-archive-keyring apt-transport-https
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt-get update && sudo apt-get install -y caddy
```

## 2. 上传项目

在本地（Windows）：

```bash
# 打包（排除数据目录与前端构建产物，dist 在服务器上构建；也可本地构建后随包上传）
tar --exclude='isg-weekly/data' --exclude='isg-weekly/web/dist' --exclude='isg-weekly/web/node_modules' -czf isg-weekly.tar.gz isg-weekly
scp isg-weekly.tar.gz user@你的服务器IP:~

# 或直接 scp 整个目录
scp -r isg-weekly user@你的服务器IP:~
```

在服务器：

```bash
cd ~ && tar xzf isg-weekly.tar.gz && cd isg-weekly
```

## 3. 构建前端并启动服务（pm2 守护 + 开机自启）

```bash
npm install               # 安装 web/ 前端依赖（有 package-lock.json，可复现）
npm run build:web         # 产出 web/dist（config.json 的 webDir 默认指向这里）
mkdir -p data/logs
pm2 start deploy/ecosystem.config.js
pm2 save
pm2 startup    # 按提示执行输出的 sudo 命令，实现开机自启
pm2 logs isg-weekly   # 看启动日志，确认 seed 导入
```

首次启动会自动：
- 创建 `data/isg.db`（SQLite）
- 导入初始数据（4 名成员、7 个共享工作类目、8.25 周刘志鹏的 14 个事项，progress 存 NULL）
- 按北京时间补建当前空白周（不复制任何上周内容）

> 旧库升级见仓库根 README「数据迁移」：先 `migrate-phase1.mjs`（一期），后 `migrate-phase2-colors.mjs`（二期配色）。

## 4. 配置 HTTPS（Caddy + Let's Encrypt）

```bash
sudo nano /etc/caddy/Caddyfile   # 参考 deploy/Caddyfile，把域名替换成你的
sudo systemctl reload caddy
sudo systemctl status caddy
```

Caddy 会自动申请并续期证书。完成后访问 `https://你的域名` 即可（小锁 🔒）。

> 首次登录：账号 `李晓风 / 文品 / 刘志鹏 / 陈珈佑`，初始密码见 `config.json`（默认 `0000`）。
> 注意：当前已部署实例中四人密码已设为 `0000` 且不强制改密；如全新初始化数据库，种子账号会在首次登录时强制改密。

## 5. 日常运维

| 操作 | 命令 / 说明 |
|---|---|
| 查看日志 | `pm2 logs isg-weekly` |
| 重启服务 | `pm2 restart isg-weekly` |
| 数据备份 | 自动：每天 `config.json → backupHour` 点快照到 `data/backups/`（保留 30 份）；手动：页面上「导出全部数据」下载 JSON |
| 恢复备份 | 停服务 → 用备份文件覆盖 `data/isg.db` → `pm2 restart isg-weekly` |
| 修改端口/初始密码 | 编辑 `config.json` 后 `pm2 restart isg-weekly` |
| 升级版本 | 覆盖 `server.js` / `src/` / `web/`（`data/` 不动）→ `npm install && npm run build:web` → `pm2 restart isg-weekly`；若新前端异常，删除 `web/dist` 即回退到 `public/` 旧前端 |

## 6. 安全清单

- ✅ 密码 scrypt 哈希存储，登录失败限速（默认 10 次 / 封 15 分钟）
- ✅ 会话 cookie HttpOnly + SameSite=Lax，经 HTTPS 时自动加 Secure
- ✅ HTTPS 强制（HSTS 已在 Caddyfile 开启）
- 建议：首次登录后立刻改掉三人初始密码；`config.json` 里的 `initialPassword` 字段可改为随机串后重启（只影响新库初始化）

## 7. 常见问题

**Q: 周一没有自动建新周？**
调度器每小时整点检查 + 启动时补建。先看 `pm2 logs` 有无 `[scheduler]` 报错；确认服务器时区是 `Asia/Shanghai`（`timedatectl`）。

**Q: 想补建历史周（比如导入 9.7 / 9.14 / 9.21 的旧周报）？**
当前版本未开放手动建周（避免误建）。把旧周报发我，我可以写一次性导入脚本，或者后续给你加「补建历史周」入口。

**Q: 忘记密码？**
任何成员登录后：头像 → 成员管理 → 对应成员「重置密码」。
