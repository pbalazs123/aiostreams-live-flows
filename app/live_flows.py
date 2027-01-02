#!/usr/bin/env python3
"""AIOStreams Live Flows: polls AIOStreams' dashboard feed every 2 s and serves a live page. Standard library only.

AIOStreams has no read-only role, so the login this uses could also stop streams or ban users. The only POST this program
ever sends is the login itself: everything else goes through aio_get, which refuses any path outside READS.

TorBox (optional, TORBOX_API_KEY): a separate thread reads TorBox's public status page and, with the key, only GETs the
account and the torrent list once a minute for the panel, which gets counts only. The TorBox tab lists the torrents with their
names and, only when TORBOX_CONTROLS is set, TorBox's own controls: reannounce, resume, rename, delete, queue start/remove, add
by magnet or .torrent, and download links. Every TorBox call goes through torbox_get or torbox_send, which refuse paths
outside TORBOX_READS and TORBOX_WRITES. Never the "all" flag: one item per request. The key never reaches the browser.
With FLOWS_HIDE_VIEWERS on there is no tab, since torrent names say what people watch.

Traffic per day: AIOStreams' API only gives the current 30 days and doesn't say which source the bytes came from. Live Flows
keeps every day it sees, and splits each day by source label from the finished streams in AIOStreams' history (kept 7 days by
default) plus the streams still playing. Days from before it started counting stay unsplit.

History, events and the daily figures are saved to FLOWS_DATA every 30 s and on shutdown. Stream URLs never reach the browser or the disk, only a source label.
"""
import base64
import collections
import hashlib
import functools
import hmac
import http.client
import http.server
import ipaddress
import io
import json
import math
import os
import re
import signal
import ssl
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
# Limits. A page asks for its figures every 2 seconds, one request at a time, so even 20 open tabs use a few handlers.
HANDLERS = 64                   # requests answered at the same time
SPARE_HANDLERS = 8              # beyond those: only /health is answered, anything else gets 503
BACKLOG = 64                    # connections that may wait to be accepted
SEND_TIME = 30                  # to send one answer (Handler.timeout is for the whole request to come in)
BODY_TIME = 60                  # for an uploaded .torrent to come in
ACTIONS_AT_ONCE = 4             # TorBox changes and links being handled at the same time
ACTIONS = (30, 60)              # TorBox changes and links together: this many per so many seconds
WRONG_PER_PEER = (20, 300)      # wrong page passwords from one address
WRONG_IN_ALL = (100, 300)       # and from everyone, except addresses that logged in lately
PEERS_KEPT = 1024
KNOWN_KEPT = 256
KNOWN_FOR = 12 * 3600
ANSWER_TIME = 15                # for a whole answer from AIOStreams or TorBox, however slowly it comes (a TorBox change: 60)
MB = 2**20
AIO_MAX, TORBOX_MAX, STATUS_MAX, CHANGE_MAX, ERROR_MAX = 16 * MB, 16 * MB, 4 * MB, MB, MB // 16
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


def parse_networks(raw):
    """Addresses or ranges, or None if one isn't. "Everyone" isn't a proxy either."""
    try:
        found = [ipaddress.ip_network(p, strict=False) for p in parse_list(raw)]
    except ValueError:
        return None
    return None if any(n.prefixlen == 0 for n in found) else found


AIO_URL = os.environ.get("AIOSTREAMS_URL", "").strip().rstrip("/")
AIO_USER = os.environ.get("AIOSTREAMS_USER", "")
AIO_PASSWORD = os.environ.get("AIOSTREAMS_PASSWORD", "")
AIO_ALLOW_HTTP = env_on("AIOSTREAMS_ALLOW_HTTP")
DEMO = env_on("FLOWS_DEMO")
HIDE = env_on("FLOWS_HIDE_VIEWERS")
PAGE_PASSWORD = os.environ.get("FLOWS_PASSWORD", "")
SOURCE_NAMES = parse_names(os.environ.get("FLOWS_SOURCE_NAMES", ""))
# Run directly, only this machine can connect. In the image (it sets FLOWS_IN_CONTAINER) it listens on every address of the container, or
# Docker couldn't pass connections on; there the published port decides who can connect. An empty FLOWS_BIND counts as not set.
BIND = os.environ.get("FLOWS_BIND", "").strip() or ("0.0.0.0" if env_on("FLOWS_IN_CONTAINER") else "127.0.0.1")
# Host names the page may be opened on without a page password, see host_allowed.
HOSTS = {h.lower() for h in parse_list(os.environ.get("FLOWS_HOSTS", ""))}
# Reverse proxies whose X-Forwarded-For is believed when wrong passwords are counted.
TRUSTED_PROXIES = parse_networks(os.environ.get("FLOWS_TRUSTED_PROXIES", ""))
PORT = int(os.environ.get("FLOWS_PORT", "8300"))
DATA_FILE = os.path.join(os.environ.get("FLOWS_DATA", "/data"), "state.json")
TORBOX_KEY = os.environ.get("TORBOX_API_KEY", "").strip()
TORBOX_CONTROLS = env_on("TORBOX_CONTROLS")
# Parts of TorBox's status page that streaming from TorBox depends on.
TORBOX_PARTS = parse_list(os.environ.get("TORBOX_STATUS_PARTS", "")) or ["API", "Database", "Public torrents", "Private torrents"]
TORBOX_API = "https://api.torbox.app/v1/api"
TORBOX_STATUS = "https://status.torbox.app/index.json"
TORBOX_READS = ("/user/me", "/torrents/mylist", "/queued/getqueued", "/torrents/requestdl")
TORBOX_WRITES = ("/torrents/controltorrent", "/queued/controlqueued", "/torrents/edittorrent", "/torrents/createtorrent")
TORBOX_TORRENT_OPS = ("reannounce", "resume", "delete")
# What the buttons may send. Sizes are in characters.
TORRENT_MAX = 5 * 2**20
TORRENT_ITEMS = 500_000         # values in a .torrent: one of 5 MB that lists 50,000 files has about 350,000
TORRENT_DEPTH = 100
JSON_DEPTH = 100
JSON_PARTS = re.compile(r'"(?:[^"\\]+|\\.)*"?|[][{}]', re.S)  # a whole text, so brackets inside it don't count, or one bracket
NAME_MAX, FILE_NAME_MAX, LABEL_MAX, MAGNET_MAX = 300, 255, 4096, 8000
# TorBox's rules for a new name: above 1 and below 200 characters, and it takes these characters out itself (api-docs.torbox.app, checked 2027-01-02).
RENAME_MIN, RENAME_MAX, RENAME_REMOVED = 2, 199, re.compile(r'[<>:"/\\|?*]')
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
_reading = {}  # cache key -> the read that is under way, see cached
_cache_lock = threading.Lock()
_geo = {}
_seen = {"viewers": {}, "feed_ok": None}
_aio = {"cookie": None, "retry": 0, "error": None}
_save_failed = {"said": False}
_save_lock = threading.Lock()
_saved = {"unreadable": False, "left": []}  # see load and clean_saved
_beat = {"at": time.monotonic()}  # when the last reading finished
_problems = set()
UNREACHABLE = "Can't reach AIOStreams at AIOSTREAMS_URL"
UNTRUSTED = "AIOStreams' HTTPS certificate isn't trusted, so nothing was sent. Check AIOSTREAMS_URL"
TOO_MUCH = "AIOStreams sent more data than Live Flows accepts"
TORBOX_TOO_MUCH = "TorBox sent more data than Live Flows accepts"
BUILTIN_SOURCES = {"usenet": "Usenet", "debrid": "Debrid", "other": "Other"}
# The saved events that come back with FLOWS_HIDE_VIEWERS on: none of these say who or what.
HIDDEN_EVENTS = ("Viewer started a stream", "Viewer finished a stream", "Viewer made a new request (seek or reconnect)", "AIOStreams feed is back",
                 "AIOStreams feed stopped answering", "TorBox is back to normal")
