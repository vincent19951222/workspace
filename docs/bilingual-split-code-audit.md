# 「先中文、后英文」双语拆分排版 — 代码级影响摸底报告

> 审计基准：`E:\Projects\HIT公众号\workbench-zh-en-research`（分支 `research/bilingual-split-layout`，基于 `05ac019`）
> 只读比对：主工作区 `E:\Projects\HIT公众号\workbench` 未提交改动（7 个修改文件 + 1 个新增测试）
> 审计性质：只读代码摸底，未改动任何业务代码。

---

## 核心结论（Executive Summary）

1. **底层数据模型必须保持「中英成对（`bilingualPair` / `bilingualHeading`）」不变**，「先中文、后英文」应作为**渲染/输出投影层（`layout_mode="split"`）**落地。若拆改 Tiptap JSON 或编辑器为上下分区，将系统性破坏 `figureGroupSlot` 整段转图/原位恢复、`diff_service.py` 逐段对照、`parser.py` 导入配对，以及主工作区未提交的「段落级 `enNeedsReview` 跟踪与单段重译」机制。
2. **微信推稿管线已原生支持「同一张图在正文中出现两次」**：`push_service.py` 按解析后的本地 `Path` 去重压缩并只调用一次 `media/uploadimg`，再按逆序精准替换所有 `<img>` 标签为同一个 `mmbiz.qpic.cn` URL，且回读校验（`draft/get`）天然按总 `<img>` 标签数比对（与现有 `robot-heading.png` 多章节复用机制一致）。
3. **三个真实硬耦合 / 阻塞点必须在方案阶段拍板**：
   - **微信不支持文内锚点跳转（`#id`）**：微信服务端清洗器会剥离 `id` 与非 `http(s)://` 链接（项目渲染器本身也已过滤），不能依赖“点击跳到英文版”锚点，只能靠文首导读提示 + 文中强视觉分界横幅引导。
   - **`figureGroupSlot` 替换掉了中英双语原文且卡片成图内嵌双语**：若英文区直接省略配图卡，英文区会丢失被卡片替代的核心知识（叙事断层）；但 `figure_groups.source_nodes_json` 完整保存了原始 `enParagraph`，因此英文区天然具备**三种可选策略**：`duplicate`（复贴同一张双语图卡）、`zh_only_en_text`（英文区用原 `enParagraph` 文本回填，零额外生图成本且避免双倍长图）、`dual_cards`（中英分别生图，改动和成本最高）。
   - **列表（`bulletList`/`orderedList`）与表格（`protectedTable`）当前无双语结构**：Stage 1 流水线把它们标为 `protected: True` 不做翻译，若拆出独立英文区，中文表格和列表会原样裸露或缺失，需要明确兜底策略（POC 阶段透传原块，正式版按需扩展 Schema）。
4. **节奏检查（`pacing.py`）与配图占比阈值将受篇幅高度变化影响**：当前 `TEXT_RUN`（连续 ≥4 段且 ≥160 汉字）和 `35%` 替换率参考线是按「穿插双语块高度（约纯中文 2.2 倍）」调校的。纯中文上半篇文字高度缩半后，现有配图密度可能偏高；若英文下半篇采用纯文本回填，则会形成整段无图的长文字墙。
5. **最小可验证 POC 原型（仅渲染层 + 预览切换）改动极小**：仅需改动 **5 个文件（约 180~260 行）**，零数据库迁移、零 AI 链路改动、与主工作区未提交改动**零代码冲突**，约 **0.5 人日**即可在手机预览中实时切换对比「逐段双语」与「先中后英」。

---

## 一、渲染层与微信编辑器兼容性摸底

### 1.1 实际渲染链路（双渲染器结构）

工作台实际存在两处 `hit-style` 渲染代码，职责不同：

| 文件 | 入口函数与行号 | 消费输入 | 实际调用方 |
|---|---|---|---|
| `backend/app/renderer/hit_style_adapter.py` | `render_serialized_hit_style()` (L103–L474) | `SerializedArticle.render_blocks`（显式双语角色） | **工作台唯一主路径**：`/preview` (`main.py` L643)、`/preflight` (`main.py` L685)、`WeChatPushService.create_draft()` (`push_service.py` L349) |
| `backend/vendor/wechat_publish/layouts/hit_style.py` | `render()` (L214–L465) 及原子样式/组件函数 (L12–L209) | 纯 Markdown（经 `marked.min.js` 解析 + 正则启发式配对） | `hit_style_adapter.py` 复用其 `STYLES`、`english_paragraph()`、`note()`、`divider()`、`signature()`、`code_block()`、`layout_src()` |

