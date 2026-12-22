# NTG1 Disc Builder: specification of the end-user app (ROADMAP M8)

December 2, 2026. This is the design of a new application that guides a user
from their original navigation DVD to a new ISO with the regions they choose.
It is separate from the existing tools: `ntg1/` stays the library and CLI,
`viewer/` stays the developer's inspection tool. The step-by-step build plan
is in [APP-PLAN.md](APP-PLAN.md). Version 1 (sections 1–10) is implemented
in `ntg1app/` (Dec 6); section 11 is planned. Section 12, whole regions
rebuilt from OpenStreetMap (the first version with OSM data), is in the app
as an experimental choice since Dec 6, and since Dec 21 it is the app's only
kind of build (§12.6): whole Europe, chosen countries from OpenStreetMap, in
the app's own window.

Working title: **NTG1 Disc Builder**. Python package: `ntg1app`.

## 1. What the app can do in version 1, and what it can't

The app only offers what the `ntg1` backend can do today.

**It can:**
- Open a V19 image (`ED722`, NAVTEQ Q2/2017 Europe) and check it against the
  vendor MD5 manifest.
- Show the disc's 16 map regions on a map, with countries and sizes.
- Build a new ISO that keeps only the selected regions
  (`ntg1/subset.py`, [SUBSETS.md](SUBSETS.md)): road data cut and block
  numbers compacted, detailed map tiles of other areas blanked, other
  countries removed from destination entry's country lists. The navigation
  software and GPS archives are carried unchanged (brick-risk rule).
- Check the result: re-open it, verify the manifest, optionally run the
  thorough read-back checks.
- **Experimental, since Dec 6:** the same selection of whole regions with
  every country in them **rebuilt from OpenStreetMap** (routing, map
  display, destination entry), the extracts downloaded on the user's click
  (§12). Tried end to end for region 3 (Luxembourg) only.

**It can't, because the backend can't yet:**
- **Build every region from OpenStreetMap for sure.** A region other than 3
  is an attempt: a country whose destination entry outgrows its blocks is not
  handled, and a large region takes hours and up to about 11 GB of memory
  (ROADMAP M6/M6b, [COUNTRIES.md](COUNTRIES.md)). POIs, places and
  postcodes stay the original's. The image carries the ODbL notice
  `OSM_LICENSE.TXT` (Dec 11, [ODBL.md](ODBL.md)); it holds the user's
  original disc's content too, so it is for the user's own use (§12).
- Select single countries inside a region (eastern Europe, UK/Ireland,
  Italy/Greece … are one region each). Decided Dec 6: the first version
  with OSM data offers whole regions too, every country in them from OSM;
  countries inside a region come after it.
- Shrink the destination-entry database (it keeps its 797 MB).
- Leave out kinds of data inside a kept region: POIs or chosen POI
  categories, house numbers, map-display detail (planned, §11).
- Handle other disc versions (V16 `ED423` opens in the library but the subset
  builder is written for `ED722`).
- Burn the disc.

**The discs this app makes have not been tested on a head unit yet.** (Dec
4: a burned unmodified disc and two edited test discs load; the region
subset discs are not tried.) The app must say so on its first screen and on
the result screen, until the subset tests in
[HARDWARE-TESTS.md](HARDWARE-TESTS.md) have passed.

### 1.1 Source disc, car and disc identity (Dec 21)

- **Source disc: the Europe V19 DVD** (2017/2018, database `ED722`,
  navigation software 3067), recommended and the only one the builder reads
  today. **V16** (`ED423`) carries byte-identical navigation software, GPS
  and voice archives, so it is the oldest version that could become a
  source, but the builder is written around `ED722` and the app refuses V16
  as "not supported yet" (supporting it is a future step). V17 and V18 have
  not been checked.
- **Europe only.** Discs for other parts of the world (North America and
  others) have their own map releases; supporting one needs a contributor
  who owns that disc to help and to test the builds in their car.
- **Head unit:** no particular version. The new disc carries the navigation
  software of the disc it was built from, unchanged, so a car that runs the
  source disc runs the new one.
- **Every map gets its own disc identity.** The unit recognises a disc by
  its database stamp (`XACDB HEADER` +0x28 and the GDB's copy,
  [FORMAT.md](FORMAT.md) "Database stamp") and its FLDB archive IDs, and
  keeps the data it loaded across a disc change while they stay the same.
  Early test discs kept V19's: the unit took v7 for v6 and could not read
  it, and v6/v7b were routed on the previous disc's tiles and restarted on
  the first routes ([HARDWARE-TESTS.md](HARDWARE-TESTS.md)). Both build
  paths (`ntg1app/osm.py`, `ntg1app/pipeline.py`) write through
  `DiscBuilder.write`, which gives every archive whose members changed a new
  ID and the database a new stamp, both derived from the map content
  (`keep_archive_ids` / `keep_database_stamp` are never set by the app). A
  changed map always gets a new identity; the same map built again gets the
  same one, which is safe because the data is the same. The build log shows
  the stamp (`database stamp …`, `DiscBuilder.database_stamp`). The new IDs
  are confirmed in the car (v7b loads); the stamp's effect on the first
  routes is not yet, so the guide keeps "make the first route a long one".

## 2. Users and principles

- **Basic user:** owns the car and the original DVD, is not an IT person.
  Needs a linear flow with one decision per screen, plain words, sensible
  defaults, no terminal, no settings required.
- **Advanced user:** wants to see and change what the builder does. Gets an
  **Advanced** switch in the header that reveals extra options and details on
  the same screens (no separate mode, no different flow).
- The app never changes or overwrites the source image, never overwrites an
  existing file, and writes outputs only where the user chose.
- The app works **offline**. It loads nothing from the network: no CDN, no
  map tiles, no telemetry. The preview map is drawn from the user's own
  disc. The one exception is the download of OpenStreetMap extracts, only
  on the user's click (§12.4).
- Every long step shows progress, can be cancelled, and survives closing the
  window (the job keeps running; reopening shows it).
- One implementation of each rule: the app calls `ntg1` functions and never
  re-implements format logic. The same selection must give the same bytes as
  the CLI (`python3 -m ntg1 subset`).

## 3. User flow

Six screens, shown as a stepper at the top: **Start → Your disc → Regions →
Save as → Building → Done**. *Back* is available until the build starts.
Items marked **[adv]** are visible only with the Advanced switch on.

### 3.1 Start

```
+----------------------------------------------------------------------+
| NTG1 Disc Builder                                   [ ] Advanced     |
| (1) Start  (2) Your disc  (3) Regions  (4) Save as  (5) Build  (6) Done
+----------------------------------------------------------------------+
|  Make a navigation DVD with only the regions you need.               |
|                                                                      |
|  You need:  - an image file (.iso) of your original NTG1 Europe DVD  |
|             - about 5 GB of free disk space and 8 GB of memory       |
|                                                                      |
|  [!] Experimental. Discs made with this tool have not yet been       |
|      tested in a car. The navigation software on the disc is         |
|      copied unchanged from your original.                            |
|                                                                      |
|                                              [ Choose my disc  > ]   |
+----------------------------------------------------------------------+
```

A link "How do I make an image of my DVD?" opens a help panel with per-OS
instructions (text only in version 1; reading the drive from the app is a
later milestone, §9).

### 3.2 Your disc

- A file browser (served by the backend, §6.2) with shortcuts: Home, Desktop,
  Documents, Downloads, drives/volumes. Shows folders and `*.iso` files. A
  path field accepts a pasted path. The last used folder is remembered.
- After choosing: job **open** (parse) then **verify** (MD5 of 4.7 GB, a
  progress bar with bytes and time left; instant when cached).
- Result card:

