"""AI 输出的严格 JSON Schema 与业务语义校验器。

模型只给建议；程序强制核对：
- sourceIds 全覆盖、保序、无重复、无越界
- protected 块受保护不被覆写
- 卡片类型、比例、素材白名单与目标修订号
"""

from __future__ import annotations

import math
import re
from typing import Any

from ..renderer import hs

VALID_CARD_TYPES = {"comic", "info", "compare", "flow", "checklist", "scene"}
VALID_VISUAL_MODES = {"inline", "standalone"}
ALLOWED_BODY_RATIOS = {"3:2", "1:1", "2:3"}
ALLOWED_COVER_RATIOS = {"2.35:1", "16:9", "3:2"}
FORBIDDEN_PROMPT_PHRASES = ("见项目规范", "见上文", "同上")
DEFAULT_RATIO_WARN_THRESHOLD = 0.35

_EXPECTED_BODY_ORIENTATION = {
    "3:2": "landscape",
    "1:1": "square",
    "2:3": "portrait",
}
_EXPECTED_BODY_PIXEL = {
    "3:2": "1536x1024",
    "1:1": "1024x1024",
    "2:3": "1024x1536",
}
_PIXEL_TO_RATIO = {
    "1536x1024": "3:2",
    "1024x1024": "1:1",
    "1024x1536": "2:3",
    "1024x2320": "1024x2320",
}
_ORIENTATION_WORD_TO_KEY = {
    "横版": "landscape",
    "横图": "landscape",
    "横向画幅": "landscape",
    "横向构图": "landscape",
    "方形": "square",
    "方图": "square",
    "正方形": "square",
    "竖版": "portrait",
    "竖图": "portrait",
    "竖向画幅": "portrait",
    "竖向构图": "portrait",
}
_CANVAS_HEADER_RE = re.compile(r"^\s*(?:【?\s*画幅\s*】?|目标画幅|画幅比例|画面比例)\s*[:：]?\s*(.+)$")
_EXPLICIT_PIXEL_RE = re.compile(r"(?<!\d)(1536\s*x\s*1024|1024\s*x\s*1024|1024\s*x\s*1536|1024\s*x\s*2320)(?!\d)", re.I)
_DIRECTIVE_BEFORE_RATIO_RE = re.compile(
    r"(?:画幅|版幅|长宽比|画面比例|目标比例|目标尺寸|生成(?:一张)?|使用|采用)[^。\n，,；;]{0,12}?"
    r"(?<!\d)(2\.35\s*:\s*1|16\s*:\s*9|4\s*:\s*3|3\s*:\s*2|1\s*:\s*1|2\s*:\s*3)(?!\d)"
)
_DIRECTIVE_AFTER_RATIO_RE = re.compile(
    r"(?<!\d)(2\.35\s*:\s*1|16\s*:\s*9|4\s*:\s*3|3\s*:\s*2|1\s*:\s*1|2\s*:\s*3)(?!\d)"
    r"\s*(?:超宽|横版|横图|横向|竖版|竖图|竖向|方形|方图|正方形|画幅|构图|比例)"
)
_DIRECTIVE_ORIENTATION_RE = re.compile(
    r"(?:(?:画幅|版幅|目标画幅|构图|生成(?:一张)?|采用|使用)[^。\n，,；;]{0,10}?(横版|横图|横向画幅|横向构图|方形|方图|正方形|竖版|竖图|竖向画幅|竖向构图))"
    r"|(?:(横版|横图|方形|方图|正方形|竖版|竖图)\s*(?:画幅|构图|双语|知识|信息|对照|对比|流程|清单|场景|卡片|插图|海报))"
)


