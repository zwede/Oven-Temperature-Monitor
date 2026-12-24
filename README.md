# Quick Start

You need wifi.
If you are using it in a wifi network you haven't used before, turn on the box and it will make a hotspot. Connect to the hotspot and it will run you through how to connect to wifi. Connect to the same network your laptop is connected to.

If you have already done this step, the box will connect automatically and start running.

To view temperatures, download and run `./dist/OvenTemperatureMonitor.exe`. It will open in a web browser.

Almost everything else in this repo is AI generated.

# Oven Temperature Monitor firmware

The ESP32 firmware is configured with ESPHome in
[`oven-temperature-monitor.yaml`](./oven-temperature-monitor.yaml). It uses the
ADS1115 at address `0x48`, on the ESP32's usual I2C pins GPIO21 (SDA) and GPIO22
(SCL).

## Setup

1. Install ESPHome in a Python environment.
2. Copy `secrets.yaml.example` to `secrets.yaml` and choose values for
   `fallback_ap_password` and `ota_password`. `secrets.yaml` is ignored by
   version control. The home Wi-Fi SSID and password are entered through the
   captive portal, not embedded in the firmware.
3. Validate and compile:

   ```text
   esphome config oven-temperature-monitor.yaml
   esphome compile oven-temperature-monitor.yaml
   ```

4. Connect the ESP32 over USB for the first flash. The initial flash is still
   required to install this provisioning firmware:

   ```text
   esphome run oven-temperature-monitor.yaml
   ```

## Configure or change Wi-Fi without reflashing

The firmware uses ESPHome's fallback access point and captive portal. On first
boot, or after it cannot join its saved Wi-Fi network for about 90 seconds, it
creates the `OvenTempMonitor-Setup` network. Connect a phone or laptop to that
network using the `fallback_ap_password` from `secrets.yaml`, then follow the
portal page. If it does not open automatically, browse to
`http://192.168.4.1/` and enter the new network's Wi-Fi details. ESPHome saves
the credentials for later boots.

When moving the monitor to a different network, power it on where the old
network is unavailable and repeat the portal steps. The setup access point
stays available while the monitor cannot connect; `reboot_timeout: 0s` prevents
it from rebooting while disconnected. After provisioning, the laptop client
can connect to `oven-temperature-monitor.local` or the ESP32's IP address.

Each ADS1115 channel is sampled five times per second, and the ESP32 forms a
one-second moving average before storing and sending the readings as signed ADC
counts. The laptop graph converts those counts to temperature by interpolating
the 300 points in `client/static/calibration.csv`. That file currently contains
placeholder values based on the assumed 10 kΩ NTC/Beta model; replace them with
measured calibration points before relying on the temperature readings. The
ADS1115 gain is set for a 4.096 V full scale.

## Laptop client and live data

The native API is unencrypted and listens on port 6053. This avoids a shared
API key in the downloaded client, but any device on the same network can read
sensor data. Use only on a trusted network. OTA updates remain protected by the
separate password in `secrets.yaml`.

`aioesphomeapi` can
subscribe to the `Temperature Record Stream` text sensor. Its state is a JSON
record with this shape:

```json
{
  "session": "boot-session-id",
  "sequence": 1,
  "timestamp": 1700000000,
  "uptime_ms": 1000,
  "unit": "ADC counts",
  "values": [8123, 8210, 7998, 8301],
  "attempt": 1
}
```

`timestamp` is the SNTP-anchored Unix time in seconds, or `0` until the ESP32
has a valid clock. The anchor and sequence provide timestamps as each reading
is sent. The client exports this Unix timestamp, local ISO-8601 time matching
the graph, and ISO-8601 UTC time alongside the raw ADC counts. `uptime_ms` is
derived from the ESP32's uptime at the first sample and the one-second sample
sequence. The `session` changes on each ESP32 boot (and if its 32-bit sequence
reaches its maximum). The client deduplicates by `(session, sequence)` and
accepts sequence gaps when it has been disconnected.

The ESP32 does not keep a record backlog: it publishes each one-second averaged
reading as soon as it is sampled. The sensor filters retain only the short
sample window needed to compute the average. If the laptop is asleep or
disconnected, readings from that period are not saved and cannot be replayed.
The API and Wi-Fi reboot timeouts are disabled so a sleeping laptop does not
cause an unnecessary ESP32 reboot.

The standalone Windows graphing client is in [`client/`](./client/). It
connects directly to the ESPHome API, opens a local Chart.js graph in the
browser, reconnects after network interruption, converts ADC counts to
estimated temperatures, and offers user-triggered CSV export. The graph uses
the ESP32-anchored timestamps (displayed in the laptop's local timezone).
See [`client/README.md`](./client/README.md) for the download, first-run, and
release instructions.

