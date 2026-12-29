"""Provider interfaces.

The chat model must not be assumed to support image generation, and not every
OpenAI-compatible endpoint behaves identically for tool calls / streaming.
Capabilities are explicit flags; callers degrade gracefully when a feature is
unavailable.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string


@dataclass
class ChatResult:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""
    cancelled: bool = False


class ProviderError(Exception):
    """A provider failure. ``transient`` errors are worth retrying."""

    def __init__(self, message: str, transient: bool = False, status: int | None = None):
        super().__init__(message)
        self.transient = transient
        self.status = status


class ImageUnavailableError(Exception):
    """Raised when no image provider is configured or it failed."""


class ChatProvider:
    """Abstract chat completion provider."""

    supports_tools: bool = True
    supports_stream: bool = True
    model: str = ""

    async def chat(self, messages: list[dict], tools: list[dict] | None = None,
                   max_tokens: int | None = None, temperature: float | None = None) -> ChatResult:
        raise NotImplementedError

    async def stream_chat(self, messages: list[dict], tools: list[dict] | None = None,
                          max_tokens: int | None = None, temperature: float | None = None,
                          on_delta=None, should_cancel=None) -> ChatResult:
        raise NotImplementedError

    async def test_connection(self) -> dict:
        raise NotImplementedError


class ImageProvider:
    """Abstract image generation provider."""

    available: bool = False
    name: str = "unavailable"

    async def generate(self, prompt: str, size: str = "1024x1024") -> bytes:
        raise ImageUnavailableError("No image provider configured")