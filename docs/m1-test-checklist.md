# M1 验收清单｜双语拆分服务（冻结契约对齐）

> 适用：`E:\Projects\HIT公众号\workbench-zh-en-research` 分支 `research/bilingual-split-layout`
> 基准：`05ac019`；设计依据：[bilingual-split-v2-decision.md](./bilingual-split-v2-decision.md)
> 使用方式：Builder 交付 M1 后，Tester 按本清单逐项勾选；每个 `[ ]` 可直接转为一条自动化断言或一条 pytest 用例。**P0 项任一失败即不通过 M1 验收**；P1 可在明确记录后进入 M2，但不得静默跳过。

---

## 0. 冻结契约（验收 oracle）

| 契约项 | 必须实现 / 必须断言 |
| --- | --- |
| 文章版式 | `readingLayout: "paired" \| "zh_then_en"`，旧稿/缺省为 `paired`；非法值拒绝；`PATCH /api/articles/{id}` 省略该字段时保持原值并正常递增 revision |
| 图片语言 | `imageLanguage: "bilingual" \| "zh" \| "en"`；封面永远只用 `bilingual`；正文在 `paired` 缺省/兼容为 `bilingual`，在 `zh_then_en` 下生图/上传/采用/编辑必须显式传 `zh` 或 `en`（缺失返回 `IMAGE_LANGUAGE_REQUIRED`，非法返回 `INVALID_IMAGE_LANGUAGE`） |
| 卡与变体存储 | `cards` 保留现有双语（`bilingual`）提示词/资产/状态，不因切到 `zh_then_en` 被覆盖；`card_variants` 以主键 `(card_id, image_language)` 仅存 `zh`/`en`，各有独立 prompt/copy/ratio/asset/state/plan_version；封面不建 variant |
| 原图截图 | `originalImage` 在 `zh_then_en` 使用严格口径：`enPolicy ∈ {pending, en_screenshot, neutral_reuse, en_steps}`；`pending` 阻断；仅 `en_screenshot`（且 `enAssetId` 指向有效英文截图资产）/`neutral_reuse`（作者显式确认语言中立）/`en_steps`（`enSteps` 非空）可通过；仅写 `captionEn` 绝不足以放行；中英区不得自动互贴中文界面截图 |
| 渲染隔离 | `zh_then_en`：中文区只出现中文正文/中文标题/中文师徒/中文图注 + `zh` 图；英文区（English Version 横幅之后）只出现英文正文/英文标题/英文师徒/英文图注 + `en` 图；代码字面量按约定原样复用；表格/列表按冻结方案输出英文等价内容或缺项被 Preflight 阻断；不允许另一套图临时代替 |
| 微信 HTML 约束 | 不输出 `#anchor` / 页内跳转；发布 HTML 不得含 `id="..."` 锚点、`href="#..."`、预览属性（`data-preview-*`）、`/api/assets` 或本地绝对路径；`style` 内无引号；落款 `hero-tea-welcome.png` + `HIT 扫地僧` + 文案**仅在全文最末尾出现恰好 1 次**（中文区结束/英文区开头均不得出现） |
| 1MB 上限 | `Preflight`（`/api/articles/{id}/preflight`）与 `WeChatPushService.create_draft` 必须使用**同一个常量** `config.MAX_PUBLISH_HTML_BYTES = 1_000_000`（禁止一处改另一处漏改；两处都需在替换图片 URL 后复检），按 UTF-8 字节 `>= 1,000,000` 拒绝 |
| 版式一致性 | `Preflight` 与 `push_service` 必须以**同一文章 `readingLayout`** 调用同一序列化/渲染路径（含 `zh_then_en` 下的 `zh`/`en` 变体取图、原图策略、保护块渲染）；送稿时按已保存 `readingLayout` + `revision` 锁定 |
| 导出 | `zh_then_en` 的 ZIP 导出按语言拆分文件并以 **`-zh` / `-en` 后缀**区分（正文、提示词、对应图片/引用路径一致，禁止互相覆盖或把另一语言的图写进错误语言目录）；`paired` 现有 `clean_md` / `work_md` / `zip` 输出保持回归不变 |

---

