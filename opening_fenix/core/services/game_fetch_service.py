import datetime
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

import chess
import chess.pgn

from opening_fenix.core.logger import logger
from opening_fenix.core.utils import safe_urlopen

MAX_OPENING_PLIES = 30

_LICHESS_USER_AGENT = "OpeningFenix/2.0 (Python urllib)"
_CHESSCOM_USER_AGENT = "OpeningFenix/2.0 (contact: github.com/Opening-Fenix)"

_LICHESS_PERF_MAP = {
    "ultraBullet": "ultraBullet",
    "bullet": "bullet",
    "blitz": "blitz",
    "rapid": "rapid",
    "classical": "classical",
    "correspondence": "correspondence",
    "daily": "correspondence",
}

_CHESSCOM_DRAW_RESULTS = frozenset({
    "agreed",
    "repetition",
    "stalemate",
    "insufficient",
    "50move",
    "timevsinsufficient",
})


@dataclass
class OnlineGameRecord:
    platform: str  # "lichess" | "chesscom"
    username: str  # lowercased username whose perspective this record uses
    external_game_id: str
    played_at: datetime.datetime  # UTC-naive
    user_color: str  # "w" | "b"
    opponent_name: str = ""
    opponent_rating: Optional[int] = None
    time_control: str = ""
    result: str = "draw"  # "win" | "loss" | "draw"
    game_url: str = ""
    uci_moves: List[str] = field(default_factory=list)


def parse_username_list(raw) -> List[str]:
    """Normalizes a list or comma/newline-separated string of usernames, preserving order."""
    if not raw:
        return []
    parts: List[str] = []
    if isinstance(raw, str):
        for chunk in raw.replace("\n", ",").replace(";", ",").split(","):
            s = chunk.strip()
            if s:
                parts.append(s)
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            if item is None:
                continue
            for chunk in str(item).replace("\n", ",").replace(";", ",").split(","):
                s = chunk.strip()
                if s:
                    parts.append(s)
    seen = set()
    out: List[str] = []
    for p in parts:
        key = p.lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _utc_naive_from_epoch_seconds(ts: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).replace(tzinfo=None)


def _san_movetext_to_uci(moves_str: str, max_plies: int = MAX_OPENING_PLIES) -> List[str]:
    if not moves_str:
        return []
    board = chess.Board()
    uci_moves: List[str] = []
    for tok in moves_str.split():
        if len(uci_moves) >= max_plies:
            break
        try:
            move = board.parse_san(tok)
            uci_moves.append(move.uci())
            board.push(move)
        except Exception:
            break
    return uci_moves


def _parse_lichess_game_json(obj: dict, username_lower: str) -> Optional[OnlineGameRecord]:
    if not isinstance(obj, dict):
        return None
    variant = str(obj.get("variant") or "standard").lower()
    if variant != "standard":
        return None
    game_id = str(obj.get("id") or "").strip()
    if not game_id:
        return None

    players = obj.get("players") or {}
    white = players.get("white") or {}
    black = players.get("black") or {}
    w_user = (white.get("user") or {})
    b_user = (black.get("user") or {})
    w_id = str(w_user.get("id") or w_user.get("name") or "").lower()
    b_id = str(b_user.get("id") or b_user.get("name") or "").lower()

    if w_id == username_lower:
        user_color = "w"
        opp_user = b_user
        opp_rating = black.get("rating")
    elif b_id == username_lower:
        user_color = "b"
        opp_user = w_user
        opp_rating = white.get("rating")
    else:
        return None

    winner = obj.get("winner")
    if not winner:
        result = "draw"
    elif (winner == "white" and user_color == "w") or (winner == "black" and user_color == "b"):
        result = "win"
    else:
        result = "loss"

    ts_ms = obj.get("lastMoveAt") or obj.get("createdAt") or 0
    try:
        played_at = _utc_naive_from_epoch_seconds(float(ts_ms) / 1000.0)
    except Exception:
        played_at = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

    perf = str(obj.get("perf") or obj.get("speed") or "").strip()
    if perf == "correspondence":
        perf = "daily"

    uci_moves = _san_movetext_to_uci(str(obj.get("moves") or ""), max_plies=MAX_OPENING_PLIES)
    if not uci_moves:
        return None

    opp_name = str(opp_user.get("name") or opp_user.get("id") or "Anonymous")
    try:
        opp_rating_int = int(opp_rating) if opp_rating is not None else None
    except (ValueError, TypeError):
        opp_rating_int = None

    return OnlineGameRecord(
        platform="lichess",
        username=username_lower,
        external_game_id=game_id,
        played_at=played_at,
        user_color=user_color,
        opponent_name=opp_name,
        opponent_rating=opp_rating_int,
        time_control=perf,
        result=result,
        game_url=f"https://lichess.org/{game_id}",
        uci_moves=uci_moves,
    )


