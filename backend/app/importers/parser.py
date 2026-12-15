"""将纯文本、Markdown 与 Word (.docx) 解析为带稳定 ID 的 Tiptap 文档 JSON。"""

from __future__ import annotations

import io
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import docx
from docx.oxml.ns import qn


class ImportErrorDetail(ValueError):
    """可向前端返回的可执行导入错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ExtractedImage:
    node_id: str
    filename: str
    data: bytes
    alt: str = ""


@dataclass
class ImportResult:
    title: str
    title_en: str
    document: dict[str, Any]
    raw_text: str
    warnings: list[str] = field(default_factory=list)
    missing_images: list[dict[str, str]] = field(default_factory=list)
    embedded_images: list[ExtractedImage] = field(default_factory=list)
    snippet: str = ""


def _nid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def _looks_like_en_companion(text: str) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return False
    # 不把单行 SQL / HL7 / 终端命令误判成英文译文（必须带词边界与空白，避免误伤 Dropped / Updated 等英文词）
    if re.match(
        r"^(?:(?:SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\s+|(?:MSH|PID|OBX)\||(ping|tnc|netstat|curl)\s+)",
        cleaned,
        re.I,
    ):
        return False
    latin_chars = len(re.findall(r"[A-Za-z]", cleaned))
    cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", cleaned))
    if latin_chars < 3:
        return False
    if cjk_chars == 0:
        return True
    # 允许英文译文中夹杂少量中文人名/专有名词（如 "Verify Patient 张伟 (P10086)"）
    return latin_chars >= 12 and cjk_chars <= max(4, latin_chars // 5)


# 行内 Markdown 标记解析（支持 `code`、**bold**、==highlight==、++underline++、*italic*、[text](https://...)）
_INLINE_TOKEN_RE = re.compile(
    r"`([^`\n]+)`"
    r"|\*\*([^*\n]+?)\*\*"
    r"|==([^=\n]+?)=="
    r"|\+\+([^+\n]+?)\+\+"
    r"|\[([^\]]+)\]\((https?://[^)\s]+)\)"
    r"|\*([^*\n]+?)\*"
)
_NESTED_CODE_RE = re.compile(r"`([^`\n]+)`")


def _emit_with_nested_code(text: str, base_marks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pos = 0
    for m in _NESTED_CODE_RE.finditer(text):
        if m.start() > pos:
            out.append({"type": "text", "text": text[pos : m.start()], "marks": [dict(mk) for mk in base_marks]})
        out.append({"type": "text", "text": m.group(1), "marks": [dict(mk) for mk in base_marks] + [{"type": "code"}]})
        pos = m.end()
    if pos < len(text):
        out.append({"type": "text", "text": text[pos:], "marks": [dict(mk) for mk in base_marks]})
    return out


def parse_inline_to_tiptap(text: str) -> list[dict[str, Any]]:
    """将带行内语法的文本转为 Tiptap inline nodes，保留换行与全部行内标记（含嵌套行内代码）。"""
    if not text:
        return []
    nodes: list[dict[str, Any]] = []
    lines = text.split("\n")
    for line_idx, line in enumerate(lines):
        if line_idx > 0:
            nodes.append({"type": "hardBreak"})
        pos = 0
        for match in _INLINE_TOKEN_RE.finditer(line):
            if match.start() > pos:
                nodes.append({"type": "text", "text": line[pos : match.start()]})
            if match.group(1) is not None:
                nodes.append({"type": "text", "text": match.group(1), "marks": [{"type": "code"}]})
            elif match.group(2) is not None:
                nodes.extend(_emit_with_nested_code(match.group(2), [{"type": "bold"}]))
            elif match.group(3) is not None:
                nodes.extend(_emit_with_nested_code(match.group(3), [{"type": "highlight"}]))
            elif match.group(4) is not None:
                nodes.extend(_emit_with_nested_code(match.group(4), [{"type": "underline"}]))
            elif match.group(5) is not None and match.group(6) is not None:
                nodes.append(
                    {
                        "type": "text",
                        "text": match.group(5),
                        "marks": [{"type": "link", "attrs": {"href": match.group(6)}}],
                    }
                )
            elif match.group(7) is not None:
                nodes.extend(_emit_with_nested_code(match.group(7), [{"type": "italic"}]))
            pos = match.end()
        if pos < len(line):
            nodes.append({"type": "text", "text": line[pos:]})
    return nodes


def make_bilingual_pair(
    zh_nodes: list[dict[str, Any]],
    en_nodes: list[dict[str, Any]] | None = None,
    *,
    tag: str = "p",
    pair_id: str | None = None,
    en_ready: bool | None = None,
) -> dict[str, Any]:
    en_list = en_nodes or []
    ready = bool(en_list) if en_ready is None else en_ready
    return {
        "type": "bilingualPair",
        "attrs": {
            "pairId": pair_id or _nid("p"),
            "tag": tag if tag in ("blockquote", "elder", "robot") else "p",
            "enReady": ready,
            "userEdited": False,
            "proseNote": None,
        },
        "content": [
            {"type": "zhParagraph", "content": zh_nodes},
            {"type": "enParagraph", "content": en_list},
        ],
    }


def make_bilingual_heading(
    zh_nodes: list[dict[str, Any]],
    en_nodes: list[dict[str, Any]] | None = None,
    *,
    level: int = 2,
    node_id: str | None = None,
    en_ready: bool | None = None,
) -> dict[str, Any]:
    en_list = en_nodes or []
    ready = bool(en_list) if en_ready is None else en_ready
    clamped = 2 if level <= 2 else (3 if level == 3 else 4)
    return {
        "type": "bilingualHeading",
        "attrs": {
            "id": node_id or _nid("h"),
            "level": clamped,
            "enReady": ready,
            "userEdited": False,
        },
        "content": [
            {"type": "zhHeading", "content": zh_nodes},
            {"type": "enHeading", "content": en_list},
        ],
    }


def _split_title_bilingual(raw_title: str) -> tuple[str, str]:
    for sep in (" // ", " · "):
        if sep in raw_title:
            left, right = raw_title.split(sep, 1)
            if _has_cjk(left) and not _has_cjk(right) and re.search(r"[A-Za-z]{2,}", right):
                return left.strip(), right.strip()
    return raw_title.strip(), ""


def _parse_table_lines(lines: list[str]) -> dict[str, Any] | None:
    if len(lines) < 2:
        return None

    def split_row(row: str) -> list[str]:
        s = row.strip()
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|"):
            s = s[:-1]
        return [cell.strip() for cell in s.split("|")]

    sep_cells = split_row(lines[1])
    if not sep_cells or not all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in sep_cells):
        return None
    alignments = []
    for c in sep_cells:
        c_clean = c.replace(" ", "")
        if c_clean.startswith(":") and c_clean.endswith(":"):
            alignments.append("center")
        elif c_clean.endswith(":"):
            alignments.append("right")
        else:
            alignments.append("left")
    headers = split_row(lines[0])
    rows = [split_row(line) for line in lines[2:] if line.strip()]
    return {
        "type": "protectedTable",
        "attrs": {
            "id": _nid("tbl"),
            "headers": headers,
            "alignments": alignments,
            "rows": rows,
        },
    }


_IMAGE_LINE_RE = re.compile(r'^!\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)\s*$')
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_UL_RE = re.compile(r"^[-*+]\s+(.+)$")
_OL_RE = re.compile(r"^(\d+)\.\s+(.+)$")
_CODE_ITEM_RE = re.compile(
    r"^(?:[A-Za-z][A-Za-z0-9._/-]{1,18}|\([0-9A-Fa-f]{4},[0-9A-Fa-f]{4}\))\s*[：:]\s*\S+"
)
_PARA_END_RE = re.compile(r"[。！？；…：:][”’」』）)\]]*$")


def _looks_like_plain_title_line(text: str) -> bool:
    s = text.strip()
    if not (4 <= len(s) <= 64 and _has_cjk(s)):
        return False
    if re.search(r"[。；;]|[，,：:、.]$", s):
        return False
    if _INLINE_TOKEN_RE.search(s):
        return False
    return True


def _is_code_item_line(text: str) -> bool:
    s = text.strip()
    if not s or len(s) > 48:
        return False
    if re.search(r"[。！？]$", s):
        return False
    return bool(_CODE_ITEM_RE.match(s))


def _has_markdown_block_syntax(lines: list[str]) -> bool:
    for idx, line in enumerate(lines):
        s = line.strip()
        if (
            s.startswith("```")
            or _HEADING_RE.match(s)
            or _IMAGE_LINE_RE.match(s)
            or s.startswith(">")
            or _UL_RE.match(s)
            or _OL_RE.match(s)
            or re.fullmatch(r"([-*_])\1{2,}", s)
        ):
            return True
        if "|" in s and idx + 1 < len(lines) and "|" in lines[idx + 1]:
            if _parse_table_lines(lines[idx : idx + 2]) is not None:
                return True
    return False


def _split_single_newline_chinese_paragraphs(lines: list[str]) -> list[str] | None:
    """仅对无空行分段、分段特征明确的中文为主纯文本按行拆段；判断不清时返回 None 沿用原解析。"""
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    trimmed = [lines[i].strip() for i in range(start, end)]
    if len(trimmed) < 3 or any(not line for line in trimmed):
        return None
    if _has_markdown_block_syntax(trimmed):
        return None
    if any(_looks_like_en_companion(line) for line in trimmed):
        return None

    joined = "\n".join(trimmed)
    cjk_total = len(re.findall(r"[\u4e00-\u9fff]", joined))
    latin_total = len(re.findall(r"[A-Za-z]", joined))
    if cjk_total < 60 or cjk_total < latin_total:
        return None

    body_start = 1 if _looks_like_plain_title_line(trimmed[0]) else 0
    body_lines = trimmed[body_start:]
    prose_lines = [line for line in body_lines if not _is_code_item_line(line)]
    if len(prose_lines) < 2:
        return None

    # 判断分段特征：非末段的正文行应绝大多数以中文句末标点或引出冒号结尾，以区分 Markdown 软换行
    check_lines = prose_lines[:-1]
    ended_count = sum(1 for line in check_lines if _PARA_END_RE.search(line))
    if ended_count / len(check_lines) < 0.8:
        return None
    # 同时要求最后一行也有标点或正文达到明显多段形态，避免误拆诗行/短标签列表
    if not _PARA_END_RE.search(prose_lines[-1]) and len(prose_lines) < 3:
        return None

    paragraphs: list[str] = []
    if body_start == 1:
        paragraphs.append(trimmed[0])

    idx = 0
    while idx < len(body_lines):
        if _is_code_item_line(body_lines[idx]):
            j = idx + 1
            while j < len(body_lines) and _is_code_item_line(body_lines[j]):
                j += 1
            if j - idx >= 2:
                paragraphs.append("\n".join(body_lines[idx:j]))
                idx = j
                continue
        paragraphs.append(body_lines[idx])
        idx += 1

    return paragraphs if len(paragraphs) >= 2 else None


def _extract_plain_snippet(nodes: list[dict[str, Any]], limit: int = 120) -> str:
    parts: list[str] = []

    def walk(node: dict[str, Any]) -> None:
        if node.get("type") == "text":
            parts.append(node.get("text", ""))
            return
        for child in node.get("content") or []:
            walk(child)
            if sum(len(p) for p in parts) >= limit:
                return

    for n in nodes:
        walk(n)
        if sum(len(p) for p in parts) >= limit:
            break
    return " ".join("".join(parts).split())[:limit]


def _standalone_title(blocks: list[dict[str, Any]]) -> str:
    """富文本粘贴可能只留下独立的标题行。保留单段稿、完整句和多行正文。"""
    if len(blocks) < 2 or blocks[0].get("type") != "bilingualPair":
        return ""
    first = blocks[0]
    if first["attrs"].get("tag") != "p" or first["attrs"].get("enReady"):
        return ""
    nodes = first["content"][0]["content"]
    if any(n["type"] != "text" or n.get("marks") for n in nodes):
        return ""
    line = "".join(n["text"] for n in nodes).strip()
    if not (4 <= len(line) <= 64 and _has_cjk(line)) or re.search(r"[。；;]|[，,：:、.]$", line):
        return ""
    return line


def parse_markdown_text(raw_text: str, *, title_override: str | None = None) -> ImportResult:
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    if not normalized.strip():
        raise ImportErrorDetail("EMPTY_INPUT", "正文内容为空，请粘贴中文稿或上传非空文件。")

    lines = normalized.split("\n")
    blocks: list[dict[str, Any]] = []
    warnings: list[str] = []
    missing_images: list[dict[str, str]] = []
    extracted_title = ""
    extracted_title_en = ""

    single_nl_paras = _split_single_newline_chinese_paragraphs(lines)
    if single_nl_paras is not None:
        for para_text in single_nl_paras:
            blocks.append(
                make_bilingual_pair(
                    parse_inline_to_tiptap(para_text),
                    [],
                    tag="p",
                    en_ready=False,
                )
            )
        total = 0
    else:
        total = len(lines)

    i = 0
    while i < total:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # 1. Fenced code block
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: list[str] = []
            i += 1
            while i < total and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < total:
                i += 1
            code_text = "\n".join(code_lines)
            blocks.append(
                {
                    "type": "protectedCodeBlock",
                    "attrs": {
                        "id": _nid("code"),
                        "language": lang or ("hl7" if code_text.startswith("MSH|") else ""),
                    },
                    "content": [{"type": "text", "text": code_text}] if code_text else [],
                }
            )
            continue

        # 2. Horizontal rule
        if re.fullmatch(r"([-*_])\1{2,}", stripped):
            blocks.append({"type": "horizontalRule"})
            i += 1
            continue

        # 3. Heading
        h_match = _HEADING_RE.match(stripped)
        if h_match:
            level = len(h_match.group(1))
            heading_body = h_match.group(2).strip()
            if level == 1 and not extracted_title:
                extracted_title, extracted_title_en = _split_title_bilingual(heading_body)
            else:
                if " // " in heading_body:
                    zh_h, en_h = heading_body.split(" // ", 1)
                else:
                    zh_h, en_h = heading_body, ""
                blocks.append(
                    make_bilingual_heading(
                        parse_inline_to_tiptap(zh_h.strip()),
                        parse_inline_to_tiptap(en_h.strip()) if en_h.strip() else [],
                        level=max(2, level),
                    )
                )
            i += 1
            continue

        # 4. Standalone image
        img_match = _IMAGE_LINE_RE.match(stripped)
        if img_match:
            alt_text = img_match.group(1).strip()
            src_raw = img_match.group(2).strip()
            title_text = (img_match.group(3) or "").strip()
            caption_raw = title_text or alt_text
            if " // " in caption_raw:
                cap_zh, cap_en = [s.strip() for s in caption_raw.split(" // ", 1)]
            else:
                cap_zh, cap_en = caption_raw, ""

            node_id = _nid("img")
            parsed_url = urlsplit(src_raw)
            is_external = parsed_url.scheme in {"http", "https"} or src_raw.startswith("//")
            if is_external:
                warnings.append(f"检测到外链图片「{src_raw}」，服务端不自动抓取外部 URL，请在工作台原位上传本地成图。")
                missing_images.append({"nodeId": node_id, "src": src_raw, "caption": cap_zh or src_raw})
            else:
                missing_images.append({"nodeId": node_id, "src": src_raw, "caption": cap_zh or src_raw})

            blocks.append(
                {
                    "type": "originalImage",
                    "attrs": {
                        "id": node_id,
                        "src": src_raw,
                        "alt": alt_text,
                        "captionZh": cap_zh,
                        "captionEn": cap_en,
                        "assetId": None,
                        "missing": True,
                    },
                }
            )
            i += 1
            continue

        # 5. Markdown table
        if "|" in stripped and i + 1 < total and "|" in lines[i + 1]:
            tbl_lines = [line]
            j = i + 1
            while j < total and lines[j].strip() and "|" in lines[j]:
                tbl_lines.append(lines[j])
                j += 1
            table_node = _parse_table_lines(tbl_lines)
            if table_node is not None:
                blocks.append(table_node)
                i = j
                continue

        # 6. Blockquote
        if stripped.startswith(">"):
            q_groups: list[list[str]] = [[]]
            while i < total and lines[i].strip().startswith(">"):
                q_text = re.sub(r"^>\s?", "", lines[i].strip())
                if not q_text:
                    if q_groups[-1]:
                        q_groups.append([])
                else:
                    q_groups[-1].append(q_text)
                i += 1
            q_paras = ["\n".join(g).strip() for g in q_groups if g]
            quote_tag = "blockquote"
            if q_paras:
                marker = re.match(r"^\[!(MASTER|ROBOT)\]\s*", q_paras[0])
                if marker and (len(q_paras) > 1 or q_paras[0][marker.end():]):
                    quote_tag = "elder" if marker[1] == "MASTER" else "robot"
                    q_paras[0] = q_paras[0][marker.end():]
                    if not q_paras[0]:
                        q_paras.pop(0)
            q_idx = 0
            while q_idx < len(q_paras):
                cur = q_paras[q_idx]
                if (
                    q_idx + 1 < len(q_paras)
                    and _has_cjk(cur)
                    and _looks_like_en_companion(q_paras[q_idx + 1])
                ):
                    blocks.append(
                        make_bilingual_pair(
                            parse_inline_to_tiptap(cur),
                            parse_inline_to_tiptap(q_paras[q_idx + 1]),
                            tag=quote_tag,
                            en_ready=True,
                        )
                    )
                    q_idx += 2
                else:
                    blocks.append(
                        make_bilingual_pair(
                            parse_inline_to_tiptap(cur),
                            [],
                            tag=quote_tag,
                            en_ready=False,
                        )
                    )
                    q_idx += 1
            continue

        # 7. Unordered / Ordered lists
        if _UL_RE.match(stripped) or _OL_RE.match(stripped):
            is_ordered = bool(_OL_RE.match(stripped))
            list_type = "orderedList" if is_ordered else "bulletList"
            items: list[dict[str, Any]] = []
            start_num = 1
            if is_ordered:
                start_num = int(_OL_RE.match(stripped).group(1))
            while i < total:
                s = lines[i].strip()
                m = _OL_RE.match(s) if is_ordered else _UL_RE.match(s)
                if not m:
                    break
                item_text = m.group(2) if is_ordered else m.group(1)
                items.append(
                    {
                        "type": "listItem",
                        "content": [{"type": "paragraph", "content": parse_inline_to_tiptap(item_text)}],
                    }
                )
                i += 1
            list_node: dict[str, Any] = {"type": list_type, "content": items}
            if is_ordered:
                list_node["attrs"] = {"start": start_num}
            blocks.append(list_node)
            continue

        # 8. Regular paragraph (collect consecutive non-special lines)
        p_lines = [line]
        i += 1
        while i < total:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith("```")
                or _HEADING_RE.match(nxt)
                or _IMAGE_LINE_RE.match(nxt)
                or nxt.startswith(">")
                or _UL_RE.match(nxt)
                or _OL_RE.match(nxt)
                or re.fullmatch(r"([-*_])\1{2,}", nxt)
            ):
                break
            p_lines.append(lines[i])
            i += 1
        para_text = "\n".join(l.strip() for l in p_lines).strip()

        # 如果前一个块是尚未配对的中文段落，且本段是紧随其后的英文译文，则沿用已有双语配对
        if (
            blocks
            and blocks[-1].get("type") == "bilingualPair"
            and blocks[-1]["attrs"].get("tag") == "p"
            and not blocks[-1]["attrs"].get("enReady")
            and _looks_like_en_companion(para_text)
        ):
            prev_zh_text = _extract_plain_snippet([blocks[-1]["content"][0]], limit=500)
            if _has_cjk(prev_zh_text):
                blocks[-1]["content"][1]["content"] = parse_inline_to_tiptap(para_text)
                blocks[-1]["attrs"]["enReady"] = True
                continue

        blocks.append(
            make_bilingual_pair(
                parse_inline_to_tiptap(para_text),
                [],
                tag="p",
                en_ready=False,
            )
        )

    final_title = (title_override or "").strip() or extracted_title
    if not extracted_title:
        standalone = _standalone_title(blocks)
        if standalone and (not final_title or final_title == standalone):
            final_title = standalone
            blocks.pop(0)
    if not final_title:
        first_snippet = _extract_plain_snippet(blocks, limit=36)
        final_title = first_snippet or "未命名稿件"

    if not blocks:
        blocks = [make_bilingual_pair(parse_inline_to_tiptap(final_title), [], tag="p", en_ready=False)]

    doc = {"type": "doc", "content": blocks}
    return ImportResult(
        title=final_title,
        title_en=extracted_title_en,
        document=doc,
        raw_text=normalized,
        warnings=warnings,
        missing_images=missing_images,
        snippet=_extract_plain_snippet(blocks, limit=120),
    )


def _runs_to_tiptap_inline(paragraph: docx.text.paragraph.Paragraph) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for run in paragraph.runs:
        text = run.text
        if not text:
            continue
        marks: list[dict[str, Any]] = []
        if run.bold:
            marks.append({"type": "bold"})
        if run.italic:
            marks.append({"type": "italic"})
        if run.underline:
            marks.append({"type": "underline"})
        if run.font and run.font.highlight_color is not None:
            marks.append({"type": "highlight"})
        parts = text.split("\n")
        for idx, part in enumerate(parts):
            if idx > 0:
                nodes.append({"type": "hardBreak"})
            if part:
                node: dict[str, Any] = {"type": "text", "text": part}
                if marks:
                    node["marks"] = [dict(m) for m in marks]
                nodes.append(node)
    if not nodes and paragraph.text.strip():
        nodes = parse_inline_to_tiptap(paragraph.text.strip())
    return nodes


def parse_docx_bytes(
    data: bytes,
    *,
    filename: str = "document.docx",
    max_bytes: int = 10 * 1024 * 1024,
    max_uncompressed_bytes: int = 30 * 1024 * 1024,
    title_override: str | None = None,
) -> ImportResult:
    if not data:
        raise ImportErrorDetail("EMPTY_FILE", "上传的 Word 文件为空，请重新选择或直接粘贴正文。")
    if len(data) > max_bytes:
        raise ImportErrorDetail("FILE_TOO_LARGE", f"Word 文件超过 {max_bytes // (1024 * 1024)} MB 上限，请精简图片或改粘贴正文。")

    # 校验 ZIP 结构与解压后体积（防解压炸弹与损坏/加密文档）
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            if "EncryptedPackage" in names or "EncryptionInfo" in names:
                raise ImportErrorDetail("DOCX_ENCRYPTED", "该 Word 文档已加密，请先解除密码保护后重传，或直接粘贴正文。")
            total_uncompressed = sum(info.file_size for info in zf.infolist())
            if total_uncompressed > max_uncompressed_bytes:
                raise ImportErrorDetail("DOCX_DECOMPRESS_LIMIT", "Word 文件解压体积过大，已拦截。请移除高分辨率嵌入附件后重试。")
    except ImportErrorDetail:
        raise
    except zipfile.BadZipFile:
        raise ImportErrorDetail("DOCX_INVALID", "无法解析该 Word 文件（可能已损坏或为旧版 .doc 格式），请另存为 .docx 或直接粘贴正文。")

    try:
        word_doc = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ImportErrorDetail("DOCX_PARSE_FAILED", f"Word 文件解析失败（{type(exc).__name__}），请直接粘贴正文。") from exc

    warnings: list[str] = []
    embedded_images: list[ExtractedImage] = []
    blocks: list[dict[str, Any]] = []
    raw_lines: list[str] = []
    extracted_title = ""
    extracted_title_en = ""

    # 检查不支持的 Word 复杂结构
    body_xml = word_doc.element.body
    if body_xml.findall(f".//{qn('w:txbxContent')}"):
        warnings.append("检测到 Word 文本框内容，当前版本未自动提取文本框内文字，请核对是否需要手动补充。")
    if body_xml.findall(".//{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"):
        warnings.append("检测到 Word 数学公式对象，请核对公式是否需要改写为纯文本或代码块。")

    para_map = {p._element: p for p in word_doc.paragraphs}
    table_map = {t._element: t for t in word_doc.tables}

    for child in body_xml.iterchildren():
        if child in para_map:
            p = para_map[child]
            # 先提取段落中内嵌图片
            blips = child.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/main}blip")
            for blip in blips:
                rid = blip.get(qn("r:embed"))
                if rid and rid in word_doc.part.related_parts:
                    img_part = word_doc.part.related_parts[rid]
                    node_id = _nid("img")
                    ext = Path(str(img_part.partname)).suffix.lower() or ".png"
                    img_name = f"docx-{node_id}{ext}"
                    embedded_images.append(
                        ExtractedImage(node_id=node_id, filename=img_name, data=img_part.blob, alt=img_name)
                    )
                    blocks.append(
                        {
                            "type": "originalImage",
                            "attrs": {
                                "id": node_id,
                                "src": img_name,
                                "alt": "",
                                "captionZh": "",
                                "captionEn": "",
                                "assetId": None,
                                "missing": False,
                            },
                        }
                    )

            text = p.text.strip()
            if not text:
                continue
            raw_lines.append(text)
            style_name = (p.style.name or "").lower() if p.style else ""

            if style_name in {"title", "heading 1", "标题", "标题 1"} and not extracted_title:
                extracted_title, extracted_title_en = _split_title_bilingual(text)
                continue

            if style_name.startswith(("heading ", "标题 ")):
                m_lvl = re.search(r"(\d+)", style_name)
                lvl = int(m_lvl.group(1)) if m_lvl else 2
                if " // " in text:
                    zh_h, en_h = text.split(" // ", 1)
                    blocks.append(
                        make_bilingual_heading(
                            parse_inline_to_tiptap(zh_h.strip()),
                            parse_inline_to_tiptap(en_h.strip()),
                            level=max(2, lvl),
                        )
                    )
                else:
                    blocks.append(make_bilingual_heading(_runs_to_tiptap_inline(p), [], level=max(2, lvl)))
                continue

            # 普通段落：沿用已有双语配对
            inline_nodes = _runs_to_tiptap_inline(p)
            if (
                blocks
                and blocks[-1].get("type") == "bilingualPair"
                and blocks[-1]["attrs"].get("tag") == "p"
                and not blocks[-1]["attrs"].get("enReady")
                and _looks_like_en_companion(text)
            ):
                prev_zh = _extract_plain_snippet([blocks[-1]["content"][0]], limit=500)
                if _has_cjk(prev_zh):
                    blocks[-1]["content"][1]["content"] = inline_nodes
                    blocks[-1]["attrs"]["enReady"] = True
                    continue

            blocks.append(make_bilingual_pair(inline_nodes, [], tag="p", en_ready=False))

        elif child in table_map:
            tbl = table_map[child]
            rows_data = [[cell.text.strip().replace("\n", " ") for cell in row.cells] for row in tbl.rows]
            if not rows_data:
                continue
            headers = rows_data[0]
            body_rows = rows_data[1:]
            raw_lines.append(" | ".join(headers))
            blocks.append(
                {
                    "type": "protectedTable",
                    "attrs": {
                        "id": _nid("tbl"),
                        "headers": headers,
                        "alignments": ["left"] * len(headers),
                        "rows": body_rows,
                    },
                }
            )

    if not blocks and not extracted_title:
        raise ImportErrorDetail("EMPTY_DOCX", "未从该 Word 文档中读取到可用正文或图片，请尝试直接复制粘贴正文。")

    final_title = (title_override or "").strip() or extracted_title or Path(filename).stem or "未命名稿件"
    if not blocks:
        blocks = [make_bilingual_pair(parse_inline_to_tiptap(final_title), [], tag="p", en_ready=False)]

    return ImportResult(
        title=final_title,
        title_en=extracted_title_en,
        document={"type": "doc", "content": blocks},
        raw_text="\n\n".join(raw_lines) or final_title,
        warnings=warnings,
        missing_images=[],
        embedded_images=embedded_images,
        snippet=_extract_plain_snippet(blocks, limit=120),
    )
