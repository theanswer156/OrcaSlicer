"""Pinned third-party sources of the OrcaSlicer dependency superbuild, as a Conan package.

The deps build (``deps/CMakeLists.txt``) keeps its sources in ``deps/DL_CACHE`` and clones two
repositories; it re-downloads whatever is missing there from GitHub.  This recipe stores those
same files in the local Conan cache, so ``scripts/conan_deps.py seed`` can put them back into
``deps/DL_CACHE`` without any network access.  The URLs and hashes are a mirror of what
``deps/*/*.cmake`` and ``CMakeLists.txt`` (the bundled uv) already pin - the build keeps using
those, and this recipe never changes what the build compiles.

``conan/deps_manifest.json`` is the data; ``scripts/conan_deps.py regen`` regenerates it after a
dependency bump.  See docs/conan-deps.md.
"""

import hashlib
import json
import os
import shutil

from conan import ConanFile
from conan.errors import ConanException
from conan.tools.files import copy, download, save

# Packages are only ever consumed by this repository, and only the well-known fields of each
# item take part in the version digest: renaming a comment or reordering the file must not
# invalidate the cache, but a changed URL, hash or ref must.
_DIGEST_FIELDS = ("name", "kind", "url", "sha256", "ref", "filename", "binary")

_PLATFORM_ARCH = {"x86_64": "x64", "x86": "x86", "armv8": "arm64", "armv7": "armv7"}


def _digest(items):
    """Version suffix identifying the pinned set. Must match scripts/conan_deps.py."""
    canonical = [{field: item[field] for field in _DIGEST_FIELDS if field in item} for item in items]
    canonical.sort(key=lambda item: json.dumps(item, sort_keys=True))
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


