"""Turn the latest agent result files into a short brief a person can review.

Agents already write structured results (reviewer spec checks, blocking issues,
playtest checklists; implementer local checks and notes for the reviewer). The UI
used to show only a one-line summary, so the person could not see what to decide.
This module picks the results that still apply and says why a task stopped.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from engine.models import RunRecord, Task, TaskStatus

IMPLEMENTER_ROLES = ("implementer", "ci_fixer", "solo_director")
MAX_ITEMS = 40
MAX_TEXT = 2000


def _text(value: Any) -> str:
    return str(value or "").strip()[:MAX_TEXT]


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [_text(v) for v in value[:MAX_ITEMS] if _text(v)]


def _read_result(run: RunRecord) -> dict[str, Any] | None:
    if not run.result_path:
        return None
    try:
        data = json.loads(Path(run.result_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _latest_with_result(runs: list[RunRecord], roles: tuple[str, ...]):
    for run in sorted(runs, key=lambda r: r.started_at or "", reverse=True):
        if run.role in roles and run.status != "running":
            result = _read_result(run)
            if result is not None:
                return run, result
    return None, None


def _spec_checks(value: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(value, list):
        return out
    for item in value[:MAX_ITEMS]:
        if isinstance(item, dict) and _text(item.get("criterion")):
            out.append(
                {
                    "criterion": _text(item.get("criterion")),
                    "passed": bool(item.get("passed")),
                    "evidence": _text(item.get("evidence")),
                }
            )
    return out


def classify_stop(task: Task, runs: list[RunRecord]) -> str | None:
    """Why a blocked task stopped, as a stable key the UI can explain."""
    if task.status != TaskStatus.BLOCKED.value:
        return None
    reason = (task.blocked_reason or "").lower()
    last = max(runs, key=lambda r: r.started_at or "", default=None)
    tag = (last.mast_failure_tag or "") if last else ""
    if tag == "human_stopped" or "stopped manually" in reason or reason.startswith("dung theo yeu cau"):
        return "human_stopped"
    if tag == "engine_error" or "could not handle the result" in reason:
        return "engine_error"
    if tag == "launch_failed" or "could not launch" in reason:
        return "launch_failed"
    if tag == "machine_offline" or reason.startswith("machine_offline"):
        return "machine_offline"
    if "review rounds" in reason:
        # Blocked before the reviewer could look at the newest fix: nothing is open,
        # the fix just was not reviewed.
        impl = max((r for r in runs if r.role in IMPLEMENTER_ROLES), key=lambda r: r.started_at or "", default=None)
        rev = max((r for r in runs if r.role == "reviewer"), key=lambda r: r.started_at or "", default=None)
        if impl is not None and rev is not None and (impl.started_at or "") > (rev.started_at or ""):
            return "fix_not_reviewed"
        return "review_rounds"
    if "guard" in reason:
        return "guard_limit"
    if "wall-clock" in reason or tag == "wall_clock_timeout":
        return "timeout"
    if tag == "worker_blocked" or (last is not None and last.status == "blocked"):
        return "agent_needs_you"
    if "missing_result" in tag or "without writing result" in reason:
        return "missing_result"
    if "circuit" in reason or "duplicate" in reason or "cycle" in reason:
        return "repeated_error"
    return "other"


RISK_LEVELS = ("low", "medium", "high")


def owner_brief(result: dict[str, Any]) -> dict[str, Any] | None:
    """The plain-language brief an agent wrote for a person who does not read code."""
    raw = result.get("owner_brief")
    if not isinstance(raw, dict):
        return None
    risk = _text(raw.get("risk")).lower()
    brief = {
        "summary": _text(raw.get("summary")),
        "risk": risk if risk in RISK_LEVELS else None,
        "risk_reason": _text(raw.get("risk_reason")),
        "open_problems": _str_list(raw.get("open_problems")),
        "decision": _text(raw.get("decision")),
    }
    return brief if brief["summary"] or brief["open_problems"] or brief["decision"] else None


def build_review_brief(task: Task, runs: list[RunRecord]) -> dict[str, Any]:
    impl_run, impl = _latest_with_result(runs, IMPLEMENTER_ROLES)
    rev_run, rev = _latest_with_result(runs, ("reviewer",))

    implementer = None
    if impl_run is not None and impl is not None:
        implementer = {
            "run_id": impl_run.run_id,
            "finished_at": impl_run.finished_at,
            "status": _text(impl.get("status")),
            "summary": _text(impl.get("summary")),
            "local_checks": _str_list(impl.get("local_checks")),
            "notes_for_reviewer": _str_list(impl.get("notes_for_reviewer")),
            "commit_sha": _text(impl.get("commit_sha"))[:40],
            "changed_files_count": len(impl.get("changed_files") or []),
            "owner_brief": owner_brief(impl),
        }

    # A review only applies when no implementer run came after it.
    reviewer = None
    if rev_run is not None and rev is not None and (
        impl_run is None or (rev_run.started_at or "") >= (impl_run.started_at or "")
    ):
        reviewer = {
            "run_id": rev_run.run_id,
            "finished_at": rev_run.finished_at,
            "verdict": _text(rev.get("verdict")).upper(),
            "summary": _text(rev.get("summary")),
            "spec_checks": _spec_checks(rev.get("spec_checks")),
            "blocking_issues": _str_list(rev.get("blocking_issues")),
            "non_blocking_notes": _str_list(rev.get("non_blocking_notes")),
            "manual_playtest_checklist": _str_list(rev.get("manual_playtest_checklist")),
            "owner_brief": owner_brief(rev),
        }

    return {
        "stop_kind": classify_stop(task, runs),
        "implementer": implementer,
        "reviewer": reviewer,
    }


def attention_line(task: Task, brief: dict[str, Any]) -> str | None:
    """One short line for the board card: what the person has to do now."""
    reviewer = brief.get("reviewer") or {}
    implementer = brief.get("implementer") or {}
    if task.status == TaskStatus.READY_FOR_HUMAN.value:
        open_points = len(reviewer.get("blocking_issues") or [])
        base = f"Duyệt MR !{task.mr_iid}" if task.mr_iid else "Duyệt kết quả"
        if reviewer.get("verdict") == "REQUEST_CHANGES" and open_points:
            return f"{base} · reviewer còn {open_points} điểm phải sửa"
        return base
    if task.status == TaskStatus.NEED_INPUT.value:
        return "Trả lời câu hỏi của agent"
    kind = brief.get("stop_kind")
    if kind == "agent_needs_you":
        notes = implementer.get("notes_for_reviewer") or []
        first = notes[0] if notes else implementer.get("summary") or ""
        return "Agent cần bạn: " + (first[:90] + ("…" if len(first) > 90 else ""))
    return {
        "review_rounds": "Hết vòng review tự động · cần bạn quyết định",
        "fix_not_reviewed": "AI đã sửa xong · chờ bạn cho review lại hoặc duyệt",
        "guard_limit": "Guard chặn nhiều lần · xem lỗi",
        "timeout": "Agent chạy quá giờ",
        "human_stopped": "Đã dừng tay · chạy lại khi sẵn sàng",
        "missing_result": "Agent không ghi kết quả",
        "repeated_error": "Lặp cùng một lỗi · cần bạn xem",
        "other": "Bị chặn · xem lý do",
    }.get(kind or "")



# ----------------------------------------------------------------------
# "Cần bạn": one structured request per task that waits on a person
# ----------------------------------------------------------------------

ATTENTION_STATUSES = (
    TaskStatus.NEED_INPUT.value,
    TaskStatus.BLOCKED.value,
    TaskStatus.READY_FOR_HUMAN.value,
)

MAX_QUESTIONS = 12
MAX_OPTIONS = 12


def parse_questions(value: Any) -> list[dict[str, Any]]:
    """Structured choices an agent asks the person to make.

    Accepts [{"id", "question", "options": [...], "multiple": bool}] and keeps only
    well-formed entries, so the UI can render chips instead of free text.
    """
    out: list[dict[str, Any]] = []
    if not isinstance(value, list):
        return out
    seen: set[str] = set()
    for i, item in enumerate(value[:MAX_QUESTIONS]):
        if not isinstance(item, dict):
            continue
        question = _text(item.get("question"))[:500]
        if not question:
            continue
        raw_options = item.get("options") if isinstance(item.get("options"), list) else []
        options = [_text(o)[:120] for o in raw_options[:MAX_OPTIONS] if _text(o)]
        qid = _text(item.get("id"))[:60] or f"q{i + 1}"
        if qid in seen:
            qid = f"{qid}_{i + 1}"
        seen.add(qid)
        out.append(
            {
                "id": qid,
                "question": question,
                "options": options,
                "multiple": bool(item.get("multiple")),
            }
        )
    return out


def format_answers(questions: list[dict[str, Any]], answers: dict[str, Any]) -> str:
    """Turn chip selections into text the agent reads in its next prompt."""
    lines: list[str] = []
    by_id = {q["id"]: q for q in questions}
    for qid, picked in (answers or {}).items():
        values = picked if isinstance(picked, list) else [picked]
        values = [str(v).strip() for v in values if str(v).strip()]
        if not values:
            continue
        question = by_id.get(qid, {}).get("question") or qid
        lines.append(f"- {question}: {', '.join(values)}")
    return "\n".join(lines)


def _latest_result(runs: list[RunRecord]) -> dict[str, Any] | None:
    for run in sorted(runs, key=lambda r: r.started_at or "", reverse=True):
        if run.status == "running":
            continue
        return _read_result(run)
    return None


def latest_questions(runs: list[RunRecord]) -> list[dict[str, Any]]:
    return parse_questions((_latest_result(runs) or {}).get("questions"))


def _last_comment(comments: list[Any], kind: str) -> str:
    for comment in reversed(comments):
        if getattr(comment, "kind", None) == kind:
            return _text(getattr(comment, "body", ""))
    return ""


def _bullets(items: list[str], limit: int = 8) -> str:
    shown = items[:limit]
    text = "\n".join(f"- {item}" for item in shown)
    if len(items) > len(shown):
        text += f"\n- … và {len(items) - len(shown)} điểm khác"
    return text


def _action(action_id: str, label: str, **extra: Any) -> dict[str, Any]:
    return {"id": action_id, "label": label, **{k: v for k, v in extra.items() if v}}


STOP_DETAILS = {
    "guard_limit": "Guard tự động (meta Unity, file được bảo vệ, test) chặn kết quả của agent nhiều lần.",
    "timeout": "Agent chạy quá thời gian cho phép của workflow nên đã bị dừng.",
    "missing_result": "Phiên agent đã kết thúc nhưng không ghi kết quả.",
    "repeated_error": "Cùng một lỗi lặp lại nhiều lần nên hệ thống dừng để tránh tốn lượt chạy.",
    "engine_error": "Agent Swarm gặp lỗi khi xử lý kết quả của agent (thường do GitLab hoặc Orca tạm thời lỗi).",
    "launch_failed": "Không khởi chạy được agent qua Orca.",
    "machine_offline": "Máy thợ đang giữ task này bị mất kết nối.",
    "other": "Task bị chặn.",
}

STOP_TITLES = {
    "guard_limit": "Guard chặn kết quả nhiều lần",
    "timeout": "Agent chạy quá giờ",
    "missing_result": "Agent không ghi kết quả",
    "repeated_error": "Lặp cùng một lỗi",
    "engine_error": "Agent Swarm lỗi khi xử lý kết quả",
    "launch_failed": "Không khởi chạy được agent",
    "machine_offline": "Máy thợ mất kết nối",
    "other": "Task bị chặn",
}


def _build_attention_core(
    task: Task,
    runs: list[RunRecord],
    comments: list[Any] | None = None,
    brief: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """What a person must do for this task now, with the actions that resolve it.

    Returns None when the task does not wait on a person. Every action id is
    handled by engine.task_actions.resolve_task.
    """
    if task.status not in ATTENTION_STATUSES:
        return None
    comments = comments or []
    brief = brief or build_review_brief(task, runs)
    reviewer = brief.get("reviewer") or {}
    implementer = brief.get("implementer") or {}
    latest = _latest_result(runs) or {}
    questions = parse_questions(latest.get("questions"))
    since = task.updated_at

    restart = _action(
        "restart",
        "Làm lại từ đầu",
        danger=True,
        confirm="Làm lại task từ bước đầu? Lịch sử các lượt chạy cũ vẫn được giữ.",
        hint="Bỏ hướng làm hiện tại, AI lên kế hoạch và làm lại từ đầu. Lâu nhất; chỉ dùng khi hướng làm sai hẳn.",
    )

    if task.status == TaskStatus.NEED_INPUT.value:
        question = _last_comment(comments, "clarification_question") or _text(latest.get("summary"))
        return {
            "kind": "answer",
            "title": "Trả lời câu hỏi của agent",
            "detail": question,
            "questions": questions,
            "actions": [
                _action(
                    "answer",
                    "Gửi trả lời",
                    primary=True,
                    needs_text=not questions,
                    optional_text=bool(questions),
                    hint="Agent lập kế hoạch lại với câu trả lời của bạn.",
                ),
                restart,
            ],
            "since": since,
        }

    if task.status == TaskStatus.READY_FOR_HUMAN.value:
        merge_label = f"Merge MR !{task.mr_iid}" if task.mr_iid else "Đánh dấu xong"
        merge_confirm = (
            f"Đưa thay đổi vào bản chính (merge MR !{task.mr_iid} vào {task.base_branch})? Xong hệ thống tự dọn dẹp." if task.mr_iid else "Đánh dấu task đã xong?"
        )
        detail_parts = []
        if reviewer.get("summary"):
            detail_parts.append(reviewer["summary"])
        notes = reviewer.get("non_blocking_notes") or []
        if notes:
            detail_parts.append("**Ghi chú không chặn:**\n" + _bullets(notes, 5))
        return {
            "kind": "approve",
            "title": "AI đã duyệt · chờ bạn duyệt cuối",
            "detail": "\n\n".join(detail_parts) or (implementer.get("summary") or ""),
            "questions": [],
            "actions": [
                _action("merge", merge_label, primary=True, confirm=merge_confirm),
                _action(
                    "request_changes",
                    "Yêu cầu sửa",
                    needs_text=True,
                    hint="Tả bằng lời thường điều bạn thấy chưa ổn. AI sửa rồi kiểm tra lại.",
                ),
            ],
            "since": since,
        }

    # BLOCKED
    kind = brief.get("stop_kind") or classify_stop(task, runs) or "other"
    reason = _text(task.blocked_reason)

    if kind == "agent_needs_you":
        summary = implementer.get("summary") or _text(latest.get("summary")) or reason
        notes = implementer.get("notes_for_reviewer") or []
        detail = summary + (("\n\n" + _bullets(notes, 6)) if notes else "")
        if questions:
            return {
                "kind": "choose",
                "title": "Agent cần bạn chọn",
                "detail": detail,
                "questions": questions,
                "actions": [
                    _action(
                        "reply",
                        "Gửi lựa chọn",
                        primary=True,
                        optional_text=True,
                        hint="Agent tiếp tục với lựa chọn của bạn.",
                    ),
                    _action("rerun", "Chạy lại không trả lời", hint="Dùng khi bạn đã tự xử lý vấn đề."),
                    restart,
                ],
                "since": since,
            }
        short = summary[:90] + ("…" if len(summary) > 90 else "")
        return {
            "kind": "agent_needs_you",
            "title": "Agent cần bạn: " + short,
            "detail": detail,
            "questions": [],
            "actions": [
                _action("reply", "Gửi trả lời", primary=True, needs_text=True),
                _action(
                    "rerun",
                    "Đã xử lý, chạy lại",
                    hint="Ví dụ bạn đã giải phóng ổ đĩa hoặc mở Unity Editor.",
                ),
                restart,
            ],
            "since": since,
        }

    if kind in ("review_rounds", "fix_not_reviewed"):
        issues = reviewer.get("blocking_issues") or []
        approve_skip = _action(
            "approve_without_review",
            "Bỏ qua, chuyển sang duyệt cuối",
            hint="Không sửa nữa. Các vấn đề còn lại sẽ vào bản chính nếu bạn merge.",
        )
        if kind == "fix_not_reviewed":
            return {
                "kind": "fix_not_reviewed",
                "title": "AI đã sửa xong nhưng chưa được review lại",
                "detail": implementer.get("summary") or reason,
                "questions": [],
                "actions": [
                    _action("review_again", "Cho AI review lại", primary=True, hint="Một AI khác hãng kiểm tra bản sửa. Ổn thì task chuyển sang chờ bạn duyệt cuối."),
                    approve_skip,
                    _action("reply", "Gửi hướng dẫn sửa thêm", needs_text=True),
                ],
                "since": since,
            }
        detail = reviewer.get("summary") or reason
        if issues:
            detail += "\n\n**Reviewer còn yêu cầu:**\n" + _bullets(issues)
        title = "Hết vòng review tự động"
        if issues:
            title += f" · reviewer còn {len(issues)} điểm"
        return {
            "kind": "review_limit",
            "title": title,
            "detail": detail,
            "questions": [],
            "actions": [
                _action(
                    "continue_fix",
                    "Cho AI sửa tiếp",
                    primary=True,
                    optional_text=True,
                    hint="AI sửa các vấn đề còn lại, rồi một AI khác kiểm tra thêm một lần.",
                ),
                approve_skip,
                restart,
            ],
            "since": since,
        }

    if kind == "machine_offline":
        return {
            "kind": "stuck",
            "title": STOP_TITLES["machine_offline"],
            "detail": reason.removeprefix("machine_offline:").strip() or STOP_DETAILS["machine_offline"],
            "questions": [],
            "actions": [
                _action(
                    "rerun",
                    "Chờ máy, chạy tiếp khi máy có mạng",
                    primary=True,
                    hint="Task chờ trong hàng đợi và tự chạy lại trên máy cũ khi máy kết nối lại.",
                ),
                _action(
                    "move_machine",
                    "Chạy lại trên máy khác",
                    hint="Làm tiếp từ phần đã push lên GitLab. Phần chưa push trên máy cũ sẽ không có.",
                ),
                restart,
            ],
            "since": since,
        }

    if kind == "human_stopped":
        return {
            "kind": "stopped",
            "title": "Bạn đã dừng task này",
            "detail": reason,
            "questions": [],
            "actions": [
                _action("rerun", "Chạy tiếp", primary=True, hint="Chạy lại bước đang dở."),
                _action("reply", "Gửi hướng dẫn rồi chạy", needs_text=True),
                restart,
            ],
            "since": since,
        }

    detail = STOP_DETAILS.get(kind, STOP_DETAILS["other"])
    if reason:
        detail += "\n\n```\n" + reason[:1500] + "\n```"
    return {
        "kind": "stuck",
        "title": STOP_TITLES.get(kind, STOP_TITLES["other"]),
        "detail": detail,
        "questions": [],
        "actions": [
            _action("rerun", "Chạy lại bước này", primary=True),
            _action("reply", "Gửi hướng dẫn cho AI", needs_text=True),
            restart,
        ],
        "since": since,
    }


# Plain words for each situation, used when the agent did not write an owner brief.
PLAIN_FALLBACK = {
    "answer": "Agent đang lên kế hoạch và cần bạn làm rõ yêu cầu trước khi bắt tay vào làm.",
    "choose": "Agent đã chuẩn bị vài phương án và cần bạn chọn trước khi làm tiếp.",
    "approve": "AI đã làm xong và một AI của hãng khác đã kiểm tra lại, không thấy lỗi nào phải sửa.",
    "review_limit": "AI đã sửa và được kiểm tra lại đủ số lần cho phép, nhưng AI kiểm tra vẫn thấy còn vấn đề.",
    "fix_not_reviewed": "AI đã sửa theo góp ý lần trước, nhưng chưa có AI nào kiểm tra lại bản sửa này.",
    "agent_needs_you": "Agent đã làm hết phần nó tự làm được và cần bạn giúp một việc để đi tiếp.",
    "stopped": "Task đang tạm dừng theo yêu cầu của bạn. Không có gì hỏng.",
}

PLAIN_STUCK = {
    "guard_limit": "AI liên tục đụng vào phần không được phép sửa (ví dụ thư viện bên ngoài hoặc file cấu hình), nên hệ thống chặn lại để bảo vệ dự án.",
    "timeout": "AI làm quá thời gian cho phép nên bị dừng. Thường do việc quá lớn, máy chậm hoặc Unity bị treo.",
    "missing_result": "AI dừng giữa chừng mà không báo cáo kết quả. Thường do phiên AI bị đóng hoặc hết lượt dùng.",
    "repeated_error": "AI gặp cùng một lỗi nhiều lần liền, nên hệ thống dừng để khỏi tốn lượt chạy vô ích.",
    "engine_error": "Hệ thống Agent Swarm gặp lỗi tạm thời (thường do GitLab hoặc Orca). Lỗi này không do task.",
    "launch_failed": "Không mở được phiên AI. Thường do Orca chưa chạy hoặc gói AI đã hết lượt dùng.",
    "machine_offline": "Máy thợ đang làm task này bị mất kết nối (tắt máy, mất mạng hoặc Orca bị tắt). Phần AI đã đẩy lên GitLab vẫn còn.",
    "other": "Task đã dừng lại.",
}

RECOMMEND = {
    "answer": "Trả lời bằng lời thường: bạn muốn người chơi thấy gì, kết quả ra sao. Không cần nói cách làm.",
    "choose": "Chọn phương án bạn thấy hợp nhất. AI lo phần còn lại.",
    "agent_needs_you": "Làm việc agent nhờ (nếu là việc trên máy) rồi bấm nút chính. Không chắc thì ghi bằng lời thường điều bạn muốn.",
    "stopped": "Bấm Chạy tiếp khi bạn sẵn sàng.",
    "fix_not_reviewed": "Nên bấm “Cho AI review lại”: một AI khác sẽ kiểm tra bản sửa giúp bạn, bạn không cần đọc code.",
    "review_limit": "Nên bấm “Cho AI sửa tiếp”. Chỉ chọn bỏ qua khi bạn chấp nhận được các vấn đề còn lại nêu trên.",
}

RECOMMEND_STUCK = {
    "guard_limit": "Bấm chạy lại một lần. Nếu vẫn bị chặn, nhờ người hiểu code xem phần chi tiết kỹ thuật.",
    "timeout": "Kiểm tra máy có đang bận hay Unity có bị treo không, rồi bấm chạy lại.",
    "missing_result": "Bấm chạy lại. Nếu lặp lại, kiểm tra gói AI còn lượt dùng không.",
    "repeated_error": "Đừng chạy lại ngay: nhờ người hiểu code xem phần chi tiết kỹ thuật, hoặc ghi hướng dẫn cho AI.",
    "engine_error": "Bấm chạy lại. Lỗi tạm thời thường tự hết.",
    "launch_failed": "Mở Orca, kiểm tra gói AI còn lượt dùng, rồi bấm chạy lại.",
    "machine_offline": "Nếu máy sẽ sớm bật lại, chọn chờ máy. Nếu không, chạy lại trên máy khác.",
    "other": "Bấm chạy lại. Nếu lặp lại, nhờ người hiểu code xem phần chi tiết kỹ thuật.",
}

# Attention kinds whose detail is a question or request an agent wrote for the person.
_PERSON_FACING = ("answer", "choose", "agent_needs_you", "stopped", "chat")

CHAT_TITLES = {
    "planner": "AI đang phỏng vấn bạn để lên kế hoạch",
    "solo_director": "AI đang phỏng vấn bạn để lên kế hoạch",
}


def chat_attention(task: Task, runs: list[RunRecord]) -> dict[str, Any] | None:
    """The agent of the active run asks the person in its Orca chat and waits.

    The person answers in Orca, not here: the agent keeps its context and can ask
    follow-up questions one at a time.
    """
    if not task.active_run_id:
        return None
    run = next((r for r in runs if r.run_id == task.active_run_id), None)
    if run is None or run.status != "running" or not getattr(run, "waiting_since", None):
        return None
    title = CHAT_TITLES.get(run.role, "AI đang hỏi bạn trong Orca")
    return {
        "kind": "chat",
        "title": title,
        "detail": (run.waiting_message or "").strip()
        or "Agent đã dừng lượt và đang chờ bạn trả lời trong khung chat của nó.",
        "questions": [],
        "actions": [
            _action("open_session", "Mở chat trong Orca"),
            _action(
                "stop",
                "Dừng agent",
                danger=True,
                confirm="Dừng agent này? Cuộc trò chuyện trong Orca vẫn còn, nhưng task sẽ chuyển sang bị chặn.",
            ),
        ],
        "since": run.waiting_since,
        "role": run.role,
        "session_kind": "terminal" if str(run.session_id or "").startswith("term_") else "chat",
        "plain": (
            "Agent đang trò chuyện với bạn trong Orca, hỏi từng câu một. "
            "Bạn trả lời ngay trong khung chat đó; AI nhớ toàn bộ cuộc trò chuyện."
        ),
        "decision": "",
        "recommend": (
            "Bấm “Mở chat trong Orca” trên máy tính rồi trả lời trong khung chat. "
            "Trả lời xong AI tự làm tiếp, không cần quay lại đây."
        ),
        "risk": None,
        "risk_reason": "",
        "open_problems": [],
        "checklist": [],
        "detail_is_technical": False,
    }


def build_attention(
    task: Task,
    runs: list[RunRecord],
    comments: list[Any] | None = None,
    brief: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """What a person must do for this task now, explained for someone who does not read code.

    Adds to the core request: `plain` (what happened, in plain words), `decision`,
    `recommend` (which button and why), `risk`, `risk_reason`, `open_problems`,
    `checklist` and `detail_is_technical` (the UI folds technical detail away).
    """
    chat = chat_attention(task, runs)
    if chat is not None:
        return chat
    brief = brief or build_review_brief(task, runs)
    att = _build_attention_core(task, runs, comments, brief)
    if att is None:
        return None
    kind = att["kind"]
    reviewer = brief.get("reviewer") or {}
    implementer = brief.get("implementer") or {}
    # The independent reviewer's brief wins while its review still applies.
    owner = None
    if kind in ("approve", "review_limit"):
        owner = reviewer.get("owner_brief")
    owner = owner or implementer.get("owner_brief") or {}
    stop_kind = brief.get("stop_kind") or "other"

    if kind == "stuck":
        plain = PLAIN_STUCK.get(stop_kind, PLAIN_STUCK["other"])
        recommend = RECOMMEND_STUCK.get(stop_kind, RECOMMEND_STUCK["other"])
    else:
        plain = owner.get("summary") or PLAIN_FALLBACK.get(kind, "")
        recommend = RECOMMEND.get(kind, "")

    risk = owner.get("risk")
    checklist = (reviewer.get("manual_playtest_checklist") or []) if kind == "approve" else []
    if kind == "approve":
        if risk == "high":
            recommend = (
                "AI đánh giá rủi ro cao: chơi thử kỹ theo danh sách bên dưới trước khi merge. "
                "Thấy gì lạ thì bấm Yêu cầu sửa và tả lại bằng lời thường."
            )
        elif checklist:
            recommend = (
                "Chơi thử nhanh theo danh sách bên dưới. Ổn thì bấm Merge; "
                "thấy gì lạ thì bấm Yêu cầu sửa và tả lại bằng lời thường."
            )
        else:
            recommend = "Bấm Merge để đưa thay đổi vào bản chính."

    open_problems = owner.get("open_problems") or []
    if kind == "review_limit" and not open_problems:
        count = len(reviewer.get("blocking_issues") or [])
        if count:
            open_problems = [f"AI kiểm tra còn {count} điểm cần sửa (xem chi tiết kỹ thuật)."]

    att.update(
        {
            "plain": plain,
            "decision": owner.get("decision") or "",
            "recommend": recommend,
            "risk": risk,
            "risk_reason": owner.get("risk_reason") or "",
            "open_problems": [] if kind == "approve" else open_problems,
            "checklist": checklist,
            "detail_is_technical": kind not in _PERSON_FACING or bool(owner.get("summary")),
        }
    )
    return att


def allowed_actions(attention: dict[str, Any] | None) -> set[str]:
    return {a["id"] for a in (attention or {}).get("actions") or []}


IMAGE_SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                  ".webp": "image/webp", ".gif": "image/gif"}
MAX_IMAGES = 60
MAX_IMAGE_BYTES = 20 * 1024 * 1024


def _inside(path: Path, roots: list[Path]) -> bool:
    for root in roots:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def collect_review_images(task: Task, runs: list[RunRecord], roots: list[Path]) -> list[dict[str, Any]]:
    """Images the latest implementer/reviewer asked the person to look at.

    Each entry: {"index", "label", "group", "source", "path"}. Only existing image
    files under `roots` (the task worktree, its run folders) are returned, so a result
    file cannot make the server read arbitrary files. "path" is server-side only.
    """
    resolved_roots = []
    for root in roots:
        try:
            resolved_roots.append(Path(root).resolve())
        except OSError:
            continue
    if not resolved_roots:
        return []

    sources = []
    impl_run, impl = _latest_with_result(runs, IMPLEMENTER_ROLES)
    if impl is not None:
        sources.append(("implementer", impl))
    rev_run, rev = _latest_with_result(runs, ("reviewer",))
    if rev is not None and (impl_run is None or (rev_run.started_at or "") >= (impl_run.started_at or "")):
        sources.append(("reviewer", rev))

    base = Path(task.worktree_path) if task.worktree_path else None
    images: list[dict[str, Any]] = []
    for source, result in sources:
        entries = result.get("review_images")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if len(images) >= MAX_IMAGES:
                return images
            if isinstance(entry, str):
                entry = {"path": entry}
            if not isinstance(entry, dict) or not _text(entry.get("path")):
                continue
            raw = Path(_text(entry.get("path")))
            candidate = raw if raw.is_absolute() else (base / raw if base else None)
            if candidate is None:
                continue
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if resolved.suffix.lower() not in IMAGE_SUFFIXES or not _inside(resolved, resolved_roots):
                continue
            try:
                if not resolved.is_file() or resolved.stat().st_size > MAX_IMAGE_BYTES:
                    continue
            except OSError:
                continue
            images.append(
                {
                    "index": len(images),
                    "label": _text(entry.get("label"))[:80] or resolved.stem,
                    "group": _text(entry.get("group"))[:120],
                    "source": source,
                    "path": str(resolved),
                }
            )
    return images


THUMB_MAX_SIZE = (480, 240)
_thumb_cache: dict[tuple[str, int, int], bytes] = {}


def make_thumbnail(path: Path) -> bytes | None:
    """Small JPEG preview of a review image, or None when Pillow is unavailable.

    Full-size art is ~600 KB per image; a gallery of 18 over a slow Tailscale link
    timed out and showed broken images. Previews are ~30-50 KB and cached in memory
    per (path, mtime, size).
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _thumb_cache.get(key)
    if cached is not None:
        return cached
    try:
        from io import BytesIO

        from PIL import Image  # optional dependency
    except ImportError:
        return None
    try:
        with Image.open(path) as img:
            img.thumbnail(THUMB_MAX_SIZE)
            if img.mode not in ("RGB", "L"):
                background = Image.new("RGB", img.size, (255, 255, 255))
                background.paste(img, mask=img.convert("RGBA").split()[-1])
                img = background
            out = BytesIO()
            img.save(out, format="JPEG", quality=82, optimize=True)
    except Exception:
        return None
    data = out.getvalue()
    if len(_thumb_cache) > 256:
        _thumb_cache.clear()
    _thumb_cache[key] = data
    return data
