"""Release notes shown in the post-update "What's new" popup.

Add an entry here for each new release (keyed by version string).  The UI
shows the popup once per version and can aggregate every release newer than
the last version the pilot saw.
"""
from __future__ import annotations

from .updater import is_newer, parse_version

RELEASES: dict[str, dict] = {
    "0.18.12": {
        "title": "Late release: sign an in-flight flight release",
        "message": "The flight release can now be signed after pushback and even while airborne, as long as the flight is LIVE and not yet completed. Upcoming flights still cannot be released before they go live.",
        "highlights": [
            {"kind": "fixed", "text": "Late flight release: removed the on-stand-only restriction, so Sign & Release works at the gate, during taxi, in the air, or while still deboarding after landing."},
            {"kind": "fixed", "text": "Completed flights, cancelled flights and upcoming flights without a landed previous leg remain blocked as before."},
        ],
    },
    "0.18.11": {
        "title": "Boarding fix part 4: keep the real off-blocks time",
        "message": "The off-blocks actual time now prefers the earliest valid tracker snapshot, so an older bogus timestamp from the stale-arrival bug is replaced by the real AOBT and stays replaced on later polls.",
        "highlights": [
            {"kind": "fixed", "text": "Off-blocks healing: valid track snapshots win over a bogus older stored actual_out, so a taxiing flight no longer flips back to the stale previous-leg off-blocks time."},
        ],
    },
    "0.18.10": {
        "title": "Boarding fix part 3: correct bogus off-blocks from stale snapshots",
        "message": "The off-blocks actual time is no longer taken from corrupt track snapshots where the landing or in-block time was at or before departure; the real AOBT from ElevateX is used instead, so boarding and taxiing flights show the right actual departure time.",
        "highlights": [
            {"kind": "fixed", "text": "Track snapshot healing now ignores corrupt snapshots whose arrivals are at or before the out/off-blocks time, so a flight that was stuck with an old 23:46 off-blocks picks up its real AOBT."},
            {"kind": "fixed", "text": "Once the stale arrival actuals and deboarding reminder are cleared, the departure actual time stays correct on following tracker polls."},
        ],
    },
    "0.18.9": {
        "title": "Boarding fix part 2: ignore stale arrivals after off-blocks too",
        "message": "ElevateX can keep the previous leg's landing/in-block times even after the new flight's off-blocks appears. Arrival timestamps at or before the actual departure are now ignored, so a taxiing/boarding flight is never marked landed or asked to deboard; impossible stored actuals are corrected on the next tracker poll.",
        "highlights": [
            {"kind": "fixed", "text": "Taxi/boarding with stale arrival times: an aldt/aibt at or before aobt/atot/offBlocks is discarded, the flight shows taxi or airborne instead of in_block, and any deboarding reminder is cleared."},
            {"kind": "fixed", "text": "A stored off-blocks that originally came from a bogus arrival is replaced by the real off-blocks; genuinely departed flights remain protected from stale predeparture reports."},
        ],
    },
    "0.18.8": {
        "title": "Boarding flights stay scheduled: ignore stale landed/in-block timestamps",
        "message": "ElevateX sometimes keeps yesterday's landing and in-block timestamps (aldt/aibt) on a new flight while the aircraft is still boarding. The tracker now ignores arrivals that happen before the scheduled departure when there is no departure evidence, and a boarding report clears bogus actual times and deboarding reminders.",
        "highlights": [
            {"kind": "fixed", "text": "Boarding / on stand: stale ElevateX arrival timestamps without aobt/atot are ignored when they fall before EOBT, so the flight stays scheduled instead of showing landed/in-block actual times and a deboarding reminder."},
            {"kind": "fixed", "text": "Tracker self-heal: a scheduled/boarding report can clear impossible actuals (arrival at or before off-blocks) and the deboarding reminder; genuinely departed flights still ignore stale predeparture reports."},
        ],
    },
    "0.18.7": {
        "title": "SimBrief OFP import fix for date-drift flights",
        "message": "Importing the SimBrief OFP for a flight now works even when SimBrief's scheduled departure falls one calendar day after the filed date \u2014 for example an overnight flight filed with the previous date. The flight's own DISPATCH_<id> OFP is accepted once carrier, flight number and route still match; the generic latest-OFP fallback stays date-strict.",
        "highlights": [
            {"kind": "fixed", "text": "Import SimBrief OFP / auto-import: an OFP generated from this flight's own SimBrief link (DISPATCH_<id>) no longer gets rejected by a one-day date mismatch between the filed departure date and SimBrief's schedule. Carrier, flight number and origin/destination are still verified."},
            {"kind": "fixed", "text": "Other recurring OFPs with a different static id or date are still refused, so the wrong day's flight plan can never overwrite yours."},
        ],
    },
    "0.18.6": {
        "title": "Flat, bubble-free Music popup",
        "message": "The Music lounge popup is now flat inside: no nested rounded cards or pill containers. Controls, search line, tabs, queue rows and progress sit directly on the warm dark panel, so it stays cozy without looking bubbly.",
        "highlights": [
            {"kind": "improved", "text": "Removed bubble styling inside the Music popup: flat deck with underline sections, square-ish play button, underline search bar, underline Queue/Favorites tabs, flat list rows, plain provider labels and hearts, and no vinyl disc in the empty state."},
            {"kind": "improved", "text": "The outer popup keeps only a subtle 10px corner radius. The collapsed bubble/pill and all music features (search, Audiomack, favorites, Discord Listening presence) are unchanged."},
        ],
    },
    "0.18.5": {
        "title": "One set of music controls",
        "message": "The YouTube Music video window no longer shows its own duplicate player controls \u2014 the clean lounge deck underneath is now the single place for play/pause, previous/next, progress and volume.",
        "highlights": [
            {"kind": "fixed", "text": "YouTube Music: hid the embedded player's built-in control bar and keyboard shortcuts, so there is only one set of controls (the lounge deck below the video). The video window still shows the song video or artwork."},
            {"kind": "improved", "text": "Audiomack stays unchanged with its own embedded controls; the Queue, Favorites, search and Discord Listening presence continue to work as before."},
        ],
    },
    "0.18.4": {
        "title": "Audiomack search + Discord Listening presence when idle",
        "message": "Searching in the Music lounge now checks YouTube Music and Audiomack together, so independent tracks, remixes and Audiomack uploads show up alongside YouTube results. And when no flight is live, Discord alternates between the normal idle messages and a Listening to your current song card.",
        "highlights": [
            {"kind": "new", "text": "Combined search: type a song or artist in the music bar and get interleaved results from YouTube Music and Audiomack, each labelled with its source and duration."},
            {"kind": "new", "text": "Audiomack search results play in the Audiomack embed, go into the Queue, and can be added to Favorites with the heart."},
            {"kind": "new", "text": "Discord Rich Presence when idle and listening: shows Listening to <song> with the artist under it, alternating every 20 seconds with the default idle messages / next flight. A live flight always takes priority, and pausing music returns to normal idle presence."},
            {"kind": "improved", "text": "Audiomack lookup runs in parallel with YouTube only when you submit a search and shares the five-minute cache; if one catalogue is unavailable the other results still appear."},
        ],
    },
    "0.18.3": {
        "title": "Favorites tab in the Music lounge",
        "message": "You can now heart songs you love and find them again in a Favorites tab beside Queue. Favorites are saved with your queue and volume, so they are still there after a restart.",
        "highlights": [
            {"kind": "new", "text": "Favorites tab: the Music lounge now has Queue and Favorites tabs with live counts. Click a favorite to play it; it is queued automatically if needed."},
            {"kind": "new", "text": "Heart buttons on the now-playing deck, queue rows and search results add or remove a song from Favorites in one click."},
            {"kind": "improved", "text": "Favorites are stored locally with your queue and volume (up to 100 songs), survive restarts, and never preload the player or add background work."},
        ],
    },
    "0.18.2": {
        "title": "Search songs straight from the music player",
        "message": "You can now type a song or artist into the music bar and press Search — results appear right in the lounge and one click plays the track. Pasting YouTube Music, YouTube or Audiomack links still works exactly as before.",
        "highlights": [
            {"kind": "new", "text": "Song search in the Music lounge: type a song, artist or band in the bar (the button turns into Search) and press Enter, then pick a result to add and play it instantly."},
            {"kind": "improved", "text": "Search covers YouTube Music / YouTube and runs only when you submit a search, with a five-minute server-side cache. No search-as-you-type polling and no background requests; Audiomack stays link-based."},
            {"kind": "improved", "text": "Links pasted into the same bar still queue straight away, and the lounge stays clean: search results only appear while you are searching."},
        ],
    },
    "0.18.1": {
        "title": "Dark-only app + a cozier, cleaner music lounge",
        "message": "Light mode is gone on both PC and phone — SWISS Dispatch stays in the dark theme everywhere. The in-flight music pop-up got a warmer, calmer redesign: a soft lounge card, vinyl-style empty state, simpler link bar, tidier queue and centred playback controls.",
        "highlights": [
            {"kind": "improved", "text": "Dark only: removed the theme toggle from the PC top bar and the Light mode switch from phone Settings. Both apps always stay dark and clear any old saved light preference."},
            {"kind": "improved", "text": "Music lounge redesign: warm dark gradient, soft deck card, compact single-line paste bar, queue hidden until you add music, provider badge and clean progress and volume controls."},
            {"kind": "improved", "text": "Lower background CPU: the progress ticker runs only while the panel is open, playing and visible, ticks once per second and stops in reduced mode. The title marquee pauses when the window is minimised while audio keeps playing, and YouTube's player still loads only when you press play."},
        ],
    },
    "0.18.0": {
        "title": "In-flight music player: floating bubble, scrolling player pill, YouTube Music + Audiomack",
        "message": "Every page now has a music bubble in the bottom corner. Click it to open the in-flight player, paste YouTube Music, YouTube or Audiomack links, and keep listening while you fly. Minimize while a queue is loaded and it turns into a pill with previous, play/pause and next plus a scrolling song title and artist.",
        "highlights": [
            {"kind": "new", "text": "Floating music bubble: bottom-right on every page, opens the in-flight music panel without covering the footer or staying above dialogs."},
            {"kind": "new", "text": "YouTube Music and Audiomack: paste watch / youtu.be / Shorts links or Audiomack song, album and playlist links (embed code works too), build a queue, jump between tracks, remove tracks and set the volume."},
            {"kind": "new", "text": "Collapsed player pill: with a queue loaded and the panel minimized, the bubble becomes a big pill with album art, Previous, Play/Pause, Next and a song title + artist ticker that scrolls automatically when it is too long."},
            {"kind": "improved", "text": "Music keeps playing while you switch pages or minimize the panel. The queue and volume survive a restart, nothing autoplays, and no player scripts load until you add music. YouTube Music uses YouTube's player; Audiomack play/pause stays in its own embedded player."},
        ],
    },
    "0.17.3": {
        "title": "Fleet airline sections now show the airline logos",
        "message": "The SWISS, Edelweiss, Helvetic and Chair sections in the Fleet list now show each airline's logo instead of the written airline name and codes.",
        "highlights": [
            {"kind": "improved", "text": "Airline logos in Fleet: every airline section header displays the carrier logo (SWISS, Edelweiss, Helvetic, Chair) on a clean white plaque, with the aircraft count still on the right."},
            {"kind": "improved", "text": "The colored dot, written airline name and IATA/ICAO subtitle are removed from those headers; airlines without a logo still fall back to the text heading."},
        ],
    },
    "0.17.2": {
        "title": "Fleet header: new SWISS hangar photo and a bigger Fleet title",
        "message": "The Fleet page header now uses a new SWISS hangar photo. The small SWISS · Fleet line and the aircraft-count subtitle are gone, and the Fleet title is much bigger over the picture.",
        "highlights": [
            {"kind": "new", "text": "New Fleet header photo: a SWISS widebody inside the maintenance hangar, framed to keep the aircraft and SWISS livery in view."},
            {"kind": "improved", "text": "Bigger Fleet title matching the Flights header, with the SWISS · Fleet eyebrow and the fleet-count subtitle removed for a cleaner look."},
        ],
    },
    "0.17.1": {
        "title": "Maintenance tab: pop-up definitions and guide for checks, statuses and locations",
        "message": "The Maintenance tab now explains itself: click any status chip, check name, term or the new Maintenance guide button to see what it means and what it does.",
        "highlights": [
            {"kind": "new", "text": "Maintenance guide popup (click the ? next to Upcoming maintenance): all definitions grouped into Overview, Status, Check types, Locations, Actions and Planning."},
            {"kind": "new", "text": "Clickable terms in maintenance strips and the detail drawer: status chips (AIRWORTHY / CHECK DUE / DUE NOW / OVERDUE), check names (Weekly, A, C, D), Remaining, Check location, Current location, Weekly / A line, C/D base, Hangar / stand, FERRY and Complete check."},
            {"kind": "improved", "text": "Each popup gives a plain-English definition plus what to do - e.g. FERRY explains positioning the aircraft on an empty flight, and Complete check explains resetting the maintenance interval after doing the check in the sim."},
        ],
    },
    "0.17.0": {
        "title": "Move aircraft to another airport from the airframe profile",
        "message": "Airframe profile -> Fleet settings now has a Current location tool: search any airport and move the aircraft there manually (for example put outstation aircraft back at Zurich before starting Dispatch).",
        "highlights": [
            {"kind": "new", "text": "Move aircraft: open Fleet -> aircraft -> Fleet settings, search an airport by ICAO, IATA or city in Current location and click it. The aircraft moves there for the fleet list, fleet map and flight-plan departure origin."},
            {"kind": "new", "text": "Manual overrides show as Moved to <ICAO>, count as ON STAND at that airport on the fleet map, and can be cleared with Use flights (auto)."},
            {"kind": "improved", "text": "The override clears automatically when the aircraft's next flight is filed, so normal flight-derived location takes over again."},
        ],
    },
    "0.16.99": {
        "title": "Radar blink fix, taller ZRH/Flights headers, spread fleet map, readable NOTAMs, redesigned DEP/ARR",
        "message": "Weather radar swaps frames instantly without the opacity pulse, ZRH and Flights header wallpapers are taller, fleet map markers fan out at co-located airports when zoomed in, My flight columns are balanced with a full-width route map and PLANNED ROUTE labels, NOTAMs are parsed into readable summary/raw cards, and the Departure/Arrival PERF pages are flat and clean.",
        "highlights": [
            {"kind": "fixed", "text": "Weather radar overlay: double-buffered frames now swap instantly in the same tick (no opacity cross-fade), removing the brightness pulse/blink every frame."},
            {"kind": "improved", "text": "ZRH Live Timetable and Flights header wallpapers are much taller, showing the airport/aircraft scene properly."},
            {"kind": "new", "text": "Fleet map: aircraft parked at the same airport fan out in a compact grid when you zoom in (zoom 8+), so all co-located aircraft are visible and clickable instead of stacked."},
            {"kind": "improved", "text": "My flight: Delay/Events moved to the right column to balance the page, the route map now spans the full-width page band, and the route card is clearly labelled Planned route & navlog with planned-only values."},
            {"kind": "fixed", "text": "NOTAMs: SimBrief NOTAM records are now parsed correctly (no more flattened token soup), and each NOTAM shows ID, type/Q-code, validity, a plain-English summary and collapsible raw text. Legacy flights keep the full raw NOTAMs and refresh cleanly on the next OFP import."},
            {"kind": "new", "text": "Departure PERF and Arrival PERF pages redesigned flat and clean: key V-speeds/distances strip, runway selection, Conditions and Runway rows, landing-distance dry/wet table, configuration and all-runways table, with no bubble cards."},
        ],
    },
    "0.16.98": {
        "title": "Phone shows shared custom aircraft photos",
        "message": "The phone app now accepts custom fleet photos uploaded on the PC (data:image URLs) in the flight detail, flight review and map flight card, instead of rejecting them and showing 'No aircraft photo'.",
        "highlights": [
            {"kind": "fixed", "text": "Phone aircraft photo fix: custom fleet photos synced from the PC are displayed on the phone in flight details, flight review and flight cards, and still fall back to the default/database photo if none is shared."},
        ],
    },
    "0.16.97": {
        "title": "Reduced mode: lowest background CPU when the window is minimised/hidden",
        "message": "When the Dispatch window is minimised, hidden or closed to the tray, the UI now clears its long-lived timers completely and tells the backend to slow the background relay worker (idle 60 s, live 5 s, cloud pulls 2x slower). Restoring the window restarts everything immediately.",
        "highlights": [
            {"kind": "improved", "text": "Reduced mode stops UI timer wakeups: clock, countdowns, home news cycle, METAR, ZRH board, GSX, update status and pill cyclers are cleared while minimised/hidden instead of firing every second in the background."},
            {"kind": "improved", "text": "Backend reduced mode: mobile/relay worker slows from 20 s to 60 s when idle and from 3 s to 5 s during live/busy flights, and cloud pulls slow from 60 s to 120 s (live friend flight pulls stay fast). The flag resets to normal at every fresh launch."},
            {"kind": "improved", "text": "Restoring the window resumes timers, maps and immediate data catch-up; no reduced-mode flag can remain stuck after a restart."},
        ],
    },
    "0.16.96": {
        "title": "Keep idle CPU low after shared aircraft photos",
        "message": "Shared aircraft photo sync now only downloads tiny photo metadata on regular cloud pulls and fetches the photo itself only when it is new or changed, so the feature does not add CPU or data usage while idle.",
        "highlights": [
            {"kind": "improved", "text": "Shared photo sync is metadata-first: steady-state cloud pulls fetch only id/kind/timestamp rows; the base64 photo is downloaded only when another pilot uploads, changes or clears it."},
        ],
    },
    "0.16.95": {
        "title": "My flight: detailed route navlog lower on the page, top route strip removed",
        "message": "My flight no longer shows the plain full-route strip at the top. A compact Route & navlog card now sits below the SimBrief OFP briefing with the full route and every waypoint's planned altitude, speed, wind and OAT.",
        "highlights": [
            {"kind": "improved", "text": "Removed the full-route strip from the top of My flight so the page starts with the flight header, countdown and departure/arrival boxes."},
            {"kind": "new", "text": "Route & navlog card (below SimBrief OFP): full route text plus a clean scrollable table with Waypoint, Via, Dist, Plan alt, Plan GS, Wind and OAT from the SimBrief briefing/navlog, step-climb note and no bubble styling."},
        ],
    },
    "0.16.94": {
        "title": "Shared aircraft photos, SIM NOT DETECTED, cleaner My flight + Flights header",
        "message": "Custom fleet photos now sync to every pilot and the phone, SimConnect reports NOT DETECTED instead of a stale SIM PAUSED, the Flights header is bigger with no long description, the home video is fully closed unless Video is selected, My flight is reorganized with separate departure/arrival weather boxes and a categorized SimBrief OFP briefing, and turnaround legs no longer replace the active SimBrief OFP.",
        "highlights": [
            {"kind": "new", "text": "Shared aircraft photos: uploading a fleet photo on one PC now publishes it to the shared fleet store, so every pilot and the phone app see it instead of the old default photo. Clearing it restores the default for everyone."},
            {"kind": "fixed", "text": "SimConnect status: when MSFS/SimConnect is not detected the top bar says SIM NOT DETECTED instead of a stale SIM PAUSED; stale paused flags are cleared at launch and only count while SimConnect is actually attached."},
            {"kind": "improved", "text": "Flights page header: removed the long description and made the Flights title much bigger over the fixed wallpaper."},
            {"kind": "fixed", "text": "Home background video: only loaded and played when Video is selected. Photo/Custom modes remove the video element completely, the server only sends the video URL in Video mode, and switching away closes the video immediately."},
            {"kind": "new", "text": "My flight reorganized: separate Departure and Arrival boxes (each with its own weather, airport facts, runways, ILS and NOTAMs), a clean SimBrief OFP briefing in Flight / Fuel / Weights / Route & times categories, and a clearer Flight plan & operations / Release, live & turnaround layout."},
            {"kind": "fixed", "text": "Turnaround flights: filing a return/next leg no longer opens SimBrief and auto-imports it straight away, so it cannot replace the active leg's SimBrief OFP. Generate its OFP from My flight when you switch to that leg."},
        ],
    },
    "0.16.93": {
        "title": "Fixed header wallpapers for Flights, ZRH timetable and Fleet",
        "message": "The Flights, ZRH Live Timetable and Fleet pages now have fixed SWISS photo header wallpapers with a dark readable overlay and white titles. No setting needed - they are always on.",
        "highlights": [
            {"kind": "new", "text": "Flights header: SWISS widebody at dusk on the apron with a Flights title band above the flight list."},
            {"kind": "new", "text": "ZRH Live Timetable header: Zurich airport apron with SWISS and Helvetic aircraft behind the Departures & arrivals title and filters."},
            {"kind": "new", "text": "Fleet header: SWISS ramp scene with the Fleet title, fleet counts and Register airframe / File flight plan buttons over it."},
            {"kind": "improved", "text": "All three wallpapers have a dark gradient overlay so white titles and controls stay readable in light and dark mode, with a compact layout on small screens."},
        ],
    },
    "0.16.92": {
        "title": "Phone sync: aircraft airline and photo follow the PC",
        "message": "The phone app now uses the same airline and photo as the PC airframe profile. Moving an airframe to another airline, refreshing its database photo or uploading a custom fleet photo on the PC reaches the phone snapshot quickly, and the mobile files are cache-busted so the update loads.",
        "highlights": [
            {"kind": "fixed", "text": "Phone aircraft details now take the operator/airline from the fleet assignment (and the flight's airline) instead of a stale airframe-database operator, so a plane moved from SWISS to Edelweiss shows Edelweiss on the phone too."},
            {"kind": "fixed", "text": "The phone's aircraft photo cache no longer lives until the server restarts: it refreshes within 15 seconds, clears immediately when you change the airline, refresh airframe data or upload/clear a fleet photo on the PC, and custom uploaded fleet photos now reach the phone and win over the database photo."},
            {"kind": "improved", "text": "Mobile files are cache-busted (?v=0.16.92) so the phone loads the updated app instead of keeping an old cached copy."},
        ],
    },
    "0.16.91": {
        "title": "Discord Rich Presence: wake on LIVE, no idle flight polling",
        "message": "Discord presence no longer checks flights while nothing is live. It sleeps until a flight goes LIVE, then polls that flight every 8 seconds as before; after landing it posts the final presence and goes back to sleep.",
        "highlights": [
            {"kind": "improved", "text": "Idle Discord presence is event-driven: while no flight is LIVE the worker does not query flights at all. It only keeps the cached presence warm with a 60-second heartbeat so it comes back if Discord is restarted."},
            {"kind": "improved", "text": "When a flight goes LIVE, Dispatch wakes the Discord worker immediately and it switches to the normal 8-second live presence (remaining distance / overhead / ETE rotation). Filing, editing, landing/completing a flight or toggling Discord in Settings also wakes it."},
        ],
    },
    "0.16.90": {
        "title": "Lower idle CPU: keep-alive cloud sync + slower Discord idle checks",
        "message": "Background cloud sync now reuses one keep-alive HTTP connection instead of rebuilding an SSL client on every pull, and Discord Rich Presence checks every 8 seconds only while a flight is live or close to departure (30 seconds when idle). This brings Dispatch's idle CPU usage back down.",
        "highlights": [
            {"kind": "improved", "text": "Cloud sync keep-alive: Supabase / Worker requests share one HTTP client, avoiding repeated SSL setup and TLS handshakes on every background pull."},
            {"kind": "improved", "text": "Discord Rich Presence no longer queries the full flight list every 8 seconds while idle: it slows to 30 seconds when no own flight is live or departing within 45 minutes, and automatically returns to 8 seconds for live flights or close departures."},
        ],
    },
    "0.16.89": {
        "title": "Move an airframe to another airline from its profile",
        "message": "Airframe profile -> Fleet settings now has an Airline selector, so you can move a plane between SWISS, Edelweiss, Helvetic and Chair. The Register airframe window also lets you pick the airline up front.",
        "highlights": [
            {"kind": "new", "text": "Airline selector in Fleet settings: open any airframe profile -> Fleet settings -> Airline and choose SWISS, Edelweiss Air, Helvetic Airways or Chair Airlines. Save settings and the aircraft moves to that airline's fleet list, with its callsign series, home-base turn rules and header updated."},
            {"kind": "improved", "text": "Register airframe now includes an Airline field (both database preview and manual registration), so a new Edelweiss or Helvetic airframe can be added straight to the right fleet instead of starting under SWISS."},
            {"kind": "fixed", "text": "Airframe updates now return the operating airline, and moving fleets re-coordinates the aircraft's future flights and syncs the new airline to the shared fleet."},
        ],
    },
    "0.16.88": {
        "title": "Searchable aircraft picker with airline filter",
        "message": "The flight-plan Aircraft field is now a searchable picker with an airline selector: browse every aircraft in the fleet, filter by airline, search by registration/type/airline/airport and pick in one click.",
        "highlights": [
            {"kind": "new", "text": "Aircraft picker in File flight plan: click the Aircraft field to open a list of every fleet aircraft with airline logo, registration, type, airline and current airport."},
            {"kind": "new", "text": "Airline selection + search: filter the list by airline (All airlines, SWISS, Edelweiss, Helvetic, Chair with counts) and type to search by registration, type, manufacturer, airline or airport/city. Locked aircraft stay visible with the reason."},
            {"kind": "improved", "text": "Picking an aircraft updates departure origin (where the aircraft sits), equipment auto-fill, type field and turnaround availability exactly like before."},
        ],
    },
    "0.16.87": {
        "title": "Sign & Release pill, amend completed flights, all planes in filing + home backgrounds",
        "message": "Adds a pill-shaped Sign & Release button on live flights (no more forgotten-release warning), an Amend button for completed flights (flight number, callsign, gates, notes), lists every fleet aircraft when filing, stops re-asking the timetable autofill after import, detects MSFS pause through SimConnect, strikes scheduled times on the PC Flights page and lets you choose Video / Photo / Custom home background.",
        "highlights": [
            {"kind": "new", "text": "Amend completed flights: completed flights now have an Amend button (Flights live panel, My schedule and the Flight recap header). A small window lets you correct the flight number, callsign, departure/arrival gate and notes after landing - route, aircraft, scheduled times, actual/tracker data and the signed release stay exactly as flown."},
            {"kind": "new", "text": "Sign & Release pill: when your flight is LIVE and not released, a red pill-shaped Sign & Release button appears on My flight (header and flight card) and on the Flights live card - also after pushback/taxi has started. It opens the OFP review + signature window directly. The old 'Release not signed - started pushback' warning toast is gone."},
            {"kind": "fixed", "text": "Flight plan aircraft dropdown now lists EVERY aircraft in the fleet (all airlines, grouped), not only the currently selected airline - so newly added or Chair/Edelweiss/Helvetic planes are always selectable when filing."},
            {"kind": "fixed", "text": "Timetable autofill asks only once: after importing a real-world flight from the Zurich timetable, changing the gate, aircraft, time or other fields no longer pops the import suggestion again for the same flight number."},
            {"kind": "fixed", "text": "MSFS pause detected through SimConnect (system event 'Pause'): while the simulator is paused the tracker pill shows SIM PAUSED and the desktop/phone tracker-lost alert stays quiet; ElevateX/Volanta resume automatically when you unpause."},
            {"kind": "fixed", "text": "PC Flights page: live/actual departure and arrival times now replace the scheduled times on each flight row, with the scheduled ETD/ETA struck through - matching the phone."},
            {"kind": "new", "text": "Settings -> Home background: choose Video (default), Photo, or Custom background file (upload a JPG/PNG/WebP, automatically resized). Only ONE background is loaded at a time - the video and photo are never stacked or fetched together."},
        ],
    },
    "0.16.86": {
        "title": "Cloudflare Worker budget round 2: much fewer relay requests",
        "message": "Cuts Worker requests hard while nothing is live: the desktop relay slows down when idle and speeds up around live/near flights, the phone PWA stops re-saving its push subscription every 30 seconds, and the Android relay polls adaptively.",
        "highlights": [
            {"kind": "fixed", "text": "Phone push subscription leak: the PWA was re-saving its push subscription to the Worker every 30 seconds while open (a GET + PATCH every 30 s, roughly 5,000-11,000 requests/day per phone). It now saves only when the subscription changes or every 6 hours."},
            {"kind": "improved", "text": "Desktop relay, idle mode (no live flight, none departing within an hour, GSX not running): commands every 30 s (was 10 s), connected devices every 5 min (was 60 s), push subscriptions every 15 min (was 2 min), profile probe every 30 min (was 5 min), idle state heartbeat every 15 min (was 3 min). That cuts an idle PC from ~11,500 to ~3,400 Worker requests/day."},
            {"kind": "improved", "text": "Around a live flight (or within 1 hour of departure / with GSX active) the fast timers stay: commands 10 s, devices 60 s, subscriptions 2 min, state publish 10 s. Live tracking and phone pause commands remain responsive."},
            {"kind": "improved", "text": "Phone PWA: idle poll every 60 s (was 30 s), 15 s within 20 min of departure (was 60 min), 10 s while live (one request per poll); presence every 5 min (was 2 min). Android native relay: 15 s live/following, 30 s with an own upcoming flight, 60 s idle (was fixed 15 s)."},
            {"kind": "improved", "text": "Worker CORS preflight responses now carry Access-Control-Max-Age: 86400, so browsers/WebViews stop sending an OPTIONS request before every phone API call (halves PWA Worker requests). Needs the updated cloudflare/worker.js redeployed in Cloudflare."},
        ],
    },
    "0.16.85": {
        "title": "Only one SWISS Dispatch can run at a time",
        "message": "Launching SWISS Dispatch while it is already running (even minimised to the tray) now just brings the existing window to the front instead of starting a second instance, server or database writer.",
        "highlights": [
            {"kind": "fixed", "text": "Single instance: a Windows named guard now makes sure only one SWISS Dispatch runs at a time. A second launch exits immediately and restores/focuses the existing window - no second local server on another port, no two instances competing for the same database, relay snapshots or shared-fleet sync."},
            {"kind": "fixed", "text": "If an older build (without the guard) is already serving, the new launcher still refuses to start a second server: it switches to the existing window and exits."},
            {"kind": "improved", "text": "Auto-update restarts still work: the freshly updated build waits for the outgoing instance to exit and release the guard, then starts normally."},
        ],
    },
    "0.16.84": {
        "title": "Planned delay input + delay summary on the flight review",
        "message": "My flight -> Delay now lets you enter a planned delay (minutes or h:mm) next to the delay reason, and the flight review shows planned delay, actual departure delay, actual arrival delay and the delay reason.",
        "highlights": [
            {"kind": "new", "text": "My flight -> Delay: new Planned delay field. Enter minutes (30), h:mm (0:45, 1:15) or 1h 15m and press Save or Enter; it shows as a Planned: 1 h 15 min badge. Save empty or 0 to clear it."},
            {"kind": "new", "text": "Flight recap (PC) and Flight review (phone) now show a Delay summary: Planned delay, Actual departure delay (actual off-blocks vs filed ETD), Actual arrival delay (actual in-block vs scheduled ETA) and the Delay reason."},
            {"kind": "improved", "text": "Planned delay and delay reason are saved as ops-only flight data, survive normal edits and releases, and travel to the phone and other pilots like the delay reason."},
        ],
    },
    "0.16.83": {
        "title": "Fixed PC/phone time mismatch and false 'live' flights",
        "message": "The PC clock was behind real time (Windows Time service not running), so the desktop counted 53 minutes to departure while the phone and friends saw the right time. The app now follows network-corrected time, re-syncs shared flights after a clock fix, and never shows an upcoming flight as live without real tracker evidence.",
        "highlights": [
            {"kind": "fixed", "text": "PC clock mismatch: SWISS Dispatch now reads the real UTC time from trusted HTTPS Date headers at startup and every 10 minutes. All countdowns, delays, timestamps, auto-complete checks and shared-fleet sync use that corrected time, so the PC agrees with the phone and other pilots even if Windows time is off. A warning toast tells you when your PC clock is wrong."},
            {"kind": "fixed", "text": "Shared sync after a clock fix: rows written while the PC clock was behind carried timestamps in the past, so phones/other pilots could miss updates. After a large clock correction the app re-stamps its own flights with real UTC and re-pushes them once, and resets its own pull cursors so the shared fleet catches up."},
            {"kind": "fixed", "text": "Upcoming flights no longer appear LIVE and flying on the live map before the simulator is started: GSX ground phases, the clock and next-flight guesses no longer promote a scheduled flight to live - only real tracker evidence (actual times, live tracker status, airborne position or takeoff roll) does."},
            {"kind": "improved", "text": "Phone app: when it returns to the foreground, gets focus or comes back online it refreshes the desktop snapshot immediately instead of waiting for the next timer tick."},
        ],
    },
    "0.16.82": {
        "title": "Chair Airlines joins the fleet + cleaner airframe profiles",
        "message": "Adds Chair Airlines (CS / CSW) with its five Airbus aircraft, logo, media news and live Zurich timetable flights. Airframe photos now fill the whole photo area, and the aircraft profile popup is reorganised into Overview, Maintenance checks and Fleet settings sections.",
        "highlights": [
            {"kind": "new", "text": "Chair Airlines (IATA CS, ICAO CSW, callsign EIGER) is now part of the fleet: HB-JOJ (Airbus A319-112) and HB-JOK, HB-JOP, HB-JOS, HB-JOO (Airbus A320-214). Pick Chair in flight planning and file e.g. CS444 / CSW444 - callsign CSW444 is generated automatically and the Zurich timetable autofill recognises CS, CSW and EIGER flight numbers."},
            {"kind": "new", "text": "Chair flights appear in the ZRH Live Timetable with their own Chair filter, Chair media releases are in the News tab (their PDFs open in your browser via Open original), and the Chair logo now appears on the website and in the app's airline logo chips."},
            {"kind": "improved", "text": "Airframe profile popup cleaned up: Overview (full-width photo, identity, airline, technical specs and minimum turnaround), Maintenance checks (Weekly, A, C and D in their own section) and Fleet settings (gap, outstation buffer, category, notes, refresh and save) - with the action buttons always visible at the bottom."},
            {"kind": "fixed", "text": "Airframe photos now fill the whole photo area instead of leaving blank side bars; manually uploaded photos fill the full-width 2.5:1 banner."},
        ],
    },
    "0.16.81": {
        "title": "Upload your own fleet photos + steadier weather radar",
        "message": "You can now save a manual photo for any aircraft in your fleet with a built-in resize & crop window, and the Live map weather radar no longer blinks while animating.",
        "highlights": [
            {"kind": "added", "text": "Fleet aircraft photos: open an airframe profile (Fleet -> Profile) and click Change photo / Upload photo. A pop-up window lets you drag the image into place and zoom it (slider, mouse wheel or +/-) inside a 2.5:1 frame; Save resizes it to 1280 x 512 and stores it for that aircraft."},
            {"kind": "added", "text": "Manual photos replace the Planespotters photo on the fleet list card and the airframe profile banner. Use database photo restores the automatic photo. Photos are saved locally on this PC."},
            {"kind": "fixed", "text": "Live map weather radar blinking: frames now download into a hidden layer and cross-fade only once every tile has loaded, so the overlay stays visible between animation frames instead of flashing blank on each redraw."},
        ],
    },
    "0.16.80": {
        "title": "Smart live tracking + lighter server use",
        "message": "Balances live tracking with the Cloudflare Worker budget: the phone polls every 10 s while a flight is live (one request per poll instead of two), slows to 15 s around departures and 30 s when idle, and presence updates every 2 minutes.",
        "highlights": [
            {"kind": "improved", "text": "Phone live tracking: 10 s refresh while a flight is live (was 15 s after 0.16.79), and the live snapshot is fetched in ONE request instead of a metadata request plus a detail request - faster updates with half the Worker requests."},
            {"kind": "improved", "text": "Adaptive phone cadence: 15 s within an hour of an upcoming departure, 30 s when idle, and unchanged battery-saver pause in the background. The desktop tracker itself still updates every 2-3 s."},
            {"kind": "improved", "text": "Desktop/phone relay stays on the reduced timers from 0.16.79 (commands 10 s, devices 60 s, subscriptions 2 min, state 10 s, presence 2 min) and desktop cloud sync stays direct to Supabase."},
        ],
    },
    "0.16.79": {
        "title": "Cloudflare Worker request budget: far fewer relay calls",
        "message": "Cuts the mobile relay traffic that was eating the free Cloudflare Workers daily request limit: desktop cloud sync no longer goes through the Worker, and the desktop/phone relay loops now use slower independent timers.",
        "highlights": [
            {"kind": "fixed", "text": "Desktop cloud sync, sign-in and shared fleet now talk to Supabase directly instead of through the Cloudflare Worker relay (those requests no longer count against the Worker daily limit)."},
            {"kind": "improved", "text": "Desktop phone relay: commands checked every 10 s (was every 3 s cycle), connected-device count every 60 s (was 10 s), push subscriptions every 2 min (was 15 s), profile row re-check every 5 min (was 60 s), live state published at most every 10 s (was 6 s)."},
            {"kind": "improved", "text": "Phone app: snapshot poll every 15 s (was 10 s) and presence every 2 min reusing its stored row id (was a lookup + update every 30 s). Live countdowns still tick locally."},
            {"kind": "fixed", "text": "Phone commands now read the latest 25 command rows instead of the oldest 25, so pause/resume/follow commands cannot get stuck behind old ones."},
        ],
    },
    "0.16.78": {
        "title": "Mobile times, pause alert, profile photo + ID-card signature",
        "message": "Fixes the mobile flight times (new times in green, old schedule struck out in grey), stops the false ElevateX alert while MSFS is paused, restores the phone profile photo and lets you sign your crew ID card. Also: PC scheduled times struck through, taller home news, cleaner weather header and signature box.",
        "highlights": [
            {"kind": "fixed", "text": "Mobile flight details: the green DEPARTURE / ARRIVAL times now show the actual departure and estimated (or actual) arrival; the old scheduled time stays underneath in grey and is struck through once the new time differs."},
            {"kind": "fixed", "text": "Sim paused at TOD: MSFS pause state is remembered and sent to the phone, so the app no longer shows the 'make sure the flight is active in ElevateX / not connected' alert while the sim is deliberately paused."},
            {"kind": "fixed", "text": "PC live/flight card: the scheduled departure and arrival times are now struck through once an actual or estimated time is shown."},
            {"kind": "fixed", "text": "Phone profile image + ID signature restored: the relay profile row is now checked periodically and recreated if it was removed remotely (the local marker previously blocked it forever)."},
            {"kind": "new", "text": "Crew ID card: the back no longer prints your name in the signature strip - it shows your Pilot ID until you sign. Draw your signature in Pilot profile (PC) and Save; it stays saved and appears on the phone ID card too."},
            {"kind": "improved", "text": "PC home: the Latest news slider is taller so headlines and summaries have room; the bubble around the top-bar weather is removed; the thin line across the release signature pad is gone."},
        ],
    },
    "0.16.77": {
        "title": "Lower CPU while a flight is live",
        "message": "Light performance pass for the mobile companion worker: the live-flight loop runs every 3 s instead of every 2 s, and throttled ticks no longer serialise and hash the whole snapshot. Flight tracking and phone updates stay live.",
        "highlights": [
            {"kind": "improved", "text": "Mobile companion live cadence: 2 s -> 3 s while a flight is airborne or boarding (phone state itself was already published at most every 6 s, so nothing visible changes on the phone). Idle cadence stays 20 s."},
            {"kind": "improved", "text": "Mobile state publish check: on throttled ticks the worker now skips the JSON dump + SHA-1 of the full snapshot and only computes it when a publish is actually allowed - less CPU while tracking a live flight."},
        ],
    },
    "0.16.76": {
        "title": "QA pass: maintenance and release window robustness",
        "message": "A quick reliability pass after 0.16.75: maintenance checks load reliably in the aircraft profile, the release window follows the same rotation rule as the backend, and the flight time forecast rejects stale tracker times even at very low climb speed.",
        "highlights": [
            {"kind": "fixed", "text": "Aircraft profile maintenance checks: overlapping maintenance refreshes now share one request instead of returning an empty cache, and a slow response can no longer overwrite the checks after you switch to another aircraft."},
            {"kind": "fixed", "text": "Release window on the Flights page now looks only at the immediately preceding flight of the same aircraft (same order as the backend), so the sign-release button can no longer appear for the wrong flight."},
            {"kind": "fixed", "text": "Flight time remaining (desktop and phone): the stale-tracker-ETA guard now also works in the first seconds of the climb when ground speed is still below 80 kt."},
        ],
    },
    "0.16.75": {
        "title": "Flight time remaining fix + ground, gate and maintenance polish",
        "message": "Fixes the flight time remaining during the climb-out (it now follows live position and ground speed like ElevateX), stops the Flights progress bar moving on the ground, keeps gates per flight, and adds all four maintenance checks to the aircraft profile.",
        "highlights": [
            {"kind": "fixed", "text": "Flight time remaining: during the initial climb (desktop and phone) the forecast now uses the live position and actual ground speed instead of the tracker's EIBT/ELDT, which ElevateX derives from the scheduled departure and can be badly stale. A tracker estimate implying an impossible speed is rejected."},
            {"kind": "fixed", "text": "Flights page progress bar: on the ground (on stand, boarding, pushback, taxi, landed at the gate) the route progress no longer advances with the clock - it only moves while the aircraft is airborne."},
            {"kind": "fixed", "text": "Gates are per flight: the previous flight's arrival gate is no longer carried over as the next flight's departure gate, and the GSX stand auto-fill only touches the LIVE flight. Upcoming flights stay empty until you fill them."},
            {"kind": "improved", "text": "Release / OFP popup is never opened automatically anymore - open it from the release card or OFP button when you want it."},
            {"kind": "new", "text": "Deboarding and next flight: the next flight of the same aircraft can be released as soon as the previous flight has landed at that airport, even while deboarding is still running; the next flight only goes LIVE once deboarding is complete."},
            {"kind": "improved", "text": "Fleet map is airport-only: aircraft no longer move live on the map, they sit at the departure airport and appear at the destination once landed. My flight map shows the route only."},
            {"kind": "new", "text": "Aircraft profile now lists all four maintenance checks (Weekly, A, C, D - D check always at the bottom) with the complete-check button when due. The maintenance tab is now 'Upcoming maintenance' and includes checks coming due within the next 10 days, even while still airworthy."},
        ],
    },
    "0.16.74": {
        "title": "Database lock fix, weather reliability + Discord presence",
        "message": "Fixes the periodic 'database is locked' stalls, keeps the last known weather across restarts and tunes Discord Rich Presence to the app's real status (ground words, deboarding, airborne, idle).",
        "highlights": [
            {"kind": "fixed", "text": "Database locks: steady-state tracker polls no longer leave an open write transaction holding SQLite's write lock across network calls — the 16-second 'database is locked' failures every minute are gone."},
            {"kind": "fixed", "text": "Weather: the last good METAR is saved on disk and served instantly after an app start or update while a refresh runs in the background; the welcome page retries a failed weather load after 20 s instead of showing 'Weather unavailable' for 10 minutes, and never replaces a good report with an error."},
            {"kind": "fixed", "text": "Discord Rich Presence: on the ground it now shows the app's own ground status (ON STAND / BOARDING / PUSHBACK / TAXI / LANDED / AT STAND / DEBOARDING with gate and departure time) instead of 'Overhead ...'; the in-flight lines (NM remaining / Overhead / ETE + timer) only appear when the aircraft is really airborne; idle shows the next flight or the idle lines."},
            {"kind": "improved", "text": "Rotation guard: one shared single-scan helper for the tracker matching, flight status, release and live lock; a tracker state naming a later rotation (even with a callsign suffix) is ignored, cancelled flights unblock the next leg."},
        ],
    },
    "0.16.73": {
        "title": "Live map tab + smarter live flight rules",
        "message": "New Live map tab with a satellite map, weather radar overlay, aircraft labels and flight hover card; one aircraft can only have one live leg, and My flight always shows the active flight.",
        "highlights": [
            {"kind": "new", "text": "Live map tab: satellite map with live flights only, flight chips, white SimBrief route, altitude-coloured flown trail following the aircraft, hover card (flight, airline logo, type, route, timing, distance to go, ALT/GS/XPDR) and zoom-in labels (callsign, flight level with climb/descend arrow, speed, squawk)."},
            {"kind": "new", "text": "Weather radar overlay: toggle it from the gear menu on the Live map for an animated precipitation loop; the map unloads completely when you leave the tab or hide the window to keep CPU and memory low."},
            {"kind": "fixed", "text": "One aircraft, one live leg: the next rotation (e.g. BEG to ZRH) can no longer be shown or tracked as LIVE while the earlier flight of the same aircraft (ZRH to BEG) is still open — it becomes live once that flight is completed or cancelled."},
            {"kind": "fixed", "text": "My flight always shows the active flight: the earliest own flight that is not completed or cancelled, even when running late or when a later flight was flagged live — on PC and phone."},
            {"kind": "fixed", "text": "A stale predeparture state on the next rotation of the same aircraft is cleared as soon as the tracker matches the current flight."},
        ],
    },
    "0.16.72": {
        "title": "Simpler Android download label",
        "message": "The homepage buttons now just say 'Download for Android' instead of showing the APK file name.",
        "highlights": [
            {"kind": "improved", "text": "Homepage download buttons and phone card no longer mention the APK file name; the link still downloads the Android client."},
        ],
    },
    "0.16.71": {
        "title": "Homepage on phones",
        "message": "The homepage now adapts cleanly to phone screens: compact single-line header, taller hero photo, stacked full-width download buttons and airline logos in one row.",
        "highlights": [
            {"kind": "improved", "text": "Phone layout: single-line top bar, 5:4 hero photo, full-width Download Windows / phone buttons, SWISS / Edelweiss / Helvetic chips on one row, tighter cards and footer."},
        ],
    },
    "0.16.70": {
        "title": "Homepage cleanup",
        "message": "The closing photo at the bottom of the homepage was removed; the page ends with the download cards and footer.",
        "highlights": [
            {"kind": "improved", "text": "Removed the bottom approach photo so the homepage ends cleanly with the download section and footer."},
        ],
    },
    "0.16.68": {
        "title": "Homepage hero polish",
        "message": "The hero photo is framed higher (jet bridge and the big SWISS logo) and the little red eyebrow line above the headline is gone.",
        "highlights": [
            {"kind": "improved", "text": "Hero photo re-centred upward on the jet bridge and SWISS lettering; removed the 'SWISS VIRTUAL · OCC DISPATCH' eyebrow for a cleaner headline."},
        ],
    },
    "0.16.67": {
        "title": "Homepage hero layout",
        "message": "The homepage hero now puts the SWISS gate photo on the left and the headline, downloads and airline logos on the right.",
        "highlights": [
            {"kind": "improved", "text": "Hero split layout: big vertical photo on the left, copy and download buttons on the right, blending into the dark backdrop on mobile too."},
        ],
    },
    "0.16.66": {
        "title": "Homepage photo section",
        "message": "The three vertical photos now sit together in one full-width, edge-to-edge section with no rounded corners.",
        "highlights": [
            {"kind": "improved", "text": "Photos moved out of the hero into a dedicated full-bleed section: three big vertical shots side by side, no gaps, no rounded corners."},
        ],
    },
    "0.16.65": {
        "title": "Bigger photos on the homepage",
        "message": "The three homepage photos now span the full width as a large triptych.",
        "highlights": [
            {"kind": "improved", "text": "Homepage hero photos are now a full-width triptych (~365 px each) instead of small thumbnails."},
        ],
    },
    "0.16.64": {
        "title": "New GitHub Pages homepage",
        "message": "The website has been rebuilt as a compact, clean homepage with the three photos, SWISS fonts, airline logos and a clear two-client download.",
        "highlights": [
            {"kind": "improved", "text": "Shorter one-page site: hero with the SWISS / Edelweiss / Helvetic logos and three photos, 8 concise feature cards, and two download cards."},
            {"kind": "new", "text": "Download Windows client and Download phone client up front, with the note that the phone client needs the Windows app running and accounts connected."},
        ],
    },
    "0.16.63": {
        "title": "Flights page strips reorganized",
        "message": "Flight strips now have the status pill top-right with the pilot name under it, and a bigger flight number that fades to the callsign.",
        "highlights": [
            {"kind": "improved", "text": "Status pill (COMPLETED, ACTIVE, …) sits top-right; pilot name below it, right-aligned."},
            {"kind": "improved", "text": "Bigger flight number that cross-fades to the callsign (e.g. LX158 ↔ SWR47ZE)."},
            {"kind": "improved", "text": "Route, aircraft and airline stay together with a cleaner header on every flight strip."},
        ],
    },
    "0.16.62": {
        "title": "Flight hours spelled out",
        "message": "Maintenance figures now say 'flight hours' instead of the FH abbreviation.",
        "highlights": [
            {"kind": "improved", "text": "'FH' is replaced by 'flight hours' on maintenance strips, check cards and due points."},
        ],
    },
    "0.16.61": {
        "title": "Schedule keeps up, ordered by soonest, SimBrief IDs",
        "message": "Idle aircraft that start flying get a fresh maintenance schedule, checks and strips are ordered soonest-first, and the pilot dropdown shows 'SimBrief ID - Name'.",
        "highlights": [
            {"kind": "improved", "text": "A previously idle aircraft enters the maintenance schedule automatically on its first flight — its checks start counting from then, not overdue from parking."},
            {"kind": "improved", "text": "Maintenance strips and the drawer's check cards are ordered soonest due event first, furthest last."},
            {"kind": "improved", "text": "Assigned-to dropdown shows 'SimBrief ID - Name' (e.g. 497098 - Etienne VERDET)."},
        ],
    },
    "0.16.60": {
        "title": "Airline logos on the maintenance strips",
        "message": "Each aircraft on the maintenance strip now shows its airline's logo — SWISS, Edelweiss or Helvetic — so you know the company at a glance.",
        "highlights": [
            {"kind": "new", "text": "Airline logo chip (SWISS / Edelweiss / Helvetic) next to the registration on maintenance strips and in the drawer."},
        ],
    },
    "0.16.59": {
        "title": "Refresh icon fixed",
        "message": "The Refresh buttons in Maintenance now show the proper circular-arrows refresh icon.",
        "highlights": [
            {"kind": "fixed", "text": "Refresh icon on the Maintenance / Swap plan buttons is now the standard spinning-arrows refresh symbol."},
        ],
    },
    "0.16.58": {
        "title": "Maintenance & Swap plan together, with pilot assignment",
        "message": "The Swap plan is back inside the Maintenance tab, shows the aircraft type, and each maintenance delivery can now be assigned to a pilot.",
        "highlights": [
            {"kind": "improved", "text": "Maintenance tab now holds both: due checks on top, Swap plan below (with airport tabs). No separate Swap plan tab and no repeated headings."},
            {"kind": "improved", "text": "Swap plan mentions the aircraft type on every event, in the period header and in the drawer."},
            {"kind": "new", "text": "Assign each maintenance delivery to a pilot from the 'Assigned to' dropdown on the timeline or in the aircraft drawer."},
        ],
    },
    "0.16.57": {
        "title": "Maintenance logic fixes & fleet data set up",
        "message": "Flight hours and landings now accrue exactly once for every completed flight, smaller checks reset cleanly, and the live fleet has all its maintenance checks initialised.",
        "highlights": [
            {"kind": "fixed", "text": "Completed flights credit the airframe's flight hours and landings however they completed (GSX deboarding, tracker, Complete now, cloud sync) — and never twice."},
            {"kind": "fixed", "text": "After a bigger check resets smaller ones, 'since last check' counts start again from zero."},
            {"kind": "fixed", "text": "The maintenance filing block now uses the resolved aircraft and block time (any registration case, auto-estimated block times included)."},
            {"kind": "new", "text": "All fleet aircraft have their four maintenance checks set up; past completed flights were credited to their airframes."},
        ],
    },
    "0.16.56": {
        "title": "Swap plan: airport tabs",
        "message": "Each maintenance airport now has its own tab in the Swap plan, so you see one airport's plan at a time.",
        "highlights": [
            {"kind": "improved", "text": "Swap plan tab: pick the airport (EHBK · Maastricht, LMML · Malta, VHHH · Hong Kong…) from the tab bar; each airport's maintenance periods are shown in their own section."},
        ],
    },
    "0.16.55": {
        "title": "Swap plan: one section per airport",
        "message": "The Swap plan now separates each maintenance airport into its own section, with a quick-jump bar at the top.",
        "highlights": [
            {"kind": "improved", "text": "Swap plan tab: a jump chip for every airport (e.g. EHBK · Maastricht, VHHH · Hong Kong) and one clear card per airport showing its checks, aircraft and maintenance periods."},
        ],
    },
    "0.16.54": {
        "title": "Crew deadhead home",
        "message": "When no aircraft is coming out of the hangar on a delivery day, the crew are now said to deadhead home.",
        "highlights": [
            {"kind": "improved", "text": "Swap plan wording: 'the crew deadhead home' instead of 'travel home as passengers'."},
        ],
    },
    "0.16.53": {
        "title": "Swap plan wording",
        "message": "Each group of back-to-back checks in the Swap plan is now called a maintenance period.",
        "highlights": [
            {"kind": "improved", "text": "\"Campaign\" is replaced by \"Maintenance period\" in the Swap plan tab and the maintenance drawer."},
        ],
    },
    "0.16.52": {
        "title": "Swap plan that reads like a story",
        "message": "The Swap plan is now a plain-English, dated timeline for each maintenance period — easier to follow at a glance.",
        "highlights": [
            {"kind": "improved", "text": "Swap plan tab: every maintenance period is a chronological timeline — what happens on each date, how early the aircraft goes in, hangar time and what the crew do."},
            {"kind": "improved", "text": "Maintenance drawer Swap plan block spells out 'the day X comes out of the hangar', early days and the crew's flight home."},
        ],
    },
    "0.16.51": {
        "title": "Swap plan: clearer, with its own tab",
        "message": "The swap plan now has its own tab with a clear table per maintenance period, and each aircraft's slide-in maintenance drawer shows its own swap-plan block.",
        "highlights": [
            {"kind": "new", "text": "Fleet → Swap plan tab: maintenance periods per maintenance base shown as a table — aircraft, check, due, goes in, comes out, crew."},
            {"kind": "new", "text": "Every maintenance drawer now has a Swap plan section for that aircraft: due, goes in, comes out, hangar days and who the crew fly home."},
            {"kind": "improved", "text": "The Maintenance tab is back to only the due aircraft list; swap planning lives in its own tab."},
        ],
    },
    "0.16.50": {
        "title": "Hangar / stand for maintenance aircraft",
        "message": "The maintenance drawer now has an entry for the hangar number or parking stand where the aircraft remains during maintenance.",
        "highlights": [
            {"kind": "new", "text": "Maintenance drawer → Location & next flight → Hangar / stand: type the hangar or stand and press Save (or Enter)."},
            {"kind": "improved", "text": "The hangar / stand also shows under Current location on the maintenance strip."},
        ],
    },
    "0.16.49": {
        "title": "Maintenance drawer & ferry rules, plus the swap plan",
        "message": "The maintenance drawer is reorganised, maintenance stations follow the airline's network, and a swap planner times deliveries with the day another aircraft comes out.",
        "highlights": [
            {"kind": "improved", "text": "Drawer redesigned: Location & next flight section, then one clean card per check with time left, due date, check location and how to get there."},
            {"kind": "new", "text": "Served stations (Hong Kong, Malta, Zurich, Geneva) are normal flights and the aircraft stops for maintenance on arrival; unserved stations (Maastricht, Bratislava, Norwich) need an empty ferry flight — tagged FERRY on flight cards and rows."},
            {"kind": "new", "text": "Swap plan in the Maintenance tab: C/D deliveries timed for the day another aircraft comes out — grouped per base, never late, up to 60 days early, crew deadhead home when no swap fits."},
        ],
    },
    "0.16.48": {
        "title": "A clearer maintenance strip",
        "message": "The maintenance strip now reads like a proper line item — check type, time left, due info, check location and current location — in bigger, easier-to-read type.",
        "highlights": [
            {"kind": "improved", "text": "Check line shows: check type → time left, then status + due date, then where the check is carried out."},
            {"kind": "improved", "text": "Current location sits in its own column; the 'Needs' wording is gone."},
            {"kind": "improved", "text": "Larger lettering in the strip for better readability."},
        ],
    },
    "0.16.47": {
        "title": "Where and when to service",
        "message": "Maintenance strips now show where the aircraft is, where the check can be done, and when it is due — with remaining time in flight hours instead of percentages.",
        "highlights": [
            {"kind": "improved", "text": "No more % left: remaining time is shown in flight hours (or days for calendar checks)."},
            {"kind": "improved", "text": "The strip now shows the due date (or due flight hours), where the aircraft is now, and where the check needs to be done."},
            {"kind": "improved", "text": "Weekly and A checks: Zurich for all aircraft, plus Geneva for A320-family and A220 short-haul aircraft."},
        ],
    },
    "0.16.46": {
        "title": "Cleaner maintenance strips",
        "message": "Maintenance strips now show only the essentials — click one and the full detail slides in from the side.",
        "highlights": [
            {"kind": "improved", "text": "Strips show just the photo, registration, type, status and the next due check with time left."},
            {"kind": "new", "text": "Click a strip to slide open the maintenance drawer: all four checks, due dates/hours, C/D base, next flight and Service now."},
        ],
    },
    "0.16.45": {
        "title": "Maintenance in aviation terms",
        "message": "Maintenance statuses now speak the language of the line: AIRWORTHY, CHECK DUE, DUE NOW and OVERDUE.",
        "highlights": [
            {"kind": "improved", "text": "Status chips: AIRWORTHY · CHECK DUE · DUE NOW · OVERDUE instead of OK / DUE SOON / CRITICAL / EXPIRED."},
            {"kind": "improved", "text": "Maintenance header counts use the same aviation wording."},
        ],
    },
    "0.16.44": {
        "title": "Maintenance strips, full picture",
        "message": "The four checks now sit side by side, so the maintenance strip is shorter and the aircraft photo is never cut off.",
        "highlights": [
            {"kind": "fixed", "text": "Maintenance strips are shorter: weekly, A, C and D checks share one row instead of stacking vertically."},
            {"kind": "improved", "text": "The 300 px aircraft photo now shows the whole aircraft instead of cropping it."},
        ],
    },
    "0.16.43": {
        "title": "Maintenance, only what matters",
        "message": "The Maintenance tab now focuses on the aircraft that actually need attention.",
        "highlights": [
            {"kind": "improved", "text": "Maintenance tab only lists aircraft with a check due soon (check due, due now or overdue)."},
            {"kind": "improved", "text": "Entries are shown as fleet strips with the aircraft photo, live status and next flight."},
            {"kind": "improved", "text": "Idle aircraft (no live, scheduled or completed flight) are hidden from maintenance."},
        ],
    },
    "0.16.42": {
        "title": "Aircraft maintenance is here",
        "message": (
            "Periodic checks are now tracked for every airframe — with clear "
            "warnings and filing blocks so no aircraft flies past a check."
        ),
        "highlights": [
            {
                "kind": "new",
                "text": "Fleet → Maintenance: live status for the weekly, A, C and D "
                        "checks per aircraft, including remaining hours/days and the C/D base.",
            },
            {
                "kind": "new",
                "text": "Flight filing is blocked if a check would run out before landing, "
                        "and released with a warning when little time is left.",
            },
            {
                "kind": "new",
                "text": "Completing a check resets the smaller ones "
                        "(D → C/A/weekly, C → A/weekly, A → weekly).",
            },
            {
                "kind": "new",
                "text": "A warm What's New popup now greets you after every update.",
            },
        ],
    },
    "0.16.41": {
        "title": "Fleet photos, wide and undistorted",
        "message": "Aircraft photos in the fleet strip now fill the full slot height without ever stretching.",
        "highlights": [
            {"kind": "improved", "text": "Fleet strip photo slot widened to 300 px on desktop."},
            {"kind": "improved", "text": "Photos keep their natural aspect ratio (centre-cropped cover); no zoom scaling."},
            {"kind": "improved", "text": "The full-size airframe photo is used, with the thumbnail as fallback."},
        ],
    },
    "0.16.36": {
        "title": "Profile pictures everywhere",
        "message": "Your profile photo now travels with you across devices and accounts.",
        "highlights": [
            {"kind": "new", "text": "Profile pictures are stored on the Cloudflare Worker edge (D1) and synced automatically."},
            {"kind": "improved", "text": "No photo bytes are kept in Supabase account metadata anymore."},
        ],
    },
    "0.16.34": {
        "title": "GSX deboarding, properly finished",
        "message": "Landed flights now wait for GSX deboarding before completing, and the state is shared with friends.",
        "highlights": [
            {"kind": "new", "text": "GSX Deboarding is mandatory for landed flights when GSX is available."},
            {"kind": "new", "text": "Complete now bypasses the wait if you need to wrap up immediately."},
            {"kind": "improved", "text": "The owner's deboarding state syncs to shared flights."},
        ],
    },
    "0.16.32": {
        "title": "Smarter live-flight planning",
        "message": "A big planning pass: releases, delays, chain timing and phone alerts are now stricter and clearer.",
        "highlights": [
            {"kind": "new", "text": "Release is only allowed when the aircraft is LIVE and on stand."},
            {"kind": "new", "text": "Pick a delay/late reason on My Flight — it is included in phone notifications."},
            {"kind": "improved", "text": "Connecting flights re-time only from an airborne (or later) previous flight."},
            {"kind": "improved", "text": "Overdue schedule timing, live ETA anchoring and a live-flight autofill banner."},
            {"kind": "fixed", "text": "Pushback without a signed release shows a warning; GSX boarding alerts only fire for the live flight."},
        ],
    },
    "0.16.30": {
        "title": "Tracker matching, locked to your flight",
        "message": "ElevateX and Volanta now follow the Dispatch-selected flight, whatever is painted on the sim airframe.",
        "highlights": [
            {"kind": "fixed", "text": "Callsign matching tolerates trailing suffix letters (EDW215P ≡ EDW215)."},
            {"kind": "fixed", "text": "Volanta public fallback matches the selected flight instead of the tracker registration."},
            {"kind": "fixed", "text": "The same aircraft-registration independence applies to the own tracker."},
        ],
    },
    "0.16.29": {
        "title": "Delay timing you can trust",
        "message": "Delay predictions now use the actual or live-projected arrival against your coordinated schedule.",
        "highlights": [
            {"kind": "improved", "text": "Live ETA and off-blocks are anchored to the observation time."},
            {"kind": "improved", "text": "Overdue delays remain visible for six hours after arrival."},
        ],
    },
}


def notes_for(current_version: str, since: str | None = None) -> dict:
    """Return release notes for versions newer than ``since`` up to ``current_version``."""
    current = str(current_version or "").strip().lstrip("vV")
    since_clean = str(since or "").strip().lstrip("vV")
    since_ok = bool(since_clean and parse_version(since_clean))
    versions = sorted(RELEASES.keys(), key=parse_version)
    entries: list[dict] = []
    for version in versions:
        if is_newer(version, current):
            continue
        if since_ok and not is_newer(version, since_clean):
            continue
        entries.append({"version": version, **RELEASES[version]})
    # If the current version has no explicit notes yet, still show a warm generic
    # popup — but only when this is a genuine upgrade (or a first seen).
    if not entries and current and (not since_ok or is_newer(current, since_clean)):
        entries.append(
            {
                "version": current,
                "title": "Thanks for updating!",
                "message": "A new version of SWISS Dispatch has been installed.",
                "highlights": [
                    {"kind": "improved", "text": "Bug fixes and under-the-hood improvements."},
                ],
            }
        )
    return {"version": current, "entries": entries}
