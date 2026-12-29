import os
import time
import pytest

from opening_fenix.core.services import lichess_todo_service as todo_svc
from opening_fenix.core.services.task_manager_service import (
    BackgroundTaskManager,
    JobStatus,
    LichessJob,
)


@pytest.fixture(autouse=True)
def reset_todo_and_tm(qapp):
    todo_svc.reset_startup_autostart_flag()
    BackgroundTaskManager.reset_instance()
    yield
    tm = BackgroundTaskManager.get_instance()
    tm.clear_queue()
    tm.cancel_current()
    deadline = time.time() + 3.0
    while tm.is_running() and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    BackgroundTaskManager.reset_instance()
    todo_svc.reset_startup_autostart_flag()


def _create_dummy_repo_db(user_dir: str, repo_name: str) -> str:
    repo_dir = os.path.join(user_dir, "repertoires", repo_name)
    os.makedirs(repo_dir, exist_ok=True)
    db_path = os.path.join(repo_dir, f"{repo_name}.db")
    with open(db_path, "wb") as f:
        f.write(b"")
    return db_path


def test_todo_service_crud_and_persistence(tmp_path):
    user_dir = str(tmp_path)
    assert todo_svc.get_todo_items(user_dir=user_dir) == []
    assert todo_svc.is_autostart_enabled(user_dir=user_dir) is True

    # Add two items
    item_a, created_a = todo_svc.add_todo_item("CourseA", "high", reuse_other_courses=True, max_data_age_days=180, user_dir=user_dir)
    item_b, created_b = todo_svc.add_todo_item("CourseB", "masters,mid", reuse_other_courses=False, max_data_age_days=None, user_dir=user_dir)
    assert created_a is True and created_b is True
    assert item_b["max_data_age_days"] == 9999
    assert item_b["elo_category"] == "masters,mid"

    # Upsert existing repo updates in place without duplicating
    item_a2, created_a2 = todo_svc.add_todo_item("CourseA", "low,high", reuse_other_courses=False, max_data_age_days=90, user_dir=user_dir)
    assert created_a2 is False
    assert item_a2["id"] == item_a["id"]
    assert item_a2["elo_category"] == "low,high"
    assert item_a2["reuse_other_courses"] is False
    assert item_a2["max_data_age_days"] == 90

    items = todo_svc.get_todo_items(user_dir=user_dir)
    assert [it["repo_name"] for it in items] == ["CourseA", "CourseB"]

    # Boundary move no-ops
    assert todo_svc.move_todo_item(item_a["id"], -1, user_dir=user_dir) is False
    assert todo_svc.move_todo_item(item_b["id"], 1, user_dir=user_dir) is False

    # Move down / up
    assert todo_svc.move_todo_item(item_a["id"], 1, user_dir=user_dir) is True
    assert [it["repo_name"] for it in todo_svc.get_todo_items(user_dir=user_dir)] == ["CourseB", "CourseA"]

    # Rename deduplicating when target exists
    assert todo_svc.rename_repo_in_todo("CourseB", "CourseC", user_dir=user_dir) is True
    assert [it["repo_name"] for it in todo_svc.get_todo_items(user_dir=user_dir)] == ["CourseC", "CourseA"]
    assert todo_svc.rename_repo_in_todo("CourseC", "CourseA", user_dir=user_dir) is True
    assert [it["repo_name"] for it in todo_svc.get_todo_items(user_dir=user_dir)] == ["CourseA"]

    # Autostart toggle
    todo_svc.set_autostart_enabled(False, user_dir=user_dir)
    assert todo_svc.is_autostart_enabled(user_dir=user_dir) is False

    # Remove & clear
    assert todo_svc.remove_todo_item(item_id=item_a["id"], user_dir=user_dir) is True
    assert todo_svc.get_todo_items(user_dir=user_dir) == []
    todo_svc.add_todo_item("CourseX", "high", user_dir=user_dir)
    todo_svc.add_todo_item("CourseY", "mid", user_dir=user_dir)
    assert todo_svc.clear_todo_items(user_dir=user_dir) == 2
    assert todo_svc.get_todo_items(user_dir=user_dir) == []


