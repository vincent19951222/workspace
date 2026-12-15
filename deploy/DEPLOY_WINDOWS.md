# Windows Server 一键部署指南（8081 端口）

`workbench/` 现已 100% 独立自包含：所有后端脚本、排版样式、文风检查、角色 IP 素材与已构建的前端页面都在本目录内。**服务器上只需安装 Python 3.11 或 3.12，不需要 Node.js、Docker 或外部数据库。**

---

## 一、最简单用法：拷贝 → 解压 → 双击启动（3 步上线）

1. **确认服务器已装 Python 3.11 / 3.12**（安装时务必勾选 `Add python.exe to PATH`）。
2. 把最新发布的 `hit-workbench-YYYYMMDD-HHMM.zip` 拷到 Windows Server 并解压（例如解压到 `D:\Apps\workbench\`）。
3. **右键「以管理员身份运行」根目录里的 `START-8081.bat`**（首次用管理员运行可自动放行防火墙 8081 端口；之后普通双击即可）。

脚本会自动完成：
- 自动从 `.env.example` 生成 `.env`（含随机 `WORKBENCH_SESSION_SECRET`，默认统一口令 `mindray`，关闭 `WORKBENCH_COOKIE_SECURE` 适配纯 HTTP 端口访问）；
- 首次自动建 `backend\.venv` 并安装依赖（后续启动秒跳过）；
- 自动放行 Windows 防火墙 **TCP 8081**；
- 自动以单进程模式监听 `0.0.0.0:8081`，并在窗口打印可直接复制的访问地址 `http://<服务器IP>:8081`。

打开浏览器访问 `http://<服务器IP>:8081`，输入口令 `mindray` 进入工作台，点右上角齿轮「**后台管理**」即可直接在网页里填好 **AI 文本/生图 API Key** 与 **微信公众号 AppID / AppSecret**（均即刻生效，不用手改 `.env`）。

---

## 二、长期后台运行（注销远程桌面不断、开机自启）

如果不想一直开着黑框窗口，只需多放一个 `nssm.exe`：

1. 下载 [NSSM](https://nssm.cc/)（单文件），把 `win64\nssm.exe` 拷到 `workbench\deploy\nssm.exe`。
2. **右键「以管理员身份运行」根目录里的 `INSTALL-SERVICE-8081.bat`**。
3. 脚本会自动建环境、放行 8081 防火墙并注册启动 `HITWorkbench` 开机自启服务，日志自动轮转存放在 `workbench\logs\`。

> 如需卸载服务，右键以管理员身份运行 `UNINSTALL-SERVICE.bat`（保留数据目录与 `.env`）。

---

## 三、开发机如何重新打包最新代码

在开发机的 `workbench/` 目录执行：

```powershell
.\deploy\package-release.ps1
```

脚本会自动编译前端、做 26 项关键文件自检，并在 `workbench\release\` 下生成跨平台通用 zip（Windows Server 与 Linux 均可直接解压）。

> 若修改了主仓库的 `.agents/skills/` 或 `media/ip/`，打包前先运行 `.\deploy\sync-from-repo.ps1`。

---

## 四、推荐配置项（`workbench\.env`）

默认 `.env` 已经可以直接跑；长期生产使用时建议补充一项独立数据目录，方便以后覆盖升级代码不碰数据：

```dotenv
# 内部统一口令（工作台与后台管理共用，默认 mindray）
WORKBENCH_TEAM_PASSCODE=mindray

# 推荐：把数据放独立目录，以后升级直接覆盖程序目录，不碰数据
WORKBENCH_DATA_DIR=D:\Data\hit-workbench

# 纯 HTTP http://IP:8081 访问时，千万不要开启下面这行！
# WORKBENCH_COOKIE_SECURE=1
```

---

## 五、微信公众号白名单与日常备份

- **公众号 IP 白名单**：在服务器查公网出口 IP（`curl.exe ifconfig.me`），加到公众号后台 **开发 → 基本配置 → IP 白名单**，再在工作台「后台管理 → 微信公众号」填好 AppID / AppSecret 并点「测试微信连接」。
- **定时热备份**：可在 Windows「任务计划程序」添加每日任务：
  ```powershell
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "D:\Apps\workbench\deploy\backup-data.ps1" -BackupRoot "D:\Backups\hit-workbench" -KeepDays 14
  ```
- **后续版本升级**：停止 `HITWorkbench` 服务 → 跑一次 `backup-data.ps1` → 解压新版 zip 覆盖 `backend\`、`frontend\dist\`、`assets\`、`deploy\` 和 `.bat`（保留 `.env` 与数据目录）→ 重新启动服务。
