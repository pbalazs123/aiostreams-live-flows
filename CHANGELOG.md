# Changelog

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
