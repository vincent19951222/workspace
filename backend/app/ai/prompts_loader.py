"""从 SQLite 覆盖层或 workbench/backend/prompts/ 与 media/ip/ 加载提示词与角色白名单规则。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ..config import IP_ASSET_WHITELIST, IP_ROOT
from ..prompt_service import PROMPTS_DIR, get_effective_prompt_text

if TYPE_CHECKING:
    from ..db import Database


def load_prompt_text(relative_path: str, *, db: Database | None = None) -> str:
    return get_effective_prompt_text(relative_path, db=db)


def load_card_rule(card_type: str, *, db: Database | None = None) -> str:
    safe_type = card_type if card_type in {"comic", "info", "compare", "flow", "checklist", "scene", "cover"} else "info"
    return load_prompt_text(f"card_rules/{safe_type}.txt", db=db)


def load_ip_rules_summary() -> str:
    """读取 media/ip/ip-style.md 的核心造型与身高规范摘要（不带历史生成示例长尾）。"""
    style_path = IP_ROOT / "ip-style.md"
    if not style_path.is_file():
        return (
            "老师傅：圆润大光头、粗白眉、两瓣白胡须与白长须、灰褐色交领长袍；"
            "小机器人：白色圆角头壳、圆耳、深色面屏蓝光眼睛、茶褐色交领短袍；"
            "同地面同景深站立时小机器人高度约为老师傅的 40%。"
        )
    text = style_path.read_text(encoding="utf-8")
    # 截断到「## 本轮生成提示词」之前，只保留规范正文
    marker = "## 本轮生成提示词"
    if marker in text:
        text = text.split(marker, 1)[0]
    return text.strip()


def available_ip_refs() -> list[dict[str, str]]:
    """仅返回磁盘实际存在且在白名单内的角色参考素材。"""
    refs: list[dict[str, str]] = []
    for ref_id, meta in IP_ASSET_WHITELIST.items():
        if (IP_ROOT / meta["filename"]).is_file():
            refs.append({"id": ref_id, "label": meta["label"], "filename": meta["filename"]})
    return refs


SPLIT_PROMPT_FILES: dict[str, str] = {
    "card_prompt_split": "card_prompt_split.txt",
    "card_revise_split": "card_revise_split.txt",
}


def load_split_prompt_instructions(prompt_key: str, *, db: Database | None = None) -> str:
    """独立加载分区提示词（仅允许 card_prompt_split / card_revise_split，严禁调用 compose_instructions 混入 system 或双语图型规则）。"""
    rel_file = SPLIT_PROMPT_FILES.get(prompt_key)
    if not rel_file:
        raise ValueError(f"不支持的分区提示词 key：{prompt_key}")
    return load_prompt_text(rel_file, db=db)


def compose_instructions(
    stage_file: str,
    *,
    card_type: str | None = None,
    db: Database | None = None,
) -> str:
    parts = [load_prompt_text("system.txt", db=db), load_prompt_text(stage_file, db=db)]
    if card_type:
        parts.append(f"【本卡图型规则（{card_type}）】\n{load_card_rule(card_type, db=db)}")
    return "\n\n".join(parts)
