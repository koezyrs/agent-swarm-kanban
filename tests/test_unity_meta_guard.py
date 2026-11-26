from __future__ import annotations

import subprocess
from pathlib import Path

from engine.unity_meta_guard import run_unity_meta_guard


def _write_meta(path: Path, guid: str) -> None:
    path.write_text(f"fileFormatVersion: 2\nguid: {guid}\n", encoding="utf-8")


def _make_valid_unity_repo(tmp_path: Path) -> Path:
    assets = tmp_path / "DemoGame" / "Assets"
    scripts = assets / "Scripts"
    scripts.mkdir(parents=True)
    _write_meta(assets / "Scripts.meta", "11111111111111111111111111111111")
    (scripts / "Player.cs").write_text("public class Player {}", encoding="utf-8")
    _write_meta(scripts / "Player.cs.meta", "22222222222222222222222222222222")
    return tmp_path


def test_valid_unity_assets_passes(tmp_path: Path):
    repo = _make_valid_unity_repo(tmp_path)
    res = run_unity_meta_guard(repo, unity_root="DemoGame", diff_only=False)
    assert res.passed
    assert res.errors == []
    assert res.stats["unique_guids"] == 2


def test_missing_meta_fails(tmp_path: Path):
    repo = _make_valid_unity_repo(tmp_path)
    new_cs = repo / "DemoGame" / "Assets" / "Scripts" / "ScoopHelper.cs"
    new_cs.write_text("public class ScoopHelper {}", encoding="utf-8")

    res_full = run_unity_meta_guard(repo, unity_root="DemoGame", diff_only=False)
    assert not res_full.passed
    assert any(e.code == "missing_meta" and "ScoopHelper.cs" in e.path for e in res_full.errors)

    res_diff = run_unity_meta_guard(
        repo,
        unity_root="DemoGame",
        changed_files=["DemoGame/Assets/Scripts/ScoopHelper.cs"],
        diff_only=True,
    )
    assert not res_diff.passed
    assert any(e.code == "missing_meta" for e in res_diff.errors)


def test_orphan_invalid_and_duplicate_guid_fail(tmp_path: Path):
    repo = _make_valid_unity_repo(tmp_path)
    scripts = repo / "DemoGame" / "Assets" / "Scripts"

    # Orphan .meta
    _write_meta(scripts / "Ghost.cs.meta", "33333333333333333333333333333333")
    # Invalid GUID
    (scripts / "BadGuid.cs").write_text("class BadGuid {}", encoding="utf-8")
    _write_meta(scripts / "BadGuid.cs.meta", "not-a-hex-guid")
    # Duplicate GUID colliding with Player.cs
    (scripts / "DupGuid.cs").write_text("class DupGuid {}", encoding="utf-8")
    _write_meta(scripts / "DupGuid.cs.meta", "22222222222222222222222222222222")

    res = run_unity_meta_guard(repo, unity_root="DemoGame", diff_only=False)
    assert not res.passed
    codes = {e.code for e in res.errors}
    assert {"orphan_meta", "invalid_guid", "duplicate_guid"} <= codes


def test_sensitive_protected_and_high_risk_paths(tmp_path: Path):
    repo = _make_valid_unity_repo(tmp_path)
    res = run_unity_meta_guard(
        repo,
        unity_root="DemoGame",
        changed_files=[
            "studio.keystore",
            "DemoGame/Assets/Plugins/SomeSdk.dll",
            "DemoGame/Assets/Scenes/Playable_Ads/PA_ScoopScene.unity",
            "DemoGame/luna.json",
        ],
        sensitive_paths=["studio.keystore", "*.keystore"],
        protected_paths=["DemoGame/Assets/Plugins/"],
        high_risk_patterns=["*.unity", "*.prefab", "DemoGame/luna.json"],
        diff_only=True,
    )
    assert not res.passed
    codes = {e.code for e in res.errors}
    assert "sensitive_path" in codes
    assert "protected_path" in codes
    assert set(res.high_risk_files) == {
        "DemoGame/Assets/Scenes/Playable_Ads/PA_ScoopScene.unity",
        "DemoGame/luna.json",
    }


def test_git_fast_path_full_and_diff_only_duplicate_guid(tmp_path: Path):
    repo = _make_valid_unity_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@local"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    # Clean repo passes via git grep fast path
    clean = run_unity_meta_guard(repo, unity_root="DemoGame", diff_only=False)
    assert clean.passed
    assert clean.stats["unique_guids"] == 2

    # Add untracked asset sharing Player.cs's GUID (2222...)
    scripts = repo / "DemoGame" / "Assets" / "Scripts"
    (scripts / "Clone.cs").write_text("public class Clone {}", encoding="utf-8")
    _write_meta(scripts / "Clone.cs.meta", "22222222222222222222222222222222")

    full_dup = run_unity_meta_guard(repo, unity_root="DemoGame", diff_only=False)
    assert not full_dup.passed
    assert any(e.code == "duplicate_guid" for e in full_dup.errors)

    diff_dup = run_unity_meta_guard(
        repo,
        unity_root="DemoGame",
        changed_files=[
            "DemoGame/Assets/Scripts/Clone.cs",
            "DemoGame/Assets/Scripts/Clone.cs.meta",
        ],
        diff_only=True,
    )
    assert not diff_dup.passed
    assert any(e.code == "duplicate_guid" for e in diff_dup.errors)


