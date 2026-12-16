def _u():
    from opening_fenix.core import utils
    return utils

import os
import sys
import json
import shutil
import tempfile
from typing import Optional

_cover_path_cache = {}


def get_repertoire_cover_path(name):
    """Returns the cover image path for a repertoire (normal or test), with mtime caching."""
    repo_base = os.path.join(_u().get_user_dir(), "repertoires")
    normal_dir = os.path.join(repo_base, name)
    test_dir = os.path.join(repo_base, "test", name)

    for folder in (normal_dir, test_dir):
        try:
            st = os.stat(folder)
        except OSError:
            continue
        cached = _cover_path_cache.get(folder)
        if cached is not None and cached[0] == st.st_mtime_ns:
            if cached[1] is not None:
                return cached[1]
            continue
        found = None
        try:
            for f in os.listdir(folder):
                f_lower = f.lower()
                if f_lower.startswith("cover."):
                    ext = f_lower.split(".")[-1]
                    if ext in ("png", "jpg", "jpeg"):
                        found = os.path.join(folder, f)
                        break
        except Exception:
            pass
        _cover_path_cache[folder] = (st.st_mtime_ns, found)
        if found is not None:
            return found
    return None


def validate_safe_name(name: str, label: str = "Name") -> str:
    """Validates that a repertoire or profile name cannot traverse directories."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{label} must be a non-empty string.")
    if "\x00" in name or "/" in name or "\\" in name or name.strip() in (".", ".."):
        raise ValueError(f"Invalid {label}: {name!r}")
    return name


def write_json_atomic(path: str, data: dict, indent: int = 4) -> None:
    """Atomically writes a JSON file via a temporary file in the same directory."""
    import tempfile
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def get_repertoire_dir(repo_name, is_test=None):
    """
    Returns the path to the repertoire's specific folder.
    Now more robust: if is_test is None, it checks both the regular and test subfolders.
    """
    validate_safe_name(repo_name, "Repertoire name")
    repo_base = os.path.join(_u().get_user_dir(), "repertoires")
    
    # If is_test is explicitly provided, respect it
    if is_test is True:
        return os.path.join(repo_base, "test", repo_name)
    elif is_test is False:
        return os.path.join(repo_base, repo_name)
        
    # If is_test is None, we probe both locations
    regular_path = os.path.join(repo_base, repo_name)
    if os.path.isdir(regular_path):
        return regular_path
    test_path = os.path.join(repo_base, "test", repo_name)
    if os.path.isdir(test_path):
        return test_path

    # Fallback for frozen executable if app was installed to Program Files
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        exe_regular = os.path.join(exe_dir, "repertoires", repo_name)
        exe_test = os.path.join(exe_dir, "repertoires", "test", repo_name)
        if os.path.exists(exe_regular) and os.path.isdir(exe_regular):
            return exe_regular
        if os.path.exists(exe_test) and os.path.isdir(exe_test):
            return exe_test
            
        if hasattr(sys, '_MEIPASS'):
            mei_regular = os.path.join(sys._MEIPASS, "repertoires", repo_name)
            mei_test = os.path.join(sys._MEIPASS, "repertoires", "test", repo_name)
            if os.path.exists(mei_regular) and os.path.isdir(mei_regular):
                return mei_regular
            if os.path.exists(mei_test) and os.path.isdir(mei_test):
                return mei_test
        
    # Default fallback if neither exists (using the "test" prefix heuristic for new creations)
    is_test_by_name = repo_name.lower().startswith("test")
    if is_test_by_name:
        return test_path
    else:
        return regular_path

def get_repertoire_db_path(repo_name, is_test=None):
    """
    Returns the path to the repertoire's .db file.
    Uses the robust get_repertoire_dir for lookups.
    """
    # Probing for the directory first
    repo_dir = get_repertoire_dir(repo_name, is_test)
    return os.path.join(repo_dir, f"{repo_name}.db")


def initialize_repertoire_assets(repo_dir):
    """Creates the default PGN files and Tactics folder for a new repertoire."""
    if not os.path.exists(repo_dir):
        os.makedirs(repo_dir)
        
    assets = [
        "Model Games.pgn",
        "Typical Motives.pgn"
    ]
    
    for asset in assets:
        path = os.path.join(repo_dir, asset)
        if not os.path.exists(path):
            with open(path, "w") as f:
                f.write("") # Create empty file
                
    tactics_dir = os.path.join(repo_dir, "Tactics")
    if not os.path.exists(tactics_dir):
        os.makedirs(tactics_dir)
        tactics_pgn = os.path.join(tactics_dir, "Tactics.pgn")
        with open(tactics_pgn, "w") as f:
            f.write("")

def migrate_repertoire_storage():
    """Migrates existing .db files in the repertoires/ directory to their own subfolders."""
    repo_base = os.path.join(_u().get_user_dir(), "repertoires")
    if not os.path.exists(repo_base):
        return
        
    # Get all .db files directly in the repertoires folder
    legacy_files = [f for f in os.listdir(repo_base) if f.endswith(".db") and os.path.isfile(os.path.join(repo_base, f))]
    
    if not legacy_files:
        return # Nothing to migrate
        
    print(f"INFO: Migrating {len(legacy_files)} legacy repertoires to new folder structure...")
    
    import shutil
    
    for f in legacy_files:
        repo_name = f[:-3]
        old_db_path = os.path.join(repo_base, f)
        
        is_test = repo_name.lower().startswith("test")
        new_dir = get_repertoire_dir(repo_name, is_test)
        new_db_path = get_repertoire_db_path(repo_name, is_test)
        
        try:
            if not os.path.exists(new_dir):
                os.makedirs(new_dir)
                
            shutil.move(old_db_path, new_db_path)
            
            # Check for auxiliary files (WAL, SHM)
            for ext in [".db-wal", ".db-shm"]:
                old_aux = os.path.join(repo_base, f"{repo_name}{ext}")
                new_aux = os.path.join(new_dir, f"{repo_name}{ext}")
                if os.path.exists(old_aux):
                    shutil.move(old_aux, new_aux)
                    
            # Initialize assets
            initialize_repertoire_assets(new_dir)
            
        except Exception as e:
            print(f"ERROR: Failed to migrate repertoire {repo_name}: {e}")


def is_public_version() -> bool:
    """
    Returns True if running the public release/version, False if private.
    Checks:
    1. Environment variable FENIX_SHARE_BUILD == '1', FENIX_PUBLIC_BUILD == '1', or APP_BUILD_TYPE == 'Public'
    2. Bundled 'PUBLIC_VERSION' or 'public.flag' file in base path or exe path
    3. config.json 'is_public' setting (explicitly True/False)
    4. Marker file in user path
    """
    env_share = os.environ.get('FENIX_SHARE_BUILD') == '1'
    env_public = os.environ.get('FENIX_PUBLIC_BUILD') == '1'
    env_build_type = os.environ.get('APP_BUILD_TYPE', '').lower() == 'public'
    if env_share or env_public or env_build_type:
        return True

    # Check for marker file in app bundle first (_u().get_base_path() or exe dir)
    bundle_dirs = [_u().get_base_path()]
    if getattr(sys, 'frozen', False):
        bundle_dirs.append(os.path.dirname(sys.executable))
    for dir_path in bundle_dirs:
        if os.path.exists(os.path.join(dir_path, "PUBLIC_VERSION")) or os.path.exists(os.path.join(dir_path, "public.flag")):
            return True

    # Check config.json in user dir or base dir
    for dir_path in [_u().get_user_dir(), _u().get_base_path()]:
        config_path = os.path.join(dir_path, "config.json")
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    if cfg.get("is_public") is False:
                        return False
                    if cfg.get("is_public") is True:
                        return True
            except Exception:
                pass

    # Check for marker file in user_dir
    if os.path.exists(os.path.join(_u().get_user_dir(), "PUBLIC_VERSION")) or os.path.exists(os.path.join(_u().get_user_dir(), "public.flag")):
        return True

    return False


def get_msix_package_family_name() -> Optional[str]:
    """
    Returns the Windows MSIX Package Family Name (e.g. 'TakaisChess.OpeningFenixChess_re6rtymtb0s24')
    if the current process is running inside an MSIX package, else None.
    """
    if sys.platform != 'win32':
        return None

    try:
        import ctypes
        length = ctypes.c_uint32(0)
        rc = ctypes.windll.kernel32.GetCurrentPackageFamilyName(ctypes.byref(length), None)
        # ERROR_INSUFFICIENT_BUFFER (122) means the process has a package family name
        if rc == 122 and length.value > 0:
            buf = ctypes.create_unicode_buffer(length.value)
            rc2 = ctypes.windll.kernel32.GetCurrentPackageFamilyName(ctypes.byref(length), buf)
            if rc2 == 0 and buf.value:
                return buf.value
    except Exception:
        pass

    return None


def get_real_temp_dir() -> str:
    """
    Returns a non-virtualized physical temp directory suitable for passing paths to
    external processes (e.g. headless Edge/Chrome) when running inside MSIX.
    Falls back to tempfile.gettempdir() outside MSIX or on error.
    """
    try:
        pfn = _u().get_msix_package_family_name()
        if pfn:
            local_appdata = os.getenv("LOCALAPPDATA") or os.path.expanduser("~")
            real_tmp = os.path.join(local_appdata, "Packages", pfn, "LocalCache", "Local", "Temp")
            os.makedirs(real_tmp, exist_ok=True)
            return real_tmp
    except Exception:
        pass

    return tempfile.gettempdir()


def is_store_version() -> bool:
    """
    Returns True if running as a Microsoft Store (MSIX) package.
    Checks:
    1. Environment variable FENIX_STORE_BUILD == '1'
    2. Bundled 'STORE_VERSION' or 'store.flag' file in base path or exe path
    3. Windows MSIX package identity via GetCurrentPackageFullName
    """
    if os.environ.get('FENIX_STORE_BUILD') == '1':
        return True

    bundle_dirs = [_u().get_base_path()]
    if getattr(sys, 'frozen', False):
        bundle_dirs.append(os.path.dirname(sys.executable))
    for dir_path in bundle_dirs:
        if os.path.exists(os.path.join(dir_path, "STORE_VERSION")) or os.path.exists(os.path.join(dir_path, "store.flag")):
            return True

    if sys.platform == 'win32':
        try:
            import ctypes
            length = ctypes.c_uint32(0)
            # ERROR_INSUFFICIENT_BUFFER (122) means the process has a package identity (MSIX)
            # APPMODEL_ERROR_NO_PACKAGE (15700) means it does not
            rc = ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(length), None)
            if rc in (0, 122):
                return True
        except Exception:
            pass

    return False


def is_example_repertoire(name: str) -> bool:
    """
    Returns True if the repertoire name indicates an example/sample course/repertoire.
    """
    if not name:
        return False
    name_lower = name.lower()
    return "example" in name_lower or "sample" in name_lower


def filter_repertoires_by_build_type(repo_names: list[str]) -> list[str]:
    """
    Filters repertoires based on the build type.
    All user-created and seeded repertoires in the user directory remain visible.
    """
    return list(repo_names)

