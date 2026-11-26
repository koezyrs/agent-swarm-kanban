"""Agent Swarm on several machines: machine choice, worker runs, agent API, offline workers."""

from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from engine.agent_api import create_agent_api_server, issue_token, parse_result_body
from engine.config_loader import load_config
from engine.db import Database
from engine.dispatcher import Dispatcher
from engine.machines import LOCAL, parse_machines, split_env, with_env
from engine.models import TaskStatus
from engine.review_brief import build_attention
from engine.task_actions import resolve_task
from engine.workspace import ci_defines, prepare_script
from tests.conftest import write_sample_config
from tests.test_dispatcher_e2e import FakeGitLabBridge

ENV = "may-tho-a"
DEFINES = "DOTWEEN;ENABLE_MAX_SDK"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _make_origin(tmp_path: Path) -> tuple[Path, Path]:
    """A bare origin plus the main machine's clone of it (the project's local_path)."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "develop", str(origin)], check=True, capture_output=True)
    main = tmp_path / "main_clone"
    assets = main / "DemoGame" / "Assets" / "Scripts"
    assets.mkdir(parents=True)
    (main / "DemoGame" / "Assets" / "Scripts.meta").write_text(
        "fileFormatVersion: 2\nguid: 11111111111111111111111111111111\n", encoding="utf-8"
    )
    (assets / "Game.cs").write_text("public class Game {}\n", encoding="utf-8")
    (assets / "Game.cs.meta").write_text(
        "fileFormatVersion: 2\nguid: 22222222222222222222222222222222\n", encoding="utf-8"
    )
    (main / ".gitlab-ci.yml").write_text(
        yaml.safe_dump({"variables": {"UNITY_ANDROID_TEST_DEFINES": DEFINES}}), encoding="utf-8"
    )
    _git(main.parent, "init", "-b", "develop", str(main))
    _git(main, "config", "user.email", "test@local")
    _git(main, "config", "user.name", "Test")
    _git(main, "add", ".")
    _git(main, "commit", "-m", "init")
    _git(main, "remote", "add", "origin", str(origin))
    _git(main, "push", "-u", "origin", "develop")
    return origin, main


class FakeMultiOrca:
    """Orca double that knows paired machines (environments)."""

    def __init__(self, worker_path: Path):
        self.worker_path = worker_path
        self.online: dict[str, bool] = {ENV: True}
        self.launches: list[dict[str, Any]] = []
        self.worktree_calls: list[dict[str, Any]] = []
        self.scripts: list[dict[str, Any]] = []
        self.closed: list[str] = []

    def machine_online(self, environment, *, refresh=False):
        return self.online.get(environment, True)

    def find_repo_id(self, environment, remote_key):
        return f"repo-{environment}"

    def start_or_poll_worktree(self, *, repo_id, branch_name, base_branch, task_name, environment=None):
        self.worktree_calls.append({"repo_id": repo_id, "branch_name": branch_name, "environment": environment})
        sel = f"id:{repo_id}::{self.worker_path}"
        return {
            "status": "ready",
            "worktree_path": str(self.worker_path),
            "worktree_selector": with_env(environment, sel),
            "branch_name": branch_name,
        }

    def run_script(self, environment, script, *, timeout=120, cwd=None):
        self.scripts.append({"environment": environment, "script": script, "cwd": cwd})
        return True, "prepared"

    def compose_prompt(self, *, task, project, resolved_role, run_dir, comments=None, extra_sections=None,
                       agent_result_path=None):
        run_dir.mkdir(parents=True, exist_ok=True)
        pf = run_dir / "prompt.md"
        pf.write_text(
            f"# {resolved_role.role_id}\nresult: {agent_result_path}\n"
            + "\n".join(f"## {k}\n{v}" for k, v in (extra_sections or {}).items()),
            encoding="utf-8",
        )
        return pf, run_dir / "result.json"

    def launch_role_agent(self, *, worktree_selector, resolved_role, prompt_file, result_file, dry_run=False,
                          remote_api=None):
        env, _ = split_env(worktree_selector)
        self.launches.append(
            {
                "role": resolved_role.role_id,
                "provider": resolved_role.provider_id,
                "worktree_selector": worktree_selector,
                "result_file": str(result_file),
                "prompt_file": str(prompt_file),
                "remote_api": remote_api,
            }
        )
        return {"dry_run": dry_run, "argv": [], "session_id": with_env(env, f"term_{len(self.launches)}")}

    def close_agent_terminal(self, session_id):
        self.closed.append(session_id)
        return True

    def attach_mr_reference(self, worktree_selector, mr_url):
        return {}

    def read_result_file(self, result_file: Path, fallback_text=None):
        if Path(result_file).exists():
            return json.loads(Path(result_file).read_text(encoding="utf-8"))
        return None

    def session_state(self, session_id):
        return {"present": True, "state": "working"}

    def start_or_poll_worktree_removal(self, *, key, worktree_selector):
        return {"status": "pending"}


def _setup(tmp_path: Path, *, agents: list[str], local_worktrees: int = 0, max_running: int = 2):
    origin, main = _make_origin(tmp_path)
    worker = tmp_path / "worker_clone"
    subprocess.run(["git", "clone", "-b", "develop", str(origin), str(worker)], check=True, capture_output=True)
    _git(worker, "config", "user.email", "worker@local")
    _git(worker, "config", "user.name", "Worker")
    cfg_dir = write_sample_config(tmp_path / "config")
    (cfg_dir / "machines.yaml").write_text(
        yaml.safe_dump(
            {
                "agent_api": {"url": "http://192.168.1.10:8788"},
                "offline_grace_minutes": 15,
                "machines": {
                    "local": {"max_worktrees": local_worktrees},
                    ENV: {"display_name": "Máy A", "agents": agents, "max_running": max_running,
                          "max_worktrees": 10},
                },
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(cfg_dir)
    cfg.projects["demo-game"]["local_path"] = str(main)
    db = Database(tmp_path / "data" / "agent_hq.db")
    gl = FakeGitLabBridge()
    orca = FakeMultiOrca(worker)
    disp = Dispatcher(db=db, config=cfg, gitlab=gl, orca=orca, data_dir=tmp_path / "data")
    return cfg, db, gl, orca, disp, worker


def _new_task(db: Database, workflow: str = "bugfix-fast"):
    return db.create_task(
        project_slug="demo-game",
        title="Fix combo timer",
        description="Combo must last 3 seconds",
        workflow_id=workflow,
        status=TaskStatus.TODO.value,
        base_branch="develop",
    )


# ---------------------------------------------------------------------- unit


def test_selector_prefix_round_trip():
    assert with_env(ENV, "id:abc::C:/w") == "@may-tho-a/id:abc::C:/w"
    assert with_env(None, "id:abc") == "id:abc"
    assert with_env(LOCAL, "term_1") == "term_1"
    assert with_env(ENV, "@may-tho-a/term_1") == "@may-tho-a/term_1"
    assert split_env("@may-tho-a/term_1") == (ENV, "term_1")
    assert split_env("orca_session_id:x") == (None, "orca_session_id:x")


def test_without_machines_file_everything_stays_local():
    machines = parse_machines(None)
    assert list(machines) == [LOCAL]
    assert machines[LOCAL].max_worktrees is None  # no limit, as before


def test_ci_defines_prefer_the_android_test_build():
    variables = {"UNITY_ANDROID_RELEASE_DEFINES": "", "UNITY_ANDROID_TEST_DEFINES": DEFINES}
    assert ci_defines({}, variables) == DEFINES
    assert ci_defines({"unity_defines": ["A", "B"]}, variables) == "A;B"
    script = prepare_script({"unity_root": "DemoGame"}, branch="agent/x", defines=DEFINES, remote=True)
    assert "/.agent-hq/" in script
    assert "/DemoGame/Assets/csc.rsp.meta" in script
    assert "-define:" + DEFINES in script
    assert "merge --ff-only FETCH_HEAD" in script


# ---------------------------------------------------------------------- dispatch


def test_code_roles_go_to_a_worker_and_light_roles_stay_here(tmp_path: Path):
    cfg, db, gl, orca, disp, worker = _setup(tmp_path, agents=["claude", "codex"])
    task = _new_task(db, "feature-mechanic")

    disp.tick()
    planner = orca.launches[-1]
    assert planner["role"] == "planner"
    assert split_env(planner["worktree_selector"])[0] is None  # main machine
    assert planner["remote_api"] is None
    assert db.get_task(task.id).machine is None

    Path(planner["result_file"]).write_text(
        json.dumps({"role": "planner", "status": "ready", "summary": "ok",
                    "spec_markdown": "# Spec", "plan_markdown": "# Plan"}),
        encoding="utf-8",
    )
    disp.tick()
    impl = orca.launches[-1]
    assert impl["role"] == "implementer"
    assert split_env(impl["worktree_selector"])[0] == ENV
    assert orca.worktree_calls[-1] == {
        "repo_id": f"repo-{ENV}", "branch_name": db.get_task(task.id).branch_name, "environment": ENV,
    }
    # The agent fetches its prompt and uploads its result over HTTP.
    api = impl["remote_api"]
    assert api["url"].startswith("http://192.168.1.10:8788/agent/runs/")
    run = db.get_run(db.get_task(task.id).active_run_id)
    assert run.machine == ENV
    assert (Path(run.prompt_path).parent / "agent_token").read_text(encoding="utf-8") == api["token"]
    prompt = Path(impl["prompt_file"]).read_text(encoding="utf-8")
    assert "result: .agent-hq/result.json" in prompt
    assert "Delivering Your Result" in prompt
    # The worktree was prepared on the worker with CI defines.
    prep = orca.scripts[-1]
    assert prep["environment"] == ENV and prep["cwd"] == str(worker)
    assert "-define:" + DEFINES in prep["script"]
    t = db.get_task(task.id)
    assert t.machine == ENV and t.worktree_selector.startswith(f"@{ENV}/")


def test_worker_branch_is_guarded_here_and_reviewer_follows_the_task(tmp_path: Path):
    cfg, db, gl, orca, disp, worker = _setup(tmp_path, agents=["claude", "codex"])
    task = _new_task(db)
    disp.tick()
    impl = orca.launches[-1]
    branch = db.get_task(task.id).branch_name

    # The agent works on the worker and pushes its branch.
    _git(worker, "checkout", "-b", branch)
    (worker / "DemoGame" / "Assets" / "Scripts" / "Game.cs").write_text(
        "public class Game { public int Combo = 3; }\n", encoding="utf-8"
    )
    _git(worker, "commit", "-am", "combo")
    _git(worker, "push", "-u", "origin", branch)
    Path(impl["result_file"]).write_text(
        json.dumps({"role": "implementer", "status": "completed", "summary": "done"}), encoding="utf-8"
    )

    disp.tick()
    t = db.get_task(task.id)
    assert t.status in (TaskStatus.AI_CROSS_REVIEW.value,)
    assert t.mr_iid is not None
    guard_dir = tmp_path / "data" / "guard" / "demo-game"
    assert (guard_dir / "DemoGame" / "Assets" / "Scripts" / "Game.cs").read_text(encoding="utf-8").startswith(
        "public class Game { public int Combo"
    )
    # Library/Bee of the worker worktree was dropped after the code run.
    assert any("Library/Bee" in s["script"] for s in orca.scripts)
    # The reviewer runs on the same machine, with a vendor installed there.
    rev = orca.launches[-1]
    assert rev["role"] == "reviewer"
    assert split_env(rev["worktree_selector"])[0] == ENV
    assert rev["provider"] != impl["provider"]


def test_reviewer_waits_when_its_vendor_is_not_on_the_machine(tmp_path: Path):
    cfg, db, gl, orca, disp, worker = _setup(tmp_path, agents=["claude"])
    task = _new_task(db)
    disp.tick()
    assert orca.launches[-1]["provider"] == "claude"  # codex missing on the worker
    db.finish_run(db.get_task(task.id).active_run_id, status="completed")
    db.transition_task(task.id, TaskStatus.AI_CROSS_REVIEW, active_run_id=None, implementer_provider="claude")

    summary = disp.tick()
    reasons = {s["reason"] for s in summary["skipped"] if s["task_id"] == task.id}
    assert reasons == {"no_agent_on_machine"}
    assert db.get_task(task.id).status == TaskStatus.AI_CROSS_REVIEW.value


def test_machine_slots_limit_running_agents(tmp_path: Path):
    cfg, db, gl, orca, disp, worker = _setup(tmp_path, agents=["claude", "codex"], max_running=1)
    cfg.projects["demo-game"]["max_parallel_writers"] = 3
    t1 = _new_task(db)
    t2 = _new_task(db)
    summary = disp.tick()
    assert len([d for d in summary["dispatched"] if d["role"] == "implementer"]) == 1
    waiting = [s for s in summary["skipped"] if s["task_id"] in (t1.id, t2.id)]
    assert waiting and waiting[0]["reason"] == "no_machine"


def test_worker_without_the_repo_is_skipped(tmp_path: Path):
    cfg, db, gl, orca, disp, worker = _setup(tmp_path, agents=["claude", "codex"], local_worktrees=0)
    orca.find_repo_id = lambda environment, key: None  # project not cloned on the worker
    task = _new_task(db)
    summary = disp.tick()
    assert not summary["dispatched"]
    assert [s["reason"] for s in summary["skipped"] if s["task_id"] == task.id] == ["repo_missing_on_machine"]

    # When the main machine accepts code tasks, it takes the task instead.
    cfg.machines["local"].max_worktrees = 2
    disp.tick()
    assert db.get_task(task.id).machine == LOCAL
    assert split_env(orca.launches[-1]["worktree_selector"])[0] is None


# ---------------------------------------------------------------------- offline


def test_offline_worker_pauses_the_timeout_then_asks_the_person(tmp_path: Path):
    cfg, db, gl, orca, disp, worker = _setup(tmp_path, agents=["claude", "codex"])
    task = _new_task(db)
    disp.tick()
    run_id = db.get_task(task.id).active_run_id

    # Started long ago: without the offline rule this run would time out now.
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with db.connect() as conn:
        conn.execute("UPDATE runs SET started_at = ? WHERE run_id = ?", (old, run_id))
    orca.online[ENV] = False
    summary = disp.tick()
    assert any(w.get("machine_offline") == ENV for w in summary["waiting"])
    assert db.get_task(task.id).status == TaskStatus.IN_PROGRESS.value

    # Offline longer than the grace period: the person decides.
    since = (datetime.now(timezone.utc) - timedelta(minutes=20)).replace(microsecond=0).isoformat()
    db.set_setting(Dispatcher.MACHINE_OFFLINE_SETTING, json.dumps({ENV: since}))
    disp.tick()
    t = db.get_task(task.id)
    assert t.status == TaskStatus.BLOCKED.value
    assert t.blocked_reason.startswith("machine_offline")
    att = build_attention(t, db.list_runs(t.id), db.list_comments(t.id))
    assert {a["id"] for a in att["actions"]} >= {"rerun", "move_machine"}

    moved = resolve_task(db=db, cfg=cfg, task_id=t.id, action="move_machine", orca=orca)
    assert moved.machine is None and moved.worktree_selector is None
    assert moved.status == TaskStatus.IN_PROGRESS.value
    orphans = json.loads(db.get_setting("orphan_worktrees") or "[]")
    assert orphans and orphans[0]["selector"].startswith(f"@{ENV}/")


def test_machine_back_online_returns_the_lost_time(tmp_path: Path):
    cfg, db, gl, orca, disp, worker = _setup(tmp_path, agents=["claude", "codex"])
    task = _new_task(db)
    disp.tick()
    run_id = db.get_task(task.id).active_run_id
    since = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(microsecond=0).isoformat()
    db.set_setting(Dispatcher.MACHINE_OFFLINE_SETTING, json.dumps({ENV: since}))
    disp.tick()  # online again
    assert db.get_run(run_id).paused_seconds >= 290
    assert json.loads(db.get_setting(Dispatcher.MACHINE_OFFLINE_SETTING)) == {}


# ---------------------------------------------------------------------- agent API


def _serve(db: Database):
    server = create_agent_api_server(db, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _request(url: str, *, token: str | None = None, data: bytes | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    if token:
        req.add_header("X-Agent-Token", token)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_agent_api_serves_the_prompt_and_saves_the_result(tmp_path: Path):
    db = Database(tmp_path / "agent_hq.db")
    task = _new_task(db)
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "prompt.md").write_text("# Prompt", encoding="utf-8")
    db.create_run(run_id="r1", task_id=task.id, role="implementer", provider="claude",
                  prompt_path=str(run_dir / "prompt.md"), result_path=str(run_dir / "result.json"))
    token = issue_token(run_dir)
    server, base = _serve(db)
    try:
        assert _request(f"{base}/agent/runs/r1/prompt")[0] == 403
        assert _request(f"{base}/agent/runs/r1/prompt", token="wrong")[0] == 403
        assert _request(f"{base}/agent/runs/nope/prompt", token=token)[0] == 403
        status, body = _request(f"{base}/agent/runs/r1/prompt", token=token)
        assert status == 200 and body == b"# Prompt"

        assert _request(f"{base}/agent/runs/r1/result", token=token, data=b"not json")[0] == 400
        status, _ = _request(f"{base}/agent/runs/r1/result", token=token, data=b'{"status": "completed"}')
        assert status == 200
        assert json.loads((run_dir / "result.json").read_text(encoding="utf-8")) == {"status": "completed"}

        db.finish_run("r1", status="completed")
        assert _request(f"{base}/agent/runs/r1/result", token=token, data=b'{"a": 1}')[0] == 409
    finally:
        server.shutdown()
        server.server_close()


def test_result_body_tolerates_bom_and_fence():
    assert parse_result_body("\ufeff{\"a\": 1}".encode("utf-8")) == {"a": 1}
    assert parse_result_body(b"```json\n{\"a\": 2}\n```") == {"a": 2}
