# FeetMe GUI

[![GitHub License](https://img.shields.io/github/license/Elesdes/feetme-gui)](LICENSE)

> [!IMPORTANT]
> This project is not affiliated with FeetMe. Use on devices you own.

## Overview

This project is a desktop app for FeetMe smart insole. Its goal is to connect a left/right pair, show live
pressure, IMU and stride data, and record it to CSV, which handles all Bluetooth and protocol work.

## Setup

### Requirements

- [uv](https://docs.astral.sh/uv/)
- FeetMe insoles

### Recommended Setup

```bash
uv sync
```

## Usage

```bash
uv run feetme-gui
```

At launch the app connects the first left + right insoles of the same shoe size and ticks
them; untick "Auto-pair on launch" to stop that (remembered), or press "Auto-pair" any
time. Tick boxes in the first column select at most one left and one right insole;
Connect, Disconnect, Fetch status and Sync RTC act on the ticked ones.

The window shows two insole pressure maps (kg/cm² in DYNAMIC, tared Δcounts in RAW16;
"Tare" re-baselines; hover a sensor for its value), rolling IMU plots (accel or gyro;
total load in HYBRID), a stride table, per-insole rates and status. Each mode is explained under the Mode box
and in the ⓘ buttons:

| Mode               | What streams                                               |
| ------------------ | ---------------------------------------------------------- |
| `METRIC` (default) | one record per stride, computed on the insole              |
| `RAW16`            | IMU ~146 Hz + 18 raw capacitance counts ~113 Hz            |
| `DYNAMIC`          | 18 pressures in kg/cm² ~111 Hz while loaded, stride events |
| `HYBRID`           | tick, 3-D position, capa sum, CoP-y, gait flags ~48 Hz     |

Recordings: one folder per session, one CSV per insole and record kind
(`DFDC48EB93A7_imu.csv`, ...), lists flattened (`counts_0...counts_17`), plus `host_time`.

Only one process can hold an insole's BLE link: close the app before using the `feetme`
CLI (`uv run feetme scan`, `info`, `stream`) or a script on the same insoles.

**Two insoles, one Bluetooth adapter:** on some controllers the insole connected first
gets only ~89 BLE packets/s once a second one joins. That is enough for METRIC and
HYBRID, not for RAW16 or loaded DYNAMIC, so the app switches both insoles to HYBRID when
a second one joins on the same adapter, and offers RAW16 again when one is left. A
starved link greys out its map and logs a warning. Fix: a second USB Bluetooth dongle,
selected in "Adapter" for one insole.

## License

This project is licensed under the Apache License (Version 2.0).

See the [LICENSE](LICENSE) file for details.