def test_diff_only_batches_guid_lookup_for_many_changed_metas(tmp_path: Path, monkeypatch):
    import engine.unity_meta_guard as guard_mod

    repo = _make_valid_unity_repo(tmp_path)
    for args in (
        ["init"],
        ["config", "user.email", "t@local"],
        ["config", "user.name", "T"],
        ["add", "."],
        ["commit", "-m", "init"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    scripts = repo / "DemoGame" / "Assets" / "Scripts"
    (scripts / "Fresh.cs").write_text("public class Fresh {}", encoding="utf-8")
    _write_meta(scripts / "Fresh.cs.meta", "abcdefabcdefabcdefabcdefabcdef12")
    (scripts / "Clone.cs").write_text("public class Clone {}", encoding="utf-8")
    # Upper-case copy of Player.cs's GUID must still count as a duplicate.
    _write_meta(scripts / "Clone.cs.meta", "22222222222222222222222222222222".upper())

    per_guid_calls: list[str] = []
    real = guard_mod._git_grep_guid_matches
    monkeypatch.setattr(
        guard_mod,
        "_git_grep_guid_matches",
        lambda root, prefix, guid: per_guid_calls.append(guid) or real(root, prefix, guid),
    )

    res = run_unity_meta_guard(
        repo,
        unity_root="DemoGame",
        changed_files=[
            "DemoGame/Assets/Scripts/Fresh.cs",
            "DemoGame/Assets/Scripts/Fresh.cs.meta",
            "DemoGame/Assets/Scripts/Clone.cs",
            "DemoGame/Assets/Scripts/Clone.cs.meta",
        ],
        diff_only=True,
    )
    dups = [e for e in res.errors if e.code == "duplicate_guid"]
    assert len(dups) == 1
    assert "Clone.cs.meta" in dups[0].path and "Player.cs.meta" in dups[0].path
    assert per_guid_calls == []  # one batched git grep, no per-GUID scans


def test_unity_special_folders_uppercase_guid_and_assets_temp(tmp_path: Path):
    repo = _make_valid_unity_repo(tmp_path)
    assets = repo / "DemoGame" / "Assets"

    # 1. Uppercase hex GUID is valid
    (assets / "Scripts" / "Upper.cs").write_text("class Upper {}", encoding="utf-8")
    _write_meta(assets / "Scripts" / "Upper.cs.meta", "DCED4676809D4FD080DC99CC6B32B2AB")

    # 2. Folder named Assets/Resources/Temp WITH Temp.meta is NOT a temp prune dir
    res_dir = assets / "Resources"
    temp_dir = res_dir / "Temp"
    temp_dir.mkdir(parents=True)
    _write_meta(assets / "Resources.meta", "44444444444444444444444444444444")
    _write_meta(res_dir / "Temp.meta", "55555555555555555555555555555555")

    # 3. Unity hidden ~ folder (Samples~) with files/duplicate GUIDs inside should be skipped
    samples = assets / "Libs" / "Samples~"
    samples.mkdir(parents=True)
    (assets / "Libs").mkdir(exist_ok=True)
    _write_meta(assets / "Libs.meta", "66666666666666666666666666666666")
    (samples / "Demo.cs").write_text("class Demo {}", encoding="utf-8")
    _write_meta(samples / "Demo.cs.meta", "22222222222222222222222222222222")

    # 4. Opaque plugin bundle (.androidlib) has parent .meta, inner files have NO .meta
    plugins = assets / "Plugins"
    androidlib = plugins / "MyPlugin.androidlib"
    (androidlib / "res").mkdir(parents=True)
    _write_meta(assets / "Plugins.meta", "77777777777777777777777777777777")
    _write_meta(plugins / "MyPlugin.androidlib.meta", "88888888888888888888888888888888")
    (androidlib / "AndroidManifest.xml").write_text("<manifest/>", encoding="utf-8")
    (androidlib / "res" / "icon.png").write_bytes(b"PNG")

    res = run_unity_meta_guard(repo, unity_root="DemoGame", diff_only=False)
    assert res.passed, f"Unexpected guard errors: {res.errors}"
    assert res.errors == []


def test_skip_unity_meta_guards_secrets_and_high_risk_on_web_repo(tmp_path: Path):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "main.go").write_text("package main\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("PORT=8080\n", encoding="utf-8")

    # Clean files + safe .env.example template must pass even without any .meta files
    safe_res = run_unity_meta_guard(
        tmp_path,
        changed_files=[".env.example", "backend/main.go", "deploy/compose.prod.yml"],
        sensitive_paths=[".env", ".env.*", "*.pem", "*.key"],
        high_risk_patterns=["deploy/*", "*compose*.yml"],
        diff_only=True,
        skip_unity_meta=True,
    )
    assert safe_res.passed
    assert safe_res.stats["unity_meta_skipped"] is True
    assert safe_res.high_risk_files == ["deploy/compose.prod.yml"]
    assert any(w.code == "high_risk_file" for w in safe_res.warnings)

    # Real secret file (.env, *.key) MUST fail
    leak_res = run_unity_meta_guard(
        tmp_path,
        changed_files=[".env", "deploy/tls.key"],
        sensitive_paths=[".env", ".env.*", "*.pem", "*.key"],
        diff_only=True,
        skip_unity_meta=True,
    )
    assert not leak_res.passed
    assert len(leak_res.errors) == 2
    assert all(e.code == "sensitive_path" for e in leak_res.errors)
