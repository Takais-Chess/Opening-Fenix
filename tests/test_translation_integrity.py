"""Automated guardrails for EN/DE UI translations across the codebase."""

import ast
import json
import pathlib
import re


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
EN_PATH = REPO_ROOT / "assets" / "translations" / "en.json"
DE_PATH = REPO_ROOT / "assets" / "translations" / "de.json"
SRC_ROOT = REPO_ROOT / "opening_fenix"


def _flatten(mapping: dict, prefix: str = "") -> dict:
    out = {}
    for key, value in mapping.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(_flatten(value, full_key))
        else:
            out[full_key] = value
    return out


def test_translation_json_key_parity():
    en_flat = _flatten(json.loads(EN_PATH.read_text(encoding="utf-8")))
    de_flat = _flatten(json.loads(DE_PATH.read_text(encoding="utf-8")))

    missing_in_de = sorted(set(en_flat) - set(de_flat))
    missing_in_en = sorted(set(de_flat) - set(en_flat))
    assert not missing_in_de, f"Keys present in en.json but missing in de.json: {missing_in_de}"
    assert not missing_in_en, f"Keys present in de.json but missing in en.json: {missing_in_en}"


def test_all_tr_ui_literal_keys_exist_in_en_and_de():
    en_flat = _flatten(json.loads(EN_PATH.read_text(encoding="utf-8")))
    de_flat = _flatten(json.loads(DE_PATH.read_text(encoding="utf-8")))

    missing = []
    for py_path in sorted(SRC_ROOT.rglob("*.py")):
        src = py_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=str(py_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn_name = ""
            if isinstance(node.func, ast.Name):
                fn_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr
            is_tr_call = fn_name in ("tr_ui", "tr") or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "translator"
            )
            if not is_tr_call:
                continue
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                key = node.args[0].value
                if key not in en_flat or key not in de_flat:
                    missing.append(
                        f"{py_path.relative_to(REPO_ROOT)}:{node.lineno} {key} "
                        f"(in_en={key in en_flat}, in_de={key in de_flat})"
                    )

    assert not missing, "Missing translation keys referenced in code:\n" + "\n".join(missing)


def test_no_german_leaks_in_english_translations():
    en_flat = _flatten(json.loads(EN_PATH.read_text(encoding="utf-8")))
    de_pattern = re.compile(
        r"\b(Zug|Züge|Stellung|Stellungen|Fehler|Speichern|Abbrechen|Löschen|Öffnen|"
        r"Schließen|Einstellungen|Variante|Varianten|Kommentar|Überleitung|Lücke|Lücken|"
        r"Bitte|Keine|Kein|Alle|Wähle|Klicke|Aktiviere|Warteschlange|Fertig|Zurücksetzen|"
        r"Repertoire-Name|darf nicht)\b|[äöüßÄÖÜ]"
    )
    allowed_exact = {"Deutsch", "Deutsch (DE)"}
    leaks = []
    for key, val in sorted(en_flat.items()):
        if not isinstance(val, str) or val.strip() in allowed_exact:
            continue
        if de_pattern.search(val):
            leaks.append(f"{key}: {val!r}")

    assert not leaks, "German text found inside en.json:\n" + "\n".join(leaks)