def test_enqueue_pending_todos_and_startup_guard(tmp_path):
    user_dir = str(tmp_path)
    _create_dummy_repo_db(user_dir, "ValidRepo")
    _create_dummy_repo_db(user_dir, "RunningRepo")

    it_valid, _ = todo_svc.add_todo_item("ValidRepo", "high", user_dir=user_dir)
    todo_svc.add_todo_item("MissingRepo", "high", user_dir=user_dir)
    todo_svc.add_todo_item("RunningRepo", "mid", user_dir=user_dir)

    tm = BackgroundTaskManager()
    enqueued_jobs = []
    running_job = LichessJob("RunningRepo", "mid")
    running_job.status = JobStatus.RUNNING
    tm._current_job = running_job

    tm_orig_enqueue = tm.enqueue
    def capture_enqueue(job):
        enqueued_jobs.append(job)
    tm.enqueue = capture_enqueue

    try:
        # Autostart disabled blocks autostart_only
        todo_svc.set_autostart_enabled(False, user_dir=user_dir)
        assert todo_svc.enqueue_pending_todos(tm, autostart_only=True, user_dir=user_dir) == []

        # Enable autostart and trigger once
        todo_svc.set_autostart_enabled(True, user_dir=user_dir)
        jobs = todo_svc.trigger_startup_autostart(tm, user_dir=user_dir)
        assert len(jobs) == 1
        assert jobs[0].repo_name == "ValidRepo"
        assert jobs[0].todo_item_id == it_valid["id"]

        # MissingRepo was pruned
        remaining_names = [it["repo_name"] for it in todo_svc.get_todo_items(user_dir=user_dir)]
        assert "MissingRepo" not in remaining_names
        assert "ValidRepo" in remaining_names

        # One-shot guard prevents second autostart in same process
        assert todo_svc.trigger_startup_autostart(tm, user_dir=user_dir) == []
    finally:
        tm.enqueue = tm_orig_enqueue
        tm._current_job = None


def test_task_manager_todo_lifecycle_complete_cancel_401_and_shutdown(qapp, monkeypatch):
    from opening_fenix.core.services import lichess_service

    item1, _ = todo_svc.add_todo_item("RepoDone", "high")
    item2, _ = todo_svc.add_todo_item("RepoCancel", "high")

    tm = BackgroundTaskManager.get_instance()
    updated_events = []
    finished_events = []
    tm.todo_list_updated.connect(lambda: updated_events.append(True))
    tm.task_finished.connect(lambda j, s, m: finished_events.append((j, s, m)))

    # 1. Completed job auto-removes item and emits todo_list_updated
    monkeypatch.setattr(
        lichess_service,
        "run_lichess_import_and_calculate_scores",
        lambda **kwargs: (True, "OK"),
    )
    job_done = LichessJob("RepoDone", "high", todo_item_id=item1["id"])
    tm.enqueue(job_done)
    deadline = time.time() + 10.0
    while len(finished_events) == 0 and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert len(finished_events) == 1
    assert job_done.status == JobStatus.COMPLETED
    remaining = [it["repo_name"] for it in todo_svc.get_todo_items()]
    assert "RepoDone" not in remaining
    assert "RepoCancel" in remaining
    assert len(updated_events) >= 1

    # 2. Canceled job keeps item persisted for next startup
    def slow_lichess(**kwargs):
        check_cancel = kwargs.get("check_cancel")
        while not (check_cancel and check_cancel()):
            time.sleep(0.01)
        return False, "Import abgebrochen."

    monkeypatch.setattr(lichess_service, "run_lichess_import_and_calculate_scores", slow_lichess)
    job_cancel = LichessJob("RepoCancel", "high", todo_item_id=item2["id"])
    tm.enqueue(job_cancel)
    deadline = time.time() + 5.0
    while job_cancel.status != JobStatus.RUNNING and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    tm.shutdown(timeout_ms=2000)
    assert job_cancel.status == JobStatus.CANCELED
    assert "RepoCancel" in [it["repo_name"] for it in todo_svc.get_todo_items()]

    # 3. 401 failure keeps item persisted and cancels remaining queued To-Do jobs
    item3, _ = todo_svc.add_todo_item("Repo401", "high")
    item4, _ = todo_svc.add_todo_item("RepoAfter401", "high")
    monkeypatch.setattr(
        lichess_service,
        "run_lichess_import_and_calculate_scores",
        lambda **kwargs: (False, "Fehler 401: Das Lichess API-Token ist ungültig oder abgelaufen."),
    )
    job_401 = LichessJob("Repo401", "high", todo_item_id=item3["id"])
    job_after = LichessJob("RepoAfter401", "high", todo_item_id=item4["id"])
    with tm._lock:
        tm._queue.append(job_401)
        tm._queue.append(job_after)
        tm._ensure_worker_running()

    deadline = time.time() + 5.0
    while tm.is_running() and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert job_401.status == JobStatus.FAILED
    assert job_after.status == JobStatus.CANCELED
    remaining_after = [it["repo_name"] for it in todo_svc.get_todo_items()]
    assert "Repo401" in remaining_after
    assert "RepoAfter401" in remaining_after


