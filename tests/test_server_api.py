from __future__ import annotations

import json
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from engine import ROOT_DIR
from engine.orca_bridge import OrcaBridge
from engine.server import create_app_server
from tests.conftest import write_sample_config


class MockGitLab:
    def get_mr_status(self, host, project_id, mr_iid):
        return {"iid": mr_iid, "state": "opened"}

    def get_latest_pipeline_for_mr(self, host, project_id, mr_iid):
        from engine.models import CIStatus

        return CIStatus(pipeline_id=1, status="running")


class MockOrca(OrcaBridge):
    def list_repos(self):
        return [
            {
                "id": "repo-1",
                "path": "D:/Projects/Demo",
                "displayName": "DemoGame",
            }
        ]

    def list_installed_agents(self):
        return [
            {"id": "claude", "name": "Claude", "default": True},
            {"id": "codex", "name": "Codex", "default": False},
            {"id": "antigravity", "name": "Antigravity", "default": False},
            {"id": "opencode", "name": "OpenCode", "default": False},
        ]

    def list_agent_models(self, agent_id: str, *, refresh: bool = False):
        return {
            "source": "mock",
            "models": [
                {"value": "gpt-6.2-sol", "label": "GPT-6.2-Sol", "efforts": ["low", "medium", "high", "xhigh", "max", "ultra"]},
                {"value": "gpt-6.2-astra", "label": "GPT-6.2-Astra", "efforts": ["low", "medium", "high", "xhigh", "max", "ultra"]},
            ]
            if agent_id == "codex"
            else [{"value": "claude-opus-5-5", "label": "Claude Opus 5.5", "efforts": ["low", "medium", "high", "xhigh", "max"]}],
        }


