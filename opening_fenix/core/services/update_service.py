import os
import sys
import json
import copy
import re
import hashlib
import threading
import urllib.request
import urllib.error
import datetime
from typing import Optional, Dict, Any, Tuple, List, Callable
from PyQt6.QtCore import QThread, pyqtSignal, QObject, QTimer, QCoreApplication
from PyQt6 import sip

from opening_fenix.core.version import APP_VERSION
from opening_fenix.core.utils import get_user_dir, safe_urlopen, is_store_version
from opening_fenix.core import config_service
from opening_fenix.core.logger import logger
from opening_fenix.core.translation import tr_ui

GITHUB_REPO = "Takais-Chess/Opening-Fenix"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

def parse_version(v_str: str) -> Tuple[int, ...]:
    """
    Parses version strings like 'v1.0.0', '1.2.3', 'v2.2.0-beta' into numeric tuples like (1, 0, 0).
    """
    if not v_str:
        return (0, 0, 0)
    cleaned = re.sub(r'^[vV]', '', str(v_str).strip())
    # Extract numeric components
    match = re.match(r'^(\d+)(?:\.(\d+))?(?:\.(\d+))?', cleaned)
    if match:
        parts = match.groups()
        return tuple(int(p) if p is not None else 0 for p in parts)
    return (0, 0, 0)

def is_newer_version(remote_tag: str, current_version: str = APP_VERSION) -> bool:
    """Returns True if remote_tag is strictly newer than current_version."""
    remote_parsed = parse_version(remote_tag)
    current_parsed = parse_version(current_version)
    return remote_parsed > current_parsed


_INSTALLER_FILENAME_RE = re.compile(
    r"^OpeningFenix_Setup_(?:v)?(\d+(?:\.\d+){1,2})(?:_[A-Za-z0-9-]+)?\.exe$",
    re.IGNORECASE,
)


def cleanup_old_installers(
    temp_dir: Optional[str] = None,
    current_version: str = APP_VERSION,
    keep_filename: Optional[str] = None,
    remove_all_older_or_equal: bool = True,
) -> int:
    """
    Deletes stale OpeningFenix_Setup*.exe installer files from temp_dir whose version
    is <= current_version (or < current_version when remove_all_older_or_equal=False).
    Skips keep_filename and silently ignores locked/in-use files.
    Returns the number of files deleted.
    """
    import tempfile

    target_dir = temp_dir or tempfile.gettempdir()
    if not target_dir or not os.path.isdir(target_dir):
        return 0

    current_parsed = parse_version(current_version)
    keep_norm = os.path.normcase(keep_filename) if keep_filename else None
    removed = 0

    try:
        entries = os.listdir(target_dir)
    except OSError:
        return 0

    for entry in entries:
        if keep_norm and os.path.normcase(entry) == keep_norm:
            continue
        match = _INSTALLER_FILENAME_RE.match(entry)
        if not match:
            continue
        file_version = parse_version(match.group(1))
        should_remove = (
            file_version <= current_parsed if remove_all_older_or_equal else file_version < current_parsed
        )
        if not should_remove:
            continue
        full_path = os.path.join(target_dir, entry)
        if not os.path.isfile(full_path):
            continue
        try:
            os.remove(full_path)
            removed += 1
        except OSError:
            pass

    if removed > 0:
        logger.info(f"Cleaned up {removed} old installer file(s) from {target_dir}")
    return removed

_CONFIG_CACHE_LOCK = threading.Lock()
_CONFIG_CACHE: Dict[str, Any] = {"key": None, "data": None}


def _clean_mojibake(text: str) -> str:
    if not isinstance(text, str) or text.isascii():
        return text
    for _ in range(3):
        try:
            fixed = text.encode("cp1252").decode("utf-8")
            if fixed != text:
                text = fixed
            else:
                break
        except (UnicodeEncodeError, UnicodeDecodeError):
            try:
                fixed = text.encode("latin1").decode("utf-8")
                if fixed != text:
                    text = fixed
                else:
                    break
            except (UnicodeEncodeError, UnicodeDecodeError):
                break
    return text

def get_config_dict() -> Dict[str, Any]:
    return config_service.load_config(user_dir=get_user_dir())


def save_config_dict(cfg: Dict[str, Any]) -> None:
    config_service.save_config(cfg, user_dir=get_user_dir())

class _UpdateSignals(QObject):
    check_completed = pyqtSignal(str)

