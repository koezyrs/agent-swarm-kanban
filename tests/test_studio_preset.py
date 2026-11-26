"""Studio preset (studio.yaml) and the built-in roles/workflows defaults."""

from engine import config_loader
from engine.config_loader import load_config, load_studio
from engine.server import inspect_project_repo


def test_studio_preset_is_optional(sample_config_dir):
    assert load_studio(sample_config_dir) == {}
    assert load_config(sample_config_dir).studio == {}


def test_studio_preset_is_loaded(sample_config_dir):
    (sample_config_dir / "studio.yaml").write_text(
        "studio:\n  default_gitlab_host: git.example.com\n  branch_only_ci_markers: [my-ci-kit]\n",
        encoding="utf-8",
    )
    assert load_config(sample_config_dir).studio["default_gitlab_host"] == "git.example.com"


def test_branch_only_marker_sets_ci_mode(tmp_path):
    (tmp_path / ".gitlab-ci.yml").write_text(
        "include: my-ci-kit\nrules:\n  - if: $CI_PIPELINE_SOURCE == 'merge_request_event'\n",
        encoding="utf-8",
    )
    assert inspect_project_repo(str(tmp_path))["recommended_ci_mode"] == "mr_pipeline"
    assert inspect_project_repo(str(tmp_path), ["my-ci-kit"])["recommended_ci_mode"] == "branch_only"


def test_missing_roles_and_workflows_are_seeded(sample_config_dir, monkeypatch, tmp_path):
    defaults = tmp_path / "defaults"
    defaults.mkdir()
    for name in ("roles.yaml", "workflows.yaml"):
        (defaults / name).write_text((sample_config_dir / name).read_text(encoding="utf-8"), encoding="utf-8")
        (sample_config_dir / name).unlink()
    monkeypatch.setattr(config_loader, "DEFAULTS_DIR", defaults)
    cfg = load_config(sample_config_dir)
    assert cfg.roles and cfg.workflows
    assert (sample_config_dir / "roles.yaml").exists()


def test_shipped_defaults_exist():
    assert (config_loader.DEFAULTS_DIR / "roles.yaml").exists()
    assert (config_loader.DEFAULTS_DIR / "workflows.yaml").exists()
