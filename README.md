# Linux Hardware Q&A Assistant

Ask plain-language questions about **your own laptop (Linux or Windows)** ("Can I add more RAM, and how much?", "How much free space is on my C: drive?", "and what about the GPU?") from a **web UI** or a **terminal chat**.

The LLM never guesses specs and never touches a shell. It can only call **read-only, allow-listed tools** (7 core hardware categories plus Health Score, Root Cause Analysis, Benchmark Results, and Upgrade Advisor); their output is parsed into structured JSON and the answer is written strictly from that JSON. When data is missing it says *"I can't determine that"* and why.

- **Gemini function calling** (free API key), with **forced tool use** on hardware questions, retries, a circuit breaker and an automatic **offline fallback**
- **Real detection** on **Linux** (`lscpu`, `lsblk`, `free`, `lspci`, `nvidia-smi`, `dmidecode`, `/proc`, `/sys`) and **Windows** (allow-listed WMI/CIM queries + `kernel32` memory/power APIs)
- **Context-aware follow-ups** in both engines
- **Strict safety model**: fixed commands, no shell, no user-controlled arguments, scoped sudo for the single privileged call, input filter before any LLM call

<p align="center"><img src="docs/screenshots/ui-desktop-light.png" alt="Hardware Assistant: hero, hardware source card and conversation" width="860"></p>
<p align="center"><sub>Screenshots use the recorded sample laptop. On your own machine the same UI shows your real readings.</sub></p>

```
Browser UI ──HTTP/JSON──► FastAPI Backend (web.py) ──► Agent (guard.py · session context · cache · trace)
Terminal CLI ────────────────────────────────────────►  │
                                                        ├─► AI Provider Layer:
                                                        │     • GeminiBackend  (function calling · retries · circuit breaker)
                                                        │     • OllamaBackend  (local /api/chat · native tools + JSON adapter)
                                                        │     • OfflineBackend (deterministic router · templates · follow-ups)
                                                        ▼
                                      Hardware Detection & Analysis Layer (tools.py · insights.py · benchmark.py)
                                                        ▼
                                      Platform-Specific Executors (executor.py: ALLOW-LIST · shell=False · timeout · cap)
                                       ├── Linux:   lscpu · lsblk · free · lspci · nvidia-smi · sudo -n dmidecode · /proc · /sys
                                       └── Windows: Win32 CIM/WMI · kernel32 / ntdll / powrprof · nvidia-smi (when present)
                                                        ▼
                                      Hardware Data Parsers (parsers.py · windows_hw.py) ──► Normalized JSON Responses
```

For the internship presentation walkthrough and Q&A notes, see [docs/SUBMISSION_GUIDE.md](docs/SUBMISSION_GUIDE.md).

## Quick start (Linux)

```bash
git clone <your-repo-url> && cd <repo>
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export GEMINI_API_KEY=your_key          # optional. Free key: https://aistudio.google.com/apikey
python -m hwassist --selftest           # checks every tool on this machine AND a real Gemini round trip
python -m hwassist serve                # web UI at http://localhost:8000 (reads THIS laptop)
python -m hwassist                      # terminal chat
```

For RAM slot and maximum-capacity data (needs root once, see *Permissions*): `sudo ./scripts/install_sudoers.sh`
Install as a command: `pipx install .` then `hwassist serve`.

## Quick start (Windows)

```powershell
git clone <your-repo-url> ; cd <repo>
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

$env:GEMINI_API_KEY="your_key"          # or put GEMINI_API_KEY=... in .env
python -m hwassist --selftest           # checks every Windows tool AND a real Gemini round trip
python -m hwassist serve                # web UI at http://localhost:8000 (reads THIS laptop)
python -m hwassist                      # terminal chat
```

