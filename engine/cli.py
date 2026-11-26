"""Agent Swarm Command Line Interface."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from engine import paths
from engine.config_loader import ConfigError, infer_project_type, load_config, resolve_role
from engine.db import Database
from engine.dispatcher import Dispatcher
from engine.gitlab_bridge import GitLabBridge
from engine.models import ALL_STATUSES, TaskStatus
from engine.orca_bridge import OrcaBridge
from engine.precheck import check_actionable
from engine.task_actions import RESOLVE_ACTIONS, ActionError, resolve_task
from engine.test_integrity_guard import run_test_integrity_guard
from engine.unity_meta_guard import run_unity_meta_guard


def _default_db_path() -> Path:
    return paths.db_path()


def _default_config_dir() -> Path:
    return paths.config_dir()


def _parse_override_pairs(pairs: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in pairs or []:
        if "=" not in p:
            raise ValueError(f"Expected role=provider[:tier] format, got {p!r}")
        k, v = p.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _cmd_init(args: argparse.Namespace) -> int:
    db = Database(args.db)
    cfg = load_config(args.config_dir)
    (Path(args.db).parent / "tasks").mkdir(parents=True, exist_ok=True)
    (Path(args.db).parent / "runs").mkdir(parents=True, exist_ok=True)
    payload = {
        "ok": True,
        "db_path": str(db.db_path),
        "providers": list(cfg.providers.keys()),
        "roles": list(cfg.roles.keys()),
        "workflows": list(cfg.workflows.keys()),
        "projects": list(cfg.projects.keys()),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    checks: dict[str, Any] = {}
    ok = True

    try:
        cfg = load_config(args.config_dir)
        checks["config"] = {
            "ok": True,
            "providers": list(cfg.providers.keys()),
            "roles": list(cfg.roles.keys()),
            "workflows": list(cfg.workflows.keys()),
            "projects": list(cfg.projects.keys()),
        }
    except Exception as exc:
        checks["config"] = {"ok": False, "error": str(exc)}
        print(json.dumps({"ok": False, "checks": checks}, ensure_ascii=False, indent=2))
        return 1

    # Cross-vendor sanity check
    try:
        rev_cands = [
            c.get("provider")
            for c in (cfg.roles.get("reviewer", {}).get("candidates") or [])
            if c.get("provider")
        ]
        if len(rev_cands) < 2:
            rev_cands = list(cfg.providers.keys())[:2]
        pairs: dict[str, str] = {}
        cv_ok = len(rev_cands) >= 2
        for cand_pid in rev_cands:
            src_vendor = cfg.providers.get(cand_pid, {}).get("vendor")
            resolved = resolve_role(cfg, "reviewer", implementer_provider=cand_pid)
            pairs[f"when_{cand_pid}"] = f"{resolved.provider_id} ({resolved.vendor})"
            if not src_vendor or resolved.vendor == src_vendor:
                cv_ok = False
        checks["cross_vendor"] = {"ok": cv_ok, **pairs}
        if not cv_ok:
            ok = False
    except Exception as exc:
        checks["cross_vendor"] = {"ok": False, "error": str(exc)}
        ok = False

    orca = OrcaBridge()
    try:
        st = orca.check_status()
        agents = orca.list_installed_agents()
        repos = orca.list_repos()
        repo_ids = {r.get("id") for r in repos}
        linked = {
            slug: (p.get("orca_repo_id") in repo_ids)
            for slug, p in cfg.projects.items()
        }
        checks["orca"] = {
            "ok": bool(st.get("runtime", {}).get("reachable")),
            "version": st.get("runtime", {}).get("appVersion"),
            "installed_agents": [a.get("id") for a in agents],
            "projects_linked": linked,
        }
        if not checks["orca"]["ok"] or not all(linked.values()):
            ok = False
    except Exception as exc:
        checks["orca"] = {"ok": False, "error": str(exc)}
        ok = False

    gl = GitLabBridge()
    gl_checks: dict[str, Any] = {}
    checked_hosts: set[str] = set()
    for slug, proj in cfg.projects.items():
        if proj.get("vcs") != "gitlab":
            continue
        host = proj["gitlab_host"]
        if host not in checked_hosts:
            checked_hosts.add(host)
            auth = gl.check_auth(host)
            gl_checks[f"auth:{host}"] = auth
            if not auth["ok"]:
                ok = False
        try:
            pinfo = gl.get_project_info(host, proj["gitlab_project_id"])
            gl_checks[f"project:{slug}"] = {
                "ok": True,
                "id": pinfo.get("id"),
                "path_with_namespace": pinfo.get("path_with_namespace"),
                "default_branch": pinfo.get("default_branch"),
            }
        except Exception as exc:
            gl_checks[f"project:{slug}"] = {"ok": False, "error": str(exc)}
            ok = False
    checks["gitlab"] = gl_checks

    tailscale = shutil.which("tailscale")
    checks["binaries"] = {
        "tailscale": tailscale or "NOT FOUND",
        "git": shutil.which("git") or "NOT FOUND",
        "glab": shutil.which("glab") or "NOT FOUND",
    }

    print(json.dumps({"ok": ok, "checks": checks}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def _cmd_projects(args: argparse.Namespace) -> int:
    cfg = load_config(args.config_dir)
    if args.proj_cmd == "list":
        print(json.dumps(cfg.projects, ensure_ascii=False, indent=2))
        return 0

    if args.proj_cmd == "sync-orca":
        orca = OrcaBridge()
        orca_repos = orca.list_repos()
        by_path = {
            str(Path(r["path"]).resolve()).lower(): r["id"]
            for r in orca_repos
            if r.get("path") and r.get("id")
        }
        updates: dict[str, str] = {}
        for slug, proj in cfg.projects.items():
            norm_path = str(Path(proj["local_path"]).resolve()).lower()
            if norm_path in by_path and proj.get("orca_repo_id") != by_path[norm_path]:
                updates[slug] = by_path[norm_path]

        if args.apply and updates:
            proj_yaml_path = Path(args.config_dir) / "projects.yaml"
            raw = yaml.safe_load(proj_yaml_path.read_text(encoding="utf-8"))
            for slug, rid in updates.items():
                raw["projects"][slug]["orca_repo_id"] = rid
            proj_yaml_path.write_text(
                yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8"
            )
        print(
            json.dumps(
                {"applied": bool(args.apply), "updates": updates, "orca_repos_found": len(orca_repos)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    return 1


def _cmd_roles(args: argparse.Namespace) -> int:
    cfg = load_config(args.config_dir)
    if args.roles_cmd == "list":
        print(json.dumps(cfg.roles, ensure_ascii=False, indent=2))
        return 0
    if args.roles_cmd == "resolve":
        overrides = _parse_override_pairs(args.override)
        res = resolve_role(
            cfg,
            args.role,
            workflow_id=args.workflow,
            card_overrides=overrides,
            implementer_provider=args.implementer,
        )
        print(json.dumps(res.__dict__, ensure_ascii=False, indent=2))
        return 0
    return 1


def _cmd_task(args: argparse.Namespace) -> int:
    db = Database(args.db)
    cfg = load_config(args.config_dir)

    if args.task_cmd == "add":
        if args.project not in cfg.projects:
            raise ConfigError(f"Unknown project slug: {args.project!r}")
        if args.workflow not in cfg.workflows:
            raise ConfigError(f"Unknown workflow: {args.workflow!r}")
        proj = cfg.projects[args.project]
        base_branch = args.base_branch or proj["default_base_branch"]
        overrides = _parse_override_pairs(args.override)
        dep_ids: list[str] = []
        for raw_dep in args.depends_on or []:
            for part in str(raw_dep).split(","):
                cleaned = part.strip()
                if cleaned:
                    dep_ids.append(cleaned)
        task = db.create_task(
            project_slug=args.project,
            title=args.title,
            description=args.desc or "",
            workflow_id=args.workflow,
            status=args.status,
            base_branch=base_branch,
            role_overrides=overrides,
            priority=args.priority,
            depends_on=dep_ids,
        )
        print(json.dumps(task.__dict__, ensure_ascii=False, indent=2))
        return 0

    if args.task_cmd == "list":
        tasks = db.list_tasks(status=args.status, project_slug=args.project)
        print(json.dumps([t.__dict__ for t in tasks], ensure_ascii=False, indent=2))
        return 0

    if args.task_cmd == "show":
        task = db.get_task(args.task_id)
        if not task:
            print(json.dumps({"error": f"Task not found: {args.task_id}"}), file=sys.stderr)
            return 1
        runs = [r.__dict__ for r in db.list_runs(task.id)]
        comments = [c.__dict__ for c in db.list_comments(task.id)]
        print(
            json.dumps(
                {"task": task.__dict__, "runs": runs, "comments": comments},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.task_cmd == "move":
        if args.to_status not in ALL_STATUSES:
            print(f"Invalid status {args.to_status!r}. Valid: {sorted(ALL_STATUSES)}", file=sys.stderr)
            return 1
        task = db.transition_task(args.task_id, args.to_status)
        print(json.dumps(task.__dict__, ensure_ascii=False, indent=2))
        return 0

    if args.task_cmd in ("answer", "feedback", "resolve"):
        # Same code path as the web UI, so counters and running agents are handled alike.
        if args.task_cmd == "resolve":
            action, text, checked = args.action, args.text or "", True
        else:
            action = "answer" if args.task_cmd == "answer" else "reply"
            text, checked = args.text, False
        try:
            updated = resolve_task(
                db=db,
                cfg=cfg,
                task_id=args.task_id,
                action=action,
                text=text,
                gitlab=GitLabBridge(),
                orca=OrcaBridge(),
                check_allowed=checked,
            )
        except KeyError:
            print(json.dumps({"error": f"Task not found: {args.task_id}"}), file=sys.stderr)
            return 1
        except ActionError as exc:
            print(json.dumps({"error": str(exc), "code": exc.code}, ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps(updated.__dict__, ensure_ascii=False, indent=2))
        return 0

    return 1


def _cmd_guard(args: argparse.Namespace) -> int:
    cfg = load_config(args.config_dir)
    if args.project not in cfg.projects:
        raise ConfigError(f"Unknown project: {args.project!r}")
    proj = cfg.projects[args.project]
    repo_path = Path(proj["local_path"])

    if args.guard_cmd == "meta":
        is_unity = infer_project_type(proj) == "unity"
        changed_files: list[str] | None = None
        if args.diff_only:
            base = args.base_branch or proj["default_base_branch"]
            proc = subprocess.run(
                ["git", "-C", str(repo_path), "diff", "--name-only", f"{base}...HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            changed_files = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        elif not is_unity:
            proc = subprocess.run(
                ["git", "-C", str(repo_path), "ls-files"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            if proc.returncode == 0:
                changed_files = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        res = run_unity_meta_guard(
            repo_path,
            unity_root=proj.get("unity_root", ""),
            changed_files=changed_files,
            sensitive_paths=proj.get("sensitive_paths") or [],
            protected_paths=proj.get("protected_paths") or [],
            high_risk_patterns=proj.get("high_risk_patterns") or [],
            diff_only=bool(args.diff_only) or (not is_unity),
            skip_unity_meta=not is_unity,
        )
        payload = {
            "passed": res.passed,
            "stats": res.stats,
            "errors": [e.__dict__ for e in res.errors],
            "warnings": [w.__dict__ for w in res.warnings],
            "high_risk_files": res.high_risk_files,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if res.passed else 1

    if args.guard_cmd == "tests":
        base = args.base_branch or proj["default_base_branch"]
        proc = subprocess.run(
            ["git", "-C", str(repo_path), "diff", f"{base}...HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        res = run_test_integrity_guard(proc.stdout)
        payload = {
            "passed": res.passed,
            "stats": res.stats,
            "errors": [e.__dict__ for e in res.errors],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if res.passed else 1

    return 1


def _cmd_precheck(args: argparse.Namespace) -> int:
    db = Database(args.db)
    actionable, details = check_actionable(db=db, config_dir=args.config_dir)
    print(json.dumps(details, ensure_ascii=False, indent=2))
    return 0 if actionable else 1


def _cmd_tick(args: argparse.Namespace) -> int:
    db = Database(args.db)
    cfg = load_config(args.config_dir)
    disp = Dispatcher(db=db, config=cfg, gitlab=GitLabBridge(), orca=OrcaBridge())
    res = disp.tick(dry_run=bool(args.dry_run))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_pause(args: argparse.Namespace) -> int:
    db = Database(args.db)
    db.set_setting("paused", "true")
    print(json.dumps({"paused": True}))
    return 0


def _cmd_resume(args: argparse.Namespace) -> int:
    db = Database(args.db)
    db.set_setting("paused", "false")
    print(json.dumps({"paused": False}))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    db = Database(args.db)
    tasks = db.list_tasks()
    counts: dict[str, int] = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    payload = {
        "paused": db.is_paused(),
        "auto_poll_enabled": db.is_auto_poll_enabled(),
        "poll_interval_seconds": db.get_poll_interval_seconds(),
        "max_concurrent_workers": db.get_max_concurrent_workers(),
        "active_runs": [r.__dict__ for r in db.get_active_runs()],
        "task_counts": counts,
        "total_tasks": len(tasks),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    from engine.server import serve_forever

    serve_forever(
        host=args.host,
        port=args.port,
        db_path=args.db,
        config_dir=args.config_dir,
        web_dist=args.web_dist,
        enable_poller=not args.no_poller,
    )
    return 0


def _cmd_import_data(args: argparse.Namespace) -> int:
    from engine.import_data import DataImportError, import_data

    try:
        report = import_data(args.source, args.home or None, force=args.force)
    except DataImportError as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agent-swarm", description="Agent Swarm Phase 1 Engine CLI")
    p.add_argument("--db", default=str(_default_db_path()), help="Path to SQLite database")
    p.add_argument("--config-dir", default=str(_default_config_dir()), help="Path to config YAML dir")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Initialize DB and validate YAML configs")
    sub.add_parser("doctor", help="Check Orca, GitLab, installed CLIs, and configs")
    sub.add_parser("precheck", help="0-token actionable gate (exit 0=work, 1=idle)")

    t_tick = sub.add_parser("tick", help="Run one scheduler/dispatcher tick")
    t_tick.add_argument("--dry-run", action="store_true", help="Plan actions without launching agents or pushing MRs")

    sub.add_parser("pause", help="Pause automatic dispatching")
    sub.add_parser("resume", help="Resume automatic dispatching")
    sub.add_parser("status", help="Show Agent Swarm queue and active run status")

    p_srv = sub.add_parser("serve", help="Start Agent Swarm REST API + PWA web server")
    p_srv.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    p_srv.add_argument("--port", type=int, default=8787, help="Port (default 8787)")
    p_srv.add_argument("--web-dist", default=str(paths.web_dist_dir()), help="Built PWA static dir")
    p_srv.add_argument("--no-poller", action="store_true", help="Disable background auto-poller thread")

    p_imp = sub.add_parser("import-data", help="Copy config, data and edited prompts from an old folder into the home dir")
    p_imp.add_argument("source", help="Old Agent Swarm folder (a git checkout); stop its server first")
    p_imp.add_argument("--home", default="", help=f"Target home dir (default: {paths.HOME_ENV} or the installed home)")
    p_imp.add_argument("--force", action="store_true", help="Overwrite a home dir that already has data")

    # projects
    p_proj = sub.add_parser("projects", help="Manage registered projects")
    p_proj_sub = p_proj.add_subparsers(dest="proj_cmd", required=True)
    p_proj_sub.add_parser("list", help="List configured projects")
    p_sync = p_proj_sub.add_parser("sync-orca", help="Match projects against `orca repo list`")
    p_sync.add_argument("--apply", action="store_true", help="Write matched orca_repo_id values to projects.yaml")

    # roles
    p_roles = sub.add_parser("roles", help="Inspect and resolve configurable team roles")
    p_roles_sub = p_roles.add_subparsers(dest="roles_cmd", required=True)
    p_roles_sub.add_parser("list", help="List configured roles")
    p_res = p_roles_sub.add_parser("resolve", help="Resolve a role using 3-layer precedence + cross-vendor check")
    p_res.add_argument("--role", required=True)
    p_res.add_argument("--workflow", default=None)
    p_res.add_argument("--implementer", default=None)
    p_res.add_argument("--override", action="append", default=[], help="Override role=provider[:tier]")

    # task
    p_task = sub.add_parser("task", help="Manage Kanban tasks in SQLite")
    p_task_sub = p_task.add_subparsers(dest="task_cmd", required=True)
    p_add = p_task_sub.add_parser("add", help="Create a new task")
    p_add.add_argument("--project", required=True)
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--desc", default="")
    p_add.add_argument("--workflow", default="feature-mechanic")
    p_add.add_argument("--base-branch", default=None)
    p_add.add_argument("--status", default=TaskStatus.BACKLOG.value, choices=sorted(ALL_STATUSES))
    p_add.add_argument("--priority", type=int, default=0)
    p_add.add_argument("--override", action="append", default=[], help="Override role=provider[:tier]")
    p_add.add_argument(
        "--depends-on",
        action="append",
        default=[],
        help="Prerequisite task ID(s) that must be Done before dispatching (repeatable or comma-separated)",
    )

    p_tlist = p_task_sub.add_parser("list", help="List tasks")
    p_tlist.add_argument("--status", default=None)
    p_tlist.add_argument("--project", default=None)

    p_tshow = p_task_sub.add_parser("show", help="Show task, runs, and comments")
    p_tshow.add_argument("task_id")

    p_tmove = p_task_sub.add_parser(
        "move", help="Force a task status (admin escape hatch; prefer `task resolve`)"
    )
    p_tmove.add_argument("task_id")
    p_tmove.add_argument("to_status")

    p_tans = p_task_sub.add_parser("answer", help="Answer clarification questions and return to planning")
    p_tans.add_argument("task_id")
    p_tans.add_argument("text")

    p_tfb = p_task_sub.add_parser("feedback", help="Request human changes and re-enter loop")
    p_tfb.add_argument("task_id")
    p_tfb.add_argument("text")

    p_tres = p_task_sub.add_parser(
        "resolve", help="Do what a waiting task needs (same actions as the web inbox)"
    )
    p_tres.add_argument("task_id")
    p_tres.add_argument("action", choices=RESOLVE_ACTIONS)
    p_tres.add_argument("--text", default="", help="Answer, feedback or note for the agent")

    # guard
    p_mach = sub.add_parser("machines", help="Worker machines (config/machines.yaml)")
    p_mach_sub = p_mach.add_subparsers(dest="machines_cmd", required=True)
    p_mach_sub.add_parser("list", help="Show each worker: online, projects cloned")
    p_mclone = p_mach_sub.add_parser("clone", help="Clone every project a worker lacks (one at a time)")
    p_mclone.add_argument("machine", help="Machine name from machines.yaml")
    p_mclone.add_argument("--destination", required=True, help="Parent folder on the worker, e.g. D:/Work/Project")
    p_mclone.add_argument("--project", action="append", default=None, help="Only these project slugs")

    p_guard = sub.add_parser("guard", help="Run Layer 2A Unity/Test deterministic guards")
    p_guard_sub = p_guard.add_subparsers(dest="guard_cmd", required=True)
    p_gm = p_guard_sub.add_parser("meta", help="Run unity-meta-guard")
    p_gm.add_argument("--project", required=True)
    p_gm.add_argument("--diff-only", action="store_true")
    p_gm.add_argument("--base-branch", default=None)

    p_gt = p_guard_sub.add_parser("tests", help="Run test-integrity-guard against git diff")
    p_gt.add_argument("--project", required=True)
    p_gt.add_argument("--base-branch", default=None)

    return p


def _cmd_machines(args: argparse.Namespace) -> int:
    from engine.machine_setup import clone_missing_projects, machine_report

    cfg = load_config(_default_config_dir())
    orca = OrcaBridge()
    if args.machines_cmd == "list":
        rows = machine_report(cfg, orca)
        if not rows:
            print("No worker machines in config/machines.yaml.")
        for row in rows:
            state = "online" if row["online"] else "OFFLINE"
            print(f"{row['machine']} ({row['display_name']}): {state}")
            for slug, repo_id in row["projects"].items():
                print(f"  {slug:32} {'cloned ' + repo_id if repo_id else 'MISSING'}")
        return 0
    if args.machines_cmd == "clone":
        machine = cfg.machines.get(args.machine)
        if machine is None or machine.is_local:
            print(f"Unknown worker machine: {args.machine}")
            return 2
        outcomes = clone_missing_projects(
            cfg, orca, machine, destination=args.destination, only=args.project
        )
        print(json.dumps(outcomes, ensure_ascii=False, indent=2))
        return 0
    return 2


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "init": _cmd_init,
        "doctor": _cmd_doctor,
        "projects": _cmd_projects,
        "roles": _cmd_roles,
        "task": _cmd_task,
        "guard": _cmd_guard,
        "machines": _cmd_machines,
        "precheck": _cmd_precheck,
        "tick": _cmd_tick,
        "pause": _cmd_pause,
        "resume": _cmd_resume,
        "status": _cmd_status,
        "serve": _cmd_serve,
        "import-data": _cmd_import_data,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
