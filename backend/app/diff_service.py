"""首次导入原稿（raw_inputs）与当前最新稿的段落级/词级对照服务。"""

from __future__ import annotations

import difflib
import json
from typing import Any

from .article_service import load_article_bundle
from .db import Database
from .serializer.document import inline_nodes_to_plain


def _node_plain_zh_en(node: dict[str, Any]) -> tuple[str, str]:
    ntype = node.get("type")
    children = node.get("content") or []
    if ntype == "bilingualHeading":
        zh = next((c for c in children if c.get("type") == "zhHeading"), None)
        en = next((c for c in children if c.get("type") == "enHeading"), None)
        return inline_nodes_to_plain(zh.get("content") if zh else []), inline_nodes_to_plain(en.get("content") if en else [])
    if ntype == "bilingualPair":
        zh = next((c for c in children if c.get("type") == "zhParagraph"), None)
        en = next((c for c in children if c.get("type") == "enParagraph"), None)
        return inline_nodes_to_plain(zh.get("content") if zh else []), inline_nodes_to_plain(en.get("content") if en else [])
    if ntype == "protectedCodeBlock":
        code_txt = "".join(str(c.get("text", "")) for c in children)
        return code_txt[:120], ""
    return "", ""


def _char_diff_ops(before: str, after: str) -> list[dict[str, str]]:
    if before == after:
        return [{"op": "equal", "text": after}] if after else []
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    ops: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            ops.append({"op": "equal", "text": after[j1:j2]})
        elif tag == "delete":
            ops.append({"op": "delete", "text": before[i1:i2]})
        elif tag == "insert":
            ops.append({"op": "insert", "text": after[j1:j2]})
        elif tag == "replace":
            if i2 > i1:
                ops.append({"op": "delete", "text": before[i1:i2]})
            if j2 > j1:
                ops.append({"op": "insert", "text": after[j1:j2]})
    return ops


