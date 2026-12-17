"""Unit tests for tuya_local models, LAN client, and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tuya_local import (
    DeviceConfig,
    DpsField,
    load_devices,
    read_all_statuses,
    read_device_status,
    scan_network,
)
from tuya_local.cli import main


def test_load_devices_custom_format(tmp_path: Path) -> None:
    cfg = tmp_path / "devices.json"
    cfg.write_text(
        json.dumps(
            {
                "devices": [
                    {
                        "name": "Office Plug",
                        "id": "dev123",
                        "ip": "192.168.1.20",
                        "key": "0123456789abcdef",
                        "version": "3.4",
                        "dps_map": {
                            "1": "switch",
                            "19": {"name": "power", "unit": "W", "scale": 0.1},
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    devices = load_devices(cfg)
    assert len(devices) == 1
    d = devices[0]
    assert d.name == "Office Plug"
    assert d.device_id == "dev123"
    assert d.ip == "192.168.1.20"
    assert d.version == "3.4"
    assert d.masked_key() == "01************ef"
    assert d.dps_map["1"] == DpsField(name="switch", unit="", scale=1.0)
    assert d.dps_map["19"].format_value(125) == 12.5


def test_load_devices_tinytuya_wizard_mapping(tmp_path: Path) -> None:
    cfg = tmp_path / "devices.json"
    cfg.write_text(
        json.dumps(
            [
                {
                    "name": "Temp Sensor",
                    "id": "bf999",
                    "ip": "192.168.1.33",
                    "key": "abcdef0123456789",
                    "version": "3.3",
                    "mapping": {
                        "1": {
                            "code": "va_temperature",
                            "type": "Integer",
                            "values": {"unit": "C", "scale": 1},
                        }
                    },
                }
            ]
        ),
        encoding="utf-8",
    )

    devices = load_devices(cfg)
    assert len(devices) == 1
    assert devices[0].dps_map["1"].name == "va_temperature"
    assert devices[0].dps_map["1"].unit == "C"
    assert devices[0].dps_map["1"].format_value(265) == 26.5


def test_scan_network_parses_and_sorts() -> None:
    fake_scan = {
        "192.168.1.55": {
            "gwId": "id_b",
            "ip": "192.168.1.55",
            "version": "3.4",
            "productKey": "pk_b",
            "mac": "aa:bb:cc:dd:ee:02",
        },
        "192.168.1.12": {
            "gwId": "id_a",
            "ip": "192.168.1.12",
            "version": "3.3",
            "productKey": "pk_a",
            "mac": "aa:bb:cc:dd:ee:01",
        },
    }
    with patch("tuya_local.client.tinytuya.deviceScan", return_value=fake_scan):
        found = scan_network(max_retry=3)

    assert [d.ip for d in found] == ["192.168.1.12", "192.168.1.55"]
    assert found[0].device_id == "id_a"
    assert found[1].version == "3.4"


def test_read_device_status_success_and_refresh_dps() -> None:
    device = DeviceConfig(
        name="Plug",
        device_id="dev1",
        ip="192.168.1.50",
        local_key="0123456789abcdef",
        version="3.3",
        dps_map={
            "1": DpsField("switch"),
            "19": DpsField("power", unit="W", scale=0.1),
        },
    )

    mock_client = MagicMock()
    mock_client.status.return_value = {"dps": {"1": True, "19": 432, "20": 2305}}

    with patch("tuya_local.client.tinytuya.Device", return_value=mock_client) as device_cls:
        status = read_device_status(device, timeout=3.0, refresh_dps=[18, 19, 20])

    device_cls.assert_called_once()
    mock_client.updatedps.assert_called_once_with([18, 19, 20])
    mock_client.close.assert_called_once()
    assert status.online is True
    assert status.sensors["switch"]["value"] is True
    assert status.sensors["power"]["value"] == 43.2
    assert status.sensors["power"]["unit"] == "W"
    assert status.sensors["dp_20"]["value"] == 2305


def test_read_device_status_auto_version_fallback() -> None:
    device = DeviceConfig(
        name="Sensor",
        device_id="dev2",
        ip="192.168.1.51",
        local_key="0123456789abcdef",
        version="3.3",
    )

    first = MagicMock()
    first.status.return_value = {"Error": "Check device key or version", "Err": "914"}
    second = MagicMock()
    second.status.return_value = {"dps": {"1": 248}}

    with patch("tuya_local.client.tinytuya.Device", side_effect=[first, second]):
        status = read_device_status(device, retry_versions=True)

    assert status.online is True
    assert status.version_used == "3.4"
    assert status.raw_dps == {"1": 248}


def test_read_device_status_error_includes_hint() -> None:
    device = DeviceConfig(
        name="Offline Plug",
        device_id="dev3",
        ip="192.168.1.99",
        local_key="0123456789abcdef",
        version="3.3",
    )

    mock_client = MagicMock()
    mock_client.status.return_value = {"Error": "Network Error: Unable to Connect", "Err": "901"}

    with patch("tuya_local.client.tinytuya.Device", return_value=mock_client):
        status = read_device_status(device)

    assert status.online is False
    assert status.error == "[901] Network Error: Unable to Connect"
    assert status.hint is not None
    assert "6668" in status.hint


def test_read_all_statuses_preserves_order() -> None:
    devices = [
        DeviceConfig(name="A", device_id="1", ip="192.168.1.10", local_key="aaaaaaaaaaaaaaaa"),
        DeviceConfig(name="B", device_id="2", ip="192.168.1.11", local_key="bbbbbbbbbbbbbbbb"),
    ]

    def fake_device(dev_id: str, **_kwargs):
        m = MagicMock()
        m.status.return_value = {"dps": {"1": dev_id}}
        return m

    with patch("tuya_local.client.tinytuya.Device", side_effect=fake_device):
        statuses = read_all_statuses(devices)

    assert [s.device.name for s in statuses] == ["A", "B"]
    assert [s.raw_dps["1"] for s in statuses] == ["1", "2"]


def test_cli_list_and_status_json(capsys: pytest.CaptureFixture[str]) -> None:
    example_cfg = Path(__file__).resolve().parent.parent / "devices.example.json"
    exit_code = main(["list", "--config", str(example_cfg), "--json"])
    assert exit_code == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 2
    assert "*" in listed[0]["key"]

    mock_client = MagicMock()
    mock_client.status.return_value = {"dps": {"1": True, "19": 155}}
    with patch("tuya_local.client.tinytuya.Device", return_value=mock_client):
        status_code = main(
            [
                "status",
                "--config",
                str(example_cfg),
                "--name",
                "Smart Plug",
                "--json",
            ]
        )

    assert status_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["devices"]) == 1
    assert payload["devices"][0]["sensors"]["power"]["value"] == 15.5
