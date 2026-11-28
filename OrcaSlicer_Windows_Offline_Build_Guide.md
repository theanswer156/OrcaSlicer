# OrcaSlicer Windows 构建与离线依赖指南

> 整理时间：2026-11-28
> 适用仓库：`D:\VS_Program\OrcaSlicer`（Visual Studio 18 2026 / x64 / MSVC）
> 目的：在不重编依赖的前提下构建 **RelWithDebInfo**，并让依赖构建过程**不访问 GitHub**
>
> 本文是对话过程的整理稿，其中的"工作区改动审查"一节基于当时的 `git diff`；若之后又改过文件，请以仓库实际内容为准。

---

## 目录

- [0. 摘要](#0-摘要)
- [1. 背景与目标](#1-背景与目标)
- [2. 关键结论](#2-关键结论)
- [3. 构建系统事实](#3-构建系统事实)
- [4. 本机环境现状](#4-本机环境现状)
- [5. 推荐流程：构建 RelWithDebInfo](#5-推荐流程构建-relwithdebinfo)
- [6. 依赖从哪里下载](#6-依赖从哪里下载)
- [7. 离线改造方案](#7-离线改造方案)
- [8. cmd 下的传参方式](#8-cmd-下的传参方式)
- [9. 工作区改动审查](#9-工作区改动审查)
- [10. 操作陷阱](#10-操作陷阱)
- [11. 验证清单](#11-验证清单)
- [12. 命令速查](#12-命令速查)
- [附录 A：缓存中的源码包清单](#附录-a缓存中的源码包清单)

---

## 0. 摘要

1. **OrcaSlicer 不支持 Conan**，依赖由 `deps/` 下的 ExternalProject 超构建管理；用 Conan 替代是不可行的大工程，而且没必要。
2. **RelWithDebInfo 不重编依赖**：它复用 Release 依赖树 `deps\build`，官方脚本原生支持 `--config relwithdebinfo`。
3. 依赖下载只有三类：**URL 归档**（约 30 个，已缓存在 `deps\DL_CACHE`）、**2 个 git clone**（wxWidgets、DataChannel）、**configure 期的 uv**。
4. 离线化只需处理这两个 git 依赖 + uv，其余靠"缓存 + SHA256 命中即跳过"的官方机制。
5. 一句话命令（本机、零参数、零下载）：
   ```bat
   build_win.bat -s --config relwithdebinfo
   ```

---

## 1. 背景与目标

- 初始诉求：用 Conan 编译一个 RelWithDebInfo 版本，因为"依赖编译非常耗时间"。
- 真实痛点：项目在编译依赖时需要从 GitHub 下载源码/归档，网络不稳导致失败。
- 最终目标：
  - 能稳定产出 RelWithDebInfo 构建；
  - 依赖构建过程不访问 GitHub；
  - 尽量不依赖命令行参数或环境变量。

---

## 2. 关键结论

### 2.1 不需要 Conan

| 事实 | 证据 |
| --- | --- |
| 仓库没有任何 Conan 配置 | 无 `conanfile.py`；在 `*.md/*.bat/*.cmake/*.py/*.txt/*.json/*.yml` 中搜不到 `conan` |
| 依赖由 ExternalProject 超构建管理 | `deps/CMakeLists.txt`、`deps/<名字>/<名字>.cmake` |
| 依赖发现方式是 `CMAKE_PREFIX_PATH` | `CMakeLists.txt:457-486` 从 `DEP_BUILD_DIR` 推导 `<deps>/OrcaSlicer_dep/usr/local` |
| 配置映射已内建 | `CMakeLists.txt:825-826` 把 `RelWithDebInfo` 映射到 `Release` 导入目标 |

若真要做 Conan 化，需要：为 30+ 依赖写 recipe、复刻全部补丁与非标准选项（wxWidgets 的 `TARGET_CPU`、Boost toolset、TBB 的 `/GL`、OCCT/OpenVDB/OpenCV 等）、再改主工程的 `DEP_BUILD_DIR`/前缀路径/DLL 复制逻辑。工作量远大于编一次依赖，且每次同步上游都要维护。上游 PrusaSlicer 虽已 Conan 化，但依赖集与目录布局不同，无法直接搬用。

### 2.2 RelWithDebInfo 不重编依赖

`build_win.bat` 中的配置映射表：

| 构建 | 切片器目录 | 依赖目录 |
| --- | --- | --- |
| Release | `build\` | `deps\build\` |
| Debug | `build-dbg\` | `deps\build-dbg\`（唯一需要单独编依赖的配置，因为用 `/MDd`） |
| **RelWithDebInfo** | `build-dbginfo\` | **`deps\build\`（复用 Release）** |
| MinSizeRel | `build-minsize\` | `deps\build\` |

对应源码：`build_win.bat:99-113`（`cfg_dep_relwithdebinfo=build`）。所以只要 `deps\build\OrcaSlicer_dep\usr\local` 存在，RelWithDebInfo 就是"只编切片器"。

---

## 3. 构建系统事实

### 3.1 官方构建脚本

`build_win.bat` 位于仓库根，可从任意 shell、任意目录运行（脚本自己 `cd` 到仓库根并调用 `VsDevCmd`），不需要"x64 Native Tools 命令提示符"，但用它也没问题。

常用参数：

| 参数 | 作用 |
| --- | --- |
| `-d` / `-s` / `-ds` | 编依赖 / 编切片器 / 两者 |
| `--config <name>` | `release`（默认）、`debug`、`relwithdebinfo`、`minsizerel` |
| `-l` / `-x` | clang-cl / Ninja Multi-Config |
| `-t <target>` | 只编某个依赖，如 `dep_Boost` |
| `--deps-dir <path>` | 指定依赖树 |
| `--build-dir <path>` | 指定切片器构建目录 |
| `--no-configure` | 跳过 configure，仅增量编译 |
| `--no-gettext` | 跳过翻译生成 |
| `-j <n>` | 限制并行数 |
| `-c` | 清空本次要构建的树 |
| `-D` | 干跑，只打印命令 |
| `--tests` / `--run-tests` | 编测试 / 编并运行测试 |

### 3.2 RelWithDebInfo 在本项目中的真实含义

`CMakeLists.txt:737-769` 会主动改这个配置：

- `/O2` → `/Od`（关闭优化）
- `/Ob1` → `/Ob0`（关闭内联）
- 追加 `/RTC1`（运行时检查）

也就是说，本项目的 RelWithDebInfo 是"**带符号、但完全不优化**"的构建。影响：

- 断点、单步、变量查看准确，适合调试；
- 运行明显变慢（切片耗时可能翻倍以上）；
- 编译时间不会比 Release 短；
- **不适合作性能对比**；
- Release 本身也带 `/Zi` 与 PDB（`SLIC3R_MSVC_PDB`），如果只是要看调用栈/崩溃现场，Release 足够。

---

## 4. 本机环境现状

2026-11-28 实测：

| 检查项 | 结果 |
| --- | --- |
| `deps\build\OrcaSlicer_dep\usr\local` | 存在（Release 依赖完整） |
| `build\` 树 | 已配置：VS 18 2026、x64、`DEP_BUILD_DIR=deps/build` |
| `build\src\Release\orca-slicer.exe` | 存在 |
| `build\src\RelWithDebInfo\` | 只有 DLL 副本，无可执行文件 |
| `build-dbginfo\` | 不存在 |
| `deps\build-dbg\` | 不存在（Debug 才需要） |
| `deps\DL_CACHE` | 37 个文件 / 702 MB |
| `D:\Slicer_Offline\DL_CACHE` | 37 个文件（副本） |
| `D:\Slicer_Offline\src\dep_wxWidgets` | HEAD `b44c39c1...`，3 个子模块齐全 |
| `D:\Slicer_Offline\src\dep_DataChannel` | HEAD `v0.24.5`，5 个子模块齐全 |
| `D:\Slicer_Offline\uv\uv.exe` | 存在（约 31.8 MB） |

---

## 5. 推荐流程：构建 RelWithDebInfo

### 第 1 步：确认依赖树（只读）

```powershell
Test-Path D:\VS_Program\OrcaSlicer\deps\build\OrcaSlicer_dep\usr\local\lib
```

返回 `True` 即可跳过 `-d`。这一步是整个方案省时间的判断点。

### 第 2 步：配置 + 编译

```bat
cd /d D:\VS_Program\OrcaSlicer
build_win.bat -s --config relwithdebinfo
```

内部依次做：

1. 解析配置：`CMAKE_BUILD_TYPE=RelWithDebInfo`，切片器目录 `build-dbginfo`，依赖目录 `deps\build`；
2. 生成器 `Visual Studio 18 2026`、`-A x64`；
3. 因目录名与依赖目录名不同，显式传 `-DDEP_BUILD_DIR=<repo>\deps\build`（`build_win.bat:575-577`）；
4. `cmake -B build-dbginfo ... -DORCA_TOOLS=ON -DBUILD_TESTS=OFF -DCMAKE_BUILD_TYPE=RelWithDebInfo`；
5. `cmake --build build-dbginfo --config RelWithDebInfo`（真正耗时部分）；
6. 运行 `scripts\run_gettext.bat` 生成翻译（可加 `--no-gettext` 跳过）。

常用附加项：`-j 8`（内存吃紧时）、`--no-gettext`、`-D`（干跑预览命令）。

### 第 3 步：产物

```text
build-dbginfo\src\RelWithDebInfo\orca-slicer.exe
build-dbginfo\src\RelWithDebInfo\*.pdb
build-dbginfo\OrcaSlicer.slnx
```

可直接运行（同目录带 `resources`），或 VS 打开 `.slnx`，配置选 `RelWithDebInfo`，启动项选 `OrcaSlicer_app_gui`（不要选 `(Install)`）。

### 第 4 步：日常增量

```bat
build_win.bat -s --config relwithdebinfo --no-configure
```

### 备选：复用现有 `build\` 树

`build\` 是多配置生成器，`RelWithDebInfo` 已在 `CMAKE_CONFIGURATION_TYPES` 中：

```bat
cmake --build build --config RelWithDebInfo --target ALL_BUILD -- -m
```

省一次 configure，但产物与 Release 混在同一树；与 `build-dbginfo` 二者选一即可。

---

## 6. 依赖从哪里下载

依赖由 `deps/CMakeLists.txt:167-251` 的 `orcaslicer_add_cmake_project()` 生成 ExternalProject，下载行为分为三类。

| 类型 | 内容 | 落盘位置 |
| --- | --- | --- |
| URL 归档 | 约 30 个包（Boost、OCCT、OpenCV、CGAL、TBB、OpenSSL、FFMPEG 预编译包、python3 各组件等） | `deps\DL_CACHE\<项目>\<文件>`（`deps/CMakeLists.txt:64`） |
| git clone | `wxWidgets`（`deps/wxWidgets/wxWidgets.cmake`）、`DataChannel`（`deps/DataChannel/DataChannel.cmake`） | `deps\<tree>\dep_*-prefix\src\` |
| configure 期直下 | `uv 0.13.7`（`astral-sh/uv` releases，`CMakeLists.txt:203-212`） | `<build>\.uv\0.13.7\uv.exe` |

### 6.1 归档缓存会自动跳过下载

官方生成的下载脚本（`deps\<tree>\dep_X-prefix\src\dep_X-stamp\download-dep_X.cmake`）逻辑是：

```cmake
if(EXISTS "<DL_CACHE>/.../xxx.tar.gz")
  check_file_hash(...)          # 计算 SHA256
  if(hash_is_good)
    return()                    # ← 命中即返回，不发任何网络请求
  endif()
endif()
```

所以"完整缓存 + 版本 pin 不变"就是官方自带的离线机制。

### 6.2 缓存是仓库内目录，会被清理

`deps\DL_CACHE\` 在 `.gitignore` 中（`/deps/DL_CACHE/`），`git clean -xdf` 会删掉它；换一份 checkout 也不会带上。这是"每次都要重下"的常见原因。

### 6.3 Windows 上不存在其他下载点

| 依赖 | 说明 |
| --- | --- |
| GMP / MPFR | 仅非 MSVC 平台构建，Windows 不下载 |
| Qhull | 仅非 MSVC 平台加入 `_dep_list`（`deps/CMakeLists.txt:504-511`） |
| python3 的 nuget 包 / python.org 源码 | 属 URL 归档，已被缓存覆盖 |
| `deps_src/mcut` 的 `FetchContent`（libigl/eigen） | 仅在 `MCUT_TOPLEVEL_PROJECT` 为真时执行；实测 `mcut_IS_TOP_LEVEL=OFF`，且 `MCUT_BUILD_TESTS` 未定义，永不触发 |
| `deps_src/*` 其它 vendored 库 | 仓库内源码，不下载 |

---

## 7. 离线改造方案

### 7.1 总览

| 下载点 | 对策 | 是否改文件 |
| --- | --- | --- |
| 约 30 个 URL 归档 | 复用/重定位 `DL_CACHE`（哈希命中即跳过） | 可选 |
| wxWidgets | `SOURCE_DIR` 指向本地完整检出 | 是 |
| DataChannel | `SOURCE_DIR` 指向本地完整检出 | 是 |
| uv | 本地分支（带 `EXISTS` 守卫） | 是 |

项目本身已有先例：`deps/DataChannel/DataChannel.cmake` 在 Flatpak 下用 `SOURCE_DIR ${DEP_DOWNLOAD_DIR}/DataChannel` 替代 git，注释写明"沙箱无网络"。

### 7.2 uv

在 `CMakeLists.txt` 中，Flatpak 分支之后、下载分支之前（约 166 行后）插入：

```cmake
# A local copy, for builds on a machine that cannot reach GitHub.
if(NOT ORCA_BUNDLED_UV_EXECUTABLE AND EXISTS "D:/Slicer_Offline/uv/uv.exe")
    message(STATUS "Using local uv: D:/Slicer_Offline/uv/uv.exe")
    set(ORCA_BUNDLED_UV_EXECUTABLE "D:/Slicer_Offline/uv/uv.exe")
endif()
```

要点：

- 用**普通 `set()`**，不要 `CACHE ... FORCE`（与 Flatpak 分支一致，避免覆盖用户显式值）；
- 带 `EXISTS` 守卫，文件缺失时自动回退到原下载逻辑；
- 后续 `CMakeLists.txt:248-261` 会照常解析并校验存在性。

替代写法（不改代码）：
- 把 `uv.exe` 放到 `<build>\.uv\0.13.7\` —— 每建一个新目录都要拷一次；
- 改 `ORCA_UV_DOWNLOAD_DIR` 默认值 —— 会隐式共享 `build\` 状态，不推荐。

### 7.3 wxWidgets / DataChannel

准备本地源码（在能上网的机器/时段执行一次，然后整体拷贝）：

```bat
git clone --recursive https://github.com/OrcaSlicer/Orca-deps-wxWidgets D:\Slicer_Offline\src\dep_wxWidgets
cd /d D:\Slicer_Offline\src\dep_wxWidgets
git checkout b44c39c100975a0ac0e46f937aa3f3eae5e18631
git submodule update --init --recursive 3rdparty/catch 3rdparty/pcre 3rdparty/libwebp

git clone --recursive https://github.com/paullouisageneau/libdatachannel D:\Slicer_Offline\src\dep_DataChannel
cd /d D:\Slicer_Offline\src\dep_DataChannel
git checkout v0.24.5
git submodule update --init --recursive
```

改 `deps/wxWidgets/wxWidgets.cmake`，把 `GIT_REPOSITORY/GIT_TAG/GIT_SHALLOW/GIT_SUBMODULES` 换成：

```cmake
if (ORCA_DEPS_LOCAL_SOURCES AND EXISTS "D:/Slicer_Offline/src/dep_wxWidgets/CMakeLists.txt")
    set(_wx_source SOURCE_DIR "D:/Slicer_Offline/src/dep_wxWidgets")
else()
    set(_wx_source
        GIT_REPOSITORY "https://github.com/OrcaSlicer/Orca-deps-wxWidgets"
        GIT_TAG b44c39c100975a0ac0e46f937aa3f3eae5e18631
        GIT_SHALLOW ON
        GIT_SUBMODULES 3rdparty/catch 3rdparty/pcre 3rdparty/libwebp
    )
endif()

orcaslicer_add_cmake_project(
    wxWidgets
    ${_wx_source}
    DEPENDS ${PNG_PKG} ${ZLIB_PKG} ${EXPAT_PKG} ${JPEG_PKG}
    ...
```

改 `deps/DataChannel/DataChannel.cmake`：

```cmake
if (FLATPAK)
    set(_datachannel_source SOURCE_DIR ${DEP_DOWNLOAD_DIR}/DataChannel)
elseif (ORCA_DEPS_LOCAL_SOURCES AND EXISTS "D:/Slicer_Offline/src/dep_DataChannel/CMakeLists.txt")
    set(_datachannel_source SOURCE_DIR "D:/Slicer_Offline/src/dep_DataChannel")
else()
    set(_datachannel_source
        GIT_REPOSITORY https://github.com/paullouisageneau/libdatachannel.git
        GIT_TAG v0.24.5
        GIT_SHALLOW ON
        GIT_SUBMODULES_RECURSE ON
    )
endif()
```

在 `deps/CMakeLists.txt` 的 option 区（约 101 行）加开关：

```cmake
option(ORCA_DEPS_LOCAL_SOURCES "Use local source checkouts instead of downloading" TRUE)
message(STATUS "OrcaSlicer deps local sources: ${ORCA_DEPS_LOCAL_SOURCES}")
```

说明：

- `SOURCE_DIR` 由 `orcaslicer_add_cmake_project` 的 `P_ARGS_SOURCE_DIR` 支持（`deps/CMakeLists.txt:214-217`）；
- 这两个依赖都没有 `PATCH_COMMAND`，共享源码目录不会破坏它（wxWidgets 只在 install 后从源码目录**读取**私有头文件）；
- 代价：`GIT_TAG` 的版本校验消失，需要自行保证本地检出是对应 pin。

### 7.4 归档缓存

- 默认值 `deps/DL_CACHE` 已经完整，可不改；
- 若要抗 `git clean`、或希望"零环境变量"，可把默认值改成离线目录：

```cmake
# deps/CMakeLists.txt:64
set(DEP_DOWNLOAD_DIR D:/Slicer_Offline/DL_CACHE CACHE PATH "Path for downloaded source packages.")
```

### 7.5 离线 kit 目录

```text
D:\Slicer_Offline\
├── DL_CACHE\      ← 从 deps\DL_CACHE 复制（37 个包 / 702 MB）
├── src\
│   ├── dep_wxWidgets\     ← 含 3 个子模块
│   └── dep_DataChannel\   ← 含 5 个子模块
└── uv\uv.exe
```

---

## 8. cmd 下的传参方式

`build_win.bat` 是批处理，读普通环境变量；PowerShell 的 `$env:` 只是示例语法。

**临时（当前窗口）**

```bat
set "ORCA_DEPS_CMAKE_ARGS=-DDEP_DOWNLOAD_DIR=D:/Slicer_Offline/DL_CACHE"
set "ORCA_SLICER_CMAKE_ARGS=-DORCA_BUNDLED_UV_EXECUTABLE=D:/Slicer_Offline/uv/uv.exe"
build_win.bat -d
```

注意：`set "NAME=value"` 整体加引号可避免行尾空格写入值；路径用正斜杠；值里不能有 `&`。

**永久**

```bat
setx ORCA_DEPS_CMAKE_ARGS   "-DDEP_DOWNLOAD_DIR=D:/Slicer_Offline/DL_CACHE"
setx ORCA_SLICER_CMAKE_ARGS "-DORCA_BUNDLED_UV_EXECUTABLE=D:/Slicer_Offline/uv/uv.exe"
```

`setx` 只对之后新开的窗口生效，有 1024 字符上限。清除当前窗口的值：`set "ORCA_DEPS_CMAKE_ARGS="`。

**脚本参数（单值）**

```bat
build_win.bat -d --deps-args "-DDEP_DOWNLOAD_DIR=D:/Slicer_Offline/DL_CACHE"
build_win.bat -s --config relwithdebinfo --slicer-args "-DORCA_BUNDLED_UV_EXECUTABLE=D:/Slicer_Offline/uv/uv.exe"
```

限制：一次只能带一个 `-D`（重复传递会覆盖），值不能含空格。

**全文件化**

若把开关与缓存路径都写进 CMake 文件（第 7 节），则构建时不需要任何参数或环境变量，仅需 uv 路径（也写进 `CMakeLists.txt`）。

---

## 9. 工作区改动审查

当时的 `git diff` 共 4 个文件：

| 文件 | 改动 | 评价 |
| --- | --- | --- |
| `CMakeLists.txt` | +5：本地 uv 分支（`EXISTS` 守卫 + 普通 `set`） | 正确 |
| `deps/CMakeLists.txt` | +2：`option(ORCA_DEPS_LOCAL_SOURCES ... TRUE)` 与状态打印 | 正确 |
| `deps/DataChannel/DataChannel.cmake` | +4：`elseif (ORCA_DEPS_LOCAL_SOURCES)` 分支，FLATPAK 分支保留 | 正确 |
| `deps/wxWidgets/wxWidgets.cmake` | -4/+1：`GIT_*` 换成 `SOURCE_DIR` | 生效但无条件 |

遗留问题（建议）：

1. **wxWidgets 未门控**：`SOURCE_DIR` 无条件生效，`ORCA_DEPS_LOCAL_SOURCES` 对它无效，且其他平台会因 `D:/` 路径失败 → 按 7.3 的 `if/else` 包裹。
2. **缺存在性守卫**：两个分支在目录缺失时会直接 configure 失败 → 加 `AND EXISTS .../CMakeLists.txt` 自动回退。
3. **缓存仍在仓库内**：`deps/DL_CACHE` 被 gitignore，易被清理 → 把默认值指到 `D:\Slicer_Offline\DL_CACHE`（可选）。

其他：`speed_options.tsv` 是未跟踪文件，与本次改动无关。

---

## 10. 操作陷阱

### 10.1 不要对现有 `deps\build` 重跑 `-d`

把依赖从 `GIT_REPOSITORY` 改成 `SOURCE_DIR` 后，已有子构建的缓存仍指向旧 clone：

```text
dep_wxWidgets-prefix\src\dep_wxWidgets-build\CMakeCache.txt
  CMAKE_HOME_DIRECTORY = .../deps/build/dep_wxWidgets-prefix/src/dep_wxWidgets
dep_DataChannel-prefix\src\dep_DataChannel-build\CMakeCache.txt
  CMAKE_HOME_DIRECTORY = .../deps/build/dep_DataChannel-prefix/src/dep_DataChannel
```

重新 configure 会报 "source directory ... does not match ... used to generate cache"。处理：

```bat
REM 只清这两个依赖（保留其它）
rmdir /S /Q deps\build\dep_wxWidgets-prefix
rmdir /S /Q deps\build\dep_DataChannel-prefix
build_win.bat -d
```

或者干脆不动现有树，用新树验证（见第 11 节）。现有 `deps\build` 已是完成态，Release/RelWithDebInfo 都能直接用。

### 10.2 不要用 `-d --config relwithdebinfo`

这会用 RelWithDebInfo 重新配置依赖：`deps/CMakeLists.txt:113-115` 自动打开 `ORCA_INCLUDE_DEBUG_INFO`，并把 `CMAKE_C_FLAGS_RELEASE` 换成 RelWithDebInfo 的 flags，等于全量重编依赖。

### 10.3 `option()` 只提供默认值

已缓存的条目优先。若某树缓存里已有 `ORCA_DEPS_LOCAL_SOURCES=OFF`，改 CMakeLists 不生效，需要删缓存项或显式 `-D`。

### 10.4 哈希不匹配会删文件

不要手工修改/重新打包 `DL_CACHE` 里的归档，否则触发 `File already exists but hash mismatch. Removing...`，然后重新联网下载。

### 10.5 升级上游后要同步

`git pull` 后依赖版本可能变化 → 新的归档文件名不在缓存里；wxWidgets/DataChannel 的本地检出也需要手动 `git fetch` 到新 pin，因为 `SOURCE_DIR` 不再校验版本。

### 10.6 `-c` 只删构建树

`-c` 删除 `deps\<tree>` / `build*`，不动 `DL_CACHE`；清理后重建不会重新下载（缓存命中）。

---

## 11. 验证清单

**1）确认 configure 用的是本地 uv**（断网后执行）：

```bat
build_win.bat -s --config relwithdebinfo
```

应出现 `-- Using local uv: D:/Slicer_Offline/uv/uv.exe`，且**不再**出现 `Downloading uv 0.13.7 from https://github.com/...`。

**2）确认依赖不再生成 git 步骤**（新树）：

```bat
build_win.bat -d --config debug --deps-dir deps\offline-test -t dep_DataChannel
dir /b deps\offline-test\dep_DataChannel-prefix\tmp\*gitclone* 2>nul
```

理想结果是"文件未找到"——`gitclone.cmake` 只在配置了 `GIT_REPOSITORY` 时生成。

**3）确认归档走的是哪个缓存**：

```bat
findstr /c:"DL_CACHE" deps\offline-test\dep_Boost-prefix\src\dep_Boost-stamp\download-dep_Boost.cmake
```

**4）确认开关进了缓存**：

```bat
findstr ORCA_DEPS_LOCAL_SOURCES deps\build\CMakeCache.txt
```

**5）干跑预览命令**：

```bat
build_win.bat -D -d --config debug
```

---

## 12. 命令速查

```bat
REM 本机构建 RelWithDebInfo（依赖复用，零下载）
build_win.bat -s --config relwithdebinfo

REM 增量重建
build_win.bat -s --config relwithdebinfo --no-configure

REM 新机器：先取依赖包，再构建（依赖零编译）
build_win.bat -s --deps-dir D:\Slicer_Offline\deps-build

REM 打包已编译依赖（在原机器上）
build_win.bat -p

REM 只重编一个依赖
build_win.bat -d -t dep_Boost

REM 离线验证（新树 + 单目标）
build_win.bat -d --config debug --deps-dir deps\offline-test -t dep_DataChannel

REM 清理某个树的依赖
build_win.bat -d -c
```

```powershell
# 判断是否需要编依赖
Test-Path D:\VS_Program\OrcaSlicer\deps\build\OrcaSlicer_dep\usr\local\lib
```

---

## 附录 A：缓存中的源码包清单

`deps\DL_CACHE`（37 个文件 / 702 MB，含历史版本残留，只有文件名与当前 pin 一致且哈希匹配的才会被使用）：

| 项目 | 文件 |
| --- | --- |
| Assimp | `v5.4.3.tar.gz` |
| Blosc | `v1.17.0_tm.zip` |
| Boost | `boost-1.84.0.tar.gz` |
| Cereal | `v1.3.0.zip` |
| CGAL | `CGAL-6.2.1.zip` |
| CURL | `curl-8_23_0.zip`（另有旧 `curl-7_75_0.zip`） |
| Draco | `1.5.7.zip` |
| Eigen | `eigen-5.0.1.zip` |
| EXPAT | `expat-2.10.0.tar.gz` |
| FFMPEG | `ffmpeg-n7.0.3-33-g887d4b4919-win64-orca-shared-7.0.zip` |
| FREETYPE | `freetype-2.12.1.tar.gz` |
| GLFW | `3.4.zip` |
| JPEG | `3.2.0.zip` |
| libnoise | `1.0.zip` |
| NLopt | `v2.5.0.tar.gz` |
| OCCT | `V8_0_1.zip` |
| OpenCV | `4.14.0.tar.gz`（另有旧 `4.6.0.tar.gz`） |
| OpenEXR | `v2.5.5.zip` |
| OpenSSL | `openssl-3.5.9.tar.gz`（另有旧 `OpenSSL_1_1_1w.tar.gz`） |
| OpenVDB | `a68fd58d0e2b85f01adeb8b13d7555183ab10aa5.zip` |
| PNG | `v1.6.59.zip`（另有旧 `v1.6.35.zip`） |
| python3 | `Python-3.12.13.tar.xz`、`pythonx86.3.13.16.zip`、`cpython-source-deps-{bzip2-1.0.8,sqlite-3.49.1.0,xz-5.2.5,zlib-1.3.1}.zip`、`cpython-bin-deps-{libffi-3.4.4,openssl-bin-3.0.16.2}.zip` |
| SLVS | `4d8704523e4bf212fadf5189f92484244f670fea.zip` |
| TBB | `v2021.5.0.zip` |
| wxInspector | `v1.0.0.zip` |
| ZLIB | `v1.2.13.zip` |

> 需要补某个包时，看对应 `<tree>\dep_X-prefix\src\dep_X-stamp\download-dep_X.cmake`，里面写明了精确 URL 与 SHA256。

---

*文档结束。*
