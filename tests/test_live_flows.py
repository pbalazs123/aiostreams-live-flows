"""Runs the real code against a fake AIOStreams. Run with: python -m unittest discover tests"""
import base64
import collections
import contextlib
import hashlib
import html.parser
import http.client
import http.server
import io
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import live_flows as lf  # noqa: E402
sys.path.insert(1, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import mock_aiostreams  # noqa: E402
import release  # noqa: E402
import upgrade  # noqa: E402

SECRET_URL = "https://stream.example.net/stream/SECRET-TOKEN/file.mkv"
LIVE = {"streams": [
    {"id": "s1", "transport": "proxy", "username": "friend", "clientIp": "203.0.113.5", "targetKey": "SECRET-KEY", "filename": "Film.One.mkv",
     "displayUrl": SECRET_URL, "size": 100, "bytesServed": 10, "requests": 1, "startedAt": 1, "activity": "streaming", "start": 5, "currentBytes": 5, "bytesPerSec": 1000000},
    {"id": "s2", "transport": "proxy", "username": "pal", "clientIp": "198.51.100.9", "targetKey": "SECRET-KEY", "filename": "Film.Two.mkv",
     "displayUrl": "https://aio.example.net/debrid/playback/SECRET-TOKEN", "size": 100, "bytesServed": 10, "requests": 1, "startedAt": 1, "activity": "paused", "bytesPerSec": 0},
    {"id": "s3", "transport": "usenet", "username": "", "clientIp": "198.51.100.10", "targetKey": "SECRET-KEY", "filename": "Film.Three.mkv", "size": 0, "bytesPerSec": 0},
], "summary": {"totalBytesPerSec": 1000000}}
ANSWERS = {
    "/api/v1/dashboard/streams/live": LIVE,
    "/api/v1/dashboard/streams/history?limit=8": {"entries": [
        {"id": "h1", "transport": "proxy", "username": "friend", "clientIp": "203.0.113.5", "targetKey": "SECRET-KEY", "filename": "Old.Film.mkv",
         "displayUrl": SECRET_URL, "bytesServed": 5, "startedAt": 1, "endedAt": 2, "endReason": "idle"}]},
    "/api/v1/dashboard/streams/bandwidth?window=30d": {"total": 2**30, "series": [{"bucketMs": 1, "bytes": 2**30}]},
    "/api/v1/dashboard/streams/history?limit=500&offset=0": {"entries": [
        {"id": "h1", "transport": "proxy", "username": "friend", "clientIp": "203.0.113.5", "targetKey": "SECRET-KEY", "filename": "Old.Film.mkv",
         "displayUrl": SECRET_URL, "bytesServed": 3 * 2**30, "startedAt": "NOW-1h", "endedAt": "NOW"},
        {"id": "h2", "transport": "proxy", "username": "pal", "clientIp": "198.51.100.9", "targetKey": "SECRET-KEY", "filename": "Old.Two.mkv",
         "displayUrl": "https://aio.example.net/debrid/playback/SECRET-TOKEN", "bytesServed": 2**30, "startedAt": "NOW-1h", "endedAt": "NOW"},
        {"id": "h3", "transport": "proxy", "username": "pal", "clientIp": "198.51.100.9", "targetKey": "SECRET-KEY", "filename": "Ancient.mkv",
         "displayUrl": SECRET_URL, "bytesServed": 9 * 2**30, "startedAt": 1, "endedAt": 2}]},
    "/api/v1/dashboard/analytics/addons?range=24h": {"addons": [{"presetId": "comet", "requests": 9, "errors": 1, "errorRate": 11.1, "avgLatencyMs": 100}]},
    "/api/v1/dashboard/analytics/overview": {"totalUsers": 77001, "newUsers": {"d1": 77002}, "requests24h": 4321},
    "/api/v1/dashboard/system": {"cpu": {"cores": 4, "total": 12, "loadavg": [0.5, 0, 0]}, "memory": {"total": 8, "used": 5, "rss": 2}, "disk": {"path": "/SECRET-PATH", "total": 9, "used": 3},
                                 "history": [1], "process": {"pid": 1}},
}


class FakeAio(http.server.BaseHTTPRequestHandler):
    seen = []
    login_status = 200
    feed_status = 200
    feed_body = None
    expire_next = False

    def reply(self, status, payload, cookie=None, location=None):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        cls = type(self)
        length = int(self.headers.get("Content-Length", 0))
        creds = json.loads(self.rfile.read(length))
        cls.seen.append(("POST", self.path, None))
        ok = cls.login_status == 200 and creds == {"username": "watcher", "password": "pw"}
        self.reply(200 if ok else (cls.login_status if cls.login_status != 200 else 401), {"data": {}},
                   "aiostreams.session=abc; Path=/; HttpOnly" if ok else None)

    def do_GET(self):
        cls = type(self)
        cls.seen.append(("GET", self.path, self.headers.get("Cookie")))
        if self.path == "/api/v1/status":
            self.reply(200, {"data": {"version": "9.9.9", "users": 3, "settings": {"x": "SECRET-SETTING"}}})
        elif cls.expire_next:
            cls.expire_next = False
            self.reply(401, {"data": None})
        elif cls.feed_status != 200:
            self.reply(cls.feed_status, {"data": None})
        elif cls.feed_body is not None:
            self.reply(200, cls.feed_body)
        elif self.headers.get("Cookie") != "aiostreams.session=abc":
            self.reply(401, {"data": None})
        else:
            now = int(time.time() * 1000)
            body = json.dumps({"data": ANSWERS[self.path]}).replace('"NOW-1h"', str(now - 3600000)).replace('"NOW"', str(now))
            self.reply(200, body.encode())

    def log_message(self, *args):
        pass


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.aio = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeAio)
        threading.Thread(target=cls.aio.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.aio.shutdown()
        cls.aio.server_close()

    def setUp(self):
        FakeAio.seen, FakeAio.login_status, FakeAio.feed_status, FakeAio.feed_body, FakeAio.expire_next = [], 200, 200, None, False
        lf.AIO_URL, lf.AIO_USER, lf.AIO_PASSWORD = f"http://127.0.0.1:{self.aio.server_address[1]}", "watcher", "pw"
        lf.DEMO, lf.HIDE, lf.PAGE_PASSWORD, lf.SOURCE_NAMES = False, False, "page-pw", {}
        # The fake AIOStreams speaks plain HTTP on this machine.
        lf.AIO_ALLOW_HTTP, lf.TORBOX_CONTROLS = True, False
        self.data = tempfile.TemporaryDirectory()
        self.addCleanup(self.data.cleanup)
        lf.DATA_FILE = os.path.join(self.data.name, "state.json")
        lf._save_failed["said"] = False
        lf._saved.update(unreadable=False, left=[])
        lf._reading.clear()
        for limit in (lf._wrong, lf._wrong_all, lf._spent, lf._failed_requests):
            limit.seen.clear()
        lf._known.clear()
        lf.TRUSTED_PROXIES = []
        lf.history.clear()
        lf.events.clear()
        lf.state.clear()
        lf.state["ready"] = False
        lf._cache.clear()
        lf._geo.clear()
        lf._seen.update(viewers={}, feed_ok=None)
        lf._aio.update(cookie=None, retry=0, error=None)
        lf.daily.clear()
        lf.split.clear()
        lf.HOSTS = set()
        lf._problems.clear()
        lf._beat["at"] = time.monotonic()


class Feed(Base):
    def test_only_login_is_a_post_and_reads_stay_on_the_list(self):
        lf.poll()
        lf.poll()
        posts = [s for s in FakeAio.seen if s[0] == "POST"]
        self.assertEqual(posts, [("POST", "/api/v1/auth/login", None)])
        allowed = {"/api/v1" + p for p in lf.READS} | {"/api/v1/status"}
        self.assertTrue({s[1] for s in FakeAio.seen if s[0] == "GET"} <= allowed)
        with self.assertRaises(ValueError):
            lf.aio_get("/dashboard/streams/stop")

    def test_urls_keys_and_other_fields_never_reach_the_page(self):
        lf.poll()
        text = json.dumps(lf.state)
        for secret in ("SECRET-TOKEN", "SECRET-KEY", "SECRET-PATH", "SECRET-SETTING", "displayUrl", "targetKey", "abc"):
            self.assertNotIn(secret, text)

    def test_sources_and_rates(self):
        lf.SOURCE_NAMES = lf.parse_names("debrid = TorBox, stream.example.net=My addon")
        lf.poll()
        self.assertEqual([s["source"] for s in lf.state["viewers"]["streams"]], ["My addon", "TorBox", "Usenet"])
        self.assertEqual(lf.state["to_viewers"], 8.0)
        self.assertEqual(lf.state["viewers"]["streams"][0]["pos"], 10)
        self.assertEqual(lf.state["stats"]["system"]["cpu_pct"], 12)
        self.assertEqual(lf.state["stats"]["system"]["mem_used"], 5)

    def test_request_count_is_all_that_is_taken_from_the_overview(self):
        lf.poll()
        self.assertEqual(lf.state["stats"]["requests_24h"], 4321)
        self.assertNotIn("7700", json.dumps(lf.state))

    def test_server_load_history_and_uptime(self):
        lf.poll()
        system = lf.state["stats"]["system"]
        # The fake answers without an uptime and with a history sample in another shape: the other figures stay.
        self.assertEqual((system["cpu_pct"], system["uptime_s"], system["recent"], system["app_mem"]), (12, None, [], 2))
        sample = {"ts": 5, "cpu": {"total": 7, "process": 1}, "memory": {"used": 9, "rss": 1}}
        self.assertEqual(lf.recent_load([sample, 1, {}, {"ts": 1, "cpu": None}]), [[5, 7, 9]])
        self.assertEqual(len(lf.recent_load([sample] * 500)), 60)
        self.assertEqual(lf.recent_load({"a": 1}), [])

    def test_made_up_figures_are_for_the_demo_only(self):
        lf.poll()
        self.assertNotIn("telemetry", lf.state)
        import demo
        with unittest.mock.patch.object(lf, "demo", demo, create=True):
            lf.DEMO = True
            lf.poll()
            self.assertEqual(set(lf.state["telemetry"]["series"]), {"1h", "6h", "24h"})
            self.assertTrue(lf.state["demo"])
            self.assertTrue(all(f["title"] for f in lf.state["telemetry"]["flows"]))
            lf.HIDE = True
            lf.poll()
            self.assertFalse(any(f["title"] for f in lf.state["telemetry"]["flows"]))

    def test_default_source_labels(self):
        self.assertEqual(lf.source_of("proxy", SECRET_URL), "stream.example.net")
        self.assertEqual(lf.source_of("proxy", "https://aio/debrid/playback/x"), "Debrid")
        self.assertEqual(lf.source_of("usenet", None), "Usenet")
        self.assertEqual(lf.source_of("proxy", None), "Other")

    def test_hide_viewers_is_done_on_the_server(self):
        lf.HIDE = True
        lf.poll()
        text = json.dumps(lf.state)
        for private in ("203.0.113.5", "198.51.100.9", "friend", "pal", "Film.One", "Old.Film"):
            self.assertNotIn(private, text)
        self.assertTrue(lf.state["hidden"])
        self.assertEqual(lf.state["events"][0]["text"], "Viewer started a stream")

    def test_viewer_events(self):
        lf.poll()
        self.assertTrue(any("203.0.113.5 started Film.One.mkv" == e["text"] for e in lf.events))
        lf._seen["viewers"]["gone"] = {"ip": "192.0.2.1", "file": "Gone.mkv"}
        lf.poll()
        self.assertEqual(lf.events[0]["text"], "192.0.2.1 finished Gone.mkv")


class Daily(Base):
    def test_days_are_kept_and_split_by_source(self):
        lf.SOURCE_NAMES = lf.parse_names("debrid=TorBox,stream.example.net=My addon")
        lf.poll()
        self.assertEqual(lf.daily, {})  # the fake's single bucket isn't a day start
        today = int(time.time() * 1000) // lf.DAY_MS * lf.DAY_MS
        by = {}
        for d in lf.split.values():
            for k, v in d.items():
                by[k] = by.get(k, 0) + v
        # Finished streams from the last 8 days, plus what the live streams have served; the old one is left out.
        self.assertEqual(by["My addon"], 3 * 2**30 + 10)
        self.assertEqual(by["TorBox"], 2**30 + 10)
        self.assertNotIn("Usenet", by)  # a live stream with no start time counts nowhere
        self.assertTrue(all(t % lf.DAY_MS == 0 and t <= today for t in lf.split))

    def test_merging_keeps_the_largest_and_ignores_junk(self):
        lf.merge_daily([[lf.DAY_MS, 5], [lf.DAY_MS, 3], [lf.DAY_MS + 1, 9], ["x", 1], [2 * lf.DAY_MS], None])
        self.assertEqual(lf.daily, {lf.DAY_MS: 5})
        lf.merge_split({str(lf.DAY_MS): {"Debrid": 4}, "bad": {"x": 1}, str(lf.DAY_MS + 5): {"x": 1}})
        lf.merge_split({str(lf.DAY_MS): {"Debrid": 2, "Usenet": True, "Other": "9"}})
        self.assertEqual(lf.split, {lf.DAY_MS: {"Debrid": 4}})

    def test_split_reads_stay_on_the_list(self):
        lf.poll()
        self.assertIn(("GET", "/api/v1/dashboard/streams/history?limit=500&offset=0", "aiostreams.session=abc"), FakeAio.seen)
        allowed = {"/api/v1" + p for p in lf.READS} | {"/api/v1/status"}
        self.assertTrue({s[1] for s in FakeAio.seen if s[0] == "GET"} <= allowed)

    def test_days_survive_a_restart_and_hold_no_urls(self):
        lf.merge_daily([[lf.DAY_MS, 7]])
        lf.poll()
        lf.save()
        with open(lf.DATA_FILE) as f:
            text = f.read()
        for secret in ("SECRET-TOKEN", "SECRET-KEY", "displayUrl", "stream.example.net/stream"):
            self.assertNotIn(secret, text)
        before = dict(lf.split)
        lf.daily.clear()
        lf.split.clear()
        lf.load()
        self.assertEqual(lf.daily, {lf.DAY_MS: 7})
        self.assertEqual(lf.split, before)

    def test_demo_has_days_to_page_through(self):
        import demo
        totals, by = demo.days()
        self.assertEqual(len(totals), 90)
        self.assertEqual(len(by), 40)


class Problems(Base):
    def error(self):
        lf.poll()
        return lf.state["viewers"]["error"]

    def test_wrong_password_tries_once_then_waits(self):
        lf.AIO_PASSWORD = "wrong"
        self.assertIn("refused the login", self.error())
        for _ in range(5):
            lf.poll()
        self.assertEqual(len([s for s in FakeAio.seen if s[0] == "POST"]), 1)
        self.assertNotIn("wrong", json.dumps(lf.state))

    def test_password_login_turned_off(self):
        FakeAio.login_status = 403
        self.assertIn("Password login is turned off", self.error())

    def test_not_an_admin_does_not_retry_every_poll(self):
        FakeAio.feed_status = 403
        self.assertIn("not an admin", self.error())
        logins = len([s for s in FakeAio.seen if s[0] == "POST"])
        lf.poll()
        self.assertEqual(len([s for s in FakeAio.seen if s[0] == "POST"]), logins)

    def test_missing_route_names_the_versions(self):
        FakeAio.feed_status = 404
        message = self.error()
        self.assertIn("9.9.9", message)
        self.assertIn(lf.TESTED_VERSION, message)

    def test_changed_format_names_the_versions(self):
        FakeAio.feed_body = {"data": {"somethingElse": []}}
        self.assertIn(lf.TESTED_VERSION, self.error())
        FakeAio.feed_body = b"<html>not json</html>"
        lf._cache.clear()
        self.assertIn(lf.TESTED_VERSION, self.error())

    def test_expired_session_logs_in_again(self):
        lf.poll()
        FakeAio.expire_next = True
        lf._aio["cookie"] = "aiostreams.session=abc"
        lf.poll()
        self.assertTrue(lf.state["viewers"]["ok"])
        self.assertEqual(len([s for s in FakeAio.seen if s[0] == "POST"]), 2)

    def test_unreachable(self):
        lf.AIO_URL = "http://127.0.0.1:9"
        self.assertIn("Can't reach AIOStreams", self.error())

    def test_unreachable_login_retries_soon(self):
        lf.AIO_URL = "http://127.0.0.1:9"
        self.error()
        self.assertLessEqual(lf._aio["retry"] - time.monotonic(), lf.LOGIN_RETRY_UNREACHABLE)

    def test_redirect_is_not_followed(self):
        class Redirect(FakeAio):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.reply(302, {}, location=f"http://127.0.0.1:{FakeAio.other}/stolen")
        got = []

        class Other(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(self.path)

            do_GET = do_POST

            def log_message(self, *args):
                pass
        other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Other)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        FakeAio.other = other.server_address[1]
        bad = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=bad.serve_forever, daemon=True).start()
        lf.AIO_URL = f"http://127.0.0.1:{bad.server_address[1]}"
        lf.poll()
        self.assertEqual(got, [])
        for s in (other, bad):
            s.shutdown()
            s.server_close()


class SavedData(Base):
    def restart(self):
        """What a new process has: everything in memory gone, the file still there."""
        lf.history.clear()
        lf.events.clear()
        lf._seen.update(viewers={}, feed_ok=None)
        lf.load()

    def fill(self):
        now = int(time.time() * 1000)
        lf.history.extend([[now - 2000000, 1], [now - 60000, 5], [now - 2000, 8]])
        lf.event("good", "203.0.113.5 started Film.One.mkv")
        lf._seen["viewers"] = {"k": {"key": "k", "ip": "203.0.113.5", "file": "Film.One.mkv", "requests": 1}}

    def test_chart_events_and_viewers_come_back_with_a_gap(self):
        self.fill()
        lf.save()
        self.assertFalse(os.path.exists(lf.DATA_FILE + ".tmp"))
        self.restart()
        points = list(lf.history)
        self.assertEqual([p[1] for p in points], [5, 8, None])
        self.assertEqual(lf.events[0]["text"], "203.0.113.5 started Film.One.mkv")
        self.assertEqual(lf._seen["viewers"]["k"]["ip"], "203.0.113.5")

    @unittest.skipIf(os.name == "nt", "Windows has no owner-only mode")
    def test_file_is_owner_only(self):
        lf.save()
        self.assertEqual(os.stat(lf.DATA_FILE).st_mode & 0o777, 0o600)

    def test_no_false_started_or_missing_finished_after_a_restart(self):
        lf.poll()
        lf.save()
        self.restart()
        lf._seen["viewers"]["gone"] = {"ip": "192.0.2.1", "file": "Gone.mkv"}
        before = len(lf.events)
        lf.poll()
        new = [e["text"] for e in list(lf.events)[:len(lf.events) - before]]
        self.assertEqual(new, ["192.0.2.1 finished Gone.mkv"])

    def test_turning_hide_on_drops_what_was_saved_before(self):
        self.fill()
        lf.save()
        lf.HIDE = True
        self.restart()
        lf.save()
        lf.poll()
        self.assertNotIn("203.0.113.5", json.dumps(list(lf.events)))
        self.assertEqual(len(lf.history) > 0, True)
        with open(lf.DATA_FILE) as f:
            self.assertNotIn("203.0.113.5", f.read())

    def test_hide_mode_never_writes_viewers_to_disk(self):
        lf.HIDE = True
        lf.poll()
        lf.save()
        with open(lf.DATA_FILE) as f:
            text = f.read()
        for private in ("203.0.113.5", "friend", "Film.One", "SECRET"):
            self.assertNotIn(private, text)

    def test_urls_never_reach_the_disk(self):
        lf.poll()
        lf.save()
        with open(lf.DATA_FILE) as f:
            text = f.read()
        for secret in ("SECRET-TOKEN", "SECRET-KEY", "displayUrl", "aiostreams.session"):
            self.assertNotIn(secret, text)

    def test_damaged_files_start_clean(self):
        for bad in ("{half a file", "[]", '{"history": 5, "events": [], "viewers": {}}', '{"history": [[1]], "events": 3, "viewers": 4}',
                    '{"history": [], "events": [1], "viewers": {}}', ""):
            with open(lf.DATA_FILE, "w") as f:
                f.write(bad)
            self.restart()
            self.assertEqual(list(lf.events), [], bad)
            self.assertEqual(lf._seen["viewers"], {}, bad)

    def test_no_writable_folder_keeps_running_in_memory(self):
        lf.DATA_FILE = os.path.join(self.data.name, "no-such-folder", "state.json")
        lf.load()
        lf.save()
        lf.save()
        lf.poll()
        self.assertTrue(lf.state["viewers"]["ok"])

    def test_demo_writes_nothing(self):
        lf.DEMO = True
        lf.save()
        self.assertFalse(os.path.exists(lf.DATA_FILE))


