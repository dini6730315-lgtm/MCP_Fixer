"""Layer 1: screenshots, so the user never has to send them by hand.

Privacy: by default only the window of a registered app is captured. The whole screen can show
anything (mail, chats, passwords being typed), so a full-screen capture needs approval.
"""
import io
import sys

from mcp.server.fastmcp import Image

from .. import safety
from ..schemas import ConfirmToken, MaxWidth, OptionalAppKey


def _grab(region: dict | None, max_width: int) -> Image:
    import mss
    from PIL import Image as PILImage

    with mss.mss() as sct:
        if region is None:
            mon = sct.monitors[1]
            region = {"left": mon["left"], "top": mon["top"],
                      "width": mon["width"], "height": mon["height"]}
        shot = sct.grab(region)
        img = PILImage.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    max_width = max(200, min(int(max_width), 3840))
    if img.width > max_width:
        img = img.resize((max_width, int(img.height * max_width / img.width)))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return Image(data=buf.getvalue(), format="png")


def take_screenshot(app: OptionalAppKey = "", full_screen: bool = False,
                    confirm_token: ConfirmToken = None, max_width: MaxWidth = 1600):
    # No return annotation on purpose: it returns an Image OR a dict, and FastMCP would try
    # (and fail) to build a JSON output schema from `Image | dict`, so the server would not start.
    """Screenshot of a registered app's window (pass `app`, e.g. 'premiere'), incl. an open
    dialog of that app. full_screen=True captures the whole primary screen and needs approval,
    because it can show other private windows."""
    if full_screen:
        plan = {"capture": "ENTIRE primary screen, including any other open windows"}
        ok, resp = safety.require_confirmation("take_full_screenshot", plan, confirm_token)
        if not ok:
            return resp
        safety.audit("take_full_screenshot")
        return _grab(None, max_width)
    if not app:
        return {"status": "error",
                "message": "Pass `app` (see list_apps) to capture that app's window, or "
                           "full_screen=True (needs the user's approval)."}
    try:
        from ..control import ui
        wins = ui.app_windows(app)  # active window / dialog of the app first
        if not wins:
            return {"status": "error", "message": f"No open window of '{app}'."}
        try:
            wins[0].set_focus()  # bring it to the front so no other window covers the area
        except Exception:  # noqa: BLE001 - a frozen app may not take focus; still capture
            pass
        r = wins[0].rectangle()
        if r.width() <= 0 or r.height() <= 0:
            return {"status": "error", "message": "The app window is minimized. Restore it first."}
        region = {"left": r.left, "top": r.top, "width": r.width(), "height": r.height()}
    except Exception as e:  # noqa: BLE001
        # stdout is the MCP JSON-RPC channel: diagnostics must go to stderr.
        print(f"[creative-fixer] window lookup failed: {e}", file=sys.stderr)
        return {"status": "error", "message": f"Could not find the window of '{app}': {e}"}
    return _grab(region, max_width)
