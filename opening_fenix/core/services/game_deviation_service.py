import datetime
import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple

import chess
from sqlalchemy.orm import Session

from opening_fenix.core.db.database import DatabaseManager, commit_with_retry
from opening_fenix.core.db.models import (
    Base,
    GameSyncCursor,
    ImportedGame,
    Metadata,
    Move,
    Position,
    RepertoireMove,
    UserBase,
    UserDeviationItem,
    UserRepertoireSettings,
)
from opening_fenix.core.logger import logger
from opening_fenix.core.services.game_fetch_service import (
    OnlineGameRecord,
    fetch_chesscom_games,
    fetch_lichess_games,
    parse_username_list,
)
from opening_fenix.core.services.lichess_lockout_service import resolve_token_username
from opening_fenix.core.utils import get_repertoire_db_path, get_user_dir, is_free_training_profile

_SYNC_LOCKS_GUARD = threading.Lock()
_SYNC_LOCKS: Dict[str, threading.Lock] = {}


def _get_profile_sync_lock(profile_name: str) -> threading.Lock:
    key = (profile_name or "").strip().lower()
    with _SYNC_LOCKS_GUARD:
        lock = _SYNC_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _SYNC_LOCKS[key] = lock
        return lock


def _norm_fen4(fen: str) -> str:
    if not fen:
        return ""
    s = fen.strip()
    if s.count(" ") >= 5:
        return s.rsplit(" ", 2)[0]
    parts = s.split(" ")
    return " ".join(parts[:4])


def _parse_good_moves_set(raw: Optional[str]) -> Set[str]:
    if not raw:
        return set()
    s = raw.strip()
    if not s:
        return set()
    if s.startswith("["):
        try:
            data = json.loads(s)
            if isinstance(data, list):
                return {str(x).strip() for x in data if x and str(x).strip()}
        except Exception:
            pass
    return {tok.strip() for tok in s.split(",") if tok.strip()}


def _parse_iso_date(raw: Optional[str]) -> Optional[datetime.date]:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        return datetime.date.fromisoformat(s[:10])
    except ValueError:
        return None


@dataclass
class RepertoireBookIndex:
    repo_name: str
    color: str  # "w" | "b"
    active_level: int = 1
    active_moves_by_fen: Dict[str, List[Tuple[str, str, int]]] = field(default_factory=dict)
    higher_moves_by_fen: Dict[str, List[Tuple[str, str, int]]] = field(default_factory=dict)
    good_moves_by_fen: Dict[str, Set[str]] = field(default_factory=dict)


@dataclass
class GameAnalysisResult:
    matched_repertoire: Optional[str] = None
    deviation_type: str = "unmatched"  # "user" | "opponent" | "none" | "unmatched"
    in_book_plies: int = 0
    deviation_ply: Optional[int] = None
    deviation_fen: Optional[str] = None
    played_uci: Optional[str] = None
    played_san: Optional[str] = None
    expected_uci: Optional[str] = None
    expected_san: Optional[str] = None


