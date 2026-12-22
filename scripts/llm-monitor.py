#!/usr/bin/env python3
"""LLM Monitor collector: stream local-LLM usage as one JSON line per interval (stdlib only).

Runtimes are identified by executable path and systemd cgroup, not by process
name: LM Studio's engine is also called `llama-server`.

- llama.cpp router  llama-server.service (or any other llama-server), plus the
                    one-shot llama.cpp tools (llama-tts, llama-cli, ...) that load a
                    model for a single run, e.g. Simple Reader's Qwen voices
- Ollama            ollama serve / ollama runner
- LM Studio         the lm-studio daemon and its bundled engines (~/.lmstudio)
- vLLM              `vllm serve` / vllm.entrypoints and its VLLM::* engine processes
- Strata            `serve.server` and its `strata` / `strata-*` `--serve` engine processes
- MLX LM (macOS)    mlx_lm.server / mlx_vlm.server

On macOS (Apple Silicon) there is no /proc and no DRM: see mac_snapshot(), which
reads ps, lsof, ioreg, sysctl and vm_stat instead and reports unified memory.
`--free` unloads models through the runtimes' APIs (the macOS app's button).

Per-process GPU memory comes from DRM fdinfo (drm-memory-vram), deduplicated by
drm-client-id, so the monitor shows which runtime actually holds VRAM.
Model details come from the runtimes' local HTTP APIs, which are only queried
while the runtime is running (no API call ever starts a service).
"""
import glob
import http.client
import importlib.util
import io
import json
import math
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.parse

INTERVAL = float(os.environ.get("LLM_USAGE_INTERVAL", "2"))
PAGE = os.sysconf("SC_PAGE_SIZE")
TICKS = os.sysconf("SC_CLK_TCK")
CPUS = os.cpu_count() or 1
PORTS = {"llamacpp": 8080, "ollama": 11434, "lmstudio": 1234, "vllm": 8000, "strata": 8080}  # vllm, strata: --port wins
NAMES = {"llamacpp": "llama.cpp", "ollama": "Ollama", "lmstudio": "LM Studio", "vllm": "vLLM", "strata": "Strata"}
RUNTIMES = ("llamacpp", "ollama", "lmstudio", "vllm", "strata")


def read(path, default=""):
    """Text of a /proc or sysfs file. Process names and command lines are chosen by
    the process's owner, any local user, so bytes that are not UTF-8 are replaced
    instead of raising."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except (OSError, ValueError):
        return default


# Whoever listens on a runtime's port answers, not necessarily the runtime:
# replies are capped in size and in total time, headers included, so they can
# neither exhaust memory nor stall the collector.
HTTP_LIMIT = 4 * 2**20
HTTP_DEADLINE = 2.0


class _DeadlineReader(io.RawIOBase):
    """Socket reads that fail once `deadline` passes, however slowly bytes arrive."""

    def __init__(self, sock, deadline, timeout):
        self.sock, self.deadline, self.timeout = sock, deadline, timeout

    def readable(self):
        return True

    def readinto(self, buffer):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("HTTP deadline exceeded")
        self.sock.settimeout(min(self.timeout, remaining))
        return self.sock.recv_into(buffer)


class _DeadlineSocket:
    def __init__(self, sock, deadline, timeout):
        self.reader = _DeadlineReader(sock, deadline, timeout)

    def makefile(self, *args, **kwargs):
        return io.BufferedReader(self.reader)


def http_get(port, path, timeout=0.6):
    """Body of a local GET, or None when it fails, exceeds HTTP_LIMIT or HTTP_DEADLINE."""
    deadline = time.monotonic() + HTTP_DEADLINE
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
            sock.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                         "Accept: application/json, text/plain\r\nConnection: close\r\n\r\n".encode())
            response = http.client.HTTPResponse(_DeadlineSocket(sock, deadline, timeout), method="GET")
            try:
                response.begin()
                if not 200 <= response.status < 300:
                    return None
                if int(response.headers.get("Content-Length") or 0) > HTTP_LIMIT:
                    return None
                body = bytearray()
                while chunk := response.read1(65536):
                    body += chunk
                    if len(body) > HTTP_LIMIT:
                        return None
                return bytes(body)
            finally:
                response.close()
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _no_constant(name):
    raise ValueError(f"{name} is not a number JSON.parse accepts")


def _finite_float(text):
    """A JSON number as float; valid JSON such as 1e999 overflows to infinity."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text[:20]} does not fit a float")
    return value


def http_json(port, path, timeout=0.6):
    """Parsed JSON of a local GET; replies with NaN, Infinity or a number that
    overflows (1e999) count as no reply."""
    body = http_get(port, path, timeout)
    try:
        return json.loads(body, parse_constant=_no_constant, parse_float=_finite_float) if body is not None else None
    except (ValueError, RecursionError):
        return None


# Token counts, context sizes and byte sizes from a runtime: larger values are
# not real (2**53 is also where JavaScript numbers stop being exact).
MAX_QUANTITY = 2**53


