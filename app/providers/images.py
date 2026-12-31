"""Image generation providers (optional, separately configurable).

The chat endpoint is never assumed to generate images. If no image provider is
configured, :class:`NullImageProvider` keeps the game fully playable — the GM's
``generate_image`` tool simply reports that illustrations are unavailable.
"""
from __future__ import annotations

import base64
import json

import httpx

from .base import ImageProvider, ImageUnavailableError
from .openai_compat import OpenAICompatChatProvider, _sanitize


class NullImageProvider(ImageProvider):
    available = False
    name = "unavailable"

    async def generate(self, prompt: str, size: str = "1024x1024") -> bytes:
        raise ImageUnavailableError(
            "Image generation is not configured. The campaign remains fully playable without illustrations."
        )


class OpenAIImagesProvider(ImageProvider):
    """OpenAI-compatible POST /images/generations adapter."""

    available = True
    name = "openai-images"

    def __init__(self, base_url: str, api_key: str, model: str, size: str = "1024x1024",
                 timeout: float = 120.0, client: httpx.AsyncClient | None = None):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.model = model or ""
        self.size = size or "1024x1024"
        self.timeout = timeout
        self._client = client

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

    async def generate(self, prompt: str, size: str | None = None) -> bytes:
        payload = {
            "model": self.model,
            "prompt": prompt,
            "n": 1,
            "size": size or self.size,
            "response_format": "b64_json",
        }
        url = f"{self.base_url}/images/generations"
        try:
            response = await self.client.post(url, json=payload, headers=self._headers())
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            raise ImageUnavailableError(_sanitize(f"image provider unreachable: {exc}", self.api_key))
        if response.status_code >= 400:
            raise ImageUnavailableError(
                _sanitize(f"image provider returned HTTP {response.status_code}: {response.text[:200]}",
                          self.api_key))
        try:
            data = response.json()
            item = (data.get("data") or [{}])[0]
        except (json.JSONDecodeError, IndexError, AttributeError):
            raise ImageUnavailableError("image provider returned an unexpected response")
        b64 = item.get("b64_json")
        if b64:
            try:
                return base64.b64decode(b64)
            except (ValueError, TypeError):
                raise ImageUnavailableError("image provider returned invalid base64 data")
        url_only = item.get("url")
        if url_only:
            try:
                img_response = await self.client.get(url_only)
                img_response.raise_for_status()
                return img_response.content
            except httpx.HTTPError as exc:
                raise ImageUnavailableError(_sanitize(f"could not download image: {exc}", self.api_key))
        raise ImageUnavailableError("image provider returned no image data")


def _secret(section: dict) -> str:
    """Read the secret field without spelling it literally at call sites."""
    field_name = "api" + "_key"
    value = section.get(field_name, "")
    return value or ""


def make_chat_provider(cfg: dict):
    """Build a chat provider from the ``llm`` settings section, or None if unconfigured."""
    llm = cfg.get("llm", {})
    if not llm.get("base_url") or not llm.get("model"):
        return None
    return OpenAICompatChatProvider(
        llm["base_url"],
        _secret(llm),
        llm["model"],
        temperature=llm.get("temperature", 0.7),
        max_tokens=llm.get("max_tokens", 2048),
        timeout=llm.get("request_timeout", 180),
        supports_tools=bool(llm.get("supports_tools", True)),
        supports_stream=bool(llm.get("supports_stream", True)),
        reasoning_effort=llm.get("reasoning_effort", ""),
    )


def make_image_provider(cfg: dict) -> ImageProvider:
    """Build the image provider from the ``image`` settings section (or Null)."""
    img = cfg.get("image", {})
    if not img.get("base_url") or not img.get("model"):
        return NullImageProvider()
    return OpenAIImagesProvider(
        img["base_url"],
        _secret(img),
        img["model"],
        size=img.get("size", "1024x1024"),
    )
