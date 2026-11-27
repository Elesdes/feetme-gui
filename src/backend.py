"""In-process access to the insoles for the GUI, through the feetme library.

BLE runs on an asyncio loop in a background thread so the UI never blocks and a slow
repaint never stalls Bluetooth. Results and live data come back to the Qt thread through
signals; callbacks get plain dicts.
"""
from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot

from feetme import Mode
from feetme.device_manager import DeviceManager, ManagedInsole, ScanEntry, list_adapters
from feetme.layout import LayoutService
from feetme.recorder import Recorder
from feetme.serialization import to_dict
from feetme.stream_hub import StreamHub

OnOk = Callable[[Any], None]
OnError = Callable[[str], None]
BATCH_S = 0.05  # live records are grouped so the UI gets ~20 signals/s, not ~700
CALL_TIMEOUT_S = 90.0  # longest call: auto-pair = scan + two connections


def insole_dict(m: ManagedInsole) -> dict:
    ins, adv = m.insole, m.advertisement
    return {
        "address": m.address,
        "side": ins.side.name.lower() if ins.side else None,
        "number": adv.number if adv else None,
        "size": adv.size if adv else None,
        "mode": ins.mode.name.lower() if ins.mode is not None else None,
        "mac_address": ins.mac_address,
        "versions": to_dict(ins.versions) if ins.versions else None,
        "battery": to_dict(m.battery) if m.battery else None,
        "connected_at": m.connected_at,
        "adapter": ins.adapter,
    }


def scan_dict(e: ScanEntry, manager: DeviceManager) -> dict:
    return {"address": e.device.address.upper(), "name": e.device.name, "advertisement": to_dict(e.advertisement),
            "rssi": e.rssi, "seen_at": e.seen_at, "connected": manager.is_connected(e.device.address)}


class Backend(QObject):
    error = pyqtSignal(str)  # failures of calls made without on_error
    records = pyqtSignal(list)  # record dicts from one batch
    stats = pyqtSignal(dict)  # {address: {kind: Hz}}
    status = pyqtSignal(dict)  # connection events
    _deliver = pyqtSignal(object, object)  # (callback, value), crosses to the Qt thread

    def __init__(self, recordings_dir: Path, apk_path: str | None = None, scan_timeout: float = 5.0,
                 parent: QObject | None = None):
        super().__init__(parent)
        self._deliver.connect(self._on_deliver)
        self.hub = StreamHub()
        self.recorder = Recorder(Path(recordings_dir))
        self.manager = DeviceManager(self.hub, self.recorder, scan_timeout)
        self.layouts = LayoutService(apk_path)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="feetme-ble", daemon=True).start()
        self._pump_task: asyncio.Task | None = None
        asyncio.run_coroutine_threadsafe(self._pump(), self.loop)

    # ------------------------------------------------------------------ plumbing

    def _run(self, coro: Coroutine, on_ok: OnOk | None = None, on_error: OnError | None = None) -> None:
        def done(fut) -> None:  # runs on the loop thread
            try:
                value, cb = fut.result(), on_ok
            except asyncio.TimeoutError:
                value, cb = f"no answer after {CALL_TIMEOUT_S:.0f} s", on_error or self.error.emit
            except Exception as e:
                value, cb = str(e) or type(e).__name__, on_error or self.error.emit
            if cb is not None:
                self._deliver.emit(cb, value)

        asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro, CALL_TIMEOUT_S), self.loop).add_done_callback(done)

    @pyqtSlot(object, object)
    def _on_deliver(self, cb: Callable, value: Any) -> None:
        cb(value)

    async def _pump(self) -> None:
        self._pump_task = asyncio.current_task()
        self.hub.start()
        sub = self.hub.subscribe()
        while True:
            batch = [await sub.queue.get()]
            await asyncio.sleep(BATCH_S)
            while not sub.queue.empty() and len(batch) < 5000:
                batch.append(sub.queue.get_nowait())
            records = []
            for m in batch:
                if m["type"] == "stats":
                    self.stats.emit(m["rates"])
                elif m["type"] == "status":
                    self.status.emit(m)
                else:
                    records.append(m)
            if records:
                self.records.emit(records)

    def close(self, timeout: float = 15.0) -> None:
        """Close recordings, put insoles back in METRIC and disconnect them, stop the loop."""
        async def stop() -> None:
            if self.recorder.active:  # first: flushes the CSV files even if disconnecting hangs
                self.recorder.stop()
            await self.manager.shutdown()
            await self.hub.stop()
            if self._pump_task:
                self._pump_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._pump_task

        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(stop(), self.loop).result(timeout)
        self.loop.call_soon_threadsafe(self.loop.stop)

    # ------------------------------------------------------------------ queries and actions

    @property
    def layout_available(self) -> bool:
        return self.layouts.available

    def adapters(self) -> list[str]:
        return list_adapters()

    def devices(self, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            return [scan_dict(e, self.manager) for e in self.manager.scanned()]
        self._run(go(), on_ok, on_error)

    def scan(self, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            return [scan_dict(e, self.manager) for e in await self.manager.scan()]
        self._run(go(), on_ok, on_error)

    def insoles(self, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            return [insole_dict(m) for m in self.manager.list()]
        self._run(go(), on_ok, on_error)

    def connect(self, address: str, mode: str, adapter: str | None, on_ok: OnOk,
                on_error: OnError | None = None) -> None:
        async def go():
            return insole_dict(await self.manager.connect(address, Mode[mode.upper()], adapter))
        self._run(go(), on_ok, on_error)

    def connect_pair(self, mode: str, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            left, right = await self.manager.connect_pair(Mode[mode.upper()])
            return {"left": insole_dict(left), "right": insole_dict(right)}
        self._run(go(), on_ok, on_error)

    def disconnect(self, address: str, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            await self.manager.disconnect(address)
            return f"{address.upper()} disconnected"
        self._run(go(), on_ok, on_error)

    def set_mode(self, address: str, mode: str, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            await self.manager.set_mode(address, Mode[mode.upper()])
            return insole_dict(self.manager.get(address))
        self._run(go(), on_ok, on_error)

    def insole_status(self, address: str, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            ins = self.manager.get(address).insole
            return {
                "battery": to_dict(await ins.get_battery()),
                "rtc": to_dict(await ins.get_rtc_status()),
                "imu_config": to_dict(await ins.get_imu_config()),
                "step_counter": await ins.get_step_counter(),
                "power_mode": await ins.get_power_mode(),
                "synchro": to_dict(await ins.get_synchro_status()),
                "capa_offsets": to_dict(await ins.get_capa_offsets()),
                "intercom_paired_to": await ins.get_intercom_pairing(),
            }
        self._run(go(), on_ok, on_error)

    def sync_rtc(self, address: str, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            ok = await self.manager.get(address).insole.sync_rtc()
            return "rtc synchronized" if ok else "insole rejected the rtc sync"
        self._run(go(), on_ok, on_error)

    def layout(self, shoe_size: int, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            lay = self.layouts.get(shoe_size)
            return {"size_range": lay.size_range, "cells": list(lay.cells), "outline": list(lay.outline)}
        self._run(go(), on_ok, on_error)

    # Recorder state is also written by BLE callbacks, so it is only touched on the loop thread.

    def recording_status(self, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            return self.recorder.status()
        self._run(go(), on_ok, on_error)

    def start_recording(self, label: str | None, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            self.recorder.start(label)
            return self.recorder.status()
        self._run(go(), on_ok, on_error)

    def stop_recording(self, on_ok: OnOk, on_error: OnError | None = None) -> None:
        async def go():
            return self.recorder.stop()
        self._run(go(), on_ok, on_error)
