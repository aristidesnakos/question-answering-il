"""Offline tests: one per required behaviour (brief section 6), on a three-passage corpus.

No network, no dataset file, no real model. The model is the in-process mock server
behind httpx.MockTransport, or a small fake when a test needs exact control.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.llm import (
    ChatClient,
    CircuitBreaker,
    Completion,
    GuardedLLM,
    LLMError,
    MockModelServer,
)
from app.main import create_app
from app.retrieval import BM25Index, Passage
from app.service import QAInputError, build_service

TINY = [
    Passage(
        id="0-0",
        title="Photosynthesis",
        text=(
            "Photosynthesis is the process by which green plants use sunlight to make glucose "
            "from carbon dioxide and water. The process releases oxygen as a by-product. "
            "Chlorophyll in the chloroplasts absorbs the light."
        ),
    ),
    Passage(
        id="0-1",
        title="Mitochondria",
        text=(
            "Mitochondria are organelles that produce most of the chemical energy needed by a cell. "
            "This energy is stored in a molecule called ATP. Mitochondria have their own DNA."
        ),
    ),
    Passage(
        id="1-0",
        title="French Revolution",
        text=(
            "The French Revolution began in 1789 with the storming of the Bastille. "
            "It ended the absolute monarchy of Louis XVI. "
            "The revolution spread ideas of liberty and equality across Europe."
        ),
    ),
]

ON_TOPIC = "Which molecule stores the energy that mitochondria produce?"
OFF_TOPIC = "Who won the 1998 football world cup final?"


def fast_settings(**overrides) -> Settings:
    base = Settings(
        llm_timeout_s=0.05,
        llm_retries=1,
        llm_backoff_s=0.001,
        breaker_failures=3,
        breaker_reset_s=30.0,
        mock_slow_s=2.0,
    )
    return dataclasses.replace(base, **overrides)


def service(mode: str = "ok", **overrides):
    return build_service(TINY, fast_settings(mock_mode=mode, **overrides))


class FakeLLM:
    """Model stand-in with a fixed reply, or an error, and a call counter."""

    def __init__(self, text: str | None = None, error: str | None = None):
        self.text, self.error, self.calls = text, error, 0

    async def complete(self, system: str, user: str) -> Completion:
        self.calls += 1
        if self.error:
            raise LLMError(self.error)
        return Completion(text=self.text or "", provider="fake")


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


# 1
async def test_answer_has_verifiable_citation_to_right_passage():
    svc = service("ok")
    r = await svc.ask(ON_TOPIC)
    assert r["status"] == "answered"
    assert r["citations"], "an answer must carry its source"
    c = r["citations"][0]
    assert c["id"] == 1 and c["passage_id"] == "0-1" and c["title"] == "Mitochondria"
    assert c["text"] == TINY[1].text and isinstance(c["score"], float)
    assert "[1]" in r["answer"]
    claim = r["answer"].replace("[1]", "").strip()
    assert claim and claim in c["text"], "the answer must be checkable against the cited passage"


# 2
@pytest.mark.parametrize("q", ["", "   ", "\n\t  \n"])
async def test_empty_question_rejected(q):
    with pytest.raises(QAInputError) as e:
        await service().ask(q)
    assert e.value.status == 400 and e.value.code == "empty_question"


# 3
async def test_oversized_question_rejected_with_length():
    q = "photosynthesis " * 40  # 600 chars, normalised to 599
    with pytest.raises(QAInputError) as e:
        await service().ask(q)
    assert e.value.status == 413 and e.value.code == "question_too_long"
    assert "599" in e.value.message


# 4
async def test_off_topic_returns_no_answer_without_calling_model():
    spy = FakeLLM(error="would_degrade_if_called")
    svc = build_service(TINY, fast_settings(), llm=spy)
    r = await svc.ask(OFF_TOPIC)
    assert r["status"] == "no_answer"
    assert r["meta"]["reason"] == "low_retrieval_confidence"
    assert r["citations"] == []
    assert spy.calls == 0


async def test_gate_uses_coverage_threshold():
    spy = FakeLLM(error="would_degrade_if_called")
    svc = build_service(TINY, fast_settings(min_score=0.99), llm=spy)
    r = await svc.ask("Did the Bastille absorb sunlight with chlorophyll?")
    assert r["status"] == "no_answer" and spy.calls == 0


def test_unknown_words_count_against_coverage():
    """One corpus word plus words the corpus has never seen: refuse (D8).
    With coverage over known terms only, "europe" alone would give coverage 1.0."""
    q = "What is the population of Europe today?"
    spy = FakeLLM(error="would_degrade_if_called")
    r = asyncio.run(build_service(TINY, fast_settings(), llm=spy).ask(q))
    assert r["status"] == "no_answer" and spy.calls == 0
    old = asyncio.run(build_service(TINY, fast_settings(coverage_counts_unknown=False), llm=spy).ask(q))
    assert old["meta"]["top_coverage"] == 1.0


# 5
async def test_model_error_degrades_to_extractive_cited_answer():
    svc = service("http_503")
    r = await svc.ask(ON_TOPIC)
    assert r["status"] == "degraded"
    assert r["meta"]["degraded_reason"] == "http_503"
    assert r["answer"].endswith("[1]")
    assert r["citations"][0]["passage_id"] == "0-1"
    assert r["answer"].replace("[1]", "").strip() in TINY[1].text


# 6
async def test_slow_model_times_out_and_degrades():
    svc = service("slow")
    r = await svc.ask(ON_TOPIC)
    assert r["status"] == "degraded"
    assert r["meta"]["degraded_reason"] == "timeout"
    assert r["citations"][0]["passage_id"] == "0-1"


# 7
async def test_answer_without_citation_not_trusted():
    r = await service("no_citation").ask(ON_TOPIC)
    assert r["status"] == "degraded"
    assert r["meta"]["degraded_reason"] == "ungrounded_llm_output"
    assert r["answer"].endswith("[1]")


# 8
async def test_citation_to_nonexistent_source_not_trusted():
    r = await service("bad_citation").ask(ON_TOPIC)
    assert r["status"] == "degraded"
    assert r["meta"]["degraded_reason"] == "ungrounded_llm_output"


async def test_invalid_markers_stripped_when_a_valid_one_remains():
    fake = FakeLLM(text="ATP stores the energy [1] and also [9].")
    r = await build_service(TINY, fast_settings(), llm=fake).ask(ON_TOPIC)
    assert r["status"] == "answered"
    assert "[9]" not in r["answer"] and "[1]" in r["answer"]
    assert [c["id"] for c in r["citations"]] == [1]


# 9
async def test_cache_hit_across_case_and_whitespace():
    svc = service("ok")
    first = await svc.ask(ON_TOPIC)
    second = await svc.ask("  " + ON_TOPIC.upper().replace(" ", "   ") + " ")
    assert first["meta"]["cached"] is False and second["meta"]["cached"] is True
    assert second["answer"] == first["answer"]
    assert svc.mock_server.calls == 1


async def test_degraded_answers_not_cached():
    svc = service("http_503", llm_retries=0)
    a = await svc.ask(ON_TOPIC)
    b = await svc.ask(ON_TOPIC)
    assert a["status"] == b["status"] == "degraded"
    assert b["meta"]["cached"] is False
    assert svc.mock_server.calls == 2


async def test_no_answer_is_cached():
    spy = FakeLLM(error="x")
    svc = build_service(TINY, fast_settings(), llm=spy)
    await svc.ask(OFF_TOPIC)
    r = await svc.ask(OFF_TOPIC.lower())
    assert r["status"] == "no_answer" and r["meta"]["cached"] is True


# 10
async def test_breaker_opens_fails_fast_half_opens_and_closes():
    clock = FakeClock()
    inner = FakeLLM(error="http_503")
    breaker = CircuitBreaker(failure_threshold=3, reset_after_s=30.0, clock=clock)
    g = GuardedLLM(inner, timeout_s=1.0, retries=1, backoff_s=0.0, breaker=breaker)

    for _ in range(3):
        with pytest.raises(LLMError):
            await g.complete("s", "u")
    assert inner.calls == 6, "each call is tried 1 + retries times before counting one failure"
    assert breaker.state == "open"

    with pytest.raises(LLMError) as e:
        await g.complete("s", "u")
    assert e.value.reason == "circuit_open" and inner.calls == 6, "open breaker must not call the model"

    clock.advance(29)
    assert breaker.state == "open"
    clock.advance(2)
    assert breaker.state == "half_open"

    # a failing trial re-opens it
    with pytest.raises(LLMError):
        await g.complete("s", "u")
    assert breaker.state == "open"

    clock.advance(31)
    inner.error, inner.text = None, "fine [1]"
    out = await g.complete("s", "u")
    assert out.text == "fine [1]" and breaker.state == "closed"


async def test_breaker_open_degrades_service_with_circuit_open():
    svc = service("http_503", llm_retries=0, breaker_failures=2)
    for _ in range(2):
        await svc.ask(ON_TOPIC)
    calls = svc.mock_server.calls
    r = await svc.ask(ON_TOPIC)
    assert r["status"] == "degraded" and r["meta"]["degraded_reason"] == "circuit_open"
    assert svc.mock_server.calls == calls


# 11
def test_http_contract():
    client = TestClient(create_app(service("ok")))
    assert client.get("/healthz").json() == {"ok": True}
    ready = client.get("/readyz").json()
    assert ready["passages"] == 3 and ready["breaker"] == "closed"

    r = client.post("/ask", json={"question": ON_TOPIC})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"status", "answer", "citations", "request_id", "meta"}
    assert body["status"] == "answered"

    for payload in ({"question": ""}, {"question": "   "}, {}):
        r = client.post("/ask", json=payload)
        assert r.status_code == 400 and r.json()["error"]["code"] == "empty_question"

    r = client.post("/ask", json={"question": "x" * 501})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "question_too_long" and "501" in r.json()["error"]["message"]

    r = client.post("/ask", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 422

    r = client.post("/ask", json={"question": OFF_TOPIC})
    assert r.status_code == 200 and r.json()["status"] == "no_answer"


def test_question_text_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    client = TestClient(create_app(service("ok")))
    secret = "Which molecule stores energy for zebra-unicorn-4471?"
    client.post("/ask", json={"question": secret})
    client.post("/ask", json={"question": "x" * 600 + "zebra-unicorn-4471"})
    logged = " ".join(r.getMessage() + " " + str(r.__dict__) for r in caplog.records)
    assert "request_id" in logged, "requests should still be logged (metadata only)"
    assert "zebra-unicorn-4471" not in logged


# 12
async def test_model_declining_returns_no_answer():
    r = await service("declines").ask(ON_TOPIC)
    assert r["status"] == "no_answer"
    assert r["meta"]["reason"] == "model_declined"
    assert r["citations"] == []


# 13
async def test_each_transport_failure_has_distinct_reason_and_usage_is_recorded():
    reasons = {}
    for mode in ("http_503", "http_429", "malformed_json", "empty_choices"):
        r = await service(mode).ask(ON_TOPIC)
        assert r["status"] == "degraded", mode
        reasons[mode] = r["meta"]["degraded_reason"]
    assert len(set(reasons.values())) == 4, reasons

    ok = await service("ok").ask(ON_TOPIC)
    usage = ok["meta"]["usage"]
    assert usage["prompt_tokens"] > 0 and usage["completion_tokens"] > 0
    assert usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"]


async def test_client_maps_missing_content_to_its_own_reason():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"index": 0, "message": {"role": "assistant"}}]})

    client = ChatClient("http://mock.local/v1", transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError) as e:
        await client.complete("s", "u")
    assert e.value.reason == "missing_content"


def test_retrieval_basics():
    idx = BM25Index(TINY)
    hits = idx.search("When did the storming of the Bastille happen?", top_k=3)
    assert hits[0].passage.id == "1-0" and 0.0 < hits[0].coverage <= 1.0
    assert idx.search(OFF_TOPIC) == []
    assert idx.search("the of and what") == []  # only stopwords


def test_study_page_served_with_labelled_controls():
    client = TestClient(create_app(service("ok")))
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    html = r.text
    assert '<label for="question">' in html and 'id="question"' in html
    assert 'role="status"' in html and 'aria-live="polite"' in html
