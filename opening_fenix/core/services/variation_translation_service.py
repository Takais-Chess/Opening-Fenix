"""
Chess-aware variation name translation service for Opening Fenix.

Pure core/ domain service (no PyQt6 / gui / creator imports).

4-tier translation pipeline:
1. Tier 1 ("move"): Pure SAN move labels like "4.Le7", "2... Dxd5", "6.... d5", "7.a5".
   Normalizes dot count and converts piece letters (EN <-> DE) via chess_translator.convert_san_move().
2. Tier 2 ("eco"): Position-linked ECO lookup in assets/openings.json.
   Only auto-applies when the source text semantically aligns with the FEN's ECO entry
   so custom user labels (e.g. "My Trap") are never overwritten by unrelated names.
   The position's ECO name is always returned in `eco_suggestion` for one-click use in the UI.
3. Tier 3 ("glossary"): Curated bidirectional chess opening & variation dictionary
   (assets/translations/opening_glossary.json) with exact phrases, proper nouns, and
   compound term replacements.
4. Tier 4 ("web"): Chess-aware Google Translate fallback via chess_translator.translate_chess_verbal_text().
"""

import collections
import json
import os
import re
from typing import Callable, Dict, List, Optional, Tuple

from opening_fenix.core.logger import logger
from opening_fenix.core.translation import tr_ui

# Matches pure move labels such as:
# "7.a5", "6.... d5", "4.Le7", "5.Qb6", "5.Bd7", "2... Dxd5", "2... Sf6", "12.O-O-O", "3.e4 e5"
_SINGLE_MOVE_TOKEN = (
    r"(?:[1-9][0-9]*\.{1,6}\s*)?"
    r"(?:O-O-O|O-O|[KQRBNSLTD][a-h]?[1-8]?x?[a-h][1-8](?:=[KQRBNSLTD])?|[a-h]x[a-h][1-8](?:=[KQRBNSLTD])?|[a-h][1-8](?:=[KQRBNSLTD])?)"
    r"[+#]?(?:[!?]{1,2})?"
)
_PURE_MOVE_RE = re.compile(rf"^\s*{_SINGLE_MOVE_TOKEN}(?:\s+{_SINGLE_MOVE_TOKEN})*\s*$")
_DOT_NORMALIZE_RE = re.compile(r"([1-9][0-9]*)\.{2,}\s*")
_SINGLE_DOT_MOVE_RE = re.compile(r"([1-9][0-9]*\.)\s+")
_MOVE_IN_TEXT_RE = re.compile(
    r"\b[1-9][0-9]*\.{1,6}\s*(?:O-O-O|O-O|[KQRBNSLTD][a-h]?[1-8]?x?[a-h][1-8](?:=[KQRBNSLTD])?|[a-h]x[a-h][1-8](?:=[KQRBNSLTD])?|[a-h][1-8](?:=[KQRBNSLTD])?)[+#]?(?:[!?]{1,2})?"
    r"|\bO-O-O[+#]?(?:[!?]{1,2})?"
    r"|\bO-O[+#]?(?:[!?]{1,2})?"
    r"|\b[KQRBNSLTD][a-h]?[1-8]?x?[a-h][1-8](?:=[KQRBNSLTD])?[+#]?(?:[!?]{1,2})?(?![A-Za-z0-9])"
)
_WORD_RE = re.compile(r"[A-Za-zÄÖÜäöüß']+")

_STOP_WORDS = {
    "the", "of", "and", "or", "in", "with", "to", "for", "a", "an",
    "der", "die", "das", "des", "dem", "den", "mit", "und", "oder", "im", "von", "zu",
    "defense", "defence", "verteidigung", "opening", "eröffnung", "variation", "variante",
    "game", "spiel", "partie", "system", "line", "attack", "angriff", "gambit",
}

_START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"

_GLOSSARY_CACHE: Dict[str, object] = {"key": None, "data": None}