def test_repertoire_delete_and_rename_sync_todo(monkeypatch):
    from opening_fenix.core.services import repertoire_core_service as rcs

    todo_svc.add_todo_item("OldRepo", "high")
    todo_svc.add_todo_item("DeleteMe", "mid")

    svc = rcs.RepertoireService()
    monkeypatch.setattr(rcs, "delete_repertoire_db", lambda name: (True, "OK"))
    assert svc.delete_repertoire("DeleteMe") is True
    assert [it["repo_name"] for it in todo_svc.get_todo_items()] == ["OldRepo"]

    todo_svc.rename_repo_in_todo("OldRepo", "NewRepo")
    assert [it["repo_name"] for it in todo_svc.get_todo_items()] == ["NewRepo"]


def test_task_center_todo_tab_and_quick_add_buttons(qapp, monkeypatch):
    from opening_fenix.gui.dialogs.task_center_dialog import TaskCenterDialog
    from opening_fenix.core.services import repertoire_core_service

    monkeypatch.setattr(
        repertoire_core_service,
        "get_repertoire_meta_fast",
        lambda name: {"color": "w", "lichess_elo": "high"},
    )
    monkeypatch.setattr(
        repertoire_core_service,
        "get_repertoire_lichess_elos_fast",
        lambda name: ("high", ["high"]),
    )
    monkeypatch.setattr(
        repertoire_core_service,
        "get_repertoire_coverage_fast",
        lambda name: 42.5,
    )

    dlg = TaskCenterDialog(None, active_repo_name=None)
    try:
        assert dlg.tabs.count() == 4
        dlg._all_repos = ["Alpha", "Beta"]
        dlg.combo_repo.clear()
        dlg.combo_repo.addItems(["Alpha", "Beta"])
        dlg.combo_todo_repo.clear()
        dlg.combo_todo_repo.addItems(["Alpha", "Beta"])

        # Add from Tab 1
        dlg.combo_repo.setCurrentText("Alpha")
        dlg._on_add_single_lichess_to_todo()
        assert [it["repo_name"] for it in todo_svc.get_todo_items()] == ["Alpha"]
        assert "(1)" in dlg.tabs.tabText(3)

        # Add from Tab 4
        dlg.combo_todo_repo.setCurrentText("Beta")
        dlg._on_add_todo_from_tab()
        assert [it["repo_name"] for it in todo_svc.get_todo_items()] == ["Alpha", "Beta"]
        assert dlg.table_todo.rowCount() == 2
        assert "(2)" in dlg.tabs.tabText(3)

        # Reorder Beta up
        beta_id = todo_svc.get_todo_items()[1]["id"]
        dlg._on_move_todo(beta_id, -1)
        assert [it["repo_name"] for it in todo_svc.get_todo_items()] == ["Beta", "Alpha"]

        # Autostart toggle persists
        dlg.chk_todo_autostart.setChecked(False)
        assert todo_svc.is_autostart_enabled() is False

        # Start now checks token and enqueues
        from opening_fenix.gui.dialogs import lichess_token_dialog, task_center_dialog
        monkeypatch.setattr(lichess_token_dialog, "prompt_lichess_token_if_missing", lambda *a, **k: (True, "tok"))
        enqueued = []
        monkeypatch.setattr(task_center_dialog, "enqueue_pending_todos", lambda *a, **k: enqueued.append((a, k)))
        dlg._on_start_todo_list_now()
        assert len(enqueued) == 1
        assert enqueued[0][1]["autostart_only"] is False

        # Batch quick-add button adds checked batch repos
        dlg._ensure_batch_table_populated()
        dlg._on_add_batch_to_todo()
        assert set(it["repo_name"] for it in todo_svc.get_todo_items()) == {"Alpha", "Beta"}

        # Remove & clear
        dlg._on_remove_todo(beta_id)
        assert [it["repo_name"] for it in todo_svc.get_todo_items()] == ["Alpha"]
        dlg._on_clear_todo_list()
        assert todo_svc.get_todo_items() == []
        assert "(1)" not in dlg.tabs.tabText(3)
        assert dlg.lbl_todo_empty.isHidden() is False
    finally:
        dlg.close()


