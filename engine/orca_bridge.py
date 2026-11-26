"""Orca CLI wrapper and fresh-context prompt/result contract manager."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from engine import paths
from engine.config_loader import infer_project_type
from engine.machines import split_env, with_env
from engine.models import Comment, ResolvedRole, Task

RESULT_FENCE_RE = re.compile(r"```agent_hq_result\s*(\{.*?\})\s*```", re.DOTALL)


OWNER_BRIEF_ROLES = ("implementer", "ci_fixer", "reviewer", "solo_director")

# The person who approves tasks plans the game but does not read code. Every
# result also carries a short brief in plain words; the web UI shows it first
# and folds the technical report away.
OWNER_BRIEF_RULES = """Also add an `owner_brief` object to your result JSON. The task owner decides from it alone:
they understand the game, its players and the team's goals, but not code.

```json
"owner_brief": {
  "summary": "2-3 câu: việc này thay đổi gì trong game hoặc công cụ, người chơi/team thấy gì khác, đã xong tới đâu.",
  "risk": "low | medium | high",
  "risk_reason": "1 câu: điều tệ nhất có thể xảy ra nếu đưa vào bản chính, nói theo tác động lên game/người chơi/team.",
  "open_problems": ["Mỗi vấn đề còn lại: chuyện gì xảy ra nếu bỏ qua, nói bằng lời thường."],
  "decision": "Nếu cần người duyệt quyết định: câu hỏi bằng lời thường kèm hệ quả của từng lựa chọn. Không cần thì để chuỗi rỗng."
}
```

Rules:
- Write in plain Vietnamese. No file names, paths, class/method names, code, commit ids or line numbers.
- Avoid jargon (prefab, meta, eval, CLI, MR, guard, worktree, domain reload, null...). If a term is unavoidable, explain it in a few words.
- Describe effects, not mechanisms: "nút Thoát có thể không hiện trên máy yếu" instead of "race condition in ExitPanel.Show".
- `risk`: `low` = khó ảnh hưởng người chơi; `medium` = có thể gây lỗi nhỏ thấy được; `high` = có thể crash, mất dữ liệu, hỏng build hoặc sai luồng chính.
- Reviewer: `open_problems` restates each blocking issue in plain words (empty when approving). Implementer: list what is still unfinished or unverified.
- Keep the technical report in the other fields as usual; `owner_brief` is extra, not a replacement."""


# Roles that talk with the task owner in their Orca chat. They are launched as a
# chat, and Agent Swarm shows "AI đang hỏi bạn" while their turn waits for an answer.
INTERVIEW_ROLES = ("planner", "implementer", "solo_director")

INTERVIEW_INTRO = """You run in an Orca chat that the task owner reads and answers. Agent Swarm sees when your
turn ends without the result file and tells the owner that you are waiting for them in this chat."""

PLAN_INTERVIEW_RULES = INTERVIEW_INTRO + """

Before you write the plan, interview the owner here, one question at a time:

1. First read the task, the conversation and the codebase, so you only ask what you cannot find out yourself.
2. Ask ONE question per message, in plain Vietnamese, then end your turn and wait for the answer.
   Never put several questions in one message. Never write the result file while you wait.
3. With each question, say in one sentence why it matters. When there are options, list them as
   A/B/C with what each one means for the game or the team, and put your recommendation first.
4. Keep going until you are sure about: the goal, what is in and out of scope, how the owner will
   check that it is done, and every choice only the owner can make. Usually 2-6 questions.
   Do not ask about things you can decide well yourself; say what you decided instead.
5. Then post a short summary of the agreed plan in plain words and ask
   "Mình triển khai theo kế hoạch này nhé?". Write the result file with `"status": "ready"`
   only after the owner agrees. If they change something, update the plan and ask again.

The owner plans the game but does not read code: no file paths, class names or jargon in your messages."""

WORK_INTERVIEW_RULES = INTERVIEW_INTRO + """

When you need the owner (a choice only they can make, a missing requirement, picking between art options),
ask here instead of stopping the run:

- Ask ONE question per message, in plain Vietnamese, then end your turn and wait for the answer.
- When there are options, list them as A/B/C with your recommendation first. If images help, save them
  in the worktree and put each image path next to its option.
- After the answer, carry on with the work in this same chat.
- Do not write the result file with `"status": "blocked"` just to ask a question. Use `blocked` only when
  the work cannot go on at all (for example a broken environment the owner must fix).
- Do not ask about things you can decide well yourself.