def _get_glossary_path() -> str:
    try:
        from opening_fenix.core.utils import get_resource_path
        return get_resource_path(os.path.join("assets", "translations", "opening_glossary.json"))
    except Exception:
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        return os.path.join(base, "assets", "translations", "opening_glossary.json")


def load_opening_glossary() -> dict:
    """Loads and caches assets/translations/opening_glossary.json."""
    path = _get_glossary_path()
    mtime = os.path.getmtime(path) if os.path.exists(path) else None
    key = (path, mtime)
    if _GLOSSARY_CACHE["key"] == key and _GLOSSARY_CACHE["data"] is not None:
        return _GLOSSARY_CACHE["data"]  # type: ignore[return-value]

    raw: dict = {"proper_nouns": [], "directions": {}}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:
            logger.warning(f"Failed to load opening glossary '{path}': {e}")

    proper_nouns_lower = {str(p).strip().lower() for p in raw.get("proper_nouns", []) if str(p).strip()}
    directions_compiled: Dict[str, dict] = {}
    for d_key, cfg in raw.get("directions", {}).items():
        exact = {str(k).strip().lower(): str(v).strip() for k, v in cfg.get("exact_phrases", {}).items()}
        terms: List[Tuple[re.Pattern, str]] = []
        for item in cfg.get("term_replacements", []):
            if isinstance(item, list) and len(item) == 2:
                pat, rep = item
                try:
                    terms.append((re.compile(rf"(?<![A-Za-zÄÖÜäöüß]){pat}(?![A-Za-zÄÖÜäöüß])", re.IGNORECASE), str(rep)))
                except re.error as e:
                    logger.warning(f"Invalid opening glossary pattern '{pat}': {e}")
        directions_compiled[d_key.lower().strip()] = {
            "exact_phrases": exact,
            "term_replacements": terms,
        }

    data = {
        "proper_nouns_lower": proper_nouns_lower,
        "directions": directions_compiled,
    }
    _GLOSSARY_CACHE["key"] = key
    _GLOSSARY_CACHE["data"] = data
    return data


def _norm_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def is_pure_move_variation(text: str) -> bool:
    """Returns True if text consists purely of chess move notation (e.g. '4.Le7', '2... Dxd5', '7.a5')."""
    if not text or not text.strip():
        return False
    return bool(_PURE_MOVE_RE.match(text.strip()))


def translate_move_variation(text: str, tgt_lang: str) -> str:
    """Normalizes move-number dots and converts SAN piece letters to tgt_lang."""
    from opening_fenix.core.services.chess_translator import convert_san_move

    s = re.sub(r"\s+", " ", (text or "").strip())
    # Normalize "6.... d5" -> "6... d5"
    s = _DOT_NORMALIZE_RE.sub(r"\1... ", s)
    # Keep "4.Le7" compact if originally no extra spaces, just trim double spaces
    s = re.sub(r"\s{2,}", " ", s).strip()
    return convert_san_move(s, tgt_lang)


def _content_words(text: str) -> List[str]:
    words = []
    for w in _WORD_RE.findall((text or "").lower()):
        w_clean = w.strip("'")
        if len(w_clean) >= 3 and w_clean not in _STOP_WORDS:
            words.append(w_clean)
    return words


def _pick_slot_name(entry: dict, lang: str, slot: int) -> Optional[str]:
    is_de = (lang or "de").lower().startswith("de")
    if is_de:
        v1 = entry.get("v1_de") or entry.get("v1_en") or ""
        v2 = entry.get("v2_de") or entry.get("v2_en") or ""
        v3 = entry.get("v3_de") or entry.get("v3_en") or ""
    else:
        v1 = entry.get("v1_en") or ""
        v2 = entry.get("v2_en") or ""
        v3 = entry.get("v3_en") or ""

    if slot == 1:
        return v1.strip() or None
    if slot == 2:
        return (v2 or v3 or v1).strip() or None
    if slot == 3:
        return (v3 or v2 or v1).strip() or None
    return (v1 or v2 or v3).strip() or None


