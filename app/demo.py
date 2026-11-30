"""Simulated answers in the same shape as AIOStreams' dashboard feed, for FLOWS_DEMO=1.

The addresses come from the ranges reserved for documentation, and the films are free open-movie or public-domain titles.
"""
import math
import time

VERSION = "demo"
GB = 2**30
COUNTRIES = {"203.0.113.24": "no", "198.51.100.77": "hu", "192.0.2.140": "de", "2001:db8:51::8": "ro", "203.0.113.90": "se"}
# id, user, ip, file, size, url, transport, cycle seconds, share of the cycle playing, Mbit/s
SESSIONS = [
    ("a", "anna", "203.0.113.24", "Big.Buck.Bunny.2008.2160p.BluRay.REMUX.HEVC.mkv", 38 * GB, "https://x/debrid/playback/x", "proxy", 2400, 0.9, 62),
    ("b", "bence", "198.51.100.77", "Sintel.2010.1080p.BluRay.x264.mkv", 9 * GB, "https://addon.example.org/stream/x", "proxy", 1500, 0.8, 14),
    ("c", "clara", "192.0.2.140", "Tears.of.Steel.2012.1080p.WEB-DL.mkv", 6 * GB, "https://x/debrid/playback/x", "proxy", 1100, 0.7, 11),
    ("d", "dani", "2001:db8:51::8", "Night.of.the.Living.Dead.1968.1080p.BluRay.mkv", 12 * GB, "https://x/usenet/x", "usenet", 1800, 0.6, 18),
]
USERS = {s[2]: s[1] for s in SESSIONS} | {"203.0.113.90": "eszter"}
ADDONS = [("comet", 1840, 3, 0.2, 620), ("mediafusion", 1612, 12, 0.7, 910), ("torbox-search", 1533, 0, 0.0, 340), ("newznab", 702, 21, 3.0, 2300)]
ENDED = [
    ("Elephants.Dream.2006.1080p.BluRay.mkv", "203.0.113.90", "idle", 6, 41, 3.2),
    ("Cosmos.Laundromat.2015.1080p.WEB-DL.mkv", "198.51.100.77", "idle", 19, 12, 1.1),
    ("Spring.2019.2160p.WEB-DL.mkv", "203.0.113.24", "stale", 48, 7, 0.6),
    ("The.General.1926.1080p.BluRay.mkv", "192.0.2.140", "idle", 95, 78, 7.4),
    ("Nosferatu.1922.1080p.BluRay.mkv", "2001:db8:51::8", "stopped", 170, 22, 2.0),
]


def session(s, now):
    """What one simulated viewer is doing at time now (seconds), or None if it is between films."""
    key, user, ip, name, size, url, transport, cycle, on, mbit = s
    played = (now + cycle * "abcd".index(key) / 4 + cycle * on / 2) % cycle
    if played >= cycle * on:
        return None
    paused = played > cycle * on * 0.88
    wave = 1 + 0.28 * math.sin(now / 37 + cycle) + 0.14 * math.sin(now / 9 + cycle)
    bps = 0 if paused else int(mbit * wave * 1e6 / 8)
    served = min(int(played * mbit * 1e6 / 8), int(size * 0.97))
    return {
        "id": f"{key}{int(now - played)}", "transport": transport, "username": user, "clientIp": ip, "targetKey": "demo", "filename": name,
        "displayUrl": url, "size": size, "bytesServed": served, "requests": 1 + int(played / 300), "startedAt": int((now - played) * 1000),
        "activity": "paused" if paused else "streaming", "start": 0, "currentBytes": served, "bytesPerSec": bps,
    }


def live(now):
    streams = [x for x in (session(s, now) for s in SESSIONS) if x]
    return {"streams": streams, "summary": {"totalBytesPerSec": sum(x["bytesPerSec"] for x in streams)}}


def backfill(points, step):
    """The chart would start empty otherwise."""
    now = time.time()
    for i in range(points - 1, 0, -1):
        t = now - i * step
        yield int(t * 1000), live(t)["summary"]["totalBytesPerSec"] * 8 / 1e6


def day_bytes(i):
    """Bytes for day i, where 30 is today, as in AIOStreams' 30-day bandwidth series."""
    return int((34 + 22 * math.sin(i / 2.3) + 15 * math.sin(i * 1.7)) * GB)


