"""A fresh install: empty config, lenient role resolution, and the setup checks."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
import yaml

from engine import setup_check
from engine.config_loader import ConfigError, load_config, resolve_role
from engine.config_writer import add_provider, upsert_role
from engine.server import create_app_server
from tests.conftest import write_sample_config
from tests.test_server_api import MockGitLab, MockOrca, _req


def _fresh_config(tmp_path: Path) -> Path:
    """Only the built-in roles/workflows, as a new install has after seeding."""
    full = write_sample_config(tmp_path / "sample")
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    for name in ("roles.yaml", "workflows.yaml"):
        (cfg_dir / name).write_text((full / name).read_text(encoding="utf-8"), encoding="utf-8")
    return cfg_dir


class StubOrca:
    def check_status(self):
        return {"runtime": {"reachable": True, "appVersion": "1.5.0"}}

    def list_installed_agents(self):
        return [{"id": "claude"}, {"id": "codex"}]


def test_empty_config_loads(tmp_path):
    cfg = load_config(_fresh_config(tmp_path))
    assert cfg.providers == {} and cfg.projects == {}
    with pytest.raises(ConfigError, match="No agent is set up yet"):
        resolve_role(cfg, "planner")


def test_single_provider_runs_every_role_but_review_fails_closed(tmp_path):
    cfg_dir = _fresh_config(tmp_path)
    roles = yaml.safe_load((cfg_dir / "roles.yaml").read_text(encoding="utf-8"))["roles"]
    cfg = add_provider(cfg_dir, "solo", {"orca_agent": "claude"})
    for role_id in roles:
        if roles[role_id].get("cross_vendor_with"):
            continue
        assert resolve_role(cfg, role_id).provider_id == "solo"
    reviewer = next(r for r, v in roles.items() if v.get("cross_vendor_with"))
    with pytest.raises(ConfigError):
        resolve_role(cfg, reviewer, implementer_provider="solo")


def test_missing_provider_in_role_is_skipped(sample_config_dir):
    cfg = load_config(sample_config_dir)
    role = next(iter(cfg.roles))
    real = cfg.roles[role].get("primary") or (cfg.roles[role].get("candidates") or [{}])[0]
    cfg.roles[role]["primary"] = {"provider": "not-installed", "tier": "strong"}
    cfg.roles[role].setdefault("fallback", []).insert(0, real)
    assert resolve_role(cfg, role).provider_id == real["provider"]


def test_role_with_inherited_unknown_fallback_can_be_edited(tmp_path):
    cfg_dir = _fresh_config(tmp_path)
    add_provider(cfg_dir, "claude", {"orca_agent": "claude"})
    roles = yaml.safe_load((cfg_dir / "roles.yaml").read_text(encoding="utf-8"))["roles"]
    roles["planner"] = {**roles.get("planner", {}), "fallback": [{"provider": "codex", "tier": "strong"}]}
    (cfg_dir / "roles.yaml").write_text(yaml.safe_dump({"roles": roles}), encoding="utf-8")
    upsert_role(cfg_dir, "planner", {"title": "Planner (edited)"})
    with pytest.raises(ConfigError):
        upsert_role(cfg_dir, "planner", {"primary": {"provider": "codex", "tier": "strong"}})


def test_new_provider_has_builtin_tiers(tmp_path):
    cfg = add_provider(_fresh_config(tmp_path), "gemini", {})
    assert {"strong", "balanced", "fast", "long_context"} <= set(cfg.providers["gemini"]["tiers"])
    assert cfg.providers["gemini"]["vendor"] == "google"


def test_setup_status(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_check, "_run", lambda cmd, timeout=10.0: (True, "v1"))
    monkeypatch.setattr(setup_check, "_glab_hosts", lambda: ["git.example.com"])
    cfg_dir = _fresh_config(tmp_path)
    status = setup_check.setup_status(load_config(cfg_dir), StubOrca(), refresh=True)
    assert status["tools_ok"] and not status["complete"]
    claude = next(a for a in status["agents"] if a["id"] == "claude")
    assert claude["installed"] and claude["provider_id"] is None
    assert not next(a for a in status["agents"] if a["id"] == "copilot")["installed"]

    add_provider(cfg_dir, "claude", {"orca_agent": "claude"})
    status = setup_check.setup_status(load_config(cfg_dir), StubOrca())
    assert next(a for a in status["agents"] if a["id"] == "claude")["provider_id"] == "claude"
    assert status["provider_count"] == 1 and not status["cross_vendor_ready"]


def test_server_starts_with_empty_config(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_check, "_run", lambda cmd, timeout=10.0: (False, ""))
    monkeypatch.setattr(setup_check, "_glab_hosts", lambda: [])
    httpd, ctx, stop_event = create_app_server(
        host="127.0.0.1",
        port=0,
        db_path=tmp_path / "data" / "agent_hq.db",
        config_dir=_fresh_config(tmp_path),
        web_dist=tmp_path / "dist",
        gitlab=MockGitLab(),
        orca=MockOrca(root_dir=tmp_path),
        enable_poller=False,
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    try:
        rc, board = _req(base, "GET", "/api/board")
        assert rc == 200 and board["providers"] == {} and board["projects"] == {}
        rc, setup = _req(base, "GET", "/api/setup?refresh=1")
        assert rc == 200 and setup["complete"] is False
        rc, _ = _req(base, "POST", "/api/tick", {})
        assert rc in (200, 202)
    finally:
        stop_event.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_setup_seen_setting(tmp_path):
    httpd, ctx, stop_event = create_app_server(
        host="127.0.0.1",
        port=0,
        db_path=tmp_path / "data" / "agent_hq.db",
        config_dir=_fresh_config(tmp_path),
        web_dist=tmp_path / "dist",
        gitlab=MockGitLab(),
        orca=MockOrca(root_dir=tmp_path),
        enable_poller=False,
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    try:
        rc, health = _req(base, "GET", "/api/health")
        assert health["setup_seen"] is False
        rc, res = _req(base, "POST", "/api/settings", {"setup_seen": True})
        assert rc == 200 and res["settings"]["setup_seen"] is True
    finally:
        stop_event.set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
