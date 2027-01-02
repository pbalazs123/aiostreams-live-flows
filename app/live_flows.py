#!/usr/bin/env python3
"""AIOStreams Live Flows: polls AIOStreams' dashboard feed every 2 s and serves a live page. Standard library only.

AIOStreams has no read-only role, so the login this uses could also stop streams or ban users. The only POST this program
ever sends is the login itself: everything else goes through aio_get, which refuses any path outside READS.

TorBox (optional, TORBOX_API_KEY): a separate thread reads TorBox's public status page and, with the key, only GETs the
account and the torrent list once a minute for the panel, which gets counts only. The TorBox tab lists the torrents with their
names and, only when FLOWS_PASSWORD is set, TorBox's own controls: reannounce, resume, rename, delete, queue start/remove, add
by magnet or .torrent, and download links. Every TorBox call goes through torbox_get or torbox_send, which refuse paths
outside TORBOX_READS and TORBOX_WRITES. Never the "all" flag: one item per request. The key never reaches the browser.
With FLOWS_HIDE_VIEWERS on there is no tab, since torrent names say what people watch.

Traffic per day: AIOStreams' API only gives the current 30 days and doesn't say which source the bytes came from. Live Flows
keeps every day it sees, and splits each day by source label from the finished streams in AIOStreams' history (kept 7 days by
default) plus the streams still playing. Days from before it started counting stay unsplit.

History, events and the daily figures are saved to FLOWS_DATA every 30 s and on shutdown. Stream URLs never reach the browser or the disk, only a source label.
"""
import base64
import binascii
import collections
import hashlib
import functools
import hmac
import http.client
import http.server
import ipaddress
import json
import os
import re
import signal
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TESTED_VERSION = "2.37.0"
STEP = 2
POINTS = 450
SAVE_EVERY = 30
RETRY_FAILED = 15               # a read that failed is tried again this soon, however long a good answer is kept
STALLED = 120                   # /health fails when no reading has finished for this long
ICONS = ("/icons/icon-180.png", "/icons/icon-192.png", "/icons/icon-512.png")
LOGIN_RETRY = 300
LOGIN_RETRY_UNREACHABLE = 15   # AIOStreams not listening yet, e.g. both just started
DAY_MS = 86400000
SPLIT_EVERY = 300
SPLIT_DAYS = 8                  # AIOStreams keeps finished streams 7 days unless STREAMS_HISTORY_RETENTION_DAYS says otherwise
SPLIT_PAGE = 500                # the most AIOStreams returns at once
SPLIT_PAGES = 10
READS = (
    "/dashboard/streams/live",
    "/dashboard/streams/history?limit=8",
    "/dashboard/streams/bandwidth?window=30d",
    "/dashboard/analytics/addons?range=24h",
    "/dashboard/analytics/overview",
    "/dashboard/system",
) + tuple(f"/dashboard/streams/history?limit={SPLIT_PAGE}&offset={i * SPLIT_PAGE}" for i in range(SPLIT_PAGES))


