"""Container healthcheck.

sync: the last successful run must be recent enough.
cdr (first argument "cdr"): the HTTP service must answer.
"""

import json
import os
import sys
import time
import urllib.request
from pathlib import Path


def check_sync():
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    status = json.loads((data_dir / "status" / "status.json").read_text("utf-8"))
    interval = max(60, int(os.environ.get("SYNC_INTERVAL", "3600")))
    return status["ok"] and time.time() - status["last_success"] < 2 * interval + 60


def check_cdr():
    url = f"http://127.0.0.1:{os.environ.get('CDR_PORT', '8080')}/health"
    with urllib.request.urlopen(url, timeout=3) as response:
        return response.status == 200


if __name__ == "__main__":
    try:
        healthy = check_cdr() if sys.argv[1:] == ["cdr"] else check_sync()
    except (OSError, ValueError, KeyError):
        healthy = False
    sys.exit(0 if healthy else 1)
