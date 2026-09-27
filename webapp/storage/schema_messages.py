"""Notification center schema, shared by all application features."""


def initialize(connection):
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL DEFAULT '',
            event_type TEXT NOT NULL DEFAULT '',
            severity TEXT NOT NULL DEFAULT 'info',
            title TEXT NOT NULL DEFAULT '',
            message TEXT NOT NULL DEFAULT '',
            details TEXT NOT NULL DEFAULT '',
            trace_id TEXT NOT NULL DEFAULT '',
            error_type TEXT NOT NULL DEFAULT '',
            traceback TEXT NOT NULL DEFAULT '',
            occurred_at TEXT NOT NULL,
            occurred_unix REAL NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}'
        )
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_messages_time
        ON messages (occurred_unix, id)
        """
    )
