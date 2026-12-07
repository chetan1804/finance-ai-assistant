"""Lexical retrieval (BM25) over ArthNivo's curated help knowledge base.

Why BM25 and not embeddings: the corpus is small (tens of passages), written
by us, and full of exact product terms (EMI, SIP, CSV). BM25 needs no model,
no vector database, no network call and no per-query cost, and its scores are
explainable. Answers are the retrieved passage itself (extractive), so the
assistant cannot hallucinate product behaviour. Swap in an embedding index
behind the same ``search`` signature if the corpus grows past a few hundred
passages or users start asking in paraphrase-heavy language.
"""

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


# Shipped inside the package: the container excludes data/ (a runtime volume).
KNOWLEDGE_PATH = Path(__file__).resolve().parent / "knowledge" / "arthnivo_help.json"
TOKEN = re.compile(r"[a-z0-9/]+")
STOPWORDS = frozenset(
    "a an and are as at be by can do does for from how i in is it me my of on "
    "or should the this to what when where which who why with you your explain tell".split()
)
# Minimum BM25 score for an answer; below it the assistant says it does not know.
MIN_SCORE = 2.0
K1, B = 1.5, 0.75


def _stem(token):
    for suffix in ("ing", "ed", "es", "s"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def tokenize(text):
    return [
        _stem(token)
        for token in TOKEN.findall(text.casefold())
        if token not in STOPWORDS
    ]


@dataclass(frozen=True)
class Passage:
    id: str
    title: str
    text: str


@dataclass(frozen=True)
class SearchHit:
    passage: Passage
    score: float


class BM25Index:
    def __init__(self, documents):
        self.passages = [
            Passage(doc["id"], doc["title"], doc["text"]) for doc in documents
        ]
        # Title and curated keywords are weighted twice: they name the topic.
        self.term_counts = [
            Counter(
                tokenize(doc["text"])
                + 2 * tokenize(doc["title"])
                + 2 * tokenize(" ".join(doc.get("keywords", [])))
            )
            for doc in documents
        ]
        self.lengths = [sum(counts.values()) for counts in self.term_counts]
        self.average_length = sum(self.lengths) / max(len(self.lengths), 1)
        document_frequency = Counter(
            term for counts in self.term_counts for term in counts
        )
        total = len(documents)
        self.idf = {
            term: math.log(1 + (total - freq + 0.5) / (freq + 0.5))
            for term, freq in document_frequency.items()
        }

    def score(self, query_terms, index):
        counts, length = self.term_counts[index], self.lengths[index]
        score = 0.0
        for term in set(query_terms):
            frequency = counts.get(term, 0)
            if not frequency:
                continue
            norm = frequency + K1 * (1 - B + B * length / self.average_length)
            score += self.idf[term] * frequency * (K1 + 1) / norm
        return score

    def search(self, query, limit=3):
        terms = tokenize(query)
        if not terms:
            return []
        hits = [
            SearchHit(passage, self.score(terms, index))
            for index, passage in enumerate(self.passages)
        ]
        hits = [hit for hit in hits if hit.score > 0]
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:limit]


@lru_cache(maxsize=1)
def get_index(path=KNOWLEDGE_PATH):
    with Path(path).open(encoding="utf-8") as handle:
        return BM25Index(json.load(handle))


CAPABILITY_QUESTION = re.compile(
    r"\bwhat\s+(can|do)\s+you\s+(do|answer|help)|\bhow\s+can\s+you\s+help\b", re.I
)


def answer_from_knowledge(query, min_score=MIN_SCORE):
    """Return the best passage when it clears the confidence bar, else None."""
    query = query or ""
    if CAPABILITY_QUESTION.search(query):
        query = f"{query} assistant features capabilities"
    hits = get_index().search(query, limit=1)
    if not hits or hits[0].score < min_score:
        return None
    return hits[0]
