"""Hand-written BM25 over an inverted index, plus a term-coverage rerank.

coverage(q, p) = sum of idf over the question's known terms found in p
                 / sum of idf over all the question's known terms        (0..1)
Known terms are unique question terms that occur somewhere in the corpus.
"""
from __future__ import annotations

import heapq
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

TOKEN = re.compile(r"[a-z0-9]+")

STOPWORDS = frozenset("""
a about above after again against all also am an and any are aren as at be because been before being
below between both but by can cannot could couldn did didn do does doesn doing don down during each
few for from further had hadn has hasn have haven having he her here hers herself him himself his how
i if in into is isn it its itself just let ll me more most mustn my myself no nor not now of off on
once only or other ought our ours ourselves out over own re s same shan she should shouldn so some such
t than that the their theirs them themselves then there these they this those through to too under
until up ve very was wasn we were weren what when where which while who whom whose why will with won
would wouldn you your yours yourself yourselves
""".split())


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN.findall(text.lower()) if t not in STOPWORDS]


@dataclass(frozen=True)
class Passage:
    id: str
    title: str
    text: str


@dataclass(frozen=True)
class Hit:
    passage: Passage
    score: float        # BM25
    coverage: float     # 0..1
    rank_score: float   # what the list is ordered by (score * coverage when reranking)


class BM25Index:
    def __init__(self, passages: list[Passage], k1: float = 1.5, b: float = 0.75):
        self.passages = list(passages)
        self.k1, self.b = k1, b
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        lengths = []
        for i, p in enumerate(self.passages):
            toks = tokenize(f"{p.title} {p.text}")
            lengths.append(len(toks))
            for term, tf in Counter(toks).items():
                self.postings[term].append((i, tf))
        self.postings = dict(self.postings)
        n = len(self.passages)
        self.avgdl = (sum(lengths) / n) if n else 0.0
        # precompute the length part of the BM25 denominator per document
        self._norm = [k1 * (1 - b + b * dl / self.avgdl) if self.avgdl else k1 for dl in lengths]
        self.idf = {t: math.log(1 + (n - len(pl) + 0.5) / (len(pl) + 0.5)) for t, pl in self.postings.items()}
        self.max_idf = max(self.idf.values(), default=0.0)

    def __len__(self) -> int:
        return len(self.passages)

    def search(self, query: str, top_k: int = 3, rerank: bool = True, candidates: int = 20,
               count_unknown: bool = False) -> list[Hit]:
        """count_unknown: experiment. Query terms absent from the corpus count against
        coverage with the corpus's highest idf, instead of being ignored."""
        unique = list(dict.fromkeys(tokenize(query)))
        terms = [t for t in unique if t in self.postings]
        if not terms:
            return []
        total_idf = sum(self.idf[t] for t in terms)
        if count_unknown:
            total_idf += self.max_idf * (len(unique) - len(terms))
        scores: dict[int, float] = defaultdict(float)
        matched: dict[int, float] = defaultdict(float)
        k1 = self.k1
        for t in terms:
            idf = self.idf[t]
            for doc, tf in self.postings[t]:
                scores[doc] += idf * tf * (k1 + 1) / (tf + self._norm[doc])
                matched[doc] += idf
        top = heapq.nlargest(max(candidates, top_k), scores.items(), key=lambda kv: kv[1])
        hits = []
        for doc, s in top:
            cov = matched[doc] / total_idf if total_idf > 0 else 0.0
            hits.append(Hit(self.passages[doc], s, cov, s * cov if rerank else s))
        if rerank:
            hits.sort(key=lambda h: h.rank_score, reverse=True)  # stable: ties keep BM25 order
        return hits[:top_k]


def load_squad(path: Path) -> tuple[list[Passage], list[dict]]:
    """Each paragraph becomes a passage "{article}-{paragraph}"; returns passages and questions."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))["data"]
    passages, questions = [], []
    for ai, art in enumerate(data):
        title = art["title"].replace("_", " ")
        for pi, para in enumerate(art["paragraphs"]):
            pid = f"{ai}-{pi}"
            passages.append(Passage(pid, title, para["context"]))
            for qa in para["qas"]:
                questions.append({
                    "qid": qa["id"], "question": qa["question"], "passage_id": pid,
                    "impossible": bool(qa.get("is_impossible")),
                    "answers": [a["text"] for a in qa.get("answers", [])],
                })
    return passages, questions


SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(“])")


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE_SPLIT.split(text) if s.strip()]


def best_sentence(text: str, question: str) -> str:
    """The sentence sharing the most unique question terms; earliest wins ties."""
    q = set(tokenize(question))
    sentences = split_sentences(text) or [text.strip()]
    return max(sentences, key=lambda s: len(q & set(tokenize(s))))  # max() keeps the first maximum
