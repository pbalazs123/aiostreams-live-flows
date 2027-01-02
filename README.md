<p align="center">
  <img src="assets/logo-256.png" alt="AIOStreams Live Flows logo" width="110"/>
</p>

<h1 align="center">AIOStreams Live Flows</h1>

<p align="center">
  <b>See who is streaming through your AIOStreams, right now</b><br/>
  One small container. It updates every 2 seconds and needs nothing besides AIOStreams. TorBox can be added.
</p>

<p align="center">
  <a href="https://github.com/pbalazs123/aiostreams-live-flows/tags"><img src="https://img.shields.io/github/v/tag/pbalazs123/aiostreams-live-flows?label=version" alt="Version"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"/></a>
  <img src="https://img.shields.io/badge/docker-amd64%20%7C%20arm64-2496ED?logo=docker&logoColor=white" alt="Docker: amd64 and arm64"/>
  <img src="https://img.shields.io/badge/AIOStreams-tested%20on%202.37.0-5b6b7f.svg" alt="Tested on AIOStreams 2.37.0"/>
  <img src="https://img.shields.io/badge/status-early%20testing-orange.svg" alt="Status: early testing"/>
</p>

<p align="center">
  <a href="#-features">Features</a> •
  <a href="#-try-it">Try It</a> •
  <a href="#-install">Install</a> •
  <a href="#%EF%B8%8F-settings">Settings</a> •
  <a href="#-privacy-and-security">Privacy and Security</a> •
  <a href="#-troubleshooting">Troubleshooting</a>
</p>

---

