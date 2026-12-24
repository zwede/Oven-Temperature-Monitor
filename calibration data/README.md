The labels on each probe correspond to the following probes
p1 is a new spiky probe
p1 is a new spiky probe
p3 is a new air probe
p4 is a new spiky probe
pc is the spiky probe that came with my thermoworks dot

## Extracting reference thermometer temperatures

`extract_reference_temperatures.py` OCRs every frame in the selected trial's
MP4 and writes `reference_temperatures.csv` in that trial folder. Install the
Python dependencies and the Tesseract OCR application first. On Windows,
Tesseract can be installed with:

```text
winget install --id UB-Mannheim.TesseractOCR --exact
python -m pip install -r "calibration data\requirements.txt"
python "calibration data\extract_reference_temperatures.py" --trials 0
```

Pass any selection of trial numbers to process several trials:

```text
python "calibration data\extract_reference_temperatures.py" --trials 0 2 3
```

Each trial folder must contain one MP4 and one ADC data CSV. The
`trial metadata.csv` file must have one row per trial with
`trial_number`, `video_start_time`, `video_timelapse_frame_rate`, and
`video_threshold` columns. `video_start_time` is the timestamp of the first
video frame, parsed as an ISO 8601 date/time.
The frame rate is the actual number of frames captured per second, not the MP4
playback frame rate. `video_threshold` is an integer from 0 to 255; grayscale
pixels brighter than the threshold become white and the rest become black.
The script timestamps each frame by adding its frame index divided by that
capture rate to `video_start_time`; it does not rely on MP4 creation metadata.
The optional `video_ocr_crop` field is a normalized
`left,top,width,height` rectangle for the display; it is configured for trial
0 and can be set for later trials if the display position changes. OCR runs in
parallel workers; use `--workers` to tune resource use. The output retains OCR
text and confidence for review, and frames without a single readable numeric
value have a blank `temperature_reading`. Values are recorded as displayed;
no temperature unit is assumed.

The script uses the CSV's local timestamp offset when writing local times and
also includes UTC and Unix timestamps for matching OCR results with ADC data.
The output keeps every parsed number in `temperature_candidate` for review.
`temperature_reading` is populated only when Tesseract reports at least two
digits with confidence of 70 or higher; partial and lower-confidence matches
are marked `incomplete` or `low_confidence`. OCR confidence is a filter, not
a guarantee of accuracy, so verify readings against the video before using
them for calibration.

OCR uses the `7seg` Tesseract model trained for seven-segment displays. The
model is bundled at `tessdata/7seg.traineddata` from
[Shreeshrii/tessdata_ssd](https://github.com/Shreeshrii/tessdata_ssd), pinned
to commit `e493a10a4bf81632506cf24ba99d83854afff9f6`; its Apache 2.0 license
is included in `tessdata/LICENSE`.

## Visualize OCR preprocessing

Open `visualize_reference_temperature_ocr.ipynb` and edit `TRIAL_NUMBER` and
`FRAME_INDICES` in the configuration cell. Run the cells in order to see each
selected frame with the configured crop, grayscale conversion, and exact
thresholded/upscaled image passed to Tesseract, along with its OCR result.
The notebook imports the shared preprocessing code from
`extract_reference_temperatures.py`.
The plotting cell displays raw parseable OCR candidates from that trial's
`reference_temperatures.csv` and raw ADC counts for all four probes from its
oven-temperature CSV in separate plots. OCR markers distinguish accepted,
low-confidence, and incomplete parses. No calibration conversion or
temperature-unit assumption is applied to either plot. Install the plotting
dependency with the other calibration dependencies from `requirements.txt`.

