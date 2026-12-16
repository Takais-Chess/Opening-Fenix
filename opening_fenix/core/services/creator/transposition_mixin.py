import os
import json
import io
import datetime
import shutil
import re
import collections
import unicodedata
from typing import Optional, List, Dict, Any, Tuple, Set

import chess
import chess.pgn
from sqlalchemy import or_, func, desc, text
from sqlalchemy.orm import joinedload

from opening_fenix.core.models import (
    DatabaseManager, Position, Move, RepertoireMove, RepertoireLevel,
    Metadata, LichessData, MovePriority,
)
from opening_fenix.core.db.database import commit_with_retry, DatabaseCorruptedException
from opening_fenix.core.data_tools import (
    get_base_path, get_user_dir, get_repertoire_analysis_status,
    calculate_local_priority_scores,
)
from opening_fenix.core.utils import (
    get_repertoire_db_path, get_repertoire_dir, initialize_repertoire_assets,
    localize_san, get_elo_display, get_elo_internal, parse_comment,
    get_multilingual_comment_dict, combine_comments, format_multilingual_comment,
    get_repertoire_comment_stats, format_move_notation, natural_sort_key,
    clean_chessbase_annotations, clean_comment_parentheses, extract_eval_symbol,
    strip_eval_symbol, has_meaningful_comment, get_lang_display_label,
    EVAL_SYMBOLS, translate_chess_comment,
)
from opening_fenix.core.logger import logger
from opening_fenix.core.translation import tr_ui


def _cb_get_user_dir():
    from opening_fenix.core.services.creator import creator_backend as _cb
    return _cb.get_user_dir()


