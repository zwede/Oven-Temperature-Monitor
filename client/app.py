from __future__ import annotations

import asyncio
import csv
import json
import logging
import os
import re
import subprocess
import sys
import threading
import webbrowser
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from aioesphomeapi import APIClient, ReconnectLogic
from aioesphomeapi.model import TextSensorInfo, TextSensorState


APP_NAME = "Oven Temperature Monitor"
DEFAULT_HOST = "oven-temperature-monitor.local"
API_PORT = 6053
FIRST_HTTP_PORT = 8765
MAX_SESSION_RECORDS = 6 * 60 * 60
MAX_SEQUENCE = 0xFFFFFFFF
POLL_INTERVAL_SECONDS = 1
LOG = logging.getLogger(APP_NAME)


@dataclass(frozen=True)
class TemperatureRecord:
    session: str
    sequence: int
    timestamp: int
    uptime_ms: int
    unit: str
    values: tuple[int, int, int, int]
    attempt: int

    @classmethod
    def from_json(cls, payload: str) -> TemperatureRecord:
        raw = json.loads(payload)
        if not isinstance(raw, dict):
            raise ValueError("record must be a JSON object")

        session = raw.get("session")
        if not isinstance(session, str) or not session:
            raise ValueError("session must be a non-empty string")

        unit = raw.get("unit")
        if unit != "ADC counts":
            raise ValueError("unit must be 'ADC counts'")

        sequence = _positive_int(raw.get("sequence"), "sequence", MAX_SEQUENCE)
        timestamp = _nonnegative_int(raw.get("timestamp"), "timestamp", 0xFFFFFFFF)
        uptime_ms = _nonnegative_int(raw.get("uptime_ms"), "uptime_ms", 0xFFFFFFFF)
        attempt = _positive_int(raw.get("attempt"), "attempt", 0xFFFFFFFF)

        values = raw.get("values")
        if not isinstance(values, list) or len(values) != 4:
            raise ValueError("values must contain exactly four numbers")
        parsed_values: list[int] = []
        for value in values:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("each value must be an integer ADC count")
            if value < -32768 or value > 32767:
                raise ValueError("each ADC count must fit in a signed 16-bit value")
            parsed_values.append(value)

        numeric_values = (
            parsed_values[0],
            parsed_values[1],
            parsed_values[2],
            parsed_values[3],
        )
        return cls(
            session=session,
            sequence=sequence,
            timestamp=timestamp,
            uptime_ms=uptime_ms,
            unit=unit,
            values=numeric_values,
            attempt=attempt,
        )


def _positive_int(value: Any, name: str, maximum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 1
        or value > maximum
    ):
        raise ValueError(f"{name} must be an integer from 1 to {maximum}")
    return value


def _nonnegative_int(value: Any, name: str, maximum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value > maximum
    ):
        raise ValueError(f"{name} must be an integer from 0 to {maximum}")
    return value


def validate_host(host: str) -> str:
    normalized = host.strip()
    if (
        not normalized
        or len(normalized) > 253
        or re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", normalized)
        is None
    ):
        raise ValueError("Enter a hostname or IP address without a port")
    return normalized


