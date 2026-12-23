# 「先中文、后英文」双语拆分排版 — 测试方案与风险验证矩阵

> 测试基线：`E:\Projects\HIT公众号\workbench-zh-en-research`（分支 `research/bilingual-split-layout`，提交 `05ac019`）
> 对应设计：[bilingual-split-layout-plan.md](./bilingual-split-layout-plan.md) · 代码摸底：[bilingual-split-code-audit.md](./bilingual-split-code-audit.md)
> 本阶段仅做只读摸底、基线测试和方案编写；未改动业务源码，未向主工作区 `E:\Projects\HIT公众号\workbench` 写入任何内容，未调用真实 AI / 微信接口。

---

## 0. 结论摘要（给 Lead）

1. **后端基线 94 个用例中 92 个通过，2 个失败**，失败均在 `tests/test_v3_progress_and_concurrency.py`：
   - `test_t01_standard_sample_concurrency_started_at_and_out_of_order_completion` 单独重跑仍失败（第 207 行：5 秒内首批 3 张卡未进入工作线程），属于本机/基线既有的并发时序失败，与本次拆分排版无直接关系；
   - `test_t09_backend_user_card_edit_and_group_restore_not_overwritten_by_late_worker` 并行跑时失败、单独重跑通过，属于时序抖动。
   - 其余与排版、渲染、图片、pacing、序列化、推送、预检相关的套件全部通过。
2. **前端无任何测试脚本/测试框架**（`frontend/package.json` 仅有 `dev/build/preview`，无 `test`）；`npm run build`（`vue-tsc --noEmit && vite build`）在临时借用主工作区 `node_modules` 后通过（164 模块，6.50s）。验证完成后已删除临时复制的依赖与构建产物。
3. **环境可用但依赖不在当前 worktree 内**：worktree 无 `backend/.venv`、无 `frontend/node_modules`；系统 Python 3.13.15 缺 `pytest`。基线测试借用主工作区只读虚拟环境 `..\workbench\backend\.venv\Scripts\python.exe`（Python 3.13.15，pytest 8.4.2，FastAPI 0.168.0，Pillow/httpx/python-docx 齐全）。
4. **最高风险回归点**（详见 §3）：
   - R1 默认「逐段对照」渲染字节级回归（渲染器改造后默认分支若悄悄变化，影响所有现有稿件与推稿）；
   - R2 预检与推稿渲染参数/版式不一致（`/preflight` 与 `push_service.create_draft` 各自序列化并渲染一次）；
   - R3 中英文串区/漏译/落款重复（`role="none"` 单语归属、h4 丢弃英文、师徒 `note()` 硬编码中文标题、`signature` 在渲染器末尾无条件追加）；
   - R4 `figureGroupSlot` 英文区内容与 `source_nodes` 丢失/重复（图组已替换中英原文、`after_en` 重复、未决卡片被文本回填绕过）；
   - R5 同图双区复用时上传去重与 HTML URL 替换/回读计数不一致（当前按本地 `Path` 去重、逆序替换所有 `<img>`，回读按全部 `<img>` 出现次数核对）；
   - R6 微信 1 MB HTML 上限、图片数量/样式引号/页内锚点 `#anchor` 兼容性（拆分后 HTML 体积变大、微信会剥离 `id` 与非 http(s) 链接、`style` 内引号会被清洗）；
   - R7 `pacing.py` 误报或新增无效 `plan_review`（英文纯文字区无图不应套用汉字阈值或触发模型复审）；
   - R8 编辑器切换视图/试排版引发 dirty / revision 误增、撤销栈或选区丢失，以及主工作区未提交的段落翻译/enNeedsReview 改动兼容；
   - R9 未来把版式持久化进 `articles`/快照后，恢复快照、Diff、导出与旧数据兼容。
5. **文档路径**：`E:\Projects\HIT公众号\workbench-zh-en-research\docs\bilingual-split-test-plan.md`。POC 完成后的验证命令见 §7。

---

## 1. 环境、基线与测试盘点

### 1.1 基线运行结果

执行位置：`E:\Projects\HIT公众号\workbench-zh-en-research\backend`
使用环境：`..\..\workbench\backend\.venv\Scripts\python.exe`（系统 Python 无 pytest；本 worktree 无独立 venv）

| 套件 | 用例数 | 结果 | 耗时（约） | 与拆分排版的关系 |
| --- | ---: | --- | ---: | --- |
| `test_phase3_wechat_push.py` | 5 | **5 passed** | 9.3s | 推送、预检、幂等、同图多用（标题徽标复用上传）、回读 |
| `test_image_pacing_v2.py` | 21 | **21 passed** | 37.1s | 配图预算分档、0 图拦截、低于下限、占比提示、横版/漫画画幅 |
| `test_v3_pacing_and_review.py` | 11 | **11 passed** | 101.3s | `inspect_pacing`、`TEXT_RUN`/`IMAGE_RUN`/`LOW_RATIO`、条件复审单次调用上限、拆卡 |
| `test_phase1_pipeline.py` + `test_phase2_ai_pipeline.py` + `test_ai_layout_stability.py` | 29 | **29 passed** | 74.0s | 导入、序列化、双语角色映射、预览、导出、快照、AI 链路稳定性 |
| `test_image_generation.py` + `test_ux_polish_status_and_preflight.py` + `test_paste_normalization.py` + `test_raw_input_view.py` + `test_article_delete.py` | 13 | **13 passed** | 8.6s | 生图、图组卡片、原图上传、Preflight、粘贴/删除 |
| `test_full_plan_truncation_recovery.py` + `test_v3_progress_and_concurrency.py` + `test_admin_prompts.py` + `test_ai_model_switching.py` + `test_wechat_admin_config.py` | 15 | **13 passed / 2 failed** | 33.9s | 并发进度、模型切换、后台配置；2 个失败均为并发时序用例 |
| **合计** | **94** | **92 passed / 2 failed** | — | — |

失败详情（已单独复核）：
- `test_t01_standard_sample_concurrency_started_at_and_out_of_order_completion`：`assert first_batch_entered.wait(timeout=5.0), "首批 3 张卡未及时进入工作线程"` 失败；单独重跑仍失败，第 207 行。
- `test_t09_backend_user_card_edit_and_group_restore_not_overwritten_by_late_worker`：并发运行时同样在 `cards_entered.wait(timeout=5.0)` 失败；单独重跑通过。

**隔离性核对**：
- 所有后端测试均通过 `load_settings(data_dir_override=tmp_path / ...)` 或 `settings_override=...` 指向 `pytest` 临时目录；AI 调用使用 `httpx.MockTransport` 或注入假客户端，微信调用使用 `FakeWeChatAPI` / 假工厂；未触发真实 AI API 或微信 API。
- 未向主工作区 `E:\Projects\HIT公众号\workbench\data` 写入数据。worktree 根目录观察到已存在的空 `data/workbench.db`（`articles` 表 0 行）与空的 `data/assets/`，未由本方案测试代码创建或写入，保留未动。
- 主工作区 `E:\Projects\HIT公众号\workbench` 存在未提交改动（7 个修改文件 + 1 个未跟踪测试 `backend/tests/test_paragraph_translation.py`），本 worktree 基线不包含这些改动；仅以只读方式查阅，用于兼容性测试点设计。

### 1.2 前端基线

- `frontend/package.json` scripts：`dev: vite`、`build: vue-tsc --noEmit && vite build`、`preview: vite preview`；**无 test script，无 vitest/jest/playwright/cypress 依赖，无任何 `*.test.*` / `*.spec.*` 文件**。
- 当前 worktree 无 `frontend/node_modules`（`.gitignore` 已忽略 `frontend/node_modules/` 与 `frontend/dist/`）。临时从主工作区只读复制 `node_modules` 后执行 `npm run build`：
  - `vue-tsc --noEmit` 通过（无类型错误）；
  - `vite build` 通过：164 modules transformed，产物 `dist/assets/index-*.js` 约 673 kB（gzip 215.9 kB），仅有 chunk > 500 kB 常规提示；
  - 验证后已删除复制的 `node_modules` 和 `dist`，未写入主工作区依赖目录。
- 前端交互（Tiptap 视图切换、撤销重做、预览模式切换、dirty/revision）目前只能通过浏览器手工或后续引入 Vitest/Playwright 验证，详见 §5 与 §6。

