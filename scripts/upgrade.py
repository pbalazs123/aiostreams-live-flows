#!/usr/bin/env python3
"""Updates a real 0.5.0 installation to a built image and goes back, with Docker Compose and the same volume: upgrade.py IMAGE_TAR RESULT_JSON [amd64|arm64]

IMAGE_TAR is the file the workflow scans and publishes, RESULT_JSON the scan's record of it. Both images are started by the digest of their platform, with
the compose.yaml of their own commit. AIOStreams is a mock with made-up data. Before each change of version the mock stops reporting the days from before,
so afterwards they can only come from the volume.

Everything gets a name that only this run has, and only that is removed at the end, also after a failure. Downloaded images stay.
Needs Linux with Docker, Compose 2.24.4 or newer, Skopeo, Git with the repo's history, and Python 3.12 or newer. Standard library only."""
import base64
import http.client
import json
import os
import secrets
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

import release

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = "ghcr.io/pbalazs123/aiostreams-live-flows"
# 0.5.0, from the table in docs/docker-smoke-test.md, and the commit its tag points at.
OLD_COMMIT = "b2dd053e04071e66aee657a810daa895045ea790"
OLD_DIGESTS = {
    "amd64": "sha256:fc7c0286c9bc7985e197618475ba04c331f29307e7afe41da60f079ef74a95de",
    "arm64": "sha256:4148ac671fa0a29a7835f31c9cdce411b3fa2e5ee14ba84b227876bb38c08f80",
}
REGISTRY = "registry:3@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586"
DAY = 86400_000
HEALTHY_IN = 150   # seconds
SAVED_IN = 90      # it saves every 30 s
# Settings of the person running this must not get in: Compose prefers them to .env.
NOT_PASSED_ON = ("AIOSTREAMS_", "FLOWS_", "TORBOX_", "COMPOSE_", "MOCK_")


class Failed(Exception):
    pass


def unpack(archive, record, platform, folder):
    """Checks every part of both platforms against the scan record. Returns (layout, digest of the image, digest of the platform, commit it was built from)."""
    layout = os.path.join(folder, "layout")
    with tarfile.open(archive) as tar:
        tar.extractall(layout, filter="data")
    scan = release.read(record)
    if scan.get("passed") is not True:
        raise Failed("The scan record doesn't say that the scan passed")
    _, found = release.platforms(layout, scan["digest"])
    config = {}
    for name, entry in found.items():
        if entry["digest"] != scan["platforms"][name]["digest"]:
            raise Failed(f"The {name} image isn't the one in the scan record")
        manifest = release.read(release.blob(layout, entry["digest"]))
        for part in manifest["layers"]:
            release.blob(layout, part["digest"])
        config[name] = release.read(release.blob(layout, manifest["config"]["digest"]))
    return layout, scan["digest"], found[platform]["digest"], (config[platform]["config"].get("Labels") or {}).get("org.opencontainers.image.revision") or ""