class Config(Base):
    def test_config_problem_names_what_is_missing(self):
        lf.AIO_PASSWORD = ""
        self.assertIn("AIOSTREAMS_PASSWORD", lf.config_problem())
        self.assertIn("FLOWS_DEMO", lf.config_problem())
        lf.PAGE_PASSWORD = ""
        lf.DEMO = True
        self.assertIsNone(lf.config_problem())

    def test_demo_runs_the_same_code_and_stays_off_the_network(self):
        lf.start_demo()
        lf.DEMO = True
        try:
            lf.poll()
        finally:
            lf.demo = None
        self.assertTrue(lf.state["demo"])
        self.assertTrue(lf.state["viewers"]["ok"])
        self.assertEqual(lf.state["stats"]["system"]["cores"], 4)
        self.assertGreater(len(lf.state["history"]), 400)
        self.assertEqual(FakeAio.seen, [])

    def test_country_lookup(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "geo"))
            with open(os.path.join(d, "geo", "v4.csv"), "w", newline="\n") as f:
                f.write("1.0.0.0,1.0.0.255,AU\n1.0.1.0,1.0.3.255,CN\n2.0.0.0,2.0.0.255,ZZ\n8.8.8.0,8.8.8.255,US\n")
            with open(os.path.join(d, "geo", "v6.csv"), "w", newline="\n") as f:
                f.write("2001:4860::,2001:4860:ffff:ffff:ffff:ffff:ffff:ffff,US\n")
            here, lf.HERE = lf.HERE, d
            try:
                self.assertEqual(lf.country("1.0.0.5"), "au")
                self.assertEqual(lf.country("1.0.2.5"), "cn")
                self.assertEqual(lf.country("8.8.8.8"), "us")
                self.assertIsNone(lf.country("2.0.0.1"))
                self.assertIsNone(lf.country("9.9.9.9"))
                self.assertEqual(lf.country("2001:4860::1"), "us")
                self.assertIsNone(lf.country(None))
                self.assertIsNone(lf.country("not an ip"))
            finally:
                lf.HERE = here


