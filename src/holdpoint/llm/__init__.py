"""Model client. It asks for JSON, checks it against a schema, and retries once with a repair prompt if it
doesn't fit. It also handles backoff, falling back to another provider, rate limits, a cap on total calls,
a per-run journal so runs can resume, and a local cache for development."""
from __future__ import annotations

import hashlib
import json
import random
import re
import threading
import time
from collections import deque
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from ..config import cache_dir, cache_enabled, settings
from ..run import Run
from .providers import FatalProviderError, LLMResponse, Provider, RetryableError, build_chain

T = TypeVar("T", bound=BaseModel)


class BudgetExhausted(Exception):
    pass


class NoProvider(Exception):
    pass


class RateLimiter:
    """Sliding 60-second window on requests and tokens, per provider, shared across runs in-process."""

    _instances: dict[str, "RateLimiter"] = {}
    _guard = threading.Lock()

    def __init__(self, rpm: int, tpm: int):
        self.rpm, self.tpm = rpm, tpm
        self.events: deque[tuple[float, int]] = deque()
        self.lock = threading.Lock()

    @classmethod
    def for_provider(cls, name: str) -> "RateLimiter":
        with cls._guard:
            if name not in cls._instances:
                lim = settings().get("rate_limits", {}).get(name, {"rpm": 10, "tpm": 100000})
                cls._instances[name] = cls(int(lim["rpm"]), int(lim["tpm"]))
            return cls._instances[name]

    def acquire(self, est_tokens: int) -> float:
        waited = 0.0
        est = min(est_tokens, self.tpm)
        while True:
            with self.lock:
                now = time.time()
                while self.events and now - self.events[0][0] > 60:
                    self.events.popleft()
                used = sum(t for _, t in self.events)
                if len(self.events) < self.rpm and used + est <= self.tpm:
                    self.events.append((now, est))
                    return waited
                wait = 60 - (now - self.events[0][0]) + 0.05 if self.events else 1.0
            wait = max(0.2, min(wait, 30.0))
            time.sleep(wait)
            waited += wait


