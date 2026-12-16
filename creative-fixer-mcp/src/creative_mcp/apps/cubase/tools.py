"""App plugin: Cubase. Cubase has no open scripting API, so control = UI automation + files.
Keep this layer small; prefer Layer 1/2 for fixing Cubase problems."""
import os
from pathlib import Path
from typing import Annotated

from pydantic import Field

from ... import config, safety
from ...config import get_app
from ...schemas import ConfirmToken, FilePath
from ...util import expand_globs, human


def cubase_find_project_backups(project_path: FilePath) -> dict:
    """Locate .bak files and 'Auto Save' folders next to a Cubase project."""
    p = Path(project_path)
    if p.suffix.lower() != ".cpr" or not p.is_file():
        return {"status": "error", "message": "Give a path to an existing .cpr file."}
    out = []
    for f in sorted(p.parent.rglob("*"), key=lambda x: x.stat().st_mtime, reverse=True):
        if f.is_file() and (f.suffix.lower() in (".bak", ".cpr") or "auto" in f.name.lower()):
            out.append({"file": str(f), "size": human(f.stat().st_size)})
        if len(out) >= 25:
            break
    return {"status": "ok", "candidates": out}


def cubase_open_project(project_path: FilePath, confirm_token: ConfirmToken = None) -> dict:
    """Open a .cpr with the associated Cubase (after backing it up)."""
    p = Path(project_path)
    if p.suffix.lower() != ".cpr" or not p.is_file():
        return {"status": "error", "message": "Give a path to an existing .cpr file."}
    ok, resp = safety.require_confirmation("cubase_open_project", {"project": str(p)}, confirm_token)
    if not ok:
        return resp
    safety.backup_path(p, "cubase-project")
    os.startfile(str(p))  # Windows only
    return {"status": "ok", "opened": str(p)}


def cubase_shortcut(keys: Annotated[str, Field(min_length=1, max_length=200)],
                    confirm_token: ConfirmToken = None) -> dict:
    """Send a shortcut to the Cubase window (pywinauto syntax, e.g. '^s' = Ctrl+S)."""
    from ...control import ui
    return ui.send_keys("cubase", keys, confirm_token)


def dismiss_cubase_dialog(button_text: Annotated[str, Field(min_length=1, max_length=200)],
                          confirm_token: ConfirmToken = None) -> dict:
    """Click a button (e.g. 'OK', 'Cancel') in a Cubase dialog."""
    from ...control import ui
    return ui.click_button("cubase", button_text, confirm_token)
