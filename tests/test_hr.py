"""Heart rate recordings from the Cardio app: storage, zones, the API, weekly metrics and export."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from forge import db, export, hr, metrics, server


def rec(start="2026-12-13T14:00:00-06:00", minutes=10, bpm=115, **kw):
    n = minutes * 60
    doc = {"startedAt": start, "endedAt": start.replace("14:00", f"14:{minutes:02d}") if minutes < 60 else start,
           "localDate": start[:10], "activity": "Yard work", "device": "M7-00000", "maxHr": 168,
           "samples": [[i * 1000, bpm, [round(60000 / bpm, 1)], 1] for i in range(n)]}
    doc.update(kw)
    return doc


class HrTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(self.conn.close)

    def test_zone_edges_follow_peloton(self):
        z = [hr.zone_of(b, 168) for b in (100, 109, 110, 126, 127, 142, 143, 159, 160)]
        self.assertEqual(z, [1, 2, 2, 3, 3, 4, 4, 5, 5])  # edges are fraction x max rounded down: 109, 126, 142, 159

    def test_zones_round_down_like_the_bike(self):
        # Peloton shows <=116, 117-134, 135-152, 153-170, >=171 for a max of 180.
        self.assertEqual(hr.zone_floors(180), [117, 135, 153, 171])
        self.assertEqual([hr.zone_of(b, 180) for b in (116, 117, 134, 135, 152, 153, 170, 171)], [1, 2, 2, 3, 3, 4, 4, 5])

    def test_save_and_zone_seconds(self):
        self.assertEqual(hr.save(self.conn, "a1b2c3d4-0001", rec()), 600)
        s = hr.sessions(self.conn)[0]
        self.assertEqual((s["activity"], s["n_samples"], s["duration_s"], s["avg_hr"], s["max_hr_used"]), ("Yard work", 600, 600, 115.0, 168))
        self.assertEqual(s["z2_s"], 600)  # 115 bpm is 68% of 168
        # the gym log's setting wins over the app's value
        server.put_setting(self.conn, "maxhr", 150)
        s = hr.sessions(self.conn)[0]
        self.assertEqual((s["max_hr_used"], s["z2_s"], s["z3_s"]), (150, 0, 600))  # 77% of 150

    def test_gaps_capped_contact_lost_and_ride_overlap(self):
        doc = rec(minutes=1)
        doc["samples"] = [[0, 115, [], 1], [60_000, 115, [], 1], [61_000, 115, [], 0], [62_000, 115, [], None]]
        hr.save(self.conn, "a1b2c3d4-0002", doc)
        s = hr.sessions(self.conn)[0]
        self.assertEqual((s["z2_s"], s["no_contact_s"]), (5 + 1 + 1, 1))  # a 60 s gap counts 5 s; unreported contact counts
        # a Peloton ride covering the recording takes its time out of the zones
        t0 = int(datetime.fromisoformat(doc["startedAt"]).timestamp())
        self.conn.execute("INSERT INTO peloton_workouts (id, start_time, end_time, local_date, fetched_at) VALUES ('r1', ?, ?, '2026-12-13', 'x')", (t0 - 60, t0 + 3600))
        s = hr.sessions(self.conn)[0]
        self.assertEqual((s["z2_s"], s["in_ride_s"]), (0, 8))

    def test_rejects_bad_recordings(self):
        for bad in (dict(activity=""), dict(localDate="13/12/2026"), dict(maxHr=400),
                    dict(samples=[[0, 115, [], 1], [0, 116, [], 1]]), dict(samples=[[0, 300, [], 1]]),
                    dict(samples=[[0, 115, [5000], 1]]), dict(endedAt="2026-12-13T13:00:00-06:00")):
            with self.assertRaises(hr.BadRecording, msg=str(bad)):
                hr.save(self.conn, "a1b2c3d4-0003", rec(**bad))
        with self.assertRaises(hr.BadRecording):
            hr.save(self.conn, "x/../y", rec())

    def test_weekly_metrics_and_export(self):
        hr.save(self.conn, "a1b2c3d4-0004", rec(minutes=30))
        week = [w for w in metrics.weekly(self.conn) if w["week"] == "2026-12-07"][0]
        self.assertEqual((week["hr_sessions"], week["hr_min"], week["hr_z2_min"], week["z2_min"]), (1, 30, 30, 30))
        repo = self.tmp / "repo"
        export.write_files(self.conn, repo)
        self.assertIn("Yard work", (repo / "cardio" / "hr_sessions.csv").read_text())
        stream = (repo / "cardio" / "hr_streams" / "2026" / "2026-12-13_a1b2c3d4.csv").read_text().splitlines()
        self.assertEqual(stream[0], "t_ms,bpm,rr_ms,contact")
        self.assertEqual(len(stream), 1801)
        hr.delete(self.conn, "a1b2c3d4-0004")
        export.write_files(self.conn, repo)
        self.assertFalse((repo / "cardio" / "hr_streams" / "2026" / "2026-12-13_a1b2c3d4.csv").exists())


class HrApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.httpd, _ = server.serve(self.tmp / "t.sqlite3", bind="127.0.0.1", port=0, start_jobs=False)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()

    def req(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def test_round_trip(self):
        long = rec(minutes=10)
        long["samples"] = [[i * 1000, 110 + i % 20, [545.5, 540.0], 1] for i in range(4 * 3600)]  # four hours
        self.assertEqual(self.req("PUT", "/api/hr/sessions/a1b2c3d4-1000", long), (200, {"status": "saved", "samples": 14400}))
        self.assertEqual(self.req("PUT", "/api/hr/sessions/a1b2c3d4-1001", rec(activity="Walking", start="2026-12-14T14:00:00-06:00"))[0], 200)
        code, lst = self.req("GET", "/api/hr/sessions?since=2026-12-01")
        self.assertEqual([s["activity"] for s in lst], ["Walking", "Yard work"])
        self.assertEqual(self.req("GET", "/api/hr/activities")[1], ["Walking", "Yard work"])
        code, one = self.req("GET", "/api/hr/sessions/a1b2c3d4-1000")
        self.assertEqual((code, len(one["samples"]), one["samples"][1]), (200, 14400, [1000, 111, [545.5, 540.0], 1]))
        self.assertEqual(self.req("PUT", "/api/hr/sessions/a1b2c3d4-1002", rec(activity=""))[0], 400)
        self.assertEqual(self.req("PUT", "/api/settings/maxhr", 168)[0], 200)
        self.assertEqual(self.req("GET", "/api/settings/maxhr")[1]["value"], 168)
        self.assertEqual(self.req("DELETE", "/api/hr/sessions/a1b2c3d4-1001")[1], {"status": "deleted"})
        self.assertEqual(self.req("GET", "/api/hr/sessions/a1b2c3d4-1001")[0], 404)


if __name__ == "__main__":
    unittest.main()


class RecoveryTests(unittest.TestCase):
    """Today's zone 2 from Oura nights (hr.recovery)."""
    from datetime import date as _date, timedelta as _td
    today = _date(2027, 1, 10)

    def nights(self, hrvs, readiness=80, last_readiness=None):
        """hrvs oldest first, ending with last night (today's date)."""
        n = len(hrvs)
        out = [{"day": (self.today - self._td(days=n - 1 - i)).isoformat(), "hrv": h, "readiness": readiness} for i, h in enumerate(hrvs)]
        if last_readiness is not None:
            out[-1]["readiness"] = last_readiness
        return out

    def steady(self, n=40):
        return [62 if i % 2 else 40 for i in range(n)]   # 40/62 ms alternating, a realistic night-to-night spread

    def test_z2_band_matches_the_bike(self):
        self.assertEqual(hr.z2_band(180), [117, 134])
        self.assertIsNone(hr.z2_band(None))

    def test_normal(self):
        r = hr.recovery(self.nights(self.steady()), 180, self.today)
        self.assertEqual(r["status"], "normal")
        self.assertEqual(r["z2"], [117, 134])
        self.assertTrue(r["fresh"])
        self.assertEqual(r["reasons"], [])

    def test_readiness_is_shown_but_does_not_decide(self):
        r = hr.recovery(self.nights(self.steady(), last_readiness=45), 180, self.today)
        self.assertEqual(r["status"], "normal")
        self.assertEqual(r["readiness"], 45)

    def test_one_bad_night_alone_is_not_enough(self):
        r = hr.recovery(self.nights(self.steady(40)[:-1] + [20]), 180, self.today)
        self.assertEqual(r["status"], "normal")

    def test_two_bad_nights_in_a_row_are_low(self):
        r = hr.recovery(self.nights(self.steady(40)[:-2] + [36, 35]), 180, self.today)
        self.assertEqual(r["status"], "low")
        self.assertEqual(r["z2"], [117, 129])
        self.assertIn("last two nights", r["reasons"][0])

    def test_a_low_week_and_two_bad_nights_are_very_low(self):
        r = hr.recovery(self.nights(self.steady(40)[:-7] + [35, 34, 36, 33, 35, 20, 18]), 180, self.today)
        self.assertEqual(r["status"], "very_low")
        self.assertEqual(r["z2"], [112, 126])
        self.assertEqual(len(r["reasons"]), 2)

    def test_second_half_of_the_night_is_preferred(self):
        ns = self.nights(self.steady())
        ns[-1]["hrv"], ns[-1]["hrv_late"] = 20, 62     # a poor start, a good finish
        ns[-2]["hrv"], ns[-2]["hrv_late"] = 20, 60
        r = hr.recovery(ns, 180, self.today)
        self.assertEqual(r["status"], "normal")
        self.assertEqual(r["hrv_last"], 62)
        self.assertEqual(r["hrv_night_avg"], 20)

    def test_late_hrv_from_oura_series(self):
        from forge import oura
        items = [None, None] + [20] * 48 + [50, 60, 55, None] + [58] * 46
        self.assertEqual(oura.late_hrv({"hrv": {"items": items}}), 58)
        self.assertIsNone(oura.late_hrv({"hrv": {"items": [30] * 10}}))
        self.assertIsNone(oura.late_hrv({}))

    def test_waiting_for_last_night(self):
        r = hr.recovery(self.nights(self.steady())[:-1], 180, self.today)
        self.assertEqual(r["status"], "waiting")
        self.assertEqual(r["z2"], [117, 134])
        self.assertFalse(r["fresh"])

    def test_too_little_history(self):
        r = hr.recovery(self.nights(self.steady(10)), 180, self.today)
        self.assertEqual(r["status"], "unknown")
        self.assertEqual(r["z2"], [117, 134])

    def test_no_max_hr(self):
        r = hr.recovery(self.nights(self.steady(40)[:-2] + [36, 35]), None, self.today)
        self.assertIsNone(r["z2"])
        self.assertEqual(r["status"], "low")
