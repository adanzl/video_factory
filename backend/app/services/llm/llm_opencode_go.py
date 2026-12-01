"""OpenCode Go：OpenAI 兼容 chat/completions，业务复用 DeepSeekClient。"""
from __future__ import annotations

import hashlib
import logging
import time
from typing import Any

from app.config import get_settings, normalize_opencode_go_base_url
from app.services.llm.llm_mgr import llm_request_timeout, llm_http_post, llm_call_context, remaining_llm_time
from app.services.llm.llm_deepseek import (
    DeepSeekClient,
    _build_deepseek_chat_payload,
    _build_deepseek_messages_payload,
)

logger = logging.getLogger(__name__)

_opencode_client_cls: type | None = None


def _post_with_connect_retry(url: str, **kwargs: Any):
    """Retry transient transport failures for chat within the original deadline."""
    import requests
    from app.services.llm.llm_mgr import LLMTimeBudgetExceeded, LLMDeadlineExpired

    retry_reason = None
    for attempt in range(1, 4):
        options = {**kwargs, "timeout": llm_request_timeout()}
        try:
            response = llm_http_post(url, attempt=attempt, retry_reason=retry_reason, **options)
        except (requests.ConnectTimeout, requests.ReadTimeout, requests.ConnectionError) as exc:
            payload = kwargs.get("json")
            if isinstance(exc, requests.ReadTimeout) and not (
                isinstance(payload, dict) and isinstance(payload.get("model"), str)
                and isinstance(payload.get("messages"), list) and payload["messages"]
            ):
                raise
            if attempt == 3:
                raise
            delay = 2 * attempt
            remaining_llm_time(reserve=delay + 1)
            logger.warning("OpenCode Go transport failed; retry=%s/3 error_type=%s", attempt + 1, type(exc).__name__)
            retry_reason = "read_timeout_retry" if isinstance(exc, requests.ReadTimeout) else "connection_retry"
        else:
            if getattr(response, "status_code", None) != 429 or attempt == 3:
                return response
            # Honor the real provider cooldown; do not restart the complete draft for one 429.
            raw_delay = response.headers.get("Retry-After")
            try:
                delay = max(0.0, float(raw_delay)) if raw_delay is not None else 15.0 * attempt
            except (ValueError, TypeError):
                from email.utils import parsedate_to_datetime
                from datetime import datetime, timezone
                try:
                    delay = max(0.0, (parsedate_to_datetime(str(raw_delay)) - datetime.now(timezone.utc)).total_seconds())
                except (ValueError, TypeError, OverflowError):
                    delay = 15.0 * attempt
            try:
                remaining_llm_time(reserve=delay + 1)
            except (LLMTimeBudgetExceeded, LLMDeadlineExpired):
                return response  # Preserve 429 so the batch can resume after cooldown.
            logger.warning("OpenCode Go rate limited; retry=%s/3 wait=%.1fs", attempt + 1, delay)
            retry_reason = "rate_limit_retry"
        time.sleep(delay)
    raise AssertionError("unreachable connection retry")


def opencode_visual_review(
    *, system: str, question: str, frames: list[str], operation: str,
    job_id: int | None = None, resource: str | None = None,
) -> str | None:
    """只走 Go 的一次独立看图；接口/截断未知，不切直连、不重复问到通过。"""
    from app.utils.job_cancel import JobCancelledError

    if not frames or len(frames) > 4 or not get_settings().opencode_go_api_key:
        return None
    try:
        with llm_call_context(job_id=job_id, resource=resource, stage=operation):
            reply, finish = _opencode_client_class()().chat_messages(
                [{"role": "system", "content": system}, {"role": "user", "content": [
                    {"type": "text", "text": question},
                    *[{"type": "image_url", "image_url": {"url": uri}} for uri in frames],
                ]}], max_tokens=4096, thinking_enabled=False, temperature=0,
            )
        return reply if finish == "stop" and reply.strip() else None
    except JobCancelledError:
        raise
    except Exception as exc:
        logger.warning("%s OpenCode Go unavailable (%s)", operation, type(exc).__name__)
        return None


def _session_id_for_chat(system: str, user: str) -> str:
    """同 prompt 重试复用 session，利于 OpenCode 路由与缓存。"""
    digest = hashlib.sha256(f"{system}\0{user}".encode()).hexdigest()[:32]
    return f"vf-{digest}"


