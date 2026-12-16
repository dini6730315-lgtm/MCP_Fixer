"""Template for an app plugin with its own tools. Copy to
%USERPROFILE%\\creative-mcp-data\\plugins\\myapp.py and edit. (Files starting with '_' are ignored.)
"""
from creative_mcp import safety
from creative_mcp.config import get_app

KEY = "myapp"

APP = {
    "display": "My App",
    "process_names": ["myapp.exe"],
    "window_title_re": ".*My App.*",
    "log_globs": ["%APPDATA%/MyVendor/MyApp/*.log"],
}


def myapp_hello() -> dict:
    """Read-only example tool: returns the app's configured display name."""
    return {"app": get_app(KEY)["display"]}


def myapp_do_something(target: str, confirm_token: str | None = None) -> dict:
    """Example of a tool that changes something: needs confirmation first."""
    plan = {"target": target}
    ok, resp = safety.require_confirmation("myapp_do_something", plan, confirm_token)
    if not ok:
        return resp
    safety.audit("myapp_do_something", **plan)
    return {"status": "ok"}


TOOLS = [myapp_hello, myapp_do_something]
