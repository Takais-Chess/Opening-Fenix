#!/usr/bin/env python3
"""
Multi-Display & Multilingual Visual QA Capture Runner for Opening Fenix.

Captures screenshots of every window, dialog, tab, and settings page across
selected display profiles and languages (de, en) using headless Qt, while also
running the programmatic DisplayOverflowHarness checks.

Outputs:
  Output/visual_qa/
    manifest.json
    <profile>/<lang>/<view>.png
"""

import os
import sys
import json
import time
import shutil
import argparse
import subprocess
from typing import Dict, List, Any, Optional

# Ensure UTF-8 output on Windows
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# Resolve workspace -> Opening-Fenix/ project root
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "..", "..", ".."))
PROJECT_ROOT = os.path.join(WORKSPACE_ROOT, "Opening-Fenix")
if not os.path.isdir(os.path.join(PROJECT_ROOT, "opening_fenix")):
    # Fallback if script is invoked from inside Opening-Fenix/
    PROJECT_ROOT = WORKSPACE_ROOT

OUTPUT_ROOT = os.path.join(PROJECT_ROOT, "Output", "visual_qa")

DEFAULT_PROFILES = ["1080p_laptop", "2.8k_oled", "1080p", "4k_150"]
DEFAULT_LANGS = ["de", "en"]


def _run_worker(profile: str, lang: str, output_root: str) -> int:
    """Runs screenshot capture for a single (profile, lang) in isolation."""
    sys.path.insert(0, PROJECT_ROOT)
    sys.path.insert(0, os.path.join(PROJECT_ROOT, "scripts"))

    # Use native Windows Qt platform with WA_DontShowOnScreen so system fonts render
    # accurately (Qt's 'offscreen' plugin lacks Windows font discovery and renders tofu boxes).
    os.environ.pop("QT_QPA_PLATFORM", None)
    os.environ["OPENING_FENIX_EMULATE_SCREEN"] = profile

    from PyQt6.QtWidgets import QApplication, QMainWindow, QWidget
    from PyQt6.QtCore import Qt

    from opening_fenix.gui.scaling import (
        set_emulation_profile,
        get_available_geometry,
        DISPLAY_PROFILES,
    )
    from opening_fenix.gui.styles import setup_light_palette, set_consistent_icon
    import multilingual_visual_test as mvt
    from display_overflow_harness import DisplayOverflowHarness

    if profile not in DISPLAY_PROFILES:
        print(f"[ERROR] Unknown display profile: {profile}", file=sys.stderr)
        return 2

    set_emulation_profile(profile)
    avail_w, avail_h = get_available_geometry()

    app = QApplication.instance()
    if not app:
        app = QApplication(sys.argv)
        setup_light_palette(app)
        set_consistent_icon(app)

    # Redirect multilingual_visual_test output to Output/visual_qa/<profile>/<lang>/
    profile_dir = os.path.join(output_root, profile)
    mvt.SCREENSHOTS_DIR = profile_dir

    def responsive_capture_widget(
        widget: QWidget,
        file_path: str,
        width: Optional[int] = None,
        height: Optional[int] = None,
        delay_ms: int = 150,
    ):
        """Captures widget at its natural/emulated-display size rather than hardcoded dimensions."""
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)

        if isinstance(widget, QMainWindow):
            # Main windows fill available screen geometry on the target display
            widget.resize(avail_w, avail_h)
        else:
            # Respect widget's own scaled size, clamping only if it exceeds viewport
            cur_w = widget.width() if widget.width() > 100 else widget.sizeHint().width()
            cur_h = widget.height() if widget.height() > 100 else widget.sizeHint().height()
            target_w = min(max(cur_w, widget.minimumWidth()), avail_w)
            target_h = min(max(cur_h, widget.minimumHeight()), avail_h)
            widget.resize(target_w, target_h)

        widget.show()
        app.processEvents()

        start = time.time()
        while (time.time() - start) * 1000 < delay_ms:
            app.processEvents()
            time.sleep(0.02)

        pixmap = widget.grab()
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        pixmap.save(file_path, "PNG")
        app.processEvents()
        return file_path

    mvt.capture_widget = responsive_capture_widget

    print(f"\n>>> Capturing [{profile}] ({DISPLAY_PROFILES[profile]['name']}) | lang={lang} | viewport={avail_w}x{avail_h}")
    items_manifest: List[Dict[str, Any]] = []
    results = mvt.capture_all_for_language(lang, items_manifest)

    worker_meta = {
        "profile": profile,
        "profile_name": DISPLAY_PROFILES[profile]["name"],
        "viewport": {"width": avail_w, "height": avail_h, "dpr": DISPLAY_PROFILES[profile]["dpr"]},
        "lang": lang,
        "screenshots": list(results.values()),
        "programmatic_audit": [],
    }

    meta_path = os.path.join(profile_dir, f"meta_{lang}.json")
    os.makedirs(profile_dir, exist_ok=True)
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(worker_meta, f, indent=2, ensure_ascii=False)

    return 0


