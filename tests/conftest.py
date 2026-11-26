from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml


def write_sample_config(cfg_dir: Path) -> Path:
    """Write deterministic test YAML configs isolated from live user edits."""
    cfg_dir.mkdir(parents=True, exist_ok=True)

    providers: dict[str, Any] = {
        "providers": {
            "claude": {
                "display_name": "Claude",
                "vendor": "anthropic",
                "launch_mode": "orca",
                "orca_agent": "claude",
                "max_concurrent": 2,
                "tiers": {
                    "strong": {"model": None, "effort": None},
                    "balanced": {"model": None, "effort": None},
                    "fast": {"model": None, "effort": None},
                },
            },
            "codex": {
                "display_name": "Codex",
                "vendor": "openai",
                "launch_mode": "orca",
                "orca_agent": "codex",
                "max_concurrent": 3,
                "tiers": {
                    "strong": {"model": None, "effort": None},
                    "balanced": {"model": None, "effort": None},
                    "fast": {"model": None, "effort": None},
                },
            },
            "antigravity": {
                "display_name": "Antigravity",
                "vendor": "google",
                "launch_mode": "orca",
                "orca_agent": "antigravity",
                "max_concurrent": 2,
                "tiers": {
                    "long_context": {"model": None, "effort": None},
                    "balanced": {"model": None, "effort": None},
                    "fast": {"model": None, "effort": None},
                },
            },
        }
    }

    roles: dict[str, Any] = {
        "roles": {
            "researcher": {
                "title": "SDK & Codebase Researcher",
                "permissions": "read_only",
                "prompt": "prompts/researcher.md",
                "primary": {"provider": "antigravity", "tier": "long_context"},
                "fallback": [
                    {"provider": "codex", "tier": "balanced"},
                    {"provider": "claude", "tier": "balanced"},
                ],
                "purpose": "Compress large SDK docs.",
            },
            "planner": {
                "title": "Lead Architect / Planner",
                "permissions": "read_only",
                "prompt": "prompts/planner.md",
                "primary": {"provider": "claude", "tier": "strong"},
                "fallback": [{"provider": "codex", "tier": "strong"}],
                "purpose": "Author spec.md and plan.md.",
            },
            "implementer": {
                "title": "Game Feature / Bugfix Worker",
                "permissions": "workspace_write",
                "prompt": "prompts/implementer.md",
                "primary": {"provider": "codex", "tier": "balanced"},
                "fallback": [{"provider": "claude", "tier": "balanced"}],
                "purpose": "Implement bounded task in isolated worktree.",
            },
            "ci_fixer": {
                "title": "CI & Build Self-Healer",
                "permissions": "workspace_write",
                "prompt": "prompts/ci_fixer.md",
                "primary": {"provider": "codex", "tier": "balanced"},
                "fallback": [{"provider": "claude", "tier": "balanced"}],
                "purpose": "Fix CI build errors.",
            },
            "reviewer": {
                "title": "Cross-Vendor Code & Spec Verifier",
                "permissions": "read_only",
                "prompt": "prompts/reviewer.md",
                "cross_vendor_with": "implementer",
                "candidates": [
                    {"provider": "claude", "tier": "strong"},
                    {"provider": "codex", "tier": "strong"},
                ],
                "purpose": "Independent cross-vendor verification.",
            },
            "solo_director": {
                "title": "Solo Game Producer / Architect",
                "permissions": "read_only",
                "prompt": "prompts/solo_director.md",
                "primary": {"provider": "claude", "tier": "strong"},
                "fallback": [{"provider": "codex", "tier": "strong"}],
                "purpose": "Decompose solo game epics.",
            },
        }
    }

    workflows: dict[str, Any] = {
        "workflows": {
            "bugfix-fast": {
                "description": "Fast bugfix",
                "stages": ["implementer", "ci_running", "reviewer"],
                "skip_planning": True,
                "auto_proceed_plan": True,
                "max_implement_iterations": 4,
                "max_ci_fix_attempts": 4,
                "max_review_rounds": 2,
                "wall_clock_timeout_minutes": 25,
                "max_run_minutes": 240,
                "role_overrides": {"implementer": {"tier": "fast"}},
            },
            "feature-mechanic": {
                "description": "Standard feature",
                "stages": ["planner", "implementer", "ci_running", "reviewer"],
                "skip_planning": False,
                "auto_proceed_plan": True,
                "max_implement_iterations": 5,
                "max_ci_fix_attempts": 4,
                "max_review_rounds": 2,
                "wall_clock_timeout_minutes": 25,
            },
            "sdk-upgrade": {
                "description": "SDK upgrade",
                "stages": ["researcher", "planner", "implementer", "ci_running", "reviewer"],
                "skip_planning": False,
                "auto_proceed_plan": True,
                "strict_orphan_meta": True,
                "max_implement_iterations": 5,
                "max_ci_fix_attempts": 5,
                "max_review_rounds": 2,
                "wall_clock_timeout_minutes": 30,
            },
            "solo-game-epic": {
                "description": "Solo game epic",
                "stages": ["solo_director", "implementer", "ci_running", "reviewer"],
                "skip_planning": False,
                "auto_proceed_plan": True,
                "slice_mode": True,
                "max_implement_iterations": 6,
                "max_ci_fix_attempts": 4,
                "max_review_rounds": 2,
                "wall_clock_timeout_minutes": 30,
            },
        }
    }

    projects: dict[str, Any] = {
        "projects": {
            "demo-game": {
                "name": "DemoGame_Unity",
                "local_path": "D:/Projects/DemoGame/DemoGame_Unity",
                # Tests must never run git in the real project folder.
                "auto_pull": False,
                "orca_repo_id": "00000000-0000-4000-8000-000000000001",
                "vcs": "gitlab",
                "gitlab_host": "git.example.com",
                "gitlab_project_id": 663,
                "gitlab_path": "team/demo_game_unity",
                "default_base_branch": "develop",
                "protected_branches": [
                    "master",
                    "main",
                    "develop",
                    "release/*",
                    "build_android_test",
                    "build_android_live",
                    "build_ios",
                ],
                "branch_prefix": "agent/",
                "ci_mode": "branch_only",
                "ci_test_branch": "build_android_test",
                "unity_root": "DemoGame",
                "unity_version": "6000.2.7f2",
                "context_files": ["AGENTS.md", "CONTEXT.md"],
                "sensitive_paths": [
                    "studio.keystore",
                    "studio_keystore_info.txt",
                    "*.keystore",
                    "*.jks",
                    "*.p12",
                    ".env",
                    ".env.*",
                ],
                "protected_paths": [
                    "DemoGame/Assets/Plugins/",
                    "DemoGame/Assets/Libs/",
                    "DemoGame/Assets/Adjust/",
                    "DemoGame/Assets/Studio/",
                ],
                "high_risk_patterns": [
                    "*.unity",
                    "*.prefab",
                    "DemoGame/ProjectSettings/*",
                    "DemoGame/Packages/manifest.json",
                    "*AndroidManifest.xml",
                    "*mainTemplate.gradle",
                ],
            }
        }
    }

    (cfg_dir / "providers.yaml").write_text(yaml.safe_dump(providers, sort_keys=False), encoding="utf-8")
    (cfg_dir / "roles.yaml").write_text(yaml.safe_dump(roles, sort_keys=False), encoding="utf-8")
    (cfg_dir / "workflows.yaml").write_text(yaml.safe_dump(workflows, sort_keys=False), encoding="utf-8")
    (cfg_dir / "projects.yaml").write_text(yaml.safe_dump(projects, sort_keys=False), encoding="utf-8")
    return cfg_dir


@pytest.fixture()
def sample_config_dir(tmp_path: Path) -> Path:
    return write_sample_config(tmp_path / "config")
