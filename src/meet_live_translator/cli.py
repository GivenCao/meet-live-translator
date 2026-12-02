from __future__ import annotations

import argparse
import json
import logging
import sys

import uvicorn

from .audio_devices import (
    get_virtual_audio_status,
    list_physical_mics,
    list_physical_sinks,
    setup_virtual_audio,
    teardown_virtual_audio,
)
from .config import get_settings


def _cmd_setup_audio() -> int:
    status = setup_virtual_audio()
    print(json.dumps(status.to_dict(), ensure_ascii=False, indent=2))
    return 0 if status.ready else 1


def _cmd_teardown_audio() -> int:
    result = teardown_virtual_audio()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_devices() -> int:
    payload = {
        "virtual_audio": get_virtual_audio_status().to_dict(),
        "physical_sinks": [d.__dict__ for d in list_physical_sinks()],
        "physical_mics": [d.__dict__ for d in list_physical_mics()],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_serve(host: str | None, port: int | None, auto_audio: bool) -> int:
    settings = get_settings()
    bind_host = host or settings.host
    bind_port = port or settings.port

    if auto_audio:
        status = setup_virtual_audio()
        if status.ready:
            print("[Meet Translator] 虚拟扬声器 & 虚拟麦克风已就绪。")
        else:
            print("[Meet Translator] 警告：虚拟音频设备未能全部就绪，请检查 pactl。")

    print(f"[Meet Translator] 本地控制台已启动: http://{bind_host}:{bind_port}")
    uvicorn.run(
        "meet_live_translator.server:app",
        host=bind_host,
        port=bind_port,
        log_level="info",
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(
        prog="meet-translator",
        description="Real-time bidirectional translator for Google Meet (Gemini Live API).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_p = subparsers.add_parser("serve", help="Start the local Web console and translation engine")
    serve_p.add_argument("--host", default=None, help="Bind host (default from .env or 127.0.0.1)")
    serve_p.add_argument("--port", type=int, default=None, help="Bind port (default from .env or 8765)")
    serve_p.add_argument(
        "--no-auto-audio",
        action="store_true",
        help="Do not automatically create PipeWire/PulseAudio virtual devices on startup",
    )

    subparsers.add_parser("setup-audio", help="Create virtual speaker and mic in PipeWire/PulseAudio")
    subparsers.add_parser("teardown-audio", help="Remove virtual speaker and mic created by this tool")
    subparsers.add_parser("devices", help="List detected physical and virtual audio devices")

    args = parser.parse_args(argv)
    if args.command == "setup-audio":
        return _cmd_setup_audio()
    if args.command == "teardown-audio":
        return _cmd_teardown_audio()
    if args.command == "devices":
        return _cmd_devices()
    if args.command == "serve":
        return _cmd_serve(args.host, args.port, auto_audio=not args.no_auto_audio)
    return 1


if __name__ == "__main__":
    sys.exit(main())