### 1.2 当前逐节点渲染实现细节（`hit_style_adapter.py`）

- **二级标题 `h2` (L115–L178)**：左侧 `robot-heading.png`（28×24），右侧堆叠 `zh_html`（17.5px 白色加粗 `SANS`）+ `en_html`（12px `#C8C6D0` `EN_SANS`）。
- **三级标题 `h3` (L179–L183)**：直接拼接 `f"{zh_html} // {en_html}"`。
- **四级标题 `h4` (L184–L186)**：**当前缺陷**——只渲染 `block.zh_inline`，**完全丢弃了 `block.en_inline`**。
- **正文段落 `paragraph` (L86–L100)**：
  - `role == "zh"`：覆盖 `margin: "0 0 9px"`，通过紧凑下边距与紧随其后的英文卡片视觉绑定。
  - `role == "en"`：调用 `hs.english_paragraph(inner, in_quote)`（`hit_style.py` L147–L154），非引用态带灰底块 `backgroundColor: #F7F6F2`、`padding: 9px 12px`、`borderRadius: 6px`、`margin: 0 0 24px`、`fontSize: 15px`、`color: #4A4853`。
  - `role == "none"`：走默认 `STYLES["p"]`（`margin: 0 0 20px`）。
- **引用与师徒模块 `blockquote` / `elder` / `robot` (L191–L200)**：
  - 普通引用包裹 `<blockquote style="...">`，内部遍历 `sub_blocks`（中文段 + `compact=True` 无灰底英文段）。
  - 师徒模块调用 `hs.note(block.note_kind, sub_html, has_en, preview_mode)`（`hit_style.py` L169–L183）。**硬编码耦合点**：`hs.note()` 始终输出中文标题 `"老师傅手记"` / `"小机器人问"`，仅在 `bilingual=True` 时追加副标题 `"Field notes"` / `"The robot asks"`，不支持“纯英文标题”模式。
- **代码块 `code` (L202–L203)**：调用 `hs.code_block()`（`hit_style.py` L97–L124），逐行用 `<p>` 渲染以防微信折叠 `\n`。语言无关。
- **列表 `list` (L205–L278)** 与 **表格 `table` (L280–L320)**：单语言渲染，无 `zh`/`en` 分支。
- **图片 `image` (L322–L415)** 与 **占位 `placeholder` (L417–L458)**：
  - AI 卡片图（`block.card_id` 非空）：不渲染图下说明（因图片自身含双语文案）；`preview_mode=True` 时在 `<section>` 上挂载 `data-preview-card-id` 与 `data-preview-card-num`。
  - 原稿图（`originalImage`，`block.card_id` 为空）：按 `caption_zh` + `caption_en` 堆叠渲染图注。
- **分隔线 `hr` (L460–L461)**：调用 `hs.divider(preview_mode)`（含 `robot-45.png` 探头装饰）。
- **文末落款 `signature` (L463–L474 & `hit_style.py` L195–L209)**：使用 `hero-tea-welcome.png` + `"HIT 扫地僧"` + `SIGNATURES[signature_id]["zh"]` +（若 `has_bilingual`）`["en"]`。

### 1.3 改为「先中文，下半部分英文」在渲染层需要的改动点

1. **`hit_style.py` 新增/扩展辅助函数**：
   - `note(..., *, lang: Literal["both", "zh", "en"] = "both")`：在 `lang="zh"` 时仅输出 `"老师傅手记"`/`"小机器人问"`；在 `lang="en"` 时仅输出 `"Field notes"`/`"The robot asks"`（使用 `EN_SANS`）。
   - `english_split_paragraph(inner: str, compact: bool = False)`：英文独立成篇后，若继续沿用穿插模式的 `#F7F6F2` 灰底圆角框，整篇下半部分会变成一摞“注释卡片”，阅读节奏差；应改用白底清爽英文正文排版（如 `EN_SANS`、`15.5px`、`line-height: 1.72`、`margin: 0 0 18px`、`color: BODY/EN_TEXT`）。
   - `english_section_banner(title_en: str = "", preview: bool = False)`：中文与英文两半区之间的强视觉过渡横幅（复用 `LINE` / `INK` / `BRAND_RED` / `robot` 等现有视觉 token，内联样式且不含引号）。
