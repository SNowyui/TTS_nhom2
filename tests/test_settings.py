import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app import server
from app.backend import Backend, Runtime
from app.settings import Settings, read_settings, write_settings


class PrecisionSettingsTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.data = Path(directory)
        self.state = server.State()
        self.cpu = Backend("onnx", "cpu", "fp32", "test")
        self.state.backend = self.cpu
        self.state.runtime = Runtime(self.cpu, cpu_lock=self.state.cpu_lock)
        self.state.state = "ready"
        self.enterContext(patch.multiple(
            server, DATA=self.data, STATE=self.state,
            ENV_PRECISION=None, ENV_PRECISION_LOCKED=False,
        ))
        self.enterContext(patch.object(server.app.state, "model_dir", None))
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)

    def put(self, precision, voice="Mai Anh"):
        return self.client.put("/api/settings", json={"default_voice": voice, "precision": precision})

    def test_env_lock_allows_saving_voice_without_replacing_saved_precision(self):
        with patch.multiple(server, ENV_PRECISION="int8", ENV_PRECISION_LOCKED=True):
            response = self.put("int8")
            status = self.client.get("/api/status").json()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["reloaded"])
        self.assertEqual(read_settings(self.data), Settings(default_voice="Mai Anh", precision="fp32"))
        self.assertEqual(status["env_precision"], "int8")
        self.assertIn("VIENEU_PRECISION=int8", status["precision_locked_reason"])

    def test_gpu_save_leaves_cpu_preference_alone(self):
        self.state.backend = Backend("pytorch", "cuda", "bf16/fp16", "test")
        response = self.put("int8")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["reloaded"])
        self.assertEqual(read_settings(self.data), Settings(default_voice="Mai Anh", precision="fp32"))

    def test_local_fp32_bundle_can_start_with_saved_int8(self):
        write_settings(self.data, Settings(precision="int8"))
        with (
            patch.object(server.app.state, "model_dir", self.data / "bundle"),
            patch.object(server, "bundle_ready", side_effect=lambda _, p: p == "fp32"),
            patch.object(server, "detect_backend", return_value=self.cpu),
            patch.object(Runtime, "load"),
            patch.object(Runtime, "load_voices"),
            patch.object(Runtime, "warmup"),
            self.assertLogs("vieneu.app", level="WARNING"),
        ):
            server._load("cpu", server.app.state.model_dir)
            status = self.client.get("/api/status").json()
            response = self.put("int8")
            self.assertEqual(read_settings(self.data), Settings(precision="int8"))
            accepted = self.put("fp32")
        self.assertEqual((status["state"], status["precision"]), ("ready", "fp32"))
        self.assertEqual(status["available_cpu_precisions"], ["fp32"])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(accepted.status_code, 200)
        self.assertFalse(accepted.json()["reloaded"])
        self.assertEqual(read_settings(self.data), Settings(default_voice="Mai Anh", precision="fp32"))

    def test_reload_sets_loading_before_returning_and_rejects_a_second_switch(self):
        with (
            patch.object(server, "threading", Mock(wraps=server.threading, Thread=Mock())) as threads,
            patch.object(server, "detect_backend", return_value=self.cpu),
            patch.object(Runtime, "load"),
            patch.object(Runtime, "load_voices"),
            patch.object(Runtime, "warmup"),
        ):
            response = self.put("int8")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["reloaded"])
            self.assertEqual(self.client.get("/api/status").json()["state"], "loading")
            self.assertEqual(self.put("fp32").status_code, 409)
            threads.Thread.call_args.kwargs["target"]()
        status = self.client.get("/api/status").json()
        self.assertEqual((status["state"], status["precision"]), ("ready", "int8"))
        self.assertIs(self.state.cpu_lock, self.state.runtime._guard())

    def test_failed_reload_restores_previous_precision_and_keeps_new_voice(self):
        def load(runtime):
            if runtime.backend.precision == "int8":
                raise OSError("INT8 weights could not be loaded")

        with (
            patch.object(server, "threading", Mock(wraps=server.threading, Thread=Mock())) as threads,
            patch.object(server, "detect_backend", return_value=self.cpu),
            patch.object(Runtime, "load", autospec=True, side_effect=load),
            patch.object(Runtime, "load_voices"),
            patch.object(Runtime, "warmup"),
        ):
            self.assertEqual(self.put("int8").status_code, 200)
            self.assertEqual(self.put("int8", voice="Trúc Ly").status_code, 200)
            with self.assertLogs("vieneu.app", level="ERROR"):
                threads.Thread.call_args.kwargs["target"]()
        status = self.client.get("/api/status").json()
        self.assertEqual((status["state"], status["precision"]), ("ready", "fp32"))
        self.assertIn("INT8 weights could not be loaded", status["precision_reload_error"])
        self.assertEqual(read_settings(self.data), Settings(default_voice="Trúc Ly", precision="fp32"))
