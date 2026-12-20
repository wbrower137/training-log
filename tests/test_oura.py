"""Oura: sign-in state, token storage and refresh, pulling documents, nights, weekly sleep columns, export, API."""
import base64
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.parse
from datetime import date
from pathlib import Path
from unittest import mock

from forge import config, db, export, metrics, oura, server

ORIGIN = "https://forge.example1.ts.net"


def sleep_doc(i, day, typ, total_s, hrv, rhr):
    return {"id": f"s{i}", "day": day, "type": typ, "bedtime_start": day + "T00:00:00-06:00", "total_sleep_duration": total_s,
            "time_in_bed": total_s + 1800, "deep_sleep_duration": 3600, "rem_sleep_duration": 5400, "light_sleep_duration": total_s - 9000,
            "awake_time": 1800, "efficiency": 90, "latency": 600, "lowest_heart_rate": rhr, "average_heart_rate": rhr + 6,
            "average_hrv": hrv, "average_breath": 14.5, "readiness": {"temperature_deviation": -0.1}}


class FakeOura:
    def __init__(self):
        self.calls = []

    def __call__(self, kind, params, token):
        self.calls.append((kind, dict(params), token))
        if kind == "sleep" and "next_token" not in params:
            return {"data": [sleep_doc(1, "2026-12-15", "long_sleep", 25200, 40, 52), sleep_doc(2, "2026-12-15", "late_nap", 1800, 30, 60)], "next_token": "p2"}
        if kind == "sleep":
            return {"data": [sleep_doc(3, "2026-12-16", "long_sleep", 21600, 44, 50), sleep_doc(4, "2026-12-16", "long_sleep", 3600, 20, 58)]}
        if kind == "daily_sleep":
            return {"data": [{"id": "ds1", "day": "2026-12-15", "score": 80}, {"id": "ds2", "day": "2026-12-16", "score": 74}]}
        if kind == "daily_readiness":
            return {"data": [{"id": "r1", "day": "2026-12-16", "score": 70}]}
        if kind == "daily_spo2":
            raise oura.OuraError("daily_spo2: HTTP 401")
        return {"data": []}


class OuraTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(self.conn.close)
        for k, v in {"OURA_CLIENT_ID": "cid", "OURA_SECRET": "sec", "OURA_AUTH": self.tmp / "oura_auth.json",
                     "OURA_REDIRECT": "https://example.github.io/training-log/oura/callback.html", "OURA_START": "2026-12-01"}.items():
            p = mock.patch.object(config, k, v)
            p.start()
            self.addCleanup(p.stop)

    def test_sign_in_and_refresh(self):
        u = urllib.parse.urlparse(oura.start_url(ORIGIN))
        q = dict(urllib.parse.parse_qsl(u.query))
        self.assertEqual((u.netloc, u.path, q["client_id"], q["redirect_uri"]), ("cloud.ouraring.com", "/oauth/authorize", "cid", config.OURA_REDIRECT))
        part = q["state"].split(".")[1]
        self.assertEqual(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode(), ORIGIN)
        with self.assertRaises(oura.OuraError):
            oura.start_url("https://evil.example.com")
        seen = []

        def tok(params):
            seen.append(params)
            n = len(seen)
            return {"access_token": f"a{n}", "refresh_token": f"r{n}", "expires_in": 86400}
        with mock.patch.object(oura, "_token_request", tok):
            oura.finish("code1", q["state"])
            with self.assertRaises(oura.OuraError):
                oura.finish("code1", q["state"])
            self.assertEqual(os.stat(config.OURA_AUTH).st_mode & 0o777, 0o600)
            self.assertEqual(oura.access_token(), "a1")
            auth = json.loads(config.OURA_AUTH.read_text())
            auth["expires_at"] = int(time.time())
            config.OURA_AUTH.write_text(json.dumps(auth))
            self.assertEqual(oura.access_token(), "a2")
        self.assertEqual((seen[0]["grant_type"], seen[0]["redirect_uri"]), ("authorization_code", config.OURA_REDIRECT))
        self.assertEqual((seen[1]["grant_type"], seen[1]["refresh_token"]), ("refresh_token", "r1"))
        self.assertEqual(json.loads(config.OURA_AUTH.read_text())["refresh_token"], "r2")

    def test_sync_nights_weekly_and_export(self):
        oura._save({"access_token": "a", "refresh_token": "r", "expires_in": 86400})
        fake = FakeOura()
        added, skipped = oura.sync(self.conn, today=date(2026, 12, 17), get=fake)
        self.assertEqual(skipped, ["daily_spo2"])
        self.assertEqual(added, 4 + 2 + 1)
        self.assertEqual(fake.calls[0][1], {"start_date": "2026-12-01", "end_date": "2026-12-18"})
        self.assertEqual(db.get_meta(self.conn, "oura_synced_through"), "2026-12-17")
        n = oura.nights(self.conn)
        self.assertEqual([x["day"] for x in n], ["2026-12-16", "2026-12-15"])
        self.assertEqual((n[0]["sleep_h"], n[0]["hrv"], n[0]["rhr"], n[0]["readiness"], n[0]["sleep_score"]), (6.0, 44, 50, 70, 74))
        self.assertEqual((n[1]["sleep_h"], n[1]["hrv"]), (7.0, 40))   # the nap doesn't count
        week = {r["week"]: r for r in metrics.weekly(self.conn, "2026-12-17")}["2026-12-14"]
        self.assertEqual((week["nights"], week["sleep_h"], week["sleep_hrv"], week["sleep_rhr"]), (2, 6.5, 42.0, 51.0))
        fake.calls.clear()
        oura.sync(self.conn, today=date(2026, 12, 18), get=fake)
        self.assertEqual(fake.calls[0][1]["start_date"], "2026-12-14")   # 3 days back from the last sync
        export.write_files(self.conn, self.tmp / "repo")
        self.assertEqual(len((self.tmp / "repo" / "oura" / "sleep.jsonl").read_text().splitlines()), 4)
        lines = (self.tmp / "repo" / "oura" / "nights.csv").read_text().splitlines()
        self.assertTrue(lines[0].startswith("day,"))
        self.assertTrue(lines[1].startswith("2026-12-15,"))

    def test_not_connected_skips(self):
        self.assertEqual(oura.run_once(self.conn), (True, 0, "not connected"))


class OuraApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for k, v in {"OURA_CLIENT_ID": "cid", "OURA_SECRET": "sec", "OURA_AUTH": self.tmp / "oura_auth.json",
                     "OURA_REDIRECT": "https://example.github.io/cb.html"}.items():
            p = mock.patch.object(config, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.httpd, _ = server.serve(self.tmp / "t.sqlite3", bind="127.0.0.1", port=0, start_jobs=False)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]

    def get(self, path, host="forge.example1.ts.net"):
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        c.request("GET", path, headers={"Host": host})
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read().decode()

    def test_routes(self):
        code, headers, _ = self.get("/api/oura/connect")
        self.assertEqual(code, 302)
        self.assertTrue(headers["Location"].startswith("https://cloud.ouraring.com/oauth/authorize?"))
        code, _, body = self.get("/api/oura/callback?error=access_denied")
        self.assertEqual(code, 400)
        st = json.loads(self.get("/api/oura/status")[2])
        self.assertEqual((st["configured"], st["connected"], st["count"]), (True, False, 0))
        self.assertEqual(json.loads(self.get("/api/sleep/nights")[2]), [])


if __name__ == "__main__":
    unittest.main()
