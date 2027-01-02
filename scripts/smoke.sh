#!/usr/bin/env bash
# Tests and starts one platform of a built image, before it is published: smoke.sh LAYOUT DIGEST PLATFORM SOURCE
# The image goes through a registry that only lives for this run, and is started by the digest of its platform. So this runs what was scanned
# and what gets published, not a rebuild. Needs Docker, Skopeo, curl and Python.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
layout=$1 whole=$2 platform=$3 source=$(cd "$4" && pwd)
case $platform in amd64) machine=x86_64 ;; arm64) machine=aarch64 ;; *) echo "Unknown platform $platform" >&2; exit 1 ;; esac
digest=$(python3 "$here/release.py" digest "$layout" "$whole" "$platform")
name=flows-smoke-$platform-$$

cleanup() {
  docker rm -f -v "$name" "$name-registry" >/dev/null 2>&1 || true
  docker volume rm "$name" >/dev/null 2>&1 || true
}
trap cleanup EXIT
fail() {
  echo "FAILED linux/$platform: $1" >&2
  docker logs --tail 50 "$name" >&2 || true
  exit 1
}
same() { [ "$2" = "$3" ] || fail "$1 is '$2', expected '$3'"; }

docker run -d --name "$name-registry" -p 127.0.0.1::5000 registry:3@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586 >/dev/null
registry=$(docker port "$name-registry" 5000/tcp | head -n 1)
curl -fsS --retry 20 --retry-delay 1 --retry-all-errors -o /dev/null "http://$registry/v2/"
skopeo copy --all --preserve-digests --dest-tls-verify=false "oci:$layout" "docker://$registry/flows:smoke"
image=$registry/flows@$digest
docker pull --quiet --platform "linux/$platform" "$image"
same "The platform" "$(docker image inspect -f '{{.Os}}/{{.Architecture}}' "$image")" "linux/$platform"
same "The user of the image" "$(docker image inspect -f '{{.Config.User}}' "$image")" 65534:65534

echo "== The tests, on the program inside the image"
docker run --rm --platform "linux/$platform" -v "$source:/src:ro" "$image" sh -c \
  'cp -r /src /tmp/t && rm -rf /tmp/t/app && ln -s /app /tmp/t/app && cd /tmp/t && python -X faulthandler -m unittest discover tests' || fail "the tests, exit code $? (139 is a crash of Python itself)"

echo "== The start, locked down as in compose.yaml"
docker run -d --name "$name" --platform "linux/$platform" --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  -v "$name:/data" -p 127.0.0.1::8300 -e FLOWS_DEMO=1 "$image" >/dev/null
health=starting
for _ in $(seq 45); do
  health=$(docker inspect -f '{{.State.Status}} {{.State.Health.Status}}' "$name")
  [ "$health" = "running starting" ] || break
  sleep 2
done
same "The state" "$health" "running healthy"
same "The machine" "$(docker exec "$name" uname -m)" "$machine"
same "The program" "$(docker exec "$name" cat /proc/1/cmdline | tr '\0' ' ')" "python /app/live_flows.py "
# The running process itself: real, effective, saved and file system IDs.
same "The running user" "$(docker exec "$name" grep -E '^(Uid|Gid):' /proc/1/status | tr -s '\t\n' '  ')" "Uid: 65534 65534 65534 65534 Gid: 65534 65534 65534 65534 "
docker exec "$name" sh -c 'touch /data/smoke && rm /data/smoke' || fail "can't write to /data"
if docker exec "$name" touch /app/smoke 2>/dev/null; then fail "can write to /app"; fi
page=$(curl -fsS "http://$(docker port "$name" 8300/tcp | head -n 1)/") || fail "the page doesn't open"
[[ $page == *"<title>"*"Live Flows"* ]] || fail "the page isn't Live Flows"
docker stop -t 10 "$name" >/dev/null
same "The exit code after a stop" "$(docker inspect -f '{{.State.ExitCode}}' "$name")" 0
echo "Passed linux/$platform \`$digest\`: tests, start, health, user, page and stop"