## 1. 验收前置与运行环境

```powershell
cd E:\Projects\HIT公众号\workbench-zh-en-research\backend
# 统一使用工作区外只读 venv（或 Builder/Lead 指定环境）；所有测试用 tmp_path + mock
..\..\workbench\backend\.venv\Scripts\python.exe -m pytest tests -q --tb=short -p no:cacheprovider
```

- 所有新增 API 测试必须使用 `load_settings(data_dir_override=tmp_path / ...)` / `settings_override`；禁止写入正式 `data/`；AI 用 `httpx.MockTransport`，微信用 `FakeWeChatAPI`；任何测试不得发起真实外网调用。
- 前端验证命令：`cd E:\Projects\HIT公众号\workbench-zh-en-research\frontend && npm ci && npm run build`（`vue-tsc --noEmit && vite build` 必须通过；worktree 若临时借用主工作区 `node_modules` 需验证后删除）。
- 建议 Builder 交付时附上实现改动文件清单与 M1 测试文件；若 Builder 未新增测试，Tester 按本清单在 `backend/tests/test_bilingual_split_m1_*.py` 补齐（不改 Builder 正在进行中的文件）。

---

## 2. Gate A：迁移、存储与基础契约（必须自动化）

| ID | 级别 | 检查点与断言 | 证据/命令 |
| --- | :-: | --- | --- |
| A1 | P0 | 旧库迁移：用 `05ac019` 结构旧 SQLite（无 `reading_layout`/`card_variants`/`image_language`）初始化/升级；断言旧文章 `readingLayout=paired`，`card_variants` 空表，`assets`/`image_generations.image_language` 默认 `bilingual`，旧 API 读取成功且不报列缺失 | 新测试 `test_migration_legacy_schema_defaults` |
| A2 | P0 | `PATCH /api/articles/{id}` 设置 `readingLayout`：`paired→zh_then_en→paired` 持久化，响应/GET 回读一致；非法值拒绝且不落库；省略字段保留原值；每次合法 PATCH 仅 revision +1；切换本身不创建 variant/资产/生图任务、不修改 `document` | 新测试查看 `revision`、DB `card_variants` 行数、mock 请求数 |
| A3 | P0 | 响应契约：文章详情/列表返回 `readingLayout`；非封面正文卡返回 `variants.zh`、`variants.en`（未准备时清楚显示 `pending`/空资产，而不是缺失字段）；`cards` 顶层 `bilingual` prompt/asset/state 仍保留；封面无 zh/en 变体 | API schema 断言 |
| A4 | P0 | 切换版式只读效果：`readingLayout=zh_then_en` 下不删除/覆盖 `cards.asset_id`、`cards.prompt`、`cards.state`；切回 `paired` 后原双语资产与预览内容不变（资产 ID 字节级一致） | 旧稿含已采用双语图样例 |
| A5 | P0 | `card_variants` 不变量：主键 `(card_id,image_language)` 唯一；DB 层拒绝/忽略 `bilingual`/非法语言写入 variant；variant 的 `article_id` 与卡一致；删除稿件/删除卡/恢复图组时相应 variant 级联或按契约处理，无孤儿行 | SQL/API 断言 |
| A6 | P0 | 快照/恢复：`save_recovery_snapshot` 同内容比较包含 `reading_layout` 与 `card_variants`；切换 `readingLayout` 后触发自动留点不会因旧比较口径漏记；手动快照→改版式/改 variant→恢复快照后 `readingLayout`、`card_variants`、`cards`、`groups` 全部还原；旧快照缺字段读作 `paired` + 空 variants | 扩展恢复测试 |
| A7 | P1 | Diff 对比：切换 `readingLayout` 不产生整篇删除/重插的 diff 行；`stats`/原有行不变；若响应新增版式字段，其值为当前版式且不污染逐段比较 | `GET /api/articles/{id}/diff` |
| A8 | P1 | 兼容字段：`GET /api/articles/{id}/preview` 可读取当前保存的 `readingLayout`（若 POC/M1 提供查询参数则与保存值一致，非法值拒绝）；`paired` 预览 HTML 与基线 golden 规范化对比一致 | 默认逐段回归 |

