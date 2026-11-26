"""Checking worker machines and cloning every project onto them (`hq machines ...`)."""

from __future__ import annotations

import subprocess
import time
from typing import Any, Callable

from engine.config_loader import AgentSwarmConfig
from engine.machines import Machine
from engine.orca_bridge import OrcaBridge, OrcaError, _resolve_cmd


def project_remote_key(project: dict[str, Any]) -> str | None:
    host = str(project.get("gitlab_host") or "").strip()
    path = str(project.get("gitlab_path") or "").strip().strip("/")
    return f"{host}/{path}".lower() if host and path else None


def machine_report(cfg: AgentSwarmConfig, orca: OrcaBridge) -> list[dict[str, Any]]:
    """Per worker: online, and which projects it has cloned."""
    rows: list[dict[str, Any]] = []
    for machine in cfg.machines.values():
        if machine.is_local:
            continue
        online = orca.machine_online(machine.environment, refresh=True)
        projects: dict[str, str | None] = {}
        if online:
            for slug, project in cfg.projects.items():
                key = project_remote_key(project)
                if not key:
                    continue
                projects[slug] = machine.repos.get(slug) or orca.find_repo_id(machine.environment, key)
        rows.append({"machine": machine.name, "display_name": machine.display_name, "online": online,
                     "projects": projects})
    return rows


def _environment_id(orca: OrcaBridge, name: str) -> str | None:
    envs = orca._run_orca(["environment", "list", "--json"]).get("result", {}).get("environments", [])
    for env in envs:
        if env.get("name") == name or env.get("id") == name:
            return env.get("id")
    return None


def clone_missing_projects(
    cfg: AgentSwarmConfig,
    orca: OrcaBridge,
    machine: Machine,
    *,
    destination: str,
    only: list[str] | None = None,
    wait_seconds: int = 3600,
    log: Callable[[str], None] = print,
) -> dict[str, str]:
    """Clone each project the worker lacks, one after another; returns slug -> outcome.

    `orca project setup-clone` gives up waiting after about 30 s while the clone
    goes on, so each clone is started and then polled until the repo shows up.
    """
    if machine.is_local or not machine.environment:
        raise ValueError("clone needs a worker machine")
    env_id = _environment_id(orca, machine.environment)
    if not env_id:
        raise OrcaError(f"Orca has no paired environment named {machine.environment!r}")
    outcomes: dict[str, str] = {}
    for slug, project in cfg.projects.items():
        if only and slug not in only:
            continue
        key = project_remote_key(project)
        if not key:
            outcomes[slug] = "skipped: no gitlab_host/gitlab_path"
            continue
        cache = orca.__dict__.get("_repo_ids", {})
        cache.pop((machine.environment, key), None)
        if orca.find_repo_id(machine.environment, key):
            outcomes[slug] = "present"
            continue
        log(f"[{machine.name}] cloning {key} into {destination} ...")
        args = [
            "project", "setup-clone",
            "--project", f"git:{key}",
            "--host", f"runtime:{env_id}",
            "--url", f"https://{key}.git",
            "--destination", destination,
            "--json",
        ]
        try:
            subprocess.run(_resolve_cmd(orca.orca_bin, args), capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            pass  # the clone keeps going on the worker
        deadline = time.monotonic() + wait_seconds
        found = None
        while time.monotonic() < deadline:
            cache.pop((machine.environment, key), None)
            try:
                found = orca.find_repo_id(machine.environment, key)
            except OrcaError:
                found = None
            if found:
                break
            time.sleep(20)
        outcomes[slug] = f"cloned ({found})" if found else "not finished; check Orca on the worker"
        log(f"[{machine.name}] {slug}: {outcomes[slug]}")
    return outcomes