class PageBase(Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.page = lf.Server(("127.0.0.1", 0), lf.Handler)
        threading.Thread(target=cls.page.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.page.shutdown()
        cls.page.server_close()
        super().tearDownClass()

    def get(self, path, password="page-pw"):
        """password=None sends no login."""
        req = urllib.request.Request(f"http://127.0.0.1:{self.page.server_address[1]}{path}")
        if password is not None:
            req.add_header("Authorization", "Basic " + base64.b64encode(b"any:" + password.encode()).decode())
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers


class HideSaved(PageBase):
    """FLOWS_HIDE_VIEWERS turned on over a folder that was used without it."""
    PRIVATE = ("zzmark", "203.0.113.", "2001:db8", "nas.internal", "192.0.2.7")
    DAYS = [[lf.DAY_MS * 20000, 1000], [lf.DAY_MS * 20001, 500]]

    def setUp(self):
        super().setUp()
        lf.SOURCE_NAMES = {"debrid": "My debrid", "addon.nas.internal": "My addon"}
        self.said = []
        patch = unittest.mock.patch.object(lf, "log", self.said.append)
        patch.start()
        self.addCleanup(patch.stop)

    def old(self, **over):
        now = int(time.time() * 1000)
        viewer = {"key": "0123456789", "ip": "203.0.113.5", "user": "zzmark-user", "file": "zzmark.Film.mkv", "country": "no", "source": "nas.internal", "requests": 3}
        return {"hidden": False, "history": [[now - 60000, 5.5], [now - 2000, 8]], "daily": self.DAYS, "zzmark": "zzmark",
                "events": [{"t": now, "level": "good", "text": "203.0.113.5 started zzmark.Film.mkv"}, {"t": now, "level": "info", "text": "TorBox: zzmark deleted"},
                           {"t": now, "level": "zzmark", "text": "AIOStreams feed is back", "zzmark": "zzmark"}],
                "viewers": {"0123456789": viewer, "zzmark": viewer},
                "split": {str(self.DAYS[0][0]): {"Debrid": 100, "My debrid": 50, "nas.internal": 200, "192.0.2.7": 30, "zzmark old name": 20, "Other": 5, "Addon.NAS.internal": 70, "My addon": 60},
                          str(self.DAYS[1][0]): {"nas.internal": 400, "Other": 300, "Usenet": 50}}, **over}

    def write(self, data, name=""):
        with open(lf.DATA_FILE + name, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def start(self):
        """A new process with the setting on."""
        lf.HIDE = True
        for x in (lf.history, lf.events, lf.daily, lf.split, lf.state):
            x.clear()
        lf.state["ready"] = False
        lf._seen.update(viewers={}, feed_ok=None)
        lf.load()

    def files(self):
        out = {}
        for name in os.listdir(self.data.name):
            with open(os.path.join(self.data.name, name), encoding="utf-8") as f:
                out[name] = f.read()
        return out

    def clean(self, text):
        for p in self.PRIVATE:
            self.assertNotIn(p, text.lower())

    def api(self):
        """Every answer with data, before and after the first reading."""
        out = ""
        for _ in range(2):
            out += "".join(self.get(p)[1].decode() for p in ("/api/state", "/api/daily", "/api/torbox/state"))
            lf.poll()
        self.clean(out)
        self.clean("".join(self.said))
        return json.loads(self.get("/api/daily")[1])

    def test_an_upgrade_cleans_the_files_and_keeps_the_traffic(self):
        self.write(self.old())
        self.write(self.old(), ".tmp")
        self.write("{zzmark", ".bad")
        self.start()
        files = self.files()
        self.assertEqual(list(files), ["state.json"])
        self.clean(files["state.json"])
        saved = json.loads(files["state.json"])
        self.assertEqual((saved["hidden"], saved["daily"]), (True, self.DAYS))
        self.assertEqual([p[1] for p in saved["history"]], [5.5, 8, None])
        self.assertEqual([(e["level"], e["text"]) for e in saved["events"]], [("info", "AIOStreams feed is back")])
        self.assertEqual(saved["viewers"], {"0123456789": {"requests": 3}})
        self.assertEqual(saved["split"], {str(self.DAYS[0][0]): {"My debrid": 100, "Other": 230, "My addon": 70}, str(self.DAYS[1][0]): {"Other": 400, "Usenet": 50}})
        days = self.api()
        for d in self.DAYS:
            self.assertIn(d, days["days"])
        self.assertEqual(self.said[1:], [])

    def test_restarts_change_nothing_more(self):
        self.write(self.old())
        self.start()
        first = json.loads(self.files()["state.json"])
        for _ in range(3):
            self.start()
            again = json.loads(self.files()["state.json"])
            self.assertEqual({k: v for k, v in again.items() if k != "history"}, {k: v for k, v in first.items() if k != "history"})
            self.assertEqual([p for p in again["history"] if p[1] is not None], [p for p in first["history"] if p[1] is not None])
        self.api()

    def test_a_reading_after_the_cleanup_counts_nothing_twice(self):
        lf.SOURCE_NAMES = {}
        with unittest.mock.patch.object(lf, "SPLIT_DAYS", 40000):  # the fake's finished streams are from 1970
            lf.poll()
            before = {t: dict(by) for t, by in lf.split.items()}
            self.assertTrue([k for by in before.values() for k in by if "." in k], before)
            lf.save()
            self.start()
            cleaned = json.dumps(lf.split, sort_keys=True)
            lf._cache.clear()
            lf.poll()
        self.assertEqual(json.dumps(lf.split, sort_keys=True), cleaned)
        self.assertEqual({t: sum(by.values()) for t, by in lf.split.items()}, {t: sum(by.values()) for t, by in before.items()})

    def relabel(self, names, by, day=lf.DAY_MS * 20000):
        """The split after the cleanup, which must be the same for every order of the saved labels."""
        lf.SOURCE_NAMES = lf.parse_names(names)
        found = []
        labels = list(by)
        for order in [labels[i:] + labels[:i] for i in range(len(labels))] + [labels[::-1], sorted(labels), sorted(labels, reverse=True)]:
            self.write(self.old(split={str(day): {k: by[k] for k in order}}))
            self.start()
            found.append(json.dumps(lf.split[day]))  # with the order of the result
            self.start()
            self.assertEqual(json.dumps(lf.split[day]), found[0], "a second start changes it")
            self.assertEqual(sorted(lf.daily.items()), [tuple(d) for d in self.DAYS])
        self.assertEqual(len(set(found)), 1, found)
        self.clean(found[0])
        return json.loads(found[0])

    def test_renamed_builtin_sources_end_in_one_bucket(self):
        for key, label in lf.BUILTIN_SOURCES.items():
            names = key + "=My name"
            self.assertEqual(self.relabel(names, {label: 100, "My name": 60}), {"My name": 100}, key)
            self.assertEqual(self.relabel(names, {label: 60, "My name": 100}), {"My name": 100}, key)
            self.assertEqual(self.relabel(names, {label: 60}), {"My name": 60}, key)
        every = "debrid=D,usenet=U,other=O"
        self.assertEqual(self.relabel(every, {"Debrid": 1, "D": 2, "Usenet": 4, "U": 3, "Other": 5, "O": 6}), {"D": 2, "U": 4, "O": 6})
        # One source's name can be another's usual label.
        self.assertEqual(self.relabel("debrid=Usenet,usenet=Debrid", {"Debrid": 1, "Usenet": 2}), {"Debrid": 1, "Usenet": 2})

    def test_mixed_sources_in_any_order(self):
        names = "debrid=D,a.nas.internal=Mine,b.nas.internal=Mine,other=Rest"
        by = {"c.nas.internal": 200, "a.nas.internal": 40, "Debrid": 100, "192.0.2.7": 30, "b.nas.internal": 50, "Mine": 70, "2001:db8::7": 20, "Other": 90, "D": 80, "Rest": 10}
        # a and b are separate sources: 90, more than the 70 that may hold them already. The same for the three hosts without a name.
        self.assertEqual(self.relabel(names, by), {"D": 100, "Mine": 90, "Rest": 250})
        self.assertEqual(self.relabel("debrid=Shared,a.nas.internal=Shared", {"Debrid": 100, "a.nas.internal": 40, "Shared": 120}), {"Shared": 140})

    def test_labels_that_may_be_an_earlier_name_are_left_out(self):
        self.assertEqual(self.relabel("debrid=New", {"zzmark Old": 100, "New": 100}), {"New": 100})
        self.assertEqual(self.relabel("debrid=New", {"zzmark": 100, "nas.internal": 5}), {"Other": 5})
        self.assertEqual(self.relabel("", {"zzmark": 100}), {})

    def test_streams_by_start_day_may_exceed_what_was_served_that_day(self):
        # A long stream started on this day and was mostly served on the next: that isn't a mistake to cut off.
        day = self.DAYS[1][0]
        self.assertEqual(self.relabel("", {"nas.internal": 900, "Usenet": 300}, day), {"Other": 900, "Usenet": 300})

    def test_the_first_reading_after_a_renaming_counts_nothing_twice(self):
        path = "/api/v1/dashboard/streams/history?limit=500&offset=0"
        entry = {"id": "x", "bytesServed": 2**30, "startedAt": "NOW-1h", "endedAt": "NOW"}
        entries = ANSWERS[path]["entries"] + [{**entry, "transport": "usenet"}, {**entry, "transport": "proxy", "displayUrl": ""}, {**entry, "transport": "proxy", "displayUrl": "https://nas.internal/x"}]
        new = "debrid=New debrid,usenet=New usenet,other=New other"
        with unittest.mock.patch.dict(ANSWERS, {path: {"entries": entries}}):
            lf.HIDE, lf.SOURCE_NAMES = True, lf.parse_names(new)
            lf.poll()
            want = {t: dict(by) for t, by in lf.split.items()}
            self.assertEqual(sum(by.get("New other", 0) for by in want.values()), 5 * 2**30 + 10)
            # Without names, under other names, and under the new names before the setting was on.
            for hide in (False, True):
                for before in ("", "debrid=Old debrid,usenet=Old usenet,other=Old other,nas.internal=zzmark", new):
                    os.remove(lf.DATA_FILE) if os.path.exists(lf.DATA_FILE) else None
                    lf.split.clear()
                    lf.daily.clear()
                    lf._cache.clear()
                    lf.HIDE, lf.SOURCE_NAMES = hide, lf.parse_names(before)
                    lf.poll()
                    # What the day served is what its streams served here, so anything more in the split is a duplicate.
                    lf.merge_daily([[t, sum(by.values())] for t, by in want.items()])
                    totals = sorted(lf.daily.items())
                    lf.save()
                    lf.SOURCE_NAMES = lf.parse_names(new)
                    self.start()
                    for t, by in lf.split.items():
                        for name, b in by.items():
                            self.assertLessEqual(b, want[t].get(name, 0), (hide, before, name))
                    lf._cache.clear()
                    lf.poll()
                    shown = json.loads(self.get("/api/daily")[1])
                    self.assertEqual({int(t): by for t, by in shown["split"].items()}, want, (hide, before))
                    self.assertEqual([tuple(d) for d in shown["days"]], totals)
                    self.api()

    def test_hosts_without_a_name_are_other_while_hidden(self):
        url = "https://nas.internal/x"
        self.assertEqual(lf.source_of("proxy", url), "nas.internal")
        lf.HIDE = True
        self.assertEqual([lf.source_of("proxy", u) for u in (url, "https://addon.nas.internal/x", "https://x/debrid/playback/x", "")], ["Other", "My addon", "My debrid", "Other"])
        self.assertEqual(lf.source_of("usenet", url), "Usenet")

    def test_malformed_files(self):
        for bad in ("{zzmark half", "", '"zzmark"', '["zzmark"]', "[" * 200000):
            self.write(bad)
            self.start()
            self.assertEqual(list(self.files()), ["state.json"])
            self.clean(self.files()["state.json"])
            self.api()
        for over in ({"events": "zzmark"}, {"events": [{"t": "zzmark", "text": "AIOStreams feed is back"}]}, {"viewers": ["zzmark"]}, {"viewers": {"0123456789": "zzmark"}},
                     {"viewers": {"0123456789": {"requests": "zzmark"}}}, {"history": [["zzmark", "zzmark"]]}, {"daily": self.DAYS + [["zzmark", 5], "zzmark"]},
                     {"split": {"zzmark": {"zzmark": 5}, str(self.DAYS[0][0]): "zzmark"}}, {"hidden": True}, {"hidden": "zzmark"}):
            self.write(self.old(**over))
            self.start()
            self.assertEqual(list(self.files()), ["state.json"], over)
            self.clean(self.files()["state.json"])
            self.assertEqual(json.loads(self.files()["state.json"])["daily"], self.DAYS, over)
            self.api()

    def test_a_failed_write_keeps_the_file_and_shows_nothing(self):
        for target in ("replace", "fsync"):
            self.said.clear()
            self.write(self.old())
            before = self.files()
            with unittest.mock.patch.object(lf.os, target, side_effect=OSError(28, "zzmark", "zzmark")):
                self.start()
                self.api()
                # Nothing half done: the old file is whole, and no copy is left beside it.
                self.assertEqual(self.files(), before)
                self.assertEqual(len([s for s in self.said if "couldn't be cleaned" in s and "state.json" in s]), 1, self.said)
                lf.clean_saved()
                self.assertEqual(len([s for s in self.said if "couldn't be cleaned" in s]), 1)
            # The next save, without a restart.
            lf.clean_saved()
            self.clean(self.files()["state.json"])
            self.assertIn("cleaned of viewer data now", self.said[-1])
            saved = json.loads(self.files()["state.json"])["daily"]
            for d in self.DAYS:
                self.assertIn(d, saved)

    def test_side_files_that_cannot_be_removed_are_reported(self):
        self.write(self.old())
        self.write("zzmark", ".bad")
        real = os.remove

        def refuse(path):
            if path.endswith(".bad"):
                raise PermissionError(13, "zzmark", path)
            real(path)
        with unittest.mock.patch.object(lf.os, "remove", refuse):
            self.start()
            self.api()
        self.clean(self.files()["state.json"])
        self.assertEqual(len([x for x in self.said if "state.json.bad (PermissionError)" in x]), 1, self.said)
        self.start()
        self.assertEqual(list(self.files()), ["state.json"])

    def test_a_file_that_cannot_be_read_is_not_replaced(self):
        self.write(self.old())
        before = self.files()
        with unittest.mock.patch("builtins.open", side_effect=PermissionError(13, "zzmark")):
            self.start()
        self.assertFalse(lf.save())
        self.assertEqual(self.files(), before)
        self.assertIn("couldn't be cleaned", self.said[-1])
        self.api()
        self.start()
        self.assertEqual(json.loads(self.files()["state.json"])["daily"], self.DAYS)
        self.clean(self.files()["state.json"])

    def test_a_stale_tmp_that_is_a_link_leaves_its_target_alone(self):
        other = os.path.join(self.data.name, "other.txt")
        for action in (self.start, lf.save):
            self.write(self.old())
            with open(other, "w") as f:
                f.write("keep me")
            os.link(other, lf.DATA_FILE + ".tmp")
            action()
            self.assertEqual(self.files()["other.txt"], "keep me")
            self.assertFalse(os.path.samefile(other, lf.DATA_FILE))
            os.remove(other)

    def test_without_the_setting_everything_stays(self):
        old = self.old()
        self.write(old)
        lf.load()
        lf.save()
        saved = json.loads(self.files()["state.json"])
        self.assertEqual([saved[k] for k in ("events", "viewers", "split", "daily")], [old[k] for k in ("events", "viewers", "split", "daily")])


class Page(PageBase):
    def test_routes(self):
        self.assertEqual(self.get("/")[0], 200)
        self.assertEqual(self.get("/api/state")[0], 200)
        self.assertEqual(self.get("/api/daily")[0], 200)
        self.assertEqual(set(json.loads(self.get("/api/daily")[1])), {"days", "split"})
        self.assertEqual(self.get("/flags/no.svg")[0], 200)
        self.assertEqual(self.get("/flags/zz.svg")[0], 404)
        self.assertEqual(self.get("/flags/../live_flows.py")[0], 404)
        self.assertEqual(self.get("/live_flows.py")[0], 404)
        self.assertEqual(self.get("/manifest.webmanifest")[0], 200)
        self.assertEqual(json.loads(self.get("/manifest.webmanifest")[1])["short_name"], "Live Flows")
        for icon in lf.ICONS:
            self.assertEqual(self.get(icon)[0], 200, icon)
        self.assertEqual(self.get("/icons/../live_flows.py")[0], 404)

    def test_password_covers_everything_except_health(self):
        lf.PAGE_PASSWORD = "open sesame"
        for path in ("/", "/api/state", "/api/daily", "/flags/no.svg"):
            self.assertEqual(self.get(path, None)[0], 401, path)
            self.assertEqual(self.get(path, "wrong")[0], 401, path)
            self.assertEqual(self.get(path, "open sesame")[0], 200, path)
        self.assertEqual(self.get("/health", None)[0], 200)
        self.assertEqual(self.get("/manifest.webmanifest", None)[0], 200)
        self.assertEqual(self.get(lf.ICONS[0], None)[0], 200)
        self.assertIn("Basic", self.get("/", None)[2]["WWW-Authenticate"])

    def test_nothing_private_opens_without_a_login(self):
        lf.poll()
        sensitive = ("/", "/api/state", "/api/daily", "/api/torbox/state", "/api/torbox/link", "/flags/no.svg", "/nothing-here")
        # An empty password can't get past startup. Should it ever, the page stays shut instead of opening up.
        for configured in ("page-pw", ""):
            lf.PAGE_PASSWORD = configured
            for path in sensitive:
                for sent in (None, "", "wrong"):
                    code, body, _h = self.get(path, sent)
                    self.assertEqual((code, body), (401, b"password required"), (configured, path, sent))
            self.assertEqual(self.get("/health", None)[:2], (200, b"ok"))
        lf.PAGE_PASSWORD = "page-pw"
        self.assertIn(b"203.0.113.5", self.get("/api/state")[1])

    def test_demo_opens_without_a_password(self):
        lf.DEMO, lf.PAGE_PASSWORD = True, ""
        for path in ("/", "/api/state", "/api/daily", "/health"):
            self.assertEqual(self.get(path, None)[0], 200, path)
        lf.PAGE_PASSWORD = "page-pw"
        self.assertEqual(self.get("/api/state", None)[0], 401)

    def test_page_loads_nothing_from_outside(self):
        body = self.get("/")[1].decode()
        self.assertNotIn("googleapis", body)
        self.assertNotRegex(body, r"""<(link|script|img)[^>]+(href|src)=["'](https?:)?//""")
        self.assertIn("default-src 'self'", self.get("/")[2]["Content-Security-Policy"])


STATUS_PAGE = {"data": {}, "included": [
    {"id": "1", "type": "status_page_resource", "attributes": {"public_name": "API", "status": "operational"}},
    {"id": "2", "type": "status_page_resource", "attributes": {"public_name": "Private torrents", "status": "maintenance"}},
    {"id": "3", "type": "status_page_resource", "attributes": {"public_name": "Usenet Service", "status": "downtime"}},
    {"id": "9", "type": "status_report", "attributes": {"title": "Private torrent maintenance.", "aggregate_state": "maintenance",
                                                       "ends_at": "2026-11-16T12:15:00.000Z", "affected_resources": [{"status_page_resource_id": "2"}]}},
    {"id": "8", "type": "status_report", "attributes": {"title": "Old", "aggregate_state": "resolved", "affected_resources": [{"status_page_resource_id": "1"}]}},
]}
TORRENTS = [{"name": "SECRET-NAME", "hash": "SECRET-HASH", "download_state": s, "download_finished": f}
            for s, f in [("cached", True), ("uploading", True), ("downloading", False), ("expired", True), ("stalled (no seeds)", False), ("error", False), ("reported missing", True)]]


TAB_TORRENT = {"id": 7, "name": "Shown.Film.2020.1080p", "hash": "ab" * 20, "download_state": "cached", "download_finished": True, "size": 2**30,
               "created_at": "2026-11-01T00:00:00Z", "tags": ["keep"], "files": [{"id": 0, "name": "Shown.Film.2020.1080p.mkv", "size": 2**30}]}


class FakeTorBox(http.server.BaseHTTPRequestHandler):
    seen = []
    bodies = []
    status = 200
    refuse_action = None
    answer = None
    torrent = TAB_TORRENT

    def reply(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        cls = type(self)
        cls.seen.append(("GET", self.path, self.headers.get("Authorization")))
        path = self.path.split("?", 1)[0]
        if path == "/status/index.json":
            return self.reply(200, STATUS_PAGE)
        if self.headers.get("Authorization") != "Bearer TB-SECRET-KEY" or cls.status != 200:
            return self.reply(cls.status if cls.status != 200 else 403, {"success": False, "detail": "bad token"})
        data = {"/api/user/me": {"plan": 2, "email": "SECRET-EMAIL", "is_subscribed": False, "premium_expires_at": "2027-01-01T00:00:00Z"},
                "/api/torrents/mylist": TORRENTS + [type(self).torrent] if "bypass_cache" in self.path else TORRENTS,
                "/api/queued/getqueued": [{"id": 3, "name": "Waiting.Film", "created_at": "2026-11-02T00:00:00Z"}],
                "/api/torrents/requestdl": "https://dl.example.org/file"}[path]
        self.reply(200, {"success": True, "data": data})

    def do_POST(self):
        self.change()

    def do_PUT(self):
        self.change()

    def change(self):
        cls = type(self)
        n = int(self.headers.get("Content-Length") or 0)
        cls.seen.append((self.command, self.path, self.headers.get("Authorization")))
        cls.bodies.append(self.rfile.read(n))
        if cls.refuse_action:
            return self.reply(400, {"success": False, "detail": cls.refuse_action})
        if cls.answer:
            return self.reply(*cls.answer)
        if self.path.endswith("/edittorrent") and cls.torrent is not TAB_TORRENT:
            # As TorBox documents it: what is sent replaces the old value, what is left out stays.
            cls.torrent.update({k: v for k, v in json.loads(cls.bodies[-1]).items() if k != "torrent_id"})
        self.reply(200, {"success": True, "detail": "Done by TorBox", "data": {"torrent_id": 8}})

    def log_message(self, *args):
        pass


class TorBoxBase(Base):
    """A fake TorBox beside the fake AIOStreams. Holds no tests, so the classes below don't run each other's."""

    def setUp(self):
        super().setUp()
        self.tb = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeTorBox)
        threading.Thread(target=self.tb.serve_forever, daemon=True).start()
        self.addCleanup(self.tb.server_close)
        self.addCleanup(self.tb.shutdown)
        base = f"http://127.0.0.1:{self.tb.server_address[1]}"
        FakeTorBox.seen, FakeTorBox.bodies, FakeTorBox.status, FakeTorBox.refuse_action = [], [], 200, None
        self.old = lf.TORBOX_API, lf.TORBOX_STATUS, lf.TORBOX_KEY
        lf.TORBOX_API, lf.TORBOX_STATUS, lf.TORBOX_KEY = base + "/api", base + "/status/index.json", "TB-SECRET-KEY"
        self.addCleanup(self.restore)

    def restore(self):
        lf.TORBOX_API, lf.TORBOX_STATUS, lf.TORBOX_KEY = self.old


class TorBox(TorBoxBase):
    def test_account_counts_and_status_page(self):
        t = lf.torbox_read()
        self.assertIsNone(t["error"])
        self.assertEqual(t["account"], {"plan": "Pro", "expires": "2027-01-01T00:00:00Z", "renews": False})
        self.assertEqual(t["torrents"], {"total": 7, "downloading": 1, "ready": 2, "inactive": 3, "failed": 1})
        # Usenet isn't watched by default; the resolved report is left out.
        self.assertEqual(t["status"]["issues"], [{"name": "Private torrents", "status": "maintenance"}])
        self.assertEqual([r["title"] for r in t["status"]["reports"]], ["Private torrent maintenance."])

    def test_key_names_and_email_never_reach_the_page(self):
        lf.state["torbox"] = lf.torbox_read()
        lf.poll()
        page = json.dumps(lf.state)
        for secret in ("TB-SECRET-KEY", "SECRET-NAME", "SECRET-HASH", "SECRET-EMAIL"):
            self.assertNotIn(secret, page)

    def test_only_gets_on_the_allowed_list(self):
        lf.torbox_read()
        self.assertTrue(all(m == "GET" for m, _p, _a in FakeTorBox.seen))
        self.assertEqual(sorted(p for _m, p, _a in FakeTorBox.seen), ["/api/torrents/mylist", "/api/user/me", "/status/index.json"])
        # The status page never gets the key.
        self.assertEqual([a for _m, p, a in FakeTorBox.seen if p.startswith("/status")], [None])
        with self.assertRaises(ValueError):
            lf.torbox_get("/torrents/controltorrent")

    def test_refused_key(self):
        FakeTorBox.status = 401
        t = lf.torbox_read()
        self.assertIn("refused the API key", t["error"])
        self.assertIsNotNone(t["status"])

    def test_unreachable(self):
        lf.TORBOX_API = lf.TORBOX_STATUS = "http://127.0.0.1:9"
        t = lf.torbox_read()
        self.assertIn("Can't reach TorBox", t["error"])
        self.assertIsNone(t["status"])

    def test_answer_cut_off_halfway_is_a_connection_problem(self):
        with unittest.mock.patch.object(lf._opener, "open", cut_off):
            t = lf.torbox_read()
            tab = lf.tab_state()
        self.assertIn("Can't reach TorBox", t["error"])
        self.assertIn("Can't reach TorBox", tab["error"])

    def test_panel_keeps_going_after_an_error(self):
        naps = []

        def nap(_s):
            naps.append(1)
            if len(naps) == 3:
                raise SystemExit
        with unittest.mock.patch.object(lf, "torbox_read", side_effect=[RuntimeError, RuntimeError, lf.torbox_read()]), unittest.mock.patch.object(lf.time, "sleep", nap):
            with self.assertRaises(SystemExit):
                lf.torbox_loop()
        self.assertEqual(lf.state["torbox"]["account"]["plan"], "Pro")
        self.assertEqual([e["text"] for e in lf.events], ["TorBox error: RuntimeError"])

    def test_without_a_key_the_page_gets_nothing(self):
        lf.poll()
        self.assertNotIn("torbox", lf.state)

    def test_demo_stays_off_the_network(self):
        lf.start_demo()
        try:
            t = lf.torbox_read()
        finally:
            lf.demo = None
        self.assertEqual(t["account"]["plan"], "Pro")
        self.assertEqual(FakeTorBox.seen, [])


def bencode(x):
    if isinstance(x, dict):
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in x.items()) + b"e"
    if isinstance(x, list):
        return b"l" + b"".join(map(bencode, x)) + b"e"
    return b"i%de" % x if isinstance(x, int) else b"%d:%s" % (len(x), x)


def torrent_bytes(**info):
    """A small synthetic .torrent. A field given as None is left out."""
    fields = {b"length": 5, b"name": b"zzmark.mkv", b"piece length": 16384, b"pieces": b"h" * 20, **{k.replace("_", " ").encode(): v for k, v in info.items()}}
    return bencode({b"announce": b"http://tracker.example.org/announce", b"info": {k: v for k, v in fields.items() if v is not None}})


class TorBoxTab(TorBoxBase):
    """The tab: names, plan and queue to read; TorBox's controls only with TORBOX_CONTROLS, the page password and a custom header."""

    def setUp(self):
        super().setUp()
        lf.PAGE_PASSWORD, lf.TORBOX_CONTROLS = "pw2", True
        self.page = lf.Server(("127.0.0.1", 0), lf.Handler)
        threading.Thread(target=self.page.serve_forever, daemon=True).start()
        self.addCleanup(self.page.server_close)
        self.addCleanup(self.page.shutdown)

    def call(self, path, body=None, password="pw2", header=True):
        req = urllib.request.Request(f"http://127.0.0.1:{self.page.server_address[1]}{path}", data=json.dumps(body).encode() if body is not None else None,
                                     method="POST" if body is not None else "GET", headers={"Content-Type": "application/json"})
        if header:
            req.add_header("X-Live-Flows", "1")
        if password is not None:
            req.add_header("Authorization", "Basic " + base64.b64encode(b"any:" + password.encode()).decode())
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw

    def test_reads_names_plan_and_queue_but_not_the_key_or_email(self):
        code, s = self.call("/api/torbox/state")
        self.assertEqual(code, 200)
        self.assertTrue(s["enabled"] and s["controls"])
        self.assertIn("Shown.Film.2020.1080p", [t["name"] for t in s["torrents"]])
        self.assertEqual(s["account"]["plan"], "Pro")
        self.assertEqual(s["queued"][0]["name"], "Waiting.Film")
        text = json.dumps(s)
        for secret in ("TB-SECRET-KEY", "SECRET-EMAIL"):
            self.assertNotIn(secret, text)
        self.assertTrue(all(m == "GET" for m, _p, _a in FakeTorBox.seen))

    def test_a_page_password_alone_does_not_turn_on_the_controls(self):
        lf.TORBOX_CONTROLS = False
        with unittest.mock.patch.object(lf, "torbox_get") as read, unittest.mock.patch.object(lf, "torbox_send") as send:
            for path, body in [("/api/torbox/link", {"torrent": 7, "file": 0})] + [("/api/torbox/action", b) for b in (
                    {"op": "delete", "id": 7}, {"op": "reannounce", "id": 7}, {"op": "resume", "id": 7}, {"op": "queue_start", "id": 3}, {"op": "queue_delete", "id": 3},
                    {"op": "rename", "id": 7, "new_name": "x"}, {"op": "add", "magnet": "magnet:?xt=urn:btih:" + "c" * 40})]:
                code, answer = self.call(path, body)
                self.assertEqual(code, 403, body)
                self.assertIn("TORBOX_CONTROLS", answer["error"])
            read.assert_not_called()
            send.assert_not_called()
        self.assertEqual(FakeTorBox.seen, [])
        # The page learns it from the server, and can still read.
        code, s = self.call("/api/torbox/state")
        self.assertEqual((code, s["enabled"], s["controls"]), (200, True, False))

    def test_controls_are_off_by_default(self):
        code = "import live_flows as lf; lf.TORBOX_KEY = 'x'; lf.PAGE_PASSWORD = 'x'; print(lf.tab_enabled(), lf.tab_controls())"
        for value, want in ((None, "True False"), ("", "True False"), ("0", "True False"), ("1", "True True")):
            env = {k: v for k, v in os.environ.items() if k not in ("TORBOX_CONTROLS", "FLOWS_DEMO", "FLOWS_HIDE_VIEWERS")} | ({} if value is None else {"TORBOX_CONTROLS": value})
            out = subprocess.run([sys.executable, "-B", "-c", code], cwd=APP, env=env, capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout.strip(), want, value)

    def test_buttons_need_the_password_and_the_header(self):
        lf.PAGE_PASSWORD = "pw2"
        self.addCleanup(setattr, lf, "PAGE_PASSWORD", "")
        self.assertEqual(self.call("/api/torbox/action", {"op": "delete", "id": 7}, None)[0], 401)
        self.assertEqual(self.call("/api/torbox/action", {"op": "delete", "id": 7}, "wrong")[0], 401)
        self.assertEqual(self.call("/api/torbox/action", {"op": "delete", "id": 7}, "pw2", header=False)[0], 403)
        self.assertFalse([s for s in FakeTorBox.seen if s[0] != "GET"])
        code, body = self.call("/api/torbox/action", {"op": "delete", "id": 7, "name": "Shown.Film"}, "pw2")
        self.assertEqual((code, body["detail"]), (200, "Shown.Film deleted"))
        self.assertEqual(FakeTorBox.seen[-1][:2], ("POST", "/api/torrents/controltorrent"))
        self.assertEqual(json.loads(FakeTorBox.bodies[-1]), {"torrent_id": 7, "operation": "delete"})
        self.assertEqual(lf.events[0]["text"], "TorBox: Shown.Film deleted")

    def test_each_button_sends_one_item_and_never_the_all_flag(self):
        lf.PAGE_PASSWORD = "pw2"
        self.addCleanup(setattr, lf, "PAGE_PASSWORD", "")
        for body in ({"op": "reannounce", "id": 7}, {"op": "resume", "id": 7}, {"op": "queue_start", "id": 3}, {"op": "queue_delete", "id": 3},
                     {"op": "rename", "id": 7, "new_name": "New.Name"}, {"op": "add", "magnet": "magnet:?xt=urn:btih:" + "c" * 40}):
            self.assertEqual(self.call("/api/torbox/action", body, "pw2")[0], 200, body)
        sent = b"".join(FakeTorBox.bodies)
        self.assertNotIn(b'"all"', sent)
        self.assertNotIn(b'tags', sent)
        writes = {p for m, p, _a in FakeTorBox.seen if m != "GET"}
        self.assertTrue(writes <= {"/api" + w for w in lf.TORBOX_WRITES}, writes)
        for bad in ({"op": "stop_everything", "id": 7}, {"op": "rename", "id": 7, "new_name": ""}, {"op": "add", "magnet": "http://x"}, {"op": "delete", "id": "x"}):
            self.assertEqual(self.call("/api/torbox/action", bad, "pw2")[0], 400, bad)
        with self.assertRaises(ValueError):
            lf.torbox_send("POST", "/torrents/controltorrent?all=true", b"{}", "application/json")
        with self.assertRaises(ValueError):
            lf.torbox_get("/user/settings")

    def test_torbox_says_why_it_refused(self):
        lf.PAGE_PASSWORD = "pw2"
        self.addCleanup(setattr, lf, "PAGE_PASSWORD", "")
        FakeTorBox.refuse_action = "Torrent is still being processed"
        code, body = self.call("/api/torbox/action", {"op": "delete", "id": 7}, "pw2")
        self.assertEqual((code, body["error"]), (502, "Torrent is still being processed"))

    def test_cut_off_answers_reach_the_buttons_as_an_error(self):
        lf.PAGE_PASSWORD = "pw2"
        with unittest.mock.patch.object(lf._opener, "open", cut_off):
            self.assertEqual(self.call("/api/torbox/action", {"op": "delete", "id": 7}, "pw2")[0], 502)
            self.assertEqual(self.call("/api/torbox/link", {"torrent": 7, "file": 0})[0], 502)

    def test_add_a_torrent_file(self):
        lf.PAGE_PASSWORD = "pw2"
        torrent = torrent_bytes()
        body = {"op": "add", "magnet": None, "new_name": None, "file": {"name": 'a"[b] é.torrent', "data": base64.b64encode(torrent).decode()}, "only_cached": True, "as_queued": False, "seed": 3}
        self.assertEqual(self.call("/api/torbox/action", body, "pw2")[0], 200)
        sent = FakeTorBox.bodies[-1]
        self.assertIn('filename="ab é.torrent"'.encode(), sent)
        self.assertIn(b"\r\n\r\n" + torrent + b"\r\n", sent)
        self.assertIn(b'name="add_only_if_cached"\r\n\r\ntrue', sent)
        self.assertIn(b'name="seed"\r\n\r\n3\r\n', sent)
        for left_out in (b'name="magnet"', b'name="name"', b'name="as_queued"'):
            self.assertNotIn(left_out, sent)

    def test_download_link(self):
        lf.PAGE_PASSWORD = "pw2"
        self.addCleanup(setattr, lf, "PAGE_PASSWORD", "")
        ask = {"torrent": "7", "file": "zip"}
        # No login, a wrong one, no custom header, and the old GET: none of them reach TorBox.
        self.assertEqual(self.call("/api/torbox/link", ask, None)[0], 401)
        self.assertEqual(self.call("/api/torbox/link", ask, "wrong")[0], 401)
        self.assertEqual(self.call("/api/torbox/link", ask, header=False)[0], 403)
        self.assertEqual(self.call("/api/torbox/link?t=7&f=zip")[0], 404)
        self.assertEqual(FakeTorBox.seen, [])
        code, body = self.call("/api/torbox/link", ask)
        self.assertEqual((code, body["url"]), (200, "https://dl.example.org/file"))
        self.assertIn("zip_link=true", FakeTorBox.seen[-1][1])
        self.assertNotIn("TB-SECRET-KEY", json.dumps(body))
        self.assertEqual(self.call("/api/torbox/link", {"torrent": "7", "file": "0"})[0], 200)
        self.assertIn("file_id=0", FakeTorBox.seen[-1][1])

    def test_hide_viewers_means_no_tab(self):
        lf.HIDE = True
        code, s = self.call("/api/torbox/state")
        self.assertFalse(s["enabled"])
        self.assertEqual(s["torrents"], [])
        lf.poll()
        self.assertFalse(lf.state["torbox_tab"])
        self.assertEqual([s for s in FakeTorBox.seen if "mylist" in s[1] and "bypass" in s[1]], [])

    def test_demo_tab_has_torrents_and_no_buttons(self):
        lf.start_demo()
        self.addCleanup(setattr, lf, "demo", None)
        lf.DEMO = True
        lf.PAGE_PASSWORD = "pw2"
        self.addCleanup(setattr, lf, "PAGE_PASSWORD", "")
        s = lf.tab_state()
        self.assertTrue(s["enabled"] and s["demo"])
        self.assertFalse(s["controls"])
        self.assertEqual(len(s["torrents"]), 6)
        self.assertEqual(self.call("/api/torbox/action", {"op": "delete", "id": 1000}, "pw2")[0], 403)
        self.assertEqual(FakeTorBox.seen, [])


def cut_off(*_args, **_kwargs):
    raise http.client.IncompleteRead(b"")


class Broken(Base):
    """Answers that are half right, cut off or refused."""

    def answers(self, **changed):
        """AIOStreams' answers with one path's data replaced."""
        real = dict(ANSWERS)
        self.addCleanup(ANSWERS.update, real)
        ANSWERS.update({"/api/v1" + k: v for k, v in changed.items()})

    def test_one_odd_part_does_not_freeze_the_rest(self):
        self.answers(**{"/dashboard/analytics/addons?range=24h": {"addons": None}, "/dashboard/system": {"cpu": 5},
                        "/dashboard/streams/history?limit=500&offset=0": {"entries": [{"startedAt": int(time.time() * 1000), "bytesServed": "x"}]}})
        for _ in range(3):
            lf.poll()
        self.assertTrue(lf.state["viewers"]["ok"])
        self.assertIsNone(lf.state["stats"]["addons"])
        self.assertIsNone(lf.state["stats"]["system"])
        self.assertEqual(lf.state["stats"]["bandwidth"]["total"], 2**30)
        said = [e["text"] for e in lf.events if "addon figures" in e["text"]]
        self.assertEqual(said, ["Couldn't read AIOStreams' addon figures: TypeError"])

    def test_odd_streams_are_a_feed_problem_not_a_crash(self):
        for bad in ({"streams": [None]}, {"streams": None}, {"streams": [], "summary": 3}, {"streams": [{"start": "x", "currentBytes": 1}]}):
            FakeAio.feed_body = {"data": bad}
            lf.poll()
            self.assertFalse(lf.state["viewers"]["ok"], bad)
            self.assertIn(lf.TESTED_VERSION, lf.state["viewers"]["error"])

    def test_no_total_speed_counts_as_zero(self):
        FakeAio.feed_body = {"data": {"streams": [], "summary": {"totalBytesPerSec": None}}}
        lf.poll()
        self.assertEqual(lf.state["to_viewers"], 0)

    def test_a_collector_error_is_said_once(self):
        naps = []

        def nap(_s):
            naps.append(1)
            if len(naps) == 5:
                raise SystemExit
        with unittest.mock.patch.object(lf, "poll", side_effect=RuntimeError), unittest.mock.patch.object(lf.time, "sleep", nap):
            with self.assertRaises(SystemExit):
                lf.poller()
        self.assertEqual([e["text"] for e in lf.events], ["Collector error: RuntimeError"])

    def test_answer_cut_off_halfway_is_a_connection_problem(self):
        with unittest.mock.patch.object(lf._opener, "open", cut_off):
            lf.poll()
        self.assertEqual(lf.state["viewers"]["error"], lf.UNREACHABLE)

    def test_refused_session_does_not_log_in_again_and_again(self):
        FakeAio.feed_status = 401
        for _ in range(5):
            lf.poll()
        self.assertEqual(len([s for s in FakeAio.seen if s[0] == "POST"]), 1)
        self.assertIn("refuses the session", lf.state["viewers"]["error"])
        self.assertGreater(lf._aio["retry"], time.monotonic() + lf.LOGIN_RETRY - 60)

    def test_failed_reads_are_tried_again_soon(self):
        reads = iter([None, 5, 6])
        clock = unittest.mock.patch.object(lf.time, "monotonic", side_effect=[0, 14, 16, 300, 317])
        with clock:
            self.assertEqual([lf.cached("k", 300, lambda: next(reads)) for _ in range(5)], [None, None, 5, 5, 6])

    def test_unreachable_skips_the_other_reads(self):
        lf.poll()
        lf._cache.clear()
        asked = []
        with unittest.mock.patch.object(lf, "aio_call", side_effect=lambda path, *a, **k: asked.append(path) or cut()):
            lf.poll()
        self.assertEqual(asked, ["/dashboard/streams/live"])


def cut():
    raise ConnectionError


class SavedParts(Base):
    def write(self, data):
        with open(lf.DATA_FILE, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def test_one_damaged_part_keeps_the_others(self):
        day = {"daily": [[lf.DAY_MS, 7]], "split": {str(lf.DAY_MS): {"Debrid": 4}}}
        for bad in ({"history": 5}, {"history": [[9e15]]}, {"events": 3}, {"events": [{"t": 1}]}, {"viewers": {"k": 1}}):
            lf.daily.clear()
            lf.split.clear()
            self.write({"hidden": False, "history": [], "events": [], "viewers": {}, **day, **bad})
            lf.load()
            self.assertEqual((lf.daily, lf.split), ({lf.DAY_MS: 7}, {lf.DAY_MS: {"Debrid": 4}}), bad)
            self.assertTrue(os.path.exists(lf.DATA_FILE + ".bad"), bad)
            os.remove(lf.DATA_FILE + ".bad")

    def test_good_and_older_files_leave_no_copy(self):
        self.write({"history": [], "events": [], "viewers": {}})
        lf.load()
        self.assertEqual(os.listdir(self.data.name), ["state.json"])

    def test_unreadable_file_is_kept_unless_viewers_are_hidden(self):
        self.write("{half")
        lf.load()
        lf.save()
        with open(lf.DATA_FILE + ".bad") as f:
            self.assertEqual(f.read(), "{half")
        lf.HIDE = True
        self.write("{half")
        lf.load()
        self.assertFalse(os.path.exists(lf.DATA_FILE + ".bad"))

    def test_a_file_nested_too_deep_is_damaged_and_kept(self):
        for bad in ("[" * 200000, '{"daily": [[%d, 7]], "events": %s%s}' % (lf.DAY_MS, "[" * 200, "]" * 200)):
            self.write(bad)
            with unittest.mock.patch.object(lf.json, "loads", side_effect=AssertionError("parsed")):
                lf.load()
            self.assertEqual(lf.daily, {})
            with open(lf.DATA_FILE + ".bad") as f:
                self.assertEqual(f.read(), bad)
            os.remove(lf.DATA_FILE + ".bad")

    def test_a_full_file_of_0_5_0_loads_whole(self):
        now, first = int(time.time() * 1000), 20000 * lf.DAY_MS
        brackets = '[[[[{{{{ "ü" \\' * 20  # file names can have any number of these
        saved = {"hidden": False, "history": [[now - 5000 * i, 1.5] for i in range(100, 0, -1)], "events": [{"t": now, "level": "info", "text": brackets}] * 40,
                 "viewers": {f"{i:010x}": {"ip": "203.0.113.5", "user": brackets, "file": brackets, "requests": 3, "started": now} for i in range(200)},
                 "daily": [[first + i * lf.DAY_MS, 7 + i] for i in range(400)], "split": {str(first + i * lf.DAY_MS): {"Debrid": 4, brackets: 3} for i in range(400)}}
        self.write(saved)
        lf.load()
        self.assertEqual(os.listdir(self.data.name), ["state.json"])
        self.assertEqual((sorted(map(list, lf.daily.items())), {str(d): by for d, by in lf.split.items()}), (saved["daily"], saved["split"]))
        self.assertEqual((list(lf.events), lf._seen["viewers"], len(lf.history)), (saved["events"], saved["viewers"], 101))

    def test_endless_numbers_are_ignored(self):
        self.write('{"daily": [[%d, Infinity]], "split": {"%d": {"Debrid": Infinity}}}' % (lf.DAY_MS, lf.DAY_MS))
        lf.load()
        self.assertEqual(lf.daily, {})
        self.assertEqual(lf.split, {lf.DAY_MS: {}})

    def test_saves_at_the_same_time_leave_a_whole_file(self):
        lf.events.extend({"t": i, "level": "info", "text": "x" * 5000} for i in range(40))
        said = []
        with unittest.mock.patch.object(lf, "log", said.append):
            threads = [threading.Thread(target=lambda: [lf.save() for _ in range(5)]) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(said, [])
        with open(lf.DATA_FILE) as f:
            self.assertEqual(len(json.load(f)["events"]), 40)

    def test_shutdown_saves_and_ignores_a_second_signal(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        with self.assertRaises(SystemExit):
            lf.stop()
        self.assertTrue(os.path.exists(lf.DATA_FILE))
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_IGN)


class Startup(Base):
    def test_address_must_be_complete(self):
        for url in ("aiostreams:3000", "aiostreams", "http://", "ftp://aiostreams", "http://aiostreams:port", "http://[::1"):
            lf.AIO_URL = url
            self.assertIn("full address", lf.config_problem() or "", url)
        for url in ("http://aiostreams:3000", "https://aio.example.org/base", "http://[2001:db8::1]:3000"):
            lf.AIO_URL = url
            self.assertIsNone(lf.config_problem(), url)

    def test_a_page_password_is_required(self):
        for empty in ("", "   "):
            lf.PAGE_PASSWORD = empty
            self.assertIn("Missing FLOWS_PASSWORD", lf.config_problem())
        lf.DEMO = True
        self.assertIsNone(lf.config_problem())

    def test_plain_http_has_to_be_allowed(self):
        lf.AIO_ALLOW_HTTP = False
        for url in ("http://aiostreams:3000", "HTTP://aiostreams:3000", "http://127.0.0.1:3000"):
            lf.AIO_URL = url
            self.assertIn("AIOSTREAMS_ALLOW_HTTP", lf.config_problem() or "", url)
        lf.AIO_URL = "https://aio.example.org"
        self.assertIsNone(lf.config_problem())
        lf.AIO_ALLOW_HTTP, lf.AIO_URL = True, "http://aiostreams:3000"
        self.assertIsNone(lf.config_problem())

    def test_bad_settings_stop_the_program_without_showing_them(self):
        good = {"AIOSTREAMS_URL": "https://aio.example.org", "AIOSTREAMS_USER": "SYNTH-USER", "AIOSTREAMS_PASSWORD": "SYNTH-PASS", "FLOWS_PASSWORD": "SYNTH-PAGE"}
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("AIOSTREAMS_", "FLOWS_", "TORBOX_"))}
        for change, want in (({"FLOWS_PASSWORD": ""}, "Missing FLOWS_PASSWORD"), ({"AIOSTREAMS_URL": "http://aiostreams:3000"}, "AIOSTREAMS_ALLOW_HTTP"),
                             ({"AIOSTREAMS_URL": "https://SYNTH-USER:SYNTH-PASS@aio.example.org"}, "must not contain a login"),
                             ({"AIOSTREAMS_URL": "https://SYNTH-USER:SYNTH/PASS@aio.example.org"}, "full address")):
            out = subprocess.run([sys.executable, "-B", "live_flows.py"], cwd=APP, env={**clean, **good, **change}, capture_output=True, text=True, timeout=20)
            self.assertEqual(out.returncode, 1, change)
            self.assertIn(want, out.stderr)
            self.assertNotIn("SYNTH", out.stdout + out.stderr)

    def test_compose_asks_for_what_is_required(self):
        with open(os.path.join(ROOT, "compose.yaml"), encoding="utf-8") as f:
            compose = f.read()
        for name in ("AIOSTREAMS_URL", "AIOSTREAMS_USER", "AIOSTREAMS_PASSWORD", "FLOWS_PASSWORD"):
            self.assertIn(f"{name}: ${{{name}:?", compose)
        for name in ("AIOSTREAMS_ALLOW_HTTP", "TORBOX_CONTROLS"):
            self.assertIn(f"{name}: ${{{name}:-}}", compose)
        self.assertEqual(re.findall(r'- "(.*:8300)"', compose), ["127.0.0.1:8300:8300"])

    def test_warns_when_open_to_the_network(self):
        lf.PAGE_PASSWORD = ""
        with unittest.mock.patch.dict(os.environ, {"FLOWS_IN_CONTAINER": ""}), unittest.mock.patch.object(lf, "BIND", "0.0.0.0"):
            self.assertTrue(lf.open_to_network())
            lf.PAGE_PASSWORD = "pw"  # still sent in plain text
            for bind in ("0.0.0.0", "::", "192.0.2.10", "flows.example.org"):
                lf.BIND = bind
                self.assertTrue(lf.open_to_network(), bind)
            lf.DEMO = True
            self.assertFalse(lf.open_to_network())
            lf.DEMO = False
            os.environ["FLOWS_IN_CONTAINER"] = "1"
            self.assertFalse(lf.open_to_network())
            os.environ["FLOWS_IN_CONTAINER"] = ""
            for bind in ("127.0.0.1", "::1", "localhost"):
                lf.BIND = bind
                self.assertFalse(lf.open_to_network(), bind)

    def run_program(self, **env):
        """The real program up to where it would open its port, so nothing listens on the network during the tests. BIND is one write on its own line:
        the program's other thread can log in the middle of a print, which writes piece by piece when PYTHONUNBUFFERED is set as in the image."""
        code = ("import runpy, socketserver, sys\ndef bind(self): sys.stdout.write(f'\\nBIND {self.server_address[0]}\\n'); sys.stdout.flush(); raise SystemExit(0)\n"
                "socketserver.TCPServer.server_bind = bind\nimport http.server; http.server.HTTPServer.server_bind = bind\nrunpy.run_path('live_flows.py', run_name='__main__')")
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("AIOSTREAMS_", "FLOWS_", "TORBOX_"))}
        good = {"AIOSTREAMS_URL": "https://127.0.0.1:9", "AIOSTREAMS_USER": "SYNTH-USER", "AIOSTREAMS_PASSWORD": "SYNTH-PASS", "FLOWS_PASSWORD": "SYNTH-PAGE", "FLOWS_DATA": self.data.name}
        out = subprocess.run([sys.executable, "-B", "-c", code], cwd=APP, env={**clean, **good, **env}, capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("SYNTH", out.stdout + out.stderr)
        return re.search(r"^BIND (.*)$", out.stdout, re.M).group(1), "Warning: other devices can connect over plain HTTP" in out.stdout

    def test_listens_on_this_machine_only_unless_told_otherwise(self):
        for env, bind, warns in (({}, "127.0.0.1", False), ({"FLOWS_BIND": ""}, "127.0.0.1", False), ({"FLOWS_BIND": "0.0.0.0"}, "0.0.0.0", True),
                                 ({"FLOWS_BIND": "192.0.2.10"}, "192.0.2.10", True), ({"FLOWS_BIND": "localhost"}, "localhost", False), ({"FLOWS_DEMO": "1"}, "127.0.0.1", False),
                                 ({"FLOWS_IN_CONTAINER": "1"}, "0.0.0.0", False), ({"FLOWS_IN_CONTAINER": "1", "FLOWS_BIND": "127.0.0.1"}, "127.0.0.1", False)):
            self.assertEqual(self.run_program(**env), (bind, warns), env)

    def test_the_image_listens_where_docker_can_reach_it(self):
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"(?m)^ENV .*\bFLOWS_IN_CONTAINER=1\b")

    def test_install_steps_pair_compose_with_its_image(self):
        def text(*path):
            with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
                return f.read()
        readme, workflow, changelog = text("README.md"), text(".github", "workflows", "image.yml"), text("CHANGELOG.md")
        # Git tags have a v, image tags don't.
        self.assertIn('tags: ["v*"]', workflow)
        self.assertEqual(release.plan("push", "refs/tags/v0.6.0", "c0", ["v0.5.0", "v0.6.0"]), ("c0", "0.6.0", True))
        self.assertIn("image: ghcr.io/pbalazs123/aiostreams-live-flows:${FLOWS_VERSION:-latest}", text("compose.yaml"))
        refs = re.findall(r"raw\.githubusercontent\.com/pbalazs123/aiostreams-live-flows/([^/]+)/", readme)
        released = {r for r in refs if r != "v0.5.0"}  # the way back
        self.assertEqual(len(released), 1, refs)
        version = released.pop()
        self.assertRegex(version, r"^v\d+\.\d+\.\d+$")
        self.assertIn(f"`FLOWS_VERSION={version[1:]}`", readme)
        # 0.5.0's own Compose file asks for latest, so every command that uses it has to name the image.
        for block in re.findall(r"```bash\n(.*?)```", readme, re.S):
            self.assertEqual("v0.5.0/compose.yaml" in block or "compose.yaml.old > compose.yaml" in block, "aiostreams-live-flows:latest|aiostreams-live-flows:0.5.0|" in block, block)
            self.assertFalse("v0.5.0/" in block and version + "/" in block, block)
        newest = changelog.split("\n## ")[1]
        # Both say it, or neither.
        pending = "not released yet" in newest.split("\n")[0]
        self.assertEqual([pending] * 3, [f"{version[1:]} isn't released yet" in readme, f"### Install {version[1:]} (pending)" in readme, "**Pending: these steps work once" in readme])
        if newest.startswith("Unreleased"):
            self.assertIn(f"\nFLOWS_VERSION={version[1:]}\n", newest)
        else:
            self.assertTrue(newest.startswith(version[1:] + " "), "the README still installs " + version)

    def test_log_lines_have_the_time(self):
        with unittest.mock.patch("builtins.print") as out:
            lf.log("hello")
        self.assertRegex(" ".join(out.call_args.args), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4} hello$")

    def test_empty_status_parts_mean_the_default(self):
        # compose.yaml passes an empty value when .env doesn't set it.
        code = "import live_flows as lf; print(len(lf.TORBOX_PARTS), lf.TORBOX_PARTS[0])"
        for value, want in (("", "4 API"), ("Usenet Service, API", "2 Usenet Service")):
            out = subprocess.run([sys.executable, "-B", "-c", code], cwd=APP, env={**os.environ, "TORBOX_STATUS_PARTS": value}, capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout.strip(), want)

    def test_documented_settings_reach_the_container(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            table = f.read().split("## ⚙️ Settings")[1].split("\n---")[0]
        with open(os.path.join(ROOT, "compose.yaml"), encoding="utf-8") as f:
            compose = f.read()
        names = {n for row in re.findall(r"^\| (`.*?) \|", table, re.M) for n in re.findall(r"`(\w+)`", row)}
        self.assertIn("TORBOX_STATUS_PARTS", names)
        for name in names - {"FLOWS_DEMO", "FLOWS_DATA"}:  # for docker run and running it directly
            self.assertIn("${" + name, compose, name)


class Release(unittest.TestCase):
    """scripts/release.py and the workflow that uses it, with a made-up image."""
    real_skopeo = staticmethod(release.skopeo)
    TAGS = ["v0.5.0", "v0.10.0", "v0.9.1", "v1.0.0-rc1", "vnext", "other"]

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.layout, self.out, self.record = (os.path.join(self.dir.name, n) for n in ("layout", "scan", "record"))
        os.makedirs(os.path.join(self.layout, "blobs", "sha256"))
        os.makedirs(self.record)

    def put(self, content, **more):
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        digest = hashlib.sha256(data).hexdigest()
        with open(os.path.join(self.layout, "blobs", "sha256", digest), "wb") as f:
            f.write(data)
        return {"digest": "sha256:" + digest, "size": len(data), **more}

    def image(self, platforms=("amd64", "arm64"), images=1, **labels):
        entries = [self.put({"config": self.put({"for": p, "config": {"Labels": {"org.opencontainers.image." + k: v for k, v in labels.items()}}}), "layers": [self.put(b"shared"), self.put(p.encode())]}, platform={"os": "linux", "architecture": p}) for p in platforms]
        proof = self.put({"config": self.put({}), "layers": []}, platform={"os": "unknown", "architecture": "unknown"}, annotations={"vnd.docker.reference.type": "attestation-manifest"})
        index = self.put({"manifests": [*entries, proof]})
        with open(os.path.join(self.layout, "index.json"), "w", encoding="utf-8") as f:
            json.dump({"manifests": [index] * images}, f)
        return index["digest"], {p: e["digest"] for p, e in zip(platforms, entries)}

    def scan(self, platform, digest, *matches, **more):
        found = [{"vulnerability": {"id": i, "severity": s, "fix": {"state": "fixed" if fix else "not-fixed", "versions": fix}}, "artifact": {"name": n, "version": v, "type": t}} for i, s, fix, n, v, t in matches]
        with open(os.path.join(self.record, f"grype-{platform}.json"), "w", encoding="utf-8") as f:
            json.dump({"matches": found, "source": {"target": {"manifestDigest": digest}}, "distro": {"name": "alpine"},
                       "descriptor": {"name": "grype", "version": "1", "db": {"status": {"built": "2027-01-02"}}}, **more}, f)

    def report(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return release.report(self.layout, self.record)

    def test_what_gets_published(self):
        for event, ref, want in (("push", "refs/tags/v0.10.0", ("c0", "0.10.0", True)), ("push", "refs/tags/v0.11.0", ("c0", "0.11.0", True)), ("push", "refs/tags/v0.5.1", ("c0", "0.5.1", True)),
                                 ("schedule", "refs/heads/main", ("refs/tags/v0.10.0", "0.10.0", False)), ("workflow_dispatch", "refs/heads/main", ("refs/tags/v0.10.0", "0.10.0", False)),
                                 *((event, ref, ("c0", "", False)) for event, ref in (
                                     ("push", "refs/heads/main"), ("push", "refs/heads/v0.10.0"), ("push", "refs/tags/v1.0.0-rc1"), ("push", "refs/tags/vnext"), ("push", "refs/tags/v1.0.0 latest"),
                                     ("pull_request", "refs/pull/1/merge"), ("workflow_dispatch", "refs/heads/redesign"), ("workflow_dispatch", "refs/heads/main2"), ("workflow_dispatch", "refs/heads/x/main"),
                                     ("workflow_dispatch", "refs/tags/v0.5.0"), ("workflow_dispatch", "refs/tags/v0.10.0"), ("workflow_dispatch", "refs/tags/main"), ("schedule", "refs/heads/other")))):
            self.assertEqual(release.plan(event, ref, "c0", self.TAGS), want, (event, ref))
        with self.assertRaises(SystemExit):
            release.plan("schedule", "refs/heads/main", "c0", ["vnext"])

    def registry(self, **tags):
        """Stands in for skopeo and the registry. tags: what is there already, as the labels of each image."""
        self.stored, self.calls = {}, []
        for tag, labels in tags.items():
            self.stored[tag.replace("_", ".").removeprefix("v")] = (self.image(**labels)[0], labels)

        def skopeo(*args):
            self.calls.append(args)
            tag = args[-1].rpartition(":")[2]
            if args[0] == "copy":
                self.assertEqual(args[1:4], ("--all", "--preserve-digests", "oci:" + self.layout))
                digest, found = release.platforms(self.layout)
                config = release.read(release.blob(self.layout, release.read(release.blob(self.layout, found["amd64"]["digest"]))["config"]["digest"]))
                self.stored[tag] = (digest, {k.rpartition(".")[2]: v for k, v in config["config"]["Labels"].items()})
                return b""
            if args[0] == "list-tags":
                return json.dumps({"Tags": list(self.stored)}).encode()
            digest, labels = self.stored[tag]
            if "--raw" in args:
                with open(release.blob(self.layout, digest), "rb") as f:
                    return f.read()
            self.assertIn("--config", args)
            return json.dumps({"config": {"Labels": {"org.opencontainers.image." + k: v for k, v in labels.items()}}}).encode()
        patch = unittest.mock.patch.object(release, "skopeo", skopeo)
        patch.start()
        self.addCleanup(patch.stop)

    def publish(self, version, built, numbered=True):
        """One run of the publish job. Returns the digest of its image."""
        digest, _ = self.image(version=version, created=built)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            release.publish(self.layout, digest, "registry.example.org/flows", version, numbered)
        self.said = out.getvalue()
        return digest

    def tags(self):
        return {tag: digest for tag, (digest, _labels) in self.stored.items()}

    def test_a_late_run_never_moves_latest_back(self):
        old, new = {"version": "0.9.0", "created": "2027-01-01T00:00:00Z"}, "2027-01-03T10:00:00Z"
        # 0.10.0 is out first. Then the runs that started before it finish: an older tag, a monthly rebuild and one by hand, built earlier or later.
        self.registry(v0_9_0=old, latest=old)
        newest = self.publish("0.10.0", new)
        self.assertEqual((self.tags()["0.10.0"], self.tags()["latest"]), (newest, newest))
        for version, built in (("0.9.1", "2027-01-03T09:00:00Z"), ("0.9.2", "2027-01-03T11:00:00Z")):
            late = self.publish(version, built)
            self.assertEqual((self.tags()[version], self.tags()["latest"]), (late, newest))
            self.assertIn("`latest` stays as it is: 0.10.0 is published", self.said)
            before = self.tags()
            self.publish("0.9.0", built, numbered=False)
            self.assertEqual(self.tags(), before)
        # In the other order both end up right too.
        self.registry(v0_9_0=old, latest=old)
        late = self.publish("0.9.1", "2027-01-03T11:00:00Z")
        self.assertEqual(self.tags()["latest"], late)
        newest = self.publish("0.10.0", new)
        self.assertEqual((self.tags()["0.9.1"], self.tags()["0.10.0"], self.tags()["latest"]), (late, newest, newest))

    def test_rebuilds_of_one_release_keep_the_latest_build(self):
        self.registry()
        release_image = self.publish("0.10.0", "2027-01-03T10:00:00Z")
        rebuilt = self.publish("0.10.0", "2027-02-03T05:00:00Z", numbered=False)
        self.assertEqual(self.tags(), {"0.10.0": release_image, "latest": rebuilt})
        self.publish("0.10.0", "2027-02-03T04:00:00Z", numbered=False)
        self.assertEqual(self.tags(), {"0.10.0": release_image, "latest": rebuilt})
        self.assertIn("later build of 0.10.0", self.said)
        # The same file again, as when the job is repeated.
        self.assertEqual(self.publish("0.10.0", "2027-02-03T05:00:00Z", numbered=False), self.tags()["latest"])
        # A rebuild of an older release can be younger than the newer release.
        newest = self.publish("0.11.0", "2027-02-03T03:00:00Z")
        self.assertEqual(self.tags()["latest"], newest)

    def test_latest_is_checked_right_before_it_moves(self):
        self.registry(latest={"version": "latest"})  # older rebuilds didn't say their version
        self.publish("0.10.0", "2027-01-03T10:00:00Z")
        self.assertEqual([next(a for a in c if a in ("copy", "list-tags", "inspect")) + ":" + c[-1].rpartition(":")[2] * ("list-tags" not in c) for c in self.calls],
                         ["list-tags:", "copy:0.10.0", "inspect:0.10.0", "list-tags:", "inspect:latest", "copy:latest", "inspect:latest"])
        # latest alone can also say that a newer release is out.
        self.registry(latest={"version": "0.11.0", "created": "2027-01-01T00:00:00Z"})
        self.publish("0.10.0", "2027-01-03T10:00:00Z")
        self.assertEqual(self.stored["latest"][1]["version"], "0.11.0")
        self.assertIn("it is 0.11.0", self.said)

    def test_only_the_expected_image_is_published(self):
        self.registry()
        for labels, asked in (({"version": "0.9.0", "created": "2027-01-03T10:00:00Z"}, "0.10.0"), ({"version": "unreleased", "created": "2027-01-03T10:00:00Z"}, "unreleased"), ({"version": "0.10.0"}, "0.10.0"), ({}, "0.10.0")):
            digest, each = self.image(**labels)
            with self.assertRaises(SystemExit, msg=labels):
                release.publish(self.layout, digest, "registry.example.org/flows", asked, True)
        self.assertEqual(release.platforms(self.layout, digest)[1]["arm64"]["digest"], each["arm64"])
        other, _ = self.image(version="0.10.0", created="2027-01-03T10:00:00Z")
        with self.assertRaises(SystemExit):
            release.publish(self.layout, digest, "registry.example.org/flows", "0.10.0", True)
        self.assertEqual(self.calls, [])
        # The registry has something else after the copy.
        with self.assertRaisesRegex(SystemExit, "in the registry, not"), unittest.mock.patch.object(release, "skopeo", lambda *a: b'{"Tags": []}' if a[0] == "list-tags" else b"something else"):
            release.publish(self.layout, other, "registry.example.org/flows", "0.10.0", True)

    def copied(self):
        return [c[-1].rpartition(":")[2] for c in self.calls if c[0] == "copy"]

    def failing(self, *words):
        """The registry as it is, but the command with these words fails."""
        real = release.skopeo

        def skopeo(*args):
            if all(any(w in a for a in args) for w in words):
                sys.exit("registry error")
            return real(*args)
        return unittest.mock.patch.object(release, "skopeo", skopeo)

    def test_a_missing_numbered_tag_is_published(self):
        old = {"version": "0.9.0", "created": "2027-01-01T00:00:00Z"}
        self.registry(v0_9_0=old, latest=old)
        digest = self.publish("0.10.0", "2027-01-03T10:00:00Z")
        self.assertEqual((self.copied(), self.tags()["0.10.0"], self.tags()["latest"]), (["0.10.0", "latest"], digest, digest))

    def test_a_retry_after_latest_was_not_written_finishes_the_release(self):
        old, built = {"version": "0.9.0", "created": "2027-01-01T00:00:00Z"}, "2027-01-03T10:00:00Z"
        for step in (("copy", ":latest"), ("inspect", "--config")):
            self.registry(v0_9_0=old, latest=old)
            before = self.tags()
            with self.failing(*step), self.assertRaisesRegex(SystemExit, "registry error"):
                self.publish("0.10.0", built)
            self.assertEqual({**self.tags(), "0.10.0": None}, {**before, "0.10.0": None})
            self.calls.clear()
            digest = self.publish("0.10.0", built)
            self.assertEqual((self.copied(), self.tags()["0.10.0"], self.tags()["latest"]), (["latest"], digest, digest))
            self.assertIn("0.10.0` is already published", self.said)
        # A retry that comes after a newer release still leaves latest alone.
        newest = self.publish("0.11.0", "2027-01-04T10:00:00Z")
        self.calls.clear()
        self.publish("0.10.0", built)
        self.assertEqual((self.copied(), self.tags()["latest"]), ([], newest))

    def test_a_numbered_tag_with_other_content_is_never_replaced(self):
        self.registry()
        first = self.publish("0.10.0", "2027-01-03T10:00:00Z")
        for latest in (first, "sha256:older"):
            self.stored["latest"] = (latest, {"version": "0.9.0"})
            before = self.tags()
            self.calls.clear()
            with self.assertRaisesRegex(SystemExit, f"0.10.0 is already published as {first}.*nothing was changed"):
                self.publish("0.10.0", "2027-01-03T11:00:00Z")
            self.assertEqual((self.copied(), self.tags()), ([], before))

    def test_a_registry_error_is_not_a_missing_tag(self):
        old, built = {"version": "0.9.0", "created": "2027-01-01T00:00:00Z"}, "2027-01-03T10:00:00Z"
        for step in (("list-tags",), ("inspect", "--raw")):
            self.registry(v0_9_0=old, latest=old)
            self.publish("0.10.0", built)
            before = self.tags()
            self.calls.clear()
            with self.failing(*step), self.assertRaisesRegex(SystemExit, "registry error"):
                self.publish("0.10.0", built)
            self.assertEqual((self.copied(), self.tags()), ([], before))
        # The real command: a failure, whatever the reason, stops with a message.
        with unittest.mock.patch.object(release.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "skopeo")):
            with self.assertRaisesRegex(SystemExit, "didn't answer as expected: skopeo list-tags docker://x"):
                self.real_skopeo("list-tags", "docker://x")

    def test_the_scanner_gets_the_parts_that_are_published(self):
        digest, each = self.image()
        self.assertEqual(release.split(self.layout, self.out), digest)
        for p in ("amd64", "arm64"):
            only, = release.read(os.path.join(self.out, p, "index.json"))["manifests"]
            self.assertEqual(only["digest"], each[p])
            manifest = release.read(release.blob(os.path.join(self.out, p), each[p]))
            for part in (manifest["config"], *manifest["layers"]):
                release.blob(os.path.join(self.out, p), part["digest"])
            self.assertEqual(len(os.listdir(os.path.join(self.out, p, "blobs", "sha256"))), 4)

    def test_another_image_than_expected_stops(self):
        for wrong in ({"platforms": ("amd64",)}, {"platforms": ("amd64", "arm64", "arm")}, {"platforms": ("amd64", "amd64")}, {"images": 2}, {"images": 0}):
            self.image(**wrong)
            with self.assertRaises(SystemExit, msg=wrong):
                release.split(self.layout, self.out)
        _, each = self.image()
        with open(os.path.join(self.layout, "blobs", "sha256", each["arm64"][7:]), "ab") as f:
            f.write(b" ")
        with self.assertRaises(SystemExit):
            release.split(self.layout, self.out)

    def test_only_serious_problems_with_a_fix_block(self):
        _, each = self.image()
        apk, py = ("busybox", "1.38.0-r9", "apk"), ("python", "3.13.18", "binary")
        for match, good in ((("CVE-1", "High", ["1.38.0-r13"], *apk), False), (("CVE-1", "Critical", ["1.38.0-r13"], *apk), False), (("CVE-1", "High", [], *apk), True),
                            (("CVE-1", "Medium", ["1.38.0-r13"], *apk), True), (("CVE-1", "High", ["3.14.11", "3.15.3"], *py), True), (("CVE-1", "High", ["*3.13.19, 3.14.11"], *py), False)):
            for where in ("amd64", "arm64"):
                for p in ("amd64", "arm64"):
                    self.scan(p, each[p], *([match] if p == where else []))
                self.assertEqual(self.report(), good, (match, where))
                result = release.read(os.path.join(self.record, "result.json"))
                self.assertEqual((result["passed"], {p: i["digest"] for p, i in result["platforms"].items()}), (good, each))
                with open(os.path.join(self.record, "result.md"), encoding="utf-8") as f:
                    self.assertIn(each[where], f.read())

    def test_a_scan_that_says_nothing_about_the_image_stops(self):
        _, each = self.image()
        self.scan("amd64", each["amd64"])
        for wrong in ({"digest": each["amd64"]}, {"digest": None}, {"digest": each["arm64"], "distro": {}}):
            self.scan("arm64", **{"digest": None, **wrong})
            with self.assertRaises(SystemExit, msg=wrong):
                self.report()
        os.remove(os.path.join(self.record, "grype-arm64.json"))
        with self.assertRaises(FileNotFoundError):
            self.report()

    def test_the_workflow_publishes_only_what_was_scanned(self):
        with open(os.path.join(ROOT, ".github", "workflows", "image.yml"), encoding="utf-8") as f:
            workflow = f.read()
        before, publish = workflow.split("\n  publish:\n")
        build, smoke = before.split("\n  smoke:\n")
        smoke, update = smoke.split("\n  upgrade:\n")
        for word in ("packages: write", "secrets.", "skopeo", "push: "):
            self.assertNotIn(word, before)
        self.assertIn("    needs: [test, image, smoke, upgrade]\n    if: needs.test.outputs.version != ''\n", publish)
        self.assertIn("    concurrency:\n      group: publish\n      queue: max\n", publish)
        self.assertEqual(workflow.count("build-push-action"), 1)
        # The same file, by the digest from the build, is scanned, run and published.
        self.assertLess(build.index("dest=image.tar"), build.index("path: image.tar"))
        for job, command in ((smoke, 'scripts/smoke.sh layout "$DIGEST" "$PLATFORM" source'), (publish, 'scripts/release.py publish layout "$DIGEST"')):
            self.assertIn("name: image\n", job)
            self.assertIn("DIGEST: ${{ needs.image.outputs.digest }}", job)
            self.assertIn("tar -xf image.tar -C layout", job)
            self.assertIn(command, job)
        for job in (smoke, update):
            self.assertEqual(re.findall(r"platform: (\w+)\n +runner: (\S+)", job), [("amd64", "ubuntu-24.04"), ("arm64", "ubuntu-24.04-arm")])
        # The update test compares the same file with the scan record of the same run.
        self.assertIn("    needs: [test, image]\n", update)
        self.assertIn("name: image\n", update)
        self.assertIn("name: scan-record\n          path: record\n", update)
        self.assertIn('scripts/upgrade.py image.tar record/result.json "$PLATFORM"', update)
        self.assertIn("fetch-depth: 0\n", update)
        with open(os.path.join(ROOT, "scripts", "smoke.sh"), encoding="utf-8") as f:
            script = f.read()
        self.assertIn("image=$registry/flows@$digest\n", script)
        self.assertNotIn("Dockerfile", script)
        self.assertNotIn("docker build", script)
        self.assertLess(before.index("release.py split"), before.index("./grype"))
        self.assertLess(before.index("./grype"), before.index("release.py report"))
        self.assertIn("\ndefaults:\n  run:\n    shell: bash\n", before)
        for used in re.findall(r"uses: (.*)", workflow):
            self.assertRegex(used, r"^[\w./-]+@[0-9a-f]{40} # v\d")

    def test_smoke_removes_the_volume_of_its_registry(self):
        with open(os.path.join(ROOT, "scripts", "smoke.sh"), encoding="utf-8") as f:
            self.assertIn('docker rm -f -v "$name" "$name-registry"', f.read())

    def test_the_base_image_is_pinned(self):
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            docker = f.read()
        self.assertEqual(len(re.findall(r"(?m)^FROM ", docker)), 1)
        self.assertRegex(docker, r"(?m)^FROM python:3\.13-alpine@sha256:[0-9a-f]{64}$")
        self.assertIn("\nRUN apk upgrade --no-cache\n", docker)


class FakeDocker:
    """Stands in for every command upgrade.py runs, and for the web address of the container. Keeps what it is told to make."""

    def __init__(self, fail_at=None, lose_days=False, writes=False, open_to_all=False, sick=False):
        self.fail_at, self.lose_days, self.writes, self.open_to_all, self.sick = fail_at, lose_days, writes, open_to_all, sick
        # Somebody else's, with names that look alike.
        self.things = {"container": {"aiostreams-live-flows": {}, "x-NAME-app": {}, "NAME-app2": {}}, "volume": {"live-flows_live-flows-data": {}, "NAME_live-flows-data2": {}}, "network": {"aiostreams_default": {}}}
        self.others = {kind: set(names) for kind, names in self.things.items()}
        self.commands, self.saved, self.mock, self.secrets, self.image = [], {}, [], [], None

    def rename(self, run):
        for store in (self.things, self.others):
            for kind in store:
                store[kind] = {n.replace("NAME", run.name): {} for n in store[kind]} if store is self.things else {n.replace("NAME", run.name) for n in store[kind]}
        self.app, self.volume, self.secrets, self.login = run.app, run.volume, [run.aio_password, run.page_password, run.login, run.aio_user], run.login

    def run(self, command, env=None, **_more):
        command = list(command)
        self.commands.append(command)
        for secret in self.secrets:
            assert secret not in " ".join(command), "a password in a command"
        assert not any(k.startswith("FLOWS_") for k in env), "settings from outside"
        cleaning = command[:3] in (["docker", "rm", "-f"], ["docker", "volume", "rm"], ["docker", "network", "rm"])
        if len(self.commands) - 1 == self.fail_at and not cleaning:
            return subprocess.CompletedProcess(command, 1, "", "it broke: " + " ".join(self.secrets))
        out = self.answer(list(command), env)
        return subprocess.CompletedProcess(command, 0 if out is not None else 1, out or "", "")

    def answer(self, c, env):
        if c[0] == "git":
            return "services: {}"
        if c[0] == "skopeo":
            return ""
        c = c[1:]
        if c[0] == "compose":
            folder = c[c.index("--project-directory") + 1]
            action = c[c.index("-f", c.index("-f") + 1) + 2:]
            with open(os.path.join(folder, "test.yaml"), encoding="utf-8") as f:
                image, name = re.search(r'image: "(.*)"[^$]*container_name: (.*)', f.read()).groups()
            if action == ["config", "--format", "json"]:
                with open(os.path.join(folder, ".env"), encoding="utf-8") as f:
                    network = re.search("AIOSTREAMS_NETWORK=(.*)", f.read())[1]
                return json.dumps({"services": {"live-flows": {"image": image, "container_name": name, "ports": [{"host_ip": "127.0.0.1", "target": 8300}], "volumes": [{"source": "live-flows-data"}]}},
                                   "volumes": {"live-flows-data": {"name": c[c.index("--project-name") + 1] + "_live-flows-data"}}, "networks": {"aiostreams": {"name": network}}})
            if action == ["up", "-d"]:
                self.image = image
                self.things["container"][name] = self.things["volume"].setdefault(self.volume, {}) and {}
                if self.lose_days and len(self.mock) != 3:
                    self.saved = {}
                self.saved.update(self.mock)
            return ""
        if c[:2] == ["network", "create"]:
            self.things["network"][c[2]] = {}
            return ""
        if c[0] == "run":
            self.things["container"][c[c.index("--name") + 1]] = {}
            if "MOCK_DAYS" in env:
                self.mock = [tuple(d) for d in json.loads(env["MOCK_DAYS"])]
            return ""
        if c[0] in ("ps", "volume", "network") and c[1] in ("-a", "ls"):
            kind, part = "container" if c[0] == "ps" else c[0], c[-1].removeprefix("name=")
            return "\n".join(n for n in self.things[kind] if part in n)
        if c[0] == "rm" or c[:2] in (["volume", "rm"], ["network", "rm"]):
            del self.things["container" if c[0] == "rm" else c[0]][c[-1]]
            return ""
        if c[0] == "port":
            return "127.0.0.1:5"
        if c[0] == "exec":
            return json.dumps({"daily": sorted(self.saved.items()), "split": {str(t): {"Debrid": b} for t, b in self.saved.items()}}) if c[1] == self.app else "200"
        if c[0] == "logs":
            return "UNEXPECTED POST /api/v1/streams/stop" if self.writes else "the log " + " ".join(self.secrets)
        if c[:2] == ["image", "inspect"]:
            return json.dumps([self.image])
        if c[0] == "inspect":
            return {"{{.Image}}": "id", "{{json .Mounts}}": json.dumps([{"Name": self.volume, "Destination": "/data"}])}.get(c[2], "running unhealthy 0" if self.sick else "running healthy 0")
        return "same"

    def fetch(self, url, login=None):
        path = url.removeprefix("http://127.0.0.1:5")
        if path != "/v2/" and login != self.login and not self.open_to_all:
            return 401, b""
        return 200, json.dumps({"viewers": {"ok": True}, "days": sorted(self.saved.items()), "split": {str(t): {"Debrid": b} for t, b in self.saved.items()}}).encode()


class UpgradeTest(Release):
    """scripts/upgrade.py without Docker."""

    def archive(self, **change):
        digest, each = self.image(revision="c0")
        record = {"passed": True, "digest": digest, "platforms": {p: {"digest": d} for p, d in each.items()}, **change}
        tar, result = os.path.join(self.dir.name, "image.tar"), os.path.join(self.record, "result.json")
        with tarfile.open(tar, "w") as t:
            t.add(self.layout, ".")
        with open(result, "w", encoding="utf-8") as f:
            json.dump(record, f)
        return tar, result, digest, each

    def main(self, docker, platform="arm64"):
        """Runs the whole program. Returns (whether it passed, what it printed)."""
        tar, result, _, _ = self.archive()
        real, out, clock = upgrade.Upgrade.__init__, io.StringIO(), FastClock()

        def init(run, *args):
            real(run, *args)
            docker.rename(run)
        with contextlib.ExitStack() as patches:
            for patch in (unittest.mock.patch.object(upgrade.Upgrade, "__init__", init), unittest.mock.patch.object(upgrade.subprocess, "run", docker.run), unittest.mock.patch.object(upgrade.signal, "signal"),
                          unittest.mock.patch.object(upgrade.Upgrade, "fetch", lambda _run, *args: docker.fetch(*args)), unittest.mock.patch.object(upgrade.time, "sleep", clock.sleep),
                          unittest.mock.patch.object(upgrade.time, "monotonic", clock.monotonic),
                          unittest.mock.patch.dict(os.environ, {"FLOWS_PASSWORD": "from outside"}), contextlib.redirect_stdout(out)):
                patches.enter_context(patch)
            try:
                upgrade.main([tar, result, platform])
                passed = True
            except SystemExit:
                passed = False
        for secret in docker.secrets:
            self.assertNotIn(secret, out.getvalue())
        self.assertEqual({kind: set(names) for kind, names in docker.things.items()}, docker.others, out.getvalue())
        return passed, out.getvalue()

    def test_the_whole_way(self):
        for platform in ("amd64", "arm64"):
            docker = FakeDocker()
            passed, said = self.main(docker, platform)
            self.assertTrue(passed, said)
            _, _, whole, each = self.archive()
            for line in (upgrade.OLD_DIGESTS[platform], whole, each[platform], "Back on 0.5.0", "Everything this test made is removed"):
                self.assertIn(line, said)
            self.assertTrue(said.splitlines()[-1].startswith(f"Passed linux/{platform} `{each[platform]}`"))
            self.assertEqual([c[4].partition(":")[0] for c in docker.commands if c[0] == "git"], [upgrade.OLD_COMMIT, "c0", upgrade.OLD_COMMIT])
            self.assertEqual(sorted(docker.saved.values()), [3_000_000_003, 4_000_000_004, 5_000_000_005, 6_000_000_006])

    def test_it_cleans_up_wherever_it_fails(self):
        whole = FakeDocker()
        self.main(whole)
        cleaning = len(whole.commands) - 10  # a look and a removal for each of the five
        for n in range(cleaning):
            if whole.commands[n][:2] == ["docker", "exec"] or whole.commands[n][:3] in (["docker", "rm", "-f"], ["docker", "volume", "rm"], ["docker", "network", "rm"]):
                continue  # asked again until the time is over, or the mock making room for the next one
            passed, said = self.main(FakeDocker(fail_at=n))
            self.assertFalse(passed, whole.commands[n])
            self.assertIn("FAILED", said)
            self.assertNotIn("Passed", said)
        with self.assertRaisesRegex(AssertionError, "FAILED  Not removed:\ncontainer flows-upgrade-[0-9a-f]+-app: "):  # from main(): it is still there, and it says so
            self.main(FakeDocker(fail_at=cleaning))

    def test_what_it_notices(self):
        for problem, want in (({"lose_days": True}, "Expected"), ({"writes": True}, "asked AIOStreams for something else"), ({"open_to_all": True}, "answered 200 without a password"), ({"sick": True}, "running unhealthy")):
            passed, said = self.main(FakeDocker(**problem))
            self.assertFalse(passed, problem)
            self.assertIn(want, said)
            self.assertIn("--- Log of Live Flows", said)

    def test_another_file_than_the_scanned_one_is_refused(self):
        _, _, digest, each = self.archive()
        other = "sha256:" + "0" * 64
        for change in ({"passed": False}, {"digest": other}, {"platforms": {"amd64": {"digest": each["amd64"]}, "arm64": {"digest": other}}}):
            tar, result, _, _ = self.archive(**change)
            with tempfile.TemporaryDirectory() as folder, self.assertRaises((upgrade.Failed, SystemExit), msg=change):
                upgrade.unpack(tar, result, "amd64", folder)
        tar, result, _, _ = self.archive()
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(upgrade.unpack(tar, result, "arm64", folder)[1:], (digest, each["arm64"], "c0"))
        layer = release.read(release.blob(self.layout, each["arm64"]))["layers"][1]["digest"]
        with open(os.path.join(self.layout, "blobs", "sha256", layer[7:]), "ab") as f:
            f.write(b" ")
        with tarfile.open(tar, "w") as t:
            t.add(self.layout, ".")
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(SystemExit, "Damaged"):
            upgrade.unpack(tar, result, "amd64", folder)

    def test_the_old_image_is_the_one_in_the_checklist(self):
        with open(os.path.join(ROOT, "docs", "docker-smoke-test.md"), encoding="utf-8") as f:
            row = re.search(r"^\| 0\.5\.0 \| `(.*?)` \| `(.*?)` \| `(.*?)` \|", f.read(), re.M)
        self.assertEqual(upgrade.OLD_DIGESTS, {"amd64": row[2], "arm64": row[3]})


for _name in [n for n in vars(Release) if n.startswith("test_")]:
    setattr(UpgradeTest, _name, None)
del _name


class FastClock:
    """Waiting takes no time."""
    now = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class MockAio(Base):
    """The mock AIOStreams of the update test, read by Live Flows itself."""

    def setUp(self):
        super().setUp()
        day = int(time.time() * 1000) // lf.DAY_MS * lf.DAY_MS - 2 * lf.DAY_MS
        self.days = [[day, 7]]
        for name, value in (("DAYS", self.days), ("LOGIN", {"username": lf.AIO_USER, "password": lf.AIO_PASSWORD})):
            patch = unittest.mock.patch.object(mock_aiostreams, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), mock_aiostreams.Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        lf.AIO_URL = f"http://127.0.0.1:{server.server_address[1]}"

    def test_live_flows_can_read_all_of_it(self):
        with contextlib.redirect_stdout(io.StringIO()) as said:
            lf.poll()
            for path in lf.READS:
                self.assertEqual(lf.aio_get(path)[1], None, path)
        self.assertEqual((lf.state["viewers"]["ok"], lf.state["version"]), (True, "mock"))
        self.assertEqual((list(map(list, lf.daily.items())), lf.split[self.days[0][0]]), (self.days, {"Debrid": 7}))
        self.assertNotIn("UNEXPECTED", said.getvalue())
        self.assertFalse(lf._problems)

    def test_it_refuses_and_logs_anything_else(self):
        with contextlib.redirect_stdout(io.StringIO()) as said:
            lf.AIO_PASSWORD = "wrong"
            self.assertIsNone(lf.aio_get("/dashboard/streams/live")[0])
            for method, path in (("POST", "/api/v1/dashboard/streams/stop"), ("DELETE", "/api/v1/dashboard/streams/live"), ("PUT", "/api/v1/x")):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(urllib.request.Request(lf.AIO_URL + path, method=method, data=b"{}"))
                self.assertEqual(e.exception.code, 405)
                e.exception.close()
        self.assertEqual(said.getvalue().splitlines(), ["login refused", "UNEXPECTED POST /api/v1/dashboard/streams/stop", "UNEXPECTED DELETE /api/v1/dashboard/streams/live", "UNEXPECTED PUT /api/v1/x"])


@unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
class Https(Base):
    """The fake AIOStreams behind HTTPS, with a certificate made for this run."""

    def setUp(self):
        super().setUp()
        self.cert, key = os.path.join(self.data.name, "cert.pem"), os.path.join(self.data.name, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=live-flows-test", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", key, "-out", self.cert], check=True, capture_output=True, env={**os.environ, "MSYS_NO_PATHCONV": "1"})
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, key)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeAio)
        server.handle_error = lambda *_a: None  # a refused handshake is expected here
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port, lf.AIO_ALLOW_HTTP = server.server_address[1], False
        lf.AIO_URL = f"https://127.0.0.1:{self.port}"

    def trust(self):
        with unittest.mock.patch.dict(os.environ, {"SSL_CERT_FILE": self.cert}):
            patch = unittest.mock.patch.object(lf, "_opener", lf.make_opener())
        patch.start()
        self.addCleanup(patch.stop)

    def test_an_untrusted_certificate_gets_no_login(self):
        self.assertIsNone(lf.config_problem())
        lf.poll()
        self.assertEqual(lf.state["viewers"], {"ok": False, "error": lf.UNTRUSTED})
        self.assertEqual(FakeAio.seen, [])

    def test_a_trusted_certificate_works(self):
        self.trust()
        lf.poll()
        self.assertTrue(lf.state["viewers"]["ok"])

    def test_a_certificate_for_another_name_gets_no_login(self):
        self.trust()
        lf.AIO_URL = f"https://localhost:{self.port}"
        lf.poll()
        self.assertEqual(lf.state["viewers"]["error"], lf.UNTRUSTED)
        self.assertEqual(FakeAio.seen, [])


