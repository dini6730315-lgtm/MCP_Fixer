"""Layer 1: one-shot diagnosis that aggregates everything and proposes next steps."""
import sys

from . import crash, logs, processes, system
from ..config import get_app
from ..schemas import AppKey
from ..util import cap_text

MAX_LOG_TAIL_CHARS = 3000

GENERIC_HINTS = [
    ("out of memory", "Memory exhausted: close other apps, lower preview resolution, then restart the app."),
    ("disk", "Disk problems: free space or move the cache/scratch disks."),
]


def diagnose(app: AppKey) -> dict:
    """Full read-only health report for any registered app (see list_apps) with suggested fixes.
    `log_tail_truncated: true` means only the end of the log is included: use read_app_logs
    (with `grep`) to see more."""
    get_app(app)
    snap = system.system_snapshot()
    proc = processes.list_app_processes(app)
    frozen = processes.find_unresponsive()
    log = logs.read_app_logs(app, lines=60)
    crashes = logs.find_crash_reports(app)
    findings: list[str] = []

    if snap["ram_used_percent"] > 90:
        findings.append(f"RAM at {snap['ram_used_percent']}% -> memory pressure likely.")
    for mount, d in snap["disks"].items():
        if d["used_percent"] > 92:
            findings.append(f"Disk {mount} is {d['used_percent']}% full -> cache/scratch/render problems likely.")
    if any(processes.name_matches(f["name"], get_app(app)["process_names"])
           for f in frozen.get("unresponsive", [])):
        findings.append("App is NOT RESPONDING -> consider restart_app (see autosaves first).")
    if crashes["crashes"]:
        findings.append(f"{len(crashes['crashes'])} crash dump(s) in the last 14 days.")
    try:  # which module keeps crashing the app (dumps + Windows event log)
        summary = crash.crash_summary(app, days=14)
        if summary.get("crashes"):
            findings.append("Crash analysis: " + summary["verdict"])
    except Exception as e:  # noqa: BLE001 - diagnose must still answer if this part fails
        print(f"[creative-fixer] crash analysis failed: {e}", file=sys.stderr)
    content = (log.get("content") or "").lower()
    for key, hint in GENERIC_HINTS + [tuple(h) for h in get_app(app)['error_hints']]:
        if key in content:
            findings.append(hint)

    log_tail, log_cut = cap_text(log.get("content") or "", MAX_LOG_TAIL_CHARS)
    return {
        "app": app, "system": snap, "process": proc, "unresponsive": frozen,
        "latest_log": {k: log.get(k) for k in ("file", "found")},
        "log_tail": log_tail, "log_tail_truncated": log_cut or bool(log.get("truncated")),
        "crashes": crashes, "findings": findings or ["No obvious problem found; try take_screenshot."],
        "next_tools": ["crash_summary", "analyze_crash_dump", "windows_event_errors", "read_app_logs",
                       "list_autosaves", "take_screenshot"],
    }