def compute_plan_budget(total_cjk: int) -> dict[str, Any]:
    """按整理后可转图中文汉字数分档，返回最少正文配图数、建议张数与统一 35% 编辑参考提醒线。"""
    cjk = max(0, int(total_cjk))
    if cjk <= 0:
        return {
            "totalCjk": 0,
            "minBodyCards": 0,
            "recommendedBodyCards": [0, 0],
            "ratioWarnThreshold": 0.0,
        }
    if cjk <= 300:
        min_cards, rec = 1, [1, 2]
    elif cjk <= 600:
        min_cards, rec = 2, [2, 3]
    elif cjk <= 1000:
        min_cards, rec = 3, [3, 5]
    elif cjk <= 1500:
        min_cards, rec = 4, [4, 6]
    elif cjk <= 2500:
        min_cards, rec = 5, [5, 8]
    else:
        min_cards, rec = 6, [6, 10]
    return {
        "totalCjk": cjk,
        "minBodyCards": min_cards,
        "recommendedBodyCards": rec,
        "ratioWarnThreshold": DEFAULT_RATIO_WARN_THRESHOLD,
    }


def _extract_canvas_directives(prompt_text: str) -> dict[str, set[str]]:
    """从提示词首行与显式画幅指令中提取比例、方向与像素，避免误判正文数字比或时间。"""
    p_norm = prompt_text.replace("：", ":").replace("×", "x").replace("X", "x")
    ratios: set[str] = set()
    orientations: set[str] = set()
    pixels: set[str] = set()

    first_line = next((ln.strip() for ln in p_norm.splitlines() if ln.strip()), "")
    if first_line:
        hm = _CANVAS_HEADER_RE.match(first_line)
        if hm:
            header = hm.group(1)
            for m in re.finditer(r"(?<!\d)(2\.35\s*:\s*1|16\s*:\s*9|4\s*:\s*3|3\s*:\s*2|1\s*:\s*1|2\s*:\s*3)(?!\d)", header):
                ratios.add(re.sub(r"\s+", "", m.group(1)))
            for word, key in _ORIENTATION_WORD_TO_KEY.items():
                if word in header:
                    orientations.add(key)

    for m in _EXPLICIT_PIXEL_RE.finditer(p_norm):
        pixels.add(re.sub(r"\s+", "", m.group(1)).lower())

    for rx in (_DIRECTIVE_BEFORE_RATIO_RE, _DIRECTIVE_AFTER_RATIO_RE):
        for m in rx.finditer(p_norm):
            ratios.add(re.sub(r"\s+", "", m.group(1)))

    for m in _DIRECTIVE_ORIENTATION_RE.finditer(p_norm):
        word = m.group(1) or m.group(2)
        if word and word in _ORIENTATION_WORD_TO_KEY:
            orientations.add(_ORIENTATION_WORD_TO_KEY[word])

    return {"ratios": ratios, "orientations": orientations, "pixels": pixels}