def get_article_diff(db: Database, article_id: str) -> dict[str, Any]:
    """比对只读首次导入原稿（raw_inputs）与当前最新稿，供作者一键核对中文润色、新增英文与转图对应。"""
    conn = db.connect()
    try:
        bundle = load_article_bundle(conn, article_id)
        art = bundle["article"]
        raw_row = conn.execute("SELECT * FROM raw_inputs WHERE article_id = ?", (article_id,)).fetchone()
        raw_doc = json.loads(raw_row["document_json"]) if raw_row else art["document"]
        raw_nodes: list[dict[str, Any]] = raw_doc.get("content") or []
        cur_nodes: list[dict[str, Any]] = art["document"].get("content") or []

        def key_of(n: dict[str, Any]) -> str:
            a = n.get("attrs") or {}
            return str(a.get("pairId") or a.get("id") or "")

        def origin_of(n: dict[str, Any]) -> str:
            a = n.get("attrs") or {}
            return str(a.get("originPairId") or a.get("pairId") or a.get("id") or "")

        cur_by_origin: dict[str, list[dict[str, Any]]] = {}
        for n in cur_nodes:
            oid = origin_of(n)
            if oid:
                cur_by_origin.setdefault(oid, []).append(n)

        converted_map: dict[str, dict[str, Any]] = {}
        for g in bundle["groups"].values():
            if g.get("restored"):
                continue
            g_cards = []
            for cid in g.get("card_ids") or []:
                c = bundle["cards"].get(cid)
                if c:
                    g_cards.append(
                        {
                            "id": c["id"],
                            "cardNumber": c["card_number"],
                            "name": c["name"],
                            "summary": c["summary"],
                            "state": c["state"],
                        }
                    )
            info = {"groupId": g["id"], "cards": g_cards}
            for pid in g.get("source_pair_ids") or []:
                converted_map[str(pid)] = info
            for sn in g.get("source_nodes") or []:
                soid = origin_of(sn)
                if soid:
                    converted_map[soid] = info

        rows: list[dict[str, Any]] = []
        polished_count = 0
        translated_count = 0
        converted_paragraphs = 0
        seen_ids: set[str] = set()

        for rnode in raw_nodes:
            rtype = rnode.get("type")
            rid = key_of(rnode)
            if rid:
                seen_ids.add(rid)
            if rtype not in {"bilingualHeading", "bilingualPair", "protectedCodeBlock"}:
                continue
            before_zh, before_en = _node_plain_zh_en(rnode)
            kind = "heading" if rtype == "bilingualHeading" else ("code" if rtype == "protectedCodeBlock" else "paragraph")

            surviving = cur_by_origin.get(rid) or []
            for sn in surviving:
                sk = key_of(sn)
                if sk:
                    seen_ids.add(sk)

            if not surviving and rid in converted_map:
                converted_paragraphs += 1
                rows.append(
                    {
                        "id": rid,
                        "kind": kind,
                        "status": "converted",
                        "beforeZh": before_zh,
                        "beforeEn": before_en,
                        "afterZh": "",
                        "afterEn": "",
                        "zhDiffOps": [{"op": "equal", "text": before_zh}],
                        "convertedTo": converted_map[rid],
                    }
                )
                continue

            if not surviving:
                rows.append(
                    {
                        "id": rid,
                        "kind": kind,
                        "status": "removed",
                        "beforeZh": before_zh,
                        "beforeEn": before_en,
                        "afterZh": "",
                        "afterEn": "",
                        "zhDiffOps": [{"op": "delete", "text": before_zh}],
                        "convertedTo": None,
                    }
                )
                continue

            zh_parts = []
            en_parts = []
            for cn in surviving:
                cz, ce = _node_plain_zh_en(cn)
                if cz:
                    zh_parts.append(cz)
                if ce:
                    en_parts.append(ce)
            after_zh = "\n\n".join(zh_parts)
            after_en = "\n\n".join(en_parts)
            zh_changed = before_zh.strip() != after_zh.strip()
            en_added = bool(after_en.strip()) and (before_en.strip() != after_en.strip())
            if zh_changed:
                polished_count += 1
            if en_added:
                translated_count += 1

            row_status = "polished" if zh_changed else ("translated" if en_added else "unchanged")
            rows.append(
                {
                    "id": rid,
                    "kind": kind,
                    "status": row_status,
                    "beforeZh": before_zh,
                    "beforeEn": before_en,
                    "afterZh": after_zh,
                    "afterEn": after_en,
                    "zhDiffOps": _char_diff_ops(before_zh, after_zh),
                    "convertedTo": None,
                }
            )

        for cnode in cur_nodes:
            ctype = cnode.get("type")
            cid = key_of(cnode)
            if ctype in {"bilingualHeading", "bilingualPair"} and cid and cid not in seen_ids:
                after_zh, after_en = _node_plain_zh_en(cnode)
                rows.append(
                    {
                        "id": cid,
                        "kind": "heading" if ctype == "bilingualHeading" else "paragraph",
                        "status": "added",
                        "beforeZh": "",
                        "beforeEn": "",
                        "afterZh": after_zh,
                        "afterEn": after_en,
                        "zhDiffOps": [{"op": "insert", "text": after_zh}],
                        "convertedTo": None,
                    }
                )

        active_group_ids = {gid for gid, g in bundle["groups"].items() if not g.get("restored")}
        body_card_count = sum(
            1
            for c in bundle["cards"].values()
            if not c.get("is_cover") and (not c.get("group_id") or c.get("group_id") in active_group_ids)
        )
        raw_first_line = (
            raw_row["raw_text"].splitlines()[0].lstrip("# ").strip()
            if raw_row and raw_row["raw_text"]
            else art["title"]
        )

        return {
            "articleId": article_id,
            "revision": art["revision"],
            "stats": {
                "polishedCount": polished_count,
                "translatedCount": translated_count,
                "convertedParagraphs": converted_paragraphs,
                "bodyCardCount": body_card_count,
                "hasCover": bool(art.get("cover_card_id")),
            },
            "titleDiff": {
                "before": raw_first_line,
                "after": art["title"],
                "afterEn": art["title_en"],
                "changed": raw_first_line != art["title"],
            },
            "rows": rows,
        }
    finally:
        conn.close()
