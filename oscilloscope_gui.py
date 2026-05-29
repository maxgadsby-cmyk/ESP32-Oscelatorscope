#!/usr/bin/env python3
"""
ESP32 PC Oscilloscope - Python GUI
====================================
Real-time waveform display for the ESP32 serial oscilloscope firmware.

Install dependencies:
    pip install pyserial pyqtgraph PyQt5 numpy

Run:
    python oscilloscope_gui.py
"""

import sys
import struct
import time
import numpy as np
import serial
import serial.tools.list_ports

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QPushButton, QComboBox, QLabel, QSlider, QGroupBox,
    QDoubleSpinBox, QSpinBox, QCheckBox, QFrame, QSizePolicy
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt5.QtGui import QColor, QFont, QPalette

import pyqtgraph as pg

print("hello world")

# ── Constants ────────────────────────────────────────────────────────────────
BAUD_RATE       = 921600
FRAME_HEADER    = bytes([0xAA, 0x55])
ADC_MAX         = 4095
ADC_REF_V       = 3.3        # Volts
SCREEN_BG       = "#0d1117"
GRID_COLOR      = "#21262d"
TRACE_COLOR     = "#39d353"  # Oscilloscope green
TRIGGER_COLOR   = "#f78166"
MEASURE_COLOR   = "#79c0ff"

SAMPLE_RATES = {
    "1 Msps":   1000000,
    "500 ksps":  500000,
    "200 ksps":  200000,
    "100 ksps":  100000,
    "50 ksps":    50000,
    "10 ksps":    10000,
}

SAMPLES_OPTIONS = [250, 500, 1000, 2000]

VDIV_OPTIONS = [0.05, 0.1, 0.2, 0.5, 1.0, 1.65, 3.3]  # Volts per division
TDIV_LABELS  = ["10 µs", "20 µs", "50 µs", "100 µs",
                 "200 µs", "500 µs", "1 ms", "5 ms"]

# ── Serial Worker Thread ──────────────────────────────────────────────────────
class SerialWorker(QThread):
    frame_ready   = pyqtSignal(np.ndarray, int)   # (samples, sample_rate_hz)
    status_update = pyqtSignal(str)
    error         = pyqtSignal(str)

    def __init__(self, port: str):
        super().__init__()
        self.port    = port
        self._active = True
        self._ser    = None
        self._frames = 0
        self._t0     = time.time()

    def run(self):
        try:
            self._ser = serial.Serial(self.port, BAUD_RATE, timeout=2)
            time.sleep(0.1)
            self._ser.reset_input_buffer()
            self.status_update.emit(f"Connected to {self.port}")
        except serial.SerialException as e:
            self.error.emit(f"Could not open {self.port}: {e}")
            return

        buf = bytearray()

        while self._active:
            try:
                chunk = self._ser.read(self._ser.in_waiting or 1)
                if chunk:
                    buf.extend(chunk)

                # Scan for frame header
                while True:
                    idx = buf.find(FRAME_HEADER)
                    if idx == -1:
                        # Keep last byte in case it's the start of a header
                        if len(buf) > 1:
                            buf = buf[-1:]
                        break

                    # Discard bytes before header
                    if idx > 0:
                        buf = buf[idx:]

                    # Need at least 6-byte header
                    if len(buf) < 6:
                        break

                    num_samples  = struct.unpack_from('<H', buf, 2)[0]
                    rate_khz     = struct.unpack_from('<H', buf, 4)[0]
                    frame_bytes  = 6 + num_samples * 2

                    if len(buf) < frame_bytes:
                        break  # Wait for more data

                    raw = struct.unpack_from(f'<{num_samples}H', buf, 6)
                    samples = np.array(raw, dtype=np.uint16) & 0x0FFF

                    self.frame_ready.emit(samples, rate_khz * 1000)

                    buf = buf[frame_bytes:]

                    self._frames += 1
                    elapsed = time.time() - self._t0
                    if elapsed >= 1.0:
                        fps = self._frames / elapsed
                        self.status_update.emit(
                            f"{self.port} — {fps:.1f} frames/s"
                        )
                        self._frames = 0
                        self._t0 = time.time()

            except serial.SerialException as e:
                self.error.emit(f"Serial error: {e}")
                break

        if self._ser and self._ser.is_open:
            self._ser.close()

    def send_command(self, cmd: str):
        if self._ser and self._ser.is_open:
            try:
                self._ser.write((cmd + '\n').encode())
            except serial.SerialException:
                pass

    def stop(self):
        self._active = False
        self.wait(2000)


