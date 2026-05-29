# ESP32 PC Oscilloscope

Converts the [CircuitDigest ESP32 Oscilloscope](https://circuitdigest.com/microcontroller-projects/diy-esp32-oscilloscope)
from a standalone TFT display into a PC-based instrument — the ESP32 streams
ADC samples over USB Serial and a Python GUI renders everything in real time.

---

## Files

| File | Purpose |
|---|---|
| `esp32_oscilloscope.ino` | ESP32 firmware (replaces original TFT code) |
| `oscilloscope_gui.py` | Python desktop GUI |

---

## Hardware

Keep the **analog input conditioning circuit** from the original project exactly
as-is:

```
Signal ──┬── 1×/10× SPDT ──┬── GPIO33 (ADC1_CH5)
         │                  │
        10×: 100K+10K divider
         └── 100nF (AC coupling) ──┘
```

**Drop**: TFT display, its SPI wiring, and the 4 tactile buttons (controls
move to the PC GUI). The ESP32 DevKit connects to your computer via its
USB cable — that cable is both power and data.

---

## Arduino Setup

1. **Board manager version**: Install `esp32 by Espressif` **v2.0.17**
   (not v3.x.x — the I2S ADC API changed and will cause compile errors).
   `Tools > Boards Manager > esp32 > 2.0.17`

2. Open `esp32_oscilloscope.ino` in Arduino IDE.

3. Select **ESP32 Dev Module** as the board.

4. Upload. Open Serial Monitor at **921600 baud** — you should see:
   ```
   ESP32_OSC_READY
   ```

---

## Python Setup

```bash
pip install pyserial pyqtgraph PyQt5 numpy
python oscilloscope_gui.py
```

---

## Using the GUI

1. Select your COM port from the dropdown and click **Connect**.
2. Click **▶ Start** to begin streaming.
3. Adjust **Sample Rate** and **Samples** to trade off time window vs resolution.
4. Drag the red dashed **trigger line** or use the spin box to set trigger level.
5. Enable **trigger** checkbox to stabilise periodic waveforms.
6. Use **10× probe** mode if you built the voltage divider section.
7. **Save CSV** exports the current capture; **Save Screenshot** saves a PNG.

---

## Serial Protocol Reference

The PC sends plain-text commands (newline terminated), the ESP32 replies
with binary frames.

### PC → ESP32 Commands

| Command | Effect |
|---|---|
| `S` | Start streaming |
| `X` | Stop streaming |
| `R:<hz>` | Set sample rate, e.g. `R:500000` |
| `N:<count>` | Set samples per frame, e.g. `N:1000` |
| `T:<mv>` | Set trigger level in mV, e.g. `T:1650`. `T:0` = free-run |
| `I` | Query current settings |

### ESP32 → PC Frame (binary)

```
Offset  Size  Value
0       1     0xAA  (header byte 1)
1       1     0x55  (header byte 2)
2       2     num_samples  (uint16 LE)
4       2     sample_rate_khz  (uint16 LE)
6       N×2   ADC samples (uint16 LE, 12-bit value in lower bits)
```

Voltage conversion: `V = (raw / 4095) × 3.3`  — multiply by 10 for 10× probe.

---

## Specifications

| Parameter | Value |
|---|---|
| Sample rate | 10 ksps – 1 Msps (configurable) |
| Resolution | 12-bit (0–4095) |
| Input range | 0–3.3 V (1×) or 0–33 V (10× with divider) |
| Serial baud | 921600 |
| Measurements | Vmax, Vmin, Vpp, Vmean, Vrms, Frequency, Period |
