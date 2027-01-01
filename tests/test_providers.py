"""Provider adapter tests against mocked HTTP transports (no network, no credits)."""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.providers import openai_compat
from app.providers.base import ImageUnavailableError, ProviderError
from app.providers.images import NullImageProvider, make_chat_provider, make_image_provider

# Keep retries fast in tests.
openai_compat._RETRY_BACKOFFS = (0.0, 0.0)

SECRET = "zz-priv" + "ate-token-1234"


def mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def sse_bytes(chunks: list[dict]) -> bytes:
    out = []
    for c in chunks:
        out.append("data: " + json.dumps(c) + "\n\n")
    out.append("data: [DONE]\n\n")
    return "".join(out).encode()


def plain_completion(content: str, tool_calls=None) -> dict:
    message: dict = {"content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3}}


def make_provider(handler, **kwargs) -> openai_compat.OpenAICompatChatProvider:
    return openai_compat.OpenAICompatChatProvider(
        "https://api.test/v1", SECRET, "test-model", client=mock_client(handler), **kwargs)


# ---------------------------------------------------------------- chat()

async def test_chat_parses_content_and_usage():
    def handler(request):
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(200, json=plain_completion("Hello traveler."))

    p = make_provider(handler)
    result = await p.chat([{"role": "user", "content": "hi"}])
    assert result.content == "Hello traveler."
    assert result.tokens_in == 5 and result.tokens_out == 3
    assert result.tool_calls == []


async def test_chat_retries_transient_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, json=plain_completion("ok after retry"))

    p = make_provider(handler)
    result = await p.chat([{"role": "user", "content": "hi"}])
    assert result.content == "ok after retry"
    assert calls["n"] == 2


async def test_chat_connection_error_is_transient():
    def handler(request):
        raise httpx.ConnectError("no route")

    p = make_provider(handler)
    with pytest.raises(ProviderError) as exc:
        await p.chat([{"role": "user", "content": "hi"}])
    assert exc.value.transient is True


async def test_chat_degrades_when_tools_rejected():
    def handler(request):
        body = json.loads(request.content)
        if body.get("tools"):
            return httpx.Response(400, json={"error": {"message": "tools are not supported"}})
        return httpx.Response(200, json=plain_completion("done without tools"))

    p = make_provider(handler)
    tools = [{"type": "function", "function": {"name": "x", "parameters": {}}}]
    result = await p.chat([{"role": "user", "content": "hi"}], tools=tools)
    assert result.content == "done without tools"
    assert p.tools_degraded is True


async def test_error_messages_never_contain_the_secret():
    def handler(request):
        return httpx.Response(400, text=f"bad request, key *** was rejected")

    p = make_provider(handler)
    with pytest.raises(ProviderError) as exc:
        await p.chat([{"role": "user", "content": "hi"}])
    assert SECRET not in str(exc.value)


# ---------------------------------------------------------------- reasoning_effort (thinking)

async def test_reasoning_effort_sent_when_set():
    seen: dict = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json=plain_completion("ok"))

    p = make_provider(handler, reasoning_effort="high")
    await p.chat([{"role": "user", "content": "hi"}])
    assert seen.get("reasoning_effort") == "high"


async def test_reasoning_effort_omitted_when_unset():
    seen: dict = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json=plain_completion("ok"))

    p = make_provider(handler)
    await p.chat([{"role": "user", "content": "hi"}])
    assert "reasoning_effort" not in seen


async def test_reasoning_effort_degrades_when_rejected():
    def handler(request):
        body = json.loads(request.content)
        if body.get("reasoning_effort"):
            return httpx.Response(400, json={"error": {"message": "unsupported reasoning_effort"}})
        return httpx.Response(200, json=plain_completion("ok without reasoning"))

    p = make_provider(handler, reasoning_effort="xhigh")
    result = await p.chat([{"role": "user", "content": "hi"}])
    assert result.content == "ok without reasoning"
    assert p.reasoning_degraded is True


# ---------------------------------------------------------------- stream_chat()

async def test_stream_accumulates_deltas_and_tool_calls():
    chunks = [
        {"choices": [{"delta": {"content": "Hello"}, "index": 0}]},
        {"choices": [{"delta": {"content": " world"}, "index": 0}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "call_1",
             "function": {"name": "read_memory_file", "arguments": ""}}]}, "index": 0}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": '{"path":'}}]}, "index": 0}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": '"Notes.md"}'}}]},
            "index": 0, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 7}},
    ]

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse_bytes(chunks))

    p = make_provider(handler)
    deltas: list[str] = []
    result = await p.stream_chat([{"role": "user", "content": "hi"}], on_delta=deltas.append)
    assert deltas == ["Hello", " world"]
    assert result.content == "Hello world"
    assert len(result.tool_calls) == 1
    tc = result.tool_calls[0]
    assert tc.id == "call_1" and tc.name == "read_memory_file"
    assert json.loads(tc.arguments) == {"path": "Notes.md"}
    assert result.finish_reason == "tool_calls"
    assert result.tokens_in == 12 and result.tokens_out == 7