def env_on(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def log(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S %z"), text, flush=True)


def parse_list(raw):
    return [p.strip() for p in raw.split(",") if p.strip()]


def parse_names(raw):
    """FLOWS_SOURCE_NAMES: debrid=TorBox,addon.example.org=My addon"""
    return {k.strip().lower(): v.strip() for k, v in (p.split("=", 1) for p in raw.split(",") if "=" in p)}


AIO_URL = os.environ.get("AIOSTREAMS_URL", "").strip().rstrip("/")
AIO_USER = os.environ.get("AIOSTREAMS_USER", "")
AIO_PASSWORD = os.environ.get("AIOSTREAMS_PASSWORD", "")
DEMO = env_on("FLOWS_DEMO")
HIDE = env_on("FLOWS_HIDE_VIEWERS")
PAGE_PASSWORD = os.environ.get("FLOWS_PASSWORD", "")
SOURCE_NAMES = parse_names(os.environ.get("FLOWS_SOURCE_NAMES", ""))
BIND = os.environ.get("FLOWS_BIND", "0.0.0.0")
# Host names the page may be opened on without a page password, see host_allowed.
HOSTS = {h.lower() for h in parse_list(os.environ.get("FLOWS_HOSTS", ""))}
PORT = int(os.environ.get("FLOWS_PORT", "8300"))
DATA_FILE = os.path.join(os.environ.get("FLOWS_DATA", "/data"), "state.json")
TORBOX_KEY = os.environ.get("TORBOX_API_KEY", "").strip()
# Parts of TorBox's status page that streaming from TorBox depends on.
TORBOX_PARTS = parse_list(os.environ.get("TORBOX_STATUS_PARTS", "")) or ["API", "Database", "Public torrents", "Private torrents"]
TORBOX_API = "https://api.torbox.app/v1/api"
TORBOX_STATUS = "https://status.torbox.app/index.json"
TORBOX_READS = ("/user/me", "/torrents/mylist", "/queued/getqueued", "/torrents/requestdl")
TORBOX_WRITES = ("/torrents/controltorrent", "/queued/controlqueued", "/torrents/edittorrent", "/torrents/createtorrent")
TORBOX_TORRENT_OPS = ("reannounce", "resume", "delete")
TORBOX_QUEUE_OPS = ("start", "delete")
TAB_CACHE = 30
TORBOX_EVERY = 60
TORBOX_PLANS = {0: "Free", 1: "Essential", 2: "Pro", 3: "Standard"}

history = collections.deque(maxlen=POINTS)
events = collections.deque(maxlen=40)
state = {"ready": False}
lock = threading.Lock()
demo = None
_cache = {}
_geo = {}
_seen = {"viewers": {}, "feed_ok": None}
_aio = {"cookie": None, "retry": 0, "error": None}
_save_failed = {"said": False}
_save_lock = threading.Lock()
_beat = {"at": time.monotonic()}  # when the last reading finished
_problems = set()
UNREACHABLE = "Can't reach AIOStreams at AIOSTREAMS_URL"
BAD_DATA = (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError)
# Bytes served per UTC day (day start in ms -> bytes), and the same days by source label (-> {label: bytes}). Kept for good.
daily = {}
split = {}


def save():
    """Written beside the real file and swapped in, so a crash can't leave half a file. Holds viewer IPs and filenames, so owner only."""
    if DEMO:
        return
    try:
        with _save_lock:  # the shutdown handler and the poller must not write the same .tmp at once
            with lock:
                text = json.dumps({"hidden": HIDE, "history": list(history), "events": list(events), "viewers": _seen["viewers"],
                                   "daily": sorted(daily.items()), "split": split})
            tmp = DATA_FILE + ".tmp"
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, DATA_FILE)
        _save_failed["said"] = False
    except (OSError, RuntimeError, ValueError) as e:
        if not _save_failed["said"]:
            log(f"Keeping data in memory only, can't write to {DATA_FILE}: {type(e).__name__}")
        _save_failed["said"] = True


def load():
    """Each part on its own, so one damaged part can't take the daily history with it."""
    bad = DATA_FILE + ".bad"
    if HIDE:
        # The copy kept below may hold viewers from before the setting was turned on.
        try:
            os.remove(bad)
        except OSError:
            pass
    try:
        with open(DATA_FILE) as f:
            saved = json.load(f)
        if not isinstance(saved, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        return
    except OSError as e:
        log(f"Starting without saved data: {type(e).__name__}")
        return
    except ValueError:
        saved, damaged = {}, ["everything"]
    else:
        damaged = []
    now = int(time.time() * 1000)

    def load_history():
        points = [[int(p[0]), None if p[1] is None else float(p[1])] for p in saved.get("history", []) if now - p[0] <= POINTS * STEP * 1000]
        history.extend(points)
        if points:
            # A gap in the line for the time this wasn't running, rather than a straight line across it.
            history.append([now, None])

    def load_events():
        found = saved.get("events", [])
        if not isinstance(found, list) or not all(isinstance(e, dict) and isinstance(e.get("text"), str) for e in found):
            raise ValueError("events")
        events.extend(found)

    def load_viewers():
        found = saved.get("viewers", {})
        if not isinstance(found, dict) or not all(isinstance(v, dict) for v in found.values()):
            raise ValueError("viewers")
        _seen["viewers"] = found

    def load_days():
        if not isinstance(saved.get("daily") or [], list):
            raise ValueError("daily")
        merge_daily(saved.get("daily"))

    def load_split():
        if not isinstance(saved.get("split") or {}, dict):
            raise ValueError("split")
        merge_split(saved.get("split"))

    parts = {"history": load_history, "daily": load_days, "split": load_split}
    # Saved before FLOWS_HIDE_VIEWERS was turned on: those events and viewers must not come back.
    if saved.get("hidden") or not HIDE:
        parts.update(events=load_events, viewers=load_viewers)
    for name, part in parts.items():
        try:
            part()
        except BAD_DATA:
            damaged.append(name)
    if damaged:
        kept = ""
        if not HIDE:
            try:
                os.replace(DATA_FILE, bad)
                kept = f". The damaged file is kept as {bad}"
            except OSError:
                pass
        log(f"Saved data is damaged ({', '.join(damaged)}), starting without that{kept}")


def merge_daily(days):
    """Max per day: today's total only grows, and the first day of AIOStreams' window is a partial one."""
    for d in days if isinstance(days, list) else []:
        try:
            t, b = int(d[0]), int(d[1] or 0)
        except (TypeError, ValueError, IndexError, OverflowError):
            continue
        if t % DAY_MS == 0 and b > daily.get(t, 0):
            daily[t] = b


def merge_split(days):
    """Max per day and label: a finished stream leaves the live feed a few minutes before the history sums catch up."""
    for t, by in (days.items() if isinstance(days, dict) else []):
        try:
            t = int(t)
        except (TypeError, ValueError):
            continue
        if t % DAY_MS or not isinstance(by, dict):
            continue
        day = split.setdefault(t, {})
        for label, b in by.items():
            if isinstance(b, (int, float)) and not isinstance(b, bool) and b < float("inf") and b > day.get(str(label), 0):
                day[str(label)] = int(b)


def stop(*_args):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a second one would interrupt this save
    save()
    sys.exit(0)


def event(level, text):
    events.appendleft({"t": int(time.time() * 1000), "level": level, "text": text})


def problem(key, text):
    """Say a lasting problem once, not every 2 seconds: that would push everything else out of the events."""
    if key not in _problems:
        _problems.add(key)
        event("crit", text)
        log(text)


def section(name, fn):
    """One part of AIOStreams' answers. If its shape is unexpected only that part goes missing, not the whole page."""
    try:
        value = fn()
    except BAD_DATA as e:
        problem(name, f"Couldn't read AIOStreams' {name}: {type(e).__name__}")
        return None
    _problems.discard(name)
    return value


def cached(key, ttl, fn, fetch=True):
    """None means the read failed, and is kept for a short time only. With fetch off: what is still fresh, or None."""
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < (ttl if hit[1] is not None else min(ttl, RETRY_FAILED)):
        return hit[1]
    if not fetch:
        return None
    value = fn()
    _cache[key] = (now, value)
    return value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the session cookie somewhere else."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(NoRedirect)


def broken_answers(fn):
    """An answer cut off halfway raises HTTPException, which isn't an OSError. Here it counts as a connection problem like the others."""
    @functools.wraps(fn)
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except http.client.HTTPException as e:
            raise ConnectionError(type(e).__name__) from None
    return call


@broken_answers
def aio_call(path, data=None, cookie=None):
    headers = {"Accept": "application/json", "User-Agent": "aiostreams-live-flows"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(AIO_URL + "/api/v1" + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers=headers, method="POST" if data is not None else "GET")
    try:
        with _opener.open(req, timeout=8) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def aio_login():
    """One attempt, then a pause, so a wrong password can't trip AIOStreams' login rate limit."""
    if time.monotonic() < _aio["retry"]:
        return False
    _aio["retry"] = time.monotonic() + LOGIN_RETRY
    try:
        status, _body, headers = aio_call("/auth/login", {"username": AIO_USER, "password": AIO_PASSWORD})
    except OSError:
        # No answer is not a refused password: try again soon, it can't trip the rate limit.
        _aio.update(retry=time.monotonic() + LOGIN_RETRY_UNREACHABLE, error=UNREACHABLE)
        return False
    for c in headers.get_all("Set-Cookie") or []:
        if status == 200 and c.startswith("aiostreams.session="):
            _aio.update(cookie=c.split(";", 1)[0], error=None, retry=0)
            return True
    _aio["error"] = {
        401: "AIOStreams refused the login. Check AIOSTREAMS_USER and AIOSTREAMS_PASSWORD",
        403: "Password login is turned off in AIOStreams",
        429: "AIOStreams is rate limiting logins",
    }.get(status, f"AIOStreams login failed with status {status}")
    return False


class TorBoxRefused(Exception):
    pass


@broken_answers
def torbox_get(path, params=None):
    """GET one TorBox API path with the key. Only paths in TORBOX_READS."""
    if path not in TORBOX_READS:
        raise ValueError("not an allowed TorBox read")
    url = TORBOX_API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + TORBOX_KEY, "Accept": "application/json",
                                               "User-Agent": "aiostreams-live-flows"})
    try:
        with _opener.open(req, timeout=10) as r:
            body = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise TorBoxRefused() from None
        raise ValueError(f"status {e.code}") from None
    if not isinstance(body, dict) or not body.get("success", True):
        raise ValueError("TorBox said no")
    return body.get("data")


class TorBoxSaid(ValueError):
    """TorBox refused an action and said why ("not cached", "too many active"...): the page shows its words."""


@broken_answers
def torbox_send(method, path, body, content_type):
    """Send one change to TorBox. Only paths in TORBOX_WRITES, and only from the tab's buttons."""
    if path not in TORBOX_WRITES:
        raise ValueError("not an allowed TorBox change")
    req = urllib.request.Request(TORBOX_API + path, data=body, method=method, headers={
        "Authorization": "Bearer " + TORBOX_KEY, "Accept": "application/json", "User-Agent": "aiostreams-live-flows", "Content-Type": content_type})
    try:
        with _opener.open(req, timeout=60) as r:
            out = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise TorBoxRefused() from None
        try:
            out = json.load(e)
        except ValueError:
            raise ValueError(f"status {e.code}") from None
        if not isinstance(out, dict):
            raise ValueError(f"status {e.code}") from None
        raise TorBoxSaid(str(out.get("detail") or out.get("error") or f"TorBox answered {e.code}")[:200]) from None
    if not isinstance(out, dict):
        raise ValueError("TorBox gave no answer")
    if not out.get("success", True):
        raise TorBoxSaid(str(out.get("detail") or out.get("error") or "TorBox said no")[:200])
    with lock:
        for k in ("tb:mylist", "tb:queued", "tb:me"):
            _cache.pop(k, None)  # the next read shows the change
    return out


def torbox_multipart(path, fields, file=None):
    boundary = "liveflows" + hashlib.sha256(os.urandom(16)).hexdigest()[:24]
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode() for name, value in fields.items()]
    if file:
        safe = "".join(c for c in file[0] if c.isalnum() or c in "._- ")[:120] or "upload.torrent"
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe}"\r\nContent-Type: application/x-bittorrent\r\n\r\n'.encode() + file[1] + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return torbox_send("POST", path, b"".join(parts), "multipart/form-data; boundary=" + boundary)


