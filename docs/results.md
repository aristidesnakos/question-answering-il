# Results next to predictions

Data: SQuAD 2.0 dev, 11,873 questions, shuffled with seed 0 and split into a tuning half
(5,936) and a held-out half (5,937: 2,980 answerable, 2,957 unanswerable). Every number
is on the **held-out half** unless marked otherwise, with thresholds chosen on the tuning
half only. Raw output: `docs/eval_output.json` (current pipeline) and
`docs/eval_output_spec_coverage.json` (the run before the coverage change, D8).
Reproduce with `python scripts/eval.py` (about 30 s).

Gaps over 0.03 between prediction and result get an explanation.

## Summary

| # | Metric | Predicted | Measured (held-out) | Bar | Gap note |
|---|---|---|---|---|---|
| 1 | Retrieval recall@1 | 0.80 | 0.804 | | |
| 2 | Retrieval recall@3 | 0.92 | **0.914** | ≥ 0.90 ✅ | |
| 3 | Retrieval recall@10 | 0.96 | 0.961 | | |
| 4 | Rerank ablation, recall@1 on vs off | ±0.01 | 0.804 vs 0.795 (+0.009) | | about one standard error (≈0.007); weak evidence |
| 5 | Citation validity | 1.00 | **1.000** (5,559 answered) | 100% ✅ | true by construction, see below |
| 6 | Degraded-mode quality | 0.82 | **0.841** (n = 2,395) | ≥ 0.80 ✅ | |
| 7 | Answerable kept at 0.4 (spec coverage) | 0.95 | 0.966 | | |
| 8 | Unanswerable refused at 0.4 (spec coverage) | 0.06 | 0.039 | | |
| 9 | Threshold chosen on tuning (rule D4) | ≈0.6, keep ≈0.88, refuse ≈0.15 | spec coverage: **0.45** (keep 0.935, refuse 0.071); final coverage: **0.40** (keep 0.942, refuse 0.069) | | **Gap.** I expected the 90%-kept point to sit at a higher threshold. Coverage is high for nearly every SQuAD question, so keep drops fast above 0.45. |
| 10 | Score-gap signal beats baseline | no (gain < 0.02) | **no**: 0.097 refused vs 0.094 for baseline at the same keep rate | | as predicted; see note on the first coded criterion |
| 11 | Hand-labelled set | none | 2 template lines only | | not meaningful yet |
| 12 | Peak memory | 90 MB | **68 MB** after corpus + index, 73 MB after 2,000 requests (in-process); 68 MB for a real uvicorn process after 1,000 requests | < 500 MB ✅ | over-predicted; imports are 46 MB, corpus load adds about 22 MB (mostly the JSON parse peak) |
| 13 | Index build time | 0.3 s | 0.05–0.06 s | | over-predicted ~5×; one compiled regex is fast |
| 14 | `/ask` p50 / p95, cold cache | 3 / 6 ms | 2.7–3.8 / 3.4–5.3 ms across runs | | |
| 15 | `/ask` p50 / p95, warm cache | 1 / 2 ms | 2.0–2.9 / 2.9–3.8 ms | | **Gap.** The in-process HTTP client itself costs ≈2.5 ms (`GET /healthz` alone: p50 2.5 ms). Inside the service a cache hit takes 0.018 ms vs 0.64 ms cold. I under-estimated TestClient overhead. |
| 16 | Out-of-corpus refusal, spec coverage | 0.25 | **0.544** | | **Gap, large.** I under-estimated how often the remaining question words are spread over several passages rather than found together in one. That is my guess at the cause; I did not check it. Per-article refusal ranged 0.14 to 0.91. |
| 17 | Out-of-corpus refusal, unknown words counted | 0.60, in-corpus keep −0.03 or less | **0.723**, in-corpus keep **+0.007** (0.942 vs 0.935) | keep rule ✅ | better than predicted on both; the variant shifts the whole curve, so rule D4 picks 0.40 instead of 0.45 |

## Readings, with what each number does not show

**Retrieval (rows 1–4).** Passes the bar. Tuning-half numbers (0.808 / 0.916 / 0.956)
agree with held-out, as expected for a method with no tuned parameters. SQuAD questions
were written by annotators looking at the paragraph, so they share its words far more
than real student questions would. Expect lower recall on real student phrasing.

**Citation validity (row 5).** 100% of the 5,559 `answered` responses cite only retrieved
passages, and every `[n]` in the text has a citation object. This is true by
construction (invalid markers are stripped; none valid means `degraded`), and the mock
always cites `[1]`. It shows the verification code path works at scale. It says nothing
about whether a real model's claims are supported by the passage it cites.