---

## 3. Gate B：分区渲染与内容隔离（`zh_then_en`，必须自动化）

| ID | 级别 | 检查点与断言 | 证据/命令 |
| --- | :-: | --- | --- |
| B1 | P0 | 分区顺序：中文全文（中文标题/正文/引用/师徒/图/图后说明）在前；唯一一次 English Version 横幅（含英文标题/导语）在中；英文全文在后；各自内部顺序与原文档/章节顺序一致 | 新渲染测试解析 HTML 区间 |
| B2 | P0 | 中文区无英文残留：夹具英文段落使用唯一 `EN_SENTINEL_*`，断言不出现在横幅之前（标题、正文、引用、师徒、图注、alt 全覆盖）；中文区不出现 `bilingual` 图以外的 `en` 图、英文师徒标签、英文字幕 | 新测试 |
| B3 | P0 | 英文区无中文残留：提取横幅之后可见文本，排除 `<pre>/<code>/style/script` 与白名单技术标识/姓名后，`[\u4e00-\u9fff]` 为 0；英文区不得出现中文标题、中文正文、中文引用、中文师徒标签、中文图注；英文缺译段落不得静默回填中文 | 新测试（注意不能用“含拉丁字母即英文”） |
| B4 | P0 | 单语/缺译节点：`enReady=false`/空英 `bilingualPair` 在中文区正常、英文区不出现空白灰框中文，应有缺译标记并进入 Preflight（阻断/告警按契约）；中文空/仅英文节点只出现在英文区；列表/表格/原图缺英文策略不得静默漏掉 | 新测试 |
| B5 | P0 | 双模式取图严格隔离：`paired` 只用 `cards.asset_id`（bilingual）；`zh_then_en` 中文区只引用 `card_variants[zh].asset_id`、英文区只引用 `card_variants[en].asset_id`；不得把 `zh` 资产放到英文区、把 `en` 资产放到中文区、或把 `bilingual` 图塞进分区任一区；缺 variant 时预览显示明确的「缺中文/英文图」状态而非借图 | 图像 URL/assetId 映射断言 |
| B6 | P0 | 落款唯一且在最末：`zh_then_en` 预览与发布 HTML 中 `hero-tea-welcome.png`（或其发布路径）恰好 1 次、`>HIT 扫地僧</p>` 1 次及签语文案各 1 次，位置严格在英文区所有内容之后；中文区结束处无落款；`paired` 与纯中文稿落款行为不回归；`signatureId`（manuals/field/tea/story/craft）文案正确 | 新测试 + 现有 `test_layout_ip_notes_roundtrip_and_shared_images` |
| B7 | P0 | 师徒对话与引用：中文区仅中文气泡/中文标题（老师傅手记/小机器人问）+ 对应头像；英文区仅英文正文/英文标题（Field notes / The robot asks）；两区头像 44×44 圆形样式与图标一致、无中文副标题混入英文区；普通 `blockquote` zh/en 正确分区 | 新测试解析文本/样式 |
| B8 | P0 | 保护块：代码在中文/英文区按冻结规则渲染（语言中立代码可原位复用同字面量；注释影响理解时按约定或告警），代码内容与换行/缩进/转义不被 AI 改动；`protectedTable` 必须输出英文等价表或按严格口径阻断/待办，禁止英文区静默显示中文表格；列表项数/顺序/`start` 不丢失且英文区不得静默透传中文；不允许任何保护块静默消失 | 新测试含表格/列表/代码夹具 |
| B9 | P0 | `originalImage` 严格口径：`enPolicy` 默认 `pending` 时 `zh_then_en` Preflight 阻断；`en_screenshot` 且 `enAssetId` 有效 → 英文区渲染英文截图，中文区渲染原图；`neutral_reuse` → 允许中英共用（需有显式确认记录），英文区图注只英文；`en_steps` 且 `enSteps` 非空 → 英文区用完整英文步骤替代截图且不贴中文截图；仅填 `captionEn` 不满足；缺图/缺英文截图/空英文步骤分别有明确错误码 | 新测试覆盖 4 种 policy + 反例 |
| B10 | P1 | 纯中文稿：`hasBilingual=false` 时 `zh_then_en` 不生成空白英文区/横幅/英文落款；若声明 `zh_then_en` 需要英文而缺失，Preflight 有明确阻断或告警且不误推空英文页 | 新测试 |
| B11 | P1 | HTML 安全与微信兼容：所有 `style="..."` 内无单/双引号；无 `href="#..."`、无 `id="..."` 锚点；无 `<style>`/外链 CSS；发布模式无 `data-preview-*`/占位块/`/api/assets`/本地绝对路径；英文区使用清爽英文正文样式而非逐段灰底卡片堆叠 | 新增发布 HTML 断言 |
| B12 | P1 | 标题层级与行内格式：h2/h3/h4 均按语言输出对应标题（重点补测当前基线 `hit_style_adapter` 的 h4 只取 `zh_inline` 缺陷）；粗体/斜体/行内 code/高亮/下划线/软换行/`http(s)` 链接在两区保留；非 `http(s)` 链接不输出 `<a>` | 新测试 |
| B13 | P1 | `figureGroupSlot`：两段转一组两卡时中英文区各自遵守 `after_zh`/`after_en` 归属（中文区仅 `after_zh`、英文区仅 `after_en`）；恢复原文后两区从文档重新渲染，旧槽/旧卡引用消失；未采用/生成中/失败/待核对卡片预览有状态、发布无占位并 Preflight 阻断；卡片自身图内文案语言按 M2 规则验收（M1 至少不串用变体） | 新测试 + 现有 phase1/image_generation 回归 |

