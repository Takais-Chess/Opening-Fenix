import os
import sys
import json
import re
import tempfile
import difflib
import threading
import functools
import chess
from typing import Any, Optional, Dict, List


_FROZEN_DEFAULT_DIR_CACHE: Dict[str, str] = {}
_CUSTOM_DATA_DIR_CACHE: Dict[str, Any] = {"key": None, "value": None, "configured_value": None}
_APP_RESTART_REQUESTED: bool = False
_APP_EXIT_REQUESTED: bool = False
_PENDING_UPDATE_INSTALLER: Optional[str] = None

def is_free_training_profile(name: str) -> bool:
    if not name:
        return False
    try:
        from opening_fenix.core.translation import tr_ui
        return name in ("Freies Training", "Open Training") or name == tr_ui("login.free_training", "Freies Training")
    except Exception:
        return name in ("Freies Training", "Open Training")

def get_last_active_profile_name() -> str:
    """
    Resolves the most recently active profile name from config.json or existing profile databases.
    Returns the profile name string, or 'Default' if no profiles exist.
    """
    user_dir = get_user_dir()
    config_path = os.path.join(user_dir, "config.json")
    profiles_dir = os.path.join(user_dir, "profiles")
    
    # 1. Try reading config.json
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            
            # Check last_profile
            last_prof = cfg.get("last_profile")
            if last_prof:
                if (is_free_training_profile(last_prof) or 
                        os.path.exists(os.path.join(profiles_dir, f"{last_prof}.db")) or 
                        os.path.exists(os.path.join(profiles_dir, f"{last_prof}_settings.json"))):
                    return last_prof

            # Check auto_login_profile
            auto_prof = cfg.get("auto_login_profile")
            if auto_prof:
                if (is_free_training_profile(auto_prof) or 
                        os.path.exists(os.path.join(profiles_dir, f"{auto_prof}.db")) or 
                        os.path.exists(os.path.join(profiles_dir, f"{auto_prof}_settings.json"))):
                    return auto_prof

            # Check profile_last_used dict (sorted by timestamp descending)
            last_used = cfg.get("profile_last_used", {})
            if isinstance(last_used, dict) and last_used:
                sorted_profs = sorted(last_used.items(), key=lambda x: str(x[1]), reverse=True)
                for p_name, _ in sorted_profs:
                    if (is_free_training_profile(p_name) or 
                            os.path.exists(os.path.join(profiles_dir, f"{p_name}.db")) or 
                            os.path.exists(os.path.join(profiles_dir, f"{p_name}_settings.json"))):
                        return p_name
        except Exception:
            pass

    # 2. Check profiles directory for any existing profiles
    if os.path.exists(profiles_dir):
        try:
            db_files = [f[:-3] for f in os.listdir(profiles_dir) if f.endswith(".db")]
            if db_files:
                return sorted(db_files)[0]
            json_settings = [f[:-14] for f in os.listdir(profiles_dir) if f.endswith("_settings.json")]
            if json_settings:
                return sorted(json_settings)[0]
        except Exception:
            pass

    return "Default"


def get_base_path():
    """Gibt den Basispfad der Anwendung zurück, um Probleme mit dem Arbeitsverzeichnis zu vermeiden."""
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            return meipass
        return os.path.dirname(os.path.abspath(sys.executable))
    current_dir = os.path.dirname(os.path.abspath(__file__))
    parent_dir = os.path.dirname(current_dir)
    return os.path.dirname(parent_dir)

