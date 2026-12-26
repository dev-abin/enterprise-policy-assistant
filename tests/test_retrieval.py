"""Check policy search against the real corpus and local embedding model."""

import pytest

from policy_qa.retrieval import PolicyIndex


@pytest.fixture(scope="module")
def index():
    return PolicyIndex()


@pytest.fixture(scope="module")
def policies(index):
    return index.readable_by([])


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
def test_question_finds_the_relevant_section(policies, query, expected):
    assert expected in [r["chunk_id"] for r in policies.search(query)]


def test_result_contains_the_policy_text_and_its_source(policies):
    result = policies.search("When must I submit my travel expense claim?", k=1)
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
    versions = [policy.version for policy in index.bundled.values()]
    stored = index.collection.get(where={"version": {"$in": versions}})
    assert sorted(m["chunk_id"] for m in stored["metadatas"]) == sorted(headings)


def test_result_count_is_limited(policies):
    assert len(policies.search("claims")) == 3
    assert len(policies.search("claims", k=2)) == 2
    # Asking for more sections than exist returns each one once.
    everything = [r["chunk_id"] for r in policies.search("claims", k=100)]
    assert sorted(everything) == sorted(policies.documents)


@pytest.mark.parametrize(
    "groups,restricted",
    [
        ([], set()),
        (["hr"], {"compensation"}),
        (["it"], {"administration"}),
        (["hr", "it"], {"compensation", "administration"}),
        (["unknown", "HR", ""], set()),
    ],
)
def test_search_returns_only_readable_documents(index, groups, restricted):
    policies = index.readable_by(groups)
    shared = set(index.bundled) - {"compensation", "administration"}
    # Ask for more than exists, in words that match the restricted text best.
    for query in ("Salary band for a senior engineer", "Emergency administrator"):
        found = policies.search(query, k=100)
        assert {e["document_id"] for e in found} == shared | restricted
        assert len(found) == len(policies.documents)


def test_restricted_section_does_not_use_up_a_result(index):
    # Filtering after the search would return fewer than three sections here.
    query = "What is the salary band for a senior engineer?"
    best = index.readable_by(["hr"]).search(query)[0]
    assert best["chunk_id"] == "compensation/salary-bands"
    assert len(index.readable_by([]).search(query)) == 3


def test_missing_policies_are_reported(tmp_path):
    with pytest.raises(ValueError, match="No policy sections found"):
        PolicyIndex(tmp_path)
