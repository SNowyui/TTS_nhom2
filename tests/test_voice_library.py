import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote

import numpy as np

from app import server
from app.backend import Backend, Runtime, VoiceLibraryUnavailable


PRESET = "Mai Anh"
EMBEDDING = np.array([0.125, 0.25], dtype=np.float32)
CODES = np.array([[1, 2]], dtype=np.int64)


def make_runtime() -> Runtime:
    runtime = Runtime(Backend("onnx", "cpu", "fp32", "test"))
    runtime.tts = Mock()
    runtime.tts.list_preset_voices.return_value = [(PRESET, PRESET)]
    runtime.tts.resolve_voice_name.side_effect = {PRESET: PRESET, "Tên cũ": PRESET}.get
    runtime.tts.encode_reference.return_value = (EMBEDDING, CODES)
    runtime.tts.infer.return_value = np.zeros(2, dtype=np.float32)
    runtime.tts.infer_stream.return_value = iter([np.zeros(2, dtype=np.float32)])
    return runtime


class VoiceLibraryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.voices_file = Path(directory.name) / "user_voices.json"

    def test_legacy_clone_remains_usable_after_rename_and_restart(self):
        self.voices_file.write_text(json.dumps({
            "default_voice": PRESET,
            "presets": {
                PRESET: {"speaker_emb": [0.0], "codes": None},
                "Giọng cũ": {"speaker_emb": EMBEDDING.tolist(), "codes": CODES.tolist()},
            },
        }), encoding="utf-8")
        runtime = make_runtime()
        runtime.load_voices(self.voices_file)
        runtime.rename_voice("Giọng cũ", "Giọng mới", self.voices_file)

        restarted = make_runtime()
        restarted.load_voices(self.voices_file)
        self.assertEqual([voice["id"] for voice in restarted.voices()], [PRESET, "Giọng mới"])
        restarted.synth("Xin chào", "Giọng mới")
        session = restarted.open_stream("Xin chào", "Giọng mới")
        self.assertTrue(session.wait(2))
        self.assertIsNone(session.error)
        for synthesis in (restarted.tts.infer, restarted.tts.infer_stream):
            reference = synthesis.call_args.kwargs["voice"]
            np.testing.assert_array_equal(reference["speaker_emb"], EMBEDDING)
            np.testing.assert_array_equal(reference["codes"], CODES)

        restarted.delete_voice("Giọng mới", self.voices_file)
        fresh = make_runtime()
        fresh.load_voices(self.voices_file)
        self.assertEqual([voice["id"] for voice in fresh.voices()], [PRESET])

    def test_failed_replacement_preserves_previous_library(self):
        runtime = make_runtime()
        runtime.add_voice("Giọng của tôi", "unused.wav", self.voices_file)
        previous_file = self.voices_file.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError("write failed")):
            with self.assertRaises(PermissionError):
                runtime.rename_voice("Giọng của tôi", "Tên mới", self.voices_file)
        self.assertEqual(self.voices_file.read_bytes(), previous_file)
        self.assertEqual([voice["id"] for voice in runtime.voices()], [PRESET, "Giọng của tôi"])

    def test_invalid_library_is_preserved_and_can_be_restored(self):
        runtime = make_runtime()
        for content in (
            b"{", b"[]", b'{"presets": []}', b'{"presets": {"Custom": {}}}',
            b'{"presets": {"Custom": {"speaker_emb": ["bad"], "codes": null}}}',
        ):
            with self.subTest(content=content), self.assertLogs("vieneu.app", level="WARNING"):
                self.voices_file.write_bytes(content)
                runtime.load_voices(self.voices_file)
                self.assertEqual([voice["id"] for voice in runtime.voices()], [PRESET])
                with self.assertRaises(VoiceLibraryUnavailable):
                    runtime.add_voice("Custom", "unused.wav", self.voices_file)
                self.assertEqual(self.voices_file.read_bytes(), content)

        self.voices_file.write_text('{"presets": {}}', encoding="utf-8")
        runtime.load_voices(self.voices_file)
        self.assertIsNone(runtime.voice_library_error)
        runtime.add_voice("Custom", "unused.wav", self.voices_file)

    def test_legacy_voice_without_embedding_still_loads(self):
        self.voices_file.write_text(
            '{"presets": {"Custom": {"speaker_emb": NaN, "codes": [[1, 2]]}}}', encoding="utf-8"
        )
        runtime = make_runtime()
        runtime.load_voices(self.voices_file)
        runtime.rename_voice("Custom", "Renamed", self.voices_file)
        saved = json.loads(self.voices_file.read_text(encoding="utf-8"))
        self.assertIsNone(saved["presets"]["Renamed"]["speaker_emb"])