class RecordStore:
    def __init__(self, host: str) -> None:
        self._lock = threading.RLock()
        self._host = host
        self._status = "Connecting"
        self._detail = ""
        self._session: str | None = None
        self._records: list[TemperatureRecord] = []
        self._last_sequence = 0

    def set_host(self, host: str) -> None:
        with self._lock:
            self._host = host

    def set_status(self, status: str, detail: str = "") -> None:
        with self._lock:
            self._status = status
            self._detail = detail

    def accept(self, record: TemperatureRecord) -> bool:
        """Store a new record; sequence gaps are expected when the client is offline."""
        with self._lock:
            if record.session != self._session:
                self._session = record.session
                self._records.clear()
                self._last_sequence = 0

            if record.sequence <= self._last_sequence:
                return False

            if len(self._records) >= MAX_SESSION_RECORDS:
                self._status = "Client record limit reached"
                self._detail = (
                    "Save the current data as CSV, then restart the client "
                    "before recording another session."
                )
                return False

            self._records.append(record)
            self._last_sequence = record.sequence
            self._status = "Connected"
            self._detail = ""
            return True

    def snapshot(self, after_sequence: int = 0) -> dict[str, Any]:
        with self._lock:
            records = [
                asdict(record)
                for record in self._records
                if record.sequence > after_sequence
            ]
            return {
                "status": self._status,
                "detail": self._detail,
                "host": self._host,
                "session": self._session,
                "count": len(self._records),
                "latest_sequence": self._last_sequence,
                "records": records,
            }

    def csv_text(self) -> str:
        with self._lock:
            from io import StringIO

            output = StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(
                [
                    "session",
                    "sequence",
                    "timestamp_unix",
                    "timestamp_local",
                    "timestamp_utc",
                    "elapsed_seconds",
                    "uptime_ms",
                    "unit",
                    "probe_1_adc_counts",
                    "probe_2_adc_counts",
                    "probe_3_adc_counts",
                    "probe_4_adc_counts",
                ]
            )
            for record in self._records:
                timestamp = (
                    datetime.fromtimestamp(record.timestamp, timezone.utc)
                    if record.timestamp
                    else None
                )
                timestamp_local = timestamp.astimezone().isoformat() if timestamp else ""
                timestamp_utc = timestamp.isoformat() if timestamp else ""
                writer.writerow(
                    [
                        record.session,
                        record.sequence,
                        record.timestamp,
                        timestamp_local,
                        timestamp_utc,
                        record.uptime_ms / 1000.0,
                        record.uptime_ms,
                        record.unit,
                        *record.values,
                    ]
                )
            return output.getvalue()


def _settings_path() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "OvenTemperatureMonitor" / "settings.json"
    return Path.home() / ".oven-temperature-monitor" / "settings.json"


def _load_host() -> str:
    try:
        settings = json.loads(_settings_path().read_text(encoding="utf-8"))
        if isinstance(settings, dict) and isinstance(settings.get("host"), str):
            return validate_host(settings["host"])
    except (OSError, ValueError, json.JSONDecodeError):
        LOG.warning("Could not load client settings; using the default ESP32 host")
    return DEFAULT_HOST


def _save_host(host: str) -> None:
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"host": host}, indent=2), encoding="utf-8")