class TranspositionMixin:
    def _normalize_fen(self, fen: str) -> str:
        """Return the canonical 4-part FEN (strips halfmove/fullmove)."""
        return " ".join(fen.strip().split()[:4])

    def _get_history_for_pos(self, pid):
        path = []; curr = pid; seen = set()
        for _ in range(200):
            if curr in seen:
                break
            seen.add(curr)
            inc = (
                self.session.query(Move)
                .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                .filter(Move.to_position_id == curr, RepertoireMove.is_active == True)
                .order_by(Move.priority_score.desc())
                .first()
            )
            if not inc:
                inc = self.session.query(Move).filter_by(to_position_id=curr).order_by(Move.priority_score.desc()).first()
            if not inc:
                break
            path.insert(0, inc.uci); curr = inc.from_position_id
        return path

    def check_immediate_transposition(self, current_fen):
        """Fast check if any legal move leads to a position already in the repertoire.
        Returns outgoing transpositions (moves from HERE that reach existing repertoire positions)."""
        return self.find_outgoing_transpositions(current_fen)

    def find_outgoing_transpositions(self, current_fen):
        """Find all legal moves from current_fen that land on an existing repertoire position,
        excluding moves already explicitly in the repertoire from this position."""
        if not self.session: return []

        clean_current = self._normalize_fen(current_fen)
        if hasattr(self, "_outgoing_transpositions_cache") and clean_current in self._outgoing_transpositions_cache:
            return self._outgoing_transpositions_cache[clean_current]

        board = chess.Board(current_fen)

        # Find moves already in the repertoire FROM this position (skip those)
        current_pos_db = self._get_pos_by_fen(clean_current)
        ignored_ucis = set()
        if current_pos_db:
            from opening_fenix.core.utils import CASTLING_ALT, CASTLING_SANS
            existing = self.session.query(Move.uci, Move.san).join(RepertoireMove).filter(
                Move.from_position_id == current_pos_db.id
            ).all()
            for m_uci, m_san in existing:
                u = m_uci.strip().lower()
                ignored_ucis.add(u)
                if m_san in CASTLING_SANS:
                    alt = CASTLING_ALT.get(u)
                    if alt:
                        ignored_ucis.add(alt)

        fen_index = getattr(self, "_fen_index", None)
        candidates = []
        for move in board.legal_moves:
            uci = move.uci()
            if uci in ignored_ucis:
                continue

            board.push(move)
            next_fen = self._normalize_fen(board.fen())
            board.pop()

            # FAST FILTER: If in-memory FEN index is ready, skip any target not in the index!
            if fen_index is not None and next_fen not in fen_index:
                continue

            candidates.append((uci, move, next_fen))

        results = []
        if candidates:
            target_fens = list({nf for _, _, nf in candidates})
            matched_positions = self.session.query(Position).filter(
                Position.fen.in_(target_fens)
            ).all()
            pos_by_fen = {self._normalize_fen(p.fen): p for p in matched_positions if p and p.fen}

            # Fallback for legacy 6-part FENs if any candidate was in fen_index but not exact-matched
            if len(pos_by_fen) < len(target_fens):
                for nf in target_fens:
                    if nf not in pos_by_fen:
                        p_fallback = self.session.query(Position).filter(
                            Position.fen.between(nf + " ", nf + " ~")
                        ).first()
                        if p_fallback:
                            pos_by_fen[nf] = p_fallback

            if pos_by_fen:
                pos_ids = [p.id for p in pos_by_fen.values()]
                incoming_ids = {
                    r[0] for r in self.session.query(Move.to_position_id)
                    .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                    .filter(Move.to_position_id.in_(pos_ids))
                    .distinct().all()
                }
                outgoing_ids = {
                    r[0] for r in self.session.query(Move.from_position_id)
                    .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                    .filter(Move.from_position_id.in_(pos_ids))
                    .distinct().all()
                }

                for uci, move, next_fen in candidates:
                    pos = pos_by_fen.get(next_fen)
                    if not pos:
                        continue
                    has_variation = any([pos.variation_1, pos.variation_2, pos.variation_3,
                                         pos.cached_v1, pos.cached_v2])
                    if has_variation or (pos.id in incoming_ids) or (pos.id in outgoing_ids):
                        san = board.san(move)
                        v_name = (pos.variation_1 or pos.cached_v1 or
                                  pos.variation_2 or pos.cached_v2 or tr_ui("creator.variant_default", "Variante"))
                        results.append({
                            "move_uci": uci,
                            "move_san": san,
                            "target_fen": next_fen,
                            "variation_name": v_name,
                        })

        if hasattr(self, "_outgoing_transpositions_cache"):
            self._outgoing_transpositions_cache[clean_current] = results
        return results

    def find_incoming_transpositions(self, current_fen):
        """Find all repertoire paths (from other move orders) that also reach current_fen.
        Excludes the 'main' path that the current board history represents.
        Returns list of {variation_name, arriving_move_san, arriving_move_uci,
                          parent_variation_name, path_length}."""
        if not self.session: return []

        clean_fen = self._normalize_fen(current_fen)
        positions = self.session.query(Position).filter(
            Position.fen.op('GLOB')(clean_fen + "*")
        ).all()

        results = []
        seen_move_ids = set()
        incoming_moves = []
        for pos in positions:
            incoming = (
                self.session.query(Move)
                .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                .filter(Move.to_position_id == pos.id)
                .all()
            )
            for m in incoming:
                if m.id not in seen_move_ids:
                    seen_move_ids.add(m.id)
                    incoming_moves.append((pos, m))

        if incoming_moves:
            parent_ids = list({m.from_position_id for _, m in incoming_moves if m.from_position_id is not None})
            parent_pos_map = {}
            depth_count_map = {}
            for i in range(0, len(parent_ids), 900):
                chunk = parent_ids[i:i + 900]
                for p in self.session.query(Position).filter(Position.id.in_(chunk)).all():
                    parent_pos_map[p.id] = p
                for to_id, cnt in (
                    self.session.query(Move.to_position_id, func.count(RepertoireMove.id))
                    .join(RepertoireMove, RepertoireMove.move_id == Move.id)
                    .filter(Move.to_position_id.in_(chunk))
                    .group_by(Move.to_position_id)
                    .all()
                ):
                    depth_count_map[to_id] = cnt

            for pos, m in incoming_moves:
                parent_pos = parent_pos_map.get(m.from_position_id)
                parent_vname = ""
                if parent_pos:
                    parent_vname = (parent_pos.variation_1 or parent_pos.cached_v1 or
                                    parent_pos.variation_2 or parent_pos.cached_v2 or "")

                target_vname = (pos.variation_1 or pos.cached_v1 or
                                pos.variation_2 or pos.cached_v2 or tr_ui("creator.variant_default", "Variante"))

                results.append({
                    "variation_name": target_vname,
                    "parent_variation_name": parent_vname,
                    "arriving_move_san": m.san,
                    "arriving_move_uci": m.uci,
                    "from_position_id": m.from_position_id,
                    "priority": m.priority_score or 0,
                    "depth": depth_count_map.get(m.from_position_id, 0),
                })

        # Sort by priority descending so most-played paths come first
        results.sort(key=lambda x: x["priority"], reverse=True)
        return results

    def find_direct_transpositions(self, fen, exclude_path=None):
        """Legacy wrapper — delegates to find_incoming_transpositions."""
        return self.find_incoming_transpositions(fen)

    def find_engine_approved_transpositions(self, start_fen, pvs):
        """
        Takes a list of engine PVs and checks if any FEN in those paths exists in the repertoire.
        Each PV is a dict: {score (cp), moves (list of UCI strings)}.
        Returns a de-duplicated list of matching sequences, sorted by eval descending.
        """
        if not self.session: return []

        seen_fens = set()
        results = []
        for pv_data in pvs:
            score = pv_data.get("score", 0)
            moves = pv_data.get("moves", [])

            board = chess.Board(start_fen)
            current_path_sans = []
            current_path_ucis = []

            for move_uci in moves:
                try:
                    move = chess.Move.from_uci(move_uci)
                    san = board.san(move)
                    board.push(move)
                    current_path_sans.append(san)
                    current_path_ucis.append(move_uci)

                    target_fen = self._normalize_fen(board.fen())

                    # Skip if we already found this target FEN from another PV
                    if target_fen in seen_fens:
                        continue

                    pos = self.session.query(Position).filter(
                        Position.fen.op('GLOB')(target_fen + "*")
                    ).first()
                    if pos:
                        is_in_repo = (
                            self.session.query(RepertoireMove)
                            .join(Move)
                            .filter(Move.to_position_id == pos.id)
                            .count() > 0
                        )
                        if is_in_repo:
                            v_name = (pos.variation_1 or pos.cached_v1 or
                                      pos.variation_2 or pos.cached_v2 or tr_ui("creator.variant_default", "Variante"))
                            results.append({
                                "sequence": " ".join(current_path_sans),
                                "move_ucis": list(current_path_ucis),
                                "move_sans": list(current_path_sans),
                                "target_fen": target_fen,
                                "variation_name": v_name,
                                "eval": score,
                                "moves_count": len(current_path_ucis),
                            })
                            seen_fens.add(target_fen)
                            # Stop at first hit within this PV so we don't find
                            # a transposition deeper than necessary
                            break
                except Exception as e:
                    import logging
                    logging.error(f"Error in transposition path verification: {e}")
                    break

        results.sort(key=lambda x: x["eval"], reverse=True)
        return results

    def _build_pgn_tree(self, node, pid, vp, vg, line, cb, max_l, transpos_mode=2, language='en'):
        # Prevent infinite loops from actual cycles
        if pid in vp: 
            node.comment = f"{node.comment} (Cycle)" if node.comment else "(Cycle)"
            return
            
        # Transposition handling logic
        if vg is not None:
            if pid in vg:
                if transpos_mode == 2:
                    # Cut off and add comment pointing to the original line
                    comment_text = f"Position wird genauer betrachtet in dieser Zugreihenfolge: {vg[pid]}"
                    node.comment = f"{node.comment} | {comment_text}" if node.comment else comment_text
                # If transpos_mode == 1, we just cut off and do nothing (no comment)
                return
            # First time seeing this position, record its line
            vg[pid] = line
            
        vp.add(pid)
        
        # USE PRE-FETCHED CACHE
        moves = self.export_moves_cache.get(pid, [])
        board = node.board()
        repo_c = self.get_repertoire_color()
        for m_db in moves:
            is_p = (board.turn == chess.WHITE and repo_c == 'w') or (board.turn == chess.BLACK and repo_c == 'b')
            inc = True
            if max_l is not None:
                if is_p:
                    rm = self.export_rep_cache.get(m_db.id)
                    if not rm or rm.level > max_l: inc = False
                else:
                    # Are there any repertoire responses to this move?
                    child_moves = self.export_moves_cache.get(m_db.to_position_id, [])
                    has_valid_response = False
                    for child in child_moves:
                        crm = self.export_rep_cache.get(child.id)
                        if crm and crm.level <= max_l:
                            has_valid_response = True
                            break
                    if not has_valid_response: inc = False
                        
            if not inc: continue
            
            if cb:
                self._export_count += 1
                if self._export_count % 50 == 0 and cb(self._export_count): raise InterruptedError()
            
            m = chess.Move.from_uci(m_db.uci)
            new = node.add_variation(m)
            
            if m_db.nag: new.nags.add(m_db.nag)
            
            # Position comment is already loaded via eager loading
            np = m_db.to_position
            if np and np.comment:
                if language == 'multilingual':
                    cdict = get_multilingual_comment_dict(np.comment)
                    if len(cdict) > 1:
                        new.comment = " ".join([f"[:{k}] {v}" for k, v in cdict.items()])
                    else:
                        new.comment = parse_comment(np.comment, 'de')
                else:
                    c = parse_comment(np.comment, language)
                    if not c:
                        cdict = get_multilingual_comment_dict(np.comment) if np.comment.startswith("{") else {}
                        c = cdict.get("en") or cdict.get("de") or (next(iter(cdict.values())) if cdict else np.comment)
                    new.comment = c
            
            mn = board.fullmove_number
            san = localize_san(m_db.san, language)
            seg = f"{mn}. {san}" if board.turn == chess.WHITE else (f"{mn}... {san}" if not line else san)
            
            self._build_pgn_tree(new, m_db.to_position_id, vp, vg, f"{line} {seg}".strip(), cb, max_l, transpos_mode, language=language)
            
        vp.remove(pid)
