"""HIT's bilingual field notes layout."""

import html
import re
from pathlib import Path

from .pixel import Node, _el, _find_pixel_skill_assets, _marked_to_html, _parse_html_fragment


LAYOUT_NAME = "hit-style"
LAYOUT_DESCRIPTION = "瑞见 HIT 2.0 双语现场手记"

BRAND_RED = "#C8102E"
RED_DEEP = "#9E0B24"
RED_SOFT = "#FCECEE"
INK = "#24232D"
BODY = "#2B2A33"
MUTED = "#6E6B73"
EN_TEXT = "#4A4853"
SURFACE = "#F6F5F3"
EN_BG = "#F7F6F2"
LINE = "#E5E1D8"
CODE_BG = "#1E1E26"
CODE_BAR = "#2A2935"
CODE_BORDER = "#383747"
CODE_TEXT = "#F2F0EC"
WHITE = "#FFFFFF"
# IMPORTANT: Keep all font-family lists free of single/double quotes!
# WeChat's server-side HTML sanitizer wipes the entire style="..." attribute when quotes appear inside it.
# Optima magazine editorial pairing: Optima (macOS/iOS) + Candara (Windows humanist flared sans) + PingFang SC / YaHei UI.
SANS = "Optima-Regular,Optima,PingFang SC,Hiragino Sans GB,Microsoft YaHei UI,Microsoft YaHei,Segoe UI,Helvetica Neue,Arial,sans-serif"
EN_SANS = "Optima-Regular,Optima,Candara,Segoe UI,Helvetica Neue,Arial,sans-serif"
DIN = "Optima,DIN Alternate,Bahnschrift,Segoe UI,Arial,sans-serif"
MONO = "SFMono-Regular,Menlo,Monaco,Consolas,Liberation Mono,monospace"
IP_ROOT = Path(__file__).resolve().parents[5] / "media" / "ip"
LAYOUT_IMAGES = {
    "signature": IP_ROOT / "hero-tea-welcome.png",
    "elder": IP_ROOT / "elder-45.png",
    "robot": IP_ROOT / "robot-45.png",
}

STYLES = {
    # Full-fill deep-ink chapter banner with red accent edge and crimson chapter badge.
    "h2": {"margin": "34px 0 18px", "padding": "13px 15px", "display": "flex",
           "alignItems": "center", "backgroundColor": INK, "borderLeft": f"5px solid {BRAND_RED}",
           "borderRadius": "8px", "color": WHITE, "fontFamily": SANS,
           "fontSize": "17.5px", "lineHeight": "1.38", "fontWeight": 800, "boxSizing": "border-box"},
    # Compact subheading with red rule.
    "h3": {"borderLeft": f"3px solid {BRAND_RED}", "paddingLeft": "10px", "margin": "26px 0 12px", "fontFamily": SANS, "fontSize": "16.5px", "lineHeight": "1.45",
           "fontWeight": 800, "color": INK, "letterSpacing": "0.02em"},
    "h4": {"margin": "24px 0 8px", "fontFamily": SANS, "fontSize": "16px", "lineHeight": "1.5",
           "fontWeight": 800, "color": INK},
    "h5": {"margin": "20px 0 6px", "fontFamily": SANS, "fontSize": "15px", "lineHeight": "1.5",
           "fontWeight": 700, "color": "#524E58"},
    "h6": {"margin": "16px 0 6px", "fontFamily": SANS, "fontSize": "14px", "lineHeight": "1.5",
           "fontWeight": 700, "color": MUTED},
    # Optima magazine golden body rhythm: 16px size / 1.85 line-height / 0.025em tracking / 20px paragraph gap.
    "p": {"margin": "0 0 20px", "fontFamily": SANS, "fontSize": "16px", "lineHeight": "1.85",
          "letterSpacing": "0.025em", "color": BODY},
    "strong": {"fontWeight": 800, "color": INK},
    "em": {"fontStyle": "italic"},
    "u": {"textDecorationLine": "underline", "textDecorationColor": BRAND_RED,
          "textDecorationThickness": "2px", "textUnderlineOffset": ".24em"},
    "mark": {"backgroundColor": "#FFF0B8", "color": INK, "fontWeight": 700},
    "del": {"textDecoration": "line-through", "color": MUTED},
    "a": {"color": BRAND_RED, "textDecoration": "underline"},
    "code": {"padding": "2px 6px", "backgroundColor": "#F3F1EC", "border": "1px solid #E2DDD4",
             "color": INK, "borderRadius": "4px", "fontFamily": MONO, "fontSize": ".86em",
             "letterSpacing": "0", "overflowWrap": "anywhere"},
    "blockquote": {"margin": "24px 0", "padding": "14px 16px", "border": f"1px solid {LINE}",
                   "borderLeft": f"4px solid {BRAND_RED}", "borderRadius": "2px 8px 8px 2px",
                   "backgroundColor": SURFACE, "color": INK, "fontFamily": SANS},
    "table": {"width": "100%", "borderCollapse": "collapse", "fontFamily": SANS, "fontSize": "13.5px",
              "lineHeight": "1.6", "overflowWrap": "anywhere"},
    "thead": {}, "tbody": {}, "tr": {},
    "th": {"padding": "9px 8px", "backgroundColor": SURFACE, "borderBottom": f"1px solid {INK}",
           "color": INK, "fontWeight": 800, "verticalAlign": "top"},
    "td": {"padding": "10px 8px", "borderBottom": f"1px solid {LINE}", "verticalAlign": "top"},
    "br": {}, "wbr": {},
    "hr": {"margin": "26px 0", "border": 0, "borderTop": f"1px solid {LINE}"},
}