def finite(value):
    """`value` if it is a finite int or float, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if isinstance(value, int) or math.isfinite(value) else None


def quantity(value):
    """A count or size from a runtime's reply as an int in 0..MAX_QUANTITY, else None
    (text, lists, booleans, negative, NaN, infinite or absurdly large numbers)."""
    value = finite(value)
    if value is None or not 0 <= value <= MAX_QUANTITY:
        return None
    return int(value)


def port_open(port):
    with socket.socket() as probe:
        probe.settimeout(0.2)
        return probe.connect_ex(("127.0.0.1", port)) == 0


# --- GPU and system -----------------------------------------------------------

def discrete_gpu():
    """The card with the largest VRAM (skips the iGPU carve-out)."""
    best = None
    for total in glob.glob("/sys/class/drm/card*/device/mem_info_vram_total"):
        try:
            size = int(read(total, "0"))
        except ValueError:
            continue
        if not best or size > best[0]:
            best = (size, os.path.dirname(total))
    return best[1] if best else None


GPU_DIR = discrete_gpu()
GPU_SLOT = (re.search(r"PCI_SLOT_NAME=(\S+)", read(f"{GPU_DIR}/uevent")) or [None, ""])[1] if GPU_DIR else ""
HWMON = (glob.glob(f"{GPU_DIR}/hwmon/hwmon*") or [None])[0] if GPU_DIR else None


def gpu_stats():
    if not GPU_DIR:
        return None
    def number(path, scale=1.0):
        try:
            value = float(read(path).strip()) / scale
        except ValueError:
            return None
        return value if math.isfinite(value) else None
    uevent = read(f"{GPU_DIR}/uevent")
    match = re.search(r"PCI_SLOT_NAME=(\S+)", uevent)
    return {
        "vram_used": int(number(f"{GPU_DIR}/mem_info_vram_used") or 0),
        "vram_total": int(number(f"{GPU_DIR}/mem_info_vram_total") or 0),
        "busy": number(f"{GPU_DIR}/gpu_busy_percent"),
        "temp": number(f"{HWMON}/temp1_input", 1000) if HWMON else None,
        "power": number(f"{HWMON}/power1_average", 1e6) if HWMON else None,
        "slot": match.group(1) if match else "",
    }


_last_cpu = None


def system_stats():
    global _last_cpu
    fields = [int(value) for value in read("/proc/stat").splitlines()[0].split()[1:]]
    idle, total = fields[3] + fields[4], sum(fields[:8])
    cpu = None
    if _last_cpu:
        busy = (total - _last_cpu[1]) - (idle - _last_cpu[0])
        cpu = round(100.0 * busy / max(1, total - _last_cpu[1]), 1)
    _last_cpu = (idle, total)
    info = {}
    for line in read("/proc/meminfo").splitlines():
        key, _, rest = line.partition(":")
        info[key] = int(rest.split()[0]) * 1024 if rest.split() else 0
    return {"cpu": cpu, "mem_used": info.get("MemTotal", 0) - info.get("MemAvailable", 0), "mem_total": info.get("MemTotal", 0)}


# --- Processes ----------------------------------------------------------------

def clean(text, limit=120):
    """Names from runtime APIs and /proc, safe to show in any Qt label.

    Without "<" and ">" Qt never treats the text as rich text, so a model
    or process name cannot carry markup such as remote images.
    """
    text = "".join(ch for ch in str(text or "") if ch.isprintable() and ch not in "<>&")
    return text.strip()[:limit]


def trusted(pid):
    """Our own processes, or system services, which only root can start.

    Another local account's processes would let that account choose the
    names, model names and API answers this widget shows. On macOS (no /proc)
    the owner comes from `ps`: our own processes, or root's launchd daemons.
    """
    info = _mac_proc(pid)
    if info is not None:
        return info["uid"] in (os.getuid(), 0)
    try:
        if os.stat(f"/proc/{pid}").st_uid == os.getuid():
            return True
    except OSError:
        return False
    return any(line.split(":", 2)[-1].startswith("/system.slice/")
               for line in read(f"/proc/{pid}/cgroup").splitlines())


# One-shot llama.cpp programs: they load a model on the GPU for one run and serve
# no HTTP API, so they report VRAM, CPU and RAM but no context or output buffers.
# (/proc/<pid>/comm is cut to 15 characters.)
LLAMACPP_TOOLS = ("llama-tts", "llama-cli", "llama-mtmd-cli", "llama-run", "llama-simple")


def _proc_exe(pid):
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return ""


def _has_strata_server(processes):
    return any("serve.server" in cmdline or "serve/server.py" in cmdline for _, _, cmdline in processes)


def _port_listened_by(port, pids):
    """True when a LISTEN socket on `port` belongs to one of `pids`."""
    if not pids:
        return False
    hex_port = f"{int(port):04X}"
    inodes = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in read(table).splitlines()[1:]:
            parts = line.split()
            if len(parts) < 10 or parts[3] != "0A":  # LISTEN
                continue
            if parts[1].rsplit(":", 1)[-1].upper() == hex_port:
                inodes.add(parts[9])
    if not inodes:
        return False
    owners = socket_owners()
    return any(owners.get(inode) in pids for inode in inodes)


def classify(pid, comm, cmdline):
    # Several runtimes ship an engine called llama-server (Ollama 0.3x, LM Studio),
    # so the owning systemd unit and the executable path decide, not the name.
    cgroup = read(f"/proc/{pid}/cgroup")
    if "ollama.service" in cgroup or comm == "ollama" or "/ollama/" in cmdline or "/blobs/sha256-" in cmdline:
        return "ollama"
    if ".lmstudio" in cmdline or "lm-studio" in cmdline or comm.startswith("lm-studio"):
        return "lmstudio"
    if "llama-server.service" in cgroup or comm == "llama-server" or comm in LLAMACPP_TOOLS:
        return "llamacpp"
    # vLLM renames its engine and worker processes to VLLM::EngineCore, VLLM::Worker...
    if comm.lower().startswith("vllm") or re.search(r"\bvllm(\s+serve\b|\.entrypoints)", cmdline):
        return "vllm"
    # Strata engine binaries (`strata`, `strata-hy4`, `strata-ling32`, ...; comm is cut to 15 chars).
    # Require --serve or the components folder so /usr/bin/strata (file manager) and CLI commands stay excluded.
    if comm == "strata" or comm.startswith("strata-"):
        if (re.search(r"(?:^|\s)--serve(?:\s|$)", cmdline)
                or "/strata/components/" in cmdline
                or "/strata/components/" in _proc_exe(pid)):
            return "strata"
    # Strata HTTP server (`python -m serve.server` or `serve/server.py`).
    # Require explicit Strata evidence (path or argument), never a bare `--engine` flag.
    if comm.startswith("python") and re.search(r"(?:^|\s)(?:-m\s+serve\.server|[^\s]*serve/server\.py)(?:\s|$)", cmdline):
        if "strata" in cmdline.lower() or "/strata/" in _proc_exe(pid).lower():
            return "strata"
    return None


def process_table():
    """Runtime processes, grouped by runtime id."""
    groups = {}
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        pid = entry.name
        comm = read(f"/proc/{pid}/comm").strip()
        maybe_vllm = comm.lower().startswith("vllm") or comm.startswith("python")
        maybe_strata = comm == "strata" or comm.startswith("strata-")
        if (comm not in ("llama-server", "ollama") + LLAMACPP_TOOLS
                and not comm.startswith("lm-studio") and not maybe_vllm and not maybe_strata):
            continue
        if not trusted(pid):
            continue
        cmdline = read(f"/proc/{pid}/cmdline").replace("\0", " ").strip()
        if (comm.startswith("python") and "vllm" not in cmdline
                and "serve.server" not in cmdline and "serve/server.py" not in cmdline):
            continue
        runtime = classify(pid, comm, cmdline)
        if runtime:
            groups.setdefault(runtime, []).append((pid, comm, cmdline))
    return groups


def proc_ticks(pid):
    stat = read(f"/proc/{pid}/stat")
    fields = stat[stat.rfind(")") + 2:].split()
    try:
        return int(fields[11]) + int(fields[12])
    except (IndexError, ValueError):
        return 0


def proc_pss(pid):
    for line in read(f"/proc/{pid}/smaps_rollup").splitlines():
        if line.startswith("Pss:"):
            return int(line.split()[1]) * 1024
    for line in read(f"/proc/{pid}/status").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    return 0


def _kib(info, *keys):
    for key in keys:
        match = re.search(rf"^{key}:\s*(\d+)\s*KiB", info, re.M)
        if match:
            return int(match.group(1)) * 1024
    return 0


def proc_vram(pid):
    """(resident, requested) GPU memory of a process, from DRM fdinfo, one entry per DRM client.

    `drm-memory-vram` / `amd-requested-vram` include buffers the driver evicted to
    system RAM when VRAM ran full; only `drm-resident-vram` is really on the GPU.
    """
    clients = {}
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return 0, 0
    for fd in fds:
        try:
            if not os.readlink(f"/proc/{pid}/fd/{fd}").startswith("/dev/dri/"):
                continue
        except OSError:
            continue
        info = read(f"/proc/{pid}/fdinfo/{fd}")
        client = re.search(r"drm-client-id:\s*(\d+)", info)
        if not client or (GPU_SLOT and f"drm-pdev:\t{GPU_SLOT}" not in info and "drm-pdev:" in info):
            continue  # other GPU (e.g. the iGPU) or no DRM client
        resident = _kib(info, "drm-resident-vram", "drm-memory-vram")
        requested = max(resident, _kib(info, "amd-requested-vram", "drm-total-vram", "drm-memory-vram"))
        clients[client.group(1)] = (resident, requested)
    return sum(value[0] for value in clients.values()), sum(value[1] for value in clients.values())


_last_ticks = {}
_last_time = None


def model_from_cmdline(cmdline):
    match = re.search(r"(?:--model|-m)\s+(\S+)", cmdline)
    if not match:
        return ""
    name = os.path.basename(match.group(1))
    return clean(re.sub(r"\.gguf$", "", name))


# --- Clients: who is talking to a runtime right now ----------------------------

def socket_owners():
    owners = {}
    for fd_dir in glob.glob("/proc/[0-9]*/fd"):
        pid = fd_dir.split("/")[2]
        try:
            for fd in os.listdir(fd_dir):
                try:
                    target = os.readlink(f"{fd_dir}/{fd}")
                except OSError:
                    continue
                if target.startswith("socket:["):
                    owners[target[8:-1]] = pid
        except OSError:
            continue
    return owners


def client_label(pid):
    cmdline = read(f"/proc/{pid}/cmdline").replace("\0", " ")
    comm = read(f"/proc/{pid}/comm").strip()
    if "app.native" in cmdline or "simple-recipes" in cmdline:
        return "Simple Recipes"
    if "/pi/" in cmdline or comm == "pi":
        return "pi"
    if "opencode" in cmdline:
        return "opencode"
    if "kindle-reader" in cmdline or "KindleReader" in cmdline or "simple-reader" in cmdline:
        return "Simple Reader"
    if "lm-studio" in cmdline:
        return None
    return clean(comm, 40) or None


def clients_by_port(running=None):
    wanted = {}
    for runtime, port in PORTS.items():
        if running is not None and runtime not in running:
            continue
        if runtime == "strata" and isinstance(running, dict) and running.get("strata") and not _has_strata_server(running["strata"]):
            continue
        if port in wanted and isinstance(running, dict) and running.get(runtime):
            if _port_listened_by(port, {pid for pid, _, _ in running[runtime]}):
                wanted[port] = runtime
        else:
            wanted[port] = runtime
    inodes = {}
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in read(table).splitlines()[1:]:
            parts = line.split()
            if len(parts) < 10 or parts[3] != "01":  # ESTABLISHED
                continue
            remote_port = int(parts[2].rsplit(":", 1)[1], 16)
            if remote_port in wanted:
                inodes[parts[9]] = wanted[remote_port]
    if not inodes:
        return {}
    owners = socket_owners()
    found = {}
    for inode, runtime in inodes.items():
        pid = owners.get(inode)
        label = client_label(pid) if pid and trusted(pid) else None
        if label and label not in found.setdefault(runtime, []):
            found[runtime].append(label)
    return found


# --- Runtime model details -------------------------------------------------------

# Flags that decide how much memory the context (KV cache, recurrent state) takes.
CONTEXT_FLAGS = {
    "-m": "-m", "--model": "-m", "-c": "-c", "--ctx-size": "-c",
    "-ctk": "-ctk", "--cache-type-k": "-ctk", "-ctv": "-ctv", "--cache-type-v": "-ctv",
    "-fa": "-fa", "--flash-attn": "-fa", "-np": "-np", "--parallel": "-np",
    "-ub": "-ub", "--ubatch-size": "-ub", "-b": "-b", "--batch-size": "-b",
}
CONTEXT_SWITCHES = {"-kvu", "--kv-unified", "-no-kvu", "--no-kv-unified", "--swa-full"}
_context_memory = {}
MAX_TRACKED = 16   # entries per cache below: models come and go, the oldest are dropped


def remember(cache, key, value):
    """Store in a cache that never holds more than MAX_TRACKED entries (oldest out first)."""
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > MAX_TRACKED:
        cache.pop(next(iter(cache)))
    return value


def context_memory(pid):
    """Bytes llama.cpp allocates for the context of the llama-server `pid`.

    Binary and arguments come from /proc of that trusted process, never from
    the HTTP API: any local account can answer on the port, so its replies
    must not choose what runs here or which model file gets parsed.

    llama-fit-params (next to the llama-server binary) projects the memory
    breakdown without loading weights; `-dev none` keeps it off the GPU. The
    KV cache is allocated in full at load, so this is what the context holds
    in VRAM. Cached per argument set: it runs once per model load.
    """
    try:
        binary = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return None
    args = [arg for arg in read(f"/proc/{pid}/cmdline").split("\0") if arg]
    if not args or not trusted(pid):
        return None
    wanted, index = [], 1
    while index < len(args):
        flag = args[index]
        if flag in CONTEXT_FLAGS and index + 1 < len(args):
            wanted += [CONTEXT_FLAGS[flag], args[index + 1]]
            index += 2
            continue
        if flag in CONTEXT_SWITCHES:
            wanted.append(flag)
        index += 1
    if "-m" not in wanted:
        return None
    key = (binary, *wanted)
    if key not in _context_memory:
        tool = os.path.join(os.path.dirname(binary), "llama-fit-params")
        total = None
        output = run_helper([tool, *wanted, "-dev", "none", "-lv", "4"], timeout=30)
        # "|   - Host   |   7444 =  4935 +  1877 +  631   |": model + context + compute
        rows = re.findall(r"\|\s+- .*?\|\s+\d+\s*=\s*\d+\s*\+\s*(\d+)\s*\+\s*\d+", output or "")
        if rows:
            total = min(MAX_QUANTITY, sum(int(row) for row in rows[:64]) * 2**20)
        remember(_context_memory, key, total)
    return _context_memory[key]


# Run by setpriv after it has set the parent-death signal: a collector that died
# before that leaves the helper with another parent, so it ends instead of running.
PARENT_GUARD = '[ "$PPID" = "$1" ] || exit 1; shift; exec "$@"'


def helper_argv(argv, parent=None):
    """`argv` so that the helper ends with the collector, or None without setpriv.

    util-linux setpriv sets PR_SET_PDEATHSIG (SIGKILL) and execs; the fixed
    shell guard then checks that the collector is still its parent. No Python
    code runs between fork and exec. Without setpriv nothing would end the
    helper when the collector is killed with SIGKILL, so it does not run.
    """
    setpriv = shutil.which("setpriv")
    if not setpriv:
        return None
    parent = os.getpid() if parent is None else parent
    return [setpriv, "--pdeathsig", "KILL", "--", "/bin/sh", "-c", PARENT_GUARD, "sh", str(parent), *argv]


HELPER_OUTPUT_LIMIT = 2**20  # llama-fit-params prints a few KiB


def run_helper(argv, timeout, limit=HELPER_OUTPUT_LIMIT):
    """stdout and stderr of a helper program as one text, or None when it cannot
    start (or setpriv is missing), runs longer than `timeout` seconds or prints more than `limit` bytes.

    The helper is bound to the collector's lifetime (helper_argv) and is killed
    and reaped whenever this returns or raises (SystemExit on SIGTERM included).
    """
    argv = helper_argv(argv)
    if argv is None:
        return None
    try:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    deadline = time.monotonic() + timeout
    output = bytearray()
    try:
        fd = process.stdout.fileno()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            if not select.select([fd], [], [], remaining)[0]:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            output += chunk
            if len(output) > limit:
                return None
        process.wait(max(0.0, deadline - time.monotonic()))
        return output.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()


def install_exit_handlers():
    """SIGTERM / SIGHUP end the collector through SystemExit, so run_helper
    kills and reaps a helper it is waiting on instead of leaving it behind."""
    def stop(signum, _frame):
        raise SystemExit(128 + signum)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, stop)


_last_output = {}
_speed = {}


def speed_state(key):
    """Generation-speed bookkeeping per runtime and model while the model is listed
    (forget_models); at most MAX_TRACKED of them."""
    state = _speed.get(key) or {"rates": [], "tokens": 0.0, "seconds": 0.0,
                                "counters": None, "live": None, "now": None, "server_avg": None}
    return remember(_speed, key, state)


def forget_models(runtime, listed):
    """Drop the speed and last-reply state of models the runtime no longer lists:
    model ids come from an unauthenticated localhost API, so what is kept for
    them must not grow with every new id."""
    for key in [k for k in _speed if k[0] == runtime and k[1] not in listed]:
        del _speed[key]
    if runtime == "llamacpp":
        for key in [k for k in _last_output if k not in listed]:
            del _last_output[key]


# llama.cpp's --sleep-idle-seconds frees the card only when no request comes in:
# /slots and /metrics count as requests (router mode passes them on to the model),
# so asking every INTERVAL kept an idle model loaded for good. The model's process
# says whether it works: its CPU time grows while it computes (measured on ROCm:
# ~190 ticks a second while generating, 0 when idle) and it writes to its sockets
# while a reply streams out. Asked only then, and once right after (the counters
# of a reply that just ended); the last figures are shown meanwhile. What our own
# request makes it do is not counted: the baseline is read again after asking.
BUSY_TICKS = 5  # clock ticks (1/100 s) between two looks: more is working
_ticks = {}     # pid -> (CPU ticks, bytes written) at the last look
_looked = set()  # pids looked at in this snapshot
_quiet = {}     # model name -> last figures, (was busy at the last look, slots)


def cpu_ticks(pid):
    """utime + stime of a process, None when it cannot be read."""
    info = _mac_proc(pid)
    if info is not None:
        return info["ticks"]
    stat = read(f"/proc/{pid}/stat")
    try:
        fields = stat[stat.rfind(")") + 2:].split()
        return int(fields[11]) + int(fields[12])
    except (IndexError, ValueError):
        return None


def written(pid):
    """Bytes a process wrote (files and sockets: a streamed reply), None when its
    io file cannot be read (another user's service). macOS keeps no such
    counter: the CPU time alone tells whether the model works there."""
    if _mac_proc(pid) is not None:
        return 0
    for line in read(f"/proc/{pid}/io").splitlines():
        if line.startswith("wchar:"):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def activity(pid):
    """(CPU ticks, bytes written) of a process, None when either cannot be read:
    then it is asked every time, as before, so no reply is missed."""
    ticks = cpu_ticks(pid) if pid else None
    wrote = written(pid) if ticks is not None else None
    return None if wrote is None else (ticks, wrote)


def model_busy(pid):
    """Whether the model process worked since the last look (True when unknown)."""
    now = activity(pid)
    if now is None:
        return True
    _looked.add(pid)
    previous = _ticks.get(pid)
    _ticks[pid] = now
    return previous is None or now[0] - previous[0] > BUSY_TICKS or now[1] > previous[1]


def quiet_slots(name, pid, ask):
    """The model's slots, asked only while it works (or just stopped): an idle
    model is left alone so llama.cpp can put it to sleep."""
    busy = model_busy(pid)
    was_busy, last = _quiet.get(name, (True, None))
    if busy or was_busy or last is None:
        last = ask()
        if pid in _ticks:  # what answering us cost it is not work
            _ticks[pid] = activity(pid) or _ticks[pid]
    else:
        last = dict(last, generating=False)
    _quiet[name] = (busy, last)
    return last


def speed_add(state, tokens, seconds):
    rate = finite(tokens / seconds) if tokens > 0 and seconds > 0 else None
    if rate is not None:
        state["rates"] = (state["rates"] + [rate])[-500:]
        state["tokens"] += tokens
        state["seconds"] += seconds


def speed_report(state):
    """now / min / avg / max tokens per second; avg is weighted by tokens.

    The average prefers the runtime's own totals since the model was loaded, so
    it is there right after the monitor starts; min and max need finished replies.
    """
    rates = state["rates"]
    avg = finite(state["server_avg"] or (state["tokens"] / state["seconds"] if state["seconds"] else None))
    now = finite(state["now"])
    if not rates and now is None and avg is None:
        return None
    return {"now": now, "count": len(rates), "avg": avg,
            "min": min(rates) if rates else None, "max": max(rates) if rates else None}


def llamacpp_speed(model, state):
    """Speed of finished replies from llama.cpp's /metrics counters.

    tokens_predicted_total / tokens_predicted_seconds_total grow when a reply
    ends and count decode time only (no prompt processing), so each increase is
    the generation speed of the replies that just finished. Needs --metrics.
    """
    path = "/metrics" + (f"?model={urllib.parse.quote(model)}" if model else "")
    metrics = prometheus(PORTS["llamacpp"], path, "llamacpp:")
    tokens = sum(value for _, value in metrics.get("llamacpp:tokens_predicted_total", []))
    seconds = sum(value for _, value in metrics.get("llamacpp:tokens_predicted_seconds_total", []))
    if not metrics:
        return
    previous = state["counters"]
    if previous and tokens >= previous[0]:
        speed_add(state, tokens - previous[0], seconds - previous[1])
    elif previous:  # counters went back: the model was reloaded
        state.update(rates=[], tokens=0.0, seconds=0.0)
    state["counters"] = (tokens, seconds)
    state["server_avg"] = finite(tokens / seconds) if tokens > 0 and seconds > 0 else None


def number(value, default=0):
    """An int from a runtime's reply, or `default` for anything else (text, NaN,
    infinity, a list, more than MAX_QUANTITY either way)."""
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return value if -MAX_QUANTITY <= value <= MAX_QUANTITY else default


def llamacpp_slots(model=None, unified=True):
    """Context and output fill over the server's slots.

    context: with a unified KV cache all slots share one pool and each reports
    all of it as its n_ctx; otherwise each slot has its own part and the parts
    add up. context_used: tokens in the slots (n_prompt_tokens counts generated
    ones too). output_used / output_limit: tokens generated for the reply in
    progress and the most it may produce (n_predict, or what is left of the
    context). The last reply's figures stay visible after it ends, marked as
    not generating.
    """
    path = "/slots" + (f"?model={urllib.parse.quote(model)}" if model else "")
    slots = http_json(PORTS["llamacpp"], path)
    slots = [slot for slot in slots if isinstance(slot, dict)] if isinstance(slots, list) else []
    if not slots:
        return {}
    used = sum(max(0, number(slot.get("n_prompt_tokens"))) for slot in slots)
    sizes = [max(0, number(slot.get("n_ctx"))) for slot in slots]
    size = max(sizes) if unified else sum(sizes)
    output = {"output_used": 0, "output_limit": 0, "generating": False}
    tasks = tuple(sorted(str(slot.get("id_task")) for slot in slots if slot.get("is_processing")))
    unlimited = False
    for slot in slots:
        if not slot.get("is_processing"):
            continue
        tokens = slot.get("next_token") if isinstance(slot.get("next_token"), list) else []
        decoded = sum(max(0, number(token.get("n_decoded"))) for token in tokens if isinstance(token, dict))
        params = slot.get("params") if isinstance(slot.get("params"), dict) else {}
        limit = number(params.get("n_predict"), -1)
        if limit <= 0:  # unlimited: the reply can grow until the context is full
            unlimited = True
            limit = max(decoded, max(0, number(slot.get("n_ctx"))) - max(0, number(slot.get("n_prompt_tokens"))) + decoded)
        output["output_used"] += decoded
        output["output_limit"] += limit
        output["generating"] = True
    if unified and unlimited:
        # Replies in a shared pool grow into the same free space: count it once.
        output["output_limit"] = min(output["output_limit"], output["output_used"] + max(0, size - used))
    key = clean(model) if model else ""
    state = speed_state(("llamacpp", key))
    now, live = time.monotonic(), state["live"]
    state["now"] = None
    if output["generating"]:
        if live and live[0] == tasks and output["output_used"] > live[1]:
            state["now"] = (output["output_used"] - live[1]) / max(0.001, now - live[2])
        elif live and live[0] == tasks:
            state["now"] = live[3]  # no new token since the last look: keep the last value
        state["live"] = (tasks, output["output_used"], now, state["now"])
    else:
        state["live"] = None
    llamacpp_speed(model, state)
    if output["generating"]:
        remember(_last_output, key, output)
    else:
        output = dict(_last_output.get(key) or output, generating=False)
    output.update(output_used=min(MAX_QUANTITY, output["output_used"]), output_limit=min(MAX_QUANTITY, output["output_limit"]))
    return {"context_used": min(MAX_QUANTITY, used), "context": min(MAX_QUANTITY, size) or None,
            **output, "speed": speed_report(state)}


def tool_clients(processes):
    """The programs that started one-shot llama.cpp tools (they have no socket to trace)."""
    found = []
    for pid, comm, _ in processes:
        if comm not in LLAMACPP_TOOLS:
            continue
        stat = read(f"/proc/{pid}/stat")
        try:
            parent = stat[stat.rfind(")") + 2:].split()[1]
        except IndexError:
            continue
        label = client_label(parent) if trusted(parent) else None
        if label and label not in found:
            found.append(label)
    return found


def llamacpp_models(processes):
    tools = [(pid, cmdline) for pid, comm, cmdline in processes if comm in LLAMACPP_TOOLS]
    processes = [process for process in processes if process[1] not in LLAMACPP_TOOLS]
    models = [] if not processes else llamacpp_server_models(processes)
    for _, cmdline in tools:
        name = model_from_cmdline(cmdline)
        if name and all(model["name"] != name for model in models):
            models.append({"name": name, "state": "loaded", "context": None})
    return models


# A router lists every model it knows and each loaded one costs a /slots request:
# only the first MAX_MODELS active rows are looked at, and the follow-ups stop once
# FOLLOW_UP_BUDGET seconds have passed, so a squatter on the port listing
# thousands of slow models delays one snapshot by seconds, not hours.
MAX_MODELS = 8
FOLLOW_UP_BUDGET = 4.0


def listed(data, key):
    """The dict rows of a JSON list field (other shapes give none)."""
    rows = data.get(key) if isinstance(data, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


ENV_TRUE = ("1", "true", "on", "yes", "enabled")
ENV_FALSE = ("0", "false", "off", "no", "disabled")


def argv_list(args):
    """A runtime API's argument list as strings (anything else gives none)."""
    return [arg for arg in args if isinstance(arg, str)] if isinstance(args, list) else []


