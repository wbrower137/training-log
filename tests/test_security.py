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
