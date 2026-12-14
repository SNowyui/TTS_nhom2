import os, time
from pathlib import Path
from vieneu._v3_turbo_engine import onnx_runtime_lite as orl

GRAPH = r"D:\Project\tts\models\v3turbo_fp32"
CODEC = r"D:\Project\tts\models\codec"
orl.OnnxV3LiteEngine._fetch = staticmethod(
    lambda repo, files, sub: Path(CODEC) if repo == orl._CODEC_REPO else Path(os.path.join(GRAPH, sub))
)

from vieneu import Vieneu
t0 = time.time()
tts = Vieneu(backend="onnx", precision="fp32")
print(f"[load] {time.time()-t0:.1f}s")

ref = r"D:\Project\tts\VieNeu-TTS\examples\audio_ref\example.wav"
text = "Đây là giọng nói được nhân bản tức thì từ một đoạn ghi âm ngắn."
for i in (1, 2, 3):
    t0 = time.time()
    a = tts.infer(text, ref_audio=ref, denoise=True)
    dt = time.time() - t0
    print(f"[clone #{i}] wall={dt:.2f}s audio={len(a)/48000:.2f}s RTF={dt/(len(a)/48000):.2f}")

t0 = time.time()
tts.infer(text, voice="Mai Anh")
print(f"[preset] wall={time.time()-t0:.2f}s")
