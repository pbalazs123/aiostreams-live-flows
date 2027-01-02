"""Runs the real code against a fake AIOStreams. Run with: python -m unittest discover tests"""
import base64
import collections
import html.parser
import http.client
import http.server
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import live_flows as lf  # noqa: E402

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
        lf.DEMO, lf.HIDE, lf.PAGE_PASSWORD, lf.SOURCE_NAMES = False, False, "", {}
        self.data = tempfile.TemporaryDirectory()
        self.addCleanup(self.data.cleanup)
        lf.DATA_FILE = os.path.join(self.data.name, "state.json")
        lf._save_failed["said"] = False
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

    def get(self, path, password=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.page.server_address[1]}{path}")
        if password is not None:
            req.add_header("Authorization", "Basic " + base64.b64encode(b"any:" + password.encode()).decode())
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers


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
            self.assertEqual(self.get(path)[0], 401, path)
            self.assertEqual(self.get(path, "wrong")[0], 401, path)
            self.assertEqual(self.get(path, "open sesame")[0], 200, path)
        self.assertEqual(self.get("/health")[0], 200)
        self.assertEqual(self.get("/manifest.webmanifest")[0], 200)
        self.assertEqual(self.get(lf.ICONS[0])[0], 200)
        self.assertIn("Basic", self.get("/")[2]["WWW-Authenticate"])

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
                "/api/torrents/mylist": TORRENTS + [TAB_TORRENT] if "bypass_cache" in self.path else TORRENTS,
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


class TorBoxTab(TorBoxBase):
    """The tab: names, plan and queue to read; TorBox's controls only behind FLOWS_PASSWORD and a custom header."""

    def setUp(self):
        super().setUp()
        self.page = lf.Server(("127.0.0.1", 0), lf.Handler)
        threading.Thread(target=self.page.serve_forever, daemon=True).start()
        self.addCleanup(self.page.server_close)
        self.addCleanup(self.page.shutdown)

    def call(self, path, body=None, password=None, header=True):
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
        self.assertTrue(s["enabled"])
        self.assertFalse(s["controls"])
        self.assertIn("Shown.Film.2020.1080p", [t["name"] for t in s["torrents"]])
        self.assertEqual(s["account"]["plan"], "Pro")
        self.assertEqual(s["queued"][0]["name"], "Waiting.Film")
        text = json.dumps(s)
        for secret in ("TB-SECRET-KEY", "SECRET-EMAIL"):
            self.assertNotIn(secret, text)
        self.assertTrue(all(m == "GET" for m, _p, _a in FakeTorBox.seen))

    def test_without_a_page_password_the_buttons_do_nothing(self):
        code, body = self.call("/api/torbox/action", {"op": "delete", "id": 7, "name": "x"})
        self.assertEqual(code, 403)
        self.assertIn("FLOWS_PASSWORD", body["error"])
        self.assertEqual(self.call("/api/torbox/link?t=7&f=0")[0], 403)
        self.assertFalse([s for s in FakeTorBox.seen if s[0] != "GET"])

    def test_buttons_need_the_password_and_the_header(self):
        lf.PAGE_PASSWORD = "pw2"
        self.addCleanup(setattr, lf, "PAGE_PASSWORD", "")
        self.assertEqual(self.call("/api/torbox/action", {"op": "delete", "id": 7})[0], 401)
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
                     {"op": "rename", "id": 7, "new_name": "New.Name", "tags": ["keep"]}, {"op": "add", "magnet": "magnet:?xt=urn:btih:" + "c" * 40}):
            self.assertEqual(self.call("/api/torbox/action", body, "pw2")[0], 200, body)
        sent = b"".join(FakeTorBox.bodies)
        self.assertNotIn(b'"all"', sent)
        self.assertIn(b'"tags": ["keep"]', sent)
        writes = {p for m, p, _a in FakeTorBox.seen if m != "GET"}
        self.assertTrue(writes <= {"/api" + w for w in lf.TORBOX_WRITES}, writes)
        for bad in ({"op": "stop_everything", "id": 7}, {"op": "rename", "id": 7, "new_name": ""}, {"op": "add", "magnet": "http://x"}, {"op": "delete", "id": "x"}):
            self.assertIn(self.call("/api/torbox/action", bad, "pw2")[0], (400, 502), bad)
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
            self.assertEqual(self.call("/api/torbox/link?t=7&f=0", password="pw2")[0], 502)

    def test_add_a_torrent_file(self):
        lf.PAGE_PASSWORD = "pw2"
        body = {"op": "add", "file": {"name": 'a"\r\nb.torrent', "data": base64.b64encode(b"d4:infoe").decode()}, "only_cached": True, "seed": 9}
        self.assertEqual(self.call("/api/torbox/action", body, "pw2")[0], 200)
        sent = FakeTorBox.bodies[-1]
        self.assertIn(b'filename="ab.torrent"', sent)
        self.assertIn(b"\r\n\r\nd4:infoe\r\n", sent)
        self.assertIn(b'name="add_only_if_cached"\r\n\r\ntrue', sent)
        self.assertIn(b'name="seed"\r\n\r\n1\r\n', sent)
        self.assertEqual(self.call("/api/torbox/action", {"op": "add", "file": {"name": "a", "data": "not base64!"}}, "pw2")[0], 400)

    def test_download_link(self):
        lf.PAGE_PASSWORD = "pw2"
        self.addCleanup(setattr, lf, "PAGE_PASSWORD", "")
        code, body = self.call("/api/torbox/link?t=7&f=zip", password="pw2")
        self.assertEqual((code, body["url"]), (200, "https://dl.example.org/file"))
        self.assertIn("zip_link=true", FakeTorBox.seen[-1][1])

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

    def test_warns_when_open_to_the_network(self):
        with unittest.mock.patch.dict(os.environ, {"FLOWS_IN_CONTAINER": ""}), unittest.mock.patch.object(lf, "BIND", "0.0.0.0"):
            self.assertTrue(lf.open_to_network())
            lf.PAGE_PASSWORD = "pw"
            self.assertFalse(lf.open_to_network())
            lf.PAGE_PASSWORD = ""
            os.environ["FLOWS_IN_CONTAINER"] = "1"
            self.assertFalse(lf.open_to_network())
            os.environ["FLOWS_IN_CONTAINER"] = ""
            for bind in ("127.0.0.1", "::1", "localhost"):
                lf.BIND = bind
                self.assertFalse(lf.open_to_network(), bind)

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


