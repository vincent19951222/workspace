"""中文文风检查适配层（复用 .agents/skills/limiantiao-writing/scripts/check_prose.py）。"""

from .checker import ProseCheckError, ProseReport, check_chinese_nodes, diff_prose_nodes

__all__ = ["ProseCheckError", "ProseReport", "check_chinese_nodes", "diff_prose_nodes"]
