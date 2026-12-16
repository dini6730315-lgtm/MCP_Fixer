"""Safety core: audit log, backups, two-step confirmation, path guards.

Every destructive tool calls `require_confirmation` first. The first call returns a plan
and a one-time token; the action only runs when the same call is repeated with that token.
Tokens expire and are bound to the exact action + details.

The token alone cannot prove a human approved: the model receives it and could replay it.
So in "dialog" mode (default on Windows, see config.CONFIRM_MODE) the server itself also asks
the person at the PC with a local Yes/No dialog, which the model cannot answer.
"""
import json
import os
import secrets
import sys
import shutil
import time
from datetime import datetime
from pathlib import Path

from . import config

_pending: dict[str, dict] = {}


def _ensure_dirs() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)


def audit(event: str, **data) -> None:
    _ensure_dirs()
    rec = {"ts": datetime.now().isoformat(timespec="seconds"), "event": event, **data}
    with open(config.AUDIT_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


DIALOG_MAX_CHARS = 1500
# Bidi overrides/isolates and zero-width chars can make text display differently from what runs.
_HIDDEN_CHARS = {c: None for c in [*range(0x202A, 0x202F), *range(0x2066, 0x206A),
                                   0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0xFEFF]}


def _clean(text: str) -> str:
    """Make text safe to show for approval: no hidden/direction-changing or control characters
    (they are replaced by a visible marker, so the user sees that something was there)."""
    out = []
    for ch in str(text):
        o = ord(ch)
        if o in _HIDDEN_CHARS or (o < 32 and ch not in "\n\t") or 0x7F <= o < 0xA0:
            out.append(f"<U+{o:04X}>")
        else:
            out.append(ch)
    return "".join(out)


def approval_text(action: str, details: dict) -> str:
    """Human-readable plan. Multi-line strings (scripts) are shown as blocks, not JSON escapes."""
    lines = [f"Claude wants to run: {action}", ""]
    for k, v in details.items():
        if isinstance(v, str) and "\n" in v:
            lines += [f"{k}:", "-" * 40, v, "-" * 40]
        else:
            lines.append(f"{k}: " + (v if isinstance(v, str) else
                                     json.dumps(v, indent=2, ensure_ascii=False, default=str)))
    return _clean("\n".join(lines))


def _ask_user_dialog(action: str, details: dict) -> bool:
    """Show a local, always-on-top Yes/No dialog. True only if the human clicks Yes.

    Nothing is ever hidden: if the plan is too long for the dialog, the COMPLETE plan is written
    to a file and opened in Notepad, and the dialog says so. "No" is the default button.

    The dialog closes by itself after config.DIALOG_TIMEOUT seconds, which counts as "No".
    Without this, a forgotten dialog would block the server, the client would give up on the
    request, and a late "Yes" could still run an action the model already believes had failed."""
    try:
        import ctypes
        import subprocess
        from ctypes import wintypes
        text = approval_text(action, details)
        wait = int(config.DIALOG_TIMEOUT)
        no_answer = f"(No = nothing happens. No answer within {wait} seconds = No.)"
        if len(text) <= DIALOG_MAX_CHARS:
            msg = f"{text}\n\nAllow this action? {no_answer}"
        else:
            folder = config.DATA_DIR / "approvals"
            folder.mkdir(parents=True, exist_ok=True)
            full = folder / f"{timestamp()}_{secrets.token_hex(3)}_{action}.txt"
            full.write_text(text, encoding="utf-8-sig")
            subprocess.Popen(["notepad.exe", str(full)])
            msg = (f"Claude wants to run: {action}\n\n"
                   f"The plan is too long for this window ({len(text)} characters), so the "
                   f"COMPLETE plan was opened in Notepad:\n{full}\n\n"
                   "Read ALL of it there before answering. Only the beginning is shown here:\n\n"
                   f"{text[:600]}\n[... see Notepad for the rest ...]\n\n"
                   f"Allow this action? {no_answer}")
        MB_YESNO, MB_ICONWARNING, MB_DEFBUTTON2 = 0x4, 0x30, 0x100
        MB_SYSTEMMODAL, MB_SETFOREGROUND, MB_TOPMOST, IDYES = 0x1000, 0x10000, 0x40000, 6
        MB_TIMEDOUT = 32000
        flags = MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SYSTEMMODAL | MB_SETFOREGROUND | MB_TOPMOST
        title = "Creative Fixer - approve action"
        user32 = ctypes.windll.user32
        # MessageBoxTimeoutW: the normal MessageBox, plus a time limit (exported by user32.dll).
        box = getattr(user32, "MessageBoxTimeoutW", None)
        if box is None:  # very old Windows: no time limit available
            return user32.MessageBoxW(None, msg, title, flags) == IDYES
        box.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                        wintypes.UINT, wintypes.WORD, wintypes.DWORD]
        box.restype = ctypes.c_int
        answer = box(None, msg, title, flags, 0, wait * 1000)
        if answer == MB_TIMEDOUT:
            audit("approval_dialog_timeout", action=action, seconds=wait)
        return answer == IDYES
    except Exception as e:  # noqa: BLE001 - no dialog means no approval
        print(f"[creative-fixer] approval dialog failed: {e}", file=sys.stderr)
        return False


