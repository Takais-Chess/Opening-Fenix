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


class LocalizedExporter(chess.pgn.StringExporter):
    def __init__(self, language='en', **kwargs):
        super().__init__(**kwargs)
        self.language = language
        
    def visit_move(self, board, move):
        if self.language == 'en':
            return super().visit_move(board, move)
            
        # Standard PGN logic with localized SAN
        # We ensure move numbers and spaces are correctly placed
        if board.turn == chess.WHITE:
            self.write_token(str(board.fullmove_number) + ". ")
        elif self.force_movenumber:
            self.write_token(str(board.fullmove_number) + "... ")

        san = localize_san(board.san(move), self.language)
        self.write_token(san + " ")
        self.force_movenumber = False


class DiagnosticMixin:
    def get_repertoire_structure_tree(self, lang=None):
        """Returns cached 3-level variation tree data with anchor FENs, priority, and cumulative level move counts."""
        from opening_fenix.core.services.variation_tree_builder import build_variation_tree_data
        lang_key = (lang or "").lower()
        if not hasattr(self, "_structure_tree_cache"):
            self._structure_tree_cache = {}
        if self.session and lang_key in self._structure_tree_cache:
            return self._structure_tree_cache[lang_key]
        data = build_variation_tree_data(self.session, lang=lang)
        if self.session:
            self._structure_tree_cache[lang_key] = data
        return data

    def get_repertoire_structure(self, lang=None):
        if not self.session:
            return []
        return self.get_repertoire_structure_tree(lang=lang).get("nodes", [])

    def _get_pos_prio(self, pid):
        if not self.session or not pid: return 0.0
        cache_key = f"pos_prio_{pid}"
        if hasattr(self, "_ui_cache") and cache_key in self._ui_cache:
            return self._ui_cache[cache_key]
        rows = (
            self.session.query(Move.id, Move.from_position_id, Move.priority_score)
            .filter(Move.to_position_id == pid)
            .all()
        )
        if not rows:
            val = 0.0
        else:
            from opening_fenix.core.services.priority_service import (
                _get_rep_move_activity_sets,
                _is_move_active_for_turn,
                _norm_fen4,
            )
            m_ids = [r[0] for r in rows]
            active_ids, inactive_ids = _get_rep_move_activity_sets(self.session, m_ids)
            from_ids = list({r[1] for r in rows if r[1]})
            from_fens = {}
            if from_ids:
                for fid, ffen in self.session.query(Position.id, Position.fen).filter(Position.id.in_(from_ids)).all():
                    from_fens[fid] = _norm_fen4(ffen) if ffen else ""
            color_meta = self.session.query(Metadata).filter_by(key="color").first()
            user_turn_char = (color_meta.value[0].lower() if (color_meta and color_meta.value) else "w")
            active_scores = [
                (prio or 0.0)
                for mid, fid, prio in rows
                if _is_move_active_for_turn(mid, from_fens.get(fid, ""), user_turn_char, active_ids, inactive_ids)
            ]
            val = min(1.0, sum(active_scores)) if active_scores else 0.0
        if hasattr(self, "_ui_cache"):
            self._ui_cache[cache_key] = val
        return val

    def get_repertoire_info(self, fast_only=False):
        if not self.session: return {"name": self.active_repo_name, "levels": [], "depth": "N/A", "elo": "N/A", "moves": "N/A", "description": "", "coverage_pct": 0}
        levels = self.get_repertoire_levels()
        def gm(k, d): m = self.session.query(Metadata).filter_by(key=k).first(); return m.value if m else d
        
        elo_cat = gm("elo", "high")
        description = gm("description", "")

        if fast_only:
            return {
                "name": self.active_repo_name,
                "levels": [l['name'] for l in levels],
                "depth": "Laden...",
                "elo": elo_cat,
                "coverage_pct": 0,
                "moves": "Laden...",
                "description": description
            }

        moves = self.session.query(RepertoireMove.move_id).distinct().count()

        # Inline analysis status using the existing session (avoids opening a new DatabaseManager on every refresh)
        player_color = gm("color", "w")
        turn_filter = Position.fen.like(f'% {player_color} %')
        stats = self.session.query(
            func.count(Position.id),
            func.count(Position.analysis_depth),
            func.min(Position.analysis_depth),
            func.max(Position.analysis_depth)
        ).filter(turn_filter).first()
        
        total, analyzed_count, min_depth, max_depth = stats
        if total == 0:
            analysis_status = tr_ui("analysis.no_player_moves", "Keine Spielerzüge")
        elif analyzed_count == 0:
            analysis_status = tr_ui("analysis.not_analyzed", "Nicht analysiert")
        elif analyzed_count < total:
            analysis_status = tr_ui("analysis.partially_analyzed", "Teilweise analysiert")
        elif min_depth == max_depth:
            analysis_status = tr_ui("analysis.depth", "Tiefe: {depth}", depth=min_depth)
        else:
            analysis_status = tr_ui("analysis.depth_range", "Tiefe: Zwischen {min} und {max}", min=min_depth, max=max_depth)

        # Calculate coverage % - Join with positions to ensure we only count what belongs to this repo
        total_p = self.session.query(Position.id).count()
        # Ensure we only count LichessData that corresponds to a position actually in our DB
        covered_p = self.session.query(Position.id).join(LichessData, Position.fen == LichessData.fen).filter(LichessData.elo_range == elo_cat).count()

        coverage_pct = (covered_p / total_p * 100.0) if total_p > 0 else 0.0

        return {
            "name": self.active_repo_name,
            "levels": [l['name'] for l in levels],
            "depth": analysis_status,
            "elo": elo_cat,
            "coverage_pct": coverage_pct,
            "moves": moves,
            "description": description
        }

    def get_repertoire_color(self):
        if not self.session: return 'w'
        cached = self._ui_cache.get("__repo_color__")
        if cached is not None:
            return cached
        m = self.session.query(Metadata).filter_by(key="color").first()
        val = m.value if m else 'w'
        self._ui_cache["__repo_color__"] = val
        return val

    def scan_and_update_metadata(self):
        if not self.session: return
        from opening_fenix.core.utils import parse_elo_list, serialize_elo_list
        found = parse_elo_list([e[0] for e in self.session.query(LichessData.elo_range).distinct().all()])
        m = self.session.query(Metadata).filter_by(key="lichess_elo").first()
        m_all = self.session.query(Metadata).filter_by(key="lichess_elos").first()
        if found:
            if not m_all: m_all = Metadata(key="lichess_elos"); self.session.add(m_all)
            m_all.value = serialize_elo_list(found)
            # Keep the primary/default Elo if still valid, otherwise fall back to the first available
            if not m: m = Metadata(key="lichess_elo"); self.session.add(m)
            if (m.value or "").strip() not in found:
                m.value = found[0]
                try:
                    from opening_fenix.core.services.priority_service import sync_move_priorities_to_default_elo
                    self.session.flush()
                    sync_move_priorities_to_default_elo(self.session, found[0])
                except Exception:
                    pass
        else:
            if m: self.session.delete(m)
            if m_all: self.session.delete(m_all)
        self.session.commit()

    def delete_lichess_data(self, elo_category=None):
        if not self.session: return False, "No repo."
        try:
            query = self.session.query(LichessData)
            mp_query = self.session.query(MovePriority)
            if elo_category:
                query = query.filter_by(elo_range=elo_category)
                mp_query = mp_query.filter_by(elo_range=elo_category)
            n = query.delete()
            mp_query.delete()
            self.set_meta("cov_cache_count", "-1")
            self.session.commit()
            self.scan_and_update_metadata()
            self.clear_cache()
            return True, f"{n} Einträge gelöscht."
        except Exception as e: self.session.rollback(); return False, str(e)

    def cleanup_orphaned_lichess_data(self):
        """Removes all LichessData entries that are no longer referenced by any Position."""
        from opening_fenix.core.services.lichess_service import run_lichess_orphan_cleanup
        success, msg = run_lichess_orphan_cleanup(self.active_repo_name)
        if success:
            self.clear_cache()
            # Extract count from message "X Einträge bereinigt."
            try:
                return int(msg.split(" ")[0])
            except:
                return 0
        return 0

    def delete_repertoire(self):
        if not self.active_repo_name: return False, "No active repo."
        n = self.active_repo_name
        self.close()
        import gc
        gc.collect()
        from opening_fenix.core.data_tools import delete_repertoire_db
        return delete_repertoire_db(n)

    def estimate_pgn_export(self, start=None, transpos_mode=2, max_l=None):
        """Fast DAG / tree size estimation for PGN export without building chess.pgn objects."""
        if not self.session:
            return {
                "estimated_moves": 0,
                "transposition_cuts": 0,
                "expansion_factor": 1.0,
                "estimated_size_mb": 0.0,
                "risk_level": "safe",
                "base_moves": 0
            }
        if start is None:
            start = chess.STARTING_FEN
        clean_start = " ".join(start.strip().split()[:4])

        # Check cached estimation first (invalidated automatically on clear_cache / commit)
        est_cache_key = f"est_pgn_{clean_start}_{transpos_mode}_{max_l}"
        cached_est = self._ui_cache.get(est_cache_key)
        if cached_est is not None:
            return dict(cached_est)

        pos = self._get_pos_by_fen(clean_start)
        if not pos:
            return {
                "estimated_moves": 0,
                "transposition_cuts": 0,
                "expansion_factor": 1.0,
                "estimated_size_mb": 0.0,
                "risk_level": "safe",
                "base_moves": 0
            }

        # Reuse cached lightweight adjacency snapshot loaded via raw SQL (avoids ORM Row overhead)
        graph_cache = getattr(self, "_export_graph_cache", None)
        if self.session.new or self.session.dirty or self.session.deleted:
            self.session.flush()
            graph_cache = None

        if graph_cache is None:
            conn = self.session.connection()
            all_moves = conn.exec_driver_sql(
                "SELECT id, from_position_id, to_position_id FROM moves"
            ).fetchall()
            moves_by_from = {}
            for mid, fid, tid in all_moves:
                bucket = moves_by_from.get(fid)
                if bucket is None:
                    moves_by_from[fid] = [(mid, tid)]
                else:
                    bucket.append((mid, tid))
            graph_cache = {"moves_by_from": moves_by_from, "rep_cache": None}
            self._export_graph_cache = graph_cache

        moves_by_from = graph_cache["moves_by_from"]
        rep_cache = None
        if max_l is not None:
            rep_cache = graph_cache["rep_cache"]
            if rep_cache is None:
                conn = self.session.connection()
                rep_rows = conn.exec_driver_sql(
                    "SELECT move_id, level FROM repertoire_moves"
                ).fetchall()
                rep_cache = dict(rep_rows)
                graph_cache["rep_cache"] = rep_cache

        repo_c = self.get_repertoire_color()

        start_is_white = True
        parts = start.split()
        if len(parts) > 1 and parts[1] == 'b':
            start_is_white = False

        def is_move_allowed(mid, to_pid, is_white):
            if max_l is None:
                return True
            is_player = (is_white and repo_c == 'w') or ((not is_white) and repo_c == 'b')
            if is_player:
                lvl = rep_cache.get(mid)
                return lvl is not None and lvl <= max_l
            else:
                for cmid, _ in moves_by_from.get(to_pid, ()):
                    clvl = rep_cache.get(cmid)
                    if clvl is not None and clvl <= max_l:
                        return True
                return False

        visited_global = set()
        cuts = 0
        m2_nodes = 0

        if max_l is None:
            # Fast iterative DFS when all levels are exported (default ExportDialog open path)
            stack = [pos.id]
            while stack:
                pid = stack.pop()
                if pid in visited_global:
                    cuts += 1
                    continue
                visited_global.add(pid)
                children = moves_by_from.get(pid)
                if children:
                    m2_nodes += len(children)
                    for _, tid in reversed(children):
                        stack.append(tid)
        else:
            stack = [(pos.id, start_is_white)]
            while stack:
                pid, is_white = stack.pop()
                if pid in visited_global:
                    cuts += 1
                    continue
                visited_global.add(pid)
                children = moves_by_from.get(pid)
                if children:
                    next_white = not is_white
                    for mid, tid in reversed(children):
                        if is_move_allowed(mid, tid, is_white):
                            m2_nodes += 1
                            stack.append((tid, next_white))

        if transpos_mode in (1, 2):
            est_size_mb = (m2_nodes * 68) / (1024 * 1024)
            res = {
                "estimated_moves": m2_nodes,
                "transposition_cuts": cuts,
                "expansion_factor": 1.0,
                "estimated_size_mb": round(est_size_mb, 2),
                "risk_level": "safe",
                "base_moves": m2_nodes
            }
            self._ui_cache[est_cache_key] = res
            return dict(res)

        # transpos_mode == 0: Full DAG tree expansion via memoized DP
        dp = {}
        visiting = set()

        def get_subtree(pid, is_white):
            key = (pid, is_white)
            if key in dp:
                return dp[key]
            if key in visiting:
                return 0  # cycle back-edge cutoff
            visiting.add(key)
            tot = 0
            for mid, tid in moves_by_from.get(pid, ()):
                if not is_move_allowed(mid, tid, is_white):
                    continue
                tot += 1 + get_subtree(tid, not is_white)
            visiting.remove(key)
            dp[key] = tot
            return tot

        expanded_nodes = get_subtree(pos.id, start_is_white)
        expansion_factor = expanded_nodes / max(m2_nodes, 1)
        est_size_mb = (expanded_nodes * 65) / (1024 * 1024)

        if expanded_nodes > 100_000 or expansion_factor > 3.0 or est_size_mb > 10.0:
            risk = "critical"
        elif expanded_nodes > 25_000 or expansion_factor > 1.5 or est_size_mb > 2.0:
            risk = "moderate"
        else:
            risk = "safe"

        res = {
            "estimated_moves": expanded_nodes,
            "transposition_cuts": cuts,
            "expansion_factor": round(expansion_factor, 1),
            "estimated_size_mb": round(est_size_mb, 1),
            "risk_level": risk,
            "base_moves": m2_nodes
        }
        self._ui_cache[est_cache_key] = res
        return dict(res)

    def export_pgn(self, start=None, transpos_mode=2, cb=None, max_l=None, language='en'):
        if not self.session: return None
        if start is None: start = chess.STARTING_FEN
        clean_start = " ".join(start.strip().split()[:4])
        pos = self.session.query(Position).filter_by(fen=clean_start).first()
        if not pos:
            # Fallback for old databases
            pos = self.session.query(Position).filter(Position.fen.op('GLOB')(f"{clean_start}*")).first()
            if not pos: return None
        
        # PRE-FETCH OPTIMIZATION for PGN export
        all_moves = self.session.query(Move).options(joinedload(Move.to_position)).all()
        rep_moves = self.session.query(RepertoireMove).all()
        
        self.export_moves_cache = {}
        for m in all_moves:
            if m.from_position_id not in self.export_moves_cache:
                self.export_moves_cache[m.from_position_id] = []
            self.export_moves_cache[m.from_position_id].append(m)
            
        for k in self.export_moves_cache:
            self.export_moves_cache[k].sort(key=lambda x: x.priority_score, reverse=True)
            
        self.export_rep_cache = {rm.move_id: rm for rm in rep_moves}
        
        game = chess.pgn.Game(); game.headers["Event"] = self.active_repo_name; self._export_count = 0
        try:
            if " ".join(start.split(" ")[:4]) != "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR":
                game.headers["FEN"] = start; game.setup(chess.Board(start))
                hist = self._get_history_for_pos(pos.id)
                if hist:
                    game.headers["FEN"] = chess.STARTING_FEN; game.setup(chess.Board()); node = game; board = game.board()
                    for uci in hist:
                        m = chess.Move.from_uci(uci)
                        if m in board.legal_moves: node = node.add_variation(m); board.push(m)
                        else: break
                    self._build_pgn_tree(node, pos.id, set(), {} if transpos_mode > 0 else None, "", cb, max_l, transpos_mode, language=language)
                    
                    # Clean up cache
                    del self.export_moves_cache
                    del self.export_rep_cache
                    return game.accept(LocalizedExporter(language=language, headers=True, variations=True, comments=True))
                    
            self._build_pgn_tree(game, pos.id, set(), {} if transpos_mode > 0 else None, "", cb, max_l, transpos_mode, language=language)
            
            # Clean up cache
            del self.export_moves_cache
            del self.export_rep_cache
            return game.accept(LocalizedExporter(language=language, headers=True, variations=True, comments=True))
        except InterruptedError: return None

    def export_db(self, path, start=None):
        if not self.active_repo_name: return False, "No active repo."
        try: shutil.copy2(get_repertoire_db_path(self.active_repo_name), path); return True, "Exported."
        except Exception as e: return False, str(e)

    def scan_and_get_impact(self, uci, fen):
        clean_fen = " ".join(fen.strip().split(" ")[:4])
        pos = self.session.query(Position).filter(Position.fen.like(clean_fen + "%")).first()
        if not pos: return 0, 0
        dm, dp = self.get_delete_impact(pos.id, uci)
        return len(dm), len(dp)

    def get_incoming_moves(self, fen):
        if not self.session: return []
        clean_fen = " ".join(fen.split(" ")[:4])
        positions = self.session.query(Position).filter_by(fen=clean_fen).all()

        active_reachable_ids = set()
        if hasattr(self, "_ensure_active_path_parent_cache"):
            try:
                root_id, _, parent_map = self._ensure_active_path_parent_cache()
                if root_id is not None:
                    active_reachable_ids.add(root_id)
                active_reachable_ids.update(parent_map.keys())
            except Exception:
                active_reachable_ids = set()

        results = []
        for p in positions:
            moves = self.session.query(Move).options(joinedload(Move.from_position)).filter_by(to_position_id=p.id).all()
            for m in moves:
                rep_move = self.session.query(RepertoireMove).filter_by(move_id=m.id).first()
                is_active = bool(rep_move.is_active) if rep_move else False
                is_reachable = bool(
                    rep_move and rep_move.is_active and (not active_reachable_ids or m.from_position_id in active_reachable_ids)
                )
                results.append({
                    "uci": m.uci, "san": m.san, "level": rep_move.level if rep_move else None,
                    "is_active": is_active,
                    "is_reachable": is_reachable,
                    "parent_fen": m.from_position.fen if m.from_position else "Unknown",
                    "to_pos_id": p.id, "move_id": m.id
                })
        return results

    def manually_fix_gap(self, move_id):
        if not self.session: return
        rm = self.session.query(RepertoireMove).filter_by(move_id=move_id).first()
        if not rm:
            self.session.add(RepertoireMove(move_id=move_id, level=1))
            self.session.commit()
            self.clear_cache()

    def run_diagnostic(self):
        if not self.session: return {"schema": [], "gaps": 0, "duplicates": 0, "orphans": 0, "level_inconsistencies": 0}
        
        result = {}
        
        # 1. Check Schema (Missing Columns from old versions)
        missing_columns = []
        try:
            with self.db_manager.engine.connect() as conn:
                res = conn.execute(text("PRAGMA table_info(positions)"))
                pos_cols = [row[1] for row in res.fetchall()]
                for col in ['variation_3', 'cached_v1', 'cached_v2', 'cached_v3']:
                    if col not in pos_cols: missing_columns.append(f"positions.{col}")
                    
                res = conn.execute(text("PRAGMA table_info(moves)"))
                move_cols = [row[1] for row in res.fetchall()]
                if 'nag' not in move_cols: missing_columns.append("moves.nag")
        except Exception:
            pass
        result['schema'] = missing_columns

        # 2. Check Gaps
        subq_to = self.session.query(Move.from_position_id).join(RepertoireMove, Move.id == RepertoireMove.move_id).distinct()
        subq_from = self.session.query(Move.to_position_id).join(RepertoireMove, Move.id == RepertoireMove.move_id).distinct()
        start_pos = self.session.query(Position).filter_by(fen="rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -").first()
        start_filter = (Move.from_position_id == start_pos.id) if start_pos else False
        gaps_count = self.session.query(Move).outerjoin(RepertoireMove, Move.id == RepertoireMove.move_id)\
            .filter(RepertoireMove.id == None)\
            .filter((Move.to_position_id.in_(subq_to)) | (Move.from_position_id.in_(subq_from)) | start_filter).count()
        result['gaps'] = gaps_count
            
        # 3. Check FEN Duplicates
        duplicates_count = self.session.query(Position.fen).group_by(Position.fen).having(func.count(Position.id) > 1).count()
        result['duplicates'] = duplicates_count
        
        # 4. Check Orphans (Positions not reachable from start)
        # We do a fast BFS from the start position
        start_fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"
        start_pos = self.session.query(Position).filter_by(fen=start_fen).first()
        
        reachable_ids = set()
        if start_pos:
            queue = [start_pos.id]
            reachable_ids.add(start_pos.id)
            
            # Fetch all moves once into memory to build graph quickly
            all_moves = self.session.query(Move.from_position_id, Move.to_position_id).all()
            graph = {}
            for f_id, t_id in all_moves:
                if f_id not in graph: graph[f_id] = []
                graph[f_id].append(t_id)
                
            # BFS
            head = 0
            while head < len(queue):
                curr = queue[head]
                head += 1
                for nxt in graph.get(curr, []):
                    if nxt not in reachable_ids:
                        reachable_ids.add(nxt)
                        queue.append(nxt)
        
        total_positions = self.session.query(Position).count()
        result['orphans'] = total_positions - len(reachable_ids) if start_pos else 0

        # 5. Check Level Inconsistencies via find_level_mismatches
        from opening_fenix.core.services.hole_finder_service import find_level_mismatches
        mismatches = find_level_mismatches(self.session)
        level_isolated = sum(1 for x in mismatches if x.get("type") == "orphaned_move")
        level_gaps = sum(1 for x in mismatches if x.get("type") == "level_mismatch")
        result['level_inconsistencies'] = len(mismatches)
        result['level_isolated'] = level_isolated
        result['level_gaps'] = level_gaps
        
        # 6. Check Orphaned Lichess Data
        all_lichess_fens = self.session.query(LichessData.fen).distinct().all()
        orphaned_lichess = 0
        for (l_fen,) in all_lichess_fens:
            exists = self.session.query(Position.id).filter(Position.fen.like(l_fen + "%")).first()
            if not exists:
                orphaned_lichess += self.session.query(LichessData).filter_by(fen=l_fen).count()
        result['orphaned_lichess'] = orphaned_lichess

        return result

    def repair_diagnostic_issues(self):
        if not self.session: return
        
        # 1. Repair Schema
        from opening_fenix.core.models import Base
        self.db_manager._migrate_schema(Base)
        
        # 2. Repair Gaps & Enforce Level Consistency
        from opening_fenix.core.services.repair_service import repair_repertoire_health, repair_unassigned_moves
        gaps_fixed, levels_updated = repair_repertoire_health(self.session)
        unassigned_fixed = repair_unassigned_moves(self.session)
        self.session.flush()

        # 3. Repair FEN Duplicates (Merging)
        duplicates = self.session.query(Position.fen).group_by(Position.fen).having(func.count(Position.id) > 1).all()
        for dup in duplicates:
            fen = dup[0]
            positions = self.session.query(Position).filter_by(fen=fen).order_by(Position.id).all()
            if len(positions) > 1:
                keep_pos = positions[0]
                for p in positions[1:]:
                    # Redirect incoming moves
                    inc_moves = self.session.query(Move).filter_by(to_position_id=p.id).all()
                    for m in inc_moves:
                        m.to_position_id = keep_pos.id
                    
                    # Redirect outgoing moves
                    out_moves = self.session.query(Move).filter_by(from_position_id=p.id).all()
                    for m in out_moves:
                        existing = self.session.query(Move).filter_by(from_position_id=keep_pos.id, uci=m.uci).first()
                        if existing:
                            rep_m = self.session.query(RepertoireMove).filter_by(move_id=m.id).first()
                            if rep_m:
                                ex_rep = self.session.query(RepertoireMove).filter_by(move_id=existing.id).first()
                                if not ex_rep:
                                    rep_m.move_id = existing.id
                                else:
                                    self.session.delete(rep_m)
                            self.session.delete(m)
                        else:
                            m.from_position_id = keep_pos.id
                            
                    self.session.delete(p)
                self.session.flush()

        # 4. Repair Orphaned Lichess Data
        self.cleanup_orphaned_lichess_data()

        self.session.commit()
        self.clear_cache()
        return gaps_fixed + levels_updated + unassigned_fixed

    def reset_and_repair_variation_names(self):
        """Clears all cached variation names and recalculates them from the starting position."""
        if not self.session: return
        
        # 1. Clear all cached variation names (Reset)
        self.session.query(Position).update({
            Position.cached_v1: None,
            Position.cached_v2: None,
            Position.cached_v3: None
        })
        self.session.flush()
        
        # 2. Recalculate from starting position
        start_fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq -"
        start_pos = self.session.query(Position).filter_by(fen=start_fen).first()
        
        if start_pos:
            self._update_cached_names_recursive(start_pos)
            
        self.session.commit()
        self.clear_cache()