def tab_enabled():
    return bool(TORBOX_KEY or DEMO) and not HIDE


def tab_controls():
    """Buttons only behind a page password: they change the TorBox account, and anyone who can open the page could use them."""
    return tab_enabled() and bool(PAGE_PASSWORD) and not DEMO


def tb_num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def tab_torrent(t, playing):
    files = [f for f in (t.get("files") or []) if isinstance(f, dict)]
    names = {str(f.get("short_name") or f.get("name") or "").rsplit("/", 1)[-1] for f in files}
    h = str(t.get("hash") or "")
    return {
        "id": t.get("id"), "name": str(t.get("name") or ""), "size": tb_num(t.get("size")), "progress": tb_num(t.get("progress")),
        "state": str(t.get("download_state") or ""), "down": tb_num(t.get("download_speed")), "up": tb_num(t.get("upload_speed")),
        "seeds": t.get("seeds"), "peers": t.get("peers"), "eta": t.get("eta"), "cached": t.get("cached"),
        "finished": t.get("download_finished"), "present": t.get("download_present"), "private": t.get("private"),
        "created": t.get("created_at"), "cached_at": t.get("cached_at"), "tags": t.get("tags") or [],
        "tracker_message": str(t.get("tracker_message") or "")[:300],
        # mylist leaves "magnet" empty; the info hash is all a magnet link needs.
        "magnet": t.get("magnet") or (f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(str(t.get('name') or ''))}" if h else ""),
        "files": [{"id": f.get("id"), "name": str(f.get("short_name") or f.get("name") or "")[-160:], "size": tb_num(f.get("size"))} for f in files[:60]],
        "files_total": len(files),
        "playing": bool(names & playing),
    }


