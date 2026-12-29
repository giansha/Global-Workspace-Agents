"""Async OpenAI-compatible LLM client with CoT splitting, fallback, and traces."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    BadRequestError,
    InternalServerError,
    RateLimitError,
)

from gwa.config import GWAConfig, ThinkingMode, ThinkingParamStyle

_OPEN_TAG = "<think>"
_CLOSE_TAG = "</think>"
_MAX_TRANSIENT_RETRIES = 3
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)
_TRANSIENT_ERRORS = (
    APIConnectionError,
    APITimeoutError,
    RateLimitError,
    InternalServerError,
)


@dataclass
class ToolCallRequest:
    """Parsed tool call returned by an LLM completion."""

    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str
    parse_error: str | None = None


@dataclass
class LLMResponse:
    """Normalized LLM response separating conscious content from subconscious CoT."""

    content: str
    reasoning: str
    tool_calls: list[ToolCallRequest]
    prompt_tokens: int
    completion_tokens: int
    model: str


def _longest_tag_prefix_suffix(lower_text: str, tag: str) -> int:
    """Return length of longest suffix of ``lower_text`` matching a prefix of ``tag``."""
    max_len = min(len(lower_text), len(tag) - 1)
    for k in range(max_len, 0, -1):
        if lower_text.endswith(tag[:k]):
            return k
    return 0


class ThinkStreamSplitter:
    """Incremental state machine splitting ``<think>...</think>`` across chunk boundaries."""

    def __init__(self) -> None:
        self._buffer = ""
        self._in_think = False

    def feed(self, chunk: str) -> tuple[str, str]:
        """Feed a text chunk and return ``(visible_chunk, reasoning_chunk)``."""
        if not chunk:
            return "", ""

        self._buffer += chunk
        visible_parts: list[str] = []
        reasoning_parts: list[str] = []

        while self._buffer:
            lower = self._buffer.lower()
            if self._in_think:
                idx = lower.find(_CLOSE_TAG)
                if idx != -1:
                    reasoning_parts.append(self._buffer[:idx])
                    self._buffer = self._buffer[idx + len(_CLOSE_TAG) :]
                    self._in_think = False
                    continue

                keep = _longest_tag_prefix_suffix(lower, _CLOSE_TAG)
                if keep:
                    reasoning_parts.append(self._buffer[:-keep])
                    self._buffer = self._buffer[-keep:]
                else:
                    reasoning_parts.append(self._buffer)
                    self._buffer = ""
                break
            else:
                idx = lower.find(_OPEN_TAG)
                if idx != -1:
                    visible_parts.append(self._buffer[:idx])
                    self._buffer = self._buffer[idx + len(_OPEN_TAG) :]
                    self._in_think = True
                    continue

                keep = _longest_tag_prefix_suffix(lower, _OPEN_TAG)
                if keep:
                    visible_parts.append(self._buffer[:-keep])
                    self._buffer = self._buffer[-keep:]
                else:
                    visible_parts.append(self._buffer)
                    self._buffer = ""
                break

        return "".join(visible_parts), "".join(reasoning_parts)

    def flush(self) -> tuple[str, str]:
        """Flush buffered tail text. Unclosed ``<think>`` text stays in reasoning."""
        tail = self._buffer
        self._buffer = ""
        if not tail:
            return "", ""
        if self._in_think:
            return "", tail
        return tail, ""


def _strip_trailing_commas(raw: str) -> str:
    """Remove trailing commas before ``}`` or ``]`` outside JSON string literals."""
    out: list[str] = []
    in_string = False
    escape = False
    n = len(raw)

    for i, ch in enumerate(raw):
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            continue

        if ch == ",":
            j = i + 1
            while j < n and raw[j] in " \t\r\n":
                j += 1
            if j < n and raw[j] in "}]":
                continue

        out.append(ch)

    return "".join(out)


def parse_tool_arguments(raw: str) -> tuple[dict[str, Any], str | None]:
    """Parse tool-call JSON arguments with fence stripping and trailing-comma repair."""
    text = (raw or "").strip()
    if not text:
        return {}, None

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as first_err:
        candidate = text
        fence_match = _FENCE_RE.match(candidate)
        if fence_match:
            candidate = fence_match.group(1).strip()
        candidate = _strip_trailing_commas(candidate)
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            return {}, f"Invalid tool call JSON: {first_err}"

    if not isinstance(parsed, dict):
        return {}, f"Expected JSON object for tool arguments, got {type(parsed).__name__}"
    return parsed, None


class TraceLogger:
    """Append-only JSONL logger for subconscious CoT and LLM observability traces."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = Path(log_path)

    def write(self, event_type: str, payload: dict[str, Any]) -> None:
        """Append a single structured JSONL trace event."""
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "payload": payload,
        }
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _extract_reasoning_content(obj: Any) -> str:
    """Read optional ``reasoning_content`` attribute or Pydantic extra field."""
    val = getattr(obj, "reasoning_content", None)
    if val:
        return str(val)
    extra = getattr(obj, "model_extra", None)
    if isinstance(extra, dict) and extra.get("reasoning_content"):
        return str(extra["reasoning_content"])
    return ""


