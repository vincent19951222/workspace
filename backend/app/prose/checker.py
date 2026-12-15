"""封装 .agents/skills/limiantiao-writing/scripts/check_prose.py：
- 仅提取中文标题、中文段落、中文图注与图中中文对白，保留行内反引号与段落边界
- 英文译文、英文标题、双语图注英文部分与受保护代码块不参与检查
- 保留原脚本的 HIT 业务术语白名单
- 严格区分退出码 0（通过/软提醒）、1（硬违规）、2（检查异常，禁止当作通过）
- 按来源节点区分原稿已有问题与 AI 新引入硬违规
"""

from __future__ import annotations

import collections
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..config import CHECK_PROSE_VENDOR_SCRIPT

CHECK_PROSE_SCRIPT = CHECK_PROSE_VENDOR_SCRIPT
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LINE_NUM_RE = re.compile(r"第\s*([0-9、,\s]+)\s*行")


class ProseCheckError(RuntimeError):
    """脚本异常退出（如返回码 2 或脚本缺失）时抛出，绝不当作检查通过。"""


@dataclass
class ProseIssue:
    node_id: str | None
    line: int | None
    message: str
    severity: str  # "hard" | "soft"


@dataclass
class ProseReport:
    skipped: bool
    exit_code: int
    hard_issues: list[ProseIssue] = field(default_factory=list)
    soft_issues: list[ProseIssue] = field(default_factory=list)
    raw_output: str = ""

    def hard_by_node(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = collections.defaultdict(list)
        for issue in self.hard_issues:
            grouped[issue.node_id or "_global"].append(issue.message)
        return dict(grouped)

    def soft_by_node(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = collections.defaultdict(list)
        for issue in self.soft_issues:
            grouped[issue.node_id or "_global"].append(issue.message)
        return dict(grouped)


def _extract_line_numbers(message: str) -> list[int]:
    nums: list[int] = []
    for m in _LINE_NUM_RE.finditer(message):
        for token in re.findall(r"\d+", m.group(1)):
            nums.append(int(token))
    return nums


def _normalize_signature(message: str) -> str:
    """去掉具体行号，用于跨修订比对是否为原稿已有违规。"""
    return re.sub(r"第\s*[0-9、,\s]+\s*行", "第N行", message).strip()


def check_chinese_nodes(nodes: list[tuple[str, str]]) -> ProseReport:
    """对 (node_id, chinese_markdown_text) 列表执行中文文风检查。"""
    if not CHECK_PROSE_SCRIPT.is_file():
        raise ProseCheckError(f"缺少文风检查脚本：{CHECK_PROSE_SCRIPT}")

    # 仅保留包含中文字符的节点；无中文时跳过
    zh_nodes = [(nid, text.strip()) for nid, text in nodes if text and _CJK_RE.search(text)]
    if not zh_nodes:
        return ProseReport(skipped=True, exit_code=0)

    lines: list[str] = []
    line_to_node: dict[int, str] = {}
    for idx, (nid, text) in enumerate(zh_nodes):
        if idx > 0:
            lines.append("")  # 空行保留段落边界
        for subline in text.replace("\r\n", "\n").split("\n"):
            lines.append(subline)
            line_to_node[len(lines)] = nid

    payload = "\n".join(lines) + "\n"
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as tf:
        tf.write(payload)
        tmp_path = Path(tf.name)

    try:
        proc = subprocess.run(
            [sys.executable, "-B", str(CHECK_PROSE_SCRIPT), str(tmp_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProseCheckError("中文文风检查脚本执行超时。") from exc
    finally:
        tmp_path.unlink(missing_ok=True)

    output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    if proc.returncode not in (0, 1):
        raise ProseCheckError(f"中文文风检查异常退出（code={proc.returncode}）：{output.strip()[:240]}")

    hard_issues: list[ProseIssue] = []
    soft_issues: list[ProseIssue] = []
    section = ""
    for raw_line in output.splitlines():
        s = raw_line.strip()
        if s.startswith("需要修改（硬性红线"):
            section = "hard"
            continue
        if s.startswith("需要人工判断"):
            section = "soft"
            continue
        if s.startswith("- ") and section in {"hard", "soft"}:
            msg = s[2:].strip()
            line_nums = _extract_line_numbers(msg)
            if line_nums:
                mapped_nodes = list(dict.fromkeys(line_to_node.get(ln) for ln in line_nums))
                for ln_idx, nid in enumerate(mapped_nodes):
                    issue = ProseIssue(
                        node_id=nid,
                        line=line_nums[ln_idx] if ln_idx < len(line_nums) else line_nums[0],
                        message=msg,
                        severity=section,
                    )
                    (hard_issues if section == "hard" else soft_issues).append(issue)
            else:
                issue = ProseIssue(node_id=None, line=None, message=msg, severity=section)
                (hard_issues if section == "hard" else soft_issues).append(issue)

    return ProseReport(
        skipped=False,
        exit_code=proc.returncode,
        hard_issues=hard_issues,
        soft_issues=soft_issues,
        raw_output=output,
    )


def diff_prose_nodes(
    before_nodes: list[tuple[str, str]],
    after_nodes: list[tuple[str, str]],
) -> dict[str, object]:
    """区分原稿已有问题 vs AI 新引入的硬性违规。"""
    before_report = check_chinese_nodes(before_nodes)
    after_report = check_chinese_nodes(after_nodes)

    before_sigs: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for issue in before_report.hard_issues:
        before_sigs[issue.node_id or "_global"][_normalize_signature(issue.message)] += 1

    ai_new_hard: dict[str, list[str]] = collections.defaultdict(list)
    preexisting_hard: dict[str, list[str]] = collections.defaultdict(list)

    for issue in after_report.hard_issues:
        nid = issue.node_id or "_global"
        base_nid = re.sub(r"__part\d+$", "", nid)
        sig = _normalize_signature(issue.message)
        if before_sigs[base_nid][sig] > 0:
            before_sigs[base_nid][sig] -= 1
            preexisting_hard[nid].append(issue.message)
        else:
            ai_new_hard[nid].append(issue.message)

    return {
        "beforeReport": before_report,
        "afterReport": after_report,
        "aiNewHard": dict(ai_new_hard),
        "preexistingHard": dict(preexisting_hard),
        "softWarnings": after_report.soft_by_node(),
    }
