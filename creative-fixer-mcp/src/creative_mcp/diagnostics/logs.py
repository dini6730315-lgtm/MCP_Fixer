"""Layer 1: logs, crash dumps, autosaves (read-only).

Output size is always bounded, and every answer says when something was left out
(`truncated: true`), so the model knows to narrow the request (e.g. use `grep`) instead of
assuming it saw everything.
"""
import time
from pathlib import Path

from ..config import get_app
from ..schemas import AppKey, Days, GrepText, LogLines
from ..util import cap_list, cap_text, expand_globs, human, tail

MAX_LOG_CHARS = 20_000
MAX_CRASHES = 20
MAX_AUTOSAVES = 15


def _newest(paths: list[Path]) -> list[Path]:
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)


def read_app_logs(app: AppKey, lines: LogLines = 80, grep: GrepText = "") -> dict:
    """Tail the newest log file of the app. Optional case-insensitive `grep` filter.
    Returns the file name, its last lines (`content`) and `truncated`: true if the log holds
    more than was returned."""
    files = _newest([p for p in expand_globs(get_app(app)["log_globs"]) if p.is_file()])
    if not files:
        return {"app": app, "found": False,
                "hint": "No logs matched. Check log_globs in config.json for your version."}
    lines = max(1, min(int(lines), 500))  # also enforced here for direct Python callers
    text, truncated = tail(files[0], lines=lines * 4 if grep else lines)
    if grep:
        text = "\n".join(l for l in text.splitlines() if grep.lower() in l.lower())
    text, cut = cap_text(text, MAX_LOG_CHARS)
    return {"app": app, "found": True, "file": str(files[0]),
            "other_logs": [str(f) for f in files[1:5]],
            "content": text, "truncated": truncated or cut}


def find_crash_reports(app: AppKey, days: Days = 14) -> dict:
    """Recent crash dumps for the app (newest first, at most 20; `truncated` says if more exist)."""
    days = max(1, min(int(days), 365))
    cutoff = time.time() - days * 86400
    items = [p for p in expand_globs(get_app(app)["crash_globs"])
             if p.is_file() and p.stat().st_mtime >= cutoff]
    shown, truncated = cap_list(_newest(items), MAX_CRASHES)
    return {"app": app, "total": len(items), "truncated": truncated, "crashes": [
        {"file": str(p), "size": human(p.stat().st_size),
         "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))}
        for p in shown]}


def list_autosaves(app: AppKey) -> dict:
    """Newest autosave/recovery project files (Premiere), at most 15. Cubase: see its project folder."""
    cfg = get_app(app)
    files = _newest([p for p in expand_globs(cfg["autosave_globs"]) if p.is_file()])
    shown, truncated = cap_list(files, MAX_AUTOSAVES)
    return {"app": app, "total": len(files), "truncated": truncated, "autosaves": [
        {"file": str(p), "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime)),
         "size": human(p.stat().st_size)} for p in shown],
        "note": "Cubase keeps .bak/auto-save files next to the project file." if not cfg["autosave_globs"] else ""}
