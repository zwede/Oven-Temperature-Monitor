"use strict";

const probeDefaults = [
  { name: "Probe 1", color: "#e34b4b", alarmEnabled: false, alarmTemperatureC: "" },
  { name: "Probe 2", color: "#2878d0", alarmEnabled: false, alarmTemperatureC: "" },
  { name: "Probe 3", color: "#20956b", alarmEnabled: false, alarmTemperatureC: "" },
  { name: "Probe 4", color: "#dc8b22", alarmEnabled: false, alarmTemperatureC: "" },
];
const calibrationPointCount = 300;
const preferenceKey = "oven-temperature-monitor-preferences";
const root = document.documentElement;
const statusDot = document.getElementById("status-dot");
const statusText = document.getElementById("connection-status");
const detailText = document.getElementById("connection-detail");
const hostInput = document.getElementById("host-input");
const exportButton = document.getElementById("export-button");
const emptyState = document.getElementById("empty-state");
const emptyStateTitle = emptyState.querySelector("strong");
const emptyStateMessage = emptyState.querySelector("span");
const probeSettings = document.getElementById("probe-settings");

let preferences = loadPreferences();
let calibrationPoints = [];
let activeSession = null;
let lastSequence = 0;
let recordCount = 0;
let latestTemperatures = [null, null, null, null];
let chart = null;
let polling = false;
let panState = null;
let alarmAudioContext = null;
let alarmAudioInterval = null;
let alarmAudioStarting = false;
let alarmAudioBlocked = false;
let alarmAudioMessage = "";
const armedAlarms = new Set([0, 1, 2, 3]);
const activeAlarms = new Set();
const alarmViews = [];
const alarmVoices = new Set();

function loadPreferences() {
  try {
    const saved = JSON.parse(localStorage.getItem(preferenceKey));
    if (saved && Array.isArray(saved.probes) && saved.probes.length === 4) {
      return {
        probes: saved.probes.map((probe, index) => {
          const threshold = typeof probe.alarmTemperatureC === "number" &&
            Number.isFinite(probe.alarmTemperatureC)
            ? String(probe.alarmTemperatureC)
            : typeof probe.alarmTemperatureC === "string"
              ? probe.alarmTemperatureC
              : "";
          return {
            name: typeof probe.name === "string" ? probe.name : probeDefaults[index].name,
            color: /^#[0-9a-f]{6}$/i.test(probe.color)
              ? probe.color
              : probeDefaults[index].color,
            alarmEnabled: probe.alarmEnabled === true,
            alarmTemperatureC:
              threshold.trim() && Number.isFinite(Number(threshold)) ? threshold : "",
          };
        }),
      };
    }
    return {
      probes: probeDefaults.map((probe) => ({ ...probe })),
    };
  } catch {
    return {
      probes: probeDefaults.map((probe) => ({ ...probe })),
    };
  }
}

function savePreferences() {
  localStorage.setItem(preferenceKey, JSON.stringify(preferences));
}