def normalize_and_validate_ratio(
    ratio_val: Any,
    *,
    card_type: str | None = None,
    prompt_text: str = "",
    split_needed: bool = False,
    field: str = "ratio",
) -> str:
    """规范化并严格校验卡片画幅，确保 ratio 字段、提示词画幅指令与生图尺寸一致。"""
    if not isinstance(ratio_val, str):
        raise AIValidationError(f"{field} 必须为字符串。", field=field)
    norm = re.sub(r"\s+", "", ratio_val.strip().replace("：", ":").replace("×", "x").replace("X", "x"))

    if card_type == "cover":
        if norm not in ALLOWED_COVER_RATIOS:
            raise AIValidationError(
                f"封面（cover）的 ratio 必须为 '2.35:1'（或横版母图 '16:9'/'3:2'），收到：{ratio_val!r}。",
                field=field,
            )
        if not split_needed and prompt_text:
            directives = _extract_canvas_directives(prompt_text)
            bad_pixels = directives["pixels"] - {"1536x1024"}
            bad_ratios = directives["ratios"] - {"2.35:1", "16:9", "3:2"}
            bad_orientations = directives["orientations"] - {"landscape"}
            if bad_pixels or bad_ratios or bad_orientations:
                raise AIValidationError(
                    "封面（cover）的提示词画幅指令必须为横版（2.35:1 安全区 / 16:9 或 1536x1024 母图），不能出现竖版或方形画幅指令。",
                    field=field,
                )
        return "2.35:1"

    if card_type == "comic":
        if norm != "1024x2320":
            raise AIValidationError(
                f"四格漫画（comic）的 ratio 必须为 '1024x2320'，收到：{ratio_val!r}。",
                field=field,
            )
        if not split_needed and prompt_text:
            directives = _extract_canvas_directives(prompt_text)
            bad_pixels = directives["pixels"] - {"1024x2320"}
            # 漫画提示词允许写「16:9 横格」，但不能写 3:2 / 1:1 / 2:3 / 4:3 画幅指令
            bad_ratios = directives["ratios"] - {"16:9"}
            if bad_pixels or bad_ratios:
                raise AIValidationError(
                    "四格漫画（comic）的提示词画幅指令必须为 1024x2320 单列四格，不能与单图画幅冲突。",
                    field=field,
                )
        return "1024x2320"

    if card_type in (VALID_CARD_TYPES - {"comic"}):
        if norm not in ALLOWED_BODY_RATIOS:
            raise AIValidationError(
                f"正文卡（{card_type}）的 ratio 仅允许 '3:2'（横版）、'1:1'（方形）或 '2:3'（竖版），收到：{ratio_val!r}。",
                field=field,
            )
        if not split_needed and prompt_text:
            directives = _extract_canvas_directives(prompt_text)
            expected_orient = _EXPECTED_BODY_ORIENTATION[norm]
            expected_pixel = _EXPECTED_BODY_PIXEL[norm]
            bad_ratios = {r for r in directives["ratios"] if r != norm}
            bad_orientations = {o for o in directives["orientations"] if o != expected_orient}
            bad_pixels = {p for p in directives["pixels"] if p != expected_pixel}
            if bad_ratios:
                raise AIValidationError(
                    f"ratio 为 '{norm}'，但 prompt 画幅指令中出现冲突比例 {sorted(bad_ratios)}，请保持首行画幅指令与 ratio 字段严格一致。",
                    field=field,
                )
            if bad_orientations:
                raise AIValidationError(
                    f"ratio 为 '{norm}'，但 prompt 画幅指令中的版式方向与该比例冲突，请保持一致。",
                    field=field,
                )
            if bad_pixels:
                raise AIValidationError(
                    f"ratio 为 '{norm}'（期望 {expected_pixel}），但 prompt 中出现冲突像素尺寸 {sorted(bad_pixels)}，请保持一致。",
                    field=field,
                )
        return norm

    if norm and norm not in (ALLOWED_BODY_RATIOS | ALLOWED_COVER_RATIOS | {"1024x2320"}):
        raise AIValidationError(
            f"不支持的画幅比例：{ratio_val!r}，请使用 '3:2'、'1:1'、'2:3'、'2.35:1' 或 '1024x2320'。",
            field=field,
        )
    return norm


def max_splits_for_cjk(cjk: int) -> int:
    """按原段汉字数计算单段允许拆分的最大段数（仅适用于普通正文与引用）。"""
    return max(4, min(12, math.ceil(max(0, int(cjk)) / 60)))


def _validate_warnings(data: dict[str, Any]) -> None:
    if "warnings" not in data or data["warnings"] is None:
        data["warnings"] = []
        return
    warns = data["warnings"]
    if not isinstance(warns, list) or any(not isinstance(w, str) for w in warns):
        raise AIValidationError("warnings 必须为字符串数组。", field="warnings")