def _req(base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        try:
            return err.code, json.loads(raw)
        except json.JSONDecodeError:
            return err.code, raw


@pytest.fixture()
def api_server(tmp_path: Path):
    cfg_dir = write_sample_config(tmp_path / "config")
    prompts_dir = tmp_path / "prompts"
    shutil.copytree(ROOT_DIR / "prompts", prompts_dir)
    web_dist = tmp_path / "web_dist"
    web_dist.mkdir()
    (web_dist / "index.html").write_text("<html><body>AgentSwarm Test</body></html>", encoding="utf-8")
    (web_dist / "manifest.webmanifest").write_text('{"name":"Agent Swarm"}', encoding="utf-8")
    (web_dist / "sw.js").write_text("// sw", encoding="utf-8")

    httpd, ctx, stop_event = create_app_server(
        host="127.0.0.1",
        port=0,
        db_path=tmp_path / "data" / "agent_hq.db",
        config_dir=cfg_dir,
        web_dist=web_dist,
        gitlab=MockGitLab(),
        orca=MockOrca(root_dir=tmp_path),
        enable_poller=False,
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{httpd.server_port}"
    try:
        yield base_url, ctx
    finally:
        stop_event.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_health_board_settings_and_static_pwa(api_server):
    base_url, _ = api_server

    rc, health = _req(base_url, "GET", "/api/health")
    assert rc == 200
    assert health["ok"] is True
    assert health["auto_poll_enabled"] is True  # agents run by themselves by default

    rc, board = _req(base_url, "GET", "/api/board")
    assert rc == 200
    assert "demo-game" in board["projects"]
    assert "reviewer" in board["roles"]

    rc, st = _req(base_url, "POST", "/api/settings", {"paused": True, "auto_poll_enabled": False})
    assert rc == 200
    assert st["settings"]["paused"] is True
    assert st["settings"]["auto_poll_enabled"] is False

    rc, idx = _req(base_url, "GET", "/")
    assert rc == 200
    assert "AgentSwarm Test" in idx

    rc, mf = _req(base_url, "GET", "/manifest.webmanifest")
    assert rc == 200
    assert mf["name"] == "Agent Swarm"

    rc, _ = _req(base_url, "GET", "/../config/providers.yaml")
    assert rc == 403


def test_task_lifecycle_endpoints(api_server):
    base_url, ctx = api_server

    rc, created = _req(
        base_url,
        "POST",
        "/api/tasks",
        {
            "project_slug": "demo-game",
            "title": "Add rainbow scoop",
            "description": "Feature desc",
            "workflow_id": "feature-mechanic",
            "status": "todo",
        },
    )
    assert rc == 201
    tid = created["task"]["id"]
    assert created["task"]["base_branch"] == "develop"

    rc, pre = _req(base_url, "POST", "/api/precheck", {})
    assert rc == 200
    assert pre["actionable"] is True

    rc, tick = _req(base_url, "POST", "/api/tick", {"dry_run": True})
    assert rc == 200
    assert tick["result"]["dispatched"][0]["role"] == "planner"

    # Only queue moves (and the final merge) can be dragged; workflow steps cannot.
    rc, moved = _req(base_url, "POST", f"/api/tasks/{tid}/move", {"status": "need_input"})
    assert rc == 400
    ctx.db.transition_task(tid, "need_input")

    rc, ans = _req(base_url, "POST", f"/api/tasks/{tid}/answer", {"text": "Use 3 colors."})
    assert rc == 200
    assert ans["task"]["status"] == "planning"

    rc, fb = _req(base_url, "POST", f"/api/tasks/{tid}/feedback", {"text": "Adjust animation"})
    assert rc == 200
    # No plan exists yet, so the person's feedback goes back to the planner.
    assert fb["task"]["status"] == "planning"

    rc, stp = _req(base_url, "POST", f"/api/tasks/{tid}/stop", {"reason": "Manual pause"})
    assert rc == 200
    assert stp["task"]["status"] == "blocked"

    rc, retried = _req(
        base_url, "POST", f"/api/tasks/{tid}/retry", {"target_status": "todo", "reset_counters": True}
    )
    assert rc == 200
    assert retried["task"]["status"] == "todo"
    assert retried["task"]["blocked_reason"] is None

    rc, tel = _req(base_url, "GET", "/api/telemetry")
    assert rc == 200
    assert tel["telemetry"]["tasks_by_status"]["todo"] == 1

    rc, deleted = _req(base_url, "DELETE", f"/api/tasks/{tid}")
    assert rc == 200
    assert deleted["deleted"] is True


def test_role_provider_and_project_endpoints(api_server):
    base_url, _ = api_server

    rc, resolved = _req(
        base_url,
        "POST",
        "/api/roles/resolve",
        {"role_id": "reviewer", "workflow_id": "feature-mechanic", "implementer_provider": "codex"},
    )
    assert rc == 200
    assert resolved["resolved"]["provider_id"] == "claude"

    rc, created_role = _req(
        base_url,
        "POST",
        "/api/roles",
        {
            "role_id": "audio_qa",
            "title": "Audio QA",
            "permissions": "read_only",
            "primary": {"provider": "antigravity", "tier": "fast"},
        },
    )
    assert rc == 201
    assert "audio_qa" in created_role["roles"]

    rc, pr = _req(base_url, "GET", "/api/roles/audio_qa/prompt")
    assert rc == 200
    assert "Audio QA" in pr["content"]

    rc, saved_pr = _req(
        base_url, "PUT", "/api/roles/audio_qa/prompt", {"content": "# Updated Audio QA\n"}
    )
    assert rc == 200
    assert "Updated Audio QA" in saved_pr["content"]

    # Cannot delete core role
    rc, _ = _req(base_url, "DELETE", "/api/roles/reviewer")
    assert rc == 400

    # Can delete custom role
    rc, del_role = _req(base_url, "DELETE", "/api/roles/audio_qa")
    assert rc == 200
    assert "audio_qa" not in del_role["roles"]

    rc, prov = _req(
        base_url,
        "PUT",
        "/api/providers/codex",
        {"max_concurrent": 4},
    )
    assert rc == 200
    assert prov["providers"]["codex"]["max_concurrent"] == 4

    rc, prov_models = _req(base_url, "GET", "/api/providers/codex/models")
    assert rc == 200
    assert prov_models["models"][0]["value"] == "gpt-6.2-sol"

    rc, _ = _req(base_url, "GET", "/api/providers/missing-prov/models")
    assert rc == 404

    rc, orca_agents = _req(base_url, "GET", "/api/providers/orca-agents")
    assert rc == 200
    assert any(a["id"] == "opencode" for a in orca_agents["agents"])

    rc, added_prov = _req(
        base_url,
        "POST",
        "/api/providers",
        {"provider_id": "opencode", "display_name": "OpenCode", "orca_agent": "opencode"},
    )
    assert rc == 201
    assert "opencode" in added_prov["providers"]

    # Cannot delete a provider still referenced by roles
    rc, _ = _req(base_url, "DELETE", "/api/providers/codex")
    assert rc == 400

    # Can delete unused provider
    rc, del_prov = _req(base_url, "DELETE", "/api/providers/opencode")
    assert rc == 200
    assert "opencode" not in del_prov["providers"]

    rc, orca_repos = _req(base_url, "GET", "/api/projects/orca-repos")
    assert rc == 200
    assert orca_repos["repos"][0]["displayName"] == "DemoGame"


def test_project_metadata_and_auto_detect_import(api_server, tmp_path: Path):
    base_url, _ = api_server
    repo_dir = tmp_path / "sample_unity_repo"
    (repo_dir / "GameClient" / "ProjectSettings").mkdir(parents=True)
    (repo_dir / "GameClient" / "ProjectSettings" / "ProjectVersion.txt").write_text(
        "m_EditorVersion: 6000.2.7f2\nm_EditorVersionWithRevision: 6000.2.7f2 (abc)\n",
        encoding="utf-8",
    )
    (repo_dir / "GameClient" / "Assets" / "Plugins").mkdir(parents=True)
    (repo_dir / "GameClient" / "Assets" / "Plugins" / "sdk.txt").write_text("x\n", encoding="utf-8")
    (repo_dir / "AGENTS.md").write_text("# Rules\n", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Sample\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(repo_dir), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "checkout", "-B", "main"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "dev@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Dev"],
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "branch", "develop"], check=True, capture_output=True)

    rc, created = _req(
        base_url,
        "POST",
        "/api/projects",
        {
            "slug": "sample-game",
            "name": "Sample Game",
            "local_path": str(repo_dir),
            "default_base_branch": "",
            "unity_root": "",
        },
    )
    assert rc == 201
    proj = created["projects"]["sample-game"]
    assert proj["unity_root"] == "GameClient"
    assert proj["unity_version"] == "6000.2.7f2"
    assert proj["default_base_branch"] == "develop"
    assert proj["branch_prefix"] == "agent/"
    assert "*.keystore" in proj["sensitive_paths"]
    assert "build_android_live" in proj["protected_branches"]
    assert "GameClient/Assets/Plugins/" in proj["protected_paths"]
    assert "GameClient/ProjectSettings/*" in proj["high_risk_patterns"]
    assert proj["context_files"] == ["AGENTS.md"]

    rc, meta_res = _req(base_url, "GET", "/api/projects/sample-game/metadata")
    assert rc == 200
    meta = meta_res["metadata"]
    assert meta["exists"] is True
    assert "develop" in meta["branches"]
    assert "main" in meta["branches"]
    assert meta["unity_roots"] == [{"path": "GameClient", "unity_version": "6000.2.7f2"}]

    rc, missing = _req(
        base_url,
        "POST",
        "/api/projects/inspect",
        {"local_path": str(tmp_path / "does_not_exist")},
    )
    assert rc == 200
    assert missing["metadata"]["exists"] is False