class Connections(PageBase):
    """Raw requests, for what urllib won't send."""

    def raw(self, head, wait=5):
        with socket.create_connection(self.page.server_address, timeout=wait) as c:
            c.sendall(head.encode())
            return c.makefile("rb").read().decode()

    def status(self, host, path="/api/state"):
        return int(self.raw(f"GET {path} HTTP/1.1\r\nHost: {host}\r\n\r\n").split()[1])

    def test_unknown_host_names_are_refused_without_a_password(self):
        lf.PAGE_PASSWORD = ""
        for host in ("127.0.0.1:8300", "192.0.2.4", "[2001:db8::1]:8300", "localhost:8300"):
            self.assertEqual(self.status(host), 401, host)
        for host in ("evil.example.org", "evil.example.org:8300", "127.0.0.1.example.org", "localhost.example.org"):
            for path in ("/", "/api/state", "/api/daily", "/api/torbox/state"):
                self.assertEqual(self.status(host, path), 403, host)
        self.assertEqual(self.status("evil.example.org", "/health"), 200)
        lf.HOSTS = {"flows.example.org"}
        self.assertEqual(self.status("Flows.example.org:443"), 401)
        lf.HOSTS, lf.PAGE_PASSWORD = set(), "pw"
        self.assertEqual(self.status("evil.example.org"), 401)

    def test_idle_connections_are_closed(self):
        self.assertEqual(lf.Handler.timeout, 10)
        with unittest.mock.patch.object(lf.Handler, "timeout", 0.3):
            self.assertEqual(self.raw(""), "")

    def test_negative_length_is_refused(self):
        lf.PAGE_PASSWORD = "pw"
        auth = base64.b64encode(b"a:pw").decode()
        lf.TORBOX_CONTROLS = True
        with unittest.mock.patch.object(lf, "TORBOX_KEY", "x"):
            for length, want in (("-1", 400), ("-5", 400), ("x", 400), (str(9 * 2**20), 413)):
                got = self.raw(f"POST /api/torbox/action HTTP/1.1\r\nX-Live-Flows: 1\r\nAuthorization: Basic {auth}\r\nContent-Length: {length}\r\n\r\n")
                self.assertEqual(int(got.split()[1]), want, length)

    def test_health_fails_when_readings_stop(self):
        self.assertEqual(self.get("/health")[0], 200)
        lf._beat["at"] -= lf.STALLED + 1
        self.assertEqual(self.get("/health")[0], 503)
        lf.poll()
        self.assertEqual(self.get("/health")[0], 200)

    def test_state_carries_the_servers_time(self):
        lf.poll()
        s = json.loads(self.get("/api/state")[1])
        self.assertLess(abs(s["now"] - s["updated"]), 5000)


