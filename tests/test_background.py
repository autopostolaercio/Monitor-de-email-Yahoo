import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import background, storage


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = patch.object(storage, "DATA_DIR", Path(temp.name))
        data.start()
        self.addCleanup(data.stop)

    def test_active_only_while_another_connection_owns_the_lock(self):
        self.assertFalse(background.background_active())
        with background.worker_lock() as acquired:
            self.assertTrue(acquired)
            self.assertTrue(background.background_active())
            with patch.object(background.scheduled_sync, "main") as cycle:
                background.watch()
                cycle.assert_not_called()
        self.assertFalse(background.background_active())

    def test_stop_during_cycle_completes_and_allows_restart(self):
        def cycle():
            self.assertTrue(background.background_active())
            background.stop_file().touch()
            return 0

        with patch.object(background.scheduled_sync, "main", side_effect=cycle) as callback:
            background.watch()
            callback.assert_called_once()
            background.watch()
            callback.assert_called_once()
        self.assertFalse(background.background_active())

    def test_error_is_visible_until_worker_recovers(self):
        def cycle():
            if not background.worker_error():
                raise ValueError("private")
            background.stop_file().touch()
            self.assertIn("ValueError", background.worker_error())
            self.assertNotIn("private", background.worker_error())
            return 0

        with patch.object(background.scheduled_sync, "main", side_effect=cycle) as main, patch.object(
            background.time, "sleep"
        ):
            background.watch()
        self.assertEqual(main.call_count, 2)
        self.assertFalse(background.worker_error())

    def test_failed_start_is_reported(self):
        child = Mock()
        child.poll.return_value = 1
        with patch.object(background, "launch", return_value=child):
            with self.assertRaises(RuntimeError):
                background.start()

    def test_panel_reuses_running_streamlit(self):
        response = Mock()
        response.read.return_value = b"ok"
        with patch("urllib.request.build_opener") as opener, patch.object(
            background, "launch"
        ) as launch, patch("webbrowser.open") as browser:
            opener.return_value.open.return_value.__enter__.return_value = response
            background.open_panel()
            launch.assert_not_called()
            browser.assert_called_once_with("http://127.0.0.1:8501")
