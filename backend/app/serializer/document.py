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

from ..ai.split_spec import (
    SplitValidationError,
    apply_translated_list_matrix,
    compute_card_source_hash,
    compute_list_source_hash,
    compute_table_source_hash,
    extract_source_pairs_projection,
    inspect_list_shape,
    is_valid_list_en_items,
    is_valid_stored_fact_manifest,
    resolve_locked_refs,
)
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
        "en_steps",
        "placeholder",
        "hr",
    ]
    node_id: str = ""
    note_kind: str = ""
    level: int = 2
    role: Literal["zh", "en", "none"] = "none"
    section_target: Literal["both", "zh", "en"] = "both"
    lang_hint: Literal["zh", "en", "both", "neutral"] = "neutral"
    image_language: Literal["bilingual", "zh", "en"] = "bilingual"
    en_steps_text: str = ""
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
    title_zh: str = ""
    title_en: str = ""
    reading_layout: str = "paired"
    clean_markdown_zh: str = ""
    clean_markdown_en: str = ""
    prompts_markdown_zh: str = ""
    prompts_markdown_en: str = ""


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


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def _is_valid_en_table(
    headers: list[str],
    rows: list[list[str]],
    headers_en_raw: Any,
    rows_en_raw: Any,
) -> bool:
    if not (
        isinstance(headers_en_raw, list)
        and isinstance(rows_en_raw, list)
        and len(headers_en_raw) == len(headers)
        and len(rows_en_raw) == len(rows)
    ):
        return False
    for zh_h, en_h in zip(headers, headers_en_raw):
        if not isinstance(en_h, str):
            return False
        if zh_h.strip() and not en_h.strip():
            return False
    for zh_row, en_row in zip(rows, rows_en_raw):
        if not isinstance(en_row, list) or len(en_row) != len(headers):
            return False
        for zh_cell, en_cell in zip(zh_row, en_row):
            if not isinstance(en_cell, str):
                return False
            if zh_cell.strip() and not en_cell.strip():
                return False
    return True


def _slug_filename(card: dict[str, Any], asset: dict[str, Any], *, image_language: str = "bilingual") -> str:
    ext = _asset_ext(asset.get("mime_type", "image/png"))
    if card.get("is_cover"):
        return f"cover{ext}"
    short_id = str(card["id"]).replace("card_", "")[:6]
    if image_language in {"zh", "en"}:
        return f"fig-{short_id}-{image_language}{ext}"
    return f"fig-{short_id}{ext}"


