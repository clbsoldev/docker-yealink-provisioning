"""Call detail records from the action URLs of the base, with webhook notifications."""

import csv
import datetime
import io
import json
import logging
import os
import re
import signal
import sys
import threading
import time
import urllib.request
import xml.etree.ElementTree as ElementTree
import zoneinfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import cdr_storage
from contacts import format_number, normalize_number

LOG = logging.getLogger("cdr")

OPENING = {"incoming_call": "incoming", "outgoing_call": "outgoing"}
EVENTS = (*OPENING, "call_established", "call_terminated", "missed_call")
RESULTS = ("missed", "answered", "outgoing")
# The base counts call ids up; do not attach an event to an old call with the same id.
MAX_CALL_AGE = 12 * 3600
# A second closing or opening event within this time belongs to the same call.
DUPLICATE_WINDOW = 10
# Notifications are retried with a growing delay and dropped after one day.
MAX_RETRY_DELAY = 900
MAX_NOTIFY_AGE = 24 * 3600
EXPORT_LIMIT = 10000
EXPORT_FIELDS = (
    "event",
    "direction",
    "account",
    "local_number",
    "number",
    "name",
    "start",
    "duration",
    "call_id",
)


def read_config(path):
    config = json.loads(Path(path).read_text("utf-8"))
    validate(config)
    return config


def validate(config):
    """Check the settings used by this service. Messages must never contain secrets."""
    days = config.get("cdr", {}).get("retention_days", 90)
    if not isinstance(days, int) or days < 1:
        raise ValueError("cdr.retention_days: must be a positive number")
    for account in config.get("sip_accounts", []):
        notify = account.get("notify")
        if notify is None:
            continue
        where = f"sip_accounts.{account.get('id')}.notify"
        if not str(notify.get("url", "")).startswith(("http://", "https://")):
            raise ValueError(f"{where}: 'url' must be an http(s) URL")
        if set(notify.get("events", ["missed"])) - set(RESULTS):
            raise ValueError(f"{where}: unknown event, allowed: {', '.join(RESULTS)}")


def parse_query(query):
    """Like parse_qs, but keeps "+" as it is: it is part of E.164 numbers."""
    values = {}
    for part in query.split("&"):
        key, _, value = part.partition("=")
        values[unquote(key)] = unquote(value)
    return values


def uri_user(uri):
    """'sip:0123@example.net' -> '0123'."""
    return uri.split(":", 1)[-1].split("@", 1)[0].split(";", 1)[0]


def phonebook_names(directory, country_code):
    """Return {E.164 number: name} from the generated phonebook files."""
    names = {}
    for path in sorted(Path(directory).glob("*.xml")):
        try:
            root = ElementTree.parse(path).getroot()
        except (OSError, ElementTree.ParseError):
            continue
        for entry in root.iter("DirectoryEntry"):
            # Further entries of a contact are called "Name (2)".
            name = re.sub(r" \(\d+\)$", "", entry.findtext("Name", ""))
            for telephone in entry.iter("Telephone"):
                if number := normalize_number(telephone.text or "", country_code):
                    names.setdefault(number, name)
    return names


