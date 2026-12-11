import os
import sys
import time
import json
import shutil
import zipfile
import tempfile
import platform
import urllib.request
import urllib.error
from typing import Optional, Tuple
from PyQt6.QtCore import QThread, pyqtSignal, QObject

from opening_fenix.core.utils import get_default_user_dir, safe_urlopen
from opening_fenix.core.services.update_service import get_config_dict, save_config_dict
from opening_fenix.core.logger import logger


STOCKFISH_API_LATEST = "https://api.github.com/repos/official-stockfish/Stockfish/releases/latest"
STOCKFISH_FALLBACK_URL = "https://github.com/official-stockfish/Stockfish/releases/latest/download/stockfish-windows-x86-64-universal.zip"
STOCKFISH_FALLBACK_NAME = "stockfish-windows-x86-64-universal.zip"


def get_engines_dir() -> str:
    """Returns the dedicated directory where chess engine executables are stored."""
    user_dir = get_default_user_dir()
    engines_dir = os.path.join(user_dir, "engines")
    os.makedirs(engines_dir, exist_ok=True)
    return engines_dir


def is_engine_valid(engine_path: Optional[str]) -> bool:
    """
    Checks if the provided path points to a valid, existing executable file.
    """
    if not engine_path or not isinstance(engine_path, str):
        return False
    clean_path = engine_path.strip().strip('"\'')
    if not clean_path or not os.path.isfile(clean_path):
        return False
    
    # On Windows, check for executable extension
    if sys.platform == "win32":
        ext = os.path.splitext(clean_path)[1].lower()
        if ext not in (".exe", ".bat", ".cmd"):
            return False
    else:
        if not os.access(clean_path, os.X_OK):
            return False
            
    return True


def select_stockfish_windows_asset(assets: list) -> Tuple[Optional[str], Optional[str]]:
    """
    Selects the best official Stockfish Windows .zip release asset for the current CPU architecture.
    Returns (browser_download_url, asset_name) or (None, None) if no matching asset is found.
    """
    if not isinstance(assets, list):
        return None, None

    machine = platform.machine().lower()
    is_arm64 = machine in ("arm64", "aarch64")

    win_candidates = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name", "")
        low = name.lower()
        url = asset.get("browser_download_url")
        if low.endswith(".zip") and "windows" in low and url:
            win_candidates.append((name, url))

    if not win_candidates:
        return None, None

    if is_arm64:
        arm_candidates = [(n, u) for n, u in win_candidates if "arm64" in n.lower()]
        for pref in ("universal", "arm64"):
            for name, url in arm_candidates:
                if pref in name.lower():
                    return url, name
        if arm_candidates:
            return arm_candidates[0][1], arm_candidates[0][0]

    x64_candidates = [(n, u) for n, u in win_candidates if "x86-64" in n.lower()]
    if x64_candidates:
        for pref in ("universal", "avx2", "modern"):
            for name, url in x64_candidates:
                if pref in name.lower():
                    return url, name
        return x64_candidates[0][1], x64_candidates[0][0]

    return win_candidates[0][1], win_candidates[0][0]


def get_latest_stockfish_asset_url(timeout: int = 6) -> Tuple[str, str]:
    """
    Queries GitHub Releases API for the latest Stockfish Windows binary asset.
    Returns (download_url, asset_name).
    Falls back to a verified direct download URL if the API is unavailable or rate-limited.
    """
    try:
        req = urllib.request.Request(
            STOCKFISH_API_LATEST,
            headers={"User-Agent": "OpeningFenix-App"}
        )
        with safe_urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                url, name = select_stockfish_windows_asset(data.get("assets", []))
                if url and name:
                    logger.info(f"Resolved Stockfish release asset: {name}")
                    return url, name
    except Exception as e:
        logger.warning(f"Could not fetch latest Stockfish release via GitHub API ({e}), using fallback URL.")

    return STOCKFISH_FALLBACK_URL, STOCKFISH_FALLBACK_NAME


