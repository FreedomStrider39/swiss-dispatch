# Dispatch

Personal OCC-style dispatcher for sim flying **SWISS International Air Lines**. Import your
latest SimBrief OFP (preferred) or file flights by hand; Dispatch sequences each airframe's
rotation and coordinates every turnaround for you, then follows your own flight to update the
chain with actual times.

The UI is SWISS-only (no airline picker) and follows the official SWISS design system
(`maui-lx` theme from swiss.com): SWISS red `#cc0000` / berry red `#990000` as the brand and
primary-action accent, warm grey `#6f6660` / pine grey `#554e49`, the LX grey scale
(`#101010` -> `#f2f2f2`), astral/aqua blue for informational highlights, spring/frost green
for on-time, light-tan amber for delayed, peach/carmine for late/error, and electric blue
`#0968f6` for focus rings. The typeface is the SWISS web font **SwissHead / SwissText**
(CHSans, vendored under `app/static/fonts/swiss` so it works offline in the exe) for all UI
copy and headings, with the system monospace kept for tabular Zulu times, registrations and
flight numbers.

**Light / dark mode**: the moon/sun button in the top bar (next to Settings) switches between
the light SWISS theme and a dark theme; the choice is saved in `localStorage` (`dispatch_theme`)
and the first visit follows the system `prefers-color-scheme`. The inline script in
`index.html` applies the saved theme before the first paint, and the dark palette lives in the
`:root[data-theme="dark"]` block in `style.css` (same SWISS brand red, warm grey, blue/green/amber
accents, with dark surfaces `#111214` / `#1b1c1f` / `#232427`). Surfaces use `var(--surface)` so
cards, inputs, menus, modals and the release sheet all follow the theme; the signature pad and
the saved signature snippet stay paper-white, and the crew ID card keeps its printed colours.
It follows SimBrief's dispatch-option field names (Airline ICAO, Flight Number, Depart/Arrive/
Alternate, Departure Date, Departure Time/EOBT, Block Time, Initial Altitude, Cost Index, PAX,
Route). It has seven top-level tabs - **Home | Flights | My flight | My schedule | Flight Plan |
Fleet | Assistant** - with the global **LT / Z** time toggle in the top bar:

- **Home** â€” full-screen borderless 4K SWISS hero photo fading into the page, current
  location from your latest flight, UTC + home-base local clocks, a weather tab with a
  condition icon, temperature and fading details (visibility, wind, QNH, dew point, clouds)
  and a clean Today's flights list that reveals as you scroll. Each Today's-flights row is a
  simplified **airport-board strip**: estimated off-blocks time (big) with the estimated
  on-blocks time and Zulu window beside it, route / block time, flight number + route, destination
  city + aircraft registration/type, the status + timing chips and the gate tag when gates are
  set. Pilot name, FL, remarks, coordinations and tracking details are not shown on Home — click
  the row to open the full Flight details on the Flights tab. Flights are listed latest ETD on
  top, clear from Home 24 h after they ended and hide cancelled flights.
- **Flight Plan** â€” SimBrief import (preferred) plus the manual filing / amendment form.
- **Flights** - read-only tracker for everyone: filters (All / Active / Scheduled / Completed),
  read-only slips with the timing-coloured tracking line, and the Flight details panel with
  auto-cycling Live / Weather tabs (Weather cross-fades departure and arrival weather; Live has
  a Flight data card whose values fade between ft/m and km/h/mph).
- **My flight** - your own flight briefing for the active flight or the next upcoming one only
  (completed and cancelled flights leave this page; when the current flight is done the next
  upcoming flight appears): operations (countdown, timeline, gates, ground time, release,
  turnaround services, OFP, log) beside the briefing (forecast, live tracking, weather,
  arrival and departure briefings), with the blue **Route map** at the bottom showing the
  SimBrief route through all waypoints.
- **My schedule** - your flights in agenda order with Amend, Cancel (soft cancel, shown in red)
  and Restore.
- **Fleet** â€” fleet overview with each airframe's photo, position, status, next flight, one-click
  **Register airframe** lookup (search the bundled Swiss airframe database, enrich online, preview
  a profile card and add to the fleet) and full **airframe profile cards** (photo, specs, MSN,
  engines, age, operator/owner, links to Airfleets/Planespotters, fleet stats and editable
  category/minimum gap/notes).
- **Assistant** - Dispatcher Assistant chat powered by NVIDIA NIM, with your live fleet and flights as context.

## Run

```powershell
.\run.ps1
```

Or manually:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

Open <http://127.0.0.1:8000>, or run `.\.venv\Scripts\python.exe desktop.py` to launch the same
native desktop window (splash → WebView2 window) that the exe uses.
Tests: `.\.venv\Scripts\python.exe -m pytest -q`

No API keys are required to start; tracking uses the public **ElevateX** live feed by default, or
**Volanta** (pick it in Settings and enter your Volanta username; no password needed) so your own
sim flight is tracked.

### Windows .exe (standalone)

Double-click **`dist\SWISS Dispatch.exe`** — no Python or `.venv` needed. It shows a red SWISS
loading screen (SWISS wordmark + cross, with a plane icon flying in circles and a fading trail
while the local server starts), then opens **Dispatch in its own native desktop window**
(WebView2 / EdgeChromium via pywebview — window title “SWISS Dispatch”, SWISS cross icon, no
browser tab, tab strip or address bar). Closing the app window stops the local server and exits.
The exe is built as a windowed app, so no cmd/console window opens at launch. The top bar has
a minimize-to-taskbar button (in the native window) so Dispatch can keep running quietly while
you fly. Launching the exe again while Dispatch is already running opens another native window
onto the running server; if port 8000 is taken by another app it picks the next free port.

If the WebView2 runtime is missing, the launcher falls back to a chromeless Chrome/Edge
`--app=` window (own window, no tabs/address bar, profile in `%LOCALAPPDATA%\SWISSDispatch\app-window`),
and only as a last resort to the default browser (kept alive until the console is closed). The
native window keeps its profile (localStorage: briefing pen notes, assistant chat) in
`%LOCALAPPDATA%\SWISSDispatch\webview`, so notes survive restarts.

**Idle CPU behaviour**: when the app window is minimized or hidden, the desktop shell tells the
UI (`dispatch:window-state` event) and it pauses its 1-second clocks/countdowns, the weather-tab
rotation, METAR refresh, polling and all CSS animations (`body.is-suspended`); WebView2's
renderer/GPU processes drop to almost zero until the window is restored, when everything catches
up immediately. While visible, the UI polls every 60 s (every 30 s only while a flight is actually
airborne/landed), the status pulse is a compositor-only transform/opacity ring (not a repainting
box-shadow) and clock formatters are cached.

The exe keeps its data outside the bundle, in **`%LOCALAPPDATA%\SWISSDispatch\`**:
`dispatch.db` (flights, fleet, settings, keys), `webview\` (app window profile) and optional `.env`.
Replace/rebuild the exe without losing your flights. Stop the app before replacing the exe file.
Advanced flags: `--port 8000`, `--no-browser` / `--no-window` (serve only, headless — no window),
`--no-splash`, or `DISPATCH_DB=<path>` / `DISPATCH_PORT=<port>`.

Rebuild the exe after code changes:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe scripts\build_exe.py
```

This regenerates `assets\dispatch.ico` — the SWISS tailfin mark with the white cross (same geometry
as `app/static/swiss-mark-official.svg`), used for the exe, the native window and the web favicon
— and writes `dist\SWISS Dispatch.exe` (~33 MB, single file).
The build bundles `app\static`, `app\data` (airports + airframes), `schema.sql`, `tzdata`,
`certifi`, Tk (loading screen) and pywebview / pythonnet / WebView2 DLLs (native window), so the
exe works standalone offline for everything except live METAR, airframe online enrichment and
tracking/assistant APIs.

### Auto-update & sharing Dispatch with a friend

The exe updates itself from **GitHub Releases** (or any static feed): a friend downloads
`SWISS-Dispatch.exe` once from the Releases page and simply keeps using it. Later releases are
picked up automatically — no uninstall, no re-download, no data loss (the database, `.env` and
WebView2 profile live in `%LOCALAPPDATA%\SWISSDispatch`, outside the exe).

**How the updater works** (`app/updater.py`, `app/version.py`, `app/_build_info.py`):

- The release build bakes two values into the exe: the version from the tag (`0.3.0`) and the
  GitHub repository (`owner/swiss-dispatch`). `scripts/build_exe.py --version 0.3.0 --repo
  owner/swiss-dispatch` writes the git-ignored `app/_build_info.py` for that. A plain dev build
  (`scripts/build_exe.py` with no flags) has no feed and the updater stays off.
- The feed base URL is `https://github.com/<owner>/<repo>/releases/latest/download` — so the
  update feed is simply the two assets attached to the newest release: `latest.json`
  (`version`, `sha256`, `size`, `notes`, `asset`) and `SWISS-Dispatch.exe`. Override the base URL
  with `DISPATCH_UPDATE_FEED=http://host/path` (anything serving `latest.json` + the exe beside
  it works: object storage, a LAN folder server, a local test server).
- Shortly after launch and every 6 hours (`DISPATCH_UPDATE_INTERVAL`), a background thread reads
  `latest.json`. When its version is newer than the running build, it downloads the exe into
  `%LOCALAPPDATA%\SWISSDispatch\updates\`, verifies the **SHA-256 checksum and size**, and writes
  `updates\pending.json`. Nothing is replaced while Dispatch is running.
- The top bar then shows a green **`Restart to update vX.Y.Z`** pill (amber
  `Downloading update vX.Y.Z...` while it downloads). Clicking it calls `POST /api/update/apply`:
  the running process renames its own exe to `SWISS Dispatch.exe.old` (Windows allows renaming a
  running exe), moves the downloaded exe to the exe's path, starts that new exe with the same
  launch arguments plus `--after-update` (it waits for the old instance's port to be released,
  then serves) and exits; the new instance deletes the `.old` file at startup. There is no
  external helper script. If the folder is not writable (e.g. Program Files) the request returns
  a clear error (HTTP 400) and the app keeps running; the pending download stays ready.
- **Closing and reopening Dispatch also applies the update** (`desktop.py` calls
  `updater.apply_pending_update()` before starting the server, starts the new exe and exits).
  Versions are compared numerically (`0.10.0` > `0.9.9`); a pending file that is not newer than
  the running build is ignored by the UI and discarded on the next check/launch (never a
  downgrade, never a restart loop after updating). A `.old` exe left behind is deleted on the
  next launch.
- Endpoints: `GET /api/update` (state for the UI, local read; `?refresh=true` checks now),
  `POST /api/update/check` (check + download now), `POST /api/update/apply` (swap + restart;
  only in the packaged exe — returns HTTP 400 in a source/dev run), and `GET /api/health` now
  also reports `version`. The UI polls `/api/update` every 15 s while visible (and 4 s after
  launch) so the pill appears as soon as the background download is ready.

**One-time setup (GitHub)**

1. Create a GitHub repository, e.g. `swiss-dispatch` (public is simplest — a private repo would
   need a token inside the exe, so don't use one). No secrets go in the repo: `.env`, `*.db`,
   `.venv`, `dist`, `app/_build_info.py` are git-ignored; the Supabase URL + anon key defaults in
   `app/config.py` are public client credentials by design, and the `service_role` key stays in
   your local `.env` only.
2. Install [Git for Windows](https://git-scm.com/download/win), then in the project folder:
   `git init`, `git add .`, `git commit -m "SWISS Dispatch"`, `git branch -M main`,
   `git remote add origin https://github.com/<owner>/swiss-dispatch.git`, `git push -u origin main`.
