"""Tests for the browser status event stream."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from webapp.server import WebRequestHandler


class _StatusBackend:
    def brush_status(self):
        return {"enabled": True, "next_run_in_seconds": 20}

    def magic_status(self):
        return {"enabled": False}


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
    def test_sse_sends_initial_status_and_exits_when_client_disconnects(self) -> None:
        handler = object.__new__(WebRequestHandler)
        handler.server = SimpleNamespace(backend=_StatusBackend())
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


if __name__ == "__main__":
    unittest.main()
