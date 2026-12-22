# Maprisma LLM Monitor for macOS, COSMIC and KDE

**See at a glance when a local LLM is using your GPU, how much it holds, how full its context is, and who is using it.**

## macOS (Apple Silicon: M1 to M4)

A native SwiftUI menu bar app for Macs with Apple Silicon and unified memory, for **Ollama**, **llama.cpp**
(`llama-server`), **LM Studio**, **MLX LM** (`mlx_lm.server`), **vLLM** and **Strata**.

- **Menu bar:** a chip. It is dim while no model is loaded. While a model is loaded, the chip and a label
  like `12.4G 31%` show the unified memory held by the models and how full the model's context is. Both are
  coloured by fill: green below 50 %, yellow below 75 %, orange below 90 %, red from 90 %. Without context
  figures the colour comes from model memory against what the GPU may use. A red `!` (`12.4G! 31%`) means
  model memory spilled (see below). The label pulses while the GPU is generating.
- **Window (click the chip, about 400 × 660 pt):**
  - **Unified memory:** chip and GPU core count (e.g. *Apple M4 Pro · 20-core GPU*), model memory against total
    unified memory, a bar for models / desktop & apps / free, GPU utilization (device, renderer, tiler), how
    much memory the GPU may wire, memory pressure and swap.
  - **Spill warning:** shown when the loaded models need more than the GPU may use
    (`iogpu.wired_limit_mb`, by default about ⅔ of RAM up to 36 GB and ¾ above), or when macOS is under
    memory pressure or swapping out while a model is loaded.
  - **Context:** the primary model's context buffer, output buffer and tokens per second.
  - **Runtimes:** one card per running runtime with a badge, each model's name, its unified memory, context
    fill bar with token counts, tok/s and a pulsing dot while it generates, plus CPU, the API port and the
    programs connected to it.
  - **Free Model Memory:** unloads Ollama models (`keep_alive: 0`), llama.cpp router models
    (`/models/unload`), Strata models (`POST /v1/unload`) and LM Studio models (`lms unload --all`). It then shows, and sends as a
    notification, what it unloaded and which servers you must stop yourself (a single-model `llama-server`,
    `mlx_lm.server`, vLLM, or a bare Strata engine).
  - **Open btop** in Terminal when Homebrew's `btop` is installed, otherwise **Open Activity Monitor**.
  - **Language** (System or one of eight languages), **Launch at login**, **Quit** (⌘Q).

### Install on an M4 Mac

You need macOS 13 Ventura or later, and Xcode or the Command Line Tools (`xcode-select --install`), which
also provide Python 3. Homebrew's `python3` is used first when it is installed. The collector needs no
pip packages.

```sh
git clone <this repository> && cd macos-llm-monitor
./install-mac.sh
```

`install-mac.sh` runs `./build-mac.sh`, copies the app to `/Applications` (or `~/Applications`) and starts it.
The chip appears in the menu bar; the app has no Dock icon (`LSUIElement`). Turn on **Launch at login** in
its window to start it at every login.

To only build: `./build-mac.sh` creates `dist/Maprisma LLM Monitor.app`. It runs `swift build -c release`,
bundles `scripts/llm-monitor.py` and `translations/`, and signs the app ad hoc (`codesign -s -`).
`UNIVERSAL=1 ./build-mac.sh` builds for both arm64 and x86_64. The app is not notarized. To copy it to
another Mac, right-click it there and choose **Open** the first time.

During development, run `swift run` from the checkout. The app finds `./scripts/llm-monitor.py` and
`./translations` there.

### How the Mac data is read

`scripts/llm-monitor.py` runs as a child of the app (`python3 -I`, PATH
`/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`). It prints one JSON snapshot every two seconds, using only
the Python standard library. The app reads the lines asynchronously. On quit it stops the collector
(SIGTERM, then SIGKILL). If the app crashes, the collector sees that its parent is gone and exits too.

