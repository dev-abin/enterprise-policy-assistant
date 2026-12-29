"""Check that every dashboard query succeeds through Grafana."""

import argparse
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--job",
        choices=["policy_app", "policy_cases", "policy_api"],
        default="policy_app",
    )
    parser.add_argument("--expect-smoke", action="store_true")
    args = parser.parse_args()
    with httpx.Client(trust_env=False, timeout=15) as client:
        for url in (
            "http://127.0.0.1:9090/-/ready",
            "http://127.0.0.1:3000/api/health",
            "http://127.0.0.1:3100/ready",
            *(
                ["http://127.0.0.1:8080/metrics"]
                if args.job == "policy_api"
                else [
                    "http://127.0.0.1:8501/_stcore/health",
                    "http://127.0.0.1:8000/metrics",
                ]
            ),
        ):
            client.get(url).raise_for_status()
        response = client.get("http://127.0.0.1:3000/api/dashboards/uid/policy-qa")
        response.raise_for_status()
        dashboard = response.json()["dashboard"]
        queries = []
        for panel in dashboard["panels"]:
            for target in panel["targets"]:
                expr = (
                    target["expr"]
                    .replace("$job", args.job)
                    .replace("$__rate_interval", "1m")
                )
                response = client.get(
                    "http://127.0.0.1:3000/api/datasources/proxy/uid/policy-prometheus/api/v1/query",
                    params={"query": expr},
                )
                response.raise_for_status()
                result = response.json()
                if result["status"] != "success":
                    raise RuntimeError(result)
                queries.append(
                    {
                        "panel": panel["title"],
                        "query": expr,
                        "result": result["data"]["result"],
                    }
                )
        response = client.get("http://127.0.0.1:9090/api/v1/alerts")
        response.raise_for_status()
        alerts = response.json()["data"]["alerts"]
    if args.expect_smoke:
        by_panel = {q["panel"]: q["result"] for q in queries}
        assert float(by_panel["Questions asked"][0]["value"][1]) == 5
        outcomes = {
            r["metric"]["outcome"]: float(r["value"][1])
            for r in by_panel["Question outcomes"]
        }
        assert outcomes == {
            "answered": 3,
            "abstained": 1,
            "cancelled": 0,
            "error": 1,
        }, outcomes
        assert any(
            a["labels"]["alertname"] == "PolicyWorkflowError"
            and a["labels"].get("job") == args.job
            and a["state"] == "firing"
            for a in alerts
        ), alerts
    report = {
        "checked_at": datetime.now(ZoneInfo("Asia/Calcutta")).isoformat(),
        "job": args.job,
        "panels": len(dashboard["panels"]),
        "queries": queries,
        "alerts": alerts,
    }
    path = ROOT / ".runtime/observability/verification.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"Verified {len(queries)} queries across {len(dashboard['panels'])} panels via Grafana. Evidence: {path}"
    )


if __name__ == "__main__":
    main()
