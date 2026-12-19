# AGENTS.md — Opening Fenix

Concise guide for AI coding agents working in Opening Fenix.

## 1. Repository & Workspace Layout
- **Outer workspace root:** `c:\Selbst erstelle Programme\Opening-Fenix\`
- **Git repository root:** `c:\Selbst erstelle Programme\Opening-Fenix\Opening-Fenix\`
- Always run `git`, `pytest`, `ruff`, and `scripts/run_release_audit.py` from inside `Opening-Fenix\Opening-Fenix\`.
- Run `perf-qa` (`py .agent/skills/perf-qa/scripts/run_perf_qa.py`) from the outer workspace root.

## 2. Everyday Commands
- **Run full test suite:** `py -m pytest` (uses `pytest.ini`: `QT_QPA_PLATFORM=offscreen` via `tests/conftest.py`, `-n auto`)
- **Run architecture guard:** `py -m pytest tests/test_architecture_boundaries.py`
- **Lint:** `py -m ruff check opening_fenix`
- **Pre-release audit (DE/EN parity, assets, version):** `py scripts/run_release_audit.py`
- **Performance QA benchmark:** `py .agent/skills/perf-qa/scripts/run_perf_qa.py --mode standard`
- **Visual QA screenshots:** `py .agent/skills/visual-qa/scripts/run_visual_qa.py`

## 3. Architecture & Boundaries
- `opening_fenix/core/`: Pure domain logic, SQLAlchemy models (`core/db/models.py`), DB management (`core/db/database.py`), and services (`core/services/`).
  - **Strict rule:** `core/` MUST NOT import `PyQt6.QtWidgets`, `opening_fenix.gui`, or `opening_fenix.creator` (enforced by `tests/test_architecture_boundaries.py`).
- `opening_fenix/gui/`: PyQt6 Trainer (`main_window.py`), widgets (`gui/widgets/`), dialogs (`gui/dialogs/`), settings (`gui/dialogs/settings/`), and styling (`gui/styles.py`).
- `opening_fenix/creator/`: PyQt6 Repertoire Creator (`creator_window.py` + `creator/tabs/`).
- **Re-export contracts:** `tests/test_architecture_boundaries.py` locks legacy re-exports in `core/utils.py`, `core/services/update_service.py`, `creator/repo_selection_dialog.py`, `creator/creator_window.py`, and `gui/dialogs/unified_settings_dialog.py`. Preserve them when refactoring.

## 4. Test Safety & Isolation
- `opening_fenix/core/utils.py:get_default_user_dir()` honors `OPENING_FENIX_USER_DIR`.
- `tests/conftest.py` defines an `autouse=True` `isolate_user_dir` fixture pointing `OPENING_FENIX_USER_DIR` to `tmp_path`. **Never** bypass this to touch real `repertoires/` or `profiles/`.
- Unit tests that directly test `get_default_user_dir()` frozen/MSIX paths must `monkeypatch.delenv("OPENING_FENIX_USER_DIR", raising=False)`.

## 5. Localization & Assets
- All UI strings must be wrapped in `tr_ui()` (`opening_fenix/core/translation.py`).
- `assets/translations/de.json` and `assets/translations/en.json` must stay 100% key-synchronized (checked by `scripts/run_release_audit.py`).

## 6. Platform & Runtime Notes
- **Cloud Sync:** When configured, live SQLite DBs run in `<default_user_dir>/local_workspace/` so cloud clients never corrupt open WAL files.
- **MSIX / Store builds:** `is_store_version()` switches update checks and writable paths (`LocalCache\Roaming\Opening Fenix`).
- **Logging:** `opening_fenix/core/logger.py` uses a 2 MB `RotatingFileHandler` at `INFO` level. Set `OPENING_FENIX_DEBUG=1` for `DEBUG` logs.
- **Qt Popup Styling Rule (Windows):** Never call unscoped `setStyleSheet("background-color: transparent;")` on container widgets (`QWidget`, `QStackedWidget`, `QFrame`). Qt cascades unscoped rules into child `QComboBox` popups (`QComboBoxPrivateContainer`) and tooltips, turning top-level popups solid black on Windows. Always scope by `#ObjectName { background-color: transparent; }` or use `setAutoFillBackground(False)`. (`_GlobalTooltipFixFilter` in `gui/styles.py` also enforces light-mode styling on `QTipLabel` and `QComboBoxPrivateContainer` as an app-wide safety net.)

## 7. Key Module Map
| Domain | Primary Files |
| :--- | :--- |
| DB & Models | `core/db/models.py`, `core/db/database.py`, `core/db/meta_utils.py` |
| Paths & Config | `core/paths.py`, `core/config_service.py`, `core/utils.py` |
| Training & SRS | `core/services/training_service.py`, `core/services/repertoire_core_service.py` |
| Navigation & Priority | `core/services/tree_navigation_service.py`, `core/services/priority_service.py` |
| Creator Backend | `core/services/creator/creator_backend.py` + `*_mixin.py` |
| Hole Finder & Repair | `core/services/hole_finder_service.py`, `core/services/repair_service.py` |
| Import / Export | `core/services/import_service.py`, `course_import_service.py`, `book_export_service.py` |
| Cloud Sync & Backup | `core/services/cloud_sync_service.py`, `cloud_sync_manager.py`, `backup_service.py` |
| Trainer UI | `gui/main_window.py`, `gui/widgets/board_widget.py`, `gui/styles.py` |
| Creator UI | `creator/creator_window.py`, `creator/tabs/*.py` |
| Settings UI | `gui/dialogs/unified_settings_dialog.py`, `gui/dialogs/settings/*.py` |