3. Check the version in `app/version.py` (`__version__ = "0.2.2"`) and release it:
   `git tag v0.2.2` and `git push origin v0.2.2`. `.github/workflows/release.yml` runs on every
   `v*` tag (Windows runner): tests → `scripts/build_exe.py --version <tag> --repo
   <github.repository>` → SHA-256 + `latest.json` → `gh release create` with
   `SWISS-Dispatch.exe` and `latest.json` attached. The workflow can also be started manually
   from the Actions tab (it then uses the version in `app/version.py`).
4. Share the link to the first Release's `SWISS-Dispatch.exe` with your friend. They run it like
   any portable exe (Windows SmartScreen may warn about an unsigned app: *More info → Run
   anyway* — only an Authenticode code-signing certificate removes that), sign up / sign in with
   their own pilot profile on the same Supabase project, and from then on updates install
   themselves. The same Supabase project means shared pilot profiles and fleet.

**Shipping an update afterwards**

1. Bump `__version__` in `app/version.py` (e.g. `0.2.0` → `0.3.0`), commit, and push a matching
   tag: `git tag v0.3.0`, `git push origin v0.3.0`. GitHub Actions builds and publishes the new
   release (the tag drives the baked version and update repo).
2. Running copies notice the new `latest.json` on their next background check (or right away on
   the next launch), download + verify the exe, and show **Restart to update v0.3.0**. A friend
   who just closes and reopens Dispatch gets the new version without clicking anything.
3. Locally you can keep building with plain `scripts/build_exe.py` — that dev exe reports the
   source `__version__` and has auto-update disabled, so it can never replace itself with a
   friend's release build.

## Filing flights

Open the **Flight Plan** tab. The manual filing / amendment form is a collapsible dropdown
(opens automatically for Edit in manual form or Amend). **Import from SimBrief** is the
preferred route: enter your
SimBrief Pilot ID (or username) and press **Import latest OFP**. Dispatch fetches
`https://www.simbrief.com/api/xml.fetcher.php?json=1&userid=â€¦` and previews:

| Preview / form field | SimBrief source |
| --- | --- |
| Flight Number (`fltnum`) | `general.icao_airline` + `general.flight_number` (`SWR` + digits â†’ `LXâ€¦`) |
| Depart (`orig`) / Arrive (`dest`) | `origin.icao_code` / `destination.icao_code` |
| Alternate (`altn`) | `alternate.icao_code` |
| Departure Date (`date`) | origin-local date of the SimBrief ETD |
| EOBT (`steh`/`stem`, origin LT) | `times.est_out` (falls back to `sched_out`) |
| Block Time | `times.est_block` (falls back to `sched_block` / enroute + taxi) |
| SimBrief Aircraft | `aircraft.reg`, `aircraft.icao_code`, `aircraft.name` |
| Initial Altitude (`fl`) | `general.initial_altitude` (normalised to `FL###`) |
| Cost Index (`civalue`) | `general.costindex` |
| Passengers (`pax`) | `general.passengers` |
| Route (`route`) | `general.route` |

If the SimBrief registration is one of your airframes it is preselected; otherwise pick which
Dispatch airframe flies the plan. **File imported plan** files it immediately (and coordinates
the turnaround); **Edit in manual form** loads the preview into the form first. A numeric Pilot
ID is remembered in Settings automatically after a successful import.

The manual form mirrors SimBrief's **New Flight** form in the same sections and parameter names â€” **Flight Info**
(Airline, Flight Number, Depart, Arrive, Alternate, Departure Time EOBT), **Aircraft Info** (Aircraft,
Registration, ATC Callsign, Climb/Cruise/Descent Profile, Cost Index, Fuel Factor, Fin, SELCAL, Mode-S,
equipment/transponder/PBN builders, Item 18), **Selections** (OFP layout, units, maps, alternates, taxi
times, flight rules/type, OFP options), **Optional Entries** (Scheduled Block Time hh:mm, runways, altitude,
passengers, freight, payload, ZFW), **Fuel Planning** (contingency, reserve, taxi/FOB/FOD/MEL/ATC/WXX/extra
fuel, tankering), **Text Entries** (Pilot ID, Captain, First Officer, Dispatcher, Dispatcher Remarks) and
**Route**. All extra SimBrief parameters are stored per flight (`simbrief_params`) and sent back to
SimBrief prefill with the same input names. The optional sections are collapsed by default (click to expand),
like SimBrief's Show/Hide Options.

| Field | Notes |
| --- | --- |
| Airline (ICAO) | Fixed to `SWR` (SWISS) |
| Flight Number (fltnum) | `LX1022` (a bare number such as `1022` becomes `LX1022`) |
| Depart (orig) / Arrive (dest) | Searchable worldwide airport database (29,969 airports): type ICAO, IATA, name or city to pick; must differ |
| Alternate (altn) | Optional searchable airport from the same worldwide database |
| Departure Time Â· EOBT | Origin-local date (`YYYY-MM-DD`) and off-blocks time (`HH:MM`); shown next to its UTC/Zulu equivalent |
| Aircraft | One of the seeded SWISS airframes (`HB-IJB`, `HB-IJN`, `HB-IJO`); type and registration fill automatically |
| Scheduled Block Time | Optional gate-to-gate hours : minutes; blank uses a distance estimate (10â€“720 min if given) |
| Departure / Arrival Runway | Populated from the runway database for the selected Depart / Arrive airport (each runway end, with length and surface) |
| Altitude / Passengers / Cost Index | Optional; altitude normalises to `FL###` (e.g. `35000` â†’ `FL350`) |
| Route | Optional SID/STAR and airways string (up to 600 chars) |
| Other SimBrief fields | Optional extras stored in `simbrief_params` and forwarded to SimBrief prefill |

**AUTO values**: PAX, Freight/Cargo and all Fuel fields are left to SimBrief **AUTO** unless a
value is actually entered on the Dispatch flight. A blank PAX field means the prefill link
omits `pax` (no load-factor estimate is forced), and blank cargo/fuel fields are not sent at
all. The Home page "today" date and manual-flight-form default date also refresh
automatically in long-running sessions, so after midnight they show the new day rather than
yesterday.

The bundled airport dataset (`app/data/airports.json.gz`, 29,969 airports and 28,616 open
runways across 23,294 airports) is built from OurAirports + airportsdata and seeded into SQLite
on first start or when the dataset version changes. To refresh it:
`.\.venv\Scripts\python.exe scripts\build_airport_data.py` (needs `airportsdata` and `httpx`).

Submitting files the flight and immediately runs the turnaround coordination for that aircraft.
After a manual filing or amendment, Dispatch automatically opens SimBrief's prefilled New
Flight page (`dispatch.simbrief.com/options/custom?...`) to send the flight plan request;
generate the OFP there and pull it back with **Import SimBrief OFP**.

**SimBrief identity is fixed by Dispatch**: Dispatcher Name (`dxname`) is always `SWISS Intl.`,
Pilot ID (`pid`) is always the SimBrief Pilot ID on your pilot ID card (profile / Settings
`simbrief_user`), Captain Name (`cpt`) is always the signed-in user's name, and ATC callsign,
Fin and Mode-S (`hexcode`) fill themselves from the flight number and the selected Dispatch
airframe. The form fields are locked/auto-filled, and the prefill link enforces the same values.

**Import SimBrief OFP for a scheduled flight**: every scheduled (not completed/cancelled) flight
shows **Import OFP** on My schedule and **Import SimBrief OFP** on My flight details. It fetches
both the flight's `DISPATCH_{id}` OFP and your latest SimBrief OFP, keeps the newest one that
matches the flight's origin/destination and flight number, and updates **only the flight's
route** plus the internal OFP navlog snapshot (`POST /api/flights/{id}/import-simbrief`);
alternate, flight level, cost index, passengers, block time, scheduled times and SimBrief
params keep the values filed in Dispatch. A visible inline confirmation appears next to the
button ("Flight plan imported from SimBrief") or a red error message if the import failed,
and a toast repeats the result. A different route is rejected. Completed flights cannot be
imported/amended.

**Aircraft-location rule**: a flight must depart from where its aircraft is - the destination of
its last non-cancelled flight in filed order, or the home base `LSZH` for an airframe that has
never flown. The manual form fills **Depart** with the selected aircraft's current airport and
locks it (switching aircraft in the form updates it again). The API validates the whole chain
on every filing and amendment and answers HTTP **400** with a clear message, e.g.
`HB-IJL is at EDDB (BER) after LX1022 - LX1025 must depart from EDDB (BER).` or
`HB-JNE has not flown yet - its first flight must depart from a home base (LSZH (ZRH) / LSGG (GVA)).`
Cancelled flights are ignored by the chain, so they do not move the aircraft.

**Amend** (on **My schedule** or **My flight**) reopens the flight in the Flight Plan form; saving
updates the chain for both the old and new aircraft. **Cancel** (on My schedule / My flight) is a
soft cancel: the flight stays on file in red on My schedule and on the Flights tracker, keeps its
release, and immediately leaves the aircraft chain, the aircraft lock and tracker matching. The
aircraft's current location falls back to its previous non-cancelled flight. **Restore** puts it
back on file and back in the chain.

Seeded example: `LX1022`, `LSZH â†’ EDDB`, EOBT `06:30` local.

## Airframe database & profile cards

Dispatch bundles a local airframe reference database (`app/data/airframes.json.gz`, ~3,200
powered aircraft) built from the public **OpenSky Network** aircraft database snapshot: every
Swiss-registered (`HB-*`) aircraft plus every SWISS / Swissair operator row. It is seeded into
the `airframe_db` table on first start, so looking up a registration, MSN, type or operator is
instant and works offline. Rebuild it with
`.\.venv\Scripts\python.exe scripts\build_airframe_data.py`.

On the **Fleet** tab, **+ Register airframe** opens the lookup modal:

1. Type a registration (e.g. `HB-JLQ`), MSN (`4673`), type (`A220`) or operator to see instant
   local matches.
2. Pick a result or press **Look up** to query the registration online. Dispatch fetches fresh
   type/operator/hex data from **ADSBDB** and a photo from **Planespotters**, then caches both in
   `airframe_db` (refreshed after 14 days, or force-refresh from a profile card).
3. Review the profile preview, adjust the suggested category (light/medium/heavy) and minimum
   base gap, add notes, and **Register** â€” the airframe immediately appears in Fleet and in the
   Flight Plan aircraft dropdowns.
4. If a registration is not found anywhere, **Register manually** lets you add it with its ICAO
   type code; manual airframes can be enriched online later.

