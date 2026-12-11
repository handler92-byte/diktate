"""Benchmark local Whisper model sizes on this CPU.

large-v3-turbo measured 15.9s for a 4.4s clip, five times worse than published estimates,
so the default needs to be chosen from measurement rather than reputation. Whisper pads
every input to a 30-second mel spectrogram, so the cost is close to fixed per utterance no
matter how briefly you speak.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.asr.base import AsrRequest  # noqa: E402
from diktate.asr.local_fw import FasterWhisperProvider  # noqa: E402
from diktate.config import LocalFwConfig  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_asr import read_wav_pcm  # noqa: E402

WAV = Path(__file__).resolve().parent / "fixtures" / "tts_sample.wav"
EXPECT = ("deploy", "kubernetes", "invoice", "tomorrow")

if not WAV.exists():
    print("run tests/test_local_asr.py first to generate the sample")
    sys.exit(1)

pcm = read_wav_pcm(WAV)
audio_s = len(pcm) / 2 / 16000
print(f"sample: {audio_s:.1f}s of English speech\n")

CANDIDATES = [
    ("base", 4), ("small", 4), ("small", 8),
    ("medium", 4), ("distil-large-v3", 4), ("large-v3-turbo", 8),
]

print(f"{'model':22s} {'thr':>3s} {'load':>7s} {'median':>8s} {'words':>6s}")
print("-" * 54)

results = []
for model, threads in CANDIDATES:
    provider = FasterWhisperProvider(LocalFwConfig(model=model, cpu_threads=threads))
    try:
        t0 = time.perf_counter()
        provider.warmup()
        load_s = time.perf_counter() - t0

        timings, text = [], ""
        for _ in range(3):
            t0 = time.perf_counter()
            text = provider.transcribe(pcm, AsrRequest()).text
            timings.append(time.perf_counter() - t0)
        median = sorted(timings)[1]
        hits = sum(1 for w in EXPECT if w in text.lower())
        results.append((model, threads, median, hits, text))
        print(f"{model:22s} {threads:>3d} {load_s:>6.1f}s {median:>7.2f}s {hits}/{len(EXPECT)}")
    except Exception as exc:
        print(f"{model:22s} {threads:>3d}   failed: {str(exc)[:40]}")
    finally:
        provider.close()

print("\ntranscripts:")
for model, threads, median, hits, text in results:
    print(f"  {model} ({threads}t): {text!r}")

usable = [r for r in results if r[3] == len(EXPECT) and r[2] <= 3.0]
print()
if usable:
    best = min(usable, key=lambda r: r[2])
    print(f"fastest fully-accurate option: {best[0]} with {best[1]} threads, {best[2]:.2f}s")
else:
    accurate = [r for r in results if r[3] == len(EXPECT)]
    if accurate:
        best = min(accurate, key=lambda r: r[2])
        print(f"no model is under 3s; fastest accurate is {best[0]} at {best[2]:.2f}s")
    else:
        print("no model transcribed the sample correctly")
