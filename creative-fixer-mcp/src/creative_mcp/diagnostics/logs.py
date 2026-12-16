"""Layer 1: logs, crash dumps, autosaves (read-only)."""
import time

from ..config import get_app
from ..util import expand_globs, human, tail


def _newest(paths):
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)


def read_app_logs(app: str, lines: int = 80, grep: str = "") -> dict:
    """Tail the newest log file of the app. Optional case-insensitive `grep` filter."""
    files = _newest([p for p in expand_globs(get_app(app)["log_globs"]) if p.is_file()])
    if not files:
        return {"app": app, "found": False,
                "hint": "No logs matched. Check log_globs in config.json for your version."}
    lines = max(1, min(int(lines), 500))
    text = tail(files[0], lines=lines * 4 if grep else lines)
    if grep:
        text = "\n".join(l for l in text.splitlines() if grep.lower() in l.lower())[-20000:]
    return {"app": app, "file": str(files[0]), "other_logs": [str(f) for f in files[1:5]],
            "content": text}


def find_crash_reports(app: str, days: int = 14) -> dict:
    """Recent crash dumps for the app."""
    cutoff = time.time() - days * 86400
    items = [p for p in expand_globs(get_app(app)["crash_globs"])
             if p.is_file() and p.stat().st_mtime >= cutoff]
    return {"app": app, "crashes": [
        {"file": str(p), "size": human(p.stat().st_size),
         "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))}
        for p in _newest(items)[:20]]}


def list_autosaves(app: str) -> dict:
    """Newest autosave/recovery project files (Premiere). Cubase: see its project folder."""
    cfg = get_app(app)
    files = _newest([p for p in expand_globs(cfg["autosave_globs"]) if p.is_file()])
    return {"app": app, "autosaves": [
        {"file": str(p), "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime)),
         "size": human(p.stat().st_size)} for p in files[:15]],
        "note": "Cubase keeps .bak/auto-save files next to the project file." if not cfg["autosave_globs"] else ""}