2. **`hit_style_adapter.py` 拆分渲染流水**：
   - `render_serialized_hit_style()` 增加 `layout_mode: Literal["interleaved", "split"] = "interleaved"` 及图片策略参数 `split_images: Literal["duplicate", "zh_only_en_text", "zh_only"] = "duplicate"`。
   - **中文上半区**：
     - `h2` / `h3` / `h4` 仅渲染 `zh_inline`；
     - `paragraph(role="zh")` 恢复标准段距 `margin: 0 0 20px`（不再使用紧缩的 `9px`）；跳过 `role="en"`；
     - `blockquote` / `elder` / `robot` 仅保留中文 `sub_blocks`，`note(..., lang="zh")`；
     - `originalImage` 仅渲染 `caption_zh`；
     - `code` / `list` / `table` / `image(card)` / `placeholder` / `hr` 原位输出。
   - **中英分界横幅**：仅在 `serialized.has_bilingual` 为 True 时输出 `english_section_banner(serialized.title_en, preview_mode)`。
   - **英文下半区**（仅在 `serialized.has_bilingual` 为 True 时输出）：
     - `h2` / `h3` / `h4` 渲染 `en_inline`（若某标题未补译则回退 `zh_inline` 避免标题缺失，同步修复 `h4`）；
     - `paragraph(role="en")` 走 `english_split_paragraph()`；
     - `blockquote` / `elder` / `robot` 仅保留英文 `sub_blocks`，`note(..., lang="en")`；
     - `figureGroupSlot` 按 `split_images` 策略输出（复贴图卡 + `after_en`，或输出 `source_en_blocks` + `after_en`）；
     - `originalImage` 复贴图片并渲染 `caption_en`（空则回退 `caption_zh`）；
     - `code` 原位复贴；`list` / `table` 暂按原样透传（待后续决策是否支持翻译）。
   - **文末落款**：整篇末尾只输出一次双语 `signature()`（不在中文区末尾重复贴落款，避免读者误以为文章已结束）。

### 1.4 微信编辑器兼容性评估

| 特性 | 微信实际行为 | 代码证据与应对建议 |
|---|---|---|
| **文内锚点跳转 `<a href="#en">` + `id="en"`** | **被微信过滤/失效**。微信公众号服务端清洗器会剥离 `id` 属性以及非 `http(s)://` 协议的 `href`（包括 `#anchor`）。 | `hit_style.py` L414–L416 与 `hit_style_adapter.py` L77–L79 自身已拦截非 `https?://` 链接。**不可设计锚点跳转按钮**，应改用文首轻量双语导读条（提示“文末附完整英文版 / Full English version below”）+ 文中强视觉分界横幅。 |
| **双份 `<img>`（中英文区各贴同一张图）** | **原生兼容**。多个 `<img>` 指向同一 `mmbiz.qpic.cn` URL 完全合法，且客户端按 URL 复用缓存，不产生双倍流量。 | 现有 `robot-heading.png`（每个 `h2` 一次）、`elder-45.png`、`robot-45.png` 已在单篇内多次重复出现并通过微信草稿回读校验。 |
| **内联 CSS 与引号限制** | `style="..."` 属性内若出现单引号或双引号，微信服务端会**清空整条 `style` 属性**。 | `hit_style.py` L28–L29 明确警示；所有新增横幅/英文段落样式必须复用 `_el()` 且 `fontFamily` 严禁含引号。 |
| **HTML 1 MB 上限** | 微信 `draft/add` 限制正文 HTML `< 1,000,000` 字节（`push_service.py` L41）。 | 拆分后仅多出重复标签与英文样式外壳（不含图片字节），常规文章约从 35~60 KB 增至 50~85 KB，远低于 1 MB；仅超长代码/大表文章需关注 `preflight` 体积提示。 |

---

## 二、文档 Schema、序列化与导入链路摸底

### 2.1 唯一可写文档 Schema（Tiptap JSON）与图片绑定关系

核查 `backend/app/serializer/document.py`（L34–L599）、`backend/app/importers/parser.py`（L1–L1158）及 `backend/app/db.py`（L61–L99）：

