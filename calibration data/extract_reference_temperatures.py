from __future__ import annotations

import argparse
import csv
import math
import os
import re
import shutil
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from scipy.ndimage import gaussian_filter
import numpy as np
import av
import pytesseract
from PIL import Image, ImageOps


Crop = tuple[float, float, float, float]
CALIBRATION_DIR = Path(__file__).resolve().parent
TRIALS_DIR = CALIBRATION_DIR / "trials"
TRIAL_METADATA_NAMES = ("trialmetadata.csv", "trial metadata.csv")
OUTPUT_NAME = "reference_temperatures.csv"
TESSDATA_DIR = CALIBRATION_DIR / "tessdata"
TESSDATA_MODEL = TESSDATA_DIR / "7seg.traineddata"
ADC_HEADERS = {
    "timestamp_local",
    "probe_1_adc_counts",
    "probe_2_adc_counts",
    "probe_3_adc_counts",
    "probe_4_adc_counts",
}
TEMPERATURE_PATTERN = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
OCR_LANGUAGE = "7seg"
OCR_CONFIG = "--oem 3 --psm 7 -c tessedit_char_whitelist=0123456789.,+-"
MIN_OCR_CONFIDENCE = 60.0
MIN_TEMPERATURE_DIGITS = 2
MAX_TEMPERATURE_DIGITS = 3
OUTPUT_HEADERS = [
    "frame_index",
    "video_pts_seconds",
    "timestamp_unix",
    "timestamp_local",
    "timestamp_utc",
    "temperature_reading",
    "temperature_candidate",
    "ocr_status",
    "ocr_text",
    "ocr_confidence",
]


def parse_video_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def frame_timestamp(
    video_start: datetime, frame_index: int, frame_count: int, capture_rate: float
) -> datetime:
    if frame_count < 1:
        raise ValueError("The video contains no frames")
    if not 0 <= frame_index < frame_count:
        raise ValueError("frame_index must refer to a frame in the video")
    if not math.isfinite(capture_rate) or capture_rate <= 0:
        raise ValueError("video_timelapse_frame_rate must be greater than zero")
    return video_start + timedelta(seconds=frame_index / capture_rate)


def temperature_from_ocr(text: str) -> float | None:
    matches = TEMPERATURE_PATTERN.findall(text)
    if len(matches) != 1:
        return None
    temperature = float(matches[0].replace(",", "."))
    return temperature if math.isfinite(temperature) else None


def classify_ocr_temperature(
    text: str, confidence: float | None
) -> tuple[float | None, str]:
    candidate = temperature_from_ocr(text)
    if candidate is None:
        return None, "unreadable"
    if sum(character.isdigit() for character in text) < MIN_TEMPERATURE_DIGITS:
        return None, "incomplete"
    if sum(character.isdigit() for character in text) > MAX_TEMPERATURE_DIGITS:
        return None, "incomplete"
    if confidence is None or confidence < MIN_OCR_CONFIDENCE:
        return None, "low_confidence"
    return candidate, "read"


def parse_normalized_crop(value: str) -> Crop | None:
    if not value:
        return None
    try:
        left, top, width, height = (float(part.strip()) for part in value.split(","))
    except ValueError as error:
        raise ValueError(
            "video_ocr_crop must be four comma-separated numbers"
        ) from error
    if (
        not all(math.isfinite(part) for part in (left, top, width, height))
        or left < 0
        or top < 0
        or width <= 0
        or height <= 0
        or left + width > 1
        or top + height > 1
    ):
        raise ValueError(
            "video_ocr_crop must fit within the frame using normalized "
            "left,top,width,height values from 0 to 1"
        )
    return left, top, width, height


def parse_pixel_threshold(value: str) -> int:
    try:
        threshold = int(value)
    except ValueError as error:
        raise ValueError(
            "video_threshold must be an integer from 0 to 255"
        ) from error
    if not 0 <= threshold <= 255:
        raise ValueError("video_threshold must be an integer from 0 to 255")
    return threshold


def normalized_crop_bounds(
    image_size: tuple[int, int], crop: Crop | None
) -> tuple[int, int, int, int] | None:
    if crop is None:
        return None
    left, top, width, height = crop
    image_width, image_height = image_size
    return (
        round(left * image_width),
        round(top * image_height),
        round((left + width) * image_width),
        round((top + height) * image_height),
    )