Click any fleet row (or **Profile**) to open its **airframe profile card**: photo with credit,
type and operator, quick stats (age, minimum gap, flights, block hours, outstation buffer),
specs (manufacturer, model/variant, ICAO type, MSN, hex, aircraft class, engines, built, first
flight, registered, country, owner, operator), an **Airfleets** profile link (direct aircraft page
when type + MSN are known, otherwise Airfleets search) and a Planespotters photo link. Fleet
settings on the card edit category, minimum gap at base, notes, and show the automatic outstation
buffer; changing the gap/category recalculates downstream flights on that aircraft. **Refresh
data** re-fetches online data and photo; **Remove from fleet** deletes an airframe only when no
flights are filed on it.

Airframe data credits: OpenSky Network (aircraft metadata, ODbL), ADSBDB (operator/hex lookup)
and Planespotters.net (photos, shown with photographer credit and link). Airfleets is linked as
an external reference; Dispatch does not scrape it.

## Aircraft lock & individual schedules

- **No double-booking**: once a flight is planned on an airframe, the aircraft is locked for its
  off-blocks → in-block interval (tracker actuals included when present). Filing or amending
  another flight that overlaps that block returns HTTP **409** with a clear message such as
  `HB-JBA is locked by LX1022 (ZRH→BER, 15 Jun 04:30Z–05:40Z)`.
- **Cancelled flights release the lock**: a cancelled flight stays on file (in red) but no
  longer occupies its aircraft, so the same slot can be filed again (and the form's LOCKED
  markers ignore it).
- **Flight Plan picker**: as soon as origin, date, departure time and block time are set, every
  locked aircraft in the Aircraft dropdown is disabled and labelled
  `LOCKED by LX1022 04:30Z–05:40Z`. If the current selection becomes locked, Dispatch switches
  to the first available aircraft and shows a note under the picker. If the chosen aircraft has
  no block overlap but is inside its minimum turnaround, the note shows the earliest legal
  off-blocks and Dispatch coordinates the ETD as before.
- **Individual aircraft schedule**: every Fleet row (and every profile card) has a **Schedule**
  button. It opens that airframe's timeline: each flight with local + Zulu times, route, pilot,
  status/timing and coordination note, plus the ground-turnaround blocks between flights (with
  minimum base/outstation gap and slack) and the earliest next off-blocks after the last flight.
  Schedules are shared between pilots through the Supabase sync.

## Turnaround coordination

Every filed flight keeps the pilot's target off-blocks (`filed_etd_utc`). For each aircraft the
app keeps flights in filed-ETD order and enforces:

```
coordinated off-blocks(i) = max(filed off-blocks(i), in-block(i-1) + minimum turnaround)
```

- `in_block` priority: **actual in-block** (AIBT from the tracker) â†’ actual landing + taxi-in â†’
  actual take-off + remaining block time â†’ actual off-blocks + block time â†’ coordinated ETA.