### 1.3 现有测试文件盘点与缺口

| 文件 | 已覆盖 | 拆分排版缺口 |
| --- | --- | --- |
| `backend/tests/test_phase1_pipeline.py` | 粘贴标题、旧首段重复标题过滤、双语导入与显式角色渲染、Markdown/DOCX、图组拆分/恢复/导出 zip、快照上限、师徒/共享图片、Header 徽标复用 | 无分区顺序、无中英区泄漏检查、无落款只出现一次断言（仅有 `count(">HIT 扫地僧</p>") == 1` 的逐段对照用例）、无 `h4` 英文、无保护块分区、无单语 `role=none` 语言归属 |
| `backend/tests/test_phase2_ai_pipeline.py` | Stage 1/2、prose 修正、全链路、用户编辑保护、Diff、双语 `after`、`signatureId` 保留 | 无拆分输出与 AI 规划不变性；`preview.count("联调现场的两个难题") == ... == 1` 仅覆盖旧标题去重 |
| `backend/tests/test_phase3_wechat_push.py` | Preflight 拦截、revision 409、幂等推送、`operationId`、`draft/get` 回读、超时未知态、拒绝、重启恢复、同路径图片多次展示只上传一次（`robot-heading`/头像）、落款存在、发布 HTML 无预览属性 | 无同图在**正文与标题**之外跨中英双区复用的专门用例与 URL 替换计数断言；无拆分版式锁定；无 HTML 1MB 精确边界、锚点、样式引号、图片数量上限 |
| `backend/tests/test_image_generation.py` | 单卡生成、参考图、失败/重试、封面 2.35:1、待采用候选在预览实时呈现、采用/替换 | 无图组多卡复贴/英文源段回填、无 `after_en` 重复检查、无漫画竖图滚动成本测试 |
| `backend/tests/test_image_pacing_v2.py` | 预算分档边界、零图拦截、低占比、保护块豁免、横版/漫画画幅、拆卡、诊断 | 无拆分版式下的规划不变性；英文纯文字区无图误报需新增 |
| `backend/tests/test_v3_pacing_and_review.py` | `inspect_pacing` 三信号与无副作用、复审单次上限、超时/取消/回退、live pacing | 英文区不参与中文阈值检查、切版不触发 `plan_review` 需新增 |
| `backend/tests/test_ux_polish_status_and_preflight.py` | 列表状态、Preflight 空正文修复、未决卡片丰富字段、缺原图计数 | 拆分图片策略下缺图/英文无图/未生成/图组源缺失的 Preflight 行为需新增 |
| 其他（`test_admin_prompts.py` 等） | 配置与管理能力 | 与拆分排版无直接耦合，保留回归 |
| `frontend/src/editor/extensions.ts`、`WorkbenchView.vue` | 无自动化测试；已有 `bilingualView` 装饰、`filterTransaction`、复制/剪切保护、`normalizeDocBeforeSave`、`syncViewPluginState` | 需补视图切换/撤销/dirty/选区/兼容主工作区 `enNeedsReview` 测试 |
| 主工作区 `backend/tests/test_paragraph_translation.py`（只读，未在本 worktree 运行） | `POST /api/articles/{id}/translate-paragraph` 不写稿/不增 revision；空入参 422、缺失稿件 404、AIError/空英文 502 | 需在整合主工作区改动后补拆分预览与单段重译/删除/撤销的联动测试 |

---

## 2. 测试前置约定与公共夹具

1. **只做只读投影测试**：拆分版式首选 `layout_mode`（POC 接口参数名以实际实现为准，例如 `readingLayout=zh_then_en` / `layoutMode=split`）仅影响序列化/渲染输出，不改写 `articles.document_json`、`revision`、`figure_groups`、`cards`、快照或任务表；测试先断言「请求前后 DB/文档/修订号不变」再断言 HTML。
2. **不触真实外网**：所有后端测试新建 `tmp_path` 数据目录，AI 使用 `httpx.MockTransport` + `OpenAIResponsesClient(..., sleep_fn=lambda _: None)`，微信使用 `FakeWeChatAPI`；记录 mock handler 调用次数用于断言「切版/预览零 AI 调用」「无无效 `plan_review`」。
3. **测试夹具（建议放在新测试文件或 `conftest.py`）**：
   - `make_png(color, size)`：生成小 PNG 字节；
   - `make_split_fixture(tmp_path, monkeypatch, *, with_groups=True, ...)`：构造固定 ID 的文档，覆盖：`bilingualHeading`（h2/h3/h4）、`bilingualPair`（p/blockquote/elder/robot）、行内 marks（bold/italic/code/highlight/underline/link/hardBreak）、`protectedCodeBlock`、`protectedTable`、`bulletList`/`orderedList`、`originalImage`（zh/en caption）、`figureGroupSlot`（2 卡一组，含 `after_zh`/`after_en`）、`horizontalRule`、无英文/单语段落、纯中文文章；
   - `parse_html(html)`：用标准库 `html.parser`（或已安装的解析器）抽取文本节点、`<img>`、`<pre>`、`<code>`、`style` 属性，**不要用裸正则扫描全文判断语言**；区分渲染块和区段时优先使用 `render_blocks` / `role_map` 语义，以及仅预览模式可用的 `data-zone`/`data-block-id` 测试属性；
   - `extract_zone(html, zone)`：按分界横幅或测试属性取出中文区/英文区；`visible_text(zone, exclude={"pre","code","style","script"})` 得到可见正文；
   - `setup_ready_article(client, ...)`：复用 `_setup_ready_article` 模式，创建稿件、建图组、上传并采用正文卡与封面；
   - 固定 `document` JSON（固定 `pairId`/`id`/卡片/资产 ID）用于默认逐段渲染的 golden 回归。
4. **建议新增测试文件（POC 落地后）**：
   - `backend/tests/test_bilingual_split_render.py`：A 类（渲染/序列化/落款/保护块/师徒）与部分 E 类只读接口；
   - `backend/tests/test_bilingual_split_images_push.py`：B、C 类（图组、图片策略、Preflight、推送去重、富文本限制）；
   - `backend/tests/test_bilingual_split_pacing.py`：D 类；
   - 前端：待引入测试框架后放在 `frontend/src/**/__tests__/` 或 Playwright `tests/e2e/`；未引入前按 §5 的浏览器检查清单执行。

---

## 3. 风险清单（按优先级）