async def _invoke_callback(
    cb: Callable[[str], Awaitable[None] | None] | None,
    text: str,
) -> None:
    if cb is None or not text:
        return
    result = cb(text)
    if inspect.isawaitable(result):
        await result


def _error_text(exc: BadRequestError) -> str:
    parts = [str(exc)]
    body = getattr(exc, "body", None)
    if body is not None:
        parts.append(str(body))
    return " ".join(parts).lower()


def _is_stream_options_error(exc: BadRequestError) -> bool:
    return "stream_options" in _error_text(exc)


_VISION_PLACEHOLDER = "[Image attached, but current model does not support vision]"


def _has_vision_content(messages: list[dict[str, Any]]) -> bool:
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    return True
    return False


def _is_vision_param_error(exc: BadRequestError) -> bool:
    msg = _error_text(exc)
    if "stream_options" in msg:
        return False
    # Image payload/dimension validation errors prove the model *does* accept images;
    # do not cache the model as vision-unsupported for a single invalid/tiny image.
    payload_validation_tokens = (
        "length and width",
        "must be larger than",
        "image size",
        "dimensions",
        "aspect ratio",
        "invalid base64",
        "cannot decode",
        "corrupt",
    )
    if any(tok in msg for tok in payload_validation_tokens):
        return False
    vision_tokens = (
        "image_url",
        "image input",
        "images are not",
        "multimodal",
        "vision",
        "content must be a string",
        "expected a string",
        "input_image",
        "does not support image",
        "not support image",
    )
    return any(tok in msg for tok in vision_tokens)


