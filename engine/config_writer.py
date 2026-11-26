"""Atomic YAML configuration and prompt writer with validation and path traversal protection."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import yaml

from engine import paths
from engine.config_loader import AgentSwarmConfig, ConfigError, load_config

CORE_ROLES = {"planner", "implementer", "ci_fixer", "reviewer"}
_WRITE_LOCK = threading.Lock()
_KNOWN_AGENT_VENDORS = {
    "claude": "anthropic",
    "codex": "openai",
    "antigravity": "google",
    "gemini": "google",
    "copilot": "github",
}


def infer_vendor(agent_id: str) -> str:
    """Infer default vendor identifier from an Orca agent CLI ID."""
    key = agent_id.strip().lower()
    return _KNOWN_AGENT_VENDORS.get(key, key or "custom")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _read_yaml_root(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"Expected YAML mapping in {path}")
    return data


def _write_yaml_and_validate(
    config_dir: Path, filename: str, data: dict[str, Any]
) -> AgentSwarmConfig:
    target = config_dir / filename
    previous = target.read_text(encoding="utf-8") if target.exists() else None
    rendered = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    _atomic_write_text(target, rendered)
    try:
        return load_config(config_dir)
    except Exception:
        if previous is not None:
            _atomic_write_text(target, previous)
        raise


def upsert_role(config_dir: Path | str, role_id: str, role_data: dict[str, Any]) -> AgentSwarmConfig:
    cfg_dir = Path(config_dir)
    clean_id = role_id.strip()
    if not clean_id or not all(ch.isalnum() or ch in ("_", "-") for ch in clean_id):
        raise ConfigError(f"Invalid role id: {role_id!r}")
    perms = role_data.get("permissions", "read_only")
    if perms not in ("read_only", "workspace_write"):
        raise ConfigError(f"Invalid permissions {perms!r}; must be 'read_only' or 'workspace_write'")

    with _WRITE_LOCK:
        cfg = load_config(cfg_dir)
        roles_doc = _read_yaml_root(cfg_dir / "roles.yaml")
        roles_map = dict(roles_doc.get("roles") or {})

        existing = dict(roles_map.get(clean_id) or {})
        merged = {
            "title": str(role_data.get("title") or existing.get("title") or clean_id),
            "permissions": perms,
            "prompt": str(role_data.get("prompt") or existing.get("prompt") or f"prompts/{clean_id}.md"),
            "purpose": str(role_data.get("purpose") or existing.get("purpose") or ""),
        }
        if role_data.get("cross_vendor_with") or (
            "cross_vendor_with" not in role_data and existing.get("cross_vendor_with")
        ):
            merged["cross_vendor_with"] = role_data.get(
                "cross_vendor_with", existing.get("cross_vendor_with")
            )
        if "candidates" in role_data:
            if role_data["candidates"]:
                merged["candidates"] = role_data["candidates"]
        elif existing.get("candidates"):
            merged["candidates"] = existing["candidates"]

        if "primary" in role_data:
            if role_data["primary"]:
                merged["primary"] = role_data["primary"]
        elif existing.get("primary"):
            merged["primary"] = existing["primary"]

        if "fallback" in role_data:
            if role_data["fallback"]:
                merged["fallback"] = role_data["fallback"]
        elif existing.get("fallback"):
            merged["fallback"] = existing["fallback"]

        # Validate the provider references the caller sent. Inherited ones may name
        # providers this person does not have; resolve_role skips those.
        sent = [role_data.get("primary")] if role_data.get("primary") else []
        for lst_key in ("fallback", "candidates"):
            sent.extend(role_data.get(lst_key) or [])
        for item in sent:
            if isinstance(item, dict) and item.get("provider") not in cfg.providers:
                raise ConfigError(f"Unknown provider {item.get('provider')!r}")

        roles_map[clean_id] = merged
        roles_doc["roles"] = roles_map
        updated = _write_yaml_and_validate(cfg_dir, "roles.yaml", roles_doc)

        # Ensure prompt template file exists when creating a custom role
        prompt_rel = merged["prompt"]
        prompt_path = (cfg_dir.parent / prompt_rel).resolve()
        prompts_root = (cfg_dir.parent / "prompts").resolve()
        if prompts_root in prompt_path.parents and not prompt_path.exists():
            _atomic_write_text(
                prompt_path,
                f"# Role: {merged['title']} ({perms.upper()})\n\n"
                f"Write a single valid JSON object to `{{{{result_json_path}}}}`.\n",
            )
        return updated


def delete_role(config_dir: Path | str, role_id: str) -> AgentSwarmConfig:
    cfg_dir = Path(config_dir)
    if role_id in CORE_ROLES:
        raise ConfigError(f"Cannot delete core role: {role_id!r}")
    with _WRITE_LOCK:
        roles_doc = _read_yaml_root(cfg_dir / "roles.yaml")
        roles_map = dict(roles_doc.get("roles") or {})
        if role_id not in roles_map:
            raise KeyError(f"Role not found: {role_id!r}")
        del roles_map[role_id]
        roles_doc["roles"] = roles_map
        return _write_yaml_and_validate(cfg_dir, "roles.yaml", roles_doc)


def _resolve_safe_prompt_path(root_dir: Path, config_dir: Path, role_id: str) -> Path:
    cfg = load_config(config_dir)
    if role_id not in cfg.roles:
        raise KeyError(f"Role not found: {role_id!r}")
    rel = str(cfg.roles[role_id].get("prompt") or f"prompts/{role_id}.md")
    prompts_root = (root_dir / "prompts").resolve()
    candidate = (root_dir / rel).resolve()
    if prompts_root not in candidate.parents:
        raise ConfigError(f"Refused prompt path outside prompts/: {rel!r}")
    return candidate


def read_role_prompt(root_dir: Path | str, config_dir: Path | str, role_id: str) -> dict[str, str]:
    own = _resolve_safe_prompt_path(Path(root_dir), Path(config_dir), role_id)
    p = paths.prompt_file(root_dir, own.relative_to(Path(root_dir).resolve()))
    content = p.read_text(encoding="utf-8") if p.exists() else ""
    return {"role_id": role_id, "path": str(p), "content": content}


def write_role_prompt(
    root_dir: Path | str, config_dir: Path | str, role_id: str, content: str
) -> dict[str, str]:
    with _WRITE_LOCK:
        p = _resolve_safe_prompt_path(Path(root_dir), Path(config_dir), role_id)
        _atomic_write_text(p, content)
        return {"role_id": role_id, "path": str(p), "content": content}


def update_provider(
    config_dir: Path | str, provider_id: str, updates: dict[str, Any]
) -> AgentSwarmConfig:
    cfg_dir = Path(config_dir)
    with _WRITE_LOCK:
        prov_doc = _read_yaml_root(cfg_dir / "providers.yaml")
        provs = dict(prov_doc.get("providers") or {})
        if provider_id not in provs:
            raise KeyError(f"Provider not found: {provider_id!r}")
        entry = dict(provs[provider_id])

        if "max_concurrent" in updates and updates["max_concurrent"] is not None:
            mc = int(updates["max_concurrent"])
            if mc < 1 or mc > 16:
                raise ConfigError("max_concurrent must be between 1 and 16")
            entry["max_concurrent"] = mc

        if "display_name" in updates and updates["display_name"]:
            entry["display_name"] = str(updates["display_name"]).strip()

        if "vendor" in updates and str(updates["vendor"] or "").strip():
            entry["vendor"] = str(updates["vendor"]).strip()

        if "tiers" in updates and isinstance(updates["tiers"], dict):
            existing_tiers = dict(entry.get("tiers") or {})
            for tier_name, tier_val in updates["tiers"].items():
                if not isinstance(tier_val, dict):
                    raise ConfigError(f"Tier {tier_name!r} must be a mapping")
                model = tier_val.get("model")
                effort = tier_val.get("effort")
                model_clean = str(model).strip() if model else None
                effort_clean = str(effort).strip() if (model_clean and effort) else None
                existing_tiers[tier_name] = {"model": model_clean, "effort": effort_clean}
            entry["tiers"] = existing_tiers

        provs[provider_id] = entry
        prov_doc["providers"] = provs
        return _write_yaml_and_validate(cfg_dir, "providers.yaml", prov_doc)


def add_provider(
    config_dir: Path | str, provider_id: str, data: dict[str, Any]
) -> AgentSwarmConfig:
    cfg_dir = Path(config_dir)
    clean_id = provider_id.strip()
    if not clean_id or not all(ch.isalnum() or ch in ("_", "-") for ch in clean_id):
        raise ConfigError(f"Invalid provider id: {provider_id!r}")

    with _WRITE_LOCK:
        prov_doc = _read_yaml_root(cfg_dir / "providers.yaml")
        provs = dict(prov_doc.get("providers") or {})
        if clean_id in provs:
            raise ConfigError(f"Provider already exists: {clean_id!r}")

        launch_mode = str(data.get("launch_mode") or "orca").strip()
        orca_agent = str(data.get("orca_agent") or clean_id).strip() if launch_mode == "orca" else None
        mc_raw = data.get("max_concurrent")
        mc = int(mc_raw) if mc_raw is not None else 2
        if mc < 1 or mc > 16:
            raise ConfigError("max_concurrent must be between 1 and 16")

        # Tier names used by the built-in roles; no model means the agent's default.
        default_tiers = {
            "strong": {"model": None, "effort": None},
            "balanced": {"model": None, "effort": None},
            "fast": {"model": None, "effort": None},
            "long_context": {"model": None, "effort": None},
        }
        tiers_raw = data.get("tiers")
        tiers = tiers_raw if isinstance(tiers_raw, dict) and tiers_raw else default_tiers

        entry: dict[str, Any] = {
            "display_name": str(data.get("display_name") or clean_id).strip(),
            "vendor": str(data.get("vendor") or infer_vendor(orca_agent or clean_id)).strip(),
            "launch_mode": launch_mode,
            "max_concurrent": mc,
            "tiers": tiers,
        }
        if orca_agent:
            entry["orca_agent"] = orca_agent
        elif data.get("cli_binary"):
            entry["cli_binary"] = str(data["cli_binary"]).strip()

        provs[clean_id] = entry
        prov_doc["providers"] = provs
        return _write_yaml_and_validate(cfg_dir, "providers.yaml", prov_doc)


def delete_provider(config_dir: Path | str, provider_id: str) -> AgentSwarmConfig:
    cfg_dir = Path(config_dir)
    with _WRITE_LOCK:
        prov_doc = _read_yaml_root(cfg_dir / "providers.yaml")
        provs = dict(prov_doc.get("providers") or {})
        if provider_id not in provs:
            raise KeyError(f"Provider not found: {provider_id!r}")
        if len(provs) <= 1:
            raise ConfigError("Cannot delete the last remaining provider")

        roles_doc = _read_yaml_root(cfg_dir / "roles.yaml")
        roles_map = roles_doc.get("roles") or {}
        using_roles: list[str] = []
        for rid, rcfg in roles_map.items():
            if not isinstance(rcfg, dict):
                continue
            refs: list[dict[str, Any]] = []
            if isinstance(rcfg.get("primary"), dict):
                refs.append(rcfg["primary"])
            for lst_key in ("fallback", "candidates"):
                for item in rcfg.get(lst_key) or []:
                    if isinstance(item, dict):
                        refs.append(item)
            if any(ref.get("provider") == provider_id for ref in refs):
                using_roles.append(rid)

        if using_roles:
            raise ConfigError(
                f"Provider {provider_id!r} is still used by roles: {', '.join(using_roles)}"
            )

        del provs[provider_id]
        prov_doc["providers"] = provs
        return _write_yaml_and_validate(cfg_dir, "providers.yaml", prov_doc)


def upsert_project(
    config_dir: Path | str, slug: str, project_data: dict[str, Any]
) -> AgentSwarmConfig:
    cfg_dir = Path(config_dir)
    clean_slug = slug.strip()
    if not clean_slug or not all(ch.isalnum() or ch in ("_", "-") for ch in clean_slug):
        raise ConfigError(f"Invalid project slug: {slug!r}")
    if not project_data.get("local_path"):
        raise ConfigError("local_path is required")
    if not project_data.get("default_base_branch"):
        raise ConfigError("default_base_branch is required")

    with _WRITE_LOCK:
        proj_doc = _read_yaml_root(cfg_dir / "projects.yaml")
        projs = dict(proj_doc.get("projects") or {})
        existing = dict(projs.get(clean_slug) or {})
        merged = {
            **existing,
            **{k: v for k, v in project_data.items() if v is not None},
        }
        projs[clean_slug] = merged
        proj_doc["projects"] = projs
        return _write_yaml_and_validate(cfg_dir, "projects.yaml", proj_doc)


def remove_project_key(config_dir: Path | str, slug: str, key: str) -> AgentSwarmConfig:
    """Drop one field from a project (upsert_project only adds or changes fields)."""
    cfg_dir = Path(config_dir)
    with _WRITE_LOCK:
        proj_doc = _read_yaml_root(cfg_dir / "projects.yaml")
        projs = dict(proj_doc.get("projects") or {})
        if slug not in projs:
            raise KeyError(f"Project not found: {slug!r}")
        entry = dict(projs[slug] or {})
        entry.pop(key, None)
        projs[slug] = entry
        proj_doc["projects"] = projs
        return _write_yaml_and_validate(cfg_dir, "projects.yaml", proj_doc)


def delete_project(config_dir: Path | str, slug: str) -> AgentSwarmConfig:
    cfg_dir = Path(config_dir)
    with _WRITE_LOCK:
        proj_doc = _read_yaml_root(cfg_dir / "projects.yaml")
        projs = dict(proj_doc.get("projects") or {})
        if slug not in projs:
            raise KeyError(f"Project not found: {slug!r}")
        del projs[slug]
        proj_doc["projects"] = projs
        return _write_yaml_and_validate(cfg_dir, "projects.yaml", proj_doc)
