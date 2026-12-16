"""Download the SQuAD 2.0 dev set and confirm its shape.

Primary URL is the official site. The same file is also served from the GitHub
repository that backs that site (rajpurkar/SQuAD-explorer); it is used as a
fallback because some networks block github.io.
License: CC BY-SA 4.0 (stated on the SQuAD explorer home page).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import httpx

URLS = [
    "https://rajpurkar.github.io/SQuAD-explorer/dataset/dev-v2.0.json",
    "https://raw.githubusercontent.com/rajpurkar/SQuAD-explorer/master/dataset/dev-v2.0.json",
]
SHA256 = "80a5225e94905956a6446d296ca1093975c4d3b3260f1d6c8f68bc2ab77182d8"
DEST = Path(__file__).resolve().parent.parent / "data" / "dev-v2.0.json"
EXPECTED = {"articles": 35, "paragraphs": 1204, "questions": 11873, "unanswerable": 5945}


def download() -> None:
    for url in URLS:
        try:
            r = httpx.get(url, timeout=60, follow_redirects=True)
            r.raise_for_status()
        except httpx.HTTPError as e:
            print(f"failed {url}: {e}", file=sys.stderr)
            continue
        if hashlib.sha256(r.content).hexdigest() != SHA256:
            print(f"checksum mismatch from {url}", file=sys.stderr)
            continue
        DEST.parent.mkdir(exist_ok=True)
        DEST.write_bytes(r.content)
        print(f"downloaded {len(r.content):,} bytes from {url}")
        return
    sys.exit("could not download the dataset")


def inspect() -> dict:
    data = json.loads(DEST.read_text())["data"]
    qs = [q for a in data for p in a["paragraphs"] for q in p["qas"]]
    return {
        "articles": len(data),
        "paragraphs": sum(len(a["paragraphs"]) for a in data),
        "questions": len(qs),
        "unanswerable": sum(bool(q.get("is_impossible")) for q in qs),
    }


if __name__ == "__main__":
    if not DEST.exists():  # the file is committed; this only runs if it was deleted
        download()
    counts = inspect()
    for k, v in counts.items():
        ok = "ok" if v == EXPECTED[k] else f"MISMATCH (expected {EXPECTED[k]})"
        print(f"{k:13s} {v:6d}  {ok}")
    sys.exit(0 if counts == EXPECTED else 1)
