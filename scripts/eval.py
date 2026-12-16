"""Evaluation harness.

Measures retrieval, the confidence gate, citation handling and the extractive fallback on
SQuAD 2.0 dev, split by question (seed 0) into a tuning half and a held-out half.
Thresholds are chosen on the tuning half only; headline numbers are from the held-out half.

It does NOT measure a real model's answer quality: the model is a mock.

Usage:
    python scripts/eval.py                 # everything, writes docs/eval_output.json
    python scripts/eval.py --only retrieval
    python scripts/eval.py --footprint-child   (internal: run in a fresh process)
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import random
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.retrieval import BM25Index, load_squad  # noqa: E402

SEED = 0
DATA = ROOT / "data" / "dev-v2.0.json"
ARI = ROOT / "data" / "eval_ari.jsonl"
OUT = ROOT / "docs" / "eval_output.json"
GRID = [round(0.05 * i, 2) for i in range(0, 20)]
KEEP_FLOOR = 0.90  # decisions.md D4, fixed before measuring


# ---------------------------------------------------------------- helpers
def norm(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", s.lower()))


def contains_gold(sentence: str, golds: list[str]) -> bool:
    s = f" {norm(sentence)} "
    return any(g and f" {norm(g)} " in s for g in golds if norm(g))


def split(questions: list[dict]) -> tuple[list[dict], list[dict]]:
    qs = sorted(questions, key=lambda q: q["qid"])
    random.Random(SEED).shuffle(qs)
    half = len(qs) // 2
    return qs[:half], qs[half:]


def percentile(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def r3(x: float) -> float:
    return round(x, 3)


# ---------------------------------------------------------------- metrics
def retrieval(idx: BM25Index, qs: list[dict], rerank: bool) -> dict:
    ans = [q for q in qs if not q["impossible"]]
    hits_at = {1: 0, 3: 0, 10: 0}
    for q in ans:
        ids = [h.passage.id for h in idx.search(q["question"], top_k=10, rerank=rerank)]
        for k in hits_at:
            hits_at[k] += q["passage_id"] in ids[:k]
    return {"n": len(ans), **{f"recall@{k}": r3(v / len(ans)) for k, v in hits_at.items()}}


def gate_features(idx: BM25Index, qs: list[dict], count_unknown: bool = False) -> list[dict]:
    rows = []
    for q in qs:
        hits = idx.search(q["question"], top_k=3, count_unknown=count_unknown)
        cov = hits[0].coverage if hits else 0.0
        if len(hits) >= 2 and hits[0].rank_score > 0:
            gap = (hits[0].rank_score - hits[1].rank_score) / hits[0].rank_score
        else:
            gap = 1.0 if hits else 0.0
        rows.append({"answerable": not q["impossible"], "coverage": cov, "gap": gap})
    return rows


def keep_refuse(rows: list[dict], keep) -> dict:
    a = [r for r in rows if r["answerable"]]
    u = [r for r in rows if not r["answerable"]]
    kept = sum(keep(r) for r in a) / len(a) if a else float("nan")
    refused = sum(not keep(r) for r in u) / len(u) if u else float("nan")
    return {"answerable_kept": r3(kept), "unanswerable_refused": r3(refused),
            "balanced_accuracy": r3((kept + refused) / 2) if a and u else None}


def abstention(tune_rows: list[dict], held_rows: list[dict]) -> dict:
    curve_t = {t: keep_refuse(tune_rows, lambda r, t=t: r["coverage"] >= t) for t in GRID}
    curve_h = {t: keep_refuse(held_rows, lambda r, t=t: r["coverage"] >= t) for t in GRID}
    ok = [t for t in GRID if curve_t[t]["answerable_kept"] >= KEEP_FLOOR]
    chosen = max(ok) if ok else 0.0
    return {"rule": f"highest t with tuning answerable_kept >= {KEEP_FLOOR}",
            "chosen_threshold": chosen,
            "tuning_at_chosen": curve_t[chosen], "held_out_at_chosen": curve_h[chosen],
            "held_out_at_0.4": curve_h[0.4],
            "curve_tuning": {str(t): v for t, v in curve_t.items()},
            "curve_held_out": {str(t): v for t, v in curve_h.items()}}


def gap_experiment(tune_rows: list[dict], held_rows: list[dict], baseline_t: float) -> dict:
    """Pre-registered (predictions.md #10): refuse if coverage < t OR gap < g.
    Pick (t, g) on tuning with the same rule as the baseline; compare on held-out."""
    best = None
    for t in GRID:
        for g in GRID:
            m = keep_refuse(tune_rows, lambda r, t=t, g=g: r["coverage"] >= t and r["gap"] >= g)
            if m["answerable_kept"] >= KEEP_FLOOR and (best is None or m["unanswerable_refused"] > best[2]["unanswerable_refused"]):
                best = (t, g, m)
    t, g, m = best
    base = keep_refuse(held_rows, lambda r: r["coverage"] >= baseline_t)
    held = keep_refuse(held_rows, lambda r: r["coverage"] >= t and r["gap"] >= g)
    # fairer comparison: baseline refusal at the same answerable-kept rate (linear interpolation on the held-out curve)
    curve = sorted((keep_refuse(held_rows, lambda r, t=t: r["coverage"] >= t)["answerable_kept"],
                    keep_refuse(held_rows, lambda r, t=t: r["coverage"] >= t)["unanswerable_refused"]) for t in GRID)
    k = held["answerable_kept"]
    matched = next((r0 + (r1 - r0) * (k - k0) / (k1 - k0) for (k0, r0), (k1, r1) in zip(curve, curve[1:]) if k0 <= k <= k1 and k1 > k0), None)
    return {"chosen": {"coverage_t": t, "gap_g": g}, "tuning": m, "held_out": held,
            "baseline_held_out": base,
            "baseline_refused_at_matched_kept": r3(matched) if matched is not None else None,
            "beats_baseline_at_matched_kept": bool(matched is not None and held["unanswerable_refused"] - matched >= 0.02),
            "beats_baseline_as_first_coded": bool(held["balanced_accuracy"] > base["balanced_accuracy"] and held["answerable_kept"] >= KEEP_FLOOR - 0.02)}


def out_of_corpus(passages, tune: list[dict], held: list[dict]) -> dict:
    """Leave one article out of the index; its answerable held-out questions should be refused.
    Compared for coverage as specified (known terms only) and the count_unknown variant,
    each with its threshold chosen on the tuning half by rule D4 (in-corpus)."""
    full = BM25Index(passages)
    out = {}
    for variant, cu in (("known_terms_only", False), ("count_unknown", True)):
        tr, hr = gate_features(full, tune, cu), gate_features(full, held, cu)
        ok = [t for t in GRID if keep_refuse(tr, lambda r, t=t: r["coverage"] >= t)["answerable_kept"] >= KEEP_FLOOR]
        t = max(ok) if ok else 0.0
        refused = total = 0
        by_article = {}
        for art in sorted({p.id.split("-")[0] for p in passages}, key=int):
            idx = BM25Index([p for p in passages if p.id.split("-")[0] != art])
            qs = [q for q in held if not q["impossible"] and q["passage_id"].split("-")[0] == art]
            rows = gate_features(idx, qs, cu)
            r = sum(row["coverage"] < t for row in rows)
            refused, total = refused + r, total + len(rows)
            by_article[art] = r3(r / len(rows)) if rows else None
        out[variant] = {"threshold": t, "out_of_corpus_n": total, "out_of_corpus_refused": r3(refused / total),
                        "in_corpus_held_out": keep_refuse(hr, lambda r, t=t: r["coverage"] >= t),
                        "refused_by_article_min_max": [min(v for v in by_article.values() if v is not None),
                                                       max(v for v in by_article.values() if v is not None)]}
    a, b = out["known_terms_only"], out["count_unknown"]
    out["keep_variant"] = bool(b["out_of_corpus_refused"] - a["out_of_corpus_refused"] >= 0.10
                               and a["in_corpus_held_out"]["answerable_kept"] - b["in_corpus_held_out"]["answerable_kept"] <= 0.03)
    out["criterion"] = "keep variant if out-of-corpus refusal rises >= 0.10 and in-corpus answerable kept falls <= 0.03 (held-out)"
    return out


def degraded_quality(idx: BM25Index, qs: list[dict]) -> dict:
    from app.service import best_sentence

    n = good = top1 = 0
    for q in qs:
        if q["impossible"]:
            continue
        n += 1
        hits = idx.search(q["question"], top_k=1)
        if not hits or hits[0].passage.id != q["passage_id"]:
            continue
        top1 += 1
        good += contains_gold(best_sentence(hits[0].passage.text, q["question"]), q["answers"])
    return {"answerable": n, "gold_passage_top1": top1,
            "sentence_contains_gold": r3(good / top1) if top1 else None,
            "end_to_end_share": r3(good / n) if n else None}


def citation_validity(passages, qs: list[dict], threshold: float) -> dict:
    from app.service import build_service

    settings = dataclasses.replace(Settings(), mock_mode="ok", min_score=threshold, cache_max_items=0)
    svc = build_service(passages, settings)

    async def run():
        statuses, answered, valid = {}, 0, 0
        for q in qs:
            r = await svc.ask(q["question"])
            statuses[r["status"]] = statuses.get(r["status"], 0) + 1
            if r["status"] != "answered":
                continue
            answered += 1
            retrieved = set(r["meta"]["retrieved_passage_ids"])
            cited_ok = all(c["passage_id"] in retrieved for c in r["citations"])
            markers = {int(m) for m in re.findall(r"\[(\d+)\]", r["answer"])}
            markers_ok = bool(markers) and markers <= {c["id"] for c in r["citations"]}
            valid += cited_ok and markers_ok and bool(r["citations"])
        return statuses, answered, valid

    statuses, answered, valid = asyncio.run(run())
    return {"n": len(qs), "statuses": statuses, "answered": answered,
            "citation_validity": r3(valid / answered) if answered else None}


def ari_set(idx: BM25Index, threshold: float) -> dict:
    from app.service import best_sentence

    if not ARI.exists():
        return {"n": 0, "note": "data/eval_ari.jsonl missing"}
    rows = [json.loads(line) for line in ARI.read_text().splitlines() if line.strip()]
    ans = [r for r in rows if r.get("answerable")]
    res = {"n": len(rows), "answerable": len(ans), "unanswerable": len(rows) - len(ans)}
    if ans:
        for k in (1, 3, 10):
            res[f"recall@{k}"] = r3(sum(r["passage_id"] in [h.passage.id for h in idx.search(r["question"], top_k=k)] for r in ans) / len(ans))
        top1 = [(r, idx.search(r["question"], top_k=1)) for r in ans]
        top1 = [(r, h[0]) for r, h in top1 if h and h[0].passage.id == r["passage_id"]]
        if top1:
            res["sentence_contains_gold"] = r3(sum(contains_gold(best_sentence(h.passage.text, r["question"]), [r.get("gold", "")]) for r, h in top1) / len(top1))
    feats = gate_features(idx, [{"question": r["question"], "impossible": not r.get("answerable")} for r in rows],
                          Settings().coverage_counts_unknown)
    res["abstention_at_chosen"] = keep_refuse(feats, lambda f: f["coverage"] >= threshold)
    res["note"] = "Too small for conclusions; report only."
    return res


# ---------------------------------------------------------------- footprint (fresh process)
def footprint_child() -> None:
    import resource

    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.service import build_service

    def rss() -> float:
        """Peak resident memory of THIS process in MB. On Linux use VmHWM: ru_maxrss survives
        execve, so a child started by a big parent would report the parent's peak."""
        status = Path("/proc/self/status")
        if status.exists():
            for line in status.read_text().splitlines():
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)
    rss_imports = rss()
    passages, questions = load_squad(DATA)
    t0 = time.perf_counter()
    idx = BM25Index(passages)
    build_s = time.perf_counter() - t0
    rss_loaded = rss()
    svc = build_service(passages, dataclasses.replace(Settings(), mock_mode="ok"), index=idx)
    client = TestClient(create_app(svc))
    sample = random.Random(SEED).sample([q["question"] for q in questions], 1000)

    def run() -> tuple[list[float], dict]:
        lat, st = [], {}
        for q in sample:
            t = time.perf_counter()
            r = client.post("/ask", json={"question": q})
            lat.append((time.perf_counter() - t) * 1000)
            body = r.json()
            s = body.get("status", f"http_{r.status_code}")
            st[s] = st.get(s, 0) + 1
            st["cache_hits"] = st.get("cache_hits", 0) + bool(body.get("meta", {}).get("cached"))
        return lat, st

    client.get("/healthz")
    cold, st_cold = run()
    warm, st_warm = run()

    # the same 1,000 questions straight into the service, no HTTP client, fresh cache
    svc2 = build_service(passages, dataclasses.replace(Settings(), mock_mode="ok"), index=idx)

    async def direct():
        out = []
        for _ in range(2):
            lat = []
            for q in sample:
                t = time.perf_counter()
                await svc2.ask(q)
                lat.append((time.perf_counter() - t) * 1000)
            out.append(lat)
        return out

    s_cold, s_warm = asyncio.run(direct())
    noop = []
    for _ in range(1000):
        t = time.perf_counter()
        client.get("/healthz")
        noop.append((time.perf_counter() - t) * 1000)
    print(json.dumps({
        "peak_rss_mb_after_imports": round(rss_imports, 1),
        "peak_rss_mb_after_corpus_and_index": round(rss_loaded, 1),
        "peak_rss_mb_after_2000_requests": round(rss(), 1),
        "index_build_s": round(build_s, 3),
        "requests": len(sample),
        "cold": {"p50_ms": round(percentile(cold, .5), 2), "p95_ms": round(percentile(cold, .95), 2), "statuses": st_cold},
        "warm": {"p50_ms": round(percentile(warm, .5), 2), "p95_ms": round(percentile(warm, .95), 2), "statuses": st_warm},
        "service_only_cold": {"p50_ms": round(percentile(s_cold, .5), 3), "p95_ms": round(percentile(s_cold, .95), 3)},
        "service_only_warm": {"p50_ms": round(percentile(s_warm, .5), 3), "p95_ms": round(percentile(s_warm, .95), 3)},
        "http_client_overhead_healthz": {"p50_ms": round(percentile(noop, .5), 2), "p95_ms": round(percentile(noop, .95), 2)},
        "note": "in-process TestClient, mock mode ok, single client, sequential",
    }))


