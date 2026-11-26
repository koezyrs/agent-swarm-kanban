from __future__ import annotations

import json
from pathlib import Path

from engine.models import RunRecord, Task
from engine.review_brief import attention_line, build_review_brief, classify_stop


def _run(tmp_path: Path, run_id: str, role: str, started: str, result: dict | None,
         status: str = "completed", tag: str | None = None) -> RunRecord:
    path = tmp_path / f"{run_id}.json"
    if result is not None:
        path.write_text(json.dumps(result), encoding="utf-8")
    return RunRecord(
        run_id=run_id, task_id="HQ-1", role=role, provider="p", orca_agent="a", model="m",
        effort="e", status=status, session_id=None, prompt_path=None, result_path=str(path),
        started_at=started, finished_at=started, duration_seconds=None, verdict=None,
        summary=None, mast_failure_tag=tag, raw_error=None,
    )


def _task(**kw) -> Task:
    base = dict(id="HQ-1", project_slug="p", title="t", description="", workflow_id="w",
                status="ready_for_human", base_branch="develop")
    base.update(kw)
    return Task(**base)


REVIEW = {
    "verdict": "REQUEST_CHANGES",
    "summary": "Almost there",
    "spec_checks": [
        {"criterion": "A", "passed": True, "evidence": "x.cs:1"},
        {"criterion": "B", "passed": False, "evidence": "y.cs:2"},
        "not a dict",
    ],
    "blocking_issues": ["Docs/a.md:10 — fix wait loop", ""],
    "non_blocking_notes": ["nit"],
    "manual_playtest_checklist": ["Open scene", "Press play"],
}


def test_review_after_last_implementer_is_shown_with_open_points(tmp_path: Path):
    runs = [
        _run(tmp_path, "impl-1", "implementer", "2026-01-01T10:00:00", {"status": "completed",
             "summary": "done", "local_checks": ["compile ok"], "commit_sha": "abc", "changed_files": ["a", "b"]}),
        _run(tmp_path, "rev-1", "reviewer", "2026-01-01T11:00:00", REVIEW),
    ]
    task = _task(mr_iid=8)
    brief = build_review_brief(task, runs)
    rev = brief["reviewer"]
    assert rev["verdict"] == "REQUEST_CHANGES"
    assert [c["criterion"] for c in rev["spec_checks"]] == ["A", "B"]
    assert rev["blocking_issues"] == ["Docs/a.md:10 — fix wait loop"]
    assert brief["implementer"]["changed_files_count"] == 2
    assert attention_line(task, brief) == "Duyệt MR !8 · reviewer còn 1 điểm phải sửa"


def test_review_older_than_latest_implementer_is_hidden(tmp_path: Path):
    runs = [
        _run(tmp_path, "rev-1", "reviewer", "2026-01-01T09:00:00", REVIEW),
        _run(tmp_path, "impl-2", "implementer", "2026-01-01T10:00:00", {"status": "blocked",
             "summary": "need art", "notes_for_reviewer": ["Chọn banner A/B/C"]}, status="blocked",
             tag="worker_blocked"),
    ]
    task = _task(status="blocked", blocked_reason="Đã sửa nhưng cần người dùng")
    brief = build_review_brief(task, runs)
    assert brief["reviewer"] is None
    assert brief["stop_kind"] == "agent_needs_you"
    assert attention_line(task, brief) == "Agent cần bạn: Chọn banner A/B/C"


def test_running_and_missing_results_are_ignored(tmp_path: Path):
    runs = [
        _run(tmp_path, "impl-1", "implementer", "2026-01-01T10:00:00", {"status": "completed", "summary": "ok"}),
        _run(tmp_path, "impl-2", "implementer", "2026-01-01T11:00:00", None),
        _run(tmp_path, "impl-3", "implementer", "2026-01-01T12:00:00", {"summary": "partial"}, status="running"),
    ]
    brief = build_review_brief(_task(status="in_progress"), runs)
    assert brief["implementer"]["run_id"] == "impl-1"
    assert brief["stop_kind"] is None


def test_classify_stop_reasons(tmp_path: Path):
    def kind(reason: str, tag: str | None = None, status: str = "completed") -> str | None:
        runs = [_run(tmp_path, "r", "implementer", "2026-01-01T10:00:00", None, status=status, tag=tag)]
        return classify_stop(_task(status="blocked", blocked_reason=reason), runs)

    assert kind("Reached max cross-vendor review rounds (2/2).") == "review_rounds"
    assert kind("Layer 2A guard failed after 5 iterations: x") == "guard_limit"
    assert kind("Run x exceeded 120m wall-clock timeout.") == "timeout"
    assert kind("Stopped manually by human via Agent Swarm UI.") == "human_stopped"
    assert kind("whatever", tag="human_stopped") == "human_stopped"
    assert kind("Cần chọn art", status="blocked", tag="worker_blocked") == "agent_needs_you"
    assert classify_stop(_task(status="in_progress"), []) is None


def test_review_images_only_serve_files_inside_allowed_roots(tmp_path: Path):
    from engine.review_brief import collect_review_images

    wt = tmp_path / "wt"
    (wt / "Docs" / "art").mkdir(parents=True)
    (wt / "Docs" / "art" / "bingsu_A.png").write_bytes(b"\x89PNG A")
    (wt / "Docs" / "art" / "bingsu_B.png").write_bytes(b"\x89PNG B")
    (wt / "notes.txt").write_text("not an image")
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"\x89PNG secret")
    result = {
        "status": "blocked",
        "review_images": [
            {"path": "Docs/art/bingsu_A.png", "label": "A", "group": "exit_bingsu_banner"},
            {"path": "Docs/art/bingsu_B.png", "label": "B", "group": "exit_bingsu_banner"},
            {"path": "../secret.png", "label": "escape"},
            {"path": str(outside), "label": "absolute outside"},
            {"path": "notes.txt", "label": "text"},
            {"path": "Docs/art/missing.png", "label": "missing"},
            "Docs/art/bingsu_A.png",
        ],
    }
    runs = [_run(tmp_path, "impl-1", "implementer", "2026-01-01T10:00:00", result, status="blocked")]
    task = _task(status="blocked", worktree_path=str(wt))
    images = collect_review_images(task, runs, [wt])
    assert [(i["label"], i["group"]) for i in images] == [
        ("A", "exit_bingsu_banner"),
        ("B", "exit_bingsu_banner"),
        ("bingsu_A", ""),
    ]
    assert [i["index"] for i in images] == [0, 1, 2]
    assert all(Path(i["path"]).is_relative_to(wt.resolve()) for i in images)


def test_fix_after_last_review_is_not_reported_as_open_review_points(tmp_path: Path):
    runs = [
        _run(tmp_path, "rev-2", "reviewer", "2026-01-01T09:00:00", REVIEW),
        _run(tmp_path, "impl-3", "implementer", "2026-01-01T10:00:00", {"status": "completed", "summary": "fixed"}),
    ]
    task = _task(status="blocked", blocked_reason="Reached max cross-vendor review rounds (2/2).", mr_iid=2)
    brief = build_review_brief(task, runs)
    assert brief["stop_kind"] == "fix_not_reviewed"
    assert brief["reviewer"] is None
    assert attention_line(task, brief).startswith("AI đã sửa xong")
    runs.append(_run(tmp_path, "rev-3", "reviewer", "2026-01-01T11:00:00", REVIEW))
    assert classify_stop(task, runs) == "review_rounds"
