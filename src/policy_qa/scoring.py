"""Score search results and answers against the benchmark questions."""

import re

NUMBER = r"\d+(?:[.,:]\d+)*"


def recall(sources, ranked, k):
    """Return the share of the needed sections that are among the first k results."""
    return len(set(sources) & set(ranked[:k])) / len(sources)


def reciprocal_rank(sources, ranked):
    """Return 1 if a needed section comes first, 1/2 if second, and so on."""
    ranks = [ranked.index(source) + 1 for source in sources if source in ranked]
    return 1 / min(ranks) if ranks else 0.0


def contains(text, wording):
    """Check for a wording as whole words, so that "3 days" is not found in "13 days"."""
    pattern = rf"(?<![\w.,]){re.escape(wording)}(?!\w|[.,:]\d)"
    return bool(re.search(pattern, text, re.IGNORECASE))


def missing_facts(answer, facts):
    """Return the facts for which the answer has none of the accepted wordings."""
    return [
        accepted
        for accepted in facts
        if not any(contains(answer, wording) for wording in accepted)
    ]


def unsupported_numbers(answer, *texts):
    """Return numbers in the answer that none of the texts contain."""
    known = {number for text in texts for number in re.findall(NUMBER, text)}
    return sorted(set(re.findall(NUMBER, answer)) - known)


def score_answer(record, result):
    """Name the outcome of one question: "correct", or what went wrong first.

    An unnecessary question to the user is noted separately, because the final
    answer can still be right.

    The checks are simple rules. They do not notice every false statement, so
    answers must be read as well.
    """
    final, needed = result["final"], record["sources"]
    evidence = {e["chunk_id"]: e["text"] for e in result["evidence"]}
    score = {
        "unneeded_question": result["clarified"] and not record.get("reply"),
        "found_sources": not needed or set(needed) <= set(evidence),
        "missing_facts": [],
        "unsupported_numbers": [],
    }
    if final is None:
        # It is waiting for a reply that the question set does not have.
        return {"outcome": "still_asking", **score}
    if final["status"] == "abstained":
        outcome = "correct" if record.get("abstain") else "not_answered"
        return {"outcome": outcome, **score}
    if record.get("abstain"):
        return {"outcome": "should_abstain", **score}
    if record.get("reply") and not result["clarified"]:
        return {"outcome": "did_not_ask", **score}
    score["missing_facts"] = missing_facts(final["answer"], record["facts"])
    score["unsupported_numbers"] = unsupported_numbers(
        final["answer"],
        record["question"],
        record.get("reply") or record.get("if_asked", ""),
        *(evidence.get(source, "") for source in final["source_ids"]),
    )
    if score["unsupported_numbers"]:
        outcome = "unsupported_number"
    elif score["missing_facts"]:
        outcome = "incomplete"
    elif not set(needed) <= set(final["source_ids"]):
        outcome = "missing_citation"
    else:
        outcome = "correct"
    return {"outcome": outcome, **score}
