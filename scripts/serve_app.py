"""Start the exporter before any browser connects, then run Streamlit in this process."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from streamlit.web import cli

from policy_qa.metrics import ensure_metrics_server

if __name__ == "__main__":
    ensure_metrics_server()
    sys.argv = ["streamlit", "run", str(ROOT / "app.py"), *sys.argv[1:]]
    cli.main()
