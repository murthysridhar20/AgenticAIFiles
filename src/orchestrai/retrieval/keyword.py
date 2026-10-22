"""Stub keyword (token-overlap) retriever over data/policies.

Deliberately simple: the score of a policy is the fraction of query terms that appear
anywhere in it. There is no stemming and no ranking model. It exists so the pipelines can
run end to end before a real retriever is plugged in behind ``retrieval.base.Retriever``.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter

from orchestrai import config
from orchestrai.schemas import Evidence, PolicyId

_TOKEN = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    "a an and are as at be by for from if in is it may must not of on or that the this to with"
    .split()
)
_SNIPPET_CHARS = 160
_policy_id = TypeAdapter(PolicyId)


def tokenize(text: str) -> set[str]:
    """Lower-case word tokens minus stop words and single characters."""
    return {t for t in _TOKEN.findall(text.lower()) if len(t) > 1 and t not in _STOPWORDS}


@dataclass(frozen=True)
class PolicyDoc:
    """One loaded policy file."""

    source_id: str
    lines: tuple[str, ...]
    terms: frozenset[str]


def load_policies(policy_dir: Path) -> list[PolicyDoc]:
    """Load every ``*.md`` file in ``policy_dir``. The first line of a file must be its ID."""
    if not policy_dir.is_dir():
        raise FileNotFoundError(f"policy directory not found: {policy_dir}")
    docs = []
    for path in sorted(policy_dir.glob("*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines:
            raise ValueError(f"empty policy file: {path.name}")
        source_id = _policy_id.validate_python(lines[0].strip())
        body = tuple(line.strip() for line in lines[1:] if line.strip())
        terms = frozenset(tokenize(" ".join(body)))
        docs.append(PolicyDoc(source_id=source_id, lines=body, terms=terms))
    return docs


def _clean_line(line: str) -> str:
    return re.sub(r"^(#+\s*|>\s*|[-*]\s+|\d+\.\s+)", "", line).strip()


def _snippet(doc: PolicyDoc, overlap: set[str]) -> str:
    """The body line sharing the most terms with the query, trimmed to a fixed length."""
    best = max(doc.lines, key=lambda line: (len(tokenize(line) & overlap), -doc.lines.index(line)))
    text = _clean_line(best)
    return text if len(text) <= _SNIPPET_CHARS else text[: _SNIPPET_CHARS - 1] + "…"


class KeywordRetriever:
    """Token-overlap retriever. Deterministic: same query and corpus give the same result."""

    method = "keyword"

    def __init__(
        self,
        policy_dir: Path = config.POLICY_DIR,
        *,
        min_score: float = config.RETRIEVAL_MIN_SCORE,
    ) -> None:
        self._docs = load_policies(policy_dir)
        self._min_score = min_score

    @property
    def policy_ids(self) -> list[str]:
        """IDs of the loaded policies, in file order."""
        return [doc.source_id for doc in self._docs]

    def retrieve(self, query: str, k: int = config.RETRIEVAL_TOP_K) -> list[Evidence]:
        """Return up to ``k`` policies whose term overlap with ``query`` reaches ``min_score``."""
        query_terms = tokenize(query)
        if not query_terms or k <= 0:
            return []
        scored = []
        for doc in self._docs:
            overlap = query_terms & doc.terms
            score = len(overlap) / len(query_terms)
            if score >= self._min_score:
                scored.append((score, doc, overlap))
        scored.sort(key=lambda item: (-item[0], item[1].source_id))
        return [
            Evidence(source_id=doc.source_id, snippet=_snippet(doc, overlap),
                     score=round(score, 3), method=self.method)
            for score, doc, overlap in scored[:k]
        ]