---

## 4. Gate C：语言变体生图、采用与并发（必须自动化 mock）

| ID | 级别 | 检查点与断言 | 证据/命令 |
| --- | :-: | --- | --- |
| C1 | P0 | 封面限制：任何 `imageLanguage` 非 `bilingual`/`None` 的封面生图/上传/采用请求被拒绝（`COVER_IMAGE_LANGUAGE_INVALID` 或等价 4xx），封面仍只存于 `cards` 单一资产，不生成 variant | API 测试 |
| C2 | P0 | `paired` 兼容：正文生图/上传/采用缺省 `imageLanguage` 按 `bilingual` 处理；重复触发防抖仍按 `(card_id, "bilingual")`；旧前端不传 `imageLanguage` 时全链路保持旧行为 | 现有 `test_image_generation.py` 回归 + 新测试 |
| C3 | P0 | `zh_then_en` 强制显式语言：正文单卡生图、批量生图、上传资产、改文案/提示词、采用资产等入口缺 `imageLanguage` 返回 400 `IMAGE_LANGUAGE_REQUIRED`；传非法值 400 `INVALID_IMAGE_LANGUAGE`；传 `bilingual` 给正文在 `zh_then_en` 的允许/拒绝规则按冻结契约断言（若有允许场景需明确记录） | API 测试 |
| C4 | P0 | 变体状态隔离：为同卡生成/上传/采用 `zh` 不改 `cards` 的 bilingual prompt/asset/state，不改 `en` variant；`en` 同理；`cards` 原有双语资产 ID 在切版前后保持不变；`variants.zh/en` 响应独立更新，文章 revision 按契约递增但只影响对应写入 | API + DB 断言 |
| C5 | P0 | 跨语言资产保护：把 `zh` 资产采纳到 `en` variant、把 `en` 资产采纳到 `zh`、把单语资产采纳到 `bilingual` 主卡均返回 `ASSET_LANGUAGE_MISMATCH`；资产响应/DB 带正确 `imageLanguage` 与 `sharedPlanVersion`；不同稿件/不同卡资产仍 `ASSET_MISMATCH` | API 负例测试 |
| C6 | P0 | 同变体并发去重 & 跨变体并行：同卡同语言已有 `queued/running` 任务时再次 `POST generate-image` 返回同一在途记录、不新建第二次任务；同卡 `zh` 与 `en` 可同时各有 1 个在途任务且互不阻塞；批量生图按目标语言只跳过该语言的已采用/在途/待核对版本，不误跳过另一语言 | mock 生图测试 |
| C7 | P0 | 版本与迟到结果：variant `plan_version`/`shared_plan_version` 变更后，旧版本迟到生成结果不得覆盖新 prompt/资产或自动采用；采用接口必须校验 asset 所属 article/card/language/version；服务重启/失败重试只清理对应 `(card_id,image_language)` 状态 | 测试用可控延迟 FakeImage + 直接 DB 改计划版本或重试路径 |
| C8 | P1 | 图组/快照/恢复交互：`figureGroupSlot` 恢复后对应 variant 不再参与 preflight/list 计数；恢复快照同时还原 `card_variants` 与已采用资产关系（资产文件保留）；删除稿件清理 `card_variants`/资产文件；旧快照恢复不报错 | API/DB 测试 |
| C9 | P1 | 并发锁 SQLite 健康：并行调用 3+ 线程生成/上传/更新 zh/en variant 与状态轮询，不出现 `database is locked` 泄漏为 500；写入失败可重试且不产生重复在途任务；单次卡片操作不持有 DB 事务跨越外部生图调用（只读核对/日志断言） | 新并发烟测（显式事件同步，见附注） |
| C10 | P1 | 列表/状态摘要：`zh_then_en` 列表 `bodyTotal = 正文卡数 × 2`，`bodyReady` 按已采用 zh/en variant 计；`pendingAdoptCount/generatingCount/failedCount/staleCount/missingCardCount` 精确区分语言；`paired` 列表计数保持旧口径；原图缺失计数按严格 `enPolicy` 规则统计 | 扩展 `test_ux_polish_status_and_preflight.py` |

