"""Layer 2A Deterministic Unity Guard: .meta/GUID integrity, secret & protected path protection."""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from pathlib import Path

from engine.models import GuardIssue, GuardResult

GUID_BYTES_RE = re.compile(rb"^guid:\s*([0-9a-fA-F]{32})\s*$", re.MULTILINE)
GUID_HEX_RE = re.compile(r"^[0-9a-fA-F]{32}$")
GREP_LINE_RE = re.compile(r"^(.*\.meta):guid:\s*(.*?)\s*$")
OPAQUE_DIR_SUFFIXES = (
    ".bundle",
    ".androidlib",
    ".framework",
    ".xcframework",
    ".plugin",
    ".app",
    ".xcodeproj",
)
_SAFE_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}


def _norm(path_str: str) -> str:
    s = path_str.replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _is_safe_env_template(rel_path: str) -> bool:
    base = Path(_norm(rel_path)).name.lower()
    return base in _SAFE_ENV_TEMPLATES


def _is_ignored_unity_dir(name: str) -> bool:
    return name.startswith(".") or name.endswith("~") or name.lower() == "cvs"


def _is_opaque_unity_dir(name: str) -> bool:
    return name.lower().endswith(OPAQUE_DIR_SUFFIXES)


def _should_skip_entry(name: str) -> bool:
    return (
        name.startswith(".")
        or name.endswith(".meta")
        or name.endswith("~")
        or name.endswith(".tmp")
        or name.lower() == "cvs"
    )


def _is_inside_ignored_or_opaque_dir(rel_path: str, assets_prefix: str) -> bool:
    rel = _norm(rel_path)
    if not rel.startswith(assets_prefix):
        return False
    sub = rel[len(assets_prefix):]
    parts = [p for p in sub.split("/") if p]
    # Check parent directory segments (not the entry name itself for opaque dirs,
    # because an opaque dir itself has a .meta at its parent level).
    for seg in parts[:-1]:
        if _is_ignored_unity_dir(seg) or _is_opaque_unity_dir(seg):
            return True
    if parts and _is_ignored_unity_dir(parts[-1]):
        return True
    return False


def _extract_guid_fast(meta_path: Path) -> str | None:
    try:
        with open(meta_path, "rb") as f:
            head = f.read(256)
    except OSError:
        return None
    m = GUID_BYTES_RE.search(head)
    return m.group(1).decode("ascii").lower() if m else None


def _matches_any_pattern(rel_path: str, patterns: list[str]) -> bool:
    rel = _norm(rel_path)
    base = rel.rsplit("/", 1)[-1]
    for pat in patterns:
        p = _norm(pat)
        if fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(base, p):
            return True
    return False


def _matches_protected(rel_path: str, protected_paths: list[str], allowed: list[str]) -> bool:
    rel = _norm(rel_path)
    for allow in allowed:
        a = _norm(allow).rstrip("/")
        if rel == a or rel.startswith(a + "/"):
            return False
    for prot in protected_paths:
        p = _norm(prot).rstrip("/")
        if rel == p or rel.startswith(p + "/"):
            return True
    return False


def _git_grep_all_guids(root: Path, assets_prefix: str) -> dict[str, str] | None:
    """Return rel_meta -> raw guid string using fast git grep, or None if unavailable."""
    proc = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-C",
            str(root),
            "grep",
            "--untracked",
            "-I",
            "-E",
            "^guid:",
            "--",
            f"{assets_prefix}*.meta",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode not in (0, 1):
        return None
    found: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        m = GREP_LINE_RE.match(line)
        if m:
            rel_meta = _norm(m.group(1))
            if rel_meta not in found:
                found[rel_meta] = m.group(2).strip()
    return found


def _git_grep_guid_matches(root: Path, assets_prefix: str, guid: str) -> list[str] | None:
    proc = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "-C",
            str(root),
            "grep",
            "--untracked",
            "-i",
            "-l",
            "-F",
            f"guid: {guid}",
            "--",
            f"{assets_prefix}*.meta",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode not in (0, 1):
        return None
    return [
        _norm(ln.strip())
        for ln in proc.stdout.splitlines()
        if ln.strip() and not _is_inside_ignored_or_opaque_dir(ln.strip(), assets_prefix)
    ]


def _scan_assets_for_guid(assets_dir: Path, root: Path, target_guid: str) -> list[str]:
    matches: list[str] = []
    target_lower = target_guid.lower()
    for dirpath, dirnames, filenames in os.walk(assets_dir):
        visible = [d for d in dirnames if not _is_ignored_unity_dir(d)]
        dirnames[:] = [d for d in visible if not _is_opaque_unity_dir(d)]
        dp = Path(dirpath)
        for fname in filenames:
            if fname.endswith(".meta"):
                mp = dp / fname
                if _extract_guid_fast(mp) == target_lower:
                    matches.append(_norm(str(mp.relative_to(root))))
    return matches


