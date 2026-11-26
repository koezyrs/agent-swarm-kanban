"""Layer 2A Deterministic Guard: prevent agents from deleting, ignoring, or commenting out tests."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from engine.models import GuardIssue, GuardResult


@dataclass(frozen=True)
class _TestLangSpec:
    name: str
    test_def_re: re.Pattern[str]
    ignore_re: re.Pattern[str]
    commented_re: re.Pattern[str]
    extra_syntax_re: re.Pattern[str] | None
    deleted_msg: str
    ignored_msg: str
    commented_msg: str


_LANG_SPECS: dict[str, _TestLangSpec] = {
    "cs": _TestLangSpec(
        name="cs",
        test_def_re=re.compile(r"^\s*\[(?:Unity)?Test(?:Case)?\b"),
        ignore_re=re.compile(r"^\s*\[(?:UnityEngine\.TestTools\.)?Ignore\b"),
        commented_re=re.compile(r"^\s*//+\s*(?:\[(?:Unity)?Test|Assert\.)"),
        extra_syntax_re=re.compile(r"^\s*Assert\."),
        deleted_msg="existing [Test]/[UnityTest] attribute(s)",
        ignored_msg="Added [Ignore] attribute to disable a test.",
        commented_msg="Commented out a [Test] attribute or Assert statement.",
    ),
    "go": _TestLangSpec(
        name="go",
        test_def_re=re.compile(r"^\s*func\s+Test[A-Z0-9_]\w*\s*\("),
        ignore_re=re.compile(r"\b[tb]\.Skip(?:f|Now)?\s*\("),
        commented_re=re.compile(
            r"^\s*//+\s*(?:func\s+Test[A-Z0-9_]\w*\s*\(|[tb]\.(?:Error|Fatal|Fail)|assert\.|require\.)"
        ),
        extra_syntax_re=None,
        deleted_msg="existing Go Test* function(s)",
        ignored_msg="Added t.Skip()/b.Skip() call to disable a Go test.",
        commented_msg="Commented out a Go test or assertion statement.",
    ),
    "js": _TestLangSpec(
        name="js",
        test_def_re=re.compile(r"^\s*(?:test|it)\s*\("),
        ignore_re=re.compile(r"^\s*(?:(?:test|it|describe)\.skip\s*\(|x(?:test|it|describe)\s*\(|test\.fixme\s*\()"),
        commented_re=re.compile(r"^\s*//+\s*(?:(?:test|it)\s*\(|expect\s*\()"),
        extra_syntax_re=None,
        deleted_msg="existing test()/it() case(s)",
        ignored_msg="Added test.skip / it.skip / xtest / fixme to disable a JS/TS test.",
        commented_msg="Commented out a test()/it() case or expect() assertion.",
    ),
    "py": _TestLangSpec(
        name="py",
        test_def_re=re.compile(r"^\s*(?:async\s+)?def\s+test_\w+\s*\("),
        ignore_re=re.compile(r"^\s*(?:@pytest\.mark\.skip\b|@unittest\.skip\b|pytest\.skip\s*\()"),
        commented_re=re.compile(r"^\s*#+\s*(?:(?:async\s+)?def\s+test_\w+|assert\s+)"),
        extra_syntax_re=None,
        deleted_msg="existing test_* function(s)",
        ignored_msg="Added @pytest.mark.skip / @unittest.skip to disable a Python test.",
        commented_msg="Commented out a Python test function or assert statement.",
    ),
}

_JS_TEST_SUFFIXES = (
    ".test.ts",
    ".test.tsx",
    ".spec.ts",
    ".spec.tsx",
    ".test.js",
    ".test.jsx",
    ".spec.js",
    ".spec.jsx",
)


def _spec_for_file(path: str, hunks: list[tuple[str, str]]) -> _TestLangSpec | None:
    lower = path.lower()
    base = Path(lower).name
    if lower.endswith("_test.go"):
        return _LANG_SPECS["go"]
    if lower.endswith(_JS_TEST_SUFFIXES):
        return _LANG_SPECS["js"]
    if (base.startswith("test_") and base.endswith(".py")) or base.endswith("_test.py"):
        return _LANG_SPECS["py"]
    if lower.endswith(".cs"):
        cs_spec = _LANG_SPECS["cs"]
        is_test_file = "test" in lower
        touches_cs_syntax = any(
            cs_spec.test_def_re.search(txt)
            or cs_spec.ignore_re.search(txt)
            or (cs_spec.extra_syntax_re and cs_spec.extra_syntax_re.search(txt))
            for _, txt in hunks
        )
        if is_test_file or touches_cs_syntax:
            return cs_spec
    return None


def _parse_diff_by_file(diff_text: str) -> dict[str, list[tuple[str, str]]]:
    """Return mapping of file_path -> list of ('+'|'-', line_content_without_prefix)."""
    files: dict[str, list[tuple[str, str]]] = {}
    current_file: str | None = None

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                b_path = parts[3]
                if b_path.startswith("b/"):
                    b_path = b_path[2:]
                current_file = b_path
                files.setdefault(current_file, [])
        elif line.startswith("+++ "):
            target = line[4:].strip()
            if target != "/dev/null":
                if target.startswith("b/"):
                    target = target[2:]
                current_file = target
                files.setdefault(current_file, [])
        elif line.startswith("--- ") or line.startswith("@@ "):
            continue
        elif current_file is not None:
            if line.startswith("+") and not line.startswith("+++"):
                files[current_file].append(("+", line[1:]))
            elif line.startswith("-") and not line.startswith("---"):
                files[current_file].append(("-", line[1:]))
    return files


def run_test_integrity_guard(diff_text: str) -> GuardResult:
    """Inspect a unified git diff and fail if existing tests were removed, ignored, or commented out."""
    errors: list[GuardIssue] = []
    files = _parse_diff_by_file(diff_text)

    for path, hunks in files.items():
        if not hunks:
            continue
        spec = _spec_for_file(path, hunks)
        if spec is None:
            continue

        removed_tests = sum(1 for op, txt in hunks if op == "-" and spec.test_def_re.search(txt))
        added_tests = sum(1 for op, txt in hunks if op == "+" and spec.test_def_re.search(txt))
        if removed_tests > added_tests:
            errors.append(
                GuardIssue(
                    code="deleted_test",
                    severity="error",
                    path=path,
                    message=(
                        f"Removed {removed_tests - added_tests} {spec.deleted_msg} "
                        "without replacement."
                    ),
                )
            )

        for op, txt in hunks:
            if op != "+":
                continue
            if spec.ignore_re.search(txt):
                errors.append(
                    GuardIssue(
                        code="ignored_test",
                        severity="error",
                        path=path,
                        message=spec.ignored_msg,
                    )
                )
            elif spec.commented_re.search(txt):
                errors.append(
                    GuardIssue(
                        code="commented_test",
                        severity="error",
                        path=path,
                        message=spec.commented_msg,
                    )
                )

    return GuardResult(
        passed=len(errors) == 0,
        errors=errors,
        stats={"files_checked": len(files)},
    )
