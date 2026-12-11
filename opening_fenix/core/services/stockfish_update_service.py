import copy
import datetime
import json
import os
import platform
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QObject, QThread, QTimer, pyqtSignal

from opening_fenix.core.logger import logger
from opening_fenix.core.services.engine_downloader_service import (
    is_engine_valid,
    select_stockfish_windows_asset,
)
from opening_fenix.core.services.update_service import get_config_dict, save_config_dict
from opening_fenix.core.translation import tr_ui
from opening_fenix.core.utils import safe_urlopen

STOCKFISH_GITHUB_REPO = "official-stockfish/Stockfish"
STOCKFISH_RELEASES_API = f"https://api.github.com/repos/{STOCKFISH_GITHUB_REPO}/releases/latest"
STOCKFISH_RELEASES_WEB_LATEST = f"https://github.com/{STOCKFISH_GITHUB_REPO}/releases/latest"

_PREFIX_RE = re.compile(r"^(?:stockfish[\s_-]*|sf[_-]?|v)", re.IGNORECASE)
_VERSION_RE = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?$")
_ID_NAME_SF_RE = re.compile(r"^Stockfish\s+(\d+(?:\.\d+){0,2})$", re.IGNORECASE)

_DETECTION_CACHE_LOCK = threading.Lock()
_DETECTION_CACHE: Dict[Tuple[str, int, int], Optional[Dict[str, Any]]] = {}


def invalidate_stockfish_detection_cache() -> None:
    """Clears the cached local Stockfish UCI detection results."""
    with _DETECTION_CACHE_LOCK:
        _DETECTION_CACHE.clear()


def parse_stockfish_version(v_str: Optional[str]) -> Optional[Tuple[int, int, int]]:
    """
    Parses an official stable Stockfish version or tag (e.g. 'sf_19', 'sf_17.1', 'Stockfish 18', '19')
    into a (major, minor, patch) tuple. Returns None for dev builds, forks, or non-matching strings.
    """
    if not v_str or not isinstance(v_str, str):
        return None
    s = v_str.strip()
    if not s or "dev" in s.lower():
        return None
    cleaned = _PREFIX_RE.sub("", s).strip()
    match = _VERSION_RE.match(cleaned)
    if not match:
        return None
    major, minor, patch = match.groups()
    return (int(major), int(minor) if minor is not None else 0, int(patch) if patch is not None else 0)


def is_newer_stockfish_version(remote_tag: str, local_version: str) -> bool:
    """Returns True iff both versions are valid stable Stockfish versions and remote > local."""
    remote_parsed = parse_stockfish_version(remote_tag)
    local_parsed = parse_stockfish_version(local_version)
    if remote_parsed is None or local_parsed is None:
        return False
    return remote_parsed > local_parsed


def format_stockfish_version(v_str: str) -> str:
    """Formats a Stockfish tag or version string as 'Stockfish <version>'."""
    parsed = parse_stockfish_version(v_str)
    if parsed is None:
        return str(v_str or "").strip()
    major, minor, patch = parsed
    if patch > 0:
        return f"Stockfish {major}.{minor}.{patch}"
    if minor > 0:
        return f"Stockfish {major}.{minor}"
    return f"Stockfish {major}"


def detect_local_stockfish(engine_path: Optional[str]) -> Optional[Dict[str, Any]]:
    """
    Queries the configured engine binary via UCI ('uci\\nquit\\n') to verify whether it is
    an official stable Stockfish release.

    Returns a metadata dict if it is an official stable Stockfish release, or None for
    missing paths, custom/third-party engines, Stockfish forks, or Stockfish dev builds.
    """
    if not is_engine_valid(engine_path):
        return None

    clean_path = str(engine_path).strip().strip("\"'")
    try:
        st = os.stat(clean_path)
        cache_key = (os.path.normcase(os.path.abspath(clean_path)), st.st_mtime_ns, st.st_size)
    except OSError:
        return None

    with _DETECTION_CACHE_LOCK:
        if cache_key in _DETECTION_CACHE:
            cached = _DETECTION_CACHE[cache_key]
            return copy.deepcopy(cached) if cached is not None else None

    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    result: Optional[Dict[str, Any]] = None
    try:
        proc = subprocess.run(
            [clean_path],
            input="uci\nquit\n",
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=5,
            creationflags=creationflags,
        )
        id_name = ""
        id_author = ""
        for line in (proc.stdout or "").splitlines():
            stripped = line.strip()
            if stripped.lower().startswith("id name "):
                id_name = stripped[8:].strip()
            elif stripped.lower().startswith("id author "):
                id_author = stripped[10:].strip()

        m = _ID_NAME_SF_RE.match(id_name)
        author_ok = (not id_author) or ("stockfish" in id_author.lower())
        if m and author_ok:
            ver_str = m.group(1)
            ver_tuple = parse_stockfish_version(ver_str)
            if ver_tuple is not None:
                result = {
                    "is_stockfish": True,
                    "id_name": id_name,
                    "id_author": id_author,
                    "version_str": ver_str,
                    "version_tuple": ver_tuple,
                    "engine_path": clean_path,
                }
    except Exception as e:
        logger.debug(f"detect_local_stockfish failed for {clean_path}: {e}")
        result = None

    with _DETECTION_CACHE_LOCK:
        _DETECTION_CACHE[cache_key] = copy.deepcopy(result) if result is not None else None

    return result


