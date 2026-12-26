# 📋 Opening Fenix V2 - Feature Roadmap & Future Ideas

This document tracks planned features, community feature requests, and architectural roadmap items for Opening Fenix V2.

---

## 📌 Upcoming & Active Feature Requests

### ♟️ 24. Opponent Sidelines Inbox & Repertoire Recommendations *(Follow-up to Online Game Review)*
**Status:**
- **Done:** Multi-account **Lichess & Chess.com** game sync, global + per-repertoire start dates, 3-launch non-intrusive opt-in banner, disableable top-bar pill, configurable Leitner SRS impact, and in-place **My Deviations** quiz mode.
- **Planned (currently a placeholder tab in `GameReviewDialog`):**
  1. Aggregate opponent deviations by `(Repertoire, Position, Opponent Move)` with encounter count and personal **W/D/L** record.
  2. Cross-reference cached `LichessData` popularity and Hole Finder thresholds to recommend whether a sideline belongs in the repertoire (and at which level).
  3. Detect sidelines already covered in a **higher inactive repertoire level** so users can bump their active level instead of duplicating moves.
  4. Optional on-demand Stockfish check and **1-click handoff to Creator** (pre-staging the opponent's move) or quick-add directly into the repertoire.
*(Note: Extends feature #20)*

### 🔍 29. Overthink how to add moves based from the search mode
**Concept:**
Re-evaluate and streamline how users add moves based on the search feature of finding unanalyzed popular moves ("Such Modus"):
1. **Seamless Evaluation**: Avoid clunky roundtrips between tabs; allow users to inspect candidate move evaluations, engine lines, and database stats directly in context.
2. **1-Click Level Assignment**: Allow quick addition of candidate moves directly to targeted levels (`+ L1`, `+ L2`, `+ L3`) with intelligent level suggestions.
3. **Fast-Review Workflow**: Provide a rapid step-through queue (e.g., keyboard shortcuts, add & next, skip/ignore) to efficiently process dozens of repertoire holes.

### 📊 30. Low Sample Size Indicator for Deep Lines (< 100 Games)
**Concept:**
When navigating deep into opening theory, the active database (especially Lichess Master Elo) often contains very few games (e.g., 1 to 99 games), making raw percentage frequencies statistically volatile:
1. **Header Indicator**: Place a compact `GlassPill` status badge in the Candidate Moves header between the back button (`←`) and `Show Move Arrows`.
2. **Visual States**:
   - `< 10 Games` (Critical sample): `[ 🟡 1 Game in DB ]` or `[ ⚠️ 1 Game in DB ]` with an amber accent.
   - `10 – 99 Games` (Low sample): `[ 📊 42 Games in DB ]` with a subtle warm neutral tone.
   - `≥ 100 Games`: Automatically hidden so the interface remains clean when sample size is sufficient.
3. **Contextual Tooltip**: On hover, inform the user that statistics are based on a limited game count in the active database.

### 🧠 31. Human-Move Prediction Prior for Low-Sample Priority Scores (< 100 Games)
**Concept:**
Use a human-move prediction model (e.g., **Maia-2** via `onnxruntime` or **Maia-1** via Lc0) as a Bayesian prior when calculating priority scores for opponent turns in positions with sparse or missing Lichess data (< 100 games):
1. **Smooth Blending**: Instead of a hard cutoff at 100 games or falling back to an even split at 0 games, blend observed Lichess counts with model probabilities: `weight(m) = lichess_games(m) + N_prior * P_maia(m | pos, elo)` (e.g., `N_prior ≈ 50–100`).
2. **Creator / Course Baking vs. Local**: Evaluate whether to run only in Creator (baking `MovePriority` into exported courses) to avoid bloating the end-user installer, or ship a lightweight ONNX model with local SQLite caching.
3. **Elo Suitability**: Most impactful for `low` and `mid` Elos (`400`–`1800`) where Lichess data thins out early; less relevant for `masters`.

### ⌨️ 32. Customizable Keybindings & Input Shortcuts Settings Menu
**Concept:**
Add a dedicated **Keybindings / Shortcuts** page in the Unified Settings Dialog so users can customize keyboard and mouse-modifier shortcuts across Trainer and Creator:
1. **Board Drawing Modifiers**: Remap the modifier keys for drawing green, red, yellow, blue, and orange arrows/square highlights (backed by `get_drawing_keybindings()` in `board_widget.py` so the shortcut hints in the Appearance drawings preview update dynamically).
2. **Navigation & Training Shortcuts**: Customize keys for stepping through moves, flipping the board, showing solutions, starting/restarting lines, and toggling engine analysis.
3. **Conflict Detection & Reset**: Warn on duplicate bindings and provide a 1-click reset to Opening Fenix / ChessBase defaults.

### 🤖 33. Quota-Gated Automated QA Runner (`agy usage --json`) — *Built, pending review & scheduling*
**Concept:**
Use unused weekly Antigravity token balance automatically during quiet weeks without wasting quota during active feature-development weeks:
1. **Quota Check Script** *(Done)*: `scripts/quota_qa_runner.py` (0 tokens via `agy usage --json`) with `--dry-run`, per-window deduplication (`qa_reports/.runner_state.json`), and unit tests (`tests/test_quota_qa_runner.py`).
2. **Trigger Gate** *(Done)*: Only runs when weekly reset is `<= 24h` away, weekly quota remaining is `>= 50%`, and the matching 5h bucket is `>= 25%` (configurable via CLI flags).
3. **Prioritized QA Queue** *(Done)*: Report-only `agy -p "..."` jobs (`perf-qa`, `visual-qa`, `maintainability`, `test-gaps`) saving markdown reports to `qa_reports/` without editing source files or pushing to `main`.
4. **Next / Follow-up**: Review prompts & thresholds deeper, test a manual `--force` run, and register the Windows Task Scheduler job (`py scripts/quota_qa_runner.py --print-task-command`) when ready.

### 🚜 35. Clearer Elo Range Selection for Batch Maintenance
**Concept:**
Improve how Lichess Elo brackets are selected and previewed in **Task Center → Batch Maintenance** (`opening_fenix/gui/dialogs/task_center_dialog.py`), where each course currently falls back to its stored single `lichess_elo` metadata (or silently `high`) while the `Zusätzlich:` pills start empty and do not update the table preview:
1. **Explicit Mode Toggle**: Offer a clear 2-mode switch under *Lichess-Import*:
   - *Keep each course's Elo(s)* (+ optional extra Elo pills added on top), or
   - *Uniform Elo selection for all selected courses* (override with any combination of `Hobby`, `Verein`, `Lichess Meister`, `Meister DB`).
2. **Live Table Preview**: Update the **"Ziel-Elo (Lichess)"** column dynamically whenever Elo pills or modes change (e.g. `Lichess Meister + Verein`), so users always see 100% of what will be fetched before clicking Start.
3. **Optional Per-Row Quick Edit**: Allow clicking a repertoire's Elo cell to toggle its Elo brackets directly in a compact popover.

---

## 🚀 Future Enhancements Roadmap

### 4. Tactic & Endgame Trainer (Prebuilt Scenarios)
- Dedicated module independent of opening repertoires for solving puzzles and practice scenarios (e.g., *"Lucena Position"*, *"Mate in 3"*).
- Isolated FEN database with tags for tactics (Pins, Forks, Endgames).

### 18. Built-in Example Repertoire(s)
- Ship one or two high-quality example repertoires (e.g., *"The Italian Game - Core Lines"*) for new users to start training immediately.

### 20. Repertoire Game Analysis (Lichess API)
- Fetch recent games via Lichess API by username, filter by time control (Blitz/Rapid), and generate deviation reports.

---

## 📊 Completed Roadmap Items

| Item | Feature | Completion Date |
| :--- | :--- | :--- |
| **1** | **Multi-Language UI Translation (`QTranslator`)** | 2026-07-27 |
| **5** | **Glassmorphism UI & Visual Enhancements** | 2026-03-25 |
| **6** | **Performance Audit & AI Code Modularity** | 2026-04-14 |
| **8** | **Core Testing Suite & Stability (65%+ Coverage)** | 2026-03-29 |
| **9** | **User Documentation & Guides** | 2026-04-06 |
| **10** | **Lichess API Token Settings Interface** | 2026-04-02 |
| **12** | **Dynamic Rating System (Opening Elo)** | 2026-03-30 |
| **13** | **Priority-Based Level Reclassification** | 2026-04-01 |
| **15** | **Course Introduction & First-Time User Experience** | 2026-04-02 |
| **16** | **Custom Repertoire Cover Images** | 2026-07-18 |
| **17** | **Directory-Based Repertoire Storage (`repertoires/{name}/`)** | 2026-04-03 |
| **23** | **Online Version Checker & In-App Updater** | 2026-07-27 |
| **26** | **Multilingual Repertoire Comments** | 2026-07-27 |
| **28** | **Custom Storage Directory & Cloud Sync (Google Drive / Multi-PC)** | 2026-08-19 |
| **25** | **Lichess Game Blocking (Fair Play Lockout for Creator)** | 2026-09-03 |
| **27** | **High-Quality Chess-Aware Comment Translator & Glossary** | 2026-12-14 |
| **34** | **Cloud Sync Readability, User-Mistake Audit & Rich 3-Way Decision Dialog** | 2026-12-21 |

---
*Roadmap updated for Opening Fenix V2.*