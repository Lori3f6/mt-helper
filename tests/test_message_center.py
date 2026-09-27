"""Tests for persisted application messages and error details."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from webapp.brush import BrushStateStore


class MessageCenterTests(unittest.TestCase):
    def test_brush_logs_are_available_and_error_stack_is_kept_in_message_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = BrushStateStore(Path(directory) / "brush.sqlite3")
            store.record_log_event(
                "added",
                mteam_id="123",
                name="Example torrent",
                occurred_unix=1000,
            )
            run_id = store.start_brush_run(now_unix=1001)
            store.finish_brush_run(
                run_id,
                status="error",
                message="RSS 请求失败",
                trace_id="trace-123",
                error_type="PermissionError",
                traceback_text="Traceback (most recent call last):\nPermissionError",
                now_unix=1002,
            )

            all_messages = store.messages(page=1, page_size=10)
            errors = store.messages(page=1, page_size=10, severity="error")
            error_id = errors["items"][0]["id"]
            error_detail = store.message(error_id)

            self.assertEqual(all_messages["total"], 3)
            self.assertEqual(all_messages["items"][-1]["title"], "新增种子")
            self.assertEqual(errors["total"], 1)
            self.assertNotIn("traceback", errors["items"][0])
            self.assertEqual(error_detail["trace_id"], "trace-123")
            self.assertIn("PermissionError", error_detail["traceback"])

    def test_existing_brush_log_rows_are_backfilled_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "brush.sqlite3"
            store = BrushStateStore(path)
            store.record_log_event("deleted", source="保种检查", reason="任务超时")
            with store._lock, store._connection() as connection:
                connection.execute("PRAGMA user_version = 0")
                connection.execute("DROP TABLE schema_migrations")
                connection.execute("DELETE FROM messages")
                connection.execute("DELETE FROM brush_meta WHERE key = 'message_center_backfilled'")

            store = BrushStateStore(path)
            self.assertEqual(store.messages(page=1)["total"], 1)
            store = BrushStateStore(path)
            self.assertEqual(store.messages(page=1)["total"], 1)


if __name__ == "__main__":
    unittest.main()
