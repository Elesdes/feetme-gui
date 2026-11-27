"""18-cell pressure map for one foot, drawn as a heat field inside an insole outline."""
from __future__ import annotations

import time

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QPolygonF
from PyQt6.QtWidgets import QApplication

#: kg/cm2 colour range; the FeetMe app's colour bar spans 0-7.
PRESSURE_RANGE = (0.0, 7.0)
#: Without a new sample for this long the map is greyed out instead of showing old values.
STALE_S = 0.5
#: Inverse-distance interpolation (exact at each cell), faded to zero beyond REACH from the
#: nearest cell over FADE; PIXEL is the grid step. All in 0.01 mm.
REACH, FADE, PIXEL = 1500.0, 700.0, 100.0
_STALE_RGBA = (128, 128, 128, 110)

#: One-hue sequential ramp (blue 100 -> 700), light = low on a light surface.
_BLUE = ["#cde2fb", "#b7d3f6", "#9ec5f4", "#86b6ef", "#6da7ec", "#5598e7", "#3987e5",
         "#2a78d6", "#256abf", "#1c5cab", "#184f95", "#104281", "#0d366b"]


def _cmap() -> pg.ColorMap:
    """Low values recede toward the surface: light-to-dark on a light theme, reversed on a dark one."""
    app = QApplication.instance()
    dark = app is not None and app.palette().window().color().lightness() < 128
    steps = _BLUE[::-1] if dark else _BLUE
    return pg.ColorMap(np.linspace(0, 1, len(steps)), steps)


def _smooth_closed(points, per_segment: int = 16) -> np.ndarray:
    """Periodic Catmull-Rom curve through the control points."""
    p = np.asarray(points, float)
    t = np.linspace(0, 1, per_segment, endpoint=False)[:, None]
    out = []
    for i in range(len(p)):
        p0, p1, p2, p3 = p[i - 1], p[i], p[(i + 1) % len(p)], p[(i + 2) % len(p)]
        out.append(0.5 * (2 * p1 + (p2 - p0) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t**2
                          + (3 * p1 - p0 - 3 * p2 + p3) * t**3))
    return np.vstack(out)


#: Generic right insole, top view, 0.01 mm, heel at y=0, big toe on the medial (-x) side.
_GENERIC_OUTLINE = _smooth_closed([
    (0, 0), (2600, 500), (3500, 3500), (3700, 9000), (4300, 15000), (4800, 19500),
    (4300, 23000), (2600, 26300), (300, 28700), (-2200, 28900), (-4100, 26800),
    (-4900, 23000), (-4600, 19000), (-2900, 14000), (-2700, 9000), (-3400, 4000), (-2500, 700),
])

# shortcut: the 18 cell positions without an APK are a plausible guess (only "cells 14-17 are
# heel" is known); pass --apk for the real layout.
_GENERIC_CELLS = np.array([
    (-2200, 26000), (900, 25500),                                   # toes
    (-3300, 22300), (-1100, 22600), (1100, 22300), (3100, 21300),   # metatarsal heads
    (-3100, 18800), (-1000, 19000), (1200, 18800), (3400, 18200),   # forefoot
    (1300, 15000), (3200, 14800), (1200, 11000), (2900, 10800),     # lateral midfoot
    (-1400, 5300), (1400, 5300), (-1300, 2600), (1300, 2600),       # heel
], float)


def _inside(poly: np.ndarray, pts: np.ndarray) -> np.ndarray:
    q = QPolygonF([QPointF(float(x), float(y)) for x, y in poly])
    return np.array([q.containsPoint(QPointF(float(x), float(y)), Qt.FillRule.OddEvenFill) for x, y in pts])


