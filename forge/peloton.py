"""Minimal client for Peloton's unofficial API, standard library only.

Peloton publishes no API. These are the endpoints its own web app uses, as
documented by the open-source pylotoncycle project
(https://github.com/justmedude/pylotoncycle, BSD-2-Clause). This client follows
the same login flow with one difference: when Peloton returns a new refresh
token, it is saved, so a rotated token never leaves the stored one dead.

Login file (peloton_auth.json, mode 600) holds any of:
  {"refresh_token": "..."}            copied once from a signed-in browser
  {"username": "...", "password": "..."}  fallback, if Peloton still accepts it
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.onepeloton.com"
TOKEN_URL = "https://auth.onepeloton.com/oauth/token"
CLIENT_ID = "mgsmWCD0A8Qn6uz6mmqI6qeBNHH9IPwS"  # Peloton web app's public client id
REDIRECT_URI = "https://members.onepeloton.com/callback"
USER_AGENT = "training-log (personal data export)"


class PelotonAuthError(Exception):
    """Login failed; a person has to supply a fresh refresh token."""


class PelotonError(Exception):
    """Any other API failure."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Peloton:
    def __init__(self, auth_path, api=API, token_url=TOKEN_URL, pause=0.3, timeout=30):
        self.auth_path = Path(auth_path)
        self.api = api.rstrip("/")
        self.token_url = token_url
        self.pause = pause
        self.timeout = timeout
        if not self.auth_path.exists():
            raise PelotonAuthError(f"No Peloton login file at {self.auth_path}")
        self.auth = json.loads(self.auth_path.read_text())
        self.user_id = None

    # ---- auth ----
    def _save_auth(self):
        tmp = self.auth_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.auth, indent=2))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.auth_path)

    def _post_token(self, payload):
        req = urllib.request.Request(
            self.token_url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise PelotonAuthError(f"token endpoint returned HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise PelotonAuthError(f"token request failed: {e}") from None
        if not data.get("access_token"):
            raise PelotonAuthError("token response had no access_token")
        return data

    def refresh(self):
        data, errors = None, []
        if self.auth.get("refresh_token"):
            try:
                data = self._post_token({
                    "grant_type": "refresh_token",
                    "client_id": CLIENT_ID,
                    "refresh_token": self.auth["refresh_token"],
                    "redirect_uri": REDIRECT_URI,
                })
            except PelotonAuthError as e:
                errors.append(f"refresh token: {e}")
        if data is None and self.auth.get("username") and self.auth.get("password"):
            try:
                data = self._post_token({
                    "grant_type": "password",
                    "client_id": CLIENT_ID,
                    "scope": "offline_access openid",
                    "username": self.auth["username"],
                    "password": self.auth["password"],
                })
            except PelotonAuthError as e:
                errors.append(f"password: {e}")
        if data is None:
            raise PelotonAuthError(
                "Peloton login failed (" + "; ".join(errors or ["no credentials in the login file"]) + "). "
                "Copy a fresh refresh token into the login file; see INSTALL.md."
            )
        self.auth["access_token"] = data["access_token"]
        if data.get("refresh_token"):  # Peloton may rotate it; keep the new one
            self.auth["refresh_token"] = data["refresh_token"]
        self.auth["refreshed_at"] = datetime.now(timezone.utc).isoformat()
        self._save_auth()

    # ---- requests ----
    def get(self, path, params=None, _retried=False):
        if not self.auth.get("access_token"):
            self.refresh()
        url = self.api + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + self.auth["access_token"],
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read().decode()
        except urllib.error.HTTPError as e:
            if e.code == 401 and not _retried:
                self.refresh()
                return self.get(path, params, _retried=True)
            raise PelotonError(f"HTTP {e.code} for {path}", status=e.code) from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise PelotonError(f"request failed for {path}: {e}") from None
        finally:
            if self.pause:
                time.sleep(self.pause)
        try:
            return json.loads(body)
        except ValueError:
            raise PelotonError(f"non-JSON response for {path}") from None

    def me(self):
        data = self.get("/api/me")
        self.user_id = data["id"]
        return data

    def workouts_page(self, page=0, limit=50):
        if not self.user_id:
            self.me()
        return self.get(f"/api/user/{self.user_id}/workouts",
                        {"sort_by": "-created", "page": page, "limit": limit, "joins": "ride,ride.instructor"})

    def workout(self, workout_id):
        return self.get(f"/api/workout/{workout_id}", {"joins": "ride,ride.instructor"})

    def performance_graph(self, workout_id, every_n=1):
        return self.get(f"/api/workout/{workout_id}/performance_graph", {"every_n": every_n})
