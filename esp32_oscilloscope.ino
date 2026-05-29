/*
 * ESP32 PC Oscilloscope - Arduino Firmware
 * =========================================
 * Replaces the TFT display with USB Serial streaming.
 * The computer receives raw ADC samples and renders the waveform.
 *
 * Hardware:
 *   - ESP32 DevKit (38-pin recommended)
 *   - Analog input: GPIO33 (ADC1_CH5)
 *   - Input conditioning: same voltage divider & AC/DC coupling as original project
 *   - No TFT display required
 *
 * IMPORTANT: Requires ESP32 Arduino Core v2.x.x (NOT v3.x.x)
 *   In Arduino IDE: Tools > Board Manager > esp32 by Espressif > install 2.0.17
 *
 * Serial Protocol (921600 baud):
 *   PC -> ESP32 commands (newline-terminated):
 *     "S"         - Start streaming
 *     "X"         - Stop streaming
 *     "R:<hz>"    - Set sample rate (e.g. "R:500000" for 500 ksps)
 *     "N:<count>" - Set samples per frame (100–2000)
 *     "T:<mv>"    - Set trigger level in millivolts (0–3300)
 *     "I"         - Query info (returns current settings)
 *
 *   ESP32 -> PC binary frame:
 *     Byte 0-1 : 0xAA 0x55  (frame header)
 *     Byte 2-3 : num_samples (uint16, little-endian)
 *     Byte 4-5 : sample_rate_khz (uint16, little-endian) — rate in kHz
 *     Byte 6+  : num_samples × uint16 (12-bit ADC value in lower 12 bits)
 *
 * Wiring (input conditioning — same as original project):
 *   Signal ──┬── SPDT (1x/10x) ──┬── GPIO33
 *            │                    │
 *           10x: voltage divider  │
 *           (100K + 10K to GND)   │
 *            └── AC cap (100nF) ──┘ (for AC coupling mode)
 */

#include <Arduino.h>
#include <driver/i2s.h>
#include <driver/adc.h>
#include <soc/syscon_reg.h>
#include "esp_adc_cal.h"

// ── Configuration ──────────────────────────────────────────────────────────
#define ADC_CHANNEL       ADC1_CHANNEL_5   // GPIO33
#define I2S_NUM           I2S_NUM_0
#define DEFAULT_RATE      1000000          // 1 Msps
#define DEFAULT_SAMPLES   1000
#define MAX_SAMPLES       2000
#define SERIAL_BAUD       921600

// ── Globals ─────────────────────────────────────────────────────────────────
uint16_t sample_buf[MAX_SAMPLES];
esp_adc_cal_characteristics_t adc_chars;

volatile bool streaming    = false;
uint32_t      sample_rate  = DEFAULT_RATE;
uint16_t      num_samples  = DEFAULT_SAMPLES;
uint16_t      trigger_mv   = 0;            // 0 = free-run (no trigger)

// ── I2S / ADC Setup ─────────────────────────────────────────────────────────
void configure_i2s(uint32_t rate) {
  i2s_driver_uninstall(I2S_NUM);

  i2s_config_t cfg = {
    .mode                 = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX | I2S_MODE_ADC_BUILT_IN),
    .sample_rate          = rate,
    .bits_per_sample      = I2S_BITS_PER_SAMPLE_16BIT,
    .channel_format       = I2S_CHANNEL_FMT_ONLY_LEFT,
    .communication_format = I2S_COMM_FORMAT_STAND_I2S,
    .intr_alloc_flags     = ESP_INTR_FLAG_LEVEL1,
    .dma_buf_count        = 8,
    .dma_buf_len          = 512,
    .use_apll             = false,
    .tx_desc_auto_clear   = false,
    .fixed_mclk           = 0
  };

  i2s_driver_install(I2S_NUM, &cfg, 0, NULL);

  adc1_config_channel_atten(ADC_CHANNEL, ADC_ATTEN_11db);
  adc1_config_width(ADC_WIDTH_BIT_12);
  i2s_set_adc_mode(ADC_UNIT_1, ADC_CHANNEL);

  // Disable sample-count limit (fixes ADC noise issues on ESP32)
  SYSCON.saradc_ctrl2.meas_num_limit = 0;

  i2s_adc_enable(I2S_NUM);
}