The owner plans the game but does not read code: no file paths (except image paths), class names or jargon."""


# Where an agent on another machine keeps its downloaded prompt and its result.
# Agent Swarm adds this folder to the clone's .git/info/exclude so it is never committed.
REMOTE_WORK_DIR = ".agent-hq"
REMOTE_RESULT_PATH = f"{REMOTE_WORK_DIR}/result.json"


def remote_prompt_pointer(role_id: str, remote_api: dict[str, str]) -> str:
    """First message for an agent on a paired machine: fetch the prompt, upload the result."""
    url = remote_api["url"].rstrip("/")
    token = remote_api["token"]
    return (
        f"You are acting as Agent Swarm role `{role_id}`. Your full instructions are on the Agent Swarm server. "
        f"First download them into this worktree and read them: "
        f'`curl -sf --create-dirs -H "X-Agent-Token: {token}" "{url}/prompt" -o {REMOTE_WORK_DIR}/prompt.md` '
        f"(then read `{REMOTE_WORK_DIR}/prompt.md`). When you finish, write the JSON result to "
        f"`{REMOTE_RESULT_PATH}` and upload it: "
        f'`curl -sf -H "X-Agent-Token: {token}" -H "Content-Type: application/json" '
        f'--data-binary @{REMOTE_RESULT_PATH} "{url}/result"`. '
        f"The `{REMOTE_WORK_DIR}/` folder is ignored by git; never commit it."
    )


def remote_result_section(remote_api: dict[str, str]) -> str:
    """Prompt section repeating how a remote agent delivers its result."""
    url = remote_api["url"].rstrip("/")
    token = remote_api["token"]
    return (
        "You run on a worker machine; Agent Swarm cannot read files there. Deliver your result like this:\n"
        f"1. Write the JSON object to `{REMOTE_RESULT_PATH}` in this worktree (UTF-8). This folder is "
        "ignored by git; it is the only place outside your normal work where you may write, even as a "
        "read-only role.\n"
        "2. Upload it (any shell):\n"
        f'   `curl -sf -H "X-Agent-Token: {token}" -H "Content-Type: application/json" '
        f'--data-binary @{REMOTE_RESULT_PATH} "{url}/result"`\n'
        "   PowerShell without curl: "
        f"`Invoke-RestMethod -Method Post -Uri '{url}/result' -Headers @{{'X-Agent-Token'='{token}'}} "
        f"-ContentType 'application/json' -InFile '{REMOTE_RESULT_PATH}'`\n"
        "3. A reply `{\"ok\": true}` means Agent Swarm has it. If the upload fails, also put the same JSON "
        "in your final message inside a ```agent_hq_result fenced block."
    )


class OrcaError(RuntimeError):
    """Raised when an Orca CLI invocation fails."""


def _default_orca_bin() -> str:
    """Find the Orca CLI when ORCA_CLI_COMMAND is unset (server started outside Orca).

    Orca only puts its CLI on PATH inside its own terminals, so a server started from
    Task Scheduler, WMI or a plain shell would otherwise fail with "file not found".
    """
    if shutil.which("orca"):
        return "orca"
    local_app_data = os.environ.get("LOCALAPPDATA")
    if os.name == "nt" and local_app_data:
        candidate = Path(local_app_data) / "Programs" / "orca" / "resources" / "bin" / "orca.exe"
        if candidate.exists():
            return str(candidate)
    return "orca"


def _is_runtime_timeout(text: str) -> bool:
    """True when the Orca CLI stopped waiting while the Orca app may still be working."""
    lowered = text.lower()
    return "runtime_timeout" in lowered or "timed out waiting for the orca runtime" in lowered


def _resolve_cmd(binary: str, args: list[str]) -> list[str]:
    resolved = shutil.which(binary) or binary
    if resolved.lower().endswith(".ps1"):
        pwsh = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        return [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", resolved, *args]
    return [resolved, *args]


class OrcaBridge:
    """Thin, JSON-first wrapper around the Orca CLI and role prompt composer."""

    MODEL_CACHE_TTL_SECONDS = 300.0
    WORKTREE_POLL_ATTEMPTS = 20
    WORKTREE_POLL_SECONDS = 3.0

    def __init__(self, orca_bin: str | None = None, root_dir: Path | None = None):
        self.orca_bin = orca_bin or os.environ.get("ORCA_CLI_COMMAND") or _default_orca_bin()
        self.root_dir = root_dir or paths.home_dir()
        self._model_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._pending_worktrees: dict[str, dict[str, Any]] = {}
        self._worktree_lock = threading.Lock()
        self._load_pending()
        self._pending_removals: dict[str, dict[str, Any]] = {}
        self._sweep_stale_output_files()

    @staticmethod
    def _env_args(environment: str | None) -> list[str]:
        return ["--environment", environment] if environment else []

    def _orca(self, args: list[str], timeout: int = 30, environment: str | None = None) -> dict[str, Any]:
        """_run_orca, adding --environment only for a paired machine (tests patch _run_orca)."""
        if environment:
            return self._run_orca(args, timeout=timeout, environment=environment)
        return self._run_orca(args, timeout=timeout)

    def _run_orca(self, args: list[str], timeout: int = 30, environment: str | None = None) -> dict[str, Any]:
        args = [*args, *self._env_args(environment)]
        cmd = _resolve_cmd(self.orca_bin, args)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if not stdout:
            if proc.returncode != 0:
                raise OrcaError(f"orca {' '.join(args)} failed ({proc.returncode}): {stderr}")
            return {"ok": True, "result": {}}
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise OrcaError(
                f"orca {' '.join(args)} returned invalid JSON (rc={proc.returncode}): {stdout[:400]} | {stderr[:200]}"
            ) from exc
        if proc.returncode != 0 or payload.get("ok") is False:
            err = payload.get("error") or {}
            msg = err.get("message") or stderr or stdout[:300]
            raise OrcaError(f"orca {' '.join(args)} failed: {msg}")
        return payload

    def check_status(self) -> dict[str, Any]:
        return self._run_orca(["status", "--json"]).get("result", {})

    def list_repos(self) -> list[dict[str, Any]]:
        return self._run_orca(["repo", "list", "--json"]).get("result", {}).get("repos", [])

    def list_installed_agents(self) -> list[dict[str, Any]]:
        return self._run_orca(["agent", "installed", "--json"]).get("result", {}).get("agents", [])

    def list_agent_models(self, agent_id: str, *, refresh: bool = False) -> dict[str, Any]:
        """Discover installed/available models for an Orca agent CLI, sorted newest first."""
        aid = agent_id.strip().lower()
        now = time.monotonic()
        if not refresh and aid in self._model_cache:
            cached_at, cached_payload = self._model_cache[aid]
            if now - cached_at < self.MODEL_CACHE_TTL_SECONDS:
                return cached_payload

        if aid == "codex":
            res = self._discover_codex_models()
        elif aid == "antigravity":
            res = self._discover_antigravity_models()
        elif aid == "claude":
            res = self._discover_claude_models()
        elif aid == "opencode":
            res = self._discover_opencode_models()
        else:
            res = {"source": "CLI mặc định", "models": []}

        self._model_cache[aid] = (now, res)
        return res

    def _discover_codex_models(self) -> dict[str, Any]:
        cache_path = Path.home() / ".codex" / "models_cache.json"
        default_efforts = ["low", "medium", "high", "xhigh", "max", "ultra"]
        try:
            if cache_path.is_file():
                raw = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
                items = [
                    m
                    for m in (raw.get("models") or [])
                    if isinstance(m, dict) and m.get("visibility") == "list" and m.get("slug")
                ]
                items.sort(key=lambda m: int(m.get("priority", 999)))
                models: list[dict[str, Any]] = []
                for m in items:
                    efforts = [
                        str(lvl["effort"])
                        for lvl in (m.get("supported_reasoning_levels") or [])
                        if isinstance(lvl, dict) and lvl.get("effort")
                    ]
                    models.append(
                        {
                            "value": str(m["slug"]),
                            "label": str(m.get("display_name") or m["slug"]),
                            "efforts": efforts or default_efforts,
                        }
                    )
                if models:
                    return {"source": "Codex CLI cache", "models": models}
        except Exception:
            pass

        return {
            "source": "Codex presets",
            "models": [
                {"value": "gpt-6.2-sol", "label": "GPT-6.2-Sol", "efforts": default_efforts},
                {"value": "gpt-6.2-astra", "label": "GPT-6.2-Astra", "efforts": default_efforts},
                {"value": "gpt-6.1-terra", "label": "GPT-6.1 Terra", "efforts": default_efforts},
                {"value": "gpt-6.1-sol", "label": "GPT-6.1-Sol", "efforts": default_efforts},
                {"value": "gpt-6-astra", "label": "GPT-6-Astra", "efforts": default_efforts},
                {"value": "gpt-6-sol", "label": "GPT-6-Sol", "efforts": default_efforts},
                {"value": "gpt-6-luna", "label": "GPT-6-Luna", "efforts": default_efforts},
            ],
        }

    def _discover_antigravity_models(self) -> dict[str, Any]:
        efforts = ["low", "medium", "high", "xhigh", "max"]
        try:
            proc = subprocess.run(
                _resolve_cmd("agy", ["models"]),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
            )
            if proc.returncode == 0 and proc.stdout:
                models: list[dict[str, Any]] = []
                for line in proc.stdout.splitlines():
                    if "\t" not in line:
                        continue
                    slug, _, label = line.partition("\t")
                    slug_clean = slug.strip()
                    if not slug_clean:
                        continue
                    models.append(
                        {
                            "value": slug_clean,
                            "label": label.strip() or slug_clean,
                            "efforts": efforts,
                        }
                    )
                if models:
                    return {"source": "Antigravity CLI (agy models)", "models": models}
        except Exception:
            pass

        return {
            "source": "Antigravity presets",
            "models": [
                {"value": "gemini-4-neon-high", "label": "Gemini 4 Neon (High)", "efforts": efforts},
                {"value": "gemini-4-neon-xhigh", "label": "Gemini 4 Neon (XHigh)", "efforts": efforts},
                {"value": "gemini-4-carbon-high", "label": "Gemini 4 Carbon (High)", "efforts": efforts},
                {"value": "gemini-4-argon-high", "label": "Gemini 4 Argon (High)", "efforts": efforts},
                {"value": "gemini-4-hydrogen-high", "label": "Gemini 4 Hydrogen (High)", "efforts": efforts},
                {"value": "gemini-3.8-flash-high", "label": "Gemini 3.8 Flash (High)", "efforts": efforts},
            ],
        }

    def _discover_claude_models(self) -> dict[str, Any]:
        efforts = ["low", "medium", "high", "xhigh", "max"]
        return {
            "source": "Claude Code",
            "models": [
                {"value": "claude-opus-5-5", "label": "Claude Opus 5.5 (Mạnh nhất)", "efforts": efforts},
                {"value": "claude-fable-5-2", "label": "Claude Fable 5.2 (Suy luận sâu)", "efforts": efforts},
                {"value": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5 (Cân bằng)", "efforts": efforts},
                {"value": "claude-haiku-5-5", "label": "Claude Haiku 5.5 (Nhanh)", "efforts": efforts},
                {"value": "opus", "label": "Alias: opus (luôn dùng Opus mới nhất)", "efforts": efforts},
                {"value": "fable", "label": "Alias: fable (luôn dùng Fable mới nhất)", "efforts": efforts},
                {"value": "sonnet", "label": "Alias: sonnet (luôn dùng Sonnet mới nhất)", "efforts": efforts},
                {"value": "haiku", "label": "Alias: haiku (luôn dùng Haiku mới nhất)", "efforts": efforts},
            ],
        }

    def _discover_opencode_models(self) -> dict[str, Any]:
        efforts = ["low", "medium", "high", "xhigh", "max"]
        try:
            proc = subprocess.run(
                _resolve_cmd("opencode", ["models"]),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
            )
            if proc.returncode == 0 and proc.stdout:
                raw_ids = [ln.strip() for ln in proc.stdout.splitlines() if "/" in ln and not ln.startswith(" ")]

                def _sort_key(mid: str) -> tuple[float, int, str]:
                    ver_matches = re.findall(r"(?:gpt-|gemini-|claude-[a-z]+-|glm-|deepseek-v)(\d+(?:[.-]\d+)?)", mid)
                    ver = 0.0
                    if ver_matches:
                        ver = float(ver_matches[0].replace("-", "."))
                    free_penalty = 1 if "free" in mid else 0
                    return (-ver, free_penalty, mid)

                raw_ids.sort(key=_sort_key)
                models = [{"value": mid, "label": mid, "efforts": efforts} for mid in raw_ids[:40]]
                if models:
                    return {"source": "OpenCode CLI", "models": models}
        except Exception:
            pass

        return {
            "source": "OpenCode presets",
            "models": [
                {"value": "opencode/gpt-6-astra", "label": "opencode/gpt-6-astra", "efforts": efforts},
                {"value": "opencode/claude-opus-5-5", "label": "opencode/claude-opus-5-5", "efforts": efforts},
                {"value": "opencode/claude-sonnet-5-5", "label": "opencode/claude-sonnet-5-5", "efforts": efforts},
                {"value": "opencode/gemini-4-neon", "label": "opencode/gemini-4-neon", "efforts": efforts},
            ],
        }

    def list_worktrees(self, environment: str | None = None) -> list[dict[str, Any]]:
        return (
            self._orca(["worktree", "list", "--json"], environment=environment)
            .get("result", {})
            .get("worktrees", [])
        )

    # -- machines -------------------------------------------------------------

    MACHINE_STATUS_TTL_SECONDS = 30.0

    def machine_online(self, environment: str | None, *, refresh: bool = False) -> bool:
        """True when the Orca runtime of a paired machine answers (cached briefly)."""
        if not environment:
            return True
        cache = self.__dict__.setdefault("_machine_status", {})
        hit = cache.get(environment)
        if hit and not refresh and time.monotonic() - hit[0] < self.MACHINE_STATUS_TTL_SECONDS:
            return hit[1]
        try:
            res = self._orca(["status", "--json"], timeout=60, environment=environment).get("result", {})
            runtime = res.get("runtime") or {}
            online = bool(runtime.get("reachable")) and str(runtime.get("state") or "ready") == "ready"
        except (OrcaError, subprocess.SubprocessError, OSError):
            online = False
        cache[environment] = (time.monotonic(), online)
        return online

    def find_repo_id(self, environment: str | None, remote_key: str) -> str | None:
        """Orca repo ID of the clone whose origin is `host/group/name` on a machine."""
        wanted = remote_key.strip().lower().removesuffix(".git")
        cache = self.__dict__.setdefault("_repo_ids", {})
        key = (environment or "", wanted)
        if key in cache:
            return cache[key]
        repos = self._orca(["repo", "list", "--json"], environment=environment).get("result", {}).get("repos", [])
        for repo in repos:
            ident = str((repo.get("gitRemoteIdentity") or {}).get("canonicalKey") or "").lower()
            if ident.removesuffix(".git") == wanted:
                cache[key] = repo["id"]
                return repo["id"]
        return None

    SCRIPT_POLL_SECONDS = 3.0

    def run_script(
        self,
        environment: str | None,
        script: str,
        *,
        timeout: int = 120,
        cwd: str | None = None,
    ) -> tuple[bool, str]:
        """Run a short PowerShell script on a machine; return (ok, output).

        On this machine it runs directly. On a paired machine it runs in a temporary
        Orca terminal, because Orca has no remote exec command. Output must stay
        short: it is read back from the terminal screen.
        """
        if not environment:
            shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
            try:
                proc = subprocess.run(
                    [shell, "-NoProfile", "-NonInteractive", "-Command", script],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    cwd=cwd or None,
                )
            except (subprocess.SubprocessError, OSError) as exc:
                return False, str(exc)
            return proc.returncode == 0, ((proc.stdout or "") + (proc.stderr or "")).strip()

        if not cwd:
            # Orca opens a remote terminal inside a workspace it knows.
            raise OrcaError("run_script on a paired machine needs cwd (an Orca worktree path)")
        nonce = uuid.uuid4().hex[:10]
        begin, end = f"HQ-BEGIN-{nonce}", f"HQ-END-{nonce}"
        location = f"Set-Location -LiteralPath '{cwd}'; "
        wrapped = (
            f"'{begin}'; $hqOk = $true; try {{ {location}{script} }} "
            f"catch {{ $hqOk = $false; 'ERROR: ' + $_ }}; '{end} ' + $hqOk"
        )
        created = self._orca(
            [
                "terminal", "create",
                "--worktree", "path:" + cwd,
                "--title", f"agent-swarm-{nonce}",
                "--shell", "powershell.exe",
                "--command", wrapped,
                "--json",
            ],
            timeout=60,
            environment=environment,
        ).get("result", {})
        handle = (created.get("terminal") or {}).get("handle") or created.get("handle")
        if not handle:
            return False, "orca terminal create returned no handle"
        deadline = time.monotonic() + timeout
        try:
            while True:
                try:
                    lines = self._terminal_lines(environment, handle)
                except (OrcaError, subprocess.SubprocessError, OSError):
                    lines = []  # a busy worker may answer one read late; keep polling
                    if time.monotonic() > deadline:
                        return False, f"timed out after {timeout}s"
                if end + " True" in lines or end + " False" in lines:
                    ok = end + " True" in lines
                    start = max(i for i, ln in enumerate(lines) if ln == begin) if begin in lines else -1
                    stop = max(i for i, ln in enumerate(lines) if ln.startswith(end))
                    return ok, "\n".join(lines[start + 1 : stop]).strip()
                if time.monotonic() > deadline:
                    return False, f"timed out after {timeout}s"
                time.sleep(self.SCRIPT_POLL_SECONDS)
        finally:
            try:
                self._orca(["terminal", "close", "--terminal", handle, "--json"], environment=environment)
            except (OrcaError, subprocess.SubprocessError, OSError):
                pass

    def _terminal_lines(self, environment: str | None, handle: str) -> list[str]:
        res = self._orca(
            ["terminal", "read", "--terminal", handle, "--json"], environment=environment
        ).get("result", {})
        term = res.get("terminal") if isinstance(res.get("terminal"), dict) else res
        tail = term.get("tail") if isinstance(term, dict) else None
        if not tail:
            text = str((term or {}).get("text") or "") if isinstance(term, dict) else str(term or "")
            tail = text.splitlines()
        return [str(ln).rstrip() for ln in tail]

    @staticmethod
    def _strip_refs_heads(branch: str | None) -> str | None:
        if not branch:
            return None
        b = str(branch).strip()
        if b.startswith("refs/heads/"):
            b = b[len("refs/heads/") :]
        return b or None

    def _find_created_worktree(
        self,
        *,
        repo_id: str,
        branch_name: str,
        task_name: str,
    ) -> dict[str, Any] | None:
        existing = self.list_worktrees()
        matches: list[dict[str, Any]] = []
        for wt in existing:
            if wt.get("repoId") != repo_id or wt.get("isMainWorktree"):
                continue
            wt_git = wt.get("git") or {}
            wt_branch = self._strip_refs_heads(wt.get("branch") or wt_git.get("branch"))
            if (
                wt_branch == branch_name
                or (wt_branch and wt_branch.startswith(f"{branch_name}-"))
                or wt.get("displayName") == task_name
            ):
                matches.append(wt)
        if not matches:
            return None
        matches.sort(key=lambda w: int(w.get("createdAt") or w.get("lastActivityAt") or 0))
        chosen = matches[-1]
        chosen_git = chosen.get("git") or {}
        actual_branch = (
            self._strip_refs_heads(chosen.get("branch") or chosen_git.get("branch"))
            or branch_name
        )
        return {
            "worktree_path": chosen.get("path"),
            "worktree_selector": f"id:{chosen['id']}",
            "branch_name": actual_branch,
            "reused": False,
            "recovered_after_timeout": True,
        }

    def ensure_worktree(
        self,
        *,
        repo_id: str,
        branch_name: str,
        base_branch: str,
        task_name: str,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Find existing Orca worktree for branch_name or create an isolated top-level worktree."""
        existing = self.list_worktrees()
        for wt in existing:
            if wt.get("repoId") == repo_id and not wt.get("isMainWorktree"):
                wt_git = wt.get("git") or {}
                wt_branch = self._strip_refs_heads(wt.get("branch") or wt_git.get("branch"))
                if wt_branch == branch_name:
                    return {
                        "worktree_path": wt.get("path"),
                        "worktree_selector": f"id:{wt['id']}",
                        "branch_name": wt_branch or branch_name,
                        "reused": True,
                    }

        args = [
            "worktree",
            "create",
            "--repo",
            f"id:{repo_id}",
            "--branch",
            branch_name,
            "--base-branch",
            base_branch,
            "--name",
            task_name,
            "--no-parent",
            "--json",
        ]
        if dry_run:
            return {
                "worktree_path": None,
                "worktree_selector": f"dry-run:{branch_name}",
                "branch_name": branch_name,
                "reused": False,
                "dry_run": True,
                "argv": _resolve_cmd(self.orca_bin, args),
            }

        try:
            res = self._run_orca(args, timeout=180).get("result", {})
        except (OrcaError, subprocess.TimeoutExpired) as exc:
            if isinstance(exc, subprocess.TimeoutExpired) or "timed out" in str(exc).lower():
                for _ in range(self.WORKTREE_POLL_ATTEMPTS):
                    if self.WORKTREE_POLL_SECONDS > 0:
                        time.sleep(self.WORKTREE_POLL_SECONDS)
                    recovered = self._find_created_worktree(
                        repo_id=repo_id,
                        branch_name=branch_name,
                        task_name=task_name,
                    )
                    if recovered:
                        return recovered
            raise

        wt = res.get("worktree") or res
        wt_git = wt.get("git") or {}
        wt_id = wt.get("id") or res.get("worktreeId")
        wt_path = wt.get("path") or res.get("path")
        actual_branch = (
            self._strip_refs_heads(wt.get("branch") or wt_git.get("branch") or res.get("branch"))
            or branch_name
        )
        selector = f"id:{wt_id}" if wt_id else (f"path:{wt_path}" if wt_path else f"branch:{branch_name}")
        return {
            "worktree_path": wt_path,
            "worktree_selector": selector,
            "branch_name": actual_branch,
            "reused": False,
        }

    # Background worktree creation -------------------------------------------------
    # Checking out a large Unity repo can take several minutes. Creating it inside a
    # tick blocked every other task, and a CLI timeout made the next tick start a
    # second checkout of the same task. Instead, start `orca worktree create` once in
    # the background and let later ticks poll it.
    # Orca stops `git worktree add` after ORCA_WORKTREE_ADD_TIMEOUT_MS (max 30 min);
    # wait a little longer so Agent Swarm never gives up before Orca does.
    WORKTREE_CREATE_MAX_SECONDS = 35 * 60

    def has_finished_worktree_creation(self) -> bool:
        """True when a background checkout ended and its task can be launched."""
        with self._worktree_lock:
            return any(
                p.get("proc") is not None and p["proc"].poll() is not None
                for p in self._pending_worktrees.values()
            )

    def _find_task_worktree(
        self,
        *,
        repo_id: str,
        branch_name: str,
        worktrees: list[dict[str, Any]] | None = None,
        environment: str | None = None,
    ) -> dict[str, Any] | None:
        """Return an Orca worktree on branch_name or on Orca's suffixed copy (branch_name-N)."""
        suffix_re = re.compile(rf"^{re.escape(branch_name)}(-\d+)?$")
        matches = []
        for wt in (self.list_worktrees(environment) if environment else self.list_worktrees()) if worktrees is None else worktrees:
            if wt.get("repoId") != repo_id or wt.get("isMainWorktree"):
                continue
            wt_git = wt.get("git") or {}
            wt_branch = self._strip_refs_heads(wt.get("branch") or wt_git.get("branch"))
            if wt_branch and suffix_re.match(wt_branch):
                matches.append((wt, wt_branch))
        if not matches:
            return None
        matches.sort(key=lambda m: int(m[0].get("createdAt") or m[0].get("lastActivityAt") or 0))
        wt, wt_branch = matches[-1]
        return {
            "status": "ready",
            "worktree_path": wt.get("path"),
            "worktree_selector": with_env(environment, f"id:{wt['id']}"),
            "branch_name": wt_branch,
            "reused": True,
        }

    def _recover_task_worktree(
        self,
        *,
        repo_id: str,
        branch_name: str,
        base_branch: str,
        task_name: str,
        since_wall: float,
        environment: str | None = None,
    ) -> dict[str, Any] | None:
        """Find the worktree a checkout made, even one Orca left on the base branch."""
        worktrees = (self.list_worktrees(environment) if environment else self.list_worktrees())
        found = self._find_task_worktree(
            repo_id=repo_id, branch_name=branch_name, worktrees=worktrees, environment=environment
        )
        if found:
            return found
        # Orca sometimes checks the base branch itself out instead of creating the
        # task branch. Such a worktree never matches branch_name, so the task used
        # to wait for the full timeout and then start a second checkout.
        name_re = re.compile(rf"^{re.escape(task_name)}(-\d+)?$")
        candidates = []
        for wt in worktrees:
            if wt.get("repoId") != repo_id or wt.get("isMainWorktree"):
                continue
            path = wt.get("path") or ""
            if not (name_re.match(wt.get("displayName") or "") or name_re.match(Path(path).name)):
                continue
            # Only a worktree made by this checkout; an older one may hold someone's work.
            created_ms = int(wt.get("createdAt") or 0)
            if created_ms and created_ms / 1000 < since_wall - 60:
                continue
            wt_git = wt.get("git") or {}
            if self._strip_refs_heads(wt.get("branch") or wt_git.get("branch")) != base_branch:
                continue
            candidates.append(wt)
        if not candidates:
            return None
        candidates.sort(key=lambda w: int(w.get("createdAt") or 0))
        wt = candidates[-1]
        self._create_task_branch(wt["path"], branch_name, environment)
        return {
            "status": "ready",
            "worktree_path": wt.get("path"),
            "worktree_selector": with_env(environment, f"id:{wt['id']}"),
            "branch_name": branch_name,
            "reused": False,
            "repaired_branch": True,
        }

    def _create_task_branch(self, worktree_path: str, branch_name: str, environment: str | None = None) -> None:
        """Create branch_name at the current commit of a fresh worktree and switch to it."""
        if environment:
            ok, out = self.run_script(
                environment,
                f"git switch -c '{branch_name}' 2>&1; if ($LASTEXITCODE) {{ throw 'git switch failed' }}",
                cwd=worktree_path,
                timeout=90,
            )
            if not ok:
                raise OrcaError(
                    f"worktree {worktree_path} was created on the base branch and "
                    f"could not switch to {branch_name}: {out[-300:]}"
                )
            return
        proc = subprocess.run(
            ["git", "-C", str(worktree_path), "switch", "-c", branch_name],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()[:300]
            raise OrcaError(
                f"worktree {worktree_path} was created on the base branch and "
                f"could not switch to {branch_name}: {detail}"
            )

    def start_or_poll_worktree(
        self,
        *,
        repo_id: str,
        branch_name: str,
        base_branch: str,
        task_name: str,
        environment: str | None = None,
    ) -> dict[str, Any]:
        """Return {"status": "ready", ...worktree info} or {"status": "pending", ...}.

        Raises OrcaError when creation failed; the next call starts a fresh attempt.
        `environment` names a paired Orca machine; its selectors come back prefixed.
        """
        with self._worktree_lock:
            pending = self._pending_worktrees.get(branch_name)
            if pending is None:
                existing = self._find_task_worktree(
                    repo_id=repo_id, branch_name=branch_name, environment=environment
                )
                if existing:
                    return existing
                return self._start_worktree_create(
                    repo_id=repo_id,
                    branch_name=branch_name,
                    base_branch=base_branch,
                    task_name=task_name,
                    environment=environment,
                )
            environment = pending.get("environment") or environment

            elapsed = int(time.monotonic() - pending["started"])

            def recover() -> dict[str, Any] | None:
                try:
                    return self._recover_task_worktree(
                        repo_id=repo_id,
                        branch_name=branch_name,
                        base_branch=base_branch,
                        task_name=task_name,
                        since_wall=float(pending.get("started_wall") or time.time()),
                        environment=environment,
                    )
                except OrcaError:
                    self._drop_pending(branch_name)
                    raise

            if pending.get("awaiting_registration"):
                # The CLI gave up waiting but Orca keeps checking out. Never start a
                # second checkout; wait for the worktree to show up instead.
                recovered = recover()
                if recovered:
                    self._drop_pending(branch_name)
                    return recovered
                if elapsed < self.WORKTREE_CREATE_MAX_SECONDS:
                    return {"status": "pending", "elapsed_seconds": elapsed}
                self._drop_pending(branch_name)
                raise OrcaError(
                    f"orca worktree create for {branch_name} did not finish within {elapsed}s: "
                    f"{pending.get('cli_error', '')}"
                )

            proc: subprocess.Popen = pending["proc"]
            rc = proc.poll()
            if rc is None:
                if elapsed < self.WORKTREE_CREATE_MAX_SECONDS:
                    return {"status": "pending", "elapsed_seconds": elapsed}
                proc.kill()
                proc.wait(timeout=10)
                rc = -1

            out_text = self._read_and_remove(pending["stdout"])
            err_text = self._read_and_remove(pending["stderr"])
            if rc not in (0, -1) and _is_runtime_timeout(out_text + err_text):
                pending["awaiting_registration"] = True
                pending["cli_error"] = (err_text or out_text).strip()[:300]
                self._save_pending()
                recovered = recover()
                if recovered:
                    self._drop_pending(branch_name)
                    return recovered
                return {"status": "pending", "elapsed_seconds": elapsed}

            if rc == 0:
                try:
                    payload = json.loads(out_text) if out_text.strip() else {}
                except json.JSONDecodeError:
                    payload = {}
                if payload.get("ok") is not False:
                    info = self._worktree_info_from_create(payload.get("result") or {}, branch_name, environment)
                    if info and info["branch_name"] != base_branch:
                        self._drop_pending(branch_name)
                        return info
                    if info and info.get("worktree_path"):
                        # Created on the base branch: an agent must never work there.
                        self._drop_pending(branch_name)
                        self._create_task_branch(info["worktree_path"], branch_name, environment)
                        return {**info, "branch_name": branch_name, "repaired_branch": True}

            # The CLI may fail or print nothing even though Orca finished the checkout.
            recovered = recover()
            self._drop_pending(branch_name)
            if recovered:
                return recovered
            detail = (err_text or out_text).strip()[:400] or f"exit code {rc}"
            if rc == -1:
                detail = f"timed out after {elapsed}s; {detail}"
            raise OrcaError(f"orca worktree create for {branch_name} failed: {detail}")

    def _start_worktree_create(
        self, *, repo_id: str, branch_name: str, base_branch: str, task_name: str,
        environment: str | None = None,
    ) -> dict[str, Any]:
        args = [
            "worktree", "create",
            "--repo", f"id:{repo_id}",
            "--branch", branch_name,
            "--base-branch", base_branch,
            "--name", task_name,
            "--no-parent",
            "--json",
            *self._env_args(environment),
        ]
        # Write output to files: a pipe nobody reads could fill up and stall the CLI.
        out_fd, out_path = tempfile.mkstemp(prefix="agenthq-wt-", suffix=".out")
        err_fd, err_path = tempfile.mkstemp(prefix="agenthq-wt-", suffix=".err")
        with os.fdopen(out_fd, "wb") as out_f, os.fdopen(err_fd, "wb") as err_f:
            proc = subprocess.Popen(
                _resolve_cmd(self.orca_bin, args),
                stdout=out_f,
                stderr=err_f,
                stdin=subprocess.DEVNULL,
            )
        self._pending_worktrees[branch_name] = {
            "proc": proc,
            "started": time.monotonic(),
            "started_wall": time.time(),
            "stdout": out_path,
            "stderr": err_path,
            "environment": environment,
        }
        self._save_pending()
        return {"status": "pending", "elapsed_seconds": 0, "started": True}

    # Pending checkouts are saved to disk so a server restart does not forget a
    # checkout Orca is still running and start a duplicate one.
    def _pending_file(self) -> Path:
        return Path(self.root_dir) / "data" / "pending_worktrees.json"

    def _save_pending(self) -> None:
        data = {
            branch: {
                "started_wall": p.get("started_wall", time.time()),
                "cli_error": p.get("cli_error", ""),
                "environment": p.get("environment"),
            }
            for branch, p in self._pending_worktrees.items()
        }
        path = self._pending_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass

    def _load_pending(self) -> None:
        """Restore checkouts started before a restart as 'awaiting registration'."""
        try:
            data = json.loads(self._pending_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        now_wall, now_mono = time.time(), time.monotonic()
        for branch, entry in (data or {}).items():
            started_wall = float(entry.get("started_wall") or 0)
            age = now_wall - started_wall
            if 0 <= age < self.WORKTREE_CREATE_MAX_SECONDS:
                self._pending_worktrees[branch] = {
                    "proc": None,
                    "started": now_mono - age,
                    "started_wall": started_wall,
                    "awaiting_registration": True,
                    "cli_error": entry.get("cli_error") or "restored after restart",
                    "environment": entry.get("environment"),
                }

    STALE_OUTPUT_SECONDS = 60 * 60

    @classmethod
    def _sweep_stale_output_files(cls) -> None:
        """Delete output files of background checkouts and removals lost in a restart.

        After a restart the bridge no longer knows these paths, so nothing else
        removes them. A live command is younger than its max wait (35 min), so a
        file older than an hour is never in use.
        """
        cutoff = time.time() - cls.STALE_OUTPUT_SECONDS
        tmp_dir = Path(tempfile.gettempdir())
        for pattern in ("agenthq-wt-*", "agenthq-rm-*"):
            for path in tmp_dir.glob(pattern):
                try:
                    if path.is_file() and path.stat().st_mtime < cutoff:
                        path.unlink()
                except OSError:
                    pass

    def _drop_pending(self, branch_name: str) -> None:
        if self._pending_worktrees.pop(branch_name, None) is not None:
            self._save_pending()

    def _worktree_info_from_create(
        self, res: dict[str, Any], branch_name: str, environment: str | None = None
    ) -> dict[str, Any] | None:
        wt = res.get("worktree") or res
        wt_git = wt.get("git") or {}
        wt_id = wt.get("id") or res.get("worktreeId")
        wt_path = wt.get("path") or res.get("path")
        if not wt_id and not wt_path:
            return None
        actual_branch = (
            self._strip_refs_heads(wt.get("branch") or wt_git.get("branch") or res.get("branch"))
            or branch_name
        )
        return {
            "status": "ready",
            "worktree_path": wt_path,
            "worktree_selector": with_env(environment, f"id:{wt_id}" if wt_id else f"path:{wt_path}"),
            "branch_name": actual_branch,
            "reused": False,
        }

    @staticmethod
    def _read_and_remove(path: str) -> str:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return ""
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    # Background worktree removal ---------------------------------------------------
    # Deleting a Unity worktree (Library included) can take minutes, so it runs in the
    # background like creation and later ticks poll it.
    WORKTREE_REMOVE_MAX_SECONDS = 30 * 60

    def start_or_poll_worktree_removal(self, *, key: str, worktree_selector: str) -> dict[str, Any]:
        """Remove an Orca worktree, its terminals and (if merged) its local branch.

        Returns {"status": "pending" | "done" | "error", ...}. Orca keeps a branch it
        cannot prove is merged, so --delete-branch never drops unmerged work.
        """
        environment, worktree_selector = split_env(worktree_selector)
        with self._worktree_lock:
            entry = self._pending_removals.get(key)
            if entry is None:
                args = [
                    "worktree", "rm",
                    "--worktree", worktree_selector,
                    "--force",
                    "--delete-branch",
                    "--json",
                    *self._env_args(environment),
                ]
                out_fd, out_path = tempfile.mkstemp(prefix="agenthq-rm-", suffix=".out")
                err_fd, err_path = tempfile.mkstemp(prefix="agenthq-rm-", suffix=".err")
                with os.fdopen(out_fd, "wb") as out_f, os.fdopen(err_fd, "wb") as err_f:
                    proc = subprocess.Popen(
                        _resolve_cmd(self.orca_bin, args),
                        stdout=out_f,
                        stderr=err_f,
                        stdin=subprocess.DEVNULL,
                    )
                self._pending_removals[key] = {
                    "proc": proc,
                    "started": time.monotonic(),
                    "stdout": out_path,
                    "stderr": err_path,
                }
                return {"status": "pending", "started": True}

            proc = entry["proc"]
            elapsed = int(time.monotonic() - entry["started"])
            rc = proc.poll()
            if rc is None:
                if elapsed < self.WORKTREE_REMOVE_MAX_SECONDS:
                    return {"status": "pending", "elapsed_seconds": elapsed}
                proc.kill()
                proc.wait(timeout=10)
                rc = -1

            self._pending_removals.pop(key, None)
            out_text = self._read_and_remove(entry["stdout"])
            err_text = self._read_and_remove(entry["stderr"])
            payload: dict[str, Any] = {}
            if out_text.strip():
                try:
                    payload = json.loads(out_text)
                except json.JSONDecodeError:
                    payload = {}
            if rc == 0 and payload.get("ok") is not False:
                return {"status": "done", "result": payload.get("result") or {}}
            err = payload.get("error") or {}
            detail = err.get("message") or (err_text or out_text).strip()[:400] or f"exit code {rc}"
            if rc == -1:
                detail = f"timed out after {elapsed}s; {detail}"
            return {"status": "error", "detail": detail, "code": err.get("code")}

    def attach_mr_reference(self, worktree_selector: str, mr_url: str) -> dict[str, Any]:
        environment, worktree_selector = split_env(worktree_selector)
        return self._orca(
            ["reference", "add", mr_url, "--worktree", worktree_selector, "--json"],
            environment=environment,
        ).get("result", {})

    def compose_prompt(
        self,
        *,
        task: Task,
        project: dict[str, Any],
        resolved_role: ResolvedRole,
        run_dir: Path,
        comments: list[Comment] | None = None,
        extra_sections: dict[str, str] | None = None,
        agent_result_path: str | None = None,
    ) -> tuple[Path, Path]:
        """Compose a lean, fresh-context prompt.md and target result.json path inside run_dir.

        `agent_result_path` is where the agent writes its result when it runs on
        another machine (relative to its worktree); it then uploads the file.
        """
        run_dir.mkdir(parents=True, exist_ok=True)
        prompt_file = run_dir / "prompt.md"
        result_file = run_dir / "result.json"

        tpl_path = paths.prompt_file(self.root_dir, resolved_role.prompt_path)
        if tpl_path.exists():
            template = tpl_path.read_text(encoding="utf-8")
        else:
            template = f"# Role: {resolved_role.title}\nWrite JSON output to {{result_json_path}}.\n"

        ptype = infer_project_type(project)
        is_unity = ptype == "unity"
        unity_root = str(project.get("unity_root") or "").strip().strip("/\\")
        unity_assets_prefix = f"{unity_root}/Assets/" if unity_root else "Assets/"

        protected = [str(p) for p in (project.get("protected_paths") or [])]
        protected_list = (
            "\n  - Protected paths in this project: " + ", ".join(f"`{p}`" for p in protected)
            if protected
            else ""
        )

        if is_unity:
            project_context_extra = (
                f"- Project Type: Unity Game (`unity_root`: `{unity_root or '.'}`, "
                f"editor: `{project.get('unity_version') or 'unknown'}`)"
            )
            domain_implement_rules = (
                "- **UNITY & TEST SAFETY**:\n"
                f"  - Preserve `.meta` files and asset GUIDs. Every new file/folder under `{unity_assets_prefix}` MUST have a valid `.meta` file with a unique 32-hex GUID; every deleted/moved asset must have its `.meta` handled cleanly (no orphan `.meta` files).\n"
                "  - NEVER delete, comment out, or `[Ignore]` existing tests.\n"
                "  - For bugfixes, apply **Reproduce First** when a C#/EditMode test is applicable.\n"
                "  - NEVER edit files in protected vendor/generated directories unless explicitly authorized in `spec.md` or listed under `Authorized Protected Paths`."
                + protected_list
                + "\n  - Unity re-saves some plugin assets (for example `IngameDebugConsole.prefab`) when it opens or compiles the project. "
                "Before every commit, check `git diff --name-only origin/"
                f"{task.base_branch}...HEAD` and `git status`, and undo such unintended changes with "
                f"`git checkout origin/{task.base_branch} -- <path>`. Never `git add -A` blindly."
                "\n  - NEVER build a player (APK, AAB, IPA, Windows build) in this worktree: it fills the disk with "
                "`Library/Bee`. To check your work, let Unity compile in batch mode (`-batchmode -quit`) or run "
                "EditMode tests. Player builds happen in GitLab CI and on the owner's machine."
                "\n  - Agent Swarm writes `Assets/csc.rsp` (CI scripting defines such as `ENABLE_MAX_SDK`) so the "
                "project compiles like in CI. It is ignored by git; never commit it or its `.meta`."
            )
            review_checklist_name = "Unity Game Dev Checklist"
            domain_review_checklist = (
                "## Unity Game Dev Review Checklist\n"
                "1. **Spec Compliance**: Every requirement in `spec.md` (or task description) is met without scope creep.\n"
                "2. **Unity `.meta` & Serialization**: No missing/orphan `.meta`, no unintended serialized field renames (`[FormerlySerializedAs]` needed if renamed), no accidental Inspector wiring breaks.\n"
                "3. **Runtime Safety & Mobile Perf**: Proper `UnityEngine.Object` lifetime/null checks, no unnecessary per-frame GC allocations in `Update()`/`FixedUpdate()`, events/DOTween/coroutines cleaned up on `OnDisable`/`OnDestroy`.\n"
                "4. **Playable / SDK Guardrails**: `UNITY_LUNA` branches, `luna.json`, `ProjectSettings/`, `Packages/manifest.json`, `AndroidManifest.xml`, and `mainTemplate.gradle` respected; no unauthorized edits in protected vendor directories.\n"
                "5. **Test Integrity**: No deleted, ignored, or weakened tests."
            )
            domain_ci_rules = (
                "Diagnose and fix the actual build, import, `.meta`/GUID, or test failure without altering the approved feature goal."
            )
            manual_checklist_example = "Open scene X in Unity portrait mode and verify touch interaction Y"
        else:
            type_desc = "Web / Software Application" if ptype == "web" else "Software Project"
            project_context_extra = f"- Project Type: {type_desc}"
            domain_implement_rules = (
                "- **CODE, BUILD & TEST SAFETY**:\n"
                "  - Follow exact build, lint, typecheck, codegen, and migration commands documented in `AGENTS.md` (e.g. `go test`, `golangci-lint`, `sqlc`, `pnpm typecheck`, `pnpm lint`, `pnpm test`, `pytest`).\n"
                "  - NEVER delete, comment out, or skip existing tests (`t.Skip`, `test.skip`, `it.skip`, `xit`, `@pytest.mark.skip`, etc.).\n"
                "  - For bugfixes, apply **Reproduce First** by adding/updating an automated regression test.\n"
                "  - Highlight edits to `.gitlab-ci.yml`, Docker/deploy scripts, database migrations, or dependency manifests (`go.mod`, `package.json`) in `notes_for_reviewer`."
            )
            review_checklist_name = "Software / Web Engineering Checklist"
            domain_review_checklist = (
                "## Software / Web Engineering Review Checklist\n"
                "1. **Spec Compliance**: Every requirement in `spec.md` (or task description) is met without scope creep.\n"
                "2. **Correctness, Types & Generated Code**: Strong types, clean error handling, edge cases covered, and generated artifacts/schemas (e.g. `sqlc`, API types, migrations) kept in sync.\n"
                "3. **Security & Secrets**: Proper input validation, auth/permission checks, and zero leaked secrets (`.env*`, keys, tokens).\n"
                "4. **Build, Migrations & Deploy Guardrails**: CI pipelines (`.gitlab-ci.yml`), Dockerfiles, `deploy/`, and database migrations reviewed carefully for backwards compatibility.\n"
                "5. **Test Integrity**: No deleted, skipped (`t.Skip`, `test.skip`, `it.skip`, `@pytest.mark.skip`), or weakened tests."
            )
            domain_ci_rules = (
                "Diagnose and fix the actual compile, lint, typecheck, codegen (e.g. sqlc), migration, or test failure without altering the approved feature goal."
            )
            manual_checklist_example = (
                "Open the affected page/endpoint and verify the main user flow and error state"
            )

        replacements = {
            "{{task_id}}": task.id,
            "{{project_name}}": project.get("name", task.project_slug),
            "{{project_slug}}": task.project_slug,
            "{{project_type}}": ptype,
            "{{project_context_extra}}": project_context_extra,
            "{{domain_implement_rules}}": domain_implement_rules,
            "{{review_checklist_name}}": review_checklist_name,
            "{{domain_review_checklist}}": domain_review_checklist,
            "{{domain_ci_rules}}": domain_ci_rules,
            "{{manual_checklist_example}}": manual_checklist_example,
            "{{workflow_id}}": task.workflow_id,
            "{{task_title}}": task.title,
            "{{base_branch}}": task.base_branch,
            "{{branch_name}}": task.branch_name or "(read-only / base)",
            "{{unity_root}}": unity_root,
            "{{result_json_path}}": agent_result_path or str(result_file).replace("\\", "/"),
        }
        rendered = template
        for k, v in replacements.items():
            rendered = rendered.replace(k, v)

        sections: list[str] = [rendered.strip(), "", "---", "## Task Description", task.description or "(none)"]

        if comments:
            sections.append("")
            sections.append("## Conversation / Clarifications / Feedback")
            for c in comments:
                sections.append(f"- [{c.created_at}] **{c.author}** ({c.kind}): {c.body}")

        # Project override file stored outside company repo
        override_path = self.root_dir / "projects" / task.project_slug / "AGENTS.override.md"
        if override_path.exists():
            sections.append("")
            sections.append("## Agent Swarm Project Override Rules")
            sections.append(override_path.read_text(encoding="utf-8").strip())

        # Reference authoritative repo context files without loading huge secrets
        repo_path = Path(project["local_path"])
        ctx_names = project.get("context_files") or []
        if ctx_names:
            sections.append("")
            sections.append("## Authoritative Repository Context Paths (Read directly in worktree)")
            for fname in ctx_names:
                fpath = repo_path / fname
                if fpath.exists():
                    sections.append(f"- `{fname}` (present in repository root)")

        if task.spec_path and Path(task.spec_path).exists():
            sections.append("")
            sections.append("## Approved Specification (spec.md)")
            sections.append(Path(task.spec_path).read_text(encoding="utf-8").strip())

        if task.plan_path and Path(task.plan_path).exists() and resolved_role.role_id in ("implementer", "ci_fixer"):
            sections.append("")
            sections.append("## Implementation Plan (plan.md)")
            sections.append(Path(task.plan_path).read_text(encoding="utf-8").strip())

        allowed_paths = list(getattr(task, "allowed_protected_paths", None) or [])
        if allowed_paths:
            sections.append("")
            sections.append("## Authorized Protected Paths")
            sections.append(
                "The human owner explicitly authorized this task to modify these protected paths "
                "(and everything under them). All other protected paths stay off-limits; "
                "secret/credential files are never allowed."
            )
            sections.extend(f"- `{p}`" for p in allowed_paths)

        for title, body in (extra_sections or {}).items():
            if body:
                sections.append("")
                sections.append(f"## {title}")
                sections.append(body.strip())

        sections.append("")
        sections.append("## Output Language Requirement")
        sections.append(
            "- Write all human-facing prose (`spec_markdown`, `plan_markdown`, `research_markdown`, "
            "`summary`, `clarifications`, `blocking_issues`, `non_blocking_notes`, "
            "`manual_playtest_checklist`, `notes_for_reviewer`, `root_cause`, `subtasks[].title`, "
            "`subtasks[].acceptance`, `questions[].question`, `questions[].options`) in **natural, concise "
            "Vietnamese (Tiếng Việt)** so the reviewer can read quickly.\n"
            "- Keep JSON keys, enum values (`ready`, `need_input`, `completed`, `blocked`, `APPROVE`, `REQUEST_CHANGES`), "
            "file paths, class/method/symbol names, Git branch names, and shell commands exact/verbatim."
        )

        if resolved_role.role_id in INTERVIEW_ROLES:
            sections.append("")
            sections.append("## Talking With The Owner (Orca chat)")
            sections.append(
                PLAN_INTERVIEW_RULES
                if resolved_role.role_id in ("planner", "solo_director")
                else WORK_INTERVIEW_RULES
            )

        if resolved_role.role_id in OWNER_BRIEF_ROLES:
            sections.append("")
            sections.append("## Owner Brief (for a person who does not read code)")
            sections.append(OWNER_BRIEF_RULES)

        sections.append("")
        sections.append("## Secret Protection Reminder")
        if is_unity:
            sections.append(
                "NEVER inspect, print, copy, or commit `*.keystore`, `*keystore_info*`, `*.jks`, `*.p12`, or real `.env*` files (`.env.example` is safe)."
            )
        else:
            sections.append(
                "NEVER inspect, print, copy, or commit `.env`, `.env.local`, `.env.prod*`, "
                "`*.pem`, `*.key`, `*.p12`, `*.keystore`, `*credentials*.json`, or `*secret*.json` (`.env.example` is safe)."
            )

        prompt_file.write_text("\n".join(sections) + "\n", encoding="utf-8")
        return prompt_file, result_file

    def launch_role_agent(
        self,
        *,
        worktree_selector: str,
        resolved_role: ResolvedRole,
        prompt_file: Path,
        result_file: Path,
        dry_run: bool = False,
        remote_api: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Launch official CLI via Orca (or standalone CLI binary) with concise prompt pointer.

        A selector prefixed with `@<environment>/` launches on that paired machine;
        `remote_api` ({url, token}) then tells the agent how to fetch its prompt
        and upload its result, since the files live on this machine.
        """
        environment, worktree_selector = split_env(worktree_selector)
        if environment and remote_api:
            prompt_pointer = remote_prompt_pointer(resolved_role.role_id, remote_api)
        else:
            prompt_pointer = (
                f"You are acting as Agent Swarm role `{resolved_role.role_id}`. "
                f"Read full instructions and context in `{str(prompt_file).replace(chr(92), '/')}` "
                f"and write the required JSON result to `{str(result_file).replace(chr(92), '/')}`."
            )

        if resolved_role.launch_mode == "orca":
            if not resolved_role.orca_agent:
                raise OrcaError(f"Provider {resolved_role.provider_id} missing orca_agent")
            args = [
                "agent",
                "launch",
                "--agent",
                resolved_role.orca_agent,
                "--worktree",
                worktree_selector,
                "--prompt",
                prompt_pointer,
                "--json",
            ]
            if resolved_role.model:
                args.extend(["--model", resolved_role.model])
                if resolved_role.effort:
                    args.extend(["--effort", resolved_role.effort])
            args.extend(self._env_args(environment))
            # Roles that interview the owner open as a chat, which is where the owner answers.
            chat_args = args + ["--surface", "chat"] if resolved_role.role_id in INTERVIEW_ROLES else args
            cmd = _resolve_cmd(self.orca_bin, chat_args)
            if dry_run:
                return {"dry_run": True, "argv": cmd, "session_id": None}

            try:
                payload = self._run_orca(chat_args, timeout=60).get("result", {})
            except OrcaError as exc:
                # `--surface chat` is refused before anything starts when this agent
                # cannot open as a chat; fall back to the user's own setting.
                # Only read Orca's own message: the command line itself contains "chat".
                detail = str(exc).rsplit(" failed", 1)[-1].lower()
                if chat_args is args or _is_runtime_timeout(str(exc)) or "chat" not in detail:
                    raise
                payload = self._run_orca(args, timeout=60).get("result", {})
            launch = payload.get("launch") or {}
            # `orca agent launch` returns result.outcome; `worktree create --agent`
            # nests it under result.launch.outcome.
            outcome = launch.get("outcome") or payload.get("outcome") or {}
            receipt = launch.get("receipt") or {}
            chat_id = None
            if str(outcome.get("kind") or "").lower() in ("structured", "chat"):
                # A chat has no terminal handle; its Orca session ID is what
                # `agent show/read` and `orchestration send` take.
                chat_id = outcome.get("orcaSessionId") or outcome.get("sessionId") or launch.get("orcaSessionId")
            session_id = (
                chat_id
                or outcome.get("handle")
                or outcome.get("orcaSessionId")
                or outcome.get("sessionId")
                or launch.get("orcaSessionId")
                or launch.get("handle")
                or receipt.get("handle")
                or payload.get("orcaSessionId")
                or payload.get("agentTerminalHandle")
                or payload.get("handle")
            )
            return {
                "dry_run": False,
                "argv": cmd,
                "session_id": with_env(environment, session_id) if session_id else session_id,
                "raw": payload,
            }

        if resolved_role.launch_mode == "cli":
            if environment:
                raise OrcaError("launch_mode cli cannot start an agent on another machine")
            if not resolved_role.cli_binary:
                raise OrcaError(f"Provider {resolved_role.provider_id} missing cli_binary")
            args = ["-p", prompt_pointer]
            if resolved_role.model:
                args.extend(["--model", resolved_role.model])
            cmd = _resolve_cmd(resolved_role.cli_binary, args)
            if dry_run:
                return {"dry_run": True, "argv": cmd, "session_id": None}
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"dry_run": False, "argv": cmd, "session_id": f"pid:{proc.pid}"}

        raise OrcaError(f"Unsupported launch_mode: {resolved_role.launch_mode}")

    def close_agent_terminal(self, session_id: str | None) -> bool:
        """Close the Orca terminal (and the agent CLI in it) of a finished run.

        Only terminal handles are closed; chat sessions and pid: launches are left
        alone. Returns True when Orca closed the terminal.
        """
        environment, handle = split_env(session_id)
        if not handle or not handle.startswith("term_"):
            return False
        try:
            self._orca(["terminal", "close", "--terminal", handle, "--json"], timeout=30, environment=environment)
            return True
        except (OrcaError, subprocess.SubprocessError, OSError):
            return False  # already closed, or Orca restarted and forgot the handle

    def inspect_agent(self, session_id: str) -> dict[str, Any]:
        environment, session_id = split_env(session_id)
        return self._orca(["agent", "show", session_id, "--json"], environment=environment).get("result", {})

    def read_agent(self, session_id: str) -> dict[str, Any]:
        environment, session_id = split_env(session_id)
        return self._orca(["agent", "read", session_id, "--json"], environment=environment).get("result", {})

    # -- live session state ---------------------------------------------

    @staticmethod
    def _orca_session_key(session_id: str) -> str:
        return str(session_id).removeprefix("orca_session_id:")

    def session_state(self, session_id: str) -> dict[str, Any]:
        """Where an agent session is and whether it is working.

        Returns {present, state, kind, orca_session_id, worktree_id, last_message}.
        `present` is False once the session is closed, None when Orca cannot say.
        `state` is Orca's last known turn state ("working", "done", ...) or "".
        A `term_...` handle is matched to its agent through the terminal's pane key.
        IDs of a session on a paired machine keep its `@<environment>/` prefix.
        """
        environment, session_id = split_env(session_id)
        info = self._session_state(session_id, environment)
        for key in ("orca_session_id", "worktree_id"):
            if info.get(key):
                info[key] = with_env(environment, info[key])
        return info

    def _session_state(self, session_id: str, environment: str | None) -> dict[str, Any]:
        info: dict[str, Any] = {
            "present": None,
            "state": "",
            "kind": "terminal" if str(session_id).startswith("term_") else "chat",
            "orca_session_id": None,
            "worktree_id": None,
            "last_message": None,
        }
        agents = self._orca(["agent", "list", "--json"], environment=environment).get("result", {}).get("agents", [])
        row: dict[str, Any] | None = None
        if str(session_id).startswith("term_"):
            res = self._orca(
                ["terminal", "list", "--limit", "500", "--json"], environment=environment
            ).get("result", {})
            term = next((t for t in res.get("terminals", []) if t.get("handle") == session_id), None)
            if term is None:
                info["present"] = None if res.get("truncated") else False
                return info
            info["present"] = True
            info["worktree_id"] = term.get("worktreeId")
            pane_key = f"{term.get('tabId')}:{term.get('leafId')}"
            row = next((a for a in agents if a.get("paneKey") == pane_key), None)
        else:
            key = self._orca_session_key(session_id)
            row = next(
                (a for a in agents if a.get("orcaSessionId") == key or key in str(a.get("paneKey") or "")),
                None,
            )
            if row is None:
                places = (
                    self._orca(["agent", "show", f"orca_session_id:{key}", "--json"], environment=environment)
                    .get("result", {})
                    .get("places")
                    or []
                )
                row = places[0] if places else None
                info["present"] = bool(places)
            else:
                info["present"] = True
        if row:
            info["state"] = str(row.get("state") or "").lower()
            info["orca_session_id"] = row.get("orcaSessionId")
            info["worktree_id"] = row.get("worktreeId") or info["worktree_id"]
            info["last_message"] = row.get("lastAssistantMessage")
        return info

    def last_assistant_message(self, orca_session_id: str) -> str | None:
        """Full text of the agent's latest reply (agent list only keeps a preview)."""
        environment, orca_session_id = split_env(orca_session_id)
        key = self._orca_session_key(orca_session_id)
        res = self._orca(
            ["agent", "read", f"orca_session_id:{key}", "--limit", "10", "--json"], environment=environment
        )
        for entry in reversed(res.get("result", {}).get("entries") or []):
            if entry.get("kind") == "message" and entry.get("role") == "assistant" and entry.get("text"):
                return str(entry["text"])
        return None

    def open_session(self, session_id: str, worktree_id: str | None) -> None:
        """Bring the agent's workspace (and its terminal tab) to the front in Orca."""
        environment, session_id = split_env(session_id)
        wt_env, worktree_id = split_env(worktree_id)
        environment = environment or wt_env
        if worktree_id and not str(worktree_id).startswith("folder:"):
            self._orca(
                ["worktree", "activate", "--worktree", f"id:{worktree_id}", "--json"],
                timeout=30,
                environment=environment,
            )
        if str(session_id).startswith("term_"):
            self._orca(
                ["terminal", "switch", "--terminal", str(session_id), "--json"], timeout=30, environment=environment
            )

    def read_result_file(self, result_file: Path, fallback_text: str | None = None) -> dict[str, Any] | None:
        if result_file.exists():
            raw = result_file.read_text(encoding="utf-8", errors="replace").strip()
            if raw:
                return json.loads(raw)
        if fallback_text:
            match = RESULT_FENCE_RE.search(fallback_text)
            if match:
                return json.loads(match.group(1))
        return None