def _image(node: Node) -> str:
    return _el("img", {"display": "block", "maxWidth": "100%", "height": "auto", "margin": "0 auto"},
               {key: node.attrs.get(key, "") for key in ("src", "alt")})


def _code_block(node: Node) -> str:
    code = next((child for child in node.children if child.tag == "code"), node)
    language = re.fullmatch(r"language-([\w+#.\-]+)", code.attrs.get("class", ""))
    lang_text = ""
    if language and language[1].lower() not in ("text", "plaintext", "txt"):
        lang_text = language[1].upper()

    return code_block(lang_text, code.text_content())


def code_block(language: str, code_text: str) -> str:
    header = _el("section", {
        "padding": "8px 14px", "backgroundColor": CODE_BAR, "color": "#78DDFF",
        "fontFamily": MONO, "fontSize": "13px", "fontWeight": 700,
    }, inner_html=html.escape(language.upper() or "CODE"))

    # Render each line as an explicit block row so WeChat's server sanitizer never collapses \n into spaces.
    raw_lines = code_text.removesuffix("\n").splitlines() or [""]
    line_rows = []
    for idx, raw_line in enumerate(raw_lines):
        escaped = html.escape(raw_line).replace("  ", "&nbsp;&nbsp;")
        if escaped.startswith(" "):
            escaped = "&nbsp;" + escaped[1:]
        if not escaped:
            escaped = "&nbsp;"
        is_last = idx == len(raw_lines) - 1
        line_rows.append(_el("p", {
            "margin": "0" if is_last else "0 0 6px",
            "fontFamily": MONO, "fontSize": "12.5px", "lineHeight": "1.65",
            "color": CODE_TEXT, "whiteSpace": "pre-wrap", "wordBreak": "break-all",
            "letterSpacing": "0",
        }, inner_html=escaped))

    body = _el("section", {
        "padding": "13px 14px", "backgroundColor": CODE_BG,
    }, inner_html="".join(line_rows))

    return _el("section", {
        "margin": "18px 0 22px", "borderRadius": "10px",
        "border": f"1px solid {CODE_BORDER}", "overflow": "hidden",
        "backgroundColor": CODE_BG, "boxSizing": "border-box",
    }, inner_html=header + body)


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def _is_image_paragraph(node: Node) -> bool:
    return node.tag == "p" and len(node.children) == 1 and node.children[0].tag == "img"