function renderProbeSettings() {
  probeSettings.replaceChildren();
  alarmViews.length = 0;
  preferences.probes.forEach((probe, index) => {
    const row = document.createElement("div");
    row.className = "probe-row";
    const lineSettings = document.createElement("div");
    lineSettings.className = "probe-line";
    const label = document.createElement("label");
    label.htmlFor = `probe-name-${index}`;
    label.textContent = `CH${index + 1}`;

    const name = document.createElement("input");
    name.id = `probe-name-${index}`;
    name.value = probe.name;
    name.maxLength = 32;
    name.setAttribute("aria-label", `Probe ${index + 1} line name`);
    name.addEventListener("input", () => {
      preferences.probes[index].name = name.value.trim() || `Probe ${index + 1}`;
      savePreferences();
      refreshChartStyles();
    });

    const color = document.createElement("input");
    color.type = "color";
    color.value = probe.color;
    color.setAttribute("aria-label", `Probe ${index + 1} line color`);
    color.addEventListener("input", () => {
      preferences.probes[index].color = color.value;
      savePreferences();
      refreshChartStyles();
    });

    lineSettings.append(label, name, color);

    const alarmSettings = document.createElement("div");
    alarmSettings.className = "probe-alarm";

    const alarmLabel = document.createElement("label");
    alarmLabel.className = "alarm-toggle";
    const alarmToggle = document.createElement("input");
    alarmToggle.type = "checkbox";
    alarmToggle.checked = probe.alarmEnabled;
    alarmToggle.setAttribute("aria-label", `Enable Probe ${index + 1} alarm`);
    alarmLabel.append(alarmToggle, document.createTextNode("Alarm"));

    const thresholdLabel = document.createElement("label");
    thresholdLabel.className = "alarm-target";
    thresholdLabel.append(document.createTextNode("At °C"));
    const thresholdInput = document.createElement("input");
    thresholdInput.type = "number";
    thresholdInput.step = "any";
    thresholdInput.min = "-273.15";
    thresholdInput.value = probe.alarmTemperatureC;
    thresholdInput.placeholder = "Set temperature";
    thresholdInput.setAttribute(
      "aria-label",
      `Probe ${index + 1} alarm temperature in Celsius`,
    );
    thresholdLabel.append(thresholdInput);

    const dismissButton = document.createElement("button");
    dismissButton.className = "button secondary alarm-dismiss";
    dismissButton.type = "button";
    dismissButton.textContent = "Dismiss";
    dismissButton.setAttribute("aria-label", `Dismiss Probe ${index + 1} alarm`);

    const alarmStatus = document.createElement("span");
    alarmStatus.className = "alarm-status";
    alarmStatus.setAttribute("role", "status");

    alarmToggle.addEventListener("change", () => {
      probe.alarmEnabled = alarmToggle.checked;
      if (probe.alarmEnabled) {
        armedAlarms.add(index);
        primeAlarmAudio();
        evaluateAlarms();
      } else {
        activeAlarms.delete(index);
        armedAlarms.add(index);
        updateAlarmState();
      }
      savePreferences();
    });

    thresholdInput.addEventListener("input", () => {
      probe.alarmTemperatureC = thresholdInput.value;
      armedAlarms.add(index);
      evaluateAlarms();
      savePreferences();
    });

    dismissButton.addEventListener("click", () => dismissAlarm(index));

    alarmSettings.append(alarmLabel, thresholdLabel, dismissButton, alarmStatus);
    row.append(lineSettings, alarmSettings);
    probeSettings.append(row);
    alarmViews.push({
      row,
      toggle: alarmToggle,
      threshold: thresholdInput,
      dismiss: dismissButton,
      status: alarmStatus,
      index,
    });
  });
  updateAlarmState();
}

function themeColors() {
  const styles = getComputedStyle(root);
  return {
    text: styles.getPropertyValue("--muted").trim(),
    grid: styles.getPropertyValue("--line").trim(),
  };
}

function formatTimestamp(seconds) {
  const date = new Date(Number(seconds) * 1000);
  if (!Number.isFinite(date.getTime())) return "";
  return date.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });
}

function parseCalibrationCsv(csvText) {
  const lines = csvText.replace(/^\uFEFF/, "").trim().split(/\r?\n/);
  const headers = lines[0].split(",").map((header) => header.trim().toLowerCase());
  if (headers.length !== 2 || headers[0] !== "adc_counts" || headers[1] !== "temperature_c") {
    throw new Error("Expected calibration CSV columns: adc_counts,temperature_c");
  }

  const rows = lines.slice(1).filter((line) => line.trim());
  if (rows.length !== calibrationPointCount) {
    throw new Error(`Expected ${calibrationPointCount} calibration rows; found ${rows.length}`);
  }

  let previousCount = 0;
  return rows.map((line, index) => {
    const columns = line.split(",").map((column) => column.trim());
    if (columns.length !== 2) {
      throw new Error(`Calibration row ${index + 2} must have two columns`);
    }
    if (columns.some((column) => column === "")) {
      throw new Error(`Calibration row ${index + 2} must have two values`);
    }
    const adcCounts = Number(columns[0]);
    const temperatureC = Number(columns[1]);
    if (!Number.isInteger(adcCounts) || adcCounts < 1 || adcCounts > 32767) {
      throw new Error(`Calibration row ${index + 2} has an invalid ADC count`);
    }
    if (!Number.isFinite(temperatureC)) {
      throw new Error(`Calibration row ${index + 2} has an invalid temperature`);
    }
    if (adcCounts <= previousCount) {
      throw new Error("Calibration ADC counts must be strictly increasing");
    }
    previousCount = adcCounts;
    return { adcCounts, temperatureC };
  });
}

