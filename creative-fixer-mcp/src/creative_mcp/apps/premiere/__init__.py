from .effects import (premiere_add_effect, premiere_list_clips, premiere_list_effects,
                      premiere_set_effect_parameter)
from .tools import (premiere_bridge_status, premiere_list_offline_media, premiere_list_sequences,
                    premiere_project_info, premiere_run_script, premiere_save_project)

KEY = "premiere"

APP = {
    "display": "Adobe Premiere Pro",
    "process_names": ["adobe premiere pro.exe"],
    "window_title_re": ".*Premiere Pro.*",
    "exe_globs": ["C:/Program Files/Adobe/Adobe Premiere Pro */Adobe Premiere Pro.exe"],
    "log_globs": [
        "%APPDATA%/Adobe/Premiere Pro/*/Logs/*.txt",
        "%APPDATA%/Adobe/Premiere Pro/*/Logs/*.log",
        "%LOCALAPPDATA%/Temp/Adobe Premiere Pro*/*.log",
    ],
    "crash_globs": [
        "%LOCALAPPDATA%/CrashDumps/Adobe Premiere Pro*.dmp",
        "%LOCALAPPDATA%/Temp/Adobe Premiere Pro*/*.dmp",
    ],
    "cache_dirs": [
        "%APPDATA%/Adobe/Common/Media Cache Files",
        "%APPDATA%/Adobe/Common/Media Cache",
        "%APPDATA%/Adobe/Common/Peak Files",
    ],
    # The Adobe "Common" media cache is shared; clearing it while these run is unsafe.
    "shared_cache_processes": ["adobe media encoder.exe", "afterfx.exe", "adobe audition.exe",
                               "adobe premiere rush.exe"],
    "prefs_globs": ["%APPDATA%/Adobe/Premiere Pro/*/Profile-*"],
    "autosave_globs": [
        "%USERPROFILE%/Documents/Adobe/Premiere Pro/*/Adobe Premiere Pro Auto-Save/*.prproj"
    ],
    "error_hints": [
        ["codec", "Codec problems: transcode the offending media or install the missing codec."],
        ["gpu", "GPU-related errors: update the GPU driver, or switch Renderer to Software Only to test."],
    ],
}

TOOLS = [premiere_bridge_status, premiere_project_info, premiere_list_sequences,
         premiere_list_offline_media, premiere_save_project, premiere_run_script,
         # effects
         premiere_list_effects, premiere_list_clips, premiere_add_effect,
         premiere_set_effect_parameter]
