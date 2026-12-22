"""macOS (Apple Silicon) collector: snapshots built from mocked ioreg, vm_stat,
sysctl, ps and lsof output and mocked runtime APIs. No real tool or runtime
runs, so these tests pass on Linux and macOS alike."""
import importlib.util
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("llm_monitor_macos", os.path.join(HERE, "..", "scripts", "llm-monitor.py"))
mon = importlib.util.module_from_spec(spec)
sys.modules["llm_monitor_macos"] = mon
spec.loader.exec_module(mon)

GIB = 2**30
UID = os.getuid()

# `ioreg -a -r -c IOAccelerator -d 1` on an M4 Pro (trimmed).
IOREG = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<array>
  <dict>
    <key>IOClass</key><string>AGXAcceleratorG16X</string>
    <key>model</key><string>Apple M4 Pro</string>
    <key>gpu-core-count</key><integer>20</integer>
    <key>PerformanceStatistics</key>
    <dict>
      <key>Device Utilization %</key><integer>63</integer>
      <key>Renderer Utilization %</key><integer>61</integer>
      <key>Tiler Utilization %</key><integer>12</integer>
      <key>In use system memory</key><integer>14495514624</integer>
      <key>Alloc system memory</key><integer>21474836480</integer>
      <key>recoveryCount</key><integer>0</integer>
    </dict>
  </dict>
</array>
</plist>
"""

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               81920.
Pages active:                            900000.
Pages inactive:                          800000.
Pages speculative:                        20000.
Pages throttled:                              0.
Pages wired down:                        300000.
Pages purgeable:                          10000.
"Translation faults":                 123456789.
Pages copy-on-write:                    2345678.
Pages zero filled:                    987654321.
Pages reactivated:                       123456.
Pages purged:                             12345.
File-backed pages:                       600000.
Anonymous pages:                        1120000.
Pages stored in compressor:              200000.
Pages occupied by compressor:             65536.
Decompressions:                           54321.
Compressions:                             98765.
Pageins:                                 111111.
Pageouts:                                   222.
Swapins:                                      0.
Swapouts:                                     0.
"""

SYSCTL = """hw.memsize: 51539607552
machdep.cpu.brand_string: Apple M4 Pro
kern.memorystatus_vm_pressure_level: 1
vm.swapusage: total = 2048.00M  used = 0.00M  free = 2048.00M  (encrypted)
iogpu.wired_limit_mb: 0
hw.ncpu: 14
"""

# ps -axo pid=,ppid=,uid=,rss=,pcpu=,time=,comm=   (rss in KiB, comm may hold spaces)
PS_STATS = f"""    1     0     0  12000   0.0   5:01.00 /sbin/launchd
  400     1   {UID}  60000   0.1   0:10.00 /Applications/Ollama.app/Contents/MacOS/Ollama
  401   400   {UID}  40000   0.2   0:20.00 /Applications/Ollama.app/Contents/Resources/ollama
  402   401   {UID} 9437184  85.0  12:34.56 /Applications/Ollama.app/Contents/Resources/ollama
  500     1   {UID} 2097152  3.0   1:00.00 /opt/homebrew/bin/llama-server
  600     1   {UID} 3145728  1.0   0:30.00 /opt/homebrew/Cellar/python@3.13/3.13.1/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python
  700     1   {UID} 900000   5.0   2:00.00 /Applications/LM Studio.app/Contents/MacOS/LM Studio
  701   700   {UID} 300000   0.5   0:05.00 /Applications/LM Studio.app/Contents/Frameworks/LM Studio Helper (Renderer).app/Contents/MacOS/LM Studio Helper (Renderer)
  800     1   {UID} 400000   0.0   0:01.00 /opt/homebrew/bin/python3.13
  900     1   {UID} 1500000  2.0   1-02:03:04.50 /Applications/Safari.app/Contents/MacOS/Safari
  950     1   {UID}  20000   0.3   0:02.00 /opt/homebrew/bin/opencode
  999     1   {UID + 1} 4000000 50.0   1:00.00 /usr/local/bin/llama-server
"""
PS_ARGS = """    1 /sbin/launchd
  400 /Applications/Ollama.app/Contents/MacOS/Ollama
  401 /Applications/Ollama.app/Contents/Resources/ollama serve
  402 /Applications/Ollama.app/Contents/Resources/ollama runner --model /Users/me/.ollama/models/blobs/sha256-abc --port 50123
  500 /opt/homebrew/bin/llama-server -m /Users/me/models/gemma-3-12b-it-Q4_K_M.gguf -c 8192 --port 8081
  600 /opt/homebrew/opt/python@3.13/bin/python3.13 -m mlx_lm.server --model mlx-community/Qwen3-8B-4bit --port 8090
  700 /Applications/LM Studio.app/Contents/MacOS/LM Studio
  701 /Applications/LM Studio.app/Contents/Frameworks/LM Studio Helper (Renderer).app/Contents/MacOS/LM Studio Helper (Renderer) --type=renderer
  800 /opt/homebrew/bin/python3.13 /Users/me/scripts/notebook.py
  900 /Applications/Safari.app/Contents/MacOS/Safari
  950 /opt/homebrew/bin/opencode
  999 /usr/local/bin/llama-server -m /Users/other/evil.gguf
"""

