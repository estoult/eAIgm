"""OpenAI-compatible chat completions adapter.

Handles streaming SSE and non-streaming responses, tool-call delta accumulation,
transient-error retries with backoff, graceful degradation when the endpoint
rejects tool calls, and cancellation. Error messages are sanitized so secrets
never leak into logs or the UI.
"""
from __future__ import annotations

import asyncio
import json
from typing import Callable

import httpx

from .base import ChatProvider, ChatResult, ProviderError, ToolCall

_RETRY_BACKOFFS = (1.0, 3.0)


def _sanitize(text: str, secret: str | None) -> str:
    if secret and len(secret) >= 4 and secret in text:
        text = text.replace(secret, "***")
    return text[:500]


class OpenAICompatChatProvider(ChatProvider):
    def __init__(self, base_url: str, api_key: str, model: str,
                 temperature: float = 0.7, max_tokens: int = 2048,
                 timeout: float = 180.0, supports_tools: bool = True,
                 supports_stream: bool = True, reasoning_effort: str = "",
                 client: httpx.AsyncClient | None = None):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.model = model or ""
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.supports_tools = supports_tools
        self.supports_stream = supports_stream
        self.reasoning_effort = reasoning_effort or ""
        self._client = client
        self.tools_degraded = False  # set when the endpoint refused tool calls
        self.reasoning_degraded = False  # set when the endpoint refused reasoning_effort

    # -- plumbing ---------------------------------------------------------------

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def _payload(self, messages: list[dict], tools: list[dict] | None,
                 stream: bool, max_tokens: int | None, temperature: float | None) -> dict:
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "max_tokens": max_tokens or self.max_tokens,
            "temperature": self.temperature if temperature is None else temperature,
        }
        if self.reasoning_effort and not self.reasoning_degraded:
            payload["reasoning_effort"] = self.reasoning_effort
        if tools:
            payload["tools"] = tools
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    async def _post_with_retry(self, payload: dict) -> httpx.Response:
        """POST /chat/completions with transient-error retries (connection phase only)."""
        url = f"{self.base_url}/chat/completions"
        last_error: ProviderError | None = None
        attempts = 1 + len(_RETRY_BACKOFFS)
        for attempt in range(attempts):
            try:
                response = await self.client.post(url, json=payload, headers=self._headers())
            except httpx.TimeoutException as exc:
                last_error = ProviderError(f"request timed out: {exc}", transient=True)
            except httpx.TransportError as exc:
                last_error = ProviderError(_sanitize(f"connection error: {exc}", self.api_key), transient=True)
            else:
                if response.status_code == 429 or response.status_code >= 500:
                    body = response.text[:300]
                    last_error = ProviderError(
                        _sanitize(f"provider returned HTTP {response.status_code}: {body}", self.api_key),
                        transient=True, status=response.status_code)
                else:
                    return response
            if attempt < attempts - 1:
                await asyncio.sleep(_RETRY_BACKOFFS[attempt])
        raise last_error or ProviderError("request failed", transient=True)

    def _parse_non_stream(self, response: httpx.Response) -> ChatResult:
        if response.status_code >= 400:
            body = _sanitize(response.text, self.api_key)
            raise ProviderError(f"provider returned HTTP {response.status_code}: {body}",
                                transient=response.status_code == 429 or response.status_code >= 500,
                                status=response.status_code)
        data = response.json()
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        tool_calls = [
            ToolCall(id=tc.get("id") or "", name=(tc.get("function") or {}).get("name") or "",
                     arguments=(tc.get("function") or {}).get("arguments") or "")
            for tc in (message.get("tool_calls") or [])
        ]
        usage = data.get("usage") or {}
        return ChatResult(
            content=message.get("content") or "",
            tool_calls=tool_calls,
            finish_reason=choice.get("finish_reason") or "stop",
            tokens_in=int(usage.get("prompt_tokens") or 0),
            tokens_out=int(usage.get("completion_tokens") or 0),
            model=data.get("model") or self.model,
        )

    # -- public API -----------------------------------------------------------

    async def chat(self, messages: list[dict], tools: list[dict] | None = None,
                   max_tokens: int | None = None, temperature: float | None = None) -> ChatResult:
        payload = self._payload(messages, tools, stream=False,
                                max_tokens=max_tokens, temperature=temperature)
        response = await self._post_with_retry(payload)
        if tools and response.status_code in (400, 422):
            # Some endpoints reject the tools parameter outright — degrade gracefully.
            body = response.text.lower()
            if "tool" in body:
                self.tools_degraded = True
                payload.pop("tools", None)
                response = await self._post_with_retry(payload)
        if response.status_code in (400, 422) and "reasoning_effort" in payload:
            # Some endpoints reject an unsupported reasoning_effort value — degrade.
            body = response.text.lower()
            if "reasoning" in body or "effort" in body or "thinking" in body:
                self.reasoning_degraded = True
                payload.pop("reasoning_effort", None)
                response = await self._post_with_retry(payload)
        return self._parse_non_stream(response)

    async def stream_chat(self, messages: list[dict], tools: list[dict] | None = None,
                          max_tokens: int | None = None, temperature: float | None = None,
                          on_delta: Callable[[str], None] | None = None,
                          should_cancel: Callable[[], bool] | None = None) -> ChatResult:
        if not self.supports_stream:
            result = await self.chat(messages, tools, max_tokens, temperature)
            if result.content and on_delta:
                on_delta(result.content)
            return result

        payload = self._payload(messages, tools, stream=True,
                                max_tokens=max_tokens, temperature=temperature)
        url = f"{self.base_url}/chat/completions"

        # Connection phase (retryable).
        response: httpx.Response | None = None
        last_error: ProviderError | None = None
        for attempt in range(1 + len(_RETRY_BACKOFFS)):
            try:
                request = self.client.build_request("POST", url, json=payload, headers=self._headers())
                response = await self.client.send(request, stream=True)
            except httpx.TimeoutException as exc:
                last_error = ProviderError(f"request timed out: {exc}", transient=True)
            except httpx.TransportError as exc:
                last_error = ProviderError(_sanitize(f"connection error: {exc}", self.api_key), transient=True)
            else:
                if response.status_code == 429 or response.status_code >= 500:
                    body = response.text[:300] if response.is_closed else ""
                    await response.aclose()
                    last_error = ProviderError(
                        _sanitize(f"provider returned HTTP {response.status_code}", self.api_key),
                        transient=True, status=response.status_code)
                elif response.status_code >= 400:
                    body = _sanitize(response.text, self.api_key)
                    status = response.status_code
                    await response.aclose()
                    if tools and status in (400, 422) and "tool" in body.lower():
                        self.tools_degraded = True
                        payload.pop("tools", None)
                        # fall through to a non-stream retry without tools
                        result = await self.chat(messages, None, max_tokens, temperature)
                        if result.content and on_delta:
                            on_delta(result.content)
                        return result
                    if (status in (400, 422) and payload.get("reasoning_effort")
                            and any(w in body.lower() for w in ("reasoning", "effort", "thinking"))):
                        # the endpoint rejected reasoning_effort — retry without it
                        self.reasoning_degraded = True
                        payload.pop("reasoning_effort", None)
                        result = await self.chat(messages, tools, max_tokens, temperature)
                        if result.content and on_delta:
                            on_delta(result.content)
                        return result
                    raise ProviderError(f"provider returned HTTP {status}: {body}",
                                        transient=False, status=status)
                else:
                    break  # streaming response ready
            if attempt < len(_RETRY_BACKOFFS):
                await asyncio.sleep(_RETRY_BACKOFFS[attempt])
        if response is None:
            raise last_error or ProviderError("stream request failed", transient=True)

        # Consumption phase (not retried — deltas may already have been emitted).
        content_parts: list[str] = []
        tool_calls_acc: dict[int, dict] = {}
        finish_reason = "stop"
        tokens_in = tokens_out = 0
        try:
            async for line in response.aiter_lines():
                if should_cancel and should_cancel():
                    return ChatResult(content="".join(content_parts), cancelled=True,
                                      tokens_in=tokens_in, tokens_out=tokens_out, model=self.model)
                line = line.strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        content_parts.append(piece)
                        if on_delta:
                            on_delta(piece)
                    for tc_delta in delta.get("tool_calls") or []:
                        idx = tc_delta.get("index", 0)
                        acc = tool_calls_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc_delta.get("id"):
                            acc["id"] = tc_delta["id"]
                        fn = tc_delta.get("function") or {}
                        if fn.get("name"):
                            acc["name"] = fn["name"]
                        if fn.get("arguments"):
                            acc["arguments"] += fn["arguments"]
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                usage = chunk.get("usage")
                if usage:
                    tokens_in = int(usage.get("prompt_tokens") or tokens_in)
                    tokens_out = int(usage.get("completion_tokens") or tokens_out)
        except (httpx.HTTPError, httpx.StreamError) as exc:
            # The stream died mid-flight: stalled inference, a dropped
            # connection, or the server closing the stream after hitting its
            # token cap. StreamClosed/StreamConsumed descend from StreamError
            # -> RuntimeError (NOT TransportError), so they must be caught
            # explicitly or a raw httpx error leaks out as "Turn failed:".
            raise ProviderError(
                _sanitize(f"stream interrupted: {exc}", self.api_key), transient=True)
        finally:
            await response.aclose()

        tool_calls = [ToolCall(id=v["id"], name=v["name"], arguments=v["arguments"])
                      for _, v in sorted(tool_calls_acc.items()) if v["name"]]
        return ChatResult(content="".join(content_parts), tool_calls=tool_calls,
                          finish_reason=finish_reason, tokens_in=tokens_in,
                          tokens_out=tokens_out, model=self.model)

    async def test_connection(self) -> dict:
        """Check reachability and model presence. Does NOT prove tool/stream support."""
        url = f"{self.base_url}/models"
        try:
            response = await self.client.get(url, headers=self._headers())
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            return {"reachable": False, "error": _sanitize(str(exc), self.api_key)}
        if response.status_code >= 400:
            return {"reachable": True, "auth_ok": False,
                    "error": _sanitize(f"HTTP {response.status_code}: {response.text[:200]}", self.api_key)}
        try:
            data = response.json()
            models = [m.get("id") for m in data.get("data", []) if isinstance(m, dict)]
        except (json.JSONDecodeError, AttributeError):
            models = []
        return {"reachable": True, "auth_ok": True, "models": models,
                "model_present": (self.model in models) if models else None}