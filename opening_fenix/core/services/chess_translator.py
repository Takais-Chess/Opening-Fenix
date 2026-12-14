"""
Chess-aware comment translation pipeline for Opening Fenix.

Self-contained (no external AI API keys required):
1. Preserves ChessBase tags ([%cal ...], [%csl ...]) and evaluation symbols.
2. Applies pre-translation chess idiom rewrites from assets/translations/chess_glossary.json
   (plus optional user overrides in <user_dir>/custom_chess_glossary.json).
3. Masks SAN chess notation and square references so Google Translate never mangles moves,
   and converts SAN piece letters (EN <-> DE) on unmasking.
4. Applies post-translation chess terminology fixes and a lightweight, zero-dependency
   German/English grammar and punctuation cleanup pass.
"""

import json
import os
import re
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Tuple

from opening_fenix.core.logger import logger

# Ordered from most specific (numbered moves, castling, captures, ranges) to standalone squares
_MOVE_PATTERNS = [
    # Numbered moves with optional castling or SAN, e.g. "12...Qc7", "13.Rfe1!?", "6. Re1", "1...O-O-O"
    r"\b[1-9][0-9]*\.\.\.\s*(?:O-O-O|O-O|[KQRBNSLTD][a-h]?[1-8]?x?[a-h][1-8](?:=[KQRBNSLTD])?|[a-h]x[a-h][1-8](?:=[KQRBNSLTD])?|[a-h][1-8](?:=[KQRBNSLTD])?)[+#]?(?:[!?]{1,2})?",
    r"\b[1-9][0-9]*\.\s*(?:O-O-O|O-O|[KQRBNSLTD][a-h]?[1-8]?x?[a-h][1-8](?:=[KQRBNSLTD])?|[a-h]x[a-h][1-8](?:=[KQRBNSLTD])?|[a-h][1-8](?:=[KQRBNSLTD])?)[+#]?(?:[!?]{1,2})?",
    # Ellipsis-prefixed black moves, e.g. "...Be6", "...dxc4", "...f6-f5", "...O-O"
    r"\.\.\.\s*(?:O-O-O|O-O|[KQRBNSLTD][a-h]?[1-8]?x?[a-h][1-8](?:=[KQRBNSLTD])?|[a-h]x[a-h][1-8](?:=[KQRBNSLTD])?|[a-h][1-8]-[a-h][1-8]|[a-h][1-8](?:=[KQRBNSLTD])?)[+#]?(?:[!?]{1,2})?",
    # Castling
    r"\bO-O-O[+#]?(?:[!?]{1,2})?",
    r"\bO-O[+#]?(?:[!?]{1,2})?",
    # Chained piece/square maneuvers like "Ne4-Nd6", "Lb3-Lc2", "a4-Ba3"
    r"\b(?:[KQRBNSLTD]?[a-h]?[1-8]?x?[a-h][1-8])-(?:[KQRBNSLTD]?[a-h]?[1-8]?x?[a-h][1-8])(?![A-Za-z0-9])",
    # Standalone piece SAN moves like "Nf3", "Bxc3+", "Qxd1", "Rfe1", "Nbd7", "Sc6", "Lg5"
    r"\b[KQRBNSLTD][a-h]?[1-8]?x?[a-h][1-8](?:=[KQRBNSLTD])?[+#]?(?:[!?]{1,2})?(?![A-Za-z0-9])",
    # Pawn captures and promotions like "exd5", "bxc3", "e8=Q+"
    r"\b[a-h]x[a-h][1-8](?:=[KQRBNSLTD])?[+#]?(?:[!?]{1,2})?(?![A-Za-z0-9])",
    r"\b[a-h][18]=[KQRBNSLTD][+#]?(?:[!?]{1,2})?(?![A-Za-z0-9])",
    # Standalone coordinates like "d4", "e5", "f7" (avoiding inside alphanumeric words)
    r"(?<![A-Za-z0-9])[a-h][1-8](?![A-Za-z0-9])",
]
_COMBINED_MOVE_RE = re.compile("|".join(_MOVE_PATTERNS))

# Piece-letter conversion regexes applied ONLY inside matched SAN tokens
_SAN_PIECE_RE_EN_TO_DE = re.compile(r"(^|[\s\.\-=])([QRBN])(?=[a-h1-8x])")
_SAN_PROMO_RE_EN_TO_DE = re.compile(r"=([QRBN])")
_EN_TO_DE_PIECE = {"Q": "D", "R": "T", "B": "L", "N": "S"}

