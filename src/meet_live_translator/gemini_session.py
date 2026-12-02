from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable

from google import genai
from google.genai import types

from .config import INPUT_SAMPLE_RATE, LANGUAGE_MAP

logger = logging.getLogger(__name__)


@dataclass
class TranslationSessionConfig:
    channel_name: str  # "listen" or "speak"
    api_key: str
    model: str
    target_language_code: str
    echo_target_language: bool = False
    glossary: str = ""
    context_note: str = ""


AudioCallback = Callable[[bytes], Awaitable[None] | None]
TranscriptCallback = Callable[[str, str, str, bool], Awaitable[None] | None]
StatusCallback = Callable[[str, str, str], Awaitable[None] | None]
InterruptedCallback = Callable[[], Awaitable[None] | None]


def build_translation_instruction(
    target_language_code: str,
    glossary: str = "",
    context_note: str = "",
) -> str | None:
    """Build a focused system instruction aligned with Live Translate constraints."""
    parts: list[str] = []
    lang_info = LANGUAGE_MAP.get(target_language_code)
    lang_label = lang_info.name if lang_info else target_language_code

    if context_note.strip():
        parts.append(f"Meeting context: {context_note.strip()}")
    if glossary.strip():
        parts.append(
            f"Use the following terminology/glossary consistently when translating into {lang_label}:\n"
            f"{glossary.strip()}"
        )
    if not parts:
        return None

    parts.insert(
        0,
        f"You are a simultaneous interpreter translating live meeting speech accurately and naturally into {lang_label}.",
    )
    return "\n\n".join(parts)


async def _maybe_await(result: Awaitable[None] | None) -> None:
    if result is not None and asyncio.iscoroutine(result):
        await result


