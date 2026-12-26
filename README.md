# Enterprise Policy Assistant

A local question-answering assistant for company policies. Three agents retrieve policy evidence, draft an answer, and verify it before it reaches the user. The assistant asks a follow-up question when the answer depends on the user's situation, and declines to answer when the policies do not cover the request.

- **Cited answers:** every citation shows its source file and section.
- **Clarification:** an ambiguous question pauses the workflow and resumes with the user's reply.
- **Bounded execution:** searches, corrections, clarifications, and output repairs all have fixed limits.
- **Local inference:** runs on Ollama, with no external LLM API key.
- **Monitoring:** Prometheus metrics, alert rules, a provisioned Grafana dashboard, and OpenTelemetry request traces in Tempo.
- **HTTP API:** a FastAPI service that limits concurrent questions and refuses extra ones quickly when it is busy.
- **Caching:** optional Redis cache that answers a repeated question without running the model, and is skipped if Redis is unavailable.

Built with LangGraph, LangChain, Ollama, Chroma, FastAPI, and Streamlit. See [DESIGN.md](DESIGN.md) for the architecture and design decisions.

## Getting started

Requirements: Python 3.12 and [Ollama](https://ollama.com). Tested with Python 3.12.10 and Ollama 0.40.15 on Windows.

With Ollama running, execute these commands from the repository root in PowerShell:

```powershell
ollama pull qwen3.5:4b
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open [http://127.0.0.1:8501](http://127.0.0.1:8501). The first question downloads about 79 MB of embedding weights and builds the search index; later runs reuse both.

### Example questions

| Question | Behavior |
|---|---|
| When should I submit my travel expense claim? | Answers with a citation |
| When should I submit my claim? | Asks whether you mean travel or medical expenses |
| What is the monthly parking reimbursement limit? | Declines, because no policy covers it |

## Configuration

Settings are read from `.env` in the repository root. [.env.example](.env.example) lists every variable with its default, including the model, Ollama host, token limits, temperature, seed, and timeout.

Process environment variables override `.env`. Restart the app after changing a setting. All three agents use the same model, which must already be installed in Ollama.

## HTTP API

```powershell
.\.venv\Scripts\python.exe scripts/serve_api.py
```

Try it in the interactive documentation at [http://127.0.0.1:8080/docs](http://127.0.0.1:8080/docs), or from PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:8080/questions -Method Post -ContentType application/json -Body '{"question": "When must I submit my travel expense claim?"}'
```

| Request | Purpose |
|---|---|
| `POST /questions` | Ask a question. The reply has a `status`: `answered`, `abstained`, or `needs_clarification`. |
| `POST /questions/{run_id}/reply` | Answer a clarification with `{"action": "correct", "text": "..."}`, or send `{"action": "cancel"}`. |
| `GET /health` | Check that the service is running |
| `GET /metrics` | Totals for Prometheus |

By default, one question is answered at a time. To answer four, set `POLICY_API_MAX_ACTIVE=4` in `.env`, run this command, and restart Ollama:

```powershell
[Environment]::SetEnvironmentVariable('OLLAMA_NUM_PARALLEL', '4', 'User')
```

When too many questions arrive, the API replies with status 503 and a `Retry-After` header instead of making everyone wait. The [design document](DESIGN.md#http-api-and-backpressure) explains the limits and the load test results.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The tests use a mocked model, so Ollama is not required. The Redis expiry test is skipped unless `POLICY_TEST_REDIS_URL` is set. [CI](.github/workflows/ci.yml) runs them on pull requests and pushes to `master`, together with lint and monitoring configuration checks.

## Evaluation

```powershell
# Development questions
.\.venv\Scripts\python.exe scripts/run_cases.py --split dev

# Held-out questions
.\.venv\Scripts\python.exe scripts/run_cases.py --split eval
```

Each run needs Ollama and writes its results and traces to `results/`.

On the eight held-out questions, an earlier version of the workflow answered 7 correctly and declined both unsupported questions. The current prompts and execution limits have not been re-evaluated on that set. See the [evaluation report](results/error_analysis.md) for the scoring method and failure analysis, and the [latency baseline](results/baselines/2026-12-25-qwen4b/README.md) for current response times.

## Monitoring

The app can publish metrics for Prometheus and send request traces to Tempo. Both are viewed in Grafana, and all three run in Docker, together with the optional Redis cache. The [monitoring guide](MONITORING.md) explains how to start them, how they work, and what to check on each page.

## Project structure

| Path | Contents |
|---|---|
| `app.py`, `src/policy_qa/` | Streamlit app, HTTP API, agents, workflow graph, retrieval, caching, metrics, and tracing |
| `data/` | [Synthetic policies](data/README.md) and evaluation questions |
| `monitoring/` | Prometheus, alert, Tempo, and Grafana configuration |
| `scripts/` | Data generation, evaluation, monitoring, cache measurement, and load test utilities |
| `load/` | k6 load test script |
| `tests/` | Automated tests |
| `results/` | Evaluation results, latency baselines, and example traces |

## Limitations

- The bundled policies are synthetic, short, and free of conflicting versions.
- There is no authentication or document-level access control.
- Paused questions are held in memory and do not survive a restart.
