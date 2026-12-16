"""Input schemas (Pydantic), configurable timeouts and truncation flags."""
import asyncio
import os
import tempfile

os.environ.setdefault("CREATIVE_MCP_DATA", tempfile.mkdtemp())

import pytest  # noqa: E402

from creative_mcp import config, server  # noqa: E402
from creative_mcp.apps.premiere import tools as premiere  # noqa: E402
from creative_mcp.diagnostics import logs  # noqa: E402
from creative_mcp.util import cap_list, cap_text, tail  # noqa: E402


def _call(name: str, args: dict):
    return asyncio.run(server.mcp.call_tool(name, args))


def _schema(name: str) -> dict:
    tools = asyncio.run(server.mcp.list_tools())
    return next(t for t in tools if t.name == name).inputSchema


# ---------- Pydantic schemas ----------
@pytest.mark.parametrize("args", [
    {"app": "premiere", "lines": 0},            # below minimum
    {"app": "premiere", "lines": 100_000},      # above maximum
    {"app": "../../etc", "lines": 10},          # not an app key
    {"app": "", "lines": 10},                   # empty
    {"app": "premiere", "grep": "x" * 1000},    # filter too long
])
def test_bad_input_is_rejected_before_the_tool_runs(args):
    with pytest.raises(Exception, match="(?i)validation"):
        _call("read_app_logs", args)


def test_limits_are_published_in_the_tool_schema():
    props = _schema("read_app_logs")["properties"]
    assert props["lines"]["minimum"] == 1 and props["lines"]["maximum"] == 500
    assert "pattern" in props["app"]
    script = _schema("premiere_run_script")["properties"]["extendscript"]
    assert script["maxLength"] == premiere.MAX_SCRIPT_CHARS


# ---------- configurable timeouts ----------
def test_timeout_from_environment(monkeypatch):
    monkeypatch.setenv("CREATIVE_MCP_X", "45")
    assert config._env_seconds("CREATIVE_MCP_X", 20) == 45


@pytest.mark.parametrize("raw, expected", [("abc", 20), ("", 20), ("-5", 1), ("99999", 3600)])
def test_bad_timeout_values_fall_back_or_are_clamped(monkeypatch, raw, expected):
    monkeypatch.setenv("CREATIVE_MCP_X", raw)
    assert config._env_seconds("CREATIVE_MCP_X", 20) == expected


def test_bridge_timeout_is_reported_cleanly_and_job_withdrawn(monkeypatch):
    monkeypatch.setattr(config, "BRIDGE_TIMEOUT", 0.3)
    r = premiere._run("return 'x';")  # no Premiere panel is listening in tests
    assert r["status"] == "timeout" and r["timeout_seconds"] == 0.3
    assert r["job_started_in_premiere"] is False
    assert not list(config.BRIDGE_DIR.glob("job_*.jsx")), "the job must not stay queued"


def test_stale_results_are_cleaned_up():
    config.BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    old = config.BRIDGE_DIR / "result_0123456789.txt"
    old.write_text("late answer")
    os.utime(old, (1, 1))  # very old
    premiere._cleanup_stale_results()
    assert not old.exists()


# ---------- truncation flags ----------
def test_cap_helpers_report_truncation():
    assert cap_text("abcdef", 3) == ("def", True)   # keeps the newest end
    assert cap_text("abc", 3) == ("abc", False)
    assert cap_list([1, 2, 3], 2) == ([1, 2], True)
    assert cap_list([1, 2], 2) == ([1, 2], False)


def test_tail_reports_truncation(tmp_path):
    f = tmp_path / "a.log"
    f.write_text("\n".join(f"line {i}" for i in range(100)))
    text, cut = tail(f, lines=10)
    assert cut and text.splitlines()[-1] == "line 99" and len(text.splitlines()) == 10
    _text, cut = tail(f, lines=500)
    assert not cut


def test_read_app_logs_says_when_output_was_cut(tmp_path, monkeypatch):
    log = tmp_path / "app.log"
    log.write_text("\n".join(f"event {i}" for i in range(50)))
    monkeypatch.setitem(config.APPS["premiere"], "log_globs", [str(tmp_path / "*.log")])
    assert logs.read_app_logs("premiere", lines=10)["truncated"] is True
    full = logs.read_app_logs("premiere", lines=500)
    assert full["truncated"] is False and full["content"].count("\n") == 49
