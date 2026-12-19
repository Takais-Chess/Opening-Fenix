from PyQt6.QtWidgets import QApplication, QDialog
from PyQt6 import sip
from opening_fenix.core.logger import logger
from opening_fenix.gui.display_utils import (
    center_dialog_on_screen,
    get_widget_screen,
    position_window_on_screen,
)
from opening_fenix.gui.scaling import set_target_screen

class LoginDialog:
    def __new__(cls, *args, **kwargs):
        from opening_fenix.gui.dialogs.login_dialog import LoginDialog as RealLoginDialog
        return RealLoginDialog(*args, **kwargs)

class MainWindow:
    def __new__(cls, *args, **kwargs):
        from opening_fenix.gui.main_window import MainWindow as RealMainWindow
        return RealMainWindow(*args, **kwargs)

class CreatorWindow:
    def __new__(cls, *args, **kwargs):
        from opening_fenix.creator.creator_window import CreatorWindow as RealCreatorWindow
        return RealCreatorWindow(*args, **kwargs)

class WindowManager:
    def __init__(self):
        self.current_profile = None
        self.login_dialog = None
        self.main_window = None
        self.creator_window = None
        self.preferred_screen = None

    def start_application(self, initial_profile=None):
        """Initial entry point to start the app lifecycle."""
        self.current_profile = initial_profile
        self.run_loop()

    def run_loop(self):
        """Main application state machine loop."""
        from opening_fenix.core.utils import is_app_exit_requested, is_app_restart_requested

        while True:
            if is_app_exit_requested() or is_app_restart_requested():
                break

            if not self.current_profile:
                if not self.show_login():
                    if is_app_exit_requested() or is_app_restart_requested():
                        break
                    if getattr(self, 'creator_returned_to_login', False):
                        self.creator_returned_to_login = False
                        continue
                    # User cancelled login
                    break
            
            if self.current_profile:
                # If we have an initial profile (auto-login) but no window is preloaded,
                # show a loading screen so the user doesn't see a "black hole".
                if not self.main_window:
                    from PyQt6.QtCore import QEventLoop, QTimer
                    self.login_dialog = LoginDialog()
                    target = center_dialog_on_screen(self.login_dialog, screen=self.preferred_screen)
                    if target is not None:
                        self.preferred_screen = target
                        set_target_screen(target)
                    self.login_dialog.show()
                    self.login_dialog.show_loading_state(self.current_profile)
                    
                    # Spin a short event loop to let the dialog map, layout and paint itself
                    loop = QEventLoop()
                    QTimer.singleShot(150, loop.quit)
                    loop.exec()

                self.show_main_window()

                if is_app_exit_requested() or is_app_restart_requested():
                    break
                
                # Check why main window closed
                if self.main_window and getattr(self.main_window, 'switch_requested', False):
                    old_profile = self.current_profile
                    self.current_profile = None
                    # Clear auto-login on profile switch
                    try:
                        from opening_fenix.core import config_service
                        config_service.update_config({"auto_login_profile": None})
                    except Exception as e:
                        logger.warning(f"Could not clear auto_login_profile on switch: {e}")
                    # Clean up old window
                    self.preferred_screen = get_widget_screen(self.main_window) or self.preferred_screen
                    is_mock = hasattr(self.main_window, "__unittest_mock__") or "Mock" in str(type(self.main_window))
                    if is_mock or not sip.isdeleted(self.main_window):
                        self.main_window.close() # Trigger closeEvent for cleanup
                        self.main_window.deleteLater()
                    
                    self.main_window = None
                    
                    # Force event processing to ensure deletion of C++ objects (and DB sessions)
                    # on Windows before the next loop starts the same DB connection.
                    import gc
                    import os
                    from PyQt6.QtCore import QCoreApplication, QEvent
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    for _ in range(3):
                        QApplication.processEvents()
                    gc.collect()
                    if old_profile:
                        try:
                            from opening_fenix.core.db.database import DatabaseManager
                            from opening_fenix.core.utils import get_user_dir
                            prof_db = os.path.join(get_user_dir(), "profiles", f"{old_profile}.db")
                            DatabaseManager.close_all_for_path(prof_db)
                        except Exception as e:
                            logger.debug(f"Could not dispose profile DB pool for '{old_profile}': {e}")
                    continue
                else:
                    # User closed the app
                    break

    def show_login(self):
        """Shows login dialog and returns True if a profile was selected."""
        from opening_fenix.core.utils import is_app_exit_requested, is_app_restart_requested

        logger.info("Showing Login Dialog")
        self.login_dialog = LoginDialog()
        target = center_dialog_on_screen(self.login_dialog, screen=self.preferred_screen)
        if target is not None:
            self.preferred_screen = target
            set_target_screen(target)
        
        # Connect signal for transition
        self.login_dialog.profile_selected.connect(self.on_profile_selected)
        
        result = self.login_dialog.exec()

        if is_app_exit_requested() or is_app_restart_requested():
            return False
        
        if getattr(self.login_dialog, 'open_creator_requested', False):
            self.preferred_screen = get_widget_screen(self.login_dialog) or self.preferred_screen
            if self.preferred_screen is not None:
                set_target_screen(self.preferred_screen)
            self.show_creator()
            if is_app_exit_requested() or is_app_restart_requested():
                self.creator_returned_to_login = False
                return False
            self.creator_returned_to_login = True
            return False 
            
        if result == QDialog.DialogCode.Accepted:
            self.current_profile = self.login_dialog.selected_profile
            logger.info(f"Login successful for profile: {self.current_profile}")
            return True
            
        return False

    def on_profile_selected(self, profile_name):
        """Handle profile selection from LoginDialog."""
        logger.info(f"Profile selected in dialog: {profile_name}")
        self.preferred_screen = get_widget_screen(self.login_dialog) or self.preferred_screen
        if self.preferred_screen is not None:
            set_target_screen(self.preferred_screen)
        self.login_dialog.show_loading_state(profile_name)
        
        # Create the main window (this will block the UI for a bit, but overlay is shown)
        self.main_window = MainWindow(profile_name)
            
        # Transition complete, accept the dialog
        self.login_dialog.accept()

    def show_main_window(self):
        """Shows main window and blocks until it closes."""
        logger.info(f"Opening Main Window for profile: {self.current_profile}")
        
        # If we don't have the window yet (e.g. auto-login without preload), create it now
        if not self.main_window:
             self.main_window = MainWindow(self.current_profile)

        target = position_window_on_screen(self.main_window, screen=self.preferred_screen)
        if target is not None:
            self.preferred_screen = target
            set_target_screen(target)

        self.main_window.showMaximized()
        
        # Ensure the window is on top and active
        self.main_window.raise_()
        self.main_window.activateWindow()
        
        # Close login if it was used as a splash or modal
        if self.login_dialog:
            self.login_dialog.close()
            self.login_dialog = None

        # Helper to ensure cursor is restored
        try:
            QApplication.restoreOverrideCursor()
        except Exception: pass
            
        QApplication.instance().exec()
        
        # Cleanup
        while QApplication.overrideCursor():
            QApplication.restoreOverrideCursor()

    def show_creator(self):
        """Transition to Creator Window."""
        logger.info("Opening Creator Window")
        # In a real state machine, Creator might be its own state
        # For now, following existing logic
        self.creator_window = CreatorWindow()
        target = position_window_on_screen(self.creator_window, screen=self.preferred_screen)
        if target is not None:
            self.preferred_screen = target
            set_target_screen(target)
        self.creator_window.showMaximized()
        
        try:
            QApplication.restoreOverrideCursor()
        except Exception: pass
        
        QApplication.instance().exec()
        
        self.preferred_screen = get_widget_screen(self.creator_window) or self.preferred_screen
        is_mock = hasattr(self.creator_window, "__unittest_mock__") or "Mock" in str(type(self.creator_window))
        if self.creator_window and (is_mock or not sip.isdeleted(self.creator_window)):
            self.creator_window.deleteLater()
        self.creator_window = None
