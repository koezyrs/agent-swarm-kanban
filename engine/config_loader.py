"""Configuration loader and 3-layer dynamic Role/Model/Cross-Vendor resolver."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import shutil

import yaml

from engine import paths
from engine.machines import Machine, parse_machines
from engine.models import ResolvedRole


class ConfigError(ValueError):
    """Raised when configuration files or role resolutions are invalid."""


def infer_project_type(project: dict[str, Any] | None) -> str:
    """Return canonical project type ('unity', 'web', 'app', or 'general')."""
    if not project:
        return "general"
    ptype = str(project.get("project_type") or "").strip().lower()
    if ptype in ("unity", "web", "app", "general"):
        return ptype
    if project.get("unity_root") or project.get("unity_version"):
        return "unity"
    return "general"


@dataclass
class AgentSwarmConfig:
    root_dir: Path
    config_dir: Path
    providers: dict[str, dict[str, Any]]
    roles: dict[str, dict[str, Any]]
    workflows: dict[str, dict[str, Any]]
    projects: dict[str, dict[str, Any]]
    # Raw machines.yaml ({} when the file is missing) and the parsed machines.
    machines_raw: dict[str, Any] = field(default_factory=dict)
    machines: dict[str, Machine] = field(default_factory=lambda: parse_machines(None))
    # Optional studio preset (studio.yaml): team defaults kept out of the public repo.
    studio: dict[str, Any] = field(default_factory=dict)


# Built-in roles and workflows, copied into a config folder that has none yet.
DEFAULTS_DIR = paths.APP_DIR / "config" / "defaults"
SEEDED_FILES = ("roles.yaml", "workflows.yaml")


def seed_default_files(cfg_dir: Path) -> None:
    """Copy the built-in roles/workflows into cfg_dir when they are missing."""
    for name in SEEDED_FILES:
        target, source = cfg_dir / name, DEFAULTS_DIR / name
        if not target.exists() and source.exists():
            cfg_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def load_studio(config_dir: Path | str | None = None) -> dict[str, Any]:
    """Read the optional studio preset; {} when there is none."""
    path = (Path(config_dir) if config_dir else paths.config_dir()) / "studio.yaml"
    if not path.exists():
        return {}
    return _read_yaml(path).get("studio") or {}


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"Missing configuration file: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"Expected mapping at root of {path}")
    return data


def _read_optional_yaml(path: Path) -> dict[str, Any]:
    """A config file a fresh install does not have yet: {} when missing."""
    return _read_yaml(path) if path.exists() else {}


def load_config(config_dir: Path | str | None = None) -> AgentSwarmConfig:
    cfg_dir = Path(config_dir) if config_dir else paths.config_dir()
    root_dir = cfg_dir.parent
    seed_default_files(cfg_dir)

    providers = _read_optional_yaml(cfg_dir / "providers.yaml").get("providers") or {}
    roles = _read_yaml(cfg_dir / "roles.yaml").get("roles", {})
    workflows = _read_yaml(cfg_dir / "workflows.yaml").get("workflows", {})
    projects = _read_optional_yaml(cfg_dir / "projects.yaml").get("projects") or {}
    machines_file = cfg_dir / "machines.yaml"
    machines_raw = _read_yaml(machines_file) if machines_file.exists() else {}

    if not roles:
        raise ConfigError("roles.yaml defines no roles")
    if not workflows:
        raise ConfigError("workflows.yaml defines no workflows")

    return AgentSwarmConfig(
        root_dir=root_dir,
        config_dir=cfg_dir,
        providers=providers,
        roles=roles,
        workflows=workflows,
        projects=projects,
        machines_raw=machines_raw,
        machines=parse_machines(machines_raw),
        studio=load_studio(cfg_dir),
    )


def _normalize_candidate(
    spec: str | dict[str, Any],
    base_provider: str | None = None,
    base_tier: str | None = None,
) -> dict[str, Any]:
    """Parse shorthand ('provider', 'provider:tier', 'provider:model:effort') or dict spec."""
    if isinstance(spec, dict):
        return {
            "provider": spec.get("provider") or base_provider,
            "tier": spec.get("tier") or base_tier,
            "model": spec.get("model"),
            "effort": spec.get("effort"),
        }
    if isinstance(spec, str):
        parts = [p.strip() for p in spec.split(":")]
        if len(parts) == 1:
            return {"provider": parts[0], "tier": base_tier, "model": None, "effort": None}
        if len(parts) == 2:
            return {"provider": parts[0], "tier": parts[1] or base_tier, "model": None, "effort": None}
        if len(parts) == 3:
            return {
                "provider": parts[0],
                "tier": None,
                "model": parts[1] or None,
                "effort": parts[2] or None,
            }
    raise ConfigError(f"Invalid role override spec: {spec!r}")


def _build_resolved_role(
    config: AgentSwarmConfig,
    role_id: str,
    role_cfg: dict[str, Any],
    cand: dict[str, Any],
) -> ResolvedRole:
    provider_id = cand.get("provider")
    if not provider_id or provider_id not in config.providers:
        raise ConfigError(f"Unknown provider {provider_id!r} for role {role_id!r}")

    prov = config.providers[provider_id]
    tiers = prov.get("tiers") or {}

    tier = cand.get("tier")
    if not tier and not cand.get("model") and tiers:
        tier = next(iter(tiers.keys()))

    tier_cfg: dict[str, Any] = {}
    if tier:
        if tier not in tiers:
            raise ConfigError(
                f"Unknown tier {tier!r} for provider {provider_id!r} (available: {list(tiers.keys())})"
            )
        tier_cfg = tiers[tier] or {}

    model = cand.get("model") if cand.get("model") is not None else tier_cfg.get("model")
    effort = cand.get("effort") if cand.get("effort") is not None else tier_cfg.get("effort")
    # Orca refuses --effort without --model. Keep effort None if model is None.
    if not model:
        effort = None

    return ResolvedRole(
        role_id=role_id,
        title=role_cfg.get("title", role_id),
        permissions=role_cfg.get("permissions", "read_only"),
        prompt_path=role_cfg.get("prompt", f"prompts/{role_id}.md"),
        provider_id=provider_id,
        vendor=prov.get("vendor", provider_id),
        launch_mode=prov.get("launch_mode", "orca"),
        orca_agent=prov.get("orca_agent"),
        cli_binary=prov.get("cli_binary"),
        tier=tier,
        model=model,
        effort=effort,
        max_concurrent=int(prov.get("max_concurrent", 1)),
    )


def resolve_role(
    config: AgentSwarmConfig,
    role_id: str,
    *,
    workflow_id: str | None = None,
    card_overrides: dict[str, Any] | None = None,
    implementer_provider: str | None = None,
    excluded_providers: set[str] | list[str] | None = None,
) -> ResolvedRole:
    """Resolve role -> provider/model/effort using precedence: card > workflow > role default.

    Enforces `cross_vendor_with` fail-closed: when resolving a role with
    `cross_vendor_with: implementer` and `implementer_provider` is known, any provider
    matching `implementer_provider` (or its vendor) is strictly excluded.
    """
    if role_id not in config.roles:
        raise ConfigError(f"Unknown role: {role_id!r}")

    role_cfg = config.roles[role_id]
    excluded = set(excluded_providers or ())

    # Base candidate list from roles.yaml
    base_candidates: list[dict[str, Any]] = []
    if role_cfg.get("primary"):
        base_candidates.append(_normalize_candidate(role_cfg["primary"]))
    for fb in role_cfg.get("fallback") or []:
        base_candidates.append(_normalize_candidate(fb))
    for c in role_cfg.get("candidates") or []:
        base_candidates.append(_normalize_candidate(c))

    default_provider = base_candidates[0]["provider"] if base_candidates else None
    default_tier = base_candidates[0]["tier"] if base_candidates else None

    ordered_candidates: list[dict[str, Any]] = []
    # Layer 1 (highest): Card override
    if card_overrides and role_id in card_overrides and card_overrides[role_id] is not None:
        ordered_candidates.append(
            _normalize_candidate(
                card_overrides[role_id],
                base_provider=default_provider,
                base_tier=default_tier,
            )
        )
    # Layer 2: Workflow override
    if workflow_id:
        if workflow_id not in config.workflows:
            raise ConfigError(f"Unknown workflow: {workflow_id!r}")
        wf_overrides = config.workflows[workflow_id].get("role_overrides") or {}
        if role_id in wf_overrides and wf_overrides[role_id] is not None:
            ordered_candidates.append(
                _normalize_candidate(
                    wf_overrides[role_id],
                    base_provider=default_provider,
                    base_tier=default_tier,
                )
            )
    # Layer 3: Role defaults + fallbacks
    ordered_candidates.extend(base_candidates)

    forbidden_vendors: set[str] = set()
    cross_target = role_cfg.get("cross_vendor_with")
    if cross_target == "implementer" and implementer_provider:
        excluded.add(implementer_provider)
        impl_prov_cfg = config.providers.get(implementer_provider)
        if impl_prov_cfg and impl_prov_cfg.get("vendor"):
            forbidden_vendors.add(impl_prov_cfg["vendor"])

    for cand in ordered_candidates:
        prov_id = cand.get("provider")
        if not prov_id or prov_id in excluded:
            continue
        prov_cfg = config.providers.get(prov_id)
        if not prov_cfg:
            continue
        vendor = prov_cfg.get("vendor", prov_id)
        if vendor in forbidden_vendors:
            continue
        return _build_resolved_role(config, role_id, role_cfg, cand)

    # None of the role's providers is set up here: use any provider that is.
    named = {c.get("provider") for c in ordered_candidates}
    if not any(p in config.providers for p in named):
        for prov_id, prov_cfg in config.providers.items():
            if prov_id in excluded or prov_cfg.get("vendor", prov_id) in forbidden_vendors:
                continue
            return _build_resolved_role(config, role_id, role_cfg, {"provider": prov_id})

    if cross_target and implementer_provider:
        raise ConfigError(
            f"No cross-vendor provider available for role {role_id!r} "
            f"excluding implementer {implementer_provider!r} (excluded={sorted(excluded)})"
        )
    if not config.providers:
        raise ConfigError(f"No agent is set up yet, so role {role_id!r} cannot run. Add one in Team & Models.")
    raise ConfigError(
        f"No available provider for role {role_id!r} (excluded={sorted(excluded)})"
    )
