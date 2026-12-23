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
        "robot-heading": IP_ROOT / "robot-heading.png",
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
    split_lang: str | None = None,
) -> str:
    style = hs.STYLES["p"].copy()
    is_en = (split_lang == "en") or (split_lang is None and block.role == "en")
    inner = _render_inline(block.inline_nodes, in_en=is_en)

    if split_lang == "zh":
        if last_quote_paragraph:
            style["margin"] = 0
        return _el("p", style, inner_html=inner)

    if split_lang == "en":
        return hs.english_split_paragraph(inner, compact=in_quote or last_quote_paragraph)

    if block.role == "zh":
        style["margin"] = "0 0 9px"
        return _el("p", style, inner_html=inner)

    if block.role == "en":
        return hs.english_paragraph(inner, in_quote)
    if last_quote_paragraph:
        style["margin"] = 0
    return _el("p", style, inner_html=inner)


def _render_en_steps_block(block: RenderBlock) -> str:
    lines = [ln.strip() for ln in (block.en_steps_text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    header = _el(
        "p",
        {
            "margin": "0 0 8px",
            "fontFamily": hs.EN_SANS,
            "fontSize": "13px",
            "fontWeight": 800,
            "color": hs.INK,
            "letterSpacing": "0.02em",
        },
        {"lang": "en"},
        html.escape(block.caption_en.strip() or "Interface Steps (English Walkthrough)"),
    )
    rows = []
    for idx, ln in enumerate(lines):
        is_last = idx == len(lines) - 1
        rows.append(
            _el(
                "p",
                {
                    "margin": "0" if is_last else "0 0 6px",
                    "fontFamily": hs.EN_SANS,
                    "fontSize": "14.5px",
                    "lineHeight": "1.68",
                    "color": hs.BODY,
                    "overflowWrap": "anywhere",
                },
                {"lang": "en"},
                html.escape(ln),
            )
        )
    return _el(
        "section",
        {
            "margin": "18px 0 22px",
            "padding": "14px 16px",
            "backgroundColor": hs.SURFACE,
            "border": f"1px solid {hs.LINE}",
            "borderLeft": f"4px solid {hs.BRAND_RED}",
            "borderRadius": "2px 8px 8px 2px",
            "boxSizing": "border-box",
        },
        {"lang": "en"},
        header + "".join(rows),
    )


def _render_list_block(block: RenderBlock, *, in_en: bool = False) -> str:
    tag = "ol" if block.ordered else "ul"
    list_style = {"margin": "16px 0 22px" if block.ordered else "14px 0 20px", "padding": 0, "listStyle": "none"}
    rendered_items = []
    for idx, item_inlines in enumerate(block.list_items):
        last = idx == len(block.list_items) - 1
        p_style = {**hs.STYLES["p"], "margin": "0 0 4px", "lineHeight": "1.75"}
        if in_en:
            p_style.update({"fontFamily": hs.EN_SANS, "fontSize": "15.5px", "letterSpacing": "0.005em"})
        body = _el("p", p_style, {"lang": "en"} if in_en else None, _render_inline(item_inlines, in_en=in_en))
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
    list_attrs = {"role": "list"}
    if block.ordered and block.start != 1:
        list_attrs["start"] = str(block.start)
    return _el(tag, list_style, list_attrs, "".join(rendered_items))


def _render_table_block(block: RenderBlock, *, in_en: bool = False) -> str:
    th_base = {**hs.STYLES["th"], **({"fontFamily": hs.EN_SANS} if in_en else {})}
    td_base = {**hs.STYLES["td"], **({"fontFamily": hs.EN_SANS} if in_en else {})}
    ths = "".join(
        _el(
            "th",
            {
                **th_base,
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
                    **td_base,
                    "textAlign": block.table_alignments[i] if i < len(block.table_alignments) else "left",
                    **({"color": hs.INK, "fontWeight": 700} if i == 0 else {}),
                },
                inner_html=html.escape(cell),
            )
            for i, cell in enumerate(row)
        )
        trs.append(_el("tr", {}, inner_html=tds))
    tbl_style = hs.STYLES["table"].copy()
    if in_en:
        tbl_style["fontFamily"] = hs.EN_SANS
    if len(block.table_headers) > 4:
        tbl_style["minWidth"] = f"{len(block.table_headers) * 75}px"
    table_html = _el(
        "table",
        tbl_style,
        inner_html=_el("thead", {}, inner_html=_el("tr", {}, inner_html=ths)) + _el("tbody", {}, inner_html="".join(trs)),
    )
    return _el(
        "section",
        {
            "margin": "18px 0 22px",
            "overflowX": "auto",
            "borderTop": f"2px solid {hs.INK}",
            "borderBottom": f"1px solid {hs.INK}",
        },
        {"tabindex": "0", "role": "region", "aria-label": "Article Table" if in_en else "文章表格"},
        table_html,
    )


def _render_image_block(block: RenderBlock, *, preview_mode: bool, split_lang: str | None = None) -> str:
    img_tag = _el(
        "img",
        {"display": "block", "maxWidth": "100%", "height": "auto", "margin": "0 auto"},
        {"src": block.image_src, "alt": block.image_alt},
    )
    caption_html = ""
    # 生图卡片（带 card_id）本身已含图文内容，不再渲染图下说明条；仅原稿自带图片保留说明
    if not block.card_id:
        if split_lang == "en":
            cap_text = block.caption_en
            if cap_text:
                caption_html = _el(
                    "p",
                    {
                        "margin": 0,
                        "padding": "8px 0 0",
                        "color": hs.MUTED,
                        "fontFamily": hs.EN_SANS,
                        "fontSize": "12.5px",
                        "lineHeight": "1.45",
                    },
                    {"lang": "en"},
                    html.escape(cap_text),
                )
        elif split_lang == "zh":
            cap_text = block.caption_zh or block.image_alt
            if cap_text:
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
                    inner_html=html.escape(cap_text),
                )
        else:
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
    sec_attrs: dict[str, str] = {}
    if preview_mode and block.card_id:
        sec_attrs = {
            "data-preview-card-id": block.card_id,
            "data-preview-card-num": str(block.card_number),
            "data-preview-image-language": block.image_language,
        }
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
    return _el(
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


def _render_placeholder_block(block: RenderBlock, *, preview_mode: bool) -> str:
    if not preview_mode:
        raise ValueError(f"推稿模式下禁止输出占位图位：{block.card_id or block.node_id}")
    label = f"图 {block.card_number:02d} · {block.status_label}" if block.card_number else block.status_label
    sec_attrs: dict[str, str] = {
        "data-preview-card-id": block.card_id or block.node_id,
        "data-preview-card-num": str(block.card_number),
        "data-preview-placeholder": "1",
    }
    if block.card_id:
        sec_attrs["data-preview-image-language"] = block.image_language
    box_border = "1.5px dashed #0F6E5E" if block.generating else "1.5px dashed #C7CEDB"
    box_bg = "#F2FAF7" if block.generating else "#FAFBFD"
    title_color = "#0F6E5E" if block.generating else hs.INK
    return _el(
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


def _render_split_section(
    blocks: list[RenderBlock],
    *,
    lang: str,
    preview_mode: bool,
) -> list[str]:
    out: list[str] = []
    in_en = lang == "en"
    for block in blocks:
        if block.section_target not in ("both", lang):
            continue

        if block.kind == "heading":
            if in_en:
                if block.en_inline:
                    inner_html = _render_inline(block.en_inline, in_en=True, in_h2=(block.level == 2))
                else:
                    inner_html = html.escape("[English translation pending]")
            else:
                inner_html = _render_inline(block.zh_inline, in_h2=(block.level == 2))

            if block.level == 2:
                badge = _el(
                    "img",
                    {
                        "display": "block",
                        "flex": "0 0 auto",
                        "width": "28px",
                        "height": "24px",
                        "marginRight": "10px",
                    },
                    {
                        "src": hs.layout_src("robot-heading", preview_mode),
                        "width": "28",
                        "height": "24",
                        "alt": "",
                        "aria-hidden": "true",
                    },
                )
                title_span = _el(
                    "span",
                    {
                        "minWidth": 0,
                        "color": hs.WHITE,
                        "fontFamily": hs.EN_SANS if in_en else hs.SANS,
                        "fontSize": "17px" if in_en else "17.5px",
                        "lineHeight": "1.35",
                        "fontWeight": 800,
                    },
                    {"lang": "en"} if in_en else None,
                    inner_html,
                )
                h2_style = {**hs.STYLES["h2"], "alignItems": "center"}
                out.append(_el("h2", h2_style, inner_html=badge + title_span))
            elif block.level == 3:
                h3_style = {**hs.STYLES["h3"], **({"fontFamily": hs.EN_SANS, "letterSpacing": "0.005em"} if in_en else {})}
                out.append(_el("h3", h3_style, {"lang": "en"} if in_en else None, inner_html))
            else:
                h4_style = {**hs.STYLES["h4"], **({"fontFamily": hs.EN_SANS} if in_en else {})}
                out.append(_el("h4", h4_style, {"lang": "en"} if in_en else None, inner_html))

        elif block.kind == "paragraph":
            out.append(_render_paragraph(block, split_lang=lang))

        elif block.kind == "blockquote":
            matching = [
                sb
                for sb in block.sub_blocks
                if (sb.lang_hint == lang) or (lang == "zh" and sb.lang_hint in ("both", "neutral"))
            ]
            if not matching:
                continue
            sub_html = "".join(
                _render_paragraph(
                    sb,
                    in_quote=True,
                    last_quote_paragraph=(idx == len(matching) - 1),
                    split_lang=lang,
                )
                for idx, sb in enumerate(matching)
            )
            if block.note_kind:
                out.append(hs.note(block.note_kind, sub_html, False, preview_mode, lang=lang))
            else:
                q_style = {**hs.STYLES["blockquote"], **({"fontFamily": hs.EN_SANS} if in_en else {})}
                out.append(_el("blockquote", q_style, {"lang": "en"} if in_en else None, sub_html))

        elif block.kind == "code":
            out.append(hs.code_block(block.language, block.code_text))

        elif block.kind == "list":
            out.append(_render_list_block(block, in_en=in_en))

        elif block.kind == "table":
            out.append(_render_table_block(block, in_en=in_en))

        elif block.kind == "image":
            out.append(_render_image_block(block, preview_mode=preview_mode, split_lang=lang))

        elif block.kind == "en_steps":
            if in_en:
                steps_html = _render_en_steps_block(block)
                if steps_html:
                    out.append(steps_html)

        elif block.kind == "placeholder":
            out.append(_render_placeholder_block(block, preview_mode=preview_mode))

        elif block.kind == "hr":
            out.append(hs.divider(preview_mode))

    return out


def render_serialized_hit_style(
    serialized: SerializedArticle,
    *,
    preview_mode: bool = True,
    avatar_src: str | None = None,
    reading_layout: str | None = None,
) -> str:
    """将序列化后的显式双语块列表渲染为 hit-style 内联样式 HTML。

    - preview_mode=True 时允许配图占位并附带 data-preview-card-id 供工作台双向定位；
    - preview_mode=False（微信推稿）绝不输出占位元素或工作台交互属性；
    - reading_layout='paired' 维持逐段双语零回归；'zh_then_en' 输出先中文区、后英文区。
    """
    effective_layout = reading_layout or getattr(serialized, "reading_layout", "paired") or "paired"
    sig_avatar = avatar_src or hs.layout_src("signature", preview_mode)

    if effective_layout == "zh_then_en":
        zh_fragments = _render_split_section(serialized.render_blocks, lang="zh", preview_mode=preview_mode)
        has_en_section = bool(
            serialized.title_en.strip()
            or any(
                b.section_target == "en"
                or b.kind == "heading"
                or (b.kind == "blockquote" and any(sb.lang_hint == "en" for sb in b.sub_blocks))
                for b in serialized.render_blocks
            )
        )
        all_fragments: list[str] = list(zh_fragments)
        if has_en_section:
            en_fragments = _render_split_section(serialized.render_blocks, lang="en", preview_mode=preview_mode)
            all_fragments.append(hs.english_section_banner(serialized.title_en, preview_mode))
            all_fragments.extend(en_fragments)
            sig_html = hs.signature(True, sig_avatar, signature_id=serialized.signature_id, lang="en")
        else:
            sig_html = hs.signature(False, sig_avatar, signature_id=serialized.signature_id, lang="both")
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
            inner_html="".join(all_fragments) + sig_html,
        )

    fragments: list[str] = []

    for block in serialized.render_blocks:
        if block.kind == "heading":
            if block.level == 2:
                zh_html = _render_inline(block.zh_inline, in_h2=True)
                en_html = _render_inline(block.en_inline, in_en=True, in_h2=True) if block.en_inline else ""
                badge = _el(
                    "img",
                    {
                        "display": "block",
                        "flex": "0 0 auto",
                        "width": "28px",
                        "height": "24px",
                        "marginRight": "10px",
                    },
                    {
                        "src": hs.layout_src("robot-heading", preview_mode),
                        "width": "28",
                        "height": "24",
                        "alt": "",
                        "aria-hidden": "true",
                    },
                )
                if en_html:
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
                else:
                    title_stack = _el("span", {"minWidth": 0, "color": hs.WHITE, "fontFamily": hs.SANS}, inner_html=zh_html)
                h2_style = {**hs.STYLES["h2"], "alignItems": "flex-start"}
                fragments.append(_el("h2", h2_style, inner_html=badge + title_stack))
            elif block.level == 3:
                zh_html = _render_inline(block.zh_inline)
                en_html = _render_inline(block.en_inline, in_en=True) if block.en_inline else ""
                combined = f"{zh_html} // {en_html}" if en_html else zh_html
                fragments.append(_el("h3", hs.STYLES["h3"], inner_html=combined))
            else:
                zh_html = _render_inline(block.zh_inline)
                en_html = _render_inline(block.en_inline, in_en=True) if block.en_inline else ""
                combined = f"{zh_html} // {en_html}" if en_html else zh_html
                fragments.append(_el("h4", hs.STYLES["h4"], inner_html=combined))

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
            fragments.append(_render_list_block(block))

        elif block.kind == "table":
            fragments.append(_render_table_block(block))

        elif block.kind == "image":
            fragments.append(_render_image_block(block, preview_mode=preview_mode))

        elif block.kind == "placeholder":
            fragments.append(_render_placeholder_block(block, preview_mode=preview_mode))

        elif block.kind == "hr":
            fragments.append(hs.divider(preview_mode))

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
