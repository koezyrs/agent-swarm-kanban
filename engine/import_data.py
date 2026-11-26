"""Copy a person's config, data and edited prompts from an old folder into the home dir.

Used once when moving from a git checkout (e.g. F:\\Work\\agent-hq) to an installed copy.
Stop the old server first: the database is copied with SQLite's backup API, and absolute
paths stored in it that point into the old data folder are rewritten to the new one.
"""

from __future__ import annotations

import filecmp
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from engine import paths

# Columns that may hold absolute paths inside the data folder.
PATH_COLUMNS = {
    "runs": ("prompt_path", "result_path"),
    "tasks": ("spec_path", "plan_path"),
}
# An agent that is still running writes its result to the path in its prompt (the old
# folder), so an unfinished run keeps that result path and the new server reads it there.
KEEP_WHEN = {("runs", "result_path"): "finished_at IS NULL"}
SKIP_DATA = {paths.DB_NAME, paths.DB_NAME + "-wal", paths.DB_NAME + "-shm"}


class DataImportError(RuntimeError):
    """The import cannot run (missing source, or the home dir already has data)."""


def _copy_tree(src: Path, dst: Path, skip: set[str] = frozenset()) -> int:
    count = 0
    for item in src.rglob("*"):
        rel = item.relative_to(src)
        if rel.parts[0] in skip or not item.is_file():
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        count += 1
    return count


def _rewrite_paths(db_file: Path, old_data: Path, new_data: Path) -> int:
    old_prefixes = {str(old_data), str(old_data.resolve())}
    changed = 0
    conn = sqlite3.connect(db_file)
    try:
        for table, cols in PATH_COLUMNS.items():
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            for col in cols:
                if col not in existing:
                    continue
                keep = KEEP_WHEN.get((table, col))
                extra = f" AND NOT ({keep})" if keep else ""
                for old in old_prefixes:
                    cur = conn.execute(
                        f"UPDATE {table} SET {col} = ? || substr({col}, ?) WHERE {col} LIKE ? ESCAPE '\\'{extra}",
                        (str(new_data), len(old) + 1, old.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"),
                    )
                    changed += cur.rowcount
        conn.commit()
    finally:
        conn.close()
    return changed


def import_data(source: Path | str, home: Path | str | None = None, *, force: bool = False) -> dict[str, Any]:
    src = Path(source).resolve()
    dst = Path(home) if home else paths.home_dir()
    dst = dst.resolve()
    if src == dst:
        raise DataImportError("Source and home are the same folder.")
    if not (src / "config").is_dir() and not (src / "data").is_dir():
        raise DataImportError(f"No config/ or data/ folder in {src}.")
    if (dst / "data" / paths.DB_NAME).exists() and not force:
        raise DataImportError(f"{dst} already has data. Use --force to overwrite it.")

    report: dict[str, Any] = {"source": str(src), "home": str(dst)}

    src_cfg = src / "config"
    if src_cfg.is_dir():
        report["config_files"] = _copy_tree(src_cfg, dst / "config", skip={"defaults"})

    src_data = src / "data"
    if src_data.is_dir():
        report["data_files"] = _copy_tree(src_data, dst / "data", skip=SKIP_DATA)
        old_db = src_data / paths.DB_NAME
        if old_db.exists():
            new_db = dst / "data" / paths.DB_NAME
            new_db.parent.mkdir(parents=True, exist_ok=True)
            for suffix in ("-wal", "-shm"):
                stale = new_db.with_name(new_db.name + suffix)
                if stale.exists():
                    stale.unlink()
            with sqlite3.connect(f"file:{old_db.as_posix()}?mode=ro", uri=True) as source_conn:
                target_conn = sqlite3.connect(new_db)
                try:
                    source_conn.backup(target_conn)
                finally:
                    target_conn.close()
            report["paths_rewritten"] = _rewrite_paths(new_db, src_data, dst / "data")

    src_projects = src / "projects"
    if src_projects.is_dir():
        report["project_files"] = _copy_tree(src_projects, dst / "projects")

    # Keep only prompts that differ from the built-in ones, so app updates still reach the rest.
    src_prompts = src / "prompts"
    edited: list[str] = []
    if src_prompts.is_dir():
        for item in src_prompts.rglob("*.md"):
            rel = item.relative_to(src)
            builtin = paths.APP_DIR / rel
            if builtin.exists() and filecmp.cmp(item, builtin, shallow=False):
                continue
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            edited.append(rel.as_posix())
    report["edited_prompts"] = edited
    return report
