from typing import Any, List, Optional, Tuple

from PyQt6 import sip
from PyQt6.QtWidgets import QApplication

from opening_fenix.core.events import app_events
from opening_fenix.core.logger import logger

_HOOKS_INSTALLED = False


def _on_release_repertoire_locks(repo_name: str) -> None:
    try:
        app = QApplication.instance()
        if not app:
            return
        for w in app.topLevelWidgets():
            try:
                if hasattr(w, "save_timer") and w.save_timer:
                    try:
                        w.save_timer.stop()
                        w.details_changed = False
                    except Exception:
                        pass

                if hasattr(w, "enrichment_threads") and isinstance(w.enrichment_threads, list):
                    for t in list(w.enrichment_threads):
                        try:
                            if getattr(t, "repo_name", None) == repo_name:
                                t.requestInterruption()
                                t.wait(1000)
                                if t in w.enrichment_threads:
                                    w.enrichment_threads.remove(t)
                        except Exception:
                            pass

                if hasattr(w, "engine_thread") and w.engine_thread:
                    try:
                        w.engine_thread.stop_engine()
                        w.engine_thread.running = False
                        w.engine_thread.is_active = False
                        w.engine_thread.wait(1000)
                    except Exception:
                        pass

                for thread_attr in [
                    "hole_thread", "global_transpos_thread", "_fen_index_thread",
                    "_bfs_thread", "_path_quality_thread", "_instant_multipv_thread",
                ]:
                    if hasattr(w, thread_attr):
                        th = getattr(w, thread_attr)
                        if th:
                            try:
                                if hasattr(th, "stop"):
                                    th.stop()
                                if hasattr(th, "requestInterruption"):
                                    th.requestInterruption()
                                th.wait(2000)
                            except Exception:
                                pass
                            try:
                                setattr(w, thread_attr, None)
                            except Exception:
                                pass

                for worker_attr in ["creator_stats_loader", "stats_loader"]:
                    if hasattr(w, worker_attr):
                        sw = getattr(w, worker_attr)
                        if sw:
                            try:
                                sw.requestInterruption()
                                sw.wait(2000)
                            except Exception:
                                pass
                            try:
                                setattr(w, worker_attr, None)
                            except Exception:
                                pass

                for b_attr in ["backend", "_owned_backend"]:
                    if hasattr(w, b_attr):
                        b = getattr(w, b_attr)
                        b_name = getattr(b, "active_repo_name", None)
                        w_name = getattr(w, "active_repo_name", None)
                        if b and (b_name == repo_name or w_name == repo_name):
                            try:
                                b.close()
                                b.active_repo_name = None
                                b.clear_cache()
                            except Exception:
                                pass

                if hasattr(w, "repertoire_manager"):
                    rm = getattr(w, "repertoire_manager")
                    if rm and getattr(rm, "active_repertoire_name", None) == repo_name:
                        try:
                            rm.close()
                            if hasattr(rm, "core") and rm.core:
                                rm.core.active_repertoire_name = None
                        except Exception:
                            pass

                if hasattr(w, "training_manager"):
                    tm = getattr(w, "training_manager")
                    if tm:
                        if hasattr(tm, "_user_settings_cache"):
                            tm._user_settings_cache = None
                        if hasattr(tm, "_reachable_moves_cache"):
                            tm._reachable_moves_cache = None
                        if hasattr(tm, "_last_stats_cache"):
                            tm._last_stats_cache = None
            except Exception as e:
                logger.debug(f"Error releasing locks in widget {w}: {e}")
    except Exception as e:
        logger.debug(f"Error accessing Qt widgets for lock release: {e}")


def _on_repertoire_deleted(repo_name: str) -> None:
    try:
        app = QApplication.instance()
        if not app:
            return
        for w in app.topLevelWidgets():
            tm = getattr(w, "training_manager", None)
            if tm:
                if getattr(tm, "user_session", None):
                    try:
                        from opening_fenix.core.db.models import UserRepertoireSettings, TrainingData
                        tm.user_session.query(UserRepertoireSettings).filter_by(repertoire_name=repo_name).delete()
                        tm.user_session.query(TrainingData).filter_by(repertoire_name=repo_name).delete()
                        tm.user_session.commit()
                    except Exception as e:
                        logger.debug(f"Failed to clean active training_manager session for {repo_name}: {e}")
                if hasattr(tm, "_user_settings_cache"):
                    tm._user_settings_cache = None
                if hasattr(tm, "_reachable_moves_cache"):
                    tm._reachable_moves_cache = None
                if hasattr(tm, "_last_stats_cache"):
                    tm._last_stats_cache = None
            if hasattr(w, "sorted_repo_names") and isinstance(w.sorted_repo_names, list):
                if repo_name in w.sorted_repo_names:
                    w.sorted_repo_names.remove(repo_name)
    except Exception:
        pass


def _release_running_engines_for_update() -> List[Tuple[Any, bool]]:
    released: List[Tuple[Any, bool]] = []
    try:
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


def _apply_updated_engine_path_to_open_windows(
    new_engine_path: str,
    released_windows: Optional[List[Tuple[Any, bool]]] = None,
) -> None:
    try:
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


def install_gui_lifecycle_hooks() -> None:
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    app_events.register_release_repertoire_hook(_on_release_repertoire_locks)
    app_events.register_repertoire_deleted_hook(_on_repertoire_deleted)
    app_events.register_engine_update_hooks(
        _release_running_engines_for_update,
        _apply_updated_engine_path_to_open_windows,
    )
    _HOOKS_INSTALLED = True


install_gui_lifecycle_hooks()