def prepare_ocr_images(
    image: Image.Image, crop: Crop | None, threshold: int
) -> tuple[Image.Image, Image.Image, Image.Image]:
    if not isinstance(threshold, int) or not 0 <= threshold <= 255:
        raise ValueError("threshold must be an integer from 0 to 255")
    bounds = normalized_crop_bounds(image.size, crop)
    cropped = image.crop(bounds) if bounds is not None else image.copy()
    grayscale = ImageOps.autocontrast(cropped.convert("L"))
    # apply a blur to reduce noise before thresholding
    # blurred = gaussian_filter(np.array(grayscale), sigma=2.5)
    # blurred = Image.fromarray(blurred.astype(np.uint8))
    thresholded = grayscale.point(
        lambda pixel: 255 if pixel > threshold else 0
    )
    # pad the thresholded image to improve OCR accuracy
    padded = Image.new("L", (thresholded.width + 20, thresholded.height + 20), 255)
    padded.paste(thresholded, (10, 10))
    enlarged = padded.resize(
        (padded.width * 2, padded.height * 2),
        Image.Resampling.LANCZOS,
    )
    return cropped, grayscale, enlarged


def _read_dict_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, skipinitialspace=True)
        if reader.fieldnames is None:
            raise ValueError(f"{path.name} is missing a CSV header")
        headers = [header.strip() for header in reader.fieldnames]
        rows = [
            {
                (key or "").strip(): (value or "").strip()
                for key, value in row.items()
                if key is not None
            }
            for row in reader
        ]
    return headers, rows


def _find_trial_metadata() -> Path:
    candidates = [
        CALIBRATION_DIR / name
        for name in TRIAL_METADATA_NAMES
        if (CALIBRATION_DIR / name).is_file()
    ]
    if len(candidates) != 1:
        expected = " or ".join(TRIAL_METADATA_NAMES)
        raise FileNotFoundError(
            f"Expected exactly one trial metadata file ({expected}) "
            f"in {CALIBRATION_DIR}"
        )
    return candidates[0]


def _metadata_for_trial(
    trial_number: int,
) -> tuple[float, datetime, Crop | None, int]:
    metadata_path = _find_trial_metadata()
    headers, rows = _read_dict_rows(metadata_path)
    required = {
        "trial_number",
        "video_start_time",
        "video_timelapse_frame_rate",
        "video_threshold",
    }
    if not required.issubset(headers):
        raise ValueError(
            f"{metadata_path.name} must contain columns: "
            f"{', '.join(sorted(required))}"
        )

    matches = [
        row
        for row in rows
        if row.get("trial_number") == str(trial_number)
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly one metadata row for trial {trial_number}; "
            f"found {len(matches)}"
        )
    try:
        capture_rate = float(matches[0]["video_timelapse_frame_rate"])
    except ValueError as error:
        raise ValueError(
            f"Trial {trial_number} has an invalid "
            "video_timelapse_frame_rate"
        ) from error
    try:
        video_start = parse_video_datetime(matches[0]["video_start_time"])
    except ValueError as error:
        raise ValueError(
            f"Trial {trial_number} has an invalid video_start_time"
        ) from error
    if not math.isfinite(capture_rate) or capture_rate <= 0:
        raise ValueError(
            f"Trial {trial_number} video_timelapse_frame_rate "
            "must be greater than zero"
        )
    crop = parse_normalized_crop(matches[0].get("video_ocr_crop", ""))
    threshold = parse_pixel_threshold(matches[0]["video_threshold"])

    trial_dir = TRIALS_DIR / str(trial_number)
    videos = [
        path for path in trial_dir.iterdir()
        if path.is_file() and path.suffix.lower() == ".mp4"
    ]
    if len(videos) != 1:
        raise ValueError(
            f"Expected exactly one MP4 in {trial_dir}; found {len(videos)}"
        )
    return capture_rate, video_start, crop, threshold


