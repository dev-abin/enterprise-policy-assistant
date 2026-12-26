"""Try uploads again that were given up after repeated technical problems."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from policy_qa.uploads import open_uploads
from policy_qa.worker import retry_dead_letters

if __name__ == "__main__":
    uploads = open_uploads()
    if uploads is None:
        sys.exit("Uploads are turned off")
    print(f"Queued {len(retry_dead_letters(uploads))} uploads again")