def _matches_eco_entry(text: str, entry: dict) -> bool:
    """
    Returns True if `text` semantically aligns with the ECO entry's DE/EN names.
    Prevents overwriting unrelated custom user labels like "My Trap" or "Sidelines".
    """
    norm_text = _norm_key(text)
    if not norm_text:
        return False

    candidates = [
        entry.get("name", ""),
        entry.get("v1_en", ""), entry.get("v2_en", ""), entry.get("v3_en", ""),
        entry.get("v1_de", ""), entry.get("v2_de", ""), entry.get("v3_de", ""),
    ]
    candidates = [c.strip() for c in candidates if c and c.strip()]
    for c in candidates:
        nc = _norm_key(c)
        if nc == norm_text:
            return True
        if len(norm_text) >= 4 and (norm_text in nc or nc in norm_text):
            return True

    # Also allow exact phrase canonical mapping (e.g. "Russisch" <-> "Petrov's Defense")
    glossary = load_opening_glossary()
    canon_forms = {norm_text}
    for d_cfg in glossary["directions"].values():
        mapped = d_cfg["exact_phrases"].get(norm_text)
        if mapped:
            canon_forms.add(_norm_key(mapped))

    for cf in canon_forms:
        for c in candidates:
            nc = _norm_key(c)
            if cf == nc or (len(cf) >= 4 and (cf in nc or nc in cf)):
                return True

    # Stem overlap on meaningful content words
    src_words = set()
    for cf in canon_forms:
        src_words.update(_content_words(cf))
    eco_words = set()
    for c in candidates:
        eco_words.update(_content_words(c))

    for sw in src_words:
        for ew in eco_words:
            plen = min(5, len(sw), len(ew))
            if plen >= 4 and (sw.startswith(ew[:plen]) or ew.startswith(sw[:plen])):
                return True

    return False


def _apply_glossary_terms(text: str, direction: str, tgt_lang: str) -> Tuple[str, bool]:
    """
    Applies exact phrase match or compound term replacements + SAN move masking.
    Returns (translated_text, fully_resolved_by_glossary).
    """
    from opening_fenix.core.services.chess_translator import convert_san_move

    glossary = load_opening_glossary()
    d_cfg = glossary["directions"].get(direction)
    if not d_cfg:
        return text, False

    norm = _norm_key(text)
    if norm in d_cfg["exact_phrases"]:
        return d_cfg["exact_phrases"][norm], True

    # Mask any embedded SAN moves so term replacements don't interfere
    placeholders: Dict[str, str] = {}
    counter = 0

    def _mask(match: re.Match) -> str:
        nonlocal counter
        token = match.group(0)
        key = f"__MV{counter}__"
        counter += 1
        placeholders[key] = convert_san_move(token, tgt_lang)
        return key

    masked = _MOVE_IN_TEXT_RE.sub(_mask, text.strip())

    out = masked
    any_replaced = False
    for rx, rep in d_cfg["term_replacements"]:
        new_out, n = rx.subn(rep, out)
        if n > 0:
            out = new_out
            any_replaced = True

    # Determine if all remaining non-placeholder words are known (proper nouns, replaced terms, or short words)
    known_targets = set()
    for _, rep in d_cfg["term_replacements"]:
        for w in _WORD_RE.findall(rep.lower()):
            known_targets.add(w.strip("'"))
    for pn in glossary["proper_nouns_lower"]:
        for w in _WORD_RE.findall(pn):
            known_targets.add(w.strip("'"))
    # Also allow already-target-language exact phrase words
    rev_dir = "en_to_de" if direction == "de_to_en" else "de_to_en"
    rev_cfg = glossary["directions"].get(rev_dir)
    if rev_cfg:
        for k in rev_cfg["exact_phrases"].keys():
            for w in _WORD_RE.findall(k):
                known_targets.add(w.strip("'"))

    stripped_ph = re.sub(r"__MV\d+__", " ", out)
    rem_words = [w.strip("'") for w in _WORD_RE.findall(stripped_ph.lower()) if len(w.strip("'")) >= 3]
    all_known = bool(rem_words) and all(w in known_targets for w in rem_words)

    for key, val in placeholders.items():
        out = out.replace(key, val)
    out = re.sub(r"\s{2,}", " ", out).strip()

    if any_replaced and all_known:
        return out, True
    if not any_replaced and all_known:
        # Everything in the text is already a proper noun or target-language term
        return out, True
    return out, False


