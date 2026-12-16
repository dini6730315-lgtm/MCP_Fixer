"""App plugin: Premiere effects - list, add, and adjust video/audio effects on timeline clips.

How it works: each tool builds a small ExtendScript program and sends it through the signed
bridge (tools._run). Two Premiere scripting APIs are used:
  * the official DOM (app.project...): read clips and their effects, change effect parameters;
  * the QE DOM (qe.project...): the only way to ADD an effect. It is undocumented but long-used
    by Adobe panels. Its track items include gaps ("Empty"), so clips are counted while
    skipping gaps - the same numbering as the official DOM and as list_clips.

Numbering follows Premiere's UI: track 1 = V1/A1, clip 1 = the first clip on that track.

Security: names typed by the user/model (effect, parameter) are inserted into the script ONLY
as JSON string literals (json.dumps, ASCII-escaped), which are valid ExtendScript strings. So
a name like  x'); app.quit(); ('  stays a harmless string and is never run as code.

Changing tools ask for confirmation and back up the project file first. Every change can also
be undone in Premiere with Edit > Undo.
"""
import json
from typing import Annotated, Literal

from pydantic import Field

from ... import safety
from ...schemas import ConfirmToken
from ...util import cap_list
from .tools import _run, backup_open_project

US, RS = "\x1f", "\x1e"  # field / record separators: never appear in clip or effect names
MAX_EFFECTS_LISTED = 200
MAX_CLIPS_LISTED = 500

Kind = Annotated[Literal["video", "audio"], Field(description="'video' or 'audio'.")]
Track = Annotated[int, Field(ge=1, le=99, description="Track number as in Premiere: 1 = V1 (or A1).")]
ClipNumber = Annotated[int, Field(ge=1, le=10_000, description="Clip number on the track, from "
                                  "premiere_list_clips (1 = first clip).")]
EffectName = Annotated[str, Field(min_length=1, max_length=120, description="Exact effect name "
                                  "from premiere_list_effects, e.g. 'Gaussian Blur'.")]


def _check_kind(kind: str) -> None:
    """`kind` is also written into the script, so it must be exactly one of the two values."""
    if kind not in ("video", "audio"):
        raise ValueError(f"kind must be 'video' or 'audio', not {kind!r}")


def js(value) -> str:
    """A Python value as a safe ExtendScript literal (strings are escaped, never code)."""
    return json.dumps(value, ensure_ascii=True)


# Shared ExtendScript helpers (old JavaScript, ES3: no let/const/arrow functions/Array.indexOf).
_PRELUDE = f"""
var US={js(US)}, RS={js(RS)};
function cfSeq(){{var s=app.project.activeSequence;
  if(!s){{throw new Error('No active sequence: open a sequence in the timeline first.');}}return s;}}
function cfHas(list,n){{for(var i=0;i<list.length;i++){{if(list[i]===n){{return true;}}}}return false;}}
"""


def _fail(r: dict) -> dict | None:
    """The bridge answer as an error dict, or None if it succeeded."""
    if r.get("status") == "ok":
        return None
    msg = r.get("message") or r.get("result", "").removeprefix("ERROR: ").removeprefix("Error: ")
    return {**r, "message": msg}


# ---------- read-only ----------
def premiere_list_effects(kind: Kind = "video",
                          search: Annotated[str, Field(max_length=60, description=
                                            "Optional text to filter names, e.g. 'blur'.")] = "") -> dict:
    """Names of the video or audio effects installed in Premiere (built-in and plug-ins), to use
    with premiere_add_effect. Optional `search` filters by name (case-insensitive)."""
    getter = "getVideoEffectList" if kind == "video" else "getAudioEffectList"
    r = _run(_PRELUDE + f"app.enableQE();var l=qe.project.{getter}(),o=[];"
             "for(var i=0;i<l.length;i++){o.push(String(l[i]));}return o.join(RS);")
    if err := _fail(r):
        return err
    names = sorted({n for n in r["result"].split(RS) if n.strip()}, key=str.lower)
    if search:
        names = [n for n in names if search.lower() in n.lower()]
    shown, truncated = cap_list(names, MAX_EFFECTS_LISTED)
    return {"status": "ok", "kind": kind, "count": len(names), "truncated": truncated,
            "effects": shown}