_SAN_PIECE_RE_DE_TO_EN = re.compile(r"(^|[\s\.\-=])([DTLS])(?=[a-h1-8x])")
_SAN_PROMO_RE_DE_TO_EN = re.compile(r"=([DTLS])")
_DE_TO_EN_PIECE = {"D": "Q", "T": "R", "L": "B", "S": "N"}

_GLOSSARY_CACHE: Dict[str, object] = {
    "key": None,
    "compiled": {},
}


def _get_builtin_glossary_path() -> str:
    try:
        from opening_fenix.core.utils import get_resource_path
        return get_resource_path(os.path.join("assets", "translations", "chess_glossary.json"))
    except Exception:
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        return os.path.join(base, "assets", "translations", "chess_glossary.json")


def _get_custom_glossary_path() -> Optional[str]:
    try:
        from opening_fenix.core.utils import get_user_dir
        user_dir = get_user_dir()
        if user_dir:
            return os.path.join(user_dir, "custom_chess_glossary.json")
    except Exception:
        pass
    return None


def _compile_rules(raw_rules: List[dict]) -> List[Tuple[re.Pattern, str, bool]]:
    compiled: List[Tuple[re.Pattern, str, bool]] = []
    for item in raw_rules:
        pat = item.get("pattern")
        rep = item.get("replacement")
        if not pat or rep is None:
            continue
        case_sensitive = bool(item.get("case_sensitive", False))
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            compiled.append((re.compile(pat, flags), rep, case_sensitive))
        except re.error as e:
            logger.warning(f"Invalid chess glossary regex '{pat}': {e}")
    return compiled


def load_chess_glossary() -> Dict[str, Dict[str, List[Tuple[re.Pattern, str, bool]]]]:
    """Loads and caches compiled chess glossary rules (built-in + optional user overrides)."""
    builtin_path = _get_builtin_glossary_path()
    custom_path = _get_custom_glossary_path()

    b_mtime = os.path.getmtime(builtin_path) if os.path.exists(builtin_path) else None
    c_mtime = os.path.getmtime(custom_path) if (custom_path and os.path.exists(custom_path)) else None
    cache_key = (builtin_path, b_mtime, custom_path, c_mtime)

    if _GLOSSARY_CACHE["key"] == cache_key:
        return _GLOSSARY_CACHE["compiled"]  # type: ignore[return-value]

    merged: Dict[str, Dict[str, List[dict]]] = {}

    for path in (builtin_path, custom_path):
        if not path or not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            directions = data.get("directions", {})
            for direction, cfg in directions.items():
                d_key = direction.lower().strip()
                if d_key not in merged:
                    merged[d_key] = {"pre_rewrites": [], "post_rules": []}
                merged[d_key]["pre_rewrites"].extend(cfg.get("pre_rewrites", []))
                merged[d_key]["post_rules"].extend(cfg.get("post_rules", []))
        except Exception as e:
            logger.warning(f"Failed to load chess glossary '{path}': {e}")

    compiled_all: Dict[str, Dict[str, List[Tuple[re.Pattern, str, bool]]]] = {}
    for d_key, cfg in merged.items():
        compiled_all[d_key] = {
            "pre_rewrites": _compile_rules(cfg["pre_rewrites"]),
            "post_rules": _compile_rules(cfg["post_rules"]),
        }

    _GLOSSARY_CACHE["key"] = cache_key
    _GLOSSARY_CACHE["compiled"] = compiled_all
    return compiled_all


def convert_san_move(move_token: str, tgt_lang: str) -> str:
    """Converts SAN piece letters inside a single move token for EN <-> DE."""
    tgt = (tgt_lang or "").lower().strip()
    if tgt == "de":
        out = _SAN_PIECE_RE_EN_TO_DE.sub(
            lambda m: m.group(1) + _EN_TO_DE_PIECE[m.group(2)],
            move_token,
        )
        out = _SAN_PROMO_RE_EN_TO_DE.sub(
            lambda m: "=" + _EN_TO_DE_PIECE[m.group(1)],
            out,
        )
        return out
    if tgt == "en":
        out = _SAN_PIECE_RE_DE_TO_EN.sub(
            lambda m: m.group(1) + _DE_TO_EN_PIECE[m.group(2)],
            move_token,
        )
        out = _SAN_PROMO_RE_DE_TO_EN.sub(
            lambda m: "=" + _DE_TO_EN_PIECE[m.group(1)],
            out,
        )
        return out
    return move_token


