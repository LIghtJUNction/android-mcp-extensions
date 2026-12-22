import contextlib
import io
import unittest

from tick import tick


class TickTest(unittest.TestCase):
    def test_allowlist_and_revision(self):
        calls = []
        due = [{"id": "approved", "revision": 3, "key": "daily-2026-12-21", "writes": True},
               {"id": "changed", "revision": 2, "key": "daily-2026-12-21", "writes": True},
               {"id": "unknown", "revision": 1, "key": "daily-2026-12-21", "writes": True}]
        def invoke(name, args):
            calls.append((name, args))
            return {"rules": due} if name == "automation_due" else {"status": "verified"}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tick(invoke, False, {"approved": 3}), 0)
            self.assertEqual(len(calls), 1)
            calls.clear()
            self.assertEqual(tick(invoke, True, {"approved": 3, "changed": 1}), 0)
        self.assertEqual(calls, [("automation_due", {}),
            ("automation_run", {"id": "approved", "expectedRevision": 3, "key": "daily-2026-12-21", "allowActions": True})])

    def test_deferred_preserves_key_and_does_not_retry(self):
        calls = []
        def invoke(name, args):
            calls.append(name)
            if name == "automation_due":
                return {"rules": [{"id": "a", "revision": 1, "key": "daily-2026-12-21", "writes": False}]}
            return {"status": "deferred", "claimed": False, "result": {"error": "app_busy"}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(tick(invoke, True, {"a": 1}), 1)
        self.assertIn('"reason": "app_busy"', out.getvalue())
        self.assertEqual(calls, ["automation_due", "automation_run"])

    def test_lost_response_not_retried(self):
        calls = []
        def invoke(name, args):
            calls.append(name)
            if name == "automation_due":
                return {"rules": [{"id": "a", "revision": 1, "key": "daily-2026-12-21", "writes": False}]}
            raise TimeoutError()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tick(invoke, True, {"a": 1}), 1)
        self.assertEqual(calls, ["automation_due", "automation_run"])


if __name__ == "__main__":
    unittest.main()