- **顶层节点类型**：`bilingualHeading`、`bilingualPair`、`protectedCodeBlock`、`bulletList`、`orderedList`、`protectedTable`、`originalImage`、`figureGroupSlot`、`horizontalRule`（根节点附带 `signatureId`，`article_service.py` L982–L987 负责在保存时保留）。
- **独立封面（`articles.cover_card_id` → `cards.is_cover=1`）**：完全独立于 `doc.content`，`document.py` L232–L251 仅将其纳入 `unresolved` 检查和导出包，不生成正文 `RenderBlock`。拆分排版对封面主链路无影响。
- **原稿图片（`originalImage`）**：直接在 `attrs` 上保存 `id`, `src`, `alt`, `captionZh`, `captionEn`, `assetId`, `missing`。拆分输出时可直接按语言选用 `captionZh` / `captionEn`。
- **配图槽位（`figureGroupSlot` → `figure_groups` → `cards` → `assets`）**：
  - `figureGroupSlot` 是替换掉连续若干个 `bilingualPair` 的**原子节点**（`attrs: {id, groupId}`）。
  - `figure_groups` 表（`db.py` L61–L73）保存：
    - `source_pair_ids_json`：被替换的段落 ID 列表；
    - `source_nodes_json`：**完整保存被替换前的原始 `bilingualPair` JSON 数组（含 `zhParagraph` 和 `enParagraph`）**，供「恢复原文」和未采用时导出回退（`document.py` L542–L545）；
    - `after_zh` / `after_en`：图后紧跟的双语承接说明（`document.py` L467–L499，以 `role="zh"` / `role="en"` 段落输出）；
    - `card_ids_json`：有序关联 1~N 张卡片。
  - `cards` 表（`db.py` L77–L99）保存 `card_type`、`visual_mode`（`inline` | `standalone`）、`caption_zh`/`caption_en`、`copy_json`、`ratio`、`prompt`、`asset_id`、`state`。
- **`originPairId`（`parser.py` L514、`pipeline.py` L1443、`diff_service.py` L68–L73）**：仅用于在“长段拆分为多短段”后追溯首次导入原稿段落以生成 Diff 对照，**不参与序列化与渲染**，与拆分排版无耦合冲突。

### 2.2 拆分输出时的 5 个核心耦合点

1. **【高】`figureGroupSlot` 既替代中文也替代英文**：
   - 因为 `figure_groups.source_nodes_json` 已完整存档原始双语节点，在 `document.py:serialize_article()` 中只需把 `source_nodes` 里的 `enParagraph` 一并附到 `RenderBlock`（例如新增 `fallback_en_blocks` 字段），渲染层即可零成本支持「英文区复贴图卡 (`duplicate`)」与「英文区回退纯英文原段 (`zh_only_en_text`)」两种策略切换对比！
   - 特别注意 `after_zh` / `after_en`（`document.py` L467–L499）：在 `zh_only_en_text` 模式下，如果英文区已经还原了 `source_nodes` 的完整英文原段，**不应再叠加 `after_en`**（因为 `after_en` 是从 `source_nodes` 中摘出来的必要细节，叠加会导致语义重复）；而在 `duplicate` 模式下，`after_zh` 归中文区、`after_en` 归英文区，逻辑完全自洽。
2. **【高】单语段落（`role="none"`）的语言归属丢失**：
   - 在 `document.py:emit_pair_node()`（L300–L310）中，只要 `en_ready=False` 或 `zh_md` 为空，节点会被标为 `role="none"`。若拆分上下半篇，无法仅凭 `role=="none"` 判断它属于中文段还是纯英文段（如未配中文的引语）。
   - **解法**：在 `RenderBlock` 上增加显式字段 `lang_hint: Literal["zh", "en", "both", "neutral"] = "neutral"`（由 `zh_md` / `en_md` 直接判定，无需正则猜测）。
3. **【高】`bulletList` / `orderedList` / `protectedTable` 无双语子节点**：
   - `document.py` L347–L402 与 `parser.py` L876–L897、L165–L198 中，列表项和表格单元格均为单语字符串/行内节点；且 `pipeline.py:_build_chunks()`（L402–L411）将它们统一标记为 `protected: True`，Stage 1 翻译阶段跳过不译。
   - **影响**：拆成“先中后英”后，英文区要么重复展示中文表格/列表（违和），要么省略（丢失信息）。POC 阶段可先在英文区原样保留并加注提示；若要正式上线，需评估是否为 `protectedTable` / `bulletList` / `orderedList` 增加可选译文存储或仅在文中穿插表格。
