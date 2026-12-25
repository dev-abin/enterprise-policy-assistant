"""Check policy search against the real corpus and local embedding model."""

import pytest

from policy_qa.retrieval import PolicyIndex


@pytest.fixture(scope="module")
def index():
    return PolicyIndex()


@pytest.mark.parametrize(
    "query,expected",
    [
        ("When must I submit my travel expense claim?", "expenses/travel-deadline"),
        ("deadline for claiming medical treatment costs", "expenses/medical-deadline"),
        ("I am ill today, who do I tell?", "leave/sick-notice"),
        ("How often is permanent access reviewed?", "access/permanent-review"),
        (
            "Which team receives a suspected security incident report?",
            "incidents/reporting",
        ),
    ],
)
def test_question_finds_the_relevant_section(index, query, expected):
    assert expected in [r["chunk_id"] for r in index.search(query)]


def test_result_contains_the_policy_text_and_its_source(index):
    result = index.search("When must I submit my travel expense claim?", k=1)
    assert result == [
        {
            "chunk_id": "expenses/travel-deadline",
            "document_id": "expenses",
            "section_id": "travel-deadline",
            "text": "Travel expense claims\nEmployees must submit travel expense "
            "claims within 30 calendar days after returning from the trip.",
        }
    ]


def test_every_policy_section_is_indexed(index):
    headings = [
        f"{path.stem}/{line[3:].split(' | ')[0]}"
        for path in (index.root / "data/policies").glob("*.txt")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("## ")
    ]
    assert sorted(index.collection.get()["ids"]) == sorted(headings)


def test_result_count_is_limited(index):
    assert len(index.search("claims")) == 3
    assert len(index.search("claims", k=2)) == 2
    # Asking for more sections than exist returns each one once.
    everything = [r["chunk_id"] for r in index.search("claims", k=100)]
    assert sorted(everything) == sorted(index.documents)


def test_missing_policies_are_reported(tmp_path):
    with pytest.raises(ValueError, match="No policy sections found"):
        PolicyIndex(tmp_path)