function interpolateTemperatureC(adcCounts) {
  if (calibrationPoints.length !== calibrationPointCount) {
    return null;
  }
  const first = calibrationPoints[0];
  const last = calibrationPoints[calibrationPoints.length - 1];

  let lower = 0;
  let upper = calibrationPoints.length - 1;
  if (adcCounts < first.adcCounts) {
    upper = 1;
  } else if (adcCounts > last.adcCounts) {
    lower = calibrationPoints.length - 2;
  } else {
    while (upper - lower > 1) {
      const middle = Math.floor((lower + upper) / 2);
      if (calibrationPoints[middle].adcCounts <= adcCounts) {
        lower = middle;
      } else {
        upper = middle;
      }
    }
  }

  const lowerPoint = calibrationPoints[lower];
  if (lowerPoint.adcCounts === adcCounts) return lowerPoint.temperatureC;
  const upperPoint = calibrationPoints[upper];
  const fraction =
    (adcCounts - lowerPoint.adcCounts) /
    (upperPoint.adcCounts - lowerPoint.adcCounts);
  return lowerPoint.temperatureC +
    fraction * (upperPoint.temperatureC - lowerPoint.temperatureC);
}

async function loadCalibration() {
  const response = await fetch("/calibration.csv", { cache: "no-store" });
  if (!response.ok) {
    throw new Error(`Calibration file returned HTTP ${response.status}`);
  }
  calibrationPoints = parseCalibrationCsv(await response.text());
}

function makeDatasets() {
  return preferences.probes.map((probe, index) => ({
    label: probe.name,
    data: [],
    borderColor: probe.color,
    backgroundColor: probe.color,
    pointRadius: 0,
    borderWidth: 2,
    tension: 0.15,
    spanGaps: false,
    unit: "°C",
  }));
}

function createChart() {
  const colors = themeColors();
  chart = new Chart(document.getElementById("temperature-chart"), {
    type: "line",
    data: { datasets: makeDatasets() },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      normalized: true,
      parsing: false,
      interaction: { intersect: false, mode: "index" },
      plugins: {
        legend: {
          position: "bottom",
          labels: { color: colors.text, usePointStyle: true, boxWidth: 8 },
        },
        tooltip: {
          callbacks: {
            title: (items) => formatTimestamp(items[0].parsed.x),
            label: (context) =>
              `${context.dataset.label}: ${context.parsed.y.toFixed(2)} ${context.dataset.unit}`,
          },
        },
      },
      scales: {
        x: {
          type: "linear",
          title: { display: true, text: "Timestamp (local time)" },
          ticks: {
            color: colors.text,
            callback: (value) => formatTimestamp(value),
          },
          grid: { color: colors.grid },
        },
        y: {
          title: { display: true, text: "Temperature (°C)" },
          ticks: { color: colors.text },
          grid: { color: colors.grid },
        },
      },
    },
  });
  chart.canvas.addEventListener("wheel", zoomChart, { passive: false });
  chart.canvas.addEventListener("dblclick", resetZoom);
  chart.canvas.addEventListener("pointerdown", startChartPan);
  chart.canvas.addEventListener("pointermove", moveChartPan);
  chart.canvas.addEventListener("pointerup", endChartPan);
  chart.canvas.addEventListener("pointercancel", endChartPan);
}

function refreshChartStyles() {
  if (!chart) return;
  const colors = themeColors();
  chart.data.datasets.forEach((dataset, index) => {
    dataset.label = preferences.probes[index].name;
    dataset.borderColor = preferences.probes[index].color;
    dataset.backgroundColor = preferences.probes[index].color;
  });
  chart.options.plugins.legend.labels.color = colors.text;
  for (const axis of Object.values(chart.options.scales)) {
    axis.ticks.color = colors.text;
    axis.grid.color = colors.grid;
  }
  chart.update("none");
}