# ── Measurement Calculator ────────────────────────────────────────────────────
def compute_measurements(volts: np.ndarray, sample_rate_hz: int) -> dict:
    if len(volts) < 4:
        return {}

    vmax = float(np.max(volts))
    vmin = float(np.min(volts))
    vpp  = vmax - vmin
    vmean = float(np.mean(volts))
    vrms  = float(np.sqrt(np.mean(volts ** 2)))

    # Frequency: count zero-crossings of AC-coupled signal
    freq = 0.0
    period = 0.0
    if vpp > 0.05:  # Only attempt if there's meaningful signal
        mid = vmean
        ac  = volts - mid
        # Rising zero-crossings
        crossings = np.where((ac[:-1] < 0) & (ac[1:] >= 0))[0]
        if len(crossings) >= 2:
            dt = (crossings[-1] - crossings[0]) / (len(crossings) - 1)
            if dt > 0:
                freq = sample_rate_hz / dt
                period = 1.0 / freq if freq > 0 else 0.0

    return {
        "Vmax":   vmax,
        "Vmin":   vmin,
        "Vpp":    vpp,
        "Vmean":  vmean,
        "Vrms":   vrms,
        "Freq":   freq,
        "Period": period,
    }


def format_freq(hz: float) -> str:
    if hz == 0:
        return "---"
    if hz >= 1e6:
        return f"{hz/1e6:.3f} MHz"
    if hz >= 1e3:
        return f"{hz/1e3:.2f} kHz"
    return f"{hz:.1f} Hz"


def format_period(s: float) -> str:
    if s == 0:
        return "---"
    if s >= 1:
        return f"{s*1000:.1f} ms"
    if s >= 1e-3:
        return f"{s*1e3:.3f} ms"
    if s >= 1e-6:
        return f"{s*1e6:.2f} µs"
    return f"{s*1e9:.1f} ns"