4. **【中】`SerializedArticle` 缺少结构化 `title_zh` / `title_en`**：
   - 目前仅拼进 `clean_parts[0] = f"# {title_zh} · {title_en}"`（`document.py` L221），渲染器拿不到 `title_en` 来渲染下半篇英文主标题。建议在 `SerializedArticle` 增加 `title_zh: str`、`title_en: str`。
5. **【中】导出 `clean_md` 与 `parser.py` 反向导入的契约耦合**：
   - `parser.py`（L860–L873、L920–L933、L1111–L1124）只识别“中文段紧跟英文伴随段”与 `## zh // en`。
   - **建议**：`work_draft_markdown` 与默认 `clean_markdown` 保持穿插格式以确保可逆导入；若需要拆分 Markdown 导出，单独作为可选导出模式。

---

## 三、AI 配图规划、节奏检查与 Prompt 耦合摸底

核查 `backend/app/ai/pacing.py`、`backend/app/ai/validators.py`、`backend/app/jobs/pipeline.py`、`backend/prompts/{full_plan,plan_review,section_refine,card_prompt}.txt` 及 `card_rules/*.txt`：

### 3.1 当前节奏算法（`pacing.py`）的隐含假设

- **常量定义（`pacing.py` L18–L22）**：
  - `TEXT_RUN_MIN_PARAGRAPHS = 4` 且 `TEXT_RUN_MIN_CJK = 160` → 触发 `TEXT_RUN` 条件复审；
  - `IMAGE_RUN_MIN_CARDS = 3` → 触发 `IMAGE_RUN` 条件复审；
  - `IMAGE_PAIR_MIN_CARDS = 2`（跨 ≥2 个图组无过渡正文）→ 触发 `IMAGE_PAIR` 只读提示；
  - `LOW_RATIO_THRESHOLD = 0.35`（来自 `validators.py` L22 `DEFAULT_RATIO_WARN_THRESHOLD`）→ 无 `ratioReason` 时触发 `LOW_RATIO` 复审。
- **计算方式（`inspect_pacing` L105–L296、`inspect_live_pacing` L299–L492）**：
  - 严格按 `doc.content` 顺序扫描，**1 个 `bilingualPair` 计为 1 段，仅统计中文汉字数 `_count_cjk`**，完全不计英文词数和行数；
  - `bilingualHeading` 和 `horizontalRule` 不切断连续文字或连续图组；
  - 有效双语 `after`（`after_zh` 与 `after_en` 同时非空）会中断 `IMAGE_RUN`（L226–L228、L420–L421）。

### 3.2 拆分「先中后英」后的篇幅与节奏变化分析

| 维度 | 当前穿插双语 | 拆分为「先中后英」后的实际阅读变化 | 对 `pacing.py` / `validators.py` 的影响 |
|---|---|---|---|
| **单段视觉高度** | 1 个 `bilingualPair` = 中文段 + 灰底英文卡（约纯中文高度的 **2.1~2.4 倍**） | 中文区无英文卡，纯文字视觉高度**缩短约 50%** | 现有 `TEXT_RUN`（4 段 / 160 字）在中文区可能仅占 0.4 屏，**过于敏感**；而 `35%` 替换占比 + `minBodyCards`（`validators.py` L69–L97）可能使中文区显得**图片过密、文字过碎**。 |
| **相邻图组过渡正文** | 1 段保留双语段 ≈ 6~10 行，足够隔开上下两张大图 | 中文区 1 段保留正文仅 2~4 行（或 1 句 `after_zh`），两张竖图（2:3 或 1024×2320）之间视觉缓冲减半 | `IMAGE_PAIR` / `IMAGE_RUN` 体感更明显；`full_plan.txt` 可能需要更倾向 `3:2` 横图或增大图间保留段数。 |
| **英文下半篇纯文字连续长度** | 穿插在中文与配图之间，天然被配图打断 | **策略 A（复贴双语图）**：节奏与中文区对称（英文同义通常比中文多 10~20% 行数，图文比反而更舒适）。<br>**策略 B（英文区不贴图，回退原英文段）**：整篇英文区变成 **15~40 段连续无图纯英文长文墙**！ | 若采用策略 B，`pacing.py` 当前只扫描 `doc_content` 一次、完全感知不到英文区无图长墙。 |
| **`inline` vs `standalone` 表达模式** | `card_prompt.txt` L4：`inline` 依赖 `prevParagraph`/`nextParagraph`（中英均传入，`pipeline.py` L103–L135） | 策略 A 下，中文区前后有中文邻段、英文区前后有英文邻段，`inline` 协同假设在**两半区都依然成立**；策略 B 下中文区成立、英文区为完整文字也成立；**唯独「只放中文区且英文区不回填文字」会导致英文区断层（不可取）**。 | POC 阶段 `card_prompt.txt`、`card_rules/*.txt`、`validators.py` **无需任何改动**；仅当未来决定“中文区纯中文图 + 英文区纯英文图”时才需重写全部卡片 Prompt 与生图管线（生图成本 ×2）。 |