class FakeClock:
    """lf.clock, moved by hand."""

    def __init__(self, test):
        self.now = 1000.0
        patch = unittest.mock.patch.object(lf, "clock", lambda: self.now)
        patch.start()
        test.addCleanup(patch.stop)


def basic(password):
    return "Basic " + base64.b64encode(b"any:" + password.encode()).decode()


class Capacity(Base):
    """How many requests are handled at once, and that room always comes back."""

    def setUp(self):
        super().setUp()
        self.go, self.said = threading.Event(), []
        self.addCleanup(self.go.set)
        patch = unittest.mock.patch.object(lf, "log", self.said.append)
        patch.start()
        self.addCleanup(patch.stop)
        test = self

        class Slow(lf.Handler):
            def do_GET(self):
                if self.path == "/fail":
                    raise RuntimeError("zzmark")
                if self.path == "/slow":
                    test.go.wait(20)
                super().do_GET()
        self.server = lf.Server(("127.0.0.1", 0), Slow, handlers=2, spare=1)
        self.loop = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.loop.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def open(self, path=None):
        c = socket.create_connection(self.server.server_address, timeout=10)
        self.addCleanup(c.close)
        if path:
            c.sendall(f"GET {path} HTTP/1.0\r\nAuthorization: {basic('page-pw')}\r\n\r\n".encode())
        return c

    def ask(self, path):
        return self.open(path).makefile("rb").read().decode()

    def free(self, *want):
        """Wait until this many handlers and spare ones are free."""
        end = time.monotonic() + 10
        while (found := tuple(slots._value for slots, _h in self.server.room)) != want and time.monotonic() < end:
            time.sleep(0.005)
        self.assertEqual(found, want)

    def test_when_full_only_health_is_answered(self):
        self.free(2, 1)
        slow = [self.open("/slow"), self.open("/slow")]
        self.free(0, 1)
        got = self.ask("/api/state")
        self.assertIn(" 503 ", got.split("\n")[0])
        self.assertIn("Retry-After: 2", got)
        self.free(0, 1)
        self.assertTrue(self.ask("/health").endswith("ok"))
        self.free(0, 1)
        # The spare one taken too: closed at once, and no thread started for it.
        silent = self.open()
        self.free(0, 0)
        with unittest.mock.patch.object(lf.threading, "Thread", side_effect=AssertionError("a thread was started")):
            with self.open() as c:
                try:
                    self.assertIn(b" 503 ", c.recv(1000) or b" 503 ")
                except ConnectionError:
                    pass
        silent.close()
        self.go.set()
        for c in slow:
            self.assertIn(b"404", c.makefile("rb").readline())
        self.free(2, 1)
        self.assertIn(" 200 ", self.ask("/api/state").split("\n")[0])

    def test_room_comes_back_after_errors_and_disconnects(self):
        for _ in range(5):
            self.ask("/fail")
            self.open().close()
            c = self.open("/api/state")
            c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00" if os.name == "nt" else b"\x01\0\0\0\0\0\0\0")
            c.close()
            self.free(2, 1)
        self.assertEqual(self.said, ["A request failed: RuntimeError"])  # once a minute, without its text

    def test_room_comes_back_when_no_thread_can_start(self):
        with unittest.mock.patch.object(lf.threading, "Thread", side_effect=RuntimeError("can't start new thread")):
            for _ in range(4):
                try:
                    self.ask("/health")
                except ConnectionError:
                    pass
        self.free(2, 1)
        self.assertTrue(self.ask("/health").endswith("ok"))

    def test_stops_while_full(self):
        held = [self.open("/slow"), self.open("/slow"), self.open()]
        self.free(0, 0)
        started = time.monotonic()
        self.server.shutdown()
        self.server.server_close()
        self.loop.join(5)
        self.assertFalse(self.loop.is_alive())
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(self.go.is_set())
        del held

    def test_twenty_tabs_fit(self):
        # Each page asks for one thing at a time every 2 seconds, so this is a much worse moment than usual.
        server = lf.Server(("127.0.0.1", 0), lf.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertEqual([s._value for s, _h in server.room], [64, 8])
        codes = []

        def tab():
            for path in ("/", "/api/state", "/api/daily"):
                req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", headers={"Authorization": basic("page-pw")})
                with urllib.request.urlopen(req, timeout=10) as r:
                    codes.append((r.status, len(r.read()) > 0))
        tabs = [threading.Thread(target=tab) for _ in range(20)]
        for t in tabs:
            t.start()
        for t in tabs:
            t.join()
        self.assertEqual(codes, [(200, True)] * 60)

    def test_a_request_that_trickles_in_ends_in_time(self):
        now = FakeClock(self)

        class Trickle:
            reads = 0

            def settimeout(self, seconds):
                self.left = seconds

            def readinto(self, buffer):
                self.reads += 1
                now.now += 3
                buffer[:1] = b"x"
                return 1

            def close(self):
                self.closed = True
        raw = Trickle()
        reader = lf.Deadline(raw, raw, 10)
        with self.assertRaises(TimeoutError):
            for _ in range(20):
                reader.readinto(bytearray(10))
        self.assertEqual((raw.reads, raw.left), (4, 1))  # after 0, 3, 6 and 9 seconds, and never for longer than what is left
        reader.close()
        self.assertTrue(raw.closed)


class Logins(PageBase):
    """Wrong page passwords: counted per address and together."""

    def setUp(self):
        super().setUp()
        self.clock, self.said = FakeClock(self), []
        patch = unittest.mock.patch.object(lf, "log", self.said.append)
        patch.start()
        self.addCleanup(patch.stop)
        self.most, self.window = lf.WRONG_PER_PEER

    def wrong(self, peer, times=1):
        return [lf.check_login(peer, basic("zzmark")) for _ in range(times)][-1]

    def test_the_page_says_how_long_to_wait(self):
        for _ in range(self.most):
            self.assertEqual(self.get("/api/state", "zzmark")[0], 401)
        for password in ("zzmark", "page-pw"):  # a right one isn't looked at either
            code, body, headers = self.get("/api/state", password)
            self.assertEqual((code, headers["Retry-After"], headers["WWW-Authenticate"]), (429, str(self.window), None))
            self.assertIn("Too many wrong passwords", json.loads(body)["error"])
        self.clock.now += self.window - 0.5
        self.assertEqual(self.get("/", "page-pw")[2]["Retry-After"], "1")
        self.assertEqual(self.get("/health", None)[0], 200)
        self.assertEqual(self.get("/manifest.webmanifest", None)[0], 200)
        self.clock.now += 0.5
        self.assertEqual(self.get("/api/state")[0], 200)
        self.assertEqual(len(self.said), 1)
        self.assertNotIn("zzmark", self.said[0])
        self.assertNotIn("127.0.0.1", self.said[0])

    def test_posts_count_too(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.page.server_address[1]}/api/torbox/link", data=b"{}", headers={"Authorization": basic("zzmark"), "X-Live-Flows": "1"})
        codes = []
        for _ in range(self.most + 1):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=5)
            codes.append(e.exception.code)
            e.exception.close()
        self.assertEqual(codes, [401] * self.most + [429])

    def test_one_address_does_not_block_another(self):
        self.wrong("198.51.100.1", self.most)
        self.assertEqual(self.wrong("198.51.100.1"), (False, self.window))
        self.assertEqual(lf.check_login("198.51.100.2", basic("page-pw")), (True, 0))

    def test_a_right_password_does_not_clear_the_count(self):
        self.wrong("198.51.100.1", self.most - 1)
        self.assertEqual(lf.check_login("198.51.100.1", basic("page-pw")), (True, 0))
        self.assertEqual(self.wrong("198.51.100.1"), (False, 0))
        self.assertEqual(lf.check_login("198.51.100.1", basic("page-pw")), (False, self.window))

    def test_requests_without_a_password_are_not_guesses(self):
        for _ in range(3 * self.most):
            self.assertEqual(lf.check_login("198.51.100.1", ""), (False, 0))
        self.assertEqual((len(lf._wrong.seen), len(lf._wrong_all.seen)), (0, 0))

    def test_many_addresses_together(self):
        most, window = lf.WRONG_IN_ALL
        lf.check_login("192.0.2.1", basic("page-pw"))
        for i in range(most):
            self.assertEqual(self.wrong(f"198.51.100.{i}"), (False, 0))
        self.assertEqual(lf.check_login("203.0.113.9", basic("page-pw")), (False, window))
        # Who logged in lately isn't locked out by that, but still has a limit of its own.
        self.assertEqual(lf.check_login("192.0.2.1", basic("page-pw")), (True, 0))
        self.wrong("192.0.2.1", self.most)
        self.assertEqual(lf.check_login("192.0.2.1", basic("page-pw")), (False, window))
        self.clock.now += window
        self.assertEqual(lf.check_login("203.0.113.9", basic("page-pw")), (True, 0))

    def test_what_is_kept_is_bounded_and_expires(self):
        limit = lf.Limit(3, 300, 50)
        for i in range(500):
            limit.add(i)
            self.assertLessEqual(len(limit.seen), 50)
        self.assertEqual(list(limit.seen), list(range(450, 500)))
        self.clock.now += 301
        limit.add("new")
        self.assertEqual(list(limit.seen), ["new"])
        for i in range(3 * lf.KNOWN_KEPT):
            lf.check_login(f"k{i}", basic("page-pw"))
        self.assertEqual(len(lf._known), lf.KNOWN_KEPT)
        self.clock.now += lf.KNOWN_FOR + 1
        lf.check_login("new", basic("page-pw"))
        self.assertEqual(list(lf._known), ["new"])
        self.assertEqual(lf._wrong.keys, lf.PEERS_KEPT)

    def test_requests_at_the_same_time_get_no_extra_tries(self):
        looked, start = [], threading.Barrier(50)
        with unittest.mock.patch.object(lf, "right_password", lambda h: looked.append(h)):
            def guess():
                start.wait()
                lf.check_login("198.51.100.1", "x")
            threads = [threading.Thread(target=guess) for _ in range(50)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(looked), self.most)

    def test_only_a_trusted_proxy_can_name_the_client(self):
        sent = ["203.0.113.1, 198.51.100.7"]
        self.assertEqual(lf.peer_of("192.0.2.10", sent), "192.0.2.10")
        lf.TRUSTED_PROXIES = lf.parse_networks("192.0.2.10, 2001:db8:1::/48")
        self.assertEqual(lf.peer_of("192.0.2.10", sent), "198.51.100.7")  # the one further left can be made up
        self.assertEqual(lf.peer_of("192.0.2.10", ["203.0.113.1", "198.51.100.7, 192.0.2.10"]), "198.51.100.7")
        self.assertEqual(lf.peer_of("::ffff:192.0.2.10", sent), "198.51.100.7")
        self.assertEqual(lf.peer_of("192.0.2.11", sent), "192.0.2.11")
        for junk in ([], [""], ["unknown"], ["198.51.100.7, zzmark"]):
            self.assertEqual(lf.peer_of("192.0.2.10", junk), "192.0.2.10", junk)
        # One device can use a whole IPv6 /64.
        self.assertEqual(lf.peer_of("2001:db8:2:3::1"), lf.peer_of("2001:db8:2:3:ffff::9"))
        self.assertNotEqual(lf.peer_of("2001:db8:2:3::1"), lf.peer_of("2001:db8:2:4::1"))
        for bad in ("proxy", "192.0.2.300", "0.0.0.0/0", "::/0"):
            self.assertIsNone(lf.parse_networks(bad), bad)
        lf.TRUSTED_PROXIES = None
        self.assertIn("FLOWS_TRUSTED_PROXIES", lf.config_problem())

    def test_a_made_up_header_gets_no_extra_tries(self):
        def ask(i):
            req = urllib.request.Request(f"http://127.0.0.1:{self.page.server_address[1]}/api/state", headers={"Authorization": basic("zzmark"), "X-Forwarded-For": f"198.51.100.{i}"})
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=5)
            e.exception.close()
            return e.exception.code
        self.assertEqual([ask(i) for i in range(self.most + 1)][-1], 429)
        lf.TRUSTED_PROXIES = lf.parse_networks("127.0.0.1")
        self.assertEqual(ask(200), 401)