class LiveTranslateChannel:
    """Manages one continuous Gemini Live Translate WebSocket session with auto-reconnect."""

    def __init__(
        self,
        cfg: TranslationSessionConfig,
        on_audio: AudioCallback,
        on_transcript: TranscriptCallback,
        on_status: StatusCallback,
        on_interrupted: InterruptedCallback | None = None,
    ) -> None:
        self.cfg = cfg
        self.on_audio = on_audio
        self.on_transcript = on_transcript
        self.on_status = on_status
        self.on_interrupted = on_interrupted

        self._audio_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._resume_handle: str | None = None
        self._use_advanced_session_opts = True

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name=f"gemini-{self.cfg.channel_name}")

    def send_audio(self, pcm_16k: bytes) -> None:
        if self._stop_event.is_set() or not pcm_16k:
            return
        if self._audio_queue.full():
            try:
                self._audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._audio_queue.put_nowait(pcm_16k)
        except asyncio.QueueFull:
            pass

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        while not self._audio_queue.empty():
            try:
                self._audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        await _maybe_await(self.on_status(self.cfg.channel_name, "stopped", "已停止"))

    def _build_live_config(self, include_advanced: bool) -> types.LiveConnectConfig:
        instruction = build_translation_instruction(
            self.cfg.target_language_code,
            glossary=self.cfg.glossary,
            context_note=self.cfg.context_note,
        )

        kwargs: dict = {
            "response_modalities": [types.Modality.AUDIO],
            "input_audio_transcription": types.AudioTranscriptionConfig(),
            "output_audio_transcription": types.AudioTranscriptionConfig(),
            "translation_config": types.TranslationConfig(
                target_language_code=self.cfg.target_language_code,
                echo_target_language=self.cfg.echo_target_language,
            ),
        }
        if instruction:
            kwargs["system_instruction"] = instruction

        if include_advanced:
            kwargs["context_window_compression"] = types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()
            )
            if self._resume_handle:
                kwargs["session_resumption"] = types.SessionResumptionConfig(
                    handle=self._resume_handle
                )
            else:
                kwargs["session_resumption"] = types.SessionResumptionConfig()

        return types.LiveConnectConfig(**kwargs)

    async def _run_loop(self) -> None:
        backoff = 1.0
        client = genai.Client(
            api_key=self.cfg.api_key,
            http_options={"api_version": "v1beta"},
        )

        while not self._stop_event.is_set():
            await _maybe_await(
                self.on_status(
                    self.cfg.channel_name,
                    "connecting",
                    f"正在连接 {self.cfg.model} (目标: {self.cfg.target_language_code})...",
                )
            )
            live_config = self._build_live_config(self._use_advanced_session_opts)
            try:
                async with client.aio.live.connect(
                    model=self.cfg.model,
                    config=live_config,
                ) as session:
                    backoff = 1.0
                    await _maybe_await(
                        self.on_status(
                            self.cfg.channel_name,
                            "connected",
                            f"实时同传中 → {self.cfg.target_language_code}",
                        )
                    )
                    sender = asyncio.create_task(self._sender_loop(session))
                    receiver = asyncio.create_task(self._receiver_loop(session))
                    done, pending = await asyncio.wait(
                        {sender, receiver},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                        try:
                            await task
                        except asyncio.CancelledError:
                            pass
                    for task in done:
                        exc = task.exception()
                        if exc and not isinstance(exc, asyncio.CancelledError):
                            raise exc
            except asyncio.CancelledError:
                break
            except Exception as exc:
                err_text = str(exc)
                logger.warning("[%s] Live session disconnected: %s", self.cfg.channel_name, err_text)
                # Fallback once if preview endpoint rejects optional resumption/compression fields
                if self._use_advanced_session_opts and (
                    "compression" in err_text.lower()
                    or "resumption" in err_text.lower()
                    or "invalid argument" in err_text.lower()
                ):
                    logger.info(
                        "[%s] Retrying without advanced session resumption/compression options",
                        self.cfg.channel_name,
                    )
                    self._use_advanced_session_opts = False
                    self._resume_handle = None
                    continue

                if self._stop_event.is_set():
                    break
                await _maybe_await(
                    self.on_status(
                        self.cfg.channel_name,
                        "reconnecting",
                        f"连接中断，{backoff:.0f}s 后重连 ({err_text[:120]})",
                    )
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 10.0)

    async def _sender_loop(self, session) -> None:
        mime_type = f"audio/pcm;rate={INPUT_SAMPLE_RATE}"
        while not self._stop_event.is_set():
            try:
                chunk = await asyncio.wait_for(self._audio_queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            await session.send_realtime_input(
                audio=types.Blob(data=chunk, mime_type=mime_type)
            )

    async def _receiver_loop(self, session) -> None:
        async for response in session.receive():
            if self._stop_event.is_set():
                break

            if response.session_resumption_update:
                upd = response.session_resumption_update
                if upd.resumable and upd.new_handle:
                    self._resume_handle = upd.new_handle

            if response.go_away:
                logger.info(
                    "[%s] Received GoAway (time_left=%s), preparing seamless reconnect",
                    self.cfg.channel_name,
                    response.go_away.time_left,
                )

            content = response.server_content
            if not content:
                continue

            if content.interrupted and self.on_interrupted is not None:
                await _maybe_await(self.on_interrupted())

            if content.model_turn and content.model_turn.parts:
                for part in content.model_turn.parts:
                    if part.inline_data and part.inline_data.data:
                        await _maybe_await(self.on_audio(part.inline_data.data))

            if content.input_transcription and content.input_transcription.text:
                await _maybe_await(
                    self.on_transcript(
                        self.cfg.channel_name,
                        "source",
                        content.input_transcription.text,
                        bool(content.turn_complete),
                    )
                )

            if content.output_transcription and content.output_transcription.text:
                await _maybe_await(
                    self.on_transcript(
                        self.cfg.channel_name,
                        "translated",
                        content.output_transcription.text,
                        bool(content.turn_complete),
                    )
                )

            if content.turn_complete or content.generation_complete:
                await _maybe_await(
                    self.on_transcript(
                        self.cfg.channel_name,
                        "turn_end",
                        "",
                        True,
                    )
                )