- The turnaround happens at the departure airport of the next flight (normally the previous
  flight's destination). Minimum ground time depends on the aircraft category and whether the
  airport is a **SWISS home base** — **Zurich (LSZH)** or **Geneva (LSGG)**, SWISS's second base
  — or an **outstation**:

  | Aircraft category | Current SWISS fleet examples | Home base (LSZH or LSGG) | Outstation (large/medium, scheduled) | Smaller / unscheduled outstation |
  | --- | --- | --- | --- | --- |
  | Light | A220-100 / A220-300 (`HB-JBA`, `HB-JCA`) | 35 min | +10 min (45 total) | +15 min (50 total) |
  | Medium-haul | A320 / A320neo / A321 / A321neo (`HB-IJL`, `HB-JDA`, `HB-JPA`) | 45 min | +10 min (55 total) | +15 min (60 total) |
  | Heavy / long-haul | A330-300 / A340-300 / A350-900 (`HB-JHA`, `HB-JMA`, `HB-IFA`) | 75 min | +15 min (90 total) | +20 min (95 total) |
  | Heavy / long-haul | B777-300ER (`HB-JNA`) | 90 min | +15 min (105 total) | +20 min (110 total) |

  The base value lives on `aircraft.min_turn`; the category (`light` / `medium` / `heavy`) lives
  on `aircraft.category`. Outstations add the buffer automatically, and a further 5 min at
  small/unscheduled airports.
- If a filed ETD is earlier than the earliest legal off-blocks, the flight's **coordinated ETD**
  is pushed to the earliest legal time and its ETA follows from `block_min`. The filed ETD is
  never overwritten, and the flight carries a `recalc_note` + `chain_recalc` event.
- When the constraint clears (earlier inbound, more realistic filed ETD, deleted predecessor),
  the flight returns to its filed ETD and logs a `restored` event.
- The **Turnaround before departure** card on the My flight page shows when the previous flight lands,
  the minimum gap and where it comes from (aircraft + outstation), the earliest next departure,
  the spare time, and whether Dispatch moved the departure later automatically.
- **Delays cascade automatically.** If flight A lands late, B is pushed to A's actual
  in-block + the gap at that airport; C is then pushed from B's new ETA + the gap, and so on
  down the chain. Each affected flight gets its own timing chip (`DELAYED` / `LATE`) and a
  `recalc_note` naming the flight it is waiting for. If A arrives earlier again, B and C move
  back toward their filed times automatically.
- **Timing codes** are colour-coded everywhere (Home, Flights, Fleet, Flight details):
  blue **EARLY** when the actual/projected arrival (or departure) is earlier than schedule, green **ON TIME** 0â€“14 min delay, orange **DELAYED** 15â€“44 min, red **LATE** 45+ min.
  The delay used is the largest of the turnaround shift away from the filed ETD and any
  actual departure/arrival delay from the tracker; cancelled/diverted flights are always LATE.
  Projected actuals are converted to an in-block delay the same way the chain computes the next
  turnaround (landing + scheduled taxi-in, or take-off + remaining block time), so the timing
  colour always agrees with the revised next ETD. The turnaround/delay chain only ever links
  flights on the same aircraft and uses the actual/coordinated in-block plus the airport's
  minimum turnaround (base + outstation buffer).
- **Arrival briefing** (in the **Arrival** tab of Flights, and on the My flight page) shows the destination airport's
  name, local time, elevation, type, home-base/outstation role, runways and live METAR, plus the
  turnaround required there for the next flight. The **turnaround before departure** (the
  previous leg of this aircraft: previous landing, minimum gap, earliest off-blocks, spare time
  and any Dispatch shift) is its own card on the My flight page; its header shows
  `after LX1021 · +35' spare` (or `first flight for HB-JBA`).
- **Turnaround services** dropdown (inside the Arrival briefing) contains the rule-based plan
  computed for every flight (see
  below): ground power & air (`APU OFF / GPU + PCA / APU ON`), cabin cleaning, lavatory, potable
  water, refuelling, baggage/cargo method, passenger access and pushback. Each service line names
  the ground support equipment that performs it (e.g. *Refuelling — hydrant dispenser · Equipment:
  Hydrant dispenser*), so equipment is listed once, next to its service — there is no separate
  ground-support-equipment list. The **Handling notes** dropdown carries the outstation/home-base
  notes and the planning assumptions.
- These turnaround numbers are **planning minimums**, not a promise that every service happens
  on every turn. Real ground time varies with stand, handling, traffic and de-icing, and short
  turns focus on the critical path (deboard/board, baggage, walkaround, boarding).

### Turnaround planning rules

The plan is derived from the **aircraft family** (light A220/E-Jet, medium A320/A321, heavy
A330/A340/B777), **airport tier** (home base LSZH/LSGG; major = large scheduled airport, e.g.
Palma; regional = other scheduled airport; limited = small/unscheduled), and the **next sector**
(the next filed leg on the same aircraft from this airport — its block time and local departure
hour). If no onward leg is filed, Dispatch plans for a typical **90-minute** sector departing after
the minimum turnaround.

| Area | Rule (planning assumptions) |
| --- | --- |
| **APU / power** | **Curated airport rules first** (AIP / airport user regulations) for LSZH, LSGG, EGLL, EHAM, LEPA, EDDF, EDDH, EDDL, LFPG, LFPO, LFPB, LFML, EKCH, ESSA, LEMD, LEBL and EGGD — each with its own arrival shut-down limit and restart minutes (see `docs/apu-research.md` for the research and sources). **Uncurated airports:** home base / major -> FEGP + PCA, APU off (restart ~15 min narrowbody / ~30 min widebody before ETD); **regional outstation** -> APU stays ON for short turnarounds (≤45 min narrowbody/light-medium, ≤60 min widebody) or widebody aircraft, otherwise mobile GPU + PCA preferred and APU off once connected; **limited handling** -> APU stays on. |
| **Catering** | Based on next-sector block: **under 50 min** -> not required / no catering truck (SWISS-style water & chocolate only, no Saveurs service); **50-179 min** -> required, standard short/medium-haul service (Saveurs, bar stock, cold meals; hot meals in Business on longer sectors); **180-359 min** -> required, enhanced hot-meal service; **360 min+** -> full long-haul multi-service catering. Widebody upgrades standard to enhanced. Time of day (breakfast/lunch/afternoon snack/dinner/night) is shown in the item. |
| **Cabin cleaning** | **Under 90 min** -> quick tidy (rubbish, seat pockets, lavatories, galleys, security search); **90-359 min** -> standard clean; **360 min+**, or widebody with a 180 min+ next sector -> deep clean. |
| **Lavatory** | Full service (drain/rinse/recharge, restock) when the next sector is **60 min+** or the aircraft is widebody; otherwise check / top-up as required. |
| **Potable water** | Full uplift for widebody or **6h+** sector; top-up for **2h+**; check only below 2h. |
| **Refuelling** | Hydrant dispenser at home base and major airports; fuel truck at regional/limited airports. Uplift to crew/SimBrief figure; tankering check. |
| **Baggage / cargo** | A220/A320/E-Jet: bulk hold -> belt loader + baggage tug & carts. Widebody: ULD containers/pallets -> cargo high-loaders + ULD dollies + tug. |
| **Passenger access** | Home base/major: jet bridge (stairs at remote stand). Regional: passenger stairs. Limited: passenger stairs or A220 built-in airstairs. |
| **De-icing** | Rig on standby only for November-March departures (on request if frost/snow/freezing precipitation); otherwise on request only. |

Aircraft size classification (light/medium/heavy) is kept strictly inside this logic
(turnaround buffers, service levels, equipment, APU policy) and is no longer displayed anywhere
in the UI. Full APU research notes and airport-by-airport sources are in
[`docs/apu-research.md`](docs/apu-research.md).

Every departure also lists the **pushback tug + towbar** and **chocks & safety cones**; heavy
flights add a **crew change & dispatch** item. The equipment list is built from the same plan, so
e.g. a very short A220 hop from Zurich shows FEGP/PCA, jet bridge, belt loader, hydrant dispenser
and lavatory truck — but no catering high-loader.

Sources behind the assumptions: Heathrow APU use OSI 078 (FEGP/PCA first, GPU then APU; APU off
within 10 min of arrival; APU start no more than 15 min narrowbody / 30 min widebody before ETD),
Heathrow arrival/turnaround/departure OSI 093, Airbus A320 airport planning / Turnpilot narrowbody
turnaround steps, SWISS onboard catering pages (Saveurs not offered under 50 min; hot meals in
Business on longer short-haul sectors; long-haul meal services), and IATA/ICAO flight-length
definitions for short/medium/long-haul.

Turnaround coordination never pulls a flight earlier than the time the pilot filed.

## Gates & flight progression

- **Gates are entered by the pilot**: every flight carries a manual **departure gate / stand**
  (at origin) and **arrival gate / stand** (at destination). Type the stand you were given in
  the **Gates** section on the **My flight** page and press **Save gates** (the **Departure** tab
  on Flights shows the same gates read-only). Gates are shown on the
  flight slip (`Gate A48 → B12` badge), in the Gates section summary (`ZRH A48 → BER B12`) and
  in the flight release sheet (`Gates` fact). For a turnaround the previous leg's **arrival
  gate automatically becomes the departure gate of the return flight** (shown with a small
  "Carried from ... arrival gate" note) until you type a different departure gate.
- No lookup, no suggestions and no borrowed stands: if you want a gate filled, type it yourself
  (or use the airport's / Google Flights' own website).
- Inputs accept letters, numbers, spaces and `- / .` (max 12 characters, normalised to upper
  case); an empty field clears that gate.
- **Gate = stand**: at ZRH, GVA and BER the gate code on the board *is* the aircraft stand
  (e.g. ZRH `A74` = Dock A stand A74; ZRH `B`/`D` share Dock B, `E` is Dock E via Skymetro;
  BER `T1 A06` = Terminal 1, pier A, stand 06; FRA `T1 A62`, MUC `T2 K18`, OSL `D11`). The
  Gates section labels the fields “gate / stand” and shows a short reminder of what the letters
  mean at ZRH / GVA / BER / FRA / MUC / OSL.
- **Never voids the release**: changing gates is a stand assignment, not an OFP amendment — a
  signed flight release stays valid. Gate changes are logged in the flight-plan events (`gate`).
  Gates are cleared automatically when origin/destination/flight number change.
- **Cloud sync (optional)**: gates are always stored in the local database. They are also synced
  through Supabase once the optional columns exist — run the four
  `alter table public.flights add column if not exists ...` lines for `dep_gate`, `arr_gate`,
  `gate_source`, `gate_ref` from `supabase/schema.sql` in the Supabase SQL editor (restart the app once).
  Until then the app pushes/pulls flights without gate columns and keeps gates on this device.
- **Navigation & global time mode**: the top bar tabs are **Home | Flights | My flight | My
  schedule | Flight Plan | Fleet | Assistant**. A **LT / Z** toggle sits in the top bar and
  switches every displayed time between airport local time (LT, in each airport's timezone) and
  Zulu/UTC (`1700Z`), persisted across sessions. Slips, countdowns, timelines, trackers, forecast,
  Home and My schedule all follow it; the secondary line always shows the other mode.
- **Home - Today's flights**: an airport-board strip of recent flights, latest ETD on top (ETD
  descending). Only the times, flight number, route, aircraft type/registration, status, timing
  and gates are shown - no pilot, FL or tags. A flight clears from Home 24 h after it ended and
  cancelled flights are hidden. A thin vertical line separates the flight number from the
  route on Home rows, Flights slips, flight details and My schedule. The timing/status badge
  is an **oval pill that cross-fades**
  every 4 s from the timing label (ON TIME / DELAYED / LATE, green/orange/red) to the flight
  status (SCHEDULED / ACTIVE / COMPLETED, neutral or active colours) and back again; the pill
  fades its label out, swaps the single label while hidden and fades it back in, so the two
  labels can never overlap mid-transition; it has the
  same width for both faces so nothing shifts. The same pill is used on the Flights slips and
  My schedule rows (cancelled flights show a static red CANCELLED pill).
- **Home - Flight map (bottom of Home)**: a dark **Leaflet + Protomaps vector map** using the
  **same tile source and black style as the ElevateX public map**
  (`api.protomaps.com/tiles/v4/{z}/{x}/{y}.mvt`, Leaflet 1.9.4 + protomaps-leaflet 5.1,
  bundled under `app/static/vendor/`; the base map needs internet). It shows **only your filed SWISS
  Dispatch flights** - not real-world traffic. Aircraft are **white airliner silhouettes with
  a red stripe on the tail/rudder** (no outline), rotated to their heading. Unselected flights
  show no route lines (the Routes layer was removed); scheduled flights sit at their origin and
  active flights follow the tracker position when available (otherwise interpolated along the
  route by elapsed time). **Completed (and cancelled) flights are not shown on the map at all**
  - the map only holds active and scheduled flights, so the Completed filter is gone.
  **Clicking a flight** shows the **whole planned SimBrief route through its waypoints** with
  waypoint triangles, names and airway/procedure labels (e.g. `DEGE5L`, `NATC`, `PARCH3`),
  with everything the aircraft has **not flown yet in very dark grey**, and - for flights the
  user actually flew (tracker snapshots from `track_snapshot`) - the **flown trail coloured by
  altitude** like a flight tracker on top (red/amber low, yellow, green, blue, purple high).
  Flight info in the side panel is white text. All map controls live behind a small **gear
  button in the top-left corner of the map**: the popover holds the flight filter
  (`All / Active / Scheduled`), the layer toggles below and the zoom buttons (`-`, `+`,
  `Reset`), so the map header stays clean. Map layer toggles:
  - **Weather** - live precipitation radar overlay (RainViewer public radar tiles, latest frame).
  - **Wind** - opens the real **Windy.com interactive animated wind map** embedded full-size
    over the map stage (official `embed.windy.com` surface wind layer, centred on the current
    map position). Our flight overlays are hidden while Windy is showing; toggle **Wind** off
    (via the gear menu) to return to the SWISS flight map. Uses Windy.com's own forecast data
    and animation, not a local approximation.
  - **Satellite** - switches the base map to Esri World Imagery satellite tiles with place
    labels; toggle off to return to the black Protomaps map.
  - **Waypoints** - optional mode that draws every displayed flight's route and all its
    waypoints (named waypoint markers, key labels at world zoom and all labels when zoomed
    in) so you can see where all routes are flying; default off keeps unselected flights
    route-free.
  The Home map shows **active flights only** (scheduled/upcoming and completed flights are
  hidden); each active flight has a simple white great-circle curve from departure to arrival
  (IFE-style), and its SWISS red (#E60005) plane icon follows that curve exactly (projected to
  the nearest point on the line, heading tangent to it) with a thin white outline. Departure
  and arrival airports are marked with a grey dot containing a smaller red dot. The
  `All / Active` filter applies to both map and list; search by
  flight, route, registration, type or gate. Click a flight (or pick one from the list) to
  highlight its route and show a side card with status / timing chips, airports, % flown,
  distance and remaining nm, Est. off-blocks / Est. on-blocks / Air time, live ALT / GS / HDG
  when tracked, gates and an *Open flight* shortcut. Picking a flight from the list fits its
  whole route on the map. The list updates whenever the flights refresh (10 s while live, 60 s
  idle). The map is locked to the world bounds and cannot be zoomed out further than the map
  area (min zoom follows the container size). Drag to pan, wheel or +/- to zoom, Reset fits
  all your flights. The in-map legend pill is gone (the gear menu holds the controls). Base map
  attribution: Protomaps / OpenStreetMap; active layers add RainViewer / Windy.com / Esri credits.
- **Flights page - read-only tracker for everyone**: the summary counts are also the status
  filters - **All flights / Active / Scheduled / Completed** (plus the Registration selector;
  an empty filter offers *Show all flights*). Order: **Active first** (oldest live flight on
  top), then **Scheduled** (soonest departure first), then **Completed** (most recent first),
  then **Cancelled at the bottom in red**. Every slip is read-only (no Follow / Amend / Cancel
  buttons): times (LT or Z), air time, flight number + route + aircraft + airline, the
  cross-fading oval timing/status pill (see Home), the gate tag when gates are set, and the
  tracking line. Editing lives on
  **My flight** and **My schedule**.
- **Tracking line (progress bar)**: the slim bar runs **take-off to landing / on-blocks** with a
  small plane icon riding **on top of the line** on a white disc. It stays parked at the start
  (0 %) until the aircraft is **actually airborne** (ATOT = `actual_off_utc`; off-blocks AOBT
  alone is not enough). Once airborne it follows the tracker position along the route (projected
  onto origin -> destination; falls back to elapsed time / planned window; pinned **full** on
  landing ALDT / landed and on completion). It is **coloured by timing evolution**: green while
  on time or early, orange when the delay is 15-44 min and red at 45+ min, interpolated from the
  actual/projected departure delay to the arrival delay so the line changes colour where the
  flight crossed a band. Position updates glide smoothly (CSS transition) and refresh with every
  tracker poll.
- **Countdown card**: there is no "NEXT" milestone and no phase rail. Left: the countdown
  (`EST. OFF-BLOCKS IN` / `EST. ON-BLOCKS IN` / `EST. ON-BLOCKS OVERDUE`, stopping on
  `COMPLETED` / `CANCELLED`). Right: `STATUS` with the **actual phase** of the flight
  (`ON STAND -> PUSHBACK -> TAXI -> TAKEOFF -> AIRBORNE -> LANDING -> TAXI -> AT STAND`; once
  completed `STATUS` reads `PROGRESS DONE`). The three time columns are **Est. off-blocks**
  (ETD), **Est. on-blocks** (ETA, with the live wind-aware ETA line when airborne) and
  **Air time**. The operating aircraft's photo sits behind the card, the card background is
  transparent and the timing colour (green on time, orange delayed, red late) is its border
  only. The phase is derived every second from ElevateX actuals/status combined with
  GSX on the ground: pushback only while GSX's pushback is active; taxi-out only once off-blocks
  (AOBT/taxi) is reported and GSX does not say the aircraft is still on stand (so spawning in on
  stand never reads TAXI); take-off for the first 4 minutes after ATOT, airborne after that;
  landing after touchdown until GSX taxis / 2 minutes pass; at stand once GSX reports parked or
  the flight is on-blocks (AIBT).
- **Air time**: instead of "block time" the UI shows **Air time** everywhere (slip, countdown,
  My flight, My schedule): block time minus the planned SimBrief taxi-out and taxi-in
  (`air_time_min` in the payload, served from `simbrief_params.taxiout/taxiin`; falls back to
  block time when those are not set). The release sheet still shows both where relevant.
- **Timeline**: runs the whole flight - OFP review & release, Boarding, Doors closed,
  Pushback, Take-off, Top of descent (wind-aware forecast or plan), Landing, On blocks -
  with actuals marked `ATOT` / `ALDT` / `AIBT` when known. Offsets are shown in **minutes** from
  ETD (`-60 min`, `+5 min`, ...). Times are in LT or Zulu per the top-bar toggle. Each step is
  colour-coded by its delay: **green** on time/early, **orange** delayed 15-44 min, **red** late
  45+ min, with a small legend. Milestones are never struck out by the clock alone: OFP is done
  when the release is signed, the ground ones once the aircraft actually moved (AOBT/ATOT),
  Take-off when airborne, Top of descent once airborne and passed, Landing on ALDT/landed and
  On blocks on completion.
- **Flight details (Flights page)**: header with flight number, route, aircraft, pilot, a
  `MY FLIGHT` shortcut for your own flights and a `READ-ONLY` tag for other pilots' flights,
  the countdown card, then two tabs **Live | Weather** that **auto-fade to the next tab every
  20 s** (a manual click restarts the cycle):
  - **Live** - *Flight forecast* (wind-aware ETA + top of descent, below), *Live tracking*
    (AOBT / ATOT / ALDT / AIBT in LT or Zulu, tracker status and last observation, plus
    lat/lon and ON GROUND/AIRBORNE), the **Flight data** card and the *Timeline*. The
    **Flight data** card shows **ALT, ELEV (departure/destination field elevation), SPEED,
    V/S, HDG, WIND, OAT and SQUAWK**; its unit values cross-fade every 3.8 s between
    **ft ↔ m** (altitude and elevation), **km/h ↔ mph** (ground speed) and
    **fpm ↔ m/s** (vertical speed). Without live altitude it shows the planned cruise
    level; elevation follows the departure airport on the ground and the destination airport
    when airborne. The **countdown card** has the operating aircraft's photo as its
    background (a soft dark scrim keeps the text readable): the card background is transparent
    and the timing colour is its border only. On the wide **My flight** card the layout is
    split instead: the left half uses the timing colour (green on time, blue early, orange
    delayed, red late) and holds all timing values, while the aircraft photo sits on the
    right in its own aspect ratio (never stretched across the whole bar), with a narrow
    faded transition into the photo. When the actual off-blocks / in-blocks time (or the
    live forecast on-blocks time) differs from the estimate by at least a minute, the
    estimated time is struck through in grey and the new time is shown next to it.
  - **Weather** - full-size METAR boards for the **arrival and departure airports** (icon,
    temperature, condition, visibility/wind/QNH/dew point/clouds/category, raw METAR, observed
    time). The two boards cross-fade in and out every 12 s; the pane title above each board
    names the airport being shown. Departure/arrival gates, briefings and the other flights on
    the registration stay on **My flight**.
- **My flight page (top-level, owner only)**: only the active flight or the next upcoming flight
  (soonest filed ETD) - there is no all-flights picker; completed flights disappear and the
  next upcoming flight takes over automatically. **Amend** / **Cancel flight** (or **Restore
  flight**) buttons sit in the header, followed by the **Full route** text strip showing the
  whole filed route string. While GSX is live on the ground the status chip and countdown
  phase show GSX's actual phase word (BOARDING, DEBOARDING, CATERING, REFUELING, ...) instead
  of SCHEDULED / ON STAND. Two columns:
  - **Operations** - **Pre-flight order** guide (6 numbered steps with pop-up tooltips on\n    hover/tap: OFP -> sign release -> gates -> turnaround & services -> ground time -> follow\n    live), countdown, Timeline, **Gates** (editable inputs + **Save gates**), **Flight
    release**, **Open OFP** / **Generate on SimBrief**, the flight plan log and remarks.
    All turnaround content lives in the collapsible **Turnaround** dropdown in the Briefing
    column: **Turnaround before departure**, **Turnaround after this flight** (ground time,
    outstation/next sector) and a nested **Services** dropdown for the current departure
    turnaround listing only the **required handling** items plus GSX live states (oval
    service tags, no APU tag).
  - **Briefing** - Flight forecast, Live tracking, one **Weather** card whose Arrival and
    Departure airport boards cross-fade every 12 s, then the **Arrival** and **Departure**
    airport cards. Each airport card shows the airport info and that flight's arrival or
    departure gate (no extra note), plus two collapsible sections: **Runways** (runway
    list) and **ILS / LOC frequencies** (runway ILS/LOC frequencies in MHz taken from the
    SimBrief OFP takeoff/landing runway tables). Weather is no longer duplicated inside the
    airport cards.
  - All turnaround content (before departure, after this flight / ground time and turnaround
    services) is grouped into one collapsible **Turnaround** dropdown at the bottom of the
    Briefing column; the transition between the timing-coloured half of the wide countdown
    card and the aircraft photo is faded. Flight numbers use the normal white (dark theme) /
    ink text colour instead of red (cancelled flights stay red).
  - The destination **Turnaround after this flight** card includes the home-base/outstation
    badge, turnaround time, outstation note, next sector and the ground-time override; the
    nested **Services** dropdown (under Turnaround) carries the required handling list and the
    GSX live service states (Catering, Refueling, Cleaning, Lavatory, Water, Boarding,
    Deboarding, GPU, De-icing, Pushback, Jetway, Stairs) with a "Ground services from GSX"
    line, updated every 3 s.
  Below the two columns, the **Route map** card shows the flight's real SimBrief OFP route
  on the same dark Leaflet + Protomaps map as the Home page: the route line and every waypoint
  are drawn in blue, fitted to the whole route. A **Labels on / Labels off** button toggles
  the waypoint labels; waypoints are canvas circles (fast) and the map is only resized/redrawn
  when the route or container size actually changes, keeping it smooth. It only draws the
  stored SimBrief OFP navlog route (never a simple origin-destination arc) and shows a clear
  message until that route is available; the navlog is refreshed automatically when missing
  or missing frequencies, and when **Import SimBrief OFP** updates the route.
  Other pilots never see this page's flights or the release; in single-pilot local mode every
  flight is yours.
- **My schedule page (top-level, owner only)**: your flights in agenda order - **Active now**,
  **Upcoming**, **Completed**, **Cancelled**. Each row shows ETD/ETA (LT or Z), date, air time,
  flight number, route, destination, the cross-fading oval timing/status pill, aircraft and gates, with **Open** (full My
  flight briefing), **Amend** (opens the Flight Plan form) and **Cancel** / **Restore**. A
  cancelled flight stays visible in **red** under Cancelled until restored. "+ File a flight"
  jumps to the Flight Plan tab.
  Active flights (including early boarding / pushback / taxi detected from GSX or live
  telemetry) are grouped under **Active now** and labelled ACTIVE rather than Upcoming. Each
  row's left colour bar follows the timing code (green on time, blue early, orange delayed,
  red late).
