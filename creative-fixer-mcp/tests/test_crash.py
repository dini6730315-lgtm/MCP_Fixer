"""Crash analysis: minidump parser, culprit detection, event log parsing, summary."""
import json
import os
import struct
import tempfile

os.environ.setdefault("CREATIVE_MCP_DATA", tempfile.mkdtemp())

import pytest  # noqa: E402

from creative_mcp import config  # noqa: E402
from creative_mcp.diagnostics import crash  # noqa: E402

EXE = r"C:\Program Files\Steinberg\Cubase 14\Cubase14.exe"
APP_DLL = r"C:\Program Files\Steinberg\Cubase 14\Components\audio.dll"
PLUGIN = r"C:\Program Files\Common Files\VST3\SuperReverb.vst3"
NTDLL = r"C:\Windows\System32\ntdll.dll"
GPU = r"C:\Windows\System32\DriverStore\FileRepository\nv_dispi.inf_amd64_x\nvwgf2umx.dll"

MODULES = [  # (path, base, size, version)
    (EXE, 0x1_4000_0000, 0x10_0000, (14, 0, 30, 0)),
    (APP_DLL, 0x1_5000_0000, 0x10_0000, (14, 0, 30, 0)),
    (PLUGIN, 0x7FF1_0000_0000, 0x20_0000, (2, 1, 0, 7)),
    (NTDLL, 0x7FFE_0000_0000, 0x20_0000, (10, 0, 22621, 1)),
    (GPU, 0x7FF5_0000_0000, 0x40_0000, (31, 0, 15, 5186)),
]


def inside(path: str, offset: int = 0x1234) -> int:
    return next(base for p, base, _s, _v in MODULES if p == path) + offset


def build_dump(crash_at: int, stack_values: list[int] = (), code: int = 0xC0000005,
               stamp: int = 1_765_000_000, with_exception: bool = True) -> bytes:
    """A small but structurally real minidump (the same layout Windows writes)."""
    data = bytearray(32 + 3 * 12)  # header + directory of 3 streams, filled in at the end

    def put(blob: bytes) -> int:
        rva = len(data)
        data.extend(blob)
        return rva

    names = [put(struct.pack("<I", len(p.encode("utf-16-le"))) + p.encode("utf-16-le") + b"\0\0")
             for p, *_ in MODULES]
    mods = struct.pack("<I", len(MODULES))
    for (path, base, size, v), name_rva in zip(MODULES, names):
        ms, ls = (v[0] << 16) | v[1], (v[2] << 16) | v[3]
        mods += struct.pack("<QIIII", base, size, 0, 0, name_rva)
        mods += struct.pack("<13I", 0xFEEF04BD, 0x10000, ms, ls, ms, ls, *([0] * 7))
        mods += bytes(32)  # CvRecord, MiscRecord, Reserved0, Reserved1
    mod_rva = put(mods)

    stack = b"".join(struct.pack("<Q", v) for v in stack_values) or bytes(8)
    stack_rva = put(stack)
    threads = struct.pack("<I", 1) + struct.pack("<IIIIQ", 7, 0, 0, 0, 0)
    threads += struct.pack("<QII", 0x5000, len(stack), stack_rva) + bytes(8)
    thr_rva = put(threads)

    exc = struct.pack("<IIIIQQ", 7, 0, code, 0, 0, crash_at) + bytes(8 + 15 * 8 + 8)
    exc_rva = put(exc)

    streams = [(4, len(mods), mod_rva), (3, len(threads), thr_rva)]
    if with_exception:
        streams.append((6, len(exc), exc_rva))
    struct.pack_into("<IIIIIIQ", data, 0, 0x504D444D, 0xA793, len(streams), 32, 0, stamp, 0)
    for i, s in enumerate(streams):
        struct.pack_into("<III", data, 32 + 12 * i, *s)
    return bytes(data)


def write(tmp_path, name: str, blob: bytes):
    f = tmp_path / name
    f.write_bytes(blob)
    return f


