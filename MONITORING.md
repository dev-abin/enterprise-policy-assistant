# Monitoring

Monitoring shows how the app is behaving while it runs: how many questions it receives, how they end, how long they take, and whether anything is failing. Request traces show where the time went in a single question. Monitoring does not measure whether answers are correct; the [quality report](results/baselines/2026-12-26-quality/README.md) covers that.

## How it works

```mermaid
flowchart LR
    A[App<br/>port 8000/metrics] -->|read every 5 s| P[Prometheus<br/>port 9090]
    P -->|queries| G[Grafana<br/>port 3000]
    P --> R[Alert rules]
    A -->|sends spans| T[Tempo<br/>port 3200]
    A -->|sends messages| L[Loki<br/>port 3100]
    T -->|traces| G
    L -->|logs| G
```

1. **The app** counts events in memory and publishes the current totals as a text page. It keeps no history.
2. **Prometheus** reads that page every five seconds and stores each value with a timestamp. It also checks the alert rules.
3. **Tempo** stores traces, which the app sends in the background with OpenTelemetry.
4. **Loki** stores log messages, which the app also sends in the background with OpenTelemetry.
5. **Grafana** draws the dashboard from Prometheus and shows traces from Tempo and logs from Loki. It does not store any of them itself.

The app keeps working when monitoring is stopped. Traces and logs from that time are lost, and the app prints a warning.

### Why Docker

Prometheus, Tempo, Loki, Grafana, Redis, and RabbitMQ are separate programs, not Python packages, so `requirements.txt` cannot install them. They can run without Docker, but Docker makes the setup simpler:

- One command starts them all, with nothing else to install or configure by hand.
- [compose.yaml](compose.yaml) fixes their versions, so every machine runs the same setup.
- Their configuration is loaded from `monitoring/`, and their data stays in Docker volumes, separate from the project.

Ollama runs directly on the computer, where its models are installed. The app can run there too, or in Docker. Inside a container, `localhost` means the container itself, so Prometheus reaches the app through `host.docker.internal`. This works for both, because the app uses the same ports in Docker.

### Files

| File | Purpose |
|---|---|
| `compose.yaml` | Starts Prometheus, Tempo, Loki, Grafana, the Redis cache, and the RabbitMQ queue in Docker, and optionally the app itself |
| `monitoring/prometheus.yml` | Which addresses to read, and how often |
| `monitoring/alerts.yml` | Alert conditions |
| `monitoring/tests/alerts.test.yml` | Alert tests, run in CI |
| `monitoring/tempo.yaml` | Where Tempo receives and stores traces, and for how long |
| `monitoring/loki.yaml` | Where Loki stores logs, and for how long |
| `src/policy_qa/cache.py` | Keeps search results and answers in Redis |
| `src/policy_qa/telemetry.py` | Creates spans in the app and sends them to Tempo |
| `src/policy_qa/logs.py` | Sends the log messages of the app to Loki |
| `monitoring/grafana/provisioning/` | Connects Grafana to Prometheus, Tempo, and Loki, and tells it where to find the dashboards |
| `monitoring/grafana/dashboards/` | Dashboard panels and their queries |

## Start

Docker Desktop must be running. Enable metrics, tracing, and logs in `.env`:

```dotenv
POLICY_METRICS_ENABLED=true
POLICY_METRICS_PORT=8000
POLICY_TRACING_ENABLED=true
POLICY_LOGS_ENABLED=true
```

To also keep search results and answers in Redis, add `POLICY_CACHE_ENABLED=true`.

Then start the monitoring stack and the app:

```powershell
docker compose up -d --wait
.\.venv\Scripts\python.exe scripts/serve_app.py
```

To run the app in Docker as well, use `docker compose --profile app up -d --wait` instead of both commands.

`serve_app.py` starts the metrics endpoint immediately. With `streamlit run app.py`, the endpoint starts when the first browser session connects.

Restart the app after changing its code. Streamlit reloads edited files while the app is running, which can start a second metrics server and make the counts wrong.

## Where to look

