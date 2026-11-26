from __future__ import annotations

from pathlib import Path

import pytest

from engine import ROOT_DIR
from engine.config_loader import ConfigError, load_config, resolve_role


def test_builtin_defaults_are_valid(tmp_path: Path):
    """A fresh install gets config/defaults/: every role has a prompt, every stage a role."""
    cfg = load_config(tmp_path / "config")
    assert cfg.providers == {} and cfg.roles and cfg.workflows
    for role_id, role in cfg.roles.items():
        assert (ROOT_DIR / role.get("prompt", f"prompts/{role_id}.md")).exists(), role_id
    for wf_id, wf in cfg.workflows.items():
        for stage in wf.get("stages") or []:
            assert stage in cfg.roles or stage == "ci_running", (wf_id, stage)


def test_three_layer_override_precedence(sample_config_dir: Path):
    cfg = load_config(sample_config_dir)

    # Role default
    base_impl = resolve_role(cfg, "implementer")
    assert base_impl.provider_id == "codex"
    assert base_impl.tier == "balanced"

    # Workflow override (bugfix-fast sets implementer tier: fast)
    wf_impl = resolve_role(cfg, "implementer", workflow_id="bugfix-fast")
    assert wf_impl.provider_id == "codex"
    assert wf_impl.tier == "fast"

    # Card override beats workflow override
    card_impl = resolve_role(
        cfg,
        "implementer",
        workflow_id="bugfix-fast",
        card_overrides={"implementer": "claude:strong"},
    )
    assert card_impl.provider_id == "claude"
    assert card_impl.tier == "strong"


def test_explicit_model_and_effort_shorthand(sample_config_dir: Path):
    cfg = load_config(sample_config_dir)
    res = resolve_role(
        cfg,
        "planner",
        card_overrides={"planner": "claude:claude-opus-5-5:high"},
    )
    assert res.provider_id == "claude"
    assert res.model == "claude-opus-5-5"
    assert res.effort == "high"

    # If model is None, effort is normalized to None (Orca refuses --effort without --model)
    cfg.providers["claude"]["tiers"]["strong"]["model"] = None
    cfg.providers["claude"]["tiers"]["strong"]["effort"] = "high"
    res_no_model = resolve_role(cfg, "planner")
    assert res_no_model.model is None
    assert res_no_model.effort is None


def test_cross_vendor_auto_flip_and_fail_closed(sample_config_dir: Path):
    cfg = load_config(sample_config_dir)

    rev_for_codex = resolve_role(
        cfg, "reviewer", workflow_id="feature-mechanic", implementer_provider="codex"
    )
    assert rev_for_codex.provider_id == "claude"
    assert rev_for_codex.vendor == "anthropic"

    rev_for_claude = resolve_role(
        cfg, "reviewer", workflow_id="feature-mechanic", implementer_provider="claude"
    )
    assert rev_for_claude.provider_id == "codex"
    assert rev_for_claude.vendor == "openai"

    # Card override trying to use the same vendor must still be rejected in favor of other vendor
    rev_forced_same = resolve_role(
        cfg,
        "reviewer",
        card_overrides={"reviewer": "codex:strong"},
        implementer_provider="codex",
    )
    assert rev_forced_same.provider_id == "claude"

    # Fail closed if no distinct vendor remains
    with pytest.raises(ConfigError):
        resolve_role(
            cfg,
            "reviewer",
            implementer_provider="codex",
            excluded_providers={"claude"},
        )


def test_fallback_when_primary_excluded(sample_config_dir: Path):
    cfg = load_config(sample_config_dir)
    r1 = resolve_role(cfg, "researcher")
    assert r1.provider_id == "antigravity"

    r2 = resolve_role(cfg, "researcher", excluded_providers={"antigravity"})
    assert r2.provider_id == "codex"

    r3 = resolve_role(
        cfg, "researcher", excluded_providers={"antigravity", "codex"}
    )
    assert r3.provider_id == "claude"
