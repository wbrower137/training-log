"""Withings: sign-in state, token storage and refresh, pulling weigh-ins, weekly body columns, export, the API."""
import base64
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from forge import config, db, export, metrics, server, withings

ORIGIN = "https://forge.example1.ts.net"


def grp(grpid, ts, weight_kg, fat_pct, category=1):
    return {"grpid": grpid, "date": ts, "category": category, "attrib": 0, "deviceid": "scale",
            "measures": [{"value": int(weight_kg * 1000), "unit": -3, "type": 1},
                         {"value": int(fat_pct * 10), "unit": -1, "type": 6},
                         {"value": 412, "unit": -1, "type": 170}]}


class FakeWithings:
    """Stands in for wbsapi.withings.net: records calls and answers token and getmeas requests."""
    def __init__(self, pages=()):
        self.calls, self.pages, self.n = [], list(pages), 0

    def __call__(self, path, params, token=None):
        self.calls.append((path, dict(params), token))
        if path == "/v2/oauth2":
            self.n += 1
            return {"userid": 42, "access_token": f"acc{self.n}", "refresh_token": f"ref{self.n}", "expires_in": 10800, "scope": "user.metrics"}
        if path == "/measure":
            return self.pages.pop(0)
        raise AssertionError(path)


class WithingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = db.connect(self.tmp / "t.sqlite3")
        self.addCleanup(self.conn.close)
        for k, v in {"WITHINGS_CLIENT_ID": "cid", "WITHINGS_SECRET": "sec", "WITHINGS_AUTH": self.tmp / "withings_auth.json",
                     "WITHINGS_REDIRECT": "https://example.github.io/training-log/withings/callback.html"}.items():
            p = mock.patch.object(config, k, v)
            p.start()
            self.addCleanup(p.stop)

    def test_state_carries_forge_origin_for_the_relay(self):
        with self.assertRaises(withings.WithingsError):
            withings.start_url("https://evil.example.com")
        with self.assertRaises(withings.WithingsError):
            withings.start_url("https://127.0.0.1")
        u = urllib.parse.urlparse(withings.start_url(ORIGIN))
        q = dict(urllib.parse.parse_qsl(u.query))
        self.assertEqual((u.netloc, q["response_type"], q["client_id"], q["scope"]), ("account.withings.com", "code", "cid", "user.info,user.metrics"))
        self.assertEqual(q["redirect_uri"], config.WITHINGS_REDIRECT)
        part = q["state"].split(".")[1]
        self.assertEqual(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode(), ORIGIN)  # what the relay page decodes

    def test_finish_saves_tokens_private_and_refresh_rotates_them(self):
        with self.assertRaises(withings.WithingsError):
            withings.finish("code", "never-issued")
        state = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(withings.start_url(ORIGIN)).query))["state"]
        fake = FakeWithings()
        with mock.patch.object(withings, "_post", fake):
            withings.finish("thecode", state)
            with self.assertRaises(withings.WithingsError):
                withings.finish("thecode", state)  # a state works once
            self.assertEqual(fake.calls[0][1]["grant_type"], "authorization_code")
            self.assertEqual(fake.calls[0][1]["redirect_uri"], config.WITHINGS_REDIRECT)
            self.assertEqual(os.stat(config.WITHINGS_AUTH).st_mode & 0o777, 0o600)
            self.assertEqual(withings.access_token(), "acc1")  # still fresh: no call
            self.assertEqual(len(fake.calls), 1)
            auth = json.loads(config.WITHINGS_AUTH.read_text())
            auth["expires_at"] = int(time.time()) + 60
            config.WITHINGS_AUTH.write_text(json.dumps(auth))
            self.assertEqual(withings.access_token(), "acc2")
            self.assertEqual((fake.calls[1][1]["grant_type"], fake.calls[1][1]["refresh_token"]), ("refresh_token", "ref1"))
            self.assertEqual(json.loads(config.WITHINGS_AUTH.read_text())["refresh_token"], "ref2")

    def test_signed_fallback_when_secret_form_refused(self):
        seen = []

        def post(path, params, token=None):
            seen.append((path, dict(params)))
            if path == "/v2/oauth2" and "client_secret" in params:
                raise withings.WithingsError("Withings status 342: bad")
            if path == "/v2/signature":
                return {"nonce": "n1"}
            return {"access_token": "a", "refresh_token": "r", "expires_in": 10800}
        with mock.patch.object(withings, "_post", post):
            withings._requesttoken({"grant_type": "refresh_token", "refresh_token": "x"})
        last = seen[-1][1]
        self.assertNotIn("client_secret", last)
        self.assertEqual(last["signature"], withings._sign("requesttoken", "cid", "n1"))

    def test_pull_pages_stores_values_and_weekly_columns(self):
        withings._save({"access_token": "a", "refresh_token": "r", "expires_in": 10800})
        t = 1797717300  # 2026-12-19 15:55 Chicago
        fake = FakeWithings([
            {"updatetime": t + 100, "more": 1, "offset": 2, "measuregrps": [grp(1, t - 86400 * 7, 90.0, 22.0), grp(9, t, 100.0, 99.0, category=2)]},
            {"updatetime": t + 100, "more": 0, "measuregrps": [grp(2, t, 89.0, 21.0)]}])
        with mock.patch.object(withings, "_post", fake):
            ok, added, msg = withings.run_once(self.conn)
        self.assertEqual((ok, added), (True, 2))  # the goal (category 2) is skipped
        self.assertEqual(fake.calls[0][1]["lastupdate"], 1)
        self.assertEqual(fake.calls[1][1]["offset"], 2)
        self.assertEqual(db.get_meta(self.conn, "withings_lastupdate"), str(t + 100))
        m = withings.measures(self.conn)
        self.assertEqual((m[0]["local_date"], m[0]["weight_kg"], m[0]["fat_pct"], m[0]["visceral_fat"]), ("2026-12-19", 89.0, 21.0, 41.2))
        week = {r["week"]: r for r in metrics.weekly(self.conn)}["2026-12-14"]
        self.assertEqual((week["weigh_ins"], week["weight_lb"], week["body_fat_pct"]), (1, 196.2, 21.0))
        self.assertEqual((week["visceral_fat"], week["standing_hr"], week["bp_readings"]), (41.2, None, 0))
        export.write_files(self.conn, self.tmp / "repo")
        lines = (self.tmp / "repo" / "body" / "measures.csv").read_text().splitlines()
        self.assertEqual(lines[0], "local_date,measured_at,grpid,type,name,value")
        self.assertEqual(len(lines), 1 + 6)

    def test_not_set_up_or_not_connected_just_skips(self):
        self.assertEqual(withings.run_once(self.conn), (True, 0, "not connected"))
        self.assertIsNone(db.last_run(self.conn, "withings"))


class WithingsApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for k, v in {"WITHINGS_CLIENT_ID": "cid", "WITHINGS_SECRET": "sec", "WITHINGS_AUTH": self.tmp / "withings_auth.json",
                     "WITHINGS_REDIRECT": "https://example.github.io/cb.html"}.items():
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

    def test_connect_redirects_and_callback_reports(self):
        code, headers, _ = self.get("/api/withings/connect")
        self.assertEqual(code, 302)
        self.assertTrue(headers["Location"].startswith("https://account.withings.com/oauth2_user/authorize2?"))
        code, _, body = self.get("/api/withings/connect", host="127.0.0.1:8095")
        self.assertEqual(code, 400)
        self.assertIn("ts.net", body)
        code, _, body = self.get("/api/withings/callback?error=access_denied&state=x")
        self.assertEqual(code, 400)
        self.assertIn("access_denied", body)
        code, _, body = self.get("/api/withings/status")
        st = json.loads(body)
        self.assertEqual((st["configured"], st["connected"], st["count"]), (True, False, 0))
        code, _, body = self.get("/api/body/measures")
        self.assertEqual(json.loads(body), [])


if __name__ == "__main__":
    unittest.main()
