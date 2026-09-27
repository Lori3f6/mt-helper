"""CLI calls the service and maintains data without a second scheduler."""
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from webapp.cli import main
from webapp.storage.database import Database
from webapp.storage.messages import MessageStore


class CliTests(unittest.TestCase):
    def test_control_commands_use_existing_api_with_service_auth(self):
        cases = [("brush", "status", "GET", "/api/brush/status"),
                 ("brush", "run", "POST", "/api/brush/run"),
                 ("magic", "run", "POST", "/api/magic/trigger")]
        for feature, action, method, endpoint in cases:
            with self.subTest(feature=feature, action=action), patch.dict(os.environ, {"MT_HELPER_API_KEY": "private"}):
                with patch("webapp.cli.urllib.request.urlopen", return_value=io.BytesIO(b'{"ok":true}')) as request:
                    output = io.StringIO()
                    with redirect_stdout(output):
                        self.assertEqual(main(["--url", "http://service.test", feature, action]), 0)
                sent = request.call_args.args[0]
                self.assertEqual(sent.full_url, "http://service.test" + endpoint)
                self.assertEqual(sent.method, method)
                self.assertEqual(sent.get_header("X-api-key"), "private")
                self.assertNotIn("private", output.getvalue())

    def test_backup_and_explicit_legacy_import_preserve_existing_records(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ):
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            settings = data / "web_settings.json"
            settings.write_text('{"brush_enabled": false}')
            database = Database(data / "brush_state.sqlite3")
            messages = MessageStore(database)
            identifier = messages.record_message(source="test", event_type="test", severity="info", title="test", message="retained")
            legacy = root / "legacy.json"
            legacy.write_text(json.dumps([{"id": "123", "status": "added_to_qb", "name": "old"}]))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--data-dir", str(data), "import-legacy", "--source", str(legacy)]), 0)
                self.assertEqual(main(["--data-dir", str(data), "backup", "--destination", str(root / "backup")]), 0)
            restored = Database(root / "backup" / "brush_state.sqlite3")
            self.assertEqual(MessageStore(restored).message(identifier)["message"], "retained")
            with restored.connection() as connection:
                self.assertEqual(connection.execute("SELECT mteam_id FROM brush_torrents").fetchone()[0], "123")
            self.assertEqual((root / "backup" / "web_settings.json").read_text(), settings.read_text())

    def test_retired_entrypoints_fail_without_running_automation(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("start_brush.sh", "loop_brush.sh"):
            result = subprocess.run(["bash", str(root / name)], capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 2)
            self.assertIn("已停用", result.stderr.decode())
