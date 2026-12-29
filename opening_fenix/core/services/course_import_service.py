import os
import io
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple, Callable, Any
import chess
import chess.pgn

from opening_fenix.core.db.models import Position, Move, RepertoireMove, RepertoireLevel
from opening_fenix.core.db.database import DatabaseManager
from opening_fenix.core.db.meta_utils import set_meta
from opening_fenix.core.utils import (
    get_repertoire_db_path,
    initialize_repertoire_assets,
    combine_comments,
    normalize_castling_uci,
    natural_sort_key,
    clean_outer_parentheses_from_text
)
from opening_fenix.core.services.repair_service import repair_repertoire_health
from opening_fenix.core.logger import logger
from opening_fenix.core.translation import tr_ui

# Supported classification target categories
CATEGORY_LEVEL_1 = "level_1"   # Quickstarter / Basics (Level 1)
CATEGORY_LEVEL_2 = "level_2"   # Main Course / Deep Theory (Level 2)
CATEGORY_MOTIVES = "motives"   # Typical Motives -> Typical Motives.pgn
CATEGORY_TACTICS = "tactics"   # Puzzles / Tactics -> Tactics/Tactics.pgn
CATEGORY_MODEL = "model"       # Model / Reference Games -> Model Games.pgn
CATEGORY_INTRO = "intro"       # Introductions -> Introductions from pgn import.pgn
CATEGORY_IGNORE = "ignore"     # Skipped / Ignored completely

@dataclass
class CourseGameInfo:
    game_id: int          # Global 0-based index across all scanned games
    file_path: str        # Path of the source PGN file
    title: str            # White header / Line name
    chapter_name: str     # Black header / Chapter name
    eco: str = ""
    fen: str = ""
    is_puzzle: bool = False
    is_model: bool = False
    is_intro: bool = False
    target_type: str = "" # Inferred default target (e.g. level_1, level_2, tactics, etc.)
    parsing_errors: List[str] = field(default_factory=list)

@dataclass
class CourseChapterInfo:
    name: str
    game_count: int = 0
    sample_titles: List[str] = field(default_factory=list)
    target_type: str = CATEGORY_LEVEL_2
    embedded_puzzles: int = 0
    embedded_models: int = 0
    embedded_intros: int = 0
    games: List[CourseGameInfo] = field(default_factory=list)

