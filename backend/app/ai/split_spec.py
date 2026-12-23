"""M2 分区生图（zh_then_en）共享事实蓝图、确定性指纹、双提示词/单语修订与表格列表补译校验模块。

严格对齐 docs/m2-split-prompt-and-schema-spec.md 契约：
- 确定性哈希 H(obj)：仅允许 dict/list/str/int/bool/None，拒绝 float/NaN
- 共享事实蓝图（fact_manifest_json）Schema、锁定校验、数量/单位/字段名保真与交叉检查
- 纯中文 / 纯英文双提示词首行画幅与末行 文案=/Copy= 契约、语言纯净度检查
- 单语局部修订（card_revise_split）校验，严禁 splitNeeded 或越权字段
- 表格/列表稳定 ID、源指纹、多段/嵌套列表拒截断检测与不可碰撞 token 保护/恢复
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from collections import Counter
from typing import Any

from ..config import IP_ASSET_WHITELIST, IP_ROOT

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_./:-]*")
_FID_RE = re.compile(r"^F[1-9][0-9]*$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_URL_RE = re.compile(r"https?://[^\s<>\"')\]）]+", re.I)
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9]*(?:\s[^<>]*)?/?>")
# 匹配带比较符、区间或正负号的数值字面量（如 >=0.50, -0.50, 001, 35%, 10~20）
_NUM_LITERAL_RE = re.compile(r"(?:<=|>=|!=|==|<|>|≤|≥|±)?[-+]?\d+(?:\.\d+)?%?")
# 技术字段/代码标识符（如 MSH-9, PID.3, order_id, HTTP_500, /api/v1/x, HL7v2）
_TECH_IDENT_RE = re.compile(
    r"(?:`([^`\n]+)`)"
    r"|\b([A-Z]{2,}[A-Z0-9]*(?:[-_.][A-Za-z0-9]+)+)\b"
    r"|\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b"
    r"|\b([a-z]+[A-Z][A-Za-z0-9]*)\b"
)

VALID_BODY_CARD_TYPES = {"info", "compare", "flow", "checklist", "scene", "comic"}
VALID_STANDARD_RATIOS = {"3:2", "1:1", "2:3"}
VALID_ALL_RATIOS = {"3:2", "1:1", "2:3", "1024x2320"}
VALID_ROLES = {"elder", "robot"}
VALID_PANEL_SPEAKERS = {"elder", "robot", "narrator", "silent"}

RATIO_FIRST_LINE_ZH: dict[str, str] = {
    "3:2": "画幅 3:2 横版",
    "1:1": "画幅 1:1 方形",
    "2:3": "画幅 2:3 竖版",
    "1024x2320": "画幅 1024x2320 单列四格",
}
RATIO_FIRST_LINE_EN: dict[str, str] = {
    "3:2": "Canvas 3:2 landscape",
    "1:1": "Canvas 1:1 square",
    "2:3": "Canvas 2:3 portrait",
    "1024x2320": "Canvas 1024x2320 four stacked panels",
}

# 显式中文单位 <-> 英文单位词表（严格同量纲等价，拆开 bps/Kbps/Mbps/Gbps 与 KB/KiB 等不同量级）
UNIT_EQUIV_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"ms", "millisecond", "milliseconds", "毫秒"}),
    frozenset({"s", "sec", "secs", "second", "seconds", "秒", "秒钟"}),
    frozenset({"min", "mins", "minute", "minutes", "分钟", "分"}),
    frozenset({"h", "hr", "hrs", "hour", "hours", "小时", "时"}),
    frozenset({"d", "day", "days", "天", "日"}),
    frozenset({"yr", "yrs", "year", "years", "年"}),
    frozenset({"month", "months", "个月"}),
    frozenset({"km", "kilometer", "kilometers", "kilometre", "kilometres", "千米", "公里"}),
    frozenset({"m", "meter", "meters", "metre", "metres", "米"}),
    frozenset({"px", "pixel", "pixels", "像素"}),
    frozenset({"%", "％", "percent", "百分比", "百分号"}),
    frozenset({"B", "byte", "bytes", "字节"}),
    frozenset({"KB", "千字节"}),
    frozenset({"KiB"}),
    frozenset({"MB", "兆字节"}),
    frozenset({"MiB"}),
    frozenset({"GB"}),
    frozenset({"GiB"}),
    frozenset({"TB"}),
    frozenset({"TiB"}),
    frozenset({"Hz", "赫兹"}),
    frozenset({"kHz", "千赫"}),
    frozenset({"bps"}),
    frozenset({"Kbps"}),
    frozenset({"Mbps"}),
    frozenset({"Gbps"}),
    frozenset({"次", "time", "times"}),
    frozenset({"条", "row", "rows", "record", "records", "item", "items", "entry", "entries"}),
    frozenset({"张", "card", "cards", "image", "images"}),
    frozenset({"个", "step", "steps", "node", "nodes", "item", "items"}),
    frozenset({"端口", "port", "ports"}),
    frozenset({"℃", "°C", "摄氏度"}),
)

COMMON_ALLOWED_ZH_LATIN: frozenset[str] = frozenset(
    {
        "HIT", "HIS", "LIS", "RIS", "PACS", "EMR", "EHR", "CDR", "HL7", "FHIR", "DICOM",
        "IHE", "CDA", "API", "REST", "SOAP", "SQL", "NoSQL", "JSON", "XML", "CSV", "HTTP",
        "HTTPS", "TCP", "UDP", "IP", "DNS", "VPN", "TLS", "SSL", "SSH", "FTP", "SFTP",
        "ACK", "NACK", "NAK", "MSH", "PID", "PV1", "ORC", "OBR", "OBX", "ADT", "ORM", "ORU",
        "CPU", "GPU", "RAM", "IO", "I/O", "DB", "ID", "UID", "UUID", "URL", "URI", "UI",
        "UX", "IT", "AI", "LLM", "OCR", "PDF", "PNG", "JPG", "JPEG", "UTF-8", "GBK",
        "ASCII", "MLLP", "MQ", "RPC", "CDC", "ETL", "SLA", "QPS", "TPS", "RTT", "TTL",
        "ms", "s", "min", "h", "px", "KB", "MB", "GB", "TB", "Hz", "OK", "NG", "VS", "vs",
    }
)


class SplitValidationError(ValueError):
    """M2 结构/事实/语言校验异常，携带可定位上下文。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "SPLIT_VALIDATION_FAILED",
        card_id: str | None = None,
        node_id: str | None = None,
        image_language: str | None = None,
        field_path: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.card_id = card_id
        self.node_id = node_id
        self.image_language = image_language
        self.field_path = field_path

    def to_detail(self) -> dict[str, Any]:
        detail: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.card_id:
            detail["cardId"] = self.card_id
        if self.node_id:
            detail["nodeId"] = self.node_id
        if self.image_language:
            detail["imageLanguage"] = self.image_language
        if self.field_path:
            detail["fieldPath"] = self.field_path
        return detail


# ---------------------------------------------------------------------------
# 确定性规范化哈希 H(obj)（§1.2）
# ---------------------------------------------------------------------------


def _assert_canonical_json_value(val: Any, path: str = "$") -> None:
    if val is None or isinstance(val, (bool, str)):
        return
    if isinstance(val, int):
        return
    if isinstance(val, float):
        raise SplitValidationError(f"确定性哈希输入禁止浮点数：{path}", code="CANONICAL_HASH_INVALID", field_path=path)
    if isinstance(val, list):
        for i, item in enumerate(val):
            _assert_canonical_json_value(item, f"{path}[{i}]")
        return
    if isinstance(val, dict):
        for k, v in val.items():
            if not isinstance(k, str):
                raise SplitValidationError(f"确定性哈希对象键必须为字符串：{path}", code="CANONICAL_HASH_INVALID", field_path=path)
            _assert_canonical_json_value(v, f"{path}.{k}")
        return
    raise SplitValidationError(
        f"确定性哈希遇到不支持的类型 {type(val).__name__}：{path}",
        code="CANONICAL_HASH_INVALID",
        field_path=path,
    )


def canonical_hash(obj: Any) -> str:
    """规范 §1.2 定义的 H(obj) = sha256(compact sorted UTF-8 JSON)。"""
    _assert_canonical_json_value(obj)
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def resolve_locked_refs(raw_ref_ids: list[str] | None, *, card_id: str | None = None) -> tuple[list[str], list[dict[str, str]]]:
    """按规范 §1.2 锁定有序正文角色列表及其原文件字节 SHA-256；缺失时绝不静默替换，直接报 IP_REF_MISSING。"""
    cleaned: list[str] = []
    for rid in (raw_ref_ids or []):
        r = str(rid).strip()
        if r in VALID_ROLES and r not in cleaned:
            cleaned.append(r)

    if not cleaned:
        for fallback_role in ("robot", "elder"):
            meta = IP_ASSET_WHITELIST.get(fallback_role)
            if meta and (IP_ROOT / meta["filename"]).is_file():
                cleaned = [fallback_role]
                break
        if not cleaned:
            raise SplitValidationError(
                "缺少可用的角色参考图（robot / elder 均不存在），无法锁定双图角色。",
                code="IP_REF_MISSING",
                card_id=card_id,
                field_path="locks.refIds",
            )

    refs_with_hash: list[dict[str, str]] = []
    for rid in cleaned:
        meta = IP_ASSET_WHITELIST.get(rid)
        if not meta:
            raise SplitValidationError(
                f"角色参考图 {rid} 不在白名单内。",
                code="IP_REF_MISSING",
                card_id=card_id,
                field_path="locks.refIds",
            )
        path = IP_ROOT / meta["filename"]
        if not path.is_file():
            raise SplitValidationError(
                f"服务端缺少角色参考图文件：{meta['filename']}（{rid}）。",
                code="IP_REF_MISSING",
                card_id=card_id,
                field_path="locks.refIds",
            )
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        refs_with_hash.append({"id": rid, "sha256": digest})
    return cleaned, refs_with_hash


def extract_source_pairs_projection(
    source_pair_ids: list[str],
    source_nodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """按 source_pair_ids 顺序投影源段为 [{pairId, tag, zh, en}]。"""
    nodes_by_pid: dict[str, dict[str, Any]] = {}
    for node in source_nodes:
        attrs = node.get("attrs") or {}
        pid = str(attrs.get("pairId") or "")
        if pid:
            nodes_by_pid[pid] = node

    pairs: list[dict[str, Any]] = []
    for pid in source_pair_ids:
        node = nodes_by_pid.get(str(pid))
        if not node:
            continue
        attrs = node.get("attrs") or {}
        tag = str(attrs.get("tag") or "p")
        children = node.get("content") or []
        zh_child = next((c for c in children if c.get("type") == "zhParagraph"), None)
        en_child = next((c for c in children if c.get("type") == "enParagraph"), None)
        zh_nodes = list((zh_child.get("content") or []) if isinstance(zh_child, dict) else [])
        en_nodes = list((en_child.get("content") or []) if isinstance(en_child, dict) else [])
        pairs.append({"pairId": str(pid), "tag": tag, "zh": zh_nodes, "en": en_nodes})
    return pairs


def compute_card_source_hash(
    *,
    card_id: str,
    group_id: str,
    pairs: list[dict[str, Any]],
    after_zh: str,
    after_en: str,
    card_type: str,
    visual_mode: str | None,
    goal: str,
    locks: dict[str, Any],
    refs: list[dict[str, str]],
) -> str:
    return canonical_hash(
        {
            "cardId": card_id,
            "groupId": group_id,
            "pairs": pairs,
            "after": [after_zh, after_en],
            "cardType": card_type,
            "visualMode": visual_mode,
            "goal": goal,
            "locks": locks,
            "refs": refs,
        }
    )


def compute_manifest_fingerprint(source_hash: str, blueprint: dict[str, Any]) -> str:
    return canonical_hash(
        {
            "schemaVersion": 1,
            "sourceHash": source_hash,
            "blueprint": blueprint,
        }
    )


def build_stored_fact_manifest(source_hash: str, blueprint: dict[str, Any]) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "sourceHash": source_hash,
        "fingerprint": compute_manifest_fingerprint(source_hash, blueprint),
        "blueprint": blueprint,
    }


# ---------------------------------------------------------------------------
# 简化 OpenAI Structured Outputs Schema（网关侧结构约束；服务端另做完整强校验）
# ---------------------------------------------------------------------------

_LINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["factId", "text"],
    "properties": {
        "factId": {"type": "string"},
        "text": {"type": "string"},
    },
}

_BLUEPRINT_API_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["cardType", "visualMode", "ratio", "refIds", "facts", "steps", "exceptions", "panels"],
    "properties": {
        "cardType": {"type": "string", "enum": ["info", "compare", "flow", "checklist", "scene", "comic"]},
        "visualMode": {"type": ["string", "null"], "enum": ["inline", "standalone", None]},
        "ratio": {"type": "string", "enum": ["3:2", "1:1", "2:3", "1024x2320"]},
        "refIds": {"type": "array", "items": {"type": "string", "enum": ["elder", "robot"]}},
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "sourcePairId", "sourceQuote", "claimZh", "claimEn", "quantities", "fieldNames"],
                "properties": {
                    "id": {"type": "string"},
                    "sourcePairId": {"type": "string"},
                    "sourceQuote": {"type": "string"},
                    "claimZh": {"type": "string"},
                    "claimEn": {"type": "string"},
                    "quantities": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["value", "unit"],
                            "properties": {
                                "value": {"type": "string"},
                                "unit": {"type": "string"},
                            },
                        },
                    },
                    "fieldNames": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "steps": {"type": "array", "items": {"type": "string"}},
        "exceptions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["whenId", "thenId"],
                "properties": {
                    "whenId": {"type": "string"},
                    "thenId": {"type": "string"},
                },
            },
        },
        "panels": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["index", "speaker", "factIds"],
                "properties": {
                    "index": {"type": "integer"},
                    "speaker": {"type": "string", "enum": ["elder", "robot", "narrator", "silent"]},
                    "factIds": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}

PREPARE_SPLIT_API_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["blueprint", "copyZh", "copyEn", "promptZh", "promptEn"],
    "properties": {
        "blueprint": _BLUEPRINT_API_SCHEMA,
        "copyZh": {"type": "array", "items": _LINE_SCHEMA},
        "copyEn": {"type": "array", "items": _LINE_SCHEMA},
        "promptZh": {"type": "string"},
        "promptEn": {"type": "string"},
    },
}

