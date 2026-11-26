"""Deterministic GitLab CI log extractor (Unity/C#, Go, TypeScript/JS, Python, Docker) + normalized error signature hasher."""

from __future__ import annotations

import hashlib
import re

from engine.models import ExtractedCILog

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
TIMESTAMP_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b")
CLOCK_RE = re.compile(r"\b\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\b")
HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")
DURATION_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|sec|seconds|minutes)\b", re.I)
WIN_PATH_PREFIX_RE = re.compile(r"[A-Za-z]:[/\\](?:[^/\\\s]+[/\\])*?(?=Assets[/\\]|Packages[/\\])")
GITLAB_BUILD_PREFIX_RE = re.compile(r"/builds/[^/\s]+/[^/\s]+/")

ERROR_PATTERNS = [
    # Unity / C# / NUnit / Gradle
    re.compile(r"\berror\s+CS\d{4}\s*:", re.I),
    re.compile(r"\bScripts have compiler errors\b", re.I),
    re.compile(r"\bBuildFailedException\b"),
    re.compile(r"\bError building Player\b", re.I),
    re.compile(r"\bNullReferenceException\b"),
    re.compile(r"\bMissingReferenceException\b"),
    re.compile(r"\bAsset import failed\b", re.I),
    re.compile(r"^\s*\[FAIL\]"),
    re.compile(r"\bFailed:\s*\d+", re.I),
    re.compile(r"^\s*Expected:\s*"),
    re.compile(r"^\s*But was:\s*"),
    re.compile(r"^\s*FAILURE:\s*Build failed with an exception"),
    re.compile(r"^\s*Execution failed for task\b"),
    re.compile(r"\bLuna\b.*\berror\b", re.I),
    re.compile(r"\bFATAL\b|\bUnhandled Exception\b", re.I),
    # Go / golangci-lint / race detector
    re.compile(r"^\s*---\s*FAIL:\s+"),
    re.compile(r"^FAIL\t\S+"),
    re.compile(r"\bWARNING:\s*DATA RACE\b"),
    re.compile(r"^panic:\s+"),
    re.compile(r"^\S+\.go:\d+(?::\d+)?:\s+"),
    # TypeScript / Vitest / Jest / Playwright / ESLint / Vite / pnpm
    re.compile(r"\berror\s+TS\d{4}\s*:"),
    re.compile(r"^\s*FAIL\s+\S+"),
    re.compile(r"^\s*[×✕✖]\s+"),
    re.compile(r"\b(?:AssertionError|TypeError|ReferenceError|SyntaxError)\b"),
    re.compile(r"^\s*(?:Expected|Received)\s*:"),
    re.compile(r"^\s*\d+:\d+\s+error\s+"),
    re.compile(r"\b(?:ELIFECYCLE|ERR_PNPM_)\b"),
    re.compile(r"\b(?:Build failed|Failed to compile)\b", re.I),
    # Python / pytest
    re.compile(r"^FAILED\s+\S+"),
    re.compile(r"^E\s{3,}\S"),
    re.compile(r"^Traceback \(most recent call last\):"),
    # Shellcheck / Docker / Docs
    re.compile(r"\bSC\d{4}\b"),
    re.compile(r"^ERROR:\s+failed to solve\b", re.I),
    re.compile(r"\bbroken link\s+", re.I),
]


def _normalize_for_hash(line: str) -> str:
    s = TIMESTAMP_RE.sub("", line)
    s = CLOCK_RE.sub("", s)
    s = HEX_ADDR_RE.sub("0xADDR", s)
    s = DURATION_RE.sub("<DUR>", s)
    s = WIN_PATH_PREFIX_RE.sub("", s)
    s = GITLAB_BUILD_PREFIX_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def extract_ci_errors(raw_trace: str, max_lines: int = 150) -> ExtractedCILog:
    """Strip ANSI codes, extract focused error context lines (<= max_lines), and hash signature."""
    cleaned = ANSI_RE.sub("", raw_trace or "")
    raw_lines = cleaned.splitlines()
    total_raw = len(raw_lines)

    matched_indices: list[int] = []
    key_lines: list[str] = []
    for idx, line in enumerate(raw_lines):
        if any(pat.search(line) for pat in ERROR_PATTERNS):
            matched_indices.append(idx)
            key_lines.append(line)

    selected_indices: set[int] = set()
    if matched_indices:
        for idx in matched_indices:
            for offset in range(-2, 3):
                cand = idx + offset
                if 0 <= cand < total_raw:
                    selected_indices.add(cand)
        extracted = [raw_lines[i].rstrip() for i in sorted(selected_indices) if raw_lines[i].strip()]
    else:
        non_empty = [ln.rstrip() for ln in raw_lines if ln.strip()]
        extracted = non_empty[-60:]
        key_lines = extracted[-15:]

    if len(extracted) > max_lines:
        extracted = extracted[:max_lines]

    norm_key = "\n".join(_normalize_for_hash(ln) for ln in key_lines if _normalize_for_hash(ln))
    if not norm_key:
        norm_key = "\n".join(_normalize_for_hash(ln) for ln in extracted[-10:])
    sig_hash = hashlib.sha256(norm_key.encode("utf-8")).hexdigest()[:16]

    return ExtractedCILog(
        summary_text="\n".join(extracted),
        error_lines=extracted,
        error_signature_hash=sig_hash,
        total_raw_lines=total_raw,
        extracted_line_count=len(extracted),
    )
