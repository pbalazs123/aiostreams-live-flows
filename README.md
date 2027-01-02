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
  <a href="#-settings">Settings</a> •
  <a href="#-privacy-and-security">Privacy and Security</a> •
  <a href="#-troubleshooting">Troubleshooting</a>
</p>

---

<p align="center">
  <img src="assets/screenshots/dashboard-live.webp" alt="The dashboard running in demo mode: key figures, server load, addon health, the stream path and viewers update every 2 seconds, first in the Night theme and then in Day" width="900"/><br/>
  <i>Demo mode, recorded live. Every viewer, address and file here is simulated. The request chart, cache hit ratio, event loop lag and connection counts exist only in the demo</i>
</p>

## ✨ Features

| | |
|---|---|
| **Who is watching** | IP address, country flag, username, file, position, speed and state of every stream |
| **Where it comes from** | Streams grouped by source: debrid, Usenet or the addon's host name |
| **Traffic** | Speed over the last 15 minutes, and data served per day split by source. Page back 30 days at a time, as far as Live Flows has counted |
| **Addon health** | Requests, errors and response times from the last 24 hours. Failing addons show in the status at the top |
| **Filters and details** | Filter streams by title, source, resolution or state, and click one for its details. |
| **Log export** | A file for bug reports, without IPs, usernames, titles or host names |
| **TorBox (optional)** | With your TorBox API key: a TorBox tab with your plan and torrents, and a status light on the debrid bubble. Problems with TorBox's service, your key or your plan show in the status at the top. With a page password the tab also has TorBox's buttons: add, delete, rename, reannounce and download links |
| **Server usage** | The host's CPU, memory and disk usage, and AIOStreams' own share and uptime, with no agent to install |
| **Day and night** | Follows your system's theme, or pick one with the button in the header |
| **Phones and tablets** | A layout for small screens, and it can be installed as an app |
| **Survives restarts** | The chart and daily traffic are saved to a Docker volume |
| **History** | Recently finished streams, who watched them and how they ended |
| **Private by default** | Opens on the local machine only, loads nothing from outside, and has a server-side setting to hide viewers |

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