class OrcaDepsSourcesConan(ConanFile):
    name = "orca-deps-sources"
    settings = "os", "arch"
    description = ("Sources pinned by the OrcaSlicer dependency superbuild, cached locally so a "
                   "deps build does not have to download them from GitHub again")
    license = "AGPL-3.0"
    url = "https://github.com/OrcaSlicer/OrcaSlicer"

    # ---------------------------------------------------------------- manifest

    @property
    def manifest_path(self):
        # The CLI points this at an alternate manifest when it seeds a subset (tests, or a
        # partial cache), so the recipe never has to guess which file is in play.
        return os.environ.get("ORCA_DEPS_MANIFEST") or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "deps_manifest.json")

    def _manifest(self):
        with open(self.manifest_path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def _all_items(self):
        return self._manifest()["items"]

    def configure(self):
        # source() cannot read self.settings, so the platform is resolved here and kept.
        self._platform = self._compute_platform()

    def _compute_platform(self):
        system = str(self.settings.os)
        arch = _PLATFORM_ARCH.get(str(self.settings.arch), str(self.settings.arch))
        if system == "Windows":
            return "win64" if arch == "x64" else "win-" + arch
        if system == "Macos":
            return "macos-" + arch
        if system == "Linux":
            return "linux-" + arch
        return system.lower() + "-" + arch

    @property
    def _platform_id(self):
        platform = getattr(self, "_platform", None)
        if not platform:
            raise ConanException("configure() did not run, so the host platform is unknown")
        return platform

    def _items(self):
        platform = self._platform_id
        items = [item for item in self._all_items() if platform in item.get("platforms", [])]
        if not items:
            raise ConanException(
                "conan/deps_manifest.json has no entries for platform '%s'. It is generated on a "
                "machine that builds the dependencies: run 'python scripts/conan_deps.py regen' "
                "there (see docs/conan-deps.md)." % platform)
        return items

    def set_version(self):
        self.version = "1.0.0+" + _digest(self._all_items())

    # ---------------------------------------------------------------- sources

    def source(self):
        offline = _truthy(os.environ.get("ORCA_DEPS_OFFLINE"))
        seed_dir = os.environ.get("ORCA_DEPS_SEED_DIR") or ""
        for item in self._items():
            if item["kind"] == "git":
                self._fetch_git(item, seed_dir, offline)
            else:
                # "tool" (the bundled uv) is an archive too; the seeder unpacks it.
                self._fetch_archive(item, seed_dir, offline)

    def build(self):
        missing = []
        for item in self._items():
            relative = self._relative_destination(item)
            path = os.path.join(self.source_folder, relative)
            if item["kind"] == "git":
                present = os.path.isdir(path) and bool(os.listdir(path))
            else:
                present = os.path.isfile(path)
            if not present:
                missing.append(relative)
        if missing:
            raise ConanException("these sources were not cached: " + ", ".join(sorted(missing)))

    def package(self):
        copy(self, "*", src=self._dl_cache, dst=os.path.join(self.package_folder, "dl_cache"))
        # What this package actually holds, for the seeder to verify against.
        save(self, os.path.join(self.package_folder, "cached.json"),
             json.dumps({"version": str(self.version), "items": self._items()}, indent=2))

    # ---------------------------------------------------------------- helpers

    def _mirror(self, url):
        """Rewrite github.com URLs through ORCA_DEPS_GITHUB_MIRROR (a prefix proxy)."""
        mirror = os.environ.get("ORCA_DEPS_GITHUB_MIRROR", "").strip().rstrip("/")
        if mirror and url.startswith("https://github.com/"):
            return mirror + "/" + url
        return url

    def _relative_destination(self, item):
        if item["kind"] == "git":
            return os.path.join("dl_cache", "git", item["name"])
        return os.path.join("dl_cache", item["name"], item["filename"])

    @property
    def _dl_cache(self):
        # Derived, not stored: package() also runs when Conan reuses an existing source folder,
        # which means source() did not run in this invocation.
        return os.path.join(self.source_folder, "dl_cache")

    def _fetch_archive(self, item, seed_dir, offline):
        destination = os.path.join(self.source_folder, self._relative_destination(item))
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        # The seed directory has the layout of deps/DL_CACHE: <name>/<filename>.
        seed = os.path.join(seed_dir, item["name"], item["filename"]) if seed_dir else ""
        if not self._import(destination, seed, item["sha256"]):
            if offline:
                raise ConanException(
                    "offline, and %s is neither in the Conan cache nor in the seed directory "
                    "('%s'). Drop --offline to download it." % (item["filename"], seed_dir or "-"))
            download(self, self._mirror(item["url"]), destination, sha256=item["sha256"])

    def _import(self, destination, seed, sha256):
        """Copy a file from the seed directory if it is there and matches the pin."""
        if not seed or not os.path.isfile(seed):
            return False
        if not self._hash_matches(seed, sha256):
            self.output.warning("%s does not match the pinned SHA256; ignoring it" % seed)
            return False
        shutil.copyfile(seed, destination)
        return True

    @staticmethod
    def _hash_matches(path, sha256):
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest() == sha256

    def _fetch_git(self, item, seed_dir, offline):
        destination = os.path.join(self.source_folder, self._relative_destination(item))
        seed = os.path.join(seed_dir, "git", item["name"]) if seed_dir else ""
        if seed and os.path.isdir(seed) and os.listdir(seed):
            # A working tree, complete with submodules, as left by an earlier seed.
            shutil.copytree(seed, destination)
            self._strip_git_metadata(destination)
            return
        if offline:
            raise ConanException(
                "offline, and the %s checkout is neither in the Conan cache nor in the seed "
                "directory ('%s'). Drop --offline to clone it." % (item["name"], seed_dir or "-"))
        if not shutil.which("git"):
            raise ConanException("git is required on PATH to cache the %s checkout" % item["name"])
        mirror = os.environ.get("ORCA_DEPS_GITHUB_MIRROR", "").strip().rstrip("/")
        self.run('git clone --no-checkout "%s" "%s"' % (self._mirror(item["url"]), destination),
                 cwd=self.source_folder)
        if mirror:
            # The submodules inside the checkout point at github.com themselves.
            self.run('git config "url.%s/https://github.com/.insteadOf" "https://github.com/"'
                     % mirror, cwd=destination)
        self.run('git checkout --detach %s' % item["ref"], cwd=destination)
        self.run("git submodule update --init --recursive", cwd=destination)
        self._strip_git_metadata(destination)

    @staticmethod
    def _strip_git_metadata(folder):
        """The seed is consumed as a plain source directory, so drop the repository data."""
        for root, dirs, _files in os.walk(folder):
            if ".git" in dirs:
                shutil.rmtree(os.path.join(root, ".git"), ignore_errors=True)
                dirs.remove(".git")
