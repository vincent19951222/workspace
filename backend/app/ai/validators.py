"""AI 输出的严格 JSON Schema 与业务语义校验器。

模型只给建议；程序强制核对：
- sourceIds 全覆盖、保序、无重复、无越界
- protected 块受保护不被覆写
- 卡片类型、比例、素材白名单与目标修订号
"""

from __future__ import annotations

import re
from typing import Any

from ..renderer import hs

VALID_CARD_TYPES = {"comic", "info", "compare", "flow", "checklist", "scene"}
FORBIDDEN_PROMPT_PHRASES = ("见项目规范", "见上文", "同上")


class AIValidationError(ValueError):
    """返回可传递给模型做一次定向修正的精确字段错误原因。"""

    def __init__(self, message: str, *, field: str = "") -> None:
        super().__init__(message)
        self.field = field
        self.message = message


# ------------------------------------------------------------------
# OpenAI Responses API Structured Outputs JSON Schemas
# ------------------------------------------------------------------

SECTION_REFINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "titleZh": {"type": "string"},
        "titleEn": {"type": "string"},
        "blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sourceIds": {"type": "array", "items": {"type": "string"}},
                    "kind": {"type": "string", "enum": ["heading", "paragraph", "blockquote", "elder", "robot", "protected"]},
                    "zh": {"type": "string"},
                    "en": {"type": "string"},
                    "translated": {"type": "boolean"},
                },
                "required": ["sourceIds", "kind", "zh", "en", "translated"],
                "additionalProperties": False,
            },
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["titleZh", "titleEn", "blocks", "warnings"],
    "additionalProperties": False,
}

FULL_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "cover": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["cover"]},
                "goal": {"type": "string"},
                "roles": {"type": "array", "items": {"type": "string"}},
                "copy": {
                    "type": "array",
                    "items": {"type": "array", "items": {"type": "string"}},
                },
            },
            "required": ["type", "goal", "roles", "copy"],
            "additionalProperties": False,
        },
        "groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sourceIds": {"type": "array", "items": {"type": "string"}},
                    "after": {"type": "array", "items": {"type": "string"}},
                    "cards": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {"type": "string", "enum": sorted(VALID_CARD_TYPES)},
                                "name": {"type": "string"},
                                "goal": {"type": "string"},
                                "roles": {"type": "array", "items": {"type": "string"}},
                                "copy": {
                                    "type": "array",
                                    "items": {"type": "array", "items": {"type": "string"}},
                                },
                            },
                            "required": ["type", "name", "goal", "roles", "copy"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["sourceIds", "after", "cards"],
                "additionalProperties": False,
            },
        },
        "articleType": {"type": "string"},
        "headingReason": {"type": "string"},
        "headings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {k: {"type": "string"} for k in ("beforeId", "zh", "en")},
                "required": ["beforeId", "zh", "en"],
                "additionalProperties": False,
            },
        },
        "dividerBeforeIds": {"type": "array", "items": {"type": "string"}},
        "signatureId": {"type": "string", "enum": list(hs.SIGNATURES)},
        "ratioReason": {"type": "string"},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["cover", "groups", "articleType", "headingReason", "headings",
                 "dividerBeforeIds", "signatureId", "ratioReason", "warnings"],
    "additionalProperties": False,
}

CARD_PROMPT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "captionZh": {"type": "string"},
        "captionEn": {"type": "string"},
        "ratio": {"type": "string"},
        "refIds": {"type": "array", "items": {"type": "string"}},
        "copy": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "prompt": {"type": "string"},
        "splitNeeded": {"type": "boolean"},
        "splitReason": {"type": "string"},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "summary",
        "captionZh",
        "captionEn",
        "ratio",
        "refIds",
        "copy",
        "prompt",
        "splitNeeded",
        "splitReason",
        "warnings",
    ],
    "additionalProperties": False,
}

CARD_REVISE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "targetId": {"type": "string"},
        "changeSummary": {"type": "string"},
        "replacement": {
            "anyOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "properties": {
                        "cardType": {"type": "string", "enum": sorted(VALID_CARD_TYPES | {"cover"})},
                        "summary": {"type": "string"},
                        "captionZh": {"type": "string"},
                        "captionEn": {"type": "string"},
                        "ratio": {"type": "string"},
                        "refIds": {"type": "array", "items": {"type": "string"}},
                        "copy": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
                        "prompt": {"type": "string"},
                        "splitNeeded": {"type": "boolean"},
                    },
                    "required": [
                        "cardType",
                        "summary",
                        "captionZh",
                        "captionEn",
                        "ratio",
                        "refIds",
                        "copy",
                        "prompt",
                        "splitNeeded",
                    ],
                    "additionalProperties": False,
                },
            ]
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["targetId", "changeSummary", "replacement", "warnings"],
    "additionalProperties": False,
}