class _UpdateSignalDispatcher:
    _instance = None

    def _get_obj(self):
        from PyQt6 import sip
        if self._instance is None or sip.isdeleted(self._instance):
            self._instance = _UpdateSignals()
        return self._instance

    @property
    def check_completed(self):
        return self._get_obj().check_completed

update_signals = _UpdateSignalDispatcher()

def record_update_check_time() -> str:
    """
    Saves the current timestamp into config.json as last_update_check, emits signal, and returns the formatted string.
    """
    cfg = get_config_dict()
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cfg["last_update_check"] = now_str
    save_config_dict(cfg)
    try:
        update_signals.check_completed.emit(now_str)
    except Exception:
        pass
    return now_str

def get_last_update_check_time() -> Optional[str]:
    """
    Returns the last update check timestamp string from config.json, or None.
    """
    cfg = get_config_dict()
    return cfg.get("last_update_check")

def should_check_for_updates(manual: bool = False, current_version: str = APP_VERSION) -> bool:
    """
    Checks whether update checking should proceed based on user settings and snooze timers.
    """
    if is_store_version():
        return False

    if manual:
        return True


    cfg = get_config_dict()
    if cfg.get("auto_check_updates") is False:
        return False

    snooze_until_str = cfg.get("update_snooze_until")
    if snooze_until_str:
        try:
            snooze_until = datetime.datetime.fromisoformat(snooze_until_str)
            if datetime.datetime.now() < snooze_until:
                return False
        except Exception:
            pass

    return True

def is_version_ignored(remote_tag: str) -> bool:
    cfg = get_config_dict()
    ignored = cfg.get("ignored_versions", [])
    if isinstance(ignored, list):
        tag_clean = str(remote_tag).strip().lstrip('vV')
        return any(str(ig).strip().lstrip('vV') == tag_clean for ig in ignored)
    return False

def set_snooze_period(snooze_type: str, tag_name: str) -> None:
    """
    Sets snooze timer or ignores a version.
    Options: 'next_start', '1_week', '1_month', '1_year', 'ignore'
    """
    cfg = get_config_dict()
    now = datetime.datetime.now()

    if snooze_type == "1_week":
        until = now + datetime.timedelta(days=7)
        cfg["update_snooze_until"] = until.isoformat()
    elif snooze_type == "1_month":
        until = now + datetime.timedelta(days=30)
        cfg["update_snooze_until"] = until.isoformat()
    elif snooze_type == "1_year":
        until = now + datetime.timedelta(days=365)
        cfg["update_snooze_until"] = until.isoformat()
    elif snooze_type == "next_start":
        cfg["update_snooze_until"] = None
    elif snooze_type == "ignore":
        cfg["update_snooze_until"] = None
        ignored = cfg.get("ignored_versions", [])
        if not isinstance(ignored, list):
            ignored = []
        if tag_name not in ignored:
            ignored.append(tag_name)
        cfg["ignored_versions"] = ignored

    save_config_dict(cfg)

def parse_sha256_sums(content: str, asset_name: str) -> Optional[str]:
    """Parses a SHA256SUMS.txt or single .sha256 file and returns the 64-char hex digest for asset_name."""
    if not content or not asset_name:
        return None
    target_name = os.path.basename(asset_name).lower()
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{64})(?:\s+\*?(.+))?$", line)
        if not m:
            continue
        digest = m.group(1).lower()
        fname = (m.group(2) or "").strip()
        if not fname or os.path.basename(fname).lower() == target_name:
            return digest
    return None