- **Smoother / faster live updates**: ElevateX is the primary source for everything except
  ground ops. Tracker TTL is **3 s** (`DISPATCH_TRACKER_TTL`) and the UI polls live flights
  every **3 s** while a flight is active, moving or in GSX ground operations (or within 20 min
  of ETD), otherwise 60 s; the 1 s tick keeps countdowns, timeline highlighting and the
  tracking line fluid between polls. The live phase updates immediately from telemetry:
  **ground speed > 50 kt on the ground = TAKEOFF**, then **CLIMBING** (vertical speed
  >= +300 fpm), **CRUISE** (level), **DESCENT** (<= -300 fpm), **APPROACH** (low/near the
  destination), **LANDING** (touchdown/landing roll) and **TAXI** / **AT STAND**; movement
  also makes the flight LIVE as soon as the tracker reports off-blocks/taxi/airborne, even
  before the scheduled ETD.
- **GSX stays internal**: the GSX status card is no longer shown in the UI. GSX is polled
  every 3 s on the ground and combined with ElevateX to derive the ground phase (pushback /
  taxi / at stand) and to complete landed flights at the stand. While a flight is in the
  climbing / cruise / descent phases, GSX polling pauses automatically and resumes for
  approach, landing and ground operations.
- **Past (completed) flights cannot be amended**: once a flight is completed it is kept as\n  flown - the Amend buttons are hidden on My flight / My schedule (VIEW ONLY badge), and\n  `PATCH /api/flights/{id}` returns **400** *Completed flights cannot be amended.* for\n  any operational change. Only ops settings (gates and the ground-time after this flight)\n  remain editable.\n- **Only the pilot flying a flight can change it - others get a read-only preview**: the
  **Flights** page is a read-only tracker for everyone. When a pilot is signed in on the shared
  fleet, a flight owned by another pilot carries a `READ-ONLY` tag in its details header (no
  MY FLIGHT shortcut), gates are static fields, and My flight / My schedule only list your own
  flights. The API enforces the same rule: `PATCH /api/flights/{id}` (times, aircraft, route,
  gates, `turn_min`, `cancelled`), `DELETE /api/flights/{id}`, `POST`/`DELETE
  /api/flights/{id}/release` and `POST /api/flights/{id}/ofp-plan` return **HTTP 403** "Only the
  pilot flying this flight can change it - other pilots see a read-only preview." for anyone
  but the owner. Filing a new flight, viewing everything public and the Dispatcher Assistant
  are not affected; in single-pilot local mode (no signed-in user) every flight is yours.
- **Configurable turnarounds**: besides the per-aircraft base minimum gap (Fleet → airframe →
  *Minimum gap*, 10–240 min), a flight can carry its own **ground time after this flight** for the
  next leg of the same aircraft from its destination. In **My flight → Turnaround after this
  flight** enter a value and unit — **minutes, hours or days** (1 minute up to 7 days / 10080
  min; e.g. `90 minutes`, `3 hours`, `2 days`) — and *Save ground time*; *Use rule* clears it.
  The override replaces the airport/aircraft rule (base + outstation buffer) for the chain: the
  next flight's coordinated ETD becomes `this flight's in-block estimate + ground time`, the
  turnaround cards show a `CUSTOM` badge with the duration, and the chain note mentions the
  custom ground time. It is stored as `_turn_min` in `simbrief_params_json`, synced through the
  usual `simbrief_params_json` column (no schema change), never sent to SimBrief's prefill form
  and never voids a signed release (PATCH `{"turn_min": 90}` / `{"turn_min": null}`; out of range
  → HTTP 400).

## Flight following (Volanta or ElevateX)

Dispatch can follow **your** filed flight with either **Volanta** or **ElevateX** (choose the
tracker under Settings → Flight tracking). Both write actual off-blocks, take-off, landing and
in-block times, status and position to the flight, and an actual in-block recalculates the
aircraft's downstream turnarounds.

### Volanta

- Enter your **Volanta username** in Settings → Flight tracking → Tracker: Volanta. No password
  is needed: Dispatch reads Volanta's public profile, your recent-flight logbook
  (`GET /api/v1/Profiles/{username}` then `GET /api/v1/Flights/user/{userId}`) and the public
  live feed (`GET /api/v1/Flights/Volanta/Slim`).
- **Completed flight**: the last five Volanta logbook flights are matched to your Dispatch flight
  by callsign / flight number within an 18-hour window of its planned block. Exact block times
  (`offBlocksTime` / `onBlocksTime`, validated take-off/landing times when present) are applied
  and the next flight's ETD is revised.
- **Live flight**: while a Dispatch flight is near its planned window, the live feed is filtered
  to `networkUserName` = your username and your aircraft registration/callsign/flight number. It
  supplies position, altitude, ground state and the phase: `boarding`/`taxi` before take-off,
  `airborne`, then `landed` when on the ground near the destination. Provisional
  off-block/take-off/landing times are taken from the first observation of each phase and are
  replaced by exact logbook times when Volanta saves the flight.
- **Private profiles**: if your Volanta flight history is not public, paste an optional bearer
  token (from a Volanta web request's Authorization header) in Settings. It is stored locally and
  never returned to the browser.
- Volanta's `actualRealTime*` fields are occasionally inconsistent (e.g. an on-blocks time before
  off-blocks); Dispatch prefers the canonical `offBlocksTime`/`onBlocksTime` and drops impossible
  take-off/landing times.
- The Volanta tracker caches API responses for ~8 seconds and only downloads the large live feed
  when one of your aircraft's flights is near its planned window.

### ElevateX

**ElevateX** watches **your** filed flight via the public live traffic
feed behind <https://map.elevatex.app>:
`GET https://api.elevatex.app/live/elvtx-traffic.json` (no key needed; an optional bearer token
is supported for protected endpoints). It normalizes actual off-blocks, take-off, landing and
in-block times (AOBT/ATOT/ALDT/AIBT), a status and a position snapshot, then writes them to the
flight and recalculates its aircraft's downstream turnarounds. The live indications from the feed
are stored alongside the position (`track.position`): **ALT** (`alt_ft`), **GS** (`gs_kt`, from
`groundSpeed` m/s), **HDG** (`hdg`), **VS** (`vs_fpm`, from `verticalSpeed` m/s), **WIND**
(`wind_dir` / `wind_kt`, from `windSpeed` m/s), **OAT** (`oat_c`), **XPDR** (`xpdr`), plus the
feed's own estimates **`est_on_utc`** (`eldt`) and **`est_in_utc`** (`eibt`) — shown in the Live
tracking card and used by the flight forecast as a cross-check (ElevateX ETA).

