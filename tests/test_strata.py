"""Tests for Strata local inference runtime support in macos-llm-monitor."""
import importlib.util
import json
import os
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
COLLECTOR = os.path.join(HERE, "..", "scripts", "llm-monitor.py")


def load_collector():
    spec = importlib.util.spec_from_file_location("macos_llm_monitor_strata_test", COLLECTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class MacOsStrataTests(unittest.TestCase):
    def setUp(self):
        self.mon = load_collector()
        self.mon.PORTS["strata"] = 8080
        self.mon.PORTS["llamacpp"] = 8080

    def test_classify_linux_and_macos(self):
        mon = self.mon
        with mock.patch.object(mon, "read", return_value=""), \
                mock.patch.object(mon, "_proc_exe", return_value="/usr/bin/strata"):
            self.assertIsNone(mon.classify("1", "strata", "/usr/bin/strata"))
            self.assertIsNone(mon.classify("2", "strata", "strata status"))
            self.assertEqual(mon.classify("3", "strata", "/opt/strata --serve"), "strata")
            self.assertEqual(mon.classify("4", "strata-hy4", "strata-hy4 --serve"), "strata")
            self.assertEqual(
                mon.classify("5", "python3", "python3 -m serve.server --engine strata --port 8080"),
                "strata",
            )
            self.assertIsNone(
                mon.classify("6", "python3", "python3 -m serve.server --engine other --port 8080")
            )

        self.assertIsNone(mon.mac_classify({
            "name": "strata", "comm": "/usr/local/bin/strata", "args": "/usr/local/bin/strata",
        }))
        self.assertIsNone(mon.mac_classify({
            "name": "strata", "comm": "/usr/local/bin/strata", "args": "strata monitor",
        }))
        self.assertEqual(mon.mac_classify({
            "name": "strata",
            "comm": "/Applications/Strata.app/Contents/MacOS/strata",
            "args": "/Applications/Strata.app/Contents/MacOS/strata --serve",
        }), "strata")
        self.assertEqual(mon.mac_classify({
            "name": "python3",
            "comm": "/Users/u/.local/share/strata/terminal/current/bin/python3",
            "args": "python3 -m serve.server --engine strata --port 8080",
        }), "strata")
        self.assertIsNone(mon.mac_classify({
            "name": "python3",
            "comm": "/usr/bin/python3",
            "args": "python3 -m serve.server --engine other",
        }))

    def test_strata_telemetry_and_solo_slots_and_unnamed_speed(self):
        mon = self.mon
        tel = {
            "instance": {"id": "s-1"},
            "model": {"id": "qwen3.8-flash-next-q2_0", "loaded": True, "context": 65536},
            "work": {
                "active": 1,
                "slots": [
                    {"slot": 0, "state": "decoding", "prompt_tokens": 1200, "generated": 300},
                    {"slot": 1, "state": "idle", "held_tokens": 500},
                ],
            },
            "rates": {"answer_tok_s": 85.0, "output_tokens_server_counter": 300},
            "recent": [
                {"id": "r1", "time": 100, "output_tokens": 100, "decode_ms": 2000.0},
                {"id": "r2", "time": 110, "output_tokens": 200, "decode_ms": 2000.0},
            ],
        }
        with mock.patch.object(mon, "http_json", side_effect=lambda _p, path: tel if path == "/v1/telemetry" else None):
            m1 = mon.strata_models([])[0]
            m2 = mon.strata_models([])[0]
        self.assertEqual(m1["context_used"], 1500)
        self.assertTrue(m1["generating"])
        self.assertEqual(m2["speed"]["count"], 2)
        self.assertAlmostEqual(m2["speed"]["avg"], 75.0)

        solo_tel = {
            "instance": {"id": "u-1"},
            "model": {"id": "", "loaded": True, "context": 32768},
            "work": {"active": 0, "slots": []},
            "rates": {"answer_tok_s": None, "output_tokens_server_counter": 100},
            "recent": [{"id": "u1", "time": 1, "output_tokens": 50, "decode_ms": 1000.0}],
        }
        solo_tel2 = dict(solo_tel, rates={"answer_tok_s": None, "output_tokens_server_counter": 160})
        slots = [{"id": 0, "n_ctx": 32768, "is_processing": True, "n_prompt_tokens": 4096}]

        def fake_solo(_p, path):
            if path == "/v1/telemetry":
                return solo_tel if next_idx[0] == 0 else solo_tel2
            return slots if path == "/slots" else None

        next_idx = [0]
        with mock.patch.object(mon.time, "monotonic", side_effect=[10.0, 12.0]), \
                mock.patch.object(mon, "http_json", side_effect=fake_solo):
            mon.strata_models([])
            next_idx[0] = 1
            mu = mon.strata_models([])[0]
        self.assertEqual(mu["context_used"], 4096)
        self.assertTrue(mu["generating"])
        self.assertEqual(mu["speed"]["count"], 1)
        self.assertAlmostEqual(mu["speed"]["now"], 30.0)

    def test_legacy_models_and_cmdline_fallback(self):
        mon = self.mon
        legacy = {
            "data": [
                {"id": "qwen-main", "limit": {"context": 32768},
                 "architecture": {"output_modalities": ["text"]}},
                {"id": "qwen-alias", "alias_of": "qwen-main"},
                {"id": "qwen-img", "architecture": {"output_modalities": ["image"]}},
            ],
        }
        slots = [{"id": 0, "n_ctx": 32768, "is_processing": True, "n_prompt_tokens": 2048}]
        with mock.patch.object(mon, "http_json", side_effect=lambda _p, path: legacy if path == "/v1/models" else slots if path == "/slots" else None):
            models = mon.strata_models([])
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0]["name"], "qwen-main")
        self.assertEqual(models[0]["context_used"], 2048)

        procs = [
            ("1", "python3", "python3 -m serve.server --engine strata"),
            ("2", "strata", "strata --serve --model /m/real.gguf"),
        ]
        self.assertEqual(mon.strata_model_from_cmdline(procs), "real")

    def test_port_8080_disambiguation_mac_and_linux(self):
        mon = self.mon
        groups = {
            "llamacpp": [("10", "llama-server", "llama-server --port 8080")],
            "strata": [("20", "strata", "strata --serve")],
        }
        table = {
            "10": {"pid": "10", "uid": os.getuid(), "name": "llama-server", "args": "llama-server --port 8080"},
            "20": {"pid": "20", "uid": os.getuid(), "name": "strata", "args": "strata --serve"},
            "30": {"pid": "30", "uid": os.getuid(), "name": "pi", "args": "pi"},
        }
        sockets = [
            {"pid": "10", "command": "llama-server", "state": "LISTEN", "local": 8080, "remote": None},
            {"pid": "30", "command": "pi", "state": "ESTABLISHED", "local": 50000, "remote": 8080},
        ]
        ports, clients = mon.mac_ports_and_clients(groups, sockets, table)
        self.assertEqual(ports["llamacpp"], 8080)
        self.assertNotIn("strata", ports)
        self.assertEqual(clients, {"llamacpp": ["pi"]})

        tcp_table = (
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
            "   0: 0100007F:9999 0100007F:1F90 01 00000000:00000000 00:00000000 00000000  1000        0 424242\n"
        )
        with mock.patch.object(mon, "read", side_effect=lambda p, d="": tcp_table if "/proc/net/tcp" in p else d), \
                mock.patch.object(mon, "socket_owners", return_value={"424242": "999"}), \
                mock.patch.object(mon, "trusted", return_value=True), \
                mock.patch.object(mon, "client_label", return_value="pi"):
            self.assertEqual(mon.clients_by_port(groups), {"llamacpp": ["pi"]})

    def test_free_models_unloads_strata_server_and_marks_bare_engine_manual(self):
        mon = self.mon
        with mock.patch.object(mon, "IS_MAC", False), \
                mock.patch.object(mon, "process_table", return_value={
                    "strata": [("1", "python3", "python3 -m serve.server --engine strata --port 9000")],
                }), \
                mock.patch.object(mon, "port_open", return_value=False), \
                mock.patch.object(mon, "http_post", return_value={}) as post:
            res = mon.free_models()
        post.assert_called_once_with(9000, "/v1/unload", {})
        self.assertEqual(res["freed"], ["Strata"])
        self.assertEqual(res["title"], "Model memory freed")

        with mock.patch.object(mon, "IS_MAC", False), \
                mock.patch.object(mon, "process_table", return_value={
                    "strata": [("2", "strata", "strata --serve")],
                }), \
                mock.patch.object(mon, "port_open", return_value=False):
            res2 = mon.free_models()
        self.assertEqual(res2["manual"], ["Strata"])
        self.assertEqual(res2["title"], "Nothing could be unloaded")

    def test_installed_runtimes_checks_xdg_not_path(self):
        mon = self.mon
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = os.path.join(tmp, "bin")
            os.makedirs(fake_bin)
            strata_fm = os.path.join(fake_bin, "strata")
            with open(strata_fm, "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(strata_fm, 0o755)
            empty_xdg = os.path.join(tmp, "xdg")
            os.makedirs(empty_xdg)
            with mock.patch.dict(os.environ, {"PATH": fake_bin, "XDG_DATA_HOME": empty_xdg, "HOME": tmp}), \
                    mock.patch.object(mon, "UNIT_DIRS", ()), \
                    mock.patch.dict(mon._installed, {"tick": 0, "found": {}}):
                self.assertFalse(mon.installed_runtimes()["strata"])
            os.makedirs(os.path.join(empty_xdg, "strata", "components"))
            with mock.patch.dict(os.environ, {"PATH": fake_bin, "XDG_DATA_HOME": empty_xdg, "HOME": tmp}), \
                    mock.patch.object(mon, "UNIT_DIRS", ()), \
                    mock.patch.dict(mon._installed, {"tick": 0, "found": {}}):
                self.assertTrue(mon.installed_runtimes()["strata"])


if __name__ == "__main__":
    unittest.main()