async def request(method, path, *, payload=None, headers=(), chunks=(b"",)):
    """Send an HTTP request through the full ASGI app without an extra test dependency."""
    if payload is not None:
        headers = ((b"content-type", b"application/json"),)
        chunks = (json.dumps(payload).encode("utf-8"),)
    scope = {
        "type": "http", "method": method, "scheme": "http", "http_version": "1.1",
        "path": path, "raw_path": quote(path).encode("ascii"), "root_path": "",
        "query_string": b"", "headers": list(headers), "server": ("test", 80),
    }
    pending = iter(enumerate(chunks))
    sent = []

    async def receive():
        i, body = next(pending)
        return {"type": "http.request", "body": body, "more_body": i + 1 != len(chunks)}

    async def send(message):
        sent.append(message)

    await server.app(scope, receive, send)
    start, *messages = sent
    body = b"".join(message.get("body", b"") for message in messages)
    content_type = dict(start["headers"]).get(b"content-type", b"")
    return start["status"], json.loads(body) if b"application/json" in content_type else body


def voice_upload(audio):
    boundary = b"voice-test-boundary"
    headers = ((b"content-type", b"multipart/form-data; boundary=" + boundary),)
    opening = (
        b"--" + boundary + b'\r\nContent-Disposition: form-data; name="name"\r\n\r\nCustom\r\n'
        b"--" + boundary + b'\r\nContent-Disposition: form-data; name="audio"; filename="ref.wav"\r\n'
        b"Content-Type: audio/wav\r\n\r\n"
    )
    return headers, (opening, audio, b"\r\n--" + boundary + b"--\r\n")


class VoiceAPITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.data = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        self.voices_file = self.data / "user_voices.json"
        self.runtime = make_runtime()
        self.state = server.State()
        self.state.runtime = self.runtime
        self.state.state = "ready"
        resources.enter_context(patch.multiple(server, STATE=self.state, DATA=self.data, VOICES_FILE=self.voices_file))

    async def test_rename_and_delete_voice(self):
        self.runtime.add_voice("Giọng thử", "unused.wav", self.voices_file)
        code, body = await request("PATCH", "/api/voices/Giọng thử", payload={"name": " Giọng mới "})
        self.assertEqual(code, 200)
        self.assertEqual(body["voices"][-1]["id"], "Giọng mới")

        code, body = await request("DELETE", "/api/voices/Giọng mới")
        self.assertEqual(code, 200)
        self.assertEqual(body["voices"], [{"id": PRESET, "label": PRESET, "is_custom": False}])
        self.assertEqual(json.loads(self.voices_file.read_bytes()), {"presets": {}})

    async def test_rename_to_current_name_keeps_file_unchanged(self):
        voice = {"speaker_emb": EMBEDDING.tolist(), "codes": [[(1 << 63) - 1]]}
        original = json.dumps({"presets": {"Custom": voice}}, indent=2).encode("utf-8")
        self.voices_file.write_bytes(original)
        self.runtime.load_voices(self.voices_file)

        with patch.object(self.runtime, "_save_voices", wraps=self.runtime._save_voices) as save:
            code, body = await request("PATCH", "/api/voices/Custom", payload={"name": "Custom"})
            save.assert_not_called()

        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["voices"][-1]["id"], "Custom")
        self.assertEqual(self.voices_file.read_bytes(), original)

    async def test_out_of_range_codes_block_mutations_without_rewriting_file(self):
        voice = {"speaker_emb": EMBEDDING.tolist(), "codes": [[1 << 63]]}
        original = json.dumps({"presets": {"Custom": voice}}, indent=2).encode("utf-8")

        for method, payload in (("PATCH", {"name": "Renamed"}), ("DELETE", None)):
            with self.subTest(method=method):
                self.voices_file.write_bytes(original)
                with self.assertLogs("vieneu.app", level="WARNING"):
                    self.runtime.load_voices(self.voices_file)

                code, body = await request(method, "/api/voices/Custom", payload=payload)

                self.assertEqual(code, 503)
                self.assertIn("user_voices.json", body["detail"])
                self.assertEqual(self.voices_file.read_bytes(), original)

    async def test_mutation_errors_leave_the_library_intact(self):
        self.runtime.add_voice("Custom", "unused.wav", self.voices_file)
        self.runtime.add_voice("Taken", "unused.wav", self.voices_file)
        previous = self.voices_file.read_bytes()
        for method, voice, payload, expected in (
            ("PATCH", "Custom", {"name": " "}, 400),
            ("PATCH", "Custom", {"name": "bad/name"}, 400),
            ("PATCH", PRESET, {"name": "Renamed"}, 403),
            ("DELETE", "Tên cũ", None, 403),
            ("PATCH", "Missing", {"name": "Renamed"}, 404),
            ("DELETE", "Missing", None, 404),
            ("PATCH", "Custom", {"name": "Taken"}, 409),
            ("PATCH", "Custom", {"name": "Tên cũ"}, 409),
        ):
            with self.subTest(method=method, voice=voice, payload=payload):
                code, body = await request(method, f"/api/voices/{voice}", payload=payload)
                self.assertEqual(code, expected)
                self.assertIsInstance(body["detail"], str)
        self.assertEqual(self.voices_file.read_bytes(), previous)

    async def test_model_stays_ready_when_library_is_corrupt(self):
        self.voices_file.write_bytes(b"{")
        self.state.state = "loading"
        with (patch.object(server, "detect_backend", return_value=self.runtime.backend),
              patch.object(server, "Runtime", return_value=self.runtime),
              patch.object(self.runtime, "load"), self.assertLogs("vieneu.app", level="WARNING")):
            server._load("cpu", None)
        self.assertEqual(
            await request("GET", "/api/health"),
            (200, {"ok": True, "state": "ready", "mode": "desktop"}),
        )
        code, body = await request("GET", "/api/status")
        self.assertEqual(code, 200)
        self.assertIn("user_voices.json", body["voice_library_error"])
        code, body = await request("POST", "/api/speech", payload={"text": "Xin chào", "voice": PRESET, "stream": False})
        self.assertEqual(code, 200)
        self.assertTrue(body.startswith(b"RIFF"))

        upload_headers, upload_chunks = voice_upload(b"audio")
        for method, path, options in (
            ("POST", "/api/voices", {"headers": upload_headers, "chunks": upload_chunks}),
            ("PATCH", "/api/voices/Custom", {"payload": {"name": "Renamed"}}),
            ("DELETE", "/api/voices/Custom", {}),
        ):
            with self.subTest(method=method):
                code, body = await request(method, path, **options)
                self.assertEqual(code, 503)
                self.assertIn("user_voices.json", body["detail"])
        self.runtime.tts.encode_reference.assert_not_called()
        self.assertEqual(self.voices_file.read_bytes(), b"{")

    async def test_upload_size_limits_body_and_audio_file(self):
        with patch.multiple(server, MAX_VOICE_UPLOAD_BYTES=128, VOICE_MULTIPART_OVERHEAD_BYTES=512):
            headers, chunks = voice_upload(b"x" * 129)
            self.assertEqual((await request("POST", "/api/voices", headers=headers, chunks=chunks))[0], 413)
            declared_large = (*headers, (b"content-length", b"641"))
            self.assertEqual((await request("POST", "/api/voices", headers=declared_large, chunks=()))[0], 413)
            for body_headers in (headers, (*headers, (b"content-length", b"1"))):
                _, large_chunks = voice_upload(b"x" * 640)
                self.assertEqual((await request("POST", "/api/voices", headers=body_headers, chunks=large_chunks))[0], 413)
            self.runtime.tts.encode_reference.assert_not_called()
            self.assertEqual(list(self.data.iterdir()), [])

            headers, chunks = voice_upload(b"x" * 128)
            code, body = await request("POST", "/api/voices", headers=headers, chunks=chunks)
            self.assertEqual(code, 200)
            self.assertEqual(body["voices"][-1]["id"], "Custom")

    async def test_audio_upload_at_real_10_mib_boundary(self):
        limit = 10 * 1024 * 1024
        for size, expected in ((limit + 1, 413), (limit, 200)):
            with self.subTest(size=size):
                headers, chunks = voice_upload(b"x" * size)
                code, _ = await request("POST", "/api/voices", headers=headers, chunks=chunks)
                self.assertEqual(code, expected)
        self.runtime.tts.encode_reference.assert_called_once()
