#!/usr/bin/env python3
"""Tests for scripts/conan_deps.py (stdlib unittest, no Conan and no network).

Run from the repo root:  python -m unittest discover -s scripts/tests -v
"""

import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import conan_deps  # noqa: E402

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def digest_of(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {
            "items": [
                {"name": "Boost", "kind": "archive", "platforms": ["win64"],
                 "url": "https://example.invalid/boost.tar.gz", "sha256": "a" * 64,
                 "filename": "boost.tar.gz"},
                {"name": "wxWidgets", "kind": "git", "platforms": ["win64"],
                 "url": "https://example.invalid/wx", "ref": "abc123"},
                {"name": "uv", "kind": "tool", "platforms": ["win64"],
                 "url": "https://example.invalid/uv.zip", "sha256": "b" * 64,
                 "filename": "uv.zip", "binary": "uv.exe"},
            ]
        }

    def test_select_items_keeps_only_the_platform(self):
        selected = conan_deps.select_items(self.manifest, "win64")
        self.assertEqual(3, len(selected))
        self.assertEqual([], conan_deps.select_items(self.manifest, "linux-x64"))

    def test_digest_ignores_presentation_but_not_content(self):
        reordered = {"items": list(reversed(self.manifest["items"]))}
        self.assertEqual(conan_deps.manifest_digest(self.manifest["items"]),
                         conan_deps.manifest_digest(reordered["items"]))

        changed = json.loads(json.dumps(self.manifest["items"]))
        changed[0]["sha256"] = "c" * 64
        self.assertNotEqual(conan_deps.manifest_digest(self.manifest["items"]),
                            conan_deps.manifest_digest(changed))

    def test_digest_ignores_platform_and_cmake_metadata(self):
        """Moving an entry to another platform or renaming its cmake file must not repackage."""
        other = json.loads(json.dumps(self.manifest["items"]))
        other[0]["platforms"] = ["linux-x64"]
        other[0]["cmake"] = "deps/Boost/Boost.cmake"
        self.assertEqual(conan_deps.manifest_digest(self.manifest["items"]),
                         conan_deps.manifest_digest(other))

    def test_version_is_derived_from_the_pinned_set(self):
        self.assertEqual("1.0.0+" + conan_deps.manifest_digest(self.manifest["items"]),
                         conan_deps.package_version(self.manifest))

    def test_committed_manifest_is_well_formed(self):
        manifest = conan_deps.load_manifest(conan_deps.DEFAULT_MANIFEST)
        self.assertEqual(1, manifest["schema"])
        seen = set()
        for item in manifest["items"]:
            self.assertIn(item["kind"], ("archive", "git", "tool"))
            self.assertTrue(item["platforms"])
            if item["kind"] in ("archive", "tool"):
                self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")
                self.assertTrue(item["url"].startswith("https://"), item["url"])
                self.assertTrue(item["filename"])
            else:
                self.assertTrue(item["ref"], item["name"])
            seen.add(item["name"])
        # The dependencies this cache exists for, so a regeneration that drops one is noticed.
        for expected in ("Boost", "TBB", "OCCT", "OpenCV", "wxWidgets", "DataChannel",
                         "python3", "uv"):
            self.assertIn(expected, seen)


class EntryStateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.dl_cache = self.directory.name

    def item(self, **overrides):
        item = {"name": "Boost", "kind": "archive", "platforms": ["win64"],
                "url": "https://example.invalid/boost.tar.gz", "filename": "boost.tar.gz"}
        item.update(overrides)
        return item

    def archive(self, text, **overrides):
        item = self.item(**overrides)
        item["sha256"] = digest_of(text)
        path = conan_deps.archive_path(self.dl_cache, item)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return item

    def test_archive_present_and_verified(self):
        status, _ = conan_deps.entry_state(self.dl_cache, self.archive("payload"))
        self.assertEqual("cached", status)

    def test_archive_with_the_wrong_bytes_is_corrupt(self):
        item = self.archive("payload")
        with open(conan_deps.archive_path(self.dl_cache, item), "w", encoding="utf-8") as handle:
            handle.write("something else")
        status, detail = conan_deps.entry_state(self.dl_cache, item)
        self.assertEqual("corrupt", status)
        self.assertIn("SHA256", detail)

    def test_archive_missing(self):
        status, _ = conan_deps.entry_state(self.dl_cache, self.item(sha256="a" * 64))
        self.assertEqual("missing", status)

    def test_git_checkout_needs_content(self):
        item = self.item(name="wxWidgets", kind="git", ref="abc", url="https://example.invalid/wx")
        self.assertEqual("missing", conan_deps.entry_state(self.dl_cache, item)[0])
        os.makedirs(conan_deps.checkout_path(self.dl_cache, item))
        self.assertEqual("missing", conan_deps.entry_state(self.dl_cache, item)[0])
        write(os.path.join(conan_deps.checkout_path(self.dl_cache, item), "CMakeLists.txt"), "")
        self.assertEqual("cached", conan_deps.entry_state(self.dl_cache, item)[0])

    def test_tool_is_its_extracted_binary(self):
        item = self.item(name="uv", kind="tool", filename="uv.zip", binary="uv.exe", sha256="a" * 64)
        self.assertEqual("missing", conan_deps.entry_state(self.dl_cache, item)[0])
        write(conan_deps.tool_path(self.dl_cache, item), "binary")
        self.assertEqual("cached", conan_deps.entry_state(self.dl_cache, item)[0])


class CopyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = self.directory.name

    def test_copy_archive_verifies_the_pin(self):
        text = "payload"
        item = {"name": "Boost", "kind": "archive", "filename": "boost.tar.gz",
                "sha256": digest_of(text)}
        source = os.path.join(self.root, "source.tar.gz")
        write(source, text)
        destination = os.path.join(self.root, "cache", "Boost", "boost.tar.gz")

        self.assertTrue(conan_deps._copy_archive(source, destination, item))
        self.assertTrue(os.path.isfile(destination))
        # A second pass leaves the file alone.
        self.assertFalse(conan_deps._copy_archive(source, destination, item))

    def test_copy_archive_rejects_mismatched_bytes(self):
        item = {"name": "Boost", "kind": "archive", "filename": "boost.tar.gz",
                "sha256": "a" * 64}
        source = os.path.join(self.root, "source.tar.gz")
        write(source, "payload")
        with self.assertRaises(RuntimeError):
            conan_deps._copy_archive(source, os.path.join(self.root, "out", "boost.tar.gz"), item)

    def test_copy_checkout_keeps_an_existing_one(self):
        source = os.path.join(self.root, "source")
        write(os.path.join(source, "CMakeLists.txt"), "")
        destination = os.path.join(self.root, "cache", "git", "wxWidgets")
        self.assertTrue(conan_deps._copy_checkout(source, destination))
        self.assertFalse(conan_deps._copy_checkout(source, destination))
        self.assertTrue(os.path.isfile(os.path.join(destination, "CMakeLists.txt")))


class JsonParsingTests(unittest.TestCase):
    def test_json_tail_skips_the_progress_log(self):
        payload = {"graph": {"nodes": {"1": {"label": "orca-deps-sources/1.0.0+abc",
                                             "package_folder": "C:/cache/pkg"}}}}
        text = "Profile host:\n  os=Windows\n\n" + json.dumps(payload, indent=4)
        self.assertEqual(payload, conan_deps._json_tail(text))

    def test_package_folder_is_found_by_ref_or_label(self):
        for node in ({"ref": "orca-deps-sources/1.0.0+abc#rev", "package_folder": "C:/cache"},
                     {"label": "orca-deps-sources/1.0.0+abc", "package_folder": "C:/cache"}):
            payload = {"graph": {"nodes": {"0": {"recipe": "Cli"}, "1": node}}}
            self.assertEqual("C:/cache", conan_deps._read_graph_package_folder(payload))

    def test_other_packages_are_ignored(self):
        payload = {"graph": {"nodes": {"0": {"ref": "zlib/1.3#rev", "package_folder": "C:/zlib"}}}}
        self.assertIsNone(conan_deps._read_graph_package_folder(payload))


class RegenTests(unittest.TestCase):
    """regen rebuilds the manifest out of what a configured deps tree would download."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.deps_build = os.path.join(self.directory.name, "deps-build")
        self.manifest = os.path.join(self.directory.name, "manifest.json")

    def stamp(self, name, download_script, urlinfo=None, gitinfo=None):
        stamp_dir = os.path.join(self.deps_build, "dep_%s-prefix" % name, "src",
                                 "dep_%s-stamp" % name)
        write(os.path.join(stamp_dir, "download-dep_%s.cmake" % name), download_script)
        if urlinfo is not None:
            write(os.path.join(stamp_dir, "dep_%s-urlinfo.txt" % name), urlinfo)
        if gitinfo is not None:
            write(os.path.join(stamp_dir, "dep_%s-gitinfo.txt" % name), gitinfo)

    def args(self):
        return conan_deps.build_parser().parse_args(
            ["regen", "--manifest", self.manifest, "--deps-build", self.deps_build,
             "--platform", "win64"])

    def write_manifest(self, items):
        write(self.manifest, json.dumps({"schema": 1, "items": items}))

    def test_archives_and_checkouts_are_read_from_the_build_tree(self):
        download = ("message(VERBOSE \"verifying file...\n"
                    "     file='%s/TBB/v2021.5.0.zip'\")\n"
                    "if(NOT \"${actual_value}\" STREQUAL \"%s\")\n" % (self.deps_build + "/DL_CACHE",
                                                                      "83" * 32))
        self.stamp("TBB", download,
                   urlinfo="method=url\nurl(s)=https://example.invalid/oneTBB/v2021.5.0.zip\n")
        self.stamp("DataChannel", "no downloads\n",
                   gitinfo="method=git\nrepository=https://example.invalid/libdatachannel.git\n")
        self.write_manifest([{"name": "uv", "kind": "tool", "platforms": ["win64"],
                              "url": "https://example.invalid/uv.zip", "sha256": "c" * 64,
                              "filename": "uv.zip", "binary": "uv.exe"}])

        self.assertEqual(conan_deps.EXIT_OK, conan_deps.regen(self.args()))
        items = conan_deps.load_manifest(self.manifest)["items"]

        tbb = [item for item in items if item["name"] == "TBB"]
        self.assertEqual(1, len(tbb))
        self.assertEqual("v2021.5.0.zip", tbb[0]["filename"])
        self.assertEqual("83" * 32, tbb[0]["sha256"])
        self.assertEqual("https://example.invalid/oneTBB/v2021.5.0.zip", tbb[0]["url"])
        self.assertEqual(["win64"], tbb[0]["platforms"])

        checkout = [item for item in items if item["name"] == "DataChannel"]
        self.assertEqual(1, len(checkout))
        self.assertEqual("git", checkout[0]["kind"])
        self.assertEqual("https://example.invalid/libdatachannel.git", checkout[0]["url"])

        # Hand-maintained kinds survive a regeneration.
        self.assertEqual(1, len([item for item in items if item["kind"] == "tool"]))

    def test_regen_without_a_configured_tree_fails_loudly(self):
        os.makedirs(self.deps_build)
        self.write_manifest([])
        with self.assertRaises(RuntimeError):
            conan_deps.regen(self.args())


class PlatformTests(unittest.TestCase):
    def test_host_platform_is_one_of_the_manifest_ids(self):
        self.assertIn(conan_deps.host_platform(),
                      ("win64", "win-arm64", "linux-x64", "linux-arm64",
                       "macos-x64", "macos-arm64"))

    def test_committed_manifest_covers_this_host(self):
        manifest = conan_deps.load_manifest(conan_deps.DEFAULT_MANIFEST)
        platform = conan_deps.host_platform()
        if not any(platform in item.get("platforms", []) for item in manifest["items"]):
            self.skipTest("no entries for %s in this checkout" % platform)
        self.assertTrue(conan_deps.select_items(manifest, platform))


if __name__ == "__main__":
    unittest.main()