# lsof -nP +c 0 -iTCP -sTCP:LISTEN,ESTABLISHED -F pcnT
LSOF = """p401
collama
f3
n127.0.0.1:11434
TST=LISTEN
TQR=0
TQS=0
p402
collama
f5
n127.0.0.1:50123
TST=LISTEN
p500
cllama-server
f4
n*:8081
TST=LISTEN
p600
cPython
f7
n127.0.0.1:8090
TST=LISTEN
p950
copencode
f20
n127.0.0.1:52000->127.0.0.1:11434
TST=ESTABLISHED
f21
n127.0.0.1:52001->127.0.0.1:8081
TST=ESTABLISHED
p999
cllama-server
f4
n*:8080
TST=LISTEN
"""

TOOLS = {mon.IOREG: IOREG, mon.VM_STAT: VM_STAT.encode(), mon.SYSCTL: SYSCTL.encode(), mon.LSOF: LSOF.encode()}


def fake_run_bytes(outputs):
    def run(argv, timeout=3.0, limit=mon.MAC_TOOL_LIMIT):
        if argv[0] == mon.PS:
            return (PS_STATS if "-axo" in argv else PS_ARGS).encode()
        return outputs.get(argv[0], b"")
    return run


OLLAMA_PS = {"models": [{"name": "qwen3:14b", "model": "qwen3:14b", "size": 9 * GIB, "size_vram": 9 * GIB,
                         "context_length": 8192}]}


def fake_http_json(port, path, timeout=0.6):
    if port == 11434 and path == "/api/ps":
        return OLLAMA_PS
    if port == 8081 and path.startswith("/slots"):
        return [{"id": 0, "n_ctx": 8192, "n_prompt_tokens": 6144, "is_processing": True,
                 "next_token": [{"n_decoded": 100}], "params": {"n_predict": 512}}]
    if port == 1234:
        return {"models": []}
    return None


