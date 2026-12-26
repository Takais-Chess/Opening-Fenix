import difflib
import json
import re
import functools
import chess
from typing import Any, Optional, List

_RE_NAT_DIGITS = re.compile(r'(\d+)')
_RE_LEADING_MOVENUM = re.compile(r'^\d+\.')
_RE_PGN_TAGGED_COMMENT = re.compile(r'\[:?([a-zA-Z]{2})\]\s*([^\[]+)')
_RE_CSL_TAG = re.compile(r'\[%(?:csl|CSL)\s+([^\]]+)\]')
_RE_CAL_TAG = re.compile(r'\[%(?:cal|CAL)\s+([^\]]+)\]')
_RE_CB_TAG_ALL = re.compile(r'\[%[^\]]+\]')
_RE_HORIZ_WS = re.compile(r'[ \t]+')
_RE_MULTI_NL = re.compile(r'\n{3,}')
_RE_PIPES_ONLY_LINE = re.compile(r'^\s*\|(?:\s*\|)*\s*$')
_RE_LEAD_CB_TAGS = re.compile(r'^((?:\[%\w+\s+[^\]]+\]\s*)+)')
_RE_TRAIL_CB_TAGS = re.compile(r'((?:\s*\[%\w+\s+[^\]]+\])+)$')
_RE_PARA_SPLIT = re.compile(r"(\n\s*\n+)")
_RE_BLANK_PARA = re.compile(r"^\n\s*\n+$")
_RE_CLEAN_PUNCT_NL = re.compile(r"\s*\n\s*([,.;:!?])")
_RE_CLEAN_PAREN_OPEN_NL = re.compile(r"\(\s*\n\s*")
_RE_CLEAN_PAREN_CLOSE_NL = re.compile(r"\s*\n\s*\)")
_RE_CLEAN_PARA_SPLIT = re.compile(r"\n\s*\n+")
_RE_MOVE_TOKEN = re.compile(r"^(\d+\.+)?\s*([KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?[\+#]?|[O-O0-]+)$", re.IGNORECASE)
_RE_LIST_ITEM = re.compile(r"^([-*•]|\d+[\.)])\s+")
_RE_JOIN_PUNCT = re.compile(r"\s+([,.;:!?])")
_RE_JOIN_PAREN_OPEN = re.compile(r"\(\s+")
_RE_JOIN_PAREN_CLOSE = re.compile(r"\s+\)")
_RE_MULTI_SPACE = re.compile(r" +")

ELO_DISPLAY_MAP = {
    "low": "Hobby Spieler",
    "mid": "Vereins Spieler",
    "high": "Lichess Meister Elo",
    "masters": "Meister Datenbank"
}

ELO_SHORT_DISPLAY_MAP = {
    "low": "Hobby",
    "mid": "Verein",
    "high": "Lichess Meister",
    "masters": "Meister DB"
}

VALID_ELO_KEYS = tuple(ELO_DISPLAY_MAP.keys())

ELO_INTERNAL_MAP = {v: k for k, v in ELO_DISPLAY_MAP.items()}


def parse_elo_list(raw) -> List[str]:
    """Parses a comma-separated string or iterable of Elo keys into a deduplicated canonical-order list."""
    if not raw:
        return []
    if isinstance(raw, str):
        items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    else:
        items = [str(part).strip().lower() for part in raw if str(part).strip()]
    seen = set()
    valid = []
    for k in VALID_ELO_KEYS:
        if k in items and k not in seen:
            seen.add(k)
            valid.append(k)
    return valid


def serialize_elo_list(elos) -> str:
    """Serializes an iterable of Elo keys into a canonical comma-separated string."""
    return ",".join(parse_elo_list(elos))

# --- CASTLING NORMALIZATION CONSTANTS & HELPERS ---
CASTLING_SANS = {'O-O', 'O-O-O', '0-0', '0-0-0'}

CASTLE_FRC_TO_STD = {
    'e1h1': 'e1g1',
    'e1a1': 'e1c1',
    'e8h8': 'e8g8',
    'e8a8': 'e8c8',
}

CASTLE_STD_TO_FRC = {
    'e1g1': 'e1h1',
    'e1c1': 'e1a1',
    'e8g8': 'e8h8',
    'e8c8': 'e8a8',
}

CASTLING_ALT = {
    'e1g1': 'e1h1', 'e1h1': 'e1g1',
    'e1c1': 'e1a1', 'e1a1': 'e1c1',
    'e8g8': 'e8h8', 'e8h8': 'e8g8',
    'e8c8': 'e8a8', 'e8a8': 'e8c8',
}

def natural_sort_key(s: Any) -> list:
    """
    Key function for natural (alphanumeric) sorting.
    Splits string into numeric and non-numeric chunks so that e.g.:
    '1) Archangel' < '2) Archangel' < '11) Archangel'.
    Guaranteed type-safe by tagging chunks with (0, int) and (1, str).
    """
    if s is None:
        return []
    return [
        (0, int(text)) if text.isdigit() else (1, text.lower())
        for text in _RE_NAT_DIGITS.split(str(s))
        if text
    ]

def normalize_castling_uci(uci: str, san: str = None) -> str:
    """
    If a move is a castling move and in Chess960 format (e.g. e1h1),
    converts it to standard chess UCI format (e.g. e1g1).
    """
    if not uci:
        return uci
    uci_clean = uci.strip().lower()
    if san and san in CASTLING_SANS:
        return CASTLE_FRC_TO_STD.get(uci_clean, uci_clean)
    return uci_clean

def get_canonical_castling_uci(board, move) -> str:
    """
    Given a python-chess Board and Move, returns standard chess UCI.
    Guarantees that castling moves return e1g1, e1c1, e8g8, e8c8 instead of Chess960 king-captures-rook UCIs.
    """
    if board is not None and move is not None:
        try:
            if board.is_kingside_castling(move):
                import chess
                return "e1g1" if board.turn == chess.WHITE else "e8g8"
            elif board.is_queenside_castling(move):
                import chess
                return "e1c1" if board.turn == chess.WHITE else "e8c8"
        except Exception:
            pass
    return move.uci() if hasattr(move, "uci") else str(move)

