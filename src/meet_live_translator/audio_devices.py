from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any

from .config import (
    VIRTUAL_RX_DESCRIPTION,
    VIRTUAL_RX_SINK,
    VIRTUAL_TX_MIC,
    VIRTUAL_TX_MIC_DESCRIPTION,
    VIRTUAL_TX_SINK,
    VIRTUAL_TX_SINK_DESCRIPTION,
)


@dataclass
class AudioDevice:
    name: str
    description: str
    is_monitor: bool = False
    is_virtual: bool = False
    is_default: bool = False


@dataclass
class VirtualAudioStatus:
    rx_sink_ready: bool
    tx_sink_ready: bool
    tx_mic_ready: bool
    rx_sink_name: str = VIRTUAL_RX_SINK
    tx_mic_name: str = VIRTUAL_TX_MIC

    @property
    def ready(self) -> bool:
        return self.rx_sink_ready and self.tx_sink_ready and self.tx_mic_ready

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "rx_sink_ready": self.rx_sink_ready,
            "tx_sink_ready": self.tx_sink_ready,
            "tx_mic_ready": self.tx_mic_ready,
            "rx_sink_name": self.rx_sink_name,
            "tx_mic_name": self.tx_mic_name,
            "rx_sink_description": VIRTUAL_RX_DESCRIPTION,
            "tx_mic_description": VIRTUAL_TX_MIC_DESCRIPTION,
        }


def _run_pactl(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["pactl", *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _pactl_json(subcommand: str) -> list[dict[str, Any]]:
    result = _run_pactl("-f", "json", "list", subcommand, check=True)
    return json.loads(result.stdout or "[]")


def get_default_devices() -> tuple[str, str]:
    default_sink = ""
    default_source = ""
    try:
        sink_res = _run_pactl("get-default-sink", check=False)
        if sink_res.returncode == 0:
            default_sink = sink_res.stdout.strip()
        src_res = _run_pactl("get-default-source", check=False)
        if src_res.returncode == 0:
            default_source = src_res.stdout.strip()
    except FileNotFoundError:
        pass
    return default_sink, default_source


def list_sinks() -> list[AudioDevice]:
    default_sink, _ = get_default_devices()
    devices: list[AudioDevice] = []
    try:
        raw_sinks = _pactl_json("sinks")
    except Exception:
        return devices

    for item in raw_sinks:
        name = str(item.get("name", ""))
        desc = str(item.get("description") or name)
        is_virtual = name in {VIRTUAL_RX_SINK, VIRTUAL_TX_SINK}
        devices.append(
            AudioDevice(
                name=name,
                description=desc,
                is_monitor=False,
                is_virtual=is_virtual,
                is_default=(name == default_sink),
            )
        )
    return devices


def list_sources() -> list[AudioDevice]:
    _, default_source = get_default_devices()
    devices: list[AudioDevice] = []
    try:
        raw_sources = _pactl_json("sources")
    except Exception:
        return devices

    for item in raw_sources:
        name = str(item.get("name", ""))
        desc = str(item.get("description") or name)
        is_monitor = name.endswith(".monitor") or bool(item.get("monitor_of_sink"))
        is_virtual = name in {
            VIRTUAL_TX_MIC,
            f"{VIRTUAL_RX_SINK}.monitor",
            f"{VIRTUAL_TX_SINK}.monitor",
        }
        devices.append(
            AudioDevice(
                name=name,
                description=desc,
                is_monitor=is_monitor,
                is_virtual=is_virtual,
                is_default=(name == default_source),
            )
        )
    return devices


def list_physical_sinks() -> list[AudioDevice]:
    return [d for d in list_sinks() if not d.is_virtual]


def list_physical_mics() -> list[AudioDevice]:
    return [d for d in list_sources() if not d.is_monitor and not d.is_virtual]


def get_virtual_audio_status() -> VirtualAudioStatus:
    sink_names = {d.name for d in list_sinks()}
    source_names = {d.name for d in list_sources()}
    return VirtualAudioStatus(
        rx_sink_ready=VIRTUAL_RX_SINK in sink_names,
        tx_sink_ready=VIRTUAL_TX_SINK in sink_names,
        tx_mic_ready=VIRTUAL_TX_MIC in source_names,
    )


def setup_virtual_audio() -> VirtualAudioStatus:
    """Idempotently create PipeWire/PulseAudio virtual speaker and mic for Google Meet."""
    status = get_virtual_audio_status()

    if not status.rx_sink_ready:
        _run_pactl(
            "load-module",
            "module-null-sink",
            f"sink_name={VIRTUAL_RX_SINK}",
            f'sink_properties=device.description="{VIRTUAL_RX_DESCRIPTION}"',
        )

    if not status.tx_sink_ready:
        _run_pactl(
            "load-module",
            "module-null-sink",
            f"sink_name={VIRTUAL_TX_SINK}",
            f'sink_properties=device.description="{VIRTUAL_TX_SINK_DESCRIPTION}"',
        )

    if not status.tx_mic_ready:
        _run_pactl(
            "load-module",
            "module-remap-source",
            f"master={VIRTUAL_TX_SINK}.monitor",
            f"source_name={VIRTUAL_TX_MIC}",
            f'source_properties=device.description="{VIRTUAL_TX_MIC_DESCRIPTION}"',
        )

    return get_virtual_audio_status()


def teardown_virtual_audio() -> dict[str, Any]:
    """Unload only virtual audio modules created by Meet Live Translator."""
    removed_ids: list[int] = []
    markers = (VIRTUAL_TX_MIC, VIRTUAL_TX_SINK, VIRTUAL_RX_SINK)

    try:
        res = _run_pactl("list", "short", "modules", check=True)
    except Exception as exc:
        return {"removed_module_ids": removed_ids, "error": str(exc)}

    # Unload remap-source first so master sinks unload cleanly
    to_unload: list[tuple[int, int]] = []
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        idx_str, name, argument = parts[0].strip(), parts[1].strip(), parts[2]
        if any(m in argument for m in markers):
            try:
                mod_idx = int(idx_str)
            except ValueError:
                continue
            priority = 0 if name == "module-remap-source" else 1
            to_unload.append((priority, mod_idx))

    for _, mod_idx in sorted(to_unload):
        unload_res = _run_pactl("unload-module", str(mod_idx), check=False)
        if unload_res.returncode == 0:
            removed_ids.append(mod_idx)

    return {
        "removed_module_ids": removed_ids,
        "status": get_virtual_audio_status().to_dict(),
    }
