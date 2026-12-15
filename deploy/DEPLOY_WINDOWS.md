# Windows Server 一键部署指南（9000 端口）

`workbench/` 现已 100% 独立自包含：所有后端脚本、排版样式、文风检查、角色 IP 素材与已构建的前端页面都在本目录内。**服务器上只需安装 Python 3.11 或 3.12，不需要 Node.js、Docker 或外部数据库。**

---

## 一、最简单用法：拷贝 → 解压 → 双击启动（3 步上线）

1. **确认服务器已装 Python 3.11 / 3.12**（安装时务必勾选 `Add python.exe to PATH`）。
2. 把最新发布的 `hit-workbench-9000-*.zip` 拷到 Windows Server 并解压（例如解压到 `D:\hit-workbench\`）。
3. **右键「以管理员身份运行」根目录里的 `START-9000.bat`**（首次用管理员运行可自动放行防火墙 9000 端口；之后普通双击即可）。

脚本会自动完成：
- 若目录中尚无 `.env`，自动从 `.env.example` 生成（使用 `-IncludeLocalEnv` 打的私用包已直接自带配好的 `.env`，解压免填）；
- 首次自动建 `backend\.venv` 并按 **清华源 → 阿里源 → 腾讯源** 装齐依赖（跳过编译隔离，几秒装完；后续启动直接跳过）；
- 自动放行 Windows 防火墙 **TCP 9000**；
- 自动以单进程模式监听 `0.0.0.0:9000`，并在窗口打印可直接复制的访问地址 `http://<服务器IP>:9000`。

打开浏览器访问 `http://<服务器IP>:9000`，输入口令 `mindray` 进入工作台，点右上角齿轮「**后台管理**」可随时在线修改 **AI 文本/生图 API Key** 与 **微信公众号 AppID / AppSecret**（均即刻生效，不用重启服务）。

---

## 二、长期后台运行（注销远程桌面不断、开机自启）

如果不想一直开着黑框窗口，只需多放一个 `nssm.exe`：

1. 下载 [NSSM](https://nssm.cc/)（单文件），把 `win64\nssm.exe` 拷到 `workbench\deploy\nssm.exe`。
2. **右键「以管理员身份运行」根目录里的 `INSTALL-SERVICE-9000.bat`**。
3. 脚本会自动建环境、放行 9000 防火墙并注册启动 `HITWorkbench` 开机自启服务，日志自动轮转存放在 `workbench\logs\`。

> 如需卸载服务，右键以管理员身份运行 `UNINSTALL-SERVICE.bat`（保留数据目录与 `.env`）。

---

## 三、开发机如何重新打包最新代码

在开发机的 `workbench/` 目录执行：

```powershell
# 1. 本人自维护推荐（自动同步本地 .env，解压即用，默认数据目录 D:\hit-workbench-data）
.\deploy\package-release.ps1 -IncludeLocalEnv

# 2. 对外分享/无密钥干净包
.\deploy\package-release.ps1
```

> 含 `-IncludeLocalEnv` 打出来的 `-private` 包带有真实密钥，仅放本地 `release\`（已 `.gitignore` 不会提交到 Git），切勿外传。

---

## 四、微信公众号白名单、备份与后续升级

- **公众号 IP 白名单**：在服务器查公网出口 IP（`curl.exe ifconfig.me`），加到公众号后台 **开发 → 基本配置 → IP 白名单**，再到工作台「后台管理 → 微信公众号」点「测试微信连接」。
- **定时热备份**：在 Windows「任务计划程序」添加每日任务：
  ```powershell
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "D:\hit-workbench\deploy\backup-data.ps1" -BackupRoot "D:\hit-workbench-backups" -KeepDays 14
  ```
- **后续版本升级（3 秒热更新，不重装依赖！）**：
  1. 如果开着 `START-9000.bat` 黑框先关掉（如注册了 `HITWorkbench` 开机服务则不用手动关，脚本会自动停和重启）；
  2. 把新版 zip **直接拖到 `D:\hit-workbench\UPDATE-FROM-ZIP.bat` 图标上松手**（或放同目录双击它）；
  3. 脚本会自动备份数据库、只覆盖新代码与前端 `dist/`、**原样保留 `.venv` / `.env` / `deploy\nssm.exe` / `D:\hit-workbench-data`**；除非 `requirements.txt` 真的加了新包，否则 **0 秒跳过 `pip install`**，直接双击 `START-9000.bat` 即可秒启新版！