function zoomChart(event) {
  if (!chart) return;
  const bounds = chart.canvas.getBoundingClientRect();
  const x = event.clientX - bounds.left;
  const y = event.clientY - bounds.top;
  const area = chart.chartArea;
  if (x < area.left || x > area.right || y < area.top || y > area.bottom) return;

  const horizontalScroll =
    !event.shiftKey && Math.abs(event.deltaX) > Math.abs(event.deltaY);
  const axis = event.shiftKey || horizontalScroll ? "x" : "y";
  const delta = event.shiftKey ? event.deltaY : axis === "x" ? event.deltaX : event.deltaY;
  if (delta === 0) return;

  event.preventDefault();
  for (const axis of Object.keys(chart.options.scales)) {
    const options = chart.options.scales[axis];
    if (options.min === undefined) options.min = chart.scales[axis].min;
    if (options.max === undefined) options.max = chart.scales[axis].max;
  }
  const factor = delta < 0 ? 0.8 : 1.25;
  const pixel = axis === "x" ? x : y;
  const scale = chart.scales[axis];
  const anchor = scale.getValueForPixel(pixel);
  chart.options.scales[axis].min = anchor - (anchor - scale.min) * factor;
  chart.options.scales[axis].max = anchor + (scale.max - anchor) * factor;
  chart.update("none");
}

function startChartPan(event) {
  if (!chart || event.button !== 0 || event.pointerType !== "mouse") return;
  const bounds = chart.canvas.getBoundingClientRect();
  const x = event.clientX - bounds.left;
  const y = event.clientY - bounds.top;
  const area = chart.chartArea;
  if (x < area.left || x > area.right || y < area.top || y > area.bottom) return;

  panState = {
    pointerId: event.pointerId,
    axes: {
      x: {
        startPixel: x,
        valuePerPixel:
          chart.scales.x.getValueForPixel(x + 1) - chart.scales.x.getValueForPixel(x),
        min: chart.scales.x.min,
        max: chart.scales.x.max,
      },
      y: {
        startPixel: y,
        valuePerPixel:
          chart.scales.y.getValueForPixel(y + 1) - chart.scales.y.getValueForPixel(y),
        min: chart.scales.y.min,
        max: chart.scales.y.max,
      },
    },
  };
  chart.canvas.setPointerCapture(event.pointerId);
  chart.canvas.classList.add("is-panning");
  event.preventDefault();
}

function moveChartPan(event) {
  if (!chart || !panState || event.pointerId !== panState.pointerId) return;
  const bounds = chart.canvas.getBoundingClientRect();
  const pixels = {
    x: event.clientX - bounds.left,
    y: event.clientY - bounds.top,
  };
  for (const [axis, state] of Object.entries(panState.axes)) {
    const delta = (state.startPixel - pixels[axis]) * state.valuePerPixel;
    chart.options.scales[axis].min = state.min + delta;
    chart.options.scales[axis].max = state.max + delta;
  }
  chart.update("none");
  event.preventDefault();
}

function endChartPan(event) {
  if (!panState || event.pointerId !== panState.pointerId) return;
  panState = null;
  chart.canvas.classList.remove("is-panning");
  if (chart.canvas.hasPointerCapture(event.pointerId)) {
    chart.canvas.releasePointerCapture(event.pointerId);
  }
}

function resetZoom() {
  if (!chart) return;
  panState = null;
  chart.canvas.classList.remove("is-panning");
  for (const axis of Object.values(chart.options.scales)) {
    delete axis.min;
    delete axis.max;
  }
  chart.update("none");
}

function alarmThreshold(index) {
  const value = preferences.probes[index].alarmTemperatureC;
  if (typeof value !== "string" || value.trim() === "") return null;
  const threshold = Number(value);
  return Number.isFinite(threshold) && threshold >= -273.15 ? threshold : null;
}

function evaluateAlarms() {
  preferences.probes.forEach((probe, index) => {
    if (!probe.alarmEnabled) return;
    const threshold = alarmThreshold(index);
    const temperature = latestTemperatures[index];
    if (threshold === null || temperature === null) return;

    if (temperature < threshold) {
      armedAlarms.add(index);
    } else if (armedAlarms.has(index)) {
      armedAlarms.delete(index);
      activeAlarms.add(index);
    }
  });
  updateAlarmState();
}

