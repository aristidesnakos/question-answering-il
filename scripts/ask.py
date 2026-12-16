"""Ask questions from the terminal, in-process (no server needed).

    python scripts/ask.py "When was the British East India Company established?"
    python scripts/ask.py --mode http_503 "When was the British East India Company established?"
    python scripts/ask.py --json "..."
    python scripts/ask.py --demo all        # every interview behaviour, about 10 s
    python scripts/ask.py --demo modes|breaker|cache|input|offtopic

The model is a mock (an in-process fake chat server). No real model is called.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import sys
import textwrap
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.llm import MODES  # noqa: E402
from app.retrieval import load_squad  # noqa: E402
from app.service import QAInputError, QAService, build_service  # noqa: E402

Q = "When was the British East India Company established?"
NONSENSE = "How do I tune the carburettor on a 1972 Vespa scooter?"


def show(r: dict, full: bool = True) -> None:
    m = r["meta"]
    why = m.get("reason") or m.get("degraded_reason") or ""
    print(f"  status: {r['status']}" + (f"  ({why})" if why else "") + f"  cached={m.get('cached')}  {m.get('latency_ms')} ms")
    if r["answer"]:
        print(textwrap.fill(r["answer"], 96, initial_indent="  answer: ", subsequent_indent="          "))
    if full:
        for c in r["citations"]:
            print(f"  [{c['id']}] {c['title']} (passage {c['passage_id']}, bm25 {c['score']})")
            print(textwrap.indent(textwrap.fill(c["text"], 84), "      "))
        if m.get("usage"):
            print(f"  usage: {m['usage']}")


async def ask(svc: QAService, q: str, full: bool = True, as_json: bool = False) -> dict | None:
    try:
        r = await svc.ask(q)
    except QAInputError as e:
        print(f"  error {e.status} {e.code}: {e.message}")
        return None
    if as_json:
        print(json.dumps(r, indent=2))
    else:
        show(r, full)
    return r


async def demo(passages, base: Settings, which: str) -> None:
    def svc(**kw) -> QAService:
        return build_service(passages, dataclasses.replace(base, **kw), index=index)

    index = build_service(passages, base).index

    if which in ("all", "answer"):
        print(f"\n== answered question shows its source\n> {Q}")
        await ask(svc(), Q)

    if which in ("all", "offtopic"):
        print(f"\n== nonsense question: no_answer, model never called\n> {NONSENSE}")
        s = svc()
        await ask(s, NONSENSE)
        print(f"  mock model calls: {s.mock_server.calls}")

    if which in ("all", "modes"):
        print("\n== every mock mode (timeout lowered to 0.3 s so 'slow' is quick)")
        for mode in MODES:
            s = svc(mock_mode=mode, llm_timeout_s=0.3, mock_slow_s=5)
            r = await s.ask(Q)
            m = r["meta"]
            print(f"  {mode:15s} -> {r['status']:9s} {m.get('reason') or m.get('degraded_reason') or '':24s} calls={s.mock_server.calls}")

    if which in ("all", "breaker"):
        print("\n== breaker: opens after 3 failures, fails fast, recovers (reset lowered to 2 s)")
        s = svc(mock_mode="http_503", breaker_reset_s=2.0)
        for i in range(5):
            r = await s.ask(Q)
            print(f"  call {i + 1}: {r['status']} {r['meta']['degraded_reason']:12s} breaker={s.breaker.state} model calls so far={s.mock_server.calls}")
        print("  ...model recovers; waiting 2 s")
        s.mock_server.mode = "ok"
        time.sleep(2.05)
        print(f"  breaker={s.breaker.state}")
        r = await s.ask(Q)
        print(f"  trial call: {r['status']} breaker={s.breaker.state}")

    if which in ("all", "cache"):
        print("\n== same question twice (different case and spacing) hits the cache")
        s = svc()
        for q in (Q, "  " + Q.upper() + "   "):
            print(f"> {q!r}")
            await ask(s, q, full=False)
        print(f"  mock model calls: {s.mock_server.calls}")

    if which in ("all", "input"):
        print("\n== bad input")
        s = svc()
        for q in ("", "   ", "x" * 501):
            print(f"> {q[:20]!r}{'...' if len(q) > 20 else ''} ({len(q)} chars)")
            await ask(s, q)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("question", nargs="?")
    ap.add_argument("--mode", choices=MODES, help="mock model behaviour (default: QA_MOCK_MODE or ok)")
    ap.add_argument("--timeout", type=float, help="model timeout in seconds")
    ap.add_argument("--json", action="store_true", help="print the raw response")
    ap.add_argument("--demo", choices=["all", "answer", "offtopic", "modes", "breaker", "cache", "input"])
    args = ap.parse_args()

    base = Settings.from_env()
    if args.mode:
        base = dataclasses.replace(base, mock_mode=args.mode)
    if args.timeout:
        base = dataclasses.replace(base, llm_timeout_s=args.timeout)
    passages, _ = load_squad(base.data_path)

    if args.demo:
        asyncio.run(demo(passages, base, args.demo))
    elif args.question is not None:
        asyncio.run(ask(build_service(passages, base), args.question, as_json=args.json))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
