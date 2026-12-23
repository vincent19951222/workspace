# 方案 A 增量｜分图数值校验、任务反馈、单页双语编辑

按 P0 校验 → 任务反馈与工具栏 → 上下分区编辑依次交付。只影响分区图和 `zh_then_en` 界面，历史 `paired` 保持逐段编辑。正文仍存一份配对文档，发布格式和数据库结构不变。

## 1. P0：让不同语言表达同一数量，精度与量纲仍严格

《医院里最怕的一小时：时间「倒流」了》两张图收到模型 200 后分别在 claimEn 拒绝 November、three-minute。根因在 `backend/app/ai/split_spec.py:543–610,936–971`。当前先查原值子串，再在任意位置查单位。它既无法识别自然英文，也可能把不同位置的数字与单位拼成一次命中。`_check_fact_preservation_in_line` 已有 lang 参数，但没有传给下层。只改提示词或放大重试次数都不能解决。

### 模型填写口径

将以下约束写入 `backend/prompts/card_prompt_split.txt`，修订模板 `card_revise_split.txt` 复用表达规则，锁定的 blueprint 不得重写。排查后台同名 override 是否遮蔽新版文件。

> quantities 只记录确切数量，每项分开填 value 和 unit，值为字符串。日历月份「11 月」写 {"value":"11","unit":"月"}，英文写 November 或 Nov.。时长「三分钟」写 {"value":"三","unit":"分钟"}，英文可写 three minutes、three-minute 或 3 min。「三个月」是时长，单位填「个月」。几分钟、数小时等非确数只在双语主张及文案中保留模糊程度，不推算数字。保留 0.50、001、正负号、字段名和单位量级，不换算。英文主张、英文图中文字和英文绘图指令不含汉字。

### 程序校验

1. 实现共享 `match_quantities(quantities, text, lang)`，只在校验时生成等价候选，不改存储值、原文、指纹或旧蓝图。源引文保持逐字子串检查，按其实际来源传 zh/en。优先在引文中核对数量，若按原约定允许引用段内补充事实，仅在同一语言源段内匹配；禁止拼接中英段或跨句凑单位。再分别校验 claimZh、claimEn、每个 fact 对应 copyZh/En，以及 revise 返回的单语 copy。保留末行文字清单一致性与 `LANGUAGE_POLLUTION` 检查。
2. **只匹配绑定的数量短语。** 对单位候选先转义、最长优先，允许值与单位紧邻、空白或英文复合词连字符（含不换行连字符）。英文单词用字母边界，技术符号区分大小写，中文防止「三」命中「十三」、米命中毫米。数值按完整 token 读，区分正负号、小数点、前导零和句末标点，不能从编号、日期、范围或更长数值截出子串。每个命中区间只消费一次，按事实比较数量和量纲，两个数交换单位也要拒绝。不得让新增矛盾数量靠另一处正确值过关。
3. **受限等价表**如下。只在明确自然量词场景允许数词别名；ID、代码、端口、年份编号、无单位原始数字、小数及带前导零或符号的串严格逐字比对。英文词形大小写可忽略，不能对全部单位统一小写。

| 场景 | 中文接受 | 英文接受 |
|---|---|---|
| 日历月份 | 1 月至 12 月、对应中文月份 | January 至 December 及 Jan 至 Dec，含 Sept、可选句点；按同月索引比对 |
| 确切自然数量 | 一到十、两、对应 1–10 | one 至 ten 或同一整数；数词必须是完整词。超出表的阿拉伯数保留原串 |
| 时间单位 | 分钟、小时、秒、天、年、个月 | minute(s)/min(s)、hour(s)/hr(s)/h、second(s)/sec(s)/s、day(s)/d、year(s)/yr(s)、month(s) 逐组对应 |
| 技术量 | 毫秒、千米、米、像素、百分号及规范符号 | millisecond(s)/ms、kilometer(s)/km、meter(s)/m、pixel(s)/px、% 各自同组 |

4. 月份独立匹配完整月份词，不要求英文再带数字或汉字。避免「11 个月」「持续 11 月」等时长混入日历分支，歧义需依据来源上下文明确，不让孤立 November 匹配 11 months。避免把情态动词 may 当五月。保持既有安全的等价组，拆开 `UNIT_EQUIV_GROUPS` 中混列的 bps/Kbps/Mbps/Gbps 和 KB/KiB 等不同量级。未知单位精确匹配，不忽略单位。
5. 同步检查约第 1000 行 locked copyItems 交叉校验。已识别的数量按上述规则核对事实覆盖，剩余原始数字、技术标识继续严格校验，不能因 quantities 为空就跳过锁定内容。缺值、错单位或错数仍返回 `FACT_QUANTITY_DRIFT`，带 cardId、语言和 fieldPath。手动准备或修订接口仍返回 502，后台排版则该卡失败并可重试。勿更改表格和列表的原值保护规则。

## 2. 工具栏与提示词任务