def mask_chess_notation(text: str) -> Tuple[str, List[str]]:
    """Replaces SAN moves and board coordinates with [[M0]], [[M1]], ... placeholders."""
    tokens: List[str] = []

    def _repl(match: re.Match) -> str:
        idx = len(tokens)
        tokens.append(match.group(0))
        return f"[[M{idx}]]"

    return _COMBINED_MOVE_RE.sub(_repl, text), tokens


def unmask_chess_notation(text: str, tokens: List[str], tgt_lang: str, convert_san: bool = True) -> Tuple[str, bool]:
    """
    Restores [[M0]] placeholders with original (or SAN-converted) chess moves.
    Returns (restored_text, all_preserved).
    """
    all_preserved = True
    out = text
    for i, tok in enumerate(tokens):
        placeholder_re = re.compile(rf"\[\[\s*M{i}\s*\]\]", re.IGNORECASE)
        if not placeholder_re.search(out):
            all_preserved = False
            continue
        final_tok = convert_san_move(tok, tgt_lang) if convert_san else tok
        out = placeholder_re.sub(lambda _m, v=final_tok: v, out)
    return out, all_preserved


def _preserve_initial_case(matched_text: str, replacement: str) -> str:
    """If matched_text starts with an uppercase letter and replacement starts lowercase, capitalize it."""
    if matched_text and replacement and matched_text[0].isupper() and replacement[0].islower():
        return replacement[0].upper() + replacement[1:]
    return replacement


def _apply_rules(text: str, rules: List[Tuple[re.Pattern, str, bool]], preserve_case: bool = True) -> str:
    out = text
    for pattern, repl, case_sensitive in rules:
        if preserve_case and not case_sensitive:
            def _sub(m: re.Match, r=repl) -> str:
                expanded = m.expand(r)
                return _preserve_initial_case(m.group(0), expanded)
            out = pattern.sub(_sub, out)
        else:
            out = pattern.sub(repl, out)
    return out


def apply_pre_rewrites(text: str, src_lang: str, tgt_lang: str) -> str:
    glossary = load_chess_glossary()
    d_key = f"{(src_lang or 'en').lower().strip()}->{(tgt_lang or 'de').lower().strip()}"
    rules = glossary.get(d_key, {}).get("pre_rewrites", [])
    if not rules:
        return text
    return _apply_rules(text, rules, preserve_case=True)


def apply_post_rules(text: str, src_lang: str, tgt_lang: str) -> str:
    glossary = load_chess_glossary()
    src = (src_lang or "en").lower().strip()
    tgt = (tgt_lang or "de").lower().strip()
    d_key = f"{src}->{tgt}"
    rules = glossary.get(d_key, {}).get("post_rules", [])
    if not rules and src == "auto":
        # Fallback to canonical direction when source language was auto-detected
        fallback_key = "en->de" if tgt == "de" else ("de->en" if tgt == "en" else "")
        rules = glossary.get(fallback_key, {}).get("post_rules", [])
    if not rules:
        return text
    return _apply_rules(text, rules, preserve_case=True)


