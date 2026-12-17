import os

from opening_fenix.core.services.import_service import import_pgn_to_db
from opening_fenix.core.utils import get_repertoire_db_path, get_user_dir


def test_autouse_isolate_user_dir_active(tmp_path):
    user_dir = get_user_dir()
    assert os.path.isabs(user_dir)
    assert "fenix_user" in user_dir


def test_import_pgn_does_not_leak_assets_to_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pgn_file = tmp_path / "sample.pgn"
    pgn_file.write_text('[Event "Test"]\n\n1. e4 e5 2. Nf3 *\n', encoding="utf-8")

    repo_name = "LeakCheckRepo"
    ok, msg = import_pgn_to_db(str(pgn_file), repo_name, "w", "Basics", 1)
    assert ok, msg

    # CWD must stay completely clean
    assert not (tmp_path / repo_name).exists()

    # Assets must be created inside the repertoire's actual folder
    repo_dir = os.path.dirname(get_repertoire_db_path(repo_name))
    assert os.path.isfile(os.path.join(repo_dir, "Model Games.pgn"))
    assert os.path.isfile(os.path.join(repo_dir, "Typical Motives.pgn"))
    assert os.path.isdir(os.path.join(repo_dir, "Tactics"))
