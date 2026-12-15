# 瑞见 HIT 图文工作台（独立可部署版）

100% 独立自包含的正式 Web 应用目录，可直接整体复制到 Windows Server / Linux 服务器运行，无需携带外层 `.agents/`、`media/` 或 `drafts/`。

## 目录结构

- `backend/`：Python FastAPI + SQLite (WAL) + Pillow + `python-docx`，包含：
  - OpenAI Responses API (`/v1/responses`) 兼容客户端与结构校验器（支持 `json_schema` 自动降级 `json_object`）
  - 4 阶段无人值守后台任务流水线（分章整理补译 → 内置 `vendor/check_prose.py` 增量文风检查与一次修正 → 全文结构规划 → 并行逐卡提示词与容量拆图）
  - 内置 `vendor/wechat_publish/`（`hit_style.py` 排版样式、`wechat_api.py` 与 `article_images.py`）
  - 微信公众号草稿箱分阶段推送与回读服务（按 `operationId` 幂等防重放、立即持久化 `media_id`、`draft/get` 回读校验、`WeChatResponseUnknown` 防重建、重启安全收敛，严禁群发）
- `backend/prompts/`：外部化维护的系统指令、分阶段提示词与 7 类图型规则
- `assets/`：内置角色参考图（`assets/ip/`）、落款头像（`assets/icon.jpg`）与 HL7 示例稿（`assets/samples/`）
- `frontend/`：Vue 3 + TypeScript + Vite + Tiptap 自定义双语编辑器与线性精密 UI（构建产物在 `frontend/dist/`）
- `deploy/`：Windows Server 部署说明（[DEPLOY_WINDOWS.md](deploy/DEPLOY_WINDOWS.md)）、一键启动/NSSM 服务安装/热备份/发版打包与主仓库同步脚本
- `data/`：运行时生成的 SQLite 数据库与受控图片资产（生产环境可通过 `WORKBENCH_DATA_DIR` 独立存放）

## 本地运行

### 1. 启动后端（端口 8000）

如前端已完成构建（`frontend/dist/` 存在），后端可直接单端口托管完整应用（`http://127.0.0.1:8000`）：

```powershell
& .\workbench\backend\.venv\Scripts\uvicorn.exe app.main:app --app-dir .\workbench\backend --host 127.0.0.1 --port 8000
```

### 2. 前端开发热更新（端口 5173，可选）

```powershell
Set-Location .\workbench\frontend
npm run dev
```

### 3. 运行自动化测试

```powershell
& .\workbench\backend\.venv\Scripts\pytest.exe .\workbench\backend\tests -v
```

## 常用环境变量（`workbench/.env`）

复制 `workbench/.env.example` 为 `workbench/.env` 并填入配置（与仓库根目录 `.env` 完全隔离，加载优先级为 `系统环境变量 > workbench/.env`）：

- `AI_BASE_URL`：OpenAI Responses API 兼容地址（默认 `https://api.openai.com/v1`，自动拼接 `/responses`）
- `AI_MODEL`：模型名称（如 `gpt-5-mini` / `gpt-4.1` 等兼容 Responses API 的模型）
- `AI_API_KEY`：模型 API Key（也可复用 `OPENAI_API_KEY`）
- `AI_JSON_MODE`：结构化输出模式，默认 `json_schema`（若中转网关不支持会自动降级 `json_object`），也可显式设为 `json_object`
- `AI_TIMEOUT_SECONDS`：单次模型调用超时秒数（默认 `90`）
- `WECHAT_APP_ID` / `WECHAT_APP_SECRET`：微信公众号凭据（仅用于连接测试、传图、创建草稿与回读，绝不群发）
- `WORKBENCH_DEFAULT_AUTHOR`：默认署名（缺省读取 `WECHAT_DEFAULT_AUTHOR` 或 `瑞见 HIT`）
- `WORKBENCH_TEAM_PASSCODE`：内部统一访问口令（输入一次即可访问工作台与后台管理；留空时本地免登）
- `WORKBENCH_ADMIN_PASSCODE`：可选独立管理员口令（留空或与 `WORKBENCH_TEAM_PASSCODE` 相同时默认共用同一口令）

## HIT Style 2.0

桌面工作台的预览和微信草稿使用同一套正文样式。保留经典深色章节标题，中文 16px，英文 15px 微底色。左侧中文视图仅影响编辑显示。正文和配图不因更换样式而重新生成。

在正文段落内点击「师傅手记」或「机器人问」，再次点击同一按钮可恢复普通段落。普通引文保持引用样式。Markdown 导入导出使用以下写法，分隔线用 `---`。

```markdown
> [!ROBOT]
>
> 哪一步？
>
> Which step?

---

> [!MASTER]
>
> 先核对回执。
>
> Check the receipt first.
```

模板从 `media/ip/` 引用角色和固定落款 `hero-tea-welcome.png`。插画只在渲染时追加，不占正文卡片或生成额度。共享资源通过受控路径加载，推送时按文件去重。原稿无需手动添加落款。

自动整理可为适合的普通段落指定 elder 或 robot。规划会跳过师徒模块，整组图片后的可见说明放在 after 中，两种语言需同时填写或同时留空。卡片 captionZh、captionEn 不作为图下正文输出。长稿转图占比超出 35%～65% 时需解释 ratioReason，程序保留提醒并继续检查选段和受保护块。管理页已有的自定义提示词优先于默认文件。

修改前端后运行 `npm run build`，修改后端后重新启动工作台。上线前用测试稿核对微信实际回读与图文效果。
