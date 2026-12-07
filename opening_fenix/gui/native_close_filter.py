import sys
from typing import Optional, Callable
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication, QDialog
from PyQt6.QtCore import QTimer, QCoreApplication

def _is_deleted(obj) -> bool:
    return isinstance(obj, sip.simplewrapper) and sip.isdeleted(obj)


def _widget_depth(widget) -> int:
    depth = 0
    cur = widget
    while cur is not None and not _is_deleted(cur):
        try:
            cur = cur.parentWidget()
        except Exception:
            break
        if cur is not None:
            depth += 1
    return depth


def _reject_dialogs_deepest_first(exclude=None) -> None:
    app = QApplication.instance()
    if app is None:
        return
    dialogs = [
        w for w in list(app.topLevelWidgets())
        if w is not None and not _is_deleted(w) and isinstance(w, QDialog) and w != exclude
    ]
    dialogs.sort(key=_widget_depth, reverse=True)
    for dlg in dialogs:
        if not _is_deleted(dlg):
            try:
                dlg.reject()
            except Exception:
                pass


def close_all_windows_and_quit() -> None:
    """Close/reject all modal dialogs deepest-first, close main windows, and quit QApplication."""
    from opening_fenix.core.utils import request_app_exit

    request_app_exit(True)
    app = QApplication.instance()
    if app is None:
        return

    widgets = [w for w in list(app.topLevelWidgets()) if w is not None and not _is_deleted(w)]
    dialogs = [w for w in widgets if isinstance(w, QDialog)]
    others = [w for w in widgets if not isinstance(w, QDialog)]
    dialogs.sort(key=_widget_depth, reverse=True)

    for dlg in dialogs:
        if not _is_deleted(dlg):
            try:
                dlg.close()
            except Exception:
                pass
        if not _is_deleted(dlg):
            try:
                dlg.reject()
            except Exception:
                pass

    for win in others:
        if not _is_deleted(win):
            try:
                win.close()
            except Exception:
                pass

    app.quit()


if sys.platform == 'win32':
    import ctypes
    from ctypes import wintypes
    from PyQt6.QtCore import QAbstractNativeEventFilter

    _WM_CLOSE = 0x0010
    _WM_SYSCOMMAND = 0x0112
    _WM_ENDSESSION = 0x0016
    _SC_CLOSE = 0xF060
    import ctypes as _ctypes

    class _WindowsMSG(ctypes.Structure):
        _fields_ = [
            ('hwnd', wintypes.HWND),
            ('message', wintypes.UINT),
            ('wParam', wintypes.WPARAM),
            ('lParam', wintypes.LPARAM),
            ('time', wintypes.DWORD),
            ('pt_x', wintypes.LONG),
            ('pt_y', wintypes.LONG),
        ]

    _MSG_FIELD_OFFSET = _WindowsMSG.message.offset

    class ModalTaskbarCloseFilter(QAbstractNativeEventFilter):
        def __init__(self, dialog: QDialog, cleanup_fn: Optional[Callable[[], None]] = None):
            super().__init__()
            self.dialog = dialog
            self.cleanup_fn = cleanup_fn
            self._triggered = False

        def _trigger_shutdown(self, delay_ms: int) -> None:
            from opening_fenix.core.utils import is_app_exit_requested, request_app_exit

            self._triggered = True
            request_app_exit(True)
            _reject_dialogs_deepest_first(exclude=self.dialog)
            if self.cleanup_fn:
                try:
                    self.cleanup_fn()
                except Exception:
                    pass
            try:
                if self.dialog is not None and not _is_deleted(self.dialog):
                    self.dialog.reject()
            except Exception:
                pass
            QTimer.singleShot(
                delay_ms,
                lambda: close_all_windows_and_quit() if is_app_exit_requested() else None,
            )

        def nativeEventFilter(self, eventType, message):
            try:
                if self._triggered:
                    return False, 0
                if self.dialog is None or _is_deleted(self.dialog):
                    return False, 0
                if eventType in ('windows_generic_MSG', 'windows_dispatcher_MSG'):
                    ptr = int(message)
                    msg_id = _ctypes.c_uint.from_address(ptr + _MSG_FIELD_OFFSET).value
                    if msg_id not in (_WM_CLOSE, _WM_SYSCOMMAND, _WM_ENDSESSION):
                        return False, 0
                    msg = _WindowsMSG.from_address(ptr)

                    if msg.message == _WM_ENDSESSION:
                        if msg.wParam == 0:
                            return False, 0
                        self._trigger_shutdown(delay_ms=0)
                        return True, 0

                    is_close = (msg.message == _WM_CLOSE) or (
                        msg.message == _WM_SYSCOMMAND and (msg.wParam & 0xFFF0) == _SC_CLOSE
                    )
                    if is_close:
                        # Check if the close event is directed at the dialog itself (e.g. user clicked 'X' on dialog title bar)
                        target_hwnd = msg.hwnd
                        dialog_hwnd = None
                        try:
                            if not _is_deleted(self.dialog):
                                dialog_hwnd = int(self.dialog.winId())
                        except Exception:
                            pass

                        from PyQt6.QtWidgets import QWidget
                        target_widget = QWidget.find(target_hwnd) if target_hwnd else None

                        active_modal = QApplication.activeModalWidget()
                        target_blocked_by_other_modal = (
                            active_modal is not None
                            and not _is_deleted(active_modal)
                            and active_modal != target_widget
                            and (target_widget is None or not active_modal.isAncestorOf(target_widget))
                        )

                        if not target_blocked_by_other_modal and (
                            (dialog_hwnd and target_hwnd == dialog_hwnd)
                            or (
                                target_widget
                                and not _is_deleted(target_widget)
                                and not _is_deleted(self.dialog)
                                and (
                                    target_widget == self.dialog
                                    or self.dialog.isAncestorOf(target_widget)
                                    or isinstance(target_widget, QDialog)
                                )
                            )
                        ):
                            # Normal dialog close/cancel. Let Qt handle it via closeEvent/reject.
                            return False, 0

                        self._trigger_shutdown(delay_ms=10)
                        return True, 0
            except KeyboardInterrupt:
                try:
                    app = QApplication.instance()
                    if app is not None:
                        QTimer.singleShot(0, app.quit)
                except Exception:
                    pass
                return False, 0
            except BaseException:
                return False, 0
            return False, 0

def install_taskbar_close_filter(dialog: QDialog, cleanup_fn: Optional[Callable[[], None]] = None):
    if sys.platform == 'win32':
        try:
            flt = ModalTaskbarCloseFilter(dialog, cleanup_fn)
            QCoreApplication.instance().installNativeEventFilter(flt)
            return flt
        except Exception:
            return None
    return None

def uninstall_taskbar_close_filter(flt):
    if sys.platform == 'win32' and flt is not None:
        try:
            QCoreApplication.instance().removeNativeEventFilter(flt)
        except Exception:
            pass