function renderAlarmState() {
  alarmViews.forEach(({ row, toggle, dismiss, status, index }) => {
    const probe = preferences.probes[index];
    const threshold = alarmThreshold(index);
    const ringing = activeAlarms.has(index);
    row.classList.toggle("ringing", ringing);
    toggle.checked = probe.alarmEnabled;
    dismiss.disabled = !ringing;
    if (ringing) {
      status.textContent = alarmAudioMessage
        ? `Ringing — dismiss to silence. ${alarmAudioMessage}`
        : "Ringing — dismiss to silence.";
    } else if (!probe.alarmEnabled) {
      status.textContent = "Off";
    } else if (threshold === null) {
      status.textContent = "Enter a valid set temperature.";
    } else if (!armedAlarms.has(index)) {
      status.textContent = "Dismissed; re-arms below the set temperature.";
    } else {
      status.textContent = `Armed at ${threshold} °C`;
    }
  });
}

function updateAlarmState() {
  renderAlarmState();
  if (activeAlarms.size) {
    startAlarmSound();
  } else {
    stopAlarmSound();
  }
}

function dismissAlarm(index) {
  activeAlarms.delete(index);
  const threshold = alarmThreshold(index);
  const temperature = latestTemperatures[index];
  if (threshold !== null && temperature !== null && temperature >= threshold) {
    armedAlarms.delete(index);
  } else {
    armedAlarms.add(index);
  }
  updateAlarmState();
}

function primeAlarmAudio() {
  if (!preferences.probes.some((probe) => probe.alarmEnabled)) return;
  if (!window.AudioContext) {
    alarmAudioBlocked = true;
    alarmAudioMessage = "This browser does not support alarm audio.";
    updateAlarmState();
    return;
  }

  try {
    if (!alarmAudioContext) alarmAudioContext = new window.AudioContext();
    alarmAudioBlocked = false;
    alarmAudioContext.resume()
      .then(() => {
        alarmAudioMessage = "";
        updateAlarmState();
      })
      .catch(() => {
        alarmAudioBlocked = true;
        alarmAudioMessage = "Click or tap the page to allow alarm audio.";
        updateAlarmState();
      });
  } catch (error) {
    alarmAudioBlocked = true;
    alarmAudioMessage = error instanceof Error
      ? `Alarm audio unavailable: ${error.message}`
      : "Alarm audio unavailable.";
    updateAlarmState();
  }
}

function startAlarmSound() {
  if (
    !activeAlarms.size ||
    alarmAudioInterval !== null ||
    alarmAudioStarting ||
    alarmAudioBlocked
  ) return;
  if (!alarmAudioContext) {
    alarmAudioMessage = "Click or tap the page to enable alarm audio.";
    renderAlarmState();
    return;
  }

  alarmAudioStarting = true;
  alarmAudioContext.resume()
    .then(() => {
      if (!activeAlarms.size) return;
      alarmAudioMessage = "";
      playAlarmDing();
      alarmAudioInterval = window.setInterval(playAlarmDing, 1200);
    })
    .catch(() => {
      alarmAudioBlocked = true;
      alarmAudioMessage = "Click or tap the page to allow alarm audio.";
    })
    .finally(() => {
      alarmAudioStarting = false;
      updateAlarmState();
    });
}

function stopAlarmSound() {
  if (alarmAudioInterval !== null) {
    window.clearInterval(alarmAudioInterval);
    alarmAudioInterval = null;
  }
  for (const voice of alarmVoices) {
    voice.oscillator.stop();
    voice.oscillator.disconnect();
    voice.gain.disconnect();
  }
  alarmVoices.clear();
}

function playAlarmDing() {
  if (!alarmAudioContext || alarmAudioContext.state !== "running") return;
  const start = alarmAudioContext.currentTime;
  const oscillator = alarmAudioContext.createOscillator();
  const gain = alarmAudioContext.createGain();
  const voice = { oscillator, gain };
  alarmVoices.add(voice);
  oscillator.type = "sine";
  oscillator.frequency.setValueAtTime(880, start);
  oscillator.frequency.exponentialRampToValueAtTime(1320, start + 0.1);
  gain.gain.setValueAtTime(0.0001, start);
  gain.gain.exponentialRampToValueAtTime(0.18, start + 0.02);
  gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.32);
  oscillator.connect(gain);
  gain.connect(alarmAudioContext.destination);
  oscillator.addEventListener("ended", () => {
    alarmVoices.delete(voice);
    oscillator.disconnect();
    gain.disconnect();
  }, { once: true });
  oscillator.start(start);
  oscillator.stop(start + 0.33);
}

