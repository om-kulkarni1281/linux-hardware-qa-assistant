# Internship Submission Guide: Demo Script & Technical Notes

**Repository:** https://github.com/om-kulkarni1281/linux-hardware-qa-assistant  
**Public Demo:** https://hardware-assistant.onrender.com

---

## 1. Concise Demonstration Script

1. **Problem & Introduction (30s)**  
   - Users often struggle to inspect CPU, RAM upgrade limits, NVMe vs SATA drives, GPU type, or low disk space using raw terminal commands (`lscpu`, `lsblk`, `dmidecode`).  
   - This assistant lets users ask plain-language hardware questions while guaranteeing every answer comes from **read-only, allow-listed system tools**—never LLM guesses or arbitrary shell commands.

2. **Live Hardware Detection vs Hosted Demo (45s)**  
   - On a local laptop (`python -m hwassist serve`), the **Source** card displays `LIVE HOST` and reads real OS hardware across 7 categories (System, CPU, Memory, Storage & partitions, GPU, Network, Battery).  
   - On the public Render URL (`https://hardware-assistant.onrender.com`), the app automatically runs in `HOSTED DEMO` mode using clearly labelled `Sample ThinkPad (recorded data)`, blocking `source=live` with `HTTP 403`.

3. **Core Hardware Questions & Gemini Function Calling (60s)**  
   - Ask: *"What CPU and GPU do I have?"* → Gemini invokes `get_cpu_info` and `get_gpu_info` via Function Calling and answers strictly from tool JSON.  
   - Ask: *"How much free space is on my C: drive?"* (Windows) or *"Is my SSD NVMe?"* → invokes `get_storage_info` and reports exact partition capacity and free space.  
   - Ask follow-up: *"Can I add more RAM?"* → invokes `get_memory_info`, checking populated vs free slots and firmware maximum capacity.

4. **Health Score & Root Cause Analysis (45s)**  
   - Show the **Hardware Health Score** (`0–100`, with positive/negative factors and unmeasured sensor notes) and **Root Cause Analysis** card.  
   - Ask: *"Why is my hardware health score low?"* or *"Why might my laptop be slow?"* → invokes `get_health_score` / `get_root_cause_analysis` to correlate bottlenecks (e.g., low disk space + high RAM usage).

5. **Offline Mode & Automatic Fallback (30s)**  
   - Switch **Response Mode** to **Offline Mode** and ask *"What CPU do I have?"* → answered deterministically with zero external network calls.  
   - Explain that if Gemini hits a timeout, rate limit, or invalid key in **AI Assistant (Automatic)** mode, the circuit breaker rolls back the turn and falls back to Offline Mode automatically.

6. **Security & Read-Only Architecture (30s)**  
   - Type `sudo rm -rf /` → immediately refused locally by `guard.py` before reaching any tool or LLM.  
   - Highlight `shell=False`, fixed command/file allow-lists in `executor.py`, and `.env` exclusion from Git and Docker.

---

## 2. Technical Explanation Notes

- **Why Function Calling is used:**  
  Instead of letting the LLM guess laptop specifications from its training data, Function Calling (`mode="ANY"` on hardware questions) forces the model to invoke deterministic backend tools (`get_cpu_info`, `get_memory_info`, etc.) and ground every number in structured tool JSON.

- **How hardware commands are executed safely:**  
  `hwassist/executor.py` uses fixed `ALLOWED_COMMANDS` (`CommandSpec`) and `ALLOWED_WIN_QUERIES` tables. Commands run with `shell=False`, `stdin=DEVNULL`, explicit timeouts, a 2 MB output cap, scrubbed environment (`SAFE_ENV`), and absolute binary paths from `TRUSTED_DIRS` (no `$PATH` lookup).

- **How command outputs are parsed:**  
  `hwassist/parsers.py` and `hwassist/windows_hw.py` convert raw text/JSON/CIM outputs into normalized dictionaries (`human_bytes`, disk `kind`, memory `upgrade` headroom, battery `health_percent`), returning explicit unavailable fields when sensors or utilities are absent.

- **How conversation context is maintained:**  
  `Agent` and backend classes (`GeminiBackend`, `OllamaBackend`, `OfflineBackend`) maintain bounded per-session history (`MAX_TURNS = 10`, stored in `SESSIONS` keyed by random `uuid4().hex` with 30-minute TTL and per-IP caps) plus a per-session tool cache so follow-ups reuse recent readings cleanly.

- **How Offline Mode works:**  
  `OfflineBackend` uses deterministic regex topic routing (`_TOPICS`, `_ALERT_Q`, `_HEALTH_Q`, `_RCA_Q`, `_UPGRADE_Q`, `_BENCH_Q`), follow-up memory (`_last`), and templated formatters to answer directly from the same allow-listed tool outputs without any external API.

- **How Windows and Linux implementations differ:**  
  Linux uses `LiveRunner` with `lscpu`, `free`, `lsblk`, `lspci`, `nvidia-smi`, optional scoped `sudo -n dmidecode -t memory`, `/proc`, and `/sys`. Windows uses `WindowsLiveRunner` with read-only `kernel32`/`ntdll`/`powrprof` `ctypes` APIs and a 15-second batched PowerShell CIM/WMI query (`_WIN_BATCH_SCRIPT`).

- **How arbitrary shell execution is prevented:**  
  Neither user input nor LLM arguments can construct a command string. `guard.py` blocks command-like prompts locally, `_validate()` in `tools.py` rejects unknown tools/arguments, and `executor.py` only runs parameterless allow-listed specs (the optional `device` filter in `storage_info` is applied in Python after `lsblk` runs).

- **How hosted sample data is isolated from actual hardware:**  
  When `RENDER=true` / `HWA_HOSTED=1`, `HWA_ALLOW_LIVE` defaults to `0` and `HWA_DEFAULT_SOURCE` defaults to `demo`. Requests to `/api/hardware?source=live`, `/api/live?source=live`, `/api/benchmark`, or `engine="local"` return `HTTP 403`, and the UI labels sample responses as `HOSTED DEMO` / `SAMPLE DATA`.
