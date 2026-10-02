"""Incremental browser status and persisted notification stream."""

from __future__ import annotations

import json
import time
from http import HTTPStatus


def stream_status_events(request) -> None:
    """Stream changed brush/magic status snapshots using Server-Sent Events."""
    last_event_id = request.headers.get("Last-Event-ID", "")
    try:
        # On an EventSource reconnect, replay messages missed during the gap.
        last_message_id = (
            max(0, int(last_event_id)) if last_event_id else request.backend.latest_message_id()
        )
    except (TypeError, ValueError):
        last_message_id = request.backend.latest_message_id()
    request.send_response(HTTPStatus.OK)
    request.send_header("Content-Type", "text/event-stream; charset=utf-8")
    request.send_header("Cache-Control", "no-cache, no-transform")
    request.send_header("Connection", "keep-alive")
    request.send_header("X-Accel-Buffering", "no")
    request.end_headers()

    last_brush_signature: str | None = None
    last_magic_signature: str | None = None
    last_brush_read_at = 0.0
    last_magic_read_at = 0.0
    last_write_at = time.monotonic()
    try:
        request.wfile.write(b": connected\n\n")
        request.wfile.flush()
        while True:
            if request.auth.enabled and not request.auth.validate_event_stream(
                getattr(request, "_event_auth_session_id", ""),
                getattr(request, "_event_auth_api_key", ""),
            ):
                return
            now = time.monotonic()
            update: dict[str, object] = {}

            if now - last_brush_read_at >= 2 or last_brush_signature is None:
                last_brush_read_at = now
                try:
                    brush = request.backend.brush_status()
                    brush_signature_data = dict(brush)
                    # The browser renders this countdown locally every second.
                    brush_signature_data.pop("next_run_in_seconds", None)
                    if "sites" in brush_signature_data:
                        brush_signature_data["sites"] = [
                            {key: value for key, value in site.items()
                             if key != "next_run_in_seconds"}
                            for site in brush_signature_data["sites"]
                        ]
                    brush_signature = json.dumps(
                        brush_signature_data, ensure_ascii=False, sort_keys=True
                    )
                    if brush_signature != last_brush_signature:
                        update["brush"] = brush
                        last_brush_signature = brush_signature
                except Exception as exc:
                    request.log_error("SSE brush status read failed: %s", type(exc).__name__)
                    return

            if now - last_magic_read_at >= 3 or last_magic_signature is None:
                last_magic_read_at = now
                try:
                    magic = request.backend.magic_status()
                    magic_signature = json.dumps(magic, ensure_ascii=False, sort_keys=True)
                    if magic_signature != last_magic_signature:
                        update["magic"] = magic
                        last_magic_signature = magic_signature
                except Exception as exc:
                    request.log_error("SSE magic status read failed: %s", type(exc).__name__)
                    return

            if update:
                body = json.dumps(update, ensure_ascii=False).encode("utf-8")
                request.wfile.write(b"event: status\ndata: " + body + b"\n\n")
            try:
                new_messages = request.backend.messages_after(last_message_id)
            except Exception as exc:
                request.log_error("SSE message read failed: %s", type(exc).__name__)
                return
            for message in new_messages:
                body = json.dumps(message, ensure_ascii=False).encode("utf-8")
                last_message_id = int(message["id"])
                request.wfile.write(
                    f"id: {last_message_id}\nevent: message\n".encode("ascii")
                    + b"data: "
                    + body
                    + b"\n\n"
                )
            if update or new_messages:
                request.wfile.flush()
                last_write_at = now
            elif now - last_write_at >= 10:
                request.wfile.write(b": keep-alive\n\n")
                request.wfile.flush()
                last_write_at = now
            time.sleep(1)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        # EventSource closes/reconnects this request automatically.
        return
