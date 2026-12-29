"""Run the HTTP API, by default for this computer only."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import uvicorn

from policy_qa.config import load_settings

if __name__ == "__main__":
    settings = load_settings()
    uvicorn.run("policy_qa.api:app", host=settings.bind_address, port=settings.api_port)
