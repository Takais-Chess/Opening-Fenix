import os
import socket
import subprocess
import sys
import threading
import time

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QWidget

from opening_fenix.gui.single_instance import (
    SingleInstanceGuard,
    bring_existing_window_to_front,
    compute_instance_key,
)


def _pump_until(qapp, predicate, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


def test_compute_instance_key_determinism_and_isolation(tmp_path):
    dir_a = tmp_path / "WorkspaceA"
    dir_b = tmp_path / "WorkspaceB"
    dir_a.mkdir()
    dir_b.mkdir()

    lock_a1, srv_a1 = compute_instance_key(str(dir_a))
    lock_a2, srv_a2 = compute_instance_key(str(dir_a) + os.sep)
    lock_b, srv_b = compute_instance_key(str(dir_b))

    assert lock_a1 == lock_a2
    assert srv_a1 == srv_a2
    assert lock_a1 != lock_b
    assert srv_a1 != srv_b
    assert lock_a1.startswith("opening_fenix_") and lock_a1.endswith(".lock")
    assert srv_a1.startswith("OpeningFenix_")


def test_primary_acquires_and_secondary_thread_triggers_activation(qapp, tmp_path):
    scope_dir = tmp_path / "user_a"
    lock_dir = tmp_path / "locks"
    scope_dir.mkdir()
    lock_dir.mkdir()

    primary = SingleInstanceGuard(scope_dir=str(scope_dir), lock_dir=str(lock_dir))
    activated = []
    primary.activation_requested.connect(lambda: activated.append(True))

    try:
        assert primary.try_acquire_or_activate() is True
        assert primary.is_acquired is True

        secondary_results = []

        def _run_secondary():
            secondary = SingleInstanceGuard(scope_dir=str(scope_dir), lock_dir=str(lock_dir))
            secondary_results.append(secondary.try_acquire_or_activate(connect_retries=3, retry_delay_ms=30))
            secondary.release()

        t = threading.Thread(target=_run_secondary, daemon=True)
        t.start()

        assert _pump_until(qapp, lambda: len(activated) == 1 and not t.is_alive(), timeout_s=3.0)
        t.join(timeout=1.0)
        assert secondary_results == [False]
    finally:
        primary.release()


def test_secondary_subprocess_triggers_activation(qapp, tmp_path):
    scope_dir = tmp_path / "user_sub"
    lock_dir = tmp_path / "locks_sub"
    scope_dir.mkdir()
    lock_dir.mkdir()

    primary = SingleInstanceGuard(scope_dir=str(scope_dir), lock_dir=str(lock_dir))
    activated = []
    primary.activation_requested.connect(lambda: activated.append(True))

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys; "
        "from PyQt6.QtCore import QCoreApplication; "
        "from opening_fenix.gui.single_instance import SingleInstanceGuard; "
        "app = QCoreApplication(sys.argv); "
        f"g = SingleInstanceGuard(scope_dir={str(scope_dir)!r}, lock_dir={str(lock_dir)!r}); "
        "ok = g.try_acquire_or_activate(connect_retries=5, retry_delay_ms=50); "
        "g.release(); "
        "sys.exit(0 if not ok else 2)"
    )
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["OPENING_FENIX_USER_DIR"] = str(scope_dir)

    try:
        assert primary.try_acquire_or_activate() is True
        proc = subprocess.Popen([sys.executable, "-c", code], cwd=repo_root, env=env)
        assert _pump_until(qapp, lambda: len(activated) == 1 and proc.poll() is not None, timeout_s=5.0)
        assert proc.wait(timeout=2.0) == 0
    finally:
        primary.release()


def test_stale_lock_recovery(qapp, tmp_path):
    scope_dir = tmp_path / "user_stale"
    lock_dir = tmp_path / "locks_stale"
    scope_dir.mkdir()
    lock_dir.mkdir()

    lock_name, _ = compute_instance_key(str(scope_dir))
    stale_path = lock_dir / lock_name
    stale_path.write_text(f"99999999\nOpeningFenix\n{socket.gethostname()}\n", encoding="utf-8")

    guard = SingleInstanceGuard(scope_dir=str(scope_dir), lock_dir=str(lock_dir))
    try:
        assert guard.try_acquire_or_activate() is True
        assert guard.is_acquired is True
    finally:
        guard.release()


def test_release_allows_reacquire(qapp, tmp_path):
    scope_dir = tmp_path / "user_reacq"
    lock_dir = tmp_path / "locks_reacq"
    scope_dir.mkdir()
    lock_dir.mkdir()

    first = SingleInstanceGuard(scope_dir=str(scope_dir), lock_dir=str(lock_dir))
    assert first.try_acquire_or_activate() is True
    first.release()
    assert first.is_acquired is False

    second = SingleInstanceGuard(scope_dir=str(scope_dir), lock_dir=str(lock_dir))
    try:
        assert second.try_acquire_or_activate() is True
        assert second.is_acquired is True
    finally:
        second.release()


def test_bring_existing_window_to_front_states_and_priority(qapp):
    # 1. Minimized normal widget -> WindowMinimized cleared
    normal_win = QWidget()
    normal_win.showMinimized()
    qapp.processEvents()
    target = bring_existing_window_to_front(qapp)
    assert target is normal_win
    assert not (normal_win.windowState() & Qt.WindowState.WindowMinimized)
    normal_win.close()
    normal_win.deleteLater()
    qapp.processEvents()

    # 2. Minimized-maximized widget -> WindowMinimized cleared AND WindowMaximized preserved
    max_win = QWidget()
    max_win.setWindowState(Qt.WindowState.WindowMaximized | Qt.WindowState.WindowMinimized)
    max_win.show()
    qapp.processEvents()
    target_max = bring_existing_window_to_front(qapp)
    assert target_max is max_win
    assert not (max_win.windowState() & Qt.WindowState.WindowMinimized)
    assert bool(max_win.windowState() & Qt.WindowState.WindowMaximized)

    # 3. Visible QDialog prioritized over parent QWidget; hidden & WA_DontShowOnScreen ignored
    hidden_win = QWidget()
    prewarm_win = QWidget()
    prewarm_win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    prewarm_win.show()

    dlg = QDialog(max_win)
    dlg.show()
    qapp.processEvents()

    top = bring_existing_window_to_front(qapp)
    assert top is dlg

    dlg.close()
    prewarm_win.close()
    hidden_win.close()
    max_win.close()
    qapp.processEvents()


def test_main_py_secondary_instance_exits_cleanly_without_seeding(qapp, tmp_path):
    scope_dir = tmp_path / "user_main_e2e"
    scope_dir.mkdir()

    # Primary holds the default lock_dir (tempfile.gettempdir()) for scope_dir
    primary = SingleInstanceGuard(scope_dir=str(scope_dir))
    activated = []
    primary.activation_requested.connect(lambda: activated.append(True))

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    main_py = os.path.join(repo_root, "main.py")
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["OPENING_FENIX_USER_DIR"] = str(scope_dir)

    try:
        assert primary.try_acquire_or_activate() is True
        proc = subprocess.Popen(
            [sys.executable, main_py],
            cwd=repo_root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert _pump_until(qapp, lambda: len(activated) == 1 and proc.poll() is not None, timeout_s=10.0)
        rc = proc.wait(timeout=2.0)
        assert rc == 0
        # Secondary instance must exit before ensure_user_data_seeded() or config creation
        assert not (scope_dir / "repertoires").exists()
        assert not (scope_dir / "profiles").exists()
        assert not (scope_dir / "config.json").exists()
    finally:
        primary.release()