- Set **ElevateX user ID or username** in Settings so only *your* flight is applied; the feed is
  also matched by registration and flight number / callsign.
- Field mapping: `aobt`/`offBlocks` â†’ out, `atot` â†’ off, `aldt` â†’ on, `aibt`/`onBlocks` â†’ in;
  `completed`/`cancelled`/`divertedAt` â†’ status; `position` gives lat/lon, altitude
  (metres â†’ feet) and ground state.
- The feed only lists live aircraft, so the last applied actuals remain stored on the flight
  after it drops out. If ElevateX reports the flight as scheduled/boarding again, stale actuals
  are cleared.
- Without a user ID / username the selected tracker reports a clear error in **Flight details**
  and asks you to open Settings; there is no mock/simulated or disabled tracker mode anymore.

Live statuses drive the flight progression barElevateX is the primary source for everything in flight: live statuses drive the tracking
line, the slip status chip (SCHEDULED / ACTIVE / COMPLETED), the actual AOBT/ATOT/ALDT/AIBT
times, the live indications in the **Flight data** card, the position in the **Live tracking**
card and the flight forecast.
Tracker polling TTL is 3 s (`DISPATCH_TRACKER_TTL`) and the UI polls live flights every 3 s,
so updates stay in sync with ElevateX. Cancelled flights are ignored by tracker matching.

### GSX ground status (local, works without a tracker)### GSX ground status (local, works without a tracker)

**GSX Pro** is still read on this PC (`app/tracking/gsx.py`, polled via `GET /api/gsx` every 5 s
while the window is visible) but its status card is **hidden in the UI**: GSX is used internally
together with ElevateX to derive the ground phase shown in the countdown card's `STATUS`
(pushback / taxi / at stand) and to complete landed flights at the stand. The API payload keeps
the GSX phase, status sentence, running service progress (`done/total pax`) and service chips.
It runs entirely without a tracker:

- **GSX Remote API (primary)** — GSX Pro serves a WebSocket on `ws://127.0.0.1:8744`
  (GSX Settings → Network → *Remote control server*; port overridable with
  `remote_server_port` in `%APPDATA%\Virtuali\CouatlAddons.ini`). Dispatch sends
  `{"type":"subscribe","id":"subscribe","channels":["state","prompts","toasts"]}` followed by the
  `state.get` command, reads the state snapshot and keeps applying `patch` frames until the stream
  goes quiet (~0.5 s). GSX Pro 4.1.2 sends a minimal first snapshot and the real state only in
  reply to `state.get` / as patches — that is why the lookup requests it explicitly. From the
  state it uses GSX's own status sentence `stateText` (e.g. *Our airplane is at the gate*), the
  `statusHtml` lines (aircraft / airline / route), `aircraft`, `operators` (handling, fuel) and
  `services[]` (`id`, `displayName`, `state` word + `stateRaw`, `stateText`, `progressText`,
  `operator`). GSX's airborne sentences (*Our airplane is cruising*, *Our airplane is in flight*,
  *Our Fenix A320 is cruising*, …) are shown with Dispatch's own wording: headline **AIRBORNE**,
  detail **Aircraft airborne**. Headline: a running service wins (Pushback → Boarding →
  Deboarding → Refueling → Catering → … others), otherwise the phase comes from `stateText`
  (Airborne / On stand / Boarding / Pushback / Taxiing …). Services in play are shown as chips
  (*Boarding · In progress · Boarding passengers in 4m*, *Refuel · Requested*, *Catering ·
  Completed*); services that are only available are hidden. For passenger boarding/deboarding the
  count is the **real cabin total**: GSX 4.1.2's `progress`/`progressText` reports a misleading
  fraction (e.g. `76/76`, the total mirroring the done count), so Dispatch reads
  `detail.pax = {done, total}` (falling back to the `pax 76/173` line of `statusText`) and shows
  `76/173 pax` on the chip and as the card headline. The chip tooltip carries GSX's full
  `statusText` (bus, holds, ULDs, running timers).
- **GSX completes the flight at the stand** — a landed flight (actual landing time recorded, or
  tracker status `landed`) whose aircraft GSX reports parked/serviced (`On stand`, `Deboarding`,
  `Boarding`, `Refueling`, … — not `Taxiing`) gets its in-block time recorded on the first such
  observation if the tracker has not sent an AIBT yet, and the flight turns **completed**
  (COMPLETED, progression bar grey/full, release locked, countdown card shows COMPLETED / DONE).
  A later tracker AIBT overwrites that time
  and re-coordinates the next turnaround as usual. GSX's "On stand" at the origin gate before
  departure never completes a flight.
- **Couatl log fallback** — when the remote server is off or not answering, Dispatch reads the
  tail of `%APPDATA%\Virtuali\Couatl.err`: the last `AssistanceServices.showMessage()` text
  (e.g. *Boarding completed*, *Deboarding completed*) and whether a GSX sim session is running
  (`GSX SimStart` / `GSX SimStop`). If the remote server is disabled, the card says so:
  *“GSX Remote control server is off — enable it in GSX Settings → Network.”*; when MSFS is not
  running the phase is simply `GSX not running`.
- No GSX installation (`%APPDATA%\Virtuali` missing) → the section is hidden. Nothing here needs
  SimConnect or the internet; `DISPATCH_GSX_DIR` overrides the Virtuali folder for tests.

While one of your own flights is live (tracked status boarding/taxi/airborne/landed), new flight
plans cannot be filed for an off-blocks time before that live flight's coordinated ETD â€” the API
rejects earlier filings with a clear error. This keeps your rotation sequenced in real time.

The tracker poll is throttled by `DISPATCH_TRACKER_TTL` seconds (default 6 s) unless Refresh is pressed. The
header weather tab shows an icon, temperature and rotating details (visibility, wind, QNH, dew
point, humidity, clouds, flight category) parsed from the LSZH METAR, fetched from
aviationweather.gov and cached for five minutes. Hovering the tab shows the observed time and raw
METAR. The Flight following panel shows the active tracker, any error, the reported actual times
(UTC and local) and position, plus the last five flight-plan events.

## Flight release (OFP review & PIC sign-off)

Real-world the **flight release** is the dispatcher's/OCC's Operational Flight Plan (OFP) release that the
Pilot-in-Command reviews and signs before departure — normally around report time / the **OFP review**
milestone (default **−60 min** before ETD, configurable via `ofp_offset_min`), and always before
boarding closes and off-blocks. Dispatch mirrors that:

- **Flight release** lives on the owner-only **My flight** page (other pilots never see it).
  The `OFP review & release` timeline milestone stays **due** until the release is actually
  signed (it is not marked done just because the clock passed it). A cancelled flight cannot be
  signed until it is restored.
- **Review & sign**: the modal shows the dispatch release sheet (flight, aircraft, route, times,
  altitude, cost index, pax, alternate, route, remarks) with the full SimBrief OFP / briefing PDF
  embedded in-app, then the signing steps **in order — sign first, then enter your name**:
  1. **Signature pad** (*1 Signature — sign below or paste an image*): draw the signature with
     mouse, pen or finger (pointer events on a canvas, with a baseline), or **paste an image**
     (Ctrl+V anywhere in the signing form, or the *Paste image* button reading the clipboard);
     **Clear** empties it. A signature on file for an already-released flight is loaded as the
     starting ink. The PNG of the pad is stored with the release (`release_signature`).
  2. **Then enter your name** (*2 Then enter your name*): the name field stays disabled until a
     signature exists, and must match the pilot profile name of the currently signed-in pilot
     (whitespace-normalised, case-insensitive; or the configured pilot name in local mode).
  3. Tick the review checkbox. **Sign & release** stays disabled until signature + matching name
     + checkbox are all present; the UTC signing time, canonical pilot name and signature image
     are recorded on the flight, logged in the flight-plan events (`released`), and the release
     itself is shared with all pilots through Supabase (the drawn image is local-only; it is
     cleared when another pilot signs/voids remotely or when an amendment voids the release).
  Backend enforcement on `POST /api/flights/{id}/release` takes `{signature, signature_image}`:
  the image must be a PNG/JPEG/WebP data URL (max ~500 KB, real PNG/JPEG/WebP bytes) and the name
  must match the PIC — otherwise `400` (*“Please draw or paste your signature first …”*,
  *“Please enter your name exactly as it appears on your pilot profile (PIC: …)”*).
  Voiding or amending the flight clears the signature. Remarks-only edits and operations
  settings - gate saves, ground-time / turnaround changes and the cancel flag - keep it.
- **OFP opens in-app**: the **Open OFP** button on the My flight page opens the same container in
  read-only *Operational flight plan* mode — release sheet + the full SimBrief PDF briefing
  rendered in-app via PDF.js, with a **Review & sign release** button when you are ready to sign.
  No external SimBrief window/tab is opened for viewing the OFP. The only link that leaves
  Dispatch is **Generate / refresh on SimBrief ↗** (a `dispatch.simbrief.com` prefill link, used
  only to create or refresh the OFP itself).
- **SimBrief briefing PDF**: the viewer fetches the full SimBrief PDF briefing for the flight's
  `static_id` (falling back to the latest SimBrief OFP if this flight has not been generated yet,
  with a route-mismatch warning), renders every page, and lets you **write on it** with
  pen/eraser, red/blue/black colours, undo and clear-page. Notes are stored per flight in
  browser `localStorage`. The download is proxied by the backend
  (`GET /api/flights/{id}/briefing` + `/briefing.pdf`) so the browser never needs SimBrief
  credentials.
- **Turning briefing pages**: clean circular **‹ / › arrows** sit on each side of the page
  (disabled at the first/last page, page count in the header), and with the **Turn page** tool
  selected (the default) you can **drag/swipe the page sideways** to turn it — a short drag
  springs back, a drag past ~16% of the page width turns. **← / →** also turn pages. Choose
  **Pen** or **Erase** (or a pen colour) to write on the page instead; drag only turns pages
  while Turn page is active.
- **Amendments void it**: changing any operational detail (times, aircraft, route, level, cost
  index, pax, alternate, SimBrief parameters) after signing clears the release and logs
  `release_void` — the PIC reviews and signs again. Remarks-only edits, gate saves, ground
  time changes and cancelling/restoring do not void it.
- **Void**: a signed release can be voided manually from the section or the modal; it can be signed
  again while the flight is not completed. Completed flights can no longer be signed.
