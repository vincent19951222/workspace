"""OpenAI Responses API (/v1/responses) 兼容客户端。

特性：
- 系统指令与用户数据严格分离（instructions + JSON 序列化 input_text，避免提示注入）
- 优先使用 Responses API Structured Outputs（json_schema），兼容网关不支持时自动降级 json_object + 服务端强校验
- 显式检测截断（status == incomplete）、拒绝（refusal）、坏 JSON、限流（429）与超时
- 严禁在异常或日志中泄露 API Key
"""

from __future__ import annotations

import base64
import io
import json
import re
import time
from typing import Any, Callable

import httpx
from PIL import Image

from ..config import ImageModelConfig, Settings, TextModelProfile

AUTO_STAGE_REASONING_EFFORT: dict[str, str] = {
    "full_plan": "low",
    "plan_review": "none",
    "section_refine": "none",
    "prose_fix": "none",
    "card_prompt": "none",
    "card_revise": "none",
    "card_prompt_split": "none",
    "card_revise_split": "none",
    "translate_blocks": "none",
    "health_probe": "none",
}


class AIError(RuntimeError):
    code: str = "AI_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class AIAuthError(AIError):
    code = "AI_AUTH_ERROR"


class AITimeoutError(AIError):
    code = "AI_TIMEOUT"


class AIRateLimitError(AIError):
    code = "AI_RATE_LIMIT"


class AITruncatedError(AIError):
    code = "AI_TRUNCATED"


class AIRefusalError(AIError):
    code = "AI_REFUSAL"


class AIInvalidJsonError(AIError):
    code = "AI_INVALID_JSON"


def resolve_responses_url(base_url: str) -> str:
    cleaned = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
    if cleaned.endswith("/responses"):
        return cleaned
    return f"{cleaned}/responses"


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    m = re.match(r"^```(?:json)?\s*\n([\s\S]*?)\n```\s*$", text, re.I)
    return m.group(1).strip() if m else text


def extract_responses_text(body: dict[str, Any]) -> str:
    """从 OpenAI Responses API 响应中提取文本，检测截断与拒绝。"""
    status = str(body.get("status") or "completed")
    if status == "incomplete":
        reason = ((body.get("incomplete_details") or {}).get("reason")) or "max_output_tokens"
        raise AITruncatedError(f"模型输出被截断（{reason}），需要缩小批次或重试。")
    if status == "failed":
        err_msg = str(((body.get("error") or {}).get("message")) or "模型返回失败状态")
        raise AIError(f"模型调用失败：{err_msg}")

    if isinstance(body.get("output_text"), str) and body["output_text"].strip():
        return body["output_text"]

    chunks: list[str] = []
    for item in body.get("output") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "reasoning":
            continue
        for content in item.get("content") or []:
            if not isinstance(content, dict):
                continue
            ctype = content.get("type")
            if ctype == "refusal":
                raise AIRefusalError(str(content.get("refusal") or "模型拒绝处理该请求"))
            if ctype in {"output_text", "text"} and isinstance(content.get("text"), str):
                chunks.append(content["text"])
    combined = "".join(chunks).strip()
    if not combined:
        raise AIInvalidJsonError("模型返回为空，未包含有效文本内容。")
    return combined


def _decode_image_b64_to_safe_bytes(raw_b64: str) -> bytes:
    """解码 Base64 图片；若模型返回 WEBP 等非 JPG/PNG 格式，自动转为静态 PNG 以兼容微信资产管线。"""
    cleaned = raw_b64.strip()
    if cleaned.startswith("data:") and "," in cleaned:
        cleaned = cleaned.split(",", 1)[1].strip()
    try:
        data = base64.b64decode(cleaned, validate=False)
    except Exception as exc:
        raise AIError("模型返回的图片 Base64 数据损坏，无法解码。", code="AI_IMAGE_DECODE_ERROR") from exc
    if not data:
        raise AIError("模型返回了空图片数据。", code="AI_IMAGE_EMPTY")

    # JPG / PNG 原样直通；其他 Pillow 可解码格式（如 WEBP）转为 PNG
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":
        return data
    try:
        with Image.open(io.BytesIO(data)) as img:
            out = io.BytesIO()
            img.save(out, format="PNG")
            return out.getvalue()
    except Exception as exc:
        raise AIError("模型返回的二进制内容不是有效图片格式。", code="AI_IMAGE_DECODE_ERROR") from exc


