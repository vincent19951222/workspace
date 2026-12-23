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


def _format_gfm_table(rows: list[list[str]]) -> str:
    max_cols = max(len(r) for r in rows)
    def fmt_row(cells: list[str]) -> str:
        padded = [c.strip().replace("|", "\\|") for c in cells[:max_cols]]
        while len(padded) < max_cols:
            padded.append("")
        return f"| {' | '.join(padded)} |"

    sep = f"| {' | '.join('---' for _ in range(max_cols))} |"
    return "\n".join([fmt_row(rows[0]), sep, *[fmt_row(r) for r in rows[1:]]])


_GLUED_SEQ_ID_SUFFIX_RE = re.compile(r"^(.*?)((?:0\d{2}))$")
_GLUED_TIME_SUFFIX_RE = re.compile(r"^(.*?)(\d{2}:\d{2})$")


def _try_split_glued_tsv_line(line: str) -> str | None:
    """保守拆分丢失行换行的单行粘连 TSV 表格（仅在存在严格等距递增编号或时间边界时生效）。"""
    if "\t" not in line or line.count("\t") < 3:
        return None

    # 若首列之前粘连了中文引导句（以 。/： 结尾），先拆分引导句
    prefix = ""
    table_part = line.strip()
    first_tab = table_part.find("\t")
    if first_tab > 0:
        head_seg = table_part[:first_tab]
        m_intro = re.match(r"^(.+?[。！？!?])\s*([^\s。！？!?].*)$", head_seg)
        if m_intro:
            prefix = m_intro.group(1).strip()
            table_part = m_intro.group(2) + table_part[first_tab:]

    tokens = table_part.split("\t")
    if len(tokens) < 4:
        return None

    for kind, pattern in (("seq", _GLUED_SEQ_ID_SUFFIX_RE), ("time", _GLUED_TIME_SUFFIX_RE)):
        matches: list[tuple[int, str, str]] = []
        for idx in range(1, len(tokens) - 1):
            m = pattern.match(tokens[idx].strip())
            if m and m.group(1).strip():
                matches.append((idx, m.group(1).strip(), m.group(2)))
        if len(matches) < 2:
            continue

        # 校验边界下标是否构成严格等差数列 step, 2*step, ..., m*step，且总 token 数精确匹配
        step = matches[0][0]
        if step < 1:
            continue
        expected_indices = [step * (k + 1) for k in range(len(matches))]
        if [m[0] for m in matches] != expected_indices:
            continue
        if len(tokens) != step * (len(matches) + 1) + 1:
            continue

        # 校验编号/时间单调递增，避免误拆普通含数字文本
        keys = [m[2] for m in matches]
        if kind == "seq":
            nums = [int(k) for k in keys]
            if any(nums[i] >= nums[i + 1] for i in range(len(nums) - 1)):
                continue
        else:
            if any(keys[i] >= keys[i + 1] for i in range(len(keys) - 1)):
                continue

        # 重建规范二维表：共 len(matches) + 1 行（含表头），每行 step + 1 列
        match_by_idx = {idx: (left, row_key) for idx, left, row_key in matches}
        rows: list[list[str]] = []
        cur_row: list[str] = [tokens[0].strip()]
        for idx in range(1, len(tokens)):
            if idx in match_by_idx:
                left, row_key = match_by_idx[idx]
                cur_row.append(left)
                rows.append(cur_row)
                cur_row = [row_key]
            else:
                cur_row.append(tokens[idx].strip())
        if cur_row:
            rows.append(cur_row)

        if len(rows) >= 3 and len({len(r) for r in rows}) == 1 and len(rows[0]) >= 2:
            md_table = _format_gfm_table(rows)
            if prefix:
                return f"{prefix}\n\n{md_table}"
            return md_table
    return None


_GLUED_SECTION_MARKER_RE = re.compile(r"([。！？!?][”’」』）)\]]*)\s*((?:0\d|[1-9]\d?)\s*[｜|]\s*)")
_SECTION_QMARK_SPLIT_RE = re.compile(r"^((?:0\d|[1-9]\d?)\s*[｜|]\s*[^。！？!?\n]{2,36}[？?！!])\s*(\S.*)$")
_STANDALONE_NUM_SECTION_RE = re.compile(r"^(?:0\d|[1-9]\d?)\s*[｜|]\s*[^。；;：:\n]{2,36}(?<![，,、])$")