class TorBoxLimits(TorBoxTab):
    """The budget for changes and links, and one read for many tabs."""

    def setUp(self):
        super().setUp()
        self.clock = FakeClock(self)

    def sent(self):
        return [s for s in FakeTorBox.seen if s[0] != "GET" or "requestdl" in s[1]]

    def test_changes_and_links_share_one_budget(self):
        most, window = lf.ACTIONS
        for _ in range(3):  # refused here, so not counted
            self.assertEqual(self.call("/api/torbox/action", {"op": "nonsense", "id": 7})[0], 400)
            self.assertEqual(self.call("/api/torbox/action", {"op": "add", "magnet": "x"})[0], 400)
        for i in range(most):
            path, body = ("/api/torbox/link", {"torrent": 7, "file": 0}) if i % 2 else ("/api/torbox/action", {"op": "resume", "id": 7})
            self.assertEqual(self.call(path, body)[0], 200)
        self.assertEqual(len(self.sent()), most)
        for path, body in (("/api/torbox/link", {"torrent": 7, "file": 0}), ("/api/torbox/action", {"op": "delete", "id": 7})):
            code, answer = self.call(path, body)
            self.assertEqual(code, 429)
            self.assertIn(f"Try again in {window} seconds", answer["error"])
        self.assertEqual(len(self.sent()), most)
        # Reading goes on, and isn't counted.
        for _ in range(5):
            lf.forget("tb:mylist", "tb:me", "tb:queued")
            self.assertIsNone(self.call("/api/torbox/state")[1]["error"])
        self.clock.now += window
        self.assertEqual(self.call("/api/torbox/action", {"op": "resume", "id": 7})[0], 200)

    def test_changes_at_the_same_time(self):
        for _ in range(lf.ACTIONS_AT_ONCE):
            self.assertTrue(lf._actions.acquire(blocking=False))
        try:
            self.assertEqual(self.call("/api/torbox/action", {"op": "resume", "id": 7})[0], 429)
            self.assertEqual(self.sent(), [])
        finally:
            lf._actions.release(lf.ACTIONS_AT_ONCE)
        # Room comes back whatever happens.
        with unittest.mock.patch.object(lf, "tab_action", side_effect=[TypeError, lf.TorBoxRefused, lf.TooMuch, OSError, RuntimeError]), unittest.mock.patch.object(lf, "log"):
            for want in (502, 502, 502, 502, None):
                try:
                    self.assertEqual(self.call("/api/torbox/action", {"op": "resume", "id": 7})[0], want)
                except (http.client.HTTPException, OSError):
                    self.assertIsNone(want)
        end = time.monotonic() + 5
        while lf._actions._value != lf.ACTIONS_AT_ONCE and time.monotonic() < end:
            time.sleep(0.005)
        self.assertEqual(lf._actions._value, lf.ACTIONS_AT_ONCE)

    def together(self, fn, n=8):
        """n callers of cached for one key, all of them there before the read ends."""
        begun, finish, calls, got = threading.Event(), threading.Event(), [], []

        def read():
            calls.append(1)
            begun.set()
            finish.wait(10)
            return fn()

        def ask():
            try:
                got.append(lf.cached("k", 20, read))
            except Exception as e:
                got.append(type(e).__name__)
        real, waiting = threading.Event.wait, threading.Semaphore(0)

        def wait(event, timeout=None):
            if event not in (begun, finish):
                waiting.release()
            return real(event, timeout)
        threads = [threading.Thread(target=ask) for _ in range(n)]
        threads[0].start()
        begun.wait(10)
        reading = lf._reading["k"].done
        reading.wait = lambda timeout=None: wait(reading, timeout)
        for t in threads[1:]:
            t.start()
        for _ in threads[1:]:
            self.assertTrue(waiting.acquire(timeout=10))
        return finish, threads, calls, got

    def test_tabs_at_the_same_time_make_one_request(self):
        for fn, want in ((lambda: 5, 5), (lambda: None, None)):
            lf._cache.clear()
            finish, threads, calls, got = self.together(fn)
            finish.set()
            for t in threads:
                t.join(10)
            self.assertEqual((len(calls), got), (1, [want] * 8))
            self.assertEqual(lf._reading, {})
        lf._cache.clear()
        tabs = [threading.Thread(target=lf.tab_state) for _ in range(10)]
        FakeTorBox.seen = []
        for t in tabs:
            t.start()
        for t in tabs:
            t.join(10)
        self.assertEqual(len(FakeTorBox.seen), 3)  # list, account and queue

    def test_an_error_reaches_all_and_the_next_one_tries_again(self):
        def fail():
            raise lf.TorBoxRefused
        finish, threads, calls, got = self.together(fail)
        finish.set()
        for t in threads:
            t.join(10)
        self.assertEqual((len(calls), got, lf._reading), (1, ["TorBoxRefused"] * 8, {}))
        self.assertEqual(lf.cached("k", 20, lambda: "fine"), "fine")

    def test_a_change_during_a_read_is_not_hidden_by_it(self):
        lf.cached("tb:me", 20, lambda: "account")
        finish, threads, calls, got = self.together(lambda: "old")
        with unittest.mock.patch.dict(lf._reading, {"tb:mylist": lf._reading["k"]}):
            self.assertEqual(self.call("/api/torbox/action", {"op": "delete", "id": 7})[0], 200)
            self.assertNotIn("tb:mylist", lf._reading)
        self.assertNotIn("tb:me", lf._cache)
        lf.forget("k")
        # Who asks after the change gets a new read, also while the old one is still going, and the old one doesn't replace it.
        self.assertEqual(lf.cached("k", 20, lambda: "new"), "new")
        finish.set()
        for t in threads:
            t.join(10)
        self.assertEqual(got, ["old"] * 8)
        self.assertEqual(lf.cached("k", 20, lambda: self.fail("not kept")), "new")

    def test_a_change_with_a_lost_answer_also_makes_the_next_read_new(self):
        lf.cached("tb:mylist", 20, lambda: ["old"])
        with unittest.mock.patch.object(lf._opener, "open", cut_off):
            self.assertEqual(self.call("/api/torbox/action", {"op": "delete", "id": 7})[0], 502)
        self.assertNotIn("tb:mylist", lf._cache)

    def test_fresh_answers_are_kept_by_the_clock(self):
        reads = []
        for step, want in ((0, 1), (19, 1), (2, 2)):
            self.clock.now += step
            lf.cached("k", 20, lambda: reads.append(1) or "x")
            self.assertEqual(len(reads), want)