def get_default_user_dir():
    """Returns the default local directory where user data (profiles, config, repertoires) is stored."""
    env_dir = os.environ.get("OPENING_FENIX_USER_DIR")
    if env_dir and env_dir.strip():
        return os.path.abspath(env_dir.strip())
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        cached = _FROZEN_DEFAULT_DIR_CACHE.get(exe_dir)
        if cached is not None:
            return cached

        pfn = get_msix_package_family_name()
        if pfn:
            local_appdata = os.getenv("LOCALAPPDATA") or os.path.expanduser("~")
            user_dir = os.path.join(local_appdata, "Packages", pfn, "LocalCache", "Roaming", "Opening Fenix")
            os.makedirs(user_dir, exist_ok=True)
            _FROZEN_DEFAULT_DIR_CACHE[exe_dir] = user_dir
            return user_dir

        # Never store user data inside Program Files even if elevated/writable!
        is_program_files = False
        try:
            exe_norm = os.path.normcase(os.path.abspath(exe_dir))
            for pf_env in ["ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"]:
                pf_val = os.environ.get(pf_env)
                if pf_val and exe_norm.startswith(os.path.normcase(os.path.abspath(pf_val))):
                    is_program_files = True
                    break
        except Exception:
            pass

        if not is_program_files:
            try:
                test_file = os.path.join(exe_dir, ".perm_test")
                with open(test_file, "w") as f:
                    f.write("1")
                os.remove(test_file)
                _FROZEN_DEFAULT_DIR_CACHE[exe_dir] = exe_dir
                return exe_dir
            except Exception:
                pass

        appdata = os.getenv("APPDATA") or os.path.expanduser("~")
        user_dir = os.path.join(appdata, "Opening Fenix")
        os.makedirs(user_dir, exist_ok=True)
        _FROZEN_DEFAULT_DIR_CACHE[exe_dir] = user_dir
        return user_dir

    current_dir = os.path.dirname(os.path.abspath(__file__))
    parent_dir = os.path.dirname(current_dir)
    return os.path.dirname(parent_dir)

def request_app_restart(flag: bool = True) -> None:
    """Flags the process to relaunch after main.py completes shutdown cleanup & cloud sync."""
    global _APP_RESTART_REQUESTED
    _APP_RESTART_REQUESTED = bool(flag)

def is_app_restart_requested() -> bool:
    return bool(_APP_RESTART_REQUESTED)

def request_app_exit(flag: bool = True) -> None:
    """Flags the application to exit cleanly without returning to the login screen."""
    global _APP_EXIT_REQUESTED
    _APP_EXIT_REQUESTED = bool(flag)

def is_app_exit_requested() -> bool:
    return bool(_APP_EXIT_REQUESTED)

def request_app_update_install(installer_path: Optional[str]) -> None:
    """Flags main.py to launch the downloaded installer after DB cleanup & cloud sync complete."""
    global _PENDING_UPDATE_INSTALLER, _APP_EXIT_REQUESTED
    _PENDING_UPDATE_INSTALLER = installer_path if installer_path else None
    if _PENDING_UPDATE_INSTALLER:
        _APP_EXIT_REQUESTED = True

def get_pending_update_installer() -> Optional[str]:
    return _PENDING_UPDATE_INSTALLER