def _strip_vision_content(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace OpenAI ``image_url`` blocks with text-only fallback placeholders."""
    downgraded: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            downgraded.append(msg)
            continue
        has_image = any(
            isinstance(part, dict) and part.get("type") == "image_url"
            for part in content
        )
        if not has_image:
            downgraded.append(msg)
            continue
        parts: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                parts.append(str(part))
            elif part.get("type") == "text":
                text = str(part.get("text") or "")
                if text:
                    parts.append(text)
            elif part.get("type") == "image_url":
                parts.append(_VISION_PLACEHOLDER)
            else:
                text = part.get("text")
                if text:
                    parts.append(str(text))
        new_msg = dict(msg)
        new_msg["content"] = "\n".join(parts)
        downgraded.append(new_msg)
    return downgraded


def _is_thinking_param_error(exc: BadRequestError) -> bool:
    msg = _error_text(exc)
    if "stream_options" in msg:
        return False
    explicit_tokens = ("enable_thinking", "extra_body", "reasoning_effort")
    if any(tok in msg for tok in explicit_tokens):
        return True
    generic_tokens = (
        "unknown parameter",
        "unrecognized",
        "unsupported parameter",
        "extra inputs are not permitted",
        "additional properties",
    )
    return any(tok in msg for tok in generic_tokens)


class LLMClient:
    """Unified async OpenAI-compatible client with CoT extraction and auto-fallback."""

    def __init__(
        self,
        config: GWAConfig,
        trace_logger: TraceLogger | None = None,
    ) -> None:
        self.config = config
        self.trace_logger = trace_logger
        self._effective_thinking_style: ThinkingParamStyle = config.thinking_param_style
        self._stream_options_supported = True
        self._vision_unsupported: set[str] = set()
        self._retry_base_delay = 0.5
        self._client = AsyncOpenAI(
            api_key=config.api_key or "not-needed",
            base_url=config.api_base_url,
            max_retries=0,
        )

    @property
    def effective_thinking_style(self) -> ThinkingParamStyle:
        """Current thinking parameter style after any cached auto-downgrade."""
        return self._effective_thinking_style

    def _build_thinking_kwargs(self, thinking_mode: ThinkingMode) -> dict[str, Any]:
        style = self._effective_thinking_style
        if style in ("auto", "enable_thinking"):
            return {"extra_body": {"enable_thinking": thinking_mode != "off"}}
        if style == "reasoning_effort" and thinking_mode != "off":
            return {"reasoning_effort": thinking_mode}
        return {}

    async def _create_with_fallback(
        self,
        base_kwargs: dict[str, Any],
        thinking_mode: ThinkingMode,
        *,
        stream: bool,
    ) -> tuple[Any, ThinkingParamStyle]:
        """Call chat.completions.create with thinking/vision downgrade and transient retries."""
        transient_attempt = 0
        model = str(base_kwargs.get("model", ""))
        current_messages = base_kwargs.get("messages")
        if (
            model in self._vision_unsupported
            and isinstance(current_messages, list)
            and _has_vision_content(current_messages)
        ):
            current_messages = _strip_vision_content(current_messages)

        while True:
            kwargs = dict(base_kwargs)
            # DashScope's Kimi K3.1 Pro rejects the temperature parameter.
            if model.lower() == "kimi-k3.1-pro" and "dashscope.aliyuncs.com" in self.config.api_base_url.lower():
                kwargs.pop("temperature", None)
            if current_messages is not None:
                kwargs["messages"] = current_messages
            thinking_kwargs = self._build_thinking_kwargs(thinking_mode)
            kwargs.update(thinking_kwargs)
            style_used = self._effective_thinking_style

            if stream:
                kwargs["stream"] = True
                if self._stream_options_supported:
                    kwargs["stream_options"] = {"include_usage": True}

            try:
                result = await self._client.chat.completions.create(**kwargs)
                return result, style_used
            except BadRequestError as exc:
                if stream and self._stream_options_supported and _is_stream_options_error(exc):
                    self._stream_options_supported = False
                    continue
                if (
                    model
                    and isinstance(current_messages, list)
                    and _has_vision_content(current_messages)
                    and _is_vision_param_error(exc)
                ):
                    self._vision_unsupported.add(model)
                    current_messages = _strip_vision_content(current_messages)
                    continue
                if (
                    thinking_kwargs
                    and self._effective_thinking_style == "auto"
                    and _is_thinking_param_error(exc)
                ):
                    self._effective_thinking_style = "none"
                    continue
                raise
            except _TRANSIENT_ERRORS:
                transient_attempt += 1
                if transient_attempt >= _MAX_TRANSIENT_RETRIES:
                    raise
                delay = self._retry_base_delay * (2 ** (transient_attempt - 1))
                if delay > 0:
                    await asyncio.sleep(delay)

    async def _consume_stream(
        self,
        stream: Any,
        on_content: Callable[[str], Awaitable[None] | None] | None,
        on_reasoning: Callable[[str], Awaitable[None] | None] | None,
    ) -> tuple[str, str, list[ToolCallRequest], int, int]:
        splitter = ThinkStreamSplitter()
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_accum: dict[int, dict[str, str]] = {}
        prompt_tokens = 0
        completion_tokens = 0

        async for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                prompt_tokens = getattr(usage, "prompt_tokens", prompt_tokens) or prompt_tokens
                completion_tokens = (
                    getattr(usage, "completion_tokens", completion_tokens) or completion_tokens
                )

            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            if delta is None:
                continue

            delta_reasoning = _extract_reasoning_content(delta)
            if delta_reasoning:
                reasoning_parts.append(delta_reasoning)
                await _invoke_callback(on_reasoning, delta_reasoning)

            delta_content = getattr(delta, "content", None) or ""
            if delta_content:
                vis, think = splitter.feed(delta_content)
                if think:
                    reasoning_parts.append(think)
                    await _invoke_callback(on_reasoning, think)
                if vis:
                    content_parts.append(vis)
                    await _invoke_callback(on_content, vis)

            delta_tcs = getattr(delta, "tool_calls", None) or []
            for tc in delta_tcs:
                idx = getattr(tc, "index", 0)
                if idx is None:
                    idx = 0
                slot = tool_accum.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                tc_id = getattr(tc, "id", None)
                if tc_id:
                    slot["id"] = str(tc_id)
                fn = getattr(tc, "function", None)
                if fn is not None:
                    fn_name = getattr(fn, "name", None)
                    if fn_name:
                        slot["name"] += str(fn_name)
                    fn_args = getattr(fn, "arguments", None)
                    if fn_args:
                        slot["arguments"] += str(fn_args)

        vis_end, think_end = splitter.flush()
        if think_end:
            reasoning_parts.append(think_end)
            await _invoke_callback(on_reasoning, think_end)
        if vis_end:
            content_parts.append(vis_end)
            await _invoke_callback(on_content, vis_end)

        tool_calls: list[ToolCallRequest] = []
        for idx in sorted(tool_accum):
            slot = tool_accum[idx]
            parsed, err = parse_tool_arguments(slot["arguments"])
            tool_calls.append(
                ToolCallRequest(
                    id=slot["id"] or f"call_{idx}",
                    name=slot["name"],
                    arguments=parsed,
                    raw_arguments=slot["arguments"],
                    parse_error=err,
                )
            )

        return (
            "".join(content_parts),
            "".join(reasoning_parts),
            tool_calls,
            prompt_tokens,
            completion_tokens,
        )

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tier: Literal["fast", "main"] = "main",
        thinking_mode: ThinkingMode = "off",
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        on_content: Callable[[str], Awaitable[None] | None] | None = None,
        on_reasoning: Callable[[str], Awaitable[None] | None] | None = None,
        trace_tag: str = "",
    ) -> LLMResponse:
        """Execute a chat completion with unified CoT extraction and tool parsing."""
        model = self.config.resolved_fast_model if tier == "fast" else self.config.main_model
        base_kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            base_kwargs["tools"] = tools

        stream = on_content is not None or on_reasoning is not None
        t0 = time.monotonic()
        raw_resp, style_used = await self._create_with_fallback(
            base_kwargs,
            thinking_mode,
            stream=stream,
        )

        if stream:
            content, reasoning, tool_calls, prompt_tokens, completion_tokens = (
                await self._consume_stream(raw_resp, on_content, on_reasoning)
            )
        else:
            choice = raw_resp.choices[0]
            msg = choice.message
            raw_content = getattr(msg, "content", None) or ""
            splitter = ThinkStreamSplitter()
            v1, t1 = splitter.feed(raw_content)
            v2, t2 = splitter.flush()
            content = (v1 + v2).strip() if (t1 or t2) else (v1 + v2)

            inline_reasoning = t1 + t2
            native_reasoning = _extract_reasoning_content(msg)
            reasoning_pieces = [p for p in (native_reasoning, inline_reasoning) if p]
            reasoning = "\n".join(reasoning_pieces)

            tool_calls = []
            for idx, tc in enumerate(getattr(msg, "tool_calls", None) or []):
                fn = getattr(tc, "function", None)
                name = getattr(fn, "name", "") if fn is not None else ""
                raw_args = getattr(fn, "arguments", "") if fn is not None else ""
                parsed, err = parse_tool_arguments(raw_args)
                tool_calls.append(
                    ToolCallRequest(
                        id=getattr(tc, "id", None) or f"call_{idx}",
                        name=name,
                        arguments=parsed,
                        raw_arguments=raw_args,
                        parse_error=err,
                    )
                )

            usage = getattr(raw_resp, "usage", None)
            prompt_tokens = (getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
            completion_tokens = (getattr(usage, "completion_tokens", 0) or 0) if usage else 0

        duration_ms = int((time.monotonic() - t0) * 1000)

        response = LLMResponse(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model=model,
        )

        if self.trace_logger is not None:
            self.trace_logger.write(
                "llm_call",
                {
                    "trace_tag": trace_tag,
                    "tier": tier,
                    "model": model,
                    "thinking_mode": thinking_mode,
                    "thinking_param_style": style_used,
                    "streamed": stream,
                    "content": content,
                    "reasoning": reasoning,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "name": tc.name,
                            "arguments": tc.arguments,
                            "raw_arguments": tc.raw_arguments,
                            "parse_error": tc.parse_error,
                        }
                        for tc in tool_calls
                    ],
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "duration_ms": duration_ms,
                },
            )

        return response

    async def embed(self, texts: list[str]) -> list[list[float]] | None:
        """Compute embeddings for ``texts``, returning ``None`` if unavailable or failing."""
        if not self.config.embedding_model or not texts:
            return None
        try:
            resp = await self._client.embeddings.create(
                model=self.config.embedding_model,
                input=texts,
            )
            items = sorted(
                resp.data,
                key=lambda item: getattr(item, "index", 0) or 0,
            )
            return [list(item.embedding) for item in items]
        except Exception as exc:
            if self.trace_logger is not None:
                self.trace_logger.write(
                    "embed_error",
                    {
                        "model": self.config.embedding_model,
                        "error": str(exc),
                        "text_count": len(texts),
                    },
                )
            return None
