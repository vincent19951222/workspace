# 方案 A｜新稿直接先中后英，历史逐段稿照常使用

本稿取代 M1/M2 的同稿切版交互。保留成对编辑和既有存储。新稿一次排版得到两套正文图提示词，作者按语言发起生图、核对采用。历史稿无需重新排版或补资产。

## 1. 默认值和兼容边界

- **数据库默认 paired，应用新建默认 zh_then_en。** 保留 `backend/app/db.py` 中 articles 和 recovery_snapshots 建表、ALTER 的 `DEFAULT 'paired'` 及缺字段回读规则。禁止全表改值、按日期猜版式或补建历史变体。迁移前已有记录和旧快照仍逐段，现有 M1/M2 稿按已存值打开。
- **只改创建入口。** `article_service.py::create_article_from_import` 目前 INSERT 未列 reading_layout。新增关键字参数 `reading_layout="zh_then_en"` 并显式写列。检查首次快照同步。恢复 raw_input 保留该稿版式，恢复快照服从快照记录。
- **保留 API 兼容，无产品切换入口。** `models.py::ArticleCreateTextRequest` 及 `main.py` 的 POST `/api/articles`（JSON）、`/api/articles/import`（Form）接受可省略的 `readingLayout`，省略统一分区，显式 paired 仅供兼容调用及回归，非法值 422。保留原 PATCH 明确传值及 revision 校验以兼容 M1/M2，省略不变。前端创建和保存不发送版式，禁止沿用上篇或浏览器偏好。封面仍独立共用一张。

## 2. 一键 AI 排版

修改 `backend/app/jobs/pipeline.py`。任务绑定持久化版式，写入及重试核对当前版式，失效任务退出。下述新增处理仅用于分区稿。paired 走原有翻译、规划、双语提示词、拆卡和重试，不调用分区模型。

### 翻译完成后，全文规划前

1. 在章节均成功且尚未 `planDone` 时读取最新文档。现有章节分批落库，不能假设仍有一次全文提交。调用 `ai/split_spec.py::ensure_document_block_ids`，只选缺译或过期的 protectedTable、bulletList、orderedList。有效人工译文跳过，已有待核对人工译文保留并提醒。代码与原图不参与。
2. 从 `ai/split_service.py::translate_article_blocks` 抽取不写库的调用逻辑，复用 `prepare_blocks_for_translation → translate_blocks → validate_and_restore_translated_blocks`，不回调本机 HTTP。先以 `inspect_list_shape` 隔离复杂列表。按块隔离失败，成功项在短事务内复核 job、版式、块 ID 和源 hash 后写 attrs。表格写 headersEn/rowsEn，列表写二维 enItems，均写 `enSourceHash = result.sourceHash`、`enNeedsReview=false`。不能覆盖请求期间的人工编辑。
3. 有变化才递增一次 revision，规划重新读取最新稿。记录块处理完成标志，重试卡片不重译块。复杂列表、翻译失败或源变更写带 nodeId 的 warning，保留原文并继续排版。**排版可完成，缺英文仍阻断体检和送稿**，继续保留人工补译入口。含中文界面的原图仍须英文截图或英文步骤。

### 全文规划及卡片落库

- `_run_full_plan_and_attach_groups` 保留选段、双语事实、图后说明、保护块、预算与条件复审。仅分区给 full_plan 与 plan_review 附加同一指令「同一逻辑卡分别成两张单语图。按较长一侧在 350px 的可读性判断容量，不累计两种文字。仅单语仍放不下时考虑拆卡。」保留原模板及后台覆盖。pacing 按逻辑卡计一次，中文预算与 35% 参考线不变。
- 分区正文 `cards` 只作逻辑卡。保留类型、用途、编号、summary=goal、ratio、ref_ids_json、版本。**copy_json 保留 full_plan 的成对事实草案**，无草案用 []，不存双语成图文案。`_build_card_locked_projection` 将其用于锁定和来源哈希，清空会丢约束。caption 字段无真实图注时留空。prompt=''、asset_id=NULL、state='pending' 为兼容占位，绝不据此判定分区就绪。两侧成稿状态只读 card_variants，提示词任务失败读 progress.cards。

### 逐卡提示词与重试（产品第 4 步，代码 Stage 3 / cards）

| 任务 | 模型和写入 |
|---|---|
| 封面或 paired 正文 | 沿用 `_generate_single_card_prompt`、card_prompt 及原写入规则。 |
| 分区正文 | 每张逻辑卡一次 `card_prompt_split`，产出共享蓝图和两份单语文案、提示词。禁止调用旧正文 card_prompt、旧 splitNeeded 拆卡或图片模型。 |

1. 将 M2 `prepare_split_prompts` 中的锁定投影、单卡调用校验、事务写入抽为共用函数。手动接口保持整批原子提交。**不要在并发 worker 内直接调用整批接口**，它按整篇 revision 比较并递增，容易使同批兄弟卡互相冲突。
2. `gen_card_worker` 按上表分流，使用当前任务 client、`load_split_prompt_instructions`、PREPARE_SPLIT_API_SCHEMA、`validate_prepare_split_result`、`build_stored_fact_manifest`。校验或调用异常必须送回 finished 事件并标记单卡失败，防止调度器等待。主调度线程在旧拆卡与 UPDATE cards.prompt **之前**处理分区结果并结束该分支。
3. 每卡短事务复核 job 有效、attemptSeq、组仍活跃、sourceHash、共享和两侧局部版本、人工候选冲突。原子写 `cards.fact_manifest_json` 与 zh/en 两行变体，复用 M2 的 `lines_to_variant_copy_items`、版本及 stale 规则。沿用现有逐卡写回节奏，不独立递增整篇 revision。两侧就绪才记 done，失败不写半套，其他成功卡保留。过期结果丢弃并给出可处理状态。
4. `retry_job` 的指定 card 和全部失败单元两条路径都重取共享及局部版本，不只刷新 expectedPlanVersion。统一回到同一调度分支。仅重试失败逻辑卡，已有有效蓝图时只补缺侧，保护已采用、手改和待采用结果。卡失败为 partial_failed，重试成功才 completed。刷新任务后客户端重新取稿，不能仅凭 revision 判断是否有新提示词。