def _opencode_client_class() -> type:
    global _opencode_client_cls
    if _opencode_client_cls is not None:
        return _opencode_client_cls

    class OpenCodeGoClient(DeepSeekClient):
        """复用 DeepSeekClient 业务逻辑，HTTP 走 OpenCode Go inference 网关。"""

        def __init__(self) -> None:
            super().__init__()
            settings = get_settings()
            key = settings.opencode_go_api_key
            if not key:
                raise RuntimeError(
                    "OPENCODE_GO_API_KEY 未配置，无法使用 LLM_PROVIDER=opencode_go"
                )
            self._api_key = key
            self._base_url = normalize_opencode_go_base_url(settings.opencode_go_base_url)
            self._user_agent = settings.opencode_go_user_agent

        def _chat(
            self,
            system: str,
            user: str,
            *,
            max_tokens: int | None = None,
            json_mode: bool = True,
            thinking_enabled: bool | None = None,
            temperature: float | None = None,
            model: str | None = None,
        ) -> tuple[str, str | None]:
            settings = get_settings()
            limit = settings.deepseek_max_tokens if max_tokens is None else max_tokens
            use_thinking = (
                settings.deepseek_thinking_enabled
                if thinking_enabled is None
                else thinking_enabled
            )
            use_model = model or self._model
            headers = {
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "User-Agent": self._user_agent,
                "x-opencode-session": _session_id_for_chat(system, user),
            }
            if (use_model.lower().startswith("qwen") and use_thinking and limit > 1024
                    and self._base_url.endswith("/openai/v1")):
                # Go原生Qwen协议可显式限制思考预算，不把全部输出额度用于思考。
                native_base = self._base_url[:-len("/openai/v1")] + "/anthropic/v1"
                instruction = system + ("\n只返回单个JSON对象，不要Markdown代码围栏。" if json_mode else "")
                body: dict[str, Any] = {
                    "model": use_model, "max_tokens": limit,
                    "thinking": {"type": "enabled", "budget_tokens": 1024},
                    "messages": [{"role": "user", "content": user}],
                }
                if instruction:
                    body["system"] = instruction
                resp = _post_with_connect_retry(
                    native_base + "/messages", provider="opencode_go", operation="text_chat", key_label="go",
                    post=self._requests.post, headers={**headers, "anthropic-version": "2023-06-01"},
                    json=body, timeout=llm_request_timeout(),
                )
                resp.raise_for_status()
                native = resp.json()
                blocks = native.get("content")
                if not isinstance(blocks, list):
                    raise ValueError("Qwen native response missing content blocks")
                content = "".join(block.get("text", "") for block in blocks
                                  if isinstance(block, dict) and block.get("type") == "text")
                stop = native.get("stop_reason")
                if stop == "max_tokens":
                    return content, "length"
                if stop not in {"end_turn", "stop_sequence"}:
                    raise ValueError("Qwen native response has invalid stop reason")
                return content, "stop"
            resp = _post_with_connect_retry(
                f"{self._base_url}/chat/completions",
                provider="opencode_go", operation="text_chat", key_label="go", post=self._requests.post,
                headers=headers,
                json=_build_deepseek_chat_payload(
                    model=use_model,
                    system=system,
                    user=user,
                    max_tokens=limit,
                    thinking_enabled=use_thinking,
                    json_mode=json_mode,
                    temperature=temperature,
                ),
                timeout=llm_request_timeout(),
            )
            resp.raise_for_status()
            choice = resp.json()["choices"][0]
            finish = choice.get("finish_reason")
            content = choice.get("message", {}).get("content") or ""
            if finish == "length":
                logger.warning(
                    "OpenCode Go LLM truncated (finish_reason=length), "
                    "max_tokens=%d model=%s",
                    limit,
                    use_model,
                )
            return content, finish

        def chat_messages(
            self,
            messages: list[dict[str, Any]],
            *,
            max_tokens: int | None = None,
            thinking_enabled: bool | None = None,
            temperature: float | None = None,
            model: str | None = None,
        ) -> tuple[str, str | None]:
            """多轮自由对话；session 头按整段 messages 派生，续聊可复用路由。"""
            settings = get_settings()
            limit = settings.deepseek_max_tokens if max_tokens is None else max_tokens
            use_thinking = (
                settings.deepseek_thinking_enabled
                if thinking_enabled is None
                else thinking_enabled
            )
            use_model = model or self._model
            session_seed = "\0".join(
                f"{item.get('role', '')}:{item.get('content', '')}" for item in messages
            )
            headers = {
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "User-Agent": self._user_agent,
                "x-opencode-session": f"vf-{hashlib.sha256(session_seed.encode()).hexdigest()[:32]}",
            }
            resp = _post_with_connect_retry(
                f"{self._base_url}/chat/completions",
                provider="opencode_go", operation="text_chat", key_label="go", post=self._requests.post,
                headers=headers,
                json=_build_deepseek_messages_payload(
                    model=use_model,
                    messages=messages,
                    max_tokens=limit,
                    thinking_enabled=use_thinking,
                    json_mode=False,
                    temperature=temperature,
                ),
                timeout=llm_request_timeout(),
            )
            resp.raise_for_status()
            choice = resp.json()["choices"][0]
            finish = choice.get("finish_reason")
            content = choice.get("message", {}).get("content") or ""
            if finish == "length":
                logger.warning(
                    "OpenCode Go LLM chat truncated (finish_reason=length), "
                    "max_tokens=%d model=%s",
                    limit,
                    use_model,
                )
            return content, finish

    _opencode_client_cls = OpenCodeGoClient
    return OpenCodeGoClient


def __getattr__(name: str) -> Any:
    if name == "OpenCodeGoClient":
        return _opencode_client_class()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