class UpdateCheckWorker(QThread):
    """
    Worker thread that checks GitHub Releases API for the latest release.
    """
    update_found = pyqtSignal(dict)    # Emits release info dict
    no_update_found = pyqtSignal()
    check_error = pyqtSignal(str)

    def __init__(self, manual: bool = False, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.manual = manual

    def run(self):
        try:
            if is_store_version():
                logger.info("UpdateCheckWorker: Microsoft Store build detected; updates are managed by the Microsoft Store.")
                self.no_update_found.emit()
                return
            if not self.manual and not should_check_for_updates(manual=False):
                return
            logger.info(f"UpdateCheckWorker: Checking GitHub releases for updates (manual={self.manual})...")

            api_data = None
            headers = {"User-Agent": "OpeningFenix-App"}
            token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
            if token:
                headers["Authorization"] = f"Bearer {token}"

            # 1. Attempt to query GitHub REST API
            try:
                req = urllib.request.Request(
                    GITHUB_RELEASES_API,
                    headers=headers
                )
                with safe_urlopen(req, timeout=10) as resp:
                    if resp.status == 200:
                        api_data = json.loads(resp.read().decode('utf-8'))
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    record_update_check_time()
                    self.no_update_found.emit()
                    return
                logger.info(f"UpdateCheckWorker: GitHub API returned HTTP {e.code}, falling back to web release resolution...")
            except Exception as e:
                logger.info(f"UpdateCheckWorker: GitHub API request failed ({e}), falling back to web release resolution...")

            checksum_url = None
            if api_data:
                tag_name = api_data.get("tag_name", "")
                title = api_data.get("name", tag_name)
                body = api_data.get("body", "")
                html_url = api_data.get("html_url", f"https://github.com/{GITHUB_REPO}/releases/latest")

                # Look for attached .exe installer asset and optional checksum file
                download_url = None
                asset_name = None
                assets = api_data.get("assets", [])
                for asset in assets:
                    name = asset.get("name", "")
                    if name.lower().endswith(".exe") and download_url is None:
                        download_url = asset.get("browser_download_url")
                        asset_name = name
                for asset in assets:
                    name = asset.get("name", "")
                    name_low = name.lower()
                    if name_low == "sha256sums.txt" or (asset_name and name_low == f"{asset_name.lower()}.sha256"):
                        checksum_url = asset.get("browser_download_url")
                        break
            else:
                # 2. Fallback: Query web redirect to latest release without API rate limits
                web_url = f"https://github.com/{GITHUB_REPO}/releases/latest"
                web_req = urllib.request.Request(web_url, headers={"User-Agent": "OpeningFenix-App"})
                with safe_urlopen(web_req, timeout=10) as resp:
                    final_url = resp.geturl()
                    m = re.search(r'/tag/([^/?#]+)', final_url)
                    if not m:
                        raise RuntimeError(f"Konnte Release-Tag nicht aus {final_url} ermitteln.")
                    tag_name = m.group(1)
                    title = f"Opening Fenix {tag_name}"
                    body = ""
                    html_url = final_url
                    clean_tag = tag_name.lstrip("vV")
                    asset_name = f"OpeningFenix_Setup_v{clean_tag}_Public.exe"
                    download_url = f"https://github.com/{GITHUB_REPO}/releases/download/{tag_name}/{asset_name}"
                    checksum_url = f"https://github.com/{GITHUB_REPO}/releases/download/{tag_name}/SHA256SUMS.txt"

            check_time = record_update_check_time()
            logger.info(f"UpdateCheckWorker: Check completed at {check_time}. Remote tag: {tag_name}, Local version: {APP_VERSION}")

            if is_newer_version(tag_name, APP_VERSION):
                if not self.manual and is_version_ignored(tag_name):
                    logger.info(f"UpdateCheckWorker: Version {tag_name} is ignored by user.")
                    self.no_update_found.emit()
                    return

                release_info = {
                    "version": tag_name,
                    "title": title,
                    "body": body,
                    "html_url": html_url,
                    "download_url": download_url,
                    "asset_name": asset_name,
                    "checksum_url": checksum_url,
                }
                self.update_found.emit(release_info)
            else:
                self.no_update_found.emit()

        except urllib.error.HTTPError as e:
            record_update_check_time()
            if e.code == 404:
                self.no_update_found.emit()
            elif e.code == 403:
                self.check_error.emit(tr_ui("update_rate_limited", "GitHub-Anfragelimit vorübergehend erreicht. Bitte versuche es in wenigen Minuten erneut."))
            else:
                self.check_error.emit(f"HTTP Fehler: {e.code}")
        except Exception as e:
            logger.warning(f"Update check error: {e}")
            self.check_error.emit(str(e))


class _SessionUpdateCoordinator(QObject):
    """Coordinates a single automatic background update check and notification per app session."""

    def __init__(self):
        super().__init__()
        self.check_started: bool = False
        self.check_finished: bool = False
        self.prompt_shown: bool = False
        self.pending_release: Optional[Dict[str, Any]] = None
        self.worker: Optional[UpdateCheckWorker] = None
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
        if not should_check_for_updates(manual=False):
            self.check_finished = True
            return

        worker = UpdateCheckWorker(manual=False, parent=self)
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

    def _on_worker_no_update(self) -> None:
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


_session_coordinator: Optional[_SessionUpdateCoordinator] = None


def get_session_update_coordinator() -> _SessionUpdateCoordinator:
    global _session_coordinator
    if _session_coordinator is None or sip.isdeleted(_session_coordinator):
        _session_coordinator = _SessionUpdateCoordinator()
    return _session_coordinator


def start_session_update_check(
    owner: Any,
    on_update_found: Callable[[Dict[str, Any]], None],
) -> None:
    """Start or attach to the session-wide automatic update check."""
    get_session_update_coordinator().start_or_attach(owner, on_update_found)


def consume_session_update_prompt() -> bool:
    """Claim the single update notification slot for this session.

    Returns True for the caller that should display the update dialog,
    and False if an update notification has already been shown this session.
    """
    return get_session_update_coordinator().consume_prompt()


def has_session_update_prompt_been_shown() -> bool:
    """Return whether an automatic update prompt has already been shown this session."""
    return get_session_update_coordinator().prompt_shown


def reset_session_update_state() -> None:
    """Reset the in-memory session update state (intended for unit tests)."""
    global _session_coordinator
    if _session_coordinator is not None and not sip.isdeleted(_session_coordinator):
        _session_coordinator.reset()
        _session_coordinator.deleteLater()
    _session_coordinator = None


class DownloaderWorker(QThread):
    """
    Worker thread that streams the installer executable to local temp directory.
    """
    progress = pyqtSignal(int, int)  # (downloaded_bytes, total_bytes)
    finished = pyqtSignal(str)       # local file path
    error = pyqtSignal(str)

    def __init__(
        self,
        download_url: str,
        file_name: str,
        parent: Optional[QObject] = None,
        expected_sha256: Optional[str] = None,
        checksum_url: Optional[str] = None,
    ):
        super().__init__(parent)
        self.download_url = download_url
        self.file_name = file_name
        self.expected_sha256 = expected_sha256.strip().lower() if expected_sha256 else None
        self.checksum_url = checksum_url
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    @staticmethod
    def _is_trusted_github_url(url: str) -> bool:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        allowed_hosts = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")
        return parsed.scheme == "https" and any(
            parsed.netloc == h or parsed.netloc.endswith("." + h) for h in allowed_hosts
        )

    def run(self):
        import tempfile
        try:
            if not self._is_trusted_github_url(self.download_url):
                raise ValueError(f"Untrusted update download URL: {self.download_url}")

            safe_name = os.path.basename(self.file_name or "")
            if not safe_name or safe_name in (".", ".."):
                raise ValueError(f"Invalid update filename: {self.file_name!r}")

            temp_dir = tempfile.gettempdir()
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                cleanup_old_installers(temp_dir=temp_dir, keep_filename=safe_name)
            dest_path = os.path.join(temp_dir, safe_name)

            req = urllib.request.Request(
                self.download_url,
                headers={"User-Agent": "OpeningFenix-App"}
            )
            hasher = hashlib.sha256()
            with safe_urlopen(req, timeout=30) as resp:
                total_size = int(resp.headers.get('Content-Length', 0))
                downloaded = 0
                chunk_size = 1024 * 64

                with open(dest_path, "wb") as f_out:
                    while True:
                        if self._is_cancelled:
                            f_out.close()
                            if os.path.exists(dest_path):
                                os.remove(dest_path)
                            return
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        f_out.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        self.progress.emit(downloaded, total_size)

            expected = self.expected_sha256
            if not expected and self.checksum_url:
                if self._is_trusted_github_url(self.checksum_url):
                    try:
                        csum_req = urllib.request.Request(
                            self.checksum_url,
                            headers={"User-Agent": "OpeningFenix-App"},
                        )
                        with safe_urlopen(csum_req, timeout=15) as cresp:
                            csum_text = cresp.read().decode("utf-8", errors="replace")
                        expected = parse_sha256_sums(csum_text, safe_name)
                    except Exception as csum_err:
                        logger.warning(f"Checksum manifest unavailable ({csum_err}); skipping SHA-256 verification for compatibility.")
                else:
                    logger.warning(f"Ignoring untrusted checksum URL: {self.checksum_url}")

            if expected:
                actual = hasher.hexdigest().lower()
                if actual != expected:
                    if os.path.exists(dest_path):
                        try:
                            os.remove(dest_path)
                        except OSError:
                            pass
                    raise ValueError(
                        f"Installer SHA-256 verification failed for {safe_name}: expected {expected}, got {actual}"
                    )

            self.finished.emit(dest_path)
        except Exception as e:
            logger.error(f"Download error: {e}")
            self.error.emit(str(e))