def premiere_list_clips() -> dict:
    """The clips on the timeline of the active sequence: kind, track, clip number, name, start/end
    (seconds) and the effects already on each clip. Use the track and clip numbers with
    premiere_add_effect and premiere_set_effect_parameter."""
    r = _run(_PRELUDE + """
var s=cfSeq(),out=[];
function dump(tracks,kind){for(var t=0;t<tracks.numTracks;t++){var cl=tracks[t].clips;
  for(var c=0;c<cl.numItems;c++){var k=cl[c],fx=[];
    for(var i=0;i<k.components.numItems;i++){fx.push(k.components[i].displayName);}
    out.push([kind,t+1,c+1,k.name,k.start.seconds,k.end.seconds,fx.join(', ')].join(US));}}}
dump(s.videoTracks,'video');dump(s.audioTracks,'audio');
return s.name+RS+out.join(RS);""")
    if err := _fail(r):
        return err
    sequence, *rows = r["result"].split(RS)
    clips = []
    for row in rows:
        f = row.split(US)
        if len(f) != 7:
            continue
        clips.append({"kind": f[0], "track": int(f[1]), "clip": int(f[2]), "name": f[3],
                      "start": round(float(f[4]), 2), "end": round(float(f[5]), 2),
                      "effects": [e for e in f[6].split(", ") if e]})
    shown, truncated = cap_list(clips, MAX_CLIPS_LISTED)
    return {"status": "ok", "sequence": sequence, "count": len(clips), "truncated": truncated,
            "clips": shown}


# ---------- changes (confirmation + backup) ----------
def build_add_effect_script(kind: str, effect_name: str, track: int, clips: list[int] | None) -> str:
    """The ExtendScript that adds one effect to some (or all) clips of one track."""
    _check_kind(kind)
    getter = "getVideoEffectByName" if kind == "video" else "getAudioEffectByName"
    track_at, count, add = (("getVideoTrackAt", "numVideoTracks", "addVideoEffect") if kind == "video"
                            else ("getAudioTrackAt", "numAudioTracks", "addAudioEffect"))
    return _PRELUDE + f"""
cfSeq();app.enableQE();
var name={js(effect_name)},track={js(track)},wanted={js(clips)};
var q=qe.project.getActiveSequence();
var fx=qe.project.{getter}(name);
if(!fx){{throw new Error('No {kind} effect named "'+name+'". Use premiere_list_effects.');}}
if(track>q.{count}){{throw new Error('Track '+track+' does not exist (the sequence has '+q.{count}+').');}}
var tr=q.{track_at}(track-1),n=0,done=[];
for(var i=0;i<tr.numItems;i++){{var it=tr.getItemAt(i);
  if(!it||it.type=='Empty'){{continue;}}
  n++;
  if(wanted===null||cfHas(wanted,n)){{it.{add}(fx);done.push(n+': '+it.name);}}}}
if(!done.length){{throw new Error('No matching clips on track '+track+' (it has '+n+' clips).');}}
return done.join(RS);"""