Other options: `--demo` (recorded sample laptop), `--backend offline`, `--trace` (show tool calls), `--ask "question"`, `serve --host/--port/--demo`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | unset | enables Gemini; without it the offline engine answers |
| `HWA_MODEL` | `gemini-2.5-flash` | any Gemini model with function calling |
| `HWA_OLLAMA_URL` | `http://127.0.0.1:11434` | local Ollama server URL for `Local LLM (Ollama)` mode |
| `HWA_OLLAMA_MODEL` | `llama3.2` | locally installed Ollama model name (3B–8B recommended) |
| `HWA_DEFAULT_SOURCE` | `live` (`demo` when hosted) | `live`, `demo` or `demo_noroot` |
| `HWA_HOSTED` | `0` | `1` = public-deployment defaults |
| `HWA_ALLOW_LIVE` | `1` (`0` when hosted) | allow reading the server's own hardware |
| `HWA_RATE_PER_MIN`, `HWA_HW_RATE_PER_MIN` | 40, 30 | per-client limits (chat, hardware panel) |

## Web UI

<p align="center"><img src="docs/screenshots/ui-desktop-dark.png" alt="Dark theme" width="49%"> <img src="docs/screenshots/ui-mobile.png" alt="Phone layout" width="22%"></p>

Design: a warm editorial look (paper background, navy ink, orange accents) with a **Source** card showing the active hardware readings and a dark **Conversation** card. Fonts (Instrument Sans / Instrument Serif, SIL OFL) are self-hosted, so the page makes no external requests.

- **Source card**: shows the environment badge (`LIVE HOST`, `DOCKER VM`, `WSL`, `SAMPLE DATA`, or `HOSTED DEMO`), detected OS and machine model, **Copy Specs** action, **Hardware Health Score** (0–100), **Live Monitoring** (Start/Stop bounded polling), **Smart Insights**, **Root Cause Analysis**, **Upgrade Recommendations**, **Benchmark** (Start Benchmark), and spec-sheet cards for system, CPU (with live usage chart), memory, storage, graphics, network, and battery. Each card has an **Ask** button that sends a matching question.
- **Chat**: follow-ups work; each answer includes a bottom-right copy icon button. Enter sends, Shift+Enter adds a line, ↑ recalls earlier questions, `/` focuses the box.
- **Data source** (top right, with a **Read hardware** button that refreshes on demand and smooth-scrolls to the conversation): *This laptop (live)* · *Sample ThinkPad (recorded data)*.
- **Response Mode**: *AI Assistant (Automatic)* (Gemini function calling with automatic offline fallback) · *Local LLM (Ollama)* (runs on your local Ollama runtime; nothing sent externally) · *Offline Mode* (deterministic rule-based answers using local hardware data).
- Loading skeletons, input locking while busy, friendly errors with **Try again**, offline-browser banner, light / dark theme toggle (remembered), responsive layout (tabs on phones), keyboard and screen-reader friendly, no external fonts, scripts or requests.

## API

| Method & path | Purpose |
|---|---|
| `GET /api/status` | version, environment mode, sources (with availability reason), engines, privacy statement |
| `GET /api/hardware?source=&fresh=` | every tool's result plus `insights`, `health_score`, `root_cause`, `upgrades`, and latest `benchmark` |
| `GET /api/cpu?source=` | lightweight live CPU metrics and recent usage history for the dashboard chart |
| `GET /api/live?source=` | live CPU, RAM, storage, GPU, and battery metrics + RAM trend for Live Monitoring |
| `GET /api/alerts?source=` | smart hardware alerts, `health_score`, `root_cause`, and `upgrades` |
| `POST /api/benchmark?source=live` | run bounded CPU, memory, and isolated temp-file storage benchmarks (live host only) |
| `GET /api/tools` | the allow-listed read-only tools |
| `POST /api/chat` `{message, session_id?, source?, engine?}` | answer, `engine`, `note`, `elapsed_ms`, `tools[]` trace |
| `POST /api/reset` `{session_id}` | forget a conversation |
| `GET /health` | liveness |

