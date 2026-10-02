"""Tests for the browser status event stream."""

from __future__ import annotations

import json
import unittest
from itertools import count
from types import SimpleNamespace
from unittest.mock import patch

from webapp.server import WebRequestHandler


class _StatusBackend:
    def __init__(self):
        self.message_cursor = None

    def brush_status(self):
        return {"enabled": True, "next_run_in_seconds": 20}

    def magic_status(self):
        return {"enabled": False}

    def latest_message_id(self):
        return 4

    def messages_after(self, message_id):
        self.message_cursor = message_id
        if message_id < 5:
            return [{"id": 5, "severity": "error", "title": "刷流错误", "message": "失败"}]
        return []

    def record_message(self, **message):
        self.recorded_message = message
        return 9


class _DisconnectingWriter:
    def __init__(self) -> None:
        self.data = bytearray()
        self.flush_count = 0

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    def flush(self) -> None:
        self.flush_count += 1
        if self.flush_count == 2:
            raise BrokenPipeError()


class WebEventTests(unittest.TestCase):
    def test_sse_observes_other_site_progress_but_ignores_each_site_countdown(self) -> None:
        for progress_changes in (True, False):
            with self.subTest(progress_changes=progress_changes):
                backend = _StatusBackend()
                reads = count()

                def brush_status():
                    read = next(reads)
                    return {"enabled": False, "sites": [
                        {"site_id": "mteam-default", "progress_percent": 0,
                         "next_run_in_seconds": 20 - read},
                        {"site_id": "other", "progress_percent": min(read, 1) * 50 if progress_changes else 0,
                         "next_run_in_seconds": 40 - read},
                    ]}

                backend.brush_status = brush_status
                backend.messages_after = lambda _cursor: []
                handler = object.__new__(WebRequestHandler)
                handler.server = SimpleNamespace(backend=backend, auth=SimpleNamespace(enabled=False))
                handler.headers = {}
                handler.wfile = _DisconnectingWriter()

                def flush():
                    handler.wfile.flush_count += 1
                    if handler.wfile.flush_count == 3:
                        raise BrokenPipeError()

                handler.wfile.flush = flush
                handler.send_response = lambda _status: None
                handler.send_header = lambda *_args: None
                handler.end_headers = lambda: None
                with patch("webapp.http_events.time.monotonic", side_effect=count(0, 2).__next__), \
                        patch("webapp.http_events.time.sleep"):
                    handler._stream_status_events()
                events = [json.loads(line.removeprefix(b"data: "))
                          for line in bytes(handler.wfile.data).splitlines()
                          if line.startswith(b"data: ")]
                self.assertEqual(len(events), 2 if progress_changes else 1)
                if progress_changes:
                    self.assertEqual(events[1]["brush"]["sites"][1]["progress_percent"], 50)

    def test_sse_sends_initial_status_and_exits_when_client_disconnects(self) -> None:
        handler = object.__new__(WebRequestHandler)
        handler.server = SimpleNamespace(backend=_StatusBackend(), auth=SimpleNamespace(enabled=False))
        handler.headers = {}
        handler.wfile = _DisconnectingWriter()
        headers = {}
        handler.send_response = lambda _status: None
        handler.send_header = lambda name, value: headers.__setitem__(name, value)
        handler.end_headers = lambda: None

        handler._stream_status_events()

        self.assertEqual(headers["Content-Type"], "text/event-stream; charset=utf-8")
        output = bytes(handler.wfile.data)
        self.assertIn(b"event: status\n", output)
        data_line = next(line for line in output.splitlines() if line.startswith(b"data: "))
        event = json.loads(data_line.removeprefix(b"data: "))
        self.assertTrue(event["brush"]["enabled"])
        self.assertFalse(event["magic"]["enabled"])
        self.assertIn(b"event: message\n", output)
        self.assertIn(b"id: 5\nevent: message\n", output)
        message_line = next(line for line in output.splitlines() if line.startswith(b"data: ") and b'"id": 5' in line)
        self.assertEqual(json.loads(message_line.removeprefix(b"data: "))["severity"], "error")
        self.assertEqual(handler.backend.message_cursor, 4)

    def test_sse_reconnect_replays_messages_after_last_event_id(self) -> None:
        backend = _StatusBackend()
        handler = object.__new__(WebRequestHandler)
        handler.server = SimpleNamespace(backend=backend, auth=SimpleNamespace(enabled=False))
        handler.headers = {"Last-Event-ID": "2"}
        handler.wfile = _DisconnectingWriter()
        handler.send_response = lambda _status: None
        handler.send_header = lambda *_args: None
        handler.end_headers = lambda: None

        handler._stream_status_events()

        self.assertEqual(backend.message_cursor, 2)

    def test_http_errors_are_persisted_with_their_stack_and_message_id(self) -> None:
        backend = _StatusBackend()
        handler = object.__new__(WebRequestHandler)
        handler.server = SimpleNamespace(backend=backend, auth=SimpleNamespace(enabled=False))
        handler.path = "/api/tasks"
        handler.command = "GET"
        response = {}
        handler.log_error = lambda *_args: None
        handler._send_json = lambda payload, status=200: response.update(payload=payload, status=status)

        handler._send_exception(ValueError("request failed"))

        self.assertEqual(response["status"], 500)
        self.assertEqual(response["payload"]["message_id"], 9)
        self.assertEqual(backend.recorded_message["severity"], "error")
        self.assertIn("ValueError", backend.recorded_message["traceback_text"])

    def test_brush_run_errors_are_not_recorded_twice_even_with_query_parameters(self) -> None:
        backend = _StatusBackend()
        handler = object.__new__(WebRequestHandler)
        handler.server = SimpleNamespace(backend=backend, auth=SimpleNamespace(enabled=False))
        handler.path = "/api/brush/run?source=button"
        handler.command = "POST"
        handler.log_error = lambda *_args: None
        handler._send_json = lambda *_args, **_kwargs: None

        handler._send_exception(ValueError("already recorded by brush cycle"))

        self.assertFalse(hasattr(backend, "recorded_message"))


if __name__ == "__main__":
    unittest.main()
