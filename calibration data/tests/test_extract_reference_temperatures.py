import importlib.util
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image


SCRIPT_PATH = (
    Path(__file__).resolve().parents[1] / "extract_reference_temperatures.py"
)
SPEC = importlib.util.spec_from_file_location(
    "extract_reference_temperatures", SCRIPT_PATH
)
assert SPEC is not None and SPEC.loader is not None
extractor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(extractor)


class TimestampTests(unittest.TestCase):
    def test_frame_timestamps_count_forward_from_video_start(self) -> None:
        start_time = datetime(2026, 12, 21, 0, 33, 23, tzinfo=timezone.utc)

        self.assertEqual(
            extractor.frame_timestamp(start_time, 0, 1657, 1),
            start_time,
        )
        self.assertEqual(
            extractor.frame_timestamp(start_time, 1656, 1657, 1),
            start_time + timedelta(seconds=1656),
        )

    def test_fractional_capture_rate_is_supported(self) -> None:
        start_time = datetime(2026, 12, 21, tzinfo=timezone.utc)

        self.assertEqual(
            extractor.frame_timestamp(start_time, 2, 3, 2),
            start_time + timedelta(seconds=1),
        )

    def test_nonpositive_capture_rate_is_rejected(self) -> None:
        start_time = datetime(2026, 12, 21, tzinfo=timezone.utc)

        with self.assertRaisesRegex(ValueError, "greater than zero"):
            extractor.frame_timestamp(start_time, 0, 1, 0)

    def test_trial_video_start_time_is_read_from_metadata(self) -> None:
        metadata = (
            "trial_number,video_start_time,video_timelapse_frame_rate,"
            "video_threshold\n"
            "7,2026-12-21T00:33:23-08:00,2,100\n"
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(extractor, "TRIALS_DIR", Path(directory)),
        ):
            trial_dir = Path(directory) / "7"
            trial_dir.mkdir()
            (trial_dir / "video.mp4").touch()
            metadata_path = Path(directory) / "trial metadata.csv"
            metadata_path.write_text(metadata, encoding="utf-8")
            with patch.object(
                extractor, "_find_trial_metadata", return_value=metadata_path
            ):
                capture_rate, start_time, crop, threshold = (
                    extractor._metadata_for_trial(7)
                )

        self.assertEqual(capture_rate, 2)
        self.assertEqual(
            start_time,
            datetime(
                2026,
                12,
                21,
                0,
                33,
                23,
                tzinfo=timezone(timedelta(hours=-8)),
            ),
        )
        self.assertIsNone(crop)
        self.assertEqual(threshold, 100)

    def test_normalized_ocr_crop_is_parsed(self) -> None:
        self.assertEqual(
            extractor.parse_normalized_crop("0.25,0.5,0.5,0.25"),
            (0.25, 0.5, 0.5, 0.25),
        )

    def test_crop_outside_frame_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "fit within the frame"):
            extractor.parse_normalized_crop("0.8,0.5,0.5,0.25")

    def test_preprocessing_returns_cropped_and_ocr_input_images(self) -> None:
        image = Image.new("RGB", (100, 80), "white")

        cropped, grayscale, ocr_input = extractor.prepare_ocr_images(
            image, (0.1, 0.2, 0.5, 0.5), 100
        )

        self.assertEqual(cropped.size, (50, 40))
        self.assertEqual(grayscale.mode, "L")
        self.assertEqual(ocr_input.size, (100, 80))

    def test_pixel_threshold_is_limited_to_grayscale_range(self) -> None:
        self.assertEqual(extractor.parse_pixel_threshold("0"), 0)
        self.assertEqual(extractor.parse_pixel_threshold("255"), 255)
        with self.assertRaisesRegex(ValueError, "integer from 0 to 255"):
            extractor.parse_pixel_threshold("256")
        with self.assertRaisesRegex(ValueError, "integer from 0 to 255"):
            extractor.parse_pixel_threshold("80.5")

    def test_preprocessing_uses_the_configured_pixel_threshold(self) -> None:
        image = Image.new("L", (256, 2))
        image.putdata(list(range(256)) * 2)

        lower_threshold = extractor.prepare_ocr_images(image, None, 100)[2]
        higher_threshold = extractor.prepare_ocr_images(image, None, 200)[2]

        self.assertNotEqual(lower_threshold.tobytes(), higher_threshold.tobytes())


class OCRParsingTests(unittest.TestCase):
    @patch.object(extractor.pytesseract, "image_to_data")
    def test_ocr_uses_seven_segment_model(
        self, image_to_data: Mock
    ) -> None:
        image_to_data.return_value = {"text": ["98"], "conf": ["90"]}

        extractor._ocr_frame(Image.new("L", (20, 10)), None, 100)

        self.assertEqual(
            image_to_data.call_args.kwargs["lang"],
            "7seg",
        )

    def test_tesseract_uses_bundled_seven_segment_model(self) -> None:
        with patch.dict(os.environ, {"TESSDATA_PREFIX": "previous-model-dir"}):
            extractor._configure_tesseract()

            self.assertEqual(
                os.environ["TESSDATA_PREFIX"],
                str(extractor.TESSDATA_DIR),
            )

    def test_extracts_signed_decimal_temperature(self) -> None:
        self.assertEqual(extractor.temperature_from_ocr("-12.5"), -12.5)

    def test_comma_decimal_is_accepted(self) -> None:
        self.assertEqual(extractor.temperature_from_ocr("98,6"), 98.6)

    def test_ambiguous_or_empty_ocr_is_unavailable(self) -> None:
        self.assertIsNone(extractor.temperature_from_ocr(""))
        self.assertIsNone(extractor.temperature_from_ocr("12 13"))

    def test_only_confident_multi_digit_results_are_readings(self) -> None:
        self.assertEqual(
            extractor.classify_ocr_temperature("98", 70),
            (98.0, "read"),
        )
        self.assertEqual(
            extractor.classify_ocr_temperature("98", 69.99),
            (None, "low_confidence"),
        )

    def test_partial_digit_match_is_kept_as_candidate_only(self) -> None:
        self.assertEqual(
            extractor.classify_ocr_temperature("4", 90),
            (None, "incomplete"),
        )


if __name__ == "__main__":
    unittest.main()