| 风险 ID | 优先级 | 风险描述与代码证据 | 影响 | 对应测试用例 |
| --- | :---: | --- | --- | --- |
| R1 | P0 | 渲染器 `render_serialized_hit_style()` 改造或新增默认参数，导致默认 `interleaved` 分支字节/结构变化；`hit_style.py` 与 `hit_style_adapter.py` 是预览、预检、推稿唯一主路径（`main.py:643/685`、`push_service.py:349`） | 全量老稿预览/推稿回归 | T-R-01, T-E-07, T-E-10 |
| R2 | P0 | `/preflight` 与 `push_service.create_draft()` 各自 `serialize_article` + 渲染，版式参数若未同源或使用旧版式，预检通过但推稿内容/体积不一致；`main.py` 内联 `1_000_000` 与 `push_service.MAX_HTML_BYTES` 分离 | 草稿内容与预期不符、体积误判 | T-P-01, T-P-08 |
| R3 | P0 | 中英串区或漏译：`emit_pair_node` 的 `role="none"` 单语段无法区分中/英；`hit_style_adapter.py` h4 只渲染 `zh_inline` 丢弃英文；`hs.note()` 只有中文标题 + 可选英文副标题；`signature()` 在渲染器末尾无条件追加一次 | 英文读者读到中文/缺内容、落款重复 | T-R-02~T-R-09, T-R-13 |
| R4 | P0 | `figureGroupSlot` 替换了中英文原文，当前 `serialize_article` 在所有卡片已采用时只输出卡片图 + `after_zh`/`after_en`，`source_nodes` 未进入 `RenderBlock`；英文区无图时可能丢失原英文段，或 `after_en` 与源段重复 | 英文区知识断层/重复 | T-I-01~T-I-05, T-I-08, T-I-09 |
| R5 | P0 | 同图双区展示：`push_service.py` 按解析后本地 `Path` 去重上传、逆序替换所有 `<img>`，回读按全部 `<img>` 出现次数（含重复、头像、标题徽标、分隔、落款）核对；`WeChatPushService` 仅在发布 HTML 上工作，POC 若在英文区新建 assets/复制文件会导致上传次数翻倍 | 推送失败/回读计数不符/重复上传 | T-I-11~T-I-14, T-P-04, T-P-06 |
| R6 | P0 | 微信兼容性：正文 HTML `< 1,000,000` UTF-8 字节（换 URL 前后都检查）、`BODY_IMAGE_LIMIT=1,000,000`、`COVER_IMAGE_LIMIT=2,000,000`；微信清洗器剥离 `id` 与非 http(s) `href`（含 `#anchor`），`style` 属性内引号会清空整条样式；单篇图片数代码无硬上限但平台规则需真机核验 | 草稿被拒/样式丢失/跳转失效 | T-R-12, T-P-01~T-P-03, T-P-05, T-P-09 |
| R7 | P1 | `pacing.py` 只按源文档 `bilingualPair` 中文汉字计数；若为拆分版式新增检查或把英文块塞入 `paragraphs`，可能把英文长文字误判为 `TEXT_RUN`/`LOW_RATIO`，或把 `source_nodes` 重复计入导致无效 `plan_review` | 额外 AI 调用/错误提示 | T-C-01~T-C-08 |
| R8 | P1 | 编辑器 `bilingualView` 通过 `Decoration` 隐藏英文、`setMeta("addToHistory", false)` 更新状态；预览版式切换若调用 `setContent`/`scheduleSave` 或与主工作区 `enNeedsReview`、`translationReview` 冲突，会导致 revision 误增、撤销栈丢失、误标待核对 | 内容丢失/脏标记/返工 | T-E-01~T-E-07, T-E-11 |
| R9 | P1 | 恢复快照 `save_recovery_snapshot` 的同内容比较只含 title/title_en/document/groups/cards；若后续持久化版式字段而不同步加入比较/恢复，切版会产生假快照或恢复丢字段；Diff 按 `originPairId`/`pairId` 对齐 | 快照重复/恢复不一致 | T-E-08, T-E-09, T-E-14 |
| R10 | P1 | 漫画竖图（当前规格 1024×2320，页面宽 340px 时单张约 770px 高）在双区复贴时让英文区更长，320px 窄屏/大字号下头像、气泡、图注、表格溢出 | 英文入口过深/阅读体验差 | T-V-01~T-V-05, T-I-06 |
| R11 | P1 | 表格/列表无双语结构（`protectedTable`、`bulletList`/`orderedList` 在 pipeline 标记 protected），拆分后英文区若静默遗漏或把中文原样搬入英文区 | 英文信息缺失/中文残留 | T-R-09, T-R-10, T-R-11 |
| R12 | P2 | 主工作区未提交改动（默认编辑视图改 bilingual、`translate-paragraph` 接口、`enNeedsReview`、删除整对/撤销、PreflightModal 仅统计顶层节点）与本分支改造在 `extensions.ts`/`WorkbenchView.vue`/`PreflightModal.vue` 的合并冲突；图组 `source_nodes` 内的待核对段落不被 PreflightModal 统计 | 合入后功能退化/漏提醒 | T-E-05, T-E-06, T-E-14 |

---

## 4. 测试与风险验证矩阵

说明：优先级 P0 = POC 合入/启用拆分版式前必须自动化通过；P1 = 正式开放保存/推稿拆分版式前必须通过；P2 = 上线或真机验收阶段。自动化列中「新增」指 POC 落地后按 §7 命令执行的新测试文件；「现有」指可直接运行的既有回归。

### 4.1 渲染输出与序列化（T-R）

| ID | P | 场景 / 前置 | 步骤与断言 | 关联 |
| --- | :-: | --- | --- | --- |
| T-R-01 | P0 | 默认逐段回归 | 使用固定 ID 文档夹具（含标题、双语段、引用、师徒、代码、表格、列表、原图、图组、落款）分别以默认模式和显式 `interleaved` 调 `/preview`、`/preflight`、`/export?format=clean_md`；断言两者 HTML 规范化后逐字节一致（或与提交的 golden 文件一致），不含拆分专用标记；现有 `test_phase1_pipeline.py` 相关断言全保留 | R1 |
| T-R-02 | P0 | 分区顺序 | split 模式请求固定夹具预览；断言中文各节/段落按原文档顺序完整位于中文区，英文各节/段落位于英文区且各自内部顺序不变；分界横幅（English Version / 英文标题）恰好一次，位于中文区之后、英文区之前；响应回传实际版式字段；`revision` 不变 | R3 |
| T-R-03 | P0 | 中文区无英文泄漏 | 夹具中英文段落使用唯一英文哨兵句（如 `EN_SENTINEL_...`）；断言所有这些英文哨兵不出现在中文区（含标题、正文、引用、师徒、图后说明、原图图注）；英文区灰底译注样式 `#F7F6F2`（逐段模式特征）不出现在中文区；行内 marks 不在中文区重复输出 | R3 |
| T-R-04 | P0 | 英文区无中文误留 | 用 `parse_html` 只取英文区可见文本，排除 `<pre>`/`<code>`/`style`/`script`/`img alt` 后，对纯英文夹具断言无 `[\u4e00-\u9fff]`；再针对真实样例（含“张伟”“HIS”“LIS”等专有名词）使用显式白名单断言，禁止用“是否含拉丁字母”粗判；中文英文段落/标题/引用/师徒文本不得出现在英文区 | R3 |
| T-R-05 | P0 | 单语段落归属 | 构造 `enReady=false` 且英文为空的 `bilingualPair`：中文仍在中文区，英文区不得凭空出现中文或空 `<p>` 灰框，应显示待补译提示/预检警告；构造中文为空、英文有内容的段落（`role="none"`）：英文只进入英文区，不得泄漏到中文区；SQL 等无语言正文（原 `role="none"`）按方案明确归属中文区并记录 | R3 |
| T-R-06 | P0 | 标题层级 | h2/h3/h4 双语标题：中文区仅中文标题（h2 保留 robot-heading 徽标），英文区仅英文标题（不吃 `//` 混排）；**h4 英文必须渲染**（当前适配器 h4 只渲染 `zh_inline`，需修复并测）；缺英文标题按约定回退/告警且不改写原文档；带行内 code 的标题在英文区样式正确 | R3 |
| T-R-07 | P0 | 文末落款唯一 | 含双语的拆分稿：整篇 `hero-tea-welcome.png`（预览 `/api/assets/layout/signature`、发布本地路径）出现 **恰好 1 次**，`HIT 扫地僧` 出现 1 次，中文+英文签名文案各 1 次，且全部位于英文区内容之后，不在中文区末尾/英文区中间；`signature_id`（manuals/field/tea/story/craft）取对应文案；纯中文稿（`hasBilingual=false`）不输出英文区/横幅，落款英文文案不出现 | R3 |
| T-R-08 | P0 | 师徒对话头像与气泡 | `[!ROBOT]`/`[!MASTER]`：中文区气泡只含中文正文 + 中文标题（小机器人问/老师傅手记）+ 对应头像（`/api/assets/layout/robot`、`elder`，44×44 圆形、margin-right 10px），不出现英文副标题；英文区只含英文正文 + 纯英文标题（The robot asks / Field notes），不出现中文字样；两区头像 URL 相同；气泡背景色（elder `#F8F5EF` / robot `#F1F8FA`）与圆角方向保持；普通 `blockquote` 的 zh/en 子块同样拆分；缺英文的师徒块要有明确提示 | R3, T-V-01 |
| T-R-09 | P0 | 保护块：代码 | 代码块在中文区原样输出（`<pre>` 文本、语言栏、转义、逐行 `<p>` 不折行），不参与翻译/AI 改写；按锁定策略处理英文区：默认推荐语言中立的代码在英文区原地复用同一份代码（文本完全一致、语言栏一致、不再改写），或采用「仅中文区 + 英文区明确引用说明且 Preflight 告警」方案；两种方案都必须测，禁止静默丢失；代码内含 `//`、中文注释、`<>&`、长行时不得被拆段/吞字 | R11 |
| T-R-10 | P0 | 保护块：表格 | 表格在中文区保持表头/行/对齐/首列加粗/宽表横向滚动容器完整；英文区按锁定策略：推荐不把中文表格原样复制进英文区，而是输出带编号的英文提示/占位说明（如 Table 01），并在 Preflight 给出「表格尚未双语化」告警/待办；若产品决定 POC 透传原表，测试必须断言英文区可见文本 CJK 扫描的豁免范围并记录为已知限制；断言表格不静默消失、且 `protectedTable` 不被 AI 修改 | R11 |
| T-R-11 | P1 | 列表与引用 | `bulletList`/`orderedList` 在中文区完整渲染（含 `start` 序数、嵌套层级）；英文区按与表格相同的锁定策略处理并告警，不重复计数为中文段落，不静默丢失；普通 blockquote 含中英子段时正确分区，不输出空引用壳 | R11 |
| T-R-12 | P1 | 行内样式、链接与锚点 | 粗体/斜体/行内 code/高亮/下划线/软换行在两区保留且英文区用英文样式；Markdown `[English](#english)`、`<a href="#...">`、页内锚点在预览与发布 HTML 中不得产生 `<a href="#...">`，不得依赖 `id` 跳转；仅 `http(s)://` 外链输出 `<a>`；发布 HTML 不含空 `id` 属性；分界横幅承担视觉引导 | R6 |
| T-R-13 | P1 | 原稿图片 caption | `originalImage` 有 `captionZh`+`captionEn`：中文区仅渲染图 + 中文图注（不显示英文字幕行）；英文区按图片策略复贴图 + 仅英文图注（不显示中文行）；`captionEn` 缺失时按契约回退并告警；缺 `assetId` 时预览显示占位与 `unresolved`，发布模式不得输出占位（抛错/预检阻断）；`caption` 含 ` // ` 时切分正确 | R3, R6 |
| T-R-14 | P1 | 纯中文稿 / 空英文区 | `has_bilingual=false` 时请求 split：不输出空白英文区、横幅和英文落款；仅有 `title_en` 但正文无有效英文时：仍不输出大段空英文壳，应有待处理提示/预检问题；纯英文段落存在但 `enReady=false` 时不得被误算为已翻译 | R3 |
| T-R-15 | P2 | 视觉排版与微信样式安全 | 拆分英文区使用白底正文样式而非逐段译注灰底卡片堆叠；新增横幅/英文样式所有 `style="..."` 属性内无单引号/双引号（含 `fontFamily` 不含引号）；标题层级字号、间距、颜色符合设计；英文长词 `overflowWrap:anywhere` 不断屏 | R6, T-V-04 |

