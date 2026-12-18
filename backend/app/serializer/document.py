"""唯一可写文档（Tiptap JSON）的统一序列化器。

同时服务于：
1. 手机实时预览（带占位块与双向定位 ID）
2. 微信推稿（干净 Markdown + 显式双语角色映射，禁止占位）
3. 单文件工作稿（带 hit-image 围栏）
4. 符合 AGENTS.md 规范的干净稿件导出包（article.md / prompts.md / images/）
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ..config import IP_ASSET_WHITELIST

RenderMode = Literal["preview", "publish", "bundle"]


class SerializationError(ValueError):
    """节点格式无法表示或映射错位时抛出，禁止静默丢失。"""

    def __init__(self, node_id: str, message: str) -> None:
        super().__init__(message)
        self.node_id = node_id
        self.message = message


@dataclass
class RenderBlock:
    kind: Literal[
        "heading",
        "paragraph",
        "blockquote",
        "code",
        "list",
        "table",
        "image",
        "placeholder",
        "hr",
    ]
    node_id: str = ""
    note_kind: str = ""
    level: int = 2
    role: Literal["zh", "en", "none"] = "none"
    inline_nodes: list[dict[str, Any]] = field(default_factory=list)
    zh_inline: list[dict[str, Any]] = field(default_factory=list)
    en_inline: list[dict[str, Any]] = field(default_factory=list)
    language: str = ""
    code_text: str = ""
    ordered: bool = False
    start: int = 1
    list_items: list[list[dict[str, Any]]] = field(default_factory=list)
    table_headers: list[str] = field(default_factory=list)
    table_alignments: list[str] = field(default_factory=list)
    table_rows: list[list[str]] = field(default_factory=list)
    image_src: str = ""
    image_alt: str = ""
    caption_zh: str = ""
    caption_en: str = ""
    card_id: str = ""
    card_number: int = 0
    group_id: str = ""
    ratio: str = "2:3"
    summary: str = ""
    status_label: str = ""
    pending_adopt: bool = False
    generating: bool = False
    sub_blocks: list["RenderBlock"] = field(default_factory=list)


@dataclass
class SerializedArticle:
    clean_markdown: str
    work_draft_markdown: str
    prompts_markdown: str
    render_blocks: list[RenderBlock]
    role_map: list[dict[str, str]]
    has_bilingual: bool
    unresolved: list[dict[str, Any]]
    plain_text: str
    bundle_images: dict[str, Path] = field(default_factory=dict)
    signature_id: str = "manuals"


def inline_nodes_to_markdown(nodes: list[dict[str, Any]] | None) -> str:
    if not nodes:
        return ""
    out: list[str] = []
    for node in nodes:
        ntype = node.get("type")
        if ntype == "hardBreak":
            out.append("\n")
            continue
        if ntype != "text":
            raise SerializationError("inline", f"不支持的行内节点类型：{ntype}")
        text = str(node.get("text", ""))
        marks = node.get("marks") or []
        mark_types = [m.get("type") for m in marks]
        formatted = f"`{text}`" if "code" in mark_types else text
        for m in marks:
            mt = m.get("type")
            if mt == "code":
                continue
            if mt == "bold":
                formatted = f"**{formatted}**"
            elif mt == "italic":
                formatted = f"*{formatted}*"
            elif mt == "highlight":
                formatted = f"=={formatted}=="
            elif mt == "underline":
                formatted = f"++{formatted}++"
            elif mt == "link":
                href = str((m.get("attrs") or {}).get("href", ""))
                if re.match(r"^https?://", href, re.I):
                    formatted = f"[{formatted}]({href})"
        out.append(formatted)
    joined = "".join(out)
    # 合并相邻同种外层标记（例如 ++终稿状态 ++++`F`++ -> ++终稿状态 `F`++）
    for marker in ("**", "==", "++"):
        joined = joined.replace(marker + marker, "")
    return joined


def inline_nodes_to_plain(nodes: list[dict[str, Any]] | None) -> str:
    if not nodes:
        return ""
    parts: list[str] = []
    for node in nodes:
        if node.get("type") == "hardBreak":
            parts.append(" ")
        elif node.get("type") == "text":
            parts.append(str(node.get("text", "")))
    return "".join(parts).strip()


def _asset_ext(mime_type: str) -> str:
    return ".png" if mime_type == "image/png" else ".jpg"


def _slug_filename(card: dict[str, Any], asset: dict[str, Any]) -> str:
    ext = _asset_ext(asset.get("mime_type", "image/png"))
    if card.get("is_cover"):
        return f"cover{ext}"
    short_id = str(card["id"]).replace("card_", "")[:6]
    return f"fig-{short_id}{ext}"


def _format_caption(zh: str, en: str) -> str:
    zh_c = zh.strip()
    en_c = en.strip()
    if zh_c and en_c:
        return f"{zh_c} // {en_c}"
    return zh_c or en_c


def _make_hit_image_fence(card: dict[str, Any], source_pair_ids: list[str], filename: str) -> str:
    payload = {
        "cardId": card["id"],
        "cardNumber": card["card_number"],
        "type": card["card_type"],
        "name": card["name"],
        "sourcePairIds": source_pair_ids,
        "summary": card["summary"],
        "ratio": card["ratio"],
        "refIds": card["ref_ids"],
        "file": filename,
        "prompt": card["prompt"],
    }
    return "```hit-image\n" + json.dumps(payload, ensure_ascii=False, indent=2) + "\n```"


def _card_unresolved_meta(
    card: dict[str, Any],
    latest_generations: dict[str, dict[str, Any]] | None,
    *,
    is_cover: bool,
) -> dict[str, Any]:
    gen = (latest_generations or {}).get(card["id"])
    gen_st = str(gen.get("status") or "") if isinstance(gen, dict) else ""
    gen_asset = gen.get("asset") if isinstance(gen, dict) else None
    has_pending = bool(isinstance(gen, dict) and gen.get("isPendingAdopt") and gen_asset)
    is_generating = gen_st in {"queued", "running"}
    latest_gen_failed = gen_st == "failed" and not has_pending
    has_prompt = bool((card.get("prompt") or "").strip())
    card_name = (card.get("name") or "").strip() or ("公众号封面" if is_cover else f"图 {int(card.get('card_number') or 0):02d}")

    if has_pending:
        reason = "新封面已生成，待核对采用" if is_cover else "新图已生成，待核对采用"
    elif is_generating:
        reason = "封面正在生成中" if is_cover else "配图正在生成中"
    elif card["state"] == "stale":
        reason = "封面方案已修改，待核对变更" if is_cover else "设计已修改，待核对变更"
    elif card["state"] == "failed":
        reason = "封面提示词生成失败" if is_cover else "提示词生成失败"
    elif latest_gen_failed:
        reason = "封面 AI 生图失败" if is_cover else "AI 生图失败"
    else:
        reason = "尚未生成或上传封面" if is_cover else "尚未生成或上传成图"

    return {
        "cardName": card_name,
        "hasPendingCandidate": has_pending,
        "isGenerating": is_generating,
        "latestGenFailed": latest_gen_failed,
        "hasPrompt": has_prompt,
        "reason": reason,
    }


def has_meaningful_body_content(serialized: SerializedArticle) -> bool:
    """判断正文是否存在实质内容块（纯文本、图片、待采用配图槽、非空代码块或表格）。"""
    if serialized.plain_text.strip():
        return True
    for block in serialized.render_blocks:
        if block.kind in {"image", "placeholder"}:
            return True
        if block.kind == "code" and block.code_text.strip():
            return True
        if block.kind == "table" and (
            any(h.strip() for h in block.table_headers)
            or any(any(cell.strip() for cell in row) for row in block.table_rows)
        ):
            return True
    return False


def serialize_article(
    *,
    article: dict[str, Any],
    groups: dict[str, dict[str, Any]],
    cards: dict[str, dict[str, Any]],
    assets: dict[str, dict[str, Any]],
    assets_dir: Path,
    mode: RenderMode = "preview",
    latest_generations: dict[str, dict[str, Any]] | None = None,
) -> SerializedArticle:
    document = article["document"]
    if not isinstance(document, dict) or document.get("type") != "doc":
        raise SerializationError("doc", "文档根节点结构损坏，缺少 type='doc'。")

    content = document.get("content")
    if not isinstance(content, list):
        raise SerializationError("doc", "文档缺少 content 节点数组。")

    title_zh = article["title"].strip()
    title_en = (article.get("title_en") or "").strip()
    # 兼容旧稿中被当作普通段落再次翻译的标题。只过滤未编辑且双语完全相同的首段。
    if len(content) > 1 and title_zh and title_en and content[0].get("type") == "bilingualPair":
        first = content[0]
        attrs = first.get("attrs") or {}
        parts = first.get("content") or []
        if (attrs.get("tag") == "p" and not attrs.get("userEdited") and len(parts) == 2
                and inline_nodes_to_markdown(parts[0].get("content")).strip() == title_zh
                and inline_nodes_to_markdown(parts[1].get("content")).strip() == title_en):
            content = content[1:]
    h1_line = f"# {title_zh} · {title_en}" if title_en else f"# {title_zh}"

    clean_parts: list[str] = [h1_line]
    work_parts: list[str] = [h1_line]
    render_blocks: list[RenderBlock] = []
    role_map: list[dict[str, str]] = []
    unresolved: list[dict[str, Any]] = []
    plain_chunks: list[str] = []
    bundle_images: dict[str, Path] = {}
    has_bilingual = bool(title_en)

    # 先检查独立封面状态（封面不插入正文，但需要进入未决列表和导出包）
    cover_card_id = article.get("cover_card_id")
    cover_card = cards.get(cover_card_id) if cover_card_id else None
    if not cover_card:
        unresolved.append({"kind": "cover", "cardId": "", "cardNumber": 0, "cardName": "公众号封面", "reason": "缺少独立封面方案"})
    else:
        cover_asset = assets.get(cover_card["asset_id"]) if cover_card.get("asset_id") else None
        if cover_card["state"] != "adopted" or not cover_asset:
            meta = _card_unresolved_meta(cover_card, latest_generations, is_cover=True)
            unresolved.append(
                {
                    "kind": "cover",
                    "cardId": cover_card["id"],
                    "cardNumber": 0,
                    "state": cover_card["state"],
                    **meta,
                }
            )
        else:
            fname = _slug_filename(cover_card, cover_asset)
            bundle_images[f"images/{fname}"] = assets_dir / cover_asset["orig_rel_path"]
            work_parts.append(_make_hit_image_fence(cover_card, [], f"images/{fname}"))

    def resolve_image_src(card_or_asset_id: str, asset_row: dict[str, Any], bundle_name: str) -> str:
        if mode == "preview":
            return f"/api/assets/{asset_row['id']}?variant=compressed"
        if mode == "bundle":
            bundle_images[f"images/{bundle_name}"] = assets_dir / asset_row["orig_rel_path"]
            return f"./images/{bundle_name}"
        # publish 模式由服务端直接取私有目录绝对路径（绝不接受用户输入路径）
        return str((assets_dir / asset_row["orig_rel_path"]).resolve())

    def emit_pair_node(node: dict[str, Any]) -> None:
        nonlocal has_bilingual
        attrs = node.get("attrs") or {}
        pair_id = str(attrs.get("pairId") or "")
        tag = attrs.get("tag", "p")
        marker = {"elder": "[!MASTER]", "robot": "[!ROBOT]"}.get(tag)
        children = node.get("content") or []
        zh_child = next((c for c in children if c.get("type") == "zhParagraph"), None)
        en_child = next((c for c in children if c.get("type") == "enParagraph"), None)
        if zh_child is None:
            raise SerializationError(pair_id or "bilingualPair", "双语段落组缺少 zhParagraph 子节点。")

        zh_inline = zh_child.get("content") or []
        en_inline = (en_child.get("content") or []) if en_child else []
        zh_md = inline_nodes_to_markdown(zh_inline).strip()
        en_md = inline_nodes_to_markdown(en_inline).strip()
        en_ready = bool(attrs.get("enReady")) and bool(en_md)

        if not zh_md and not en_md:
            return

        if zh_md:
            plain_chunks.append(inline_nodes_to_plain(zh_inline))
        if en_ready:
            has_bilingual = True
            plain_chunks.append(inline_nodes_to_plain(en_inline))

        if tag == "blockquote" or marker:
            prefix = f"> {marker}\n>\n" if marker else ""
            if en_ready and zh_md:
                q_md = prefix + "> " + zh_md.replace("\n", "\n> ") + "\n>\n> " + en_md.replace("\n", "\n> ")
                clean_parts.append(q_md)
                work_parts.append(q_md)
                sub = [
                    RenderBlock(kind="paragraph", node_id=f"{pair_id}:zh", role="zh", inline_nodes=zh_inline),
                    RenderBlock(kind="paragraph", node_id=f"{pair_id}:en", role="en", inline_nodes=en_inline),
                ]
                role_map.append({"nodeId": f"{pair_id}:zh", "role": "zh"})
                role_map.append({"nodeId": f"{pair_id}:en", "role": "en"})
                render_blocks.append(RenderBlock(kind="blockquote", node_id=pair_id, note_kind=tag if marker else "", sub_blocks=sub))
            else:
                only_md = zh_md or en_md
                only_inline = zh_inline if zh_md else en_inline
                q_md = prefix + "> " + only_md.replace("\n", "\n> ")
                clean_parts.append(q_md)
                work_parts.append(q_md)
                sub = [RenderBlock(kind="paragraph", node_id=pair_id, role="none", inline_nodes=only_inline)]
                role_map.append({"nodeId": pair_id, "role": "none"})
                render_blocks.append(RenderBlock(kind="blockquote", node_id=pair_id, note_kind=tag if marker else "", sub_blocks=sub))
        else:
            if en_ready and zh_md:
                clean_parts.append(zh_md)
                clean_parts.append(en_md)
                work_parts.append(zh_md)
                work_parts.append(en_md)
                render_blocks.append(
                    RenderBlock(kind="paragraph", node_id=f"{pair_id}:zh", role="zh", inline_nodes=zh_inline)
                )
                render_blocks.append(
                    RenderBlock(kind="paragraph", node_id=f"{pair_id}:en", role="en", inline_nodes=en_inline)
                )
                role_map.append({"nodeId": f"{pair_id}:zh", "role": "zh"})
                role_map.append({"nodeId": f"{pair_id}:en", "role": "en"})
            else:
                only_md = zh_md or en_md
                only_inline = zh_inline if zh_md else en_inline
                clean_parts.append(only_md)
                work_parts.append(only_md)
                render_blocks.append(
                    RenderBlock(kind="paragraph", node_id=pair_id, role="none", inline_nodes=only_inline)
                )
                role_map.append({"nodeId": pair_id, "role": "none"})

    for node in content:
        ntype = node.get("type")
        attrs = node.get("attrs") or {}

        if ntype == "bilingualHeading":
            node_id = str(attrs.get("id") or "")
            level = int(attrs.get("level") or 2)
            children = node.get("content") or []
            zh_h = next((c for c in children if c.get("type") == "zhHeading"), None)
            en_h = next((c for c in children if c.get("type") == "enHeading"), None)
            if zh_h is None:
                raise SerializationError(node_id or "bilingualHeading", "双语标题缺少 zhHeading 子节点。")
            zh_inline = zh_h.get("content") or []
            en_inline = (en_h.get("content") or []) if en_h else []
            zh_md = inline_nodes_to_markdown(zh_inline).strip()
            en_md = inline_nodes_to_markdown(en_inline).strip()
            en_ready = bool(attrs.get("enReady")) and bool(en_md)
            if en_ready:
                has_bilingual = True
            hashes = "#" * max(2, min(level, 4))
            heading_md = f"{hashes} {zh_md} // {en_md}" if en_ready else f"{hashes} {zh_md}"
            clean_parts.append(heading_md)
            work_parts.append(heading_md)
            plain_chunks.append(inline_nodes_to_plain(zh_inline))
            render_blocks.append(
                RenderBlock(
                    kind="heading",
                    node_id=node_id,
                    level=max(2, min(level, 4)),
                    zh_inline=zh_inline,
                    en_inline=en_inline if en_ready else [],
                )
            )
            continue

        if ntype == "bilingualPair":
            emit_pair_node(node)
            continue

        if ntype == "protectedCodeBlock":
            node_id = str(attrs.get("id") or "")
            lang = str(attrs.get("language") or "").strip()
            code_text = "".join(str(c.get("text", "")) for c in (node.get("content") or []))
            fence_md = f"```{lang}\n{code_text}\n```"
            clean_parts.append(fence_md)
            work_parts.append(fence_md)
            render_blocks.append(
                RenderBlock(kind="code", node_id=node_id, language=lang, code_text=code_text)
            )
            continue

        if ntype in {"bulletList", "orderedList"}:
            ordered = ntype == "orderedList"
            start = int(attrs.get("start") or 1)
            items_inline: list[list[dict[str, Any]]] = []
            md_lines: list[str] = []
            for idx, li in enumerate(node.get("content") or []):
                p_node = next((c for c in (li.get("content") or []) if c.get("type") == "paragraph"), None)
                inlines = (p_node.get("content") or []) if p_node else []
                items_inline.append(inlines)
                prefix = f"{start + idx}. " if ordered else "- "
                md_lines.append(prefix + inline_nodes_to_markdown(inlines).strip())
                plain_chunks.append(inline_nodes_to_plain(inlines))
            list_md = "\n".join(md_lines)
            clean_parts.append(list_md)
            work_parts.append(list_md)
            render_blocks.append(
                RenderBlock(kind="list", ordered=ordered, start=start, list_items=items_inline)
            )
            continue

        if ntype == "protectedTable":
            node_id = str(attrs.get("id") or "")
            headers = [str(h) for h in (attrs.get("headers") or [])]
            alignments = [str(a) for a in (attrs.get("alignments") or ["left"] * len(headers))]
            rows = [[str(c) for c in r] for r in (attrs.get("rows") or [])]
            sep = []
            for a in alignments:
                if a == "center":
                    sep.append(":---:")
                elif a == "right":
                    sep.append("---:")
                else:
                    sep.append("---")
            tbl_lines = [
                "| " + " | ".join(headers) + " |",
                "| " + " | ".join(sep) + " |",
                *("| " + " | ".join(r) + " |" for r in rows),
            ]
            tbl_md = "\n".join(tbl_lines)
            clean_parts.append(tbl_md)
            work_parts.append(tbl_md)
            render_blocks.append(
                RenderBlock(
                    kind="table",
                    node_id=node_id,
                    table_headers=headers,
                    table_alignments=alignments,
                    table_rows=rows,
                )
            )
            continue

        if ntype == "originalImage":
            node_id = str(attrs.get("id") or "")
            asset_id = attrs.get("assetId")
            cap_zh = str(attrs.get("captionZh") or attrs.get("alt") or "")
            cap_en = str(attrs.get("captionEn") or "")
            caption = _format_caption(cap_zh, cap_en)
            if asset_id and asset_id in assets:
                asset_row = assets[asset_id]
                fname = f"orig-{node_id[:8]}{_asset_ext(asset_row['mime_type'])}"
                img_src = resolve_image_src(node_id, asset_row, fname)
                md_line = f"![{caption}]({img_src})"
                clean_parts.append(md_line)
                work_parts.append(md_line)
                if cap_zh and cap_en:
                    has_bilingual = True
                render_blocks.append(
                    RenderBlock(
                        kind="image",
                        node_id=node_id,
                        image_src=img_src,
                        image_alt=caption,
                        caption_zh=cap_zh,
                        caption_en=cap_en,
                    )
                )
            else:
                unresolved.append(
                    {
                        "kind": "original_image",
                        "nodeId": node_id,
                        "src": str(attrs.get("src") or ""),
                        "reason": f"原稿缺失图片「{attrs.get('src') or node_id}」，请原位补传或移除",
                    }
                )
                render_blocks.append(
                    RenderBlock(
                        kind="placeholder",
                        node_id=node_id,
                        summary=f"原稿缺图：{attrs.get('src') or node_id}",
                        status_label="待补传原图",
                        ratio="16:9",
                    )
                )
            continue

        if ntype == "figureGroupSlot":
            group_id = str(attrs.get("groupId") or "")
            group = groups.get(group_id)
            if not group or group.get("restored"):
                raise SerializationError(group_id or "figureGroupSlot", f"配图组 {group_id} 不存在或已恢复。")
            group_cards = [cards[cid] for cid in group["card_ids"] if cid in cards]
            if not group_cards:
                raise SerializationError(group_id, f"配图组 {group_id} 缺少关联卡片。")

            all_adopted = True
            for c in group_cards:
                c_asset = assets.get(c["asset_id"]) if c.get("asset_id") else None
                if c["state"] != "adopted" or not c_asset:
                    all_adopted = False
                    meta = _card_unresolved_meta(c, latest_generations, is_cover=False)
                    unresolved.append(
                        {
                            "kind": "card",
                            "cardId": c["id"],
                            "groupId": group_id,
                            "cardNumber": c["card_number"],
                            "state": c["state"],
                            **meta,
                        }
                    )

            for c in group_cards:
                c_asset = assets.get(c["asset_id"]) if c.get("asset_id") else None
                fname = _slug_filename(c, c_asset) if c_asset else f"fig-{str(c['id']).replace('card_', '')[:6]}.png"
                work_parts.append(_make_hit_image_fence(c, group["source_pair_ids"], f"images/{fname}"))

            if all_adopted:
                for c in group_cards:
                    c_asset = assets[c["asset_id"]]
                    fname = _slug_filename(c, c_asset)
                    img_src = resolve_image_src(c["id"], c_asset, fname)
                    # 配图卡片本身已包含双语图文内容，正文排版与导出不再附加图下说明
                    md_img = f"![]({img_src})"
                    clean_parts.append(md_img)
                    work_parts.append(md_img)
                    render_blocks.append(
                        RenderBlock(
                            kind="image",
                            node_id=c["id"],
                            card_id=c["id"],
                            card_number=c["card_number"],
                            group_id=group_id,
                            image_src=img_src,
                            image_alt="",
                            caption_zh="",
                            caption_en="",
                        )
                    )
                after_zh = (group.get("after_zh") or "").strip()
                after_en = (group.get("after_en") or "").strip()
                if after_zh:
                    clean_parts.append(after_zh)
                    work_parts.append(after_zh)
                    plain_chunks.append(after_zh)
                    if after_en:
                        has_bilingual = True
                        clean_parts.append(after_en)
                        work_parts.append(after_en)
                        render_blocks.append(
                            RenderBlock(
                                kind="paragraph",
                                node_id=f"{group_id}:after_zh",
                                role="zh",
                                inline_nodes=[{"type": "text", "text": after_zh}],
                            )
                        )
                        render_blocks.append(
                            RenderBlock(
                                kind="paragraph",
                                node_id=f"{group_id}:after_en",
                                role="en",
                                inline_nodes=[{"type": "text", "text": after_en}],
                            )
                        )
                        role_map.append({"nodeId": f"{group_id}:after_zh", "role": "zh"})
                        role_map.append({"nodeId": f"{group_id}:after_en", "role": "en"})
                    else:
                        render_blocks.append(
                            RenderBlock(
                                kind="paragraph",
                                node_id=f"{group_id}:after",
                                role="none",
                                inline_nodes=[{"type": "text", "text": after_zh}],
                            )
                        )
                        role_map.append({"nodeId": f"{group_id}:after", "role": "none"})
            else:
                # 组内尚未全部采用：预览态展示卡片占位；未完成整组时保留原段文本在 clean_markdown 不静默丢失
                for c in group_cards:
                    c_asset = assets.get(c["asset_id"]) if c.get("asset_id") else None
                    if c["state"] == "adopted" and c_asset and mode == "preview":
                        fname = _slug_filename(c, c_asset)
                        img_src = resolve_image_src(c["id"], c_asset, fname)
                        render_blocks.append(
                            RenderBlock(
                                kind="image",
                                node_id=c["id"],
                                card_id=c["id"],
                                card_number=c["card_number"],
                                group_id=group_id,
                                image_src=img_src,
                                image_alt="",
                                caption_zh="",
                                caption_en="",
                            )
                        )
                    else:
                        gen = (latest_generations or {}).get(c["id"]) if mode == "preview" else None
                        gen_asset = gen.get("asset") if isinstance(gen, dict) else None
                        if (
                            mode == "preview"
                            and isinstance(gen, dict)
                            and gen.get("isPendingAdopt")
                            and isinstance(gen_asset, dict)
                            and gen_asset.get("url")
                        ):
                            render_blocks.append(
                                RenderBlock(
                                    kind="image",
                                    node_id=c["id"],
                                    card_id=c["id"],
                                    card_number=c["card_number"],
                                    group_id=group_id,
                                    image_src=str(gen_asset["url"]),
                                    image_alt="",
                                    caption_zh="",
                                    caption_en="",
                                    status_label="AI 成图待核对（点击定位并采用）",
                                    pending_adopt=True,
                                )
                            )
                        else:
                            gen_st = str(gen.get("status") or "") if isinstance(gen, dict) else ""
                            is_gen_active = gen_st in {"queued", "running"}
                            if is_gen_active:
                                status_txt = "AI 生图中…"
                            elif gen_st == "failed":
                                status_txt = "AI 生图失败（点击重试）"
                            elif c["state"] == "failed":
                                status_txt = "提示词失败"
                            elif c["state"] == "stale":
                                status_txt = "设计已改，待核对"
                            else:
                                status_txt = "待配图"
                            render_blocks.append(
                                RenderBlock(
                                    kind="placeholder",
                                    node_id=c["id"],
                                    card_id=c["id"],
                                    card_number=c["card_number"],
                                    group_id=group_id,
                                    ratio=c.get("ratio") or ("1024/2320" if c.get("card_type") == "comic" else "2/3"),
                                    summary=c.get("summary") or c.get("name") or "",
                                    status_label=status_txt,
                                    generating=is_gen_active,
                                )
                            )
                if mode != "preview":
                    # 在导出工作包但尚有未决卡片时，还原原段落以保证 clean_markdown 信息完整
                    for src_node in group.get("source_nodes") or []:
                        if src_node.get("type") == "bilingualPair":
                            emit_pair_node(src_node)
            continue

        if ntype == "horizontalRule":
            clean_parts.append("---")
            work_parts.append("---")
            render_blocks.append(RenderBlock(kind="hr"))
            continue

        raise SerializationError(str(attrs.get("id") or ntype), f"遇到无法序列化的节点类型：{ntype}")

    # 生成 prompts.md（符合 AGENTS.md 约定）
    prompt_lines = [f"# {title_zh} · 配图提示词清单", ""]
    ordered_cards = sorted(cards.values(), key=lambda c: (0 if c.get("is_cover") else 1, c.get("card_number", 0)))
    for c in ordered_cards:
        # 已恢复卡片跳过
        if not c.get("is_cover") and c.get("group_id"):
            grp = groups.get(c["group_id"])
            if not grp or grp.get("restored"):
                continue
        label = "封面" if c.get("is_cover") else f"图 {int(c['card_number']):02d}"
        c_asset = assets.get(c["asset_id"]) if c.get("asset_id") else None
        fname = f"images/{_slug_filename(c, c_asset)}" if c_asset else f"images/fig-{str(c['id']).replace('card_', '')[:6]}.png（待上传）"
        refs_text = "、".join(
            f"{IP_ASSET_WHITELIST[r]['label']} (`media/ip/{IP_ASSET_WHITELIST[r]['filename']}`)"
            for r in (c.get("ref_ids") or [])
            if r in IP_ASSET_WHITELIST
        ) or "无（纯信息构图）"
        prompt_lines.extend(
            [
                f"## {label} · {c.get('name') or c.get('card_type')}",
                "",
                f"- **用途**：{c.get('summary') or '—'}",
                f"- **图型 / 比例**：`{c.get('card_type')}` / `{c.get('ratio')}`",
                f"- **参考素材**：{refs_text}",
                f"- **对应文件**：`{fname}`",
                "",
                "```text",
                (c.get("prompt") or "").strip(),
                "```",
                "",
            ]
        )

    return SerializedArticle(
        clean_markdown="\n\n".join(clean_parts) + "\n",
        work_draft_markdown="\n\n".join(work_parts) + "\n",
        prompts_markdown="\n".join(prompt_lines),
        render_blocks=render_blocks,
        role_map=role_map,
        has_bilingual=has_bilingual,
        unresolved=unresolved,
        plain_text="\n".join(p for p in plain_chunks if p),
        bundle_images=bundle_images,
        signature_id=document.get("signatureId", "manuals"),
    )


def build_export_zip(slug: str, serialized: SerializedArticle) -> bytes:
    """按 AGENTS.md 目录规范生成独立导出包 ZIP，不覆盖仓库原有草稿。"""
    safe_slug = re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-") or "article-export"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{safe_slug}/article.md", serialized.clean_markdown.encode("utf-8"))
        zf.writestr(f"{safe_slug}/prompts.md", serialized.prompts_markdown.encode("utf-8"))
        for rel_path, disk_path in serialized.bundle_images.items():
            if disk_path.is_file():
                zf.write(disk_path, arcname=f"{safe_slug}/{rel_path}")
    return buf.getvalue()
