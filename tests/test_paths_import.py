"""Home dir selection, prompt overrides, and importing an old folder."""

import sqlite3

from engine import paths
from engine.db import Database
from engine.import_data import DataImportError, import_data

import pytest


def test_home_env_wins(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    assert paths.home_dir() == tmp_path
    assert paths.db_path() == tmp_path / "data" / paths.DB_NAME


def test_installed_copy_uses_localappdata(monkeypatch, tmp_path):
    monkeypatch.delenv(paths.HOME_ENV, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(paths, "is_dev_checkout", lambda: False)
    assert paths.home_dir() == tmp_path / "AgentSwarm" / "home"


def test_edited_prompt_overrides_builtin(tmp_path):
    rel = "prompts/planner.md"
    assert paths.prompt_file(tmp_path, rel) == paths.APP_DIR / rel
    own = tmp_path / rel
    own.parent.mkdir(parents=True)
    own.write_text("mine", encoding="utf-8")
    assert paths.prompt_file(tmp_path, rel) == own


def _old_folder(tmp_path):
    old = tmp_path / "old"
    (old / "config" / "defaults").mkdir(parents=True)
    (old / "config" / "projects.yaml").write_text("projects: {}\n", encoding="utf-8")
    (old / "config" / "defaults" / "roles.yaml").write_text("roles: {}\n", encoding="utf-8")
    db = Database(old / "data" / paths.DB_NAME)
    task = db.create_task(project_slug="demo", title="t", workflow_id="bugfix-fast")
    result = old / "data" / "runs" / task.id / "r1" / "result.json"
    result.parent.mkdir(parents=True)
    result.write_text("{}", encoding="utf-8")
    db.create_run(run_id="r1", task_id=task.id, role="implementer", provider="claude",
                  prompt_path=str(result.with_name("prompt.md")), result_path=str(result))
    db.create_run(run_id="r2", task_id=task.id, role="implementer", provider="claude",
                  prompt_path=str(result.with_name("prompt.md")), result_path=str(result))
    with sqlite3.connect(old / "data" / paths.DB_NAME) as conn:
        conn.execute("update runs set finished_at = '2026-01-01T00:00:00+00:00' where run_id = 'r1'")
    (old / "projects" / "demo").mkdir(parents=True)
    (old / "projects" / "demo" / "AGENTS.override.md").write_text("rules", encoding="utf-8")
    (old / "prompts").mkdir()
    (old / "prompts" / "planner.md").write_bytes((paths.APP_DIR / "prompts" / "planner.md").read_bytes())
    (old / "prompts" / "reviewer.md").write_text("edited", encoding="utf-8")
    return old


def test_import_copies_and_rewrites_paths(tmp_path):
    old = _old_folder(tmp_path)
    home = tmp_path / "home"
    report = import_data(old, home)
    assert (home / "config" / "projects.yaml").exists()
    assert not (home / "config" / "defaults").exists()
    assert (home / "data" / "runs").is_dir()
    assert (home / "projects" / "demo" / "AGENTS.override.md").exists()
    assert report["edited_prompts"] == ["prompts/reviewer.md"]
    assert report["paths_rewritten"] >= 2
    conn = sqlite3.connect(home / "data" / paths.DB_NAME)
    (done_path,) = conn.execute("select result_path from runs where run_id = 'r1'").fetchone()
    (running_path,) = conn.execute("select result_path from runs where run_id = 'r2'").fetchone()
    conn.close()
    assert done_path.startswith(str((home / "data").resolve()))
    # A running agent still writes to the old folder.
    assert running_path.startswith(str((old / "data").resolve()))


def test_import_refuses_existing_data(tmp_path):
    old = _old_folder(tmp_path)
    home = tmp_path / "home"
    import_data(old, home)
    with pytest.raises(DataImportError):
        import_data(old, home)
    import_data(old, home, force=True)