def test_non_unity_web_project_auto_detection_guard_and_prompt(api_server, tmp_path: Path):
    base_url, ctx = api_server
    web_repo = tmp_path / "sample_web_repo"
    (web_repo / "backend" / "migrations").mkdir(parents=True)
    (web_repo / "frontend").mkdir(parents=True)
    (web_repo / "backend" / "go.mod").write_text("module example.com/orbit\n", encoding="utf-8")
    (web_repo / "frontend" / "package.json").write_text('{"name":"web"}\n', encoding="utf-8")
    (web_repo / "frontend" / "tsconfig.json").write_text("{}\n", encoding="utf-8")
    (web_repo / "backend" / "Dockerfile").write_text("FROM golang:1.27\n", encoding="utf-8")
    (web_repo / ".gitlab-ci.yml").write_text(
        "workflow:\n  rules:\n    - if: $CI_PIPELINE_SOURCE == 'merge_request_event'\n",
        encoding="utf-8",
    )
    (web_repo / ".env.example").write_text("PORT=8080\n", encoding="utf-8")
    (web_repo / "AGENTS.md").write_text("# Web Rules\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(web_repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(web_repo), "config", "user.email", "dev@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(web_repo), "config", "user.name", "Dev"],
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "-C", str(web_repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(web_repo), "commit", "-m", "init"], check=True, capture_output=True)

    rc, created = _req(
        base_url,
        "POST",
        "/api/projects",
        {
            "slug": "sample-web",
            "name": "Sample Web",
            "local_path": str(web_repo),
            "default_base_branch": "",
            "ci_mode": "",
        },
    )
    assert rc == 201
    proj = created["projects"]["sample-web"]
    assert proj["project_type"] == "web"
    assert proj["ci_mode"] == "mr_pipeline"
    assert proj["default_base_branch"] == "main"
    assert "*.unity" not in proj["high_risk_patterns"]
    assert ".gitlab-ci.yml" in proj["high_risk_patterns"]
    assert created["detected"]["tech_stack"] == ["Go", "TypeScript", "Node.js", "Docker"]

    # Guard scan on tracked non-Unity repo passes and counts tracked files (.env.example allowed)
    rc, guard = _req(base_url, "POST", "/api/projects/sample-web/guard-meta", {"diff_only": False})
    assert rc == 200
    assert guard["project_type"] == "web"
    assert guard["passed"] is True
    assert guard["stats"]["unity_meta_skipped"] is True
    assert guard["stats"]["files_checked"] >= 6

    # Prompt composer omits Unity-only sections and includes Software/Web checklist for reviewer
    from engine.config_loader import load_config, resolve_role
    from engine.models import Task

    cfg = load_config(ctx.config_dir)
    task = Task(
        id="HQ-99",
        project_slug="sample-web",
        title="Add task filter endpoint",
        description="Filter tasks by assignee",
        workflow_id="feature-mechanic",
        status="ai_cross_review",
        base_branch="main",
        branch_name="agent/hq-99-filter",
    )
    rev_role = resolve_role(cfg, "reviewer", workflow_id="feature-mechanic", implementer_provider="claude")
    pf, _ = ctx.orca.compose_prompt(
        task=task,
        project=cfg.projects["sample-web"],
        resolved_role=rev_role,
        run_dir=tmp_path / "run_web_rev",
    )
    prompt_text = pf.read_text(encoding="utf-8")
    assert "Software / Web Engineering Review Checklist" in prompt_text
    assert "Unity root:" not in prompt_text
    assert "UNITY_LUNA" not in prompt_text
    assert "Output Language Requirement" in prompt_text
    assert "Tiếng Việt" in prompt_text


