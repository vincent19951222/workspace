# Windows Server 独立部署与测试指南

`workbench/` 现已 100% 独立自包含：所有后端脚本、排版样式、文风检查、角色 IP 素材与已构建的前端页面都在本目录内。**服务器上只需安装 Python 3.11+，不需要 Node.js、Docker 或外部数据库。**

---

## 一、在本地开发机打包

在 `workbench` 目录执行：

```powershell
.\deploy\package-release.ps1
```

脚本会自动执行 `npm run build`，并在 `workbench\release\` 下生成一个干净的 `hit-workbench-YYYYMMDD-HHMM.zip`（约 5~7 MB，不含 `.venv`、`node_modules`、`data` 和 `.env`）。

> 若平时改了主仓库里的 `.agents/skills/` 或 `media/ip/`，打包前先运行 `.\deploy\sync-from-repo.ps1` 同步进来。

---

## 二、在 Windows Server 上部署（首次）

### 1. 安装 Python 3.11 或 3.12
- 从 Python 官网安装 64 位安装包，**务必勾选 `Add python.exe to PATH`**。
- 验证：`python --version`

### 2. 解压部署包
例如解压到 `D:\Apps\workbench\`。

### 3. 创建服务器配置 `D:\Apps\workbench\.env`
复制 `.env.example` 为 `.env`，重点检查：

```dotenv
# 必填：AI 模型与（可选）生图配置
AI_BASE_URL=...
AI_MODEL=...
AI_API_KEY=...

# 必填：内部统一口令（输入一次即可访问工作台与后台管理；若需单独后台口令可另设 WORKBENCH_ADMIN_PASSCODE）
WORKBENCH_TEAM_PASSCODE=mindray

# 推荐：把数据放独立目录，以后升级代码直接覆盖程序目录，不碰数据
WORKBENCH_DATA_DIR=D:\Data\hit-workbench
WORKBENCH_SESSION_SECRET=请填一串32位以上随机字符

# 微信草稿箱（可选：也可留空，部署后直接登录「后台管理 → 微信公众号」在线填写或随时切换）
WECHAT_APP_ID=...
WECHAT_APP_SECRET=...

# 仅在配置了 HTTPS 反向代理后改为 1；纯 HTTP 测 IP:8000 时不要开启！
# WORKBENCH_COOKIE_SECURE=1
```

### 4. 初始化虚拟环境并前台试跑
在 `D:\Apps\workbench` 打开 PowerShell：

```powershell
# 如果仅先内网/指定 IP 通过 http://服务器IP:8000 测试：
.\deploy\start-server.ps1 -Setup -BindHost 0.0.0.0 -Port 8000
```

确认浏览器能打开登录页且后台管理里「IP 素材」全部就绪后，按 `Ctrl+C` 停掉，进入下一步注册常驻服务。

> **重要**：必须保持**单进程**（`--workers 1`，脚本已写死），因为 SQLite(WAL) 与后台排版/生图线程池都在单进程内协调。

---

## 三、注册为 Windows 常驻服务（推荐 NSSM）

下载 [NSSM](https://nssm.cc/)（单文件 `nssm.exe`），以**管理员身份**打开 PowerShell：

```powershell
# 配合 HTTPS 反代时建议监听 127.0.0.1；若直接用 IP:8000 测则改成 -BindHost 0.0.0.0
.\deploy\install-service.ps1 -NssmPath C:\tools\nssm\win64\nssm.exe -BindHost 127.0.0.1 -Port 8000
```

服务名默认为 `HITWorkbench`，开机自启、崩溃自动拉起，日志自动轮转存放在 `D:\Apps\workbench\logs\`。

卸载服务：

```powershell
.\deploy\install-service.ps1 -NssmPath C:\tools\nssm\win64\nssm.exe -Uninstall
```

---

## 四、对外 HTTPS 反向代理（公网团队使用推荐）

Windows Server 上最省心的是单文件 **Caddy**（自动申请和续期 Let's Encrypt 证书）：
1. 参考 `deploy\Caddyfile.example` 改为你的域名；
2. `workbench\.env` 里开启 `WORKBENCH_COOKIE_SECURE=1` 并重启 `HITWorkbench` 服务；
3. 放行服务器 `80` / `443` 端口（不要把 `8000` 端口暴露到公网）。

若暂时只用内网 IP 测试，放行 Windows 防火墙 `8000` 端口即可（云安全组建议只对你的办公 IP 放行）。

---

## 五、微信公众号配置、白名单与上线验收

1. 在服务器上查固定公网出口 IP：`curl.exe ifconfig.me`
2. 登录微信公众号后台 → **开发 → 基本配置 → IP 白名单**，加入该 IP。
3. 打开工作台右上角齿轮进入「后台管理」：
   - 在 **微信公众号** 卡片点 **编辑公众号配置**，可随时在线填写/切换 AppID、AppSecret（密码掩码保存，不回显明文）、公众号名称与默认作者，保存即刻生效；
   - 依次点 **测试微信连接** 与 **测试模型连接**，确认全部通过。
4. 用一篇测试稿走完整链路：导入 → 一键排版 → 配图 → 送入微信草稿箱 → 微信后台手机预览核对。
5. 重启一次 `HITWorkbench` 服务，刷新页面确认稿件、配图和历史推送记录完好。

---

## 六、日常备份与升级

- **定时热备份**：在 Windows「任务计划程序」里建一条每日任务，运行：
  ```powershell
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "D:\Apps\workbench\deploy\backup-data.ps1" -BackupRoot "D:\Backups\hit-workbench" -KeepDays 14
  ```
- **后续版本升级**：
  1. 停止 `HITWorkbench` 服务；
  2. 先跑一次 `backup-data.ps1`；
  3. 用新版 zip 覆盖 `backend\`、`frontend\dist\`、`assets\`、`deploy\`（**保留 `.env` 和 `WORKBENCH_DATA_DIR` 数据目录**）；
  4. 如有新增 Python 依赖，跑一次 `.\backend\.venv\Scripts\pip.exe install .\backend`；
  5. 启动 `HITWorkbench` 服务。
