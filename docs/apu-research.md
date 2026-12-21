# APU usage research — airport rules and operational practice

Research compiled for SWISS Dispatch (December 2026). These are planning rules
built from public AIPs, airport user regulations, airport sustainability pages
and industry guidance; always check the current AIP/NOTAM for the day of flight.

## Key takeaways

- There is **no single European APU limit**. Restrictions are local (airport AIP,
  noise/air-quality rules) and can change by stand, aircraft size, time of day
  and weather.
- The usual power hierarchy is **fixed ground power + PCA → mobile GPU + PCA →
  APU last** (Heathrow OSI 078; UK industry code of practice; Zurich AGES report).
- Many airports now limit APU use to **minutes after arrival and before
  departure** (typically 0–10 min after on-block, 5–30 min before off-block),
  with short-turn and widebody exceptions for remote/unequipped stands.
- **Widebodies** are often allowed longer APU windows than narrowbodies
  (e.g. Heathrow 30 vs 15 min before ETD; Palma remote 50 vs 10 min before TOBT;
  Paris unequipped 60 vs 30 min before departure).
- **Turnaround time matters** in practice:
  - At equipped major hubs/contact stands, APU is normally shut down on stand
    regardless of turn length because fixed power and PCA are mandatory.
  - At outstations without fixed services, **short turns** (roughly ≤45 min for
    narrowbodies / ≤60 min for widebodies) and **widebody aircraft** often keep
    the APU running, because connecting/disconnecting mobile GPU/PCA is not
    practical or mobile units cannot carry the full load.
  - Industry data shows APUs are often left running longer than necessary even
    when ground power is connected (Assaia 2024 Turnaround Benchmark: estimated
    APU runtime ~27% of turn vs actual ~49%).
- **Weather exemptions** are common: Schiphol (−5/+25°C), Copenhagen
  (−10/+25°C), Bristol (+10/+20°C), Stockholm (>+25°C or GPU fault), Heathrow
  (heat/wind exemptions), Geneva (climate conditions on some stands).
- **Zurich (LSZH, home base)**: AIP LSZH AD 2.21 says fixed airport pneumatic
  and electrical units are primary, mobile units alternative. APU may only be
  started to start the engine (no earlier than 10 min before off-block); if
  fixed/mobile units are unavailable for the aircraft type, APU start is no
  earlier than 50 min before off-block for code B/C aircraft or 70 min for
  code D/E/F, and APU must be off within 20 min after on-block. The Zurich AGES
  report notes one airline's procedure: APU off on hard stands when GPU is
  connected; Terminal A/B have PCA + power; air conditioning off around
  10–25°C when not required.
- **Geneva (LSGG, home base)**: AIP LSGG AD 2.21 says stands with fixed 400 Hz
  + PCA must use them and APU is forbidden except until connected, ~5 min
  before engine start/pushback, or if fixed supplies are unserviceable. Stands
  with fixed power only: APU allowed until connected, 5 min before start, or
  when climate requires it. All other stands: APU max 10 min after arrival and
  start no earlier than 30 min before departure.
- **SWISS-specific**: SWISS does not publish its crew SOP/APU procedures
  publicly. Public sources show SWISS's Zurich hub uses Swissport for full
  ground services (pushback, towing, de-icing, turnaround coordination) and that
  Zurich pier stands provide mandated fixed power/PCA; the AGES report's
  "airline operating in and out of Zurich" procedure is consistent with a
  SWISS-style hub operation. SWISS also created dedicated **Turnaround
  Managers** at Zurich in 2025 to coordinate the arrival-to-departure process.
  Treat SWISS-specific cruise/APU SOPs as internal and follow the airport rule
  where no company procedure is available.

## Airport-specific APU rules

Minutes are for APU use after on-block (arrival) and before off-block/TOBT/ETD.
"Equipped stand" means fixed or mobile ground power and air-conditioning.

