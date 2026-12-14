import time, sys

t0 = time.time()
from vieneu import Vieneu
print(f"[import]   {time.time()-t0:.2f}s", flush=True)

t0 = time.time()
v = Vieneu(backend="onnx", precision="fp32")   # force the torch-free CPU path
print(f"[load]     {time.time()-t0:.2f}s", flush=True)
print(f"[voices]   {len(v.list_preset_voices())} preset voices", flush=True)

text = "Xin chào, đây là bản thử nghiệm chuyển văn bản thành giọng nói ngay trên máy."

t0 = time.time()
audio = v.infer(text, voice="Mai Anh")
dt = time.time() - t0
dur = len(audio) / 48000
print(f"[infer]    wall={dt:.2f}s audio={dur:.2f}s RTF={dt/dur:.2f} sr={v.sample_rate}", flush=True)
v.save(audio, r"D:\Project\tts\smoke.wav")

# streaming TTFA
t0 = time.time()
first = None
n = 0
for chunk in v.infer_stream(text, voice="Mai Anh"):
    if first is None:
        first = time.time() - t0
    n += len(chunk)
print(f"[stream]   ttfa={first*1000:.0f}ms total={n/48000:.2f}s samples={n}", flush=True)
print("[ok]", flush=True)
