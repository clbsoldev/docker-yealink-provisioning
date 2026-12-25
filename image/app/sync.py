"""Generate provisioning files from config.json and write status.json.

Phase 1: cfg files and empty phonebooks. The Google Contacts sync is added later.
"""

import json
import logging
import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

import provisioning

LOG = logging.getLogger("sync")
# GID of the "nginx" group in the official nginx image.
WEB_GID = int(os.environ.get("WEB_GID", "101"))


def write_atomic(path, content, mode, gid=None):
    """Write via temp file and rename, so nginx never serves a partial file."""
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(content)
    os.chmod(temp_name, mode)
    if gid is not None and os.geteuid() == 0:
        os.chown(temp_name, -1, gid)
    os.replace(temp_name, path)


def prepare_dirs(data_dir):
    for name in ("provision", "phonebook", "status"):
        directory = data_dir / name
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o755)


def read_status(path):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def run_once(config_file, data_dir, auth=None):
    """One generator run. On errors the last good files stay untouched."""
    prepare_dirs(data_dir)
    status_file = data_dir / "status" / "status.json"
    previous = read_status(status_file)
    status = {
        "ok": False,
        "last_run": int(time.time()),
        "last_success": previous.get("last_success", 0),
        "devices": previous.get("devices", 0),
        "phonebooks": previous.get("phonebooks", {}),
        "error": "",
    }
    try:
        config = json.loads(config_file.read_text("utf-8"))
        files, books = provisioning.build_files(config, auth)

        provision = data_dir / "provision"
        for name, content in files.items():
            write_atomic(provision / name, content, 0o640, WEB_GID)
        # Remove files of deleted devices, they contain credentials.
        for stale in [*provision.glob("*.cfg"), *provision.glob("*.boot")]:
            if stale.name not in files:
                stale.unlink()

        phonebook_dir = data_dir / "phonebook"
        titles = {book["id"]: book.get("name", book["id"]) for book in config.get("phonebooks", [])}
        for book_id in books:
            target = phonebook_dir / f"{book_id}.xml"
            if not target.exists():
                write_atomic(target, provisioning.empty_phonebook(titles[book_id]), 0o640, WEB_GID)
        for stale in phonebook_dir.glob("*.xml"):
            if stale.stem not in books:
                stale.unlink()

        status.update(
            ok=True,
            last_success=status["last_run"],
            devices=sum(1 for name in files if name.endswith(".boot")),
            phonebooks={book_id: 0 for book_id in books},
        )
        LOG.info("Generated %d provisioning file(s) and %d phonebook(s)", len(files), len(books))
    except provisioning.ConfigError as error:
        status["error"] = str(error)
        LOG.error("Invalid configuration: %s", error)
    except json.JSONDecodeError as error:
        status["error"] = f"config is not valid JSON (line {error.lineno})"
        LOG.error(status["error"])
    except Exception as error:  # keep the loop alive, report only the error type
        status["error"] = f"unexpected error: {type(error).__name__}"
        LOG.error(status["error"])
    write_atomic(status_file, json.dumps(status) + "\n", 0o644)
    return status["ok"]


def basic_auth_from_env():
    user = os.environ.get("BASIC_AUTH_USER", "")
    password = os.environ.get("BASIC_AUTH_PASSWORD", "")
    return (user, password) if user and password else None


def main():
    # stdout, because Docker's syslog driver tags everything on stderr as an error.
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout
    )
    config_file = Path(os.environ.get("CONFIG_FILE", "/config/config.json"))
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    interval = max(60, int(os.environ.get("SYNC_INTERVAL", "3600")))

    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())

    while not stop.is_set():
        run_once(config_file, data_dir, basic_auth_from_env())
        stop.wait(interval)


if __name__ == "__main__":
    main()
