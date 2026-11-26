"""Backend of the project pages, the inbox's agent message and the Machines page."""
from __future__ import annotations

import base64
import io
import subprocess
from pathlib import Path

import pytest
import yaml

from engine import agent_message as agent_message_mod
from engine import machine_admin, project_icons
from engine.agent_message import agent_message
from engine.config_loader import load_config
from engine.db import Database
from engine.models import TaskStatus
from engine.project_overview import project_overview

PIL = pytest.importorskip("PIL.Image")


def _png_bytes(color=(255, 0, 0, 255), size=(256, 256)) -> bytes:
    out = io.BytesIO()
    PIL.new("RGBA", size, color).save(out, format="PNG")
    return out.getvalue()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_unity_app_icon_is_found_resized_and_overridable(tmp_path):
    repo = tmp_path / "game"
    guid = "80224cf78f690d64c96c76955856e7f5"
    (repo / "Game/ProjectSettings").mkdir(parents=True)
    (repo / "Game/Assets/Icons").mkdir(parents=True)
    (repo / "Game/ProjectSettings/ProjectSettings.asset").write_text(
        "PlayerSettings:\n  m_BuildTargetIcons:\n  - m_BuildTarget:\n    m_Icons:\n"
        f"    - serializedVersion: 2\n      m_Icon: {{fileID: 2800000, guid: {guid}, type: 3}}\n",
        encoding="utf-8",
    )
    (repo / "Game/Assets/Icons/AppIcon.png").write_bytes(_png_bytes())
    (repo / "Game/Assets/Icons/AppIcon.png.meta").write_text(f"fileFormatVersion: 2\nguid: {guid}\n", encoding="utf-8")
    _git(tmp_path, "init", "-q", str(repo))
    _git(repo, "add", "-A")

    project = {"local_path": str(repo), "unity_root": "Game", "project_type": "unity"}
    data = tmp_path / "data"
    assert project_icons.find_unity_icon(project) == repo / "Game/Assets/Icons/AppIcon.png"

    project_icons.refresh_auto_icons({"game": project}, data)
    info = project_icons.icon_info("game", project, data)
    assert info["kind"] == "image" and info["source"] == "auto"
    served = project_icons.icon_file("game", project, data)
    assert PIL.open(served).size == (128, 128)

    # An emoji wins over the game icon; an upload wins over both.
    assert project_icons.icon_info("game", {**project, "icon": {"emoji": "🍦"}}, data)["kind"] == "emoji"
    upload = "data:image/png;base64," + base64.b64encode(_png_bytes((0, 0, 255, 255))).decode()
    project_icons.save_custom_icon("game", upload, data)
    assert project_icons.icon_info("game", {**project, "icon": {"emoji": "🍦"}}, data)["source"] == "custom"
    project_icons.clear_custom_icon("game", data)
    assert project_icons.icon_info("game", project, data)["source"] == "auto"

    with pytest.raises(ValueError):
        project_icons.save_custom_icon("game", "not an image", data)


def test_overview_groups_merged_tasks_by_build(tmp_path):
    db = Database(tmp_path / "hq.db")
    built = db.create_task(project_slug="game", title="Thêm shop", status=TaskStatus.TODO.value)
    fix = db.create_task(project_slug="game", title="Sửa crash", workflow_id="bugfix-fast", status=TaskStatus.TODO.value)
    waiting = db.create_task(project_slug="game", title="Thêm nhạc", status=TaskStatus.TODO.value)
    db.create_task(project_slug="game", title="Đang làm", status=TaskStatus.IN_PROGRESS.value)
    db.create_build(build_id="B1", project_slug="game", status="succeeded", version="1.0.3 (103)", branch="develop")
    db.update_task(built.id, status=TaskStatus.IN_BUILD.value, build_id="B1", merged_at="2026-11-20T10:00:00+00:00")
    db.update_task(fix.id, status=TaskStatus.DONE.value, build_id="B1", merged_at="2026-11-21T10:00:00+00:00")
    db.update_task(waiting.id, status=TaskStatus.UNITY_TEST.value, merged_at="2026-11-25T10:00:00+00:00")
    db.create_run(run_id="r1", task_id=fix.id, role="implementer", provider="claude")
    db.finish_run("r1", status="succeeded", summary="Sửa lỗi crash khi mở shop.")

    o = project_overview(db, "game", {})
    assert [b["id"] for b in o["builds"]] == ["B1"]
    entries = o["builds"][0]["tasks"]
    assert [(e["title"], e["kind"]) for e in entries] == [("Thêm shop", "feature"), ("Sửa crash", "fix")]
    assert entries[1]["summary"] == "Sửa lỗi crash khi mở shop."
    assert [e["title"] for e in o["unbuilt"]] == ["Thêm nhạc"]
    assert o["stats"]["merged_total"] == 3 and o["stats"]["active"] == 1