## 3. 前端减法

- `frontend/src/views/WorkbenchView.vue` 删除预览版式选择器、switchReadingLayout 及专用状态。保留编辑器「中文 / 双语」可见性切换。新稿顶栏为「一键 AI 排版 → 生成中文图 (N) → 生成英文图 (N) → 推微信草稿」。使用 eligibleSplitZhCards / eligibleSplitEnCards，按本轨排除已采用、在途、待采用、缺提示词或版本不符。未配置模型给设置提示，N=0 不发请求。封面留原入口。
- 去掉常驻「准备中英分图提示词」。用同一份待修复卡数组驱动计数与请求，替换 `triggerPrepareSplitPrompts` 当前提交全部 bodyActiveCards 的行为。仅缺变体、缺有效提示词、共享蓝图过期时显示「修复分图提示词 (N)」。服务端复用有效性检查返回修复原因，不能只看前端 facts 非空。局部改图导致的资产 stale 走核对或重绘，不重做两轨。人工冲突卡单独提示，排版进行中禁止并发修复。
- `FigureGroupNodeView.vue`、`DrawDrawer.vue` 分区正文只露中文图、英文图，进度、失败、重试、预览定位均绑定卡和语言。排查 c.prompt、c.state 和默认 bilingual 回退。首页、恢复点、体检同步按两轨统计，特别是恢复点当前仅统计 cards.asset_id。历史 paired 显示轻量「历史逐段稿」，保留原编辑、单图抽屉、批量生图和送稿，不显示修复或补译要求。

## 4. 测试迁移与放行

按行为显式指定旧稿，禁止全局替换客户端默认值、删断言或让旧模型桩无条件返回成功。文件均在 `backend/tests/`。

| 测试 | 调整 |
|---|---|
| test_phase1_pipeline | 逐段 HTML、师徒、旧 ZIP、无语言转图用显式 paired。纯解析、鉴权保持。新测文本、Markdown 和 DOCX 省略版式均为分区。 |
| test_phase2_ai_pipeline | 依赖 card_prompt、拆卡上限、双语改单卡、单卡重试的旧样本指定 paired。新增默认分区模型桩和失败重试用例。 |
| test_phase3_wechat_push | `_setup_ready_article` 及独立装饰图样本显式 paired，保留单套图数、幂等、回读。新分区单独核两套图与一次落款。 |
| test_image_generation | 旧正文无语言生成、上传采用、漫画回退指定 paired。封面独立验证两类稿，不要求两张封面。 |
| test_admin_prompts | 覆盖生效的旧流水线样本显式 paired，保留所有 marker。另验分区正文仅命中新模板，封面仍命中原规则。 |
| test_bilingual_split_m1 / m2 | M1 默认 paired 断言改成显式旧稿断言，保留迁移、切换、恢复、缺译在逐段可通过、双语图不污染等兼容测试。M2 的 `_create_article_with_body_card` 按用例传版式，保留先建双语资产、改共享字段再切回的覆盖；纯分区用例直接省略版式。 |

同时排查 test_ai_layout_stability、test_image_pacing_v2、test_v3_pacing_and_review、test_v3_progress_and_concurrency 中直接 start_auto_layout 和旧模型桩，保留旧时序与复审断言。**建议修正 test_admin_prompts.py:245–254**。改为 `time.monotonic()` 最多 30 秒，维持 50ms 轮询，终态立即断言 completed；超时显式 `pytest.fail` 输出最后状态，再检查 marker。当前循环超时会直接落到后续断言。调整测试等待不改变生产超时，也不能据此断定抖动根因。

**Builder 最小顺序**：创建入口及旧样本显式化 → 抽取 M2 共用处理并接翻译、规划、逐卡和重试 → 简化顶栏、修复入口及状态统计。复用既有表、语言枚举和生图 API。

**Tester 放行条件**

- [ ] 用升级前库副本重复迁移，历史稿打开、编辑、预览、排版、生图、恢复及模拟推稿都通过，原资产未被迁移改写。新稿创建、重开、恢复原稿均为分区，无可见发布切换器。
- [ ] 默认新稿含表格、链接列表、复杂列表、截图、两张正文卡和封面。有效块指纹匹配，复杂块告警且仍能排版，未处理时不能送稿。正常无重试时正文两次 split 调用得到四份提示词，旧 card_prompt 仅一次封面，图片调用为零。
- [ ] 并发卡一张失败、单卡与整批失败重试、期间人工编辑和恢复、局部 stale、共享 stale 各自验证。成功卡不重做，旧请求不覆盖，修复入口按需消失。
- [ ] 双轨生图计数、候选采用、分区导出、体检及模拟草稿回读一致。桌面和手机键盘可达，无第三轨。运行后端全套 pytest、前端构建和现有交互检查，记录失败与既有基线。
