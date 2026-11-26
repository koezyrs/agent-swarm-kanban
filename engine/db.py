"""SQLite persistence layer (WAL mode) shared by Phase 1 Engine and Phase 2 PWA."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from engine.models import ALL_STATUSES, MERGED_STATUSES, Comment, RunRecord, Task, TaskStatus


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_allowed_paths(value: Any) -> list[str]:
    """Validate a list of repo-relative paths; return them cleaned and de-duplicated."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("allowed_protected_paths must be a list of repo-relative paths.")
    out: list[str] = []
    for item in value:
        path = str(item or "").strip().replace("\\", "/")
        while path.startswith("./"):
            path = path[2:]
        if not path:
            continue
        if path.startswith("/") or ":" in path or ".." in path.split("/"):
            raise ValueError(f"allowed_protected_paths entry must be repo-relative: {item!r}")
        if path not in out:
            out.append(path)
    return out


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    project_slug TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    workflow_id TEXT NOT NULL,
    status TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    branch_name TEXT,
    worktree_path TEXT,
    worktree_selector TEXT,
    mr_iid INTEGER,
    mr_url TEXT,
    last_pipeline_id INTEGER,
    last_pipeline_status TEXT,
    role_overrides_json TEXT NOT NULL DEFAULT '{}',
    implementer_provider TEXT,
    reviewer_provider TEXT,
    implement_iterations INTEGER NOT NULL DEFAULT 0,
    ci_fix_attempts INTEGER NOT NULL DEFAULT 0,
    review_rounds INTEGER NOT NULL DEFAULT 0,
    error_hash_history_json TEXT NOT NULL DEFAULT '[]',
    active_run_id TEXT,
    active_session_id TEXT,
    active_role TEXT,
    active_started_at TEXT,
    spec_path TEXT,
    plan_path TEXT,
    review_packet_md TEXT,
    blocked_reason TEXT,
    priority INTEGER NOT NULL DEFAULT 0,
    parent_task_id TEXT,
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    allowed_protected_paths_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_slug);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    role TEXT NOT NULL,
    provider TEXT NOT NULL,
    orca_agent TEXT,
    model TEXT,
    effort TEXT,
    status TEXT NOT NULL,
    session_id TEXT,
    prompt_path TEXT,
    result_path TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_seconds REAL,
    verdict TEXT,
    summary TEXT,
    mast_failure_tag TEXT,
    raw_error TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_runs_task_id ON runs(task_id);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);

CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    author TEXT NOT NULL,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_comments_task_id ON comments(task_id);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


DEFAULT_SETTINGS = {
    "paused": "false",
    "max_concurrent_workers": "2",
    "auto_poll_enabled": "true",
    "poll_interval_seconds": "30",
    "next_task_seq": "1",
}