class Recorder:
    """Turn the events of the base into one record per call."""

    def __init__(self, storage, config_file, phonebook_dir, clock=time.time):
        self.storage = storage
        self.config_file = config_file
        self.phonebook_dir = phonebook_dir
        self.clock = clock
        self.lock = threading.Lock()
        self.wakeup = threading.Event()

    def handle(self, event, params):
        call_id = params.get("call_id", "")
        if event not in EVENTS or not call_id:
            return
        config = read_config(self.config_file)
        with self.lock:
            now = int(self.clock())
            account, local_number = self._account(config, uri_user(params.get("local", "")))
            call = self.storage.latest(account, call_id)
            if call and now - call["started"] > MAX_CALL_AGE:
                call = None
            running = call if call and call["result"] is None else None
            just_closed = (
                call and call["result"] is not None and now - call["ended"] <= DUPLICATE_WINDOW
            )

            if event in OPENING:
                direction = OPENING[event]
                if running and running["direction"] == direction:
                    return
                self._open(config, account, local_number, direction, params, now)
                return
            if running is None:
                if just_closed:
                    return
                # The opening event got lost, keep the call anyway.
                if event != "missed_call":
                    return
                running = self._open(config, account, local_number, "incoming", params, now)
            if event == "call_established":
                if running["answered"] is None:
                    self.storage.update(running["id"], answered=now)
                return
            self._close(config, running, now)

    def _account(self, config, user):
        country_code = config.get("settings", {}).get("country_code", "+49")
        wanted = normalize_number(user, country_code) or user
        for account in config.get("sip_accounts", []):
            for key in ("user", "auth_user"):
                value = str(account.get(key, ""))
                if value and (normalize_number(value, country_code) or value) == wanted:
                    return account["id"], user
        return "", user

    def _open(self, config, account, local_number, direction, params, now):
        settings = config.get("settings", {})
        country_code = settings.get("country_code", "+49")
        user = uri_user(params.get("remote", ""))
        # Anonymous callers have no number.
        normalized = normalize_number(user, country_code) if re.search(r"\d", user) else ""
        number = (
            format_number(normalized, settings.get("number_format", "national"), country_code)
            if normalized
            else user
        )
        name = phonebook_names(self.phonebook_dir, country_code).get(normalized, "")
        # "caller" is a number or a display name, depending on the direction.
        caller = params.get("caller", "")
        if not name and re.search(r"[^\d+*# ()/-]", caller):
            name = caller
        record = dict.fromkeys(cdr_storage.FIELDS)
        record.update(
            call_id=params["call_id"],
            account=account,
            local_number=local_number,
            direction=direction,
            number=number,
            name=name,
            started=now,
            attempts=0,
            next_attempt=0,
        )
        record["id"] = self.storage.add(record)
        return record

    def _close(self, config, call, now):
        if call["direction"] == "outgoing":
            result = "outgoing"
        else:
            result = "answered" if call["answered"] else "missed"
        notify = self._notify_settings(config, call["account"])
        wanted = notify is not None and result in notify.get("events", ["missed"])
        self.storage.update(
            call["id"],
            ended=now,
            result=result,
            notify="pending" if wanted else None,
            next_attempt=now,
        )
        LOG.info("Stored %s call of account '%s'", result, call["account"])
        if wanted:
            self.wakeup.set()

    @staticmethod
    def _notify_settings(config, account_id):
        for account in config.get("sip_accounts", []):
            if account.get("id") == account_id:
                return account.get("notify")
        return None


def export_record(call, timezone):
    start = datetime.datetime.fromtimestamp(call["started"], timezone)
    duration = call["ended"] - call["answered"] if call["answered"] else 0
    return {
        "event": call["result"],
        "direction": call["direction"],
        "account": call["account"],
        "local_number": call["local_number"],
        "number": call["number"],
        "name": call["name"],
        "start": start.isoformat(),
        "duration": duration,
        "call_id": call["call_id"],
    }


def config_timezone(config):
    return zoneinfo.ZoneInfo(config.get("settings", {}).get("timezone", "UTC"))


def to_csv(records):
    def safe(value):
        # Names and numbers come from outside, never let a spreadsheet run them.
        text = str(value)
        if text.startswith(("=", "+", "-", "@", "\t", "\r")) and not re.fullmatch(r"\+\d+", text):
            return f"'{text}"
        return text

    stream = io.StringIO()
    writer = csv.writer(stream, delimiter=";")
    writer.writerow(EXPORT_FIELDS)
    for record in records:
        writer.writerow([safe(record[field]) for field in EXPORT_FIELDS])
    return stream.getvalue()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirected POST would silently become a GET without the call data.
    def redirect_request(self, *args, **kwargs):
        return None


def post_json(url, payload, headers):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=10):
        pass


