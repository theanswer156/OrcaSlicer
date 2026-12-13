#!/usr/bin/env python3
"""Keep the pinned OrcaSlicer dependency sources in a local Conan cache, and seed them back.

The dependency superbuild in ``deps/`` downloads roughly thirty archives into ``deps/DL_CACHE``
and clones two repositories (wxWidgets, libdatachannel).  ``deps/DL_CACHE`` is gitignored, so a
fresh checkout, a ``git clean -xdf`` or a second build tree downloads all of them again.

This script mirrors those pinned sources into the local Conan cache once (``Conan`` package
``orca-deps-sources``) and copies them back into ``deps/DL_CACHE`` whenever they are missing:

    python scripts/conan_deps.py status     # what is cached, what the build would download
    python scripts/conan_deps.py seed       # refill deps/DL_CACHE from the Conan cache
    python scripts/conan_deps.py regen      # rewrite conan/deps_manifest.json after a dep bump

``seed`` reaches the network only for sources the Conan cache does not hold yet, and
``--offline`` forbids that entirely.  Nothing about the way the dependencies are configured or
compiled changes; the build keeps reading the URLs and hashes pinned in ``deps/*/*.cmake``.

See docs/conan-deps.md.
"""

import argparse
import glob
import hashlib
import json
import os
import platform as platform_module
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MANIFEST = os.path.join(REPO_ROOT, "conan", "deps_manifest.json")
DEFAULT_DL_CACHE = os.path.join(REPO_ROOT, "deps", "DL_CACHE")
DEFAULT_DEPS_BUILD = os.path.join(REPO_ROOT, "deps", "build")
TOOLS_SUBDIR = "tools"

PACKAGE_NAME = "orca-deps-sources"

# Must match conan/conanfile.py: the version suffix that identifies the pinned set.
DIGEST_FIELDS = ("name", "kind", "url", "sha256", "ref", "filename", "binary")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_INCOMPLETE = 2


# --------------------------------------------------------------------------- manifest


def host_platform():
    """The platform id used by deps_manifest.json, e.g. 'win64' or 'macos-arm64'."""
    machine = platform_module.machine().lower()
    if machine in ("x86_64", "amd64", "x64"):
        arch = "x64"
    elif machine in ("arm64", "aarch64"):
        arch = "arm64"
    elif machine in ("x86", "i386", "i686"):
        arch = "x86"
    else:
        arch = machine
    if sys.platform == "win32":
        return "win64" if arch == "x64" else "win-" + arch
    if sys.platform == "darwin":
        return "macos-" + arch
    return "linux-" + arch