class Connections(PageBase):
    """Raw requests, for what urllib won't send."""

    def raw(self, head, wait=5):
        with socket.create_connection(self.page.server_address, timeout=wait) as c:
            c.sendall(head.encode())
            return c.makefile("rb").read().decode()

    def status(self, host, path="/api/state"):
        return int(self.raw(f"GET {path} HTTP/1.1\r\nHost: {host}\r\n\r\n").split()[1])

    def test_unknown_host_names_are_refused_without_a_password(self):
        for host in ("127.0.0.1:8300", "192.0.2.4", "[2001:db8::1]:8300", "localhost:8300"):
            self.assertEqual(self.status(host), 200, host)
        for host in ("evil.example.org", "evil.example.org:8300", "127.0.0.1.example.org", "localhost.example.org"):
            for path in ("/", "/api/state", "/api/daily", "/api/torbox/state"):
                self.assertEqual(self.status(host, path), 403, host)
        self.assertEqual(self.status("evil.example.org", "/health"), 200)
        lf.HOSTS = {"flows.example.org"}
        self.assertEqual(self.status("Flows.example.org:443"), 200)
        lf.HOSTS, lf.PAGE_PASSWORD = set(), "pw"
        self.assertEqual(self.status("evil.example.org"), 401)

    def test_idle_connections_are_closed(self):
        self.assertEqual(lf.Handler.timeout, 30)
        with unittest.mock.patch.object(lf.Handler, "timeout", 0.3):
            self.assertEqual(self.raw(""), "")

    def test_negative_length_is_refused(self):
        lf.PAGE_PASSWORD = "pw"
        auth = base64.b64encode(b"a:pw").decode()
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

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_page_script(self):
        harness = os.path.join(ROOT, "tests", "page_harness.js")
        out = subprocess.run(["node", harness, os.path.join(APP, "index.html")], capture_output=True, text=True, encoding="utf-8", timeout=60,
                             env={**os.environ, "TZ": "America/New_York"})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