def send_due(recorder, send=post_json):
    """Send all due notifications. Webhook URLs are secrets and never logged."""
    config = read_config(recorder.config_file)
    timezone = config_timezone(config)
    now = int(recorder.clock())
    for call in recorder.storage.due(now):
        notify = recorder._notify_settings(config, call["account"])
        if notify is None:
            recorder.storage.update(call["id"], notify=None)
            continue
        try:
            send(notify["url"], export_record(call, timezone), notify.get("headers", {}))
        except Exception as error:  # network and HTTP errors, retried later
            attempts = call["attempts"] + 1
            expired = now - call["ended"] >= MAX_NOTIFY_AGE
            recorder.storage.update(
                call["id"],
                attempts=attempts,
                notify="failed" if expired else "pending",
                next_attempt=now + min(30 * 2 ** min(attempts - 1, 5), MAX_RETRY_DELAY),
            )
            LOG.warning(
                "Webhook of account '%s' failed (%s)%s",
                call["account"],
                type(error).__name__,
                ", giving up" if expired else "",
            )
        else:
            recorder.storage.update(call["id"], notify="sent")


def make_handler(recorder):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            try:
                if url.path.startswith("/event/"):
                    recorder.handle(url.path.removeprefix("/event/"), parse_query(url.query))
                    self._reply(204)
                elif url.path == "/health":
                    self._reply(200, '{"status": "ok"}\n', "application/json")
                elif url.path in ("/cdr.json", "/cdr.csv"):
                    self._export(url.path)
                else:
                    self._reply(404)
            except Exception as error:  # never leak details, keep serving
                LOG.error("Request failed: %s", type(error).__name__)
                self._reply(500)

        def _export(self, path):
            timezone = config_timezone(read_config(recorder.config_file))
            calls = recorder.storage.finished(EXPORT_LIMIT)
            records = [export_record(call, timezone) for call in calls]
            if path == "/cdr.csv":
                self._reply(200, to_csv(records), "text/csv; charset=utf-8")
            else:
                self._reply(200, json.dumps(records, ensure_ascii=False), "application/json")

        def _reply(self, status, body="", content_type="text/plain"):
            data = body.encode()
            self.send_response(status)
            if status != 204:
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if status != 204:
                self.wfile.write(data)

        def log_message(self, *args):
            pass  # nginx already writes the access log

    return Handler


def worker(recorder, stop):
    """Send notifications and delete old records."""
    last_purge = 0
    while not stop.is_set():
        recorder.wakeup.wait(15)
        recorder.wakeup.clear()
        try:
            send_due(recorder)
            if time.time() - last_purge >= 3600:
                days = read_config(recorder.config_file).get("cdr", {}).get("retention_days", 90)
                if removed := recorder.storage.purge(int(time.time()) - days * 86400):
                    LOG.info("Deleted %d record(s) older than %d days", removed, days)
                last_purge = time.time()
        except Exception as error:  # keep the loop alive, report only the error type
            LOG.error("Background run failed: %s", type(error).__name__)


def main():
    # stdout, because Docker's syslog driver tags everything on stderr as an error.
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout
    )
    config_file = Path(os.environ.get("CONFIG_FILE", "/config/config.json"))
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    try:
        config = read_config(config_file)
        storage = cdr_storage.create_storage(config.get("cdr", {}).get("database", {}))
    except (OSError, ValueError) as error:
        LOG.error("Cannot start: %s", error)
        sys.exit(1)

    recorder = Recorder(storage, config_file, data_dir / "phonebook")
    server = ThreadingHTTPServer(
        ("0.0.0.0", int(os.environ.get("CDR_PORT", "8080"))), make_handler(recorder)
    )
    stop = threading.Event()

    def shutdown(*_):
        stop.set()
        recorder.wakeup.set()
        threading.Thread(target=server.shutdown).start()

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, shutdown)
    threading.Thread(target=worker, args=(recorder, stop), daemon=True).start()
    LOG.info("Listening for call events")
    server.serve_forever()


if __name__ == "__main__":
    main()
