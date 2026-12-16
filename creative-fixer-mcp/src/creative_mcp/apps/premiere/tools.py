"""App plugin: Premiere Pro control through a file-based bridge.

Python writes job_<id>.jsx into BRIDGE_DIR; the CEP panel in premiere_panel/ (installed
into Premiere) polls that folder, runs the script inside Premiere's ExtendScript engine
and writes result_<id>.txt. Scripts MUST `return` a string.

Both sides write to a temporary name and then rename, so neither ever reads a half-written file.

Every job is signed (HMAC-SHA256) with a random key kept in config.BRIDGE_KEY_FILE. The panel
runs only jobs with a valid signature, so a file that some other program drops into the bridge
folder is never executed inside Premiere.
"""
import hashlib
import hmac
import os
import secrets
import time
import uuid
from pathlib import Path
from typing import Annotated

from pydantic import Field

from ... import config, safety
from ...schemas import ConfirmToken


MAX_SCRIPT_CHARS = 20_000  # the panel also refuses job files above 200 KB
STALE_RESULT_SECONDS = 600  # results nobody collected (after a timeout) are deleted after this
EVALSCRIPT_SYNTAX_ERROR = "EvalScript error."  # what CEP returns when a script does not parse


def bridge_key() -> bytes:
    """The bridge signing key; created (random, 32 bytes) on first use."""
    f = config.BRIDGE_KEY_FILE
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_hex(32), encoding="ascii")
    return bytes.fromhex(f.read_text(encoding="ascii").strip())


def sign_job(body: str) -> bytes:
    """Job file content: '//cf-sig:<hmac>' line + body, as exact UTF-8 bytes (no newline
    translation, so the panel hashes the very same bytes)."""
    data = body.encode("utf-8")
    sig = hmac.new(bridge_key(), data, hashlib.sha256).hexdigest()
    return f"//cf-sig:{sig}\n".encode("ascii") + data