def server_settings(args, env=None):
    """(requested context or None, unified KV cache) of a llama-server.

    Read like llama.cpp does: arguments in order (the last one wins), then its
    LLAMA_ARG_* environment for what the arguments leave out. The cache is
    unified unless set otherwise or the number of slots is given (-np > 0).
    """
    env = env or {}
    ctx = parallel = unified = None
    for index, arg in enumerate(args):
        value = args[index + 1] if index + 1 < len(args) else None
        if arg in ("-c", "--ctx-size"):
            ctx = number(value, None)
        elif arg in ("-np", "--parallel"):
            parallel = number(value, None)
        elif arg in ("-kvu", "--kv-unified"):
            unified = True
        elif arg in ("-no-kvu", "--no-kv-unified"):
            unified = False
    if ctx is None:
        ctx = number(env.get("LLAMA_ARG_CTX_SIZE"), None)
    if parallel is None:
        parallel = number(env.get("LLAMA_ARG_N_PARALLEL"), None)
    if unified is None:
        flag = str(env.get("LLAMA_ARG_KV_UNIFIED", "")).lower()
        unified = True if flag in ENV_TRUE else False if flag in ENV_FALSE else None
    if unified is None:
        unified = parallel is None or parallel <= 0
    return (ctx if ctx and ctx > 0 else None), unified


def proc_env(pid):
    """The environment of one of our own (or a system) process, else empty."""
    if not trusted(pid):
        return {}
    pairs = (item.partition("=") for item in read(f"/proc/{pid}/environ").split("\0") if item)
    return {key: value for key, _, value in pairs if key.startswith("LLAMA_ARG_")}


