"""hwassist: a local, safe, tool-calling Q&A assistant for laptop hardware (Windows & Linux)."""
import os
from pathlib import Path

__version__ = "1.1.0"


def _load_dotenv() -> None:
    """Load key=value pairs from .env without overriding existing environment variables."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    env_file = Path(".env")
    if not env_file.is_file():
        return
    try:
        for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k:
                os.environ.setdefault(k, v)
    except OSError:
        pass


_load_dotenv()