def record_stockfish_update_check_time() -> str:
    """Saves the current timestamp into config.json as last_stockfish_update_check."""
    cfg = get_config_dict()
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cfg["last_stockfish_update_check"] = now_str
    save_config_dict(cfg)
    return now_str


def get_last_stockfish_update_check_time() -> Optional[str]:
    """Returns the last Stockfish update check timestamp string from config.json, or None."""
    cfg = get_config_dict()
    return cfg.get("last_stockfish_update_check")


def should_check_stockfish_updates(manual: bool = False) -> bool:
    """
    Checks whether Stockfish update checking should proceed based on engine validity,
    user preferences, and snooze timers.
    Remains enabled on Microsoft Store builds because the Store does not update Stockfish.
    """
    cfg = get_config_dict()
    if not is_engine_valid(cfg.get("engine_path")):
        return False

    if manual:
        return True

    if cfg.get("stockfish_auto_check_updates") is False:
        return False

    snooze_until_str = cfg.get("stockfish_update_snooze_until")
    if snooze_until_str:
        try:
            snooze_until = datetime.datetime.fromisoformat(snooze_until_str)
            if datetime.datetime.now() < snooze_until:
                return False
        except Exception:
            pass

    return True


def is_stockfish_version_ignored(remote_tag: str) -> bool:
    """Returns True if remote_tag matches a version in stockfish_ignored_versions."""
    cfg = get_config_dict()
    ignored = cfg.get("stockfish_ignored_versions", [])
    if not isinstance(ignored, list):
        return False
    remote_parsed = parse_stockfish_version(remote_tag)
    remote_clean = str(remote_tag or "").strip().lower()
    for entry in ignored:
        if remote_parsed is not None and parse_stockfish_version(str(entry)) == remote_parsed:
            return True
        if str(entry or "").strip().lower() == remote_clean:
            return True
    return False


def set_stockfish_auto_check(enabled: bool) -> None:
    """Enables or disables automatic Stockfish update checks in config.json."""
    cfg = get_config_dict()
    cfg["stockfish_auto_check_updates"] = bool(enabled)
    if enabled:
        cfg["stockfish_update_snooze_until"] = None
    save_config_dict(cfg)


def set_stockfish_snooze_period(snooze_type: str, tag_name: str) -> None:
    """
    Sets snooze timer, ignores a Stockfish version, or permanently disables Stockfish update checks.
    Options: 'next_start', '1_week', '1_month', '1_year', 'ignore', 'never'
    """
    cfg = get_config_dict()
    now = datetime.datetime.now()

    if snooze_type == "1_week":
        cfg["stockfish_update_snooze_until"] = (now + datetime.timedelta(days=7)).isoformat()
    elif snooze_type == "1_month":
        cfg["stockfish_update_snooze_until"] = (now + datetime.timedelta(days=30)).isoformat()
    elif snooze_type == "1_year":
        cfg["stockfish_update_snooze_until"] = (now + datetime.timedelta(days=365)).isoformat()
    elif snooze_type == "next_start":
        cfg["stockfish_update_snooze_until"] = None
    elif snooze_type == "ignore":
        cfg["stockfish_update_snooze_until"] = None
        ignored = cfg.get("stockfish_ignored_versions", [])
        if not isinstance(ignored, list):
            ignored = []
        if tag_name and tag_name not in ignored:
            ignored.append(tag_name)
        cfg["stockfish_ignored_versions"] = ignored
    elif snooze_type == "never":
        cfg["stockfish_auto_check_updates"] = False
        cfg["stockfish_update_snooze_until"] = None

    save_config_dict(cfg)


