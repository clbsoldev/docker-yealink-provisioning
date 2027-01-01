import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "image" / "app"))

import cdr  # noqa: E402
import cdr_storage  # noqa: E402

CONFIG = {
    "settings": {"timezone": "Europe/Berlin"},
    "sip_accounts": [
        {
            "id": "home",
            "user": "+4930000000",
            "notify": {"url": "http://hook.example.net/x", "events": ["missed"]},
        }
    ],
}
PHONEBOOK = """<YealinkIPPhoneDirectory><DirectoryEntry><Name>Doe, Jane (2)</Name>
<Telephone></Telephone><Telephone>01700000000</Telephone></DirectoryEntry>
</YealinkIPPhoneDirectory>"""


def params(call_id="100", caller="01700000000", number="01700000000"):
    query = (
        f"local=sip:030000000@sip.example.net&remote=sip:{number}@example.net"
        f"&caller={caller}&call_id={call_id}"
    )
    return cdr.parse_query(query)


class CdrTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "config.json").write_text(json.dumps(CONFIG), "utf-8")
        (root / "family.xml").write_text(PHONEBOOK, "utf-8")
        self.now = 1_800_000_000
        self.storage = cdr_storage.create_storage({"path": str(root / "db" / "cdr.db")})
        self.recorder = cdr.Recorder(
            self.storage, root / "config.json", root, clock=lambda: self.now
        )

    def send(self, event, seconds=1, **kwargs):
        self.now += seconds
        self.recorder.handle(event, params(**kwargs))

    def records(self):
        timezone = cdr.config_timezone(CONFIG)
        return [cdr.export_record(call, timezone) for call in self.storage.finished(100)]

    def test_missed_call(self):
        self.send("incoming_call")
        self.send("missed_call")
        self.send("call_terminated")  # a late second closing event is ignored
        [record] = self.records()
        self.assertEqual(record["event"], "missed")
        self.assertEqual(record["account"], "home")
        self.assertEqual(record["number"], "01700000000")
        self.assertEqual(record["name"], "Doe, Jane")
        self.assertEqual(record["duration"], 0)
        self.assertEqual(len(self.storage.due(self.now)), 1)

    def test_answered_and_outgoing_calls(self):
        self.send("incoming_call")
        self.send("call_established", seconds=5)
        self.send("call_terminated", seconds=42)
        self.send("outgoing_call", seconds=100, call_id="102", caller="Doe,%20John", number="030111")
        self.send("call_terminated", call_id="102")
        outgoing, answered = self.records()
        self.assertEqual((answered["event"], answered["duration"]), ("answered", 42))
        self.assertEqual((outgoing["event"], outgoing["direction"]), ("outgoing", "outgoing"))
        self.assertEqual((outgoing["name"], outgoing["duration"]), ("Doe, John", 0))
        self.assertEqual(self.storage.due(self.now), [])

    def test_repeated_and_lost_events(self):
        self.send("incoming_call")
        self.send("incoming_call")
        self.send("missed_call")
        self.send("missed_call", seconds=100, call_id="104")  # incoming_call got lost
        self.send("call_terminated", call_id="106")  # unknown call
        self.assertEqual(len(self.records()), 2)

    def test_reused_call_id(self):
        self.send("incoming_call")
        self.send("incoming_call", seconds=cdr.MAX_CALL_AGE + 1)
        self.send("missed_call")
        self.assertEqual(len(self.records()), 1)

    def test_webhook_retry(self):
        self.send("incoming_call")
        self.send("missed_call")

        def fail(*_):
            raise OSError("down")

        sent = []
        cdr.send_due(self.recorder, fail)
        cdr.send_due(self.recorder, lambda *args: sent.append(args))
        self.assertEqual(sent, [])  # not due yet
        self.now += 31
        cdr.send_due(self.recorder, lambda *args: sent.append(args))
        cdr.send_due(self.recorder, lambda *args: sent.append(args))
        [(url, payload, headers)] = sent
        self.assertEqual(url, "http://hook.example.net/x")
        self.assertEqual(payload["event"], "missed")

    def test_purge(self):
        self.send("incoming_call")
        self.send("missed_call")
        self.assertEqual(self.storage.purge(self.now + 1), 1)
        self.assertEqual(self.records(), [])

    def test_query_keeps_plus_and_csv_is_defused(self):
        self.assertEqual(cdr.parse_query("a=+49&b=x%20y"), {"a": "+49", "b": "x y"})
        record = dict.fromkeys(cdr.EXPORT_FIELDS, "")
        record.update(name="=1+1", number="+4930")
        self.assertIn(";+4930;'=1+1;", cdr.to_csv([record]))

    def test_invalid_config(self):
        with self.assertRaises(ValueError):
            cdr.validate({"sip_accounts": [{"id": "a", "notify": {"url": "file:///x"}}]})
        with self.assertRaises(ValueError):
            cdr_storage.create_storage({"type": "postgres"})

    def test_http(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), cdr.make_handler(self.recorder))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        query = "local=sip:030000000@x&remote=sip:01700000000@x&call_id=1"
        for event in ("incoming_call", "missed_call"):
            with urllib.request.urlopen(f"{base}/event/{event}?{query}") as response:
                self.assertEqual(response.status, 204)
        with urllib.request.urlopen(f"{base}/cdr.json") as response:
            self.assertEqual(json.load(response)[0]["name"], "Doe, Jane")


if __name__ == "__main__":
    unittest.main()