# ---------- parser + culprit ----------
def test_plugin_crash_is_blamed_on_the_plugin(tmp_path):
    r = crash.analyze_dump_file(write(tmp_path, "a.dmp", build_dump(inside(PLUGIN))))
    assert r["culprit"] == "SuperReverb.vst3" and r["category"] == "third_party"
    assert r["faulting_module"]["version"] == "2.1.0.7"
    assert r["exception"]["name"] == "ACCESS_VIOLATION"
    assert "SuperReverb.vst3" in r["verdict"] and "disable" in r["verdict"]


def test_crash_in_windows_points_to_the_plugin_on_the_stack(tmp_path):
    stack = [0x1, inside(NTDLL, 0x50), inside(PLUGIN, 0x999), 0x2, inside(EXE)]
    r = crash.analyze_dump_file(write(tmp_path, "b.dmp", build_dump(inside(NTDLL), stack)))
    assert r["faulting_module"]["category"] == "windows"
    assert r["stack_suspects"][0]["module"] == "SuperReverb.vst3"  # nearest non-Windows frame
    assert r["culprit"] == "SuperReverb.vst3"
    assert "only reports" in r["verdict"]


def test_gpu_driver_crash(tmp_path):
    r = crash.analyze_dump_file(write(tmp_path, "c.dmp", build_dump(inside(GPU))))
    assert r["category"] == "gpu_driver" and "NVIDIA" in r["verdict"]


def test_app_own_module_is_recognised(tmp_path):
    r = crash.analyze_dump_file(write(tmp_path, "d.dmp", build_dump(inside(APP_DLL))))
    assert r["category"] == "app"


def test_address_outside_all_modules(tmp_path):
    r = crash.analyze_dump_file(write(tmp_path, "e.dmp", build_dump(0xDEAD)))
    assert r["faulting_module"] is None and "outside every loaded module" in r["verdict"]


def test_dump_without_exception_is_a_hang_dump(tmp_path):
    r = crash.analyze_dump_file(write(tmp_path, "f.dmp", build_dump(0, with_exception=False)))
    assert r["culprit"] is None and "hang" in r["verdict"]


@pytest.mark.parametrize("blob", [b"", b"hello world" * 10, b"MDMP" + bytes(100)])
def test_not_a_dump_raises_dump_error(tmp_path, blob):
    with pytest.raises((crash.DumpError, struct.error)):
        crash.parse_minidump(write(tmp_path, "x.dmp", blob))