---

## 5. Gate D：Preflight、推送与导出（必须自动化）

| ID | 级别 | 检查点与断言 | 证据/命令 |
| --- | :-: | --- | --- |
| D1 | P0 | 版式感知 Preflight：`paired` 只要求每张活跃正文卡的 `bilingual` 已采用+有效资产，不要求 zh/en variant；`zh_then_en` 逐卡同时要求 `zh` 与 `en` 都已采用且资产存在/有效，缺任一语言产生可定位 issue（含 `cardId`/`cardNumber`/`imageLanguage`/状态与原因），`ready=false`，`/drafts` 返回 `PREFLIGHT_FAILED` 且零微信 API 调用；`zh_then_en` 下只有 `bilingual` 不得被当作满足任一语言 | 新 Preflight 测试矩阵 |
| D2 | P0 | 缺失态全覆盖：`zh_then_en` 下未生成、提示词空、生成中、待核对候选、失败、stale、资产文件缺失、已恢复图组等逐项断言 issue/不误报；切换 `readingLayout` 只改变当前模式要求，未选模式的缺图不阻断当前模式 | 扩展 Preflight 测试 |
| D3 | P0 | `originalImage` 严格阻断：`zh_then_en` 中 `originalImage` 缺 `assetId` 阻断；`enPolicy=pending` 阻断；`enPolicy=en_screenshot` 但无有效 `enAssetId` 阻断，上传英文截图后放行；`en_steps` 空文本阻断（`EN_STEPS_REQUIRED`）、非空放行；`neutral_reuse` 需显式设置后放行；`paired` 忽略 `enPolicy` 不阻断；仅 `captionEn` 不满足；更新策略接口版本冲突返回 409 | 新测试覆盖 4 policy + 上传/更新接口 |
| D4 | P0 | 共用 1MB 常量：`config.MAX_PUBLISH_HTML_BYTES == 1_000_000`；`push_service` 与 `main.py` 预检均引用该常量（代码检索 + 行为测试）；构造发布 HTML 分别为 `999,999` 字节（通过）与 `1,000,000` 字节（预检产生 size issue/`HTML_TOO_LARGE`，推送在上传前拒绝）；替换微信图片 URL 后体积跨过阈值时推送再次拒绝；是否存在预检在 unresolved 时不计算 htmlBytes 的旧行为需记录/测试 | 新边界测试 + 源码断言 `import`/常量引用 |
| D5 | P0 | Preflight 与 push 同源：同一 `revision` + `readingLayout` 下，`/preflight` 计算的 `htmlBytes` 与 `push_service` 构建的发布 HTML 字节一致；保存到草稿箱的 HTML 分区顺序、落款次数、正文 `<img>` 数量与预检口径一致；`zh_then_en` 推稿只接受保存的版式，改版式/改 variant 后旧 revision 返回 409，不能先按旧版式送稿 | 扩展 `test_phase3_wechat_push.py` 或新测试 |
| D6 | P0 | 推送图片按变体严格取图：`zh_then_en` 草稿正文中，中文区 `<img>` 的源文件全部来自 `zh` variant 资产、英文区全部来自 `en` variant 资产（用 FakeWeChatAPI 记录的 `(upload 顺序 -> 源路径/图片字节)` 反查 URL 并断言），绝不出现 bilingual 图或语言错配；`paired` 只上传 `bilingual` 资产；封面仅一次 `upload_cover` + `thumb_media_id`，不进入正文 | 新推送测试（FakeWeChatAPI 记录上传字节 hash） |
| D7 | P0 | 推送上传计数与回读：`zh_then_en` k 张正文卡通常产生 2k 张唯一正文图（路径不同、不去重成 k），另加头像/标题徽标/分隔/落款等按本地 Path 去重；断言 `upload_body_image` 调用次数、正文 `<img>` 总出现次数与 `draft/get` 图片数一致（含重复引用）；`paired` 旧测试计数（如 4+headings）保持；`operationId` 幂等/超时未知态/回读失败不重复建稿回归 | 扩展 phase3 推送测试 |
| D8 | P0 | 发布 HTML 卫生：两种模式发布 HTML 无 `#anchor`/`href="#`、无 `id="..."`（尤其是锚点目标）、无预览属性、无占位、无 `/api/assets`/本地绝对路径；`style` 内无引号；`paired` 发布输出与基线一致（除约定迁移字段外） | 新断言 + phase3 既有回归 |
| D9 | P0 | ZIP 导出 `-zh/-en` 后缀：`zh_then_en` 调 `GET /api/articles/{id}/export?format=zip` 解压检查：中文/英文分别有带 `-zh`/`-en` 后缀的正文、提示词与图片引用文件（文件名稳定、不互相覆盖、不串插图或 prompt）；每份正文只含对应语言内容与图；`prompts` 不混入另一语言提示词；`paired` 导出保持现有 `article.md`/`prompts.md`/`images` 规则且旧测试通过 | 新导出测试 + `test_phase1_pipeline.py::test_revision_conflict_group_split_restore_and_export_zip` |
| D10 | P1 | 导出/预览/快照一致性：`zh_then_en` 导出内容与同一版式预览/发布内容中的图号、落款、区块顺序一致；旧快照/导出无 `readingLayout` 字段时按 `paired`；`clean_md` 逐段格式不被分区偏好破坏（如另有分区导出文件则独立命名） | 新测试 |
| D11 | P1 | 前端集成冒烟（M1 若含前端）：切换版式保存 `readingLayout` 后预览刷新为对应模式，不丢编辑器内容/不误标 `enNeedsReview`；选择图片语言调用 `imageLanguage`；展示缺 zh/en 图的阻断原因；跨语言采用按钮不可用/被服务端拒绝时给出明确错误；`paired` 既有编辑/翻译/撤销回归 | 手工/浏览器 + `npm run build` |

