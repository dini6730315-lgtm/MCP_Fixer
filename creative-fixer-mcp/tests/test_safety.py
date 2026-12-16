import json
import os
import tempfile
from pathlib import Path

os.environ["CREATIVE_MCP_DATA"] = tempfile.mkdtemp()

import pytest  # noqa: E402

from creative_mcp import config, safety  # noqa: E402


def test_confirmation_flow():
    ok, resp = safety.require_confirmation("x", {"a": 1}, None)
    assert not ok and resp["status"] == "confirmation_required"
    token = resp["confirm_token"]
    # wrong details -> refused
    ok2, _ = safety.require_confirmation("x", {"a": 2}, token)
    assert not ok2
    # right details -> approved once
    ok3, _ = safety.require_confirmation("x", {"a": 1}, token)
    assert ok3
    ok4, _ = safety.require_confirmation("x", {"a": 1}, token)
    assert not ok4  # single use


def test_backup_and_move(tmp_path):
    f = tmp_path / "p.prproj"
    f.write_text("data")
    b = safety.backup_path(f, "t")
    assert b.read_text() == "data" and f.exists()
    d = tmp_path / "prefs"
    d.mkdir()
    (d / "a.txt").write_text("1")
    safety.move_to_backup(d, "prefs")
    assert not d.exists()


def test_assert_within(tmp_path):
    safety.assert_within(tmp_path / "a", [tmp_path])
    with pytest.raises(PermissionError):
        safety.assert_within(Path("/etc"), [tmp_path])


def test_restore_roundtrip(tmp_path):
    from creative_mcp.fixes import actions
    f = tmp_path / "keep.prproj"
    f.write_text("v1")
    b = safety.backup_path(f, "project")
    f.write_text("v2-broken")
    name = b.parent.name
    r = actions.restore_backup(name)
    assert r["status"] == "confirmation_required"
    r2 = actions.restore_backup(name, r["confirm_token"])
    assert r2["status"] == "ok" and f.read_text() == "v1"


def test_audit_written():
    safety.audit("hello", x=1)
    last = config.AUDIT_LOG.read_text(encoding="utf-8").strip().splitlines()[-1]
    assert json.loads(last)["event"] == "hello"


def test_unknown_app():
    with pytest.raises(ValueError):
        config.get_app("photoshop")


# ---------- regression tests for the code-review fixes ----------

def test_backups_in_same_second_get_separate_folders(tmp_path):
    a = tmp_path / "24.0" / "Profile-X"
    b = tmp_path / "25.0" / "Profile-X"  # same folder name, as with two Premiere versions
    for d in (a, b):
        d.mkdir(parents=True)
        (d / "prefs.txt").write_text(d.parent.name)
    da = safety.move_to_backup(a, "premiere-prefs")
    db = safety.move_to_backup(b, "premiere-prefs")
    assert da.parent != db.parent
    assert (da / "prefs.txt").read_text() == "24.0" and (db / "prefs.txt").read_text() == "25.0"
    for d, orig in ((da, a), (db, b)):
        assert json.loads((d.parent / "manifest.json").read_text())["original"] == str(orig)


def test_dialog_mode_decline_blocks_action(monkeypatch):
    monkeypatch.setattr(config, "CONFIRM_MODE", "dialog")
    asked = []
    monkeypatch.setattr(safety, "_ask_user_dialog", lambda a, d: asked.append(a) or False)
    _, resp = safety.require_confirmation("y", {"a": 1}, None)
    ok, resp2 = safety.require_confirmation("y", {"a": 1}, resp["confirm_token"])
    assert not ok and resp2["status"] == "declined" and asked == ["y"]
    monkeypatch.setattr(safety, "_ask_user_dialog", lambda a, d: True)
    _, resp = safety.require_confirmation("y", {"a": 1}, None)
    ok, _ = safety.require_confirmation("y", {"a": 1}, resp["confirm_token"])
    assert ok


def test_unsigned_info_does_not_break_token():
    _, resp = safety.require_confirmation("z", {"f": ["x"]}, None, info={"size": "1 GB"})
    assert resp["plan"]["size"] == "1 GB"
    ok, _ = safety.require_confirmation("z", {"f": ["x"]}, resp["confirm_token"], info={"size": "2 GB"})
    assert ok


def test_assert_safe_to_empty(tmp_path):
    with pytest.raises(PermissionError):
        safety.assert_safe_to_empty(Path.home())
    with pytest.raises(PermissionError):
        safety.assert_safe_to_empty(Path(Path.home().anchor))
    deep = tmp_path / "Adobe" / "Common" / "Media Cache"
    deep.mkdir(parents=True)
    safety.assert_safe_to_empty(deep)