---

## 四、微信推稿与图片资产去重链路摸底

核查 `backend/app/wechat/push_service.py`、`backend/app/assets_service.py`、`backend/vendor/wechat_publish/article_images.py`、`backend/app/article_service.py:evaluate_preflight()` 及 `backend/app/main.py:api_preflight_article()`：

### 4.1 同一张图在中英文区出现两次时的精确执行流

1. **图片标签采集（`push_service.py` L361–L365，`article_images.py` L36–L50）**：
   - `ImageTags(pub_html).images` 遍历 HTML 收集每一次 `<img ...>` 出现的 `(start, end, attrs)`。
   - 若卡片图 `ast_xxx_orig.png` 在中文区和英文区各出现 1 次，`local_tags` 记录 **2 条 `(img_tag, resolved_path)`**，两者 `Path` 完全相同。
2. **去重压缩与上传（`push_service.py` L414–L429）**：
   - `for path in dict.fromkeys(p for _, p in local_tags):` —— **按 `Path` 精确去重！**
   - 每张唯一本地图只执行 1 次 `prepare_image(path, BODY_IMAGE_LIMIT)` 和 1 次 `api.upload_body_image(data)`，得到 1 个 `mmbiz.qpic.cn` URL 存入 `image_urls[path]`。
   - *(注：`assets_service.py` L98 虽在入库时计算并保存了 `assets.sha256`，但去重上传实际走的是 `push_service.py` 的 `Path` 去重，而非跨资产的 `sha256` 去重。同一卡片/原图复用场景下 `Path` 本身相同，已天然 100% 去重。)*
3. **逆序原地替换（`push_service.py` L432–L433）**：
   - `for img_tag, path in reversed(local_tags):` 按从后往前的偏移量替换，中英文两处 `<img>` 都会被安全替换为同一个 `mmbiz.qpic.cn` URL，不会产生偏移错位。
4. **草稿回读校验（`push_service.py` L436、L133–L156）**：
   - `expected_image_count = len(ImageTags(content_html).images)` 统计最终 HTML 中的总 `<img>` 次数；
   - `_verify_readback()` 调用 `draft/get`，校验 `len(saved_images) == expected_image_count` 且全部为微信域名。
   - **风险提示**：需在实际微信草稿箱做一次真机推稿烟测，确认微信服务端不会对“连续或远距离重复相同 `mmbiz.qpic.cn` URL 的大图”做任何去重/改写（按现有 `robot-heading.png` 多处复用的经验，微信不会删除重复 URL 的 `<img>`，但真机验证仍应列为正式上线前必做项）。
5. **Preflight 预检一致性耦合点（`main.py` L662–L699 & `article_service.py` L214–L242）**：
   - `evaluate_preflight()` 基于 `serialize_article(..., mode="preview")` 检查未决卡片/封面/原图，与渲染层是否重复贴图无关，不会误报重复问题。
   - 但 `api_preflight_article()`（L685）和 `push_service.create_draft()`（L349）各自调用了一次 `render_serialized_hit_style(pub_ser, preview_mode=False)` 来计算 `htmlBytes` 与生成推送正文。**一旦正式支持 `layout_mode`，两处必须传入完全一致的 `layout_mode`（持久化在文章级或随请求传递）**，否则预检体积与实际推稿内容会不一致。

---

## 五、前端编辑/预览机制与主工作区未提交改动摸底

### 5.1 当前前端视图切换与预览实现

- **组件分布**：无独立 `PreviewPane.vue`，手机预览区直接位于 `frontend/src/views/WorkbenchView.vue` 的 `<section class="pane-right">`（L2803–L2860）。
- **编辑区「中文 / 双语」切换**：
  - 入口：`WorkbenchView.vue` L2196–L2222（`switchEditorViewMode` L224–L254），状态按 `sessionStorage["hitWorkbenchViewMode:${articleId}"]` 存储，**明确注释仅影响编辑区，不影响手机预览与发布**。
  - 实现：`frontend/src/editor/extensions.ts` 中的 `createBilingualViewExtension`（L691–L983），通过 ProseMirror `Decoration.node`（`.is-hidden-en`、`contenteditable="false"`）、单段 `EN` 展开按钮 `Decoration.widget` 以及 `filterTransaction` / `handleKeyDown` / `transformCopied` 拦截来保护隐藏译文。