### 4.2 图片、图组与 Preflight（T-I）

| ID | P | 场景 / 前置 | 步骤与断言 | 关联 |
| --- | :-: | --- | --- | --- |
| T-I-01 | P0 | 两种/三种图片策略切换 | 同一稿件（两段转一组两张卡，均已采用）分别以 `duplicate`（双区复读同图）、`zh_only_en_text`（中文主图 + 英文源段回填）、`zh_only`（仅中文区放图）请求拆分预览与发布渲染：断言 `duplicate` 中英区各出现同组两张卡且顺序一致、`after_zh` 只在中文区、`after_en` 只在英文区；`zh_only_en_text` 中文区有两张卡、英文区无这两张卡的 `<img>`，改为按原顺序出现两段英文源文（P1.en、P2.en 各一次），且 `after_en` 不重复堆叠；`zh_only` 中文区有图、英文区既无图也无源段，必须产生明确提示/告警（按方案确认是否阻断），不能静默让英文区失去信息 | R4 |
| T-I-02 | P0 | 中文主图 + 英文轻量引用 | `zh_only_en_text`/轻量引用模式：英文区引用文本包含与中文区可见图号一致的编号（如 `图 01` / 对应英文），即使微信不支持锚点跳转，读者也能按编号定位；断言引用编号在拆卡/恢复/多组连续编号后仍唯一且与中文区一致；不得出现“as shown above”但无图/无编号的悬空指代（测试夹具覆盖 inline 前后承接句）；记录卡片 `caption_zh`/`caption_en` 不被错误附在 AI 卡片下（当前卡片图自身含图文） | R4, R6 |
| T-I-03 | P0 | figureGroupSlot 边界与元数据 | 构造 P1、P2 连续段落转一组两卡（`explicit_cards`）；断言 API 校验：跨标题/代码/表格/原图/已有图组/不连续段落返回 `CROSS_*`/`NON_CONTIGUOUS` 错误；成功图组保存 `source_pair_ids`、`source_nodes`（含行内 marks/links）、`after_zh`/`after_en`、`card_ids`；拆分输出中图组整体位于原文档位置，不越界；英文源段回填保留 `source_nodes` 中的加粗/链接/行内 code 等格式；仅 `after_zh`、仅 `after_en`、空 `after` 分别测 | R4 |
| T-I-04 | P0 | 图组守恒与多卡顺序 | 两段→两卡、一段→两卡、两段→一卡分别断言：中文区卡片数与顺序 = `card_ids` 顺序；`duplicate` 英文区同序；`zh_only_en_text` 英文区段数 = 源段落数且每段恰一次（不是每张卡重复每段）；图号来自同一映射，不因拆分重新编号；拆卡后仍遵守同一规则 | R4 |
| T-I-05 | P0 | 恢复原文后的两区一致性 | 对已采用/未采用图组调用 `POST /api/groups/{id}/restore`（带 `revision`）：断言槽位消失、源中英段落回到原位置，拆分两区均从文档渲染且旧卡片引用/`after` 不再出现；恢复前自动快照留存；恢复后 Preflight 不再对已恢复卡片报未决；图组恢复接口 revision 乐观锁冲突返回 409 | R4, R9 |
| T-I-06 | P0 | 四格漫画竖图与折叠/滚动 | 转 `cardType=comic` 卡（规格 `1024x2320` 或回退尺寸），采用后比较三种图片策略在手机宽度（内容宽约 340px / 视口 320、375、430）下的总文档高度、英文横幅与首段英文位置、连续竖图总高度：断言 HTML `<img>` 为 `maxWidth:100%; height:auto` 不裁切；单张 1024×2320 估算高约 770px，重复 3 张额外约 +2310px，需在浏览器量测并记录；若采用 `duplicate`，英文区连续 2 张以上竖图应有高度/滚动预算告警或建议切 `zh_only_en_text`；`zh_only_en_text` 用四步英文源段替代长图时信息不丢失；窄屏不出现横向滚动 | R10 |
| T-I-07 | P0 | 未生成/待核对/生成中/失败/过期卡片 | 图组内卡片分别处于：未生成无资产、已有待采用候选（`image_generations.isPendingAdopt`）、`queued/running`、`failed`、`stale`、已采用混合状态。预览：已采用显示图片，待采用显示候选图 + 「AI 成图待核对」横幅（`data-preview-card-id`），其余显示对应占位文案（点击定位）；发布渲染：绝不含占位元素，未全部采用时按现有逻辑回退源文且 `unresolved` 非空；Preflight：每个未决卡片都有 issue（含 `cardId`/`groupId`/`cardNumber`/`cardName`/`reason`），`ready=false`，`POST /drafts` 返回 400 `PREFLIGHT_FAILED` 且零微信 API 调用；切换 `splitImages` 策略不得绕过未决检查 | R4 |
| T-I-08 | P0 | 中文区放图但英文区无图（Preflight 行为） | 正常具备封面、已采用正文图的稿件使用 `zh_only_en_text`（英文区无图）：断言 `/preflight` 不因“英文区无图”误报缺卡/缺图，`ready=true`（前提是元数据与封面齐备），`htmlBytes` 正常计算且发布 HTML 无占位；若英文源段为空/`enReady=false`：断言 Preflight 给出可定位到 `groupId`/源段的待补英文问题或 warning（按正式契约是否阻断；POC 至少非静默 warning）；若产品要求“完整译本”，缺英文源段必须阻断并作为新增 issue 类型测试 | R4, R11 |
| T-I-09 | P0 | 缺图/缺原图/缺资产 | 缺封面：issue kind=`cover`；缺正文卡资产：issue kind=`card`；缺原稿图 `originalImage` 资产：issue kind=`original_image` 且 `nodeId`/`reason` 正确；原稿图上传接口补传后 issue 消失；拆分 `duplicate` 复贴同一原图不得重复产生两条 unresolved（按 nodeId 去重）；`evaluate_preflight` 与 `/preflight`、`/drafts` 使用同一判定口径；`mode=publish` 遇到 placeholder 必须报错而非输出占位 | R4, R6 |
| T-I-10 | P1 | 原稿图（originalImage）双区 | 有 `assetId` 的原稿图在 `duplicate` 模式下中英文区各一次（同一 `asset id`/同一原创图片路径），中文区 `captionZh`、英文区 `captionEn`；无 `captionEn` 回退并告警；外链 Markdown 图片导入被标记缺失并提示，不在服务端抓取；上传补图走现有 `original-images/{nodeId}/upload` revision 校验 | R3, R6 |
| T-I-11 | P0 | 同图双区推送上传去重 | 备齐封面+正文卡（可用 `duplicate` 渲染或临时构造含两张相同 `src` `<img>` 的发布 HTML），调用 `WeChatPushService.create_draft`（FakeWeChatAPI）：断言同一本地 `Path` 的 `upload_body_image` **只调用 1 次**，中英两处 `<img>` 均被替换为同一个 `mmbiz.qpic.cn` URL，无本地路径/`/api/assets` 残留；头像/标题徽标/分隔/落款也按 Path 去重；记录 `uploads`、`imgOccurrences`、`uniqueUrls` 三个口径不混淆 | R5 |
| T-I-12 | P0 | 回读按出现次数核对 | FakeWeChatAPI `get_draft` 返回含重复 URL 的正文：断言 `_verify_readback` 期望图片数 = 发布 HTML 中全部 `<img>` 出现次数（中英重复 ×2、标题徽标每个 h2 一次、头像/分隔/落款各计），回读通过；模拟微信服务端\"合并重复图片\"只返回 1 张时，回读必须失败为 `created_readback_failed`，不得自动重建草稿；已有 `test_layout_images_in_mock_wechat_draft` 的 4+headings 断言保留并扩展拆分场景 | R5 |
| T-I-13 | P1 | 同内容不同资产不去重 | 两张不同卡片上传字节完全相同的 PNG：生成两个不同 asset/文件路径；`duplicate` 模式下每个路径出现两次但上传按路径各 1 次（总计 2 次，而非按 sha256 1 次）；若未来英文区复制成新资产文件或重绘新图，明确会多上传，需在正式版前决定是否按处理后字节摘要去重；测试断言当前行为并标为已知限制 | R5 |
| T-I-14 | P1 | URL 替换健壮性 | 构造含 10+ 处图片（重复与唯一混合、位于开头/中部/末尾、含 alt/width/style 属性、包含标题徽标/头像/落款）的发布 HTML：替换后所有图片 `src` 均为微信域名，标签属性与数量不变，无偏移错位/丢标签；`upload_body_image` 返回非 `mmbiz.qpic.cn` 域名时阶段失败且不建草稿；`prepare_image` 对唯一路径仅处理一次 | R5 |
| T-I-15 | P1 | 封面不入正文 | 独立封面只用于草稿 `thumb_media_id`/缩略图与导出包，不出现在中英任一区正文 HTML；封面仍单独上传一次（`upload_cover`）；封面缺失时 Preflight 阻断 | R5 |
| T-I-16 | P2 | 卡片/图组与 AI 生图解耦 | 切换拆分版式/切换三种图片策略不触发任何 `image_generations` 任务、不调用 AI 生图、不改变 `cards` 的 `prompt`/`asset_id`/`state`/`plan_version`；正文卡片图在双区复用同一 `asset_id`（不复制卡/不复制源节点到数据库） | R4 |

