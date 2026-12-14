import os, time, wave
import numpy as np

# sanity-check the synthesized file
p = r"D:\Project\tts\out_mai_anh.wav"
with wave.open(p) as w:
    print(f"[wav] ch={w.getnchannels()} sr={w.getframerate()} bits={w.getsampwidth()*8} frames={w.getnframes()} dur={w.getnframes()/w.getframerate():.2f}s")
    data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
print(f"[wav] rms={np.sqrt((data**2).mean()):.4f} peak={np.abs(data).max():.3f} nan={np.isnan(data).any()} silent_frac={(np.abs(data)<1e-4).mean():.3f}")

# same patch as proof_local_weights.py: real files instead of HF-cache symlinks
from pathlib import Path
from vieneu._v3_turbo_engine import onnx_runtime_lite as orl
GRAPH = r"D:\Project\tts\models\v3turbo_fp32"
CODEC = r"D:\Project\tts\models\codec"
orl.OnnxV3LiteEngine._fetch = staticmethod(
    lambda repo, files, sub: Path(CODEC) if repo == orl._CODEC_REPO else Path(os.path.join(GRAPH, sub))
)

from vieneu import Vieneu
tts = Vieneu(backend="onnx", precision="fp32")

# voice cloning from a reference clip (torch-free path)
t0 = time.time()
audio = tts.infer(
    "Đây là giọng nói được nhân bản tức thì từ một đoạn ghi âm ngắn.",
    ref_audio=r"D:\Project\tts\VieNeu-TTS\examples\audio_ref\example.wav",
    denoise=True,
)
dt = time.time() - t0
print(f"[clone] wall={dt:.2f}s audio={len(audio)/48000:.2f}s RTF={dt/(len(audio)/48000):.2f}")
tts.save(audio, r"D:\Project\tts\out_cloned.wav")

# enroll + persist a voice, then reuse it by name (what a wrapper's voice library needs)
tts.add_voice("Giong cua toi", r"D:\Project\tts\VieNeu-TTS\examples\audio_ref\example.wav")
print("[voice] saved:", tts.save_voices(r"D:\Project\tts\my_voices.json"))
a2 = tts.infer("Câu này dùng giọng đã lưu.", voice="Giong cua toi")
print(f"[voice] reuse ok audio={len(a2)/48000:.2f}s")
print("[OK]")