# What names a llama-server's model on its command line; one without any is a router.
MODEL_FLAGS = ("-m", "--model")
HF_FLAGS = ("-hf", "-hfr", "--hf-repo")
URL_FLAGS = ("-mu", "--model-url")


def server_argv(pid):
    """A process's arguments as it got them (spaces inside a path kept)."""
    info = _mac_proc(pid)
    if info is not None:
        return mac_argv(info)
    return [arg for arg in read(f"/proc/{pid}/cmdline").split("\0") if arg]


def model_of_argv(argv):
    """The model a llama-server runs, from its arguments (the last one wins), '' if none."""
    name = ""
    for index, arg in enumerate(argv[:-1]):
        value = argv[index + 1]
        if arg in URL_FLAGS:
            # Only the path: a query or fragment (a token) is never shown.
            value = urllib.parse.urlsplit(value).path
        if arg in MODEL_FLAGS or arg in URL_FLAGS:
            name = re.sub(r"\.gguf$", "", os.path.basename(value.rstrip("/")))
        elif arg in HF_FLAGS:
            name = value.split(":")[0].rstrip("/").split("/")[-1]
    return clean(name) if name else ""


def llamacpp_server_models(processes):
    models = []
    # A router runs without a model of its own and answers /models itself; a
    # single-model server would count /models as a request and never sleep, so
    # it is not asked (its model comes from its command line below).
    router = not processes or any(not model_of_argv(server_argv(pid)) for pid, _, _ in processes)
    data = http_json(PORTS["llamacpp"], "/models") if router else None
    stop = time.monotonic() + FOLLOW_UP_BUDGET
    rows = [row for row in listed(data, "data") if isinstance(row.get("status"), dict)
            and row["status"].get("value") in ("loaded", "loading", "sleeping")]
    for row in rows[:MAX_MODELS]:
        state = row["status"]["value"]
        args = argv_list(row["status"].get("args"))
        pid = server_for(processes, args)
        ctx, unified = server_settings(args[1:], proc_env(pid) if pid else None)
        model = {"name": clean(row.get("id")), "state": state, "context": ctx}
        if state == "loaded" and time.monotonic() < stop:
            # The slots report the context as allocated (llama.cpp rounds -c up).
            slots = quiet_slots(model["name"], pid,
                                lambda: llamacpp_slots(row.get("id"), unified))
            model.update(slots, context=slots.get("context") or ctx,
                         context_memory=context_memory(pid) if pid else None)
        models.append(model)
    forget_models("llamacpp", {model["name"] for model in models} | ({""} if not models else set()))
    if not models:
        for pid, _, _ in processes:
            argv = server_argv(pid)
            name = model_of_argv(argv)
            if name:
                ctx, unified = server_settings(argv[1:], proc_env(pid))
                slots = quiet_slots(name, pid, lambda: llamacpp_slots(unified=unified))
                models.append({"name": name, "state": "loaded", **slots,
                               "context": slots.get("context") or ctx,
                               "context_memory": context_memory(pid)})
    # Only what is loaded now is remembered (model ids come from the port).
    for key in [k for k in _quiet if k not in {model["name"] for model in models}]:
        del _quiet[key]
    for gone in [p for p in _ticks if p not in _looked]:
        del _ticks[gone]
    _looked.clear()
    return models


def server_for(processes, args):
    """The trusted llama-server process running the model the API describes with `args`.

    Router mode starts one child per model; the API only says which one, the
    child's own /proc entry supplies everything that is acted on.
    """
    def model_path(argv):
        for flag in ("-m", "--model"):
            if flag in argv[:-1]:
                return argv[argv.index(flag) + 1]
        return None
    wanted = model_path(args[1:])
    for pid, comm, _ in processes:
        if comm != "llama-server":
            continue
        argv = server_argv(pid)
        if argv[1:] == list(args[1:]) or (wanted and model_path(argv[1:]) == wanted):
            return pid
    return None


def ollama_models():
    data = http_json(PORTS["ollama"], "/api/ps")
    return [{"name": clean(str(row.get("name") or "").removesuffix(":latest")), "state": "loaded",
             "context": quantity(row.get("context_length")), "vram": quantity(row.get("size_vram"))}
            for row in listed(data, "models")[:MAX_MODELS]]


def lmstudio_models(processes):
    models = []
    data = http_json(PORTS["lmstudio"], "/api/v1/models") if port_open(PORTS["lmstudio"]) else None
    loaded = [(row, instance) for row in listed(data, "models") for instance in listed(row, "loaded_instances")]
    for row, instance in loaded[:MAX_MODELS]:
        config = instance.get("config") if isinstance(instance.get("config"), dict) else {}
        models.append({"name": clean(row.get("key")), "state": "loaded", "context": quantity(config.get("context_length"))})
    if not models:
        # The daemon may run without its HTTP server; the engine's cmdline still names the model.
        for _, comm, cmdline in processes:
            name = model_from_cmdline(cmdline) if comm == "llama-server" else ""
            if name:
                models.append({"name": name, "state": "loaded", "context": None})
    return models


def vllm_port(processes):
    """The API port from the `vllm serve` command line (default 8000)."""
    for _, _, cmdline in processes:
        match = re.search(r"--port[=\s]+(\d+)", cmdline)
        if match:
            return int(match.group(1))
    return 8000


MAX_METRIC_LINE = 4096     # longer exposition lines are skipped unread
MAX_METRIC_SAMPLES = 2000  # samples kept per scrape; vLLM and llama.cpp export a few hundred
MAX_METRIC_VALUE = 1e15    # larger samples are not real; sums of 2,000 of them stay finite
LABEL_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)="((?:[^"\\]|\\.)*)"(,?)')


def metric_labels(text):
    """{name: value} of a sample's label set, e.g. 'a="1",b="2"'; None if it is malformed.

    Each label is matched once at the position where the previous one ended (no
    scanning for a later start), so the work is linear in the line's length."""
    labels, pos = {}, 0
    while pos < len(text):
        match = LABEL_RE.match(text, pos)
        if not match or (not match.group(3) and match.end() != len(text)):
            return None
        labels[match.group(1)] = match.group(2)
        pos = match.end()
    return labels


def prometheus(port, path="/metrics", prefix="vllm:"):
    """Prometheus samples from a runtime's metrics endpoint as {name: [(labels, value)]}."""
    body = http_get(port, path)
    if body is None:
        return {}
    text = body.decode("utf-8", "replace")
    samples, count = {}, 0
    for line in text.splitlines():
        if count >= MAX_METRIC_SAMPLES:
            break
        if len(line) > MAX_METRIC_LINE or not line.startswith(prefix):
            continue
        match = re.match(rf"({re.escape(prefix)}[A-Za-z0-9_:]+)(?:\{{([^}}]*)\}})?[ \t]+([^ \t]+)", line)
        if not match:
            continue
        labels = metric_labels(match.group(2) or "")
        if labels is None:
            continue
        try:
            value = float(match.group(3))
        except ValueError:
            continue
        # NaN, +Inf or huge values would break the sums and the JSON output.
        if math.isfinite(value) and abs(value) <= MAX_METRIC_VALUE:
            samples.setdefault(match.group(1), []).append((labels, value))
            count += 1
    return samples


def vllm_models(processes):
    """Model, KV-cache fill and activity of a vLLM server.

    vLLM keeps one KV-cache pool for all requests (num_gpu_blocks x block_size
    tokens), reserved at start-up; kv_cache_usage_perc (gpu_cache_usage_perc
    before v0.10) is how full that pool is, which is what "Context buffer" shows.
    """
    port = PORTS["vllm"]
    data = http_json(port, "/v1/models")
    metrics = prometheus(port)
    # One pool per engine (data parallel): match usage and size by the engine label.
    pools = {}
    for labels, _ in metrics.get("vllm:cache_config_info", []):
        size = min(MAX_QUANTITY, max(0, number(labels.get("num_gpu_blocks"))) * max(0, number(labels.get("block_size"))))
        if size:
            pools[labels.get("engine", "")] = size
    capacity, usage_samples = min(MAX_QUANTITY, sum(pools.values())), metrics.get("vllm:kv_cache_usage_perc") or metrics.get("vllm:gpu_cache_usage_perc") or []
    used = None
    for labels, value in usage_samples:
        pool = pools.get(labels.get("engine", "")) or (next(iter(pools.values())) if len(pools) == 1 else 0)
        used = (used or 0) + min(1.0, max(0.0, value)) * pool
    running = sum(value for _, value in metrics.get("vllm:num_requests_running", []))
    generated = sum(value for _, value in metrics.get("vllm:generation_tokens_total", []))
    state, now = speed_state(("vllm", port)), time.monotonic()
    previous, state["now"] = state["counters"], None
    if previous and generated >= previous[0] and running > 0:
        state["now"] = (generated - previous[0]) / max(0.001, now - previous[1])
        speed_add(state, generated - previous[0], now - previous[1])
    elif previous and generated < previous[0]:  # server restarted
        state.update(rates=[], tokens=0.0, seconds=0.0)
    if metrics:
        state["counters"] = (generated, now)
    models = []
    for row in [row for row in listed(data, "data") if not row.get("parent")][:MAX_MODELS]:  # skip LoRA adapters
        model = {"name": clean(row.get("id")), "state": "loaded", "context": quantity(row.get("max_model_len")),
                 "generating": running > 0, "speed": speed_report(state)}
        if capacity and used is not None:
            model.update(context=capacity, context_used=min(capacity, round(used)))
        models.append(model)
    return models


def strata_port(processes):
    """The API port from Strata's serve.server command line (default 8080)."""
    def find(procs):
        for _, _, cmdline in procs:
            ports = [int(match.group(1)) for match in re.finditer(r"--port[=\s]+(\d{1,5})(?!\d)", cmdline[:65536])]
            ports = [port for port in ports if 1 <= port <= 65535]
            if ports:
                return ports[-1]
        return None
    servers = [p for p in processes if "serve.server" in p[2] or "serve/server.py" in p[2]]
    if servers:
        return find(servers) or 8080
    return find(processes) or 8080


def strata_model_from_cmdline(processes):
    """Fallback model name from Strata's command line (pure string, no file I/O).

    Only returned when a Strata engine process is running so a bare server with
    no loaded model does not falsely claim one when HTTP polling is skipped.
    """
    engines = [(pid, comm, cmdline) for pid, comm, cmdline in processes
               if comm == "strata" or comm.startswith("strata-")]
    if not engines:
        return ""
    for _, _, cmdline in processes:
        match = re.search(r"--config[=\s]+(\S+)", cmdline[:65536])
        if match:
            base = os.path.basename(match.group(1))
            name = re.sub(r"\.json$", "", re.sub(r"^strata-", "", base))
            cleaned = clean(name)
            if cleaned:
                return cleaned
    # Only scan engine processes for -m/--model so Python's `-m serve.server` is never mistaken for a model.
    for _, _, cmdline in engines:
        name = model_from_cmdline(cmdline[:65536])
        if name:
            return name
    return ""


def _strata_slots(port):
    """Context fill and activity from Strata's llama.cpp-compatible /slots endpoint."""
    raw = http_json(port, "/slots")
    slots = [slot for slot in raw[:64] if isinstance(slot, dict)] if isinstance(raw, list) else []
    if not slots:
        return {}
    used = max((quantity(slot.get("n_prompt_tokens")) or 0) for slot in slots)
    sizes = [quantity(slot.get("n_ctx")) or 0 for slot in slots]
    size = max(sizes) or None
    generating = any(bool(slot.get("is_processing")) for slot in slots)
    out = {"context_used": min(MAX_QUANTITY, used), "generating": generating}
    if size:
        out["context"] = min(MAX_QUANTITY, size)
    return out