def _lookup_latest_gen(
    latest_generations: dict[Any, dict[str, Any]] | None,
    card_id: str,
    image_language: str,
) -> dict[str, Any] | None:
    if not latest_generations:
        return None
    hit = latest_generations.get((card_id, image_language))
    if hit is not None:
        return hit
    if image_language == "bilingual":
        legacy = latest_generations.get(card_id)
        if isinstance(legacy, dict) and legacy.get("imageLanguage", "bilingual") == "bilingual":
            return legacy
    return None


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
    latest_generations: dict[Any, dict[str, Any]] | None,
    *,
    is_cover: bool,
    image_language: str = "bilingual",
    variant: dict[str, Any] | None = None,
) -> dict[str, Any]:
    gen = _lookup_latest_gen(latest_generations, card["id"], image_language)
    gen_st = str(gen.get("status") or "") if isinstance(gen, dict) else ""
    gen_asset = gen.get("asset") if isinstance(gen, dict) else None
    has_pending = bool(isinstance(gen, dict) and gen.get("isPendingAdopt") and gen_asset)
    is_generating = gen_st in {"queued", "running"}
    latest_gen_failed = gen_st == "failed" and not has_pending
    target_state = (variant.get("state") if variant else "pending") if image_language in {"zh", "en"} else card["state"]
    target_prompt = (variant.get("prompt") if variant else "") if image_language in {"zh", "en"} else card.get("prompt")
    has_prompt = bool((target_prompt or "").strip())
    base_name = (card.get("name") or "").strip() or ("公众号封面" if is_cover else f"图 {int(card.get('card_number') or 0):02d}")
    lang_suffix = "（中文版）" if image_language == "zh" else ("（英文版）" if image_language == "en" else "")
    card_name = f"{base_name}{lang_suffix}"

    if has_pending:
        reason = "新封面已生成，待核对采用" if is_cover else f"新图{lang_suffix}已生成，待核对采用"
    elif is_generating:
        reason = "封面正在生成中" if is_cover else f"配图{lang_suffix}正在生成中"
    elif target_state == "stale":
        reason = "封面方案已修改，待核对变更" if is_cover else f"设计{lang_suffix}已修改，待核对变更"
    elif target_state == "failed":
        reason = "封面提示词生成失败" if is_cover else f"提示词{lang_suffix}生成失败"
    elif latest_gen_failed:
        reason = "封面 AI 生图失败" if is_cover else f"AI 生图{lang_suffix}失败"
    else:
        reason = "尚未生成或上传封面" if is_cover else f"尚未生成或上传{lang_suffix or '成图'}"

    return {
        "cardName": card_name,
        "imageLanguage": image_language,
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
    latest_generations: dict[Any, dict[str, Any]] | None = None,
    card_variants: dict[str, dict[str, dict[str, Any]]] | None = None,
    reading_layout: str | None = None,
) -> SerializedArticle:
    document = article["document"]
    if not isinstance(document, dict) or document.get("type") != "doc":
        raise SerializationError("doc", "文档根节点结构损坏，缺少 type='doc'。")

    content = document.get("content")
    if not isinstance(content, list):
        raise SerializationError("doc", "文档缺少 content 节点数组。")

    effective_layout = reading_layout or str(article.get("reading_layout") or "paired")
    if effective_layout not in {"paired", "zh_then_en"}:
        effective_layout = "paired"
    is_split = effective_layout == "zh_then_en"
    variants_map = card_variants or {}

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
    clean_zh_parts: list[str] = [f"# {title_zh}"]
    clean_en_parts: list[str] = [f"# {title_en}" if title_en else "# [English translation pending]"]
    work_parts: list[str] = [h1_line]
    render_blocks: list[RenderBlock] = []
    role_map: list[dict[str, str]] = []
    unresolved: list[dict[str, Any]] = []
    plain_chunks: list[str] = []
    bundle_images: dict[str, Path] = {}
    has_bilingual = bool(title_en)

    if is_split and title_zh and not title_en:
        unresolved.append(
            {
                "kind": "english_translation_missing",
                "nodeId": "title",
                "nodeType": "title",
                "reason": "文章缺少英文标题（titleEn），先中后英模式下需补齐后方可送稿",
            }
        )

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
                clean_zh_parts.append(prefix + "> " + zh_md.replace("\n", "\n> "))
                clean_en_parts.append(prefix + "> " + en_md.replace("\n", "\n> "))
                sub = [
                    RenderBlock(kind="paragraph", node_id=f"{pair_id}:zh", role="zh", section_target="zh", lang_hint="zh", inline_nodes=zh_inline),
                    RenderBlock(kind="paragraph", node_id=f"{pair_id}:en", role="en", section_target="en", lang_hint="en", inline_nodes=en_inline),
                ]
                role_map.append({"nodeId": f"{pair_id}:zh", "role": "zh"})
                role_map.append({"nodeId": f"{pair_id}:en", "role": "en"})
                render_blocks.append(RenderBlock(kind="blockquote", node_id=pair_id, note_kind=tag if marker else "", section_target="both", lang_hint="both", sub_blocks=sub))
            else:
                only_md = zh_md or en_md
                only_inline = zh_inline if zh_md else en_inline
                only_lang: Literal["zh", "en"] = "zh" if zh_md else "en"
                q_md = prefix + "> " + only_md.replace("\n", "\n> ")
                clean_parts.append(q_md)
                work_parts.append(q_md)
                if only_lang == "zh":
                    clean_zh_parts.append(q_md)
                    if is_split:
                        node_label = {"blockquote": "引用", "elder": "老师傅手记", "robot": "小机器人问"}.get(tag, "引用块")
                        unresolved.append(
                            {
                                "kind": "english_translation_missing",
                                "nodeId": pair_id,
                                "nodeType": tag,
                                "reason": f"{node_label}「{inline_nodes_to_plain(zh_inline)[:24]}」缺少英文译文，先中后英模式下需补齐后方可送稿",
                            }
                        )
                else:
                    clean_en_parts.append(q_md)
                sub = [RenderBlock(kind="paragraph", node_id=pair_id, role="none", section_target=only_lang, lang_hint=only_lang, inline_nodes=only_inline)]
                role_map.append({"nodeId": pair_id, "role": "none"})
                render_blocks.append(RenderBlock(kind="blockquote", node_id=pair_id, note_kind=tag if marker else "", section_target=only_lang if is_split else "both", lang_hint=only_lang, sub_blocks=sub))
        else:
            if en_ready and zh_md:
                clean_parts.append(zh_md)
                clean_parts.append(en_md)
                work_parts.append(zh_md)
                work_parts.append(en_md)
                clean_zh_parts.append(zh_md)
                clean_en_parts.append(en_md)
                render_blocks.append(
                    RenderBlock(kind="paragraph", node_id=f"{pair_id}:zh", role="zh", section_target="zh", lang_hint="zh", inline_nodes=zh_inline)
                )
                render_blocks.append(
                    RenderBlock(kind="paragraph", node_id=f"{pair_id}:en", role="en", section_target="en", lang_hint="en", inline_nodes=en_inline)
                )
                role_map.append({"nodeId": f"{pair_id}:zh", "role": "zh"})
                role_map.append({"nodeId": f"{pair_id}:en", "role": "en"})
            else:
                only_md = zh_md or en_md
                only_inline = zh_inline if zh_md else en_inline
                only_lang = "zh" if zh_md else "en"
                clean_parts.append(only_md)
                work_parts.append(only_md)
                if only_lang == "zh":
                    clean_zh_parts.append(only_md)
                    if is_split:
                        unresolved.append(
                            {
                                "kind": "english_translation_missing",
                                "nodeId": pair_id,
                                "nodeType": "p",
                                "reason": f"正文段落「{inline_nodes_to_plain(zh_inline)[:24]}」缺少英文译文，先中后英模式下需补齐后方可送稿",
                            }
                        )
                else:
                    clean_en_parts.append(only_md)
                render_blocks.append(
                    RenderBlock(kind="paragraph", node_id=pair_id, role="none", section_target=only_lang if is_split else "both", lang_hint=only_lang, inline_nodes=only_inline)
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
            clean_zh_parts.append(f"{hashes} {zh_md}")
            if en_ready:
                clean_en_parts.append(f"{hashes} {en_md}")
            elif is_split and zh_md:
                clean_en_parts.append(f"{hashes} [English translation pending]")
                unresolved.append(
                    {
                        "kind": "english_translation_missing",
                        "nodeId": node_id,
                        "nodeType": "heading",
                        "reason": f"章节标题「{inline_nodes_to_plain(zh_inline)[:24]}」缺少英文译文，先中后英模式下需补齐后方可送稿",
                    }
                )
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
            clean_zh_parts.append(fence_md)
            clean_en_parts.append(fence_md)
            render_blocks.append(
                RenderBlock(kind="code", node_id=node_id, language=lang, code_text=code_text)
            )
            continue

        if ntype in {"bulletList", "orderedList"}:
            ordered = ntype == "orderedList"
            start = int(attrs.get("start") or 1)
            node_id = str(attrs.get("id") or f"list_{len(render_blocks)}")
            ok_list_shape, list_shape_reason = inspect_list_shape(node)
            items_inline: list[list[dict[str, Any]]] = []
            md_lines: list[str] = []
            list_has_cjk = False
            for idx, li in enumerate(node.get("content") or []):
                p_node = next((c for c in (li.get("content") or []) if c.get("type") == "paragraph"), None)
                inlines = (p_node.get("content") or []) if p_node else []
                items_inline.append(inlines)
                plain_item = inline_nodes_to_plain(inlines)
                if _has_cjk(plain_item):
                    list_has_cjk = True
                prefix = f"{start + idx}. " if ordered else "- "
                md_lines.append(prefix + inline_nodes_to_markdown(inlines).strip())
                plain_chunks.append(plain_item)
            list_md = "\n".join(md_lines)
            clean_parts.append(list_md)
            work_parts.append(list_md)
            clean_zh_parts.append(list_md)
            if not is_split:
                render_blocks.append(
                    RenderBlock(kind="list", node_id=node_id, ordered=ordered, start=start, list_items=items_inline)
                )
            else:
                render_blocks.append(
                    RenderBlock(kind="list", node_id=f"{node_id}:zh", section_target="zh", lang_hint="zh", ordered=ordered, start=start, list_items=items_inline)
                )
                if not ok_list_shape:
                    unresolved.append(
                        {
                            "kind": "list_en",
                            "code": "UNSUPPORTED_LIST_SHAPE",
                            "nodeId": node_id,
                            "reason": list_shape_reason,
                        }
                    )
                    if mode == "preview":
                        render_blocks.append(
                            RenderBlock(
                                kind="placeholder",
                                node_id=f"{node_id}:en",
                                section_target="en",
                                lang_hint="en",
                                summary=list_shape_reason,
                                status_label="列表结构待拆平",
                            )
                        )
                    continue

                cur_list_hash = compute_list_source_hash(node)
                stored_list_hash = attrs.get("enSourceHash")
                list_needs_review = bool(attrs.get("enNeedsReview"))
                list_hash_stale = bool(stored_list_hash and stored_list_hash != cur_list_hash)
                en_items_raw = attrs.get("enItems")
                valid_en_items, list_invalid_reason = (
                    is_valid_list_en_items(node, en_items_raw)
                    if en_items_raw is not None
                    else (False, "缺少英文译文")
                )
                if valid_en_items and not list_hash_stale and not list_needs_review:
                    has_bilingual = True
                    if all(isinstance(row, list) for row in en_items_raw):
                        en_inlines = apply_translated_list_matrix(node, en_items_raw)
                        en_md_lines = [
                            (f"{start + idx}. " if ordered else "- ") + inline_nodes_to_markdown(inls).strip()
                            for idx, inls in enumerate(en_inlines)
                        ]
                    else:
                        en_inlines = [[{"type": "text", "text": str(it).strip()}] for it in en_items_raw]
                        en_md_lines = [
                            (f"{start + idx}. " if ordered else "- ") + str(it).strip()
                            for idx, it in enumerate(en_items_raw)
                        ]
                    clean_en_parts.append("\n".join(en_md_lines))
                    render_blocks.append(
                        RenderBlock(kind="list", node_id=f"{node_id}:en", section_target="en", lang_hint="en", ordered=ordered, start=start, list_items=en_inlines)
                    )
                else:
                    if list_hash_stale or list_needs_review:
                        reason_txt = "正文列表源内容、链接或序号已变更，英文译文已过期，需重新核对确认后方可送稿"
                        status_lbl = "英文列表待核对"
                    elif not list_has_cjk and en_items_raw is None:
                        reason_txt = "纯英文/中立列表在先中后英模式下也需显式确认英文副本后方可送稿"
                        status_lbl = "待确认英文列表"
                    else:
                        reason_txt = f"正文列表英文译文未就绪（{list_invalid_reason}），先中后英模式下需补齐后方可送稿"
                        status_lbl = "待补英文列表"
                    unresolved.append(
                        {
                            "kind": "list_en",
                            "nodeId": node_id,
                            "reason": reason_txt,
                        }
                    )
                    if mode == "preview":
                        render_blocks.append(
                            RenderBlock(
                                kind="placeholder",
                                node_id=f"{node_id}:en",
                                section_target="en",
                                lang_hint="en",
                                summary=reason_txt,
                                status_label=status_lbl,
                            )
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
            clean_zh_parts.append(tbl_md)
            if not is_split:
                render_blocks.append(
                    RenderBlock(
                        kind="table",
                        node_id=node_id,
                        table_headers=headers,
                        table_alignments=alignments,
                        table_rows=rows,
                    )
                )
            else:
                render_blocks.append(
                    RenderBlock(
                        kind="table",
                        node_id=f"{node_id}:zh",
                        section_target="zh",
                        lang_hint="zh",
                        table_headers=headers,
                        table_alignments=alignments,
                        table_rows=rows,
                    )
                )
                cur_tbl_hash = compute_table_source_hash(node)
                stored_tbl_hash = attrs.get("enSourceHash")
                tbl_needs_review = bool(attrs.get("enNeedsReview"))
                tbl_hash_stale = bool(stored_tbl_hash and stored_tbl_hash != cur_tbl_hash)
                headers_en_raw = attrs.get("headersEn")
                rows_en_raw = attrs.get("rowsEn")
                table_has_cjk = any(_has_cjk(h) for h in headers) or any(
                    _has_cjk(cell) for row in rows for cell in row
                )
                valid_en_table = _is_valid_en_table(headers, rows, headers_en_raw, rows_en_raw)
                if valid_en_table and not tbl_hash_stale and not tbl_needs_review:
                    has_bilingual = True
                    en_headers = [str(h) for h in headers_en_raw]
                    en_rows = [[str(c) for c in r] for r in rows_en_raw]
                    en_tbl_lines = [
                        "| " + " | ".join(en_headers) + " |",
                        "| " + " | ".join(sep) + " |",
                        *("| " + " | ".join(r) + " |" for r in en_rows),
                    ]
                    clean_en_parts.append("\n".join(en_tbl_lines))
                    render_blocks.append(
                        RenderBlock(
                            kind="table",
                            node_id=f"{node_id}:en",
                            section_target="en",
                            lang_hint="en",
                            table_headers=en_headers,
                            table_alignments=alignments,
                            table_rows=en_rows,
                        )
                    )
                else:
                    if tbl_hash_stale or tbl_needs_review:
                        reason_txt = "受保护表格源内容已变更，英文译文已过期，需重新核对确认后方可送稿"
                        status_lbl = "英文表格待核对"
                    elif not table_has_cjk and headers_en_raw is None:
                        reason_txt = "纯英文/中立表格在先中后英模式下也需显式确认英文副本后方可送稿"
                        status_lbl = "待确认英文表格"
                    else:
                        reason_txt = "受保护表格缺少完整英文译文（headersEn/rowsEn），先中后英模式下需补齐后方可送稿"
                        status_lbl = "待补英文表格"
                    unresolved.append(
                        {
                            "kind": "table_en",
                            "nodeId": node_id,
                            "reason": reason_txt,
                        }
                    )
                    if mode == "preview":
                        render_blocks.append(
                            RenderBlock(
                                kind="placeholder",
                                node_id=f"{node_id}:en",
                                section_target="en",
                                lang_hint="en",
                                summary=reason_txt,
                                status_label=status_lbl,
                            )
                        )
            continue

        if ntype == "originalImage":
            node_id = str(attrs.get("id") or "")
            asset_id = attrs.get("assetId")
            cap_zh = str(attrs.get("captionZh") or attrs.get("alt") or "")
            cap_en = str(attrs.get("captionEn") or "")
            caption = _format_caption(cap_zh, cap_en)
            orig_img_src = ""
            if asset_id and asset_id in assets:
                asset_row = assets[asset_id]
                fname = f"orig-{node_id[:8]}{_asset_ext(asset_row['mime_type'])}"
                orig_img_src = resolve_image_src(node_id, asset_row, fname)
                md_line = f"![{caption}]({orig_img_src})"
                clean_parts.append(md_line)
                work_parts.append(md_line)
                clean_zh_parts.append(f"![{cap_zh}]({orig_img_src})")
                if cap_zh and cap_en:
                    has_bilingual = True
                render_blocks.append(
                    RenderBlock(
                        kind="image",
                        node_id=node_id,
                        section_target="zh" if is_split else "both",
                        lang_hint="zh" if is_split else "both",
                        image_language="zh" if is_split else "bilingual",
                        image_src=orig_img_src,
                        image_alt=cap_zh if is_split else caption,
                        caption_zh=cap_zh,
                        caption_en="" if is_split else cap_en,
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
                        section_target="zh" if is_split else "both",
                        lang_hint="zh" if is_split else "both",
                        summary=f"原稿缺图：{attrs.get('src') or node_id}",
                        status_label="待补传原图",
                        ratio="16:9",
                    )
                )
            if is_split:
                en_policy = str(attrs.get("enPolicy") or "pending")
                en_asset_id = attrs.get("enAssetId")
                en_steps = str(attrs.get("enSteps") or "").strip()
                src_lang = str(attrs.get("sourceLanguage") or "unknown")
                bound_src_aid = attrs.get("sourceAssetId")
                bound_src_sha = str(attrs.get("sourceSha256") or "")
                cur_src_sha = str(assets[asset_id].get("sha256") or "") if (asset_id and asset_id in assets) else ""
                binding_stale = bool(
                    (bound_src_aid and bound_src_aid != asset_id)
                    or (bound_src_sha and cur_src_sha and bound_src_sha != cur_src_sha)
                )
                en_same_bytes = bool(
                    en_policy == "en_screenshot"
                    and en_asset_id
                    and en_asset_id in assets
                    and cur_src_sha
                    and str(assets[en_asset_id].get("sha256") or "") == cur_src_sha
                )
                zh_ui_neutral_invalid = (en_policy == "neutral_reuse" and src_lang == "zh_ui")

                if not binding_stale and not en_same_bytes and en_policy == "en_screenshot" and en_asset_id and en_asset_id in assets:
                    en_asset_row = assets[en_asset_id]
                    en_fname = f"orig-{node_id[:8]}-en{_asset_ext(en_asset_row['mime_type'])}"
                    en_img_src = resolve_image_src(f"{node_id}:en", en_asset_row, en_fname)
                    has_bilingual = True
                    if cap_zh.strip() and not cap_en.strip():
                        unresolved.append(
                            {
                                "kind": "original_image_caption_en",
                                "nodeId": node_id,
                                "src": str(attrs.get("src") or ""),
                                "reason": f"原稿图片「{cap_zh[:24]}」缺少英文图注（captionEn），先中后英模式下需补齐后方可送稿",
                            }
                        )
                    clean_en_parts.append(f"![{cap_en}]({en_img_src})")
                    render_blocks.append(
                        RenderBlock(
                            kind="image",
                            node_id=f"{node_id}:en",
                            section_target="en",
                            lang_hint="en",
                            image_language="en",
                            image_src=en_img_src,
                            image_alt=cap_en,
                            caption_zh="",
                            caption_en=cap_en,
                        )
                    )
                elif not binding_stale and not zh_ui_neutral_invalid and en_policy == "neutral_reuse" and orig_img_src:
                    has_bilingual = True
                    if cap_zh.strip() and not cap_en.strip():
                        unresolved.append(
                            {
                                "kind": "original_image_caption_en",
                                "nodeId": node_id,
                                "src": str(attrs.get("src") or ""),
                                "reason": f"原稿图片「{cap_zh[:24]}」缺少英文图注（captionEn），先中后英模式下需补齐后方可送稿",
                            }
                        )
                    clean_en_parts.append(f"![{cap_en}]({orig_img_src})")
                    render_blocks.append(
                        RenderBlock(
                            kind="image",
                            node_id=f"{node_id}:en",
                            section_target="en",
                            lang_hint="en",
                            image_language="en",
                            image_src=orig_img_src,
                            image_alt=cap_en,
                            caption_zh="",
                            caption_en=cap_en,
                        )
                    )
                elif not binding_stale and en_policy == "en_steps" and en_steps:
                    has_bilingual = True
                    steps_md = f"**{cap_en}**\n\n{en_steps}" if cap_en.strip() else en_steps
                    clean_en_parts.append(steps_md)
                    render_blocks.append(
                        RenderBlock(
                            kind="en_steps",
                            node_id=f"{node_id}:en",
                            section_target="en",
                            lang_hint="en",
                            caption_en=cap_en,
                            en_steps_text=en_steps,
                        )
                    )
                else:
                    if binding_stale:
                        en_reason = f"原稿图片「{cap_zh or node_id}」已更换源图，英文版处置已失效，请重新配置"
                    elif zh_ui_neutral_invalid:
                        en_reason = f"原稿截图「{cap_zh or node_id}」已标记为含中文界面，禁止中立图复用，请上传英文截图或填写英文步骤"
                    elif en_same_bytes:
                        en_reason = f"原稿截图「{cap_zh or node_id}」的英文截图与中文原图字节完全一致，请上传独立英文截图或改用英文步骤"
                    else:
                        en_reason = f"原稿截图「{cap_zh or attrs.get('src') or node_id}」尚未配置英文版处理（请上传英文截图、填写英文步骤，或确认无字中立图复用）"
                    unresolved.append(
                        {
                            "kind": "original_image_en",
                            "code": "ORIGINAL_IMAGE_EN_REQUIRED",
                            "nodeId": node_id,
                            "src": str(attrs.get("src") or ""),
                            "enPolicy": en_policy,
                            "reason": en_reason,
                        }
                    )
                    if mode == "preview":
                        render_blocks.append(
                            RenderBlock(
                                kind="placeholder",
                                node_id=f"{node_id}:en",
                                section_target="en",
                                lang_hint="en",
                                image_language="en",
                                summary=en_reason,
                                status_label="待配置英文原图",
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

            if is_split:
                for c in group_cards:
                    c_vars = variants_map.get(c["id"]) or {}
                    zh_v = c_vars.get("zh")
                    zh_asset = assets.get(zh_v["asset_id"]) if (zh_v and zh_v.get("asset_id")) else None
                    zh_fname = _slug_filename(c, zh_asset, image_language="zh") if zh_asset else f"fig-{str(c['id']).replace('card_', '')[:6]}-zh.png"
                    work_parts.append(_make_hit_image_fence(c, group["source_pair_ids"], f"images/{zh_fname}"))

                for lang in ("zh", "en"):
                    for c in group_cards:
                        c_vars = variants_map.get(c["id"]) or {}
                        v = c_vars.get(lang)
                        v_state = str(v["state"]) if v else "pending"
                        v_asset = assets.get(v["asset_id"]) if (v and v.get("asset_id")) else None
                        card_spv = int(c.get("shared_plan_version") or 1)
                        v_spv = int(v.get("shared_plan_version") or 1) if v else 0
                        asset_spv = int(v_asset.get("shared_plan_version") or 1) if v_asset else 0
                        is_shared_stale = bool(
                            v and v_state == "adopted" and v_asset and (v_spv < card_spv or asset_spv < card_spv)
                        )
                        # 若该卡存在非空 fact_manifest（M2 蓝图），复验其结构与 sourceHash 是否仍有效
                        manifest_stale = False
                        fm_dict = c.get("fact_manifest")
                        if isinstance(fm_dict, dict) and fm_dict:
                            try:
                                locked_refs, refs_with_hash = resolve_locked_refs(c.get("ref_ids"), card_id=c["id"])
                                pairs = extract_source_pairs_projection(group.get("source_pair_ids") or [], group.get("source_nodes") or [])
                                exp_sh = compute_card_source_hash(
                                    card_id=c["id"],
                                    group_id=group_id,
                                    pairs=pairs,
                                    after_zh=str(group.get("after_zh") or ""),
                                    after_en=str(group.get("after_en") or ""),
                                    card_type=str(c.get("card_type") or ""),
                                    visual_mode=c.get("visual_mode") if c.get("visual_mode") in {"inline", "standalone"} else None,
                                    goal=str(c.get("summary") or "").strip(),
                                    locks={"ratio": str(c.get("ratio") or ""), "refIds": locked_refs, "copyItems": c.get("copy_items") or []},
                                    refs=refs_with_hash,
                                )
                                fm_ok, _, _ = is_valid_stored_fact_manifest(fm_dict, expected_source_hash=exp_sh)
                                manifest_stale = not fm_ok
                            except SplitValidationError:
                                manifest_stale = True
                        effective_v_state = "stale" if (is_shared_stale or manifest_stale) else v_state
                        v_adopted = bool(v and effective_v_state == "adopted" and v_asset)

                        if not v_adopted:
                            v_for_meta = ({**v, "state": effective_v_state} if v else None)
                            meta = _card_unresolved_meta(
                                c,
                                latest_generations,
                                is_cover=False,
                                image_language=lang,
                                variant=v_for_meta,
                            )
                            unresolved.append(
                                {
                                    "kind": "card",
                                    "cardId": c["id"],
                                    "groupId": group_id,
                                    "cardNumber": c["card_number"],
                                    "state": effective_v_state,
                                    **meta,
                                }
                            )

                        if v_adopted and v_asset:
                            fname = _slug_filename(c, v_asset, image_language=lang)
                            img_src = resolve_image_src(f"{c['id']}:{lang}", v_asset, fname)
                            if lang == "en":
                                has_bilingual = True
                            md_img = f"![]({img_src})"
                            clean_parts.append(md_img)
                            work_parts.append(md_img)
                            if lang == "zh":
                                clean_zh_parts.append(md_img)
                            else:
                                clean_en_parts.append(md_img)
                            render_blocks.append(
                                RenderBlock(
                                    kind="image",
                                    node_id=f"{c['id']}:{lang}",
                                    card_id=c["id"],
                                    card_number=c["card_number"],
                                    group_id=group_id,
                                    section_target=lang,
                                    lang_hint=lang,
                                    image_language=lang,
                                    image_src=img_src,
                                    image_alt="",
                                    caption_zh="",
                                    caption_en="",
                                )
                            )
                        elif mode == "preview":
                            gen = _lookup_latest_gen(latest_generations, c["id"], lang)
                            gen_asset = gen.get("asset") if isinstance(gen, dict) else None
                            lang_tag = "中文版" if lang == "zh" else "英文版"
                            if lang == "en":
                                has_bilingual = True
                            if (
                                isinstance(gen, dict)
                                and gen.get("isPendingAdopt")
                                and isinstance(gen_asset, dict)
                                and gen_asset.get("url")
                            ):
                                render_blocks.append(
                                    RenderBlock(
                                        kind="image",
                                        node_id=f"{c['id']}:{lang}",
                                        card_id=c["id"],
                                        card_number=c["card_number"],
                                        group_id=group_id,
                                        section_target=lang,
                                        lang_hint=lang,
                                        image_language=lang,
                                        image_src=str(gen_asset["url"]),
                                        image_alt="",
                                        caption_zh="",
                                        caption_en="",
                                        status_label=f"{lang_tag} AI 成图待核对（点击定位并采用）",
                                        pending_adopt=True,
                                    )
                                )
                            else:
                                gen_st = str(gen.get("status") or "") if isinstance(gen, dict) else ""
                                is_gen_active = gen_st in {"queued", "running"}
                                if is_gen_active:
                                    status_txt = f"{lang_tag} · AI 生图中…"
                                elif gen_st == "failed":
                                    status_txt = f"{lang_tag} · AI 生图失败（点击重试）"
                                elif effective_v_state == "failed":
                                    status_txt = f"{lang_tag} · 提示词失败"
                                elif effective_v_state == "stale":
                                    status_txt = f"{lang_tag} · 设计已改，待核对"
                                else:
                                    status_txt = f"{lang_tag} · 待配图"
                                render_blocks.append(
                                    RenderBlock(
                                        kind="placeholder",
                                        node_id=f"{c['id']}:{lang}",
                                        card_id=c["id"],
                                        card_number=c["card_number"],
                                        group_id=group_id,
                                        section_target=lang,
                                        lang_hint=lang,
                                        image_language=lang,
                                        ratio=(v.get("ratio") if v else None) or c.get("ratio") or ("1024/2320" if c.get("card_type") == "comic" else "2/3"),
                                        summary=c.get("summary") or c.get("name") or "",
                                        status_label=status_txt,
                                        generating=is_gen_active,
                                    )
                                )

                after_zh = (group.get("after_zh") or "").strip()
                after_en = (group.get("after_en") or "").strip()
                if after_zh:
                    clean_parts.append(after_zh)
                    work_parts.append(after_zh)
                    clean_zh_parts.append(after_zh)
                    plain_chunks.append(after_zh)
                    render_blocks.append(
                        RenderBlock(
                            kind="paragraph",
                            node_id=f"{group_id}:after_zh",
                            role="zh" if after_en else "none",
                            section_target="zh",
                            lang_hint="zh",
                            inline_nodes=[{"type": "text", "text": after_zh}],
                        )
                    )
                    role_map.append({"nodeId": f"{group_id}:after_zh", "role": "zh" if after_en else "none"})
                    if not after_en:
                        unresolved.append(
                            {
                                "kind": "english_translation_missing",
                                "nodeId": f"{group_id}:after",
                                "nodeType": "after",
                                "reason": f"图后说明「{after_zh[:24]}」缺少英文译文，先中后英模式下需补齐后方可送稿",
                            }
                        )
                if after_en:
                    has_bilingual = True
                    clean_parts.append(after_en)
                    work_parts.append(after_en)
                    clean_en_parts.append(after_en)
                    plain_chunks.append(after_en)
                    render_blocks.append(
                        RenderBlock(
                            kind="paragraph",
                            node_id=f"{group_id}:after_en",
                            role="en",
                            section_target="en",
                            lang_hint="en",
                            inline_nodes=[{"type": "text", "text": after_en}],
                        )
                    )
                    role_map.append({"nodeId": f"{group_id}:after_en", "role": "en"})
                continue

            all_adopted = True
            for c in group_cards:
                c_asset = assets.get(c["asset_id"]) if c.get("asset_id") else None
                if c["state"] != "adopted" or not c_asset:
                    all_adopted = False
                    meta = _card_unresolved_meta(c, latest_generations, is_cover=False, image_language="bilingual")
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
                        gen = _lookup_latest_gen(latest_generations, c["id"], "bilingual") if mode == "preview" else None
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
            clean_zh_parts.append("---")
            clean_en_parts.append("---")
            render_blocks.append(RenderBlock(kind="hr"))
            continue

        raise SerializationError(str(attrs.get("id") or ntype), f"遇到无法序列化的节点类型：{ntype}")

    # 生成 prompts.md（符合 AGENTS.md 约定）；zh_then_en 下同步生成独立 prompts-zh.md / prompts-en.md
    prompt_lines = [f"# {title_zh} · 配图提示词清单", ""]
    prompt_zh_lines = [f"# {title_zh} · 中文配图提示词清单", ""]
    prompt_en_lines = [f"# {title_en or title_zh} · English Illustration Prompts", ""]
    ordered_cards = sorted(cards.values(), key=lambda c: (0 if c.get("is_cover") else 1, c.get("card_number", 0)))
    for c in ordered_cards:
        # 已恢复卡片跳过
        if not c.get("is_cover") and c.get("group_id"):
            grp = groups.get(c["group_id"])
            if not grp or grp.get("restored"):
                continue
        label = "封面" if c.get("is_cover") else f"图 {int(c['card_number']):02d}"
        refs_text = "、".join(
            f"{IP_ASSET_WHITELIST[r]['label']} (`media/ip/{IP_ASSET_WHITELIST[r]['filename']}`)"
            for r in (c.get("ref_ids") or [])
            if r in IP_ASSET_WHITELIST
        ) or "无（纯信息构图）"
        if is_split and not c.get("is_cover"):
            c_vars = variants_map.get(c["id"]) or {}
            for lang_code, lang_label in (("zh", "中文版"), ("en", "英文版")):
                v = c_vars.get(lang_code)
                v_asset = assets.get(v["asset_id"]) if (v and v.get("asset_id")) else None
                fname = (
                    f"images/{_slug_filename(c, v_asset, image_language=lang_code)}"
                    if v_asset
                    else f"images/fig-{str(c['id']).replace('card_', '')[:6]}-{lang_code}.png（待上传）"
                )
                entry_lines = [
                    f"## {label}（{lang_label}） · {c.get('name') or c.get('card_type')}",
                    "",
                    f"- **用途**：{c.get('summary') or '—'}",
                    f"- **图型 / 比例**：`{c.get('card_type')}` / `{(v.get('ratio') if v else None) or c.get('ratio')}`",
                    f"- **参考素材**：{refs_text}",
                    f"- **对应文件**：`{fname}`",
                    "",
                    "```text",
                    ((v.get("prompt") if v else "") or "").strip(),
                    "```",
                    "",
                ]
                prompt_lines.extend(entry_lines)
                if lang_code == "zh":
                    prompt_zh_lines.extend(entry_lines)
                else:
                    prompt_en_lines.extend(entry_lines)
            continue
        c_asset = assets.get(c["asset_id"]) if c.get("asset_id") else None
        fname = f"images/{_slug_filename(c, c_asset)}" if c_asset else f"images/fig-{str(c['id']).replace('card_', '')[:6]}.png（待上传）"
        cover_or_bi_lines = [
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
        prompt_lines.extend(cover_or_bi_lines)
        if is_split and c.get("is_cover"):
            prompt_zh_lines.extend(cover_or_bi_lines)
            prompt_en_lines.extend(cover_or_bi_lines)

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
        title_zh=title_zh,
        title_en=title_en,
        reading_layout=effective_layout,
        clean_markdown_zh="\n\n".join(clean_zh_parts) + "\n",
        clean_markdown_en="\n\n".join(clean_en_parts) + "\n",
        prompts_markdown_zh="\n".join(prompt_zh_lines),
        prompts_markdown_en="\n".join(prompt_en_lines),
    )


def build_export_zip(slug: str, serialized: SerializedArticle) -> bytes:
    """按 AGENTS.md 目录规范生成独立导出包 ZIP，不覆盖仓库原有草稿。"""
    safe_slug = re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-") or "article-export"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if serialized.reading_layout == "zh_then_en":
            zf.writestr(f"{safe_slug}/article-zh.md", serialized.clean_markdown_zh.encode("utf-8"))
            zf.writestr(f"{safe_slug}/article-en.md", serialized.clean_markdown_en.encode("utf-8"))
            zf.writestr(f"{safe_slug}/prompts-zh.md", serialized.prompts_markdown_zh.encode("utf-8"))
            zf.writestr(f"{safe_slug}/prompts-en.md", serialized.prompts_markdown_en.encode("utf-8"))
        else:
            zf.writestr(f"{safe_slug}/article.md", serialized.clean_markdown.encode("utf-8"))
            zf.writestr(f"{safe_slug}/prompts.md", serialized.prompts_markdown.encode("utf-8"))
        for rel_path, disk_path in serialized.bundle_images.items():
            if disk_path.is_file():
                zf.write(disk_path, arcname=f"{safe_slug}/{rel_path}")
    return buf.getvalue()
