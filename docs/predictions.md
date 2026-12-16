# Predictions (written before any measurement)

Written at step 2, before the retrieval code or the eval harness existed. Nothing here
was changed after results came in; `docs/results.md` puts each measured number next
to these.

**Anchoring caveat.** The handoff brief contains reference numbers from an earlier build
of the same design (recall@3 0.924, extractive 0.84, etc.). I had read them before writing
this, so these predictions are not independent of them. Where I predict something
different, the reasoning says why.

Evaluation set-up these predictions refer to: all 11,873 dev questions, shuffled with
seed 0 and split into a tuning half and a held-out half. Thresholds are picked on the
tuning half; the numbers predicted here are for the held-out half (about 5,940
questions, about 2,960 answerable).

| # | Metric | Prediction | Reasoning |
|---|---|---|---|
| 1 | Retrieval recall@1 (answerable) | 0.80 | SQuAD questions are written by people looking at the paragraph, so they reuse its words; BM25 over only 1,204 passages should usually put the source first. Misses come from paragraphs in the same article that share most vocabulary. |
| 2 | Retrieval recall@3 | 0.92 | Most top-1 misses are a sibling paragraph of the same article, which usually lands in 2nd or 3rd place. |
| 3 | Retrieval recall@10 | 0.96 | The residue is paraphrased questions with little lexical overlap; no amount of k fixes those for a lexical retriever. |
| 4 | Reranking ablation (recall@1 on vs off) | within ±0.01 | `score * coverage` mostly agrees with BM25 on the top passage; coverage only reorders near-ties. I expect a very small gain, possibly zero or slightly negative. |
| 5 | Citation validity (answered responses whose citations all point at retrieved passages) | 1.00 | Guaranteed by construction: invalid `[n]` markers are stripped and an answer with no valid citation becomes `degraded`. This number tests the code path, not any model. |
| 6 | Degraded-mode quality (top-1 passage is the gold passage; extractive sentence contains a gold answer) | 0.82 | Picking the sentence with the most question terms is a strong heuristic for SQuAD, because the answer sentence usually echoes the question; it fails when the answer is in the next sentence or the question paraphrases. |
| 7 | Abstention at min_score 0.4: share of answerable kept | 0.95 | The top passage for an answerable question almost always contains most of the question's weighted terms. |
| 8 | Abstention at min_score 0.4: share of unanswerable refused | 0.06 | SQuAD 2.0 unanswerable questions were written against a paragraph, using its words, so coverage is high for them too. Overall accuracy near 0.50 at every threshold. |
| 9 | Threshold chosen on the tuning half | about 0.6, refusing about 15% of unanswerable and keeping about 88% of answerable | Rule (decided before measuring, see decisions.md D4): pick the highest threshold that still keeps at least 90% of answerable tuning questions. I expect the trade-off curve to be close to the diagonal, so any refusal gain costs about the same in answerable questions. |
| 10 | Optional signal: score gap between 1st and 2nd passage | does not beat the baseline on held-out (balanced accuracy gain under 0.02) | An unanswerable question written against paragraph P retrieves P as strongly as an answerable one does, so the gap should look the same for both kinds. |
| 11 | Hand-labelled set (`data/eval_ari.jsonl`) | no prediction | The file currently holds only two template lines written by me. Any number on it is meaningless until the product owner adds about 15 of his own. |
| 12 | Peak resident memory after loading corpus and index | 90 MB | CPython + FastAPI + pydantic import cost is about 50-60 MB; 1,204 passages of text (about 0.8 MB) plus an inverted index of about 15k terms and a few hundred thousand postings as Python objects adds 20-30 MB. |
| 13 | Index build time | 0.3 s | Tokenising ~150k words with a regex plus dict updates in pure Python. |
| 14 | `/ask` latency, cold cache, in-process client, mock `ok` (1,000 requests) | p50 3 ms, p95 6 ms | TestClient/ASGI overhead ~1 ms, BM25 over posting lists of a short question ~1 ms, mock transport and JSON parsing well under 1 ms. p95 is driven by questions with common terms (long posting lists). |
| 15 | `/ask` latency, warm cache | p50 1 ms, p95 2 ms | Only validation, a dict lookup and the ASGI round trip. |

What these numbers will not show, stated in advance: none of them measures the quality
of a real model's answer. The mock answers by picking a sentence, so "answered" quality
in mock mode is the extractive heuristic again.

## Addendum A (written after the first full eval run, before this experiment was coded)

The first run showed coverage does not separate SQuAD 2.0 answerable from unanswerable
questions (balanced accuracy 0.50 at every threshold). But the gate's real product job is
different: refusing questions about topics the corpus does not cover at all. The SQuAD
eval never asks such a question, because every question was written against a passage in
the index. New measurement, my addition (not in the brief):

**Out-of-corpus refusal (leave one article out).** For each of the 35 articles, build the
index without that article's passages and ask that article's answerable held-out
questions. A correct system refuses them all. Report the share refused at the chosen
threshold, and the share of in-corpus answerable questions kept, for comparison.

| # | Metric | Prediction | Reasoning |
|---|---|---|---|
| 16 | Out-of-corpus refusal at the chosen threshold (0.45), coverage as specified (known terms only) | 0.25 | The topic word (e.g. "Normans") vanishes from the vocabulary when its article is removed, so it is dropped from coverage entirely; the remaining generic words ("country", "located") are found in some other passage, so coverage stays high. This is weakness D6 in numbers. |
| 17 | Same, with a variant: unknown terms count in the denominator with the highest idf in the corpus | 0.60 refused out-of-corpus, in-corpus answerable kept falls by under 0.03 | Out-of-corpus questions lose their rarest words to the vocabulary, which now counts against them; in-corpus SQuAD questions were written from the passage, so they rarely contain words absent from the whole corpus. |

The variant is reported as an experiment only. It is kept as the default only if, on the
held-out half, it raises out-of-corpus refusal by at least 0.10 while in-corpus answerable
kept drops by at most 0.03 (threshold re-chosen on the tuning half with rule D4).
