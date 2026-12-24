"""Container healthcheck: the last successful run must be recent enough."""

import json
import os
import sys
import time
from pathlib import Path


def check_sync():
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    status = json.loads((data_dir / "status" / "status.json").read_text("utf-8"))
    interval = max(60, int(os.environ.get("SYNC_INTERVAL", "3600")))
    return status["ok"] and time.time() - status["last_success"] < 2 * interval + 60


if __name__ == "__main__":
    try:
        healthy = check_sync()
    except (OSError, ValueError, KeyError):
        healthy = False
    sys.exit(0 if healthy else 1)
