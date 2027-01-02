#!/usr/bin/env python3
"""The part of AIOStreams that Live Flows reads, with made-up data, for upgrade.py. Runs inside a container of its own.

MOCK_USER and MOCK_PASSWORD are the only login. MOCK_DAYS is [[start of a day in ms, bytes], ...]: the traffic it reports, each day with one
finished stream of the same size. Anything else than the login and the known reads is refused and logged as UNEXPECTED."""
import http.server
import json
import os
import secrets
import time

DAYS = json.loads(os.environ.get("MOCK_DAYS") or "[]")
LOGIN = {"username": os.environ.get("MOCK_USER"), "password": os.environ.get("MOCK_PASSWORD")}
SESSION = "aiostreams.session=" + secrets.token_hex(16)


def entries():
    return [{"id": f"mock-{start}", "transport": "proxy", "username": "test-viewer", "clientIp": "203.0.113.5", "filename": "Test.Film.mkv", "displayUrl": "https://x/debrid/playback/x",
             "size": size, "bytesServed": size, "requests": 1, "startedAt": start + 3600_000, "endedAt": start + 7200_000, "endReason": "idle"} for start, size in DAYS]


def answer(path):
    name, _, query = path.removeprefix("/api/v1/dashboard/").partition("?")
    if name == "streams/live":
        return {"streams": [], "summary": {"totalBytesPerSec": 0}}
    if name == "streams/history":
        return {"entries": entries() if "offset=" not in query or query.endswith("offset=0") else []}
    if name == "streams/bandwidth":
        return {"total": sum(size for _, size in DAYS), "series": [{"bucketMs": start, "bytes": size} for start, size in DAYS]}
    if name == "analytics/addons":
        return {"addons": [{"presetId": "test-addon", "requests": 9, "errors": 0, "errorRate": 0, "avgLatencyMs": 100}]}
    if name == "analytics/overview":
        return {"requests24h": 9}
    if name == "system":
        return {"cpu": {"cores": 2, "total": 5, "process": 1, "loadavg": [0.1, 0.1, 0.1]}, "memory": {"total": 2**32, "used": 2**30, "rss": 2**27}, "disk": {"total": 2**36, "used": 2**33},
                "process": {"uptimeSec": 60}, "history": [{"ts": int(time.time() * 1000), "cpu": {"total": 5}, "memory": {"used": 2**30}}]}
    return None


class Mock(http.server.BaseHTTPRequestHandler):
    def reply(self, status, data, cookie=None):
        body = json.dumps({"data": data}).encode()
        self.send_response(status)
        if cookie:
            self.send_header("Set-Cookie", cookie + "; Path=/; HttpOnly")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def unexpected(self):
        print("UNEXPECTED", self.command, self.path, flush=True)
        self.reply(405, None)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path != "/api/v1/auth/login":
            return self.unexpected()
        good = json.loads(body) == LOGIN
        print("login", "accepted" if good else "refused", flush=True)
        self.reply(200 if good else 401, {}, SESSION if good else None)

    def do_GET(self):
        if self.path == "/api/v1/status":
            return self.reply(200, {"version": "mock"})
        if self.headers.get("Cookie") != SESSION:
            return self.reply(401, None)
        data = answer(self.path) if self.path.startswith("/api/v1/dashboard/") else None
        if data is None:
            return self.unexpected()
        self.reply(200, data)

    do_PUT = do_PATCH = do_DELETE = unexpected

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    if not all(LOGIN.values()):
        raise SystemExit("MOCK_USER and MOCK_PASSWORD are needed")
    http.server.ThreadingHTTPServer(("0.0.0.0", 3000), Mock).serve_forever()
