#pragma once

#include <cmath>
#include <cstdint>

namespace oven_monitor {

constexpr float kAds1115CountsPerVoltAtGain4096 = 8000.0f;

inline int16_t adc_count_from_voltage(float voltage) {
  int32_t count = static_cast<int32_t>(
      std::lround(voltage * kAds1115CountsPerVoltAtGain4096));
  if (count > 32767) count = 32767;
  if (count < -32768) count = -32768;
  return static_cast<int16_t>(count);
}

}  // namespace oven_monitor
