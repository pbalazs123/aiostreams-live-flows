#!/usr/bin/env python3
"""The decisions of .github/workflows/image.yml, kept here so the tests can check them. Standard library only, runs on the build machine.

  plan                                    what to build, and whether it gets published
  split LAYOUT OUT                        check a built image and make one folder per platform for the scanner
  report LAYOUT RECORD                    compare the scans with the image, write the record, fail on a problem that has a fix
  digest LAYOUT DIGEST PLATFORM           the digest of one platform, after checking that it is the image with DIGEST
  publish LAYOUT DIGEST IMAGE VERSION NUMBERED
                                          copy it to the registry: the numbered image if NUMBERED is true, then latest unless that is newer
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

PLATFORMS = ("amd64", "arm64")
BLOCKING = ("High", "Critical")
MAIN = "refs/heads/main"


def newest(tags):
    """The newest vX.Y.Z. Anything else, such as v1.0.0-rc1, isn't a release."""
    found = [tuple(map(int, m.groups())) for t in tags if (m := re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", t))]
    return "v%d.%d.%d" % max(found) if found else None


def plan(event, ref, sha, tags):
    """(what to build, its version, whether that publishes the numbered image). Without a version nothing is published.
    Whether latest moves too is decided in publish(), because a newer release can be out by then."""
    if event == "push" and ref.startswith("refs/tags/") and newest([ref.removeprefix("refs/tags/")]):
        return sha, ref.removeprefix("refs/tags/v"), True
    # Started by hand it does the same as the monthly rebuild, and only from main. From any other branch or tag nothing is published.
    if event in ("schedule", "workflow_dispatch") and ref == MAIN:
        last = newest(tags)
        if not last:
            sys.exit("There is no release to rebuild")
        return "refs/tags/" + last, last[1:], False
    return sha, "", False


def blob(layout, digest):
    """The path of one part of the image, after checking that its content is what its name says."""
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        sys.exit("Unexpected digest " + repr(digest))
    path = os.path.join(layout, "blobs", "sha256", digest[7:])
    found = hashlib.sha256()
    with open(path, "rb") as f:
        while part := f.read(2**20):
            found.update(part)
    if found.hexdigest() != digest[7:]:
        sys.exit("Damaged image part " + digest)
    return path


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def platforms(layout, expected=None):
    """(digest of the whole image, {platform: its entry}). Exactly the platforms that are published, or it stops."""
    outer = read(os.path.join(layout, "index.json"))["manifests"]
    if len(outer) != 1:
        sys.exit(f"Expected one image, found {len(outer)}")
    if expected and outer[0]["digest"] != expected:
        sys.exit(f"This is {outer[0]['digest']}, not {expected}")
    found = {}
    for entry in read(blob(layout, outer[0]["digest"]))["manifests"]:
        where = entry.get("platform") or {}
        if entry.get("annotations", {}).get("vnd.docker.reference.type") == "attestation-manifest":
            continue
        if where.get("os") != "linux" or where.get("architecture") in found:
            sys.exit(f"Unexpected platform {where}")
        found[where.get("architecture")] = entry
    if sorted(found) != sorted(PLATFORMS):
        sys.exit(f"Expected {', '.join(PLATFORMS)}, found {', '.join(map(str, found))}")
    return outer[0]["digest"], found


def split(layout, out):
    """One folder per platform with the same manifest and the same parts, so its digest is the one that gets published."""
    digest, found = platforms(layout)
    for name, entry in found.items():
        parts = os.path.join(out, name, "blobs", "sha256")
        os.makedirs(parts)
        manifest = read(blob(layout, entry["digest"]))
        for part in [entry, manifest["config"], *manifest["layers"]]:
            shutil.copyfile(blob(layout, part["digest"]), os.path.join(parts, part["digest"][7:]))
        for file, content in (("oci-layout", {"imageLayoutVersion": "1.0.0"}), ("index.json", {"schemaVersion": 2, "manifests": [entry]})):
            with open(os.path.join(out, name, file), "w", encoding="utf-8") as f:
                json.dump(content, f)
    return digest


def has_fix(match):
    """Whether a rebuild or a newer base image of the same Python version would fix it."""
    fix, artifact = match["vulnerability"].get("fix") or {}, match["artifact"]
    if fix.get("state") != "fixed":
        return False
    if artifact["name"] == "python" and artifact["type"] == "binary":
        line = ".".join(artifact["version"].split(".")[:2])
        return any(".".join(v.split(".")[:2]) == line for v in re.findall(r"\d+\.\d+[\w.]*", " ".join(fix.get("versions") or [])))
    return True


def check(name, entry, scan):
    """What one scan found. Stops when the scan is of another image or found no packages to compare."""
    target = scan["source"]["target"]
    if target.get("manifestDigest") != entry["digest"]:
        sys.exit(f"The {name} scan is of {target.get('manifestDigest')}, not of {entry['digest']}")
    if (scan.get("distro") or {}).get("name") != "alpine":
        sys.exit(f"The {name} scan didn't recognise the system in the image")
    counts, serious = {}, {}
    for m in scan["matches"]:
        severity = m["vulnerability"]["severity"]
        counts[severity] = counts.get(severity, 0) + 1
        if severity in BLOCKING:
            key = (m["vulnerability"]["id"], severity, has_fix(m))
            serious.setdefault(key, set()).add(f"{m['artifact']['name']} {m['artifact']['version']}")
    return {
        "digest": entry["digest"], "scanner": f"{scan['descriptor']['name']} {scan['descriptor']['version']}",
        "database": scan["descriptor"]["db"]["status"]["built"], "counts": counts,
        "ignored": sorted({m["vulnerability"]["id"] for m in scan.get("ignoredMatches") or []}),
        "serious": [{"id": i, "severity": s, "has_fix": fix, "packages": sorted(p)} for (i, s, fix), p in sorted(serious.items())],
    }


def report(layout, record):
    """Writes result.json and result.md next to the scans. True when nothing serious has a fix."""
    digest, found = platforms(layout)
    images = {name: check(name, found[name], read(os.path.join(record, f"grype-{name}.json"))) for name in PLATFORMS}
    good = not any(s["has_fix"] for i in images.values() for s in i["serious"])
    lines = [f"## Image scan: {'passed' if good else 'FAILED'}", "", f"Image for all platforms: `{digest}`", ""]
    for name, i in images.items():
        counts = ", ".join(f"{n} {s}" for s, n in sorted(i["counts"].items())) or "nothing found"
        lines += [f"### linux/{name}", "", f"- Digest: `{i['digest']}`", f"- {i['scanner']}, database of {i['database']}", f"- {counts}"]
        lines += [f"- Ignored by `.grype.yaml`: {', '.join(i['ignored'])}"] if i["ignored"] else []
        lines += [f"- **{s['severity']}** {s['id']} ({', '.join(s['packages'])}): {'has a fix, blocks the release' if s['has_fix'] else 'no fix yet'}" for s in i["serious"]] + [""]
    with open(os.path.join(record, "result.json"), "w", encoding="utf-8") as f:
        json.dump({"passed": good, "digest": digest, "platforms": images}, f, indent=2)
    with open(os.path.join(record, "result.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print("\n".join(lines))
    return good


def skopeo(*args):
    """Any failure stops the job. Skopeo itself says why in the log."""
    try:
        return subprocess.run(["skopeo", *args], stdout=subprocess.PIPE, check=True).stdout
    except subprocess.CalledProcessError:
        sys.exit(f"The registry didn't answer as expected: skopeo {' '.join(args)}")


def tags_of(image):
    """Every tag in the registry. A tag is only missing when this list arrived and doesn't have it; a failed request stops the job."""
    return json.loads(skopeo("list-tags", "docker://" + image))["Tags"]


def digest_of(image, tag):
    return "sha256:" + hashlib.sha256(skopeo("inspect", "--raw", f"docker://{image}:{tag}")).hexdigest()


def push(layout, image, tag, digest):
    """Copies the image as it is and checks what the registry has afterwards."""
    skopeo("copy", "--all", "--preserve-digests", "oci:" + layout, f"docker://{image}:{tag}")
    found = digest_of(image, tag)
    if found != digest:
        sys.exit(f"{tag} is {found} in the registry, not {digest}")
    print(f"Published `{image}:{tag}` as `{digest}`")


def push_numbered(layout, image, version, digest):
    """A numbered image never changes once it is out, so a repeated job can only find its own."""
    if version not in tags_of(image):
        return push(layout, image, version, digest)
    found = digest_of(image, version)
    if found != digest:
        sys.exit(f"{version} is already published as {found}. This build is {digest}, so nothing was changed. To finish an interrupted release, use "
                 "\"Re-run failed jobs\", which keeps the build, or start the workflow from main to rebuild latest. For other content, release a new version.")
    print(f"`{image}:{version}` is already published as `{digest}`")


def version_and_time(config):
    """What the build wrote into the image."""
    labels = config["config"].get("Labels") or {}
    return labels.get("org.opencontainers.image.version") or "", labels.get("org.opencontainers.image.created") or ""


def newer_than(image, version, built):
    """Why latest must stay as it is, or nothing. Asks the registry, not git: a tag whose build failed is no reason."""
    def number(v):
        return tuple(map(int, v.split("."))) if newest(["v" + v]) else ()
    tags = tags_of(image)
    last = newest("v" + t for t in tags)
    if last and number(last[1:]) > number(version):
        return f"{last[1:]} is published"
    if "latest" in tags:
        its_version, its_time = version_and_time(json.loads(skopeo("--override-os", "linux", "--override-arch", "amd64", "inspect", "--config", f"docker://{image}:latest")))
        if number(its_version) > number(version):
            return f"it is {its_version}"
        if number(its_version) == number(version) and its_time > built:
            return f"it is a later build of {version}"
    return None


def publish(layout, expected, image, version, numbered):
    """The workflow runs one of these at a time. So nothing changes between the check and the move of latest."""
    digest, found = platforms(layout, expected)
    config = read(blob(layout, read(blob(layout, found["amd64"]["digest"]))["config"]["digest"]))
    its_version, built = version_and_time(config)
    if not newest(["v" + version]) or its_version != version or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", built):
        sys.exit(f"This image is {its_version!r} of {built!r}, not {version!r}")
    if numbered:
        push_numbered(layout, image, version, digest)
    reason = newer_than(image, version, built)
    if reason:
        print(f"`latest` stays as it is: {reason}")
    else:
        push(layout, image, "latest", digest)


def main(args):
    if args == ["plan"]:
        tags = subprocess.run(["git", "tag", "--list"], capture_output=True, text=True, check=True).stdout.split()
        source, version, numbered = plan(*(os.environ[n] for n in ("GITHUB_EVENT_NAME", "GITHUB_REF", "GITHUB_SHA")), tags)
        print(f"source={source}\nversion={version}\nnumbered={str(numbered).lower()}")
    elif len(args) == 3 and args[0] == "split":
        print("digest=" + split(*args[1:]))
    elif len(args) == 3 and args[0] == "report":
        sys.exit(0 if report(*args[1:]) else "A serious problem has a fix. Nothing is published.")
    elif len(args) == 4 and args[0] == "digest":
        print(platforms(args[1], args[2])[1][args[3]]["digest"])
    elif len(args) == 6 and args[0] == "publish" and args[5] in ("true", "false"):
        publish(*args[1:5], args[5] == "true")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
