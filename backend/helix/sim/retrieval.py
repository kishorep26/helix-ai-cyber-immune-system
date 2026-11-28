"""Runbook retrieval: Okapi BM25 over markdown sections (pure Python, no external index).

Runbooks are split on `##` headings so results point at a specific section. Lexical retrieval is
a deliberate choice: runbooks are short, keyword-dense, and full of exact identifiers
(`too many clients`, `OOMKilled`) where BM25 is strong and needs no embedding service.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

RUNBOOK_DIR = Path(__file__).parent / "runbooks"
_TOKEN = re.compile(r"[a-z0-9_]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "is",
        "are",
        "be",
        "with",
        "by",
        "as",
        "at",
        "it",
        "this",
        "that",
        "from",
        "not",
        "no",
        "do",
        "does",
        "any",
        "its",
        "into",
        "than",
        "then",
    ]
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP and len(t) > 1]


@dataclass(frozen=True)
class Chunk:
    runbook: str
    title: str
    section: str
    text: str


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float


def load_chunks(directory: Path = RUNBOOK_DIR) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(directory.glob("*.md")):
        raw = path.read_text()
        title = raw.splitlines()[0].lstrip("# ").strip()
        parts = re.split(r"^## ", raw, flags=re.MULTILINE)
        intro, sections = parts[0], parts[1:]
        chunks.append(Chunk(path.stem, title, "Overview", intro.strip()))
        for sec in sections:
            heading, _, body = sec.partition("\n")
            chunks.append(Chunk(path.stem, title, heading.strip(), body.strip()))
    return chunks


class BM25Index:
    def __init__(self, chunks: list[Chunk], k1: float = 1.4, b: float = 0.75) -> None:
        self.chunks = chunks
        self.k1, self.b = k1, b
        # Titles are repeated into each section so section hits inherit runbook context.
        self.docs = [tokenize(f"{c.title} {c.title} {c.section} {c.text}") for c in chunks]
        self.tf = [Counter(d) for d in self.docs]
        self.avgdl = sum(len(d) for d in self.docs) / max(len(self.docs), 1)
        df: Counter[str] = Counter()
        for d in self.docs:
            df.update(set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 3) -> list[Hit]:
        terms = tokenize(query)
        scored: list[Hit] = []
        for chunk, tf, doc in zip(self.chunks, self.tf, self.docs, strict=True):
            score = 0.0
            for term in terms:
                f = tf.get(term, 0)
                if not f:
                    continue
                norm = f + self.k1 * (1 - self.b + self.b * len(doc) / self.avgdl)
                score += self.idf[term] * f * (self.k1 + 1) / norm
            if score > 0:
                scored.append(Hit(chunk, round(score, 3)))
        scored.sort(key=lambda h: h.score, reverse=True)
        return scored[:k]


@lru_cache(maxsize=1)
def default_index() -> BM25Index:
    return BM25Index(load_chunks())