def load_repertoire_book_index(repo_name: str, active_level: int = 1) -> Optional[RepertoireBookIndex]:
    """Loads a repertoire's active/higher-level move graph strictly read-only."""
    if not repo_name:
        return None
    db_path = get_repertoire_db_path(repo_name)
    if not db_path or not os.path.exists(db_path):
        return None

    db = None
    session = None
    try:
        db = DatabaseManager(db_path, base=Base, read_only=True)
        session = db.get_session()
        meta_rows = session.query(Metadata).filter(Metadata.key.in_(["color", "repertoire_color"])).all()
        meta_map = {m.key: (m.value or "").strip().lower() for m in meta_rows}
        raw_color = meta_map.get("color") or meta_map.get("repertoire_color") or "w"
        color = "b" if raw_color in ("b", "black", "schwarz") else "w"

        pos_rows = session.query(Position.id, Position.fen, Position.good_moves).all()
        id_to_fen4: Dict[int, str] = {}
        good_moves_by_fen: Dict[str, Set[str]] = {}
        for pid, fen, gm in pos_rows:
            if not fen:
                continue
            f4 = _norm_fen4(fen)
            id_to_fen4[pid] = f4
            parsed_gm = _parse_good_moves_set(gm)
            if parsed_gm:
                good_moves_by_fen.setdefault(f4, set()).update(parsed_gm)

        rows = (
            session.query(Move.from_position_id, Move.uci, Move.san, RepertoireMove.level)
            .join(RepertoireMove, Move.id == RepertoireMove.move_id)
            .filter(RepertoireMove.is_active == True)  # noqa: E712
            .all()
        )

        active_moves: Dict[str, List[Tuple[str, str, int]]] = {}
        higher_moves: Dict[str, List[Tuple[str, str, int]]] = {}
        lvl_cap = max(1, int(active_level or 1))
        for from_pid, uci, san, lvl in rows:
            f4 = id_to_fen4.get(from_pid)
            if not f4 or not uci:
                continue
            move_lvl = int(lvl or 1)
            entry = (str(uci), str(san or uci), move_lvl)
            if move_lvl <= lvl_cap:
                active_moves.setdefault(f4, []).append(entry)
            else:
                higher_moves.setdefault(f4, []).append(entry)

        return RepertoireBookIndex(
            repo_name=repo_name,
            color=color,
            active_level=lvl_cap,
            active_moves_by_fen=active_moves,
            higher_moves_by_fen=higher_moves,
            good_moves_by_fen=good_moves_by_fen,
        )
    except Exception as e:
        logger.warning(f"Failed to load read-only book index for '{repo_name}': {e}")
        return None
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        if db is not None:
            db.close()


def _evaluate_game_in_book(
    game: OnlineGameRecord,
    book: RepertoireBookIndex,
    min_book_plies: int,
) -> GameAnalysisResult:
    board = chess.Board()
    in_book_plies = 0

    for i, uci in enumerate(game.uci_moves):
        fen4 = _norm_fen4(board.fen())
        active = book.active_moves_by_fen.get(fen4)
        if not active:
            return GameAnalysisResult(
                matched_repertoire=book.repo_name,
                deviation_type="none",
                in_book_plies=in_book_plies,
            )

        try:
            move_obj = chess.Move.from_uci(uci)
            if move_obj not in board.legal_moves:
                break
            played_san = board.san(move_obj)
        except Exception:
            break

        active_ucis = {m[0] for m in active}
        if uci in active_ucis:
            board.push(move_obj)
            in_book_plies += 1
            continue

        side_to_move = "w" if board.turn == chess.WHITE else "b"
        is_user_turn = (side_to_move == game.user_color)

        if is_user_turn:
            higher_ucis = {m[0] for m in book.higher_moves_by_fen.get(fen4, [])}
            if uci in higher_ucis:
                return GameAnalysisResult(
                    matched_repertoire=book.repo_name,
                    deviation_type="none",
                    in_book_plies=in_book_plies,
                )
            if in_book_plies >= min_book_plies:
                exp_uci, exp_san, _ = active[0]
                return GameAnalysisResult(
                    matched_repertoire=book.repo_name,
                    deviation_type="user",
                    in_book_plies=in_book_plies,
                    deviation_ply=i + 1,
                    deviation_fen=fen4,
                    played_uci=uci,
                    played_san=played_san,
                    expected_uci=exp_uci,
                    expected_san=exp_san,
                )
            return GameAnalysisResult(
                matched_repertoire=None,
                deviation_type="unmatched",
                in_book_plies=in_book_plies,
            )

        # Opponent deviated
        if in_book_plies >= min_book_plies:
            return GameAnalysisResult(
                matched_repertoire=book.repo_name,
                deviation_type="opponent",
                in_book_plies=in_book_plies,
                deviation_ply=i + 1,
                deviation_fen=fen4,
                played_uci=uci,
                played_san=played_san,
            )
        return GameAnalysisResult(
            matched_repertoire=None,
            deviation_type="unmatched",
            in_book_plies=in_book_plies,
        )

    return GameAnalysisResult(
        matched_repertoire=book.repo_name,
        deviation_type="none",
        in_book_plies=in_book_plies,
    )