def _validate_copy_pairs(copy_val: Any, *, field: str) -> list[list[str]]:
    if copy_val is None:
        return []
    if not isinstance(copy_val, list):
        raise AIValidationError(f"{field} 必须为 [[中文, 英文], ...] 二维字符串数组。", field=field)
    for idx, pair in enumerate(copy_val):
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not isinstance(pair[0], str)
            or not isinstance(pair[1], str)
        ):
            raise AIValidationError(
                f"{field}[{idx}] 必须为一对 [中文, 英文] 字符串数组。",
                field=field,
            )
    return copy_val


def _validate_str_list(val: Any, *, field: str) -> list[str]:
    if val is None:
        return []
    if not isinstance(val, list) or any(not isinstance(item, str) for item in val):
        raise AIValidationError(f"{field} 必须为字符串数组。", field=field)
    return val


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
                                "mode": {"type": "string", "enum": ["inline", "standalone"]},
                                "name": {"type": "string"},
                                "goal": {"type": "string"},
                                "roles": {"type": "array", "items": {"type": "string"}},
                                "copy": {
                                    "type": "array",
                                    "items": {"type": "array", "items": {"type": "string"}},
                                },
                            },
                            "required": ["type", "mode", "name", "goal", "roles", "copy"],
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

PLAN_REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["keep", "replace_groups"]},
        "groups": FULL_PLAN_SCHEMA["properties"]["groups"],
        "ratioReason": {"type": "string"},
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["action", "groups", "ratioReason", "warnings"],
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
    max_splits_by_id: dict[str, int] | None = None,
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AIValidationError("返回顶层必须为 JSON 对象。", field="root")
    for tf in ("titleZh", "titleEn"):
        if tf in data and data[tf] is not None and not isinstance(data[tf], str):
            raise AIValidationError(f"{tf} 必须为字符串。", field=tf)
    _validate_warnings(data)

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
        if not isinstance(kind, str) or kind not in {"heading", "paragraph", "blockquote", "elder", "robot", "protected"}:
            raise AIValidationError(f"blocks[{idx}].kind 非法：{kind}", field="blocks.kind")
        for lang_field in ("zh", "en"):
            val = blk.get(lang_field, "")
            if not isinstance(val, str):
                raise AIValidationError(f"blocks[{idx}].{lang_field} 必须为字符串。", field=f"blocks.{lang_field}")
        if "translated" in blk and not isinstance(blk["translated"], bool):
            raise AIValidationError(f"blocks[{idx}].translated 必须为布尔值。", field="blocks.translated")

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
            split_limit = max(4, int((max_splits_by_id or {}).get(sid, 4)))
            if counts[sid] > split_limit:
                raise AIValidationError(
                    f"段落 {sid} 拆分过多（超过 {split_limit} 段），请控制在 {split_limit} 段以内。",
                    field="blocks.sourceIds",
                )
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
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AIValidationError("返回顶层必须为 JSON 对象。", field="root")
    _validate_warnings(data)
    for opt_str_field in ("articleType", "headingReason", "ratioReason"):
        if opt_str_field in data and data[opt_str_field] is not None and not isinstance(data[opt_str_field], str):
            raise AIValidationError(f"{opt_str_field} 必须为字符串。", field=opt_str_field)

    # 兼容旧版规划结果。新请求由结构化输出强制选择一条。
    signature_id = data.setdefault("signatureId", "manuals")
    if not isinstance(signature_id, str) or signature_id not in hs.SIGNATURES:
        raise AIValidationError("请从 signatureOptions 选择有效的落款 ID。", field="signatureId")
    cover = data.get("cover")
    if not isinstance(cover, dict) or cover.get("type") != "cover":
        raise AIValidationError("cover 必须存在且 type 为 'cover'。", field="cover")
    if "goal" in cover and cover["goal"] is not None and not isinstance(cover["goal"], str):
        raise AIValidationError("cover.goal 必须为字符串。", field="cover.goal")
    cover_roles = _validate_str_list(cover.get("roles"), field="cover.roles")
    cover["roles"] = [r for r in cover_roles if r in available_roles]
    if "copy" in cover:
        cover["copy"] = _validate_copy_pairs(cover.get("copy"), field="cover.copy")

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
        if not isinstance(sids, list) or not sids or any(not isinstance(sid, str) for sid in sids):
            raise AIValidationError(f"groups[{g_idx}].sourceIds 必须是非空字符串数组。", field="groups.sourceIds")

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
            if "type" in grp or "goal" in grp:
                raise AIValidationError(
                    f"groups[{g_idx}] 缺少 cards 数组，请把卡片对象放入 cards 内，不要直接平铺在 groups 中。",
                    field="groups.cards",
                )
            raise AIValidationError(f"groups[{g_idx}].cards 至少包含一张卡片。", field="groups.cards")
        for c_idx, card in enumerate(cards):
            if not isinstance(card, dict):
                raise AIValidationError(f"groups[{g_idx}].cards[{c_idx}] 必须是对象。", field="groups.cards")
            ctype = card.get("type")
            if not isinstance(ctype, str) or ctype not in VALID_CARD_TYPES:
                raise AIValidationError(f"groups[{g_idx}].cards[{c_idx}].type 非法：{ctype}", field="groups.cards.type")
            raw_mode = card.get("mode")
            if raw_mode is None or (isinstance(raw_mode, str) and not raw_mode.strip()):
                card["mode"] = "inline"
                data.setdefault("_compatEvents", []).append(
                    f"groups[{g_idx}].cards[{c_idx}].mode_missing_defaulted_inline"
                )
            elif not isinstance(raw_mode, str) or raw_mode not in VALID_VISUAL_MODES:
                raise AIValidationError(
                    f"groups[{g_idx}].cards[{c_idx}].mode 非法：{raw_mode!r}，仅允许 'inline' 或 'standalone'。",
                    field="groups.cards.mode",
                )
            for str_f in ("name", "goal"):
                if str_f in card and card[str_f] is not None and not isinstance(card[str_f], str):
                    raise AIValidationError(
                        f"groups[{g_idx}].cards[{c_idx}].{str_f} 必须为字符串。",
                        field=f"groups.cards.{str_f}",
                    )
            card_roles = _validate_str_list(card.get("roles"), field="groups.cards.roles")
            bad_roles = [r for r in card_roles if r not in available_roles]
            if bad_roles:
                raise AIValidationError(
                    f"groups[{g_idx}].cards[{c_idx}].roles 包含未就绪或不在白名单的角色：{bad_roles}",
                    field="groups.cards.roles",
                )
            if "copy" in card:
                card["copy"] = _validate_copy_pairs(card.get("copy"), field="groups.cards.copy")

    # 复查提示：单组多卡与相邻无正文过渡的连续大图（含仅隔标题）均记入 warnings，不触发重试
    sid_to_group: dict[str, int] = {}
    group_has_after: dict[int, bool] = {}
    for g_idx, grp in enumerate(groups):
        after = grp.get("after") or []
        group_has_after[g_idx] = bool(after and after[0].strip())
        for sid in grp["sourceIds"]:
            sid_to_group[sid] = g_idx
        if len(grp["cards"]) >= 2:
            data.setdefault("warnings", []).append(
                f"图组 {g_idx + 1} 规划了 {len(grp['cards'])} 张卡片，请复查各图是否分别增加新信息并控制阅读高度。"
            )

    if len(groups) >= 2:
        struct_kind = {str(b.get("id")): str(b.get("kind")) for b in (structure or []) if isinstance(b, dict)}
        seen_groups: set[int] = set()
        prev_slot_state = "none"  # "none" | "text" | "group_no_after" | "group_with_after"
        has_adjacent_groups = False
        for nid in doc_node_order:
            if nid in sid_to_group:
                g_idx = sid_to_group[nid]
                if g_idx in seen_groups:
                    continue
                seen_groups.add(g_idx)
                if prev_slot_state == "group_no_after":
                    has_adjacent_groups = True
                    break
                prev_slot_state = "group_with_after" if group_has_after[g_idx] else "group_no_after"
            elif struct_kind.get(nid) in ("bilingualHeading", "horizontalRule"):
                # 章节标题与分隔线不打断连续大图判定（隔着标题的连续大图同样纳入复查）
                continue
            else:
                prev_slot_state = "text"
        if has_adjacent_groups:
            data.setdefault("warnings", []).append(
                "存在相邻配图组之间缺少正文过渡（直接相连或仅隔章节标题），建议复查是否需要缩小替换范围或改用 3:2 横图。"
            )

    if pair_cjk_map is not None:
        convertible_cjk = sum(max(0, int(pair_cjk_map.get(sid, 0))) for sid in ordered_pair_ids)
        total_body_cards = sum(len(grp["cards"]) for grp in groups)
        if not ordered_pair_ids or convertible_cjk <= 0:
            if total_body_cards == 0:
                data.setdefault("warnings", []).append("全文均为受保护块或无可转图中文内容，已跳过配图数量检查。")
        else:
            budget = compute_plan_budget(convertible_cjk)
            min_cards = int(budget["minBodyCards"])
            warn_ratio = float(budget["ratioWarnThreshold"])

            if total_body_cards == 0:
                raise AIValidationError(
                    f"当前稿件含 {convertible_cjk} 个可转图汉字（分档最少建议 {min_cards} 张正文配图），不能规划 0 张正文配图；"
                    "请挑选最能帮助理解的核心对照、流程或关系段落生成配图。",
                    field="groups",
                )
            if total_body_cards < min_cards:
                reason = str(data.get("ratioReason") or "").strip()
                if not reason:
                    raise AIValidationError(
                        f"正文配图张数低于篇幅下限（当前 {total_body_cards} 张，{convertible_cjk} 字分档最少 {min_cards} 张）。"
                        "请补充能帮助理解的配图，或在 ratioReason 中说明少图原因。",
                        field="ratioReason",
                    )
                data.setdefault("warnings", []).append(
                    f"正文配图 {total_body_cards} 张（低于 {convertible_cjk} 字分档下限 {min_cards} 张），少图依据：{reason}"
                )

            converted_cjk = sum(max(0, int(pair_cjk_map.get(sid, 0))) for sid in used_pairs)
            ratio = converted_cjk / convertible_cjk
            if ratio < warn_ratio:
                data.setdefault("warnings", []).append(
                    f"正文替换占比 {ratio:.0%}（低于 {warn_ratio:.0%} 提醒线，当前 {total_body_cards} 张正文卡），建议复查是否存在整屏纯文字区间。"
                )
    return data


