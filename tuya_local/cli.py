"""Command-line interface for discovering Tuya devices and reading LAN status/sensors."""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from typing import Sequence

from .client import read_all_statuses, read_device_status, scan_network
from .models import DeviceConfig, DeviceStatus, DiscoveredDevice, load_devices


def _format_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def fmt_row(cols: list[str]) -> str:
        return "  ".join(col.ljust(widths[i]) for i, col in enumerate(cols))

    lines = [
        fmt_row(headers),
        "  ".join("-" * w for w in widths),
    ]
    lines.extend(fmt_row(row) for row in rows)
    return "\n".join(lines)


def _format_sensor_value(sensor: dict[str, object]) -> str:
    value = sensor.get("value")
    unit = str(sensor.get("unit") or "")
    if isinstance(value, bool):
        text = "ON" if value else "OFF"
    else:
        text = str(value)
    return f"{text} {unit}".strip()


def _print_statuses(statuses: list[DeviceStatus], as_json: bool) -> None:
    if as_json:
        payload = {
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            "devices": [s.to_dict() for s in statuses],
        }
        print(json.dumps(payload, indent=2))
        return

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"Tuya Local Status ({timestamp})")
    print("=" * 60)
    for status in statuses:
        state_badge = "ONLINE" if status.online else "OFFLINE"
        print(
            f"\n[{state_badge}] {status.device.name} "
            f"(id={status.device.device_id}, ip={status.device.ip}, "
            f"v{status.version_used}, {status.latency_ms:.0f} ms)"
        )
        if not status.online:
            print(f"  Error: {status.error}")
            if status.hint:
                print(f"  Hint:  {status.hint}")
            continue

        if not status.sensors:
            print("  (No DPS values returned)")
            continue

        rows = [
            [
                str(info["dp"]),
                name,
                _format_sensor_value(info),
                str(info["raw"]),
            ]
            for name, info in status.sensors.items()
        ]
        table = _format_table(["DP", "Sensor / Name", "Value", "Raw"], rows)
        for line in table.splitlines():
            print(f"  {line}")


def _cmd_scan(args: argparse.Namespace) -> int:
    devices: list[DiscoveredDevice] = scan_network(
        max_retry=args.retries,
        force_scan=args.force,
    )
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "id": d.device_id,
                        "ip": d.ip,
                        "version": d.version,
                        "product_key": d.product_key,
                        "mac": d.mac,
                    }
                    for d in devices
                ],
                indent=2,
            )
        )
        return 0

    if not devices:
        print("No Tuya devices discovered on the local network.")
        print("Ensure this machine is on the same Wi-Fi/subnet as your Tuya devices (UDP 6666/6667/7000).")
        return 0

    rows = [
        [d.ip, d.device_id, d.version or "-", d.product_key or "-", d.mac or "-"]
        for d in devices
    ]
    print(_format_table(["IP", "Device ID", "Version", "Product Key", "MAC"], rows))
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    devices = load_devices(args.config)
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "name": d.name,
                        "id": d.device_id,
                        "ip": d.ip,
                        "version": d.version,
                        "key": d.local_key if args.show_keys else d.masked_key(),
                        "category": d.category,
                        "mapped_dps": len(d.dps_map),
                    }
                    for d in devices
                ],
                indent=2,
            )
        )
        return 0

    if not devices:
        print(f"No devices found in {args.config}.")
        return 0

    rows = [
        [
            d.name,
            d.device_id,
            d.ip,
            d.version,
            d.local_key if args.show_keys else d.masked_key(),
            str(len(d.dps_map)),
        ]
        for d in devices
    ]
    print(_format_table(["Name", "Device ID", "IP", "Version", "Local Key", "Mapped DPS"], rows))
    return 0


def _resolve_target_devices(args: argparse.Namespace) -> list[DeviceConfig]:
    # Direct one-off device query via CLI arguments
    if args.ip or args.key:
        if not (args.id and args.ip and args.key):
            raise ValueError(
                "Direct mode requires --id, --ip, and --key together."
            )
        return [
            DeviceConfig(
                name=args.name or args.id,
                device_id=args.id,
                ip=args.ip,
                local_key=args.key,
                version=args.version or "3.3",
            )
        ]

    devices = load_devices(args.config)
    if args.id:
        devices = [d for d in devices if d.device_id == args.id]
    if args.name:
        needle = args.name.lower()
        devices = [d for d in devices if needle in d.name.lower()]
    if not devices:
        raise ValueError("No matching devices found.")
    return devices


