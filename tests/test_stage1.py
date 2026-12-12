"""Stage 1 tests: Peloton client and sync against a fake Peloton, the HTTP API, and the export.

Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import json
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from forge import config, db, export, server, sync_peloton
from forge.peloton import Peloton, PelotonAuthError

T0 = 1765300000  # a fixed start time


def graph(seconds=600):
    power = [100.0] * 300 + [300.0] * 180 + [150.0] * (seconds - 480)
    return {
        "duration": seconds,
        "seconds_since_pedaling_start": list(range(seconds)),
        "segment_list": [{"name": "Warm Up", "start_time_offset": 0, "length": 300},
                         {"name": "Main", "start_time_offset": 300, "length": seconds - 300}],
        "metrics": [
            {"slug": "output", "values": power},
            {"slug": "cadence", "values": [85] * seconds},
            {"slug": "resistance", "values": [40] * seconds},
            {"slug": "speed", "values": [18.5] * seconds},
            {"slug": "heart_rate", "values": [120 + i // 10 for i in range(seconds)]},
        ],
    }


class FakePeloton:
    def __init__(self):
        self.valid_refresh = "R0"
        self.access = None
        self.issued = 0
        self.statuses = {"w3": "IN_PROGRESS", "w2": "COMPLETE", "w1": "COMPLETE", "w0": "COMPLETE"}
        self.detail_calls = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if body.get("grant_type") == "refresh_token" and body.get("refresh_token") == fake.valid_refresh:
                    fake.issued += 1
                    fake.access = f"A{fake.issued}"
                    fake.valid_refresh = f"R{fake.issued}"  # rotate, as Auth0 can
                    return self._send(200, {"access_token": fake.access, "id_token": "x",
                                            "refresh_token": fake.valid_refresh})
                return self._send(403, {"error": "invalid_grant"})

            def do_GET(self):
                if self.headers.get("Authorization") != f"Bearer {fake.access}":
                    return self._send(401, {"error": "unauthorized"})
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if u.path == "/api/me":
                    return self._send(200, {"id": "u1", "username": "rider", "total_workouts": 3})
                if u.path == "/api/user/u1/workouts":
                    if q.get("page") != "0":
                        return self._send(200, {"data": [], "page_count": 1})
                    return self._send(200, {"page_count": 1, "data": [
                        {"id": w, "status": fake.statuses[w]} for w in ("w3", "w2", "w1", "w0")]})
                if u.path == "/api/workout/w0":  # a Fitbod session Peloton imported from Apple Health
                    fake.detail_calls.append("w0")
                    return self._send(200, {"id": "w0", "status": "COMPLETE", "start_time": T0, "end_time": T0 + 4000,
                                            "fitness_discipline": "strength", "device_type": "apple_health",
                                            "is_peloton_originated_workout": False, "title": "Functional Strength Training"})
                if u.path in ("/api/workout/w1", "/api/workout/w2", "/api/workout/w3"):
                    wid = u.path.rsplit("/", 1)[1]
                    cycling = wid != "w1"
                    return self._send(200, {
                        "id": wid, "status": fake.statuses[wid], "start_time": T0, "end_time": T0 + 600,
                        "fitness_discipline": "cycling" if cycling else "strength",
                        "ftp_info": {"ftp": 220},
                        "ride": {"id": "r" + wid, "title": "20 min HIIT Ride" if cycling else "10 min Core",
                                 "instructor": {"name": "Someone"}, "duration": 600},
                        "overall_summary": {"calories": 250, "distance": 5.1},
                    })
                if u.path.endswith("/performance_graph"):
                    if "w1" in u.path:
                        return self._send(404, {"error": "no graph"})
                    assert q.get("every_n") == "1"
                    return self._send(200, graph())
                return self._send(404, {})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def client(self, auth_path):
        return Peloton(auth_path, api=self.url, token_url=self.url + "/oauth/token", pause=0)


class PelotonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.fake = FakePeloton()
        self.auth = self.tmp / "peloton_auth.json"
        self.auth.write_text(json.dumps({"refresh_token": "R0"}))
        self.conn = db.connect(self.tmp / "t.sqlite3")

    def tearDown(self):
        self.fake.httpd.shutdown()
        self.fake.httpd.server_close()

    def test_rotated_refresh_token_is_saved(self):
        c = self.fake.client(self.auth)
        c.me()
        saved = json.loads(self.auth.read_text())
        self.assertEqual(saved["refresh_token"], "R1")
        self.assertEqual(saved["access_token"], "A1")
        self.fake.access = "expired-on-server"  # next request gets a 401
        c.me()
        self.assertEqual(json.loads(self.auth.read_text())["refresh_token"], "R2")
        # A brand-new client reading the file still works: the stored token is the live one.
        self.fake.access = None
        self.fake.client(self.auth).me()

    def test_dead_token_gives_clear_error(self):
        self.auth.write_text(json.dumps({"refresh_token": "stale"}))
        with self.assertRaises(PelotonAuthError) as cm:
            self.fake.client(self.auth).me()
        self.assertIn("refresh token", str(cm.exception))

    def test_sync_stores_complete_workouts_at_one_second(self):
        c = self.fake.client(self.auth)
        self.assertEqual(sync_peloton.sync(self.conn, c, log=lambda *a, **k: None), 2)  # w3 is still in progress
        ride = dict(self.conn.execute("SELECT * FROM peloton_workouts WHERE id = 'w2'").fetchone())
        self.assertEqual(ride["n_samples"], 600)
        self.assertEqual(ride["best_180s_w"], 300.0)
        self.assertEqual(ride["work_kj"], 102.0)        # (100*300 + 300*180 + 150*120) J / 1000
        self.assertEqual(ride["avg_power"], 170.0)
        self.assertEqual(ride["max_hr"], 179.0)
        self.assertEqual(ride["ftp"], 220.0)
        self.assertEqual(ride["title"], "20 min HIIT Ride")
        seg = self.conn.execute("SELECT segment FROM peloton_samples WHERE workout_id='w2' AND t=301").fetchone()[0]
        self.assertEqual(seg, "Main")
        core = dict(self.conn.execute("SELECT * FROM peloton_workouts WHERE id = 'w1'").fetchone())
        self.assertEqual((core["n_samples"], core["discipline"]), (0, "strength"))
        self.assertIsNone(self.conn.execute("SELECT 1 FROM peloton_workouts WHERE id = 'w0'").fetchone())
        self.assertIn("not recorded by Peloton", self.conn.execute("SELECT reason FROM peloton_skipped WHERE id = 'w0'").fetchone()[0])
        self.assertEqual(sync_peloton.sync(self.conn, c), 0)  # nothing new
        self.assertEqual(self.fake.detail_calls, ["w0"])     # the skipped workout isn't fetched again
        self.fake.statuses["w3"] = "COMPLETE"
        self.assertEqual(sync_peloton.sync(self.conn, c), 1)  # picked up once finished

    def test_cleanup_of_outside_workouts_already_stored(self):
        sync_peloton.store_workout(self.conn, {"id": "old", "start_time": T0, "end_time": T0 + 60, "device_type": "apple_health",
                                               "is_peloton_originated_workout": False}, None)
        self.assertEqual(sync_peloton.drop_stored_outside_workouts(self.conn, log=lambda *a, **k: None), 1)
        self.assertIsNone(self.conn.execute("SELECT 1 FROM peloton_workouts WHERE id = 'old'").fetchone())
        self.assertEqual(sync_peloton.drop_stored_outside_workouts(self.conn, log=lambda *a, **k: None), 0)  # runs once

    def test_interrupted_backfill_resumes(self):
        c = self.fake.client(self.auth)
        pages = {0: [{"id": "w2", "status": "COMPLETE"}], 1: [{"id": "w1", "status": "COMPLETE"}]}
        calls = {"n": 0}

        def page(p, size):
            calls["n"] += 1
            if p == 1 and calls["n"] == 2:
                raise sync_peloton.PelotonError("HTTP 429", status=429)  # first run dies on page 2
            return {"data": pages.get(p, []), "page_count": 2}
        c.workouts_page = page
        with self.assertRaises(sync_peloton.PelotonError):
            sync_peloton.sync(self.conn, c, log=lambda *a, **k: None)
        # Page 1 now has nothing new, but the backfill isn't done, so the walk continues to page 2.
        self.assertEqual(sync_peloton.sync(self.conn, c, log=lambda *a, **k: None), 1)
        self.assertIsNotNone(self.conn.execute("SELECT value FROM meta WHERE key='peloton_backfill_done'").fetchone())


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.httpd, self.jobs = server.serve(self.tmp / "t.sqlite3", bind="127.0.0.1", port=0, start_jobs=False)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def req(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method,
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def doc(self, updated):
        return {"id": "2026-12-09-A", "date": "2026-12-09", "session": "A", "updatedAt": updated,
                "startedAt": "2026-12-09T12:00:00.000Z", "warm": ["McGill curl-up · 3 × 10 s holds"],
                "swaps": {"row": "chestrow"},
                "sets": [{"ex": "squat", "n": 1, "w": 95, "reps": 6, "rir": 2, "t": "2026-12-09T12:10:00.000Z"},
                         {"ex": "squat", "n": 2, "w": 95, "reps": 5, "rir": 2,
                          "pain": {"site": "low_back", "score": 1}, "t": "2026-12-09T12:13:00.000Z"}]}

    def test_session_round_trip_and_newer_edit_wins(self):
        code, body = self.req("PUT", "/api/strength/sessions/2026-12-09-A", self.doc("2026-12-09T12:20:00.500Z"))
        self.assertEqual((code, json.loads(body)["status"]), (200, "saved"))
        code, body = self.req("PUT", "/api/strength/sessions/2026-12-09-A", self.doc("2026-12-09T12:19:59Z"))
        self.assertEqual(json.loads(body)["status"], "stale")
        code, body = self.req("GET", "/api/strength/sessions?since=2026-12-01")
        s = json.loads(body)[0]
        self.assertEqual(len(s["sets"]), 2)
        self.assertEqual(s["sets"][1]["pain_site"], "low_back")
        self.assertEqual(s["warmup"], ["McGill curl-up · 3 × 10 s holds"])
        self.assertIsNotNone(self.jobs.export_due)  # an export is queued

    def test_bad_input_is_rejected(self):
        bad = self.doc("2026-12-09T12:20:00Z")
        bad["sets"][0]["pain"] = {"site": "nose", "score": 2}
        self.assertEqual(self.req("PUT", "/api/strength/sessions/2026-12-09-A", bad)[0], 400)
        self.assertEqual(self.req("PUT", "/api/strength/sessions/..%2Fx", self.doc("2026-12-09T12:20:00Z"))[0], 400)
        self.assertEqual(self.req("GET", "/api/strength/sessions?since=yesterday")[0], 400)

    def test_static_and_health(self):
        code, body = self.req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b"Training log", body)
        self.assertIn(b'<meta name="build" content="dev">', body)  # no build.json in a checkout
        self.assertEqual(self.req("GET", "/../forge/db.py")[0], 404)
        code, body = self.req("GET", "/api/health")
        self.assertEqual(json.loads(body)["counts"]["peloton_workouts"], 0)
        self.assertEqual(json.loads(body)["build"], {"commit": "dev"})

    def test_build_stamp(self):
        from forge import buildinfo
        repo = Path(__file__).resolve().parent.parent
        b = buildinfo.info(repo)
        head = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%h"], capture_output=True, text=True).stdout.strip()
        if head:
            self.assertEqual(b["commit"], head)
        self.assertEqual(buildinfo.info(self.tmp / "not-a-repo"), {"commit": "dev"})
        f = self.tmp / "build.json"
        f.write_text(json.dumps({"commit": "35e9e28", "subject": "Supersets", "built": "2026-12-12T21:00:00+00:00"}))
        old = config.BUILD_FILE
        config.BUILD_FILE = f
        try:
            httpd, _ = server.serve(self.tmp / "b.sqlite3", bind="127.0.0.1", port=0, start_jobs=False)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            page = urllib.request.urlopen(base + "/").read()
            self.assertIn(b'<meta name="build" content="35e9e28">', page)
            h = json.loads(urllib.request.urlopen(base + "/api/health").read())
            self.assertEqual(h["build"]["commit"], "35e9e28")
            httpd.shutdown()
            f.write_text(json.dumps({"commit": "<script>"}))
            self.assertEqual(server.build_info(), {"commit": "dev"})
        finally:
            config.BUILD_FILE = old


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.remote = self.tmp / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        self.repo = self.tmp / "training-data"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.repo)], check=True, capture_output=True)
        (self.repo / "README.md").write_text("data\n")
        for cmd in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
                    ["push", "-q", "origin", "HEAD:main"]):
            subprocess.run(["git", "-C", str(self.repo), *cmd], check=True, capture_output=True)
        self._key = config.SSH_KEY
        config.SSH_KEY = self.tmp / "no-key"
        self.conn = db.connect(self.tmp / "t.sqlite3")

    def tearDown(self):
        config.SSH_KEY = self._key

    def test_export_commits_only_on_change(self):
        fake = FakePeloton()
        auth = self.tmp / "a.json"
        auth.write_text(json.dumps({"refresh_token": "R0"}))
        sync_peloton.sync(self.conn, fake.client(auth))
        fake.httpd.shutdown()
        fake.httpd.server_close()
        server.save_session(self.conn, "2026-12-09-A", ApiTests.doc(None, "2026-12-09T12:20:00Z"))
        ok, msg = export.export(self.conn, self.repo, push=True)
        self.assertTrue(ok, msg)
        self.assertIn("pushed", msg)
        sets = (self.repo / "strength" / "sets.csv").read_text().splitlines()
        self.assertEqual(len(sets), 3)
        self.assertTrue(sets[1].startswith("2026-12-09,2026-12-09-A,A,squat,,1,95,6,,2,"), sets[1])
        streams = list((self.repo / "cardio" / "streams").rglob("*.csv"))
        self.assertEqual(len(streams), 1)
        self.assertEqual(len(streams[0].read_text().splitlines()), 601)
        log = subprocess.run(["git", "-C", str(self.remote), "log", "--oneline"], capture_output=True, text=True)
        self.assertEqual(len(log.stdout.splitlines()), 2)
        ok, msg = export.export(self.conn, self.repo, push=True)
        self.assertEqual(msg, "nothing changed")
        stale = self.repo / "cardio" / "streams" / "2026" / "2026-01-01_deadbeef.csv"  # a workout no longer stored
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("t\n")
        for cmd in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "older export"]):
            subprocess.run(["git", "-C", str(self.repo), *cmd], check=True, capture_output=True)
        ok, msg = export.export(self.conn, self.repo, push=True)
        self.assertFalse(stale.exists())
        self.assertIn("pushed", msg)


if __name__ == "__main__":
    unittest.main()
