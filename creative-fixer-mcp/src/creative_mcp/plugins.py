"""Plugin discovery. One broken plugin must never take the whole server down.

A plugin is either
  * a Python package/module exposing   KEY (optional, defaults to module name), APP (dict), TOOLS (optional list)
  * a JSON file  <key>.json  containing the APP dict (no code needed -> generic layers 1+2 work)
"""
import importlib
import importlib.util
import json
import pkgutil
import sys
from pathlib import Path

from . import config


def _log(msg: str) -> None:
    print(f"[creative-fixer] {msg}", file=sys.stderr)


def _register_module(mod, default_key: str, tools: list, source: str) -> None:
    app = getattr(mod, "APP", None)
    if not isinstance(app, dict):
        raise ValueError("module has no APP dict")
    key = getattr(mod, "KEY", default_key)
    config.register_app(key, app)
    for fn in getattr(mod, "TOOLS", []) or []:
        tools.append((key, fn, source))
    _log(f"loaded app '{key}' from {source}")


def load_builtin(tools: list) -> None:
    from . import apps
    for info in pkgutil.iter_modules(apps.__path__):
        try:
            mod = importlib.import_module(f"{apps.__name__}.{info.name}")
            _register_module(mod, info.name, tools, f"built-in:{info.name}")
        except Exception as e:  # noqa: BLE001
            _log(f"SKIPPED built-in plugin '{info.name}': {e}")


def load_user(tools: list, plugins_dir: Path | None = None) -> None:
    d = Path(plugins_dir or config.PLUGINS_DIR)
    if not d.is_dir():
        return
    for f in sorted(d.iterdir()):
        try:
            if f.suffix == ".json":
                config.register_app(f.stem, json.loads(f.read_text(encoding="utf-8")))
                _log(f"loaded app '{f.stem}' from {f.name}")
            elif f.suffix == ".py" and not f.name.startswith("_"):
                spec = importlib.util.spec_from_file_location(f"cf_user_{f.stem}", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)  # your own code, your own folder
                _register_module(mod, f.stem, tools, f"user:{f.name}")
        except Exception as e:  # noqa: BLE001
            _log(f"SKIPPED user plugin '{f.name}': {e}")


def load_all(plugins_dir: Path | None = None) -> list:
    """Load every plugin and return [(app_key, tool_function, source), ...]."""
    tools: list = []
    load_builtin(tools)
    load_user(tools, plugins_dir)
    config.apply_overrides()
    return tools
