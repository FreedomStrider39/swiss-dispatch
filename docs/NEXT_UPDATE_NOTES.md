# Next Update Notes

Captured after v0.15.84. **Notes only — nothing here is implemented yet.**

## Welcome page / desktop home

- Add a **video** for the welcome page background.
- Make the **news** better.
- Make the **flights page** better on mobile; add **Zulu / LT time**.
- **My flight map must not be live** and must only show the route.
- Welcome map: convert to a **static map** with **curved lines from the bases (LSZH / LSGG) to all destinations we have flown to so far**, updated live.
- Remove from the welcome page:
  - the **“SWISS OPERATIONS CONTROL · LSZH”** red-line eyebrow marking (image 1);
  - the **“Import / file flight”** and **“View fleet”** buttons / icons (image 2).
- **Today’s flights** empty state (image 3):
  - remove the static subtitle “Import a flight plan…”;
  - replace with a nice little animation: “No flights scheduled today” fades up, shows a short sentence like the **Discord presence when idle**, fades back out, repeats with different idle lines.
- **Latest news** alignment: make sure it is aligned and not cut off / off-screen (image 4).
- When clicking the **panel selection buttons**, it should go back to that specific panel.
- Under **Latest news** on desktop, add another section with **weather**:
  - clean, no bubbles, **no visible METAR** wording (like it was for pax);
  - clean, informative, nice to the eye;
  - fades from **Zurich to Geneva**;
  - weather-dependent lines such as “Cold weather today! Make sure to grab a cup of hot chocolate and stay warm” and similar lines per **temperature and weather** condition.
- **Profile card on phone must be EXACTLY the same as the desktop one.**

## Flight recap — speed & altitude chart

- When checking a **friend’s flight recap**, the **Speed & altitude** chart is too zoomed / cropped (e.g. only ~190 samples, looks like a partial flight).
- Our own flight recap chart is perfect (full flight, e.g. ~1177 samples).
- Make the recap chart show the **same de-zoomed, full-flight range for every flight**, including friends’ flights — same horizontal/vertical zoom and full track history as our own recaps.
- See screenshots: friend chart 190 samples (too zoomed) vs own chart 1177 samples (correct de-zoomed view).

## Map ideas

- When zoomed in enough, show a **little live weather icon per city**.
- Add a **time zones grid** on the map.

## Ideas to investigate

- **Boarding pass** feature.
- **Flight bids** feature.

## Fleet aircraft profile (image 5)

- Aircraft profile images in the fleet viewer should take up the **whole space at the top**.
- Reorganize the profile layout so everything fits nicely; **do not cut off** content/images.

## Relevant code locations for the next update

- Welcome hero / buttons / eyebrow: `app/static/index.html` around the hero section, `app/static/style.css` `.hero-cycle` rules, `app/static/app.js` hero render functions.
- Today’s flights empty state: `app/static/app.js` `renderHome()` / `renderHomeScheduleBoard` (`today-empty` block).
- Latest news + dots: `app/static/app.js` `renderHomeNewsSlider` / `cycleHomeNews`, `app/static/style.css` `.home-news-*`.
- Welcome map / live map: `app/static/app.js` live-map section; static curved-lines map will be new.
- Mobile flights page / times: `docs/mobile/app.js`, `docs/mobile/style.css`.
- Phone profile card: `docs/mobile/app.js` `renderProfileModal` + desktop profile card in `app/static/app.js` `profileCardHtml`.
- Fleet aircraft profile: `app/static/app.js` `renderAirframeProfile` + `airframePhotoHtml`, `app/static/style.css` `.airframe-profile-top`, `.airframe-photo`, `.airframe-specs`.
- Desktop weather section: weather data already available via `/api/meta` / `/api/metar`; UI section new under home news.