class TorBoxInput(TorBoxTab):
    """What the buttons may send. Wrong requests get a 400 before anything is counted or sent."""
    MAGNET = "magnet:?xt=urn:btih:" + "c" * 40

    def refused(self, path, body):
        code, answer = self.call(path, body)
        self.assertEqual(code, 400, str(body)[:200])
        self.assertEqual(list(answer), ["error"])
        self.assertNotIn("zzmark", answer["error"])
        self.assertEqual((FakeTorBox.seen, len(lf._spent.seen), list(lf.events)), ([], 0, []), str(body)[:200])
        return answer["error"]

    def slots_free(self):
        """The handler gives its slot back just after the page has its answer."""
        end = time.monotonic() + 5
        while lf._actions._value != lf.ACTIONS_AT_ONCE and time.monotonic() < end:
            time.sleep(0.005)
        self.assertEqual(lf._actions._value, lf.ACTIONS_AT_ONCE)

    def wrong_ids(self, zero_is_wrong):
        return [None, True, False, 7.0, 7.5, -1, 2**53, "", " 7", "7 ", "+7", "-7", "07", "7.0", "1e3", "zzmark", "\u0667", "9" * 17, [7], {"id": 7}] + ([0, "0"] if zero_is_wrong else [])

    def test_wrong_ids(self):
        for bad in self.wrong_ids(True):
            for op in ("delete", "reannounce", "resume", "queue_start", "queue_delete"):
                self.refused("/api/torbox/action", {"op": op, "id": bad})
            self.refused("/api/torbox/action", {"op": "rename", "id": bad, "new_name": "New"})
            self.refused("/api/torbox/link", {"torrent": bad, "file": "zip"})
        for bad in self.wrong_ids(False) + ["ZIP", "zip "]:
            self.refused("/api/torbox/link", {"torrent": 7, "file": bad})
        self.refused("/api/torbox/link", {"torrent": 7})
        self.refused("/api/torbox/link", {"file": "zip"})
        self.slots_free()

    def test_wrong_actions_and_fields(self):
        for body in ({}, {"id": 7}, {"op": None, "id": 7}, {"op": "zzmark", "id": 7}, {"op": ["delete"], "id": 7}, {"op": {"a": 1}, "id": 7}, {"op": True, "id": 7},
                     {"op": "delete", "id": 7, "all": True}, {"op": "delete", "id": 7, "new_name": "x"}, {"op": "delete", "id": 7, "name": 5},
                     {"op": "delete", "id": 7, "name": "x" * 4097}, {"op": "add", "magnet": self.MAGNET, "id": 7}):
            self.refused("/api/torbox/action", body)
        self.refused("/api/torbox/link", {"torrent": 7, "file": "zip", "zzmark": 1})
        for body in ([], "zzmark", 5, None, True):
            self.refused("/api/torbox/link", [body] if body is None else body)
            self.refused("/api/torbox/action", [body] if body is None else body)
        self.slots_free()

    def test_wrong_names(self):
        good = {"op": "rename", "id": 7, "new_name": "New"}
        for bad in (None, "", "  ", 5, True, ["x"], "x" * 301, "a\r\nzzmark", "a\x00", "a\x7f", "\ud800"):
            self.refused("/api/torbox/action", {**good, "new_name": bad})
            if bad is not None:
                self.refused("/api/torbox/action", {"op": "add", "magnet": self.MAGNET, "new_name": bad})
        # A rename takes the ID and the name only, so nothing else of the torrent can be overwritten.
        for extra in ({"tags": []}, {"tags": ["keep"]}, {"tags": None}, {"alternative_hashes": []}, {"airlocked": False}):
            self.refused("/api/torbox/action", {**good, **extra})
        self.assertIn("longer than 199", self.refused("/api/torbox/action", {**good, "new_name": "x" * 200}))
        for bad in ("x", " x ", "x:", '<>:"/\\|?*', " ?x? ", "\u00fc"):
            self.assertIn("at least 2", self.refused("/api/torbox/action", {**good, "new_name": bad}))
        self.slots_free()

    def test_a_rename_leaves_tags_that_changed_since_the_page_loaded(self):
        torrent = {**TAB_TORRENT, "tags": ["keep"], "airlocked": True}
        with unittest.mock.patch.object(FakeTorBox, "torrent", torrent):
            shown = next(t for t in self.call("/api/torbox/state")[1]["torrents"] if t["id"] == 7)
            self.assertNotIn("tags", shown)
            torrent["tags"] = ["keep", "added elsewhere"]
            self.assertEqual(self.call("/api/torbox/action", {"op": "rename", "id": str(shown["id"]), "name": shown["name"], "new_name": "New: name"})[0], 200)
        self.assertEqual((torrent["name"], torrent["tags"], torrent["airlocked"]), ("New: name", ["keep", "added elsewhere"], True))
        self.assertEqual(json.loads(FakeTorBox.bodies[-1]), {"torrent_id": 7, "name": "New: name"})
        self.assertEqual(lf.events[0]["text"], "TorBox: Shown.Film.2020.1080p renamed to New name")

    def test_a_rename_counts_only_when_torbox_says_so(self):
        for status, answer, want in ((200, {"success": True, "detail": "zzmark"}, 200), (200, {"success": False, "detail": "Name taken"}, 502), (200, {"success": "true"}, 502), (200, {"success": 1}, 502),
                                     (200, {"success": None}, 502), (200, {}, 502), (200, [True], 502), (400, {"success": False, "error": "NAME_TOO_LONG", "detail": "Name taken"}, 502), (500, {"success": True}, 502)):
            lf.events.clear()
            with unittest.mock.patch.object(FakeTorBox, "answer", (status, answer)):
                code, body = self.call("/api/torbox/action", {"op": "rename", "id": 7, "name": "Old", "new_name": "New"})
            self.assertEqual(code, want, answer)
            self.assertEqual([e["text"] for e in lf.events], ["TorBox: Old renamed to New"] if want == 200 else [], answer)
            if "Name taken" in str(answer):
                self.assertEqual(body["error"], "Name taken")

    def test_wrong_magnets_and_choices(self):
        for bad in ("", 5, True, ["x"], "zzmark", "http://example.org/x.torrent", "magnet:", "magnet:?", "magnet:?dn=zzmark", "magnet:?xt=urn:btih:zzmark", "magnet:?xt=urn:btih:" + "c" * 39,
                    "magnet:?xt=urn:sha1:" + "c" * 40, "magnet:?x=1&" + "a=1&" * 1500 + self.MAGNET[8:], self.MAGNET + "&dn=a\r\nzzmark", self.MAGNET + "&dn=" + "x" * 8000, " " + self.MAGNET):
            self.refused("/api/torbox/action", {"op": "add", "magnet": bad})
        for name, values in {"seed": (None, True, 0, 4, 9, 1.0, "1", [1]), "only_cached": (None, 1, 0, "true", []), "as_queued": (None, 1, "false")}.items():
            for bad in values:
                self.refused("/api/torbox/action", {"op": "add", "magnet": self.MAGNET, name: bad})
        file = {"name": "a.torrent", "data": base64.b64encode(torrent_bytes()).decode()}
        for both in ({}, {"magnet": None, "file": None}, {"magnet": self.MAGNET, "file": file}, {"magnet": "", "file": file}, {"magnet": self.MAGNET, "file": {}}):
            self.refused("/api/torbox/action", {"op": "add", **both})
        self.slots_free()

    def test_wrong_files(self):
        data = base64.b64encode(torrent_bytes()).decode()
        for bad in ("zzmark", 5, [], {}, {"data": data}, {"name": "a"}, {"name": 5, "data": data}, {"name": "", "data": data}, {"name": "x" * 256, "data": data}, {"name": "a\r\nb", "data": data},
                    {"name": "a", "data": 5}, {"name": "a", "data": None}, {"name": "a", "data": ""}, {"name": "a", "data": "zzmark!"}, {"name": "a", "data": data[:-1]}, {"name": "a", "data": data + "\n"},
                    {"name": "a", "data": data, "zzmark": 1}):
            self.refused("/api/torbox/action", {"op": "add", "file": bad})
        good = torrent_bytes()
        for bad in (b"zzmark", b"<html>", b"de", b"le", b"i5e", good[:-1], good + b"\n", good + good, bencode({b"info": 5}), bencode({b"info": {}}), torrent_bytes(name=None), torrent_bytes(piece_length=0),
                    torrent_bytes(pieces=b"h" * 19), torrent_bytes(pieces=None), torrent_bytes(length=None), torrent_bytes(length=-1), torrent_bytes(files=[{b"length": 1}]), torrent_bytes(length=None, files=[])):
            self.refused("/api/torbox/action", {"op": "add", "file": {"name": "a", "data": base64.b64encode(bad).decode()}})
        with unittest.mock.patch.object(lf, "TORRENT_MAX", len(good) - 1):
            self.assertIn("over 5 MB", self.refused("/api/torbox/action", {"op": "add", "file": {"name": "a", "data": data}}))
        self.slots_free()

    def test_reading_a_torrent_is_bounded(self):
        good = torrent_bytes()
        self.assertEqual(lf.bdecode(good)[b"info"][b"length"], 5)
        self.assertEqual(lf.bdecode(b"d1:al1:b0:i-5ei0eee"), {b"a": [b"b", b"", -5, 0]})
        for bad in (b"", b"d", b"d1:a", b"d1:ae", b"di1ei2ee", b"d1:ai1e1:ai2ee", b"d1:ai01ee", b"d1:ai-0ee", b"d1:aiee", b"d1:ai" + b"9" * 21 + b"ee", b"d01:ai1ee", b"d9:ai1ee", b"d99999999:", b"d999999999:", b"d-1:ae",
                    b"d1:al", b"dlei1ee", b"d1:a" + b"l" * 200000, b"d1:a" + b"l" * 100 + b"e" * 101):
            with self.assertRaises(lf.BadInput, msg=bad[:30]):
                lf.bdecode(bad)
        self.assertTrue(lf.bdecode(b"d1:a" + b"l" * 99 + b"e" * 100))
        with unittest.mock.patch.object(lf, "TORRENT_ITEMS", 10):
            lf.bdecode(b"d1:al" + b"i1e" * 7 + b"ee")
            with self.assertRaises(lf.BadInput):
                lf.bdecode(b"d1:al" + b"i1e" * 8 + b"ee")

    def test_what_the_page_sends_goes_through_unchanged(self):
        # IDs come back from the page's HTML as text, and a label can be any name a torrent has.
        long = ("Ünïcode [x] " * 17)[:199]
        for body, path, want in (({"op": "delete", "id": "7", "name": "a\nb " + "x" * 400}, "torrents/controltorrent", {"torrent_id": 7, "operation": "delete"}),
                                 ({"op": "queue_start", "id": "3", "name": "Waiting"}, "queued/controlqueued", {"queued_id": 3, "operation": "start"}),
                                 ({"op": "rename", "id": "7", "name": "Old", "new_name": long}, "torrents/edittorrent", {"torrent_id": 7, "name": long}),
                                 ({"op": "rename", "id": 7, "new_name": "ab"}, "torrents/edittorrent", {"torrent_id": 7, "name": "ab"})):
            code, answer = self.call("/api/torbox/action", body)
            self.assertEqual(code, 200, answer)
            self.assertEqual((FakeTorBox.seen[-1][1], json.loads(FakeTorBox.bodies[-1])), ("/api/" + path, want))
        form = {"op": "add", "new_name": None, "seed": 1, "only_cached": False, "as_queued": False}
        for magnet in (self.MAGNET + "&dn=Some Film&tr=udp%3A%2F%2Ftracker.example.org%3A80", "magnet:?dn=x&xt=urn:btih:" + "A2" * 16, "magnet:?xt=urn:btmh:1220" + "a" * 64, "magnet:?xt.1=urn:btih:" + "D" * 40):
            self.assertEqual(self.call("/api/torbox/action", {**form, "magnet": magnet})[0], 200, magnet)
            self.assertIn(b'name="magnet"\r\n\r\n' + magnet.encode() + b"\r\n", FakeTorBox.bodies[-1])
        self.assertEqual(self.call("/api/torbox/action", {**form, "magnet": self.MAGNET, "new_name": "My name", "as_queued": True})[0], 200)
        self.assertIn(b'name="name"\r\n\r\nMy name\r\n', FakeTorBox.bodies[-1])
        self.assertIn(b'name="as_queued"\r\n\r\ntrue', FakeTorBox.bodies[-1])
        for torrent in (torrent_bytes(length=None, files=[{b"length": 1, b"path": [b"a"]}]), torrent_bytes(length=0), torrent_bytes(pieces=None, length=None, meta_version=2, file_tree={b"a": {b"": {b"length": 1}}})):
            self.assertEqual(self.call("/api/torbox/action", {**form, "magnet": None, "file": {"name": "a.torrent", "data": base64.b64encode(torrent).decode()}})[0], 200)
            self.assertIn(torrent, FakeTorBox.bodies[-1])
        for ask, want in (({"torrent": "7", "file": "zip"}, "zip_link=true"), ({"torrent": "7", "file": "0"}, "file_id=0"), ({"torrent": 7, "file": 12}, "file_id=12")):
            self.assertEqual(self.call("/api/torbox/link", ask), (200, {"url": "https://dl.example.org/file"}))
            self.assertIn(want, FakeTorBox.seen[-1][1])

    def test_wrong_answers_from_torbox_are_a_502(self):
        class Answered:
            headers, length = {}, None

            def __init__(self, body):
                self.body = body

            def read1(self, n):
                part, self.body = self.body[:n], self.body[n:]
                return part

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass
        link, change = ("/api/torbox/link", {"torrent": 7, "file": 0}), ("/api/torbox/action", {"op": "delete", "id": 7})
        cases = [(at, body) for at in (link, change) for body in (b"", b"zzmark", b"[]", b"5", b"null", b"[" * 200000)]
        cases += [(link, json.dumps({"success": True, "data": d}).encode()) for d in (None, 5, {}, "", "zzmark", "http://dl.example.org/zzmark", "https://", "https://a b/zzmark", "https://dl.example.org/\nzzmark")]
        cases += [(change, body) for body in (b"{}", b'{"success": "zzmark"}', b'{"success": 1}', b'{"success": false, "detail": {"zzmark": 1}}')]
        for (path, ask), body in cases:
            lf._spent.seen.clear()
            with unittest.mock.patch.object(lf._opener, "open", lambda *_a, **_k: Answered(body)):
                code, answer = self.call(path, ask)
            self.assertEqual(code, 502, body[:80])
            self.assertNotIn("zzmark", json.dumps(answer))
            self.assertEqual(lf._spent.seen[None][0], 1)  # this one was sent, so it counts
        self.slots_free()


