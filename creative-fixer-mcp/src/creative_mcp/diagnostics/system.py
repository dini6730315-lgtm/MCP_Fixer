"""Layer 1: system snapshot, audio drivers, event log (read-only)."""
import shutil

from .. import config
from ..config import get_app
from ..schemas import AppKey, Hours
from ..util import human, run_ps


def system_snapshot() -> dict:
    """CPU, RAM, disk free space and (if present) NVIDIA GPU state."""
    import psutil
    vm = psutil.virtual_memory()
    disks = {}
    for part in psutil.disk_partitions(all=False):
        try:
            u = psutil.disk_usage(part.mountpoint)
            disks[part.mountpoint] = {"free": human(u.free), "used_percent": u.percent}
        except OSError:
            pass
    snap = {
        "cpu_percent": psutil.cpu_percent(interval=0.5),
        "cpu_cores": psutil.cpu_count(logical=True),
        "ram_total": human(vm.total),
        "ram_used_percent": vm.percent,
        "disks": disks,
    }
    if shutil.which("nvidia-smi"):
        snap["gpu"] = run_ps(
            "nvidia-smi --query-gpu=name,driver_version,memory.used,memory.total,temperature.gpu "
            "--format=csv,noheader", timeout=min(10, config.POWERSHELL_TIMEOUT))["stdout"]
    return snap


def list_asio_drivers() -> dict:
    """List installed ASIO drivers from the registry (relevant for Cubase audio problems)."""
    try:
        import winreg
    except ImportError:
        return {"error": "Windows only"}
    drivers = []
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\ASIO", 0,
                                winreg.KEY_READ | view) as k:
                i = 0
                while True:
                    try:
                        drivers.append(winreg.EnumKey(k, i))
                        i += 1
                    except OSError:
                        break
        except OSError:
            continue
    return {"asio_drivers": sorted(set(drivers))}


def list_audio_devices() -> dict:
    """List Windows sound devices and their status."""
    r = run_ps("Get-CimInstance Win32_SoundDevice | Select-Object Name,Status,Manufacturer "
               "| ConvertTo-Json -Compress")
    return {"devices_json": r["stdout"], "error": r["stderr"] or None}


def windows_event_errors(app: AppKey, hours: Hours = 24) -> dict:
    """Application-log errors mentioning the app's executable in the last N hours
    (at most 15 events, each message cut to 400 characters)."""
    hours = max(1, min(int(hours), 24 * 14))
    # Name comes from our own config, never from user input -> no injection.
    needle = get_app(app)["process_names"][0].replace("*", "").replace(".exe", "").replace("'", "")
    script = (
        f"$s=(Get-Date).AddHours(-{hours}); "
        "Get-WinEvent -FilterHashtable @{LogName='Application';Level=1,2;StartTime=$s} "
        f"-ErrorAction SilentlyContinue | Where-Object {{ $_.Message -match '{needle}' }} "
        "| Select-Object -First 15 TimeCreated,ProviderName,Id,"
        "@{n='Message';e={$_.Message.Substring(0,[Math]::Min(400,$_.Message.Length))}} "
        "| ConvertTo-Json -Compress"
    )
    r = run_ps(script, timeout=2 * config.POWERSHELL_TIMEOUT)  # the event log can be slow
    return {"app": app, "hours": hours, "events_json": r["stdout"], "error": r["stderr"] or None,
            "limits": "at most 15 newest events; each message cut to 400 characters"}
