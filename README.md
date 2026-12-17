# Tuya Local LAN Monitor (Python)

Connect directly to Tuya / Smart Life Wi-Fi devices on your local network (LAN) using Python and [`tinytuya`](https://github.com/jasonacox/tinytuya) to:

- **Discover** Tuya devices on your LAN (IP, Device ID, protocol version)
- **List** configured devices safely (local keys masked by default)
- **Read live status & sensor values (DPS)** from one or all devices concurrently, with optional scaling/unit mapping and continuous `--watch` polling

> **Note:** Run this tool on a machine connected to the **same local Wi-Fi / LAN subnet** as your Tuya devices (UDP ports `6666`/`6667`/`7000` for discovery, TCP port `6668` for status reads).

---

## 1. Install

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
```

## 2. Get Your Device ID, IP, and Local Key

### Option A: Use TinyTuya's built-in wizard (recommended if you don't have local keys yet)

```bash
python -m tinytuya wizard
```

This creates a `devices.json` file in the current directory with every device's `name`, `id`, `ip`, `key`, `version`, and `mapping`. (`devices.json` is listed in `.gitignore` so your keys won't be committed.)

### Option B: Create `devices.json` manually

1. Scan your LAN to find each device's **IP**, **Device ID**, and **Protocol Version**:

   ```bash
   tuya-local scan
   ```

2. Copy [`devices.example.json`](devices.example.json) to `devices.json` and fill in your `id`, `ip`, `key`, and `version` (`3.1`, `3.2`, `3.3`, `3.4`, or `3.5`, or `"auto"`).

---

## 3. Usage

### Discover devices on your LAN

```bash
tuya-local scan
tuya-local scan --json
```

### List configured devices

```bash
tuya-local list
tuya-local list --config devices.json --show-keys
```

### Read status & sensor data

```bash
# Query all devices in devices.json concurrently
tuya-local status

# Filter by device name or ID
tuya-local status --name "Smart Plug"
tuya-local status --id bf0000000000000000plug

# Direct one-off query without a config file
tuya-local status \
  --id YOUR_DEVICE_ID \
  --ip 192.168.1.50 \
  --key YOUR_LOCAL_KEY \
  --version 3.3

# Continuously monitor every 5 seconds
tuya-local status --name "Smart Plug" --watch 5

# Actively refresh energy/power DPS registers before reading (useful for smart plugs)
tuya-local status --name "Smart Plug" --refresh-dps 18,19,20

# Try protocol versions automatically if unsure of version (3.3 / 3.4 / 3.5 / 3.1 / 3.2)
tuya-local status --auto-version

# Machine-readable JSON output
tuya-local status --json
```

You can also invoke the CLI via Python directly:

```bash
python -m tuya_local status
```

---

## 4. Python API Example

```python
from tuya_local import DeviceConfig, DpsField, read_device_status

plug = DeviceConfig(
    name="Office Plug",
    device_id="bf0000000000000000plug",
    ip="192.168.1.50",
    local_key="YOUR_LOCAL_KEY",
    version="3.3",
    dps_map={
        "1": DpsField("switch"),
        "19": DpsField("power", unit="W", scale=0.1),
        "20": DpsField("voltage", unit="V", scale=0.1),
    },
)

status = read_device_status(plug, refresh_dps=[18, 19, 20])
if status.online:
    print(status.sensors)
else:
    print("Error:", status.error, "| Hint:", status.hint)
```

---

## 5. Troubleshooting

- **Error `901` (Unable to Connect):** Many Tuya devices only accept one local TCP connection on port `6668` at a time. Close the Smart Life / Tuya mobile app (or pause Home Assistant LocalTuya) and try again.
- **Error `914` (Key or Version Mismatch):** Local keys rotate whenever a device is removed and re-paired. Re-run `python -m tinytuya wizard` or try `--auto-version`.
- **Smart Plugs showing `0 W` until refreshed:** Pass `--refresh-dps 18,19,20` (common energy monitoring DPS IDs) to request a fresh sensor update before reading `status()`.
- **Battery-powered Wi-Fi sensors:** Battery sensors sleep to save power and only open TCP briefly when triggered; they may appear offline to on-demand LAN polls unless woken or bridged via a Zigbee/BLE gateway.
