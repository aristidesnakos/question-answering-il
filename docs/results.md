# Results next to predictions

Data: SQuAD 2.0 dev, 11,873 questions, shuffled with seed 0 and split into a tuning half
(5,936) and a held-out half (5,937: 2,980 answerable, 2,957 unanswerable). Every number
below is on the **held-out half** unless marked otherwise. Raw output of the last full run:
`docs/eval_output.json` (`python scripts/eval.py`).

Gaps over 0.03 between prediction and result get a line of explanation.

## After step 4a (retrieval only)

| # | Metric | Predicted | Measured | Note |
|---|---|---|---|---|
| 1 | recall@1 | 0.80 | 0.804 | |
| 2 | recall@3 (bar ≥ 0.90) | 0.92 | **0.914** | passes |
| 3 | recall@10 | 0.96 | 0.961 | |
| 4 | Rerank ablation, recall@1 on vs off | within ±0.01 | 0.804 vs 0.795 (+0.009) | recall@3 0.914 vs 0.911; recall@10 0.961 vs 0.960. Small but in the right direction. On 2,980 questions one standard error of a proportion near 0.8 is about 0.007, so +0.009 is roughly one standard error: not strong evidence that reranking helps. |
| 13 | Index build time | 0.3 s | 0.055 s | Over-predicted by about 5x. Tokenising 150k words with one compiled regex is faster in CPython than I assumed. Not a quality metric. |

Tuning half, for comparison: recall@1 0.808, @3 0.916, @10 0.956. The two halves agree,
which is expected because retrieval has no tuned parameters.

What these numbers do not show: recall measures whether the source paragraph is
retrieved, not whether the answer is right. SQuAD questions were written by people
looking at the paragraph, so they share its words far more than real student questions
would. Expect recall on real student phrasing to be lower.
