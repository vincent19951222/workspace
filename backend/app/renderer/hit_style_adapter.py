"""复用 .agents/skills/wechat-publish/scripts/layouts/hit_style.py 的样式系统，
消费序列化器产出的显式双语角色映射（zh / en / none），避免纯文本正则猜测误伤。
"""

from __future__ import annotations

import html
import re
import sys
from typing import Any

from ..config import IP_ROOT, PUBLISH_VENDOR_ROOT
from ..serializer.document import RenderBlock, SerializedArticle

# 从内置 vendor/wechat_publish 加载 hit-style 样式系统（完全独立，不依赖外部目录）
if str(PUBLISH_VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(PUBLISH_VENDOR_ROOT))

from layouts import hit_style as hs  # noqa: E402
from layouts.pixel import _el  # noqa: E402

# 将 hit_style 的默认素材路径重定向到 workbench/assets/ip/
hs.IP_ROOT = IP_ROOT
hs.LAYOUT_IMAGES.update(
    {
        "signature": IP_ROOT / "hero-tea-welcome.png",
        "elder": IP_ROOT / "elder-45.png",
        "robot": IP_ROOT / "robot-45.png",
    }
)


def _render_inline(nodes: list[dict[str, Any]], *, in_en: bool = False, in_h2: bool = False) -> str:
    parts: list[str] = []
    for node in nodes:
        ntype = node.get("type")
        if ntype == "hardBreak":
            parts.append("<br />")
            continue
        if ntype != "text":
            continue
        raw = html.escape(str(node.get("text", "")), quote=False)
        marks = node.get("marks") or []
        out = raw
        for mark in marks:
            mt = mark.get("type")
            if mt == "code":
                style = hs.STYLES["code"].copy()
                if in_h2:
                    style.update(
                        {
                            "padding": "1px 6px",
                            "backgroundColor": "rgba(255,255,255,0.16)",
                            "border": "1px solid rgba(255,255,255,0.22)",
                            "color": hs.WHITE,
                            "fontSize": ".88em",
                        }
                    )
                elif in_en:
                    style.update(
                        {
                            "backgroundColor": hs.WHITE,
                            "border": "1px solid #DDD8CE",
                            "color": hs.INK,
                            "fontSize": ".88em",
                        }
                    )
                out = _el("code", style, inner_html=out)
            elif mt == "bold":
                style = hs.STYLES["strong"].copy()
                if in_en:
                    style.update({"fontWeight": 700, "color": hs.INK})
                out = _el("strong", style, inner_html=out)
            elif mt == "italic":
                out = _el("em", hs.STYLES["em"], inner_html=out)
            elif mt == "underline":
                out = _el("u", hs.STYLES["u"], inner_html=out)
            elif mt == "highlight":
                out = _el("mark", hs.STYLES["mark"], inner_html=out)
            elif mt == "link":
                href = str((mark.get("attrs") or {}).get("href", ""))
                if re.match(r"^https?://", href, re.I):
                    out = _el("a", hs.STYLES["a"], {"href": href}, out)
        parts.append(out)
    return "".join(parts)


def _render_paragraph(
    block: RenderBlock,
    *,
    in_quote: bool = False,
    last_quote_paragraph: bool = False,
) -> str:
    style = hs.STYLES["p"].copy()
    inner = _render_inline(block.inline_nodes, in_en=(block.role == "en"))

    if block.role == "zh":
        style["margin"] = "0 0 9px"
        return _el("p", style, inner_html=inner)

    if block.role == "en":
        return hs.english_paragraph(inner, in_quote)
    if last_quote_paragraph:
        style["margin"] = 0
    return _el("p", style, inner_html=inner)