def _find_adc_csv(trial_dir: Path) -> tuple[Path, list[dict[str, str]]]:
    matches: list[tuple[Path, list[dict[str, str]]]] = []
    for path in trial_dir.glob("*.csv"):
        if path.name == OUTPUT_NAME:
            continue
        headers, rows = _read_dict_rows(path)
        if ADC_HEADERS.issubset(headers):
            matches.append((path, rows))
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly one ADC data CSV in {trial_dir}; "
            f"found {len(matches)}"
        )
    return matches[0]


def _local_timezone(adc_rows: list[dict[str, str]]) -> tzinfo:
    for row in adc_rows:
        value = row.get("timestamp_local", "")
        if value:
            local_timezone = parse_video_datetime(value).tzinfo
            if local_timezone is not None:
                return local_timezone
    raise ValueError("The ADC CSV has no local timestamps")


def _ocr_frame(
    image: Image.Image, crop: Crop | None, threshold: int
) -> tuple[str, float | None, float | None]:
    _, _, enlarged = prepare_ocr_images(image, crop, threshold)
    result = pytesseract.image_to_data(
        enlarged,
        lang=OCR_LANGUAGE,
        config=OCR_CONFIG,
        output_type=pytesseract.Output.DICT,
    )
    recognized: list[str] = []
    confidences: list[float] = []
    for text, confidence in zip(result["text"], result["conf"]):
        token = text.strip()
        if not token:
            continue
        recognized.append(token)
        try:
            confidence_value = float(confidence)
        except ValueError:
            continue
        if confidence_value >= 0:
            confidences.append(confidence_value)

    raw_text = " ".join(recognized)
    temperature = temperature_from_ocr(raw_text)
    average_confidence = (
        sum(confidences) / len(confidences) if confidences else None
    )
    return raw_text, temperature, average_confidence


