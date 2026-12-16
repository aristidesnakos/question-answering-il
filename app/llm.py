"""Model layer: interface, OpenAI-style chat client, in-process mock model server,
and the guard (timeout, bounded retry, circuit breaker).

No real model is called anywhere in this project. The chat client always talks to
MockModelServer through httpx.MockTransport. Pointing llm_base_url at a real
OpenAI-compatible server would be a configuration change plus a real transport;
that was never tried.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Protocol

import httpx

from app.retrieval import best_sentence


@dataclass(frozen=True)
class Completion:
    text: str
    provider: str
    usage: dict = field(default_factory=dict)


class LLMError(Exception):
    """Every model-side problem becomes one of these, with a short machine-readable reason."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason

    def __str__(self) -> str:
        return self.reason


class LLM(Protocol):
    async def complete(self, system: str, user: str) -> Completion: ...


# ------------------------------------------------------------------ mock model server
MODES = ("ok", "declines", "no_citation", "bad_citation", "slow",
         "http_503", "http_429", "malformed_json", "empty_choices")

_PASSAGE_HEADER = re.compile(r"^\[(\d+)\] .*$", re.M)


def parse_prompt(user: str) -> tuple[list[str], str]:
    """Recover passage texts and the question from the user message built by the service."""
    context, _, question = user.partition("\n\nQuestion: ")
    context = context.removeprefix("Context:\n")
    parts = _PASSAGE_HEADER.split(context)  # ['', '1', '\ntext\n\n', '2', ...]
    texts = [parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)]
    return texts, question.strip()


def _approx_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 4))  # rough rule of thumb; no tokenizer is used


class MockModelServer:
    """Plays an OpenAI-style /chat/completions endpoint. Not a model: it picks a sentence."""

    def __init__(self, mode: str = "ok", slow_s: float = 10.0):
        if mode not in MODES:
            raise ValueError(f"unknown mock mode {mode!r}; choose one of {MODES}")
        self.mode, self.slow_s, self.calls = mode, slow_s, 0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        mode = self.mode
        if mode == "http_503":
            return httpx.Response(503, json={"error": {"message": "model overloaded", "type": "server_error"}})
        if mode == "http_429":
            return httpx.Response(429, headers={"retry-after": "1"}, json={"error": {"message": "rate limited", "type": "rate_limit"}})
        if mode == "malformed_json":
            return httpx.Response(200, content=b'{"id": "chatcmpl-x", "choices": [', headers={"content-type": "application/json"})
        if mode == "slow":
            await asyncio.sleep(self.slow_s)

        body = json.loads(request.content)
        user = next(m["content"] for m in reversed(body["messages"]) if m["role"] == "user")
        prompt_text = "".join(m["content"] for m in body["messages"])
        passages, question = parse_prompt(user)
        sentence = best_sentence(passages[0], question) if passages else ""

        if mode == "empty_choices":
            return httpx.Response(200, json={"id": "chatcmpl-x", "object": "chat.completion", "choices": []})
        if mode == "declines" or not sentence:
            content = "NO_ANSWER"
        elif mode == "no_citation":
            content = sentence
        elif mode == "bad_citation":
            content = f"{sentence} [{len(passages) + 5}]"
        else:  # ok, slow
            content = f"{sentence} [1]"

        pt, ct = _approx_tokens(prompt_text), _approx_tokens(content)
        return httpx.Response(200, json={
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model", "mock-extractive-1"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
        })


# ------------------------------------------------------------------ chat client
class ChatClient:
    """OpenAI-style chat completions client. Turns every failure into LLMError."""

    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None,
                 model: str = "mock-extractive-1", timeout_s: float = 60.0):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self._client = httpx.AsyncClient(transport=transport, timeout=timeout_s)

    async def complete(self, system: str, user: str) -> Completion:
        payload = {"model": self.model, "temperature": 0,
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        try:
            r = await self._client.post(self.url, json=payload)
        except httpx.TimeoutException:
            raise LLMError("timeout") from None
        except httpx.HTTPError:
            raise LLMError("transport_error") from None
        if not 200 <= r.status_code < 300:
            raise LLMError(f"http_{r.status_code}")
        try:
            data = r.json()
        except ValueError:
            raise LLMError("invalid_json") from None
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices:
            raise LLMError("empty_choices")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise LLMError("missing_content")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        usage = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens") if isinstance(usage.get(k), int)}
        return Completion(text=content, provider=f"chat:{data.get('model', self.model)}", usage=usage)


# ------------------------------------------------------------------ guard
class CircuitBreaker:
    """closed -> open after N consecutive failures -> half_open after reset_after_s
    (one trial call allowed) -> closed on success, open again on failure."""

    def __init__(self, failure_threshold: int = 3, reset_after_s: float = 30.0,
                 clock: Callable[[], float] = time.monotonic):
        self.failure_threshold, self.reset_after_s, self.clock = failure_threshold, reset_after_s, clock
        self.failures = 0
        self._opened_at: float | None = None
        self._trial_in_flight = False

    @property
    def state(self) -> str:
        if self._opened_at is None:
            return "closed"
        return "half_open" if self.clock() - self._opened_at >= self.reset_after_s else "open"

    def allow(self) -> bool:
        state = self.state
        if state == "closed":
            return True
        if state == "half_open" and not self._trial_in_flight:
            self._trial_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        self.failures, self._opened_at, self._trial_in_flight = 0, None, False

    def record_failure(self) -> None:
        if self._trial_in_flight:
            self._trial_in_flight = False
            self._opened_at = self.clock()
            return
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self._opened_at = self.clock()


class GuardedLLM:
    """Timeout per attempt, bounded retry with exponential backoff, circuit breaker.
    The breaker counts one failure per call, after retries are exhausted.
    Worst-case latency is (retries + 1) * timeout_s plus backoff."""

    def __init__(self, inner: LLM, timeout_s: float, retries: int, backoff_s: float, breaker: CircuitBreaker):
        self.inner, self.timeout_s, self.retries, self.backoff_s, self.breaker = inner, timeout_s, retries, backoff_s, breaker

    async def complete(self, system: str, user: str) -> Completion:
        if not self.breaker.allow():
            raise LLMError("circuit_open")
        last = LLMError("unknown")
        for attempt in range(self.retries + 1):
            try:
                out = await asyncio.wait_for(self.inner.complete(system, user), self.timeout_s)
                self.breaker.record_success()
                return out
            except (asyncio.TimeoutError, TimeoutError):
                last = LLMError("timeout")
            except LLMError as e:
                last = e
            except Exception:  # a bug in a client must degrade, not 500
                last = LLMError("client_error")
            if attempt < self.retries:
                await asyncio.sleep(self.backoff_s * (2 ** attempt))
        self.breaker.record_failure()
        raise last
