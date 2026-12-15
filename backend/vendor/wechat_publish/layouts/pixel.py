"""Classic pixel layout renderer reusing the workspace's wechat-pixel-layout assets."""

from __future__ import annotations

import datetime
import html
import json
import re
import subprocess
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

LAYOUT_NAME = "pixel"
LAYOUT_ALIASES = ("wechat-pixel-layout", "pixel-classic")
LAYOUT_DESCRIPTION = (
    "Classic pixel WeChat layout reusing .agents/skills/wechat-pixel-layout "
    "(theme01-pixel-classic.json + marked.min.js)."
)

CALLOUT_LABELS = {
    "abstract": "摘要",
    "bug": "问题",
    "danger": "危险",
    "example": "示例",
    "failure": "失败",
    "info": "说明",
    "note": "笔记",
    "question": "问题",
    "quote": "引用",
    "success": "完成",
    "tip": "提示",
    "todo": "待办",
    "warning": "注意",
}

VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


def _find_pixel_skill_assets() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / ".agents" / "skills" / "wechat-pixel-layout" / "assets"
        if candidate.is_dir():
            return candidate
        sibling = parent / "wechat-pixel-layout" / "assets"
        if sibling.is_dir():
            return sibling
    raise FileNotFoundError(
        "Could not locate wechat-pixel-layout/assets directory. "
        "Pass --theme explicitly or ensure .agents/skills/wechat-pixel-layout exists."
    )


def _camel_to_kebab(name: str) -> str:
    return re.sub(r"([A-Z])", lambda m: "-" + m.group(1).lower(), name)


def _style_str(style: dict[str, Any] | None) -> str:
    if not style:
        return ""
    parts: list[str] = []
    for k, v in style.items():
        if v is None or v == "":
            continue
        parts.append(f"{_camel_to_kebab(k)}:{v}")
    return ";".join(parts)


@dataclass
class Node:
    tag: str  # "#text" or "#root" or lowercase html tag
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["Node"] = field(default_factory=list)
    text: str = ""

    def text_content(self) -> str:
        if self.tag == "#text":
            return self.text
        return "".join(child.text_content() for child in self.children)


