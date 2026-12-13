# Dependency sources without GitHub: the Conan source cache

The dependency superbuild in `deps/` fetches its third-party sources itself: about thirty
archives into `deps/DL_CACHE`, two git repositories (wxWidgets and libdatachannel) into
`deps/<tree>/dep_*-prefix/src`, and `uv` from `CMakeLists.txt` while the slicer configures.
`deps/DL_CACHE` is gitignored, so a fresh checkout, a `git clean -xdf`, a second build tree or a
machine that cannot reach GitHub pays for all of it again.

`conan/deps_manifest.json` mirrors the revision of every one of those sources, `conan/conanfile.py`
packs them into a Conan package, and `scripts/conan_deps.py` puts them back into `deps/DL_CACHE`
on demand. Once the package is in the local Conan cache, the dependencies can be built with no
network access at all.

The build itself is untouched: `deps/CMakeLists.txt` and `deps/<name>/<name>.cmake` keep deciding
what is built, from which URL and with which hash. This is a cache, not a second dependency
system, and it never replaces a recipe for a dependency.

## Usage

```bat
python scripts/conan_deps.py status     REM what is cached, what a build would download
python scripts/conan_deps.py seed       REM refill deps/DL_CACHE from the Conan cache
```

`seed` needs Python 3 and Conan 2; it uses `conan` from `PATH` when there is one, and otherwise a
pip-installed Conan module, so `pip install --user conan` is enough to start.

`seed` is also a flag on the Windows build script, run before the dependencies are configured:

```bat
build_win.bat -d --conan
```

The first `seed` needs the network for whatever the Conan cache does not hold yet; every later
one does not. Pass `--offline` to forbid the network outright (useful to prove a machine can
build without it), `--seed-dir <dir>` to import the archives from a copy of `DL_CACHE` instead of
downloading them, and `--refresh` to rebuild the Conan package after a dependency bump.

Downloading all of it is a few hundred megabytes. On a slow or flaky link, give Conan a source
download cache first, so a run that dies halfway resumes instead of starting over:

```bat
conan config set core.sources:download_cache=<somewhere that persists>
```

`seed` exits 0 when every source is in place and 2 when some are still missing; `build_win.bat`
treats 2 as a warning, because the deps build would simply download the rest. `seed` only adds and
repairs files: archives a previous dependency revision left behind are never deleted.

## What ends up where

| Source | Cached as | Consumed by |
| --- | --- | --- |
| archives (`deps/*/*.cmake` `URL`s) | `deps/DL_CACHE/<Dependency>/<file>` | ExternalProject's hash check, which skips the download when the file is there |
| wxWidgets, DataChannel | `deps/DL_CACHE/git/<Dependency>` | `DEP_GIT_SOURCE_DIR` replaces the clone with `SOURCE_DIR` |
| uv | `deps/DL_CACHE/tools/uv/uv.exe` | `build_win.bat` passes `-DORCA_BUNDLED_UV_EXECUTABLE` to the slicer configure |

The two git checkouts are used as plain source directories, so they are only as current as the
manifest says they are: nothing re-verifies a pinned commit. Flatpak builds are unaffected; the
git dependencies keep cloning unless a checkout is seeded.

The Conan package lives in the Conan home named by `.conanrc` (`conan_home`), so it survives
`build_win.bat -c` and `rmdir deps\DL_CACHE`. Its version is `1.0.0+<hash of the manifest>`, so
changing any URL, hash or ref produces a different package instead of silently reusing files from
a previous pin.

## Keeping it in step with the dependencies

The manifest is a copy of pins that live in the build files. After changing a dependency version,
regenerate it from a configured deps tree and refresh the package:

```bat
build_win.bat -d
python scripts/conan_deps.py regen
python scripts/conan_deps.py seed --refresh
```

`regen` reads the download steps a configured tree recorded (`dep_*-stamp/download-*.cmake` and
`*-urlinfo.txt`/`*-gitinfo.txt`), so it reproduces exactly what that configuration downloads, with
the file names and hashes ExternalProject will use. Entries of other kinds - the bundled `uv` -
are preserved. It only writes entries for the host platform, which is why the checked-in manifest
is Windows/x64: on another platform the command has to be run there.

Which archives a dependency bump adds or drops depends on the build options:

* `SLIC3R_OPENVDB=ON` adds Blosc, OpenEXR and OpenVDB. Configure with the flag, then `regen`.
* `SLIC3R_CAD=ON` (the default) brings OCCT and SolveSpaceLib; `OFF` drops them.
* GMP, MPFR and WebView2 are vendored binaries in `deps/`, not downloads, so they never appear.

## Removing it

Nothing outside `deps/DL_CACHE` and the Conan home is written, and nothing reads the package
unless `seed` put the files there. Deleting `deps/DL_CACHE` and the package (`conan remove
"orca-deps-sources/*" -c`) returns the build to downloading its sources itself.
