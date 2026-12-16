"""Layer 1: crash analysis - WHICH module crashed the app, and is it always the same one?

Most Premiere/Cubase crashes are not caused by the app itself but by something loaded into it:
a plug-in (VST, codec, effect), a GPU driver, or a helper DLL. This module finds that culprit
from two read-only sources:

1. Minidump files (.dmp). We parse the Windows minidump format ourselves (no dependency):
   * the EXCEPTION stream says what went wrong (e.g. ACCESS_VIOLATION) and at which address,
   * the MODULE LIST says which DLL was loaded at that address (name, path, version),
   * if the crash surfaced inside Windows itself (ntdll/KernelBase only *report* errors raised
     elsewhere), we scan the crashing thread's stack for return addresses that point into
     non-Windows modules: those are the most likely real culprits ("suspects").
   Only the few small parts we need are read (seek + read), so multi-GB full dumps are fine.

2. The Windows event log. Windows writes event 1000 ("Application Error") for EVERY crash, with
   the faulting module, even when no .dmp file was saved (and by default none is saved). We read
   the event's structured fields, not its text, so it works on any Windows display language.

Everything here is read-only. File contents are data: module names come from the dump.
"""
import json
import struct
import time
from collections import Counter
from pathlib import Path

from ..config import get_app
from ..diagnostics.processes import name_matches
from ..schemas import AppKey, Days, OptionalFilePath
from ..util import expand_globs, human, run_ps

# ---------- minidump format constants (from Windows' minidumpapiset.h) ----------
MDMP_SIGNATURE = 0x504D444D  # "MDMP"
THREAD_LIST_STREAM, MODULE_LIST_STREAM, EXCEPTION_STREAM = 3, 4, 6
VS_FIXEDFILEINFO_SIGNATURE = 0xFEEF04BD
MODULE_SIZE = 108  # sizeof(MINIDUMP_MODULE)
THREAD_SIZE = 48   # sizeof(MINIDUMP_THREAD)

# Safety limits: a damaged or hostile file must not make us read gigabytes or loop forever.
MAX_STREAMS = 1000
MAX_MODULES = 5000
MAX_THREADS = 10000
MAX_STACK_BYTES = 1024 * 1024
MAX_NAME_BYTES = 4096
MAX_DUMPS_IN_SUMMARY = 20
MAX_EVENTS = 200

EXCEPTION_CODES = {
    0xC0000005: ("ACCESS_VIOLATION", "Code read or wrote memory it does not own (the most common crash)."),
    0xC0000409: ("STACK_BUFFER_OVERRUN", "Code detected memory corruption and stopped itself (fail-fast)."),
    0xC00000FD: ("STACK_OVERFLOW", "Endless recursion or a huge stack allocation."),
    0xC0000374: ("HEAP_CORRUPTION", "Memory was corrupted earlier; the crash shows where it was noticed."),
    0xE06D7363: ("CPP_EXCEPTION", "An unhandled C++ exception (thrown by code, never caught)."),
    0x80000003: ("BREAKPOINT", "Code hit a debug breakpoint / assertion."),
    0xC000001D: ("ILLEGAL_INSTRUCTION", "CPU instruction not supported (old CPU, or code built for newer CPUs)."),
    0xC0000094: ("INTEGER_DIVIDE_BY_ZERO", "Integer division by zero."),
    0xC0000096: ("PRIVILEGED_INSTRUCTION", "Code ran an instruction only the OS may run."),
    0xC0000420: ("ASSERTION_FAILURE", "An internal consistency check failed."),
    0xC0000602: ("FAIL_FAST", "Code stopped itself on purpose after detecting a fatal problem."),
    0xC0000006: ("IN_PAGE_ERROR", "Could not read code/data from disk (failing disk, network drive, or USB unplugged)."),
    0xC0000017: ("NO_MEMORY", "Out of memory."),
    0xE0434352: ("DOTNET_EXCEPTION", "An unhandled .NET exception (in a .NET plug-in or helper)."),
    0x40000015: ("FATAL_APP_EXIT", "The program aborted itself (abort() was called)."),
    0xC0000135: ("DLL_NOT_FOUND", "A required DLL is missing: reinstall the app or the plug-in."),
    0xC0000142: ("DLL_INIT_FAILED", "A DLL failed to start: often a broken install or security software."),
}