### 4.3 微信推送与富文本限制（T-P）

| ID | P | 场景 / 前置 | 步骤与断言 | 关联 |
| --- | :-: | --- | --- | --- |
| T-P-01 | P0 | HTML 体积与 1 MB 边界 | 分别构造/压缩控制发布 HTML 字节数到 999,999 与 1,000,000：断言 `< 1,000,000` UTF-8 字节通过，`>= 1,000,000` 在 `/preflight` 产生 `kind="size"` issue 且 `ready=false`、`/drafts` 返回 400 `HTML_TOO_LARGE`；模拟替换为 `mmbiz.qpic.cn` URL 后体积增长跨过阈值 → 推送阶段再次拦截；注意当前 `/preflight` 仅在无 unresolved 时计算 `htmlBytes`，测试固定该行为或建议抽共享常量/提前计算；拆分后英文区+横幅会使 HTML 增长，需用真实长稿跑一次并记录前后字节 | R2, R6 |
| T-P-02 | P0 | 微信清洗器样式引号规则 | 对拆分发布 HTML 中所有 `style="..."` 提取值：断言不包含单引号/未转义双引号，`fontFamily` 名称无引号；新增分界横幅、英文段落、师徒英文标题等样式全部复用 `_el()` 安全拼装；不得依赖 `<style>` 标签/外链 CSS；对 HTML 做一轮简单属性检查（如禁止 `""` 内出现 `'`） | R6, T-R-15 |
| T-P-03 | P0 | 页内锚点/外部链接/外链图片 | 发布 HTML 断言不存在 `href="#..."`、`id="..."`（微信清洗器会剥离，且项目渲染器本身仅输出 http(s) 链接）；英文入口靠视觉横幅+英文主标题+可见图号；外部 `http(s)` 文本链接按现有 `SafeLink`/renderer 规则输出；Markdown 外链图片导入即标缺失、不使用外链 `<img>`；真机草稿箱再核验微信客户端实际保留情况 | R6 |
| T-P-04 | P0 | 草稿推送幂等与拆分快照锁定 | 同一 `operationId` 重放返回原记录，不重复 `draft/add`；未知超时进入 `unknown` 后阻断新建，只能人工核对/重查回读；拆分版式在推送开始时固定到本次快照，推送期间改稿/换版式触发 revision 冲突 409；确认全链路无群发接口调用 | R5 |
| T-P-05 | P1 | 图片规格与单篇数量 | `BODY_IMAGE_LIMIT=1,000,000`、`COVER_IMAGE_LIMIT=2,000,000`、`prepare_image` 仅压缩超限文件、动图拒绝；拆分重复展示不重复压缩/上传；统计正文 `<img>` 出现总数与唯一上传数（含头像、标题徽标、落款），断言代码路径无隐藏硬上限；平台真实单篇图片数上限在真机草稿验证并记录，不预设数值 | R6 |
| T-P-06 | P1 | 发布 HTML 无预览痕迹 | `preview_mode=False` 的拆分 HTML 断言不含 `data-preview-*`、占位图块、`/api/assets`、`data-zone`/测试 hook、本地绝对路径；图片数、落款次数、分区顺序与预览语义一致；`clean_markdown` 默认仍为成对格式（除非另定义拆分导出文件） | R1, R6 |
| T-P-07 | P1 | 回读失败/拒绝/重启恢复回归 | 复用并扩展 `test_phase3_wechat_push.py` 场景：`draft/add` 超时 unknown、拒绝 45007、回读标题被篡改/图片数不符、服务重启时 running 收敛；所有场景验证不会重复创建草稿；拆分重复图片场景下回读失败仍可仅重查该 ID | R5 |
| T-P-08 | P1 | 预检与推稿内容一致 | 同一 revision 与同一版式下：`/preflight` 返回的 `htmlBytes` 与推稿前生成的发布 HTML 字节数一致（允许 URL 替换前口径）；推稿保存的 `content` 去掉图片 URL 差异后与预检语义一致（分区顺序、图号、落款、img 数）；若推稿使用默认 interleaved 而预检用拆分会立即被该用例捕获 | R2 |
| T-P-09 | P2 | 真机微信草稿箱冒烟清单 | 使用专用测试公众号：推送含两卡图组（duplicate 策略）的拆分稿到草稿箱 → 核对 `draft/get` 返回 body 中重复图 URL 出现次数、`thumb_media_id` 存在、标题/作者/摘要正确；在微信公众平台草稿编辑器/手机预览检查：中英区顺序、横幅、英文样式不被清空、重复图片均显示、落款仅在末尾、头像/气泡对齐、无 `#anchor` 跳转依赖、外链/图片数限制行为；留存截图与 HTML 快照；不群发 | R6 |