class ESPHomeConnection:
    def __init__(self, store: RecordStore, host: str) -> None:
        self._store = store
        self._host = host
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._client: APIClient | None = None
        self._reconnect: ReconnectLogic | None = None
        self._record_key: int | None = None
        self._thread = threading.Thread(
            target=self._thread_main, name="esphome-connection", daemon=True
        )
        self._thread.start()

    def change_host(self, host: str) -> None:
        self._host = host
        loop = self._loop
        if loop and self._stop_event:
            asyncio.run_coroutine_threadsafe(self._reconnect_to_host(host), loop)

    def stop(self) -> None:
        loop = self._loop
        if loop and self._stop_event:
            loop.call_soon_threadsafe(self._stop_event.set)
        self._thread.join(timeout=5)

    def _thread_main(self) -> None:
        asyncio.run(self._run())

    async def _run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        await self._start_client(self._host)
        await self._stop_event.wait()
        if self._reconnect:
            await self._reconnect.stop()
        if self._client:
            await self._client.disconnect()

    async def _reconnect_to_host(self, host: str) -> None:
        if self._reconnect:
            await self._reconnect.stop()
        if self._client:
            await self._client.disconnect()
        self._record_key = None
        await self._start_client(host)

    async def _start_client(self, host: str) -> None:
        self._store.set_status("Connecting", f"Connecting to {host}")
        client = APIClient(
            host,
            API_PORT,
            client_info=APP_NAME,
            expected_name="oven-temperature-monitor",
        )
        reconnect = ReconnectLogic(
            client=client,
            on_connect=self._on_connect,
            on_disconnect=self._on_disconnect,
            on_connect_error=self._on_connect_error,
        )
        self._client = client
        self._reconnect = reconnect
        await reconnect.start()

    async def _on_connect(self) -> None:
        client = self._client
        if client is None:
            self._store.set_status(
                "Connection error", "The ESPHome client was not initialized."
            )
            return

        try:
            entities, _ = await client.list_entities_services()
        except Exception as error:
            LOG.exception("Could not read ESPHome entities")
            self._store.set_status("Connection error", str(error))
            return

        record_entity = next(
            (
                entity
                for entity in entities
                if isinstance(entity, TextSensorInfo)
                and entity.name == "Temperature Record Stream"
            ),
            None,
        )
        if record_entity is None:
            self._store.set_status(
                "Configuration error",
                "The ESP32 is missing the record-stream entity.",
            )
            return

        self._record_key = record_entity.key
        client.subscribe_states(self._on_state)
        self._store.set_status("Connected", "Waiting for temperature records")

    async def _on_disconnect(self, expected_disconnect: bool) -> None:
        message = "Connection closed" if expected_disconnect else "Connection lost"
        self._store.set_status("Disconnected", message)

    async def _on_connect_error(self, error: Exception) -> None:
        self._store.set_status("Reconnecting", str(error))

    def _on_state(self, state: Any) -> None:
        if not isinstance(state, TextSensorState) or state.key != self._record_key:
            return

        try:
            record = TemperatureRecord.from_json(state.state)
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            LOG.warning("Ignoring invalid ESPHome record: %s", error)
            self._store.set_status("Invalid record received", str(error))
            return

        self._process_record(record)

    def _process_record(self, record: TemperatureRecord) -> None:
        self._store.accept(record)


class ClientApplication:
    def __init__(self) -> None:
        host = _load_host()
        self.store = RecordStore(host)
        self.connection = ESPHomeConnection(self.store, host)

    def update_host(self, requested_host: str) -> str:
        host = validate_host(requested_host)
        _save_host(host)
        self.store.set_host(host)
        self.connection.change_host(host)
        return host

    def stop(self) -> None:
        self.connection.stop()


class LocalHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], app: ClientApplication) -> None:
        self.app = app
        super().__init__(server_address, RequestHandler)


class RequestHandler(BaseHTTPRequestHandler):
    @property
    def app_server(self) -> LocalHTTPServer:
        return cast(LocalHTTPServer, self.server)

    def log_message(self, format: str, *args: Any) -> None:
        LOG.info("HTTP %s - %s", self.address_string(), format % args)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/api/state":
            query = parse_qs(parsed.query)
            try:
                after = max(0, int(query.get("after", ["0"])[0]))
            except ValueError:
                self._send_json({"error": "after must be a non-negative integer"}, 400)
                return
            self._send_json(self.app_server.app.store.snapshot(after))
            return

        if parsed.path == "/api/export.csv":
            payload = self.app_server.app.store.csv_text().encode("utf-8-sig")
            filename = f"oven-temperature-{datetime.now():%Y%m%d-%H%M%S}.csv"
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header(
                "Content-Disposition", f'attachment; filename="{filename}"'
            )
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/":
            self._send_static("index.html", "text/html; charset=utf-8")
            return
        if parsed.path in {
            "/app.js",
            "/style.css",
            "/chart.umd.min.js",
            "/butterfly-logo.svg",
            "/calibration.csv",
        }:
            content_type = {
                "/app.js": "text/javascript; charset=utf-8",
                "/style.css": "text/css; charset=utf-8",
                "/chart.umd.min.js": "text/javascript; charset=utf-8",
                "/butterfly-logo.svg": "image/svg+xml",
                "/calibration.csv": "text/csv; charset=utf-8",
            }[parsed.path]
            self._send_static(parsed.path.lstrip("/"), content_type)
            return

        self.send_error(404)

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        origin = self.headers.get("Origin")
        try:
            origin_url = urlsplit(origin or "")
            valid_origin = (
                origin_url.scheme == "http"
                and origin_url.hostname in {"127.0.0.1", "localhost"}
                and origin_url.port == self.app_server.server_port
            )
        except ValueError:
            valid_origin = False
        if not valid_origin:
            self.send_error(403, "Requests must come from this client page")
            return

        if parsed.path == "/api/settings":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length > 4096:
                    raise ValueError("request is too large")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict) or not isinstance(body.get("host"), str):
                    raise ValueError("host must be provided as a string")
                host = self.app_server.app.update_host(body["host"])
            except (OSError, ValueError, json.JSONDecodeError) as error:
                self._send_json({"error": str(error)}, 400)
                return
            self._send_json({"host": host})
            return

        if parsed.path == "/api/shutdown":
            self._send_json({"status": "stopping"})
            threading.Thread(target=self.app_server.shutdown, daemon=True).start()
            return

        self.send_error(404)

    def _send_static(self, filename: str, content_type: str) -> None:
        try:
            payload = _resource_path("static", filename).read_bytes()
        except OSError:
            LOG.exception("Could not read client asset %s", filename)
            self.send_error(500, "Client asset unavailable")
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _send_json(self, value: Any, status: int = 200) -> None:
        payload = json.dumps(value, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)


