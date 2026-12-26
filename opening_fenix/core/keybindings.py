"""Pure-Python registry for customizable board drawing modifiers and action shortcuts.

Must not import PyQt6.QtWidgets, opening_fenix.gui, or opening_fenix.creator.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Board Drawing Modifier Bindings (Right-Click + Modifier)
# ---------------------------------------------------------------------------

DRAWING_COLOR_SLOTS: Tuple[str, ...] = ("green", "red", "yellow", "blue", "orange")
VALID_DRAWING_MODIFIERS: Tuple[str, ...] = ("Ctrl", "Alt", "Shift")

DRAWING_KEYBINDING_PRESETS: Dict[str, Dict[str, List[str]]] = {
    "chessbase": {
        "green": [],
        "red": ["Alt"],
        "yellow": ["Ctrl"],
        "blue": ["Shift"],
        "orange": ["Ctrl", "Alt"],
    },
    "lichess": {
        "green": [],
        "red": ["Shift"],
        "yellow": ["Shift", "Alt"],
        "blue": ["Alt"],
        "orange": ["Ctrl", "Alt"],
    },
}

DEFAULT_DRAWING_KEYBINDINGS: Dict[str, List[str]] = {
    k: list(v) for k, v in DRAWING_KEYBINDING_PRESETS["chessbase"].items()
}

_MOD_ALIAS_MAP: Dict[str, str] = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "strg": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "umschalt": "Shift",
}

_KEY_ALIAS_MAP: Dict[str, str] = {
    "escape": "Esc",
    "esc": "Esc",
    "return": "Enter",
    "enter": "Enter",
    "space": "Space",
    "leertaste": "Space",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
    "backspace": "Backspace",
    "delete": "Delete",
    "del": "Delete",
    "tab": "Tab",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pgup": "PageUp",
    "pagedown": "PageDown",
    "pgdown": "PageDown",
    "comma": ",",
    "period": ".",
    "plus": "+",
    "minus": "-",
}


def normalize_modifier_list(mods: Optional[Iterable[str]]) -> List[str]:
    """Deduplicates and orders modifier names strictly as ['Ctrl', 'Alt', 'Shift']."""
    if not mods:
        return []
    found = set()
    for raw in mods:
        key = str(raw).strip().lower()
        canonical = _MOD_ALIAS_MAP.get(key)
        if canonical:
            found.add(canonical)
    return [m for m in VALID_DRAWING_MODIFIERS if m in found]


def get_drawing_keybindings(custom_bindings: Optional[dict] = None) -> Dict[str, List[str]]:
    """Returns active modifier keybindings for each drawing color slot."""
    result = {k: list(v) for k, v in DEFAULT_DRAWING_KEYBINDINGS.items()}
    if isinstance(custom_bindings, dict):
        for k, v in custom_bindings.items():
            if k in result and isinstance(v, (list, tuple)):
                result[k] = normalize_modifier_list(v)
    return result


def detect_drawing_preset(bindings: Optional[dict]) -> str:
    """Returns 'chessbase', 'lichess', or 'custom' for the given drawing modifier dict."""
    norm = get_drawing_keybindings(bindings)
    for preset_name in ("chessbase", "lichess"):
        preset = DRAWING_KEYBINDING_PRESETS[preset_name]
        if all(norm.get(slot) == normalize_modifier_list(preset.get(slot)) for slot in DRAWING_COLOR_SLOTS):
            return preset_name
    return "custom"


def resolve_drawing_color_for_modifiers(
    pressed_modifiers: Optional[Iterable[str]],
    custom_bindings: Optional[dict] = None,
) -> str:
    """Resolves a list of pressed modifiers to a drawing color slot name."""
    bindings = get_drawing_keybindings(custom_bindings)
    pressed = tuple(normalize_modifier_list(pressed_modifiers))

    for slot in DRAWING_COLOR_SLOTS:
        if tuple(bindings.get(slot, ())) == pressed:
            return slot

    # Preserve legacy ChessBase Shift+Alt alias for orange when orange uses Ctrl+Alt
    if pressed == ("Alt", "Shift") and tuple(bindings.get("orange", ())) == ("Ctrl", "Alt"):
        return "orange"

    for slot in DRAWING_COLOR_SLOTS:
        if not bindings.get(slot):
            return slot
    return "green"


def detect_drawing_binding_conflicts(
    bindings: Optional[dict],
) -> Dict[Tuple[str, ...], List[str]]:
    """Returns {modifier_tuple: [color_slots...]} for any modifier combo assigned to 2+ slots."""
    norm = get_drawing_keybindings(bindings)
    buckets: Dict[Tuple[str, ...], List[str]] = {}
    for slot in DRAWING_COLOR_SLOTS:
        combo = tuple(norm.get(slot, ()))
        buckets.setdefault(combo, []).append(slot)
    return {combo: slots for combo, slots in buckets.items() if len(slots) >= 2}


def format_drawing_shortcut(modifiers: Optional[Sequence[str]], lang: str = "de") -> str:
    """Formats a modifier list + Right-Click into a localized human-readable shortcut label."""
    is_de = str(lang or "de").lower().startswith("de")
    rmb = "Rechtsklick" if is_de else "Right-Click"
    mod_map = {
        "Ctrl": "Strg" if is_de else "Ctrl",
        "Alt": "Alt",
        "Shift": "Shift",
    }
    ordered = normalize_modifier_list(modifiers)
    parts = [mod_map.get(m, m) for m in ordered]
    parts.append(rmb)
    return " + ".join(parts)


# ---------------------------------------------------------------------------
# Keyboard Action Shortcuts
# ---------------------------------------------------------------------------

SHORTCUT_SPECS: List[Dict[str, str]] = [
    # Trainer
    {
        "action_id": "trainer.primary_action",
        "scope": "trainer",
        "default_key": "Space",
        "label_key": "keybindings.action_trainer_primary",
        "label_default": "Hauptaktion (Start / Weiter / Wiederholen)",
        "desc_key": "keybindings.action_trainer_primary_desc",
        "desc_default": "Löst den primären Trainings-Button aus.",
    },
    {
        "action_id": "trainer.mouse_slip_undo",
        "scope": "trainer",
        "default_key": "Ctrl+Z",
        "label_key": "keybindings.action_trainer_mouse_slip",
        "label_default": "Verklickt? (Rückgängig)",
        "desc_key": "keybindings.action_trainer_mouse_slip_desc",
        "desc_default": "Macht den letzten Fehler rückgängig, falls der Button sichtbar ist.",
    },
    {
        "action_id": "trainer.toggle_learn_mode",
        "scope": "trainer",
        "default_key": "L",
        "label_key": "keybindings.action_trainer_learn_mode",
        "label_default": "Lern-Modus umschalten",
        "desc_key": "keybindings.action_trainer_learn_mode_desc",
        "desc_default": "Schaltet den Modus zum Lernen neuer Züge ein/aus.",
    },
    {
        "action_id": "trainer.toggle_auto_continue",
        "scope": "trainer",
        "default_key": "A",
        "label_key": "keybindings.action_trainer_auto_continue",
        "label_default": "Auto-Weiter umschalten",
        "desc_key": "keybindings.action_trainer_auto_continue_desc",
        "desc_default": "Springt nach einem korrekten Zug automatisch weiter.",
    },
    {
        "action_id": "trainer.flip_board",
        "scope": "trainer",
        "default_key": "F",
        "label_key": "keybindings.action_trainer_flip_board",
        "label_default": "Brett drehen",
        "desc_key": "keybindings.action_trainer_flip_board_desc",
        "desc_default": "Wechselt die Ansicht zwischen Weiß und Schwarz.",
    },
    {
        "action_id": "trainer.open_lichess",
        "scope": "trainer",
        "default_key": "O",
        "label_key": "keybindings.action_trainer_open_lichess",
        "label_default": "In Lichess öffnen",
        "desc_key": "keybindings.action_trainer_open_lichess_desc",
        "desc_default": "Öffnet die aktuelle Stellung in der Lichess-Analyse.",
    },
    {
        "action_id": "trainer.open_creator",
        "scope": "trainer",
        "default_key": "C",
        "label_key": "keybindings.action_trainer_open_creator",
        "label_default": "Repertoire Creator öffnen",
        "desc_key": "keybindings.action_trainer_open_creator_desc",
        "desc_default": "Öffnet den Kurs-Editor zum Bearbeiten des Repertoires.",
    },
    # Creator
    {
        "action_id": "creator.prev_move",
        "scope": "creator",
        "default_key": "Left",
        "label_key": "keybindings.action_creator_prev_move",
        "label_default": "Einen Zug zurück",
        "desc_key": "keybindings.action_creator_prev_move_desc",
        "desc_default": "Navigiert in der Zugfolge einen Halbzug zurück.",
    },
    {
        "action_id": "creator.next_move",
        "scope": "creator",
        "default_key": "Right",
        "label_key": "keybindings.action_creator_next_move",
        "label_default": "Einen Zug vor",
        "desc_key": "keybindings.action_creator_next_move_desc",
        "desc_default": "Folgt dem ausgewählten oder ersten Kandidatenzug.",
    },
    {
        "action_id": "creator.prev_variation",
        "scope": "creator",
        "default_key": "Up",
        "label_key": "keybindings.action_creator_prev_variation",
        "label_default": "Vorherige Variante",
        "desc_key": "keybindings.action_creator_prev_variation_desc",
        "desc_default": "Wählt den vorherigen Zug in der Variantenliste.",
    },
    {
        "action_id": "creator.next_variation",
        "scope": "creator",
        "default_key": "Down",
        "label_key": "keybindings.action_creator_next_variation",
        "label_default": "Nächste Variante",
        "desc_key": "keybindings.action_creator_next_variation_desc",
        "desc_default": "Wählt den nächsten Zug in der Variantenliste.",
    },
    {
        "action_id": "creator.toggle_engine",
        "scope": "creator",
        "default_key": "E",
        "label_key": "keybindings.action_creator_toggle_engine",
        "label_default": "Stockfish-Analyse umschalten",
        "desc_key": "keybindings.action_creator_toggle_engine_desc",
        "desc_default": "Startet oder stoppt die lokale Schach-Engine.",
    },
    {
        "action_id": "creator.flip_board",
        "scope": "creator",
        "default_key": "F",
        "label_key": "keybindings.action_creator_flip_board",
        "label_default": "Brett drehen",
        "desc_key": "keybindings.action_creator_flip_board_desc",
        "desc_default": "Wechselt die Ansicht zwischen Weiß und Schwarz.",
    },
    {
        "action_id": "creator.variation_tree",
        "scope": "creator",
        "default_key": "T",
        "label_key": "keybindings.action_creator_variation_tree",
        "label_default": "Variantenbaum öffnen",
        "desc_key": "keybindings.action_creator_variation_tree_desc",
        "desc_default": "Öffnet die schnelle Varianten-Übersicht.",
    },
    {
        "action_id": "creator.open_lichess",
        "scope": "creator",
        "default_key": "O",
        "label_key": "keybindings.action_creator_open_lichess",
        "label_default": "In Lichess öffnen",
        "desc_key": "keybindings.action_creator_open_lichess_desc",
        "desc_default": "Öffnet die aktuelle Stellung in der Lichess-Analyse.",
    },
    {
        "action_id": "creator.clear_drawings",
        "scope": "creator",
        "default_key": "",
        "label_key": "keybindings.action_creator_clear_drawings",
        "label_default": "Brettzeichnungen löschen",
        "desc_key": "keybindings.action_creator_clear_drawings_desc",
        "desc_default": "Entfernt alle gezeichneten Pfeile und Markierungen.",
    },
    # Global
    {
        "action_id": "global.open_settings",
        "scope": "global",
        "default_key": "Ctrl+,",
        "label_key": "keybindings.action_global_open_settings",
        "label_default": "Einstellungen öffnen",
        "desc_key": "keybindings.action_global_open_settings_desc",
        "desc_default": "Öffnet das zentrale Einstellungsfenster.",
    },
]

SHORTCUT_SPEC_MAP: Dict[str, Dict[str, str]] = {s["action_id"]: s for s in SHORTCUT_SPECS}
DEFAULT_KEYBINDINGS: Dict[str, str] = {s["action_id"]: s["default_key"] for s in SHORTCUT_SPECS}


def normalize_key_sequence_str(seq: Optional[str]) -> str:
    """Canonicalizes a portable key sequence string (e.g. 'Strg+a' -> 'Ctrl+A').

    Returns '' for empty/None input.
    """
    if not seq or not isinstance(seq, str):
        return ""
    raw = seq.strip()
    if not raw:
        return ""

    # Preserve literal '+' as the key token when ending with '++' or equal to '+'
    if raw == "+":
        return "+"
    has_trailing_plus = raw.endswith("++")
    if has_trailing_plus:
        raw = raw[:-1]

    raw_parts = [p.strip() for p in raw.split("+") if p.strip()]
    if has_trailing_plus:
        raw_parts.append("+")
    if not raw_parts:
        return ""

    mods = []
    key_token = ""
    for i, part in enumerate(raw_parts):
        lower = part.lower()
        if lower in _MOD_ALIAS_MAP and (i < len(raw_parts) - 1):
            mods.append(_MOD_ALIAS_MAP[lower])
        elif lower in _MOD_ALIAS_MAP and len(raw_parts) == 1:
            # Bare modifier is not a valid shortcut
            return ""
        else:
            if lower in _KEY_ALIAS_MAP:
                key_token = _KEY_ALIAS_MAP[lower]
            elif len(part) == 1:
                key_token = part.upper()
            elif lower.startswith("f") and lower[1:].isdigit():
                key_token = f"F{lower[1:]}"
            else:
                key_token = part

    if not key_token:
        return ""

    ordered_mods = normalize_modifier_list(mods)
    return "+".join([*ordered_mods, key_token])


def get_keybindings(custom_bindings: Optional[dict] = None) -> Dict[str, str]:
    """Merges custom action keybindings onto DEFAULT_KEYBINDINGS.

    An explicit empty string '' keeps the action unbound.
    """
    result = dict(DEFAULT_KEYBINDINGS)
    if isinstance(custom_bindings, dict):
        for action_id, raw_val in custom_bindings.items():
            if action_id not in result:
                continue
            if raw_val is None:
                continue
            result[action_id] = normalize_key_sequence_str(str(raw_val))
    return result


def detect_keybinding_conflicts(bindings: Optional[dict]) -> Dict[str, List[str]]:
    """Returns {action_id: [conflicting_ids...]} for colliding non-empty bindings.

    Two actions conflict if they share the same normalized sequence AND either
    share the same scope or one of them has scope == 'global'.
    Trainer and Creator actions may safely share keys.
    """
    norm = get_keybindings(bindings)
    conflicts: Dict[str, List[str]] = {}

    specs = [s for s in SHORTCUT_SPECS if norm.get(s["action_id"])]
    for i, spec_a in enumerate(specs):
        id_a = spec_a["action_id"]
        seq_a = norm[id_a]
        scope_a = spec_a["scope"]
        for spec_b in specs[i + 1 :]:
            id_b = spec_b["action_id"]
            if norm[id_b] != seq_a:
                continue
            scope_b = spec_b["scope"]
            if scope_a == scope_b or scope_a == "global" or scope_b == "global":
                conflicts.setdefault(id_a, []).append(id_b)
                conflicts.setdefault(id_b, []).append(id_a)
    return conflicts


def format_key_sequence_display(seq: Optional[str], lang: str = "de") -> str:
    """Formats a portable sequence string for localized display in the UI."""
    norm = normalize_key_sequence_str(seq)
    if not norm:
        return ""
    is_de = str(lang or "de").lower().startswith("de")

    if norm == "+":
        return "+"
    has_trailing_plus = norm.endswith("++")
    parts = norm[:-1].split("+") + ["+"] if has_trailing_plus else norm.split("+")

    token_map = {
        "Ctrl": "Strg" if is_de else "Ctrl",
        "Alt": "Alt",
        "Shift": "Shift",
        "Space": "Leertaste" if is_de else "Space",
        "Left": "←",
        "Right": "→",
        "Up": "↑",
        "Down": "↓",
        "Enter": "Enter",
        "Esc": "Esc",
        "Backspace": "⌫",
        "Delete": "Entf" if is_de else "Del",
    }
    return " + ".join(token_map.get(p, p) for p in parts)
