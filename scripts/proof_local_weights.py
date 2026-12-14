"""Proof that VieNeu-TTS runs on CPU as a wrapper-app backend, using real model
files in a local directory instead of the Hugging Face cache (whose symlinks
break ONNX Runtime's external-data path validation).

# Run: .venv\Scripts\python.exe scripts/proof_local_weights.py
"""
import os
import time

from huggingface_hub import snapshot_download

ROOT = r"D:\Project\tts\models"
GRAPH_DIR = os.path.join(ROOT, "v3turbo_fp32")
CODEC_DIR = os.path.join(ROOT, "codec")

t0 = time.time()
snapshot_download(
    "pnnbao-ump/VieNeu-TTS-v3-Turbo",
    local_dir=GRAPH_DIR,
    allow_patterns=["onnx_update/*", "speaker_encoder.onnx", "denoiser.onnx", "config.json"],
)
snapshot_download(
    "OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano-ONNX",
    local_dir=CODEC_DIR,
    allow_patterns=[
        "moss_audio_tokenizer_decode_full.onnx",
        "moss_audio_tokenizer_decode_shared.data",
        "moss_audio_tokenizer_decode_step.onnx",
        "codec_browser_onnx_meta.json",
        "moss_audio_tokenizer_encode.onnx",
        "moss_audio_tokenizer_encode.data",
    ],
)
print(f"[download] {time.time()-t0:.1f}s -> {GRAPH_DIR}", flush=True)

# Point the engine's artifact fetcher at the real local directories.
from vieneu._v3_turbo_engine import onnx_runtime_lite as orl

_CODE = os.path.join(CODEC_DIR)


def _fetch(repo, files, subfolder):
    if repo == orl._CODEC_REPO:
        return __import__("pathlib").Path(_CODE)
    return __import__("pathlib").Path(os.path.join(GRAPH_DIR, subfolder))


orl.OnnxV3LiteEngine._fetch = staticmethod(_fetch)

from vieneu import Vieneu

t0 = time.time()
tts = Vieneu(backend="onnx", precision="fp32")
print(f"[load] {time.time()-t0:.2f}s", flush=True)
print(f"[voices] {len(tts.list_preset_voices())}", flush=True)

text = "Xin chào, đây là bản thử nghiệm chuyển văn bản thành giọng nói ngay trên máy."

t0 = time.time()
audio = tts.infer(text, voice="Mai Anh")
dt = time.time() - t0
dur = len(audio) / 48000
print(f"[infer] wall={dt:.2f}s audio={dur:.2f}s RTF={dt/dur:.2f}", flush=True)
tts.save(audio, r"D:\Project\tts\out_mai_anh.wav")

t0 = time.time()
first = None
total = 0
for chunk in tts.infer_stream(text, voice="Minh Quân"):
    if first is None:
        first = time.time() - t0
    total += len(chunk)
print(f"[stream] ttfa={first*1000:.0f}ms audio={total/48000:.2f}s", flush=True)
print("[OK]", flush=True)