class MacCase(unittest.TestCase):
    def setUp(self):
        patches = [
            mock.patch.object(mon, "IS_MAC", True),
            mock.patch.object(mon, "run_bytes", fake_run_bytes(dict(TOOLS))),
            mock.patch.object(mon, "http_json", fake_http_json),
            mock.patch.object(mon, "prometheus", lambda *_a, **_k: {}),
            mock.patch.object(mon, "port_open", lambda port: port in (11434, 8081, 8090)),
            mock.patch.object(mon, "mac_footprint", lambda pid: None),
            mock.patch.object(mon, "mac_procargs", lambda pid: None),
            mock.patch.object(mon, "installed_runtimes", lambda every=30: {}),
            mock.patch.object(mon, "CPUS", 14),
            mock.patch.dict(mon.PORTS, dict(mon.DEFAULT_PORTS)),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        mon.MAC_PROCS.clear()
        self.addCleanup(mon.MAC_PROCS.clear)
        mon._mac_state.update(swapouts=None, time=None)
        for cache in (mon._quiet, mon._ticks, mon._speed, mon._last_output):
            cache.clear()

    def runtime(self, snap, rid):
        return next(runtime for runtime in snap["runtimes"] if runtime["id"] == rid)


class Parsers(MacCase):
    def test_ioreg_performance_statistics(self):
        gpu = mon.parse_ioreg(IOREG)
        self.assertEqual(gpu["name"], "Apple M4 Pro")
        self.assertEqual(gpu["cores"], 20)
        self.assertEqual((gpu["busy"], gpu["renderer"], gpu["tiler"]), (63.0, 61.0, 12.0))
        self.assertEqual(gpu["in_use"], 14495514624)
        self.assertEqual(gpu["allocated"], 20 * GIB)

    def test_ioreg_model_as_data_and_agx_preferred(self):
        import plistlib
        data = plistlib.dumps([
            {"IOClass": "OtherAccelerator", "PerformanceStatistics": {"Device Utilization %": 1}},
            {"IOClass": "AGXAcceleratorG15X", "model": b"Apple M3 Max\0",
             "PerformanceStatistics": {"Device Utilization %": 250, "In use system memory": -5}},
        ])
        gpu = mon.parse_ioreg(data)
        self.assertEqual(gpu["name"], "Apple M3 Max")
        self.assertEqual(gpu["busy"], 100.0)   # clamped
        self.assertIsNone(gpu["in_use"])       # negative is not real

    def test_ioreg_garbage(self):
        self.assertIsNone(mon.parse_ioreg(b""))
        self.assertIsNone(mon.parse_ioreg(b"not a plist"))
        self.assertIsNone(mon.parse_ioreg(b'<?xml version="1.0"?><plist version="1.0"><array/></plist>'))

    def test_vm_stat_and_used_memory(self):
        vm = mon.parse_vm_stat(VM_STAT)
        self.assertEqual(vm["page_size"], 16384)
        self.assertEqual(vm["pages wired down"], 300000)
        self.assertEqual(vm["translation faults"], 123456789)
        memory = mon.mac_memory(vm, 48 * GIB)
        # app (anonymous - purgeable) + wired + compressed
        self.assertEqual(memory["used"], (1120000 - 10000 + 300000 + 65536) * 16384)
        self.assertEqual(memory["compressed"], 65536 * 16384)

    def test_vm_stat_without_anonymous_pages(self):
        vm = mon.parse_vm_stat("Mach Virtual Memory Statistics: (page size of 4096 bytes)\n"
                               "Pages free: 1000.\nPages inactive: 1000.\nPages speculative: 0.\n")
        self.assertEqual(mon.mac_memory(vm, 3000 * 4096)["used"], 1000 * 4096)

    def test_sysctl_and_swap(self):
        values = mon.parse_sysctl(SYSCTL)
        self.assertEqual(values["hw.memsize"], "51539607552")
        self.assertEqual(values["machdep.cpu.brand_string"], "Apple M4 Pro")
        self.assertEqual(mon.parse_swapusage("total = 2048.00M  used = 1076.25M  free = 971.75M  (encrypted)"),
                         (2 * GIB, int(1076.25 * 2**20)))
        self.assertEqual(mon.parse_swapusage(""), (0, 0))

    def test_gpu_wired_limit(self):
        self.assertEqual(mon.gpu_wired_limit(48 * GIB), 36 * GIB)
        self.assertEqual(mon.gpu_wired_limit(24 * GIB), 16 * GIB)
        self.assertEqual(mon.gpu_wired_limit(48 * GIB, 40960), 40 * GIB)

    def test_ps_rows(self):
        table = mon.parse_ps(PS_STATS, PS_ARGS)
        lm = table["700"]
        self.assertEqual(lm["name"], "LM Studio")
        self.assertEqual(lm["rss"], 900000 * 1024)
        self.assertEqual(table["402"]["ticks"], 75456)
        self.assertEqual(table["900"]["ticks"], 9378450)
        self.assertIn("runner", table["402"]["args"])
        self.assertEqual(mon.parse_ps("garbage\n  12 x\n", ""), {})

    def test_classification(self):
        table = mon.parse_ps(PS_STATS, PS_ARGS)
        kinds = {pid: mon.mac_classify(info) for pid, info in table.items()}
        self.assertEqual([kinds[p] for p in ("400", "401", "402")], ["ollama"] * 3)
        self.assertEqual(kinds["500"], "llamacpp")
        self.assertEqual(kinds["600"], "mlx")
        self.assertEqual([kinds["700"], kinds["701"]], ["lmstudio", "lmstudio"])
        self.assertIsNone(kinds["800"])   # an unrelated Python script
        self.assertIsNone(kinds["900"])
        vllm = {"name": "Python", "comm": "Python", "args": "python -m vllm.entrypoints.openai.api_server"}
        self.assertEqual(mon.mac_classify(vllm), "vllm")
        own = {"name": "Python", "comm": "Python", "args": "python3 -I /x/scripts/llm-monitor.py mlx_lm.server"}
        self.assertIsNone(mon.mac_classify(own))

    def test_other_accounts_are_not_trusted(self):
        groups = mon.mac_process_groups(mon.parse_ps(PS_STATS, PS_ARGS))
        self.assertEqual([pid for pid, _, _ in groups["llamacpp"]], ["500"])

    def test_lsof_ports_and_clients(self):
        sockets = mon.parse_lsof(LSOF)
        self.assertIn({"pid": "500", "command": "llama-server", "state": "LISTEN", "local": 8081, "remote": None}, sockets)
        table = mon.parse_ps(PS_STATS, PS_ARGS)
        groups = mon.mac_process_groups(table)
        ports, clients = mon.mac_ports_and_clients(groups, sockets, table)
        self.assertEqual(ports["ollama"], 11434)   # the default wins over the runner's port
        self.assertEqual(ports["llamacpp"], 8081)  # found by what it listens on
        self.assertEqual(ports["mlx"], 8090)
        self.assertEqual(ports["lmstudio"], 1234)  # not listening: default
        self.assertEqual(clients, {"ollama": ["opencode"], "llamacpp": ["opencode"]})
        self.assertEqual(mon.port_of("[::1]:8080"), 8080)
        self.assertIsNone(mon.port_of("*:*"))


class Snapshot(MacCase):
    def test_full_snapshot(self):
        snap = mon.snapshot()
        json.loads(mon.encode(snap))   # what the app reads, never NaN
        self.assertEqual(snap["platform"], "darwin")
        gpu = snap["gpu"]
        self.assertTrue(gpu["unified"])
        self.assertEqual(gpu["name"], "Apple M4 Pro")
        self.assertEqual(gpu["vram_total"], 48 * GIB)
        self.assertEqual(gpu["busy"], 63.0)
        self.assertEqual(gpu["gpu_memory"], 14495514624)
        self.assertEqual(gpu["gpu_limit"], 36 * GIB)
        self.assertEqual(snap["system"]["mem_total"], 48 * GIB)
        self.assertEqual(snap["memory_pressure"]["level"], "normal")
        self.assertTrue(snap["active"])
        self.assertTrue(snap["busy"])

        ollama = self.runtime(snap, "ollama")
        self.assertTrue(ollama["running"])
        self.assertEqual(ollama["processes"], 3)
        # The runner's 9 GiB and /api/ps's 9 GiB are the same bytes: counted once,
        # `ollama serve` and the menu bar app not at all.
        self.assertEqual(ollama["vram"], 9 * GIB)
        self.assertEqual(ollama["models"][0]["name"], "qwen3:14b")
        self.assertEqual(ollama["clients"], ["opencode"])

        llama = self.runtime(snap, "llamacpp")
        self.assertEqual(llama["port"], 8081)
        self.assertEqual(llama["vram"], 2 * GIB)
        model = llama["models"][0]
        self.assertEqual(model["name"], "gemma-3-12b-it-Q4_K_M")
        self.assertEqual((model["context"], model["context_used"]), (8192, 6144))
        self.assertTrue(model["generating"])

        mlx = self.runtime(snap, "mlx")
        self.assertEqual(mlx["name"], "MLX LM")
        self.assertEqual(mlx["models"][0]["name"], "Qwen3-8B-4bit")
        self.assertEqual(mlx["vram"], 3 * GIB)

        lmstudio = self.runtime(snap, "lmstudio")
        self.assertTrue(lmstudio["running"])
        self.assertEqual(lmstudio["vram"], 0)   # the app runs, no model loaded

        self.assertFalse(self.runtime(snap, "vllm")["running"])
        self.assertEqual(snap["llm_vram"], 14 * GIB)
        self.assertEqual(snap["llm_spilled"], 0)
        self.assertIsNone(snap["spill"]["reason"])
        self.assertEqual(snap["primary"]["runtime"], "Ollama")
        self.assertEqual(snap["primary"]["model"], "qwen3:14b")
        self.assertEqual(snap["other_vram"], max(0, snap["system"]["mem_used"] - 14 * GIB))
        self.assertEqual(snap["other_apps"][0]["name"], "Safari")
        self.assertNotIn("Ollama", [app["name"] for app in snap["other_apps"]])

    def test_footprint_beats_rss(self):
        with mock.patch.object(mon, "mac_footprint", lambda pid: 5 * GIB if pid == "500" else None):
            snap = mon.snapshot()
        self.assertEqual(self.runtime(snap, "llamacpp")["vram"], 5 * GIB)

    def test_swap_spill_under_pressure(self):
        tools = dict(TOOLS)
        tools[mon.SYSCTL] = (SYSCTL.replace("pressure_level: 1", "pressure_level: 4")
                             .replace("used = 0.00M", "used = 3072.00M")).encode()
        with mock.patch.object(mon, "run_bytes", fake_run_bytes(tools)):
            snap = mon.snapshot()
        self.assertEqual(snap["memory_pressure"]["level"], "critical")
        self.assertEqual(snap["memory_pressure"]["swap_used"], 3 * GIB)
        self.assertEqual(snap["llm_spilled"], 3 * GIB)
        self.assertEqual(snap["spill"]["reason"], "swap")
        self.assertAlmostEqual(sum(r["spilled"] for r in snap["runtimes"]), 3 * GIB, delta=8)

    def test_swapouts_count_as_spill(self):
        tools = dict(TOOLS)
        tools[mon.SYSCTL] = SYSCTL.replace("used = 0.00M", "used = 1024.00M").encode()
        with mock.patch.object(mon, "run_bytes", fake_run_bytes(tools)):
            self.assertEqual(mon.snapshot()["llm_spilled"], 0)   # old swap, nothing moving
            tools[mon.VM_STAT] = VM_STAT.replace("Swapouts:                                     0.",
                                                 "Swapouts:                                  5000.").encode()
            snap = mon.snapshot()
        self.assertGreater(snap["memory_pressure"]["swapouts_per_s"], 0)
        self.assertEqual(snap["llm_spilled"], GIB)

    def test_model_larger_than_gpu_limit(self):
        tools = dict(TOOLS)
        tools[mon.SYSCTL] = SYSCTL.replace("wired_limit_mb: 0", "wired_limit_mb: 10240").encode()
        with mock.patch.object(mon, "run_bytes", fake_run_bytes(tools)):
            snap = mon.snapshot()
        self.assertEqual(snap["gpu"]["gpu_limit"], 10 * GIB)
        self.assertEqual(snap["llm_spilled"], 4 * GIB)
        self.assertEqual(snap["spill"]["reason"], "gpu_limit")

    def test_nothing_running(self):
        tools = dict(TOOLS)
        with mock.patch.object(mon, "run_bytes", lambda argv, timeout=3.0, limit=0:
                               (b"    1     0     0  12000   0.0   5:01.00 /sbin/launchd\n" if argv[0] == mon.PS
                                else tools.get(argv[0], b""))):
            snap = mon.snapshot()
        self.assertFalse(snap["active"])
        self.assertFalse(snap["busy"])
        self.assertIsNone(snap["primary"])
        self.assertEqual(snap["llm_vram"], 0)
        self.assertEqual({r["id"] for r in snap["runtimes"]}, {"llamacpp", "ollama", "lmstudio", "vllm", "strata", "mlx"})
        self.assertTrue(all(not r["running"] for r in snap["runtimes"]))

    def test_tools_missing(self):
        """No ioreg (e.g. a VM) or no tools at all: a snapshot without numbers, no crash."""
        with mock.patch.object(mon, "run_bytes", lambda *_a, **_k: b""):
            snap = mon.snapshot()
        self.assertEqual(snap["gpu"]["vram_total"], 0)
        self.assertIsNone(snap["gpu"]["busy"])
        self.assertFalse(snap["active"])
        json.loads(mon.encode(snap))

    def test_idle_llama_server_is_left_alone(self):
        """The CPU time from ps decides whether a model works, as /proc does on Linux."""
        requests = []

        def counting(port, path, timeout=0.6):
            requests.append(path)
            return fake_http_json(port, path, timeout)
        with mock.patch.object(mon, "http_json", counting):
            mon.snapshot()
            mon.snapshot()   # busy at the first look: asked once more
            before = len(requests)
            mon.snapshot()   # ps shows the same CPU time: idle
        self.assertNotIn("/slots", [p for p in requests[before:] if p.startswith("/slots")])


class FreeModels(MacCase):
    def test_unload(self):
        posts = []

        def post(port, path, payload, timeout=30.0):
            posts.append((port, path, payload))
            return {"done": True}
        with mock.patch.object(mon, "http_post", post), mock.patch.object(mon, "lms_command", lambda: None):
            result = mon.free_models()
        self.assertEqual(posts, [(11434, "/api/generate", {"model": "qwen3:14b", "keep_alive": 0})])
        self.assertEqual(result["freed"], ["Ollama qwen3:14b"])
        self.assertEqual(result["failed"], [])
        # A single-model llama-server and mlx_lm.server have no unload call.
        self.assertEqual(result["manual"], ["llama-server", "LM Studio", "MLX LM"])
        self.assertEqual(result["title"], "Model memory freed")

    def test_failure_is_reported(self):
        with mock.patch.object(mon, "http_post", lambda *_a, **_k: None), \
                mock.patch.object(mon, "lms_command", lambda: None):
            result = mon.free_models()
        self.assertEqual(result["failed"], ["Ollama qwen3:14b"])
        self.assertEqual(result["title"], "Model memory not fully freed")

    def test_nothing_to_free(self):
        with mock.patch.object(mon, "run_bytes", lambda *_a, **_k: b""), \
                mock.patch.object(mon, "port_open", lambda port: False):
            self.assertEqual(mon.free_models(), {"title": "Nothing to free", "freed": [], "failed": [], "manual": []})

    def test_free_command_line(self):
        import io
        out = io.StringIO()
        with mock.patch.object(mon, "http_post", lambda *_a, **_k: {}), \
                mock.patch.object(mon, "lms_command", lambda: None), \
                mock.patch.object(sys, "argv", ["llm-monitor.py", "--free"]), mock.patch.object(sys, "stdout", out):
            self.assertEqual(mon.main(), 0)
        self.assertEqual(json.loads(out.getvalue())["title"], "Model memory freed")


class ParentWatch(unittest.TestCase):
    def test_parent_gone(self):
        with mock.patch.dict(os.environ, {"LLM_MONITOR_PARENT": str(os.getppid())}):
            self.assertFalse(mon.parent_gone())
        with mock.patch.dict(os.environ, {"LLM_MONITOR_PARENT": "1" if os.getppid() != 1 else "2"}):
            self.assertTrue(mon.parent_gone())
        with mock.patch.dict(os.environ, {"LLM_MONITOR_PARENT": ""}):
            self.assertFalse(mon.parent_gone())


@unittest.skipUnless(sys.platform == "darwin", "needs macOS")
class RealMac(unittest.TestCase):
    """On a Mac (CI): the real tools answer and the snapshot is well formed."""

    def test_real_snapshot(self):
        snap = mon.snapshot()
        json.loads(mon.encode(snap))
        self.assertEqual(snap["platform"], "darwin")
        self.assertGreater(snap["gpu"]["vram_total"], 0)
        self.assertGreater(snap["system"]["mem_used"], 0)
        self.assertTrue(mon.MAC_PROCS)

    def test_own_process_footprint_and_args(self):
        self.assertGreater(mon.mac_footprint(os.getpid()) or 0, 0)
        executable, argv = mon.mac_procargs(os.getpid())
        self.assertTrue(argv)


if __name__ == "__main__":
    unittest.main()