def _strata_recent_speeds(state, recent):
    """Accumulate finished-request decode speeds from /v1/telemetry recent[], deduplicated."""
    if not isinstance(recent, list):
        return
    seen = state.setdefault("seen", [])
    rows = [row for row in recent[:50] if isinstance(row, dict)]
    for row in reversed(rows):
        out_toks = quantity(row.get("output_tokens"))
        dec_ms = finite(row.get("decode_ms"))
        if not out_toks or dec_ms is None or not 0.001 <= dec_ms <= 86_400_000:
            continue
        rid = clean(row.get("id"), 64)
        rtime = finite(row.get("time"))
        dedupe = ("id", rid) if rid else ("row", rtime, out_toks, round(dec_ms, 3))
        if dedupe in seen:
            continue
        seen.append(dedupe)
        if len(seen) > 128:
            del seen[:-128]
        speed_add(state, out_toks, dec_ms / 1000.0)


def strata_models(processes, poll_http=True):
    """Model, context usage and generation speed of a Strata server.

    Prefers the read-only /v1/telemetry v1 endpoint, reading /slots in solo mode
    (when work.slots is empty) for context usage and busy state. Falls back to
    /v1/models + /slots for older Strata servers, and to the engine command line
    when HTTP polling is skipped.
    """
    port = PORTS["strata"]
    if not poll_http or (processes and not _has_strata_server(processes)):
        name = strata_model_from_cmdline(processes)
        models = [{"name": name, "state": "loaded", "context": None}] if name else []
        forget_models("strata", {m["name"] for m in models})
        return models
    tel = http_json(port, "/v1/telemetry")
    if isinstance(tel, dict) and isinstance(tel.get("model"), dict):
        model_info = tel["model"]
        name = clean(model_info.get("id"))
        loaded = model_info.get("loaded")
        state_name = "sleeping" if loaded is False else "loaded"
        context = quantity(model_info.get("context"))
        work = tel.get("work") if isinstance(tel.get("work"), dict) else {}
        rates = tel.get("rates") if isinstance(tel.get("rates"), dict) else {}
        inst = tel.get("instance") if isinstance(tel.get("instance"), dict) else {}
        instance_key = (clean(inst.get("id"), 64), finite(inst.get("boot_time")))
        ans_rate = finite(rates.get("answer_tok_s"))
        context_used = None
        generating = False
        if loaded is not False:
            raw_slots = [slot for slot in (work.get("slots") if isinstance(work.get("slots"), list) else [])[:64]
                         if isinstance(slot, dict)]
            if raw_slots:
                active_tokens, idle_tokens = [], []
                for slot in raw_slots:
                    if slot.get("state") in ("reading", "decoding"):
                        active_tokens.append((quantity(slot.get("prompt_tokens")) or 0)
                                             + (quantity(slot.get("generated")) or 0))
                    else:
                        idle_tokens.append(quantity(slot.get("held_tokens")) or 0)
                if active_tokens:
                    generating = True
                    context_used = max(active_tokens)
                elif idle_tokens:
                    context_used = max(idle_tokens)
            else:
                slot_info = _strata_slots(port)
                if slot_info:
                    context_used = slot_info.get("context_used")
                    context = context or slot_info.get("context")
                    generating = bool(slot_info.get("generating"))
            if (quantity(work.get("active")) or 0) > 0 or (ans_rate is not None and 0 < ans_rate <= 1e6):
                generating = True
            if context_used is not None:
                context_used = min(context, context_used) if context else min(MAX_QUANTITY, context_used)

        speed_key = name or str(port)
        state = speed_state(("strata", speed_key))
        prev_inst = state.get("instance")
        now_t = time.monotonic()
        counter = quantity(rates.get("output_tokens_server_counter"))
        previous = state["counters"]
        inst_changed = instance_key != ("", None) and prev_inst is not None and prev_inst != instance_key
        counter_reset = previous is not None and counter is not None and counter < previous[0]
        if inst_changed or counter_reset:
            state.update(rates=[], tokens=0.0, seconds=0.0, counters=None, seen=[], server_avg=None)
            previous = None
        if instance_key != ("", None):
            state["instance"] = instance_key

        _strata_recent_speeds(state, tel.get("recent"))

        state["now"] = None
        if generating:
            if ans_rate is not None and 0 < ans_rate <= 1e6:
                state["now"] = ans_rate
            elif previous and counter is not None and counter > previous[0] and now_t > previous[1]:
                derived = (counter - previous[0]) / max(0.001, now_t - previous[1])
                if 0 < derived <= 1e6:
                    state["now"] = derived
        if counter is not None:
            state["counters"] = (counter, now_t)

        model = {"name": name, "state": state_name, "context": context,
                 "generating": generating, "speed": speed_report(state)}
        if context_used is not None and state_name != "sleeping":
            model["context_used"] = context_used
        models = [model] if name or state_name == "loaded" else []
        forget_models("strata", {speed_key} if models else set())
        return models

    # Legacy fallback (older Strata without /v1/telemetry or auth-protected telemetry).
    data = http_json(port, "/v1/models")
    models = []
    for row in listed(data, "data"):
        if row.get("alias_of"):
            continue
        arch = row.get("architecture") if isinstance(row.get("architecture"), dict) else {}
        out_mods = arch.get("output_modalities")
        if isinstance(out_mods, list) and "image" in out_mods and "text" not in out_mods:
            continue
        status = row.get("status") if isinstance(row.get("status"), dict) else {}
        status_val = status.get("value")
        state_name = "sleeping" if status_val == "unloaded" else "loaded"
        limit = row.get("limit") if isinstance(row.get("limit"), dict) else {}
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        context = quantity(limit.get("context")) or quantity(meta.get("n_ctx"))
        models.append({"name": clean(row.get("id")), "state": state_name, "context": context})
        if len(models) >= MAX_MODELS:
            break
    if any(model["state"] == "loaded" for model in models):
        slot_info = _strata_slots(port)
        if slot_info:
            for model in models:
                if model["state"] == "loaded":
                    ctx = model.get("context") or slot_info.get("context")
                    used = slot_info.get("context_used")
                    model.update(context=ctx, generating=bool(slot_info.get("generating")))
                    if used is not None:
                        model["context_used"] = min(ctx, used) if ctx else used
                    break
    if not models:
        name = strata_model_from_cmdline(processes)
        if name:
            models.append({"name": name, "state": "loaded", "context": None})
    forget_models("strata", {m["name"] for m in models})
    return models


UNIT_DIRS = ("~/.config/systemd/user", "/etc/systemd/user", "/usr/lib/systemd/user",
             "/etc/systemd/system", "/usr/lib/systemd/system")
INSTALL_HINTS = {
    "llamacpp": {"commands": ("llama-server",), "units": ("llama-server.service",)},
    "ollama": {"commands": ("ollama",), "units": ("ollama.service",), "paths": ("/Applications/Ollama.app",)},
    "lmstudio": {"commands": ("lms", "lm-studio"),
                 "paths": ("~/.lmstudio", "/Applications/LM Studio.app", "~/Applications/LM Studio.app")},
    "vllm": {"commands": ("vllm",), "units": ("vllm.service",), "module": "vllm"},
    # Never check "strata" on PATH: /usr/bin/strata can be an unrelated file manager.
    "strata": {
        "units": ("strata.service",),
        "paths": ("~/.local/share/strata/terminal", "~/.local/share/strata/components",
                  "~/.local/share/strata/install", "~/.strata",
                  "/Applications/Strata.app", "~/Applications/Strata.app"),
        "xdg_data_paths": ("strata/terminal", "strata/components", "strata/install"),
    },
    "mlx": {"commands": ("mlx_lm.server", "mlx_lm"), "module": "mlx_lm"},
}
_installed = {"tick": 0, "found": {}}


def installed_runtimes(every=30):
    """Which runtimes exist on this machine, refreshed every `every` snapshots (about a minute).

    Lets the panel say "not installed" instead of "stopped". A runtime counts as
    installed when its command is on PATH, a systemd unit for it exists, its data
    folder exists, or (vLLM) the Python package is importable.
    """
    _installed["tick"] += 1
    if _installed["tick"] % every != 1:
        return _installed["found"]
    xdg_data = os.environ.get("XDG_DATA_HOME", "")
    found = {}
    for runtime, hints in INSTALL_HINTS.items():
        hit = any(shutil.which(command) for command in hints.get("commands", ()))
        hit = hit or any(os.path.exists(os.path.expanduser(f"{folder}/{unit}"))
                         for unit in hints.get("units", ()) for folder in UNIT_DIRS)
        hit = hit or any(os.path.exists(os.path.expanduser(path)) for path in hints.get("paths", ()))
        if not hit and xdg_data.startswith("/"):
            hit = any(os.path.exists(os.path.join(xdg_data, rel)) for rel in hints.get("xdg_data_paths", ()))
        if not hit and hints.get("module"):
            try:
                hit = importlib.util.find_spec(hints["module"]) is not None
            except (ImportError, ValueError):
                hit = False
        found[runtime] = hit
    _installed["found"] = found
    return found


_other_cache = {"tick": 0, "apps": []}


def other_gpu_apps(llm_pids, every=5):
    """Non-LLM programs holding VRAM (desktop, browser, ...), refreshed every `every` snapshots."""
    _other_cache["tick"] += 1
    if _other_cache["tick"] % every != 1:
        return _other_cache["apps"]
    usage = {}
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit() or entry.name in llm_pids or not trusted(entry.name):
            continue
        resident, _ = proc_vram(entry.name)
        if resident >= 16 * 2**20:
            name = clean(read(f"/proc/{entry.name}/comm"), 40) or entry.name
            usage[name] = usage.get(name, 0) + resident
    _other_cache["apps"] = [{"name": name, "vram": vram} for name, vram in sorted(usage.items(), key=lambda item: -item[1])[:5]]
    return _other_cache["apps"]


# --- macOS (Apple Silicon, Metal, unified memory) -------------------------------
#
# No /proc and no DRM fdinfo: processes come from `ps`, listening and client
# sockets from `lsof`, the GPU from the IORegistry (`ioreg`) and memory from
# `sysctl` and `vm_stat`. The model's weights, KV cache and Metal buffers live in
# the one unified memory pool the CPU uses too, so "VRAM" on macOS means the
# unified memory a runtime holds, and a model "spills" when macOS has to swap
# it out or it needs more than the GPU may wire (iogpu.wired_limit_mb).

IS_MAC = sys.platform == "darwin"
MAC_RUNTIMES = RUNTIMES + ("mlx",)
NAMES["mlx"] = "MLX LM"
PORTS.setdefault("mlx", 8080)   # mlx_lm.server's default; --port wins
DEFAULT_PORTS = dict(PORTS)
# Absolute paths: a PATH entry of another account cannot stand in for them.
PS, LSOF, IOREG, SYSCTL, VM_STAT = "/bin/ps", "/usr/sbin/lsof", "/usr/sbin/ioreg", "/usr/sbin/sysctl", "/usr/bin/vm_stat"
MAC_TOOL_LIMIT = 16 * 2**20
SPILL_SHOWN = 256 * 2**20       # the panels show a warning from here on
MAC_PROCS = {}                  # pid (str) -> ps row of the current snapshot