def tab_state():
    """What the TorBox tab shows: plan, torrents and queue. Read every 30 s while the tab is open."""
    out = {"enabled": tab_enabled(), "controls": tab_controls(), "password": bool(PAGE_PASSWORD), "demo": DEMO,
           "fetched": int(time.time()), "error": None, "torrents": [], "queued": [], "account": None}
    if not out["enabled"]:
        return out
    with lock:
        streams = ((state.get("viewers") or {}).get("streams") or [])
    debrid = SOURCE_NAMES.get("debrid", "Debrid")
    playing = {str(s.get("file") or "").rsplit("/", 1)[-1] for s in streams if s.get("source") == debrid and s.get("file")}
    read = (lambda p, params=None: demo.torbox_tab(p)) if demo else torbox_get
    try:
        torrents = cached("tb:mylist", TAB_CACHE, lambda: read("/torrents/mylist", {"bypass_cache": "false"}) or [])
        out["torrents"] = sorted((tab_torrent(t, playing) for t in torrents if isinstance(t, dict)), key=lambda t: str(t.get("created") or ""), reverse=True)
        me = cached("tb:me", TAB_CACHE, lambda: read("/user/me")) or {}
        out["account"] = {"plan": TORBOX_PLANS.get(me.get("plan")), "expires": me.get("premium_expires_at"), "renews": me.get("is_subscribed") is True}
        queued = cached("tb:queued", TAB_CACHE, lambda: read("/queued/getqueued", {"type": "torrent"}) or [])
        out["queued"] = [{"id": q.get("id"), "name": str(q.get("name") or ""), "created": q.get("created_at")} for q in queued if isinstance(q, dict)]
    except TorBoxRefused:
        _cache.pop("tb:mylist", None)
        out["error"] = "TorBox refused the API key. Check TORBOX_API_KEY"
    except (OSError, ValueError, AttributeError, TypeError):
        out["error"] = "Can't reach TorBox's API"
    return out


def tab_link(torrent_id, file_id):
    """A download link for one file, or a zip of all. TorBox makes the link; the key never goes to the browser."""
    params = {"token": TORBOX_KEY, "torrent_id": int(torrent_id), "redirect": "false"}
    if file_id not in (None, "", "zip"):
        params["file_id"] = int(file_id)
    else:
        params["zip_link"] = "true"
    data = torbox_get("/torrents/requestdl", params)
    if not isinstance(data, str) or not data.startswith("https://"):
        raise ValueError("TorBox gave no link")
    return data


def tab_action(body):
    """One button press. Returns the text the page shows."""
    op, item = str(body.get("op") or ""), body.get("id")
    label = str(body.get("name") or item or "")[:120]
    if op in TORBOX_TORRENT_OPS:
        torbox_send("POST", "/torrents/controltorrent", json.dumps({"torrent_id": int(item), "operation": op}).encode(), "application/json")
        done = {"reannounce": "reannounced", "resume": "resumed", "delete": "deleted"}[op]
    elif op in ("queue_start", "queue_delete"):
        torbox_send("POST", "/queued/controlqueued", json.dumps({"queued_id": int(item), "operation": op.split("_", 1)[1]}).encode(), "application/json")
        done = "started from the queue" if op == "queue_start" else "removed from the queue"
    elif op == "rename":
        name = str(body.get("new_name") or "").strip()
        if not name or len(name) > 300:
            raise TorBoxSaid("The name must be 1 to 300 characters")
        # edittorrent overwrites what it is sent: the current tags go along so a rename never wipes them.
        tags = [str(t) for t in (body.get("tags") or [])][:50]
        torbox_send("PUT", "/torrents/edittorrent", json.dumps({"torrent_id": int(item), "name": name, "tags": tags}).encode(), "application/json")
        done = "renamed to " + name[:120]
    elif op == "add":
        magnet, f = body.get("magnet"), body.get("file")
        file = (str(f.get("name") or "upload.torrent"), base64.b64decode(f.get("data") or "", validate=True)) if isinstance(f, dict) else None
        if not magnet and not file:
            raise TorBoxSaid("Give a magnet link or a .torrent file")
        if magnet and not str(magnet).startswith("magnet:?"):
            raise TorBoxSaid("That isn't a magnet link")
        if file and len(file[1]) > 5 * 2**20:
            raise TorBoxSaid("The .torrent file is over 5 MB")
        seed = int(body.get("seed") or 1)
        fields = {"seed": str(seed) if seed in (1, 2, 3) else "1", "allow_zip": "true"}
        if magnet:
            fields["magnet"] = str(magnet)[:8000]
        if body.get("new_name"):
            fields["name"] = str(body["new_name"])[:300]
        if body.get("only_cached"):
            fields["add_only_if_cached"] = "true"
        if body.get("as_queued"):
            fields["as_queued"] = "true"
        out = torbox_multipart("/torrents/createtorrent", fields, file)
        detail = str(out.get("detail") or "Added")[:200]
        event("info", "TorBox: added " + (str(body.get("new_name") or "") or (file[0] if file else "a magnet link"))[:120] + " · " + detail)
        return detail
    else:
        raise TorBoxSaid("Unknown action")
    event("warn" if op in ("delete", "queue_delete") else "info", f"TorBox: {label} {done}")
    return f"{label} {done}"


