<p align="center">
  <img src="docs/assets/logo.png" width="110" alt="SWISS Dispatch icon" />
</p>

<h1 align="center">SWISS Dispatch</h1>

<p align="center">
  <b>OCC-style desktop dispatcher for SWISS Virtual pilots.</b><br />
  SimBrief OFP import · release signing · turnaround coordination · live tracking · GSX ground status
</p>

<p align="center">
  <a href="https://github.com/FreedomStrider39/swiss-dispatch/releases/latest/download/SWISS-Dispatch.exe"><img alt="Download SWISS Dispatch.exe" src="https://img.shields.io/badge/Download-SWISS--Dispatch.exe-cc0000?style=for-the-badge&logo=windows&logoColor=white" /></a>
  <a href="https://github.com/FreedomStrider39/swiss-dispatch/releases/latest/download/LX-Dispatch-android.apk"><img alt="LX Dispatch Mobile" src="https://img.shields.io/badge/LX%20Dispatch%20Mobile-Android%20APK-11151c?style=for-the-badge&logo=android&logoColor=white" /></a>
  <a href="https://freedomstrider39.github.io/swiss-dispatch/"><img alt="Website" src="https://img.shields.io/badge/Website-GitHub%20Pages-11151c?style=for-the-badge&logo=githubpages&logoColor=white" /></a>
  <a href="https://github.com/FreedomStrider39/swiss-dispatch/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/FreedomStrider39/swiss-dispatch?style=for-the-badge&label=Latest%20release" /></a>
</p>

> **For SWISS Virtual pilots only.** SWISS Dispatch is a personal OCC-style dispatcher for sim
> flying with SWISS International Air Lines. It is not affiliated with or endorsed by SWISS
> International Air Lines.

![SWISS Dispatch](docs/assets/hero.jpg)

## Download

### [⬇ Download SWISS Dispatch.exe (latest version)](https://github.com/FreedomStrider39/swiss-dispatch/releases/latest/download/SWISS-Dispatch.exe)

### [📱 LX Dispatch Mobile (Android APK)](https://github.com/FreedomStrider39/swiss-dispatch/releases/latest/download/LX-Dispatch-android.apk)

- **Windows 10/11 (x64)** — standalone exe, **no Python or installer needed**.
- Always downloads the newest published build; the app **auto-updates** itself from GitHub
  Releases on launch.