def _cleanup_stale_results() -> None:
    """Delete result files nobody will read: when `_run` gives up (timeout) while Premiere is
    still running the job, its result arrives later and would otherwise stay forever."""
    cutoff = time.time() - STALE_RESULT_SECONDS
    for f in config.BRIDGE_DIR.glob("result_*.txt"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def wrap_script(code: str) -> str:
    """The exact text Premiere runs: the code inside a function (so it can `return`) and a
    try/catch (so a runtime error comes back as 'ERROR: ...' instead of nothing).
    The code goes on its own lines: a final `// comment` must not swallow the closing `}`."""
    return f"(function(){{try{{\n{code}\n}}catch(e){{return 'ERROR: '+e;}}}})()"


def _run(code: str, timeout: float | None = None) -> dict:
    """Send one signed job to the Premiere panel and wait for its result.
    `timeout` defaults to config.BRIDGE_TIMEOUT. On timeout the job is withdrawn (if Premiere
    has not taken it yet) and a clear status=timeout answer is returned."""
    timeout = timeout or config.BRIDGE_TIMEOUT
    config.BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_results()
    job = uuid.uuid4().hex[:10]
    wrapped = wrap_script(code)
    tmp = config.BRIDGE_DIR / f"job_{job}.jsx.tmp"  # the panel ignores *.tmp
    tmp.write_bytes(sign_job(wrapped))
    os.replace(tmp, config.BRIDGE_DIR / f"job_{job}.jsx")  # atomic: panel sees all or nothing
    res = config.BRIDGE_DIR / f"result_{job}.txt"  # panel renames it into place when complete
    end = time.time() + timeout
    while time.time() < end:
        if res.exists():
            try:
                text = res.read_text(encoding="utf-8", errors="replace")
            except PermissionError:  # still being renamed / scanned; try again
                time.sleep(0.1)
                continue
            res.unlink(missing_ok=True)
            if text.strip() == EVALSCRIPT_SYNTAX_ERROR:  # the script did not even parse
                return {"status": "script_error", "result": text,
                        "message": "Premiere could not parse the script (syntax error). "
                                   "ExtendScript is old JavaScript (ES3): no let/const/arrow functions."}
            ok = not text.startswith("ERROR:")
            return {"status": "ok" if ok else "script_error", "result": text}
        time.sleep(0.2)
    # Withdraw the job. If the file is already gone, the panel took it (it deletes the file
    # when it takes a job). One unlink call decides both, so there is no check-then-act race.
    try:
        (config.BRIDGE_DIR / f"job_{job}.jsx").unlink()
        started = False
    except FileNotFoundError:
        started = True
    return {"status": "timeout", "timeout_seconds": timeout,
            "job_started_in_premiere": started,
            "message": ("The panel took the job but no result came within the time limit. "
                        "Premiere may still be running it (or the panel rejected it: see the "
                        "panel's status line). Check before running it again.") if started else
                       ("No answer from Premiere. Is the 'Creative Fixer Bridge' panel open "
                        "(Window > Extensions)? A frozen Premiere also cannot answer. "
                        "The job was withdrawn and will not run.")}


def premiere_bridge_status() -> dict:
    """Check that the Premiere panel is installed and answering."""
    return _run("return 'pong ' + app.version;", timeout=min(6, config.BRIDGE_TIMEOUT))


def premiere_project_info() -> dict:
    """Name, path, version and sequence count of the open Premiere project."""
    return _run(
        "var p=app.project; return 'name='+p.name+'\\npath='+p.path+"
        "'\\nsequences='+p.sequences.numSequences+'\\nversion='+app.version;")


def premiere_list_sequences() -> dict:
    """Names and IDs of all sequences in the open project."""
    return _run(
        "var s=app.project.sequences,o=[];for(var i=0;i<s.numSequences;i++)"
        "{o.push(s[i].name+' | '+s[i].sequenceID);}return o.join('\\n');")


def premiere_list_offline_media() -> dict:
    """Find project items whose media is offline (a common cause of errors)."""
    return _run(
        "var out=[];function walk(it){for(var i=0;i<it.children.numItems;i++){var c=it.children[i];"
        "if(c.type==2){walk(c);}else{try{if(c.isOffline&&c.isOffline()){out.push(c.name);}}catch(e){}}}}"
        "walk(app.project.rootItem);return out.length+' offline\\n'+out.join('\\n');",
        timeout=config.BRIDGE_LONG_TIMEOUT)


def backup_open_project(label: str) -> str | None:
    """Copy the open project's file into the backup area. Returns the backup path, or None
    (no project open, unsaved project, or Premiere not answering)."""
    info = premiere_project_info()
    for line in info.get("result", "").splitlines():
        if line.startswith("path=") and Path(line[5:]).is_file():
            return str(safety.backup_path(Path(line[5:]), label))
    return None


def premiere_save_project(confirm_token: ConfirmToken = None) -> dict:
    """Save the open project. A backup copy of the file on disk is made first."""
    info = premiere_project_info()
    path = ""
    for line in info.get("result", "").splitlines():
        if line.startswith("path="):
            path = line[5:]
    plan = {"action": "save", "project": path}
    ok, resp = safety.require_confirmation("premiere_save_project", plan, confirm_token)
    if not ok:
        return resp
    if path and Path(path).is_file():
        safety.backup_path(Path(path), "pre-save")
    return _run("app.project.save(); return 'saved';")


def premiere_run_script(
        extendscript: Annotated[str, Field(min_length=1, max_length=MAX_SCRIPT_CHARS)],
        confirm_token: ConfirmToken = None,
        timeout_seconds: Annotated[int, Field(ge=5, le=600, description="How long to wait for "
                                    "Premiere (5-600 s). Empty = server default.")] | None = None) -> dict:
    """Run arbitrary ExtendScript in Premiere (must `return` a string). Needs confirmation;
    the project file is backed up first. Returns status ok / script_error / timeout."""
    if len(extendscript) > MAX_SCRIPT_CHARS:
        return {"status": "error",
                "message": f"Script too long ({len(extendscript)} chars, max {MAX_SCRIPT_CHARS})."}
    plan = {"script": extendscript}
    ok, resp = safety.require_confirmation("premiere_run_script", plan, confirm_token)
    if not ok:
        return resp
    backup_open_project("pre-script")
    safety.audit("premiere_run_script", script=extendscript)
    wait = max(5, min(int(timeout_seconds), 600)) if timeout_seconds else config.BRIDGE_LONG_TIMEOUT
    return _run(extendscript, timeout=wait)