def analyze_game_against_repertoires(
    game: OnlineGameRecord,
    repo_books: Dict[str, RepertoireBookIndex],
    repo_since_dates: Optional[Dict[str, Optional[datetime.date]]] = None,
    min_book_plies: int = 2,
) -> GameAnalysisResult:
    """Matches an online game against all eligible same-color repertoires."""
    since_map = repo_since_dates or {}
    game_date = game.played_at.date()
    threshold = max(0, int(min_book_plies))
    type_priority = {"user": 3, "opponent": 2, "none": 1, "unmatched": 0}

    best: Optional[GameAnalysisResult] = None
    best_rank = (-1, -1)

    for repo_name, book in repo_books.items():
        if book.color != game.user_color:
            continue
        since_date = since_map.get(repo_name)
        if since_date is not None and game_date < since_date:
            continue
        res = _evaluate_game_in_book(game, book, threshold)
        if res.in_book_plies < threshold:
            continue
        rank = (res.in_book_plies, type_priority.get(res.deviation_type, 0))
        if rank > best_rank:
            best_rank = rank
            best = res

    return best if best is not None else GameAnalysisResult(deviation_type="unmatched")


def resolve_effective_since_dates(
    visible_repos: List[str],
    settings: dict,
) -> Tuple[Dict[str, datetime.date], datetime.date]:
    """Computes effective start date per repertoire and the earliest date across all of them."""
    default_since = datetime.date.today() - datetime.timedelta(days=183)
    global_since = _parse_iso_date(settings.get("game_sync_since_date")) or default_since
    overrides = settings.get("game_sync_repo_since_dates") or {}

    per_repo: Dict[str, datetime.date] = {}
    earliest = global_since
    for r in visible_repos:
        raw_ov = overrides.get(r) if isinstance(overrides, dict) else None
        d = _parse_iso_date(raw_ov) or global_since
        per_repo[r] = d
        if d < earliest:
            earliest = d
    return per_repo, earliest


def get_effective_accounts(settings: dict, lichess_token: Optional[str] = None) -> Tuple[List[str], List[str]]:
    """Returns deduplicated (lichess_usernames, chesscom_usernames) for the given settings."""
    lichess_users = parse_username_list(settings.get("game_sync_lichess_usernames"))
    use_token = bool(settings.get("game_sync_lichess_use_token", True))
    if use_token and lichess_token and str(lichess_token).strip() and str(lichess_token).strip() != "YOUR_TOKEN_HERE":
        token_uname = resolve_token_username(str(lichess_token).strip())
        if token_uname and token_uname.lower() not in {u.lower() for u in lichess_users}:
            lichess_users.insert(0, token_uname)

    chesscom_users = parse_username_list(settings.get("game_sync_chesscom_usernames"))
    return lichess_users, chesscom_users


