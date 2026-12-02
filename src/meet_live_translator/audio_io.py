from __future__ import annotations

import array
import asyncio
import logging
import math
import sys
from typing import AsyncIterator

from .config import CHANNELS, INPUT_FRAME_BYTES, INPUT_SAMPLE_RATE

logger = logging.getLogger(__name__)


def pcm_rms_level(pcm_bytes: bytes) -> float:
    """Return normalized RMS loudness in [0.0, 1.0] for 16-bit signed LE PCM."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return 0.0

    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if sys.byteorder != "little":
        samples.byteswap()

    sum_sq = 0.0
    for s in samples:
        sum_sq += float(s) * float(s)

    rms = math.sqrt(sum_sq / len(samples))
    # Map speech RMS (~0..12000) nicely onto 0..1 with soft ceiling
    return min(1.0, rms / 10000.0)


def scale_pcm16(pcm_bytes: bytes, gain: float) -> bytes:
    """Scale 16-bit signed LE PCM by gain with hard clipping protection."""
    if not pcm_bytes:
        return b""
    if abs(gain - 1.0) < 1e-3:
        return pcm_bytes
    if gain <= 1e-4:
        return b"\x00" * len(pcm_bytes)

    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if sys.byteorder != "little":
        samples.byteswap()

    for i, s in enumerate(samples):
        val = int(s * gain)
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        samples[i] = val

    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


class AudioCaptureStream:
    """Low-latency async PCM capture using PipeWire/PulseAudio `parecord`."""

    def __init__(
        self,
        device: str,
        sample_rate: int = INPUT_SAMPLE_RATE,
        channels: int = CHANNELS,
        frame_bytes: int = INPUT_FRAME_BYTES,
        latency_msec: int = 40,
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.channels = channels
        self.frame_bytes = frame_bytes
        self.latency_msec = latency_msec
        self._proc: asyncio.subprocess.Process | None = None
        self._stopped = False

    async def start(self) -> None:
        self._stopped = False
        cmd = [
            "parecord",
            "--raw",
            "--format=s16le",
            f"--rate={self.sample_rate}",
            f"--channels={self.channels}",
            f"--latency-msec={self.latency_msec}",
            "--process-time-msec=20",
            f"--device={self.device}",
        ]
        logger.info("Starting audio capture: %s", " ".join(cmd))
        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    async def frames(self) -> AsyncIterator[bytes]:
        if self._proc is None or self._proc.stdout is None:
            raise RuntimeError("AudioCaptureStream not started")

        stdout = self._proc.stdout
        while not self._stopped:
            try:
                chunk = await stdout.readexactly(self.frame_bytes)
            except asyncio.IncompleteReadError as exc:
                if exc.partial and not self._stopped:
                    yield exc.partial
                break
            except asyncio.CancelledError:
                break
            yield chunk

    async def stop(self) -> None:
        self._stopped = True
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.5)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()


class AudioPlaybackStream:
    """Low-latency async PCM playback using PipeWire/PulseAudio `pacat`."""

    def __init__(
        self,
        device: str,
        sample_rate: int,
        channels: int = CHANNELS,
        latency_msec: int = 40,
        max_queue_chunks: int = 120,
        gain: float = 1.0,
        muted: bool = False,
        stream_name: str = "meet-translator-playback",
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.channels = channels
        self.latency_msec = latency_msec
        self.gain = gain
        self.muted = muted
        self.stream_name = stream_name
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=max_queue_chunks)
        self._proc: asyncio.subprocess.Process | None = None
        self._writer_task: asyncio.Task[None] | None = None
        self._stopped = False

    async def start(self) -> None:
        self._stopped = False
        cmd = [
            "pacat",
            "--playback",
            "--raw",
            "--format=s16le",
            f"--rate={self.sample_rate}",
            f"--channels={self.channels}",
            f"--latency-msec={self.latency_msec}",
            "--process-time-msec=20",
            f"--stream-name={self.stream_name}",
            f"--device={self.device}",
        ]
        logger.info("Starting audio playback: %s", " ".join(cmd))
        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self._writer_task = asyncio.create_task(self._writer_loop())

    def enqueue(self, pcm_bytes: bytes) -> None:
        if self._stopped or not pcm_bytes:
            return
        if self.muted or self.gain <= 1e-4:
            return
        if self._queue.full():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._queue.put_nowait(pcm_bytes)
        except asyncio.QueueFull:
            pass

    def clear(self) -> None:
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def _writer_loop(self) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        stdin = self._proc.stdin
        try:
            while not self._stopped:
                chunk = await self._queue.get()
                if chunk is None:
                    break
                if self.muted or self.gain <= 1e-4:
                    continue
                scaled = scale_pcm16(chunk, self.gain)
                stdin.write(scaled)
                await stdin.drain()
        except (BrokenPipeError, ConnectionResetError, asyncio.CancelledError):
            pass
        except Exception as exc:
            logger.warning("Playback writer loop error (%s): %s", self.stream_name, exc)

    async def stop(self) -> None:
        self._stopped = True
        self.clear()
        try:
            self._queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

        if self._writer_task is not None:
            self._writer_task.cancel()
            try:
                await self._writer_task
            except asyncio.CancelledError:
                pass
            self._writer_task = None

        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except Exception:
                pass
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.5)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