def test_course_import_dialog_adds_to_todo_when_checked(qtbot, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    from opening_fenix.gui.dialogs.course_import_dialog import CourseImportDialog

    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: QMessageBox.StandardButton.Ok)

    dlg = CourseImportDialog()
    qtbot.addWidget(dlg)
    assert hasattr(dlg, "chk_add_lichess_todo")
    assert dlg.chk_add_lichess_todo.isChecked() is True

    dlg.name_input.setText("BigCourse1")
    idx_masters = dlg.elo_combo.findData("masters")
    if idx_masters >= 0:
        dlg.elo_combo.setCurrentIndex(idx_masters)
    dlg.on_import_finished(True, "OK", None)

    items = todo_svc.get_todo_items()
    assert len(items) == 1
    assert items[0]["repo_name"] == "BigCourse1"

    dlg2 = CourseImportDialog()
    qtbot.addWidget(dlg2)
    dlg2.chk_add_lichess_todo.setChecked(False)
    dlg2.name_input.setText("SkipCourse")
    dlg2.on_import_finished(True, "OK", None)
    assert [it["repo_name"] for it in todo_svc.get_todo_items()] == ["BigCourse1"]


def test_todo_removal_elo_superset_and_combined_batch_completion(qapp, monkeypatch):
    import time
    from opening_fenix.core.services import task_manager_service as tms
    from opening_fenix.core.services.task_manager_service import (
        BackgroundTaskManager,
        BatchMaintenanceJob,
        CombinedSyncJob,
        JobStatus,
    )

    todo_svc.add_todo_item("RepoA", "high,mid")
    todo_svc.add_todo_item("RepoB", "mid")
    todo_svc.add_todo_item("RepoC", "masters")

    # Subset Elo does NOT remove RepoA
    assert todo_svc.remove_completed_todo_for_job("RepoA", "high") is False
    assert "RepoA" in [it["repo_name"] for it in todo_svc.get_todo_items()]

    BackgroundTaskManager.reset_instance()
    tm = BackgroundTaskManager.get_instance()

    class _FakeCombinedWorker:
        def __init__(self, job):
            self.job = job
        def execute(self):
            return True, "OK"

    # Directly verify _finish_current_job completion semantics for COMBINED & BATCH_MAINTENANCE
    j_comb = CombinedSyncJob("RepoA", "high,mid,masters", "stockfish", 18, 1)
    j_comb.status = JobStatus.COMPLETED
    tm._current_job = j_comb
    tm._finish_current_job(j_comb, True, "OK")

    j_batch = BatchMaintenanceJob(
        repo_configs=[
            {"name": "RepoB", "elos": ["mid"]},
            {"name": "RepoC", "elos": ["masters"]},
        ],
        tasks={"lichess": True, "engine": False},
    )
    j_batch.status = JobStatus.COMPLETED
    j_batch.completed_tasks = {"RepoB": {"lichess"}, "RepoC": set()}
    tm._current_job = j_batch
    tm._finish_current_job(j_batch, True, "OK")
    qapp.processEvents()

    remaining = [it["repo_name"] for it in todo_svc.get_todo_items()]
    assert "RepoA" not in remaining
    assert "RepoB" not in remaining
    assert "RepoC" in remaining