def _is_already_target_language(text: str, src_lang: str, tgt_lang: str) -> Optional[str]:
    """
    Mixed-language guard: if `text` is already an exact known phrase in `tgt_lang`
    (and NOT in `src_lang`), return its normalized target form so we don't mangle it.
    """
    glossary = load_opening_glossary()
    norm = _norm_key(text)
    if not norm:
        return None

    fwd_key = f"{src_lang}_to_{tgt_lang}"
    rev_key = f"{tgt_lang}_to_{src_lang}"
    fwd_cfg = glossary["directions"].get(fwd_key, {})
    rev_cfg = glossary["directions"].get(rev_key, {})

    in_src = norm in fwd_cfg.get("exact_phrases", {})
    in_tgt = norm in rev_cfg.get("exact_phrases", {})
    if in_tgt and not in_src:
        # Keep the canonical capitalization from the reverse direction if available
        return text.strip()
    if norm in glossary["proper_nouns_lower"]:
        return text.strip()
    return None


def translate_variation_name(
    text: str,
    src_lang: str = "de",
    tgt_lang: str = "en",
    fen: Optional[str] = None,
    slot: int = 1,
    allow_web: bool = True,
) -> dict:
    """
    Translates a single variation name using the 4-tier chess-aware pipeline.

    Returns:
        {
            "translated": str,
            "source_kind": "move" | "eco" | "glossary" | "web" | "unchanged",
            "eco_suggestion": Optional[str],
        }
    """
    raw = (text or "").strip()
    src = (src_lang or "de").lower().strip()
    tgt = (tgt_lang or "en").lower().strip()

    if not raw:
        return {"translated": "", "source_kind": "unchanged", "eco_suggestion": None}

    # Always fetch ECO suggestion for the position if FEN is provided
    eco_entry = None
    eco_suggestion: Optional[str] = None
    if fen:
        from opening_fenix.core.services.opening_name_service import load_openings_database, lookup_fen
        db = load_openings_database()
        eco_entry = lookup_fen(db, fen)
        if eco_entry:
            eco_suggestion = _pick_slot_name(eco_entry, tgt, slot)

    if src == tgt:
        return {"translated": raw, "source_kind": "unchanged", "eco_suggestion": eco_suggestion}

    # Tier 1: Pure Move / SAN conversion
    if is_pure_move_variation(raw):
        conv = translate_move_variation(raw, tgt)
        return {"translated": conv, "source_kind": "move", "eco_suggestion": eco_suggestion}

    direction = f"{src}_to_{tgt}"

    # Check exact glossary match first when it gives a cleaner canonical name than generic words
    glossary = load_opening_glossary()
    d_cfg = glossary["directions"].get(direction)
    norm_raw = _norm_key(raw)
    if d_cfg and norm_raw in d_cfg["exact_phrases"]:
        return {
            "translated": d_cfg["exact_phrases"][norm_raw],
            "source_kind": "glossary",
            "eco_suggestion": eco_suggestion,
        }

    # Mixed-language guard: already in target language or pure proper noun
    already_tgt = _is_already_target_language(raw, src, tgt)
    if already_tgt is not None:
        return {
            "translated": already_tgt,
            "source_kind": "glossary",
            "eco_suggestion": eco_suggestion,
        }

    # Tier 2: Position-linked ECO lookup (only if semantically aligned)
    if eco_entry and eco_suggestion and _matches_eco_entry(raw, eco_entry):
        return {
            "translated": eco_suggestion,
            "source_kind": "eco",
            "eco_suggestion": eco_suggestion,
        }

    # Tier 3: Compound glossary term replacements + SAN masking
    if d_cfg:
        gloss_out, fully_resolved = _apply_glossary_terms(raw, direction, tgt)
        if fully_resolved:
            return {
                "translated": gloss_out,
                "source_kind": "glossary",
                "eco_suggestion": eco_suggestion,
            }
    else:
        gloss_out = raw

    # Tier 4: Chess-aware web translator fallback
    if allow_web:
        try:
            from opening_fenix.core.services.chess_translator import translate_chess_verbal_text
            web_out = translate_chess_verbal_text(raw, src_lang=src, tgt_lang=tgt, convert_san=True)
            if web_out and web_out.strip():
                return {
                    "translated": web_out.strip(),
                    "source_kind": "web",
                    "eco_suggestion": eco_suggestion,
                }
        except Exception as e:
            logger.warning(f"Variation web translation failed for '{raw}': {e}")

    # Offline / disabled fallback
    if gloss_out and gloss_out != raw:
        return {"translated": gloss_out, "source_kind": "glossary", "eco_suggestion": eco_suggestion}
    return {"translated": raw, "source_kind": "unchanged", "eco_suggestion": eco_suggestion}