def _is_zh_paragraph(node: Node) -> bool:
    if node.tag != "p" or _is_image_paragraph(node):
        return False
    return _has_cjk(node.text_content())


def _is_en_companion(node: Node) -> bool:
    if node.tag != "p" or _is_image_paragraph(node):
        return False
    text = node.text_content().strip()
    return bool(text) and not _has_cjk(text) and bool(re.search(r"[A-Za-z]{3,}", text))


def english_paragraph(inner: str, compact: bool = False) -> str:
    style = {
        "fontFamily": EN_SANS, "fontSize": "15px", "lineHeight": "1.64",
        "color": EN_TEXT, "letterSpacing": "0.005em", "overflowWrap": "anywhere",
        "margin": 0 if compact else "0 0 24px",
    }
    if not compact:
        style.update({"backgroundColor": EN_BG, "borderRadius": "6px", "padding": "9px 12px"})
    return _el("p", style, {"lang": "en"}, inner)


def english_split_paragraph(inner: str, compact: bool = False) -> str:
    """Clean white-background long-form English paragraph for zh_then_en split layout."""
    style = {
        "fontFamily": EN_SANS, "fontSize": "15.5px", "lineHeight": "1.75",
        "color": BODY, "letterSpacing": "0.005em", "overflowWrap": "anywhere",
        "margin": 0 if compact else "0 0 18px",
    }
    return _el("p", style, {"lang": "en"}, inner)


def english_section_banner(title_en: str = "", preview: bool = False) -> str:
    """Strong visual divider marking the start of the full English half (WeChat-safe, no #id anchor)."""
    top_rule = _el("section", {"height": "1px", "backgroundColor": LINE, "margin": "0 0 18px"})
    badge = _el(
        "span",
        {
            "display": "inline-block",
            "padding": "4px 12px",
            "backgroundColor": INK,
            "color": WHITE,
            "borderRadius": "999px",
            "fontFamily": DIN,
            "fontSize": "11.5px",
            "fontWeight": 800,
            "letterSpacing": "0.1em",
            "borderBottom": f"2px solid {BRAND_RED}",
        },
        {"lang": "en"},
        "ENGLISH VERSION",
    )
    heading = ""
    if title_en.strip():
        heading = _el(
            "p",
            {
                "margin": "14px 0 0",
                "fontFamily": EN_SANS,
                "fontSize": "19px",
                "lineHeight": "1.38",
                "fontWeight": 800,
                "color": INK,
                "letterSpacing": "0.005em",
            },
            {"lang": "en"},
            html.escape(title_en.strip()),
        )
    sub_rule = _el(
        "section",
        {"width": "42px", "height": "3px", "backgroundColor": BRAND_RED, "margin": "14px auto 0", "borderRadius": "2px"},
    )
    return _el(
        "section",
        {
            "margin": "40px 0 26px",
            "padding": "22px 16px 20px",
            "backgroundColor": SURFACE,
            "borderTop": f"2px solid {INK}",
            "borderBottom": f"1px solid {LINE}",
            "borderRadius": "8px",
            "textAlign": "center",
            "boxSizing": "border-box",
        },
        {"role": "region", "aria-label": "English Version"},
        top_rule + badge + heading + sub_rule,
    )


def layout_src(name: str, preview: bool = False) -> str:
    return f"/api/assets/layout/{name}" if preview else LAYOUT_IMAGES[name].as_posix()


def divider(preview: bool = False) -> str:
    line = _el("span", {"height": "1px", "backgroundColor": LINE, "flex": "1"})
    robot = _el("img", {"display": "block", "width": "44px", "height": "auto"},
                {"src": layout_src("robot", preview), "alt": "", "width": "44"})
    peek = _el("section", {"width": "44px", "height": "30px", "overflow": "hidden",
                           "margin": "0 12px"}, inner_html=robot)
    return _el("section", {"margin": "28px 0", "display": "flex", "alignItems": "center"},
               {"role": "separator"}, line + peek + line)


