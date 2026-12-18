"""无副作用的图文节奏程序检查模块（V3 §4.1）。

职责：
- 仅在内存中按文档顺序展开保留正文、已有内容图、候选图组卡片与有效双语图后说明；
- 绝不修改传入的候选计划对象或污染其 warnings；
- 区分需要触发条件复审的节奏异常（TEXT_RUN / IMAGE_RUN / LOW_RATIO）与只读编辑提示（IMAGE_PAIR / BELOW_MIN_EXPLAINED）；
- 提供拆卡后按真实活跃图组重新复查的 live 检查函数（不调用全文模型）。
"""

from __future__ import annotations

import re
from typing import Any

from .validators import DEFAULT_RATIO_WARN_THRESHOLD, compute_plan_budget

# 首版试行阈值常量（集中定义，便于真稿调优）
TEXT_RUN_MIN_PARAGRAPHS = 4
TEXT_RUN_MIN_CJK = 160
IMAGE_RUN_MIN_CARDS = 3
IMAGE_PAIR_MIN_CARDS = 2
LOW_RATIO_THRESHOLD = DEFAULT_RATIO_WARN_THRESHOLD

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _count_cjk(text: str) -> int:
    return len(_CJK_RE.findall(text or ""))


def _extract_inline_plain(nodes: Any) -> str:
    if not isinstance(nodes, list):
        return ""
    parts: list[str] = []
    for n in nodes:
        if isinstance(n, dict):
            if isinstance(n.get("text"), str):
                parts.append(n["text"])
            elif isinstance(n.get("content"), list):
                parts.append(_extract_inline_plain(n["content"]))
    return "".join(parts)


def _node_zh_cjk(node: dict[str, Any]) -> int:
    for child in node.get("content") or []:
        if isinstance(child, dict) and child.get("type") == "zhParagraph":
            return _count_cjk(_extract_inline_plain(child.get("content")))
    return 0


def _group_has_effective_after(grp: dict[str, Any]) -> bool:
    after = grp.get("after") or []
    return len(after) >= 2 and bool(str(after[0] or "").strip()) and bool(str(after[1] or "").strip())


def _build_text_run_issue(
    run_ids: list[str],
    run_cjk: int,
    *,
    is_opening: bool,
    is_closing: bool,
) -> dict[str, Any]:
    position = "opening" if is_opening else ("closing" if is_closing else "middle")
    pos_label = "开篇" if is_opening else ("文末" if is_closing else "中段")
    return {
        "code": "TEXT_RUN",
        "triggerReview": True,
        "anchorId": run_ids[0],
        "groupId": None,
        "spanIds": list(run_ids),
        "groupIndices": [],
        "position": position,
        "paragraphCount": len(run_ids),
        "cjk": run_cjk,
        "message": f"{pos_label}存在连续 {len(run_ids)} 段纯文字（约 {run_cjk} 字），可检查是否适合提炼配图或微调选段。",
    }


def _build_image_run_issue(
    *,
    card_count: int,
    first_anchor: str,
    span_ids: list[str],
    group_indices: list[int],
    first_group_id: str | None = None,
) -> dict[str, Any]:
    is_severe = card_count >= IMAGE_RUN_MIN_CARDS
    if is_severe:
        return {
            "code": "IMAGE_RUN",
            "triggerReview": True,
            "anchorId": first_anchor,
            "groupId": first_group_id,
            "spanIds": list(span_ids),
            "groupIndices": list(group_indices),
            "position": "middle",
            "cardCount": card_count,
            "message": f"存在连续 {card_count} 张规划配图卡且中间缺少正文过渡，建议缩小替换范围或保留承接正文。",
        }
    return {
        "code": "IMAGE_PAIR",
        "triggerReview": False,
        "anchorId": first_anchor,
        "groupId": first_group_id,
        "spanIds": list(span_ids),
        "groupIndices": list(group_indices),
        "position": "middle",
        "cardCount": card_count,
        "message": "相邻两组配图之间缺少正文过渡（直接相连或仅隔标题），可检查是否需要保留过渡正文。",
    }