def _compute_move_paths(session, target_pos_ids: set, lang: str = "en") -> Dict[int, str]:
    """
    Computes concise BFS move paths from the starting position to each position in `target_pos_ids`.
    Returns a dict mapping position_id -> e.g. "1.e4 e6 2.d4 d5".
    """
    from opening_fenix.core.db.models import Move, Position
    from opening_fenix.core.utils import localize_san

    if not target_pos_ids:
        return {}

    start_pos = session.query(Position).filter_by(fen=_START_FEN).first()
    if not start_pos:
        return {}

    adj: Dict[int, List[Tuple[int, str]]] = collections.defaultdict(list)
    for from_id, to_id, san in session.query(Move.from_position_id, Move.to_position_id, Move.san).all():
        if from_id is not None and to_id is not None and san:
            adj[from_id].append((to_id, san))

    paths: Dict[int, str] = {}
    parent: Dict[int, Tuple[int, str]] = {}
    visited = {start_pos.id}
    queue = collections.deque([start_pos.id])
    remaining = set(target_pos_ids)

    while queue and remaining:
        curr = queue.popleft()
        if curr in remaining:
            # Reconstruct SAN sequence
            sans = []
            node = curr
            while node in parent:
                prev, san = parent[node]
                sans.append(san)
                node = prev
            sans.reverse()
            paths[curr] = _format_move_path(sans, lang=lang, localize_fn=localize_san)
            remaining.remove(curr)
            if not remaining:
                break
        for nxt, san in adj.get(curr, ()):
            if nxt not in visited:
                visited.add(nxt)
                parent[nxt] = (curr, san)
                queue.append(nxt)

    return paths


def _format_move_path(sans: List[str], lang: str = "en", localize_fn=None) -> str:
    if not sans:
        return "Start"
    tokens = []
    for idx, san in enumerate(sans):
        loc = localize_fn(san, lang) if localize_fn else san
        if idx % 2 == 0:
            tokens.append(f"{idx // 2 + 1}.{loc}")
        else:
            tokens.append(loc)
    # Truncate gracefully if very deep
    if len(tokens) > 10:
        return " ".join(tokens[:4]) + " … " + " ".join(tokens[-4:])
    return " ".join(tokens)


