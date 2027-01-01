"""Application settings store.

Settings live in ``data/settings.json``. The file contains the LLM API key and
must be treated as a secret: it is never returned in full by the API (only a
masked hint), never written to logs, and never included in error messages.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from .paths import settings_path

DEFAULTS: dict = {
    "llm": {
        "base_url": "",
        "api_key": "",
        "model": "",
        "temperature": 0.7,
        "max_tokens": 2048,
        "reasoning_effort": "",        # thinking/reasoning effort ("" = omit; e.g. low/medium/high)
        "context_budget": 24000,       # tokens we allow ourselves to assemble
        "context_window": 0,           # 0 = auto/unknown; used only for reporting
        "request_timeout": 180,        # seconds per model request
        "supports_tools": True,        # capability overrides (detected/tested by user)
        "supports_stream": True,
    },
    "image": {
        "base_url": "",                # separate OpenAI-compatible image endpoint (optional)
        "api_key": "",
        "model": "",
        "size": "1024x1024",
    },
    "turn": {
        "max_iterations": 8,           # model iterations per turn
        "max_tool_calls": 24,          # total tool calls per turn
        "retry_delay": 2.0,            # seconds before retrying a transient provider error
        "memory_pass": True,           # (legacy — the archivist pass owns memory upkeep since the narrator/archivist split)
    },
    "archivist": {
        "temperature": 0.3,            # low = accurate: the archivist transcribes the story, it never invents
        "max_iterations": 12,          # bounded tool iterations per archivist pass
        "recent_messages": 40,         # transcript tail the archivist reads to integrate + audit
    },
    "context": {
        "recent_messages_min": 8,      # never trim below this many recent messages
        "summarize_after_messages": 24,  # trigger session summarization beyond this
        "response_reserve": 1500,      # tokens reserved for the model's answer + tools
        "retrieved_files_max": 5,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def mask_key(key: str | None) -> str | None:
    """Return a display-safe hint of a secret. Never the secret itself."""
    if not key:
        return None
    if len(key) <= 4:
        return "••••"
    return "••••" + key[-4:]


class SettingsStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else settings_path()
        self._lock = threading.Lock()

    def load(self) -> dict:
        with self._lock:
            if not self.path.exists():
                return json.loads(json.dumps(DEFAULTS))
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return json.loads(json.dumps(DEFAULTS))
            return _deep_merge(DEFAULTS, stored)

    def save(self, cfg: dict) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
            try:
                self.path.chmod(0o600)  # best-effort on Windows; harmless
            except OSError:
                pass

    def update(self, section: str, values: dict) -> dict:
        """Merge *values* into *section*.

        Secret handling for ``api_key``: a missing key leaves the stored value
        untouched; an explicit empty string clears it; any other string sets it.
        """
        if section not in DEFAULTS:
            raise ValueError(f"Unknown settings section: {section}")
        cfg = self.load()
        current = cfg.get(section, {})
        for key, value in values.items():
            if key == "api_key" and value is None:
                continue
            if key == "api_key" and value == "":
                current[key] = ""
                continue
            current[key] = value
        cfg[section] = current
        self.save(cfg)
        return cfg

    def masked_view(self) -> dict:
        """Settings as safe to return to the UI: secrets replaced by hints."""
        cfg = self.load()
        view = json.loads(json.dumps(cfg))
        for section in ("llm", "image"):
            key = view.get(section, {}).get("api_key", "")
            view[section]["api_key_set"] = bool(key)
            view[section]["api_key_masked"] = mask_key(key)
            view[section]["api_key"] = ""
        return view