def extract_generated_image(body: dict[str, Any]) -> tuple[bytes, str]:
    """从 Responses API 输出中提取 image_generation_call 的图片字节与 revised_prompt。"""
    status = str(body.get("status") or "completed")
    if status == "failed":
        err_msg = str(((body.get("error") or {}).get("message")) or "模型生图返回失败状态")
        raise AIError(f"AI 生图失败：{err_msg}", code="AI_IMAGE_FAILED")
    if status == "incomplete":
        reason = ((body.get("incomplete_details") or {}).get("reason")) or "incomplete"
        raise AITruncatedError(f"AI 生图未完成（{reason}），请重试或改为手动生图。")

    refusals: list[str] = []
    text_notes: list[str] = []
    for item in body.get("output") or []:
        if not isinstance(item, dict):
            continue
        itype = item.get("type")
        if itype == "image_generation_call":
            if item.get("status") == "failed":
                err_detail = item.get("error")
                msg = (
                    err_detail.get("message")
                    if isinstance(err_detail, dict)
                    else str(err_detail or "生图工具执行失败")
                )
                raise AIError(f"AI 生图工具失败：{msg}", code="AI_IMAGE_TOOL_FAILED")
            result = item.get("result")
            if isinstance(result, str) and result.strip():
                img_bytes = _decode_image_b64_to_safe_bytes(result)
                revised_prompt = str(item.get("revised_prompt") or "")
                return img_bytes, revised_prompt
        elif itype == "message":
            for content in item.get("content") or []:
                if not isinstance(content, dict):
                    continue
                if content.get("type") == "refusal" and content.get("refusal"):
                    refusals.append(str(content["refusal"]))
                elif content.get("type") in {"output_text", "text"} and content.get("text"):
                    text_notes.append(str(content["text"]))

    if refusals:
        raise AIRefusalError(f"模型拒绝生成该图片：{'；'.join(refusals)[:180]}")
    hint = f"（模型回复：{' '.join(text_notes)[:120]}）" if text_notes else ""
    raise AIError(
        f"模型未返回图片结果{hint}，请确认当前通道支持 image_generation 工具或改用手动生图。",
        code="AI_IMAGE_MISSING",
    )


