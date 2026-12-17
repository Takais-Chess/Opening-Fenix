import hashlib
import os
import sys
import tempfile
import time
from typing import Optional

from PyQt6 import sip
from PyQt6.QtCore import QLockFile, QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication, QDialog, QWidget

from opening_fenix.core.logger import logger
from opening_fenix.core.utils import get_default_user_dir

_ACTIVATE_MSG = b"ACTIVATE\n"
_ACK_MSG = b"OK\n"

_TRANSIENT_WINDOW_TYPES = (
    Qt.WindowType.ToolTip,
    Qt.WindowType.Popup,
    Qt.WindowType.SplashScreen,
    Qt.WindowType.SubWindow,
)


def compute_instance_key(scope_dir: Optional[str] = None) -> tuple[str, str]:
    """Return `(lock_filename, ipc_server_name)` uniquely scoped to `scope_dir`."""
    target = scope_dir or get_default_user_dir()
    normalized = os.path.normcase(os.path.abspath(target))
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"opening_fenix_{digest}.lock", f"OpeningFenix_{digest}"


def _is_offscreen_qt() -> bool:
    return os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen"


def _win32_allow_set_foreground_window(pid: Optional[int]) -> bool:
    """Allow an existing process (or ASFW_ANY) to take foreground focus on Windows."""
    if sys.platform != "win32" or _is_offscreen_qt():
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
        user32.AllowSetForegroundWindow.restype = wintypes.BOOL
        target_pid = int(pid) if pid and pid > 0 else 0xFFFFFFFF
        return bool(user32.AllowSetForegroundWindow(wintypes.DWORD(target_pid)))
    except Exception:
        return False


def _win32_activate_hwnd(hwnd: int) -> bool:
    """Restore if iconic and bring a Win32 window handle to the foreground."""
    if sys.platform != "win32" or _is_offscreen_qt() or not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        hwnd_w = wintypes.HWND(int(hwnd))
        sw_show = 5
        sw_restore = 9
        if user32.IsIconic(hwnd_w):
            user32.ShowWindow(hwnd_w, sw_restore)
        else:
            user32.ShowWindow(hwnd_w, sw_show)

        user32.BringWindowToTop(hwnd_w)
        if user32.SetForegroundWindow(hwnd_w):
            return True

        fg_hwnd = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(wintypes.DWORD(fg_tid), wintypes.DWORD(cur_tid), True))
            try:
                user32.BringWindowToTop(hwnd_w)
                return bool(user32.SetForegroundWindow(hwnd_w))
            finally:
                if attached:
                    user32.AttachThreadInput(wintypes.DWORD(fg_tid), wintypes.DWORD(cur_tid), False)
        return False
    except Exception:
        return False