- `frontend/src/views/WorkbenchView.vue` 在分区稿移除「中文｜双语」控件、对应快捷键、按段展开按钮和旧会话偏好的影响。以 `isLegacyPaired = article?.readingLayout === "paired"` 控制旧开关，加载前不显示。只在历史稿读写编辑视图偏好。将当前分散在页头及编辑工具栏的操作合并为 **一键 AI 排版 → 生成中文图 (N) → 生成英文图 (N) → 推微信草稿**，复用现有 eligibleSplit*、禁用条件及 openPreflight，不重复放送稿按钮。表格和列表补译移到英文块原位。
- `cardProgressState` 当前把 job.cards 的 pending 直接归为 generating。增加独立提示词状态。有效 cards 阶段 pending 未 startedAt 显示「等待写提示词」，已启动显示「写提示词中」。仅本轨 latestGeneration 为 queued/running 时显示「生图中」。suggest 正在修订显示「改图中」。导航和卡片共享判定，完成、失效、旧任务及重试不得残留徽标。
- **P2-2 建议同修。** `backend/app/jobs/pipeline.py:3093` 现在对 user_modified/source_changed 标 done，进度会误报已就绪。继续丢弃旧结果，短事务内重读活跃卡，复用 `inspect_card_split_prepare_plan`。已恢复为 removed，当前确实就绪为 done。共享字段已变且仍需准备时置 failed，提示「设计已变更，旧结果未采用，请按最新设计重试」，计入 partial_failed。仅局部人工修改且两轨仍就绪不报错；manual_conflict 保留人工结果，提示核对，不自动重试覆盖。沿用 retry_job 重新读取共享和两轨版本，单卡重试不重跑其他卡。新增的是提示词在途用例，与现有 M2 迟到生图测试分开。

## 3. 方式 A：左侧一条滚动轴，一份可保存文档

`frontend/src/editor/extensions.ts` 直接定义 bilingualPair、bilingualHeading，仓库没有 BilingualPairNodeView.vue。现有英文隐藏用 Decoration、filterTransaction 和选区保护。保留上半区原 `EditorContent` 作为唯一文档与历史记录持有者。下半区用 Vue 按稳定 ID 展示英文投影，点击任一段就在原位激活轻量富文本编辑器，修改通过事务写回主文档。禁止把英文 DOM 移出 ProseMirror、CSS 重排交错节点、复制整稿再双向同步。

### 页面与块映射

| 语义块 | 中文上半区 | English Version 分隔条下方 |
|---|---|---|
| 标题、章节、普通段、引用、师徒 | 现有标题框和中文子节点，分区专用标志强制隐藏英文，覆盖翻译中、展开、文风告警的例外；中文告警照常可见 | 移入现有 titleEnInput，章节用 id、段用 pairId 对应 enHeading/enParagraph，空译也有可聚焦输入位，保留引用和角色 |
| figureGroupSlot | 按组内顺序仅显示 zh 卡及中文图后说明 | 同一 groupId/cardId 仅显示 en 卡及英文图后说明。槽已替代的源段不重复展示 |
| 表格、列表 | 原中文结构，保留中文保护逻辑 | 按块 id 内联英文表头、单元格、逐项输入、AI 补译、确认及过期提示。保留列表 start、链接、代码和二维 enItems |
| 原图、代码、横线 | 中文原图上传及代码原件 | 英文截图、中立复用或步骤处置卡，严格沿用原图规则；代码同源只读，横线按顺序展示 |

- 从 `FigureGroupNodeView.vue` 抽取可复用的单语卡片，参数为 card 和明确的 zh/en。原 NodeView 挂中文实例，Vue 英文区挂英文实例，按轨读 variants、候选、修订状态、提示词与操作。复用 bus 和 `DrawDrawer.vue` 的 initialImageLanguage，检查打开、切卡、生成、上传、修订和采用全程携带目标语言。去掉默认 zh、按采用状态猜语言和自动切另一轨对当前操作的干扰。恢复原文仅中文可操作。
- 抽出 `ProtectedTableNodeView.vue` 英文面板、`OriginalImageNodeView.vue` 英文处置面板和 Workbench 的列表草案为普通 Vue 子组件，避免手造 NodeViewProps。数据从实时主文档读取，草案按 articleId、块 ID 和源指纹隔离，组件不因轮询重建。保留未确认草案并在切稿或结构修改前处理，不让晚到的 AI 翻译覆盖手输值。
- 中英文块提供带可访问名称的互跳按钮。按 `(articleId,语言,类型,稳定ID)` 注册元素，卡片用 cardId；更新 locateInEditor、locateInPreview 及预览回跳，避免重复 card-slot ID 或 querySelector 总命中中文。先切移动端编辑页，再 nextTick 滚到目标、高亮约 1.4 秒。尊重减少动画设置，键盘触发可定位焦点，不强行改选区或打开抽屉。

### 事务、撤销和输入法