def _extract_json(text: str) -> Any:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    start = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise ValueError("no JSON object in response")
    depth, in_str, esc = 0, False, False
    open_ch = t[start]
    close_ch = "}" if open_ch == "{" else "]"
    for i in range(start, len(t)):
        c = t[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return json.loads(t[start : i + 1])
    raise ValueError("unterminated JSON in response")


def _schema_hint(model: type[BaseModel]) -> str:
    return json.dumps(model.model_json_schema(), separators=(",", ":"))


class LLMClient:
    def __init__(self, run: Run, provider: str | None = None):
        self.run = run
        self.chain, self.problems = build_chain(provider)
        self.max_calls = int(settings()["run"]["max_calls"])
        ref = settings()["price_reference"]
        self.price_in, self.price_out, self.price_note = ref["input_per_mtok"], ref["output_per_mtok"], ref["note"]
        self.run.metrics.list_price_reference_note = self.price_note
        if self.problems:
            run.audit("provider_config", problems=self.problems)

    @property
    def available(self) -> bool:
        return bool(self.chain)

    @property
    def supports_vision(self) -> bool:
        return any(p.supports_vision for p in self.chain)

    def describe(self) -> str:
        return ", ".join(f"{p.name}:{p.model_main}/{p.model_fast}" for p in self.chain) or "none"
    def json_call(self, *, task: str, system: str, user: str, schema: type[T], tier: str = "main",
                  images: list[bytes] | None = None, max_tokens: int = 8192, vision_only: bool = False) -> tuple[T | None, str | None]:
        """Returns (validated object, None) or (None, reason). Never invents a field."""
        if not self.chain:
            return None, "no LLM provider configured: " + "; ".join(self.problems)
        chain = [p for p in self.chain if p.supports_vision] if (images or vision_only) else self.chain
        if not chain:
            return None, "no configured provider accepts images"
        img_hash = [hashlib.sha256(i).hexdigest()[:16] for i in images or []]
        prompt_user = (
            f"{user}\n\nReturn ONLY one JSON object that validates against this JSON Schema. "
            f"No prose, no markdown fences.\nSCHEMA: {_schema_hint(schema)}"
        )
        jkey = hashlib.sha256(json.dumps([task, tier, system, prompt_user, img_hash]).encode()).hexdigest()[:32]

        # Check the run journal first (for resume), then the dev cache.
        hit = self.run.journal_get(jkey)
        if hit is None and cache_enabled():
            p0 = chain[0]
            ck = hashlib.sha256(f"{p0.name}|{p0.model_for(tier)}|{jkey}".encode()).hexdigest()[:32]
            cp = cache_dir() / f"{ck}.json"
            if cp.exists():
                hit = json.loads(cp.read_text(encoding="utf-8"))
                hit["from"] = "cache"
        if hit is not None:
            try:
                obj = schema.model_validate(hit["data"])
                self.run.metrics.cache_hits += 1
                self._add_model(hit.get("provider", "?"), hit.get("model", "?"))
                self.run.audit("llm_call", task=task, source=hit.get("from", "journal"), provider=hit.get("provider"), model=hit.get("model"))
                if hit.get("from") == "cache":
                    self.run.journal_put(jkey, {k: v for k, v in hit.items() if k != "from"})
                return obj, None
            except ValidationError:
                pass

        errors: list[str] = []
        for pi, prov in enumerate(chain):
            if pi > 0:
                self.run.metrics.failovers += 1
                self.run.audit("llm_failover", task=task, to=prov.name, after=errors[-1:] or [])
            model = prov.model_for(tier)
            obj, err = self._call_provider(prov, model, task, system, prompt_user, schema, images, max_tokens)
            if obj is not None:
                record = {"data": obj.model_dump(mode="json"), "provider": prov.name, "model": model}
                self.run.journal_put(jkey, record)
                if cache_enabled():
                    cache_dir().mkdir(parents=True, exist_ok=True)
                    ck = hashlib.sha256(f"{prov.name}|{model}|{jkey}".encode()).hexdigest()[:32]
                    (cache_dir() / f"{ck}.json").write_text(json.dumps(record), encoding="utf-8")
                return obj, None
            errors.append(f"{prov.name}: {err}")
            if isinstance(err, str) and err.startswith("budget"):
                break
        return None, " | ".join(errors)

    def _call_provider(self, prov: Provider, model: str, task: str, system: str, user: str,
                       schema: type[T], images, max_tokens: int) -> tuple[T | None, str | None]:
        limiter = RateLimiter.for_provider(prov.name)
        messages_user = user
        repaired = False
        attempt = 0
        while True:
            if self.run.metrics.calls >= self.max_calls:
                self.run.audit("budget_exhausted", task=task, max_calls=self.max_calls)
                return None, f"budget exhausted ({self.max_calls} calls)"
            est = (len(system) + len(messages_user)) // 4 + max_tokens // 4
            self.run.metrics.rate_limit_waits_s += limiter.acquire(est)
            t0 = time.time()
            self.run.metrics.calls += 1
            try:
                resp: LLMResponse = prov.generate(model=model, system=system, user=messages_user, images=images,
                                                  json_mode=True, max_tokens=max_tokens, timeout=120)
            except RetryableError as e:
                attempt += 1
                self.run.metrics.retries += 1
                self.run.audit("llm_retry", task=task, provider=prov.name, model=model, attempt=attempt, error=str(e)[:200])
                if attempt >= 4:
                    return None, f"gave up after {attempt} retries: {str(e)[:120]}"
                delay = e.retry_after if e.retry_after else min(60.0, 2.0 ** attempt) * (0.75 + random.random() * 0.5)
                time.sleep(min(delay, 60.0))
                continue
            except FatalProviderError as e:
                self.run.audit("llm_error", task=task, provider=prov.name, model=model, error=str(e)[:300])
                return None, str(e)[:200]
            except Exception as e:  # unknown SDK failure: treat as retryable once
                attempt += 1
                self.run.metrics.retries += 1
                self.run.audit("llm_retry", task=task, provider=prov.name, model=model, attempt=attempt, error=repr(e)[:200])
                if attempt >= 2:
                    return None, repr(e)[:200]
                time.sleep(2.0)
                continue
            self.run.metrics.tokens_in += resp.tokens_in
            self.run.metrics.tokens_out += resp.tokens_out
            self.run.metrics.list_price_reference_usd = round(
                self.run.metrics.tokens_in / 1e6 * self.price_in + self.run.metrics.tokens_out / 1e6 * self.price_out, 6)
            self._add_model(prov.name, model)
            try:
                data = _extract_json(resp.text)
                if isinstance(data, list):
                    # some models return a bare list for single-list schemas
                    fields = list(schema.model_fields)
                    data = {fields[0]: data} if fields else data
                obj = schema.model_validate(data)
                self.run.audit("llm_call", task=task, provider=prov.name, model=model, tokens_in=resp.tokens_in,
                               tokens_out=resp.tokens_out, seconds=round(time.time() - t0, 2), ok=True, repaired=repaired)
                return obj, None
            except (ValueError, ValidationError) as e:
                self.run.audit("llm_malformed", task=task, provider=prov.name, model=model, error=str(e)[:300], repaired=repaired)
                if repaired:
                    return None, f"malformed output after one repair: {str(e)[:120]}"
                repaired = True
                messages_user = (
                    f"{user}\n\nYour previous answer did not validate: {str(e)[:600]}\n"
                    f"Previous answer (first 1500 chars): {resp.text[:1500]}\nReturn corrected JSON only."
                )

    def _add_model(self, provider: str, model: str) -> None:
        tag = f"{provider}:{model}"
        if tag not in self.run.metrics.models:
            self.run.metrics.models.append(tag)
