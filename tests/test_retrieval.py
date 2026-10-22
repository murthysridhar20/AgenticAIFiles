"""Tests for the Retriever protocol and the keyword stub retriever."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from orchestrai.retrieval.base import Retriever
from orchestrai.retrieval.keyword import KeywordRetriever, tokenize


@pytest.fixture(scope="module")
def retriever() -> KeywordRetriever:
    return KeywordRetriever()


def ids(evidence) -> list[str]:
    return [e.source_id for e in evidence]


def test_satisfies_retriever_protocol(retriever: KeywordRetriever) -> None:
    assert isinstance(retriever, Retriever)


def test_loads_the_four_policies(retriever: KeywordRetriever) -> None:
    assert retriever.policy_ids == ["POLICY-DL-01", "POLICY-KYC-02", "POLICY-REVIEW-04",
                                    "POLICY-RISK-03"]


def test_default_licence_query_finds_policy_dl_01(retriever: KeywordRetriever) -> None:
    evidence = retriever.retrieve("driving licence required fields expiry", k=3)
    assert ids(evidence) == ["POLICY-DL-01"]
    top = evidence[0]
    assert top.score == 1.0
    assert top.method == "keyword"
    assert 0 < len(top.snippet) <= 160


@pytest.mark.parametrize(
    ("query", "expected_top"),
    [
        ("registry verification mismatch", "POLICY-KYC-02"),
        ("jurisdiction IN-XX risk", "POLICY-RISK-03"),
        ("human review mandatory conflicting values", "POLICY-REVIEW-04"),
    ],
)
def test_each_policy_is_reachable(retriever: KeywordRetriever, query: str,
                                  expected_top: str) -> None:
    assert ids(retriever.retrieve(query, k=3))[0] == expected_top


def test_unrelated_query_returns_nothing(retriever: KeywordRetriever) -> None:
    assert retriever.retrieve("weather forecast banana", k=3) == []
    assert retriever.retrieve("", k=3) == []
    assert retriever.retrieve("the and of", k=3) == []  # stop words only


def test_k_limits_results(retriever: KeywordRetriever) -> None:
    query = "licence"
    assert len(retriever.retrieve(query, k=1)) == 1
    assert retriever.retrieve(query, k=0) == []


def test_results_are_deterministic_and_sorted(retriever: KeywordRetriever) -> None:
    first = retriever.retrieve("licence review risk verification", k=4)
    assert first == retriever.retrieve("licence review risk verification", k=4)
    scores = [e.score for e in first]
    assert scores == sorted(scores, reverse=True)


def test_tokenize_drops_stop_words_and_punctuation() -> None:
    assert tokenize("The licence MUST be valid-till!") == {"licence", "valid", "till"}


def test_missing_policy_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        KeywordRetriever(tmp_path / "nope")


def test_policy_without_id_line_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "bad.md").write_text("# No id here\nSome text\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        KeywordRetriever(tmp_path)