PROSE_FIX_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "zh": {"type": "string"},
                    "en": {"type": "string"},
                },
                "required": ["id", "zh", "en"],
                "additionalProperties": False,
            },
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["items", "warnings"],
    "additionalProperties": False,
}


# ------------------------------------------------------------------
# Semantic Validators
# ------------------------------------------------------------------


def validate_section_refine(
    data: dict[str, Any],
    *,
    expected_ids: list[str],
    heading_ids: set[str] | None = None,
    protected_ids: set[str],
) -> dict[str, Any]:
    blocks = data.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        raise AIValidationError("blocks 必须是非空数组。", field="blocks")

    dedup_order: list[str] = []
    counts: dict[str, int] = {}
    prev_sid: str | None = None
    expected_set = set(expected_ids)

    for idx, blk in enumerate(blocks):
        if not isinstance(blk, dict):
            raise AIValidationError(f"blocks[{idx}] 必须是对象。", field="blocks")
        sids = blk.get("sourceIds")
        if not isinstance(sids, list) or len(sids) != 1 or not isinstance(sids[0], str):
            raise AIValidationError(
                f"blocks[{idx}].sourceIds 必须仅包含 1 个对应的原块 ID（禁止合并不同段落）。",
                field="blocks.sourceIds",
            )
        kind = blk.get("kind")
        if kind not in {"heading", "paragraph", "blockquote", "elder", "robot", "protected"}:
            raise AIValidationError(f"blocks[{idx}].kind 非法：{kind}", field="blocks.kind")
        sid = sids[0]
        if sid not in expected_set:
            raise AIValidationError(f"引用了未知或越界的 sourceId：{sid}", field="blocks.sourceIds")
        if sid in protected_ids and kind != "protected":
            raise AIValidationError(f"受保护块 {sid} 的 kind 必须为 'protected'，禁止改写。", field="blocks.kind")
        if sid not in protected_ids and kind == "protected":
            raise AIValidationError(f"非受保护块 {sid} 不能标记为 'protected'。", field="blocks.kind")

        if heading_ids is not None and ((kind == "heading") != (sid in heading_ids)):
            raise AIValidationError("分章整理不得把正文改成标题或把标题改为正文。", field="blocks.kind")
        if sid == prev_sid:
            if sid in protected_ids or kind not in {"paragraph", "blockquote", "elder", "robot"}:
                raise AIValidationError(f"块 {sid}（kind={kind}）禁止拆分，仅允许拆分长正文段或引用段。", field="blocks.sourceIds")
            counts[sid] = counts.get(sid, 0) + 1
            if counts[sid] > 4:
                raise AIValidationError(f"段落 {sid} 拆分过多（超过 4 段），请控制在 2～3 个短段以内。", field="blocks.sourceIds")
        else:
            if sid in counts:
                raise AIValidationError(f"段落 {sid} 的拆分结果必须紧挨连续输出，不可穿插其他段落。", field="blocks.sourceIds")
            counts[sid] = 1
            dedup_order.append(sid)
            prev_sid = sid

    if dedup_order != expected_ids:
        missing = [x for x in expected_ids if x not in set(dedup_order)]
        raise AIValidationError(
            f"blocks.sourceIds 必须按原顺序完整覆盖输入 ID（缺失：{missing}）。",
            field="blocks.sourceIds",
        )
    return data


