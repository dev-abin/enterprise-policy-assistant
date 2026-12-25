# Monitoring

Monitoring shows how the app is behaving while it runs: how many questions it receives, how they end, how long they take, and whether anything is failing. It does not measure whether answers are correct; the [evaluation report](results/error_analysis.md) covers that.

## How it works

```mermaid
flowchart LR
    A[App<br/>port 8000/metrics] -->|read every 5 s| P[Prometheus<br/>port 9090]
    P -->|queries| G[Grafana<br/>port 3000]
    P --> R[Alert rules]
```

1. **The app** counts events in memory and publishes the current totals as a text page. It keeps no history.
2. **Prometheus** reads that page every five seconds and stores each value with a timestamp. It also checks the alert rules.
3. **Grafana** draws the dashboard by querying Prometheus. It does not store the metrics itself.

The app never sends data to Prometheus, so it keeps working when monitoring is stopped.

### Why Docker

Prometheus and Grafana are separate programs, not Python packages, so `requirements.txt` cannot install them. They can run without Docker, but Docker makes the setup simpler:

- One command starts both, with nothing else to install or configure by hand.
- [compose.yaml](compose.yaml) fixes their versions, so every machine runs the same setup.
- Their configuration is loaded from `monitoring/`, and their data stays in Docker volumes, separate from the project.

The app and Ollama run directly on the computer, where the Python environment and models are already installed. Inside a container, `localhost` means the container itself, so Prometheus reaches the app through `host.docker.internal`.

### Files

| File | Purpose |
|---|---|
| `compose.yaml` | Starts Prometheus and Grafana in Docker |
| `monitoring/prometheus.yml` | Which addresses to read, and how often |
| `monitoring/alerts.yml` | Alert conditions |
| `monitoring/tests/alerts.test.yml` | Alert tests, run in CI |
| `monitoring/grafana/provisioning/` | Connects Grafana to Prometheus and tells it where to find the dashboard |
| `monitoring/grafana/dashboards/policy-qa.json` | Dashboard panels and their queries |

## Start

Docker Desktop must be running. Enable metrics in `.env`:

```dotenv
POLICY_METRICS_ENABLED=true
POLICY_METRICS_PORT=8000
```

Then start the monitoring stack and the app:

```powershell
docker compose up -d --wait
.\.venv\Scripts\python.exe scripts/serve_app.py
```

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
| [Grafana dashboard](http://127.0.0.1:3000/d/policy-qa/policy-qa) | All the main numbers and charts together | Start here for a general view |

Use Grafana for everyday viewing. Use Prometheus to find out why a panel is empty, try a query, or check an alert.

If a number looks wrong, follow the data in order: the app metrics page, then the Prometheus target, then a Prometheus query, then the Grafana panel. The first place it is wrong is where the problem is.

All ports are bound to `127.0.0.1`. Grafana allows anonymous viewing and uses its default `admin` / `admin` login for editing, so change the password and access settings before exposing it on a network.

## Grafana dashboard

Use the **Process** selector to switch between the app (`policy_app`) and evaluation runs (`policy_cases`). Set the time range at the top right to include the period when questions were asked. Hover over the information icon on a panel for an explanation.

| Question | Panel | What to look for |
|---|---|---|
| Is the app reachable? | Status | **Up**. `policy_cases` is normally **Down**. |
| Are questions failing? | Question outcomes | `error` above 0. `abstained` is not a failure; it means the policies had no answer. |
| Is it slow? | Response time | p50 is the typical question, and p95 is the slowest 5%. |
| Which agent is slow? | Average model call time | The agent with the highest line |
| Is the model returning bad output? | Model call results, Output repairs | `invalid` or repairs above 0 |
| Are questions often unclear? | Clarification pauses | A high number compared with questions asked |

- The tiles show totals since the process started and reset when it restarts.
- The charts cover the last five minutes at each point, so they are empty when no question was asked recently.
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

Labels are limited to fixed agent and outcome names. Questions, document IDs, and run IDs are never used as labels.

Processing time covers retrieval, model calls, validation, and trace writes. It excludes UI rendering and application startup. A successful model call means the output was valid, not that the answer was correct.

## Alerts

| Alert | Condition |
|---|---|
| `PolicyWorkflowError` | A question failed in the last five minutes |
| `PolicyAppExporterDown` | The app's metrics endpoint has been unavailable for one minute |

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
docker compose down
```

Prometheus keeps three days of data in a Docker volume. Add `-v` to delete the stored Prometheus and Grafana data.

## Troubleshooting

- **Empty dashboard:** check that the target is up in Prometheus, that the correct process is selected, and that the time range includes recent questions.
- **Port already in use:** stop the other process using port 8000 or 8501, or change `POLICY_METRICS_PORT` and the matching target in `monitoring/prometheus.yml`.
- **Configuration or dashboard changes not applied:** run `docker compose restart`.
- **Container problems:** run `docker compose ps` and `docker compose logs --tail=100`.
