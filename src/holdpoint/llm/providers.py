"""Thin provider adapters. Each one turns (system, user, images) into text + token usage.

Nothing here knows about construction. Model IDs always come from the environment.
"""
from __future__ import annotations

import base64
import os
from dataclasses import dataclass

import httpx


@dataclass
class LLMResponse:
    text: str
    tokens_in: int
    tokens_out: int
    model: str
    provider: str


class RetryableError(Exception):
    def __init__(self, msg: str, retry_after: float | None = None):
        super().__init__(msg)
        self.retry_after = retry_after


class FatalProviderError(Exception):
    """Auth, unknown model, bad request: retrying the same provider will not help."""


class Provider:
    name = "base"
    supports_vision = False

    def __init__(self, model_main: str, model_fast: str):
        self.model_main = model_main
        self.model_fast = model_fast or model_main

    def model_for(self, tier: str) -> str:
        return self.model_fast if tier == "fast" else self.model_main

    def generate(self, *, model: str, system: str, user: str, images: list[bytes] | None,
                 json_mode: bool, max_tokens: int, timeout: float) -> LLMResponse:
        raise NotImplementedError


# ------------------------------------------------------------------ Gemini
class GeminiProvider(Provider):
    name = "gemini"
    supports_vision = True

    def __init__(self, model_main: str, model_fast: str):
        super().__init__(model_main, model_fast)
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise FatalProviderError("GEMINI_API_KEY is not set")
        from google import genai

        self.client = genai.Client(api_key=key)

    def generate(self, *, model, system, user, images, json_mode, max_tokens, timeout):
        from google.genai import errors, types

        parts: list = []
        for img in images or []:
            parts.append(types.Part.from_bytes(data=img, mime_type="image/png"))
        parts.append(user)
        cfg = types.GenerateContentConfig(
            system_instruction=system,
            temperature=0,
            max_output_tokens=max_tokens,
            response_mime_type="application/json" if json_mode else None,
            http_options=types.HttpOptions(timeout=int(timeout * 1000)),
        )
        try:
            resp = self.client.models.generate_content(model=model, contents=parts, config=cfg)
        except errors.APIError as e:
            code = getattr(e, "code", None) or 0
            if code in (408, 429, 500, 502, 503, 504):
                raise RetryableError(f"gemini {code}: {str(e)[:200]}") from e
            raise FatalProviderError(f"gemini {code}: {str(e)[:300]}") from e
        except (httpx.TimeoutException, httpx.TransportError, TimeoutError) as e:
            raise RetryableError(f"gemini transport: {e}") from e
        um = resp.usage_metadata
        tin = (um.prompt_token_count or 0) if um else 0
        tout = ((um.candidates_token_count or 0) + (getattr(um, "thoughts_token_count", 0) or 0)) if um else 0
        text = resp.text or ""
        return LLMResponse(text=text, tokens_in=tin, tokens_out=tout, model=model, provider=self.name)


# ---------------------------------------------------- OpenAI-compatible APIs
class OpenAICompatProvider(Provider):
    """Groq, OpenRouter, NVIDIA NIM, Mistral, Together, Ollama's /v1 ... anything that speaks chat/completions."""

    name = "openai_compat"

    def __init__(self, model_main: str, model_fast: str, base_url: str | None = None, api_key: str | None = None,
                 vision: bool | None = None):
        super().__init__(model_main, model_fast)
        self.base_url = (base_url or os.environ.get("HOLDPOINT_OPENAI_BASE_URL", "")).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("HOLDPOINT_OPENAI_API_KEY", "")
        if not self.base_url:
            raise FatalProviderError("HOLDPOINT_OPENAI_BASE_URL is not set")
        env_v = os.environ.get("HOLDPOINT_OPENAI_VISION", "0")
        self.supports_vision = vision if vision is not None else env_v.strip() in ("1", "true", "yes")
        self._json_mode_ok = True

    def generate(self, *, model, system, user, images, json_mode, max_tokens, timeout):
        content: list | str
        if images:
            content = [{"type": "text", "text": user}] + [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(i).decode()}}
                for i in images
            ]
        else:
            content = user
        body = {
            "model": model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
        }
        if json_mode and self._json_mode_ok:
            body["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            r = httpx.post(f"{self.base_url}/chat/completions", json=body, headers=headers, timeout=timeout)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise RetryableError(f"{self.name} transport: {e}") from e
        if r.status_code == 400 and "response_format" in r.text and self._json_mode_ok:
            self._json_mode_ok = False
            return self.generate(model=model, system=system, user=user, images=images, json_mode=json_mode,
                                 max_tokens=max_tokens, timeout=timeout)
        if r.status_code in (408, 409, 429, 500, 502, 503, 504):
            ra = r.headers.get("retry-after")
            try:
                ra_f = float(ra) if ra else None
            except ValueError:
                ra_f = None
            raise RetryableError(f"{self.name} {r.status_code}: {r.text[:200]}", ra_f)
        if r.status_code >= 400:
            raise FatalProviderError(f"{self.name} {r.status_code}: {r.text[:300]}")
        data = r.json()
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise RetryableError(f"{self.name}: malformed response envelope") from e
        u = data.get("usage") or {}
        return LLMResponse(text=text, tokens_in=int(u.get("prompt_tokens") or 0),
                           tokens_out=int(u.get("completion_tokens") or 0), model=model, provider=self.name)


class OllamaProvider(OpenAICompatProvider):
    name = "ollama"

    def __init__(self, model_main: str, model_fast: str):
        base = os.environ.get("HOLDPOINT_OLLAMA_BASE_URL", "http://localhost:11434/v1")
        vision = os.environ.get("HOLDPOINT_OLLAMA_VISION", "0").strip() in ("1", "true", "yes")
        super().__init__(model_main, model_fast, base_url=base, api_key="", vision=vision)


PROVIDERS = {"gemini": GeminiProvider, "openai_compat": OpenAICompatProvider, "ollama": OllamaProvider}


def models_for(name: str, primary: bool) -> tuple[str, str]:
    up = name.upper()
    main = os.environ.get(f"HOLDPOINT_{up}_MODEL_MAIN") or (os.environ.get("HOLDPOINT_MODEL_MAIN") if primary else None)
    fast = os.environ.get(f"HOLDPOINT_{up}_MODEL_FAST") or (os.environ.get("HOLDPOINT_MODEL_FAST") if primary else None)
    return main or "", fast or main or ""


def build_chain(provider: str | None = None) -> tuple[list[Provider], list[str]]:
    """Primary provider plus HOLDPOINT_FALLBACKS, skipping any that are not configured."""
    primary = provider or os.environ.get("HOLDPOINT_PROVIDER", "gemini")
    names = [primary] + [n.strip() for n in os.environ.get("HOLDPOINT_FALLBACKS", "").split(",") if n.strip()]
    if provider:  # explicit --provider means exactly that provider (selftest compares them)
        names = [primary]
    chain: list[Provider] = []
    problems: list[str] = []
    for i, n in enumerate(dict.fromkeys(names)):
        cls = PROVIDERS.get(n)
        if not cls:
            problems.append(f"unknown provider '{n}'")
            continue
        main, fast = models_for(n, primary=(i == 0))
        if not main:
            problems.append(f"{n}: no model set (HOLDPOINT_MODEL_MAIN or HOLDPOINT_{n.upper()}_MODEL_MAIN)")
            continue
        try:
            chain.append(cls(main, fast))
        except FatalProviderError as e:
            problems.append(f"{n}: {e}")
    return chain, problems