def test_task_dependencies_api_validation_cycle_and_delete_cleanup(api_server, tmp_path: Path):
    import sqlite3
    from engine.db import Database

    base_url, _ = api_server

    rc, res_a = _req(
        base_url,
        "POST",
        "/api/tasks",
        {"project_slug": "demo-game", "title": "Upstream Task A", "status": "todo"},
    )
    assert rc == 201
    id_a = res_a["task"]["id"]
    assert res_a["task"]["depends_on"] == []

    rc, res_b = _req(
        base_url,
        "POST",
        "/api/tasks",
        {
            "project_slug": "demo-game",
            "title": "Downstream Task B",
            "status": "todo",
            "depends_on": [id_a, id_a],
        },
    )
    assert rc == 201
    id_b = res_b["task"]["id"]
    assert res_b["task"]["depends_on"] == [id_a]

    # Reject unknown dependency
    rc, _ = _req(
        base_url,
        "POST",
        "/api/tasks",
        {"project_slug": "demo-game", "title": "Bad", "depends_on": ["HQ-9999"]},
    )
    assert rc == 400

    # Reject self-dependency
    rc, _ = _req(base_url, "PATCH", f"/api/tasks/{id_a}", {"depends_on": [id_a]})
    assert rc == 400

    # Reject circular dependency A -> B -> A
    rc, _ = _req(base_url, "PATCH", f"/api/tasks/{id_a}", {"depends_on": [id_b]})
    assert rc == 400

    # Deleting A cleanly prunes A from B's depends_on
    rc, _ = _req(base_url, "DELETE", f"/api/tasks/{id_a}")
    assert rc == 200
    rc, detail_b = _req(base_url, "GET", f"/api/tasks/{id_b}")
    assert rc == 200
    assert detail_b["task"]["depends_on"] == []

    # Verify online schema migration on a legacy DB missing depends_on_json
    legacy_db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_db_path))
    conn.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            project_slug TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            workflow_id TEXT NOT NULL,
            status TEXT NOT NULL,
            base_branch TEXT NOT NULL,
            branch_name TEXT,
            worktree_path TEXT,
            worktree_selector TEXT,
            mr_iid INTEGER,
            mr_url TEXT,
            last_pipeline_id INTEGER,
            last_pipeline_status TEXT,
            role_overrides_json TEXT NOT NULL DEFAULT '{}',
            implementer_provider TEXT,
            reviewer_provider TEXT,
            implement_iterations INTEGER NOT NULL DEFAULT 0,
            ci_fix_attempts INTEGER NOT NULL DEFAULT 0,
            review_rounds INTEGER NOT NULL DEFAULT 0,
            error_hash_history_json TEXT NOT NULL DEFAULT '[]',
            active_run_id TEXT,
            active_session_id TEXT,
            active_role TEXT,
            active_started_at TEXT,
            spec_path TEXT,
            plan_path TEXT,
            review_packet_md TEXT,
            blocked_reason TEXT,
            priority INTEGER NOT NULL DEFAULT 0,
            parent_task_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO tasks (id, project_slug, title, workflow_id, status, base_branch, created_at, updated_at)
        VALUES ('HQ-10', 'demo-game', 'Legacy running task', 'bugfix-fast', 'planning', 'develop', '2026-11-25T00:00:00+00:00', '2026-11-25T00:00:00+00:00');
        """
    )
    conn.close()

    migrated = Database(legacy_db_path)
    legacy_task = migrated.get_task("HQ-10")
    assert legacy_task is not None
    assert legacy_task.title == "Legacy running task"
    assert legacy_task.depends_on == []


def test_async_tick_returns_202_and_prevents_concurrent_duplicate_ticks(api_server):
    import time

    base_url, ctx = api_server

    # 1. If tick_lock is already held, async tick immediately returns already_running without blocking
    assert ctx.tick_lock.acquire(blocking=False)
    try:
        rc, dup = _req(base_url, "POST", "/api/tick", {"dry_run": False, "async": True})
        assert rc == 200
        assert dup["started"] is False
        assert dup["already_running"] is True
    finally:
        ctx.tick_lock.release()

    # 2. Normal async tick returns 202 immediately and completes in background
    rc, started = _req(base_url, "POST", "/api/tick", {"dry_run": False, "async": True})
    assert rc == 202
    assert started["started"] is True
    assert started["already_running"] is False

    deadline = time.monotonic() + 3.0
    board_data = None
    while time.monotonic() < deadline:
        rc_b, board_data = _req(base_url, "GET", "/api/board")
        assert rc_b == 200
        if not board_data["tick_status"]["running"] and board_data["tick_status"]["finished_at"]:
            break
        time.sleep(0.05)

    assert board_data is not None
    assert board_data["tick_status"]["running"] is False
    assert board_data["tick_status"]["last_error"] is None
    assert board_data["tick_status"]["last_summary"] is not None


class _MergeGitLab(MockGitLab):
    def __init__(self, state="opened", fail: str | None = None):
        self.state = state
        self.fail = fail
        self.merge_calls: list[int] = []

    def get_mr_status(self, host, project_id, mr_iid):
        return {"iid": mr_iid, "state": self.state, "target_branch": "develop"}

    def merge_mr_on_human_approval(self, host, project_id, mr_iid):
        self.merge_calls.append(mr_iid)
        if self.fail:
            raise RuntimeError(self.fail)
        self.state = "merged"
        return {"iid": mr_iid, "state": "merged", "target_branch": "develop"}


def _task_with_mr(ctx, status: str):
    task = ctx.db.create_task(
        project_slug="demo-game", title="Merge me", workflow_id="bugfix-fast",
        status="todo", base_branch="develop",
    )
    ctx.db.update_task(task.id, mr_iid=42, mr_url="https://git.example/mr/42")
    ctx.db.transition_task(task.id, status)
    return ctx.db.get_task(task.id)


def test_moving_ready_task_to_done_merges_its_mr(api_server):
    base_url, ctx = api_server
    gl = _MergeGitLab()
    ctx.gitlab = gl
    task = _task_with_mr(ctx, "ready_for_human")
    rc, res = _req(base_url, "POST", f"/api/tasks/{task.id}/move", {"status": "done"})
    assert rc == 200 and res["task"]["status"] == "done"
    assert gl.merge_calls == [42]
    assert any(c.kind == "merged_by_human" for c in ctx.db.list_comments(task.id))


def test_done_is_refused_when_mr_is_open_outside_final_review(api_server):
    base_url, ctx = api_server
    gl = _MergeGitLab()
    ctx.gitlab = gl
    task = _task_with_mr(ctx, "in_progress")
    rc, res = _req(base_url, "POST", f"/api/tasks/{task.id}/move", {"status": "done"})
    assert rc == 409 and res["error"]["code"] == "merge_refused"
    assert gl.merge_calls == []
    assert ctx.db.get_task(task.id).status == "in_progress"

    rc, res = _req(base_url, "PATCH", f"/api/tasks/{task.id}", {"status": "done"})
    assert rc == 409 and res["error"]["code"] == "use_move_to_merge"


def test_failed_merge_keeps_task_in_final_review(api_server):
    base_url, ctx = api_server
    ctx.gitlab = _MergeGitLab(fail="405 Method Not Allowed: has conflicts")
    task = _task_with_mr(ctx, "ready_for_human")
    rc, res = _req(base_url, "POST", f"/api/tasks/{task.id}/move", {"status": "done"})
    assert rc == 409 and "conflicts" in res["error"]["message"]
    assert ctx.db.get_task(task.id).status == "ready_for_human"
    assert any(c.kind == "merge_failed" for c in ctx.db.list_comments(task.id))


def test_already_merged_mr_moves_to_done_without_merging_again(api_server):
    base_url, ctx = api_server
    gl = _MergeGitLab(state="merged")
    ctx.gitlab = gl
    task = _task_with_mr(ctx, "in_progress")
    rc, res = _req(base_url, "POST", f"/api/tasks/{task.id}/move", {"status": "done"})
    assert rc == 200 and res["task"]["status"] == "done"
    assert gl.merge_calls == []


def test_review_image_endpoint_serves_listed_images_only(api_server, tmp_path):
    import urllib.request
    base_url, ctx = api_server
    wt = tmp_path / "wt-img"
    wt.mkdir()
    (wt / "a.png").write_bytes(b"\x89PNG-A")
    task = ctx.db.create_task(project_slug="demo-game", title="Art", workflow_id="bugfix-fast",
                              status="todo", base_branch="develop")
    ctx.db.update_task(task.id, worktree_path=str(wt))
    run_dir = ctx.db.db_path.parent / "runs" / task.id / f"{task.id}-implementer-aaaa0000"
    run_dir.mkdir(parents=True)
    result_path = run_dir / "result.json"
    result_path.write_text(json.dumps({"status": "blocked", "summary": "pick art",
                                       "review_images": [{"path": "a.png", "label": "A", "group": "g"}]}))
    ctx.db.create_run(run_id=f"{task.id}-implementer-aaaa0000", task_id=task.id, role="implementer",
                      provider="claude", orca_agent="claude", model="m", effort="e", status="running",
                      session_id=None, prompt_path=None, result_path=str(result_path))
    ctx.db.finish_run(f"{task.id}-implementer-aaaa0000", status="blocked")

    rc, detail = _req(base_url, "GET", f"/api/tasks/{task.id}")
    assert rc == 200
    assert detail["brief"]["images"] == [{"index": 0, "label": "A", "group": "g", "source": "implementer"}]
    with urllib.request.urlopen(f"{base_url}/api/tasks/{task.id}/images/0") as resp:
        assert resp.headers["Content-Type"] == "image/png"
        assert resp.read() == b"\x89PNG-A"
    rc, _ = _req(base_url, "GET", f"/api/tasks/{task.id}/images/1")
    assert rc == 404


def test_review_image_thumbnail_and_etag_cache(api_server, tmp_path):
    import urllib.error
    import urllib.request
    import pytest
    Image = pytest.importorskip("PIL.Image")
    base_url, ctx = api_server
    wt = tmp_path / "wt-thumb"
    wt.mkdir()
    Image.new("RGB", (1024, 512), (250, 180, 200)).save(wt / "big.png")
    task = ctx.db.create_task(project_slug="demo-game", title="Thumb", workflow_id="bugfix-fast",
                              status="todo", base_branch="develop")
    ctx.db.update_task(task.id, worktree_path=str(wt))
    rid = f"{task.id}-implementer-bbbb0000"
    run_dir = ctx.db.db_path.parent / "runs" / task.id / rid
    run_dir.mkdir(parents=True)
    (run_dir / "result.json").write_text(json.dumps({"status": "blocked",
        "review_images": [{"path": "big.png", "label": "A", "group": "g"}]}))
    ctx.db.create_run(run_id=rid, task_id=task.id, role="implementer", provider="claude", orca_agent="claude",
                      model="m", effort="e", status="running", session_id=None, prompt_path=None,
                      result_path=str(run_dir / "result.json"))
    ctx.db.finish_run(rid, status="blocked")

    url = f"{base_url}/api/tasks/{task.id}/images/0"
    with urllib.request.urlopen(url + "?size=thumb") as resp:
        assert resp.headers["Content-Type"] == "image/jpeg"
        etag = resp.headers["ETag"]
        thumb = resp.read()
    with Image.open(__import__("io").BytesIO(thumb)) as img:
        assert img.size == (480, 240)
    with urllib.request.urlopen(url) as resp:
        assert resp.headers["Content-Type"] == "image/png"
        assert len(resp.read()) > 0
    req = urllib.request.Request(url + "?size=thumb", headers={"If-None-Match": etag})
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req)
    assert err.value.code == 304


def test_feedback_and_review_again_leave_one_review_round(api_server):
    base_url, ctx = api_server
    task = _task_with_mr(ctx, "blocked")
    ctx.db.update_task(task.id, review_rounds=2, blocked_reason="Reached max cross-vendor review rounds (2/2).")
    rc, res = _req(base_url, "POST", f"/api/tasks/{task.id}/review_again")
    assert rc == 200 and res["task"]["status"] == "ai_cross_review"
    assert res["task"]["review_rounds"] == 1 and res["task"]["blocked_reason"] is None

    rc, res = _req(base_url, "POST", f"/api/tasks/{task.id}/review_again")
    assert rc == 409

    ctx.db.transition_task(task.id, "blocked", review_rounds=2)
    rc, res = _req(base_url, "POST", f"/api/tasks/{task.id}/feedback", {"text": "fix the rest"})
    assert rc == 200 and res["task"]["status"] == "changes_requested"
    assert res["task"]["review_rounds"] == 1


def test_board_lists_what_needs_a_person_and_resolve_acts_on_it(api_server):
    base_url, ctx = api_server
    task = _task_with_mr(ctx, "blocked")
    ctx.db.update_task(
        task.id, review_rounds=2, blocked_reason="Reached max cross-vendor review rounds (2/2).", spec_path="spec.md"
    )

    rc, board = _req(base_url, "GET", "/api/board")
    assert rc == 200
    att = board["attention"][task.id]
    assert att["kind"] == "review_limit"
    assert [a["id"] for a in att["actions"] if a.get("primary")] == ["continue_fix"]
    assert isinstance(board["system_alerts"], list)

    rc, detail = _req(base_url, "GET", f"/api/tasks/{task.id}")
    assert detail["brief"]["attention"]["kind"] == "review_limit"

    # An action the task does not offer is refused with a clear message.
    rc, res = _req(base_url, "POST", f"/api/tasks/{task.id}/resolve", {"action": "merge"})
    assert rc == 409 and res["error"]["code"] == "bad_state"

    rc, res = _req(base_url, "POST", f"/api/tasks/{task.id}/resolve", {"action": "continue_fix"})
    assert rc == 200 and res["task"]["status"] == "changes_requested"
    assert ctx.wake.is_set()  # the poller starts the fix right away

    rc, board = _req(base_url, "GET", "/api/board")
    assert task.id not in board["attention"]


def test_create_task_for_several_projects_and_auto_workflow(api_server):
    base_url, ctx = api_server
    rc, res = _req(
        base_url,
        "POST",
        "/api/tasks",
        {"project_slugs": ["demo-game"], "title": "Sửa lỗi crash khi mở shop"},
    )
    assert rc == 201
    assert res["task"]["workflow_id"] == "bugfix-fast"
    assert res["task"]["status"] == "todo"
    assert len(res["tasks"]) == 1

    rc, res = _req(base_url, "POST", "/api/tasks", {"project_slugs": [], "title": "x"})
    assert rc == 400


def test_system_alerts_report_pause_and_tick_errors(api_server):
    base_url, ctx = api_server
    ctx.db.set_setting("paused", "true")
    ctx.tick_status["last_error"] = "RuntimeError: boom"
    rc, board = _req(base_url, "GET", "/api/board")
    codes = [a["code"] for a in board["system_alerts"]]
    assert "paused" in codes and "tick_error" in codes


def test_board_workspaces_builds_and_archive(api_server):
    base_url, ctx = api_server
    db = ctx.db
    done = db.create_task(project_slug="demo-game", title="Shop mới", workflow_id="bugfix-fast",
                          status="done", base_branch="develop")
    db.create_build(build_id="B1", project_slug="demo-game", status="succeeded", version="1.0.21 (121)")
    testing = db.create_task(project_slug="demo-game", title="Banner", workflow_id="bugfix-fast",
                             status="in_build", base_branch="develop")
    db.update_task(testing.id, build_id="B1")

    rc, board = _req(base_url, "GET", "/api/board")
    assert rc == 200
    assert board["workspaces"]["demo-game"] == "unity"
    assert [b["id"] for b in board["builds"]] == ["B1"] and "log_path" not in board["builds"][0]

    rc, res = _req(base_url, "POST", "/api/builds/B1/confirm", {"ok": [], "failed": {testing.id: ""}})
    assert rc == 400
    rc, res = _req(base_url, "POST", "/api/builds/B1/confirm", {"ok": [testing.id], "failed": {}})
    assert rc == 200 and res["done"] == [testing.id]
    rc, board = _req(base_url, "GET", "/api/board")
    assert board["builds"] == []  # fully confirmed builds leave the board

    rc, res = _req(base_url, "POST", "/api/archive", {"workspace": "unity"})
    assert rc == 200 and sorted(res["archived"]) == sorted([done.id, testing.id])
    rc, board = _req(base_url, "GET", "/api/board")
    assert board["tasks"] == []
    rc, arch = _req(base_url, "GET", "/api/archive?q=1.0.21")
    assert [t["id"] for t in arch["tasks"]] == [testing.id] and arch["tasks"][0]["build_version"] == "1.0.21 (121)"
    rc, res = _req(base_url, "POST", f"/api/archive/{done.id}/restore")
    assert rc == 200 and res["task"]["archived_at"] is None

    rc, err = _req(base_url, "POST", "/api/projects/nope/build")
    assert rc == 404
    rc, err = _req(base_url, "GET", "/api/builds/B404/log")
    assert rc == 404