def test_truncated_dump_raises_dump_error_not_garbage(tmp_path):
    good = build_dump(inside(PLUGIN))
    with pytest.raises(crash.DumpError):
        crash.parse_minidump(write(tmp_path, "t.dmp", good[: len(good) // 3]))


# ---------- tools ----------
@pytest.fixture
def cubase_dumps(tmp_path, monkeypatch):
    monkeypatch.setitem(config.APPS["cubase"], "crash_globs", [str(tmp_path / "*.dmp")])
    return tmp_path


def test_analyze_newest_dump_by_default(cubase_dumps):
    old = write(cubase_dumps, "old.dmp", build_dump(inside(GPU)))
    os.utime(old, (1, 1))
    write(cubase_dumps, "new.dmp", build_dump(inside(PLUGIN)))
    r = crash.analyze_crash_dump("cubase")
    assert r["status"] == "ok" and r["culprit"] == "SuperReverb.vst3"


def test_only_the_apps_own_dumps_can_be_analyzed(cubase_dumps, tmp_path_factory):
    other = tmp_path_factory.mktemp("elsewhere") / "secret.dmp"
    other.write_bytes(build_dump(inside(PLUGIN)))
    r = crash.analyze_crash_dump("cubase", dump_file=str(other))
    assert r["status"] == "error" and "not one of this app's crash dumps" in r["message"]


def test_broken_dump_gives_a_clean_error(cubase_dumps):
    write(cubase_dumps, "broken.dmp", b"MDMP" + bytes(10))
    r = crash.analyze_crash_dump("cubase")
    assert r["status"] == "error" and "Could not read the dump" in r["message"]


def test_no_dumps_suggests_crash_summary(cubase_dumps):
    r = crash.analyze_crash_dump("cubase")
    assert r["status"] == "error" and "crash_summary" in r["message"]


def test_summary_ranks_the_repeating_culprit(cubase_dumps):
    write(cubase_dumps, "1.dmp", build_dump(inside(PLUGIN), stamp=1_765_000_000))
    write(cubase_dumps, "2.dmp", build_dump(inside(PLUGIN), stamp=1_765_100_000))
    write(cubase_dumps, "3.dmp", build_dump(inside(GPU), stamp=1_765_200_000))
    r = crash.crash_summary("cubase", days=365, include_event_log=False)
    assert r["crashes"] == 3
    assert r["ranking"][0] == {"module": "SuperReverb.vst3", "crashes": 2, "category": "third_party"}
    assert r["verdict"].startswith("2 of 3 crashes were in SuperReverb.vst3")


def test_summary_without_crashes(cubase_dumps):
    r = crash.crash_summary("cubase", days=30, include_event_log=False)
    assert r["crashes"] == 0 and "No crashes" in r["verdict"]


# ---------- event log ----------
def test_event_log_parsing_filters_the_app_and_reads_codes():
    rows = [
        {"time": "2026-12-01 10:00", "app": "Cubase14.exe", "module": "SuperReverb.vst3",
         "version": "2.1", "code": "c0000005", "app_path": EXE, "path": PLUGIN},
        {"time": "2026-12-02 11:00", "app": "chrome.exe", "module": "x.dll", "code": "0xc0000005"},
        {"time": "2026-12-03 12:00", "app": "Cubase14.exe", "module": "nvwgf2umx.dll",
         "code": "0xC0000409", "app_path": EXE, "path": GPU},
        {"time": "2026-12-04 13:00", "app": "Cubase14.exe", "module": "audio.dll",
         "code": "c0000005", "app_path": EXE, "path": APP_DLL},
    ]
    out = crash.parse_event_json(json.dumps(rows), ["cubase*.exe"])
    assert [e["culprit"] for e in out] == ["SuperReverb.vst3", "nvwgf2umx.dll", "audio.dll"]
    assert [e["category"] for e in out] == ["third_party", "gpu_driver", "app"]
    assert out[0]["exception"] == "ACCESS_VIOLATION" and out[1]["exception"] == "STACK_BUFFER_OVERRUN"


def test_event_log_single_event_is_an_object_not_a_list():
    one = {"time": "2026-12-01 10:00", "app": "Cubase14.exe", "module": "a.dll", "code": "c0000005"}
    assert len(crash.parse_event_json(json.dumps(one), ["cubase*.exe"])) == 1
    assert crash.parse_event_json("", ["cubase*.exe"]) == []


def test_non_microsoft_software_in_the_windows_folder_is_third_party():
    nahimic = r"C:\Windows\System32\NahimicSvc64.exe"
    assert crash.classify(nahimic, company="A-Volute") == "third_party"
    assert crash.classify(nahimic, company="Microsoft Corporation") == "windows"
    assert crash.classify(nahimic) == "windows"  # company unknown: path rule
    assert crash.classify(NTDLL, company="Microsoft Corporation") == "windows"


def test_unknown_codes_and_modules_keep_their_information():
    rows = [{"time": "2026-12-01 10:00", "app": "Cubase14.exe", "module": "unknown",
             "version": "0.0.0.0", "code": "c00001ad"},
            {"time": "2026-12-01 11:00", "app": "Cubase14.exe", "module": "x.dll", "code": "e0434352"}]
    out = crash.parse_event_json(json.dumps(rows), ["cubase*.exe"])
    assert out[0]["category"] == "unknown" and out[0]["exception"] == "0xC00001AD"
    assert out[1]["exception"] == "DOTNET_EXCEPTION"


def test_a_crash_with_a_dump_is_not_counted_twice():
    dumps = [{"time": "2026-12-01 10:00"}]
    events = [{"time": "2026-12-01 10:01"}, {"time": "2026-12-05 09:00"}]
    assert crash.drop_duplicates(events, dumps) == [{"time": "2026-12-05 09:00"}]


def test_tools_are_registered():
    import asyncio
    from creative_mcp import server
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"analyze_crash_dump", "crash_summary"} <= names