class Upgrade:
    def __init__(self, folder, platform, name=None):
        self.folder, self.platform = folder, platform
        self.name = name or "flows-upgrade-" + secrets.token_hex(5)
        self.app, self.mock, self.registry = (f"{self.name}-{part}" for part in ("app", "mock", "registry"))
        self.network, self.volume = self.name + "-net", self.name + "_live-flows-data"
        self.aio_user, self.aio_password, self.page_password = "test-" + secrets.token_hex(4), secrets.token_hex(16), secrets.token_hex(16)
        self.login = base64.b64encode(f"test:{self.page_password}".encode()).decode()
        self.started = False
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(NOT_PASSED_ON)}
        today = int(time.time() * 1000) // DAY * DAY
        self.first = [[today - ago * DAY, size] for ago, size in ((6, 6_000_000_006), (5, 5_000_000_005), (4, 4_000_000_004))]
        self.second = [[today - 3 * DAY, 3_000_000_003]]

    def clean(self, text):
        for secret in (self.aio_user, self.aio_password, self.page_password, self.login):
            text = text.replace(secret, "***")
        return text

    def say(self, text):
        print(self.clean(text), flush=True)

    def run(self, *command, **more):
        """The output of a command. What it was asked and what it said are shown if it fails."""
        try:
            out = subprocess.run(command, env={**self.env, **more.pop("env", {})}, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300, **more)
        except subprocess.TimeoutExpired:
            raise Failed("No end after 300 s: " + " ".join(command)) from None
        if out.returncode:
            raise Failed(f"Exit code {out.returncode}: {' '.join(command)}\n{out.stderr.strip()[-3000:]}")
        return out.stdout.strip()

    def docker(self, *args, **more):
        return self.run("docker", *args, **more)

    def compose(self, *args):
        """In a folder with this installation's own compose.yaml and .env, plus the override."""
        folder = os.path.join(self.folder, "installation")
        return self.docker("compose", "--project-name", self.name, "--project-directory", folder, "--env-file", os.path.join(folder, ".env"),
                           "-f", os.path.join(folder, "compose.yaml"), "-f", os.path.join(folder, "test.yaml"), *args)

    def wait(self, what, seconds, check):
        """Until check() gives something. Not being able to connect yet is part of starting."""
        end, last = time.monotonic() + seconds, None
        while time.monotonic() < end:
            try:
                found = check()
                if found:
                    return found
            except (OSError, ValueError, http.client.HTTPException) as e:
                last = e
            time.sleep(1)
        raise Failed(f"Not within {seconds} s: {what}" + (f" ({type(last).__name__})" if last else ""))

    # The parts around it

    def start_registry(self, layout, digest):
        self.docker("run", "-d", "--name", self.registry, "-p", "127.0.0.1::5000", REGISTRY)
        address = self.docker("port", self.registry, "5000/tcp").splitlines()[0]
        self.wait("the temporary registry answers", 60, lambda: self.fetch(f"http://{address}/v2/")[0] == 200)
        self.run("skopeo", "copy", "--all", "--preserve-digests", "--dest-tls-verify=false", "oci:" + layout, f"docker://{address}/flows:candidate")
        return f"{address}/flows@{digest}"

    def start_mock(self, days):
        """A new one each time, which knows only these days. It runs on 0.5.0's image, because that has Python and is here anyway."""
        if self.exists("container", self.mock):
            self.docker("rm", "-f", "-v", self.mock)
        self.docker("run", "-d", "--name", self.mock, "--network", self.network, "--network-alias", "mock-aiostreams", "--platform", "linux/" + self.platform,
                    "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "-v", os.path.join(self.folder, "mock.py") + ":/mock.py:ro",
                    "-e", "MOCK_USER", "-e", "MOCK_PASSWORD", "-e", "MOCK_DAYS", self.old_image, "python", "-u", "/mock.py",
                    env={"MOCK_USER": self.aio_user, "MOCK_PASSWORD": self.aio_password, "MOCK_DAYS": json.dumps(days)})

        def answers():
            try:
                return self.docker("exec", self.mock, "python", "-c", "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:3000/api/v1/status', timeout=3).status)") == "200"
            except Failed:
                return False
        self.wait("the mock AIOStreams answers", 30, answers)

    def no_writes(self):
        """Live Flows only logs in and reads."""
        unexpected = [line for line in self.docker("logs", self.mock).splitlines() if line.startswith("UNEXPECTED")]
        if unexpected:
            raise Failed("Live Flows asked AIOStreams for something else: " + "; ".join(unexpected[:5]))

    def exists(self, kind, name):
        """Exactly this name. The filter also finds names that only contain it."""
        listing = {"container": ("ps", "-a", "--format", "{{.Names}}"), "volume": ("volume", "ls", "--format", "{{.Name}}"), "network": ("network", "ls", "--format", "{{.Name}}")}[kind]
        return name in self.docker(*listing, "--filter", "name=" + name).splitlines()

    # One installation

    def install(self, commit, image, settings):
        """The files of one version, as a person has them after following the README. Checks that Compose will only touch what belongs to this run."""
        folder = os.path.join(self.folder, "installation")
        os.makedirs(folder, exist_ok=True)
        files = {
            "compose.yaml": self.run("git", "-C", HERE, "show", commit + ":compose.yaml") + "\n",
            ".env": "".join(f"{k}={v}\n" for k, v in {"AIOSTREAMS_URL": "http://mock-aiostreams:3000", "AIOSTREAMS_NETWORK": self.network, "AIOSTREAMS_USER": self.aio_user,
                                                       "AIOSTREAMS_PASSWORD": self.aio_password, "FLOWS_PASSWORD": self.page_password, **settings}.items()),
            "test.yaml": f'services:\n  live-flows:\n    image: "{image}"\n    platform: linux/{self.platform}\n    container_name: {self.app}\n    ports: !override ["127.0.0.1::8300"]\n',
        }
        for name, content in files.items():
            with open(os.path.join(folder, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(content)
        self.compose("config", "--quiet")
        config = json.loads(self.compose("config", "--format", "json"))
        service = config["services"]["live-flows"]
        ports = [(p.get("host_ip"), p.get("published") or "") for p in service["ports"]]
        found = (list(config["services"]), service["image"], service["container_name"], [v["source"] for v in service["volumes"]], config["volumes"]["live-flows-data"]["name"],
                 [n["name"] for n in config["networks"].values()])
        wanted = (["live-flows"], image, self.app, ["live-flows-data"], self.volume, [self.network])
        if found != wanted or ports not in ([("127.0.0.1", "")], [("127.0.0.1", "0")]):
            raise Failed(f"Compose would use {found} on {ports}, not {wanted}")

    def start(self, image):
        self.compose("pull", "--quiet")
        self.compose("up", "-d")

        def healthy():
            state = self.docker("inspect", "-f", "{{.State.Status}} {{.State.Health.Status}} {{.RestartCount}}", self.app).split()
            if state[0] != "running" or state[1] == "unhealthy" or state[2] != "0":
                raise Failed("The container is " + " ".join(state[:2]) + f", restarted {state[2]} times")
            return state[1] == "healthy"
        self.wait("the container is healthy", HEALTHY_IN, healthy)
        digests = json.loads(self.docker("image", "inspect", "-f", "{{json .RepoDigests}}", self.docker("inspect", "-f", "{{.Image}}", self.app)))
        if image not in digests:
            raise Failed(f"It runs {digests}, not {image}")
        mounts = json.loads(self.docker("inspect", "-f", "{{json .Mounts}}", self.app))
        if [(m.get("Name"), m.get("Destination")) for m in mounts] != [(self.volume, "/data")]:
            raise Failed("The container doesn't use the test's volume at /data")
        self.address = "http://" + self.docker("port", self.app, "8300/tcp").splitlines()[0]

    def fetch(self, url, login=None):
        request = urllib.request.Request(url, headers={"Authorization": "Basic " + login} if login else {})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, b""

    def api(self, path):
        status, body = self.fetch(self.address + path, self.login)
        if status != 200:
            raise Failed(f"{path} answered {status} with the password")
        return json.loads(body)

    def check_password(self):
        wrong = base64.b64encode(b"test:wrong").decode()
        for path in ("/", "/api/state", "/api/daily"):
            for what, login in (("without a password", None), ("with a wrong password", wrong)):
                status, _ = self.fetch(self.address + path, login)
                if status != 401:
                    raise Failed(f"{path} answered {status} {what}, not 401")

    def figures(self):
        """(daily totals, their split by source), as the page gets them."""
        found = self.api("/api/daily")
        return [list(d) for d in found["days"]], {day: by for day, by in found["split"].items() if by}

    def expect(self, days):
        """The feed works, and exactly these days are there: in the API and in the file on the volume."""
        wanted = (sorted(days), {str(start): {"Debrid": size} for start, size in days})
        self.wait("Live Flows reads the mock AIOStreams", 60, lambda: (self.api("/api/state").get("viewers") or {}).get("ok"))
        seen = []

        def same():
            seen[:] = [self.figures()]
            return seen[0] == wanted
        try:
            self.wait("the daily totals", 30, same)
        except Failed as e:
            raise Failed(f"{e}. Expected {wanted}, found {seen[0] if seen else 'nothing'}") from None

        def saved():
            try:
                file = json.loads(self.docker("exec", self.app, "python", "-c", "print(open('/data/state.json').read())"))
            except Failed:
                return False  # the first save is still to come
            return [list(d) for d in file["daily"]] == wanted[0] and {k: v for k, v in file["split"].items() if v} == wanted[1]
        self.wait("the daily totals are saved on the volume", SAVED_IN, saved)
        return wanted

    def replace(self, days):
        """Stops this version, and the mock forgets everything but these days."""
        self.no_writes()
        self.compose("stop")
        self.start_mock(days)

    # The whole test

    def test(self, layout, digest, commit):
        self.old_image = f"{IMAGE}@{OLD_DIGESTS[self.platform]}"
        with open(os.path.join(HERE, "mock_aiostreams.py"), encoding="utf-8") as f, open(os.path.join(self.folder, "mock.py"), "w", encoding="utf-8") as to:
            to.write(f.read())
        os.chmod(os.path.join(self.folder, "mock.py"), 0o644)  # its container runs as another user
        for kind, name in self.everything():
            if self.exists(kind, name):
                raise Failed(f"There is a {kind} {name} already")
        self.started = True
        self.docker("network", "create", self.network)
        candidate = self.start_registry(layout, digest)
        self.docker("pull", "--quiet", "--platform", "linux/" + self.platform, self.old_image)
        self.say(f"PASS  0.5.0 and the candidate can be pulled by digest\n      0.5.0     {OLD_DIGESTS[self.platform]}\n      candidate {digest}")

        self.start_mock(self.first)
        self.install(OLD_COMMIT, self.old_image, {})
        self.start(self.old_image)
        self.check_password()
        days, _ = self.expect(self.first)
        created = self.docker("volume", "inspect", "-f", "{{.CreatedAt}}", self.volume)
        self.say("PASS  0.5.0 is healthy and saved the test data on the volume")
        self.show(days)

        self.replace(self.second)
        # The lines the README tells to add.
        self.install(commit, candidate, {"FLOWS_VERSION": "0.6.0", "AIOSTREAMS_ALLOW_HTTP": "1"})
        self.say(f"PASS  Compose accepts the candidate's compose.yaml, of commit {commit[:7]}")
        self.start(candidate)
        self.say("PASS  The candidate is healthy")
        self.check_password()
        self.say("PASS  The page and the private API answer 401 without the password and with a wrong one")
        days, _ = self.expect(self.first + self.second)
        self.say("PASS  The API works with the password. The days of 0.5.0 are unchanged, and a new day was added")
        self.show(days)

        self.replace([])
        self.install(OLD_COMMIT, self.old_image, {})
        self.start(self.old_image)
        self.check_password()
        days, _ = self.expect(self.first + self.second)
        if self.docker("volume", "inspect", "-f", "{{.CreatedAt}}", self.volume) != created:
            raise Failed("The volume isn't the one from the start")
        self.no_writes()
        self.say("PASS  Back on 0.5.0: healthy, the same volume, and all days are unchanged")
        self.show(days)

    def show(self, days):
        for start, size in days:
            self.say(f"      {time.strftime('%Y-%m-%d', time.gmtime(start / 1000))}  {size} bytes")

    def diagnose(self):
        """What happened, without the configuration: that has the passwords."""
        for what, command in (
                ("Containers", ("ps", "-a", "--filter", "name=" + self.name, "--format", "{{.Names}}: {{.Status}}")),
                ("Health checks", ("inspect", "-f", "{{range .State.Health.Log}}{{.ExitCode}} {{.Output}}{{end}}", self.app)),
                ("Log of Live Flows", ("logs", "--tail", "60", self.app)), ("Log of the mock", ("logs", "--tail", "30", self.mock)), ("Log of the registry", ("logs", "--tail", "15", self.registry))):
            try:
                out = subprocess.run(["docker", *command], env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=30).stdout
            except (OSError, subprocess.TimeoutExpired) as e:
                out = type(e).__name__
            self.say(f"--- {what}\n{out.strip()}")

    def everything(self):
        return [("container", self.app), ("container", self.mock), ("container", self.registry), ("volume", self.volume), ("network", self.network)]

    def remove(self):
        """Only by the full names of this run. Returns what is left."""
        left = []
        for kind, name in self.everything():
            try:
                if self.exists(kind, name):
                    self.docker(*{"container": ("rm", "-f", "-v"), "volume": ("volume", "rm"), "network": ("network", "rm")}[kind], name)
            except (Failed, OSError) as e:
                left.append(f"{kind} {name}: {e}")
        return left


def main(args):
    if len(args) not in (2, 3):
        sys.exit(__doc__)
    for number in (signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)):
        signal.signal(number, lambda *_: sys.exit("Stopped"))  # still cleans up
    good = False
    with tempfile.TemporaryDirectory(prefix="flows-upgrade-") as folder:
        run = None
        try:
            platform = args[2] if len(args) == 3 else subprocess.run(["docker", "version", "-f", "{{.Server.Arch}}"], capture_output=True, text=True, check=True).stdout.strip()
            if platform not in release.PLATFORMS:
                raise Failed(f"There is no image for {platform}")
            layout, whole, digest, commit = unpack(args[0], args[1], platform, folder)
            run = Upgrade(folder, platform)
            run.say(f"PASS  The archive matches its scan record\n      all platforms {whole}\n      linux/{platform}   {digest}")
            run.test(layout, digest, commit)
            good = True
        except (Failed, OSError, subprocess.CalledProcessError, http.client.HTTPException, KeyError, IndexError, TypeError, ValueError) as e:
            message = f"FAILED  {type(e).__name__ + ': ' if not isinstance(e, Failed) else ''}{e}"
            print(run.clean(message) if run else message, flush=True)
            if run and run.started:
                run.diagnose()
        finally:
            for number in (signal.SIGINT, signal.SIGTERM):
                signal.signal(number, signal.SIG_IGN)  # a second one would leave things behind
            if run and run.started:
                left = run.remove()
                run.say("FAILED  Not removed:\n" + "\n".join(left) if left else "PASS  Everything this test made is removed")
                good = good and not left
    if not good:
        sys.exit(1)
    print(f"Passed linux/{platform} `{digest}`: update from 0.5.0 and back, with the same volume", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
