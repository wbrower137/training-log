#!/usr/bin/env python3
"""Probe a Bluetooth heart rate monitor: what it is, what it exposes, what it sends.

Finds the monitor, connects without pairing, and writes a report:
  1. every Bluetooth service and characteristic it offers, with the readable values
     (Device Information names the maker, model and firmware; PnP ID the vendor);
  2. a live stream from the standard Heart Rate Measurement characteristic:
     beats per minute, sensor contact, and beat-to-beat (RR) intervals if it sends them.

Uses bleak (MIT licence), which talks to the operating system's own Bluetooth stack
(CoreBluetooth on a Mac, BlueZ on Linux, WinRT on Windows).

    python3 hr_probe.py                 # find the strongest heart rate monitor nearby
    python3 hr_probe.py --name M7       # or the one whose name contains "M7"
    python3 hr_probe.py --seconds 120   # stream longer (default 60)

Writes hr_probe_report.txt and hr_samples.csv in the current folder.
Don't pair the monitor in system Bluetooth settings first; just wear it so it wakes up,
and close other apps that might be connected to it (Morpheus, Peloton).
"""
import argparse
import asyncio
import csv
import sys
import time
from datetime import datetime

HR_SERVICE = "0000180d-0000-1000-8000-00805f9b34fb"
HR_MEASUREMENT = "00002a37-0000-1000-8000-00805f9b34fb"
BODY_LOCATION = "00002a38-0000-1000-8000-00805f9b34fb"
PNP_ID = "00002a50-0000-1000-8000-00805f9b34fb"
BATTERY_LEVEL = "00002a19-0000-1000-8000-00805f9b34fb"

# A few Bluetooth SIG company identifiers; anything else is printed in hex to look up in
# the SIG's "Assigned Numbers" document. Advertised manufacturer data names the brand that
# registered the ID, which is not necessarily the chip maker.
COMPANIES = {
    0x0006: "Microsoft", 0x000D: "Texas Instruments", 0x000F: "Broadcom", 0x0046: "MediaTek",
    0x004C: "Apple", 0x0059: "Nordic Semiconductor", 0x005D: "Realtek", 0x006B: "Polar Electro",
    0x0075: "Samsung", 0x0087: "Garmin", 0x0131: "Cypress Semiconductor", 0x0211: "Telink",
    0x02E5: "Espressif", 0x02FF: "Silicon Labs",
}
LOCATIONS = ["other", "chest", "wrist", "finger", "hand", "ear lobe", "foot"]


def company(cid):
    return f"0x{cid:04X}" + (f" ({COMPANIES[cid]})" if cid in COMPANIES else "")


def parse_hr(data):
    """Decode a Heart Rate Measurement notification (Bluetooth Heart Rate Service 1.0).

    Byte 0 is flags: bit 0 heart rate is 16-bit, bits 1-2 sensor contact (bit 2 means
    contact detection is supported, bit 1 that contact is detected), bit 3 energy expended
    present, bit 4 RR intervals present. RR intervals arrive in 1/1024 s units."""
    data = bytes(data)
    flags = data[0]
    i = 1
    if flags & 0x01:
        bpm = int.from_bytes(data[i:i + 2], "little")
        i += 2
    else:
        bpm = data[i]
        i += 1
    contact = None
    if flags & 0x04:
        contact = bool(flags & 0x02)
    energy = None
    if flags & 0x08:
        energy = int.from_bytes(data[i:i + 2], "little")
        i += 2
    rr_ms = []
    if flags & 0x10:
        while i + 1 < len(data):
            rr_ms.append(round(int.from_bytes(data[i:i + 2], "little") * 1000 / 1024, 1))
            i += 2
    return {"bpm": bpm, "contact": contact, "energy_kj": energy, "rr_ms": rr_ms, "flags": flags, "raw": data.hex()}


def show(value, uuid):
    """A readable value as text when it looks like text, else hex (plus decoded known ones)."""
    b = bytes(value)
    if uuid == BATTERY_LEVEL and b:
        return f"{b[0]}%"
    if uuid == BODY_LOCATION and b:
        return LOCATIONS[b[0]] if b[0] < len(LOCATIONS) else f"code {b[0]}"
    if uuid == PNP_ID and len(b) >= 7:
        src = {1: "Bluetooth SIG", 2: "USB"}.get(b[0], f"source {b[0]}")
        vid, pid, ver = (int.from_bytes(b[k:k + 2], "little") for k in (1, 3, 5))
        vendor = company(vid) if b[0] == 1 else f"0x{vid:04X}"
        return f"vendor {vendor} [{src}], product 0x{pid:04X}, version 0x{ver:04X}"
    if b and all(32 <= c < 127 for c in b.rstrip(b"\x00")):
        return repr(b.rstrip(b"\x00").decode())
    return b.hex(" ") or "(empty)"


class Report:
    def __init__(self, path):
        self.f = open(path, "w")

    def __call__(self, line=""):
        print(line)
        self.f.write(line + "\n")
        self.f.flush()


