from __future__ import annotations

from engine.ci_log_extractor import extract_ci_errors


def test_extracts_ansi_cs_nunit_gradle_and_caps_lines():
    filler = [f"2026-11-25T10:00:00Z [INFO] Importing asset #{i}..." for i in range(400)]
    raw_lines = [
        *filler[:100],
        "\x1b[31mAssets/Scripts/Scoop.cs(42,15): error CS1002: ; expected\x1b[0m",
        *filler[100:200],
        "[FAIL] ScoopTests.TestScoreIncrement",
        "Expected: 10",
        "But was: 0",
        *filler[200:],
        "FAILURE: Build failed with an exception.",
        "Execution failed for task ':unityLibrary:compileReleaseJavaWithJavac'.",
    ]
    extracted = extract_ci_errors("\n".join(raw_lines), max_lines=150)

    assert extracted.extracted_line_count <= 150
    assert "\x1b[" not in extracted.summary_text
    assert "error CS1002: ; expected" in extracted.summary_text
    assert "[FAIL] ScoopTests.TestScoreIncrement" in extracted.summary_text
    assert "Execution failed for task" in extracted.summary_text


def test_error_signature_hash_deterministic_across_timestamps_and_distinct_on_diff_error():
    trace_a1 = (
        "2026-11-25T08:01:02.123Z F:\\runner1\\build\\DemoGame\\Assets\\Scripts\\Foo.cs(12,5): "
        "error CS0103: The name 'bar' does not exist in the current context (125 ms)"
    )
    trace_a2 = (
        "2026-11-25T09:45:19.999Z D:\\work\\repo\\DemoGame\\Assets\\Scripts\\Foo.cs(12,5): "
        "error CS0103: The name 'bar' does not exist in the current context (980 ms)"
    )
    trace_b = (
        "2026-11-25T09:45:20Z Assets/Scripts/Other.cs(99,1): "
        "error CS0246: The type or namespace name 'MissingType' could not be found"
    )

    h1 = extract_ci_errors(trace_a1).error_signature_hash
    h2 = extract_ci_errors(trace_a2).error_signature_hash
    h3 = extract_ci_errors(trace_b).error_signature_hash

    assert h1 == h2
    assert h1 != h3


def test_extracts_go_typescript_vitest_and_pytest_errors():
    go_ts_trace = "\n".join(
        [
            "[INFO] running checks",
            "--- FAIL: TestCreateTask (0.04s)",
            "FAIL\tgithub.com/example/demo/internal/tasks\t0.123s",
            "src/Board.tsx(12,5): error TS2322: Type 'string' is not assignable to type 'number'.",
            "FAIL src/Board.test.tsx > renders status badge",
            "Expected: \"ready\"",
            "Received: \"pending\"",
            "FAILED tests/test_worker.py::test_timeout - AssertionError",
            "Traceback (most recent call last):",
        ]
    )
    ext = extract_ci_errors(go_ts_trace)
    assert "--- FAIL: TestCreateTask" in ext.summary_text
    assert "error TS2322:" in ext.summary_text
    assert "FAIL src/Board.test.tsx" in ext.summary_text
    assert "FAILED tests/test_worker.py::test_timeout" in ext.summary_text

    # Linux GitLab runner paths normalize cleanly across runners
    t1 = "/builds/team/demo-web/backend/internal/api.go:44:2: undefined: missingFn (42 ms)"
    t2 = "/builds/runner9/demo-web/backend/internal/api.go:44:2: undefined: missingFn (910 ms)"
    assert extract_ci_errors(t1).error_signature_hash == extract_ci_errors(t2).error_signature_hash