def run_unity_meta_guard(
    repo_path: Path | str,
    unity_root: str = "",
    *,
    changed_files: list[str] | None = None,
    sensitive_paths: list[str] | None = None,
    protected_paths: list[str] | None = None,
    high_risk_patterns: list[str] | None = None,
    allowed_protected: list[str] | None = None,
    diff_only: bool = False,
    skip_unity_meta: bool = False,
) -> GuardResult:
    """Validate Unity Assets/.meta/GUID integrity and diff path guardrails."""
    root = Path(repo_path)
    u_root = _norm(unity_root).strip("/")
    assets_dir = (root / u_root / "Assets") if u_root else (root / "Assets")
    assets_prefix = f"{u_root}/Assets/" if u_root else "Assets/"

    errors: list[GuardIssue] = []
    warnings: list[GuardIssue] = []
    high_risk: list[str] = []

    norm_changed = [_norm(p) for p in (changed_files or [])]
    sens = sensitive_paths or []
    prot = protected_paths or []
    risk_pats = high_risk_patterns or []
    allow = allowed_protected or []

    # 1. Diff path checks (sensitive, protected, high-risk)
    for rel in norm_changed:
        if sens and not _is_safe_env_template(rel) and _matches_any_pattern(rel, sens):
            errors.append(
                GuardIssue(
                    code="sensitive_path",
                    severity="error",
                    path=rel,
                    message="Modified or added sensitive secret/credential file.",
                )
            )
        if prot and _matches_protected(rel, prot, allow):
            errors.append(
                GuardIssue(
                    code="protected_path",
                    severity="error",
                    path=rel,
                    message="Modified protected vendor/generated directory without authorization.",
                )
            )
        if risk_pats and _matches_any_pattern(rel, risk_pats):
            high_risk.append(rel)
            warnings.append(
                GuardIssue(
                    code="high_risk_file" if skip_unity_meta else "high_risk_unity_file",
                    severity="warning",
                    path=rel,
                    message=(
                        "High-risk config/deploy/migration file touched; verify in human review."
                        if skip_unity_meta
                        else "High-risk Unity serialized/build/config file touched; verify in human review."
                    ),
                )
            )

    scanned_assets = 0
    scanned_metas = 0
    guid_index: dict[str, list[str]] = {}
    is_git = (root / ".git").exists()

    # 2. Full-tree scan (metadata-only walk + fast git grep / binary-head reads)
    if not skip_unity_meta and not diff_only and assets_dir.exists():
        valid_meta_paths: set[str] = set()
        for dirpath, dirnames, filenames in os.walk(assets_dir):
            entries_present = set(dirnames) | set(filenames)
            visible_dirs = sorted(d for d in dirnames if not _is_ignored_unity_dir(d))

            for dname in visible_dirs:
                scanned_assets += 1
                if f"{dname}.meta" not in entries_present:
                    rel_asset = _norm(str((Path(dirpath) / dname).relative_to(root)))
                    errors.append(
                        GuardIssue(
                            code="missing_meta",
                            severity="error",
                            path=rel_asset,
                            message="Directory under Assets/ is missing its .meta file.",
                        )
                    )

            # Do not recurse inside opaque plugin bundles (.bundle, .androidlib, etc.)
            dirnames[:] = [d for d in visible_dirs if not _is_opaque_unity_dir(d)]
            dp = Path(dirpath)

            for fname in sorted(filenames):
                if fname.endswith(".meta"):
                    rel_file = _norm(str((dp / fname).relative_to(root)))
                    target_name = fname[:-5]
                    if target_name not in entries_present:
                        errors.append(
                            GuardIssue(
                                code="orphan_meta",
                                severity="error",
                                path=rel_file,
                                message="Orphan .meta file has no matching asset or directory.",
                            )
                        )
                    elif not _is_ignored_unity_dir(target_name):
                        valid_meta_paths.add(rel_file)
                    continue

                if _should_skip_entry(fname):
                    continue
                scanned_assets += 1
                if f"{fname}.meta" not in entries_present:
                    rel_file = _norm(str((dp / fname).relative_to(root)))
                    errors.append(
                        GuardIssue(
                            code="missing_meta",
                            severity="error",
                            path=rel_file,
                            message="Asset file under Assets/ is missing its .meta file.",
                        )
                    )

        scanned_metas = len(valid_meta_paths)
        grep_guids = _git_grep_all_guids(root, assets_prefix) if is_git else None

        for rel_meta in sorted(valid_meta_paths):
            guid: str | None = None
            if grep_guids is not None and rel_meta in grep_guids:
                raw_val = grep_guids[rel_meta]
                guid = raw_val.lower() if GUID_HEX_RE.match(raw_val) else None
            else:
                guid = _extract_guid_fast(root / rel_meta)

            if guid:
                guid_index.setdefault(guid, []).append(rel_meta)
            else:
                errors.append(
                    GuardIssue(
                        code="invalid_guid",
                        severity="error",
                        path=rel_meta,
                        message="Invalid or missing 32-hex GUID in .meta file.",
                    )
                )

        for guid, paths in guid_index.items():
            if len(paths) > 1:
                errors.append(
                    GuardIssue(
                        code="duplicate_guid",
                        severity="error",
                        path=", ".join(paths),
                        message=f"Duplicate Unity GUID {guid} across {len(paths)} .meta files.",
                    )
                )

    # 3. Fast diff-only scan (zero full-Assets walk!)
    if not skip_unity_meta and diff_only and norm_changed:
        changed_set = set(norm_changed)
        checked_dups: set[str] = set()
        # One `git grep` for all GUIDs instead of one per changed .meta: each call
        # walks the whole worktree, which takes seconds on large Unity repos.
        repo_guid_index: dict[str, list[str]] | None = None
        changed_meta_count = sum(
            1 for rel in norm_changed if rel.endswith(".meta") and rel.startswith(assets_prefix)
        )
        if is_git and changed_meta_count > 1:
            all_guids = _git_grep_all_guids(root, assets_prefix)
            if all_guids is not None:
                repo_guid_index = {}
                for meta_path, raw_guid in all_guids.items():
                    if _is_inside_ignored_or_opaque_dir(meta_path, assets_prefix):
                        continue
                    repo_guid_index.setdefault(raw_guid.lower(), []).append(meta_path)
        for rel in norm_changed:
            if not rel.startswith(assets_prefix):
                continue
            if _is_inside_ignored_or_opaque_dir(rel, assets_prefix):
                continue
            full = root / rel
            if rel.endswith(".meta"):
                scanned_metas += 1
                target_full = root / rel[:-5]
                if full.exists() and not target_full.exists():
                    errors.append(
                        GuardIssue(
                            code="orphan_meta",
                            severity="error",
                            path=rel,
                            message="Changed .meta file is orphaned (target asset missing).",
                        )
                    )
                elif full.exists():
                    guid = _extract_guid_fast(full)
                    if not guid:
                        errors.append(
                            GuardIssue(
                                code="invalid_guid",
                                severity="error",
                                path=rel,
                                message="Changed .meta file has invalid or missing 32-hex GUID.",
                            )
                        )
                    else:
                        guid_index.setdefault(guid, [rel])
                        if guid not in checked_dups:
                            checked_dups.add(guid)
                            if repo_guid_index is not None:
                                matches = list(repo_guid_index.get(guid.lower(), []))
                            else:
                                matches = (
                                    _git_grep_guid_matches(root, assets_prefix, guid)
                                    if is_git
                                    else None
                                )
                            if matches is None and assets_dir.exists():
                                matches = _scan_assets_for_guid(assets_dir, root, guid)
                            if matches and len(matches) > 1:
                                errors.append(
                                    GuardIssue(
                                        code="duplicate_guid",
                                        severity="error",
                                        path=", ".join(sorted(set(matches))),
                                        message=f"Duplicate Unity GUID {guid} collides with existing asset.",
                                    )
                                )
            else:
                base_name = full.name
                if _should_skip_entry(base_name):
                    continue
                scanned_assets += 1
                meta_rel = f"{rel}.meta"
                meta_full = root / meta_rel
                if full.exists() and not meta_full.exists():
                    errors.append(
                        GuardIssue(
                            code="missing_meta",
                            severity="error",
                            path=rel,
                            message="Changed/added asset under Assets/ is missing its .meta file.",
                        )
                    )
                if not full.exists() and meta_full.exists() and meta_rel not in changed_set:
                    errors.append(
                        GuardIssue(
                            code="orphan_meta",
                            severity="error",
                            path=meta_rel,
                            message="Deleted asset left behind an orphan .meta file.",
                        )
                    )

    return GuardResult(
        passed=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        high_risk_files=sorted(set(high_risk)),
        stats={
            "assets_scanned": scanned_assets,
            "metas_scanned": scanned_metas,
            "unique_guids": len(guid_index),
            "files_checked": len(norm_changed),
            "diff_only": diff_only,
            "unity_meta_skipped": skip_unity_meta,
        },
    )