**Degraded-mode quality (row 6).** When the gold passage is ranked first (2,395 of 2,980
answerable, 80%), the extractive sentence contains a gold answer string in 84.1% of cases.
End to end, 67.6% of answerable questions get a sentence containing the answer. "Contains
the answer string" is generous: the sentence may contain it among other facts, and the
student still has to find it.

**Abstention on SQuAD 2.0 (rows 7–9).** Word overlap does **not** separate answerable
from unanswerable SQuAD 2.0 questions: balanced accuracy is 0.497–0.516 at every threshold
on both coverage definitions, which is chance. This is expected, since unanswerable
questions were written against the same paragraph with its vocabulary. I did not tune
further. In mock mode the ~93% of unanswerable questions that pass the gate get
`answered` with a confident-looking sentence. **That is the system's largest known risk
for a student.** Refusing them would be the model's job (`NO_ANSWER`), and nothing here
measures whether a real model would do it.

Held-out curve, final coverage (threshold: answerable kept / unanswerable refused):
0.30: 0.990 / 0.016 · 0.35: 0.972 / 0.041 · **0.40: 0.942 / 0.069** · 0.45: 0.904 / 0.107 ·
0.50: 0.855 / 0.160 · 0.60: 0.718 / 0.309 · 0.70: 0.551 / 0.477 · 0.80: 0.363 / 0.666.

**Score-gap experiment (row 10).** Pre-registered as prediction 10. On held-out, gap plus
coverage refuses 9.7% of unanswerable at 91.7% kept; coverage alone, interpolated to the
same 91.7% kept, refuses 9.4%. No real gain, so **not kept**. Note: the criterion I first
coded (`beats_baseline_as_first_coded`) compared balanced accuracy at two different
operating points and returned `true` for a 0.001 difference. That criterion was too weak
and was inconsistent with the 0.02 margin written in predictions.md. I kept it in the
output, added the matched comparison, and followed the predictions.md margin.

**Out-of-corpus refusal (rows 16–17, my addition, pre-registered in Addendum A).** This
tests the gate's real job: a question about a topic the corpus does not cover. Each
article is left out of the index in turn and its answerable held-out questions are
asked (n = 2,980). Coverage as specified refuses 54%. Counting corpus-unknown words
against coverage refuses 72%, and in-corpus keep rises slightly. It met the keep rule,
so it is now the default (`QA_COVERAGE_COUNTS_UNKNOWN=true`, decision D8). **This
deviates from the brief's coverage definition**; set the variable to `false` for the
specified behaviour. Limits: leaving one SQuAD article out is a mild version of
off-topic, since the other 34 articles share general vocabulary. Truly unrelated
questions (homework from another subject) should be refused more often; that is
untested. 28% of out-of-corpus questions still reach the model.

**Footprint (rows 12–15).** Measured on this Linux container, not on the target 8 GB Mac.
Latency is sequential, one client, in-process, mock model: it measures our code plus
the ASGI round trip, not a real model (which would add seconds). Run-to-run variation
on this machine is about ±1 ms at p50. Measurement bug found and fixed: the first
footprint run read `ru_maxrss`, which on Linux survives `execve`, so the child process
reported the parent eval's peak (73.7 MB at every checkpoint). It now reads `VmHWM`.

**Hand-labelled set (row 11).** `data/eval_ari.jsonl` holds two example lines I wrote.
Any metric on it is meaningless until the product owner adds his own questions.

## Proof that the tests can fail (mutation check)

Each mutation was applied by hand, the suite run, and the file restored from a copy
(`git status` clean and 24 passed afterwards).

| # | Mutation | Tests that failed |
|---|---|---|
| 1 | Citation check accepts any cited number (`valid = cited`) | `test_citation_to_nonexistent_source_not_trusted`, `test_invalid_markers_stripped_when_a_valid_one_remains` (as an IndexError crash, not a clean assertion) |
| 2 | Output with no valid citation is trusted (`if not valid` branch disabled) | `test_answer_without_citation_not_trusted`, `test_citation_to_nonexistent_source_not_trusted` (assertion: `answered` ≠ `degraded`) |
| 3 | Breaker never opens | `test_breaker_opens_fails_fast_half_opens_and_closes`, `test_breaker_open_degrades_service_with_circuit_open` |
| 4 | Breaker never goes half-open | `test_breaker_opens_fails_fast_half_opens_and_closes` |
| 5 | Breaker counts every attempt instead of once after retries | `test_breaker_opens_fails_fast_half_opens_and_closes` |
| 6a | Status check in `_store` removed | **none: survived.** Degraded results never reach `_store`, so that check is a redundant second guard. Not a test gap, but worth knowing. |
| 6b | Degraded result written to the cache | `test_degraded_answers_not_cached`, `test_breaker_open_degrades_service_with_circuit_open` |
| 7 | Question text logged in `/ask` | `test_question_text_never_logged` |
