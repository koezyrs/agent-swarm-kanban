"""Adding, changing and removing worker machines from the web (config/machines.yaml).

Pairing runs `orca environment add` with the link the worker prints (`orca pair`).
Cloning every project onto a new worker runs in a background thread; its progress
is kept in memory and shown on the Machines page.
"""
from __future__ import annotations

import re
import socket
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from engine.config_loader import AgentSwarmConfig, load_config
from engine.config_writer import _WRITE_LOCK, _atomic_write_text, _read_yaml_root
from engine.machines import DEFAULT_AGENT_API_PORT, LOCAL
from engine.machine_setup import clone_missing_projects, project_remote_key
from engine.orca_bridge import OrcaBridge

MACHINES_FILE = "machines.yaml"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
HEADER = """\
# Machines that run Agent Swarm agents. Without this file every agent runs on this machine.
# Edited by hand or from the web (Dự án > Máy). Roles that need a worktree (implementer,
# ci_fixer, reviewer) run on a worker paired in Orca; a task keeps its machine.
# agent_api: workers download prompts and upload results here (allow the port in the
# firewall of this machine). max_running: agents at once (one Unity import takes 7-9 GB
# RAM). max_worktrees: task worktrees kept (about 8 GB of disk each; 0 = none here).

"""
EDITABLE = ("display_name", "enabled", "max_running", "max_worktrees", "agents")


class MachineAdminError(Exception):
    pass


