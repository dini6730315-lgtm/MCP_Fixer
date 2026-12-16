"""Central configuration + app registry.

App definitions are NOT hard-coded here. They come from plugins (see plugins.py):
  * built-in:  creative_mcp/apps/<name>/__init__.py   (APP dict, optional TOOLS list)
  * yours:     %USERPROFILE%/creative-mcp-data/plugins/<key>.json  or  <key>.py
Paths in the built-in plugins are best-effort defaults; override per machine in
%USERPROFILE%/creative-mcp-data/config.json -> {"apps": {"cubase": {...partial...}}}
"""
import json
import os
import sys
from pathlib import Path

DATA_DIR = Path(os.environ.get("CREATIVE_MCP_DATA", Path.home() / "creative-mcp-data"))
BACKUP_DIR = DATA_DIR / "backups"
AUDIT_LOG = DATA_DIR / "audit.jsonl"
BRIDGE_DIR = DATA_DIR / "premiere_bridge"
BRIDGE_KEY_FILE = DATA_DIR / "premiere_bridge.key"  # secret shared with the Premiere panel
PLUGINS_DIR = DATA_DIR / "plugins"
CONFIRM_TTL_SECONDS = 300
# How a destructive action is approved after the model repeats the call with its token:
#   "dialog" - a local Windows Yes/No dialog that only the human at the PC can answer (default on Windows)
#   "token"  - the token alone (the model could replay it itself; rely on the client's tool prompts)
CONFIRM_MODE = os.environ.get("CREATIVE_MCP_CONFIRM",
                              "dialog" if sys.platform == "win32" else "token").strip().lower()
PROJECT_EXTENSIONS = {".prproj", ".cpr", ".npr"}  # extend freely, or per-app via "project_extensions"

APPS: dict[str, dict] = {}

REQUIRED_FIELDS = ("display", "process_names")
DEFAULTS = {
    "window_title_re": ".*",
    "exe_globs": [], "log_globs": [], "crash_globs": [],
    "cache_dirs": [], "prefs_globs": [], "autosave_globs": [],
    "error_hints": [], "project_extensions": [],
    "shared_cache_processes": [],  # other programs that use the same cache_dirs (must be closed)
}


def register_app(key: str, cfg: dict) -> None:
    key = key.strip().lower()
    if not key.isidentifier():
        raise ValueError(f"App key '{key}' must be a simple identifier (letters/digits/_)")
    missing = [f for f in REQUIRED_FIELDS if not cfg.get(f)]
    if missing:
        raise ValueError(f"App '{key}' missing required field(s): {', '.join(missing)}")
    APPS[key] = {**DEFAULTS, **cfg}


def apply_overrides() -> None:
    """Merge machine-specific overrides from config.json into already-registered apps."""
    cfg = DATA_DIR / "config.json"
    if not cfg.exists():
        return
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"[creative-fixer] IGNORED {cfg}: {e}", file=sys.stderr)
        return
    for app, values in data.get("apps", {}).items():
        key = app.strip().lower()
        if key in APPS and isinstance(values, dict):
            APPS[key].update(values)
        else:
            print(f"[creative-fixer] IGNORED override for unknown app '{app}' in {cfg}", file=sys.stderr)


def get_app(app: str) -> dict:
    key = app.strip().lower()
    if key not in APPS:
        raise ValueError(f"Unknown app '{app}'. Known apps: {', '.join(APPS) or '(none loaded)'}")
    return APPS[key]


def project_extensions(app: str | None = None) -> set[str]:
    """Known project-file extensions: the built-in ones plus those of `app`, or of every
    registered app when no app is given."""
    exts = set(PROJECT_EXTENSIONS)
    cfgs = [get_app(app)] if app else list(APPS.values())
    for cfg in cfgs:
        exts |= {e.lower() for e in cfg.get("project_extensions", [])}
    return exts
