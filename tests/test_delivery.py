"""After a merge: pull into the project's checkout, personal builds, build confirmation, archive."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from engine import delivery
from engine.config_loader import load_config
from engine.db import Database
from engine.delivery import (
    DeliveryError,
    after_merge,
    archive_done,
    build_failure_section,
    confirm_build,
    pull_fast_forward,
    start_build,
    unarchive_task,
)
from engine.models import TaskStatus
from engine.task_actions import ActionError, move_task, resolve_task
from tests.conftest import write_sample_config


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _commit(repo: Path, name: str, text: str, message: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def env(tmp_path: Path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "develop", str(origin)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True)
    for repo in (seed,):
        git(repo, "config", "user.email", "t@local")
        git(repo, "config", "user.name", "t")
    git(seed, "checkout", "-q", "-b", "develop")
    _commit(seed, "a.txt", "1", "init")
    git(seed, "push", "-q", "origin", "develop")
    local = tmp_path / "local"
    subprocess.run(["git", "clone", "-q", "-b", "develop", str(origin), str(local)], check=True)
    git(local, "config", "user.email", "t@local")
    git(local, "config", "user.name", "t")

    cfg = load_config(write_sample_config(tmp_path / "config"))
    project = cfg.projects["demo-game"]
    project["local_path"] = str(local)
    project["auto_pull"] = False
    # A fake build: writes an APK and touches a tracked file like Unity's version bump does.
    script = tmp_path / "fake_build.py"
    script.write_text(
        "from pathlib import Path\n"
        "Path('Builds').mkdir(exist_ok=True)\n"
        "Path('Builds/game.apk').write_bytes(b'apk')\n"
        "Path('a.txt').write_text('changed by build')\n",
        encoding="utf-8",
    )
    project["build"] = {"command": f'"{sys.executable}" "{script}"'}
    db = Database(tmp_path / "data" / "agent_hq.db")
    return {"cfg": cfg, "db": db, "seed": seed, "local": local, "tmp": tmp_path}


def _merged_task(db, cfg, sha: str | None, title="Feature"):
    task = db.create_task(
        project_slug="demo-game", title=title, workflow_id="bugfix-fast",
        status=TaskStatus.READY_FOR_HUMAN.value, base_branch="develop",
    )
    db.update_task(task.id, mr_iid=7, branch_name="agent/x", worktree_selector="id:r::old")
    return after_merge(db, cfg, db.get_task(task.id), merge_sha=sha, pull=False)


def test_merge_moves_unity_task_to_unity_test_and_web_task_to_done(env):
    cfg, db = env["cfg"], env["db"]
    task = _merged_task(db, cfg, "abc")
    assert task.status == TaskStatus.UNITY_TEST.value and task.merge_commit_sha == "abc" and task.merged_at
    cfg.projects["demo-game"]["project_type"] = "web"
    other = _merged_task(db, cfg, "def", "Web feature")
    assert other.status == TaskStatus.DONE.value
    assert delivery.workspace_of({"project_type": "app"}) == "app"
    assert delivery.workspace_of({"project_type": "general"}) == "web"


def test_pull_is_fast_forward_only_and_never_touches_local_work(env):
    project, seed, local = env["cfg"].projects["demo-game"], env["seed"], env["local"]
    new_sha = _commit(seed, "b.txt", "2", "feature")
    git(seed, "push", "-q", "origin", "develop")

    ok, note = pull_fast_forward(project, "main")
    assert not ok and "nhánh `develop`" in note

    (local / "a.txt").write_text("my work", encoding="utf-8")
    ok, note = pull_fast_forward(project, "develop")
    assert not ok and "sửa dở" in note
    git(local, "checkout", "--", "a.txt")

    ok, note = pull_fast_forward(project, "develop")
    assert ok and git(local, "rev-parse", "HEAD") == new_sha

    _commit(local, "c.txt", "local", "local only")
    _commit(seed, "d.txt", "remote", "remote only")
    git(seed, "push", "-q", "origin", "develop")
    ok, note = pull_fast_forward(project, "develop")
    assert not ok and "commit riêng" in note


def test_build_assigns_merged_tasks_and_restores_files_it_changed(env):
    cfg, db, seed, local = env["cfg"], env["db"], env["seed"], env["local"]
    in_sha = _commit(seed, "b.txt", "2", "task A")
    git(seed, "push", "-q", "origin", "develop")
    assert pull_fast_forward(cfg.projects["demo-game"], "develop")[0]
    task_in = _merged_task(db, cfg, in_sha, "In build")
    later_sha = _commit(seed, "c.txt", "3", "task B")  # merged on GitLab, not pulled yet
    task_out = _merged_task(db, cfg, later_sha, "Not pulled")

    build = start_build(db, cfg, "demo-game", env["tmp"] / "data", wait=True)
    assert build["status"] == "succeeded", build
    assert build["output_path"].endswith("game.apk")
    assert build["commit_sha"] == git(local, "rev-parse", "HEAD") and build["dirty_files"] == []
    assert (local / "a.txt").read_text(encoding="utf-8") == "1"  # restored after the build

    assert db.get_task(task_in.id).status == TaskStatus.IN_BUILD.value
    assert db.get_task(task_in.id).build_id == build["id"]
    assert db.get_task(task_out.id).status == TaskStatus.UNITY_TEST.value


def test_build_records_uncommitted_changes_and_keeps_them(env):
    cfg, db, local = env["cfg"], env["db"], env["local"]
    (local / "a.txt").write_text("hand edit", encoding="utf-8")
    build = start_build(db, cfg, "demo-game", env["tmp"] / "data", wait=True)
    assert build["dirty_files"] == ["a.txt"]
    assert (local / "a.txt").read_text(encoding="utf-8") == "changed by build"  # left as the build made it


def test_only_one_build_at_a_time(env):
    cfg, db = env["cfg"], env["db"]
    db.create_build(build_id="B1", project_slug="demo-game")
    with pytest.raises(DeliveryError) as err:
        start_build(db, cfg, "demo-game", env["tmp"] / "data")
    assert err.value.code == "busy"
    delivery.mark_interrupted_builds(db)
    assert db.get_build("B1")["status"] == "failed"


def test_unity_open_blocks_the_build(env, monkeypatch):
    cfg, db = env["cfg"], env["db"]
    project = cfg.projects["demo-game"]
    project.pop("build")
    exe = env["tmp"] / "Unity.exe"
    exe.write_text("", encoding="utf-8")
    project["build"] = {"unity_exe": str(exe)}
    monkeypatch.setattr(delivery, "unity_is_open", lambda _p: True)
    with pytest.raises(DeliveryError) as err:
        start_build(db, cfg, "demo-game", env["tmp"] / "data")
    assert err.value.code == "unity_open"


def test_build_settings_read_ci_variables(env):
    local = env["local"]
    (local / ".gitlab-ci.yml").write_text(
        "variables:\n  UNITY_EXE: 'C:\\U\\Unity.exe'\n  UNITY_PROJECT_DIR: 'Game'\n"
        "  UNITY_ANDROID_TEST_BUILD_METHOD: 'AutoBuild.BuildAndroidCITest'\n",
        encoding="utf-8",
    )
    settings = delivery.build_settings({"local_path": str(local), "project_type": "unity"})
    assert settings["kind"] == "unity"
    assert settings["unity_exe"] == "C:\\U\\Unity.exe"
    assert settings["method"] == "AutoBuild.BuildAndroidCITest"
    assert settings["project_dir"].endswith("Game")


def test_unity_lockfile_without_a_running_editor_is_ignored(tmp_path: Path):
    assert delivery.unity_is_open(tmp_path) is False
    (tmp_path / "Temp").mkdir()
    (tmp_path / "Temp" / "UnityLockfile").write_text("", encoding="utf-8")
    assert delivery.unity_is_open(tmp_path) is False


def _task_in_build(db, cfg, title="Feature"):
    task = _merged_task(db, cfg, "abc", title)
    if not db.get_build("B9"):
        db.create_build(build_id="B9", project_slug="demo-game", status="succeeded", version="1.0.21 (121)")
    return db.transition_task(task.id, TaskStatus.IN_BUILD, build_id="B9")


def test_confirm_build_completes_ok_tasks_and_sends_failed_back_to_ai(env):
    cfg, db = env["cfg"], env["db"]
    ok = _task_in_build(db, cfg, "OK one")
    bad = _task_in_build(db, cfg, "Broken one")

    with pytest.raises(DeliveryError):
        confirm_build(db, cfg, "B9", ok=[ok.id], failed={bad.id: "  "})

    confirm_build(db, cfg, "B9", ok=[ok.id], failed={bad.id: "Mở shop bị đen màn hình"})
    assert db.get_task(ok.id).status == TaskStatus.DONE.value
    assert db.get_task(ok.id).build_id == "B9"
    reopened = db.get_task(bad.id)
    assert reopened.status == TaskStatus.CHANGES_REQUESTED.value
    assert reopened.branch_name.endswith("-fix1") and reopened.mr_iid is None
    assert reopened.worktree_selector is None and reopened.merge_commit_sha is None
    last = db.list_comments(bad.id)[-1]
    assert last.kind == "build_failed" and "1.0.21" in last.body and "đen màn hình" in last.body
    assert "player build" in (build_failure_section(db, reopened) or "")
    assert db.get_build("B9")["confirmed_at"]
    assert "orphan_worktrees" and "id:r::old" in (db.get_setting("orphan_worktrees") or "")


def test_per_task_build_actions(env):
    cfg, db = env["cfg"], env["db"]
    task = _task_in_build(db, cfg)
    done = resolve_task(db=db, cfg=cfg, task_id=task.id, action="build_ok")
    assert done.status == TaskStatus.DONE.value

    in_unity = _merged_task(db, cfg, "abc", "Unity bug")
    with pytest.raises(ActionError):
        resolve_task(db=db, cfg=cfg, task_id=in_unity.id, action="build_ok")
    with pytest.raises(ActionError):
        resolve_task(db=db, cfg=cfg, task_id=in_unity.id, action="build_failed", text="")
    back = resolve_task(db=db, cfg=cfg, task_id=in_unity.id, action="build_failed", text="Nút bị lệch")
    assert back.status == TaskStatus.CHANGES_REQUESTED.value
    assert "Unity" in db.list_comments(in_unity.id)[-1].body


def test_merged_task_moves_only_to_done(env):
    cfg, db = env["cfg"], env["db"]
    task = _task_in_build(db, cfg)
    with pytest.raises(ActionError):
        move_task(db=db, cfg=cfg, task_id=task.id, to_status="todo")
    assert move_task(db=db, cfg=cfg, task_id=task.id, to_status="done").status == "done"


def test_archive_done_tasks_per_workspace_and_restore(env):
    cfg, db = env["cfg"], env["db"]
    done = db.transition_task(_task_in_build(db, cfg).id, TaskStatus.DONE)
    waiting = _merged_task(db, cfg, "abc", "Still testing")
    assert archive_done(db, cfg, workspace="web") == []
    assert archive_done(db, cfg, workspace="unity") == [done.id]
    assert db.get_task(done.id).archived_at and not db.get_task(waiting.id).archived_at
    assert unarchive_task(db, done.id).archived_at is None