def days():
    """90 days of totals, split by source for the last 40, so paging back and the "Not split" part both show."""
    day = 86400000
    today = int(time.time() * 1000) // day * day
    totals, split = [], {}
    for k in range(90):
        t, b = today - k * day, day_bytes(30 - k)
        totals.append([t, b])
        if k < 40:
            w = 0.5 + 0.15 * math.sin(k / 3)
            split[t] = {"Debrid": int(b * w), "addon.example.org": int(b * (0.82 - w)), "Usenet": b - int(b * w) - int(b * (0.82 - w))}
    return totals, split


def read(path):
    now = time.time()
    if path == "/dashboard/streams/live":
        return live(now)
    if path.startswith("/dashboard/streams/history"):
        return {"entries": [{
            "id": name, "transport": "proxy", "username": USERS.get(ip, ""), "clientIp": ip, "filename": name, "displayUrl": "https://x/debrid/playback/x",
            "size": int(served * GB * 1.2), "bytesServed": int(served * GB), "requests": 2 + minutes // 12,
            "startedAt": int((now - (ago + minutes) * 60) * 1000), "endedAt": int((now - ago * 60) * 1000), "endReason": reason,
        } for name, ip, reason, ago, minutes, served in ENDED]}
    if path.startswith("/dashboard/streams/bandwidth"):
        day = 86400000
        today = int(now * 1000) // day * day
        series = [{"bucketMs": today - (30 - i) * day, "bytes": day_bytes(i)} for i in range(31)]
        return {"total": sum(b["bytes"] for b in series), "series": series}
    if path.startswith("/dashboard/analytics/addons"):
        return {"addons": [{"presetId": n, "requests": r, "errors": e, "errorRate": p, "avgLatencyMs": ms} for n, r, e, p, ms in ADDONS]}
    if path == "/dashboard/system":
        return {"cpu": {"cores": 4, "total": int(18 + 7 * math.sin(now / 23)), "loadavg": [round(0.7 + 0.3 * math.sin(now / 41), 2)]},
                "memory": {"total": 8 * GB, "used": int(3.4 * GB)}, "disk": {"total": 80 * GB, "used": 31 * GB}}
    raise ValueError(path)


# TorBox, when the demo shows it: a plan, a few torrents and no problems on the status page.
def torbox(path):
    if path == "/user/me":
        return {"plan": 2, "is_subscribed": True, "premium_expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 41 * 86400))}
    if path == "/torrents/mylist":
        return ([{"download_state": "cached", "download_finished": True}] * 23 + [{"download_state": "downloading", "download_finished": False}] * 2
                + [{"download_state": "expired", "download_finished": True}])
    raise ValueError(path)


TAB_TORRENTS = [
    # name, state, finished, size GB, files, hours ago, cached, private
    ("Big.Buck.Bunny.2008.2160p.BluRay.REMUX.HEVC", "cached", True, 38, 1, 3, True, False),
    ("Sintel.2010.1080p.BluRay.x264", "cached", True, 9, 2, 20, True, False),
    ("Tears.of.Steel.2012.1080p.WEB-DL", "uploading", True, 6, 1, 30, True, True),
    ("Cosmos.Laundromat.2015.1080p.WEB-DL", "downloading", False, 4, 3, 1, False, False),
    ("Elephants.Dream.2006.1080p.BluRay", "expired", True, 3, 1, 900, False, False),
    ("Spring.2019.2160p.WEB-DL", "stalled (no seeds)", False, 11, 1, 70, False, True),
]


def torbox_tab(path):
    """The TorBox tab's reads: the same account as torbox(), with named torrents and an empty queue."""
    if path == "/torrents/mylist":
        now = time.time()
        stamp = lambda h: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - h * 3600))
        out = []
        for i, (name, state, done, size, files, ago, cached, private) in enumerate(TAB_TORRENTS):
            out.append({"id": 1000 + i, "name": name, "hash": f"{i:040x}", "download_state": state, "download_finished": done,
                        "size": size * GB, "progress": 1.0 if done else 0.42, "cached": cached, "private": private,
                        "created_at": stamp(ago), "cached_at": stamp(ago) if cached else None,
                        "download_speed": 0 if done else 3_100_000, "seeds": None if done else 12, "peers": None if done else 30, "eta": None if done else 1500,
                        "files": [{"id": j, "name": f"{name}.part{j + 1}.mkv" if files > 1 else f"{name}.mkv", "size": size * GB / files} for j in range(files)]})
        return out
    if path == "/queued/getqueued":
        return []
    return torbox(path)


def torbox_status():
    return {"issues": [], "reports": []}
