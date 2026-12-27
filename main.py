import sys
import os
import gc
import sqlite3
import traceback
from PyQt6.QtWidgets import QApplication, QMessageBox
from PyQt6.QtCore import Qt, QLocale, QtMsgType, qInstallMessageHandler

# Tune Python garbage collector thresholds to eliminate Gen-2 stop-the-world pauses during chess operations
gc.set_threshold(50000, 50, 50)

from opening_fenix.core.utils import get_base_path, get_user_dir, is_store_version, is_free_training_profile
from opening_fenix.core import config_service
from opening_fenix.core.version import APP_VERSION
from opening_fenix.gui.styles import set_consistent_icon, setup_app_palette
from opening_fenix.gui.window_manager import WindowManager
from opening_fenix.core.logger import logger

def cleanup_temp_db_files():
    """
    Attempts to clean up SQLite WAL files by running a checkpoint
    and only deleting side-files for databases that checkpointed cleanly.
    """
    repo_dir = os.path.join(get_user_dir(), "repertoires")
    profiles_dir = os.path.join(get_user_dir(), "profiles")

    for base_folder in [repo_dir, profiles_dir]:
        if not os.path.exists(base_folder):
            continue
        for root, _, files in os.walk(base_folder):
            for f in files:
                if not f.endswith(".db"):
                    continue
                db_path = os.path.join(root, f)
                wal_path = db_path + "-wal"
                shm_path = db_path + "-shm"
                if not (os.path.exists(wal_path) or os.path.exists(shm_path)):
                    continue
                checkpoint_ok = False
                conn = None
                try:
                    conn = sqlite3.connect(db_path, timeout=2.0)
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    checkpoint_ok = True
                except Exception as e:
                    logger.debug(f"Could not checkpoint {f}: {e}")
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                if checkpoint_ok:
                    for sidecar in (wal_path, shm_path):
                        if os.path.exists(sidecar):
                            try:
                                os.remove(sidecar)
                            except Exception as e:
                                logger.debug(f"Could not remove WAL/SHM file {sidecar}: {e}")

def ensure_default_engine_path(config=None):
    """
    Checks if an engine path is set in config.json. If not valid, and if a Stockfish
    executable is found in any bundled 'engines' folder, sets it as default.
    Returns the loaded/updated config dictionary to avoid duplicate config reads at startup.
    """
    if config is None:
        config = config_service.load_config()
    
    current_engine = config.get("engine_path")
    if not current_engine or not os.path.exists(current_engine):
        candidates = [
            os.path.join(get_base_path(), "engines"),
            os.path.join(get_user_dir(), "engines")
        ]
        if getattr(sys, 'frozen', False):
            candidates.append(os.path.join(os.path.dirname(sys.executable), "engines"))
            if hasattr(sys, '_MEIPASS'):
                candidates.append(os.path.join(sys._MEIPASS, "engines"))

        found_engine = None
        for engines_dir in candidates:
            if os.path.exists(engines_dir) and os.path.isdir(engines_dir):
                for f in os.listdir(engines_dir):
                    if f.lower().endswith(".exe"):
                        found_engine = os.path.abspath(os.path.join(engines_dir, f))
                        break
            if found_engine:
                break

        if found_engine:
            config["engine_path"] = found_engine
            config_service.save_config(config)
            logger.info(f"Set default engine path to {found_engine}")
    return config

