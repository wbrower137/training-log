"""The server refuses requests it shouldn't serve: unknown hosts, cross-site writes, paths outside app/."""
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from forge import server


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.httpd, _ = server.serve(self.tmp / "t.sqlite3", bind="127.0.0.1", port=0, start_jobs=False)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]

    def req(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        h = {"Host": "forge.example1.ts.net"}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        c.close()
        return out

    def test_unknown_host_refused(self):
        self.assertEqual(self.req("GET", "/api/health", {"Host": "evil.example.com"})[0], 421)
        self.assertEqual(self.req("GET", "/api/health", {"Host": "127.0.0.1:8095"})[0], 200)
        self.assertEqual(self.req("GET", "/api/health")[0], 200)

    def test_cross_site_writes_refused(self):
        code, _, _ = self.req("POST", "/api/withings/disconnect", {"Origin": "https://evil.example.com"})
        self.assertEqual(code, 403)
        code, _, _ = self.req("PUT", "/api/settings/maxhr", {"Origin": "https://evil.example.com", "Content-Type": "application/json"}, b"170")
        self.assertEqual(code, 403)
        code, _, _ = self.req("POST", "/api/withings/disconnect", {"Origin": "https://forge.example1.ts.net"})
        self.assertEqual(code, 200)
        self.assertEqual(self.req("POST", "/api/withings/disconnect")[0], 200)   # curl, the iOS app: no Origin

    def test_security_headers(self):
        _, h, _ = self.req("GET", "/api/health")
        self.assertEqual((h["X-Content-Type-Options"], h["X-Frame-Options"], h["Referrer-Policy"]), ("nosniff", "DENY", "no-referrer"))

    def test_no_files_outside_app(self):
        for p in ("/../forge/config.py", "/%2e%2e/forge/config.py", "/..%2fforge%2fconfig.py", "//etc/passwd", "/../../etc/passwd"):
            code, _, body = self.req("GET", p)
            self.assertNotIn(b"ALLOWED_HOSTS", body, p)
            self.assertNotIn(b"root:", body, p)
            self.assertIn(code, (400, 404), p)

    def test_ride_samples_route_only_takes_ids(self):
        self.assertEqual(self.req("GET", "/api/peloton/workouts/abc123/samples")[0], 200)
        self.assertEqual(self.req("GET", "/api/peloton/workouts/abc'--/samples")[0], 404)

    def test_errors_dont_leak_details(self):
        code, _, body = self.req("PUT", "/api/strength/sessions/x", {"Content-Type": "application/json"}, b"{not json")
        self.assertEqual(code, 400)
        self.assertNotIn(b"Traceback", body)
        self.assertNotIn(b"/srv", json.dumps(json.loads(body)).encode())


if __name__ == "__main__":
    unittest.main()


class TailscaleUserTests(unittest.TestCase):
    """With TL_ALLOWED_USERS set, only those Tailscale logins (as Serve reports them) get in."""

    def setUp(self):
        from forge import config
        self.config = config
        self.saved = set(config.ALLOWED_USERS)
        config.ALLOWED_USERS = {"bill@example.com"}
        self.addCleanup(lambda: setattr(config, "ALLOWED_USERS", self.saved))
        self.tmp = Path(tempfile.mkdtemp())
        self.httpd, _ = server.serve(self.tmp / "t.sqlite3", bind="127.0.0.1", port=0, start_jobs=False)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]

    req = SecurityTests.req
    SERVE = {"X-Forwarded-For": "100.101.102.103", "X-Forwarded-Host": "forge.example1.ts.net", "X-Forwarded-Proto": "https"}

    def test_allowed_login_gets_in(self):
        code, _, body = self.req("GET", "/api/health", dict(self.SERVE, **{"Tailscale-User-Login": "Bill@Example.com"}))
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["you"], "bill@example.com")

    def test_other_login_refused(self):
        for method, path in (("GET", "/api/health"), ("GET", "/api/body/measures"), ("GET", "/"), ("DELETE", "/api/strength/sessions/x")):
            code, _, body = self.req(method, path, dict(self.SERVE, **{"Tailscale-User-Login": "friend@example.com"}))
            self.assertEqual(code, 403, path)
            self.assertIn(b"friend@example.com", body)

    def test_through_serve_without_a_user_refused(self):
        # a tagged device: Serve forwards it but has no user to name
        self.assertEqual(self.req("GET", "/api/health", self.SERVE)[0], 403)

    def test_direct_local_request_allowed(self):
        # curl on forge itself: no Serve headers at all, from a local address
        self.assertEqual(self.req("GET", "/api/health", {"Host": "127.0.0.1:8095"})[0], 200)

    def test_headerless_request_from_elsewhere_refused(self):
        # a LAN device routing straight to the container sends no Serve headers either
        saved = set(self.config.LOCAL_PEERS)
        self.config.LOCAL_PEERS = {"172.30.95.1"}
        self.addCleanup(lambda: setattr(self.config, "LOCAL_PEERS", saved))
        self.assertEqual(self.req("GET", "/api/health", {"Host": "127.0.0.1:8095"})[0], 403)

    def test_empty_forwarded_header_still_counts_as_proxied(self):
        self.assertEqual(self.req("GET", "/api/health", {"X-Forwarded-For": ""})[0], 403)

    def test_negative_content_length_refused(self):
        code, _, _ = self.req("PUT", "/api/settings/maxhr", {"Content-Length": "-1", "Tailscale-User-Login": "bill@example.com", **self.SERVE})
        self.assertEqual(code, 400)


class BrowserPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.httpd, _ = server.serve(self.tmp / "t.sqlite3", bind="127.0.0.1", port=0, start_jobs=False)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]

    req = SecurityTests.req

    def test_pages_may_only_run_and_reach_forge(self):
        import base64
        import hashlib
        import re
        for page in ("/", "/cam.html"):
            code, h, body = self.req("GET", page)
            self.assertEqual(code, 200)
            csp = h["Content-Security-Policy"]
            self.assertIn("connect-src 'self'", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertNotIn("unsafe-eval'", csp.replace("wasm-unsafe-eval", ""))
            self.assertNotIn("https:", csp)
            self.assertNotIn("http:", csp)
            for script in re.findall(rb"<script>(.*?)</script>", body, re.S):
                digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
                self.assertIn(digest, csp, page + ": inline script not allowed by hash")
            self.assertNotIn(b"cdn.jsdelivr.net", body)
            self.assertNotIn(b"storage.googleapis.com", body)

    def test_api_and_other_files_lock_down(self):
        _, h, _ = self.req("GET", "/api/health")
        self.assertTrue(h["Content-Security-Policy"].startswith("default-src 'none'"))
        self.assertEqual(h["Cross-Origin-Resource-Policy"], "same-origin")
        _, h, _ = self.req("GET", "/sw.js")
        self.assertIn("connect-src 'self'", h["Content-Security-Policy"])   # the service worker can still fetch
        self.assertEqual(h["Cache-Control"], "no-cache")
