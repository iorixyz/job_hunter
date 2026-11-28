"""BM25 relevance over the live job corpus.

Why this exists: a hand-written keyword list can never enumerate every phrasing
a company invents for a requirement. BM25 derives its vocabulary from the job
descriptions actually collected, so it adapts to company-specific wording for
free, and its IDF term automatically down-weights boilerplate that appears in
almost every posting ("equal opportunity employer", "reasonable accommodation").
The resume is used as the query.

Pure standard library, no model download, no network.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Dict, Iterable, List, Optional, Sequence

# Words that carry no discriminating signal in this domain. Combined with IDF
# this mostly matters for very short documents.
STOPWORDS = frozenset(
    """
    a an the and or but if then else of to in on at by for with from as is are was were be been being
    this that these those it its it's we you your our their they them he she his her
    will would can could should may might must shall do does did done have has had having
    not no nor so than too very s t just about into over after before under above between
    more most other some such only own same each few both any all because during
    within without across per via etc eg ie ability able strong good excellent experience
    experienced years year work working works role position job candidate candidates
    team teams including include includes new plus preferred required requirements
    you'll we're we'll i'm don't
    """.split()
)

# Keep tokens that look meaningful: letters/digits plus the punctuation used by
# technology names (C++, C#, .NET, node.js, gage-r&r is split naturally).
_TOKEN_RE = re.compile(r"[a-z][a-z0-9+#]*(?:[.\-_/][a-z0-9+#]+)*")


def tokenize(text: str) -> List[str]:
    """Lowercase word tokens with stopwords and single characters removed."""
    if not text:
        return []
    tokens = []
    for raw in _TOKEN_RE.findall(text.lower()):
        token = raw.strip(".-_/")
        if len(token) < 2 or token in STOPWORDS:
            continue
        tokens.append(token)
    return tokens


class BM25Index:
    """Okapi BM25 over a set of documents."""

    def __init__(self, documents: Sequence[str], k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.doc_tokens: List[List[str]] = [tokenize(doc) for doc in documents]
        self.n_docs = len(self.doc_tokens)
        self.doc_len = [len(tokens) for tokens in self.doc_tokens]
        self.avg_len = (sum(self.doc_len) / self.n_docs) if self.n_docs else 0.0
        self.term_freqs: List[Counter] = [Counter(tokens) for tokens in self.doc_tokens]

        doc_freq: Counter = Counter()
        for tokens in self.doc_tokens:
            doc_freq.update(set(tokens))
        # Standard BM25 IDF with the +1 shift that keeps it non-negative.
        self.idf: Dict[str, float] = {
            term: math.log(1.0 + (self.n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in doc_freq.items()
        }

    # ------------------------------------------------------------------ score
    def score_all(self, query: str) -> List[float]:
        """BM25 score of every document against ``query``."""
        return self.score_tokens(tokenize(query))

    def score_tokens(self, query_tokens: Sequence[str]) -> List[float]:
        if not self.n_docs:
            return []
        # Repeated query terms are counted once: the resume naturally repeats
        # its own keywords, and term frequency on the query side would otherwise
        # reward postings that echo the resume's phrasing.
        unique = set(query_tokens)
        scores = [0.0] * self.n_docs

        for term in unique:
            idf = self.idf.get(term)
            if not idf:
                continue
            for idx in range(self.n_docs):
                freq = self.term_freqs[idx].get(term)
                if not freq:
                    continue
                length = self.doc_len[idx] or 1
                denom = freq + self.k1 * (1.0 - self.b + self.b * length / (self.avg_len or 1.0))
                scores[idx] += idf * (freq * (self.k1 + 1.0)) / denom
        return scores

    def matched_terms(self, query: str, index: int, limit: int = 12) -> List[str]:
        """Highest-IDF query terms actually present in document ``index``."""
        present = set(tokenize(query)) & set(self.doc_tokens[index])
        ranked = sorted(present, key=lambda t: -self.idf.get(t, 0.0))
        return ranked[:limit]


def normalise_scores(scores: Sequence[float], low_pct: float = 0.05, high_pct: float = 0.99) -> List[float]:
    """Map raw BM25 scores onto 0..100 using robust percentile bounds.

    BM25 values are unbounded and corpus-relative, so they are not directly
    comparable across runs. A min/max stretch would let a single outlier decide
    the scale, so the 5th/95th percentiles are used as the anchors instead.
    """
    if not scores:
        return []
    ordered = sorted(scores)
    n = len(ordered)

    def pick(pct: float) -> float:
        if n == 1:
            return ordered[0]
        pos = max(0.0, min(1.0, pct)) * (n - 1)
        lo = int(math.floor(pos))
        hi = min(n - 1, lo + 1)
        frac = pos - lo
        return ordered[lo] * (1 - frac) + ordered[hi] * frac

    lo = pick(low_pct)
    hi = max(pick(high_pct), lo + 1e-9)
    return [max(0.0, min(100.0, (value - lo) / (hi - lo) * 100.0)) for value in scores]


def corpus_text(title: str, description: str = "", qualifications: str = "", team: str = "", extra_weight: int = 2) -> str:
    """Build the searchable text for one posting.

    The title is repeated so it carries more weight than the body under BM25's
    term-frequency term.
    """
    parts = [title] * max(1, extra_weight)
    if team:
        parts.append(team)
    if qualifications:
        parts.append(qualifications)
    if description:
        parts.append(description)
    return "\n".join(p for p in parts if p)
