"""Generate provisioning files and phonebooks from config.json and write status.json."""

import json
import logging
import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

import phonebook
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


def write_phonebooks(config, book_ids, directory, previous):
    """Write one XML file per book. A failed or suddenly empty book keeps its last file.

    Returns ({book id: number of contacts}, {book id: error}).
    """
    contents, errors = phonebook.build(config)
    settings = {book["id"]: book for book in config.get("phonebooks", [])}
    old_counts = previous.get("phonebooks", {})
    options = {
        key: value
        for key, value in config.get("settings", {}).items()
        if key in ("number_format", "country_code")
    }
    counts = {}
    for book_id in book_ids:
        target = directory / f"{book_id}.xml"
        title = settings[book_id].get("name", book_id)
        entries = contents.get(book_id)
        old = old_counts.get(book_id, 0)
        if entries == [] and old and settings[book_id].get("accounts"):
            errors[book_id] = "no contacts found, keeping the last file"
            entries = None
        if entries is not None:
            write_atomic(target, phonebook.render_xml(title, entries, **options), 0o640, WEB_GID)
            counts[book_id] = len(entries)
            continue
        # The base expects a file for every configured book.
        if not target.exists():
            write_atomic(target, phonebook.render_xml(title, []), 0o640, WEB_GID)
            old = 0
        counts[book_id] = old
    for stale in directory.glob("*.xml"):
        if stale.stem not in book_ids:
            stale.unlink()
    return counts, errors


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

        counts, failed = write_phonebooks(config, books, data_dir / "phonebook", previous)

        status.update(
            ok=not failed,
            last_success=status["last_success"] if failed else status["last_run"],
            error="; ".join(f"phonebook {book}: {reason}" for book, reason in failed.items()),
            devices=sum(1 for name in files if name.endswith(".boot")),
            phonebooks=counts,
        )
        LOG.info("Generated %d provisioning file(s) and %d phonebook(s)", len(files), len(books))
        if failed:
            LOG.error(status["error"])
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
