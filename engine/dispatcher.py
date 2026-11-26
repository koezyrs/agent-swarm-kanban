"""Main state-machine dispatcher for Agent Swarm Loop Engineering."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unicodedata
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from engine.agent_api import issue_token, run_api_url
from engine.ci_log_extractor import extract_ci_errors
from engine.circuit_breaker import (
    detect_error_cycle,
    evaluate_circuit_breaker,
    run_time_limits,
    run_timeout_kind,
)
from engine.config_loader import AgentSwarmConfig, ConfigError, infer_project_type, resolve_role
from engine.db import Database
from engine.delivery import (
    ORPHAN_WORKTREES_SETTING,
    TESTING_STATUSES,
    _ci_variables,
    after_merge,
    build_failure_section,
    merge_sha_from_mr,
)
from engine.gitlab_bridge import GitLabBridge, validate_branch_name
from engine.machines import (
    LOCAL,
    WORKTREE_ROLES,
    WRITER_ROLES,
    Machine,
    agent_api_settings,
    has_workers,
    is_remote_value,
    offline_grace_seconds,
    split_env,
)
from engine.models import GuardResult, RunRecord, Task, TaskStatus
from engine.orca_bridge import REMOTE_RESULT_PATH, OrcaBridge, remote_result_section
from engine.test_integrity_guard import run_test_integrity_guard
from engine.unity_meta_guard import run_unity_meta_guard
from engine.workspace import bee_cleanup_script, ci_defines, prepare_guard_checkout, prepare_script

SLUG_RE = re.compile(r"[^a-z0-9]+")

# last_pipeline_status right after a push: the pipeline in last_pipeline_id (if
# any) belongs to an older commit. It must differ from every GitLab status:
# GitLab's own "pending" would make a new pipeline look old forever.
AWAITING_PIPELINE = "awaiting_pipeline"


def _norm_path(path: str | None) -> str:
    return str(path or "").replace("\\", "/").rstrip("/").lower()


def _is_main_checkout(selector: str, worktree_path: str | None, project: dict[str, Any]) -> bool:
    """True when the task points at the project's own repo checkout, not an agent worktree."""
    if is_remote_value(selector):
        return False  # a worktree on a worker machine is never this machine's checkout
    main = _norm_path(project.get("local_path"))
    if not main:
        return True  # unknown project: be safe and skip
    if _norm_path(worktree_path) == main:
        return True
    sel_path = selector.split("::", 1)[1] if "::" in selector else selector.removeprefix("path:")
    return _norm_path(sel_path) == main


def _max_parallel_writers(project: dict[str, Any]) -> int:
    """How many implementer/ci_fixer runs may write to one project at once (default 1)."""
    try:
        return max(1, int(project.get("max_parallel_writers") or 1))
    except (TypeError, ValueError):
        return 1


def refresh_base_branch(repo: Path, base_branch: str) -> None:
    """Fetch origin and bring the local base branch up to origin before a checkout.

    Orca builds a task worktree from the local base branch. When that branch existed
    only on origin, Orca checked the base branch itself out in the new worktree
    instead of creating the task branch. Creating the local branch, or moving it
    forward, avoids that and keeps new worktrees on the latest base. Git only makes
    fast-forward updates here and refuses a branch that is checked out somewhere,
    so local commits are never lost.
    """
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=15
        )

    try:
        git("fetch", "origin")
        remote_ref = f"refs/remotes/origin/{base_branch}"
        if git("rev-parse", "--verify", "--quiet", remote_ref).returncode != 0:
            return
        git("fetch", ".", f"{remote_ref}:refs/heads/{base_branch}")
    except Exception:
        pass


def _slugify(text: str, max_len: int = 36) -> str:
    norm = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    ascii_text = "".join(ch for ch in norm if not unicodedata.combining(ch))
    slug = SLUG_RE.sub("-", ascii_text.lower()).strip("-")
    return (slug[:max_len].strip("-")) or "task"


def make_branch_name(task: Task, branch_prefix: str = "agent/") -> str:
    if task.branch_name:
        return task.branch_name
    return f"{branch_prefix}{task.id.lower()}-{_slugify(task.title)}"


def build_executive_review_packet(
    *,
    task: Task,
    project: dict[str, Any],
    review_result: dict[str, Any],
    guard_result: GuardResult,
    runs: list[RunRecord],
) -> str:
    """Render a concise 60-second Executive Review Packet for the human final review gate."""
    ci_mode = project.get("ci_mode", "mr_pipeline")
    is_unity = infer_project_type(project) == "unity"
    ci_note = ""
    if ci_mode == "branch_only" or task.last_pipeline_status == "skipped_branch_policy":
        ci_branch = project.get("ci_test_branch") or ("build_android_test" if is_unity else project.get("default_base_branch", "main"))
        if is_unity:
            ci_note = (
                f" (MR pipelines disabled by the project's CI setup; CI runs on `{ci_branch}` / `build_android_live`)"
            )
        else:
            ci_note = f" (MR pipelines disabled by project policy; CI runs on `{ci_branch}`)"

    lines: list[str] = [
        f"# Executive Review Packet — {task.id}: {task.title}",
        "",
        f"- **Project**: `{project.get('name', task.project_slug)}` (`{task.project_slug}`)",
        f"- **Workflow**: `{task.workflow_id}`",
        f"- **Branch**: `{task.branch_name or '-'}` → `{task.base_branch}`",
        f"- **GitLab MR**: {task.mr_url or '(not linked)'}",
        f"- **Pipeline Status**: `{task.last_pipeline_status or 'unknown'}` (ID: `{task.last_pipeline_id or '-'}`){ci_note}",
        f"- **Vendor Separation**: Implementer=`{task.implementer_provider or '-'}`, "
        f"Reviewer=`{task.reviewer_provider or '-'}` "
        f"(CI fixes: {task.ci_fix_attempts}, Review rounds: {task.review_rounds + 1})",
        "",
    ]

    if guard_result.high_risk_files:
        risk_header = (
            "## High-Risk Unity / Build Files Modified (Inspect Carefully)"
            if is_unity
            else "## High-Risk Config / Deploy / Schema Files Modified (Inspect Carefully)"
        )
        lines.append(risk_header)
        for p in guard_result.high_risk_files:
            lines.append(f"- ⚠️ `{p}`")
        lines.append("")

    summary = review_result.get("summary") or ""
    if summary:
        lines.append("## Cross-Vendor Reviewer Verdict")
        lines.append(f"**APPROVE** — {summary}")
        lines.append("")

    spec_checks = review_result.get("spec_checks") or []
    if spec_checks:
        lines.append("## Spec Compliance Matrix")
        for item in spec_checks:
            if isinstance(item, dict):
                icon = "✅" if item.get("passed", True) else "❌"
                crit = item.get("criterion", "")
                ev = item.get("evidence", "")
                lines.append(f"- {icon} {crit} ({ev})" if ev else f"- {icon} {crit}")
            else:
                lines.append(f"- ✅ {item}")
        lines.append("")

    notes = review_result.get("non_blocking_notes") or []
    if notes:
        lines.append("## Non-Blocking Notes")
        for n in notes:
            lines.append(f"- {n}")
        lines.append("")

    playtest = review_result.get("manual_playtest_checklist") or review_result.get("manual_verification_checklist") or []
    if playtest:
        lines.append("## Manual Playtest Checklist" if is_unity else "## Manual Verification Checklist")
        for item in playtest:
            lines.append(f"- [ ] {item}")
        lines.append("")

    if runs:
        lines.append("## Execution Trace Summary")
        for r in runs:
            lines.append(
                f"- `{r.run_id}` | `{r.role}` | provider=`{r.provider}` | status=`{r.status}`"
                + (f" | verdict=`{r.verdict}`" if r.verdict else "")
            )
        lines.append("")

    lines.append("---")
    lines.append(
        "**Human Action Required**: Merge the MR manually on GitLab to move this task to `Done`, "
        "or request changes (`hq task feedback <id> \"...\"`) to start another automated fix loop."
    )
    return "\n".join(lines)