BAD_DATA = (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError)
# Bytes served per UTC day (day start in ms -> bytes), and the same days by source label (-> {label: bytes}). Kept for good.
daily = {}
split = {}


def save():
    """Written beside the real file and swapped in, so a crash can't leave half a file. Holds viewer IPs and filenames, so owner only.
    True when the file on disk is now this one."""
    if DEMO or _saved["unreadable"]:
        return False
    tmp = DATA_FILE + ".tmp"
    try:
        with _save_lock:  # the shutdown handler and the poller must not write the same .tmp at once
            with lock:
                text = json.dumps({"hidden": HIDE, "history": list(history), "events": list(events), "viewers": _seen["viewers"],
                                   "daily": sorted(daily.items()), "split": split})
            # One left by a crash goes first: a new file always has the right owner and mode, and never follows a link.
            remove(tmp)
            try:
                with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, DATA_FILE)
            except OSError:
                try:
                    remove(tmp)
                except OSError:
                    pass
                raise
        _save_failed["said"] = False
        return True
    except (OSError, RuntimeError, ValueError) as e:
        if not _save_failed["said"]:
            log(f"Keeping data in memory only, can't write to {DATA_FILE}: {type(e).__name__}")
        _save_failed["said"] = True
        return False


def remove(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def clean_saved():
    """With FLOWS_HIDE_VIEWERS: nothing saved before it was turned on stays in the folder. load already kept viewers out of memory, so this
    only has to write that and remove the side files. It runs at every start and every save, so what failed is tried again."""
    left = []
    for name in (DATA_FILE + ".tmp", DATA_FILE + ".bad"):
        try:
            remove(name)
        except OSError as e:
            left.append(f"{os.path.basename(name)} ({type(e).__name__})")
    if not save():
        left.append(os.path.basename(DATA_FILE))
    if left and left != _saved["left"]:
        log(f"FLOWS_HIDE_VIEWERS is on, but these files couldn't be cleaned and may still hold viewer data: {', '.join(left)}. "
            f"The page doesn't show it. Check that {os.path.dirname(DATA_FILE)} and the files in it can be read and written")
    elif _saved["left"] and not left:
        log("The saved files are cleaned of viewer data now")
    _saved["left"] = left


def load():
    read_saved()
    if HIDE and not DEMO:
        hide_labels()
        clean_saved()


def read_saved():
    """Each part on its own, so one damaged part can't take the daily history with it. With FLOWS_HIDE_VIEWERS viewers don't get past here."""
    bad = DATA_FILE + ".bad"
    _saved["unreadable"] = False
    try:
        with open(DATA_FILE) as f:
            saved = load_json(f.read())
        if not isinstance(saved, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        return
    except OSError as e:
        # It may be fine again after a restart, so it isn't replaced by an empty one: the daily history is in it.
        _saved["unreadable"] = True
        log(f"Can't read {DATA_FILE}, so it is left alone and nothing is saved until a restart: {type(e).__name__}")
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
        if HIDE:
            found = [{"t": int(e["t"]), "level": e["level"] if e.get("level") in ("good", "info", "warn", "crit") else "info", "text": e["text"]}
                     for e in found if e["text"] in HIDDEN_EVENTS]
        events.extend(found)

    def load_viewers():
        found = saved.get("viewers", {})
        if not isinstance(found, dict) or not all(isinstance(v, dict) for v in found.values()):
            raise ValueError("viewers")
        if HIDE:
            # Enough to know which streams were already playing.
            found = {k: {"requests": v["requests"] if isinstance(v.get("requests"), int) else 0} for k, v in found.items() if re.fullmatch("[0-9a-f]{10}", k)}
        _seen["viewers"] = found

    def load_days():
        if not isinstance(saved.get("daily") or [], list):
            raise ValueError("daily")
        merge_daily(saved.get("daily"))

    def load_split():
        if not isinstance(saved.get("split") or {}, dict):
            raise ValueError("split")
        merge_split(saved.get("split"))

    parts = {"history": load_history, "daily": load_days, "split": load_split, "events": load_events, "viewers": load_viewers}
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


def hide_labels():
    """Put the source labels saved earlier under the labels source_of gives now, so no host name stays and no traffic is in two places.
    Only sums per day and label were ever saved, so which bytes two labels share can't be looked up. The rule never counts any twice:
    - Different sources under one name now (two hosts, or "Debrid" and a host) add up: a stream has one source.
    - The name itself, and "Other", may already hold those same bytes, because the last days are counted again after a change. The larger one
      counts, not both.
    - Anything that isn't a full host name may be an earlier name of a source counted elsewhere, now or at the next reading. It is taken
      out, and the page shows those bytes as "Not split".
    The daily totals aren't used or changed: they go by the hour something was served, this by the day the stream started."""
    now = {k: SOURCE_NAMES.get(k) or label for k, label in BUILTIN_SOURCES.items()}
    current = set(now.values()) | {name for name in SOURCE_NAMES.values() if name}
    defaults = {label: k for k, label in BUILTIN_SOURCES.items()}
    for t, by in split.items():
        sources, single = {}, {}  # per name now: bytes per separate source, and the largest that may overlap with those
        for label, b in by.items():
            key = defaults.get(label) or label.lower()
            if label in current:
                name, key = label, None
            elif key in now:
                name, key = now[key], key if key != "other" else None
            elif SOURCE_NAMES.get(key):
                name = SOURCE_NAMES[key]
            elif re.fullmatch(r"[0-9a-z_-]*[.:][0-9a-z_.:%-]*", label):
                name = now["other"]
            else:
                continue
            if key is None:
                single[name] = max(single.get(name, 0), b)
            else:
                found = sources.setdefault(name, {})
                found[key] = max(found.get(key, 0), b)
        split[t] = {name: max(single.get(name, 0), sum(sources.get(name, {}).values())) for name in sorted({*sources, *single})}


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


def clock():
    return time.monotonic()


class Limit:
    """At most so many per window of so many seconds, for each key. A window starts with its first count. Windows are equally long, so the
    oldest key is also the first to expire, and with more than `keys` of them it is the one to go. Use it with _limit_lock held."""

    def __init__(self, most, seconds, keys=1):
        self.most, self.seconds, self.keys = most, seconds, keys
        self.seen = collections.OrderedDict()  # key -> [count, when the window ends]

    def wait(self, key=None):
        """Seconds until the next one is allowed, 0 for now."""
        count, ends = self.seen.get(key, (0, 0))
        left = ends - clock()
        return max(1, math.ceil(left)) if count >= self.most and left > 0 else 0

    def add(self, key=None):
        now = clock()
        while self.seen and next(iter(self.seen.values()))[1] <= now:
            self.seen.popitem(last=False)
        if key not in self.seen:
            if len(self.seen) >= self.keys:
                self.seen.popitem(last=False)
            self.seen[key] = [0, now + self.seconds]
        self.seen[key][0] += 1
        return self.seen[key][0] == self.most


class Limited(Exception):
    def __init__(self, wait):
        super().__init__("limited")
        self.wait = wait


_limit_lock = threading.Lock()
_wrong, _wrong_all, _spent, _failed_requests = Limit(*WRONG_PER_PEER, PEERS_KEPT), Limit(*WRONG_IN_ALL), Limit(*ACTIONS), Limit(1, 60)
_known = collections.OrderedDict()  # address -> until when it counts as one that logged in
_actions = threading.BoundedSemaphore(ACTIONS_AT_ONCE)


def spend():
    """One TorBox change or download link. Shared by everyone, because there is one TorBox account behind it."""
    with _limit_lock:
        wait = _spent.wait()
        if wait:
            raise Limited(wait)
        _spent.add()


def peer_name(address):
    """What wrong passwords are counted by: an IPv4 address, or the /64 an IPv6 one is in, as one device can use all of that."""
    ip = ipaddress.ip_address(address)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return str(ip) if ip.version == 4 else str(ipaddress.ip_network((int(ip), 64), strict=False))


def peer_of(address, forwarded=()):
    """The connection's own address. Only when that is a proxy in FLOWS_TRUSTED_PROXIES: the last address in X-Forwarded-For that isn't
    one. Anything further to the left was sent by the client and can be made up."""
    for hop in [address] + [h.strip() for h in reversed(",".join(forwarded).split(","))]:
        try:
            ip = ipaddress.ip_address(hop)
        except ValueError:
            break
        ip = getattr(ip, "ipv4_mapped", None) or ip
        address = str(ip)
        if not any(ip in n for n in TRUSTED_PROXIES or ()):
            break
    return peer_name(address)


def right_password(header):
    if not header.startswith("Basic "):
        return False
    try:
        given = base64.b64decode(header[6:], validate=True).partition(b":")[2]
    except ValueError:
        return False
    return hmac.compare_digest(given, PAGE_PASSWORD.encode())


def check_login(peer, header):
    """(may this request in, seconds to wait). While an address has to wait its password isn't looked at: answering a right one would
    make the limit useless. A right password doesn't clear the count either, or someone behind the same proxy could guess on. A request
    without a password is a browser's first one, not a guess."""
    if not PAGE_PASSWORD:
        return DEMO, 0  # config_problem refuses to start like this, and if it ever runs anyway nothing is shown
    if not header:
        return False, 0
    with _limit_lock:  # from looking at the count to adding to it, so requests at the same time can't get more tries
        wait = _wrong.wait(peer) or (_known.get(peer, 0) <= clock() and _wrong_all.wait())
        if wait:
            return False, wait
        if right_password(header):
            _known[peer] = clock() + KNOWN_FOR
            _known.move_to_end(peer)
            while len(_known) > KNOWN_KEPT or next(iter(_known.values())) <= clock():
                _known.popitem(last=False)
            return True, 0
        one, everyone = _wrong.add(peer), _wrong_all.add()
    if one:
        log(f"Too many wrong page passwords from one address: it has to wait up to {WRONG_PER_PEER[1] // 60} minutes")
    if everyone:
        log(f"Too many wrong page passwords from different addresses: new ones have to wait up to {WRONG_IN_ALL[1] // 60} minutes")
    return False, 0


class Reading:
    """One read that others may be waiting for."""

    def __init__(self):
        self.done, self.value, self.error = threading.Event(), None, None


def cached(key, ttl, fn, fetch=True):
    """None means the read failed, and is kept for a short time only. With fetch off: what is still fresh, or None. Who asks while
    another is already reading waits for that answer, also when it is an error, so many tabs make one request."""
    with _cache_lock:
        now = clock()
        hit = _cache.get(key)
        if hit and now - hit[0] < (ttl if hit[1] is not None else min(ttl, RETRY_FAILED)):
            return hit[1]
        if not fetch:
            return None
        reading, mine = _reading.get(key), False
        if reading is None:
            reading, mine = _reading.setdefault(key, Reading()), True
    if not mine:
        if not reading.done.wait(3 * ANSWER_TIME):
            raise TimeoutError("still reading")
        if reading.error:
            raise reading.error
        return reading.value
    try:
        reading.value = fn()
        with _cache_lock:
            if _reading.get(key) is reading:  # not when forget was called meanwhile: this may be from before the change
                _cache[key] = (now, reading.value)
        return reading.value
    except BaseException as e:
        # Waiting threads each raise their own, as raising one exception in several threads mixes up their tracebacks.
        reading.error = type(e)() if isinstance(e, (TorBoxRefused, TooMuch)) else OSError(type(e).__name__)
        raise
    finally:
        with _cache_lock:
            if _reading.get(key) is reading:
                del _reading[key]
        reading.done.set()


def forget(*keys):
    """The next read is a new one. One that is under way still answers who was waiting for it, but isn't kept."""
    with _cache_lock:
        for key in keys:
            _cache.pop(key, None)
            _reading.pop(key, None)


class TooMuch(OSError):
    """An answer over its size limit."""


def read_all(answer, limit):
    """The body, at most `limit` bytes: counted as they come, whatever Content-Length says or doesn't. The caller closes the answer."""
    declared = str(answer.headers.get("Content-Length") or "")
    if declared.isdecimal() and (len(declared) > 15 or int(declared) > limit):
        raise TooMuch
    parts, size = [], 0
    while True:
        part = answer.read1(min(65536, limit + 1 - size))
        if not part:
            break
        parts.append(part)
        size += len(part)
        if size > limit:
            raise TooMuch
    if getattr(answer, "length", None):
        raise ConnectionError("cut off")
    return b"".join(parts)


def load_json(text):
    """Checks the nesting first. Python's reader calls itself for every level, and on Alpine a thread's small stack can end before Python's own limit:
    that doesn't raise an error, it ends the whole program."""
    if text.count("[") + text.count("{") > JSON_DEPTH:
        depth = 0
        for part in JSON_PARTS.finditer(text):
            depth += {"[": 1, "{": 1, "]": -1, "}": -1}.get(part[0], 0)
            if depth > JSON_DEPTH:
                raise ValueError("nested too deep")
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("nested too deep") from None


def parse_json(body):
    """JSON from the network is UTF-8. json.loads would also guess other encodings, in which the check above reads something else than the parser."""
    return load_json(body.decode("utf-8-sig"))


class Deadline(io.RawIOBase):
    """Reads from a socket with one end time for everything. A socket's own timeout starts again with every byte."""

    def __init__(self, raw, sock, seconds):
        super().__init__()
        self.raw, self.sock, self.ends = raw, sock, clock() + seconds

    def readable(self):
        return True

    def readinto(self, buffer):
        left = self.ends - clock()
        if left <= 0:
            raise TimeoutError("too slow")
        self.sock.settimeout(left)
        return self.raw.readinto(buffer)

    def close(self):
        self.raw.close()
        super().close()


class Answer(http.client.HTTPResponse):
    def __init__(self, sock, *args, **kwargs):
        super().__init__(sock, *args, **kwargs)
        self.fp = io.BufferedReader(Deadline(self.fp.detach(), sock, max(ANSWER_TIME, sock.gettimeout() or 0)))


class HttpConnection(http.client.HTTPConnection):
    response_class = Answer


class HttpsConnection(http.client.HTTPSConnection):
    response_class = Answer


class HttpHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(HttpConnection, req)


class HttpsHandler(urllib.request.HTTPSHandler):
    def __init__(self, context):
        super().__init__(context=context)
        self.tls = context

    def https_open(self, req):
        return self.do_open(HttpsConnection, req, context=self.tls)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry the session cookie somewhere else."""

    def redirect_request(self, *args, **kwargs):
        return None


def make_opener():
    """Certificates and host names are always checked. SSL_CERT_FILE can name a private CA, there is no way to turn the check off."""
    return urllib.request.build_opener(NoRedirect, HttpHandler, HttpsHandler(ssl.create_default_context()))


_opener = make_opener()


def connection_error(e):
    if isinstance(e, TooMuch):
        return TOO_MUCH
    return UNTRUSTED if isinstance(getattr(e, "reason", e), ssl.SSLCertVerificationError) else UNREACHABLE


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
            return r.status, read_all(r, AIO_MAX), r.headers
    except urllib.error.HTTPError as e:
        with e:  # the status says enough, so its body isn't read
            return e.code, b"", e.headers


def aio_login():
    """One attempt, then a pause, so a wrong password can't trip AIOStreams' login rate limit."""
    if time.monotonic() < _aio["retry"]:
        return False
    _aio["retry"] = time.monotonic() + LOGIN_RETRY
    try:
        status, _body, headers = aio_call("/auth/login", {"username": AIO_USER, "password": AIO_PASSWORD})
    except OSError as e:
        # No answer is not a refused password: try again soon, it can't trip the rate limit.
        _aio.update(retry=time.monotonic() + LOGIN_RETRY_UNREACHABLE, error=connection_error(e))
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
            body = parse_json(read_all(r, TORBOX_MAX))
    except urllib.error.HTTPError as e:
        e.close()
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
    spend()
    req = urllib.request.Request(TORBOX_API + path, data=body, method=method, headers={
        "Authorization": "Bearer " + TORBOX_KEY, "Accept": "application/json", "User-Agent": "aiostreams-live-flows", "Content-Type": content_type})
    try:
        with _opener.open(req, timeout=60) as r:
            out = parse_json(read_all(r, CHANGE_MAX))
    except urllib.error.HTTPError as e:
        with e:
            if e.code in (401, 403):
                raise TorBoxRefused() from None
            try:
                out = parse_json(read_all(e, ERROR_MAX))
            except (OSError, ValueError, http.client.HTTPException):
                raise TorBoxSaid(f"TorBox answered {e.code}") from None
        if not isinstance(out, dict):
            raise TorBoxSaid(f"TorBox answered {e.code}") from None
        raise TorBoxSaid(why(out) or f"TorBox answered {e.code}") from None
    finally:
        # The next read shows the change. Also after an error: TorBox may have made it and only the answer got lost.
        forget("tb:mylist", "tb:queued", "tb:me")
    if not isinstance(out, dict):
        raise ValueError("TorBox gave no answer")
    if out.get("success") is False:
        raise TorBoxSaid(why(out) or "TorBox said no")
    if out.get("success") is not True:
        raise ValueError("TorBox gave no answer")
    return out


def why(out):
    """TorBox's own words, when they are words."""
    return next((short(out[k], 200) for k in ("detail", "error") if isinstance(out.get(k), str) and out[k]), "")


def torbox_multipart(path, fields, file=None):
    boundary = "liveflows" + hashlib.sha256(os.urandom(16)).hexdigest()[:24]
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode() for name, value in fields.items()]
    if file:
        safe = "".join(c for c in file[0] if c.isalnum() or c in "._- ") or "upload.torrent"
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe}"\r\nContent-Type: application/x-bittorrent\r\n\r\n'.encode() + file[1] + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return torbox_send("POST", path, b"".join(parts), "multipart/form-data; boundary=" + boundary)