| Airport | Rule found | Source |
| --- | --- | --- |
| **LSZH** Zurich | Fixed power + PCA primary (mobile alternative). APU only for engine start, no earlier than 10 min before off-block; if external units unavailable: no earlier than 50 min (code B/C) or 70 min (code D/E/F) before off-block; off within 20 min after on-block. | AIP Switzerland LSZH AD 2.21 (in Zurich Airport AGES report, 2018) |
| **LSGG** Geneva | Contact stands with fixed 400 Hz + PCA: mandatory use; APU forbidden except until connected, 5 min before engine start/pushback, or fixed supplies unserviceable. Fixed-power-only stands: similar, plus climate exception. Other stands: 10 min after arrival / 30 min before departure. Airport requires APU-off when powered at stands. | AIP Switzerland LSGG AD 2.21 (Jeppesen); Genève Aéroport |
| **EGLL** London Heathrow | FEGP → mobile GPU → APU; PCA → mobile PCA → APU. APU off ≤10 min after arrival (A380 15); start ≤15 min before ETD narrowbody, ≤30 min widebody (A380 60). Night restrictions 23:30–06:00 on some cargo stands; extreme-weather exemptions. | Heathrow OSI 078 / OSI 093 |
| **EHAM** Amsterdam Schiphol | APU max 5 min after arrival; start 5 min (narrowbody) or 10 min (widebody) before TOBT. Fixed power/PCA must be used when available; exemptions OAT < −5°C or > +25°C; other exceptions need approval; enforced since Jan 2026. | Schiphol "Minimising APU usage"; ILT; Schiphol action plan |
| **LEPA** Palma de Mallorca | 400 Hz mandatory where installed. Contact stands: APU forbidden from 2 min after blocks-on to 6 min before TOBT (widebody 5 / 10 min). Remote stands: forbidden 10 min after in-block to 10 min before TOBT (widebody 15 / 50 min). APU only if 400 Hz/mobile units inoperative or air-con unavailable. Remote stands without 400 Hz: APU forbidden at night. | AIP España AD 2 LEPA 20.2.1 |
| **EDDF** Frankfurt | APU kept to strictly necessary minimum: off no later than end of deboarding; restart no earlier than 5 min before boarding starts. Most stands fixed 400 Hz; battery/mobile GPUs at the rest. | Fraport Airport User Regulations C2.1 §2.7 (2024/2026) |
| **EDDH** Hamburg | APU off directly after arrival when external power available; use central supply on pier stands, request mobile units on remote stands. APU remains off for the whole stay; may start 8 min (pier) or 5 min (remote) before last possible departure time; exceptions via Apron. | AIP Germany / Hamburg local rules (EDDH AD 2.20) |
| **EDDL** Düsseldorf | 22:00–06:00 local: landing aircraft APU off immediately on stand; departing start no earlier than 30 min before TOBT; exceptions via duty traffic manager. | AIP Germany / Düsseldorf local rules |
| **LFPG / LFPO** Paris CDG/Orly | Substitutes mandatory when available. Equipped stand: 5 min after arrival / 10 min before scheduled departure. Unequipped: 30 min before departure (<140 t) or 60 min (≥140 t); 20 / 30 min after arrival. | French decree of 28 Jul 2023 (effective 1 Dec 2023) |
| **LFPB** Paris Le Bourget | Equipped stands: 5 min after arrival / 10 min before EOBT. Unequipped: 20 min after arrival / 45 min before EOBT. | French decree of 28 Jul 2023; ACNUSA / OPSGROUP |
| **LFML** Marseille | When alternatives available: 10 min before scheduled departure / 10 min after arrival. | French local APU ordinance |
| **EKCH** Copenhagen | APU 5 min after on-block / 5 min before TOBT; dispensation for OAT < −10°C or > +25°C or unserviceable supplies. | CPH A-CDM / ALIGHT WP6 report (2025) |
| **ESSA** Stockholm Arlanda | APU only for engine start or cabin temperature control; start no earlier than 5 min before estimated departure; exemptions for ground-power faults or OAT > +25°C. | Swedavia / Stockholm Arlanda APU rules |
| **LEMD** Madrid Barajas | Equipped stands: APU forbidden 2 min after blocks-on to 5 min before off-blocks (widebody exceptions 15 after arrival / from 50 min before off-blocks on restricted stands). Remote: 10 min / 10 min. Night restrictions on some stands. | AIP España AD 2 LEMD |
| **LEBL** Barcelona El Prat | Fixed 400 Hz + PCA mandatory 2 min after arrival at terminal gate until 5 min before departure; APU only if alternatives unavailable. | Aena / Barcelona El Prat (aviationbenefits.org) |
| **EGGD** Bristol | APU off as soon as practicable on arrival; restart no earlier than 10 min before departure unless OAT < +10°C or > +20°C; 23:30–06:00 start needs Airside Operations approval. | Bristol Airport OSI ENV-005 |
| **LOWW** Vienna | Only found a GA-apron rule: APU limited to 30 min before departure / after arrival for general aviation. No separate commercial rule verified. | Vienna Airport ZFBB 4.9.9 |
| **BRU** Brussels | Restrictions exist (monitoring in Noise Action Plan 2025–2029); specific minutes not verified. | Brussels Airport Noise Action Plan |
| **BHX / others** | Many airports use a 5–10 min arrival/departure window or GPU-failure/weather exemptions; treat unknown major airports with fixed GPU/PCA APU-off policy and confirm local AIP. | UK code of practice; ICAO 9889 |

## Other relevant numbers

- Narrowbody full-service turnaround: ~45–60 min legacy carrier; low-cost 25–30
  min. Widebody long-haul: ~90–120 min (up to 3 h for largest). Widebody quick
  turns are where APU-on is most common at outstations.
- APU start for engine start/bleed: Heathrow narrowbody ≤15 min before ETD,
  widebody ≤30 min; Zurich engine start ≤10 min before off-block (unless
  external units unavailable → 50/70 min fallback).
- Short turn threshold used by Dispatch at non-curated regional outstations:
  **≤45 min narrowbody/light-medium, ≤60 min widebody/heavy** → keep APU on;
  longer turns use mobile GPU + PCA and shut down APU once connected. Widebodies
  at regional outstations keep APU on as primary unless fixed/mobile GPU + PCA
  are confirmed capable.