class PressureMap(pg.PlotWidget):
    """Shows calibrated pressure (DYNAMIC) or tared raw counts (RAW16) as a field over the insole.

    HYBRID has no per-cell values: the insole is greyed and the title shows load and CoP-y.
    Hovering a cell dot shows its index and value.
    """

    def __init__(self, side: str, parent=None):
        super().__init__(parent)
        self.side = side
        self.setBackground(None)
        self.setAspectLocked(True)
        self.hideAxis("left")
        self.hideAxis("bottom")
        self.setMouseEnabled(False, False)
        self.setMenuEnabled(False)
        self.cmap = _cmap()
        self._image = pg.ImageItem()
        self.addItem(self._image)
        self._outline = pg.PlotCurveItem(pen=pg.mkPen((140, 140, 140), width=2))
        self.addItem(self._outline)
        self._dots = pg.ScatterPlotItem(size=8, pen=pg.mkPen((255, 255, 255, 200), width=1.5),
                                        brush=pg.mkBrush(90, 90, 90, 160), hoverable=True,
                                        hoverSize=12, tip=self._tip)
        self.addItem(self._dots)
        self._values = np.zeros(18)
        self._baseline: np.ndarray | None = None
        self._baseline_acc: list[np.ndarray] = []
        self._raw_scale = 50.0
        self.kind: str | None = None  # "pressure" | "raw_pressure" | "hybrid"
        self._hybrid = (0, 0)  # (capa sum, CoP-y)
        self._last_sample = 0.0
        self._stale = False
        self.dirty = False
        self.has_layout = False
        self.set_layout(None, None)

    # -- layout

    def set_layout(self, cells, outline) -> None:
        """Layout cells are drawn as given for the right foot and mirrored for the left.

        The mirroring is a display choice; which foot the APK layout describes is unverified.
        """
        self.has_layout = cells is not None
        sign = np.array([-1.0 if self.side == "left" else 1.0, 1.0])
        pts = (np.array(cells, float) if cells is not None else _GENERIC_CELLS.copy()) * sign
        poly = (np.array(outline, float) if outline is not None else _GENERIC_OUTLINE) * sign
        self._pos = pts
        closed = np.vstack([poly, poly[:1]])
        self._outline.setData(closed[:, 0], closed[:, 1])
        self._dots.setData(pos=pts, data=np.arange(len(pts)))

        # pixel grid over the insole; weights are fixed per layout so a frame is one matrix product
        (x0, y0), (x1, y1) = poly.min(0) - PIXEL, poly.max(0) + PIXEL
        xs, ys = np.arange(x0, x1, PIXEL), np.arange(y0, y1, PIXEL)
        gx, gy = np.meshgrid(xs, ys, indexing="ij")
        grid = np.column_stack([gx.ravel(), gy.ravel()])
        d2 = ((grid[:, None, :] - pts[None, :, :]) ** 2).sum(-1)
        w = 1.0 / (d2 + 1.0)  # IDW, power 2
        fade = np.exp(-np.maximum(np.sqrt(d2.min(1)) - REACH, 0) ** 2 / (2 * FADE**2))
        self._weights = w / w.sum(1, keepdims=True) * fade[:, None]
        self._mask = _inside(poly, grid)
        self._shape = gx.shape
        self._rect = QRectF(x0, y0, len(xs) * PIXEL, len(ys) * PIXEL)
        self.dirty = True
        self.refresh()

    def _tip(self, x, y, data) -> str:
        unit = "Δcounts" if self.kind == "raw_pressure" else "kg/cm²"
        v = self._values[int(data)] if self.kind in ("pressure", "raw_pressure") else None
        return f"cell {int(data)}" + (f": {v:.2f} {unit}" if v is not None else "")

    # -- data

    def tare(self) -> None:
        self._baseline, self._baseline_acc = None, []
        self._raw_scale = 50.0

    def set_pressure(self, pressures) -> None:
        self.kind = "pressure"
        self._last_sample = time.monotonic()
        self._values = np.asarray(pressures, float)
        self.dirty = True

    def set_raw(self, counts) -> None:
        if self.kind != "raw_pressure":
            self.tare()
        self.kind = "raw_pressure"
        self._last_sample = time.monotonic()
        c = np.asarray(counts, float)
        if self._baseline is None:  # average the first 20 samples as the unloaded baseline
            self._baseline_acc.append(c)
            if len(self._baseline_acc) >= 20:
                self._baseline = np.mean(self._baseline_acc, axis=0)
            return
        self._values = np.abs(c - self._baseline)
        self._raw_scale = max(self._raw_scale * 0.999, float(self._values.max()), 50.0)
        self.dirty = True

    def set_hybrid(self, capa_sum: int, cop_y: int) -> None:
        self.kind = "hybrid"
        self._last_sample = time.monotonic()
        self._values = np.zeros(18)
        self._hybrid = (capa_sum, cop_y)
        self.dirty = True

    def clear_data(self) -> None:
        self._values = np.zeros(18)
        self.kind = None
        self.dirty = True

    def field(self) -> np.ndarray:
        """Colour-scale position (0-1) of every pixel, before masking to the insole."""
        lo, hi = (0.0, self._raw_scale) if self.kind == "raw_pressure" else PRESSURE_RANGE
        return np.clip((self._weights @ self._values - lo) / (hi - lo), 0, 1)

    def refresh(self) -> None:
        age = time.monotonic() - self._last_sample
        stale = self.kind is not None and age > STALE_S
        if stale or stale != self._stale:
            self.dirty = True  # keep the "no data for N s" title ticking
        self._stale = stale
        if not self.dirty:
            return
        self.dirty = False
        if stale or self.kind == "hybrid":
            rgba = np.tile(np.array(_STALE_RGBA, np.uint8), (len(self._mask), 1))
        else:
            rgba = self.cmap.map(self.field(), mode="byte")
        rgba[~self._mask, 3] = 0
        self._image.setImage(rgba.reshape(*self._shape, 4), autoLevels=False)
        self._image.setRect(self._rect)  # pyqtgraph ignores setRect until an image is set

        unit = "Δcounts" if self.kind == "raw_pressure" else "kg/cm²"
        peak = float(self._values.max()) if self.kind else 0.0
        note = "" if self.has_layout else "  (approx. cell positions: use --apk)"
        if stale:
            why = ("DYNAMIC streams only while loaded" if self.kind == "pressure"
                   else "check the Rate column: link starved?")
            self.setTitle(f"{self.side.title()} — no new data for {age:.1f} s ({why}){note}",
                          color="#d55", size="10pt")
        elif self.kind is None:
            self.setTitle(f"{self.side.title()} — no data{note}", color="#777", size="10pt")
        elif self.kind == "hybrid":
            load, cop = self._hybrid
            self.setTitle(f"{self.side.title()} — HYBRID: load {load} · CoP-y {cop} (no per-cell map)",
                          color="#777", size="10pt")
        else:
            self.setTitle(f"{self.side.title()} — peak {peak:.2f} {unit}{note}", color="#777", size="10pt")


class ColorBar(pg.GraphicsLayoutWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setBackground(None)
        self.setFixedHeight(46)
        img = pg.ImageItem(np.linspace(0, 1, 256)[:, None])
        img.setLookupTable(_cmap().getLookupTable(nPts=256))
        vb = self.addViewBox(lockAspect=False, enableMouse=False)
        vb.addItem(img)
        vb.setRange(xRange=(0, 256), yRange=(0, 1), padding=0)
        self.label = pg.LabelItem("0 → 7 kg/cm² (DYNAMIC)  |  auto-scaled Δcounts (RAW16)", color="#777", size="8pt")
        self.nextRow()
        self.addItem(self.label)
        self.ci.layout.setContentsMargins(4, 2, 4, 2)