- Browse all versions and release notes on the
  [Releases page](https://github.com/FreedomStrider39/swiss-dispatch/releases/latest).
- Prefer a landing page? Visit **[freedomstrider39.github.io/swiss-dispatch](https://freedomstrider39.github.io/swiss-dispatch/)**.

> If Windows SmartScreen warns about an unsigned download, choose **More info → Run anyway**.

## What is SWISS Dispatch?

SWISS Dispatch turns SimBrief flight plans into a living SWISS rotation. It sequences every
airframe's flights, coordinates every turnaround, follows your live sim flight and keeps the
whole virtual fleet in one clean SWISS-styled desktop window — in light or dark mode.

### Highlights

- **SimBrief-first filing** — import your latest OFP (preferred) or use the compact manual
  filing form: flight number, callsign, depart, arrive, alternate, departure date + 24-hour
  origin-local time, and aircraft. Filing sends the prefilled request to SimBrief with the
  same values as filed (flight number, callsign, route airports, alternate, date/time,
  aircraft) and opens the flight on **My schedule**. Units default to **kg**, and aircraft
  equipment is auto-filled from the selected airframe: FIN, Mode-S hex, ICAO equipment
  builder, transponder and PBN. SimBrief prefill uses the official redirect fields:
  `deph`/`depm` departure time UTC, `date` UTC date and `steh`/`stem` scheduled enroute
  time, so long-haul OFPs no longer arrive hours off. Identity fields stay fixed by Dispatch:
  Dispatcher `SWISS Intl.`, Pilot ID from your ID card, Captain = your profile name.
- **Import SimBrief OFP into scheduled flights** — pulls the newest matching OFP for the flight,
  updates only the route + navlog, and shows a clear inline confirmation or error.
- **Deboarding on the timeline** — My flight Timeline shows a Deboarding step after On
  blocks (GSX actual completion time, or the planned pending step while GSX deboarding is
  still required). The flight completes only when GSX reports Deboarding complete.
- **My flight Overview / Departure PERF / Arrival PERF** - the My flight page has three sections:
  **Overview** (live progress, operations, timeline, weather, airports), **Departure PERF** and
  **Arrival PERF**. Both PERF tabs use SimBrief's exact TLR performance data in a SimBrief-style
  layout: takeoff V1/VR/V2, other speeds, flap/thrust/flex/bleed/anti-ice, TORA/TODA/ASDA/LDA,
  accelerate-stop/reject/continue distances and runway selection for departure; VREF, landing
  flap/brake/reverser, actual and factored dry/wet landing distances, runway maxima and LDA for
  arrival. **Refresh from SimBrief** recalculates the OFP performance.
  **SimBrief Performance & Tools** opens the full SimBrief calculator inside an
  on-demand in-app modal (lazy-loaded iframe, unloaded on close) for ad-hoc runway/flap/flex/
  bleed/brake calculations, with an Open in browser fallback. SimBrief prefill links now always request `navlog=1` and `tlr=1` (Runway Analysis) so every newly generated OFP carries waypoints and exact takeoff/landing PERF data.
- **Deboarding completion detection** - GSX completion is recognised both from its completed
  Deboarding service and from GSX's "Deboarding completed" status message, so the flight leaves
  LIVE and becomes COMPLETED as soon as deboarding finishes. Fleet status shows IN FLIGHT only
  while airborne; a live aircraft parked at the stand is ON STAND.
- **Generate OFP & auto-import** - My flight and manual filing open SimBrief's prefilled New Flight
  page and then poll for the OFP generated for this flight's own `DISPATCH_<id>` request. As soon
  as SimBrief finishes generating, Dispatch imports the route, navlog, briefing and PERF data
  automatically (with Cancel and a 6-minute timeout). SimBrief itself requires its login page for
  generation; Dispatch never bypasses the SimBrief login.
- **Turnaround or full stop prompt** — when a newly filed flight has no return/next flight
  on the same aircraft, opening My flight asks **Turnaround & return flight?**. Choosing
  **No - full stop** stores a full-stop plan and hides turnaround ground-time/services/next-leg
  planning for that flight; **Yes** keeps turnaround planning active. The choice is ops-only
  and never voids a signed release.
- **Turnaround coordination** — aircraft departure locations are enforced, rotations are
  chained automatically, minimum turnaround + outstation buffers are applied and downstream
  ETDs are revised when an earlier leg shifts. When the next leg on the same aircraft is a
  **return flight**, the turnaround is automatically set to the scheduled ground gap
  (never below the aircraft/airport minimum) and shown as **AUTO** with the next return leg;
  manual ground-time overrides still win. Configurable ground time after any flight
  (`1 min` to `7 days`). Active registrations are locked for filing until the last scheduled
  flight on that aircraft lands + its turnaround time, with a message naming the registration
  and unlock time; unrelated inactive registrations can still file.
- **Flight release** — embedded SimBrief OFP and briefing PDF viewer, generated release sheet,
  signature (draw or paste first) then name, and automatic release voiding when operational
  fields change.
- **Live tracking** — ElevateX or Volanta feed updates actual off-blocks/take-off/landing/
  in-block times, position, altitude/speed/heading/wind, and updates the chain + timing.
  Live phase is derived from telemetry: **TAKEOFF** above 50 kt on the ground, then
  **CLIMBING / CRUISE / DESCENT / APPROACH / LANDING / TAXI / AT STAND**.
- **Precision ETA & TOD forecast** - uses the SimBrief OFP winds aloft (wind direction/speed
  and temperature at every navlog fix) together with the tracker's live wind, ground speed
  and OAT. It compares live wind with the planned wind at the current position, propagates
  the tail/headwind anomaly along each remaining leg with distance decay, applies the live
  TAS performance ratio and constant-Mach temperature correction, and rebuilds ETA and TOD
  leg-by-leg instead of scaling the whole cruise by one speed ratio. Faster/slower-than-plan
  is shown from the resulting remaining-time ratio.
- **Deboarding gates completion** — a landed flight stays **LIVE** after in-block until
  GSX reports its **Deboarding** service completed, then it becomes **COMPLETED**
  immediately. Flights without GSX keep the tracker/time fallback.
- **GSX Pro ground status** — reads the local GSX Remote API for live service states
  (boarding, catering, refueling, cleaning, pushback, etc.), shows the real GSX phase word
  (`BOARDING`, `CATERING`, …) and pauses GSX polling during climb/cruise/descent. The
  gate/stand selected in GSX is read straight from GSX and used as the **default gate** for
  the matching departure before flight and arrival after landing — even once the flight has
  moved to Completed. A wrong GSX gate can be corrected manually in My flight; the manual
  correction is remembered across restarts until GSX selects a different stand. The
  pre-flight checklist step now reads “Confirm gates (GSX default)”.
- **Home live map** — active flights only (mobile Live map now uses the same white routes
  and white/red-tail planes; selecting a flight no longer draws a round halo around it).
  On the desktop Home map a flight's route stays hidden until that plane is selected, then
  appears exactly as before; each route is drawn along its real **SimBrief OFP navlog
  route** in white (great-circle fallback only when a flight has no OFP route), with SWISS red
  (`#E60005`) planes that follow the aircraft's **real in-game tracker position and heading**
  (even if you fly direct-to or deviate from the filed route; the white route line stays as
  filed). Between tracker samples the plane is dead-reckoned along its actual heading and
  ground speed, never forced back onto the route line. Grey/red departure
  & arrival dots, optional weather radar / satellite layers, plus a clean Today's-flights list.
- **My flight** — only the active flight or next upcoming flight, with full route text,
  countdown, timeline, gates (editable gate fields that stay stable while GSX/polling refreshes
  run; GSX-selected gate readout and auto-sync; arrival gate carries over as the next leg's
  departure gate),
  collapsible Turnaround dropdown (before/after + services bullet list), release, weather card
  fading arrival ↔ departure, arrival/departure briefings with collapsible runways and ILS/LOC
  frequencies, and a blue SimBrief route map with a Labels on/off toggle.
- **CTOT/ETD timing** — green **ON TIME** (0–14 min), orange **DELAYED** (15–44 min), red
  **LATE** (45+ min), blue **EARLY** (arrival beats schedule). Actual vs estimated times show
  the old time struck through in grey with the new time beside it.
- **My schedule** — agenda order with Live now / Upcoming / Completed / Cancelled flights
  (its own section), amend, soft cancel/restore, timing-coloured bars and oval action
  buttons with a red Cancel. Cancelled flights show **CANCELLED** as their status (never
  ON TIME) on desktop and mobile.
- **Mobile companion (installable PWA)** — monitor your active flight, schedule and all
  flights from your phone, anywhere in the world. Live alerts arrive via Web Push:
  departure reminders at 60 / 30 / 10 minutes, **10 NM before TOD**, and a **TOD reached
  wake-up alarm**. Pause or resume MSFS at TOD straight from the phone via SimConnect.
  The phone syncs through Supabase while Dispatch is running on the PC — no home Wi-Fi or
  port forwarding required.
- **Fleet & profiles** — SWISS / Edelweiss / Helvetic fleet with photos, specs and airframe
  profile cards; shared pilot profiles, fleet and flights through Supabase (local SQLite
  otherwise); optional NVIDIA NIM Dispatcher Assistant.

## Quick start

1. **Download** `SWISS-Dispatch.exe` using the button above and run it.
2. **Set your SimBrief Pilot ID** in Settings (or your pilot ID card).
3. **Choose your tracker** in Settings → Flight tracking: **ElevateX** (user ID/username) or
   **Volanta** (username). GSX Pro is detected automatically if running on the same PC.
4. **File your first flight** on **Flight Plan** — import your latest SimBrief OFP or use the
   compact manual form (24-hour clock, kg, auto-filled equipment) — filing opens **My
   schedule**, then follow the flight on **My flight**.

### Requirements

- Windows 10/11 x64 with Microsoft Edge WebView2 (already present with Windows/Edge).
- SimBrief Pilot ID for OFP import / prefilled requests.
- ElevateX or Volanta for live tracking (optional).
- FSDreamTeam GSX Pro on the same PC for live ground-service states (optional).
- Microsoft Flight Simulator 2020 or 2024 to fly the flights.

The app runs as a separate window and does **not** hook MSFS or use SimConnect, so it has
minimal impact on sim FPS. When minimized it pauses its timers/polling; live polling is every
3 s while a flight is active, and GSX polling pauses entirely during cruise.

## LX Dispatch Mobile (Android APK)

**Download LX Dispatch Mobile:** [LX-Dispatch-android.apk](https://github.com/FreedomStrider39/swiss-dispatch/releases/latest/download/LX-Dispatch-android.apk)

1. On the desktop open **Settings → Mobile companion**. A **pairing QR code** is shown there
   (scan it with the phone camera / Google Lens — with the Android app installed the verified
   app link opens the app and pairs automatically; otherwise it opens the pairing link).
   You can still copy the pairing code/link manually.
2. Install the Android APK, sign in with the **same Supabase pilot account** used on the
   desktop, and enter the pairing code if it was not passed by the QR link.
3. Desktop Settings/Profile/Release dialogs now sit above the Home flight map (Leaflet panes
   can no longer push modals behind the map).
3. Install it: Android Chrome **⋮ → Install app / Add to Home screen**; iPhone Safari
   **Share → Add to Home Screen** (iOS 16.4+ is required for Web Push).
4. In the mobile app open **Alerts** and tap **Enable phone notifications**. Use **Send test
   notification** to confirm the push path works.

Live features:
- **Loading splash** — red SWISS loading screen with the white SWISS wordmark/cross, orbiting
  plane and “Starting SWISS Dispatch…” message, matching the desktop launch splash.
- **Top bar pilot profile** — compact name (`Etienne V.`) + profile photo opens the pilot
  identity card (photo, name, email, SimBrief Pilot ID, date of birth), synced from the
  desktop profile. The old Live/now status pill is gone.
- **TOD alarm mode** — when TOD is reached, the app can take over with a full-screen alarm:
  looping alarm tones (Web Audio, no asset needed), vibration pattern, big **Stop alarm**
  and **Pause MSFS** buttons, plus screen wake-lock while ringing. It starts automatically
  when TOD arrives while the app is open, from the TOD push notification when tapped, or
  when the push arrives with the app open. (A true locked-phone native alarm with custom
  ringtone/DND bypass would need a native Android/iOS wrapper; a PWA cannot override the
  phone's silent mode.)
- **Welcome / Home page** — clean welcome hero with the desktop photo and only **"Welcome, Name"**;
  then the current LIVE flight (or next upcoming) card and at most one upcoming flight card.
  Top bar shows only **LX DISPATCH** + profile chip + bell. The old Today's-operations block is
  removed. Live flights are labelled **LIVE**. Progress is a **straight horizontal timing-coloured
  line** with a white plane with red outline (the line changes colour; the plane stays white/red):
  it starts green/blue and fades into orange/red from the exact progress point where the delay
  or lateness began, with smooth width and plane animation.
- **Welcome weather tab** - under the flight cards: Zurich (LSZH) and Geneva (LSGG) decoded METAR
  cross-fade every 8 seconds with weather icons (clear, partly cloudy, cloudy, rain, snow,
  thunder, fog), flight category badge (VFR/MVFR/IFR/LIFR), temperature, condition, wind/gusts,
  visibility, QNH, humidity, clouds, decoded/raw METAR details and observation time.
- **Daily Ops digest notification** — at your chosen local hour (default 08:00) the phone gets
  one morning summary of today's flights in the form **"LX777 at 09:00Z from ZRH to GVA"**
  (up to three flights, extra-flight count and total block time). Toggle and time dropdown under
  *Alerts → Daily briefing*.
- **Individual flight page** — opening a flight from Schedule, Flights, Live map or a Home
  next-up card opens a dedicated flight page (back button returns to where you came from) with
  countdown, straight progress line, ETA/TOD, stats, gates, route and simulator controls — it
  no longer jumps back to the welcome screen.
- **Clean Alerts layout** — a dedicated **TOD alarm** card (TOD wake-up alarm, 10 NM before TOD,
  snooze/puzzle customization on Android) plus a collapsible **Notification types** dropdown for
  all other alert toggles. The native Android settings screen mirrors this: clean **TOD ALARM**
  section on top, with the other notification toggles inside a show/hide dropdown.
- **Schedule** — a clean **Scheduled** view (Active now + Upcoming grouped by day) and a
  separate **Completed flights** category (completed and cancelled flights). A flight that
  has been flown disappears from Scheduled and moves to Completed flights automatically.
  Flight card outlines/left bars follow the timing colour (green on time, blue early, orange
  delayed, red late/cancelled), including when selected.
- **Flights** — every flight known to Dispatch, with search and status filters.
- **Live map** — dark interactive map with active flights only: real SimBrief OFP routes,
  SWISS-red planes placed along the route with tangent heading, grey/red airport markers,
  flight chips, zoom/Fit controls and a selected-flight summary card. Tiles by Esri Dark
  Gray Canvas; map updates with the live relay poll.
- **News** — a clean **Simple Flying** page (just the Simple Flying heading, no SF badge or
  Aviation News eyebrow) with the latest airline and aviation headlines fetched by the
  desktop app from its RSS feed: lead image, category, time, summary and article link.
- **Install on your phone** — add-to-home-screen prompt on Android Chrome and clear Safari
  instructions for iPhone/iPad, plus installable full-screen PWA mode.
- **Alerts & wake-up alarm** — grouped notification toggles with per-alert **timing dropdowns**
  (each alert stays on/off with its toggle and syncs to the phone's push subscription):
  - *Daily briefing:* Daily Ops digest with local-hour dropdown (05:00–11:00, default 08:00).
  - *Departure & take-off:* departure reminders with lead-time dropdown (All 60/30/10, or
    single reminder 60/45/30/20/15/10/5 min before ETD), boarding started & pushback,
    take-off/airborne.
  - *Descent & landing:* TOD heads-up with distance dropdown (30/20/15/10/5 NM before TOD),
    TOD reached wake-up alarm, approach soon with dropdown (30/25/20/15/10/5 min before
    landing), touchdown and on-blocks.
  - *Operations:* gate assigned/changed, delays with threshold dropdown (60/45/30/20/15 min),
    and **Aircraft delayed for my flight** with threshold dropdown (60/45/30/20/15/10 min):
    if an earlier flight on the same registration is running late, the pilot of the next
    scheduled flight on that aircraft is alerted even when the late flight belongs to another
    pilot (e.g. "HB-JLQ running late +35 min — LX2820 may be affected").
  - Each alert has a readable message with flight, route, ETD/ETA, gate and next action.
- **MSFS remote control** — **Pause MSFS** / **Resume MSFS** from the phone, including a
  one-tap “Pause MSFS at TOD” action on the Live tab. Uses the bundled SimConnect helper;
  MSFS and Dispatch must be running on the PC.
- **Always connected** — the phone talks to Supabase (pilot login + `flight_events` relay),
  so it works on cellular or any Wi-Fi. The desktop publishes live state every few seconds
  and sends Web Push notifications. No local network access to the PC is needed.

### Android wrapper (native alarm + background monitoring)

For Android, an installable wrapper APK is built by GitHub Actions and attached to each
release as **`LX-Dispatch-android.apk`** (see the Releases page). It hosts the same mobile UI
and adds true native behaviour:

- **Optional in-app updates + Settings tab** — the mobile app now has a dedicated
  **Settings** bottom tab with **App updates**: a manual **Check for updates** button that
  downloads the new `LX-Dispatch-android.apk`, verifies its SHA-256 and offers **Install
  update** (Android asks to allow install unknown apps the first time and to confirm the
  install). **Automatic update checks** is an on/off switch (off by default) for background
  GitHub checks/downloads. The PWA UI itself still updates automatically from GitHub Pages,
  and the Windows exe checks/downloads updates automatically and offers **Restart to update**
  in the top bar.
- **In-app QR pairing scanner** - Pair your phone now has **Open camera & scan QR code**.
  It opens the phone camera inside the app, scans the desktop QR with the bundled jsQR decoder,
  extracts the pairing token and pairs automatically without opening GitHub in a browser. Android
  wrapper grants WebView camera permission on demand.
- **Mobile timing/status pill** - the phone app fades between the timing label (ON TIME / EARLY /
  DELAYED / LATE) and the flight status (LIVE / UPCOMING / COMPLETED), and the TOD card only says
  "TOD alarm armed" when the TOD alarm and notifications are actually enabled. The GSX banner was
  removed from the mobile welcome page.
- **Battery saver** — default ON: Android background monitoring polls every 10 s while a
  flight is live, every 60 s when only upcoming flights exist, and stops the foreground service
  automatically when there are no live/upcoming own flights. Toggle it in **Settings**. While
  the app is open it re-arms monitoring as soon as an upcoming/live flight appears.
- **Exact AlarmManager TOD alarm** + departure reminders at the selected lead time (or the
  legacy 10/30/60 min sequence) scheduled natively.
- **Full-screen lock-screen alarm** with looping system alarm ringtone, vibration, STOP ALARM
  and PAUSE MSFS buttons.
- **Background foreground service** polling the Supabase relay every 10 s (token refresh
  included) for boarding, pushback, take-off, TOD heads-up, approach, landing, on-blocks, gate
  changes, delays, aircraft-rotation delays and the Daily Ops digest at the chosen hour.
- **Customizable notifications** inside the wrapper: **Customize notifications, sounds & alarm
  ringtone** opens a native Android settings screen with per-alert toggles and dropdowns
  (digest time, departure lead time, TOD heads-up distance, approach timing, delay threshold,
  aircraft delay threshold, gate, boarding, take-off, landing), **flight alert sound** picker,
  **TOD alarm ringtone** picker, vibration toggle, test notification, test TOD alarm screen and
  reset to defaults. Settings stay synced with the mobile Alerts tab.
- **Dedicated “TOD alarm” section** in the native settings screen and mobile Alerts tab:
  TOD wake-up alarm, 10 NM before TOD, TOD alarm ringtone, **snooze duration** (5/10/15/20 min),
  **maximum snoozes** (1/2/3/5), **puzzle to stop alarm** and **puzzle difficulty**
  (easy / medium / hard). Snooze reschedules the full native alarm; puzzle mode shows the
  challenge **immediately while the alarm is ringing** and hides the plain Stop button - type
  the exact word shown on screen to switch it off (easy = short word, medium = longer word,
  hard = two words in a row, a wrong word generates a new one and keeps the alarm ringing),
  while **Pause MSFS** sends the pause command without bypassing the alarm.
- **SWISS cross notification icon** on every status-bar notification and the app icon as the
  large notification image.
- Sign in / pair once in the wrapper; the PWA bridge hands the session to the native service.
  Grant Notification, Alarms & reminders, Full-screen alarm and battery-optimisation
  permissions from **Alerts → Allow Android notifications & alarms**.
- The UI still loads from GitHub Pages, so interface updates arrive automatically; native
  shell changes require installing the next APK. Sideload only (no Play Store).
- The APK is signed with a self-signed sideload key committed in `android/app/lxdispatch.keystore`
  so successive builds update over each other. Build source is in `android/`; workflow is
  `.github/workflows/android.yml`.

Requirements: `SUPABASE_URL`, `SUPABASE_ANON_KEY` and `SUPABASE_SERVICE_ROLE_KEY` in `.env`
(already used by the desktop cloud sync) and the existing `supabase/schema.sql` — no schema
change is needed; the companion reuses `flight_events` as its relay mailbox. Alerts only
fire while the desktop Dispatch app is running and online. PWA files live in `docs/mobile/`.

## Run from source

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

Open <http://127.0.0.1:8000>, or run `.\.venv\Scripts\python.exe desktop.py` for the same
native WebView2 desktop window.

Tests: `.\.venv\Scripts\python.exe -m pytest -q`

### Build the standalone Windows exe

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe scripts\build_exe.py --version 0.15.32 --repo FreedomStrider39/swiss-dispatch
```

The script writes `dist\SWISS Dispatch.exe` (windowed PyInstaller build — no console window).

### Release & auto-update

Push a version tag (for example `v0.11.3`) or run **Release SWISS Dispatch** manually. The
GitHub Actions workflow runs the test suite, builds the exe, creates `latest.json` with its
SHA-256 and publishes a GitHub Release containing `SWISS-Dispatch.exe` + `latest.json`.
Running copies check that release feed and update themselves on the next launch.

- Source layout: `app/` (FastAPI backend, services, tracking, static UI), `desktop.py`
  (native launcher + splash), `scripts/` (build/data scripts), `tests/` (pytest suite),
  `docs/` (GitHub Pages landing page), `assets/` (app icon).
- User data lives in `%LOCALAPPDATA%\SWISSDispatch\` (SQLite `dispatch.db`, WebView profile,
  optional `.env`). The bundled airport/airframe datasets are seeded on first start.
- Important environment variables: `DISPATCH_DB`, `DISPATCH_TRACKER`,
  `DISPATCH_TRACKER_TTL` (default 3 s), `DISPATCH_HOME` / `DISPATCH_SECONDARY_HOME`,
  `SIMBRIEF_USER`, `ELEVATEX_USER_ID`, `VOLANTA_USERNAME`, `SUPABASE_URL`,
  `SUPABASE_ANON_KEY`.

## Sharing with other pilots

- **Download page:** [freedomstrider39.github.io/swiss-dispatch](https://freedomstrider39.github.io/swiss-dispatch/)
- **Direct latest exe:**
  [releases/latest/download/SWISS-Dispatch.exe](https://github.com/FreedomStrider39/swiss-dispatch/releases/latest/download/SWISS-Dispatch.exe)
- **All releases:** [github.com/FreedomStrider39/swiss-dispatch/releases](https://github.com/FreedomStrider39/swiss-dispatch/releases)

GitHub Pages hosts only the static download/landing page; the dispatcher itself is the
Windows desktop app distributed through GitHub Releases. Each pilot uses their own SimBrief
ID and tracker (and optionally signs in for Supabase profile/fleet sync).

## Verification & password-reset emails

Branded SWISS-style email templates live in `supabase/email-templates/`:
- `confirm-signup.html` — confirmation email with SWISS logo/header and a clear **Confirm email address** button.
- `reset-password.html` — matching password-reset email.

Apply them to the Supabase project with a Supabase personal access token
(`https://supabase.com/dashboard/account/tokens`, added as `SUPABASE_ACCESS_TOKEN` in `.env`):

```powershell
.\.venv\Scripts\python.exe scripts\configure_supabase_email.py --dry-run
.\.venv\Scripts\python.exe scripts\configure_supabase_email.py
# Optional: also let new pilots sign in immediately without email verification
.\.venv\Scripts\python.exe scripts\configure_supabase_email.py --auto-confirm
```

You can also paste the two HTML files manually in **Supabase Dashboard → Authentication → Email Templates**
(Confirm signup / Reset password) with the subjects `Confirm your LX Dispatch pilot account` and
`Reset your LX Dispatch password`. The desktop sign-in form now recognises unconfirmed accounts and
shows a **Resend verification email** button.

## Credits & disclaimer

- Airport / runway data: public OurAirports + airportsdata datasets.
- Airframe reference data and photos: public OpenSky-derived data, ADSBDB / Planespotters.
- Live tracking: ElevateX public feed or Volanta.
- Base maps: Protomaps / OpenStreetMap; optional radar by RainViewer, satellite by Esri.
- SWISS Dispatch is for **SWISS Virtual pilots only** and is a personal sim-flying tool. It is
  **not affiliated with, endorsed by, or connected to SWISS International Air Lines**.
