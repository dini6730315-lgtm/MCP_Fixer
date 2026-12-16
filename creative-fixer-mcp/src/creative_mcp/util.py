import glob
import os
import subprocess
from pathlib import Path


def run_ps(script: str, timeout: int = 30) -> dict:
    """Run a PowerShell snippet. NEVER interpolate untrusted text into `script`."""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=timeout,
        )
        return {"returncode": r.returncode, "stdout": r.stdout.strip(), "stderr": r.stderr.strip()}
    except FileNotFoundError:
        return {"returncode": -1, "stdout": "", "stderr": "PowerShell not found (Windows only)"}
    except subprocess.TimeoutExpired:
        return {"returncode": -2, "stdout": "", "stderr": "timeout"}


def expand_globs(patterns: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in patterns:
        out.extend(Path(x) for x in glob.glob(os.path.expandvars(p)))
    return out


def tail(path: Path, lines: int = 100, max_bytes: int = 256_000) -> str:
    size = path.stat().st_size
    with open(path, "rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
        data = f.read().decode("utf-8", errors="replace")
    return "\n".join(data.splitlines()[-lines:])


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