def render_serialized_hit_style(
    serialized: SerializedArticle,
    *,
    preview_mode: bool = True,
    avatar_src: str | None = None,
) -> str:
    """将序列化后的显式双语块列表渲染为 hit-style 内联样式 HTML。

    - preview_mode=True 时允许配图占位并附带 data-card-id / data-group-id 供工作台双向定位；
    - preview_mode=False（微信推稿）绝不输出占位元素或工作台交互属性。
    """
    chapters = 0
    fragments: list[str] = []

    for block in serialized.render_blocks:
        if block.kind == "heading":
            if block.level == 2:
                chapters += 1
                zh_html = _render_inline(block.zh_inline, in_h2=True)
                en_html = _render_inline(block.en_inline, in_en=True, in_h2=True) if block.en_inline else ""
                is_bi = bool(en_html)
                number = _el(
                    "span",
                    {
                        "flex": "0 0 auto",
                        "marginRight": "12px",
                        "marginTop": "2px" if is_bi else "0",
                        "padding": "3px 9px",
                        "backgroundColor": hs.BRAND_RED,
                        "color": hs.WHITE,
                        "borderRadius": "6px",
                        "fontFamily": hs.DIN,
                        "fontSize": "16px",
                        "lineHeight": "1.25",
                        "fontWeight": 800,
                        "letterSpacing": "0.03em",
                    },
                    {"aria-hidden": "true"},
                    f"{chapters:02d}",
                )
                if is_bi:
                    title_stack = _el(
                        "span",
                        {"minWidth": 0, "display": "block"},
                        inner_html=(
                            _el(
                                "span",
                                {
                                    "display": "block",
                                    "fontFamily": hs.SANS,
                                    "fontSize": "17.5px",
                                    "lineHeight": "1.35",
                                    "fontWeight": 800,
                                    "color": hs.WHITE,
                                    "letterSpacing": "0.01em",
                                },
                                inner_html=zh_html,
                            )
                            + _el(
                                "span",
                                {
                                    "display": "block",
                                    "marginTop": "3px",
                                    "fontFamily": hs.EN_SANS,
                                    "fontSize": "12px",
                                    "lineHeight": "1.35",
                                    "fontWeight": 600,
                                    "color": "#C8C6D0",
                                    "letterSpacing": "0.02em",
                                },
                                inner_html=en_html,
                            )
                        ),
                    )
                    h2_style = hs.STYLES["h2"].copy()
                    h2_style["alignItems"] = "flex-start"
                    fragments.append(_el("h2", h2_style, inner_html=number + title_stack))
                else:
                    title_span = _el("span", {"minWidth": 0, "color": hs.WHITE, "fontFamily": hs.SANS}, inner_html=zh_html)
                    fragments.append(_el("h2", hs.STYLES["h2"], inner_html=number + title_span))
            elif block.level == 3:
                zh_html = _render_inline(block.zh_inline)
                en_html = _render_inline(block.en_inline, in_en=True) if block.en_inline else ""
                combined = f"{zh_html} // {en_html}" if en_html else zh_html
                fragments.append(_el("h3", hs.STYLES["h3"], inner_html=combined))
            else:
                zh_html = _render_inline(block.zh_inline)
                fragments.append(_el("h4", hs.STYLES["h4"], inner_html=zh_html))

        elif block.kind == "paragraph":
            fragments.append(_render_paragraph(block))

        elif block.kind == "blockquote":
            sub_html = "".join(
                _render_paragraph(sb, in_quote=True, last_quote_paragraph=(idx == len(block.sub_blocks) - 1))
                for idx, sb in enumerate(block.sub_blocks)
            )
            if block.note_kind:
                fragments.append(hs.note(block.note_kind, sub_html,
                                         any(sb.role == "en" for sb in block.sub_blocks), preview_mode))
            else:
                fragments.append(_el("blockquote", hs.STYLES["blockquote"], inner_html=sub_html))

        elif block.kind == "code":
            fragments.append(hs.code_block(block.language, block.code_text))

        elif block.kind == "list":
            tag = "ol" if block.ordered else "ul"
            list_style = {"margin": "16px 0 22px" if block.ordered else "14px 0 20px", "padding": 0, "listStyle": "none"}
            rendered_items = []
            for idx, item_inlines in enumerate(block.list_items):
                last = idx == len(block.list_items) - 1
                body = _el("p", {**hs.STYLES["p"], "margin": "0 0 4px", "lineHeight": "1.75"}, inner_html=_render_inline(item_inlines))
                if block.ordered:
                    box = _el(
                        "span",
                        {
                            "display": "block",
                            "width": "24px",
                            "height": "24px",
                            "marginTop": "2px",
                            "backgroundColor": hs.WHITE,
                            "border": f"1.5px solid {hs.INK}",
                            "borderRadius": "7px",
                            "color": hs.BRAND_RED,
                            "fontFamily": hs.DIN,
                            "fontSize": "13px",
                            "fontWeight": 800,
                            "lineHeight": "21px",
                            "textAlign": "center",
                            "boxSizing": "border-box",
                        },
                        {"aria-hidden": "true"},
                        str(block.start + idx),
                    )
                    rail = (
                        ""
                        if last
                        else _el(
                            "span",
                            {
                                "display": "block",
                                "flex": "1",
                                "width": 0,
                                "marginTop": "4px",
                                "borderLeft": "1.5px dashed #D8D3CC",
                            },
                            {"aria-hidden": "true"},
                        )
                    )
                    marker = _el(
                        "section",
                        {
                            "flex": "0 0 auto",
                            "width": "24px",
                            "marginRight": "12px",
                            "display": "flex",
                            "flexDirection": "column",
                            "alignItems": "center",
                        },
                        inner_html=box + rail,
                    )
                    content = _el("section", {"flex": "1", "minWidth": 0, "paddingBottom": "0" if last else "14px"}, inner_html=body)
                    row = _el("section", {"display": "flex", "alignItems": "stretch", "lineHeight": "1.75"}, inner_html=marker + content)
                else:
                    dot = {
                        "flex": "0 0 auto",
                        "width": "6px",
                        "height": "6px",
                        "margin": "11px 10px 0 0",
                        "borderRadius": "50%",
                        "boxSizing": "border-box",
                        "backgroundColor": hs.BRAND_RED,
                    }
                    marker = _el("span", dot, {"aria-hidden": "true"})
                    content = _el("section", {"flex": "1", "minWidth": 0}, inner_html=body)
                    row = _el("section", {"display": "flex", "alignItems": "flex-start", "lineHeight": "1.75", "padding": "3px 0"}, inner_html=marker + content)
                rendered_items.append(_el("li", {"margin": 0}, inner_html=row))
            fragments.append(_el(tag, list_style, {"role": "list"}, "".join(rendered_items)))

        elif block.kind == "table":
            ths = "".join(
                _el(
                    "th",
                    {
                        **hs.STYLES["th"],
                        "textAlign": block.table_alignments[i] if i < len(block.table_alignments) else "left",
                    },
                    {"scope": "col"},
                    html.escape(h),
                )
                for i, h in enumerate(block.table_headers)
            )
            trs = []
            for row in block.table_rows:
                tds = "".join(
                    _el(
                        "td",
                        {
                            **hs.STYLES["td"],
                            "textAlign": block.table_alignments[i] if i < len(block.table_alignments) else "left",
                            **({"color": hs.INK, "fontWeight": 700} if i == 0 else {}),
                        },
                        inner_html=html.escape(cell),
                    )
                    for i, cell in enumerate(row)
                )
                trs.append(_el("tr", {}, inner_html=tds))
            tbl_style = hs.STYLES["table"].copy()
            if len(block.table_headers) > 4:
                tbl_style["minWidth"] = f"{len(block.table_headers) * 75}px"
            table_html = _el(
                "table",
                tbl_style,
                inner_html=_el("thead", {}, inner_html=_el("tr", {}, inner_html=ths)) + _el("tbody", {}, inner_html="".join(trs)),
            )
            fragments.append(
                _el(
                    "section",
                    {
                        "margin": "18px 0 22px",
                        "overflowX": "auto",
                        "borderTop": f"2px solid {hs.INK}",
                        "borderBottom": f"1px solid {hs.INK}",
                    },
                    {"tabindex": "0", "role": "region", "aria-label": "文章表格"},
                    table_html,
                )
            )

        elif block.kind == "image":
            img_tag = _el(
                "img",
                {"display": "block", "maxWidth": "100%", "height": "auto", "margin": "0 auto"},
                {"src": block.image_src, "alt": block.image_alt},
            )
            caption_html = ""
            # 生图卡片（带 card_id）本身已含图文内容，不再渲染图下说明条；仅原稿自带图片保留说明
            if not block.card_id:
                if block.caption_zh and block.caption_en:
                    cap_inner = _el(
                        "span",
                        {"display": "block", "color": "#4A4752", "fontFamily": hs.SANS, "fontWeight": 600},
                        inner_html=html.escape(block.caption_zh),
                    ) + _el(
                        "span",
                        {"display": "block", "marginTop": "2px", "fontFamily": hs.EN_SANS, "fontSize": "12px", "color": hs.MUTED},
                        inner_html=html.escape(block.caption_en),
                    )
                    caption_html = _el(
                        "p",
                        {
                            "margin": 0,
                            "padding": "8px 0 0",
                            "color": hs.MUTED,
                            "fontFamily": hs.SANS,
                            "fontSize": "13px",
                            "lineHeight": "1.45",
                        },
                        inner_html=cap_inner,
                    )
                elif block.caption_zh or block.image_alt:
                    caption_html = _el(
                        "p",
                        {
                            "margin": 0,
                            "padding": "8px 0 0",
                            "color": hs.MUTED,
                            "fontFamily": hs.SANS,
                            "fontSize": "13px",
                            "lineHeight": "1.45",
                        },
                        inner_html=html.escape(block.caption_zh or block.image_alt),
                    )
            sec_attrs = {}
            if preview_mode and block.card_id:
                sec_attrs = {"data-preview-card-id": block.card_id, "data-preview-card-num": str(block.card_number)}
            pending_banner = ""
            if preview_mode and block.pending_adopt:
                banner_label = (
                    f"图 {block.card_number:02d} · {block.status_label or 'AI 成图待核对（点击定位采用）'}"
                    if block.card_number
                    else (block.status_label or "AI 成图待核对")
                )
                pending_banner = _el(
                    "p",
                    {
                        "margin": 0,
                        "padding": "6px 10px",
                        "backgroundColor": "#EBF7F4",
                        "borderBottom": "1px dashed #0F6E5E",
                        "color": "#0F6E5E",
                        "fontFamily": hs.SANS,
                        "fontSize": "12px",
                        "fontWeight": 700,
                        "textAlign": "left",
                        "cursor": "pointer",
                    },
                    inner_html=html.escape(banner_label),
                )
            fragments.append(
                _el(
                    "section",
                    {
                        "margin": "16px 0 22px",
                        "border": "1.5px dashed #0F6E5E" if (preview_mode and block.pending_adopt) else "0",
                        "borderRadius": "8px" if preview_mode and block.pending_adopt else "0",
                        "overflow": "hidden",
                        "textAlign": "left",
                        **({"cursor": "pointer"} if (preview_mode and block.card_id) else {}),
                    },
                    sec_attrs,
                    pending_banner + img_tag + caption_html,
                )
            )

        elif block.kind == "placeholder":
            if not preview_mode:
                raise ValueError(f"推稿模式下禁止输出占位图位：{block.card_id or block.node_id}")
            label = f"图 {block.card_number:02d} · {block.status_label}" if block.card_number else block.status_label
            sec_attrs = {
                "data-preview-card-id": block.card_id or block.node_id,
                "data-preview-card-num": str(block.card_number),
                "data-preview-placeholder": "1",
            }
            box_border = "1.5px dashed #0F6E5E" if block.generating else "1.5px dashed #C7CEDB"
            box_bg = "#F2FAF7" if block.generating else "#FAFBFD"
            title_color = "#0F6E5E" if block.generating else hs.INK
            fragments.append(
                _el(
                    "section",
                    {
                        "margin": "16px 0 22px",
                        "padding": "28px 18px",
                        "border": box_border,
                        "borderRadius": "10px",
                        "backgroundColor": box_bg,
                        "textAlign": "center",
                        "cursor": "pointer",
                    },
                    sec_attrs,
                    _el(
                        "p",
                        {"margin": "0 0 6px", "fontSize": "13.5px", "fontWeight": 700, "color": title_color, "fontFamily": hs.SANS},
                        inner_html=html.escape(label),
                    )
                    + _el(
                        "p",
                        {"margin": 0, "fontSize": "12.5px", "color": hs.MUTED, "fontFamily": hs.SANS, "lineHeight": "1.55"},
                        inner_html=html.escape(block.summary or "点击跳转至左侧配图槽位"),
                    ),
                )
            )

        elif block.kind == "hr":
            fragments.append(hs.divider(preview_mode))

    sig_avatar = avatar_src or hs.layout_src("signature", preview_mode)
    return _el(
        "section",
        {
            "backgroundColor": hs.WHITE,
            "color": hs.BODY,
            "fontFamily": hs.SANS,
            "fontSize": "16px",
            "lineHeight": "1.82",
            "overflowWrap": "anywhere",
            "boxSizing": "border-box",
        },
        inner_html="".join(fragments) + hs.signature(
            serialized.has_bilingual, sig_avatar, signature_id=serialized.signature_id
        ),
    )