def footprint() -> dict:
    out = subprocess.run([sys.executable, __file__, "--footprint-child"], capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["retrieval", "abstention", "out_of_corpus", "degraded", "citations", "ari", "footprint"])
    ap.add_argument("--footprint-child", action="store_true")
    args = ap.parse_args()
    if args.footprint_child:
        return footprint_child()

    passages, questions = load_squad(DATA)
    tune, held = split(questions)
    t0 = time.perf_counter()
    idx = BM25Index(passages)
    report: dict = {"seed": SEED, "questions": len(questions), "tuning_n": len(tune), "held_out_n": len(held),
                    "held_out_answerable": sum(not q["impossible"] for q in held),
                    "held_out_unanswerable": sum(q["impossible"] for q in held),
                    "index_build_s": round(time.perf_counter() - t0, 3)}
    want = lambda k: args.only in (None, k)
    threshold = Settings().min_score

    if want("retrieval"):
        report["retrieval_held_out_rerank_on"] = retrieval(idx, held, True)
        report["retrieval_held_out_rerank_off"] = retrieval(idx, held, False)
        report["retrieval_tuning_rerank_on"] = retrieval(idx, tune, True)
    if want("abstention") or want("citations") or want("ari"):
        cu = Settings().coverage_counts_unknown
        tr, hr = gate_features(idx, tune, cu), gate_features(idx, held, cu)
        report["abstention"] = abstention(tr, hr)
        report["abstention"]["coverage_counts_unknown"] = cu
        threshold = report["abstention"]["chosen_threshold"]
        report["gap_experiment"] = gap_experiment(tr, hr, threshold)
    if want("out_of_corpus"):
        report["out_of_corpus"] = out_of_corpus(passages, tune, held)
    if want("degraded"):
        report["degraded_quality_held_out"] = degraded_quality(idx, held)
    if want("citations"):
        report["citations_held_out"] = citation_validity(passages, held, threshold)
    if want("ari"):
        report["ari_set"] = ari_set(idx, threshold)
    if want("footprint"):
        report["footprint"] = footprint()

    text = json.dumps(report, indent=2)
    if args.only is None:
        OUT.write_text(text + "\n")
    summary = {k: v for k, v in report.items() if k != "abstention"}
    if "abstention" in report:
        a = report["abstention"]
        summary["abstention"] = {k: a[k] for k in ("rule", "chosen_threshold", "tuning_at_chosen", "held_out_at_chosen", "held_out_at_0.4")}
        summary["abstention_curve_held_out"] = {t: (v["answerable_kept"], v["unanswerable_refused"]) for t, v in a["curve_held_out"].items()}
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