class OpenAIResponsesClient:
    """支持依赖注入 transport/http_post 与多文本模型渠道 / 独立生图配置的 Responses API 客户端。"""

    def __init__(
        self,
        settings: Settings,
        *,
        profile: TextModelProfile | None = None,
        image_config: ImageModelConfig | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self.profile = profile or settings.default_text_profile()
        self.image_config = image_config or settings.effective_image_config()
        self.endpoint = resolve_responses_url(self.profile.base_url)
        self.image_endpoint = resolve_responses_url(self.image_config.base_url)
        self.transport = transport
        self._sleep = sleep_fn

    @property
    def is_configured(self) -> bool:
        return self.profile.configured

    @property
    def is_image_configured(self) -> bool:
        return self.image_config.configured

    def _redact(self, text: str) -> str:
        out = text
        for s in self.settings.secret_values:
            out = out.replace(s, "<redacted>")
        if self.profile.api_key and len(self.profile.api_key) >= 4:
            out = out.replace(self.profile.api_key, "<redacted>")
        if self.image_config.api_key and len(self.image_config.api_key) >= 4:
            out = out.replace(self.image_config.api_key, "<redacted>")
        return out

    def _resolve_reasoning_effort(self, schema_name: str, explicit_effort: str | None) -> str | None:
        if not self.profile.supports_reasoning_effort:
            return None
        raw = (explicit_effort or self.profile.reasoning_effort or "auto").strip().lower()
        if raw == "auto":
            return AUTO_STAGE_REASONING_EFFORT.get(schema_name, "none")
        if raw in {"none", "low", "high", "max"}:
            return raw
        return "none"

    def _adjust_budget_for_effort(
        self,
        *,
        base_max_tokens: int,
        effort: str | None,
        is_probe: bool = False,
    ) -> tuple[int, float]:
        base_timeout = self.profile.timeout_seconds
        if effort == "low":
            target_tokens = 2048 if is_probe else min(32768, max(base_max_tokens + 4096, 8192))
            return max(base_max_tokens, target_tokens), max(base_timeout, 120.0)
        if effort == "high":
            target_tokens = 4096 if is_probe else min(32768, max(base_max_tokens + 8192, 16384))
            return max(base_max_tokens, target_tokens), max(base_timeout, 180.0)
        if effort == "max":
            target_tokens = 4096 if is_probe else min(65536, max(base_max_tokens + 16384, 32768))
            return max(base_max_tokens, target_tokens), max(base_timeout, 240.0)
        return base_max_tokens, base_timeout

    def _post_once(
        self,
        body: dict[str, Any],
        timeout_s: float,
        *,
        endpoint: str | None = None,
        api_key: str | None = None,
        missing_msg: str | None = None,
    ) -> dict[str, Any]:
        target_endpoint = endpoint or self.endpoint
        target_api_key = api_key if api_key is not None else self.profile.api_key
        if not target_api_key:
            raise AIAuthError(missing_msg or f"服务端尚未配置 {self.profile.label} 的 API Key 或模型。")
        headers = {
            "Authorization": f"Bearer {target_api_key}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=timeout_s, transport=self.transport) as client:
                resp = client.post(target_endpoint, headers=headers, json=body)
        except httpx.TimeoutException as exc:
            raise AITimeoutError("AI 接口请求超时，请稍后重试该单元。") from exc
        except httpx.HTTPError as exc:
            raise AIError(self._redact(f"AI 网络连接失败：{type(exc).__name__}")) from exc

        if resp.status_code in {401, 403}:
            raise AIAuthError(f"AI 鉴权失败（HTTP {resp.status_code}），请核对服务端 API Key 与权限。")
        if resp.status_code == 429:
            raise AIRateLimitError("AI 服务触发限流（HTTP 429），请稍后重试。")
        if resp.status_code >= 500:
            raise AIError(f"AI 服务端临时错误（HTTP {resp.status_code}）", code="AI_UPSTREAM_5XX")
        if resp.status_code >= 400:
            err_preview = self._redact(resp.text[:240])
            raise AIError(f"AI 请求被拒绝（HTTP {resp.status_code}）：{err_preview}", code="AI_BAD_REQUEST")

        try:
            data = resp.json()
        except ValueError as exc:
            raise AIInvalidJsonError("AI 网关返回了非 JSON 响应。") from exc
        if not isinstance(data, dict):
            raise AIInvalidJsonError("AI 响应顶层不是 JSON 对象。")
        return data

    def call_json(
        self,
        *,
        instructions: str,
        payload: dict[str, Any],
        schema_name: str,
        json_schema: dict[str, Any] | None = None,
        max_output_tokens: int = 4096,
        max_retries: int = 2,
        reasoning_effort: str | None = None,
        retry_on_truncate: bool = False,
        max_http_calls: int | None = None,
        timeout_override: float | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """调用 Responses API 并解析严格 JSON 对象（支持多渠道与 DeepSeek 思考档位及兼容降级）。"""
        if not self.is_configured:
            raise AIAuthError(f"服务端尚未配置 {self.profile.label} 的 API Key 或模型。")
        user_json = json.dumps(payload, ensure_ascii=False)

        use_schema = self.profile.json_mode != "json_object" and json_schema is not None
        eff_effort = self._resolve_reasoning_effort(schema_name, reasoning_effort)
        effort_fallback_used = False
        dropped_reasoning_on_truncate = False
        current_max_tokens = max_output_tokens
        token_cap_8k = False
        truncate_retries = 0
        transient_retries = 0
        json_retries = 0
        is_probe = schema_name == "health_probe"
        http_calls = 0
        call_limit = int(max_http_calls) if (max_http_calls is not None and int(max_http_calls) >= 1) else None
        started = time.perf_counter()

        def can_retry_http() -> bool:
            return call_limit is None or http_calls < call_limit

        def emit(ev: str, **extra: Any) -> None:
            if on_event is None:
                return
            try:
                on_event(ev, extra)
            except Exception:
                return

        while True:
            text_format: dict[str, Any]
            if use_schema and json_schema is not None:
                text_format = {
                    "type": "json_schema",
                    "name": schema_name,
                    "strict": True,
                    "schema": json_schema,
                }
            else:
                text_format = {"type": "json_object"}

            req_max_tokens, req_timeout = self._adjust_budget_for_effort(
                base_max_tokens=current_max_tokens,
                effort=eff_effort,
                is_probe=is_probe,
            )
            if timeout_override is not None:
                req_timeout = max(0.5, float(timeout_override))
            if token_cap_8k:
                req_max_tokens = min(req_max_tokens, 8192)

            req_body: dict[str, Any] = {
                "model": self.profile.model,
                "instructions": instructions,
                "input": [
                    {
                        "role": "user",
                        "content": [{"type": "input_text", "text": user_json}],
                    }
                ],
                "text": {"format": text_format},
                "max_output_tokens": req_max_tokens,
            }
            if eff_effort:
                req_body["reasoning"] = {"effort": eff_effort}

            http_calls += 1
            try:
                raw_resp = self._post_once(req_body, timeout_s=req_timeout)
                text = extract_responses_text(raw_resp)
                cleaned = _strip_json_fences(text)
                parsed = json.loads(cleaned)
                if not isinstance(parsed, dict):
                    raise AIInvalidJsonError("模型返回的 JSON 顶层必须是对象。")
                emit(
                    "ai_call_done",
                    schema=schema_name,
                    profile_id=self.profile.id,
                    model=self.profile.model,
                    json_mode="json_schema" if use_schema else "json_object",
                    reasoning_effort=eff_effort or "none",
                    call_count=http_calls,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    status="ok",
                )
                return parsed
            except AIError as exc:
                # 若设置了单次/有界 HTTP 请求次数上限（如条件复审），所有兼容降级与重试均不得突破该上限
                if not can_retry_http():
                    emit(
                        "ai_call_failed",
                        schema=schema_name,
                        profile_id=self.profile.id,
                        model=self.profile.model,
                        json_mode="json_schema" if use_schema else "json_object",
                        reasoning_effort=eff_effort or "none",
                        call_count=http_calls,
                        duration_ms=int((time.perf_counter() - started) * 1000),
                        status="failed",
                        error_code=exc.code,
                        error_type=type(exc).__name__,
                    )
                    raise
                # 兼容不完全支持 json_schema 的网关：仅在首次 400 且启用 schema 时降级 json_object
                if exc.code == "AI_BAD_REQUEST" and use_schema:
                    use_schema = False
                    emit(
                        "ai_param_fallback",
                        schema=schema_name,
                        profile_id=self.profile.id,
                        model=self.profile.model,
                        fallback="json_schema->json_object",
                        attempt=http_calls,
                    )
                    continue
                # 若截断后降级 effort="none" 被网关拒绝，则省略 reasoning 参数
                if exc.code == "AI_BAD_REQUEST" and dropped_reasoning_on_truncate and eff_effort == "none":
                    eff_effort = None
                    emit(
                        "ai_param_fallback",
                        schema=schema_name,
                        profile_id=self.profile.id,
                        model=self.profile.model,
                        fallback="effort:none->omit",
                        attempt=http_calls,
                    )
                    continue
                # 兼容不接受 reasoning.effort="none" 的网关：自动回退到 low
                if exc.code == "AI_BAD_REQUEST" and eff_effort == "none" and not effort_fallback_used:
                    eff_effort = "low"
                    effort_fallback_used = True
                    emit(
                        "ai_param_fallback",
                        schema=schema_name,
                        profile_id=self.profile.id,
                        model=self.profile.model,
                        fallback="effort:none->low",
                        attempt=http_calls,
                    )
                    continue
                # 兼容限制 max_output_tokens <= 8192 的上游网关（如部分 DeepSeek 渠道）
                if exc.code == "AI_BAD_REQUEST" and req_max_tokens > 8192 and not token_cap_8k:
                    token_cap_8k = True
                    current_max_tokens = min(current_max_tokens, 8192)
                    emit(
                        "ai_param_fallback",
                        schema=schema_name,
                        profile_id=self.profile.id,
                        model=self.profile.model,
                        fallback="max_tokens->8192",
                        attempt=http_calls,
                    )
                    continue
                # 非分批调用遇输出截断：先抬高预算或关闭深度思考释放 JSON 输出额度
                if exc.code == "AI_TRUNCATED" and retry_on_truncate and truncate_retries < 2:
                    truncate_retries += 1
                    if eff_effort in {"low", "high", "max"} and (
                        token_cap_8k or req_max_tokens >= 16384 or truncate_retries >= 2
                    ):
                        eff_effort = None if effort_fallback_used else "none"
                        dropped_reasoning_on_truncate = True
                        emit(
                            "ai_param_fallback",
                            schema=schema_name,
                            profile_id=self.profile.id,
                            model=self.profile.model,
                            fallback="truncated->effort:none",
                            attempt=http_calls,
                        )
                        continue
                    if not token_cap_8k and req_max_tokens < 24576:
                        current_max_tokens = min(24576, max(req_max_tokens * 2, 16384))
                        emit(
                            "ai_param_fallback",
                            schema=schema_name,
                            profile_id=self.profile.id,
                            model=self.profile.model,
                            fallback=f"truncated->max_tokens:{current_max_tokens}",
                            attempt=http_calls,
                        )
                        continue
                    if eff_effort in {"low", "high", "max"}:
                        eff_effort = None if effort_fallback_used else "none"
                        dropped_reasoning_on_truncate = True
                        emit(
                            "ai_param_fallback",
                            schema=schema_name,
                            profile_id=self.profile.id,
                            model=self.profile.model,
                            fallback="truncated->effort:none",
                            attempt=http_calls,
                        )
                        continue
                # DeepSeek json_object 偶发空内容或坏 JSON 时允许重试 1 次
                if exc.code == "AI_INVALID_JSON" and json_retries < 1 and max_retries > 0:
                    json_retries += 1
                    emit(
                        "ai_param_fallback",
                        schema=schema_name,
                        profile_id=self.profile.id,
                        model=self.profile.model,
                        fallback="retry_invalid_json",
                        attempt=http_calls,
                    )
                    continue
                if exc.code in {"AI_RATE_LIMIT", "AI_UPSTREAM_5XX"} and transient_retries < max_retries:
                    transient_retries += 1
                    emit(
                        "ai_param_fallback",
                        schema=schema_name,
                        profile_id=self.profile.id,
                        model=self.profile.model,
                        fallback=f"retry_{exc.code.lower()}",
                        attempt=http_calls,
                    )
                    self._sleep(min(2.0 * transient_retries, 4.0))
                    continue
                emit(
                    "ai_call_failed",
                    schema=schema_name,
                    profile_id=self.profile.id,
                    model=self.profile.model,
                    json_mode="json_schema" if use_schema else "json_object",
                    reasoning_effort=eff_effort or "none",
                    call_count=http_calls,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    status="failed",
                    error_code=exc.code,
                    error_type=type(exc).__name__,
                )
                raise
            except ValueError as exc:
                if can_retry_http() and json_retries < 1 and max_retries > 0:
                    json_retries += 1
                    emit(
                        "ai_param_fallback",
                        schema=schema_name,
                        profile_id=self.profile.id,
                        model=self.profile.model,
                        fallback="retry_json_decode",
                        attempt=http_calls,
                    )
                    continue
                emit(
                    "ai_call_failed",
                    schema=schema_name,
                    profile_id=self.profile.id,
                    model=self.profile.model,
                    json_mode="json_schema" if use_schema else "json_object",
                    reasoning_effort=eff_effort or "none",
                    call_count=http_calls,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    status="failed",
                    error_code="AI_INVALID_JSON",
                    error_type=type(exc).__name__,
                )
                raise AIInvalidJsonError("模型输出无法解析为合法 JSON。") from exc

    def generate_image(
        self,
        *,
        prompt: str,
        reference_images: list[dict[str, str]] | None = None,
        size: str = "1024x1536",
        quality: str | None = None,
        input_fidelity: str | None = None,
        max_retries: int = 2,
    ) -> dict[str, Any]:
        """使用独立生图配置调用 Responses API 内置 image_generation 工具生成图片（与文本模型解耦）。"""
        if not self.is_image_configured:
            raise AIAuthError("服务端尚未配置生图通道的 API Key、编排模型或 AI_IMAGE_MODEL。")

        refs = reference_images or []
        prompt_body = prompt.strip()
        if refs:
            ref_map_line = "；".join(f"参考图 {idx + 1}：{r['label']}" for idx, r in enumerate(refs))
            prompt_text = (
                f"【系统已按顺序附带角色参考图】{ref_map_line}。"
                "请严格保持各参考图中的角色造型、服饰配色与身高比例，直接生成最终成图，不要反问或仅回复文字。\n\n"
                f"{prompt_body}"
            )
        else:
            prompt_text = f"请严格按照以下提示词直接调用生图工具生成最终成图，不要反问或仅回复文字。\n\n{prompt_body}"

        content_items: list[dict[str, Any]] = [{"type": "input_text", "text": prompt_text}]
        for r in refs:
            content_items.append({"type": "input_image", "image_url": r["dataUrl"]})

        eff_quality = (quality or self.image_config.quality or "high").strip()
        eff_fidelity = (input_fidelity or self.image_config.input_fidelity or "high").strip()
        image_model = self.image_config.image_model.strip()

        # 构造由完整到精简的参数降级阶梯，兼容不同 Responses API 网关对可选参数的差异
        full_tool: dict[str, Any] = {
            "type": "image_generation",
            "model": image_model,
            "size": size,
            "quality": eff_quality,
            "output_format": "png",
        }
        if refs and eff_fidelity:
            full_tool["input_fidelity"] = eff_fidelity

        attempts: list[tuple[dict[str, Any], dict[str, Any] | None, str]] = [
            (full_tool, {"type": "image_generation"}, size)
        ]
        # 若使用自定义四格长图尺寸（如 1024x2320），先尝试降级到标准竖版 1024x1536
        if size not in {"1024x1024", "1024x1536", "1536x1024", "auto"}:
            std_tool = dict(full_tool)
            std_tool["size"] = "1024x1536"
            attempts.append((std_tool, {"type": "image_generation"}, "1024x1536"))

        minimal_tool: dict[str, Any] = {"type": "image_generation", "model": image_model}
        attempts.append((minimal_tool, {"type": "image_generation"}, "auto"))
        attempts.append((minimal_tool, None, "auto"))

        last_err: AIError | None = None
        for tool_spec, tool_choice, used_size in attempts:
            req_body: dict[str, Any] = {
                "model": self.image_config.orchestrator_model,
                "input": [{"role": "user", "content": content_items}],
                "tools": [tool_spec],
            }
            if tool_choice is not None:
                req_body["tool_choice"] = tool_choice

            transient_retries = 0
            while True:
                try:
                    raw_resp = self._post_once(
                        req_body,
                        timeout_s=self.image_config.timeout_seconds,
                        endpoint=self.image_endpoint,
                        api_key=self.image_config.api_key,
                        missing_msg="服务端尚未配置生图通道 API Key。",
                    )
                    img_bytes, revised_prompt = extract_generated_image(raw_resp)
                    return {
                        "image_bytes": img_bytes,
                        "model": image_model,
                        "size": used_size,
                        "revised_prompt": revised_prompt,
                    }
                except AIError as exc:
                    if exc.code in {"AI_RATE_LIMIT", "AI_UPSTREAM_5XX"} and transient_retries < max_retries:
                        transient_retries += 1
                        if exc.code == "AI_RATE_LIMIT":
                            # 429 限流采用指数退避：4s / 8s
                            self._sleep(4.0 * (2 ** (transient_retries - 1)))
                        else:
                            self._sleep(min(2.0 * transient_retries, 4.0))
                        continue
                    if exc.code == "AI_BAD_REQUEST":
                        last_err = exc
                        break  # 尝试下一个更精简的兼容参数组合
                    raise

        assert last_err is not None
        raise last_err

    def test_connection(self) -> dict[str, Any]:
        """轻量连通性检测（仅供管理页按需测试，不修改配置）。"""
        if not self.is_configured:
            env_hint = "DEEPSEEK_API_KEY" if self.profile.id == "deepseek" else "AI_API_KEY 或 AI_MODEL"
            return {
                "ok": False,
                "stage": "config",
                "latencyMs": 0,
                "message": f"服务端未配置 {self.profile.label}（请检查 {env_hint}）。",
            }
        started = time.perf_counter()
        try:
            res = self.call_json(
                instructions='You are a connectivity probe. Reply only with JSON {"ok":true}.',
                payload={"ping": True},
                schema_name="health_probe",
                json_schema={
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"}},
                    "required": ["ok"],
                    "additionalProperties": False,
                },
                max_output_tokens=128,
                max_retries=0,
                reasoning_effort="none" if self.profile.supports_reasoning_effort else None,
            )
            elapsed = int((time.perf_counter() - started) * 1000)
            return {
                "ok": bool(res.get("ok", True)),
                "stage": "completed",
                "latencyMs": elapsed,
                "message": f"{self.profile.label} 连通正常（模型 {self.profile.model}，耗时 {elapsed}ms）",
            }
        except AIError as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            return {
                "ok": False,
                "stage": exc.code,
                "latencyMs": elapsed,
                "message": self._redact(str(exc)),
            }