def _win32_focus_process_windows(pid: int) -> bool:
    """Fallback: enumerate visible top-level windows for `pid` and focus the primary one."""
    if sys.platform != "win32" or _is_offscreen_qt() or not pid or pid <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        user32.EnumWindows.argtypes = [enum_proc_type, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsWindowEnabled.argtypes = [wintypes.HWND]
        user32.IsWindowEnabled.restype = wintypes.BOOL
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long

        gwl_exstyle = -20
        ws_ex_toolwindow = 0x00000080
        normal_hwnds: list[int] = []
        tool_hwnds: list[int] = []

        @enum_proc_type
        def _callback(hwnd, _lparam):
            win_pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
            if int(win_pid.value) != int(pid):
                return True
            if not user32.IsWindowVisible(hwnd):
                return True
            ex_style = user32.GetWindowLongW(hwnd, gwl_exstyle)
            is_tool = bool(ex_style & ws_ex_toolwindow)
            is_enabled = bool(user32.IsWindowEnabled(hwnd))
            target_list = tool_hwnds if is_tool else normal_hwnds
            if is_enabled:
                target_list.insert(0, int(hwnd))
            else:
                target_list.append(int(hwnd))
            return True

        user32.EnumWindows(_callback, 0)
        candidates = normal_hwnds or tool_hwnds
        if not candidates:
            return False
        return _win32_activate_hwnd(candidates[0])
    except Exception:
        return False


def _widget_parent_depth(widget: QWidget) -> int:
    depth = 0
    cur = widget
    while cur is not None and not sip.isdeleted(cur):
        try:
            cur = cur.parentWidget()
        except Exception:
            break
        if cur is not None:
            depth += 1
    return depth


def _is_activatable_window(widget: object) -> bool:
    if widget is None or sip.isdeleted(widget):
        return False
    if not isinstance(widget, QWidget):
        return False
    if not widget.isWindow() or not widget.isVisible():
        return False
    if widget.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
        return False
    wtype = widget.windowType()
    if wtype in _TRANSIENT_WINDOW_TYPES:
        return False
    return True


def bring_existing_window_to_front(
    app: Optional[QApplication] = None,
    _retries_left: int = 4,
) -> Optional[QWidget]:
    """
    Restore and raise visible application windows, activating the topmost window/dialog.
    Preserves maximized state when un-minimizing.
    """
    app = app or QApplication.instance()
    if app is None:
        return None

    candidates = [w for w in list(app.topLevelWidgets()) if _is_activatable_window(w)]
    if not candidates:
        if _retries_left > 0:
            QTimer.singleShot(
                250,
                lambda: bring_existing_window_to_front(app=app, _retries_left=_retries_left - 1),
            )
        return None

    active_modal = app.activeModalWidget()
    if not _is_activatable_window(active_modal):
        active_modal = None

    candidates.sort(
        key=lambda w: (
            1 if w is active_modal else 0,
            1 if isinstance(w, QDialog) else 0,
            1 if type(w).__name__ != "MainWindow" else 0,
            _widget_parent_depth(w),
        )
    )

    for w in candidates:
        if sip.isdeleted(w):
            continue
        state = w.windowState()
        if state & Qt.WindowState.WindowMinimized:
            w.setWindowState((state & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        if not w.isVisible():
            w.show()
        w.raise_()

    target = candidates[-1]
    if not sip.isdeleted(target):
        target.activateWindow()
        if sys.platform == "win32" and not _is_offscreen_qt():
            try:
                if not target.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
                    _win32_activate_hwnd(int(target.winId()))
            except Exception:
                pass
        return target
    return None


class SingleInstanceGuard(QObject):
    """
    Per-user-directory single-instance lock + local IPC activator.
    If another instance is already running, notifies it to raise its window instead.
    """

    activation_requested = pyqtSignal()

    def __init__(
        self,
        scope_dir: Optional[str] = None,
        lock_dir: Optional[str] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        lock_filename, server_name = compute_instance_key(scope_dir)
        base_lock_dir = lock_dir or tempfile.gettempdir()
        os.makedirs(base_lock_dir, exist_ok=True)
        self.lock_path = os.path.join(base_lock_dir, lock_filename)
        self.server_name = server_name

        self._lock_file = QLockFile(self.lock_path)
        self._lock_file.setStaleLockTime(0)
        self._server: Optional[QLocalServer] = None
        self._acquired = False

    @property
    def is_acquired(self) -> bool:
        return self._acquired

    def _get_lock_owner_pid(self) -> Optional[int]:
        try:
            ok, pid, _host, _app = self._lock_file.getLockInfo()
            if ok and pid and int(pid) > 0:
                return int(pid)
        except Exception:
            pass
        return None

    def try_acquire_or_activate(
        self,
        connect_retries: int = 12,
        retry_delay_ms: int = 120,
        connect_timeout_ms: int = 250,
    ) -> bool:
        """
        Try to acquire the primary instance lock.
        Returns True if acquired (and starts IPC server), or False after signaling
        the already-running instance to come to the foreground.
        """
        if self._acquired:
            return True

        if self._lock_file.tryLock(0):
            self._start_server()
            self._acquired = True
            return True

        existing_pid = self._get_lock_owner_pid()
        attempts = max(1, int(connect_retries))
        for attempt in range(attempts):
            _win32_allow_set_foreground_window(existing_pid)
            if self._send_activate_signal(timeout_ms=connect_timeout_ms):
                return False

            if attempt < attempts - 1 and retry_delay_ms > 0:
                time.sleep(retry_delay_ms / 1000.0)

            if self._lock_file.tryLock(0):
                self._start_server()
                self._acquired = True
                return True

            existing_pid = self._get_lock_owner_pid()

        if existing_pid:
            _win32_focus_process_windows(existing_pid)
        return False

    def _start_server(self) -> bool:
        if self._server is not None:
            return True
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        QLocalServer.removeServer(self.server_name)
        if not server.listen(self.server_name):
            logger.warning(
                f"SingleInstanceGuard: Could not listen on IPC server '{self.server_name}': {server.errorString()}"
            )
            server.deleteLater()
            return False
        server.newConnection.connect(self._on_new_connection)
        self._server = server
        return True

    def _on_new_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                continue
            buf = bytearray()
            state = {"handled": False}

            def _handle_ready_read(s=sock, b=buf, st=state):
                if st["handled"] or sip.isdeleted(s):
                    return
                try:
                    chunk = bytes(s.readAll())
                except Exception:
                    return
                if chunk:
                    b.extend(chunk)
                if b"ACTIVATE" in b:
                    st["handled"] = True
                    try:
                        s.write(_ACK_MSG)
                        s.flush()
                        s.disconnectFromServer()
                    except Exception:
                        pass
                    QTimer.singleShot(0, self.activation_requested.emit)

            def _cleanup_socket(s=sock):
                if not sip.isdeleted(s):
                    try:
                        s.abort()
                    except Exception:
                        pass

            sock.readyRead.connect(_handle_ready_read)
            sock.disconnected.connect(sock.deleteLater)
            QTimer.singleShot(2000, _cleanup_socket)
            if sock.bytesAvailable() > 0:
                _handle_ready_read()

    def _send_activate_signal(self, timeout_ms: int = 250) -> bool:
        sock = QLocalSocket()
        try:
            sock.connectToServer(self.server_name)
            if not sock.waitForConnected(timeout_ms):
                return False
            sock.write(_ACTIVATE_MSG)
            sock.flush()
            sock.waitForBytesWritten(timeout_ms)
            sock.waitForReadyRead(timeout_ms)
            sock.disconnectFromServer()
            return True
        except Exception:
            return False
        finally:
            try:
                sock.abort()
            except Exception:
                pass

    def release(self) -> None:
        """Close the IPC server and release the lock file idempotently."""
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
            try:
                self._server.deleteLater()
            except Exception:
                pass
            self._server = None
            try:
                QLocalServer.removeServer(self.server_name)
            except Exception:
                pass

        if self._acquired:
            try:
                self._lock_file.unlock()
            except Exception:
                pass
            self._acquired = False