def require_confirmation(action: str, details: dict, token: str | None, info: dict | None = None):
    """Returns (approved, response). If not approved, return `response` to the caller.

    `details` is what gets approved and is bound to the token. `info` is shown to the user too,
    but not signed: put values that may change between the two calls there (sizes, counts)."""
    now = time.time()
    for t in [t for t, v in _pending.items() if v["expires"] < now]:
        _pending.pop(t, None)

    sig = json.dumps(details, sort_keys=True, default=str)
    if token and token in _pending:
        p = _pending[token]
        if p["action"] == action and p["sig"] == sig:
            _pending.pop(token)
            if config.CONFIRM_MODE == "dialog" and not _ask_user_dialog(action, {**details, **(info or {})}):
                audit("declined_in_dialog", action=action, details=details)
                return False, {"status": "declined",
                               "message": "The user declined, closed, or did not answer (within "
                                          f"{int(config.DIALOG_TIMEOUT)} seconds) the approval "
                                          "dialog on their PC. Nothing was done. Do not retry "
                                          "unless asked."}
            audit("confirmed", action=action, details=details, mode=config.CONFIRM_MODE)
            return True, None
        return False, {"status": "error", "message": "Token does not match this action/arguments."}

    new = secrets.token_hex(4)
    _pending[new] = {"action": action, "sig": sig, "expires": now + config.CONFIRM_TTL_SECONDS}
    audit("confirmation_requested", action=action, details=details)
    return False, {
        "status": "confirmation_required",
        "action": action,
        "plan": {**details, **(info or {})},
        "confirm_token": new,
        "expires_in_seconds": config.CONFIRM_TTL_SECONDS,
        "message": "Show this plan to the user. Only after they approve, repeat the SAME call "
                   "with confirm_token set to this token."
                   + (" A Yes/No dialog will then appear on their PC for final approval."
                      if config.CONFIRM_MODE == "dialog" else ""),
    }


def timestamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _new_backup_dir(label: str) -> Path:
    """Create a fresh, never-shared folder for one backup.

    Timestamps only have 1-second resolution, so two backups in the same second (e.g. several
    preference folders in one reset) must not land in, and overwrite, the same folder.
    """
    _ensure_dirs()
    base = f"{timestamp()}_{label}"
    for n in range(1, 1000):
        dest_dir = config.BACKUP_DIR / (base if n == 1 else f"{base}-{n}")
        try:
            dest_dir.mkdir(parents=True, exist_ok=False)
            return dest_dir
        except FileExistsError:
            continue
    raise RuntimeError(f"Could not create a unique backup folder for '{label}'")


def backup_path(src: Path, label: str) -> Path:
    """Copy a file/dir into the backup area. Returns the backup location."""
    src = Path(src)
    dest_dir = _new_backup_dir(label)
    dest = dest_dir / src.name
    if src.is_dir():
        shutil.copytree(src, dest)
    else:
        shutil.copy2(src, dest)
    (dest_dir / "manifest.json").write_text(
        json.dumps({"original": str(src), "label": label, "mode": "copy"}), encoding="utf-8")
    audit("backup", src=str(src), dest=str(dest))
    return dest


def move_to_backup(src: Path, label: str) -> Path:
    """Move (not delete) a path into the backup area; fully restorable."""
    src = Path(src)
    dest_dir = _new_backup_dir(label)
    dest = dest_dir / src.name
    shutil.move(str(src), str(dest))
    (dest_dir / "manifest.json").write_text(
        json.dumps({"original": str(src), "label": label, "mode": "move"}), encoding="utf-8")
    audit("move_to_backup", src=str(src), dest=str(dest))
    return dest


def assert_safe_to_empty(path: Path) -> None:
    """Refuse to empty folders that can never be a regenerable cache (a bad glob in a plugin or
    config.json could otherwise point clear_cache at a drive root or the user's profile)."""
    p = Path(path).resolve()
    home = Path.home().resolve()
    data = config.DATA_DIR.resolve()
    forbidden = {Path(p.anchor), home, home.parent, data}
    for var in ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "SYSTEMROOT", "TEMP"):
        if os.environ.get(var):
            forbidden.add(Path(os.environ[var]).resolve())
    if p in forbidden or p in data.parents or p in home.parents or len(p.parts) < 4:
        raise PermissionError(f"Refusing to empty a top-level/system folder: {p}")


def assert_within(path: Path, roots: list[Path]) -> None:
    p = Path(path).resolve()
    for r in roots:
        try:
            p.relative_to(Path(r).resolve())
            return
        except ValueError:
            continue
    raise PermissionError(f"Path outside allowed locations: {p}")