- **预览区渲染与双向定位**：
  - 数据来源：`WorkbenchView.vue:refreshPreview()`（L1275–L1297）调用 `api.getPreview(boundId)`（`frontend/src/api/client.ts` L88），将后端返回的 `previewData.html` 经 `v-html` 注入 `.phone-article-body`（L2847）。
  - 文章抬头（`.phone-article-header`，L2834–L2846）：`<h1>{{ titleInput }}</h1>`、`<p v-if="titleEnInput" class="en-sub">{{ titleEnInput }}</p>` 与可点击编辑的 `author` 署名由 Vue 模板直接渲染在 `previewData.html` 之上（模拟微信公众号原生文章头）。
  - 双向定位：
    - 预览 → 编辑器（`onPreviewClick` L1727–L1732）：读取 `[data-preview-card-id]` → `locateInEditor(cid)`。若拆分预览在上下半区各贴了同一张图卡，点击任意一处都能精准跳回左侧同一个 `#card-slot-${cid}`。
    - 编辑器 → 预览（`locateInPreview` L1697–L1702）：`document.querySelector('[data-preview-card-id="${cardId}"]')`，默认滚动到首个命中节点（即中文区位置），行为自然；无需破坏性改动。

### 5.2 主工作区未提交改动核查（只读 `git -C E:\Projects\HIT公众号\workbench diff`）

主工作区当前有 7 个已修改文件（+301 / -26）+ 1 个新增测试文件 `backend/tests/test_paragraph_translation.py`，核心功能为**「修改中文后的段落级英文待核对跟踪与单段 AI 重译」**：

| 文件 | 关键改动摘要 | 与「先中后英」方案的兼容性 |
|---|---|---|
| `backend/app/models.py` (+4) | 新增 `TranslateParagraphRequest(zh)` | 无冲突 |
| `backend/app/main.py` (+24) | 新增 `POST /api/articles/{article_id}/translate-paragraph`（L461–L480） | 无冲突（POC 仅改 L626 `/preview` 查询参数） |
| `frontend/src/api/client.ts` (+1) | 新增 `api.translateParagraph` | 无冲突 |
| `frontend/src/editor/extensions.ts` (+192/-20) | 1. `BilingualHeading`/`BilingualPair` 增加 `enNeedsReview` 属性；<br>2. 新增 `createTranslationReview()` 插件：修改中文文本自动标 `enNeedsReview=true`；<br>3. 改进双语/中文模式清空空块的 Backspace/Delete 行为 | **强契合「编辑器保持成对、渲染层拆分」架构**；若拆改编辑器结构则会直接破坏此功能 |
| `frontend/src/views/WorkbenchView.vue` (+95/-5) | 1. 默认 `editorViewMode` 从 `"zh"` 改为 `"bilingual"`；<br>2. 在 `.editor-scroll` 上方新增 `.translation-tools` 工具条（显示待核对数、`更新本段英文`、`英文已核对`、`删除整段（中英文）`） | **零冲突**（POC 切换控件放在 `.pane-right .pane-bar`，不碰 `.pane-left` 与 `.translation-tools`） |
| `frontend/src/components/PreflightModal.vue` (+5) | 统计 `enNeedsReview` 数量并给出非阻断提示 | 无冲突 |

---

## 六、最小可验证 POC 原型落地评估（仅方案评估，暂未修改代码）

若 Lead 拍板先在 `workbench-zh-en-research` 分支落地一个**无破坏性对比预览 POC**（支持在手机预览右上角一键切换「逐段双语 / 先中后英」，并对比「复贴图卡」vs「英文区文本回填」），精确改动范围如下：

### 6.1 预计改动文件清单（5 个文件，约 180~260 行）