def _resource_path(*parts: str) -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return root.joinpath(*parts)


def _create_desktop_shortcut() -> None:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    executable = Path(sys.executable).resolve()
    script = "\n".join(
        [
            "$desktop = [Environment]::GetFolderPath('DesktopDirectory')",
            "$shortcutPath = Join-Path $desktop 'Oven Temperature Monitor.lnk'",
            "$shell = New-Object -ComObject WScript.Shell",
            "$shortcut = $shell.CreateShortcut($shortcutPath)",
            f"$shortcut.TargetPath = '{str(executable).replace(chr(39), chr(39) * 2)}'",
            f"$shortcut.WorkingDirectory = '{str(executable.parent).replace(chr(39), chr(39) * 2)}'",
            "$shortcut.IconLocation = $shortcut.TargetPath + ',0'",
            "$shortcut.Save()",
        ]
    )
    encoded = __import__("base64").b64encode(script.encode("utf-16le")).decode("ascii")
    try:
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                encoded,
            ],
            check=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        LOG.warning("Could not create a desktop shortcut: %s", error)


def _existing_app_url(port: int) -> str | None:
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/state", timeout=0.5) as response:
            payload = json.loads(response.read())
        if isinstance(payload, dict) and "latest_sequence" in payload:
            return f"http://127.0.0.1:{port}/"
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return None


def _bind_server(app: ClientApplication) -> tuple[LocalHTTPServer | None, bool]:
    for port in range(FIRST_HTTP_PORT, FIRST_HTTP_PORT + 20):
        try:
            return LocalHTTPServer(("127.0.0.1", port), app), True
        except OSError:
            existing_url = _existing_app_url(port)
            if existing_url:
                webbrowser.open(existing_url)
                return None, False
    raise OSError("No available local web-server port was found")


def main() -> None:
    log_path = (
        Path(os.environ.get("LOCALAPPDATA", Path.home()))
        / "OvenTemperatureMonitor"
        / "client.log"
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        filename=log_path,
    )
    app = ClientApplication()
    _create_desktop_shortcut()
    server: LocalHTTPServer | None = None
    should_serve = False
    try:
        server, should_serve = _bind_server(app)
        if not should_serve:
            return
        if server is None:
            raise RuntimeError("The local web server was not created")
        url = f"http://127.0.0.1:{server.server_port}/"
        threading.Timer(0.7, webbrowser.open, args=(url,)).start()
        server.serve_forever(poll_interval=0.5)
    except Exception:
        LOG.exception("The graphing client could not start")
        raise
    finally:
        if server is not None and should_serve:
            server.server_close()
        app.stop()


if __name__ == "__main__":
    main()
