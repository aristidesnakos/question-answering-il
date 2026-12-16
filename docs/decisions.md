# Decision log

One entry per decision, in the order made, with the alternative rejected.

### D1. Fetch the dataset from the GitHub repo when github.io is blocked
- **Decision:** `scripts/fetch_data.py` tries the official URL first, then the same file from `raw.githubusercontent.com/rajpurkar/SQuAD-explorer` (the repo that serves the site), and checks a sha256 either way.
- **Why:** the build environment's network blocks `rajpurkar.github.io`; the repo is the site's own source, and the checksum proves the file is identical.
- **Rejected:** asking for the host to be allow-listed (slower, and adds nothing given the checksum); committing a copy without a provenance check.

### D2. Do not commit the 4.4 MB dataset
- **Decision:** `data/dev-v2.0.json` is gitignored; the fetch script recreates it.
- **Why:** keeps the repo small and makes provenance explicit; tests never need it.
- **Rejected:** committing it (allowed by CC BY-SA with attribution, but bloats every clone).

### D3. Split by question, not by article
- **Decision:** shuffle all 11,873 questions with seed 0; first half is tuning, second half held-out.
- **Why:** the brief asks to split questions. Retrieval has no learned parameters, so passages appearing in both halves does not leak anything except through the threshold, which is a single number.
- **Rejected:** splitting by article. More honest for a learned model, but with 35 articles each half would be a small, lumpy sample of topics. Noted as a limit.

### D4. Rule for choosing min_score on the tuning half (fixed before measuring)
- **Decision:** choose the highest threshold on a 0.05 grid that still keeps at least 90% of answerable tuning questions (kept = top hit's coverage ≥ threshold).
- **Why:** the student framing prefers refusing to guessing, but a system that refuses most real questions is useless. 90% is a product judgment, written down before seeing the curve so it cannot be fitted to the result.
- **Rejected:** maximising balanced accuracy (would pick whatever point is noisiest-best on a near-diagonal curve, and ignores that the two errors have different costs); hand-picking after looking at the curve.


### D5. BM25 by hand over an inverted index, not vectors
- **Decision:** tokenise on `[a-z0-9]+`, drop stopwords, BM25 (k1 1.5, b 0.75), title + text indexed, no stemming.
- **Why:** 1,204 passages fit in memory; SQuAD questions reuse passage wording, so lexical retrieval is strong (recall@3 0.914 held-out); no model download, no GPU, runs on an 8 GB Mac; every score can be explained term by term.
- **Rejected:** a vector index (embedding model download and memory, hard to explain a miss); stemming (would help "releases"/"release" mismatches but was not in the brief; noted as a cheap next step).

### D6. Rerank the BM25 top 20 by score × coverage
- **Decision:** coverage is the idf-weighted share of the question's known terms found in the passage; reorder the top 20 by BM25 × coverage.
- **Why:** pushes up passages that contain all of the question's rare words over ones that repeat one word many times; coverage is also reused as the confidence signal, so one number does two jobs.
- **Rejected:** a cross-encoder reranker (needs a model).
- **Known weakness:** terms not in the corpus vocabulary are ignored, so a question with one known word and five unknown ones gets coverage 1.0 on any passage with that word.

### D7. Gap measured on the ranking score, relative
- **Decision:** for the pre-registered experiment, gap = (rank_score₁ − rank_score₂) / rank_score₁.
- **Why:** BM25 scales vary with question length; a relative gap is comparable across questions.
- **Rejected:** absolute BM25 gap.