def note(kind: str, inner: str, bilingual: bool, preview: bool = False, *, lang: str = "both") -> str:
    elder = kind == "elder"
    name, translation = ("老师傅手记", "Field notes") if elder else ("小机器人问", "The robot asks")
    portrait = _el("img", {"display": "block", "width": "44px", "height": "auto"},
                   {"src": layout_src(kind, preview), "alt": "", "width": "44"})
    avatar = _el("section", {"width": "44px", "height": "44px", "overflow": "hidden",
                  "borderRadius": "50%", "marginRight": "10px"}, inner_html=portrait)
    if lang == "en":
        label = _el("span", {"display": "block", "fontFamily": EN_SANS, "fontSize": "15.5px", "fontWeight": 800},
                    {"lang": "en"}, translation)
    elif lang == "zh":
        label = html.escape(name)
    else:
        label = html.escape(name)
        if bilingual:
            label += _el("span", {"display": "block", "fontSize": "14px", "fontWeight": 500},
                         {"lang": "en"}, translation)
    head = _el("section", {"display": "flex", "alignItems": "center", "marginBottom": "12px",
                "color": "#694E46" if elder else "#17677A", "fontWeight": 800, "lineHeight": "1.4"},
               inner_html=avatar + _el("section", {}, inner_html=label))
    return _el("section", {"margin": "24px 0", "padding": "16px", "fontSize": "16px",
               "backgroundColor": "#F8F5EF" if elder else "#F1F8FA",
               "borderRadius": "0" if elder else "0 18px 18px"}, inner_html=head + inner)


SIGNATURES = {
    "manuals": {"zh": "聊聊说明书里没写的那半截。", "en": "What the manuals leave out of hospital IT."},
    "field": {"zh": "有些答案，只有现场才知道。", "en": "Some answers are only found in the field."},
    "tea": {"zh": "坐下来，喝杯茶，聊聊医院里的技术活。", "en": "Pull up a chair. Let’s talk hospital IT over tea."},
    "story": {"zh": "把复杂的技术，讲成听得懂的故事。", "en": "Making sense of hospital IT, one story at a time."},
    "craft": {"zh": "说明书讲原理，老师傅讲门道。", "en": "The manual explains how it works. A mentor shows you the tricks of the trade."},
}


def signature(bilingual: bool, src: str | None = None, *, signature_id: str = "manuals", lang: str = "both") -> str:
    copy = SIGNATURES[signature_id]
    illustration = _el("img", {"display": "block", "width": "178px", "maxWidth": "78%",
                       "height": "auto", "margin": "0 auto 16px"},
                      {"src": src or layout_src("signature"), "alt": "老师傅与小机器人喝茶", "width": "178"})
    brand = _el("p", {"margin": "0 0 8px", "fontSize": "20px", "fontWeight": 800,
                "color": INK}, inner_html="HIT 扫地僧")
    if lang == "en":
        claim = _el("p", {"margin": 0, "fontSize": "15px", "fontWeight": 700,
                    "color": "#694E46", "fontFamily": EN_SANS}, {"lang": "en"}, copy["en"])
    else:
        claim = _el("p", {"margin": 0, "fontSize": "15px", "fontWeight": 700,
                    "color": "#694E46"}, inner_html=copy["zh"])
        if bilingual:
            claim += _el("p", {"margin": "5px 0 0", "fontSize": "14px", "color": MUTED,
                         "fontFamily": EN_SANS}, {"lang": "en"}, copy["en"])
    return _el("section", {"margin": "36px 0 0", "padding": "18px 0 10px", "textAlign": "center",
               "lineHeight": "1.55"}, inner_html=illustration + brand + claim)