| Page | What it shows | What to check |
|---|---|---|
| [App](http://127.0.0.1:8501) | The chat page | Ask a question to create some data |
| [App metrics](http://127.0.0.1:8000/metrics) | The current totals, exactly as Prometheus reads them | The page opens, and the numbers rise after a question |
| [Prometheus targets](http://127.0.0.1:9090/targets) | Whether Prometheus can read each metrics page | `policy_app` is **UP** |
| [Prometheus query](http://127.0.0.1:9090/query) | The result of any query, as a table or graph | A metric has the value you expect |
| [Prometheus alerts](http://127.0.0.1:9090/alerts) | The state of each alert | Nothing is firing unexpectedly |
| [API metrics](http://127.0.0.1:8080/metrics) | The same totals for the HTTP API | Open while `serve_api.py` is running |
| [Worker metrics](http://127.0.0.1:8002/metrics) | Totals for uploaded policies | Open while `run_worker.py` is running |
| [RabbitMQ](http://127.0.0.1:15672) | Queues, waiting jobs, and connected workers. Sign in as `guest` with the password `guest`. | `documents` has one consumer for each running worker |
| [Grafana dashboard](http://127.0.0.1:3000/d/policy-qa/policy-qa) | All the main numbers and charts together | Start here for a general view |
| [Request traces](http://127.0.0.1:3000/d/request-traces/request-traces) | The steps of a single question | Find out why one question was slow or failed |
| [Logs](http://127.0.0.1:3000/d/logs/logs) | Messages from the app, the API, and the worker | Warnings and errors, in the order they happened |

Use Grafana for everyday viewing. Use Prometheus to find out why a panel is empty, try a query, or check an alert.

If a number looks wrong, follow the data in order: the app metrics page, then the Prometheus target, then a Prometheus query, then the Grafana panel. The first place it is wrong is where the problem is.

All ports are bound to `127.0.0.1`. Grafana allows anonymous viewing and uses its default `admin` / `admin` login for editing, so change the password and access settings before exposing it on a network.

## Grafana dashboard

Use the **Process** selector to switch between the app (`policy_app`), the HTTP API (`policy_api`), and evaluation runs (`policy_cases`). Set the time range at the top right to include the period when questions were asked. Hover over the information icon on a panel for an explanation.

| Question | Panel | What to look for |
|---|---|---|
| Is the app reachable? | Status | **Up**. `policy_api` and `policy_cases` are **Down** when not in use. |
| Are questions failing? | Question outcomes | `error` above 0. `abstained` is not a failure; it means the policies had no answer. |
| Is it slow? | Response time | p50 is the typical question, and p95 is the slowest 5%. |
| Which agent is slow? | Average model call time | The agent with the highest line |
| Is the model returning bad output? | Model call results, Output repairs | `invalid` or repairs above 0 |
| Are answers being reused? | Answer cache | `hit` rises when a question is repeated. `error` usually means Redis is unavailable. |
| Are searches being reused? | Retrieval cache, Average retrieval time | `hit` rises when the agents run and repeat a search. The gap between `hit` and `miss` is the time saved. |
| Is the API overloaded? | Refused requests, Running and waiting | `queue_full` rising while waiting stays at its limit. The API is protecting itself, but more questions arrive than it can answer. |
| How long do API users queue? | Average time in the queue | A rising line |
| Are uploads being processed? | Processed uploads, Unfinished uploads | Unfinished stays above 0 when the worker is not running. `failed` means the author must correct the file, and `abandoned` means a technical problem. |
| Were any uploads given up? | Jobs in RabbitMQ | `dead letters` above 0. Solve the problem, then run `scripts/retry_failed.py`. |
| Are uploads slow? | Average upload times | `waiting` rises when uploads arrive faster than the worker can process them. A second worker helps. |
| Are questions often unclear? | Clarification pauses | A high number compared with questions asked |

- The four upload panels show the worker and its queue, whichever process is selected.
- The tiles show totals since the process started and reset when it restarts.
- The charts cover the last five minutes at each point, so they are empty when no question was asked recently.
- Response time includes reused answers, which take a few milliseconds and lower the percentiles.
- Percentiles are estimated from histogram buckets and need more than a few questions to be meaningful.
- **Up** means that the metrics page responded, not that the chat page works.

## Prometheus queries

Paste a query into the [query page](http://127.0.0.1:9090/query) and switch between **Table** for the current value and **Graph** for its history.

| Query | Result |
|---|---|
| `up` | 1 for each process that Prometheus can read, otherwise 0 |
| `policy_questions_started_total` | Questions since each process started |
| `sum by (outcome) (policy_questions_completed_total{job="policy_app"})` | Totals for each outcome |
| `sum by (role) (increase(policy_model_calls_total{job="policy_app"}[5m]))` | Model calls by each agent in the last five minutes |

Counters only go up, so `increase` and `rate` are used to see recent activity. `increase` can return fractions because it estimates the value at the edges of the time window.

This query estimates the response time that 95% of recent questions stayed within:

```promql
histogram_quantile(0.95, sum by (le) (rate(policy_question_processing_seconds_bucket{job="policy_app",outcome=~"answered|abstained"}[5m])))
```

## Metrics

| Metric | Description |
|---|---|
| `policy_questions_started_total` | New questions; resuming after a clarification is not counted |
| `policy_questions_completed_total{outcome}` | Questions that were answered, abstained, cancelled, or failed |
| `policy_question_processing_seconds{outcome}` | Processing time per question, excluding time spent waiting for the user |
| `policy_active_invocations` | Workflows currently running; paused questions are excluded |
| `policy_clarifications_total` | Pauses for user clarification |
| `policy_model_calls_total{role,outcome}` | Model calls by agent: success, invalid output, or error |
| `policy_model_call_duration_seconds{role}` | Duration of each model call, including output validation |
| `policy_output_repairs_total{role}` | Extra model calls made after invalid output |
| `policy_answer_cache_total{outcome}` | Answer cache lookups for new questions: hit, miss, or error |
| `policy_api_waiting` | API requests waiting for a free slot |
| `policy_api_wait_seconds` | Time that accepted API requests waited |
| `policy_api_rejected_total{reason}` | API requests turned away: `queue_full` or `wait_timeout` |
| `policy_auth_refused_total{reason}` | Wrong name or password (`password`), or an invalid, expired, or removed user's token (`token`) |
| `policy_documents_processed_total{outcome}` | Attempts to process an upload: `done`, `failed`, `retried`, or `abandoned` |
| `policy_documents_unfinished` | Uploads waiting or being processed, reported by the worker and the API |
| `policy_document_wait_seconds` | Time from an upload until a worker started on it |
| `policy_document_processing_seconds` | Duration of each attempt |
| `rabbitmq_detailed_queue_messages_ready{queue}` | Jobs waiting in a queue, published by RabbitMQ itself |
| `rabbitmq_detailed_queue_messages_unacked{queue}` | Jobs that a worker has not finished |
| `policy_retrieval_duration_seconds{cache}` | Duration of each policy search, by cache outcome: hit, miss, error, or off |

Labels are limited to fixed agent, outcome, cache, and reason names. Questions, user names, document IDs, and run IDs are never used as labels.

Processing time covers retrieval, model calls, validation, and trace writes. It excludes UI rendering and application startup. A successful model call means the output was valid, not that the answer was correct.

## Traces

Metrics describe all questions together. A trace describes one question. It is made of spans, one for each step, with a start time and a duration:

```text
question                  10.89s
  researcher               7.03s
    model_call             1.17s   choose the search query
    retrieval              3.14s
    model_call             2.71s   assess the evidence
  writer                   1.08s
    model_call             1.08s
  verifier                 2.77s
    model_call             2.77s
```

In this example, retrieval was slowed by three seconds on purpose. It normally takes well under a second, so the trace shows the cause immediately.

### Find a trace

Open the [Request traces](http://127.0.0.1:3000/d/request-traces/request-traces) dashboard. Use **Process** to choose the app or evaluation runs, and **Show** to list only failed or slow questions. Select a question's start time to see its steps, then a step to see its attributes.

A new trace usually takes about 30 seconds to appear, and sometimes up to a minute.

For other searches, sign in to Grafana and open [Explore](http://127.0.0.1:3000/explore) with **Tempo** as the data source. Anonymous viewers cannot use Explore. Example TraceQL queries:

| Query | Result |
|---|---|
| `{ name = "question" }` | All questions |
| `{ name = "question" && duration > 15s }` | Slow questions |
| `{ status = error }` | Traces with a failed step, including repaired model output |
| `{ span.policy.outcome = "error" }` | Traces where a question or model call failed |
| `{ name = "model_call" && span.policy.outcome = "invalid" }` | Questions where the model returned bad output |
| `{ span.policy.run_id = "live-..." }` | Every trace for one run |

### Read a trace

- **Slow step:** follow the longest span at each level. A long `model_call` with a high `ollama.load_seconds` means that the model was being loaded, not that it was slow to answer.
- **Failed step:** the failed span and the spans above it are marked as errors, with the error type.
- **Reused answer:** the trace has a single `question` span with `policy.answer_cache` set to `hit`, because no agent ran.
- **Cached retrieval:** the `policy.cache` attribute on the `retrieval` span is `hit`, `miss`, `error`, or `off`.
- **Output repair:** a step has several `model_call` spans with increasing `policy.attempt`. Only the invalid attempts are marked as errors.
- **Clarification:** the question ends with the outcome `paused`, and the reply starts a new `resume` trace linked to it. Both have the same run ID, and the time spent waiting for the user is in neither.

Spans contain step names, durations, outcomes, token counts, error types, and the IDs of retrieved policy sections. Questions, policy text, answers, and error messages are never included.

## Logs

A log message says what happened at one moment. The [Logs](http://127.0.0.1:3000/d/logs/logs) page shows the messages of all processes together. Use **Process** to choose one of them, and **Show** to see only warnings and errors.

| Message | Level | Logged when |
|---|---|---|
| `Question answered`, `abstained`, `cancelled`, or `paused` | Info | A question ends or waits for a reply |
| `Question failed: ...` | Error | A question stops with an error of the given type |
| `Invalid ... output in attempt ...` | Warning | An agent returned output in the wrong format |
| `Question refused: ...` | Warning | The API was too busy |
| `Sign-in refused: password` | Warning | The name or password was wrong |
| `Cache unavailable: ...`, `Cache not updated: ...` | Warning | Redis did not respond |
| `Upload ...: done`, `failed`, or `retried` | Info | The worker finished an upload, found a mistake in the file, or will try again |
| `Upload ...: ...` with an error type | Warning | A technical problem stopped this attempt |
| `Upload ...: abandoned` | Error | The upload was given up |

**From a message to its trace:** select a message about a question, then **Show trace** under **Links**. The request traces page also lists the messages of the selected question below the timeline. Both work because each message contains the trace ID. Messages about uploads and sign-ins do not belong to a question, so they have no trace.

Messages contain the run ID, but never questions, policy text, answers, or user names. Of an error, only the type is sent. The full error appears in the output of the program that had it. Only messages of the app itself are sent, not those of libraries such as Streamlit or Celery.

To search the logs yourself, sign in to Grafana and open [Explore](http://127.0.0.1:3000/explore) with **Loki** as the data source. Example LogQL queries:

| Query | Result |
|---|---|
| `{service_name="policy_api"}` | All messages from the API |
| `{service_name=~"policy_.+"} \| detected_level="error"` | Errors in any process |
| `{service_name=~"policy_.+"} \| policy_run_id="live-..."` | Messages about one question |

## Audit log and request traces

Apart from its log messages, the app keeps two records of each question:

| | Audit log | Request trace |
|---|---|---|
| Written by | `src/policy_qa/traces.py` | `src/policy_qa/telemetry.py`, using OpenTelemetry |
| Answers | What was said and decided? | Where did the time go, and which step failed? |
| Contains | The user, prompts, evidence, drafts, reviews, and the final answer | Durations, outcomes, and token counts, without any text |
| Structure | A flat list of events in order | Nested steps, each with a start and end time |
| Stored in | One JSONL file for each question in `results/traces/` | Tempo, which can be searched across all questions |
| Kept for | Until the file is deleted | Three days |

The audit log also has timestamps and the duration of each model call, so the timing of one question can be worked out by hand. A request trace shows it directly and makes it possible to search, for example for every question slower than 15 seconds.

Both are for operators only. The audit log contains the text of restricted policies, and request traces contain the IDs of the sections that were found. Neither applies document permissions.

Use them together. Find a slow or failed question on the dashboard, copy its run ID, and open the file with the same name in `results/traces/` to read what happened.

[DESIGN.md](DESIGN.md#request-tracing) explains why Tempo was chosen over LangSmith and Langfuse.

## Alerts

| Alert | Condition |
|---|---|
| `PolicyWorkflowError` | A question failed in the last five minutes |
| `PolicyAppExporterDown` | The app's metrics endpoint has been unavailable for one minute |
| `PolicyUploadsStuck` | An upload has been unfinished for ten minutes, for example because no worker is running |
| `PolicyUploadsAbandoned` | A job is in the `documents.failed` queue |

An alert is **inactive** when its condition is false, **pending** while it waits for the required time, and **firing** once that time has passed. `PolicyAppExporterDown` also fires whenever the app is simply not running.

Alerts are visible in Prometheus. Notifications are not configured.

## Smoke test

With the monitoring stack and the app running, generate test traffic in a second terminal:

```powershell
.\.venv\Scripts\python.exe scripts/monitoring_smoke.py --hold-seconds 60
```

This runs the four development questions and one simulated failure, then keeps the metrics endpoint on port 8001 open for 60 seconds. During that time, check the dashboard queries and the alert from another terminal:

```powershell
.\.venv\Scripts\python.exe scripts/check_monitoring.py --job policy_cases --expect-smoke
```

The `policy_cases` target is down whenever no evaluation run is active.

## Stop

```powershell
docker compose --profile app down
```

This also stops the app if it runs in Docker.

Prometheus, Tempo, and Loki keep three days of data in Docker volumes. The cache is kept in memory only, so stopping it clears the cache. The upload queue is saved to a volume. Add `-v` to delete all volumes, including the users and uploads of the app in Docker.

## Troubleshooting

- **Empty dashboard:** check that the target is up in Prometheus, that the correct process is selected, and that the time range includes recent questions.
- **No traces:** check that `POLICY_TRACING_ENABLED` is `true`, restart the app, and look for export warnings in its output.
- **No logs:** check that `POLICY_LOGS_ENABLED` is `true` and restart the app. Loki needs about 20 seconds after it starts.
- **No cache hits:** check that `POLICY_CACHE_ENABLED` is `true` and restart the app. Ask exactly the same question again; a rephrased question is usually a miss. Abstentions and answers that needed a clarification are not stored.
- **The API or worker keeps restarting in Docker:** run `docker compose logs api worker`. The API needs `POLICY_AUTH_SECRET` and a running Ollama.
- **Upload stays at waiting:** start `scripts/run_worker.py`. It also picks up uploads from before it was started.
- **Upload failed with a technical problem:** look for `Upload` warnings in the output of the worker. After solving the problem, run `scripts/retry_failed.py`.
- **Outdated or incorrect cached answer:** run `docker compose restart redis` to clear the cache.
- **Port already in use:** stop the other process using port 5672, 8000, 8002, 8080, 8501, or 15672, or change `POLICY_METRICS_PORT`, `POLICY_WORKER_METRICS_PORT`, or `POLICY_API_PORT` and the matching target in `monitoring/prometheus.yml`.
- **Configuration or dashboard changes not applied:** run `docker compose restart`.
- **Container problems:** run `docker compose ps` and `docker compose logs --tail=100`.
