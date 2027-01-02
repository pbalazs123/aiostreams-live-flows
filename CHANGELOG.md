# Changelog

## 0.6.0 (not released yet, planned for 2 January 2027)

### ⚠️ Before you update: change `.env`

Live Flows doesn't start until `.env` has these. Keep your other lines and stay in the folder you already use:

```bash
# The release to run. Use the compose.yaml of the same release.
FLOWS_VERSION=0.6.0
# Required now: the password for opening the page. Make one with: openssl rand -hex 24
FLOWS_PASSWORD=
# Required, and https:// now.
AIOSTREAMS_URL=https://aiostreams.example.org
# Only to stay on http://aiostreams:3000. Read "The connection to AIOStreams" in the README first.
#AIOSTREAMS_ALLOW_HTTP=1
# Only to keep TorBox's buttons and download links.
#TORBOX_CONTROLS=1
```

Then download this release's `compose.yaml`, because the old one doesn't pass these on. All steps are in the README under
[Update from 0.5.0 or older](README.md#%EF%B8%8F-update-from-050-or-older), and the way back is right below it. Your saved data stays in the same
`live-flows-data` volume, as long as you don't run `docker compose down -v`.

### What changed

- **`FLOWS_PASSWORD` is required.** The page shows who is watching what, so it no longer opens without a password. Only the demo does.
  `FLOWS_HOSTS` is no longer needed and can be removed
- **`AIOSTREAMS_URL` has to be `https://`,** because the admin login is sent over it. `AIOSTREAMS_ALLOW_HTTP=1` allows `http://`. There is no
  default address any more
- **TorBox's buttons and download links are off unless `TORBOX_CONTROLS=1`.** A page password alone no longer turns them on
- **Run without Docker, it only opens on this machine** unless `FLOWS_BIND` says otherwise. An image you build yourself from another Dockerfile
  needs `FLOWS_BIND=0.0.0.0`. On an address other devices can reach, the log now warns even with a password set
- **`compose.yaml` changed:** `FLOWS_VERSION` picks the image, it passes on `AIOSTREAMS_ALLOW_HTTP`, `TORBOX_CONTROLS` and `FLOWS_TRUSTED_PROXIES`, requires
  `AIOSTREAMS_URL` and `FLOWS_PASSWORD`, and no longer has `FLOWS_HOSTS`
- **`FLOWS_HIDE_VIEWERS=1` now cleans older saved data at the start:** viewers, their events and the side files of `state.json`. The chart and
  daily totals stay. **Changed:** hosts without a name in `FLOWS_SOURCE_NAMES` are now counted as "Other". The saved daily
  split moves to the names you use at that start, without counting anything twice. Earlier names and short host names become "Not split". That
  can't be undone, so set the names you want before updating. Backups and snapshots of the volume aren't cleaned
- **New limits:** 64 requests at the same time, 20 wrong page passwords per address in 5 minutes (100 from everyone), and 30 TorBox changes and links
  a minute. Behind a reverse proxy all visitors share one limit unless `FLOWS_TRUSTED_PROXIES` is set. All of them are in the README under
  "Limits on requests"
- Answers from AIOStreams and TorBox are read up to a size and time limit, and the page says when one was too large. One that is nested too deep
  is refused, because it could stop the whole program in the Docker image
- Several open TorBox tabs share one request to TorBox
- What the TorBox buttons send is checked completely before anything goes to TorBox: IDs, names, magnet links and the inside of `.torrent`
  files. Names and links that are too long are refused instead of cut off
- Renaming a torrent sends TorBox only its ID and the new name, so tags changed somewhere else in the meantime stay. New names follow TorBox's
  limits, 2 to 199 characters
- **The image** starts from a Python base pinned by digest and installs Alpine's security updates during every build. The amd64 and arm64 images are
  scanned, tested and started before they are published, and a serious problem that has a fix stops it. `latest` never goes back to an older release or build, and
  a numbered image is never replaced. Started by hand, the publishing workflow rebuilds the newest release, and
  only from `main`
- A saved file that can't be read is left alone instead of being replaced by an empty one
- Download links are now made with the same protected request as the other TorBox buttons, so another website can't trigger them
- An AIOStreams certificate that isn't trusted has its own message
- **New look:** a denser dashboard with a Night and a Day theme. One button in the header steps through System, Day and Night, and
  your browser remembers it. **Changed:** it starts on System, so a device in light mode now opens in Day
- The top row adds requests in the last 24 hours, and the addons' average response time and error rate
- "Server load and health" adds small charts of the last few minutes, the system load, and AIOStreams' own CPU and memory. The header
  shows how long AIOStreams has been running
- Filter streams by title, source, resolution or state. The resolution is read from the file name
- Click a stream, or a finished one, for its details
- "Export logs" saves a file for bug reports that is safe to post: figures, and the events since you opened the page as fixed messages. Addons
  and sources are numbered. It never has IP addresses, usernames, titles, host names, account details or raw error texts
- **Removed:** the TorBox panel on the main page, because the TorBox tab has your plan and torrents. Problems with TorBox still show in the
  status at the top and on the debrid bubble's light. With `FLOWS_HIDE_VIEWERS=1` there is no tab, so only those two remain
- **Removed:** "Recent events" and the explanation under the page. The events are still in "Export logs"
- "Recently finished" shows the last 5 streams
- Addon states are now called Online, Degraded and Failing. The limits are the same
- Installed as an app, the page fills the whole screen and keeps clear of notches. The scrollbar is hidden
- Live Flows reads one more AIOStreams feed, for the request count. It still changes nothing there
- The demo also shows a request pipeline, a cache hit ratio and a request chart. AIOStreams doesn't report these, so they are simulated
  and only in the demo

## 0.5.0 (26 December 2026)

- **Changed:** without `FLOWS_PASSWORD` the page only opens on an IP address, `localhost` or a name in the new `FLOWS_HOSTS` setting.
  Otherwise another website could read it through your browser. If you open it on a host name without a password, add that name
- **`compose.yaml` changed:** it now passes on `FLOWS_HOSTS` and `TORBOX_STATUS_PARTS`, which had no effect in `.env` before
- The page says so when its figures have stopped updating, instead of staying on "LIVE", and the container's health check fails
- One unexpected answer from AIOStreams no longer stops the whole page: only that part goes missing
- The TorBox panel no longer stops for good after a broken connection
- If AIOStreams accepts the login but refuses the session, Live Flows waits 5 minutes instead of logging in again and again
- A damaged data file no longer loses the daily traffic: the readable parts are used and a copy is kept
- After a failed read, the traffic, addon and server figures come back within 15 seconds instead of up to 5 minutes
- "Hide viewers and titles" also covers the TorBox tab and TorBox events
- TorBox status notices show in the TorBox panel again, and the tab keeps its "Read only" note
- Without a TorBox key the page no longer shows an empty TorBox panel
- Dates under "Traffic per day" are right in time zones behind UTC
- Addon names are escaped in the status light's text
- Idle connections close after 30 seconds, and an `AIOSTREAMS_URL` without `http://` is refused at startup
- Log lines have the date and time, so `TZ` now does something
- The monthly rebuild uses the latest release, not unreleased work

## 0.4.0 (30 November 2026)

- Traffic per day is split by source, and ‹ › page back 30 days at a time. Live Flows now keeps every day it has seen in the `/data`
  volume, because AIOStreams' API only gives the last 30. The split starts with the week AIOStreams still keeps per stream; older
  days show as "Not split"
- The same split for the last 30 days sits under "Total traffic"
- A TorBox tab, with `TORBOX_API_KEY` set: your plan, your torrents and the queue, with search, sort and filters. With
  `FLOWS_PASSWORD` set it also has TorBox's buttons: add download, delete, rename, reannounce, resume, queue and download links.
  Without a page password it is read only. With `FLOWS_HIDE_VIEWERS=1` there is no tab
- The TorBox panel lists your plan first
- "Recently finished" shows the username, as "Who is watching" does
- A viewer without a flag now lines up with the "Viewer" heading
- The log says at startup whether the TorBox panel is on. If it says off although your `.env` has `TORBOX_API_KEY`: you installed
  before 0.3.0, so your `compose.yaml` lacks the line `TORBOX_API_KEY: ${TORBOX_API_KEY:-}` under `environment:`. Add it, or
  download `compose.yaml` again, then run `docker compose up -d`

## 0.3.0 (15 November 2026)

- Optional TorBox panel: set `TORBOX_API_KEY` to see TorBox's service status, your plan and torrent counts, with a status light on the debrid bubble
- Failing addons now show in the status at the top and on the AIOStreams light, which turns amber for some errors
- If AIOStreams isn't up yet when Live Flows starts, it tries again in 15 seconds instead of 5 minutes
- "Path of a stream" is now called "Stream path"

## 0.2.0 (4 November 2026)

- A layout for phones and tablets, with flow stripes on phones
- Can be installed as an app (over HTTPS)
- The chart and recent events survive restarts, in a new Docker volume. If you use your own Compose file, add a volume at `/data`
- A status light on the AIOStreams bubble, and bubbles of equal height
- Shorter CPU usage text

## 0.1.0 (2 November 2026)

First version.

- Live viewers, sources, speed, addon health, server load, daily traffic and finished streams, from AIOStreams alone
- Demo mode with simulated data
- Page password and a server-side setting to hide viewers
- Docker image for amd64 and arm64, rebuilt monthly for new country data
