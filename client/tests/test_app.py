import csv
import json
import unittest
from datetime import datetime
from io import StringIO

from aioesphomeapi.model import TextSensorState

from client.app import (
    ESPHomeConnection,
    MAX_SEQUENCE,
    MAX_SESSION_RECORDS,
    RecordStore,
    TemperatureRecord,
    validate_host,
)


def payload(
    sequence: int = 1,
    session: str = "a1b2c3d4",
    values: list[int | float] | None = None,
    timestamp: int | None = None,
) -> str:
    return json.dumps(
        {
            "session": session,
            "sequence": sequence,
            "timestamp": (
                (1_700_000_000 + sequence) % 0x100000000
                if timestamp is None
                else timestamp
            ),
            "uptime_ms": sequence * 1000 % 0x100000000,
            "unit": "ADC counts",
            "values": values if values is not None else [8100, 8200, 8300, 8400],
            "attempt": 1,
        }
    )


class TemperatureRecordTests(unittest.TestCase):
    def test_parses_four_adc_counts(self) -> None:
        record = TemperatureRecord.from_json(payload())

        self.assertEqual(record.sequence, 1)
        self.assertEqual(record.values, (8100, 8200, 8300, 8400))

    def test_parses_sequences_above_previous_buffer_limit(self) -> None:
        record = TemperatureRecord.from_json(payload(sequence=7201))

        self.assertEqual(record.sequence, 7201)

    def test_parses_uint32_maximum_sequence(self) -> None:
        record = TemperatureRecord.from_json(
            payload(sequence=MAX_SEQUENCE, timestamp=0)
        )

        self.assertEqual(record.sequence, MAX_SEQUENCE)

    def test_rejects_invalid_adc_counts(self) -> None:
        with self.assertRaisesRegex(ValueError, "exactly four"):
            TemperatureRecord.from_json(payload(values=[1.0, 2.0, 3.0]))
        with self.assertRaisesRegex(ValueError, "integer ADC count"):
            TemperatureRecord.from_json(payload(values=[1000, 2000, 3000, 4.0]))
        with self.assertRaisesRegex(ValueError, "signed 16-bit"):
            TemperatureRecord.from_json(payload(values=[1000, 2000, 3000, 32768]))
        with self.assertRaisesRegex(ValueError, "ADC counts"):
            TemperatureRecord.from_json(
                json.dumps(
                    {
                        "session": "a1b2c3d4",
                        "sequence": 1,
                        "timestamp": 0,
                        "uptime_ms": 1000,
                        "unit": "V",
                        "values": [1, 2, 3, 4],
                        "attempt": 1,
                    }
                )
            )


class RecordStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = RecordStore("oven-temperature-monitor.local")

    def test_accepts_once_and_ignores_duplicate(self) -> None:
        record = TemperatureRecord.from_json(payload())

        self.assertTrue(self.store.accept(record))
        self.assertFalse(self.store.accept(record))
        self.assertEqual(self.store.snapshot()["count"], 1)

    def test_accepts_sequence_gaps_when_client_was_offline(self) -> None:
        self.store.accept(TemperatureRecord.from_json(payload(sequence=1)))
        stored = self.store.accept(
            TemperatureRecord.from_json(payload(sequence=3))
        )

        self.assertTrue(stored)
        snapshot = self.store.snapshot()
        self.assertEqual(snapshot["latest_sequence"], 3)
        self.assertEqual(snapshot["count"], 2)

    def test_new_session_starts_a_fresh_in_memory_history(self) -> None:
        self.store.accept(TemperatureRecord.from_json(payload(sequence=1)))
        self.store.accept(
            TemperatureRecord.from_json(payload(sequence=1, session="deadbeef"))
        )

        snapshot = self.store.snapshot()
        self.assertEqual(snapshot["session"], "deadbeef")
        self.assertEqual(snapshot["count"], 1)

    def test_retains_six_hours_then_rejects_the_next_record(self) -> None:
        for sequence in range(1, MAX_SESSION_RECORDS + 1):
            record = TemperatureRecord(
                session="a1b2c3d4",
                sequence=sequence,
                timestamp=1_700_000_000 + sequence,
                uptime_ms=sequence * 1000,
                unit="ADC counts",
                values=(8100, 8200, 8300, 8400),
                attempt=1,
            )
            self.assertTrue(self.store.accept(record))

        next_record = TemperatureRecord(
            session="a1b2c3d4",
            sequence=MAX_SESSION_RECORDS + 1,
            timestamp=1_700_000_000 + MAX_SESSION_RECORDS + 1,
            uptime_ms=(MAX_SESSION_RECORDS + 1) * 1000,
            unit="ADC counts",
            values=(8100, 8200, 8300, 8400),
            attempt=1,
        )
        self.assertFalse(self.store.accept(next_record))
        snapshot = self.store.snapshot()
        self.assertEqual(snapshot["count"], MAX_SESSION_RECORDS)
        self.assertEqual(snapshot["latest_sequence"], MAX_SESSION_RECORDS)

    def test_csv_has_local_and_utc_time_and_four_channel_values(self) -> None:
        self.store.accept(TemperatureRecord.from_json(payload()))

        rows = list(csv.reader(StringIO(self.store.csv_text())))
        self.assertEqual(
            rows[0],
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
            ],
        )
        self.assertEqual(rows[1][2], "1700000001")
        self.assertEqual(
            rows[1][3],
            datetime.fromtimestamp(1_700_000_001).astimezone().isoformat(),
        )
        self.assertEqual(rows[1][4], "2023-11-14T22:13:21+00:00")
        self.assertEqual(rows[1][5], "1.0")
        self.assertEqual(rows[1][7:], ["ADC counts", "8100", "8200", "8300", "8400"])

    def test_csv_marks_unavailable_anchored_timestamp(self) -> None:
        self.store.accept(
            TemperatureRecord.from_json(payload(timestamp=0))
        )

        rows = list(csv.reader(StringIO(self.store.csv_text())))
        self.assertEqual(rows[1][2:5], ["0", "", ""])


class ESPHomeStreamTests(unittest.TestCase):
    def make_connection(self) -> ESPHomeConnection:
        connection = ESPHomeConnection.__new__(ESPHomeConnection)
        connection._store = RecordStore("oven-temperature-monitor.local")
        connection._record_key = 20
        return connection

    def test_accepts_live_records_after_missing_sequences(self) -> None:
        connection = self.make_connection()

        connection._on_state(TextSensorState(key=20, state=payload(sequence=4)))
        connection._on_state(TextSensorState(key=20, state=payload(sequence=9)))

        snapshot = connection._store.snapshot()
        self.assertEqual(snapshot["latest_sequence"], 9)
        self.assertEqual(snapshot["count"], 2)


class HostValidationTests(unittest.TestCase):
    def test_accepts_hostnames_and_ipv4(self) -> None:
        self.assertEqual(validate_host("  oven-temperature-monitor.local "), "oven-temperature-monitor.local")
        self.assertEqual(validate_host("192.168.1.25"), "192.168.1.25")

    def test_rejects_ports_and_url_syntax(self) -> None:
        for value in ("", "http://oven.local", "oven.local:6053", "bad host"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_host(value)


if __name__ == "__main__":
    unittest.main()