```
|  [ok] Europe V19, 2017/2018 (ED722), navigation software 3067        |
|       4.67 GB, 9 of 9 files match the manufacturer's checksums       |
|       This disc is supported.                                        |
|  [adv] 5,955 members, 2,905 map tiles, manifest W211_High_…md5       |
|  [adv] [ Verify again, ignoring the cache ]                          |
|                                        [ < Back ]   [ Continue > ]   |
```

- Then job **analyse** runs automatically (reads which ground each tile
  owns; cached per disc, §7). *Continue* is enabled when it has finished.
- Errors in plain words (§8): not an ISO, not an NTG1 disc, unsupported
  version, damaged or incomplete image (checksum mismatch names the file).

### 3.3 Regions

```
+--------------------------------------+-------------------------------+
|                                      | Regions            [All][None]|
|        (map of Europe, drawn         | [x] France, Monaco, Andorra   |
|         from the disc; selected      |                       438 MB  |
|         regions in colour, others    | [x] Belgium            38 MB  |
|         grey; country borders;       | [ ] Austria            60 MB  |
|         click a region to toggle,    | [ ] Eastern Europe            |
|         hover shows its name)        |     (15 countries)    252 MB  |
|                                      | ...                           |
|                                      +-------------------------------+
|                                      | New disc: about 2.4 GB        |
|                                      | [#########.......] of 4.7 GB  |
|                                      | 9 countries, 941 map tiles    |
+--------------------------------------+-------------------------------+
| [adv] Options                                                        |
|   [x] Blank the detailed map outside the selection (map display)     |
|   [x] Remove other countries from destination entry                  |
|   [ ] Leave out the padding sector at the end of the image           |
|   [ ] Show detailed-map coverage on the map                          |
|                                        [ < Back ]   [ Continue > ]   |
+----------------------------------------------------------------------+
```

- The map and the list are two views of one selection. Hovering a list row
  highlights the region on the map and the other way round.
- A region row shows its countries (names from a static table by NAVTEQ
  code; more than four countries collapse to "N countries" with the full
  list on expand) and its road-data size.
- The size meter updates after each change (debounced, §6.5). It is an
  estimate ("about"). Every subset is smaller than the original, so the
  meter can never go over; it shows what is saved.
- *Continue* needs at least one region. With all 16 selected the app says
  the result will be a plain copy of the original.
- A short note under the map explains the three effects of leaving a region
  out: no routing there, the map is empty there at close zoom (overview
  stays), and its countries are not offered in destination entry.
- **[adv]** table columns: region number, tiles, vector blocks; the three
  options above map one-to-one to backend switches (§5.3); the coverage
  overlay hatches the map tiles that will be blanked.

### 3.4 Save as

- Folder (same file browser, folders only) and file name. Default folder:
  the source image's folder if writable, else Documents. Default name:
  `NTG1-<codes>-<yyyymmdd>.iso`, e.g. `NTG1-FR-BE-NL-LU-CH-DE-20261202.iso`
  (region country codes, at most 8, then `+N`).
- Checks before *Build*: the file does not exist; the folder is writable;
  free space ≥ estimate + 5 %; free memory warning under 8 GB (§5.5).
- **[adv]** `[x] Check the written image (checksums)` (default on),
  `[ ] Thorough check (slow)`: block numbers and border links, map tiles,
  destination lists.
- A summary of what will happen, then **[ Build ]**.

### 3.5 Building

- One overall progress bar, the current phase in words, time elapsed and an
  estimate of time left, **[ Cancel ]** (asks to confirm; removes the partial
  file).
- Phases: *Road data* → *Map display* → *Destination entry* → *Writing the
  image* → *Checking the image* (→ *Thorough check*).
- **[adv]** a live log (phase lines, counts, timings).
- Closing the window does not stop the build. Reopening the app shows this
  screen again.

### 3.6 Done

```
|  [ok] Your disc image is ready.                                      |
|       /Users/…/NTG1-FR-BE-NL-LU-CH-DE-20261202.iso   2.40 GB         |
|       Checked: 9 of 9 files match their checksums.                   |
|                                                                      |
|  Kept: France, Monaco, Andorra, Belgium, …  (941 map tiles)          |
|  Left out: 29 countries                                              |
|                                                                      |
|  [ Show in folder ]   [ Save report ]   [ Make another ]             |
|                                                                      |
|  Next: burn the file to a DVD as an *image* (not as a file).         |
|  (burning notes: DVD-R, or DVD+R with book type DVD-ROM; low speed;  |
|   read the disc back and compare. Experimental: see the warning.)    |
|  [adv] SHA-256 2011cd32…   Equivalent command:                       |
|        python3 -m ntg1 subset <iso> <out> 0,1,2,3,5,14               |
```

On failure the screen shows what failed in plain words, the technical
message under **[adv]**, and *Back to Regions*.

## 4. Architecture

```
+-------------------- one process (Python) ---------------------------+
|                                                                     |
|  ntg1app.server      HTTP on 127.0.0.1:<random port>, token-guarded |
|     |  JSON API /api/...        static files /  (ntg1app/web)       |
|     v                                                               |
|  ntg1app.service     Session: disc, analysis, settings, one Job     |
|     |                 (framework-free, unit-tested without HTTP)    |
|     v                                                               |
|  ntg1app.jobs        worker thread, progress, cancel, log           |
|  ntg1app.analysis    regions, ownership cells cache, preview, size  |
|     |                                                               |
|     v                                                               |
|  ntg1 (existing library)   core.Disc, subset, subset_gdb,           |
|                            subset_lit, build.DiscBuilder            |
+---------------------------------------------------------------------+
        ^
        |  http://127.0.0.1:<port>/?t=<token>
        v
  UI: plain HTML + CSS + JavaScript modules, shown in the app's own
  window (pywebview, since Dec 21) or, without one, the default browser
```

### 4.1 Technology choices

| Part | Choice | Why |
|---|---|---|
| Backend | The existing `ntg1` package, plus a thin `ntg1app` package | Required. No format logic is duplicated. |
| HTTP server | Python standard library (`http.server.ThreadingHTTPServer`) | No dependency to bundle or to break on an unusual platform; the API has about 15 routes. Tests run anywhere Python runs. |
| UI | HTML, CSS and JavaScript ES modules, **no build step, no framework, no CDN** | Runs in any browser engine on every platform and CPU. Nothing to install to develop it. The implementing agent can open and check it in a browser pane. Six screens don't need a framework. |
| Window | Own window with `pywebview` since Dec 21 (§12.6), the user's default browser where there is none (version 1 used only the browser) | The browser is the one UI host that exists on macOS, Windows and Linux on both x86-64 and ARM without extra system packages. `pywebview` needs WebView2/.NET on Windows and WebKitGTK or Qt on Linux, so it is an add-on with a fallback, not the base. |
| Progress | Polling `GET /api/job` every 500 ms | Simpler and more robust than server-sent events; one job at a time. |
| Packaging | PyInstaller (one-folder), built natively per OS and CPU in CI | Produces a double-click app without a Python install. PyInstaller cannot cross-compile, so there is one CI runner per target (§10). |
| Third-party Python | `numpy` only (already needed by `ntg1/subset_gdb.py`) | Wheels exist for all six targets. |

