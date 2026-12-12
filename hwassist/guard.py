"""Input guard shared by BOTH engines. Runs before any LLM call, so command-like text
is refused locally and never sent to a third party."""
from __future__ import annotations

import re

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_UNSAFE = re.compile(
    r"(^\s*(please\s+|can you\s+|could you\s+)?(delete|remove|rm|format|install|run|execute|sudo|kill|shutdown|reboot|wipe|mount|chmod|chown|flash|overclock|update|download|curl|wget|ssh|dd|mkfs|apt|dnf|pacman|pip)\b"
    r"|rm\s+-rf|&&|;\s*\w|\$\(|`|\|\s*\w|/etc/shadow|/etc/passwd|\bpassword\b)", re.I)

HELP = ("I can answer questions about this laptop's hardware: CPU, RAM (and upgrade options), storage (is it NVMe?), "
        "GPU, battery, Wi-Fi/Ethernet, and the machine/OS. Try: \"Can I add more RAM?\" or \"Is my SSD NVMe?\"")
REFUSAL = "I'm read-only: I can't run commands, change settings, install software or touch files. " + HELP


def clean_input(text: str, limit: int = 500) -> str:
    return _CTRL.sub(" ", text).strip()[:limit]


def is_unsafe(text: str) -> bool:
    return bool(_UNSAFE.search(text))