class _SimpleHTMLTreeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node(tag="#root")
        self.stack: list[Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = Node(tag=t, attrs=attr_map)
        self.stack[-1].children.append(node)
        if t not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = Node(tag=t, attrs=attr_map)
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        for idx in range(len(self.stack) - 1, 0, -1):
            if self.stack[idx].tag == t:
                del self.stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(Node(tag="#text", text=data))


def _parse_html_fragment(raw_html: str) -> Node:
    parser = _SimpleHTMLTreeParser()
    parser.feed(raw_html)
    parser.close()
    return parser.root


def _preprocess_markdown(markdown: str, strip_h1: bool = False) -> str:
    if strip_h1:
        lines = markdown.splitlines()
        out: list[str] = []
        removed = False
        for line in lines:
            if not removed and line.strip().startswith("# "):
                removed = True
                continue
            out.append(line)
        markdown = "\n".join(out).lstrip("\n")

    def replace_callout_marker(match: re.Match[str]) -> str:
        callout_type = match.group(1).strip().lower()
        custom_title = (match.group(3) or "").strip()
        label = custom_title or CALLOUT_LABELS.get(callout_type, callout_type)
        escaped_label = html.escape(label, quote=True)
        return f'> <span data-wechat-quote-label="{escaped_label}"></span>'

    markdown = re.sub(
        r"^>[ \t]*\[!([^\]]+)\]([+-])?(?:[ \t]+(.*))?$",
        replace_callout_marker,
        markdown,
        flags=re.MULTILINE,
    )
    markdown = re.sub(r"==(.+?)==", r"<mark>\1</mark>", markdown)
    return markdown


def _marked_to_html(markdown: str, marked_js_path: Path, *, hit_syntax: bool = False) -> str:
    node_script = r"""
const fs = require('fs');
const { Marked } = require(process.argv[1]);
const marked = new Marked({ gfm: true });
marked.use({ extensions: [{
    name: 'obsidianImage',
    level: 'inline',
    start(src) { return src.indexOf('![['); },
    tokenizer(src) {
        const match = /^!\[\[([^\]\r\n]+)\]\]/.exec(src);
        if (!match) return;
        const [target, alias] = match[1].split('|');
        const path = target.trim();
        const name = path.split(/[\\/]/).pop();
        return {
            type: 'obsidianImage', raw: match[0], path,
            alt: alias && !/^\d+(?:x\d+)?$/.test(alias.trim()) ? alias.trim() : name
        };
    },
    renderer({path, alt}) {
        const escape = value => value.replace(/&/g, '&amp;').replace(/"/g, '&quot;')
            .replace(/</g, '&lt;').replace(/>/g, '&gt;');
        return `<img src="${escape(path)}" alt="${escape(alt)}">`;
    }
}] });
if (process.argv[2] === "hit") {
    function emphasis(name, tag, pattern, start) {
        return {
            name, level: "inline",
            start: src => src.search(start),
            tokenizer(src) {
                const match = pattern.exec(src);
                if (match) return {
                    type: name, raw: match[0],
                    tokens: this.lexer.inlineTokens(match[1] ?? match[2])
                };
            },
            renderer(token) { return `<${tag}>${this.parser.parseInline(token.tokens)}</${tag}>`; }
        };
    }
    marked.use({
        renderer: {
            html: ({ text }) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
        },
        extensions: [
            emphasis("hitMark", "mark", /^(?:==([^\s=](?:[^\n]*?[^\s=])?)==|<mark>([^\n]+?)<\/mark>)/i, /==|<mark>/i),
            emphasis("hitUnderline", "u", /^(?:\+\+([^\s+](?:[^\n]*?[^\s+])?)\+\+|<u>([^\n]+?)<\/u>)/i, /\+\+|<u>/i)
        ]
    });
}
process.stdout.write(marked.parse(fs.readFileSync(0, 'utf8')));
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(marked_js_path), "hit" if hit_syntax else "pixel"],
        input=markdown.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Failed to parse Markdown with marked.min.js via node: {err}")
    return proc.stdout.decode("utf-8")


def _el(
    tag: str,
    style: dict[str, Any] | None = None,
    attrs: dict[str, str] | None = None,
    inner_html: str = "",
) -> str:
    attr_parts: list[str] = []
    style_val = _style_str(style)
    if style_val:
        attr_parts.append(f'style="{html.escape(style_val, quote=True)}"')
    if attrs:
        for k, v in attrs.items():
            attr_parts.append(f'{k}="{html.escape(str(v), quote=True)}"')
    attr_str = (" " + " ".join(attr_parts)) if attr_parts else ""
    if tag in VOID_TAGS:
        return f"<{tag}{attr_str} />"
    return f"<{tag}{attr_str}>{inner_html}</{tag}>"


def _escape_code_for_wechat(code_text: str) -> str:
    """Escape code text preserving newlines & indentation safely for WeChat MP API."""
    text = code_text.replace("\r\n", "\n").replace("\r", "\n")
    if text.endswith("\n"):
        text = text[:-1]
    escaped_lines: list[str] = []
    for line in text.split("\n"):
        escaped = html.escape(line, quote=False)
        # Preserve spaces reliably even if WeChat normalizes whitespace
        escaped = escaped.replace(" ", "&nbsp;")
        escaped_lines.append(escaped)
    return "<br />".join(escaped_lines)


def _find_first(node: Node, tag: str) -> Node | None:
    for child in node.children:
        if child.tag == tag:
            return child
        found = _find_first(child, tag)
        if found is not None:
            return found
    return None


def _extract_quote_label(blockquote: Node) -> str:
    """Find and remove [data-wechat-quote-label] marker inside a blockquote."""
    label = ""

    def walk(parent: Node) -> None:
        nonlocal label
        kept: list[Node] = []
        for child in parent.children:
            if child.tag == "span" and "data-wechat-quote-label" in child.attrs:
                if not label:
                    label = child.attrs.get("data-wechat-quote-label", "")
                continue
            walk(child)
            if child.tag == "p" and not child.text_content().strip() and not any(
                c.tag != "#text" for c in child.children
            ):
                continue
            kept.append(child)
        parent.children = kept

    walk(blockquote)
    return label


def _render_children(node: Node, theme: dict[str, Any]) -> str:
    return "".join(_render_node(child, theme) for child in node.children)


def _render_inline_children(node: Node, theme: dict[str, Any]) -> str:
    parts: list[str] = []
    for child in node.children:
        if child.tag == "p":
            parts.append(_render_children(child, theme))
        else:
            parts.append(_render_node(child, theme))
    return "".join(parts)


def _render_code_block(node: Node, theme: dict[str, Any]) -> str:
    code_node = _find_first(node, "code")
    raw_code = code_node.text_content() if code_node is not None else node.text_content()

    dots_html = "".join(
        _el("section", {**theme.get("preDot", {}), "backgroundColor": color})
        for color in ("#FF4757", "#FFD700", "#00E099")
    )
    label_html = _el(
        "span",
        {
            "marginLeft": "auto",
            "color": "#00E099",
            "fontFamily": "'Courier New', monospace",
            "fontSize": "12px",
        },
        inner_html="代码片段",
    )
    header_html = _el("section", theme.get("preHeader", {}), inner_html=dots_html + label_html)

    pre_body_style = {**theme.get("preBody", {}), "whiteSpace": "normal", "wordBreak": "break-all"}
    code_html = _el("code", None, inner_html=_escape_code_for_wechat(raw_code))
    body_html = _el("section", pre_body_style, inner_html=code_html)

    block_style = {
        **theme.get("pre", {}),
        "display": "block",
        "width": "100%",
        "minWidth": "100%",
        "boxSizing": "border-box",
    }
    return _el("section", block_style, inner_html=header_html + body_html)


def _render_list(node: Node, ordered: bool, theme: dict[str, Any]) -> str:
    colors = ["#FF4757", "#FFD700", "#00E099"]
    items_html: list[str] = []
    idx = 0
    for child in node.children:
        if child.tag != "li":
            continue
        marker_style = (
            theme.get("olMarker", {})
            if ordered
            else {**theme.get("ulMarker", {}), "backgroundColor": colors[idx % len(colors)]}
        )
        marker = _el("span", marker_style, inner_html=str(idx + 1) if ordered else "")
        content = _el("span", {"flex": 1}, inner_html=_render_inline_children(child, theme))
        li_style = theme.get("liOl", {}) if ordered else theme.get("liUl", {})
        items_html.append(_el("li", li_style, inner_html=marker + content))
        idx += 1

    list_tag = "ol" if ordered else "ul"
    list_style = theme.get("ol", {}) if ordered else theme.get("ul", {})
    return _el(list_tag, list_style, inner_html="".join(items_html))


def _render_table(node: Node, theme: dict[str, Any]) -> str:
    wrapper_style = theme.get(
        "tableContainer",
        {
            "margin": "20px 0",
            "border": "2px solid #1a1a1a",
            "overflowX": "auto",
            "width": "100%",
            "display": "block",
            "boxSizing": "border-box",
        },
    )
    table_style = theme.get("table", {"width": "100%", "borderCollapse": "collapse"})
    table_html = _el("table", table_style, inner_html=_render_children(node, theme))
    return _el("section", wrapper_style, inner_html=table_html)


def _render_node(node: Node, theme: dict[str, Any]) -> str:
    if node.tag == "#text":
        return html.escape(node.text, quote=False)

    tag = node.tag
    meta = theme.get("meta", {})

    if tag == "h1":
        h1_html = _el("h1", theme.get("h1", {}), inner_html=_render_children(node, theme))
        sub_text = meta.get("description") or "演示版本 3.3 | 排版实验室"
        sub_html = _el("p", theme.get("h1Subtitle", {}), inner_html=html.escape(sub_text))
        return _el("section", theme.get("h1Container", {}), inner_html=h1_html + sub_html)

    if tag == "h2":
        h2_html = _el("h2", theme.get("h2", {}), inner_html=_render_children(node, theme))
        return _el("section", theme.get("h2Container", {}), inner_html=h2_html)

    if tag == "h3":
        badge = _el("span", theme.get("h3Badge", {}))
        h3 = _el("h3", theme.get("h3", {}), inner_html=_render_children(node, theme))
        return _el("section", theme.get("h3Container", {}), inner_html=badge + h3)

    if tag == "h4":
        return _el("h4", theme.get("h4", {}), inner_html=_render_children(node, theme))

    if tag == "h5":
        h5_style = theme.get("h5") or {**theme.get("h4", {}), "borderLeftColor": "#00E099"}
        return _el("h5", h5_style, inner_html=_render_children(node, theme))

    if tag == "p":
        # Avoid wrapping standalone images in justified text paragraphs with odd spacing
        non_ws = [c for c in node.children if not (c.tag == "#text" and not c.text.strip())]
        if len(non_ws) == 1 and non_ws[0].tag == "img":
            return _render_node(non_ws[0], theme)
        return _el("p", theme.get("p", {}), inner_html=_render_children(node, theme))

    if tag == "strong":
        return _el("strong", theme.get("strong", {}), inner_html=_render_children(node, theme))

    if tag == "em":
        em_style = theme.get("em") or {"fontStyle": "italic", "color": "#888"}
        return _el("em", em_style, inner_html=_render_children(node, theme))

    if tag == "mark":
        mark_style = {
            "backgroundColor": "#FFF5AA",
            "color": "#1a1a1a",
            "padding": "0 3px",
            "borderBottom": "2px solid #FFD700",
        }
        return _el("span", mark_style, inner_html=_render_children(node, theme))

    if tag == "code":
        return _el("code", theme.get("code", {}), inner_html=_render_children(node, theme))

    if tag == "a":
        href = node.attrs.get("href") or "#"
        return _el("a", theme.get("a", {}), attrs={"href": href}, inner_html=_render_children(node, theme))

    if tag == "img":
        img_style = {
            "maxWidth": "100%",
            "height": "auto",
            "display": "block",
            "margin": "16px auto",
            **(theme.get("img") or {}),
        }
        return _el(
            "img",
            img_style,
            attrs={
                "src": node.attrs.get("src", ""),
                "alt": node.attrs.get("alt", ""),
            },
        )

    if tag == "pre":
        return _render_code_block(node, theme)

    if tag == "blockquote":
        label_text = _extract_quote_label(node) or meta.get("blockquoteLabel") or "引用"
        badge = _el("section", theme.get("blockquoteBadge", {}), inner_html=html.escape(label_text))
        content = _el("section", theme.get("blockquoteContent", {}), inner_html=_render_children(node, theme))
        return _el("blockquote", theme.get("blockquote", {}), inner_html=badge + content)

    if tag == "ul":
        return _render_list(node, ordered=False, theme=theme)

    if tag == "ol":
        return _render_list(node, ordered=True, theme=theme)

    if tag == "table":
        return _render_table(node, theme)

    if tag == "thead":
        thead_style = theme.get("thead") or {"backgroundColor": "#1a1a1a", "color": "#00E099"}
        return _el("thead", thead_style, inner_html=_render_children(node, theme))

    if tag in ("tbody", "tr"):
        return _el(tag, None, inner_html=_render_children(node, theme))

    if tag == "th":
        thead_style = theme.get("thead") or {"backgroundColor": "#1a1a1a", "color": "#00E099"}
        th_base = theme.get(
            "th",
            {"padding": "10px", "border": "1px solid #333", "fontFamily": "'Courier New', monospace"},
        )
        th_style = {
            **th_base,
            "backgroundColor": thead_style.get("backgroundColor", "#1a1a1a"),
            "color": th_base.get("color") or thead_style.get("color") or "#00E099",
            "textAlign": "center",
        }
        return _el("th", th_style, inner_html=_render_children(node, theme))

    if tag == "td":
        td_base = theme.get("td") or {}
        td_style = {
            "color": td_base.get("color") or theme.get("p", {}).get("color") or "#1a1a1a",
            "backgroundColor": td_base.get("backgroundColor")
            or theme.get("section", {}).get("backgroundColor")
            or "#ffffff",
            "padding": "10px",
            "border": "1px solid #eee",
            **td_base,
        }
        return _el("td", td_style, inner_html=_render_children(node, theme))

    if tag == "hr":
        hr_text = _el("span", theme.get("hrText", {}), inner_html="•••••")
        return _el("section", theme.get("hrContainer", {}), inner_html=hr_text)

    if tag == "br":
        return "<br />"

    return _el(tag, None, inner_html=_render_children(node, theme))


def _render_header(article_title: str, theme: dict[str, Any]) -> str:
    meta = theme.get("meta", {})
    if meta.get("headerType") != "pixel":
        return ""

    mood = _el("span", theme.get("headerMood", {}), inner_html=html.escape(f"▶ {article_title}"))
    wifi = _el("span", theme.get("headerWifi", {}), inner_html="📡 灵感在线")
    left = _el("section", theme.get("headerBarLeft", {}), inner_html=mood + wifi)

    power = _el("span", theme.get("headerPower", {}), inner_html="已存档")
    battery_level = _el("section", theme.get("headerBatteryLevel", {}))
    battery = _el("section", theme.get("headerBatteryBody", {}), inner_html=battery_level)
    right = _el("section", theme.get("headerBarRight", {}), inner_html=power + battery)

    return _el("section", theme.get("headerBar", {}), inner_html=left + right)


def _render_footer(theme: dict[str, Any]) -> str:
    meta = theme.get("meta", {})
    footer_type = meta.get("footerType") or "none"
    author = meta.get("author") or "排版实验室"
    year = datetime.date.today().year

    if footer_type == "pixel":
        icon = _el("section", theme.get("footerIcon", {}), inner_html="🎮")
        title = _el("h4", {"margin": "0", "fontSize": "16px", "color": "#1a1a1a"}, inner_html=html.escape(author))
        subtitle = _el(
            "p",
            {
                "fontSize": "12px",
                "color": "#999",
                "margin": "5px 0 20px 0",
                "fontFamily": "'Courier New', monospace",
            },
            inner_html="由 AI 和猫猫共同构建",
        )
        cta_inner = _el(
            "span",
            {"color": "#ffffff", "textDecoration": "none"},
            inner_html="投币关注",
        )
        cta_heading = _el("h2", theme.get("h2", {}), inner_html=cta_inner)
        cta_wrap = _el("section", {"textAlign": "center"}, inner_html=cta_heading)
        return _el("section", theme.get("footer", {}), inner_html=icon + title + subtitle + cta_wrap)

    if footer_type == "classic":
        text = _el(
            "p",
            theme.get("footerText", {}),
            inner_html=html.escape(f"© {year} {author}. 版权所有."),
        )
        return _el("section", theme.get("footer", {}), inner_html=text)

    return _el("section", theme.get("footer", {}))


def render(
    markdown: str,
    *,
    title: str,
    theme_path: Path | None = None,
    strip_h1: bool = False,
    no_header: bool = False,
    no_footer: bool = False,
    **_: Any,
) -> str:
    assets_dir = _find_pixel_skill_assets()
    resolved_theme_path = theme_path or (assets_dir / "theme01-pixel-classic.json")
    marked_js_path = assets_dir / "marked.min.js"

    theme = json.loads(resolved_theme_path.read_text(encoding="utf-8"))
    prepared_md = _preprocess_markdown(markdown, strip_h1=strip_h1)
    raw_html = _marked_to_html(prepared_md, marked_js_path)
    tree = _parse_html_fragment(raw_html)

    h1_node = _find_first(tree, "h1")
    article_title = (h1_node.text_content().strip() if h1_node else "") or title

    parts: list[str] = []
    if not no_header:
        header_html = _render_header(article_title, theme)
        if header_html:
            parts.append(header_html)

    body_inner = _render_children(tree, theme)
    if not no_footer:
        body_inner += _render_footer(theme)
    parts.append(_el("section", theme.get("section", {}), inner_html=body_inner))

    meta = theme.get("meta", {})
    footer_type = meta.get("footerType") or "none"
    if not no_footer and footer_type != "pixel-api-safe":
        author = meta.get("author") or "排版实验室"
        year = datetime.date.today().year
        parts.append(
            _el(
                "section",
                {
                    "textAlign": "center",
                    "paddingBottom": "20px",
                    "fontSize": "12px",
                    "color": "#ccc",
                    "fontFamily": "monospace",
                },
                inner_html=html.escape(f"© {year} {author}. 版权所有."),
            )
        )

    return _el("section", theme.get("wrapper", {}), inner_html="".join(parts))