- **Timing**: you can sign any time after filing; the section opens automatically and the flight
  shows `RELEASE DUE` once the OFP review milestone is reached.

## Pilot profiles & shared fleet (Supabase)

Dispatch uses **Supabase Auth + Postgres** so several pilots can fly the same shared SWISS /
Edelweiss / Helvetic fleet:

- **Sign in / Create profile**: open sign-up for now; Discord verification is planned so only
  SWISS virtual pilots from the Discord can join. Registration asks for **full name**, **date of
  birth**, email and password — full name and date of birth are mandatory (`400` if missing,
  future or invalid) so pilot data is accurate. The full name becomes the pilot's display name
  (greeting, flights owner, release PIC). While signed out the app shows the SWISS pilot login
  screen. The signed-in pilot is shown in the top bar as a chip with their photo / initials.
- **Pilot profile & identity card**: clicking your name in the top bar opens **My profile** with a
  realistic SWISS crew identity card in credit-card proportions (85.6 x 54 mm, `aspect-ratio`
  85.6/54, sized with container units so it scales): red tailfin sweep with “Crew identification
  card · Swiss International Air Lines Ltd”, official SWISS logo, guilloche security pattern
  (`app/static/id-card-pattern.svg`) with a faint Swiss cross watermark, pilot photo (upload
  JPG/PNG/WebP — resized to 480 px and kept on this device) with a hologram foil dot, full name in
  uppercase SwissHead, **date of birth**, **age** (computed from DOB), **Pilot ID (SimBrief)**,
  home bases (LSZH / LSGG), barcode, card number (`CH-…`), *Valid thru* and a two-line
  machine-readable zone. **Click the card (or “Flip card”)** to flip it to the back: magnetic
  stripe, signature strip with the pilot's name, hologram patch, issuing/fine-print text
  (“For flight simulation use only — not valid for real-world travel or identification”) and
  barcode. Long names step down in size and clamp to two lines, every value is ellipsised if it
  does not fit, and all card geometry is relative to the card width — so nothing overlaps the
  photo, data grid, footer or MRZ at any card width. Below the card is an edit form for full name, date of birth, SimBrief Pilot ID and
  photo, account email, **Sign out** and **Settings & API keys**. Works in cloud mode and as a
  local profile in offline mode. Full name, date of birth and SimBrief Pilot ID are stored in the
  Supabase account's `user_metadata` (no schema change needed) and mirrored into local settings;
  the photo stays local. `PATCH /api/auth/profile` accepts
  `{full_name, date_of_birth, simbrief_user, photo, display_name}` and validates each field.
- **Shared fleet**: the 134-aircraft SWISS (87) + Edelweiss (25) + Helvetic (22) fleet lives in the
  Supabase `aircraft` table. Registering, editing or removing an airframe updates it for every
  pilot. Flights are in the Supabase `flights` table, tagged with the pilot who filed them
  (`owner_id` / `owner_name`) and visible to everyone. Turnaround coordination and the
  back-to-ZRH/GVA indicator work across all pilots' flights.
- **Local cache**: SQLite still holds the airport/runway database, airframe reference data and a
  synced cache of fleet + flights. Every flight/aircraft read pulls the latest shared state;
  writes push the updated fleet + flights back to Supabase (including chain recalculation
  changes on other pilots' downstream flights). Pilot API keys (NVIDIA/ElevateX) stay local.
- **Project setup** (once per Supabase project): run [`supabase/schema.sql`](supabase/schema.sql)
  in the Supabase SQL editor. It creates `profiles`, `aircraft`, `flights`, `flight_events` with
  Row Level Security for authenticated pilots. `SUPABASE_URL` and the public `SUPABASE_ANON_KEY`
  default to this project in `app/config.py`; optional `SUPABASE_SERVICE_ROLE_KEY` in `.env`
  (never in the browser) lets the local backend auto-confirm new sign-ups so open registration
  works without an email round-trip. Without the service key, pilots confirm their email first
  (or turn off *Confirm email* in Supabase → Authentication → Email).
- **REST API**: `GET /api/auth/status`, `POST /api/auth/signup`,
  `POST /api/auth/login`, `POST /api/auth/logout`, `PATCH /api/auth/profile`; `/api/meta` exposes
  `auth: {configured, authenticated, user, auto_confirm, cloud_error}`.

## Settings (IDs and keys in the app)

Open **Settings** in the header. Values are stored locally in the SQLite `settings` table and
override `.env` / process environment; leaving a field blank clears the override and falls back
to `.env` or the default. Secret values are never sent back to the browser â€” the API only
reports whether a key is set (`configured` / `stored_secrets`).

| Setting | What it is |
| --- | --- |
| Pilot display name | Greeting on the Home page (`Welcome, …`). Empty in the base build (shows `Pilot`) until a pilot signs in to their profile or sets it here |
| SimBrief user ID | Your numeric SimBrief Pilot ID, used to import the latest OFP and for the OFP fetch link |
| Tracker | `ElevateX` (public live feed) or `Volanta` (logbook + live feed) |
| ElevateX user ID or username | Required when ElevateX is selected — identifies your flights in the ElevateX live feed |
| ElevateX feed URL / API key | Optional; defaults to the keyless public feed |
| Volanta username | Required when Volanta is selected — your public Volanta profile name |
| Volanta API token | Optional (secret) — only needed if your Volanta flight history is private |
| NVIDIA API key | Required for the Dispatcher Assistant; create one at `build.nvidia.com` (secret, masked in the API) |
| NVIDIA model | Any NIM chat model ID; default `meta/llama-3.3-70b-instruct` |

Milestone offsets (`ofp_offset_min`, `gsx_offset_min`, `boarding_offset_min`,
`close_offset_min`, `push_offset_min`) are accepted by `PATCH /api/settings` (range âˆ’480..120).

## Dispatcher Assistant (NVIDIA NIM)

The **Assistant** tab is a chat assistant wired to NVIDIA NIM's OpenAI-compatible chat completions
endpoint (`NVIDIA_BASE_URL`, default `https://integrate.api.nvidia.com/v1/chat/completions`).
Add your **NVIDIA API key** and optional model in Settings â†’ Dispatcher Assistant. Each request
sends a system prompt plus a compact live snapshot of your fleet, filed flights, timing codes,
turnarounds and destination briefing.

The assistant also has **tools** so it can act on your behalf when you ask it to plan or change
things â€” and still just chat for normal questions:

- `create_flight`, `update_flight`, `delete_flight` â€” file, amend or cancel flights (same
  validation, live-flight filing lock and automatic turnaround coordination as the UI)
- `update_settings` — pilot display name, SimBrief/ElevateX/Volanta IDs, ElevateX feed URL,
  NVIDIA model and milestone offsets (never API keys/secrets)
- `update_aircraft` â€” change an aircraft's base minimum gap, category or active status
- `search_airports`, `get_airport` (details + runways) and `list_flights`

Tool results are fed back to the model so it can explain what changed; the response also returns
the list of executed actions so the UI shows them and refreshes Home, Flights, Fleet and Settings
automatically. Flight IDs shown in the context (`[id=â€¦]`) are the IDs used for edit/delete. The
model needs to support NVIDIA NIM tool calling (the default `meta/llama-3.3-70b-instruct` does).
Chat history is kept in your browser (`localStorage`) and can be cleared with **Clear chat**.

## SimBrief

- **Import latest OFP** (Flight Plan tab) â€” pulls your most recent SimBrief flight plan and maps
  it onto a Dispatch filing; see the table under *Filing flights*.
- **Generate on SimBrief** (Flight following panel, and *Generate / refresh on SimBrief* in the
  OFP/release modal) — a `dispatch.simbrief.com/options/custom` link prefilled with airline,
  flight number digits, type, registration, origin/destination, origin-local ETD date/time,
  passengers, cost index, taxi times, alternate, initial altitude, route and a `static_id`
  (`DISPATCH_<flight id>`). This is the only SimBrief link that opens a new tab, because generating
  the OFP is done on SimBrief's site. Works without any user ID.
- **Open OFP** (Flight following panel) — opens the SimBrief OFP and briefing PDF inside Dispatch
  (in-app modal, no new window), resolved from your numeric SimBrief Pilot ID and the flight's
  `static_id`, falling back to your latest OFP with a route-mismatch warning. Only shown once a
  SimBrief user ID is configured.

## Keys and config

IDs/keys are best entered in **Settings**. `.env` values still work as defaults/fallbacks; copy
`.env.example` to `.env` if you prefer:

| Variable | Purpose |
| --- | --- |
| `DISPATCH_DB` | SQLite path (default `dispatch.db`) |
| `DISPATCH_HOME` | Primary home base ICAO, default `LSZH` (Zurich) |
| `DISPATCH_SECONDARY_HOME` | Secondary home base ICAO, default `LSGG` (Geneva) |
| `DISPATCH_AIRLINE` | Airline ICAO, `SWR` (SWISS) |
| `DISPATCH_PILOT_NAME` | Optional default display name for the Home welcome. Empty by default: the base build carries no personal data — each pilot's name comes from their own profile |
| `DISPATCH_TRACKER` | Default tracker: `elevatex` (default) or `volanta` (overridden by Settings) |
| `ELEVATEX_USER_ID` | Your ElevateX user ID or username |
| `ELEVATEX_URL` / `ELEVATEX_API_KEY` | Tracker feed URL and optional bearer token |
| `VOLANTA_USERNAME` | Your Volanta username |
| `VOLANTA_API_URL` / `VOLANTA_API_TOKEN` | Volanta API base (default `https://api.volanta.app`) and optional bearer token |
| `NVIDIA_API_KEY` | NVIDIA NIM API key for the Dispatcher Assistant (or set in Settings) |
| `NVIDIA_MODEL` | NVIDIA NIM chat model ID (default `meta/llama-3.3-70b-instruct`) |
| `NVIDIA_BASE_URL` | NIM API base URL (default `https://integrate.api.nvidia.com/v1`) |
| `SIMBRIEF_USER` | SimBrief user ID (Pilot ID), for OFP import and the OFP fetch link |
| `DISPATCH_TRACKER_TTL` | Minimum seconds between tracker polls (Refresh forces a poll) |

## Layout

```
desktop.py             Desktop launcher used by the Windows exe (splash, native WebView2 window, uvicorn)
assets/dispatch.ico    SWISS tailfin app icon (generated by the exe build)
requirements.txt       Runtime dependencies
requirements-build.txt Build tools (PyInstaller + Pillow)
dist/SWISS Dispatch.exe  Standalone Windows build (~30 MB)
app/
  main.py              FastAPI app and routes
  db.py                SQLite connection, schema init + migrations/legacy cleanup
  schema.sql           Tables (airline, airport, runway, aircraft, airframe_db, flight,
                       flight_event, track_snapshot, settings)
  swiss_fleet.py       Current 87-aircraft SWISS mainline fleet (Dec 2026) with types,
                       categories and base minimum gaps
  seed.py              SWISS (SWR) seed: bundled worldwide airports + runways, airframe
                       reference database, full 87-aircraft SWISS fleet, milestone settings
  data/airports.json.gz  Bundled OurAirports/airportsdata dataset (1.1 MB)
  data/airframes.json.gz Bundled Swiss-registry/SWISS airframe reference data (119 KB,
                       including fleet photos from Planespotters)
  data/swiss_fleet_photos.json  Planespotters photo URLs/credits for the SWISS fleet
  config.py            Env and paths
  version.py           __version__ + release build identity (app/_build_info.py, git-ignored)
  updater.py           Auto-update: feed check, SHA-256 verify, pending download, exe swap/restart
  tracking/
    base.py            TrackState + Tracker protocol + registry
    elevatex.py        ElevateX public live feed adapter
    volanta.py         Volanta logbook + live feed adapter
    gsx.py             GSX Pro ground status (Remote API WebSocket + Couatl log fallback)
    service.py         Apply states, snapshots, chain recalculation
  services/
    flights.py         Manual filing CRUD, validation, payload, block-time estimate, gates,
                       SimBrief OFP plan refresh, per-flight ground-time override
    opsmeta.py         Dispatch-only keys inside simbrief_params_json (_ofp_plan, _turn_min, _cancelled)
    chain.py           Turnaround coordination and turn context
    settings.py        Runtime settings (DB overrides env)
    times.py           Milestones, countdown, local â†” UTC helpers
    simbrief.py        Prefill/OFP URLs + latest-OFP import parser
    assistant.py       Dispatcher Assistant context + NVIDIA NIM client
    metar.py           METAR fetch, normalised weather summary + 5-minute cache
    airframes.py       Airframe DB search, online enrichment, registration & profile merge
  static/              Vanilla JS UI: Home, Flights (read-only tracker), My flight, My schedule,
                       Flight Plan, Fleet, Assistant, Settings
                       + welcome-hero.jpg and SWISS SVG marks
scripts/
  build_airport_data.py   Rebuilds app/data/airports.json.gz from the public datasets
  build_airframe_data.py  Rebuilds app/data/airframes.json.gz from the OpenSky snapshot
  build_exe.py            Builds dist/SWISS Dispatch.exe with PyInstaller
                          (--version X.Y.Z --repo owner/name bakes the auto-update feed in)
.github/workflows/release.yml  Tag v* -> tests, Windows build, GitHub Release (exe + latest.json)
tests/
```

## Time handling

All times are stored in UTC ISO-8601. You enter the filed ETD in the origin airport's local time
(`zoneinfo`, with `tzdata` on Windows for DST); it is converted to UTC on save. Display shows
airport-local times alongside UTC/Zulu. The top-bar **LT / Z** toggle switches the primary
displayed time globally between airport local time and Zulu/UTC (persisted in localStorage);
the default date for a new filing is the home base's local date.

## API sketch

- `GET /api/health` â€” liveness, active tracker, current UTC, app `version`
- `GET /api/update` - auto-update state (`current`, `configured`, `latest`, `available`, `ready`,
  `version`, `notes`, `downloading`, `error`); `?refresh=true` checks the feed now
- `POST /api/update/check` - check the feed + download a newer exe now
- `POST /api/update/apply` - swap in the downloaded exe and restart Dispatch (packaged exe only)
- `GET /api/meta` - tracker, pilot display name, SWISS airline + aircraft, home base,
  `airports_count`, today, milestones, configured flags (no secrets; the full airport list is
  served by `/api/airports`)
- `GET /api/airports?q=&limit=` - search the full airport database by ICAO, IATA, name, city or
  country (empty `q` returns featured scheduled-service airports)
- `GET /api/airports/{icao}` - one airport (ICAO or IATA) with its open runways
- `GET /api/airframes/search?q=&limit=` - instant local airframe database search (registration,
  MSN, type/type name, operator, owner) with `in_fleet` flags
- `GET /api/airframes/lookup?reg=&live=&force=` - one airframe profile; normalises the
  registration and enriches from ADSBDB + Planespotters when stale/missing (`{airframe}` includes
  specs, photo, source, suggested category/minimum gap and `in_fleet`)
- `POST /api/aircraft` - register an airframe `{reg, category?, min_turn?, notes?, type_icao?,
  ...manual fields, skip_lookup?}`; online lookup fills the rest automatically, 409 if already in
  the fleet
- `PATCH /api/aircraft/{reg}` - update `{category?, min_turn?, active?, notes?, livery?}`;
  gap/category changes recalculate that aircraft's flights and return `shifts`
- `DELETE /api/aircraft/{reg}` - remove from the fleet; 409 while flights are filed on it
- `GET /api/flights?at=&reg=&track=&force_track=` â€” list rotations in filed-ETD order, poll the
  tracker, coordinate turnarounds; returns
  `{now_utc, flights, filing_floor, tracker{name, events, error}}` where `filing_floor` is the
  live flight's ETD when one of your flights is active. Each flight payload also carries
  `cancelled`, `air_time_min` (block minus planned taxi-out/in when SimBrief taxi figures exist)
  and `departure_briefing` (origin airport info, runways, `metar_station`)
- `POST /api/flights` â€” file a flight:
  `{aircraft, flight_number, origin, dest, date, etd_local, block_min?, notes?, alternate?, route?, flight_level?, cost_index?, pax?, simbrief_params?}` â†’
  `{flight, shifts}` (`simbrief_params` holds any extra SimBrief New Flight form parameters).
  The aircraft-location rule is validated on the whole aircraft chain: 400 when a flight does not
  depart from its aircraft's current location (`HB-IJL is at EDDB (BER) after LX1022 - ...` /
  `... has not flown yet - its first flight must depart from a home base ...`)