void characterize_adc() {
  esp_adc_cal_characterize(
    ADC_UNIT_1, ADC_ATTEN_DB_11,
    ADC_WIDTH_BIT_12, 1100, &adc_chars
  );
}

// ── Sampling ─────────────────────────────────────────────────────────────────
// Returns number of samples actually read
uint16_t do_sample(uint16_t *buf, uint16_t count) {
  size_t bytes_read = 0;
  i2s_read(I2S_NUM, (void*)buf,
           count * sizeof(uint16_t),
           &bytes_read, portMAX_DELAY);
  uint16_t n = bytes_read / 2;

  // Strip channel bits — keep lower 12 bits only
  for (uint16_t i = 0; i < n; i++) {
    buf[i] &= 0x0FFF;
  }
  return n;
}

// Find trigger point: first rising edge crossing trigger_raw
// Returns index of trigger, or 0 if none found (free-run)
uint16_t find_trigger(uint16_t *buf, uint16_t n, uint16_t trigger_raw) {
  if (trigger_raw == 0 || n < 2) return 0;
  for (uint16_t i = 1; i < n - 1; i++) {
    if (buf[i - 1] < trigger_raw && buf[i] >= trigger_raw) {
      return i;
    }
  }
  return 0;  // No crossing found — send from start anyway
}

// ── Frame Transmit ───────────────────────────────────────────────────────────
void send_frame(uint16_t *buf, uint16_t count) {
  // Header: 0xAA 0x55
  Serial.write(0xAA);
  Serial.write(0x55);

  // num_samples (uint16 LE)
  Serial.write((uint8_t)(count & 0xFF));
  Serial.write((uint8_t)(count >> 8));

  // sample_rate in kHz (uint16 LE, max 65535 kHz = 65 Msps, plenty of headroom)
  uint16_t rate_khz = (uint16_t)(sample_rate / 1000);
  Serial.write((uint8_t)(rate_khz & 0xFF));
  Serial.write((uint8_t)(rate_khz >> 8));

  // Sample data
  Serial.write((uint8_t*)buf, count * 2);
}

// ── Command Parser ───────────────────────────────────────────────────────────
void handle_commands() {
  while (Serial.available()) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();

    if (cmd.length() == 0) continue;

    if (cmd == "S") {
      // Start streaming
      streaming = true;

    } else if (cmd == "X") {
      // Stop streaming
      streaming = false;

    } else if (cmd.startsWith("R:")) {
      // Set sample rate
      long r = cmd.substring(2).toInt();
      if (r >= 10000 && r <= 1000000) {
        sample_rate = (uint32_t)r;
        bool was_streaming = streaming;
        streaming = false;
        delay(20);
        configure_i2s(sample_rate);
        streaming = was_streaming;
      }

    } else if (cmd.startsWith("N:")) {
      // Set samples per frame
      int n = cmd.substring(2).toInt();
      if (n >= 100 && n <= MAX_SAMPLES) {
        num_samples = (uint16_t)n;
      }

    } else if (cmd.startsWith("T:")) {
      // Set trigger level in millivolts
      int mv = cmd.substring(2).toInt();
      if (mv >= 0 && mv <= 3300) {
        trigger_mv = (uint16_t)mv;
      }

    } else if (cmd == "I") {
      // Info response (ASCII, for handshake)
      Serial.print("INFO:");
      Serial.print(sample_rate);
      Serial.print(",");
      Serial.print(num_samples);
      Serial.print(",");
      Serial.println(trigger_mv);
    }
  }
}

// ── Setup & Loop ─────────────────────────────────────────────────────────────
void setup() {
  Serial.begin(SERIAL_BAUD);
  configure_i2s(sample_rate);
  characterize_adc();
  Serial.println("ESP32_OSC_READY");
}

void loop() {
  handle_commands();

  if (streaming) {
    uint16_t n = do_sample(sample_buf, num_samples);
    if (n == 0) return;

    // Apply trigger if set
    uint16_t trigger_raw = (trigger_mv > 0)
      ? (uint16_t)((long)trigger_mv * 4095 / 3300)
      : 0;
    uint16_t trig_idx = find_trigger(sample_buf, n, trigger_raw);

    // Send from trigger point (or 0 if free-run)
    uint16_t send_count = n - trig_idx;
    send_frame(sample_buf + trig_idx, send_count);
  }
}
