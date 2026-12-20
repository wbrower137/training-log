# Installing on forge

About 20 minutes, all over SSH. Everything personal ends up in `~/training-log/data/`, which git ignores.

## 0. Check Docker Compose

```sh
docker compose version
```

If that fails: `sudo apt install docker-compose-v2`.

## 1. Get the code

```sh
cd ~
git clone https://github.com/wbrower137/training-log.git
cd training-log
mkdir -p data/ssh
id -u; id -g
```

If either number isn't 1000, create `.env` with `TL_UID=<uid>` and `TL_GID=<gid>` on separate lines.

## 2. Give forge write access to the private data repo

A deploy key works for that one repo only.

```sh
ssh-keygen -t ed25519 -N '' -C 'forge training-data' -f data/ssh/id_ed25519
cat data/ssh/id_ed25519.pub
```

On GitHub: **training-data → Settings → Deploy keys → Add deploy key**. Paste the line, tick **Allow write access**, save. Then:

```sh
GIT_SSH_COMMAND='ssh -i data/ssh/id_ed25519 -o IdentitiesOnly=yes -o UserKnownHostsFile=data/ssh/known_hosts -o StrictHostKeyChecking=accept-new' \
  git clone git@github.com:wbrower137/training-data.git data/training-data
```

## 3. Peloton login

Peloton has no public API, so the puller signs in the way Peloton's website does. A refresh token keeps your password off forge, so try that first.

**Refresh token (preferred).** On a computer, sign in at members.onepeloton.com and open the browser's developer tools:

- Chrome: View → Developer → Developer Tools.
- Safari: turn on Settings → Advanced → Show features for web developers, then Develop → Show Web Inspector.

Go to **Application** (Chrome) or **Storage** (Safari) → **Local Storage** → `https://members.onepeloton.com`. Find the key that starts with `@@auth0spajs@@`. Its value is JSON; copy the text of `body.refresh_token`.

```sh
(umask 077; printf '{"refresh_token": "%s"}\n' 'PASTE_TOKEN_HERE' > data/peloton_auth.json)
```

**Password (fallback, if Peloton still accepts it):**

```sh
(umask 077; printf '{"username": "%s", "password": "%s"}\n' 'you@example.com' 'PASSWORD' > data/peloton_auth.json)
```

Test the login:

```sh
docker compose build
docker compose run --rm training-log python -m forge.sync_peloton --check
```

It should print `Logged in as <username>; Peloton reports N workouts.` The puller saves each new token Peloton sends back, so this is normally a one-time step.

If you used the password route, the file now also holds a refresh token, and the password can come out. Stop the container first, because a running sync rewrites the file from memory:

```sh
docker compose stop
python3 -c "import json; print(sorted(json.load(open('data/peloton_auth.json'))))"   # look for refresh_token
python3 -c "import json, os; p = 'data/peloton_auth.json'; a = json.load(open(p)); [a.pop(k, None) for k in ('username', 'password')]; open(p, 'w').write(json.dumps(a, indent=2)); os.chmod(p, 0o600)"
docker compose run --rm training-log python -m forge.sync_peloton --check
docker compose start
```

If Peloton ever rejects the refresh token, put the password back the same way, log in once, and take it out again.

## 4. Start it

```sh
docker compose up -d
docker compose logs -f
```

Then load your Fitbod history (safe to run again; it replaces rather than duplicates):

```sh
docker compose exec training-log python -m forge.import_fitbod \
  /data/training-data/imports/fitbod/WorkoutExport-2026-12-09.csv --bar-offset 3.5
```

`--bar-offset 3.5` corrects the barbell lifts: Fitbod was set to a 25 lb bar, and the real bar weighs 28.5 lb. Dumbbell and bodyweight lifts are left as logged.

While you run Fitbod alongside the logger, you can export from Fitbod again later, save it under `data/training-data/imports/fitbod/`, and import the new file the same way. A day logged in both apps counts once in the metrics.

The first Peloton sync starts about 30 seconds after the container starts. It walks your whole Peloton history at 1-second resolution, which takes a few minutes. After that it checks every 30 minutes and only fetches completed workouts. Each new ride or uploaded session is exported to `training-data` and pushed within about a minute.

## 5. HTTPS over Tailscale

```sh
tailscale serve status
sudo tailscale serve --bg 8095
```

It prints the address, for example `https://forge.<your-tailnet>.ts.net/`.

- If `serve status` showed something already at the root, use a different port: `sudo tailscale serve --bg --https=8443 8095`.
- If it says HTTPS certificates aren't enabled, open the link it prints and turn them on (tailnet admin → DNS → HTTPS).

The app has no password of its own. The port is published on loopback only, so the Tailscale address is the only way in, and only your tailnet devices can use it.

On the iPhone:

1. Open the address in Safari, then **Share → Add to Home Screen**. The icon opens the logger full screen.
2. In the Tailscale app, go to your profile picture → **VPN On Demand** and add the `*.ts.net` hostname rule, so Tailscale switches on by itself when you open the logger.
3. In the logger, tap **More** and set your **FTP** near the bottom. Ride zones in the weekly metrics use it.

The logger works with no connection. Every set is saved on the phone first and uploads when forge is reachable; **More → Status** shows how many sessions are waiting, the last 10 sessions as forge stored them, whether the phone runs the same build as forge, and the last Peloton sync, GitHub copy and nightly snapshot. **More → History** shows workouts and rides week by week; **More → Progress** charts every lift.

## 6. Backups (borgmatic)

