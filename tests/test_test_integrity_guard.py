from __future__ import annotations

from engine.test_integrity_guard import run_test_integrity_guard


def test_detects_deleted_test_attribute():
    diff = """diff --git a/DemoGame/Assets/Tests/ScoopTests.cs b/DemoGame/Assets/Tests/ScoopTests.cs
--- a/DemoGame/Assets/Tests/ScoopTests.cs
+++ b/DemoGame/Assets/Tests/ScoopTests.cs
@@ -10,4 +10,3 @@ public class ScoopTests
-    [Test]
     public void TestBrokenCase() { }
"""
    res = run_test_integrity_guard(diff)
    assert not res.passed
    assert any(e.code == "deleted_test" for e in res.errors)


def test_detects_added_ignore_and_commented_assert():
    diff = """diff --git a/DemoGame/Assets/Tests/ScoopTests.cs b/DemoGame/Assets/Tests/ScoopTests.cs
--- a/DemoGame/Assets/Tests/ScoopTests.cs
+++ b/DemoGame/Assets/Tests/ScoopTests.cs
@@ -20,4 +20,5 @@ public class ScoopTests
     [Test]
+    [Ignore("temporarily skip")]
     public void TestSomething() {
-        Assert.AreEqual(5, score);
+        // Assert.AreEqual(5, score);
     }
"""
    res = run_test_integrity_guard(diff)
    assert not res.passed
    codes = {e.code for e in res.errors}
    assert "ignored_test" in codes
    assert "commented_test" in codes


def test_allows_adding_new_tests_and_normal_gameplay_edits():
    diff = """diff --git a/DemoGame/Assets/Scripts/ScoopController.cs b/DemoGame/Assets/Scripts/ScoopController.cs
--- a/DemoGame/Assets/Scripts/ScoopController.cs
+++ b/DemoGame/Assets/Scripts/ScoopController.cs
@@ -12,1 +12,2 @@ public class ScoopController
+    private int _comboCount;
diff --git a/DemoGame/Assets/Tests/ScoopTests.cs b/DemoGame/Assets/Tests/ScoopTests.cs
--- a/DemoGame/Assets/Tests/ScoopTests.cs
+++ b/DemoGame/Assets/Tests/ScoopTests.cs
@@ -30,0 +30,5 @@ public class ScoopTests
+    [Test]
+    public void TestComboIncrements() {
+        Assert.AreEqual(1, 1);
+    }
"""
    res = run_test_integrity_guard(diff)
    assert res.passed
    assert res.errors == []


def test_detects_go_js_and_python_test_tampering():
    diff = """diff --git a/backend/internal/tasks/service_test.go b/backend/internal/tasks/service_test.go
--- a/backend/internal/tasks/service_test.go
+++ b/backend/internal/tasks/service_test.go
@@ -10,5 +10,5 @@
-func TestCreateTask(t *testing.T) {
+func HelperCreateTask(t *testing.T) {
+    t.Skip("flaky")
+    // t.Fatalf("unexpected")
 }
diff --git a/frontend/src/Board.test.tsx b/frontend/src/Board.test.tsx
--- a/frontend/src/Board.test.tsx
+++ b/frontend/src/Board.test.tsx
@@ -5,4 +5,5 @@
-  it("renders tasks", () => {
+  it.skip("renders tasks", () => {
+    // expect(screen.getByText("Ok")).toBeInTheDocument();
   });
diff --git a/scripts/test_sync.py b/scripts/test_sync.py
--- a/scripts/test_sync.py
+++ b/scripts/test_sync.py
@@ -1,4 +1,5 @@
+@pytest.mark.skip(reason="todo")
-def test_sync_projects():
+def helper_sync():
+    # assert result is True
     pass
"""
    res = run_test_integrity_guard(diff)
    assert not res.passed
    by_path: dict[str, set[str]] = {}
    for err in res.errors:
        by_path.setdefault(err.path, set()).add(err.code)

    assert {"deleted_test", "ignored_test", "commented_test"} <= by_path["backend/internal/tasks/service_test.go"]
    assert {"deleted_test", "ignored_test", "commented_test"} <= by_path["frontend/src/Board.test.tsx"]
    assert {"deleted_test", "ignored_test", "commented_test"} <= by_path["scripts/test_sync.py"]


def test_allows_adding_and_renaming_go_js_py_tests():
    diff = """diff --git a/backend/internal/tasks/service_test.go b/backend/internal/tasks/service_test.go
--- a/backend/internal/tasks/service_test.go
+++ b/backend/internal/tasks/service_test.go
@@ -1,2 +1,4 @@
-func TestOldName(t *testing.T) {
+func TestRenamedFlow(t *testing.T) {
+    if false { t.Fatal("nope") }
+}
diff --git a/frontend/e2e/smoke.spec.ts b/frontend/e2e/smoke.spec.ts
--- a/frontend/e2e/smoke.spec.ts
+++ b/frontend/e2e/smoke.spec.ts
@@ -1,0 +1,3 @@
+test("loads dashboard", async () => {
+  expect(true).toBe(true);
+});
diff --git a/tests/test_api.py b/tests/test_api.py
--- a/tests/test_api.py
+++ b/tests/test_api.py
@@ -1,0 +1,2 @@
+async def test_health():
+    assert True
"""
    res = run_test_integrity_guard(diff)
    assert res.passed
    assert res.errors == []
