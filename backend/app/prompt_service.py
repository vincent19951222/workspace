"""AI 提示词目录、SQLite 覆盖存储与版本历史服务。

默认基线始终保留在 workbench/backend/prompts/*.txt；
管理员在线保存的自定义版本存入 SQLite `prompt_overrides`，
变更流水记录在 `prompt_history`，支持一键恢复系统默认与任意历史版本回滚。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException, status

from .db import Database, utc_now

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
MAX_PROMPT_HISTORY = 30
MAX_PROMPT_LENGTH = 20000


@dataclass(frozen=True)
class PromptSpec:
    key: str
    file_path: str
    group: str  # "stage" | "card_rule"
    stage_order: int
    stage_badge: str
    title: str
    description: str
    compose_info: str
    card_type: str | None
    input_contract: tuple[dict[str, str], ...]
    output_contract: tuple[dict[str, str], ...]
    guardrail_tips: tuple[str, ...]


PROMPT_SPECS: tuple[PromptSpec, ...] = (
    PromptSpec(
        key="system",
        file_path="system.txt",
        group="stage",
        stage_order=0,
        stage_badge="全局基座",
        title="通用系统指令",
        description="所有 AI 调用（整理、纠错、规划、生图提示词、单卡改稿）都会自动拼在最前面，定义 HIT 扫地僧编辑人设、文风禁令与防注入底线。",
        compose_info="每次调用均作为 instructions 第一段自动前置",
        card_type=None,
        input_contract=(
            {"name": "payload", "desc": "各阶段以独立 JSON 用户消息传入的结构化输入数据"},
        ),
        output_contract=(
            {"name": "严格 JSON 对象", "type": "object", "desc": "禁止输出 Markdown 代码围栏或额外解释文字"},
        ),
        guardrail_tips=(
            "修改此处会同时影响全部 5 个 AI 步骤。",
            "建议保留「仅返回阶段要求的 JSON 对象，无围栏，无解释」约束，避免中转网关降级 json_object 时输出废话。",
        ),
    ),
    PromptSpec(
        key="section_refine",
        file_path="section_refine.txt",
        group="stage",
        stage_order=1,
        stage_badge="步骤 1",
        title="章节最小整理与中英补译",
        description="作者定稿按最小改动原则处理：仅修明显错字、标点与确有必要时的句界断段，保留既有译文、标题层级、语气与顺序，补齐缺失英文。",
        compose_info="system + section_refine",
        card_type=None,
        input_contract=(
            {"name": "chunkId", "desc": "当前分批编号"},
            {"name": "isFirstChunk", "desc": "是否为首批（仅首批在缺标题/缺英译时补充文章标题）"},
            {"name": "blocks", "desc": "当前批次块列表，每项含 id、kind、zh、en、cjk、protected、maxSplits"},
            {"name": "outline", "desc": "只读全文小标题大纲"},
            {"name": "prevContext / nextContext", "desc": "只读相邻段落摘要（不得重复输出）"},
        ),
        output_contract=(
            {"name": "titleZh / titleEn", "type": "string", "desc": "仅首批提供缺失的文章中英标题，后续批次返回空串"},
            {"name": "blocks[]", "type": "array", "desc": "按序覆盖全部输入 ID；每项含 sourceIds(单元素数组)、kind（正文可选 elder 或 robot）、zh、en、translated"},
            {"name": "warnings[]", "type": "string[]", "desc": "发现术语矛盾或中英偏差时记录疑点"},
        ),
        guardrail_tips=(
            "默认一段进一段出；cjk > 75 只是检查机会，禁止机械切段或借润色改写作者原意。",
            "后端强制校验：每块 sourceIds 只能含 1 个原块 ID（禁止合并不同段落），必须按原顺序覆盖全部输入 ID。",
            "仅允许在可靠对齐英文的前提下于句界拆分 paragraph / blockquote（上限由 maxSplits 传入，区间 4～12 段），heading 与 protected 块严禁拆分或改写。",
        ),
    ),
    PromptSpec(
        key="prose_fix",
        file_path="prose_fix.txt",
        group="stage",
        stage_order=2,
        stage_badge="步骤 1.5",
        title="中文文风硬违规局部修正",
        description="步骤 1 完成后自动运行 check_prose.py；仅当检测到 AI 新引入了正文双引号、破折号、提示性冒号等硬违规时，触发一次最小局部修复，严禁重写作者原文。",
        compose_info="system + prose_fix",
        card_type=None,
        input_contract=(
            {"name": "items[]", "desc": "存在新增硬违规的段落列表，含 id、zh、en、violations"},
        ),
        output_contract=(
            {"name": "items[]", "type": "array", "desc": "逐条返回修复后的 {id, zh, en}，id 必须与输入一致"},
            {"name": "warnings[]", "type": "string[]", "desc": "无法自动改写时的提示"},
        ),
        guardrail_tips=(
            "单次局部修复最多执行 1 轮，禁止借文风修复改写作者定稿；仍不通过时保留内容供作者人工处理。",
            "务必保留行内反引号代码与 HIT 专业术语，中文引用统一使用「」。",
        ),
    ),
    PromptSpec(
        key="full_plan",
        file_path="full_plan.txt",
        group="stage",
        stage_order=3,
        stage_badge="步骤 2",
        title="全文内容分析与图文规划",
        description="全部批次就绪后执行：统筹章节转折、分隔线、图文节奏与预算，决定哪些连续正文段落转为配图组、每张卡的图型、表达模式（inline/standalone）、职责与双语草案，并规划独立封面与落款。",
        compose_info="system + full_plan",
        card_type=None,
        input_contract=(
            {"name": "outline / paragraphs[]", "desc": "全文大纲及按序排列的双语段落组（id、zh、en、cjk）"},
            {"name": "structure[]", "desc": "按原文排列的节点 ID、类型及已有标题和师徒内容"},
            {"name": "signatureOptions", "desc": "公众号固定中英双语落款候选，按文章主旨和语气选择"},
            {"name": "budget", "desc": "按篇幅分档的最少正文配图数、建议张数与 35% 编辑参考提醒线（不设 50% 上限；低于最少张数需在 ratioReason 说明理由）"},
            {"name": "protectedIds[]", "desc": "代码/表格/原图等禁止选中替换的节点 ID"},
            {"name": "availableRoles[]", "desc": "白名单内可用的 IP 角色 ID（如 elder、robot）"},
        ),
        output_contract=(
            {"name": "articleType / headingReason", "type": "string", "desc": "文章类型及中长稿不分节的原因"},
            {"name": "headings[]", "type": "array", "desc": "确有知识转折且缺标题时新增的双语章节标题（beforeId、zh、en）"},
            {"name": "dividerBeforeIds[]", "type": "string[]", "desc": "在指定段落前插入分隔线"},
            {"name": "signatureId", "type": "string", "desc": "选中的落款键名"},
            {"name": "cover", "type": "object", "desc": "独立封面计划：{type:'cover', goal, roles, copy}"},
            {"name": "groups[]", "type": "array", "desc": "每组含连续不重叠 sourceIds、可见双语说明 after([zh, en]) 与 cards[]"},
            {"name": "groups[].cards[]", "type": "array", "desc": "每张卡含 type(6选1)、mode(inline|standalone)、name、goal、roles、copy 草案([[zh, en], ...])"},
            {"name": "ratioReason / warnings[]", "type": "string / string[]", "desc": "少图或低占比选段说明与规划提醒"},
        ),
        guardrail_tips=(
            "不按篇幅硬凑章节数；新增标题和分隔线只可定位到引子后的普通正文，不能紧接已有标题或分隔线。满 600 字全文无标题需用 headingReason 说明。",
            "后端强制校验：sourceIds 必须连续、无重叠、不跨越标题或受保护块；有可转图正文时不能规划 0 张图，低于篇幅下限时需填 ratioReason；35%～50% 仅作编辑参考不设 50% 上限。",
            "每张正文卡必须给出 mode（inline 或 standalone），可选图型固定为 comic、info、compare、flow、checklist、scene；roles 只能从 availableRoles 中选择。",
        ),
    ),
    PromptSpec(
        key="plan_review",
        file_path="plan_review.txt",
        group="stage",
        stage_order=4,
        stage_badge="步骤 2.5",
        title="配图节奏条件复审",
        description="仅当程序节奏检查捕获到连续纯文字（TEXT_RUN）、连续至少 3 张配图（IMAGE_RUN）或无理由低占比（LOW_RATIO）且在时间预算内时触发至多 1 次轻量复审；冻结标题、分隔线、封面与落款，仅处理异常范围。",
        compose_info="system + plan_review",
        card_type=None,
        input_contract=(
            {"name": "paragraphs / structure / protectedIds", "desc": "只读原文双语段、节点顺序与受保护块"},
            {"name": "frozenHeadings / frozenDividerBeforeIds", "desc": "冻结的章节与分隔线，严禁改动"},
            {"name": "candidateGroups / editableGroupIndices", "desc": "候选图组及允许修改的异常相邻组索引范围"},
            {"name": "issues[]", "desc": "程序检查捕获的节奏异常列表"},
        ),
        output_contract=(
            {"name": "action", "type": "string", "desc": "keep（保留原方案）或 replace_groups（替换图组）"},
            {"name": "groups[]", "type": "array", "desc": "action=replace_groups 时返回完整图组数组（范围外原有图组须保持原样）"},
            {"name": "ratioReason / warnings[]", "type": "string / string[]", "desc": "保留或调整理由与提醒"},
        ),
        guardrail_tips=(
            "单次任务最多触发 1 次条件复审，严格受 HTTP 请求上限 1 次与超时预算保护；无改善、越界或超时均平滑回退原合法候选。",
            "优先保留作者定稿，若调整无益请直接返回 action='keep'。",
        ),
    ),
    PromptSpec(
        key="card_prompt",
        file_path="card_prompt.txt",
        group="stage",
        stage_order=5,
        stage_badge="步骤 3",
        title="逐卡视觉设计与生图提示词",
        description="按步骤 2 规划并行执行：结合表达模式（inline/standalone）与前后只读正文上下文，为封面和每张正文卡产出最终构图、三档画幅（3:2/1:1/2:3）、最终双语文案与可直接生图的完整提示词。",
        compose_info="system + card_prompt + card_rules/<本卡图型>",
        card_type=None,
        input_contract=(
            {"name": "card", "desc": "步骤 2 产出的目标卡片计划（type、mode、name、goal、roles、copy 草案）"},
            {"name": "source", "desc": "该组锚定的原中英文段落内容"},
            {"name": "context", "desc": "只读上下文：文章标题、所属章节 chapter、图后说明 after、前后相邻保留段 prevParagraph/nextParagraph 及组内其他卡分工 siblingCards"},
            {"name": "ipRules / refIds", "desc": "IP 造型规范摘要与按顺序可用的参考素材清单"},
        ),
        output_contract=(
            {"name": "summary", "type": "string", "desc": "一句话画面核心方案"},
            {"name": "captionZh / captionEn", "type": "string", "desc": "卡片元数据中英摘要（不展示在正文，不可独占必要知识）"},
            {"name": "ratio", "type": "string", "desc": "目标画幅（封面固定 2.35:1，漫画固定 1024x2320，其他正文卡三选一：3:2 横版、1:1 方形或 2:3 竖版）"},
            {"name": "refIds[]", "type": "string[]", "desc": "实际出镜并挂载的参考图 ID 列表"},
            {"name": "copy[]", "type": "string[][]", "desc": "图中需要逐字出现的中英对照文案二元组"},
            {"name": "prompt", "type": "string", "desc": "可直接生图的完整中文提示词（普通正文卡首行写明「画幅 3:2 横版 / 1:1 方形 / 2:3 竖版」）"},
            {"name": "splitNeeded / splitReason", "type": "bool / string", "desc": "文案超载无法容纳时触发拆图标记"},
            {"name": "warnings[]", "type": "string[]", "desc": "校对注意点"},
        ),
        guardrail_tips=(
            "后端强制拦截：splitNeeded 为 false 时 prompt 不得为空，且禁止出现「见项目规范」「见上文」「同上」等省略语。",
            "画幅强制一致：普通正文卡 ratio 仅允许 3:2、1:1 或 2:3，prompt 首行画幅指令与方向、显式像素不得与 ratio 字段冲突。",
            "refIds 必须在后端 IP 素材白名单内；运行时会自动把对应图型规则追加到本提示词后方。",
        ),
    ),
    PromptSpec(
        key="card_revise",
        file_path="card_revise.txt",
        group="stage",
        stage_order=6,
        stage_badge="交互步骤",
        title="工作台单卡局部修改",
        description="作者在工作台选中某张配图卡并输入自然语言修改意见时触发：基于只读模式与上下文仅重写目标卡片的设计与生图提示词，不影响其他卡片和正文。",
        compose_info="system + card_revise + card_rules/<本卡图型>",
        card_type=None,
        input_contract=(
            {"name": "targetId / target", "desc": "目标卡片 ID 与当前方案（cardType、visualMode、summary、copy、refIds、ratio、prompt 等）"},
            {"name": "selectedSource", "desc": "该卡片对应的原段落中英文内容"},
            {"name": "context", "desc": "只读上下文：文章标题、章节、图后说明、前后保留段与组内其他卡"},
            {"name": "feedback", "desc": "作者输入的自然语言修改意见"},
            {"name": "ipRules / refIds", "desc": "IP 造型规范摘要与可用参考图清单"},
        ),
        output_contract=(
            {"name": "targetId", "type": "string", "desc": "回传目标卡片 ID，防止写错卡"},
            {"name": "changeSummary", "type": "string", "desc": "向作者说明本次改动或无法直接修改的原因"},
            {"name": "replacement", "type": "object | null", "desc": "完整新卡片方案；若涉及改原文范围、影响邻卡或需拆图（splitNeeded=true），必须置为 null"},
            {"name": "warnings[]", "type": "string[]", "desc": "风险提示或重选范围建议"},
        ),
        guardrail_tips=(
            "后端会校验 targetId、禁止正文卡与封面互转、并校验三档正文画幅（3:2 / 1:1 / 2:3）；返回 splitNeeded=true 时服务端强制置 replacement=null，不覆盖原卡。",
            "调用时会自动附带当前卡片图型对应的 card_rules 规则。",
        ),
    ),
    PromptSpec(
        key="card_prompt_split",
        file_path="card_prompt_split.txt",
        group="stage",
        stage_order=7,
        stage_badge="分区 · 准备双图",
        title="先中后英同源双语分图提示词",
        description="用于先中后英（zh_then_en）模式：单次文本调用为单张逻辑正文卡产出共享事实蓝图（blueprint）以及纯中文（promptZh/copyZh）与纯英文（promptEn/copyEn）两套独立生图提示词。",
        compose_info="独立分区模板（仅 card_prompt_split，不拼 system 与双语图型规则）",
        card_type=None,
        input_contract=(
            {"name": "cardId / cardType / visualMode / goal", "desc": "目标正文卡标识、已锁定图型、表达模式与职责说明"},
            {"name": "source / after / locks", "desc": "有序源段落 pairs、图后边界说明及锁定 ratio/refIds/copyItems"},
            {"name": "ipRules / context", "desc": "IP 造型规范摘要及只读上下文（补缺侧时附带 context.lockedBlueprint）"},
        ),
        output_contract=(
            {"name": "blueprint", "type": "object", "desc": "共享事实清单（含 facts、steps、exceptions、panels 与锁定画幅/角色）"},
            {"name": "copyZh / copyEn", "type": "Line[]", "desc": "按 facts 同序排列的纯中文/纯英文单行文案数组（{factId, text}）"},
            {"name": "promptZh / promptEn", "type": "string", "desc": "可独立直接生图的纯中文/纯英文完整提示词（严格首行画幅与末行 文案=/Copy=）"},
        ),
        guardrail_tips=(
            "运行期不拼接通用 system 与双语 card_rules，与逐段双语模板完全隔离。",
            "后端强制校验共享蓝图锁定项、数字与单位保真、字段名白名单、语言纯净度及首末行契约，严禁自动拆卡。",
        ),
    ),
    PromptSpec(
        key="card_revise_split",
        file_path="card_revise_split.txt",
        group="stage",
        stage_order=8,
        stage_badge="分区 · 单语改图",
        title="先中后英单语局部修订",
        description="用于先中后英（zh_then_en）模式下的单张单语变体局部修改：锁定既有 blueprint 不变，仅按作者意见调整指定语种（zh 或 en）的措辞、留白与构图。",
        compose_info="独立分区模板（仅 card_revise_split，不拼 system 与双语图型规则）",
        card_type=None,
        input_contract=(
            {"name": "cardId / imageLanguage", "desc": "目标卡片 ID 与单一目标语种（zh 或 en）"},
            {"name": "blueprint / copy / prompt", "desc": "已锁定共享事实蓝图与该语种当前文案和提示词"},
            {"name": "feedback / ipRules", "desc": "作者输入的局部修改意见与 IP 造型规范摘要"},
        ),
        output_contract=(
            {"name": "cardId / imageLanguage", "type": "string", "desc": "回传目标卡片 ID 与语种，防止串卡串语言"},
            {"name": "copy", "type": "Line[]", "desc": "按原 factId 顺序一一对应的本语种修订文案数组"},
            {"name": "prompt", "type": "string", "desc": "保持首行画幅不变、末行与 copy 严格一致的本语种完整提示词"},
        ),
        guardrail_tips=(
            "严禁输出 splitNeeded 或修改共享事实/另一语种；涉及共享事实变更时应原样返回原 copy 与 prompt。",
            "运行期不拼接通用 system 与双语 card_rules，修改此模板不会影响逐段双语模式。",
        ),
    ),
    PromptSpec(
        key="card_rule_cover",
        file_path="card_rules/cover.txt",
        group="card_rule",
        stage_order=10,
        stage_badge="图型 · cover",
        title="封面头图规则（cover）",
        description="生成或修改文章独立封面（2.35:1 头图）时，自动追加到 card_prompt / card_revise 提示词末尾。",
        compose_info="自动追加到 card_prompt / card_revise 的【本卡图型规则（cover）】区段",
        card_type="cover",
        input_contract=(),
        output_contract=(),
        guardrail_tips=("建议保留 16:9 母图与纵向安全区说明，防止微信列表缩略图裁掉标题或人脸。",),
    ),
    PromptSpec(
        key="card_rule_comic",
        file_path="card_rules/comic.txt",
        group="card_rule",
        stage_order=11,
        stage_badge="图型 · comic",
        title="四格漫画规则（comic）",
        description="生成或修改 HIT 扫地僧竖排四格漫画时自动追加，控制单列 4 格比例、对白气泡与构图禁令。",
        compose_info="自动追加到 card_prompt / card_revise 的【本卡图型规则（comic）】区段",
        card_type="comic",
        input_contract=(),
        output_contract=(),
        guardrail_tips=("建议明确「单列四个等宽 16:9 横格，不要做成 2×2」，避免生图模型默认排成四宫格。",),
    ),
    PromptSpec(
        key="card_rule_info",
        file_path="card_rules/info.txt",
        group="card_rule",
        stage_order=12,
        stage_badge="图型 · info",
        title="知识信息卡规则（info）",
        description="生成或修改双语知识信息卡时自动追加（支持 3:2 横版、1:1 方形、2:3 竖版三档画幅）。",
        compose_info="自动追加到 card_prompt / card_revise 的【本卡图型规则（info）】区段",
        card_type="info",
        input_contract=(),
        output_contract=(),
        guardrail_tips=("确保手机 350px 宽度清晰可读，每张卡只讲一个主结论。",),
    ),
    PromptSpec(
        key="card_rule_compare",
        file_path="card_rules/compare.txt",
        group="card_rule",
        stage_order=13,
        stage_badge="图型 · compare",
        title="对比卡规则（compare）",
        description="生成或修改正误对照、方案对比类卡片时自动追加（支持 3:2 横版、1:1 方形、2:3 竖版三档画幅）。",
        compose_info="自动追加到 card_prompt / card_revise 的【本卡图型规则（compare）】区段",
        card_type="compare",
        input_contract=(),
        output_contract=(),
        guardrail_tips=("除了颜色区分外，建议要求显式文字标签标明正误或方案维度。",),
    ),
    PromptSpec(
        key="card_rule_flow",
        file_path="card_rules/flow.txt",
        group="card_rule",
        stage_order=14,
        stage_badge="图型 · flow",
        title="流程图规则（flow）",
        description="生成或修改业务链路、接口交互或排障步骤流程图时自动追加（支持 3:2 横版、1:1 方形、2:3 竖版三档画幅）。",
        compose_info="自动追加到 card_prompt / card_revise 的【本卡图型规则（flow）】区段",
        card_type="flow",
        input_contract=(),
        output_contract=(),
        guardrail_tips=("明确阅读流向和箭头起止，避免把整段正文搬进框里。",),
    ),
    PromptSpec(
        key="card_rule_checklist",
        file_path="card_rules/checklist.txt",
        group="card_rule",
        stage_order=15,
        stage_badge="图型 · checklist",
        title="速查清单卡规则（checklist）",
        description="生成或修改可收藏的排查清单、核对项卡片时自动追加（支持 3:2 横版、1:1 方形、2:3 竖版三档画幅）。",
        compose_info="自动追加到 card_prompt / card_revise 的【本卡图型规则（checklist）】区段",
        card_type="checklist",
        input_contract=(),
        output_contract=(),
        guardrail_tips=("强调条目精炼、独立可收藏，便于信息科新人截图留存。",),
    ),
    PromptSpec(
        key="card_rule_scene",
        file_path="card_rules/scene.txt",
        group="card_rule",
        stage_order=16,
        stage_badge="图型 · scene",
        title="场景插图规则（scene）",
        description="生成或修改医院信息科/临床现场冲突与事实图解插图时自动追加（支持 3:2 横版、1:1 方形、2:3 竖版，不做纯氛围装饰图）。",
        compose_info="自动追加到 card_prompt / card_revise 的【本卡图型规则（scene）】区段",
        card_type="scene",
        input_contract=(),
        output_contract=(),
        guardrail_tips=("突出具体现场与角色表情动作，尽量少字。",),
    ),
)

PROMPT_SPEC_BY_KEY: dict[str, PromptSpec] = {spec.key: spec for spec in PROMPT_SPECS}
PROMPT_KEY_BY_FILE: dict[str, str] = {spec.file_path: spec.key for spec in PROMPT_SPECS}


def get_prompt_spec(prompt_key: str) -> PromptSpec:
    spec = PROMPT_SPEC_BY_KEY.get(prompt_key)
    if not spec:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PROMPT_NOT_FOUND", "message": f"未知提示词配置项：{prompt_key}"},
        )
    return spec


def relative_path_to_prompt_key(relative_path: str) -> str | None:
    normalized = relative_path.replace("\\", "/").lstrip("/")
    return PROMPT_KEY_BY_FILE.get(normalized)


def read_default_prompt_file(relative_path: str) -> str:
    path = (PROMPTS_DIR / relative_path).resolve()
    if not path.is_file() or not path.is_relative_to(PROMPTS_DIR.resolve()):
        raise FileNotFoundError(f"提示词模板缺失：{relative_path}")
    return path.read_text(encoding="utf-8").strip()


def get_effective_prompt_text(relative_path: str, db: Database | None = None) -> str:
    """读取生效中的提示词：优先返回 SQLite 覆盖内容，未自定义时回退到默认模板文件。"""
    if db is not None:
        prompt_key = relative_path_to_prompt_key(relative_path)
        if prompt_key:
            conn = db.connect()
            try:
                row = conn.execute(
                    "SELECT content FROM prompt_overrides WHERE prompt_key = ?",
                    (prompt_key,),
                ).fetchone()
                if row and str(row["content"]).strip():
                    return str(row["content"]).strip()
            finally:
                conn.close()
    return read_default_prompt_file(relative_path)


def _format_prompt_item(
    spec: PromptSpec,
    override_row: Any | None,
    history_count: int,
) -> dict[str, Any]:
    default_content = read_default_prompt_file(spec.file_path)
    is_customized = bool(override_row and str(override_row["content"]).strip())
    current_content = str(override_row["content"]).strip() if is_customized else default_content
    return {
        "key": spec.key,
        "filePath": spec.file_path,
        "group": spec.group,
        "stageOrder": spec.stage_order,
        "stageBadge": spec.stage_badge,
        "title": spec.title,
        "description": spec.description,
        "composeInfo": spec.compose_info,
        "cardType": spec.card_type,
        "inputContract": list(spec.input_contract),
        "outputContract": list(spec.output_contract),
        "guardrailTips": list(spec.guardrail_tips),
        "defaultContent": default_content,
        "currentContent": current_content,
        "isCustomized": is_customized,
        "updatedAt": str(override_row["updated_at"]) if is_customized else "",
        "note": str(override_row["note"]) if is_customized else "",
        "historyCount": history_count,
    }


def _prune_prompt_history(conn: Any, prompt_key: str) -> None:
    conn.execute(
        """
        DELETE FROM prompt_history
        WHERE prompt_key = ?
          AND id NOT IN (
            SELECT id FROM prompt_history
            WHERE prompt_key = ?
            ORDER BY created_at DESC
            LIMIT ?
          )
        """,
        (prompt_key, prompt_key, MAX_PROMPT_HISTORY),
    )


_BODY_RATIO_PROMPT_KEYS = {
    "card_prompt",
    "card_revise",
    "card_rule_info",
    "card_rule_compare",
    "card_rule_flow",
    "card_rule_checklist",
    "card_rule_scene",
}
_PROSE_PRESERVE_PROMPT_KEYS = {"section_refine", "prose_fix", "system"}


def detect_prompt_override_conflicts(db: Database) -> list[dict[str, str]]:
    """检测管理员自定义覆盖模板与 V3 契约的已知冲突（仅报告不覆盖）。"""
    conn = db.connect()
    try:
        rows = conn.execute("SELECT prompt_key, content FROM prompt_overrides").fetchall()
    finally:
        conn.close()

    conflicts: list[dict[str, str]] = []
    for row in rows:
        key = str(row["prompt_key"])
        content = str(row["content"] or "").strip()
        if not content:
            continue
        spec = PROMPT_SPEC_BY_KEY.get(key)
        title = spec.title if spec else key
        reasons: list[str] = []

        if key in _BODY_RATIO_PROMPT_KEYS:
            has_portrait_only = (
                any(tok in content for tok in ("2:3 竖版", "2:3竖版", "固定 2:3", "仅允许 2:3", "统一使用 2:3", "强制竖版", "只能用竖版"))
                and ("3:2" not in content and "1:1" not in content)
            ) or (
                ("2:3" in content or "竖版" in content)
                and any(tok in content for tok in ("必须竖版", "全部竖版", "一律竖版", "仅限 2:3"))
            )
            if has_portrait_only:
                reasons.append("旧模板强制竖版（2:3），与 V3 三画幅（3:2 / 1:1 / 2:3）规则冲突")

        if key in _PROSE_PRESERVE_PROMPT_KEYS:
            if any(tok in content for tok in ("35～70", "35-70", "35~70", "重写原文", "全面改写", "重新改写作者")):
                reasons.append("旧模板要求机械切段或重写作者原文，与 V3 作者定稿保护冲突")

        if key == "full_plan":
            if any(tok in content for tok in ("五五开", "45%～55%", "45%-55%", "45%–55%")):
                reasons.append("旧模板仍使用五五开固定占比，与 V3 35%～50% 参考口径冲突")
            if "mode" not in content and "inline" not in content:
                reasons.append("旧模板未声明 mode（inline/standalone），规划时将按 inline 兼容回退")

        if reasons:
            conflicts.append(
                {
                    "promptKey": key,
                    "title": title,
                    "reason": "；".join(reasons),
                }
            )
    return conflicts


def list_admin_prompts(db: Database) -> dict[str, Any]:
    conn = db.connect()
    try:
        override_rows = {
            str(r["prompt_key"]): r
            for r in conn.execute("SELECT prompt_key, content, note, updated_at FROM prompt_overrides").fetchall()
        }
        history_counts = {
            str(r["prompt_key"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT prompt_key, COUNT(*) AS cnt FROM prompt_history GROUP BY prompt_key"
            ).fetchall()
        }
    finally:
        conn.close()

    items = [
        _format_prompt_item(spec, override_rows.get(spec.key), history_counts.get(spec.key, 0))
        for spec in PROMPT_SPECS
    ]
    customized_count = sum(1 for item in items if item["isCustomized"])
    conflicts = detect_prompt_override_conflicts(db)
    return {
        "items": items,
        "customizedCount": customized_count,
        "totalCount": len(items),
        "conflicts": conflicts,
        "conflictKeys": [c["promptKey"] for c in conflicts],
    }


def list_prompt_history(db: Database, prompt_key: str, limit: int = MAX_PROMPT_HISTORY) -> dict[str, Any]:
    get_prompt_spec(prompt_key)
    conn = db.connect()
    try:
        rows = conn.execute(
            """
            SELECT id, prompt_key, action, content, note, created_at
            FROM prompt_history
            WHERE prompt_key = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (prompt_key, limit),
        ).fetchall()
    finally:
        conn.close()

    return {
        "promptKey": prompt_key,
        "items": [
            {
                "id": str(r["id"]),
                "promptKey": str(r["prompt_key"]),
                "action": str(r["action"]),
                "content": str(r["content"]),
                "note": str(r["note"]),
                "createdAt": str(r["created_at"]),
            }
            for r in rows
        ],
    }


