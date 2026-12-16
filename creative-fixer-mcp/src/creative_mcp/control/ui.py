"""Layer 3: Windows UI automation (UIA), limited to the windows of REGISTERED apps.

Safety rules:
  * Tools take an app key, never a free window pattern. Only top-level windows whose process
    belongs to that app (its `process_names`) can be read, clicked or typed into, so these tools
    can never type into a terminal, a browser, or click "Allow" in another program's prompt.
  * The exact target window is resolved BEFORE asking for approval, shown in the plan, and bound
    to the token. If the target changes, the approval no longer matches.
  * Everything that clicks or types needs confirmation.
"""
import re
from typing import Annotated

from pydantic import Field

from .. import safety
from ..config import get_app
from ..diagnostics.processes import name_matches
from ..schemas import AppKey, ConfirmToken, MaxItems


def _desktop():
    from pywinauto import Desktop
    return Desktop(backend="uia")


def _process_name(pid: int) -> str:
    try:
        import psutil
        return psutil.Process(pid).name()
    except Exception:  # noqa: BLE001 - process gone / no access
        return ""


def app_windows(app: str) -> list:
    """Visible top-level windows that belong to the app's processes. Order: the active window,
    then dialog-like windows (title not matching window_title_re), then the main window(s)."""
    cfg = get_app(app)
    rx = re.compile(cfg["window_title_re"])
    names: dict[int, str] = {}
    found = []
    for w in _desktop().windows(visible_only=True):
        try:
            pid = w.process_id()
            title = w.window_text() or ""
        except Exception:  # noqa: BLE001 - window vanished
            continue
        if pid not in names:
            names[pid] = _process_name(pid)
        if name_matches(names[pid], cfg["process_names"]):
            found.append((w, title))

    def order(item):
        w, title = item
        try:
            active = w.is_active()
        except Exception:  # noqa: BLE001
            active = False
        return (0 if active else 1, 1 if rx.match(title) else 0)

    return [w for w, _t in sorted(found, key=order)]


def _main_window(app: str):
    """The app's main window (title matches window_title_re), or None."""
    rx = re.compile(get_app(app)["window_title_re"])
    for w in app_windows(app):
        try:
            if rx.match(w.window_text() or ""):
                return w
        except Exception:  # noqa: BLE001
            continue
    return None


def _describe(w) -> str:
    try:
        return f"{w.window_text()!r} ({_process_name(w.process_id())}, pid {w.process_id()})"
    except Exception:  # noqa: BLE001
        return "(window closed)"


def _handle(w) -> int:
    try:
        return int(w.handle)
    except Exception:  # noqa: BLE001
        return 0


def _foreground_pid() -> int:
    """Process id of the window that currently has keyboard focus (Win32)."""
    import ctypes
    from ctypes import wintypes
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _err(msg: str, **extra) -> dict:
    return {"status": "error", "message": msg, **extra}


def list_windows(app: AppKey) -> dict:
    """List the visible windows of a registered app (key from list_apps), incl. its dialogs."""
    return {"app": app, "windows": [_describe(w) for w in app_windows(app)]}


def list_controls(app: AppKey, max_items: MaxItems = 60) -> dict:
    """List buttons/checkboxes/edits in the app's windows (incl. its dialogs), so you know
    what can be clicked."""
    wins = app_windows(app)
    if not wins:
        return _err(f"No open window of '{app}'.")
    items = []
    for w in wins:
        try:
            title = w.window_text()
            for c in w.descendants():
                try:
                    ct = c.element_info.control_type
                    if ct in ("Button", "CheckBox", "Edit", "ComboBox", "MenuItem", "TabItem"):
                        name = c.window_text()
                        if name:
                            items.append({"window": title, "type": ct, "name": name})
                except Exception:
                    continue
                if len(items) >= max_items:
                    break
        except Exception:  # noqa: BLE001 - window closed meanwhile
            continue
        if len(items) >= max_items:
            break
    return {"app": app, "controls": items, "truncated": len(items) >= max_items}


def _find_button(app: str, button_text: str):
    """(window, button) for the first window of the app that has this exact button, or None."""
    for w in app_windows(app):
        try:
            for c in w.descendants(control_type="Button"):
                if c.window_text() == button_text:
                    return w, c
        except Exception:  # noqa: BLE001 - window closed meanwhile
            continue
    return None


def click_button(app: AppKey, button_text: Annotated[str, Field(min_length=1, max_length=200)],
                 confirm_token: ConfirmToken = None) -> dict:
    """Click a button by its exact visible text in a window of a registered app (incl. its
    dialogs). The approval shows the exact window that will be clicked."""
    try:
        hit = _find_button(app, button_text)
        if not hit:
            return _err(f"No button {button_text!r} in any window of '{app}'. Nothing was clicked. "
                        "Use list_controls to see the exact names.")
        w, _btn = hit
        # The exact window (handle) is signed; its readable description is shown with it.
        plan = {"app": app, "button": button_text, "window_handle": _handle(w)}
        info = {"window": _describe(w)}
        ok, resp = safety.require_confirmation("ui_click_button", plan, confirm_token, info=info)
        if not ok:
            return resp
        # Re-resolve after approval: click only if the very same window still has the button.
        hit = _find_button(app, button_text)
        if not hit or _handle(hit[0]) != plan["window_handle"]:
            return _err("The window changed after approval. Nothing was clicked.", **plan, **info)
        hit[1].click_input()
        safety.audit("ui_click_button", **plan, **info)
        return {"status": "ok", **plan, **info}
    except Exception as e:  # noqa: BLE001 - report UI automation failures instead of crashing
        safety.audit("ui_click_button_failed", app=app, button=button_text, error=str(e))
        return _err(f"UI automation failed: {e}")


def send_keys(app: AppKey, keys: Annotated[str, Field(min_length=1, max_length=200)],
              confirm_token: ConfirmToken = None) -> dict:
    """Focus the app's main window and send keys in pywinauto syntax, e.g. '^s' = Ctrl+S,
    '{ENTER}'. Only windows of registered apps can receive keys."""
    try:
        w = _main_window(app)
        if w is None:
            return _err(f"No main window of '{app}' is open. No keys were sent.")
        plan = {"app": app, "keys": keys, "window_handle": _handle(w)}
        info = {"window": _describe(w)}
        ok, resp = safety.require_confirmation("ui_send_keys", plan, confirm_token, info=info)
        if not ok:
            return resp
        w = _main_window(app)
        if w is None or _handle(w) != plan["window_handle"]:
            return _err("The window changed after approval. No keys were sent.", **plan, **info)
        from pywinauto.keyboard import send_keys as _send
        w.set_focus()
        # Make sure the focus really landed in the app before typing anything.
        if not name_matches(_process_name(_foreground_pid()), get_app(app)["process_names"]):
            return _err("Could not bring the app to the front. No keys were sent.", **plan, **info)
        _send(keys, pause=0.05)
        safety.audit("ui_send_keys", **plan, **info)
        return {"status": "ok", **plan, **info}
    except Exception as e:  # noqa: BLE001
        safety.audit("ui_send_keys_failed", app=app, keys=keys, error=str(e))
        return _err(f"UI automation failed: {e}")