def detect_repertoire_variation_languages(repo_name: str) -> Dict[str, int]:
    """
    Counts how many non-empty variation slots (V1/V2/V3) exist per language code
    in the given repertoire database (read-only).
    """
    from sqlalchemy import or_
    from opening_fenix.core.db.database import DatabaseManager
    from opening_fenix.core.db.meta_utils import get_meta
    from opening_fenix.core.db.models import Position
    from opening_fenix.core.utils import get_multilingual_variation_dict, get_repertoire_db_path

    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return {}

    counts: Dict[str, int] = collections.Counter()
    db = DatabaseManager(db_path)
    session = db.get_session()
    try:
        raw_default = (get_meta(session, "comment_language", "de") or "de").lower().strip()
        repo_default_lang = "de" if raw_default in ("auto", "all", "") else raw_default

        positions = session.query(Position.variation_1, Position.variation_2, Position.variation_3).filter(
            or_(
                (Position.variation_1.isnot(None)) & (Position.variation_1 != ""),
                (Position.variation_2.isnot(None)) & (Position.variation_2 != ""),
                (Position.variation_3.isnot(None)) & (Position.variation_3 != ""),
            )
        ).all()
        for v1, v2, v3 in positions:
            for raw_val in (v1, v2, v3):
                if not raw_val or not str(raw_val).strip():
                    continue
                vdict = get_multilingual_variation_dict(raw_val, default_lang=repo_default_lang)
                for k, v in vdict.items():
                    if v and str(v).strip():
                        counts[k.lower().strip()] += 1
        return dict(counts)
    except Exception as e:
        logger.warning(f"Failed to detect variation languages for '{repo_name}': {e}")
        return {}
    finally:
        session.close()
        db.close()


def preview_repertoire_variation_translations(
    repo_name: str,
    src_lang: str,
    tgt_lang: str,
    overwrite: bool = False,
    allow_web: bool = True,
    progress_callback: Optional[Callable[[int, int], None]] = None,
) -> Tuple[bool, str, List[dict]]:
    """
    Scans a repertoire DB (read-only) and computes proposed variation name translations
    for all non-empty variation_1/2/3 entries.

    Returns:
        (success, error_message, rows)
    """
    from sqlalchemy import or_
    from opening_fenix.core.db.database import DatabaseManager
    from opening_fenix.core.db.meta_utils import get_meta
    from opening_fenix.core.db.models import Position
    from opening_fenix.core.utils import get_multilingual_variation_dict, get_repertoire_db_path

    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return False, tr_ui("repo_settings.msg_db_not_found", "Repertoire-Datenbank nicht gefunden."), []

    src_key = (src_lang or "de").lower().strip()
    tgt_key = (tgt_lang or "en").lower().strip()
    if src_key == tgt_key:
        return False, tr_ui("repo_settings.msg_same_lang", "Quell- und Zielsprache müssen unterschiedlich sein."), []

    db = DatabaseManager(db_path)
    session = db.get_session()
    try:
        raw_default = (get_meta(session, "comment_language", "de") or "de").lower().strip()
        repo_default_lang = "de" if raw_default in ("auto", "all", "") else raw_default

        positions = session.query(Position).filter(
            or_(
                (Position.variation_1.isnot(None)) & (Position.variation_1 != ""),
                (Position.variation_2.isnot(None)) & (Position.variation_2 != ""),
                (Position.variation_3.isnot(None)) & (Position.variation_3 != ""),
            )
        ).order_by(Position.id.asc()).all()

        # Collect work items
        work_items: List[Tuple[Position, int, str, str]] = []
        for pos in positions:
            for slot in (1, 2, 3):
                raw_val = getattr(pos, f"variation_{slot}")
                if not raw_val or not str(raw_val).strip():
                    continue
                vdict = get_multilingual_variation_dict(raw_val, default_lang=repo_default_lang)
                src_text = (vdict.get(src_key) or "").strip()
                if not src_text:
                    continue
                existing_tgt = (vdict.get(tgt_key) or "").strip()
                work_items.append((pos, slot, src_text, existing_tgt))

        target_ids = {p.id for p, _, _, _ in work_items}
        move_paths = _compute_move_paths(session, target_ids, lang=src_key)

        rows: List[dict] = []
        total = len(work_items)
        for i, (pos, slot, src_text, existing_tgt) in enumerate(work_items):
            if progress_callback:
                progress_callback(i + 1, total)

            res = translate_variation_name(
                src_text,
                src_lang=src_key,
                tgt_lang=tgt_key,
                fen=pos.fen,
                slot=slot,
                allow_web=allow_web,
            )
            should_apply = bool(overwrite or not existing_tgt)
            rows.append({
                "position_id": pos.id,
                "fen": pos.fen,
                "move_path": move_paths.get(pos.id, ""),
                "slot": slot,
                "src_text": src_text,
                "existing_target": existing_tgt,
                "proposed_target": res["translated"],
                "source_kind": res["source_kind"],
                "eco_suggestion": res.get("eco_suggestion"),
                "should_apply": should_apply,
            })

        rows.sort(key=lambda r: (r["position_id"], r["slot"]))
        return True, "", rows
    except Exception as e:
        logger.error(f"Failed to preview variation translations for '{repo_name}': {e}")
        return False, str(e), []
    finally:
        session.close()
        db.close()