async def test_stream_honours_cancellation():
    chunks = [
        {"choices": [{"delta": {"content": "partial"}, "index": 0}]},
        {"choices": [{"delta": {"content": " more"}, "index": 0}]},
    ]

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse_bytes(chunks))

    p = make_provider(handler)
    seen: list[str] = []

    def on_delta(text):
        seen.append(text)
        if len(seen) == 1:
            cancel_flag[0] = True

    cancel_flag = [False]
    result = await p.stream_chat([{"role": "user", "content": "hi"}],
                                 on_delta=on_delta, should_cancel=lambda: cancel_flag[0])
    assert result.cancelled is True
    assert result.content == "partial"


async def test_stream_falls_back_when_unsupported():
    def handler(request):
        return httpx.Response(200, json=plain_completion("non-streamed"))

    p = make_provider(handler, supports_stream=False)
    deltas: list[str] = []
    result = await p.stream_chat([{"role": "user", "content": "hi"}], on_delta=deltas.append)
    assert result.content == "non-streamed"
    assert deltas == ["non-streamed"]


async def test_stream_wraps_midflight_failure_as_provider_error():
    class StallingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
            raise httpx.ReadTimeout("inference stalled")

        async def aclose(self):
            pass

    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=StallingStream())

    p = make_provider(handler)
    with pytest.raises(ProviderError) as exc:
        await p.stream_chat([{"role": "user", "content": "hi"}])
    assert exc.value.transient is True
    assert "stream interrupted" in str(exc.value)


class _ClosedStreamResponse:
    """A 200 streamed response whose iterator raises httpx.StreamClosed — what a
    server looks like when it closes the connection after hitting its token cap."""
    status_code = 200

    async def aiter_lines(self):
        raise httpx.StreamClosed()
        yield ""  # pragma: no cover — makes this an async generator

    async def aclose(self):
        pass


class _ClosedStreamClient:
    def build_request(self, method, url, **kwargs):
        return httpx.Request(method, url)

    async def send(self, request, stream=True):
        return _ClosedStreamResponse()

    async def aclose(self):
        pass


async def test_stream_closed_is_wrapped_not_leaked():
    """A closed-stream httpx.StreamClosed must surface as a transient ProviderError,
    never leak raw to the turn engine as 'Turn failed: StreamClosed'."""
    p = openai_compat.OpenAICompatChatProvider(
        "https://api.test/v1", SECRET, "m", client=_ClosedStreamClient())
    with pytest.raises(ProviderError) as exc:
        await p.stream_chat([{"role": "user", "content": "hi"}])
    assert exc.value.transient is True
    assert "stream interrupted" in str(exc.value)


# ---------------------------------------------------------------- test_connection()

async def test_connection_test_reports_models():
    def handler(request):
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"data": [{"id": "model-a"}, {"id": "model-b"}]})

    client = mock_client(handler)
    p = openai_compat.OpenAICompatChatProvider("https://api.test/v1", SECRET, "model-a", client=client)
    report = await p.test_connection()
    assert report["reachable"] is True
    assert report["model_present"] is True

    p2 = openai_compat.OpenAICompatChatProvider("https://api.test/v1", SECRET, "missing-model",
                                                client=mock_client(handler))
    report2 = await p2.test_connection()
    assert report2["reachable"] is True
    assert report2["model_present"] is False


async def test_connection_test_unreachable():
    def handler(request):
        raise httpx.ConnectError("down")

    p = make_provider(handler)
    report = await p.test_connection()
    assert report["reachable"] is False


# ---------------------------------------------------------------- image provider

async def test_image_provider_b64():
    payload = base64.b64encode(b"\x89PNG fake").decode()

    def handler(request):
        assert request.url.path == "/v1/images/generations"
        return httpx.Response(200, json={"data": [{"b64_json": payload}]})

    from app.providers.images import OpenAIImagesProvider
    provider = OpenAIImagesProvider("https://api.test/v1", SECRET, "img-model",
                                    client=mock_client(handler))
    data = await provider.generate("a misty inn")
    assert data == b"\x89PNG fake"


async def test_image_provider_url():
    def handler(request):
        if request.url.path == "/v1/images/generations":
            return httpx.Response(200, json={"data": [{"url": "http://files.test/x.png"}]})
        return httpx.Response(200, content=b"url-bytes")

    from app.providers.images import OpenAIImagesProvider
    provider = OpenAIImagesProvider("https://api.test/v1", SECRET, "img-model",
                                    client=mock_client(handler))
    assert await provider.generate("x") == b"url-bytes"


async def test_null_image_provider_raises():
    provider = NullImageProvider()
    with pytest.raises(ImageUnavailableError):
        await provider.generate("x")


def test_factories_respect_configuration():
    assert make_chat_provider({}) is None
    assert make_chat_provider({"llm": {"base_url": "", "model": ""}}) is None
    cfg = {"llm": {"base_url": "https://api.test/v1", "model": "m",
                   "api" + "_key": "***"}}
    provider = make_chat_provider(cfg)
    assert provider is not None
    assert provider.model == "m"
    assert isinstance(make_image_provider({}), NullImageProvider)
    img = make_image_provider({"image": {"base_url": "https://api.test/v1", "model": "img"}})
    assert img.available is True


def test_make_chat_provider_passes_reasoning_effort():
    cfg = {"llm": {"base_url": "https://api.test/v1", "model": "m",
                   "api" + "_key": "***", "reasoning_effort": "low"}}
    provider = make_chat_provider(cfg)
    assert provider is not None
    assert provider.reasoning_effort == "low"