### 4.4 节奏检查 `pacing.py` 回归（T-C）

| ID | P | 场景 / 前置 | 步骤与断言 | 关联 |
| --- | :-: | --- | --- | --- |
| T-C-01 | P0 | 现有阈值回归锁定 | 运行 `test_image_pacing_v2.py`、`test_v3_pacing_and_review.py` 全量通过；并补充边界：`TEXT_RUN` 3 段/159 字不触发 vs 4 段/160 字触发；`IMAGE_RUN` 2 卡不触发 vs 3 卡触发；跨两组 2 卡仅 `IMAGE_PAIR`（`triggerReview=false`）；`convertedRatio` 34.99% 触发 vs 35% 不触发；有 `ratioReason` 抑制 `LOW_RATIO`；师徒/保护块/原图/图组边界规则不变 | R7 |
| T-C-02 | P0 | 切版不调用 AI / 不产生无效 `plan_review` | 构造文章并记录 MockTransport 请求数、`jobs` 表行数、`latest_layout_summary`/`pacingIssues`；连续请求 `/preview` 的 interleaved/split 各策略、`/preflight`、`/export`：断言 AI 请求数增量 = 0、无新 job、无 `plan_review` 日志、revision/文档/卡片不变 | R7 |
| T-C-03 | P0 | 英文区纯文字无图不误报 | 构造足够长英文原文（如 10+ 段英文、无正文配图、`enReady=true`）的稿件；若 POC 新增英文区阅读检查：断言英文正文不进入按汉字计数的 `TEXT_RUN`/`LOW_RATIO` 统计，不产生 `triggerReview=true`，不触发 `plan_review`；只允许新增独立只读 warning（如 `EN_TEXT_WALL`，字段为 warning 而非 issue）；若 POC 不新增检查，断言切换 split 前后 pacing 结果完全一致 | R7 |
| T-C-04 | P0 | 规划结果与版式无关 | 用现有 mock pipeline（full_plan 返回固定计划、`plan_review` 可选）对同一稿件分别以 interleaved / zh_then_en 运行自动排版：比较提交给模型/校验器的 `sourceIds`、`after`、卡片数、预算（`minBodyCards`/`recommendedBodyCards`）、`convertedCjk`、`convertedRatio`、`needsReview`、`plan_review` 调用次数、`totalBodyCards` —— 必须逐项完全一致；拆分版式不得改变配图规划或增加复审 | R7 |
| T-C-05 | P0 | 图组源段落不被重复计入 | 含 2 段转 2 卡图组 + `source_nodes` 的文档：`inspect_live_pacing` 的 `convertedCjk` 只按源中文段计一次，`finalBodyCards`、`groupCount`、`convertedRatio` 与拆分前一致；切换 `duplicate`/`zh_only_en_text`/`zh_only` 不改变上述数值；恢复图组后占比回到保留文字口径且不出现双计数；`inspect_pacing` 对原候选计划无副作用 | R7 |
| T-C-06 | P1 | 英文区有效图后说明与过渡 | `after_zh`/`after_en` 仅一侧存在、全空、均非空三种情况：`IMAGE_RUN` 中断条件保持按源计划规则；拆分策略不影响 `inspect_live_pacing` 中「有效双语 after 才中断连续图」判定（或若调整需与规划一致并补阈值测试）；相邻图组缺过渡仍只提示 `IMAGE_PAIR` 不触发复审 | R7 |
| T-C-07 | P1 | 编辑/恢复后 live pacing | 用户编辑中文段/恢复图组/删除段落后 `/preview` 与 job 状态里的 `pacingIssues` 仍按源文档计算，编辑英文译文（不改中文）不改变 `convertedCjk`/`convertedRatio`、不新增 `LOW_RATIO`；无副作用（对输入结构深拷贝断言前后相等） | R7 |
| T-C-08 | P2 | 未来英文阅读检查（若引入） | 如新增 `EN_TEXT_WALL`/英文区连续图高/英文入口深度统计：单独配置阈值并参数化测试边界；统计项全部为非阻断 warning 或仅编辑提示；不改变 AI 卡数预算（中文汉字分档）、不增加英文专用生图规划/生图调用 | R7, R10 |

### 4.5 编辑器、撤销/恢复与主工作区兼容（T-E）

> 当前前端无自动化测试框架；以下 E 类用例在引入 Vitest/Playwright 前按浏览器手工执行，或由 POC 同步引入最小测试工具后自动化。主工作区未提交改动不在本分支，涉及 `translate-paragraph`/`enNeedsReview` 的用例需在合并主工作区改动后执行。

| ID | P | 场景 / 前置 | 步骤与断言 | 关联 |
| --- | :-: | --- | --- | --- |
| T-E-01 | P0 | 编辑视图「中文/双语」切换无副作用 | 打开含中英配对段落/标题的稿件，在中文模式隐藏英文、展开单段英文；连续切换 10 次 zh↔bilingual（含键盘左右键切换）：断言编辑器 JSON 与切换前完全相等、无 `setContent` 重建、光标/选区落在可见文本块内、滚动锚点偏移 ≤1px、撤销栈内容与 `canUndo` 不被清空；中文模式下隐藏英文复制/剪切/删除保护仍生效；此过程无 `onUpdate`、无 PATCH 保存请求 | R8 |
| T-E-02 | P0 | 预览版式切换不 dirty / 不增 revision | 保存态打开稿件记录 `revision=N`、文档 JSON、`saveStatus`；在工具栏快速来回切「逐段对照 / 先中后英」（含 A→B→A 且 B 响应慢于 A 的竞态），断言无 `PATCH /api/articles/{id}`、`revision` 保持 N、`saveStatus` 仍为 saved、文档 JSON 不变、仅最后一次请求结果渲染、慢响应不覆盖新选择；预览接口失败时保留旧预览并显示可重试错误 | R8 |
| T-E-03 | P0 | 输入防抖与切版并发 | 在中文段落输入文字后 650ms 内切换预览版式/预览策略，断言：仅一次正常自动保存（revision N+1），不因切版多增 revision/多建快照；输入法组合（`view.composing`）期间不丢字；保存成功后预览刷新为最新中文/英文且版式保持当前选择 | R8 |
| T-E-04 | P0 | 撤销/重做与版式独立 | 编辑文本 → 切换编辑视图与预览版式 → Ctrl+Z / Ctrl+Y：断言撤销只回退文本文档，不改变版式选择；版式切换本身不进入撤销栈（`addToHistory:false`）；撤销后预览刷新、保存 revision 正常；标题输入框与正文撤销互不干扰 | R8 |
| T-E-05 | P0 | 主工作区单段翻译接口兼容（只读核对） | 合并主工作区改动后运行 `test_paragraph_translation.py`（3 个参数化分支全过）：成功返回 `{"en": ...}`、空英文/`AIError` 502、空入参 422、缺失稿件 404，且 GET 稿件 `document`/`revision` 不变；拆分预览切换/查询不得调用或触发该接口，不自动重译；前端「更新本段英文」返回后仅更新当前段落 `enParagraph`、`enReady=true`、`enNeedsReview=false`，拆分预览刷新立即体现新英文；返回时若段落已修改/删除则丢弃过期结果并提示 | R8, R12 |
| T-E-06 | P0 | `enNeedsReview` 与拆分投影 | 修改中文文本触发 `enNeedsReview=true`；仅切换编辑视图/预览版式不得置位或清除；`normalizeDocBeforeSave` 只根据英文实际内容同步 `enReady`，保留 `enNeedsReview`/`pairId`/`originPairId`/`proseNote`；「英文已核对」清除标记；`PreflightModal` 的待核对计数：顶层节点正确；若待核对段落位于图组 `source_nodes` 内，记录当前仅统计顶层（已知缺口，建议补统计或文档说明）；服务端序列化/拆分投影不剥离自定义 attrs | R8, R12 |
| T-E-07 | P1 | 整段删除与空块保护 | 主工作区新行为：删除整段（中英文）可通过 Ctrl+Z 撤销并完整恢复两侧与 attrs；清空中文但英文仍在时提示且不自动删除英文；空双语块 Backspace/Delete 安全移除可撤销；中文模式隐藏英文保护（跨隐藏译文删除/剪切/粘贴拦截、段首/段尾防合并、方向键跳过）；拆分预览不改变这些编辑规则 | R8, R12 |
| T-E-08 | P1 | Recovery Snapshot 同内容判断与恢复 | 打开稿件切换预览版式/图片策略（不改文档）后调用 `POST /snapshots` 或触发自动保存：同内容快照应被跳过（`save_recovery_snapshot` 返回 `None`，不新增快照）；手动留点 → 修改正文/图组 → 恢复该快照 → 断言 document（含所有 attrs）、groups（含 `source_nodes`、`after_zh/en`）、cards 完整还原、revision 仅恢复时 +1、可再恢复「整稿恢复前备份」撤回；若 P2 把版式持久化进 `articles`/快照表，必须把版式/图片例外加入同内容比较与恢复并补测试（旧快照默认 `paired`） | R9 |
| T-E-09 | P1 | Diff 对比与版式独立 | 切换拆分预览版式前后调用 `GET /api/articles/{id}/diff`：`stats`（polished/translated/converted/cardCount/hasCover）与 `rows` 完全一致；拆分版式不得产生全文删除/重插行；转图段落仍映射到 `convertedTo` 图组卡片；`titleDiff` 不受影响；Diff 入口展示不因版式切换丢失对照 | R9 |
| T-E-10 | P1 | 导出/导入可逆性 | 默认 `clean_md`、`work_md`、`zip` 保持成对 Markdown（中文段后紧跟英文段、`## zh // en`、`[!MASTER]`/`[!ROBOT]`），不含落款/头像/排版素材；`parse_markdown_text` 重新导入得到相同配对及 tag；图组已采用时导出图片/`hit-image` fence 与 `prompts.md` 一致；若新增拆分阅读稿导出文件，使用独立文件名且不覆盖 `article.md`，默认导出不受版式影响 | R1, R9 |
| T-E-11 | P1 | 原文留底 / 保护块 / AI 任务保护回归 | 编辑中文与图组后运行 mock 排版任务：`mergeLocalEditsIntoLatest` 保留本地修改节点（`userEdited` 标记）、图组/代码/表格原样透传；原文 `raw_inputs` 不可变；恢复 `raw_input` 后旧 job 失效（409 `JOB_INVALIDATED`）；拆分版式只读投影不改写这些流程 | R8, R9 |
| T-E-12 | P1 | 项目状态与页面级无回归 | 未保存离开提示/冲突 409 提示仍正常；删除稿件/后台管理/鉴权回归通过；切换预览版式不会发出 `/api/admin/*` 或 AI 模型请求；控制台无未捕获异常 | R8 |
| T-E-13 | P2 | 可访问性与键盘 | 版式切换控件有 `aria-checked`/`aria-pressed`、可键盘左右切换、焦点可见、标签明确「逐段对照 / 先中文后英文」；加载/保存失败/恢复按钮可读屏；切换时焦点不丢 | — |
| T-E-14 | P2 | 持久化迁移与回滚（P2 启用保存版式时） | 旧 `articles`/`recovery_snapshots` 无版式字段时默认 `paired`；`PATCH` 非法值 422、省略时保留原值；`revision` 乐观锁冲突 409；旧快照恢复默认 `paired` 不报错；切回 `paired` 不删除翻译/图片；回滚到不识别新字段的旧程序时，启用拆分送稿的稿件应被停用/提示，避免按逐段误推；导出/预览/预检/推稿全部读取同一持久化版式 | R9 |