# Windows modules that usually only REPORT an error raised elsewhere.
WINDOWS_MODULES = {
    "ntdll.dll", "kernelbase.dll", "kernel32.dll", "ucrtbase.dll", "msvcrt.dll", "user32.dll",
    "win32u.dll", "gdi32.dll", "gdi32full.dll", "combase.dll", "rpcrt4.dll", "ole32.dll",
    "sechost.dll", "advapi32.dll", "shell32.dll", "msvcp140.dll", "vcruntime140.dll",
    "vcruntime140_1.dll", "concrt140.dll", "msvcp_win.dll",
}
GPU_VENDORS = [("nv", "NVIDIA"), ("amd", "AMD"), ("ati", "AMD"), ("igd", "Intel"), ("ig", "Intel")]


class DumpError(ValueError):
    """The file is not a readable minidump (wrong format, truncated or damaged)."""


# ---------- classification ----------
def gpu_vendor(name: str) -> str:
    n = name.lower()
    return next((v for prefix, v in GPU_VENDORS if n.startswith(prefix)), "")


def classify(path: str, app_dir: str = "", company: str = "") -> str:
    """'gpu_driver' | 'windows' | 'app' (the app's own install folder) | 'third_party'.
    `company` (the file's CompanyName, when known) catches non-Microsoft software that installs
    itself into the Windows folder, e.g. OEM audio services: those are third-party."""
    p = path.replace("/", "\\").lower()
    name = p.rsplit("\\", 1)[-1]
    if "\\driverstore\\" in p or (gpu_vendor(name) and "\\windows\\" in p):
        return "gpu_driver"
    if name in WINDOWS_MODULES or p.startswith(("c:\\windows\\", "\\systemroot\\")):
        if company and "microsoft" not in company.lower():
            return "third_party"
        return "windows"
    if app_dir and p.startswith(app_dir.lower().rstrip("\\") + "\\"):
        return "app"
    return "third_party"


def exception_info(code: int) -> dict:
    """Name and meaning of an exception code. Unknown codes keep their hex value as the name,
    so no information is lost (search the code online to learn more)."""
    name, meaning = EXCEPTION_CODES.get(code, (f"0x{code:08X}", "Not in the built-in list."))
    return {"code": f"0x{code:08X}", "name": name, "meaning": meaning}


# ---------- minidump parser ----------
class _Reader:
    """Bounds-checked reads at absolute offsets (RVAs) of an open file."""

    def __init__(self, f, size: int):
        self.f, self.size = f, size

    def read(self, rva: int, n: int) -> bytes:
        if rva < 0 or n < 0 or rva + n > self.size:
            raise DumpError(f"damaged file: read of {n} bytes at offset {rva} is past the end")
        self.f.seek(rva)
        return self.f.read(n)

    def unpack(self, fmt: str, rva: int) -> tuple:
        return struct.unpack(fmt, self.read(rva, struct.calcsize(fmt)))

    def string(self, rva: int) -> str:
        """MINIDUMP_STRING: uint32 byte length, then UTF-16LE text."""
        (length,) = self.unpack("<I", rva)
        return self.read(rva + 4, min(length, MAX_NAME_BYTES) & ~1).decode("utf-16-le", errors="replace")


def _version(r: _Reader, module_rva: int) -> str:
    sig, _struc, ms, ls = r.unpack("<IIII", module_rva + 24)  # VS_FIXEDFILEINFO starts at +24
    if sig != VS_FIXEDFILEINFO_SIGNATURE:
        return ""
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"