You need AIOStreams running in Docker, and password login turned on.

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
curl -fsSLO https://raw.githubusercontent.com/pbalazs123/aiostreams-live-flows/main/compose.yaml
curl -fsSL https://raw.githubusercontent.com/pbalazs123/aiostreams-live-flows/main/.env.example -o .env
chmod 600 .env
nano .env
```

Set `AIOSTREAMS_NETWORK` to the network from step 2, and set `AIOSTREAMS_USER` and `AIOSTREAMS_PASSWORD`.

**4. Start it:**

```bash
docker compose up -d
```

Open <http://127.0.0.1:8300> on that machine. On a remote server, use an SSH tunnel:
`ssh -L 8300:127.0.0.1:8300 you@server`.

To update, run `docker compose pull && docker compose up -d`. When the [changelog](CHANGELOG.md) says `compose.yaml` changed,
download it again first (or copy the change into your own). To remove it, run `docker compose down -v` (`-v` also deletes the
saved data), then remove the `liveflows` user from AIOStreams.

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
| `AIOSTREAMS_URL` | How this container reaches AIOStreams. Default `http://aiostreams:3000` |
| `AIOSTREAMS_NETWORK` | The Docker network the two share. Default `aiostreams_default` |
| `AIOSTREAMS_USER`, `AIOSTREAMS_PASSWORD` | The admin login. Required |
| `FLOWS_PASSWORD` | Asks for a password on the page. Any username works |
| `FLOWS_HOSTS` | Only needed without `FLOWS_PASSWORD`: the host names you open the page on, such as `flows.example.org`, separated by commas. IP addresses and `localhost` always work |
| `FLOWS_HIDE_VIEWERS` | `1` removes IPs, usernames, countries and filenames on the server, so no browser ever gets them |
| `TORBOX_API_KEY` | Optional. Your TorBox API key turns on the TorBox tab and status light. Read [TorBox](#torbox) first |
| `TORBOX_STATUS_PARTS` | Which parts of [TorBox's status page](https://status.torbox.app) count. Default `API,Database,Public torrents,Private torrents` |
| `FLOWS_SOURCE_NAMES` | Nicer source names, such as `debrid=TorBox,addon.example.org=My addon`. The keys are `debrid`, `usenet`, `other` or a host name |
| `FLOWS_DEMO` | `1` shows simulated data, never contacts AIOStreams and saves nothing |
| `FLOWS_DATA` | Folder for the saved data. Default `/data`. If it can't be written, Live Flows keeps running from memory and says so in the log |
| `TZ` | Time zone for the logs. The page uses your browser's time |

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

### TorBox

Optional, and off unless `TORBOX_API_KEY` is set. Once a minute Live Flows reads TorBox's public status page, which needs no key, and
with the key your account and your torrent list, for the status light and the warnings at the top of the main page. That page gets counts only, no names.

The **TorBox tab** lists your torrents and the queue, with names, files, sizes and state, like torbox.app. It reads them every
30 seconds while it is open.

- **The buttons need `FLOWS_PASSWORD`.** Add download (magnet or .torrent), delete, rename, reannounce, resume, start or remove from
  the queue, and download links change your TorBox account, so without a page password the tab is read only. Each button acts on
  one torrent; Live Flows never uses TorBox's "all" option. Deletes and adds are kept among the events in Export logs, without names.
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
- **Before you open the port or put it behind a reverse proxy:** set `FLOWS_PASSWORD`, and use HTTPS, because the password
  is sent with every request. There is no limit on password attempts, so a VPN or an access-controlled proxy is better
  than leaving it on the open internet.
- **Opening it on a host name without a password?** Add the name to `FLOWS_HOSTS`. Other names are refused, because another website
  could otherwise read the page through your browser (DNS rebinding).
- **To share the page with others,** set `FLOWS_HIDE_VIEWERS=1`. The button on the page only hides things on your screen. Source
  labels stay visible, and an addon on your own network shows its host name or IP there: rename it with `FLOWS_SOURCE_NAMES`.

### What it does and doesn't keep

- Stream URLs never reach the browser or the disk, only the source label.
- The last 15 minutes of the chart and the last 40 events are saved in the `live-flows-data` volume, in a file only its owner can read. **That file holds viewer IPs
  and filenames**, unless `FLOWS_HIDE_VIEWERS=1` is on. Turning that setting on also removes what was saved before.
- If that file is ever damaged, a copy is kept beside it as `state.json.bad`, except with `FLOWS_HIDE_VIEWERS=1`.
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

**Not tested yet:** the published image, `compose.yaml` and its volume on a real server; installing the app and the layout on real phones and tablets; arm64; real Usenet streams; debrid services other
than TorBox; other AIOStreams versions; login through OIDC.

---

## 🐛 Troubleshooting

**"AIOStreams refused the login"?** Check the user and password in `.env`, and that AIOStreams was recreated after you added the
user. Live Flows waits 5 minutes between attempts so it can't trip the login limit, so restart it after fixing this.

**"Password login is turned off in AIOStreams"?** Turn it on in AIOStreams' settings. Live Flows can't use OIDC.

**"This AIOStreams user is not an admin"?** Add `liveflows=admin` to `AIOSTREAMS_AUTH_PERMISSIONS` and recreate AIOStreams.

**"Can't reach AIOStreams"?** Check `AIOSTREAMS_NETWORK` and the container name in `AIOSTREAMS_URL`. Right after both start,
this can show for a few seconds: Live Flows tries again every 15 seconds until AIOStreams answers.

**"This host name isn't allowed"?** Set `FLOWS_PASSWORD`, or add the name in your address bar to `FLOWS_HOSTS`.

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
