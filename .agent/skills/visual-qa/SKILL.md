---
name: visual-qa
description: >-
  Use this skill when the user asks for a full visual QA check, UI/screenshot
  audit, or to inspect Opening Fenix for visual glitches, clipping, layout
  overflow, HiDPI scaling issues, or weird-looking UI across display settings
  and languages.
---

# Visual QA & Multi-Display AI Inspection

This skill captures screenshots of every window, dialog, tab, and settings page in **Opening Fenix** across multiple emulated display settings and languages (`de` and `en`), combines them with programmatic layout/overflow checks, and evaluates the screenshots with AI vision to catch visual bugs.

## Default Test Matrix

* **Display Profiles** (from `opening_fenix/gui/scaling.py`):
  * `1080p_laptop` — FHD Laptop (`1920x1080 @ 125% DPI`, logical `1536x864`)
  * `2.8k_oled` — 2.8K 16:10 OLED Laptop (`2880x1800 @ 200% DPI`, logical `1440x900`)
  * `1080p` — FHD Desktop (`1920x1080 @ 100% DPI`)
  * `4k_150` — 4K UHD Scaled (`3840x2160 @ 150% DPI`, logical `2560x1440`)
* **Languages**: `de` (German) and `en` (English) across all selected profiles.

---

## Execution Workflow

### Step 1: Capture Screenshots & Programmatic Audit

Run the capture script from the workspace root (`Opening-Fenix`):

```powershell
py .agent/skills/visual-qa/scripts/capture_visual_qa.py --clean
```

Optional flags for faster targeted runs:
* `--profiles 1080p_laptop 2.8k_oled` — test specific display profiles (also supports `768p`, `1440p`, `4k_200`, `4k`).
* `--langs de` — test a single language.

All outputs are written to `Opening-Fenix/Output/visual_qa/`:
* `manifest.json` — index of all captured screenshots, viewport dimensions, uncovered dialogs, and programmatic `DisplayOverflowHarness` flags.
* `<profile>/<lang>/<view>.png` — PNG screenshots for each view.

### Step 2: Review `manifest.json`

Read `Opening-Fenix/Output/visual_qa/manifest.json` first:
1. Verify `failures` is empty and `total_screenshots > 0`.
2. Note any `uncovered_dialogs` (new dialog classes not yet registered in `multilingual_visual_test.py`).
3. Note any `programmatic_audit` `CRITICAL` or `WARNING` entries — prioritize inspecting those screenshots first.

### Step 3: AI Vision Inspection of Screenshots

Inspect the captured PNGs using `read_file`.

* **For full multi-profile runs** (many screenshots): Dispatch `research` subagents in parallel, assigning each subagent one display profile (or a batch of ~20–30 screenshots) so every screenshot is inspected without overflowing a single context window.
* **For targeted runs**: Inspect the PNGs directly with `read_file`.

Evaluate every screenshot against this **Visual Defect Checklist**:
1. **Text Clipping & Truncation**: Cut-off labels, truncated button text (`...` or clipped edges, especially in German `de`), clipped tab titles or group box headers.
2. **Overlap & Collision**: Overlapping widgets, text colliding with icons/checkboxes/borders, squashed tables or tree views.
3. **Unreachable or Cut-off Controls**: Action buttons (`OK`, `Save`/`Speichern`, `Cancel`/`Abbrechen`) pushed off the bottom/right edge or missing a scrollbar when content is tall.
4. **Scaling & HiDPI Glitches**: Disproportionately tiny or huge fonts, blurry/misaligned icons, non-square chessboard squares, awkward giant empty spaces (`4k_150`) or overly cramped panels (`1080p_laptop`, `2.8k_oled`).
5. **Theme & Contrast Issues**: Low-contrast text, OS dark-mode bleed (black tooltips/inputs on light backgrounds), missing borders or broken styling.
6. **Localization & Rendering**: Untranslated strings (English showing in `de` or vice versa), raw HTML tags, or broken rich-text formatting.

### Step 4: Present Findings

Summarize all findings in a structured report grouped by severity:
* **CRITICAL**: Unusable UI, unreachable buttons, severe clipping/overlap hiding content.
* **WARNING**: Minor clipping, awkward spacing, alignment/contrast quirks, HiDPI polish issues.
* **PASSED / CLEAN**: Note how many views/profiles passed cleanly.

For each issue, include:
* **View & Profile/Language** (e.g., `settings_general` on `1080p_laptop / de`)
* **Screenshot link** (`file:///...`)
* **Observed visual problem** and **likely GUI file** to fix.