### 4.6 视觉与真机验收（T-V）

| ID | P | 场景 | 检查点与验收标准 |
| --- | :-: | --- | --- |
| T-V-01 | P0 | 手机宽度与字号 | 在 320/375/430px 宽度及系统放大字体下打开拆分预览：正文无整体横向溢出（`scrollWidth <= clientWidth`），英文长词换行、代码块可读、表格容器内横向滚动不撑破页面；师徒头像 44×44 不被挤压、气泡与文字左对齐、中文/英文标签语言正确；h2 徽标与标题不换行错位 |
| T-V-02 | P0 | 英文入口与长图滚动 | 固定含两张四格漫画 + 多段正文的样稿，分别在 `duplicate`、`zh_only_en_text`、`zh_only` 下量测：中文区高度、英文横幅纵向位置、首段英文纵向位置、总高度、首屏到达英文区所需滑动距离/屏数、连续竖图最大高度；记录基线与差异（预期 `duplicate` 明显更长），确认产品可接受或触发高度预算提示；比较冷缓存/二次加载图片失败与滚动流畅度 |
| T-V-03 | P0 | 微信草稿真机预览 | 推送拆分样稿至测试草稿箱后，在微信公众平台编辑器和手机端预览：中英两区顺序与横幅、英文标题/正文/师徒英文标签、图片双区显示（同 URL 复用不裂图）、落款仅在文末一次、源代码块/表格/原图按约定出现、样式（背景/字体/颜色/圆角）未被清洗、无因锚点缺失导致的死链；记录截图与问题 |
| T-V-04 | P1 | 视觉设计验收 | 对照设计稿/样稿检查：中文区恢复标准段距（不再保留逐段紧缩 9px 绑定英文卡）、英文区白底长文排版非灰底卡片堆叠、分界横幅视觉层级清晰、英文标题层级完整（含 h4）、图注中/英文各自完整、图号在中文主图处可见且与英文引用一致 |
| T-V-05 | P1 | 阅读理解抽查 | 英文读者在不依赖跳转的前提下阅读 `zh_only_en_text` 样稿，能回答原图中的步骤/例外条件（验证英文源段回填而非只有中文图）；`zh_only` 样稿应明确暴露信息缺口（作为风险示例不静默发布） |
| T-V-06 | P2 | 多端/弱网 | iOS/Android 微信内打开草稿预览或本地模拟慢网：图片懒加载/失败占位不撑破布局；长图滚动；字体回退（无 Optima 时 Candara/Segoe UI）不导致标题溢出；无障碍字号下不重叠 |

---

## 5. 本轮已执行的基线检查记录

### 5.1 后端命令与结果

```powershell
cd E:\Projects\HIT公众号\workbench-zh-en-research\backend
..\..\workbench\backend\.venv\Scripts\python.exe -m pytest tests -q --tb=short -p no:cacheprovider
```

为避免单次超时，按相关套件分组运行，汇总结果见 §1.1；全部测试仅使用 `tmp_path` 数据目录与 mock AI/微信。
未执行真实 AI / 微信 API；未修改 `backend/`、`frontend/` 业务源码。

### 5.2 前端构建检查

- 临时操作：将主工作区 `frontend\node_modules` 只读复制到 worktree `frontend\node_modules` → `npm run build` 通过 → 删除 worktree `node_modules` 与 `dist`。
- 结果：`vue-tsc --noEmit` 通过；`vite build` 通过（164 modules，6.50s，chunk 大小提示仅 warning）。
- 注意：worktree 原本无 `node_modules`；这不是提交物，不留在仓库。

### 5.3 只读核对的主工作区改动

- `backend/tests/test_paragraph_translation.py`（主工作区未跟踪）：验证 `/translate-paragraph` 不写稿、不改 `revision`；成功返回 `{"en": ...}`；空英文或 `AIError` 返回 502；空 `zh` 422；不存在稿件 404。
- 主工作区未提交前端改动：`BilingualHeading`/`BilingualPair` 新增 `enNeedsReview`；`translationReview` 插件在中文文本变化时标记；默认编辑视图由 `zh` 改为 `bilingual`；工具条提供「更新本段英文 / 英文已核对 / 删除整段（中英文）」；`PreflightModal` 只统计顶层节点 `enNeedsReview`。相关兼容用例见 T-E-05~T-E-07。
- 当前分支不含上述改动，因此这些测试在 worktree 合入前无法直接运行。

---

## 6. 已知缺口与建议（POC/正式版前）

