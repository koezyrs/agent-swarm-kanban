"""Small HTTP endpoint that agents on worker machines use to fetch prompts and upload results.

It listens on the LAN (unlike the main API, which stays on 127.0.0.1) and only
knows two routes, each guarded by a random token made for one run:

    GET  /agent/runs/<run_id>/prompt   -> the run's prompt.md
    POST /agent/runs/<run_id>/result   -> saved as the run's result.json

The uploaded result lands where a local agent would have written it, so the
dispatcher collects it the same way.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from engine.db import Database

TOKEN_FILE = "agent_token"
TOKEN_HEADER = "X-Agent-Token"
MAX_RESULT_BYTES = 4 * 1024 * 1024
ROUTE_RE = re.compile(r"^/agent/runs/([A-Za-z0-9._-]{1,120})/(prompt|result)/?$")


def issue_token(run_dir: Path) -> str:
    """Create the run's token file and return the token."""
    run_dir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)
    (run_dir / TOKEN_FILE).write_text(token, encoding="utf-8")
    return token


def run_api_url(base_url: str, run_id: str) -> str:
    return f"{base_url.rstrip('/')}/agent/runs/{run_id}"


def _read_token(run_dir: Path) -> str | None:
    try:
        return (run_dir / TOKEN_FILE).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def parse_result_body(raw: bytes) -> dict[str, Any]:
    """The uploaded result as a JSON object (BOM and a ```json fence are tolerated)."""
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0].strip()
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("result must be a JSON object")
    return data


def _make_handler(db: Database, on_result: Callable[[str], None] | None):
    class AgentApiHandler(BaseHTTPRequestHandler):
        server_version = "AgentSwarm-AgentAPI/1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send(self, status: int, payload: Any, content_type: str = "application/json") -> None:
            body = (
                payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            )
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized_run(self, want: str):
            match = ROUTE_RE.match(self.path.split("?", 1)[0])
            if not match or match.group(2) != want:
                self._send(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
                return None
            run = db.get_run(match.group(1))
            run_dir = Path(run.prompt_path).parent if run and run.prompt_path else None
            expected = _read_token(run_dir) if run_dir else None
            given = (self.headers.get(TOKEN_HEADER) or "").strip()
            if not run or not expected or not hmac.compare_digest(given.encode(), expected.encode()):
                # Same answer for unknown runs and bad tokens.
                self._send(HTTPStatus.FORBIDDEN, {"ok": False, "error": "unknown run or bad token"})
                return None
            return run

        def do_GET(self) -> None:
            run = self._authorized_run("prompt")
            if run is None:
                return
            try:
                body = Path(run.prompt_path).read_bytes()
            except OSError:
                self._send(HTTPStatus.NOT_FOUND, {"ok": False, "error": "prompt missing"})
                return
            self._send(HTTPStatus.OK, body, "text/markdown")

        def do_POST(self) -> None:
            run = self._authorized_run("result")
            if run is None:
                return
            if run.status != "running":
                self._send(HTTPStatus.CONFLICT, {"ok": False, "error": f"run is {run.status}, result not accepted"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > MAX_RESULT_BYTES:
                self._send(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "empty or too large body"})
                return
            try:
                data = parse_result_body(self.rfile.read(length))
            except (ValueError, json.JSONDecodeError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"invalid JSON: {exc}"[:300]})
                return
            result_path = Path(run.result_path) if run.result_path else Path(run.prompt_path).parent / "result.json"
            tmp = result_path.with_suffix(".upload.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, result_path)
            if on_result:
                try:
                    on_result(run.run_id)
                except Exception:
                    pass
            self._send(HTTPStatus.OK, {"ok": True})

    return AgentApiHandler


def create_agent_api_server(
    db: Database,
    *,
    host: str = "0.0.0.0",
    port: int = 8788,
    on_result: Callable[[str], None] | None = None,
) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), _make_handler(db, on_result))
    server.daemon_threads = True
    return server
