# hr-probe

A one-file test of how to talk to a Bluetooth heart rate monitor (first target: the Morpheus M7), before any of it goes into the logger.

It answers three questions:

1. **Does the monitor use the standard Bluetooth Heart Rate service** (0x180D), or only its maker's protocol? Morpheus says the M7 "connects via Bluetooth using the standard Bluetooth protocols"; this checks.
2. **What does it send?** Beats per minute, skin contact, and whether it includes beat-to-beat (RR) intervals, which is what heart rate variability needs.
3. **What is it?** The Device Information service usually names the maker, model and firmware; the PnP ID and advertised manufacturer data give Bluetooth company IDs.

```
python3 -m venv ~/hrprobe
~/hrprobe/bin/pip install bleak
curl -O https://raw.githubusercontent.com/wbrower137/training-log/main/experiments/hr-probe/hr_probe.py
~/hrprobe/bin/python hr_probe.py --name M7
```

Wear the monitor (it sleeps off skin), close the Morpheus app and keep the Peloton off so nothing else holds the connection, and don't pair it in system Bluetooth settings. On a Mac the first run asks to allow Bluetooth for your terminal app.

Output: `hr_probe_report.txt` (services, readable values, a summary) and `hr_samples.csv` (one row per notification: time, bpm, contact, RR intervals in ms, raw bytes). Neither belongs in this public repo: the report holds your monitor's ID.

[bleak](https://github.com/hbldh/bleak) (MIT) drives the operating system's own Bluetooth stack: CoreBluetooth on macOS, BlueZ on Linux, WinRT on Windows.