def _validate_structure(data: dict[str, Any], structure: list[dict[str, Any]], total: int) -> set[str]:
    headings = data.get("headings", [])
    dividers = data.get("dividerBeforeIds", [])
    if not isinstance(headings, list) or not isinstance(dividers, list):
        raise AIValidationError("标题和分隔线必须为数组。", field="headings")
    existing = [b for b in structure if b["kind"] == "bilingualHeading"]
    if structure and total >= 600 and not existing and not headings:
        reason = data.get("headingReason")
        if not isinstance(reason, str) or not reason.strip():
            raise AIValidationError("中长稿请规划双语标题，或用 headingReason 解释不分节的原因。", field="headingReason")
        data.setdefault("warnings", []).append(f"未分节：{reason.strip()}")

    def key(text: str) -> str:
        return re.sub(r"[\W_]+", "", text).casefold()

    seen = {key(b["zh"]) for b in existing}
    boundaries: set[str] = set()
    anchors = {b["id"] for i, b in enumerate(structure) if i and b["kind"] == "p"
               and structure[i - 1]["kind"] not in ("bilingualHeading", "horizontalRule")}
    for heading in headings:
        if not isinstance(heading, dict):
            raise AIValidationError("标题必须为对象。", field="headings")
        sid = heading.get("beforeId")
        if not isinstance(sid, str) or sid not in anchors or sid in boundaries:
            raise AIValidationError("标题须定位至引子后的普通正文，不能紧接标题或分隔线、重复或越界。", field="headings")
        for lang, pattern in (("zh", r"[一-鿿]"), ("en", r"[a-zA-Z]")):
            title = heading.get(lang)
            if (not isinstance(title, str) or not re.search(pattern, title)
                    or re.search(r"[\r\n]|^\s*(?:#|\d+[.、)）]|0\d\s)", title)):
                raise AIValidationError("请提供不含编号的单行中英双语标题。", field="headings")
            heading[lang] = title.strip()
        normalized = key(heading["zh"])
        if normalized in seen:
            raise AIValidationError("请勿重复已有章节标题。", field="headings")
        seen.add(normalized)
        boundaries.add(sid)
    for sid in dividers:
        if not isinstance(sid, str) or sid not in anchors or sid in boundaries:
            raise AIValidationError("分隔线位置无效或与标题重复。", field="dividerBeforeIds")
        boundaries.add(sid)
    return boundaries


