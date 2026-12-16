"""Layer 1: process-level diagnostics (read-only)."""
import csv
import fnmatch
import io
import subprocess

from .. import config
from ..config import get_app
from ..schemas import AppKey
from ..util import human


def name_matches(name: str, patterns: list[str]) -> bool:
    """Case-insensitive match of a process name against glob patterns like 'cubase*.exe'."""
    name = (name or "").lower()
    return any(fnmatch.fnmatch(name, pat.lower()) for pat in patterns)


def _matching_patterns(patterns: list[str]):
    import psutil
    for p in psutil.process_iter(["pid", "name", "memory_info", "create_time"]):
        if name_matches(p.info["name"], patterns):
            yield p


def _matching(app: str):
    yield from _matching_patterns(get_app(app)["process_names"])


def is_running(app: str) -> bool:
    return any(True for _ in _matching(app))


def list_app_processes(app: AppKey) -> dict:
    """List running processes of a registered app (key from list_apps) with memory use."""
    procs = []
    for p in _matching(app):
        mem = p.info["memory_info"].rss if p.info["memory_info"] else 0
        procs.append({"pid": p.info["pid"], "name": p.info["name"], "memory": human(mem)})
    return {"app": app, "running": bool(procs), "processes": procs}


def find_unresponsive() -> dict:
    """Find windows Windows reports as 'Not Responding' (frozen apps)."""
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "STATUS eq NOT RESPONDING", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=config.POWERSHELL_TIMEOUT)
    except FileNotFoundError:
        return {"error": "tasklist not available (Windows only)"}
    except subprocess.TimeoutExpired:
        return {"error": f"timeout: tasklist did not finish within {config.POWERSHELL_TIMEOUT:g} seconds"}
    rows = [row for row in csv.reader(io.StringIO(r.stdout)) if len(row) >= 2]
    frozen = [{"name": row[0], "pid": int(row[1])} for row in rows if row[1].isdigit()]
    return {"unresponsive": frozen, "count": len(frozen)}
