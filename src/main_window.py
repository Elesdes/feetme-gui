"""Main window. All insole access goes through the in-process Backend (feetme library)."""
from __future__ import annotations

import json
import time

from PyQt6.QtCore import QSettings, Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .backend import Backend
from .widgets import ColorBar, ImuPlot, PressureMap

MODES = ["raw16", "dynamic", "hybrid", "metric", "idle"]
#: One-line summary (under the Mode box) and full description (tooltip / info button).
MODE_INFO = {
    "raw16": ("All 18 cells (raw counts) + IMU, fast. Best for one insole.",
              "RAW16 — raw capacitance of all 18 cells (~110 Hz) and the IMU, accelerometer + "
              "gyroscope (~146 Hz).\nShows: the full pressure map (counts relative to a tare, not "
              "kg/cm²) and the accel/gyro plot.\nHeavy on Bluetooth (~370 packets/s): with two "
              "insoles on one adapter the first one connected starves. Use it for one insole, or "
              "for two on separate adapters."),
    "dynamic": ("18 cells in kg/cm², only while the foot is loaded.",
                "DYNAMIC — calibrated pressure in kg/cm² for the 18 cells (~111 Hz) plus stride "
                "events computed on the insole.\nSends nothing while the foot is unloaded, and "
                "no IMU.\nToo heavy for two insoles on one adapter once loaded."),
    "hybrid": ("Total load + centre of pressure, light. Works for two insoles.",
               "HYBRID — about 49 frames/s: total load (sum of capacitances, unitless), centre "
               "of pressure along the foot (CoP-y), 3D position from the insole's own algorithm, "
               "and toe-off / stance flags.\nNo per-cell map and no raw IMU.\nLight enough for "
               "two insoles on one adapter, so it is used automatically when both feet share one."),
    "metric": ("One summary per stride, computed on the insole. Lightest.",
               "METRIC — the insole detects strides itself and sends one summary per stride: "
               "duration, stance, length, cadence and a per-cell summary (Strides table).\n"
               "Nothing is sent while standing still.\nThe insole's default mode: insoles are "
               "put back in METRIC when disconnected."),
    "idle": ("Connected, no streaming. Saves battery.",
             "IDLE — the link stays open but nothing is streamed. Status queries (Fetch status, "
             "Sync RTC) still work."),
}
#: Modes too heavy for two insoles on one Bluetooth adapter, and the mode used instead.
HEAVY_MODES = {"raw16", "dynamic"}
BILATERAL_MODE = "hybrid"
SIDES = ("left", "right")
MAX_STRIDES = 300
#: RAW16 delivers ~110 paired pressure samples/s per insole; far below means the BLE link
#: is starved (seen on one adapter with two insoles: the first-connected link gets one
#: packet per connection event).
RAW16_PRESSURE_HZ = 110
STARVED_FRACTION = 0.5


def _btn(text: str, slot, tip: str = "") -> QPushButton:
    b = QPushButton(text)
    b.clicked.connect(slot)
    b.setToolTip(tip)
    return b


def _info(parent: QWidget, title: str, text: str) -> QToolButton:
    """Small (i) button: hover for the text, click to show it in a dialog."""
    b = QToolButton(parent)
    b.setIcon(parent.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxInformation))
    b.setAutoRaise(True)
    b.setToolTip(text)
    b.clicked.connect(lambda: QMessageBox.information(parent, title, text))
    return b


MODES_HELP = "\n\n".join(full for _short, full in MODE_INFO.values())
INSOLES_HELP = (
    "Tick the insoles to work with: at most one left and one right. Connect, Disconnect, "
    "Fetch status and Sync RTC act on the ticked insoles.\n\n"
    "Auto-pair scans and connects the first left + right of the same shoe size and ticks them. "
    "With \"Auto-pair on launch\" it runs when the GUI starts.\n\n"
    "Two insoles on one Bluetooth adapter cannot both stream RAW16 or DYNAMIC: the adapter "
    "gives the first-connected insole too few packets. When a second insole joins on the same "
    "adapter, both are switched to HYBRID. When you are back to one insole, the GUI offers to "
    "return to RAW16. You can still pick any mode by hand with \"Apply to all\".\n\n"
    "Rate (Hz) shows records per second; it turns red when pressure arrives far too slowly.")
