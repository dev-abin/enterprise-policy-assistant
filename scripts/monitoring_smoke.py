"""Run the development questions and one simulated failure to test monitoring."""

import argparse
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import run_cases

from policy_qa.config import load_settings
from policy_qa.service import Run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hold-seconds", type=int, default=60)
    args = parser.parse_args()
    if args.hold_seconds < 0:
        parser.error("hold-seconds must be nonnegative")
    original_args = sys.argv
    try:
        sys.argv = ["run_cases.py", "--split", "dev", "--metrics-port", "8001"]
        run_cases.main()
    finally:
        sys.argv = original_args

    def fail(*args):
        raise ConnectionError("Synthetic monitoring smoke-test outage")

    fake_llm = SimpleNamespace(
        model="synthetic",
        digest="synthetic",
        settings=load_settings(),
        search_call=fail,
    )
    run = Run(
        fake_llm,
        SimpleNamespace(corpus_hash="synthetic"),
        trace_dir=ROOT / ".runtime/observability/smoke-traces",
        prefix="synthetic-error",
        actor="synthetic_test",
    )
    try:
        run.start("Synthetic failure for monitoring verification")
    except ConnectionError:
        print(
            "Recorded one synthetic workflow error (not a model request).", flush=True
        )
    print(
        f"Exporter stays on http://127.0.0.1:8001/metrics for {args.hold_seconds}s",
        flush=True,
    )
    time.sleep(args.hold_seconds)


if __name__ == "__main__":
    main()
