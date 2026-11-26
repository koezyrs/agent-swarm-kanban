"""Machines that run agents: the main machine ("local") and paired Orca workers.

Without `config/machines.yaml` every agent runs on this machine, exactly as before.
With it, roles that need a worktree (implementer, ci_fixer, reviewer) run on a
worker; a task keeps its machine for its whole life because its worktree lives
there.

Selectors and session IDs of a task on a worker carry the machine's Orca
environment as a prefix (`@may-tho-a/id:...`, `@may-tho-a/term_...`), so every
Orca call made with them reaches the right machine without passing the machine
around separately.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

LOCAL = "local"
WORKTREE_ROLES = ("implementer", "ci_fixer", "reviewer")
WRITER_ROLES = ("implementer", "ci_fixer")
DEFAULT_OFFLINE_GRACE_MINUTES = 15
DEFAULT_AGENT_API_PORT = 8788


def split_env(value: str | None) -> tuple[str | None, str]:
    """`@env/rest` -> ("env", "rest"); anything else -> (None, value)."""
    text = str(value or "")
    if text.startswith("@") and "/" in text:
        env, rest = text[1:].split("/", 1)
        if env:
            return env, rest
    return None, text


def with_env(environment: str | None, value: str | None) -> str | None:
    """Prefix a selector or session ID with its Orca environment (no-op for local)."""
    if value is None or not environment or environment == LOCAL:
        return value
    env, rest = split_env(value)
    if env:
        return value
    return f"@{environment}/{rest}"


def is_remote_value(value: str | None) -> bool:
    return split_env(value)[0] is not None


@dataclass
class Machine:
    name: str
    display_name: str
    environment: str | None  # None = this machine
    enabled: bool = True
    # Agents at once (RAM). None = no limit beyond the global caps.
    max_running: int | None = None
    # Task worktrees kept at once (disk). None = no limit, 0 = never.
    max_worktrees: int | None = None
    # Orca agent IDs installed on the machine. None = every agent.
    agents: list[str] | None = None
    # Orca repo ID per project slug; found by remote URL when missing.
    repos: dict[str, str] = field(default_factory=dict)

    @property
    def is_local(self) -> bool:
        return self.environment is None

    def has_agent(self, orca_agent: str | None) -> bool:
        return self.agents is None or not orca_agent or orca_agent in self.agents

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "environment": self.environment,
            "enabled": self.enabled,
            "max_running": self.max_running,
            "max_worktrees": self.max_worktrees,
            "agents": self.agents,
        }


def _opt_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def parse_machines(raw: dict[str, Any] | None) -> dict[str, Machine]:
    """Machines from machines.yaml; always includes `local`.

    Without a file the only machine is `local` with no limits, so task worktrees
    stay on this machine as before.
    """
    entries = dict((raw or {}).get("machines") or {})
    machines: dict[str, Machine] = {}
    local_raw = dict(entries.pop(LOCAL, None) or {})
    configured = bool(raw and raw.get("machines"))
    machines[LOCAL] = Machine(
        name=LOCAL,
        display_name=str(local_raw.get("display_name") or "Máy chính"),
        environment=None,
        enabled=bool(local_raw.get("enabled", True)),
        max_running=_opt_int(local_raw.get("max_running")),
        max_worktrees=_opt_int(local_raw.get("max_worktrees")) if configured else None,
        agents=list(local_raw["agents"]) if local_raw.get("agents") else None,
    )
    for name, spec in entries.items():
        spec = dict(spec or {})
        env = str(spec.get("environment") or name).strip()
        machines[str(name)] = Machine(
            name=str(name),
            display_name=str(spec.get("display_name") or name),
            environment=env,
            enabled=bool(spec.get("enabled", True)),
            max_running=_opt_int(spec.get("max_running")),
            max_worktrees=_opt_int(spec.get("max_worktrees")),
            agents=list(spec["agents"]) if spec.get("agents") else None,
            repos={str(k): str(v) for k, v in (spec.get("repos") or {}).items()},
        )
    return machines


def has_workers(machines: dict[str, Machine]) -> bool:
    return any(not m.is_local and m.enabled for m in machines.values())


def machine_for_environment(machines: dict[str, Machine], environment: str | None) -> Machine | None:
    if not environment:
        return machines.get(LOCAL)
    return next((m for m in machines.values() if m.environment == environment), None)


def agent_api_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Where workers reach this server to fetch prompts and upload results."""
    api = dict((raw or {}).get("agent_api") or {})
    port = _opt_int(api.get("port")) or DEFAULT_AGENT_API_PORT
    return {
        "bind": str(api.get("bind") or "0.0.0.0"),
        "port": port,
        "url": str(api.get("url") or "").rstrip("/"),
    }


def offline_grace_seconds(raw: dict[str, Any] | None) -> float:
    try:
        minutes = float((raw or {}).get("offline_grace_minutes", DEFAULT_OFFLINE_GRACE_MINUTES))
    except (TypeError, ValueError):
        minutes = DEFAULT_OFFLINE_GRACE_MINUTES
    return max(0.0, minutes * 60)
