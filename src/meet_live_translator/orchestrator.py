from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from google import genai

from .audio_devices import (
    get_default_devices,
    get_virtual_audio_status,
    list_physical_mics,
    list_physical_sinks,
    setup_virtual_audio,
)
from .audio_io import AudioCaptureStream, AudioPlaybackStream, pcm_rms_level
from .config import (
    INPUT_SAMPLE_RATE,
    OUTPUT_SAMPLE_RATE,
    Settings,
    VIRTUAL_RX_MONITOR,
    VIRTUAL_TX_SINK,
)
from .gemini_session import LiveTranslateChannel, TranslationSessionConfig

logger = logging.getLogger(__name__)

SpeakMode = Literal["off", "translate", "passthrough"]


@dataclass
class TranscriptEntry:
    id: str
    channel: Literal["listen", "speak"]
    timestamp: str
    source_text: str = ""
    translated_text: str = ""
    target_lang: str = ""
    finalized: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "channel": self.channel,
            "timestamp": self.timestamp,
            "source_text": self.source_text,
            "translated_text": self.translated_text,
            "target_lang": self.target_lang,
            "finalized": self.finalized,
        }


@dataclass
class RuntimeConfig:
    api_key: str
    translate_model: str
    summary_model: str
    listen_enabled: bool = True
    listen_target_lang: str = "zh-Hans"
    listen_original_gain: float = 0.25
    listen_translated_gain: float = 1.0
    listen_translated_muted: bool = False
    listen_echo_target: bool = False

    speak_mode: SpeakMode = "off"
    speak_target_lang: str = "en"
    speak_gain: float = 1.0
    speak_echo_target: bool = False

    headphone_sink: str = ""
    mic_source: str = ""

    glossary: str = ""
    context_note: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "has_api_key": bool(self.api_key.strip()),
            "translate_model": self.translate_model,
            "summary_model": self.summary_model,
            "listen_enabled": self.listen_enabled,
            "listen_target_lang": self.listen_target_lang,
            "listen_original_gain": self.listen_original_gain,
            "listen_translated_gain": self.listen_translated_gain,
            "listen_translated_muted": self.listen_translated_muted,
            "listen_echo_target": self.listen_echo_target,
            "speak_mode": self.speak_mode,
            "speak_target_lang": self.speak_target_lang,
            "speak_gain": self.speak_gain,
            "speak_echo_target": self.speak_echo_target,
            "headphone_sink": self.headphone_sink,
            "mic_source": self.mic_source,
            "glossary": self.glossary,
            "context_note": self.context_note,
        }