def inspect_pacing(
    structure: list[dict[str, Any]],
    paragraphs: list[dict[str, Any]],
    validated_plan: dict[str, Any],
    *,
    group_id_by_first_sid: dict[str, str] | None = None,
) -> dict[str, Any]:
    """扫描已通过结构校验的候选规划，产出节奏信号与是否触发条件复审的判断。

    严格无副作用：不修改 structure、paragraphs 或 validated_plan。
    """
    groups: list[dict[str, Any]] = list(validated_plan.get("groups") or [])
    para_map: dict[str, dict[str, Any]] = {
        str(p["id"]): p for p in paragraphs if isinstance(p, dict) and p.get("id")
    }
    group_id_lookup = group_id_by_first_sid or {}

    sid_to_group_idx: dict[str, int] = {}
    used_sids: set[str] = set()
    for g_idx, grp in enumerate(groups):
        for sid in grp.get("sourceIds") or []:
            sid_s = str(sid)
            sid_to_group_idx[sid_s] = g_idx
            used_sids.add(sid_s)

    total_cjk = sum(max(0, int(p.get("cjk", 0))) for p in para_map.values())
    converted_cjk = sum(max(0, int(para_map[sid].get("cjk", 0))) for sid in used_sids if sid in para_map)
    converted_ratio = round(converted_cjk / total_cjk, 4) if total_cjk > 0 else 0.0
    total_body_cards = sum(len(grp.get("cards") or []) for grp in groups)
    budget = compute_plan_budget(total_cjk)
    min_cards = int(budget["minBodyCards"])
    ratio_reason = str(validated_plan.get("ratioReason") or "").strip()

    # 单次按文档顺序扫描：构造连续文本段与连续规划图段
    # 跳过标题与分隔线，绝不让它们切断连续文字或连续图段
    issues: list[dict[str, Any]] = []
    seen_groups: set[int] = set()
    visual_seen_so_far = False

    cur_text_ids: list[str] = []
    cur_text_cjk = 0
    cur_text_opening = True

    cur_img_cards = 0
    cur_img_anchor = ""
    cur_img_group_id: str | None = None
    cur_img_span_ids: list[str] = []
    cur_img_group_indices: list[int] = []
    cur_img_groups_distinct: set[int] = set()

    def flush_text_run(*, is_closing: bool = False) -> None:
        nonlocal cur_text_ids, cur_text_cjk, cur_text_opening
        if len(cur_text_ids) >= TEXT_RUN_MIN_PARAGRAPHS and cur_text_cjk >= TEXT_RUN_MIN_CJK:
            issues.append(
                _build_text_run_issue(
                    cur_text_ids,
                    cur_text_cjk,
                    is_opening=cur_text_opening and not is_closing,
                    is_closing=is_closing and visual_seen_so_far,
                )
            )
        cur_text_ids = []
        cur_text_cjk = 0
        cur_text_opening = False

    def flush_image_run() -> None:
        nonlocal cur_img_cards, cur_img_anchor, cur_img_group_id, cur_img_span_ids, cur_img_group_indices, cur_img_groups_distinct
        if cur_img_cards >= IMAGE_RUN_MIN_CARDS:
            issues.append(
                _build_image_run_issue(
                    card_count=cur_img_cards,
                    first_anchor=cur_img_anchor,
                    span_ids=cur_img_span_ids,
                    group_indices=cur_img_group_indices,
                    first_group_id=cur_img_group_id,
                )
            )
        elif cur_img_cards >= IMAGE_PAIR_MIN_CARDS and len(cur_img_groups_distinct) >= 2:
            issues.append(
                _build_image_run_issue(
                    card_count=cur_img_cards,
                    first_anchor=cur_img_anchor,
                    span_ids=cur_img_span_ids,
                    group_indices=cur_img_group_indices,
                    first_group_id=cur_img_group_id,
                )
            )
        cur_img_cards = 0
        cur_img_anchor = ""
        cur_img_group_id = None
        cur_img_span_ids = []
        cur_img_group_indices = []
        cur_img_groups_distinct = set()

    for node in structure:
        nid = str(node.get("id") or "")
        kind = str(node.get("kind") or "")

        # 标题、分隔线和装饰性边界：跳过计数但不切断连续区间
        if kind in {"bilingualHeading", "horizontalRule"}:
            continue

        # 已被规划替换为图组的正文段
        if nid in sid_to_group_idx:
            g_idx = sid_to_group_idx[nid]
            if g_idx in seen_groups:
                continue
            seen_groups.add(g_idx)

            flush_text_run(is_closing=False)
            visual_seen_so_far = True

            grp = groups[g_idx]
            grp_cards = list(grp.get("cards") or [])
            grp_sids = [str(s) for s in (grp.get("sourceIds") or [])]
            if not cur_img_anchor and grp_sids:
                cur_img_anchor = grp_sids[0]
                cur_img_group_id = group_id_lookup.get(grp_sids[0])
            cur_img_cards += len(grp_cards)
            cur_img_span_ids.extend(grp_sids)
            cur_img_group_indices.append(g_idx)
            cur_img_groups_distinct.add(g_idx)

            # 有效双语 after 可中断连续规划卡
            if _group_has_effective_after(grp):
                flush_image_run()
            continue

        # 已有内容图（原稿图或已有活跃图组槽位）：中断连续纯文字与连续规划卡
        if kind in {"originalImage", "figureGroupSlot"}:
            flush_text_run(is_closing=False)
            flush_image_run()
            visual_seen_so_far = True
            continue

        # 可编辑双语正文（保留未替换）
        if nid in para_map:
            flush_image_run()
            if not cur_text_ids:
                cur_text_opening = not visual_seen_so_far
            cur_text_ids.append(nid)
            cur_text_cjk += max(0, int(para_map[nid].get("cjk", 0)))
            continue

        # 代码块、表格、师徒保护块：不计入 TEXT_RUN 候选，保留正文过渡效果并中断连续卡
        flush_image_run()
        if kind in {"protectedCodeBlock", "protectedTable"}:
            flush_text_run(is_closing=False)

    flush_text_run(is_closing=True)
    flush_image_run()

    # 低占比与少图说明检查
    remaining_convertible = [pid for pid in para_map if pid not in used_sids]
    if total_cjk > 0 and total_body_cards < min_cards and ratio_reason:
        issues.append(
            {
                "code": "BELOW_MIN_EXPLAINED",
                "triggerReview": False,
                "anchorId": "",
                "groupId": None,
                "spanIds": [],
                "groupIndices": [],
                "position": "global",
                "message": f"正文配图 {total_body_cards} 张（低于 {total_cjk} 字分档下限 {min_cards} 张），说明：{ratio_reason}",
            }
        )

    if total_cjk > 0 and converted_ratio < LOW_RATIO_THRESHOLD:
        should_trigger_low = (not ratio_reason) and bool(remaining_convertible)
        if should_trigger_low:
            issues.append(
                {
                    "code": "LOW_RATIO",
                    "triggerReview": True,
                    "anchorId": remaining_convertible[0],
                    "groupId": None,
                    "spanIds": list(remaining_convertible),
                    "groupIndices": [],
                    "position": "global",
                    "convertedRatio": converted_ratio,
                    "message": f"正文替换占比为 {converted_ratio:.0%}（低于 {LOW_RATIO_THRESHOLD:.0%} 编辑参考线）且未说明少选原因，建议复查是否漏选适合图解的段落。",
                }
            )

    trigger_issues = [it for it in issues if it.get("triggerReview")]
    return {
        "issues": issues,
        "triggerIssues": trigger_issues,
        "needsReview": bool(trigger_issues),
        "totalCjk": total_cjk,
        "convertedCjk": converted_cjk,
        "convertedRatio": converted_ratio,
        "totalBodyCards": total_body_cards,
        "minBodyCards": min_cards,
        "groupCount": len(groups),
    }


