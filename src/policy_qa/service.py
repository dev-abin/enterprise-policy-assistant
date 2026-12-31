import logging
import time
import uuid
from pathlib import Path

from langgraph.types import Command
from pydantic import ValidationError

from . import metrics, telemetry
from .agents import Agents
from .cache import GENERATION_SETTINGS, answer_key
from .graph import build_graph
from .limits import (
    GRAPH_STEP_LIMIT,
    MAX_CLARIFICATIONS,
    MAX_CORRECTIONS,
    MAX_OUTPUT_REPAIRS,
    MAX_SEARCHES,
)
from .prompts import PROMPT_VERSION
from .retrieval import ROOT
from .schemas import CachedAnswer, HumanReply
from .traces import Trace

logger = logging.getLogger(__name__)


class Run:
    """Manage one policy question, its graph state, and its interaction trace."""

    def __init__(
        self,
        llm,
        policies,
        trace_dir=None,
        prefix="live",
        actor="human",
        cache=None,
        user=None,
    ):
        """Set up a new run that can only use the policies it is given.

        Answers are reused only if a cache is given.
        """
        self.user = user
        self._llm, self._policies, self._cache = llm, policies, cache
        self.id = prefix + "-" + uuid.uuid4().hex
        self.trace = Trace(
            Path(trace_dir or ROOT / "results/traces") / (self.id + ".jsonl"), self.id
        )
        self.trace.emit(
            "orchestrator",
            "orchestrator",
            "metadata",
            {
                "model": llm.model,
                "model_digest": llm.digest,
                "corpus_sha256": policies.corpus_hash,
                "reply_actor": actor,
                "user": user.model_dump() if user else None,
                "prompt_version": PROMPT_VERSION,
                "context_tokens": llm.settings.context_tokens,
                "model_settings": llm.settings.model_dump(
                    include=GENERATION_SETTINGS
                    | {"model", "keep_alive", "timeout_seconds"}
                ),
                "limits": {
                    "searches": MAX_SEARCHES,
                    "clarifications": MAX_CLARIFICATIONS,
                    "corrections": MAX_CORRECTIONS,
                    "output_repairs": MAX_OUTPUT_REPAIRS,
                    "graph_steps": GRAPH_STEP_LIMIT,
                },
            },
        )
        self.graph = build_graph(
            Agents(llm, policies, self.trace), self.trace, llm.settings.verify_answers
        )
        self.config = {
            "configurable": {"thread_id": self.id},
            "recursion_limit": GRAPH_STEP_LIMIT,
        }
        self.state = {}
        self.pending = None
        self.failed = False
        self.started = False
        self._processing_seconds = 0.0
        self._attributes = {
            "policy.run_id": self.id,
            "policy.prompt_version": PROMPT_VERSION,
            "policy.corpus_sha256": policies.corpus_hash,
            "gen_ai.request.model": llm.model,
        }
        self._previous_span = None

    def may_continue(self, user, policies):
        """Check that nothing has changed for this user since the question paused.

        The run still searches the policies it started with, so it must end when the
        user's groups change, or when one of those policies is replaced.
        """
        return self.user == user and set(self._policies.versions) <= set(
            policies.versions
        )

    def start(self, question):
        """Validate the question and start the graph with an empty evidence state."""
        if self.started:
            raise ValueError("This run has already started")
        if not question.strip() or len(question) > 2000:
            raise ValueError("Enter a question of 1–2000 characters")
        self.started = True
        metrics.QUESTIONS.inc()
        self.trace.emit("user", "researcher", "question", {"text": question})
        return self._traced_invoke("question", lambda: self._answer(question))

    def resume(self, text="", cancel=False):
        """Continue a paused run with a clarification reply or cancellation."""
        if not self.pending or self.failed:
            raise ValueError("No resumable clarification is pending")
        reply = HumanReply(action="cancel" if cancel else "correct", text=text)
        # The answer depends on this reply as well as the question, so it is not cached.
        return self._traced_invoke(
            "resume", lambda: self._run_graph(Command(resume=reply.model_dump()))
        )

    def _answer(self, question):
        """Reuse a stored answer to the same question, or run the agents."""
        key = None
        if self._cache:
            key = answer_key(
                question, self._policies.corpus_hash, self._policies.access, self._llm
            )
            if self._reuse_answer(key, question):
                return
        self._run_graph(
            {
                "question": question,
                "scope": "",
                "evidence": [],
                "queries": [],
                "feedback": "",
                "clarifications": 0,
                "corrections": 0,
                "searches": 0,
            }
        )
        if key and not self.pending and self.state["final"]["status"] == "answered":
            entry = CachedAnswer(
                run_id=self.id,
                final=self.state["final"],
                evidence_ids=[e["chunk_id"] for e in self.state["evidence"]],
            )
            self._cache.set(key, entry.model_dump())

    def _reuse_answer(self, key, question):
        """Finish the run with a stored answer; return whether one was found."""
        outcome, value = self._cache.get(key)
        if outcome == "hit":
            try:
                entry = CachedAnswer.model_validate(value)
                evidence = [
                    self._policies.documents[chunk_id].model_dump()
                    for chunk_id in entry.evidence_ids
                ]
            except (ValidationError, KeyError):
                outcome = "error"
        metrics.ANSWER_CACHE.labels(outcome).inc()
        telemetry.set_attribute("policy.answer_cache", outcome)
        if outcome != "hit":
            return False
        self.state = {
            "question": question,
            "evidence": evidence,
            "final": entry.final.model_dump(),
        }
        # The original run holds the evidence and the draft for this answer.
        self.trace.emit(
            "orchestrator",
            "orchestrator",
            "metadata",
            {"answer_cache": "hit", "original_run_id": entry.run_id},
        )
        self.trace.emit("orchestrator", "user", "final", entry.final)
        return True

    def _run_graph(self, value):
        """Advance the graph until it finishes or pauses for the user."""
        result = self.graph.invoke(value, self.config)
        self.pending = (
            result["__interrupt__"][0].value if result.get("__interrupt__") else None
        )
        self.state = self.graph.get_state(self.config).values

    def _log(self, level, message, detail):
        """Log a message with the run ID, which also names the audit log file."""
        logger.log(level, message, detail, extra={"fields": {"policy.run_id": self.id}})

    def _traced_invoke(self, name, work):
        """Record one trace per start or resume, linked to the part before it."""
        attributes = {**self._attributes, "policy.outcome": "error"}
        with telemetry.span(name, attributes, self._previous_span) as span:
            self._previous_span = span.get_span_context()
            state = self._invoke(work)
            span.set_attribute(
                "policy.outcome", "paused" if self.pending else state["final"]["status"]
            )
            return state

    def _invoke(self, work):
        """Do the work, record its metrics, and trace failures before re-raising."""
        started = time.perf_counter()
        outcome = "error"
        metrics.ACTIVE.inc()
        try:
            work()
            outcome = "paused" if self.pending else self.state["final"]["status"]
            self._log(logging.INFO, "Question %s", outcome)
            return self.state
        except Exception as error:
            self.failed = True
            self.pending = None
            self._log(logging.ERROR, "Question failed: %s", type(error).__name__)
            self.trace.emit(
                "orchestrator",
                "user",
                "error",
                {"stage": "graph", "code": type(error).__name__, "message": str(error)},
            )
            raise
        finally:
            self._processing_seconds += time.perf_counter() - started
            metrics.ACTIVE.dec()
            if outcome == "paused":
                metrics.CLARIFICATIONS.inc()
            else:
                metrics.COMPLETED.labels(outcome).inc()
                metrics.PROCESSING.labels(outcome).observe(self._processing_seconds)