if __name__ == "__main__":
    # Strip Windows Program Compatibility Assistant shim variables inherited from Setup installer
    # so child processes (such as headless Chromium for PDF textbook export) are not aborted by PCA.
    os.environ.pop("__COMPAT_LAYER", None)

    if sys.platform == 'win32':
        import ctypes
        if not is_store_version():
            myappid = f'OpeningFenix.Lab.V{APP_VERSION}'
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
            except (AttributeError, OSError):
                 pass

    single_instance = None
    is_primary_instance = False
    cloud_session_acquired = False
    startup_failed = False
    try:
        from opening_fenix.core.logger import enable_crash_faulthandler
        enable_crash_faulthandler()
        logger.info(f"Opening Fenix starting (v{APP_VERSION})...")

        # Enable High DPI scaling and rounding policies for sharp UI
        QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
        
        QApplication.setStyle("Fusion")
        app = QApplication(sys.argv)
        setup_app_palette(app)

        # Explicitly set application identity early so QLockFile and Windows taskbar use it
        app.setApplicationName("OpeningFenix")
        app.setOrganizationName("OpeningFenixLab")
        app.setApplicationVersion(APP_VERSION)
        app.setApplicationDisplayName("Opening Fenix")

        from opening_fenix.gui.single_instance import SingleInstanceGuard, bring_existing_window_to_front
        single_instance = SingleInstanceGuard(parent=app)
        if not single_instance.try_acquire_or_activate():
            logger.info("Opening Fenix is already running; activated existing window and exiting.")
            sys.exit(0)
        is_primary_instance = True
        single_instance.activation_requested.connect(bring_existing_window_to_front)

        # Resolve initial target display (last used -> cursor screen -> primary)
        # so startup scaling matches the monitor the app will open on.
        try:
            from opening_fenix.gui.display_utils import resolve_target_screen
            from opening_fenix.gui.scaling import set_target_screen
            set_target_screen(resolve_target_screen())
        except Exception:
            pass

        def _safe_excepthook(exc_type, exc_value, exc_tb):
            if issubclass(exc_type, KeyboardInterrupt):
                inst = QApplication.instance()
                if inst is not None:
                    inst.quit()
                return
            tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            logger.critical(f"Unhandled exception:\n{tb_text}")
            try:
                if sys.__stderr__ is not None:
                    sys.__stderr__.write(tb_text)
                    sys.__stderr__.flush()
            except Exception:
                pass

        sys.excepthook = _safe_excepthook

        import threading as _threading

        def _safe_thread_excepthook(args):
            if issubclass(args.exc_type, SystemExit):
                return
            t_name = getattr(args.thread, "name", "unknown") if args.thread else "unknown"
            tb_text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
            logger.critical(f"Unhandled thread exception (thread={t_name}):\n{tb_text}")

        _threading.excepthook = _safe_thread_excepthook

        def _qt_message_handler(msg_type, context, message):
            try:
                if msg_type == QtMsgType.QtFatalMsg:
                    logger.critical(f"[QtFatal] {message}")
                    for h in logger.handlers:
                        try:
                            h.flush()
                        except Exception:
                            pass
                elif msg_type == QtMsgType.QtCriticalMsg:
                    logger.error(f"[QtCritical] {message}")
                elif msg_type == QtMsgType.QtWarningMsg:
                    logger.warning(f"[QtWarning] {message}")
                elif msg_type == QtMsgType.QtDebugMsg and os.environ.get("OPENING_FENIX_DEBUG") == "1":
                    logger.debug(f"[QtDebug] {message}")
            except Exception:
                pass

        qInstallMessageHandler(_qt_message_handler)
        
        # Set icon on the app instance immediately
        set_consistent_icon(app)

        logger.info("Application initialized, setting up services...")

        # Pre-load UI language BEFORE cloud sync dialogs so startup warnings are properly localized
        from opening_fenix.core.translation import translator, tr_ui
        _pre_cfg = config_service.load_config()
        if "ui_language" in _pre_cfg:
            _pre_lang = _pre_cfg["ui_language"]
        else:
            _sys_loc = QLocale.system().name().lower()
            _pre_lang = "de" if _sys_loc.startswith("de") else "en"
        translator.load_language(_pre_lang)

        from opening_fenix.core.services.cloud_sync_service import CloudSyncService, format_relative_time
        from opening_fenix.gui.widgets.cloud_sync_widgets import (
            run_sync_with_progress,
            CloudSyncConflictDialog,
        )

        if CloudSyncService.is_offline():
            logger.warning(
                f"CloudSync folder is currently offline/unmounted ({CloudSyncService.get_configured_cloud_dir()}). "
                f"Continuing safely in local_workspace ({get_user_dir()})."
            )
        elif CloudSyncService.is_enabled():
            while True:
                other_sess = CloudSyncService.check_other_active_session()
                if not other_sess:
                    break
                other_dev = other_sess.get("device_name", "Unknown")
                other_time_raw = other_sess.get("heartbeat_at") or other_sess.get("started_at") or ""
                other_time_rel = format_relative_time(other_time_raw) if other_time_raw else other_time_raw
                other_time_disp = f"{other_time_rel} ({other_time_raw})" if other_time_rel and other_time_rel != other_time_raw else other_time_raw
                warn_box = QMessageBox()
                warn_box.setIcon(QMessageBox.Icon.Warning)
                warn_box.setWindowTitle(tr_ui("cloud_sync.lock_title", "Cloud-Synchronisation aktiv"))
                warn_box.setText(
                    tr_ui(
                        "cloud_sync.lock_message",
                        "Opening Fenix scheint noch auf einem anderen Gerät geöffnet zu sein:\n\n"
                        "Gerät: {device}\n"
                        "Letzte Aktivität: {time}\n\n"
                        "Bitte schließe Opening Fenix auf dem anderen Gerät und warte kurz, bis Google Drive / OneDrive "
                        "die Synchronisation abgeschlossen hat.",
                        device=other_dev,
                        time=other_time_disp,
                    )
                )
                btn_retry = warn_box.addButton(tr_ui("cloud_sync.lock_btn_retry", "🔄 Erneut prüfen"), QMessageBox.ButtonRole.AcceptRole)
                btn_open = warn_box.addButton(tr_ui("cloud_sync.lock_btn_open_anyway", "Trotzdem öffnen"), QMessageBox.ButtonRole.DestructiveRole)
                warn_box.addButton(tr_ui("cloud_sync.lock_btn_exit", "Beenden"), QMessageBox.ButtonRole.RejectRole)
                warn_box.exec()
                clicked = warn_box.clickedButton()
                if clicked == btn_retry:
                    continue
                elif clicked == btn_open:
                    break
                else:
                    sys.exit(0)

            cloud_session_id = CloudSyncService.acquire_session_lock()
            cloud_session_acquired = True
            try:
                from opening_fenix.core.services import cloud_sync_safety as safety
                pending_results = safety.apply_pending_resolutions()
                if pending_results:
                    logger.info(f"Startup CloudSync applied {len(pending_results)} pending resolution(s): {pending_results}")
                sync_res = run_sync_with_progress(
                    direction="both",
                    title=tr_ui("cloud_sync.startup_title", "☁️ Cloud-Synchronisation"),
                    subtitle=tr_ui("cloud_sync.startup_subtitle", "Prüfe Cloud-Ordner auf aktuelle Repertoires & Profile..."),
                )
                logger.info(
                    f"Startup CloudSync finished: pulled_repos={len(sync_res.get('pulled_repertoires', []))}, "
                    f"pushed_repos={len(sync_res.get('pushed_repertoires', []))}, "
                    f"merged_profiles={len(sync_res.get('merged_profiles', []))}, "
                    f"migrated_repos={len(sync_res.get('migrated_repertoires', []))}"
                )
                if sync_res.get("conflicts") or sync_res.get("provider_conflict_files"):
                    CloudSyncConflictDialog(
                        conflicts=sync_res.get("conflicts"),
                        merged_profiles=sync_res.get("merged_profiles"),
                        provider_conflict_files=sync_res.get("provider_conflict_files"),
                    ).exec()
            except Exception as sync_err:
                logger.error(f"Startup CloudSync error: {sync_err}")

        from opening_fenix.core.utils import migrate_repertoire_storage, ensure_user_data_seeded
        ensure_user_data_seeded()
        migrate_repertoire_storage()
        
        # Check if legacy profiles exist before importing migration (to save import time)
        profiles_dir = os.path.join(get_user_dir(), "profiles")
        if os.path.exists(profiles_dir) and any(f.endswith(".json") and not f.endswith("_settings.json") for f in os.listdir(profiles_dir)):
            from opening_fenix.core.migration import migrate_legacy_profiles
            migrate_legacy_profiles()
            
        config = ensure_default_engine_path(None if cloud_session_acquired else _pre_cfg) or {}
        auto_login_profile = config.get("auto_login_profile")
        ui_lang = "de"

        # Persistent language determination:
        # If already configured in config.json (or synced via shared_settings.json), strictly use saved preference.
        # If running for the first time (no ui_language key), detect system locale once and save it.
        if "ui_language" in config:
            ui_lang = config["ui_language"]
        else:
            sys_locale = QLocale.system().name().lower()  # e.g., 'de_at', 'de_de', 'en_us'
            ui_lang = "de" if sys_locale.startswith("de") else "en"
            config["ui_language"] = ui_lang
            config_service.save_config(config)
            logger.info(f"First start: Detected system locale '{sys_locale}', saved '{ui_lang}' to config.json.")

        # Re-apply TranslationManager only if CloudSync pulled a different language preference
        if ui_lang != _pre_lang:
            translator.load_language(ui_lang)

        # Check if newly installed bundled repertoires differ from existing user repertoires
        try:
            from opening_fenix.core.services.bundled_repertoire_update_service import (
                find_bundled_repertoire_updates,
            )
            bundled_updates = find_bundled_repertoire_updates()
            if bundled_updates:
                from opening_fenix.gui.dialogs.bundled_repertoire_update_dialog import (
                    BundledRepertoireUpdateDialog,
                )
                dlg_updates = BundledRepertoireUpdateDialog(bundled_updates)
                dlg_updates.exec()
        except Exception as bundle_err:
            logger.error(f"Bundled repertoire update check failed: {bundle_err}")

        initial_profile = None
        if auto_login_profile:
            if is_free_training_profile(auto_login_profile):
                initial_profile = auto_login_profile
            else:
                profile_path = os.path.join(get_user_dir(), "profiles", f"{auto_login_profile}.db")
                if os.path.exists(profile_path):
                     initial_profile = auto_login_profile

        # Start periodic CloudSync heartbeat manager & safety UI (sleep/wake, focus-loss, remote-change dialogs)
        from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
        from opening_fenix.gui.cloud_sync_safety_ui import install_cloud_sync_safety_ui
        _csm = CloudSyncManager.instance()
        if cloud_session_acquired:
            _csm.set_session_baseline(session_id=cloud_session_id)
        install_cloud_sync_safety_ui(app)
        _csm.start_heartbeat()

        try:
            import threading
            from opening_fenix.core.services.update_service import cleanup_old_installers
            _cleanup_timer = threading.Timer(5.0, cleanup_old_installers)
            _cleanup_timer.daemon = True
            _cleanup_timer.start()
        except Exception as e:
            logger.debug(f"Could not schedule old installer cleanup: {e}")

        # Start the WindowManager to handle app lifecycle
        manager = WindowManager()
        manager.start_application(initial_profile)
                
    except Exception as e:
        startup_failed = True
        error_msg = traceback.format_exc()
        logger.critical(f"Critical error during startup: {error_msg}")
        # Show error in a message box if possible
        if 'app' in locals():
            QMessageBox.critical(None, "Kritischer Fehler", f"Das Programm ist abgestürzt:\n\n{error_msg}")
    finally:
        if is_primary_instance:
            try:
                from opening_fenix.core.services.cloud_sync_manager import CloudSyncManager
                CloudSyncManager.instance().stop()
            except Exception:
                pass
            try:
                from opening_fenix.core.services.task_manager_service import BackgroundTaskManager
                BackgroundTaskManager.shutdown_if_initialized(timeout_ms=3000)
            except Exception:
                pass
            try:
                from opening_fenix.core.thread_registry import shutdown_all_detached_threads
                shutdown_all_detached_threads(timeout_ms=3000)
            except Exception:
                pass
            cleanup_temp_db_files()
            try:
                from opening_fenix.core.services.cloud_sync_service import CloudSyncService
                if cloud_session_acquired and CloudSyncService.is_enabled():
                    from opening_fenix.gui.cloud_sync_safety_ui import handle_shutdown_cloud_sync
                    handle_shutdown_cloud_sync(app if 'app' in locals() else None)
            except Exception as e:
                logger.error(f"Shutdown CloudSync error: {e}")

            if single_instance is not None:
                try:
                    single_instance.release()
                except Exception:
                    pass

            # Deferred installer launch or clean restart: execute ONLY after DB cleanup, cloud push, lock release, and single-instance release complete
            try:
                from opening_fenix.core.utils import get_pending_update_installer, is_app_restart_requested
                pending_installer = get_pending_update_installer()
                if pending_installer and os.path.exists(pending_installer):
                    import subprocess
                    logger.info(f"Launching installer silently: {pending_installer}")
                    installer_dir = os.path.dirname(os.path.abspath(pending_installer)) or None
                    popen_kwargs = {"cwd": installer_dir}
                    if sys.platform == "win32":
                        popen_kwargs["creationflags"] = (
                            getattr(subprocess, "DETACHED_PROCESS", 0)
                            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        )
                    try:
                        subprocess.Popen(
                            [pending_installer, "/SILENT", "/SUPPRESSMSGBOXES"],
                            **popen_kwargs,
                        )
                    except Exception as launch_err:
                        logger.error(f"Failed to launch installer silently: {launch_err}")
                        if sys.platform == "win32" and hasattr(os, "startfile"):
                            os.startfile(pending_installer)
                elif is_app_restart_requested():
                    import subprocess
                    if getattr(sys, 'frozen', False):
                        args = [sys.executable] + sys.argv[1:]
                    else:
                        args = [sys.executable] + sys.argv
                    subprocess.Popen(args)
            except Exception as e:
                logger.error(f"Failed to relaunch application or launch installer on exit: {e}")

    if startup_failed:
        sys.exit(1)
