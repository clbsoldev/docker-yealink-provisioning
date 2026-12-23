"""Container healthcheck, depending on the role of the container."""

import json
import os
import sys
import time
import urllib.request
from pathlib import Path


def check_web():
    with urllib.request.urlopen("http://127.0.0.1/health", timeout=3) as response:
        return response.status == 200


def check_sync():
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    status = json.loads((data_dir / "status" / "status.json").read_text("utf-8"))
    interval = max(60, int(os.environ.get("SYNC_INTERVAL", "3600")))
    return status["ok"] and time.time() - status["last_success"] < 2 * interval + 60


if __name__ == "__main__":
    role = Path("/tmp/role").read_text("utf-8").strip()
    try:
        healthy = check_web() if role == "web" else check_sync()
    except (OSError, ValueError, KeyError):
        healthy = False
    sys.exit(0 if healthy else 1)
