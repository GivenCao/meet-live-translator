import array

from meet_live_translator.audio_io import pcm_rms_level, scale_pcm16
from meet_live_translator.gemini_session import (
    LiveTranslateChannel,
    TranslationSessionConfig,
    build_translation_instruction,
)


def test_pcm_rms_and_scale():
    silence = bytes(320)
    assert pcm_rms_level(silence) == 0.0

    tone = array.array("h", [10000, -10000] * 100).tobytes()
    assert abs(pcm_rms_level(tone) - 1.0) < 1e-4

    half = scale_pcm16(tone, 0.5)
    half_samples = array.array("h")
    half_samples.frombytes(half)
    assert half_samples[0] == 5000
    assert half_samples[1] == -5000

    clipped = scale_pcm16(tone, 5.0)
    clip_samples = array.array("h")
    clip_samples.frombytes(clipped)
    assert clip_samples[0] == 32767
    assert clip_samples[1] == -32768


def test_build_translation_instruction_and_live_config():
    assert build_translation_instruction("zh-Hans") is None

    inst = build_translation_instruction(
        "zh-Hans",
        glossary="Khameleon -> Khameleon\nteleop -> 遥操作",
        context_note="Robotics review",
    )
    assert inst is not None
    assert "Chinese (Simplified)" in inst
    assert "Khameleon -> Khameleon" in inst
    assert "Robotics review" in inst

    ch = LiveTranslateChannel(
        cfg=TranslationSessionConfig(
            channel_name="listen",
            api_key="test-key",
            model="gemini-3.5-live-translate-preview",
            target_language_code="zh-Hans",
            glossary="Orin -> Orin",
        ),
        on_audio=lambda _: None,
        on_transcript=lambda *_: None,
        on_status=lambda *_: None,
    )
    live_cfg = ch._build_live_config(include_advanced=True)
    assert live_cfg.translation_config is not None
    assert live_cfg.translation_config.target_language_code == "zh-Hans"
    assert live_cfg.context_window_compression is not None
    assert live_cfg.session_resumption is not None
