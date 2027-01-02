# Docker smoke test

What the automated tests can't check, because they run without Docker. Use a test machine or a copy of your setup, and go through it before
calling a release tested. The names below are the defaults from `compose.yaml` and `.env.example`.

## Before the release: build and scan

A push to `main`, and a manual run of the workflow from any branch, builds both platforms into one file. That file is scanned, and each platform in it is tested and
started on a machine of its own kind. A release publishes the same file, and only after all of that passed.

- [ ] In the run under Actions, `image`, `smoke (amd64, …)` and `smoke (arm64, …)` are green. The summary shows one scan report and two lines that
      start with "Passed", with the same platform digests as in the report.

To do the same by hand you need Linux with Docker, Skopeo, Python and [Grype](https://github.com/anchore/grype/releases/tag/v0.124.0). In a copy of the repo:

```bash
docker buildx create --name flows --driver docker-container
docker run --privileged --rm tonistiigi/binfmt --install all   # only to build or start the platform this machine isn't
mkdir layout record
docker buildx build --builder flows --no-cache --platform linux/amd64,linux/arm64 -o type=oci,dest=image.tar .
tar -xf image.tar -C layout
python3 scripts/release.py split layout scan | tee digest.txt
for p in amd64 arm64; do grype oci-dir:scan/$p -q -o json=record/grype-$p.json -o table=record/grype-$p.txt; done
python3 scripts/release.py report layout record
DIGEST=$(sed -n 's/^digest=//p' digest.txt)
for p in amd64 arm64; do bash scripts/smoke.sh layout "$DIGEST" $p . || break; done
docker buildx rm flows
```

- [ ] The report says "passed" for both platforms and shows the image digests. Look at the problems without a fix: does one matter here?
- [ ] `smoke.sh` ends with "Passed" for both platforms. It copies the file into a registry that exists only for that run and starts each platform by its digest. It checks:
  - the tests pass with the image's Python and the program inside the image. The ones that need Node or `openssl` are skipped there and run in the `test` job
  - locked down as in `compose.yaml`, the demo starts, becomes healthy and opens its page
  - the running program is `python /app/live_flows.py` as user and group 65534, can write to `/data` and can't write to `/app`
  - it stops by itself when asked to
- [ ] If only the platform this machine isn't fails, and with a timeout, emulation is the likely reason. The workflow uses a real arm64 machine, so its result counts.

## Before the release: update from 0.5.0 and back

The workflow does this too, in `upgrade (amd64, …)` and `upgrade (arm64, …)`, with the file it just scanned. A release is only published after it passed.
By hand, on Linux with Docker, Compose 2.24.4 or newer, Skopeo and Python 3.12 or newer, in a clone of the repo with its history:

```bash
RUN=RUN_ID   # a build-only run, from the address of its page under Actions. GitHub keeps its image for a day, so save it in time
gh run download $RUN -R pbalazs123/aiostreams-live-flows -n image -D check/image
gh run download $RUN -R pbalazs123/aiostreams-live-flows -n scan-record -D check/scan-record
python3 scripts/upgrade.py check/image/image.tar check/scan-record/result.json
```

- [ ] No line starts with "FAILED", and the last one starts with "Passed". This is what it does:
  - it checks the file against the scan record, and starts 0.5.0 and the candidate by the digest of their platform, each with the `compose.yaml` of its own commit. A test-only
    override sets the image, the container name and a free port on `127.0.0.1`
  - 0.5.0 reads three days of traffic from a mock AIOStreams and saves them. Then the mock forgets those days, so later they can only come from the volume
  - after the update the candidate is healthy, answers 401 without the password and works with it, and has the three days plus a new one
  - back on 0.5.0 all four days are there, on the same volume

It makes its own Compose project, network, volume, registry and passwords, with names no other run has, and removes exactly those at the end, also when it
fails. The downloaded images stay. It doesn't touch a Live Flows that runs on the same machine, and doesn't use its settings. If it fails, it shows the container states and logs without the
passwords.

## False alarms of the scan

A false alarm goes into a `.grype.yaml` in the repo, with the reason. The report names everything that is ignored there:

```yaml
ignore:
  - vulnerability: CVE-0000-00000   # why it doesn't matter here
```

## After the release: the published image

Compare with the run of the tag, not with an earlier one: it builds a fresh image, which has digests of its own. They are on that run's page under Actions, and in `result.json` in its `scan-record` file. Both are deleted after 90 days, so copy them to the
table below. Fill in the values of this release:

```bash
IMAGE=ghcr.io/pbalazs123/aiostreams-live-flows
VERSION=0.6.0
gh run download RUN_ID -R pbalazs123/aiostreams-live-flows -n scan-record -D record
docker buildx imagetools inspect $IMAGE:$VERSION
docker buildx imagetools inspect $IMAGE:latest
```

- [ ] The `publish` job was green. Its summary says what it published, and why if `latest` stayed as it is.
- [ ] If it failed halfway, use "Re-run failed jobs" within a day: it keeps the build, skips a numbered image that is already out and finishes `latest`. "Re-run all
      jobs" builds again, and stops because a numbered image is never replaced. Later than that, a manual run from `main` rebuilds the newest release as `latest`.
- [ ] `Digest` at the top is `digest` in `result.json`, for the version and for `latest`. The two platforms have the digests from their scans.
- [ ] The published image passes the same checks, this time downloaded from the registry:

  ```bash
  DIGEST=sha256:...   # "digest" in result.json
  git checkout v$VERSION && rm -rf published
  skopeo copy --all --preserve-digests docker://$IMAGE:$VERSION oci:published
  for p in amd64 arm64; do bash scripts/smoke.sh published "$DIGEST" $p . || break; done
  ```

- [ ] A new scan of the published images finds nothing new that is serious:
      `for p in amd64 arm64; do grype registry:$IMAGE@$DIGEST --platform linux/$p; done`

| Image | All platforms | amd64 | arm64 | Scan |
|---|---|---|---|---|
| 0.5.0 | `sha256:e614b7e27c8ae3b1247f27753d8e453dabed3e346927fc52cbab670c01cfbe1f` | `sha256:fc7c0286c9bc7985e197618475ba04c331f29307e7afe41da60f079ef74a95de` | `sha256:4148ac671fa0a29a7835f31c9cdce411b3fa2e5ee14ba84b227876bb38c08f80` | 2 January 2027, Grype 0.124.0, same result on both: 18 high, 6 of them without a fix yet. The rest are fixed by Alpine updates 0.5.0 doesn't have |
| 0.6.0 | `sha256:964f261cf4f8cc0fe855d34eb7def2a38c74c01d1c2590a3d0102ebe6ee5da3a` | `sha256:8f069358c27020ebcfc2e6b98f3413c5278686491719fd9a5af6bfbb0d490539` | `sha256:462b67ef937cd86b41486467b54132d9620836cca3b60708bbf6373928a22667` | 2 January 2027, Grype 0.124.0, [run 53305600770](https://github.com/pbalazs123/aiostreams-live-flows/actions/runs/53305600770), same result on both: 6 high, all without a fix yet |

## The way back: 0.5.0

- [ ] The image can still be downloaded for both platforms, without logging in, and is the one in the table:

  ```bash
  docker logout ghcr.io
  docker buildx imagetools inspect $IMAGE:0.5.0
  for p in amd64 arm64; do docker pull --platform linux/$p $IMAGE:0.5.0 && docker rmi $IMAGE:0.5.0; done
  ```

Last checked on 2 January 2027 without Docker: every part of both platforms was downloaded from the registry and matched its digest. The amd64
and arm64 images were also started, in the update test of run 53303201915 below.

## State of 0.6.0

The build, the scan, `smoke.sh` and `upgrade.py` on both platforms run on GitHub for every push to `main`. Before tagging, look at the run of exactly that commit.

- [x] The first update from 0.5.0 and back with real Docker and Compose: passed on amd64 and arm64 on 2 January 2027, in
      [run 53303201915](https://github.com/pbalazs123/aiostreams-live-flows/actions/runs/53303201915) of commit `d075277c93cf22d5f1e4be573b6c2920b9a4dbc0`. Same volume and daily totals throughout
- [x] The first `publish` run: passed on 2 January 2027, in [run 53305600770](https://github.com/pbalazs123/aiostreams-live-flows/actions/runs/53305600770) of the tag `v0.6.0`. Skopeo copied the file with its digests unchanged
- [x] The digests of the published 0.6.0 and `latest` are the ones in the scan record of that run, for the index and both platforms. Read from GHCR without logging in, on
      2 January 2027
- [ ] The published image, downloaded from GHCR and started on both platforms, as in "After the release". The same digests were started before publishing, from the built file
- [ ] 0.6.0 with a real AIOStreams on a real server. Until now it only ran with a mock
- [ ] The queue between two `publish` runs. The decision about `latest` is covered by the tests, the waiting is GitHub's

## Start and update

- [ ] `docker compose config` names the missing setting when `AIOSTREAMS_URL`, `AIOSTREAMS_USER`, `AIOSTREAMS_PASSWORD` or `FLOWS_PASSWORD` is empty.
- [ ] `docker compose ps` shows the container as healthy, and <http://127.0.0.1:8300> asks for the password.
- [ ] From another device, port 8300 can't be opened.
- [ ] Updating your own 0.5.0 with the steps in the README also keeps the chart of the last 15 minutes.
- [ ] With `FLOWS_HIDE_VIEWERS=1`, the log reports no files that couldn't be cleaned.

## Which address arrives

The limit on wrong passwords counts by the address a connection arrives from. That depends on Docker's setup, the published port and the proxy, so
look instead of assuming. This starts a small web server on the same network that prints that address at the start of every line:

```bash
docker run --rm --network aiostreams_default -p 127.0.0.1:8301:8300 python:3.13-alpine python -u -m http.server -d /tmp 8300
```

- [ ] On the machine itself, open <http://127.0.0.1:8301>. Note the address.
- [ ] Through an SSH tunnel to port 8301, if you use one. Note the address.
- [ ] Through the reverse proxy, if you use one: point it at port 8301 for a moment and open it from two devices. Note the addresses. If both are the
      same, these visitors share one limit.
- [ ] If the proxy's address is also the address of other connections, such as Docker's gateway, `FLOWS_TRUSTED_PROXIES` also trusts those. Only set it
      when nothing else can reach the port.
- [ ] With Live Flows itself: enter 20 wrong passwords from one device. That one gets "Too many wrong passwords". Check whether a second device
      can still log in, and that this fits the addresses above.

Stop the small server with Ctrl+C and point the proxy back at port 8300.

## Under load

- [ ] `/health` answers and the container stays healthy with 20 tabs open.
- [ ] `docker compose stop` ends within a few seconds while tabs are open, and the chart is still there after `docker compose start`.
