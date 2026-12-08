import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import run


class BackgroundLauncherTests(unittest.TestCase):
    def test_background_launch_preserves_options_and_waits_for_health(self):
        process = Mock(pid=1234)
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(
                    run.sys,
                    "argv",
                    ["run.py", "--background", "--port", "9000", "--no-browser"],
                ),
                patch.object(run.subprocess, "Popen", return_value=process) as popen,
                patch.object(run, "already_running", return_value=True),
            ):
                run.start_background("127.0.0.1", 9000, Path(directory))

        command = popen.call_args.args[0]
        self.assertNotIn("--background", command)
        self.assertIn("--port", command)
        self.assertIn("9000", command)
        self.assertIn("--no-browser", command)
        self.assertEqual(popen.call_args.kwargs["stdin"], run.subprocess.DEVNULL)

    def test_stop_requests_local_shutdown(self):
        response = Mock(status=202)
        request_context = MagicMock()
        request_context.__enter__.return_value = response

        with (
            patch.object(run, "already_running", return_value=True),
            patch.object(run, "urlopen", return_value=request_context) as urlopen,
        ):
            run.stop_background("127.0.0.1", 8765)

        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "http://127.0.0.1:8765/api/shutdown")


if __name__ == "__main__":
    unittest.main()