def release_running_engines_for_update() -> List[Tuple[Any, bool]]:
    """
    Releases any active live EngineThread processes across open top-level windows so the
    Stockfish binary can be safely replaced or deleted on Windows.
    Must be called on the Qt main thread. Returns [(window, was_active), ...].
    """
    released: List[Tuple[Any, bool]] = []
    try:
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return released

        for w in list(app.topLevelWidgets()):
            if isinstance(w, sip.simplewrapper) and sip.isdeleted(w):
                continue
            eng_thread = getattr(w, "engine_thread", None)
            if eng_thread is not None:
                was_active = bool(
                    getattr(w, "btn_engine_toggle", None) is not None
                    and w.btn_engine_toggle.isChecked()
                )
                try:
                    eng_thread.release_engine()
                except Exception as e:
                    logger.debug(f"release_running_engines_for_update warning: {e}")
                released.append((w, was_active))
    except Exception as e:
        logger.debug(f"release_running_engines_for_update error: {e}")
    return released


def apply_updated_engine_path_to_open_windows(
    new_engine_path: str,
    released_windows: Optional[List[Tuple[Any, bool]]] = None,
) -> None:
    """
    Propagates new_engine_path to all open top-level windows' in-memory configs and settings UI,
    and restarts live analysis for any CreatorWindow that was active before the update.
    Must be called on the Qt main thread.
    """
    try:
        from PyQt6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            for w in list(app.topLevelWidgets()):
                if isinstance(w, sip.simplewrapper) and sip.isdeleted(w):
                    continue
                cfg = getattr(w, "config", None)
                if isinstance(cfg, dict):
                    cfg["engine_path"] = new_engine_path
                txt_path = getattr(w, "txt_engine_path", None)
                if txt_path is not None and not (isinstance(txt_path, sip.simplewrapper) and sip.isdeleted(txt_path)):
                    try:
                        txt_path.blockSignals(True)
                        txt_path.setText(new_engine_path)
                        txt_path.blockSignals(False)
                    except Exception:
                        pass
    except Exception as e:
        logger.debug(f"apply_updated_engine_path_to_open_windows UI sync warning: {e}")

    for w, was_active in released_windows or []:
        if isinstance(w, sip.simplewrapper) and sip.isdeleted(w):
            continue
        eng_thread = getattr(w, "engine_thread", None)
        if eng_thread is not None:
            try:
                eng_thread.stop_engine()
                eng_thread.wait(1000)
            except Exception:
                pass
            try:
                w.engine_thread = None
            except Exception:
                pass
        if was_active and hasattr(w, "toggle_engine"):
            try:
                w.toggle_engine(True)
            except Exception as e:
                logger.debug(f"Failed to restart live engine after Stockfish update: {e}")