def lan_ip() -> str | None:
    """This machine's address on the default route (what workers on the LAN reach)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))  # no packet is sent for UDP connect
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def _write(config_dir: Path, doc: dict[str, Any]) -> AgentSwarmConfig:
    target = config_dir / MACHINES_FILE
    previous = target.read_text(encoding="utf-8") if target.exists() else None
    _atomic_write_text(target, HEADER + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
    try:
        return load_config(config_dir)
    except Exception:
        if previous is not None:
            _atomic_write_text(target, previous)
        else:
            target.unlink(missing_ok=True)
        raise


def _clean(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in EDITABLE:
        if key not in fields:
            continue
        value = fields[key]
        if key in ("max_running", "max_worktrees"):
            if value in (None, ""):
                out[key] = None
                continue
            try:
                value = int(value)
            except (TypeError, ValueError) as exc:
                raise MachineAdminError(f"{key} phải là số") from exc
            if value < 0:
                raise MachineAdminError(f"{key} không được âm")
        elif key == "agents":
            value = [str(a).strip() for a in (value or []) if str(a).strip()] or None
        elif key == "enabled":
            value = bool(value)
        elif key == "display_name":
            value = str(value or "").strip() or None
        out[key] = value
    return out


def save_machine(config_dir: Path | str, name: str, fields: dict[str, Any], *, environment: str | None = None) -> AgentSwarmConfig:
    """Add or change one machine. A new worker also makes sure agent_api is set."""
    cfg_dir = Path(config_dir)
    if name != LOCAL and not NAME_RE.fullmatch(name):
        raise MachineAdminError("Tên máy chỉ gồm chữ thường, số và dấu gạch ngang (vd. may-tho-c).")
    with _WRITE_LOCK:
        doc = _read_yaml_root(cfg_dir / MACHINES_FILE)
        if name != LOCAL and not doc.get("agent_api"):
            ip = lan_ip()
            if not ip:
                raise MachineAdminError("Không tìm được địa chỉ LAN của máy chính để máy thợ gửi kết quả về.")
            doc["agent_api"] = {"bind": "0.0.0.0", "port": DEFAULT_AGENT_API_PORT, "url": f"http://{ip}:{DEFAULT_AGENT_API_PORT}"}
        doc.setdefault("offline_grace_minutes", 15)
        machines = dict(doc.get("machines") or {})
        if LOCAL not in machines and name != LOCAL:
            # Code tasks need RAM and disk for Unity: by default they leave this machine.
            machines = {LOCAL: {"display_name": "Máy chính", "max_worktrees": 0}, **machines}
        entry = dict(machines.get(name) or {})
        if environment and name != LOCAL:
            entry["environment"] = environment
        for key, value in _clean(fields).items():
            if value is None:
                entry.pop(key, None)
            else:
                entry[key] = value
        machines[name] = entry
        doc["machines"] = machines
        ordered = {k: doc[k] for k in ("agent_api", "offline_grace_minutes", "machines") if k in doc}
        ordered.update({k: v for k, v in doc.items() if k not in ordered})
        return _write(cfg_dir, ordered)


def remove_machine(config_dir: Path | str, name: str) -> AgentSwarmConfig:
    if name == LOCAL:
        raise MachineAdminError("Không xóa được máy chính.")
    cfg_dir = Path(config_dir)
    with _WRITE_LOCK:
        doc = _read_yaml_root(cfg_dir / MACHINES_FILE)
        machines = dict(doc.get("machines") or {})
        if name not in machines:
            raise MachineAdminError(f"Không có máy {name}.")
        del machines[name]
        doc["machines"] = machines
        return _write(cfg_dir, doc)


def orca_environments(orca: OrcaBridge) -> list[dict[str, Any]]:
    res = orca._run_orca(["environment", "list", "--json"], timeout=30)
    out = []
    for env in (res.get("result") or {}).get("environments") or []:
        endpoints = env.get("endpoints") or []
        out.append(
            {
                "id": env.get("id"),
                "name": env.get("name"),
                "endpoint": (endpoints[0] or {}).get("endpoint") if endpoints else None,
                "last_used_at": env.get("lastUsedAt"),
            }
        )
    return out


def pair_environment(orca: OrcaBridge, name: str, pairing_code: str) -> None:
    code = pairing_code.strip()
    if not code.startswith("orca://pair"):
        raise MachineAdminError("Mã ghép phải bắt đầu bằng orca://pair (chạy `orca pair` trên máy thợ).")
    if any(env.get("name") == name for env in orca_environments(orca)):
        return
    orca._run_orca(["environment", "add", "--name", name, "--pairing-code", code, "--json"], timeout=60)


def unpair_environment(orca: OrcaBridge, environment: str) -> None:
    orca._run_orca(["environment", "rm", "--environment", environment, "--json"], timeout=30)


def machine_projects(cfg: AgentSwarmConfig, orca: OrcaBridge, name: str) -> dict[str, Any]:
    """Which projects the worker has cloned (needs it online)."""
    machine = cfg.machines.get(name)
    if machine is None or machine.is_local:
        raise MachineAdminError(f"{name} không phải máy thợ.")
    online = orca.machine_online(machine.environment, refresh=True)
    projects: dict[str, bool | None] = {}
    for slug, project in cfg.projects.items():
        key = project_remote_key(project)
        if not key:
            projects[slug] = None
            continue
        if not online:
            projects[slug] = None
            continue
        cache = orca.__dict__.get("_repo_ids", {})
        cache.pop((machine.environment, key), None)
        projects[slug] = bool(machine.repos.get(slug) or orca.find_repo_id(machine.environment, key))
    return {"online": online, "projects": projects}


class CloneJobs:
    """One background clone per worker; progress is read by the Machines page."""

    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def get(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(name)
            return dict(job, log=list(job["log"])) if job else None

    def all(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: dict(v, log=list(v["log"])) for k, v in self._jobs.items()}

    def start(self, config_dir: Path | str, orca: OrcaBridge, name: str, destination: str) -> dict[str, Any]:
        cfg = load_config(config_dir)
        machine = cfg.machines.get(name)
        if machine is None or machine.is_local:
            raise MachineAdminError(f"{name} không phải máy thợ.")
        if not destination.strip():
            raise MachineAdminError("Cần thư mục đích trên máy thợ, vd. D:/Work/Project.")
        with self._lock:
            job = self._jobs.get(name)
            if job and job["status"] == "running":
                return dict(job, log=list(job["log"]))
            job = {
                "status": "running",
                "destination": destination.strip(),
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": None,
                "log": [],
                "outcomes": {},
                "error": None,
            }
            self._jobs[name] = job

        def log(line: str) -> None:
            with self._lock:
                job["log"].append(line)
                del job["log"][:-50]

        def run() -> None:
            try:
                outcomes = clone_missing_projects(cfg, orca, machine, destination=job["destination"], log=log)
                with self._lock:
                    job["outcomes"] = outcomes
                    job["status"] = "done"
            except Exception as exc:  # shown on the page
                with self._lock:
                    job["status"] = "failed"
                    job["error"] = str(exc)
            finally:
                with self._lock:
                    job["finished_at"] = datetime.now(timezone.utc).isoformat()

        threading.Thread(target=run, name=f"clone-{name}", daemon=True).start()
        return self.get(name) or {}