def test_401_cancels_only_todo_jobs_and_shutdown_if_initialized_is_lazy(qapp, monkeypatch):
    import time
    from opening_fenix.core.services import lichess_service
    from opening_fenix.core.services.task_manager_service import (
        BackgroundTaskManager,
        EngineScanJob,
        JobStatus,
        LichessJob,
    )

    BackgroundTaskManager.reset_instance()
    assert BackgroundTaskManager._instance is None
    BackgroundTaskManager.shutdown_if_initialized()
    assert BackgroundTaskManager._instance is None

    item1, _ = todo_svc.add_todo_item("R1", "high")
    item2, _ = todo_svc.add_todo_item("R2", "high")
    id1, id2 = item1["id"], item2["id"]

    tm = BackgroundTaskManager.get_instance()

    monkeypatch.setattr(
        lichess_service,
        "run_lichess_import_and_calculate_scores",
        lambda **kwargs: (False, "401 Unauthorized"),
    )

    j1 = LichessJob("R1", "high", todo_item_id=id1)
    j_eng = EngineScanJob("ManualEng", "stockfish", 18, 1)
    j2 = LichessJob("R2", "high", todo_item_id=id2)
    tm._queue.extend([j_eng, j2])
    j1.status = JobStatus.FAILED
    tm._current_job = j1
    tm._finish_current_job(j1, False, "401 Unauthorized")

    assert j1.status == JobStatus.FAILED
    assert j2.status == JobStatus.CANCELED
    assert j_eng in tm._queue  # non-To-Do job preserved!
    remaining = [it["repo_name"] for it in todo_svc.get_todo_items()]
    assert "R1" in remaining and "R2" in remaining


def test_repertoire_rename_hook_and_default_user_dir_todo_enqueue(tmp_path, monkeypatch):
    from opening_fenix.core.services import repertoire_core_service as rcs
    from opening_fenix.core.services.task_manager_service import (
        BackgroundTaskManager,
        CombinedSyncJob,
    )

    rcs.create_empty_repertoire("AlphaRepo", color="w")
    svc = rcs.RepertoireService()
    todo_svc.add_todo_item("AlphaRepo", "high")
    todo_svc.add_todo_item("GhostRepo", "mid")

    # Real rename hook updates To-Do
    ok, _msg = svc.rename_repertoire("AlphaRepo", "BetaRepo")
    assert ok is True
    assert "BetaRepo" in [it["repo_name"] for it in todo_svc.get_todo_items()]
    assert "AlphaRepo" not in [it["repo_name"] for it in todo_svc.get_todo_items()]

    # Failed delete does NOT remove To-Do entry
    monkeypatch.setattr(rcs, "delete_repertoire_db", lambda name: (False, "locked"))
    assert svc.delete_repertoire("BetaRepo") is False
    assert "BetaRepo" in [it["repo_name"] for it in todo_svc.get_todo_items()]

    # prune_missing=False keeps GhostRepo and queued CombinedSyncJob prevents duplicate enqueue
    BackgroundTaskManager.reset_instance()
    tm = BackgroundTaskManager.get_instance()
    tm._queue.append(CombinedSyncJob("BetaRepo", "high", "stockfish", 18, 1))
    added = todo_svc.enqueue_pending_todos(tm, user_dir=None, prune_missing=False)
    assert "GhostRepo" in [it["repo_name"] for it in todo_svc.get_todo_items()]
    assert all(j.repo_name != "BetaRepo" for j in added)
