# Feature investigation: Boarding pass & Flight bids

## Boarding pass

**Feasibility:** High — mostly presentation on top of data Dispatch already has.

A passenger-style boarding pass can be generated for any of the pilot's flights:
- Passenger name (pilot profile full name)
- Flight number / callsign, origin → destination, date
- ETD / ETA (local + Zulu), gate, terminal, seat (assigned or generated), boarding group
- Aircraft registration / type, flight level, block time
- Barcode / QR-like stripe (decorative or a local data payload — not a real airline BCBP)
- SWISS red header, same visual language as the desktop identity card
- Designed to be printable / saveable as PDF (reuse the existing briefing PDF generator or a dedicated HTML print view) and available on the mobile companion.

Implementation idea:
1. Backend endpoint `/api/flights/{id}/boarding-pass` returning deterministic pass data (seat assigned from a stable hash of flight id + pilot id so it does not change on refresh).
2. Desktop modal + print stylesheet; optional PDF export.
3. Mobile companion "Boarding pass" button in flight detail, with the same pass layout and offline fallback from the snapshot.
4. Gate/time updates should refresh the pass automatically; cancelled flights show a clear "CANCELLED" stamp.

Notes / limits: for flight-simulation use only; do not encode real-world travel data. The current flight payload already includes gates, times, aircraft, and pilot profile, so no new storage is required beyond an optional preferred seat setting.

## Flight bids

**Feasibility:** Medium — needs a clear product decision (who bids, on what, and who awards).

Two possible interpretations:
1. **Virtual airline bidding board**: pilots bid for open flights / rotations on a shared board; dispatcher or automated rules award the flight. Needs Supabase tables (`flight_bids`: flight_id, pilot_id, bid_type, amount/points or priority, status, created_at; `flight_awards` or columns on the flight), RLS policies, API endpoints, and desktop/mobile UI.
2. **Personal dispatch bidding / prioritisation**: bid points on preferred flights from the existing shared flight pool; the highest bid gets the flight (with a fallback to first-come / seniority).

Recommended first version:
- Add a **Bids** tab on desktop + mobile listing open (unassigned or other-pilot freed) flights.
- Pilot places a bid (points or simple "I want this" + priority order); one active bid per pilot per flight.
- Owner/dispatcher awards the bid; awarded flight becomes the pilot's flight (reuses existing owner_id/cloud user id).
- Show bid status (Pending / Awarded / Outbid / Expired), expiry at ETD, and notifications through existing mobile relay alerts.
- Requires new Supabase migration and RLS: only signed-in pilots can bid; only the flight owner/ops can award; bids visible to all signed-in pilots.
- Keep v1 simple: no money/real currency wording, call them "bid points" or "priority bids".

Risks: model/sync conflicts with cloud flight ownership and offline local mode; needs careful tests around ownership and cancellation (cancelled flights cannot be bid on).