class TranslatorOrchestrator:
    """Coordinates bidirectional audio pipelines, Gemini sessions, and WebSocket broadcasts."""

    def __init__(self, settings: Settings) -> None:
        default_sink, default_source = get_default_devices()
        phys_sinks = list_physical_sinks()
        phys_mics = list_physical_mics()

        chosen_sink = default_sink
        if not chosen_sink or chosen_sink not in {s.name for s in phys_sinks}:
            chosen_sink = phys_sinks[0].name if phys_sinks else default_sink

        chosen_mic = default_source
        if not chosen_mic or chosen_mic not in {m.name for m in phys_mics}:
            chosen_mic = phys_mics[0].name if phys_mics else default_source

        self.cfg = RuntimeConfig(
            api_key=settings.gemini_api_key,
            translate_model=settings.gemini_translate_model,
            summary_model=settings.gemini_summary_model,
            listen_target_lang=settings.listen_target_lang,
            speak_target_lang=settings.speak_target_lang,
            headphone_sink=chosen_sink,
            mic_source=chosen_mic,
        )

        self.running = False
        self.channel_status: dict[str, dict[str, str]] = {
            "listen": {"state": "stopped", "message": "未启动"},
            "speak": {"state": "stopped", "message": "未启动"},
        }
        self.levels: dict[str, float] = {"listen": 0.0, "speak": 0.0}
        self.transcripts: list[TranscriptEntry] = []
        self._active_entry: dict[str, TranscriptEntry | None] = {
            "listen": None,
            "speak": None,
        }

        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._lock = asyncio.Lock()

        # Listen pipeline resources
        self._rx_capture: AudioCaptureStream | None = None
        self._rx_original_play: AudioPlaybackStream | None = None
        self._rx_translated_play: AudioPlaybackStream | None = None
        self._rx_gemini: LiveTranslateChannel | None = None
        self._rx_task: asyncio.Task[None] | None = None

        # Speak pipeline resources
        self._tx_capture: AudioCaptureStream | None = None
        self._tx_passthrough_play: AudioPlaybackStream | None = None
        self._tx_translated_play: AudioPlaybackStream | None = None
        self._tx_gemini: LiveTranslateChannel | None = None
        self._tx_task: asyncio.Task[None] | None = None

        self._meter_task: asyncio.Task[None] | None = None
        self._last_rx_activity = 0.0
        self._last_tx_activity = 0.0

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    async def _broadcast(self, event: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in self._subscribers:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except Exception:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def get_snapshot(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "config": self.cfg.to_public_dict(),
            "channel_status": self.channel_status,
            "virtual_audio": get_virtual_audio_status().to_dict(),
            "levels": self.levels,
            "transcripts": [t.to_dict() for t in self.transcripts[-200:]],
        }

    async def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            restart_listen = False
            restart_speak = False

            if "api_key" in updates and updates["api_key"] is not None:
                key = str(updates["api_key"]).strip()
                if key:
                    self.cfg.api_key = key

            simple_fields = {
                "listen_original_gain": float,
                "listen_translated_gain": float,
                "listen_translated_muted": bool,
                "speak_gain": float,
            }
            for field_name, caster in simple_fields.items():
                if field_name in updates and updates[field_name] is not None:
                    setattr(self.cfg, field_name, caster(updates[field_name]))

            # Apply live gain/mute changes immediately without restarting sessions
            if self._rx_original_play is not None:
                self._rx_original_play.gain = self.cfg.listen_original_gain
            if self._rx_translated_play is not None:
                self._rx_translated_play.gain = self.cfg.listen_translated_gain
                self._rx_translated_play.muted = self.cfg.listen_translated_muted
            if self._tx_translated_play is not None:
                self._tx_translated_play.gain = self.cfg.speak_gain
            if self._tx_passthrough_play is not None:
                self._tx_passthrough_play.gain = self.cfg.speak_gain

            # Fields requiring pipeline restart if running
            listen_restart_fields = (
                "listen_enabled",
                "listen_target_lang",
                "listen_echo_target",
                "headphone_sink",
                "translate_model",
                "glossary",
                "context_note",
            )
            for f in listen_restart_fields:
                if f in updates and updates[f] is not None and getattr(self.cfg, f) != updates[f]:
                    setattr(self.cfg, f, updates[f])
                    restart_listen = True

            speak_restart_fields = (
                "speak_mode",
                "speak_target_lang",
                "speak_echo_target",
                "mic_source",
                "translate_model",
                "glossary",
                "context_note",
            )
            for f in speak_restart_fields:
                if f in updates and updates[f] is not None and getattr(self.cfg, f) != updates[f]:
                    setattr(self.cfg, f, updates[f])
                    restart_speak = True

            if self.running:
                if restart_listen:
                    await self._stop_listen_pipeline()
                    if self.cfg.listen_enabled:
                        await self._start_listen_pipeline()
                if restart_speak:
                    await self._stop_speak_pipeline()
                    if self.cfg.speak_mode != "off":
                        await self._start_speak_pipeline()

            snap = self.get_snapshot()
            await self._broadcast({"type": "state", "data": snap})
            return snap

    async def start(self) -> dict[str, Any]:
        async with self._lock:
            if self.running:
                return self.get_snapshot()

            if not self.cfg.api_key.strip() and (
                self.cfg.listen_enabled or self.cfg.speak_mode == "translate"
            ):
                raise ValueError("请先配置 GEMINI_API_KEY（可在界面顶部输入或写入 .env 文件）")

            va = get_virtual_audio_status()
            if not va.ready:
                setup_virtual_audio()

            self.running = True
            if self.cfg.listen_enabled:
                await self._start_listen_pipeline()
            else:
                await self._on_channel_status("listen", "stopped", "听译已关闭")

            if self.cfg.speak_mode != "off":
                await self._start_speak_pipeline()
            else:
                await self._on_channel_status("speak", "stopped", "说译待机中")

            self._meter_task = asyncio.create_task(self._meter_broadcast_loop())
            snap = self.get_snapshot()
            await self._broadcast({"type": "state", "data": snap})
            return snap

    async def stop(self) -> dict[str, Any]:
        async with self._lock:
            self.running = False
            if self._meter_task is not None:
                self._meter_task.cancel()
                try:
                    await self._meter_task
                except asyncio.CancelledError:
                    pass
                self._meter_task = None

            await self._stop_listen_pipeline()
            await self._stop_speak_pipeline()
            self.levels = {"listen": 0.0, "speak": 0.0}
            snap = self.get_snapshot()
            await self._broadcast({"type": "state", "data": snap})
            return snap

    async def _start_listen_pipeline(self) -> None:
        if not self.cfg.headphone_sink:
            raise ValueError("未找到可用的物理扬声器/耳机输出设备")

        self._rx_original_play = AudioPlaybackStream(
            device=self.cfg.headphone_sink,
            sample_rate=INPUT_SAMPLE_RATE,
            gain=self.cfg.listen_original_gain,
            stream_name="meet-translator-original-monitor",
        )
        self._rx_translated_play = AudioPlaybackStream(
            device=self.cfg.headphone_sink,
            sample_rate=OUTPUT_SAMPLE_RATE,
            gain=self.cfg.listen_translated_gain,
            muted=self.cfg.listen_translated_muted,
            stream_name="meet-translator-listen-voice",
        )
        await self._rx_original_play.start()
        await self._rx_translated_play.start()

        self._rx_gemini = LiveTranslateChannel(
            cfg=TranslationSessionConfig(
                channel_name="listen",
                api_key=self.cfg.api_key,
                model=self.cfg.translate_model,
                target_language_code=self.cfg.listen_target_lang,
                echo_target_language=self.cfg.listen_echo_target,
                glossary=self.cfg.glossary,
                context_note=self.cfg.context_note,
            ),
            on_audio=self._on_listen_audio,
            on_transcript=self._on_transcript,
            on_status=self._on_channel_status,
            on_interrupted=self._on_listen_interrupted,
        )
        await self._rx_gemini.start()

        self._rx_capture = AudioCaptureStream(device=VIRTUAL_RX_MONITOR)
        await self._rx_capture.start()
        self._rx_task = asyncio.create_task(self._listen_capture_loop())

    async def _stop_listen_pipeline(self) -> None:
        if self._rx_task is not None:
            self._rx_task.cancel()
            try:
                await self._rx_task
            except asyncio.CancelledError:
                pass
            self._rx_task = None
        if self._rx_capture is not None:
            await self._rx_capture.stop()
            self._rx_capture = None
        if self._rx_gemini is not None:
            await self._rx_gemini.stop()
            self._rx_gemini = None
        if self._rx_original_play is not None:
            await self._rx_original_play.stop()
            self._rx_original_play = None
        if self._rx_translated_play is not None:
            await self._rx_translated_play.stop()
            self._rx_translated_play = None
        self.levels["listen"] = 0.0
        await self._on_channel_status("listen", "stopped", "已停止")

    async def _listen_capture_loop(self) -> None:
        assert self._rx_capture is not None
        try:
            async for frame in self._rx_capture.frames():
                self.levels["listen"] = pcm_rms_level(frame)
                self._last_rx_activity = time.monotonic()
                if self._rx_original_play is not None:
                    self._rx_original_play.enqueue(frame)
                if self._rx_gemini is not None:
                    self._rx_gemini.send_audio(frame)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.exception("Listen capture loop error: %s", exc)
            await self._on_channel_status("listen", "error", f"采集错误: {exc}")

    def _on_listen_audio(self, pcm_24k: bytes) -> None:
        if self._rx_translated_play is not None:
            self._rx_translated_play.enqueue(pcm_24k)

    def _on_listen_interrupted(self) -> None:
        if self._rx_translated_play is not None:
            self._rx_translated_play.clear()

    async def _start_speak_pipeline(self) -> None:
        if not self.cfg.mic_source:
            raise ValueError("未找到可用的物理麦克风设备")

        if self.cfg.speak_mode == "passthrough":
            self._tx_passthrough_play = AudioPlaybackStream(
                device=VIRTUAL_TX_SINK,
                sample_rate=INPUT_SAMPLE_RATE,
                gain=self.cfg.speak_gain,
                stream_name="meet-translator-mic-passthrough",
            )
            await self._tx_passthrough_play.start()
            await self._on_channel_status("speak", "passthrough", "原声直通至 Google Meet")
        elif self.cfg.speak_mode == "translate":
            if not self.cfg.api_key.strip():
                raise ValueError("开启语音同传发言需要先配置 GEMINI_API_KEY")
            self._tx_translated_play = AudioPlaybackStream(
                device=VIRTUAL_TX_SINK,
                sample_rate=OUTPUT_SAMPLE_RATE,
                gain=self.cfg.speak_gain,
                stream_name="meet-translator-speak-voice",
            )
            await self._tx_translated_play.start()
            self._tx_gemini = LiveTranslateChannel(
                cfg=TranslationSessionConfig(
                    channel_name="speak",
                    api_key=self.cfg.api_key,
                    model=self.cfg.translate_model,
                    target_language_code=self.cfg.speak_target_lang,
                    echo_target_language=self.cfg.speak_echo_target,
                    glossary=self.cfg.glossary,
                    context_note=self.cfg.context_note,
                ),
                on_audio=self._on_speak_audio,
                on_transcript=self._on_transcript,
                on_status=self._on_channel_status,
                on_interrupted=self._on_speak_interrupted,
            )
            await self._tx_gemini.start()

        self._tx_capture = AudioCaptureStream(device=self.cfg.mic_source)
        await self._tx_capture.start()
        self._tx_task = asyncio.create_task(self._speak_capture_loop())

    async def _stop_speak_pipeline(self) -> None:
        if self._tx_task is not None:
            self._tx_task.cancel()
            try:
                await self._tx_task
            except asyncio.CancelledError:
                pass
            self._tx_task = None
        if self._tx_capture is not None:
            await self._tx_capture.stop()
            self._tx_capture = None
        if self._tx_gemini is not None:
            await self._tx_gemini.stop()
            self._tx_gemini = None
        if self._tx_passthrough_play is not None:
            await self._tx_passthrough_play.stop()
            self._tx_passthrough_play = None
        if self._tx_translated_play is not None:
            await self._tx_translated_play.stop()
            self._tx_translated_play = None
        self.levels["speak"] = 0.0
        await self._on_channel_status("speak", "stopped", "说译已关闭")

    async def _speak_capture_loop(self) -> None:
        assert self._tx_capture is not None
        try:
            async for frame in self._tx_capture.frames():
                self.levels["speak"] = pcm_rms_level(frame)
                self._last_tx_activity = time.monotonic()
                if self.cfg.speak_mode == "passthrough" and self._tx_passthrough_play is not None:
                    self._tx_passthrough_play.enqueue(frame)
                elif self.cfg.speak_mode == "translate" and self._tx_gemini is not None:
                    self._tx_gemini.send_audio(frame)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.exception("Speak capture loop error: %s", exc)
            await self._on_channel_status("speak", "error", f"麦克风采集错误: {exc}")

    def _on_speak_audio(self, pcm_24k: bytes) -> None:
        if self._tx_translated_play is not None:
            self._tx_translated_play.enqueue(pcm_24k)

    def _on_speak_interrupted(self) -> None:
        if self._tx_translated_play is not None:
            self._tx_translated_play.clear()

    async def _on_channel_status(self, channel: str, state: str, message: str) -> None:
        self.channel_status[channel] = {"state": state, "message": message}
        await self._broadcast(
            {
                "type": "status",
                "channel": channel,
                "state": state,
                "message": message,
            }
        )

    async def _on_transcript(
        self,
        channel: str,
        kind: str,
        text: str,
        turn_complete: bool,
    ) -> None:
        if kind == "turn_end":
            entry = self._active_entry.get(channel)
            if entry is not None:
                entry.finalized = True
                self._active_entry[channel] = None
                await self._broadcast({"type": "transcript", "entry": entry.to_dict()})
            return

        if not text:
            return

        entry = self._active_entry.get(channel)
        if entry is None:
            target_lang = (
                self.cfg.listen_target_lang if channel == "listen" else self.cfg.speak_target_lang
            )
            entry = TranscriptEntry(
                id=uuid.uuid4().hex[:10],
                channel="listen" if channel == "listen" else "speak",
                timestamp=datetime.now().strftime("%H:%M:%S"),
                target_lang=target_lang,
            )
            self.transcripts.append(entry)
            self._active_entry[channel] = entry

        if kind == "source":
            entry.source_text += text
        elif kind == "translated":
            entry.translated_text += text

        if turn_complete:
            entry.finalized = True
            self._active_entry[channel] = None

        await self._broadcast({"type": "transcript", "entry": entry.to_dict()})

    async def _meter_broadcast_loop(self) -> None:
        try:
            while self.running:
                now = time.monotonic()
                if now - self._last_rx_activity > 0.3:
                    self.levels["listen"] = 0.0
                if now - self._last_tx_activity > 0.3:
                    self.levels["speak"] = 0.0
                await self._broadcast({"type": "levels", "levels": dict(self.levels)})
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            pass

    async def clear_transcripts(self) -> None:
        self.transcripts.clear()
        self._active_entry = {"listen": None, "speak": None}
        await self._broadcast({"type": "transcripts_cleared"})

    def export_markdown(self) -> str:
        lines = [
            f"# Google Meet 双语会议记录 ({datetime.now().strftime('%Y-%m-%d %H:%M')})",
            "",
        ]
        if not self.transcripts:
            lines.append("_暂无转录记录_")
            return "\n".join(lines)

        for entry in self.transcripts:
            role = "参会者 (听译)" if entry.channel == "listen" else "我 (说译)"
            lines.append(f"### [{entry.timestamp}] {role}")
            if entry.source_text.strip():
                lines.append(f"- **原文**: {entry.source_text.strip()}")
            if entry.translated_text.strip():
                lines.append(f"- **译文 ({entry.target_lang})**: {entry.translated_text.strip()}")
            lines.append("")
        return "\n".join(lines)

    async def generate_summary(self) -> str:
        if not self.cfg.api_key.strip():
            raise ValueError("请先配置 GEMINI_API_KEY 才能生成会议总结")
        if not self.transcripts:
            raise ValueError("当前没有可供总结的会议记录")

        transcript_md = self.export_markdown()
        client = genai.Client(api_key=self.cfg.api_key)
        prompt = (
            "请根据以下实时翻译采集的 Google Meet 双语会议记录，生成一份结构清晰、精炼的中文会议纪要，"
            "包含：\n1. 会议核心议题\n2. 关键讨论与决定\n3. 行动项 / 待办事项（如有）\n\n"
            f"会议记录：\n{transcript_md}"
        )
        response = await client.aio.models.generate_content(
            model=self.cfg.summary_model,
            contents=prompt,
        )
        return response.text or "未能生成总结。"