def parse_minidump(path: Path) -> dict:
    """Read the parts of a minidump needed to find the crashing module. Raises DumpError."""
    path = Path(path)
    with open(path, "rb") as f:
        r = _Reader(f, path.stat().st_size)
        sig, _ver, n_streams, dir_rva, _chk, stamp, _flags = r.unpack("<IIIIIIQ", 0)
        if sig != MDMP_SIGNATURE:
            raise DumpError("not a minidump file (missing MDMP signature)")
        if n_streams == 0:
            raise DumpError("empty minidump (no data streams): the crash was not fully written")
        streams: dict[int, tuple[int, int]] = {}
        for i in range(min(n_streams, MAX_STREAMS)):
            kind, size, rva = r.unpack("<III", dir_rva + 12 * i)
            streams.setdefault(kind, (size, rva))

        modules = []
        if MODULE_LIST_STREAM in streams:
            _size, rva = streams[MODULE_LIST_STREAM]
            (count,) = r.unpack("<I", rva)
            for i in range(min(count, MAX_MODULES)):
                m = rva + 4 + MODULE_SIZE * i
                base, size, _chk, _stamp, name_rva = r.unpack("<QIIII", m)
                full = r.string(name_rva)
                modules.append({"name": full.replace("/", "\\").rsplit("\\", 1)[-1], "path": full,
                                "base": base, "size": size, "version": _version(r, m)})
        main = modules[0]["path"].replace("/", "\\") if modules else ""  # module 0 = the .exe
        app_dir = main.rsplit("\\", 1)[0] if "\\" in main else ""
        for m in modules:
            m["category"] = classify(m["path"], app_dir)

        exc = None
        if EXCEPTION_STREAM in streams:
            _size, rva = streams[EXCEPTION_STREAM]
            thread_id, _align, code, _flags, _rec, address = r.unpack("<IIIIQQ", rva)
            exc = {"thread_id": thread_id, "code": code, "address": address}

        stack = b""
        if exc and THREAD_LIST_STREAM in streams:
            _size, rva = streams[THREAD_LIST_STREAM]
            (count,) = r.unpack("<I", rva)
            for i in range(min(count, MAX_THREADS)):
                t = rva + 4 + THREAD_SIZE * i
                (tid,) = r.unpack("<I", t)
                if tid == exc["thread_id"]:
                    _start, stack_size, stack_rva = r.unpack("<QII", t + 24)
                    try:
                        stack = r.read(stack_rva, min(stack_size, MAX_STACK_BYTES))
                    except DumpError:
                        stack = b""  # stack memory not included in this dump: no suspects
                    break

    return {"time": time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp else "",
            "modules": modules, "exception": exc, "stack": stack, "app_dir": app_dir}


def _module_at(modules: list[dict], address: int) -> dict | None:
    return next((m for m in modules if m["base"] <= address < m["base"] + m["size"]), None)


def stack_suspects(modules: list[dict], stack: bytes, limit: int = 5) -> list[dict]:
    """Non-Windows modules that appear as return addresses on the crashing thread's stack,
    nearest to the crash first. A heuristic (no symbols), but it usually names the caller."""
    candidates = [m for m in modules if m["category"] != "windows"]
    found: Counter = Counter()
    order: list[str] = []
    for i in range(0, len(stack) - 7, 8):  # 64-bit apps: 8-byte aligned values
        (value,) = struct.unpack_from("<Q", stack, i)
        m = _module_at(candidates, value)
        if m:
            if m["name"] not in found:
                order.append(m["name"])
            found[m["name"]] += 1
    by_name = {m["name"]: m for m in candidates}
    return [{"module": n, "version": by_name[n]["version"], "category": by_name[n]["category"],
             "hits_on_stack": found[n]} for n in order[:limit]]


# ---------- verdicts ----------
ADVICE = {
    "third_party": "Update it, or disable/remove it and test again.",
    "gpu_driver": "Update the GPU driver (clean install). In Premiere, switching Renderer to "
                  "'Software Only' confirms it.",
    "app": "Update the app; if it continues, reset preferences and clear the cache.",
}


def verdict(category: str, module: str, version: str = "", suspects: list | None = None) -> str:
    v = f" (version {version})" if version else ""
    if category == "third_party":
        return (f"Crash inside the third-party module {module}{v}. This is usually a plug-in, codec "
                "or helper that the app loaded. " + ADVICE["third_party"])
    if category == "gpu_driver":
        vendor = gpu_vendor(module) or "GPU"
        return f"Crash inside the {vendor} graphics driver ({module}{v}). " + ADVICE["gpu_driver"]
    if category == "app":
        tail = (f" The first outside module on the crashing stack is {suspects[0]['module']}: check it."
                if suspects and suspects[0]["category"] != "app" else "")
        return f"Crash inside the app's own code ({module}{v}). " + ADVICE["app"] + tail
    if category == "windows":
        if suspects:
            s = suspects[0]
            return (f"The crash surfaced in Windows ({module}), which usually only reports an error "
                    f"raised elsewhere. Most likely cause: {s['module']} ({s['category']}), the "
                    "nearest non-Windows module on the crashing thread's stack.")
        return (f"The crash surfaced in Windows ({module}); the real cause is not in this data. "
                "Look for a repeating pattern with crash_summary.")
    return ("The crash address is outside every loaded module: often memory corruption or "
            "generated code. Look for a repeating pattern with crash_summary.")