def premiere_add_effect(
        effect_name: EffectName, kind: Kind = "video", track: Track = 1,
        clips: Annotated[list[Annotated[int, Field(ge=1, le=10_000)]] | None, Field(
            max_length=500, description="Clip numbers on the track (from premiere_list_clips). "
                                        "Empty = ALL clips on the track.")] = None,
        confirm_token: ConfirmToken = None) -> dict:
    """Add a video or audio effect (e.g. 'Gaussian Blur', 'Lumetri Color', 'DeNoise') to clips on
    one track of the active sequence. Needs confirmation; the project file is backed up first,
    and Edit > Undo in Premiere also reverts it. Find names with premiere_list_effects and clip
    numbers with premiere_list_clips."""
    clips = sorted(set(clips)) if clips else None
    plan = {"effect": effect_name, "kind": kind, "track": f"{'V' if kind == 'video' else 'A'}{track}",
            "clips": clips or "ALL clips on the track"}
    ok, resp = safety.require_confirmation("premiere_add_effect", plan, confirm_token)
    if not ok:
        return resp
    backup = backup_open_project("pre-effect")
    r = _run(build_add_effect_script(kind, effect_name, track, clips))
    if err := _fail(r):
        return {**err, "backup": backup}
    done = r["result"].split(RS)
    safety.audit("premiere_add_effect", **plan, applied=len(done))
    return {"status": "ok", "effect": effect_name, "applied_to": done, "backup": backup,
            "undo": "Edit > Undo in Premiere, or restore_backup with the backup above."}


def build_set_parameter_script(kind: str, track: int, clip: int, effect_name: str,
                               parameter: str, value: float) -> str:
    """The ExtendScript that sets one (non-keyframed) parameter of an effect on one clip."""
    _check_kind(kind)
    tracks = "videoTracks" if kind == "video" else "audioTracks"
    return _PRELUDE + f"""
var s=cfSeq(),track={js(track)},clip={js(clip)},effect={js(effect_name)},param={js(parameter)};
var value={js(value)};
var tr=s.{tracks};
if(track>tr.numTracks){{throw new Error('Track '+track+' does not exist.');}}
var cl=tr[track-1].clips;
if(clip>cl.numItems){{throw new Error('Clip '+clip+' does not exist (track has '+cl.numItems+').');}}
var k=cl[clip-1],comp=null,have=[];
for(var i=k.components.numItems-1;i>=0;i--){{var c=k.components[i];have.push(c.displayName);
  if(!comp&&c.displayName==effect){{comp=c;}}}}
if(!comp){{throw new Error('Effect "'+effect+'" is not on this clip. It has: '+have.join(', '));}}
var p=null,names=[];
for(var j=0;j<comp.properties.numItems;j++){{var pr=comp.properties[j];names.push(pr.displayName);
  if(!p&&pr.displayName==param){{p=pr;}}}}
if(!p){{throw new Error('No parameter "'+param+'". Parameters: '+names.join(', '));}}
if(p.isTimeVarying()){{throw new Error('This parameter has keyframes; change it in Premiere.');}}
var before=p.getValue();p.setValue(value,true);
return 'from '+before+' to '+p.getValue();"""


def premiere_set_effect_parameter(
        track: Track, clip: ClipNumber, effect_name: EffectName,
        parameter: Annotated[str, Field(min_length=1, max_length=120, description=
                                        "Exact parameter name as shown in Effect Controls, e.g. 'Blurriness'.")],
        value: Annotated[float, Field(ge=-1_000_000, le=1_000_000, description="New numeric value.")],
        kind: Kind = "video", confirm_token: ConfirmToken = None) -> dict:
    """Change one numeric setting of an effect on one clip, e.g. Gaussian Blur > Blurriness = 30.
    If the name is wrong, the answer lists the real parameter names. Needs confirmation; the
    project is backed up first. Parameters with keyframes are not changed."""
    plan = {"clip": f"{'V' if kind == 'video' else 'A'}{track} clip {clip}", "effect": effect_name,
            "parameter": parameter, "value": value}
    ok, resp = safety.require_confirmation("premiere_set_effect_parameter", plan, confirm_token)
    if not ok:
        return resp
    backup = backup_open_project("pre-effect-param")
    r = _run(build_set_parameter_script(kind, track, clip, effect_name, parameter, value))
    if err := _fail(r):
        return {**err, "backup": backup}
    safety.audit("premiere_set_effect_parameter", **plan)
    return {"status": "ok", **plan, "changed": r["result"], "backup": backup}
