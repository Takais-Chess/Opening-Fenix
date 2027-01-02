# Changelog
 
All notable changes to this project will be documented in this file.

## [1.4.23] - 2027-01-02

### Added & Improved
- **Smoother Rapid Move Entry & Piece Dragging in Creator**: Deferred live Stockfish, cloud evaluation, and Lichess DB UI updates while dragging pieces (flushing on drag release), debounced engine restarts and background enrichment during rapid move bursts, dropped stale intermediate Lichess fetch requests, and switched `add_move` to targeted cache invalidation to eliminate drag lag and SQLite lock contention.
- **Cleaner Idle Engine Panel on Position Change**: Kept the Creator engine analysis table visible when toggling the engine off on the current position, and automatically cleared it back to the initial idle state as soon as you change to a different position.

## [1.4.22] - 2027-01-02

### Added & Improved
- **Checks (Hole Finder) UX & On-Demand Engine Evaluation**: Upgraded the Creator Checks tab with responsive level-assignment cells, an `Inspect` action to jump directly to Analysis, a configurable `Eval Top Moves` selector, animated on-demand single-move Stockfish evaluation, chunked result rendering, and automatic removal of resolved moves.
- **Engine Identity & Smarter Cloud Eval Caching**: Tracked resolved UCI engine identifiers in the persistent engine cache and cloud sync schema, and added cloud evaluation expiration handling so stale evaluations refresh cleanly.
- **Guidebook Formatting, Translations & UI Polish**: Added inline markdown rendering in the Help Handbook, improved tooltip visibility and dark/glass styling across dialogs, added a vector statistics icon (`stats_bars.svg`), and expanded DE/EN translations with automated translation integrity tests.

### Fixed
- **Repertoire Naming, Online Games & Stability**: Added invalid filename character validation when creating or renaming repertoires, hardened online game deviation upserts, and resolved Creator/Checks UI and dark-mode edge cases.

## [1.4.21] - 2026-12-29

### Added & Improved
- **User-First Guidebook & In-App UI Explanations**: Rewrote all 16 guidebook articles and 190+ in-app UI strings across English and German for clarity and user accuracy, updated all 12 bilingual SVG diagrams, and added 2 new guidebook diagrams (Stockfish mistake analysis flow & Creator workspace layout).
- **Export Whole Course as ZIP**: Replaced the non-functional `.db` option in the Export dialog with a working **Whole Course as ZIP** export (while keeping the Backup menu option).
- **Per-Mode Ignore Flags in Creator**: Split position ignore flags per analysis mode (`hole_exempt_modes`, repo schema v5) and added inline ignore (`×`) buttons across Priority, Level Down, Level Health, and Transpositions (with reset support in Transpositions settings).
- **Cloud Sync, Engine Cache & Dark Mode Polish**: Improved cloud sync resilience, Lichess cloud eval/engine cache handling, and UI/dark-mode styling polish (including tighter Trainer Elo badge layout with high-contrast icon).

### Fixed
- **Creator Shortcuts & UI**: Fixed the Creator `E` engine toggle shortcut, removed confusing `←`/`→` buttons from the Help Handbook, fixed Course Import summary labels and `Tactics/Tactics.pgn` path, and distinguished filtered vs. all-level completion messages in Repertoire Control.
- **Online Games SRS & Cache**: Prevented Online Games SRS updates from prematurely learning unlearned moves, and automatically pruned cached games older than newly set start dates.
- **Database Schema Migration & Transpositions**: Fixed v4->v5 repo migration for `hole_exempt_modes` on existing databases and fixed inline ignore handling in the Transpositions tab.

## [1.4.20] - 2026-12-28

### Added & Improved
- **Persistent Lichess Import To-Do List**: Added a `📝 Lichess To-Do` tab in the Task Center (`lichess_todo_service.py`) to queue single or batch repertoires with their Elo settings. Large courses auto-start and resume on the next app launch until all Lichess data is fetched (already fetched positions are skipped). Courses can also be queued directly after a course import.
- **Lichess Cloud Eval & Analysis Cache**: The Creator engine panel can now reuse cached MultiPV analyses (`engine_cache_service.py`) and query the Lichess Cloud Evaluation API (`cloud_eval_service.py`), with `Cloud` / `Cache` badges, a "go deeper" infinite local analysis button, and options to toggle or clear the cache.
- **Auto-Calculate Priority Scores on Elo Change**: Changing the Prio-Score Elo in Repertoire Identity now calculates priority scores in the background when none are stored yet for that Elo (if Lichess data exists), instead of silently keeping the old scores. Without Lichess data, a hint points to the Task Center.
- **Transposition Scan Responsiveness**: Batched global transposition flushing and GIL yielding keep the Creator UI responsive during transposition scans.

### Fixed
- **Elo-Switch Priority Consistency**: Fixed priority scores not following a newly selected Prio-Score Elo for which no precomputed scores existed.

## [1.4.19] - 2026-12-27

### Added & Improved
- **Explanatory & Auto-Collapsing Position Comments**: Added a Creator Details toggle (`📖 Explanatory` / `📖 Erklärend`, repo schema v4) to mark explanatory position comments that appear in full on first view (tracked per profile in `user_seen_comments`, user schema v6) and collapse to one line with clickable `...` afterwards. Added opt-in Trainer Settings (`Comment Display (Auto-Collapse)`) with an interactive preview and configurable rules for long intros before a variation starts, earlier moves in the move history, and same-session duplicates (all off by default).
- **Guidebook AI Notice Banner**: Added a full-width, theme-aware top notice banner in the Help Center (`HelpHandbookDialog`) stating that guidebook explanations are currently AI-generated and will be manually revised.
- **Visual QA Dialog Coverage**: Added `HelpHandbookDialog`, `AskQuestionDialog`, `VariationTranslationDialog`, and the scrolled Trainer Behavior comment-settings view to `scripts/multilingual_visual_test.py` (100% dialog coverage).

### Fixed
- **Visual QA & UI Contrast Polish**: Stacked the Engine Path input above its Browse/Download buttons with a full-path tooltip to prevent path prefix truncation (`page_general.py`), crisped Settings section header contrast (`styles.py`), matched the Creator comment language button (`🌐 EN`) surface to the Details toolbar (`editor_panel.py`), improved disabled button contrast in Online Game Review (`game_review_dialog.py`), and fixed an unformatted `{count}` placeholder on the initial Apply button in `VariationTranslationDialog`.

## [1.4.18] - 2026-12-27

### Added & Improved
- **Chess-Aware Variation Name Translator**: Added a Variation Name Translator (`variation_translation_service.py`, `variation_translation_dialog.py`, `assets/translations/opening_glossary.json`) in Creator settings to translate repertoire variation names (`V1`–`V3`) across languages using chess-aware move detection, ECO position lookup, and a curated chess glossary, with an editable preview, filters, and jump-to-position support.
- **Database, Creator & Transposition Performance Optimizations**: Added bulk move insertion (`add_moves_bulk`), target-level preloading and improved cache handling in the Transpositions tab, new composite SQLite indexes (user schema v5), file-signature DB initialization caching, and streamlined Hole Finder, Training, and Repertoire Core queries.

### Fixed
- **Dark Mode Polish across Dialogs & Widgets**: Fixed dark mode styling, contrast, splitter handles, HTML changelog rendering, and custom-painted widgets across update, Stockfish, Lichess token, login, stats, settings, and game review dialogs, board previews, and piece set previews, with expanded regression tests (`tests/test_dark_mode.py`).

## [1.4.17] - 2026-12-27

### Fixed
- **Chessboard Border Visual Fix**: Removed the unintended inner rectangle box around the chessboard inside `#BoardPanel` by restoring transparent board padding and zero panel margins while preserving all 120 Hz+ piece-dragging and animation optimizations.

## [1.4.16] - 2026-12-27

### Added & Improved
- **120 Hz+ Smooth Piece Dragging & Board Animations**: Updated target FPS detection to use the highest-Hz connected monitor (including Windows 11 Dynamic Refresh Rate and display hot-plug events), enabled opaque board painting (`WA_OpaquePaintEvent`) to eliminate ancestor `#BoardPanel` stylesheet repaints on every frame, added incremental square-patching across slides, piece pickup, legal-move dots, and drops, added sub-rect snapshot blitting and frame backpressure, and enabled 1 ms Windows timer resolution with rate-limited synchronous dirty-rect repaints during piece dragging.

### Fixed
- **Missing DB Guard in Repertoire Stats Worker**: Guarded the background repertoire stats worker against missing `.db` files to prevent uncaught `FileNotFoundError` exceptions.

## [1.4.15] - 2026-12-26

### Added & Improved
- **Searchable In-App Handbook & Contextual Help (`?` / `F1`)**: Added a non-modal, bilingual (DE/EN), theme-aware two-pane Handbook (`help_service.py`, `help_dialog.py`, `help_diagrams.py`, `assets/help/{de,en}.json`) with 16 articles, 12 embedded HiDPI SVG diagrams, live in-text search highlighting, sequential page navigation, direct Discord question submission (`AskQuestionDialog`), and contextual `?` deep-link buttons across the title bar, Creator tabs (Transpositions, Search Mode, Rep-Kontrolle, Candidate Moves), Settings headers, and setup/login dialogs.
- **Experimental Dark Mode & Keybindings**: Added experimental Dark Mode theme support (`page_appearance.py`, `styles.py`) and customizable keyboard shortcuts (`core/keybindings.py`, `page_keybindings.py`).
- **Search Mode, Lichess & UI Polish**: Improved Search Mode isolation & Top 50 handling, auto-added Lichess token username with auto-sync on add, and upgraded title-bar `?` and bug icons to crisp `2×` HiDPI rendering.

## [1.4.14] - 2026-12-23