class Dispatcher:
    """Coordinates Agent Swarm task transitions, guards, GitLab CI polling, and Orca launches."""

    def __init__(
        self,
        *,
        db: Database,
        config: AgentSwarmConfig,
        gitlab: GitLabBridge,
        orca: OrcaBridge,
        data_dir: Path | str | None = None,
        on_phase: Callable[[str], None] | None = None,
    ):
        self.db = db
        self.config = config
        self.gitlab = gitlab
        self.orca = orca
        self.data_dir = Path(data_dir) if data_dir else db.db_path.parent
        self.on_phase = on_phase

    def _phase(self, text: str) -> None:
        """Report what the current tick is doing (shown in the UI); never fails the tick."""
        if self.on_phase:
            try:
                self.on_phase(text)
            except Exception:
                pass

    def _task_artifacts_dir(self, task: Task) -> Path:
        return self.data_dir / "tasks" / task.id

    def _run_dir(self, task: Task, run_id: str) -> Path:
        return self.data_dir / "runs" / task.id / run_id

    def _build_dependency_context(self, task: Task) -> str:
        if not task.depends_on:
            return ""
        lines: list[str] = [
            f"The following prerequisite task(s) are completed and merged into `{task.base_branch}`:",
            "",
        ]
        for dep_id in task.depends_on:
            dep = self.db.get_task(dep_id)
            if not dep:
                continue
            mr_part = f" | MR: {dep.mr_url}" if dep.mr_url else ""
            lines.append(
                f"- **{dep.id}: {dep.title}** (status: `{dep.status}`, branch: `{dep.branch_name or '-'}` -> `{dep.base_branch}`{mr_part})"
            )
            runs = self.db.list_runs(dep.id)
            completed_summaries = [
                r.summary.strip()
                for r in runs
                if r.role in ("implementer", "reviewer") and r.status == "completed" and r.summary
            ]
            if completed_summaries:
                note = completed_summaries[-1].replace("\n", " ")[:300]
                lines.append(f"  Summary: {note}")
        if len(lines) <= 2:
            return ""
        lines.append("")
        lines.append(
            f"Inspect the latest codebase on `{task.base_branch}` and build cleanly on top of those merged changes."
        )
        return "\n".join(lines)

    def _next_role_for_task(self, task: Task, workflow: dict[str, Any]) -> tuple[str, str]:
        """Return (target_status_before_launch, role_id) for an eligible queued task."""
        stages = list(workflow.get("stages") or [])
        tdir = self._task_artifacts_dir(task)
        research_done = (tdir / "research.md").exists()

        if task.status == TaskStatus.TODO.value:
            if "researcher" in stages and not research_done:
                return TaskStatus.PLANNING.value, "researcher"
            if "solo_director" in stages and not task.spec_path:
                return TaskStatus.PLANNING.value, "solo_director"
            if not workflow.get("skip_planning") and "planner" in stages and not task.spec_path:
                return TaskStatus.PLANNING.value, "planner"
            return TaskStatus.IN_PROGRESS.value, "implementer"

        if task.status == TaskStatus.PLANNING.value:
            if "researcher" in stages and not research_done:
                return TaskStatus.PLANNING.value, "researcher"
            if "solo_director" in stages and not task.spec_path:
                return TaskStatus.PLANNING.value, "solo_director"
            if "planner" in stages:
                return TaskStatus.PLANNING.value, "planner"
            return TaskStatus.IN_PROGRESS.value, "implementer"

        if task.status == TaskStatus.CHANGES_REQUESTED.value:
            return TaskStatus.IN_PROGRESS.value, "implementer"

        if task.status == TaskStatus.IN_PROGRESS.value:
            if task.last_pipeline_status == "failed" and task.mr_iid is not None:
                return TaskStatus.IN_PROGRESS.value, "ci_fixer"
            return TaskStatus.IN_PROGRESS.value, "implementer"

        if task.status == TaskStatus.AI_CROSS_REVIEW.value:
            return TaskStatus.AI_CROSS_REVIEW.value, "reviewer"

        raise ValueError(f"Task {task.id} in status {task.status!r} has no queued role")

    def _collect_worktree_changes(
        self, task: Task, project: dict[str, Any], result: dict[str, Any]
    ) -> tuple[list[str], str, Path]:
        """Collect changed files + unified diff for Layer 2A guards.

        A task on a worker machine is checked in a light checkout of its pushed
        branch on this machine (see engine/workspace.py).
        """
        if is_remote_value(task.worktree_selector) and task.branch_name:
            self._phase(f"Đang tải nhánh {task.branch_name} về máy chính để kiểm tra guard")
            wt_path = prepare_guard_checkout(
                project,
                task.project_slug,
                branch=task.branch_name,
                base_branch=task.base_branch,
                data_dir=self.data_dir,
            )
        else:
            wt_path = Path(task.worktree_path) if task.worktree_path else Path(project["local_path"])
        changed_files: list[str] = [str(p) for p in (result.get("changed_files") or [])]
        diff_text = str(result.get("diff_text") or "")

        if (wt_path / ".git").exists() or (wt_path / ".git").is_file():
            base_ref = task.base_branch
            # Check if origin/<base_branch> exists; fall back to <base_branch>
            ref_check = subprocess.run(
                ["git", "-C", str(wt_path), "rev-parse", "--verify", f"origin/{base_ref}"],
                capture_output=True,
                text=True,
            )
            diff_base = f"origin/{base_ref}" if ref_check.returncode == 0 else base_ref
            names_proc = subprocess.run(
                ["git", "-C", str(wt_path), "diff", "--name-only", f"{diff_base}...HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if names_proc.returncode == 0:
                git_names = [ln.strip() for ln in names_proc.stdout.splitlines() if ln.strip()]
                if git_names:
                    changed_files = git_names
            if not diff_text:
                diff_proc = subprocess.run(
                    ["git", "-C", str(wt_path), "diff", f"{diff_base}...HEAD"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                if diff_proc.returncode == 0:
                    diff_text = diff_proc.stdout

        return changed_files, diff_text, wt_path

    def _close_run_terminal(self, run: RunRecord) -> None:
        """Close the Orca terminal of a run that has ended; never fails the tick."""
        closer = getattr(self.orca, "close_agent_terminal", None)
        if closer is None:
            return
        try:
            closer(run.session_id)
        except Exception:
            pass

    def _auto_revert_protected_files(
        self, task: Task, project: dict[str, Any], guard: GuardResult, wt_path: Path
    ) -> list[str]:
        """Undo committed edits to protected vendor files and push the fix.

        Unity re-serializes some plugin assets (e.g. IngameDebugConsole.prefab) when it
        opens a project, and agents tend to commit that noise. When the guard fails
        only because of such files, restore them from the base branch in a new commit
        instead of spending another agent run. Returns the reverted paths ([] = no-op).
        """
        errors = list(guard.errors)
        if not errors or any(e.code != "protected_path" for e in errors):
            return []
        if _is_main_checkout(task.worktree_selector or "", str(wt_path), project):
            return []
        prefix = project.get("branch_prefix", "agent/")

        def git(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
            return subprocess.run(
                ["git", "-C", str(wt_path), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )

        try:
            branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
            if not branch or branch != task.branch_name or not branch.startswith(prefix):
                return []
            base = f"origin/{task.base_branch}"
            if git("rev-parse", "--verify", base).returncode != 0:
                return []
            paths = sorted({e.path for e in errors})
            # Only files that exist on the base branch can be restored; a new file in a
            # vendor folder may be intentional and needs a human or agent decision.
            if any(git("cat-file", "-e", f"{base}:{p}").returncode != 0 for p in paths):
                return []
            if git("checkout", base, "--", *paths).returncode != 0:
                return []
            msg = (
                f"chore({task.id.lower()}): revert edits to protected vendor files\n\n"
                "Unity re-serialized these files; restore them from the base branch.\n"
                + "".join(f"- {p}\n" for p in paths)
            )
            commit = git("commit", "-m", msg, "--", *paths)
            if commit.returncode != 0:
                git("reset", "-q", "HEAD", "--", *paths)
                git("checkout", "HEAD", "--", *paths)
                return []
            push = git("push", "origin", f"HEAD:refs/heads/{branch}", timeout=180)
            pushed = push.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return []

        note = (
            "Agent Swarm đã tự khôi phục các file plugin được bảo vệ về bản trên "
            f"`{task.base_branch}` (thường do Unity tự lưu lại khi mở project):\n"
            + "".join(f"- `{p}`\n" for p in paths)
        )
        if not pushed:
            note += (
                "\nCommit đã tạo nhưng push thất bại; lần chạy sau của agent cần push nhánh: "
                + (push.stderr or push.stdout or "").strip()[:300]
            )
        self.db.add_comment(task.id, "agent-swarm", "auto_revert_protected", note)
        return paths

    def _run_layer2a_guards(
        self,
        *,
        task: Task,
        project: dict[str, Any],
        changed_files: list[str],
        diff_text: str,
        scan_root: Path,
        diff_only: bool = True,
    ) -> GuardResult:
        is_unity = infer_project_type(project) == "unity"
        meta_res = run_unity_meta_guard(
            scan_root,
            unity_root=project.get("unity_root", ""),
            changed_files=changed_files,
            sensitive_paths=project.get("sensitive_paths") or [],
            protected_paths=project.get("protected_paths") or [],
            high_risk_patterns=project.get("high_risk_patterns") or [],
            allowed_protected=task.allowed_protected_paths,
            diff_only=diff_only,
            skip_unity_meta=not is_unity,
        )
        test_res = run_test_integrity_guard(diff_text)
        merged_errors = [*meta_res.errors, *test_res.errors]
        merged_warnings = [*meta_res.warnings, *test_res.warnings]
        return GuardResult(
            passed=len(merged_errors) == 0,
            errors=merged_errors,
            warnings=merged_warnings,
            high_risk_files=meta_res.high_risk_files,
            stats={**meta_res.stats, **test_res.stats},
        )

    # ------------------------------------------------------------------
    # Handling a finished run
    # ------------------------------------------------------------------

    def _settle(
        self,
        task: Task,
        run: RunRecord,
        to_status: TaskStatus | str,
        *,
        event: str,
        run_status: str = "completed",
        verdict: str | None = None,
        summary: str | None = None,
        tag: str | None = None,
        raw_error: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """Finish the run and move the task together; skip if a person took over meanwhile."""
        updated = self.db.settle_run(
            run.run_id,
            task_id=task.id,
            to_status=to_status,
            run_status=run_status,
            verdict=verdict,
            summary=summary,
            mast_failure_tag=tag,
            raw_error=raw_error,
            **fields,
        )
        if updated is None:
            return {"task_id": task.id, "event": "superseded", "run_id": run.run_id}
        return {"task_id": task.id, "event": event}

    def _post_mr_note_safely(self, task: Task, project: dict[str, Any], mr_iid: int | None, body: str) -> None:
        """MR notes are a convenience copy; a GitLab hiccup must not stop the task."""
        if not mr_iid:
            return
        try:
            self.gitlab.post_mr_note(project["gitlab_host"], project["gitlab_project_id"], mr_iid, body)
        except Exception as exc:
            self.db.add_comment(
                task.id,
                "agent-swarm",
                "mr_note_failed",
                f"Không gửi được ghi chú lên MR !{mr_iid}: {str(exc)[:300]}",
            )

    def _handle_completed_run(
        self,
        task: Task,
        run: RunRecord,
        result: dict[str, Any],
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if not self.db.run_is_current(task.id, run.run_id):
            # A person stopped, retried or moved the task; this result no longer applies.
            self.db.finish_run(
                run.run_id,
                status="superseded",
                summary=result.get("summary"),
                mast_failure_tag="superseded_by_human",
            )
            return {"task_id": task.id, "event": "superseded", "run_id": run.run_id}

        tdir = self._task_artifacts_dir(task)
        tdir.mkdir(parents=True, exist_ok=True)

        if result.get("status") == "blocked":
            reason = result.get("summary") or f"Worker role {run.role} reported blocked."
            return self._settle(
                task,
                run,
                TaskStatus.BLOCKED,
                event="blocked",
                run_status="blocked",
                summary=reason,
                tag="worker_blocked",
                blocked_reason=reason,
            )
        if run.role == "researcher":
            return self._on_research_done(task, run, result, tdir)
        if run.role in ("planner", "solo_director"):
            return self._on_plan_done(task, run, result, tdir)
        if run.role in ("implementer", "ci_fixer"):
            return self._on_code_done(task, run, result, dry_run=dry_run)
        if run.role == "reviewer":
            return self._on_review_done(task, run, result, tdir, dry_run=dry_run)
        raise ValueError(f"Unhandled role completion: {run.role}")

    def _on_research_done(self, task: Task, run: RunRecord, result: dict[str, Any], tdir: Path) -> dict[str, Any]:
        research_md = result.get("research_markdown") or result.get("summary") or ""
        (tdir / "research.md").write_text(research_md, encoding="utf-8")
        return self._settle(
            task, run, TaskStatus.PLANNING, event="research_completed", summary=result.get("summary")
        )

    def _on_plan_done(self, task: Task, run: RunRecord, result: dict[str, Any], tdir: Path) -> dict[str, Any]:
        clarifications = [str(q) for q in (result.get("clarifications") or []) if str(q).strip()]
        spec_md = result.get("spec_markdown") or ""
        plan_md = result.get("plan_markdown") or ""
        spec_path = task.spec_path
        plan_path = task.plan_path
        if spec_md:
            sp = tdir / "spec.md"
            sp.write_text(spec_md, encoding="utf-8")
            spec_path = str(sp)
        if plan_md:
            pp = tdir / "plan.md"
            pp.write_text(plan_md, encoding="utf-8")
            plan_path = str(pp)

        if result.get("status") == "need_input" or clarifications:
            q_body = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(clarifications[:5]))
            if not q_body:
                q_body = result.get("summary") or "Planner requested clarification."
            ev = self._settle(
                task,
                run,
                TaskStatus.NEED_INPUT,
                event="need_input",
                verdict="need_input",
                summary=result.get("summary"),
                spec_path=spec_path,
                plan_path=plan_path,
            )
            if ev["event"] == "need_input":
                self.db.add_comment(task.id, run.role, "clarification_question", q_body)
            return ev

        # Unambiguous plan -> auto-proceed directly to in_progress (User Decision #3)
        return self._settle(
            task,
            run,
            TaskStatus.IN_PROGRESS,
            event="plan_ready_auto_proceed",
            verdict="ready",
            summary=result.get("summary"),
            spec_path=spec_path,
            plan_path=plan_path,
        )

    def _on_code_done(self, task: Task, run: RunRecord, result: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
        project = self.config.projects[task.project_slug]
        workflow = self.config.workflows[task.workflow_id]
        role = run.role

        self._phase(f"Đang kiểm tra guard cho {task.id} (repo Unity lớn có thể mất vài phút)")
        changed_files, diff_text, scan_root = self._collect_worktree_changes(task, project, result)
        guard = self._run_layer2a_guards(
            task=task,
            project=project,
            changed_files=changed_files,
            diff_text=diff_text,
            scan_root=scan_root,
            diff_only=True,
        )
        if not guard.passed and not dry_run:
            reverted = self._auto_revert_protected_files(task, project, guard, scan_root)
            if reverted:
                changed_files, diff_text, scan_root = self._collect_worktree_changes(task, project, result)
                guard = self._run_layer2a_guards(
                    task=task,
                    project=project,
                    changed_files=changed_files,
                    diff_text=diff_text,
                    scan_root=scan_root,
                    diff_only=True,
                )

        if not guard.passed:
            return self._on_guard_failed(task, run, guard, project, workflow)

        # Layer 2A guards passed -> create/update Draft MR and enter CI wait or review
        prefix = project.get("branch_prefix", "agent/")
        branch = make_branch_name(task, prefix)
        validate_branch_name(branch, prefix=prefix, protected_branches=project.get("protected_branches"))
        mr_iid = task.mr_iid
        mr_url = task.mr_url
        if not dry_run:
            self._phase(f"Đang tạo/cập nhật MR cho {task.id}")
            mr = self.gitlab.create_or_update_draft_mr(
                host=project["gitlab_host"],
                project_id=project["gitlab_project_id"],
                source_branch=branch,
                target_branch=task.base_branch,
                title=f"Draft: [{task.id}] {task.title}",
                description=(
                    f"Automated Draft MR for **{task.id}** (`{task.workflow_id}`).\n\n"
                    f"### Summary\n{result.get('summary') or task.title}\n"
                ),
                branch_prefix=prefix,
                protected_branches=project.get("protected_branches"),
            )
            mr_iid = mr.get("iid", mr_iid)
            mr_url = mr.get("web_url", mr_url)
            if mr_url and task.worktree_selector:
                try:
                    self.orca.attach_mr_reference(task.worktree_selector, mr_url)
                except Exception:
                    pass

        impl_provider = task.implementer_provider
        if role == "implementer" or not impl_provider:
            impl_provider = run.provider

        common = {
            "branch_name": branch,
            "mr_iid": mr_iid,
            "mr_url": mr_url,
            "implementer_provider": impl_provider,
        }
        if project.get("ci_mode", "mr_pipeline") in ("branch_only", "none"):
            ev = self._settle(
                task,
                run,
                TaskStatus.AI_CROSS_REVIEW,
                event="draft_mr_ready_for_review_no_mr_ci",
                verdict="passed_guards",
                summary=result.get("summary"),
                last_pipeline_status="skipped_branch_policy",
                **common,
            )
        else:
            ev = self._settle(
                task,
                run,
                TaskStatus.CI_RUNNING,
                event="draft_mr_ci_running",
                verdict="passed_guards",
                summary=result.get("summary"),
                last_pipeline_status=AWAITING_PIPELINE,
                **common,
            )
        if ev["event"] != "superseded":
            ev.update({"mr_iid": mr_iid, "mr_url": mr_url})
        return ev

    def _on_guard_failed(
        self,
        task: Task,
        run: RunRecord,
        guard: GuardResult,
        project: dict[str, Any],
        workflow: dict[str, Any],
    ) -> dict[str, Any]:
        err_msg = guard.format_summary()
        role = run.role
        new_impl_iters = task.implement_iterations + (1 if role == "implementer" else 0)
        max_impl = int(workflow.get("max_implement_iterations", 5))
        max_ci = int(workflow.get("max_ci_fix_attempts", 4))

        # The same guard error twice in a row will not fix itself: stop and ask the
        # person instead of burning more agent runs on it (seen: 6 retries on one file).
        previous = [
            r for r in self.db.list_runs(task.id) if r.run_id != run.run_id and r.role == role
        ]
        repeated = bool(previous) and previous[-1].status == "guard_failed" and previous[-1].summary == err_msg

        guard_args = {
            "run_status": "guard_failed",
            "verdict": "guard_failed",
            "summary": err_msg,
            "tag": "verification_guard_failed",
        }
        if repeated:
            ev = self._settle(
                task,
                run,
                TaskStatus.BLOCKED,
                event="blocked_guard_repeated",
                implement_iterations=new_impl_iters,
                blocked_reason=f"Layer 2A guard failed twice with the same errors: {err_msg}",
                **guard_args,
            )
        elif role == "implementer" and new_impl_iters >= max_impl:
            ev = self._settle(
                task,
                run,
                TaskStatus.BLOCKED,
                event="blocked_guard_limit",
                implement_iterations=new_impl_iters,
                blocked_reason=f"Layer 2A guard failed after {new_impl_iters} iterations: {err_msg}",
                **guard_args,
            )
        elif role == "ci_fixer" and task.ci_fix_attempts >= max_ci:
            ev = self._settle(
                task,
                run,
                TaskStatus.BLOCKED,
                event="blocked_guard_limit",
                blocked_reason=f"Layer 2A guard failed at max CI attempts ({max_ci}): {err_msg}",
                **guard_args,
            )
        else:
            ev = self._settle(
                task,
                run,
                TaskStatus.IN_PROGRESS,
                event="guard_failed_retry",
                implement_iterations=new_impl_iters,
                **guard_args,
            )
            if ev["event"] != "superseded":
                ev["errors"] = err_msg
        if ev["event"] != "superseded":
            guard_author = "unity_guard" if infer_project_type(project) == "unity" else "repo_guard"
            self.db.add_comment(task.id, guard_author, "guard_failure", err_msg)
        return ev

    def _on_review_done(
        self, task: Task, run: RunRecord, result: dict[str, Any], tdir: Path, *, dry_run: bool
    ) -> dict[str, Any]:
        project = self.config.projects[task.project_slug]
        workflow = self.config.workflows[task.workflow_id]
        verdict = str(result.get("verdict") or "").upper()
        (tdir / "review.md").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

        if verdict != "APPROVE":
            blocking = result.get("blocking_issues") or []
            fb_lines = [result.get("summary") or "Cross-vendor reviewer requested changes."]
            fb_lines.extend(f"- {issue}" for issue in blocking)
            fb_body = "\n".join(fb_lines)

            new_rounds = task.review_rounds + 1
            max_rev = int(workflow.get("max_review_rounds", 2))
            if new_rounds >= max_rev:
                ev = self._settle(
                    task,
                    run,
                    TaskStatus.BLOCKED,
                    event="blocked_review_limit",
                    verdict="REQUEST_CHANGES",
                    summary=result.get("summary"),
                    reviewer_provider=run.provider,
                    review_rounds=new_rounds,
                    blocked_reason=f"Reached max cross-vendor review rounds ({new_rounds}/{max_rev}).",
                )
            else:
                ev = self._settle(
                    task,
                    run,
                    TaskStatus.IN_PROGRESS,
                    event="review_request_changes",
                    verdict="REQUEST_CHANGES",
                    summary=result.get("summary"),
                    reviewer_provider=run.provider,
                    review_rounds=new_rounds,
                    last_pipeline_status=None,
                )
            if ev["event"] != "superseded":
                self.db.add_comment(task.id, f"reviewer:{run.provider}", "review_feedback", fb_body)
                if not dry_run:
                    self._post_mr_note_safely(
                        task,
                        project,
                        task.mr_iid,
                        f"[Agent Swarm] Cross-Vendor Review (`{run.provider}`): **REQUEST_CHANGES**\n\n{fb_body}",
                    )
            return ev

        # APPROVE -> build Executive Review Packet and stop at ready_for_human
        self._phase(f"Đang kiểm tra guard cuối cho {task.id}")
        changed_files, diff_text, scan_root = self._collect_worktree_changes(task, project, result)
        guard = self._run_layer2a_guards(
            task=task,
            project=project,
            changed_files=changed_files,
            diff_text=diff_text,
            scan_root=scan_root,
            diff_only=True,
        )
        packet_task = Task(**{**task.__dict__, "reviewer_provider": run.provider})
        packet = build_executive_review_packet(
            task=packet_task,
            project=project,
            review_result=result,
            guard_result=guard,
            runs=self.db.list_runs(task.id),
        )
        (tdir / "review_packet.md").write_text(packet, encoding="utf-8")
        ev = self._settle(
            task,
            run,
            TaskStatus.READY_FOR_HUMAN,
            event="ready_for_human",
            verdict="APPROVE",
            summary=result.get("summary"),
            reviewer_provider=run.provider,
            review_packet_md=packet,
        )
        if ev["event"] != "superseded" and not dry_run:
            self._post_mr_note_safely(
                task, project, task.mr_iid, f"[Agent Swarm] Ready for Human Final Review\n\n{packet}"
            )
        return ev

    # ------------------------------------------------------------------
    # GitLab polling
    # ------------------------------------------------------------------

    def _poll_gitlab_states(self) -> list[dict[str, Any]]:
        """0-token GitLab polling for CI_RUNNING and READY_FOR_HUMAN tasks.

        Each task is polled on its own: one failing GitLab call must not stop the
        rest of the tick (dispatching other work).
        """
        events: list[dict[str, Any]] = []
        for task in self.db.list_tasks(status=TaskStatus.CI_RUNNING.value):
            if not task.mr_iid:
                continue
            try:
                ev = self._poll_ci(task)
            except Exception as exc:
                ev = {"task_id": task.id, "event": "poll_error", "detail": str(exc)[:300]}
            if ev:
                events.append(ev)

        for task in self.db.list_tasks(status=TaskStatus.READY_FOR_HUMAN.value):
            if not task.mr_iid:
                continue
            project = self.config.projects.get(task.project_slug)
            if not project:
                continue
            try:
                mr = self.gitlab.get_mr_status(project["gitlab_host"], project["gitlab_project_id"], task.mr_iid)
            except Exception as exc:
                events.append({"task_id": task.id, "event": "poll_error", "detail": str(exc)[:300]})
                continue
            if mr.get("state") == "merged":
                # The person merged on GitLab: same next step as a merge from Agent Swarm.
                after_merge(self.db, self.config, task, merge_sha=merge_sha_from_mr(mr))
                events.append({"task_id": task.id, "event": "human_merged_done", "mr_iid": task.mr_iid})
        return events

    def _poll_ci(self, task: Task) -> dict[str, Any] | None:
        project = self.config.projects.get(task.project_slug)
        workflow = self.config.workflows.get(task.workflow_id)
        if not project or not workflow:
            return None
        host = project["gitlab_host"]
        pid = project["gitlab_project_id"]

        ci = self.gitlab.get_latest_pipeline_for_mr(host, pid, task.mr_iid)
        if (
            ci.pipeline_id is not None
            and task.last_pipeline_id is not None
            and ci.pipeline_id == task.last_pipeline_id
            and task.last_pipeline_status == AWAITING_PIPELINE
            and ci.status in ("failed", "success")
        ):
            # Still the pipeline of the previous commit; wait for the new one.
            return None
        if ci.status == "success":
            self.db.transition_task(
                task.id,
                TaskStatus.AI_CROSS_REVIEW,
                last_pipeline_id=ci.pipeline_id,
                last_pipeline_status="success",
            )
            return {"task_id": task.id, "event": "ci_passed", "pipeline_id": ci.pipeline_id}
        if ci.status == "failed":
            raw_trace = ""
            if ci.pipeline_id is not None:
                raw_trace = self.gitlab.get_failed_job_traces(host, pid, ci.pipeline_id)
            extracted = extract_ci_errors(raw_trace)
            tdir = self._task_artifacts_dir(task)
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "ci_errors.txt").write_text(extracted.summary_text, encoding="utf-8")

            new_history = [*task.error_hash_history, extracted.error_signature_hash]
            cycle = detect_error_cycle(new_history)
            max_ci = int(workflow.get("max_ci_fix_attempts", 4))
            ci_fields = {
                "last_pipeline_id": ci.pipeline_id,
                "last_pipeline_status": "failed",
                "error_hash_history": new_history,
            }
            if cycle:
                reason = (
                    f"Circuit breaker triggered ({cycle}): CI failed repeatedly with "
                    f"signature `{extracted.error_signature_hash}`."
                )
                self.db.add_comment(task.id, "circuit_breaker", "ci_cycle", reason)
                self.db.transition_task(task.id, TaskStatus.BLOCKED, blocked_reason=reason, **ci_fields)
                return {"task_id": task.id, "event": "blocked_ci_cycle", "code": cycle}
            if task.ci_fix_attempts >= max_ci:
                reason = f"Reached max CI fix attempts ({task.ci_fix_attempts}/{max_ci})."
                self.db.add_comment(task.id, "circuit_breaker", "max_ci_fix_attempts", reason)
                self.db.transition_task(task.id, TaskStatus.BLOCKED, blocked_reason=reason, **ci_fields)
                return {"task_id": task.id, "event": "blocked_max_ci"}
            self.db.add_comment(
                task.id,
                "gitlab_ci",
                "ci_failure",
                f"Pipeline #{ci.pipeline_id} failed (hash={extracted.error_signature_hash}).\n"
                f"Extracted errors ({extracted.extracted_line_count}/{extracted.total_raw_lines} lines):\n"
                f"```\n{extracted.summary_text}\n```",
            )
            self.db.transition_task(task.id, TaskStatus.IN_PROGRESS, **ci_fields)
            return {
                "task_id": task.id,
                "event": "ci_failed_queued_fixer",
                "pipeline_id": ci.pipeline_id,
                "hash": extracted.error_signature_hash,
            }
        if ci.pipeline_id != task.last_pipeline_id or ci.status != task.last_pipeline_status:
            # Keep AWAITING_PIPELINE until a new pipeline shows up, so an old
            # finished pipeline is never mistaken for the result of the latest commit.
            if not (task.last_pipeline_status == AWAITING_PIPELINE and ci.pipeline_id == task.last_pipeline_id):
                self.db.update_task(task.id, last_pipeline_id=ci.pipeline_id, last_pipeline_status=ci.status)
        return None

    # ------------------------------------------------------------------
    # Tick
    # ------------------------------------------------------------------

    def tick(self, *, dry_run: bool = False, collect_only: bool = False) -> dict[str, Any]:
        """Execute one deterministic scheduler tick."""
        summary: dict[str, Any] = {
            "paused": False,
            "collected": [],
            "polled": [],
            "dispatched": [],
            "blocked": [],
            "skipped": [],
            "cleaned": [],
            "errors": [],
            "waiting": [],
        }
        now = datetime.now(timezone.utc)

        if self.db.is_paused():
            summary["paused"] = True
            if not dry_run and not collect_only:
                self._save_wait_reasons([], now)
            return summary

        if not dry_run:
            self._refresh_machine_health(now)

        # 1. Collect finished active runs & enforce wall-clock timeouts
        self._collect_runs(summary, now, dry_run=dry_run)
        if collect_only:
            return summary

        # 2. Poll GitLab CI & MR state (0-token)
        self._phase("Đang kiểm tra CI/MR trên GitLab")
        summary["polled"] = self._poll_gitlab_states()

        # 2b. Remove worktrees of finished tasks (background, non-blocking)
        if not dry_run:
            try:
                summary["cleaned"] = self._cleanup_done_worktrees(now)
            except Exception as exc:
                summary["errors"].append({"stage": "cleanup", "detail": str(exc)[:300]})

        # 3. Dispatch eligible queued tasks
        self._dispatch_queued(summary, now, dry_run=dry_run)

        if not dry_run:
            self._save_wait_reasons(summary["skipped"], now)
        return summary

    # -- collect ---------------------------------------------------------

    COLLECT_FAILURES_SETTING = "collect_failures"
    COLLECT_BACKOFF_MINUTES = (1, 3)  # waits after the 1st and 2nd failure; the 3rd blocks

    def _load_collect_failures(self) -> dict[str, Any]:
        return load_collect_failures(self.db)

    def _record_collect_failure(self, task: Task, run: RunRecord, exc: Exception, now: datetime) -> dict[str, Any]:
        failures = self._load_collect_failures()
        entry = failures.get(run.run_id) or {"count": 0}
        count = int(entry.get("count") or 0) + 1
        detail = f"{type(exc).__name__}: {exc}"[:500]
        if count > len(self.COLLECT_BACKOFF_MINUTES):
            failures.pop(run.run_id, None)
            self.db.set_setting(self.COLLECT_FAILURES_SETTING, json.dumps(failures, ensure_ascii=False))
            reason = f"Agent Swarm could not handle the result of {run.role} after {count} tries: {detail}"
            self.db.settle_run(
                run.run_id,
                task_id=task.id,
                to_status=TaskStatus.BLOCKED,
                run_status="failed",
                mast_failure_tag="engine_error",
                raw_error=detail,
                blocked_reason=reason,
            )
            return {"task_id": task.id, "event": "blocked_engine_error", "detail": detail}
        failures[run.run_id] = {
            "count": count,
            "at": now.replace(microsecond=0).isoformat(),
            "retry_after_minutes": self.COLLECT_BACKOFF_MINUTES[count - 1],
            "detail": detail,
            "task_id": task.id,
        }
        self.db.set_setting(self.COLLECT_FAILURES_SETTING, json.dumps(failures, ensure_ascii=False))
        return {"task_id": task.id, "event": "collect_error", "detail": detail, "attempt": count}

    def _clear_collect_failure(self, run_id: str) -> None:
        failures = self._load_collect_failures()
        if failures.pop(run_id, None) is not None:
            self.db.set_setting(self.COLLECT_FAILURES_SETTING, json.dumps(failures, ensure_ascii=False))

    def _collect_runs(self, summary: dict[str, Any], now: datetime, *, dry_run: bool) -> None:
        failures = self._load_collect_failures()
        for run in self.db.get_active_runs():
            task = self.db.get_task(run.task_id)
            if not task:
                self.db.finish_run(run.run_id, status="orphan_task_missing")
                continue
            if collect_backoff_active(failures, run.run_id, now):
                continue
            try:
                self._collect_one(task, run, summary, now, dry_run=dry_run)
            except Exception as exc:
                if dry_run:
                    raise
                ev = self._record_collect_failure(task, run, exc, now)
                summary["errors"].append(ev)
                if ev["event"].startswith("blocked"):
                    summary["blocked"].append(ev)
                    self._close_run_terminal(run)
            else:
                if run.run_id in failures and not dry_run:
                    self._clear_collect_failure(run.run_id)

    def _collect_one(
        self, task: Task, run: RunRecord, summary: dict[str, Any], now: datetime, *, dry_run: bool
    ) -> None:
        workflow = self.config.workflows.get(task.workflow_id, {})
        timeout_mins, max_mins = run_time_limits(workflow)
        result_file = Path(run.result_path) if run.result_path else (self._run_dir(task, run.run_id) / "result.json")
        result = self.orca.read_result_file(result_file)

        if result is None and run.machine and not dry_run:
            offline_for = self._offline_seconds(run.machine, now)
            if offline_for is not None:
                # No timeout while the machine is away; ask the person after a while.
                if offline_for >= offline_grace_seconds(self.config.machines_raw):
                    self._settle_machine_offline(task, run, summary)
                else:
                    summary["waiting"].append(
                        {"task_id": task.id, "run_id": run.run_id, "machine_offline": run.machine}
                    )
                return

        if result is None and run.session_id and not dry_run:
            kind, value = self._session_outcome(task, run, result_file, now)
            if kind == "waiting":
                # The agent asks the person in its Orca chat; no timeout while it waits.
                summary["waiting"].append({"task_id": task.id, "run_id": run.run_id})
                return
            if kind == "closed":
                self._block_missing_result(task, run, summary)
                return
            if kind == "result":
                result = value
            run = self.db.get_run(run.run_id) or run  # paused_seconds may have grown

        if isinstance(result, dict):
            ev = self._handle_completed_run(task, run, result, dry_run=dry_run)
            if str(ev.get("event", "")).startswith("blocked"):
                summary["blocked"].append(ev)
            else:
                summary["collected"].append(ev)
            if not dry_run:
                # The agent wrote its result; close its terminal so the CLI
                # process does not linger and hold memory.
                self._close_run_terminal(run)
                if run.role in WRITER_ROLES:
                    self._drop_unity_bee(task)
            return

        timeout_kind = run_timeout_kind(run, timeout_mins, max_mins, now=now)
        if timeout_kind:
            if timeout_kind == "max":
                reason = (
                    f"Run {run.run_id} ({run.role}) was still running after the {max_mins}m "
                    "wall-clock hard limit (max_run_minutes)."
                )
            else:
                reason = (
                    f"Run {run.run_id} ({run.role}) exceeded {timeout_mins}m wall-clock timeout "
                    "and Orca no longer reports the agent as working."
                )
            ev = self._settle(
                task,
                run,
                TaskStatus.BLOCKED,
                event="blocked",
                run_status="timeout",
                tag="wall_clock_timeout",
                raw_error=reason,
                blocked_reason=reason,
            )
            if ev["event"] != "superseded":
                summary["blocked"].append({"task_id": task.id, "code": "wall_clock_timeout"})
            if not dry_run:
                self._close_run_terminal(run)

    # A freshly launched agent may report an idle state before its first turn starts.
    SESSION_START_GRACE_SECONDS = 45

    def _session_outcome(
        self, task: Task, run: RunRecord, result_file: Path, now: datetime
    ) -> tuple[str, Any]:
        """Classify the live Orca session of a run that has no result file yet.

        Returns ("working", None), ("unknown", None), ("waiting", message),
        ("result", dict) or ("closed", None). Records waiting state on the run.
        """
        try:
            st = self.orca.session_state(run.session_id)
        except Exception:
            # Orca unreachable or an old bridge: keep a waiting run waiting.
            return ("waiting", run.waiting_message) if run.waiting_since else ("unknown", None)

        if st.get("present") is False:
            result = self.orca.read_result_file(result_file)
            return ("result", result) if result is not None else ("closed", None)

        state = str(st.get("state") or "")
        if state in ("", "working"):
            if state == "working":
                if run.waiting_since:
                    self.db.clear_run_waiting(run.run_id, waited_seconds=_seconds_since(run.waiting_since, now))
                self.db.mark_run_working(run.run_id, at=now.isoformat())
            return ("working", None) if state else ("unknown", None)

        # The turn ended (done/idle/waiting for a permission menu) without a result file:
        # the agent is waiting for the person in its chat.
        if _seconds_since(run.started_at, now) < self.SESSION_START_GRACE_SECONDS:
            return ("unknown", None)
        result = self.orca.read_result_file(result_file)
        if result is not None:
            return ("result", result)
        preview = str(st.get("last_message") or "")
        message = run.waiting_message
        if not run.waiting_since or (preview and not (message or "").startswith(preview[:80])):
            message = preview or None
            if st.get("orca_session_id"):
                try:
                    message = self.orca.last_assistant_message(st["orca_session_id"]) or message
                except Exception:
                    pass
            if message:
                fenced = self.orca.read_result_file(result_file, fallback_text=message)
                if fenced is not None:
                    return ("result", fenced)
            self.db.set_run_waiting(
                run.run_id, since=run.waiting_since or now.isoformat(), message=(message or "")[:6000] or None
            )
        return ("waiting", message)

    def watch_sessions(self) -> bool:
        """Refresh the waiting state of every active run's Orca session.

        Cheap enough to call every few seconds. Returns True when a collect tick
        should run (a session ended or a result can be read).
        """
        now = datetime.now(timezone.utc)
        failures = self._load_collect_failures()
        need_collect = False
        offline = self._offline_state()
        for run in self.db.get_active_runs():
            if not run.session_id or collect_backoff_active(failures, run.run_id, now):
                continue
            if run.machine and run.machine in offline:
                continue  # Orca calls to an offline worker only wait for a timeout
            task = self.db.get_task(run.task_id)
            if not task:
                continue
            result_file = Path(run.result_path) if run.result_path else (self._run_dir(task, run.run_id) / "result.json")
            if result_file.exists():
                need_collect = True
                continue
            kind, _ = self._session_outcome(task, run, result_file, now)
            if kind in ("result", "closed"):
                need_collect = True
        return need_collect

    def _block_missing_result(self, task: Task, run: RunRecord, summary: dict[str, Any]) -> None:
        reason = f"Agent session {run.session_id} finished without writing result.json."
        ev = self._settle(
            task,
            run,
            TaskStatus.BLOCKED,
            event="blocked",
            run_status="failed",
            tag="missing_result_output",
            raw_error=reason,
            blocked_reason=reason,
        )
        if ev["event"] != "superseded":
            summary["blocked"].append({"task_id": task.id, "code": "missing_result_output"})

    # -- dispatch --------------------------------------------------------

    def _dispatch_queued(self, summary: dict[str, Any], now: datetime, *, dry_run: bool) -> None:
        max_workers = self.db.get_max_concurrent_workers()
        # Count active code-writing runs per project. Each run has its own worktree,
        # so a project may allow several writers via `max_parallel_writers`.
        active_writers: Counter[str] = Counter()
        for ar in self.db.get_active_runs():
            atask = self.db.get_task(ar.task_id)
            if atask and ar.role in ("implementer", "ci_fixer"):
                active_writers[atask.project_slug] += 1

        candidate_statuses = (
            TaskStatus.CHANGES_REQUESTED.value,
            TaskStatus.TODO.value,
            TaskStatus.PLANNING.value,
            TaskStatus.IN_PROGRESS.value,
            TaskStatus.AI_CROSS_REVIEW.value,
        )
        candidates: list[Task] = []
        for st in candidate_statuses:
            candidates.extend(self.db.list_tasks(status=st))
        candidates.sort(key=lambda t: (-t.priority, t.created_at))

        for idx, task in enumerate(candidates):
            if task.active_run_id:
                continue
            try:
                stop = self._dispatch_one(
                    task,
                    summary,
                    now,
                    dry_run=dry_run,
                    max_workers=max_workers,
                    active_writers=active_writers,
                )
            except Exception as exc:
                if dry_run:
                    raise
                # One task's failure must not stop the others from being dispatched.
                summary["errors"].append({"task_id": task.id, "stage": "dispatch", "detail": str(exc)[:400]})
                summary["skipped"].append(
                    {"task_id": task.id, "reason": "dispatch_error", "detail": str(exc)[:400]}
                )
                continue
            if stop:
                for rest in candidates[idx + 1 :]:
                    if not rest.active_run_id:
                        summary["skipped"].append(
                            {"task_id": rest.id, "reason": stop["reason"], "detail": stop.get("detail")}
                        )
                break

    def _low_disk_message(self, project: dict[str, Any], task: Task) -> str | None:
        """Refuse to start an agent when its drive (or the temp drive) is almost full."""
        try:
            min_gb = float(project.get("min_free_disk_gb") or self.db.get_setting("min_free_disk_gb") or 5)
        except (TypeError, ValueError):
            min_gb = 5.0
        if min_gb <= 0:
            return None
        paths = [p for p in (task.worktree_path, project.get("local_path"), tempfile.gettempdir()) if p]
        seen: set[str] = set()
        for raw in paths:
            path = Path(raw)
            while not path.exists() and path.parent != path:
                path = path.parent
            anchor = path.anchor or str(path)
            if anchor in seen:
                continue
            seen.add(anchor)
            try:
                free_gb = shutil.disk_usage(path).free / (1024**3)
            except OSError:
                continue
            if free_gb < min_gb:
                return f"Ổ {anchor} chỉ còn {free_gb:.1f} GB trống (cần ít nhất {min_gb:g} GB)."
        return None

    def _dispatch_one(
        self,
        task: Task,
        summary: dict[str, Any],
        now: datetime,
        *,
        dry_run: bool,
        max_workers: int,
        active_writers: Counter[str],
    ) -> dict[str, Any] | None:
        """Try to launch the next role of one task. Returns a skip entry when no
        later candidate can run either (global cap), else None."""
        unmet_deps = self.db.get_unmet_dependencies(task)
        if unmet_deps:
            summary["skipped"].append(
                {
                    "task_id": task.id,
                    "reason": "waiting_for_dependencies",
                    "waiting_on": [d.id for d in unmet_deps],
                }
            )
            return None
        project = self.config.projects.get(task.project_slug)
        workflow = self.config.workflows.get(task.workflow_id)
        if not project or not workflow:
            self.db.transition_task(
                task.id,
                TaskStatus.BLOCKED,
                blocked_reason=f"Unknown project {task.project_slug!r} or workflow {task.workflow_id!r}",
            )
            summary["blocked"].append({"task_id": task.id, "code": "invalid_config"})
            return None

        target_status, role_id = self._next_role_for_task(task, workflow)

        writer_limit = _max_parallel_writers(project)
        if role_id in ("implementer", "ci_fixer") and active_writers[task.project_slug] >= writer_limit:
            summary["skipped"].append(
                {
                    "task_id": task.id,
                    "reason": "project_write_lock",
                    "role": role_id,
                    "detail": f"({active_writers[task.project_slug]}/{writer_limit})",
                }
            )
            return None

        picked = self._pick_machine(task, role_id, summary, now)
        if picked is None:
            return None
        machine, resolved = picked
        environment = machine.environment
        multi = self._multi_machine()

        decision = evaluate_circuit_breaker(
            task=task,
            next_role=role_id,
            workflow=workflow,
            paused=False,
            global_active_runs=self.db.count_active_runs(),
            max_concurrent_workers=max_workers,
            provider_active_runs=self.db.count_active_runs(resolved.provider_id),
            provider_max_concurrent=resolved.max_concurrent,
            now=now,
        )
        if not decision.allowed:
            if decision.should_block:
                self.db.transition_task(task.id, TaskStatus.BLOCKED, blocked_reason=decision.reason)
                summary["blocked"].append({"task_id": task.id, "code": decision.code})
                return None
            entry = {"task_id": task.id, "reason": decision.code, "role": role_id, "detail": decision.reason}
            summary["skipped"].append(entry)
            if decision.code == "global_concurrency_cap":
                return entry
            return None

        if not dry_run and machine.is_local:
            low_disk = self._low_disk_message(project, task)
            if low_disk:
                summary["skipped"].append(
                    {"task_id": task.id, "reason": "low_disk", "role": role_id, "detail": low_disk}
                )
                return None

        # Prepare branch + worktree selector
        branch_name = task.branch_name
        worktree_selector = task.worktree_selector
        worktree_path = task.worktree_path
        if environment and not dry_run and not agent_api_settings(self.config.machines_raw)["url"]:
            summary["skipped"].append(
                {
                    "task_id": task.id,
                    "reason": "agent_api_url_missing",
                    "role": role_id,
                    "detail": "Chưa đặt agent_api.url trong config/machines.yaml.",
                }
            )
            return None
        if role_id in WORKTREE_ROLES:
            branch_name = make_branch_name(task, project.get("branch_prefix", "agent/"))
            validate_branch_name(
                branch_name,
                prefix=project.get("branch_prefix", "agent/"),
                protected_branches=project.get("protected_branches"),
            )
            if (not worktree_selector) or worktree_selector == f"path:{project['local_path']}":
                wt_info = self._prepare_worktree(
                    task, project, role_id, branch_name, summary, dry_run=dry_run, machine=machine
                )
                if wt_info is None:
                    return None
                worktree_selector = wt_info["worktree_selector"]
                worktree_path = wt_info.get("worktree_path") or worktree_path
                branch_name = wt_info.get("branch_name") or branch_name
            launch_worktree_selector = worktree_selector
        else:
            launch_worktree_selector = worktree_selector or f"path:{project['local_path']}"

        run_id = f"{task.id}-{role_id}-{uuid.uuid4().hex[:8]}"
        run_dir = self._run_dir(task, run_id)
        prompt_task = Task(**{**task.__dict__, "branch_name": branch_name})
        extra_sections = self._extra_prompt_sections(task, role_id, workflow)
        compose_kwargs: dict[str, Any] = {}
        launch_kwargs: dict[str, Any] = {}
        if environment and not dry_run:
            # The agent runs on a worker: it fetches this prompt and uploads its
            # result over HTTP with a token made for this run only.
            api_url = run_api_url(agent_api_settings(self.config.machines_raw)["url"], run_id)
            launch_kwargs["remote_api"] = {"url": api_url, "token": issue_token(run_dir)}
            compose_kwargs["agent_result_path"] = REMOTE_RESULT_PATH
            extra_sections["Delivering Your Result (worker machine)"] = remote_result_section(
                launch_kwargs["remote_api"]
            )
        prompt_file, result_file = self.orca.compose_prompt(
            task=prompt_task,
            project=project,
            resolved_role=resolved,
            run_dir=run_dir,
            comments=self.db.list_comments(task.id),
            extra_sections=extra_sections,
            **compose_kwargs,
        )

        if dry_run:
            launch = self.orca.launch_role_agent(
                worktree_selector=launch_worktree_selector,
                resolved_role=resolved,
                prompt_file=prompt_file,
                result_file=result_file,
                dry_run=True,
            )
            summary["dispatched"].append(
                {
                    "task_id": task.id,
                    "role": role_id,
                    "provider": resolved.provider_id,
                    "target_status": target_status,
                    "worktree_selector": launch_worktree_selector,
                    "dry_run": True,
                    "argv": launch["argv"],
                    "prompt_file": str(prompt_file),
                }
            )
            return None

        if role_id in WORKTREE_ROLES:
            problem = self._prepare_workspace(task, project, machine, launch_worktree_selector, worktree_path, branch_name)
            if problem:
                summary["skipped"].append(
                    {"task_id": task.id, "reason": "prepare_failed", "role": role_id, "detail": problem}
                )
                return None

        # Record the run before launching: if the launch call times out after Orca
        # already started the agent, its result.json is still collected and no
        # second agent is launched for the same step.
        self.db.create_run(
            run_id=run_id,
            task_id=task.id,
            role=role_id,
            provider=resolved.provider_id,
            orca_agent=resolved.orca_agent,
            model=resolved.model,
            effort=resolved.effort,
            status="running",
            session_id=None,
            prompt_path=str(prompt_file),
            result_path=str(result_file),
            machine=machine.name if multi else None,
        )
        extra_updates: dict[str, Any] = {
            "branch_name": branch_name,
            "worktree_selector": worktree_selector,
            "worktree_path": worktree_path,
            "active_run_id": run_id,
            "active_session_id": None,
            "active_role": role_id,
            "active_started_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        }
        if role_id in WORKTREE_ROLES and multi:
            extra_updates["machine"] = machine.name
        if role_id == "ci_fixer":
            extra_updates["ci_fix_attempts"] = task.ci_fix_attempts + 1
        elif role_id == "implementer" and not task.implementer_provider:
            extra_updates["implementer_provider"] = resolved.provider_id
        self.db.transition_task(task.id, target_status, **extra_updates)
        if role_id in ("implementer", "ci_fixer"):
            active_writers[task.project_slug] += 1

        self._phase(f"Đang khởi chạy {role_id} cho {task.id}")
        try:
            launch = self.orca.launch_role_agent(
                worktree_selector=launch_worktree_selector,
                resolved_role=resolved,
                prompt_file=prompt_file,
                result_file=result_file,
                dry_run=False,
                **launch_kwargs,
            )
        except Exception as exc:
            return self._on_launch_failed(task, run_id, role_id, exc, summary)

        session_id = launch.get("session_id")
        self.db.set_run_session(run_id, session_id)
        self.db.update_task(task.id, active_session_id=session_id)
        summary["dispatched"].append(
            {
                "task_id": task.id,
                "run_id": run_id,
                "role": role_id,
                "provider": resolved.provider_id,
                "session_id": session_id,
                "target_status": target_status,
            }
        )
        return None

    MAX_LAUNCH_FAILURES = 3

    def _on_launch_failed(
        self, task: Task, run_id: str, role_id: str, exc: Exception, summary: dict[str, Any]
    ) -> None:
        detail = f"{type(exc).__name__}: {exc}"[:400]
        if isinstance(exc, subprocess.TimeoutExpired) or "runtime_timeout" in str(exc).lower():
            # Orca may still have started the agent: keep the run; its result or the
            # wall-clock timeout settles it.
            self.db.add_comment(
                task.id,
                "agent-swarm",
                "launch_uncertain",
                f"Orca phản hồi chậm khi khởi chạy {role_id}; Agent Swarm vẫn chờ kết quả của lượt này. ({detail})",
            )
            summary["dispatched"].append(
                {"task_id": task.id, "run_id": run_id, "role": role_id, "session_id": None, "uncertain": True}
            )
            return None

        recent = [r for r in self.db.list_runs(task.id) if r.run_id != run_id]
        streak = 1
        for r in reversed(recent):
            if r.mast_failure_tag != "launch_failed":
                break
            streak += 1
        if streak >= self.MAX_LAUNCH_FAILURES:
            self.db.settle_run(
                run_id,
                task_id=task.id,
                to_status=TaskStatus.BLOCKED,
                run_status="failed",
                mast_failure_tag="launch_failed",
                raw_error=detail,
                blocked_reason=f"Could not launch {role_id} {streak} times in a row: {detail}",
            )
            summary["blocked"].append({"task_id": task.id, "code": "launch_failed", "detail": detail})
            return None
        # Put the task back where it was so a later tick tries again.
        self.db.settle_run(
            run_id,
            task_id=task.id,
            to_status=task.status,
            run_status="failed",
            mast_failure_tag="launch_failed",
            raw_error=detail,
        )
        summary["skipped"].append({"task_id": task.id, "reason": "launch_error", "role": role_id, "detail": detail})
        return None

    def _resolve_with_capacity(
        self, task: Task, role_id: str, summary: dict[str, Any], machine: Machine | None = None
    ):
        """Resolve the role, falling back over providers that are at their concurrency cap.

        With a machine, providers whose agent CLI is not installed there are skipped.
        """
        missing = {
            pid
            for pid, prov in self.config.providers.items()
            if machine is not None and not machine.has_agent(prov.get("orca_agent"))
        }
        excluded: set[str] = set(missing)
        while True:
            try:
                cand_role = resolve_role(
                    self.config,
                    role_id,
                    workflow_id=task.workflow_id,
                    card_overrides=task.role_overrides,
                    implementer_provider=task.implementer_provider,
                    excluded_providers=excluded,
                )
            except ConfigError as exc:
                if excluded - missing:
                    summary["skipped"].append(
                        {
                            "task_id": task.id,
                            "reason": "provider_concurrency_cap",
                            "role": role_id,
                            "providers": sorted(excluded - missing),
                        }
                    )
                    return None
                if missing:
                    summary["skipped"].append(
                        {
                            "task_id": task.id,
                            "reason": "no_agent_on_machine",
                            "role": role_id,
                            "machine": machine.name if machine else None,
                            "detail": f"{machine.display_name if machine else ''}: {exc}"[:300],
                        }
                    )
                    return None
                self.db.transition_task(task.id, TaskStatus.BLOCKED, blocked_reason=f"Role resolution error: {exc}")
                summary["blocked"].append({"task_id": task.id, "code": "role_resolution_error"})
                return None
            if self.db.count_active_runs(cand_role.provider_id) < cand_role.max_concurrent:
                return cand_role
            excluded.add(cand_role.provider_id)

    def _prepare_worktree(
        self,
        task: Task,
        project: dict[str, Any],
        role_id: str,
        branch_name: str,
        summary: dict[str, Any],
        *,
        dry_run: bool,
        machine: Machine | None = None,
    ) -> dict[str, Any] | None:
        """Get (or start creating) the task's isolated worktree. None = not ready yet."""
        environment = machine.environment if machine else None
        if environment:
            repo_id = machine.repos.get(task.project_slug) if machine else None
            if not repo_id:
                try:
                    repo_id = self.orca.find_repo_id(
                        environment, f"{project.get('gitlab_host', '')}/{project.get('gitlab_path', '')}"
                    )
                except Exception as exc:
                    summary["skipped"].append(
                        {"task_id": task.id, "reason": "worktree_error", "role": role_id, "detail": str(exc)[:400]}
                    )
                    return None
            if not repo_id:
                summary["skipped"].append(
                    {
                        "task_id": task.id,
                        "reason": "repo_missing_on_machine",
                        "role": role_id,
                        "machine": machine.name if machine else None,
                        "detail": f"{machine.display_name if machine else environment} chưa clone "
                        f"{project.get('gitlab_path') or task.project_slug}.",
                    }
                )
                return None
        else:
            repo_id = project["orca_repo_id"]
            if not dry_run:
                refresh_base_branch(Path(project["local_path"]), task.base_branch)
        wt_kwargs: dict[str, Any] = {
            "repo_id": repo_id,
            "branch_name": branch_name,
            "base_branch": task.base_branch,
            "task_name": f"{task.id.lower()}-{_slugify(task.title, 20)}",
        }
        if environment:
            wt_kwargs["environment"] = environment
        start_or_poll = getattr(self.orca, "start_or_poll_worktree", None)
        try:
            if dry_run or start_or_poll is None:
                wt_info = self.orca.ensure_worktree(**wt_kwargs, dry_run=dry_run)
            else:
                self._phase(f"Đang kiểm tra worktree cho {task.id}")
                wt_info = start_or_poll(**wt_kwargs)
        except Exception as exc:
            summary["skipped"].append(
                {"task_id": task.id, "reason": "worktree_error", "role": role_id, "detail": str(exc)[:400]}
            )
            return None
        if wt_info.get("status") == "pending":
            # Checkout still running in the background; a later tick launches it.
            summary["skipped"].append(
                {
                    "task_id": task.id,
                    "reason": "creating_worktree",
                    "role": role_id,
                    "elapsed_seconds": wt_info.get("elapsed_seconds", 0),
                }
            )
            return None
        return wt_info

    def _extra_prompt_sections(self, task: Task, role_id: str, workflow: dict[str, Any]) -> dict[str, str]:
        extra_sections: dict[str, str] = {}
        dep_ctx = self._build_dependency_context(task)
        if dep_ctx:
            extra_sections["Upstream Completed Dependencies"] = dep_ctx
        if task.allowed_protected_paths:
            extra_sections["Authorized Protected Paths"] = (
                "The human owner explicitly authorized this task to modify these "
                "protected paths (repo-relative). Edit them only as the plan requires; "
                "all other protected paths stay off-limits.\n"
                + "\n".join(f"- `{p}`" for p in task.allowed_protected_paths)
            )
        tdir = self._task_artifacts_dir(task)
        if (tdir / "research.md").exists():
            extra_sections["Research Brief"] = (tdir / "research.md").read_text(encoding="utf-8")
        if role_id == "ci_fixer" and (tdir / "ci_errors.txt").exists():
            extra_sections["Filtered GitLab CI Errors"] = (tdir / "ci_errors.txt").read_text(encoding="utf-8")
        if role_id == "reviewer":
            extra_sections["Review Round"] = review_round_instructions(task, workflow)
        if role_id == "implementer":
            failure = build_failure_section(self.db, task)
            if failure:
                extra_sections["Problem Found While Testing The Merged Feature"] = failure
        return extra_sections

    # -- machines --------------------------------------------------------

    MACHINE_OFFLINE_SETTING = "machine_offline_since"

    @property
    def machines(self) -> dict[str, Machine]:
        return getattr(self.config, "machines", None) or {LOCAL: Machine(name=LOCAL, display_name=LOCAL, environment=None)}

    def _multi_machine(self) -> bool:
        return has_workers(self.machines)

    def _offline_state(self) -> dict[str, str]:
        try:
            state = json.loads(self.db.get_setting(self.MACHINE_OFFLINE_SETTING) or "{}")
        except ValueError:
            state = {}
        return state if isinstance(state, dict) else {}

    def _refresh_machine_health(self, now: datetime) -> None:
        """Record when each worker went offline; give its runs back the lost time when it returns."""
        if not self._multi_machine():
            return
        checker = getattr(self.orca, "machine_online", None)
        if checker is None:
            return
        state = self._offline_state()
        before = dict(state)
        for machine in self.machines.values():
            if machine.is_local:
                continue
            try:
                online = bool(checker(machine.environment))
            except Exception:
                online = False
            if online and machine.name in state:
                gone = _seconds_since(state.pop(machine.name), now)
                for run in self.db.get_active_runs():
                    if run.machine == machine.name:
                        self.db.add_run_paused_seconds(run.run_id, gone)
            elif not online and machine.name not in state:
                state[machine.name] = now.replace(microsecond=0).isoformat()
        if state != before:
            self.db.set_setting(self.MACHINE_OFFLINE_SETTING, json.dumps(state, ensure_ascii=False))

    def _offline_seconds(self, machine_name: str | None, now: datetime) -> float | None:
        """How long a worker has been offline (None = online or this machine)."""
        if not machine_name or machine_name == LOCAL:
            return None
        since = self._offline_state().get(machine_name)
        return None if since is None else _seconds_since(since, now)

    def _selector_machine_offline(self, selector: str | None) -> bool:
        environment, _ = split_env(selector)
        if not environment:
            return False
        machine = next((m for m in self.machines.values() if m.environment == environment), None)
        return machine is not None and machine.name in self._offline_state()

    def _offline_reason(self, machine: Machine, now: datetime) -> str:
        minutes = int((self._offline_seconds(machine.name, now) or 0) // 60)
        return (
            f"machine_offline: {machine.display_name} ({machine.name}) mất kết nối khoảng {minutes} phút. "
            "Việc đã push lên GitLab vẫn còn; việc chưa push nằm trên máy đó."
        )

    def _settle_machine_offline(self, task: Task, run: RunRecord, summary: dict[str, Any]) -> None:
        machine = self.machines.get(run.machine or "") or Machine(name=run.machine or "?", display_name=run.machine or "?", environment=None)
        reason = self._offline_reason(machine, datetime.now(timezone.utc))
        ev = self._settle(
            task,
            run,
            TaskStatus.BLOCKED,
            event="blocked",
            run_status="failed",
            tag="machine_offline",
            raw_error=reason,
            blocked_reason=reason,
        )
        if ev["event"] != "superseded":
            summary["blocked"].append({"task_id": task.id, "code": "machine_offline", "machine": machine.name})

    def _machine_load(self) -> tuple[Counter[str], Counter[str]]:
        """(running agents, task worktrees) per machine."""
        running: Counter[str] = Counter()
        for run in self.db.get_active_runs():
            running[run.machine or LOCAL] += 1
        worktrees: Counter[str] = Counter()
        for t in self.db.list_tasks():
            if t.worktree_selector and not t.worktree_selector.startswith("path:"):
                worktrees[t.machine or LOCAL] += 1
        return running, worktrees

    def _pick_machine(
        self, task: Task, role_id: str, summary: dict[str, Any], now: datetime
    ) -> tuple[Machine, Any] | None:
        """The machine for this run and the role resolved for it, or None (reason recorded).

        Roles without a worktree run here. A task that already has a worktree stays
        on its machine; a new one goes to the worker with the most free slots.
        """
        machines = self.machines
        local = machines.get(LOCAL) or Machine(name=LOCAL, display_name=LOCAL, environment=None)
        if role_id not in WORKTREE_ROLES:
            resolved = self._resolve_with_capacity(task, role_id, summary, machine=local)
            return (local, resolved) if resolved else None

        running, worktrees = self._machine_load()
        bound: Machine | None = None
        if task.worktree_selector and not task.worktree_selector.startswith("path:"):
            bound = machines.get(task.machine or LOCAL)
            if bound is None:
                summary["skipped"].append(
                    {
                        "task_id": task.id,
                        "reason": "no_machine",
                        "role": role_id,
                        "detail": f"Máy {task.machine!r} của task không còn trong config/machines.yaml.",
                    }
                )
                return None
        if bound is not None:
            offline_for = self._offline_seconds(bound.name, now)
            if offline_for is not None:
                if offline_for >= offline_grace_seconds(self.config.machines_raw) and not task.active_run_id:
                    self.db.transition_task(task.id, TaskStatus.BLOCKED, blocked_reason=self._offline_reason(bound, now))
                    summary["blocked"].append({"task_id": task.id, "code": "machine_offline", "machine": bound.name})
                else:
                    summary["skipped"].append(
                        {
                            "task_id": task.id,
                            "reason": "machine_offline",
                            "role": role_id,
                            "machine": bound.name,
                            "detail": f"{bound.display_name} đang mất kết nối.",
                        }
                    )
                return None
            if bound.max_running is not None and running[bound.name] >= bound.max_running:
                summary["skipped"].append(
                    {
                        "task_id": task.id,
                        "reason": "machine_busy",
                        "role": role_id,
                        "machine": bound.name,
                        "detail": f"{bound.display_name} ({running[bound.name]}/{bound.max_running})",
                    }
                )
                return None
            resolved = self._resolve_with_capacity(task, role_id, summary, machine=bound)
            return (bound, resolved) if resolved else None

        offline = self._offline_state()
        candidates = [
            m
            for m in machines.values()
            if m.enabled
            and m.name not in offline
            and (m.max_worktrees is None or worktrees[m.name] < m.max_worktrees)
            and (m.max_running is None or running[m.name] < m.max_running)
        ]
        # Workers before this machine; then the most free agent slots, then fewest worktrees.
        candidates.sort(
            key=lambda m: (
                m.is_local,
                -((m.max_running - running[m.name]) if m.max_running is not None else 1_000),
                worktrees[m.name],
            )
        )
        last_skip: dict[str, Any] | None = None
        project = self.config.projects.get(task.project_slug) or {}
        for machine in candidates:
            if not machine.is_local and not self._machine_has_project(machine, task.project_slug, project):
                last_skip = {
                    "task_id": task.id,
                    "reason": "repo_missing_on_machine",
                    "role": role_id,
                    "machine": machine.name,
                    "detail": f"{machine.display_name} chưa clone {project.get('gitlab_path') or task.project_slug}.",
                }
                continue
            probe: dict[str, Any] = {"skipped": [], "blocked": []}
            resolved = self._resolve_with_capacity(task, role_id, probe, machine=machine)
            if resolved is not None:
                return machine, resolved
            if probe["blocked"]:
                summary["blocked"].extend(probe["blocked"])
                return None  # a real config error, the same on every machine
            last_skip = probe["skipped"][-1] if probe["skipped"] else last_skip
        if last_skip is not None:
            summary["skipped"].append(last_skip)
        else:
            summary["skipped"].append(
                {
                    "task_id": task.id,
                    "reason": "no_machine",
                    "role": role_id,
                    "detail": "Các máy đều đầy slot hoặc đang mất kết nối.",
                }
            )
        return None

    def _machine_has_project(self, machine: Machine, slug: str, project: dict[str, Any]) -> bool:
        if machine.repos.get(slug):
            return True
        finder = getattr(self.orca, "find_repo_id", None)
        if finder is None:
            return True
        try:
            return bool(finder(machine.environment, f"{project.get('gitlab_host', '')}/{project.get('gitlab_path', '')}"))
        except Exception:
            return False

    def _ci_defines(self, project: dict[str, Any]) -> str:
        cache = self.__dict__.setdefault("_defines_cache", {})
        key = str(project.get("local_path") or "")
        if key not in cache:
            try:
                cache[key] = ci_defines(project, _ci_variables(Path(key)) if key else {})
            except Exception:
                cache[key] = ""
        return cache[key]

    def _prepare_workspace(
        self,
        task: Task,
        project: dict[str, Any],
        machine: Machine,
        selector: str | None,
        worktree_path: str | None,
        branch_name: str | None,
    ) -> str | None:
        """Ready the worktree before an agent starts; returns a problem or None.

        Writes the CI scripting defines for Unity, keeps Agent Swarm files out of git
        and, on a worker, brings the worktree up to the pushed branch.
        """
        runner = getattr(self.orca, "run_script", None)
        if runner is None or not worktree_path or _is_main_checkout(selector or "", worktree_path, project):
            return None
        defines = self._ci_defines(project) if infer_project_type(project) == "unity" else ""
        if machine.is_local and not defines:
            return None
        script = prepare_script(project, branch=branch_name, defines=defines, remote=not machine.is_local)
        self._phase(f"Đang chuẩn bị worktree của {task.id} trên {machine.display_name}")
        try:
            ok, out = runner(machine.environment, script, cwd=worktree_path, timeout=180)
        except Exception as exc:
            ok, out = False, str(exc)
        if not ok:
            return f"{machine.display_name}: {out[-300:]}"
        return None

    def _drop_unity_bee(self, task: Task) -> None:
        """Delete Library/Bee after a code run; player builds left 15 GB there."""
        fresh = self.db.get_task(task.id) or task
        project = self.config.projects.get(fresh.project_slug) or {}
        script = bee_cleanup_script(project)
        if not script or not fresh.worktree_path or _is_main_checkout(fresh.worktree_selector or "", fresh.worktree_path, project):
            return
        environment, _ = split_env(fresh.worktree_selector)
        try:
            if environment:
                if not self._selector_machine_offline(fresh.worktree_selector):
                    self.orca.run_script(environment, script, cwd=fresh.worktree_path, timeout=300)
            else:
                unity_root = str(project.get("unity_root") or "").strip().strip("/\\")
                bee = Path(fresh.worktree_path) / unity_root / "Library" / "Bee"
                if bee.is_dir():
                    shutil.rmtree(bee, ignore_errors=True)
        except Exception:
            pass

    WAIT_REASONS_SETTING = "dispatch_wait_reasons"
    CLEANUP_FAILURES_SETTING = "worktree_cleanup_failures"
    CLEANUP_RETRY_SECONDS = 60 * 60

    def _cleanup_done_worktrees(self, now: datetime) -> list[dict[str, Any]]:
        """Remove the Orca worktree (Library, terminals, merged branch) of each done task.

        Run artifacts in data/runs are kept. A failed removal is reported as a task
        comment once and retried after CLEANUP_RETRY_SECONDS.
        """
        remover = getattr(self.orca, "start_or_poll_worktree_removal", None)
        if remover is None:
            return []
        try:
            failures: dict[str, Any] = json.loads(
                self.db.get_setting(self.CLEANUP_FAILURES_SETTING) or "{}"
            )
        except ValueError:
            failures = {}
        failures_changed = False
        events: list[dict[str, Any]] = []

        merged_tasks = [
            t for st in (TaskStatus.DONE.value, *TESTING_STATUSES) for t in self.db.list_tasks(status=st)
        ]
        # Worktrees left behind when a merged task went back to the AI on a new branch.
        try:
            orphans = json.loads(self.db.get_setting(ORPHAN_WORKTREES_SETTING) or "[]")
        except ValueError:
            orphans = []
        for orphan in list(orphans):
            res = {"status": "error"}
            if self._selector_machine_offline(orphan.get("selector")):
                continue  # removed once its machine is back
            try:
                res = remover(key=orphan["key"], worktree_selector=orphan["selector"])
            except Exception:
                pass
            if res.get("status") == "done" or (
                orphan.get("path")
                and not is_remote_value(orphan.get("selector"))
                and not Path(orphan["path"]).exists()
            ):
                orphans.remove(orphan)
                events.append({"task_id": orphan.get("task_id"), "event": "old_worktree_cleaned"})
        if orphans != json.loads(self.db.get_setting(ORPHAN_WORKTREES_SETTING) or "[]"):
            self.db.set_setting(ORPHAN_WORKTREES_SETTING, json.dumps(orphans, ensure_ascii=False))

        for task in merged_tasks:
            selector = task.worktree_selector
            if not selector or task.active_run_id:
                continue
            project = self.config.projects.get(task.project_slug) or {}
            if _is_main_checkout(selector, task.worktree_path, project):
                continue  # never touch the project's own checkout
            if self._selector_machine_offline(selector):
                continue
            failed = failures.get(task.id)
            if failed:
                try:
                    age = (now - datetime.fromisoformat(failed["at"])).total_seconds()
                except (KeyError, ValueError):
                    age = self.CLEANUP_RETRY_SECONDS
                if age < self.CLEANUP_RETRY_SECONDS:
                    continue

            self._phase(f"Đang dọn worktree của {task.id}")
            try:
                res = remover(key=task.id, worktree_selector=selector)
            except Exception as exc:  # e.g. Orca CLI missing
                res = {"status": "error", "detail": str(exc)}

            status = res.get("status")
            if status == "pending":
                continue
            if status == "done" or (
                status == "error"
                and task.worktree_path
                and not is_remote_value(selector)
                and not Path(task.worktree_path).exists()
            ):
                self.db.update_task(task.id, worktree_selector=None, worktree_path=None)
                self.db.add_comment(
                    task.id,
                    "agent-swarm",
                    "cleanup_done",
                    f"Đã dọn worktree `{task.worktree_path or selector}` (thư mục, Library, "
                    f"terminal trong Orca; nhánh local `{task.branch_name or '-'}` bị xóa nếu đã merge). "
                    "Log các lần chạy vẫn được giữ.",
                )
                if failures.pop(task.id, None) is not None:
                    failures_changed = True
                events.append({"task_id": task.id, "event": "worktree_cleaned"})
                continue

            detail = str(res.get("detail") or "unknown error")[:400]
            failures[task.id] = {"at": now.replace(microsecond=0).isoformat(), "detail": detail}
            failures_changed = True
            self.db.add_comment(
                task.id,
                "agent-swarm",
                "cleanup_failed",
                f"Chưa dọn được worktree `{task.worktree_path or selector}`: {detail}\n"
                "Sẽ thử lại sau 1 giờ. Thường do Unity Editor hoặc terminal còn mở trong thư mục đó.",
            )
            events.append({"task_id": task.id, "event": "worktree_cleanup_failed", "detail": detail})

        if failures_changed:
            self.db.set_setting(
                self.CLEANUP_FAILURES_SETTING, json.dumps(failures, ensure_ascii=False)
            )
        return events

    def _save_wait_reasons(self, skipped: list[dict[str, Any]], now: datetime) -> None:
        """Persist why each queued task was not dispatched in the latest real tick."""
        at = now.replace(microsecond=0).isoformat()
        reasons: dict[str, dict[str, Any]] = {}
        for entry in skipped:
            task_id = entry.get("task_id")
            if not task_id or task_id in reasons:
                continue
            reasons[task_id] = {**{k: v for k, v in entry.items() if k != "task_id"}, "at": at}
        self.db.set_setting(self.WAIT_REASONS_SETTING, json.dumps(reasons, ensure_ascii=False))


def _seconds_since(iso: str | None, now: datetime) -> float:
    if not iso:
        return 0.0
    try:
        then = datetime.fromisoformat(iso)
    except ValueError:
        return 0.0
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return max(0.0, (now - then).total_seconds())


def load_collect_failures(db: Database) -> dict[str, Any]:
    """Runs whose result could not be handled yet, keyed by run id (with retry time)."""
    try:
        data = json.loads(db.get_setting(Dispatcher.COLLECT_FAILURES_SETTING) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def collect_backoff_active(failures: dict[str, Any], run_id: str, now: datetime) -> bool:
    """True while a run whose result failed to process is waiting before the next try."""
    entry = failures.get(run_id)
    if not entry:
        return False
    try:
        at = datetime.fromisoformat(entry["at"])
        wait = float(entry.get("retry_after_minutes") or 1)
    except (KeyError, TypeError, ValueError):
        return False
    return (now - at).total_seconds() < wait * 60


def review_round_instructions(task: Task, workflow: dict[str, Any]) -> str:
    """Tell the reviewer which round this is so later rounds converge instead of
    raising new points every time."""
    max_rev = int(workflow.get("max_review_rounds", 2))
    current = task.review_rounds + 1
    lines = [f"This is review round {current} of at most {max_rev}."]
    if task.review_rounds == 0:
        lines.append(
            "First round: review the whole diff against the spec. Report only real blocking "
            "issues as blocking (see the severity rules above); everything else is a non-blocking note."
        )
    else:
        lines.append(
            "Follow-up round: the earlier review feedback is in the Conversation section above. "
            "First check whether each earlier blocking issue is fixed. Raise a NEW blocking issue only "
            "if the latest fix introduced it or it is a severe defect (crash, data loss, security, "
            "a spec requirement not met). Do not move the goalposts: wording, docs polish, extra "
            "verification ideas and edge cases outside the spec are non-blocking notes."
        )
    if current >= max_rev:
        lines.append(
            "This is the last automatic round. If the remaining points are non-blocking, APPROVE "
            "and list them as non_blocking_notes so the person can decide."
        )
    return "\n".join(lines)
