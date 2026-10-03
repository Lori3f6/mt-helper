"""Startup installs and checks Chromium without starting application workers."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webapp import bootstrap


class BootstrapBrowserTests(unittest.TestCase):
    def test_ready_browser_skips_download_and_package_install(self):
        with patch.object(bootstrap, 'probe', return_value=True), \
             patch.object(bootstrap, 'run') as run:
            bootstrap.prepare_browser(Path('/venv/python'))
        run.assert_not_called()

    def test_browser_download_failure_stops_preparation(self):
        with patch.object(bootstrap, 'probe', return_value=False), \
             patch.object(bootstrap, 'run', return_value=subprocess.CompletedProcess([], 1)):
            with self.assertRaisesRegex(bootstrap.BootstrapError, 'Chromium 安装失败'):
                bootstrap.prepare_browser(Path('/venv/python'))

    def test_no_sudo_uses_user_packages_then_verifies_launch(self):
        with patch.object(bootstrap.sys, 'platform', 'linux'), \
             patch.object(bootstrap.os, 'geteuid', return_value=1000, create=True), \
             patch.object(bootstrap.shutil, 'which', return_value=None), \
             patch.object(bootstrap, 'probe', side_effect=[False, False]), \
             patch.object(bootstrap, 'prepare_user_browser_libraries') as install, \
             patch.object(bootstrap, 'run', return_value=subprocess.CompletedProcess([], 0)):
            bootstrap.prepare_browser(Path('/venv/python'))
        install.assert_called_once()

    def test_cached_user_libraries_are_exported_without_losing_existing_paths(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(bootstrap.sys, 'platform', 'linux'), \
             patch.dict(os.environ, {'LD_LIBRARY_PATH': '/existing'}):
            library = Path(directory) / 'usr/lib/x86_64-linux-gnu/libasound.so.2'
            library.parent.mkdir(parents=True)
            library.write_bytes(b'fixture')
            bootstrap.enable_browser_libraries(Path(directory))
            bootstrap.enable_browser_libraries(Path(directory))
            self.assertEqual(os.environ['LD_LIBRARY_PATH'].split(os.pathsep),
                             [str(library.parent), '/existing'])
            self.assertEqual(bootstrap.child_environment()['LD_LIBRARY_PATH'], os.environ['LD_LIBRARY_PATH'])

    def test_skip_browser_does_not_prepare_chromium_or_start_workers(self):
        with patch.object(bootstrap, 'setup_lock'), \
             patch.object(bootstrap, 'prepare_environment', return_value=Path('/venv/python')), \
             patch.object(bootstrap, 'prepare_browser') as browser, \
             patch.object(bootstrap.os, 'execve') as launch:
            self.assertEqual(bootstrap.main(['--prepare-only', '--skip-browser']), 0)
        browser.assert_not_called()
        launch.assert_not_called()

    def test_failed_browser_preparation_does_not_start_server(self):
        with patch.object(bootstrap, 'setup_lock'), \
             patch.object(bootstrap, 'prepare_environment', return_value=Path('/venv/python')), \
             patch.object(bootstrap, 'prepare_browser', side_effect=bootstrap.BootstrapError('browser unavailable')), \
             patch.object(bootstrap.os, 'execve') as launch:
            self.assertEqual(bootstrap.main([]), 1)
        launch.assert_not_called()