def tab_enabled():
    return bool(TORBOX_KEY or DEMO) and not HIDE


def tab_controls():
    """Buttons and download links only with TORBOX_CONTROLS: everyone who knows the page password could use them."""
    return TORBOX_CONTROLS and tab_enabled() and bool(PAGE_PASSWORD) and not DEMO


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
        "created": t.get("created_at"), "cached_at": t.get("cached_at"),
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
        forget("tb:mylist")
        out["error"] = "TorBox refused the API key. Check TORBOX_API_KEY"
    except TooMuch:
        out["error"] = TORBOX_TOO_MUCH
    except (OSError, ValueError, AttributeError, TypeError):
        out["error"] = "Can't reach TorBox's API"
    return out


class BadInput(Exception):
    """The request itself is wrong. Its text is shown, so it never repeats what was sent."""


def only(body, *names):
    if set(body) - set(names):
        raise BadInput("Unknown field")


def whole_number(value, what, least=1):
    """An ID as a number, or as the digits the page reads back from its own HTML."""
    if isinstance(value, str) and re.fullmatch("0|[1-9][0-9]{0,15}", value):
        value = int(value)
    if type(value) is not int or not least <= value < 2**53:  # type(): True is an int too
        raise BadInput(f"The {what} isn't valid")
    return value