At 01:00 each night the server writes a consistent copy of the database to `data/backup/training.sqlite3`. Copying the live database file mid-write can capture a half-written state, so back up the snapshot and exclude the live file. Add to your borgmatic config:

```yaml
source_directories:
  - /home/<you>/training-log/data
exclude_patterns:
  - /home/<you>/training-log/data/training.sqlite3*
  - /home/<you>/training-log/data/peloton_auth.json
  - /home/<you>/training-log/data/withings_auth.json
  - /home/<you>/training-log/data/oura_auth.json
  - /home/<you>/training-log/data/ssh
```

The last two keep credentials out of the backup. They're quick to recreate after a restore: a new deploy key (step 2) and the Peloton login (step 3).

If borgmatic runs before 01:00, set `TL_BACKUP_HOUR` in `.env` to an earlier hour.

## 7. Healthchecks.io (optional)

Create two checks and put their ping URLs in `.env`, then run `docker compose up -d`:

| `.env` line | Period | Grace | Pinged |
|---|---|---|---|
| `TL_HC_PELOTON=https://hc-ping.com/...` | 30 min | 3 h | after every Peloton sync; a failed login pings `/fail` |
| `TL_HC_EXPORT=https://hc-ping.com/...` | 1 day | 6 h | after each export, and nightly even when nothing changed |

## Updating

```sh
cd ~/training-log && git pull && docker compose up -d --build
```

## When the Peloton login stops working

More → Status and the Healthchecks alert will say `Peloton login failed`. Repeat step 3 with a fresh refresh token, then run `docker compose restart`. Nothing is lost: the next sync picks up every workout completed in the meantime.

## Where your data goes

| Location | What |
|---|---|
| `data/training.sqlite3` | The store: the source of truth |
| `data/training-data/` | CSV export, pushed to the private GitHub repo with the deploy key |
| `data/backup/training.sqlite3` | Nightly snapshot for Borg |
| `data/peloton_auth.json`, `data/ssh/` | Credentials; mode 600, never leave forge (excluded from Borg in step 6) |

## 8. Withings scale (optional)

Forge pulls weigh-ins (weight, body fat, lean and muscle mass, and whatever else the scale sends) every hour.

1. **Turn on GitHub Pages** for the training-log repo (Settings → Pages → Deploy from a branch → `main`, `/docs`). That publishes `docs/withings/callback.html`, a relay page: Withings only redirects to a public https URL it can reach, and forge is tailnet-only, so Withings sends your browser to the relay, which forwards it to forge.
2. **Create an app** at https://developer.withings.com/dashboard/ and register the relay's URL, `https://<github user>.github.io/training-log/withings/callback.html`, as its redirect URL.
3. **Add the credentials to `.env`** on forge (and `TL_WITHINGS_REDIRECT=<that URL>` if your GitHub user isn't `wbrower137`):
   ```sh
   TL_WITHINGS_CLIENT_ID=...
   TL_WITHINGS_SECRET=...
   ```
   then `docker compose up -d --build`.
4. **Connect** from the gym log: More → Settings → Withings scale → Connect Withings. Use the app through its `https://….ts.net` address. After you approve, you land on a forge page saying it's connected, and the first pull starts.

The sign-in is saved in `data/withings_auth.json` (mode 600; add it to the Borg exclusions in step 6). Optional: `TL_HC_WITHINGS` pings Healthchecks after each pull; `TL_WITHINGS_MINUTES` changes the hourly interval (10 minutes at the least, Withings' limit).

## 9. Oura ring (optional)

Forge pulls sleep, readiness, activity, workouts, SpO2 and stress every hour, keeping each document whole (`oura_docs`), and charts sleep, overnight HRV and resting heart rate. Needs an active Oura Membership for Gen3 and later rings.

1. GitHub Pages must be on (step 8.1); it also serves `docs/oura/callback.html`, `docs/privacy.html` and `docs/terms.html`.
2. Register an API application at https://cloud.ouraring.com/oauth/applications. Website: the repo; privacy and terms: `https://<github user>.github.io/training-log/privacy.html` and `.../terms.html`; redirect URI: `https://<github user>.github.io/training-log/oura/callback.html`. Scopes: personal, daily, heartrate, workout, session, SpO2, stress, heart health.
3. Add `TL_OURA_CLIENT_ID=...` and `TL_OURA_SECRET=...` to `.env` (and `TL_OURA_REDIRECT` if your GitHub user isn't `wbrower137`), then `docker compose up -d --build`.
4. More → Settings → Oura ring → Connect Oura. The first pull reaches back to `TL_OURA_START` (default 2020-01-01) and can take a few minutes. `data/oura_auth.json` (mode 600) holds the sign-in; keep it out of Borg (step 6). Optional: `TL_HC_OURA`, `TL_OURA_MINUTES`.

## Security notes

- The server answers only to its `*.ts.net` name and loopback (`TL_ALLOWED_HOSTS` adds more, comma-separated, e.g. a monitor that calls it by another name; such a monitor otherwise gets HTTP 421).
- Writes (POST, PUT, DELETE) carrying a browser `Origin` from another site are refused, so a web page you happen to visit can't act on forge through your browser.
- Responses carry `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`; the container runs as your user with no Linux capabilities.
- Every credential (Peloton token, Withings and Oura sign-ins, the deploy key) lives in `data/`, which git ignores; `.env` holds the app IDs and secrets and is ignored too. Rebuild with `docker compose build --pull` now and then to pick up base-image security updates.

