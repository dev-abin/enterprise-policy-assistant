"""Run a worker that processes uploaded policies."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from policy_qa.worker import app

if __name__ == "__main__":
    app.worker_main(
        [
            "worker",
            # One job at a time in this process. Celery's default needs Linux or macOS.
            "--pool=solo",
            # Without this, a worker reserves as many jobs as there are processor cores.
            "--concurrency=1",
            "--loglevel=INFO",
            f"--hostname=worker-{os.getpid()}@%h",
            "--without-gossip",
            "--without-mingle",
        ]
    )