Interactive docs at `/api/docs`. Errors are always `{"error": "plain-language message"}`.

## How it stays safe

- **No arbitrary execution.** The model picks a *tool name*, never a command. `executor.ALLOWED_COMMANDS` is a fixed table of six binaries with hard-coded flags; **no user- or model-controlled text ever reaches a command line** (even the `device` filter is applied in Python after `lsblk` runs, after regex validation). `shell=False`, absolute paths from trusted directories only (never `$PATH`), scrubbed environment, 5 s timeout, 2 MB output cap (oversized output is an error, never silently truncated).
- **File reads are allow-listed** by full-match regex (`/proc/cpuinfo`, specific `/sys/class/dmi/id/*`, battery, DRM ids…). Traversal, `/etc/shadow`, serial numbers are rejected.
- **Input filter before any LLM call**: command-like requests ("rm -rf /", "run sudo…", backticks, pipes) are refused locally, so they are never sent to a third party. Control characters are stripped and length is capped at 500.
- **Untrusted hardware strings**: sanitised, passed as structured data, and the system prompt tells the model to ignore instruction-like text in them. The UI uses `textContent`, never `innerHTML`.
- **Server**: binds to `127.0.0.1` by default; CSP, `nosniff`, per-client rate limits, per-client session caps (one client can't evict others), 30-minute session expiry (announced to the user), JSON-only errors with no stack traces. On public deployments `live` access is disabled so the host's own hardware is never presented as yours.

### Permissions: the assistant never runs as root
`dmidecode` is the only command needing root. `scripts/install_sudoers.sh` writes `/etc/sudoers.d/hw-assistant` allowing exactly `dmidecode -t memory` without a password. It picks the same binary path the app uses (`/usr/sbin` on Debian/Ubuntu/Fedora, `/usr/bin` on Arch), syntax-checks with `visudo`, and `--uninstall` removes it. The app calls `sudo -n`, which fails instead of prompting. **Without the rule everything still works**: it reports installed RAM and says clearly that slots and the board maximum are unavailable, and how to enable them.

## How it stays accurate

- Answers come only from tool JSON; missing data is reported, not estimated.
- **Gemini is forced to call a tool** (`mode=ANY`) on the first request of any question that is clearly about hardware, so it cannot answer from memory.
- Tools return **precomputed answers** (RAM headroom, largest standard stick, disk type, usage %), so the model does no arithmetic. Example: 64 GB board max − 16 GB installed = 48 GB across 1 free slot → up to a 32 GB stick. Caveats travel with the data (BIOS maximums can be wrong; soldered/LPDDR RAM is detected).
- Real-world quirks handled: virtual disks aren't called "HDD" (the rotational flag lies in VMs), pseudo-devices under 128 MB are hidden, VMs are identified, legacy `free` without an "available" column falls back to `/proc/meminfo`, ARM `lscpu` without sockets, `lsblk` on older util-linux, parser surprises become "can't determine" rather than crashes.

## Gemini reliability

Requests have a 20 s timeout; quota and transient errors retry with jittered back-off; errors are classified by status code. A **circuit breaker** skips Gemini after a failed turn (60 s for quota, 30 s for outages, permanently for a rejected key) so users are not made to wait again; the question is answered by the offline engine with a visible note. A half-finished turn is rolled back so the session stays valid, history is bounded to the last 10 turns, thinking parts are never shown, and a whole question has a 45 s deadline and a cap on tool calls.

## Compatibility

| Area | Linux sources, in fallback order | Windows sources (read-only) |
|---|---|---|
| CPU | `lscpu` → `/proc/cpuinfo`; max clock & temps from `/sys/class/hwmon` / `cpufreq` | `Win32_Processor` CIM, `GetSystemTimes`, `NtQuerySystemInformation`, `CallNtPowerInformation` |
| Memory | `free -b` → `/proc/meminfo`; slots and max via `sudo -n dmidecode -t memory` | `GlobalMemoryStatusEx`, `K32GetPerformanceInfo`, `Win32_PhysicalMemory`, `Win32_PhysicalMemoryArray` |
| Storage | `lsblk -J` (full columns) → `lsblk -J` (basic columns) | `Get-PhysicalDisk`, `Get-Partition`, `Get-Volume`, `GetDiskFreeSpaceExW` |
| GPU | `lspci -mm` (+ `nvidia-smi`) → `/sys/class/drm` vendor/device ids | `Win32_VideoController` CIM (+ `nvidia-smi` for NVIDIA metrics when installed) |
| Network | `lspci -mm` → interface names from `/sys/class/net` (no MAC addresses) | `Win32_NetworkAdapter` / `Win32_NetworkAdapterConfiguration` |
| System | `/sys/class/dmi/id`, `/etc/os-release` → `/usr/lib/os-release` | `Win32_ComputerSystem`, `Win32_BIOS`, `Win32_OperatingSystem` |
| Battery | `/sys/class/power_supply/BAT*` (energy or charge units, health, cycles) | `Win32_Battery`, `root\WMI` (`BatteryStatus`, `BatteryFullChargedCapacity`, `BatteryStaticData`, `BatteryCycleCount`) |

Missing utilities or unsupported hardware sensors produce an explicit unavailable/not-installed field rather than estimated values. Parsers are pure functions validated against recorded outputs, including ARM, AMD, LPDDR/soldered RAM, VMs, legacy `free`, unusual `dmidecode` output, Windows CIM/WMI payloads, and cross-distro OS release metadata (tested with mocked fixtures for Ubuntu, Debian, Fedora, Arch Linux, and Linux Mint, plus live Debian `python:3.12-slim` Docker).

## Testing

```bash
pip install -r requirements-dev.txt
python -m pytest -q                                       # Linux: 210 passed, 3 skipped (in python:3.12-slim Docker)
python -m pytest -q --ignore=tests/test_live_runner.py    # Windows: 202 passed
bash tests/e2e/run_e2e.sh                                 # 26 jsdom tests + 15 tests in real headless Chrome, against the real server
python -m hwassist --selftest                             # real tools on this machine + real Gemini round trip (needs GEMINI_API_KEY)
```

- **Unit / edge cases**: parsers (incl. garbage), firmware variants, minimal installs, argument abuse, guard false positives and negatives, caching, concurrency
- **Security**: injection, traversal, allow-lists, PATH hijack, environment scrubbing
- **Live runner**: stub binaries exercise the real `subprocess` and `sudo -n` code, timeouts, denied sudo, oversized output
- **Gemini, mocked**: retries, classification, circuit breaker, rollback, history trimming, forced tool use, duplicate/parallel calls
- **Gemini wire format**: the real `google-genai` SDK talks real HTTP to a local fake Gemini server; asserts the exact request (tools, system prompt, `toolConfig`, `functionResponse`) and handles 429/503/403, timeouts and garbage responses
- **API**: validation, sessions, limits, fallbacks, public-host policy
- **Frontend E2E (jsdom)**: loading, errors and retry, follow-ups, history, theme, meters, copy, offline banner, XSS, mobile tabs, the live-hardware flow
- **Real browser (Chrome)**: no console errors or CSP violations, self-hosted fonts applied, meters at their true width, no horizontal spill at 1440/1024/768/390/320 px, keyboard shortcuts, theme, phone tabs, contrast ratio, live flow. Needs Chrome/Chromium (`CHROME_PATH`, auto-detected, or a bundled one is fetched via npm); skipped with a message if none is found

## Deployment

The hosted site cannot read a visitor's laptop, so hosted defaults to the **recorded sample laptop** and refuses `live` access. The same code reads real hardware when run on your own machine.

- **Render (Public Demo)**: Live at `https://hardware-assistant.onrender.com` (`render.yaml`). Uses `HWA_HOSTED=1`, `HWA_DEFAULT_SOURCE=demo`, and `HWA_ALLOW_LIVE=0` so public visitors interact with clearly labelled **HOSTED DEMO** / **SAMPLE DATA** (never exposing the server's own host). Interactive Swagger API docs are served at `/api/docs`. Free instances sleep when idle, so the first request after a pause takes a few seconds.
- **Docker**:
  - Hosted/public demo mode (safe defaults): `docker build -t hwassist . && docker run -p 8000:8000 --env-file .env hwassist` (`HWA_HOSTED=1`, `HWA_ALLOW_LIVE=0`).
  - Local container mode: `docker compose up --build` (sets `HWA_HOSTED=0`, `HWA_ALLOW_LIVE=1`, `HWA_DEFAULT_SOURCE=live`). Note: on **Windows with Docker Desktop**, containers run inside a WSL2 Linux VM, so `live` sees virtualized VM hardware (Virtual Disk, Basic Render Driver, VM-capped RAM, no physical Wi-Fi/DMI) rather than bare-metal laptop hardware. For full real hardware detection, run `python -m hwassist serve` natively on Linux or Windows.
- **Railway / Heroku-style**: `Procfile` included.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "can't see slot or maximum-capacity details" | `sudo ./scripts/install_sudoers.sh` and make sure `dmidecode` is installed |
| GPU/network show only ids or interface names | install `pciutils` (`lspci`) |
| Notes say "Gemini unavailable (…rejected the API key)" | check `GEMINI_API_KEY`; run `--selftest` |
| "rate limit or quota reached" | free-tier limits; answers continue offline and Gemini resumes after ~60 s |
| Port in use | `python -m hwassist serve --port 8080` |

## Project layout
```
hwassist/executor.py  allow-list, scoped sudo, LiveRunner/FixtureRunner   hwassist/guard.py       input filter
hwassist/parsers.py   pure text → dict parsers                            hwassist/windows_hw.py  Windows CIM/API detection
hwassist/tools.py     tools, validation, fallbacks                        hwassist/insights.py    smart alerts & recommendations
hwassist/backends.py  Gemini + offline engines                            hwassist/agent.py       loop, cache, trace, fallback
hwassist/web.py       API + static UI                                     hwassist/cli.py         chat, serve, --selftest
hwassist/static/      index.html, styles.css, app.js, logo.jpg, fonts     scripts/install_sudoers.sh
tests/                pytest + tests/e2e (jsdom)                          Dockerfile, docker-compose.yml, render.yaml, Procfile
```

## Local LLM (Ollama) & Privacy

- **Prerequisites**: Install [Ollama](https://ollama.com), start the local Ollama service (`http://127.0.0.1:11434`), and pull a tool-capable model such as `ollama pull llama3.2` or `ollama pull qwen2.5:3b` (typically requires 4–8 GB+ free RAM).
- **Tool Calling & Limitations**: `OllamaBackend` uses native `/api/chat` tool calling for compatible models and falls back to a controlled JSON structured-response adapter when a local model does not support native tools; every requested tool is still validated against the read-only allow-list (`TOOL_MAP`). Smaller local models may be less consistent at multi-tool follow-ups than Gemini.
- **Privacy Comparison**:
  - **AI Assistant (Automatic / Gemini)**: Sends your question and relevant tool outputs to Google's Gemini API (falls back to Offline Mode on failure).
  - **Local LLM (Ollama)**: Keeps your question and hardware readings on your local machine (`HWA_OLLAMA_URL`, default `127.0.0.1:11434`); disabled on hosted public demos.
  - **Offline Mode**: Deterministic rule-based answers; zero LLM calls and zero external network traffic.

## Limitations
- Maximum RAM is what firmware reports; some vendors report it wrongly.
- Read-only by design: it explains hardware, it does not change settings.
- Parsers are validated against recorded outputs; behaviour on every distro and laptop model has not been tested on physical hardware.
