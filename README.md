# Linux Hardware Q&A Assistant

Ask plain-language questions about **your own Linux laptop** ("Can I add more RAM, and how much?", "Is my SSD NVMe?", "and what about the GPU?") from a **web UI** or a **terminal chat**.

The LLM never guesses specs and never touches a shell. It can only call seven **read-only, allow-listed tools**; their output is parsed into structured JSON, and the answer is written strictly from that JSON. If data is missing, it says *"I can't determine that"* and why.

- **Gemini function calling** (free API key) with an automatic **offline fallback** when Gemini is unavailable, out of quota, or unwanted
- **Real detection**: `lscpu`, `lsblk`, `free`, `lspci`, `nvidia-smi`, `dmidecode`, `/proc`, `/sys`
- **Context-aware follow-ups** in both engines
- **Strict safety model**: fixed commands, no shell, no user-controlled arguments, scoped sudo for the single privileged call

```
Browser UI  ──/api/chat──►  FastAPI  ──►  Agent (per-session context, tool cache, audit trace)
Terminal CLI ───────────────────────────►    │
                                             ├─ GeminiBackend   (function calling, retries)  ─┐ on error
                                             └─ OfflineBackend  (router + templates, context) ◄┘ falls back
                                             ▼
                          tools.py: schema-validated args, fallbacks, sanitised JSON
                                             ▼
                          executor.py: ALLOW-LIST · shell=False · no $PATH · timeout · scrubbed env
                                             ▼
                          lscpu · lsblk · free · lspci · nvidia-smi · sudo -n dmidecode -t memory · /proc · /sys
```

## Quick start (Linux)

```bash
git clone <your-repo-url> && cd <repo>
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export GEMINI_API_KEY=your_key        # optional; free key: https://aistudio.google.com/apikey
python -m hwassist serve              # web UI on http://localhost:8000 (reads THIS laptop)
python -m hwassist                    # terminal chat
python -m hwassist --selftest         # checks every tool on this machine + a real Gemini round trip
```

For RAM slot and maximum-capacity data (needs root once, see *Permissions*): `sudo ./scripts/install_sudoers.sh`

Other modes: `python -m hwassist --demo` / `serve --demo` (recorded sample laptop), `--backend offline`, `--trace`, `--ask "question"`.

## Web UI

- **Hardware panel**: a real spec sheet built from the same tools the assistant uses (system, CPU, memory + slots, storage, GPU, network, battery), with Refresh.
- **Chat**: follow-ups work; every answer shows which engine produced it, how long it took, and an expandable list of the tool calls behind it (audit view).
- **Data source** selector: *This laptop (live)* · *Sample ThinkPad (recorded)* · *Sample ThinkPad, no sudo rule* (demonstrates the permission fallback).
- **Engine** selector: *Gemini with offline fallback* · *Offline only* (nothing leaves the machine).
- Loading state, input locking, friendly errors with **Try again**, new-chat, responsive layout (tabs on phones), light/dark mode, keyboard and screen-reader friendly. No external fonts, scripts or requests.

## API

| Method & path | Purpose |
|---|---|
| `GET /api/status` | version, sources, engines, whether a Gemini key is configured |
| `GET /api/hardware?source=live&fresh=true` | every tool's result (dashboard) |
| `GET /api/tools` | the allow-listed read-only tools |
| `POST /api/chat` `{message, session_id?, source?, engine?}` | answer + `engine`, `note`, `elapsed_ms`, `tools[]` trace |
| `POST /api/reset` `{session_id}` | forget a conversation |
| `GET /health` | liveness |

Interactive docs at `/api/docs`. Errors are always `{"error": "plain-language message"}`.

## Design decisions