## Sources

- Zurich Airport AGES report (includes AIP LSZH AD 2.21 APU text):
  https://media.flughafen-zuerich.ch/-/jssmedia/airport/portal/dokumente/das-unternehmen/politics-and-responsibility/environmental-protection/technische-berichte/2018_zrh_aircraft-ground-energy-system.pdf
- Swiss Federal Office for the Environment — Pollution from aircraft (APU
  prohibited for electricity at gates): https://www.admin.ch/en/newnsb/dicbrskRzPvldFhNKUOjp
- Geneva Airport blog on APU shut-down:
  https://gva.blog/bruit-sur-le-tarmac-les-pilotes-doivent-eteindre-tous-les-moteurs
- LSGG AD 2.21 AIP extracts (Jeppesen charts):
  https://portalpasha.ru/charts/filecharts/Switzerland/LSGG.pdf
- Heathrow OSI 078 Use of Aircraft APUs:
  https://www.heathrow.com/content/dam/heathrow/web/common/documents/company/team-heathrow/airside/operational-safety-insttructions/ASEnv_OSI_078_Use_of_Aircraft_Auxillary_Power_Units_v2.pdf
- Heathrow OSI 093 Arrival, Turnaround and Departure on Stand:
  https://www.heathrow.com/content/dam/heathrow/web/common/documents/company/team-heathrow/airside/operational-safety-insttructions/ASGrOps_OSI_093_Aircraft_Arrival_Turnaround_and_Departure_on_Stand_v1.pdf
- Schiphol — Minimising APU usage:
  https://www.schiphol.nl/en/sustainability/measures-against-ultrafine-particles/minimising-apu-usage
- Schiphol — Action plan targets reduced APU use:
  https://news.schiphol.com/action-plan-targets-reduced-auxiliary-power-unit-apu-use-by-stationary-aircraft-at-schiphol
- ILT (Dutch regulator) — APU use at Schiphol:
  http://www.ilent.nl/onderwerpen/luchtvaart/luchtvaartinfrastructuur/luchthavens/schiphol/apu-gebruik
- AIP España AD 2 LEPA (APRON, APU):
  https://aip.enaire.es/aip/contenido_AIP/AD/AD2/LEPA_LESJ/LE_AD_2_LEPA_LESJ_en.pdf
- AIP España AD 2 LEMD (APU restrictions, 2017):
  https://cdn.mitma.gob.es/portal-web-drupal/aviacion/mermadridbarajas/anexo-viii-aip-pdf.pdf
- Fraport Airport User Regulations C2.1 (PDF):
  https://sslapps.fraport.de/webportalAVS/pdf/Airport-user-regulations.pdf
- Hamburg EDDH chart (APU text): http://flightcharts.w4f.eu/Charts/EDDH/EDDH.pdf
- Düsseldorf EDDL chart (APU night rule): Scribd copy of Jeppesen EDDL 2015 chart
- French decree 28 Jul 2023 (CDG/Orly/Le Bourget APU):
  https://www.legifrance.gouv.fr/jorf/id/JORFTEXT000047995807
- Marseille APU ordinance (via Waltr summary):
  https://waltr.fr/en/apu-restrictions-europe-operational-evidence
- CPH / ALIGHT WP6 report:
  https://cdn.prod.website-files.com/68888daa9cd0f61ae4d19526/68d41bbbb19c15481a9f742f_ALIGHT_WP6_D6.6_RPT_PU_V1_FINAL.pdf
- Swedavia Stockholm Arlanda APU rules:
  https://www.ksdarprt.se/wp-content/uploads/2021/12/5-2-apu-motorkorning.pdf
- Bristol Airport OSI ENV-005:
  https://www.bristolairport.co.uk/media/hz3nxish/brs-osi-env-005-use-of-apu-and-fegp-version-b.pdf
- Vienna Airport ZFBB:
  https://viennaairport.com/jart/prj3/va/uploads/data-uploads/Zivilflugplatzbenuetzung/ZFBB%20VIE%20V1.0%20amtssigniert.pdf
- Barcelona / Spanish airport fixed-power mandate:
  https://aviationbenefits.org/media/100169/aviation-climate-solutions_web-82.pdf
- UK industry code of practice (ground power hierarchy, APU vs GPU fuel):
  https://assets.publishing.service.gov.uk/media/5a79755b40f0b642860d846b/reducing-environmental-impacts-ground-operations-departing-aircraft.pdf
- Assaia 2024 Turnaround Benchmark Report (APU runtime vs ground power):
  https://storage.googleapis.com/assaia-com-website/2024.4%20Turnaround%20Benchmark%20Report.pdf
- Swissport Zurich / SWISS ground services partnership and SWISS Turnaround
  Managers:
  https://newsroom.swiss.com/en/more-passengers-and-fewer-delays-zurich-airport-and-swiss-report-a-successful-summer-holiday-season
- ICAO Airport Air Quality Manual (Doc 9889) — APU use and stand properties.
