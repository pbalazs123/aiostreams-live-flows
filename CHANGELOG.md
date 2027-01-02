# Changelog

## Unreleased

- **New look:** a denser dashboard with a Night and a Day theme. One button in the header steps through System, Day and Night, and
  your browser remembers it. **Changed:** it starts on System, so a device in light mode now opens in Day
- The top row adds requests in the last 24 hours, and the addons' average response time and error rate
- "Server load and health" adds small charts of the last few minutes, the system load, and AIOStreams' own CPU and memory. The header
  shows how long AIOStreams has been running
- Filter streams by title, source, resolution or state. The resolution is read from the file name
- Click a stream, or a finished one, for its details
- "Export logs" saves a file for bug reports: figures, addon health and the events since you opened the page. It never has IP
  addresses, usernames, titles, source host names or account details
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
