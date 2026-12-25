# Step 2 verification: Prometheus and Grafana

## Current setup: Docker Compose

The monitoring stack was subsequently migrated to the root `compose.yaml` using
`prom/prometheus:v3.16.0` and `grafana/grafana:13.3.1`. Both containers passed their
health checks. Prometheus reaches the Windows app through `host.docker.internal`;
Grafana reaches Prometheus using the Compose service name. The Python app retains
its loopback-only exporter. Monitoring data now uses named Docker volumes.

Container `promtool` configuration and alert-rule tests passed. All 13 dashboard
queries passed through Grafana, and the real development smoke plus synthetic
failure reproduced the expected counts and firing workflow-error alert. All 47
Python regression tests passed after migration. The [Docker verification snapshot](2026-11-15-docker-verification.json)
records the query samples and alert state.

The native monitoring processes and 14 leftover native Grafana plugin workers were
stopped. The old installer/start/stop scripts and `.runtime/monitoring/` directory
(2.48 GB of archives, binaries, old data, and logs) were removed. The temporary
native dashboard generator was removed too. The Python app logs are now under
`.runtime/app/`; baseline reports and earlier verification evidence were retained.
Native metric history was not copied into the fresh Docker volumes.

## Historical native setup verification

Verified on 2026-11-15, Asia/Calcutta, in the learning branch working tree based on
`21ce40cc01871dd57b540dfae8da80e1a9db77eb` plus the uncommitted instrumentation changes.

- Prometheus 3.16.0 and Grafana 13.3.1 native Windows archives were downloaded from
  official release hosts and verified against their SHA-256 checksums.
- `promtool check config monitoring/prometheus.yml` passed, including both alert rules.
- `promtool test rules monitoring/tests/alerts.test.yml` passed, verifying error alerts
  and the one-minute target-down delay.
- All 47 Python tests passed, including workflow pause/resume/cancellation, error
  accounting, output repairs, exporter reuse, and disabled-listener behavior.
- Ruff and `pip check` passed.
- App health, app exporter, Prometheus readiness, and Grafana health returned HTTP 200.
- Grafana provisioned the Prometheus datasource and the 12-panel Policy QA dashboard.
- Every panel query (13 queries total) succeeded through Grafana's actual datasource
  proxy, not just directly against Prometheus. Validation used APIs; visual browser
  layout was not inspected.
- Four real Qwen development cases plus one explicitly synthetic graph failure
  produced five started questions, three answered, one abstained, one error,
  zero cancelled, one clarification pause, and zero active graph invocations at rest.
- The synthetic error triggered the live `PolicyWorkflowError` alert for `policy_cases`.
- Native stop/start was exercised. Shutdown included the venv Python interpreter
  child and Grafana worker processes, with identity checks before stopping.

The [saved query results](2026-11-15-verification.json) record the timestamp, queries,
returned samples, and live alert state. The development case runner is a separate
ephemeral process on port 8001; it becomes DOWN when the smoke run exits. This is
expected and does not mean the chat app's exporter on port 8000 has failed.

These checks demonstrate observability plumbing and accounting, not production
capacity or answer accuracy. No held-out evaluation was rerun. Inference was measured
while monitoring binaries were downloading/extracting, so these timings are not a
controlled estimate of instrumentation overhead.

See [setup, metric definitions, and learning exercises](../../monitoring/README.md).
