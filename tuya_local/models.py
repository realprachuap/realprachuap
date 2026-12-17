"""Data models and configuration loaders for local Tuya devices."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DpsField:
    """Metadata describing how to label and scale a Tuya Data Point (DPS)."""

    name: str
    unit: str = ""
    scale: float = 1.0

    def format_value(self, raw_value: Any) -> Any:
        """Apply numeric scaling when applicable while preserving booleans/strings."""
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
            return raw_value
        if self.scale == 1.0:
            return raw_value
        scaled = raw_value * self.scale
        return round(scaled, 4)


@dataclass(frozen=True)
class DeviceConfig:
    """Configuration required to query a Tuya device over the local LAN."""

    name: str
    device_id: str
    ip: str
    local_key: str
    version: str = "3.3"
    category: str = ""
    dps_map: dict[str, DpsField] = field(default_factory=dict)

    def masked_key(self) -> str:
        """Return a redacted version of the local key for safe display."""
        if not self.local_key:
            return "(missing)"
        if len(self.local_key) <= 4:
            return "*" * len(self.local_key)
        return f"{self.local_key[:2]}{'*' * (len(self.local_key) - 4)}{self.local_key[-2:]}"


@dataclass(frozen=True)
class DiscoveredDevice:
    """A Tuya device discovered on the local network via UDP broadcast."""

    device_id: str
    ip: str
    version: str
    product_key: str = ""
    mac: str = ""


@dataclass(frozen=True)
class DeviceStatus:
    """Result of querying a Tuya device over LAN."""

    device: DeviceConfig
    online: bool
    version_used: str
    raw_dps: dict[str, Any] = field(default_factory=dict)
    sensors: dict[str, dict[str, Any]] = field(default_factory=dict)
    latency_ms: float = 0.0
    error: str | None = None
    hint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize status into a JSON-friendly dictionary."""
        return {
            "name": self.device.name,
            "id": self.device.device_id,
            "ip": self.device.ip,
            "version": self.version_used,
            "online": self.online,
            "latency_ms": round(self.latency_ms, 1),
            "sensors": self.sensors,
            "dps": self.raw_dps,
            "error": self.error,
            "hint": self.hint,
        }


def _parse_dps_map(entry: dict[str, Any]) -> dict[str, DpsField]:
    """Extract DPS metadata from either custom `dps_map` or TinyTuya `mapping`."""
    parsed: dict[str, DpsField] = {}

    # Support TinyTuya wizard `mapping` format:
    # {"1": {"code": "switch_1", "type": "Boolean", "values": {...}}}
    wizard_mapping = entry.get("mapping")
    if isinstance(wizard_mapping, dict):
        for dp_id, meta in wizard_mapping.items():
            if not isinstance(meta, dict):
                continue
            code = str(meta.get("code") or f"dp_{dp_id}")
            values = meta.get("values") if isinstance(meta.get("values"), dict) else {}
            unit = str(values.get("unit") or "")
            raw_scale = values.get("scale")
            scale = 1.0
            if isinstance(raw_scale, (int, float)) and raw_scale > 0:
                # TinyTuya/Tuya Cloud reports `scale` as decimal places (e.g. 1 => /10)
                scale = 10.0 ** (-int(raw_scale))
            parsed[str(dp_id)] = DpsField(name=code, unit=unit, scale=scale)

    # Custom `dps_map` takes precedence over wizard `mapping`:
    # {"19": {"name": "power", "unit": "W", "scale": 0.1}} or {"1": "switch"}
    custom_map = entry.get("dps_map")
    if isinstance(custom_map, dict):
        for dp_id, spec in custom_map.items():
            key = str(dp_id)
            if isinstance(spec, str):
                parsed[key] = DpsField(name=spec)
            elif isinstance(spec, dict):
                parsed[key] = DpsField(
                    name=str(spec.get("name") or f"dp_{key}"),
                    unit=str(spec.get("unit") or ""),
                    scale=float(spec.get("scale", 1.0)),
                )

    return parsed


def load_devices(path: str | Path) -> list[DeviceConfig]:
    """Load Tuya devices from a TinyTuya `devices.json` or custom config file.

    Accepts either:
    - A JSON list of device objects (TinyTuya wizard `devices.json` format)
    - A JSON object with a top-level `"devices"` list
    """
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Device config file not found: {config_path}")

    data = json.loads(config_path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("devices"), list):
        raw_devices = data["devices"]
    elif isinstance(data, list):
        raw_devices = data
    else:
        raise ValueError(
            f"Unsupported config format in {config_path}: expected a JSON array "
            'or an object with a "devices" list.'
        )

    devices: list[DeviceConfig] = []
    for index, entry in enumerate(raw_devices):
        if not isinstance(entry, dict):
            raise ValueError(f"Device entry #{index} must be a JSON object.")

        device_id = str(entry.get("id") or entry.get("device_id") or "").strip()
        if not device_id:
            raise ValueError(f"Device entry #{index} is missing 'id'.")

        name = str(entry.get("name") or device_id).strip()
        ip = str(entry.get("ip") or entry.get("address") or "Auto").strip()
        local_key = str(entry.get("key") or entry.get("local_key") or "").strip()
        version = str(entry.get("version") or entry.get("ver") or "3.3").strip()
        category = str(entry.get("category") or "").strip()

        devices.append(
            DeviceConfig(
                name=name,
                device_id=device_id,
                ip=ip,
                local_key=local_key,
                version=version,
                category=category,
                dps_map=_parse_dps_map(entry),
            )
        )

    return devices
