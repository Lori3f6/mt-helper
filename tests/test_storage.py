"""Migration, independent notification storage and backup guarantees."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webapp.storage.database import Database
from webapp.storage.messages import MessageStore
from webapp.storage import migrations


class StorageTests(unittest.TestCase):
    def test_messages_work_without_constructing_brush_or_magic_services(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "state.sqlite3")
            messages = MessageStore(database)
            identifier = messages.record_message(source="account", event_type="failure", severity="warning", title="retry", message="offline")
            self.assertEqual(messages.message(identifier)["source"], "account")
            reopened = MessageStore(Database(database.path))
            self.assertEqual(reopened.latest_message_id(), identifier)

    def test_backup_contains_committed_wal_data_and_preserves_message_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "state.sqlite3")
            messages = MessageStore(database)
            identifier = messages.record_message(source="test", event_type="event", severity="info", title="test", message="saved")
            target = database.backup(Path(directory) / "backup.sqlite3")
            restored = MessageStore(Database(target))
            self.assertEqual(restored.message(identifier)["message"], "saved")
            with self.assertRaises(FileExistsError):
                database.backup(target)

    def test_failed_migration_rolls_back_schema_and_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite3"
            database = Database(path)

            def broken(connection):
                connection.execute("CREATE TABLE incomplete_migration (id INTEGER)")
                raise RuntimeError("migration interrupted")

            with patch.object(migrations, "MIGRATIONS", migrations.MIGRATIONS + ((broken, "broken"),)):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    Database(path)
            with database.connection() as connection:
                self.assertEqual(
                    connection.execute("PRAGMA user_version").fetchone()[0],
                    len(migrations.MIGRATIONS),
                )
                self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'incomplete_migration'").fetchone())
            self.assertEqual(len(list(Path(directory).glob("*.bak"))), 1)

    def test_newer_database_is_rejected_without_modification(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite3"
            with sqlite3.connect(path) as connection:
                connection.execute("PRAGMA user_version = 99")
            with self.assertRaisesRegex(RuntimeError, "数据库版本"):
                Database(path)
