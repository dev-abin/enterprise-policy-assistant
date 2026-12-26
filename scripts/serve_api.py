"""Run the HTTP API on this computer only."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import uvicorn

from policy_qa.config import load_settings

if __name__ == "__main__":
    uvicorn.run("policy_qa.api:app", host="127.0.0.1", port=load_settings().api_port)