class Database:
    """Thread/process-safe SQLite WAL store for Agent Swarm."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        try:
            yield conn
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
            if "depends_on_json" not in cols:
                conn.execute(
                    "ALTER TABLE tasks ADD COLUMN depends_on_json TEXT NOT NULL DEFAULT '[]'"
                )
            for col in ("merged_at", "merge_commit_sha", "build_id", "pull_note", "archived_at", "machine"):
                if col not in cols:
                    conn.execute(f"ALTER TABLE tasks ADD COLUMN {col} TEXT")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS builds (
                    id TEXT PRIMARY KEY,
                    project_slug TEXT NOT NULL,
                    status TEXT NOT NULL,
                    branch TEXT,
                    commit_sha TEXT,
                    dirty_files_json TEXT NOT NULL DEFAULT '[]',
                    version TEXT,
                    output_path TEXT,
                    log_path TEXT,
                    error TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    confirmed_at TEXT
                )
                """
            )
            if "allowed_protected_paths_json" not in cols:
                conn.execute(
                    "ALTER TABLE tasks ADD COLUMN allowed_protected_paths_json "
                    "TEXT NOT NULL DEFAULT '[]'"
                )
            run_cols = {r["name"] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
            for col, decl in (
                ("waiting_since", "TEXT"),
                ("waiting_message", "TEXT"),
                ("paused_seconds", "REAL NOT NULL DEFAULT 0"),
                ("machine", "TEXT"),
                ("last_working_at", "TEXT"),
            ):
                if col not in run_cols:
                    conn.execute(f"ALTER TABLE runs ADD COLUMN {col} {decl}")
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (k, v),
                )

    def _row_to_task(self, row: sqlite3.Row) -> Task:
        row_keys = set(row.keys())
        return Task(
            id=row["id"],
            project_slug=row["project_slug"],
            title=row["title"],
            description=row["description"],
            workflow_id=row["workflow_id"],
            status=row["status"],
            base_branch=row["base_branch"],
            branch_name=row["branch_name"],
            worktree_path=row["worktree_path"],
            worktree_selector=row["worktree_selector"],
            mr_iid=row["mr_iid"],
            mr_url=row["mr_url"],
            last_pipeline_id=row["last_pipeline_id"],
            last_pipeline_status=row["last_pipeline_status"],
            role_overrides=json.loads(row["role_overrides_json"] or "{}"),
            implementer_provider=row["implementer_provider"],
            reviewer_provider=row["reviewer_provider"],
            implement_iterations=row["implement_iterations"],
            ci_fix_attempts=row["ci_fix_attempts"],
            review_rounds=row["review_rounds"],
            error_hash_history=json.loads(row["error_hash_history_json"] or "[]"),
            active_run_id=row["active_run_id"],
            active_session_id=row["active_session_id"],
            active_role=row["active_role"],
            active_started_at=row["active_started_at"],
            spec_path=row["spec_path"],
            plan_path=row["plan_path"],
            review_packet_md=row["review_packet_md"],
            blocked_reason=row["blocked_reason"],
            priority=row["priority"],
            parent_task_id=row["parent_task_id"],
            depends_on=json.loads(row["depends_on_json"] or "[]")
            if "depends_on_json" in row_keys
            else [],
            allowed_protected_paths=json.loads(row["allowed_protected_paths_json"] or "[]")
            if "allowed_protected_paths_json" in row_keys
            else [],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            merged_at=row["merged_at"] if "merged_at" in row_keys else None,
            merge_commit_sha=row["merge_commit_sha"] if "merge_commit_sha" in row_keys else None,
            build_id=row["build_id"] if "build_id" in row_keys else None,
            pull_note=row["pull_note"] if "pull_note" in row_keys else None,
            archived_at=row["archived_at"] if "archived_at" in row_keys else None,
            machine=row["machine"] if "machine" in row_keys else None,
        )

    def _row_to_run(self, row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            task_id=row["task_id"],
            role=row["role"],
            provider=row["provider"],
            orca_agent=row["orca_agent"],
            model=row["model"],
            effort=row["effort"],
            status=row["status"],
            session_id=row["session_id"],
            prompt_path=row["prompt_path"],
            result_path=row["result_path"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            duration_seconds=row["duration_seconds"],
            verdict=row["verdict"],
            summary=row["summary"],
            mast_failure_tag=row["mast_failure_tag"],
            raw_error=row["raw_error"],
            waiting_since=row["waiting_since"] if "waiting_since" in row.keys() else None,
            waiting_message=row["waiting_message"] if "waiting_message" in row.keys() else None,
            paused_seconds=float(row["paused_seconds"] or 0) if "paused_seconds" in row.keys() else 0.0,
            machine=row["machine"] if "machine" in row.keys() else None,
            last_working_at=row["last_working_at"] if "last_working_at" in row.keys() else None,
        )

    def _row_to_comment(self, row: sqlite3.Row) -> Comment:
        return Comment(
            id=row["id"],
            task_id=row["task_id"],
            author=row["author"],
            kind=row["kind"],
            body=row["body"],
            created_at=row["created_at"],
        )

    # -- builds --------------------------------------------------------

    BUILD_FIELDS = (
        "status", "branch", "commit_sha", "dirty_files", "version", "output_path",
        "log_path", "error", "finished_at", "confirmed_at",
    )

    @staticmethod
    def _row_to_build(row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["dirty_files"] = json.loads(out.pop("dirty_files_json") or "[]")
        return out

    def create_build(self, *, build_id: str, project_slug: str, **fields: Any) -> dict[str, Any]:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO builds (id, project_slug, status, started_at) VALUES (?, ?, ?, ?)",
                (build_id, project_slug, fields.pop("status", "running"), utc_now_iso()),
            )
        if fields:
            self.update_build(build_id, **fields)
        return self.get_build(build_id)  # type: ignore[return-value]

    def update_build(self, build_id: str, **fields: Any) -> None:
        unknown = set(fields) - set(self.BUILD_FIELDS)
        if unknown:
            raise ValueError(f"Unknown build fields: {sorted(unknown)}")
        if "dirty_files" in fields:
            fields["dirty_files_json"] = json.dumps(fields.pop("dirty_files") or [], ensure_ascii=False)
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self.connect() as conn:
            conn.execute(f"UPDATE builds SET {cols} WHERE id = ?", [*fields.values(), build_id])

    def get_build(self, build_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM builds WHERE id = ?", (build_id,)).fetchone()
            return self._row_to_build(row) if row else None

    def list_builds(
        self, *, project_slug: str | None = None, status: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        if project_slug:
            clauses.append("project_slug = ?")
            params.append(project_slug)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM builds {where} ORDER BY started_at DESC LIMIT ?", [*params, limit]
            ).fetchall()
            return [self._row_to_build(r) for r in rows]

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    def is_paused(self) -> bool:
        return (self.get_setting("paused", "false") or "false").lower() == "true"

    def is_auto_poll_enabled(self) -> bool:
        return (self.get_setting("auto_poll_enabled", "true") or "true").lower() == "true"

    def get_poll_interval_seconds(self) -> int:
        raw = self.get_setting("poll_interval_seconds", "30") or "30"
        try:
            return max(5, int(raw))
        except ValueError:
            return 30

    def get_max_concurrent_workers(self) -> int:
        raw = self.get_setting("max_concurrent_workers", "2") or "2"
        try:
            return max(1, int(raw))
        except ValueError:
            return 2

    def _validate_dependencies(
        self,
        conn: sqlite3.Connection,
        task_id: str | None,
        dep_ids: list[str] | None,
    ) -> list[str]:
        if dep_ids is None:
            return []
        if not isinstance(dep_ids, list):
            raise ValueError("depends_on must be a list of task IDs.")

        normalized: list[str] = []
        seen: set[str] = set()
        for raw in dep_ids:
            tid = str(raw or "").strip()
            if not tid or tid in seen:
                continue
            seen.add(tid)
            normalized.append(tid)

        if not normalized:
            return []
        if task_id and task_id in seen:
            raise ValueError(f"Task {task_id} cannot depend on itself.")

        rows = conn.execute("SELECT id, depends_on_json FROM tasks").fetchall()
        adj: dict[str, list[str]] = {
            r["id"]: json.loads(r["depends_on_json"] or "[]") for r in rows
        }
        for dep in normalized:
            if dep not in adj:
                raise ValueError(f"Unknown dependency task: {dep!r}")

        if task_id:
            adj[task_id] = normalized
            queue = list(normalized)
            visited: set[str] = set()
            while queue:
                curr = queue.pop(0)
                if curr == task_id:
                    raise ValueError(f"Circular dependency detected involving {task_id}.")
                if curr in visited:
                    continue
                visited.add(curr)
                for nxt in adj.get(curr, []):
                    if nxt == task_id:
                        raise ValueError(f"Circular dependency detected involving {task_id}.")
                    if nxt not in visited:
                        queue.append(nxt)

        return normalized

    def create_task(
        self,
        *,
        project_slug: str,
        title: str,
        description: str = "",
        workflow_id: str = "feature-mechanic",
        status: str = TaskStatus.BACKLOG.value,
        base_branch: str = "main",
        role_overrides: dict[str, Any] | None = None,
        priority: int = 0,
        parent_task_id: str | None = None,
        depends_on: list[str] | None = None,
    ) -> Task:
        if status not in ALL_STATUSES:
            raise ValueError(f"Invalid task status: {status}")
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                validated_deps = self._validate_dependencies(conn, None, depends_on)
                seq_row = conn.execute(
                    "SELECT value FROM settings WHERE key = 'next_task_seq'"
                ).fetchone()
                seq = int(seq_row["value"]) if seq_row else 1
                task_id = f"HQ-{seq}"
                while conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone():
                    seq += 1
                    task_id = f"HQ-{seq}"
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('next_task_seq', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(seq + 1),),
                )
                conn.execute(
                    """
                    INSERT INTO tasks (
                        id, project_slug, title, description, workflow_id, status,
                        base_branch, role_overrides_json, priority, parent_task_id,
                        depends_on_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        project_slug,
                        title,
                        description,
                        workflow_id,
                        status,
                        base_branch,
                        json.dumps(role_overrides or {}, ensure_ascii=False),
                        priority,
                        parent_task_id,
                        json.dumps(validated_deps, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            assert row is not None
            return self._row_to_task(row)

    def get_task(self, task_id: str) -> Task | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return self._row_to_task(row) if row else None

    def get_unmet_dependencies(self, task: Task) -> list[Task]:
        if not task.depends_on:
            return []
        placeholders = ", ".join("?" for _ in task.depends_on)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM tasks WHERE id IN ({placeholders})",
                list(task.depends_on),
            ).fetchall()
        by_id = {r["id"]: self._row_to_task(r) for r in rows}
        unmet: list[Task] = []
        for dep_id in task.depends_on:
            dep = by_id.get(dep_id)
            # Merged code is enough for a dependent task to build on.
            if dep is not None and dep.status not in MERGED_STATUSES:
                unmet.append(dep)
        return unmet

    def list_tasks(
        self,
        *,
        status: str | None = None,
        project_slug: str | None = None,
    ) -> list[Task]:
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if project_slug is not None:
            clauses.append("project_slug = ?")
            params.append(project_slug)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM tasks {where} ORDER BY priority DESC, created_at ASC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_task(r) for r in rows]

    def _map_task_fields(
        self, conn: sqlite3.Connection, task_id: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        """Turn Task field names into column values (JSON lists, status validation)."""
        mapped: dict[str, Any] = {}
        for k, v in fields.items():
            if k == "role_overrides":
                mapped["role_overrides_json"] = json.dumps(v or {}, ensure_ascii=False)
            elif k == "error_hash_history":
                mapped["error_hash_history_json"] = json.dumps(v or [], ensure_ascii=False)
            elif k == "depends_on":
                validated = self._validate_dependencies(conn, task_id, v)
                mapped["depends_on_json"] = json.dumps(validated, ensure_ascii=False)
            elif k == "allowed_protected_paths":
                mapped["allowed_protected_paths_json"] = json.dumps(
                    normalize_allowed_paths(v), ensure_ascii=False
                )
            else:
                if k == "status" and isinstance(v, TaskStatus):
                    v = v.value
                if k == "status" and v not in ALL_STATUSES:
                    raise ValueError(f"Invalid task status: {v}")
                mapped[k] = v
        mapped["updated_at"] = utc_now_iso()
        return mapped

    def _write_task(self, conn: sqlite3.Connection, task_id: str, fields: dict[str, Any]) -> Task:
        mapped = self._map_task_fields(conn, task_id, fields)
        assignments = ", ".join(f"{col} = ?" for col in mapped)
        params = list(mapped.values()) + [task_id]
        cur = conn.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", params)
        if cur.rowcount == 0:
            raise KeyError(f"Task not found: {task_id}")
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        assert row is not None
        return self._row_to_task(row)

    def update_task(self, task_id: str, **fields: Any) -> Task:
        if not fields:
            task = self.get_task(task_id)
            if not task:
                raise KeyError(f"Task not found: {task_id}")
            return task
        with self.connect() as conn:
            return self._write_task(conn, task_id, fields)

    def transition_task(self, task_id: str, to_status: TaskStatus | str, **extra: Any) -> Task:
        status_val = to_status.value if isinstance(to_status, TaskStatus) else to_status
        if status_val not in ALL_STATUSES:
            raise ValueError(f"Invalid task status: {status_val}")
        return self.update_task(task_id, status=status_val, **extra)

    def create_run(
        self,
        *,
        run_id: str,
        task_id: str,
        role: str,
        provider: str,
        orca_agent: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        status: str = "running",
        session_id: str | None = None,
        prompt_path: str | None = None,
        result_path: str | None = None,
        machine: str | None = None,
    ) -> RunRecord:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, task_id, role, provider, orca_agent, model, effort,
                    status, session_id, prompt_path, result_path, started_at, machine
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    task_id,
                    role,
                    provider,
                    orca_agent,
                    model,
                    effort,
                    status,
                    session_id,
                    prompt_path,
                    result_path,
                    now,
                    machine,
                ),
            )
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            assert row is not None
            return self._row_to_run(row)

    @staticmethod
    def _write_run_finish(
        conn: sqlite3.Connection,
        run_id: str,
        *,
        status: str,
        verdict: str | None,
        summary: str | None,
        mast_failure_tag: str | None,
        raw_error: str | None,
    ) -> None:
        existing = conn.execute("SELECT started_at FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if not existing:
            raise KeyError(f"Run not found: {run_id}")
        now = utc_now_iso()
        try:
            dt_start = datetime.fromisoformat(existing["started_at"])
            dt_end = datetime.fromisoformat(now)
            dur: float | None = max(0.0, (dt_end - dt_start).total_seconds())
        except Exception:
            dur = None
        conn.execute(
            """
            UPDATE runs
            SET status = ?, finished_at = ?, duration_seconds = ?,
                verdict = ?, summary = ?, mast_failure_tag = ?, raw_error = ?,
                waiting_since = NULL, waiting_message = NULL
            WHERE run_id = ?
            """,
            (status, now, dur, verdict, summary, mast_failure_tag, raw_error, run_id),
        )

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        verdict: str | None = None,
        summary: str | None = None,
        mast_failure_tag: str | None = None,
        raw_error: str | None = None,
    ) -> RunRecord:
        with self.connect() as conn:
            self._write_run_finish(
                conn,
                run_id,
                status=status,
                verdict=verdict,
                summary=summary,
                mast_failure_tag=mast_failure_tag,
                raw_error=raw_error,
            )
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            assert row is not None
            return self._row_to_run(row)

    def settle_run(
        self,
        run_id: str,
        *,
        task_id: str,
        to_status: TaskStatus | str,
        run_status: str,
        verdict: str | None = None,
        summary: str | None = None,
        mast_failure_tag: str | None = None,
        raw_error: str | None = None,
        **task_fields: Any,
    ) -> Task | None:
        """Finish a run and move its task in one transaction.

        The task only moves when it still points at this run. When a person stopped,
        retried or moved the task while the result was being handled, the task is left
        alone, the run is recorded as "superseded" (unless already finished) and None
        is returned.
        """
        status_val = to_status.value if isinstance(to_status, TaskStatus) else to_status
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                task_row = conn.execute(
                    "SELECT active_run_id FROM tasks WHERE id = ?", (task_id,)
                ).fetchone()
                run_row = conn.execute(
                    "SELECT status FROM runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                if run_row is None:
                    raise KeyError(f"Run not found: {run_id}")
                if task_row is None or task_row["active_run_id"] != run_id:
                    if run_row["status"] == "running":
                        self._write_run_finish(
                            conn,
                            run_id,
                            status="superseded",
                            verdict=verdict,
                            summary=summary,
                            mast_failure_tag="superseded_by_human",
                            raw_error=raw_error,
                        )
                    conn.execute("COMMIT;")
                    return None
                self._write_run_finish(
                    conn,
                    run_id,
                    status=run_status,
                    verdict=verdict,
                    summary=summary,
                    mast_failure_tag=mast_failure_tag,
                    raw_error=raw_error,
                )
                fields = {
                    **task_fields,
                    "status": status_val,
                    "active_run_id": None,
                    "active_session_id": None,
                    "active_role": None,
                    "active_started_at": None,
                }
                task = self._write_task(conn, task_id, fields)
                conn.execute("COMMIT;")
                return task
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def set_run_session(self, run_id: str, session_id: str | None) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE runs SET session_id = ? WHERE run_id = ?", (session_id, run_id))

    def set_run_waiting(self, run_id: str, *, since: str, message: str | None) -> None:
        """Mark a running run as waiting for the person in its Orca session."""
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET waiting_since = COALESCE(waiting_since, ?), waiting_message = ? "
                "WHERE run_id = ? AND status = 'running'",
                (since, message, run_id),
            )

    def clear_run_waiting(self, run_id: str, *, waited_seconds: float) -> None:
        """The agent is working again: add the wait to paused_seconds."""
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET waiting_since = NULL, waiting_message = NULL, "
                "paused_seconds = COALESCE(paused_seconds, 0) + ? WHERE run_id = ?",
                (max(0.0, waited_seconds), run_id),
            )

    def mark_run_working(self, run_id: str, *, at: str) -> None:
        """Orca reports the agent's turn as working right now."""
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET last_working_at = ? WHERE run_id = ? AND status = 'running'",
                (at, run_id),
            )

    def add_run_paused_seconds(self, run_id: str, seconds: float) -> None:
        """Time that does not count against the wall-clock timeout (e.g. machine offline)."""
        with self.connect() as conn:
            conn.execute(
                "UPDATE runs SET paused_seconds = COALESCE(paused_seconds, 0) + ? WHERE run_id = ?",
                (max(0.0, seconds), run_id),
            )

    def run_is_current(self, task_id: str, run_id: str) -> bool:
        """True while the task still points at this run."""
        task = self.get_task(task_id)
        return bool(task and task.active_run_id == run_id)

    def get_run(self, run_id: str) -> RunRecord | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return self._row_to_run(row) if row else None

    def list_runs(self, task_id: str | None = None) -> list[RunRecord]:
        with self.connect() as conn:
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE task_id = ? ORDER BY started_at ASC", (task_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM runs ORDER BY started_at DESC").fetchall()
            return [self._row_to_run(r) for r in rows]

    def get_active_runs(self) -> list[RunRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs WHERE status = 'running' ORDER BY started_at ASC"
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def count_active_runs(self, provider: str | None = None) -> int:
        with self.connect() as conn:
            if provider:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM runs WHERE status = 'running' AND provider = ?",
                    (provider,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM runs WHERE status = 'running'"
                ).fetchone()
            return int(row["cnt"]) if row else 0

    def add_comment(self, task_id: str, author: str, kind: str, body: str) -> Comment:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO comments (task_id, author, kind, body, created_at) VALUES (?, ?, ?, ?, ?)",
                (task_id, author, kind, body, now),
            )
            row = conn.execute("SELECT * FROM comments WHERE id = ?", (cur.lastrowid,)).fetchone()
            assert row is not None
            return self._row_to_comment(row)

    def list_comments(self, task_id: str) -> list[Comment]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM comments WHERE task_id = ? ORDER BY id ASC", (task_id,)
            ).fetchall()
            return [self._row_to_comment(r) for r in rows]

    def delete_task(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if not task:
            raise KeyError(f"Task not found: {task_id}")
        if task.active_run_id:
            raise ValueError(f"Cannot delete task {task_id} while run {task.active_run_id} is active.")
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
                rows = conn.execute("SELECT id, depends_on_json FROM tasks").fetchall()
                now = utc_now_iso()
                for row in rows:
                    deps = json.loads(row["depends_on_json"] or "[]")
                    if task_id in deps:
                        pruned = [d for d in deps if d != task_id]
                        conn.execute(
                            "UPDATE tasks SET depends_on_json = ?, updated_at = ? WHERE id = ?",
                            (json.dumps(pruned, ensure_ascii=False), now, row["id"]),
                        )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def get_telemetry(self) -> dict[str, Any]:
        with self.connect() as conn:
            status_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM tasks GROUP BY status"
            ).fetchall()
            project_rows = conn.execute(
                "SELECT project_slug, COUNT(*) AS cnt FROM tasks GROUP BY project_slug"
            ).fetchall()
            ci_sum_row = conn.execute(
                "SELECT COALESCE(SUM(ci_fix_attempts), 0) AS ci_fixes, "
                "COALESCE(SUM(review_rounds), 0) AS reviews, "
                "COALESCE(SUM(implement_iterations), 0) AS impls FROM tasks"
            ).fetchone()
            provider_rows = conn.execute(
                "SELECT provider, status, COUNT(*) AS cnt FROM runs GROUP BY provider, status"
            ).fetchall()
            role_dur_rows = conn.execute(
                "SELECT role, COUNT(*) AS cnt, AVG(duration_seconds) AS avg_sec "
                "FROM runs GROUP BY role"
            ).fetchall()
            mast_rows = conn.execute(
                "SELECT mast_failure_tag, COUNT(*) AS cnt FROM runs "
                "WHERE mast_failure_tag IS NOT NULL AND mast_failure_tag != '' "
                "GROUP BY mast_failure_tag ORDER BY cnt DESC"
            ).fetchall()
            recent_rows = conn.execute(
                "SELECT * FROM runs ORDER BY started_at DESC LIMIT 30"
            ).fetchall()

        by_provider: dict[str, dict[str, int]] = {}
        for r in provider_rows:
            p = by_provider.setdefault(r["provider"], {"total": 0})
            p[r["status"]] = int(r["cnt"])
            p["total"] += int(r["cnt"])

        return {
            "tasks_by_status": {r["status"]: int(r["cnt"]) for r in status_rows},
            "tasks_by_project": {r["project_slug"]: int(r["cnt"]) for r in project_rows},
            "totals": {
                "implement_iterations": int(ci_sum_row["impls"]) if ci_sum_row else 0,
                "ci_fix_attempts": int(ci_sum_row["ci_fixes"]) if ci_sum_row else 0,
                "review_rounds": int(ci_sum_row["reviews"]) if ci_sum_row else 0,
            },
            "runs_by_provider": by_provider,
            "runs_by_role": [
                {
                    "role": r["role"],
                    "count": int(r["cnt"]),
                    "avg_duration_seconds": round(float(r["avg_sec"]), 2)
                    if r["avg_sec"] is not None
                    else None,
                }
                for r in role_dur_rows
            ],
            "mast_failure_tags": {
                r["mast_failure_tag"]: int(r["cnt"]) for r in mast_rows
            },
            "recent_runs": [self._row_to_run(r).__dict__ for r in recent_rows],
        }