| 序号 | 文件路径 | 改动内容 | 预计改动量 |
|---|---|---|---|
| 1 | `backend/app/serializer/document.py` | ① `SerializedArticle` 增加 `title_zh` / `title_en`；<br>② `RenderBlock` 增加 `lang_hint` (`zh`/`en`/`both`/`neutral`) 及 `group_en_fallback_blocks`（从 `figure_groups.source_nodes` 提取对应 `enParagraph` 块，用于对比策略 B）；<br>③ 在 `emit_pair_node` 与 `figureGroupSlot` 处填充上述元数据（不改变现有 `clean_markdown` 与 `render_blocks` 默认输出）。 | ~45 行 |
| 2 | `backend/vendor/wechat_publish/layouts/hit_style.py` | ① `note()` 增加可选 `lang="both"\|"zh"\|"en"` 参数（保持默认 `"both"` 向后兼容）；<br>② 新增 `english_split_paragraph()`（白底长文英文排版样式）；<br>③ 新增 `english_section_banner(title_en, preview)`（中英分界横幅，严格微信安全内联 CSS）。 | ~40 行 |
| 3 | `backend/app/renderer/hit_style_adapter.py` | ① `render_serialized_hit_style()` 增加 `layout_mode="interleaved"\|"split"` 与 `split_images="duplicate"\|"zh_only_en_text"\|"zh_only"`；<br>② `interleaved` 分支保持字节级完全不变；<br>③ `split` 分支按中文区 → 英文分界横幅 → 英文区 → 单份双语落款组装，并修复 `h4` 英文渲染。 | ~110 行 |
| 4 | `backend/app/main.py` | `GET /api/articles/{article_id}/preview` 新增可选查询参数 `layout_mode`（默认 `"interleaved"`）与 `split_images`（默认 `"duplicate"`），透传至 `render_serialized_hit_style()` 并在响应 JSON 回传。 | ~15 行 |
| 5 | `frontend/src/api/client.ts` & `frontend/src/views/WorkbenchView.vue` | ① `api.getPreview(id, opts)` 支持传 `layoutMode` / `splitImages`；<br>② 在 `.pane-right .pane-bar` 增加预览排版模式切换器（「逐段双语」/「先中后英」，切到拆分态时可切「英文复贴图 / 英文纯文」对比）；<br>③ 拆分态下手机头部 `.en-sub` 可显示为轻量导读或隐藏（因英文主标题已在下半篇横幅展示）。 | ~45 行 |
| （测试） | `backend/tests/test_bilingual_split_preview.py`（新增） | 覆盖 `interleaved` 回归无变化、`split`（`duplicate` / `zh_only_en_text`）标题/正文/引用/师徒模块/图卡/`after`/原稿图/单语段落/落款行为，以及微信 CSS 无引号合规断言。 | ~120 行 |

### 6.2 工作量与风险评估

- **工作量**：**0.5 人日**（后端序列化+渲染+API 约 2 小时，前端预览切换约 1 小时，单测+真稿视觉验收约 1 小时）。
- **低风险项**：
  - 默认 `layout_mode="interleaved"`，对现有所有测试、推稿与导出 100% 零回归；
  - 无数据库 Schema 变更，无需数据迁移；
  - 与主工作区未提交的段落翻译改动零冲突，后续合入成本极低。
- **需在 POC 评审阶段同步决策的中长期问题（若后续转正式发布能力）**：
  1. **文章级持久化位置**：`layout_mode`（及 `split_images`）是存于 `articles` 表新增列，还是存于 `document_json` 根节点（类似 `signatureId`），并同步接入 `/preflight`、`WeChatPushService.create_draft()` 和 `/export`？
  2. **英文区图片最终选型**：`duplicate`（图文节奏对称、零断层，但长图滑屏长度增加） vs `zh_only_en_text`（滑屏紧凑、零重复图，但英文区变成纯文本长墙） vs 未来演进到纯中文卡（需改 `card_prompt.txt`）。
  3. **表格与列表双语化**：若正式启用「先中后英」，是否要放开 `pipeline.py:_build_chunks` 对 `bulletList`/`orderedList`/`protectedTable` 的 `protected` 锁定并扩展 Tiptap Schema 支持双语表格/列表？
  4. **中文区节奏阈值重标定**：若拆分成为默认发布形态，是否同步调整 `pacing.py` 的 `TEXT_RUN_MIN_PARAGRAPHS`/`TEXT_RUN_MIN_CJK` 与 `validators.py` 的配图预算分档？
  5. **真机微信草稿箱烟测**：正式接通推稿前，需用真实草稿验证双份 `<img>` URL 的 `draft/add` + `draft/get` 回读与微信客户端渲染效果。