class StockfishDownloaderWorker(QThread):
    """
    Background worker thread that streams official Stockfish release zip from GitHub,
    extracts the executable into the app's engines directory, and saves it to config.json.
    """
    progress = pyqtSignal(int, int)  # (downloaded_bytes, total_bytes)
    status = pyqtSignal(str)         # Status text
    finished = pyqtSignal(str)       # Extracted executable path
    error = pyqtSignal(str)

    def __init__(
        self,
        parent: Optional[QObject] = None,
        target_dir: Optional[str] = None,
        download_url: Optional[str] = None,
        asset_name: Optional[str] = None,
        old_engine_path: Optional[str] = None,
        delete_old_engine: bool = False,
    ):
        super().__init__(parent)
        self.target_dir = target_dir or get_engines_dir()
        self.explicit_download_url = download_url
        self.explicit_asset_name = asset_name
        self.old_engine_path = old_engine_path
        self.delete_old_engine = delete_old_engine
        self.old_engine_deleted = False
        self.old_engine_delete_error: Optional[str] = None
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        temp_zip_path = None
        staged_exe_path = None
        try:
            if self.explicit_download_url:
                download_url = self.explicit_download_url
                asset_name = self.explicit_asset_name or "stockfish.zip"
            else:
                self.status.emit("Resolving latest official Stockfish release...")
                download_url, asset_name = get_latest_stockfish_asset_url()

            if self._is_cancelled:
                return

            from urllib.parse import urlparse
            parsed = urlparse(download_url)
            if parsed.scheme != "https" or not parsed.netloc:
                raise ValueError(f"Untrusted Stockfish download URL: {download_url}")

            self.status.emit("Connecting to official download server...")
            req = urllib.request.Request(
                download_url,
                headers={"User-Agent": "OpeningFenix-App"}
            )

            fd, temp_zip_path = tempfile.mkstemp(prefix="sf_download_", suffix=".zip")
            os.close(fd)

            with safe_urlopen(req, timeout=30) as resp:
                total_size = int(resp.headers.get("Content-Length", 0))
                downloaded = 0
                last_emitted_downloaded = 0
                last_emit_ts = 0.0
                chunk_size = 1024 * 64

                self.status.emit("Downloading Stockfish...")
                with open(temp_zip_path, "wb") as f_out:
                    while True:
                        if self._is_cancelled:
                            f_out.close()
                            if os.path.exists(temp_zip_path):
                                os.remove(temp_zip_path)
                            return
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            if downloaded > last_emitted_downloaded:
                                self.progress.emit(downloaded, total_size)
                            break
                        f_out.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if last_emit_ts == 0.0 or (total_size > 0 and downloaded >= total_size) or (now - last_emit_ts) >= 0.05:
                            last_emit_ts = now
                            last_emitted_downloaded = downloaded
                            self.progress.emit(downloaded, total_size)

            if self._is_cancelled:
                if os.path.exists(temp_zip_path):
                    os.remove(temp_zip_path)
                return

            # Extract executable from zip
            self.status.emit("Extracting chess engine...")
            os.makedirs(self.target_dir, exist_ok=True)
            extracted_exe_path = None

            with zipfile.ZipFile(temp_zip_path, "r") as zf:
                # Find the main executable inside archive
                exe_members = [
                    m for m in zf.namelist() 
                    if m.lower().endswith(".exe") and not m.startswith("__MACOSX")
                ]

                if not exe_members:
                    raise RuntimeError("No executable (.exe) found inside Stockfish archive.")

                # Choose best member (prefer universal or avx2 if multiple)
                chosen_member = exe_members[0]
                for m in exe_members:
                    if "universal" in m.lower() or "avx2" in m.lower():
                        chosen_member = m
                        break

                exe_filename = os.path.basename(chosen_member)
                if not exe_filename:
                    exe_filename = "stockfish.exe"

                extracted_exe_path = os.path.join(self.target_dir, exe_filename)
                staged_exe_path = os.path.join(self.target_dir, f".{exe_filename}.{os.getpid()}.tmp")

                # Extract to staging file first, then atomically replace target binary
                with zf.open(chosen_member) as src_file, open(staged_exe_path, "wb") as dst_file:
                    shutil.copyfileobj(src_file, dst_file)

                if not os.path.isfile(staged_exe_path) or os.path.getsize(staged_exe_path) <= 0:
                    raise RuntimeError(f"Extracted engine file is empty: {staged_exe_path}")

                last_replace_err = None
                for attempt in range(5):
                    try:
                        os.replace(staged_exe_path, extracted_exe_path)
                        staged_exe_path = None
                        last_replace_err = None
                        break
                    except PermissionError as perm_err:
                        last_replace_err = perm_err
                        if attempt < 4:
                            time.sleep(0.2)
                if last_replace_err is not None:
                    raise last_replace_err

                # Also extract any accompanying license/copying file if present
                for m in zf.namelist():
                    base_low = os.path.basename(m).lower()
                    if base_low in ("copying.txt", "copying", "license.txt", "license"):
                        lic_path = os.path.join(self.target_dir, "STOCKFISH_LICENSE.txt")
                        try:
                            with zf.open(m) as src_lic, open(lic_path, "wb") as dst_lic:
                                shutil.copyfileobj(src_lic, dst_lic)
                        except Exception:
                            pass

            # Clean up temp file
            if temp_zip_path and os.path.exists(temp_zip_path):
                try:
                    os.remove(temp_zip_path)
                except Exception:
                    pass

            # Verify executable was created
            if not is_engine_valid(extracted_exe_path):
                raise RuntimeError(f"Extracted engine file is invalid or unreadable: {extracted_exe_path}")

            # Save to config.json
            cfg = get_config_dict()
            cfg["engine_path"] = extracted_exe_path
            if self.delete_old_engine:
                cfg["stockfish_update_snooze_until"] = None
            save_config_dict(cfg)
            logger.info(f"Stockfish successfully installed to {extracted_exe_path} and saved to config.json")

            # Remove old Stockfish binary only after new binary is verified and configured
            if self.delete_old_engine and self.old_engine_path:
                try:
                    old_norm = os.path.normcase(os.path.abspath(self.old_engine_path))
                    new_norm = os.path.normcase(os.path.abspath(extracted_exe_path))
                    if old_norm == new_norm:
                        # Same path was atomically replaced in-place via os.replace
                        self.old_engine_deleted = True
                    elif os.path.isfile(self.old_engine_path):
                        del_err = None
                        for attempt in range(3):
                            try:
                                os.remove(self.old_engine_path)
                                self.old_engine_deleted = True
                                del_err = None
                                logger.info(f"Removed old Stockfish binary: {self.old_engine_path}")
                                break
                            except OSError as e:
                                del_err = e
                                if attempt < 2:
                                    time.sleep(0.15)
                        if del_err is not None:
                            self.old_engine_delete_error = str(del_err)
                            logger.warning(f"Could not remove old Stockfish binary {self.old_engine_path}: {del_err}")
                except Exception as del_ex:
                    self.old_engine_delete_error = str(del_ex)
                    logger.warning(f"Error while removing old Stockfish binary {self.old_engine_path}: {del_ex}")

            try:
                from opening_fenix.core.services.stockfish_update_service import invalidate_stockfish_detection_cache
                invalidate_stockfish_detection_cache()
            except Exception:
                pass

            self.status.emit("Stockfish successfully installed!")
            self.finished.emit(extracted_exe_path)

        except Exception as e:
            logger.error(f"Failed to download or extract Stockfish: {e}", exc_info=True)
            if staged_exe_path and os.path.exists(staged_exe_path):
                try:
                    os.remove(staged_exe_path)
                except Exception:
                    pass
            if temp_zip_path and os.path.exists(temp_zip_path):
                try:
                    os.remove(temp_zip_path)
                except Exception:
                    pass
            self.error.emit(str(e))
