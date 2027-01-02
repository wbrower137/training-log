"""Metrics tests: zone detection on a synthetic 4x4 ride, weekly roll-up and the minimum-week rule."""
import tempfile
import unittest
from pathlib import Path

from forge import db, metrics, server, sync_peloton


def four_by_four():
    """10 min at 140 W, 4 x (4 min at 240 W, 3 min at 120 W), 5 min at 140 W: 2,640 s."""
    p = [140.0] * 600
    for _ in range(4):
        p += [240.0] * 240 + [120.0] * 180
    p += [140.0] * 300
    return p


def ride(conn, wid, day, ftp, power):
    w = {"id": wid, "start_time": 1765300000, "end_time": 1765300000 + len(power), "fitness_discipline": "cycling",
         "ftp_info": {"ftp": ftp}, "ride": {"title": "4x4"}}
    g = {"seconds_since_pedaling_start": list(range(len(power))), "metrics": [{"slug": "output", "values": power}],
         "segment_list": []}
    sync_peloton.store_workout(conn, w, g)
    conn.execute("UPDATE peloton_workouts SET local_date = ? WHERE id = ?", (day, wid))
    conn.commit()


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(Path(tempfile.mkdtemp()) / "t.sqlite3")

    def test_zone_seconds_on_a_4x4(self):
        vo2, z2 = metrics.ride_zones(list(enumerate(four_by_four())), 220)
        self.assertTrue(820 <= vo2 <= 900, vo2)    # four 4-minute efforts; 30 s smoothing trims ~25 s from each
        self.assertTrue(850 <= z2 <= 1000, z2)     # warm-up and cool-down at 64% FTP, plus the ramps between
        self.assertEqual(metrics.ride_zones(list(enumerate(four_by_four())), 300)[0], 0)  # higher FTP: no efforts

    def test_ftp_setting_overrides_peloton(self):
        ride(self.conn, "r1", "2026-12-09", 300, four_by_four())
        self.assertEqual(metrics.rides(self.conn)[0]["vo2_session"], 0)  # Peloton's FTP of 300 is out of date
        server.put_setting(self.conn, "ftp", 220)
        r = metrics.rides(self.conn)[0]
        self.assertEqual((r["ftp_used"], r["vo2_session"]), (220.0, 1))

    def test_minimum_week(self):
        server.put_setting(self.conn, "ftp", 220)
        ride(self.conn, "r1", "2026-12-09", 220, four_by_four())
        for sid, day in (("2026-12-08-A", "2026-12-08"), ("2026-12-10-B", "2026-12-10")):
            server.save_session(self.conn, sid, {
                "date": day, "session": "A", "updatedAt": day + "T12:00:00Z",
                "warm": ["McGill curl-up · 3 × 10 s holds", "Side plank · 3 × 10 s / side", "Bird dog · 3 × 10 s / side"],
                "sets": [{"ex": "squat", "n": 1, "w": 95, "reps": 8, "pain": {"site": "low_back", "score": 1}},
                         {"ex": "squat", "n": 2, "w": 95, "reps": 12}, {"ex": "curl", "n": 1, "w": 25, "reps": 8}]})
        # The same day also logged in Fitbod and imported: counted once.
        server.save_session(self.conn, "fitbod-x", {"date": "2026-12-08", "session": "Fitbod", "source": "fitbod",
                                                     "updatedAt": "2026-12-08T13:00:00Z", "sets": [{"ex": "squat", "n": 1, "w": 95, "reps": 8}]})
        # The week is judged against the week plan: here 2 lift days and 1 ride day of 90 minutes.
        server.put_setting(self.conn, "weekplan", {"days": ["A", "Z2", "B", "Rest", "Rest", "Rest", "Rest"], "rideMin": 90})
        rows = metrics.weekly(self.conn, "2026-12-20")
        wk = rows[0]
        self.assertEqual(wk["week"], "2026-12-07")
        self.assertEqual((wk["strength_sessions"], wk["big3_sessions"], wk["hard_sets"]), (2, 2, 6))
        self.assertEqual((wk["sets_legs"], wk["sets_arms"]), (4, 2))
        self.assertEqual(wk["e1rm_squat"], 120.3)   # 95 x 8; the 12-rep set is past the 10-rep cap
        self.assertEqual(wk["pain_low_back"], 2)
        self.assertEqual((wk["rides"], wk["vo2_sessions"], wk["minimum_week"], wk["full_week"]), (1, 1, 1, 0))  # ride under 90 min
        server.put_setting(self.conn, "weekplan", {"days": ["A", "Z2", "B", "Full", "Rest", "Rest", "Rest"], "rideMin": 45})
        self.assertEqual(metrics.weekly(self.conn, "2026-12-20")[0]["minimum_week"], 0)   # 3 lifts planned, 2 done
        self.assertEqual([r["week"] for r in rows], ["2026-12-07", "2026-12-14"])  # empty week filled in

    def test_ride_heart_rate_measures(self):
        # 40 minutes steady at 160 W; heart rate 118 for the first half, 122 for the second (some drift).
        n = 2400
        samples = [(t, 160.0, 118.0 if t < 1500 else 122.0) for t in range(n)]
        m = metrics.ride_hr(samples, 168, n)
        self.assertEqual(m["hr_z2_s"], n)          # 110-125 bpm is zone 2 at max 168
        self.assertEqual(m["hr_hard_s"], 0)
        self.assertEqual(m["hr_band"], 118.0)     # median while the 2-minute power sits in 150-175 W
        self.assertAlmostEqual(m["ef"], 160 / ((900 * 118 + 900 * 122) / 1800), places=2)
        self.assertGreater(m["drift"], 0)
        self.assertIsNone(metrics.ride_hr(samples, 168, 20 * 60)["ef"])   # too short for efficiency
        self.assertEqual(metrics.ride_hr([(t, 160.0, None) for t in range(n)], 168, n)["hr_band"], None)

    def test_estimated_ftp_and_stale_flag(self):
        # A new FTP above the estimate is unproven, not stale: the estimate is only a floor.
        ride(self.conn, "r1", "2026-12-09", 267, [200.0] * 1800)
        wk = metrics.weekly(self.conn, "2026-12-13")[0]
        self.assertEqual((wk["best_1200s_w"], wk["est_ftp"], wk["ftp_used"], wk["ftp_check"], wk["ftp_stale"], wk["ftp_since"]),
                         (200.0, 190, 267, "unproven", 0, "2026-12-09"))
        # Six weeks on the same FTP with nothing near it: now it looks too high.
        ride(self.conn, "r2", "2027-01-20", 267, [200.0] * 1800)
        last = metrics.weekly(self.conn, "2027-01-24")[-1]
        self.assertEqual((last["ftp_check"], last["ftp_stale"], last["ftp_since"]), ("high", 1, "2026-12-09"))
        # A new, lower FTP restarts the clock.
        ride(self.conn, "r3", "2027-01-22", 224, [190.0] * 1800)
        last = metrics.weekly(self.conn, "2027-01-24")[-1]
        self.assertEqual((last["ftp_used"], last["ftp_check"], last["ftp_since"]), (224, "unproven", "2027-01-22"))
        # A 20 minutes well above the FTP in use proves it too low.
        ride(self.conn, "r4", "2027-01-23", 224, [260.0] * 1800)
        last = metrics.weekly(self.conn, "2027-01-24")[-1]
        self.assertEqual((last["est_ftp"], last["ftp_check"], last["ftp_stale"]), (247, "low", 1))
        # A fixed FTP in Settings is judged the same way: 250 against an estimate of 247 is fine.
        server.put_setting(self.conn, "ftp", 250)
        last = metrics.weekly(self.conn, "2027-01-24")[-1]
        self.assertEqual((last["ftp_used"], last["ftp_check"]), (250.0, None))


if __name__ == "__main__":
    unittest.main()


class DailyTests(unittest.TestCase):
    def test_daily_rows_cover_each_day(self):
        import tempfile
        from pathlib import Path
        from forge import db, metrics
        conn = db.connect(Path(tempfile.mkdtemp()) / "t.sqlite3")
        conn.execute("INSERT INTO strength_sessions (id, date, source, warmup, updated_at) VALUES ('s1', '2027-01-05', 'log', '[]', '2027-01-05T18:00:00Z')")
        conn.execute("INSERT INTO strength_sets (session_id, exercise, set_no, weight_lb, reps, is_warmup) VALUES ('s1', 'squat', 1, 100, 5, 0)")
        conn.commit()
        rows = metrics.daily(conn, 14, "2027-01-10")
        self.assertEqual(len(rows), 14)
        self.assertEqual(rows[0]["day"], "2026-12-28")
        self.assertEqual(rows[-1]["day"], "2027-01-10")
        self.assertEqual(rows[-1]["week"], "2027-01-10")
        by = {r["day"]: r for r in rows}
        self.assertEqual(by["2027-01-05"]["strength_sessions"], 1)
        self.assertEqual(by["2027-01-06"]["strength_sessions"], 0)