def _compute_sync_settings_fingerprint(
    visible_repos: List[str],
    levels_map: Dict[str, int],
    repo_since_dates: Dict[str, datetime.date],
    time_controls: List[str],
    min_book_plies: int,
    lichess_users: List[str],
    chesscom_users: List[str],
) -> str:
    payload = {
        "repos": sorted((r, int(levels_map.get(r, 1))) for r in visible_repos),
        "since": sorted((r, d.isoformat()) for r, d in repo_since_dates.items()),
        "tc": sorted(str(t).lower() for t in time_controls),
        "min_plies": int(min_book_plies),
        "lichess": sorted(u.lower() for u in lichess_users),
        "chesscom": sorted(u.lower() for u in chesscom_users),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def _upsert_game_and_deviation(
    session: Session,
    game: OnlineGameRecord,
    analysis: GameAnalysisResult,
    re_evaluate_existing: bool = False,
) -> Tuple[bool, bool]:
    """Inserts a new ImportedGame (or updates it when re_evaluate_existing=True) and upserts UserDeviationItem.
    Returns (is_new_game, is_new_or_reopened_deviation)."""
    existing = (
        session.query(ImportedGame)
        .filter_by(platform=game.platform, external_game_id=game.external_game_id)
        .first()
    )
    if existing is not None:
        if not re_evaluate_existing:
            return False, False
        existing.matched_repertoire = analysis.matched_repertoire
        existing.deviation_type = analysis.deviation_type
        existing.deviation_ply = analysis.deviation_ply
        existing.deviation_fen = analysis.deviation_fen
        existing.played_uci = analysis.played_uci
        existing.played_san = analysis.played_san
        existing.expected_uci = analysis.expected_uci
        existing.expected_san = analysis.expected_san
        row = existing
        is_new_game = False
    else:
        row = ImportedGame(
            platform=game.platform,
            username=game.username,
            external_game_id=game.external_game_id,
            played_at=game.played_at,
            user_color=game.user_color,
            opponent_name=game.opponent_name,
            opponent_rating=game.opponent_rating,
            time_control=game.time_control,
            result=game.result,
            game_url=game.game_url,
            matched_repertoire=analysis.matched_repertoire,
            deviation_type=analysis.deviation_type,
            deviation_ply=analysis.deviation_ply,
            deviation_fen=analysis.deviation_fen,
            played_uci=analysis.played_uci,
            played_san=analysis.played_san,
            expected_uci=analysis.expected_uci,
            expected_san=analysis.expected_san,
            opening_uci_moves=" ".join(game.uci_moves[:30]),
        )
        session.add(row)
        session.flush()
        is_new_game = True

    if analysis.deviation_type != "user" or not analysis.matched_repertoire or not analysis.deviation_fen or not analysis.expected_uci:
        return is_new_game, False

    dev = (
        session.query(UserDeviationItem)
        .filter_by(
            repertoire_name=analysis.matched_repertoire,
            fen=analysis.deviation_fen,
            expected_uci=analysis.expected_uci,
        )
        .first()
    )
    new_or_reopened = False
    if dev is None:
        dev = UserDeviationItem(
            repertoire_name=analysis.matched_repertoire,
            fen=analysis.deviation_fen,
            expected_uci=analysis.expected_uci,
            expected_san=analysis.expected_san or analysis.expected_uci,
            last_played_uci=analysis.played_uci,
            last_played_san=analysis.played_san,
            deviation_ply=analysis.deviation_ply,
            occurrences=1,
            status="pending",
            last_seen_at=game.played_at,
            last_game_id=row.id,
        )
        session.add(dev)
        new_or_reopened = True
    elif is_new_game:
        dev.occurrences = int(dev.occurrences or 0) + 1
        if game.played_at >= (dev.last_seen_at or datetime.datetime.min):
            was_newer = game.played_at > (dev.last_seen_at or datetime.datetime.min)
            dev.last_seen_at = game.played_at
            dev.last_played_uci = analysis.played_uci
            dev.last_played_san = analysis.played_san
            dev.last_game_id = row.id
            if dev.status == "resolved" and was_newer:
                dev.status = "pending"
                new_or_reopened = True
    elif re_evaluate_existing:
        if game.played_at > (dev.last_seen_at or datetime.datetime.min):
            dev.last_seen_at = game.played_at
            dev.last_played_uci = analysis.played_uci
            dev.last_played_san = analysis.played_san
            dev.last_game_id = row.id

    return is_new_game, new_or_reopened


def sync_online_games_for_profile(
    profile_name: str,
    settings: dict,
    lichess_token: Optional[str] = None,
    force_rescan_since: bool = False,
    skip_lichess: bool = False,
    max_games_per_account: Optional[int] = None,
    check_cancel: Optional[Callable[[], bool]] = None,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> dict:
    """Fetches new games for all configured Lichess & Chess.com usernames and updates the profile DB."""
    summary = {
        "fetched": 0,
        "new_games": 0,
        "new_user_deviations": 0,
        "pending_user_deviations": 0,
        "errors": [],
        "skipped_lichess_lockout": bool(skip_lichess),
    }
    if not profile_name or is_free_training_profile(profile_name):
        return summary

    lichess_users, chesscom_users = get_effective_accounts(settings, lichess_token=lichess_token)
    if skip_lichess:
        lichess_users = []

    if not lichess_users and not chesscom_users:
        return summary

    with _get_profile_sync_lock(profile_name):
        return _run_sync_online_games_locked(
            profile_name=profile_name,
            settings=settings,
            lichess_token=lichess_token,
            force_rescan_since=force_rescan_since,
            lichess_users=lichess_users,
            chesscom_users=chesscom_users,
            max_games_per_account=max_games_per_account,
            check_cancel=check_cancel,
            progress_callback=progress_callback,
            summary=summary,
        )


def _run_sync_online_games_locked(
    profile_name: str,
    settings: dict,
    lichess_token: Optional[str],
    force_rescan_since: bool,
    lichess_users: List[str],
    chesscom_users: List[str],
    max_games_per_account: Optional[int],
    check_cancel: Optional[Callable[[], bool]],
    progress_callback: Optional[Callable[[str], None]],
    summary: dict,
) -> dict:
    db_path = os.path.join(get_user_dir(), "profiles", f"{profile_name}.db")
    db = DatabaseManager(db_path, base=UserBase)
    session = db.get_session()
    try:
        urs_rows = session.query(UserRepertoireSettings).all()
        visible_repos = [r.repertoire_name for r in urs_rows if r.repertoire_name]
        levels_map = {r.repertoire_name: int(r.active_level or 1) for r in urs_rows if r.repertoire_name}

        repo_books: Dict[str, RepertoireBookIndex] = {}
        for rname in visible_repos:
            book = load_repertoire_book_index(rname, active_level=levels_map.get(rname, 1))
            if book is not None:
                repo_books[rname] = book

        repo_since_dates, earliest_date = resolve_effective_since_dates(visible_repos, settings)
        earliest_dt = datetime.datetime.combine(earliest_date, datetime.time.min)
        time_controls = settings.get("game_sync_time_controls")
        if not isinstance(time_controls, list):
            time_controls = ["classical", "rapid", "blitz"]
        min_book_plies = int(settings.get("game_sync_min_book_plies", 2) or 2)
        now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

        # Detect any change in sync settings (accounts, time controls, start dates, active repos/levels)
        # and automatically force a full rescan + re-evaluation when settings differ.
        current_fp = _compute_sync_settings_fingerprint(
            visible_repos=visible_repos,
            levels_map=levels_map,
            repo_since_dates=repo_since_dates,
            time_controls=time_controls,
            min_book_plies=min_book_plies,
            lichess_users=lichess_users,
            chesscom_users=chesscom_users,
        )
        fp_row = session.query(GameSyncCursor).filter_by(platform="__settings_fp__").first()
        settings_changed = (fp_row is None or fp_row.username != current_fp)
        effective_rescan = bool(force_rescan_since or settings_changed)
        summary["settings_changed"] = bool(settings_changed)

        accounts: List[Tuple[str, str]] = [("lichess", u) for u in lichess_users] + [("chesscom", u) for u in chesscom_users]

        for platform, username in accounts:
            if check_cancel and check_cancel():
                break
            user_lower = username.lower()
            cursor = session.query(GameSyncCursor).filter_by(platform=platform, username=user_lower).first()

            fetch_since = earliest_dt
            if cursor is not None and not effective_rescan:
                if cursor.last_game_at is not None and cursor.last_game_at > earliest_dt:
                    fetch_since = cursor.last_game_at

            def _emit_prog(msg: str):
                if progress_callback is not None:
                    try:
                        progress_callback(msg)
                    except Exception:
                        pass

            plat_label = "Lichess" if platform == "lichess" else "Chess.com"
            _emit_prog(f"⏳ {plat_label} ({username})...")

            try:
                if platform == "lichess":
                    games = fetch_lichess_games(
                        username=username,
                        since_dt=fetch_since,
                        max_games=max_games_per_account,
                        time_controls=time_controls,
                        token=lichess_token,
                        check_cancel=check_cancel,
                        progress_callback=lambda n, pl=plat_label, un=username: _emit_prog(f"⏳ {pl} ({un}): {n}..."),
                    )
                else:
                    games = fetch_chesscom_games(
                        username=username,
                        since_dt=fetch_since,
                        max_games=max_games_per_account,
                        time_controls=time_controls,
                        check_cancel=check_cancel,
                        progress_callback=lambda n, pl=plat_label, un=username: _emit_prog(f"⏳ {pl} ({un}): {n}..."),
                    )
            except Exception as e:
                logger.warning(f"Game sync failed for {platform}:{username}: {e}")
                summary["errors"].append(f"{platform}:{username}: {e}")
                continue

            _emit_prog(f"⏳ {plat_label} ({username}): {len(games)}...")

            summary["fetched"] += len(games)
            # Process oldest-first so last_seen_at / reopen logic is deterministic
            games.sort(key=lambda g: g.played_at)
            newest_game_at = cursor.last_game_at if cursor else None

            for g in games:
                if check_cancel and check_cancel():
                    break
                if g.played_at < earliest_dt:
                    continue
                analysis = analyze_game_against_repertoires(
                    g,
                    repo_books=repo_books,
                    repo_since_dates=repo_since_dates,
                    min_book_plies=min_book_plies,
                )
                is_new, is_dev = _upsert_game_and_deviation(
                    session,
                    g,
                    analysis,
                    re_evaluate_existing=effective_rescan,
                )
                if is_new:
                    summary["new_games"] += 1
                if is_dev:
                    summary["new_user_deviations"] += 1
                if newest_game_at is None or g.played_at > newest_game_at:
                    newest_game_at = g.played_at

            if cursor is None:
                cursor = GameSyncCursor(
                    platform=platform,
                    username=user_lower,
                    last_synced_at=now_utc,
                    last_game_at=newest_game_at,
                )
                session.add(cursor)
            else:
                cursor.last_synced_at = now_utc
                cursor.last_game_at = newest_game_at

            commit_with_retry(session)

        if not (check_cancel and check_cancel()) and not summary["errors"]:
            # Re-query fresh inside the lock so concurrent/stale sessions never hit UNIQUE constraint
            session.query(GameSyncCursor).filter_by(platform="__settings_fp__").delete()
            session.add(GameSyncCursor(platform="__settings_fp__", username=current_fp, last_synced_at=now_utc))
            commit_with_retry(session)

        pending_cnt = session.query(UserDeviationItem).filter_by(status="pending").count()
        summary["pending_user_deviations"] = int(pending_cnt)
        return summary
    finally:
        session.close()
        db.close()


def count_pending_user_deviations(session: Optional[Session]) -> int:
    if session is None:
        return 0
    try:
        return int(session.query(UserDeviationItem).filter_by(status="pending").count())
    except Exception:
        return 0


def count_imported_games(session: Optional[Session]) -> int:
    if session is None:
        return 0
    try:
        return int(session.query(ImportedGame).count())
    except Exception:
        return 0


def get_pending_user_deviations(
    session: Optional[Session],
    repertoire_name: Optional[str] = None,
    include_resolved: bool = False,
) -> List[dict]:
    if session is None:
        return []
    q = session.query(UserDeviationItem)
    if repertoire_name:
        q = q.filter(UserDeviationItem.repertoire_name == repertoire_name)
    if not include_resolved:
        q = q.filter(UserDeviationItem.status == "pending")
    items = q.order_by(UserDeviationItem.last_seen_at.desc()).all()

    game_ids = {it.last_game_id for it in items if it.last_game_id is not None}
    games_map: Dict[int, ImportedGame] = {}
    if game_ids:
        for g in session.query(ImportedGame).filter(ImportedGame.id.in_(game_ids)).all():
            games_map[g.id] = g

    out: List[dict] = []
    for it in items:
        g = games_map.get(it.last_game_id)
        out.append({
            "id": it.id,
            "repertoire_name": it.repertoire_name,
            "fen": it.fen,
            "expected_uci": it.expected_uci,
            "expected_san": it.expected_san,
            "last_played_uci": it.last_played_uci,
            "last_played_san": it.last_played_san,
            "deviation_ply": it.deviation_ply,
            "occurrences": int(it.occurrences or 1),
            "status": it.status,
            "last_seen_at": it.last_seen_at,
            "platform": g.platform if g else "",
            "opponent_name": g.opponent_name if g else "",
            "opponent_rating": g.opponent_rating if g else None,
            "time_control": g.time_control if g else "",
            "game_url": g.game_url if g else "",
            "user_color": g.user_color if g else "w",
        })
    return out


def get_recent_imported_games(session: Optional[Session], limit: int = 50) -> List[dict]:
    if session is None:
        return []
    rows = (
        session.query(ImportedGame)
        .order_by(ImportedGame.played_at.desc())
        .limit(max(1, int(limit)))
        .all()
    )
    return [
        {
            "id": g.id,
            "platform": g.platform,
            "username": g.username,
            "played_at": g.played_at,
            "user_color": g.user_color,
            "opponent_name": g.opponent_name or "",
            "opponent_rating": g.opponent_rating,
            "time_control": g.time_control or "",
            "result": g.result or "",
            "game_url": g.game_url or "",
            "matched_repertoire": g.matched_repertoire or "",
            "deviation_type": g.deviation_type,
            "deviation_ply": g.deviation_ply,
            "played_san": g.played_san or "",
        }
        for g in rows
    ]


def get_last_sync_timestamp(session: Optional[Session]) -> Optional[datetime.datetime]:
    if session is None:
        return None
    try:
        rows = (
            session.query(GameSyncCursor.last_synced_at)
            .filter(GameSyncCursor.platform != "__settings_fp__")
            .all()
        )
        valid = [r[0] for r in rows if r[0] is not None]
        return max(valid) if valid else None
    except Exception:
        return None


def set_deviation_status(session: Optional[Session], item_id: int, status: str) -> bool:
    if session is None:
        return False
    item = session.query(UserDeviationItem).filter_by(id=item_id).first()
    if item is None:
        return False
    item.status = status
    commit_with_retry(session)
    return True


def clear_online_game_history(session: Optional[Session]) -> None:
    if session is None:
        return
    session.query(UserDeviationItem).delete()
    session.query(ImportedGame).delete()
    session.query(GameSyncCursor).delete()
    commit_with_retry(session)


def prune_online_game_cache_before_since_dates(
    session: Optional[Session],
    visible_repos: List[str],
    settings: dict,
) -> Dict[str, int]:
    """Deletes cached ImportedGame and UserDeviationItem rows older than each repertoire's effective start date."""
    if session is None:
        return {"games_deleted": 0, "deviations_deleted": 0}
    repo_since_dates, earliest_date = resolve_effective_since_dates(visible_repos, settings or {})
    games_deleted = 0
    deviations_deleted = 0

    for repo_name, since_date in repo_since_dates.items():
        cutoff_dt = datetime.datetime.combine(since_date, datetime.time.min)
        deviations_deleted += int(
            session.query(UserDeviationItem)
            .filter(
                UserDeviationItem.repertoire_name == repo_name,
                UserDeviationItem.last_seen_at < cutoff_dt,
            )
            .delete(synchronize_session=False)
            or 0
        )
        games_deleted += int(
            session.query(ImportedGame)
            .filter(
                ImportedGame.matched_repertoire == repo_name,
                ImportedGame.played_at < cutoff_dt,
            )
            .delete(synchronize_session=False)
            or 0
        )

    earliest_cutoff_dt = datetime.datetime.combine(earliest_date, datetime.time.min)
    games_deleted += int(
        session.query(ImportedGame)
        .filter(
            ImportedGame.matched_repertoire.is_(None),
            ImportedGame.played_at < earliest_cutoff_dt,
        )
        .delete(synchronize_session=False)
        or 0
    )

    if games_deleted > 0 or deviations_deleted > 0:
        commit_with_retry(session)
    return {"games_deleted": games_deleted, "deviations_deleted": deviations_deleted}