def load_manifest(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def select_items(manifest, platform):
    return [item for item in manifest["items"] if platform in item.get("platforms", [])]


def manifest_digest(items):
    """Version suffix for the pinned set. Must match conan/conanfile.py."""
    canonical = [{field: item[field] for field in DIGEST_FIELDS if field in item} for item in items]
    canonical.sort(key=lambda item: json.dumps(item, sort_keys=True))
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def package_version(manifest):
    return "1.0.0+" + manifest_digest(manifest["items"])


# --------------------------------------------------------------------------- cache paths


def archive_path(dl_cache, item):
    return os.path.join(dl_cache, item["name"], item["filename"])


def checkout_path(dl_cache, item):
    return os.path.join(dl_cache, "git", item["name"])


def tool_dir(dl_cache, item):
    return os.path.join(dl_cache, TOOLS_SUBDIR, item["name"])


def tool_path(dl_cache, item):
    return os.path.join(tool_dir(dl_cache, item), item.get("binary", item["name"]))


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_non_empty_dir(path):
    return os.path.isdir(path) and bool(os.listdir(path))


def entry_state(dl_cache, item):
    """'cached', 'missing' or 'corrupt' for one manifest item, plus a short detail."""
    kind = item["kind"]
    if kind == "archive":
        path = archive_path(dl_cache, item)
        if not os.path.isfile(path):
            return "missing", path
        actual = sha256_file(path)
        if actual != item["sha256"]:
            return "corrupt", "%s (SHA256 %s... != %s...)" % (path, actual[:12], item["sha256"][:12])
        return "cached", path
    if kind == "git":
        path = checkout_path(dl_cache, item)
        return ("cached" if is_non_empty_dir(path) else "missing"), path
    if kind == "tool":
        path = tool_path(dl_cache, item)
        return ("cached" if os.path.isfile(path) else "missing"), path
    return "missing", "<unknown kind '%s'>" % kind


def collect_state(dl_cache, items):
    return [(item, *entry_state(dl_cache, item)) for item in items]


def report(state, stream=sys.stdout):
    cached = [row for row in state if row[1] == "cached"]
    missing = [row for row in state if row[1] == "missing"]
    corrupt = [row for row in state if row[1] == "corrupt"]
    for item, status, detail in state:
        if status != "cached":
            stream.write("  %-9s %-12s %s\n" % (status, item["name"], detail))
    stream.write("%d of %d sources cached (%d missing, %d corrupt)\n"
                 % (len(cached), len(state), len(missing), len(corrupt)))
    return not missing and not corrupt


# --------------------------------------------------------------------------- conan lookup


class Conan(object):
    """A way to run the conan command, found on PATH or as an importable module."""

    def __init__(self, argv, env=None, cwd=REPO_ROOT):
        self.argv = argv
        self.env = env or {}
        # .conanrc is read from the working directory, so this stays the repository root unless
        # the user asked for a different Conan home.
        self.cwd = cwd

    def command(self, arguments):
        return self.argv + list(arguments)

    def run(self, arguments, cwd=None, capture=False, env_extra=None):
        env = os.environ.copy()
        env.update(self.env)
        env.update(env_extra or {})
        cwd = cwd or self.cwd
        if not capture:
            # Let the user watch conan work: a cold create prints its progress for a while.
            return subprocess.run(self.command(arguments), cwd=cwd, env=env).returncode, ""
        result = subprocess.run(self.command(arguments), cwd=cwd, env=env,
                                capture_output=True, text=True)
        # Callers parse stdout, so only add stderr when the command failed.
        return result.returncode, result.stdout + ("" if result.returncode == 0 else result.stderr)


def _probe(argv, env=None, cwd=None):
    """Run `conan --version`; return (works, why-not)."""
    try:
        result = subprocess.run(argv + ["--version"], capture_output=True, text=True, timeout=120,
                                env=dict(os.environ, **(env or {})), cwd=cwd)
    except (OSError, subprocess.SubprocessError) as error:
        return False, str(error)
    if result.returncode == 0 and "Conan version" in result.stdout:
        return True, ""
    return False, (result.stdout + result.stderr).strip()


def _site_package_dirs():
    """Common places a pip --user install of Conan ends up, beyond this interpreter's own."""
    patterns = []
    appdata = os.environ.get("APPDATA")
    localappdata = os.environ.get("LOCALAPPDATA")
    if appdata:
        patterns.append(os.path.join(appdata, "Python", "Python3*", "site-packages"))
    if localappdata:
        patterns.append(os.path.join(localappdata, "Packages", "PythonSoftwareFoundation*",
                                     "LocalCache", "local-packages", "Python3*", "site-packages"))
        patterns.append(os.path.join(localappdata, "Programs", "Python", "Python3*",
                                     "Lib", "site-packages"))
    seen = set()
    for pattern in patterns:
        for path in glob.glob(pattern):
            if path not in seen:
                seen.add(path)
                yield path


def find_conan(explicit=None, home=None):
    """Locate a working conan command, or raise RuntimeError with what to do about it."""
    extra_env = {}
    cwd = REPO_ROOT
    if home:
        # A .conanrc in the working directory wins over CONAN_HOME, so step out of the
        # repository to make the requested home take effect.
        extra_env["CONAN_HOME"] = os.path.abspath(home)
        cwd = tempfile.mkdtemp(prefix="orca-conan-home-")

    failures = []

    def usable(argv, env=None):
        merged = dict(extra_env)
        merged.update(env or {})
        works, why = _probe(argv, merged, cwd)
        if not works:
            failures.append((argv, why))
        return works

    if explicit:
        if not usable([explicit]):
            raise RuntimeError("'%s' is not a working conan command:\n%s"
                               % (explicit, failures[-1][1] or "conan --version failed"))
        return Conan([explicit], extra_env, cwd)

    on_path = shutil.which("conan")
    if on_path and usable([on_path]):
        return Conan([on_path], extra_env, cwd)

    module = [sys.executable, "-m", "conans.conan"]
    if usable(module):
        return Conan(module, extra_env, cwd)

    for site_dir in _site_package_dirs():
        if not os.path.isfile(os.path.join(site_dir, "conans", "conan.py")):
            continue
        env = {"PYTHONPATH": os.pathsep.join(filter(None, [site_dir, os.environ.get("PYTHONPATH")]))}
        if usable(module, env):
            return Conan(module, dict(extra_env, **env), cwd)

    raise RuntimeError(
        "no working conan command found. Install Conan 2 (pip install conan) or pass --conan "
        "<path to conan.exe>.%s" % _failure_hint(failures))


def _failure_hint(failures):
    """The most informative reason a candidate was rejected, if there was one."""
    for argv, why in reversed(failures):
        if not why:
            continue
        tail = [line for line in why.splitlines() if line.strip()][-3:]
        return ("\nLast error from '%s':\n  %s"
                % (" ".join(argv), "\n  ".join(tail)))
    return ""


# --------------------------------------------------------------------------- seed


def _read_graph_package_folder(payload):
    """The folder Conan cached the sources in, from a `conan install --format=json` graph."""
    graph = (payload.get("graph") or {}).get("nodes") or {}
    nodes = graph.values() if isinstance(graph, dict) else graph
    for node in nodes:
        # "ref" carries the revision ("name/version#rev"), "label" only name/version.
        names = [node.get("ref") or "", node.get("label") or ""]
        if any(name.startswith(PACKAGE_NAME + "/") for name in names) and node.get("package_folder"):
            return node["package_folder"]
    return None


def _json_tail(text):
    """Parse the JSON document Conan prints after its progress log."""
    for marker in ('{\n    "graph"', '{"graph"'):
        start = text.find(marker)
        if start >= 0:
            return json.loads(text[start:])
    return json.loads(text[text.index("{"):])


def _ensure_profile(conan):
    """A default profile is needed before anything is built; detecting one is local, not network."""
    code, output = conan.run(["profile", "list"], capture=True)
    if code == 0 and output.strip():
        return
    conan.run(["profile", "detect"])


def _cached_package_exists(conan, version):
    """True when the Conan cache already holds a binary for this exact pinned set."""
    code, output = conan.run(["list", "%s/%s:*" % (PACKAGE_NAME, version), "--format=json"],
                             capture=True)
    if code != 0:
        return False
    try:
        listing = json.loads(output)
    except ValueError:
        return False
    # A missing recipe comes back as {"Local Cache": {"error": "..."}}, hence the type checks.
    for entry in (listing.get("Local Cache") or {}).values():
        if not isinstance(entry, dict):
            continue
        for revision in (entry.get("revisions") or {}).values():
            if isinstance(revision, dict) and revision.get("packages"):
                return True
    return False


def _ensure_package(conan, version, manifest_path, seed_dir, offline, refresh):
    if not refresh and _cached_package_exists(conan, version):
        return False
    _ensure_profile(conan)
    arguments = ["create", os.path.join(REPO_ROOT, "conan"), "--version=%s" % version]
    environment = {"ORCA_DEPS_MANIFEST": manifest_path, "ORCA_DEPS_SEED_DIR": seed_dir}
    if offline:
        environment["ORCA_DEPS_OFFLINE"] = "1"
    code, _ = conan.run(arguments, env_extra=environment)
    if code != 0:
        # A source step that died halfway leaves a partial tree behind, and the next create would
        # happily build on top of it. Drop it, so a retry starts from the first archive again.
        conan.run(["cache", "clean", "%s/%s" % (PACKAGE_NAME, version), "-s", "-b", "-t"],
                  capture=True)
        raise RuntimeError("conan create failed with exit code %d (see the console output above)"
                           % code)
    return True


def _deploy(conan, version):
    with tempfile.TemporaryDirectory(prefix="orca-conan-deps-") as work_dir:
        code, output = conan.run(["install", "--requires=%s/%s" % (PACKAGE_NAME, version),
                                  "--output-folder", work_dir, "--format=json"], capture=True)
        if code != 0:
            raise RuntimeError("conan install failed:\n" + output)
        try:
            payload = _json_tail(output)
        except (ValueError, IndexError):
            raise RuntimeError("could not parse the conan install graph from:\n" + output)
        folder = _read_graph_package_folder(payload)
        if not folder:
            raise RuntimeError("the conan install graph has no package folder for %s/%s"
                               % (PACKAGE_NAME, version))
        with open(os.path.join(folder, "cached.json"), "r", encoding="utf-8") as handle:
            cached = json.load(handle)
        return folder, cached["items"]


def _copy_archive(source, destination, item):
    if os.path.isfile(destination) and sha256_file(destination) == item["sha256"]:
        return False
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    shutil.copyfile(source, destination)
    if sha256_file(destination) != item["sha256"]:
        raise RuntimeError("copied %s but its SHA256 does not match the pin" % destination)
    return True


def _copy_checkout(source, destination):
    if is_non_empty_dir(destination):
        return False
    if os.path.isdir(destination):
        shutil.rmtree(destination)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    shutil.copytree(source, destination)
    return True


def _extract_tool(source, destination, item):
    if os.path.isfile(destination):
        return False
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    binary = item.get("binary", item["name"])
    with tempfile.TemporaryDirectory(prefix="orca-conan-tool-") as unpack_dir:
        if source.endswith(".zip"):
            with zipfile.ZipFile(source) as archive:
                archive.extractall(unpack_dir)
        else:
            with tarfile.open(source) as archive:
                archive.extractall(unpack_dir)
        found = None
        for root, _dirs, files in os.walk(unpack_dir):
            if binary in files:
                found = os.path.join(root, binary)
                break
        if not found:
            raise RuntimeError("%s does not contain %s" % (source, binary))
        shutil.copyfile(found, destination)
    return True


def _selection(args):
    """The manifest, the platform it is read for, and the entries that apply to it."""
    manifest = load_manifest(args.manifest)
    platform = args.platform or host_platform()
    items = select_items(manifest, platform)
    if not items:
        raise RuntimeError("conan/deps_manifest.json has no entries for platform '%s'" % platform)
    return manifest, platform, items


def seed(args):
    manifest, _platform, items = _selection(args)
    version = package_version(manifest)
    seed_dir = os.path.abspath(args.seed_dir or args.dl_cache)

    if args.dry_run:
        state = collect_state(os.path.abspath(args.dl_cache), items)
        pending = [row for row in state if row[1] != "cached"]
        print("would ask Conan for %s/%s and copy %d of %d sources into %s"
              % (PACKAGE_NAME, version, len(pending), len(items), args.dl_cache))
        report(state)
        return EXIT_OK if not pending else EXIT_INCOMPLETE

    conan = find_conan(args.conan, args.conan_home)
    created = _ensure_package(conan, version, os.path.abspath(args.manifest), seed_dir,
                              args.offline, args.refresh)
    if created:
        print("created the Conan package %s/%s (sources from %s)" % (PACKAGE_NAME, version, seed_dir))
    folder, cached_items = _deploy(conan, version)

    dl_cache = os.path.abspath(args.dl_cache)
    copied = 0
    for item in cached_items:
        if item["kind"] == "archive":
            source = os.path.join(folder, "dl_cache", item["name"], item["filename"])
            if _copy_archive(source, archive_path(dl_cache, item), item):
                copied += 1
        elif item["kind"] == "git":
            source = os.path.join(folder, "dl_cache", "git", item["name"])
            if _copy_checkout(source, checkout_path(dl_cache, item)):
                copied += 1
        elif item["kind"] == "tool":
            source = os.path.join(folder, "dl_cache", item["name"], item["filename"])
            if _extract_tool(source, tool_path(dl_cache, item), item):
                copied += 1
    print("restored %d source(s) into %s" % (copied, dl_cache))

    complete = report(collect_state(dl_cache, items))
    return EXIT_OK if complete else EXIT_INCOMPLETE


# --------------------------------------------------------------------------- status


def status(args):
    manifest, platform, items = _selection(args)
    state = collect_state(os.path.abspath(args.dl_cache), items)
    if args.json:
        print(json.dumps({"platform": platform,
                          "version": package_version(manifest),
                          "items": [{"name": item["name"], "kind": item["kind"],
                                     "status": value, "path": detail}
                                    for item, value, detail in state]}, indent=2))
        return EXIT_OK if all(value == "cached" for _item, value, _detail in state) else EXIT_INCOMPLETE
    return EXIT_OK if report(state) else EXIT_INCOMPLETE


# --------------------------------------------------------------------------- regen


_URL_HASH_RE = re.compile(r"STREQUAL\s+\"([0-9a-fA-F]{64})\"")
_DOWNLOAD_FILE_RE = re.compile(r"file='([^']+)'")
_URL_RE = re.compile(r"url\(s\)=(.+)")
_REPOSITORY_RE = re.compile(r"repository=(.+)")
_GIT_TAG_RE = re.compile(r"^\s*GIT_TAG\s+\"?([^\"\s)]+)\"?", re.MULTILINE)


def _dep_cmake_file(name):
    candidate = os.path.join(REPO_ROOT, "deps", name, name + ".cmake")
    if os.path.isfile(candidate):
        return os.path.relpath(candidate, REPO_ROOT).replace("\\", "/")
    for path in glob.glob(os.path.join(REPO_ROOT, "deps", name, "*.cmake")):
        return os.path.relpath(path, REPO_ROOT).replace("\\", "/")
    return ""


def _read(path):
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _archives_from_build_tree(deps_build, platform):
    """One entry per URL download the configured deps tree performs."""
    entries = []
    for script in glob.glob(os.path.join(deps_build, "**", "download-dep_*.cmake"), recursive=True):
        stamp_dir = os.path.dirname(script)
        text = _read(script)
        file_match = _DOWNLOAD_FILE_RE.search(text)
        hash_match = _URL_HASH_RE.search(text)
        if not file_match or not hash_match:
            continue
        relative = os.path.relpath(os.path.normpath(file_match.group(1)), stamp_dir)
        parts = relative.replace("\\", "/").split("/")
        if "DL_CACHE" not in parts:
            # DOWNLOAD_DIR is not under the tree's DL_CACHE; nothing sensible to mirror.
            continue
        parts = parts[parts.index("DL_CACHE"):]
        name, filename = parts[1], parts[-1]
        url = ""
        for info in glob.glob(os.path.join(stamp_dir, "*urlinfo.txt")):
            url_match = _URL_RE.search(_read(info))
            if url_match:
                url = url_match.group(1).strip()
        if not url:
            continue
        entries.append({"name": name, "kind": "archive", "platforms": [platform],
                        "cmake": _dep_cmake_file(name), "url": url,
                        "sha256": hash_match.group(1).lower(), "filename": filename})
    return entries


def _checkouts_from_build_tree(deps_build, platform):
    entries = []
    for info in glob.glob(os.path.join(deps_build, "**", "dep_*-gitinfo.txt"), recursive=True):
        text = _read(info)
        repository = _REPOSITORY_RE.search(text)
        if not repository:
            continue
        target = os.path.basename(info)
        name = target[len("dep_"):-len("-gitinfo.txt")] if target.startswith("dep_") else target
        cmake = _dep_cmake_file(name)
        ref = ""
        if cmake:
            ref_match = _GIT_TAG_RE.search(_read(os.path.join(REPO_ROOT, cmake)))
            if ref_match:
                ref = ref_match.group(1)
        if not ref:
            continue
        entries.append({"name": name, "kind": "git", "platforms": [platform], "cmake": cmake,
                        "url": repository.group(1).strip(), "ref": ref})
    return entries


def _key(item):
    return (item["name"], item["kind"], item.get("filename", ""), item.get("ref", ""))


def _display_path(path):
    try:
        return os.path.relpath(path, REPO_ROOT)
    except ValueError:  # a manifest outside the repository drive
        return path


def regen(args):
    platform = args.platform or host_platform()
    manifest = load_manifest(args.manifest)
    generated = (_archives_from_build_tree(args.deps_build, platform)
                 + _checkouts_from_build_tree(args.deps_build, platform))
    if not generated:
        raise RuntimeError("no download steps found under %s; configure the deps tree first "
                           "(build_win.bat -d) so it records what it would download" % args.deps_build)

    kept = [item for item in manifest["items"]
            if item["kind"] not in ("archive", "git") or platform not in item.get("platforms", [])]
    merged = kept + sorted(generated, key=_key)
    merged.sort(key=_key)

    payload = dict(manifest)
    payload["items"] = merged
    with open(args.manifest, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    print("wrote %d entries for %s to %s (%d generated, %d kept)"
          % (len(merged), platform, _display_path(args.manifest),
             len(generated), len(kept)))
    return EXIT_OK


# --------------------------------------------------------------------------- cli


def build_parser():
    parser = argparse.ArgumentParser(
        description="Cache the OrcaSlicer dependency sources in Conan and seed deps/DL_CACHE.")
    parser.add_argument("command", nargs="?", default="status",
                        choices=["status", "seed", "regen"],
                        help="status: report what is cached (default); seed: refill deps/DL_CACHE;"
                             " regen: rewrite the manifest from a configured deps tree")
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST,
                        help="manifest to use (default: conan/deps_manifest.json)")
    parser.add_argument("--dl-cache", default=DEFAULT_DL_CACHE,
                        help="the deps build's download directory (default: deps/DL_CACHE)")
    parser.add_argument("--deps-build", default=DEFAULT_DEPS_BUILD,
                        help="configured deps build tree used by regen (default: deps/build)")
    parser.add_argument("--seed-dir",
                        help="import archives from this directory instead of the download cache "
                             "(default: the download cache itself)")
    parser.add_argument("--platform", help="override the platform id, e.g. win64")
    parser.add_argument("--conan", help="conan command to use (default: find one)")
    parser.add_argument("--conan-home",
                        help="Conan home to use instead of the one .conanrc names")
    parser.add_argument("--offline", action="store_true",
                       help="never reach the network; fail on sources the Conan cache lacks")
    parser.add_argument("--refresh", action="store_true",
                        help="rebuild the Conan package even if the cache already has it")
    parser.add_argument("--dry-run", action="store_true", help="print what would happen")
    parser.add_argument("--json", action="store_true", help="machine-readable status")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "status":
            return status(args)
        if args.command == "seed":
            return seed(args)
        return regen(args)
    except (RuntimeError, OSError) as error:
        sys.stderr.write("error: %s\n" % error)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
