"""Load test the API with k6, starting a separate copy of it for each scenario.

Needs Ollama and Docker. Close other programs that use the model first.
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from redis import Redis

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from policy_qa.auth import Users

K6_IMAGE = "grafana/k6:2.4.0"
PORT = 8080
URL = f"http://127.0.0.1:{PORT}"
# A separate database, so that the app's entries are neither used nor deleted.
REDIS_URL = "redis://127.0.0.1:6379/14"
UNLIMITED = {"POLICY_API_MAX_WAITING": "1000", "POLICY_API_WAIT_SECONDS": "3600"}

# Each scenario: API settings, questions per minute, and seconds of new arrivals.
SCENARIOS = {
    "one-at-a-time": ({"POLICY_API_MAX_ACTIVE": "1", **UNLIMITED}, 60, 12),
    "two-at-a-time": ({"POLICY_API_MAX_ACTIVE": "2", **UNLIMITED}, 60, 12),
    "four-at-a-time": ({"POLICY_API_MAX_ACTIVE": "4", **UNLIMITED}, 60, 12),
    "overload-unlimited": (UNLIMITED, 20, 90),
    "overload-limited": ({}, 20, 90),
    "overload-cached": ({"POLICY_CACHE_ENABLED": "true"}, 20, 90),
}


def start_api(settings, active, folder):
    """Start the API with one test user, load the model, and return a token."""
    # Separate from the real accounts, and gone when the test ends.
    login = {"username": "load-test", "password": secrets.token_urlsafe(16)}
    users_file = Path(folder) / "users.json"
    Users(users_file).add(login["username"], login["password"])
    defaults = {
        "POLICY_API_PORT": str(PORT),
        "POLICY_API_MAX_ACTIVE": str(active),
        "POLICY_API_MAX_WAITING": "2",
        "POLICY_API_WAIT_SECONDS": "30",
        "POLICY_CACHE_ENABLED": "false",
        "POLICY_REDIS_URL": REDIS_URL,
        "POLICY_USERS_FILE": str(users_file),
        "POLICY_AUTH_SECRET": secrets.token_urlsafe(32),
        "POLICY_TOKEN_MINUTES": "120",
        "POLICY_UPLOADS_ENABLED": "false",
    }
    if settings.get("POLICY_CACHE_ENABLED") == "true":
        # Answers from an earlier run would make the cache look better than it is.
        Redis.from_url(REDIS_URL).flushdb()
    process = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts/serve_api.py")],
        env={**os.environ, **defaults, **settings},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(120):
            if process.poll() is not None:
                raise RuntimeError("The API did not start; run serve_api.py to see why")
            try:
                httpx.get(f"{URL}/health", timeout=1).raise_for_status()
                break
            except httpx.TransportError:
                time.sleep(0.5)
        response = httpx.post(f"{URL}/token", data=login, timeout=30)
        token = response.raise_for_status().json()["access_token"]
        httpx.post(
            f"{URL}/questions",
            json={"question": "Is there a dress code?"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=180,
        ).raise_for_status()
    except BaseException:
        process.kill()
        raise
    return process, token


def run_k6(per_minute, seconds, token):
    """Run k6 in Docker and return its report."""
    command = [
        *("docker", "run", "--rm", "-i"),
        *("-v", f"{ROOT / 'data'}:/data:ro"),
        *("-e", f"API_URL=http://host.docker.internal:{PORT}"),
        *("-e", f"PER_MINUTE={per_minute}", "-e", f"DURATION={seconds}s"),
        # Without a value, Docker takes it from the environment set below.
        *("-e", "ACCESS_TOKEN"),
        *(K6_IMAGE, "run", "--quiet", "-"),
    ]
    script = (ROOT / "load/questions.js").read_bytes()
    result = subprocess.run(
        command,
        input=script,
        capture_output=True,
        check=False,
        env={**os.environ, "ACCESS_TOKEN": token},
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-2000:])
    return json.loads(result.stdout.decode().strip().splitlines()[-1])


def in_seconds(values):
    if not values.get("count"):
        return {"count": 0}
    return {
        "count": values["count"],
        **{k: round(values[k] / 1000, 2) for k in ("min", "med", "p(95)", "max")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenarios", nargs="+", choices=SCENARIOS)
    parser.add_argument(
        "--active", type=int, default=1, help="Questions at once in overload scenarios"
    )
    parser.add_argument(
        "--per-minute", type=int, help="Send questions at a different rate"
    )
    parser.add_argument("--output", type=Path, help="Folder for JSON reports")
    args = parser.parse_args()
    try:
        httpx.get(f"{URL}/health", timeout=1)
        sys.exit(f"Port {PORT} is in use. Stop the running API first.")
    except httpx.TransportError:
        pass
    for name in args.scenarios:
        settings, per_minute, seconds = SCENARIOS[name]
        per_minute = args.per_minute or per_minute
        with tempfile.TemporaryDirectory() as folder:
            process, token = start_api(settings, args.active, folder)
            try:
                raw = run_k6(per_minute, seconds, token)
            finally:
                process.terminate()
                process.wait(30)
        report = {
            "scenario": name,
            "questions_at_once": int(
                settings.get("POLICY_API_MAX_ACTIVE", args.active)
            ),
            "questions_per_minute_sent": per_minute,
            "seconds_of_arrivals": seconds,
            "answered_seconds": in_seconds(raw["answered"]),
            "refused_seconds": in_seconds(raw["refused"]),
            "failed": raw["failed"],
            "answered_per_minute": round(
                raw["answered"].get("count", 0) / raw["minutes"], 1
            ),
            "total_minutes": round(raw["minutes"], 2),
        }
        print(json.dumps(report), flush=True)
        if args.output:
            args.output.mkdir(parents=True, exist_ok=True)
            path = args.output / f"{name}.json"
            path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