async def find(name, out):
    from bleak import BleakScanner
    out("Scanning for 10 seconds...")
    found = await BleakScanner.discover(timeout=10.0, return_adv=True)
    rows = []
    for dev, adv in found.values():
        label = adv.local_name or dev.name or ""
        is_hr = HR_SERVICE in [u.lower() for u in adv.service_uuids]
        if (name and name.lower() in label.lower()) or (not name and is_hr):
            rows.append((adv.rssi, dev, adv, label, is_hr))
    rows.sort(key=lambda r: r[0], reverse=True)
    if not rows:
        out("No heart rate monitor found. Wear it (it sleeps when off skin), close the Morpheus app,"
            " move closer, and try again. --name M7 matches by name instead of by service.")
        return None
    out(f"Found {len(rows)}:")
    for rssi, dev, adv, label, is_hr in rows:
        out(f"  {label or '(no name)'}  id {dev.address}  signal {rssi} dBm  heart rate service {'yes' if is_hr else 'no'}")
        if adv.service_uuids:
            out(f"    advertises services: {', '.join(adv.service_uuids)}")
        for cid, blob in adv.manufacturer_data.items():
            out(f"    manufacturer data: company {company(cid)}  {bytes(blob).hex(' ')}")
        if adv.tx_power is not None:
            out(f"    tx power: {adv.tx_power} dBm")
    return rows[0][1]


async def probe(dev, seconds, out, csv_path):
    from bleak import BleakClient
    from bleak.uuids import uuidstr_to_str
    out()
    out(f"Connecting to {dev.name or dev.address} ...")
    async with BleakClient(dev) as client:
        out("Connected.")
        out()
        out("Services and characteristics (readable values shown):")
        for svc in client.services:
            out(f"  service {svc.uuid}  {svc.description}")
            for ch in svc.characteristics:
                props = ",".join(ch.properties)
                line = f"    char {ch.uuid}  {ch.description}  [{props}]"
                if "read" in ch.properties:
                    try:
                        line += "  = " + show(await client.read_gatt_char(ch), ch.uuid)
                    except Exception as e:  # some reads need pairing or fail; note and go on
                        line += f"  (read failed: {type(e).__name__})"
                out(line)
                for d in ch.descriptors:
                    out(f"      descriptor {d.uuid}  {uuidstr_to_str(d.uuid)}")
        if not any(s.uuid == HR_SERVICE for s in client.services):
            out("\nNo standard Heart Rate service: this device needs its maker's own protocol.")
            return
        out()
        out(f"Streaming heart rate for {seconds} s (Ctrl-C stops early)...")
        start = time.monotonic()
        n = {"notes": 0, "rr": 0, "contact_false": 0}
        with open(csv_path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["t_s", "wall_time", "bpm", "contact", "rr_ms", "energy_kj", "raw_hex"])

            def on_hr(_char, data):
                p = parse_hr(data)
                t = round(time.monotonic() - start, 3)
                n["notes"] += 1
                n["rr"] += len(p["rr_ms"])
                n["contact_false"] += p["contact"] is False
                w.writerow([t, datetime.now().isoformat(timespec="milliseconds"), p["bpm"], p["contact"],
                            " ".join(map(str, p["rr_ms"])), p["energy_kj"], p["raw"]])
                print(f"  {t:7.1f}s  {p['bpm']:3d} bpm  contact {p['contact']}  RR {p['rr_ms']}  raw {p['raw']}")

            await client.start_notify(HR_MEASUREMENT, on_hr)
            try:
                await asyncio.sleep(seconds)
            except asyncio.CancelledError:
                pass
            await client.stop_notify(HR_MEASUREMENT)
        dur = time.monotonic() - start
        out()
        out(f"{n['notes']} heart rate notifications in {dur:.0f} s ({n['notes'] / max(dur, 1):.2f} per second).")
        out(f"RR intervals: {n['rr']}" + ("  (sends beat-to-beat intervals: HRV is possible)" if n["rr"] else
                                           "  (none sent: heart rate only)"))
        if n["contact_false"]:
            out(f"Sensor reported no skin contact in {n['contact_false']} notifications.")
        out(f"Samples written to {csv_path}.")


async def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--name", help="pick the monitor whose name contains this (e.g. M7)")
    ap.add_argument("--seconds", type=int, default=60, help="how long to stream heart rate (default 60)")
    ap.add_argument("--report", default="hr_probe_report.txt")
    ap.add_argument("--csv", default="hr_samples.csv")
    args = ap.parse_args()
    try:
        import bleak  # noqa: F401
    except ImportError:
        sys.exit("bleak isn't installed: python3 -m pip install bleak")
    out = Report(args.report)
    out(f"hr_probe  {datetime.now().isoformat(timespec='seconds')}  python {sys.version.split()[0]}  {sys.platform}")
    try:
        dev = await find(args.name, out)
        if dev:
            await probe(dev, args.seconds, out, args.csv)
    except Exception as e:  # no adapter, Bluetooth off, permission refused, lost connection
        out(f"Bluetooth error: {type(e).__name__}: {e}")
        out("On a Mac: Bluetooth on, and your terminal app allowed under System Settings > Privacy & Security > Bluetooth.")
    out()
    out(f"Report written to {args.report}.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopped.")
