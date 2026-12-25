# Monitoring verification

[2026-11-15-smoke.json](2026-11-15-smoke.json) contains the dashboard query results and alert state after a smoke test of the Docker Compose stack, using Prometheus 3.16.0 and Grafana 13.3.1.

The test ran the four development questions and one simulated workflow failure:

| Check | Result |
|---|---|
| Questions started | 5 |
| Outcomes | 3 answered, 1 abstained, 1 error |
| Clarification pauses | 1 |
| Dashboard queries | 13 of 13 succeeded through Grafana |
| `PolicyWorkflowError` alert | Firing, as expected |

To repeat the test, follow the smoke test steps in the [monitoring guide](../../monitoring/README.md#smoke-test).