def analyze_dump_file(path: Path) -> dict:
    """Full analysis of one dump file (no app check). Raises DumpError on a bad file."""
    d = parse_minidump(path)
    out: dict = {"file": str(path), "crash_time": d["time"], "loaded_modules": len(d["modules"])}
    if not d["exception"]:
        out.update(culprit=None, category="unknown",
                   verdict="This dump has no exception record (it may be a hang dump, not a crash).")
        return out
    exc = d["exception"]
    fault = _module_at(d["modules"], exc["address"])
    suspects = stack_suspects(d["modules"], d["stack"])
    category = fault["category"] if fault else "unknown"
    culprit = fault
    if category in ("windows", "unknown") and suspects:
        culprit = next((m for m in d["modules"] if m["name"] == suspects[0]["module"]), fault)
    out.update(
        exception=exception_info(exc["code"]),
        faulting_module={"name": fault["name"], "path": fault["path"], "version": fault["version"],
                         "category": fault["category"]} if fault else None,
        stack_suspects=suspects,
        culprit=culprit["name"] if culprit else None,
        category=culprit["category"] if culprit else "unknown",
        verdict=verdict(category, fault["name"] if fault else "", fault["version"] if fault else "",
                        suspects),
    )
    return out


# ---------- event log (works without any .dmp file) ----------
def _event_log_crashes(app: str, days: int) -> tuple[list[dict], str | None]:
    """Event 1000 'Application Error' entries of this app. Reads the event's numbered fields
    (0=app name, 3=module name, 4=module version, 6=exception code, 10=app path,
    11=module path), which are
    the same on every Windows language, unlike the message text."""
    script = (
        f"$s=(Get-Date).AddDays(-{int(days)}); "
        "Get-WinEvent -FilterHashtable @{LogName='Application';ProviderName='Application Error';"
        "Id=1000;StartTime=$s} -ErrorAction SilentlyContinue "
        f"| Select-Object -First {MAX_EVENTS} | ForEach-Object {{ $p=$_.Properties; "
        "[pscustomobject]@{time=$_.TimeCreated.ToString('yyyy-MM-dd HH:mm'); app=[string]$p[0].Value; "
        "module=[string]$p[3].Value; version=[string]$p[4].Value; code=[string]$p[6].Value; "
        "app_path=$(if($p.Count -gt 10){[string]$p[10].Value}else{''}); "
        "path=$(if($p.Count -gt 11){[string]$p[11].Value}else{''}); "
        "company=$(if($p.Count -gt 11 -and $p[11].Value -and (Test-Path -LiteralPath $p[11].Value))"
        "{[string](Get-Item -LiteralPath $p[11].Value).VersionInfo.CompanyName}else{''})} } | ConvertTo-Json -Compress"
    )
    r = run_ps(script, timeout=None)
    if r["returncode"] != 0 and not r["stdout"]:
        return [], r["stderr"] or None
    return parse_event_json(r["stdout"], get_app(app)["process_names"]), None


def parse_event_json(text: str, process_names: list[str]) -> list[dict]:
    """Turn the PowerShell JSON into crash records of this app (pure function: easy to test)."""
    if not text.strip():
        return []
    data = json.loads(text)
    rows = data if isinstance(data, list) else [data]  # one event -> a single object, not a list
    out = []
    for row in rows:
        if not name_matches(row.get("app", ""), process_names):
            continue
        raw = str(row.get("code", "")).lower().removeprefix("0x")
        try:
            code = int(raw, 16)
        except ValueError:
            code = 0
        module = row.get("module", "") or "unknown"
        app_path = (row.get("app_path") or "").replace("/", "\\")
        app_dir = app_path.rsplit("\\", 1)[0] if "\\" in app_path else ""
        # Windows writes "unknown" when the crash address is outside every loaded module.
        category = ("unknown" if module.lower() == "unknown"
                    else classify(row.get("path") or module, app_dir, row.get("company") or ""))
        out.append({"source": "event_log", "time": row.get("time", ""), "culprit": module,
                    "version": row.get("version", ""), "category": category,
                    "company": row.get("company") or "",
                    "exception": exception_info(code)["name"] if code else ""})
    return out


