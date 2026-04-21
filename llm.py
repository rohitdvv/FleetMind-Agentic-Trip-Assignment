"""LLM client wrapper.

Supports three modes, auto-detected from env:

1. Azure OpenAI *v1* endpoint (what Azure AI Foundry / GPT-5.x resources use).
   Set:
     AZURE_OPENAI_API_KEY
     AZURE_OPENAI_ENDPOINT        e.g. https://eastus.api.cognitive.microsoft.com/
     AZURE_OPENAI_DEPLOYMENT      deployment name, passed as the "model"
     AZURE_OPENAI_API_VERSION     optional (unused in v1 mode, kept for logs)

2. Classic OpenAI.
   Set OPENAI_API_KEY (and optional OPENAI_MODEL, default gpt-4o-mini).

3. Stub — no credentials. Every call returns a placeholder so the app still runs.

GPT-5.x quirks handled here:
  - "max_tokens" is renamed to "max_completion_tokens".
  - "temperature" is ignored if the model rejects overrides (falls back to default).
"""
from __future__ import annotations

import os
from typing import Any

from dotenv import load_dotenv

load_dotenv()

_CLIENT: Any = None
MODEL: str = ""
_MODE: str = "stub"
_IS_GPT5: bool = False

try:
    if os.getenv("AZURE_OPENAI_API_KEY") and os.getenv("AZURE_OPENAI_ENDPOINT"):
        from openai import OpenAI
        endpoint = os.getenv("AZURE_OPENAI_ENDPOINT", "").rstrip("/")
        base_url = f"{endpoint}/openai/v1/"
        _CLIENT = OpenAI(
            api_key=os.getenv("AZURE_OPENAI_API_KEY"),
            base_url=base_url,
            default_headers={"api-key": os.getenv("AZURE_OPENAI_API_KEY", "")},
        )
        MODEL = os.getenv("AZURE_OPENAI_DEPLOYMENT", "")
        _MODE = "azure_v1"
        # GPT-5 deployments typically have "gpt5" / "gpt-5" / "51" in the name.
        _IS_GPT5 = any(tag in MODEL.lower() for tag in ("gpt5", "gpt-5", "51"))
    elif os.getenv("OPENAI_API_KEY"):
        from openai import OpenAI
        _CLIENT = OpenAI()
        MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        _MODE = "openai"
        _IS_GPT5 = "gpt-5" in MODEL.lower() or "gpt5" in MODEL.lower()
except Exception:
    _CLIENT = None
    _MODE = "stub"


def have_client() -> bool:
    return _CLIENT is not None and bool(MODEL)


def mode() -> str:
    return _MODE


def chat(messages: list[dict[str, Any]],
         tools: list[dict[str, Any]] | None = None,
         response_format: dict[str, Any] | None = None,
         temperature: float = 0.2,
         max_tokens: int = 1500) -> Any:
    """Single-shot chat completion. Handles GPT-5 parameter quirks transparently."""
    if not have_client():
        return _stub_response("[stub LLM] no API credentials configured")

    kwargs: dict[str, Any] = {"model": MODEL, "messages": messages}

    if _IS_GPT5:
        # GPT-5.x rejects `max_tokens` and non-default `temperature`.
        kwargs["max_completion_tokens"] = max_tokens
    else:
        kwargs["max_tokens"] = max_tokens
        kwargs["temperature"] = temperature

    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    if response_format:
        kwargs["response_format"] = response_format

    return _CLIENT.chat.completions.create(**kwargs)


def text(prompt: str, system: str | None = None, temperature: float = 0.2, max_tokens: int = 600) -> str:
    msgs: list[dict[str, Any]] = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": prompt})
    resp = chat(msgs, temperature=temperature, max_tokens=max_tokens)
    return resp.choices[0].message.content or ""


# ---------- stub response shim ----------

class _StubMsg:
    def __init__(self, t: str):
        self.content = t
        self.tool_calls = None
        self.role = "assistant"


class _StubChoice:
    def __init__(self, t: str):
        self.message = _StubMsg(t)
        self.finish_reason = "stop"


class _StubResp:
    def __init__(self, t: str):
        self.choices = [_StubChoice(t)]


def _stub_response(t: str) -> _StubResp:
    return _StubResp(t)