def validate_full_plan(
    data: dict[str, Any],
    *,
    ordered_pair_ids: list[str],
    protected_ids: set[str],
    available_roles: set[str],
    doc_node_order: list[str],
    pair_cjk_map: dict[str, int] | None = None,
    structure: list[dict[str, Any]] | None = None,
    min_ratio: float = 0.35,
    max_ratio: float = 0.65,
) -> dict[str, Any]:
    # 兼容旧版规划结果。新请求由结构化输出强制选择一条。
    signature_id = data.setdefault("signatureId", "manuals")
    if not isinstance(signature_id, str) or signature_id not in hs.SIGNATURES:
        raise AIValidationError("请从 signatureOptions 选择有效的落款 ID。", field="signatureId")
    cover = data.get("cover")
    if not isinstance(cover, dict) or cover.get("type") != "cover":
        raise AIValidationError("cover 必须存在且 type 为 'cover'。", field="cover")
    cover["roles"] = [r for r in (cover.get("roles") or []) if r in available_roles]

    groups = data.get("groups")
    if not isinstance(groups, list):
        raise AIValidationError("groups 必须是数组。", field="groups")

    boundaries = _validate_structure(data, structure or [], sum((pair_cjk_map or {}).values()))
    pair_set = set(ordered_pair_ids)
    pos_map = {nid: idx for idx, nid in enumerate(doc_node_order)}
    used_pairs: set[str] = set()
    last_max_pos = -1

    for g_idx, grp in enumerate(groups):
        if not isinstance(grp, dict):
            raise AIValidationError(f"groups[{g_idx}] 必须是对象。", field="groups")
        after = grp.get("after", [])
        if (not isinstance(after, list) or len(after) not in (0, 2)
                or any(not isinstance(item, str) for item in after)
                or (after and bool(after[0].strip()) != bool(after[1].strip()))):
            raise AIValidationError("图后说明需要中英两段或同时留空。", field="groups.after")
        sids = grp.get("sourceIds")
        if not isinstance(sids, list) or not sids:
            raise AIValidationError(f"groups[{g_idx}].sourceIds 不能为空。", field="groups.sourceIds")

        if any(sid in boundaries for sid in sids[1:]):
            raise AIValidationError("配图不能跨越新章节或分隔线，请拆分图组。", field="groups.sourceIds")
        positions: list[int] = []
        for sid in sids:
            if sid in protected_ids:
                raise AIValidationError(f"groups[{g_idx}] 禁止选中受保护块 {sid}。", field="groups.sourceIds")
            if sid not in pair_set:
                raise AIValidationError(f"groups[{g_idx}] 引用了不存在的段落 ID：{sid}", field="groups.sourceIds")
            if sid in used_pairs:
                raise AIValidationError(f"段落 {sid} 被多个图组重复选中。", field="groups.sourceIds")
            used_pairs.add(sid)
            positions.append(pos_map[sid])

        # 校验连续性（在原文节点序列中不能跨标题/代码/表格/原图）与递增顺序
        lo, hi = min(positions), max(positions)
        if hi - lo + 1 != len(positions) or positions != sorted(positions):
            raise AIValidationError(
                f"groups[{g_idx}].sourceIds 必须是正文中严格连续且按顺序排列的段落组（不可跨标题或受保护块）。",
                field="groups.sourceIds",
            )
        if lo <= last_max_pos:
            raise AIValidationError(f"groups[{g_idx}] 必须严格按原文先后顺序排列。", field="groups")
        last_max_pos = hi

        cards = grp.get("cards")
        if not isinstance(cards, list) or not cards:
            raise AIValidationError(f"groups[{g_idx}].cards 至少包含一张卡片。", field="groups.cards")
        for c_idx, card in enumerate(cards):
            if card.get("type") not in VALID_CARD_TYPES:
                raise AIValidationError(f"groups[{g_idx}].cards[{c_idx}].type 非法：{card.get('type')}", field="groups.cards.type")
            bad_roles = [r for r in (card.get("roles") or []) if r not in available_roles]
            if bad_roles:
                raise AIValidationError(
                    f"groups[{g_idx}].cards[{c_idx}].roles 包含未就绪或不在白名单的角色：{bad_roles}",
                    field="groups.cards.roles",
                )

    if pair_cjk_map:
        total_cjk = sum(max(0, int(v)) for v in pair_cjk_map.values())
        max_single = max((max(0, int(v)) for v in pair_cjk_map.values()), default=0)
        if total_cjk >= 400 and len(pair_cjk_map) >= 4 and max_single <= total_cjk * 0.45:
            converted_cjk = sum(max(0, int(pair_cjk_map.get(sid, 0))) for sid in used_pairs)
            ratio = converted_cjk / total_cjk
            if not min_ratio <= ratio <= max_ratio:
                reason = data.get("ratioReason")
                if not isinstance(reason, str) or not reason.strip():
                    direction = "偏低" if ratio < min_ratio else "过高"
                    raise AIValidationError(
                        f"转图正文占比{direction}（{ratio:.0%}）。请在 ratioReason 解释选段依据或调整配图范围。",
                        field="ratioReason",
                    )
                data.setdefault("warnings", []).append(f"转图占比 {ratio:.0%}，规划依据：{reason.strip()}")
    return data


def validate_card_prompt(
    data: dict[str, Any],
    *,
    available_refs: set[str],
) -> dict[str, Any]:
    prompt_text = str(data.get("prompt") or "").strip()
    if not prompt_text and not data.get("splitNeeded"):
        raise AIValidationError("splitNeeded 为 false 时 prompt 不能为空。", field="prompt")
    for phrase in FORBIDDEN_PROMPT_PHRASES:
        if phrase in prompt_text:
            raise AIValidationError(f"prompt 中禁止出现「{phrase}」，请把约束直接写入提示词本身。", field="prompt")
    ref_ids = data.get("refIds") or []
    if not isinstance(ref_ids, list):
        raise AIValidationError("refIds 必须是数组。", field="refIds")
    invalid_refs = [r for r in ref_ids if r not in available_refs]
    if invalid_refs:
        raise AIValidationError(f"refIds 包含不存在或不在白名单的参考图：{invalid_refs}", field="refIds")
    return data


def validate_card_revise(
    data: dict[str, Any],
    *,
    expected_target_id: str,
    available_refs: set[str],
) -> dict[str, Any]:
    if data.get("targetId") != expected_target_id:
        raise AIValidationError(
            f"targetId 不匹配（期望 {expected_target_id}，实际 {data.get('targetId')}）。",
            field="targetId",
        )
    rep = data.get("replacement")
    if rep is not None:
        if not isinstance(rep, dict):
            raise AIValidationError("replacement 必须为对象或 null。", field="replacement")
        validate_card_prompt(
            {
                "prompt": rep.get("prompt", ""),
                "refIds": rep.get("refIds", []),
                "splitNeeded": rep.get("splitNeeded", False),
            },
            available_refs=available_refs,
        )
    return data
