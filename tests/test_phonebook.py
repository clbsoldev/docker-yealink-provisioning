import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "image" / "app"))

import google_contacts  # noqa: E402
import phonebook  # noqa: E402
import sync  # noqa: E402
from contacts import Contact, SourceError, normalize_number  # noqa: E402

GROUP = "contactGroups/abc"


def person(name, numbers, labelled=True, email=None):
    entry = {
        "names": [{"displayName": name}],
        "phoneNumbers": [{"type": kind, "value": value} for kind, value in numbers],
    }
    if labelled:
        entry["memberships"] = [{"contactGroupMembership": {"contactGroupResourceName": GROUP}}]
    if email:
        entry["emailAddresses"] = [{"value": email}]
    return entry


def google_config():
    config = json.loads((ROOT / "examples" / "config.example.json").read_text("utf-8"))
    config["google"] = {"client_id": "id", "client_secret": "secret"}
    config["accounts"] = {
        "alice": {"source": "google", "refresh_token": "t", "labels": {"family": "Landline"}}
    }
    config["phonebooks"] = [
        {"id": "family", "name": "Family", "accounts": ["alice"], "primary": "alice"},
        {"id": "lab", "name": "Lab"},
    ]
    return config


PEOPLE = [
    person("Zoe & Co", [("home", "06181 12-34"), ("mobile", "0170 1111111"), ("workFax", "0611")]),
    person("Not Labelled", [("mobile", "0170 2222222")], labelled=False),
    person("No Number", []),
]


class NumberTest(unittest.TestCase):
    def test_normalization(self):
        for raw, expected in {
            "06181 / 12-34": "+4961811234",
            "+49 (0) 170 111": "+49170111",
            "0049 170 111": "+49170111",
            "116117": "116117",
            "n/a": "",
        }.items():
            self.assertEqual(normalize_number(raw), expected, raw)


class NumberPositionTest(unittest.TestCase):
    def test_numbers_keep_their_position(self):
        contact = Contact("A", {"mobile": ["+491", "+492"], "home": ["+493"]})
        xml = phonebook.render_xml("t", [contact], number_format="e164")
        entries = ET.fromstring(xml.encode()).findall("DirectoryEntry")
        self.assertEqual(
            [
                (e.findtext("Name"), [t.text or "" for t in e.findall("Telephone")])
                for e in entries
            ],
            [("A", ["", "+491", "+493"]), ("A (2)", ["", "+492", ""])],
        )


class NumberFormatTest(unittest.TestCase):
    def test_national_and_e164(self):
        contact = Contact("A", {"mobile": ["+49171"], "home": ["+43660"]})

        def numbers(**kwargs):
            root = ET.fromstring(phonebook.render_xml("t", [contact], **kwargs).encode())
            return [t.text or "" for t in root.iter("Telephone")]

        self.assertEqual(numbers(), ["", "0171", "+43660"])
        self.assertEqual(numbers(number_format="e164"), ["", "+49171", "+43660"])


class NameFormatTest(unittest.TestCase):
    def test_last_first_with_fallbacks(self):
        numbers = [{"type": "mobile", "value": "0170 1"}]
        people = [
            {
                "names": [{"displayName": "Jane Doe", "displayNameLastFirst": "Doe, Jane"}],
                "phoneNumbers": numbers,
            },
            {"organizations": [{"name": "ACME"}], "phoneNumbers": numbers},
        ]
        for name_format, expected in (("first_last", "Jane Doe"), ("last_first", "Doe, Jane")):
            contacts = google_contacts.to_contacts(people, name_format=name_format)
            self.assertEqual([c.name for c in contacts], [expected, "ACME"])
        self.assertEqual(google_contacts.to_contacts(people)[0].name, "Doe, Jane")


class MergeTest(unittest.TestCase):
    def test_merges_only_across_accounts(self):
        first = [
            Contact("Grandma", {"home": ["+491"]}),
            Contact("Grandpa", {"home": ["+491"]}),
            Contact("Bob", {"mobile": ["+492"]}),
        ]
        second = [Contact("Robert", {"mobile": ["+492"], "work": ["+493"]})]
        merged = phonebook.merge([first, second])
        self.assertEqual([c.name for c in merged], ["Bob", "Grandma", "Grandpa"])
        self.assertEqual(merged[0].all_numbers(), ["+492", "+493"])

    def test_shared_landline_with_different_mobiles_stays_separate(self):
        first = [Contact("A", {"mobile": ["+491"], "home": ["+490"]})]
        second = [Contact("B", {"mobile": ["+492"], "home": ["+490"]})]
        self.assertEqual(len(phonebook.merge([first, second])), 2)


class PhonebookSyncTest(unittest.TestCase):
    def run_sync(self, temp, config, **fetch):
        config_file = Path(temp) / "config.json"
        config_file.write_text(json.dumps(config), "utf-8")
        with mock.patch.object(google_contacts, "fetch", **fetch):
            ok = sync.run_once(config_file, Path(temp) / "data")
        status = json.loads((Path(temp) / "data" / "status" / "status.json").read_text("utf-8"))
        book = ET.parse(Path(temp) / "data" / "phonebook" / "family.xml")
        return ok, status, [entry.findtext("Name") for entry in book.iter("DirectoryEntry")]

    def test_label_filter_and_keeping_the_last_good_file(self):
        groups = {"landline": GROUP}
        with tempfile.TemporaryDirectory() as temp:
            ok, status, names = self.run_sync(temp, google_config(), return_value=(PEOPLE, groups))
            self.assertTrue(ok)
            self.assertEqual(names, ["Zoe & Co"])
            self.assertEqual(status["phonebooks"], {"family": 1, "lab": 0})

            for fetch in ({"side_effect": SourceError("HTTP 400")}, {"return_value": ([], groups)}):
                ok, status, names = self.run_sync(temp, google_config(), **fetch)
                self.assertFalse(ok)
                self.assertIn("phonebook family", status["error"])
                self.assertEqual(names, ["Zoe & Co"])
                self.assertEqual(status["phonebooks"]["family"], 1)

    def test_unknown_account_is_a_config_error(self):
        config = google_config()
        config["phonebooks"][0]["accounts"] = ["nobody"]
        with self.assertRaises(phonebook.ConfigError):
            phonebook.validate(config)


if __name__ == "__main__":
    unittest.main()