---

## 6. 回归门禁（每次 M1 交付必跑）

```powershell
cd E:\Projects\HIT公众号\workbench-zh-en-research\backend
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
  tests\test_article_delete.py -q --tb=short -p no:cacheprovider

# 新增 M1 契约/渲染/变体并发/推送导出测试（按实际文件名替换）
..\..\workbench\backend\.venv\Scripts\python.exe -m pytest `
  tests\test_bilingual_split_contract.py `
  tests\test_bilingual_split_render.py `
  tests\test_bilingual_split_variants_concurrency.py `
  tests\test_bilingual_split_push_export.py -q --tb=short -p no:cacheprovider

cd ..\frontend
npm ci
npm run build
```

- 通过标准：上述全部测试通过；`paired` 默认行为无回归；无新增真实网络调用/正式 data 写入；无 `database is locked`、无 flaky 重跑依赖。
- 注意：基线 `tests/test_v3_progress_and_concurrency.py::test_t01` / `test_t09` 当前因 Windows 上 `check_prose` 子进程约 1s/次导致 5s 等待过紧而失败（详见 §7），**不要把这两个旧超时失败算作 M1 回归失败，也不要直接放宽断言掩盖真实竞态**；用独立 M1 并发锁测试（C6/C7/C9）验收变体并发。

