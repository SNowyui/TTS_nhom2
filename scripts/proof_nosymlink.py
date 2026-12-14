import os, time

# The whole fix: make the Hub copy real files instead of symlinking blobs,
# so ONNX Runtime's external-data path check passes.
os.environ["HF_HUB_DISABLE_SYMLINKS"] = "1"

from vieneu import Vieneu

t0 = time.time()
tts = Vieneu(backend="onnx", precision="fp32")   # plain documented call, no patches
print(f"[load] {time.time()-t0:.1f}s")

t0 = time.time()
a = tts.infer("Xin chào, đây là bản thử nghiệm chuyển văn bản thành giọng nói ngay trên máy.", voice="Mai Anh")
dt = time.time() - t0
print(f"[infer] wall={dt:.2f}s audio={len(a)/48000:.2f}s RTF={dt/(len(a)/48000):.2f}")
tts.save(a, r"D:\Project\tts\out_nosymlink.wav")
print("[OK] no monkeypatch needed")