1. **补齐后端渲染测试**：当前完全没有针对 `render_serialized_hit_style` 拆分输出、落款唯一、h4 英文、单语 `role=none`、保护块/师徒英文标签的独立用例；建议按 §2 新增 3 个测试文件并在 POC 提交时一起落地（至少 T-R、T-I、T-C 的 P0 子集）。
2. **修复/确认 h4 英文丢弃**：`hit_style_adapter.py` 当前 h4 只取 `block.zh_inline`，拆分英文区必须渲染 `en_inline`，并补 T-R-06 回归。
3. **统一渲染入口参数**：`/preview`、`/preflight`、`/drafts`、`/export` 及 `WeChatPushService.create_draft` 必须使用同一版式/图片策略来源与同一 HTML 大小常量（建议抽到 `config` 或共享模块，消除 `main.py` 内联 `1_000_000` 与 `push_service.MAX_HTML_BYTES` 双份）。
4. **锁定图片策略与保护块策略**：`duplicate` vs `zh_only_en_text` vs `zh_only`、表格/列表/代码在英文区的行为需要在 POC 契约中固定，矩阵中已把关键断言写成可切换的明确期望，避免「实现什么测什么」。
5. **Preflight 新维度**：拆分模式需检查英文标题/关键段落缺失、图组 `source_nodes` 英文缺失、中文表格/列表未双语化、英文区无图等；阻断项与 warning 分开返回，避免污染现有 `issues` 口径或绕过现有未决卡片阻断。
6. **前端测试基建**：建议引入 Vitest + jsdom（ProseMirror 编辑器插件/状态/撤销单元测试）与 Playwright（手机预览、320/375/430 视口、滚动/高度量测、微信 HTML 渲染检查）；在此之前按 T-E/T-V 手工验收清单执行并记录截图。
7. **主工作区改动合并前**：在 `extensions.ts`/`WorkbenchView.vue` 合并时保留本分支的只读版式状态与主工作区的 `enNeedsReview`/翻译工具条；合并后重新跑 T-E-05~T-E-07；`PreflightModal` 需决定是否递归统计图组 `source_nodes` 中的待核对段落。
8. **真机微信草稿验收**：代码层没有任何单篇图片数硬上限，且仓库 README/审计未给出平台实测数值；T-P-09 必须在测试账号草稿箱完成一次真实 `draft/add` + `draft/get` + 手机预览，截图留档；不得使用群发接口。

---

## 7. POC 完成后可立即执行的验证命令

> 说明：POC 尚未实现，以下新测试文件名与查询参数名（`layoutMode`/`splitImages` 或最终确定的 `readingLayout`）以 Builder 实际落地接口为准；如名称不同，只需同步测试中的请求参数名。执行环境继续使用主工作区 venv 或在本 worktree 创建独立 `.venv`（`backend/.venv` 已被 `.gitignore` 忽略）。

### 7.1 后端定向验证（P0 门禁）

```powershell
cd E:\Projects\HIT公众号\workbench-zh-en-research\backend

# 1) 新增拆分专用测试（POC 落地后）
..\..\workbench\backend\.venv\Scripts\python.exe -m pytest `
  tests\test_bilingual_split_render.py `
  tests\test_bilingual_split_images_push.py `
  tests\test_bilingual_split_pacing.py -v --tb=short

# 2) 受影响的既有基线回归（默认逐段/序列化/推送/图片/预检/pacing）
..\..\workbench\backend\.venv\Scripts\python.exe -m pytest `
  tests\test_phase1_pipeline.py `
  tests\test_phase2_ai_pipeline.py `
  tests\test_ai_layout_stability.py `
  tests\test_phase3_wechat_push.py `
  tests\test_image_generation.py `
  tests\test_image_pacing_v2.py `
  tests\test_v3_pacing_and_review.py `
  tests\test_ux_polish_status_and_preflight.py `
  tests\test_paste_normalization.py `
  tests\test_raw_input_view.py `
  tests\test_article_delete.py -q --tb=short

# 3) 全量（基线已知 2 个并发时序失败；先单独重跑确认，不要直接当成本次回归失败）
..\..\workbench\backend\.venv\Scripts\python.exe -m pytest tests -q --tb=short
..\..\workbench\backend\.venv\Scripts\python.exe -m pytest `
  tests\test_v3_progress_and_concurrency.py -v --tb=short
```

如 POC 尚未新增测试文件，先运行第 2/3 组，确认拆分改造未破坏现有基线；同时可直接运行单模块快速检查：

```powershell
# 只跑渲染/序列化/推送/节奏相关单测
..\..\workbench\backend\.venv\Scripts\python.exe -m pytest `
  tests\test_phase1_pipeline.py::test_bilingual_import_explicit_render_and_code_verbatim `
  tests\test_phase1_pipeline.py::test_layout_ip_notes_roundtrip_and_shared_images `
  tests\test_phase3_wechat_push.py `
  tests\test_image_pacing_v2.py::test_compute_plan_budget_boundaries `
  tests\test_v3_pacing_and_review.py::test_t04_inspect_pacing_detects_text_run_image_run_and_is_side_effect_free -v
```

### 7.2 前端类型检查与构建

```powershell
cd E:\Projects\HIT公众号\workbench-zh-en-research\frontend
# worktree 当前无 node_modules；用 npm ci 安装（或临时复制主工作区依赖后删除）
npm ci
npm run build
# 若已引入前端单测：
# npm test
# npx playwright test tests/e2e/bilingual-split.spec.ts
```

### 7.3 POC 接口冒烟（不碰正式 data，不调用真实 AI/微信）

```powershell
# 建议用独立临时数据目录启动后端（不要指向主工作区 workbench\data）
cd E:\Projects\HIT公众号\workbench-zh-en-research\backend
$env:WORKBENCH_DATA_DIR = "$env:TEMP\wb-split-poc-data"
$env:WORKBENCH_TEAM_PASSCODE = ""
$env:WORKBENCH_REQUIRE_AUTH = "0"
$env:AI_API_KEY = ""
$env:WECHAT_APP_ID = ""
$env:WECHAT_APP_SECRET = ""
..\..\workbench\backend\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 另开终端：创建测试稿并读取拆分预览（参数名以 POC 实现为准）
$body = @{ text = "# 拆分样稿 · Split Sample`n`n第一段中文说明。`n`nFirst English paragraph.`n`n第二段中文说明。`n`nSecond English paragraph." } | ConvertTo-Json
$art = Invoke-RestMethod -Uri http://127.0.0.1:8000/api/articles -Method Post -ContentType "application/json" -Body $body
$id = $art.id
Invoke-RestMethod "http://127.0.0.1:8000/api/articles/$id/preview?layoutMode=split&splitImages=duplicate" | ConvertTo-Json -Depth 4
Invoke-RestMethod "http://127.0.0.1:8000/api/articles/$id/preview?layoutMode=split&splitImages=zh_only_en_text" | ConvertTo-Json -Depth 4
Invoke-RestMethod "http://127.0.0.1:8000/api/articles/$id/preflight" -Method Post | ConvertTo-Json -Depth 5
```

快速人工核对点：响应 `html` 中中文段全部在英文横幅前、英文段全部在横幅后、`hero-tea-welcome.png` 只 1 次、`href="#` 为 0、`style` 内无引号；`GET /api/articles/$id` 的 `revision` 与 `document` 在多次预览调用后不变。

### 7.4 主工作区兼容改动合入后的命令（只读参考，不在本阶段执行）

```powershell
# 仅在整合主工作区未提交改动后的分支/worktree 运行
cd <整合后的 worktree>\backend
..\..\workbench\backend\.venv\Scripts\python.exe -m pytest tests\test_paragraph_translation.py -v --tb=short
```

---

## 8. 交付给 Lead 的后续动作清单

- [ ] POC 实现后按 §7.1 运行既有基线回归（默认逐段字节级不变）。
- [ ] Builder 落地新增测试或由测试补齐 `test_bilingual_split_render.py` / `test_bilingual_split_images_push.py` / `test_bilingual_split_pacing.py` 的 P0 用例。
- [ ] 确认并冻结 POC 契约：版式参数名、三种图片策略、表格/列表/代码保护块英文区行为、缺英文/缺图阻断 vs warning 口径。
- [ ] 引入前端最小测试框架或执行 T-E/T-V 浏览器清单（至少验证切换视图/版式不 dirty、不增 revision、撤销栈保留、恢复快照/Diff 一致）。
- [ ] 正式启用拆分送稿前：合并主工作区段落翻译改动并跑 `test_paragraph_translation.py` + T-E-05~07；完成 T-P-09 真机微信草稿箱冒烟并截图留档。