---

## 7. 附：已知基线并发失败诊断（只读结论，供验收时排除噪声）

- **结论**：`test_t01` / `test_t09` 失败不是 `pipeline.py` / SQLite 的并发正确性 bug，也不是 M1 `(card_id, image_language)` 锁的冲突前兆；根因是**文风检查每次调用启动 Python 子进程（本机约 1.05s/次）占用数秒，而测试固定 5 秒等待/5 秒轮询窗口过紧**。
- **证据**：
  - `backend/app/prose/checker.py:72-115` `check_chinese_nodes` 使用 `subprocess.run([sys.executable, "-B", CHECK_PROSE_SCRIPT, ...])`；实测本机单次 1.04~1.14s。
  - `backend/app/prose/checker.py:151-157` `diff_prose_nodes` 每次分别跑 `before`/`after` 两次子进程；`pipeline.py:1124-1147` Stage 1 对每个 chunk 调用它；t01 两个 chunk 并行产生 4 个子进程，实测 chunk 响应 2.88s → plan 请求 7.42s，间隔约 4.5s，直接吃光 `test_v3_progress_and_concurrency.py:207` 的 5s 等待（实测 `wait` 4.825s 附近抖动，超时即报“首批 3 张卡未进入工作线程”，但此时还停在 Stage 1 文风检查）。
  - `pipeline.py:2711-2724` 卡片阶段在主调度线程内对每张完成卡同步 `check_chinese_nodes`（约 1s/张 × 7 张≈7s），叠加 `test_v3_progress_and_concurrency.py:213-222`（2.5s 中态轮询）与 `238-243`（5s 完成轮询）→ 即使首批等待侥幸通过，最终完成轮询也可能超时（实测扩大等待后 t01 19.7s、t09 8.9s 均通过；不扩大等待时 t01 首等待失败、t09 单跑 4.33s 压线通过、并行时因 CPU 争用超 5s 失败）。
- **修复建议（按优先级，仅供后续排期）**：
  1. 测试侧：将 `timeout=5.0`/`range(50/100)` 改为显式就绪条件 + 足够超时（≥30s）或注入快速/无副作用 prose checker fixture，避免 5s 魔法值；失败信息附带 job status 便于定位阶段。
  2. 生产侧：`check_chinese_nodes` 改为进程内/常驻或缓存 baseline 检查；卡片阶段勿在主调度线程同步跑外部子进程（放入 worker 或后台队列/异步回填 warnings），避免串行阻塞进度落库与并发释放；同时保持不在 SQLite 写事务内做子进程/网络调用。
- **对 M1/M2 的影响**：
  - 基线失败**不表示** M1 `(card_id,image_language)` 并发锁有冲突；M1 可正常按卡+语言建独立互斥。
  - 但 **M1/M2 的卡片数量/调用频率会增加（zh+en 双变体）**，若沿用现有 5s 等待，测试更易假失败；M1/M2 若在同一调度路径增加语言变体，必须避免把 prose 子进程/生图调用放进 `db.transaction()` 或持锁区，先领取/更新再释放锁，另写显式事件同步的变体并发测试（C6/C9）。

---

## 8. 验收签署记录

| Gate | 结果（Pass/Fail/Blocked） | 失败用例 ID / 说明 | 执行人 / 时间 |
| --- | --- | --- | --- |
| A 迁移与基础契约 |  |  |  |
| B 分区渲染 |  |  |  |
| C 变体生图并发 |  |  |  |
| D Preflight/推送/导出 |  |  |  |
| 回归 + 前端构建 |  |  |  |

**放行标准**：A/B/C/D 中所有 P0 项通过 + 回归套件通过（基线 t01/t09 噪声单独记录）+ 前端构建通过 + 无未决 P0 风险；P1 项未通过须在记录中写明影响与 M2 跟踪人。
