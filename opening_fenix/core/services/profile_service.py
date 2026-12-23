import os
import sqlite3
from opening_fenix.core import utils
from opening_fenix.core.logger import logger

def update_repertoire_name_globally(old_name: str, new_name: str):
    """
    Scans all profile databases in the profiles/ directory and updates the 
    repertoire_name reference to ensure learning progress is preserved.
    """
    profiles_dir = os.path.join(utils.get_user_dir(), "profiles")
    if not os.path.exists(profiles_dir):
        logger.warning(f"Profiles directory not found at {profiles_dir}")
        return

    profile_files = [f for f in os.listdir(profiles_dir) if f.endswith(".db")]
    
    updated_count = 0
    for pf in profile_files:
        db_path = os.path.join(profiles_dir, pf)
        conn = None
        try:
            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()

            cursor.execute(
                "UPDATE training_data SET repertoire_name = ? WHERE repertoire_name = ?",
                (new_name, old_name)
            )
            training_rows = cursor.rowcount

            cursor.execute(
                "UPDATE user_repertoire_settings SET repertoire_name = ? WHERE repertoire_name = ?",
                (new_name, old_name)
            )
            settings_rows = cursor.rowcount

            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('imported_games', 'user_deviation_items')"
            )
            existing_tables = {row[0] for row in cursor.fetchall()}
            if "imported_games" in existing_tables:
                cursor.execute(
                    "UPDATE imported_games SET matched_repertoire = ? WHERE matched_repertoire = ?",
                    (new_name, old_name)
                )
            if "user_deviation_items" in existing_tables:
                cursor.execute(
                    "UPDATE user_deviation_items SET repertoire_name = ? WHERE repertoire_name = ?",
                    (new_name, old_name)
                )

            conn.commit()

            if training_rows > 0 or settings_rows > 0:
                logger.info(f"Updated profile '{pf}': {training_rows} training records, {settings_rows} settings.")
                updated_count += 1

        except Exception as e:
            logger.error(f"Failed to update profile '{pf}' during repertoire rename: {e}")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    logger.info(f"Global profile update complete. {updated_count} profiles modified.")


def delete_repertoire_from_profiles_globally(repo_name: str) -> int:
    """
    Scans all profile databases in the profiles/ directory and deletes any
    user_repertoire_settings and training_data entries for the given repertoire.
    Also cleans up active in-memory Qt training sessions.
    Returns the number of profiles modified.
    """
    if not repo_name:
        return 0

    profiles_dir = os.path.join(utils.get_user_dir(), "profiles")
    if not os.path.exists(profiles_dir):
        return 0

    profile_files = [f for f in os.listdir(profiles_dir) if f.endswith(".db")]
    modified_count = 0

    for pf in profile_files:
        db_path = os.path.join(profiles_dir, pf)
        conn = None
        try:
            conn = sqlite3.connect(db_path, timeout=5)
            cursor = conn.cursor()

            cursor.execute(
                "DELETE FROM user_repertoire_settings WHERE repertoire_name = ?",
                (repo_name,)
            )
            urs_count = cursor.rowcount

            cursor.execute(
                "DELETE FROM training_data WHERE repertoire_name = ?",
                (repo_name,)
            )
            td_count = cursor.rowcount

            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('imported_games', 'user_deviation_items')"
            )
            existing_tables = {row[0] for row in cursor.fetchall()}
            if "user_deviation_items" in existing_tables:
                cursor.execute(
                    "DELETE FROM user_deviation_items WHERE repertoire_name = ?",
                    (repo_name,)
                )
            if "imported_games" in existing_tables:
                cursor.execute(
                    "UPDATE imported_games SET matched_repertoire = NULL WHERE matched_repertoire = ?",
                    (repo_name,)
                )

            conn.commit()

            if urs_count > 0 or td_count > 0:
                logger.info(f"Cleaned up deleted repertoire '{repo_name}' from profile '{pf}' ({urs_count} settings, {td_count} training rows).")
                modified_count += 1
        except Exception as e:
            logger.error(f"Failed to clean up profile '{pf}' for deleted repertoire '{repo_name}': {e}")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    # Also clean up any active in-memory Qt sessions and caches via registered lifecycle hooks
    try:
        from opening_fenix.core.events import app_events
        app_events.emit_repertoire_deleted(repo_name)
    except Exception:
        pass

    logger.info(f"Global profile deletion complete for '{repo_name}'. {modified_count} profiles modified.")
    return modified_count