### Added & Improved
- **Online Games Review (Lichess & Chess.com)**: Added a non-intrusive, fully disableable per-profile Online Games sync & deviation quiz system (`game_fetch_service.py`, `game_deviation_service.py`, `game_review_dialog.py`, `page_online_games.py`) supporting multiple usernames per platform, automatic Lichess `until`-pagination past the 300-game cap, global and per-repertoire start dates (defaulting to the last 6 months), smart settings-diff rescanning, live loading progress bars, 3-launch delayed discovery banner, and configurable Leitner SRS impact modes.
- **In-Place Game Deviation Quiz Mode**: Added interactive deviation quizzing directly on the main Trainer board with warm Opening Fenix banner styling, **Auto-Weiter (`⚡`)** and board-click advancing, dimmed mode-incompatible buttons with switch confirmation, and **✓ Accept Move** to permanently accept intentional deviations.
- **Bundled Repertoire Updates**: Added automatic detection and update dialog for bundled repertoires (`bundled_repertoire_update_service.py`, `bundled_repertoire_update_dialog.py`).
- **Release Pipeline & Docs**: Added GitHub Pages landing page (`docs/index.html`), polished README, and per-PC release ETA tracking (`release_timer.py`).

### Fixed
- **Deviation Matching & Concurrent Sync Safety**: Fixed engine `good_moves` outside the repertoire from suppressing real user deviations, added per-profile sync locking to prevent concurrent SQLite `UNIQUE` constraint errors, fixed Qt `&` mnemonic rendering in checkboxes, and fixed `QDateEdit` dropdown chevron rendering.

## [1.4.13] - 2026-12-21

### Added & Improved
- **Creator Move Arrows Settings & Pos.-Prio Emphasis**: Added a dedicated `🧭 Zug-Pfeile (Creator)` card in Settings (`page_appearance.py`, `board_previews.py`, `board_widget.py`) with live preview, custom arrow color, arrow style, thickness, opacity, white outline with adjustable width (`20%–250%`), and percentage-based **Pos.-Prio** emphasis modes (`uniform`, `opacity`, `thickness`, `both`) with configurable fade and size-difference intensity sliders.
- **Independent White Outline Width for Training Arrows**: Added an independent white-outline width slider next to `Weiße Umrandung` in the `➡️ Zug-Hinweis-Pfeil (Neue Züge lernen)` settings card.
- **Crash Reporting & Bug Report Integration**: Added `crash_report_service.py` with automatic crash-log detection and improved bug report diagnostics (`main.py`, `core/logger.py`, `bug_report_dialog.py`).
- **Cloud Sync Hardening & Diff Summaries**: Hardened Cloud Sync against stale overwrites and sleep/wake races, added diff summaries and polished sync dialogs, and deduplicated Cloud Sync IO helpers.

### Fixed
- **100% Draw Bar Color & Learning-Mode Highlight**: Fixed 100% draw bar coloring and learning-mode variation-end highlighting.

## [1.4.12] - 2026-12-19

