"""Local LAN client wrapping TinyTuya for discovery and status/sensor reads."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import tinytuya

from .models import DeviceConfig, DeviceStatus, DiscoveredDevice

SUPPORTED_VERSIONS: tuple[str, ...] = ("3.3", "3.4", "3.5", "3.1", "3.2")

ERROR_HINTS: dict[str, str] = {
    "901": (
        "Could not connect to device port 6668. Make sure this machine is on the "
        "same LAN/VLAN as the device and close the Smart Life/Tuya app (some "
        "devices allow only one local TCP connection at a time)."
    ),
    "902": "Timed out waiting for device response. Check Wi-Fi signal or increase --timeout.",
    "904": "Unexpected payload from device. Try a different protocol --version (e.g. 3.3, 3.4, or 3.5).",
    "905": "Device IP is unreachable. Run `tuya-local scan` to verify the device's current IP.",
    "908": "Device uses protocol 22 (device22). Re-run status or specify dev_type='device22'.",
    "914": (
        "Local key or protocol version mismatch. Verify the local key (keys "
        "rotate whenever a device is re-paired) or try --version auto."
    ),
}


def scan_network(max_retry: int = 15, force_scan: bool = False) -> list[DiscoveredDevice]:
    """Scan the local network for Tuya devices broadcasting on UDP 6666/6667/7000."""
    raw = tinytuya.deviceScan(
        verbose=False,
        maxretry=max_retry,
        color=False,
        poll=False,
        forcescan=force_scan,
    )
    if not isinstance(raw, dict):
        return []

    discovered: list[DiscoveredDevice] = []
    for ip_or_key, info in raw.items():
        if not isinstance(info, dict):
            continue
        device_id = str(info.get("gwId") or info.get("id") or "").strip()
        ip = str(info.get("ip") or ip_or_key).strip()
        version = str(info.get("version") or info.get("ver") or "").strip()
        product_key = str(info.get("productKey") or "").strip()
        mac = str(info.get("mac") or "").strip()
        if not device_id and not ip:
            continue
        discovered.append(
            DiscoveredDevice(
                device_id=device_id,
                ip=ip,
                version=version,
                product_key=product_key,
                mac=mac,
            )
        )

    discovered.sort(key=lambda d: (d.ip, d.device_id))
    return discovered


def _extract_sensors(device: DeviceConfig, dps: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map raw DPS keys into friendly sensor dictionaries using device.dps_map."""
    sensors: dict[str, dict[str, Any]] = {}
    for dp_id, raw_value in sorted(dps.items(), key=lambda item: _dp_sort_key(item[0])):
        dp_key = str(dp_id)
        meta = device.dps_map.get(dp_key)
        if meta is not None:
            sensors[meta.name] = {
                "dp": dp_key,
                "value": meta.format_value(raw_value),
                "raw": raw_value,
                "unit": meta.unit,
            }
        else:
            sensors[f"dp_{dp_key}"] = {
                "dp": dp_key,
                "value": raw_value,
                "raw": raw_value,
                "unit": "",
            }
    return sensors


def _dp_sort_key(dp_id: str) -> tuple[int, int | str]:
    try:
        return (0, int(dp_id))
    except ValueError:
        return (1, dp_id)


def _hint_for_error(err_code: str | None) -> str | None:
    if not err_code:
        return None
    return ERROR_HINTS.get(str(err_code))


def _query_once(
    device: DeviceConfig,
    version: str,
    timeout: float,
    refresh_dps: list[int] | None = None,
) -> tuple[dict[str, Any], float]:
    """Open a single local LAN request to a Tuya device and return (response, latency_ms)."""
    start = time.perf_counter()
    client = tinytuya.Device(
        dev_id=device.device_id,
        address=device.ip,
        local_key=device.local_key,
        connection_timeout=timeout,
        version=float(version),
        connection_retry_limit=1,
        connection_retry_delay=1,
    )
    try:
        if refresh_dps:
            client.updatedps(refresh_dps)
        response = client.status()
    finally:
        if hasattr(client, "close"):
            try:
                client.close()
            except Exception:
                pass
    latency_ms = (time.perf_counter() - start) * 1000.0
    if not isinstance(response, dict):
        return ({"Error": f"Unexpected response type: {type(response).__name__}", "Err": "900"}, latency_ms)
    return response, latency_ms


def _versions_to_try(device: DeviceConfig, retry_versions: bool) -> list[str]:
    configured = (device.version or "").strip().lower()
    if configured in ("", "auto"):
        return list(SUPPORTED_VERSIONS)
    if retry_versions:
        others = [v for v in SUPPORTED_VERSIONS if v != configured]
        return [configured, *others]
    return [configured]


def read_device_status(
    device: DeviceConfig,
    timeout: float = 5.0,
    retry_versions: bool = False,
    refresh_dps: list[int] | None = None,
) -> DeviceStatus:
    """Read current DPS values and formatted sensor readings from a Tuya device over LAN."""
    if not device.local_key:
        return DeviceStatus(
            device=device,
            online=False,
            version_used=device.version or "unknown",
            error="Missing local_key for device",
            hint="Add the device's local key to devices.json (run `python -m tinytuya wizard`) or pass --key.",
        )

    versions = _versions_to_try(device, retry_versions=retry_versions)
    last_error = "No response from device"
    last_code: str | None = None
    last_version = versions[0]
    last_latency = 0.0

    for version in versions:
        last_version = version
        try:
            response, latency_ms = _query_once(
                device=device,
                version=version,
                timeout=timeout,
                refresh_dps=refresh_dps,
            )
            last_latency = latency_ms
        except Exception as exc:
            last_error = str(exc)
            last_code = None
            continue

        if "dps" in response and isinstance(response["dps"], dict):
            raw_dps = {str(k): v for k, v in response["dps"].items()}
            return DeviceStatus(
                device=device,
                online=True,
                version_used=version,
                raw_dps=raw_dps,
                sensors=_extract_sensors(device, raw_dps),
                latency_ms=latency_ms,
            )

        last_code = str(response.get("Err") or "") or None
        last_error = str(response.get("Error") or "Unknown Tuya error")
        if last_code:
            last_error = f"[{last_code}] {last_error}"

        # Only try alternate protocol versions for payload/key/version errors.
        if last_code not in ("904", "914", "900"):
            break

    return DeviceStatus(
        device=device,
        online=False,
        version_used=last_version,
        latency_ms=last_latency,
        error=last_error,
        hint=_hint_for_error(last_code),
    )


def read_all_statuses(
    devices: list[DeviceConfig],
    timeout: float = 5.0,
    retry_versions: bool = False,
    refresh_dps: list[int] | None = None,
    max_workers: int = 8,
) -> list[DeviceStatus]:
    """Query multiple Tuya devices concurrently while preserving config order."""
    if not devices:
        return []
    if len(devices) == 1:
        return [
            read_device_status(
                devices[0],
                timeout=timeout,
                retry_versions=retry_versions,
                refresh_dps=refresh_dps,
            )
        ]

    results: list[DeviceStatus | None] = [None] * len(devices)
    worker_count = min(max_workers, len(devices))
    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        future_to_idx = {
            pool.submit(
                read_device_status,
                device,
                timeout,
                retry_versions,
                refresh_dps,
            ): idx
            for idx, device in enumerate(devices)
        }
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            results[idx] = future.result()

    return [status for status in results if status is not None]