_GLUED_SQL_RE = re.compile(
    r"(SELECT\s+[^;\n]{1,120}?FROM\s+[^;\n]{1,120}?(?:WHERE\s+[^;\n]{1,220}?)?;)",
    re.I,
)
_SQL_MISSING_SPACE_RE = re.compile(
    r"(?<=[^\s(])(FROM|WHERE|AND|OR|ORDER\s+BY|GROUP\s+BY|HAVING|LIMIT)\b",
    re.I,
)
_SQL_CLAUSE_BREAK_RE = re.compile(
    r"\s+(FROM|WHERE|AND|OR|ORDER\s+BY|GROUP\s+BY|HAVING|LIMIT)\b",
    re.I,
)


def _try_extract_glued_sql(line: str) -> str | None:
    """仅对明显粘连的单行 SQL（与中文正文粘连或关键字缺空格）拆分为 ```sql 受保护代码块。"""
    if "`" in line or "SELECT" not in line.upper():
        return None
    m = _GLUED_SQL_RE.search(line)
    if not m:
        return None
    sql_raw = m.group(1).strip()
    before = line[: m.start()].strip()
    after = line[m.end() :].strip()
    has_missing_space = bool(_SQL_MISSING_SPACE_RE.search(sql_raw))
    is_glued_to_prose = bool((before and _has_cjk(before)) or (after and _has_cjk(after)))
    if not (has_missing_space or is_glued_to_prose):
        return None

    sql_fmt = _SQL_MISSING_SPACE_RE.sub(r"\n\1", sql_raw)
    sql_fmt = _SQL_CLAUSE_BREAK_RE.sub(r"\n\1", sql_fmt)
    sql_fmt = "\n".join(part.strip() for part in sql_fmt.split("\n") if part.strip())

    parts: list[str] = []
    if before:
        parts.append(before)
    parts.append(f"```sql\n{sql_fmt}\n```")
    if after:
        parts.append(after)
    return "\n\n".join(parts)


def _split_glued_sections_in_line(line: str) -> list[str]:
    """拆分句末标点后紧贴的编号章节（如 `。01｜...？正文`），无标点时不强行猜切。"""
    stripped = line.strip()
    if not stripped or stripped.startswith(("#", "|", ">", "```")):
        return [line]

    chunks: list[str] = []
    rest = stripped
    while True:
        m = _GLUED_SECTION_MARKER_RE.search(rest)
        if not m:
            break
        left = rest[: m.end(1)].strip()
        if left:
            chunks.append(left)
        rest = rest[m.start(2) :].strip()
    if rest:
        chunks.append(rest)

    if len(chunks) == 1:
        # 检查是否原本就以 `01｜...？正文` 开头
        m_q = _SECTION_QMARK_SPLIT_RE.match(chunks[0])
        if m_q:
            return [f"## {m_q.group(1).strip()}", "", m_q.group(2).strip()]
        return [line]

    out: list[str] = []
    for idx, ch in enumerate(chunks):
        if idx > 0:
            out.append("")
        m_q = _SECTION_QMARK_SPLIT_RE.match(ch)
        if m_q:
            out.append(f"## {m_q.group(1).strip()}")
            out.append("")
            out.append(m_q.group(2).strip())
        elif _STANDALONE_NUM_SECTION_RE.match(ch):
            out.append(f"## {ch}")
        else:
            out.append(ch)
    return out


def recover_single_paragraph_breaks(doc: dict[str, Any], title: str) -> bool:
    """排版前复用导入规则，只恢复唯一纯中文正文块中可信的作者换行。"""
    content = doc.get("content") or []
    pairs = [node for node in content if node.get("type") == "bilingualPair"]
    if len(pairs) != 1:
        return False
    pair = pairs[0]
    attrs = pair.get("attrs") or {}
    if attrs.get("tag", "p") != "p" or attrs.get("userEdited") or attrs.get("enReady") or attrs.get("proseNote"):
        return False
    children = pair.get("content") or []
    if len(children) != 2 or children[1].get("content"):
        return False
    nodes = children[0].get("content") or []
    if any(n.get("type") not in ("text", "hardBreak") or n.get("marks") for n in nodes):
        return False
    text = "".join("\n" if n["type"] == "hardBreak" else n["text"] for n in nodes)
    paragraphs = _split_single_newline_chinese_paragraphs(text.split("\n"))
    if not paragraphs:
        return False
    if paragraphs[0] == title.strip() and _looks_like_plain_title_line(paragraphs[0]):
        paragraphs = paragraphs[1:]
    if len(paragraphs) < 2:
        return False

    # 已导入的纯文本不能再次按 Markdown 解读。只将清单内部的换行还原为 hardBreak。
    parts = []
    for paragraph in paragraphs:
        inline = []
        for line in paragraph.split("\n"):
            if inline:
                inline.append({"type": "hardBreak"})
            inline.append({"type": "text", "text": line})
        part = make_bilingual_pair(inline, pair_id=attrs["pairId"] if not parts else None)
        part["attrs"]["originPairId"] = attrs["pairId"]
        parts.append(part)
    index = content.index(pair)
    content[index:index + 1] = parts
    return True


