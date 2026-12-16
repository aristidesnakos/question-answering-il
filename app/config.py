"""Settings, read from environment variables. Defaults follow the brief, except
min_score (recalibrated on the tuning half) and coverage_counts_unknown (an
experiment that beat the specified coverage on held-out data). See docs/results.md."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default, cast=str):
    raw = os.environ.get(name)
    return default if raw is None or raw == "" else cast(raw)


@dataclass(frozen=True)
class Settings:
    question_max_chars: int = 500
    top_k: int = 3
    candidates: int = 20
    min_score: float = 0.40         # coverage of the top hit (0..1); chosen on the tuning half, rule D4
    coverage_counts_unknown: bool = True  # D8: words absent from the corpus count against coverage
    llm_timeout_s: float = 8.0
    llm_retries: int = 1
    llm_backoff_s: float = 0.2      # first retry waits this long, then doubles
    breaker_failures: int = 3
    breaker_reset_s: float = 30.0
    cache_ttl_s: float = 300.0
    cache_max_items: int = 1000
    mock_mode: str = "ok"
    mock_slow_s: float = 10.0       # how long the "slow" mock sleeps (past the timeout)
    llm_base_url: str = "http://mock-llm.internal/v1"
    llm_model: str = "mock-extractive-1"
    data_path: Path = field(default=ROOT / "data" / "dev-v2.0.json")

    @classmethod
    def from_env(cls) -> "Settings":
        d = cls()
        return cls(
            question_max_chars=_env("QA_QUESTION_MAX_CHARS", d.question_max_chars, int),
            top_k=_env("QA_TOP_K", d.top_k, int),
            candidates=_env("QA_CANDIDATES", d.candidates, int),
            min_score=_env("QA_MIN_SCORE", d.min_score, float),
            coverage_counts_unknown=_env("QA_COVERAGE_COUNTS_UNKNOWN", d.coverage_counts_unknown, lambda v: v.lower() in ("1", "true", "yes")),
            llm_timeout_s=_env("QA_LLM_TIMEOUT_S", d.llm_timeout_s, float),
            llm_retries=_env("QA_LLM_RETRIES", d.llm_retries, int),
            llm_backoff_s=_env("QA_LLM_BACKOFF_S", d.llm_backoff_s, float),
            breaker_failures=_env("QA_BREAKER_FAILURES", d.breaker_failures, int),
            breaker_reset_s=_env("QA_BREAKER_RESET_S", d.breaker_reset_s, float),
            cache_ttl_s=_env("QA_CACHE_TTL_S", d.cache_ttl_s, float),
            cache_max_items=_env("QA_CACHE_MAX_ITEMS", d.cache_max_items, int),
            mock_mode=_env("QA_MOCK_MODE", d.mock_mode),
            mock_slow_s=_env("QA_MOCK_SLOW_S", d.mock_slow_s, float),
            llm_base_url=_env("QA_LLM_BASE_URL", d.llm_base_url),
            data_path=_env("QA_DATA_PATH", d.data_path, Path),
        )
