# Oven Temperature Monitor laptop client

The Windows client connects directly to the ESPHome native API, buffers received
readings in memory, and opens a local graph in your default web browser. It
does not require Python, Home Assistant, a browser extension, or an internet
connection after it has been downloaded.

## Run the client

1. Download `OvenTemperatureMonitor-win64.zip` from the project's GitHub
   **Releases** page.
2. Extract the ZIP to a folder you plan to keep, such as
   `Documents\Oven Temperature Monitor`. Do not move or delete the executable
   after creating the shortcut.
3. Double-click `OvenTemperatureMonitor.exe`. The graph opens in your browser,
   and the client creates an **Oven Temperature Monitor** shortcut on your
   Windows desktop.
4. The client first tries `oven-temperature-monitor.local`. If that name does
   not resolve, enter the ESP32's IP address in the graph's connection field
   and click **Connect**. The laptop and ESP32 must be on the same local
   network.

The graph refreshes once per second. It supports four editable line names and
colors, follows the system theme, and uses ESP32-anchored timestamps on the
x-axis. Scroll over the graph to zoom the Y axis; use Shift+scroll or horizontal
scroll to zoom the X axis independently. Left-click and drag to pan, and
double-click to reset the axes. Each probe can have its own alarm enabled and
temperature threshold; once reached, its repeating ding continues until you
dismiss it or turn that alarm off. Use **Save CSV** at the bottom of the page
to download the records currently held by the client. A CSV is created only
when you click that button. The client retains up to six hours of one-second
records in memory for the current device session.

The ESP32 sends one-second averaged raw ADC counts. The graph converts these
to temperature by linearly interpolating the 300 points in
[`static/calibration.csv`](./static/calibration.csv). The bundled CSV contains
placeholder values based on an assumed 10 kΩ NTC thermistor, 10 kΩ divider
resistor, 3.3 V supply, and Beta value of 3950 K; it is not calibration data.
Replace its two-column `adc_counts,temperature_c` table with 300 measured,
strictly increasing ADC counts and their temperatures. Values outside the
calibration range are not plotted. CSV exports retain raw ADC counts and
include `timestamp_unix`, `timestamp_local` (ISO-8601 with the laptop's timezone
offset, matching the graph), and `timestamp_utc` (ISO-8601 UTC).

## Reconnecting and saving data

The client reconnects after network interruptions. The ESP32 sends each
one-second reading immediately and does not buffer records. While the laptop
is asleep or disconnected, readings are lost and are not replayed after
reconnection.

Keep the client running during a session. Closing the client before saving CSV
will lose the readings held in its memory. The client does not write readings
to disk automatically.

## Network security

The ESPHome native API is unencrypted so the downloaded client does not need a
shared API key. Use the ESP32 only on a trusted network: another device on
that network could read its sensors. The graphing web server itself listens
only on this laptop's loopback interface.

## Build or publish a release

The GitHub Actions workflow builds a standalone Windows executable when a
`v*` tag is pushed. To build locally for development, install Python on the
build machine and run `client\build-windows.bat`. The workflow runs the same
unit tests before packaging.

The executable is unsigned, so Windows SmartScreen may show a warning when it
is first downloaded.