def text(value, what, most, controls=False):
    """Text as it is: not trimmed, shortened or made from something else."""
    if not isinstance(value, str) or not value.strip():
        raise BadInput(f"The {what} must be text")
    if len(value) > most:
        raise BadInput(f"The {what} is longer than {most} characters")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise BadInput(f"The {what} isn't valid") from None
    if not controls and re.search(r"[\x00-\x1f\x7f-\x9f]", value):
        raise BadInput(f"The {what} has characters that aren't allowed")
    return value


def yes_or_no(body, name):
    value = body.get(name, False)
    if type(value) is not bool:
        raise BadInput(f"{name} must be true or false")
    return value


def magnet_link(value):
    text(value, "magnet link", MAGNET_MAX)
    try:
        fields = urllib.parse.parse_qsl(value[8:], max_num_fields=1000) if value.startswith("magnet:?") else []
    except ValueError:
        fields = []
    hashes = (v for k, v in fields if re.fullmatch(r"xt(\.[0-9]+)?", k))
    if not any(re.fullmatch("urn:btih:([0-9a-fA-F]{40}|[2-7a-zA-Z]{32})|urn:btmh:1220[0-9a-fA-F]{64}", h) for h in hashes):
        raise BadInput("That isn't a magnet link for a torrent")
    return value