- `GET /api/flights/{id}`
- `POST /api/flights/{id}/ofp-plan` - fetch this flight's SimBrief OFP navlog (static_id, else a
  matching latest OFP) and store the compact wind/TOD plan (`ofp_plan` in the payload); 400 when
  no SimBrief Pilot ID is set or no OFP matches
- `PATCH /api/flights/{id}` also accepts `turn_min` (minutes, 1..10080 = 7 days; `null` clears) —
  per-flight ground time after this flight, overriding the airport/aircraft turnaround for the
  next leg (400 out of range); changing it alone never voids the release
- `PATCH /api/flights/{id}` also accepts `cancelled` (`true` soft-cancels, `false` restores):
  the flight stays on file with `status: "cancelled"` in red, leaves the aircraft chain,
  aircraft lock and tracker matching, keeps its release (it cannot be signed while cancelled),
  and never voids the release
- `PATCH /api/flights/{id}` also accepts `dep_gate` / `arr_gate` (empty string clears; manual
  gates are logged as a `gate` event; changing gates alone does not void the release)
- `PATCH /api/flights/{id}` â€” amend any subset of the filing fields, coordinate old/new aircraft

- `POST /api/flights/{id}/release?at=` - sign the flight release / OFP as PIC with
  `{signature, signature_image}` (name + drawn/pasted PNG/JPEG/WebP data URL; returns the
  updated flight; 400 for a missing/invalid signature image, wrong name or a completed flight)
- `DELETE /api/flights/{id}/release?at=` - void the signed release so it can be signed again
- `GET /api/flights/{id}/briefing` - locate the SimBrief briefing PDF for this flight's static_id
  (or latest OFP): `{url, source, matches, label, pdf_url, ...}`
- `GET /api/flights/{id}/briefing.pdf` - proxied full SimBrief briefing PDF (streamed as
  `application/pdf`)
- `GET /api/flights/{id}/countdown?at=`
- `GET /api/flights/{id}/simbrief` â€” `{url, ofp_url, static_id}`
- `GET /api/simbrief/latest?userid=&username=` â€” fetch the latest SimBrief OFP and return a
  filing preview (uses the Settings Pilot ID when no query parameter is given)
- `POST /api/assistant/chat` - `{messages: [{role, content}]}` â†’ NVIDIA NIM reply
  `{reply, model, usage, actions, changed}` with live Dispatch context; can execute flight,
  settings and aircraft tools; requires the NVIDIA API key
- `GET /api/flights/{id}/track?limit=` - chronological tracker snapshots for one flight
  (`{flight_id, count, points: [{t, lat, lon, alt_ft, status}]}`) used for the altitude-coloured
  trail on the Home flight map; 404 when the flight does not exist
- `GET /api/metar?station=LSZH&force=` - cached METAR for any station (default home base) with raw text plus a
  normalised `weather` block (condition/icon label, temperature, dew point, humidity, wind,
  visibility, QNH, clouds, flight category)
- `GET /api/settings` â€” `values` (non-secret overrides), `effective`, `configured`,
  `stored_secrets`, `env_defaults`
- `PATCH /api/settings` - active tracker (`elevatex` / `volanta`), pilot name,
  SimBrief/ElevateX/Volanta IDs, feed URL/key, Volanta API token and milestone offsets
  (empty string clears an override; API keys/tokens are never echoed back)

`at=` is an ISO UTC clock override used by the test suite; the app itself runs on real time.
Tracker failures are surfaced as `tracker.error` with HTTP 200 so the rotation still loads.

## Roadmap

1. ~~Manual flight filing, airframe rotation chain, automatic turnaround coordination,
   SimBrief prefill, countdown, Flight following panel~~
2. ~~ElevateX public feed tracker adapter, actual in-block â†’ revised next ETD, in-app Settings~~
3. ~~SimBrief OFP import~~; verify ElevateX against a live user ID, editable milestone UI
4. METAR/TAF decoder, go/no-go vs minima, runway in use with confidence
5. ~~Airframe database, registration lookup, profile cards~~; live refresh of ElevateX flight details/positions
6. Gantt board, recovery advisor, delay codes, duty/curfew constraints

## Sharing SWISS Dispatch with other pilots

**GitHub Pages is not enough by itself.** GitHub Pages only serves static HTML/CSS/JS; this
app is a Python FastAPI backend plus a local SQLite database, SimBrief/tracker API calls,
local GSX/Couatl access and a native WebView2 desktop shell. None of that can run on GitHub
Pages. You can still use a GitHub Pages site as a simple landing/download page that links to
the latest GitHub Release.

The ready-to-use distribution today is the **Windows executable on GitHub Releases**
(`dist\SWISS Dispatch.exe`, built automatically by the `v*` tag workflow, with
`latest.json` for auto-updates). To share it with other pilots:

1. Push a version tag (for example `v1.0.0`); the GitHub Actions workflow runs the tests,
   builds the exe and publishes the GitHub Release with `SWISS-Dispatch.exe` + `latest.json`.
2. Send pilots to the Release page:
   `https://github.com/FreedomStrider39/swiss-dispatch/releases/latest` (or a small GitHub
   Pages download page linking there). They download `SWISS-Dispatch.exe` and run it - no
   Python install needed. Existing copies auto-update from the latest release.
3. Each pilot configures their own SimBrief Pilot ID, tracker (ElevateX or Volanta) and,
   if desired, signs in so profiles/fleet can sync through Supabase; flights/GSX/tracking
   data remain local in `%LOCALAPPDATA%\SWISSDispatch` unless cloud sync is configured.
4. Keep the exe code-signed (or publish SHA-256 alongside it) so pilots can verify downloads.

A true browser-based multi-user deployment (no install) would require moving the FastAPI
backend and SQLite to a hosted server (Render/Fly.io/Railway/Azure) with real authentication,
and separately solving MSFS/GSX access (which only exists on each pilot's PC). Until that
separate hosted-service project is built, GitHub Releases + the desktop exe is the practical
way to share Dispatch with other pilots.
