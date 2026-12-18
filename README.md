# 瑞见 HIT 图文工作台（HIT Workbench）

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Vue 3](https://img.shields.io/badge/Vue-3.5-4FC08D?logo=vuedotjs&logoColor=white)](https://vuejs.org/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![SQLite WAL](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/)

面向微信公众号双语技术专栏的一站式 **AI 排版、配图规划、生图管理与草稿箱安全推送** Web 工作台。  
本目录 **100% 独立自包含**：前后端代码、排版渲染器、文风检查规则、提示词模板与 IP 角色素材全部内置，零外部仓库依赖，开箱即可本地开发调试或独立部署。

[核心特性](#核心特性) · [快速开始](#快速开始) · [环境变量](#环境变量) · [架构与实现方案](#架构与实现方案) · [项目结构](#项目结构) · [测试与部署](#测试与部署) · [常见问题](#常见问题)

![瑞见 HIT 图文工作台信息流程图](./workbench-workflow.png)

---

## 核心特性

- **双语结构化编辑**：基于 Tiptap（ProseMirror）定制中英成对节点、师徒对话气泡与图组插槽，表格和代码块自动上锁保护，不被 AI 误改。
- **两阶段一键排版**：分章整理补译 → 内置文风检查与增量修正 → 全文配图规划与节奏复审 → 立即解锁正文，后台 3 路并发逐张生成视觉方案与提示词，支持单卡重试。
- **IP 一致性 AI 生图**：生图与文本模型解耦，按卡片引用自动附带 `assets/ip/` 角色参考图、匹配图型画幅，成图统一经过校验、去重与微信规格压缩。
- **预览即最终效果**：桌面右侧手机预览与微信草稿共用同一套 `HIT Style 2.0` 渲染器，自动挂载师徒头像与固定文末落款。
- **草稿箱安全推送**：送稿前强制体检并留存快照，按 `operation_id` 幂等推送、图片去重上传、`draft/get` 回读核验，**架构上严禁调用群发接口**。

---

## 快速开始

### 环境要求

- **Python 3.11 或 3.12**（Windows 安装时勾选 `Add python.exe to PATH`）
- **Node.js 18+**（用于前端 Vite 开发与构建）

### 1. 复制环境变量配置

在 `workbench/` 根目录执行：

```powershell
Copy-Item .env.example .env
```

> [!TIP]
> 本地开发调试时，可以先把 AI Key 和微信配置留空直接跑起来；登录口令默认 `mindray`，若想本地免登录，把 `.env` 中的 `WORKBENCH_TEAM_PASSCODE` 删掉或注释即可。启动后也支持在网页右上角 **「后台管理」** 中在线配置 API Key（即时生效，无需重启）。

### 2. 启动后端服务（端口 `8000`）

打开第一个 PowerShell 窗口：

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
.\.venv\Scripts\uvicorn.exe app.main:app --reload --host 127.0.0.1 --port 8000
```

### 3. 启动前端开发服务器（端口 `5173`）

打开第二个 PowerShell 窗口（`frontend/vite.config.ts` 已将 `/api` 自动代理到 `http://127.0.0.1:8000`）：

```powershell
cd frontend
npm install
npm run dev
```

浏览器打开 **`http://127.0.0.1:5173`** 即可开始本地开发与调试。

---

## 环境变量

完整模板见 [`.env.example`](./.env.example)，配置加载优先级为：**系统环境变量 > `workbench/.env`**（管理后台在线保存的渠道与微信配置持久化在 SQLite `app_settings` 表中）。

| 变量名 | 必填 | 默认值 | 说明 |
| --- | :---: | --- | --- |
| `AI_BASE_URL` | 否 | `https://api.openai.com/v1` | OpenAI Responses API 兼容地址（自动拼接 `/responses`） |
| `AI_MODEL` | 否 | `gpt-5-mini` | 默认文本模型名称 |
| `AI_API_KEY` | 否 | — | 文本模型 API Key（也可复用 `OPENAI_API_KEY` 或在后台管理填写） |
| `AI_JSON_MODE` | 否 | `json_schema` | 结构化输出模式，网关不支持时自动降级 `json_object` |
| `DEEPSEEK_API_KEY` | 否 | — | 可选 DeepSeek 文本渠道 Key（配合 `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL`） |
| `AI_IMAGE_BASE_URL` / `AI_IMAGE_API_KEY` | 否 | 复用文本渠道 | 可选独立生图渠道配置（与文本模型解耦） |
| `AI_IMAGE_MODEL` | 否 | `gpt-image-2.6-sunburst` | 自动生图模型名称 |
| `WECHAT_APP_ID` / `WECHAT_APP_SECRET` | 否 | — | 微信公众号凭据；留空不影响排版、生图与离线导出 |
| `WORKBENCH_TEAM_PASSCODE` | 否 | `mindray` | 统一访问口令；**留空或注释则本地免登录** |
| `WORKBENCH_ADMIN_PASSCODE` | 否 | 同上 | 可选独立管理员口令 |
| `WORKBENCH_DATA_DIR` | 否 | `workbench/data` | SQLite 数据库与图片资产目录（生产建议指向独立数据盘） |
| `WORKBENCH_SESSION_SECRET` | 否 | 随机生成 | 32 位以上随机串，固定后重启服务不会导致登录态失效 |
| `WORKBENCH_COOKIE_SECURE` | 否 | 关闭 | 仅 HTTPS 反向代理部署时设为 `1`；本地纯 HTTP 保持注释 |

---

## 架构与实现方案

### 整体架构

系统采用 **前后端分离开发、生产单端口托管** 的零中间件轻量化架构：前端构建产物（`frontend/dist/`）可直接由 FastAPI 托管，数据全部落在单文件 SQLite（WAL）与本地受控目录中。

```mermaid
flowchart LR
    U["前端 Web 应用 (Vue 3 + Tiptap)"] <-->|"REST API / 状态轮询"| API["FastAPI 单进程服务 (Uvicorn --workers 1)"]
    API --> DB[("SQLite WAL (workbench.db)")]
    API --> FS[("受控图片资产库 (data/assets)")]
    API --> PIPE["两阶段后台流水线 (ThreadPoolExecutor)"]
    PIPE --> LLM["文本大模型 (OpenAI / DeepSeek Responses API)"]
    API --> IMG["异步生图服务 (附带 assets/ip 参考图)"]
    IMG --> IMGM["图像模型 (GPT Image / 兼容网关)"]
    API --> RENDER["HIT Style 2.0 统一渲染器"]
    RENDER --> WX["微信公众号草稿箱 API (仅写草稿)"]
```

> [!NOTE]
> **为什么后端严格采用单进程（`--workers 1`）？**
> 后台一键排版流水线与异步生图任务运行在进程内线程池中，并共享本地 SQLite（WAL）连接。单进程模式避免了多 worker 争抢 SQLite 写锁和内存任务态割裂，适合中小团队内网稳定运行。

### 1. 文档模型与自定义 Tiptap 编辑器

核心实现位于 `frontend/src/editor/extensions.ts`、`backend/app/importers/parser.py`、`backend/app/serializer/document.py`：

- **原稿留底与快照保护**：支持粘贴纯文本/网页富文本、导入 Markdown / `.docx`。首次导入记录永久存入 `raw_inputs`，高风险操作前自动写入 `recovery_snapshots`，随时支持 Diff 对比（`DiffCompareModal.vue`）与一键恢复。
- **自定义双语与保护块节点**：
  - `bilingualHeading` / `bilingualPair`：中英成对存储，切换「仅中文 / 双语」视图只改变显示，不改写内容；支持一键切换普通段落、引用、`[!MASTER]` 师傅手记与 `[!ROBOT]` 机器人问。
  - `protectedCodeBlock` / `protectedTable`：代码与表格自动上锁，在 AI 排版流水线中保持原样透传。
  - `figureGroupSlot`：将连续正文划入配图卡片组，支持抽屉调优或一键还原回普通正文。
- **编辑冲突防护**：文章维护递增的乐观锁 `revision` 与段落级 `userEdited` 标记；后台轮询增量合并任务状态时，不会覆盖用户光标、输入法组词、撤销栈或抽屉输入。

<details>
<summary>查看师徒对话 Markdown 导入/导出语法示例</summary>

```markdown
> [!ROBOT]
>
> 哪一步最容易出问题？
>
> Which step is most error-prone?

---

> [!MASTER]
>
> 先核对回执，再查队列。
>
> Check the ACK first, then inspect the queue.
```

</details>

### 2. 两阶段无人值守 AI 排版流水线

核心实现位于 `backend/app/jobs/pipeline.py` 与 `backend/app/ai/pacing.py`，兼顾“尽快解锁可编辑”与“失败可局部重试”：

```mermaid
flowchart TD
    S0["阶段 0：原稿解析与保护块隔离（必要时恢复单段多换行 + 自动存快照）"] --> S1
    S1["阶段 1：分章整理与英译补齐（section_refine，保留作者原意）"] --> S2
    S2["阶段 2：内置文风检查 + 增量修正（check_prose.py -> 仅命中段落跑一次 prose_fix）"] --> S3
    S3["阶段 3：全文分析与配图规划（full_plan + pacing.py 节奏检查 / 条件复审 plan_review）"] --> COMMIT
    COMMIT["原子提交正文与图位并推进 revision -> 立即解锁编辑器（边看边改）"] --> S4
    S4["阶段 4（后台最多 3 路并发）：逐张生成视觉方案与生图提示词（card_prompt + 7 类 card_rules）"]
```

- **两阶段交付**：阶段 0~3 完成后立刻原子提交并解除编辑锁定；阶段 4 在后台逐卡并发生成提示词，每张卡完成后即可打开抽屉审阅或局部改图（`card_revise`）。
- **程序化节奏检查**：配图规划自动跳过师徒模块，按 `inline`（协同正文）与 `standalone`（独立查用）排布；仅在程序检测到连续纯文字 `TEXT_RUN`、连续 ≥3 张卡 `IMAGE_RUN` 或占比低于阈值 `LOW_RATIO` 且在时限内，才触发至多 1 次 `plan_review` 条件复审。
- **失败隔离与单项重试**：任意分章或单张卡片失败时保留已完成单元，支持「仅重试失败单元」或「重试此卡」，无需重跑整篇文章。
- **费用可控**：一键排版仅产出视觉方案与提示词；实际 AI 生图、上传成图、人工采用与推送草稿箱均由作者显式触发。

### 3. 外部化提示词、多模型兼容与 IP 一致性生图

- **外部化提示词管理（`backend/prompts/` & `prompt_service.py`）**：系统指令、分阶段提示词和 `card_rules/` 下 7 类图型规则（`cover` / `comic` / `flow` / `compare` / `info` / `checklist` / `scene`）全部文件化，支持管理后台在线编辑、历史留痕、一键回滚与 V3 规则冲突提示。
- **文本模型兼容层（`backend/app/ai/client.py` & `validators.py`）**：统一对接 OpenAI Responses API 与 DeepSeek 原生 Responses API；优先使用 `json_schema` 强结构化输出，中转网关不支持时自动降级 `json_object` 并配合服务端校验与截断恢复。
- **异步 AI 生图管线（`image_gen_service.py` & `assets_service.py`）**：
  - 按卡片 `refIds` 从 `assets/ip/` 白名单自动读取并缩放（长边 ≤1024px）师徒参考图随请求传入，保证 IP 形象稳定一致。
  - 按图型自动映射目标尺寸：封面 / `3:2` 横图 → `1536x1024`，`1:1` 方图 → `1024x1024`，`2:3` 竖图 → `1024x1536`，四格漫画 → `1024x2320`。
  - 所有 AI 成图与手工上传图片统一经过校验、SHA-256 去重与微信规格压缩后落盘。

### 4. HIT Style 2.0 统一渲染与微信草稿箱安全推送

- **一套样式两处复用**：编辑页右侧手机预览与微信草稿共用 `backend/vendor/wechat_publish/layouts/hit_style.py`（深色章节标题、中文 16px、英文 15px 微底色）；师徒头像与固定文末落款 `assets/ip/hero-tea-welcome.png` 仅在渲染与推送阶段自动挂载，不占卡片额度。
- **送稿体检与幂等推送（`backend/app/wechat/push_service.py`）**：
  - 推送前执行 Preflight 检查（标题、作者、封面、配图完备性）并自动留存快照。
  - 按 `operation_id` 幂等防重放；相同图片按哈希去重上传素材；拿到 `wechat_media_id` 后立刻持久化并执行 `draft/get` 回读核验。
  - 遇到网络超时返回未知态（`WeChatResponseUnknown`）时锁定防重复建稿，支持人工核验后收敛。

> [!IMPORTANT]
> **安全边界**：本系统仅接入微信公众号素材上传与草稿箱接口，**代码层面严禁调用任何群发或正式发布接口**；所有真实密钥仅保存在本地 `.env` 或 SQLite `app_settings` 中，`.gitignore` 已屏蔽 `.env`、`data/`、`logs/` 与 `release/`。

---

## 项目结构

<details>
<summary>展开查看完整目录结构</summary>

```text
workbench/
├── assets/                     # 内置角色参考图、落款插画与 HL7 示例稿
│   ├── icon.jpg
│   ├── ip/                     # elder-45.png / robot-45.png / hero-tea-welcome.png 等
│   └── samples/                # hl7-article.md
├── backend/
│   ├── app/
│   │   ├── main.py             # FastAPI 路由入口与前端 dist 静态托管
│   │   ├── db.py               # SQLite WAL 建表与事务封装
│   │   ├── auth.py             # 口令登录与 Cookie 会话鉴权
│   │   ├── article_service.py  # 稿件 CRUD、快照、恢复与图组操作
│   │   ├── ai/                 # Responses API 客户端、校验器与节奏检查
│   │   ├── importers/          # Markdown / Word / 纯文本解析与分段规范化
│   │   ├── jobs/               # 两阶段一键排版流水线与日志记录
│   │   ├── prose/              # 文风检查适配层
│   │   ├── renderer/           # HIT Style 2.0 渲染适配层
│   │   ├── serializer/         # Tiptap JSON <-> Markdown 双向序列化
│   │   ├── wechat/             # 微信草稿箱幂等推送与回读服务
│   │   ├── image_gen_service.py# 异步 AI 生图任务服务
│   │   ├── assets_service.py   # 图片校验、压缩与资产存储
│   │   ├── prompt_service.py   # 提示词覆写与历史回滚服务
│   │   └── *_config_service.py # 在线配置管理（AI / 生图 / 微信）
│   ├── prompts/                # 系统指令、分阶段提示词与 7 类图型规则
│   ├── vendor/                 # 内置 check_prose.py 与 wechat_publish 模块
│   ├── tests/                  # pytest 自动化测试集
│   ├── pyproject.toml
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── views/              # 首页列表 / 核心工作台 / 后台管理
│   │   ├── components/         # 改图抽屉、Diff 对比、送稿体检、恢复点、进度遮罩等
│   │   ├── editor/             # Tiptap 自定义双语与保护块扩展
│   │   ├── stores/             # Pinia 状态管理
│   │   ├── utils/              # 富文本粘贴转 Markdown、稿件阶段计算
│   │   └── api/                # REST 客户端封装
│   ├── package.json
│   └── vite.config.ts
├── deploy/                     # Windows 部署说明、打包/启停/备份/热更新脚本
├── .env.example                # 环境变量模板
├── START-9000.bat              # Windows 一键启动（9000 端口）
├── workbench-workflow.png      # 工作台信息流程图
└── README.md
```

</details>

<details>
<summary>展开查看 SQLite 核心数据表速览（<code>backend/app/db.py</code>）</summary>

| 数据表 | 职责说明 |
| --- | --- |
| `articles` | 稿件主记录（标题、署名、摘要、`document_json`、乐观锁 `revision`、封面卡 ID） |
| `raw_inputs` | 首次导入的不可变原始输入，用于 Diff 对比与兜底恢复 |
| `recovery_snapshots` | 自动/手动恢复点快照（包含正文、图组与卡片完整状态） |
| `figure_groups` | 图组插槽记录（来源段落、图后中英说明 `after_zh/en`、还原标记） |
| `cards` | 正文配图卡与封面卡（图型、画幅、提示词、参考图列表、当前 `asset_id`） |
| `assets` | 图片资产索引（MIME、宽高、SHA-256、原图与压缩图相对路径） |
| `jobs` | 一键排版后台任务状态、分阶段进度 `progress_json` 与错误信息 |
| `image_generations` | 异步 AI 生图任务状态与结果回写 |
| `pushes` | 微信草稿箱推送记录（幂等 `operation_id`、`wechat_media_id`、回读状态） |
| `prompt_overrides` / `prompt_history` | 管理后台自定义提示词覆写项与历史回滚记录 |
| `app_settings` | 管理后台在线保存的 AI 渠道、生图参数与微信公众号凭据 |

</details>

---

## 测试与部署

### 自动化测试与构建验证

```powershell
# 1. 后端测试（首次需安装 pytest：.\backend\.venv\Scripts\pip.exe install pytest）
.\backend\.venv\Scripts\pytest.exe .\backend\tests -v

# 2. 前端类型检查与生产构建（输出到 frontend/dist/）
cd frontend
npm run build
```

前端构建完成后，只需启动后端一个进程即可在 `http://127.0.0.1:8000` 单端口访问完整应用。

### 打包发版与 Windows Server 部署

项目内置独立打包与 Windows 一键启停脚本（服务器上只需安装 Python 3.11/3.12，无需 Node.js）：

```powershell
# 在 workbench/ 目录打出干净、无密钥的独立部署 zip（输出到 release/）
.\deploy\package-release.ps1

# 如需同时携带前端源码
.\deploy\package-release.ps1 -IncludeFrontendSource
```

详细的 Windows Server 一键启动（`START-9000.bat`）、NSSM 开机自启服务、每日热备份与 3 秒热更新流程，请参阅 [deploy/DEPLOY_WINDOWS.md](deploy/DEPLOY_WINDOWS.md)。

---

## 常见问题

- **Q：本地开发调试不想每次输入口令怎么办？**  
  将 `.env` 中的 `WORKBENCH_TEAM_PASSCODE` 留空或注释后重启后端即可本地免登录。
- **Q：下载 GitHub 源码包后，直接双击 `START-9000.bat` 提示找不到 `frontend\dist\index.html`？**  
  Git 仓库不追踪构建产物 `frontend/dist/`。开发调试请按上方 [快速开始](#快速开始) 启动 `uvicorn` + `npm run dev`；若要单端口运行，请先在 `frontend/` 下执行一次 `npm install` 和 `npm run build`。
- **Q：`pip install` 下载很慢或超时？**  
  安装依赖时加上国内镜像源即可，例如 `-i https://pypi.tuna.tsinghua.edu.cn/simple`。
- **Q：推送微信公众号草稿箱提示 IP 不在白名单？**  
  需要在微信公众号后台 **「开发 → 基本配置 → IP 白名单」** 中添加当前机器的公网出口 IP，再在工作台「后台管理 → 微信公众号」中点击测试连接。
- **Q：没有配置 AI API Key 或微信公众号凭据能体验吗？**  
  可以。不填凭据也能完整体验导入、双语编辑、实时手机预览、手动建卡/上传配图以及 Markdown 离线导出。
