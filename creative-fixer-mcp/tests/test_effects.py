"""Premiere effects: the generated ExtendScript runs in a fake Premiere (tests/fake_premiere.js,
under Node.js), so the real script logic is tested - not just the Python around it."""
import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

os.environ.setdefault("CREATIVE_MCP_DATA", tempfile.mkdtemp())

import pytest  # noqa: E402

from creative_mcp import config  # noqa: E402
from creative_mcp.apps.premiere import effects, tools  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
HARNESS = Path(__file__).parent / "fake_premiere.js"

BLUR_PARAMS = [{"displayName": "Blurriness", "value": 0},
               {"displayName": "Blur Dimensions", "value": 1}]
STATE = {
    "sequence": "Main Edit",
    "effects": {"video": ["Gaussian Blur", "Lumetri Color", "Crop"], "audio": ["DeNoise", "Reverb"]},
    "params": {"Gaussian Blur": BLUR_PARAMS},
    "tracks": {
        "video": [[  # V1: clip, GAP, clip, clip  -> clip numbers 1, 2, 3
            {"name": "intro.mp4", "start": 0, "end": 5, "components": [
                {"displayName": "Motion", "properties": [{"displayName": "Scale", "value": 100}]}]},
            {"gap": True},
            {"name": "interview.mp4", "start": 8, "end": 20, "components": []},
            {"name": "outro.mp4", "start": 20, "end": 25, "components": []},
        ]],
        "audio": [[{"name": "voice.wav", "start": 0, "end": 25, "components": []}]],
    },
}


def run_fake(code: str, state: dict | None = None) -> dict:
    """Run a script exactly as the bridge would (wrapped), inside the fake Premiere."""
    p = subprocess.run(["node", str(HARNESS)], capture_output=True, encoding="utf-8", timeout=30,
                       input=json.dumps({"code": tools.wrap_script(code),
                                         "state": copy.deepcopy(state or STATE)}))
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


@pytest.fixture
def premiere(monkeypatch):
    """Send the tools' scripts to the fake Premiere instead of the real bridge."""
    box = {"state": copy.deepcopy(STATE), "scripts": []}

    def fake_run(code, timeout=None):
        box["scripts"].append(code)
        out = run_fake(code, box["state"])
        box["state"] = out["state"]
        box["pwned"] = out["pwned"]
        text = out["result"]
        return {"status": "script_error" if text.startswith("ERROR:") else "ok", "result": text}

    monkeypatch.setattr(effects, "_run", fake_run)
    monkeypatch.setattr(effects, "backup_open_project", lambda label: "backup/path.prproj")
    monkeypatch.setattr(config, "CONFIRM_MODE", "token")
    return box


def approve(tool, **kw):
    """First call -> confirmation_required; repeat with the token (as Claude does)."""
    first = tool(**kw)
    assert first["status"] == "confirmation_required"
    return tool(**kw, confirm_token=first["confirm_token"])


# ---------- read-only ----------
def test_list_effects_with_search(premiere):
    r = effects.premiere_list_effects("video", search="BLUR")
    assert r["status"] == "ok" and r["effects"] == ["Gaussian Blur"]
    assert effects.premiere_list_effects("audio")["effects"] == ["DeNoise", "Reverb"]


def test_list_clips_numbers_clips_and_skips_gaps(premiere):
    r = effects.premiere_list_clips()
    assert r["sequence"] == "Main Edit" and r["count"] == 4
    v1 = [(c["clip"], c["name"]) for c in r["clips"] if c["kind"] == "video"]
    assert v1 == [(1, "intro.mp4"), (2, "interview.mp4"), (3, "outro.mp4")]
    assert r["clips"][0]["effects"] == ["Motion"]


def test_no_open_sequence_is_a_clear_error(premiere):
    premiere["state"]["sequence"] = None
    r = effects.premiere_list_clips()
    assert r["status"] == "script_error" and "open a sequence" in r["message"]


# ---------- add effect ----------
def test_add_effect_needs_confirmation_and_changes_nothing_before(premiere):
    r = effects.premiere_add_effect("Gaussian Blur", clips=[2])
    assert r["status"] == "confirmation_required" and premiere["scripts"] == []


def test_add_effect_to_one_clip_after_a_gap(premiere):
    r = approve(effects.premiere_add_effect, effect_name="Gaussian Blur", clips=[2])
    assert r["status"] == "ok" and r["applied_to"] == ["2: interview.mp4"]
    v1 = premiere["state"]["tracks"]["video"][0]
    assert [c["displayName"] for c in v1[2]["components"]] == ["Gaussian Blur"]  # interview
    assert v1[3]["components"] == []  # outro untouched


def test_add_effect_to_all_clips_of_a_track(premiere):
    r = approve(effects.premiere_add_effect, effect_name="Lumetri Color")
    assert len(r["applied_to"]) == 3


