# Prometheus and Grafana monitoring (Docker Desktop)

The Python process owns counters and histograms. Its HTTP exporter exposes them;
Prometheus scrapes and stores samples every five seconds. Grafana queries Prometheus.
Grafana does not read the application's JSONL traces or historical baseline files.

Prometheus and Grafana run in separate Linux containers managed by the root
`compose.yaml`. The Python app and Ollama stay on Windows. Docker Desktop must be
running with its Linux engine. Open a fresh terminal after installing Docker so its
CLI and credential helper are on PATH.

Published web ports bind to `127.0.0.1`. Inside the Compose network Grafana connects
to `http://prometheus:9090`. Prometheus reaches the Windows exporters through
`host.docker.internal:8000` and `host.docker.internal:8001`; container localhost would
refer to the container itself. The exporter and app remain separate processes.

## Start

Install project dependencies, then enable metrics in the repository-root `.env`:

```dotenv
POLICY_METRICS_ENABLED=true
POLICY_METRICS_PORT=8000
```

From the repository root in PowerShell:

```powershell
# Pull the pinned official images and start both monitoring services.
docker compose up -d --wait

# Keep the application in this terminal. The exporter starts before a browser connects.
.\.venv\Scripts\python.exe scripts/serve_app.py
```

The Python app is deliberately outside this Compose stack so it can reuse the
existing virtual environment and local Ollama setup. Start it once; do not launch a
second copy if the app is already running.

Restart any older application process first if it occupies port 8501 or 8000.
`streamlit run app.py` is still supported, but that entry point initializes the
exporter when a browser session first executes the app. The wrapper above starts
it immediately. Streamlit reruns reuse one exporter and one metric registry.
Changing the exporter port requires a process restart; port conflicts fail visibly.