def format_move_notation(fen_or_board, move_str: str, ply_depth: int = None) -> str:
    """
    Formats a chess move or sequence of moves with algebraic move numbers.
    Examples:
      - White move at ply 0 (1st move): 'e4' -> '1.e4'
      - Black move at ply 1 (1st move): 'c5' -> '1...c5'
      - White move at ply 4 (3rd move): 'd4' -> '3.d4'
      - 2-move sequence starting Black at ply 1: 'c5  Nf3' -> '1...c5  2.Nf3'
      - 2-move sequence starting White at ply 4: 'd4  cxd4' -> '3.d4  3...cxd4'
      - Diagnostic suffix: 'c5 (L1→L2)' -> '1...c5 (L1→L2)'
    """
    if not move_str or move_str.strip() in ("", "—", "-"):
        return move_str or ""

    # If already formatted with move number prefix (e.g. '3.d4', '1...c5'), return as-is
    if _RE_LEADING_MOVENUM.match(move_str.strip()):
        return move_str

    is_white = True
    fullmove = 1

    if ply_depth is not None:
        is_white = (ply_depth % 2 == 0)
        fullmove = (ply_depth // 2) + 1
    elif isinstance(fen_or_board, chess.Board):
        is_white = (fen_or_board.turn == chess.WHITE)
        fullmove = fen_or_board.fullmove_number
    elif isinstance(fen_or_board, str) and fen_or_board.strip():
        parts = fen_or_board.strip().split()
        if len(parts) > 1:
            is_white = (parts[1] == 'w')
        if len(parts) >= 6 and parts[5].isdigit():
            fullmove = int(parts[5])

    tokens = [t for t in move_str.strip().split() if t]
    res = []
    curr_white = is_white
    curr_move = fullmove

    for t in tokens:
        # Check if token is diagnostic tag like (L1→L2)
        if t.startswith('(') and t.endswith(')'):
            if res:
                res[-1] = f"{res[-1]} {t}"
            else:
                res.append(t)
            continue
        if curr_white:
            res.append(f"{curr_move}.{t}")
            curr_white = False
        else:
            res.append(f"{curr_move}...{t}")
            curr_white = True
            curr_move += 1

    return "  ".join(res)

def get_elo_display(internal_key):
    if not internal_key:
        return "N/A"
    from opening_fenix.core.translation import tr_ui
    key_lower = internal_key.lower()
    default_val = ELO_DISPLAY_MAP.get(key_lower, internal_key.capitalize())
    return tr_ui(f"elo.{key_lower}", default_val)

def get_elo_short_display(internal_key):
    if not internal_key:
        return "N/A"
    from opening_fenix.core.translation import tr_ui
    key_lower = internal_key.lower()
    default_val = ELO_SHORT_DISPLAY_MAP.get(key_lower, get_elo_display(internal_key))
    return tr_ui(f"elo.short_{key_lower}", default_val)

def get_elo_internal(display_name):
    if not display_name:
        return "high"
    cleaned = str(display_name).strip()
    # If already an internal key
    if cleaned.lower() in ELO_DISPLAY_MAP:
        return cleaned.lower()
    # Support legacy numeric ranges
    legacy_map = {
        "1200-1600": "low",
        "1600-2000": "mid",
        "2000+": "high",
        "master": "masters",
        "masters": "masters",
    }
    if cleaned.lower() in legacy_map:
        return legacy_map[cleaned.lower()]
    # First try the static German map (fast path)
    if cleaned in ELO_INTERNAL_MAP:
        return ELO_INTERNAL_MAP[cleaned]
    # Fall back: compare against current translated display names for each key
    try:
        from opening_fenix.core.translation import tr_ui
        for key in ELO_DISPLAY_MAP:
            if tr_ui(f"elo.{key}", ELO_DISPLAY_MAP[key]).lower() == cleaned.lower():
                return key
    except Exception:
        pass
    return "high"


def normalize_fen(board):
    return " ".join(board.fen().split(" ")[:4])


def localize_san(san: str, language: str = 'en') -> str:
    """
    Converts English SAN (Standard Algebraic Notation) to a localized version.
    Currently supports German ('de').
    """
    if not san or language == 'en':
        return san
    
    if language == 'de':
        # Piece mappings: K=K, Q=D (Dame), R=T (Turm), B=L (Läufer), N=S (Springer)
        # Note: P (Pawn) is implicit in SAN and doesn't need mapping unless it's a promotion.
        
        # 1. Handle piece moves (start of string)
        # King (K) is same in both languages.
        piece_map = {"Q": "D", "R": "T", "B": "L", "N": "S"}
        if san[0] in piece_map:
            san = piece_map[san[0]] + san[1:]
            
        # 2. Handle promotions (e.g., e8=Q)
        for eng, ger in piece_map.items():
            san = san.replace(f"={eng}", f"={ger}")
            
        return san
        
    return san


def get_multilingual_comment_dict(raw_comment: str, default_lang: str = "de") -> dict:
    """
    Parses a raw position comment string.
    Returns a dictionary mapping language codes (e.g. 'de', 'en') to text strings.
    If raw_comment is a plain string, returns a dict with default_lang key.
    """
    if not raw_comment or not raw_comment.strip():
        return {}
    raw = raw_comment.strip()
    if raw.startswith("{") and raw.endswith("}"):
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return {k.lower(): str(v).strip() for k, v in data.items() if v and str(v).strip()}
        except Exception:
            pass
    target = default_lang.lower() if default_lang else "de"
    return {target: raw}


def parse_comment(raw_comment: str, lang: str = "de", default_lang: Optional[str] = None) -> str:
    """
    Resolves a position comment for a target language code (e.g. 'de', 'en') or 'all'.
    Returns the comment in the target language, or all available languages if 'all',
    or an empty string if not available.
    Does not fall back to other languages if the requested language is missing.
    """
    if not raw_comment or not raw_comment.strip():
        return ""
    
    raw = raw_comment.strip()
    target_lang = lang.lower() if lang else "de"

    # Multilingual JSON format
    if raw.startswith("{") and raw.endswith("}"):
        comment_dict = get_multilingual_comment_dict(raw)
        if comment_dict:
            if target_lang == "all":
                valid_items = {k: v for k, v in comment_dict.items() if v and str(v).strip()}
                if not valid_items:
                    return ""
                sorted_keys = sorted(valid_items.keys(), key=lambda k: ({"de": 0, "en": 1}.get(k, 2), k))
                return "\n".join(f"[{k.upper()}] {valid_items[k]}" for k in sorted_keys)
            return comment_dict.get(target_lang, "")
        return ""

    # Inline PGN tagged format: [:de] ... [:en] ...
    if "[:" in raw or (raw.startswith("[") and not raw.startswith("[%")):
        tagged = parse_pgn_tagged_comment(raw)
        if tagged:
            if target_lang == "all":
                valid_items = {k: v for k, v in tagged.items() if v and str(v).strip()}
                if not valid_items:
                    return ""
                sorted_keys = sorted(valid_items.keys(), key=lambda k: ({"de": 0, "en": 1}.get(k, 2), k))
                return "\n".join(f"[{k.upper()}] {valid_items[k]}" for k in sorted_keys)
            return tagged.get(target_lang, "")

    # Plain text comment (non-JSON)
    def_lang = default_lang.lower() if default_lang else "de"
    if target_lang in (def_lang, "all"):
        return raw
    return ""


AUTO_COMMENT_LANG_MIN_COVERAGE = 0.5


def get_comment_lang_counts_for_level(
    comment_stats: Optional[dict],
    active_level: Optional[int] = None,
) -> tuple[int, dict[str, int]]:
    """
    Extracts (total_commented_positions, {lang: count}) for the requested active_level
    (cumulative <= active_level) or falls back to overall stats.
    """
    if not isinstance(comment_stats, dict):
        return 0, {}

    def _extract_bucket(bucket: Any) -> tuple[int, dict[str, int]]:
        if not isinstance(bucket, dict):
            return 0, {}
        try:
            total = int(bucket.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        raw_langs = bucket.get("langs") or {}
        langs: dict[str, int] = {}
        if isinstance(raw_langs, dict):
            for k, v in raw_langs.items():
                if not k:
                    continue
                code = str(k).lower()
                if code in ("auto", "all"):
                    continue
                try:
                    cnt = int(v)
                except (TypeError, ValueError):
                    continue
                if cnt > 0:
                    langs[code] = cnt
        if total > 0 and langs:
            return total, langs
        return 0, {}

    if active_level is not None:
        try:
            lvl_int = int(active_level)
        except (TypeError, ValueError):
            lvl_int = None
        if lvl_int is not None and lvl_int < 999:
            by_level = comment_stats.get("by_level")
            if isinstance(by_level, dict) and by_level:
                matching_keys: list[int] = []
                for raw_k in by_level.keys():
                    try:
                        k_int = int(raw_k)
                    except (TypeError, ValueError):
                        continue
                    if k_int <= lvl_int:
                        matching_keys.append(k_int)
                if matching_keys:
                    best_k = max(matching_keys)
                    bucket = by_level.get(str(best_k))
                    if bucket is None:
                        bucket = by_level.get(best_k)
                    total, langs = _extract_bucket(bucket)
                    if total > 0 and langs:
                        return total, langs

    return _extract_bucket(comment_stats.get("overall"))


def resolve_auto_comment_language(
    app_lang: Optional[str],
    available_langs: Optional[List[str]] = None,
    repo_meta_lang: Optional[str] = None,
    fallback_lang: Optional[str] = None,
    comment_stats: Optional[dict] = None,
    active_level: Optional[int] = None,
    min_coverage: float = AUTO_COMMENT_LANG_MIN_COVERAGE,
) -> str:
    """
    Resolves 'auto' comment language for a repertoire.
    When comment_stats are provided, requires at least min_coverage (default 50%)
    of commented positions in the active level (or overall) to pick app_lang or
    repo_meta_lang; otherwise picks the dominant language for that scope.
    Falls back to available_langs presence checks when stats are unavailable.
    """
    available = [
        l.lower()
        for l in (available_langs or [])
        if l and str(l).lower() not in ("auto", "all")
    ]
    app_l = app_lang.lower() if app_lang and app_lang != "auto" else None
    meta_l = repo_meta_lang.lower() if repo_meta_lang and repo_meta_lang != "auto" else None
    fb_l = fallback_lang.lower() if fallback_lang and fallback_lang != "auto" else "de"

    if comment_stats:
        total, lang_counts = get_comment_lang_counts_for_level(comment_stats, active_level)
        if total > 0 and lang_counts:
            def _meets_threshold(code: Optional[str]) -> bool:
                return bool(
                    code
                    and code in lang_counts
                    and lang_counts[code] > 0
                    and lang_counts[code] >= total * min_coverage - 1e-9
                )

            if _meets_threshold(app_l):
                return app_l  # type: ignore[return-value]
            if _meets_threshold(meta_l):
                return meta_l  # type: ignore[return-value]
            return min(
                lang_counts.keys(),
                key=lambda code: (
                    -lang_counts[code],
                    0 if code == app_l else 1,
                    0 if code == meta_l else 1,
                    0 if code == "en" else 1,
                    code,
                ),
            )

    if available:
        if app_l and app_l in available:
            return app_l
        if meta_l and meta_l in available:
            return meta_l
        if "en" in available:
            return "en"
        return available[0]

    return app_l or meta_l or fb_l

def format_multilingual_comment(comment_dict: dict) -> str:
    """
    Serializes a dictionary of language comments (e.g. {'de': '...', 'en': '...'})
    into a database-ready comment string.
    If only one language is present, returns plain text string.
    If multiple languages are present, returns a JSON string.
    """
    if not comment_dict:
        return ""
    cleaned = {k.lower(): str(v).strip() for k, v in comment_dict.items() if v and str(v).strip()}
    if not cleaned:
        return ""
    if len(cleaned) == 1 and "de" in cleaned:
        return cleaned["de"]
    return json.dumps(cleaned, ensure_ascii=False)


def matches_variation_name(raw_name: Optional[str], target_name: Optional[str]) -> bool:
    """
    Checks if a raw variation name (plain text or multilingual JSON) matches a target variation name.
    Matches either exact string, or any language value inside the JSON dictionary (case-insensitive).
    """
    if not raw_name or not target_name:
        return False
    r_str = str(raw_name).strip()
    t_str = str(target_name).strip()
    if r_str == t_str or r_str.lower() == t_str.lower():
        return True
    if r_str.startswith('{') and r_str.endswith('}'):
        v_dict = get_multilingual_variation_dict(r_str)
        t_low = t_str.lower()
        return any(str(v).strip().lower() == t_low for v in v_dict.values())
    return False


def parse_pgn_tagged_comment(comment_text: str) -> dict:
    """
    Parses inline PGN language tags like '[:de] Deutscher Text [:en] English text'
    or '[de] Deutscher Text [en] English text'.
    Returns a dictionary mapping language codes to comment strings.
    """
    if not comment_text or "[" not in comment_text:
        return {}
    matches = _RE_PGN_TAGGED_COMMENT.findall(comment_text)
    if matches:
        res = {}
        for lang, text in matches:
            t = text.strip()
            if t:
                res[lang.lower()] = t
        return res
    return {}


# --- MULTILINGUAL VARIATION HELPERS ---

def get_multilingual_variation_dict(raw_name: str, default_lang: str = "de") -> dict:
    """
    Parses a raw variation name string.
    Returns a dictionary mapping language codes (e.g. 'de', 'en') to variation name strings.
    If raw_name is a plain string, returns a dict with default_lang key.
    """
    if not raw_name or not str(raw_name).strip():
        return {}
    raw = str(raw_name).strip()
    if raw.startswith("{") and raw.endswith("}"):
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return {k.lower(): str(v).strip() for k, v in data.items() if v and str(v).strip()}
        except Exception:
            pass
    target = default_lang.lower() if default_lang else "de"
    return {target: raw}


@functools.lru_cache(maxsize=4096)
def parse_variation_name(raw_name: str, lang: str = "de", default_lang: Optional[str] = None) -> str:
    """
    Resolves a variation name for a target language code (e.g. 'de', 'en') or 'all'.
    Falls back gracefully to default_lang or any available language if the requested language is missing,
    ensuring variation names never appear blank in the UI.
    """
    if not raw_name or not str(raw_name).strip():
        return ""
    raw = str(raw_name).strip()
    target_lang = lang.lower() if lang else "de"
    if target_lang == "auto":
        target_lang = (default_lang or "de").lower()

    if raw.startswith("{") and raw.endswith("}"):
        v_dict = get_multilingual_variation_dict(raw, default_lang=default_lang or "de")
        if not v_dict:
            return ""
        if target_lang == "all":
            valid_items = {k: v for k, v in v_dict.items() if v and str(v).strip()}
            if not valid_items:
                return ""
            if len(valid_items) == 1:
                return next(iter(valid_items.values()))
            sorted_keys = sorted(valid_items.keys(), key=lambda k: ({"de": 0, "en": 1}.get(k, 2), k))
            return " / ".join(f"[{k.upper()}] {valid_items[k]}" for k in sorted_keys)
        
        if target_lang in v_dict and v_dict[target_lang]:
            return v_dict[target_lang]
        
        # Graceful fallback: default_lang, then de, then first available
        def_k = (default_lang or "de").lower()
        if def_k in v_dict and v_dict[def_k]:
            return v_dict[def_k]
        if "de" in v_dict and v_dict["de"]:
            return v_dict["de"]
        return next(iter(v_dict.values()))

    # Plain text variation name
    return raw


def format_multilingual_variation(variation_dict: dict) -> str:
    """
    Serializes a dictionary of language variation names (e.g. {'de': '...', 'en': '...'})
    into a database-ready string.
    If only one language is present and it is 'de', returns a plain text string for backward compatibility.
    Otherwise returns a JSON string.
    """
    if not variation_dict:
        return ""
    cleaned = {k.lower(): str(v).strip() for k, v in variation_dict.items() if v and str(v).strip()}
    if not cleaned:
        return ""
    if len(cleaned) == 1 and "de" in cleaned:
        return cleaned["de"]
    return json.dumps(cleaned, ensure_ascii=False)


# --- CHESSBASE PGN ANNOTATIONS ([%csl ...] & [%cal ...]) ---

CHESSBASE_COLOR_MAP = {
    'G': 'green',
    'R': 'red',
    'Y': 'yellow',
    'B': 'blue',
    'O': 'orange',
}

COLOR_TO_CHESSBASE_CODE = {
    'green': 'G',
    'red': 'R',
    'yellow': 'Y',
    'blue': 'B',
    'orange': 'O',
}


def parse_chessbase_annotations(text: str, clean: bool = True) -> dict:
    """
    Parses ChessBase / PGN standard colored square ([%csl ...]) and colored arrow ([%cal ...]) tags.
    Example: "[%csl Re5,Gd4] [%cal Ge2e4] Good move!"
    Returns:
        {
            "clean_text": "Good move!",
            "highlights": [(chess.E5, "red"), (chess.D4, "green")],
            "arrows": [(chess.E2, chess.E4, "green")]
        }
    """
    if not text or not isinstance(text, str):
        return {"clean_text": "", "highlights": [], "arrows": []}

    highlights = []
    arrows = []

    if "[%" in text:
        # 1. Parse [%csl ...] tags (Colored Squares List)
        for block in _RE_CSL_TAG.findall(text):
            for item in block.split(','):
                item = item.strip()
                if len(item) >= 3:
                    color_char = item[0].upper()
                    sq_str = item[1:].strip().lower()
                    color_name = CHESSBASE_COLOR_MAP.get(color_char, "green")
                    try:
                        sq = chess.parse_square(sq_str)
                        highlights.append((sq, color_name))
                    except (ValueError, IndexError):
                        pass

        # 2. Parse [%cal ...] tags (Colored Arrows List)
        for block in _RE_CAL_TAG.findall(text):
            for item in block.split(','):
                item = item.strip()
                if len(item) >= 5:
                    color_char = item[0].upper()
                    from_str = item[1:3].strip().lower()
                    to_str = item[3:5].strip().lower()
                    color_name = CHESSBASE_COLOR_MAP.get(color_char, "green")
                    try:
                        from_sq = chess.parse_square(from_str)
                        to_sq = chess.parse_square(to_str)
                        arrows.append((from_sq, to_sq, color_name))
                    except (ValueError, IndexError):
                        pass

    clean_res = clean_chessbase_annotations(text) if clean else ""

    return {
        "clean_text": clean_res,
        "highlights": highlights,
        "arrows": arrows,
    }


def clean_chessbase_annotations(text: str) -> str:
    """Removes [%csl ...], [%cal ...], and other [%...] annotation tags from comment text for clean UI presentation."""
    if not text or not isinstance(text, str):
        return ""
    if "[%" in text:
        if " | " in text:
            kept_parts = []
            for part in text.split(" | "):
                had_tag = "[%" in part
                stripped_part = _RE_CB_TAG_ALL.sub('', part) if had_tag else part
                if had_tag and not stripped_part.strip():
                    continue
                kept_parts.append(stripped_part)
            cleaned = " | ".join(kept_parts)
        else:
            cleaned = _RE_CB_TAG_ALL.sub('', text)
    else:
        cleaned = text
    lines = []
    for line in cleaned.split('\n'):
        norm = _RE_HORIZ_WS.sub(' ', line).strip()
        if _RE_PIPES_ONLY_LINE.match(norm):
            norm = ""
        lines.append(norm)
    # Remove empty lines at beginning and end, collapse 3+ newlines to 2
    res = '\n'.join(lines).strip()
    return _RE_MULTI_NL.sub('\n\n', res) if '\n\n\n' in res else res


def _resolve_chessbase_color_code(col) -> str:
    """Converts QColor, hex string, or color name to ChessBase 1-character code (G, R, Y, B, O)."""
    if isinstance(col, str):
        c_lower = col.lower()
        if c_lower in COLOR_TO_CHESSBASE_CODE:
            return COLOR_TO_CHESSBASE_CODE[c_lower]
        if c_lower in ['g', 'r', 'y', 'b', 'o']:
            return c_lower.upper()

    if hasattr(col, 'red') and hasattr(col, 'green') and hasattr(col, 'blue'):
        r, g, b = col.red(), col.green(), col.blue()
        if r > 180 and g > 140 and b < 80:
            return 'Y'  # Yellow
        elif r > 180 and g > 80 and b < 80:
            return 'O'  # Orange
        elif r > 180 and g < 100 and b < 100:
            return 'R'  # Red
        elif b > 180 and r < 120:
            return 'B'  # Blue
        elif g > 150 and r < 120:
            return 'G'  # Green

    return 'G'


def serialize_chessbase_annotations(arrows=None, highlights=None, clean_text: str = "") -> str:
    """
    Serializes arrows and square highlights into standard ChessBase PGN tags [%csl ...] and [%cal ...].
    Optionally prepends them to clean_text.
    """
    tags = []

    # 1. Highlights [%csl ...]
    if highlights:
        hl_items = highlights.items() if isinstance(highlights, dict) else highlights
        entries = []
        for item in hl_items:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                sq, col = item[0], item[1]
                code = _resolve_chessbase_color_code(col)
                sq_name = chess.square_name(sq)
                entries.append(f"{code}{sq_name}")
        if entries:
            entries.sort()
            tags.append(f"[%csl {','.join(entries)}]")

    # 2. Arrows [%cal ...]
    if arrows:
        arrow_items = arrows.items() if isinstance(arrows, dict) else arrows
        entries = []
        for item in arrow_items:
            if isinstance(item, (tuple, list)):
                if len(item) == 2 and isinstance(item[0], (tuple, list)):
                    (from_sq, to_sq), col = item
                elif len(item) == 3:
                    from_sq, to_sq, col = item[0], item[1], item[2]
                elif len(item) == 2:
                    (from_sq, to_sq), col = item[0], item[1]
                else:
                    continue
                code = _resolve_chessbase_color_code(col)
                arrow_name = f"{chess.square_name(from_sq)}{chess.square_name(to_sq)}"
                entries.append(f"{code}{arrow_name}")
        if entries:
            entries.sort()
            tags.append(f"[%cal {','.join(entries)}]")

    tag_str = " ".join(tags).strip()
    clean = clean_chessbase_annotations(clean_text).strip() if clean_text else ""
    if tag_str and clean:
        return f"{tag_str} {clean}".strip()
    return tag_str or clean


def update_comment_with_annotations(comment_data, arrows=None, highlights=None) -> str:
    """
    Given a raw comment (plain string or JSON multilingual string) and board arrows/highlights,
    updates the comment to include the serialized [%csl ...] and [%cal ...] tags.
    """
    tag_str = serialize_chessbase_annotations(arrows, highlights, clean_text="")

    if not comment_data:
        return tag_str

    if isinstance(comment_data, str) and comment_data.strip().startswith("{") and comment_data.strip().endswith("}"):
        comment_dict = get_multilingual_comment_dict(comment_data)
        updated = {}
        for lang, text in comment_dict.items():
            clean = clean_chessbase_annotations(text)
            if tag_str and clean:
                updated[lang] = f"{tag_str} {clean}".strip()
            elif tag_str:
                updated[lang] = tag_str
            else:
                updated[lang] = clean
        return format_multilingual_comment(updated)
    else:
        clean = clean_chessbase_annotations(str(comment_data))
        if tag_str and clean:
            return f"{tag_str} {clean}".strip()
        elif tag_str:
            return tag_str
        return clean


# --- POSITION EVALUATION SYMBOLS & CONTENT DETECTION ---

EVAL_SYMBOLS = ["+−", "±", "⩲", "=", "∞", "⇆", "⩱", "∓", "−+"]
ALL_EVAL_SYMBOLS = ["+−", "+-", "±", "⩲", "=", "∞", "⇆", "⩱", "∓", "−+", "-+"]


def extract_eval_symbol(text: str):
    """
    Extracts a chess position evaluation symbol from a comment string if present.
    Recognizes symbols alone, on the last line, or trailing after whitespace.
    Normalizes '+-' -> '+−' and '-+' -> '−+'.
    """
    if not text or not isinstance(text, str):
        return None
    cleaned = clean_chessbase_annotations(text).strip()
    if not cleaned:
        return None

    def _normalize(sym: str) -> str:
        if sym == "+-": return "+−"
        if sym == "-+": return "−+"
        return sym

    if cleaned in ALL_EVAL_SYMBOLS:
        return _normalize(cleaned)

    lines = cleaned.split('\n')
    last_line = lines[-1].strip()
    if last_line in ALL_EVAL_SYMBOLS:
        return _normalize(last_line)

    tokens = last_line.split()
    if tokens and tokens[-1] in ALL_EVAL_SYMBOLS:
        return _normalize(tokens[-1])

    return None


def strip_eval_symbol(text: str) -> str:
    """
    Removes any trailing evaluation symbol from the comment text.
    Preserves all preceding text and line breaks.
    """
    if not text or not isinstance(text, str):
        return ""
    s = text.rstrip()
    if not s:
        return ""
    if s.strip() in ALL_EVAL_SYMBOLS:
        return ""

    lines = s.split('\n')
    if lines:
        last_line = lines[-1].strip()
        if last_line in ALL_EVAL_SYMBOLS:
            lines.pop()
            return '\n'.join(lines).rstrip()

        tokens = lines[-1].split()
        if tokens and tokens[-1] in ALL_EVAL_SYMBOLS:
            tokens.pop()
            lines[-1] = " ".join(tokens)
            return '\n'.join(lines).rstrip()

    return s


def has_meaningful_comment(text: str) -> bool:
    """
    Checks if a comment string contains actual verbal commentary,
    ignoring ChessBase drawing tags ([%csl ...], [%cal ...]) and evaluation symbols (+-, =, etc.).
    Returns True ONLY if there is actual written text.
    """
    if not text or not isinstance(text, str):
        return False
    clean = clean_chessbase_annotations(text)
    without_eval = strip_eval_symbol(clean)
    return bool(without_eval.strip())


def get_lang_display_label(code: str) -> str:
    """Returns a friendly display label with flag for common chess language codes."""
    if not code:
        return ""
    c = code.lower().strip()
    flags = {
        "en": "🇬🇧 EN (English)",
        "de": "🇩🇪 DE (Deutsch)",
        "es": "🇪🇸 ES (Español)",
        "fr": "🇫🇷 FR (Français)",
        "it": "🇮🇹 IT (Italiano)",
        "ru": "🇷🇺 RU (Русский)",
        "pl": "🇵🇱 PL (Polski)",
        "zh": "🇨🇳 ZH (Chinese)",
        "pt": "🇵🇹 PT (Português)",
        "nl": "🇳🇱 NL (Nederlands)",
        "uk": "🇺🇦 UK (Українська)",
        "cs": "🇨🇿 CS (Čeština)",
        "tr": "🇹🇷 TR (Türkçe)",
    }
    return flags.get(c, f"🌐 {c.upper()}")


def translate_chess_comment(comment_text: str, src_lang: str = "en", tgt_lang: str = "de", timeout: float = 6.0, raise_on_error: bool = False) -> str:
    """
    Translates a chess position comment using Google Translate enhanced with chess-aware
    move masking, SAN conversion (EN <-> DE), curated chess terminology glossary, and
    lightweight grammar/punctuation cleanup while safely preserving ChessBase diagram tags
    ([%csl ...], [%cal ...]) and evaluation symbols (+-, =, etc.).
    Returns translated text string. If offline or error occurs, returns cleaned original text
    (or raises if raise_on_error=True).
    """
    if not comment_text or not isinstance(comment_text, str) or not comment_text.strip():
        return ""

    import re
    from opening_fenix.core.logger import logger
    from opening_fenix.core.services.chess_translator import translate_chess_verbal_text

    # 1. Extract ChessBase tags
    tags = re.findall(r'(\[%c[s|a]l [^\]]+\])', comment_text)
    tags_part = " ".join(tags) if tags else ""

    # 2. Extract evaluation symbol
    eval_sym = extract_eval_symbol(comment_text)

    # 3. Get purely verbal text
    clean_text = clean_chessbase_annotations(comment_text)
    verbal_text = strip_eval_symbol(clean_text).strip()

    if not verbal_text:
        res_parts = []
        if tags_part: res_parts.append(tags_part)
        if eval_sym: res_parts.append(eval_sym)
        return "\n".join(res_parts) if eval_sym else tags_part

    # 4. Run chess-aware translation pipeline
    try:
        translated_verbal = translate_chess_verbal_text(
            verbal_text,
            src_lang=src_lang,
            tgt_lang=tgt_lang,
            timeout=timeout,
            convert_san=True,
        )
    except Exception as e:
        logger.warning(f"Google translate request failed: {e}")
        if raise_on_error:
            raise
        return comment_text

    # 5. Reassemble: [tags] [translated verbal] [eval_sym]
    parts = []
    if tags_part:
        parts.append(tags_part)
    if translated_verbal:
        parts.append(translated_verbal)

    res = " ".join(parts) if tags_part else translated_verbal
    if eval_sym:
        res = f"{res}\n{eval_sym}" if res else eval_sym

    return res


def strip_outer_parentheses_single(s: str) -> str:
    """
    Strips redundant balanced outer parentheses wrapping an entire comment or segment,
    while safely preserving leading/trailing ChessBase annotation tags ([%cal...], [%csl...]).
    Internal parentheses like '(better was 5.Nf3)' or '(Kasparov 1985)' remain untouched.
    """
    if not s or not isinstance(s, str):
        return s
    orig = s
    trimmed = s.strip()
    if "(" not in trimmed or ")" not in trimmed:
        return orig

    # Extract leading [%...] tags
    has_tag = "[%" in trimmed
    m_lead = _RE_LEAD_CB_TAGS.match(trimmed) if has_tag else None
    tag_prefix = ''
    body = trimmed
    if m_lead:
        tag_prefix = m_lead.group(0)
        body = trimmed[m_lead.end():].strip()

    # Extract trailing [%...] tags
    m_trail = _RE_TRAIL_CB_TAGS.search(body) if has_tag else None
    tag_suffix = ''
    if m_trail:
        tag_suffix = m_trail.group(0)
        body = body[:m_trail.start()].strip()

    # Check if body is fully enclosed by matching outer parentheses
    changed_body = False
    while body.startswith('(') and body.endswith(')'):
        depth = 0
        is_fully_enclosed = True
        for i, ch in enumerate(body):
            if ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
                # If depth drops to 0 before the final character, outer parens do not enclose the entire string
                if depth == 0 and i < len(body) - 1:
                    is_fully_enclosed = False
                    break
        if is_fully_enclosed and depth == 0:
            body = body[1:-1].strip()
            changed_body = True
        else:
            break

    if not changed_body:
        return orig

    # Reconstruct text preserving tags and inner whitespace
    res = body
    if tag_prefix:
        res = f"{tag_prefix.strip()} {res}".strip()
    if tag_suffix:
        res = f"{res} {tag_suffix.strip()}".strip()
    return res


def clean_outer_parentheses_from_text(text: str) -> str:
    """
    Removes outer parentheses from text, handling multi-part comments separated by ' | '
    and multi-paragraph comments.
    """
    if not text or not isinstance(text, str):
        return ""
    if "(" not in text or ")" not in text:
        return text
    # Split by ' | ' for combined comments across lines/chapters
    parts = text.split(" | ")
    cleaned_parts = []
    for part in parts:
        p_clean = strip_outer_parentheses_single(part)
        if p_clean != part:
            cleaned_parts.append(p_clean)
        elif "\n" in part:
            # Check paragraph by paragraph if the entire part was not wrapped
            paras = _RE_PARA_SPLIT.split(part)
            cleaned_paras = [strip_outer_parentheses_single(p) if not _RE_BLANK_PARA.match(p) else p for p in paras]
            cleaned_parts.append(''.join(cleaned_paras))
        else:
            cleaned_parts.append(part)
    return " | ".join(cleaned_parts)


def clean_comment_parentheses(comment: str) -> tuple[str, bool]:
    """
    Cleans enclosing outer parentheses from a comment string, supporting
    both multilingual JSON comments and plain text comments.
    Returns (cleaned_comment_str, was_changed_bool).
    """
    if not comment or not isinstance(comment, str):
        return comment, False

    raw = comment.strip()
    if raw.startswith("{") and raw.endswith("}"):
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                changed = False
                new_data = {}
                for lang, val in data.items():
                    if isinstance(val, str):
                        new_val = clean_outer_parentheses_from_text(val)
                        if new_val != val:
                            changed = True
                        new_data[lang] = new_val
                    else:
                        new_data[lang] = val
                if changed:
                    return json.dumps(new_data, ensure_ascii=False), True
                return comment, False
        except Exception:
            pass

    new_val = clean_outer_parentheses_from_text(comment)
    return new_val, new_val != comment


def clean_comment_text(text: str) -> str:
    """
    Cleans hard-wrapped line breaks and isolated move/punctuation tokens
    typically generated by web PGN exporters (like Chessable).
    Preserves genuine paragraph breaks (double newlines) and intentional multi-line comments.
    Also strips redundant outer parentheses wrapping whole comments or segments.
    """
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    if "\n" not in text:
        return clean_outer_parentheses_from_text(text.strip())

    # Fix isolated punctuation after newline: e.g. \n,\n -> ,\n
    text = _RE_CLEAN_PUNCT_NL.sub(r"\1", text)
    # Fix isolated parentheses
    text = _RE_CLEAN_PAREN_OPEN_NL.sub(r"(", text)
    text = _RE_CLEAN_PAREN_CLOSE_NL.sub(r")", text)
    
    paragraphs = _RE_CLEAN_PARA_SPLIT.split(text.strip())
    cleaned_paras = []
    
    for p in paragraphs:
        lines = [line.strip() for line in p.split("\n") if line.strip()]
        if not lines:
            continue
        # Preserve lists where every line starts with a bullet or number
        is_list = len(lines) > 1 and all(_RE_LIST_ITEM.match(l) for l in lines)
        if is_list:
            cleaned_paras.append("\n".join(lines))
            continue
            
        has_isolated_moves = any(_RE_MOVE_TOKEN.match(l) for l in lines)
        has_mid_sentence = any(
            not lines[i].endswith(('.', '!', '?', ':', ';')) and (i + 1 < len(lines) and (lines[i+1][0].islower() or _RE_MOVE_TOKEN.match(lines[i+1])))
            for i in range(len(lines) - 1)
        )
        has_pgn_wrap = any(len(l) >= 60 for l in lines) and any(not l.endswith(('.', '!', '?')) for l in lines[:-1])
        
        if has_isolated_moves or has_mid_sentence or has_pgn_wrap:
            joined = " ".join(lines)
            joined = _RE_JOIN_PUNCT.sub(r"\1", joined)
            joined = _RE_JOIN_PAREN_OPEN.sub("(", joined)
            joined = _RE_JOIN_PAREN_CLOSE.sub(")", joined)
            joined = _RE_MULTI_SPACE.sub(" ", joined)
            cleaned_paras.append(joined.strip())
        else:
            cleaned_paras.append("\n".join(lines))
            
    res = "\n\n".join(cleaned_paras)
    return clean_outer_parentheses_from_text(res)


def _merge_plain_comment_texts(existing_text: str, new_text: str) -> str:
    if not new_text:
        return existing_text
    if not existing_text:
        return new_text
    if new_text in existing_text:
        return existing_text
    if existing_text in new_text:
        return new_text

    # Near-duplicate prevention for long comments (e.g. repeated chapter overviews)
    if len(new_text) > 80 and len(existing_text) > 80:
        parts = [p.strip() for p in existing_text.split(" | ")]
        for p_idx, part in enumerate(parts):
            if len(part) > 80:
                matcher = difflib.SequenceMatcher(None, new_text, part)
                if matcher.quick_ratio() >= 0.75 and matcher.ratio() >= 0.75:
                    # Keep the longer or more detailed version
                    if len(new_text) > len(part):
                        parts[p_idx] = new_text
                    return " | ".join(parts)

    return existing_text + " | " + new_text


def combine_comments(existing_comment: str, new_comment: str, default_lang: str = "de") -> str:
    """
    Combines an incoming comment with an existing position comment,
    preserving multilingual JSON payload structures and PGN language tags.
    Cleans hard-wrapped line breaks and prevents near-duplicate paragraph duplication.
    """
    if not new_comment or not new_comment.strip():
        return existing_comment or ""
    
    target = default_lang.lower() if default_lang else "de"
    raw_new = new_comment.strip()
    is_json_incoming = raw_new.startswith("{") and raw_new.endswith("}")

    if is_json_incoming:
        inc_dict = get_multilingual_comment_dict(raw_new, default_lang=target)
        inc_dict = {k: clean_comment_text(v) for k, v in inc_dict.items()}
    else:
        cleaned_incoming = clean_comment_text(new_comment)
        tagged = parse_pgn_tagged_comment(cleaned_incoming)
        if tagged:
            inc_dict = {k: clean_comment_text(v) for k, v in tagged.items()}
        else:
            inc_dict = {target: cleaned_incoming} if cleaned_incoming else {}

    if not existing_comment or not existing_comment.strip():
        return format_multilingual_comment(inc_dict)
        
    ext_dict = get_multilingual_comment_dict(existing_comment, default_lang=target)
    ext_dict = {k: clean_comment_text(v) for k, v in ext_dict.items()}
    
    # Merge dictionaries key by key
    merged = dict(ext_dict)
    for lang, val in inc_dict.items():
        if not val:
            continue
        if lang in merged and merged[lang]:
            existing_val = merged[lang]
            if "[%" in existing_val or "[%" in val:
                ext_parsed = parse_chessbase_annotations(existing_val)
                inc_parsed = parse_chessbase_annotations(val)
                merged_highlights = {sq: col for sq, col in ext_parsed["highlights"]}
                for sq, col in inc_parsed["highlights"]:
                    merged_highlights[sq] = col
                merged_arrows = {(f, t): col for f, t, col in ext_parsed["arrows"]}
                for f, t, col in inc_parsed["arrows"]:
                    merged_arrows[(f, t)] = col
                merged_text = _merge_plain_comment_texts(ext_parsed["clean_text"], inc_parsed["clean_text"])
                merged[lang] = serialize_chessbase_annotations(
                    arrows=merged_arrows,
                    highlights=merged_highlights,
                    clean_text=merged_text,
                )
            else:
                merged[lang] = _merge_plain_comment_texts(existing_val, val)
        else:
            merged[lang] = val
            
    return format_multilingual_comment(merged)


def get_repertoire_comment_stats(session) -> str:
    """
    Scans comments in a repertoire database session and returns a formatted string such as:
    '1,548 EN (86%), 245 DE (14%)' or translated 'Keine Kommentare' / 'No comments'.
    """
    try:
        from opening_fenix.core.translation import tr_ui
        no_comments = tr_ui("repo_settings.no_comments", "Keine Kommentare")
    except Exception:
        no_comments = "Keine Kommentare"

    if not session:
        return no_comments
    from opening_fenix.core.db.models import Position
    
    try:
        comments = session.query(Position.comment).filter(
            Position.comment.isnot(None),
            Position.comment != ""
        ).all()
    except Exception:
        return no_comments
        
    if not comments:
        return no_comments
        
    counts = {}
    for (raw_c,) in comments:
        c_dict = get_multilingual_comment_dict(raw_c)
        for lang, val in c_dict.items():
            if lang and has_meaningful_comment(val):
                lang_upper = lang.upper()
                counts[lang_upper] = counts.get(lang_upper, 0) + 1
                
    if not counts:
        return no_comments
        
    total = sum(counts.values())
    try:
        from opening_fenix.core.translation import translator
        is_de = (translator.current_lang == "de")
    except Exception:
        is_de = False

    parts = []
    for lang_code, cnt in sorted(counts.items(), key=lambda x: x[1], reverse=True):
        pct = int(round((cnt / total) * 100))
        cnt_str = f"{cnt:,}".replace(",", ".") if is_de else f"{cnt:,}"
        parts.append(f"{cnt_str} {lang_code} ({pct}%)")
        
    return ", ".join(parts)