@broken_answers
def torbox_status_page():
    """TorBox's public status page (no key): the watched parts that aren't operational, and open notices about them."""
    req = urllib.request.Request(TORBOX_STATUS, headers={"Accept": "application/json", "User-Agent": "aiostreams-live-flows"})
    with _opener.open(req, timeout=10) as r:
        included = json.load(r).get("included") or []
    parts = {i.get("id"): (i.get("attributes") or {}).get("public_name") for i in included if i.get("type") == "status_page_resource"}
    issues = [{"name": a.get("public_name"), "status": a.get("status")} for a in
              ((i.get("attributes") or {}) for i in included if i.get("type") == "status_page_resource")
              if a.get("public_name") in TORBOX_PARTS and a.get("status") != "operational"]
    reports = []
    for i in included:
        a = i.get("attributes") or {}
        if i.get("type") != "status_report" or a.get("aggregate_state") in (None, "resolved", "operational"):
            continue
        if any(parts.get(str(x.get("status_page_resource_id"))) in TORBOX_PARTS for x in a.get("affected_resources") or []):
            reports.append({"title": str(a.get("title") or "")[:120], "ends": a.get("ends_at")})
    return {"issues": issues, "reports": reports[:3]}


def torrent_counts(torrents):
    """Counts only: no names or hashes leave the server."""
    out = {"total": 0, "downloading": 0, "ready": 0, "inactive": 0, "failed": 0}
    for t in torrents if isinstance(torrents, list) else []:
        if not isinstance(t, dict):
            continue
        st = str(t.get("download_state") or "").lower()
        out["total"] += 1
        if "error" in st or "failed" in st:
            out["failed"] += 1
        elif st == "expired" or "stalled" in st or "missing" in st:
            out["inactive"] += 1
        elif not t.get("download_finished"):
            out["downloading"] += 1
        else:
            out["ready"] += 1
    return out


def torbox_read():
    out = {"label": SOURCE_NAMES.get("debrid", "Debrid"), "checked": int(time.time() * 1000), "status": None,
           "account": None, "torrents": None, "error": None}
    try:
        out["status"] = demo.torbox_status() if demo else torbox_status_page()
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    try:
        me = (demo.torbox("/user/me") if demo else torbox_get("/user/me")) or {}
        out["account"] = {"plan": TORBOX_PLANS.get(me.get("plan")), "expires": me.get("premium_expires_at"), "renews": me.get("is_subscribed") is True}
        out["torrents"] = torrent_counts(demo.torbox("/torrents/mylist") if demo else torbox_get("/torrents/mylist"))
    except TorBoxRefused:
        out["error"] = "TorBox refused the API key. Check TORBOX_API_KEY"
    except (OSError, ValueError, AttributeError, TypeError):
        out["error"] = "Can't reach TorBox's API"
    return out


def torbox_problem(t):
    if not t:
        return None
    if t["error"]:
        return t["error"]
    issues = (t["status"] or {}).get("issues") or []
    return "TorBox: " + ", ".join(f"{i['name']} {i['status']}" for i in issues) if issues else None


def torbox_poll():
    value = torbox_read()
    with lock:
        before = torbox_problem(state.get("torbox")) if state.get("torbox") else ""
    now = torbox_problem(value)
    if before != "" and now != before:
        event("warn" if now else "good", now or "TorBox is back to normal")
    with lock:
        state["torbox"] = value


def torbox_loop():
    while True:
        try:
            torbox_poll()
            _problems.discard("torbox")
        except Exception as e:
            problem("torbox", f"TorBox error: {type(e).__name__}")
        time.sleep(TORBOX_EVERY)


def unsupported():
    return f"AIOStreams {read_version() or 'on this server'} answered in an unexpected way. Live Flows was tested with {TESTED_VERSION}"


def aio_get(path):
    """GET one dashboard path. Returns (data, error). This is the only way this program reads AIOStreams' dashboard."""
    if path not in READS:
        raise ValueError("not an allowed read")
    if DEMO:
        return demo.read(path), None
    try:
        new_session = False
        for _ in range(2):
            if not _aio["cookie"]:
                if not aio_login():
                    return None, _aio["error"] or "Waiting to retry the login"
                new_session = True
            status, body, _h = aio_call(path, cookie=_aio["cookie"])
            if status == 200:
                data = json.loads(body).get("data")
                if not isinstance(data, dict):
                    return None, unsupported()
                return data, None
            if status == 403:
                _aio.update(cookie=None, retry=time.monotonic() + LOGIN_RETRY, error="This AIOStreams user is not an admin")
                return None, _aio["error"]
            if status == 404:
                return None, unsupported()
            if status != 401:
                return None, f"AIOStreams answered with status {status}"
            _aio["cookie"] = None
            if new_session:
                # Logging in again won't help, and doing it every 2 seconds would trip the login rate limit.
                _aio.update(retry=time.monotonic() + LOGIN_RETRY, error="AIOStreams accepts the login but refuses the session")
                break
            # The session ran out: log in once more.
        return None, _aio["error"]
    except ValueError:
        return None, unsupported()
    except OSError:
        return None, UNREACHABLE


def read_version(fetch=True):
    def read():
        if DEMO:
            return demo.VERSION
        try:
            status, body, _h = aio_call("/status")
            return (json.loads(body).get("data") or {}).get("version") if status == 200 else None
        except (OSError, ValueError, AttributeError):
            return None
    return cached("version", 300, read, fetch)