class StockfishUpdateCheckWorker(QThread):
    """
    Background worker thread that checks whether the user's configured Stockfish binary
    has a newer official release on GitHub (official-stockfish/Stockfish).
    """

    update_found = pyqtSignal(dict)
    no_update_found = pyqtSignal(dict)
    check_error = pyqtSignal(str)

    def __init__(self, manual: bool = False, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.manual = manual

    def run(self):
        try:
            cfg = get_config_dict()
            engine_path = cfg.get("engine_path", "")
            if not is_engine_valid(engine_path):
                self.no_update_found.emit({"reason": "no_engine"})
                return

            if not self.manual and not should_check_stockfish_updates(manual=False):
                return

            local_info = detect_local_stockfish(engine_path)
            if local_info is None:
                self.no_update_found.emit({"reason": "not_stockfish"})
                return

            logger.info(
                f"StockfishUpdateCheckWorker: Checking GitHub releases for Stockfish updates "
                f"(manual={self.manual}, local={local_info['id_name']})..."
            )

            api_data = None
            headers = {"User-Agent": "OpeningFenix-App"}
            token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
            if token:
                headers["Authorization"] = f"Bearer {token}"

            try:
                req = urllib.request.Request(STOCKFISH_RELEASES_API, headers=headers)
                with safe_urlopen(req, timeout=10) as resp:
                    if resp.status == 200:
                        api_data = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    record_stockfish_update_check_time()
                    self.no_update_found.emit({"reason": "not_found"})
                    return
                logger.info(
                    f"StockfishUpdateCheckWorker: GitHub API returned HTTP {e.code}, falling back to web release resolution..."
                )
            except Exception as e:
                logger.info(
                    f"StockfishUpdateCheckWorker: GitHub API request failed ({e}), falling back to web release resolution..."
                )

            if api_data:
                tag_name = api_data.get("tag_name", "")
                title = api_data.get("name") or format_stockfish_version(tag_name)
                body = api_data.get("body", "") or ""
                html_url = api_data.get("html_url", STOCKFISH_RELEASES_WEB_LATEST)
                download_url, asset_name = select_stockfish_windows_asset(api_data.get("assets", []))
            else:
                web_req = urllib.request.Request(
                    STOCKFISH_RELEASES_WEB_LATEST,
                    headers={"User-Agent": "OpeningFenix-App"},
                )
                with safe_urlopen(web_req, timeout=10) as resp:
                    final_url = resp.geturl()
                    m = re.search(r"/tag/([^/?#]+)", final_url)
                    if not m:
                        raise RuntimeError(f"Could not determine Stockfish release tag from {final_url}")
                    tag_name = m.group(1)
                    title = format_stockfish_version(tag_name)
                    body = ""
                    html_url = final_url
                    is_arm64 = platform.machine().lower() in ("arm64", "aarch64")
                    asset_name = (
                        "stockfish-windows-arm64-universal.zip"
                        if is_arm64
                        else "stockfish-windows-x86-64-universal.zip"
                    )
                    download_url = (
                        f"https://github.com/{STOCKFISH_GITHUB_REPO}/releases/download/{tag_name}/{asset_name}"
                    )

            check_time = record_stockfish_update_check_time()
            logger.info(
                f"StockfishUpdateCheckWorker: Check completed at {check_time}. "
                f"Remote tag: {tag_name}, Local: {local_info['id_name']}"
            )

            remote_name = format_stockfish_version(tag_name)
            if is_newer_stockfish_version(tag_name, local_info["version_str"]):
                if not self.manual and is_stockfish_version_ignored(tag_name):
                    logger.info(f"StockfishUpdateCheckWorker: Stockfish version {tag_name} is ignored by user.")
                    self.no_update_found.emit(
                        {
                            "reason": "ignored",
                            "local_name": local_info["id_name"],
                            "remote_name": remote_name,
                        }
                    )
                    return

                release_info = {
                    "version": tag_name,
                    "tag_name": tag_name,
                    "title": title,
                    "body": body,
                    "html_url": html_url,
                    "download_url": download_url,
                    "asset_name": asset_name,
                    "local_version": local_info["version_str"],
                    "local_name": local_info["id_name"],
                    "remote_name": remote_name,
                    "local_engine_path": engine_path,
                }
                self.update_found.emit(release_info)
            else:
                self.no_update_found.emit(
                    {
                        "reason": "up_to_date",
                        "local_name": local_info["id_name"],
                        "remote_name": remote_name,
                    }
                )

        except urllib.error.HTTPError as e:
            record_stockfish_update_check_time()
            if e.code == 404:
                self.no_update_found.emit({"reason": "not_found"})
            elif e.code == 403:
                self.check_error.emit(
                    tr_ui(
                        "update_rate_limited",
                        "GitHub-Anfragelimit vorübergehend erreicht. Bitte versuche es in wenigen Minuten erneut.",
                    )
                )
            else:
                self.check_error.emit(f"HTTP Fehler: {e.code}")
        except Exception as e:
            logger.warning(f"Stockfish update check error: {e}")
            self.check_error.emit(str(e))


class _SessionStockfishUpdateCoordinator(QObject):
    """Coordinates a single automatic background Stockfish update check and notification per app session."""

    def __init__(self):
        super().__init__()
        self.check_started: bool = False
        self.check_finished: bool = False
        self.prompt_shown: bool = False
        self.pending_release: Optional[Dict[str, Any]] = None
        self.worker: Optional[StockfishUpdateCheckWorker] = None
        self._listener_owner: Optional[Any] = None
        self._listener_callback: Optional[Callable[[Dict[str, Any]], None]] = None
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._on_app_about_to_quit)

    def start_or_attach(
        self,
        owner: Any,
        on_update_found: Callable[[Dict[str, Any]], None],
    ) -> None:
        if self.prompt_shown:
            return

        self._listener_owner = owner
        self._listener_callback = on_update_found

        if self.pending_release is not None:
            if QCoreApplication.instance() is not None:
                QTimer.singleShot(0, self._deliver_pending)
            else:
                self._deliver_pending()
            return

        if self.check_finished:
            return

        if self.worker is not None and not sip.isdeleted(self.worker) and self.worker.isRunning():
            return

        if self.check_started:
            return

        self.check_started = True
        if not should_check_stockfish_updates(manual=False):
            self.check_finished = True
            return

        worker = StockfishUpdateCheckWorker(manual=False, parent=self)
        self.worker = worker
        worker.update_found.connect(self._on_worker_update_found)
        worker.no_update_found.connect(self._on_worker_no_update)
        worker.check_error.connect(self._on_worker_error)
        worker.finished.connect(self._on_worker_finished)
        worker.start(QThread.Priority.LowPriority)

    def _on_worker_update_found(self, release_info: Dict[str, Any]) -> None:
        self.check_finished = True
        if self.prompt_shown:
            return
        self.pending_release = copy.deepcopy(release_info)
        self._deliver_pending()

    def _on_worker_no_update(self, _info: dict) -> None:
        self.check_finished = True

    def _on_worker_error(self, _error_msg: str) -> None:
        self.check_finished = True

    def _on_worker_finished(self) -> None:
        self.check_finished = True
        if self.worker is not None and not sip.isdeleted(self.worker) and not self.worker.isRunning():
            self.worker.deleteLater()
            self.worker = None

    def _on_app_about_to_quit(self) -> None:
        if (
            self.worker is not None
            and not (isinstance(self.worker, sip.simplewrapper) and sip.isdeleted(self.worker))
            and self.worker.isRunning()
        ):
            try:
                self.worker.requestInterruption()
                if not self.worker.wait(1500) and not (
                    isinstance(self.worker, sip.simplewrapper) and sip.isdeleted(self.worker)
                ):
                    self.worker.setParent(None)
            except Exception:
                pass

    def _deliver_pending(self) -> None:
        if self.prompt_shown or self.pending_release is None:
            return
        owner = self._listener_owner
        callback = self._listener_callback
        if owner is None or callback is None:
            return
        if isinstance(owner, sip.simplewrapper) and sip.isdeleted(owner):
            return
        if callable(callback):
            callback(copy.deepcopy(self.pending_release))

    def consume_prompt(self) -> bool:
        if self.prompt_shown:
            return False
        self.prompt_shown = True
        self.pending_release = None
        return True

    def reset(self) -> None:
        if self.worker is not None and not sip.isdeleted(self.worker):
            try:
                if self.worker.isRunning():
                    self.worker.wait(1000)
            except Exception:
                pass
            if not sip.isdeleted(self.worker) and not self.worker.isRunning():
                self.worker.deleteLater()
        self.check_started = False
        self.check_finished = False
        self.prompt_shown = False
        self.pending_release = None
        self.worker = None
        self._listener_owner = None
        self._listener_callback = None