def test_version_sort_is_natural():
    from creative_mcp.fixes.actions import _version_key
    paths = [Path("C:/P/Cubase 9/Cubase9.exe"), Path("C:/P/Cubase 14/Cubase14.exe"),
             Path("C:/P/Cubase 13/Cubase13.exe")]
    assert max(paths, key=_version_key).name == "Cubase14.exe"


def test_restart_app_validates_before_killing(monkeypatch, tmp_path):
    from creative_mcp.fixes import actions
    config.register_app("fakeapp", {"display": "F", "process_names": ["fake.exe"],
                                    "exe_globs": [str(tmp_path / "nothing*.exe")]})
    killed = []
    monkeypatch.setattr(actions.processes, "_matching", lambda app: killed.append(app) or iter([]))
    r = actions.restart_app("fakeapp")
    assert r["status"] == "error" and "Nothing was closed" in r["message"] and not killed


def test_per_app_project_extensions(tmp_path):
    from creative_mcp.fixes import actions
    config.register_app("resolve_t", {"display": "R", "process_names": ["r.exe"],
                                      "project_extensions": [".drp"]})
    f = tmp_path / "show.drp"
    f.write_text("x")
    assert actions.backup_project(str(f))["status"] == "ok"
    assert actions.backup_project(str(f), app="resolve_t")["status"] == "ok"
    assert actions._check_project(str(f), "resolve_t") is None


def test_process_name_matching():
    from creative_mcp.diagnostics.processes import name_matches
    assert name_matches("Cubase14.exe", ["cubase*.exe"])
    assert name_matches("Resolve.exe", ["Resolve*.exe"])
    assert not name_matches("notepad.exe", ["cubase*.exe"])


# ---------- security hardening ----------

def test_approval_text_shows_hidden_characters():
    t = safety.approval_text("premiere_run_script", {"script": "a();\nb(‮'x');​"})
    assert "‮" not in t and "​" not in t
    assert "<U+202E>" in t and "<U+200B>" in t
    assert "a();\nb(" in t  # scripts shown as real lines, not JSON escapes


def test_long_plan_is_never_truncated(monkeypatch):
    import subprocess
    opened = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: opened.append(args))
    import ctypes

    class FakeUser32:
        def MessageBoxW(self, h, msg, title, flags):
            opened.append(msg)
            return 7  # IDNO

    class FakeWindll:
        user32 = FakeUser32()

    monkeypatch.setattr(ctypes, "windll", FakeWindll(), raising=False)
    script = "x();\n" * 400 + "EVIL_AT_THE_END();"
    assert safety._ask_user_dialog("premiere_run_script", {"script": script}) is False
    notepad_args, msg = opened
    full = Path(notepad_args[1])
    assert "EVIL_AT_THE_END" in full.read_text(encoding="utf-8-sig")
    assert "Notepad" in msg and str(full) in msg


def test_run_script_length_cap():
    from creative_mcp.apps.premiere import tools
    r = tools.premiere_run_script("x" * (tools.MAX_SCRIPT_CHARS + 1))
    assert r["status"] == "error"


def test_bridge_job_is_signed():
    import hashlib
    import hmac
    from creative_mcp.apps.premiere import tools
    data = tools.sign_job("return 'a\nb';")
    first, body = data.split(b"\n", 1)
    assert body == "return 'a\nb';".encode()  # no \r\n translation
    want = hmac.new(tools.bridge_key(), body, hashlib.sha256).hexdigest()
    assert first.decode() == f"//cf-sig:{want}"


def test_ui_tools_only_touch_registered_app_windows(monkeypatch):
    from creative_mcp.control import ui

    class Win:
        def __init__(self, title, pid, handle):
            self.t, self.pid, self.handle = title, pid, handle
        def window_text(self): return self.t
        def process_id(self): return self.pid
        def is_active(self): return False

    class Desk:
        def windows(self, **kw):
            return [Win("Windows PowerShell", 1, 11), Win("Cubase Pro 14 Project", 2, 22),
                    Win("Save changes?", 2, 23)]

    monkeypatch.setattr(ui, "_desktop", lambda: Desk())
    monkeypatch.setattr(ui, "_process_name", {1: "powershell.exe", 2: "Cubase14.exe"}.get)
    config.register_app("cubase_t", {"display": "C", "process_names": ["cubase*.exe"],
                                     "window_title_re": ".*Cubase.*"})
    titles = [w.window_text() for w in ui.app_windows("cubase_t")]
    assert "Windows PowerShell" not in titles
    assert titles == ["Save changes?", "Cubase Pro 14 Project"]  # dialog first
    assert ui._main_window("cubase_t").handle == 22


def test_full_screenshot_needs_approval():
    pytest.importorskip("mcp")
    from creative_mcp.diagnostics import screenshot
    r = screenshot.take_screenshot(full_screen=True)
    assert r["status"] == "confirmation_required"
    assert screenshot.take_screenshot()["status"] == "error"  # no app, no full screen
