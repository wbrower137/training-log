"""Stage 2 tests: Fitbod import, settings, baseline and history endpoints."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from forge import db, export, import_fitbod, metrics, server

CSV = """Date,Exercise,Reps,Weight(kg),Duration(s),Distance(m),Incline,Resistance,isWarmup,Note,multiplier
2026-12-06 17:22:45 +0000,Loop Band Pull Up, 8,0.0,0.0,0.0,0.0,0.0,false,, 0.0
2026-12-06 17:22:45 +0000,Back Squat, 6,34.019,0.0,0.0,0.0,0.0,true,, 1.0
2026-12-06 17:22:45 +0000,Back Squat, 8,43.091,0.0,0.0,0.0,0.0,false,, 1.0
2026-12-06 17:22:45 +0000,Back Squat, 6,43.091,0.0,0.0,0.0,0.0,false,, 1.0
2026-12-06 17:22:45 +0000,Plank, 0,0.0,60.0,0.0,0.0,0.0,false,, 0.0
2026-12-06 17:22:45 +0000,Dumbbell Row, 5,23.8136,0.0,0.0,0.0,0.0,false,, 2.0
2026-12-07 02:30:00 +0000,Cycling - Stationary, 0,0.0,2700.0,24602.2,0.0,0.0,false,, 0.0
2026-11-29 21:32:54 +0000,Back Squat, 10,34.019,0.0,0.0,0.0,0.0,false,, 1.0
2026-11-29 21:32:54 +0000,Some New Thing, 12,4.536,0.0,0.0,0.0,0.0,false,, 2.0
"""


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "x.csv").write_text(CSV)
        self.conn = db.connect(self.tmp / "t.sqlite3")
        self.sessions = import_fitbod.parse(self.tmp / "x.csv")
        import_fitbod.load(self.conn, self.sessions)

    def test_sessions_sets_and_units(self):
        self.assertEqual(sorted(self.sessions), ["fitbod-2026-11-29T213254Z", "fitbod-2026-12-06T172245Z"])  # cardio skipped
        rows = {(r["exercise"], r["set_no"]): dict(r) for r in self.conn.execute(
            "SELECT * FROM strength_sets WHERE session_id = 'fitbod-2026-12-06T172245Z'")}
        self.assertEqual(rows[("squat", 1)]["weight_lb"], 75.0)
        self.assertEqual(rows[("squat", 1)]["is_warmup"], 1)
        self.assertEqual(rows[("squat", 2)]["weight_lb"], 95.0)
        self.assertEqual(rows[("dbrow", 1)]["weight_lb"], 52.5)
        self.assertEqual((rows[("fb_plank", 1)]["seconds"], rows[("fb_plank", 1)]["reps"]), (60, None))
        self.assertEqual(rows[("pullup", 1)]["assist"], "assisted")
        self.assertEqual(self.conn.execute("SELECT date FROM strength_sessions WHERE id='fitbod-2026-11-29T213254Z'")
                         .fetchone()[0], "2026-11-29")

    def test_bar_offset_corrects_barbell_lifts_only(self):
        s = import_fitbod.parse(self.tmp / "x.csv", bar_offset=3.5)["fitbod-2026-12-06T172245Z"]["sets"]
        w = {(x["exercise"], x["set_no"]): x["weight_lb"] for x in s}
        self.assertEqual(w[("squat", 2)], 98.5)   # Fitbod's 95 with a 25 lb bar = 98.5 on a 28.5 lb bar
        self.assertEqual(w[("dbrow", 1)], 52.5)   # dumbbells untouched

    def test_reimport_replaces(self):
        import_fitbod.load(self.conn, import_fitbod.parse(self.tmp / "x.csv"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM strength_sessions").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM strength_sets").fetchone()[0], 8)

    def test_baseline_and_history(self):
        b = server.baseline(self.conn)
        self.assertEqual(b["squat"], {"w": 95.0, "reps": 8, "sec": None, "date": "2026-12-06"})  # warm-up excluded
        h = server.history(self.conn, "fitbod")
        self.assertEqual(h["squat"], [{"d": "2026-11-29", "w": 75.0, "r": 10}, {"d": "2026-12-06", "w": 95.0, "r": 8}])
        self.assertIn("fb_some_new_thing", h)
        self.assertTrue(all("w" in p and "r" in p for pts in h.values() for p in pts))

    def test_history_ranks_bodyweight_by_reps_and_holds_by_seconds(self):
        for sid, sets in (("2026-12-01-A", [("pullup", None, 5, None), ("pullup", None, 7, None), ("hang", None, None, 40)]),
                          ("2026-12-03-A", [("hang", None, None, 55), ("hang", None, None, 30), ("farmer", 45, None, 45)])):
            server.save_session(self.conn, sid, {"date": sid[:10], "session": "A", "updatedAt": sid[:10] + "T12:00:00Z",
                                                 "sets": [{"ex": e, "n": i + 1, "w": w, "reps": r, "sec": s} for i, (e, w, r, s) in enumerate(sets)]})
        h = server.history(self.conn, "log")
        self.assertEqual(h["pullup"], [{"d": "2026-12-01", "w": None, "r": 7}])
        self.assertEqual([p["s"] for p in h["hang"]], [40, 55])
        self.assertEqual(h["farmer"], [{"d": "2026-12-03", "w": 45.0, "r": None, "s": 45}])


class SettingsApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.httpd, _ = server.serve(self.tmp / "t.sqlite3", bind="127.0.0.1", port=0, start_jobs=False)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def req(self, method, path, body=None):
        r = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None
                                   else None, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_settings_round_trip(self):
        self.assertEqual(self.req("GET", "/api/settings/gym")[1]["exists"], False)
        self.assertEqual(self.req("PUT", "/api/settings/gym", {"bar": 45, "pairs": {"5": 1}})[0], 200)
        self.assertEqual(self.req("GET", "/api/settings/gym")[1]["value"], {"bar": 45, "pairs": {"5": 1}})
        self.assertEqual(self.req("PUT", "/api/settings/secrets", {"x": 1})[0], 400)

    def test_session_keeps_band_and_extra_sets(self):
        doc = {"date": "2026-12-10", "session": "A", "updatedAt": "2026-12-10T12:00:00Z", "extraSets": {"curl": 1},
               "sets": [{"ex": "pullup", "n": 1, "reps": 8, "band": "assisted", "rir": 2}]}
        self.assertEqual(self.req("PUT", "/api/strength/sessions/2026-12-10-A", doc)[1]["status"], "saved")
        s = self.req("GET", "/api/strength/sessions?source=log&limit=5")[1][0]
        self.assertEqual(s["sets"][0]["assist"], "assisted")
        self.assertEqual(s["app_state"], {"extraSets": {"curl": 1}})
        self.assertEqual(self.req("GET", "/api/strength/sessions?source=fitbod")[1], [])

    def test_test_sessions_are_kept_apart_and_deletable(self):
        real = {"date": "2026-12-12", "session": "A", "updatedAt": "2026-12-12T20:00:00Z", "ramps": {"squat": True},
                "sets": [{"ex": "squat", "n": 1, "w": 78.5, "reps": 8, "rir": 2}]}
        test = dict(real, source="test", updatedAt="2026-12-12T21:00:00Z")
        self.assertEqual(self.req("PUT", "/api/strength/sessions/2026-12-12-A", real)[1]["status"], "saved")
        self.assertEqual(self.req("PUT", "/api/strength/sessions/2026-12-12-A-test", test)[1]["status"], "saved")
        logs = self.req("GET", "/api/strength/sessions?source=log")[1]
        self.assertEqual([s["id"] for s in logs], ["2026-12-12-A"])
        self.assertEqual(logs[0]["app_state"]["ramps"], {"squat": True})
        self.assertEqual([s["id"] for s in self.req("GET", "/api/strength/sessions?source=test")[1]], ["2026-12-12-A-test"])
        conn = db.connect(self.tmp / "t.sqlite3")
        week = [w for w in metrics.weekly(conn, "2026-12-12") if w["week"] == "2026-12-07"][0]
        self.assertEqual(week["strength_sessions"], 1)
        repo = self.tmp / "repo"
        export.write_files(conn, repo)
        self.assertNotIn("A-test", (repo / "strength" / "sessions.csv").read_text())
        self.assertNotIn("A-test", (repo / "strength" / "sets.csv").read_text())
        conn.close()
        self.assertEqual(self.req("DELETE", "/api/strength/sessions/2026-12-12-A-test")[1], {"status": "deleted"})
        self.assertEqual(self.req("DELETE", "/api/strength/sessions/2026-12-12-A-test")[0], 404)
        self.assertEqual(self.req("GET", "/api/strength/sessions?source=test")[1], [])
        bad = dict(real, ramps={"squat": "yes"})
        self.assertEqual(self.req("PUT", "/api/strength/sessions/2026-12-13-A", bad)[0], 400)

    def test_step_up_box_height_is_kept_and_exported(self):
        doc = {"date": "2026-12-19", "session": "B", "updatedAt": "2026-12-19T20:00:00Z", "box": {"stepup": 18},
               "sets": [{"ex": "stepup", "n": 1, "w": 25, "reps": 9, "rir": 2}]}
        self.assertEqual(self.req("PUT", "/api/strength/sessions/2026-12-19-B", doc)[1]["status"], "saved")
        s = self.req("GET", "/api/strength/sessions?source=log&limit=5")[1][0]
        self.assertEqual(s["app_state"]["box"], {"stepup": 18})
        conn = db.connect(self.tmp / "t.sqlite3")
        repo = self.tmp / "repo"
        export.write_files(conn, repo)
        conn.close()
        lines = (repo / "strength" / "sessions.csv").read_text().splitlines()
        self.assertTrue(lines[0].endswith(",source,extras"))
        self.assertIn('"{""box"":{""stepup"":18}}"', lines[1])
        for box in ({"stepup": "18"}, {"stepup": 60}, {"no such key!": 18}, [18]):
            self.assertEqual(self.req("PUT", "/api/strength/sessions/2026-12-20-B", dict(doc, box=box))[0], 400, box)

    def test_closed_out_session_keeps_its_close_time(self):
        doc = {"date": "2026-12-12", "session": "A", "updatedAt": "2026-12-12T20:50:00Z",
               "finishedAt": "2026-12-12T20:47:57Z", "closedAt": "2026-12-12T20:50:00Z",
               "sets": [{"ex": "curl", "n": 1, "w": 25, "reps": 8, "rir": 2}]}
        self.assertEqual(self.req("PUT", "/api/strength/sessions/2026-12-12-A", doc)[1]["status"], "saved")
        s = self.req("GET", "/api/strength/sessions?source=log&limit=5")[1][0]
        self.assertEqual(s["app_state"]["closedAt"], "2026-12-12T20:50:00Z")
        doc["closedAt"] = {"x": 1}
        self.assertEqual(self.req("PUT", "/api/strength/sessions/2026-12-12-A", doc)[0], 400)


if __name__ == "__main__":
    unittest.main()