def _normalize_pasted_plain_text(normalized: str) -> str:
    """对丢失富文本结构的纯文本做保守预纠偏：TSV 表格、粘连编号章节与粘连单行 SQL。"""
    raw_lines = normalized.split("\n")
    pass1: list[str] = []
    in_fence = False
    i = 0
    total = len(raw_lines)

    while i < total:
        line = raw_lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            pass1.append(line)
            i += 1
            continue
        if in_fence:
            pass1.append(line)
            i += 1
            continue

        # 1. 多行 Tab 分隔表格（Excel / 飞书 / 网页复制）
        if "\t" in line and not stripped.startswith("|"):
            j = i
            tsv_rows: list[list[str]] = []
            while j < total and raw_lines[j].strip() and "\t" in raw_lines[j] and not raw_lines[j].strip().startswith("|"):
                tsv_rows.append([c.strip() for c in raw_lines[j].split("\t")])
                j += 1
            if len(tsv_rows) >= 2:
                col_counts = {len(r) for r in tsv_rows}
                max_c = max(col_counts)
                min_c = min(col_counts)
                if max_c >= 2 and (max_c - min_c) <= 1:
                    if pass1 and pass1[-1].strip():
                        pass1.append("")
                    pass1.extend(_format_gfm_table(tsv_rows).split("\n"))
                    pass1.append("")
                    i = j
                    continue

            # 2. 单行粘连顺序编号 / 时间戳 TSV 表格
            split_tbl = _try_split_glued_tsv_line(line)
            if split_tbl is not None:
                if pass1 and pass1[-1].strip():
                    pass1.append("")
                pass1.extend(split_tbl.split("\n"))
                pass1.append("")
                i += 1
                continue

        # 3. 句末紧贴的编号章节（如 `。01｜如果没有数据库，会发生什么？想象一下`）
        sec_lines = _split_glued_sections_in_line(line)
        for seg in sec_lines:
            # 4. 明显粘连的单行 SQL（如 `写。SELECT *FROM 项目表WHERE ...;看起来`）
            sql_block = _try_extract_glued_sql(seg)
            if sql_block is not None:
                if pass1 and pass1[-1].strip():
                    pass1.append("")
                pass1.extend(sql_block.split("\n"))
                pass1.append("")
            else:
                pass1.append(seg)
        i += 1

    # 5. 若全文存在 >= 2 处编号章节（含已提升的 ## 01｜... 与独立行 03｜...），把剩余独立编号标题行也统一升为 ##
    in_fence = False
    num_section_count = 0
    for ln in pass1:
        s = ln.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if re.match(r"^##\s+(?:0\d|[1-9]\d?)\s*[｜|]", s) or _STANDALONE_NUM_SECTION_RE.match(s):
            num_section_count += 1

    if num_section_count >= 2:
        in_fence = False
        pass2: list[str] = []
        for ln in pass1:
            s = ln.strip()
            if s.startswith("```"):
                in_fence = not in_fence
                pass2.append(ln)
                continue
            if not in_fence and _STANDALONE_NUM_SECTION_RE.match(s):
                pass2.append(f"## {s}")
            else:
                pass2.append(ln)
        pass1 = pass2

    return "\n".join(pass1)


def parse_markdown_text(raw_text: str, *, title_override: str | None = None) -> ImportResult:
    original_text = raw_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    if not original_text.strip():
        raise ImportErrorDetail("EMPTY_INPUT", "正文内容为空，请粘贴中文稿或上传非空文件。")
    normalized = _normalize_pasted_plain_text(original_text)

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
                        "enPolicy": "pending",
                        "sourceLanguage": "unknown",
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
            list_attrs: dict[str, Any] = {"id": _nid("list")}
            if is_ordered:
                list_attrs["start"] = start_num
            list_node: dict[str, Any] = {"type": list_type, "attrs": list_attrs, "content": items}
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
        raw_text=original_text,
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
                                "enPolicy": "pending",
                                "sourceLanguage": "unknown",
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