def _run_audit_worker(profile: str, lang: str, output_root: str) -> int:
    """Runs DisplayOverflowHarness in a separate process to avoid Qt teardown conflicts."""
    sys.path.insert(0, PROJECT_ROOT)
    sys.path.insert(0, os.path.join(PROJECT_ROOT, "scripts"))

    # Use native Windows Qt platform with WA_DontShowOnScreen so font metrics match
    # actual rendering and avoid false-positive TEXT_TRUNCATION warnings from 'offscreen'.
    os.environ.pop("QT_QPA_PLATFORM", None)
    os.environ["OPENING_FENIX_EMULATE_SCREEN"] = profile

    from opening_fenix.gui.scaling import set_emulation_profile
    from display_overflow_harness import DisplayOverflowHarness

    set_emulation_profile(profile)
    harness = DisplayOverflowHarness(profiles=[profile], lang_code=lang)
    audit_results = harness.run_audit()

    profile_dir = os.path.join(output_root, profile)
    meta_path = os.path.join(profile_dir, f"meta_{lang}.json")
    if os.path.exists(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
    else:
        meta = {"profile": profile, "lang": lang, "screenshots": [], "programmatic_audit": []}

    meta["programmatic_audit"] = [
        {
            "component": r["key"],
            "title": r["title"],
            "severity": r["severity"],
            "issues": r["issues"],
        }
        for r in audit_results
        if r["severity"] in ("CRITICAL", "WARNING")
    ]
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)

    return 0


def run_orchestrator(profiles: List[str], langs: List[str], clean: bool, output_root: str) -> int:
    """Runs isolated worker subprocesses for each (profile, lang) and builds manifest.json."""
    if clean and os.path.exists(output_root):
        shutil.rmtree(output_root)
        print(f"[CLEANUP] Removed {output_root}")

    os.makedirs(output_root, exist_ok=True)

    # Check dialog coverage once upfront
    sys.path.insert(0, os.path.join(PROJECT_ROOT, "scripts"))
    import multilingual_visual_test as mvt
    uncovered = mvt.check_dialog_coverage()

    runs: List[Dict[str, Any]] = []
    failures: List[str] = []

    for profile in profiles:
        for lang in langs:
            cmd = [
                sys.executable,
                os.path.abspath(__file__),
                "--worker",
                "--profile", profile,
                "--lang", lang,
                "--output-dir", output_root,
            ]
            proc = subprocess.run(cmd, cwd=PROJECT_ROOT)
            if proc.returncode != 0:
                failures.append(f"{profile}/{lang} capture (exit {proc.returncode})")
                continue

            # Run programmatic overflow audit in its own isolated subprocess
            audit_cmd = [
                sys.executable,
                os.path.abspath(__file__),
                "--audit-worker",
                "--profile", profile,
                "--lang", lang,
                "--output-dir", output_root,
            ]
            audit_proc = subprocess.run(audit_cmd, cwd=PROJECT_ROOT)
            if audit_proc.returncode != 0:
                print(f"[WARN] Programmatic audit exited with {audit_proc.returncode} for {profile}/{lang}")

            meta_path = os.path.join(output_root, profile, f"meta_{lang}.json")
            if os.path.exists(meta_path):
                with open(meta_path, "r", encoding="utf-8") as f:
                    runs.append(json.load(f))

    total_screenshots = sum(len(r["screenshots"]) for r in runs)
    total_critical = sum(
        1 for r in runs for a in r["programmatic_audit"] if a["severity"] == "CRITICAL"
    )
    total_warnings = sum(
        1 for r in runs for a in r["programmatic_audit"] if a["severity"] == "WARNING"
    )

    manifest = {
        "output_root": output_root,
        "profiles": profiles,
        "languages": langs,
        "total_screenshots": total_screenshots,
        "uncovered_dialogs": [{"class": c, "file": f} for c, f in uncovered],
        "programmatic_summary": {
            "critical": total_critical,
            "warnings": total_warnings,
        },
        "failures": failures,
        "runs": runs,
    }

    manifest_path = os.path.join(output_root, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)

    print("\n================================================================")
    print("  VISUAL QA CAPTURE COMPLETE")
    print("================================================================")
    print(f"  Profiles:    {', '.join(profiles)}")
    print(f"  Languages:   {', '.join(langs)}")
    print(f"  Screenshots: {total_screenshots}")
    print(f"  Auto-Flags:  {total_critical} CRITICAL, {total_warnings} WARNING")
    print(f"  Manifest:    {manifest_path}")
    if failures:
        print(f"  Failures:    {', '.join(failures)}")
    print("================================================================")
    return 1 if failures else 0


def main():
    parser = argparse.ArgumentParser(description="Opening Fenix Multi-Display Visual QA Capture")
    parser.add_argument("--profiles", nargs="+", default=DEFAULT_PROFILES, help="Display profiles to capture")
    parser.add_argument("--langs", nargs="+", default=DEFAULT_LANGS, help="Languages to capture (de, en)")
    parser.add_argument("--clean", action="store_true", help="Clean Output/visual_qa before capture")
    parser.add_argument("--output-dir", default=OUTPUT_ROOT, help="Output directory")
    # Internal worker flags
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--audit-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--profile", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--lang", default=None, help=argparse.SUPPRESS)

    args = parser.parse_args()

    if args.worker:
        if not args.profile or not args.lang:
            print("--worker requires --profile and --lang", file=sys.stderr)
            sys.exit(2)
        sys.exit(_run_worker(args.profile, args.lang, args.output_dir))

    if args.audit_worker:
        if not args.profile or not args.lang:
            print("--audit-worker requires --profile and --lang", file=sys.stderr)
            sys.exit(2)
        sys.exit(_run_audit_worker(args.profile, args.lang, args.output_dir))

    sys.exit(run_orchestrator(args.profiles, args.langs, args.clean, args.output_dir))


if __name__ == "__main__":
    main()