_session_sf_coordinator: Optional[_SessionStockfishUpdateCoordinator] = None


def get_session_stockfish_update_coordinator() -> _SessionStockfishUpdateCoordinator:
    global _session_sf_coordinator
    if _session_sf_coordinator is None or sip.isdeleted(_session_sf_coordinator):
        _session_sf_coordinator = _SessionStockfishUpdateCoordinator()
    return _session_sf_coordinator


def start_session_stockfish_update_check(
    owner: Any,
    on_update_found: Callable[[Dict[str, Any]], None],
) -> None:
    """Starts or attaches to the session-wide automatic Stockfish update check."""
    get_session_stockfish_update_coordinator().start_or_attach(owner, on_update_found)


def consume_session_stockfish_update_prompt() -> bool:
    """Claims the single Stockfish update notification slot for this session."""
    return get_session_stockfish_update_coordinator().consume_prompt()


def has_session_stockfish_update_prompt_been_shown() -> bool:
    """Returns whether a Stockfish update prompt has already been shown this session."""
    return get_session_stockfish_update_coordinator().prompt_shown


def reset_session_stockfish_update_state() -> None:
    """Resets in-memory session Stockfish update state (intended for unit tests)."""
    global _session_sf_coordinator
    if _session_sf_coordinator is not None and not sip.isdeleted(_session_sf_coordinator):
        _session_sf_coordinator.reset()
        _session_sf_coordinator.deleteLater()
    _session_sf_coordinator = None
