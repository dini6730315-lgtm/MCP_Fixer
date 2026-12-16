"""Layer 2: safe, reversible fixes. Every destructive action needs confirmation + backup."""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Annotated

from pydantic import Field

from .. import config, safety
from ..config import get_app
from ..diagnostics import processes
from ..schemas import AppKey, ConfirmToken, FilePath, OptionalAppKey, OptionalFilePath
from ..util import cap_list, dir_size, expand_globs, human


# ---------- backups ----------
def _check_project(project_path: str, app: str | None = None) -> str | None:
    """Returns an error message, or None if `project_path` is an existing project file."""
    p = Path(project_path)
    exts = config.project_extensions(app)
    if p.suffix.lower() not in exts or not p.is_file():
        return f"Not an existing project file ({', '.join(sorted(exts))})."
    return None


def backup_project(project_path: FilePath, app: OptionalAppKey = "") -> dict:
    """Copy a project file (.prproj/.cpr or any registered app's project type) into the backup
    area. Safe, non-destructive. Pass `app` to restrict the check to that app's extensions."""
    p = Path(project_path)
    err = _check_project(project_path, app or None)
    if err:
        return {"status": "error", "message": err}
    dest = safety.backup_path(p, "project")
    return {"status": "ok", "backup": str(dest)}


def list_backups() -> dict:
    """List the backup area, newest first (at most 50; `truncated` says if there are more)."""
    config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for d in sorted(config.BACKUP_DIR.iterdir(), reverse=True):
        m = d / "manifest.json"
        info = json.loads(m.read_text(encoding="utf-8")) if m.exists() else {}
        out.append({"name": d.name, "original": info.get("original"), "label": info.get("label")})
    shown, truncated = cap_list(out, 50)
    return {"backups": shown, "total": len(out), "truncated": truncated}


def restore_backup(backup_name: Annotated[str, Field(min_length=1, max_length=200)],
                   confirm_token: ConfirmToken = None) -> dict:
    """Restore a backup to its original location. Existing target is set aside, not deleted."""
    src_dir = (config.BACKUP_DIR / backup_name).resolve()
    safety.assert_within(src_dir, [config.BACKUP_DIR])
    m = src_dir / "manifest.json"
    if not m.exists():
        return {"status": "error", "message": "Backup not found."}
    info = json.loads(m.read_text(encoding="utf-8"))
    original = Path(info["original"])
    payload = src_dir / original.name
    ok, resp = safety.require_confirmation(
        "restore_backup", {"backup": backup_name, "to": str(original)}, confirm_token)
    if not ok:
        return resp
    if original.exists():
        aside = original.with_name(original.name + f".replaced-{safety.timestamp()}")
        original.rename(aside)
    original.parent.mkdir(parents=True, exist_ok=True)
    if payload.is_dir():
        shutil.copytree(payload, original)
    else:
        shutil.copy2(payload, original)
    safety.audit("restore", backup=backup_name, to=str(original))
    return {"status": "ok", "restored_to": str(original)}


# ---------- process control ----------
def kill_app(app: AppKey, confirm_token: ConfirmToken = None) -> dict:
    """Close the app (graceful first, then force). UNSAVED WORK IS LOST."""
    procs = list(processes._matching(app))
    if not procs:
        return {"status": "ok", "message": "App is not running."}
    plan = {"app": app, "pids": [p.pid for p in procs],
            "warning": "Unsaved work will be lost. Check list_autosaves first."}
    ok, resp = safety.require_confirmation("kill_app", plan, confirm_token)
    if not ok:
        return resp
    import psutil
    for p in procs:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(procs, timeout=config.PROCESS_EXIT_TIMEOUT)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    safety.audit("kill_app", app=app, pids=plan["pids"])
    return {"status": "ok", "killed": plan["pids"], "forced": [p.pid for p in alive]}


def _version_key(path: Path) -> list:
    """Natural sort key: 'Cubase 9' < 'Cubase 13' (plain string sort gets this wrong)."""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t.lower())
            for t in re.split(r"(\d+)", str(path)) if t]


def _launch_args(app: str, project_path: str = "") -> tuple[list[str] | None, str | None]:
    """Returns (args, None) or (None, error). Does not launch anything."""
    exes = [e for e in expand_globs(get_app(app)["exe_globs"]) if e.is_file()]
    if not exes:
        return None, "Executable not found. Set exe_globs in config.json."
    exe = max(exes, key=_version_key)  # highest version
    args = [str(exe)]
    if project_path:
        if _check_project(project_path, app):
            return None, "project_path is not a valid project file."
        args.append(str(Path(project_path)))
    return args, None