> [!IMPORTANT]
> **This page is for 0.6.0.** Coming from 0.5.0 or older? It needs [a few changes first](#%EF%B8%8F-update-from-050-or-older).
> If the 0.6.0 files or image can't be downloaded yet, they are still being published: wait, or [install 0.5.0](#install-050-the-previous-release).

<p align="center">
  <img src="assets/screenshots/dashboard-live.webp" alt="The dashboard running in demo mode: key figures, server load, addon health, the stream path and viewers update every 2 seconds, first in the Night theme and then in Day" width="900"/><br/>
  <i>0.6.0 in demo mode, recorded live. Every viewer, address and file here is simulated. The request chart, cache hit ratio, event loop lag and connection counts exist only in the demo</i>
</p>

## ✨ Features

| | |
|---|---|
| **Who is watching** | IP address, country flag, username, file, position, speed and state of every stream |
| **Where it comes from** | Streams grouped by source: debrid, Usenet or the addon's host name |
| **Traffic** | Speed over the last 15 minutes, and data served per day split by source. Page back 30 days at a time, as far as Live Flows has counted |
| **Addon health** | Requests, errors and response times from the last 24 hours. Failing addons show in the status at the top |
| **Filters and details** | Filter streams by title, source, resolution or state, and click one for its details. |
| **Log export** | A file for bug reports, that is safe to post: figures, times and fixed messages. Addons and sources are numbered, and IPs, usernames, titles, host names and raw error texts are left out |
| **TorBox (optional)** | With your TorBox API key: a TorBox tab with your plan and torrents, and a status light on the debrid bubble. Problems with TorBox's service, your key or your plan show in the status at the top. With `TORBOX_CONTROLS=1` the tab also has TorBox's buttons: add, delete, rename, reannounce and download links |
| **Server usage** | The host's CPU, memory and disk usage, and AIOStreams' own share and uptime, with no agent to install |
| **Day and night** | Follows your system's theme, or pick one with the button in the header |
| **Phones and tablets** | A layout for small screens, and it can be installed as an app |
| **Survives restarts** | The chart and daily traffic are saved to a Docker volume |
| **History** | Recently finished streams, who watched them and how they ended |
| **Private by default** | Needs a password, opens on the local machine only, loads nothing from outside, and has a server-side setting to hide viewers |

---

## 🚀 Try It

Demo mode needs no AIOStreams and uses simulated data. It also shows a request pipeline, a cache hit ratio and a request chart, which
a real install doesn't have because AIOStreams doesn't report them:

```bash
docker run --rm -p 127.0.0.1:8300:8300 -e FLOWS_DEMO=1 ghcr.io/pbalazs123/aiostreams-live-flows:latest
```

Then open <http://127.0.0.1:8300>.

---

## 📦 Install

### Install 0.6.0

You need AIOStreams running in Docker with password login turned on, and an HTTPS address for it. Without HTTPS, read
[The connection to AIOStreams](#the-connection-to-aiostreams) first. Live Flows doesn't start until the address, the login and a page
password are set.

**1. Add an admin user for the dashboard.** In AIOStreams' `AIOSTREAMS_AUTH`, add a user with a long random password that
has no commas or colons. Read [The admin login](#the-admin-login) first.

```bash
AIOSTREAMS_AUTH=you:yourpassword,liveflows:a-long-random-password
```

If you use `AIOSTREAMS_AUTH_PERMISSIONS`, also add `liveflows=admin` there. Then recreate AIOStreams so it picks up the change.

**2. Find the Docker network AIOStreams is on:**

```bash
docker inspect aiostreams --format '{{range $name, $net := .NetworkSettings.Networks}}{{println $name}}{{end}}'
```

**3. Get the files and fill in `.env`:**

```bash
mkdir aiostreams-live-flows && cd aiostreams-live-flows
curl -fsSLO https://raw.githubusercontent.com/pbalazs123/aiostreams-live-flows/v0.6.0/compose.yaml
curl -fsSL https://raw.githubusercontent.com/pbalazs123/aiostreams-live-flows/v0.6.0/.env.example -o .env
chmod 600 .env
nano .env
```

Set all of these:

- `FLOWS_VERSION`: `0.6.0`, the image that belongs to this `compose.yaml`
- `AIOSTREAMS_URL`: AIOStreams' address, such as `https://aiostreams.example.org`
- `AIOSTREAMS_NETWORK`: the network from step 2
- `AIOSTREAMS_USER` and `AIOSTREAMS_PASSWORD`: the user from step 1
- `FLOWS_PASSWORD`: a new password for opening the page. `openssl rand -hex 24` makes a good one

**4. Start it:**

```bash
docker compose up -d
```

Open <http://127.0.0.1:8300> on that machine and enter `FLOWS_PASSWORD`. Any username works. On a remote server, use an SSH tunnel:
`ssh -L 8300:127.0.0.1:8300 you@server`, or [HTTPS at a reverse proxy](#keep-it-private).

To update later, set `FLOWS_VERSION` to the new release and run `docker compose pull && docker compose up -d`. When the [changelog](CHANGELOG.md) says
`compose.yaml` changed, download the new release's file first (or copy the change into your own). Coming from 0.5.0 or older? Follow
[these steps](#%EF%B8%8F-update-from-050-or-older). To remove it, run `docker compose down -v` (`-v` also deletes the saved data), then remove the
`liveflows` user from AIOStreams.

### Install 0.5.0 (the previous release)

Only for when 0.6.0 can't be downloaded yet. [Its own README](https://github.com/pbalazs123/aiostreams-live-flows/blob/v0.5.0/README.md) has its features and
settings. First do steps 1 and 2 of [Install 0.6.0](#install-060), which are the same. Then take 0.5.0's files and its own image. Don't use step 3 of the
0.5.0 README, because that downloads the files of a newer version:

```bash
mkdir aiostreams-live-flows && cd aiostreams-live-flows
curl -fsSL https://raw.githubusercontent.com/pbalazs123/aiostreams-live-flows/v0.5.0/compose.yaml | sed 's|aiostreams-live-flows:latest|aiostreams-live-flows:0.5.0|' > compose.yaml
curl -fsSL https://raw.githubusercontent.com/pbalazs123/aiostreams-live-flows/v0.5.0/.env.example -o .env
chmod 600 .env
nano .env
```

Set `AIOSTREAMS_NETWORK` to the network from step 2, `AIOSTREAMS_USER` and `AIOSTREAMS_PASSWORD` to the user from step 1, and `FLOWS_PASSWORD` to a new password for the
page. 0.5.0 also starts without `FLOWS_PASSWORD`, but then the page opens without one. Start it with `docker compose up -d` and open <http://127.0.0.1:8300>.

### ⬆️ Update from 0.5.0 or older

0.6.0 doesn't start without changes to `.env` and a new `compose.yaml`. Your saved chart and daily traffic stay: both versions use the same
`live-flows-data` volume. Do everything in the folder you installed it in, because Docker Compose names the volume after the folder. From
another one you start with an empty volume.

**1. Keep a copy of both files:**

```bash
cp compose.yaml compose.yaml.old && cp .env .env.old
```

**2. Edit your own `.env`.** Don't replace it with the example, which has no passwords in it.

| Line | What to do |
|---|---|
| `FLOWS_VERSION=0.6.0` | Add it. It picks the image that belongs to the `compose.yaml` of step 3 |
| `FLOWS_PASSWORD=` | Must have a value now. `openssl rand -hex 24` makes one |
| `AIOSTREAMS_URL=` | Change it to AIOStreams' `https://` address. To keep `http://aiostreams:3000`, leave that in and add `AIOSTREAMS_ALLOW_HTTP=1`, after reading [The connection to AIOStreams](#the-connection-to-aiostreams) |
| `TORBOX_CONTROLS=1` | Add it only if you want to keep TorBox's buttons and download links |
| `FLOWS_HOSTS=` | No longer needed, remove it |

**3. Download the `compose.yaml` of the same release:**

```bash
curl -fsSLO https://raw.githubusercontent.com/pbalazs123/aiostreams-live-flows/v0.6.0/compose.yaml
```

If you had changed `compose.yaml`, for example the port, make the same change in the new one. Or keep yours and copy the `image` line and the
lines `AIOSTREAMS_ALLOW_HTTP` and `TORBOX_CONTROLS` from the new one: settings in `.env` only work when `compose.yaml` uses them.

**4. Update, and check that it started.** The second line should show the tag `0.6.0`:

```bash
docker compose pull && docker compose up -d
docker compose images
docker compose logs --tail 20
```

Don't run `docker compose down -v`, which deletes the saved data. Keep the two `.old` files until you are sure you won't go back, then
delete them: `.env.old` holds your passwords.

With `FLOWS_VERSION` set you stay on that release. To follow the newest one and get the monthly rebuilds, which only `latest` has, remove the line.

### 🛡️ Security updates of the image

- **The Python base image is pinned by digest,** so a build always starts from the same, known base. Dependabot looks for a newer build of it every
  week and proposes it as a pull request. It reaches you with the next release.
- **Alpine's own updates are installed during every build.** The monthly rebuild of `latest` gets them without a new release. A numbered image such
  as `0.6.0` isn't rebuilt: update to a newer release for those.
- **Nothing is published without a scan and a test run.** The amd64 and arm64 images are scanned with [Grype](https://github.com/anchore/grype), then tested and started. Exactly those images are
  published. A high or critical problem that has a fix stops it; ones without a fix yet are listed. The results and the image digests are on
  the run's page under [Actions](https://github.com/pbalazs123/aiostreams-live-flows/actions/workflows/image.yml) for 90 days.

### ⏪ Go back to 0.5.0

In the same folder, put the old files back and name the old image, because 0.5.0's own `compose.yaml` asks for `latest`:

```bash
cp compose.yaml compose.yaml.new && cp .env .env.new
sed 's|aiostreams-live-flows:latest|aiostreams-live-flows:0.5.0|' compose.yaml.old > compose.yaml
cp .env.old .env
docker compose pull && docker compose up -d
docker compose images
```

- **Your saved data stays,** because 0.5.0 reads the same file in the same volume. Don't use `down -v` here either.
- **No `compose.yaml.old`?** Download [0.5.0's file](https://raw.githubusercontent.com/pbalazs123/aiostreams-live-flows/v0.5.0/compose.yaml) as `compose.yaml.old` first.
  Coming from another version, use its number in both places.
- **You also lose the new protections.** With an empty `FLOWS_PASSWORD`, 0.5.0 opens without a password. With one set, its TorBox buttons are on.

### 📱 Use it as an app

Phones only install a page as a proper app over **HTTPS**, so put it behind an HTTPS address that only you can reach first,
such as a VPN or an access-controlled proxy. See [Keep it private](#keep-it-private).

- **iPhone or iPad:** open it in Safari, then Share → **Add to Home Screen**.
- **Android:** open it in Chrome, then menu → **Add to Home screen** or **Install app**.

It shows live numbers only, so it has no offline mode.

---

## ⚙️ Settings

| Setting | What it does |
|---|---|
| `FLOWS_VERSION` | The release to run, such as `0.6.0`, without a `v`. Empty follows the newest one. Use the `compose.yaml` of the same release |
| `AIOSTREAMS_URL` | AIOStreams' HTTPS address, such as `https://aiostreams.example.org`. Required |
| `AIOSTREAMS_ALLOW_HTTP` | `1` allows an `http://` address. Off by default. Read [The connection to AIOStreams](#the-connection-to-aiostreams) first |
| `AIOSTREAMS_NETWORK` | The Docker network the two share. Default `aiostreams_default` |
| `AIOSTREAMS_USER`, `AIOSTREAMS_PASSWORD` | The admin login. Required |
| `FLOWS_PASSWORD` | The password for opening the page. Any username works. Required, except in demo mode |
| `FLOWS_TRUSTED_PROXIES` | Optional, for a reverse proxy: its address or range, separated by commas. Read [Limits on requests](#limits-on-requests) first |
| `FLOWS_HIDE_VIEWERS` | `1` removes IPs, usernames, countries and filenames on the server, so no browser ever gets them, and cleans what was saved before. Sources without a name in `FLOWS_SOURCE_NAMES` become "Other" |
| `TORBOX_API_KEY` | Optional. Your TorBox API key turns on the TorBox tab and status light. Read [TorBox](#torbox) first |
| `TORBOX_CONTROLS` | `1` turns on TorBox's buttons and download links for everyone with the page password. Off by default |
| `TORBOX_STATUS_PARTS` | Which parts of [TorBox's status page](https://status.torbox.app) count. Default `API,Database,Public torrents,Private torrents` |
| `FLOWS_SOURCE_NAMES` | Nicer source names, such as `debrid=TorBox,addon.example.org=My addon`. The keys are `debrid`, `usenet`, `other` or a host name |
| `FLOWS_DEMO` | `1` shows simulated data, never contacts AIOStreams and saves nothing |
| `FLOWS_DATA` | Folder for the saved data. Default `/data`. If it can't be written, Live Flows keeps running from memory and says so in the log |
| `TZ` | Time zone for the logs. The page uses your browser's time |

Running `python app/live_flows.py` directly, without Docker, only this machine can open the page. `FLOWS_BIND` and `FLOWS_PORT` change the address
and the port. On an address other devices can reach, the log warns that the page password is sent unencrypted.

---

## 🔒 Privacy and Security

### The admin login

AIOStreams has no read-only role, so this login **could also stop streams, ban viewers or change settings**. Live Flows
only logs in and then reads six dashboard feeds, and [the code](app/live_flows.py) refuses any other path. The tests check
this, but you are still trusting this program with an admin login.

- **Use a separate user**, so you can remove it without touching anything else.
- **Check your other users.** If `AIOSTREAMS_AUTH_PERMISSIONS` and the older admin list aren't set, AIOStreams makes
  every user in `AIOSTREAMS_AUTH` an admin. That includes logins you only hand out for proxying, once password login is on.
  Limit them with, for example, `AIOSTREAMS_AUTH_PERMISSIONS=you=admin,liveflows=admin,friends=proxy`.

### The connection to AIOStreams

Every login sends the admin password to AIOStreams, and every read sends its session. So `AIOSTREAMS_URL` has to be `https://`, and its
certificate is always checked. Redirects are never followed.

- **Private certificate authority?** Mount its certificate into the container and set `SSL_CERT_FILE` to that path, both in a
  `compose.override.yaml`. With TorBox turned on, the file has to include the public authorities too.
- **No HTTPS address for AIOStreams?** Set `AIOSTREAMS_ALLOW_HTTP=1` and, for example, `AIOSTREAMS_URL=http://aiostreams:3000`. This is only
  safe while both containers are on the same machine and every container on that Docker network is one you trust: any of them could read the
  admin login. A network with only these two (and your proxy) is best. Never use it across machines or the internet.

### TorBox

Optional, and off unless `TORBOX_API_KEY` is set. Once a minute Live Flows reads TorBox's public status page, which needs no key, and
with the key your account and your torrent list, for the status light and the warnings at the top of the main page. That page gets counts only, no names.

The **TorBox tab** lists your torrents and the queue, with names, files, sizes and state, like torbox.app. It reads them every
30 seconds while it is open.

- **The buttons need `TORBOX_CONTROLS=1`.** Without it the tab is read only, and the server refuses changes and download links. With it you can
  add downloads (magnet or .torrent), delete, rename, reannounce, resume, start or remove from the queue, and get download links. Each button acts on
  one torrent; Live Flows never uses TorBox's "all" option. A new name has 2 to 199 characters, and a rename leaves the torrent's tags alone. Deletes and adds are kept among the events in Export logs, without names.
- **There is one password, so there are no separate roles.** Everyone who knows `FLOWS_PASSWORD` is the same user, and with `TORBOX_CONTROLS=1`
  all of them can use the buttons. If others may only look, leave it off on the page they use. Run a second Live Flows for yourself with its own
  container name, port, data volume and password, turn the buttons on there, and keep it behind its own login, such as an
  access-controlled proxy or a VPN.
- **The key is a full key.** TorBox has no read-only keys. It stays on the server and is never saved or sent to the browser.
  The code only makes the TorBox calls on its two lists (reads and changes), and the tests check this.
- **Torrent names show on the tab,** and they say what people watch. With `FLOWS_HIDE_VIEWERS=1` there is no tab.
- Your email never reaches the page.
- **The light goes on the debrid bubble.** AIOStreams doesn't say which debrid service a stream uses, so set
  `FLOWS_SOURCE_NAMES=debrid=TorBox` if TorBox is your only one.
- It is the only thing that makes Live Flows contact anything besides AIOStreams: `api.torbox.app` and `status.torbox.app`.

### Keep it private

The page shows your viewers' IP addresses and what they are watching, so treat it as personal data.

- **By default only the machine it runs on can open it.** The port is bound to `127.0.0.1`.
- **It always asks for `FLOWS_PASSWORD`.** Only the health check, the app's icons and its manifest open without it, and they hold
  nothing private.
- **From another device, use an SSH tunnel or HTTPS.** Live Flows itself only speaks HTTP and the password is sent with every request, so
  never open the port to the network. Keep it on `127.0.0.1` and let a reverse proxy on the same machine handle HTTPS. With Caddy that is:

  ```
  flows.example.org {
      reverse_proxy 127.0.0.1:8300
  }
  ```

- **Wrong passwords are limited,** see [Limits on requests](#limits-on-requests). A VPN or an access-controlled proxy is still better than leaving it
  on the open internet.
- **To share the page with others,** set `FLOWS_HIDE_VIEWERS=1`. The button on the page only hides things on your screen. Source
  labels stay visible, but only "Debrid", "Usenet" and the names in `FLOWS_SOURCE_NAMES`: every other host is counted as "Other", because
  a host name can give away your network.

### Limits on requests

These are fixed, and far above what the page needs: it asks for its figures every 2 seconds, and 20 open tabs are no problem.

| What | Limit | After that |
|---|---|---|
| Requests at the same time | 64, and 8 more that only answer `/health` | 503, then the connection is closed |
| Wrong page passwords from one address | 20 in 5 minutes | 429 for that address until the 5 minutes are over, also with the right password |
| Wrong page passwords from everyone | 100 in 5 minutes | 429 for addresses that didn't log in during the last 12 hours |
| TorBox changes and download links, everyone together | 30 a minute, 4 at the same time | 429. Reading the TorBox tab goes on |
| An uploaded `.torrent` | 5 MB, and it has to be a valid one | 400, and nothing is sent to TorBox |
| An answer from AIOStreams or TorBox | 16 MB (TorBox's status page 4 MB) | It is dropped, and the page says so |
| Time for a request to come in | 10 seconds, and 60 for an uploaded `.torrent` | The connection is closed |
| Time for an answer from AIOStreams or TorBox | 15 seconds, and 60 for a TorBox change | The page says it can't be reached |

A 429 says in `Retry-After` how many seconds to wait. The counts are only in memory, so a restart clears them.

**Visitors who reach Live Flows from the same address share one limit.** 20 wrong passwords by any of them lock all of them out for up to 5
minutes. Everyone behind one reverse proxy or SSH tunnel has the same address, and with Docker it can be so for everyone: depending on how Docker
is set up and how the port is published, connections can arrive from Docker's gateway instead of the visitor's own address. The
[Docker smoke test](docs/docker-smoke-test.md) shows how to see which address arrives. To limit each visitor separately:

- **Best: do it at the proxy,** which sees the real addresses. In nginx that is `limit_req_zone $binary_remote_addr` with `limit_req`, with room for
  a request every 2 seconds from each open tab. Caddy needs a plugin for it. Or use the proxy's own login, which also keeps guesses away from Live Flows.
- **Or set `FLOWS_TRUSTED_PROXIES`** to the proxy's address as it arrives at Live Flows. Live Flows then counts by the last address in
  `X-Forwarded-For` that isn't a trusted proxy. **This is only safe when Live Flows can't be reached except through that proxy,** and the proxy
  adds the visitor's address to that header itself. Anyone with another way in, such as another program on the same machine when
  Docker's gateway is the trusted address, could make up a new address for every guess.

The limit for everyone together, 100 in 5 minutes, always applies, also with `FLOWS_TRUSTED_PROXIES` set. Made-up addresses don't get around it, but
they can use it up, and then addresses that didn't log in lately have to wait.

### What it does and doesn't keep

- Stream URLs never reach the browser or the disk, only the source label.
- The last 15 minutes of the chart and the last 40 events are saved in the `live-flows-data` volume, in a file only its owner can read. **That file holds viewer IPs
  and filenames**, unless `FLOWS_HIDE_VIEWERS=1` is on.
- **Turning on `FLOWS_HIDE_VIEWERS=1` cleans what was saved before,** at the next start: viewers, their events and the side files
  `state.json.bad` and `state.json.tmp` go. The chart and daily totals stay, and the daily split
  changes as described below. If a file can't be cleaned, the log says which
  one, the page still doesn't show its contents, and Live Flows tries again every 30 seconds.
- **Set the names you want in `FLOWS_SOURCE_NAMES` before that first start.** The cleanup puts the saved split under the names of that moment, for
  good: once added together, the old breakdown can't be brought back. Only sums per day were saved, so where two labels may hold the same
  traffic it rather shows too little than counts anything twice:
  - Sources that share a name now are added up. If that name already has traffic on that day, the larger of the two counts.
  - Full host names without a name, such as `nas.example.org`, go to "Other" by the same rule.
  - Any other label, such as an earlier name or a short host name like `nas`, is taken out. That traffic shows as "Not split".
  - Changing a name later takes its older traffic out too, and a host you name later can be in both "Other" and its new name for the last week.
- **Backups and snapshots aren't cleaned.** Copies of the volume made by a backup tool, a snapshot or by hand keep the old data for as
  long as their own retention settings say. Delete those yourself if they matter.
- If that file is ever damaged, a copy is kept beside it as `state.json.bad`, except with `FLOWS_HIDE_VIEWERS=1`. If it can't be read at all, it is
  left alone and nothing is saved until the next start.
- Daily traffic, total and per source label, is saved there too and kept, so you can page back through it. It holds no viewer data.
- Your AIOStreams login is never saved.
- Country lookups use a copy of the DB-IP file inside the image, so viewer IPs aren't sent anywhere.
- Your TorBox key is never saved or sent to the browser.
- It has no telemetry and the page loads no outside fonts or scripts.
- The container runs as an unprivileged user on a read-only filesystem.

---

## 🚧 Limits

- **It only sees streams that go through AIOStreams:** its proxy or Usenet. A player connecting directly to a debrid service
  or addon doesn't appear.
- **It uses AIOStreams' internal dashboard API,** which isn't a public API and can change. If an update breaks it, the page says so.
- **AIOStreams doesn't say which debrid service a stream uses.** Those show as "Debrid", and `FLOWS_SOURCE_NAMES` can rename them.
- **Addon error counts come from AIOStreams' analytics,** and can miss some errors.
- **The split by source starts when Live Flows does.** AIOStreams' daily totals don't say where the bytes came from, and it keeps
  the per-stream history that does for only 7 days (`STREAMS_HISTORY_RETENTION_DAYS`). So on the first day the split covers the last
  week, and older days show as "Not split". A stream counts toward the day it started, so a split day can differ a little from the total.
- **Disk usage is for the disk holding AIOStreams' container.** It can read a little higher than `df`, because AIOStreams appears to count space reserved for root as used.
- **One AIOStreams instance.** Several replicas haven't been tried.

### 🧪 Testing

Tested on AIOStreams 2.37.0 behind its proxy, against one real server with debrid and addon streams, using read-only
calls on 2 November 2026. The tests cover the login rules, what reaches the browser and the error messages.

The TorBox figures were checked against one real TorBox account's answers on 15 November 2026.

The request count, AIOStreams' uptime and its own CPU and memory were written from AIOStreams 2.37.0's source code and haven't been checked against
a real server yet.

Before a release is published, GitHub starts its image on amd64 and arm64. It also updates a 0.5.0 to it with `compose.yaml` and goes back, on the same volume, with a mock
AIOStreams and made-up data.

**Not tested yet:** the published image on a real server with a real AIOStreams (the [Docker smoke test](docs/docker-smoke-test.md) lists what to check); installing the app and the layout on real phones and tablets; an arm64 device at home; real Usenet streams; debrid services other
than TorBox; other AIOStreams versions; login through OIDC.

---

## 🐛 Troubleshooting

**"AIOStreams refused the login"?** Check the user and password in `.env`, and that AIOStreams was recreated after you added the
user. Live Flows waits 5 minutes between attempts so it can't trip the login limit, so restart it after fixing this.

**"Password login is turned off in AIOStreams"?** Turn it on in AIOStreams' settings. Live Flows can't use OIDC.

**"This AIOStreams user is not an admin"?** Add `liveflows=admin` to `AIOSTREAMS_AUTH_PERMISSIONS` and recreate AIOStreams.

**"Can't reach AIOStreams"?** Check `AIOSTREAMS_NETWORK` and the container name in `AIOSTREAMS_URL`. Right after both start,
this can show for a few seconds: Live Flows tries again every 15 seconds until AIOStreams answers.

**It doesn't start and says something is missing?** Set what it names in `.env`, then run `docker compose up -d` again.

**"AIOSTREAMS_URL uses http://"?** Use AIOStreams' HTTPS address, or read [The connection to AIOStreams](#the-connection-to-aiostreams).

**"AIOStreams' HTTPS certificate isn't trusted"?** The address has to match the certificate, so use the name and not an IP address. For a private
certificate authority, see [The connection to AIOStreams](#the-connection-to-aiostreams).

**"AIOStreams accepts the login but refuses the session"?** Live Flows waits 5 minutes before the next login. Check that
`AIOSTREAMS_URL` points straight at AIOStreams, not at a proxy that changes cookies.

**"Live Flows has stopped updating"?** Restart the container. If it comes back, please open an issue with the log.

**"TorBox refused the API key"?** Copy the key again from TorBox's settings into `TORBOX_API_KEY`, then restart Live Flows.

**"answered in an unexpected way"?** AIOStreams probably changed its API. Please
[open an issue](https://github.com/pbalazs123/aiostreams-live-flows/issues) with the version shown in the message.

**Nobody shows up while someone is watching?** That stream probably isn't going through AIOStreams' proxy. See [Limits](#-limits).

**Everything else?** Run `docker logs aiostreams-live-flows`.

---

## 🤝 Support

This is a hobby project with no support promises, so an AIOStreams update can break it for a while. Issues and pull requests
are welcome.

## 🙏 Acknowledgments

- [IP Geolocation by DB-IP](https://db-ip.com) for the country data (CC BY 4.0)
- [flag-icons](https://github.com/lipis/flag-icons) for the flags (MIT, licence in [`app/flags`](app/flags/LICENSE))

AIOStreams Live Flows is unofficial and not affiliated with [AIOStreams](https://github.com/Viren070/AIOStreams).

## 📄 License

[MIT](LICENSE)

<p align="center"><a href="https://github.com/pbalazs123/aiostreams-live-flows/issues">Report a problem</a></p>
