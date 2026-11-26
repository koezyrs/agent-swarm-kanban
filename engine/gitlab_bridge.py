"""Self-hosted GitLab bridge wrapping `glab` CLI.

HARD RULE: Merging a Merge Request is reserved for the human developer at the final
review gate. The only merge method, `merge_mr_on_human_approval`, may be called solely
from the HTTP handler that runs when a person moves a task from "ready_for_human" to
"done" in the UI. The dispatcher and agents must never call it (a test enforces this).
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import time
from typing import Any
from urllib.parse import quote

from engine.models import CIStatus


class BranchGuardError(ValueError):
    """Raised when a branch violates agent/* prefix or protected branch guardrails."""


class GitLabError(RuntimeError):
    """Raised when a glab API/CLI call fails."""


def validate_branch_name(
    branch: str,
    prefix: str = "agent/",
    protected_branches: list[str] | None = None,
) -> None:
    """Enforce that agent branches always start with prefix and never match protected branches."""
    if not branch or any(ch.isspace() for ch in branch) or ".." in branch:
        raise BranchGuardError(f"Invalid branch name: {branch!r}")
    protected = protected_branches or ["master", "main", "develop", "release/*"]
    for pat in protected:
        if fnmatch.fnmatch(branch, pat):
            raise BranchGuardError(
                f"Refused protected branch {branch!r} (matched rule {pat!r})"
            )
    if not branch.startswith(prefix):
        raise BranchGuardError(
            f"Agent branch {branch!r} must start with required prefix {prefix!r}"
        )


class GitLabBridge:
    """Wrapper over `glab` CLI targeting self-hosted GitLab instances."""

    def __init__(self, glab_bin: str = "glab"):
        self.glab_bin = glab_bin

    def _run_glab(
        self,
        host: str,
        args: list[str],
        *,
        stdin_text: str | None = None,
        expect_json: bool = True,
        timeout: int = 30,
    ) -> Any:
        env = os.environ.copy()
        env["GITLAB_HOST"] = host
        cmd = [self.glab_bin, *args]
        proc = subprocess.run(
            cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise GitLabError(f"glab {' '.join(args[:4])} failed ({proc.returncode}): {detail[:500]}")
        out = proc.stdout or ""
        if not expect_json:
            return out
        stripped = out.strip()
        if not stripped:
            return {}
        try:
            return json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise GitLabError(f"Invalid JSON from glab {' '.join(args[:4])}: {stripped[:300]}") from exc

    def _api_json(
        self,
        host: str,
        endpoint: str,
        *,
        method: str = "GET",
        body: dict[str, Any] | None = None,
    ) -> Any:
        args = ["api", "--hostname", host, "--method", method]
        stdin_text = None
        if body is not None:
            args.extend(["-H", "Content-Type: application/json", "--input", "-"])
            stdin_text = json.dumps(body, ensure_ascii=False)
        args.append(endpoint)
        return self._run_glab(host, args, stdin_text=stdin_text, expect_json=True)

    def check_auth(self, host: str) -> dict[str, Any]:
        env = os.environ.copy()
        env["GITLAB_HOST"] = host
        proc = subprocess.run(
            [self.glab_bin, "auth", "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=15,
        )
        combined = "\n".join(p for p in (proc.stdout, proc.stderr) if p).strip()
        return {"ok": proc.returncode == 0, "output": combined}

    def get_project_info(self, host: str, project_id: int | str) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return self._api_json(host, f"projects/{pid}")

    def find_open_mr_for_branch(
        self, host: str, project_id: int | str, source_branch: str
    ) -> dict[str, Any] | None:
        pid = quote(str(project_id), safe="")
        sb = quote(source_branch, safe="")
        mrs = self._api_json(host, f"projects/{pid}/merge_requests?state=opened&source_branch={sb}")
        if isinstance(mrs, list) and mrs:
            return mrs[0]
        return None

    def create_or_update_draft_mr(
        self,
        *,
        host: str,
        project_id: int | str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
        branch_prefix: str = "agent/",
        protected_branches: list[str] | None = None,
    ) -> dict[str, Any]:
        """Validate source_branch and create a Draft MR (or update existing open MR)."""
        validate_branch_name(source_branch, prefix=branch_prefix, protected_branches=protected_branches)
        pid = quote(str(project_id), safe="")
        existing = self.find_open_mr_for_branch(host, project_id, source_branch)
        if existing:
            iid = existing["iid"]
            return self._api_json(
                host,
                f"projects/{pid}/merge_requests/{iid}",
                method="PUT",
                body={"description": description},
            )

        draft_title = title if title.startswith("Draft: ") else f"Draft: {title}"
        return self._api_json(
            host,
            f"projects/{pid}/merge_requests",
            method="POST",
            body={
                "source_branch": source_branch,
                "target_branch": target_branch,
                "title": draft_title,
                "description": description,
                "remove_source_branch": True,
            },
        )

    def get_mr_status(self, host: str, project_id: int | str, mr_iid: int) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return self._api_json(host, f"projects/{pid}/merge_requests/{int(mr_iid)}")

    MERGE_CHECK_ATTEMPTS = 6
    MERGE_CHECK_DELAY_SECONDS = 2.0

    def merge_mr_on_human_approval(
        self, host: str, project_id: int | str, mr_iid: int
    ) -> dict[str, Any]:
        """Merge an MR because a person approved it in the UI. See the module HARD RULE.

        Marks a Draft MR ready first, waits while GitLab is still checking mergeability,
        and raises GitLabError with GitLab's reason when the MR cannot be merged
        (conflicts, failed/running pipeline, unresolved threads, missing permission).
        """
        pid = quote(str(project_id), safe="")
        path = f"projects/{pid}/merge_requests/{int(mr_iid)}"
        mr = self._api_json(host, path)
        if mr.get("state") == "merged":
            return mr
        if mr.get("state") != "opened":
            raise GitLabError(f"MR !{mr_iid} is {mr.get('state')}, not open.")

        title = str(mr.get("title") or "")
        if mr.get("draft") or mr.get("work_in_progress") or title.lower().startswith("draft:"):
            clean = title.split(":", 1)[1].strip() if title.lower().startswith("draft:") else title
            mr = self._api_json(host, path, method="PUT", body={"title": clean})

        last_error: Exception | None = None
        for attempt in range(self.MERGE_CHECK_ATTEMPTS):
            status = str(mr.get("detailed_merge_status") or mr.get("merge_status") or "")
            if status in ("checking", "unchecked", "preparing", "approvals_syncing"):
                time.sleep(self.MERGE_CHECK_DELAY_SECONDS)
                mr = self._api_json(host, path)
                continue
            try:
                merged = self._api_json(
                    host,
                    f"{path}/merge",
                    method="PUT",
                    body={"should_remove_source_branch": True},
                )
            except GitLabError as exc:
                last_error = exc
                # GitLab answers 405/406 while it re-checks after the draft flag changed.
                if attempt < self.MERGE_CHECK_ATTEMPTS - 1 and (
                    "405" in str(exc) or "406" in str(exc) or "checking" in str(exc).lower()
                ):
                    time.sleep(self.MERGE_CHECK_DELAY_SECONDS)
                    mr = self._api_json(host, path)
                    continue
                reason = str(mr.get("detailed_merge_status") or mr.get("merge_status") or "")
                raise GitLabError(
                    f"GitLab refused to merge MR !{mr_iid}"
                    + (f" (status: {reason})" if reason else "")
                    + f": {exc}"
                ) from exc
            if merged.get("state") == "merged":
                return merged
            mr = self._api_json(host, path)
            if mr.get("state") == "merged":
                return mr
            time.sleep(self.MERGE_CHECK_DELAY_SECONDS)
        raise GitLabError(
            f"MR !{mr_iid} was not merged after {self.MERGE_CHECK_ATTEMPTS} attempts"
            + (f": {last_error}" if last_error else ".")
        )

    def get_latest_pipeline_for_mr(
        self, host: str, project_id: int | str, mr_iid: int
    ) -> CIStatus:
        pid = quote(str(project_id), safe="")
        pipelines = self._api_json(
            host, f"projects/{pid}/merge_requests/{int(mr_iid)}/pipelines"
        )
        if isinstance(pipelines, list) and pipelines:
            latest = pipelines[0]
            return CIStatus(
                pipeline_id=latest.get("id"),
                status=latest.get("status") or "unknown",
                web_url=latest.get("web_url"),
                sha=latest.get("sha"),
            )
        mr = self.get_mr_status(host, project_id, mr_iid)
        hp = mr.get("head_pipeline") or {}
        if hp:
            return CIStatus(
                pipeline_id=hp.get("id"),
                status=hp.get("status") or "unknown",
                web_url=hp.get("web_url"),
                sha=hp.get("sha"),
            )
        return CIStatus(pipeline_id=None, status="none")

    def get_failed_job_traces(
        self, host: str, project_id: int | str, pipeline_id: int
    ) -> str:
        pid = quote(str(project_id), safe="")
        jobs = self._api_json(host, f"projects/{pid}/pipelines/{int(pipeline_id)}/jobs")
        if not isinstance(jobs, list):
            return ""
        failed = [j for j in jobs if j.get("status") == "failed"]
        if not failed:
            failed = [j for j in jobs if j.get("status") in ("failed", "canceled")]
        chunks: list[str] = []
        for job in failed[:4]:
            jid = job.get("id")
            jname = job.get("name", f"job-{jid}")
            stage = job.get("stage", "")
            trace = self._run_glab(
                host,
                ["api", "--hostname", host, f"projects/{pid}/jobs/{jid}/trace"],
                expect_json=False,
                timeout=45,
            )
            chunks.append(f"=== FAILED JOB: {jname} (stage={stage}, id={jid}) ===\n{trace}")
        return "\n".join(chunks)

    def get_mr_human_discussions(
        self,
        host: str,
        project_id: int | str,
        mr_iid: int,
        since_iso: str | None = None,
    ) -> list[dict[str, Any]]:
        pid = quote(str(project_id), safe="")
        notes = self._api_json(
            host, f"projects/{pid}/merge_requests/{int(mr_iid)}/notes?sort=asc&per_page=100"
        )
        if not isinstance(notes, list):
            return []
        result: list[dict[str, Any]] = []
        for n in notes:
            if n.get("system"):
                continue
            body = n.get("body") or ""
            if body.startswith(("[Agent Swarm]", "[Agent Swarm]")):
                continue
            created = n.get("created_at") or ""
            if since_iso and created <= since_iso:
                continue
            result.append(n)
        return result

    def post_mr_note(
        self, host: str, project_id: int | str, mr_iid: int, body: str
    ) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return self._api_json(
            host,
            f"projects/{pid}/merge_requests/{int(mr_iid)}/notes",
            method="POST",
            body={"body": body},
        )