# These reuse TorBoxTab's helpers, not its tests.
for _name in [n for n in vars(TorBoxTab) if n.startswith("test_")]:
    for _class in (TorBoxLimits, TorBoxInput):
        setattr(_class, _name, None)
del _name, _class  # or the last class would be found twice


class Sizes(TorBoxBase):
    """Answers that are too large, with and without saying so."""

    def setUp(self):
        super().setUp()
        self.opened = []
        for name, size in (("AIO_MAX", 1000), ("TORBOX_MAX", 1000), ("STATUS_MAX", 1000), ("CHANGE_MAX", 1000), ("ERROR_MAX", 200)):
            patch = unittest.mock.patch.object(lf, name, size)
            patch.start()
            self.addCleanup(patch.stop)

    def serve(self, body, head="HTTP/1.1 200 OK\r\n"):
        """Every request gets these raw bytes. Notes every answer that is opened."""
        class Raw(http.server.BaseHTTPRequestHandler):
            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    self.wfile.write(head.encode() + b"\r\n" + body)
                except OSError:
                    pass
            do_GET = do_POST = do_PUT = answer

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Raw)
        server.handle_error = lambda *_a: None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        lf.AIO_URL, lf.TORBOX_API, lf.TORBOX_STATUS = base, base, base + "/status"
        real, opened = lf._opener.open, self.opened

        def note(*args, **kwargs):
            try:
                r = real(*args, **kwargs)
            except urllib.error.HTTPError as e:
                opened.append(e)
                raise
            opened.append(r)
            return r
        patch = unittest.mock.patch.object(lf._opener, "open", note)
        patch.start()
        self.addCleanup(patch.stop)

    def closed(self):
        self.assertTrue(self.opened)
        self.assertTrue(all(r.fp is None or r.closed for r in self.opened))

    def test_deep_json_is_refused_before_it_is_parsed(self):
        # On Alpine the parser would crash the program in a thread, so it must not get that far.
        with unittest.mock.patch.object(lf.json, "loads", side_effect=AssertionError("parsed")):
            # Other encodings are refused before the check, which would read them differently.
            for encoding in ("utf-16", "utf-16-le", "utf-16-be", "utf-32", "latin-1"):
                with self.assertRaises(ValueError, msg=encoding):
                    lf.parse_json(('{"ü":' + "[" * 200).encode(encoding))
            for bad in (b"[" * 200000, b'{"a":' * 101, b'[{"a":' * 51, b'["[",' * 101, b'["\\"",' * 101, b"[" * 101 + b"]" * 101, b'["' + b"]" * 500 + b'",' + b"[" * 100):
                with self.assertRaisesRegex(ValueError, "nested too deep", msg=bad[:20]):
                    lf.parse_json(bad)
        for good in ([[]] * 500, {"a": "[" * 500, "b": '\\"[{' * 200, "c": [{"d": "]"}] * 300}, "[" * 5000):
            self.assertEqual(lf.parse_json(json.dumps(good).encode()), good)
        self.assertTrue(lf.parse_json(b"[" * 100 + b"]" * 100))
        self.assertEqual(lf.parse_json('\ufeff{"ü": "\u5b5b"}'.encode()), {"ü": "\u5b5b"})
        for bad in ('{"a": 1}'.encode("utf-16-le"), '{"a": 1}'.encode("utf-32"), b'{"a": "\xff"}', b'{"a": "\xed\xa0\x80"}'):
            with self.assertRaises(ValueError, msg=bad):
                lf.parse_json(bad)
        # The parser gets exactly the text that was checked.
        with unittest.mock.patch.object(lf.json, "loads") as parser:
            lf.parse_json('["ü"]'.encode())
        parser.assert_called_once_with('["ü"]')
        # Not slow on a large answer, or on a text that never ends.
        start = time.monotonic()
        lf.parse_json(json.dumps([{"name": 'a "quoted" \\ name', "files": [1, 2]}] * 50000).encode())
        for bad in (b'[' * 101 + b'"' + b'\\"' * 2000000, b'{}' * 101 + b'"' * 4000001):
            with self.assertRaises(ValueError):
                lf.parse_json(bad)
        self.assertLess(time.monotonic() - start, 10)

    def test_reading_stops_at_the_limit(self):
        class Endless:
            headers, length, read = {}, None, 0

            def read1(self, n):
                n = min(n, 70)
                self.read += n
                return b"x" * n
        r = Endless()
        with self.assertRaises(lf.TooMuch):
            lf.read_all(r, 1000)
        self.assertEqual(r.read, 1001)
        for declared in ("1001", "9" * 30):
            r = Endless()
            r.headers = {"Content-Length": declared}
            with self.assertRaises(lf.TooMuch):
                lf.read_all(r, 1000)
            self.assertEqual(r.read, 0)

    def bodies(self, size):
        text = json.dumps({"success": True, "data": {"zzmark": "x" * size}}).encode()
        chunks = b"".join(b"%x\r\n%s\r\n" % (len(text[i:i + 100]), text[i:i + 100]) for i in range(0, len(text), 100)) + b"0\r\n\r\n"
        ok = "HTTP/1.1 200 OK\r\n"
        return {"no length": (text, ok), "chunked": (chunks, ok + "Transfer-Encoding: chunked\r\n"), "length": (text, ok + f"Content-Length: {len(text)}\r\n"),
                "odd length": (text, ok + "Content-Length: many\r\n")}

    def test_answers_within_the_limit_are_whole(self):
        for name, (body, head) in self.bodies(500).items():
            self.serve(body, head)
            self.assertEqual(len(lf.torbox_get("/user/me")["zzmark"]), 500, name)

    def test_too_large_from_every_side(self):
        for name, (body, head) in self.bodies(5000).items():
            self.opened.clear()
            lf._cache.clear()
            lf.events.clear()
            lf._problems.clear()
            lf._aio.update(cookie="aiostreams.session=abc", retry=0, error=None)
            self.serve(body, head)
            with unittest.mock.patch.object(lf, "log") as log:
                lf.poll()
                lf.poll()
                self.assertEqual(lf.state["viewers"], {"ok": False, "error": lf.TOO_MUCH}, name)
                t = lf.torbox_read()
                self.assertEqual((t["error"], t["status"]), (lf.TORBOX_TOO_MUCH, None), name)
                self.assertEqual(lf.tab_state()["error"], lf.TORBOX_TOO_MUCH, name)
                with self.assertRaises(lf.TooMuch):
                    lf.torbox_send("POST", "/torrents/controltorrent", b"{}", "application/json")
                said = str(log.call_args_list) + json.dumps(list(lf.events))
            self.assertNotIn("zzmark", said)
            self.assertNotIn("127.0.0.1", said)
            self.assertEqual(len([e for e in lf.events if "status page sent more" in e["text"]]), 1, name)
            self.closed()

    def test_large_error_answers(self):
        for status in (400, 401, 404, 500):
            self.opened.clear()
            lf._aio.update(cookie="aiostreams.session=abc", retry=0, error=None)
            self.serve(b'{"detail": "zzmark' + b"x" * 5000 + b'"}', f"HTTP/1.1 {status} No\r\n")
            self.assertEqual(lf.aio_call("/status")[:2], (status, b""))
            with self.assertRaises(lf.TorBoxRefused if status == 401 else ValueError):
                lf.torbox_get("/user/me")
            with self.assertRaises(urllib.error.HTTPError):
                lf.torbox_status_page()
            with self.assertRaises(lf.TorBoxRefused if status == 401 else lf.TorBoxSaid) as e:
                lf.torbox_send("POST", "/torrents/controltorrent", b"{}", "application/json")
            self.assertEqual(str(e.exception), "" if status == 401 else f"TorBox answered {status}")
            self.closed()
        # A small one is still passed on: TorBox says there why it refused.
        self.serve(b'{"detail": "Not cached"}', "HTTP/1.1 400 No\r\n")
        with self.assertRaisesRegex(lf.TorBoxSaid, "^Not cached$"):
            lf.torbox_send("POST", "/torrents/controltorrent", b"{}", "application/json")

    def test_cut_off_and_nested_answers(self):
        self.serve(b'{"data": 5}', "HTTP/1.1 200 OK\r\nContent-Length: 500\r\n")
        with self.assertRaises(ConnectionError):
            lf.torbox_get("/user/me")
        self.closed()
        with self.assertRaises(ValueError):
            lf.parse_json(b"[" * 200000)

    def test_an_answer_that_trickles_in_ends_in_time(self):
        now = FakeClock(self)
        self.serve(b'{"data": 5}')
        real = lf.Deadline.readinto

        def slow(reader, buffer):
            now.now += lf.ANSWER_TIME / 2
            return real(reader, memoryview(buffer)[:10])
        with unittest.mock.patch.object(lf.Deadline, "readinto", slow):
            with self.assertRaises(OSError):
                lf.torbox_get("/user/me")


ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP = os.path.join(ROOT, "app")


class PageCode(unittest.TestCase):
    """The page itself. The script runs in Node with a stand-in for the browser (page_harness.js)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(APP, "index.html"), encoding="utf-8") as f:
            cls.html = f.read()

    def test_ids_are_unique_and_exist(self):
        ids = []

        class Ids(html.parser.HTMLParser):
            def handle_starttag(self, tag, attrs):
                ids.extend(v for k, v in attrs if k == "id")
        Ids().feed(self.html)
        self.assertEqual([i for i, n in collections.Counter(ids).items() if n > 1], [])
        self.assertEqual(set(re.findall(r'\$\("(\w+)"\)', self.html)) - set(ids), set())

    def test_text_in_attributes_is_escaped(self):
        found = re.findall(r'(?:title|aria-label|alt|href|data-name)="\$\{([^}]*)', self.html)
        self.assertGreater(len(found), 5)
        self.assertEqual([x for x in found if not x.startswith("esc(") and x != "nm"], [])

    def test_full_screen_and_no_vertical_scrollbar(self):
        for rule in ("height: 100dvh", "scrollbar-width: none", "-ms-overflow-style: none", "::-webkit-scrollbar { display: none; }",
                     "env(safe-area-inset-top)", "env(safe-area-inset-bottom)", "viewport-fit=cover"):
            self.assertIn(rule, self.html)
        with open(os.path.join(APP, "manifest.webmanifest"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["display"], "standalone")

    def test_both_themes_set_every_colour(self):
        night = set(re.findall(r"(--[\w-]+):", re.search(r":root \{(.*?)\n\}", self.html, re.S)[1])) - {"--sans", "--mono"}
        day = set(re.findall(r"(--[\w-]+):", re.search(r':root\[data-theme="day"\] \{(.*?)\n\}', self.html, re.S)[1]))
        self.assertEqual(night, day)
        self.assertEqual(set(re.findall(r"var\((--[\w-]+)\)", self.html)) - night, {"--sans", "--mono"})

    def test_export_knows_the_servers_messages(self):
        """The export only repeats messages on its own list. One that is reworded here would turn into "Other error" there."""
        with open(os.path.join(APP, "index.html"), encoding="utf-8") as f:
            page = f.read()
        safe = json.loads("[" + ",".join(re.findall(r'"[^"]*"', "".join(re.findall(r"const SAFE_\w+ = \[([^\]]*)\]", page)))) + "]")
        with open(os.path.join(APP, "live_flows.py"), encoding="utf-8") as f:
            server = f.read()
        for text in safe:
            self.assertIn(f'"{text}"', server)
        errors = re.findall(r'(?:error=|"error"\] = |return None, |UN\w+ = |\d{3}: )"([^"]{12,})"', server)
        self.assertGreater(len(errors), 8)
        sections = re.findall(r'section\("([^"]+)"', server) + re.findall(r'part\("\w+", \d+, "([^"]+)"', server)
        self.assertEqual(len(sections), 8)
        for text in errors + sections:
            self.assertIn(text, safe)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_page_script(self):
        harness = os.path.join(ROOT, "tests", "page_harness.js")
        out = subprocess.run(["node", harness, os.path.join(APP, "index.html")], capture_output=True, text=True, encoding="utf-8", timeout=60,
                             env={**os.environ, "TZ": "America/New_York"})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