def _parse_refresh_dps(raw: str | None) -> list[int] | None:
    if not raw:
        return None
    return [int(part.strip()) for part in raw.split(",") if part.strip()]


def _cmd_status(args: argparse.Namespace) -> int:
    devices = _resolve_target_devices(args)
    refresh_dps = _parse_refresh_dps(args.refresh_dps)

    def poll_once() -> list[DeviceStatus]:
        if len(devices) == 1:
            return [
                read_device_status(
                    devices[0],
                    timeout=args.timeout,
                    retry_versions=args.auto_version,
                    refresh_dps=refresh_dps,
                )
            ]
        return read_all_statuses(
            devices,
            timeout=args.timeout,
            retry_versions=args.auto_version,
            refresh_dps=refresh_dps,
        )

    if args.watch is None:
        statuses = poll_once()
        _print_statuses(statuses, as_json=args.json)
        return 0 if any(s.online for s in statuses) else 1

    interval = max(1.0, float(args.watch))
    try:
        while True:
            statuses = poll_once()
            _print_statuses(statuses, as_json=args.json)
            if not args.json:
                print(f"\nRefreshing every {interval:g}s (Ctrl+C to stop)...")
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="tuya-local",
        description="Discover local Tuya devices and read status/sensor data over LAN.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan_parser = subparsers.add_parser(
        "scan",
        help="Scan the local network (UDP 6666/6667/7000) for Tuya devices.",
    )
    scan_parser.add_argument(
        "--retries",
        type=int,
        default=15,
        help="Number of UDP listen loops (default: 15).",
    )
    scan_parser.add_argument(
        "--force",
        action="store_true",
        help="Force network IP scan in addition to passive UDP broadcast listening.",
    )
    scan_parser.add_argument("--json", action="store_true", help="Output JSON.")
    scan_parser.set_defaults(func=_cmd_scan)

    list_parser = subparsers.add_parser(
        "list",
        help="List configured Tuya devices from devices.json.",
    )
    list_parser.add_argument(
        "--config",
        default="devices.json",
        help="Path to devices JSON file (default: devices.json).",
    )
    list_parser.add_argument(
        "--show-keys",
        action="store_true",
        help="Show full local keys instead of masked keys.",
    )
    list_parser.add_argument("--json", action="store_true", help="Output JSON.")
    list_parser.set_defaults(func=_cmd_list)

    status_parser = subparsers.add_parser(
        "status",
        help="Read live status and sensor DPS values from one or all Tuya devices.",
    )
    status_parser.add_argument(
        "--config",
        default="devices.json",
        help="Path to devices JSON file (default: devices.json).",
    )
    status_parser.add_argument("--id", help="Device ID (filters config or used for direct query).")
    status_parser.add_argument("--name", help="Filter configured devices by name substring.")
    status_parser.add_argument("--ip", help="Device LAN IP address (direct query mode).")
    status_parser.add_argument("--key", help="Device local key (direct query mode).")
    status_parser.add_argument(
        "--version",
        default="3.3",
        help="Tuya protocol version (e.g. 3.3, 3.4, 3.5, or auto). Default: 3.3.",
    )
    status_parser.add_argument(
        "--auto-version",
        action="store_true",
        help="Automatically try fallback protocol versions (3.3, 3.4, 3.5, 3.1, 3.2) on mismatch.",
    )
    status_parser.add_argument(
        "--refresh-dps",
        help="Comma-separated DPS indices to actively refresh before reading (e.g. 18,19,20 for energy plugs).",
    )
    status_parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="Socket timeout in seconds (default: 5.0).",
    )
    status_parser.add_argument(
        "--watch",
        type=float,
        default=None,
        metavar="SECONDS",
        help="Continuously poll every N seconds until Ctrl+C.",
    )
    status_parser.add_argument("--json", action="store_true", help="Output JSON.")
    status_parser.set_defaults(func=_cmd_status)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the tuya-local CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
