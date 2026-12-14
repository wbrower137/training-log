"""The heart rate packet decoder in experiments/hr-probe, against hand-built notifications."""
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("hr_probe", Path(__file__).resolve().parent.parent / "experiments" / "hr-probe" / "hr_probe.py")
hr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hr)


class ParseHr(unittest.TestCase):
    def test_8bit_heart_rate_only(self):
        p = hr.parse_hr(bytes([0x00, 72]))
        self.assertEqual((p["bpm"], p["contact"], p["rr_ms"], p["energy_kj"]), (72, None, [], None))

    def test_contact_and_rr_intervals(self):
        # flags: contact supported + detected (0x06), RR present (0x10); 1024 and 820 ticks of 1/1024 s
        p = hr.parse_hr(bytes([0x16, 75, 0x00, 0x04, 0x34, 0x03]))
        self.assertEqual(p["bpm"], 75)
        self.assertIs(p["contact"], True)
        self.assertEqual(p["rr_ms"], [1000.0, 800.8])

    def test_16bit_rate_energy_and_no_contact(self):
        p = hr.parse_hr(bytes([0x0D, 0x2C, 0x01, 0x10, 0x00]))  # 16-bit, contact supported not detected, energy
        self.assertEqual((p["bpm"], p["contact"], p["energy_kj"]), (300, False, 16))

    def test_readable_values(self):
        self.assertEqual(hr.show(b"Morpheus\x00", "x"), "'Morpheus'")
        self.assertEqual(hr.show(bytes([87]), hr.BATTERY_LEVEL), "87%")
        self.assertEqual(hr.show(bytes([1]), hr.BODY_LOCATION), "chest")
        self.assertEqual(hr.show(bytes([1, 0x59, 0, 0x34, 0x12, 0x01, 0]), hr.PNP_ID),
                         "vendor 0x0059 (Nordic Semiconductor) [Bluetooth SIG], product 0x1234, version 0x0001")
        self.assertEqual(hr.show(bytes([0xFF, 0x01]), "x"), "ff 01")


if __name__ == "__main__":
    unittest.main()
