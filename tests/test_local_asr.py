"""Prove the offline engine really transcribes, and measure latency on this machine.

Downloads the model on first run (~1.5 GB). Synthesises a spoken phrase with the Windows
speech engine so the test needs no microphone input and no API keys.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.asr.base import AsrRequest  # noqa: E402
from diktate.asr.local_fw import FasterWhisperProvider  # noqa: E402
from diktate.config import LocalFwConfig  # noqa: E402

OUT = Path(__file__).resolve().parent / "fixtures"
OUT.mkdir(exist_ok=True)
PHRASE = "Please deploy the Kubernetes cluster and send the invoice tomorrow."


def synth(text: str, path: Path) -> bool:
    """Render speech to a WAV using the built-in Windows TTS voice."""
    if path.exists():
        return True
    try:
        import win32com.client
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        stream = win32com.client.Dispatch("SAPI.SpFileStream")
        fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
        fmt.Type = 22          # 16 kHz, 16-bit, mono - matches our pipeline exactly
        stream.Format = fmt
        stream.Open(str(path), 3)
        voice.AudioOutputStream = stream
        voice.Speak(text)
        stream.Close()
        return path.exists()
    except Exception as exc:
        print(f"  could not synthesise speech: {exc}")
        return False


def read_wav_pcm(path: Path) -> bytes:
    """Read a WAV and return 16 kHz mono int16 PCM, resampling if the TTS voice differs."""
    import wave

    import numpy as np

    with wave.open(str(path), "rb") as wf:
        rate = wf.getframerate()
        channels = wf.getnchannels()
        raw = wf.readframes(wf.getnframes())

    arr = np.frombuffer(raw, dtype=np.int16)
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1).astype(np.int16)
    if rate != 16000:
        n_out = int(len(arr) * 16000 / rate)
        arr = np.interp(
            np.linspace(0, len(arr) - 1, n_out), np.arange(len(arr)), arr.astype(np.float32)
        ).astype(np.int16)
        print(f"  resampled {rate} Hz -> 16000 Hz")
    return arr.tobytes()


def main() -> int:
    wav = OUT / "tts_sample.wav"
    print(f"synthesising test audio: {PHRASE!r}")
    if not synth(PHRASE, wav):
        print("SKIP - no TTS available")
        return 0

    pcm = read_wav_pcm(wav)
    audio_s = len(pcm) / 2 / 16000
    print(f"  {audio_s:.1f}s of audio\n")

    cfg = LocalFwConfig()
    provider = FasterWhisperProvider(cfg)
    ok, reason = provider.available()
    if not ok:
        print(f"SKIP - {reason}")
        return 0

    print(f"loading {cfg.model} (downloads on first run)...")
    t0 = time.perf_counter()
    provider.warmup()
    print(f"  loaded and warmed in {time.perf_counter() - t0:.1f}s\n")

    req = AsrRequest(glossary_terms=("Kubernetes", "Shutfim"))
    timings = []
    for i in range(3):
        t0 = time.perf_counter()
        result = provider.transcribe(pcm, req)
        elapsed = time.perf_counter() - t0
        timings.append(elapsed)
        print(f"  run {i + 1}: {elapsed:.2f}s -> {result.text!r}")

    median = sorted(timings)[1]
    print(f"\nmedian {median:.2f}s for {audio_s:.1f}s of audio (RTF {median / audio_s:.2f})")
    print(f"language detected: {result.detected_language}")

    hits = [w for w in ("deploy", "kubernetes", "invoice", "tomorrow") if w in result.text.lower()]
    print(f"keywords found: {hits}")

    if len(hits) < 3:
        print("\nFAIL - transcription does not resemble the input")
        return 1
    print("\nlocal transcription OK")
    if median > 2.5:
        print(f"NOTE: {median:.1f}s - keep local as an offline fallback only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