- [App](http://127.0.0.1:8501).
- [App metrics](http://127.0.0.1:8000/metrics).
- [Prometheus targets](http://127.0.0.1:9090/targets).
- [Provisioned Grafana dashboard](http://127.0.0.1:3000/d/policy-qa/policy-qa).
- [Prometheus alerts](http://127.0.0.1:9090/alerts).

Grafana permits anonymous viewing on loopback. Its initial local administrator login
is `admin` / `admin`; change that password when signing in to edit. Dashboard and
data-source provisioning are version controlled; subsequent file provisioning can
overwrite UI edits, so export deliberate changes back into the repository.
Do not expose this configuration to a network or reuse the local default credentials.

## Generate traffic

Ask the app a direct question, an ambiguous question followed by clarification,
and an unsupported question. Watch `policy_app` in the dashboard's Process selector.

For repeatable development traffic in a separate terminal:

```powershell
.\.venv\Scripts\python.exe scripts/run_cases.py --split dev --metrics-port 8001 --hold-seconds 60
```

Select **policy_cases** in Grafana. The exporter stays alive for 60 seconds after
completion so Prometheus can scrape it. That exporter belongs to the case-runner
process; it does not share counters with the app on port 8000. When it exits its
target will be DOWN, while historical samples remain in Prometheus.

For four real development questions plus one explicitly synthetic graph failure:

```powershell
.\.venv\Scripts\python.exe scripts/monitoring_smoke.py --hold-seconds 60
```

This uses the current configured model (Qwen 3.5 4B by default). The synthetic
failure raises a connection error inside a separate graph run; it does not stop
Ollama or make a model request. Expect five questions started, three answered, one
abstained, one error, and one clarification pause if the real cases follow their
expected path. Use this for observability verification, not quality scoring.

## Metric meanings

| Metric | Meaning |
|---|---|
| `policy_questions_started_total` | Valid new questions after model/index initialization; resumes do not increment it |
| `policy_questions_completed_total{outcome}` | Terminal answered, abstained, cancelled, or error outcomes |
| `policy_question_processing_seconds` | Histogram of accumulated graph processing per terminal question, excluding time waiting for clarification |
| `policy_invocations_total{outcome}` | Every start/resume, including paused invocations |
| `policy_invocation_duration_seconds` | Histogram of individual graph invocations |
| `policy_active_invocations` | Currently executing graph calls; paused questions are not active |
| `policy_clarifications_total` | Number of clarification pauses |
| `policy_model_calls_total{role,outcome}` | All attempted model calls: success, invalid output, or runtime error |
| `policy_model_call_duration_seconds{role}` | Histogram of model attempt time including validation |
| `policy_output_repairs_total{role}` | Additional model attempts scheduled after invalid output; graph correction loops are distinct |

Only bounded role/outcome values are used as application labels. Prometheus adds
job and instance labels from its scrape configuration. User text, source IDs, model
digests, request/run IDs, and exception messages never become metric labels.

Question processing includes retrieval, inference, validation, and trace writes.
It excludes UI/network rendering, model/index client initialization, startup downloads,
invalid submissions, and errors before a workflow starts. On-demand model loading
inside a model call is included. These metrics do not cover every frontend failure.
In-memory counters reset on process restart; Prometheus retains historical samples.
Abstention and clarification are normal outcomes, not runtime errors.
Model-call success means the contract validated, not that the policy answer is correct.

## Read the dashboard

- Count panels are cumulative since the selected exporter started.
- Rate panels need at least two scrapes. No traffic can produce empty latency panels.
- p50/p95 panels use histogram bucket estimates for answered and abstained questions.
  They exclude cancellations/errors and are not meaningful quality or capacity evidence
  from just four questions. Longer runs also mix model-loading and warmed calls.
- The expected longer clarification case makes two invocations and six model calls;
  human waiting is excluded from processing latency.
- Process isolation keeps app and development traffic separate; select the correct job.

Useful PromQL (replace the job value as needed):

```promql
sum(policy_questions_started_total{job="policy_app"})
sum by (outcome) (policy_questions_completed_total{job="policy_app"})
sum by (role) (rate(policy_model_calls_total{job="policy_app"}[1m]))
histogram_quantile(0.95, sum by (le) (rate(policy_question_processing_seconds_bucket{job="policy_app",outcome=~"answered|abstained"}[5m])))
```

Alert rules show a workflow error observed within five minutes, and an unavailable
app exporter sustained for one minute. Alerts are visible in Prometheus; Alertmanager
and outbound notifications are not configured. The latency objective is deliberately
left unset until enough warm observations exist. The case-runner is ephemeral and
does not have a target-down alert.

## Stop, persistence, and troubleshooting

Stop the app with Ctrl+C in its terminal. Stop the monitoring containers:

```powershell
docker compose down
```

Named Docker volumes retain Prometheus samples and Grafana state across container
recreation and `docker compose down`. Prometheus retains three days of samples.
`docker compose down -v` also deletes those volumes and their data; use it only for
an intentional full reset. New container storage starts a fresh history; archived
native-run verification remains in `results/monitoring/`.

Use `docker compose ps` and `docker compose logs --tail=100` to inspect services.
If Grafana is empty, check Prometheus targets, the selected Process, and whether
enough scrape intervals have elapsed. A DOWN `policy_cases` target is normal when
no development runner is active. Bind mounts provide configuration and dashboards
read-only; edit their files in this repository, then run `docker compose restart`.

Verify all dashboard queries through Grafana's datasource proxy:

```powershell
.\.venv\Scripts\python.exe scripts/check_monitoring.py --job policy_app
```

For the controlled smoke run, while its exporter is still alive, use
`--job policy_cases --expect-smoke`. Verification output and synthetic traces are
stored under ignored `.runtime/observability/`.

## References

- [Prometheus Python HTTP exporter](https://prometheus.github.io/client_python/exporting/http/)
- [Histogram instrumentation](https://prometheus.github.io/client_python/instrumenting/histogram/)
- [Metric naming and cardinality](https://prometheus.io/docs/practices/naming/)
- [Grafana provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/)
- [Prometheus Docker installation](https://prometheus.io/docs/prometheus/latest/installation/)
- [Grafana Docker setup](https://grafana.com/docs/grafana/latest/setup-grafana/installation/docker/)
- [Docker Desktop host networking](https://docs.docker.com/desktop/features/networking/networking-how-tos/)