Rejected: **Electron/Tauri with a Python sidecar** (two runtimes, a Rust or
Node toolchain, a second packaging system, for no gain here); **Qt
(PySide6)** (good native result, but the UI is much harder for an agent to
build and check, and harder to restyle; the user asked for a Python
*backend*, which fits a web UI); **Flask** (fine, but an avoidable
dependency: the viewer needs it, the app's API is small enough without).

### 4.2 Python version

The developer machine runs Python 3.8 (`pyenv`), packaged builds use 3.12.
All `ntg1app` code must run on 3.8: `from __future__ import annotations`
in every module, no `match`, no `X | Y` evaluated at runtime, no
`str.removeprefix`, no `dict | dict`.

### 4.3 Local server safety

The server can read folders and write large files, so it must not be
drivable by another web page or another machine:
- Bind `127.0.0.1` only, on a free port chosen by the OS.
- A random token (`secrets.token_urlsafe(24)`) is generated at start and
  passed in the launch URL. Every `/api/` request must carry it (header
  `X-NTG1-Token`; image URLs may use `?t=`). Missing or wrong → 403.
- Reject requests whose `Host` header is not `127.0.0.1:<port>` or
  `localhost:<port>` (DNS rebinding).
- No CORS headers. Responses carry `Content-Security-Policy: default-src
  'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'` and
  `Cache-Control: no-store` for `/api/`.
- Static files are served only from `ntg1app/web` (resolved path must stay
  inside it).

### 4.4 Lifecycle

- Start: pick port and token, start the server thread, open the window
  (§12.6; the browser without one) at the launch URL, print the URL to the
  console (when there is one).
- The UI sends `POST /api/ping` every 10 s. On `pagehide` it sends
  `navigator.sendBeacon("/api/bye")`.
- Quit when: the user clicks **Quit**; or `bye` was received, no ping
  followed within 15 s (so a reload does not quit) and no job is running; or
  nothing was requested for 30 minutes and no job is running. Never quit
  while a job runs.
- Second launch while one runs: a lock file in the cache folder holds port
  and token; the new process opens a window (or the browser) at the running
  instance and exits.

## 5. Backend contract

### 5.1 Functions the app calls (exist today)

| Need | Call |
|---|---|
| Open an image | `ntg1.core.Disc(path, require_full_integrity=False)`; errors are `InvalidError`, `ValueError`, `OSError` |
| Verify the manifest | `Disc.verify_full_integrity(use_cache=True)`; result `verifiedMD5Count`, `expectedMD5` |
| Tile table and regions | `ntg1.subset.tile_table(disc)`, `ntg1.subset.regions(disc, table)` |
| Selection | `ntg1.subset.Subset(keep_regions, table)`: `.keep`, `.bmap`, `.country_codes()` |
| Build | `ntg1.subset.builder(disc, keep_regions, progress, gdb, lit)` → `(DiscBuilder, Subset)`, then `DiscBuilder.write(path, keep_trailing)` → SHA-256 |
| Ground ownership | `ntg1.subset_gdb.ownership(...)`, `blank_tiles(...)` |
| Checks | `Disc(out).verify_full_integrity(use_cache=False)`; `subset.check`, `subset_gdb.check`, `subset_lit.check` |

### 5.2 Small additions the app needs in `ntg1` (milestone A0)

All additive; defaults keep today's behaviour and bytes. Exact signatures
are in [APP-PLAN.md](APP-PLAN.md).

1. **Progress and cancel hooks.** Optional `progress` callbacks on
   `Disc.verify_full_integrity`, `DiscBuilder.write`, `subset.builder`,
   `subset_gdb.cut`, `subset.check`. A callback may raise to cancel; the
   library must leave no partial output behind (`write` already removes its
   `.partial` file).
2. **Ownership in two steps.** `subset_gdb.raster_cells()` reads every
   tile's `RASTERINFOS` once (the slow part) and returns grid cells per
   tile; `ownership_from_cells()` turns them into the kept/removed tables
   for a selection (fast). `ownership()` becomes their composition with
   identical results. The cells are what the app caches and draws.
3. **Size estimate.** `subset.estimate_size()`: the image size for a
   selection from member sizes alone (FLDB layout is `align(table) +
   Σ align(member)`), without rewriting anything.
4. **Disc profile.** `subset.supported(disc)`: whether the subset builder
   can handle this disc, with a reason.

### 5.3 Advanced options → backend switches

| Option (default) | Backend |
|---|---|
| Blank the detailed map outside the selection (on) | `builder(gdb=True)` |
| Remove other countries from destination entry (on) | `builder(lit=True)` |
| Leave out the trailing padding sector (off) | `write(keep_trailing=False)` |
| Verify again, ignoring the cache | `verify_full_integrity(use_cache=False)` |
| Check the written image (on) | `Disc(out).verify_full_integrity(use_cache=False)` |
| Thorough check (off) | `subset.check`, `subset_gdb.check`, `subset_lit.check` |

No other tweak exists in the backend, so no other is offered. Options for
the *content* of kept regions (POIs and others) are planned in §11; they
need backend work and hardware tests first.

### 5.4 Build pipeline

With *Map data: OpenStreetMap* the build is `ntg1app/osm.py` instead (§12).

One function in `ntg1app/pipeline.py` runs the build as named phases; each
phase reports progress and can be cancelled between units of work:

```
plan      Subset(keep_regions, table); checks (space, output path)
xac       rewrite kept road-data members, remove the others
[osm]     reserved: replace tiles from OpenStreetMap (not in version 1)
gdb       blank map tiles (if enabled)
lit       cut country lists (if enabled)
write     stream the image to <out>.partial, rename when complete
verify    re-open, manifest MD5s (if enabled)
deep      thorough checks (if enabled)
```

`plan`…`lit` are `subset.builder()`; `write` is `DiscBuilder.write()`.
The `[osm]` slot is where a later version adds generated tiles to the same
`DiscBuilder` before `write`.

### 5.5 Resources (measured on the V19 image, regions 0,1,2,3,5,14)

Measured on an Apple-silicon Mac with the image on a network share (local
disks are faster); details in [APP-PLAN.md](APP-PLAN.md) §1.

| Step | Time | Notes |
|---|---|---|
| Verify the source (MD5 of 4.67 GB) | minutes, once | cached per file by `ntg1.core` |
| Analyse (read 2,905 tile rasters) | 80–180 s, once per disc | cached, about 1 MB |
| Estimate for a selection | about 2 s | 7 s more the first time |
| Build, before writing | 331 s | road data, map display, destination entry |
| Build, writing 2.4 GB | 118 s | |
| Check the written image | 1–2 min | MD5 of the output |
| Thorough check | 30–40 min | optional |

- **Memory:** a build peaks at 2.85 GB (rewritten archives are held in
  memory). The app asks for 8 GB of RAM and warns below that.
- **Disk:** the output (never larger than the source) in the chosen folder,
  written as `<name>.partial` and renamed when complete. No other temporary
  files.
- **Deterministic:** the same disc, selection and options give the same
  bytes; the app's result must equal the CLI's (SHA-256).

## 6. HTTP API

JSON in and out, UTF-8. Errors: `{"error": {"code": "...", "message":
"...", "detail": "..."}}` with status 400 (bad request), 403 (token), 404,
409 (wrong state, e.g. a job is running), 500. `code` is a stable key the
UI translates (§8); `detail` is the technical text for the Advanced view.

### 6.1 State

`GET /api/state` → everything the UI needs to draw itself after a reload:

```json
{"app": {"version": "0.1.0", "platform": "darwin", "capacity_bytes": 4700372992},
 "settings": {"advanced": false, "last_source_dir": "...", "last_output_dir": "..."},
 "disc": null,
 "analysis": null,
 "job": null,
 "last_result": null}
```

`disc` after opening: `{"path", "size", "supported": true, "reason": "",
"label": "Europe V19, 2017/2018 (ED722)", "software": "3067", "verified": true,
"manifest_files": 9, "members": 5955, "tiles": 2905, "fingerprint": "…"}`.

`analysis` when ready: `{"ready": true, "regions": [...], "countries":
[...], "preview": {...}}` (§6.4).

`PUT /api/settings` `{"advanced": true}` → stores UI settings.

### 6.2 Files

`GET /api/fs/list?path=<dir>&mode=iso|dir` →

```json
{"path": "/Users/x/Documents", "parent": "/Users/x",
 "roots": [{"name": "Home", "path": "/Users/x"}, {"name": "Desktop", "path": "…"},
           {"name": "Downloads", "path": "…"}, {"name": "Macintosh HD", "path": "/"}],
 "entries": [{"name": "maps", "type": "dir"},
             {"name": "disc.iso", "type": "file", "size": 4670652416}],
 "writable": true, "free_bytes": 123456789012}
```

Folders first, then files, case-insensitive order; hidden entries skipped;
in `iso` mode only `.iso` files are listed, in `dir` mode none. Unreadable
folders return 400 `fs_unreadable`. Roots: home folders that exist, then
`/Volumes/*` (macOS), drive letters (Windows), `/`, `/media/<user>/*`,
`/mnt/*` (Linux).

`POST /api/fs/reveal` `{"path"}` → opens the folder in the system file
manager (`open -R`, `explorer /select,`, `xdg-open` on the folder).

### 6.3 Disc

- `POST /api/disc/open` `{"path", "use_cache": true}` → starts job `open`
  (parse, profile, verify, then analyse). 409 if a job is running.
- `POST /api/disc/close` → forgets the disc and analysis.

### 6.4 Analysis and preview

`GET /api/analysis` → 

```json
{"regions": [{"id": 0, "countries": ["FR", "MO", "AN"], "tiles": 504,
              "road_bytes": 437800000, "blocks": 12345}],
 "countries": [{"code": "FR", "index": 1, "region": 0, "tiles": 502,
                "label_px": [412, 655]}],
 "preview": {"width": 1481, "height": 1263, "km_per_px": 4,
             "url": "/api/preview/countries.png"}}
```

`GET /api/preview/countries.png` → 8-bit greyscale PNG; pixel value 0 = no
map data (sea, outside), otherwise the country's `index` (1…38). North is
up. A country can have no pixel and then has `"label_px": null` (the Vatican:
its ground belongs to an Italian tile); it still appears in its region's
list. The UI colours it by selection and draws borders where neighbouring
pixels differ (§7.2).

### 6.5 Estimate

`POST /api/estimate` `{"regions": [0,1,2,3,5,14], "gdb": true, "lit": true,
"keep_trailing": true, "coverage": false}` →

```json
{"iso_bytes": 2401925120, "source_bytes": 4670652416, "capacity_bytes": 4700372992,
 "tiles": 941, "blocks": 22340, "countries": ["AN","BE","CH","DE","FR","LI","LU","MO","NL"],
 "gdb": {"layer0_blanked": 46937, "layer1_blanked": 6717, "bytes_saved": 755738964},
 "coverage_url": null}
```

Runs synchronously (about 1–8 s, §5.5), serialised by the session lock; 409
while a job runs. With `"coverage": true` it also renders
`/api/preview/coverage.png?sel=<key>`: same grid as the countries image,
value 1 = detailed map kept, 2 = will be blank. Results are cached per
`(regions, gdb)` in memory.

### 6.6 Build and job

- `POST /api/output/check` `{"output_dir", "output_name", "regions", "gdb",
  "keep_trailing"}` → `{"path", "problems": [{"code", "vars"}], "free_bytes",
  "need_bytes", "memory_bytes"}`: the checks of *Save as* without starting
  anything (the UI calls it as the user types).
- `POST /api/build` `{"regions": [...], "output_dir": "...", "output_name":
  "...", "options": {"gdb": true, "lit": true, "keep_trailing": true,
  "verify": true, "deep_check": false}}` → starts job `build`. Folder and
  name travel separately and are joined by the backend, which refuses names
  with path separators (`bad_name`). 400 with a `code` when a
  precondition fails (`output_exists`, `output_not_writable`,
  `not_enough_space`, `no_regions`, `output_is_source`). Request keys the
  server does not know are an error (400 `bad_request`), here and in
  `/api/estimate`, so later additions such as `content` (§11.6) cannot be
  dropped silently.
- `GET /api/job` →

```json
{"id": 3, "kind": "build", "state": "running",
 "phase": "write", "phase_index": 4, "phase_count": 6,
 "done": 1200000000, "total": 2400593920, "fraction": 0.71,
 "elapsed_s": 212, "eta_s": 80, "message": "Writing the image",
 "log": ["12:01:03 road data: 1,975 files", "..."],
 "result": null, "error": null}
```

  `state`: `running`, `done`, `error`, `cancelled`. `log` holds the last 200
  lines. `result` for a build: `{"path", "bytes", "sha256", "verified_files",
  "tiles", "countries", "report": {...}, "seconds": {...}}`.
- `POST /api/job/cancel` → sets the cancel flag; the job ends as
  `cancelled` at its next progress call (an OSM build: at once, §12.3).
- `"source": "original" | "osm"` in `POST /api/build` (default
  `original`); with `osm` the build is §12's, `gdb` and `lit` are forced on
  and `deep_check` off, and it is refused with `osm_extracts_missing` until
  every extract is there, `osm_no_countries` when every country is kept
  original (`osm_unavailable` is no longer sent: Windows builds too since
  Dec 14, in one process). `"keep_original": ["HU", …]`
  (only with `osm`): countries of the regions that keep the disc's data
  (§12.5).
- `POST /api/osm/plan` `{"regions": [...], "keep_original": [...]}` →
  `{"available", "regions", "countries" (rebuilt), "region_countries":
  [{"code", "tiles", "osm", "tried"}], "keep_original", "tiles", "extracts":
  [{"name", "path", "url", "file", "present", "bytes"}], "missing",
  "folder", "tested", "untried", "work_bytes", "work_free_bytes",
  "minutes_rough", "seconds_estimate", "estimate_measured",
  "memory_wanted_bytes"}` (§12.2, §12.5).
- `POST /api/osm/download` `{"regions": [...], "keep_original": [...]}` →
  starts job `download` (phase `download`, bytes of the current file) for
  the missing extracts of the rebuilt countries.
- `POST /api/ping`, `POST /api/bye`, `POST /api/quit` (§4.4; `{"force":
  true}` quits during a job).
- `POST /api/cache/clear` → deletes the analysis files of the cache folder
  (About panel).

## 7. Data the app keeps

### 7.1 Cache folder

`$NTG1_CACHE_DIR`, default `~/.cache/ntg1` (the folder `ntg1.core` already
uses for `verified.json`), on every OS. The app adds:

| File | Content |
|---|---|
| `app-settings.json` | UI settings and last folders |
| `app.lock` | port, token, pid of the running instance |
| `analysis-<fingerprint>.npz` | ownership cells of a disc (§5.2) |
| `logs/build-<time>.log` | the full log of each build |

`fingerprint` = SHA-1 of the sorted manifest lines (`expectedMD5`), so any
copy of the same disc shares the analysis. **The analysis file is derived
from NAVTEQ data: it stays in the user's cache and is never shipped or
committed.**

### 7.2 Preview map

- Source: the ownership cells (1 km cells, each owned by one detailed
  tile). Tile code → country (first two letters) → region.
- Raster: one pixel per 4 × 4 cells, value = the highest country index in
  the block (so Monaco, the Vatican and San Marino keep a pixel). The native
  grid (`x = lon · 72000`, `y = lat / 0.000009`) is close to equal-area
  around 50° N, so it is drawn as it is.
- The UI draws it on a `<canvas>`: selected regions in one colour per region
  (16 fixed, colour-blind-safe hues), unselected regions light grey, no data
  transparent; a darker line where the country differs from the pixel to the
  left or above; country codes as labels at `label_px` when the country is
  wider than the label. Click → pixel → country → region → toggle.
- Wheel zoom and drag-to-pan are a later nicety (§9); small regions can
  always be chosen in the list.

## 8. Errors and messages

All user-visible text lives in `web/js/strings.en.js` (one object, keys by
screen), so translations can be added as more files. The backend returns
codes, never display text. Minimum set:

| Code | Shown as |
|---|---|
| `not_iso` | This file is not a disc image. |
| `not_ntg1` | This is not an NTG1 navigation disc. |
| `unsupported_disc` | This disc version is not supported yet (only Europe 2017/2018, "ED722"). |
| `damaged_image` | The image is incomplete or damaged: `<file>` does not match its checksum. Make a new image of the DVD. |
| `fs_unreadable` | This folder can't be opened. |
| `output_exists` | A file with this name already exists. Choose another name. |
| `output_not_writable` | Files can't be saved in this folder. |
| `output_is_source` | Choose a different name: this is your original image. |
| `not_enough_space` | Not enough free space: `<need>` needed, `<free>` free. |
| `no_regions` | Choose at least one region. |
| `job_running` | Something is still running. |
| `cancelled` | Stopped. Nothing was saved. |
| `internal` | Something went wrong. (technical text under Advanced) |
| `osm_unavailable` | Building from OpenStreetMap is not available on this system yet. |
| `osm_extracts_missing` | Download the OpenStreetMap extracts first. |
| `osm_tile_too_large` | A map tile has more roads than the builder can fit yet (`<what>`). Leave that country out of the rebuild for now. |
| `osm_memory` | The build ran out of memory. Close other programs, or rebuild fewer or smaller countries. |
| `osm_failed` | The OpenStreetMap build failed (`<what>`). |
| `osm_no_countries` | Choose at least one country to rebuild from OpenStreetMap. |
| `download_failed` | The download of `<name>` failed. Check the internet connection and try again. |

## 9. Later, in this order (not in version 1)

1. **Native window** with `pywebview` where it is available, browser
   otherwise: done Dec 21 (§12.6). Native file dialogs are still to do.
2. **Read the DVD in the app:** copy the drive to an image file (raw device
   read: `/dev/rdiskN`, `\\.\D:`, `/dev/sr0`), then verify. This is new code
   that needs testing with real drives on each OS.
3. Map zoom and pan; translations (Czech, German).
4. Read-back check of a burned disc (M1b) and a burning guide per OS.
5. **OpenStreetMap update**: in the app since Dec 6 as an experimental
   choice (§12): whole regions, every country in them rebuilt from OSM,
   with downloads of the extracts. Left: a real capacity limit from the
   built tiles, new destination-entry blocks (region 6), build time and
   memory for large regions.
6. Other disc versions; countries inside a region.
7. **Optional content** (§11): a *Contents* step where the user leaves out
   POIs or chosen POI categories, later house numbers and map-display
   detail. Each option waits for its backend milestone (ROADMAP M6c) and a
   hardware test. It is most useful together with item 5.

## 10. Packaging and distribution

- PyInstaller ≥ 6, Python 3.12, one-folder mode, windowed (no console) on
  macOS and Windows. Data: `ntg1app/web`. Excludes: `tkinter`, `unittest`,
  `pydoc`, numpy tests.
- Targets and CI runners (GitHub Actions; the repo is mirrored there):

| Target | Runner | Artefact |
|---|---|---|
| macOS arm64 | `macos-14` | `NTG1-Disc-Builder-macos-arm64.zip` (`.app`) |
| macOS x86-64 | the current Intel macOS runner | `…-macos-x64.zip` (`.app`) |
| Windows x64 | `windows-latest` | `…-windows-x64.zip` |
| Windows ARM64 | `windows-11-arm` | `…-windows-arm64.zip` |
| Linux x86-64 | `ubuntu-22.04` | `…-linux-x64.tar.gz` |
| Linux ARM64 | `ubuntu-22.04-arm` | `…-linux-arm64.tar.gz` |

- Runner labels change over time: check GitHub's list when writing the
  workflow. A target without a runner or without a `numpy` wheel is dropped
  from the matrix and built by hand later.
- Builds are unsigned at first: macOS shows the "unidentified developer"
  dialog (right-click → Open), Windows shows SmartScreen. Signing and
  notarisation need paid developer accounts; decide later.
- Developers and Linux users can always run `python3 -m ntg1app`.
- The packages contain no map data.
- Releases (Dec 14): a tag `app-v<version>` builds the six packages and makes a
  draft pre-release; steps in [packaging/README.md](../packaging/README.md). The
  guide for testers is [TESTERS.md](TESTERS.md), the issue forms are in
  `.github/ISSUE_TEMPLATE/`.

## 11. Optional content: what a user may leave out (planned, not in version 1)

Requested Dec 4: let the user choose which *kinds* of data go on the disc,
not only which regions. Places of interest (POIs) are the main case (all,
none, or chosen categories); ferries were the other example. This section
says what can be optional, what it saves, what it breaks, and what has to
exist in `ntg1` before the app may show a switch. Milestone A8 in
[APP-PLAN.md](APP-PLAN.md) builds the app side; the backend side is ROADMAP
M6c.

**None of this can be built today.** The backend can cut regions; it cannot
yet remove one kind of data from a region it keeps. Each option below names
its missing backend pieces.

### 11.1 Rules

1. **One kind of data, every store.** The same thing is usually held three
   times: road data (XAC), map display (GDB), destination entry (LIT). An
   option removes it from all of them, or hides it in all of them. A disc
   whose search finds a petrol station that the map and the route planner do
   not know is an untested state for the firmware.
2. **An option appears only when it is proven.** The backend can do it, a
   read-back check passes, and a disc built with it has passed a hardware
   test ([HARDWARE-TESTS.md](HARDWARE-TESTS.md)). Until then the app does not
   show it, not even greyed out. The app takes the list of options from the
   backend (§11.6), so a new option needs no change to the flow.
3. **The default is the original content.** Leaving something out is always a
   choice the user made, and the result screen lists it.
4. **Space is rarely the reason today.** Every region subset of the original
   disc already fits. Options matter for a tidier unit now, and for fitting
   OpenStreetMap data later, which will be larger than the 2017 data. So this
   work belongs next to the OSM step (§9 item 5), POIs first.

### 11.2 Where the data is, and how big (V19, all 16 regions)

Measured Dec 4. Road-data sizes are sums of section sizes over all members
(exact). Map-display shares come from a random sample (90 of 4,526 layer-0
clusters, 40 of 1,880 layer-1 clusters) applied to the layer sizes
(1,022 MB and 130 MB): treat them as ±20 %.

| Data | Road data (XAC) | Map display (GDB) | Destination entry (LIT) | Together |
|---|---:|---:|---:|---:|
| POIs | `LOCAL POIS` 167 MB in 2,812 tiles, `GLOBAL POIS` 2 MB | point elements with name, postcode, town, street, phone: about 8 % of layer 0 and 22 % of layer 1, about 110 MB | the POI part, blocks 20266–44400: 358 MB | about 640 MB, 14 % of the disc |
| House numbers | `HAUSNUMMERN` 187 MB in 2,779 tiles | none | ranges inside the street records (7.1 of 10.1 million street records carry them; bytes not measured) | 187 MB and more |
| Local streets | part of `VEKTORBLOCK` (1,545 MB, not separable without rebuilding tiles) | category 4 lines: 48 % of layer 0, about 490 MB | street records | not optional, see §11.5 |
| Restricted local roads (private, service, tracks) | part of `VEKTORBLOCK` | category 6 lines: 10 % of layer 0, about 100 MB | street records where named | OSM path only |
| Pedestrian paths | part of `VEKTORBLOCK` | category 7 lines: 0.9 %, about 9 MB | few | OSM path only |
| Land-use areas | none | polygons: 16 % of layer 0 and 29 % of layer 1, about 200 MB. By type in layer 0: `0x13` 6.2 % (unnamed, meaning not established), water `0x10` 4.9 %, country land `0x1f`/`0x1d` 2.1 %, forest `0x11` 1.6 %, industrial `0x14` 0.8 %, park `0x12` 0.8 %, airport `0x16`, hospital `0x1b`, cemetery `0x1c` under 0.1 % each | none | only parks, forests, industrial, cemeteries, hospital grounds are candidates: about 35 MB |
| Rivers and other non-road lines | none | `0x09` rivers 0.9 % of layer 0, 5.4 % of layer 1; `0x08` 0.6 %; `0x0c` under 0.1 % | none | about 20 MB |
| Traffic messages (TMC tables `.tlt`) | 5 MB, 11 members | none | none | 5 MB |
| Voice prompts (`SDB_1873b.DB`) | 10 MB, own archive | | | 10 MB |
| Street search trees (`ZE-NAMEN-MMI`) | 119 MB | | | needed, see §11.5 |

Other sizes for orientation: detailed tiles `_1.xac` 2,297 MB, of which
`VEKTORBLOCK` 1,545 MB and street names `ZE-NAMEN` 256 MB; level-2 tiles
77 MB; levels 3–4 (`.b`, `.v`) 21 MB; raster index `.ras` 35 MB.

Map-display point codes are their own numbering, not the POI category
numbers of the road data (seen in the sample: 44 petrol stations, 25 medical,
18 cash machines, 32 car parks, 38 schools, 36 police; 69–73 are town labels
by size and carry no address lines). A table from point code to POI category
has to be made by matching names and positions before the map display can be
filtered by category.

### 11.3 Places of interest: the option worth building first

Three settings: **All** (default), **Chosen groups**, **None**.

Groups for the simple view, with the POI categories of the road data
(`ntg1/pois.py: CATEGORY_NAMES`) and their counts on the V19 disc
(3,040,978 in tiles):

| Group (id) | Categories | POIs | Share |
|---|---|---:|---:|
| Fuel and motorway services (`fuel`) | 56 petrol station, 73 motorway services, 44 rest area | 136,740 | 4.5 % |
| Parking (`parking`) | 40 car park, 39 multi-storey, 38 park and ride, 74 | 175,721 | 5.8 % |
| Hospitals, doctors, police (`emergency`) | 31 hospital (includes doctors, dentists, care homes), 45 police | 428,025 | 14.1 % |
| Car services (`car`) | 69 Mercedes-Benz dealer, 5 car rental | 25,320 | 0.8 % |
| Stations, airports, ports, borders (`travel`) | 7, 41, 11, 18, 37, 17 ferry and car-train terminals, 63, 72 | 58,658 | 1.9 % |
| Hotels, restaurants, nightlife (`food_lodging`) | 29, 46, 68, 51 | 1,116,289 | 36.7 % |
| Shops, banks, post (`shops_money`) | 32, 15, 22, 10 | 475,500 | 15.6 % |
| Public offices and schools (`public`) | 55, 24, 93, 25, 47, 60, 9 | 356,375 | 11.7 % |
| Sights, culture, sport (`leisure`) | 13, 59, 58, 34, 57, 30, 12, 33, 62, 21, 27, 16, 50, 52, 53, 54 | 259,680 | 8.5 % |
| *Always kept* | 1 motorway access, 2 motorway junction | 8,670 | 0.3 % |

Categories 1 and 2 are not places a user thinks of as POIs: they are the
motorway exits and junctions, most likely what "motorway junction" entry
uses. They stay until their use is known.

The simple view offers three radio buttons: *All places*, *Essentials only*
(`fuel`, `parking`, `emergency`, `car`: 25 % of the POIs), *None*. Advanced
shows the nine groups as tick boxes, each expandable to its categories with
counts for the selected regions.

What the backend needs, per store:

| Store | Exists | Missing |
|---|---|---|
| Road data, `LOCAL POIS` | `poi_table.select(payload, keep, parent)` writes a section with fewer POIs and rebuilds its anchors and search trees | a tile with **no** POIs left (`select` refuses an empty list; 93 original tiles have no section, so the native form is "section absent", which changes the tile's section chain and the POI count in its header at +152); the 16 `GLOBAL POIS` members (reader only); whether the `XAH` maxima (+140, +156) may stay as they are; counts per tile and category for the estimate (the 258-entry category index at payload +128 gives them without decoding) |
| Map display | `gdb.parse_tile_elements`, `gdb_writer.encode_tile`, `build_gdb(gdb, replace)` | the point-code table (§11.2); a filter that drops point elements and their strings from every tile of layers 0–1 and re-encodes it; its run time over 137,000 tiles (not measured; `regenerate_tile` does a comparable job for roads) |
| Destination entry | `lit_writer` re-encodes blocks; the country-list cut shows how to unhook data without removing it | **stage 1, hide:** take a category out of the POI category directory (record type 32) and the per-town and per-country category items (field 73 → 60), so search does not offer it; the data stays, no space is saved. **Stage 2, shrink:** rebuild the POI part (spatial tree, record types 33, 34, 35 and 52, of which the writer does not cover 34, 35 and 52 yet; name pages, key indexes, back references into the country blocks). This is the open "Shrink the LIT" item of M6b and the hard part |

So POIs come in two stages. Stage 1 filters road data and map display and
hides the categories in destination entry: about 280 MB saved for "None" on
a full disc, in proportion to the kept regions otherwise. Stage 2 adds up to
358 MB. The app shows the option after stage 1 has passed its hardware test.

Open questions a hardware test must answer: does the unit show POI symbols
from the map display, from the road data, or both; what does "POIs near the
destination / along the route" read; does anything fail when a town's POI
category list is gone.

### 11.4 Smaller options (Advanced only)

| Option | Effect for the user | Saves | Backend work | Verdict |
|---|---|---:|---|---|
| House numbers off | addresses can be entered to the street or a crossing only | 187 MB and the LIT ranges | `HAUSNUMMERN` section removed or emptied per tile (126 original tiles have none; a writer prototype exists in `house_number_writer.py`), house-number ranges taken out of every LIT street record (a rewrite of all country blocks: `lit_update` can do it per country, time not measured) | large saving, but most users want house numbers. Build only if OSM data does not fit otherwise |
| Map display without land use | no parks, forests, industrial zones, cemeteries, hospital grounds on the map; water, land and borders stay | about 35 MB | the map-display filter of §11.3, by polygon type; type `0x13` must be identified first and stays until then | cheap once the filter exists; cosmetic |
| Map display without rivers and railways | fewer blue and grey lines | about 20 MB | same filter, by line category; categories `0x08` and `0x0c` must be told apart first (rail, ferry line, border) | cheap; rivers help orientation, so default on |
| POI symbols follow the POI choice | no symbols for categories that were left out | in §11.3 | part of the POI option, not a switch of its own | |
| Minor roads from OpenStreetMap | private and service roads, farm tracks, pedestrian zones are imported or not | depends on the area | **exists** for generated tiles: the import selection `osm_tile.minor_roads` / `osm_tile.wanted` (ATTRIBUTES.md). For original tiles it would mean rebuilding every tile from its own road model, the same machinery as the OSM step | belongs to the OSM step (§9 item 5) as an import setting |
| Transit-only regions | a region is kept for driving through (main roads, long-distance routing, overview map), without local streets, addresses and POIs | most of the region: detailed tiles are 94 % of the road data | unknown whether the firmware can plan a route through a region whose level-1 tiles are absent while levels 2–4 are present. The `missing-tile` test disc (HARDWARE-TESTS.md) is the first evidence; references of levels 3–4 name detailed links directly (XAC-ROUTING.md), which speaks against it | the largest lever by far, and research: a hard step for the escalation rule. Not planned until the missing-tile disc has been tried |

### 11.5 Not offered, and why

- **Ferries and car trains in route planning** (decided with the user,
  Dec 4: not a build option). The unit already has this as
  a route setting: the firmware knows the options *Ferry* and *Cartrain*
  with the modes *Avoid* and *Exclude*
  ([archive/REA-ROUTE-OPTION-SEMANTICS.md](archive/REA-ROUTE-OPTION-SEMANTICS.md)),
  read from two flag bits of each road link (first optional word, bits 10
  and 9). The driver can switch it per trip and switch it back. Removing the
  links from the disc instead:
  - saves nothing worth counting (ferry links are few);
  - cuts off every island for good, and with the car trains also Great
    Britain and Ireland from the continent (the Channel Tunnel is a car
    train), although the user may have kept those regions;
  - needs the long-distance levels 2–4 rebuilt, since they were computed with
    the ferries in, and the border links between tiles patched (one border
    pair of the original, `SP39`–`SP3A`, is a 450 km ferry to the Canary
    Islands).

  For tiles **generated from OpenStreetMap** the question is different:
  ferry routes are imported or not. Default: imported, flagged as ferries so
  the unit's own setting works. An Advanced import switch "ferry routes" is
  cheap there and gets the island warning. Ferry terminals as POIs
  (category 17) and ferry lines on the map follow their own options above.
  (The firmware's bits 10 and 9 are those of the *second* pair word; bit 10
  of the first is the bridge: ATTRIBUTES.md.) So far only the lines that
  leave a rebuilt tile towards the rest of the disc are there, kept from it
  ([COUNTRIES.md](COUNTRIES.md), "Ferries").
- **Local streets on the map display** (490 MB, the largest single item).
  Guidance in a town would run over an empty map. Not offered.
- **Street search trees** (`ZE-NAMEN-MMI`, 119 MB), **street names**, **the
  place and postcode indexes** (`.ort` 5 MB, `.plz` 2 kB), **the raster
  index**, **routing levels 2–4**, turn restrictions, speed and road-class
  attributes, signpost text: needed for routing or address entry.
- **Traffic messages (TMC, 5 MB)** and **voice prompts (10 MB)**: too small
  to matter, formats not decoded, and the voice archive sits next to the
  software, where the brick-risk rule says hands off.
- **Languages** of the country names in destination entry (505 names): no
  size, and the unit's language setting expects them.

### 11.6 In the app

A new step **Contents** between *Regions* and *Save as*. It is shown only
when the backend lists at least one available option; otherwise the flow of
§3 is unchanged.

```
+----------------------------------------------------------------------+
| What should be on the disc?                                          |
|                                                                      |
| Places of interest (fuel, parking, restaurants ...)                  |
|   (o) All places                                   about 310 MB      |
|   ( ) Essentials only: fuel, parking, hospitals,                     |
|       police, car services                         about  80 MB      |
|   ( ) None                                                  0 MB     |
|                                                                      |
| [adv] Choose groups                                                  |
|   [x] Fuel and motorway services        12,480 places                |
|   [x] Parking                           20,115 places                |
|   [ ] Hotels, restaurants, nightlife   141,200 places   > categories |
|   ...                                                                |
| [adv] More                                                           |
|   [x] House numbers                                                  |
|   [x] Parks, forests and other land use on the map                   |
|   [x] Rivers and railways on the map                                 |
|                                                                      |
| New disc: about 2.1 GB  [########........] of 4.7 GB                 |
|                                        [ < Back ]   [ Continue > ]   |
+----------------------------------------------------------------------+
```

- Counts and sizes are for the selected regions (the numbers in the sketch
  are examples).
- Each option that is off shows one line on what the user loses ("Hotels
  and restaurants cannot be searched or shown on the map").
- The result screen and the build log list every option that differs from
  the default.

Backend contract (proposed names; the backend milestone fixes them):

- `ntg1/content.py`: `catalogue(disc) -> list` of options, each `{id, kind:
  "choice" | "groups" | "toggle", label key, default, advanced, available,
  reason}`; `ContentPlan` (validated choices); `poi_counts(disc, table)`
  (tiles × categories, from the category index of each `LOCAL POIS`);
  `estimate(disc, subset, plan)` (bytes saved per store).
- `subset.builder(disc, keep_regions, ..., content=None)`: `None` or the
  default plan gives byte-identical output to today's builder. This is the
  regression test that protects version 1 discs.
- `GET /api/content` → the catalogue with counts for the current analysis.
  `POST /api/estimate` and `POST /api/build` take `"content": {"pois":
  {"mode": "groups", "groups": ["fuel", "parking"]}, "house_numbers": true,
  ...}`; unknown ids → 400 `bad_content`.
- The build pipeline keeps its phases; the filters run inside `xac`, `gdb`
  and `lit`. With the POI filter on, `gdb` re-encodes tiles and takes
  longer: the phase weights of the plan must be measured again.
- The analysis cache gains the POI counts per tile and category (a second
  small array; bump the cache format number so old caches are rebuilt).

### 11.7 Order

1. POI stage 1 in the backend (M6c): point-code table, `LOCAL POIS` empty
   form and global POIs, map-display filter, category hiding in destination
   entry; read-back checks; test disc `subset-west-nopoi` and one with the
   Essentials preset.
2. Hardware test of those discs. Only then:
3. App milestone A8: Contents step with the POI option.
4. Map-display toggles (land use, rivers) ride on the same filter.
5. POI stage 2 (LIT shrink), house numbers, import settings for the OSM
   step, each with its own test disc before its switch appears.

## 12. Whole regions from OpenStreetMap (first version with OSM data)

Decided Dec 6 (ROADMAP "First version with OSM data"): the user picks
**whole regions** as the original disc has them, and **every country in
them is rebuilt from OpenStreetMap**; the other regions are left out. No
disc mixes OSM countries with 2017 ones. Countries inside a region come
later. Backend: `osm_country.build_regions(disc, regions)`, the same as
`python3 -m ntg1 osm-regions ISO R,... OUT` ([COUNTRIES.md](COUNTRIES.md)).
App: `ntg1app/osm.py`, `ntg1app/downloads.py`,
`web/js/components/osmpanel.js`.

### 12.1 What works, and what may not (Dec 6)

- **Region 3 (Luxembourg)** is built this way and read back in full
  (COUNTRIES.md "Results"); the app's build of it is checked against the
  CLI (APP-PLAN A9). It is the only region tried.
- Any other region is an **attempt**: the app offers it and says so. It
  needs its extracts (from tens of MB to several GB per country), takes hours
  (Czechia's 66 tiles: about 3 h with six workers, 10.7 GB of memory at the
  peak), and stops with `osm_tile_too_large` only if a tile is still too
  large in eight pieces (a dense tile is split as often as it needs since
  Dec 11).
  A country whose destination entry outgrows its blocks is not
  handled yet either (COUNTRIES.md "Open").
- macOS and Linux only: the backend forks its worker processes.
- On the head unit (Dec 2026): Czechia from OSM with the rest of region 6
  original (`osm-countries … CZ --regions 6`, v5–v7b) loads, draws the map
  and guides routes (HARDWARE-TESTS.md); the app builds the same since
  §12.5. Discs of other countries have not been in a car.

### 12.2 In the flow

(The flow of Dec 6–20. Since Dec 21 the step is *Countries*, §12.6.)

- **Regions**: above the map, *Map data* with two choices: *Original map
  (2017/2018)* (default, §3.3 as before) and *OpenStreetMap
  (experimental)*. With OpenStreetMap the list column shows, for the
  selection: the countries rebuilt, the Geofabrik extracts with ✓ or "to
  download", a *Download the missing files* button with progress and
  cancel, a rough time (3 min per tile with roads, at least 10 min), a
  memory warning under what the chosen countries' extracts want (since
  Dec 19 max(8 GB, 6 GB + 2 × the extracts), `osm.memory_wanted`; it was
  12 GB for every build), "not tried yet" for countries not built before
  (below), and the ODbL line. *Continue* waits until every extract is there. The
  size meter stays the original-data estimate, marked as such. The
  Advanced options for the map and destination entry are not shown (the
  OSM step always cuts both).
- **Save as**: default name `NTG1-<codes>-OSM-<yyyymmdd>.iso`; the time and
  memory line of an OSM build; no thorough check.
- **Building**: phases *Preparing the OpenStreetMap data* → *Road network
  from OpenStreetMap* → *Map display and destination entry* → *Writing the
  image* → *Checking the image*.
- **Done**: "Map data of the kept regions: OpenStreetMap", the attribution
  (© OpenStreetMap contributors, ODbL 1.0), that the disc carries it as
  `OSM_LICENSE.TXT` ([ODBL.md](ODBL.md)) and that the image is for the
  user's own use (it holds the original disc's content); equivalent
  command `python3 -m ntg1 osm-regions <iso> <regions> <out>`.

### 12.3 The build

- `osm.build` runs `build_regions` and `DiscBuilder.write` in a **forked
  child process** that leads its own process group; the backend's worker
  processes join it. Cancel kills the group (SIGTERM, then SIGKILL) and
  removes `<out>.partial`, so it takes effect at once even in the hours of
  the road searches. Quitting the app during the build stops the group the
  same way (`osm.stop_all`), so no build outlives the app. The
  verification runs in the app process as for the original data.
- The child reports the backend's progress lines over a pipe; `osm.Progress`
  maps them to phases: the road phase counts each tile three times (roads
  read, input, layout) plus the two group levels, and starts again with
  more tiles when a tile is split; the map phase counts the countries'
  destination entry and the five map layers.
- Extracts are read from `<cache>/osm` and the build's work is kept in
  `<cache>/build/<codes>` (the CLI's folders), so an attempt that stops and
  a second build of the same regions reuse what was done.

### 12.4 Downloads

Only on the user's click, only the Geofabrik files `osm_country.COUNTRIES`
names (`https://download.geofabrik.de/…-latest.osm.pbf`), one after the
other into `<cache>/osm/<name>.download`. Each is checked against the MD5
file Geofabrik publishes beside it and renamed into place only then; cancel
or an error leaves nothing. Proxies come from the environment only. This is
the app's only network access; the rest of the app stays offline (§2).

### 12.5 Countries inside a region (Dec 14)

The car-tested OSM discs (`czechia-osm` v5–v7) rebuild one country and keep
the rest of its region with the disc's own data (`osm-countries … CZ …
--regions 6`); region 6 alone has 15 countries and 487 tiles, far too much
to rebuild for one tester. So the app now offers the same:

- With *OpenStreetMap*, the panel lists every country of the chosen
  regions with a checkbox (ticked: rebuilt from OSM; unticked: "original
  map"), its tile count and "built before" / "not tried yet"
  (`osm.TRIED_COUNTRIES`: LU, BE, NL, MO, CZ, DE, PL and the Balkan
  countries AB, BA, CS, MK). All are ticked by default, so whole regions work as before.
- The UI keeps the unticked codes in `options.keep_original` and sends
  those of the chosen regions as `keep_original` to `/api/osm/plan`,
  `/api/osm/download` and `/api/build`. Only the rebuilt countries'
  extracts are needed and downloaded.
- The build runs `osm_country.build(disc, codes, keep_regions)` (the
  `osm-countries` path) when some countries are kept, else `build_regions`
  as before; the Done screen's command is `osm-countries ISO CODES OUT
  --regions R`. The build cache is `<cache>/build/<codes>`, the CLI's.
- The panel warns when the cache folder's disk has less free space than
  the build's work folder will roughly take (6× the extracts since
  Dec 19, `osm.WORK_PER_EXTRACT_BYTE`: Czechia 0.96 GB → 6.0 GB, Poland
  2.4 GB → 7.7 GB, Germany 4.9 GB → 24.1 GB; it was 16× before the work
  folder's parts were compressed, Benelux 2.2 GB → 32 GB).
- Save as: default name from the rebuilt countries only
  (`NTG1-CZ-OSM-<date>.iso`).

### 12.6 OpenStreetMap only, whole Europe, own window (Dec 21)

Asked by the owner on Dec 21: the app builds only discs with OpenStreetMap
countries, keeps the whole disc by default, and runs in its own window.

- **No map-data choice.** The *Original map* build is gone from the UI (the
  backend still takes `source: "original"`). The second step is
  **Countries**: a list of every country, grouped by region, and a map;
  ticking a country in the list or clicking it on the map rebuilds it from
  OSM. Map colours: green rebuilt, blue original, grey left out. The list is
  built once and updated in place, so ticking never redraws the column or
  moves the scroll.
- **Whole Europe by default.** Every region is kept. Regions are left out
  only to make room: *Leave out regions to make room* (also offered in the
  meter when the disc is too big) shows a checkbox per region; *Keep all
  regions* resets. With all regions kept the build is `osm_country.build(disc,
  codes, None)`: no renumbering, the CLI's `osm-countries ISO CODES OUT`
  without `--regions`.
- **Size with the OSM growth.** `osm.size` adds to the original-data
  estimate each rebuilt country's growth: `max(GROWTH × its original road
  bytes, GROWTH_PER_EXTRACT_BYTE × its extracts − road bytes)`, with
  `GROWTH = 0.40` and `0.06` per extract byte (`Analysis.road_bytes`, the
  sizes of `ED722_<tile>_1/_2.xac`). Measured: road data original → OSM DE
  295.5 → 394.1 MB (+33 %), Benelux +24 %, CZ +19 %, LU 2.4 → 3.6 MB; the
  western Balkans 2.8 → 67 MB, which the extract term covers. The V19 image
  is 4,670.7 MB, 29.7 MB under a single layer, so whole Europe fits with CZ
  (estimate 4,689 MB) or LU (4,672 MB, the built disc was V19 + 1.7 MB) but
  not with PL (4,739 MB) or DE (4,789 MB); every country from OSM is about
  5.7 GB. For a disc of some regions the estimate is on the high side (DE
  with region 14: 1,679 MB, built 1,453 MB). `/api/output/check` uses the
  same estimate.
- **Done** shows the result beside two guides: burning (as an image,
  single-layer DVD-R, low speed, verify; a good full-size burner, since
  discs from cheap portable drives gave trouble; good media such as
  Verbatim) and the first time in the
  car (delete saved destinations first, wait for the loading screen, make
  the first route a long one, what to do after a restart). The same text
  is in README.md and TESTERS.md.
- **Own window.** `python3 -m ntg1app` starts the server and then a second
  process of itself, `--window URL`, which shows the UI with pywebview
  (WKWebView on macOS, WebView2 on Windows, GTK or Qt on Linux). The server
  process never loads the toolkit, so it can still fork the build on macOS.
  When the window closes the app quits, unless a job runs (it goes on, and
  opening the app again shows it). If the window process reports no web
  view (exit code 3), the app opens the browser as before. `--browser`
  forces the browser, `--no-browser` starts only the server,
  `--check-window` reports whether the window works. The macOS bundle is
  an `LSUIElement` (no Dock icon for the server); the window process makes
  itself a regular app. The CI installs pywebview on macOS and Windows; the
  Linux packages open the browser, and so does windows-arm64 for now (its
  .NET bridge finds no `System.Windows.Forms`, Dec 21 CI).
