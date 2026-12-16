# Study question answering over SQuAD 2.0

## What this repo is for

A small question-answering service built as a take-home for a Full Stack Software
Engineer interview (K-12 education software). A student types a question; the service
finds the passage in its study material that the answer comes from, answers from that
passage, and **always shows the passage**. When it cannot answer, it says so plainly
instead of guessing; when the model is slow or down, it still returns a quoted, sourced
sentence and says it is running in a degraded mode.

The point of the repo is less the answers than the engineering around them: how the
system behaves when things go wrong, how each claim about it is backed by a test or a
measurement, and how it would map onto AWS. The study material is the SQuAD 2.0 dev set
(Wikipedia paragraphs, CC BY-SA 4.0).

> **The model is mocked.** No AI runs anywhere in this project, and it needs no internet
> at run time. The "model" is an in-process fake that speaks the OpenAI chat-completions
> format and answers by picking a sentence from the first passage. The evaluation
> measures retrieval, the confidence gate, citation checking and the extractive fallback,
> **not** the quality of a real model's answers. See
> [What a real model would need measured](#what-a-real-model-would-need-measured).

Product framing (**my assumption, not in the brief**): the user is a student studying
alone. A wrong answer is costly because no teacher stands between the student and it, so
the system prefers "I can't answer that" to a guess and always shows the source passage.
To protect privacy and academic integrity, it never logs question text, and the prompt
asks for explanations from the source, not new content.

## Design at a glance

```
 student ──► POST /ask ──► validate ──► cache? ──► find passages ──► confident enough? ──► model ──► check citations ──► answer + sources
                                         │ hit                          │ no                 │ fails / no valid citation
                                         ▼                              ▼                    ▼
                                    cached answer                  "no_answer"         "degraded": best sentence
                                                                (model never called)    quoted from the top passage
```

- **Find passages:** a hand-written BM25 keyword search over the 1,204 paragraphs, reranked
  by *coverage*: how much of the question's (rare-word-weighted) vocabulary a passage
  contains. The top 3 are kept. No vector database, no model download.
- **Confidence gate:** if the best passage's coverage is below 0.40, answer `no_answer`
  without calling the model. This catches off-topic questions cheaply.
- **Model, guarded:** an 8 s timeout, one retry, and a circuit breaker that stops calling a
  failing model for 30 s. Every failure (timeout, HTTP 503/429, bad JSON, empty reply)
  becomes a named reason.
- **Untrusted output:** the model must cite passages as `[1]`, `[2]`. Citations to passages
  that were not retrieved are removed; an answer with no valid citation is not shown.
- **Degraded mode:** whenever the model cannot be trusted or reached, the student gets the
  best-matching sentence of the top passage, with that passage, and a clear notice.
- **Three outcomes**, all HTTP 200: `answered`, `no_answer`, `degraded` (details below).
- **Cache** for 5 minutes, keyed by the normalised question; degraded answers are never
  cached. **Logs** hold request id, status and timing only, never the question.
- **Evaluation first:** predictions were written before any code, tests were committed
  failing, thresholds were tuned on one half of the data and reported on the other.

| Code | Role |
|---|---|
| `app/retrieval.py` | tokeniser, BM25 index, coverage, sentence picker, dataset loader |
| `app/llm.py` | model interface, mock model server, chat client, timeout/retry/circuit breaker |
| `app/service.py` | the pipeline: validation, cache, gate, prompt, citation check, fallback |
| `app/cache.py` | TTL + LRU cache (the interface Redis would sit behind) |
| `app/main.py` | HTTP API (`/ask`, `/healthz`, `/readyz`) and the study page at `/` |
| `app/static/index.html` | accessible single-file study page |
| `scripts/` | `mac_test.sh` (one-command check), `ask.py` (terminal demo), `eval.py` (evaluation), `fetch_data.py` (dataset check) |
| `tests/test_qa.py` | 25 offline tests on a three-passage corpus |
| `docs/` | decision log, predictions, results, AI usage record, `architecture.html` (AWS walkthrough deck) |

## Test it locally

**You need:** macOS or Linux, Python 3.11 or newer, and internet **once** to install five
packages. macOS's built-in `python3` is too old; install one with `brew install python@3.12`
or from python.org. Nothing else: the dataset is in the repo, and the model is a mock.

### One command

```bash
git clone https://github.com/aristidesnakos/question-answering-il
```

```bash
cd question-answering-il && bash scripts/mac_test.sh
```

It finds a suitable Python, creates `.venv`, installs the packages, then runs the dataset
check, the tests, the terminal demo and the full evaluation. It starts the real server,
checks it over HTTP (answer with source, off-topic refusal, cache hit, 400/413/422 errors,
no question text in the log), and ends with a table like this:

```
Python >= 3.11               PASS  Python 3.12.x
Packages                     PASS  installed
Dataset check                PASS  0s
Unit tests (offline)         PASS  1s
Terminal demo                PASS  5s
Evaluation (full)            PASS  30s
Real server + HTTP checks    PASS  port 8765, ~70 MB resident
No question text in logs     PASS  checked server.log
All checks passed.
```

It exits non-zero if anything fails; logs are in `.mac_test_logs/`.

- `bash scripts/mac_test.sh --quick` skips the 30 s evaluation.
- `bash scripts/mac_test.sh --serve` leaves the server running and opens the study page.

### Step by step

```bash
python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
```

```bash
python scripts/fetch_data.py        # checks the committed dataset: 35 articles, 1,204 passages, 11,873 questions
```

```bash
python -m pytest -q                 # 25 offline tests, under 1 s
```

```bash
python scripts/ask.py "When was the British East India Company established?"
```

```bash
python scripts/ask.py --demo all    # every failure mode, breaker, cache, bad input; about 5 s
```

```bash
python scripts/ask.py --mode http_503 "When was the British East India Company established?"
```

```bash
uvicorn --factory app.main:create_app --port 8000
```

Then open `http://localhost:8000/` for the study page, or call the API:

```bash
curl -s -X POST localhost:8000/ask -H 'content-type: application/json' -d '{"question": "When was the British East India Company established?"}'
```

```bash
QA_MOCK_MODE=http_503 uvicorn --factory app.main:create_app --port 8000   # serve with a failing model
```

```bash
python scripts/eval.py              # full evaluation, about 30 s; writes docs/eval_output.json
```

Mock modes (`QA_MOCK_MODE` or `--mode`): `ok`, `declines`, `no_citation`, `bad_citation`,
`slow`, `http_503`, `http_429`, `malformed_json`, `empty_choices`. Other settings are in
`app/config.py` (all `QA_*` environment variables).

### Fully offline machines

Only the package install needs internet. For a machine with none at all, download the
packages on a connected machine with the same OS and Python version, copy the `wheels`
folder over, and `mac_test.sh` will install from it automatically:

```bash
pip download -r requirements.txt -d wheels
```

Verified offline: tests, dataset check, demo, evaluation and the server with its page all
ran inside a Linux network namespace with no network interfaces.

## Pipeline in detail

```
POST /ask -> validate -> cache -> BM25 retrieve (top 20) -> rerank by score x coverage -> keep top 3
          -> confidence gate: top coverage < 0.40 -> "no_answer", model never called
          -> model behind timeout (8 s) + 1 retry + circuit breaker (3 failures, 30 s)
          -> verify citations [n] -> "answered"
                  |  model failed, or no valid citation
                  v
            extractive fallback: best sentence of top passage + [1] -> "degraded"
```

### Response

```json
{"status": "answered", "answer": "In 1599 the British East India Company was established ... [1]",
 "citations": [{"id": 1, "passage_id": "31-22", "title": "Imperialism", "text": "...", "score": 27.18}],
 "request_id": "…", "meta": {"cached": false, "retrieved_passage_ids": ["31-22", "…"], "top_coverage": 1.0,
 "model": "chat:mock-extractive-1", "usage": {"prompt_tokens": 655, "completion_tokens": 30, "total_tokens": 685}, "latency_ms": 2.1}}
```

Three statuses, all HTTP 200:

| Status | Meaning | `meta` |
|---|---|---|
| `answered` | The model answered and every kept `[n]` points at a retrieved passage. | `usage`, `model` |
| `no_answer` | Nothing in the corpus matches well enough (`reason: low_retrieval_confidence`, model not called), or the model said `NO_ANSWER` (`reason: model_declined`). Cached. | `reason` |
| `degraded` | The model failed (timeout, HTTP error, bad JSON, breaker open) or gave an answer with no valid citation. The answer is the best-matching sentence of the top passage, cited as `[1]`. Never cached. | `degraded_reason` |

Input errors: `{"error": {"code", "message"}}`. Empty, whitespace-only or missing question:
400 `empty_question`. Over 500 characters after whitespace normalising: 413
`question_too_long`, with the length in the message. Malformed JSON, a non-object body or a
non-string question: 422.

## Study page (stretch)

`app/static/index.html`: one static file, no framework, no build step, served at `/`. A
labelled text box, an Ask button, the answer, and the numbered sources beneath it with the
sentence used highlighted (yellow **and** bold). `no_answer` reads "I can't answer that"
with the reason in plain words; `degraded` reads "Notice: the answer service is having
trouble right now" and asks the student to check the passage.

Accessibility, as checked with Playwright (headless Chromium) and a contrast calculation:
body text 1.25 rem; every text colour pair at least 8:1 (body text 18.9:1, button 8.0:1,
notice 17.2:1, highlight 15.1:1); a label on the text box and hint text tied to it with
`aria-describedby`; fully keyboard-operable (Tab reaches the box then the button; Enter
asks, Shift+Enter adds a line); a 4 px black outline plus yellow ring on focus; results
announced through a `role="status"` live region; every state is named in words
("Notice:", "Error:", "I can't answer that"), so colour is never the only signal. **Not
tested** with a real screen reader or with an automated checker such as axe.

## Decisions

The full log with rejected alternatives is in [`docs/decisions.md`](docs/decisions.md).

| Decision | Why | Trade-off |
|---|---|---|
| BM25 by hand, not vectors | 1,204 passages fit in memory; SQuAD questions reuse passage words (held-out recall@3 0.914); no download or GPU; every score explainable term by term | misses paraphrases ("a region in France" vs "what country"); real student phrasing will do worse than SQuAD |
| Model output is untrusted | the prompt asks for `[n]` citations; any number outside 1..3 is stripped; no valid citation → `degraded` with the extractive sentence instead of the model's text | a correct but uncited answer is thrown away |
| Confidence gate before the model | off-topic questions are refused without spending a model call; coverage counts words the corpus has never seen (D8) | it does **not** catch SQuAD 2.0's on-topic unanswerable questions (chance level, see results) |
| Degraded mode, not an error | a student still gets a quoted, sourced sentence when the model is down | the sentence may contain the answer among other facts (contains a gold answer 84% of the time when the right passage is first) |
| Circuit breaker (3 failures, 30 s, one trial) | stops piling requests on a failing model; while open, answers are instant and degraded | with retries, worst case is ≈16 s before degrading; there is no overall per-request deadline |
| Do not cache `degraded` | it is temporary; caching it would keep serving the fallback 5 min after the model recovers | repeated questions during an outage each try the model (until the breaker opens) |
| Never log question text | student privacy; logs hold request id, path, HTTP code, status, reason, time | harder to debug a specific bad answer; would need an opt-in, retention-limited trace store |
| Mock model behind a real client | the HTTP client, parsing and every error path are real code exercised in tests; switching modes demonstrates each failure | says nothing about real model quality, latency or cost |
| Thresholds chosen on a tuning half | prevents fitting the threshold to the reported numbers | half the data for each job; still the same 35 articles in both halves |

## Evaluation

All numbers are from `python scripts/eval.py`, **held-out half** (5,937 questions, 2,980
answerable), seed 0. Every threshold was chosen on the tuning half only (5,936
questions) with a rule written down before measuring (keep at least 90% of answerable
questions). Predictions were written first ([`docs/predictions.md`](docs/predictions.md));
[`docs/results.md`](docs/results.md) puts each result next to its prediction and explains
the gaps.

| Metric | Result | Bar |
|---|---|---|
| Retrieval recall@1 / @3 / @10 | 0.804 / **0.914** / 0.961 | @3 ≥ 0.90 ✅ |
| Reranking ablation (recall@1 on vs off) | 0.804 vs 0.795 | about one standard error; weak evidence |
| Citation validity of `answered` | **1.000** of 5,559 | 100% ✅ (true by construction) |
| Degraded mode: extractive sentence contains a gold answer, right passage first | **0.841** (n = 2,395) | ≥ 0.80 ✅ |
| Abstention at chosen threshold 0.40 | keeps 0.942 of answerable, refuses 0.069 of unanswerable | report only |
| Out-of-corpus refusal (leave one article out; my addition) | **0.723** (0.544 with the brief's coverage) | report only |
| Score-gap signal (optional experiment) | no gain at matched keep rate: not kept | |
| Hand-labelled set | 2 template lines only: not meaningful yet | |
| Peak memory | **68 MB** after corpus + index (real uvicorn process, also after 1,000 requests) | < 500 MB ✅ |
| Index build | 0.05–0.06 s | |
| `/ask` latency, in-process client, 1,000 requests | cold p50 2.7–3.8 ms, p95 3.4–5.3 ms; warm p50 2.0–2.9 ms, p95 2.9–3.8 ms | |

**Honest reading.**
- Retrieval is strong *on SQuAD*, because annotators wrote questions while looking at the
  paragraph. Real student questions paraphrase more. Example miss: "In what country is
  Normandy located?" retrieves a Warsaw football passage, because the right passage says
  "a region in France" and shares only "Normandy" with the question, while the Warsaw
  passage shares "country" and "located".
- Citation validity at 100% proves the verification code path, not grounding: the mock
  always cites `[1]`.
- Warm and cold latency look similar over HTTP because the in-process test client costs
  about 2.5 ms per call by itself. Inside the service, a cache hit takes 0.02 ms vs
  0.6 ms cold. None of this includes a real model, which would add seconds.
- Footprint was measured on a Linux container, not on the 8 GB Mac.

**Abstention note.** SQuAD 2.0 unanswerable questions are written to look on-topic, so word
overlap may not separate them. It does not: balanced accuracy is 0.50–0.52 at every
threshold. I did not tune further. In mock mode about 93% of unanswerable questions pass
the gate and get a confident-looking `answered`. For a student this is the biggest known
risk, and only a real model's `NO_ANSWER` (unmeasured here) could reduce it. The gate's
real job is refusing topics the corpus does not cover. Tested by leaving each article
out of the index in turn, it refuses 72% of such questions. That needed one change from
the brief (decision D8): question words the corpus has never seen now count *against*
coverage instead of being ignored (refusal rose from 54%). Set
`QA_COVERAGE_COUNTS_UNKNOWN=false` for the brief's definition. As the optional
experiment, I pre-registered the gap between the first and second passage's scores as a
second signal. It gave no gain on held-out data and was not kept.

**Proof the tests can fail.** Breaking the citation check, the breaker, the cache rule or
the logging rule by hand makes the matching tests fail (table in `docs/results.md`).

### Hand-labelled set

`data/eval_ari.jsonl` holds one JSON object per line:

```json
{"question": "Which region of France got its name from the Normans?", "answerable": true, "passage_id": "0-0", "gold": "Normandy"}
{"question": "How many Normans live in Normandy today?", "answerable": false, "passage_id": null, "gold": null}
```

The two lines there are examples I wrote; replace or extend them. `passage_id` is
`"{article_index}-{paragraph_index}"` in the dev file (both 0-based). To find one, run
`python scripts/ask.py --json "<a question about that passage>"` and read
`citations[0].passage_id`, or open the JSON. Then `python scripts/eval.py` reports recall,
abstention and the extractive check for this set under `ari_set`.

## Known limits

- **On-topic unanswerable questions get answered** in mock mode (see abstention note).
- No stemming: "release" does not match "releases".
- Coverage is a word-overlap signal; it cannot tell a question that the passage answers
  from one that merely uses its words.
- Worst-case latency with retries is ≈16 s; no overall request deadline; 429 is retried
  without honouring `Retry-After`.
- Mock-mode token counts are characters ÷ 4, not a real tokenizer.
- Cache and breaker are per process: with several workers each has its own.
- Question-level split, so both halves contain the same 35 articles. The threshold is a
  single number, so the leak is small, but it is not an article-level held-out test.
- Sentence splitting is a regex; abbreviations ("U.S. Army") can split sentences wrongly.
- The tested out-of-corpus case (another SQuAD article) is milder than real off-topic use.

## What a real model would need measured

Pointing `QA_LLM_BASE_URL` at a real OpenAI-compatible server would be a configuration
change plus swapping the mock transport for a real one. **That was never tried, and no real
model was run.** Before relying on one, I would measure:
1. **Faithfulness:** share of answer sentences supported by the passage they cite (human
   or NLI check on a sample), not just "the citation number is valid".
2. **Refusal on SQuAD 2.0 unanswerables:** the share of the ~93% that pass the gate which
   the model correctly answers `NO_ANSWER`, against how often it wrongly declines
   answerable ones.
3. **Exact match / F1** against SQuAD gold answers, compared with the extractive baseline
   (0.841 contains-gold when the passage is right).
4. **Prompt-injection resistance:** passages containing instructions.
5. **Latency p50/p95 and timeout rate** under the 8 s budget, and the **degraded rate** in normal use.
6. **Cost per question** from the recorded `usage` tokens (the mock estimates about 650 prompt
   tokens per question with three passages, as characters ÷ 4; a real tokenizer will differ).

## AWS deployment (theory only, nothing deployed)

Visual walkthrough: open `docs/architecture.html` in a browser (works offline, falls back to
system fonts). Pick a situation (cache miss, cache hit, off-topic, model down, teacher fixes
a passage) and step through it; each hop names the repo code that does that job today.
It also covers in-process cache vs Redis, versioned cache keys, and Redis vs Aurora.


- **Compute:** the FastAPI app in a container on **ECS Fargate** behind an **ALB**, at least
  two tasks across availability zones; `/healthz` for liveness, `/readyz` for target health.
- **Model:** **Amazon Bedrock** behind the same `complete(system, user)` interface, so the
  guard, citation check and fallback stay unchanged. The breaker becomes more important
  with real throttling.
- **Retrieval store:** **Aurora PostgreSQL with pgvector** (BM25-style full-text search plus
  vectors in one database) or **OpenSearch** for hybrid lexical + vector retrieval. The
  in-memory index is fine for 1,204 passages but not for a curriculum-sized corpus.
- **Ingestion:** documents land in **S3**, an event goes to **SQS**, a worker chunks, embeds
  and indexes them, recording the **embedding-model version** and a **corpus version** with
  each chunk so re-embedding can happen without mixing versions.
- **Cache:** **ElastiCache Redis** behind the `Cache` interface, keyed by normalised question
  **plus corpus version**, so a content update cannot serve stale answers. Still never
  cache `degraded`.
- **Observability:** **CloudWatch** metrics and alarms on p95 latency, the `degraded` rate,
  the `no_answer` rate (a jump means retrieval or content broke), and time the breaker
  spends open. Logs stay metadata-only.
- **Secrets:** **Secrets Manager** for any model or database credentials; IAM task roles for Bedrock.
- **Edge:** **AWS WAF** in front of the ALB and per-client rate limits (by API key or school
  tenant), so one client cannot spend the model budget.
- **Student data:** even without logging question text, request metadata and cached
  questions are student data. Before launch we would need decisions on retention (cache TTL,
  log retention), data residency (which region; districts may require in-country storage),
  and whether Bedrock prompts may leave that region.

## Dataset and licence

SQuAD 2.0 dev set (Rajpurkar, Jia and Liang, 2018), from
`https://rajpurkar.github.io/SQuAD-explorer/dataset/dev-v2.0.json`. The SQuAD explorer
home page states the dataset is distributed under **CC BY-SA 4.0**; I read that text in
the site's source template (`views/index.pug` in `rajpurkar/SQuAD-explorer`). The build
environment blocked `github.io`, so the file was fetched from the same GitHub repository
and its sha256 checked. The file is committed so the project runs offline.

## How AI was used

See [`docs/ai_usage.md`](docs/ai_usage.md).