function addRecord(record) {
  if (record.timestamp > 0) {
    record.values.forEach((value, index) => {
      const temperature = interpolateTemperatureC(value);
      const dataset = chart.data.datasets[index];
      dataset.data.push({
        x: record.timestamp,
        y: temperature,
      });
      latestTemperatures[index] = temperature;
    });
    evaluateAlarms();
  }
  recordCount += 1;
  lastSequence = record.sequence;
}

function resetChart(session) {
  activeSession = session;
  lastSequence = 0;
  recordCount = 0;
  latestTemperatures = [null, null, null, null];
  chart.data.datasets.forEach((dataset) => {
    dataset.data = [];
    dataset.unit = "°C";
  });
}

function updateStatus(snapshot) {
  statusText.textContent = snapshot.status;
  detailText.textContent = snapshot.detail || `Device: ${snapshot.host}`;
  hostInput.value = snapshot.host;
  const isConnected = snapshot.status === "Connected";
  const isDisconnected = ["Disconnected", "Connection error"].includes(snapshot.status);
  statusDot.classList.toggle("connected", isConnected);
  statusDot.classList.toggle("disconnected", isDisconnected);
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    const response = await fetch(`/api/state?after=${lastSequence}`, { cache: "no-store" });
    if (!response.ok) throw new Error(`Local client returned HTTP ${response.status}`);
    const snapshot = await response.json();
    updateStatus(snapshot);

    if (snapshot.session !== activeSession) {
      resetChart(snapshot.session);
      const fullResponse = await fetch("/api/state?after=0", { cache: "no-store" });
      const fullSnapshot = await fullResponse.json();
      fullSnapshot.records.forEach(addRecord);
    } else {
      snapshot.records.forEach(addRecord);
    }

    chart.update("none");
    exportButton.disabled = recordCount === 0;
    const hasPlottedData = chart.data.datasets.some((dataset) =>
      dataset.data.some((point) => point.y !== null)
    );
    emptyState.hidden = hasPlottedData;
    emptyStateTitle.textContent = recordCount
      ? "No timestamped connected-probe readings to display"
      : "Waiting for ESP32 readings";
    emptyStateMessage.textContent = recordCount
      ? "Check probe connections and ESP32 time synchronization."
      : "Check that the device and laptop are on the same network.";
  } catch (error) {
    statusText.textContent = "Local client unavailable";
    detailText.textContent = error instanceof Error ? error.message : "Could not read local data";
    statusDot.classList.remove("connected");
    statusDot.classList.add("disconnected");
  } finally {
    polling = false;
  }
}

document.getElementById("host-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const response = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ host: hostInput.value }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not update the host");
    detailText.textContent = `Reconnecting to ${result.host}…`;
  } catch (error) {
    detailText.textContent = error instanceof Error ? error.message : "Invalid host";
  }
});

document.getElementById("export-button").addEventListener("click", () => {
  window.location.assign("/api/export.csv");
});

document.getElementById("exit-button").addEventListener("click", async () => {
  await fetch("/api/shutdown", { method: "POST" });
  document.querySelector("main").replaceChildren(
    Object.assign(document.createElement("h1"), { textContent: "Client closed" }),
    Object.assign(document.createElement("p"), {
      textContent: "You can now close this browser tab.",
    }),
  );
});

window.matchMedia("(prefers-color-scheme: dark)").addEventListener(
  "change",
  refreshChartStyles,
);
document.addEventListener("pointerdown", primeAlarmAudio);
document.addEventListener("keydown", primeAlarmAudio);

renderProbeSettings();
createChart();
loadCalibration()
  .then(() => {
    poll();
    window.setInterval(poll, 1000);
  })
  .catch((error) => {
    statusText.textContent = "Calibration unavailable";
    detailText.textContent =
      error instanceof Error ? error.message : "Could not load calibration.csv";
    statusDot.classList.add("disconnected");
    emptyStateTitle.textContent = "Calibration file unavailable";
    emptyStateMessage.textContent =
      "Check that calibration.csv has 300 valid ADC-count and temperature rows.";
  });
