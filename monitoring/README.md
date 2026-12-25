# Monitoring

The app exposes Prometheus metrics on a local port. Prometheus collects them every five seconds, and Grafana displays them on a provisioned dashboard.

Prometheus and Grafana run in Docker through the root `compose.yaml`. The app and Ollama run on the host, and Prometheus reaches the app through `host.docker.internal`.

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

| Service | Address |
|---|---|
| App | http://127.0.0.1:8501 |
| App metrics | http://127.0.0.1:8000/metrics |
| Grafana dashboard | http://127.0.0.1:3000/d/policy-qa/policy-qa |
| Prometheus targets | http://127.0.0.1:9090/targets |
| Prometheus alerts | http://127.0.0.1:9090/alerts |

All ports are bound to `127.0.0.1`. Grafana allows anonymous viewing and uses its default `admin` / `admin` login for editing, so change the password and access settings before exposing it on a network.

## Metrics

| Metric | Description |
|---|---|
| `policy_questions_started_total` | New questions; resuming after a clarification is not counted |
| `policy_questions_completed_total{outcome}` | Questions that were answered, abstained, cancelled, or failed |
| `policy_question_processing_seconds{outcome}` | Processing time per question, excluding time spent waiting for the user |
| `policy_invocations_total{outcome}` | Workflow starts and resumes, including those that paused |
| `policy_invocation_duration_seconds` | Duration of each start or resume |
| `policy_active_invocations` | Workflows currently running; paused questions are excluded |
| `policy_clarifications_total` | Pauses for user clarification |
| `policy_model_calls_total{role,outcome}` | Model calls by agent: success, invalid output, or error |
| `policy_model_call_duration_seconds{role}` | Duration of each model call, including output validation |
| `policy_output_repairs_total{role}` | Extra model calls made after invalid output |

Labels are limited to fixed agent and outcome names. Questions, document IDs, and run IDs are never used as labels.

Processing time covers retrieval, model calls, validation, and trace writes. It excludes UI rendering and application startup. A successful model call means the output was valid, not that the answer was correct.

## Dashboard

Use the **Process** selector to switch between the app (`policy_app`) and evaluation runs (`policy_cases`).

- Count panels show totals since the process started and reset when it restarts.
- Rate and latency panels stay empty until there is recent traffic.
- Percentiles are estimated from histogram buckets and need more than a few questions to be meaningful.

Example queries:

```promql
sum by (outcome) (policy_questions_completed_total{job="policy_app"})
sum by (role) (rate(policy_model_calls_total{job="policy_app"}[1m]))
histogram_quantile(0.95, sum by (le) (rate(policy_question_processing_seconds_bucket{job="policy_app",outcome=~"answered|abstained"}[5m])))
```

## Alerts

| Alert | Condition |
|---|---|
| `PolicyWorkflowError` | A question failed in the last five minutes |
| `PolicyAppExporterDown` | The app's metrics endpoint has been unavailable for one minute |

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

- **Empty dashboard:** check that the target is up in Prometheus and that the correct process is selected.
- **Port already in use:** stop the other process using port 8000 or 8501, or change `POLICY_METRICS_PORT` and the matching target in `prometheus.yml`.
- **Configuration changes not applied:** run `docker compose restart`.
- **Container problems:** run `docker compose ps` and `docker compose logs --tail=100`.