ADAPTER_HELP = (
    "Bluetooth controller used for the next Connect. \"auto\" is the system "
    "default.\n\nWith a second USB Bluetooth dongle, connect each insole on its own adapter: "
    "they no longer share bandwidth and both can stream RAW16.")


#: Table columns; COL_CHECK holds the selection checkbox.
COLUMNS = ["", "#", "Side", "Size", "Batt.", "Mode", "Rate (Hz)", "State"]
COL_CHECK, COL_MODE, COL_RATE = 0, 5, 6


class MainWindow(QMainWindow):
    def __init__(self, backend: Backend, auto_pair: bool | None = None):
        """`auto_pair` False skips the launch-time pairing once; None uses the saved setting."""
        super().__init__()
        self.settings = QSettings("feetme", "gui")
        self.setWindowTitle("FeetMe GUI")
        self.resize(1400, 900)
        self.backend = backend
        backend.error.connect(self.log_error)
        backend.records.connect(self.on_records)
        backend.stats.connect(self.on_stats)
        backend.status.connect(self.on_status)

        self.scanned: dict[str, dict] = {}  # address -> /devices entry
        self.connected: dict[str, dict] = {}  # address -> /insoles entry
        self.rates: dict[str, dict[str, float]] = {}
        self.layouts_requested: set[tuple[str, int]] = set()
        self.recording = False
        self.starved: set[str] = set()
        self.checked: dict[str, str] = {}  # side -> address; at most one left and one right
        self.adapters: list[str] = []
        self._links: dict[str, str | None] = {}  # address -> side at the previous /insoles poll
        self._mode_prompt: QMessageBox | None = None
        saved = self.settings.value("auto_pair_on_launch", True, type=bool)
        self._auto_pair_pending = saved if auto_pair is None else (saved and auto_pair)

        self._build_ui()
        self.auto_pair_check.setChecked(saved)
        self.poll_timer = QTimer(self, interval=2000)
        self.poll_timer.timeout.connect(self.refresh_state)
        self.render_timer = QTimer(self, interval=33)
        self.render_timer.timeout.connect(self.render)
        self.render_timer.start()
        self.start()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        left = QWidget()
        left.setMaximumWidth(520)
        lv = QVBoxLayout(left)

        g = QGroupBox("Insoles")
        gv = QVBoxLayout(g)
        head = QHBoxLayout()
        head.addWidget(QLabel("Tick one left and one right"))
        head.addStretch()
        head.addWidget(_info(self, "Insoles", INSOLES_HELP))
        gv.addLayout(head)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemChanged.connect(self._on_item_changed)
        gv.addWidget(self.table)
        row = QHBoxLayout()
        self.scan_btn = _btn("Scan", self.scan, "Scan for insoles (5 s)")
        row.addWidget(self.scan_btn)
        self.pair_btn = _btn("Auto-pair", self.auto_pair,
                             "Scan and connect the first left + right of the same size, then tick them")
        row.addWidget(self.pair_btn)
        row.addWidget(_btn("Connect", self.connect_selected, "Connect the ticked insoles"))
        row.addWidget(_btn("Disconnect", self.disconnect_selected, "Disconnect the ticked insoles"))
        gv.addLayout(row)
        self.auto_pair_check = QCheckBox("Auto-pair on launch")
        self.auto_pair_check.setToolTip("When the GUI starts, connect the first left/right pair of the same size")
        self.auto_pair_check.toggled.connect(lambda on: self.settings.setValue("auto_pair_on_launch", on))
        gv.addWidget(self.auto_pair_check)
        lv.addWidget(g)

        g = QGroupBox("Streaming")
        gl = QGridLayout(g)
        self.mode_combo = QComboBox()
        for i, m in enumerate(MODES):
            self.mode_combo.addItem(m)
            self.mode_combo.setItemData(i, MODE_INFO[m][1], Qt.ItemDataRole.ToolTipRole)
        self.mode_help = QLabel()
        self.mode_help.setWordWrap(True)
        self.mode_help.setStyleSheet("color: #888")
        self.mode_combo.currentTextChanged.connect(self._on_mode_combo)
        self.mode_combo.setCurrentText("raw16")
        self._on_mode_combo("raw16")
        gl.addWidget(QLabel("Mode"), 0, 0)
        gl.addWidget(self.mode_combo, 0, 1)
        gl.addWidget(_btn("Apply to all", self.apply_mode, "Switch every connected insole to this mode"), 0, 2)
        gl.addWidget(_info(self, "Streaming modes", MODES_HELP), 0, 3)
        gl.addWidget(self.mode_help, 1, 0, 1, 4)
        gl.addWidget(_btn("Tare", self.tare, "Reset the RAW16 baseline (insoles unloaded)"), 2, 2)
        self.adapter_combo = QComboBox()
        self.adapter_combo.addItem("auto")
        self.adapter_combo.setToolTip(ADAPTER_HELP)
        gl.addWidget(QLabel("Adapter"), 3, 0)
        gl.addWidget(self.adapter_combo, 3, 1)
        gl.addWidget(_info(self, "Bluetooth adapter", ADAPTER_HELP), 3, 3)
        self.gyro_check = QCheckBox("Plot gyroscope")
        self.gyro_check.setToolTip("RAW16: plot the gyroscope instead of the accelerometer")
        self.gyro_check.toggled.connect(lambda on: [p.set_gyro(on) for p in self.imu.values()])
        gl.addWidget(self.gyro_check, 2, 0, 1, 2)
        lv.addWidget(g)

        g = QGroupBox("Recording (CSV)")
        gl = QGridLayout(g)
        self.label_edit = QLineEdit()
        self.label_edit.setPlaceholderText("label, e.g. subject01_walk")
        gl.addWidget(self.label_edit, 0, 0)
        self.record_btn = _btn("● Record", self.toggle_recording)
        gl.addWidget(self.record_btn, 0, 1)
        self.record_status = QLabel("idle")
        self.record_status.setWordWrap(True)
        gl.addWidget(self.record_status, 1, 0, 1, 2)
        lv.addWidget(g)

        g = QGroupBox("Details")
        gv = QVBoxLayout(g)
        self.details = QPlainTextEdit(readOnly=True)
        self.details.setMaximumBlockCount(400)
        gv.addWidget(self.details)
        row = QHBoxLayout()
        row.addWidget(_btn("Fetch status", self.fetch_status, "Query RTC, IMU config, flash, offsets..."))
        row.addWidget(_btn("Sync RTC", self.sync_rtc, "Write this computer's time into the insole clock"))
        gv.addLayout(row)
        lv.addWidget(g, 2)

        g = QGroupBox("Log")
        gv = QVBoxLayout(g)
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(500)
        gv.addWidget(self.log)
        lv.addWidget(g, 1)

        right = QSplitter(Qt.Orientation.Vertical)
        maps = QWidget()
        mg = QGridLayout(maps)
        self.maps = {s: PressureMap(s) for s in SIDES}
        self.imu = {s: ImuPlot(s) for s in SIDES}
        mg.addWidget(self.maps["left"], 0, 0)
        mg.addWidget(self.maps["right"], 0, 1)
        mg.addWidget(ColorBar(), 1, 0, 1, 2)
        right.addWidget(maps)
        imus = QWidget()
        ig = QHBoxLayout(imus)
        ig.addWidget(self.imu["left"])
        ig.addWidget(self.imu["right"])
        right.addWidget(imus)
        self.strides = QTableWidget(0, 8)
        self.strides.setHorizontalHeaderLabels(
            ["Side", "Mode", "Heel strike (s)", "Duration (ms)", "Stance %", "Cadence", "Length", "Flag"])
        self.strides.verticalHeader().setVisible(False)
        self.strides.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.strides.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        right.addWidget(self.strides)
        right.setSizes([480, 260, 160])

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([420, 980])
        self.setCentralWidget(split)
        self.statusBar().showMessage("Ready")

    # ------------------------------------------------------------------ startup

    def start(self) -> None:
        self._on_adapters(self.backend.adapters())
        self.log_info(f"layouts {'on' if self.backend.layout_available else 'off (pass --apk or set FEETME_APK)'}")
        self.refresh_state()
        self.poll_timer.start()
        if self._auto_pair_pending:  # once per launch
            self._auto_pair_pending = False
            self.auto_pair()

    def _on_mode_combo(self, mode: str) -> None:
        short, full = MODE_INFO.get(mode, ("", ""))
        self.mode_help.setText(short)
        self.mode_combo.setToolTip(full)

    def _on_adapters(self, names: list[str]) -> None:
        self.adapters = names
        current = self.adapter_combo.currentText()
        self.adapter_combo.clear()
        self.adapter_combo.addItems(["auto", *names])
        self.adapter_combo.setCurrentText(current if current in names else "auto")

    # ------------------------------------------------------------------ state polling

    def refresh_state(self) -> None:
        self.backend.insoles(self._on_insoles)
        self.backend.devices(self._on_devices)
        self.backend.recording_status(self._on_recording_status)

    def _on_insoles(self, items: list[dict]) -> None:
        self.connected = {i["address"]: i for i in items}
        for info in items:
            if info["size"] and info["side"]:
                self._request_layout(info["side"], info["size"])
        self._apply_link_policy()
        self.rebuild_table()

    # ------------------------------------------------------------------ two insoles, one adapter

    def _adapter_of(self, info: dict | None = None, adapter: str | None = None) -> str:
        """Controller name; None (system default) counts as the first adapter."""
        name = info.get("adapter") if info is not None else adapter
        return name or (self.adapters[0] if self.adapters else "default")

    def _sharing(self, addr: str) -> list[str]:
        """Connected insoles on the same adapter as `addr`, itself included."""
        a = self._adapter_of(self.connected[addr])
        return [x for x, i in self.connected.items() if self._adapter_of(i) == a]

    def _apply_link_policy(self) -> None:
        """React to insoles joining or leaving, not to every poll, so manual choices stick.

        A second insole joining an adapter: switch all on that adapter from RAW16/DYNAMIC to
        HYBRID. Back to one insole: offer to return to RAW16.
        """
        now, before = set(self.connected), set(self._links)
        gone = {self._links[a] for a in before - now}
        self._links = {a: i.get("side") for a, i in self.connected.items()}
        if now == before:
            return
        for side in gone & set(SIDES):  # don't leave a disconnected foot's last frame up
            self.maps[side].clear_data()
            self.imu[side].clear_data()
        done: set[str] = set()
        for addr in sorted(now - before):
            group = self._sharing(addr)
            if len(group) < 2 or addr in done:
                continue
            done.update(group)
            heavy = [a for a in group if self.connected[a].get("mode") in HEAVY_MODES]
            if heavy:
                old = self.connected[heavy[0]]["mode"].upper()
                self.log_info(f"two insoles on adapter {self._adapter_of(self.connected[addr])}: "
                              f"{old} cannot feed both, switching to {BILATERAL_MODE.upper()}")
                self.set_modes(heavy, BILATERAL_MODE)
        if len(before) >= 2 and len(now) == 1:
            self._offer_raw16(next(iter(now)))

    def _offer_raw16(self, addr: str) -> None:
        info = self.connected[addr]
        mode = info.get("mode") or "?"
        if mode == "raw16":
            return
        if self._mode_prompt is not None:
            self._mode_prompt.close()
        name = f"#{info.get('number')} {(info.get('side') or '?')[:1].upper()}"
        box = QMessageBox(QMessageBox.Icon.Question, "One insole left",
                          f"Only {name} is connected now.\n\nSwitch it from {mode.upper()} to RAW16 "
                          "(full pressure map + IMU)?",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setWindowModality(Qt.WindowModality.NonModal)  # streaming keeps updating behind it

        def answered(button) -> None:
            if box.standardButton(button) == QMessageBox.StandardButton.Yes and addr in self.connected:
                self.set_modes([addr], "raw16")
            self._mode_prompt = None

        box.buttonClicked.connect(answered)
        self._mode_prompt = box
        box.show()

    def set_modes(self, addrs: list[str], mode: str) -> None:
        """Switch insoles to `mode` and show it in the Mode box."""
        self.mode_combo.setCurrentText(mode)
        for addr in addrs:
            side = (self.connected.get(addr, {}).get("side") or "")
            if side in SIDES:
                self.maps[side].clear_data()
                self.imu[side].clear_data()
            if addr in self.connected:
                self.connected[addr]["mode"] = mode  # optimistic; the next poll confirms
            self.backend.set_mode(addr, mode,
                                  lambda info, a=addr: (self.log_info(f"{a} → {info['mode']}"), self.refresh_state()))

    def _on_devices(self, items: list[dict]) -> None:
        self.scanned = {d["address"]: d for d in items}
        self.rebuild_table()

    def _request_layout(self, side: str, size: int) -> None:
        if (side, size) in self.layouts_requested:
            return
        self.layouts_requested.add((side, size))

        def ok(layout: dict) -> None:
            self.maps[side].set_layout(layout["cells"], layout["outline"])
            self.log_info(f"layout {layout['size_range']} loaded for {side}")

        self.backend.layout(size, ok, on_error=lambda m: self.log_info(f"no sensor layout ({m})"))

    # ------------------------------------------------------------------ table

    def rebuild_table(self) -> None:
        self.table.blockSignals(True)  # programmatic check states must not look like clicks
        try:
            self._fill_table()
        finally:
            self.table.blockSignals(False)

    def _fill_table(self) -> None:
        checked = set(self.checked.values())
        addresses = sorted(set(self.scanned) | set(self.connected),
                           key=lambda a: (self._info(a).get("number") or 0, self._info(a).get("side") or ""))
        self.table.setRowCount(len(addresses))
        for r, addr in enumerate(addresses):
            info = self._info(addr)
            conn = self.connected.get(addr)
            battery = conn["battery"]["state_of_charge"] if conn and conn.get("battery") else info.get("battery")
            rates = self.rates.get(addr, {})
            rate = " · ".join(f"{k.replace('raw_pressure', 'raw').replace('pressure', 'p')} {v:.0f}"
                              for k, v in sorted(rates.items()) if k != "battery" and v)
            cells = ["", info.get("number"), (info.get("side") or "?").title(), info.get("size"),
                     f"{battery:.0f}%" if battery is not None else "", conn["mode"] if conn else "",
                     rate, "connected" if conn else "seen"]
            starved = addr in self.starved
            for c, v in enumerate(cells):
                item = QTableWidgetItem("" if v is None else str(v))
                item.setData(Qt.ItemDataRole.UserRole, addr)
                item.setToolTip(addr)
                if conn:
                    item.setForeground(QColor("#6d6"))
                if c == COL_CHECK:
                    if info.get("side") in SIDES:
                        item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                        item.setCheckState(Qt.CheckState.Checked if addr in checked else Qt.CheckState.Unchecked)
                        item.setToolTip("Tick to select (one left and one right at most)")
                    else:
                        item.setFlags(Qt.ItemFlag.NoItemFlags)
                if starved and c == COL_RATE:
                    item.setForeground(QColor("#e44"))
                    item.setToolTip("Bluetooth link starved: pressure arrives far below 110 Hz.\n"
                                    "On one adapter the insole connected first gets ~89 packets/s.\n"
                                    "Use a second adapter, or METRIC/HYBRID for both feet.")
                if c == COL_MODE and conn and conn.get("mode") in MODE_INFO:
                    item.setToolTip(MODE_INFO[conn["mode"]][1])
                self.table.setItem(r, c, item)

    def _info(self, addr: str) -> dict:
        if addr in self.connected:
            c = self.connected[addr]
            return {"number": c["number"], "side": c["side"], "size": c["size"]}
        d = self.scanned.get(addr, {})
        adv = d.get("advertisement", {})
        return {"number": adv.get("number"), "side": adv.get("side"), "size": adv.get("size"),
                "battery": adv.get("battery_percent")}

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != COL_CHECK:
            return
        addr = item.data(Qt.ItemDataRole.UserRole)
        side = self._info(addr).get("side")
        if item.checkState() == Qt.CheckState.Checked:
            previous = self.checked.get(side)
            if previous and previous != addr:
                self.log_info(f"only one {side} insole can be ticked: #{self._info(previous).get('number')} "
                              f"replaced by #{self._info(addr).get('number')}")
            self.checked[side] = addr
        elif self.checked.get(side) == addr:
            del self.checked[side]
        self.rebuild_table()
        self.update_details()

    def selected_addresses(self) -> list[str]:
        """Ticked insoles, left first; at most one per side."""
        known = set(self.scanned) | set(self.connected)
        return [self.checked[s] for s in SIDES if self.checked.get(s) in known]

    # ------------------------------------------------------------------ actions

    def scan(self) -> None:
        self.scan_btn.setEnabled(False)
        self.log_info("scanning…")

        def done(items: list[dict]) -> None:
            self.scan_btn.setEnabled(True)
            self.log_info(f"scan found {len(items)} insole(s)")
            self._on_devices(items)

        def fail(msg: str) -> None:
            self.scan_btn.setEnabled(True)
            self.log_error(msg)

        self.backend.scan(done, on_error=fail)

    def auto_pair(self) -> None:
        mode = self.mode_combo.currentText()
        if mode in HEAVY_MODES:  # both insoles end up on the default adapter
            self.log_info(f"auto-pair: {mode.upper()} cannot feed two insoles on one adapter, "
                          f"using {BILATERAL_MODE.upper()}")
            mode = BILATERAL_MODE
            self.mode_combo.setCurrentText(mode)
        self.pair_btn.setEnabled(False)
        self.log_info(f"auto-pair: looking for a left + right of the same size ({mode})…")

        def done(pair: dict) -> None:
            self.pair_btn.setEnabled(True)
            left, right = pair["left"], pair["right"]
            self.checked = {"left": left["address"], "right": right["address"]}
            self.log_info(f"paired #{left['number']} L + #{right['number']} R, size {left['size']}")
            self.connected.update({left["address"]: left, right["address"]: right})
            self.rebuild_table()
            self.update_details()
            self.refresh_state()

        def fail(msg: str) -> None:
            self.pair_btn.setEnabled(True)
            self.log_error(f"auto-pair failed: {msg} — use Scan, tick and Connect instead")
            self.refresh_state()

        self.backend.connect_pair(mode, done, on_error=fail)

    def connect_selected(self) -> None:
        targets = [a for a in self.selected_addresses() if a not in self.connected]
        if not targets:
            self.log_info("tick one or more insoles that are not connected")
        mode = self.mode_combo.currentText()
        adapter = self.adapter_combo.currentText()
        adapter = None if adapter == "auto" else adapter
        target = self._adapter_of(adapter=adapter)
        sharing = sum(self._adapter_of(i) == target for i in self.connected.values()) + len(targets)
        if mode in HEAVY_MODES and sharing >= 2:
            self.log_info(f"{sharing} insoles on adapter {target}: connecting in {BILATERAL_MODE.upper()} "
                          f"instead of {mode.upper()}")
            mode = BILATERAL_MODE
            self.mode_combo.setCurrentText(mode)
        for addr in targets:
            self.log_info(f"connecting {addr} in {mode}…")
            self.backend.connect(addr, mode, adapter,
                                 lambda info, a=addr: (self.log_info(f"{a} connected (fw {info['versions']['firmware']})"),
                                                       self.refresh_state()))

    def disconnect_selected(self) -> None:
        for addr in [a for a in self.selected_addresses() if a in self.connected]:
            self.backend.disconnect(addr, lambda r: (self.log_info(r), self.refresh_state()))

    def apply_mode(self) -> None:
        mode = self.mode_combo.currentText()
        for side in SIDES:
            self.maps[side].clear_data()
            self.imu[side].clear_data()
        addrs = list(self.connected)
        if mode in HEAVY_MODES and any(len(self._sharing(a)) >= 2 for a in addrs):
            self.log_info(f"note: {mode.upper()} on two insoles sharing one adapter will starve the first one")
        self.set_modes(addrs, mode)

    def tare(self) -> None:
        for m in self.maps.values():
            m.tare()
        self.log_info("tare: next 20 RAW16 samples become the baseline")

    def toggle_recording(self) -> None:
        if self.recording:
            self.backend.stop_recording(lambda s: (self.log_info(
                f"recording saved to {s['directory']} ({sum(s['counts'].values())} rows)"), self._on_recording_status(s)))
        else:
            label = self.label_edit.text().strip() or None
            self.backend.start_recording(label,
                                         lambda s: (self.log_info(f"recording to {s['directory']}"), self._on_recording_status(s)))

    def _on_recording_status(self, s: dict) -> None:
        self.recording = s["active"]
        self.record_btn.setText("■ Stop" if self.recording else "● Record")
        self.record_btn.setStyleSheet("color: #e44; font-weight: bold" if self.recording else "")
        if self.recording:
            self.record_status.setText(f"{s['directory']}\n{s['duration_s']:.0f} s, {sum(s['counts'].values())} rows")
        elif not self.record_status.text().startswith("last:"):
            self.record_status.setText("idle")

    def _selected_connected(self) -> list[str]:
        addrs = [a for a in self.selected_addresses() if a in self.connected]
        if not addrs:
            self.log_info("tick a connected insole first")
        return addrs

    def fetch_status(self) -> None:
        addrs = self._selected_connected()
        if addrs:
            self.details.setPlainText("querying " + ", ".join(addrs) + "…")
        for addr in addrs:
            self.backend.insole_status(addr, lambda s, a=addr: self.details.appendPlainText(f"\n{a}\n" + json.dumps(s, indent=2)))

    def sync_rtc(self) -> None:
        for addr in self._selected_connected():
            self.backend.sync_rtc(addr, lambda r, a=addr: self.log_info(f"{a}: {r}"))

    def update_details(self) -> None:
        parts = []
        for a in self.selected_addresses():
            info = self.connected.get(a) or self.scanned.get(a, {})
            parts.append(f"{a}\n" + json.dumps({**info, "rates_hz": self.rates.get(a, {})}, indent=2))
        self.details.setPlainText("\n\n".join(parts) if parts else "tick an insole to see its details")

    # ------------------------------------------------------------------ live data

    def on_records(self, records: list[dict]) -> None:
        for r in records:
            side, kind = r.get("side"), r["type"]
            if kind == "imu" and side in self.imu:
                self.imu[side].append(r["time"], r["accel_g"], r["gyro_dps"])
            elif kind == "raw_pressure" and side in self.maps:
                self.maps[side].set_raw(r["counts"])
            elif kind == "pressure" and side in self.maps:
                self.maps[side].set_pressure(r["pressures"])
            elif kind == "hybrid" and side in self.maps:
                self.maps[side].set_hybrid(r["capa_sum"], r["cop_y"])
                self.imu[side].append_load(r["time"], r["capa_sum"])
            elif kind == "stride":
                self._add_stride(r)
            elif kind == "battery" and r["address"] in self.connected:
                self.connected[r["address"]]["battery"] = r

    def _add_stride(self, s: dict) -> None:
        self.strides.insertRow(0)
        dur = s["duration_ms"]
        vals = [(s.get("side") or "?").title(), s["mode"], f"{s['heel_strike_ms'] / 1000:.2f}", dur,
                f"{s['stance_ms'] * 100 / dur:.0f}" if dur else "", f"{s['cadence']:.0f}",
                f"{s['stride_length']:.2f}", "" if not s["flagged"] else str(s["flags"] & 0xF)]
        for c, v in enumerate(vals):
            self.strides.setItem(0, c, QTableWidgetItem(str(v)))
        if self.strides.rowCount() > MAX_STRIDES:
            self.strides.removeRow(MAX_STRIDES)

    def on_stats(self, rates: dict) -> None:
        self.rates = rates
        self._check_starvation()
        total = sum(sum(v.values()) for v in rates.values())
        self.statusBar().showMessage(f"{len(self.connected)} connected · {total:.0f} records/s")
        self.rebuild_table()

    def _check_starvation(self) -> None:
        now = set()
        for addr, info in self.connected.items():
            r = self.rates.get(addr, {})
            if info.get("mode") == "raw16" and r.get("imu", 0) > 0 \
                    and r.get("raw_pressure", 0) < RAW16_PRESSURE_HZ * STARVED_FRACTION:
                now.add(addr)
        for addr in now - self.starved:
            side = (self.connected[addr].get("side") or addr).title()
            self.log_error(f"{side}: pressure at {self.rates[addr].get('raw_pressure', 0):.0f} Hz instead of "
                           f"~{RAW16_PRESSURE_HZ} Hz — Bluetooth link starved (two insoles on one adapter). "
                           "Use a second adapter, or METRIC/HYBRID for bilateral capture.")
        for addr in self.starved - now:
            self.log_info(f"{addr}: pressure rate back to normal")
        self.starved = now

    def on_status(self, msg: dict) -> None:
        if msg.get("event") == "disconnected" and not msg.get("expected", True):
            self.log_error(f"{msg['address']} link lost")
        else:
            self.log_info(f"{msg.get('address')}: {msg.get('event')}")
        self.refresh_state()

    def render(self) -> None:
        for w in (*self.maps.values(), *self.imu.values()):
            w.refresh()

    # ------------------------------------------------------------------ log

    def log_info(self, msg: str) -> None:
        self.log.appendPlainText(f"{time.strftime('%H:%M:%S')}  {msg}")

    def log_error(self, msg: str) -> None:
        self.log.appendHtml(f"<span style='color:#e55'>{time.strftime('%H:%M:%S')}  {msg}</span>")
        self.statusBar().showMessage(msg, 8000)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.backend.close()
        super().closeEvent(event)
