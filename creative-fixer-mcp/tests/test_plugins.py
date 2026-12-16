import json
import os
import tempfile

os.environ.setdefault("CREATIVE_MCP_DATA", tempfile.mkdtemp())

import pytest  # noqa: E402

from creative_mcp import config, plugins  # noqa: E402


def test_builtin_apps_load():
    tools = plugins.load_all(plugins_dir=tempfile.mkdtemp())
    assert {"premiere", "cubase"} <= set(config.APPS)
    names = {fn.__name__ for _, fn, _ in tools}
    assert "premiere_project_info" in names and "cubase_shortcut" in names


def test_json_plugin_needs_no_code(tmp_path):
    (tmp_path / "newapp.json").write_text(json.dumps(
        {"display": "New App", "process_names": ["new.exe"], "project_extensions": [".np"]}))
    plugins.load_all(plugins_dir=tmp_path)
    assert config.get_app("newapp")["log_globs"] == []  # defaults filled in
    assert ".np" in config.project_extensions("newapp")


def test_python_plugin_with_tools(tmp_path):
    (tmp_path / "py_app.py").write_text(
        "APP={'display':'P','process_names':['p.exe']}\n"
        "def py_app_hi():\n    '''hi'''\n    return 1\nTOOLS=[py_app_hi]\n")
    tools = plugins.load_all(plugins_dir=tmp_path)
    assert any(fn.__name__ == "py_app_hi" and key == "py_app" for key, fn, _ in tools)


def test_broken_plugins_are_skipped(tmp_path):
    (tmp_path / "bad.json").write_text("{not json")
    (tmp_path / "incomplete.json").write_text(json.dumps({"display": "x"}))
    (tmp_path / "crash.py").write_text("raise RuntimeError('boom')")
    plugins.load_all(plugins_dir=tmp_path)  # must not raise
    assert "bad" not in config.APPS and "incomplete" not in config.APPS


def test_invalid_key_rejected():
    with pytest.raises(ValueError):
        config.register_app("my-app", {"display": "x", "process_names": ["x.exe"]})
