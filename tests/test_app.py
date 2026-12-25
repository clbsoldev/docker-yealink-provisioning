import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "image" / "app"))

import sync  # noqa: E402
import provisioning  # noqa: E402


def example():
    return json.loads((ROOT / "examples" / "config.example.json").read_text("utf-8"))


class BuildFilesTest(unittest.TestCase):
    def test_example_config(self):
        files, books = provisioning.build_files(example())
        self.assertEqual(books, ["family", "lab"])
        self.assertEqual(set(files), {"y000000000146.cfg", "001565aabbcc.cfg", "001565aabbcc.boot"})
        self.assertEqual(
            files["001565aabbcc.boot"].splitlines(),
            [
                "#!version:1.0.0.1",
                'include:config "y000000000146.cfg"',
                'include:config "001565aabbcc.cfg"',
                "overwrite_mode = 0",
            ],
        )
        common = provisioning.parse_cfg(files["y000000000146.cfg"])
        self.assertEqual(common["static.auto_provision.repeat.enable"], "1")
        self.assertEqual(common["local_time.time_zone"], "+1")
        self.assertEqual(common["local_time.time_zone_name"], "Germany(Berlin)")
        device = provisioning.parse_cfg(files["001565aabbcc.cfg"])
        self.assertEqual(device["handset.2.remote_phonebook_access"], "1,2")
        self.assertEqual(device["handset.1.dial_out_default_line"], "1")
        self.assertEqual(device["custom.handset.date_format"], "3")
        self.assertTrue(files["001565aabbcc.cfg"].startswith("#!version:1.0.0.1\n"))

    def test_basic_auth_is_added(self):
        files, _ = provisioning.build_files(example(), ("phone", "secret"))
        common = provisioning.parse_cfg(files["y000000000146.cfg"])
        device = provisioning.parse_cfg(files["001565aabbcc.cfg"])
        self.assertEqual(common["static.auto_provision.server.password"], "secret")
        self.assertEqual(device["remote_phonebook.data.1.username"], "phone")

    def test_extra_overrides(self):
        config = example()
        config["devices"][0]["extra"] = {"account.1.label": "Override"}
        files, _ = provisioning.build_files(config)
        self.assertEqual(provisioning.parse_cfg(files["001565aabbcc.cfg"])["account.1.label"], "Override")

    def test_outbound_proxy(self):
        config = example()
        config["sip_accounts"][0].update(outbound_proxy="proxy.example.net", outbound_port=5060)
        files, _ = provisioning.build_files(config)
        device = provisioning.parse_cfg(files["001565aabbcc.cfg"])
        self.assertEqual(device["account.1.outbound_proxy_enable"], "1")
        self.assertEqual(device["account.1.outbound_proxy.1.address"], "proxy.example.net")
        self.assertEqual(device["account.1.outbound_proxy.1.port"], "5060")

    def test_invalid_references_and_injection(self):
        broken = [
            lambda c: c["devices"][0].update(accounts=["nope"]),
            lambda c: c["devices"][0].update(mac="xyz"),
            lambda c: c["devices"][0]["handsets"][0].update(phonebooks=["nope"]),
            lambda c: c["sip_accounts"][0].update(password="a\nb = 1"),
            lambda c: c["phonebooks"][0].update(id="../etc"),
        ]
        for mutate in broken:
            config = example()
            mutate(config)
            with self.assertRaises(provisioning.ConfigError):
                provisioning.build_files(config)


class SyncTest(unittest.TestCase):
    def test_keeps_last_good_files_and_removes_stale_ones(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / "data"
            config_file = Path(temp) / "config.json"
            config_file.write_text(json.dumps(example()), "utf-8")
            self.assertTrue(sync.run_once(config_file, data))

            config_file.write_text("{ broken", "utf-8")
            self.assertFalse(sync.run_once(config_file, data))
            self.assertTrue((data / "provision" / "001565aabbcc.cfg").exists())
            status = json.loads((data / "status" / "status.json").read_text("utf-8"))
            self.assertFalse(status["ok"])
            self.assertGreater(status["last_success"], 0)

            config = example()
            config["devices"][0]["mac"] = "001565000001"
            config_file.write_text(json.dumps(config), "utf-8")
            self.assertTrue(sync.run_once(config_file, data))
            self.assertFalse((data / "provision" / "001565aabbcc.cfg").exists())
            self.assertFalse((data / "provision" / "001565aabbcc.boot").exists())


if __name__ == "__main__":
    unittest.main()