def bdecode(data):
    """The one dictionary a .torrent file is. Reads front to back without recursion and stops at the first thing that is wrong."""
    at, items, root, stack = 0, 0, None, []  # stack: [container, the key that waits for its value]
    while at < len(data):
        kind = data[at:at + 1]
        if kind == b"e":
            if not stack or stack[-1][1] is not None:
                break
            stack.pop()
            at += 1
            if not stack:
                if at == len(data):
                    return root
                break
            continue
        items += 1
        if items > TORRENT_ITEMS:
            break
        if kind in (b"d", b"l"):
            value = {} if kind == b"d" else []
            at += 1
        elif kind == b"i":
            found = re.compile(rb"i(0|-?[1-9][0-9]{0,19})e").match(data, at)
            if not found:
                break
            value, at = int(found[1]), found.end()
        else:
            found = re.compile(rb"(0|[1-9][0-9]{0,7}):").match(data, at)
            if not found or found.end() + int(found[1]) > len(data):
                break
            at = found.end() + int(found[1])
            value = data[found.end():at]
        if not stack:
            if kind != b"d":
                break
            root = value
        elif isinstance(stack[-1][0], list):
            stack[-1][0].append(value)
        elif stack[-1][1] is None:
            if not isinstance(value, bytes) or value in stack[-1][0]:
                break
            stack[-1][1] = value
            continue
        else:
            stack[-1][0][stack[-1][1]], stack[-1][1] = value, None
        if kind in (b"d", b"l"):
            if len(stack) >= TORRENT_DEPTH:
                break
            stack.append([value, None])
    raise BadInput("That isn't a valid .torrent file")