def _mac_proc(pid):
    """The ps row of `pid` in this snapshot (macOS only), else None."""
    return MAC_PROCS.get(str(pid)) if IS_MAC and MAC_PROCS else None


def run_bytes(argv, timeout=3.0, limit=MAC_TOOL_LIMIT):
    """stdout of a short system tool (ps, lsof, ioreg, sysctl, vm_stat), b"" when it
    cannot run or runs too long. A non-zero exit keeps what it printed: `sysctl`
    exits 1 for one unknown name but still prints the others, `lsof` exits 1
    when it finds nothing."""
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return b""
    return result.stdout[:limit]


def run_text(argv, timeout=3.0):
    return run_bytes(argv, timeout).decode("utf-8", "replace")


def _libsystem():
    import ctypes
    return ctypes, ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)


def mac_procargs(pid):
    """(executable, argv) of one of our own processes from sysctl KERN_PROCARGS2,
    which keeps spaces inside arguments (ps joins them), or None."""
    try:
        ctypes, libc = _libsystem()
        libc.sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                                ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
        argmax, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        if libc.sysctl((ctypes.c_int * 2)(1, 8), 2, ctypes.byref(argmax), ctypes.byref(size), None, 0) != 0:
            return None  # CTL_KERN, KERN_ARGMAX
        buffer, size = ctypes.create_string_buffer(argmax.value), ctypes.c_size_t(argmax.value)
        if libc.sysctl((ctypes.c_int * 3)(1, 49, int(pid)), 3, buffer, ctypes.byref(size), None, 0) != 0:
            return None  # CTL_KERN, KERN_PROCARGS2: argc, exec path, padding, argv, environment
        raw = buffer.raw[:size.value]
        argc = int.from_bytes(raw[:4], sys.byteorder)
        executable, _, rest = raw[4:].partition(b"\0")
        argv = [arg.decode("utf-8", "replace") for arg in rest.lstrip(b"\0").split(b"\0")[:argc]]
        return executable.decode("utf-8", "replace"), argv
    except (OSError, ValueError, AttributeError, ImportError):
        return None


def mac_footprint(pid):
    """Physical footprint of a process (what Activity Monitor calls Memory), from
    proc_pid_rusage: it includes the Metal/IOAccelerator memory the process
    holds, which RSS leaves out. None for another account's process."""
    try:
        ctypes, libc = _libsystem()

        class RusageInfoV0(ctypes.Structure):
            _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
                "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins",
                "wired_size", "resident_size", "phys_footprint", "proc_start_abstime", "proc_exit_abstime")]
        info = RusageInfoV0()
        if libc.proc_pid_rusage(int(pid), 0, ctypes.byref(info)) != 0:  # RUSAGE_INFO_V0
            return None
        return int(info.phys_footprint)
    except (OSError, ValueError, AttributeError, ImportError):
        return None


def cputime_ticks(text):
    """ps `time` ("[dd-][hh:]mm:ss.cc") in clock ticks (1/100 s), None if malformed."""
    days, _, clock = text.strip().rpartition("-")
    try:
        seconds = 0.0
        for part in clock.split(":"):
            seconds = seconds * 60 + float(part)
        seconds += int(days or 0) * 86400
    except ValueError:
        return None
    return round(seconds * 100) if math.isfinite(seconds) and seconds >= 0 else None


def parse_ps(stats_text, args_text):
    """{pid: row} from `ps -axo pid=,ppid=,uid=,rss=,pcpu=,time=,comm=` and
    `ps -axww -o pid=,args=`. Two calls because comm (the executable path, e.g.
    /Applications/LM Studio.app/Contents/MacOS/LM Studio) can hold spaces: as the
    last column it is read whole."""
    table = {}
    for line in stats_text.splitlines():
        parts = line.split(None, 6)
        if len(parts) < 7 or not parts[0].isdigit():
            continue
        pid, ppid, uid, rss, pcpu, cputime, comm = parts
        try:
            table[pid] = {"pid": pid, "ppid": ppid, "uid": int(uid), "rss": int(rss) * 1024,
                          "pcpu": finite(float(pcpu)) or 0.0, "ticks": cputime_ticks(cputime),
                          "comm": comm.strip(), "name": os.path.basename(comm.strip()), "args": comm.strip()}
        except ValueError:
            continue
    for line in args_text.splitlines():
        pid, _, args = line.strip().partition(" ")
        if pid in table and args.strip():
            table[pid]["args"] = args.strip()
    return table


def mac_ps():
    return parse_ps(run_text([PS, "-axo", "pid=,ppid=,uid=,rss=,pcpu=,time=,comm="]),
                    run_text([PS, "-axww", "-o", "pid=,args="]))


def mac_argv(info):
    """A process's arguments: exact from KERN_PROCARGS2 for our own processes,
    else the ps command line split at spaces."""
    if "argv" not in info:
        exact = mac_procargs(info["pid"]) if info["uid"] == os.getuid() else None
        info["argv"] = exact[1] if exact and exact[1] else info["args"].split()
    return info["argv"]


MLX_RE = re.compile(r"\bmlx_(?:lm|vlm)(?:\.server\b|\s+server\b|/server\.py\b)|\bmlx_lm\.server\b|\bmlx-lm\s+serve")
VLLM_RE = re.compile(r"\bvllm(\s+serve\b|\.entrypoints)")


def mac_classify(info):
    """The runtime a macOS process belongs to, or None. The app bundle or path
    decides before the name: LM Studio's engine and old Ollama runners are also
    called llama-server."""
    name, comm, args = info["name"], info["comm"], info["args"]
    where = f"{comm} {args}"
    lower = where.lower()
    if "llm-monitor.py" in args:
        return None
    if name == "ollama" or "ollama.app/" in lower or "/ollama/" in where or "/blobs/sha256-" in where:
        return "ollama"
    if "lm studio" in lower or ".lmstudio" in where or "lm-studio" in where:
        return "lmstudio"
    if name == "llama-server" or name in LLAMACPP_TOOLS:
        return "llamacpp"
    if MLX_RE.search(args):
        return "mlx"
    if name.lower().startswith("vllm") or VLLM_RE.search(args):
        return "vllm"
    if name == "strata" or name.startswith("strata-"):
        if (re.search(r"(?:^|\s)--serve(?:\s|$)", args)
                or "/strata/components/" in where
                or "strata.app/" in lower):
            return "strata"
    if name.lower().startswith("python") and re.search(r"(?:^|\s)(?:-m\s+serve\.server|[^\s]*serve/server\.py)(?:\s|$)", args):
        if "strata" in lower or "/strata/" in lower:
            return "strata"
    return None


def mac_process_groups(table):
    """Trusted runtime processes as (pid, name, command line), grouped by runtime id."""
    groups = {}
    me = str(os.getpid())
    for pid, info in table.items():
        if pid == me or info["uid"] not in (os.getuid(), 0):
            continue
        runtime = mac_classify(info)
        if runtime:
            groups.setdefault(runtime, []).append((pid, info["name"], info["args"]))
    return groups


def parse_lsof(text):
    """[{pid, command, state, local, remote}] from `lsof -F pcfnT` TCP sockets."""
    sockets, pid, command, current = [], None, "", None

    def flush():
        if current and current.get("name"):
            local, _, remote = current["name"].partition("->")
            sockets.append({"pid": pid, "command": command, "state": current.get("state", ""),
                            "local": port_of(local), "remote": port_of(remote) if remote else None})
    for line in text.splitlines():
        tag, value = line[:1], line[1:]
        if tag == "p":
            flush()
            pid, command, current = value, "", None
        elif tag == "c":
            command = value
        elif tag == "f":
            flush()
            current = {}
        elif tag == "n" and current is not None:
            current["name"] = value
        elif tag == "T" and current is not None and value.startswith("ST="):
            current["state"] = value[3:]
    flush()
    return sockets


def port_of(address):
    """The port of "127.0.0.1:11434", "[::1]:8080" or "*:1234", else None."""
    port = address.rsplit(":", 1)[-1] if ":" in address else ""
    return int(port) if port.isdigit() and 0 < int(port) < 65536 else None


def mac_sockets():
    return parse_lsof(run_text([LSOF, "-nP", "+c", "0", "-iTCP", "-sTCP:LISTEN,ESTABLISHED", "-F", "pcfnT"], timeout=4.0))


def mac_client_label(info, command):
    args = (info or {}).get("args", "") or command
    if "opencode" in args:
        return "opencode"
    if "/pi/" in args or command == "pi":
        return "pi"
    if "lm studio" in args.lower() or "llm-monitor.py" in args:
        return None
    return clean((info or {}).get("name") or command, 40) or None


def mac_ports_and_clients(groups, sockets, table):
    """({runtime: API port}, {runtime: [client labels]}) from the sockets.

    A runtime's port is the one its own processes listen on (its default when
    it is among them), so `llama-server --port 8081` or `mlx_lm.server --port
    8090` is found without parsing flags. Clients are the other processes with
    a connection to that port."""
    owner = {pid: runtime for runtime, processes in groups.items() for pid, _, _ in processes}
    listening = {}
    for sock in sockets:
        runtime = owner.get(sock["pid"])
        if runtime and sock["state"] == "LISTEN" and sock["local"]:
            listening.setdefault(runtime, set()).add(sock["local"])
    ports = {}
    for runtime in groups:
        if runtime == "strata" and not _has_strata_server(groups[runtime]):
            continue
        found = listening.get(runtime, set())
        default = DEFAULT_PORTS.get(runtime)
        ports[runtime] = default if default in found or not found else min(found)
    by_port = {}
    for runtime, port in ports.items():
        if port not in by_port or port in listening.get(runtime, set()):
            by_port[port] = runtime
    clients = {}
    for sock in sockets:
        runtime = by_port.get(sock["remote"])
        if not runtime or sock["state"] != "ESTABLISHED" or sock["pid"] in owner:
            continue
        info = table.get(sock["pid"])
        if info is None or info["uid"] != os.getuid():
            continue
        label = mac_client_label(info, sock["command"])
        if label and label not in clients.setdefault(runtime, []):
            clients[runtime].append(label)
    return ports, clients


def parse_sysctl(text):
    """{name: value} of `sysctl name ...` output ("hw.memsize: 38654705664")."""
    values = {}
    for line in text.splitlines():
        name, sep, value = line.partition(":")
        if sep and name.strip():
            values[name.strip()] = value.strip()
    return values


def parse_swapusage(text):
    """(total, used) bytes of vm.swapusage ("total = 2048.00M  used = 1076.25M ...")."""
    scale = {"B": 1, "K": 2**10, "M": 2**20, "G": 2**30, "T": 2**40}

    def field(name):
        match = re.search(rf"{name}\s*=\s*([\d.]+)([BKMGT]?)", text or "")
        if not match:
            return 0
        value = finite(float(match.group(1))) or 0
        return min(MAX_QUANTITY, int(value * scale[match.group(2) or "B"]))
    return field("total"), field("used")


def parse_vm_stat(text):
    """{name: pages, "page_size": bytes} of vm_stat output (names in lower case)."""
    values = {"page_size": 16384}
    for line in text.splitlines():
        match = re.search(r"page size of (\d+) bytes", line)
        if match:
            values["page_size"] = int(match.group(1))
            continue
        name, sep, value = line.partition(":")
        value = value.strip().rstrip(".")
        if sep and value.isdigit():
            values[name.strip().strip('"').lower()] = int(value)
    return values


