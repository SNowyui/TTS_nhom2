"""Bundle-completeness tests: a partial download must never look complete.

The failure this covers: a download killed half-way used to leave a directory
that the old check (``onnx_update/config.json`` exists) accepted, so the app
tried to load truncated graphs and died with an opaque ONNX Runtime error
instead of resuming. ``bundle_ready`` decides from the engine's own file list
plus the sizes recorded in ``model-manifest.json``.

    python -m unittest discover -s tests -v
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.download import (
    CODEC_REPO,
    MAIN_REPO,
    MANIFEST,
    ROOT_FILES,
    build_plan,
    bundle_ready,
    bundle_subdir,
    read_manifest,
    required_files,
    write_manifest,
)
import run
from run import bundled_model_dir


def make_bundle(root: Path, precision: str = "fp32", skip: tuple[str, ...] = ()) -> Path:
    """A fake bundle with every required file present and non-empty."""
    root.mkdir(parents=True, exist_ok=True)
    for name in required_files(precision):
        if name in skip:
            continue
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"model-bytes")
    return root


class BundleReadyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "bundle"

    def tearDown(self):
        self._tmp.cleanup()

    def test_missing_bundle_is_not_ready(self):
        self.assertFalse(bundle_ready(self.root))

    def test_empty_directory_is_not_ready(self):
        self.root.mkdir(parents=True)
        self.assertFalse(bundle_ready(self.root))

    def test_complete_bundle_is_ready(self):
        make_bundle(self.root)
        self.assertTrue(bundle_ready(self.root))

    def test_missing_graph_file_is_not_ready(self):
        make_bundle(self.root, skip=("onnx_update/tokenizer.json",))
        self.assertFalse(bundle_ready(self.root))

    def test_missing_root_model_is_not_ready(self):
        """Cloning needs these even though synthesis does not."""
        make_bundle(self.root, skip=("speaker_encoder.onnx",))
        self.assertFalse(bundle_ready(self.root))

    def test_truncated_file_is_not_ready(self):
        make_bundle(self.root, skip=("onnx_update/vieneu_prefill.onnx",))
        (self.root / "onnx_update").mkdir(parents=True, exist_ok=True)
        (self.root / "onnx_update/vieneu_prefill.onnx").write_bytes(b"")
        self.assertFalse(bundle_ready(self.root))

    def test_size_mismatch_against_manifest_is_not_ready(self):
        make_bundle(self.root)
        write_manifest(self.root)
        target = self.root / "onnx_update/vieneu_decode_step.onnx"
        target.write_bytes(target.read_bytes() + b"extra")  # as a killed copy would leave
        self.assertFalse(bundle_ready(self.root))

    def test_manifest_is_not_required_for_an_existing_bundle(self):
        """A full build shipped before manifests existed must still start."""
        make_bundle(self.root)
        self.assertFalse((self.root / MANIFEST).exists())
        self.assertTrue(bundle_ready(self.root))

    def test_int8_bundle_is_separate_from_fp32(self):
        make_bundle(self.root, "fp32")
        self.assertTrue(bundle_ready(self.root, "fp32"))
        self.assertFalse(bundle_ready(self.root, "int8"))
        make_bundle(self.root, "int8")
        self.assertTrue(bundle_ready(self.root, "int8"))


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_bundle(Path(self._tmp.name) / "bundle")

    def tearDown(self):
        self._tmp.cleanup()

    def test_round_trip(self):
        write_manifest(self.root)
        sizes = read_manifest(self.root)
        self.assertEqual(sizes["onnx_update/config.json"], 11)
        self.assertEqual(len(sizes), len(required_files()))

    def test_missing_manifest_reads_as_empty(self):
        self.assertEqual(read_manifest(self.root), {})

    def test_corrupt_manifest_reads_as_empty(self):
        (self.root / MANIFEST).write_text("{not json", encoding="utf-8")
        self.assertEqual(read_manifest(self.root), {})

    def test_manifest_records_precision(self):
        make_bundle(self.root, "int8")
        write_manifest(self.root, "int8")
        data = json.loads((self.root / MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(data["precision"], "int8")
        self.assertIn("onnx_int8/config.json", data["files"])


class LayoutTests(unittest.TestCase):
    def test_precision_folder(self):
        self.assertEqual(bundle_subdir("fp32"), "onnx_update")
        self.assertEqual(bundle_subdir("int8"), "onnx_int8")
        self.assertEqual(bundle_subdir(""), "onnx_update")
        self.assertEqual(bundle_subdir("bogus"), "onnx_update")

    def test_required_files_stay_inside_the_bundle(self):
        for precision in ("fp32", "int8"):
            for name in required_files(precision):
                path = Path(name)
                self.assertFalse(path.is_absolute(), name)
                self.assertNotIn("..", path.parts, name)


class BuildPlanTests(unittest.TestCase):
    """The plan must fetch everything `bundle_ready` will later insist on.

    A file the engine needs but the plan never downloads means the app repairs
    the bundle on every launch, forever. HfApi is faked, so no network is used.
    """

    class _Sibling:
        def __init__(self, name):
            self.rfilename = name
            self.size = 10

    class _RepoInfo:
        def __init__(self, names):
            self.siblings = [BuildPlanTests._Sibling(n) for n in names]

    class _Api:
        def __init__(self, *args, **kwargs):
            pass

        def model_info(self, repo, files_metadata=False):
            if repo == MAIN_REPO:
                return BuildPlanTests._RepoInfo([
                    *required_files("fp32"),
                    *ROOT_FILES,
                    "onnx_int8/vieneu_prefill.onnx",  # other precision, must be ignored
                    "update/model.safetensors",       # pytorch checkpoint, must be ignored
                ])
            return BuildPlanTests._RepoInfo([
                name.split("/", 1)[1] for name in required_files("fp32") if name.startswith("codec/")
            ])

    def plan_destinations(self, precision="fp32") -> set[str]:
        base = Path("bundle-root")
        with patch("huggingface_hub.HfApi", self._Api):
            plan = build_plan(precision, base)
        return {(local / name).relative_to(base).as_posix() for _, name, local, _ in plan}

    def test_plan_covers_every_required_file(self):
        self.assertEqual(set(required_files("fp32")) - self.plan_destinations(), set())

    def test_plan_ignores_other_precision_and_pytorch_folders(self):
        destinations = self.plan_destinations()
        self.assertFalse(any(name.startswith("onnx_int8/") for name in destinations))
        self.assertFalse(any(name.startswith("update/") for name in destinations))


class BundledDirTests(unittest.TestCase):
    """A shipped-but-incomplete bundle must fall through to the download."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.install = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_no_bundle_means_download(self):
        self.assertIsNone(bundled_model_dir(self.install))

    def test_incomplete_bundle_means_download(self):
        make_bundle(self.install / "models" / "bundle", skip=("codec/moss_audio_tokenizer_encode.onnx",))
        self.assertIsNone(bundled_model_dir(self.install))

    def test_complete_bundle_is_used(self):
        bundle = make_bundle(self.install / "models" / "bundle")
        self.assertEqual(bundled_model_dir(self.install), bundle)

    def test_full_installer_can_select_its_fp32_bundle_without_changing_environment(self):
        bundle = make_bundle(self.install / "models" / "bundle")
        with (
            patch.object(run, "FROZEN", True),
            patch.object(run.sys, "executable", str(self.install / "VieNeuTTS.exe")),
            patch.dict(run.os.environ),
        ):
            run.os.environ.pop("VIENEU_PRECISION", None)
            self.assertEqual(run.resolve_model_dir(None, self.install / "data", "int8"), bundle)
            self.assertNotIn("VIENEU_PRECISION", run.os.environ)


if __name__ == "__main__":
    unittest.main()
