"""The agent's latest message for a task, as the person reads it in the Orca chat.

The "Cần bạn" inbox shows this instead of Agent Swarm's own summary: what the person
needs is usually what the agent last said in its session.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from .db import Database
from .models import RunRecord, Task

CACHE_SECONDS = 45.0
MAX_CHARS = 6000

_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_lock = threading.Lock()


def session_run(db: Database, task: Task) -> RunRecord | None:
    """The run whose Orca session the person would open: the active one, else the latest."""
    if task.active_run_id:
        run = db.get_run(task.active_run_id)
        if run and run.session_id:
            return run
    runs = [r for r in db.list_runs(task.id) if r.session_id]
    if not runs:
        return None
    return max(runs, key=lambda r: r.started_at or "")


def _from_session(orca: Any, run: RunRecord) -> tuple[str | None, bool]:
    """(latest assistant text, session still open) read from Orca."""
    try:
        state = orca.session_state(run.session_id)
    except Exception:
        return None, False
    if state.get("present") is False:
        return None, False
    text = None
    if state.get("orca_session_id"):
        try:
            text = orca.last_assistant_message(state["orca_session_id"])
        except Exception:
            text = None
    return (text or state.get("last_message") or None), True


def agent_message(db: Database, orca: Any, task: Task, *, refresh: bool = False) -> dict[str, Any]:
    run = session_run(db, task)
    if run is None:
        return {"run_id": None, "text": None, "source": None, "session_open": False}
    key = f"{run.run_id}:{run.status}:{run.waiting_since or ''}"
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
    if hit and not refresh and now - hit[0] < CACHE_SECONDS:
        return hit[1]

    text: str | None = None
    source = None
    session_open = False
    if run.status == "running" and run.waiting_message:
        text, source, session_open = run.waiting_message, "chat", True
    else:
        text, session_open = _from_session(orca, run)
        source = "chat" if text else None
    if not text and run.summary:
        text, source = run.summary, "result"
    if not text and run.raw_error:
        text, source = run.raw_error, "error"

    payload = {
        "run_id": run.run_id,
        "role": run.role,
        "provider": run.provider,
        "machine": run.machine,
        "status": run.status,
        "at": run.waiting_since or run.finished_at or run.started_at,
        "text": (text or "").strip()[:MAX_CHARS] or None,
        "source": source,
        "session_open": session_open,
    }
    with _lock:
        _cache[key] = (now, payload)
        if len(_cache) > 500:
            for old in sorted(_cache, key=lambda k: _cache[k][0])[:250]:
                _cache.pop(old, None)
    return payload
