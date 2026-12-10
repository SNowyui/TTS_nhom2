# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the packaged Windows app.

CPU build: ONNX Runtime only, no torch/transformers. The model bundle is copied
next to the executable after the build (see build.ps1) so rebuilds stay fast and
the same weights can be reused.
"""
from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_delvewheel_libs_directory,
    collect_dynamic_libs,
    copy_metadata,
)

import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 - SPECPATH is provided by PyInstaller
ICON = os.path.join(ROOT, "packaging", "app.ico")
STATIC_DIR = os.path.join(ROOT, "app", "static")

datas = [
    # Preserve the directory tree so relative imports between JS modules work.
    (STATIC_DIR, "app/static"),
    *collect_data_files("vieneu"),          # preset voice assets, samples
    *collect_data_files("sea_g2p"),         # sea_g2p.bin dictionary
    *copy_metadata("vieneu"),
    *collect_data_files("unidic_lite"),     # MeCab dictionary
    *collect_data_files("misaki", includes=["data/ja_words.txt"]),
    *collect_data_files("kokoro_onnx"),
    *collect_data_files("espeakng_loader"),
    *copy_metadata("kokoro-onnx"),
    *copy_metadata("phonemizer", recursive=True),
]
binaries = [
    *collect_dynamic_libs("sea_g2p"),       # sea_g2p_rs.pyd (Rust extension)
    *collect_dynamic_libs("fugashi"),
    *collect_dynamic_libs("espeakng_loader"),
]
# Windows wheels keep the MeCab DLL in fugashi.libs next to the package.
datas, binaries = collect_delvewheel_libs_directory("fugashi", datas=datas, binaries=binaries)

hiddenimports = [
    "vieneu",
    "vieneu.factory",
    "vieneu.v3turbo",
    "vieneu.base",
    "vieneu.utils",
    "vieneu._v3_turbo_engine.onnx_runtime_lite",
    "vieneu._v3_turbo_engine.onnx_denoiser",
    "vieneu._v3_turbo_engine.rep_history",
    "vieneu._v3_turbo_engine.speaker.onnx_extractor",
    "vieneu._v3_turbo_engine.speaker.fbank",
    "vieneu._v3_turbo_engine.speaker.audio_utils",
    "vieneu_utils.phonemize_text",
    "vieneu_utils.core_utils",
    "vieneu_utils.url_extract",
    "sea_g2p",
    "onnxruntime",
    "tokenizers",
    "soundfile",
    "soxr",
    "kaldi_native_fbank",
    "huggingface_hub",
    "yaml",
]

# Everything the CPU path never touches. Dropping these keeps the bundle ~700 MB
# smaller (gradio + librosa/numba/llvmlite/scipy + pandas/sklearn).
excludes = [
    "torch", "torchaudio", "transformers", "neucodec", "accelerate", "safetensors",
    "gradio", "gradio_client", "pandas", "sklearn", "scipy", "matplotlib",
    "librosa", "numba", "llvmlite", "resampy", "sounddevice",
    "PIL", "IPython", "pytest", "nbformat", "notebook",
    "vieneu.fast", "vieneu.standard", "vieneu.turbo", "vieneu.core_xpu",
    "vieneu.remote", "vieneu.v3nano",
    "lmdeploy", "llama_cpp", "pyarrow", "datasets", "trafilatura",
    "PyQt5", "PySide6", "tkinter",
]

a = Analysis(
    [os.path.join(ROOT, "run.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[os.path.join(ROOT, "packaging", "runtime_hook.py")],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    contents_directory="_internal",
    name="VieNeuTTS",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=ICON if os.path.exists(ICON) else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="VieNeuTTS",
)