### Safety: read-only, no arbitrary execution
- The model chooses a **tool name**, never a command. There is no `run_command` tool; an unknown name returns an error result and executes nothing.
- `executor.ALLOWED_COMMANDS` is a fixed table of six binaries with hard-coded flags. **No user- or model-controlled text ever reaches a command line**: even the `device` filter is applied in Python after `lsblk` runs, and is regex-validated first.
- `shell=False`; absolute binary paths from trusted directories only (**not** `$PATH`, so PATH hijacking can't substitute a binary); scrubbed environment; 5 s timeout; 2 MB output cap; stdin closed.
- File reads are allow-listed by full-match regex (`/proc/cpuinfo`, specific `/sys/class/dmi/id/*` fields, battery attributes…). `..` traversal, `/etc/shadow`, serial numbers are rejected.
- Hardware strings (model names etc.) are **untrusted data**: control characters stripped, length-capped, passed as structured results, and the system prompt tells the model to ignore instruction-like text in them. The UI inserts all text with `textContent`, never `innerHTML`.
- Dangerous requests ("rm -rf /", "run sudo …") are declined without running anything.
- The web server binds to **127.0.0.1** by default and warns if you expose live hardware to a network. A CSP, `nosniff`, per-IP rate limit and input length limits are applied.

### Permissions: the assistant never runs as root
`dmidecode` is the only command needing root. `scripts/install_sudoers.sh` writes `/etc/sudoers.d/hw-assistant` allowing exactly `dmidecode -t memory` without a password (syntax-checked with `visudo -cf`; undo with `sudo rm /etc/sudoers.d/hw-assistant`). The app calls `sudo -n`, which fails instead of prompting. **Without the rule the assistant still works**: it reports installed RAM and states clearly that slot/maximum data is unavailable and how to enable it.

### Accuracy: no hallucinated specs
- Answers come only from tool JSON; missing data is reported, not estimated.
- Tools return **pre-computed answers** (RAM upgrade headroom, largest standard stick, disk type), so the LLM does no arithmetic. Example: 64 GB board max − 16 GB installed = 48 GB over 1 free slot → up to a 32 GB stick.
- Caveats are data too: BIOS-reported maximums can be wrong; soldered RAM is detected from the form factor.
- Real-hardware edge cases handled: virtual disks aren't labelled "HDD" (the rotational flag lies in VMs), pseudo-devices under 128 MB are hidden, VMs are identified ("virtual CPUs"), `lsblk` boolean/string format differences, parser surprises become "can't determine" instead of crashes.

### Portability
Each tool has a fallback chain (e.g. `lscpu` → `/proc/cpuinfo`; `free` → `/proc/meminfo`) and missing binaries (`lspci`, `nvidia-smi`, `dmidecode`) produce an explicit "not installed" result with the install hint. Parsers are pure functions tested on recorded output.

### Context
Gemini receives the full history including tool results. The offline engine remembers the previous topic ("how much of it is free?"). Tool results are cached per session with per-tool TTLs (static hardware minutes; memory and battery 20 s), so follow-ups don't re-run commands.

### Privacy
With Gemini, only the question and the **tool results** (hardware JSON) are sent. No files, process lists, serials or MAC addresses are ever collected. Choose *Offline only* (or run with no key) to keep everything on the machine. A local Ollama backend only needs the 4-method `Backend` interface in `backends.py`.

### Reliability
Gemini calls retry with exponential back-off on 429/503. On persistent failure the half-finished turn is rolled back and the same question is answered by the offline engine, with a visible note. Sessions expire after 30 minutes; an expired session is reported to the user, not silently replaced.

## Testing

```bash
pip install -r requirements-dev.txt
python -m pytest -q          # 86 tests: parsers, tools, security, API, real-subprocess/sudo path, Gemini (mocked)
bash tests/e2e/run_e2e.sh    # 13 browser-level tests: real server + real index.html/app.js in jsdom
```
Layers: **unit** (parsers on recorded output, incl. garbage input) · **security** (injection, traversal, allow-lists, PATH hijack, env scrubbing) · **live runner** (stub binaries exercise the real `subprocess` + `sudo -n` code, timeouts, denied sudo) · **API** (validation, sessions, rate limit, fallback, 500 handling) · **Gemini backend** (retries, rollback, multi-turn history, forbidden tool calls) · **frontend E2E** (loading state, errors + retry, follow-ups, source switching, XSS, mobile tabs, live-hardware flow). CI runs both on every push (`.github/workflows/ci.yml`).

## Deployment

The hosted site cannot read a visitor's laptop, so the hosted default is the **recorded sample laptop**; the same code runs on your own machine against real hardware.

- **Render**: New → Blueprint → select the repo (`render.yaml`); add `GEMINI_API_KEY` (optional).
- **Docker**: `docker build -t hwassist . && docker run -p 8000:8000 -e GEMINI_API_KEY=... hwassist` (runs as a non-root user with the needed CLI tools installed).
- **Railway/Heroku-style**: `Procfile` included.
- **Local with real hardware**: `python -m hwassist serve` (or `pip install -e .` then `hwassist serve`).

## Project layout
```
hwassist/executor.py   allow-listed commands/files, scoped sudo, LiveRunner + FixtureRunner
hwassist/parsers.py    pure text → dict parsers          hwassist/tools.py   tool registry, validation, fallbacks
hwassist/backends.py   GeminiBackend + OfflineBackend    hwassist/agent.py   tool loop, cache, trace, fallback
hwassist/web.py        FastAPI API + static UI           hwassist/cli.py     terminal chat, serve, --selftest
hwassist/static/       index.html, styles.css, app.js    scripts/install_sudoers.sh
tests/                 pytest suite + tests/e2e (jsdom)  Dockerfile, render.yaml, Procfile, .github/workflows
```

## Limitations
- Linux only for live detection (macOS/Windows can use the sample data).
- Maximum RAM is what firmware reports; some vendors report it wrongly.
- GPU/network detection needs `pciutils`; without it the assistant says so.
- Read-only by design: it explains hardware, it does not change settings.