### Added & Improved
- **Redesigned Creator Analysis Tab**: Upgraded the Engine panel to a Lichess-inspired layout with a warm terracotta sliding toggle switch, prominent live evaluation, larger `Stockfish` / `Tiefe` labels, a matching thin horizontal `EngineEvalBar`, unbadged bold variation scores, and a dedicated gear (`⚙`) settings page for Depth, Lines, Cores, and Memory (`analysis_database_panel.py`, `creator_window.py`, `editor_panel.py`).
- **Dual Opening Database View & Lichess-Style Bars**: Added a second optional opening database stacked inside one unified card with a hairline + grip-dots draggable divider (`SectionDividerSplitter`), inline database selectors with compact labels (`db_combo_*`), move popularity %, Lichess-style pill-shaped W/D/L outcome bars, and automatic multi-DB fetching (covering DB 1, DB 2, and the repertoire's defined Elo).
- **Lichess API-Token Error Handling**: `fetch_single_position_lichess()` now detects and reports structured status codes (`no_token`, `unauthorized`, `rate_limited`, `network`), showing clear feedback and a direct **`API-Token einrichten`** button when no valid Lichess API token is configured.
- **Transpositions Tab Polish**: Refined layout, spacing, and visual consistency across display profiles.

### Fixed
- **Blacked-Out QComboBox Popups on Windows**: Extended `_GlobalTooltipFixFilter` in `gui/styles.py` with `get_combobox_popup_style()` to enforce opaque light-mode styling on `QComboBoxPrivateContainer`, scoped container transparent stylesheets by `#ObjectName`, documented the rule in `AGENTS.md`, and added a regression test.
- **Database Column & Label Clipping**: Added `MoveIndicatorDelegate.sizeHint()` so moves like `Nf3` and `O-O-O` never clip, added dropdown chevrons and rounded close buttons, and shortened DB selector labels to prevent truncation on `2.8k_oled` viewports.

## [1.4.11] - 2026-12-19

### Added & Improved
- **Custom Board Themes & Chess Piece Sets**: Added `piece_set_manager.py` and bundled multiple chess piece sets (`cburnett`, `chessnut`, `fantasy`, `mpchess`, `spatial`) with live board/piece previews and customizable board colors in Settings (`page_appearance.py`, `board_previews.py`, `board_widget.py`).
- **Due-Move Indicator Dot on Repertoire Tabs**: Added a centered amber dot inside each repertoire tab's mini-donut (`charts.py`, `main_window.py`) whenever a course has due moves, making even 1–3 due moves in large repertoires immediately visible at a glance.
- **Variation Tree Popover & Repertoire Management**: Enhanced `VariationTreePopover` layout/interactions and improved repertoire metadata, maintenance, deletion, and rename handling across profiles and Cloud Sync.

### Fixed
- **Startup CloudSync Guard & Exit Handling**: Prevented `main.py` from running a shutdown CloudSync push when the user aborts startup on an active-other-device warning, preserved non-zero exit codes on startup crashes, and used `is_free_training_profile` for auto-login checks.
- **Startup Stale-Cache Flicker & Initialization Ordering**: Applied due-move catch-up to `TrainingManager.get_stats(allow_stale_cache=True)` so the first repertoire tab and main chart no longer flicker with stale counts at startup, moved `MainWindow` title localization after profile language loading, parented `stats_update_timer`, applied the stylesheet before `init_ui()`, and ensured profile DB pools are disposed on profile switch.

## [1.4.10] - 2026-12-17

### Added & Improved
- **UX Streamlining & Safety Confirmations**: Added Back-button navigation to `GuidedTourOverlay`, live search across lazily loaded pages in `UnifiedSettingsDialog`, selection hints/gating in `RepertoireSelectionDialog`, Creator tab hiding via context menu, and confirmation/preview prompts for destructive Creator and Cloud Sync actions (pruning moves, priority leveling, repertoire deletion, and Cloud force push/pull).
- **Range-Aware Level Promotion & Demotion Audit**: Expanded Creator's Hole Finder `Level Promotion` and `Level Demotion` modes to scan across level ranges (`Level N & deeper` / `Levels 1–N`) with clearer target-level selectors and localized feedback.
- **Performance & Logging Optimizations**: Cached repertoire Lichess Elo metadata and comment-language lookups, guarded redundant priority overlay passes in `TrainingManager`, added an in-memory fast path for `get_variation_entry_point_fen`, avoided full repertoire reloads when toggling learning mode, and switched `core/logger.py` to a 2 MB `RotatingFileHandler` at `INFO` level.
- **Localization & Code Hygiene**: Completed DE/EN localization for remaining Creator, Settings, and Main Window dialogs, refined `VariationTreePopover`, and hardened test isolation.

### Fixed
- **Login Auto-Create Guard & Native Close Filter Lifetime**: Prevented `LoginDialog` from spawning the "Create New Profile" modal during auto-login loading overlays, and eliminated a `ModalTaskbarCloseFilter` reference cycle / dangling native event filter crash on Windows.
- **Audit & Dialog Polish**: Fixed level promotion/demotion range filtering, variation tree popover edge cases, and inconsistent dialog error/status messages.

## [1.4.9] - 2026-12-16

### Added & Improved
- **DAG-Aware Level Health & Actionable Auto-Repair**: Replaced tree-style level propagation with a unified active-path bottleneck reconciler (`compute_active_path_levels`, `reconcile_repertoire_levels`) in `repair_service.py`, upgraded the Creator `Level-Gesundheit` audit tab with entry-point grouping, per-row 1-click repairs, and bulk safe auto-repair with preview confirmation, added active/unreachable badges to `Stellungs-Analyse (Debug)`, and integrated real level-health checks into `DiagnosticDialog`.
- **Day-Boundary Alignment & Pull-Forward Line Due-Date Sync**: Improved SRS scheduling so due dates align cleanly to day boundaries and pull-forward training lines stay synchronized.
- **Modular Codebase Architecture**: Refactored `CreatorWindow`, `CreatorBackend`, `UnifiedSettingsDialog`, and `core/utils.py` into dedicated tab, mixin, settings-page, and core utility modules (`creator/tabs/`, `core/services/creator/`, `gui/dialogs/settings/`, `paths.py`, `config_service.py`, `chess_text.py`, `net_utils.py`, `events.py`, `thread_registry.py`) with automated architecture boundary tests.
- **Release & Update Improvements**: Enhanced update/Stockfish update services, book export handling, and chess translation glossary coverage.

### Fixed
- **Inactive-Move Priority Score Inflation**: Fixed global (`calculate_priority_scores`) and local (`calculate_local_priority_scores`) priority calculations to exclude inactive opponent moves, zero deactivated subtrees across both `Move.priority_score` and multi-Elo `MovePriority` rows, and recompute surviving transposition targets on move toggle or deletion; filtered inactive incoming moves out of `_get_pos_prio`, `hole_finder_service`, `detect_islands`, `transposition_mixin`, and `explorer_service`.
- **Active-Path Navigation & Training Gating**: Prioritized active root-reachable paths in `get_path_to_fen` (preventing inactive branches from hijacking navigation to transpositions) and hardened opponent-move active/level gating across `training_service.py`, `navigator_service.py`, and `statistics_service.py`.

## [1.4.8] - 2026-12-14

### Added & Improved
- **Chess-Aware Comment Translation Pipeline**: Added `chess_translator.py` and `chess_glossary.json` to translate repertoire comments between German and English while preserving ChessBase tags (`[%cal ...]`, `[%csl ...]`), masking SAN notation/squares, converting piece letters, and applying chess terminology/grammar cleanup.
- **Customizable Board Drawings & Live Settings Previews**: Added configurable arrow styles (`build_lichess_arrow_path`, `paint_styled_arrow`), drawing color palettes, thickness scaling, custom drawing keybindings (`get_drawing_keybindings`), and interactive resizable board previews in `UnifiedSettingsDialog` (`LiveBoardPreviewWidget`, `SolutionArrowPreviewWidget`, `CreatorDrawingsPreviewWidget`).
- **Multi-Monitor Display Placement & Persistence**: Added `display_utils.py` to resolve and persist the preferred/last-used monitor across `LoginDialog`, `MainWindow`, `CreatorWindow`, and `WindowManager`.
- **Read-Only Repertoire Inspection & Local UI Cache**: Added `local_ui_cache.py` with `connect_sqlite_readonly` so repertoire metadata/UI inspection never mutates `.db` files or triggers spurious cloud sync writes.

### Fixed
- **Board Animation, Resize & Navigation**: Fixed animation dirty-rect ghosting artifacts on `ChessBoardWidget`, improved corner-resize behavior, notation auto-scrolling, and Creator navigation stability.

## [1.4.7] - 2026-12-11

### Added & Improved
- **Automatic Stockfish Update Notifications & In-App Updater**: Added `stockfish_update_service.py` and `StockfishUpdateDialog` to check official Stockfish GitHub releases, detect the local engine version via UCI, download and atomically replace binaries (`select_stockfish_windows_asset` / `StockfishDownloaderWorker`) while safely releasing running engines, with snooze, permanent opt-out, manual check in `UnifiedSettingsDialog`, and session-wide coordination across `LoginDialog`, `MainWindow`, and `CreatorWindow`.
- **Creator Audit Hub & Overhaul Breakdown**: Redesigned the Creator Hole Finder / Audit workflow with a dedicated Hub page, settings popovers for Hole Finder and Transpositions, inline exemption controls with an undo bar, responsive audit layouts, and an Overhaul variation breakdown with per-session review badges.
- **Engine Background Lifecycle & Power Management**: Added `disable_engine_power_throttling` and automatic background/minimized engine state syncing (`_sync_engine_background_state`, `_on_application_state_changed`) across `EngineThread` and `CreatorWindow`.
- **UI & Rendering Polish**: Added `font_scale` support to `markdown_to_github_html`, custom audit icons (`get_audit_icon`), `_GlobalTooltipFixFilter` in `styles.py`, and full DE/EN localization updates.

### Fixed
- **Trainer Alternate-Move Button & Repertoire Reload**: Fixed `btn_smart` remaining enabled/orange when playing an alternate move after a wrong move, and preserved training state when reloading the active repertoire (`_reload_active_repertoire_preserving_training`).
- **Creator Session Recovery**: Ensured reopening Creator at the current position reconnects cleanly when the backend database session was closed.

## [1.4.6] - 2026-12-08

### Added & Improved
- **Level-Aware Automatic Comment Language Selection (50% Coverage Threshold)**: Updated `resolve_auto_comment_language` (`utils.py`) and `MainWindow.get_effective_comment_language` so `Auto` mode only selects the app language when it covers at least 50% of commented positions in the currently active training level (or overall for All Levels), otherwise falling back to the dominant language for that scope instead of picking a language with only a handful of stray comments.
- **Cached Per-Level Comment Language Stats**: Persisted compact cumulative per-level comment counts in repertoire `metadata` (`available_comment_language_stats`, cache version `3`) alongside zero-I/O file-signature-validated in-memory caches in `repertoire_core_service.py`, with a single-language fast path that skips move/level joins and automatic cache invalidation on Creator move/level edits.
- **Live Level-Aware Card Labels & Low-Coverage Tooltips**: Updated `RepertoireConfigCard` (`unified_settings_dialog.py`) and `OpenTrainingDialog` to refresh `Auto (DE/EN)` labels and variation languages immediately when switching levels, and added localized DE/EN low-coverage tooltips (`card_comment_lang_tooltip_low_coverage`) explaining why another language was selected.

## [1.4.5] - 2026-12-07

### Added & Improved
- **Miller-Columns `Variantenbaum` Popover with Live Mini-Board**: Replaced the flat `Variantenbaum` dropdown in `CreatorWindow` and the variation filter menu in Training Mode (`MainWindow`) with a fixed-geometry Miller-columns popover (`VariationTreePopover` backed by `build_variation_tree_data`), featuring pinned root selection (`Start Position` / `Alle {repo}`), adaptive 1–3 columns, diagonal hover-intent tolerance, keyboard navigation, and a live `MiniChessBoardWidget` preview with `Prio` percentage and cumulative active repertoire move counts per level.
- **Smooth Alpha-Mask Edge Fade for Repertoire Tabs**: Replaced the solid-color edge overlay in `FadingScrollArea` (`common.py`) with a true `CompositionMode_DestinationIn` smootherstep alpha-mask effect (`_HorizontalEdgeFadeEffect`) and tuned `GlassPill` scroll-area padding (`styles.py`, `repertoire_tabs.py`).

### Fixed
- **Clean Anchor Selection & Windows Popup Shadow**: Anchored top-level variation nodes to their exact entry positions instead of deeper transpositions, enabled `variation_3` filtering via the Training Mode popover, and suppressed Windows' native `CS_DROPSHADOW` frame artifact on `VariationTreePopover` (`NoDropShadowWindowHint`).

## [1.4.4] - 2026-12-07

### Added & Improved
- **Engine Responsiveness & Windows Performance**: Opted UCI engine subprocesses (`EngineThread` and `InstantMultiPVThread`) out of Windows 11 EcoQoS / execution-speed power throttling (`disable_windows_power_throttling`), lowered live UI emit throttling (`40 ms`) with targeted info flags and bound-noise filtering, kept the engine warm across quick Stop/Start toggles (`120 s` idle grace, immediate release on lockout), added a `4096 MB` Hash option with persisted `engine_threads` and live Settings reload, and debounced SQLite evaluation writes (`_db_eval_flush_timer`).
- **Soft-Tinted Selection & Active-State Styling**: Replaced solid orange selection fills with a warm soft-tinted palette (`selection_soft_bg`, `selection_soft_hover_bg`, `selection_soft_text`) and orange borders across Creator candidate moves (`CandidateMoveItemDelegate` unified row pill), NAG annotation buttons, `GlassPill` toggles, Trainer `ActionButton` toggles, revealed move highlights, and Login language buttons, along with updated selected-row checkbox indicators.
- **Creator Keyboard & Back-Button Navigation**: Added focus-tracked `WindowArrowKeyFilter` (`common.py`) so arrow keys navigate moves and candidate lines consistently from any non-text widget in `CreatorWindow` (while respecting editable inputs, popups, and blocking overlays), enabled `ClickFocus` on `ChessBoardWidget`, disabled unintended arrow-key widget scrolling in `MainWindow`, and added `BackParentsMenu` so re-clicking `Back` while the transposition parent menu is open steps back via the default incoming move.
- **Deferred Update Installation & Stale Installer Cleanup**: Deferred silent update installer launches (`request_app_update_install`, detached process) until after DB cleanup, Cloud Sync push, and lock release complete in `main.py`, added localized DE/EN `"Starting installation..."` status text, and added automatic cleanup of older `OpeningFenix_Setup*.exe` temp files (`cleanup_old_installers`) on startup and before downloads.

### Fixed
- **Clean Shutdown & Modal Dialog Exit Handling**: Added `request_app_exit()`, `close_all_windows_and_quit()`, and Windows `WM_ENDSESSION` handling in `native_close_filter.py` (rejecting nested modal dialogs deepest-first while respecting active blocking modals) and wired it into `UpdateDialog`, `UnifiedSettingsDialog.restart_application`, and `WindowManager` so closing via taskbar, Windows shutdown, restart, or update install exits cleanly without reopening the Login screen.
- **Creator Engine Analysis Table Alignment & Sizing**: Fixed `table_engine` row heights (`Fixed` resize mode), cell padding, widget-aware `QFontMetrics` header measurement, consistent center alignment across status and analysis rows, and clearing stale `first_uci` item data.

## [1.4.3] - 2026-12-05

### Added & Improved
- **Perceptual Audio Volume Scaling & Slider Preview**: Added quadratic perceptual volume mapping (`volume_percent_to_gain`, $(v/100)^2$) across `MainWindow`, `CreatorWindow` (including `CreatorWindow.set_master_volume`), and `UnifiedSettingsDialog`, switched `_WinAsyncSoundEffect` temp WAV caching to basis-point versioned files (`_v2_g*.wav`) for fine quiet-end precision (`1–10%`), and added a `"move"` preview sound when releasing the volume slider above `0%`.
- **Unhandled Exception Logging**: Installed a safe `sys.excepthook` in `main.py` so unexpected exceptions log full tracebacks to `app.log` instead of silently aborting Qt.

### Fixed
- **Crash When Closing While Background Threads Run**: Extended worker waits, made `AutoBackupThread` interruptible between and around backups, detached still-running `QThread` workers (`setParent(None)`) into keepalive pools in `MainWindow.closeEvent`, `UnifiedSettingsDialog.stop_all_workers`, and `_SessionUpdateCoordinator._on_app_about_to_quit`, and drained detached pools during app teardown to prevent `QThread: Destroyed while thread is still running` (`0xc0000409`) crashes.
- **Native Close Filter Exception Guard**: Wrapped `ModalTaskbarCloseFilter.nativeEventFilter` completely in `try/except BaseException` with `sip.isdeleted` guards so Windows native event callbacks cannot abort Qt.
- **Frozen App Exit Crash (`MSVCP140.dll` / `greenlet`)**: Excluded unused `greenlet` from `Opening Fenix.spec` so installed Windows builds no longer bundle `_greenlet` against PyQt6's older `MSVCP140.dll`.

## [1.4.2] - 2026-12-04

### Added & Improved
- **Session-Wide Update Notifications & Async Login Check**: Coordinated automatic GitHub update checks across `LoginDialog`, `MainWindow`, and `CreatorWindow` via `_SessionUpdateCoordinator` so update checks run asynchronously without delaying startup, hand off cleanly during profile/Creator transitions, and prompt at most once per app session.
- **Creator NAG Menu Tooltips**: Added localized DE/EN hover tooltips and status tips to the Creator move annotation (`NAG`) submenu (`_build_nag_menu`).
- **Multi-Display Visual QA & Localization Polish**: Improved HiDPI scaling, dialog layout spacing, combo box styling, locale-aware number/interval formatting, and DE/EN localization across `UnifiedSettingsDialog`, `ExportDialog`, `RepertoireStatisticsDialog`, `BugReportDialog`, `CourseIntroDialog`, `FAQDialog`, `TaskCenterDialog`, `UpdateDialog`, and `AutoAdjustButton`.

### Fixed
- **Duplicate Update Prompts**: Prevented `UpdateDialog` from popping up twice when opening or switching between Trainer and Creator within the same session.
- **PyMuPDF Deprecation Warning**: Switched PDF textbook page-number inspection in `book_export_service.py` from legacy `import fitz` to `import pymupdf`.

## [1.4.1] - 2026-11-28

### Added & Improved
- **Create Empty Repertoire During Profile Setup**: Added a `+ Create Empty Repertoire` action directly inside `RepertoireSelectionDialog` (backed by `create_empty_repertoire()`), allowing users to create and auto-select an empty repertoire with chosen color and default levels even when no courses exist yet.
- **Lichess API Token Prompt in Guided Tours**: Extended `GuidedTourOverlay` with optional action buttons and added an interactive Lichess API token setup step to both the Trainer and Creator onboarding walkthroughs whenever no valid token is configured yet.

### Fixed
- **Public & Microsoft Store Example Course Packaging**: Fixed `build_installer.py` (`build_public`) and `build_msix.py` (`prepare_clean_public_store_bundle`) to freshly stage `Tarrasch Example Course` from the project root and fail fast if no example `.db` is bundled; updated `sync_cloud_repertoires.py` to merge Cloud Sync v2 `.assets.fenixsync.zip` archives into their corresponding repertoire folders and remove legacy `*.assets` folders.

## [1.4.0] - 2026-11-26

### Added & Improved
- **Microsoft Store Distribution & MSIX Packaging**: Added MSIX packaging (`scripts/build_msix.py`, `installer/AppxManifest.template.xml`, `installer/msix_config.json`) for **Opening Fenix Chess**, `PRIVACY.md`, automatic Store-mode detection (`is_store_version()`), Store-native Software Updates UI, and automated Store publishing support (`scripts/publish_msstore.py`) in `/release-version`.
- **Creator, Hole Finder & Backup UX**: Added click-on-board quick start, Creator back-navigation return-move and incoming transposition highlighting, Hole Finder coverage warnings and filters, ZIP course import with ZipSlip protection and drag-and-drop filtering, portable backup export/validation/external import, and reliable window foreground activation.

### Fixed
- **MSIX File & PDF Export Compatibility**: Resolved real unvirtualized MSIX `LocalCache` paths in `get_default_user_dir()` and `get_real_temp_dir()` so Explorer folder actions (Resources, Repertoires, Profiles, Course Share), downloaded engines, and headless Chromium PDF textbook exports work reliably inside Microsoft Store packages, and skipped overriding the native MSIX taskbar AppUserModelID.

## [1.3.16] - 2026-11-25

### Added & Improved
- **Multi-Elo Support per Course**: Courses can now store and score multiple Lichess Elo brackets (`MovePriority` table and `active_lichess_elo` per user/course) with instant, zero-recalculation switching on active Trainer course cards, `EloPills` multi-Elo selection in Task Center single and batch imports, automatic multi-Elo refresh in `MaintenanceOrchestrator`, and full DE/EN localization.
- **UX, Onboarding & Diagnostics**: Added `BugReportDialog`, refined `TourOverlay`, `FAQDialog`, and pre-launch UX improvements across `MainWindow`, `UnifiedSettingsDialog`, `OpenTrainingDialog`, and `StatsDialog`.
- **Cloud Sync & Backup**: Improved `CloudSyncService`, `CloudSyncManager`, and `BackupService` reliability, and added read-only cloud repertoire sync (`scripts/sync_cloud_repertoires.py`) for release packaging.

## [1.3.15] - 2026-11-23

### Added & Improved
- **Multi-PC Cloud Synchronization (Google Drive / OneDrive)**: Added safe snapshot-based cloud sync (`CloudSyncService`, `CloudSyncManager`, and Sync Inspector UI) that runs SQLite databases locally in `local_workspace/` for corruption protection and synchronizes verified snapshots on startup, after training, and on exit. Includes multi-device lock detection, offline mode resilience, provider conflict notices, per-item exclude/force push/pull controls, optional syncing for portable settings, spellcheck user dictionary, and engine cache, plus quick cloud sync controls in `LoginDialog` and full DE/EN localization.
- **Repertoire Graph LRU Caching & Prewarming**: Added LRU repertoire graph caching and background prewarming (`prewarm_repertoire_graph`) in `TrainingManager` along with non-blocking stale-cache ELO lookups for faster repertoire switching.
- **UI Responsiveness & Drawing Polish**: Added asynchronous spellcheck dictionary initialization with deferred rehighlighting (`SpellCheckService` / `SpellCheckHighlighter`), lazy batch table population in `TaskCenterDialog`, refined live arrow/circle drawing previews in `ChessBoardWidget`, and layout/workflow improvements across `CreatorWindow`, `RepoSelectionDialog`, `ExportDialog`, and `UnifiedSettingsDialog`.

## [1.3.14] - 2026-11-19

### Added & Improved
- **Visual QA & HiDPI Layout Polish**: Improved responsive multi-display visual test capture for `CreatorWindow` and `UnifiedSettingsDialog`, and shortened the repertoire card comment-language label (`Auto (App Language)` / `Auto (Programmsprache)`) to prevent mid-word dropdown truncation.

### Fixed
- **Localization & Dialog Clipping**: Completed missing DE/EN translations and fixed text wrapping/spinbox sizing in `HoleRecommendationSettingsDialog`, `LichessTokenDialog`, `ExportDialog`, `CourseImportDialog`, and Settings (`About` notice and escaped `&` in `Warteschlange & Verlauf`).
- **Statistics & Repertoire Selection Overflow**: Split `RepertoireStatisticsDialog` profile/level selectors and KPI badges into two rows with word-wrapping level tiles so `Level 3`, `Unlearned`, and `Box 7` no longer clip; added equal column stretches and text elision to `RepertoireSelectionDialog` so long repertoire names do not push right-column buttons off-screen.

## [1.3.13] - 2026-11-18

### Added & Improved
- **Favorite Repertoires in Load Repertoire Dialog**: Added a star toggle button (`★`/`☆`) on each repertoire card in `RepoSelectionDialog` that sorts favorites to the top and persists across sessions.
- **Load Repertoire Startup & Title Layout**: Eliminated redundant QSS/layout passes in `RepoSelectionDialog`, cached `QFontMetrics`, and added title auto-shrinking (down to 50%) with ellipsis fallback so long course names never overlap card images.

### Fixed
- **Analysis Tab Engine Stop**: Fixed `EngineThread` leaving the UCI engine process running in the background after stopping analysis in the Creator Analysis tab by immediately interrupting the active `analysis` search.
- **Test Teardown Reliability**: Fixed `MainWindow` fixture teardown ordering in `test_stats_update.py`.

## [1.3.12] - 2026-11-17

### Added & Improved
- **Drawings-Only PGN Import**: Added `import_pgn_drawings_only` and Creator/Settings UI options to import only arrows and square highlights (`[%cal]`/`[%csl]`) for existing repertoire positions without adding moves, levels, or text comments, with full DE/EN localization.
- **Course Import & Task Center Improvements**: Improved `CourseImportDialog` responsiveness with lazy chapter population, enhanced `TaskManagerService` and `TaskCenterDialog` job cancellation/restart handling, and added `DatabaseManager` orphaned-pages integrity checks.
- **Board Animation, Audio & UI Stability**: Refined `BoardWidget` animation timing and async Windows sound playback (`_WinAsyncSoundEffect`), debounced stats/DB commit timers, and expanded unit/UI test coverage.

## [1.3.11] - 2026-11-16

### Added & Improved
- **Trainer Performance & Preloading Overhaul**:
  - Added background repertoire preloading (`_schedule_repertoire_preload`) on repertoire switch to warm up caches and pre-fetch the first training challenge so starting training is instant.
  - Replaced SQLAlchemy ORM hydration in `_ensure_forward_cache` with raw SQL tuple loading into lightweight `@dataclass(slots=True)` objects (~3x faster cold cache build on 40k+ position repertoires).
  - Added verified-database fast path in `DatabaseManager.__init__` and tuned SQLite PRAGMAs (`cache_size=-64000`, `mmap_size=268435456`) to eliminate redundant integrity/schema checks when switching repertoires.
  - Added in-memory `get_history_for_move` parent walking, debounced `user_session` commits during training, background `preload_next_challenge`, hoisted comment-language metadata lookups, and avoided rebuilding repertoire tab widgets on tab clicks.
- **Storage, Sync & Stability Improvements**: Improved storage/profile handling, cloud sync resilience, and general UI/service stability.

## [1.3.10] - 2026-11-15

### Added & Improved
- **Smart Lead-up Animation Skipping for Deep Variations**: Added configurable lead-up animation skipping in `MainWindow.start_animation` and `TrainingManager` so deep lines can start directly at the variation's entry point instead of replaying every opening move from move 1.
- **Configurable Lead-up Settings & Session Controls**: Added a new *Lead-up Animation* section under *Training Behavior* in Settings supporting multiple skip modes (*Off*, *By Lead-up Mastery / Leitner Box* with default target Box 3, *Once per Active Session*, *After N Times per Active Session*, and *Always Start at Variation*), a *Show intro at least 1x per session* refresher toggle, separate behavior for *New Moves*, and *Instant Jump* vs. *Turbo Slide* skip styles.
- **Localization Parity**: Added complete German and English translations for all lead-up animation settings in `de.json` and `en.json`.

## [1.3.9] - 2026-11-12

### Fixed & Improved
- **Chapter Transposition Preservation (Option A)**: Resolved an issue where an earlier chapter (e.g. Vienna 1.e4 e5 2.Nc3) reaching a transposition point into a later chapter's opening tabiya (e.g. Four Knights 1.e4 e5 2.Nf3 Nc6 3.Nc3 Nf6) would absorb and generate the entire later chapter's tree into itself with misplaced sub-variation headings. Repertoire textbook generation now maps chapter entry positions beforehand and terminates branches that transpose into another chapter's starting positions with a clear, clickable cross-reference (↳ Zugumstellung auf Kapitel X), leaving each major opening to fully own and display its complete repertoire inside its designated chapter.
- **Accurate Chapter Move Counts & Scoped Sub-Variations**: discover_chapters now calculates chapter move counts and sub-variation badges strictly within chapter boundaries, avoiding bloated move counts in the table of contents caused by transpositions into other chapters.

## [1.3.8] - 2026-11-11

### Fixed & Improved
- **Installed App Textbook PDF Export Fix (`__COMPAT_LAYER=DetectorsAppHealth`)**: Fixed a critical Windows environment issue where the installed `Opening Fenix.exe` inherited `__COMPAT_LAYER=DetectorsAppHealth` from the Windows Program Compatibility Assistant / installer launch, causing headless Microsoft Edge / Chrome (`msedge.exe` / `chrome.exe`) to immediately abort with Exit-Code 0 and 0 bytes output. `_run_chromium_pdf` now executes Chromium with a sanitized environment dictionary (stripping `__COMPAT_LAYER`, `_PYI_*`, `QT_*`, and `_internal` library paths), `main.py` clears `__COMPAT_LAYER` at startup, and the Inno Setup installer launches the post-install application with `runasoriginaluser`.
- **90% SVG Diagram Deduplication (`SHARED_SVG_DEFS`)**: Replaced per-diagram duplication of static SVG `<defs>` (piece vector glyphs and board grid/coordinate paths) with a single shared `<defs>` block per textbook and lightweight `<use>` references per board diagram. This shrinks individual diagram SVGs from 31.3 KB to ~2.5 KB, reducing full-course HTML size on 12,000+ position repertoires from 122 MB to 12.6 MB and enabling full-repertoire 540+ page PDF generation in ~30 seconds without Chromium memory exhaustion.

## [1.3.7] - 2026-11-11

### Fixed & Improved
- **Textbook PDF Export Default Scope & Level Limiting**: Set "Nur bis Level" (level limit) to enabled by default in the export dialog when courses contain levels, defaulting to Level 1 (Starter Course). This prevents accidental massive whole-course exports (>12,000 positions) that overload Chromium's PDF renderer. Added confirmation warnings before exporting entire unfiltered repertoires as PDF.
- **Diagram Density & Sideline Pruning**: In deep sidelines and sub-variations, diagrams are now focused on moves with tactical arrows/highlights or meaningful explanatory commentary, eliminating thousands of redundant empty board diagrams and dramatically accelerating PDF generation.
- **Chromium Memory & Renderer Optimization**: Expanded Chromium headless memory limit (`--js-flags=--max-old-space-size=8192`), disabled extraneous extensions, sync, and network background services during rendering, and added early error detection and descriptive, actionable error reporting in Pass 1 and Pass 2.
- **Localization Parity**: Added full English and German translations for textbook options, level limit hints, and large export confirmation dialogs.

## [1.3.6] - 2026-11-11

### Fixed & Improved
- **Book Export Worker Thread Stability (`0xc0000409` Abort Fix)**: Resolved an immediate application crash occurring during book export error handling caused by an unimported `logger` reference in `threads.py` and `book_export_service.py` that triggered an uncaught `NameError` inside `QThread.run()`. All exceptions in `BookExportThread` are now completely trapped and safely routed to the GUI error signal.
- **Detached Thread Lifetime Management**: Prevented `qFatal("QThread: Destroyed while thread is still running")` crashes by keeping still-running worker threads alive in a global retention list until they cleanly terminate if the settings dialog is closed prematurely.
- **Chromium Multi-Strategy Headless PDF Rendering**: Chromium execution now uses forward-slash path sanitization and automatically tests modern (`--headless=new`), legacy (`--headless=old`), and standard (`--headless`) flags with an extended 240-second timeout to handle large course exports reliably.
- **PyInstaller Clean Build Enforcement**: Configured installer compiler to delete `build/` and run PyInstaller with `--clean` on every build to guarantee no stale cached bytecode archives are packaged.

## [1.3.5] - 2026-11-11

### Fixed & Improved
- **PDF Repertoire Textbook Export**: Fixed command-line path parsing in headless Chromium (Microsoft Edge/Chrome) when exporting courses with apostrophes (e.g. `Gawain's 1.e4 e5`), spaces, or special characters by isolating output rendering to clean temporary files and safely moving to destination.
- **SQLite Connection Safety**: Wrapped book export database connections in rigorous `try ... finally: conn.close()` to prevent file locks on cancellation or errors.
- **Repertoire Switch & Progress Stability**: Safely blocked progress dialog signals prior to destruction to avoid recursive dialog close events, and disconnected/stopped background enrichment and FEN index threads before loading a new repertoire to eliminate `0xc0000005` (Access Violation) and `0xc0000409` aborts.
- **Translations Completeness**: Added missing translation keys for PDF export and editor settings in German and English.

## [1.3.4] - 2026-11-09

### Fixed & Improved
- **Repertoire Backup Restore Fix (SQLite WAL & Memory-Mapped File Lock)**: Resolved `OSError: [Errno 22] Invalid argument` occurring when restoring repertoire backups while the course was actively loaded in Opening Fenix. Actively disposes database engine connections (`DatabaseManager.close_all_for_path` and `backend.close()`) prior to extraction, removes stale `.db-wal` and `.db-shm` sidecars, and skips legacy WAL/SHM archive entries during restoration.
- **Clean Backup Creation & Transaction Checkpointing**: Backups now issue `PRAGMA wal_checkpoint(PASSIVE)` before archive creation to ensure all recent transactions are committed into the main database, while strictly excluding temporary SQLite runtime files (`.db-wal`, `.db-shm`, `.db-journal`) from being archived.
- **Database Concurrency & GUI Responsiveness**: Added main-thread Qt event processing during SQLite busy retry loops to prevent interface freezes, deferred Creator transposition badge color checks to idle ticks, and cleaned up obsolete comment cleanup buttons and translations.

## [1.3.3] - 2026-11-06

### Fixed & Improved
- **2-Move Transposition Cache Re-Evaluation Fix**: Fixed a cache lookup flaw in `find_repertoire_transpositions` where positions already evaluated to target engine depth were re-evaluated by Stockfish from scratch when `recheck_unadded` was active, even when the worst candidate move was already verified >10 cp below the best move. Positions with cached evaluations are now properly reused across repeated scans.
- **Trainer Settings Repertoire Cards Height**: Increased the minimum and maximum height of the repertoire cards scroll container in the Trainer settings to comfortably accommodate 2.5 rows of extended cards without tight clipping.

## [1.3.2] - 2026-11-05

### Added & Improved
- **Per-Profile Repertoire Comment Language Selection**: Added a language selection dropdown directly to repertoire cards in the Trainer settings, allowing users to configure which language comments to display during training per repertoire. Options are dynamically filtered based on comments present in the course with low-CPU cached scanning.
- **Strict Comment Language Filtering**: Removed cross-language fallback in the Trainer so that when a specific comment language is chosen, only comments authored in that language are shown.

### Fixed & Polished
- **Repertoire Information Layout Overlap**: Resolved a layout constraint bug in the Trainer settings where the course title overlapped the cover image and level pills were compressed; ensured the details container expands gracefully to full vertical height without widening the column.
- **Scrollable Settings Pages & Stacked Widget Resolution**: Enabled outer page scrolling for the Repertoire Configuration page and refined `SettingsStackedWidget.currentWidget()` to transparently resolve wrapped scroll containers.
- **Repertoire Deletion Cache Invalidation**: Ensured `invalidate_all_repertoires_cache()` is called upon repertoire deletion and renaming to eliminate stale listings.

## [1.3.1] - 2026-11-03

### Performance & Improvements
- **Zero-Lag Creator Move Execution**: Eliminated SQLite write-lock contention during background enrichment (enrich_position) by decoupling network Lichess fetches, cross-course lookups, and Stockfish evaluations from database transactions, reducing GUI move execution under active enrichment from ~549 ms to ~2.8 ms (~196x speedup).
- **Subtree Pruning in Local Priority Propagation**: Optimized calculate_local_priority_scores to evaluate immediate outgoing moves first and prune unchanged sibling subtrees, speeding up root/early-move priority propagation on 14,000+ position repertoires from ~676 ms down to ~2.5 ms (~276x speedup).
- **Fast-Path Move Navigation & Indexed FEN Lookups**: Replaced unindexed GLOB table scans with O(1) indexed exact and range FEN queries (_get_pos_by_fen), added no-op fast paths in dd_move for existing repertoire moves, and batched outgoing transposition queries (ind_outgoing_transpositions).
- **Cached Overhaul Reachability & Targeted UI Refresh**: Cached reachable position sets and replaced chunked SQL count loops with set intersection in get_overhaul_stats (~27x faster), while restricting background enrichment callbacks to non-intrusive table updates.
- **Comment Cleanup & Multilingual Enhancements**: Added automatic and manual removal of redundant outer parentheses around comments (clean_outer_parentheses_from_text), improved meaningful comment detection across language stats, and refined dual-language comment auto-translation triggers during Overhaul sessions.

## [1.3.0] - 2026-11-03

### Added & Improved
- **Full Repertoire Line Priority Propagation**: Removed the 50/50 probability division when multiple active repertoire choices exist on player turns. Each player move now inherits 100% of the parent reach probability, evaluating every line as a full weapon without artificial dilution of downstream opponent moves.
- **Peak Overlap Reconciliation for Transpositions**: Repertoire paths that transpose into the same board position now take the peak/dominant probability of the converging lines, ensuring lead-up moves maintain accurate line priority while completely preventing probability doubling or artificial inflation.
- **Hole Finder & Background Sync**: Synchronized probability calculations across Hole Finder, Lichess download prioritization, and Repertoire Statistics to ensure consistent, accurate metrics throughout the entire application.

## [1.2.7] - 2026-10-29

### Fixed & Improved
- **Lichess Dynamic Cascading Unblocking**: Fixed an issue where Lichess imports previously only unlocked falsely skipped positions 1 ply at a time due to static batch evaluation. When an import discovers a move with active games (>0), downstream repertoire positions previously marked empty (`{}`) are now dynamically purged from the database, invalidated in-memory, and immediately added into the active depth queues (`remaining_pos_ids` and `positions_by_depth`), allowing entire multi-ply variations to be queried and populated in a single import run.
- **Deep 3-Ply Database Self-Healing**: Comprehensive pre-import sweep now identifies and cleans all legacy empty positions throughout the repertoire tree where any incoming 3-move lead-up path possesses active games, preventing stale cached results from blocking queries.
- **Safe Lichess Data Upsert**: Fixed an issue where existing database records were not updated upon receiving valid moves from the Lichess API, ensuring moves and timestamps are reliably persisted.

## [1.2.6] - 2026-10-29

### Fixed & Improved
- **Lichess Import 3-Move Lead-Up Skip Rule**: Replaced the previous 2-ply grandparent node skip heuristic with a rigorous 3-move lead-up sequence check ($m_3 \to m_2 \to m_1$). Positions are now only skipped if every incoming path has 0 games across all 3 preceding consecutive moves. Positions with depth < 3 or with any active games on incoming parent moves are never skipped, resolving issues where positions following played moves were erroneously marked as having 0 games.
- **Lichess Database Self-Healing**: Added automated detection and purging of legacy falsely skipped positions where incoming parent moves have games (>0). On subsequent Lichess imports, stale empty records are automatically cleared and re-queried from the Lichess API.
- **Background Task Center & Concurrent Jobs**: Introduced centralized background task management (`TaskManagerService`) with real-time status bar progress indicators, queue prioritization, error resilience, and graceful task cancellation.
- **Settings Dialog & Live Board Customization**: Enhanced Unified Settings with sidebar search, responsive preference categories, and live board theme preview rendering.

## [1.2.5] - 2026-10-26

### Performance & Polish
- **Zero-Tremble High-Performance Animation Pipeline**: Optimized piece slide animations by caching static board elements (squares, last-move highlight, stationary pieces, and drawings) into an off-screen QPixmap during active slides. Reduces per-frame draw calls from 120+ down to 2, achieving a 24x speedup (0.04 ms/frame vs ~1.0 ms/frame) and dropping animation CPU consumption by >95%.
- **Sub-Pixel Backing-Store Phase Alignment (Eliminated 1px Board Tremble/Shift)**: Fixed a 1-pixel vertical/horizontal board shift when entering and exiting animations on fractional High-DPI displays (such as 1.25x scaling). Extracted the child widget's sub-pixel physical offset (`rem_dx_phys = dev_dx - round(dev_dx)`, `rem_dy_phys = dev_dy - round(dev_dy)`) from `painter.deviceTransform()`, baked that exact sub-pixel phase into `_build_board_snapshot()`, and blitted the snapshot at `QPointF(-rem_dx_phys / dpr, -rem_dy_phys / dpr)` so that it lands on an exact integer physical pixel on the parent window's backing store.
- **Eliminated Start/Exit Margin Flash via Transparent Backing Store**: Fixed a start/exit visual flash where the outer padding and coordinates margin flashed from the parent glassmorphism beige gradient (`[212, 223, 231]`) to solid palette gray (`#f0f0f0`) during animations. Replaced opaque window palette fill with `Qt.GlobalColor.transparent` and separated coordinate label rendering (`_paint_coordinates`) to draw directly in `paintEvent` with native subpixel antialiasing.
- **Pixel-Perfect High-DPI Alignment**: Calculated backing store dimensions using `round(dim * dpr)` instead of integer truncation (`int(dim * dpr)`) to maintain identical antialiasing and subpixel precision across fractional High-DPI scales (1.0x, 1.25x, 1.5x, 2.0x).
- **Snapshot Invalidation Lifecycle & Fast Piece Iteration**: Implemented comprehensive snapshot invalidation across window resizing, board flipping, themes, highlights, and annotations, while optimizing piece rendering to iterate `board.piece_map()` directly.
- **Flicker & Tremble Regression Test Suite**: Added `tests/test_animation_performance_and_flicker.py` with 10 automated tests verifying 0 differing pixels between idle and animation states, parent-window sub-pixel offset invariance, High-DPI invariance, and seamless multi-move sequence handling.
 
## [1.2.4] - 2026-09-30

### Added & Improved
- **Adaptive MultiPV Engine Analysis**: Removed hardcoded MultiPV caps and shallow Stage 1 heuristics. Engine scans dynamically expand MultiPV until candidate moves drop below the score cutoff threshold or all legal moves are checked.
- **Strict Exhaustive Overwrite Guarantees**: Alternate moves are only overwritten if the analysis is mathematically proven exhaustive (cutoff reached or all legal moves evaluated); non-exhaustive runs merge good moves non-destructively.
- **Engine Cache Decoupling**: Separated transposition evaluations from alternate move lists in the global engine cache database (`engine_eval_cache.db`), preventing high-depth transposition lookups from masquerading as complete alternate moves analyses.
- **Creator Live Analysis Integration**: Interactive engine analysis in the Creator Analysis tab now evaluates exhaustiveness upon reaching target depth, safely updating alternate moves when exhaustive while preserving existing data when non-exhaustive without corrupting `analysis_depth`.
- **Engine Analysis Reset**: Added a dedicated reset tool in Unified Settings to clear engine analysis data (`good_moves`, `analysis_depth`, `engine_eval`) for a selected repertoire or all repertoires, with an explicit safety guarantee that user moves and training progress remain 100% untouched.

## [1.2.3] - 2026-09-28

### Fixed & Improved
- **Sequential Background Enrichment Queue & Freeze Prevention**: Replaced unbounded parallel background enrichment thread spawning with a single-worker FIFO queue and retry-backed database commits (`commit_with_retry`). Eliminates CPU exhaustion from multiple concurrent Stockfish engine instances and avoids SQLite write lock contention that previously caused application freezes when rapidly adding multi-move transpositions.
- **Dedicated Unanswered Moves ("Unbeantwortete Züge") Search Mode**: Added a dedicated scan mode in the Search Mode tab to identify positions where the repertoire ends without an answer on our turn (positions where it is our turn and no move exists in the repertoire). Removed the "Min. Popularity" threshold to scan all repertoire leaves without cutoff, and streamlined the table to 2 clean columns: `Letzter Zug` and `🎯 Antwort finden`.
- **Engine Eval Loss Column & Depth Selector**: In "unanalysierte populäre Züge", replaced the redundant "Typ" column with "Engine-Verlust", calculating centipawn loss against the top engine move. Added an in-tab engine depth selector (default: 18) leveraging the thread configuration from the Analysis tab.
- **One-Click Level Buttons & Tab Switching**: Added `+ L1`, `+ L2` level buttons to each unanalyzed move row; clicking adds the move to the selected level, removes the row, advances the board, and jumps to the Analysis tab to input our answer.
- **Automatic Level Recommendations & Rules Modal**: Configurable automatic level recommendations marked with `⭐`, with customizable popularity thresholds per level and an engine evaluation loss threshold (routing moves with loss >= 2.00 to the highest level) configured in `⚙️ Regeln...`.
- **Search Mode Cancellation & Dynamic Mode Switching**: Fixed an issue where switching search modes during an active scan left the background thread running and inserted misaligned results into the newly selected mode. The search button now remains active during execution, dynamically switches to `⏹ Abbrechen` (Stop/Cancel) with danger styling, and clicking it immediately cancels the running scan. Switching the search mode or changing levels/thresholds now safely cancels ongoing tasks, resets UI headers, and protects against delayed or out-of-order worker thread signals.
- **Search Tab Design Overhaul**: Sleek glassmorphism toolbar, unified parameter layout, and responsive table styling matching the Transpositions tab.

## [1.2.2] - 2026-09-24

### Added & Improved
- **Flexible Level Placement & Visual Live Preview**: Users can now insert new repertoire levels at any position (at the beginning, between existing levels, or at the end).
- **Interactive Move Assignment Strategy**: When inserting at an existing level position, users can choose between transferring existing moves to the new level (so the shifted level starts empty) or starting the new level empty while existing levels keep their moves.
- **Dynamic Level Structure Preview Table**: Real-time visual feedback in the "Add Level" dialog showing projected order, level names, target ELO, and move assignment badges ("⭐ Neu", "Verschoben", etc.).

## [1.2.1] - 2026-09-23

### Added & Improved
- **Cross-Course Engine Analysis Synchronization**: Added capability to reuse deep Stockfish evaluations across repertoires and courses that share common board positions, eliminating redundant engine evaluations and saving compute resources.
- **Robust Course Import & PGN Diagnostics**: Enhanced multi-file PGN course import with real-time progress feedback, syntax error detection and warning summaries, graceful skipping of ambiguous variations, and unified line targeting.
- **Bulk 1-Move Transposition Ingestion**: One-click action in Repertoire Creator to automatically import all discovered 1-move opponent transpositions into their recommended repertoire levels.
- **Cloud & Virtual Drive Rename Resilience**: Hardened folder and SQLite database renaming against file locks on cloud-synced storage (OneDrive, Google Drive) using automatic copy/move fallback, and expanded permitted repertoire name characters to support German umlauts and punctuation.
- **Popularity-Driven Transposition Ranking**: Opponent-reachable positions in the Hole Finder and Transposition scanner are now ordered by repertoire reach probability, Lichess game counts, and ply depth for faster discovery of high-impact transpositions.

## [1.2.0] - 2026-09-22

### Added & Improved
- **PGN Subvariation Import Controls**: Introduced granular subvariation import options allowing users to enable/disable subvariations and limit tree import depth, preserving clean repertoire structures.
- **Modernized Authentication & Login Flow**: Redesigned Chessable and Lichess login dialogs with real-time token validation, secure credential storage, and responsive glassmorphism styling.
- **Hole Finder & Candidate Moves Prioritization**: Incremental MultiPV evaluation for precise centipawn loss calculations and transposition-aware move rankings.
- **Creator Window Auto-Fit Geometry**: Hardened responsive board sizing accounting for container margins, preserving 1:1 square aspect ratios during window resizes.
- **Clean Public Installer Distribution**: Refined packaging pipeline to strictly exclude local user profiles and personal repertoires from the public installer build.

## [1.1.0] - 2026-09-19

### Added & Improved
- **ChessBase Board Annotations**: Interactive board drawing tools (arrows and circle highlights) with modifier key color customization.
- **Bidirectional PGN Tag Compatibility**: Full support for standard ChessBase `[%cal ...]` and `[%csl ...]` tags during PGN import and export.
- **Smart Trainer Display**: Hidden annotations during training challenges that automatically reveal at variation endpoints to display the author's strategic summary.

## [1.0.0] - 2026-09-18
 
### Added & Improved
- **Official 1.0 Production Release**: Comprehensive chess opening repertoire manager and active recall training system.
- **High-DPI Scaling Polish**: Conducted an end-to-end visual audit and layout optimization across all 12 core application windows and dialogs under high-DPI scaling (125%, 150%, 200%).
- **Engine Action Dialog**: Fixed fixed-width layout clipping by adopting dynamic DPI scaling (`scale()`) and minimum size constraints (`SetMinimumSize`), ensuring full visibility for action buttons.
- **Course Import Dialog**: Optimized headline typography, letter-spacing, and dialog dimensions to prevent button bar and header text overlap.
- **Repertoire Selection Modal**: Scaled dimensions to `800x640`, refined button typography and padding, and removed horizontal scrollbar clutter.
- **Creator Window Layout Hardening**: Polished Analysis tab with adaptive column sizing, smart percentage formatting, compact engine configuration, and streamlined Transposition tab toolbar.
- **Repertoire Statistics & Insights**: Refined modal dimensions and level card padding to prevent description text clipping under 1.5x scaling.
- **Export Dialog**: Enhanced minimum width to prevent truncation of export format descriptions and button rows.
- **Localization Parity**: 100% German and English key parity across all 1,166 translation keys.
- **Quality Assurance**: 704 automated test cases passing across database operations, UI flows, and transposition scanners.

## [0.9.13] - 2026-09-16
 
### Added & Improved
- **Repertoire Statistics & Insights**: Introduced a dedicated Statistics modal accessible directly from the Creator toolbar (right of the Resources button).
- **Opening Scope Detection**: Smart root branch detection (e.g. `Gegen 1.e4`, `1.d4 Repertoire`) that scopes coverage curves and expected win rates specifically within the course's focus, eliminating false alerts for out-of-scope openings.
- **3 Core Metric Badges**: Real-world Lichess expected win rate (Effectiveness), Stockfish path evaluation score (Soundness), and memory load categorization (Learnability).
- **1-Step Move Coverage Curve**: Dynamic step-by-step opponent coverage curve tracking book survival rate per move with colored visual indicators.
- **Clean Level Sizing Breakdown**: Non-cluttered text breakdown of unique positions across Level 1 (Core), Level 2 (Expanded), and Level 3 (Deep).
- **2-Move Transposition Scanner Speed & Quality Overhaul**: Fixed engine depth variable shadowing bug that caused runaway engine analysis on deep lines, tuned tolerance to 10 centipawns (`🟡 Solide (-X cp)`) accepting practical transposition moves alongside top engine moves, implemented lazy SAN computation, and added detailed real-time logging.
- **Transposition Scan System Responsiveness**: Prevented full system freezing during deep multi-move scans by dynamically reserving at least 1 CPU core for the OS and UI, and inserting GIL yields between evaluations, with engine analysis driven strictly by the configured search depth.
- **Batch Maintenance & Trainer Fluidity**: Throttled high-frequency progress signals (250ms) during Lichess imports to prevent flooding the Qt event loop, released SQLite write transactions before network rate-limit waits, and introduced cooperative GIL yielding and low background thread priority to ensure butter-smooth Trainer board animations.

## [0.9.12] - 2026-09-15
 
### Added & Improved
- **Enhanced 2-Move Transposition Detection**: Refined transposition search logic to permit valid sibling branch transpositions of equal ply depth and hardened internal SAN move generation.
- **Smart Promotion & Underpromotion Filtering**: Filtered out underpromotions (`=R`, `=B`, `=N`) and promotion sequences where the promoted piece is immediately captured on the next half-move from both global and local transposition scanners.
- **Course Import & Multi-Profile Synchronization**: Added robust PGN course import service with interactive dialog, native window close event filtering, and multi-profile course management.
- **Lichess Explorer & Priority Score Hardening**: Improved Lichess data synchronization, priority calculations, and error resilience during background data retrieval.
- **Installer & Build Automation**: Hardened installer build pipeline with safe directory deletion and automatic process termination for locked binaries.
 
## [0.9.11] - 2026-09-14

### Added & Improved
- **Interactive Transposition Move Preview**: Clicking a candidate transposition in either the local or global transposition table immediately highlights the source and target squares on the chessboard, allowing users to visually evaluate alternate paths before adding them.
- **Smart Move Highlight Auto-Clear**: Transposition move highlights automatically clear when navigating to different board positions, switching tabs away from Transpositions, or activating another move.
- **Active Course Auto-Selection in Settings**: The Unified Settings dialog now automatically detects and selects the currently open repertoire upon opening or switching courses, keeping course configuration perfectly synchronized with Creator view.
- **Real-Time Maintenance Coverage Feedback**: Maintenance dialog displays actual Lichess coverage percentages with an immediate checkmark completion indicator once background enrichment tasks finish.
- **German & English Localization Polish**: Added localized tooltips and status strings for transposition preview interactions and maintenance task states.
- **Test Suite Expansion**: Added comprehensive automated tests for course auto-selection and transposition highlight clearing behaviors.

## [0.9.10] - 2026-09-13

### Added & Improved
- **Automated Stockfish Engine Downloader**: Integrated an automated engine downloader that fetches and extracts the latest official Stockfish release on-demand, reducing public installer size and maintaining clean separation.
- **Engine Setup & Configuration Dialog**: Added a dedicated dialog for downloading, selecting, and validating chess engines, with automatic thread and hash size recommendations.
- **Repertoire Mistake & Blunder Auditing**: Built an engine-driven audit pipeline (`audit_repertoire_mistakes` and `RepertoireMistakeScanThread`) to identify inaccuracies and blunders (centipawn loss > 50 cp) across all active repertoire moves.
- **Dedicated Lichess API Token Interface**: Added a modern dialog for configuring and validating Lichess API tokens, complete with one-click token generation links and permission guidance.
- **Multi-Threaded Maintenance Architecture**: Redesigned maintenance routines into parallel worker pipelines (engine analysis, Lichess synchronization, orphan cleanup, priority calculation) with responsive GUI progress reporting.
- **Creator & Hole Finder Enhancements**: Streamlined hole finding queries, optimized transposition tracking across unvisited positions, and polished board widget alignments.

## [0.9.9] - 2026-09-10

### Added & Improved
- **Smooth Piece Slide Animations with OutSine Easing**: Replaced linear interpolation with high-fidelity OutSine easing curves for natural deceleration and fluid piece motion.
- **Dynamic Square-Root Distance Scaling**: Implemented adaptive move animation durations based on Euclidean distance ($\text{scale} = 0.70 + 0.30 \cdot \sqrt{d / 2.0}$), scaling seamlessly between short 1-square pawn taps and long queen or rook slides.
- **VSync Refresh Rate Quantization**: Synchronized animation step durations directly to integer monitor refresh cycles (60Hz, 120Hz, 144Hz, 240Hz) to prevent sub-frame jitter and micro-stuttering.
- **Garbage Collection Suspension & Zero-Allocation Paint**: Suspended Python cyclic GC during active piece slides and pre-cached brushes/piece keys to eliminate 4-frame freezes and stutter.
- **Square Chessboard Layout & Symmetric Centering**: Auto-fitted the board container into a clean, symmetrical square layout with pixel-perfect coordinate centering.
- **N+1 Bulk SQL Optimization in Maintenance**: Replaced per-gap database queries with bulk group-by statements during repertoire gap repair, reducing database roundtrips from $O(N)$ to $O(1)$.
- **Background Worker GIL Yielding**: Added strategic thread sleeping in stats and backup workers to prevent GIL contention and ensure butter-smooth GUI responsiveness.
- **Streaming PGN File Imports**: Replaced full-file memory buffering with chunked file-handle streaming, keeping memory usage flat during large database imports.
- **Batched Qt UI Repaints**: Added `setUpdatesEnabled` batching across candidate move trees and analysis tables in the Creator interface for instantaneous position navigation.

## [0.9.8] - 2026-09-08

### Added & Improved
- **Profile-Specific Trainer Settings Routing**: Trainer settings adjusted from the Creator mode or standalone settings dialog now automatically resolve and route to the most recently active user profile instead of only persisting to global configuration.
- **Active Profile Resolution**: Added intelligent profile resolution hierarchy inspecting active sessions, `last_profile`, `auto_login_profile`, and recent profile activity timestamps.
- **Dynamic Profile Headers**: Settings dialog titles and sidebar navigation headers now display the resolved user profile name (e.g. `🎯 TRAINER-EINSTELLUNGEN (Felix)` or translated `Freies Training`) instead of `(Default)`.
- **Automated Profile Routing Tests**: Added comprehensive test coverage verifying profile resolution fallbacks and persistence routing.

## [0.9.7] - 2026-09-05

### Added & Improved
- **Unified Settings Architecture**: Consolidated disparate settings dialogs into a single, modern modal with an expandable/collapsible 4-tier navigation sidebar (Global Settings, Help & FAQ, Trainer Settings, Creator Settings).
- **Lichess Fair Play Lockout**: Integrated live game detection with a non-intrusive notification system and overlay that temporarily disables the course creator during active rated Lichess games.
- **Contextual Navigation & Header Bars**: Modal automatically opens to the relevant section (Trainer vs. Creator) based on launch context, and smartly hides course selectors on batch maintenance.
- **Dynamic Repertoire Statistics**: Added asynchronous loading of Lichess priority score coverage counts (`Positionen mit Prio-Score`) and engine evaluation depth ranges in Repertoire Identity.
- **Level Structure Table Dynamic Sizing**: Ensured all level rows and headers are fully visible without vertical cutoff across DPI scaling factors.
- **Card Styling Polish**: Cleaned up white box background artifacts on inactive repertoire cards for a smooth, uniform grey overlay.
- **Full German Localization Parity**: Complete German translations across all settings tabs, navigation items, tooltips, and action buttons with English fallbacks.

## [0.9.6] - 2026-08-31

### Added & Improved
- **Modern Level Selector UI**: Replaced native platform combo box controls with a modern chevron SVG indicator, refined padding, and subtle focus/hover states across dialogs and cards.
- **Dynamic Level Target Elo Display**: Repertoire configuration cards in Settings now display the target rating (Ziel-Elo) for the currently selected level, updating dynamically upon selection change.
- **Dialog Styling Polish**: Standardized drop-down arrow appearance across all application dialogs (Free Training, Settings, Repo Configuration).

## [0.9.5] - 2026-08-26

### Added
- **High-FPS Animation Pipeline**: Implemented static board snapshot caching (`_board_snapshot`) during piece slides, reducing per-frame draw calls from ~120 to 2 for ultra-smooth 60–144Hz animations.
- **Hardware Refresh Rate Auto-Detection**: Board animation timer automatically queries monitor capabilities to run animations natively at high refresh rates (120Hz/144Hz/240Hz).
- **Animation Performance Telemetry**: Added frame timing calculations, debug HUD mode, and automatic low-FPS warning heuristic logging.

### Fixed & Improved
- **Creator Toolbar Alignment**: Fixed vertical centering and padding for the active repertoire glass pill button across high-DPI scaling factors.
- **Notation Reveal Synchronization**: Synchronized move notation revealing in training mode to prevent premature move spoilers before the piece slide animation finishes.
- **Installer Build Script Robustness**: Added safe recursive directory cleanup (`safe_rmtree`) with Windows read-only attribute handling.

### Tested & Quality
- **Animation & UI Test Suites**: Added new automated unit tests in `test_animation_fps.py` and `test_creator_toolbar_repo_btn.py` with 100% pass rate.

## [0.9.4] - 2026-08-22

### Fixed
- **Multilingual Comment Autosave**: Fixed an issue where comments edited in English or other non-German languages defaulted to German during autosave due to missing `target_lang` propagation.
- **Immediate Language Switch Persistence**: Resolved a bug where deleting a comment and immediately switching languages restored stale database state or raised false missing-translation warnings.
- **Comment State Synchronization**: Consolidated redundant `on_details_changed` handlers in Creator Window to synchronize multilingual in-memory structures with UI changes in real-time.

### Tested & Quality
- **Automated UI Coverage**: Added comprehensive test cases in `test_creator_ui.py` covering multilingual comment saving, language switching, and comment deletion.

## [0.9.3] - 2026-08-20

### Fixed
- **Settings Dialog Stability**: Added top-level `sip` import and resolved runtime `NameError` exceptions during background statistics loading.
- **Comment Stats & Elo Display**: Fixed missing import dependencies (`get_elo_display`, `get_repertoire_comment_stats`) in settings dialog.
- **Checksum Calculation**: Updated `compute_repertoire_checksum` SQL queries to align with Schema V2 tables (`positions`, `moves`, and `repertoire_moves`).
- **SQLAlchemy 2.0 Compatibility**: Resolved deprecation coercion warnings in `repair_service.py` using `subq.select()`.
- **Public Build Filtering**: Enforced example course filtering in public distributions via `filter_repertoires_by_build_type`.

### Tested & Quality
- **Test Suite Expansion**: Added 16 new unit and widget interaction tests across `update_dialog`, `repertoire_tabs`, `training_center`, `tree_navigation_service`, and `board_widget` with 100% pass rate (452 passing tests).

## [0.9.1] - 2026-08-10

### Added
- **PGN Import Comment Language Selection**: PGN import (file import & text paste) now prompts the user to select both Target Level and Comment Language (e.g. DE, EN, ES, FR, IT, RU, or Auto).
- **Source Comment Deletion (Move Mode)**: Added option in Comment Transfer dialog to delete source language comments after transferring to a new target language.
- **Dedicated Repertoire Tools Container**: Relocated "Kommentare übertragen" (Transfer Comments) from Repertoire Data to a dedicated container section inside Repertoire Tools.

### Fixed
- **Full Localization & Translation Parity**: Fixed untranslated UI elements across Comment Transfer and PGN import dialogs, progress bars, and status notifications in both German and English.

## [2.4.0] - 2026-04-15

### Fixed
- **Critical Session Handling**: Resolved `IllegalStateChangeError` during application teardown by ensuring SQLAlchemy sessions are closed only after active commits are finalized.
- **Data Integrity (Meta Utils)**: Fixed a bug in `meta_utils.py` where `None` values were being incorrectly serialized as the string `"None"`, causing logic errors in coverage calculations.
- **PGN Import Crash**: Fixed an `IndexError` in the PGN import service that occurred when parsing malformed files with empty NAG (Annotation) sets.
- **Dynamic Repair Logic**: Enhanced `repair_service.py` to trace repertoire levels through both parent and child moves, ensuring side-lines are correctly categorized during mass-repairs.
- **Engine Configuration**: Updated `EngineThread` to safely handle modern Stockfish thread options, resolving failures in the engine test suite.
- **Lichess API Stability**: Verified and documented the backoff controller and throttling algorithms in the Lichess service for 100% compliance with API terms.
- **Test Suite Stabilization**: Fixed race conditions in `test_creator_ui.py` by correctly mocking the new asynchronous `HoleFinderThread` architecture.

## [2.3.0] - 2026-04-14

### Added
- **Database Recovery System**: Automatic detection of malformed/corrupted SQLite databases with a built-in recovery and repair mechanism.
- **Enhanced Hole Finder**:
    - **Popularity Sorting**: Suggested moves are now sorted by frequency (Lichess data) by default.
    - **Transposition Awareness**: Better handling of transpositions for structural consistency.
    - **Smart Level Consistency**: Refined logic for tracking minimum reached levels to avoid false positives.
- **Automated Repertoire Integrity**: Integrated move-linking and integrity validation directly into the PGN import workflow.
- **Candidate Table Move Counter**: Added a numeric column to the Candidate Moves table in the Creator for better traceability.
- **Repertoire Color Management**: Added ability to select and update the user's color for each repertoire (Black/White), including board flipping logic.
- **Default Level Initialization**: New repertoires now automatically start with three default levels (Grundlagen, Tiefe Theorie, Nachschlagewerk).

### Fixed
- **Repertoire Index Error**: Resolved a `TypeError` in the `add_repertoire_level` method.
- **Transposition Search Data**: Fixed the transposition finder to return full move data (UCI/SAN) for direct repertoire integration.
- **Performance Audit**: Conducted a systematic audit and optimization of database and UI rendering segments.

## [2.2.0] - 2026-04-06

### Added
- **Onboarding Guided Tour**: Interactive step-by-step walkthrough for new users and profiles to ensure a smooth start.
- **Multilingual Notation**: Full support for English and German chess notation (`Nf3` vs `Sf3`) across the entire UI.
- **Lichess Elo Import Logic**: Enhanced Elo category mapping (Low/Mid/High) for more accurate move probability calculations.
- **Micro-Animations**: Added board piece "lifting" and shadow effects for a premium feel.

### Fixed
- **Trainer Move Filtering**: Resolved a critical issue where the variation filter incorrectly handled moves across variation entry points.
- **Executable Build Stability**: Fixed `build_executable.bat` to correctly package all repertoire subfolders and sound assets.
- **Repertoire Settings Stability**: Fixed multiple crashes (TypeError/RuntimeError) related to background maintenance threads.
- **Creator Engine UI**: Simplified and polished the analysis engine settings (depth, threads, Multi-PV) for better responsiveness.
- **Notation Selection Logic**: Improved contrast and layout for the new profile creation dialog.

## [2.1.0] - 2026-04-03

### Added
- **Directory-Based Repertoire Storage**: Repertoires are now stored in dedicated subfolders (`repertoires/{name}/`) instead of flat `.db` files. 
- **Automated Repertoire Assets**: New repertoires are automatically initialized with:
  - `Model Games.pgn` for high-level example games.
  - `Typical Motives.pgn` for strategic patterns.
  - `Tactics/` folder containing `Tactics.pgn` for opening-specific puzzles.
- **Migration System**: Integrated startup logic to automatically move legacy `.db` files into the new directory structure.
- **Improved SRS Feedback**: Statistics update timer in the Trainer now uses a more robust event loop handling to ensure the Big Donut chart reflects progress immediately after a move.

### Fixed
- Resolved a critical bug where the Trainer animation would reset to the board's starting position instead of the variation entry point.
- Stabilized the test suite by resolving race conditions in `test_stats_update.py` and `test_trainer_animation_reset_fix.py`.

## [2.0.0] - 2026-03-31

### Added
- **Complete Architecture Overhaul**: Transitioned to V2 with modular `core/services/` and `core/db/` layers.
- **Glassmorphism UI**: Premium, modern interface for Login and Creator windows.
- **Lichess API Token Interface**: Dedicated settings for managing API keys and verifying connections.
- **Course Introduction Window**: Beautiful splash screen for new learners.
- **Dynamic Rating System**: Implementation of "Opening Elo" to track mastery progress.

[2.1.0]: https://github.com/Takais-Chess/Opening-Fenix/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/Takais-Chess/Opening-Fenix/releases/tag/v2.0.0