def _minutes(stamp: str) -> int | None:
    try:
        return int(time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M")) // 60)
    except (ValueError, OverflowError):
        return None


def drop_duplicates(events: list[dict], dump_crashes: list[dict], window_minutes: int = 2) -> list[dict]:
    """Windows logs an event for every crash, including those that also left a dump. Keep only
    events with no dump within `window_minutes`, so one crash is never counted twice."""
    dump_minutes = [m for m in (_minutes(c["time"]) for c in dump_crashes) if m is not None]
    out = []
    for e in events:
        m = _minutes(e["time"])
        if m is None or all(abs(m - d) > window_minutes for d in dump_minutes):
            out.append(e)
    return out


# ---------- tools ----------
def _app_dumps(app: str, days: int | None = None) -> list[Path]:
    cutoff = time.time() - days * 86400 if days else 0
    files = [p for p in expand_globs(get_app(app)["crash_globs"])
             if p.is_file() and p.suffix.lower() == ".dmp" and p.stat().st_mtime >= cutoff]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def analyze_crash_dump(app: AppKey, dump_file: OptionalFilePath = "") -> dict:
    """Find WHICH module crashed the app, from one crash dump (.dmp): the exception, the faulting
    DLL (name, path, version), whether it is a plug-in, GPU driver, Windows or the app itself, and
    a plain-language verdict with the next step. Empty `dump_file` = the newest dump of the app
    (see find_crash_reports). Read-only. Use crash_summary to see if crashes repeat."""
    dumps = _app_dumps(app)
    if dump_file:
        wanted = Path(dump_file).resolve()
        match = [p for p in dumps if p.resolve() == wanted]
        if not match:
            return {"status": "error", "message": "dump_file is not one of this app's crash dumps "
                    "(see find_crash_reports). Only those can be analyzed."}
        target = match[0]
    elif dumps:
        target = dumps[0]
    else:
        return {"status": "error", "message": f"No crash dumps found for '{app}'. Use crash_summary: "
                "it also reads the Windows event log, which records crashes without dump files."}
    try:
        return {"status": "ok", "size": human(target.stat().st_size), **analyze_dump_file(target)}
    except (DumpError, struct.error, OSError) as e:
        return {"status": "error", "file": str(target), "message": f"Could not read the dump: {e}"}


def crash_summary(app: AppKey, days: Days = 30, include_event_log: bool = True) -> dict:
    """Look at ALL recent crashes of the app and rank the culprits: "4 of 5 crashes were in
    X.dll" turns a vague "it keeps crashing" into one concrete thing to update or remove.
    Combines crash dumps (up to 20 newest) with the Windows event log (which records every crash,
    even without a dump). Read-only."""
    days = max(1, min(int(days), 365))
    crashes: list[dict] = []
    unreadable = 0
    for p in _app_dumps(app, days)[:MAX_DUMPS_IN_SUMMARY]:
        try:
            a = analyze_dump_file(p)
        except (DumpError, struct.error, OSError):
            unreadable += 1
            continue
        crashes.append({"source": "dump", "time": a["crash_time"], "culprit": a["culprit"] or "unknown",
                        "category": a["category"], "exception": (a.get("exception") or {}).get("name", "")})
    event_error = None
    if include_event_log:
        events, event_error = _event_log_crashes(app, days)
        crashes += drop_duplicates(events, crashes)

    if not crashes:
        return {"app": app, "days": days, "crashes": 0, "unreadable_dumps": unreadable,
                "event_log_error": event_error,
                "verdict": f"No crashes of {app} recorded in the last {days} days."}

    counts = Counter(c["culprit"] for c in crashes)
    category = {c["culprit"]: c["category"] for c in crashes}
    ranking = [{"module": m, "crashes": n, "category": category[m]} for m, n in counts.most_common(10)]
    top = ranking[0]
    share = top["crashes"] / len(crashes)
    if len(crashes) >= 2 and share >= 0.5 and top["category"] != "windows":
        text = (f"{top['crashes']} of {len(crashes)} crashes were in {top['module']} "
                f"({top['category'].replace('_', ' ')}). That is the main suspect. "
                + ADVICE.get(top["category"], ""))
    elif top["category"] == "windows":
        text = (f"Most crashes surfaced in Windows ({top['module']}), which only reports errors raised "
                "elsewhere. Analyze a dump with analyze_crash_dump to see the stack suspects.")
    else:
        text = "No single module explains most crashes: look at memory, disk and drivers (diagnose)."
    return {"app": app, "days": days, "crashes": len(crashes), "ranking": ranking,
            "latest": sorted(crashes, key=lambda c: c["time"], reverse=True)[:10],
            "unreadable_dumps": unreadable, "event_log_error": event_error, "verdict": text}