def fetch_lichess_games(
    username: str,
    since_dt: Optional[datetime.datetime] = None,
    max_games: Optional[int] = None,
    time_controls: Optional[List[str]] = None,
    token: Optional[str] = None,
    check_cancel: Optional[Callable[[], bool]] = None,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> List[OnlineGameRecord]:
    """Fetches completed standard games from Lichess NDJSON API, auto-paginating with `until` when needed."""
    clean_user = (username or "").strip()
    if not clean_user:
        return []
    user_lower = clean_user.lower()

    base_params = {
        "moves": "true",
        "ongoing": "false",
        "pgnInJson": "false",
        "opening": "false",
        "clocks": "false",
        "evals": "false",
    }
    since_ms: Optional[int] = None
    if since_dt is not None:
        since_utc = since_dt if since_dt.tzinfo is not None else since_dt.replace(tzinfo=datetime.timezone.utc)
        since_ms = int(since_utc.timestamp() * 1000)
        base_params["since"] = str(since_ms)

    if time_controls:
        mapped_perfs = []
        for tc in time_controls:
            m = _LICHESS_PERF_MAP.get(tc)
            if m and m not in mapped_perfs:
                mapped_perfs.append(m)
        if mapped_perfs:
            base_params["perfType"] = ",".join(mapped_perfs)

    headers = {
        "Accept": "application/x-ndjson",
        "User-Agent": _LICHESS_USER_AGENT,
    }
    if token and str(token).strip() and str(token).strip() != "YOUR_TOKEN_HERE":
        headers["Authorization"] = f"Bearer {str(token).strip()}"

    records: List[OnlineGameRecord] = []
    seen_ids = set()
    until_ms: Optional[int] = None
    limit = max(1, int(max_games)) if max_games is not None else None
    batch_cap = 300  # Lichess unauthenticated single-request cap
    max_pages = 30

    for _page in range(max_pages):
        if check_cancel and check_cancel():
            break
        if limit is not None and len(records) >= limit:
            break

        params = dict(base_params)
        if limit is not None:
            params["max"] = str(max(1, limit - len(records)))
        if until_ms is not None:
            params["until"] = str(until_ms)

        query = urllib.parse.urlencode(params)
        url = f"https://lichess.org/api/games/user/{urllib.parse.quote(clean_user)}?{query}"
        req = urllib.request.Request(url, headers=headers)
        with safe_urlopen(req, timeout=45) as resp:
            raw = resp.read().decode("utf-8", errors="replace")

        raw_count = 0
        oldest_ms_in_page: Optional[int] = None
        added_this_page = 0

        for line in raw.splitlines():
            if check_cancel and check_cancel():
                break
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            raw_count += 1
            raw_ts = obj.get("createdAt") or obj.get("lastMoveAt")
            if raw_ts is not None:
                try:
                    ts_val = int(raw_ts)
                    if oldest_ms_in_page is None or ts_val < oldest_ms_in_page:
                        oldest_ms_in_page = ts_val
                except (ValueError, TypeError):
                    pass

            rec = _parse_lichess_game_json(obj, user_lower)
            if rec is not None and rec.external_game_id not in seen_ids:
                seen_ids.add(rec.external_game_id)
                records.append(rec)
                added_this_page += 1
                if limit is not None and len(records) >= limit:
                    break

        if progress_callback is not None:
            try:
                progress_callback(len(records))
            except Exception:
                pass

        # Stop if this page was smaller than Lichess's 300-game cap, made no progress, or reached since_ms
        if raw_count < batch_cap or oldest_ms_in_page is None or added_this_page == 0:
            break
        if since_ms is not None and oldest_ms_in_page <= since_ms:
            break
        next_until = oldest_ms_in_page - 1
        if until_ms is not None and next_until >= until_ms:
            break
        until_ms = next_until

    return records


def _parse_chesscom_archive_year_month(url: str) -> Optional[Tuple[int, int]]:
    parts = url.rstrip("/").split("/")
    if len(parts) < 2:
        return None
    try:
        return int(parts[-2]), int(parts[-1])
    except ValueError:
        return None


def _parse_chesscom_game_json(
    obj: dict,
    username_lower: str,
    allowed_time_classes: Optional[set],
    since_ts: Optional[float],
) -> Optional[OnlineGameRecord]:
    if not isinstance(obj, dict):
        return None
    if str(obj.get("rules") or "chess").lower() != "chess":
        return None

    time_class = str(obj.get("time_class") or "").lower()
    if allowed_time_classes is not None and time_class and time_class not in allowed_time_classes:
        return None

    end_time = obj.get("end_time")
    if end_time is None:
        return None
    try:
        end_ts = float(end_time)
    except (ValueError, TypeError):
        return None
    if since_ts is not None and end_ts < since_ts:
        return None

    white = obj.get("white") or {}
    black = obj.get("black") or {}
    w_name = str(white.get("username") or "").lower()
    b_name = str(black.get("username") or "").lower()

    if w_name == username_lower:
        user_color = "w"
        my_data = white
        opp_data = black
    elif b_name == username_lower:
        user_color = "b"
        my_data = black
        opp_data = white
    else:
        return None

    my_res = str(my_data.get("result") or "").lower()
    if my_res == "win":
        result = "win"
    elif my_res in _CHESSCOM_DRAW_RESULTS:
        result = "draw"
    else:
        result = "loss"

    pgn_text = str(obj.get("pgn") or "")
    if not pgn_text:
        return None
    try:
        pgn_game = chess.pgn.read_game(io.StringIO(pgn_text))
    except Exception:
        return None
    if pgn_game is None:
        return None

    uci_moves: List[str] = []
    for mv in pgn_game.mainline_moves():
        if len(uci_moves) >= MAX_OPENING_PLIES:
            break
        uci_moves.append(mv.uci())
    if not uci_moves:
        return None

    url = str(obj.get("url") or "").strip()
    ext_id = str(obj.get("uuid") or "").strip()
    if not ext_id:
        ext_id = url.rstrip("/").split("/")[-1] if url else f"{username_lower}_{int(end_ts)}"

    opp_rating = opp_data.get("rating")
    try:
        opp_rating_int = int(opp_rating) if opp_rating is not None else None
    except (ValueError, TypeError):
        opp_rating_int = None

    return OnlineGameRecord(
        platform="chesscom",
        username=username_lower,
        external_game_id=ext_id,
        played_at=_utc_naive_from_epoch_seconds(end_ts),
        user_color=user_color,
        opponent_name=str(opp_data.get("username") or "Opponent"),
        opponent_rating=opp_rating_int,
        time_control=time_class,
        result=result,
        game_url=url,
        uci_moves=uci_moves,
    )


def fetch_chesscom_games(
    username: str,
    since_dt: Optional[datetime.datetime] = None,
    max_games: Optional[int] = None,
    time_controls: Optional[List[str]] = None,
    check_cancel: Optional[Callable[[], bool]] = None,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> List[OnlineGameRecord]:
    """Fetches completed standard games from Chess.com Published-Data API (all since since_dt when max_games is None)."""
    clean_user = (username or "").strip()
    if not clean_user:
        return []
    user_lower = clean_user.lower()

    allowed_tc = None
    if time_controls:
        allowed_tc = {str(t).lower() for t in time_controls}
        if "correspondence" in allowed_tc:
            allowed_tc.add("daily")

    since_ts = None
    since_ym = None
    if since_dt is not None:
        since_utc = since_dt if since_dt.tzinfo is not None else since_dt.replace(tzinfo=datetime.timezone.utc)
        since_ts = since_utc.timestamp()
        since_ym = (since_utc.year, since_utc.month)

    archives_url = f"https://api.chess.com/pub/player/{urllib.parse.quote(user_lower)}/games/archives"
    headers = {"User-Agent": _CHESSCOM_USER_AGENT}
    req = urllib.request.Request(archives_url, headers=headers)
    with safe_urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))

    archives = data.get("archives") if isinstance(data, dict) else []
    if not isinstance(archives, list):
        return []

    records: List[OnlineGameRecord] = []
    limit = max(1, int(max_games)) if max_games is not None else None

    for arch_url in reversed(archives):
        if check_cancel and check_cancel():
            break
        if limit is not None and len(records) >= limit:
            break
        if since_ym is not None:
            ym = _parse_chesscom_archive_year_month(str(arch_url))
            if ym is not None and ym < since_ym:
                break

        try:
            arch_req = urllib.request.Request(str(arch_url), headers=headers)
            with safe_urlopen(arch_req, timeout=30) as arch_resp:
                arch_data = json.loads(arch_resp.read().decode("utf-8", errors="replace"))
        except Exception as e:
            logger.warning(f"Chess.com archive fetch failed for {arch_url}: {e}")
            continue

        games = arch_data.get("games") if isinstance(arch_data, dict) else []
        if not isinstance(games, list):
            continue

        for g in reversed(games):
            if check_cancel and check_cancel():
                break
            if limit is not None and len(records) >= limit:
                break
            rec = _parse_chesscom_game_json(g, user_lower, allowed_tc, since_ts)
            if rec is not None:
                records.append(rec)
        if progress_callback is not None:
            try:
                progress_callback(len(records))
            except Exception:
                pass

    return records