def torrent_file(value):
    """(name, bytes) of an uploaded .torrent that has what every one of them has."""
    if not isinstance(value, dict):
        raise BadInput("The file isn't valid")
    only(value, "name", "data")
    name, data = text(value.get("name"), "file name", FILE_NAME_MAX), value.get("data")
    if not isinstance(data, str):
        raise BadInput("The file isn't valid")
    if len(data) > (TORRENT_MAX + 2) // 3 * 4:
        raise BadInput("The .torrent file is over 5 MB")
    try:
        data = base64.b64decode(data, validate=True)
    except ValueError:
        raise BadInput("The file isn't valid") from None
    if len(data) > TORRENT_MAX:
        raise BadInput("The .torrent file is over 5 MB")
    info = bdecode(data).get(b"info")
    good = isinstance(info, dict) and isinstance(info.get(b"name"), bytes) and isinstance(info.get(b"piece length"), int) and info[b"piece length"] > 0
    if good:
        pieces, size, files = info.get(b"pieces"), info.get(b"length"), info.get(b"files")
        first = isinstance(pieces, bytes) and len(pieces) % 20 == 0 and (isinstance(size, int) and size >= 0) != (isinstance(files, list) and len(files) > 0)
        second = info.get(b"meta version") == 2 and isinstance(info.get(b"file tree"), dict)
        good = first or second
    if not good:
        raise BadInput("That isn't a valid .torrent file")
    return name, data


def short(value, most=120):
    """For messages only."""
    return value if len(value) <= most else value[:most - 1] + "…"


def tab_link(body):
    """A download link for one file, or a zip of all. TorBox makes the link; the key never goes to the browser."""
    only(body, "torrent", "file")
    params = {"token": TORBOX_KEY, "torrent_id": whole_number(body.get("torrent"), "torrent ID"), "redirect": "false"}
    if body.get("file") == "zip":
        params["zip_link"] = "true"
    else:
        params["file_id"] = whole_number(body.get("file"), "file ID", 0)
    spend()
    data = torbox_get("/torrents/requestdl", params)
    if not isinstance(data, str) or not re.fullmatch(r"https://[^\s\x00-\x1f\x7f]{1,8000}", data):
        raise ValueError("TorBox gave no link")
    return data


def tab_action(body):
    """One button press. Returns the text the page shows. Everything is checked before anything is counted or sent: each branch calls
    torbox_send last."""
    op = body.get("op")
    if op == "add":
        return tab_add(body)
    if not isinstance(op, str) or op not in (*TORBOX_TORRENT_OPS, "queue_start", "queue_delete", "rename"):
        raise BadInput("Unknown action")
    only(body, "op", "id", "name", *(("new_name",) if op == "rename" else ()))
    item = whole_number(body.get("id"), "ID")
    # Only for the message. It is the torrent's own name, whatever is in it.
    label = short(text(body["name"], "name", LABEL_MAX, controls=True) if body.get("name") not in (None, "") else str(item))
    if op in TORBOX_TORRENT_OPS:
        torbox_send("POST", "/torrents/controltorrent", json.dumps({"torrent_id": item, "operation": op}).encode(), "application/json")
        done = {"reannounce": "reannounced", "resume": "resumed", "delete": "deleted"}[op]
    elif op == "rename":
        name = text(body.get("new_name"), "new name", RENAME_MAX)
        kept = RENAME_REMOVED.sub("", name).strip()
        if len(kept) < RENAME_MIN:
            raise BadInput(f"The new name needs at least {RENAME_MIN} characters, not counting < > : \" / \\ | ? *")
        # Only the ID and the name: edittorrent overwrites what it is sent and keeps what is left out, such as the tags.
        torbox_send("PUT", "/torrents/edittorrent", json.dumps({"torrent_id": item, "name": name}).encode(), "application/json")
        done = "renamed to " + short(kept)
    else:
        torbox_send("POST", "/queued/controlqueued", json.dumps({"queued_id": item, "operation": op.split("_", 1)[1]}).encode(), "application/json")
        done = "started from the queue" if op == "queue_start" else "removed from the queue"
    event("warn" if op in ("delete", "queue_delete") else "info", f"TorBox: {label} {done}")
    return f"{label} {done}"


