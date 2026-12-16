from .tools import (cubase_find_project_backups, cubase_open_project, cubase_shortcut,
                    dismiss_cubase_dialog)

KEY = "cubase"

APP = {
    "display": "Steinberg Cubase",
    "process_names": ["cubase*.exe"],
    "window_title_re": ".*Cubase.*",
    "exe_globs": ["C:/Program Files/Steinberg/Cubase */Cubase*.exe"],
    "log_globs": [
        "%APPDATA%/Steinberg/Cubase */*.log",
        "%LOCALAPPDATA%/Steinberg/Cubase */*.log",
    ],
    "crash_globs": [
        "%LOCALAPPDATA%/CrashDumps/Cubase*.dmp",
        "%LOCALAPPDATA%/Steinberg/Cubase */*.dmp",
    ],
    "cache_dirs": [],  # Cubase has no real media cache; do not invent one.
    "prefs_globs": ["%APPDATA%/Steinberg/Cubase */"],
    "autosave_globs": [],  # .bak / Auto Save files live next to the project file
    "error_hints": [
        ["asio", "Audio driver errors: re-select the ASIO driver, check the interface is connected, update its driver."],
        ["plugin", "Plug-in problems: identify the plug-in in the log and disable/rescan it."],
    ],
}

TOOLS = [cubase_find_project_backups, cubase_open_project, cubase_shortcut, dismiss_cubase_dialog]