class _FakeOrca:
    def __init__(self, present=True, text="Tôi cần bạn chọn ảnh A hoặc B."):
        self.present = present
        self.text = text
        self.calls = 0

    def session_state(self, session_id):
        self.calls += 1
        if not self.present:
            return {"present": False}
        return {"present": True, "orca_session_id": "s1", "last_message": "Tôi cần…"}

    def last_assistant_message(self, orca_session_id):
        return self.text


def test_agent_message_prefers_the_chat_then_the_final_report(tmp_path):
    agent_message_mod._cache.clear()
    db = Database(tmp_path / "hq.db")
    task = db.create_task(project_slug="game", title="t", status=TaskStatus.BLOCKED.value)
    db.create_run(run_id="r1", task_id=task.id, role="reviewer", provider="codex", session_id="term_1")
    db.finish_run("r1", status="failed", summary="Còn 3 điểm cần sửa.")

    msg = agent_message(db, _FakeOrca(), db.get_task(task.id))
    assert msg["text"] == "Tôi cần bạn chọn ảnh A hoặc B." and msg["source"] == "chat" and msg["session_open"]

    agent_message_mod._cache.clear()
    msg = agent_message(db, _FakeOrca(present=False), db.get_task(task.id))
    assert msg["text"] == "Còn 3 điểm cần sửa." and msg["source"] == "result" and not msg["session_open"]

    # Cached: a second read does not ask Orca again.
    orca = _FakeOrca(present=False)
    agent_message(db, orca, db.get_task(task.id))
    assert orca.calls == 0


def test_machines_are_added_changed_and_removed(sample_config_dir, monkeypatch):
    monkeypatch.setattr(machine_admin, "lan_ip", lambda: "10.0.0.5")
    cfg = machine_admin.save_machine(
        sample_config_dir,
        "may-tho-c",
        {"display_name": "Máy C", "agents": ["claude"], "max_running": "2", "max_worktrees": 20},
        environment="may-tho-c",
    )
    machine = cfg.machines["may-tho-c"]
    assert (machine.environment, machine.max_running, machine.agents) == ("may-tho-c", 2, ["claude"])
    # The first worker keeps code tasks off this machine and sets the agent API address.
    assert cfg.machines["local"].max_worktrees == 0
    raw = yaml.safe_load((sample_config_dir / "machines.yaml").read_text(encoding="utf-8"))
    assert raw["agent_api"]["url"] == "http://10.0.0.5:8788"

    cfg = machine_admin.save_machine(sample_config_dir, "may-tho-c", {"enabled": False, "max_running": ""})
    assert cfg.machines["may-tho-c"].enabled is False and cfg.machines["may-tho-c"].max_running is None

    with pytest.raises(machine_admin.MachineAdminError):
        machine_admin.save_machine(sample_config_dir, "Máy C", {})
    with pytest.raises(machine_admin.MachineAdminError):
        machine_admin.remove_machine(sample_config_dir, "local")

    cfg = machine_admin.remove_machine(sample_config_dir, "may-tho-c")
    assert "may-tho-c" not in cfg.machines
    assert load_config(sample_config_dir).machines.keys() == {"local"}


def test_pairing_code_must_be_an_orca_link():
    with pytest.raises(machine_admin.MachineAdminError):
        machine_admin.pair_environment(object(), "may-tho-c", "https://example.com")