def _format_datetime(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


def _frame_record(
    frame_index: int,
    image: Image.Image,
    timestamp: datetime,
    pts_seconds: float | None,
    crop: Crop | None,
    threshold: int,
) -> dict[str, str | int]:
    ocr_text, candidate, confidence = _ocr_frame(image, crop, threshold)
    reading, status = classify_ocr_temperature(ocr_text, confidence)
    return {
        "frame_index": frame_index,
        "video_pts_seconds": (
            f"{pts_seconds:.6f}" if pts_seconds is not None else ""
        ),
        "timestamp_unix": f"{timestamp.timestamp():.6f}",
        "timestamp_local": _format_datetime(timestamp),
        "timestamp_utc": _format_datetime(
            timestamp.astimezone(timezone.utc)
        ),
        "temperature_reading": (
            f"{reading:.3f}" if reading is not None else ""
        ),
        "temperature_candidate": (
            f"{candidate:.3f}" if candidate is not None else ""
        ),
        "ocr_status": status,
        "ocr_text": ocr_text,
        "ocr_confidence": f"{confidence:.2f}" if confidence is not None else "",
    }


def process_trial(trial_number: int, worker_count: int) -> Path:
    trial_dir = TRIALS_DIR / str(trial_number)
    if not trial_dir.is_dir():
        raise FileNotFoundError(f"Trial directory not found: {trial_dir}")

    capture_rate, video_start, ocr_crop, ocr_threshold = _metadata_for_trial(
        trial_number
    )
    adc_path, adc_rows = _find_adc_csv(trial_dir)
    local_timezone = _local_timezone(adc_rows)
    local_video_start = video_start.astimezone(local_timezone)
    video_path = next(
        path
        for path in trial_dir.iterdir()
        if path.is_file() and path.suffix.lower() == ".mp4"
    )

    try:
        with av.open(str(video_path)) as container:
            video_stream = next(
                stream for stream in container.streams if stream.type == "video"
            )
            frame_count = sum(1 for _ in container.decode(video_stream))
    except StopIteration as error:
        raise ValueError(f"{video_path.name} contains no video stream") from error
    except av.error.FFmpegError as error:
        raise RuntimeError(f"Could not decode {video_path.name}") from error
    if frame_count == 0:
        raise ValueError(f"{video_path.name} contains no video frames")

    try:
        pytesseract.get_tesseract_version()
    except pytesseract.TesseractNotFoundError as error:
        raise RuntimeError(
            "Tesseract OCR is not installed or is not on PATH. "
            "Install Tesseract OCR, then rerun this script."
        ) from error

    output_path = trial_dir / OUTPUT_NAME
    status_counts = {
        "read": 0,
        "low_confidence": 0,
        "incomplete": 0,
        "unreadable": 0,
    }
    processed_count = 0
    with (
        av.open(str(video_path)) as container,
        output_path.open("w", encoding="utf-8", newline="") as destination,
        ThreadPoolExecutor(max_workers=worker_count) as executor,
    ):
        video_stream = next(
            stream for stream in container.streams if stream.type == "video"
        )
        writer = csv.DictWriter(destination, fieldnames=OUTPUT_HEADERS)
        writer.writeheader()
        pending: deque[Future[dict[str, str | int]]] = deque()

        def write_completed_row(future: Future[dict[str, str | int]]) -> None:
            nonlocal processed_count
            row = future.result()
            writer.writerow(row)
            processed_count += 1
            status_counts[str(row["ocr_status"])] += 1
            if processed_count % 100 == 0:
                print(
                    f"Trial {trial_number}: OCR processed {processed_count} "
                    f"of {frame_count} frames",
                    flush=True,
                )

        for frame_index, frame in enumerate(container.decode(video_stream)):
            timestamp = frame_timestamp(
                local_video_start, frame_index, frame_count, capture_rate
            )
            pts_seconds = (
                float(frame.pts * frame.time_base)
                if frame.pts is not None and frame.time_base is not None
                else None
            )
            pending.append(
                executor.submit(
                    _frame_record,
                    frame_index,
                    frame.to_image(),
                    timestamp,
                    pts_seconds,
                    ocr_crop,
                    ocr_threshold,
                )
            )
            if len(pending) >= worker_count * 2:
                write_completed_row(pending.popleft())
        while pending:
            write_completed_row(pending.popleft())

    first_frame = frame_timestamp(local_video_start, 0, frame_count, capture_rate)
    last_frame = frame_timestamp(
        local_video_start, frame_count - 1, frame_count, capture_rate
    )
    print(
        f"Trial {trial_number}: {frame_count} frames at {capture_rate:g} "
        f"captured frames/second; {first_frame.isoformat()} through "
        f"{last_frame.isoformat()}"
    )
    print(f"OCR pixel threshold: {ocr_threshold}")
    print(
        f"Accepted readings: {status_counts['read']}; "
        f"low-confidence candidates: {status_counts['low_confidence']}; "
        f"incomplete matches: {status_counts['incomplete']}; "
        f"unreadable frames: {status_counts['unreadable']}"
    )
    print(f"ADC data: {adc_path.name}")
    print(f"Saved OCR temperatures: {output_path}")
    return output_path


def _configure_tesseract() -> None:
    if not TESSDATA_MODEL.is_file():
        raise FileNotFoundError(
            f"Seven-segment Tesseract model not found: {TESSDATA_MODEL}"
        )
    os.environ["TESSDATA_PREFIX"] = str(TESSDATA_DIR)
    if shutil.which("tesseract"):
        return
    install_roots = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("LOCALAPPDATA", Path.home())),
    ]
    candidates = [
        install_roots[0] / "Tesseract-OCR" / "tesseract.exe",
        install_roots[1] / "Programs" / "Tesseract-OCR" / "tesseract.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            pytesseract.pytesseract.tesseract_cmd = str(candidate)
            return


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract reference thermometer temperatures from trial videos."
    )
    parser.add_argument(
        "--trials",
        nargs="+",
        required=True,
        type=int,
        help="Trial numbers to process, for example: --trials 0 2 3",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=min(4, os.cpu_count() or 1),
        help="Number of parallel OCR workers (default: up to 4)",
    )
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    _configure_tesseract()
    try:
        pytesseract.get_tesseract_version()
    except pytesseract.TesseractNotFoundError:
        parser.error(
            "Tesseract OCR is not installed or is not on PATH. "
            "Install Tesseract OCR, then rerun this script."
        )
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    for trial_number in args.trials:
        if trial_number < 0:
            parser.error("trial numbers must be zero or greater")
        process_trial(trial_number, args.workers)


if __name__ == "__main__":
    main()