def mac_memory(vm, total):
    """Unified memory in use like Activity Monitor's "Memory Used": app memory
    (anonymous pages that are not purgeable) + wired + compressed."""
    page = vm["page_size"]
    wired = vm.get("pages wired down", 0) * page
    compressed = vm.get("pages occupied by compressor", 0) * page
    if "anonymous pages" in vm:
        app = max(0, vm["anonymous pages"] - vm.get("pages purgeable", 0)) * page
        used = app + wired + compressed
    else:
        free = sum(vm.get(key, 0) for key in ("pages free", "pages inactive", "pages speculative")) * page
        used = total - free if total else 0
    used = max(0, min(used, total)) if total else max(0, used)
    return {"used": used, "wired": wired, "compressed": compressed}


def _ioreg_text(value):
    if isinstance(value, bytes):
        value = value.split(b"\0")[0].decode("utf-8", "replace")
    return clean(value, 60) if isinstance(value, str) else ""


def parse_ioreg(data):
    """Apple GPU figures from `ioreg -a -r -c IOAccelerator -d 1` (a plist array).

    PerformanceStatistics of the AGX accelerator: Device / Renderer / Tiler
    Utilization % and the system memory the GPU has in use and allocated."""
    import plistlib
    try:
        entries = plistlib.loads(data) if data else []
    except Exception:  # plistlib raises several types on bad input
        return None
    entries = entries if isinstance(entries, list) else [entries]
    candidates = [entry for entry in entries if isinstance(entry, dict)
                  and isinstance(entry.get("PerformanceStatistics"), dict)]
    if not candidates:
        return None
    # The Apple GPU (AGX...) first, should another accelerator be listed too.
    entry = sorted(candidates, key=lambda e: not str(e.get("IOClass", "")).startswith("AGX"))[0]
    stats = entry["PerformanceStatistics"]

    def percent(key):
        value = finite(stats.get(key))
        return max(0.0, min(100.0, float(value))) if value is not None else None
    return {"name": _ioreg_text(entry.get("model")),
            "cores": quantity(entry.get("gpu-core-count")),
            "busy": percent("Device Utilization %"),
            "renderer": percent("Renderer Utilization %"),
            "tiler": percent("Tiler Utilization %"),
            "in_use": quantity(stats.get("In use system memory")),
            "allocated": quantity(stats.get("Alloc system memory"))}


def gpu_wired_limit(memsize, limit_mb=0):
    """How much unified memory the GPU may wire: iogpu.wired_limit_mb when set,
    else macOS's default working set (about 2/3 of RAM up to 36 GiB, 3/4 above)."""
    if limit_mb and limit_mb > 0:
        return min(memsize or MAX_QUANTITY, limit_mb * 2**20)
    return int(memsize * (0.75 if memsize > 36 * 2**30 else 2 / 3))


PRESSURE = {1: "normal", 2: "warn", 4: "critical"}
SYSCTL_NAMES = ("hw.memsize", "machdep.cpu.brand_string", "kern.memorystatus_vm_pressure_level",
                "vm.swapusage", "iogpu.wired_limit_mb", "hw.ncpu")
_mac_state = {"swapouts": None, "time": None}


def mac_system():
    """(gpu, system, memory_pressure) blocks of a macOS snapshot."""
    values = parse_sysctl(run_text([SYSCTL, *SYSCTL_NAMES]))
    memsize = number(values.get("hw.memsize"), 0)
    vm = parse_vm_stat(run_text([VM_STAT]))
    memory = mac_memory(vm, memsize)
    gpu = parse_ioreg(run_bytes([IOREG, "-a", "-r", "-c", "IOAccelerator", "-d", "1"])) or {}
    swap_total, swap_used = parse_swapusage(values.get("vm.swapusage", ""))
    now, swapouts = time.monotonic(), vm.get("swapouts")
    rate = None
    if swapouts is not None and _mac_state["swapouts"] is not None and now > _mac_state["time"]:
        rate = max(0, swapouts - _mac_state["swapouts"]) / (now - _mac_state["time"])
    _mac_state.update(swapouts=swapouts, time=now)
    level = PRESSURE.get(number(values.get("kern.memorystatus_vm_pressure_level"), 0))
    chip = clean(values.get("machdep.cpu.brand_string"), 60)
    limit = gpu_wired_limit(memsize, number(values.get("iogpu.wired_limit_mb"), 0))
    gpu_block = {
        # The schema the panels know: "VRAM" is the unified memory pool.
        "vram_used": memory["used"], "vram_total": memsize,
        "busy": gpu.get("busy"), "temp": None, "power": None, "slot": "",
        "unified": True, "name": gpu.get("name") or chip, "chip": chip, "cores": gpu.get("cores"),
        "renderer": gpu.get("renderer"), "tiler": gpu.get("tiler"),
        "gpu_memory": gpu.get("in_use"), "gpu_memory_allocated": gpu.get("allocated"),
        "gpu_limit": limit,
    }
    pressure = {"level": level, "swap_used": swap_used, "swap_total": swap_total,
                "swapouts_per_s": round(rate, 1) if rate is not None else None,
                "compressed": memory["compressed"], "wired": memory["wired"]}
    return gpu_block, {"cpu": None, "mem_used": memory["used"], "mem_total": memsize}, pressure


def mac_model_memory(runtime, processes, sizes, models):
    """Unified memory a runtime's model(s) hold, each byte counted once.

    Ollama: the runner holds the model, `ollama serve` and the menu bar app do
    not; /api/ps reports the same bytes, so the larger of the two is taken,
    never their sum. LM Studio: its Electron helpers are not the model, the
    largest of its processes holds it (counted only while a model is loaded).
    Other runtimes (llama-server, mlx_lm.server, vLLM) are model processes."""
    if runtime == "ollama":
        runners = sum(sizes[pid] for pid, _, args in processes if re.search(r"\brunner\b", args))
        return max(runners, sum(model.get("vram") or 0 for model in models))
    if runtime == "lmstudio":
        return max((sizes[pid] for pid, _, _ in processes), default=0) if models else 0
    return sum(sizes[pid] for pid, _, _ in processes)


def mlx_models(processes):
    """mlx_lm.server names its model on the command line; without --model it
    loads the one each request asks for (its /v1/models lists the whole
    Hugging Face cache, not what is loaded)."""
    models = []
    for pid, _, cmdline in processes:
        name = model_of_argv(server_argv(pid)) or model_from_cmdline(cmdline)
        if name and all(model["name"] != name for model in models):
            models.append({"name": name, "state": "loaded", "context": None})
    return models


def runtime_models(runtime, processes, poll_http=True):
    if not processes:
        return []
    if runtime == "llamacpp":
        return llamacpp_models(processes)
    if runtime == "ollama":
        return ollama_models()
    if runtime == "vllm":
        return vllm_models(processes)
    if runtime == "strata":
        return strata_models(processes, poll_http=poll_http)
    if runtime == "mlx":
        return mlx_models(processes)
    return lmstudio_models(processes)


def mac_other_apps(table, llm_pids):
    """The five largest other programs in unified memory (helpers summed by name)."""
    usage = {}
    for pid, info in table.items():
        if pid in llm_pids or info["uid"] != os.getuid():
            continue
        name = clean(re.sub(r" Helper( \(.*\))?$", "", info["name"]), 40) or pid
        usage[name] = usage.get(name, 0) + info["rss"]
    return [{"name": name, "vram": size} for name, size in sorted(usage.items(), key=lambda item: -item[1])[:5]
            if size >= 64 * 2**20]


def mac_spill(llm_vram, gpu, pressure, active):
    """(bytes, reason) of model memory that is not in fast unified memory.

    "gpu_limit": the models need more than the GPU may wire, Metal pages the
    rest. "swap": macOS is under memory pressure or swapping out right now, so
    part of the models (up to the swap in use) may be on the SSD."""
    if not active or not llm_vram:
        return 0, None
    over = max(0, llm_vram - (gpu.get("gpu_limit") or llm_vram))
    swapping = pressure["level"] in ("warn", "critical") or (pressure["swapouts_per_s"] or 0) > 0
    swapped = min(llm_vram, pressure["swap_used"]) if swapping else 0
    if max(over, swapped) < SPILL_SHOWN:
        return 0, None
    return (over, "gpu_limit") if over >= swapped else (swapped, "swap")


def mac_snapshot():
    global _last_time
    _last_time = time.monotonic()
    table = mac_ps()
    MAC_PROCS.clear()
    MAC_PROCS.update(table)
    groups = mac_process_groups(table)
    sockets = mac_sockets() if groups else []
    ports, clients = mac_ports_and_clients(groups, sockets, table)
    owner = {pid: runtime for runtime, processes in groups.items() for pid, _, _ in processes}
    listening_by_port = {}
    for sock in sockets:
        runtime = owner.get(sock["pid"])
        if runtime and sock["state"] == "LISTEN" and sock["local"]:
            listening_by_port.setdefault(sock["local"], set()).add(runtime)
    PORTS.update(DEFAULT_PORTS)  # a stopped runtime is looked for on its default port again
    PORTS.update(ports)
    installed = installed_runtimes()
    runtimes, seen = [], set()
    for runtime in MAC_RUNTIMES:
        processes = groups.get(runtime, [])
        seen.update(pid for pid, _, _ in processes)
        sizes = {pid: max(table[pid]["rss"], mac_footprint(pid) or 0) for pid, _, _ in processes}
        poll_http = True
        if runtime == "strata" and processes:
            listeners = listening_by_port.get(PORTS["strata"], set())
            if listeners and "strata" not in listeners:
                poll_http = False
        try:
            models = runtime_models(runtime, processes, poll_http=poll_http)
        except Exception:  # a reply of an unexpected shape: no model details this time
            models = []
        runtimes.append({"id": runtime, "name": NAMES[runtime], "running": bool(processes),
                         "installed": bool(processes) or installed.get(runtime, True),
                         "processes": len(processes),
                         "cpu": round(sum(table[pid]["pcpu"] for pid, _, _ in processes) / CPUS, 1) if processes else None,
                         "memory": sum(sizes.values()),
                         "vram": mac_model_memory(runtime, processes, sizes, models) if processes else 0,
                         "models": models, "spilled": 0, "clients": clients.get(runtime, []),
                         "port": ports.get(runtime)})
    gpu, system, pressure = mac_system()
    system["cpu"] = round(min(100.0, sum(info["pcpu"] for info in table.values()) / CPUS), 1) if table else None
    loaded = [runtime for runtime in runtimes
              if any(model["state"] in ("loaded", "loading") for model in runtime["models"]) or runtime["vram"] > 512 * 2**20]
    llm_vram = sum(runtime["vram"] for runtime in runtimes)
    if system["mem_total"]:
        llm_vram = min(llm_vram, system["mem_total"])
    spilled, reason = mac_spill(llm_vram, gpu, pressure, bool(loaded))
    for runtime in runtimes:  # each runtime's share of what spilled
        runtime["spilled"] = int(spilled * runtime["vram"] / llm_vram) if spilled and llm_vram else 0
    return {
        "time": int(time.time()),
        "platform": "darwin",
        "gpu": gpu,
        "system": system,
        "memory_pressure": pressure,
        "runtimes": runtimes,
        "active": bool(loaded),
        "llm_vram": llm_vram,
        "llm_spilled": spilled,
        "spill": {"bytes": spilled, "reason": reason},
        "other_vram": max(0, system["mem_used"] - llm_vram),
        "other_apps": mac_other_apps(table, seen),
        "busy": bool(loaded) and (gpu.get("busy") or 0) >= 20,
        "primary": next((primary(runtime) for runtime in sorted(loaded, key=lambda r: -r["vram"])), None),
    }


