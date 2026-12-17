"""Tests for global proxy settings and Docker/non-Docker behavior."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webapp.errors import WebAppError
from webapp.settings import SettingsStore


class ProxySettingsTests(unittest.TestCase):
    def test_non_docker_defaults_to_env_and_persists_to_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            env = {
                "MT_HELPER_IN_DOCKER": "0",
                "HTTPS_PROXY": "http://127.0.0.1:7890",
            }
            with patch.dict(os.environ, env, clear=True):
                store = SettingsStore(settings_path)
                public = store.public()
                self.assertFalse(public["runtime_in_docker"])
                self.assertEqual(public["common_proxy_url"], "http://127.0.0.1:7890")

                store.update({"common_proxy_url": "http://127.0.0.1:8899/"})
                self.assertEqual(store.load()["common_proxy_url"], "http://127.0.0.1:8899")
                self.assertEqual(os.environ["HTTP_PROXY"], "http://127.0.0.1:8899")
                self.assertEqual(os.environ["HTTPS_PROXY"], "http://127.0.0.1:8899")
                self.assertEqual(os.environ["NO_PROXY"], "localhost,127.0.0.1,::1")

                store.update({"common_proxy_url": ""})
                self.assertEqual(store.load()["common_proxy_url"], "")
                self.assertNotIn("HTTP_PROXY", os.environ)
                self.assertNotIn("HTTPS_PROXY", os.environ)

    def test_docker_mode_uses_env_and_rejects_invalid_proxy_in_non_docker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            with patch.dict(
                os.environ,
                {"MT_HELPER_IN_DOCKER": "1", "HTTP_PROXY": "http://172.17.0.1:7890"},
                clear=True,
            ):
                store = SettingsStore(settings_path)
                public = store.public()
                self.assertTrue(public["runtime_in_docker"])
                self.assertEqual(public["common_proxy_url"], "http://172.17.0.1:7890")
                store.update({"common_proxy_url": "http://127.0.0.1:9999"})
                self.assertEqual(store.load()["common_proxy_url"], "http://172.17.0.1:7890")

            with patch.dict(os.environ, {"MT_HELPER_IN_DOCKER": "0"}, clear=True):
                store = SettingsStore(Path(directory) / "settings2.json")
                with self.assertRaises(WebAppError):
                    store.update({"common_proxy_url": "http://user:pass@127.0.0.1:7890"})
                with self.assertRaises(WebAppError):
                    store.update({"common_proxy_url": "http://127.0.0.1"})