def _fetch_single_prompt_item(conn: Any, spec: PromptSpec) -> dict[str, Any]:
    override_row = conn.execute(
        "SELECT prompt_key, content, note, updated_at FROM prompt_overrides WHERE prompt_key = ?",
        (spec.key,),
    ).fetchone()
    cnt_row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM prompt_history WHERE prompt_key = ?",
        (spec.key,),
    ).fetchone()
    return _format_prompt_item(spec, override_row, int(cnt_row["cnt"]) if cnt_row else 0)


def update_admin_prompt(
    db: Database,
    prompt_key: str,
    *,
    content: str,
    note: str = "",
) -> dict[str, Any]:
    spec = get_prompt_spec(prompt_key)
    cleaned = content.strip()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "PROMPT_EMPTY", "message": "提示词内容不能为空。"},
        )
    if len(cleaned) > MAX_PROMPT_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "PROMPT_TOO_LONG",
                "message": f"提示词长度超过上限（最多 {MAX_PROMPT_LENGTH} 字符）。",
            },
        )
    cleaned_note = note.strip()[:200]
    default_content = read_default_prompt_file(spec.file_path)
    now = utc_now()

    with db.transaction() as conn:
        if cleaned == default_content:
            conn.execute("DELETE FROM prompt_overrides WHERE prompt_key = ?", (spec.key,))
            action = "reset"
            final_note = cleaned_note or "内容与系统默认一致，已切换回默认模板"
        else:
            conn.execute(
                """
                INSERT INTO prompt_overrides(prompt_key, content, note, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(prompt_key) DO UPDATE SET
                    content = excluded.content,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (spec.key, cleaned, cleaned_note, now),
            )
            action = "update"
            final_note = cleaned_note

        conn.execute(
            """
            INSERT INTO prompt_history(id, prompt_key, action, content, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (f"ph_{uuid.uuid4().hex[:12]}", spec.key, action, cleaned, final_note, now),
        )
        _prune_prompt_history(conn, spec.key)
        item = _fetch_single_prompt_item(conn, spec)

    history = list_prompt_history(db, spec.key)["items"]
    return {"item": item, "history": history}


def reset_admin_prompt(db: Database, prompt_key: str) -> dict[str, Any]:
    spec = get_prompt_spec(prompt_key)
    default_content = read_default_prompt_file(spec.file_path)
    now = utc_now()

    with db.transaction() as conn:
        existing = conn.execute(
            "SELECT 1 FROM prompt_overrides WHERE prompt_key = ?",
            (spec.key,),
        ).fetchone()
        conn.execute("DELETE FROM prompt_overrides WHERE prompt_key = ?", (spec.key,))
        if existing:
            conn.execute(
                """
                INSERT INTO prompt_history(id, prompt_key, action, content, note, created_at)
                VALUES (?, ?, 'reset', ?, '恢复系统默认模板', ?)
                """,
                (f"ph_{uuid.uuid4().hex[:12]}", spec.key, default_content, now),
            )
            _prune_prompt_history(conn, spec.key)
        item = _fetch_single_prompt_item(conn, spec)

    history = list_prompt_history(db, spec.key)["items"]
    return {"item": item, "history": history}


def rollback_admin_prompt(db: Database, prompt_key: str, *, history_id: str) -> dict[str, Any]:
    spec = get_prompt_spec(prompt_key)
    default_content = read_default_prompt_file(spec.file_path)
    now = utc_now()

    with db.transaction() as conn:
        target = conn.execute(
            """
            SELECT id, content, created_at
            FROM prompt_history
            WHERE id = ? AND prompt_key = ?
            """,
            (history_id, spec.key),
        ).fetchone()
        if not target:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "PROMPT_HISTORY_NOT_FOUND", "message": "未找到对应的历史版本记录。"},
            )
        target_content = str(target["content"]).strip()
        rollback_note = f"回滚至历史版本（{str(target['created_at'])[:19].replace('T', ' ')} UTC）"

        if target_content == default_content:
            conn.execute("DELETE FROM prompt_overrides WHERE prompt_key = ?", (spec.key,))
        else:
            conn.execute(
                """
                INSERT INTO prompt_overrides(prompt_key, content, note, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(prompt_key) DO UPDATE SET
                    content = excluded.content,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (spec.key, target_content, rollback_note, now),
            )

        conn.execute(
            """
            INSERT INTO prompt_history(id, prompt_key, action, content, note, created_at)
            VALUES (?, ?, 'rollback', ?, ?, ?)
            """,
            (f"ph_{uuid.uuid4().hex[:12]}", spec.key, target_content, rollback_note, now),
        )
        _prune_prompt_history(conn, spec.key)
        item = _fetch_single_prompt_item(conn, spec)

    history = list_prompt_history(db, spec.key)["items"]
    return {"item": item, "history": history}
