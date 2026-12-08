"""Persistence guarantees that matter across sessions and concurrent requests."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from schemas import Requirements, TaskState
from storage import StateConflictError, Storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="steam-agent-storage-")
        self.addCleanup(self.directory.cleanup)
        self.storage = Storage(Path(self.directory.name) / "nested" / "tasks.sqlite3")

    def test_unicode_roundtrip_and_user_scoped_lookup(self):
        state = TaskState(
            task_id="task-a", user_id="alice",
            requirements=Requirements(budget_minor=4990, required_languages=["简体中文"], avoided_tags=["重复刷资源"]),
            history=[{"role": "user", "content": "预算49.90元，不想重复刷资源"}],
        )
        self.storage.save_task(state)
        loaded = self.storage.get_task("task-a", user_id="alice")
        self.assertEqual(state.to_dict(), loaded.to_dict())
        self.assertIsNone(self.storage.get_task("task-a", user_id="bob"))
        self.assertIsNone(self.storage.get_task("missing", user_id="alice"))

    def test_stale_write_is_rejected_without_losing_newer_state(self):
        self.storage.save_task(TaskState(task_id="task-a", user_id="alice"))
        first = self.storage.get_task("task-a", "alice")
        stale = self.storage.get_task("task-a", "alice")
        first.version = 1
        first.requirements.budget_minor = 10000
        self.storage.save_task(first, expected_version=0)
        stale.version = 1
        stale.requirements.budget_minor = 5000
        with self.assertRaises(StateConflictError):
            self.storage.save_task(stale, expected_version=0)
        loaded = self.storage.get_task("task-a", "alice")
        self.assertEqual(10000, loaded.requirements.budget_minor)
        self.assertEqual(1, loaded.version)


if __name__ == "__main__":
    unittest.main()
