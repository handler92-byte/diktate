"""Fixed-size pre-roll buffer.

Users start speaking 150-400 ms before the second modifier key registers, so the first
syllable is routinely lost. Keeping a rolling window of recent audio and prepending it to
each utterance fixes that without any latency cost.
"""

from __future__ import annotations

import threading
from collections import deque


class PreRollBuffer:
    def __init__(self, max_frames: int):
        self._frames: deque[bytes] = deque(maxlen=max(1, max_frames))
        self._lock = threading.Lock()

    @classmethod
    def for_duration(cls, ms: int, sample_rate: int, blocksize: int) -> "PreRollBuffer":
        frame_ms = blocksize / sample_rate * 1000.0
        return cls(max_frames=max(1, round(ms / frame_ms)))

    def push(self, frame: bytes) -> None:
        # deque.append on a bounded deque is atomic under the GIL, so the PortAudio
        # callback never needs the lock and can never be blocked by a reader.
        self._frames.append(frame)

    def snapshot(self) -> bytes:
        with self._lock:
            return b"".join(self._frames)

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()

    def __len__(self) -> int:
        return len(self._frames)