def apply_repertoire_variation_translations(
    repo_name: str,
    tgt_lang: str,
    updates: List[dict],
) -> Tuple[bool, str, int]:
    """
    Applies approved variation name translations to a repertoire DB and rebuilds cached names.

    Each entry in `updates` must have:
        {"position_id": int, "slot": int, "new_text": str}
    """
    from opening_fenix.core.db.database import DatabaseManager, commit_with_retry
    from opening_fenix.core.db.meta_utils import get_meta, rebuild_cached_names_fast
    from opening_fenix.core.db.models import Position
    from opening_fenix.core.utils import (
        format_multilingual_variation,
        get_multilingual_variation_dict,
        get_repertoire_db_path,
    )

    if not updates:
        return True, tr_ui("var_translate.msg_apply_none", "Keine Änderungen übernommen."), 0

    db_path = get_repertoire_db_path(repo_name)
    if not os.path.exists(db_path):
        return False, tr_ui("repo_settings.msg_db_not_found", "Repertoire-Datenbank nicht gefunden."), 0

    tgt_key = (tgt_lang or "en").lower().strip()
    db = DatabaseManager(db_path)
    session = db.get_session()
    try:
        raw_default = (get_meta(session, "comment_language", "de") or "de").lower().strip()
        repo_default_lang = "de" if raw_default in ("auto", "all", "") else raw_default

        pos_ids = {int(u["position_id"]) for u in updates if u.get("position_id") is not None}
        pos_map = {
            p.id: p
            for p in session.query(Position).filter(Position.id.in_(pos_ids)).all()
        }

        count = 0
        for upd in updates:
            pid = int(upd["position_id"])
            slot = int(upd["slot"])
            new_text = str(upd.get("new_text", "")).strip()
            if slot not in (1, 2, 3) or not new_text:
                continue
            pos = pos_map.get(pid)
            if not pos:
                continue
            attr = f"variation_{slot}"
            raw_val = getattr(pos, attr) or ""
            vdict = get_multilingual_variation_dict(raw_val, default_lang=repo_default_lang)
            if vdict.get(tgt_key) == new_text:
                continue
            vdict[tgt_key] = new_text
            setattr(pos, attr, format_multilingual_variation(vdict))
            count += 1

        if count > 0:
            session.flush()
            rebuild_cached_names_fast(session)
            commit_with_retry(session)

        msg = tr_ui(
            "var_translate.msg_apply_success",
            "{count} Variantennamen nach '{lang}' gespeichert.",
            count=count,
            lang=tgt_key.upper(),
        )
        return True, msg, count
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to apply variation translations for '{repo_name}': {e}")
        return False, tr_ui("var_translate.msg_apply_error", "Fehler beim Speichern: {error}", error=str(e)), 0
    finally:
        session.close()
        db.close()