@dataclass
class CourseAnalysisResult:
    pgn_paths: List[str] = field(default_factory=list)
    suggested_repo_name: str = ""
    suggested_color: str = "w"
    suggested_elo: str = "high"
    total_games: int = 0
    chapters: List[CourseChapterInfo] = field(default_factory=list)
    category_counts: Dict[str, int] = field(default_factory=dict)
    cover_image_path: Optional[str] = None
    pgn_path: str = ""
    parsing_warnings: List[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.pgn_path and self.pgn_paths:
            self.pgn_path = self.pgn_paths[0]
        elif self.pgn_path and not self.pgn_paths:
            self.pgn_paths = [self.pgn_path]

@dataclass
class CourseImportPlan:
    repo_name: str
    side: str
    chapter_targets: Dict[str, str]
    pgn_paths: List[str] = field(default_factory=list)
    pgn_path: Optional[str] = None
    cover_image_path: Optional[str] = None
    target_lang: str = "de"
    game_targets: Dict[int, str] = field(default_factory=dict)
    elo: str = "high"
    archive_original_pgns: bool = True
    subvariations_as_comments: bool = True

    def __post_init__(self):
        if not self.pgn_paths and self.pgn_path:
            self.pgn_paths = [self.pgn_path]
        elif self.pgn_paths and not self.pgn_path:
            self.pgn_path = self.pgn_paths[0]

@dataclass
class CourseImportResult:
    success: bool
    message: str
    repo_name: str = ""
    level_1_moves: int = 0
    level_2_moves: int = 0
    tactics_games: int = 0
    model_games: int = 0
    motives_games: int = 0
    intro_games_saved: int = 0
    intro_games_skipped: int = 0
    ignored_games: int = 0
    embedded_puzzles: int = 0
    embedded_models: int = 0
    embedded_intros: int = 0
    original_pgns_archived: int = 0
    parsing_warnings: List[str] = field(default_factory=list)

_EXIT_MARKER = object()

_RE_MALFORMED_OPEN = re.compile(r'\{\s*\(\s*\}\s*\{\s*')
_RE_MALFORMED_CLOSE = re.compile(r'\{\s*\)\s*\}\s*\{\s*')
_RE_WHITE_NUM = re.compile(r'^\d+\.(?!\.)')
_RE_WHITE_NUM_ONLY = re.compile(r'^\d+\.(?!\.)$')
_RE_M_WHITE = re.compile(r'^\d+\.(?!\.)\s*([A-Za-z0-9\-+=]+)')
_RE_M_BLACK = re.compile(r'^\d+\.\.\.\s*([A-Za-z0-9\-+=]+)')
_RE_COVERED_PHRASE = re.compile(r'(?i)\b(is covered via|is covered in|is covered by|move order\b|will transpose\b)')
_RE_WS = re.compile(r'\s+')

_RE_VAR_OPEN_PAREN = re.compile(r"\s*\(\s*")
_RE_VAR_CLOSE_PAREN = re.compile(r"\s*\)\s*")
_RE_VAR_COMMA = re.compile(r"\s*,\s*")
_RE_VAR_DOT = re.compile(r"\s*\.\s*")
_RE_VAR_ELLIPSIS = re.compile(r"\.\s*\.\s*\.")


def _board_fen4(board: chess.Board) -> str:
    return " ".join(board.fen().split(" ", 4)[:4])


def _extract_last_two_tokens_before(text: str, end_idx: int) -> Tuple[str, str]:
    """Scans backwards from end_idx in O(1) amortized time to find the last 2 mainline tokens."""
    j = end_idx - 1

    def _skip_brace_backward(pos: int) -> int:
        # Matches regex \{[^{}]*\} backwards
        k = pos - 1
        while k >= 0:
            ch = text[k]
            if ch == '{':
                return k - 1
            if ch == '}':
                return pos
            k -= 1
        return pos

    def _skip_ws_and_braces(pos: int) -> int:
        while pos >= 0:
            if text[pos].isspace():
                pos -= 1
            elif text[pos] == '}':
                nxt = _skip_brace_backward(pos)
                if nxt == pos:
                    break
                pos = nxt
            else:
                break
        return pos

    # Skip any balanced (...) groups right before end_idx
    j = _skip_ws_and_braces(j)
    while j >= 0 and text[j] == ')':
        p_depth = 1
        p_idx = j - 1
        while p_idx >= 0 and p_depth > 0:
            ch = text[p_idx]
            if ch == '}':
                nxt = _skip_brace_backward(p_idx)
                if nxt != p_idx:
                    p_idx = nxt
                    continue
            elif ch == ')':
                p_depth += 1
            elif ch == '(':
                p_depth -= 1
            p_idx -= 1
        if p_depth != 0:
            return "", ""
        j = _skip_ws_and_braces(p_idx)

    # Read up to 2 whitespace-delimited tokens backwards (ignoring {...} blocks)
    tokens_rev = []
    cur_chars = []
    while j >= 0:
        ch = text[j]
        if ch == '}':
            nxt = _skip_brace_backward(j)
            if nxt != j:
                j = nxt
                continue
        if ch.isspace():
            if cur_chars:
                tokens_rev.append("".join(reversed(cur_chars)))
                cur_chars.clear()
                if len(tokens_rev) == 2:
                    break
            j -= 1
        else:
            cur_chars.append(ch)
            j -= 1

    if cur_chars and len(tokens_rev) < 2:
        tokens_rev.append("".join(reversed(cur_chars)))

    if not tokens_rev:
        return "", ""
    if len(tokens_rev) == 1:
        return "", tokens_rev[0]
    return tokens_rev[1], tokens_rev[0]


def sanitize_comment_variations(text: str) -> str:
    """
    Sanitizes commentary notes wrapped in parentheses that are not valid chess variations:
    1. Parenthesized blocks starting with comments: `({Kamsky's approach...} 4...O-O)`.
    2. Explanatory cross-references and notes formatted with parentheses, such as:
       `(6.O-O {is covered via})`, `(5.O-O {in White's remaining bits...})`, `(4.O-O {.})`.
    3. Mismatched branches where White move numbers (e.g. `6.O-O`) directly follow Black's moves,
       or Black move numbers (`10...O-O`) directly follow White's moves.
    4. Malformed comment artifacts like `{(})` or `{)}`.
    
    Converting these textual notes into standard comment blocks `{ (...) }` safely preserves
    all author explanations while allowing python-chess to parse the full mainline to completion.
    """
    if '(' not in text:
        return text

    # Clean malformed comment artifacts from Chessable exports like {(}) or {)}
    if '{' in text:
        text = _RE_MALFORMED_OPEN.sub('{ ', text)
        text = _RE_MALFORMED_CLOSE.sub('{ ', text)

    result = []
    i = 0
    n = len(text)
    in_curly = False

    while i < n:
        c = text[i]
        if c == '{':
            in_curly = True
            result.append(c)
            i += 1
            continue
        elif c == '}':
            in_curly = False
            result.append(c)
            i += 1
            continue

        # ONLY process '(' if we are outside of curly braces {...}
        if not in_curly and c == '(' and i + 1 < n:
            depth = 1
            k = i + 1
            in_brace = False
            while k < n and depth > 0:
                tk = text[k]
                if tk == '{':
                    in_brace = True
                elif tk == '}':
                    in_brace = False
                elif not in_brace:
                    if tk == '(':
                        depth += 1
                    elif tk == ')':
                        depth -= 1
                k += 1

            if depth == 0:
                chunk = text[i+1:k-1].strip()

                prev_tok, last_tok = _extract_last_two_tokens_before(text, i)

                is_after_white_move = False
                is_after_black_move = False
                if last_tok:
                    if _RE_WHITE_NUM.match(last_tok):
                        is_after_white_move = True
                    elif prev_tok and _RE_WHITE_NUM_ONLY.match(prev_tok):
                        is_after_white_move = True
                    else:
                        is_after_black_move = True

                is_comment_start = chunk.startswith('{')
                m_white = _RE_M_WHITE.match(chunk)
                m_black = _RE_M_BLACK.match(chunk)

                convert_to_comment = False
                if is_comment_start:
                    convert_to_comment = True
                elif m_white and is_after_black_move:
                    convert_to_comment = True
                elif m_black and is_after_white_move:
                    convert_to_comment = True
                elif _RE_COVERED_PHRASE.search(chunk):
                    convert_to_comment = True

                if convert_to_comment:
                    clean = chunk.replace('{', ' ').replace('}', ' ')
                    clean = _RE_WS.sub(' ', clean).strip()
                    clean = clean_outer_parentheses_from_text(clean)
                    result.append(f" {{ {clean} }} ")
                    i = k
                    continue

        result.append(c)
        i += 1

    return "".join(result)

class SanitizedPGNReader:
    """
    Wrapper around a file object to:
    1. Strip empty [FEN ""] tags that crash python-chess.
    2. Normalize header lines with leading whitespace (e.g. ' [ChessableColor "black"]')
       which would otherwise cause python-chess to prematurely terminate the header block
       and split games into an empty header dummy game and a headerless move game.
    3. Sanitize commentary notes in parentheses starting with braces `({comment...})`
       to prevent python-chess IllegalMoveError aborts.
    """
    def __init__(self, fp):
        self.fp = fp
    
    def readline(self):
        line = self.fp.readline()
        if not line:
            return line
        s = line.strip()
        if s.startswith('[FEN ""') or s.startswith("[FEN ''") or s == '[FEN]':
            return "\n"
        if line.startswith((' ', '\t')) and line.lstrip().startswith('['):
            return line.lstrip()
        if '(' in line:
            line = sanitize_comment_variations(line)
        return line
        
    def tell(self):
        return self.fp.tell()

def sanitize_repertoire_name(name: str) -> str:
    """Sanitizes a course name so it is valid for filesystem directory and DB names."""
    name = name.replace(":", " - ")
    for ch in r'\/*?"<>|':
        name = name.replace(ch, "")
    return re.sub(r'\s+', ' ', name).strip()

GENERIC_EVENT_NAMES = {
    "?", "untitled", "default chapter", "annotated game", "chess position trainer",
    "rated blitz game", "rated classical game", "rated rapid game", "rated correspondence game",
    "casual blitz game", "casual classical game", "casual rapid game", "casual correspondence game",
    "live chess", "let's play!", "chess.com", "fide world championship",
    "white repertoire", "black repertoire", "model games", "typical motives", "tactics",
    "game", "partie", "training", "exercises", "puzzle", "puzzles"
}

def extract_event_name_from_pgn(pgn_path: str) -> Optional[str]:
    """
    Reads the first game's 'Event' tag from a PGN file using fast header parsing.
    Returns the event name if it's a descriptive course title, or None if missing,
    too short, or a generic placeholder.
    """
    if not pgn_path or not os.path.isfile(pgn_path):
        return None
    try:
        with open(pgn_path, "r", encoding="utf-8", errors="replace") as fp:
            headers = chess.pgn.read_headers(fp)
            if not headers:
                return None
            event = headers.get("Event", "").strip()
            if not event or event == "?":
                return None
            if event.lower() in GENERIC_EVENT_NAMES:
                return None
            if len(event) < 3 or event.isdigit():
                return None
            if re.match(r'^(chapter|kapitel)\s*\d+\b', event.strip(), re.IGNORECASE):
                return None
            return event
    except Exception as e:
        logger.debug(f"Failed to extract Event header from {pgn_path}: {e}")
        return None

def clean_suggested_name(name: str) -> str:
    """
    Cleans up a suggested course name by:
    - Converting downloader apostrophe patterns like '_s_' or '-s-' into "'s"
    - Converting underscores '_' into spaces ' '
    - Stripping trailing part designations (e.g. Part 1, Part 2, Vol 1)
    - Sanitizing invalid filesystem characters
    """
    if not name:
        return ""
    # Convert downloader patterns: Gawain_s_1_e4_e5 -> Gawain's_1_e4_e5, Peter-s-French -> Peter's-French
    name = re.sub(r'([A-Za-z0-9])[_-]s(?=[^A-Za-z0-9]|$)', r"\1's", name)
    # Replace underscores with spaces
    name = name.replace("_", " ")
    # Strip trailing part designations: "- Part 1", "Part 2", "- Part", "Vol 1", etc.
    name = re.sub(r'[\s\-–—]+(Part|Teil|Volume|Vol)(\b|\s*\d+.*)$', '', name, flags=re.IGNORECASE).rstrip(" -_–—")
    return sanitize_repertoire_name(name)

def suggest_course_name_from_paths(paths: List[str]) -> str:
    """
    Derives a clean repertoire name, preferring the PGN's [Event] tag if available and descriptive,
    otherwise deriving and cleaning the name from file paths (stripping Part 1 / Part 2 suffixes
    and replacing downloader underscores with proper spaces and apostrophes).
    """
    if not paths:
        return "New Course"

    # 1. Try to extract clean course title from PGN Event headers
    event_names = []
    for p in paths:
        if os.path.isfile(p):
            ev = extract_event_name_from_pgn(p)
            if ev:
                event_names.append(ev)

    if event_names and len(event_names) == len(paths):
        if len(event_names) == 1:
            name = event_names[0]
            name = re.sub(r'[\s\-–—]+(Part|Teil|Volume|Vol)(\b|\s*\d+.*)$', '', name, flags=re.IGNORECASE).rstrip(" -_–—")
            return sanitize_repertoire_name(name)
        else:
            common = os.path.commonprefix(event_names).rstrip(" -_–—:")
            if len(common) >= 4:
                name = re.sub(r'[\s\-–—]+(Part|Teil|Volume|Vol)(\b|\s*\d+.*)$', '', common, flags=re.IGNORECASE).rstrip(" -_–—")
                return sanitize_repertoire_name(name)

    # 2. Fall back to filenames
    names = [os.path.splitext(os.path.basename(p))[0] for p in paths]
    if len(names) == 1:
        name = names[0]
    else:
        name = os.path.commonprefix(names).rstrip(" -_–—")
        if len(name) < 4:
            name = names[0]
    return clean_suggested_name(name)

INTRO_KEYWORDS = (
    r'(introduction|einleitung|overview|überblick|ueberblick|about the author|preface|vorwort|'
    r'informational|informationen|information|infos|info|intro|'
    r'instructions|instruction|anleitungen|anleitung|hinweise|hinweis|guidelines|guide|leitfaden)'
)

def classify_chapter(name: str) -> str:
    """
    Classifies a chapter/section name into:
    - 'level_1' (Quickstarter / Basics)
    - 'level_2' (Deep Theory / Main)
    - 'motives' (Typical Motives / Ideas)
    - 'tactics' (Training exercises, Tactics, Drills)
    - 'model' (Model Games, Reference Games)
    - 'intro' (Introductions, Overviews)
    """
    n = name.strip().lower()

    # 1. Quickstarter / Schnellstarter takes precedence
    if re.search(r'(quickstarter|schnellstarter)', n):
        return CATEGORY_LEVEL_1

    # 2. Introduction / Einleitung / Overview / Info / Instructions / Guide
    if "[%info]" in n or "[info]" in n:
        return CATEGORY_INTRO
    if re.search(rf'\b{INTRO_KEYWORDS}\b', n, re.IGNORECASE):
        return CATEGORY_INTRO
    if re.search(r'^\s*(info\b|intro\b|guide\b|anleitung\b|hinweis\b|instruction\b)', n, re.IGNORECASE):
        return CATEGORY_INTRO

    # 3. Motives / Typische Motive
    if re.search(r'(typical motive|typische motive|motives|motive|typical ideas|themes)', n):
        return CATEGORY_MOTIVES

    # 4. Tactics / Puzzles / Exercises
    if re.search(r'(training exercise|tactics|taktik|puzzle|tactical|drills)', n):
        return CATEGORY_TACTICS

    # 5. Model / Reference Games
    if re.search(r'(model game|reference game|musterpartie|example game)', n):
        return CATEGORY_MODEL

    # 6. Default to Level 2 (Deep Theory)
    return CATEGORY_LEVEL_2

def is_white_info(headers: Any) -> bool:
    """Checks whether the White header starts with 'info' (e.g. 'Info | ...', 'Info: ...', 'Info ...')."""
    if not hasattr(headers, "get"):
        return False
    white = headers.get("White", "").strip()
    return bool(re.match(r'^(info\s*\||info\b|\[%info\]|\[info\])', white, re.IGNORECASE))

def is_header_intro(headers: Any) -> bool:
    """Checks whether PGN headers represent an individual introduction or informational game."""
    if not hasattr(headers, "get"):
        return False
    white = headers.get("White", "").strip()
    black = headers.get("Black", "").strip()
    event = headers.get("Event", "").strip()
    annotator = headers.get("Annotator", "").strip()
    
    # Quickstarter is Level 1, never an intro
    if re.search(r'(?i)\b(quickstarter|schnellstarter)\b', black) or re.search(r'(?i)\b(quickstarter|schnellstarter)\b', event):
        # Unless the white line explicitly starts with an info tag
        if not is_white_info(headers):
            return False

    # 1. White tag starts with info marker
    if is_white_info(headers):
        return True

    # 2. Check [%info] or [info] tags in headers
    for h_val in (white, black, event, annotator):
        if not h_val:
            continue
        h_lower = h_val.lower()
        if "[%info]" in h_lower or "[info]" in h_lower:
            return True

    # 3. For White tag specifically: intro keywords or descriptive instruction text
    intro_keywords = rf'(?i)\b{INTRO_KEYWORDS}\b'
    if re.search(intro_keywords, white):
        return True
    if re.search(r'(?i)^\s*(\[%info\]|\[info\]|info\b|intro\b|introduction\b|einleitung\b|overview\b|information\b|instruction\b|anleitung\b|hinweis\b|guide\b|leitfaden\b)', white):
        return True

    return False

def is_header_puzzle(headers: Any) -> bool:
    """Checks whether PGN headers represent a puzzle or tactical exercise."""
    fen = headers.get("FEN", "").strip() if hasattr(headers, "get") else ""
    if fen and fen != chess.STARTING_FEN and fen != "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1":
        return True
    white = headers.get("White", "").strip() if hasattr(headers, "get") else ""
    event = headers.get("Event", "").strip() if hasattr(headers, "get") else ""
    puzzle_keywords = r'(?i)\b(puzzle|training exercise|exercise|tactic|tactics|taktik|taktikaufgabe|drill|find the|attacking plan|trapping plan|fork tactic)\b'
    if re.search(puzzle_keywords, white) or re.search(puzzle_keywords, event):
        return True
    return False

def is_header_model(headers: Any) -> bool:
    """Checks whether PGN headers represent an individual model/reference game."""
    white = headers.get("White", "").strip() if hasattr(headers, "get") else ""
    model_keywords = r'(?i)\b(model game|reference game|musterpartie|example game)\b'
    if re.search(model_keywords, white):
        return True
    return False

def resolve_game_target(
    game_id: int,
    ch_target: str,
    game_targets: Optional[Dict[int, str]] = None,
    is_puzzle: bool = False,
    is_model: bool = False,
    is_intro: bool = False,
) -> str:
    """
    Resolves the effective target category for a game given chapter and line configuration:
    1. Explicit line-level override (game_targets) takes absolute precedence.
    2. Ignored chapter (CATEGORY_IGNORE) ignores all non-overridden games.
    3. Puzzles / tactics exercises route to CATEGORY_TACTICS (unless chapter ignored).
    4. Specialized chapter targets (TACTICS, MODEL, INTRO, MOTIVES) take precedence.
    5. Main repertoire chapters (LEVEL_1 or LEVEL_2) extract embedded model games
       and embedded intro lines into their respective categories.
    6. Otherwise routes to the chapter target (e.g. LEVEL_1, LEVEL_2).
    """
    if game_targets and game_id in game_targets:
        return game_targets[game_id]

    if ch_target == CATEGORY_IGNORE:
        return CATEGORY_IGNORE

    if is_puzzle:
        return CATEGORY_TACTICS

    if ch_target in (CATEGORY_TACTICS, CATEGORY_MODEL, CATEGORY_INTRO, CATEGORY_MOTIVES):
        return ch_target

    if is_model:
        return CATEGORY_MODEL
    if is_intro:
        return CATEGORY_INTRO

    return ch_target

def is_game_intro(game: chess.pgn.Game) -> bool:
    """
    Checks whether a specific individual game is an introduction or informational text,
    even if it appears inside a regular opening chapter (e.g. starting with [%info] or matching intro keywords).
    """
    # 1. Header checks (including White tag, Event, Section, etc.)
    if is_header_intro(game.headers):
        return True

    # 2. Check root comment (before move 1)
    first_comment = (game.comment or "").strip()
    if first_comment:
        f_lower = first_comment.lower()
        if "[%info]" in f_lower or "[info]" in f_lower:
            return True
        if re.search(rf'(?i)^\s*(\[%info\]?|\[info\]?|{INTRO_KEYWORDS})', first_comment):
            return True

    # 3. Check first move comment (e.g. 1. e4 { [%info] ... })
    if game.variations:
        first_node = game.variations[0]
        node_comment = (first_node.comment or "").strip()
        if node_comment:
            n_lower = node_comment.lower()
            if "[%info]" in n_lower or "[info]" in n_lower:
                return True
            if re.search(rf'(?i)^\s*(\[%info\]?|\[info\]?|{INTRO_KEYWORDS})', node_comment):
                return True

    # 4. Check text-only games (0 moves with comment)
    if not game.variations and first_comment:
        return True

    return False

def is_game_puzzle(game: chess.pgn.Game) -> bool:
    """
    Checks whether a specific individual game is a puzzle/exercise,
    even if it appears inside a regular opening chapter.
    """
    if is_header_puzzle(game.headers):
        return True

    # Check starting comment on root node
    first_comment = game.comment or ""
    if first_comment and re.search(r'(?i)\b(white to play|black to play|find the (best|winning|crushing|tactic)|to play and win)\b', first_comment):
        return True

    return False

def format_variation_tree_as_text(var_node: chess.pgn.GameNode, board: chess.Board) -> str:
    """
    Recursively serializes a PGN variation tree into readable chess notation text,
    including starting comments, move numbers, SAN moves, NAGs, comments, and nested sub-variations.
    """
    parts = []
    curr = var_node
    b = board.copy()
    has_any_comment = False

    while curr is not None:
        if curr.starting_comment:
            sc = curr.starting_comment.strip()
            if sc:
                has_any_comment = True
                parts.append(sc)

        move_num = b.fullmove_number
        is_white = b.turn == chess.WHITE
        if is_white:
            prefix = f"{move_num}."
        else:
            if not parts or parts[-1].endswith(".") or parts[-1].endswith("}") or parts[-1].endswith("(") or curr == var_node:
                prefix = f"{move_num}..."
            else:
                prefix = ""

        try:
            san = b.san(curr.move)
        except Exception:
            san = curr.san()
        move_str = f"{prefix} {san}".strip()
        parts.append(move_str)

        try:
            b.push(curr.move)
        except Exception:
            break

        if curr.comment:
            c = curr.comment.strip()
            if c:
                has_any_comment = True
                parts.append(c)

        if len(curr.variations) > 1:
            for sub_v in curr.variations[1:]:
                nested_text = format_variation_tree_as_text(sub_v, b)
                if nested_text:
                    has_any_comment = True
                    parts.append(f"({nested_text})")

        curr = curr.variations[0] if curr.variations else None

    text = " ".join(parts)
    if not has_any_comment and text:
        text = f"({text})"

    text = _RE_VAR_OPEN_PAREN.sub(" ( ", text)
    text = _RE_VAR_CLOSE_PAREN.sub(" ) ", text)
    text = _RE_VAR_COMMA.sub(", ", text)
    text = _RE_VAR_DOT.sub(". ", text)
    text = _RE_VAR_ELLIPSIS.sub("...", text)
    text = _RE_WS.sub(" ", text).strip()
    return text

def is_game_model(game: chess.pgn.Game) -> bool:
    """Checks whether a specific game is a model/reference game."""
    return is_header_model(game.headers)

def detect_course_side(pgn_path: str, default: str = "w") -> str:
    """
    Infers whether the course is for White ('w') or Black ('b')
    using filename and opening heuristics.
    """
    fname = os.path.basename(pgn_path).lower()
    
    if "for black" in fname or "fuer schwarz" in fname or "für schwarz" in fname:
        return "b"
    if "for white" in fname or "fuer weiss" in fname or "für weiß" in fname:
        return "w"
        
    black_openings = [
        "grünfeld", "grunfeld", "french", "französisch", "caro-kann", "sicilian", "sizilianisch", 
        "benko", "tarrasch", "king's indian", "königsindisch", "nimzo", "slav", "slawisch", "pirc", "dragon"
    ]
    
    if "1.e4 e5" in fname or "1.d4 d5" in fname:
        return "b"
        
    if re.search(r'1\.[ed]4\b', fname) and not re.search(r'1\.[ed]4\s+[ed]5', fname):
        return "w"
        
    for bo in black_openings:
        if bo in fname:
            return "b"
            
    return default

def find_cover_image(folder_path: str) -> Optional[str]:
    """Finds a cover image (cover.png, cover.jpg, etc.) in the given directory."""
    if not os.path.isdir(folder_path):
        return None
    for f in os.listdir(folder_path):
        f_lower = f.lower()
        if f_lower.startswith("cover.") and f_lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
            return os.path.join(folder_path, f)
    return None

def analyze_course_pgns(
    pgn_paths: List[str],
    progress_callback: Optional[Callable[[int, int], None]] = None
) -> CourseAnalysisResult:
    """
    Scans one or multiple PGN files to detect chapters, games, suggested name, color,
    and classifies every chapter and game into its default target.
    Optional progress_callback receives (games_scanned, total_files).
    """
    if not pgn_paths:
        raise ValueError("No PGN files provided.")

    valid_paths = [p for p in pgn_paths if os.path.exists(p)]
    if not valid_paths:
        raise FileNotFoundError(f"None of the PGN files exist: {pgn_paths}")

    suggested_repo_name = suggest_course_name_from_paths(valid_paths)
    suggested_color = detect_course_side(valid_paths[0])

    cover_image_path = None
    for p in valid_paths:
        cov = find_cover_image(os.path.dirname(p))
        if cov:
            cover_image_path = cov
            break

    chapters_dict: Dict[str, CourseChapterInfo] = {}
    total_games = 0
    all_parsing_warnings = []

    for p in valid_paths:
        with open(p, "r", encoding="utf-8", errors="replace") as fp:
            reader = SanitizedPGNReader(fp)
            while True:
                game = chess.pgn.read_game(reader)
                if game is None:
                    break
                game_idx = total_games
                total_games += 1
                if progress_callback and (total_games == 1 or total_games % 25 == 0):
                    progress_callback(total_games, len(valid_paths))
                headers = game.headers
                chapter_name = headers.get("Black", "").strip() or headers.get("Event", "Default Chapter").strip()
                white_title = headers.get("White", "").strip() or f"Line {total_games}"
                eco = headers.get("ECO", "").strip()
                fen = headers.get("FEN", "").strip()

                is_puz = is_game_puzzle(game)
                is_mod = is_game_model(game)
                is_intr = is_game_intro(game)

                # Capture parser errors/ambiguities reported by python-chess
                game_errors = []
                if game.errors:
                    for err in game.errors:
                        err_str = str(err)
                        game_errors.append(err_str)
                        all_parsing_warnings.append(f"{chapter_name}: '{white_title}' – {err_str}")

                if chapter_name not in chapters_dict:
                    category = classify_chapter(chapter_name)
                    chapters_dict[chapter_name] = CourseChapterInfo(
                        name=chapter_name,
                        game_count=0,
                        sample_titles=[],
                        target_type=category,
                        games=[]
                    )
                
                info = chapters_dict[chapter_name]
                info.game_count += 1
                if len(info.sample_titles) < 3 and white_title:
                    info.sample_titles.append(white_title)

                # Resolve individual game target using unified resolution
                game_target = resolve_game_target(
                    game_id=game_idx,
                    ch_target=info.target_type,
                    game_targets=None,
                    is_puzzle=is_puz,
                    is_model=is_mod,
                    is_intro=is_intr
                )
                if is_puz and info.target_type != CATEGORY_TACTICS:
                    info.embedded_puzzles += 1
                if is_mod and info.target_type != CATEGORY_MODEL:
                    info.embedded_models += 1
                if is_intr and info.target_type != CATEGORY_INTRO:
                    info.embedded_intros += 1

                game_info = CourseGameInfo(
                    game_id=game_idx,
                    file_path=p,
                    title=white_title,
                    chapter_name=chapter_name,
                    eco=eco,
                    fen=fen,
                    is_puzzle=is_puz,
                    is_model=is_mod,
                    is_intro=is_intr,
                    target_type=game_target,
                    parsing_errors=game_errors
                )
                info.games.append(game_info)

    if progress_callback:
        progress_callback(total_games, len(valid_paths))

    # Sort chapters: Quickstarter first, then main chapters, motives, tactics, model, intro, ignore
    order_map = {
        CATEGORY_LEVEL_1: 0,
        CATEGORY_LEVEL_2: 1,
        CATEGORY_MOTIVES: 2,
        CATEGORY_TACTICS: 3,
        CATEGORY_MODEL: 4,
        CATEGORY_INTRO: 5,
        CATEGORY_IGNORE: 6
    }
    sorted_chapters = sorted(chapters_dict.values(), key=lambda c: (order_map.get(c.target_type, 9), natural_sort_key(c.name)))

    category_counts = {
        CATEGORY_LEVEL_1: 0,
        CATEGORY_LEVEL_2: 0,
        CATEGORY_MOTIVES: 0,
        CATEGORY_TACTICS: 0,
        CATEGORY_MODEL: 0,
        CATEGORY_INTRO: 0,
        CATEGORY_IGNORE: 0,
    }
    for c in sorted_chapters:
        for g in c.games:
            category_counts[g.target_type] = category_counts.get(g.target_type, 0) + 1

    suggested_elo = "high"
    combined_text = (suggested_repo_name + " " + " ".join(valid_paths)).lower()
    if re.search(r'\b(master|masters|gm|grandmaster)\b', combined_text):
        suggested_elo = "masters"
    elif re.search(r'\b(club|verein)\b', combined_text):
        suggested_elo = "mid"
    elif re.search(r'\b(hobby|beginner|anf[äa]nger|starter)\b', combined_text):
        suggested_elo = "low"

    return CourseAnalysisResult(
        pgn_paths=valid_paths,
        suggested_repo_name=suggested_repo_name,
        suggested_color=suggested_color,
        suggested_elo=suggested_elo,
        total_games=total_games,
        chapters=sorted_chapters,
        category_counts=category_counts,
        cover_image_path=cover_image_path,
        parsing_warnings=all_parsing_warnings
    )

def analyze_course_pgn(pgn_path: str) -> CourseAnalysisResult:
    """Convenience wrapper for analyzing a single PGN file."""
    return analyze_course_pgns([pgn_path])

def execute_course_import(
    plan: CourseImportPlan, 
    progress_callback: Optional[Callable[[int, str], None]] = None
) -> CourseImportResult:
    """
    Executes the full automated course import across one or multiple PGN files:
    1. Sets up the repertoire folder, database, default levels, and assets.
    2. Copies cover image if available.
    3. Streams through PGN games:
       - Individual puzzles / Tactics chapters -> Tactics/Tactics.pgn
       - Individual model games / Reference chapters -> Model Games.pgn
       - Level 1 & Level 2 -> SQLite positions & moves with appropriate levels
       - Intro -> Skipped
    4. Performs bulk database saves and health check.
    """
    repo_name = plan.repo_name.strip()
    if not repo_name:
        return CourseImportResult(success=False, message="Repertoire name cannot be empty.")

    paths_to_import = plan.pgn_paths or ([plan.pgn_path] if plan.pgn_path else [])
    paths_to_import = [p for p in paths_to_import if os.path.exists(p)]
    if not paths_to_import:
        return CourseImportResult(success=False, message="No valid PGN files to import.")

    db_path = get_repertoire_db_path(repo_name)
    repo_dir = os.path.dirname(db_path)
    is_new_db = not os.path.exists(db_path)

    # Safety backup if updating an existing repertoire
    if not is_new_db:
        try:
            from opening_fenix.core.services.backup_service import create_repertoire_backup
            create_repertoire_backup(repo_name, trigger_type="pre_course_import_safety")
        except Exception:
            pass

    if progress_callback:
        progress_callback(5, tr_ui("course_import.status_preparing", "Vorbereitung und Datenbank initialisieren..."))

    # 1. Initialize repertoire folder & default assets
    initialize_repertoire_assets(repo_dir)

    # 2. Copy cover image if present
    if plan.cover_image_path and os.path.exists(plan.cover_image_path):
        try:
            ext = os.path.splitext(plan.cover_image_path)[1].lower() or ".png"
            target_cover = os.path.join(repo_dir, f"cover{ext}")
            if not os.path.exists(target_cover):
                shutil.copy2(plan.cover_image_path, target_cover)
                logger.info(f"CourseImport: Copied cover image to {target_cover}")
        except Exception as e:
            logger.warning(f"CourseImport: Could not copy cover image: {e}")

    # 2b. Archive original PGNs in 'Original PGNs' subfolder if requested
    original_pgns_archived = 0
    if plan.archive_original_pgns and paths_to_import:
        orig_dir = os.path.join(repo_dir, "Original PGNs")
        os.makedirs(orig_dir, exist_ok=True)
        for src_path in paths_to_import:
            if not src_path or not os.path.exists(src_path):
                continue
            src_abs = os.path.abspath(src_path)
            dest_file = os.path.join(orig_dir, os.path.basename(src_path))
            dest_abs = os.path.abspath(dest_file)
            if src_abs != dest_abs:
                try:
                    shutil.copy2(src_abs, dest_abs)
                    original_pgns_archived += 1
                    logger.info(f"CourseImport: Copied original PGN to {dest_abs}")
                except Exception as e:
                    logger.warning(f"CourseImport: Could not archive original PGN {src_path}: {e}")

    # 3. Setup Database and Metadata
    db = DatabaseManager(db_path)
    session = db.get_session()

    tactics_dir = os.path.join(repo_dir, "Tactics")
    os.makedirs(tactics_dir, exist_ok=True)
    tactics_pgn_path = os.path.join(tactics_dir, "Tactics.pgn")
    model_pgn_path = os.path.join(repo_dir, "Model Games.pgn")
    motives_pgn_path = os.path.join(repo_dir, "Typical Motives.pgn")
    intro_pgn_path = os.path.join(repo_dir, "Introductions from pgn import.pgn")

    tactics_games_count = 0
    model_games_count = 0
    motives_games_count = 0
    intro_games_saved = 0
    ignored_games_count = 0
    level_1_moves_count = 0
    level_2_moves_count = 0
    embedded_puzzles_count = 0
    embedded_models_count = 0
    embedded_intros_count = 0

    try:
        chosen_elo = plan.elo or "high"
        if is_new_db:
            start_board = chess.Board()
            start_fen = " ".join(start_board.fen().split(" ")[:4])
            if not session.query(Position).filter_by(fen=start_fen).first():
                session.add(Position(fen=start_fen))
            set_meta(session, "name", repo_name)
            set_meta(session, "repertoire_display_name", repo_name)
            set_meta(session, "color", plan.side)
            set_meta(session, "comment_language", plan.target_lang)
            set_meta(session, "elo", chosen_elo)
            set_meta(session, "lichess_elo", chosen_elo)
            session.commit()
        else:
            set_meta(session, "elo", chosen_elo)
            set_meta(session, "lichess_elo", chosen_elo)
            session.commit()

        # Ensure default 3 levels exist
        lang = plan.target_lang if plan.target_lang and plan.target_lang != "auto" else "de"
        lvl_names = {
            "de": ["Grundlagen", "Tiefe Theorie", "Nachschlagewerk und Erklärungen"],
            "en": ["Basics", "Deep Theory", "Reference and Explanations"]
        }.get(lang, ["Grundlagen", "Tiefe Theorie", "Nachschlagewerk und Erklärungen"])

        for order, name in enumerate(lvl_names, 1):
            if not session.query(RepertoireLevel).filter_by(order=order).first():
                session.add(RepertoireLevel(name=name, order=order, target_elo=1500))
        session.commit()

        # 4. Cache positions and moves for bulk loading
        pos_cache = {p.fen: p.id for p in session.query(Position.fen, Position.id).all()}
        move_cache = {(m.from_position_id, m.uci): (m.id, m.nag) for m in session.query(Move.from_position_id, Move.uci, Move.id, Move.nag).all()}
        existing_rm_rows = session.query(RepertoireMove.id, RepertoireMove.move_id, RepertoireMove.level).all()
        rep_move_cache = {rm.move_id: rm.level for rm in existing_rm_rows}
        rep_move_id_by_move_id = {rm.move_id: rm.id for rm in existing_rm_rows}

        max_pos_id = max(pos_cache.values()) if pos_cache else 0
        max_move_id = max(m_id for m_id, _ in move_cache.values()) if move_cache else 0

        new_positions_to_insert = {}
        new_moves_to_insert = []
        new_moves_by_id = {}
        new_rep_moves_to_insert = []
        new_rep_moves_by_move_id = {}
        rep_moves_to_update_level = {}
        moves_to_update_nag = {}
        comments_to_append = {}

        tactics_buffer = io.StringIO()
        model_buffer = io.StringIO()
        motives_buffer = io.StringIO()
        intro_buffer = io.StringIO()

        total_bytes = sum(os.path.getsize(p) for p in paths_to_import)
        processed_bytes = 0
        game_idx = 0
        import_parsing_warnings = []
        last_pct = -1
        c_lang = plan.target_lang if plan.target_lang and plan.target_lang != "auto" else "de"

        if progress_callback:
            progress_callback(15, tr_ui("course_import.status_processing_games", "Verarbeite Partien, Varianten und Puzzles..."))

        # 5. Fast Streaming Pass over all PGN files
        for p_idx, pgn_file in enumerate(paths_to_import):
            file_size = os.path.getsize(pgn_file)
            with open(pgn_file, "r", encoding="utf-8", errors="replace") as fp:
                reader = SanitizedPGNReader(fp)

                while True:
                    game = chess.pgn.read_game(reader)
                    if game is None:
                        break
                    
                    cur_game_id = game_idx
                    game_idx += 1
                    if progress_callback and total_bytes > 0 and game_idx % 20 == 0:
                        cur_tell = processed_bytes + reader.tell()
                        pct = min(80, 15 + int((cur_tell / total_bytes) * 65))
                        if pct != last_pct:
                            last_pct = pct
                            progress_callback(pct, tr_ui("course_import.status_importing_pct", "Importiere Partie {idx}...", idx=game_idx))

                    # Identify chapter & default target
                    ch_name = game.headers.get("Black", "").strip() or game.headers.get("Event", "").strip()
                    white_title = game.headers.get("White", "").strip() or f"Line {game_idx}"

                    if game.errors:
                        for err in game.errors:
                            err_str = str(err)
                            import_parsing_warnings.append(f"{ch_name}: '{white_title}' – {err_str}")

                    ch_target = plan.chapter_targets.get(ch_name, classify_chapter(ch_name))

                    # Resolve effective target: unified resolution logic
                    target = resolve_game_target(
                        game_id=cur_game_id,
                        ch_target=ch_target,
                        game_targets=plan.game_targets,
                        is_puzzle=is_game_puzzle(game),
                        is_model=is_game_model(game),
                        is_intro=is_game_intro(game)
                    )
                    if target == CATEGORY_TACTICS and ch_target != CATEGORY_TACTICS:
                        embedded_puzzles_count += 1
                    elif target == CATEGORY_MODEL and ch_target != CATEGORY_MODEL:
                        embedded_models_count += 1
                    elif target == CATEGORY_INTRO and ch_target != CATEGORY_INTRO:
                        embedded_intros_count += 1

                    # Route according to target
                    if target == CATEGORY_IGNORE:
                        ignored_games_count += 1
                        continue
                    elif target == CATEGORY_INTRO:
                        intro_buffer.write(str(game) + "\n\n")
                        intro_games_saved += 1
                        continue
                    elif target == CATEGORY_MOTIVES:
                        motives_buffer.write(str(game) + "\n\n")
                        motives_games_count += 1
                        continue
                    elif target == CATEGORY_TACTICS:
                        tactics_buffer.write(str(game) + "\n\n")
                        tactics_games_count += 1
                        continue
                    elif target == CATEGORY_MODEL:
                        model_buffer.write(str(game) + "\n\n")
                        model_games_count += 1
                        continue

                    # Must be LEVEL_1 or LEVEL_2
                    level_order = 1 if target == CATEGORY_LEVEL_1 else 2

                    if plan.subvariations_as_comments:
                        board = game.board()
                        cur_fen = _board_fen4(board)
                        for current_node in game.mainline():
                            move = current_node.move
                            from_fen = cur_fen

                            try:
                                move_san = board.san(move)
                            except Exception:
                                try:
                                    move_san = current_node.san()
                                except Exception:
                                    continue

                            sibling_texts = []
                            parent = current_node.parent
                            if parent and len(parent.variations) > 1:
                                for v in parent.variations:
                                    if v != current_node:
                                        sub_text = format_variation_tree_as_text(v, board)
                                        if sub_text:
                                            sibling_texts.append(sub_text)

                            try:
                                board.push(move)
                            except Exception:
                                continue

                            to_fen = _board_fen4(board)
                            cur_fen = to_fen

                            from_pos_id = pos_cache.get(from_fen)
                            if not from_pos_id:
                                max_pos_id += 1
                                from_pos_id = max_pos_id
                                pos_cache[from_fen] = from_pos_id
                                new_positions_to_insert[from_fen] = Position(id=from_pos_id, fen=from_fen)

                            to_pos_id = pos_cache.get(to_fen)
                            if not to_pos_id:
                                max_pos_id += 1
                                to_pos_id = max_pos_id
                                pos_cache[to_fen] = to_pos_id
                                new_positions_to_insert[to_fen] = Position(id=to_pos_id, fen=to_fen)

                            # 1. Mainline node comment
                            combined_node_comment = ""
                            if current_node.starting_comment:
                                combined_node_comment = current_node.starting_comment.strip()
                            if current_node.comment:
                                c = current_node.comment.strip()
                                combined_node_comment = f"{combined_node_comment} {c}".strip() if combined_node_comment else c

                            if combined_node_comment:
                                lst = comments_to_append.setdefault(to_fen, [])
                                if combined_node_comment not in lst:
                                    lst.append(combined_node_comment)

                            # 2. Sibling subvariations on parent
                            if sibling_texts:
                                lst = comments_to_append.setdefault(to_fen, [])
                                for sub_text in sibling_texts:
                                    if sub_text not in lst:
                                        lst.append(sub_text)

                            incoming_nag = next(iter(current_node.nags), 0)
                            uci_str = normalize_castling_uci(move.uci(), move_san)
                            move_entry = move_cache.get((from_pos_id, uci_str))

                            if not move_entry:
                                max_move_id += 1
                                move_id = max_move_id
                                move_cache[(from_pos_id, uci_str)] = (move_id, incoming_nag)
                                new_m = Move(id=move_id, from_position_id=from_pos_id, to_position_id=to_pos_id, uci=uci_str, san=move_san, nag=incoming_nag)
                                new_moves_to_insert.append(new_m)
                                new_moves_by_id[move_id] = new_m
                            else:
                                move_id, existing_nag = move_entry
                                if incoming_nag != 0 and existing_nag != incoming_nag:
                                    move_cache[(from_pos_id, uci_str)] = (move_id, incoming_nag)
                                    if move_id in new_moves_by_id:
                                        new_moves_by_id[move_id].nag = incoming_nag
                                    else:
                                        moves_to_update_nag[move_id] = incoming_nag

                            # Level priority: Level 1 has higher priority than Level 2
                            if move_id not in rep_move_cache:
                                rep_move_cache[move_id] = level_order
                                new_rm = RepertoireMove(move_id=move_id, level=level_order)
                                new_rep_moves_to_insert.append(new_rm)
                                new_rep_moves_by_move_id[move_id] = new_rm
                                if level_order == 1:
                                    level_1_moves_count += 1
                                else:
                                    level_2_moves_count += 1
                            elif level_order < rep_move_cache[move_id]:
                                rep_move_cache[move_id] = level_order
                                if move_id in new_rep_moves_by_move_id:
                                    new_rep_moves_by_move_id[move_id].level = level_order
                                    level_1_moves_count += 1
                                    if level_2_moves_count > 0:
                                        level_2_moves_count -= 1
                                elif move_id in rep_move_id_by_move_id:
                                    rep_moves_to_update_level[rep_move_id_by_move_id[move_id]] = level_order
                                    level_1_moves_count += 1
                                    if level_2_moves_count > 0:
                                        level_2_moves_count -= 1
                    else:
                        # Parse game tree into moves & positions using zero-copy push/pop DFS
                        board = game.board()
                        init_fen = _board_fen4(board)
                        init_pos_id = pos_cache.get(init_fen)
                        if not init_pos_id:
                            max_pos_id += 1
                            init_pos_id = max_pos_id
                            pos_cache[init_fen] = init_pos_id
                            new_positions_to_insert[init_fen] = Position(id=init_pos_id, fen=init_fen)

                        node_stack = [(node, init_pos_id) for node in reversed(game.variations)]

                        while node_stack:
                            item = node_stack.pop()
                            if item is _EXIT_MARKER:
                                board.pop()
                                continue

                            current_node, from_pos_id = item
                            move = current_node.move

                            try:
                                move_san = board.san(move)
                                board.push(move)
                            except Exception:
                                continue

                            to_fen = _board_fen4(board)

                            to_pos_id = pos_cache.get(to_fen)
                            if not to_pos_id:
                                max_pos_id += 1
                                to_pos_id = max_pos_id
                                pos_cache[to_fen] = to_pos_id
                                new_positions_to_insert[to_fen] = Position(id=to_pos_id, fen=to_fen)

                            if current_node.comment:
                                lst = comments_to_append.setdefault(to_fen, [])
                                if current_node.comment not in lst:
                                    lst.append(current_node.comment)

                            incoming_nag = next(iter(current_node.nags), 0)
                            uci_str = normalize_castling_uci(move.uci(), move_san)
                            move_entry = move_cache.get((from_pos_id, uci_str))

                            if not move_entry:
                                max_move_id += 1
                                move_id = max_move_id
                                move_cache[(from_pos_id, uci_str)] = (move_id, incoming_nag)
                                new_m = Move(id=move_id, from_position_id=from_pos_id, to_position_id=to_pos_id, uci=uci_str, san=move_san, nag=incoming_nag)
                                new_moves_to_insert.append(new_m)
                                new_moves_by_id[move_id] = new_m
                            else:
                                move_id, existing_nag = move_entry
                                if incoming_nag != 0 and existing_nag != incoming_nag:
                                    move_cache[(from_pos_id, uci_str)] = (move_id, incoming_nag)
                                    if move_id in new_moves_by_id:
                                        new_moves_by_id[move_id].nag = incoming_nag
                                    else:
                                        moves_to_update_nag[move_id] = incoming_nag

                            # Level priority: Level 1 has higher priority than Level 2
                            if move_id not in rep_move_cache:
                                rep_move_cache[move_id] = level_order
                                new_rm = RepertoireMove(move_id=move_id, level=level_order)
                                new_rep_moves_to_insert.append(new_rm)
                                new_rep_moves_by_move_id[move_id] = new_rm
                                if level_order == 1:
                                    level_1_moves_count += 1
                                else:
                                    level_2_moves_count += 1
                            elif level_order < rep_move_cache[move_id]:
                                rep_move_cache[move_id] = level_order
                                if move_id in new_rep_moves_by_move_id:
                                    new_rep_moves_by_move_id[move_id].level = level_order
                                    level_1_moves_count += 1
                                    if level_2_moves_count > 0:
                                        level_2_moves_count -= 1
                                elif move_id in rep_move_id_by_move_id:
                                    rep_moves_to_update_level[rep_move_id_by_move_id[move_id]] = level_order
                                    level_1_moves_count += 1
                                    if level_2_moves_count > 0:
                                        level_2_moves_count -= 1

                            if current_node.variations:
                                node_stack.append(_EXIT_MARKER)
                                for var in reversed(current_node.variations):
                                    node_stack.append((var, to_pos_id))
                            else:
                                board.pop()

            processed_bytes += file_size

        # 6. Write out extracted assets (Tactics, Model Games, Typical Motives, Introductions)
        if progress_callback:
            progress_callback(82, tr_ui("course_import.status_writing_assets", "Speichere Taktiken und Musterpartien..."))

        if tactics_games_count > 0:
            with open(tactics_pgn_path, "a", encoding="utf-8") as f_tac:
                f_tac.write(tactics_buffer.getvalue())

        if model_games_count > 0:
            with open(model_pgn_path, "a", encoding="utf-8") as f_mod:
                f_mod.write(model_buffer.getvalue())

        if motives_games_count > 0:
            with open(motives_pgn_path, "a", encoding="utf-8") as f_mot:
                f_mot.write(motives_buffer.getvalue())

        if intro_games_saved > 0:
            with open(intro_pgn_path, "a", encoding="utf-8") as f_intro:
                f_intro.write(intro_buffer.getvalue())

        # Pre-populate comments on brand-new positions before bulk insert
        existing_fens_with_comments = []
        if comments_to_append:
            for to_fen, frags in comments_to_append.items():
                if to_fen in new_positions_to_insert:
                    res_comment = ""
                    for frag in frags:
                        res_comment = combine_comments(res_comment, frag, default_lang=c_lang)
                    new_positions_to_insert[to_fen].comment = res_comment
                else:
                    existing_fens_with_comments.append(to_fen)

        # 7. Bulk save objects to SQLite
        if progress_callback:
            progress_callback(88, tr_ui("course_import.status_saving_db", "Speichere Varianten in die Datenbank..."))

        if new_positions_to_insert:
            session.bulk_save_objects(list(new_positions_to_insert.values()))
        if new_moves_to_insert:
            session.bulk_save_objects(new_moves_to_insert)
        if new_rep_moves_to_insert:
            session.bulk_save_objects(new_rep_moves_to_insert)
        if rep_moves_to_update_level:
            session.bulk_update_mappings(
                RepertoireMove,
                [{"id": rm_id, "level": lvl} for rm_id, lvl in rep_moves_to_update_level.items()]
            )
        if moves_to_update_nag:
            session.bulk_update_mappings(
                Move,
                [{"id": m_id, "nag": n} for m_id, n in moves_to_update_nag.items()]
            )

        # 8. Save comments on previously existing positions
        if existing_fens_with_comments:
            for i in range(0, len(existing_fens_with_comments), 900):
                chunk = existing_fens_with_comments[i:i + 900]
                positions = session.query(Position).filter(Position.fen.in_(chunk)).all()
                for pos in positions:
                    res_comment = pos.comment or ""
                    for frag in comments_to_append[pos.fen]:
                        res_comment = combine_comments(res_comment, frag, default_lang=c_lang)
                    pos.comment = res_comment

        # 9. Health repair
        if progress_callback:
            progress_callback(95, tr_ui("course_import.status_health_check", "Führe Konsistenzprüfung durch..."))

        repair_repertoire_health(session, fast=True, auto_commit=False)

        set_meta(session, "ana_cache_count", "-1")
        set_meta(session, "cov_cache_count", "-1")
        from opening_fenix.core.services.repertoire_core_service import clear_repertoire_comment_languages_meta
        clear_repertoire_comment_languages_meta(session, repo_name)
        session.commit()

        if progress_callback:
            progress_callback(100, tr_ui("course_import.status_done", "Fertiggestellt!"))

        msg = tr_ui(
            "course_import.success_summary",
            "Kurs erfolgreich importiert!\n\n"
            "• Level 1 (Grundlagen): {l1} Züge\n"
            "• Level 2 (Tiefe Theorie): {l2} Züge\n"
            "• Taktikübungen: {tac} Puzzles in Tactics/Tactics.pgn\n"
            "• Musterpartien: {mod} Partien in Model Games.pgn\n"
            "• Typische Motive: {mot} Partien in Typical Motives.pgn\n"
            "• Einleitungen: {intro} Partien in Introductions from pgn import.pgn",
            l1=level_1_moves_count,
            l2=level_2_moves_count,
            tac=tactics_games_count,
            mod=model_games_count,
            mot=motives_games_count,
            intro=intro_games_saved,
        )

        embedded_notes = {}
        if embedded_puzzles_count > 0:
            embedded_notes["Tactics/Tactics.pgn"] = tr_ui(
                "course_import.success_embedded_puz",
                "davon {count} aus Kapiteln extrahiert",
                count=embedded_puzzles_count,
            )
        if embedded_models_count > 0:
            embedded_notes["Model Games.pgn"] = tr_ui(
                "course_import.success_embedded_mod",
                "davon {count} aus Kapiteln extrahiert",
                count=embedded_models_count,
            )
        if embedded_intros_count > 0:
            embedded_notes["Introductions from pgn import.pgn"] = tr_ui(
                "course_import.success_embedded_intro",
                "davon {count} aus Kapiteln extrahiert",
                count=embedded_intros_count,
            )

        if embedded_notes:
            lines = msg.splitlines()
            for idx, line in enumerate(lines):
                for marker, note in embedded_notes.items():
                    if marker in line:
                        lines[idx] = f"{line} ({note})"
                        break
            msg = "\n".join(lines)

        if original_pgns_archived > 0:
            msg += "\n" + tr_ui(
                "course_import.success_archived_pgns",
                "• Original-PGNs: {count} Datei(en) in 'Original PGNs/' archiviert",
                count=original_pgns_archived
            )

        if import_parsing_warnings:
            msg += "\n\n⚠️ " + tr_ui(
                "course_import.pgn_warnings_note",
                "Hinweis: In {count} Partie(n) wurden fehlerhafte/uneindeutige PGN-Züge festgestellt (ungültige Varianten übersprungen).",
                count=len(import_parsing_warnings)
            )

        return CourseImportResult(
            success=True,
            message=msg,
            repo_name=repo_name,
            level_1_moves=level_1_moves_count,
            level_2_moves=level_2_moves_count,
            tactics_games=tactics_games_count,
            model_games=model_games_count,
            motives_games=motives_games_count,
            intro_games_saved=intro_games_saved,
            intro_games_skipped=intro_games_saved,
            ignored_games=ignored_games_count,
            embedded_puzzles=embedded_puzzles_count,
            embedded_models=embedded_models_count,
            embedded_intros=embedded_intros_count,
            original_pgns_archived=original_pgns_archived,
            parsing_warnings=import_parsing_warnings
        )

    except Exception as e:
        session.rollback()
        import traceback
        logger.error(f"CourseImport failed: {traceback.format_exc()}")
        return CourseImportResult(
            success=False,
            message=tr_ui("course_import.error_failed", "Fehler beim Kurs-Import: {error}", error=str(e)),
            repo_name=repo_name
        )
    finally:
        session.close()
        db.close()


def is_repertoire_backup_zip(zip_path: str) -> bool:
    """Returns True if `zip_path` is a valid ZIP archive containing a top-level repertoire `.db` file."""
    if not zip_path or not os.path.isfile(zip_path):
        return False
    try:
        if not zipfile.is_zipfile(zip_path):
            return False
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.namelist():
                norm = member.replace("\\", "/")
                if norm.startswith("__MACOSX/") or os.path.basename(norm).startswith("._"):
                    continue
                if "/" not in norm and norm.lower().endswith(".db"):
                    return True
    except Exception:
        return False
    return False


def extract_pgns_from_zip(zip_path: str, dest_dir: str) -> List[str]:
    """
    Safely extracts all `.pgn` files from `zip_path` into `dest_dir`.
    Rejects path-traversal entries (zip-slip) and skips macOS `__MACOSX/` / `._*` metadata files.
    """
    if not zip_path or not os.path.isfile(zip_path):
        raise FileNotFoundError(f"ZIP file not found: {zip_path}")

    os.makedirs(dest_dir, exist_ok=True)
    base_real = os.path.realpath(dest_dir)
    extracted: List[str] = []

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in sorted(zf.namelist()):
            norm = member.replace("\\", "/")
            if norm.endswith("/"):
                continue
            parts = [p for p in norm.split("/") if p]
            if os.path.isabs(member) or ".." in parts:
                raise ValueError(f"Unsafe path in archive: {member!r}")

            out_path = os.path.realpath(os.path.join(base_real, *parts))
            if os.path.commonpath([base_real, out_path]) != base_real:
                raise ValueError(f"Unsafe path in archive: {member!r}")

            base_name = parts[-1] if parts else ""
            if (parts and parts[0] == "__MACOSX") or base_name.startswith("._"):
                continue
            if not base_name.lower().endswith(".pgn"):
                continue

            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with open(out_path, "wb") as f_out, zf.open(member) as z_in:
                shutil.copyfileobj(z_in, f_out, 1024 * 1024)
            extracted.append(out_path)

    return extracted
