"""Provider-agnostic LLM client.

Works with any **OpenAI-compatible** endpoint (OpenAI, Groq, Together, Fireworks,
OpenRouter, vLLM, LM Studio, llama.cpp server, Ollama's /v1 shim) using only
``requests`` — no vendor SDK, no lock-in.

    LLM_PROVIDER=openai_compatible
    LLM_BASE_URL=https://api.groq.com/openai/v1
    LLM_MODEL=llama-3.3-70b-versatile
    LLM_API_KEY=...            # GitHub Secret / server env, never in the repo

    # or fully local and free (production writer):
    LLM_PROVIDER=ollama
    LLM_BASE_URL=http://localhost:11434
    LLM_MODEL=gemma4:31b-it-q4_K_M
    LLM_TEMPERATURE=1.0
    LLM_TOP_P=0.95
    LLM_TOP_K=64
    LLM_NUM_CTX=16384

In strict production the writer verifies the exact model through Ollama ``/api/tags``
before writing. If nothing is configured, ``available`` is False and development
callers may fall back to their deterministic offline implementation.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import requests

# The only model allowed to write story text in production.
WRITER_MODEL = "gemma4:31b-it-q4_K_M"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"


@dataclass
class LLMResult:
    text: str
    model: str
    provider: str
    latency_ms: int
    raw: Optional[Dict[str, Any]] = None
    fallback: bool = False

    def json(self) -> Any:
        """Extract the first JSON object/array from the answer."""
        return extract_json(self.text)


class LLMError(RuntimeError):
    pass


def strip_thinking_tags(text: str) -> str:
    """Remove Gemma/Ollama reasoning channels before parsing structured output."""
    if not text:
        return ""
    cleaned = re.sub(
        r"<\|channel\|?>\s*thought.*?(?=<\|/channel\|?>|<\|channel\|?>|$)",
        "",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    cleaned = re.sub(
        r"<\|channel\|?>.*?<\|/channel\|?>", "", cleaned, flags=re.DOTALL | re.IGNORECASE
    )
    cleaned = re.sub(
        r"<think(?:ing)?>.*?</think(?:ing)?>", "", cleaned, flags=re.DOTALL | re.IGNORECASE
    )
    cleaned = re.sub(r"<\|[^|>]+\|>", "", cleaned)
    return cleaned.strip()


def extract_json(text: str) -> Any:
    """LLMs wrap JSON in prose or fences; pull out the first valid structure."""
    if not text:
        return None
    text = strip_thinking_tags(text)
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    candidates.append(text)
    for candidate in candidates:
        candidate = candidate.strip()
        spans = []
        for order, (opener, closer) in enumerate((("{", "}"), ("[", "]"))):
            start = candidate.find(opener)
            end = candidate.rfind(closer)
            if start != -1 and end > start:
                spans.append((start, order, candidate[start : end + 1]))
        for _, _, snippet in sorted(spans):
            try:
                return json.loads(snippet)
            except Exception:
                continue
    return None


RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
_NETWORK_ERRORS = tuple(
    getattr(requests.exceptions, name)
    for name in ("Timeout", "ConnectionError", "ChunkedEncodingError")
    if hasattr(requests.exceptions, name)
)


def http_status_of(error: BaseException) -> Optional[int]:
    return getattr(getattr(error, "response", None), "status_code", None)


def is_retryable_error(error: BaseException) -> bool:
    """A 4xx that will never succeed must not be retried: it costs money and time."""
    status = http_status_of(error)
    if status is not None:
        return status in RETRYABLE_STATUS or status >= 500
    return isinstance(error, _NETWORK_ERRORS)


class LLMClient:
    def __init__(self) -> None:
        self.provider = os.getenv("LLM_PROVIDER", "").strip().lower()
        self.base_url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
        self.model = os.getenv("LLM_MODEL", "").strip()
        self.api_key = os.getenv("LLM_API_KEY", "").strip() or os.getenv("HF_TOKEN", "").strip()
        self.timeout = float(os.getenv("LLM_TIMEOUT", "120"))
        self.max_retries = int(os.getenv("LLM_MAX_RETRIES", "2"))
        self.retry_base = max(0.0, float(os.getenv("LLM_RETRY_BASE_SECONDS", "1.5")))
        self.temperature = float(os.getenv("LLM_TEMPERATURE", "1.0"))
        self.top_p = float(os.getenv("LLM_TOP_P", "0.95"))
        self.top_k = int(os.getenv("LLM_TOP_K", "64"))
        self.num_ctx = int(os.getenv("LLM_NUM_CTX", "16384"))
        think_env = os.getenv("LLM_THINK", "").strip().lower()
        self.think = None if not think_env else think_env in {"1", "true", "yes", "on"}

        if self.provider in ("hf", "huggingface", "hf_router"):
            self.provider = "huggingface"
            self.base_url = self.base_url or "https://router.huggingface.co/v1"

        if not self.provider:
            # Sensible defaults so a single env var is enough in practice.
            if self.base_url and "11434" in self.base_url:
                self.provider = "ollama"
            elif self.base_url and "huggingface" in self.base_url:
                self.provider = "huggingface"
            elif self.base_url and self.api_key:
                self.provider = "openai_compatible"

        if self.provider == "ollama":
            self.base_url = self.base_url or DEFAULT_OLLAMA_BASE_URL
            self.model = self.model or WRITER_MODEL

    def _backoff_seconds(self, attempt: int, error: BaseException) -> float:
        """Exponential-ish backoff that honours a provider ``Retry-After``."""
        response = getattr(error, "response", None)
        retry_after = None
        if response is not None:
            try:
                retry_after = float(response.headers.get("Retry-After"))
            except (TypeError, ValueError):
                retry_after = None
        base = self.retry_base * (attempt + 1)
        if retry_after is not None:
            base = max(base, min(retry_after, 30.0))
        return base

    def _should_retry(self, attempt: int, error: BaseException) -> bool:
        return attempt < self.max_retries and is_retryable_error(error)

    @staticmethod
    def _describe(error: Optional[BaseException]) -> str:
        status = http_status_of(error) if error else None
        return f"HTTP {status}: {error}" if status else str(error)

    # ------------------------------------------------------------------ status
    @property
    def available(self) -> bool:
        if self.provider == "ollama":
            return bool(self.base_url and self.model)
        if self.provider in ("openai_compatible", "huggingface"):
            return bool(self.base_url and self.model and self.api_key)
        return False

    def status(self) -> Dict[str, Any]:
        return {
            "provider": self.provider or None,
            "model": self.model or None,
            "base_url": self.base_url or None,
            "has_api_key": bool(self.api_key),
            "available": self.available,
            "writer_model": WRITER_MODEL,
            "is_writer_model": self.model == WRITER_MODEL,
            "temperature": self.temperature,
            "top_p": self.top_p,
            "top_k": self.top_k,
            "num_ctx": self.num_ctx,
            "think": self.think,
            "hint": (
                "Production story writing requires LLM_PROVIDER=ollama and "
                f"LLM_MODEL={WRITER_MODEL}. Without it, strict mode refuses to write."
            ),
            "hf_token_present": bool(os.getenv("HF_TOKEN", "").strip()),
        }

    # --------------------------------------------------------- model lock
    def list_models(self) -> List[str]:
        """List installed Ollama models from the native ``/api/tags`` endpoint."""
        if self.provider != "ollama":
            return []
        # B113 is narrowly waived because the timeout is hard-capped and regression-tested.
        response = requests.get(f"{self.base_url}/api/tags", timeout=min(self.timeout, 15))  # nosec B113
        response.raise_for_status()
        data = response.json()
        return [
            str(item.get("name") or item.get("model") or "")
            for item in data.get("models", [])
            if item
        ]

    def require_writer_model(self) -> None:
        """Fail loudly unless Ollama is serving the exact production writer model."""
        if self.provider != "ollama":
            raise LLMError(
                f"strict production requires LLM_PROVIDER=ollama, got '{self.provider or 'unset'}'"
            )
        if self.model != WRITER_MODEL:
            raise LLMError(
                f"strict production requires LLM_MODEL={WRITER_MODEL}, got '{self.model or 'unset'}'"
            )
        try:
            models = self.list_models()
        except Exception as exc:
            raise LLMError(
                f"cannot verify {WRITER_MODEL} via {self.base_url}/api/tags: {exc}"
            ) from exc
        if WRITER_MODEL not in models:
            raise LLMError(
                f"{WRITER_MODEL} is not installed in Ollama; available: "
                f"{', '.join(models) if models else '(none)'}"
            )

    # ------------------------------------------------------------------- calls
    def complete(
        self,
        system: str,
        user: str,
        temperature: Optional[float] = None,
        max_tokens: int = 3000,
        json_mode: bool = False,
        num_ctx: Optional[int] = None,
        think: Optional[bool] = None,
        top_p: Optional[float] = None,
        top_k: Optional[int] = None,
    ) -> LLMResult:
        if not self.available:
            raise LLMError("LLM is not configured (see LLM_* environment variables)")

        started = time.time()
        last_error: Optional[Exception] = None

        for attempt in range(self.max_retries + 1):
            try:
                if self.provider == "ollama":
                    text, raw = self._call_ollama(
                        system, user, temperature, max_tokens, json_mode,
                        num_ctx=num_ctx, think=think, top_p=top_p, top_k=top_k,
                    )
                else:
                    text, raw = self._call_openai(
                        system, user, temperature, max_tokens, json_mode, top_p=top_p
                    )
                return LLMResult(
                    text=text,
                    model=self.model,
                    provider=self.provider,
                    latency_ms=int((time.time() - started) * 1000),
                    raw=raw,
                )
            except Exception as exc:  # network / quota / malformed
                last_error = exc
                if not self._should_retry(attempt, exc):
                    break
                time.sleep(self._backoff_seconds(attempt, exc))

        raise LLMError(f"{self.provider} call failed: {self._describe(last_error)}")

    def complete_vision(
        self,
        system: str,
        user: str,
        image_b64: str,
        *,
        max_tokens: int = 1120,
        temperature: float = 0.2,
        num_ctx: int = 4096,
    ) -> LLMResult:
        """Image-first visual review with a deliberately small output budget."""
        if not self.available:
            raise LLMError("LLM is not configured (see LLM_* environment variables)")
        if not image_b64:
            raise LLMError("visual review needs an image")
        image_b64 = image_b64.split(",", 1)[-1] if image_b64.startswith("data:") else image_b64
        started = time.time()
        last_error: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                if self.provider == "ollama":
                    text, raw = self._call_ollama_vision(
                        system, user, image_b64, temperature, max_tokens, num_ctx
                    )
                else:
                    text, raw = self._call_openai_vision(
                        system, user, image_b64, temperature, max_tokens
                    )
                return LLMResult(
                    text=text,
                    model=self.model,
                    provider=self.provider,
                    latency_ms=int((time.time() - started) * 1000),
                    raw=raw,
                )
            except Exception as exc:  # noqa: BLE001 - retry provider failures
                last_error = exc
                if not self._should_retry(attempt, exc):
                    break
                time.sleep(self._backoff_seconds(attempt, exc))
        raise LLMError(f"{self.provider} vision call failed: {self._describe(last_error)}")

    # --------------------------------------------------------------- backends
    def _call_openai(self, system, user, temperature, max_tokens, json_mode, top_p=None):
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": max_tokens,
            "top_p": self.top_p if top_p is None else top_p,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        response = requests.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            data=json.dumps(payload),
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        text = data["choices"][0]["message"]["content"]
        return text, data

    def _call_openai_vision(self, system, user, image_b64, temperature, max_tokens):
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                        },
                        {"type": "text", "text": user},
                    ],
                },
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        response = requests.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            data=json.dumps(payload),
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"], data

    def _call_ollama_vision(self, system, user, image_b64, temperature, max_tokens, num_ctx):
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": (
                        "IMAGE FIRST. Inspect the supplied image before reading this text. "
                        + user
                    ),
                    "images": [image_b64],
                },
            ],
            "stream": False,
            "format": "json",
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "top_p": 0.9,
                "top_k": 32,
                "num_ctx": num_ctx,
            },
        }
        response = requests.post(
            f"{self.base_url}/api/chat",
            data=json.dumps(payload),
            headers={"Content-Type": "application/json"},
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        message = data.get("message", {})
        content = message.get("content", "")
        if not content:
            content = message.get("thinking", "")
        return content, data

    def _call_ollama(
        self, system, user, temperature, max_tokens, json_mode,
        num_ctx=None, think=None, top_p=None, top_k=None,
    ):
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": {
                "temperature": self.temperature if temperature is None else temperature,
                "num_predict": max_tokens,
                "top_p": self.top_p if top_p is None else top_p,
                "top_k": self.top_k if top_k is None else top_k,
                "num_ctx": self.num_ctx if num_ctx is None else num_ctx,
            },
        }
        # Never combine an explicit think=false with a JSON schema in Ollama.
        # The writer uses free-form drafts and plain JSON extraction instead.
        if think is not None:
            payload["think"] = think
        elif self.think is not None:
            payload["think"] = self.think
        if json_mode:
            payload["format"] = "json"

        response = requests.post(
            f"{self.base_url}/api/chat", data=json.dumps(payload),
            headers={"Content-Type": "application/json"}, timeout=self.timeout,
        )
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            body = getattr(response, "text", "")[:600]
            raise LLMError(
                f"ollama HTTP error: {body} "
                f"(system_chars={len(system)}, user_chars={len(user)}, "
                f"num_ctx={payload['options']['num_ctx']}, max_tokens={max_tokens})"
            ) from exc
        data = response.json()
        message = data.get("message", {})
        content = message.get("content", "")
        if not content:
            content = message.get("thinking", "")
        return content, data


def get_llm() -> LLMClient:
    return LLMClient()


def _split_sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?؟])\s+", text or "") if s.strip()]
