"""Rolling plot for one foot: accelerometer / gyroscope (RAW16), or total load (HYBRID)."""
from __future__ import annotations

import numpy as np
import pyqtgraph as pg

_COLORS = ((230, 80, 80), (80, 200, 100), (90, 140, 240))


class ImuPlot(pg.PlotWidget):
    def __init__(self, side: str, window_s: float = 5.0, rate_hz: int = 250, parent=None):
        super().__init__(parent)
        self.side = side
        self.window_s = window_s
        self.show_gyro = False
        n = int(window_s * rate_hz)
        self._t = np.full(n, np.nan)
        self._acc = np.full((n, 3), np.nan)
        self._gyr = np.full((n, 3), np.nan)
        self._i = 0
        self.view = "imu"  # "imu" | "load"; follows the kind of data received
        self.dirty = False
        self.setBackground(None)
        self.showGrid(x=True, y=True, alpha=0.2)
        self.addLegend(offset=(5, 5))
        self._curves = [self.plot(pen=pg.mkPen(c, width=1.5), name=a) for c, a in zip(_COLORS, "xyz")]
        self.setLabel("bottom", "s")
        self._update_labels()

    def set_gyro(self, on: bool) -> None:
        self.show_gyro = on
        self._update_labels()
        self.dirty = True

    def _update_labels(self) -> None:
        if self.view == "load":
            self.setLabel("left", "Σ capacitance")
            self.setTitle(f"{self.side.title()} load (HYBRID)", color="#777", size="10pt")
        else:
            self.setLabel("left", "gyro (dps)" if self.show_gyro else "accel (g)")
            self.setTitle(f"{self.side.title()} IMU", color="#777", size="10pt")
        self.plotItem.legend.setVisible(self.view == "imu")

    def _set_view(self, view: str) -> None:
        self.view = view
        self.clear_data()
        self._update_labels()

    def append_load(self, t: float, capa_sum: float) -> None:
        """HYBRID: the insole's sum of capacitances, a proxy for total load (unitless)."""
        if self.view != "load":
            self._set_view("load")
        i = self._i % len(self._t)
        self._t[i] = t
        self._acc[i, 0] = capa_sum
        self._i += 1
        self.dirty = True

    def append(self, t: float, accel, gyro) -> None:
        if self.view != "imu":
            self._set_view("imu")
        i = self._i % len(self._t)
        self._t[i] = t
        self._acc[i] = accel
        self._gyr[i] = gyro
        self._i += 1
        self.dirty = True

    def clear_data(self) -> None:
        self._t[:] = np.nan
        self._i = 0
        self.dirty = True

    def refresh(self) -> None:
        if not self.dirty:
            return
        self.dirty = False
        n = len(self._t)
        idx = np.arange(self._i - min(self._i, n), self._i) % n
        if len(idx) == 0:
            for c in self._curves:
                c.setData([], [])
            return
        t = self._t[idx]
        t = t - t[-1]
        data = self._gyr[idx] if self.show_gyro and self.view == "imu" else self._acc[idx]
        for k, c in enumerate(self._curves):
            if self.view == "load" and k:
                c.setData([], [])
            else:
                c.setData(t, data[:, k])
        self.setXRange(-self.window_s, 0, padding=0)