def source_of(transport, url):
    """Only this label leaves the program, never the URL. AIOStreams doesn't say which debrid service a stream uses."""
    url = url or ""
    if transport == "usenet":
        key = "usenet"
    elif "/debrid/playback/" in url:
        key = "debrid"
    else:
        try:
            key = (urllib.parse.urlsplit(url).hostname or "other").lower()
        except ValueError:
            key = "other"
    return SOURCE_NAMES.get(key) or {"usenet": "Usenet", "debrid": "Debrid", "other": "Other"}.get(key, key)


def session_key(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:10]


def viewer_fields(s):
    if HIDE:
        return {"ip": None, "country": None, "user": None, "file": None}
    return {"ip": s.get("clientIp"), "country": country(s.get("clientIp")), "user": s.get("username"), "file": s.get("filename")}


def viewers():
    data, error = aio_get("/dashboard/streams/live")
    if data is None:
        return {"ok": False, "error": error}
    try:
        return read_streams(data)
    except BAD_DATA:
        return {"ok": False, "error": unsupported()}


def read_streams(data):
    streams = []
    for s in data["streams"]:
        streams.append({
            "key": session_key(s.get("id", "")),
            "source": source_of(s.get("transport"), s.get("displayUrl")),
            "size": s.get("size"),
            "pos": (s.get("start") or 0) + (s.get("currentBytes") or 0),
            "served": s.get("bytesServed"),
            "requests": s.get("requests"),
            "started": s.get("startedAt"),
            "activity": s.get("activity"),
            "bps": s.get("bytesPerSec"),
            **viewer_fields(s),
        })
    return {"ok": True, "streams": streams, "total_bps": float((data.get("summary") or {}).get("totalBytesPerSec") or 0)}


def recent_load(samples):
    """Only for the small charts, so a sample in another shape is left out instead of losing the server figures."""
    out = []
    for x in samples[-60:] if isinstance(samples, list) else []:
        try:
            out.append([x["ts"], x["cpu"]["total"], x["memory"]["used"]])
        except (KeyError, TypeError):
            continue
    return out


def stats(fetch=True):
    def part(key, ttl, name, fn):
        return cached(key, ttl, lambda: section(name, fn), fetch)

    def addons():
        data, _e = aio_get("/dashboard/analytics/addons?range=24h")
        if data is None:
            return None
        return [{"name": a.get("presetId"), "requests": a.get("requests"), "errors": a.get("errors"),
                 "error_rate": a.get("errorRate"), "latency_ms": a.get("avgLatencyMs")} for a in data.get("addons", [])]

    def bandwidth():
        data, _e = aio_get("/dashboard/streams/bandwidth?window=30d")
        if data is None:
            return None
        return {"total": data.get("total"), "days": [[b.get("bucketMs"), b.get("bytes")] for b in data.get("series", [])]}

    def finished():
        data, _e = aio_get("/dashboard/streams/history?limit=8")
        if data is None:
            return None
        return [{"key": session_key(e.get("id", "")), "source": source_of(e.get("transport"), e.get("displayUrl")), "size": e.get("size"),
                 "served": e.get("bytesServed"), "requests": e.get("requests"), "started": e.get("startedAt"), "ended": e.get("endedAt"),
                 "reason": e.get("endReason"), **viewer_fields(e)} for e in data.get("entries", [])]

    def system():
        data, _e = aio_get("/dashboard/system")
        if data is None:
            return None
        cpu, mem, disk, process = data.get("cpu") or {}, data.get("memory") or {}, data.get("disk") or {}, data.get("process") or {}
        return {"cpu_pct": cpu.get("total"), "load1": (cpu.get("loadavg") or [None])[0], "cores": cpu.get("cores"),
                "mem_used": mem.get("used"), "mem_total": mem.get("total"), "disk_used": disk.get("used"), "disk_total": disk.get("total"),
                # AIOStreams' own share, how long it has been up, and its last few minutes of [time, CPU %, memory used].
                "app_cpu_pct": cpu.get("process"), "app_mem": mem.get("rss"), "uptime_s": process.get("uptimeSec"),
                "recent": recent_load(data.get("history"))}

    def requests():
        data, _e = aio_get("/dashboard/analytics/overview")
        return None if data is None else data.get("requests24h")

    return {"addons": part("addons", 60, "addon figures", addons), "bandwidth": part("bandwidth", 300, "daily traffic", bandwidth),
            "history": part("history", 30, "finished streams", finished), "system": part("system", 10, "server usage", system),
            "requests_24h": part("requests", 60, "request count", requests)}


def country(ip):
    """Offline lookup: a binary search through the sorted DB-IP file, so it needs little memory and sends the IP nowhere."""
    if ip in _geo:
        return _geo[ip]
    code = None
    try:
        addr = int(ipaddress.ip_address(ip))
        path = os.path.join(HERE, "geo", "v6.csv" if ":" in ip else "v4.csv")
        with open(path, "rb") as f:
            lo, hi = 0, os.fstat(f.fileno()).st_size
            while hi - lo > 1:
                mid = (lo + hi) // 2
                f.seek(mid)
                f.readline()
                line = f.readline()
                if line and int(ipaddress.ip_address(line.decode().split(",")[0])) <= addr:
                    lo = mid
                else:
                    hi = mid
            f.seek(lo)
            if lo:
                f.readline()
            for raw in f:
                start, end, cc = raw.decode().strip().split(",")
                if int(ipaddress.ip_address(start)) > addr:
                    break
                if addr <= int(ipaddress.ip_address(end)):
                    code = None if cc == "ZZ" else cc.lower()
                    break
    except (OSError, ValueError, TypeError):
        pass
    if len(_geo) > 2000:
        _geo.clear()
    _geo[ip] = code
    return code


