"""Use ChatOllama with policy-specific validation, repair retries, and tracing."""

import json
import logging
import time

from httpx import Timeout
from langchain_ollama import ChatOllama
from ollama import Client

from . import metrics, telemetry
from .config import load_settings
from .limits import MAX_OUTPUT_REPAIRS
from .prompts import SEARCH
from .schemas import Search

logger = logging.getLogger(__name__)


def restrict_source_ids(output_schema, ids):
    """Allow only retrieved section IDs as sources, or none without evidence."""
    source_ids = output_schema.get("properties", {}).get("source_ids")
    if source_ids is not None:
        if ids:
            source_ids["items"] = {"type": "string", "enum": ids}
        else:
            source_ids["maxItems"] = 0
    return output_schema


def response_attributes(response):
    """Describe token use and where Ollama spent its time, without any text."""
    metadata = response.response_metadata
    values = {
        "gen_ai.usage.input_tokens": metadata.get("prompt_eval_count"),
        "gen_ai.usage.output_tokens": metadata.get("eval_count"),
    }
    for name in ("load", "prompt_eval", "eval"):
        nanoseconds = metadata.get(f"{name}_duration")
        if nanoseconds is not None:
            values[f"ollama.{name}_seconds"] = round(nanoseconds / 1e9, 3)
    return {key: value for key, value in values.items() if value is not None}


class Ollama:
    """Wrap ChatOllama with the output contracts used by the policy agents."""

    def __init__(self, model=None):
        """Check the installed model and configure the LangChain chat client."""
        self.settings = load_settings(model)
        self.model = self.settings.model
        self.url = self.settings.host.rstrip("/")
        tags = Client(host=self.url, trust_env=False, timeout=10).list()
        matches = [model for model in tags.models if model.model == self.model]
        if not matches:
            raise RuntimeError(f"Model {self.model} is not installed in Ollama")
        self.digest = matches[0].digest
        self.chat_model = ChatOllama(
            model=self.model,
            base_url=self.url,
            reasoning=False,
            num_ctx=self.settings.context_tokens,
            num_predict=self.settings.output_tokens,
            temperature=self.settings.temperature,
            seed=self.settings.seed,
            keep_alive=self.settings.keep_alive,
            client_kwargs={
                "trust_env": False,
                "timeout": Timeout(self.settings.timeout_seconds, connect=10),
            },
        )

    def structured(self, role, prompt, context, schema, trace):
        """Use native structured output and validate the agent's schema and citations."""
        ids = [e["chunk_id"] for e in context.get("evidence", [])]
        output_schema = restrict_source_ids(schema.model_json_schema(), ids)
        client = self.chat_model.with_structured_output(
            output_schema, method="json_schema", include_raw=True
        )

        def validate(result):
            """Validate the parsed payload and reject unknown source references."""
            answer = schema.model_validate(result["parsed"])
            if not set(getattr(answer, "source_ids", [])) <= set(ids):
                raise ValueError("Agent referenced an unknown evidence ID")
            return answer

        return self._generate(
            role, prompt, context, client, validate, trace, schema=output_schema
        )

    def search_call(self, context, trace):
        """Read and validate a native search tool call without executing it."""
        tool = {
            **Search.model_json_schema(),
            "title": "search_documents",
            "description": "Search company policy sections for relevant evidence.",
        }
        client = self.chat_model.bind_tools([tool])

        def validate(message):
            """Accept exactly one search call with valid query arguments."""
            calls = message.tool_calls
            if len(calls) != 1 or calls[0]["name"] != "search_documents":
                raise ValueError("Expected exactly one search_documents call")
            return Search.model_validate(calls[0]["args"])

        return self._generate(
            "researcher", SEARCH, context, client, validate, trace, tools=[tool]
        )

    def _generate(self, role, prompt, context, client, validate, trace, **contract):
        """Share three repair retries and native response tracing across model calls."""
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(context)},
        ]
        for attempt in range(MAX_OUTPUT_REPAIRS + 1):
            payload = {
                "request": {"model": self.model, "messages": list(messages), **contract}
            }
            attributes = {
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": self.model,
                "policy.role": role,
                "policy.attempt": attempt + 1,
            }
            with telemetry.span("model_call", attributes) as span:
                started = time.perf_counter()
                outcome = "error"
                try:
                    result = client.invoke(messages)
                    response = result["raw"] if isinstance(result, dict) else result
                    payload["response"] = response.model_dump(mode="json")
                    span.set_attributes(response_attributes(response))
                    if response.response_metadata.get("done_reason") == "length":
                        raise RuntimeError("Model output reached its token limit")
                    if isinstance(result, dict) and result["parsing_error"]:
                        raise result["parsing_error"]
                    validated = validate(result)
                    outcome = "success"
                    return validated
                except (ValueError, KeyError) as error:
                    outcome = "invalid"
                    payload["error"] = str(error)
                    telemetry.mark_error(span, error)
                    logger.warning(
                        "Invalid %s output in attempt %s: %s",
                        role,
                        attempt + 1,
                        type(error).__name__,
                    )
                    if attempt == MAX_OUTPUT_REPAIRS:
                        raise ValueError(
                            f"Invalid {role} output after repair: {error}"
                        ) from error
                    metrics.REPAIRS.labels(role).inc()
                    messages.append(
                        {
                            "role": "user",
                            "content": f"Correct your output to match the required schema or tool. Error: {error}",
                        }
                    )
                finally:
                    elapsed = time.perf_counter() - started
                    span.set_attribute("policy.outcome", outcome)
                    metrics.MODEL_CALLS.labels(role, outcome).inc()
                    metrics.MODEL_DURATION.labels(role).observe(elapsed)
                    payload["elapsed_seconds"] = round(elapsed, 3)
                    trace.emit(role, role, "model_call", payload)
