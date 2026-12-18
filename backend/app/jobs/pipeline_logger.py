"""AI 排版流水线脱敏滚动文件日志。

仅记录允许的结构化字段（任务 ID、阶段、模型、调用次数、耗时、参数降级、校验失败字段、异常类型），
不记录正文内容、请求响应体、密钥或原始异常消息；任何日志写入失败均静默忽略，绝不阻断任务状态更新。
"""

from __future__ import annotations

import json
import logging
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from ..db import utc_now

LOG_FILENAME = "ai-pipeline.log"
MAX_LOG_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 5

ALLOWED_LOG_FIELDS: frozenset[str] = frozenset(
    {
        "job_id",
        "article_id",
        "stage",
        "unit_id",
        "schema",
        "profile_id",
        "model",
        "json_mode",
        "reasoning_effort",
        "call_count",
        "attempt",
        "duration_ms",
        "status",
        "fallback",
        "validation_field",
        "error_code",
        "error_type",
        "http_status",
        "total_cjk",
        "converted_ratio",
        "group_count",
        "planned_card_count",
        "final_card_count",
        "split_count",
        "review_result",
        "pacing_issue_count",
        "layout_revision",
    }
)


def _sanitize_value(val: Any) -> str | int | float | bool | None:
    if val is None or isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val
    text = str(val).replace("\r", " ").replace("\n", " ").strip()
    return text[:120]


class PipelineLogger:
    """按目录绑定的安全滚动日志记录器，单条日志仅含白名单字段。"""

    def __init__(self, logs_dir: Path) -> None:
        self.log_path = logs_dir / LOG_FILENAME
        self._lock = threading.Lock()
        self._handler: RotatingFileHandler | None = None

    def _ensure_handler(self) -> RotatingFileHandler:
        if self._handler is not None:
            return self._handler
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            filename=str(self.log_path),
            maxBytes=MAX_LOG_BYTES,
            backupCount=BACKUP_COUNT,
            encoding="utf-8",
            delay=True,
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        self._handler = handler
        return handler

    def log(self, event: str, **fields: Any) -> None:
        """写入一条白名单 JSONL 日志；任何写入异常均被捕获，绝不向外抛出。"""
        try:
            record_data: dict[str, Any] = {
                "ts": utc_now(),
                "event": _sanitize_value(event),
            }
            for key, value in fields.items():
                if key not in ALLOWED_LOG_FIELDS or value is None or value == "":
                    continue
                record_data[key] = _sanitize_value(value)
            line = json.dumps(record_data, ensure_ascii=False)
            with self._lock:
                handler = self._ensure_handler()
                log_record = logging.LogRecord(
                    name="hit_workbench.ai_pipeline",
                    level=logging.INFO,
                    pathname=__file__,
                    lineno=0,
                    msg=line,
                    args=(),
                    exc_info=None,
                )
                handler.emit(log_record)
        except Exception:
            # 日志写入失败不能阻断主流程或任务状态更新
            return

    def close(self) -> None:
        try:
            with self._lock:
                if self._handler is not None:
                    self._handler.close()
                    self._handler = None
        except Exception:
            return