# ── Main Window ───────────────────────────────────────────────────────────────
class OscilloscopeWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ESP32 PC Oscilloscope")
        self.resize(1100, 700)
        self._worker   = None
        self._streaming = False
        self._last_rate = 1000000

        # Probe multiplier (1x or 10x)
        self._probe_mult = 1.0

        pg.setConfigOption('background', SCREEN_BG)
        pg.setConfigOption('foreground', '#c9d1d9')

        self._build_ui()
        self._apply_dark_theme()
        self._refresh_ports()

    # ── UI Construction ───────────────────────────────────────────────────────
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setSpacing(8)
        root.setContentsMargins(8, 8, 8, 8)

        # ── Left: plot area ──────────────────────────────────────────────────
        left = QVBoxLayout()

        # Status bar
        self._status_lbl = QLabel("Disconnected")
        self._status_lbl.setStyleSheet("color:#8b949e; font-size:11px;")
        left.addWidget(self._status_lbl)

        # PyQtGraph plot
        self._plot_widget = pg.PlotWidget()
        self._plot_widget.setMinimumWidth(600)
        self._plot_widget.showGrid(x=True, y=True, alpha=0.25)
        self._plot_widget.setLabel('left',   'Voltage', units='V')
        self._plot_widget.setLabel('bottom', 'Time',    units='s')
        self._plot_widget.setYRange(0, ADC_REF_V)
        self._plot_widget.setSizePolicy(
            QSizePolicy.Expanding, QSizePolicy.Expanding)

        # Main waveform curve
        pen = pg.mkPen(color=TRACE_COLOR, width=1.5)
        self._curve = self._plot_widget.plot(pen=pen)

        # Trigger level line
        self._trig_line = pg.InfiniteLine(
            angle=0, movable=True,
            pen=pg.mkPen(color=TRIGGER_COLOR, width=1, style=Qt.DashLine),
            label='Trig', labelOpts={'color': TRIGGER_COLOR}
        )
        self._trig_line.setValue(1.65)
        self._trig_line.sigPositionChanged.connect(self._on_trigger_dragged)
        self._plot_widget.addItem(self._trig_line)

        left.addWidget(self._plot_widget)

        # Measurements bar
        self._meas_frame = self._build_measurements_bar()
        left.addWidget(self._meas_frame)

        root.addLayout(left, stretch=4)

        # ── Right: controls panel ────────────────────────────────────────────
        right = QVBoxLayout()
        right.setSpacing(6)
        right.addWidget(self._build_connection_panel())
        right.addWidget(self._build_timebase_panel())
        right.addWidget(self._build_voltage_panel())
        right.addWidget(self._build_trigger_panel())
        right.addWidget(self._build_acquire_panel())
        right.addStretch()
        right.addWidget(self._build_export_panel())

        root.addLayout(right, stretch=1)

    def _build_connection_panel(self) -> QGroupBox:
        grp = QGroupBox("Connection")
        lay = QVBoxLayout(grp)

        row1 = QHBoxLayout()
        self._port_combo = QComboBox()
        self._port_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        row1.addWidget(QLabel("Port:"))
        row1.addWidget(self._port_combo)
        btn_refresh = QPushButton("⟳")
        btn_refresh.setFixedWidth(30)
        btn_refresh.clicked.connect(self._refresh_ports)
        row1.addWidget(btn_refresh)
        lay.addLayout(row1)

        row2 = QHBoxLayout()
        self._btn_connect = QPushButton("Connect")
        self._btn_connect.clicked.connect(self._toggle_connect)
        self._btn_stream  = QPushButton("▶ Start")
        self._btn_stream.clicked.connect(self._toggle_stream)
        self._btn_stream.setEnabled(False)
        row2.addWidget(self._btn_connect)
        row2.addWidget(self._btn_stream)
        lay.addLayout(row2)

        return grp

    def _build_timebase_panel(self) -> QGroupBox:
        grp = QGroupBox("Time Base")
        lay = QGridLayout(grp)

        lay.addWidget(QLabel("Sample Rate:"), 0, 0)
        self._rate_combo = QComboBox()
        for label in SAMPLE_RATES:
            self._rate_combo.addItem(label)
        self._rate_combo.currentIndexChanged.connect(self._on_rate_changed)
        lay.addWidget(self._rate_combo, 0, 1)

        lay.addWidget(QLabel("Samples:"), 1, 0)
        self._samples_combo = QComboBox()
        for s in SAMPLES_OPTIONS:
            self._samples_combo.addItem(str(s))
        self._samples_combo.setCurrentText("1000")
        self._samples_combo.currentIndexChanged.connect(self._on_samples_changed)
        lay.addWidget(self._samples_combo, 1, 1)

        return grp

    def _build_voltage_panel(self) -> QGroupBox:
        grp = QGroupBox("Voltage")
        lay = QGridLayout(grp)

        lay.addWidget(QLabel("V/div:"), 0, 0)
        self._vdiv_combo = QComboBox()
        for v in VDIV_OPTIONS:
            self._vdiv_combo.addItem(f"{v:.2f} V" if v < 1 else f"{v:.1f} V")
        self._vdiv_combo.setCurrentIndex(4)  # 1.0 V/div default
        self._vdiv_combo.currentIndexChanged.connect(self._update_y_axis)
        lay.addWidget(self._vdiv_combo, 0, 1)

        lay.addWidget(QLabel("Probe:"), 1, 0)
        self._probe_combo = QComboBox()
        self._probe_combo.addItems(["1×", "10×"])
        self._probe_combo.currentIndexChanged.connect(self._on_probe_changed)
        lay.addWidget(self._probe_combo, 1, 1)

        lay.addWidget(QLabel("Offset (V):"), 2, 0)
        self._offset_spin = QDoubleSpinBox()
        self._offset_spin.setRange(-3.3, 3.3)
        self._offset_spin.setSingleStep(0.1)
        self._offset_spin.setValue(0.0)
        lay.addWidget(self._offset_spin, 2, 1)

        return grp

    def _build_trigger_panel(self) -> QGroupBox:
        grp = QGroupBox("Trigger")
        lay = QGridLayout(grp)

        lay.addWidget(QLabel("Level (V):"), 0, 0)
        self._trig_spin = QDoubleSpinBox()
        self._trig_spin.setRange(0.0, 3.3)
        self._trig_spin.setSingleStep(0.05)
        self._trig_spin.setValue(1.65)
        self._trig_spin.valueChanged.connect(self._on_trigger_spin_changed)
        lay.addWidget(self._trig_spin, 0, 1)

        self._trig_enable = QCheckBox("Enable trigger")
        self._trig_enable.stateChanged.connect(self._on_trigger_enable_changed)
        lay.addWidget(self._trig_enable, 1, 0, 1, 2)

        return grp

    def _build_acquire_panel(self) -> QGroupBox:
        grp = QGroupBox("Acquire")
        lay = QVBoxLayout(grp)

        self._filter_check = QCheckBox("Mean filter")
        lay.addWidget(self._filter_check)

        self._freeze_check = QCheckBox("Freeze display")
        lay.addWidget(self._freeze_check)

        return grp

    def _build_export_panel(self) -> QGroupBox:
        grp = QGroupBox("Export")
        lay = QVBoxLayout(grp)

        btn_csv = QPushButton("Save CSV")
        btn_csv.clicked.connect(self._save_csv)
        lay.addWidget(btn_csv)

        btn_png = QPushButton("Save Screenshot")
        btn_png.clicked.connect(self._save_screenshot)
        lay.addWidget(btn_png)

        return grp

    def _build_measurements_bar(self) -> QFrame:
        frame = QFrame()
        frame.setFrameShape(QFrame.StyledPanel)
        frame.setStyleSheet(f"background:{SCREEN_BG}; border:1px solid {GRID_COLOR};")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(8, 4, 8, 4)

        self._meas_labels = {}
        fields = [
            ("Vmax", "V"),  ("Vmin", "V"), ("Vpp", "V"),
            ("Vmean", "V"), ("Vrms", "V"), ("Freq", ""),("Period", ""),
        ]
        for name, unit in fields:
            lbl = QLabel(f"{name}: ---")
            lbl.setStyleSheet(f"color:{MEASURE_COLOR}; font-family:monospace; font-size:12px;")
            lay.addWidget(lbl)
            if name != fields[-1][0]:
                sep = QLabel("│")
                sep.setStyleSheet(f"color:{GRID_COLOR};")
                lay.addWidget(sep)
            self._meas_labels[name] = lbl

        lay.addStretch()
        return frame

    # ── Event Handlers ────────────────────────────────────────────────────────
    def _refresh_ports(self):
        self._port_combo.clear()
        ports = serial.tools.list_ports.comports()
        for p in ports:
            self._port_combo.addItem(p.device)
        if not ports:
            self._port_combo.addItem("No ports found")

    def _toggle_connect(self):
        if self._worker and self._worker.isRunning():
            self._disconnect()
        else:
            self._connect()

    def _connect(self):
        port = self._port_combo.currentText()
        if not port or port == "No ports found":
            return

        self._worker = SerialWorker(port)
        self._worker.frame_ready.connect(self._on_frame)
        self._worker.status_update.connect(self._status_lbl.setText)
        self._worker.error.connect(self._on_serial_error)
        self._worker.start()

        self._btn_connect.setText("Disconnect")
        self._btn_stream.setEnabled(True)

    def _disconnect(self):
        if self._worker:
            if self._streaming:
                self._worker.send_command("X")
            self._streaming = False
            self._worker.stop()
            self._worker = None

        self._btn_connect.setText("Connect")
        self._btn_stream.setText("▶ Start")
        self._btn_stream.setEnabled(False)
        self._status_lbl.setText("Disconnected")

    def _toggle_stream(self):
        if not self._worker:
            return
        if self._streaming:
            self._worker.send_command("X")
            self._streaming = False
            self._btn_stream.setText("▶ Start")
        else:
            # Send current settings before starting
            self._on_rate_changed()
            self._on_samples_changed()
            self._worker.send_command("S")
            self._streaming = True
            self._btn_stream.setText("⏹ Stop")

    def _on_rate_changed(self):
        if not self._worker:
            return
        label = self._rate_combo.currentText()
        rate  = SAMPLE_RATES.get(label, 1000000)
        self._worker.send_command(f"R:{rate}")

    def _on_samples_changed(self):
        if not self._worker:
            return
        n = int(self._samples_combo.currentText())
        self._worker.send_command(f"N:{n}")

    def _on_probe_changed(self, idx):
        self._probe_mult = 10.0 if idx == 1 else 1.0
        self._update_y_axis()

    def _on_trigger_spin_changed(self, value):
        self._trig_line.setValue(value)
        self._send_trigger(value)

    def _on_trigger_dragged(self, line):
        v = float(line.value())
        v = max(0.0, min(3.3, v))
        self._trig_spin.blockSignals(True)
        self._trig_spin.setValue(round(v, 3))
        self._trig_spin.blockSignals(False)
        self._send_trigger(v)

    def _on_trigger_enable_changed(self, state):
        enabled = state == Qt.Checked
        self._trig_line.setVisible(enabled)
        if not enabled:
            self._send_trigger(0)  # 0 = free-run
        else:
            self._send_trigger(self._trig_spin.value())

    def _send_trigger(self, volts: float):
        if self._worker:
            mv = int(volts * 1000)
            self._worker.send_command(f"T:{mv}")

    def _update_y_axis(self):
        vdiv = VDIV_OPTIONS[self._vdiv_combo.currentIndex()] * self._probe_mult
        # 8 divisions centred on ADC_REF_V / 2
        half = vdiv * 4
        centre = (ADC_REF_V / 2) * self._probe_mult
        self._plot_widget.setYRange(centre - half, centre + half)

    def _on_serial_error(self, msg: str):
        self._status_lbl.setText(f"⚠ {msg}")
        self._disconnect()

    # ── Frame Handler ─────────────────────────────────────────────────────────
    def _on_frame(self, samples: np.ndarray, rate_hz: int):
        if self._freeze_check.isChecked():
            return

        self._last_rate = rate_hz

        # Convert to volts, apply probe multiplier
        volts = (samples.astype(np.float32) / ADC_MAX) * ADC_REF_V * self._probe_mult

        # Apply mean filter if enabled
        if self._filter_check.isChecked() and len(volts) >= 5:
            kernel = np.ones(5) / 5
            volts = np.convolve(volts, kernel, mode='same')

        # Apply voltage offset
        volts = volts + self._offset_spin.value()

        # Build time axis
        dt = 1.0 / rate_hz if rate_hz > 0 else 1e-6
        t  = np.arange(len(volts)) * dt

        self._curve.setData(t, volts)

        # Measurements
        m = compute_measurements(volts, rate_hz)
        if m:
            self._meas_labels["Vmax"].setText(f"Vmax: {m['Vmax']:+.3f}V")
            self._meas_labels["Vmin"].setText(f"Vmin: {m['Vmin']:+.3f}V")
            self._meas_labels["Vpp"].setText( f"Vpp:  {m['Vpp']:.3f}V")
            self._meas_labels["Vmean"].setText(f"Vmean:{m['Vmean']:+.3f}V")
            self._meas_labels["Vrms"].setText( f"Vrms: {m['Vrms']:.3f}V")
            self._meas_labels["Freq"].setText( f"Freq: {format_freq(m['Freq'])}")
            self._meas_labels["Period"].setText(f"T: {format_period(m['Period'])}")

    # ── Export ────────────────────────────────────────────────────────────────
    def _save_csv(self):
        from PyQt5.QtWidgets import QFileDialog
        import csv, os

        path, _ = QFileDialog.getSaveFileName(
            self, "Save CSV", "capture.csv", "CSV Files (*.csv)")
        if not path:
            return

        # Get current plot data
        xdata = self._curve.xData
        ydata = self._curve.yData
        if xdata is None or ydata is None:
            return

        with open(path, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(["Time (s)", "Voltage (V)"])
            for x, y in zip(xdata, ydata):
                w.writerow([f"{x:.9f}", f"{y:.6f}"])

        self._status_lbl.setText(f"Saved: {os.path.basename(path)}")

    def _save_screenshot(self):
        from PyQt5.QtWidgets import QFileDialog

        path, _ = QFileDialog.getSaveFileName(
            self, "Save Screenshot", "screenshot.png", "PNG (*.png)")
        if not path:
            return

        exporter = pg.exporters.ImageExporter(self._plot_widget.plotItem)
        exporter.export(path)
        self._status_lbl.setText(f"Screenshot saved: {path}")

    # ── Dark Theme ────────────────────────────────────────────────────────────
    def _apply_dark_theme(self):
        self.setStyleSheet("""
            QMainWindow, QWidget {
                background-color: #161b22;
                color: #c9d1d9;
                font-family: "Segoe UI", "Helvetica Neue", Arial, sans-serif;
                font-size: 12px;
            }
            QGroupBox {
                border: 1px solid #30363d;
                border-radius: 6px;
                margin-top: 8px;
                padding: 8px;
                font-weight: bold;
                color: #8b949e;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 8px;
                padding: 0 4px;
            }
            QPushButton {
                background-color: #21262d;
                border: 1px solid #30363d;
                border-radius: 4px;
                padding: 4px 10px;
                color: #c9d1d9;
            }
            QPushButton:hover {
                background-color: #30363d;
                border-color: #58a6ff;
            }
            QPushButton:pressed {
                background-color: #388bfd20;
            }
            QComboBox, QDoubleSpinBox, QSpinBox {
                background-color: #21262d;
                border: 1px solid #30363d;
                border-radius: 4px;
                padding: 2px 6px;
                color: #c9d1d9;
            }
            QComboBox::drop-down { border: none; }
            QCheckBox::indicator {
                width: 14px; height: 14px;
                border: 1px solid #30363d;
                border-radius: 3px;
                background: #21262d;
            }
            QCheckBox::indicator:checked {
                background: #238636;
                border-color: #2ea043;
            }
        """)

    def closeEvent(self, event):
        self._disconnect()
        event.accept()


# ── Entry Point ───────────────────────────────────────────────────────────────
def main():
    app = QApplication(sys.argv)
    app.setApplicationName("ESP32 Oscilloscope")
    win = OscilloscopeWindow()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