# --- Free model memory (macOS panel's button) ------------------------------------

def http_post(port, path, payload, timeout=30.0):
    """Parsed JSON reply (or {}) of a local POST, None when it fails. Only run
    when the user asks to free memory; the reply is capped like http_get's."""
    body = json.dumps(payload).encode()
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("POST", path, body, {"Content-Type": "application/json", "Connection": "close"})
        response = connection.getresponse()
        data = response.read(HTTP_LIMIT + 1)
        if not 200 <= response.status < 300 or len(data) > HTTP_LIMIT:
            return None
        try:
            # Ollama answers with JSON lines; the last one is the result.
            lines = [line for line in data.decode("utf-8", "replace").splitlines() if line.strip()]
            return json.loads(lines[-1], parse_constant=_no_constant) if lines else {}
        except ValueError:
            return {}
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def lms_command():
    return shutil.which("lms") or next((path for path in (os.path.expanduser("~/.lmstudio/bin/lms"),)
                                        if os.access(path, os.X_OK)), None)


def free_models():
    """Unload what can be unloaded through the runtimes' own APIs; name the rest.

    Ollama: every loaded model with keep_alive 0 (the server keeps running).
    llama.cpp router: POST /models/unload per loaded model. LM Studio: `lms
    unload --all`. A single-model llama-server, mlx_lm.server or vLLM has no
    unload call: they are listed as "manual", to be stopped where they run."""
    if IS_MAC:
        table = mac_ps()
        MAC_PROCS.clear()
        MAC_PROCS.update(table)
        groups = mac_process_groups(table)
        sockets = mac_sockets() if groups else []
        ports, _ = mac_ports_and_clients(groups, sockets, table)
        PORTS.update(DEFAULT_PORTS)
        PORTS.update(ports)
        owner = {pid: runtime for runtime, processes in groups.items() for pid, _, _ in processes}
        listening_by_port = {}
        for sock in sockets:
            runtime = owner.get(sock["pid"])
            if runtime and sock["state"] == "LISTEN" and sock["local"]:
                listening_by_port.setdefault(sock["local"], set()).add(runtime)
    else:
        groups = process_table()
        PORTS.update(DEFAULT_PORTS)
        if groups.get("strata"):
            PORTS["strata"] = strata_port(groups["strata"])
        listening_by_port = None
    freed, failed, manual = [], [], []
    if groups.get("ollama") or port_open(PORTS["ollama"]):
        for row in listed(http_json(PORTS["ollama"], "/api/ps"), "models")[:64]:
            name = str(row.get("name") or row.get("model") or "")
            if not name:
                continue
            reply = http_post(PORTS["ollama"], "/api/generate", {"model": name, "keep_alive": 0})
            (freed if reply is not None else failed).append(f"Ollama {clean(name.removesuffix(':latest'))}")
    if groups.get("llamacpp"):
        servers = [process for process in groups["llamacpp"] if process[1] not in LLAMACPP_TOOLS]
        router = any(not model_of_argv(server_argv(pid)) for pid, _, _ in servers)
        rows = [row for row in listed(http_json(PORTS["llamacpp"], "/models"), "data")
                if isinstance(row.get("status"), dict) and row["status"].get("value") in ("loaded", "loading", "sleeping")] if router else []
        for row in rows[:64]:
            reply = http_post(PORTS["llamacpp"], "/models/unload", {"model": row.get("id")})
            (freed if reply is not None else failed).append(f"llama.cpp {clean(row.get('id'))}")
        if servers and not router:
            manual.append("llama-server")
        if any(process[1] in LLAMACPP_TOOLS for process in groups["llamacpp"]):
            manual.append("llama.cpp tools")
    if groups.get("lmstudio"):
        lms = lms_command()
        if lms:
            try:
                ok = subprocess.run([lms, "unload", "--all"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=60).returncode == 0
            except (OSError, subprocess.SubprocessError):
                ok = False
            (freed if ok else failed).append("LM Studio models")
        else:
            manual.append("LM Studio")
    if groups.get("strata"):
        if _has_strata_server(groups["strata"]):
            strata_p = PORTS["strata"]
            if IS_MAC:
                listeners = listening_by_port.get(strata_p, set())
                owns_port = not listeners or "strata" in listeners
            else:
                owns_port = True
                if "llamacpp" in groups and strata_p == PORTS["llamacpp"]:
                    owns_port = _port_listened_by(strata_p, {pid for pid, _, _ in groups["strata"]})
            if owns_port:
                reply = http_post(strata_p, "/v1/unload", {})
                (freed if reply is not None else failed).append("Strata")
            else:
                manual.append("Strata")
        else:
            manual.append("Strata")
    for runtime in ("mlx", "vllm"):
        if groups.get(runtime):
            manual.append(NAMES[runtime])
    title = ("Model memory not fully freed" if failed else "Model memory freed" if freed
             else "Nothing could be unloaded" if manual else "Nothing to free")
    return {"title": title, "freed": freed, "failed": failed, "manual": manual}


def primary(runtime):
    model = next((model for model in runtime["models"] if model["state"] != "sleeping"), {})
    keys = ("context", "context_used", "context_memory", "output_used", "output_limit", "generating", "speed")
    return {"runtime": runtime["name"], "model": model.get("name", ""), **{key: model.get(key) for key in keys}}


def snapshot():
    if IS_MAC:
        return mac_snapshot()
    global _last_time
    now = time.monotonic()
    elapsed = (now - _last_time) if _last_time else None
    _last_time = now
    groups = process_table()
    if groups.get("vllm"):
        PORTS["vllm"] = vllm_port(groups["vllm"])
    else:
        PORTS["vllm"] = 8000
    if groups.get("strata"):
        PORTS["strata"] = strata_port(groups["strata"])
    else:
        PORTS["strata"] = 8080
    clients = clients_by_port(groups) if groups else {}
    for label in tool_clients(groups.get("llamacpp", [])):
        if label not in clients.setdefault("llamacpp", []):
            clients["llamacpp"].append(label)
    runtimes, seen = [], set()
    installed = installed_runtimes()
    for runtime in RUNTIMES:
        processes = groups.get(runtime, [])
        ticks = cpu = 0.0
        pss = vram = requested = 0
        for pid, _, _ in processes:
            seen.add(pid)
            current = proc_ticks(pid)
            if elapsed and pid in _last_ticks:
                ticks += max(0, current - _last_ticks[pid])
            _last_ticks[pid] = current
            pss += proc_pss(pid)
            resident, wanted = proc_vram(pid)
            vram += resident
            requested += wanted
        if elapsed:
            cpu = round(100.0 * ticks / TICKS / elapsed / CPUS, 1)
        try:
            if not processes:
                models = []
            elif runtime == "llamacpp":
                poll_llama = True
                if "strata" in groups and PORTS["llamacpp"] == PORTS["strata"] and _has_strata_server(groups["strata"]):
                    strata_owns = _port_listened_by(PORTS["strata"], {pid for pid, _, _ in groups["strata"]})
                    llama_owns = _port_listened_by(PORTS["llamacpp"], {pid for pid, _, _ in processes})
                    if strata_owns and not llama_owns:
                        poll_llama = False
                models = llamacpp_models(processes) if poll_llama else [
                    {"name": name, "state": "loaded", "context": None}
                    for pid, _, _ in processes if (name := model_of_argv(server_argv(pid)))
                ]
            elif runtime == "ollama":
                models = ollama_models()
            elif runtime == "vllm":
                models = vllm_models(processes)
            elif runtime == "strata":
                poll_strata = True
                if "llamacpp" in groups and PORTS["strata"] == PORTS["llamacpp"]:
                    poll_strata = _port_listened_by(PORTS["strata"], {pid for pid, _, _ in processes})
                models = strata_models(processes, poll_http=poll_strata)
            else:
                models = lmstudio_models(processes)
        except Exception:  # a reply of an unexpected shape: no model details this time
            models = []
        runtimes.append({"id": runtime, "name": NAMES[runtime], "running": bool(processes),
                         "installed": bool(processes) or installed.get(runtime, True),
                         "processes": len(processes), "cpu": cpu if elapsed else None,
                         "memory": pss, "vram": vram, "models": models,
                         # Asked for VRAM but evicted to system RAM: the GPU is overcommitted.
                         "spilled": max(0, requested - vram),
                         "clients": clients.get(runtime, [])})
    for pid in list(_last_ticks):
        if pid not in seen:
            del _last_ticks[pid]
    gpu = gpu_stats()
    other_apps = other_gpu_apps(seen)
    # "sleeping" (llama.cpp router idle-unload) keeps the model listed but frees the GPU.
    loaded = [runtime for runtime in runtimes
              if any(model["state"] in ("loaded", "loading") for model in runtime["models"]) or runtime["vram"] > 512 * 2**20]
    llm_vram = sum(runtime["vram"] for runtime in runtimes)
    if gpu and gpu.get("vram_used"):
        llm_vram = min(llm_vram, gpu["vram_used"])  # never claim more than the GPU reports
    return {
        "time": int(time.time()),
        "gpu": gpu,
        "system": system_stats(),
        "runtimes": runtimes,
        "active": bool(loaded),
        "llm_vram": llm_vram,
        "llm_spilled": sum(runtime["spilled"] for runtime in runtimes),
        # Everything else on the GPU: desktop compositor, shell, browser, driver.
        "other_vram": max(0, (gpu or {}).get("vram_used", 0) - llm_vram),
        "other_apps": other_apps,
        # Generating: a model is resident and the GPU is working.
        "busy": bool(loaded) and bool(gpu and (gpu.get("busy") or 0) >= 20),
        "primary": next((primary(runtime) for runtime in sorted(loaded, key=lambda r: -r["vram"])), None),
    }


def _finite_tree(value, depth=0):
    """A copy of a snapshot with NaN and infinities replaced by None."""
    if depth > 32:
        raise ValueError("snapshot nested too deeply")
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite_tree(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite_tree(item, depth + 1) for item in value]
    return value


def encode(data):
    """One JSON line the bar's JSON.parse accepts (never NaN or Infinity), or an
    error line when the snapshot cannot be written."""
    try:
        return json.dumps(_finite_tree(data), allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        return json.dumps({"error": f"snapshot not written: {type(exc).__name__}"})


def parent_gone():
    """True once the app that started us (LLM_MONITOR_PARENT) has ended."""
    parent = os.environ.get("LLM_MONITOR_PARENT", "")
    return parent.isdigit() and os.getppid() != int(parent)


def main():
    if "--free" in sys.argv:
        result = free_models()
        print(encode(result), flush=True)
        return 1 if result["failed"] else 0
    once = "--once" in sys.argv
    install_exit_handlers()
    try:
        snapshot()  # prime CPU counters
    except Exception:  # the next snapshots report the problem
        pass
    time.sleep(0.5 if once else min(INTERVAL, 1))
    while True:
        try:
            print(encode(snapshot()), flush=True)
        except BrokenPipeError:
            return 0
        except Exception as exc:  # keep streaming; the bar shows stale data otherwise
            print(encode({"error": str(exc)[:200]}), flush=True)
        if once or parent_gone():
            return 0
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())
