"""Shared test fakes: scripted chat providers (no network, no API credits)."""
from __future__ import annotations

from app.providers.base import ChatResult, ProviderError, ToolCall  # noqa: F401


class ScriptedProvider:
    """Returns canned results in order; raises whatever exceptions are scripted."""

    supports_tools = True
    supports_stream = True
    model = "scripted-gm"

    def __init__(self, results):
        self.results = list(results)
        self.calls = []
        self.last_tools = "unset"

    def _next(self, messages, kind):
        self.calls.append({"kind": kind,
                           "messages": [dict(m) for m in messages],
                           "n_messages": len(messages)})
        if not self.results:
            raise AssertionError("ScriptedProvider ran out of scripted results")
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def chat(self, messages, tools=None, **kw):
        self.last_tools = tools
        return self._next(messages, "chat")

    async def stream_chat(self, messages, tools=None, on_delta=None,
                          should_cancel=None, **kw):
        self.last_tools = tools
        result = self._next(messages, "stream")
        if result.content and on_delta:
            on_delta(result.content)
        return result

    async def test_connection(self):
        return {"reachable": True, "models": [self.model], "model_present": True}


class EventCollector:
    """Async emit callback that records events for assertions."""

    def __init__(self):
        self.events = []

    async def __call__(self, event: dict):
        self.events.append(event)

    def of(self, name: str) -> list[dict]:
        return [e["data"] for e in self.events if e["event"] == name]