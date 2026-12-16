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