def tab_add(body):
    only(body, "op", "magnet", "file", "new_name", "seed", "only_cached", "as_queued")
    magnet, file = body.get("magnet"), body.get("file")
    if (magnet is None) == (file is None):
        raise BadInput("Give one magnet link or one .torrent file")
    seed = body.get("seed", 1)
    if type(seed) is not int or seed not in (1, 2, 3):
        raise BadInput("The seeding choice isn't valid")
    fields = {"seed": str(seed), "allow_zip": "true"}
    if body.get("new_name") is not None:
        fields["name"] = text(body["new_name"], "name", NAME_MAX)
    if yes_or_no(body, "only_cached"):
        fields["add_only_if_cached"] = "true"
    if yes_or_no(body, "as_queued"):
        fields["as_queued"] = "true"
    if magnet is not None:
        fields["magnet"] = magnet_link(magnet)
    else:
        file = torrent_file(file)
    out = torbox_multipart("/torrents/createtorrent", fields, file)
    detail = short(out["detail"], 200) if isinstance(out.get("detail"), str) and out["detail"] else "Added"
    event("info", "TorBox: added " + short(fields.get("name") or (file[0] if file else "a magnet link")) + " · " + detail)
    return detail


@broken_answers
def torbox_status_page():
    """TorBox's public status page (no key): the watched parts that aren't operational, and open notices about them."""
    req = urllib.request.Request(TORBOX_STATUS, headers={"Accept": "application/json", "User-Agent": "aiostreams-live-flows"})
    try:
        with _opener.open(req, timeout=10) as r:
            included = parse_json(read_all(r, STATUS_MAX)).get("included") or []
    except urllib.error.HTTPError as e:
        e.close()
        raise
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
        _problems.discard("torbox status")
    except TooMuch:
        problem("torbox status", "TorBox's status page sent more data than Live Flows accepts")
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    try:
        me = (demo.torbox("/user/me") if demo else torbox_get("/user/me")) or {}
        out["account"] = {"plan": TORBOX_PLANS.get(me.get("plan")), "expires": me.get("premium_expires_at"), "renews": me.get("is_subscribed") is True}
        out["torrents"] = torrent_counts(demo.torbox("/torrents/mylist") if demo else torbox_get("/torrents/mylist"))
    except TorBoxRefused:
        out["error"] = "TorBox refused the API key. Check TORBOX_API_KEY"
    except TooMuch:
        out["error"] = TORBOX_TOO_MUCH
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
            _problems.discard("size " + path)
            if status == 200:
                data = parse_json(body).get("data")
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
    except TooMuch:
        problem("size " + path, TOO_MUCH)
        return None, TOO_MUCH
    except OSError as e:
        return None, connection_error(e)


def read_version(fetch=True):
    def read():
        if DEMO:
            return demo.VERSION
        try:
            status, body, _h = aio_call("/status")
            return (parse_json(body).get("data") or {}).get("version") if status == 200 else None
        except (OSError, ValueError, AttributeError):
            return None
    return cached("version", 300, read, fetch)


