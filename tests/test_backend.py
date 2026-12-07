"""Backend-selection tests. The GPU probe is injected, so these run anywhere.

    python -m unittest discover -s tests -v
"""
import os
import unittest
from unittest.mock import patch

from app.backend import detect_backend


def probe(cuda=False, torch=True, name="Fake GPU"):
    return lambda: (torch, cuda, name if cuda else "")


class DetectBackendTests(unittest.TestCase):
    def test_auto_prefers_cuda(self):
        with patch("app.backend._has_transformers", return_value=True):
            b = detect_backend("auto", probe(cuda=True))
        self.assertEqual((b.engine, b.device), ("pytorch", "cuda"))
        self.assertIn("Fake GPU", b.reason)

    def test_auto_with_cuda_but_no_transformers_is_cpu(self):
        with patch("app.backend._has_transformers", return_value=False):
            b = detect_backend("auto", probe(cuda=True))
        self.assertEqual((b.engine, b.device), ("onnx", "cpu"))
        self.assertIn("'transformers' is not installed", b.reason)

    def test_auto_without_torch_is_cpu(self):
        b = detect_backend("auto", probe(torch=False))
        self.assertEqual((b.engine, b.device), ("onnx", "cpu"))
        self.assertIn("torch not installed", b.reason)

    def test_auto_with_torch_but_no_cuda(self):
        b = detect_backend("auto", probe(torch=True, cuda=False))
        self.assertEqual((b.engine, b.device), ("onnx", "cpu"))
        self.assertIn("no CUDA", b.reason)

    def test_force_cpu_ignores_gpu(self):
        b = detect_backend("cpu", probe(cuda=True))
        self.assertEqual((b.engine, b.device), ("onnx", "cpu"))

    def test_force_gpu_falls_back_and_says_why(self):
        b = detect_backend("gpu", probe(cuda=False, torch=True))
        self.assertEqual(b.device, "cpu")
        self.assertIn("no CUDA", b.reason)

    def test_force_gpu_without_torch_mentions_torch(self):
        b = detect_backend("gpu", probe(cuda=False, torch=False))
        self.assertIn("torch is not installed", b.reason)

    def test_int8_precision_from_env(self):
        os.environ["VIENEU_PRECISION"] = "int8"
        try:
            b = detect_backend("cpu", probe())
            self.assertEqual(b.precision, "int8")
        finally:
            del os.environ["VIENEU_PRECISION"]

    def test_unknown_precision_falls_back_to_fp32(self):
        os.environ["VIENEU_PRECISION"] = "bogus"
        try:
            b = detect_backend("cpu", probe())
            self.assertEqual(b.precision, "fp32")
        finally:
            del os.environ["VIENEU_PRECISION"]


if __name__ == "__main__":
    unittest.main()