def cleanup_grammar_and_punctuation(text: str, tgt_lang: str) -> str:
    """
    Lightweight, zero-dependency grammar & punctuation polish pass for chess comments.
    Preserves line breaks while fixing common post-translation artifacts.
    """
    if not text:
        return text

    tgt = (tgt_lang or "").lower().strip()
    lines = text.split("\n")
    cleaned_lines: List[str] = []

    for line in lines:
        s = line
        if tgt == "de":
            # Lowercase chess file letters before German chess nouns: "E-Bauern" -> "e-Bauern", "F-Linie" -> "f-Linie"
            s = re.sub(
                r"\b([A-H])-(Bauer|Bauern|Linie|Linien|Doppelbauer|Doppelbauern|Freibauer|Freibauern)\b",
                lambda m: f"{m.group(1).lower()}-{m.group(2)}",
                s,
            )
            # Collapse accidental duplicate German function words
            s = re.sub(
                r"\b(der|die|das|den|dem|des|ein|eine|einen|einem|einer|und|oder|auf|in|mit|für|von|zu)\s+\1\b",
                r"\1",
                s,
                flags=re.IGNORECASE,
            )
        elif tgt == "en":
            # Lowercase chess file letters before English chess nouns: "E-pawn" -> "e-pawn", "C-file" -> "c-file"
            s = re.sub(
                r"\b([A-H])-(pawn|pawns|file|files)\b",
                lambda m: f"{m.group(1).lower()}-{m.group(2)}",
                s,
            )
            # Fix "a" / "an" before common substituted chess nouns
            s = re.sub(r"\ban\s+(rook|bishop|knight|queen|pawn|king|skewer|fork|pin|tempo|file|line|variation|novelty)\b", r"a \1", s, flags=re.IGNORECASE)
            s = re.sub(r"\ba\s+(exchange|outpost|isolated|open\s+file|endgame|attack|advantage)\b", r"an \1", s, flags=re.IGNORECASE)
            # Collapse accidental duplicate English function words
            s = re.sub(
                r"\b(the|a|an|in|on|to|of|and|or|for|with|from)\s+\1\b",
                r"\1",
                s,
                flags=re.IGNORECASE,
            )

        # Normalize whitespace around punctuation without breaking ellipses ("...", "1...e5")
        s = re.sub(r"[ \t]+([,;:!?])", r"\1", s)
        s = re.sub(r"\([ \t]+", "(", s)
        s = re.sub(r"[ \t]+\)", ")", s)
        s = re.sub(r"[ \t]{2,}", " ", s).strip()
        cleaned_lines.append(s)

    return "\n".join(cleaned_lines)


def _fetch_google_translate(text: str, src_lang: str, tgt_lang: str, timeout: float = 6.0) -> str:
    from opening_fenix.core.utils import safe_urlopen

    q = urllib.parse.quote(text)
    src = src_lang.lower().strip() if src_lang else "auto"
    tgt = tgt_lang.lower().strip() if tgt_lang else "de"
    url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl={src}&tl={tgt}&dt=t&q={q}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})

    translated = text
    with safe_urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if data and data[0]:
            chunks = [chunk[0] for chunk in data[0] if chunk and chunk[0]]
            if chunks:
                translated = "".join(chunks).strip()

    # Intelligent fallback to sl=auto if source language didn't match input text
    if src != "auto" and translated == text:
        url_auto = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl={tgt}&dt=t&q={q}"
        req_auto = urllib.request.Request(url_auto, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        try:
            with safe_urlopen(req_auto, timeout=timeout) as resp_auto:
                data_auto = json.loads(resp_auto.read().decode("utf-8"))
                if data_auto and data_auto[0]:
                    chunks_auto = [chunk[0] for chunk in data_auto[0] if chunk and chunk[0]]
                    if chunks_auto:
                        translated = "".join(chunks_auto).strip()
        except Exception:
            pass

    return translated


def translate_chess_verbal_text(
    verbal_text: str,
    src_lang: str = "en",
    tgt_lang: str = "de",
    timeout: float = 6.0,
    convert_san: bool = True,
    translate_fn=None,
) -> str:
    """
    Full chess-aware translation pipeline for verbal comment text (without ChessBase tags/eval):
    pre_rewrites -> move masking -> Google Translate -> unmask & SAN convert -> post_rules -> grammar cleanup.
    """
    if not verbal_text or not verbal_text.strip():
        return ""

    src = (src_lang or "auto").lower().strip()
    tgt = (tgt_lang or "de").lower().strip()
    translator = translate_fn or (lambda t, s, d: _fetch_google_translate(t, s, d, timeout=timeout))

    # 1. Pre-translation chess idiom rewrites
    prepared = apply_pre_rewrites(verbal_text, src, tgt)

    # 2. Mask SAN moves and board coordinates
    masked, tokens = mask_chess_notation(prepared)

    # 3. Translate
    translated_masked = translator(masked, src, tgt)

    # 4. Unmask moves (with SAN piece-letter conversion)
    restored, all_preserved = unmask_chess_notation(translated_masked, tokens, tgt, convert_san=convert_san)

    # Safety fallback: if the MT engine dropped any placeholder, retry unmasked so no text is lost
    if not all_preserved and tokens:
        logger.debug("Chess translator placeholder mismatch detected; falling back to unmasked translation.")
        restored = translator(prepared, src, tgt)

    # 5. Post-translation chess glossary fixes
    restored = apply_post_rules(restored, src, tgt)

    # 6. Lightweight grammar & punctuation polish
    restored = cleanup_grammar_and_punctuation(restored, tgt)

    return restored