def source_of(transport, url):
    """Only this label leaves the program, never the URL. AIOStreams doesn't say which debrid service a stream uses. With
    FLOWS_HIDE_VIEWERS a host without a name in FLOWS_SOURCE_NAMES is "Other": host names can be internal ones."""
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
    if HIDE and key not in BUILTIN_SOURCES and not SOURCE_NAMES.get(key):
        key = "other"
    return SOURCE_NAMES.get(key) or BUILTIN_SOURCES.get(key, key)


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
    fetch = feed["ok"] or feed["error"] not in (UNREACHABLE, UNTRUSTED)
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
            clean_saved() if HIDE and not DEMO else save()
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
    timeout = 10  # for the whole request to come in, so a slow or silent connection can't hold its thread

    def setup(self):
        super().setup()
        self.incoming = Deadline(self.rfile.detach(), self.connection, self.timeout)
        self.rfile = io.BufferedReader(self.incoming)

    def send(self, code, kind, body, extra=()):
        self.connection.settimeout(SEND_TIME)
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

    def let_in(self):
        """True, or the answer is already sent."""
        peer = peer_of(self.client_address[0], self.headers.get_all("X-Forwarded-For") or [])
        good, wait = check_login(peer, self.headers.get("Authorization", ""))
        if wait:
            self.wait_first(wait, f"Too many wrong passwords. Try again in {wait} seconds")
        elif not good:
            self.send(401, "text/plain", b"password required", [("WWW-Authenticate", 'Basic realm="AIOStreams Live Flows", charset="UTF-8"')])
        return good

    def wait_first(self, seconds, text, code=429):
        self.send(code, "application/json", json.dumps({"error": text}).encode(), [("Retry-After", str(seconds))])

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
        elif not self.let_in():
            pass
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
        """Only the TorBox tab's buttons and download links. They need TORBOX_CONTROLS, the page password, and a header no other site
        can send without asking."""
        path = self.path.split("?", 1)[0]
        if path not in ("/api/torbox/action", "/api/torbox/link"):
            return self.send(404, "text/plain", b"not found")
        if not self.let_in():
            return None
        if self.headers.get("X-Live-Flows") != "1":
            return self.send_json(403, {"error": "Missing header"})
        if not tab_controls():
            return self.send_json(403, {"error": "TorBox controls are off. Set TORBOX_CONTROLS=1 to allow them" if tab_enabled() and not DEMO else "Not available here"})
        # Before the body is read: uploads are held in memory, and TorBox can take a minute to answer.
        if not _actions.acquire(blocking=False):
            return self.wait_first(5, "Other TorBox changes are still being made. Try again in a few seconds")
        try:
            return self.torbox_post(path)
        finally:
            _actions.release()

    def torbox_post(self, path):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0:
                raise ValueError("length")
            if n > 8 * 2**20:
                return self.send_json(413, {"error": "Too large"})
            self.incoming.ends = clock() + BODY_TIME
            body = parse_json(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body")
        except ValueError:
            return self.send_json(400, {"error": "Bad request"})
        try:
            if path == "/api/torbox/link":
                try:
                    return self.send_json(200, {"url": tab_link(body)})
                except ValueError:
                    return self.send_json(502, {"error": "TorBox gave no link"})
            return self.send_json(200, {"ok": True, "detail": tab_action(body)})
        except BadInput as e:
            return self.send_json(400, {"error": str(e)})
        except Limited as e:
            return self.wait_first(e.wait, f"Too many TorBox changes and links in a short time. Try again in {e.wait} seconds")
        except TorBoxRefused:
            return self.send_json(502, {"error": "TorBox refused the API key"})
        except TooMuch:
            return self.send_json(502, {"error": TORBOX_TOO_MUCH})
        except TorBoxSaid as e:
            return self.send_json(502, {"error": str(e)})
        except (TypeError, ValueError):  # what was sent is checked by now, so this is about the answer
            return self.send_json(502, {"error": "TorBox gave an answer that Live Flows doesn't understand"})
        except OSError:
            return self.send_json(502, {"error": "Can't reach TorBox's API"})

    def log_message(self, *args):
        pass


class BusyHandler(Handler):
    """For the spare handlers: says that there are too many requests, but still answers the health check."""
    timeout = 2

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/health":
            return super().do_GET()
        return self.wait_first(2, "Too many requests at the same time", 503)

    def do_POST(self):
        self.wait_first(2, "Too many requests at the same time", 503)


class Server(http.server.HTTPServer):
    """One daemon thread per request like ThreadingHTTPServer, but never more than there is room for: that is settled before a thread
    starts. Stopping doesn't wait for them."""
    request_queue_size = BACKLOG

    def __init__(self, address, handler, handlers=HANDLERS, spare=SPARE_HANDLERS):
        self.room = [(threading.BoundedSemaphore(handlers), handler), (threading.BoundedSemaphore(spare), BusyHandler)]
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        for slots, handler in self.room:
            if slots.acquire(blocking=False):
                break
        else:
            return self.turn_away(request)
        try:
            threading.Thread(target=self.work, args=(request, client_address, slots, handler), daemon=True).start()
        except BaseException:
            slots.release()
            raise  # the caller closes the connection
        return None

    def work(self, request, client_address, slots, handler):
        try:
            try:
                handler(request, client_address, self)
            except Exception:
                self.handle_error(request, client_address)
            finally:
                self.shutdown_request(request)
        finally:
            slots.release()

    def turn_away(self, request):
        """Even the spare handlers are taken. This runs in the thread that accepts connections, so it never waits."""
        try:
            request.setblocking(False)
            request.send(b"HTTP/1.0 503 Service Unavailable\r\nRetry-After: 2\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        except OSError:
            pass
        self.shutdown_request(request)

    def handle_error(self, request, client_address):
        """A browser that went away is normal. Anything else is logged without its text or the address, at most once a minute."""
        e = sys.exc_info()[1]
        if isinstance(e, (ConnectionError, TimeoutError)):
            return
        with _limit_lock:
            if _failed_requests.wait():
                return
            _failed_requests.add()
        log(f"A request failed: {type(e).__name__}")


def config_problem():
    if DEMO:
        return None
    needed = (("AIOSTREAMS_URL", AIO_URL), ("AIOSTREAMS_USER", AIO_USER), ("AIOSTREAMS_PASSWORD", AIO_PASSWORD), ("FLOWS_PASSWORD", PAGE_PASSWORD))
    missing = [n for n, v in needed if not v.strip()]
    if missing:
        why = " FLOWS_PASSWORD is the password for opening this page, which shows who is watching what." if "FLOWS_PASSWORD" in missing else ""
        return "Missing " + ", ".join(missing) + ". Set them, or set FLOWS_DEMO=1 to try the page with simulated data." + why
    try:
        url = urllib.parse.urlsplit(AIO_URL)
        good = url.scheme in ("http", "https") and url.hostname and url.port != 0
    except ValueError:
        good = False
    # None of these repeat the address: it could hold a password.
    if not good:
        return "AIOSTREAMS_URL must be a full address, such as https://aiostreams.example.org"
    if "@" in url.netloc:
        return "AIOSTREAMS_URL must not contain a login. Use AIOSTREAMS_USER and AIOSTREAMS_PASSWORD"
    if TRUSTED_PROXIES is None:
        return "FLOWS_TRUSTED_PROXIES must be IP addresses or ranges separated by commas, such as 192.0.2.10 or 192.0.2.0/24"
    if url.scheme == "http" and not AIO_ALLOW_HTTP:
        return ("AIOSTREAMS_URL uses http://, which sends the admin login unencrypted. Use an https:// address, or set AIOSTREAMS_ALLOW_HTTP=1 "
                "if the connection stays on a private Docker network where you trust every container.")
    return None


def open_to_network():
    """Plain HTTP that other devices can reach: a page password doesn't help against someone reading along. Not in the demo, which has
    nothing private, nor in the image, where Docker's port setting decides who can connect."""
    if DEMO or env_on("FLOWS_IN_CONTAINER") or BIND == "localhost":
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
    if not DEMO and AIO_URL.lower().startswith("http:"):
        log("AIOSTREAMS_ALLOW_HTTP is on: the AIOStreams login is sent unencrypted")
    if open_to_network():
        log("Warning: other devices can connect over plain HTTP, which sends the page password and viewer data unencrypted. Use FLOWS_BIND=127.0.0.1 with an SSH tunnel or HTTPS at a reverse proxy")
    # Said either way, so a key that never reached the container shows up in the container's log.
    log("TorBox on" if TORBOX_KEY or DEMO else "TorBox off: no TORBOX_API_KEY in the container")
    if tab_controls():
        log("TorBox controls on: everyone with the page password can change the TorBox account")
    threading.Thread(target=poller, daemon=True).start()
    if TORBOX_KEY or DEMO:
        threading.Thread(target=torbox_loop, daemon=True).start()
    Server((BIND, PORT), Handler).serve_forever()