REVISE_SPLIT_API_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["cardId", "imageLanguage", "copy", "prompt"],
    "properties": {
        "cardId": {"type": "string"},
        "imageLanguage": {"type": "string", "enum": ["zh", "en"]},
        "copy": {"type": "array", "items": _LINE_SCHEMA},
        "prompt": {"type": "string"},
    },
}

TRANSLATE_BLOCKS_API_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["blocks"],
    "properties": {
        "blocks": {
            "type": "array",
            "items": {
                "anyOf": [
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id", "type", "sourceHash", "headersEn", "rowsEn"],
                        "properties": {
                            "id": {"type": "string"},
                            "type": {"type": "string", "enum": ["protectedTable"]},
                            "sourceHash": {"type": "string"},
                            "headersEn": {"type": "array", "items": {"type": "string"}},
                            "rowsEn": {
                                "type": "array",
                                "items": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id", "type", "sourceHash", "start", "enItems"],
                        "properties": {
                            "id": {"type": "string"},
                            "type": {"type": "string", "enum": ["bulletList", "orderedList"]},
                            "sourceHash": {"type": "string"},
                            "start": {"type": ["integer", "null"]},
                            "enItems": {
                                "type": "array",
                                "items": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                ]
            },
        }
    },
}


# ---------------------------------------------------------------------------
# 内部辅助函数：行内文本、字段提取、单位与数值核查
# ---------------------------------------------------------------------------


def inline_nodes_plain_text(nodes: list[dict[str, Any]] | None) -> str:
    parts: list[str] = []
    for n in (nodes or []):
        ntype = n.get("type")
        if ntype == "text":
            parts.append(str(n.get("text") or ""))
        elif ntype == "hardBreak":
            parts.append("\n")
        elif isinstance(n.get("content"), list):
            parts.append(inline_nodes_plain_text(n["content"]))
    return "".join(parts)


def _extract_code_inline_texts(nodes: list[dict[str, Any]] | None) -> set[str]:
    found: set[str] = set()
    for n in (nodes or []):
        if n.get("type") == "text":
            marks = n.get("marks") or []
            if any(isinstance(m, dict) and m.get("type") == "code" for m in marks):
                txt = str(n.get("text") or "").strip()
                if txt:
                    found.add(txt)
        elif isinstance(n.get("content"), list):
            found |= _extract_code_inline_texts(n["content"])
    return found


def _extract_tech_identifiers_from_text(text: str) -> set[str]:
    out: set[str] = set()
    for m in _TECH_IDENT_RE.finditer(text):
        tok = next((g for g in m.groups() if g), "")
        if tok:
            out.add(tok)
    return out


def _require_exact_keys(
    obj: Any,
    expected: set[str],
    *,
    field_path: str,
    card_id: str | None = None,
    node_id: str | None = None,
    image_language: str | None = None,
    code: str = "SCHEMA_VALIDATION_FAILED",
) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise SplitValidationError(
            f"{field_path} 必须为 JSON 对象。",
            code=code,
            card_id=card_id,
            node_id=node_id,
            image_language=image_language,
            field_path=field_path,
        )
    actual = set(obj.keys())
    extra = sorted(actual - expected)
    missing = sorted(expected - actual)
    if extra:
        raise SplitValidationError(
            f"{field_path} 包含未允许的未知字段：{', '.join(extra)}",
            code=code,
            card_id=card_id,
            node_id=node_id,
            image_language=image_language,
            field_path=f"{field_path}.{extra[0]}",
        )
    if missing:
        raise SplitValidationError(
            f"{field_path} 缺少必填字段：{', '.join(missing)}",
            code=code,
            card_id=card_id,
            node_id=node_id,
            image_language=image_language,
            field_path=f"{field_path}.{missing[0]}",
        )
    return obj


def _require_non_blank_str(
    val: Any,
    *,
    field_path: str,
    card_id: str | None = None,
    node_id: str | None = None,
    image_language: str | None = None,
    code: str = "SCHEMA_VALIDATION_FAILED",
) -> str:
    if not isinstance(val, str) or not val.strip():
        raise SplitValidationError(
            f"{field_path} 必须为非空字符串。",
            code=code,
            card_id=card_id,
            node_id=node_id,
            image_language=image_language,
            field_path=field_path,
        )
    return val


# ---------------------------------------------------------------------------
# 受限跨语言数量/单位/月份短语绑定匹配（§1 P0 校验核心）
# ---------------------------------------------------------------------------

_UNIT_SPECS: tuple[dict[str, Any], ...] = (
    # 时间单位（自然量词场景允许 1-10 数词别名）
    {"key": "minute", "dim": "time", "natural": True, "zh": ("分钟", "分"), "en_words": ("minutes", "minute", "mins", "min"), "en_abbr": ("mins", "min"), "en_symbols": ()},
    {"key": "hour", "dim": "time", "natural": True, "zh": ("小时", "时"), "en_words": ("hours", "hour", "hrs", "hr"), "en_abbr": ("hrs", "hr"), "en_symbols": ("h",)},
    {"key": "second", "dim": "time", "natural": True, "zh": ("秒钟", "秒"), "en_words": ("seconds", "second", "secs", "sec"), "en_abbr": ("secs", "sec"), "en_symbols": ("s",)},
    {"key": "day", "dim": "time", "natural": True, "zh": ("天", "日"), "en_words": ("days", "day"), "en_abbr": (), "en_symbols": ("d",)},
    {"key": "year", "dim": "time", "natural": True, "zh": ("年",), "en_words": ("years", "year", "yrs", "yr"), "en_abbr": ("yrs", "yr"), "en_symbols": ()},
    {"key": "month_duration", "dim": "time", "natural": True, "zh": ("个月",), "en_words": ("months", "month"), "en_abbr": (), "en_symbols": ()},
    # 技术单位（严禁跨量级换算，严禁数词别名，ASCII 符号严格区分大小写）
    {"key": "ms", "dim": "time", "natural": False, "zh": ("毫秒",), "en_words": ("milliseconds", "millisecond"), "en_abbr": (), "en_symbols": ("ms",)},
    {"key": "km", "dim": "length", "natural": False, "zh": ("千米", "公里"), "en_words": ("kilometers", "kilometer", "kilometres", "kilometre"), "en_abbr": (), "en_symbols": ("km",)},
    {"key": "m", "dim": "length", "natural": False, "zh": ("米",), "en_words": ("meters", "meter", "metres", "metre"), "en_abbr": (), "en_symbols": ("m",)},
    {"key": "px", "dim": "pixel", "natural": False, "zh": ("像素",), "en_words": ("pixels", "pixel"), "en_abbr": (), "en_symbols": ("px",)},
    {"key": "percent", "dim": "percent", "natural": False, "zh": ("百分比", "百分号", "%", "％"), "en_words": ("percent",), "en_abbr": (), "en_symbols": ("%", "％")},
    {"key": "byte", "dim": "data", "natural": False, "zh": ("字节",), "en_words": ("bytes", "byte"), "en_abbr": (), "en_symbols": ("B",)},
    {"key": "KB", "dim": "data", "natural": False, "zh": ("千字节",), "en_words": (), "en_abbr": (), "en_symbols": ("KB",)},
    {"key": "KiB", "dim": "data", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("KiB",)},
    {"key": "MB", "dim": "data", "natural": False, "zh": ("兆字节",), "en_words": (), "en_abbr": (), "en_symbols": ("MB",)},
    {"key": "MiB", "dim": "data", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("MiB",)},
    {"key": "GB", "dim": "data", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("GB",)},
    {"key": "GiB", "dim": "data", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("GiB",)},
    {"key": "TB", "dim": "data", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("TB",)},
    {"key": "TiB", "dim": "data", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("TiB",)},
    {"key": "Hz", "dim": "freq", "natural": False, "zh": ("赫兹",), "en_words": (), "en_abbr": (), "en_symbols": ("Hz",)},
    {"key": "kHz", "dim": "freq", "natural": False, "zh": ("千赫",), "en_words": (), "en_abbr": (), "en_symbols": ("kHz",)},
    {"key": "bps", "dim": "rate", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("bps",)},
    {"key": "Kbps", "dim": "rate", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("Kbps",)},
    {"key": "Mbps", "dim": "rate", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("Mbps",)},
    {"key": "Gbps", "dim": "rate", "natural": False, "zh": (), "en_words": (), "en_abbr": (), "en_symbols": ("Gbps",)},
    {"key": "celsius", "dim": "temp", "natural": False, "zh": ("摄氏度", "℃", "°C"), "en_words": (), "en_abbr": (), "en_symbols": ("℃", "°C")},
    # 自然计数单位（允许 1-10 数词别名；端口保持严格逐字）
    {"key": "times", "dim": "count_times", "natural": True, "zh": ("次",), "en_words": ("times", "time"), "en_abbr": (), "en_symbols": ()},
    {"key": "rows", "dim": "count_rows", "natural": True, "zh": ("条",), "en_words": ("records", "record", "entries", "entry", "items", "item", "rows", "row"), "en_abbr": (), "en_symbols": ()},
    {"key": "cards", "dim": "count_cards", "natural": True, "zh": ("张",), "en_words": ("images", "image", "cards", "card"), "en_abbr": (), "en_symbols": ()},
    {"key": "steps", "dim": "count_steps", "natural": True, "zh": ("个",), "en_words": ("steps", "step", "nodes", "node", "items", "item"), "en_abbr": (), "en_symbols": ()},
    {"key": "ports", "dim": "port", "natural": False, "zh": ("端口",), "en_words": ("ports", "port"), "en_abbr": (), "en_symbols": ()},
)

_CALENDAR_MONTHS: dict[int, dict[str, Any]] = {
    1: {"zh_num": ("一",), "en_full": ("January",), "en_abbr": ("Jan",)},
    2: {"zh_num": ("二",), "en_full": ("February",), "en_abbr": ("Feb",)},
    3: {"zh_num": ("三",), "en_full": ("March",), "en_abbr": ("Mar",)},
    4: {"zh_num": ("四",), "en_full": ("April",), "en_abbr": ("Apr",)},
    5: {"zh_num": ("五",), "en_full": ("May",), "en_abbr": ()},
    6: {"zh_num": ("六",), "en_full": ("June",), "en_abbr": ("Jun",)},
    7: {"zh_num": ("七",), "en_full": ("July",), "en_abbr": ("Jul",)},
    8: {"zh_num": ("八",), "en_full": ("August",), "en_abbr": ("Aug",)},
    9: {"zh_num": ("九",), "en_full": ("September",), "en_abbr": ("Sept", "Sep")},
    10: {"zh_num": ("十",), "en_full": ("October",), "en_abbr": ("Oct",)},
    11: {"zh_num": ("十一",), "en_full": ("November",), "en_abbr": ("Nov",)},
    12: {"zh_num": ("十二",), "en_full": ("December",), "en_abbr": ("Dec",)},
}

_NATURAL_NUM_1_10: dict[int, dict[str, tuple[str, ...]]] = {
    1: {"zh": ("1", "一"), "en": ("1", "one")},
    2: {"zh": ("2", "二", "两"), "en": ("2", "two")},
    3: {"zh": ("3", "三"), "en": ("3", "three")},
    4: {"zh": ("4", "四"), "en": ("4", "four")},
    5: {"zh": ("5", "五"), "en": ("5", "five")},
    6: {"zh": ("6", "六"), "en": ("6", "six")},
    7: {"zh": ("7", "七"), "en": ("7", "seven")},
    8: {"zh": ("8", "八"), "en": ("8", "eight")},
    9: {"zh": ("9", "九"), "en": ("9", "nine")},
    10: {"zh": ("10", "十"), "en": ("10", "ten")},
}

_ZH_MONTH_TO_IDX: dict[str, int] = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12,
}
_EN_MONTH_LOWER_TO_IDX: dict[str, int] = {}
for _m_idx, _m_info in _CALENDAR_MONTHS.items():
    for _tok in (*_m_info["en_full"], *_m_info["en_abbr"]):
        _EN_MONTH_LOWER_TO_IDX[_tok.lower()] = _m_idx

_ZH_NAT_TO_INT: dict[str, int] = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_EN_NAT_TO_INT: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

_MAY_MODAL_FOLLOW_RE = re.compile(
    r"^\s+(?:be|have|not|also|still|cause|lead|trigger|fail|need|require|occur|happen|"
    r"result|show|display|appear|include|contain|affect|impact|exceed|drop|delay|drift|"
    r"lose|skip|block|retry|change|vary|differ|break|stop|start|run|take|use|get|make|keep)\b",
    re.I,
)


def _lookup_unit_spec(unit: str) -> dict[str, Any] | None:
    u = unit.strip()
    if not u:
        return None
    u_no_dot = u[:-1] if u.endswith(".") and len(u) > 1 else u
    u_lower = u_no_dot.lower()
    # 先精确匹配中文与大小写敏感技术符号（防止 "M"/"S"/"B" 误落入词形或不同量级）
    for spec in _UNIT_SPECS:
        if u in spec["zh"] or u in spec["en_symbols"]:
            return spec
    # 再忽略大小写匹配英文自然词形单位
    for spec in _UNIT_SPECS:
        if u_lower in spec["en_words"]:
            return spec
    return None


def _parse_natural_int_1_to_10(val: str) -> int | None:
    v = val.strip()
    if re.fullmatch(r"(?:[1-9]|10)", v):
        return int(v)
    if v in _ZH_NAT_TO_INT:
        return _ZH_NAT_TO_INT[v]
    vl = v.lower()
    if vl in _EN_NAT_TO_INT:
        return _EN_NAT_TO_INT[vl]
    return None


def _parse_month_index(val: str, unit: str, *, context_text: str = "") -> int | None:
    """判断 quantity 是否为日历月份（1..12），避免把「11 个月」「持续 11 月」等时长混入日历分支。"""
    v = val.strip()
    u = unit.strip()
    if not v:
        return None
    # 明确时长单位绝不走日历月份
    if u in {"个月", "month", "months", "Month", "Months"}:
        return None

    m_idx: int | None = None
    if u == "月":
        if re.fullmatch(r"(?:[1-9]|1[0-2])", v):
            m_idx = int(v)
        elif v in _ZH_MONTH_TO_IDX:
            m_idx = _ZH_MONTH_TO_IDX[v]
        else:
            return None
        # 上下文歧义消解：如「持续 11 月」「11 个月」「11 months」视为时长而非日历月份
        if context_text:
            zh_num = _CALENDAR_MONTHS[m_idx]["zh_num"][0]
            en_nat = _NATURAL_NUM_1_10.get(m_idx, {}).get("en", (str(m_idx),))
            val_zh_pat = rf"(?:{m_idx}|{zh_num})"
            val_en_pat = "|".join(re.escape(x) for x in en_nat)
            has_dur_ctx = bool(
                re.search(rf"(?:持续|长达|为期|连续|满|共)\s*{val_zh_pat}\s*月", context_text)
                or re.search(rf"(?<![0-9.]){val_zh_pat}\s*个月", context_text)
                or re.search(rf"(?<![A-Za-z0-9.])(?:{val_en_pat})(?:[ \t]+|[-\u2010\u2011])months?(?![A-Za-z])", context_text, re.I)
            )
            if has_dur_ctx:
                en_names = (*_CALENDAR_MONTHS[m_idx]["en_full"], *_CALENDAR_MONTHS[m_idx]["en_abbr"])
                has_cal_en = any(
                    re.search(rf"(?<![A-Za-z]){re.escape(nm)}\.?(?![A-Za-z])", context_text, 0 if nm == "May" else re.I)
                    for nm in en_names
                )
                # 仅在有明确时长语境且无日历月份语境时判定为时长
                if not has_cal_en:
                    return None
        return m_idx

    if u == "":
        # 允许 value 自带月份完整表达（如 "11月"、"十一月"、"November"、"Nov."）
        m_zh = re.fullmatch(r"([1-9]|1[0-2]|十一|十二|[一二三四五六七八九十])\s*月", v)
        if m_zh:
            inner = m_zh.group(1)
            return int(inner) if inner.isdigit() else _ZH_MONTH_TO_IDX.get(inner)
        v_clean = v[:-1] if v.endswith(".") else v
        if v_clean.lower() in _EN_MONTH_LOWER_TO_IDX:
            # 防止小写情态动词 "may" 当成五月
            if v_clean.lower() == "may" and v_clean != "May":
                return None
            return _EN_MONTH_LOWER_TO_IDX[v_clean.lower()]
    return None


def _value_present_verbatim(val: str, text: str) -> bool:
    """严格检查原始数值字面量（防止 0.50 被改成 0.5 或 001 被改成 1）。"""
    v = val.strip()
    if not v:
        return True
    starts_with_sign_or_cmp = bool(re.match(r"^(?:<=|>=|!=|==|<|>|≤|≥|±|[-+])", v))
    left = r"(?<![0-9.\-+<>=!≤≥±])" if starts_with_sign_or_cmp else r"(?<![0-9.\-+~～])"
    pattern = left + re.escape(v) + r"(?![0-9.])"
    return bool(re.search(pattern, text))


def _find_calendar_month_spans(month_idx: int, text: str, lang: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    info = _CALENDAR_MONTHS[month_idx]
    if lang == "zh":
        # 阿拉伯数字月份（禁止命中 2024-11-01 或 11个月 或 持续11月）
        num_re = re.compile(
            rf"(?<![0-9.\-+~～])(?<!持续)(?<!长达)(?<!为期){month_idx}[ \t]*月(?!份?个)"
        )
        for m in num_re.finditer(text):
            # 再核对前面没有 "持续 " 带空格
            prefix_slice = text[max(0, m.start() - 4) : m.start()]
            if re.search(r"(?:持续|长达|为期|连续)\s*$", prefix_slice):
                continue
            spans.append((m.start(), m.end()))
        for zh_n in info["zh_num"]:
            zh_re = re.compile(rf"(?<![一二三四五六七八九十百千万零两0-9]){re.escape(zh_n)}[ \t]*月")
            for m in zh_re.finditer(text):
                prefix_slice = text[max(0, m.start() - 4) : m.start()]
                if re.search(r"(?:持续|长达|为期|连续)\s*$", prefix_slice):
                    continue
                spans.append((m.start(), m.end()))
    else:
        for full_name in info["en_full"]:
            if full_name == "May":
                # 仅接受大写 May，并排除情态动词用法（如 "May be delayed"）
                pat = re.compile(r"(?<![A-Za-z])May(?![A-Za-z])")
                for m in pat.finditer(text):
                    if _MAY_MODAL_FOLLOW_RE.match(text[m.end() :]):
                        continue
                    spans.append((m.start(), m.end()))
            else:
                pat = re.compile(rf"(?<![A-Za-z]){re.escape(full_name)}(?![A-Za-z])", re.I)
                for m in pat.finditer(text):
                    spans.append((m.start(), m.end()))
        for abbr in info["en_abbr"]:
            pat = re.compile(rf"(?<![A-Za-z]){re.escape(abbr)}\.?(?![A-Za-z])", re.I)
            for m in pat.finditer(text):
                spans.append((m.start(), m.end()))
    return sorted(set(spans), key=lambda s: (s[0], -(s[1] - s[0])))


_EN_COMPOUND_TENS_PREFIX_RE = re.compile(
    r"\b(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[\s\-\u2010\u2011]+$",
    re.I,
)


def _is_preceded_by_compound_tens(text: str, pos: int) -> bool:
    return bool(_EN_COMPOUND_TENS_PREFIX_RE.search(text[max(0, pos - 16) : pos]))


def _build_value_pattern(val: str, *, has_unit: bool) -> str:
    """构建单个数值候选的带边界正则片段（不从编号/日期/范围/长数截出子串）。"""
    v = val.strip()
    if _CJK_RE.fullmatch(v) or all(ch in _ZH_NAT_TO_INT for ch in v):
        return rf"(?<![第一二三四五六七八九十百千万零两0-9]){re.escape(v)}(?![一二三四五六七八九十百千万零两0-9])"
    if re.fullmatch(r"[A-Za-z]+", v):
        # 英文自然数词（one..ten）：忽略大小写，防命中 twenty-three / thirteen
        return rf"(?<![A-Za-z\-])(?i:{re.escape(v)})(?![A-Za-z])"
    starts_with_sign_or_cmp = bool(re.match(r"^(?:<=|>=|!=|==|<|>|≤|≥|±|[-+])", v))
    left = r"(?<![A-Za-z0-9.\-+<>=!≤≥±~～])" if starts_with_sign_or_cmp else r"(?<![A-Za-z0-9.\-+~～])"
    if has_unit:
        right = r"(?![0-9.])"
    else:
        right = r"(?![0-9.A-Za-z])(?![-\u2010\u2011~～]\d)"
    return left + re.escape(v) + right


def _build_unit_pattern(unit_tok: str, *, case_insensitive: bool, allow_dot: bool) -> str:
    u = unit_tok.strip()
    if not u:
        return ""
    if u == "米":
        return r"(?<![毫厘千微纳分公])米"
    if u == "分":
        return r"分(?![之一秒钟])"
    if u == "时":
        return r"时(?![代期间刻])"
    esc = re.escape(u)
    dot = r"\.?" if allow_dot else ""
    if re.search(r"[A-Za-z]$", u):
        if case_insensitive:
            return rf"(?i:{esc}){dot}(?![A-Za-z])"
        return rf"{esc}{dot}(?![A-Za-z])"
    return esc + dot


_ZH_AM_WORDS = ("凌晨", "上午", "早上", "早晨")
_ZH_PM_WORDS = ("下午", "晚上", "傍晚", "午后")
_CLOCK_VALUE_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")


def _normalize_meridiem_unit(unit: str) -> str | None:
    u = unit.strip()
    if not u:
        return None
    if re.fullmatch(r"a\.?m\.?", u, re.I) or u in _ZH_AM_WORDS:
        return "am"
    if re.fullmatch(r"p\.?m\.?", u, re.I) or u in _ZH_PM_WORDS:
        return "pm"
    return None


def _find_clock_meridiem_spans(val: str, meridiem: str, text: str, lang: str) -> list[tuple[int, int]]:
    """受限时刻时段匹配（如 1:00 a.m. ↔ 中文 凌晨 1:00 / 1:00，严禁相反时段或错误时刻）。"""
    v = val.strip()
    if not _CLOCK_VALUE_RE.fullmatch(v):
        return []
    clock_re = re.compile(rf"(?<![0-9.:]){re.escape(v)}(?![0-9.:])")
    same_en_pat = r"a\.?m\.?" if meridiem == "am" else r"p\.?m\.?"
    opp_en_pat = r"p\.?m\.?" if meridiem == "am" else r"a\.?m\.?"
    same_zh_words = _ZH_AM_WORDS if meridiem == "am" else _ZH_PM_WORDS
    opp_zh_words = _ZH_PM_WORDS if meridiem == "am" else _ZH_AM_WORDS
    same_zh_prefix_re = re.compile(rf"({'|'.join(same_zh_words)})[ \t]*$")
    opp_zh_prefix_re = re.compile(rf"({'|'.join(opp_zh_words)})[ \t]*$")
    same_en_suffix_re = re.compile(rf"^[ \t]*({same_en_pat})(?![A-Za-z])", re.I)
    opp_en_suffix_re = re.compile(rf"^[ \t]*({opp_en_pat})(?![A-Za-z])", re.I)
    range_same_en_re = re.compile(
        rf"^[ \t]*[-\u2010\u2011\u2013\u2014~～][ \t]*\d{{1,2}}:\d{{2}}(?::\d{{2}})?[ \t]*{same_en_pat}(?![A-Za-z])",
        re.I,
    )
    range_opp_en_re = re.compile(
        rf"^[ \t]*[-\u2010\u2011\u2013\u2014~～][ \t]*\d{{1,2}}:\d{{2}}(?::\d{{2}})?[ \t]*{opp_en_pat}(?![A-Za-z])",
        re.I,
    )

    spans: list[tuple[int, int]] = []
    for m in clock_re.finditer(text):
        c_start, c_end = m.start(), m.end()
        prefix = text[max(0, c_start - 8) : c_start]
        suffix = text[c_end : c_end + 24]
        if lang == "en":
            if opp_en_suffix_re.match(suffix) or range_opp_en_re.match(suffix):
                continue
            m_same = same_en_suffix_re.match(suffix)
            if m_same:
                spans.append((c_start, c_end + m_same.end()))
            elif range_same_en_re.match(suffix):
                # 如 1:00–1:59 a.m.：只消费 1:00 自身区间，避免吞掉 1:59
                spans.append((c_start, c_end))
        else:
            if opp_zh_prefix_re.search(prefix) or opp_en_suffix_re.match(suffix) or range_opp_en_re.match(suffix):
                continue
            m_same_en = same_en_suffix_re.match(suffix)
            m_same_zh = same_zh_prefix_re.search(prefix)
            if m_same_en:
                spans.append((c_start, c_end + m_same_en.end()))
            elif m_same_zh:
                spans.append((c_start - (len(prefix) - m_same_zh.start()), c_end))
            else:
                # 中文常用句首/子句前写「凌晨」，时钟处仅写「1:00」
                spans.append((c_start, c_end))
    return sorted(set(spans), key=lambda s: (s[0], -(s[1] - s[0])))


def _find_single_quantity_spans(
    val: str,
    unit: str,
    text: str,
    lang: str,
    *,
    context_text: str = "",
) -> list[tuple[int, int]]:
    """查找单个 {value, unit} 在 text 中所有合法绑定短语区间 [(start, end), ...]。"""
    v = val.strip()
    u = unit.strip()
    if not v:
        return []

    # 1. 日历月份优先判定（仅受限月份场景，防 11 个月 / 持续 11 月 混入）
    month_idx = _parse_month_index(v, u, context_text=context_text)
    if month_idx is not None:
        return _find_calendar_month_spans(month_idx, text, lang)

    # 1.5 时钟时段标记（如 1:00 a.m. / 2:00 p.m.），避免英文 a.m./p.m. 误杀自然中文「凌晨 1:00 / 1:00」
    meridiem = _normalize_meridiem_unit(u)
    if meridiem is not None and _CLOCK_VALUE_RE.fullmatch(v):
        return _find_clock_meridiem_spans(v, meridiem, text, lang)

    # 2. 解析单位规格（若为 "持续11月" 降级过来的 unit=="月"，映射到 month_duration）
    unit_spec = _lookup_unit_spec("个月" if u == "月" else u)
    has_unit = bool(u)

    # 3. 数值候选：仅在自然量词场景（且原值为纯净 1..10 整数或自然数词）展开数词别名
    val_candidates: list[str] = [v]
    if unit_spec and unit_spec["natural"]:
        nat_int = _parse_natural_int_1_to_10(v)
        if nat_int is not None:
            pool = _NATURAL_NUM_1_10[nat_int]["zh" if lang == "zh" else "en"]
            val_candidates = list(dict.fromkeys([*pool, v] if lang == "zh" else list(pool)))
    elif lang == "en" and _CJK_RE.search(v):
        # 英文不允许汉字数词（非自然量词场景下汉字原值直接无法在纯英文中命中）
        val_candidates = []

    if not val_candidates:
        return []

    # 4. 单位候选（最长优先；英文绝不接受中文单位，技术符号严格区分大小写）
    unit_candidates: list[tuple[str, bool, bool]] = []  # (token, case_insensitive, allow_dot)
    if has_unit:
        if unit_spec is not None:
            if lang == "zh":
                for tok in unit_spec["zh"]:
                    unit_candidates.append((tok, False, False))
                for tok in unit_spec["en_symbols"]:
                    unit_candidates.append((tok, False, False))
                # 中文技术文稿也允许如 "min"/"ms" 等常用简写（若在 en_abbr 中）
                for tok in unit_spec["en_abbr"]:
                    unit_candidates.append((tok, False, True))
            else:
                abbr_set = set(unit_spec["en_abbr"])
                for tok in unit_spec["en_words"]:
                    unit_candidates.append((tok, True, tok in abbr_set))
                for tok in unit_spec["en_symbols"]:
                    unit_candidates.append((tok, False, False))
        else:
            # 未知单位严格精确匹配（英文仍拒绝汉字单位）
            if lang == "en" and _CJK_RE.search(u):
                return []
            unit_candidates.append((u, False, False))
        # 按长度降序去重，最长优先
        seen_u: set[tuple[str, bool]] = set()
        dedup_u: list[tuple[str, bool, bool]] = []
        for tok, ci, ad in sorted(unit_candidates, key=lambda x: -len(x[0])):
            key_u = (tok.lower() if ci else tok, ci)
            if key_u not in seen_u:
                seen_u.add(key_u)
                dedup_u.append((tok, ci, ad))
        unit_candidates = dedup_u

    spans: list[tuple[int, int]] = []
    if not has_unit:
        for vc in val_candidates:
            if lang == "en" and _CJK_RE.search(vc):
                continue
            vc_is_en_word = bool(re.fullmatch(r"[A-Za-z]+", vc))
            pat = re.compile(_build_value_pattern(vc, has_unit=False))
            for m in pat.finditer(text):
                if vc_is_en_word and _is_preceded_by_compound_tens(text, m.start()):
                    continue
                spans.append((m.start(), m.end()))
    else:
        for vc in val_candidates:
            if lang == "en" and _CJK_RE.search(vc):
                continue
            vc_is_en_word = bool(re.fullmatch(r"[A-Za-z]+", vc))
            v_pat = _build_value_pattern(vc, has_unit=True)
            vc_ends_alpha = bool(re.search(r"[A-Za-z]$", vc))
            for u_tok, u_ci, u_dot in unit_candidates:
                u_pat = _build_unit_pattern(u_tok, case_insensitive=u_ci, allow_dot=u_dot)
                u_starts_alpha = bool(re.match(r"^[A-Za-z]", u_tok))
                if lang == "en":
                    sep = r"(?:[ \t]+|[-\u2010\u2011])" if (vc_ends_alpha and u_starts_alpha) else r"(?:[ \t]*|[-\u2010\u2011])"
                else:
                    sep = r"[ \t]*"
                pat = re.compile(f"{v_pat}{sep}{u_pat}")
                for m in pat.finditer(text):
                    if vc_is_en_word and _is_preceded_by_compound_tens(text, m.start()):
                        continue
                    spans.append((m.start(), m.end()))

    # 合并同起点取最长，并按 (start, -len) 排序
    best_by_pos: dict[tuple[int, int], tuple[int, int]] = {}
    for sp in spans:
        best_by_pos[sp] = sp
    return sorted(best_by_pos.values(), key=lambda s: (s[0], -(s[1] - s[0])))


def _spans_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _assign_disjoint_spans(
    candidates_per_q: list[list[tuple[int, int]]],
) -> tuple[bool, list[tuple[int, int]], int | None]:
    """回溯分配互不重叠的命中区间，确保每个命中区间仅消费一次。"""
    n = len(candidates_per_q)
    for i, cands in enumerate(candidates_per_q):
        if not cands:
            return False, [], i

    chosen: list[tuple[int, int]] = [(-1, -1)] * n
    # 先按候选数从小到大搜索，失败时返回第一个无法匹配的索引
    order = sorted(range(n), key=lambda idx: len(candidates_per_q[idx]))
    deepest_fail: list[int] = [order[0]]

    def _dfs(pos: int, used: list[tuple[int, int]]) -> bool:
        if pos == n:
            return True
        qi = order[pos]
        matched_any = False
        for sp in candidates_per_q[qi]:
            if any(_spans_overlap(sp, u) for u in used):
                continue
            matched_any = True
            chosen[qi] = sp
            used.append(sp)
            if _dfs(pos + 1, used):
                return True
            used.pop()
        if not matched_any:
            deepest_fail[0] = qi
        return False

    if _dfs(0, []):
        return True, chosen, None
    return False, [], deepest_fail[0]


def _scan_extra_quantities_in_text(
    text: str,
    lang: str,
    *,
    include_generic_count_words: bool = True,
) -> list[tuple[str, str, str, tuple[int, int]]]:
    """扫描 text 中所有带单位的数量短语和日历月份，返回 (kind_or_dim, val, unit, span)。"""
    found: list[tuple[str, str, str, tuple[int, int]]] = []
    # 1. 日历月份
    for m_idx in range(1, 13):
        for sp in _find_calendar_month_spans(m_idx, text, lang):
            found.append(("calendar_month", str(m_idx), "月", sp))

    # 2. 所有已知单位的绑定数量短语（按单位从长到短匹配）
    unit_entries: list[tuple[str, str, bool, bool, bool]] = []
    for spec in _UNIT_SPECS:
        dim = spec["dim"]
        if not include_generic_count_words and dim.startswith("count_"):
            continue
        nat = bool(spec["natural"])
        if lang == "zh":
            for tok in spec["zh"]:
                unit_entries.append((dim, tok, False, False, nat))
            for tok in spec["en_symbols"]:
                unit_entries.append((dim, tok, False, False, nat))
            for tok in spec["en_abbr"]:
                unit_entries.append((dim, tok, False, True, nat))
        else:
            abbr_set = set(spec["en_abbr"])
            for tok in spec["en_words"]:
                unit_entries.append((dim, tok, True, tok in abbr_set, nat))
            for tok in spec["en_symbols"]:
                unit_entries.append((dim, tok, False, False, nat))
    unit_entries.sort(key=lambda x: -len(x[1]))

    num_val_pat = r"(?:<=|>=|!=|==|<|>|≤|≥|±)?[-+]?\d+(?:\.\d+)?"
    zh_nat_pat = r"(?:[一二三四五六七八九十两])"
    en_nat_pat = r"(?i:one|two|three|four|five|six|seven|eight|nine|ten)"

    occupied: list[tuple[int, int]] = []
    for dim, u_tok, u_ci, u_dot, allow_nat in unit_entries:
        u_pat = _build_unit_pattern(u_tok, case_insensitive=u_ci, allow_dot=u_dot)
        u_starts_alpha = bool(re.match(r"^[A-Za-z]", u_tok))
        val_opts = [rf"(?<![A-Za-z0-9.\-+~～])({num_val_pat})(?![0-9.])"]
        if allow_nat:
            if lang == "zh":
                val_opts.append(rf"(?<![第一二三四五六七八九十百千万零两0-9])({zh_nat_pat})(?![一二三四五六七八九十百千万零两0-9])")
            else:
                val_opts.append(rf"(?<![A-Za-z\-])({en_nat_pat})(?![A-Za-z])")
        for idx_opt, v_opt in enumerate(val_opts):
            is_en_word = lang == "en" and idx_opt == 1
            if lang == "en":
                sep = r"(?:[ \t]+|[-\u2010\u2011])" if (is_en_word and u_starts_alpha) else r"(?:[ \t]*|[-\u2010\u2011])"
            else:
                sep = r"[ \t]*"
            pat = re.compile(f"{v_opt}{sep}{u_pat}")
            for m in pat.finditer(text):
                if is_en_word and _is_preceded_by_compound_tens(text, m.start()):
                    continue
                sp = (m.start(), m.end())
                if any(_spans_overlap(sp, o) for o in occupied):
                    continue
                occupied.append(sp)
                found.append((dim, m.group(1), u_tok, sp))
    return found


def match_quantities(
    quantities: list[dict[str, Any]],
    text: str,
    lang: str,
    *,
    context_text: str = "",
    source_text: str | None = None,
    field_names: list[str] | None = None,
    check_contradictions: bool = False,
) -> tuple[bool, int | None, str]:
    """共享跨语言数量短语绑定匹配器（不改存储值、原文或指纹）。

    返回 (ok, failed_quantity_index, detail_message)。
    """
    if not quantities:
        return True, None, ""

    candidates_per_q: list[list[tuple[int, int]]] = []
    for q in quantities:
        qval = str(q.get("value") or "")
        qunit = str(q.get("unit") or "")
        cands = _find_single_quantity_spans(qval, qunit, text, lang, context_text=context_text)
        candidates_per_q.append(cands)

    ok, consumed_spans, fail_idx = _assign_disjoint_spans(candidates_per_q)
    if not ok:
        idx = fail_idx if fail_idx is not None else 0
        q_bad = quantities[idx]
        return False, idx, f"未匹配绑定数量「{q_bad.get('value', '')}{q_bad.get('unit', '')}」"

    if check_contradictions:
        # 计算本事实涉及的语义维度（月份或各单位维度），防新增矛盾数量借正确值蒙混过关
        has_cal_month = False
        active_dims: set[str] = set()
        for q in quantities:
            qv = str(q.get("value") or "")
            qu = str(q.get("unit") or "")
            if _parse_month_index(qv, qu, context_text=context_text) is not None:
                has_cal_month = True
            else:
                sp = _lookup_unit_spec("个月" if qu == "月" else qu)
                if sp:
                    active_dims.add(sp["dim"])

        protected_spans = list(consumed_spans)
        for fn in (field_names or []):
            if fn:
                start = 0
                while True:
                    pos = text.find(fn, start)
                    if pos < 0:
                        break
                    protected_spans.append((pos, pos + len(fn)))
                    start = pos + len(fn)

        for dim, extra_val, extra_unit, sp in _scan_extra_quantities_in_text(text, lang):
            if any(_spans_overlap(sp, ps) for ps in protected_spans):
                continue
            relevant = (dim == "calendar_month" and has_cal_month) or (dim != "calendar_month" and dim in active_dims)
            if not relevant:
                continue
            # 若提供了同语言源段且该额外数量确实存在于源段，允许保留；否则视为新增矛盾数量拒绝
            if source_text is not None:
                ex_ok, _, _ = match_quantities(
                    [{"value": extra_val, "unit": extra_unit}],
                    source_text,
                    lang,
                    context_text=context_text,
                )
                if ex_ok:
                    continue
            return False, 0, f"检测到未授权或矛盾的额外数量「{text[sp[0]:sp[1]]}」"

    return True, None, ""


def _check_fact_preservation_in_line(
    fact: dict[str, Any],
    line_text: str,
    *,
    lang: str,
    card_id: str | None,
    field_path: str,
    context_text: str = "",
    source_text: str | None = None,
) -> None:
    quants = fact.get("quantities") or []
    if quants:
        ok, fail_idx, reason = match_quantities(
            quants,
            line_text,
            lang,
            context_text=context_text,
            source_text=source_text,
            field_names=list(fact.get("fieldNames") or []),
            check_contradictions=True,
        )
        if not ok:
            q_idx = fail_idx if fail_idx is not None else 0
            q_ref = quants[q_idx]
            raise SplitValidationError(
                f"{field_path} 未严格保留事实 {fact['id']} 的数值/单位「{q_ref['value']}{q_ref['unit']}」（{reason}；禁止精度丢失、单位换算或新增矛盾数量）。",
                code="FACT_QUANTITY_DRIFT",
                card_id=card_id,
                image_language=lang,
                field_path=f"{field_path}.quantities[{q_idx}]",
            )
    for fn_idx, fname in enumerate(fact.get("fieldNames") or []):
        if fname not in line_text:
            raise SplitValidationError(
                f"{field_path} 未原样保留事实 {fact['id']} 的字段名「{fname}」（大小写敏感）。",
                code="FACT_FIELDNAME_DRIFT",
                card_id=card_id,
                image_language=lang,
                field_path=f"{field_path}.fieldNames[{fn_idx}]",
            )


def _validate_single_lang_copy_and_prompt(
    *,
    lang: str,
    ratio: str,
    facts: list[dict[str, Any]],
    copy_lines: Any,
    prompt: Any,
    allowed_zh_latin: set[str],
    card_id: str | None = None,
    expected_first_line: str | None = None,
    copy_field_name: str = "copy",
    prompt_field_name: str = "prompt",
    source_pairs_by_id: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, str]], str]:
    if not isinstance(copy_lines, list):
        raise SplitValidationError(
            f"{copy_field_name} 必须为数组。",
            code="COPY_INVALID",
            card_id=card_id,
            image_language=lang,
            field_path=copy_field_name,
        )
    fact_ids = [f["id"] for f in facts]
    fact_by_id = {f["id"]: f for f in facts}
    normalized_lines: list[dict[str, str]] = []
    seen_fids: list[str] = []

    for idx, item in enumerate(copy_lines):
        fp = f"{copy_field_name}[{idx}]"
        obj = _require_exact_keys(
            item,
            {"factId", "text"},
            field_path=fp,
            card_id=card_id,
            image_language=lang,
            code="COPY_INVALID",
        )
        fid = _require_non_blank_str(obj["factId"], field_path=f"{fp}.factId", card_id=card_id, image_language=lang, code="COPY_INVALID")
        txt = _require_non_blank_str(obj["text"], field_path=f"{fp}.text", card_id=card_id, image_language=lang, code="COPY_INVALID")
        if "\n" in txt or "\r" in txt:
            raise SplitValidationError(
                f"{fp}.text 必须为单行文案，不能包含换行符。",
                code="COPY_MULTILINE",
                card_id=card_id,
                image_language=lang,
                field_path=f"{fp}.text",
            )
        if lang == "en" and _CJK_RE.search(txt):
            raise SplitValidationError(
                f"{fp}.text 为英文文案，严禁出现中文字符。",
                code="LANGUAGE_POLLUTION",
                card_id=card_id,
                image_language=lang,
                field_path=f"{fp}.text",
            )
        if lang == "zh":
            for m in _LATIN_WORD_RE.finditer(txt):
                tok = m.group(0)
                if len(tok) <= 1:
                    continue
                if tok not in allowed_zh_latin and tok.upper() not in allowed_zh_latin:
                    # 也允许子 token 全部属于允许集合（例如 MSH-9/ACK）
                    sub_parts = [p for p in re.split(r"[/:-]", tok) if p]
                    if not (sub_parts and all(p in allowed_zh_latin or p.upper() in allowed_zh_latin or p.isdigit() for p in sub_parts)):
                        raise SplitValidationError(
                            f"{fp}.text（中文文案）出现未锁定的英文词「{tok}」，请仅保留已锁定的技术标识、单位或缩写。",
                            code="LANGUAGE_POLLUTION",
                            card_id=card_id,
                            image_language=lang,
                            field_path=f"{fp}.text",
                        )
        seen_fids.append(fid)
        normalized_lines.append({"factId": fid, "text": txt})

    if seen_fids != fact_ids:
        raise SplitValidationError(
            f"{copy_field_name} 的 factId 序列 {seen_fids} 与蓝图 facts 顺序 {fact_ids} 不一致。",
            code="COPY_FACT_ORDER_MISMATCH",
            card_id=card_id,
            image_language=lang,
            field_path=copy_field_name,
        )

    for idx, line in enumerate(normalized_lines):
        fact_obj = fact_by_id[line["factId"]]
        ctx_text = str(fact_obj.get("sourceQuote") or "")
        src_text: str | None = None
        if source_pairs_by_id is not None:
            sp_data = source_pairs_by_id.get(str(fact_obj.get("sourcePairId") or ""))
            if sp_data is not None:
                zh_p = inline_nodes_plain_text(sp_data.get("zh"))
                en_p = inline_nodes_plain_text(sp_data.get("en"))
                ctx_text = f"{zh_p}\n{en_p}"
                src_text = zh_p if lang == "zh" else en_p
        _check_fact_preservation_in_line(
            fact_obj,
            line["text"],
            lang=lang,
            card_id=card_id,
            field_path=f"{copy_field_name}[{idx}]",
            context_text=ctx_text,
            source_text=src_text,
        )

    # 校验 prompt 文本、首行与末行
    p_str = _require_non_blank_str(
        prompt,
        field_path=prompt_field_name,
        card_id=card_id,
        image_language=lang,
        code="PROMPT_INVALID",
    )
    if len(p_str) > 20000:
        raise SplitValidationError(
            f"{prompt_field_name} 长度超过 20000 字符上限。",
            code="PROMPT_TOO_LONG",
            card_id=card_id,
            image_language=lang,
            field_path=prompt_field_name,
        )
    if lang == "en" and _CJK_RE.search(p_str):
        raise SplitValidationError(
            f"{prompt_field_name} 为纯英文生图提示词，严禁包含中文字符。",
            code="LANGUAGE_POLLUTION",
            card_id=card_id,
            image_language=lang,
            field_path=prompt_field_name,
        )

    lines = [ln.strip() for ln in p_str.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]
    if len(lines) < 2:
        raise SplitValidationError(
            f"{prompt_field_name} 至少需要包含首行画幅声明与末行文案数组。",
            code="PROMPT_FORMAT_INVALID",
            card_id=card_id,
            image_language=lang,
            field_path=prompt_field_name,
        )

    req_first = expected_first_line or (RATIO_FIRST_LINE_ZH[ratio] if lang == "zh" else RATIO_FIRST_LINE_EN[ratio])
    if lines[0] != req_first:
        raise SplitValidationError(
            f"{prompt_field_name} 首行必须严格为「{req_first}」，当前为「{lines[0]}」。",
            code="PROMPT_FIRST_LINE_MISMATCH",
            card_id=card_id,
            image_language=lang,
            field_path=f"{prompt_field_name}[0]",
        )

    prefix = "文案=" if lang == "zh" else "Copy="
    last_line = lines[-1]
    if not last_line.startswith(prefix):
        raise SplitValidationError(
            f"{prompt_field_name} 末行必须以「{prefix}」开头并接单行 JSON 字符串数组。",
            code="PROMPT_LAST_LINE_INVALID",
            card_id=card_id,
            image_language=lang,
            field_path=f"{prompt_field_name}[-1]",
        )
    raw_arr = last_line[len(prefix) :].strip()
    try:
        parsed_arr = json.loads(raw_arr)
    except ValueError as exc:
        raise SplitValidationError(
            f"{prompt_field_name} 末行 JSON 数组无法解析：{exc}",
            code="PROMPT_LAST_LINE_INVALID",
            card_id=card_id,
            image_language=lang,
            field_path=f"{prompt_field_name}[-1]",
        ) from None
    expected_texts = [ln["text"] for ln in normalized_lines]
    if not isinstance(parsed_arr, list) or not all(isinstance(x, str) for x in parsed_arr) or parsed_arr != expected_texts:
        raise SplitValidationError(
            f"{prompt_field_name} 末行文字数组与 {copy_field_name} 的 text 列不一致。",
            code="PROMPT_COPY_MISMATCH",
            card_id=card_id,
            image_language=lang,
            field_path=f"{prompt_field_name}[-1]",
        )

    return normalized_lines, p_str


# ---------------------------------------------------------------------------
# Blueprint & 存储形态校验（§1.1 - §1.2）
# ---------------------------------------------------------------------------


def validate_blueprint_structure(
    bp_raw: Any,
    *,
    locked_card_type: str | None = None,
    locked_visual_mode: str | None = None,
    check_visual_mode: bool = False,
    locked_ratio: str | None = None,
    locked_ref_ids: list[str] | None = None,
    source_pairs_by_id: dict[str, dict[str, Any]] | None = None,
    locked_copy_items: list[list[str]] | None = None,
    card_id: str | None = None,
) -> dict[str, Any]:
    """严格校验 blueprint 对象（支持模型输出校验与落库校验复用）。"""
    bp = _require_exact_keys(
        bp_raw,
        {"cardType", "visualMode", "ratio", "refIds", "facts", "steps", "exceptions", "panels"},
        field_path="blueprint",
        card_id=card_id,
        code="BLUEPRINT_INVALID",
    )

    card_type = bp["cardType"]
    if not isinstance(card_type, str) or card_type not in VALID_BODY_CARD_TYPES:
        raise SplitValidationError(f"不支持的 cardType：{card_type}", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.cardType")
    if locked_card_type is not None and card_type != locked_card_type:
        raise SplitValidationError(
            f"模型擅自修改了锁定的 cardType（期望 {locked_card_type}，实际 {card_type}）。",
            code="BLUEPRINT_LOCK_VIOLATION",
            card_id=card_id,
            field_path="blueprint.cardType",
        )

    visual_mode = bp["visualMode"]
    if visual_mode is not None and visual_mode not in {"inline", "standalone"}:
        raise SplitValidationError(f"不支持的 visualMode：{visual_mode}", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.visualMode")
    if check_visual_mode and visual_mode != locked_visual_mode:
        raise SplitValidationError(
            f"模型擅自修改了锁定的 visualMode（期望 {locked_visual_mode}，实际 {visual_mode}）。",
            code="BLUEPRINT_LOCK_VIOLATION",
            card_id=card_id,
            field_path="blueprint.visualMode",
        )

    ratio = bp["ratio"]
    if card_type == "comic":
        if ratio != "1024x2320":
            raise SplitValidationError("comic 图型画幅必须为 1024x2320。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.ratio")
    else:
        if ratio not in VALID_STANDARD_RATIOS:
            raise SplitValidationError(f"非漫画图型画幅必须为 3:2 / 1:1 / 2:3，当前为 {ratio}。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.ratio")
    if locked_ratio is not None and ratio != locked_ratio:
        raise SplitValidationError(
            f"模型擅自修改了锁定的 ratio（期望 {locked_ratio}，实际 {ratio}）。",
            code="BLUEPRINT_LOCK_VIOLATION",
            card_id=card_id,
            field_path="blueprint.ratio",
        )

    ref_ids = bp["refIds"]
    if (
        not isinstance(ref_ids, list)
        or not (1 <= len(ref_ids) <= 2)
        or any(not isinstance(r, str) or r not in VALID_ROLES for r in ref_ids)
        or len(set(ref_ids)) != len(ref_ids)
    ):
        raise SplitValidationError("blueprint.refIds 必须为 1～2 个不重复的有效角色（elder/robot）。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.refIds")
    if locked_ref_ids is not None and ref_ids != locked_ref_ids:
        raise SplitValidationError(
            f"模型擅自修改或颠倒了锁定的 refIds（期望 {locked_ref_ids}，实际 {ref_ids}）。",
            code="BLUEPRINT_LOCK_VIOLATION",
            card_id=card_id,
            field_path="blueprint.refIds",
        )

    # 汇总源段中合法的代码/字段标识符与源文本（用于严防模型凭空捏造 fieldNames 或假来源）
    source_plain_by_pid: dict[str, tuple[str, str]] = {}
    allowed_field_names: set[str] = set()
    if source_pairs_by_id is not None:
        for pid, pdata in source_pairs_by_id.items():
            zh_plain = inline_nodes_plain_text(pdata.get("zh"))
            en_plain = inline_nodes_plain_text(pdata.get("en"))
            source_plain_by_pid[pid] = (zh_plain, en_plain)
            allowed_field_names |= _extract_code_inline_texts(pdata.get("zh"))
            allowed_field_names |= _extract_code_inline_texts(pdata.get("en"))
            allowed_field_names |= _extract_tech_identifiers_from_text(zh_plain)
            allowed_field_names |= _extract_tech_identifiers_from_text(en_plain)
    if locked_copy_items:
        for pair in locked_copy_items:
            if isinstance(pair, list):
                for seg in pair:
                    if isinstance(seg, str):
                        allowed_field_names |= _extract_tech_identifiers_from_text(seg)

    facts_raw = bp["facts"]
    if not isinstance(facts_raw, list) or len(facts_raw) < 1:
        raise SplitValidationError("blueprint.facts 必须为非空数组。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.facts")

    fact_ids: list[str] = []
    all_fact_text_pool: list[str] = []
    all_claim_zh_pool: list[str] = []
    all_claim_en_pool: list[str] = []
    all_source_ctx_pool: list[str] = []
    for idx, f_raw in enumerate(facts_raw):
        fp = f"blueprint.facts[{idx}]"
        fobj = _require_exact_keys(
            f_raw,
            {"id", "sourcePairId", "sourceQuote", "claimZh", "claimEn", "quantities", "fieldNames"},
            field_path=fp,
            card_id=card_id,
            code="BLUEPRINT_INVALID",
        )
        fid = _require_non_blank_str(fobj["id"], field_path=f"{fp}.id", card_id=card_id, code="BLUEPRINT_INVALID")
        if not _FID_RE.fullmatch(fid):
            raise SplitValidationError(f"{fp}.id 必须匹配 ^F[1-9][0-9]*$，当前为 {fid}", code="BLUEPRINT_INVALID", card_id=card_id, field_path=f"{fp}.id")
        if fid in fact_ids:
            raise SplitValidationError(f"blueprint.facts 存在重复 id：{fid}", code="BLUEPRINT_INVALID", card_id=card_id, field_path=f"{fp}.id")
        fact_ids.append(fid)

        spid = _require_non_blank_str(fobj["sourcePairId"], field_path=f"{fp}.sourcePairId", card_id=card_id, code="BLUEPRINT_INVALID")
        squote = _require_non_blank_str(fobj["sourceQuote"], field_path=f"{fp}.sourceQuote", card_id=card_id, code="BLUEPRINT_INVALID")
        claim_zh = _require_non_blank_str(fobj["claimZh"], field_path=f"{fp}.claimZh", card_id=card_id, code="BLUEPRINT_INVALID")
        claim_en = _require_non_blank_str(fobj["claimEn"], field_path=f"{fp}.claimEn", card_id=card_id, code="BLUEPRINT_INVALID")
        if _CJK_RE.search(claim_en):
            raise SplitValidationError(f"{fp}.claimEn 不得包含中文字符。", code="LANGUAGE_POLLUTION", card_id=card_id, image_language="en", field_path=f"{fp}.claimEn")

        quote_langs: list[str] = []
        src_zh_plain: str | None = None
        src_en_plain: str | None = None
        src_ctx_text = squote
        if source_pairs_by_id is not None:
            if spid not in source_plain_by_pid:
                raise SplitValidationError(
                    f"{fp}.sourcePairId「{spid}」不属于本配图组源段。",
                    code="FACT_SOURCE_INVALID",
                    card_id=card_id,
                    field_path=f"{fp}.sourcePairId",
                )
            zh_plain, en_plain = source_plain_by_pid[spid]
            in_zh = squote in zh_plain
            in_en = squote in en_plain
            if not in_zh and not in_en:
                raise SplitValidationError(
                    f"{fp}.sourceQuote 不是源段 {spid} 中文或英文纯文本的连续原文。",
                    code="FACT_SOURCE_INVALID",
                    card_id=card_id,
                    field_path=f"{fp}.sourceQuote",
                )
            if in_zh:
                quote_langs.append("zh")
            if in_en:
                quote_langs.append("en")
            src_zh_plain = zh_plain
            src_en_plain = en_plain
            src_ctx_text = f"{zh_plain}\n{en_plain}"
            all_source_ctx_pool.append(src_ctx_text)
        else:
            quote_langs = ["zh"] if _CJK_RE.search(squote) else ["zh", "en"]

        # quantities 校验（按语种短语绑定匹配，先核对 sourceQuote 再仅在同语言源段补核，严禁拼接中英段）
        quants_raw = fobj["quantities"]
        if not isinstance(quants_raw, list):
            raise SplitValidationError(f"{fp}.quantities 必须为数组。", code="BLUEPRINT_INVALID", card_id=card_id, field_path=f"{fp}.quantities")
        normalized_quants: list[dict[str, str]] = []
        for q_idx, q_raw in enumerate(quants_raw):
            qfp = f"{fp}.quantities[{q_idx}]"
            qobj = _require_exact_keys(q_raw, {"value", "unit"}, field_path=qfp, card_id=card_id, code="BLUEPRINT_INVALID")
            qval = _require_non_blank_str(qobj["value"], field_path=f"{qfp}.value", card_id=card_id, code="BLUEPRINT_INVALID")
            qunit = qobj["unit"]
            if not isinstance(qunit, str):
                raise SplitValidationError(f"{qfp}.unit 必须为字符串。", code="BLUEPRINT_INVALID", card_id=card_id, field_path=f"{qfp}.unit")
            normalized_quants.append({"value": qval, "unit": qunit})

        fnames_raw = fobj["fieldNames"]
        if not isinstance(fnames_raw, list):
            raise SplitValidationError(f"{fp}.fieldNames 必须为数组。", code="BLUEPRINT_INVALID", card_id=card_id, field_path=f"{fp}.fieldNames")
        seen_fn: set[str] = set()
        for fn_idx, fn in enumerate(fnames_raw):
            fnfp = f"{fp}.fieldNames[{fn_idx}]"
            fn_str = _require_non_blank_str(fn, field_path=fnfp, card_id=card_id, code="BLUEPRINT_INVALID")
            if fn_str in seen_fn:
                raise SplitValidationError(f"{fp}.fieldNames 包含重复项：{fn_str}", code="BLUEPRINT_INVALID", card_id=card_id, field_path=fnfp)
            seen_fn.add(fn_str)
            if source_pairs_by_id is not None:
                zh_plain, en_plain = source_plain_by_pid[spid]
                in_src_exact = (fn_str in zh_plain) or (fn_str in en_plain) or (fn_str in allowed_field_names)
                if not in_src_exact:
                    raise SplitValidationError(
                        f"{fnfp} 字段名「{fn_str}」未出现在源段或已锁定文案中（禁止模型凭空追加字段名）。",
                        code="FACT_FIELDNAME_INVENTED",
                        card_id=card_id,
                        field_path=fnfp,
                    )
            if fn_str not in claim_zh:
                raise SplitValidationError(f"{fp}.claimZh 未原样保留字段名「{fn_str}」。", code="FACT_FIELDNAME_DRIFT", card_id=card_id, image_language="zh", field_path=f"{fp}.claimZh")
            if fn_str not in claim_en:
                raise SplitValidationError(f"{fp}.claimEn 未原样保留字段名「{fn_str}」。", code="FACT_FIELDNAME_DRIFT", card_id=card_id, image_language="en", field_path=f"{fp}.claimEn")

        if normalized_quants:
            if source_pairs_by_id is not None:
                src_matched = False
                last_src_fail_idx = 0
                last_src_reason = ""
                for qlang in quote_langs:
                    q_ok, q_fi, q_rsn = match_quantities(normalized_quants, squote, qlang, context_text=src_ctx_text)
                    if q_ok:
                        src_matched = True
                        break
                    same_lang_para = src_zh_plain if qlang == "zh" else src_en_plain
                    if same_lang_para:
                        p_ok, p_fi, p_rsn = match_quantities(
                            normalized_quants,
                            same_lang_para,
                            qlang,
                            context_text=src_ctx_text,
                        )
                        if p_ok:
                            src_matched = True
                            break
                        last_src_fail_idx = p_fi if p_fi is not None else (q_fi or 0)
                        last_src_reason = p_rsn or q_rsn
                    else:
                        last_src_fail_idx = q_fi or 0
                        last_src_reason = q_rsn
                if not src_matched:
                    q_bad = normalized_quants[last_src_fail_idx]
                    raise SplitValidationError(
                        f"{fp}.quantities[{last_src_fail_idx}] 数值/单位「{q_bad['value']}{q_bad['unit']}」未出现在源段 {spid} 同语言原文中（{last_src_reason}）。",
                        code="FACT_QUANTITY_DRIFT",
                        card_id=card_id,
                        image_language=quote_langs[0] if len(quote_langs) == 1 else None,
                        field_path=f"{fp}.quantities[{last_src_fail_idx}]",
                    )

            zh_ok, zh_fi, zh_rsn = match_quantities(
                normalized_quants,
                claim_zh,
                "zh",
                context_text=src_ctx_text,
                source_text=src_zh_plain,
                field_names=list(fnames_raw),
                check_contradictions=True,
            )
            if not zh_ok:
                q_bad = normalized_quants[zh_fi or 0]
                raise SplitValidationError(
                    f"{fp}.claimZh 未原样保留数值/单位「{q_bad['value']}{q_bad['unit']}」（{zh_rsn}）。",
                    code="FACT_QUANTITY_DRIFT",
                    card_id=card_id,
                    image_language="zh",
                    field_path=f"{fp}.claimZh",
                )

            en_ok, en_fi, en_rsn = match_quantities(
                normalized_quants,
                claim_en,
                "en",
                context_text=src_ctx_text,
                source_text=src_en_plain,
                field_names=list(fnames_raw),
                check_contradictions=True,
            )
            if not en_ok:
                q_bad = normalized_quants[en_fi or 0]
                raise SplitValidationError(
                    f"{fp}.claimEn 未严格保留数值/单位「{q_bad['value']}{q_bad['unit']}」（{en_rsn}）。",
                    code="FACT_QUANTITY_DRIFT",
                    card_id=card_id,
                    image_language="en",
                    field_path=f"{fp}.claimEn",
                )

        all_claim_zh_pool.append(claim_zh)
        all_claim_en_pool.append(claim_en)
        all_fact_text_pool.extend([squote, claim_zh, claim_en, *(str(q["value"]) + str(q["unit"]) for q in normalized_quants), *fnames_raw])

    # 交叉校验源卡 locked copyItems 中的技术标识、已识别数量与剩余原始数字必须被蓝图事实覆盖（不能因 quantities 为空跳过锁定内容）
    if locked_copy_items:
        joined_pool = "\n".join(all_fact_text_pool)
        joined_claim_zh = "\n".join(all_claim_zh_pool)
        joined_claim_en = "\n".join(all_claim_en_pool)
        joined_ctx = "\n".join(all_source_ctx_pool) if all_source_ctx_pool else joined_pool
        for pair in locked_copy_items:
            if not isinstance(pair, list):
                continue
            for seg_idx, seg in enumerate(pair):
                if not isinstance(seg, str) or not seg.strip():
                    continue
                seg_lang = "en" if seg_idx == 1 else "zh"
                for ident in _extract_tech_identifiers_from_text(seg):
                    if ident not in joined_pool:
                        raise SplitValidationError(
                            f"源卡锁定文案中的技术标识符「{ident}」未被蓝图 facts 覆盖。",
                            code="FACT_COVERAGE_INCOMPLETE",
                            card_id=card_id,
                            image_language=seg_lang,
                            field_path="blueprint.facts",
                        )
                recognized = _scan_extra_quantities_in_text(seg, seg_lang, include_generic_count_words=False)
                covered_spans: list[tuple[int, int]] = []
                for _dim, qv, qu, sp in recognized:
                    ok_zh, _, _ = match_quantities([{"value": qv, "unit": qu}], joined_claim_zh, "zh", context_text=joined_ctx)
                    ok_en, _, _ = match_quantities([{"value": qv, "unit": qu}], joined_claim_en, "en", context_text=joined_ctx)
                    if not (ok_zh and ok_en):
                        raise SplitValidationError(
                            f"源卡锁定文案中的数量「{seg[sp[0]:sp[1]]}」未被蓝图 facts 在双语主张中完整保留。",
                            code="FACT_QUANTITY_DRIFT",
                            card_id=card_id,
                            image_language=seg_lang,
                            field_path="blueprint.facts",
                        )
                    covered_spans.append(sp)
                for num_m in _NUM_LITERAL_RE.finditer(seg):
                    nsp = (num_m.start(), num_m.end())
                    if any(_spans_overlap(nsp, csp) for csp in covered_spans):
                        continue
                    lit = num_m.group(0)
                    if not _value_present_verbatim(lit, joined_pool):
                        raise SplitValidationError(
                            f"源卡锁定文案中的数值「{lit}」未被蓝图 facts 原样覆盖。",
                            code="FACT_COVERAGE_INCOMPLETE",
                            card_id=card_id,
                            image_language=seg_lang,
                            field_path="blueprint.facts",
                        )

    # steps 校验：必须为 facts 的唯一有序子序列
    steps_raw = bp["steps"]
    if not isinstance(steps_raw, list) or any(not isinstance(s, str) for s in steps_raw) or len(set(steps_raw)) != len(steps_raw):
        raise SplitValidationError("blueprint.steps 必须为不重复的事实 ID 数组。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.steps")
    if any(s not in fact_ids for s in steps_raw):
        raise SplitValidationError("blueprint.steps 引用了不存在的事实 ID。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.steps")
    if steps_raw != [fid for fid in fact_ids if fid in steps_raw]:
        raise SplitValidationError("blueprint.steps 顺序必须与 blueprint.facts 保持一致。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.steps")

    # exceptions 校验
    exc_raw = bp["exceptions"]
    if not isinstance(exc_raw, list):
        raise SplitValidationError("blueprint.exceptions 必须为数组。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.exceptions")
    seen_exc: set[tuple[str, str]] = set()
    for e_idx, e_item in enumerate(exc_raw):
        efp = f"blueprint.exceptions[{e_idx}]"
        eobj = _require_exact_keys(e_item, {"whenId", "thenId"}, field_path=efp, card_id=card_id, code="BLUEPRINT_INVALID")
        wid = _require_non_blank_str(eobj["whenId"], field_path=f"{efp}.whenId", card_id=card_id, code="BLUEPRINT_INVALID")
        tid = _require_non_blank_str(eobj["thenId"], field_path=f"{efp}.thenId", card_id=card_id, code="BLUEPRINT_INVALID")
        if wid not in fact_ids or tid not in fact_ids or wid == tid:
            raise SplitValidationError(
                f"{efp} 的 whenId 与 thenId 必须引用两个不同的已知事实。",
                code="BLUEPRINT_INVALID",
                card_id=card_id,
                field_path=efp,
            )
        if (wid, tid) in seen_exc:
            raise SplitValidationError(f"blueprint.exceptions 存在重复项：({wid}, {tid})", code="BLUEPRINT_INVALID", card_id=card_id, field_path=efp)
        seen_exc.add((wid, tid))

    # panels 校验
    panels_raw = bp["panels"]
    if not isinstance(panels_raw, list):
        raise SplitValidationError("blueprint.panels 必须为数组。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.panels")
    if card_type == "comic":
        if len(panels_raw) != 4:
            raise SplitValidationError("comic 必须恰好包含 4 个分镜面板（严禁 5 格或不足 4 格）。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.panels")
        allowed_speakers = set(ref_ids) | {"narrator", "silent"}
        indices: list[int] = []
        flattened_fids: list[str] = []
        for p_idx, p_item in enumerate(panels_raw):
            pfp = f"blueprint.panels[{p_idx}]"
            pobj = _require_exact_keys(p_item, {"index", "speaker", "factIds"}, field_path=pfp, card_id=card_id, code="BLUEPRINT_INVALID")
            p_index = pobj["index"]
            if isinstance(p_index, bool) or not isinstance(p_index, int) or not (1 <= p_index <= 4):
                raise SplitValidationError(f"{pfp}.index 必须为 1～4 的整数。", code="BLUEPRINT_INVALID", card_id=card_id, field_path=f"{pfp}.index")
            indices.append(p_index)
            speaker = pobj["speaker"]
            if not isinstance(speaker, str) or speaker not in allowed_speakers:
                raise SplitValidationError(
                    f"{pfp}.speaker「{speaker}」不在允许范围 {sorted(allowed_speakers)} 内。",
                    code="BLUEPRINT_INVALID",
                    card_id=card_id,
                    field_path=f"{pfp}.speaker",
                )
            pfids = pobj["factIds"]
            if not isinstance(pfids, list) or any(not isinstance(x, str) for x in pfids) or len(set(pfids)) != len(pfids):
                raise SplitValidationError(f"{pfp}.factIds 必须为不重复的事实 ID 数组。", code="BLUEPRINT_INVALID", card_id=card_id, field_path=f"{pfp}.factIds")
            if (speaker == "silent") != (len(pfids) == 0):
                raise SplitValidationError(
                    f"{pfp} silent 面板必须不含 factIds，非 silent 面板至少含 1 项 factId。",
                    code="BLUEPRINT_INVALID",
                    card_id=card_id,
                    field_path=pfp,
                )
            flattened_fids.extend(pfids)
        if indices != [1, 2, 3, 4]:
            raise SplitValidationError(f"comic 分镜 index 必须严格为 [1, 2, 3, 4]，当前为 {indices}。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.panels")
        if flattened_fids != fact_ids:
            raise SplitValidationError(
                f"comic 分镜按顺序拼接的 factIds {flattened_fids} 必须完整等于 facts ID 序列 {fact_ids}。",
                code="BLUEPRINT_INVALID",
                card_id=card_id,
                field_path="blueprint.panels",
            )
    else:
        if len(panels_raw) != 0:
            raise SplitValidationError("非 comic 图型的 blueprint.panels 必须为空数组 []。", code="BLUEPRINT_INVALID", card_id=card_id, field_path="blueprint.panels")

    return bp


def is_valid_stored_fact_manifest(
    raw_manifest: str | dict[str, Any] | None,
    *,
    expected_source_hash: str | None = None,
) -> tuple[bool, dict[str, Any] | None, str]:
    """校验数据库中存储的 fact_manifest_json 是否为合法且与源哈希匹配的已验证蓝图。"""
    if raw_manifest is None:
        return False, None, "缺少共享事实清单"
    if isinstance(raw_manifest, str):
        txt = raw_manifest.strip()
        if not txt or txt == "{}":
            return False, None, "共享事实清单为空"
        try:
            data = json.loads(txt)
        except ValueError:
            return False, None, "共享事实清单 JSON 无效"
    elif isinstance(raw_manifest, dict):
        if not raw_manifest:
            return False, None, "共享事实清单为空"
        data = raw_manifest
    else:
        return False, None, "共享事实清单格式无效"

    try:
        obj = _require_exact_keys(data, {"schemaVersion", "sourceHash", "fingerprint", "blueprint"}, field_path="factManifest")
        if obj["schemaVersion"] != 1 or isinstance(obj["schemaVersion"], bool):
            return False, None, "schemaVersion 不等于 1"
        sh = obj["sourceHash"]
        fp = obj["fingerprint"]
        if not isinstance(sh, str) or not _HASH_RE.fullmatch(sh):
            return False, None, "sourceHash 格式无效"
        if not isinstance(fp, str) or not _HASH_RE.fullmatch(fp):
            return False, None, "fingerprint 格式无效"
        bp = validate_blueprint_structure(obj["blueprint"])
        if compute_manifest_fingerprint(sh, bp) != fp:
            return False, None, "fingerprint 与 blueprint/sourceHash 不一致"
        if expected_source_hash is not None and sh != expected_source_hash:
            return False, None, "sourceHash 已过期（源内容或锁定参数已变更）"
        return True, obj, ""
    except SplitValidationError as exc:
        return False, None, exc.message


def _build_allowed_zh_latin_set(
    blueprint: dict[str, Any],
    source_pairs_by_id: dict[str, dict[str, Any]] | None,
    locked_copy_items: list[list[str]] | None,
) -> set[str]:
    allowed = set(COMMON_ALLOWED_ZH_LATIN)
    for grp in UNIT_EQUIV_GROUPS:
        for u in grp:
            if u.isascii():
                allowed.add(u)
                allowed.add(u.upper())
    for fact in blueprint.get("facts") or []:
        for fn in fact.get("fieldNames") or []:
            allowed.add(fn)
            for m in _LATIN_WORD_RE.finditer(fn):
                allowed.add(m.group(0))
        for q in fact.get("quantities") or []:
            for m in _LATIN_WORD_RE.finditer(f"{q.get('value', '')} {q.get('unit', '')}"):
                allowed.add(m.group(0))
        for m in _LATIN_WORD_RE.finditer(str(fact.get("sourceQuote") or "")):
            allowed.add(m.group(0))
    if source_pairs_by_id:
        for pdata in source_pairs_by_id.values():
            zh_plain = inline_nodes_plain_text(pdata.get("zh"))
            for m in _LATIN_WORD_RE.finditer(zh_plain):
                allowed.add(m.group(0))
    if locked_copy_items:
        for pair in locked_copy_items:
            if isinstance(pair, list) and pair:
                for m in _LATIN_WORD_RE.finditer(str(pair[0] or "")):
                    allowed.add(m.group(0))
    return allowed


def validate_prepare_split_result(
    data: Any,
    *,
    card_id: str,
    locked_card_type: str,
    locked_visual_mode: str | None,
    locked_ratio: str,
    locked_ref_ids: list[str],
    source_pairs_by_id: dict[str, dict[str, Any]],
    locked_copy_items: list[list[str]],
    locked_blueprint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """完整校验 PrepareResult（§2.1 - §2.2）。"""
    root = _require_exact_keys(
        data,
        {"blueprint", "copyZh", "copyEn", "promptZh", "promptEn"},
        field_path="$",
        card_id=card_id,
        code="PREPARE_SPLIT_INVALID",
    )
    bp = validate_blueprint_structure(
        root["blueprint"],
        locked_card_type=locked_card_type,
        locked_visual_mode=locked_visual_mode,
        check_visual_mode=True,
        locked_ratio=locked_ratio,
        locked_ref_ids=locked_ref_ids,
        source_pairs_by_id=source_pairs_by_id,
        locked_copy_items=locked_copy_items,
        card_id=card_id,
    )
    if locked_blueprint is not None and bp != locked_blueprint:
        raise SplitValidationError(
            "模型偏离了既有的 context.lockedBlueprint（补缺侧严禁修改已锁定蓝图）。",
            code="LOCKED_BLUEPRINT_MISMATCH",
            card_id=card_id,
            field_path="blueprint",
        )

    allowed_zh_latin = _build_allowed_zh_latin_set(bp, source_pairs_by_id, locked_copy_items)
    copy_zh, prompt_zh = _validate_single_lang_copy_and_prompt(
        lang="zh",
        ratio=locked_ratio,
        facts=bp["facts"],
        copy_lines=root["copyZh"],
        prompt=root["promptZh"],
        allowed_zh_latin=allowed_zh_latin,
        card_id=card_id,
        copy_field_name="copyZh",
        prompt_field_name="promptZh",
        source_pairs_by_id=source_pairs_by_id,
    )
    copy_en, prompt_en = _validate_single_lang_copy_and_prompt(
        lang="en",
        ratio=locked_ratio,
        facts=bp["facts"],
        copy_lines=root["copyEn"],
        prompt=root["promptEn"],
        allowed_zh_latin=allowed_zh_latin,
        card_id=card_id,
        copy_field_name="copyEn",
        prompt_field_name="promptEn",
        source_pairs_by_id=source_pairs_by_id,
    )
    return {
        "blueprint": bp,
        "copyZh": copy_zh,
        "copyEn": copy_en,
        "promptZh": prompt_zh,
        "promptEn": prompt_en,
    }


def validate_revise_split_result(
    data: Any,
    *,
    expected_card_id: str,
    expected_image_language: str,
    locked_blueprint: dict[str, Any],
    orig_prompt: str,
    source_pairs_by_id: dict[str, dict[str, Any]] | None = None,
    locked_copy_items: list[list[str]] | None = None,
) -> dict[str, Any]:
    """完整校验 ReviseResult（§2.1 & §2.3），严禁 splitNeeded 或串卡串语种。"""
    root = _require_exact_keys(
        data,
        {"cardId", "imageLanguage", "copy", "prompt"},
        field_path="$",
        card_id=expected_card_id,
        image_language=expected_image_language,
        code="REVISE_SPLIT_INVALID",
    )
    if root["cardId"] != expected_card_id:
        raise SplitValidationError(
            f"返回 cardId（{root['cardId']}）与目标卡片（{expected_card_id}）不一致。",
            code="REVISE_SPLIT_INVALID",
            card_id=expected_card_id,
            image_language=expected_image_language,
            field_path="cardId",
        )
    if root["imageLanguage"] != expected_image_language:
        raise SplitValidationError(
            f"返回 imageLanguage（{root['imageLanguage']}）与目标语种（{expected_image_language}）不一致。",
            code="LANGUAGE_POLLUTION",
            card_id=expected_card_id,
            image_language=expected_image_language,
            field_path="imageLanguage",
        )

    orig_lines = [ln.strip() for ln in (orig_prompt or "").replace("\r\n", "\n").split("\n") if ln.strip()]
    expected_first = orig_lines[0] if orig_lines else None
    ratio = str(locked_blueprint["ratio"])
    allowed_zh_latin = _build_allowed_zh_latin_set(locked_blueprint, source_pairs_by_id, locked_copy_items)
    copy_lines, prompt_out = _validate_single_lang_copy_and_prompt(
        lang=expected_image_language,
        ratio=ratio,
        facts=locked_blueprint["facts"],
        copy_lines=root["copy"],
        prompt=root["prompt"],
        allowed_zh_latin=allowed_zh_latin,
        card_id=expected_card_id,
        expected_first_line=expected_first,
        copy_field_name="copy",
        prompt_field_name="prompt",
        source_pairs_by_id=source_pairs_by_id,
    )
    return {
        "cardId": expected_card_id,
        "imageLanguage": expected_image_language,
        "copy": copy_lines,
        "prompt": prompt_out,
    }


def lines_to_variant_copy_items(lines: list[dict[str, str]]) -> list[list[str]]:
    """单语 copy_json 对齐 M1 二维数组：[[factId, text], ...]。"""
    return [[str(ln["factId"]), str(ln["text"])] for ln in lines]


def variant_copy_items_to_lines(copy_items: list[list[str]] | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for pair in (copy_items or []):
        if isinstance(pair, list) and len(pair) >= 2:
            out.append({"factId": str(pair[0]), "text": str(pair[1])})
    return out


# ---------------------------------------------------------------------------
# 表格与列表稳定 ID、指纹、形态校验与补译 token 保护（§3）
# ---------------------------------------------------------------------------


def ensure_document_block_ids(doc: dict[str, Any]) -> bool:
    """为缺失或重复 id 的 protectedTable / bulletList / orderedList 补齐稳定 ID，返回是否发生变更。"""
    changed = False
    seen_ids: set[str] = set()
    for node in (doc.get("content") or []):
        if not isinstance(node, dict):
            continue
        ntype = node.get("type")
        if ntype not in {"protectedTable", "bulletList", "orderedList"}:
            continue
        attrs = node.get("attrs")
        if not isinstance(attrs, dict):
            attrs = {}
            node["attrs"] = attrs
            changed = True
        cur_id = str(attrs.get("id") or "").strip()
        if not cur_id or cur_id in seen_ids:
            prefix = "tbl" if ntype == "protectedTable" else "list"
            new_id = f"{prefix}_{uuid.uuid4().hex[:8]}"
            while new_id in seen_ids:
                new_id = f"{prefix}_{uuid.uuid4().hex[:8]}"
            attrs["id"] = new_id
            seen_ids.add(new_id)
            changed = True
        else:
            seen_ids.add(cur_id)
    return changed


def compute_table_source_hash(node: dict[str, Any]) -> str:
    attrs = node.get("attrs") or {}
    headers = [str(h) for h in (attrs.get("headers") or [])]
    rows = [[str(c) for c in r] for r in (attrs.get("rows") or [])]
    alignments = [str(a) for a in (attrs.get("alignments") or ["left"] * len(headers))]
    return canonical_hash(
        {
            "id": str(attrs.get("id") or ""),
            "type": "protectedTable",
            "headers": headers,
            "rows": rows,
            "alignments": alignments,
        }
    )


def compute_list_source_hash(node: dict[str, Any]) -> str:
    attrs = node.get("attrs") or {}
    ntype = str(node.get("type") or "bulletList")
    start = None if ntype == "bulletList" else int(attrs.get("start") or 1)
    content = node.get("content") or []
    return canonical_hash(
        {
            "id": str(attrs.get("id") or ""),
            "type": ntype,
            "start": start,
            "content": content,
        }
    )


def inspect_list_shape(node: dict[str, Any]) -> tuple[bool, str]:
    """检测列表是否包含多段或嵌套列表项（严禁静默截断，返回 UNSUPPORTED_LIST_SHAPE）。"""
    items = node.get("content") or []
    if not isinstance(items, list):
        return False, "列表缺少有效项目内容。"
    for idx, li in enumerate(items):
        if not isinstance(li, dict) or li.get("type") != "listItem":
            return False, f"列表第 {idx + 1} 项结构异常。"
        children = li.get("content") or []
        if len(children) != 1 or not isinstance(children[0], dict) or children[0].get("type") != "paragraph":
            return False, f"列表第 {idx + 1} 项包含多段落或嵌套子列表，当前分区渲染暂不支持（严禁静默截断），请拆平为单段列表项后再补译或送稿。"
    return True, ""


def extract_list_text_matrix(node: dict[str, Any]) -> list[list[str]]:
    """按文档顺序提取列表每项中的行内 text 节点文本矩阵 enItems[i][j]（不含 hardBreak）。"""
    matrix: list[list[str]] = []
    for li in (node.get("content") or []):
        row_texts: list[str] = []
        for p in (li.get("content") or []):
            if not isinstance(p, dict) or p.get("type") != "paragraph":
                continue
            for inline in (p.get("content") or []):
                if isinstance(inline, dict) and inline.get("type") == "text":
                    row_texts.append(str(inline.get("text") or ""))
        matrix.append(row_texts)
    return matrix


def apply_translated_list_matrix(node: dict[str, Any], en_items: list[list[str]]) -> list[list[dict[str, Any]]]:
    """深拷贝原文列表行内节点并仅替换 text 字段，完整保留 marks、href、code 与 hardBreak。"""
    items = node.get("content") or []
    if len(en_items) != len(items):
        raise SplitValidationError("列表译文项数与原文不一致。", code="BLOCK_TRANSLATION_INVALID")
    rendered_inlines: list[list[dict[str, Any]]] = []
    for i, li in enumerate(items):
        p = next((c for c in (li.get("content") or []) if isinstance(c, dict) and c.get("type") == "paragraph"), None)
        orig_inlines = copy.deepcopy((p.get("content") or []) if isinstance(p, dict) else [])
        target_row = en_items[i]
        text_idx = 0
        for inline in orig_inlines:
            if isinstance(inline, dict) and inline.get("type") == "text":
                if text_idx >= len(target_row):
                    raise SplitValidationError(f"列表第 {i + 1} 项译文文本节点数不足。", code="BLOCK_TRANSLATION_INVALID")
                inline["text"] = str(target_row[text_idx])
                text_idx += 1
        if text_idx != len(target_row):
            raise SplitValidationError(f"列表第 {i + 1} 项译文文本节点数超出原文。", code="BLOCK_TRANSLATION_INVALID")
        rendered_inlines.append(orig_inlines)
    return rendered_inlines


def _list_is_simple_plain_text(node: dict[str, Any]) -> bool:
    """仅当列表每项最多含 1 个无 marks 的纯 text 节点（不含链接/行内代码/加粗/hardBreak）时返回 True。"""
    for li in (node.get("content") or []):
        children = li.get("content") or []
        if len(children) != 1 or not isinstance(children[0], dict) or children[0].get("type") != "paragraph":
            return False
        inlines = children[0].get("content") or []
        if len(inlines) > 1:
            return False
        if len(inlines) == 1:
            inl = inlines[0]
            if not isinstance(inl, dict) or inl.get("type") != "text":
                return False
            if inl.get("marks"):
                return False
    return True


def is_valid_list_en_items(node: dict[str, Any], en_items_raw: Any) -> tuple[bool, str]:
    """兼容验证列表 enItems：支持 M2 二维 matrix（list[list[str]]）及无链接/marks 的简单单行列表（list[str]）。"""
    ok_shape, reason = inspect_list_shape(node)
    if not ok_shape:
        return False, reason
    orig_matrix = extract_list_text_matrix(node)
    if not isinstance(en_items_raw, list) or len(en_items_raw) != len(orig_matrix):
        return False, "列表英文译文项数与原文不匹配"
    # M2 二维形态 list[list[str]]
    if all(isinstance(row, list) for row in en_items_raw):
        for i, (orig_row, en_row) in enumerate(zip(orig_matrix, en_items_raw)):
            if len(en_row) != len(orig_row):
                return False, f"列表第 {i + 1} 项行内节点数量与原文不一致"
            for j, (orig_txt, en_txt) in enumerate(zip(orig_row, en_row)):
                if not isinstance(en_txt, str):
                    return False, f"列表第 {i + 1} 项第 {j + 1} 个译文必须为字符串"
                if orig_txt.strip() and not en_txt.strip():
                    return False, f"列表第 {i + 1} 项存在空译文"
        return True, ""
    # M1 兼容一维形态 list[str]：严格限定每项仅为单纯文本节点且无 marks/link/hardBreak，严禁静默丢链接
    if all(isinstance(it, str) for it in en_items_raw):
        if not _list_is_simple_plain_text(node):
            return False, "列表包含链接、行内格式、换行或多段行内节点，必须使用二维数组 enItems 以保留原始链接与格式"
        for i, (orig_row, en_txt) in enumerate(zip(orig_matrix, en_items_raw)):
            orig_joined = "".join(orig_row).strip()
            if orig_joined and not en_txt.strip():
                return False, f"列表第 {i + 1} 项英文译文为空"
        return True, ""
    return False, "列表英文译文格式无效"


# 保护序列（URL / 行内代码 / 字段标识符 / 数值+单位）
_PROTECT_PAT = re.compile(
    r"(https?://[^\s<>\"')\]）]+)"
    r"|(`[^`\n]+`)"
    r"|(\b[A-Z]{2,}[A-Z0-9]*(?:[-_.][A-Za-z0-9]+)+\b)"
    r"|(\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b)"
    r"|((?:<=|>=|!=|==|<|>|≤|≥|±)?[-+]?\d+(?:\.\d+)?(?:\s*(?:ms|px|KB|MB|GB|TB|Hz|kHz|bps|Kbps|Mbps|Gbps|%|°C|℃))?)"
)
_SENTINEL_PREFIX = "[[T"
_SENTINEL_RE = re.compile(r"\[\[T(\d+)\]\]")
_ESCAPED_SENTINEL = "[[_ESC_T"


def tokenize_protected_text(text: str) -> tuple[str, list[str]]:
    """将源文本中的 URL、行内代码、字段名与数值替换为不可碰撞的顺序占位符 [[T0]]..."""
    if not text:
        return "", []
    # 先转义原文中可能已存在的同名占位符串
    safe = text.replace(_SENTINEL_PREFIX, _ESCAPED_SENTINEL)
    tokens: list[str] = []

    def _repl(m: re.Match[str]) -> str:
        idx = len(tokens)
        tokens.append(m.group(0))
        return f"[[T{idx}]]"

    masked = _PROTECT_PAT.sub(_repl, safe)
    return masked, tokens


def restore_and_verify_protected_text(
    orig_text: str,
    translated_masked: str,
    tokens: list[str],
    *,
    node_id: str,
    field_path: str,
) -> str:
    """校验模型输出的占位符归属、次数、顺序与安全性，并恢复原值。"""
    if not isinstance(translated_masked, str):
        raise SplitValidationError(
            f"{field_path} 必须为字符串。",
            code="BLOCK_TRANSLATION_INVALID",
            node_id=node_id,
            field_path=field_path,
        )
    if orig_text.strip() and not translated_masked.strip():
        raise SplitValidationError(
            f"{field_path} 删除了原本非空的内容。",
            code="BLOCK_TRANSLATION_INVALID",
            node_id=node_id,
            field_path=field_path,
        )
    if not orig_text.strip() and translated_masked.strip():
        raise SplitValidationError(
            f"{field_path} 原为空单元格/空节点，禁止凭空填充内容。",
            code="BLOCK_TRANSLATION_INVALID",
            node_id=node_id,
            field_path=field_path,
        )
    if not orig_text:
        return ""

    # 检查是否新增了 HTML 标签、URL、未经占位符的额外数字，或残留未翻译的中文字符（受保护 token 内的标识已掩码不误伤）
    stripped_of_tokens = _SENTINEL_RE.sub("", translated_masked)
    if _CJK_RE.search(stripped_of_tokens):
        raise SplitValidationError(
            f"{field_path} 为目标英文译文，严禁在受保护 token 之外出现中文字符。",
            code="BLOCK_TRANSLATION_INVALID",
            node_id=node_id,
            field_path=field_path,
        )
    if _URL_RE.search(stripped_of_tokens):
        raise SplitValidationError(
            f"{field_path} 检测到模型新增或改写了 URL。",
            code="BLOCK_TRANSLATION_INVALID",
            node_id=node_id,
            field_path=field_path,
        )
    if _HTML_TAG_RE.search(stripped_of_tokens):
        raise SplitValidationError(
            f"{field_path} 检测到模型新增了 HTML 标签。",
            code="BLOCK_TRANSLATION_INVALID",
            node_id=node_id,
            field_path=field_path,
        )
    if re.search(r"\d", stripped_of_tokens):
        raise SplitValidationError(
            f"{field_path} 检测到模型新增或修改了未受保护的数字。",
            code="BLOCK_TRANSLATION_INVALID",
            node_id=node_id,
            field_path=field_path,
        )

    found_indices = [int(m.group(1)) for m in _SENTINEL_RE.finditer(translated_masked)]
    expected_indices = list(range(len(tokens)))
    if Counter(found_indices) != Counter(expected_indices) or found_indices != expected_indices:
        raise SplitValidationError(
            f"{field_path} 受保护占位符的次数或顺序与原文不一致（期望 {expected_indices}，实际 {found_indices}）。",
            code="BLOCK_TRANSLATION_INVALID",
            node_id=node_id,
            field_path=field_path,
        )

    def _restore(m: re.Match[str]) -> str:
        return tokens[int(m.group(1))]

    restored = _SENTINEL_RE.sub(_restore, translated_masked)
    restored = restored.replace(_ESCAPED_SENTINEL, _SENTINEL_PREFIX)
    return restored


def prepare_blocks_for_translation(
    nodes: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """将选中的表格/列表转换为模型输入 payload 及服务端恢复上下文。"""
    payload_blocks: list[dict[str, Any]] = []
    ctx_by_id: dict[str, dict[str, Any]] = {}

    for node in nodes:
        ntype = str(node.get("type") or "")
        attrs = node.get("attrs") or {}
        nid = str(attrs.get("id") or "")
        if ntype == "protectedTable":
            headers = [str(h) for h in (attrs.get("headers") or [])]
            rows = [[str(c) for c in r] for r in (attrs.get("rows") or [])]
            shash = compute_table_source_hash(node)
            masked_headers: list[str] = []
            header_tokens: list[list[str]] = []
            for h in headers:
                mh, toks = tokenize_protected_text(h)
                masked_headers.append(mh)
                header_tokens.append(toks)
            masked_rows: list[list[str]] = []
            row_tokens: list[list[list[str]]] = []
            for r in rows:
                mr: list[str] = []
                rt: list[list[str]] = []
                for cell in r:
                    mc, toks = tokenize_protected_text(cell)
                    mr.append(mc)
                    rt.append(toks)
                masked_rows.append(mr)
                row_tokens.append(rt)
            payload_blocks.append(
                {
                    "id": nid,
                    "type": "protectedTable",
                    "sourceHash": shash,
                    "headers": masked_headers,
                    "rows": masked_rows,
                }
            )
            ctx_by_id[nid] = {
                "type": "protectedTable",
                "sourceHash": shash,
                "headers": headers,
                "rows": rows,
                "headerTokens": header_tokens,
                "rowTokens": row_tokens,
            }
        elif ntype in {"bulletList", "orderedList"}:
            ok_shape, reason = inspect_list_shape(node)
            if not ok_shape:
                raise SplitValidationError(
                    reason,
                    code="UNSUPPORTED_LIST_SHAPE",
                    node_id=nid,
                    field_path=f"blocks.{nid}",
                )
            start = None if ntype == "bulletList" else int(attrs.get("start") or 1)
            shash = compute_list_source_hash(node)
            orig_matrix = extract_list_text_matrix(node)
            masked_items: list[list[str]] = []
            item_tokens: list[list[list[str]]] = []
            # 检查行内 code 节点（原文已带 code mark 的文本整段锁定不译）
            li_nodes = node.get("content") or []
            code_flags: list[list[bool]] = []
            for li_idx, row in enumerate(orig_matrix):
                p = next((c for c in (li_nodes[li_idx].get("content") or []) if c.get("type") == "paragraph"), None)
                text_nodes = [c for c in ((p.get("content") or []) if p else []) if c.get("type") == "text"]
                m_row: list[str] = []
                t_row: list[list[str]] = []
                c_row: list[bool] = []
                for j, txt in enumerate(row):
                    is_code = bool(
                        j < len(text_nodes)
                        and any(isinstance(mk, dict) and mk.get("type") == "code" for mk in (text_nodes[j].get("marks") or []))
                    )
                    c_row.append(is_code)
                    if is_code and txt:
                        m_row.append("[[T0]]")
                        t_row.append([txt])
                    else:
                        mt, toks = tokenize_protected_text(txt)
                        m_row.append(mt)
                        t_row.append(toks)
                masked_items.append(m_row)
                item_tokens.append(t_row)
                code_flags.append(c_row)
            payload_blocks.append(
                {
                    "id": nid,
                    "type": ntype,
                    "sourceHash": shash,
                    "start": start,
                    "items": masked_items,
                }
            )
            ctx_by_id[nid] = {
                "type": ntype,
                "sourceHash": shash,
                "start": start,
                "origMatrix": orig_matrix,
                "itemTokens": item_tokens,
                "codeFlags": code_flags,
            }
        else:
            raise SplitValidationError(
                f"块 {nid}（类型 {ntype}）不支持通过 translate-blocks 补译。",
                code="UNSUPPORTED_BLOCK_TYPE",
                node_id=nid,
            )

    return payload_blocks, ctx_by_id


def validate_and_restore_translated_blocks(
    raw_response: Any,
    *,
    expected_block_ids: list[str],
    ctx_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """严格校验模型返回的表格/列表补译草案并恢复全部受保护 token（§3）。"""
    root = _require_exact_keys(raw_response, {"blocks"}, field_path="$", code="BLOCK_TRANSLATION_INVALID")
    blocks_raw = root["blocks"]
    if not isinstance(blocks_raw, list) or len(blocks_raw) != len(expected_block_ids):
        raise SplitValidationError(
            f"模型返回块数量（{len(blocks_raw) if isinstance(blocks_raw, list) else 0}）与请求块数量（{len(expected_block_ids)}）不一致。",
            code="BLOCK_TRANSLATION_INVALID",
            field_path="blocks",
        )

    seen_ids: set[str] = set()
    restored_by_id: dict[str, dict[str, Any]] = {}

    for b_idx, blk in enumerate(blocks_raw):
        bfp = f"blocks[{b_idx}]"
        if not isinstance(blk, dict):
            raise SplitValidationError(f"{bfp} 必须为对象。", code="BLOCK_TRANSLATION_INVALID", field_path=bfp)
        bid = str(blk.get("id") or "")
        if bid not in ctx_by_id:
            raise SplitValidationError(f"{bfp}.id「{bid}」不在本次请求块集合中。", code="BLOCK_TRANSLATION_INVALID", node_id=bid or None, field_path=f"{bfp}.id")
        if bid in seen_ids:
            raise SplitValidationError(f"模型返回了重复的块 ID：{bid}", code="BLOCK_TRANSLATION_INVALID", node_id=bid, field_path=f"{bfp}.id")
        seen_ids.add(bid)

        ctx = ctx_by_id[bid]
        btype = ctx["type"]
        if btype == "protectedTable":
            obj = _require_exact_keys(
                blk,
                {"id", "type", "sourceHash", "headersEn", "rowsEn"},
                field_path=bfp,
                node_id=bid,
                code="BLOCK_TRANSLATION_INVALID",
            )
            if obj["type"] != "protectedTable":
                raise SplitValidationError(f"{bfp}.type 与源块类型不符。", code="BLOCK_TRANSLATION_INVALID", node_id=bid, field_path=f"{bfp}.type")
            if obj["sourceHash"] != ctx["sourceHash"]:
                raise SplitValidationError(f"{bfp}.sourceHash 与源块指纹不一致。", code="BLOCK_TRANSLATION_INVALID", node_id=bid, field_path=f"{bfp}.sourceHash")

            headers_en_raw = obj["headersEn"]
            rows_en_raw = obj["rowsEn"]
            orig_headers: list[str] = ctx["headers"]
            orig_rows: list[list[str]] = ctx["rows"]

            if not isinstance(headers_en_raw, list) or len(headers_en_raw) != len(orig_headers):
                raise SplitValidationError(
                    f"表格 {bid} 的 headersEn 列数与源表不一致。",
                    code="BLOCK_TRANSLATION_INVALID",
                    node_id=bid,
                    field_path=f"{bfp}.headersEn",
                )
            if not isinstance(rows_en_raw, list) or len(rows_en_raw) != len(orig_rows):
                raise SplitValidationError(
                    f"表格 {bid} 的 rowsEn 行数与源表不一致。",
                    code="BLOCK_TRANSLATION_INVALID",
                    node_id=bid,
                    field_path=f"{bfp}.rowsEn",
                )

            restored_headers = [
                restore_and_verify_protected_text(
                    orig_headers[c_idx],
                    headers_en_raw[c_idx],
                    ctx["headerTokens"][c_idx],
                    node_id=bid,
                    field_path=f"{bfp}.headersEn[{c_idx}]",
                )
                for c_idx in range(len(orig_headers))
            ]
            restored_rows: list[list[str]] = []
            for r_idx, orig_row in enumerate(orig_rows):
                en_row = rows_en_raw[r_idx]
                if not isinstance(en_row, list) or len(en_row) != len(orig_row):
                    raise SplitValidationError(
                        f"表格 {bid} 第 {r_idx + 1} 行列数与源表不一致。",
                        code="BLOCK_TRANSLATION_INVALID",
                        node_id=bid,
                        field_path=f"{bfp}.rowsEn[{r_idx}]",
                    )
                restored_rows.append(
                    [
                        restore_and_verify_protected_text(
                            orig_row[c_idx],
                            en_row[c_idx],
                            ctx["rowTokens"][r_idx][c_idx],
                            node_id=bid,
                            field_path=f"{bfp}.rowsEn[{r_idx}][{c_idx}]",
                        )
                        for c_idx in range(len(orig_row))
                    ]
                )
            restored_by_id[bid] = {
                "id": bid,
                "type": "protectedTable",
                "sourceHash": ctx["sourceHash"],
                "headersEn": restored_headers,
                "rowsEn": restored_rows,
            }
        else:
            obj = _require_exact_keys(
                blk,
                {"id", "type", "sourceHash", "start", "enItems"},
                field_path=bfp,
                node_id=bid,
                code="BLOCK_TRANSLATION_INVALID",
            )
            if obj["type"] != btype:
                raise SplitValidationError(f"{bfp}.type 与源列表类型不符。", code="BLOCK_TRANSLATION_INVALID", node_id=bid, field_path=f"{bfp}.type")
            if obj["sourceHash"] != ctx["sourceHash"]:
                raise SplitValidationError(f"{bfp}.sourceHash 与源列表指纹不一致。", code="BLOCK_TRANSLATION_INVALID", node_id=bid, field_path=f"{bfp}.sourceHash")
            if obj["start"] != ctx["start"] or isinstance(obj["start"], bool):
                raise SplitValidationError(
                    f"列表 {bid} 的起始序号 start 不允许修改（期望 {ctx['start']}，实际 {obj['start']}）。",
                    code="BLOCK_TRANSLATION_INVALID",
                    node_id=bid,
                    field_path=f"{bfp}.start",
                )
            en_items_raw = obj["enItems"]
            orig_matrix: list[list[str]] = ctx["origMatrix"]
            if not isinstance(en_items_raw, list) or len(en_items_raw) != len(orig_matrix):
                raise SplitValidationError(
                    f"列表 {bid} 的 enItems 项数与原文不一致。",
                    code="BLOCK_TRANSLATION_INVALID",
                    node_id=bid,
                    field_path=f"{bfp}.enItems",
                )
            restored_matrix: list[list[str]] = []
            for i_idx, orig_row in enumerate(orig_matrix):
                en_row = en_items_raw[i_idx]
                if not isinstance(en_row, list) or len(en_row) != len(orig_row):
                    raise SplitValidationError(
                        f"列表 {bid} 第 {i_idx + 1} 项的行内节点数与原文不一致。",
                        code="BLOCK_TRANSLATION_INVALID",
                        node_id=bid,
                        field_path=f"{bfp}.enItems[{i_idx}]",
                    )
                restored_matrix.append(
                    [
                        restore_and_verify_protected_text(
                            orig_row[j_idx],
                            en_row[j_idx],
                            ctx["itemTokens"][i_idx][j_idx],
                            node_id=bid,
                            field_path=f"{bfp}.enItems[{i_idx}][{j_idx}]",
                        )
                        for j_idx in range(len(orig_row))
                    ]
                )
            restored_by_id[bid] = {
                "id": bid,
                "type": btype,
                "sourceHash": ctx["sourceHash"],
                "start": ctx["start"],
                "enItems": restored_matrix,
            }

    if seen_ids != set(expected_block_ids):
        raise SplitValidationError("模型返回块 ID 集合与请求不完全一致。", code="BLOCK_TRANSLATION_INVALID", field_path="blocks")

    return [restored_by_id[bid] for bid in expected_block_ids]