| What | Where it comes from on macOS |
| --- | --- |
| GPU utilization, chip, GPU memory | `ioreg -a -r -c IOAccelerator -d 1` (`PerformanceStatistics`), parsed with `plistlib` |
| Unified memory, pressure, swap | `sysctl hw.memsize kern.memorystatus_vm_pressure_level vm.swapusage iogpu.wired_limit_mb`, `vm_stat` |
| Runtime processes | `ps -axo pid=,ppid=,uid=,rss=,pcpu=,time=,comm=` + `ps -axww -o pid=,args=` (comm can contain spaces) |
| Per-process memory | physical footprint from `proc_pid_rusage` (Activity Monitor's *Memory*, includes Metal buffers) or RSS, whichever is larger |
| API ports and clients | `lsof -nP -iTCP -sTCP:LISTEN,ESTABLISHED -F pcnT`; a runtime started with `--port` is found automatically |
| Models, context, speed | the runtimes' local APIs: Ollama `/api/ps`, llama.cpp `/models`, `/slots`, `/metrics`, LM Studio `/api/v1/models`, vLLM `/v1/models` + `/metrics`, Strata `/v1/telemetry` (with `/slots` in solo mode and `/v1/models` + `/slots` fallback), MLX LM from its `--model` |

Memory is counted once per model. The Ollama runner and `/api/ps` report the same bytes, so the larger of
the two is used, and `ollama serve` and the menu bar app are not counted. For LM Studio, its Electron
helpers are not counted; its largest process holds the model. Only your own processes (and root's launchd
daemons) are read. Another account cannot choose the names this app shows.

On macOS the snapshot keeps the Linux schema: `gpu.vram_*` describe the unified memory pool. It adds
`platform: "darwin"`, `gpu.{unified, name, cores, renderer, tiler, gpu_memory, gpu_limit}`,
`memory_pressure`, `spill.{bytes, reason}` and `runtimes[].port`. `llm-monitor.py --free` is the action
behind **Free Model Memory**.

### Tests on the Mac

```sh
python3 -m unittest discover -s tests -v   # collector, incl. tests/test_macos_llm.py (mocked ioreg, vm_stat, sysctl, ps, lsof)
swift test                                 # MonitorCore: thresholds, formats, snapshot parsing, catalogs
```

`.github/workflows/macos-ci.yml` runs both on `macos-latest`. It also builds the app, checks the bundle
(Info.plist, resources, signature) and starts the app to check that its collector ends with it.

The rest of this file is about the Linux ports.

## COSMIC and KDE Plasma (Linux)

A native COSMIC panel applet (Rust/libcosmic) for people who run local models with **llama.cpp**, **Ollama**,
**LM Studio**, **vLLM** or **Strata**. It is one of the [Maprisma](https://github.com/maprisma) apps and the COSMIC port of
the Omarchy bar widget [LLM Monitor](https://github.com/uBruckhaus/omarchy-llm-usage), which stays as it is. It
uses the same collector. English only.

- **Panel icon:** a chip. It is dim while no model is loaded. While a model is resident, it shows the GPU memory
  held by local models and how full the model's context is, with a thin fill line underneath, coloured from
  green to red as the context fills. It pulses while the GPU is generating.
- **Details (left click):**
  - **GPU memory:** the share held by LLM models, by the desktop and apps, and what is free.
  - **Context buffer:** the tokens in the context window and the share of the KV cache they fill.
  - **Output buffer:** the tokens of the reply being generated, against its limit.
  - **GPU activity:** load, temperature and power, plus the generation speed in tokens per second.
  - **System:** CPU and RAM.
  - **Runtimes:** llama.cpp, Ollama, LM Studio, vLLM and Strata, each with its state, model, context fill, VRAM, CPU, RAM
    and the programs connected to it.
  - **Free GPU memory** and **Open btop**.
- **Right click:** opens btop.

The data comes from `scripts/llm-monitor.py`, which streams one JSON snapshot every two seconds. It only reads
`/proc`, sysfs and the runtimes' local APIs. It never starts or stops a runtime on its own. Only **Free GPU
memory** (`scripts/free-gpu.sh`) does, when you click it: it stops the runtimes' systemd services, while LM
Studio keeps running and unloads its models.

## F12: a screenshot with a note

While the popup (or the KDE window) is open, **F12** (without Ctrl, Shift, Alt or Super) saves a picture of it,
for telling what is wrong with it:

- **Only on F12.** Nothing is captured at any other time, and only this app's own popup or window: libcosmic draws
  it once more into memory (iced's `window::screenshot`) and the app encodes that as PNG. No screen capture tool
  or portal runs, nothing else on the screen is in it, and nothing is uploaded or sent anywhere.
- **Where:** `~/Pictures/Maprisma LLM Monitor/maprisma-llm-monitor-<date>-<time>.png` (the pictures folder from
  `~/.config/user-dirs.dirs` when it is set there; that file is only read when it is a small regular file). The
  popup then names the file and asks **What is wrong? (optional)**; **Enter** or **Done** saves the text next to
  the picture as a `.txt` with the same name (at most 4000 characters; no text, no file), **Esc** skips it, and
  closing the popup keeps what was typed.
- **Private files:** the folder is made `0700` when missing and only used when it is a real folder (not a link) of
  yours that no one else can write to; pictures and notes are new `0600` files created inside that folder,
  never written through a link or over an existing file or note (`-2`, `-3` … are added instead), and a file that
  cannot be written completely is removed again.
- **Off:** switch **F12 saves a screenshot** off in the popup (stored as `"screenshot_key": false` in
  `config.json`, see below).

The KDE tray icon's menu is drawn by Plasma and has no F12.

## Corners

**Corners** in the popup or window: *Like the desktop (… px)* (the default: the COSMIC theme's corner radius, 16,
8 or 2 px by COSMIC Settings › Appearance; on KDE the theme libcosmic loads there, normally 16 px), *Slightly
rounded (6 px)*, *Rounded (12 px)* or *Square*. Cards and the popup's frame take the full radius, buttons, menu
rows and fields at most 8 px, small parts (meter tracks, fills, legend swatches) at most 4 px; the runtime dots and
the status pill stay round, or square in *Square*. The panel icon and the KDE window's own frame keep the
desktop's corners. Stored as `"corners"` in `config.json`; *Like the desktop* removes it again.

## Install

Needs `python3` (standard library only), Rust (cargo), and COSMIC or KDE Plasma. btop is optional.

```sh
./install.sh
```

Then add **Maprisma LLM Monitor** in COSMIC Settings › Desktop › Panel › Applets.

## Tests

```sh
env -u DISPLAY -u WAYLAND_DISPLAY python3 -m unittest discover -s tests
```

MIT license.

## KDE Plasma

On KDE Plasma 6.8 (Wayland), run `./install.sh`, then open **Maprisma LLM Monitor**
from the application launcher. `maprisma-llm-monitor --window` opens the same details
and actions as the COSMIC popup in a resizable window. Only one window runs per session.
The window uses the installed application's icon and title.

The installer also installs `maprisma-llm-monitor-tray` and a KDE-only autostart entry
(`~/.config/autostart/io.github.ubruckhaus.CosmicMaprismaLlmMonitor.Tray.desktop`,
or under `$XDG_CONFIG_HOME`). Start the tray manually for the current session, or log
out and back in. Left click toggles the window; the menu offers **Open Maprisma LLM
Monitor** and **Quit tray**. Quitting the tray leaves an open window running. The tray
reconnects when Plasma's StatusNotifierWatcher restarts and allows only one tray per
session. Its tooltip shows the panel's memory/context text, or “No local model loaded”.
It runs the same lightweight streaming collector, without polling extra services.
The COSMIC panel applet and shared scripts remain unchanged.

Rust checks: `cargo test` and `cargo build --release --offline`.

Interface language follows the first non-empty `LC_ALL`, `LC_MESSAGES`, or
`LANG` value, falling back to English for unknown languages. Choose **Language**
in the applet popup, window, or tray menu to select System or one of the eight
built-in languages. Changes apply immediately (other running interfaces refresh
with their next collector update). The setting is saved in
`$XDG_CONFIG_HOME/maprisma-llm-monitor/config.json`, or
`~/.config/maprisma-llm-monitor/config.json` by default. The same file holds the F12 and Corners settings;
files without them stay valid.

The English-key catalogs in `translations/` were imported from the read-only
Omarchy `I18n.js`; port-specific strings live in `translations/extra/`.
After editing catalogs, run `tools/gen-translations` to refresh the Rust assets
compiled into both binaries. No translations are downloaded. Check coverage
with `python3 -m unittest discover -s tests -p test_translations.py` and locale
fallback with `cargo test --offline`.