def start_app(app: AppKey, project_path: OptionalFilePath = "") -> dict:
    """Launch the app (newest installed version), optionally opening a project file."""
    args, err = _launch_args(app, project_path)
    if err:
        return {"status": "error", "message": err}
    subprocess.Popen(args, close_fds=True)
    safety.audit("start_app", app=app, args=args)
    return {"status": "ok", "launched": args}


def restart_app(app: AppKey, project_path: OptionalFilePath = "",
                confirm_token: ConfirmToken = None) -> dict:
    """Kill + relaunch. UNSAVED WORK IS LOST. Backs up the project file first if one is given."""
    # Validate everything needed to relaunch BEFORE anything is killed.
    args, err = _launch_args(app, project_path)
    if err:
        return {"status": "error", "message": f"Nothing was closed: {err}"}
    procs = list(processes._matching(app))
    plan = {"app": app, "pids": [p.pid for p in procs], "relaunch": args,
            "warning": "Unsaved work will be lost. Check list_autosaves first."}
    ok, resp = safety.require_confirmation("restart_app", plan, confirm_token)
    if not ok:
        return resp
    if project_path:
        safety.backup_path(Path(project_path), "pre-restart")
    import psutil
    for p in procs:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(procs, timeout=config.PROCESS_EXIT_TIMEOUT)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    safety.audit("kill_app", app=app, pids=plan["pids"], reason="restart")
    time.sleep(2)
    return start_app(app, project_path)


# ---------- cache & preferences ----------
def clear_cache(app: AppKey, confirm_token: ConfirmToken = None) -> dict:
    """Empty the app's regenerable caches (media cache, peak files). App must be closed."""
    cfg = get_app(app)
    dirs = [d for d in expand_globs(cfg["cache_dirs"]) if d.is_dir()]
    if not dirs:
        return {"status": "ok", "message": f"{app} has no known cache folders."}
    if processes.is_running(app):
        return {"status": "error", "message": "Close the app first (kill_app)."}
    sharing = sorted({p.info["name"] for p in processes._matching_patterns(cfg["shared_cache_processes"])})
    if sharing:
        return {"status": "error",
                "message": f"These programs share the same cache and are running: {', '.join(sharing)}. "
                           "Close them first."}
    for d in dirs:
        try:
            safety.assert_safe_to_empty(d)
        except PermissionError as e:
            return {"status": "error", "message": f"{e}. Fix cache_dirs for '{app}'. Nothing was deleted."}
    # Only the folder list is signed: sizes can change between the two calls.
    plan = {"app": app, "folders": [str(d) for d in dirs]}
    info = {"sizes": {str(d): human(dir_size(d)) for d in dirs},
            "note": "Caches are regenerated automatically; first load will be slower."}
    ok, resp = safety.require_confirmation("clear_cache", plan, confirm_token, info=info)
    if not ok:
        return resp
    freed, failed = 0, 0
    for d in dirs:
        for child in d.iterdir():
            try:
                size = dir_size(child) if child.is_dir() else child.stat().st_size
                shutil.rmtree(child) if child.is_dir() else child.unlink()
                freed += size  # count only what was really deleted
            except OSError:
                failed += 1
    safety.audit("clear_cache", app=app, freed=freed, failed=failed)
    return {"status": "ok", "freed": human(freed), "items_not_deleted": failed}


def reset_preferences(app: AppKey, confirm_token: ConfirmToken = None) -> dict:
    """Move the app's preference folder to the backup area (restorable). App must be closed."""
    cfg = get_app(app)
    dirs = [d for d in expand_globs(cfg["prefs_globs"]) if d.is_dir()]
    if not dirs:
        return {"status": "error", "message": "No preference folders found. Check prefs_globs."}
    if processes.is_running(app):
        return {"status": "error", "message": "Close the app first (kill_app)."}
    plan = {"app": app, "folders": [str(d) for d in dirs],
            "note": "Folders are MOVED to backups; restore_backup undoes this. "
                    "Workspace/shortcuts/audio settings return to defaults."}
    ok, resp = safety.require_confirmation("reset_preferences", plan, confirm_token)
    if not ok:
        return resp
    moved = [str(safety.move_to_backup(d, f"{app}-prefs")) for d in dirs]
    return {"status": "ok", "moved_to": moved}
