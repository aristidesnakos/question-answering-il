# Decision log

One entry per decision, in the order made, with the alternative rejected.

### D1. Fetch the dataset from the GitHub repo when github.io is blocked
- **Decision:** `scripts/fetch_data.py` tries the official URL first, then the same file from `raw.githubusercontent.com/rajpurkar/SQuAD-explorer` (the repo that serves the site), and checks a sha256 either way.
- **Why:** the build environment's network blocks `rajpurkar.github.io`; the repo is the site's own source, and the checksum proves the file is identical.
- **Rejected:** asking for the host to be allow-listed (slower, and adds nothing given the checksum); committing a copy without a provenance check.

### D2. Commit the 4.4 MB dataset (reversed)
- **First decision:** gitignore `data/dev-v2.0.json`; the fetch script recreates it.
- **Reversed** after the product owner required that the project run with no internet access at all. The file is now committed (CC BY-SA 4.0 permits this with attribution, given in the README). `fetch_data.py` no longer downloads when the file exists; it only verifies the counts.
- **Trade-off:** every clone is 4.4 MB larger.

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

### D8. Count corpus-unknown words against coverage (deviation from the brief)
- **Decision:** coverage's denominator includes each unique question word absent from the corpus, weighted by the corpus's highest idf. Default on (`QA_COVERAGE_COUNTS_UNKNOWN`), threshold re-chosen on tuning by D4 → 0.40.
- **Why:** with known terms only, a question whose topic word is not in the corpus loses that word from the calculation and can get coverage 1.0 on generic words. Pre-registered leave-one-article-out test: refusal of out-of-corpus questions rose from 0.544 to 0.723 on held-out, and in-corpus answerable kept rose from 0.935 to 0.942.
- **Rejected:** the brief's known-terms-only definition (still available with the flag set to false); a separate out-of-vocabulary-share signal (two signals, two thresholds, harder to explain).

### D9. Score-gap signal not kept
- **Decision:** the pre-registered top-1/top-2 gap signal is reported but not used.
- **Why:** at the same answerable-kept rate it refuses 0.3 points more unanswerable questions than coverage alone. That is noise.
- **Rejected:** keeping it because the first coded criterion said `true` (that criterion compared different operating points; see results.md).

### D10. Untrusted model output falls back to the extractive answer
- **Decision:** if the model's reply has no valid `[n]`, return `degraded` with the extractive sentence, not the model's text. If some markers are invalid, strip them and keep the answer.
- **Why:** for a student with no teacher in the loop, an unsourced claim is worse than a plain quoted sentence. Partial stripping keeps useful answers that cite one wrong number.
- **Rejected:** showing the model text with a warning (students skip warnings); refusing outright (the retrieved passage is still useful).

### D11. Retry everything once, count breaker failures after retries
- **Decision:** any LLMError or timeout is retried `retries` times with exponential backoff (0.2 s, then doubled); only the final failure counts toward the breaker; while open, calls fail at once with `circuit_open`.
- **Why:** the brief asks for it, and one retry absorbs blips without hiding outages.
- **Trade-off:** worst-case latency is (retries + 1) × timeout ≈ 16 s with defaults, longer than a student will wait. A real deployment should have one overall deadline per request and should not retry 429 without honouring Retry-After. Not built.

### D12. Cache key is the normalised lowercased question; never cache degraded
- **Why:** degraded is a temporary state; caching it would keep serving the fallback for 5 minutes after the model recovers. `no_answer` is cached because it depends only on the corpus and the model's judgement.
- **Trade-off:** the key ignores corpus version (one corpus, in memory). In AWS the key must include the corpus version (README).

### D13. Validate the request body by hand, not with a pydantic model
- **Decision:** `/ask` reads raw JSON; missing or null `question` is treated as empty (400); malformed JSON, a non-object body, or a non-string question is 422.
- **Why:** the brief wants a missing field to be 400, while FastAPI's model validation would make it 422; and the default 422 body echoes the input back, which would put the question into error logs or traces.
- **Rejected:** a pydantic request model with a custom exception handler (more code to get the same codes).

### D14. Measure memory with VmHWM in a fresh process
- **Why:** `ru_maxrss` on Linux survives `execve`, so a child reports its parent's peak. Found because every checkpoint showed the same number.