1. 下半区由主编辑器 docChanged 驱动，不依赖延迟保存的 article.document。键值不含 revision、数组下标或 prompt 状态。聚焦段使用单块 ProseMirror 子视图，沿用主 schema 的英文子节点及 marks，无独立 History、无自动保存。只允许行内编辑和受控换行，Enter 跳下段，禁止跨段删除、粘贴造块。切换前提交当前输入。
2. 子视图每次内容事务按 ID 在**最新**主文档解析英文内容起点，核对节点类型和旧 Fragment。将局部 steps 按起点映射为一个主事务，限制范围在目标英文子节点内，保留 marks、链接、hardBreak 及兄弟节点。使用现有 allowHiddenEnMutation 仅放行已验证事务，不全局关闭守卫，不调用主编辑器 focus 或 scrollIntoView。映射失败保留草稿并提示冲突，禁止按旧 pos 写入。
3. 子视图保留本地选区；主文档回传相同内容时不重设。外部撤销或其他事务改变该段时按差异映射选区并禁止回声。Ctrl/Cmd+Z、重做及工具栏统一路由到主 History，跨段或跨语言编辑分隔撤销组。英文输入时格式命令发给活动子视图，结构命令禁用。composition 期间不拦截输入法确认键、不重建编辑器、不落中间态或执行跳转，compositionend 后提交并处理暂缓同步。
4. 拆段、加标题、转图、恢复和删除仅由中文侧触发。沿用 splitOrInsertBilingualPair 的原 ID 和原英文留在首段、新段新 ID 空英文，提示核对拆分结果。删除含译文的段落必须明确整对删除且可撤销，禁止跨隐藏段误删。转图和恢复先保存，再按服务端确认结果替换对应范围，复用现有恢复点，不能通过普通撤销单独复活已失效的服务器图组。

### 保存和 AI 并发的必要改动

- 保留 normalizeDocBeforeSave 推导 enReady 与 650ms 防抖。所有正文编辑共用串行保存队列，记录本地变更序号和请求所属稿件。请求期间再输入只能确认已发版本，不能误标全部 saved；用返回 revision 继续发最新内容。切稿、结构操作、启动 AI、抽屉写操作和体检先等两区输入及保存完成，失败保留本地内容并停止后续写入。
- 表格、列表确认改为按 ID 更新 attrs 的主事务，避免当前单独 PATCH 后 `applyArticleState(updated,true)` 全文重置。原图上传等专有 API 先清空待存队列，返回仅合并该节点属性与版本。修改源块后重验 enSourceHash，过期不能继续当作已核对。
- 现有 409 合并仅比较顶层 content 再替换整节点，会丢 attrs 或覆盖另一语种。按基线、本地、远端三方比较，按 ID 分开合并标题、zh/en 子节点及相关属性。仅单侧变化可自动合并。双改同一内容、源指纹冲突、节点移除或结构分歧时保留本地并提示处理，禁止盲重试。合并后的远端差异也要映射回主文档。
- 上下区、标题和组件统一受 showAgentOverlay 与实际布局锁约束。翻译和规划锁定，达到 layoutRevision 且安全应用布局后解锁，Stage 3 可以编辑。扩展现有 composing 检查至英文输入与块草稿。沿用 appliedLayoutByJob，一次性应用 AI 新结构；锁存后只合并卡、组和进度，不重设正文、标题或活动英文段。用稿件 ID、请求序号拒绝迟到轮询结果。

## 4. 最小施工与放行

**Builder** 先在 split_spec 和两份模板修复并补后端测试；再修 pipeline 的过期反馈、导航状态和顶栏。最后在 extensions 增加分区隐藏与安全事务桥，Workbench 整合英文区、保存和互跳，复用现有卡片、表格、原图面板及抽屉。保持发布序列化与历史 paired 路径不变。

**Tester**

- [ ] 使用实测文章两个最小事实，11 月 → November / Nov.、三分钟 → three-minute / three minutes / 3 min。覆盖 source、claim、copy、修订和模拟 200 模型响应。两张卡均写入两轨提示词，无图片调用。参数化覆盖 12 个月、常见时间单位、连字符、中文数词和英文单复数。
- [ ] 0.50→0.5、001→1、50→500、ms→s、km→m、3→4、11 月→December、三分钟→thirteen minutes、3 ms 和 4 s 互换单位必须失败。保留 `test_bilingual_split_m2.py` 原反例及 502 断言，不得只靠末行文案不一致触发错误。
- [ ] Stage 3 挂起时改共享字段，旧响应不落库、不误报完成，可按最新版本单卡重试。核对「写提示词中」到待制作、真实生图、待采用的状态顺序。
- [ ] 桌面及手机验证顺序、分隔、空译、互跳和两轨抽屉。连续切换上下段编辑，验证富文本、中文输入法、跨区撤销重做、拆段删除、转图恢复、英文表格列表和原图。保存后重开与预览逐项比对，检查键盘焦点和减少动画。
- [ ] 注入慢保存、409、AI 和图片轮询、切稿迟到响应，确保不丢字、不串稿、不抢焦点。跑后端相关测试、前端构建及交互回归，历史 paired 的切换与编辑保持原样。