def inspect_live_pacing(
    doc_content: list[dict[str, Any]],
    groups_by_id: dict[str, dict[str, Any]],
    cards_by_id: dict[str, dict[str, Any]],
    *,
    ratio_reason: str = "",
) -> dict[str, Any]:
    """按真实落盘文档顺序与拆卡后的活跃图组（card_ids）重新检查节奏，不再调用全文模型。"""
    issues: list[dict[str, Any]] = []
    visual_seen_so_far = False

    cur_text_ids: list[str] = []
    cur_text_cjk = 0
    cur_text_opening = True

    cur_img_cards = 0
    cur_img_anchor = ""
    cur_img_group_id: str | None = None
    cur_img_group_ids: list[str] = []

    retained_cjk = 0
    converted_cjk = 0
    active_group_count = 0
    final_body_cards = 0

    def flush_text_run(*, is_closing: bool = False) -> None:
        nonlocal cur_text_ids, cur_text_cjk, cur_text_opening
        if len(cur_text_ids) >= TEXT_RUN_MIN_PARAGRAPHS and cur_text_cjk >= TEXT_RUN_MIN_CJK:
            issues.append(
                _build_text_run_issue(
                    cur_text_ids,
                    cur_text_cjk,
                    is_opening=cur_text_opening and not is_closing,
                    is_closing=is_closing and visual_seen_so_far,
                )
            )
        cur_text_ids = []
        cur_text_cjk = 0
        cur_text_opening = False

    def flush_image_run() -> None:
        nonlocal cur_img_cards, cur_img_anchor, cur_img_group_id, cur_img_group_ids
        if cur_img_cards >= IMAGE_RUN_MIN_CARDS:
            issues.append(
                _build_image_run_issue(
                    card_count=cur_img_cards,
                    first_anchor=cur_img_anchor,
                    span_ids=[],
                    group_indices=[],
                    first_group_id=cur_img_group_id,
                )
            )
        elif cur_img_cards >= IMAGE_PAIR_MIN_CARDS and len(set(cur_img_group_ids)) >= 2:
            issues.append(
                _build_image_run_issue(
                    card_count=cur_img_cards,
                    first_anchor=cur_img_anchor,
                    span_ids=[],
                    group_indices=[],
                    first_group_id=cur_img_group_id,
                )
            )
        cur_img_cards = 0
        cur_img_anchor = ""
        cur_img_group_id = None
        cur_img_group_ids = []

    for idx, node in enumerate(doc_content):
        ntype = str(node.get("type") or "")
        attrs = node.get("attrs") or {}

        if ntype in {"bilingualHeading", "horizontalRule"}:
            continue

        if ntype == "figureGroupSlot":
            gid = str(attrs.get("groupId") or "")
            grp = groups_by_id.get(gid)
            if not grp or grp.get("restored"):
                continue
            flush_text_run(is_closing=False)
            visual_seen_so_far = True
            active_group_count += 1

            cids = [cid for cid in (grp.get("card_ids") or []) if cid in cards_by_id and not cards_by_id[cid].get("is_cover")]
            card_cnt = len(cids)
            final_body_cards += card_cnt
            for sn in grp.get("source_nodes") or []:
                if isinstance(sn, dict):
                    converted_cjk += _node_zh_cjk(sn)

            first_src = (grp.get("source_pair_ids") or [""])[0]
            if not cur_img_group_id:
                cur_img_group_id = gid
                cur_img_anchor = str(first_src or gid)
            cur_img_cards += card_cnt
            cur_img_group_ids.append(gid)

            if str(grp.get("after_zh") or "").strip() and str(grp.get("after_en") or "").strip():
                flush_image_run()
            continue

        if ntype == "originalImage":
            flush_text_run(is_closing=False)
            flush_image_run()
            visual_seen_so_far = True
            continue

        if ntype == "bilingualPair":
            tag = str(attrs.get("tag") or "p")
            flush_image_run()
            if tag in {"elder", "robot"}:
                continue
            pid = str(attrs.get("pairId") or attrs.get("id") or f"blk_{idx}")
            cjk = _node_zh_cjk(node)
            retained_cjk += cjk
            if not cur_text_ids:
                cur_text_opening = not visual_seen_so_far
            cur_text_ids.append(pid)
            cur_text_cjk += cjk
            continue

        flush_image_run()
        if ntype in {"protectedCodeBlock", "protectedTable"}:
            flush_text_run(is_closing=False)

    flush_text_run(is_closing=True)
    flush_image_run()

    total_cjk = retained_cjk + converted_cjk
    converted_ratio = round(converted_cjk / total_cjk, 4) if total_cjk > 0 else 0.0
    budget = compute_plan_budget(total_cjk)
    min_cards = int(budget["minBodyCards"])
    clean_reason = (ratio_reason or "").strip()

    if total_cjk > 0 and final_body_cards < min_cards and clean_reason:
        issues.append(
            {
                "code": "BELOW_MIN_EXPLAINED",
                "triggerReview": False,
                "anchorId": "",
                "groupId": None,
                "spanIds": [],
                "groupIndices": [],
                "position": "global",
                "message": f"正文配图 {final_body_cards} 张（低于 {total_cjk} 字分档下限 {min_cards} 张），说明：{clean_reason}",
            }
        )
    elif total_cjk > 0 and converted_ratio < LOW_RATIO_THRESHOLD and not clean_reason:
        issues.append(
            {
                "code": "LOW_RATIO",
                "triggerReview": False,
                "anchorId": "",
                "groupId": None,
                "spanIds": [],
                "groupIndices": [],
                "position": "global",
                "convertedRatio": converted_ratio,
                "message": f"当前正文替换占比约 {converted_ratio:.0%}（低于 {LOW_RATIO_THRESHOLD:.0%} 参考线），可按需检查是否需要补充配图。",
            }
        )

    # 输出前端只读展示用的精简结构
    public_issues = [
        {
            "code": it["code"],
            "anchorId": it.get("anchorId") or "",
            "groupId": it.get("groupId"),
            "position": it.get("position") or "middle",
            "message": it["message"],
        }
        for it in issues
    ]
    return {
        "issues": public_issues,
        "totalCjk": total_cjk,
        "convertedCjk": converted_cjk,
        "convertedRatio": converted_ratio,
        "groupCount": active_group_count,
        "finalBodyCards": final_body_cards,
    }