def get_configured_custom_data_dir():
    """
    Returns the configured custom_data_dir from master config.json even if the
    cloud drive / folder is temporarily offline or unmounted. Returns None if not configured.
    """
    default_dir = get_default_user_dir()
    master_cfg_path = os.path.join(default_dir, "config.json")
    try:
        st = os.stat(master_cfg_path)
        cache_key = (default_dir, st.st_mtime_ns, st.st_size)
    except OSError:
        _CUSTOM_DATA_DIR_CACHE["key"] = (default_dir, None, None)
        _CUSTOM_DATA_DIR_CACHE["value"] = None
        _CUSTOM_DATA_DIR_CACHE["configured_value"] = None
        return None

    if _CUSTOM_DATA_DIR_CACHE["key"] == cache_key:
        return _CUSTOM_DATA_DIR_CACHE.get("configured_value")

    configured = None
    try:
        with open(master_cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        custom_dir = cfg.get("custom_data_dir")
        if custom_dir and isinstance(custom_dir, str) and custom_dir.strip():
            configured = os.path.abspath(custom_dir.strip())
    except Exception:
        pass
    _CUSTOM_DATA_DIR_CACHE["key"] = cache_key
    _CUSTOM_DATA_DIR_CACHE["configured_value"] = configured
    _CUSTOM_DATA_DIR_CACHE["value"] = configured if (configured and os.path.exists(configured)) else None
    return configured

def is_cloud_sync_configured() -> bool:
    """Returns True if a non-default cloud sync folder is configured (even if currently offline)."""
    configured = get_configured_custom_data_dir()
    if not configured:
        return False
    default_dir = get_default_user_dir()
    return os.path.normcase(os.path.abspath(configured)) != os.path.normcase(os.path.abspath(default_dir))

def is_cloud_dir_offline() -> bool:
    """Returns True if cloud sync is configured, but the cloud folder is currently unreachable/unmounted."""
    if not is_cloud_sync_configured():
        return False
    configured = get_configured_custom_data_dir()
    return not bool(configured and os.path.exists(configured))

def get_custom_data_dir():
    """Returns the configured custom data directory if set and currently existing/online, otherwise None."""
    configured = get_configured_custom_data_dir()
    if configured and os.path.exists(configured):
        _CUSTOM_DATA_DIR_CACHE["value"] = configured
        return configured
    _CUSTOM_DATA_DIR_CACHE["value"] = None
    return None

def get_local_workspace_dir():
    """
    Returns the local working directory where active SQLite databases run.
    When a cloud sync folder (custom_data_dir) is configured, live databases ALWAYS run
    inside <default_user_dir>/local_workspace (even if the cloud drive is temporarily offline)
    so cloud sync clients never touch open SQLite .db / .db-wal files and offline launches
    never silently jump back to an outdated default_dir.
    """
    default_dir = get_default_user_dir()
    configured = get_configured_custom_data_dir()
    if configured and os.path.normcase(os.path.abspath(configured)) != os.path.normcase(os.path.abspath(default_dir)):
        ws_dir = os.path.join(default_dir, "local_workspace")
        os.makedirs(ws_dir, exist_ok=True)
        return ws_dir
    return default_dir

def set_custom_data_dir(target_dir):
    """Updates or clears the custom_data_dir (cloud sync folder) in the master config.json."""
    default_dir = get_default_user_dir()
    os.makedirs(default_dir, exist_ok=True)
    master_cfg_path = os.path.join(default_dir, "config.json")
    
    cfg = {}
    if os.path.exists(master_cfg_path):
        try:
            with open(master_cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}

    if target_dir is None or not str(target_dir).strip():
        # Merge any data from local_workspace back to default_dir before disconnecting cloud sync
        ws_dir = os.path.join(default_dir, "local_workspace")
        if os.path.exists(ws_dir):
            try:
                migrate_user_data(ws_dir, default_dir, overwrite_newer=True)
            except Exception:
                pass
        cfg.pop("custom_data_dir", None)
    else:
        target_dir = os.path.abspath(str(target_dir).strip())
        os.makedirs(target_dir, exist_ok=True)
        os.makedirs(os.path.join(target_dir, "repertoires"), exist_ok=True)
        os.makedirs(os.path.join(target_dir, "profiles"), exist_ok=True)
        os.makedirs(os.path.join(target_dir, "backups"), exist_ok=True)
        os.makedirs(os.path.join(target_dir, "cloud_sync"), exist_ok=True)
        readme_path = os.path.join(target_dir, "README_CLOUD_SYNC.txt")
        if not os.path.exists(readme_path):
            try:
                with open(readme_path, "w", encoding="utf-8") as rf:
                    rf.write(
                        "Opening Fenix — Cloud Sync Folder\n"
                        "=================================\n\n"
                        "• cloud_sync/ : Verified atomic snapshots & sync manifest used to sync between PCs.\n"
                        "• backups/    : Historical safety backups (including sync conflict backups).\n\n"
                        "Live SQLite databases run safely in your local AppData workspace to prevent\n"
                        "Google Drive / OneDrive database corruption. Do not manually edit files inside cloud_sync/.\n"
                    )
            except Exception:
                pass
        ws_dir = os.path.join(default_dir, "local_workspace")
        os.makedirs(os.path.join(ws_dir, "repertoires"), exist_ok=True)
        os.makedirs(os.path.join(ws_dir, "profiles"), exist_ok=True)
        os.makedirs(os.path.join(ws_dir, "backups"), exist_ok=True)
        cfg["custom_data_dir"] = target_dir

    with open(master_cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=4, ensure_ascii=False)
    _CUSTOM_DATA_DIR_CACHE["key"] = None
    _CUSTOM_DATA_DIR_CACHE["value"] = None
    _CUSTOM_DATA_DIR_CACHE["configured_value"] = None

def get_user_dir():
    """Returns the active local working directory (local_workspace when cloud sync is configured, else default)."""
    return get_local_workspace_dir()

def migrate_user_data(source_dir, target_dir, overwrite_newer: bool = False):
    """
    Copies repertoires, profiles, and backups from source_dir to target_dir.
    Returns a dictionary summarizing copied items.
    """
    import shutil
    summary = {"repertoires": 0, "profiles": 0, "backups": 0}
    if not source_dir or not target_dir:
        return summary
    if not os.path.exists(source_dir):
        return summary
    if os.path.abspath(source_dir) == os.path.abspath(target_dir):
        return summary

    os.makedirs(target_dir, exist_ok=True)

    for folder in ["repertoires", "profiles", "backups"]:
        src_folder = os.path.join(source_dir, folder)
        dest_folder = os.path.join(target_dir, folder)
        os.makedirs(dest_folder, exist_ok=True)
        if os.path.exists(src_folder) and os.path.isdir(src_folder):
            for item in os.listdir(src_folder):
                s_path = os.path.join(src_folder, item)
                d_path = os.path.join(dest_folder, item)
                try:
                    if os.path.isdir(s_path):
                        if not os.path.exists(d_path):
                            shutil.copytree(s_path, d_path)
                            summary[folder] += 1
                        else:
                            for sub_item in os.listdir(s_path):
                                sub_s = os.path.join(s_path, sub_item)
                                sub_d = os.path.join(d_path, sub_item)
                                if not os.path.exists(sub_d):
                                    if os.path.isdir(sub_s):
                                        shutil.copytree(sub_s, sub_d)
                                    else:
                                        shutil.copy2(sub_s, sub_d)
                                elif overwrite_newer and os.path.isfile(sub_s) and os.path.isfile(sub_d):
                                    if os.path.getmtime(sub_s) > os.path.getmtime(sub_d):
                                        shutil.copy2(sub_s, sub_d)
                            summary[folder] += 1
                    else:
                        if not os.path.exists(d_path):
                            shutil.copy2(s_path, d_path)
                            summary[folder] += 1
                        elif overwrite_newer and os.path.isfile(s_path) and os.path.isfile(d_path):
                            if os.path.getmtime(s_path) > os.path.getmtime(d_path):
                                shutil.copy2(s_path, d_path)
                                summary[folder] += 1
                except Exception as e:
                    print(f"Warning: Could not copy {s_path} to {d_path}: {e}")

    # Also copy config.json if not present in target
    src_cfg = os.path.join(source_dir, "config.json")
    dest_cfg = os.path.join(target_dir, "config.json")
    if os.path.exists(src_cfg) and not os.path.exists(dest_cfg):
        try:
            shutil.copy2(src_cfg, dest_cfg)
        except Exception:
            pass

    return summary

def ensure_user_data_seeded():
    r"""
    Ensures that default profiles, repertoires, and config.json bundled with the
    application are copied to the writable user_dir (%APPDATA%\Opening Fenix)
    on first run when installed in a read-only directory like Program Files.
    """
    user_dir = get_user_dir()
    
    # Locate candidate source directories for bundled assets
    sources = []
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        sources.append(exe_dir)
        if hasattr(sys, '_MEIPASS'):
            sources.append(sys._MEIPASS)
            
    current_dir = os.path.dirname(os.path.abspath(__file__))
    parent_dir = os.path.dirname(current_dir)
    root_dir = os.path.dirname(parent_dir)
    sources.append(root_dir)

    import shutil

    # 1. Seed config.json if not present
    user_config = os.path.join(user_dir, "config.json")
    if not os.path.exists(user_config):
        for src in sources:
            src_config = os.path.join(src, "config.json")
            if os.path.exists(src_config):
                try:
                    shutil.copy(src_config, user_config)
                    break
                except Exception as e:
                    print(f"Warning: Could not copy config.json from {src_config}: {e}")

    cfg = {}
    cfg_dirty = False
    has_user_config = os.path.exists(user_config)
    if has_user_config:
        try:
            with open(user_config, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception as e:
            print(f"Warning: Could not read user config: {e}")

    # Ensure build mode (is_public) is persistently recorded in user config if missing
    if has_user_config and "is_public" not in cfg:
        base_pub = os.path.exists(os.path.join(get_base_path(), "PUBLIC_VERSION")) or os.path.exists(os.path.join(get_base_path(), "public.flag"))
        cfg["is_public"] = bool(base_pub)
        cfg_dirty = True

    # 2. Ensure profiles directory exists (profiles are user-created only, never bundled)
    dest_profiles = os.path.join(user_dir, "profiles")
    os.makedirs(dest_profiles, exist_ok=True)

    # 3. Seed repertoires
    is_pub = is_public_version()
    repertoires_seeded = cfg.get("repertoires_seeded", False) if has_user_config else False

    # If repertoires_seeded is not yet recorded, check if repertoires already exist in user_dir
    dest_folder = os.path.join(user_dir, "repertoires")
    if not os.path.exists(dest_folder):
        os.makedirs(dest_folder, exist_ok=True)
    elif not repertoires_seeded and os.listdir(dest_folder):
        repertoires_seeded = True
        if has_user_config:
            cfg["repertoires_seeded"] = True
            cfg_dirty = True

    # Collect repertoires intentionally deleted via Cloud Sync so we never resurrect them
    deleted_cloud_repos = set()
    try:
        local_sync_state_path = os.path.join(user_dir, "local_sync_state.json")
        if os.path.exists(local_sync_state_path):
            with open(local_sync_state_path, "r", encoding="utf-8") as f_st:
                st_data = json.load(f_st)
                if isinstance(st_data, dict):
                    deleted_cloud_repos.update(st_data.get("known_deleted_repertoires", []))
        cloud_dir_active = get_custom_data_dir()
        if cloud_dir_active:
            manifest_path = os.path.join(cloud_dir_active, "cloud_sync", "sync_manifest.json")
            if os.path.exists(manifest_path):
                with open(manifest_path, "r", encoding="utf-8") as f_mf:
                    mf_data = json.load(f_mf)
                    if isinstance(mf_data, dict):
                        deleted_cloud_repos.update((mf_data.get("deleted_repertoires") or {}).keys())
    except Exception:
        pass

    dest_folder_abs = os.path.abspath(dest_folder)
    for src in sources:
        src_folder = os.path.join(src, "repertoires")
        if os.path.exists(src_folder) and os.path.isdir(src_folder):
            if os.path.abspath(src_folder) == dest_folder_abs:
                continue
            for item in os.listdir(src_folder):
                if item in deleted_cloud_repos:
                    continue
                s_path = os.path.join(src_folder, item)
                d_path = os.path.join(dest_folder, item)
                
                is_ex = is_example_repertoire(item)
                if is_pub and not is_ex:
                    continue
                if not is_pub and is_ex:
                    continue

                if not os.path.exists(d_path):
                    try:
                        if os.path.isdir(s_path):
                            shutil.copytree(s_path, d_path)
                        else:
                            shutil.copy(s_path, d_path)
                    except Exception as e:
                        print(f"Warning: Could not seed {item} into {dest_folder}: {e}")

    # Mark repertoires as seeded in config.json after seeding
    if not repertoires_seeded and has_user_config:
        cfg["repertoires_seeded"] = True
        cfg_dirty = True

    if cfg_dirty and has_user_config:
        try:
            with open(user_config, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=4, ensure_ascii=False)
        except Exception as e:
            print(f"Warning: Could not save user config: {e}")

def _update_lichess_delay_config(delay_value):
    """Safely reads, updates, and writes the lichess_delay to the config file."""
    config = {}
    config_path = os.path.join(get_user_dir(), "config.json")
    try:
        if os.path.exists(config_path):
            with open(config_path, "r") as f:
                config = json.load(f)
    except (IOError, json.JSONDecodeError):
        print("WARN: Could not read config.json. A new one will be created.")
        config = {}
    
    config["lichess_delay"] = delay_value
    
    try:
        with open(config_path, "w") as f:
            json.dump(config, f, indent=4)
        print(f"INFO: Saved Lichess delay of {delay_value:.3f}s to config.json")
    except IOError:
        print("ERROR: Could not write to config.json.")

ENGINE_HASH_OPTIONS = (64, 128, 256, 512, 1024, 2048, 4096)
DEFAULT_ENGINE_HASH_FALLBACK = 256
AUX_INSTANT_MULTIPV_MAX_HASH_MB = 128
AUX_PATH_QUALITY_MAX_HASH_MB = 64


def _query_windows_memory_status():
    """Returns (total_mb, avail_mb) using Windows GlobalMemoryStatusEx, or (None, None)."""
    import ctypes

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    mem = _MEMORYSTATUSEX()
    mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
        return None, None
    total_mb = int(mem.ullTotalPhys // (1024 * 1024)) if mem.ullTotalPhys > 0 else None
    avail_mb = int(mem.ullAvailPhys // (1024 * 1024)) if mem.ullAvailPhys > 0 else None
    return total_mb, avail_mb


def get_system_ram_mb() -> Optional[int]:
    """Returns total physical system RAM in MB, or None if unavailable."""
    try:
        if sys.platform == "win32":
            total_mb, _ = _query_windows_memory_status()
            return total_mb
        if hasattr(os, "sysconf"):
            try:
                page_size = os.sysconf("SC_PAGE_SIZE")
                phys_pages = os.sysconf("SC_PHYS_PAGES")
                if isinstance(page_size, int) and isinstance(phys_pages, int) and page_size > 0 and phys_pages > 0:
                    return int((page_size * phys_pages) // (1024 * 1024))
            except (ValueError, OSError, AttributeError):
                pass
        if os.path.exists("/proc/meminfo"):
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            return max(1, int(parts[1]) // 1024)
    except Exception:
        pass
    return None


def get_available_ram_mb() -> Optional[int]:
    """Returns currently available physical RAM in MB, or None if unavailable."""
    try:
        if sys.platform == "win32":
            _, avail_mb = _query_windows_memory_status()
            return avail_mb
        if os.path.exists("/proc/meminfo"):
            mem_free = None
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            return max(1, int(parts[1]) // 1024)
                    elif line.startswith("MemFree:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            mem_free = max(1, int(parts[1]) // 1024)
            return mem_free
    except Exception:
        pass
    return None


def get_default_engine_hash(ram_mb: Optional[int] = None) -> int:
    """Returns the default engine hash in MB (~5% of total system RAM snapped to dropdown options)."""
    if ram_mb is None:
        ram_mb = get_system_ram_mb()
    if not isinstance(ram_mb, (int, float)) or ram_mb <= 0:
        return DEFAULT_ENGINE_HASH_FALLBACK
    target = float(ram_mb) * 0.05
    return min(ENGINE_HASH_OPTIONS, key=lambda opt: (abs(opt - target), opt))


def resolve_engine_hash(raw_value: Any, ram_mb: Optional[int] = None) -> int:
    """Resolves an engine_hash config value ('auto', None, 0, or int/str MB) into concrete MB."""
    if raw_value is None:
        return get_default_engine_hash(ram_mb)
    if isinstance(raw_value, str) and raw_value.strip().lower() in ("", "auto", "0"):
        return get_default_engine_hash(ram_mb)
    try:
        val = int(raw_value)
        if val <= 0:
            return get_default_engine_hash(ram_mb)
        return max(16, val)
    except (ValueError, TypeError):
        return get_default_engine_hash(ram_mb)


def clamp_engine_hash_to_available_ram(requested_mb: int, avail_ram_mb: Optional[int] = None) -> int:
    """Clamps requested engine hash so it never exceeds ~25% of currently free physical RAM."""
    requested = max(16, int(requested_mb))
    if avail_ram_mb is None:
        avail_ram_mb = get_available_ram_mb()
    if not isinstance(avail_ram_mb, (int, float)) or avail_ram_mb <= 0:
        return requested
    budget = int(avail_ram_mb * 0.25)
    if requested <= budget:
        return requested
    floor_budget = max(16, budget)
    candidates = [opt for opt in ((16,) + ENGINE_HASH_OPTIONS) if opt <= floor_budget and opt <= requested]
    return max(candidates) if candidates else 16


def migrate_legacy_engine_hash(config: dict) -> bool:
    """One-time migration of legacy implicit '256' / missing engine_hash to 'auto'."""
    if not isinstance(config, dict) or config.get("engine_hash_auto_migrated"):
        return False
    raw = config.get("engine_hash")
    if raw is None or str(raw).strip() == "256":
        config["engine_hash"] = "auto"
    config["engine_hash_auto_migrated"] = True
    return True


def get_configured_engine_hash(default: Optional[int] = None) -> int:
    """Reads engine_hash from config.json, returning configured MB or system-RAM ~5% default."""
    try:
        config_path = os.path.join(get_user_dir(), "config.json")
        if os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                val = cfg.get("engine_hash")
                if val is not None and not (isinstance(val, str) and val.strip().lower() in ("", "auto", "0")):
                    parsed = int(val)
                    if parsed > 0:
                        return max(16, parsed)
    except Exception:
        pass
    return default if default is not None else get_default_engine_hash()


def release_repertoire_locks(repo_name: str, checkpoint_wal: bool = False) -> None:
    """
    Safely terminates any background threads, closes database sessions/managers,
    optionally checkpoints SQLite WAL files, and removes read-only file attributes for the
    specified repertoire across the entire application.
    Vital on Windows to avoid [WinError 5] or [WinError 32] during rename or delete.
    """
    if not repo_name:
        return

    import gc
    import stat
    import time
    import sqlite3
    from opening_fenix.core.logger import logger

    # 1. Stop background threads and close sessions across all active GUI widgets via lifecycle hooks
    try:
        from opening_fenix.core.events import app_events
        app_events.emit_release_repertoire_locks(repo_name)
    except Exception as e:
        logger.debug(f"Error emitting release_repertoire_locks hook: {e}")

    # 2. Dispose any open DatabaseManager instances bound to regular or test database paths or dirs
    try:
        from opening_fenix.core.db.database import DatabaseManager
        for is_t in (False, True):
            p = get_repertoire_db_path(repo_name, is_test=is_t)
            if p:
                DatabaseManager.close_all_for_path(p)
            d = get_repertoire_dir(repo_name, is_test=is_t)
            if d:
                DatabaseManager.close_all_for_directory(d)
    except Exception as e:
        logger.debug(f"Error disposing DatabaseManager instances for {repo_name}: {e}")

    # 3. Checkpoint WAL and truncate auxiliary files ONLY if requested (e.g. rename, not delete)
    if checkpoint_wal:
        for is_t in (False, True):
            db_path = get_repertoire_db_path(repo_name, is_test=is_t)
            if db_path and os.path.exists(db_path):
                try:
                    conn = sqlite3.connect(db_path, timeout=3)
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    conn.close()
                except Exception as e:
                    logger.debug(f"WAL checkpoint for {repo_name} (is_test={is_t}): {e}")

    # 4. Strip read-only attributes on directory and files only if needed (regular and test)
    for is_t in (False, True):
        repo_dir = get_repertoire_dir(repo_name, is_test=is_t)
        if repo_dir and os.path.exists(repo_dir):
            if not os.access(repo_dir, os.W_OK):
                try:
                    os.chmod(repo_dir, stat.S_IWRITE)
                except Exception:
                    pass
            for root, dirs, files in os.walk(repo_dir):
                for d in dirs:
                    dp = os.path.join(root, d)
                    if not os.access(dp, os.W_OK):
                        try: os.chmod(dp, stat.S_IWRITE)
                        except Exception: pass
                for f in files:
                    fp = os.path.join(root, f)
                    if not os.access(fp, os.W_OK):
                        try: os.chmod(fp, stat.S_IWRITE)
                        except Exception: pass

    # 5. Trigger garbage collection once to release any uncollected file descriptors
    gc.collect()
    try:
        from PyQt6.QtCore import QCoreApplication
        if QCoreApplication.instance():
            QCoreApplication.processEvents()
    except Exception:
        pass



AUDIO_VOLUME_CURVE_EXPONENT = 2.0


def volume_percent_to_gain(volume_pct: float) -> float:
    """
    Maps a UI volume slider percentage (0..100) to a perceptual linear audio
    amplitude gain (0.0..1.0) using a quadratic curve (x^2):
    50% -> 0.25 (-12 dB), 25% -> 0.0625 (-24 dB), 10% -> 0.01 (-40 dB), 5% -> 0.0025 (-52 dB).
    """
    try:
        pct = float(volume_pct)
    except (TypeError, ValueError):
        pct = 100.0
    normalized = max(0.0, min(1.0, pct / 100.0))
    if normalized <= 0.0:
        return 0.0
    if normalized >= 1.0:
        return 1.0
    return normalized ** AUDIO_VOLUME_CURVE_EXPONENT


# Re-exports for backwards compatibility
from opening_fenix.core.net_utils import (  # noqa: F401
    _SSL_CONTEXT_LOCK,
    _SSL_CONTEXT_CACHE,
    get_ssl_context,
    safe_urlopen,
)
from opening_fenix.core.chess_text import (  # noqa: F401
    _RE_NAT_DIGITS, _RE_LEADING_MOVENUM, _RE_PGN_TAGGED_COMMENT,
    _RE_CSL_TAG, _RE_CAL_TAG, _RE_CB_TAG_ALL, _RE_HORIZ_WS, _RE_MULTI_NL,
    _RE_LEAD_CB_TAGS, _RE_TRAIL_CB_TAGS, _RE_PARA_SPLIT, _RE_BLANK_PARA,
    _RE_CLEAN_PUNCT_NL, _RE_CLEAN_PAREN_OPEN_NL, _RE_CLEAN_PAREN_CLOSE_NL,
    _RE_CLEAN_PARA_SPLIT, _RE_MOVE_TOKEN, _RE_LIST_ITEM,
    _RE_JOIN_PUNCT, _RE_JOIN_PAREN_OPEN, _RE_JOIN_PAREN_CLOSE, _RE_MULTI_SPACE,
    ELO_DISPLAY_MAP, ELO_SHORT_DISPLAY_MAP, VALID_ELO_KEYS, ELO_INTERNAL_MAP,
    parse_elo_list, serialize_elo_list,
    CASTLING_SANS, CASTLE_FRC_TO_STD, CASTLE_STD_TO_FRC, CASTLING_ALT,
    natural_sort_key, normalize_castling_uci, get_canonical_castling_uci,
    format_move_notation, get_elo_display, get_elo_short_display, get_elo_internal,
    normalize_fen, localize_san,
    get_multilingual_comment_dict, parse_comment, get_comment_lang_counts_for_level,
    resolve_auto_comment_language, format_multilingual_comment,
    matches_variation_name, parse_pgn_tagged_comment,
    get_multilingual_variation_dict, parse_variation_name, format_multilingual_variation,
    CHESSBASE_COLOR_MAP, COLOR_TO_CHESSBASE_CODE,
    parse_chessbase_annotations, clean_chessbase_annotations,
    _resolve_chessbase_color_code, serialize_chessbase_annotations,
    update_comment_with_annotations,
    EVAL_SYMBOLS, ALL_EVAL_SYMBOLS,
    extract_eval_symbol, strip_eval_symbol, has_meaningful_comment,
    get_lang_display_label, translate_chess_comment,
    strip_outer_parentheses_single, clean_outer_parentheses_from_text,
    clean_comment_parentheses, clean_comment_text, combine_comments,
    get_repertoire_comment_stats,
)
from opening_fenix.core.paths import (  # noqa: F401
    _cover_path_cache,
    get_repertoire_cover_path,
    validate_safe_name,
    write_json_atomic,
    get_repertoire_dir,
    get_repertoire_db_path,
    initialize_repertoire_assets,
    migrate_repertoire_storage,
    is_public_version,
    get_msix_package_family_name,
    get_real_temp_dir,
    is_store_version,
    is_example_repertoire,
    filter_repertoires_by_build_type,
)