def test_add_audio_effect(premiere):
    r = approve(effects.premiere_add_effect, effect_name="DeNoise", kind="audio", track=1)
    assert r["applied_to"] == ["1: voice.wav"]


@pytest.mark.parametrize("kw, message", [
    ({"effect_name": "Glitter"}, 'No video effect named "Glitter"'),
    ({"effect_name": "Crop", "track": 4}, "Track 4 does not exist"),
    ({"effect_name": "Crop", "clips": [9]}, "No matching clips on track 1 (it has 3 clips)"),
])
def test_add_effect_errors_are_clear(premiere, kw, message):
    r = approve(effects.premiere_add_effect, **kw)
    assert r["status"] == "script_error" and message in r["message"]


# ---------- set parameter ----------
def test_set_parameter_after_adding_effect(premiere):
    approve(effects.premiere_add_effect, effect_name="Gaussian Blur", clips=[2])
    r = approve(effects.premiere_set_effect_parameter, track=1, clip=2,
                effect_name="Gaussian Blur", parameter="Blurriness", value=30)
    assert r["status"] == "ok" and r["changed"] == "from 0 to 30"


def test_wrong_parameter_name_lists_the_real_ones(premiere):
    approve(effects.premiere_add_effect, effect_name="Gaussian Blur", clips=[1])
    r = approve(effects.premiere_set_effect_parameter, track=1, clip=1,
                effect_name="Gaussian Blur", parameter="Amount", value=5)
    assert "Parameters: Blurriness, Blur Dimensions" in r["message"]


def test_keyframed_parameter_is_not_changed(premiere):
    premiere["state"]["params"]["Gaussian Blur"] = [{"displayName": "Blurriness", "value": 0,
                                                    "keyframed": True}]
    approve(effects.premiere_add_effect, effect_name="Gaussian Blur", clips=[1])
    r = approve(effects.premiere_set_effect_parameter, track=1, clip=1,
                effect_name="Gaussian Blur", parameter="Blurriness", value=5)
    assert "keyframes" in r["message"]


def test_effect_missing_on_clip(premiere):
    r = approve(effects.premiere_set_effect_parameter, track=1, clip=3,
                effect_name="Gaussian Blur", parameter="Blurriness", value=5)
    assert 'is not on this clip' in r["message"]


# ---------- security ----------
@pytest.mark.parametrize("evil", [
    "x'; pwned=true; var z='",     # proven to work against naive '...' string building
    'x"; pwned=true; var z="',     # same, for "..." strings
    "x'); pwned=true; ('",
    'x"); pwned=true; ("',
    "x\\\"); pwned=true; //",
    "x pwned=true;",          # line separator: a newline inside JS strings in old engines
    "</script>\"+(pwned=true)+\"",
])
def test_names_can_never_run_as_code(premiere, evil):
    approve(effects.premiere_add_effect, effect_name=evil)
    approve(effects.premiere_set_effect_parameter, track=1, clip=1, effect_name="Motion",
            parameter=evil, value=1)
    assert premiere["pwned"] is False


def test_scripts_are_old_javascript_es3():
    """ExtendScript is ES3: these modern features would be a syntax error inside Premiere."""
    scripts = [effects.build_add_effect_script("video", "Crop", 1, None),
               effects.build_set_parameter_script("audio", 1, 1, "DeNoise", "Amount", 1.5)]
    for s in scripts:
        assert not re.search(r"\b(let|const|class)\s|=>|`|\.indexOf\(\s*\w+\s*\)\s*[<>!=]", s), s


def test_kind_must_be_video_or_audio():
    with pytest.raises(ValueError):
        effects.build_add_effect_script("video');pwned=1;('", "Crop", 1, None)


# ---------- bridge fixes ----------
def test_script_ending_in_a_line_comment_still_runs():
    assert run_fake("return 'ok'; // done")["result"] == "ok"


def test_syntax_error_is_reported_as_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "BRIDGE_DIR", tmp_path)

    def panel_answers(*_a):  # pretend the panel ran the job and Premiere could not parse it
        for job in tmp_path.glob("job_*.jsx"):
            (tmp_path / job.name.replace("job_", "result_").replace(".jsx", ".txt")).write_text(
                tools.EVALSCRIPT_SYNTAX_ERROR)
    monkeypatch.setattr(tools, "_cleanup_stale_results", lambda: None)
    real_sleep = tools.time.sleep
    monkeypatch.setattr(tools.time, "sleep", lambda s: (panel_answers(), real_sleep(0.01)))
    r = tools._run("let x = 1;", timeout=2)
    assert r["status"] == "script_error" and "syntax error" in r["message"]


def test_effect_tools_are_registered():
    import asyncio
    from creative_mcp import server
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"premiere_list_effects", "premiere_list_clips", "premiere_add_effect",
            "premiere_set_effect_parameter"} <= names