def verify_platform_username(
    platform: str,
    username: str,
    token: Optional[str] = None,
) -> Tuple[bool, str]:
    """Lightweight account existence check for Settings UI."""
    clean_user = (username or "").strip()
    if not clean_user:
        return False, "Empty username"

    plat = str(platform or "").lower()
    if plat == "lichess":
        url = f"https://lichess.org/api/user/{urllib.parse.quote(clean_user)}"
        headers = {"User-Agent": _LICHESS_USER_AGENT}
        if token and str(token).strip() and str(token).strip() != "YOUR_TOKEN_HERE":
            headers["Authorization"] = f"Bearer {str(token).strip()}"
    elif plat == "chesscom":
        url = f"https://api.chess.com/pub/player/{urllib.parse.quote(clean_user.lower())}"
        headers = {"User-Agent": _CHESSCOM_USER_AGENT}
    else:
        return False, f"Unknown platform: {platform}"

    try:
        req = urllib.request.Request(url, headers=headers)
        with safe_urlopen(req, timeout=8) as resp:
            if 200 <= getattr(resp, "status", 200) < 300:
                return True, clean_user
            return False, f"HTTP {getattr(resp, 'status', '?')}"
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False, "User not found"
        return False, f"HTTP {e.code}"
    except Exception as e:
        return False, str(e)