def viewer_events(feed):
    current = {s["key"]: s for s in feed["streams"]}
    known = _seen["viewers"]
    for key, s in current.items():
        if key not in known:
            event("good", f"{s.get('ip') or 'Viewer'} started {s.get('file') or 'a stream'}")
        elif (s.get("requests") or 0) > (known[key].get("requests") or 0):
            event("info", f"{s.get('ip') or 'Viewer'} made a new request (seek or reconnect)")
    for key, s in known.items():
        if key not in current:
            event("info", f"{s.get('ip') or 'Viewer'} finished {s.get('file') or 'a stream'}")
    _seen["viewers"] = current


def finished_by_day():
    """Bytes of finished streams per UTC day (by start) and source label, over the days AIOStreams still has."""
    days, since = {}, int(time.time() * 1000) - SPLIT_DAYS * DAY_MS
    for i in range(SPLIT_PAGES):
        data, _e = aio_get(f"/dashboard/streams/history?limit={SPLIT_PAGE}&offset={i * SPLIT_PAGE}")
        if data is None:
            return None
        entries = data.get("entries") if isinstance(data.get("entries"), list) else []
        for e in entries:
            t = e.get("startedAt") if isinstance(e, dict) else None
            if isinstance(t, int) and t >= since:
                day = days.setdefault(t - t % DAY_MS, {})
                label = source_of(e.get("transport"), e.get("displayUrl"))
                day[label] = day.get(label, 0) + (e.get("bytesServed") or 0)
        if len(entries) < SPLIT_PAGE or not isinstance(entries[-1], dict) or (entries[-1].get("endedAt") or 0) < since:
            break
    return days


def count_days(feed, st, fetch=True):
    finished = cached("split", SPLIT_EVERY, lambda: section("stream history", finished_by_day), fetch)
    if finished is not None and feed["ok"]:
        # Streams still playing count toward the day they started.
        finished = {t: dict(by) for t, by in finished.items()}
        for s in feed["streams"]:
            t = s.get("started")
            if isinstance(t, int) and t:
                day = finished.setdefault(t - t % DAY_MS, {})
                day[s["source"]] = day.get(s["source"], 0) + (s.get("served") or 0)
    with lock:
        merge_daily((st.get("bandwidth") or {}).get("days"))
        if finished is not None:
            merge_split(finished)


def poll():
    feed = viewers()
    if _seen["feed_ok"] is not None and _seen["feed_ok"] != feed["ok"]:
        event("good" if feed["ok"] else "crit", "AIOStreams feed is back" if feed["ok"] else "AIOStreams feed stopped answering")
    if _seen["feed_ok"] != feed["ok"]:
        log("AIOStreams feed OK" if feed["ok"] else f"AIOStreams feed problem: {feed['error']}")
    _seen["feed_ok"] = feed["ok"]
    if feed["ok"]:
        section("viewers", lambda: viewer_events(feed))
    to_viewers = feed.get("total_bps", 0) * 8 / 1e6 if feed["ok"] else None
    history.append([int(time.time() * 1000), to_viewers])
    # When AIOStreams doesn't answer, waiting for every other read to time out too would only hold the page up.
    fetch = feed["ok"] or feed["error"] != UNREACHABLE
    st = stats(fetch)
    section("traffic split", lambda: count_days(feed, st, fetch))
    version = read_version(fetch)
    # Figures AIOStreams doesn't report. They are made up, so only the demo has them, and the page hides their panels otherwise.
    extra = {"telemetry": demo.telemetry(time.time(), HIDE)} if DEMO else {}
    with lock:
        state.update({
            "ready": True,
            "updated": int(time.time() * 1000),
            "demo": DEMO,
            "hidden": HIDE,
            "version": version,
            "to_viewers": to_viewers,
            "viewers": feed,
            "stats": st,
            "torbox_tab": tab_enabled(),
            "history": list(history),
            "events": list(events)[:15],
            **extra,
        })
    _beat["at"] = time.monotonic()


def poller():
    saved_at = time.monotonic()
    while True:
        started = time.monotonic()
        try:
            poll()
            _problems.discard("poll")
        except Exception as e:
            problem("poll", f"Collector error: {type(e).__name__}")
        if started - saved_at >= SAVE_EVERY:
            save()
            saved_at = started
        time.sleep(max(0.2, STEP - (time.monotonic() - started)))


