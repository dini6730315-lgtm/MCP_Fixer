import glob
import os
import subprocess
from pathlib import Path

from . import config


def run_ps(script: str, timeout: float | None = None) -> dict:
    """Run a PowerShell snippet. NEVER interpolate untrusted text into `script`.
    `timeout` defaults to config.POWERSHELL_TIMEOUT; on timeout PowerShell is killed."""
    timeout = timeout or config.POWERSHELL_TIMEOUT
    # PowerShell writes in the system code page (e.g. cp1255 on Hebrew Windows), which cannot hold
    # every character found in event logs and device names. Make it write UTF-8, read it as UTF-8,
    # and never let one odd byte crash the tool (errors="replace").
    utf8 = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", utf8 + script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        return {"returncode": r.returncode, "stdout": r.stdout.strip(), "stderr": r.stderr.strip()}
    except FileNotFoundError:
        return {"returncode": -1, "stdout": "", "stderr": "PowerShell not found (Windows only)"}
    except subprocess.TimeoutExpired:  # subprocess.run already killed PowerShell
        return {"returncode": -2, "stdout": "",
                "stderr": f"timeout: PowerShell did not finish within {timeout:g} seconds and was stopped"}


def expand_globs(patterns: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in patterns:
        out.extend(Path(x) for x in glob.glob(os.path.expandvars(p)))
    return out


def tail(path: Path, lines: int = 100, max_bytes: int = 256_000) -> tuple[str, bool]:
    """The last `lines` lines of a text file (reads at most the last `max_bytes`).
    Returns (text, truncated): truncated=True means the file holds more than was returned."""
    size = path.stat().st_size
    with open(path, "rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
        data = f.read().decode("utf-8", errors="replace")
    all_lines = data.splitlines()
    return "\n".join(all_lines[-lines:]), size > max_bytes or len(all_lines) > lines


def cap_text(text: str, max_chars: int) -> tuple[str, bool]:
    """Keep the END of `text` (the newest log lines), at most `max_chars`. Returns (text, truncated)."""
    if len(text) <= max_chars:
        return text, False
    return text[-max_chars:], True


def cap_list(items: list, max_items: int) -> tuple[list, bool]:
    """The first `max_items` items. Returns (items, truncated)."""
    return items[:max_items], len(items) > max_items


def dir_size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"