def render(markdown: str, *, strip_h1: bool = False, **_options) -> str:
    marked = _find_pixel_skill_assets() / "marked.min.js"
    tree = _parse_html_fragment(_marked_to_html(markdown, marked, hit_syntax=True))
    if strip_h1:
        heading = next((node for node in tree.children if node.tag == "h1"), None)
        if heading:
            tree.children.remove(heading)
    chapters = 0
    has_bilingual = False

    def render_children(children: list[Node], *, in_quote: bool = False,
                        list_depth: int = 0, in_list_item: bool = False,
                        first_cell: Node | None = None, in_en: bool = False,
                        in_h2: bool = False) -> str:
        nonlocal has_bilingual
        elements = [child for child in children if child.tag != "#text" or child.text.strip()]
        roles: dict[int, str] = {}
        for idx, elem in enumerate(elements):
            if idx + 1 < len(elements) and _is_zh_paragraph(elem) and _is_en_companion(elements[idx + 1]):
                roles[id(elem)] = "zh"
                roles[id(elements[idx + 1])] = "en"
                has_bilingual = True
        quote_end = elements[-1] if (in_quote and elements) else None
        return "".join(
            render_node(
                child,
                in_quote=in_quote,
                last_quote_paragraph=child is quote_end,
                list_depth=list_depth,
                in_list_item=in_list_item,
                first_column=child is first_cell,
                bilingual_role=roles.get(id(child)),
                in_en=in_en or roles.get(id(child)) == "en",
                in_h2=in_h2,
            )
            for child in children
        )

    def render_list(node: Node, depth: int) -> str:
        ordered = node.tag == "ol"
        steps = ordered and depth == 0
        items = [child for child in node.children if child.tag == "li"]
        start = int(node.attrs.get("start", "1"))
        list_style = {"margin": ("16px 0 22px" if steps else "14px 0 20px") if depth == 0 else "4px 0 0",
                      "padding": 0, "listStyle": "none"}
        attrs = {"role": "list"}
        if ordered and "start" in node.attrs:
            attrs["start"] = node.attrs["start"]

        rendered = []
        for index, item in enumerate(items):
            last = index == len(items) - 1
            body = render_children(item.children, list_depth=depth + 1, in_list_item=True)
            if steps:
                # Rounded-square outlined badges echo the comic frames and robot screen; red digits tie to brand.
                box = _el("span", {
                    "display": "block", "width": "24px", "height": "24px", "marginTop": "2px",
                    "backgroundColor": WHITE, "border": f"1.5px solid {INK}", "borderRadius": "7px",
                    "color": BRAND_RED, "fontFamily": DIN, "fontSize": "13px", "fontWeight": 800,
                    "lineHeight": "21px", "textAlign": "center", "boxSizing": "border-box",
                }, {"aria-hidden": "true"}, str(start + index))
                rail = "" if last else _el("span", {
                    "display": "block", "flex": "1", "width": 0, "marginTop": "4px",
                    "borderLeft": "1.5px dashed #D8D3CC",
                }, {"aria-hidden": "true"})
                marker = _el("section", {
                    "flex": "0 0 auto", "width": "24px", "marginRight": "12px", "display": "flex",
                    "flexDirection": "column", "alignItems": "center",
                }, inner_html=box + rail)
                content = _el("section", {"flex": "1", "minWidth": 0,
                                          "paddingBottom": "0" if last else "14px"}, inner_html=body)
                row = _el("section", {"display": "flex", "alignItems": "stretch", "lineHeight": "1.75"},
                          inner_html=marker + content)
            else:
                if ordered:
                    marker = _el("span", {
                        "flex": "0 0 auto", "minWidth": "20px", "marginRight": "6px", "color": BRAND_RED,
                        "fontFamily": DIN, "fontWeight": 700,
                    }, {"aria-hidden": "true"}, f"{start + index}.")
                else:
                    # Red dot at top level, muted hollow ring when nested.
                    dot = {"flex": "0 0 auto", "width": "6px", "height": "6px", "margin": "11px 10px 0 0",
                           "borderRadius": "50%", "boxSizing": "border-box"}
                    dot.update({"border": f"1.5px solid {MUTED}"} if depth else {"backgroundColor": BRAND_RED})
                    marker = _el("span", dot, {"aria-hidden": "true"})
                content = _el("section", {"flex": "1", "minWidth": 0}, inner_html=body)
                row = _el("section", {"display": "flex", "alignItems": "flex-start", "lineHeight": "1.75",
                                      "padding": "3px 0"}, inner_html=marker + content)
            rendered.append(_el("li", {"margin": 0}, inner_html=row))

        return _el(node.tag, list_style, attrs, "".join(rendered))

    def render_node(node: Node, *, in_quote: bool = False, last_quote_paragraph: bool = False,
                    list_depth: int = 0, in_list_item: bool = False, first_column: bool = False,
                    bilingual_role: str | None = None, in_en: bool = False, in_h2: bool = False) -> str:
        nonlocal chapters, has_bilingual
        tag = "h2" if node.tag == "h1" else node.tag
        if tag == "#text":
            return html.escape(node.text, quote=False)
        if tag == "blockquote":
            # Only an explicit leading marker opts a quotation into an IP note.
            first = next((c for c in node.children if c.tag == "p"), None)
            if first and first.children and first.children[0].tag == "#text":
                text = first.children[0]
                marker = re.match(r"^\[!(MASTER|ROBOT)\]\s*", text.text)
                if marker:
                    text.text = text.text[marker.end():]
                    if not first.text_content().strip() and len(first.children) == 1:
                        node.children.remove(first)
                    content = render_children(node.children, in_quote=True)
                    return note("elder" if marker[1] == "MASTER" else "robot", content,
                                any(_is_en_companion(c) for c in node.children))
        if tag == "pre":
            return _code_block(node)
        if tag == "img":
            return _image(node)
        if tag == "input" and node.attrs.get("type") == "checkbox":
            return "☑ " if "checked" in node.attrs else "☐ "
        if tag in ("ol", "ul"):
            return render_list(node, list_depth)
        if _is_image_paragraph(node):
            image = node.children[0]
            caption = image.attrs.get("title") or image.attrs.get("alt")
            figure = _image(image)
            if caption:
                if " // " in caption:
                    zh_cap, en_cap = caption.split(" // ", 1)
                    has_bilingual = True
                    cap_html = (
                        _el("span", {"display": "block", "color": "#4A4752", "fontFamily": SANS, "fontWeight": 600},
                            inner_html=html.escape(zh_cap.strip()))
                        + _el("span", {"display": "block", "marginTop": "2px", "fontFamily": EN_SANS,
                                       "fontSize": "12px", "color": MUTED}, inner_html=html.escape(en_cap.strip()))
                    )
                else:
                    cap_html = html.escape(caption)
                figure += _el("p", {"margin": 0, "padding": "8px 0 0", "color": MUTED, "fontFamily": SANS,
                                    "fontSize": "13px", "lineHeight": "1.45"}, inner_html=cap_html)
            return _el("section", {"margin": "20px 0 24px", "textAlign": "left"},
                       inner_html=figure)

        first_cell = next((child for child in node.children if child.tag in ("th", "td")), None) if tag == "tr" else None
        inner = render_children(
            node.children,
            in_quote=in_quote or (tag == "blockquote"),
            list_depth=list_depth,
            in_list_item=False,
            first_cell=first_cell,
            in_en=in_en,
            in_h2=in_h2 or (tag == "h2"),
        )
        if tag == "hr":
            return divider()
        if tag == "h3":
            return _el("h3", STYLES["h3"], inner_html=inner)
        if tag == "h2":
            chapters += 1
            is_bi_h2 = " // " in inner
            number = _el("span", {
                "flex": "0 0 auto", "marginRight": "12px", "marginTop": "2px" if is_bi_h2 else "0",
                "padding": "3px 9px", "backgroundColor": BRAND_RED, "color": WHITE,
                "borderRadius": "6px", "fontFamily": DIN, "fontSize": "16px",
                "lineHeight": "1.25", "fontWeight": 800, "letterSpacing": "0.03em",
            }, {"aria-hidden": "true"}, f"{chapters:02d}")
            if is_bi_h2:
                has_bilingual = True
                zh_title, en_title = inner.split(" // ", 1)
                title_stack = _el("span", {"minWidth": 0, "display": "block"}, inner_html=(
                    _el("span", {"display": "block", "fontFamily": SANS, "fontSize": "17.5px",
                                 "lineHeight": "1.35", "fontWeight": 800, "color": WHITE,
                                 "letterSpacing": "0.01em"}, inner_html=zh_title.strip())
                    + _el("span", {"display": "block", "marginTop": "3px", "fontFamily": EN_SANS,
                                   "fontSize": "12px", "lineHeight": "1.35", "fontWeight": 600,
                                   "color": "#C8C6D0", "letterSpacing": "0.02em"}, inner_html=en_title.strip())
                ))
                h2_style = STYLES["h2"].copy()
                h2_style["alignItems"] = "flex-start"
                return _el("h2", h2_style, inner_html=number + title_stack)
            title = _el("span", {"minWidth": 0, "color": WHITE, "fontFamily": SANS}, inner_html=inner)
            return _el("h2", STYLES["h2"], inner_html=number + title)
        if tag not in STYLES:
            return inner

        style = STYLES[tag].copy()
        attrs = {}
        if tag == "a":
            href = node.attrs.get("href", "")
            if not re.match(r"^https?://", href, re.IGNORECASE):
                return inner
            attrs["href"] = href
        elif tag == "strong" and in_en:
            style.update({"fontWeight": 700, "color": INK})
        elif tag == "code" and in_h2:
            style.update({
                "padding": "1px 6px",
                "backgroundColor": "rgba(255,255,255,0.16)",
                "border": "1px solid rgba(255,255,255,0.22)",
                "color": WHITE,
                "fontSize": ".88em",
            })
        elif tag == "code" and in_en:
            style.update({
                "backgroundColor": WHITE,
                "border": "1px solid #DDD8CE",
                "color": INK,
                "fontSize": ".88em",
            })
        elif tag in ("th", "td"):
            align = node.attrs.get("align")
            style["textAlign"] = align if align in ("center", "right") else "left"
            if tag == "th":
                attrs["scope"] = "col"
                if len(node.text_content().strip()) <= 6:
                    style["whiteSpace"] = "nowrap"
            elif first_column:
                style.update({"color": INK, "fontWeight": 700})
        elif tag == "p":
            if bilingual_role == "zh":
                style["margin"] = "0 0 9px"
                if in_list_item:
                    style["lineHeight"] = "1.75"
            elif bilingual_role == "en":
                return english_paragraph(inner, in_quote or in_list_item)
            elif last_quote_paragraph:
                style["margin"] = 0
            elif in_list_item:
                style.update({"margin": "0 0 4px", "lineHeight": "1.75"})
        elif tag == "table":
            row = next((row for group in node.children for row in group.children if row.tag == "tr"), None)
            columns = sum(cell.tag in ("th", "td") for cell in row.children) if row else 0
            if columns > 4:
                style["minWidth"] = f"{columns * 75}px"
            return _el("section", {"margin": "18px 0 22px", "overflowX": "auto",
                                   "borderTop": f"2px solid {INK}", "borderBottom": f"1px solid {INK}"},
                       {"tabindex": "0", "role": "region", "aria-label": "文章表格"},
                       _el(tag, style, inner_html=inner))
        return _el(tag, style, attrs, inner)

    body_html = render_node(tree)
    return _el("section", {
        "backgroundColor": WHITE, "color": BODY, "fontFamily": SANS,
        "fontSize": "16px", "lineHeight": "1.82", "overflowWrap": "anywhere", "boxSizing": "border-box",
    }, inner_html=body_html + signature(has_bilingual))