def host_allowed(header):
    """Without a page password, another website could point its own name at this address and read the page through the browser of
    someone who can reach it (DNS rebinding). That needs a name: IP addresses, localhost and FLOWS_HOSTS are safe."""
    if PAGE_PASSWORD or DEMO or not header:
        return True
    host = header.strip().lower()
    host = host[1:].partition("]")[0] if host.startswith("[") else host.partition(":")[0]
    if host == "localhost" or host in HOSTS:
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "live-flows"
    sys_version = ""
    timeout = 30  # a connection that sends nothing doesn't hold its thread forever

    def send(self, code, kind, body, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        if not PAGE_PASSWORD:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            given = base64.b64decode(header[6:], validate=True).partition(b":")[2]
        except ValueError:
            return False
        return hmac.compare_digest(given, PAGE_PASSWORD.encode())

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/health":
            stalled = time.monotonic() - _beat["at"] > STALLED
            self.send(503 if stalled else 200, "text/plain", b"stalled" if stalled else b"ok")
        # Browsers fetch these without the page's password, and they hold nothing private.
        elif path == "/manifest.webmanifest":
            with open(os.path.join(HERE, "manifest.webmanifest"), "rb") as f:
                self.send(200, "application/manifest+json", f.read())
        elif path in ICONS:
            with open(os.path.join(HERE, path.lstrip("/")), "rb") as f:
                self.send(200, "image/png", f.read())
        elif not host_allowed(self.headers.get("Host")):
            self.send(403, "text/plain", b"This host name isn't allowed. Set FLOWS_PASSWORD, or add the name to FLOWS_HOSTS")
        elif not self.allowed():
            self.send(401, "text/plain", b"password required", [("WWW-Authenticate", 'Basic realm="AIOStreams Live Flows", charset="UTF-8"')])
        elif path == "/":
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self.send(200, "text/html; charset=utf-8", f.read())
        elif path == "/api/state":
            with lock:
                # "now" beside "updated" lets the page see old figures, whatever its own clock says.
                body = json.dumps({**state, "now": int(time.time() * 1000)}).encode()
            self.send(200, "application/json", body)
        elif path == "/api/torbox/state":
            self.send(200, "application/json", json.dumps(tab_state()).encode())
        elif path == "/api/torbox/link":
            q = urllib.parse.parse_qs(self.path.partition("?")[2])
            if not tab_controls():
                return self.send_json(403, {"error": "Download links need FLOWS_PASSWORD"})
            try:
                self.send_json(200, {"url": tab_link(q.get("t", [""])[0], q.get("f", [""])[0])})
            except TorBoxRefused:
                self.send_json(502, {"error": "TorBox refused the API key"})
            except (OSError, ValueError):
                self.send_json(502, {"error": "TorBox gave no link"})
        elif path == "/api/daily":
            with lock:
                body = json.dumps({"days": sorted(daily.items()), "split": split}).encode()
            self.send(200, "application/json", body)
        elif re.fullmatch(r"/flags/[a-z]{2}\.svg", path):
            try:
                with open(os.path.join(HERE, path.lstrip("/")), "rb") as f:
                    self.send(200, "image/svg+xml", f.read())
            except OSError:
                self.send(404, "text/plain", b"not found")
        else:
            self.send(404, "text/plain", b"not found")

    def send_json(self, code, data):
        self.send(code, "application/json", json.dumps(data).encode())

    def do_POST(self):
        """Only the TorBox tab's buttons. The page password is required, and so is a header no other site can send without asking."""
        path = self.path.split("?", 1)[0]
        if path != "/api/torbox/action":
            return self.send(404, "text/plain", b"not found")
        if not self.allowed():
            return self.send(401, "text/plain", b"password required", [("WWW-Authenticate", 'Basic realm="AIOStreams Live Flows", charset="UTF-8"')])
        if self.headers.get("X-Live-Flows") != "1":
            return self.send_json(403, {"error": "Missing header"})
        if not tab_controls():
            return self.send_json(403, {"error": "The buttons need FLOWS_PASSWORD" if tab_enabled() and not DEMO else "Not available here"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0:
                raise ValueError("length")
            if n > 8 * 2**20:
                return self.send_json(413, {"error": "Too large"})
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body")
        except ValueError:
            return self.send_json(400, {"error": "Bad request"})
        try:
            return self.send_json(200, {"ok": True, "detail": tab_action(body)})
        except TorBoxRefused:
            return self.send_json(502, {"error": "TorBox refused the API key"})
        except TorBoxSaid as e:
            return self.send_json(502, {"error": str(e)})
        except (TypeError, ValueError, binascii.Error):
            return self.send_json(400, {"error": "Bad request"})
        except OSError:
            return self.send_json(502, {"error": "Can't reach TorBox's API"})

    def log_message(self, *args):
        pass


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def config_problem():
    if DEMO:
        return None
    missing = [n for n, v in (("AIOSTREAMS_URL", AIO_URL), ("AIOSTREAMS_USER", AIO_USER), ("AIOSTREAMS_PASSWORD", AIO_PASSWORD)) if not v]
    if missing:
        return "Missing " + ", ".join(missing) + ". Set them, or set FLOWS_DEMO=1 to try the page with simulated data."
    try:
        url = urllib.parse.urlsplit(AIO_URL)
        good = url.scheme in ("http", "https") and url.hostname and url.port != 0
    except ValueError:
        good = False
    if not good:
        return "AIOSTREAMS_URL must be a full address, such as http://aiostreams:3000"
    return None


def open_to_network():
    """The image sets FLOWS_IN_CONTAINER: there Docker's port setting decides who can connect."""
    if PAGE_PASSWORD or DEMO or env_on("FLOWS_IN_CONTAINER") or BIND == "localhost":
        return False
    try:
        return not ipaddress.ip_address(BIND).is_loopback
    except ValueError:
        return True


def start_demo():
    global demo
    import demo as demo_module
    demo = demo_module
    _geo.update(demo.COUNTRIES)
    days, by = demo.days()
    merge_daily(days)
    merge_split(by)
    for t, mbit in demo.backfill(POINTS, STEP):
        history.append([t, mbit])


if __name__ == "__main__":
    wrong = config_problem()
    if wrong:
        sys.exit(wrong)
    if DEMO:
        start_demo()
    else:
        load()
    signal.signal(signal.SIGTERM, stop)
    log(f"AIOStreams Live Flows on {BIND}:{PORT}" + (" (demo data)" if DEMO else ""))
    if open_to_network():
        log("Warning: other devices on your network can open this page without a password. Set FLOWS_PASSWORD, or FLOWS_BIND=127.0.0.1")
    # Said either way, so a key that never reached the container shows up in the container's log.
    log("TorBox on" if TORBOX_KEY or DEMO else "TorBox off: no TORBOX_API_KEY in the container")
    threading.Thread(target=poller, daemon=True).start()
    if TORBOX_KEY or DEMO:
        threading.Thread(target=torbox_loop, daemon=True).start()
    Server((BIND, PORT), Handler).serve_forever()
