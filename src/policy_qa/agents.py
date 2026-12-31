"""Agent execution and validated agent-to-agent outputs."""

from . import telemetry
from .prompts import RESEARCH, VERIFY, WRITE
from .schemas import Draft, Research, Review


def context(state):
    """Collect the question, confirmed scope, evidence and agent feedback."""
    queries = state.get("queries")
    return {
        "question": state["question"],
        "user_clarification": state.get("scope", ""),
        "reviewer_feedback": state.get("feedback", ""),
        "evidence": state.get("evidence", []),
        "researcher_assessment": state.get("research", {}),
        # Only the researcher needs these, and only when it searches again.
        **({"earlier_queries": queries} if queries else {}),
    }


class Agents:
    """Run the researcher, writer and verifier and record their handoffs."""

    def __init__(self, llm, index, trace):
        """Connect the agents to the model, policy index and interaction trace."""
        self.llm, self.index, self.trace = llm, index, trace

    def research(self, state):
        """Search once and decide whether to write, search again, or ask the user.

        Return the decision, all evidence found so far, and the query.
        """
        with telemetry.span("researcher") as span:
            result, evidence, query = self._research(state)
            span.set_attribute("policy.action", result.action)
            return result, evidence, query

    def _research(self, state):
        """Choose a query, search the policies, and assess the evidence."""
        request = self.llm.search_call(context(state), self.trace)
        self.trace.emit("researcher", "retrieval_tool", "tool_call", request)
        with telemetry.span("retrieval", {"policy.search.k": request.k}) as span:
            found = self.index.search(request.query, request.k)
            span.set_attribute("policy.source_ids", [e["chunk_id"] for e in found])
        self.trace.emit(
            "retrieval_tool", "researcher", "tool_result", {"evidence": found}
        )
        # Keep what an earlier search found: it may answer another part.
        earlier = state.get("evidence", [])
        evidence = [*earlier, *(e for e in found if e not in earlier)]
        state = {**state, "evidence": evidence}
        result = self.llm.structured(
            "researcher", RESEARCH, context(state), Research, self.trace
        )
        recipient = {"write": "writer", "search": "researcher", "clarify": "human"}
        self.trace.emit(
            "researcher",
            recipient[result.action],
            "evidence",
            {"assessment": result.model_dump(), "evidence": evidence},
        )
        return result, evidence, request.query

    def write(self, state):
        """Draft an evidence-based answer or explain why the evidence is insufficient."""
        with telemetry.span("writer") as span:
            result = self.llm.structured(
                "writer", WRITE, context({**state, "queries": []}), Draft, self.trace
            )
            span.set_attribute("policy.abstain", result.abstain)
        self.trace.emit("writer", "orchestrator", "draft", result)
        return result

    def verify(self, state):
        """Check the draft against policy evidence and select the next action."""
        with telemetry.span("verifier") as span:
            result = self.llm.structured(
                "verifier",
                VERIFY,
                {**context({**state, "queries": []}), "draft": state["draft"]},
                Review,
                self.trace,
            )
            span.set_attribute("policy.verdict", result.verdict)
        recipient = {
            "retrieve": "researcher",
            "revise": "writer",
            "clarify": "human",
        }.get(result.verdict, "orchestrator")
        self.trace.emit("verifier", recipient, "review", result)
        return result