def validate_plan_review(data: dict[str, Any]) -> dict[str, Any]:
    """校验条件复审返回对象的结构（不执行全文替换，仅校验 action / groups / ratioReason / warnings）。"""
    if not isinstance(data, dict):
        raise AIValidationError("复审返回顶层必须为 JSON 对象。", field="root")
    _validate_warnings(data)
    action = data.get("action")
    if action not in {"keep", "replace_groups"}:
        raise AIValidationError(f"复审 action 必须为 'keep' 或 'replace_groups'，收到：{action!r}。", field="action")
    ratio_reason = data.get("ratioReason", "")
    if ratio_reason is not None and not isinstance(ratio_reason, str):
        raise AIValidationError("ratioReason 必须为字符串。", field="ratioReason")
    data["ratioReason"] = (ratio_reason or "").strip()
    groups = data.get("groups")
    if not isinstance(groups, list):
        raise AIValidationError("复审 groups 必须为数组。", field="groups")
    if action == "replace_groups" and not groups:
        raise AIValidationError("action 为 replace_groups 时 groups 不能为空。", field="groups")
    return data


def validate_card_prompt(
    data: dict[str, Any],
    *,
    available_refs: set[str],
    card_type: str | None = None,
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AIValidationError("返回顶层必须为 JSON 对象。", field="root")
    _validate_warnings(data)
    for str_f in ("summary", "captionZh", "captionEn", "ratio", "prompt", "splitReason"):
        if str_f in data and data[str_f] is not None and not isinstance(data[str_f], str):
            raise AIValidationError(f"{str_f} 必须为字符串。", field=str_f)
    if "splitNeeded" in data and not isinstance(data["splitNeeded"], bool):
        raise AIValidationError("splitNeeded 必须为布尔值。", field="splitNeeded")
    if "copy" in data:
        data["copy"] = _validate_copy_pairs(data.get("copy"), field="copy")

    prompt_text = str(data.get("prompt") or "").strip()
    split_needed = bool(data.get("splitNeeded"))
    if not prompt_text and not split_needed:
        raise AIValidationError("splitNeeded 为 false 时 prompt 不能为空。", field="prompt")
    for phrase in FORBIDDEN_PROMPT_PHRASES:
        if phrase in prompt_text:
            raise AIValidationError(f"prompt 中禁止出现「{phrase}」，请把约束直接写入提示词本身。", field="prompt")
    if not split_needed or str(data.get("ratio") or "").strip():
        data["ratio"] = normalize_and_validate_ratio(
            data.get("ratio") or "",
            card_type=card_type,
            prompt_text=prompt_text,
            split_needed=split_needed,
            field="ratio",
        )
    ref_ids = _validate_str_list(data.get("refIds"), field="refIds")
    invalid_refs = [r for r in ref_ids if r not in available_refs]
    if invalid_refs:
        raise AIValidationError(f"refIds 包含不存在或不在白名单的参考图：{invalid_refs}", field="refIds")
    return data


def validate_card_revise(
    data: dict[str, Any],
    *,
    expected_target_id: str,
    available_refs: set[str],
    expected_card_type: str | None = None,
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AIValidationError("返回顶层必须为 JSON 对象。", field="root")
    _validate_warnings(data)
    if "changeSummary" in data and data["changeSummary"] is not None and not isinstance(data["changeSummary"], str):
        raise AIValidationError("changeSummary 必须为字符串。", field="changeSummary")
    if data.get("targetId") != expected_target_id:
        raise AIValidationError(
            f"targetId 不匹配（期望 {expected_target_id}，实际 {data.get('targetId')}）。",
            field="targetId",
        )
    rep = data.get("replacement")
    if rep is not None:
        if not isinstance(rep, dict):
            raise AIValidationError("replacement 必须为对象或 null。", field="replacement")
        ctype = rep.get("cardType")
        if ctype is not None and (not isinstance(ctype, str) or ctype not in (VALID_CARD_TYPES | {"cover"})):
            raise AIValidationError(f"replacement.cardType 非法：{ctype}", field="replacement.cardType")
        if expected_card_type == "cover" and ctype != "cover":
            raise AIValidationError("封面卡片修改后 cardType 必须保持为 'cover'。", field="replacement.cardType")
        if expected_card_type and expected_card_type != "cover" and ctype == "cover":
            raise AIValidationError("正文卡片修改后不能改为封面（cover）。", field="replacement.cardType")
        validated_rep = validate_card_prompt(
            {
                "summary": rep.get("summary", ""),
                "captionZh": rep.get("captionZh", ""),
                "captionEn": rep.get("captionEn", ""),
                "ratio": rep.get("ratio", ""),
                "prompt": rep.get("prompt", ""),
                "refIds": rep.get("refIds", []),
                "copy": rep.get("copy", []),
                "splitNeeded": rep.get("splitNeeded", False),
            },
            available_refs=available_refs,
            card_type=ctype or expected_card_type,
        )
        rep["ratio"] = validated_rep["ratio"]
    return data
