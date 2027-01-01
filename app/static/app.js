/* SWISS Dispatch — SimBrief import + manual filing with automatic turnaround coordination. */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/* ---------- network-corrected clock (PC clock may be slow / fast) ----------
   The backend returns server_now_utc (HTTP Date corrected). When the Windows clock
   differs by more than 15 s, Date.now() / new Date() follow the corrected time so
   every countdown, "departing in", delay and auto-complete on this PC matches the
   phone and other pilots instead of trusting a wrong system clock. */
let SERVER_CLOCK_SKEW_MS = 0;
(function installCorrectedClock() {
  const NativeDate = Date;
  const nativeNow = NativeDate.now.bind(NativeDate);
  const correctedNow = () => nativeNow() + SERVER_CLOCK_SKEW_MS;
  function CorrectedDate(...args) {
    if (!new.target) return new NativeDate(correctedNow()).toString();
    if (args.length === 0) return new NativeDate(correctedNow());
    return new NativeDate(...args);
  }
  CorrectedDate.prototype = NativeDate.prototype;
  CorrectedDate.parse = NativeDate.parse;
  CorrectedDate.UTC = NativeDate.UTC;
  CorrectedDate.now = correctedNow;
  Object.setPrototypeOf(CorrectedDate, NativeDate);
  window.Date = CorrectedDate;
  window.applyServerClock = (serverNowIso) => {
    const serverMs = NativeDate.parse(String(serverNowIso || ''));
    if (!Number.isFinite(serverMs)) return 0;
    const skew = serverMs - nativeNow();
    SERVER_CLOCK_SKEW_MS = Math.abs(skew) >= 15000 ? skew : 0;
    return SERVER_CLOCK_SKEW_MS;
  };
})();

function syncClockFromMeta(meta) {
  if (!meta || !meta.server_now_utc || typeof window.applyServerClock !== 'function') return 0;
  return window.applyServerClock(meta.server_now_utc);
}

const TAB_IDS = ['home', 'rotation', 'livemap', 'myflight', 'recap', 'myschedule', 'zrhboard', 'flightplan', 'fleet', 'news'];

const STATUS_LABEL = {
  upcoming: 'SCHEDULED',
  live: 'LIVE',
  completed: 'COMPLETED',
  cancelled: 'CANCELLED',
};

/* ---------- time display mode: airport local time (LT) or Zulu/UTC ---------- */
const TIME_MODE_KEY = 'dispatch_time_mode';
let TIME_MODE = (() => { try { return localStorage.getItem(TIME_MODE_KEY) === 'Z' ? 'Z' : 'LT'; } catch (e) { return 'LT'; } })();

function isZuluMode() { return TIME_MODE === 'Z'; }

// One clock time in the selected mode: Zulu → "HH:MMZ", LT → "HH:MM" in the airport's zone.
function showTime(iso, tz) {
  if (!iso) return 'N/A';
  return isZuluMode() ? fmtZulu(iso) : fmtTime(iso, tz || 'UTC');
}
function timeModeSuffix() { return isZuluMode() ? 'Z' : 'LT'; }
function applyTimeMode() {
  const btn = $('#tz-toggle');
  if (btn) {
    btn.textContent = isZuluMode() ? 'Z' : 'LT';
    btn.classList.toggle('is-zulu', isZuluMode());
    btn.title = isZuluMode()
      ? 'Times are shown in Zulu (UTC) — click to switch every time to airport local time (LT)'
      : 'Times are shown in airport local time (LT) — click to switch every time to Zulu (UTC)';
    btn.setAttribute('aria-pressed', isZuluMode() ? 'true' : 'false');
  }
}
function toggleTimeMode() {
  TIME_MODE = isZuluMode() ? 'LT' : 'Z';
  try { localStorage.setItem(TIME_MODE_KEY, TIME_MODE); } catch (e) { /* storage blocked */ }
  applyTimeMode();
  renderAll();
}
function renderAll() {
  try { renderChain(); } catch (e) {}
  try { renderWatch(); } catch (e) {}
  try { renderHome(); } catch (e) {}
  try { renderMyFlightPage(); } catch (e) {}
  try { renderMySchedulePage(); } catch (e) {}
  try { renderFleet(); } catch (e) {}
}

const ZRH_PREF_KEY = 'dispatch_zrh_board';
const ZRH_PREF = (() => {
  try {
    const raw = JSON.parse(localStorage.getItem(ZRH_PREF_KEY) || '{}') || {};
    return {
      view: raw.view === 'arrivals' ? 'arrivals' : 'departures',
      filter: ['all', 'now', 'time'].includes(raw.filter) ? raw.filter : 'all',
      time: typeof raw.time === 'string' ? raw.time : '',
      query: typeof raw.query === 'string' ? raw.query : '',
      carrier: ['all', 'LX', 'WK', '2L', 'CS'].includes(raw.carrier) ? raw.carrier : 'all',
    };
  } catch (e) {
    return { view: 'departures', filter: 'all', time: '', query: '', carrier: 'all' };
  }
})();
function saveZrhPrefs() {
  try {
    localStorage.setItem(ZRH_PREF_KEY, JSON.stringify({
      view: state.zrhBoardView,
      filter: state.zrhBoardTimeFilter,
      time: state.zrhBoardTimeValue || '',
      query: state.zrhBoardQuery || '',
      carrier: state.zrhBoardCarrier || 'all',
    }));
  } catch (e) { /* storage blocked */ }
}

const TRACK_STATUS_LABEL = {
  scheduled: 'scheduled',
  boarding: 'boarding',
  taxi: 'taxi',
  airborne: 'airborne',
  landed: 'landed',
  in_block: 'on blocks',
  cancelled: 'cancelled',
  diverted: 'diverted',
};

const TRACKER_HINTS = {
  elevatex: 'Live ElevateX feed · actual AIBT revises the next filed ETD.',
  volanta: 'Volanta logbook + live feed · actual block times revise the next filed ETD.',
};

// Aircraft size classification (light / medium / heavy) is kept in Dispatch's
// backend logic for turnaround buffers, service levels and equipment only —
// it is intentionally not shown in the UI.
const OUTSTATION_EXTRA = { light: 10, medium: 10, heavy: 15 };

function timingTone(code) {
  return code === 'delayed' ? 'orange' : code === 'late' ? 'red' : 'green';
}

function timingCodeForDelay(minutes) {
  const value = Number(minutes) || 0;
  if (value >= 45) return 'late';
  if (value >= 15) return 'delayed';
  return 'on_time';
}

function toneForDelay(minutes) {
  return timingTone(timingCodeForDelay(minutes));
}

function timingChip(f) {
  const timing = f?.timing;
  if (!timing) return '';
  if (f?.status === 'cancelled' || timing.code === 'cancelled') {
    return '<span class="timing-chip cancelled" title="Flight cancelled">CANCELLED</span>';
  }
  const code = ['on_time', 'delayed', 'late'].includes(timing.code) ? timing.code : 'on_time';
  const cls = code === 'on_time' ? 'on-time' : code;
  const delay = Number(timing.delay_min || 0);
  const suffix = code === 'on_time' ? '' : (delay > 0 ? ` +${delay}'` : '');
  const basisText = {
    turnaround: 'previous flight / turnaround',
    projected_live: 'live tracking ETA',
    actual_in: 'actual arrival',
    actual_on: 'actual landing',
    actual_off: 'actual departure',
    actual_out: 'actual off-blocks',
  }[timing.basis] || timing.basis || 'schedule';
  return `<span class="timing-chip ${cls}" title="Timing vs schedule - ${esc(basisText)}; ${delay} min delay">${esc(timing.label || code.toUpperCase())}${suffix}</span>`;
}

// Oval pill that fades from the timing label (ON TIME / DELAYED / LATE) to the flight status
// (SCHEDULED / ACTIVE / COMPLETED) and back again, used on Home, Flights slips and My schedule.
function statusTimingPill(f) {
  const status = f?.status || 'upcoming';
  const statusLabel = liveFlightStatusLabel(f) || STATUS_LABEL[status] || String(status).toUpperCase();
  const timing = f?.timing || {};
  const code = ['on_time', 'delayed', 'late'].includes(timing.code) ? timing.code : 'on_time';
  const timingCls = code === 'on_time' ? 'on-time' : code;
  const delay = Number(timing.delay_min || 0);
  const suffix = code === 'on_time' ? '' : (delay > 0 ? ` +${delay}'` : '');
  const timingLabel = `${timing.label || code.toUpperCase()}${suffix}`;
  if (status === 'cancelled') {
    return `<span class="st-pill st-status-cancelled st-timing-late" title="Flight cancelled"><span class="st-face">CANCELLED</span></span>`;
  }
  // One face only: the label is swapped while the pill is fully faded out, so timing and status
  // can never overlap mid-transition.
  const showStatus = Boolean(state.pillShowStatus);
  const face = showStatus ? statusLabel : timingLabel;
  return `<span class="st-pill st-status-${esc(status)} st-timing-${esc(timingCls)}${showStatus ? ' show-status' : ''}" data-st-cycle="1" data-timing="${esc(timingLabel)}" data-status="${esc(statusLabel)}" title="Timing: ${esc(timingLabel)} · Status: ${esc(statusLabel)}" aria-label="Timing ${esc(timingLabel)}, status ${esc(statusLabel)}"><span class="st-face">${esc(face)}</span></span>`;
}

// Every few seconds every cycling pill fades the current label out, swaps it (timing <-> status)
// while hidden and fades the new one in. Only one face exists, so labels never overlap.
function cycleStatusPills() {
  if (uiSuspended()) return;
  if (uiSuspended()) return;
  const pills = $$('.st-pill[data-st-cycle]');
  if (!pills.length) return;
  const target = !Boolean(state.pillShowStatus);
  pills.forEach((el) => el.classList.add('is-swapping'));
  setTimeout(() => {
    state.pillShowStatus = target;
    const current = $$('.st-pill[data-st-cycle]');
    current.forEach((el) => {
      const face = el.querySelector('.st-face');
      if (face) face.textContent = target ? (el.dataset.status || '') : (el.dataset.timing || '');
      el.classList.toggle('show-status', target);
    });
    requestAnimationFrame(() => {
      $$('.st-pill[data-st-cycle]').forEach((el) => {
        if (el.isConnected) el.classList.remove('is-swapping');
      });
    });
  }, 230);
}
setInterval(cycleStatusPills, 3600);

// Callsign for a flight: the filed callsign, else derived from the flight number
// (LX158 → SWR158, WK215P → EDW215P, 2L123 → OAW123, CS444 → CSW444).
function flightCallsignLabel(f) {
  const cs = String((f && f.callsign) || '').trim().toUpperCase();
  if (cs) return cs;
  const raw = String((f && f.flight_number) || '').trim().toUpperCase().replace(/\s+/g, '');
  const m = /^(LX|WK|2L|SWR|EDW|OAW|CSW|CS)(\d.*)$/.exec(raw);
  if (!m) return '';
  const prefix = { LX: 'SWR', WK: 'EDW', '2L': 'OAW', SWR: 'SWR', EDW: 'EDW', OAW: 'OAW', CSW: 'CSW', CS: 'CSW' }[m[1]];
  return `${prefix}${m[2]}`;
}

// Big flight number on the strip that fades to the callsign (e.g. LX158 ↔ SWR47ZE)
// and back.  The widest of the two reserves the width (ghost face) so the layout
// never shifts while cycling.
function flightCycleHtml(f) {
  const flightNo = String((f && f.flight_number) || '').trim();
  const callsign = flightCallsignLabel(f);
  const alt = callsign && callsign.toLowerCase() !== flightNo.toLowerCase() ? callsign : '';
  if (!alt) {
    return `<span class="flt-cycle flt-cycle--single"><span class="flt-face">${esc(flightNo)}</span></span>`;
  }
  const face = state.fltFaceB ? alt : flightNo;
  const widest = flightNo.length >= alt.length ? flightNo : alt;
  return `<span class="flt-cycle" data-flt-cycle data-a="${esc(flightNo)}" data-b="${esc(alt)}" title="Flight number ${esc(flightNo)} · Callsign ${esc(alt)}"><span class="flt-face">${esc(face)}</span><span class="flt-ghost" aria-hidden="true">${esc(widest)}</span></span>`;
}

function cycleFlightFaces() {
  if (uiSuspended()) return;
  if (uiSuspended()) return;
  const els = $$('.flt-cycle[data-flt-cycle]');
  if (!els.length) return;
  state.fltFaceB = !state.fltFaceB;
  els.forEach((el) => el.classList.add('is-swapping'));
  setTimeout(() => {
    $$('.flt-cycle[data-flt-cycle]').forEach((el) => {
      const face = el.querySelector('.flt-face');
      if (face) face.textContent = state.fltFaceB ? (el.dataset.b || '') : (el.dataset.a || '');
      requestAnimationFrame(() => {
        if (el.isConnected) el.classList.remove('is-swapping');
      });
    });
  }, 260);
}
setInterval(cycleFlightFaces, 3600);

const DEFAULT_FORM_HINT = 'Enter the departure date and time in Zulu (UTC) on the 24-hour clock — SimBrief reads Zulu time. Flight number, callsign, airports, filed time, aircraft and equipment are sent to SimBrief; filed flights open on My schedule.';

const EVENT_LABEL = {
  filed: 'Filed',
  updated: 'Amended',
  chain_recalc: 'ETD revised',
  restored: 'Restored',
  released: 'Released',
  release_void: 'Release voided',
};

const TRACK_FIELD_TITLES = {
  AOBT: 'Actual off-block time',
  ATOT: 'Actual take-off time',
  ALDT: 'Actual landing time',
  AIBT: 'Actual in-block time',
};

const state = {
  meta: null,
  settings: null,
  flights: [],
  filingFloor: null,
  filingFloors: [],
  tracker: { name: 'elevatex', events: [], error: null },
  gsx: null,
  gsxSig: '',
  gsxGateSyncing: false,
  gsxGateApplied: (() => {
    try { return JSON.parse(localStorage.getItem('lx_gsx_gate_applied') || '{}') || {}; } catch { return {}; }
  })(),
  filingBusy: false,
  mfHoldUntil: 0,
  mfMapHover: false,
  mfView: 'overview',  // My flight section: overview | departure | arrival
  fleetView: 'list',   // Fleet section: list | map | maintenance
  pillShowStatus: false, // shared face state for fading timing/status pills
  fltFaceB: false,     // shared face state for flight-number / callsign fade on flight strips
  mfPerfPick: {},      // My flight PERF selected runway per flight/side
  selectedId: null,
  chainFilter: '',
  chainStatus: 'all',   // Flights list filter: all | live | upcoming | completed
  detailOpen: {},
  detailTab: '',        // (legacy) flight details tab memory
  planFetch: {},        // flight id -> true while the SimBrief OFP plan is being fetched
  planTried: {},        // flight id -> next allowed plan fetch attempt (ms, backed off)
  planTries: {},        // flight id -> consecutive failed plan fetch attempts
  simbriefGen: null,    // { fid, startedAt, tries } while waiting for SimBrief generate & auto-import
  simbriefGenTimer: null,
  ofpImportNotice: null, // {fid, ok, text} confirmation/error shown by the SimBrief import buttons
  watchTab: 'live',     // Flights tracker detail tab: live | weather | connections
  watchDropOpen: { data: true, graph: false, more: false },
  recapId: null,        // Completed flight shown on the Flight recap page
  recapReturnTab: 'rotation',
  recapCache: {},       // flight id -> { at, data } for /api/flights/{id}/recap
  recapLoading: {},
  weatherSide: 'arrival', // Flights Weather tab: arrival | departure (auto-fades between the two)
  fdUnits: 0,           // Live Flight data units face: 0 = ft / km/h, 1 = m / mph (auto-fades)
  myFlightId: null,     // selected flight on the My flight page
  followFlightId: null, // desktop-followed live flight (locks map + phone alerts)
  metarData: {},        // icao -> full /api/metar?station= payload
  metarPending: {},     // icao -> true while the station weather is being fetched
  releaseId: null,
  releasePdf: null,
  releaseMode: 'release',
  briefingMarks: null,
  editingId: null,
  activeTab: 'home',
  heroStatsPeriod: 'week',
  heroCycleIndex: 0,
  heroCycleTimer: null,
  homeTz: 'UTC',
  homeBases: ['LSZH', 'LSGG'],
  polling: false,
  update: null,
  lastTrackerError: null,
  trackerAlertDismissedKey: null,
  simPaused: false,
  simDetected: true,
  autofillImportedFlight: '',
  aircraftPickerOpen: false,
  aircraftPickerAirline: 'all',
  aircraftPickerQuery: '',
  metar: null,
  simbriefPreview: null,
  airports: {},
  airportsByIata: {},
  detailsByIcao: {},
  detailsPromises: {},
  runwaysByIcao: {},
  pickerTimers: {},
  pickerSeq: {},
  pickerActive: {},
  pickerResults: {},
  stationMetar: {},
  fleetCategory: 'all',
  fleetAirline: 'all',
  fleetQuery: '',
  profileReg: null,
  profileTab: 'overview',
  profileHydrating: false,
  registerResults: [],
  registerPreview: null,
  registerManual: false,
  registerBusy: false,
  registerSeq: 0,
  registerSearchTimer: null,
  authMode: 'login',
  authBusy: false,
  appStarted: false,
  homeRevealInit: false,
  scheduleReg: null,
  zrhBoard: null,
  zrhBoardView: ZRH_PREF.view,
  zrhBoardLoading: false,
  zrhBoardError: '',
  zrhBoardLastFetch: 0,
  zrhBoardTimeFilter: ZRH_PREF.filter,
  zrhBoardTimeValue: ZRH_PREF.time,
  zrhBoardQuery: ZRH_PREF.query || '',
  zrhBoardCarrier: ZRH_PREF.carrier || 'all',
  newsFeed: null,
  newsLoading: false,
  newsError: '',
  newsLastFetch: 0,
  newsAirline: 'swiss',
  newsArticleUrl: '',
  homeNewsIndex: 0,
  homeWeatherIndex: 0,
  homeWeatherMode: 'now',
  homeWeatherTimer: null,
  homeWeatherInfoTimer: null,
  homeWeatherLineTimer: null,
  homeWeatherLineVariant: 0,
  homeWeatherLineSwapTimers: [],
  homeWeatherAt: 0,          // last fully successful home weather load
  homeWeatherAtFail: 0,      // last failed attempt (retried sooner than a normal refresh)
  homeWeatherLoading: false,
  homeWeatherRetryTimer: null,
  heroStatsSig: '',
  gateSuggestion: null,
  gateSuggestionKey: '',
  gateSuggestionTimer: null,
  autofillSuggestion: null,
  autofillSuggestionKey: '',
  autofillSuggestionTimer: null,
  autofillDismissedKey: '',
  offBlockSeen: {},
};

/* ---------- helpers ---------- */

const esc = (value) =>
  String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));

async function api(path, options = {}) {
  const { timeout = 30000, ...fetchOptions } = options || {};
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  let res;
  try {
    res = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      ...fetchOptions,
      signal: fetchOptions.signal || controller.signal,
    });
  } catch (err) {
    if (err && err.name === 'AbortError') throw new Error(`Request timed out: ${path}`);
    throw err;
  } finally {
    clearTimeout(timer);
  }
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) {
    const detail = data && (data.detail || data.message);
    throw new Error(typeof detail === 'string' ? detail : `${res.status} ${res.statusText}`);
  }
  return data;
}

function clientLog(level, message, detail = '') {
  try {
    const body = JSON.stringify({
      level: String(level || 'INFO'),
      message: String(message || '').slice(0, 500),
      detail: String(detail || '').slice(0, 3000),
      url: `${location.pathname}${location.hash}`,
    });
    fetch('/api/client-log', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body,
      keepalive: true,
    }).catch(() => {});
  } catch { /* logging must never break the UI */ }
}
window.addEventListener('error', (ev) => {
  clientLog('ERROR', 'JS error', `${ev.message || 'error'} @ ${ev.filename || ''}:${ev.lineno || 0}:${ev.colno || 0}`);
});
window.addEventListener('unhandledrejection', (ev) => {
  const r = ev.reason;
  clientLog('ERROR', 'Unhandled promise rejection', String((r && (r.stack || r.message)) || r));
});

function toast(message, kind = 'error') {
  const host = $('#toasts');
  if (!host) return;
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = message;
  host.appendChild(el);
  setTimeout(() => el.classList.add('out'), 4200);
  setTimeout(() => el.remove(), 4700);
}

function fmtTime(iso, tz) {
  if (!iso) return '--:--';
  try {
    return new Intl.DateTimeFormat('en-GB', {
      timeZone: tz || 'UTC', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    }).format(new Date(iso));
  } catch {
    return '--:--';
  }
}

function fmtClockUtc(iso) {
  if (!iso) return '--:--:--';
  try {
    return new Intl.DateTimeFormat('en-GB', {
      timeZone: 'UTC', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
    }).format(new Date(iso));
  } catch {
    return '--:--:--';
  }
}

/* UTC in aviation form: 0430Z */
function fmtZulu(iso) {
  if (!iso) return '----Z';
  return `${fmtTime(iso, 'UTC').replace(':', '')}Z`;
}

/* UTC with a colon for detailed time display: 04:30Z */
function fmtZ(iso) {
  return iso ? `${fmtTime(iso, 'UTC')}Z` : '--:--Z';
}

function dateInTz(iso, tz) {
  if (!iso) return '';
  try {
    return new Intl.DateTimeFormat('en-CA', {
      timeZone: tz || 'UTC', year: 'numeric', month: '2-digit', day: '2-digit',
    }).format(new Date(iso));
  } catch {
    return '';
  }
}

// Keep "today" current in long-running sessions (across midnight) so the Home page and
// the flight form never default to yesterday's date.
let _todayFmtCache = null;
function refreshToday() {
  if (!state.meta) return '';
  const tz = state.meta.home?.tz || 'UTC';
  let today = '';
  try {
    if (!_todayFmtCache || _todayFmtCache.tz !== tz) {
      _todayFmtCache = {
        tz,
        fmt: new Intl.DateTimeFormat('en-CA', {
          timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit',
        }),
      };
    }
    today = _todayFmtCache.fmt.format(new Date());
  } catch (e) {
    today = state.meta.today || '';
  }
  if (today) {
    const prev = state.meta.today;
    state.meta.today = today;
    if (prev && prev !== today) {
      const dateEl = document.querySelector('#f-date');
      if (dateEl && dateEl.value === prev && !state.editingId) dateEl.value = today;
    }
  }
  return today;
}

function shortDateInTz(iso, tz) {
  if (!iso) return '';
  try {
    return new Intl.DateTimeFormat('en-GB', {
      timeZone: tz || 'UTC', day: '2-digit', month: 'short',
    }).format(new Date(iso));
  } catch {
    return '';
  }
}

function formatDay(today) {
  if (!today) return '';
  try {
    return new Intl.DateTimeFormat('en-GB', {
      weekday: 'short', day: '2-digit', month: 'short', year: 'numeric', timeZone: 'UTC',
    }).format(new Date(`${today}T12:00:00Z`));
  } catch {
    return today;
  }
}

function tzOffsetMinutes(date, tz) {
  const dtf = new Intl.DateTimeFormat('en-US', {
    timeZone: tz, hour12: false, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  });
  const parts = Object.fromEntries(dtf.formatToParts(date).map((p) => [p.type, p.value]));
  const hour = parts.hour === '24' ? 0 : Number(parts.hour);
  return Date.UTC(
    Number(parts.year), Number(parts.month) - 1, Number(parts.day),
    hour, Number(parts.minute), Number(parts.second),
  ) - date.getTime();
}

/* Zulu/UTC date input + HH:MM -> UTC ISO string (Z). */
function zuluInputToIso(date, time) {
  if (!date || !time) return null;
  const t = normalizeTime24(time) || String(time).trim();
  const naive = Date.parse(`${date}T${t}:00Z`);
  if (Number.isNaN(naive)) return null;
  return new Date(naive).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function utcTodayIso() {
  return new Date().toISOString().slice(0, 10);
}

/* Origin-local date + HH:MM (LT) -> UTC ISO string (Z). */
function localToUtcIso(date, time, tz) {
  if (!date || !time) return null;
  const naive = Date.parse(`${date}T${time}:00Z`);
  if (Number.isNaN(naive)) return null;
  try {
    const offset = tzOffsetMinutes(new Date(naive), tz || 'UTC');
    return new Date(naive - offset).toISOString().replace(/\.\d{3}Z$/, 'Z');
  } catch {
    return null;
  }
}

function fmtDur(ms) {
  const total = Math.max(0, Math.round(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

/* ---------- colour theme: SWISS Dispatch is dark only (no light-mode toggle) ---------- */

function applyTheme() {
  document.documentElement.dataset.theme = 'dark';
  // Drop any legacy light-mode preference from older builds.
  try { localStorage.removeItem('dispatch_theme'); } catch (e) { /* storage blocked */ }
}

/* ---------- idle CPU saver: pause timers & CSS animations while the window is minimised/hidden ---------- */

let windowSuspended = false;
// Long-lived UI intervals registered here are fully cleared while the window is minimised
// or hidden (reduced mode) and restarted on return, so the WebView does no timer wakeups.
const appIntervals = [];
function appInterval(fn, ms) {
  const entry = { fn, ms, id: null };
  entry.tick = () => { if (uiSuspended()) return; try { fn(); } catch (e) { /* ignore */ } };
  entry.id = setInterval(entry.tick, ms);
  appIntervals.push(entry);
  return entry;
}
function suspendAppIntervals() {
  appIntervals.forEach((entry) => { if (entry.id != null) { clearInterval(entry.id); entry.id = null; } });
}
function resumeAppIntervals() {
  appIntervals.forEach((entry) => {
    if (entry.id == null) entry.id = setInterval(entry.tick, entry.ms);
  });
}
function reportWindowReduced(minimized) {
  try {
    fetch('/api/window-state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ minimized: Boolean(minimized) }),
      keepalive: true,
    }).catch(() => {});
  } catch { /* ignore */ }
}

function uiSuspended() {
  return windowSuspended || document.hidden;
}

function syncSuspendedUi() {
  document.body.classList.toggle('is-suspended', uiSuspended());
  // Stop the music progress ticker in reduced mode too (CSS pauses the marquee automatically).
  try { musicUpdateProgressTimer(); } catch (e) { /* music player not ready yet */ }
}

function resumeUiWork() {
  // Catch up immediately when the window becomes visible again.
  updateClocks();
  tickCountdowns();
  if (state.appStarted) {
    setTimeout(() => {
      if (uiSuspended()) return;
      loadMetar().catch(() => {});
      loadGsxStatus().catch(() => {});
      poll();
    }, 300);
  }
}

function releaseAllMaps() {
  // Free every Leaflet/Protomaps map while the window is minimised or hidden.
  destroyHomeFlightMap();
  destroyLiveTabMap();
  destroyMyFlightRouteMap();
  destroyFleetMap();
}

function restoreActiveTabMaps() {
  if (uiSuspended()) return;
  const tab = state.activeTab;
  if (tab === 'home') {
    if (typeof LIVE_MAP.syncMapVisibility === 'function') LIVE_MAP.syncMapVisibility();
  } else if (tab === 'livemap') {
    renderLiveMapTab();
  } else if (tab === 'myflight') {
    if ((state.mfView || 'overview') !== 'overview') return;
    const picked = pickMyFlight();
    if (picked) updateMyFlightRouteMap(withEffectiveStatus(picked));
  } else if (tab === 'fleet') {
    if (state.fleetView === 'map') renderFleet();
  }
}

function setWindowSuspended(suspended) {
  const next = Boolean(suspended);
  if (windowSuspended === next) return;
  windowSuspended = next;
  syncSuspendedUi();
  if (uiSuspended()) {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    suspendAppIntervals();
    releaseAllMaps();
  } else {
    resumeAppIntervals();
    resumeUiWork();
    restoreActiveTabMaps();
  }
  // Tell the backend so the mobile relay worker also slows down in reduced mode.
  reportWindowReduced(uiSuspended());
}

// The desktop shell (desktop.py / WebView2) sends this when the window is minimised/restored.
window.addEventListener('dispatch:window-state', (ev) => {
  setWindowSuspended(Boolean(ev.detail && ev.detail.minimized));
});
document.addEventListener('visibilitychange', () => {
  syncSuspendedUi();
  if (uiSuspended()) {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    suspendAppIntervals();
    releaseAllMaps();
  } else {
    resumeAppIntervals();
    resumeUiWork();
    restoreActiveTabMaps();
  }
  reportWindowReduced(uiSuspended());
});

const clockFormatters = new Map();
function clockFormatter(tz) {
  let fmt = clockFormatters.get(tz);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat('en-GB', {
      timeZone: tz, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
    });
    clockFormatters.set(tz, fmt);
  }
  return fmt;
}

function updateClocks() {
  if (uiSuspended()) return;
  const now = new Date();
  const utc = $('#clock-utc');
  const local = $('#clock-local');
  if (utc) utc.textContent = clockFormatter('UTC').format(now);
  if (local) local.textContent = clockFormatter(state.homeTz || 'UTC').format(now);
}

/* ---------- tabs ---------- */

function setTab(tab, { push = true } = {}) {
  if (!TAB_IDS.includes(tab)) tab = 'home';
  const prevTab = state.activeTab;
  const changed = prevTab !== tab;
  state.activeTab = tab;
  if (tab !== 'rotation') stopWatchCycle();
  if (tab !== 'rotation' && tab !== 'myflight') stopWeatherCycle();
  $$('.tab-panel').forEach((el) => el.classList.toggle('active', el.id === `tab-${tab}`));
  $$('.nav-tab').forEach((btn) => {
    const on = btn.dataset.tab === tab;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  if (push) {
    try { history.replaceState(null, '', `#${tab}`); } catch { /* ignore */ }
  }
  // Only keep the map of the currently visible tab alive: dispose the Home map and the
  // other tab maps when leaving them (they recreate lazily when opened again). This keeps
  // hidden Leaflet tile canvases/DOM out of RAM.
  if (tab !== 'home') destroyHomeFlightMap();
  if (tab !== 'livemap') destroyLiveTabMap();
  if (tab !== 'myflight') destroyMyFlightRouteMap();
  if (tab !== 'fleet') destroyFleetMap();
  if (changed) {
    // Release heavy hidden-tab DOM/images/charts; each tab rebuilds from state when reopened.
    if (prevTab === 'fleet') { const el = $('#fleet-board'); if (el) el.innerHTML = ''; }
    if (prevTab === 'livemap') { const el = $('#lv-card'); if (el) { el.innerHTML = ''; el.dataset.html = ''; } }
    if (prevTab === 'recap') { const el = $('#recap-page'); if (el) el.innerHTML = '<div class="empty">Select a completed flight from Flights or My schedule to view its recap.</div>'; }
    if (prevTab === 'myflight') {
      const el = $('#myflight-page'); if (el) { el.innerHTML = ''; el.dataset.rendered = '0'; }
      const rw = $('#myflight-route-wrap'); if (rw) rw.hidden = true;
    }
    if (prevTab === 'rotation') { const el = $('#watch-body'); if (el) el.innerHTML = ''; }
    if (prevTab === 'zrhboard') { const el = $('#zrh-board-list'); if (el) el.innerHTML = ''; }
    if (prevTab === 'myschedule') { const el = $('#myschedule-page'); if (el) el.innerHTML = ''; }
  }
  try { window.dispatchEvent(new Event('lx-tab-change')); } catch { /* ignore */ }
  if (tab === 'home') {
    renderHome();
    refreshLiveMapAfterFlights();
    if (!state.newsLoading && Date.now() - (state.newsLastFetch || 0) > 60000) loadNews();
  }
  if (tab === 'flightplan') { updateTypeField(); updateEtdHint(); checkLiveFlightAutofill(); }
  if (tab === 'livemap') renderLiveMapTab();
  if (tab === 'rotation') { renderChain(); renderWatch(); }
  if (tab === 'myflight') renderMyFlightPage();
  if (tab === 'recap') {
    const rf = state.recapId ? findFlight(state.recapId) : null;
    if (!rf || rf.status !== 'completed') {
      if (changed) setTab(state.recapReturnTab || 'rotation', { push });
      return;
    }
    renderRecapPage();
  }
  if (tab === 'myschedule') renderMySchedulePage();
  if (tab === 'zrhboard') {
    renderZrhBoard();
    if (!state.zrhBoardLoading && Date.now() - (state.zrhBoardLastFetch || 0) > 60000) loadZrhBoard();
  }
  if (tab === 'fleet') renderFleet();
  if (tab === 'news') {
    renderNewsPage();
    if (!state.newsLoading && Date.now() - (state.newsLastFetch || 0) > 60000) loadNews();
  }
  if (changed) window.scrollTo({ top: 0, behavior: 'auto' });
  if (tab === 'home' && changed) {
    try { if (typeof LIVE_MAP.syncMapVisibility === 'function') LIVE_MAP.syncMapVisibility(); } catch { /* ignore */ }
  }
}

/* ---------- home-base weather tab ---------- */

const WEATHER_DETAIL_HOLD_MS = 3200;
let weatherDetailTimer = null;
let weatherDetailSwap = null;

function weatherIcon(condition) {
  const cloudPath = 'M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z';
  const cloud = (transform, cls) => `<g transform="${transform}" class="${cls}"><path d="${cloudPath}"/></g>`;
  const svg = (inner) => `<svg viewBox="0 0 64 64" fill="none" aria-hidden="true">${inner}</svg>`;
  const sunRays = (cx, cy, from, to, count = 8, width = 3) => {
    const rays = [];
    for (let i = 0; i < count; i += 1) {
      const a = (Math.PI * 2 * i) / count;
      const x1 = cx + Math.cos(a) * from;
      const y1 = cy + Math.sin(a) * from;
      const x2 = cx + Math.cos(a) * to;
      const y2 = cy + Math.sin(a) * to;
      rays.push(`M${x1.toFixed(1)} ${y1.toFixed(1)}L${x2.toFixed(1)} ${y2.toFixed(1)}`);
    }
    return `<g class="wi-ray" stroke-width="${width}" stroke-linecap="round"><path d="${rays.join(' ')}"/></g>`;
  };
  switch (condition) {
    case 'clear':
      return svg(`
        ${sunRays(32, 32, 18.5, 25.5, 8, 3.4)}
        <circle class="wi-sun" cx="32" cy="32" r="12"/>
        <circle class="wi-sun-core" cx="32" cy="32" r="7.5" opacity=".55"/>`);
    case 'partly_cloudy':
      return svg(`
        ${sunRays(23, 20, 13.5, 19, 6, 3)}
        <circle class="wi-sun" cx="23" cy="20" r="8.5"/>
        <circle class="wi-sun-core" cx="23" cy="20" r="5" opacity=".55"/>
        ${cloud('translate(14 17) scale(1.72)', 'wi-cloud')}`);
    case 'cloudy':
      return svg(`
        ${cloud('translate(4 8) scale(1.3)', 'wi-cloud-back')}
        ${cloud('translate(14 19) scale(1.72)', 'wi-cloud')}`);
    case 'overcast':
      return svg(`
        ${cloud('translate(4 10) scale(1.35)', 'wi-cloud')}
        ${cloud('translate(13 20) scale(1.72)', 'wi-cloud-dark')}`);
    case 'rain':
      return svg(`
        ${cloud('translate(13 7) scale(1.72)', 'wi-cloud-dark')}
        <g class="wi-rain" stroke-width="3.4" stroke-linecap="round">
          <path d="M25 45.5 22.4 53.5"/><path d="M34 45.5 31.4 53.5"/><path d="M43 45.5 40.4 53.5"/>
        </g>`);
    case 'drizzle':
      return svg(`
        ${cloud('translate(13 7) scale(1.72)', 'wi-cloud-dark')}
        <g class="wi-rain" stroke-width="3.2" stroke-linecap="round">
          <path d="M25.5 47v3.5"/><path d="M34.5 47v3.5"/><path d="M43.5 47v3.5"/>
        </g>`);
    case 'snow':
      return svg(`
        ${cloud('translate(13 6) scale(1.72)', 'wi-cloud-dark')}
        <g class="wi-snow" stroke-width="2.4" stroke-linecap="round">
          <path d="M24 45.5v6M21.4 47l5.2 3M26.6 47l-5.2 3"/>
          <path d="M41 45v6M38.4 46.5l5.2 3M43.6 46.5l-5.2 3"/>
          <path d="M32.5 52v5M30.2 53.2l4.6 2.6M34.8 53.2l-4.6 2.6"/>
        </g>`);
    case 'thunderstorm':
      return svg(`
        ${cloud('translate(13 6) scale(1.72)', 'wi-cloud-dark')}
        <path class="wi-bolt" d="M35 34 25.5 49.5h6.6L29.5 60l10.2-15h-6.9L35 34Z"/>`);
    case 'fog':
      return svg(`
        ${cloud('translate(15 4) scale(1.55)', 'wi-cloud')}
        <g class="wi-fog" stroke-width="3.4" stroke-linecap="round">
          <path d="M10 39h44"/><path d="M16 46.5h32"/><path d="M11 54h42"/>
        </g>`);
    case 'mist':
    case 'haze':
      return svg(`
        <circle class="wi-sun" cx="32" cy="22" r="8.5" opacity=".85"/>
        <circle class="wi-sun-core" cx="32" cy="22" r="5" opacity=".4"/>
        <g class="wi-fog" stroke-width="3.4" stroke-linecap="round">
          <path d="M10 38h44"/><path d="M15 45.5h34"/><path d="M11 53h42"/>
        </g>`);
    default:
      return svg(`
        ${cloud('translate(13 14) scale(1.72)', 'wi-cloud')}`);
  }
}

function weatherNumber(value, digits = 1) {
  const n = Number(value);
  if (!Number.isFinite(n)) return null;
  return Number.isInteger(n) ? String(n) : n.toFixed(digits).replace(/\.?0+$/, '');
}

function weatherDetails(w) {
  const items = [];
  if (!w) return items;
  if (w.visibility_km != null) {
    const km = Number(w.visibility_km);
    const text = km >= 9.95 && km <= 10.05 ? '10 km+' : `${weatherNumber(km)} km`;
    items.push({ k: 'Visibility', v: text });
  }
  if (w.wind_speed_kt != null) {
    const speed = Math.round(Number(w.wind_speed_kt) || 0);
    const gust = w.wind_gust_kt != null ? Math.round(Number(w.wind_gust_kt)) : null;
    if (speed === 0 && !gust) {
      items.push({ k: 'Wind', v: 'Calm' });
    } else {
      const dir = (w.wind_dir === 'VRB' || w.wind_dir == null || w.wind_dir === '')
        ? 'VRB'
        : `${String(Math.round(Number(w.wind_dir))).padStart(3, '0')}°`;
      items.push({ k: 'Wind', v: `${dir} ${speed} kt${gust ? ` G${gust}` : ''}` });
    }
  }
  if (w.qnh_hpa != null) items.push({ k: 'QNH', v: `${Math.round(Number(w.qnh_hpa))} hPa` });
  if (w.dewpoint_c != null) items.push({ k: 'Dew point', v: `${Math.round(Number(w.dewpoint_c))}°C` });
  if (w.humidity_pct != null) items.push({ k: 'Humidity', v: `${Math.round(Number(w.humidity_pct))}%` });
  const layers = Array.isArray(w.clouds) ? w.clouds.filter((l) => l && l.cover) : [];
  if (layers.length) {
    const rank = { VV: 6, OVC: 5, BKN: 4, SCT: 3, FEW: 2 };
    const names = { FEW: 'Few', SCT: 'Scattered', BKN: 'Broken', OVC: 'Overcast', VV: 'Vertical vis' };
    const primary = [...layers].sort((a, b) => (rank[b.cover] || 0) - (rank[a.cover] || 0))[0];
    let text = names[primary.cover] || primary.cover;
    if (primary.base_ft != null) text += ` ${Number(primary.base_ft).toLocaleString('en-US')} ft`;
    items.push({ k: (primary.cover === 'BKN' || primary.cover === 'OVC') ? 'Ceiling' : 'Clouds', v: text });
  } else if (['CLR', 'SKC', 'NSC', 'NCD', 'CAVOK'].includes(String(w.cloud_cover || '').toUpperCase())) {
    items.push({ k: 'Clouds', v: 'Clear' });
  }
  if (w.flight_category) items.push({ k: 'Flight cat', v: w.flight_category });
  return items;
}

function stopWeatherTicker() {
  if (weatherDetailTimer) { clearInterval(weatherDetailTimer); weatherDetailTimer = null; }
  if (weatherDetailSwap) { clearTimeout(weatherDetailSwap); weatherDetailSwap = null; }
}

function weatherDetailHtml(detail) {
  return `<span class="weather-detail"><span class="weather-detail-k">${esc(detail.k)}</span><span class="weather-detail-v">${esc(detail.v)}</span></span>`;
}

function startWeatherTicker(details) {
  stopWeatherTicker();
  const slot = $('#weather-detail-slot');
  if (!slot) return;
  const list = details.length ? details : [{ k: 'Weather', v: 'No data' }];
  let index = 0;
  slot.innerHTML = weatherDetailHtml(list[0]);
  slot.firstElementChild?.classList.add('enter');
  if (list.length < 2) return;
  weatherDetailTimer = setInterval(() => {
    if (uiSuspended()) return;
    const old = slot.querySelector('.weather-detail');
    if (old) {
      old.classList.remove('enter');
      old.classList.add('leave');
    }
    weatherDetailSwap = setTimeout(() => {
      weatherDetailSwap = null;
      index = (index + 1) % list.length;
      slot.innerHTML = weatherDetailHtml(list[index]);
      slot.firstElementChild?.classList.add('enter');
    }, 270);
  }, WEATHER_DETAIL_HOLD_MS);
}

function renderWeather(data) {
  const box = $('#weather-tab');
  if (!box) return;
  const icon = $('#weather-icon');
  const temp = $('#weather-temp');
  const cond = $('#weather-cond');
  const station = data.station || state.meta?.home?.icao || 'LSZH';
  const w = data.weather;
  if (w && data.raw) {
    box.classList.remove('has-error');
    if (icon) icon.innerHTML = weatherIcon(w.condition);
    if (temp) temp.textContent = w.temperature_c == null ? '--°C' : `${Math.round(Number(w.temperature_c))}°C`;
    if (cond) cond.textContent = `${station} · ${w.label || 'Weather'}`;
    const details = weatherDetails(w);
    const summary = [
      `${station}: ${temp?.textContent || ''}`,
      w.label,
      ...details.map((d) => `${d.k} ${d.v}`),
    ].filter(Boolean).join('. ');
    box.setAttribute('aria-label', summary);
    box.title = `METAR ${station} · observed ${data.observed_at ? fmtZulu(data.observed_at) : 'n/a'}${data.stale ? ' · cached (refresh failed)' : ''}\n${data.raw}`;
    startWeatherTicker(details);
  } else {
    box.classList.add('has-error');
    if (icon) icon.innerHTML = weatherIcon('unknown');
    if (temp) temp.textContent = '--°C';
    if (cond) cond.textContent = `${station} · Unavailable`;
    box.title = data.error || 'METAR unavailable';
    box.setAttribute('aria-label', `${station} weather unavailable: ${data.error || 'no data'}`);
    startWeatherTicker([{ k: 'Weather', v: 'No data' }]);
  }
}

async function loadMetar({ force = false } = {}) {
  const box = $('#weather-tab');
  if (!box) return;
  if (uiSuspended() && !force) return;
  try {
    const data = await api(`/api/metar${force ? '?force=true' : ''}`);
    if (data && data.weather) {
      state.metar = data;
      renderWeather(data);
    } else if (!(state.metar && state.metar.weather)) {
      // No good report on screen yet: show the error state once; a good one is never replaced.
      state.metar = data;
      renderWeather(data || { station: state.meta?.home?.icao || 'LSZH', raw: null, weather: null, error: 'unavailable' });
    }
  } catch (e) {
    if (state.metar && state.metar.weather) return; // keep the last good report on screen
    state.metar = null;
    renderWeather({
      station: state.meta?.home?.icao || 'LSZH',
      raw: null,
      weather: null,
      error: e.message,
    });
  }
}

function findFlight(id) {
  return (state.flights || []).find((f) => f.id === Number(id));
}

function selectedFlight() {
  return findFlight(state.selectedId) || null;
}

function rememberAirport(ap) {
  if (!ap || !ap.icao) return null;
  const code = String(ap.icao).toUpperCase();
  const rec = { ...(state.airports[code] || {}), ...ap, icao: code };
  state.airports[code] = rec;
  if (rec.iata) state.airportsByIata[String(rec.iata).toUpperCase()] = rec;
  return rec;
}

function airportByIcao(icao) {
  if (!icao) return null;
  return state.airports[String(icao).trim().toUpperCase()] || null;
}

function airportByCode(code) {
  if (!code) return null;
  const upper = String(code).trim().toUpperCase();
  return state.airports[upper] || state.airportsByIata[upper] || null;
}

function locationLabel(icao, fallback = {}) {
  const ap = airportByIcao(icao) || {};
  const iata = fallback.iata || ap.iata || '';
  const name = fallback.name || ap.name || '';
  const code = iata && iata !== icao ? `${iata} (${icao})` : icao;
  return name ? `${code} · ${name}` : code;
}

/* ---------- airport search pickers & runway lookups ---------- */

const AIRPORT_PICKERS = ['origin', 'dest', 'alternate'];

function pickerEls(which) {
  const map = {
    origin: ['#f-origin', '#f-origin-search', '#f-origin-suggest', '#f-origin-picked'],
    dest: ['#f-dest', '#f-dest-search', '#f-dest-suggest', '#f-dest-picked'],
    alternate: ['#f-alternate', '#f-alternate-search', '#f-alternate-suggest', '#f-alternate-picked'],
  }[which];
  if (!map) return {};
  return { hidden: $(map[0]), search: $(map[1]), suggest: $(map[2]), picked: $(map[3]) };
}

function airportPickedText(ap) {
  if (!ap || !ap.icao) return '';
  const name = ap.name || '';
  const place = [ap.city, ap.country].filter(Boolean).join(', ');
  const codes = ap.iata ? `${ap.iata} / ${ap.icao}` : ap.icao;
  return [name, place].filter(Boolean).join(' · ') + ` (${codes})`;
}

async function ensureAirportDetails(icao) {
  const code = String(icao || '').trim().toUpperCase();
  if (!code) return null;
  if (state.detailsByIcao[code]) return state.detailsByIcao[code];
  if (state.detailsPromises[code]) return state.detailsPromises[code];
  const promise = api(`/api/airports/${encodeURIComponent(code)}`)
    .then((data) => {
      const airport = rememberAirport(data.airport);
      const canonical = airport ? airport.icao : code;
      state.runwaysByIcao[canonical] = data.runways || [];
      const details = { ...data, airport };
      state.detailsByIcao[code] = details;
      state.detailsByIcao[canonical] = details;
      return details;
    })
    .catch((e) => {
      delete state.detailsPromises[code];
      throw e;
    });
  state.detailsPromises[code] = promise;
  return promise;
}

function populateRunwaySelect(select, runways) {
  if (!select) return;
  const desired = String(select.dataset.desired || '').trim().toUpperCase();
  const ends = [];
  for (const rwy of runways || []) {
    const length = rwy.length_ft != null ? `${Number(rwy.length_ft).toLocaleString('en-US')} ft` : '';
    const surface = rwy.surface ? ` · ${esc(rwy.surface)}` : '';
    const pair = rwy.le_ident && rwy.he_ident
      ? `${rwy.le_ident}/${rwy.he_ident}`
      : (rwy.le_ident || rwy.he_ident || '');
    for (const ident of [rwy.le_ident, rwy.he_ident]) {
      if (!ident) continue;
      ends.push({
        ident: String(ident).toUpperCase(),
        label: `${ident} — RWY ${pair}${length ? ` · ${length}` : ''}${surface}`,
      });
    }
  }
  const options = ['<option value="">AUTO</option>'];
  const seen = new Set();
  for (const end of ends) {
    if (seen.has(end.ident)) continue;
    seen.add(end.ident);
    options.push(`<option value="${esc(end.ident)}">${esc(end.label)}</option>`);
  }
  if (desired && !seen.has(desired)) {
    options.splice(1, 0, `<option value="${esc(desired)}">${esc(desired)} (SimBrief)</option>`);
  }
  select.innerHTML = options.join('');
  select.value = desired && [...select.options].some((o) => o.value === desired) ? desired : '';
}

async function loadRunwaysFor(which) {
  const select = which === 'origin' ? $('#f-origrwy') : which === 'dest' ? $('#f-destrwy') : null;
  if (!select) return;
  const code = String(pickerEls(which).hidden?.value || '').trim().toUpperCase();
  if (!code) {
    populateRunwaySelect(select, []);
    return;
  }
  let runways = state.runwaysByIcao[code];
  if (!runways) {
    try {
      const data = await ensureAirportDetails(code);
      runways = data?.runways || [];
      const rec = airportByIcao(code);
      const els = pickerEls(which);
      if (rec && els.picked && String(els.hidden.value || '').toUpperCase() === code) {
        els.picked.textContent = airportPickedText(rec);
      }
    } catch {
      runways = [];
    }
  }
  if (String(pickerEls(which).hidden?.value || '').trim().toUpperCase() !== code) return;
  populateRunwaySelect(select, runways);
}

function setAirportPicker(which, icao, info = null, options = {}) {
  const els = pickerEls(which);
  if (!els.hidden) return;
  const code = icao ? String(icao).trim().toUpperCase() : '';
  let rec = null;
  if (code) {
    if (info) rec = rememberAirport({ ...info, icao: info.icao || code });
    else rec = airportByCode(code);
    if (!rec) rec = rememberAirport({ icao: code, name: '' });
  }
  els.hidden.value = rec ? rec.icao : '';
  els.search.value = rec ? rec.icao : '';
  els.picked.textContent = rec ? airportPickedText(rec) : '';
  els.search.classList.toggle('has-selection', Boolean(rec && rec.name));
  closeAirportSuggestions(which);
  if (which === 'origin' || which === 'dest') {
    const select = which === 'origin' ? $('#f-origrwy') : $('#f-destrwy');
    if (select && Object.prototype.hasOwnProperty.call(options, 'desiredRunway')) {
      select.dataset.desired = String(options.desiredRunway || '').trim().toUpperCase();
    }
    loadRunwaysFor(which);
  }
  updateEtdHint();
}

function closeAirportSuggestions(which) {
  const els = pickerEls(which);
  if (!els.suggest) return;
  els.suggest.hidden = true;
  els.search?.setAttribute('aria-expanded', 'false');
}

function renderAirportSuggestions(which, airports) {
  const els = pickerEls(which);
  if (!els.suggest) return;
  state.pickerResults[which] = airports;
  state.pickerActive[which] = -1;
  if (!airports.length) {
    els.suggest.innerHTML = '<div class="ap-empty">No airports found</div>';
  } else {
    els.suggest.innerHTML = airports.map((ap, index) => {
      const place = [ap.city, ap.country].filter(Boolean).join(', ');
      return `
        <button type="button" class="ap-option" role="option" data-index="${index}">
          <span class="ap-code mono">${esc(ap.icao)}</span>
          <span class="ap-name">${esc(ap.name || '')}${ap.iata ? ` <span class="ap-iata mono">${esc(ap.iata)}</span>` : ''}</span>
          ${place ? `<span class="ap-place">${esc(place)}</span>` : ''}
        </button>`;
    }).join('');
  }
  els.suggest.hidden = false;
  els.search?.setAttribute('aria-expanded', 'true');
}

async function fetchAirportSuggestions(which, query) {
  const seq = (state.pickerSeq[which] = (state.pickerSeq[which] || 0) + 1);
  try {
    const data = await api(`/api/airports?q=${encodeURIComponent(query || '')}&limit=25`);
    if (seq !== state.pickerSeq[which]) return;
    renderAirportSuggestions(which, data.airports || []);
  } catch (e) {
    if (seq !== state.pickerSeq[which]) return;
    const els = pickerEls(which);
    if (els.suggest) {
      els.suggest.innerHTML = `<div class="ap-empty">${esc(e.message)}</div>`;
      els.suggest.hidden = false;
    }
  }
}

function chooseAirport(which, ap) {
  if (!ap) return;
  const rec = rememberAirport(ap);
  const els = pickerEls(which);
  setAirportPicker(
    which,
    rec.icao,
    rec,
    which === 'alternate' ? {} : { desiredRunway: '' },
  );
  els.search?.blur();
}

function onAirportSearchInput(which) {
  const els = pickerEls(which);
  if (!els.search) return;
  els.hidden.value = '';
  els.picked.textContent = '';
  els.search.classList.remove('has-selection');
  const query = els.search.value.trim();
  clearTimeout(state.pickerTimers[which]);
  state.pickerTimers[which] = setTimeout(() => fetchAirportSuggestions(which, query), 160);
}

function onAirportSearchKeydown(which, ev) {
  const els = pickerEls(which);
  if (!els.search) return;
  const results = state.pickerResults[which] || [];
  if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
    if (els.suggest.hidden) {
      fetchAirportSuggestions(which, els.search.value.trim());
      return;
    }
    if (!results.length) return;
    ev.preventDefault();
    const count = results.length;
    let index = state.pickerActive[which] ?? -1;
    index = ev.key === 'ArrowDown' ? (index + 1) % count : (index - 1 + count) % count;
    state.pickerActive[which] = index;
    $$('.ap-option', els.suggest).forEach((el, i) => el.classList.toggle('active', i === index));
    $$('.ap-option', els.suggest)[index]?.scrollIntoView({ block: 'nearest' });
  } else if (ev.key === 'Enter') {
    if (!els.suggest.hidden && results.length) {
      ev.preventDefault();
      const index = state.pickerActive[which] ?? 0;
      chooseAirport(which, results[index >= 0 ? index : 0]);
    }
  } else if (ev.key === 'Escape') {
    closeAirportSuggestions(which);
  }
}

async function resolvePickedAirport(which, { optional = false } = {}) {
  const els = pickerEls(which);
  if (!els.hidden) return '';
  let code = String(els.hidden.value || '').trim().toUpperCase();
  if (code) return code;
  const text = String(els.search?.value || '').trim();
  if (!text) return optional ? '' : null;
  const cached = airportByCode(text);
  if (cached) {
    setAirportPicker(which, cached.icao, cached, which === 'alternate' ? {} : { desiredRunway: '' });
    return cached.icao;
  }
  try {
    const data = await api(`/api/airports?q=${encodeURIComponent(text)}&limit=8`);
    const upper = text.toUpperCase();
    const exact = (data.airports || []).find(
      (a) => String(a.icao || '').toUpperCase() === upper
        || String(a.iata || '').toUpperCase() === upper,
    );
    if (exact) {
      setAirportPicker(which, exact.icao, exact, which === 'alternate' ? {} : { desiredRunway: '' });
      return exact.icao;
    }
  } catch { /* ignored: handled below as unresolved */ }
  if (optional) {
    setAirportPicker('alternate', '', null, {});
    return '';
  }
  return null;
}

function bindAirportPicker(which) {
  const els = pickerEls(which);
  if (!els.search) return;
  els.search.addEventListener('input', () => onAirportSearchInput(which));
  els.search.addEventListener('focus', () => {
    if (els.hidden.value) els.search.select();
    fetchAirportSuggestions(which, els.search.value.trim());
  });
  els.search.addEventListener('keydown', (ev) => onAirportSearchKeydown(which, ev));
  els.search.addEventListener('blur', () => setTimeout(() => closeAirportSuggestions(which), 140));
  els.suggest.addEventListener('mousedown', (ev) => {
    ev.preventDefault();
    const option = ev.target.closest('.ap-option');
    if (!option) return;
    const ap = (state.pickerResults[which] || [])[Number(option.dataset.index)];
    if (ap) chooseAirport(which, ap);
  });
}

/* ---------- static chrome ---------- */

function applyMetaToChrome() {
  if (state.meta && Object.prototype.hasOwnProperty.call(state.meta, 'follow_flight_id')) {
    const fid = state.meta.follow_flight_id;
    state.followFlightId = fid != null && fid !== '' ? String(fid) : null;
  }
  const meta = state.meta;
  if (!meta) return;
  state.homeTz = meta.home?.tz || state.homeTz || 'UTC';
  if (Array.isArray(meta.home_bases) && meta.home_bases.length) {
    state.homeBases = meta.home_bases.map((code) => String(code).toUpperCase());
  }
  const localLabel = $('#clock-local-label');
  if (localLabel) localLabel.textContent = `${meta.home?.iata || 'LOCAL'} LOCAL`;

  const heroName = $('#hero-name');
  if (heroName) heroName.textContent = (meta.pilot_name || '').trim() || 'Pilot';
  const heroHome = $('#hero-home');
  if (heroHome) heroHome.textContent = meta.home?.icao || 'LSZH';

  const versionEl = $('#app-version');
  if (versionEl) {
    versionEl.textContent = meta.version ? `v${meta.version}` : '';
    versionEl.title = meta.version ? `SWISS Dispatch v${meta.version}` : 'SWISS Dispatch version';
  }

  const chip = $('#pilot-chip');
  if (chip) {
    const profile = currentProfile();
    const chipName = profile.display_name || profile.full_name || 'Pilot';
    // No pilot chip on the sign-in screen: the base app carries no personal profile.
    const authPending = Boolean(state.meta?.auth?.configured && !state.meta?.auth?.authenticated && !profile.signed_in);
    chip.classList.toggle('hidden', authPending);
    const avatar = profile.photo
      ? `<img class="pilot-chip-avatar" src="${esc(profile.photo)}" alt="" />`
      : `<span class="pilot-chip-avatar is-initials" aria-hidden="true">${esc(initialsFromName(profile.full_name || chipName))}</span>`;
    chip.innerHTML = `${avatar}<span class="pilot-chip-name">${esc(chipName)}</span>`;
    chip.title = profile.signed_in
      ? `Signed in as ${profile.email || chipName} — open your pilot identity card`
      : 'Open your pilot profile';
  }
}

/* The filed time is entered in Zulu (UTC); show the equivalent origin-local time. */
function updateEtdHint() {
  const form = $('#flight-form');
  if (!form) return;
  const f = form.elements;
  const airport = airportByIcao(f.origin.value);
  const tag = $('#f-origin-tz');
  if (tag) {
    const tz = airport?.tz || 'UTC';
    const utcIso = zuluInputToIso(f.date.value, f.etd_local.value);
    if (utcIso) {
      const originLocal = fmtTime(utcIso, tz);
      const code = airport?.iata || airport?.icao || 'origin';
      tag.textContent = `${fmtZulu(utcIso)} · ${originLocal} ${code} LT`;
      tag.classList.add('zulu');
      tag.title = `${fmtZulu(utcIso)} Zulu = ${originLocal} origin local (${tz})`;
    } else {
      tag.textContent = 'Zulu (UTC)';
      tag.classList.remove('zulu');
      tag.title = 'Filed departure time is Zulu (UTC); SimBrief reads Zulu time.';
    }
  }
  updateAircraftAvailability();
}

function fleetAirlines() {
  const meta = state.meta;
  if (Array.isArray(meta?.airlines) && meta.airlines.length) return meta.airlines;
  return meta?.airline ? [meta.airline] : [];
}

function allFleetAircraft() {
  return fleetAirlines().flatMap((airline) => (airline.aircraft || []).map((ac) => ({
    ...ac,
    airline_icao: airline.icao,
    airline_iata: airline.iata,
    airline_name: airline.name,
  })));
}

function airlineDisplayName(airline) {
  return airline?.icao === 'SWR' ? 'SWISS' : (airline?.name || airline?.icao || 'Airline');
}

const FLIGHT_AIRLINE_LABELS = { SWR: 'SWISS', EDW: 'Edelweiss', OAW: 'Helvetic', CSW: 'Chair' };

// Airline ICAO from a flight number / callsign prefix (LX/WK/2L/CS + ICAO forms).
function airlineIcaoFromFlightNumber(value) {
  const s = String(value || '').toUpperCase().replace(/\s+/g, '');
  if (/^(?:WK|EDW)/.test(s)) return 'EDW';
  if (/^(?:2L|OAW|HVL)/.test(s)) return 'OAW';
  if (/^(?:CSW|CS|EIGER)/.test(s)) return 'CSW';
  if (/^(?:LX|SWR)/.test(s)) return 'SWR';
  return '';
}

function flightAirlineLabel(f) {
  const airline = f?.airline || {};
  const icao = String(airline.icao || '').toUpperCase();
  return FLIGHT_AIRLINE_LABELS[icao] || airline.name || icao || 'Airline';
}

function flightPilotName(f) {
  const name = String(f?.pilot?.name || '').trim();
  if (name) return name;
  // Local (single-pilot) mode has no shared owner name: fall back to the
  // signed-in / configured pilot display name.
  return String(
    state.meta?.auth?.user?.display_name
    || state.meta?.pilot_name
    || '',
  ).trim() || 'Pilot';
}

function currentAircraft() {
  const form = $('#flight-form');
  if (!form) return null;
  return allFleetAircraft().find((ac) => ac.reg === form.elements.aircraft.value) || null;
}

function aircraftEquipmentInfo(ac) {
  if (!ac) return { fin: '', hexcode: '', equipment: '', transponder: '', pbn: '', pounds: '0' };
  const reg = String(ac.reg || '').trim().toUpperCase();
  const fin = reg.includes('-') ? reg.split('-').pop() : reg;
  const hex = String(ac.icao24 || '').replace(/[^0-9a-f]/gi, '').toUpperCase();
  return {
    fin,
    hexcode: hex,
    equipment: String(ac.equipment || '').trim().toUpperCase() || 'SDFGHRWY',
    transponder: String(ac.transponder || '').trim().toUpperCase() || (hex ? 'LB1' : 'LB'),
    pbn: String(ac.pbn || '').trim().toUpperCase() || 'A1B1C1D1L1O1S1',
    pounds: '0',
  };
}

function aircraftEquipmentSummary(ac) {
  const eq = aircraftEquipmentInfo(ac);
  if (!ac) return 'Select an aircraft to auto-fill FIN, Mode-S, equipment, transponder and PBN.';
  const bits = [
    eq.fin ? `FIN ${eq.fin}` : '',
    eq.hexcode ? `Mode-S ${eq.hexcode}` : '',
    eq.equipment ? `Equipment ${eq.equipment}` : '',
    eq.transponder ? `Transponder ${eq.transponder}` : '',
    eq.pbn ? `PBN ${eq.pbn}` : '',
    'units KG',
  ].filter(Boolean);
  return `Auto-filled from ${ac.reg}: ${bits.join(' · ')}`;
}

function normalizeTime24(value) {
  const raw = String(value ?? '').trim();
  if (!raw) return '';
  const compact = raw.replace(/\s+/g, '').replace(/[h.]/gi, ':');
  let hour = NaN;
  let minute = NaN;
  if (/^\d{1,2}:\d{2}$/.test(compact)) {
    const parts = compact.split(':');
    hour = Number(parts[0]);
    minute = Number(parts[1]);
  } else if (/^\d{3,4}$/.test(compact)) {
    minute = Number(compact.slice(-2));
    hour = Number(compact.slice(0, -2));
  } else {
    return null;
  }
  if (!Number.isInteger(hour) || !Number.isInteger(minute) || hour < 0 || hour > 23 || minute < 0 || minute > 59) return null;
  return `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`;
}

const GROUP_AIRLINES = ['SWR', 'EDW', 'OAW', 'CSW'];
const AIRLINE_IATA = { SWR: 'LX', EDW: 'WK', OAW: '2L', CSW: 'CS' };
const AIRLINE_CALLSIGN = { SWR: 'SWR', EDW: 'EDW', OAW: 'OAW', CSW: 'CSW' };

function formAirlines() {
  const list = fleetAirlines().filter((al) => GROUP_AIRLINES.includes(String(al.icao || '').toUpperCase()));
  const base = list.length ? list : fleetAirlines();
  const have = new Set(base.map((al) => String(al.icao || '').toUpperCase()));
  const fallback = [
    { icao: 'SWR', iata: 'LX', name: 'SWISS International Air Lines' },
    { icao: 'EDW', iata: 'WK', name: 'Edelweiss Air' },
    { icao: 'OAW', iata: '2L', name: 'Helvetic Airways' },
    { icao: 'CSW', iata: 'CS', name: 'Chair Airlines' },
  ];
  for (const al of fallback) if (!have.has(al.icao)) base.push(al);
  return base;
}

function selectedAirline() {
  const el = $('#f-airline');
  const code = String(el?.value || state.meta?.airline?.icao || 'SWR').toUpperCase();
  return formAirlines().find((al) => String(al.icao || '').toUpperCase() === code)
    || { icao: 'SWR', iata: 'LX', name: 'SWISS International Air Lines' };
}

function selectedAirlineIata() {
  const al = selectedAirline();
  return String(al.iata || AIRLINE_IATA[al.icao] || 'LX').toUpperCase();
}

function normalizeFlightNumberForAirline(raw) {
  const text = String(raw || '').trim().toUpperCase().replace(/\s+/g, '');
  if (!text) return '';
  const m = /^(?:SWR|EDW|OAW|CSW|LX|WK|2L|CS)?(\d+)$/.exec(text);
  if (m) return `${selectedAirlineIata()}${m[1]}`;
  return text;
}

function flightNoHtml(value) {
  const raw = String(value ?? '').trim();
  const m = /^(SWR|EDW|OAW|CSW|CS|LX|WK|2L)\s*(\d.*)$/i.exec(raw);
  if (!m) return `<span class="flt-num">${esc(raw)}</span>`;
  return `<span class="flt-num">${esc(m[1].toUpperCase())}${esc(m[2])}</span>`;
}

function computedCallsign() {
  const raw = String($('#f-flight-number')?.value || '').trim().toUpperCase().replace(/\s+/g, '');
  const digits = raw.replace(/\D/g, '');
  const prefixes = { LX: 'SWR', WK: 'EDW', '2L': 'OAW', CS: 'CSW', SWR: 'SWR', EDW: 'EDW', OAW: 'OAW', CSW: 'CSW' };
  const selected = selectedAirline().icao || 'SWR';
  const callsign = prefixes[raw.slice(0, 2)] || prefixes[raw.slice(0, 3)] || AIRLINE_CALLSIGN[selected] || 'SWR';
  return digits ? `${callsign}${digits}` : '';
}

function updateCallsignPlaceholder() {
  const el = $('#f-callsign');
  if (!el) return;
  const cs = computedCallsign();
  el.placeholder = cs || 'SWR1022';
  if (!el.value.trim() || el.dataset.autoCallsign === '1') {
    el.value = cs;
    el.dataset.autoCallsign = '1';
  }
}

// Identity is fixed by Dispatch: dispatcher always SWISS Intl., pilot ID is the SimBrief
// Pilot ID printed on the pilot ID card, captain name is always the signed-in user name.
function simBriefIdentityDefaults() {
  const profile = currentProfile();
  const pilotId = String(
    profile.simbrief_user || state.settings?.values?.simbrief_user || state.meta?.profile?.simbrief_user || '',
  ).trim();
  const pilotName = String(
    state.meta?.pilot_name || profile.display_name || profile.full_name || '',
  ).trim() || 'Pilot';
  return { dxname: 'SWISS Intl.', pid: pilotId, cpt: pilotName };
}

function applySimBriefIdentity() {
  const id = simBriefIdentityDefaults();
  const setForced = (key, value, lock) => {
    const el = $(`#flight-form [data-sb="${key}"]`);
    if (!el) return;
    el.value = value || '';
    el.readOnly = Boolean(lock);
    el.classList.toggle('auto-filled', Boolean(lock));
    el.title = lock ? 'Always filled automatically by Dispatch' : '';
  };
  setForced('dxname', id.dxname, true);
  setForced('pid', id.pid, Boolean(id.pid));
  setForced('cpt', id.cpt, Boolean(id.cpt));
}

// Aircraft details (fin number, Mode-S hex) fill themselves from the selected airframe.
function applyAircraftSimBriefInfo({ force = false } = {}) {
  const ac = typeof currentAircraft === 'function' ? currentAircraft() : null;
  if (!ac) return;
  const setAuto = (key, value) => {
    const el = $(`#flight-form [data-sb="${key}"]`);
    if (!el) return;
    if (force || !String(el.value || '').trim()) el.value = value || '';
    el.title = 'Auto-filled from the selected Dispatch aircraft';
  };
  setAuto('fin', String(ac.reg || '').split('-').pop() || '');
  setAuto('hexcode', ac.icao24 ? String(ac.icao24).toUpperCase() : '');
}

function updateTypeField() {
  const ac = currentAircraft();
  const typeEl = $('#f-type');
  if (typeEl) typeEl.textContent = ac ? `${ac.type_icao} · ${ac.type_name || ''}`.trim() : 'N/A';
  const regEl = $('#f-reg');
  if (regEl) regEl.textContent = ac ? ac.reg : 'N/A';
  const equipEl = $('#f-aircraft-equip');
  if (equipEl) equipEl.textContent = aircraftEquipmentSummary(ac);
  updateCallsignPlaceholder();
}

function populateSbSelects() {
  const fuelFactor = $('#f-fuelfactor');
  if (fuelFactor && fuelFactor.options.length <= 1) {
    for (let i = 80; i >= 41; i -= 1) {
      fuelFactor.insertAdjacentHTML('beforeend', `<option value="P${i}">P${i}</option>`);
    }
  }
  const contpct = $('#f-contpct');
  if (contpct && contpct.options.length <= 1) {
    const opts = [
      ['auto', 'Auto'], ['0', 'None'], ['easa', 'EASA'],
      ['0.03/5', '3% or 5 Minutes'], ['0.03/10', '3% or 10 Minutes'],
      ['0.03/15', '3% or 15 Minutes'], ['0.03/20', '3% or 20 Minutes'],
      ['0.05/5', '5% or 5 Minutes'], ['0.05/10', '5% or 10 Minutes'],
      ['0.05/15', '5% or 15 Minutes'], ['0.05/20', '5% or 20 Minutes'],
      ['0.02', '2%'], ['0.03', '3%'], ['0.05', '5%'], ['0.1', '10%'],
      ['0.15', '15%'], ['0.2', '20%'],
    ];
    for (let i = 1; i <= 30; i += 1) {
      opts.push([String(i), `${i} ${i === 1 ? 'Minute' : 'Minutes'}`]);
    }
    contpct.insertAdjacentHTML(
      'beforeend',
      opts.map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join(''),
    );
  }
}

function setSbParams(params) {
  const values = params && typeof params === 'object' ? params : {};
  $$('#flight-form [data-sb]').forEach((el) => {
    const key = el.dataset.sb;
    const value = values[key] != null ? String(values[key]) : '';
    if (el.dataset.runway) {
      const upper = value.trim().toUpperCase();
      el.dataset.desired = upper;
      if ([...el.options].some((o) => o.value === upper)) el.value = upper;
      return;
    }
    if (el.type === 'checkbox') {
      el.checked = value !== '' && value !== '0' && value.toLowerCase() !== 'false';
    } else if (el.tagName === 'SELECT') {
      if (value && ![...el.options].some((o) => o.value === value)) {
        const opt = document.createElement('option');
        opt.value = value;
        opt.textContent = value;
        el.appendChild(opt);
      }
      el.value = value;
    } else {
      el.value = value;
      if (key === 'callsign') el.dataset.autoCallsign = value ? '0' : '1';
    }
  });
}

function collectSbParams() {
  const out = {};
  $$('#flight-form [data-sb]').forEach((el) => {
    const key = el.dataset.sb;
    if (el.type === 'checkbox') {
      if (el.checked) out[key] = '1';
      return;
    }
    const value = String(el.value ?? '').trim();
    if (value) out[key] = value;
  });
  const id = simBriefIdentityDefaults();
  out.dxname = id.dxname;
  if (id.pid) out.pid = id.pid;
  if (id.cpt) out.cpt = id.cpt;
  const ac = typeof currentAircraft === 'function' ? currentAircraft() : null;
  if (!out.callsign) { const cs = computedCallsign(); if (cs) out.callsign = cs; }
  if (ac) {
    const eq = aircraftEquipmentInfo(ac);
    for (const key of ['fin', 'hexcode', 'equipment', 'transponder', 'pbn']) {
      if (!out[key] && eq[key]) out[key] = eq[key];
    }
  }
  if (!out.pounds) out.pounds = '0';
  return out;
}

function setBlockTime(minutes) {
  const h = $('#f-block-h');
  const m = $('#f-block-m');
  if (!h || !m) return;
  if (minutes == null || minutes === '' || Number.isNaN(Number(minutes))) {
    h.value = '';
    m.value = '';
    return;
  }
  const total = Math.max(0, Math.round(Number(minutes)));
  h.value = String(Math.floor(total / 60));
  m.value = String(total % 60).padStart(2, '0');
}

function readBlockTime() {
  const hRaw = String($('#f-block-h')?.value ?? '').trim();
  const mRaw = String($('#f-block-m')?.value ?? '').trim();
  if (!hRaw && !mRaw) return null;
  const h = Number(hRaw || 0);
  const m = Number(mRaw || 0);
  if (!Number.isFinite(h) || !Number.isFinite(m)) return null;
  return h * 60 + m;
}

/* ---------- aircraft lock / individual schedules ---------- */

function flightLockInterval(f) {
  const starts = [f.etd_utc, f.track?.out_utc, f.track?.off_utc]
    .filter(Boolean).map((v) => Date.parse(v)).filter(Number.isFinite);
  const ends = [f.eta_utc, f.track?.in_utc, f.track?.on_utc]
    .filter(Boolean).map((v) => Date.parse(v)).filter(Number.isFinite);
  if (!starts.length || !ends.length) return null;
  return { start: Math.min(...starts), end: Math.max(...ends) };
}

function candidateFlightWindow() {
  const form = $('#flight-form');
  if (!form) return null;
  const f = form.elements;
  const origin = airportByIcao(f.origin.value);
  if (!origin || !f.date.value || !f.etd_local.value) return null;
  const startIso = zuluInputToIso(f.date.value, f.etd_local.value);
  const startMs = startIso ? Date.parse(startIso) : NaN;
  if (!Number.isFinite(startMs)) return null;
  const block = readBlockTime();
  const blockMin = block && block > 0 ? block : 60;
  return {
    startMs,
    endMs: startMs + blockMin * 60000,
    startIso,
    blockMin,
    approximate: !(block && block > 0),
  };
}

function aircraftConflicts(reg, startMs, endMs, excludeId = null) {
  const flights = state.flights || [];
  return flights.filter((f) => {
    if (f.status === 'cancelled' || f.cancelled) return false;   // cancelled flights do not lock the aircraft
    if (String(f.aircraft?.reg || '') !== String(reg)) return false;
    if (excludeId != null && Number(f.id) === Number(excludeId)) return false;
    const iv = flightLockInterval(f);
    return Boolean(iv && startMs < iv.end && endMs > iv.start);
  });
}

// Why an airframe cannot operate this flight (empty string = usable):
// already booked in the time window, or not positioned at the departure airport.
function aircraftUnavailableReason(reg, originIcao, startMs, endMs, excludeId = null, { ignoreLocation = false } = {}) {
  if (!reg) return '';
  if (Number.isFinite(startMs) && Number.isFinite(endMs)) {
    const conflicts = aircraftConflicts(reg, startMs, endMs, excludeId);
    if (conflicts.length) {
      const c = conflicts[0];
      return `already booked · ${c.flight_number} ${utcSpanLabel(c)}`;
    }
  }
  if (ignoreLocation) return '';
  const origin = String(originIcao || '').trim().toUpperCase();
  if (origin) {
    const loc = aircraftCurrentLocation(reg, excludeId);
    if (loc && String(loc).toUpperCase() !== origin) return `not at ${origin} · at ${loc}`;
  }
  return '';
}

function utcSpanLabel(f) {
  const iv = flightLockInterval(f);
  if (!iv) return '';
  const fmt = (ms) => new Date(ms).toISOString().slice(11, 16);
  const d1 = new Date(iv.start).toISOString().slice(0, 10);
  const d2 = new Date(iv.end).toISOString().slice(0, 10);
  if (d1 === d2) return `${fmt(iv.start)}Z–${fmt(iv.end)}Z`;
  return `${fmt(iv.start)}Z–${fmt(iv.end)}Z`;
}

// Manual current-location override set from the airframe profile ("Move aircraft").
function aircraftLocationOverride(reg) {
  if (!reg) return '';
  const ac = (typeof findFleetAircraft === 'function' && findFleetAircraft(reg)) || null;
  return String(ac?.location_override || '').trim().toUpperCase();
}

// Where is the aircraft now? Destination of its last active (non-cancelled) flight in filed
// order, or the home base (LSZH) when it has never flown. A manual move overrides this
// until the aircraft's next flight is filed. A flight departs from there.
function aircraftCurrentLocation(reg, excludeId = null) {
  const home = state.meta?.home?.icao || 'LSZH';
  if (!reg) return home;
  const override = excludeId == null ? aircraftLocationOverride(reg) : '';
  if (override) return override;
  const flights = (state.flights || [])
    .filter((f) => f.aircraft?.reg === reg && f.id !== Number(excludeId) && f.status !== 'cancelled')
    .sort((a, b) => Date.parse(a.filed_etd_utc) - Date.parse(b.filed_etd_utc));
  if (!flights.length) return home;
  const last = flights[flights.length - 1];
  return last.dest?.icao || home;
}

// Lock the Depart picker to the aircraft's current location for new filings.
function applyAircraftOrigin({ force = false } = {}) {
  const search = $('#f-origin-search');
  const setLock = (on, title) => {
    if (!search) return;
    search.readOnly = on;
    search.classList.toggle('is-locked', on);
    search.title = on ? title : '';
  };
  if (state.editingId) {
    setLock(false, '');
    return;
  }
  const select = $('#f-aircraft');
  const reg = select?.value;
  if (!reg) return;
  const loc = aircraftCurrentLocation(reg);
  const hidden = $('#f-origin');
  if (!force && hidden && hidden.value === loc) { setLock(true, `${reg} is at ${loc} — departures start where the aircraft is`); return; }
  const info = airportByIcao(loc) || airportByCode(loc) || { icao: loc, name: '' };
  // Changing aircraft must not wipe a departure runway the pilot already chose for the
  // same origin airport (aircraft sits below the runway fields in the filing form).
  const sameOrigin = Boolean(hidden && String(hidden.value || '').trim().toUpperCase() === loc);
  const keepOriginRunway = sameOrigin ? String($('#f-origrwy')?.value || '').trim().toUpperCase() : '';
  setAirportPicker('origin', loc, info, { desiredRunway: keepOriginRunway });
  setLock(true, `${reg} is at ${loc} — a flight departs from where the aircraft is`);
  updateEtdHint();
  // Outstation airports are not in the initial metadata: fetch the full record once so the
  // picker shows the name/city/timezone of the aircraft's current location.
  if (!airportByIcao(loc)?.tz) {
    ensureAirportDetails(loc).then((data) => {
      if (state.editingId || select?.value !== reg) return;
      const ap = data?.airport || airportByIcao(loc);
      const els = pickerEls('origin');
      if (ap && els && String(els.hidden?.value || '').toUpperCase() === loc) {
        const keepRwy = String($('#f-origrwy')?.value || '').trim().toUpperCase();
        setAirportPicker('origin', loc, ap, { desiredRunway: keepRwy });
        setLock(true, `${reg} is at ${loc} — a flight departs from where the aircraft is`);
        updateEtdHint();
      }
    }).catch(() => {});
  }
}

function updateAircraftAvailability() {
  const select = $('#f-aircraft');
  if (!select) return;
  const noteEl = $('#f-aircraft-lock');
  const win = candidateFlightWindow();
  const excludeId = state.editingId;
  const originIcao = String($('#f-origin')?.value || '').trim().toUpperCase();
  const options = [...select.options].filter((o) => o.value);
  if (!options.length) { syncAircraftPickerDisplay(); return; }
  const locked = new Map();
  options.forEach((opt) => {
    if (!opt.dataset.baseLabel) opt.dataset.baseLabel = opt.textContent;
    // Location must not disable an aircraft in manual filing: selecting an aircraft that
    // sits at another airport moves Depart to that airport (so return legs from outstations
    // like LFPG are selectable). Only time conflicts lock an aircraft.
    const reason = aircraftUnavailableReason(
      opt.value,
      originIcao,
      win ? win.startMs : NaN,
      win ? win.endMs : NaN,
      excludeId,
      { ignoreLocation: true },
    );
    const loc = aircraftCurrentLocation(opt.value, excludeId);
    const atOther = Boolean(originIcao && loc && String(loc).toUpperCase() !== String(originIcao).toUpperCase());
    if (reason) {
      locked.set(opt.value, reason);
      opt.dataset.reason = reason;
      opt.dataset.atOther = '';
      opt.disabled = true;
      opt.textContent = `${opt.dataset.baseLabel} · ${reason}`;
    } else {
      opt.disabled = false;
      opt.dataset.reason = '';
      opt.dataset.atOther = atOther ? loc : '';
      opt.textContent = atOther ? `${opt.dataset.baseLabel} · at ${loc}` : opt.dataset.baseLabel;
    }
  });
  // Remove any previous no-aircraft placeholder now that options exist.
  [...select.options].filter((o) => o.dataset.noAvail === '1').forEach((o) => o.remove());
  const current = select.selectedOptions[0];
  if (!current || current.disabled || !select.value) {
    const available = [...select.options].filter((o) => o.value && !o.disabled);
    const firstAvailable = available.find((o) => String(aircraftCurrentLocation(o.value, excludeId) || '').toUpperCase() === String(originIcao || '').toUpperCase())
      || available[0];
    if (firstAvailable) {
      select.value = firstAvailable.value;
      updateTypeField();
      applyAircraftOrigin({ force: true });
    } else if (win) {
      const placeholder = new Option('No aircraft available at this time', '', true, true);
      placeholder.disabled = true;
      placeholder.dataset.noAvail = '1';
      select.add(placeholder, 0);
      select.value = '';
      updateTypeField();
    }
  }
  syncAircraftPickerDisplay();
  if (!noteEl) return;
  noteEl.classList.remove('error', 'ok');
  if (!win) {
    noteEl.textContent = 'Enter date, departure time and block time to check aircraft availability.';
    return;
  }
  const chosen = select.value;
  if (chosen && locked.has(chosen)) {
    noteEl.textContent = `${chosen} cannot be used: ${locked.get(chosen)}.`;
    noteEl.classList.add('error');
    return;
  }
  // Turnaround hint (no block overlap, but less than the minimum ground gap).
  const chosenAc = currentAircraft();
  if (chosen && chosenAc && !win.approximate) {
    const prior = (state.flights || [])
      .filter((f) => String(f.aircraft?.reg || '') === chosen && Number(f.id) !== Number(excludeId))
      .map((f) => ({ f, iv: flightLockInterval(f) }))
      .filter((x) => x.iv && x.iv.end <= win.startMs)
      .sort((a, b) => b.iv.end - a.iv.end)[0];
    if (prior) {
      const minTurn = Number(prior.f.arrival_briefing?.turnaround?.min_turn)
        || (chosenAc.category === 'light' ? 35 : chosenAc.category === 'heavy' ? 75 : 45);
      const earliestMs = prior.iv.end + minTurn * 60000;
      if (win.startMs < earliestMs) {
        const hhmm = (ms) => new Date(ms).toISOString().slice(11, 16) + 'Z';
        noteEl.textContent =
          `${chosen} lands ${hhmm(prior.iv.end)} · needs ${minTurn}' turnaround — earliest normal off-blocks ${hhmm(earliestMs)}; filing earlier asks for fast-departure confirmation.`;
        noteEl.classList.add('ok');
        return;
      }
    }
  }
  noteEl.textContent = locked.size
    ? `${locked.size} aircraft locked at this time by other planned flights.`
    : 'Aircraft is available at this time.';
  if (!locked.size) noteEl.classList.add('ok');
  renderFormFloor();
}

/* ---------- aircraft picker: airline selection + search inside the flight plan form ---------- */

function aircraftPickerAirlineList() {
  return fleetAirlines().filter((al) => (al.aircraft || []).length);
}

function syncAircraftPickerDisplay() {
  const select = $('#f-aircraft');
  const label = $('#aircraft-picker-value');
  const btn = $('#aircraft-picker-btn');
  if (!select || !label) return;
  const ac = typeof findFleetAircraft === 'function' ? findFleetAircraft(select.value) : null;
  if (!ac) {
    label.textContent = 'Select aircraft...';
    if (btn) btn.title = 'Search the fleet by airline, registration, type or airport';
  } else {
    const opt = select.selectedOptions && select.selectedOptions[0];
    const loc = (opt && opt.dataset && opt.dataset.atOther) || '';
    const airline = airlineDisplayName({ icao: ac.airline_icao, name: ac.airline_name });
    label.textContent = `${ac.reg} · ${ac.type_icao || 'Aircraft'} · ${airline}${loc ? ` · at ${loc}` : ''}${opt && opt.disabled ? ' · locked' : ''}`;
    if (btn) btn.title = `${ac.reg} — ${ac.type_name || ac.type_icao || 'Aircraft'} (click to search another aircraft)`;
  }
  if (state.aircraftPickerOpen) renderAircraftPickerList();
}

function fillAircraftPickerAirlines() {
  const sel = $('#f-aircraft-airline');
  if (!sel) return;
  const airlines = aircraftPickerAirlineList();
  const all = allFleetAircraft();
  const valid = ['all', ...airlines.map((al) => String(al.icao || '').toUpperCase())];
  if (!valid.includes(state.aircraftPickerAirline)) state.aircraftPickerAirline = 'all';
  sel.innerHTML = `<option value="all">All airlines (${all.length})</option>` +
    airlines.map((al) => `<option value="${esc(String(al.icao || '').toUpperCase())}">${esc(airlineDisplayName(al))} (${(al.aircraft || []).length})</option>`).join('');
  sel.value = state.aircraftPickerAirline;
}

function renderAircraftPickerList() {
  fillAircraftPickerAirlines();
  const list = $('#aircraft-picker-list');
  const meta = $('#aircraft-picker-meta');
  const select = $('#f-aircraft');
  if (!list || !select) return;
  const airEl = $('#f-aircraft-airline');
  if (airEl && airEl.value !== state.aircraftPickerAirline) airEl.value = state.aircraftPickerAirline;
  const searchEl = $('#f-aircraft-search');
  if (searchEl && searchEl.value !== state.aircraftPickerQuery) searchEl.value = state.aircraftPickerQuery;
  const optsByReg = new Map([...select.options].filter((o) => o.value).map((o) => [o.value, o]));
  const all = allFleetAircraft();
  const tokens = String(state.aircraftPickerQuery || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
  const airlineFilter = state.aircraftPickerAirline;
  const filtered = all.filter((ac) => {
    if (airlineFilter !== 'all' && String(ac.airline_icao || '').toUpperCase() !== airlineFilter) return false;
    if (!tokens.length) return true;
    const loc = aircraftCurrentLocation(ac.reg, state.editingId) || '';
    const ap = loc ? (airportByIcao(loc) || {}) : {};
    const hay = [
      ac.reg, ac.type_icao, ac.type_name, ac.manufacturer, ac.model, ac.category,
      ac.airline_name, ac.airline_icao, ac.airline_iata,
      airlineDisplayName({ icao: ac.airline_icao, name: ac.airline_name }),
      loc, ap.icao, ap.iata, ap.name, ap.city,
    ].filter(Boolean).join(' ').toLowerCase();
    return tokens.every((tok) => hay.includes(tok));
  });
  if (meta) {
    meta.textContent = `${filtered.length} of ${all.length} aircraft` +
      (airlineFilter !== 'all' ? ` · ${airlineFilter} only` : '') +
      (tokens.length ? ` · search "${state.aircraftPickerQuery.trim()}"` : '');
  }
  if (!filtered.length) {
    list.innerHTML = `<div class="aircraft-picker-empty">No aircraft match${tokens.length ? ` "${esc(state.aircraftPickerQuery.trim())}"` : ''}${airlineFilter !== 'all' ? ` in ${esc(airlineFilter)}` : ''}. Try another search or airline.</div>`;
    return;
  }
  const selected = select.value;
  list.innerHTML = filtered.map((ac) => {
    const opt = optsByReg.get(ac.reg);
    const disabled = Boolean(opt && opt.disabled);
    const reason = (opt && opt.dataset && opt.dataset.reason) || '';
    const loc = (opt && opt.dataset && opt.dataset.atOther) || aircraftCurrentLocation(ac.reg, state.editingId) || '';
    const ap = loc ? airportByIcao(loc) : null;
    const locTxt = loc ? `${loc}${ap && ap.city ? ` · ${ap.city}` : ''}` : '';
    const logo = AIRLINE_LOGOS[String(ac.airline_icao || '').toUpperCase()];
    const airline = airlineDisplayName({ icao: ac.airline_icao, name: ac.airline_name });
    return `<button type="button" class="aircraft-picker-item${ac.reg === selected ? ' selected' : ''}" data-aircraft-pick="${esc(ac.reg)}" role="option" aria-selected="${ac.reg === selected}" ${disabled ? 'disabled' : ''} title="${esc(disabled ? `${ac.reg} cannot be used: ${reason}` : `${ac.reg} — ${ac.type_name || ac.type_icao || 'Aircraft'}`)}">
      <span class="ap-logo">${logo ? `<img src="${esc(logo.src)}" alt="" />` : ''}</span>
      <span class="ap-main"><b class="mono">${esc(ac.reg)}</b><small>${esc([ac.type_icao, ac.type_name].filter(Boolean).join(' · ') || 'Aircraft')}</small></span>
      <span class="ap-side"><em>${esc(airline)}</em>${locTxt ? `<small>${esc(locTxt)}</small>` : ''}${disabled && reason ? `<small class="ap-locked">${esc(reason)}</small>` : ''}</span>
    </button>`;
  }).join('');
}

function openAircraftPicker() {
  const panel = $('#aircraft-picker-panel');
  const btn = $('#aircraft-picker-btn');
  if (!panel) return;
  state.aircraftPickerOpen = true;
  state.aircraftPickerAirline = 'all';
  state.aircraftPickerQuery = '';
  const searchEl = $('#f-aircraft-search');
  if (searchEl) searchEl.value = '';
  panel.classList.remove('hidden');
  btn?.setAttribute('aria-expanded', 'true');
  renderAircraftPickerList();
  setTimeout(() => { try { searchEl?.focus(); } catch { /* ignore */ } }, 30);
}

function closeAircraftPicker() {
  state.aircraftPickerOpen = false;
  $('#aircraft-picker-panel')?.classList.add('hidden');
  $('#aircraft-picker-btn')?.setAttribute('aria-expanded', 'false');
}

function pickAircraftFromPicker(reg) {
  const select = $('#f-aircraft');
  const code = String(reg || '').trim().toUpperCase();
  if (!select || !code) return;
  if (![...select.options].some((o) => o.value === code)) return;
  select.value = code;
  closeAircraftPicker();
  syncAircraftPickerDisplay();
  select.dispatchEvent(new Event('change', { bubbles: true }));
}

function initAircraftPicker() {
  const btn = $('#aircraft-picker-btn');
  const panel = $('#aircraft-picker-panel');
  if (!btn || !panel) return;
  btn.addEventListener('click', (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    if (state.aircraftPickerOpen) closeAircraftPicker();
    else openAircraftPicker();
  });
  $('#f-aircraft-search')?.addEventListener('input', (ev) => {
    state.aircraftPickerQuery = String(ev.target.value || '');
    renderAircraftPickerList();
  });
  $('#f-aircraft-airline')?.addEventListener('change', (ev) => {
    state.aircraftPickerAirline = String(ev.target.value || 'all');
    renderAircraftPickerList();
  });
  panel.addEventListener('click', (ev) => {
    const item = ev.target.closest('[data-aircraft-pick]');
    if (!item || item.disabled) return;
    ev.preventDefault();
    ev.stopPropagation();
    pickAircraftFromPicker(item.dataset.aircraftPick);
  });
  document.addEventListener('click', (ev) => {
    if (!state.aircraftPickerOpen) return;
    if (ev.target.closest && ev.target.closest('#aircraft-picker')) return;
    closeAircraftPicker();
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && state.aircraftPickerOpen) closeAircraftPicker();
  });
}

function refreshFleetSelects() {
  const airlines = fleetAirlines();
  const aircraft = allFleetAircraft();
  const acEl = $('#f-aircraft');
  if (acEl) {
    const prev = acEl.value;
    const chosen = String($('#f-airline')?.value || '').toUpperCase();
    const chosenAirline = airlines.filter((al) => String(al.icao || '').toUpperCase() === chosen && (al.aircraft || []).length);
    // Every aircraft in the fleet is available to file a flight plan, grouped by airline
    // (the selected airline only decides the preferred default, never hides other planes).
    const shownAircraft = airlines.flatMap((al) => al.aircraft || []);
    const groups = airlines
      .filter((al) => (al.aircraft || []).length)
      .map((al) => `<optgroup label="${esc(al.name)} (${esc(al.iata || al.icao)})">` +
        al.aircraft.map((ac) =>
          `<option value="${esc(ac.reg)}">${esc(ac.reg)} · ${esc(ac.type_icao)}</option>`).join('') +
        '</optgroup>');
    acEl.innerHTML = shownAircraft.length
      ? groups.join('')
      : '<option value="">No airframes — register one in Fleet</option>';
    if (prev && shownAircraft.some((ac) => ac.reg === prev)) acEl.value = prev;
    else if (chosenAirline.length && chosenAirline[0].aircraft?.length) acEl.value = chosenAirline[0].aircraft[0].reg;
    else if (shownAircraft.length) acEl.value = shownAircraft[0].reg;
  }
  const chainEl = $('#chain-filter');
  if (chainEl) {
    const prev = chainEl.value;
    const groups = airlines
      .filter((al) => (al.aircraft || []).length)
      .map((al) => `<optgroup label="${esc(al.name)}">` +
        al.aircraft.map((ac) =>
          `<option value="${esc(ac.reg)}">${esc(ac.reg)} · ${esc(ac.type_icao)}</option>`).join('') +
        '</optgroup>');
    chainEl.innerHTML = '<option value="">All aircraft</option>' + groups.join('');
    if (prev && (prev === '' || aircraft.some((ac) => ac.reg === prev))) chainEl.value = prev;
  }
  updateTypeField();
  updateAircraftAvailability();
}

function findFleetAircraft(reg) {
  const wanted = String(reg || '').trim().toUpperCase();
  return allFleetAircraft().find((ac) => String(ac.reg).toUpperCase() === wanted) || null;
}

function populateStatic() {
  refreshToday();
  const meta = state.meta;
  const airline = meta.airline || (meta.airlines || [])[0];

  const airlineEl = $('#f-airline');
  if (airlineEl) {
    if (airlineEl.tagName === 'SELECT') {
      airlineEl.innerHTML = formAirlines().map((al) => {
        const code = String(al.icao || '').toUpperCase();
        return `<option value="${esc(code)}">${esc(code)} · ${esc(airlineDisplayName(al))} (${esc(al.iata || AIRLINE_IATA[code] || '')})</option>`;
      }).join('');
      setSelectValue(airlineEl, airline?.icao || 'SWR');
      airlineEl.title = airline?.name || 'SWISS International Air Lines';
    } else {
      airlineEl.textContent = airline ? airline.icao : 'SWR';
      airlineEl.title = airline?.name || 'SWISS International Air Lines';
    }
  }
  populateSbSelects();
  refreshFleetSelects();

  setSbParams({});
  $('#f-date').value = utcTodayIso();
  setAirportPicker('origin', meta.home?.icao || 'LSZH', meta.home, { desiredRunway: '' });
  setAirportPicker('dest', '', null, { desiredRunway: '' });
  setAirportPicker('alternate', '', null);
  updateTypeField();
  applySimBriefIdentity();
  applyAircraftSimBriefInfo({ force: true });
  applyAircraftOrigin({ force: true });
  updateEtdHint();
}

/* ---------- flight plan form ---------- */

function updateFormMode() {
  const editing = findFlight(state.editingId);
  $('#file-title').textContent = editing ? `Amend ${editing.flight_number}` : 'File flight plan';
  const mode = $('#file-mode');
  mode.textContent = editing ? 'amendment' : 'manual filing';
  mode.className = `badge ${editing ? 'red' : 'dim'}`;
  $('#f-submit').textContent = editing ? 'Save amendment' : 'File flight plan';
  $('#f-cancel').classList.toggle('hidden', !editing);
}

function setSelectValue(el, value) {
  if (!el) return;
  const options = [...el.options];
  if (value != null && options.some((o) => o.value === value)) {
    el.value = value;
    if (el.id === 'f-aircraft' && typeof syncAircraftPickerDisplay === 'function') syncAircraftPickerDisplay();
  }
}

function resetForm(prefill = null) {
  refreshToday();
  const f = $('#flight-form').elements;
  state.editingId = null;
  const formEl = $('#flight-form');
  if (formEl) delete formEl.dataset.editingId;
  state.gateSuggestionKey = '';
  state.autofillSuggestionKey = '';
  state.autofillDismissedKey = '';
  state.autofillImportedFlight = '';
  state.autofillSuggestion = null;
  if (f.airline) setSelectValue(f.airline, prefill?.airline || state.meta?.airline?.icao || 'SWR');
  refreshFleetSelects();
  const aircraft = prefill?.aircraft || f.aircraft.value || '';
  setSelectValue(f.aircraft, aircraft);
  f.flight_number.value = '';
  if (f.dep_gate) f.dep_gate.value = '';
  if (f.callsign) { f.callsign.value = ''; f.callsign.dataset.autoCallsign = '1'; }
  f.date.value = prefill?.date || utcTodayIso();
  f.etd_local.value = '';
  setBlockTime(null);
  f.flight_level.value = '';
  f.cost_index.value = '';
  f.pax.value = '';
  f.route.value = '';
  f.notes.value = '';
  setSbParams({});
  const originIcao = prefill?.origin || state.meta?.home?.icao || 'LSZH';
  const originInfo = state.airports[originIcao]
    || (originIcao === state.meta?.home?.icao ? state.meta.home : null);
  setAirportPicker('origin', originIcao, originInfo, { desiredRunway: '' });
  setAirportPicker('dest', '', null, { desiredRunway: '' });
  setAirportPicker('alternate', '', null);
  updateTypeField();
  applySimBriefIdentity();
  applyAircraftSimBriefInfo({ force: true });
  updateEtdHint();
  updateFormMode();
}

// Live-flight detection for the filing form: if the tracker sees the pilot's sim flight
// (ElevateX/Volanta account) even before it is filed, offer to autofill the form.
function applyLiveDetectionAutofill() {
  const det = state.liveDetected;
  const form = $('#flight-form');
  if (!det || !form || state.editingId) return;
  const f = form.elements;
  const reg = String(det.reg || '').trim().toUpperCase();
  const fleet = allFleetAircraft();
  const acMatch = fleet.find((a) => String(a.reg || '').toUpperCase() === reg);
  if (acMatch) {
    refreshFleetSelects();
    setSelectValue(f.aircraft, acMatch.reg);
  }
  const fn = String(det.flight_number || '').trim().toUpperCase();
  if (fn && f.flight_number) f.flight_number.value = fn;
  if (f.callsign) {
    f.callsign.value = String(det.callsign || fn || '').trim().toUpperCase();
    f.callsign.dataset.autoCallsign = '0';
  }
  if (det.origin) {
    setAirportPicker('origin', det.origin, airportByIcao(det.origin) || { icao: det.origin, name: '' }, { desiredRunway: '' });
  }
  if (det.dest) {
    setAirportPicker('dest', det.dest, airportByIcao(det.dest) || { icao: det.dest, name: '' }, { desiredRunway: '' });
  }
  try { updateTypeField(); applyAircraftSimBriefInfo({ force: false }); updateEtdHint(); } catch { /* ignore */ }
  $('#live-detect-banner')?.classList.add('hidden');
  toast(`Autofilled from live flight ${fn || det.callsign || ''} (${det.origin} → ${det.dest})`, 'ok');
  try { $('#f-flight-number')?.focus(); } catch { /* ignore */ }
}

async function checkLiveFlightAutofill() {
  const panel = $('#live-detect-banner');
  if (!panel) return;
  panel.classList.add('hidden');
  if (state.editingId || state.liveDetectBusy) return;
  state.liveDetectBusy = true;
  try {
    const res = await api('/api/tracker/live-detect', { timeout: 12000 });
    const det = res?.flight;
    if (!res?.detected || !det || !det.origin || !det.dest) { state.liveDetected = null; return; }
    state.liveDetected = det;
    const key = `${det.source}:${det.reg}:${det.flight_number}:${det.origin}:${det.dest}:${det.status}`;
    state.liveDetectKey = key;
    if (state.liveDetectDismissedKey === key || state.editingId) return;
    panel.innerHTML = `<div class="live-detect-row">
      <div class="live-detect-text"><b>Live flight detected</b>
      <span class="muted small">${esc(det.flight_number || det.callsign || '')} · ${esc(det.reg || 'N/A')} · ${esc(det.origin)} → ${esc(det.dest)}${det.status ? ` · ${esc(det.status)}` : ''}</span></div>
      <div class="live-detect-actions">
        <button type="button" class="btn small primary" data-live-autofill>Autofill flight plan</button>
        <button type="button" class="btn small ghost" data-live-dismiss>No, fill manually</button>
      </div></div>`;
    panel.classList.remove('hidden');
  } catch (e) {
    state.liveDetected = null;
  } finally {
    state.liveDetectBusy = false;
  }
}

function fillForm(flight) {
  const f = $('#flight-form').elements;
  const sb = flight.simbrief_params || {};
  if (f.airline) {
    const airCode = String(flight.airline?.icao || '').toUpperCase() || airlineIcaoFromFlightNumber(flight.flight_number) || 'SWR';
    setSelectValue(f.airline, airCode);
  }
  refreshFleetSelects();
  setSelectValue(f.aircraft, flight.aircraft.reg);
  f.flight_number.value = flight.flight_number;
  if (f.dep_gate) f.dep_gate.value = flight.gates?.departure || '';
  const filedIso = flight.filed_etd_utc || flight.etd_utc;
  f.date.value = filedIso ? String(filedIso).slice(0, 10) : utcTodayIso();
  f.etd_local.value = filedIso ? String(filedIso).slice(11, 16) : '';
  setBlockTime(flight.block_min);
  f.flight_level.value = flight.flight_level || '';
  f.cost_index.value = flight.cost_index || '';
  f.pax.value = flight.pax != null ? flight.pax : '';
  f.route.value = flight.route || '';
  f.notes.value = flight.notes || '';
  setAirportPicker('origin', flight.origin.icao, flight.origin, { desiredRunway: sb.origrwy || '' });
  const origSearch = $('#f-origin-search');
  if (origSearch) { origSearch.readOnly = false; origSearch.classList.remove('is-locked'); origSearch.title = ''; }
  setAirportPicker('dest', flight.dest.icao, flight.dest, { desiredRunway: sb.destrwy || '' });
  if (flight.alternate) {
    setAirportPicker(
      'alternate',
      flight.alternate,
      airportByIcao(flight.alternate) || { icao: flight.alternate, name: '' },
    );
  } else {
    setAirportPicker('alternate', '', null);
  }
  setSbParams(sb);
  if (f.callsign) {
    f.callsign.value = flight.callsign || sb.callsign || computedCallsign();
    f.callsign.dataset.autoCallsign = '0';
  }
  updateTypeField();
  applySimBriefIdentity();
  applyAircraftSimBriefInfo({ force: false });
  updateEtdHint();
  updateFormMode();
}

function preferredPreviewAirframe(preview, fleet = allFleetAircraft()) {
  const exact = String(preview?.aircraft?.fleet_reg || '').trim();
  if (exact && fleet.some((ac) => ac.reg === exact)) return exact;
  const type = String(preview?.aircraft?.type_icao || '').trim().toUpperCase();
  const typeMatch = type ? fleet.find((ac) => String(ac.type_icao || '').toUpperCase() === type) : null;
  return typeMatch?.reg || fleet[0]?.reg || '';
}

function fillManualFromImport(preview) {
  const panel = $('#file-panel');
  if (panel) panel.open = true;
  const f = $('#flight-form').elements;
  const fleet = allFleetAircraft();
  const reg = preferredPreviewAirframe(preview, fleet);
  const sb = preview.simbrief_params || preview.filing?.simbrief_params || {};
  // If the form is in Amend mode, importing a SimBrief plan must update THAT flight's
  // form, never silently switch to creating a new flight. Preserve identity, aircraft
  // and schedule fields; only plan data (route, level, pax, OFP params) is refreshed.
  const editingId = state.editingId;
  const keep = editingId ? {
    airline: f.airline ? f.airline.value : '',
    aircraft: f.aircraft ? f.aircraft.value : '',
    flight_number: f.flight_number.value,
    callsign: f.callsign ? f.callsign.value : '',
    callsignAuto: f.callsign ? f.callsign.dataset.autoCallsign : '',
    date: f.date.value,
    etd_local: f.etd_local.value,
    blockMin: readBlockTime(),
    dep_gate: f.dep_gate ? f.dep_gate.value : '',
  } : null;
  if (f.airline) {
    const fn = String(preview.filing?.flight_number || preview.flight_number || '').toUpperCase();
    const airCode = String(preview.airline?.icao || preview.filing?.airline_icao || '').toUpperCase()
      || airlineIcaoFromFlightNumber(fn) || 'SWR';
    setSelectValue(f.airline, airCode);
  }
  refreshFleetSelects();
  setSelectValue(f.aircraft, reg);
  if (f.dep_gate) f.dep_gate.value = '';
  const originSearch = $('#f-origin-search');
  if (originSearch) { originSearch.readOnly = false; originSearch.classList.remove('is-locked'); originSearch.title = ''; }
  f.flight_number.value = preview.filing?.flight_number || preview.flight_number || '';
  const previewIso = preview.etd_utc || preview.filing?.etd_utc || '';
  f.date.value = previewIso ? String(previewIso).slice(0, 10) : (preview.date || utcTodayIso());
  f.etd_local.value = previewIso ? String(previewIso).slice(11, 16) : (preview.etd_local || '');
  setBlockTime(preview.block_min);
  f.flight_level.value = preview.flight_level || '';
  f.cost_index.value = preview.cost_index || '';
  f.pax.value = preview.pax != null ? preview.pax : '';
  f.route.value = preview.route || '';
  f.notes.value = preview.filing?.notes || '';
  setAirportPicker('origin', preview.origin?.icao, preview.origin, {
    desiredRunway: sb.origrwy || '',
  });
  setAirportPicker('dest', preview.dest?.icao, preview.dest, {
    desiredRunway: sb.destrwy || '',
  });
  if (preview.alternate?.icao) {
    setAirportPicker('alternate', preview.alternate.icao, preview.alternate);
  } else {
    setAirportPicker('alternate', '', null);
  }
  setSbParams(sb);
  if (f.callsign) {
    f.callsign.value = preview.filing?.callsign || preview.callsign || computedCallsign();
    f.callsign.dataset.autoCallsign = '0';
  }
  if (keep) {
    const fnEl = $('#flight-form');
    if (fnEl) fnEl.dataset.editingId = String(editingId);
    state.editingId = editingId;
    if (f.airline) setSelectValue(f.airline, keep.airline);
    refreshFleetSelects();
    setSelectValue(f.aircraft, keep.aircraft);
    f.flight_number.value = keep.flight_number;
    if (f.callsign) {
      f.callsign.value = keep.callsign;
      f.callsign.dataset.autoCallsign = keep.callsignAuto || '0';
    }
    f.date.value = keep.date;
    f.etd_local.value = keep.etd_local;
    setBlockTime(keep.blockMin);
    if (f.dep_gate) f.dep_gate.value = keep.dep_gate;
    applyAircraftOrigin({ force: true });
  }
  updateTypeField();
  applySimBriefIdentity();
  applyAircraftSimBriefInfo({ force: false });
  applyAircraftOrigin({ force: true });
  updateEtdHint();
  updateFormMode();
  $('#file-panel')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  $('#f-flight-number')?.focus({ preventScroll: true });
}

function startEdit(flight) {
  if (!isMyFlight(flight)) {
    toast('Only the pilot flying this flight can amend it - others see a read-only preview.');
    return;
  }
  if (flight.status === 'cancelled') {
    toast('Cancelled flights cannot be amended, opened or restored.');
    return;
  }
  if (flight.status === 'completed') {
    toast('Completed flights cannot be amended - they are kept as flown.');
    return;
  }
  state.editingId = flight.id;
  const formEl = $('#flight-form');
  if (formEl) formEl.dataset.editingId = String(flight.id);
  state.selectedId = flight.id;
  const panel = $('#file-panel');
  if (panel) panel.open = true;
  fillForm(flight);
  setTab('flightplan');
  renderChain();
  renderWatch();
  requestAnimationFrame(() => {
    $('#file-panel')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    $('#f-flight-number')?.focus({ preventScroll: true });
  });
}

/* ---------- amend completed flight: only safe details (number, callsign, gates, notes) ---------- */

function openCompletedEdit(flightId) {
  const flight = findFlight(flightId);
  const modal = $('#completed-edit-modal');
  const form = $('#completed-edit-form');
  if (!flight || !modal || !form) return;
  if (!isMyFlight(flight)) {
    toast('Only the pilot flying this flight can amend it.');
    return;
  }
  if (flight.status !== 'completed') {
    startEdit(flight);
    return;
  }
  const el = form.elements;
  el.flight_id.value = String(flight.id);
  el.flight_number.value = flight.flight_number || '';
  el.callsign.value = flight.callsign || '';
  el.dep_gate.value = flight.gates?.departure || '';
  el.arr_gate.value = flight.gates?.arrival || '';
  el.notes.value = flight.notes || '';
  const title = $('#completed-edit-title');
  if (title) title.textContent = `Amend completed flight ${flight.flight_number || ''}`.trim();
  const status = $('#completed-edit-status');
  if (status) { status.textContent = ''; status.className = 'small field-wide'; }
  modal.classList.remove('hidden');
  setTimeout(() => { try { el.flight_number.focus(); el.flight_number.select(); } catch { /* ignore */ } }, 30);
}

function closeCompletedEdit() {
  $('#completed-edit-modal')?.classList.add('hidden');
}

async function saveCompletedEdit(ev) {
  ev.preventDefault();
  const form = ev.target;
  const f = form.elements;
  const fid = Number(f.flight_id.value || 0);
  if (!fid) return;
  const status = $('#completed-edit-status');
  const btn = form.querySelector('button[type="submit"]');
  const flightNumber = String(f.flight_number.value || '').trim().toUpperCase().replace(/\s+/g, '');
  const callsign = String(f.callsign.value || '').trim().toUpperCase().replace(/\s+/g, '');
  if (!flightNumber) {
    if (status) { status.textContent = 'Flight number is required.'; status.className = 'small field-wide error'; }
    f.flight_number.focus();
    return;
  }
  if (callsign && !/^[A-Z0-9]{3,8}$/.test(callsign)) {
    if (status) { status.textContent = 'Callsign must be 3-8 letters/digits, e.g. SWR736.'; status.className = 'small field-wide error'; }
    f.callsign.focus();
    return;
  }
  const payload = {
    flight_number: flightNumber,
    callsign: callsign || null,
    dep_gate: String(f.dep_gate.value || '').trim().toUpperCase() || null,
    arr_gate: String(f.arr_gate.value || '').trim().toUpperCase() || null,
    notes: String(f.notes.value || '').trim(),
  };
  if (btn) btn.disabled = true;
  if (status) { status.textContent = 'Saving...'; status.className = 'small field-wide'; }
  try {
    const res = await api(`/api/flights/${fid}`, { method: 'PATCH', body: JSON.stringify(payload) });
    await loadFlights({ force: true });
    closeCompletedEdit();
    renderChain();
    renderWatch();
    if (state.activeTab === 'myschedule') renderMySchedulePage();
    if (state.activeTab === 'recap') renderRecapPage();
    toast(`Completed flight updated - ${res.flight?.flight_number || flightNumber}${callsign ? ` / ${res.flight?.callsign || callsign}` : ''}`, 'ok');
    if (res.cloud_error) toast(`Cloud sync: ${res.cloud_error}`);
  } catch (e) {
    if (status) { status.textContent = e.message || 'Could not save completed flight'; status.className = 'small field-wide error'; }
    toast(e.message || 'Could not save completed flight', 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function readForm() {
  const fd = new FormData($('#flight-form'));
  const numOrNull = (value) => {
    const raw = String(value ?? '').trim();
    return raw ? Number(raw) : null;
  };
  const textOrNull = (value) => {
    const raw = String(value ?? '').trim();
    return raw || null;
  };
  const blockMin = readBlockTime();
  const sbParams = collectSbParams();
  if (blockMin != null) {
    sbParams.stehour = String(Math.floor(blockMin / 60));
    sbParams.stemin = String(blockMin % 60).padStart(2, '0');
  }
  const callsign = String(fd.get('callsign') || '').trim().toUpperCase() || computedCallsign();
  return {
    aircraft: String(fd.get('aircraft') || ''),
    flight_number: normalizeFlightNumberForAirline(fd.get('flight_number') || ''),
    dep_gate: textOrNull(fd.get('dep_gate')),
    callsign: callsign || null,
    origin: String(fd.get('origin') || ''),
    dest: String(fd.get('dest') || ''),
    alternate: textOrNull(fd.get('alternate')),
    date: String(fd.get('date') || ''),
    etd_local: normalizeTime24(fd.get('etd_local')) || String(fd.get('etd_local') || ''),
    etd_is_zulu: true,
    block_min: blockMin,
    flight_level: textOrNull(fd.get('flight_level')),
    cost_index: textOrNull(fd.get('cost_index')),
    pax: numOrNull(fd.get('pax')),
    route: textOrNull(fd.get('route')),
    notes: String(fd.get('notes') || '').trim(),
    simbrief_params: sbParams,
  };
}

// Opens SimBrief's prefilled New Flight page (sends the request with the manual flight plan).
function sendFlightPlanToSimbrief(flight) {
  const url = flight?.simbrief_url;
  if (!url) return false;
  try {
    const a = document.createElement('a');
    a.href = url;
    a.target = '_blank';
    a.rel = 'noopener';
    document.body.appendChild(a);
    a.click();
    a.remove();
    return true;
  } catch (e) { return false; }
}

function stopSimbriefAutoImport() {
  if (state.simbriefGenTimer) clearTimeout(state.simbriefGenTimer);
  state.simbriefGenTimer = null;
  state.simbriefGen = null;
}

function refreshMyFlightIfVisible() {
  if (state.activeTab !== 'myflight') return;
  const host = $('#myflight-page');
  if (host && !myFlightFormBusy()) {
    host.dataset.rendered = '0';
    renderMyFlightPage();
  }
}

function startSimbriefAutoImport(fid) {
  fid = Number(fid);
  if (!fid) return;
  if (state.simbriefGenTimer) clearTimeout(state.simbriefGenTimer);
  state.simbriefGen = { fid, startedAt: Date.now(), tries: 0 };
  state.ofpImportNotice = {
    fid, ok: true,
    text: 'Waiting for the SimBrief OFP - generate it in the SimBrief page; Dispatch will import it automatically.',
  };
  refreshMyFlightIfVisible();
  if (state.activeTab === 'myschedule') renderMySchedulePage();
  const tick = async () => {
    const st = state.simbriefGen;
    if (!st || Number(st.fid) !== fid) return;
    const elapsed = Date.now() - st.startedAt;
    if (elapsed > 6 * 60 * 1000) {
      stopSimbriefAutoImport();
      state.ofpImportNotice = {
        fid, ok: false,
        text: 'SimBrief OFP not generated in time. Generate it on SimBrief then press Import SimBrief OFP.',
      };
      refreshMyFlightIfVisible();
      if (state.activeTab === 'myschedule') renderMySchedulePage();
      toast('Timed out waiting for the SimBrief OFP', 'error');
      return;
    }
    st.tries += 1;
    try {
      const res = await api(`/api/flights/${fid}/import-simbrief?static_only=true`, { method: 'POST' });
      if (!state.simbriefGen || Number(state.simbriefGen.fid) !== fid) return;
      stopSimbriefAutoImport();
      const flight = findFlight(fid);
      state.ofpImportNotice = {
        fid, ok: true,
        text: 'SimBrief OFP generated and imported automatically (route, navlog, briefing and PERF).',
      };
      await loadFlights();
      refreshMyFlightIfVisible();
      if (state.activeTab === 'myschedule') renderMySchedulePage();
      if (res.release_voided) {
        toast(`${flight?.flight_number || 'Flight'} release voided - the SimBrief OFP route changed, review and sign again`);
      }
      toast(`SimBrief OFP generated & imported into ${flight?.flight_number || 'flight'}`, 'ok');
      return;
    } catch (e) {
      const msg = String(e?.message || '');
      if (/Set your SimBrief|Completed flights|Only the pilot|cannot be amended/i.test(msg)) {
        stopSimbriefAutoImport();
        state.ofpImportNotice = { fid, ok: false, text: msg };
        refreshMyFlightIfVisible();
        if (state.activeTab === 'myschedule') renderMySchedulePage();
        toast(msg, 'error');
        return;
      }
      // The OFP may still be generating: back off from 3 s up to 12 s instead of
      // hammering SimBrief/import every 3 s for the whole 6-minute wait.
      const delay = Math.min(12000, 3000 + Math.min(st.tries, 8) * 1200);
      state.simbriefGenTimer = setTimeout(tick, delay);
    }
  };
  state.simbriefGenTimer = setTimeout(tick, 2500);
}

// Open SimBrief prefilled and wait for the generated OFP, then import it automatically.
function generateSimbriefOfp(fid) {
  const flight = findFlight(fid);
  if (!flight) return;
  if (!flight.simbrief_url) {
    toast('Set your SimBrief Pilot ID in Settings first.', 'error');
    return;
  }
  if (state.simbriefGen && Number(state.simbriefGen.fid) === Number(fid)) {
    toast('Already waiting for SimBrief - generate the OFP in the SimBrief window.');
    return;
  }
  const opened = sendFlightPlanToSimbrief(flight);
  if (!opened) {
    toast('Could not open SimBrief - use the Generate on SimBrief link.', 'error');
    return;
  }
  startSimbriefAutoImport(fid);
  toast(`SimBrief opened for ${flight.flight_number} - generate the OFP there; Dispatch will import it automatically`, 'ok');
}

function showFilingOverlay(text = 'Filing your flight plan...') {
  const overlay = $('#filing-overlay');
  const sub = $('#filing-overlay-sub');
  if (sub) sub.textContent = text;
  overlay?.classList.remove('hidden');
}

function hideFilingOverlay() {
  $('#filing-overlay')?.classList.add('hidden');
}

let earlyTurnResolver = null;

// Previous flight on the same registration arriving at this departure airport within the
// turnaround window. Returns null when the turnaround is fine (or there is no prior leg).
function earlyTurnaroundCheck(reg, originIcao, filedMs, excludeId = null) {
  const code = String(reg || '').trim().toUpperCase();
  const origin = String(originIcao || '').trim().toUpperCase();
  if (!code || !origin || !Number.isFinite(filedMs)) return null;
  const prior = (state.flights || [])
    .filter((f) => f && f.status !== 'cancelled' && !f.cancelled
      && String(f.aircraft?.reg || '').trim().toUpperCase() === code
      && Number(f.id) !== Number(excludeId)
      && String(f.dest?.icao || '').trim().toUpperCase() === origin)
    .map((f) => ({ f, iv: flightLockInterval(f) }))
    .filter((x) => x.iv && x.iv.start < filedMs && x.iv.end <= filedMs)
    .sort((a, b) => b.iv.end - a.iv.end || Number(b.f.id) - Number(a.f.id))[0];
  if (!prior) return null;
  const ac = findFleetAircraft(code);
  const minTurn = Number(prior.f.turn_min)
    || Number(prior.f.arrival_briefing?.turnaround?.min_turn)
    || (ac?.category === 'light' ? 35 : ac?.category === 'heavy' ? 75 : 45);
  const earliestMs = prior.iv.end + minTurn * 60000;
  if (filedMs >= earliestMs) return null;
  const gapMin = Math.max(0, Math.round((filedMs - prior.iv.end) / 60000));
  return {
    prev: prior.f,
    minTurn,
    earliestMs,
    gapMin,
    shortMin: Math.max(1, Math.ceil((earliestMs - filedMs) / 60000)),
    origin,
  };
}

function showEarlyTurnaroundConfirm(check) {
  return new Promise((resolve) => {
    const modal = $('#early-turn-modal');
    const body = $('#early-turn-body');
    if (!modal || !body) { resolve(true); return; }
    const prev = check.prev || {};
    const prevNo = prev.flight_number || 'previous flight';
    const prevReg = prev.aircraft?.reg || '';
    const origin = check.origin || '';
    body.innerHTML = `
      <p class="early-turn-lead">${esc(origin)} is still inside the minimum turnaround after <b>${esc(prevNo)}</b>${prevReg ? ` (${esc(prevReg)})` : ''}.</p>
      <div class="early-turn-grid">
        <div><span>Previous arrival</span><strong class="mono">${esc(fmtZ(prev.eta_utc || prev.track?.in_utc || ''))}</strong></div>
        <div><span>Minimum turnaround</span><strong class="mono">${esc(String(check.minTurn))}'</strong></div>
        <div><span>Your ground time</span><strong class="mono">${esc(String(check.gapMin))}'</strong></div>
        <div><span>Earliest normal off-blocks</span><strong class="mono">${esc(fmtZ(new Date(check.earliestMs).toISOString()))}</strong></div>
      </div>
      <p class="muted small early-turn-note">You are filing about <b>${esc(String(check.shortMin))} min</b> earlier than the normal turnaround for a fast departure. Choose <b>Cancel</b> to move the departure time to at least ${esc(fmtZ(new Date(check.earliestMs).toISOString()))}, or confirm to authorize this fast turnaround.</p>`;
    earlyTurnResolver = resolve;
    modal.classList.remove('hidden');
    setTimeout(() => $('#early-turn-confirm')?.focus(), 20);
  });
}

function resolveEarlyTurnaround(ok) {
  const modal = $('#early-turn-modal');
  modal?.classList.add('hidden');
  const resolver = earlyTurnResolver;
  earlyTurnResolver = null;
  if (resolver) resolver(Boolean(ok));
}

function showFilingError(message) {
  const modal = $('#filing-error-modal');
  const body = $('#filing-error-body');
  if (body) body.textContent = message || 'The flight plan could not be filed. Check the details and try again.';
  modal?.classList.remove('hidden');
}

function hideFilingError() {
  $('#filing-error-modal')?.classList.add('hidden');
}

async function submitFlight(ev) {
  ev.preventDefault();
  if (state.filingBusy) return;
  const editingId = state.editingId || Number($('#flight-form')?.dataset.editingId) || null;
  const btn = $('#f-submit');
  state.filingBusy = true;
  btn.disabled = true;
  btn.textContent = editingId ? 'Saving amendment...' : 'Filing flight plan...';
  showFilingOverlay(editingId ? 'Saving your amendment...' : 'Filing your flight plan...');
  toast(editingId ? 'Saving amendment...' : 'Filing flight plan...');
  try {
    const originIcao = await resolvePickedAirport('origin');
    if (!originIcao) {
      toast('Select a valid Depart airport from the list.');
      $('#f-origin-search')?.focus();
      return;
    }
    const destIcao = await resolvePickedAirport('dest');
    if (!destIcao) {
      toast('Select a valid Arrive airport from the list.');
      $('#f-dest-search')?.focus();
      return;
    }
    await resolvePickedAirport('alternate', { optional: true });
    const etdInput = $('#f-etd');
    const normalizedTime = normalizeTime24(etdInput?.value);
    if (!normalizedTime) {
      toast('Enter the departure time on the 24-hour clock, for example 14:30.');
      etdInput?.focus();
      return;
    }
    if (etdInput) etdInput.value = normalizedTime;
    const payload = readForm();
    const filedIso = zuluInputToIso(payload.date, payload.etd_local);
    const filedMs = filedIso ? Date.parse(filedIso) : NaN;
    const earlyCheck = earlyTurnaroundCheck(payload.aircraft, originIcao, filedMs, editingId);
    let earlyTurnaround = false;
    if (earlyCheck) {
      hideFilingOverlay();
      earlyTurnaround = await showEarlyTurnaroundConfirm(earlyCheck);
      if (!earlyTurnaround) {
        toast(editingId ? 'Amendment cancelled - adjust the departure time for the turnaround.' : 'Filing cancelled - adjust the departure time for the turnaround.', 'ok');
        $('#f-etd')?.focus();
        return;
      }
      showFilingOverlay(editingId ? 'Saving your amendment...' : 'Filing your flight plan...');
    }
    if (earlyTurnaround) payload.early_turnaround = true;
    const res = editingId
      ? await api(`/api/flights/${editingId}`, {
        method: 'PATCH', body: JSON.stringify(payload),
      })
      : await api('/api/flights', {
        method: 'POST', body: JSON.stringify(payload),
      });
    const flight = res.flight;
    const shifts = res.shifts || [];
    if (res.cloud_error) toast(`Cloud sync: ${res.cloud_error}`);

    const coord = flight.coordinated
      ? ` (coordinated from filed ${fmtZulu(flight.filed_etd_utc)})`
      : '';
    toast(
      `Flight plan ${flight.flight_number} ${editingId ? 'amended' : 'filed'} — ` +
      `ETD ${fmtZulu(flight.etd_utc)}, ETA ${fmtZulu(flight.eta_utc)}${coord}`,
      'ok',
    );

    const downstream = shifts.filter((s) => s.flight_id !== flight.id && s.shift_min > 0);
    if (downstream.length) {
      const bits = downstream.slice(0, 3).map((s) => `${s.flight_number} ${fmtZulu(s.new_etd_utc)} (+${s.shift_min}')`);
      const more = downstream.length > 3 ? ` +${downstream.length - 3} more` : '';
      toast(`ETD revised: ${bits.join(', ')}${more}`, 'ok');
    }

    if (res.release_voided) {
      toast(`${flight.flight_number} release voided — flight details changed, review and sign again`);
    }
    state.chainFilter = '';
    $('#chain-filter').value = '';
    state.selectedId = flight.id;
    rememberAirport(flight.origin);
    rememberAirport(flight.dest);
    resetForm(editingId
      ? { aircraft: flight.aircraft.reg, origin: state.meta.home.icao, date: utcTodayIso() }
      : {
        aircraft: flight.aircraft.reg,
        origin: flight.dest.icao,
        date: String(flight.eta_utc || '').slice(0, 10) || utcTodayIso(),
      });
    await loadFlights();
    state.selectedId = flight.id;
    state.myFlightId = flight.id;
    const host = $('#myflight-page');
    if (host) host.dataset.rendered = '0';
    setTab('myflight');
    renderMyFlightPage();
    const prevOpenLeg = !editingId ? previousOpenLegFor(flight) : null;
    if (prevOpenLeg) {
      // Turnaround / return leg: keep it on the schedule, but do NOT open SimBrief or
      // auto-import an OFP now. The active leg's SimBrief OFP must stay untouched.
      state.ofpImportNotice = {
        fid: flight.id, ok: true,
        text: 'Return/next leg filed. Generate its SimBrief OFP from My flight when you switch to this leg - the active OFP is not replaced.',
      };
      const mfHost = $('#myflight-page');
      if (mfHost) mfHost.dataset.rendered = '0';
      renderMyFlightPage();
      toast(`${flight.flight_number} filed as return/next leg - SimBrief OFP not replaced`, 'ok');
    } else {
      sendFlightPlanToSimbrief(flight);
      startSimbriefAutoImport(flight.id);
    }
    window.scrollTo({ top: 0, behavior: 'auto' });
  } catch (e) {
    showFilingError(e.message);
    toast('Failed to file flight plan', 'error');
  } finally {
    state.filingBusy = false;
    btn.disabled = false;
    updateFormMode();
    hideFilingOverlay();
  }
}

async function removeFlight(flight) {
  if (!isMyFlight(flight)) {
    toast('Only the pilot flying this flight can cancel it — others see a read-only preview.');
    return;
  }
  const ok = window.confirm(
    `Cancel and remove flight plan ${flight.flight_number} ` +
    `(${flight.origin.icao} → ${flight.dest.icao})?\n` +
    'Later flights for this aircraft will be adjusted automatically.',
  );
  if (!ok) return;
  try {
    const res = await api(`/api/flights/${flight.id}`, { method: 'DELETE' });
    if (state.editingId === flight.id) resetForm();
    if (state.selectedId === flight.id) state.selectedId = null;
    toast(`Flight plan ${flight.flight_number} cancelled`, 'ok');
    const affected = res.shifts || [];
    if (affected.length) {
      const bits = affected.slice(0, 4).map((s) =>
        `${s.flight_number} ${fmtZulu(s.new_etd_utc)}${s.shift_min > 0 ? ` (+${s.shift_min}')` : ''}`);
      const more = affected.length > 4 ? ` +${affected.length - 4} more` : '';
      toast(`ETD revised: ${bits.join(', ')}${more}`, 'ok');
    }
    await loadFlights();
  } catch (e) {
    toast(e.message);
  }
}

/* ---------- SimBrief import ---------- */

async function refreshSettingsCache() {
  try {
    state.settings = await api('/api/settings');
  } catch {
    state.settings = null;
  }
  const input = $('#sb-pilot');
  if (input && state.settings) {
    input.value = state.settings.values?.simbrief_user || '';
    const env = state.settings.env_defaults?.simbrief_user;
    input.placeholder = env ? `env: ${env}` : 'e.g. 123456';
  }
}

function airportName(icao, fallback = '') {
  const ap = airportByIcao(icao);
  return ap?.name || fallback || '';
}

function setImportStatus(message, isError = false) {
  const status = $('#sb-status');
  if (!status) return;
  status.textContent = message || '';
  status.className = `import-status small${isError ? ' error' : ''}`;
}

async function importFromSimbrief() {
  const input = $('#sb-pilot');
  const status = $('#sb-status');
  const btn = $('#sb-import-btn');
  const box = $('#sb-preview');
  const pilot = (input?.value || '').trim();
  if (!pilot && !state.meta?.simbrief_configured) {
    setImportStatus('Enter your SimBrief Pilot ID (or username) first.', true);
    input?.focus();
    return;
  }
  btn.disabled = true;
  setImportStatus('Fetching your latest SimBrief OFP…');
  box.classList.add('hidden');
  box.innerHTML = '';
  try {
    const qs = pilot
      ? `?${/^\d+$/.test(pilot) ? 'userid' : 'username'}=${encodeURIComponent(pilot)}`
      : '';
    const preview = await api(`/api/simbrief/latest${qs}`);
    state.simbriefPreview = preview;
    // Remember a numeric Pilot ID so OFP links and later imports work without retyping.
    if (/^\d+$/.test(pilot) && pilot !== (state.settings?.values?.simbrief_user || '')) {
      try {
        await api('/api/settings', { method: 'PATCH', body: JSON.stringify({ simbrief_user: pilot }) });
        await refreshMeta();
        await refreshSettingsCache();
      } catch { /* non-fatal: the import itself succeeded */ }
    }
    setImportStatus(
      preview.generated_at
        ? `Flight plan imported from SimBrief (OFP generated ${fmtZulu(preview.generated_at)}).`
        : 'Flight plan imported from SimBrief.',
    );
    renderSimbriefPreview();
  } catch (e) {
    state.simbriefPreview = null;
    box.classList.add('hidden');
    box.innerHTML = '';
    setImportStatus(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

function renderSimbriefPreview() {
  const preview = state.simbriefPreview;
  const box = $('#sb-preview');
  if (!box) return;
  if (!preview) {
    box.classList.add('hidden');
    box.innerHTML = '';
    return;
  }
  const fleet = allFleetAircraft();
  const orig = preview.origin || {};
  const dest = preview.dest || {};
  const altn = preview.alternate;
  const issues = preview.issues || [];
  const warnings = preview.warnings || [];
  const previewStartMs = Date.parse(preview.etd_utc || '');
  const previewBlockMin = Number(preview.block_min);
  const previewEndMs = Number.isFinite(previewStartMs)
    ? previewStartMs + (Number.isFinite(previewBlockMin) && previewBlockMin > 0 ? previewBlockMin : 60) * 60000
    : NaN;
  const previewOrigin = String(orig.icao || '').toUpperCase();
  const fleetRows = fleet.map((ac) => ({
    ac,
    reason: aircraftUnavailableReason(ac.reg, previewOrigin, previewStartMs, previewEndMs, null),
  }));
  let selectedReg = preferredPreviewAirframe(preview, fleet);
  const selectedRow = fleetRows.find((r) => r.ac.reg === selectedReg);
  if (!selectedRow || selectedRow.reason) {
    const firstUsable = fleetRows.find((r) => !r.reason);
    selectedReg = firstUsable ? firstUsable.ac.reg : (fleetRows[0]?.ac.reg || '');
  }
  const options = fleetRows.map(({ ac, reason }) =>
    `<option value="${esc(ac.reg)}"${ac.reg === selectedReg ? ' selected' : ''}${reason ? ' disabled' : ''}>${esc(ac.reg)} · ${esc(ac.type_icao)} · ${esc(ac.airline_iata || ac.airline_icao || '')}${reason ? ` · ${esc(reason)}` : ''}</option>`).join('');
  const canFile = Boolean(preview.can_file && fleetRows.some((r) => !r.reason));
  const origName = airportName(orig.icao, orig.name || '');
  const destName = airportName(dest.icao, dest.name || '');
  const altnName = altn ? airportName(altn.icao, altn.name || '') : '';

  box.innerHTML = `
    <div class="sb-head">
      <span class="flt">${flightNoHtml(preview.flight_number || 'N/A')}</span>
      <span class="route">${esc(orig.iata || orig.icao || 'N/A')} <i>→</i> ${esc(dest.iata || dest.icao || 'N/A')}</span>
      <span class="muted small">${esc(preview.airline_icao || '')}${preview.callsign ? ` · ${esc(preview.callsign)}` : ''}</span>
      <span class="badge ${preview.can_file ? 'green' : 'red'}">${preview.can_file ? 'ready to file' : 'cannot file'}</span>
      ${preview.generated_at ? `<span class="muted small sb-gen">OFP generated ${fmtZulu(preview.generated_at)}</span>` : ''}
    </div>
    <div class="sb-grid">
      <div class="sb-cell"><span>Flight Number (fltnum)</span><strong class="mono">${esc(preview.flight_number || 'N/A')}</strong><small>${esc(preview.callsign || '')}</small></div>
      <div class="sb-cell"><span>Depart (orig)</span><strong class="mono">${esc(orig.icao || 'N/A')}</strong><small>${esc(origName)}${orig.iata ? ` · ${esc(orig.iata)}` : ''}</small></div>
      <div class="sb-cell"><span>Arrive (dest)</span><strong class="mono">${esc(dest.icao || 'N/A')}</strong><small>${esc(destName)}${dest.iata ? ` · ${esc(dest.iata)}` : ''}</small></div>
      <div class="sb-cell"><span>Alternate (altn)</span><strong class="mono">${esc(altn?.icao || 'N/A')}</strong><small>${esc(altnName || 'none')}</small></div>
      <div class="sb-cell"><span>Departure Date (date)</span><strong class="mono">${esc(preview.date || 'N/A')}</strong><small>origin local</small></div>
      <div class="sb-cell"><span>EOBT (origin LT)</span><strong class="mono">${esc(preview.etd_local || 'N/A')}</strong><small>${fmtZ(preview.etd_utc)} UTC${preview.std_local && preview.std_local !== preview.etd_local ? ` · STD ${esc(preview.std_local)}` : ''}</small></div>
      <div class="sb-cell"><span>Block Time (block)</span><strong class="mono">${preview.block_min != null ? `${esc(preview.block_min)}'` : 'auto'}</strong><small>minutes</small></div>
      <div class="sb-cell"><span>ETA (est_in)</span><strong class="mono">${esc(preview.eta_local || 'N/A')}</strong><small>${fmtZ(preview.eta_utc)} UTC · dest LT</small></div>
      <div class="sb-cell"><span>SimBrief Aircraft (reg ignored)</span><strong class="mono">${esc(preview.aircraft?.type_icao || 'N/A')}</strong><small>${esc(preview.aircraft?.type_name || '')}${preview.aircraft?.reg ? ` \u00b7 SimBrief reg ${esc(preview.aircraft.reg)} ignored` : ''}</small></div>
      <div class="sb-cell"><span>Initial Altitude (fl)</span><strong class="mono">${esc(preview.flight_level || 'N/A')}</strong><small>FL / ft</small></div>
      <div class="sb-cell"><span>Cost Index (civalue)</span><strong class="mono">${esc(preview.cost_index || 'N/A')}</strong><small>CI</small></div>
      <div class="sb-cell"><span>Passengers (pax)</span><strong class="mono">${preview.pax != null ? esc(preview.pax) : 'N/A'}</strong><small>PAX</small></div>
      <div class="sb-cell sb-route"><span>Route (route)</span><strong class="mono">${esc(preview.route || 'N/A')}</strong></div>
      <label class="sb-cell sb-aircraft-select"><span>File with Dispatch airframe (reg)</span>
        <select id="sb-aircraft">${options}</select>
        <small>Dispatch fleet airframe only — its registration and aircraft type are sent to SimBrief.</small>
      </label>
    </div>
    ${issues.length ? `<div class="sb-issues">${issues.map((i) => `<div class="sb-warn">✕ ${esc(i)}</div>`).join('')}</div>` : ''}
    ${warnings.length ? `<div class="sb-issues">${warnings.map((w) => `<div class="sb-note">! ${esc(w)}</div>`).join('')}</div>` : ''}
    <div class="sb-actions">
      <button type="button" class="btn primary" id="sb-file-btn"${canFile ? '' : ' disabled'}>File imported plan</button>
      <button type="button" class="btn ghost" id="sb-edit-btn"${preview.can_file ? '' : ' disabled'}>Edit in manual form</button>
      <span class="muted small">Files as <b>${esc(preview.flight_number || '')}</b>${preview.block_min != null ? ` · ${esc(preview.block_min)}' block` : ''}. You can still amend it after filing.</span>
    </div>`;
  box.classList.remove('hidden');
}

async function fileImportedPlan() {
  const preview = state.simbriefPreview;
  if (!preview) return;
  const reg = $('#sb-aircraft')?.value;
  if (!reg) {
    toast('Select a Dispatch airframe first.');
    return;
  }
  const btn = $('#sb-file-btn');
  if (btn) btn.disabled = true;
  showFilingOverlay('Filing your imported flight plan...');
  try {
    let earlyTurnaround = false;
    const previewFiledMs = Date.parse(preview.etd_utc || '');
    const earlyCheck = earlyTurnaroundCheck(reg, preview.origin?.icao || '', previewFiledMs, null);
    if (earlyCheck) {
      hideFilingOverlay();
      earlyTurnaround = await showEarlyTurnaroundConfirm(earlyCheck);
      if (!earlyTurnaround) {
        toast('Filing cancelled - adjust the SimBrief departure time for the turnaround.', 'ok');
        return;
      }
      showFilingOverlay('Filing your imported flight plan...');
    }
    const res = await api('/api/flights', {
      method: 'POST',
      body: JSON.stringify({ aircraft: reg, ...preview.filing, ...(earlyTurnaround ? { early_turnaround: true } : {}) }),
    });
    const flight = res.flight;
    const shifts = res.shifts || [];
    const coord = flight.coordinated
      ? ` (coordinated from filed ${fmtZulu(flight.filed_etd_utc)})`
      : '';
    toast(
      `Imported ${flight.flight_number} filed — ETD ${fmtZulu(flight.etd_utc)}, ETA ${fmtZulu(flight.eta_utc)}${coord}`,
      'ok',
    );
    const downstream = shifts.filter((s) => s.flight_id !== flight.id && s.shift_min > 0);
    if (downstream.length) {
      const bits = downstream.slice(0, 3).map((s) => `${s.flight_number} ${fmtZulu(s.new_etd_utc)} (+${s.shift_min}')`);
      const more = downstream.length > 3 ? ` +${downstream.length - 3} more` : '';
      toast(`ETD revised: ${bits.join(', ')}${more}`, 'ok');
    }
    state.simbriefPreview = null;
    const box = $('#sb-preview');
    box.classList.add('hidden');
    box.innerHTML = '';
    setImportStatus(`Filed ${flight.flight_number} — ${flight.origin.icao} → ${flight.dest.icao}.`);
    state.selectedId = flight.id;
    state.myFlightId = flight.id;
    await loadFlights();
    const host = $('#myflight-page');
    if (host) host.dataset.rendered = '0';
    setTab('myflight');
    renderMyFlightPage();
    window.scrollTo({ top: 0, behavior: 'auto' });
  } catch (e) {
    showFilingError(e.message);
    toast('Failed to file flight plan', 'error');
  } finally {
    if (btn) btn.disabled = false;
    hideFilingOverlay();
  }
}

/* ---------- current location (home + fleet) ---------- */

function ownFirstSorted(list) {
  const own = (f) => (typeof isMyFlight === 'function' ? isMyFlight(f) : true);
  return [...list].sort((a, b) =>
    (own(a) ? 0 : 1) - (own(b) ? 0 : 1)
    || Date.parse(a.etd_utc || 0) - Date.parse(b.etd_utc || 0));
}

function locationSummary(flights, reg = '') {
  const override = reg ? aircraftLocationOverride(reg) : '';
  if (override) {
    const ap = airportByIcao(override) || airportByCode(override) || { icao: override, name: '' };
    return {
      kind: ['LSZH', 'LSGG'].includes(override) ? 'home' : 'ground',
      title: locationLabel(override, ap),
      sub: `Moved manually - aircraft placed at ${override} (not from flights)`,
      flight: null,
      override: true,
    };
  }
  const sorted = ownFirstSorted(flights);
  const live = sorted.find((f) => f.status === 'live');
  if (live && flightIsAirborne(live)) {
    const o = live.origin.iata || live.origin.icao;
    const d = live.dest.iata || live.dest.icao;
    return {
      kind: 'live',
      title: `In flight — ${o} → ${d}`,
      sub: `${live.flight_number} airborne · ETA ${live.eta_local} ${d} LT (${fmtZulu(live.eta_utc)})`,
      flight: live,
    };
  }
  const liveGround = live && !flightIsAirborne(live)
    ? live
    : sorted.find((f) => f.status === 'live' && !flightIsAirborne(f));
  if (liveGround) {
    const arrived = liveGround.track?.in_utc || liveGround.track?.on_utc || liveGround.eta_utc;
    return {
      kind: 'ground',
      title: locationLabel(liveGround.dest.icao, liveGround.dest),
      sub: `After ${liveGround.flight_number} from ${liveGround.origin.iata || liveGround.origin.icao} · on stand ${liveGround.eta_local} LT (${fmtZulu(arrived)})`,
      flight: liveGround,
    };
  }
  const completed = sorted
    .filter((f) => f.status === 'completed')
    .sort((a, b) => Date.parse(b.eta_utc) - Date.parse(a.eta_utc));
  if (completed.length) {
    const last = completed[0];
    const arrived = last.track?.in_utc || last.eta_utc;
    return {
      kind: 'ground',
      title: locationLabel(last.dest.icao, last.dest),
      sub: `After ${last.flight_number} from ${last.origin.iata || last.origin.icao} · on blocks ${last.eta_local} LT (${fmtZulu(arrived)})`,
      flight: last,
    };
  }
  const upcoming = sorted.find((f) => f.status === 'upcoming');
  if (upcoming) {
    return {
      kind: 'ground',
      title: locationLabel(upcoming.origin.icao, upcoming.origin),
      sub: `Next departure ${upcoming.flight_number} · ${upcoming.etd_local} ${upcoming.origin.iata || upcoming.origin.icao} LT (${fmtZulu(upcoming.etd_utc)})`,
      flight: upcoming,
    };
  }
  const home = state.meta?.home || {};
  return {
    kind: 'home',
    title: locationLabel(home.icao || 'LSZH', home),
    sub: 'Home base · no flights on file yet',
    flight: null,
  };
}
// Live/active status for the UI. Only real tracker evidence (actual times, a live
// tracker status, or an airborne / rolling position) may promote a flight to LIVE.
// GSX ground phases, the clock and "next flight" guesses NEVER make an upcoming
// flight live: that made scheduled flights appear flying on the live map before
// the pilot even started the simulator.
function effectiveFlightStatus(f) {
  if (!f) return 'upcoming';
  if (f.status === 'completed' || f.status === 'cancelled' || f.status === 'live') return f.status;
  const t = f.track || {};
  const trackStatus = String(t.status || '').toLowerCase();
  if (t.out_utc || t.off_utc || t.on_utc || t.in_utc) return 'live';
  if (['boarding', 'taxi', 'airborne', 'landed'].includes(trackStatus)) return 'live';
  // Even before the first actual timestamp arrives, an airborne position or a takeoff
  // roll above 50 kt means the flight is already active.
  const pos = t.position || {};
  const og = pos.on_ground;
  if (og === 0 || og === false || og === '0' || og === 'false') return 'live';
  if ((og === 1 || og === true || og === '1' || og === 'true') && Number(pos.gs_kt || 0) > 50) return 'live';
  return f.status;
}

function withEffectiveStatus(f) {
  if (!f) return f;
  const status = effectiveFlightStatus(f);
  return status === f.status ? f : { ...f, status };
}

// True only while a live flight is actually in the air. A live flight that has
// already landed / is waiting at the stand for deboarding is ON STAND, not IN FLIGHT.
function flightHasLanded(f) {
  const t = (f && f.track) || {};
  const status = String(t.status || '').toLowerCase();
  return Boolean(f && (t.on_utc || t.in_utc || ['landed', 'in_block'].includes(status)));
}

function flightIsAirborne(f) {
  if (!f || f.status !== 'live') return false;
  const t = f.track || {};
  if (t.in_utc || t.on_utc) return false;
  const ts = String(t.status || '').toLowerCase();
  if (['landed', 'in_block', 'scheduled', 'boarding', 'taxi', 'cancelled', 'diverted'].includes(ts)) return false;
  if (ts === 'airborne') return true;
  const pos = t.position || {};
  if (pos.on_ground === 1 || pos.on_ground === true || pos.on_ground === '1') return false;
  if (pos.on_ground === 0 || pos.on_ground === false || pos.on_ground === '0') return true;
  try {
    const phase = flightPhaseFor(f);
    if (['takeoff', 'climbing', 'cruise', 'descent', 'approach', 'landing'].includes(phase)) return true;
  } catch (e) { /* ignore */ }
  return false;
}

function timingClassOf(f) {
  if (f?.status === 'cancelled') return 'cancelled';
  const code = f?.timing?.code;
  return ['on_time', 'delayed', 'late'].includes(code) ? code.replace('_', '-') : 'on-time';
}

// Home page list: only recent flights — a flight clears from Home 24 h after it ended, and
// cancelled flights are not shown (they live in My schedule in red).
function isHomeFlight(f) {
  if (!f || f.status === 'cancelled') return false;
  if (f.status === 'live') return true;
  const now = Date.now();
  const eta = Date.parse(f.eta_utc || '');
  const track = f.track || {};
  const ended = track.in_utc ? Date.parse(track.in_utc) : (track.on_utc ? Date.parse(track.on_utc) : eta);
  if (Number.isFinite(ended) && now - ended > 24 * 3600000) return false;
  return isTodayFlight(f);
}

function isTodayFlight(f) {
  const today = state.meta?.today;
  if (!today) return false;
  if (f.status === 'live') return true;
  const tzs = new Set([f.origin.tz || 'UTC', state.homeTz || 'UTC', f.dest.tz || 'UTC']);
  for (const tz of tzs) {
    if (dateInTz(f.etd_utc, tz) === today || dateInTz(f.eta_utc, tz) === today) return true;
  }
  return false;
}

/* ---------- home page ---------- */

// Home page: one compact airport-board line per flight — estimated time, flight, route,
// destination, gate and status. Clicking it opens the full Flight details on the Flights tab.
function renderTodayRow(f) {
  const orig = f.origin.iata || f.origin.icao;
  const destIata = f.dest.iata || f.dest.icao;
  const gates = f.gates || {};
  const gateText = (gates.departure || gates.arrival)
    ? `<span class="today-gate" title="Gates entered by the pilot: ${esc(f.origin.icao)} departure ${esc(gates.departure || 'N/A')} → ${esc(f.dest.icao)} arrival ${esc(gates.arrival || 'N/A')}"><i>Gate</i> ${esc(gates.departure || 'N/A')} <em>→</em> ${esc(gates.arrival || 'N/A')}</span>`
    : '';
  const destLabel = f.dest.city || f.dest.name || '';
  const blockText = Number(f.block_min) ? fmtFlightMinutes(f.block_min) : '';
  const filedEtdMs = Date.parse(f.filed_etd_utc || f.etd_utc || '');
  const etdMs = Date.parse(f.etd_utc || '');
  const etdChanged = Number.isFinite(filedEtdMs) && Number.isFinite(etdMs) && Math.abs(etdMs - filedEtdMs) >= 60000;
  const delayMin = Number(f.timing?.delay_min || 0);
  const delayNote = etdChanged && delayMin > 0 && f.status !== 'completed' && f.status !== 'cancelled'
    ? `<span class="delay-note">Expected delay ${delayMin} min</span>` : '';
  return `
    <article class="today-row ${esc(f.status)} timing-${timingClassOf(f)}" data-open-flight="${f.id}" tabindex="0" role="button"
             aria-label="${esc(f.flight_number)} ${esc(f.origin.icao)} to ${esc(f.dest.icao)} — ${esc(STATUS_LABEL[f.status] || f.status)}">
      <div class="today-times">
        <strong class="mono today-etd" title="Off-blocks ${esc(f.etd_local)} ${esc(orig)} LT">${esc(f.etd_local)}</strong>
        ${etdChanged ? `<span class="today-old-etd mono" title="Original filed ${esc(f.filed_etd_local || '')} ${esc(orig)} LT">${esc(f.filed_etd_local || showTime(f.filed_etd_utc, oTz))}</span>` : ''}
        <div class="today-time-sub">
          <span class="mono today-eta" title="On-blocks ${esc(f.eta_local)} ${esc(destIata)} LT">${esc(f.eta_local)}</span>
          <small class="today-zulu mono">${fmtZulu(f.etd_utc)}–${fmtZulu(f.eta_utc)}</small>
        </div>
        <small class="today-block">${esc(orig)} → ${esc(destIata)}${blockText ? ` · ${esc(blockText)}` : ''}</small>
      </div>
      <div class="today-main">
        <div class="today-route">
          <span class="today-flt mono">${flightNoHtml(f.flight_number)}</span>
          <span class="today-route-code">${esc(orig)} <i>→</i> ${esc(destIata)}</span>
        </div>
        <div class="today-sub">
          ${destLabel ? `<span class="today-dest">${esc(destLabel)}</span>` : ''}
          ${delayNote}
          <span class="today-ac">${esc(f.aircraft.reg)}${f.aircraft.type_icao ? ` · ${esc(f.aircraft.type_icao)}` : ''}</span>
        </div>
      </div>
      <div class="today-side">
        <div class="today-chips">${statusTimingPill(f)}</div>
        ${gateText}
      </div>
    </article>`;
}

function initHomeReveal() {
  const section = document.querySelector('.home-schedule');
  if (!section || !('IntersectionObserver' in window)) return;
  section.classList.add('reveal-ready');
  const observer = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting) {
        section.classList.add('in-view');
        observer.disconnect();
      }
    });
  }, { threshold: 0.15 });
  observer.observe(section);
}

function _heroBriefing(f) {
  const b = f && f.ofp_plan && f.ofp_plan.briefing;
  return b && typeof b === 'object' ? b : {};
}

function _heroNum(value) {
  if (value === null || value === undefined || value === '') return NaN;
  const n = Number(value);
  return Number.isFinite(n) ? n : NaN;
}

function heroPeriodBounds() {
  const tz = state.homeTz || state.meta?.home?.tz || 'UTC';
  const today = state.meta?.today || dateInTz(new Date().toISOString(), tz);
  const d = new Date(`${today}T12:00:00Z`);
  const day = (d.getUTCDay() + 6) % 7; // Monday = 0
  const weekStart = new Date(d.getTime() - day * 86400000).toISOString().slice(0, 10);
  return { today, weekStart, month: today.slice(0, 7) };
}

function heroFlightDateKey(f) {
  const t = f.track || {};
  const iso = t.out_utc || t.off_utc || f.filed_etd_utc || f.etd_utc || '';
  return dateInTz(iso, state.homeTz || state.meta?.home?.tz || 'UTC');
}

function heroInPeriod(f, period, bounds) {
  const key = heroFlightDateKey(f);
  if (!key) return false;
  if (period === 'today') return key === bounds.today;
  if (period === 'month') return key.slice(0, 7) === bounds.month;
  return key >= bounds.weekStart && key <= bounds.today;
}

function heroCareerStats(flights, period = 'week') {
  const totals = { pax: 0, dist: 0, fuel: 0, cargo: 0, hours: 0 };
  const bounds = heroPeriodBounds();
  for (const f of flights || []) {
    if (!f || f.status !== 'completed') continue;
    if (typeof isMyFlight === 'function' && !isMyFlight(f)) continue;
    if (!heroInPeriod(f, period, bounds)) continue;
    const b = _heroBriefing(f);
    const w = b.weights && typeof b.weights === 'object' ? b.weights : {};
    let pax = _heroNum(f.pax);
    if (!Number.isFinite(pax)) pax = _heroNum(b.passengers);
    if (!Number.isFinite(pax)) pax = _heroNum(b.pax_actual);
    if (!Number.isFinite(pax)) pax = _heroNum(w.pax_count);
    if (Number.isFinite(pax) && pax > 0) totals.pax += Math.round(pax);
    let dist = _heroNum(b.route_distance_nm);
    if (!Number.isFinite(dist) || dist <= 0) dist = _heroNum(f.distance_nm);
    if (Number.isFinite(dist) && dist > 0) totals.dist += dist;
    let fuel = _heroNum(b.total_burn);
    if (!Number.isFinite(fuel) || fuel <= 0) fuel = _heroNum(f.fuel_burn_kg);
    if (Number.isFinite(fuel) && fuel > 0) totals.fuel += fuel;
    let cargo = _heroNum(w.payload);
    if (!Number.isFinite(cargo)) cargo = _heroNum(w.cargo);
    if (Number.isFinite(cargo) && cargo > 0) totals.cargo += cargo;
    const t = f.track || {};
    const outMs = Date.parse(t.out_utc || '');
    const inMs = Date.parse(t.in_utc || '');
    let minutes = Number.isFinite(outMs) && Number.isFinite(inMs) && inMs > outMs
      ? (inMs - outMs) / 60000 : _heroNum(f.block_min);
    if (Number.isFinite(minutes) && minutes > 0) totals.hours += minutes / 60;
  }
  return totals;
}

function heroStatText(key, value) {
  const n = Number.isFinite(Number(value)) ? Number(value) : 0;
  if (key === 'hours') {
    return n.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  }
  return Math.round(n).toLocaleString('en-US');
}

function odometerHtml(prevText, targetText) {
  const targetDigits = targetText.replace(/[^0-9]/g, '');
  const prevDigits = prevText.replace(/[^0-9]/g, '');
  let digitIndex = 0;
  return [...targetText].map((ch) => {
    if (!/[0-9]/.test(ch)) return `<span class="odo-sep">${esc(ch)}</span>`;
    const placeFromRight = targetDigits.length - 1 - digitIndex;
    const oldDigit = Number(prevDigits[prevDigits.length - 1 - placeFromRight] ?? 0);
    const newDigit = Number(ch);
    digitIndex += 1;
    const strip = '0123456789'.split('').map((d) => `<span>${d}</span>`).join('');
    return `<span class="odo-digit" data-to="${newDigit}"><span class="odo-strip" style="transform:translateY(-${oldDigit * 1.16}em)">${strip}</span></span>`;
  }).join('');
}

function cycleDesktopHero() {
  if (uiSuspended()) return;
  if (document.hidden || state.activeTab !== 'home') return;
  const slides = $$('#hero-cycle .hero-cycle-slide');
  if (slides.length < 2) return;
  const cur = Math.max(0, slides.findIndex((s) => s.classList.contains('active')));
  const nextIdx = (cur + 1) % slides.length;
  state.heroCycleIndex = nextIdx;
  const old = slides[cur];
  const next = slides[nextIdx];
  if (old && old !== next) {
    old.classList.remove('active');
    old.classList.add('leaving-up');
    setTimeout(() => { try { old.classList.remove('leaving-up'); } catch { /* ignore */ } }, 700);
  }
  if (next) {
    next.classList.remove('leaving-up');
    void next.offsetWidth;
    next.classList.add('active');
  }
}

function renderHeroStats(flights) {
  const period = ['today', 'week', 'month'].includes(state.heroStatsPeriod) ? state.heroStatsPeriod : 'week';
  const stats = heroCareerStats(flights, period);
  const periodLabel = period === 'today' ? 'today' : (period === 'month' ? 'this month' : 'this week');
  const defs = [
    ['pax', '', 'passengers carried'],
    ['dist', 'nm', 'travelled'],
    ['fuel', 'kg', 'burnt'],
    ['cargo', 'kg', 'payload carried'],
    ['hours', 'h', 'flown'],
  ];
  $$('[data-hero-period]').forEach((btn) => {
    const active = btn.dataset.heroPeriod === period;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  const host = $('#hero-cycle');
  if (host) {
    const pilot = (state.meta?.pilot_name || '').trim() || 'Pilot';
    const welcomeHtml = `<h2 class="hero-welcome"><span class="hero-welcome-red">Welcome,</span><br /><span>${esc(pilot)}</span></h2>`;
    const slides = [welcomeHtml];
    defs.forEach(([key, unit, phrase], idx) => {
      const value = heroStatText(key, stats[key]);
      slides.push(`<div class="hero-cycle-stat"><span class="hero-cycle-kicker">${esc(periodLabel)}</span><div class="hero-cycle-value">${esc(value)}${unit ? `<span class="hero-cycle-unit">${esc(unit)}</span>` : ''}</div><div class="hero-cycle-label">${esc(phrase)} ${esc(periodLabel)}</div></div>`);
      if (idx < defs.length - 1) slides.push(welcomeHtml);
    });
    const active = ((state.heroCycleIndex % slides.length) + slides.length) % slides.length;
    const sig = slides.join('\u0001');
    if (host.dataset.sig !== sig) {
      host.dataset.sig = sig;
      host.innerHTML = slides.map((html, i) => `<div class="hero-cycle-slide${i === active ? ' active' : ''}">${html}</div>`).join('');
    }
  }
  if (!state.heroCycleTimer) {
    state.heroCycleTimer = setInterval(cycleDesktopHero, 4200);
  }
}

/* ---------- live real-world Zurich Airport board (LX / WK / 2L / CS only) ---------- */

function zrhBoardTimeHtml(row) {
  const sched = String(row.scheduled_local || '').trim() || '--:--';
  const est = String(row.estimated_local || '').trim();
  const actual = String(row.actual_local || '').trim();
  const primary = actual || est || sched;
  const changed = (actual && actual !== sched) || (!actual && est && est !== sched);
  if (!changed) return `<span class="zrh-time-main">${esc(primary)}</span>`;
  const tag = actual ? 'actual' : 'est';
  return `<span class="zrh-time-main">${esc(primary)}</span><span class="zrh-time-sub"><s>${esc(sched)}</s>${tag}</span>`;
}

function zrhBoardStatusClass(status) {
  const s = String(status || '').toLowerCase();
  if (/(cancel|closed|divert)/.test(s)) return 'bad';
  if (/(departed|landed|arrived)/.test(s)) return 'done';
  if (/(boarding|go to gate|en route|approach|rolling|expected|estimated|delayed)/.test(s)) return 'live';
  return 'quiet';
}

function zrhBoardRowHtml(row, view) {
  const code = String(row.carrier_code || '').toUpperCase();
  const airline = row.airline || ({ LX: 'SWISS', WK: 'Edelweiss', '2L': 'Helvetic', CS: 'Chair' }[code] || '');
  const acTxt = [row.aircraft, row.registration].filter(Boolean).join(' · ');
  const routeCity = row.city || row.airport_name || 'N/A';
  const routeCode = row.airport_iata || '';
  let info = '';
  if (view === 'arrivals') {
    const bits = [];
    if (row.terminal) bits.push(`Terminal ${row.terminal}`);
    if (row.belt) bits.push(`Belt ${row.belt}`);
    if (row.gate) bits.push(`Gate ${row.gate}`);
    info = bits.join(' · ') || '—';
  } else {
    const bits = [];
    if (row.gate) bits.push(`Gate ${row.gate}`);
    if (row.terminal) bits.push(`Terminal ${row.terminal}`);
    if (row.checkin) bits.push(`Check-in ${row.checkin}`);
    info = bits.join(' · ') || 'Gate —';
  }
  const status = row.status || '';
  return `<div class="zrh-board-row ${row.type === 'A' ? 'is-arr' : 'is-dep'}">
    <div class="zrh-time">${zrhBoardTimeHtml(row)}</div>
    <div class="zrh-flight"><b>${flightNoHtml(row.flight_number || '')}</b><small>${esc(airline)}${acTxt ? ` · ${esc(acTxt)}` : ''}</small></div>
    <div class="zrh-route"><b>${esc(routeCity)}</b><small>${esc(routeCode)}</small></div>
    <div class="zrh-info">${esc(info)}</div>
    <div class="zrh-status status-${zrhBoardStatusClass(status)}">${esc(status)}</div>
  </div>`;
}

function renderZrhBoard() {
  const metaEl = $('#zrh-board-meta');
  const listEl = $('#zrh-board-list');
  if (!metaEl || !listEl) return;
  const view = state.zrhBoardView === 'arrivals' ? 'arrivals' : 'departures';
  $$('.zrh-board-tab').forEach((btn) => {
    const active = btn.dataset.zrhView === view;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  const data = state.zrhBoard;
  if (!data) {
    metaEl.textContent = state.zrhBoardLoading
      ? 'Loading Zurich live board…'
      : (state.zrhBoardError ? `Zurich board unavailable: ${state.zrhBoardError}` : 'Loading Zurich live board…');
    listEl.innerHTML = `<div class="zrh-board-empty">${state.zrhBoardLoading ? 'Loading…' : 'No Zurich board data yet.'}</div>`;
    return;
  }
  let rows = Array.isArray(data[view]) ? data[view] : [];
  const filterEl = $('#zrh-time-filter');
  const timeEl = $('#zrh-time-input');
  const mode = ['all', 'now', 'time'].includes(state.zrhBoardTimeFilter) ? state.zrhBoardTimeFilter : 'all';
  if (filterEl) filterEl.value = mode;
  if (timeEl) {
    timeEl.classList.toggle('hidden', mode !== 'time');
    if (!state.zrhBoardTimeValue) {
      state.zrhBoardTimeValue = fmtTime(new Date().toISOString(), 'Europe/Zurich');
    }
    if (timeEl.value !== state.zrhBoardTimeValue) timeEl.value = state.zrhBoardTimeValue;
  }
  let fromTime = '';
  if (mode === 'now') fromTime = fmtTime(new Date().toISOString(), 'Europe/Zurich');
  if (mode === 'time') fromTime = state.zrhBoardTimeValue || fmtTime(new Date().toISOString(), 'Europe/Zurich');
  if (fromTime) {
    rows = rows.filter((row) => {
      const t = String(row.actual_local || row.estimated_local || row.scheduled_local || '').trim();
      return t && t >= fromTime;
    });
  }
  const searchEl = $('#zrh-flight-search');
  if (searchEl && searchEl.value !== (state.zrhBoardQuery || '')) searchEl.value = state.zrhBoardQuery || '';
  const query = String(state.zrhBoardQuery || '').trim().toLowerCase();
  if (query) {
    const tokens = query.split(/\s+/).filter(Boolean);
    rows = rows.filter((row) => {
      const hay = Object.values(row).map((v) => String(v ?? '')).join(' ').toLowerCase();
      return tokens.every((tok) => hay.includes(tok));
    });
  }
  const carrierDefs = [
    ['all', 'All airlines'], ['LX', 'SWISS'], ['WK', 'Edelweiss'], ['2L', 'Helvetic'], ['CS', 'Chair'],
  ];
  const carrierCounts = { all: rows.length, LX: 0, WK: 0, '2L': 0, CS: 0 };
  rows.forEach((row) => {
    const code = String(row.carrier_code || '').toUpperCase();
    if (carrierCounts[code] !== undefined) carrierCounts[code] += 1;
  });
  const wantedCarrier = ['all', 'LX', 'WK', '2L', 'CS'].includes(state.zrhBoardCarrier) ? state.zrhBoardCarrier : 'all';
  const carrierEl = $('#zrh-carrier-filters');
  if (carrierEl) {
    carrierEl.innerHTML = carrierDefs.map(([key, label]) =>
      `<button type="button" class="zrh-carrier-filter${wantedCarrier === key ? ' active' : ''}" data-zrh-carrier="${esc(key)}" aria-pressed="${wantedCarrier === key}">${esc(label)} <span>${carrierCounts[key] || 0}</span></button>`).join('');
  }
  if (wantedCarrier !== 'all') rows = rows.filter((row) => String(row.carrier_code || '').toUpperCase() === wantedCarrier);
  const carrierLabel = (carrierDefs.find(([key]) => key === wantedCarrier) || carrierDefs[0])[1];
  const updated = data.updated_at ? fmtTime(data.updated_at, 'Europe/Zurich') : '';
  const staleTxt = data.stale ? ' · Cached · airport feed temporarily unreachable' : '';
  const filterTxt = fromTime ? ` · from ${fromTime} LT` : ' · all day';
  const searchTxt = query ? ` · search "${query}"` : '';
  const carrierTxt = wantedCarrier !== 'all' ? ` · ${carrierLabel} only` : '';
  metaEl.textContent = `${data.date || ''} · Updated ${updated} LT · ${rows.length} ${view}${filterTxt}${searchTxt}${carrierTxt}${staleTxt}`;
  if (!rows.length) {
    const what = wantedCarrier === 'all' ? 'SWISS, Edelweiss, Helvetic or Chair' : carrierLabel;
    listEl.innerHTML = `<div class="zrh-board-empty">No ${esc(what)} ${esc(view)} flights match this filter/search.</div>`;
    return;
  }
  listEl.innerHTML = rows.map((row) => zrhBoardRowHtml(row, view)).join('');
}

async function loadZrhBoard(force = false) {
  if (state.zrhBoardLoading) return;
  state.zrhBoardLoading = true;
  if (!state.zrhBoard) renderZrhBoard();
  try {
    const data = await api(`/api/zurich-board${force ? '?refresh=1' : ''}`, { timeout: 20000 });
    state.zrhBoard = data;
    state.zrhBoardError = data && data.error ? String(data.error) : '';
  } catch (e) {
    state.zrhBoardError = e && e.message ? e.message : String(e);
  } finally {
    state.zrhBoardLoading = false;
    state.zrhBoardLastFetch = Date.now();
    renderZrhBoard();
  }
}

/* ---------- official airline news page (SWISS / Edelweiss / Helvetic / Chair) ---------- */

function newsDateText(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
}

const NEWS_AIRLINES = [
  { key: 'swiss', name: 'SWISS', source: 'SWISS' },
  { key: 'edelweiss', name: 'Edelweiss', source: 'Edelweiss' },
  { key: 'helvetic', name: 'Helvetic', source: 'Helvetic' },
  { key: 'chair', name: 'Chair', source: 'Chair' },
];

function newsItems() {
  return Array.isArray(state.newsFeed?.items) ? state.newsFeed.items : [];
}

function newsAirlineKey() {
  return NEWS_AIRLINES.some((a) => a.key === state.newsAirline) ? state.newsAirline : 'swiss';
}

function newsItemMatchesAirline(item, key) {
  const cfg = NEWS_AIRLINES.find((a) => a.key === key) || NEWS_AIRLINES[0];
  const source = String(item?.source || '').trim().toLowerCase();
  const link = String(item?.link || '').toLowerCase();
  if (source === cfg.source.toLowerCase()) return true;
  if (key === 'swiss') return /newsroom\.swiss\.com|swiss\.com/.test(link) && source !== 'edelweiss' && source !== 'helvetic' && source !== 'chair';
  if (key === 'edelweiss') return /flyedelweiss\.com/.test(link);
  if (key === 'helvetic') return /helvetic\.com/.test(link);
  if (key === 'chair') return /chair\.ch/.test(link);
  return false;
}

function newsReadMinutes(item) {
  const text = `${item?.title || ''} ${item?.summary || ''}`.trim();
  return Math.max(1, Math.round(text.split(/\s+/).filter(Boolean).length / 180));
}

function newsCardHtml(item, idx, { feature = false } = {}) {
  const img = /^https?:\/\//i.test(String(item.image || '')) ? item.image : '';
  const cats = Array.isArray(item.categories) ? item.categories.filter(Boolean) : [];
  const readMin = newsReadMinutes(item);
  return `<button type="button" class="news-item${feature ? ' news-feature' : ''}${img ? '' : ' no-thumb'}" data-news-index="${idx}">
      ${img ? `<span class="news-item-thumb"><img src="${esc(img)}" alt="" loading="lazy" referrerpolicy="no-referrer" /></span>` : ''}
      <span class="news-item-body">
        <span class="news-item-meta"><b>${esc(item.source || 'SWISS Group')}</b>${newsDateText(item.published) ? `<span>\u00b7 ${esc(newsDateText(item.published))}</span>` : ''}${cats.length ? `<span>\u00b7 ${esc(cats[0])}</span>` : ''}<span>\u00b7 ${readMin} min read</span></span>
        <span class="news-item-title">${esc(item.title || '')}</span>
        ${item.summary ? `<span class="news-item-summary">${esc(item.summary)}</span>` : ''}
        <span class="news-item-read">Read in app \u2192</span>
      </span>
    </button>`;
}

function renderNewsPage() {
  const host = $('#news-page');
  if (!host) return;
  const feed = state.newsFeed;
  const activeKey = newsAirlineKey();
  const tabs = NEWS_AIRLINES.map((a) => `<button type="button" class="news-tab${a.key === activeKey ? ' active' : ''}" data-news-airline="${a.key}" role="tab" aria-selected="${a.key === activeKey ? 'true' : 'false'}">${esc(a.name)}</button>`).join('');
  const head = `<div class="today-head news-page-head">
      <div>
        <span class="today-eyebrow">Official airline newsrooms</span>
        <h2>Airline News</h2>
      </div>
    </div>
    <div class="news-tabs" role="tablist" aria-label="News by airline">${tabs}</div>`;
  if (!feed) {
    const msg = state.newsError ? `News unavailable: ${esc(state.newsError)}` : 'Loading official SWISS, Edelweiss, Helvetic and Chair news\u2026';
    host.innerHTML = `${head}<div class="news-empty">${msg}</div>`;
    return;
  }
  const all = newsItems();
  const indexed = all.map((item, idx) => ({ item, idx })).filter(({ item }) => newsItemMatchesAirline(item, activeKey));
  const updated = feed.updated_at ? fmtTime(feed.updated_at, 'Europe/Zurich') : '';
  const meta = `<div class="news-page-meta">${updated ? `Updated ${esc(updated)} LT \u00b7 ` : ''}${indexed.length} ${esc((NEWS_AIRLINES.find((a) => a.key === activeKey) || {}).name || '')} stories${feed.error ? ` \u00b7 ${esc(feed.error)}` : ''}</div>`;
  if (!indexed.length) {
    host.innerHTML = `${head}${meta}<div class="news-empty">No stories returned by this official newsroom right now.</div>`;
    return;
  }
  const rows = indexed.map(({ item, idx }, pos) => newsCardHtml(item, idx, { feature: pos === 0 })).join('');
  host.innerHTML = `${head}${meta}<div class="news-list">${rows}</div>`;
}

function closeNewsArticle() {
  $('#news-article-modal')?.classList.add('hidden');
  state.newsArticleUrl = '';
}

async function openNewsArticle(item) {
  if (!item) return;
  const modal = $('#news-article-modal');
  if (!modal) return;
  const link = /^https?:\/\//i.test(String(item.link || '')) ? item.link : '';
  const img = /^https?:\/\//i.test(String(item.image || '')) ? item.image : '';
  const meta = $('#news-article-meta');
  const title = $('#news-article-title');
  const body = $('#news-article-body');
  const original = $('#news-article-original');
  if (meta) meta.textContent = `${item.source || 'SWISS Group'}${newsDateText(item.published) ? ` \u00b7 ${newsDateText(item.published)}` : ''}`;
  if (title) title.textContent = item.title || 'Article';
  if (original) {
    original.href = link || '#';
    original.classList.toggle('hidden', !link);
  }
  if (body) {
    body.innerHTML = `${img ? `<img class="news-article-hero" src="${esc(img)}" alt="" referrerpolicy="no-referrer" />` : ''}
      ${item.summary ? `<p class="news-article-lead">${esc(item.summary)}</p>` : ''}
      <div class="news-article-text" id="news-article-text"><p class="muted">Loading article\u2026</p></div>`;
  }
  state.newsArticleUrl = link;
  modal.classList.remove('hidden');
  if (!link) return;
  try {
    const data = await api(`/api/news/article?url=${encodeURIComponent(link)}`, { timeout: 20000 });
    if (state.newsArticleUrl !== link) return;
    const textEl = $('#news-article-text');
    if (!textEl) return;
    const paras = Array.isArray(data?.paragraphs) ? data.paragraphs : [];
    if (paras.length) {
      textEl.innerHTML = paras.map((p) => `<p>${esc(p)}</p>`).join('');
    } else {
      textEl.innerHTML = `<p class="muted">${esc(data?.error || 'The article body could not be loaded here. Use "Open original" to read it on the official newsroom.')}</p>`;
    }
  } catch (e) {
    if (state.newsArticleUrl !== link) return;
    const textEl = $('#news-article-text');
    if (textEl) textEl.innerHTML = `<p class="muted">${esc(e.message || 'The article body could not be loaded here.')}</p>`;
  }
}

function renderHomeNews() {
  const host = $('#home-news-slider');
  if (!host) return;
  const all = newsItems();
  if (!all.length) {
    host.innerHTML = `<div class="news-empty">${state.newsError ? `News unavailable: ${esc(state.newsError)}` : 'Loading latest news\u2026'}</div>`;
    return;
  }
  const slides = all.slice(0, 8);
  const active = ((state.homeNewsIndex % slides.length) + slides.length) % slides.length;
  host.innerHTML = `
    <div class="home-news-track">
      ${slides.map((item, i) => {
        const img = /^https?:\/\//i.test(String(item.image || '')) ? item.image : '';
        return `<button type="button" class="home-news-slide${i === active ? ' active' : ''}" data-home-news="${i}" data-news-index="${i}" aria-label="${esc(item.title || 'News story')}">
          ${img ? `<span class="home-news-bg" style="background-image:url('${esc(img)}')"></span>` : '<span class="home-news-bg"></span>'}
          <span class="home-news-shade"></span>
          <span class="home-news-content">
            <span class="home-news-meta"><b>${esc(item.source || 'SWISS Group')}</b>${newsDateText(item.published) ? ` \u00b7 ${esc(newsDateText(item.published))}` : ''}</span>
            <span class="home-news-title">${esc(item.title || '')}</span>
            ${item.summary ? `<span class="home-news-summary">${esc(item.summary)}</span>` : ''}
            <span class="home-news-read">Read in News \u2192</span>
          </span>
        </button>`;
      }).join('')}
    </div>
    <div class="home-news-dots" role="tablist" aria-label="Latest news stories">${slides.map((item, i) => `<button type="button" class="home-news-dot${i === active ? ' active' : ''}" data-home-news-dot="${i}" role="tab" aria-label="Show news story ${i + 1}: ${esc(item.title || '')}" aria-selected="${i === active ? 'true' : 'false'}"></button>`).join('')}</div>`;
}

function selectHomeNews(index) {
  const slides = $$('#home-news-slider .home-news-slide');
  if (!slides.length) return;
  const nextIdx = ((Number(index) % slides.length) + slides.length) % slides.length;
  state.homeNewsIndex = nextIdx;
  slides.forEach((el, i) => el.classList.toggle('active', i === nextIdx));
  $$('#home-news-slider [data-home-news-dot]').forEach((dot, i) => {
    dot.classList.toggle('active', i === nextIdx);
    dot.setAttribute('aria-selected', i === nextIdx ? 'true' : 'false');
  });
}

function cycleHomeNews() {
  if (document.hidden || state.activeTab !== 'home') return;
  const slides = $$('#home-news-slider .home-news-slide');
  if (slides.length < 2) return;
  const cur = Math.max(0, slides.findIndex((s) => s.classList.contains('active')));
  selectHomeNews((cur + 1) % slides.length);
}

async function loadNews(force = false) {
  if (state.newsLoading) return;
  state.newsLoading = true;
  if (!state.newsFeed) { renderNewsPage(); renderHomeNews(); }
  try {
    const data = await api(`/api/news${force ? '?refresh=1' : ''}`, { timeout: 25000 });
    state.newsFeed = data;
    state.newsError = data && data.error ? String(data.error) : '';
  } catch (e) {
    state.newsError = e && e.message ? e.message : String(e);
  } finally {
    state.newsLoading = false;
    state.newsLastFetch = Date.now();
    renderNewsPage();
    renderHomeNews();
  }
}

/* ---------- real-world departure gate suggestion while filing (ZRH only) ---------- */

function closeGateSuggestion() {
  $('#gate-suggest-modal')?.classList.add('hidden');
  state.gateSuggestion = null;
}

function showGateSuggestion(data) {
  state.gateSuggestion = data;
  const body = $('#gate-suggest-body');
  const useBtn = $('#gate-suggest-use');
  if (body) {
    const timeTxt = [data.scheduled_local, data.actual_local && data.actual_local !== data.scheduled_local ? `departed ${data.actual_local}` : '']
      .filter(Boolean).join(' · ');
    body.innerHTML = `<p class="gate-suggest-line">Real-world <b class="mono">${esc(data.flight_number || '')}</b> departed Zurich today${data.city || data.airport_iata ? ` to <b>${esc(data.city || data.airport_iata)}${data.airport_iata && data.city ? ` (${esc(data.airport_iata)})` : ''}</b>` : ''} from:</p>
      <div class="gate-suggest-value mono">Gate ${esc(data.gate || '')}</div>
      ${timeTxt ? `<p class="muted small">${esc(timeTxt)} LT · ${esc(data.status || 'Departed')}</p>` : ''}
      <p class="muted small">Use this gate for your filed departure from LSZH?</p>`;
  }
  if (useBtn) useBtn.textContent = `Use gate ${data.gate || ''}`;
  $('#gate-suggest-modal')?.classList.remove('hidden');
}

async function checkGateSuggestion() {
  if (!$('#autofill-suggest-modal')?.classList.contains('hidden')) return;
  const origin = String($('#f-origin')?.value || '').trim().toUpperCase();
  if (origin !== 'LSZH') return;
  const gateInput = $('#f-dep-gate');
  if (gateInput && gateInput.value.trim()) return;
  const fn = normalizeFlightNumberForAirline($('#f-flight-number')?.value || '');
  if (!/^(LX|WK|2L|CS)\d+$/i.test(fn)) return;
  const zuluIso = zuluInputToIso($('#f-date')?.value, $('#f-etd')?.value);
  const day = zuluIso ? dateInTz(zuluIso, 'Europe/Zurich') : String($('#f-date')?.value || '').trim();
  const key = `${fn}|${day}`;
  if (state.gateSuggestionKey === key) return;
  state.gateSuggestionKey = key;
  try {
    const params = new URLSearchParams({ flight_number: fn });
    if (day) params.set('date', day);
    const data = await api(`/api/zurich-gate-suggestion?${params.toString()}`, { timeout: 15000 });
    if (data && data.found && data.gate && !(gateInput && gateInput.value.trim())) showGateSuggestion(data);
  } catch { /* suggestion is best effort */ }
}

function scheduleGateSuggestion() {
  clearTimeout(state.gateSuggestionTimer);
  state.gateSuggestionTimer = setTimeout(() => { checkGateSuggestion(); }, 450);
}

/* ---------- Zurich timetable autofill suggestion while filing (LX / Edelweiss / Helvetic / Chair) ---------- */

function autofillFlightKey(value) {
  let text = String(value || '').toUpperCase().replace(/\s+/g, '');
  text = text.replace(/^SWR/, 'LX').replace(/^EDW/, 'WK').replace(/^OAW|^HVL/, '2L').replace(/^CSW/, 'CS');
  return text;
}

function closeAutofillSuggestion(dismiss = true) {
  if (dismiss) {
    state.autofillDismissedKey = state.autofillSuggestion?._key || state.autofillSuggestionKey || '';
  }
  $('#autofill-suggest-modal')?.classList.add('hidden');
  state.autofillSuggestion = null;
  state.autofillSuggestionKey = '';
}

function showAutofillSuggestion(data) {
  state.autofillSuggestion = data;
  const body = $('#autofill-suggest-body');
  const useBtn = $('#autofill-suggest-use');
  const airline = data.airline || data.carrier_code || '';
  const route = `${data.origin_iata || 'N/A'} \u2192 ${data.dest_iata || 'N/A'}`;
  const cities = [data.origin?.city, data.dest?.city].filter(Boolean).join(' \u2192 ');
  const when = data.scheduled_local || data.estimated_local || '';
  const dirTxt = data.direction === 'D' ? 'from Zurich' : 'to Zurich';
  if (body) {
    body.innerHTML = `<p class="gate-suggest-line">Found <b>${esc(data.flight_number || '')}</b>${airline ? ` (${esc(airline)})` : ''} ${esc(dirTxt)} in the Zurich timetable:</p>
      <div class="gate-suggest-value mono">${esc(route)}</div>
      ${cities ? `<p class="muted small">${esc(cities)}</p>` : ''}
      <p class="muted small">${[when ? `${esc(when)} LT` : '', data.gate ? `Gate ${esc(data.gate)}` : '', data.status ? esc(data.status) : ''].filter(Boolean).join(' \u00b7 ')}</p>
      <p class="muted small">Autofill flight number, callsign, airline, airports${data.direction === 'D' ? ', departure date/time and gate' : ''}? The aircraft is not autofilled.</p>`;
  }
  if (useBtn) useBtn.textContent = `Autofill ${data.flight_number || ''}`.trim();
  $('#gate-suggest-modal')?.classList.add('hidden');
  state.gateSuggestion = null;
  $('#autofill-suggest-modal')?.classList.remove('hidden');
}

async function resolveSuggestionAirport(ap) {
  if (!ap) return null;
  const isZurich = String(ap.icao || '').toUpperCase() === 'LSZH' || String(ap.iata || '').toUpperCase() === 'ZRH';
  const code = isZurich ? 'LSZH' : String(ap.icao || ap.iata || '').trim().toUpperCase();
  if (!code) return null;
  if (isZurich) {
    const local = state.airports['LSZH'] || state.meta?.home || null;
    try {
      const d = await ensureAirportDetails('LSZH');
      if (d?.airport?.icao) return d.airport;
    } catch { /* use metadata fallback */ }
    return local ? { ...local, icao: 'LSZH', iata: local.iata || 'ZRH' } : { ...ap, icao: 'LSZH' };
  }
  try {
    const d = await ensureAirportDetails(code);
    if (d?.airport?.icao) return d.airport;
  } catch { /* fall through */ }
  return airportByCode(code) || (ap.icao ? ap : null);
}

async function applyAutofillSuggestion(data) {
  const form = $('#flight-form');
  if (!form || !data) return;
  const f = form.elements;
  const [origAp, destAp] = await Promise.all([
    resolveSuggestionAirport(data.origin),
    resolveSuggestionAirport(data.dest),
  ]);
  if (!origAp?.icao || !destAp?.icao) {
    toast('Could not load airport data for autofill - try again or pick the airports manually.', 'error');
    return;
  }
  const keepReg = f.aircraft ? f.aircraft.value : '';
  const airlineCode = String(data.airline_icao || '').toUpperCase()
    || ({ LX: 'SWR', WK: 'EDW', '2L': 'OAW', CS: 'CSW' }[String(data.carrier_code || '').toUpperCase()] || '');
  if (f.airline && airlineCode) setSelectValue(f.airline, airlineCode);
  refreshFleetSelects();
  if (keepReg && f.aircraft && [...f.aircraft.options].some((o) => o.value === keepReg && !o.disabled)) {
    f.aircraft.value = keepReg;
  }
  f.flight_number.value = data.flight_number || '';
  if (f.callsign) {
    f.callsign.dataset.autoCallsign = '1';
    f.callsign.value = computedCallsign() || data.callsign || '';
  }
  const origSearch = $('#f-origin-search');
  if (origSearch) { origSearch.readOnly = false; origSearch.classList.remove('is-locked'); origSearch.title = ''; }
  setAirportPicker('origin', origAp.icao, origAp, { desiredRunway: '' });
  setAirportPicker('dest', destAp.icao, destAp, { desiredRunway: '' });
  if (data.direction === 'D') {
    const whenIso = String(data.scheduled_utc || data.estimated_utc || '');
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(whenIso)) {
      f.date.value = whenIso.slice(0, 10);
      f.etd_local.value = whenIso.slice(11, 16);
    }
    if (f.dep_gate && data.gate) f.dep_gate.value = data.gate;
  }
  updateCallsignPlaceholder();
  updateTypeField();
  updateEtdHint();
  updateAircraftAvailability();
  applyAircraftSimBriefInfo({ force: false });
  renderFormFloor();
  // Remember the imported real-world flight so changing a field afterwards never pops the
  // "import this flight?" suggestion again for the same flight number.
  state.autofillImportedFlight = autofillFlightKey(data.flight_number || f.flight_number.value || '');
  closeAutofillSuggestion(true);
  state.autofillImportedFlight = autofillFlightKey(data.flight_number || f.flight_number.value || '');
  toast(`Autofilled ${data.flight_number || 'flight'} from the Zurich timetable`, 'ok');
}

async function checkAutofillSuggestion() {
  if (state.editingId) return;
  if (!$('#flight-form')) return;
  if (!$('#autofill-suggest-modal')?.classList.contains('hidden')) return;
  const fnEl = $('#f-flight-number');
  const csEl = $('#f-callsign');
  const fnRaw = String(fnEl?.value || '').trim().toUpperCase().replace(/\s+/g, '');
  const csRaw = String(csEl?.value || '').trim().toUpperCase().replace(/\s+/g, '');
  const carrierRe = /^(?:SWR|EDW|OAW|HVL|CSW|CS|LX|WK|2L)\d+/i;
  if (!carrierRe.test(fnRaw) && !carrierRe.test(csRaw)) return;
  const digits = (fnRaw.match(/\d+/) || csRaw.match(/\d+/) || [''])[0];
  if (!digits) return;
  const origin = String($('#f-origin')?.value || '').trim().toUpperCase();
  const dest = String($('#f-dest')?.value || '').trim().toUpperCase();
  if (origin && dest && origin !== 'LSZH' && dest !== 'LSZH') return;
  const fnForQuery = /^\d+$/.test(fnRaw) ? normalizeFlightNumberForAirline(fnRaw) : fnRaw;
  if (state.autofillImportedFlight && autofillFlightKey(fnForQuery) === state.autofillImportedFlight) return;
  const zuluIso = zuluInputToIso($('#f-date')?.value, $('#f-etd')?.value);
  const day = (zuluIso ? dateInTz(zuluIso, 'Europe/Zurich') : '')
    || String($('#f-date')?.value || '').trim() || state.meta?.today || '';
  const key = `${fnForQuery}|${csRaw}|${day}`;
  if (state.autofillSuggestionKey === key || state.autofillDismissedKey === key) return;
  state.autofillSuggestionKey = key;
  try {
    const params = new URLSearchParams({ flight_number: fnForQuery, callsign: csRaw });
    if (day) params.set('date', day);
    if (origin) params.set('origin', origin);
    if (dest) params.set('dest', dest);
    const data = await api(`/api/zurich-flight-suggestion?${params.toString()}`, { timeout: 15000 });
    const nowFn = String($('#f-flight-number')?.value || '').trim().toUpperCase().replace(/\s+/g, '');
    if (state.editingId || nowFn !== fnRaw) return;
    if (data && data.found) {
      showAutofillSuggestion({ ...data, _key: key });
    }
  } catch {
    state.autofillSuggestionKey = '';
  }
}

function scheduleAutofillSuggestion() {
  clearTimeout(state.autofillSuggestionTimer);
  state.autofillSuggestionTimer = setTimeout(() => { checkAutofillSuggestion(); }, 550);
}

function scheduleFilingAssist() {
  scheduleGateSuggestion();
  scheduleAutofillSuggestion();
}

function autoCompleteDismissedIds() {
  try { return new Set(JSON.parse(sessionStorage.getItem('dispatch_auto_complete_dismissed') || '[]').map(String)); }
  catch { return new Set(); }
}
function dismissAutoComplete(id) {
  try {
    const set = autoCompleteDismissedIds();
    set.add(String(id));
    sessionStorage.setItem('dispatch_auto_complete_dismissed', JSON.stringify([...set].slice(-50)));
  } catch { /* ignore */ }
}
function maybePromptAutoComplete() {
  const modal = $('#auto-complete-modal');
  if (!modal) return;
  if (!modal.classList.contains('hidden')) return;
  const dismissed = autoCompleteDismissedIds();
  const flight = (state.flights || []).find((f) => f && f.status === 'live' && f.auto_complete_due
    && isMyFlight(f) && !dismissed.has(String(f.id)));
  if (!flight) return;
  modal.dataset.flightId = String(flight.id);
  const sub = $('#auto-complete-sub');
  if (sub) sub.textContent = `${flight.flight_number} ${flight.origin.iata || flight.origin.icao} → ${flight.dest.iata || flight.dest.icao} is still waiting for deboarding. Mark it completed now?`;
  modal.classList.remove('hidden');
}

const TODAY_IDLE_LINES = [
  'Ready to fly? Time to go!',
  'The cockpit is ready — where are we heading, captain?',
  'Coffee is ready. The sky is waiting.',
  'Clear skies ahead — a perfect day to fly.',
  'No flights on the board — where to next, captain?',
  'Time to take off and make it a great flight.',
];

function todayIdleHtml(title) {
  const n = TODAY_IDLE_LINES.length;
  const lines = TODAY_IDLE_LINES.map((line, i) =>
    `<span class="today-idle-line" style="animation-duration:${n * 4}s;animation-delay:${i * 4}s">${esc(line)}</span>`).join('');
  return `<div class="today-empty today-idle">
    <span class="today-empty-title">${esc(title)}</span>
    <span class="today-idle-stage" aria-live="polite">${lines}</span>
  </div>`;
}

const HOME_WEATHER_CITIES = [
  { code: 'LSZH', iata: 'ZRH', city: 'Zurich', name: 'Zurich Airport' },
  { code: 'LSGG', iata: 'GVA', city: 'Geneva', name: 'Geneva Airport' },
];

const HOME_WEATHER_LINE_SETS = {
  snow_cold: [
    'Snowy and cold today \u2014 a perfect excuse for a hot chocolate while the runway lights glow.',
    'Snow is falling and the air is crisp \u2014 wrap up warm and enjoy the winter wonderland.',
    'Cold and snowy \u2014 take it slow on the roads and keep a warm drink close by.',
    'Fresh snow and freezing air \u2014 the view is postcard-perfect, so dress in your warmest layers.',
    'Bitterly cold with snow in the air \u2014 warm gloves and an extra scarf will make all the difference.',
    'A proper winter day \u2014 snow on the ground, crisp air and a hot drink waiting when you land.',
  ],
  snow_mild: [
    'Snow is falling \u2014 take it slow, stay warm and enjoy the winter view.',
    'Light snow in the air \u2014 a beautiful day to watch the flakes drift past the window.',
    'A dusting of snow today \u2014 keep warm and give yourself a little extra time to get to the airport.',
    'Snowflakes in the air \u2014 the apron looks magical, just watch your step on the way out.',
    'Gentle snow outside \u2014 perfect weather for a cozy jacket and a warm drink.',
    'Winter is showing off today \u2014 enjoy the snowy scene and stay snug.',
  ],
  storm: [
    'Thunderstorms around \u2014 stay safe, keep dry and watch the storm roll by.',
    'Stormy skies today \u2014 maybe wait it out with a hot drink before heading out.',
    'Thunder is rumbling nearby \u2014 stay indoors if you can and enjoy the show from the window.',
    'Heavy showers and thunder about \u2014 keep an eye on the radar and travel safely.',
    'A proper storm is passing through \u2014 best enjoyed from a dry spot with a warm cup.',
    'Lightning in the distance \u2014 stay weather-aware and give yourself extra time today.',
  ],
  rain_cold: [
    'Rainy and chilly \u2014 grab a warm coat and a cup of tea before heading out.',
    'Cold rain outside \u2014 perfect weather for a blanket, a book and something warm to drink.',
    'Wet and cool today \u2014 take an umbrella and give yourself extra time on the way to the airport.',
    'Cold and rainy \u2014 a warm jacket and waterproof shoes are the order of the day.',
    'Grey skies and steady rain \u2014 a hot drink on the way will brighten the journey.',
    'Chilly rain is falling \u2014 stay dry, stay warm and take it easy on the roads.',
  ],
  rain_mild: [
    'Rain is moving through \u2014 take an umbrella and enjoy the sound of it on the windows.',
    'A little rain never stopped a good flight \u2014 keep dry and enjoy the fresh air.',
    'Showers on and off today \u2014 pack a light rain jacket just in case.',
    'Damp and mild today \u2014 a light waterproof layer is all you need.',
    'Passing showers today \u2014 the air smells fresh and the skies will clear in between.',
    'Rainy spells on the way \u2014 take an umbrella and enjoy a cozy coffee stop.',
  ],
  mist: [
    'Misty and calm \u2014 visibility is low, so take your time and travel safely.',
    'Foggy start to the day \u2014 drive carefully and let the world wake up slowly.',
    'Soft mist in the air \u2014 a quiet, mysterious kind of morning.',
    'Low cloud and mist today \u2014 allow a little extra time for the journey.',
    'Gentle fog over the airfield \u2014 a calm, still day with a hushed atmosphere.',
    'Hazy and peaceful today \u2014 take things slow and enjoy the quiet mood.',
  ],
  freezing: [
    'Freezing cold today! Wrap up warm, grab a hot chocolate and keep your gloves handy.',
    'Brr \u2014 it is properly freezing out there. Hat, scarf and a hot drink are essential!',
    'Very cold today \u2014 layer up and treat yourself to a warm drink before the flight.',
    'Icy air today \u2014 watch out for slippery paths and keep warm from head to toe.',
    'Freezing temperatures \u2014 a thermal coat and something hot in your hands are a must.',
    'Crisp and icy outside \u2014 the sky is clear, but the cold means business today.',
  ],
  cold: [
    'Cold weather today! Make sure to grab a cup of hot chocolate and stay warm.',
    'Cold weather today! A warm scarf and a cup of hot chocolate sound like a great idea.',
    'Chilly and crisp \u2014 perfect weather for a hot drink and a cozy jacket.',
    'Bundle up today \u2014 a warm coat will make the crisp air much more enjoyable.',
    'A cold snap is here \u2014 keep your hands warm and enjoy a warm drink before departure.',
    'Fresh and cold outside \u2014 a good scarf and a coffee on the go are a winning combo.',
  ],
  chilly: [
    'Chilly out there \u2014 a warm jacket and a hot drink before the flight are a good idea.',
    'A bit chilly today \u2014 grab a sweater and enjoy the crisp fresh air.',
    'Cool morning \u2014 a light jacket will keep you comfortable while you travel.',
    'There is a nip in the air today \u2014 a warm layer will keep things cozy.',
    'Brisk and fresh outside \u2014 perfect for a brisk walk and a warm coffee.',
    'A chilly breeze is blowing \u2014 pack a jacket and enjoy the clean air.',
  ],
  cool: [
    'Cool and crisp \u2014 perfect flying weather with a light jacket.',
    'Fresh and cool today \u2014 great conditions for a smooth climb into clear skies.',
    'A crisp, cool day \u2014 the kind of weather that makes flying feel wonderful.',
    'Pleasantly cool out there \u2014 ideal conditions for a calm, comfortable flight.',
    'Cool air and nice visibility \u2014 a lovely day to be on the apron.',
    'Refreshing and cool today \u2014 perfect weather to get moving.',
  ],
  mild: [
    'Mild and pleasant today \u2014 ideal conditions for a smooth flight.',
    'Lovely mild weather today \u2014 perfect for a walk on the apron before departure.',
    'Comfortable temperatures and calm skies \u2014 a great day to travel.',
    'Gentle, mild air today \u2014 easy conditions and a great day to be out and about.',
    'A balanced, pleasant day \u2014 light layers are all you need.',
    'Calm and comfortable weather \u2014 a really nice day for flying.',
  ],
  warm: [
    'Warm and sunny \u2014 bring some water and enjoy the clear skies.',
    'Warm sunshine today \u2014 stay hydrated and enjoy the bright blue sky.',
    'A beautifully warm day \u2014 grab a cold drink and take in the view.',
    'Sunny and warm \u2014 sunglasses and a bottle of water are a good idea today.',
    'A gorgeous warm day \u2014 perfect conditions for a smooth, sunny flight.',
    'Plenty of sunshine today \u2014 stay cool and enjoy the summer feel.',
  ],
  hot: [
    'Hot day! Stay hydrated and keep cool before heading to the airport.',
    'It is scorching today \u2014 plenty of water, shade and maybe an ice cream before the flight.',
    'Very hot outside \u2014 take it easy and stay cool until departure.',
    'Summer heat is on \u2014 drink plenty of water and keep out of the midday sun.',
    'A really hot one today \u2014 light clothes, cold drinks and slow steps.',
    'The sun is blazing \u2014 stay cool and keep hydrated throughout the day.',
  ],
  clear: [
    'Clear skies today \u2014 a gorgeous day for flying.',
    'Blue skies all the way \u2014 visibility is fantastic and the views will be stunning.',
    'Not a cloud in sight \u2014 enjoy a beautiful day in the air.',
    'Sunshine and blue skies \u2014 the cockpit views will be spectacular today.',
    'Crystal-clear skies \u2014 perfect conditions for a smooth, scenic flight.',
    'A bright, clear day \u2014 enjoy every minute of the view.',
  ],
  cloudy: [
    'Soft clouds overhead \u2014 calm skies and a great day to be in the air.',
    'Partly cloudy skies today \u2014 smooth conditions and pleasant temperatures for flying.',
    'A blanket of clouds overhead \u2014 cozy weather and a calm day ahead.',
    'Clouds drifting by \u2014 calm and steady weather, with a soft grey sky.',
    'Mostly cloudy today \u2014 a cool, even light and smooth conditions up above.',
    'Cloudy but calm \u2014 a quiet day with good visibility between the layers.',
  ],
  default: [
    'A lovely day to be in the air.',
    'Blue skies and smooth flying ahead.',
    'The sky is waiting \u2014 enjoy your flight.',
    'Whatever the weather, it is always a good day to fly.',
    'Conditions look calm \u2014 have a great flight.',
  ],
};

function homeWeatherLine(w, seed = '', variant = 0) {
  if (!w) return 'The sky is waiting \u2014 have a great flight.';
  // Stable per station / conditions / day, then rotated by variant so the message
  // changes from time to time while staying matched to the actual weather.
  const stamp = new Date().toISOString().slice(0, 10);
  const keyText = `${seed}|${stamp}|${w.condition || ''}|${w.temperature_c ?? ''}|${w.label || ''}`;
  let h = 0;
  for (let i = 0; i < keyText.length; i += 1) h = ((h * 31) + keyText.charCodeAt(i)) >>> 0;
  const shift = Math.max(0, Math.floor(Number(variant) || 0));
  const pick = (key) => {
    const list = HOME_WEATHER_LINE_SETS[key] || HOME_WEATHER_LINE_SETS.default;
    return list[(h + shift) % list.length];
  };
  const temp = Number(w.temperature_c);
  const cond = String(w.condition || '').toLowerCase();
  const label = String(w.label || '').toLowerCase();
  const wet = ['rain', 'drizzle', 'thunderstorm', 'snow'].includes(cond);
  if (cond === 'snow') return pick(temp <= 0 ? 'snow_cold' : 'snow_mild');
  if (cond === 'thunderstorm') return pick('storm');
  if (wet) return pick(temp <= 10 ? 'rain_cold' : 'rain_mild');
  if (cond === 'fog' || cond === 'mist' || cond === 'haze') return pick('mist');
  if (Number.isFinite(temp)) {
    if (temp <= -5) return pick('freezing');
    if (temp <= 0) return pick('cold');
    if (temp <= 7) return pick('chilly');
    if (temp <= 14) return pick('cool');
    if (temp <= 22) return pick('mild');
    if (temp <= 29) return pick('warm');
    return pick('hot');
  }
  if (cond === 'clear') return pick('clear');
  if (cond === 'cloudy' || cond === 'overcast' || cond === 'partly_cloudy') return pick('cloudy');
  return label ? `Today looks ${label} \u2014 enjoy the view from the cockpit.` : pick('default');
}

function forecastDayLabel(dateStr, index = 0) {
  if (index === 0) return 'Today';
  if (index === 1) return 'Tomorrow';
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(dateStr || ''));
  if (!m) return `Day ${index + 1}`;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  if (Number.isNaN(d.getTime())) return dateStr;
  return d.toLocaleDateString('en-GB', { weekday: 'short' });
}

function homeWeatherInfoItems(w) {
  if (!w) return ['Weather unavailable'];
  const windDir = w.wind_dir;
  const windSpd = w.wind_speed_kt != null && Number.isFinite(Number(w.wind_speed_kt)) ? Math.round(Number(w.wind_speed_kt)) : null;
  const windGust = w.wind_gust_kt != null && Number.isFinite(Number(w.wind_gust_kt)) ? Math.round(Number(w.wind_gust_kt)) : null;
  const windTxt = windDir != null
    ? `${typeof windDir === 'number' ? `${String(Math.round(windDir)).padStart(3, '0')}\u00b0` : String(windDir)} ${windSpd != null ? windSpd : 'N/A'} kt${windGust != null ? ` G${windGust}` : ''}`
    : (windSpd === 0 || (windSpd == null && windGust == null) ? 'calm' : `${windSpd != null ? `${windSpd} kt` : 'N/A'}${windGust != null ? ` G${windGust}` : ''}`);
  const visNum = Number(w.visibility_km);
  const visTxt = w.visibility_km != null && Number.isFinite(visNum)
    ? (visNum >= 9.95 && visNum <= 10.05 ? '10 km+' : `${weatherNumber(visNum)} km`)
    : 'N/A';
  const cloudTxt = (Array.isArray(w.clouds) ? w.clouds : []).slice(0, 3)
    .map((c) => `${c.cover || ''}${c.base_ft != null ? ` ${Math.round(Number(c.base_ft))} ft` : ''}`.trim())
    .filter(Boolean).join(' \u00b7 ') || String(w.cloud_cover || 'N/A');
  const items = [
    `Wind ${windTxt}`,
    `Visibility ${visTxt}`,
    `QNH ${w.qnh_hpa != null ? `${Math.round(Number(w.qnh_hpa))} hPa` : 'N/A'}`,
    `Humidity ${w.humidity_pct != null ? `${Math.round(Number(w.humidity_pct))}%` : 'N/A'}`,
    `Clouds ${cloudTxt}`,
  ];
  if (w.dewpoint_c != null && Number.isFinite(Number(w.dewpoint_c))) {
    items.push(`Dew point ${Math.round(Number(w.dewpoint_c))}\u00b0C`);
  }
  return items;
}

function startHomeWeatherInfoColumns(entries) {
  clearInterval(state.homeWeatherInfoTimer);
  state.homeWeatherInfoTimer = null;
  const slots = (entries || []).map((entry) => ({
    id: entry.id,
    items: Array.isArray(entry.items) ? entry.items : [],
    index: 0,
  })).filter((slot) => slot.id && slot.items.length);
  if (!slots.length) return;
  const paint = (slot) => {
    const el = document.getElementById(slot.id);
    if (el) el.innerHTML = `<span class="hw-info-item">${esc(slot.items[slot.index])}</span>`;
  };
  slots.forEach(paint);
  if (slots.every((slot) => slot.items.length < 2)) return;
  state.homeWeatherInfoTimer = setInterval(() => {
    if (document.hidden || state.activeTab !== 'home') return;
    slots.forEach((slot) => {
      slot.index = (slot.index + 1) % slot.items.length;
      paint(slot);
    });
  }, 2300);
}

async function loadHomeWeather(force = false) {
  const now = Date.now();
  const lastOk = state.homeWeatherAt || 0;
  const lastFail = state.homeWeatherAtFail || 0;
  // 10 minutes between good loads; after a failure retry in 20 s instead of leaving
  // "Weather unavailable" on the welcome page for 10 minutes.
  const wait = lastFail > lastOk ? 20000 : 10 * 60000;
  if (!force && Math.max(lastOk, lastFail) && now - Math.max(lastOk, lastFail) < wait) return;
  if (state.homeWeatherLoading) return;
  state.homeWeatherLoading = true;
  let failed = false;
  try {
    await Promise.all(HOME_WEATHER_CITIES.map(async (city) => {
      try {
        const data = await api(`/api/metar?station=${encodeURIComponent(city.code)}${force ? '&force=true' : ''}`, { timeout: 15000 });
        const prev = state.metarData[city.code];
        if (data && data.weather) {
          // A real report (even a stale one the server flags with an error) beats "unavailable".
          state.metarData[city.code] = data;
          if (data.error || data.stale) failed = true;
        } else if (prev && prev.weather) {
          failed = true; // keep showing the last good report
        } else {
          state.metarData[city.code] = data || { station: city.code, weather: null, error: 'unavailable' };
          failed = true;
        }
      } catch (e) {
        failed = true;
        const prev = state.metarData[city.code];
        if (!(prev && prev.weather)) {
          state.metarData[city.code] = prev || { station: city.code, weather: null, error: e.message || 'unavailable' };
        }
      }
    }));
  } finally {
    state.homeWeatherLoading = false;
  }
  if (failed) state.homeWeatherAtFail = Date.now();
  else { state.homeWeatherAt = Date.now(); state.homeWeatherAtFail = 0; }
  renderHomeWeather();
  if (failed) {
    clearTimeout(state.homeWeatherRetryTimer);
    state.homeWeatherRetryTimer = setTimeout(() => {
      state.homeWeatherRetryTimer = null;
      if (document.hidden || state.activeTab !== 'home' || uiSuspended()) return;
      loadHomeWeather().catch(() => {});
    }, 20000);
  }
}

function homeWeatherColumnHtml(city, data, mode) {
  const w = data && data.weather;
  const daily = (data && Array.isArray(data.daily))
    ? data.daily.filter((d) => d && d.condition && Number.isFinite(Date.parse(d.date || '')))
    : [];
  const cat = String((data && data.flight_category) || (w && w.flight_category) || 'N/A').toUpperCase();
  const colMode = mode === 'forecast' && daily.length ? 'forecast' : 'now';
  const head = `<div class="hw-col-head">
      <div><span class="hw-city">${esc(city.name)}</span><b class="mono">${esc(city.code)}</b></div>
      ${colMode === 'forecast'
        ? '<span class="hw-forecast-kicker">Next few days</span>'
        : (cat && cat !== 'N/A' ? `<span class="hw-cat hw-cat-${esc(cat.toLowerCase())}">${esc(cat)}</span>` : '')}
    </div>`;
  if (!w && !daily.length) {
    return `<article class="hw-col" data-city="${esc(city.code)}">${head}
      <div class="hw-loading">${data && data.error ? `Weather unavailable for ${esc(city.city)}.` : `Loading ${esc(city.city)} weather\u2026`}</div>
    </article>`;
  }
  if (colMode === 'forecast') {
    const first = daily[0] || {};
    return `<article class="hw-col" data-city="${esc(city.code)}">
      ${head}
      <div class="hw-inner hw-forecast">
        <div class="hw-copy">
          <div class="hw-days">${daily.slice(0, 4).map((d, i) => `
            <div class="hw-day">
              <span class="hw-day-icon" aria-hidden="true">${weatherIcon(d.condition || 'unknown')}</span>
              <span class="hw-day-name">${esc(forecastDayLabel(d.date, i))}</span>
              <span class="hw-day-temps"><strong>${d.tmax_c != null ? `${Math.round(Number(d.tmax_c))}\u00b0` : '--'}</strong><i>${d.tmin_c != null ? `${Math.round(Number(d.tmin_c))}\u00b0` : '--'}</i></span>
            </div>`).join('')}</div>
        </div>
      </div>
      <p class="hw-line" id="hw-line-slot-${esc(city.code)}">${esc(homeWeatherLine(w || first, city.code, state.homeWeatherLineVariant))}</p>
    </article>`;
  }
  if (!w) {
    return `<article class="hw-col" data-city="${esc(city.code)}">${head}
      <div class="hw-loading">${data && data.error ? `Weather unavailable for ${esc(city.city)}.` : `Loading ${esc(city.city)} weather\u2026`}</div>
    </article>`;
  }
  const temp = weatherNumber(w.temperature_c, 0);
  const tempTxt = temp != null ? `${temp}\u00b0C` : 'N/A';
  const infoItems = homeWeatherInfoItems(w);
  return `<article class="hw-col" data-city="${esc(city.code)}">
    ${head}
    <div class="hw-inner">
      <span class="hw-icon" aria-hidden="true">${weatherIcon(w.condition || 'unknown')}</span>
      <div class="hw-copy">
        <div class="hw-topline"><span class="hw-temp">${esc(tempTxt)}</span><span class="hw-cond">${esc(w.label || 'Current conditions')}</span></div>
        <div class="hw-info-line" id="hw-info-slot-${esc(city.code)}" aria-live="polite"><span class="hw-info-item">${esc(infoItems[0] || '')}</span></div>
      </div>
    </div>
    <p class="hw-line" id="hw-line-slot-${esc(city.code)}">${esc(homeWeatherLine(w, city.code, state.homeWeatherLineVariant))}</p>
  </article>`;
}

function ensureHomeWeatherLineRotation() {
  if (state.homeWeatherLineTimer) return;
  state.homeWeatherLineTimer = setInterval(() => {
    if (document.hidden || state.activeTab !== 'home' || uiSuspended()) return;
    state.homeWeatherLineVariant = (Number(state.homeWeatherLineVariant) || 0) + 1;
    HOME_WEATHER_CITIES.forEach((city, cityIndex) => {
      const fadeDelay = cityIndex * 900;
      const fadeTimer = setTimeout(() => {
        if (document.hidden || state.activeTab !== 'home' || uiSuspended()) return;
        const data = state.metarData[city.code];
        if (!data) return;
        const el = document.getElementById(`hw-line-slot-${city.code}`);
        if (!el) return;
        const w = data.weather;
        const daily = Array.isArray(data.daily) ? data.daily.filter((d) => d && d.condition) : [];
        const first = daily[0] || {};
        const text = homeWeatherLine(w || first, city.code, state.homeWeatherLineVariant);
        el.classList.add('is-fading');
        const swapTimer = setTimeout(() => {
          if (document.getElementById(`hw-line-slot-${city.code}`) !== el) return;
          el.textContent = text;
          el.classList.remove('is-fading');
        }, 460);
        state.homeWeatherLineSwapTimers = [...(state.homeWeatherLineSwapTimers || []).slice(-9), swapTimer];
      }, fadeDelay);
      state.homeWeatherLineSwapTimers = [...(state.homeWeatherLineSwapTimers || []).slice(-9), fadeTimer];
    });
  }, 7000);
}

function renderHomeWeather() {
  const host = $('#home-weather-card');
  if (!host) return;
  const tabs = $('#hw-city-tabs');
  if (tabs) tabs.innerHTML = '';
  const columns = HOME_WEATHER_CITIES.map((city) => ({
    city,
    data: state.metarData[city.code] || null,
  }));
  const anyForecast = columns.some(({ data }) =>
    Boolean(data && Array.isArray(data.daily) && data.daily.filter((d) => d && d.condition).length));
  const mode = state.homeWeatherMode === 'forecast' && anyForecast ? 'forecast' : 'now';
  state.homeWeatherMode = mode;

  const sig = [mode, ...columns.map(({ city, data }) => {
    const w = data && data.weather;
    const daily = (data && Array.isArray(data.daily)) ? data.daily : [];
    return [city.code, data && data.observed_at || '',
      daily.map((d) => `${d.date}:${d.condition}:${d.tmax_c}:${d.tmin_c}`).join(','),
      w ? `${w.condition}:${w.temperature_c}:${w.label}:${w.wind_dir}:${w.wind_speed_kt}:${w.visibility_km}:${w.qnh_hpa}:${w.humidity_pct}:${w.dewpoint_c}` : 'no-w',
      data && data.flight_category || ''].join('|');
  })].join('||');

  if (host.dataset.hwSig !== sig) {
    host.dataset.hwSig = sig;
    host.innerHTML = `<div class="hw-columns">${columns.map(({ city, data }) => homeWeatherColumnHtml(city, data, mode)).join('')}</div>`;
    const infoEntries = [];
    if (mode === 'now') {
      columns.forEach(({ city, data }) => {
        const w = data && data.weather;
        const daily = (data && Array.isArray(data.daily)) ? data.daily : [];
        if (w && !daily.length) infoEntries.push({ id: `hw-info-slot-${city.code}`, items: homeWeatherInfoItems(w) });
        else if (w) infoEntries.push({ id: `hw-info-slot-${city.code}`, items: homeWeatherInfoItems(w) });
      });
    }
    // Columns without forecast still show "now" while the other side switches to forecast.
    columns.forEach(({ city, data }) => {
      const w = data && data.weather;
      const daily = (data && Array.isArray(data.daily)) ? data.daily.filter((d) => d && d.condition) : [];
      const colMode = mode === 'forecast' && daily.length ? 'forecast' : 'now';
      if (mode === 'forecast' && colMode === 'now' && w) {
        infoEntries.push({ id: `hw-info-slot-${city.code}`, items: homeWeatherInfoItems(w) });
      }
    });
    if (infoEntries.length) startHomeWeatherInfoColumns(infoEntries);
    else {
      clearInterval(state.homeWeatherInfoTimer);
      state.homeWeatherInfoTimer = null;
    }
  }

  ensureHomeWeatherLineRotation();

  const key = `${mode}|${anyForecast ? '1' : '0'}`;
  if (state.homeWeatherTimerKey !== key) {
    clearTimeout(state.homeWeatherTimer);
    state.homeWeatherTimer = null;
    state.homeWeatherTimerKey = key;
    if (!anyForecast) return;
    const delay = mode === 'forecast' ? 6500 : 5200;
    state.homeWeatherTimer = setTimeout(() => {
      state.homeWeatherTimer = null;
      state.homeWeatherTimerKey = '';
      if (document.hidden || state.activeTab !== 'home') return;
      state.homeWeatherMode = state.homeWeatherMode === 'now' ? 'forecast' : 'now';
      renderHomeWeather();
    }, delay);
  }
}

function renderHome() {
  const meta = state.meta;
  if (!meta) return;
  refreshToday();
  const heroName = $('#hero-name');
  if (heroName) heroName.textContent = (meta.pilot_name || '').trim() || 'Pilot';
  const heroHome = $('#hero-home');
  if (heroHome) heroHome.textContent = meta.home?.icao || 'LSZH';
  const heroDate = $('#hero-date');
  if (heroDate) {
    heroDate.textContent = `${formatDay(meta.today)} · ${meta.home?.iata || 'ZRH'} local`;
  }

  const flights = (state.flights || []).map(withEffectiveStatus);
  renderHeroStats(flights);
  renderHomeNews();
  renderHomeWeather();
  loadHomeWeather().catch(() => {});
  // The hero "Current location" is the signed-in pilot's own location only. A friend's
  // completed/live flight to another airport must never change MY current location.
  const ownFlights = flights.filter((f) => (typeof isMyFlight === 'function' ? isMyFlight(f) : true));
  const loc = locationSummary(ownFlights);
  const heroLoc = $('#hero-location');
  if (heroLoc) heroLoc.textContent = loc.title;
  const heroSub = $('#hero-location-sub');
  if (heroSub) heroSub.textContent = loc.sub;

  const todays = flights
    .filter(isHomeFlight)
    .sort((a, b) => Date.parse(b.etd_utc) - Date.parse(a.etd_utc)); // latest on top
  const todayLabel = $('#today-label');
  if (todayLabel) {
    todayLabel.textContent = meta.today ? `Today · ${formatDay(meta.today)}` : 'Today';
  }

  const counts = { live: 0, upcoming: 0, completed: 0 };
  todays.forEach((f) => { if (counts[f.status] !== undefined) counts[f.status] += 1; });
  const summary = $('#home-summary');
  if (summary) {
    summary.innerHTML = todays.length ? [
      `<span><b>${todays.length}</b>${todays.length === 1 ? 'flight' : 'flights'} today</span>`,
      counts.live ? `<span class="live"><b>${counts.live}</b>active</span>` : '',
      counts.upcoming ? `<span><b>${counts.upcoming}</b>scheduled</span>` : '',
      counts.completed ? `<span><b>${counts.completed}</b>completed</span>` : '',
    ].join('') : '';
  }

  const board = $('#home-schedule-board');
  if (!board) return;
  if (!flights.length) {
    board.innerHTML = todayIdleHtml('No flight plans on file yet');
    return;
  }
  if (!todays.length) {
    board.innerHTML = todayIdleHtml('No flights scheduled for today');
    return;
  }
  board.innerHTML = todays.map(renderTodayRow).join('');
}

function openFlightInRotation(id) {
  state.selectedId = Number(id);
  setTab('rotation');
  renderChain();
  renderWatch();
  requestAnimationFrame(() => {
    if (window.matchMedia('(max-width: 1000px)').matches) {
      $('.watch-panel')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  });
}

/* ---------- airframe rotation chain ---------- */

function pickDefaultFlight(flights) {
  const own = (f) => (typeof isMyFlight === 'function' ? isMyFlight(f) : true);
  const live = [...flights]
    .filter((f) => f.status === 'live')
    .sort((a, b) => (own(a) ? 0 : 1) - (own(b) ? 0 : 1)
      || Date.parse(a.etd_utc || 0) - Date.parse(b.etd_utc || 0)
      || Number(a.id) - Number(b.id));
  if (live.length) return live[0].id;
  const upcoming = flights
    .filter((f) => f.status === 'upcoming')
    .sort((a, b) => (own(a) ? 0 : 1) - (own(b) ? 0 : 1)
      || Date.parse(a.etd_utc || 0) - Date.parse(b.etd_utc || 0));
  if (upcoming.length) return upcoming[0].id;
  const usable = flights.filter((f) => f.status !== 'cancelled');
  if (usable.length) return usable[usable.length - 1].id;
  return null;
}

function trackerDisplayName() {
  const name = String((state.tracker && state.tracker.name) || '').toLowerCase();
  return name === 'volanta' ? 'Volanta' : 'ElevateX';
}

// ElevateX / Volanta must be running for the flight to be tracked. When a live flight exists
// but the tracker is not returning any live states, show a clear pop-up asking to start it.
function liveTrackerMissing() {
  // MSFS paused (read through SimConnect): ElevateX/Volanta stop publishing while paused;
  // that is expected, so never complain about a lost tracker - show SIM PAUSED instead.
  if (state.simPaused && state.simDetected) return null;
  const tr = state.tracker || {};
  if (tr.detected !== false) return null;
  const live = (state.flights || []).filter((f) => {
    if (f.status !== 'live') return false;
    const tr = f.track || {};
    if (tr.on_utc || tr.in_utc) return false;
    return !['landed', 'in_block', 'cancelled', 'diverted'].includes(String(tr.status || '').toLowerCase());
  });
  if (!live.length) return null;
  const name = trackerDisplayName();
  return { name, error: tr.error || '', live };
}

function renderTrackerPill() {
  const pill = $('#tracker-pill');
  if (!pill) return;
  const tr = state.tracker || null;
  if (!tr) {
    pill.classList.add('hidden');
    return;
  }
  const name = trackerDisplayName();
  const simDetected = state.simDetected !== false;
  const paused = Boolean(state.simPaused) && simDetected;
  const undetected = !simDetected;
  const online = !paused && tr.detected !== false && !tr.error;
  pill.classList.remove('hidden', 'online', 'offline', 'paused', 'undetected');
  pill.classList.add(paused ? 'paused' : (undetected ? 'undetected' : (online ? 'online' : 'offline')));
  const logo = name === 'volanta' ? '/static/tracker-volanta.png' : '/static/tracker-elevatex.png';
  const simLabel = paused ? 'SIM PAUSED' : (undetected ? 'SIM NOT DETECTED' : '');
  pill.innerHTML = `<img class="tracker-pill-logo" src="${logo}" alt="${esc(name)}" /><span class="tracker-pill-dot" aria-hidden="true"></span>`
    + (simLabel ? `<span class="tracker-pill-state">${simLabel}</span>` : '');
  pill.title = paused
    ? 'MSFS paused - tracking resumes automatically when you unpause the simulator.'
    : (undetected
      ? 'MSFS / SimConnect is not detected - start MSFS with SimConnect available to detect pause and resume.'
      : (online
        ? `${name} tracking is online`
        : (tr.error || `${name} is offline - start ${name} and make sure the flight is active.`)));
}

function syncTrackerAlert() {
  const modal = $('#tracker-alert-modal');
  if (modal) modal.classList.add('hidden');
  renderTrackerPill();
}

async function loadFlights({ force = false } = {}) {
  const qs = new URLSearchParams();
  if (force) qs.set('force_track', 'true');
  try {
    const params = qs.toString();
    const data = await api(`/api/flights${params ? `?${params}` : ''}`);
    const incomingFlights = data.flights || [];
    const prevStatusById = new Map((state.flights || []).map((f) => [String(f.id), f.status]));
    let completedNow = null;
    if (state.flightsInitialized) {
      for (const f of incomingFlights) {
        if (!f || f.status !== 'completed' || !isMyFlight(f)) continue;
        const prev = prevStatusById.get(String(f.id));
        if (!prev || prev === 'completed' || prev === 'cancelled') continue;
        if (state.completedRecapShown && state.completedRecapShown[f.id]) continue;
        completedNow = f;
      }
    }
    state.flights = incomingFlights;
    state.flightsInitialized = true;
    if (data.fleet_changed) {
      try { await refreshMeta(); refreshFleetSelects(); } catch { /* keep current fleet */ }
    }
    state.tracker = data.tracker || {};
    if (Object.prototype.hasOwnProperty.call(data, 'sim_detected')) state.simDetected = Boolean(data.sim_detected);
    if (Object.prototype.hasOwnProperty.call(data, 'sim_paused')) state.simPaused = Boolean(data.sim_paused) && state.simDetected !== false;
    if (Object.prototype.hasOwnProperty.call(data, 'follow_flight_id')) {
      const fid = data.follow_flight_id;
      state.followFlightId = fid != null && fid !== '' ? String(fid) : null;
    }
    renderTrackerPill();
    state.filingFloor = data.filing_floor || null;
    state.filingFloors = Array.isArray(data.filing_floors) ? data.filing_floors : (data.filing_floor ? [data.filing_floor] : []);
    refreshToday();
    loadGsxStatus();
    const err = state.tracker.error || null;
    // Tracker errors are shown discreetly in the top-bar pill, never as a popup/toast.
    state.lastTrackerError = err;
    syncTrackerAlert();

    const selectedNow = state.flights.find((f) => f.id === state.selectedId);
    if (!selectedNow || selectedNow.status === 'cancelled') {
      state.selectedId = pickDefaultFlight(state.flights);
    }
    renderFormFloor();
    // Only render the tab the user is actually looking at - inactive tabs render when
    // switched to via setTab(). This keeps polling from rebuilding hidden DOM every 2 s.
    const activeTabNow = state.activeTab;
    if (activeTabNow === 'rotation') {
      renderChain();
      const activeEl = document.activeElement;
      const typingInWatch = activeEl && activeEl.closest && activeEl.closest('#watch-body')
        && ['INPUT', 'SELECT', 'TEXTAREA'].includes(activeEl.tagName);
      if (!typingInWatch && !holdCancelButton) renderWatch();
    }
    if (activeTabNow === 'home') {
      renderHome();
      refreshLiveMapAfterFlights();
    }
    if (activeTabNow === 'livemap') updateLiveTab();
    if (activeTabNow === 'myflight' && !holdCancelButton) renderMyFlightPage();
    if (activeTabNow === 'myschedule' && !holdCancelButton) renderMySchedulePage();
    if (activeTabNow === 'fleet') renderFleet();
    updateAircraftAvailability();
    maybePromptAutoComplete();
    if (state.scheduleReg && !$('#schedule-modal')?.classList.contains('hidden')) {
      const schedAc = findFleetAircraft(state.scheduleReg);
      if (schedAc) renderAircraftSchedule(schedAc);
    }
    if (completedNow) {
      // A flight that just finished closes from My flight and opens its Flight review.
      if (!state.completedRecapShown) state.completedRecapShown = {};
      state.completedRecapShown[completedNow.id] = true;
      if (String(state.myFlightId || '') === String(completedNow.id)) state.myFlightId = null;
      const mfHost = $('#myflight-page');
      if (mfHost) mfHost.dataset.rendered = '0';
      if (state.activeTab === 'myflight' && !holdCancelButton) renderMyFlightPage();
      openFlightRecap(completedNow.id, state.activeTab);
    }
    if (state.appStarted) schedulePoll();
  } catch (e) {
    clientLog('ERROR', 'loadFlights failed', e && (e.stack || e.message || String(e)));
    toast(e.message);
    // Never leave the home / chain / schedule placeholders stuck on "Loading." when the
    // first fetch fails or times out (slow network, tracker/cloud outage).
    try {
      const tabNow = state.activeTab;
      if (tabNow === 'rotation') { renderChain(); renderWatch(); }
      if (tabNow === 'home') { renderHome(); refreshLiveMapAfterFlights(); }
      if (tabNow === 'livemap') updateLiveTab();
      if (tabNow === 'myflight' && !holdCancelButton) renderMyFlightPage();
      if (tabNow === 'myschedule' && !holdCancelButton) renderMySchedulePage();
      if (tabNow === 'fleet') renderFleet();
    } catch { /* keep the shell usable */ }
    if (state.appStarted) schedulePoll();
  }
}

function selectFlight(id) {
  const target = findFlight(id);
  if (target && target.status === 'cancelled') {
    toast('Cancelled flights cannot be opened.');
    return;
  }
  state.selectedId = Number(id);
  state.detailTab = '';
  state.watchTab = 'live';
  state.weatherSide = 'arrival';
  renderChain();
  renderWatch();
  if (window.matchMedia('(max-width: 1000px)').matches) {
    $('.watch-panel')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

function renderFormFloor() {
  const hint = $('#form-hint');
  if (!hint) return;
  const regSelect = $('#f-aircraft');
  const reg = String(regSelect?.value || '').trim().toUpperCase();
  const floors = Array.isArray(state.filingFloors) ? state.filingFloors : (state.filingFloor ? [state.filingFloor] : []);
  const floor = state.editingId ? null : floors.find((f) => String(f.registration || '').toUpperCase() === reg);
  if (!floor) {
    hint.classList.remove('floor-warning');
    hint.textContent = DEFAULT_FORM_HINT;
    return;
  }
  const lastFlight = findFlight(floor.last_flight_id);
  const lastDest = lastFlight?.dest || {};
  const tz = lastDest.tz || floor.turnaround_tz || 'UTC';
  const airport = lastDest.iata || lastDest.icao || floor.turnaround_airport || '';
  const unlockLocal = fmtTime(floor.unlock_utc, tz);
  const etaLocal = fmtTime(floor.last_eta_utc, tz);
  hint.classList.add('floor-warning');
  hint.innerHTML =
    `<b>${esc(floor.registration)} is active</b> — new flight plans cannot be filed on ` +
    `${esc(floor.registration)} or on any active registration until ` +
    `<span class="mono">${esc(fmtZulu(floor.unlock_utc))}</span> ` +
    `(${esc(unlockLocal)} ${esc(airport)} LT): last scheduled flight ` +
    `<b>${esc(floor.last_flight_number)}</b> lands <span class="mono">${esc(fmtZ(floor.last_eta_utc))}</span> ` +
    `(${esc(etaLocal)} LT) + ${esc(floor.turnaround_min)} min turnaround.`;
}

const CHAIN_STATUS_FILTERS = ['all', 'live', 'upcoming', 'completed'];

// When a completed flight actually ended: actual in-block, then actual landing, then
// scheduled/coordinated arrival. Cancelled flights have no actuals and fall back to ETD.
function flightRecencyMs(f) {
  const t = f?.track || {};
  const candidates = f?.status === 'cancelled'
    ? [f?.etd_utc, f?.filed_etd_utc, f?.eta_utc]
    : [t.in_utc, t.on_utc, f?.eta_utc, f?.etd_utc, f?.filed_etd_utc];
  for (const value of candidates) {
    const ms = Date.parse(value || '');
    if (Number.isFinite(ms)) return ms;
  }
  return 0;
}

// Most recent completed/past flight first, across ALL pilots (no own-flight boost).
function compareRecentPast(a, b) {
  const diff = flightRecencyMs(b) - flightRecencyMs(a);
  if (diff) return diff;
  return Number(b?.id || 0) - Number(a?.id || 0);
}

// Flights list order: active flights first (the oldest live flight on top ? the one that has
// been running longest), then scheduled departures (soonest first, own flight first), then
// completed/past flights newest-first across all pilots.
function sortChainFlights(list) {
  const own = (f) => (typeof isMyFlight === 'function' ? isMyFlight(f) : true);
  const rankOf = (f) => ({ live: 0, upcoming: 1, completed: 2, cancelled: 2 }[f.status] ?? 1);
  const etdOf = (f) => {
    const ms = Date.parse(f.filed_etd_utc || f.etd_utc || '');
    return Number.isFinite(ms) ? ms : 0;
  };
  return [...list].sort((a, b) => {
    const ra = rankOf(a), rb = rankOf(b);
    if (ra !== rb) return ra - rb;
    if (ra >= 2) return compareRecentPast(a, b);
    // My own live/upcoming flight always comes before another pilot's flight.
    const oa = own(a) ? 0 : 1, ob = own(b) ? 0 : 1;
    if (oa !== ob) return oa - ob;
    const ta = etdOf(a), tb = etdOf(b);
    if (ta !== tb) return ta - tb;
    return Number(a.id) - Number(b.id);
  });
}

function renderChain() {
  const board = $('#chain-board');
  const summary = $('#chain-summary');
  if (!board || !summary) return;
  const all = (state.flights || []).map(withEffectiveStatus);
  if (!all.length) {
    summary.innerHTML = '';
    board.innerHTML =
      '<div class="empty">No flight plans on file.<br>' +
      '<span class="muted">Import your latest SimBrief OFP on the Flight Plan tab — or file your first flight plan manually.</span></div>';
    return;
  }
  const regFiltered = state.chainFilter
    ? all.filter((f) => f.aircraft.reg === state.chainFilter)
    : all;
  const statusFilter = CHAIN_STATUS_FILTERS.includes(state.chainStatus) ? state.chainStatus : 'all';
  const counts = { live: 0, upcoming: 0, completed: 0 };
  regFiltered.forEach((f) => {
    if (counts[f.status] !== undefined) counts[f.status] += 1;
  });
  // Status/count filters live in one compact dropdown at the top of the Flights page.
  const statusOptions = [
    ['all', `${regFiltered.length} ${regFiltered.length === 1 ? 'flight' : 'flights'}`],
    ['live', `${counts.live} live`],
    ['upcoming', `${counts.upcoming} scheduled`],
    ['completed', `${counts.completed} completed`],
  ];
  summary.innerHTML = `<label class="chain-status-drop"><span>Show</span><select id="chain-status-select" aria-label="Filter flights by status">${statusOptions.map(([key, label]) => `<option value="${key}"${statusFilter === key ? ' selected' : ''}>${esc(label)}</option>`).join('')}</select></label>`;

  const visible = regFiltered.filter((f) =>
    statusFilter === 'all'
    || (statusFilter === 'live' && f.status === 'live')
    || (statusFilter === 'upcoming' && f.status === 'upcoming')
    || (statusFilter === 'completed' && f.status === 'completed'));
  if (!visible.length) {
    const what = statusFilter === 'all' ? 'filed' : ({ live: 'active', upcoming: 'scheduled', completed: 'completed' }[statusFilter] || statusFilter);
    board.innerHTML = `<div class="empty">No ${esc(what)} flights${state.chainFilter ? ` for ${esc(state.chainFilter)}` : ''}.` +
      (statusFilter !== 'all' ? ' <button type="button" class="btn tiny ghost" data-chain-status="all">Show all flights</button>' : '') + '</div>';
    return;
  }

  // Flights board sections: LIVE flights first (my own live flight on top), then Upcoming
  // flights, then Past flights (completed + cancelled, newest first).
  const sortedVisible = sortChainFlights(visible);
  const sections = [
    { key: 'live', title: 'LIVE flights', items: sortedVisible.filter((f) => f.status === 'live') },
    { key: 'upcoming', title: 'Upcoming flights', items: sortedVisible.filter((f) => f.status === 'upcoming') },
    { key: 'past', title: 'Past flights', items: sortedVisible.filter((f) => f.status === 'completed' || f.status === 'cancelled') },
  ].filter((sec) => sec.items.length);
  board.innerHTML = sections.map((sec) => `
    <section class="flight-section flight-section-${sec.key}">
      <header class="flight-section-head">
        <h3>${sec.title}</h3>
        <span class="flight-section-count">${sec.items.length}</span>
      </header>
      <div class="chain-rows">${sec.items.map(renderRow).join('')}</div>
    </section>`).join('');
}

/* ---------- slip: flight progression (off-blocks -> on-blocks) with a plane icon ---------- */

// Top-view airliner silhouette pointing right, used on the progress bar.
const LEG_PLANE_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12c-.8-1.1-2.4-1.1-3.4-1.1h-4.2L9.2 3.4C9 3.1 8.6 3 8.2 3H7c-.3 0-.5.3-.4.6l3 7.3H5.4L4.1 8.9c-.11-.15-.3-.2-.5-.2h-.7c-.2 0-.4.2-.3.4l.8 2.9-.8 2.9c-.1.2.1.4.3.4h.7c.2 0 .39-.05.5-.2l1.3-2h4.2l-3 7.3c-.1.3.1.6.4.6h1.2c.4 0 .8-.1 1-.4l5.2-7.5h4.2c1 0 2.6 0 3.4-1.1z" fill="currentColor"/></svg>';

// Great-circle distance in nautical miles between two {lat, lon} points.
function gcDistanceNm(a, b) {
  const lat1 = Number(a?.lat), lon1 = Number(a?.lon), lat2 = Number(b?.lat), lon2 = Number(b?.lon);
  if (![lat1, lon1, lat2, lon2].every(Number.isFinite)) return NaN;
  const toRad = (deg) => (deg * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const h = Math.sin(dLat / 2) ** 2
    + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 2 * 3440.065 * Math.asin(Math.min(1, Math.sqrt(h)));
}

// Share of the route already flown, from the tracker's live position (0..1), or NaN when
// the aircraft position or the airport coordinates are not available.
function trackedProgress(f, t) {
  const pos = t && t.position;
  if (!pos || pos.lat == null || pos.lon == null) return NaN;
  const total = gcDistanceNm(f.origin, f.dest);
  const flown = gcDistanceNm(f.origin, pos);
  if (!Number.isFinite(total) || total < 1 || !Number.isFinite(flown)) return NaN;
  return Math.min(1, Math.max(0, flown / total));
}

// Progression take-off -> landing / on-blocks. The bar only starts moving once the aircraft
// is actually airborne and then follows the tracker's live position along the route (falling
// back to elapsed time between take-off ATOT = track.off_utc and ETA when no position is
// available). It stays parked at the start while boarding or taxiing (tracker status or only
// off-blocks AOBT known), and it is pinned full the moment the tracker reports the aircraft
// on the ground (ALDT = track.on_utc) — so the plane never keeps sliding after touchdown.
function legProgress(f) {
  const t = f.track || {};
  const status = String(t.status || '').toLowerCase();
  const nowMs = Date.now();
  const etdMs = Date.parse(f.etd_utc);
  const etaMs = Date.parse(f.eta_utc);
  const outMs = t.out_utc ? Date.parse(t.out_utc) : NaN;   // AOBT (off-blocks)
  const offMs = t.off_utc ? Date.parse(t.off_utc) : NaN;   // ATOT (airborne)
  const onMs = t.on_utc ? Date.parse(t.on_utc) : NaN;      // ALDT (landed)
  const inMs = t.in_utc ? Date.parse(t.in_utc) : NaN;      // AIBT (on-blocks)
  const blockMs = Math.max(1, Number(f.block_min) || 0) * 60000;
  const plannedEnd = Number.isFinite(etaMs) ? etaMs : (Number.isFinite(etdMs) ? etdMs + blockMs : NaN);
  const lastKnown = Number.isFinite(onMs) ? onMs : (Number.isFinite(etdMs) ? etdMs : nowMs);
  const startRef = Number.isFinite(offMs) ? offMs : lastKnown;
  const hasTrack = Boolean(t.status) || Number.isFinite(outMs) || Number.isFinite(offMs)
    || Number.isFinite(onMs) || Number.isFinite(inMs);
  const completed = f.status === 'completed' || Number.isFinite(inMs);
  const landed = completed || Number.isFinite(onMs) || ['landed', 'in_block'].includes(status);

  if (completed) {
    return {
      p: 1,
      state: 'done',
      startMs: startRef,
      endMs: Number.isFinite(inMs) ? inMs : (Number.isFinite(plannedEnd) ? plannedEnd : nowMs),
      title: `Flight completed${Number.isFinite(inMs) ? ` — on blocks ${fmtZulu(t.in_utc)}` : ''}`,
    };
  }
  // Touchdown (ALDT) or tracker status "landed": the flying part is over — full bar, parked.
  if (landed) {
    const endMs = Number.isFinite(onMs) ? onMs : (Number.isFinite(plannedEnd) ? plannedEnd : nowMs);
    const when = Number.isFinite(onMs) ? ` at ${fmtZulu(t.on_utc)}` : '';
    const due = Number.isFinite(etaMs) ? ` · on-blocks due ${fmtZulu(f.eta_utc)}` : '';
    return {
      p: 1,
      state: 'landed',
      startMs: startRef,
      endMs: Math.max(endMs, startRef + 1),
      title: `Landed${when}${due}`,
    };
  }

  // Not landed yet: parked at the start until the aircraft is actually airborne.
  // A planned ETD passing on the clock (or a gate/taxi state) must never move the plane.
  const posGround = t && t.position && typeof t.position === 'object'
    ? t.position.on_ground
    : undefined;
  const posGrounded = posGround === true || posGround === 1 || posGround === '1' || posGround === 'true';
  const grounded = ['scheduled', 'boarding', 'taxi', 'on_stand', 'delayed', 'cancelled'].includes(status)
    || posGrounded;
  const posAirborne = posGround === false || posGround === 0 || posGround === '0' || posGround === 'false';
  const airborne = !grounded && (Number.isFinite(offMs) || status === 'airborne' || posAirborne);
  let startMs = NaN;
  if (Number.isFinite(offMs)) startMs = offMs;                  // actual take-off time
  else if (airborne && Number.isFinite(etdMs)) startMs = etdMs;  // airborne without an off time yet
  if (!Number.isFinite(startMs) || !Number.isFinite(plannedEnd) || plannedEnd <= startMs || !airborne) {
    let title = 'Not airborne yet — waiting for take-off';
    if (grounded || Number.isFinite(outMs)) {
      const what = status === 'taxi' ? 'taxiing' : (status === 'boarding' || status === 'on_stand') ? 'boarding' : 'off-blocks';
      const when = Number.isFinite(outMs)
        ? ` ${fmtZulu(t.out_utc)}`
        : (Number.isFinite(etdMs) ? ` · planned ${fmtZulu(f.etd_utc)}` : '');
      title = `Not airborne yet — ${what}${when}`;
    } else if (Number.isFinite(etdMs) && nowMs < etdMs) {
      const until = Math.max(0, Math.round((etdMs - nowMs) / 60000));
      title = `Not airborne yet — take-off in ${fmtFlightMinutes(until)}`;
    }
    return {
      p: 0,
      state: 'pre',
      startMs: Number.isFinite(startMs) ? startMs : nowMs,
      endMs: Number.isFinite(plannedEnd) && plannedEnd > nowMs ? plannedEnd : nowMs + 1,
      title,
    };
  }
  const timeP = Math.min(1, Math.max(0, (nowMs - startMs) / (plannedEnd - startMs)));
  const posP = trackedProgress(f, t);
  const hasPos = Number.isFinite(posP);
  const p = hasPos ? posP : timeP;
  const overdue = nowMs >= plannedEnd;
  const left = Math.max(0, Math.round((plannedEnd - nowMs) / 60000));
  const title = overdue
    ? `In flight — past planned on-blocks ${fmtZulu(f.eta_utc)} (not landed yet)`
    : `In flight — ${Math.round(p * 100)}% done${hasPos ? ' (tracked position)' : ''} · on-blocks in ${fmtFlightMinutes(left)}`;
  return { p, state: 'in-air', startMs, endMs: plannedEnd, title, sync: hasPos ? 'pos' : 'time' };
}

// Keeps the plane gliding along every slip's bar (called once a second from tickCountdowns).
function updateLegProgress() {
  const now = Date.now();
  $$('.leg-progress[data-progress]').forEach((el) => {
    let p;
    if (el.dataset.state === 'done' || el.dataset.state === 'landed') p = 1;
    else if (el.dataset.state === 'pre') p = 0;
    else if (el.dataset.sync === 'pos') return;   // position-based: refreshed with the tracker poll
    else {
      const start = Number(el.dataset.start);
      const end = Number(el.dataset.end);
      if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return;
      p = Math.min(1, Math.max(0, (now - start) / (end - start)));
    }
    el.style.setProperty('--p', p.toFixed(4));
  });
}

function updateLegStripLive() {
  const now = Date.now();
  $$('.leg[data-flight-id]').forEach((el) => {
    const f = findFlight(Number(el.dataset.flightId));
    if (!f) return;
    const airEl = el.querySelector('[data-leg-air]');
    if (airEl) {
      const airMin = Math.max(0, Math.round(airTimeMin(f, now)));
      const txt = `${airMin >= 60 ? fmtFlightMinutes(airMin) : `${airMin}m`} air time`;
      if (airEl.textContent !== txt) airEl.textContent = txt;
    }
    const remEl = el.querySelector('[data-leg-remaining]');
    if (remEl) {
      const txt = legRemainingText(f, now);
      if (remEl.textContent !== txt) remEl.textContent = txt;
    }
  });
}

/* ---------- shared flight helpers: air time, timeline colours, timing gradient, weather ---------- */

// Displayed "air time": live/current airborne time when the tracker has a take-off time
// (now - ATOT while airborne, ALDT - ATOT once landed). Planned SimBrief air time is the
// fallback for upcoming / untracked flights.
function airTimeMin(f, nowMs = Date.now()) {
  const t = (f && f.track) || {};
  const offMs = t.off_utc ? Date.parse(t.off_utc) : NaN;
  const onMs = t.on_utc ? Date.parse(t.on_utc) : NaN;
  if (Number.isFinite(offMs)) {
    if (Number.isFinite(onMs)) return Math.max(0, (onMs - offMs) / 60000);
    if (f?.status !== 'completed') return Math.max(0, (nowMs - offMs) / 60000);
  }
  if (f?.status === 'live') return 0;
  const air = Number(f?.air_time_min);
  if (Number.isFinite(air) && air > 0) return air;
  return Math.max(0, Number(f?.block_min) || 0);
}

function fmtOffsetMin(min) {
  const m = Math.round(Number(min) || 0);
  return `${m > 0 ? '+' : ''}${m} min`;
}

const TIMING_COLORS = { ok: '#29CE1F', delayed: '#ff7400', late: '#E60005' };
function timingBand(delayMin) {
  if (delayMin >= 45) return 'late';
  if (delayMin >= 15) return 'delayed';
  return 'ok';
}

// Tracking-line colouring: the line is green while on time (or early), orange when the delay is
// 15-44 min and red at 45+ min. The delay is interpolated from the actual/projected departure
// delay to the current arrival delay, so the colour changes at the point in the flight where
// the delay crossed a band (and changes back if the flight recovers time).
function legTimingGradient(f) {
  const timing = f.timing || {};
  if (f.status === 'completed' || f.status === 'cancelled') return '';
  const filedMs = Date.parse(f.filed_etd_utc || f.etd_utc);
  if (!Number.isFinite(filedMs)) return '';
  const t = f.track || {};
  const outMs = t.out_utc ? Date.parse(t.out_utc) : NaN;
  const blockMs = Math.max(1, Number(f.block_min) || 0) * 60000;
  let dep = 0;
  if (Number.isFinite(outMs)) dep = Math.max(0, Math.round((outMs - filedMs) / 60000));
  else if (f.coordinated && f.turn) dep = Math.max(0, Number(f.turn.shift_min || 0));
  let arr = Math.max(0, Number(timing.delay_min || 0));
  const fc = flightForecast(f);
  if (fc.airborne && Number.isFinite(fc.etaMs)) {
    arr = Math.max(0, Math.round((fc.etaMs - (filedMs + blockMs)) / 60000));
  }
  if (dep === arr) {
    const band = timingBand(dep);
    return band === 'ok' ? '' : `linear-gradient(90deg, ${TIMING_COLORS[band]} 0% 100%)`;
  }
  // Points where the linearly interpolated delay crosses the 15 / 45 minute thresholds.
  const pts = [0, 1];
  for (const th of [15, 45]) {
    if ((dep - th) * (arr - th) < 0) pts.push((th - dep) / (arr - dep));
  }
  pts.sort((a, b) => a - b);
  const parts = [];
  for (let i = 0; i < pts.length - 1; i += 1) {
    const x0 = pts[i];
    const x1 = pts[i + 1];
    const mid = Math.max(0, dep + (arr - dep) * ((x0 + x1) / 2));
    parts.push(`${TIMING_COLORS[timingBand(mid)]} ${(x0 * 100).toFixed(1)}% ${(x1 * 100).toFixed(1)}%`);
  }
  if (parts.every((part) => part.startsWith(TIMING_COLORS.ok))) return '';
  return `linear-gradient(90deg, ${parts.join(', ')})`;
}

function legRemainingText(f, now = Date.now()) {
  if (!f || f.status === 'completed' || f.status === 'cancelled') return '';
  const t = f.track || {};
  const arrived = Boolean(t.on_utc) || Boolean(t.in_utc);
  const airborne = typeof flightIsAirborne === 'function' && flightIsAirborne(f);
  let remainMs = NaN;
  let atMs = NaN;
  if (f.status === 'live' && airborne) {
    const fc = flightForecast(f, now);
    atMs = Number.isFinite(fc.landingMs) ? fc.landingMs : (Number.isFinite(fc.etaMs) ? fc.etaMs : NaN);
    if (arrived) remainMs = 0;
    else if (Number.isFinite(atMs)) remainMs = Math.max(1000, atMs - now);
  } else {
    const estMin = Number(f.air_time_min) > 0 ? Number(f.air_time_min) : (Number(f.block_min) || 0);
    if (estMin > 0) remainMs = estMin * 60000;
    const etaMs = Date.parse(f.eta_utc || '');
    if (Number.isFinite(etaMs)) atMs = etaMs;
  }
  if (!Number.isFinite(remainMs)) return '';
  const dTz = f.dest?.tz || 'UTC';
  const clock = Number.isFinite(atMs)
    ? (isZuluMode() ? fmtZulu(new Date(atMs).toISOString()) : `${fmtTime(new Date(atMs).toISOString(), dTz)} LT`)
    : '';
  const totalMin = Math.max(0, Math.round(remainMs / 60000));
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  return `in ${h}h ${String(m).padStart(2, '0')}m${clock ? ` (${clock})` : ''}`;
}

// Flights tracker slip: read-only, compact — times (in LT or Zulu), flight + route + aircraft,
// status/timing/gate chips and the timing-coloured, position-synced tracking line.
function renderRow(f) {
  const selected = f.id === state.selectedId;
  const orig = f.origin.iata || f.origin.icao;
  const destIata = f.dest.iata || f.dest.icao;
  const cancelled = f.status === 'cancelled';
  const timingCode = cancelled
    ? 'cancelled'
    : (['on_time', 'delayed', 'late'].includes(f.timing?.code) ? f.timing.code : 'on_time');
  const timingClass = timingCode.replace('_', '-');
  const oTz = f.origin.tz || 'UTC';
  const dTz = f.dest.tz || 'UTC';
  const airMin = Math.max(0, Math.round(airTimeMin(f)));
  const airLabel = airMin >= 60 ? fmtFlightMinutes(airMin) : `${airMin}m`;
  const legRemaining = legRemainingText(f);
  const prog = legProgress(f);
  const grad = legTimingGradient(f);
  const gates = f.gates || {};
  const gateText = (gates.departure || gates.arrival)
    ? `<span class="leg-gate" title="Gates (entered by the pilot): ${esc(orig)} departure ${esc(gates.departure || 'N/A')} → ${esc(destIata)} arrival ${esc(gates.arrival || 'N/A')}"><i>Gate</i> ${esc(gates.departure || 'N/A')} <em>→</em> ${esc(gates.arrival || 'N/A')}</span>`
    : '';
  const trk = f.track || {};
  const schedDepIso = f.etd_utc || '';
  const schedArrIso = f.eta_utc || '';
  const actualDepIso = trk.out_utc || trk.off_utc || '';
  let arrTargetIso = trk.in_utc || trk.on_utc || '';
  if (!arrTargetIso && f.status === 'live') {
    try {
      const fc = flightForecast(f);
      if (fc && Number.isFinite(Number(fc.etaMs))) arrTargetIso = new Date(Number(fc.etaMs)).toISOString();
    } catch { /* ignore */ }
  }
  const arrEstIso = arrTargetIso || schedArrIso;
  const depChanged = Boolean(actualDepIso) && timesDiffer(schedDepIso, actualDepIso);
  const arrChanged = Boolean(arrEstIso) && timesDiffer(schedArrIso, arrEstIso);
  const schedBigEtd = showTime(schedDepIso, oTz);
  const schedBigEta = showTime(schedArrIso, dTz);
  const bigEtd = depChanged ? showTime(actualDepIso, oTz) : schedBigEtd;
  const bigEta = arrChanged ? showTime(arrEstIso, dTz) : schedBigEta;
  const filedEtdMs = Date.parse(f.filed_etd_utc || f.etd_utc || '');
  const etdMs = Date.parse(f.etd_utc || '');
  const etdChanged = !depChanged && Number.isFinite(filedEtdMs) && Number.isFinite(etdMs) && Math.abs(etdMs - filedEtdMs) >= 60000;
  const filedBigEtd = showTime(f.filed_etd_utc || f.etd_utc, oTz);
  const delayMin = Number(f.timing?.delay_min || 0);
  const delayNote = etdChanged && delayMin > 0 && f.status !== 'completed' && f.status !== 'cancelled'
    ? `<span class="delay-note" title="Expected delay from the delayed inbound turnaround + return flight estimate + 5 min margin">Expected delay ${delayMin} min</span>`
    : '';
  return `
    <article class="leg timing-${timingClass} ${esc(f.status)}${selected ? ' selected' : ''}" data-flight-id="${f.id}"
             data-timing="${timingCode}"
             aria-label="${esc(f.flight_number)} ${esc(f.origin.icao)} to ${esc(f.dest.icao)} — ${esc(f.timing?.label || timingCode)}">
      <div class="leg-time" title="Off-blocks ${esc(showTime(f.etd_utc, oTz))} · On-blocks ${esc(showTime(f.eta_utc, dTz))}">
        <strong${depChanged ? ' class="time-actual"' : ''}>${esc(bigEtd)}</strong>
        ${depChanged
          ? `<span class="leg-old-etd mono" title="Scheduled off-blocks ${esc(schedBigEtd)} — actual/live departure shown above">${esc(schedBigEtd)}</span>`
          : (etdChanged ? `<span class="leg-old-etd mono" title="Original filed off-blocks ${esc(f.filed_etd_local || filedBigEtd)} ${esc(orig)} LT">${esc(filedBigEtd)}</span>` : '')}
        <span class="arr-time${arrChanged ? ' time-actual' : ''}">${esc(bigEta)}</span>
        ${arrChanged ? `<span class="leg-old-eta mono" title="Scheduled on-blocks ${esc(schedBigEta)} — actual/live arrival shown above">${esc(schedBigEta)}</span>` : ''}
      </div>
      <div class="leg-main">
        <div class="leg-head">
          <span class="leg-flightwrap">${flightCycleHtml(f)}${f.ferry ? '<span class="ferry-tag" title="Ferry flight — empty positioning, destination not served by the airline">FERRY</span>' : ''}</span>
          <span class="route" title="${esc(f.origin.icao)} → ${esc(f.dest.icao)}">${esc(orig)} <i>→</i> ${esc(destIata)}</span>
          <span class="leg-op" title="Operating aircraft and airline">
            <span class="leg-reg mono">${esc(f.aircraft.reg)}</span>
            <span class="leg-airline">${esc(flightAirlineLabel(f))}</span>
          </span>
        </div>
        ${(delayNote || gateText) ? `<div class="leg-sub">${delayNote}${gateText}</div>` : ''}
        ${cancelled ? '' : `
        <div class="leg-progress ${prog.state}" data-progress data-start="${prog.startMs}" data-end="${prog.endMs}"
             data-state="${prog.state}" data-sync="${prog.sync || 'time'}" style="--p:${prog.p.toFixed(4)}${grad ? `;--lp-grad:${esc(grad)}` : ''}" title="${esc(prog.title)}">
          <span class="lp-labels"><span title="Off-blocks (ETD)">Off-blocks ${esc(bigEtd)}</span><span title="On-blocks (ETA)">On-blocks ${esc(bigEta)}</span></span>
          <span class="lp-bar">
            <span class="lp-fill"></span>
            <span class="lp-dot lp-start"></span>
            <span class="lp-dot lp-end"></span>
            <span class="lp-plane">${LEG_PLANE_SVG}</span>
          </span>
          <span class="leg-progress-foot">
            <span></span>
            <span class="leg-air-big mono" data-leg-air>${esc(airLabel)} air time</span>
            <span class="leg-remain mono" data-leg-remaining>${esc(legRemaining)}</span>
          </span>
        </div>`}
      </div>
      <div class="leg-side">
        ${statusTimingPill(f)}
        <div class="leg-side-pilot" title="Pilot: ${esc(flightPilotName(f))}"><i>Pilot</i><strong>${esc(flightPilotName(f))}</strong></div>
      </div>
    </article>`;
}

/* ---------- flight following ---------- */

/* Flight-detail dropdowns: nested <details> (turnaround services, handling notes, flight
   plan log) remember their open state across the live re-renders. */
const DETAIL_DEFAULT_OPEN = {};

function detailOpenAttr(sec, defaultOpen = Boolean(DETAIL_DEFAULT_OPEN[sec])) {
  const pref = state.detailOpen ? state.detailOpen[sec] : undefined;
  const open = pref === undefined ? Boolean(defaultOpen) : Boolean(pref);
  return open ? ' open' : '';
}

/* ---------- flight release (OFP review & PIC sign-off) ---------- */

function ofpReleaseOffsetMin() {
  const ms = state.meta?.milestones || [];
  const ofp = ms.find((m) => m.code === 'OFP');
  const value = ofp ? Number(ofp.offset_min) : NaN;
  return Number.isFinite(value) ? value : -60;
}

function releaseDue(f) {
  if (!f || f.released) return false;
  const ms = Date.parse(f.etd_utc) + ofpReleaseOffsetMin() * 60000;
  return Date.now() >= ms;
}

// The release is signed at the gate: the aircraft must be detected LIVE in the sim
// AND still on stand (predeparture tracker state, not taxi/airborne/landed).
function aircraftOnStandLive(f) {
  if (effectiveFlightStatus(f) !== 'live') return false;
  const t = f?.track || {};
  const ts = String(t.status || '').toLowerCase();
  if (['taxi', 'airborne', 'landed', 'in_block'].includes(ts)) return false;
  if (t.off_utc || t.on_utc || t.in_utc) return false;
  const pos = t.position || {};
  const og = pos.on_ground;
  if (og === false || og === 0 || og === '0' || og === 'false') return false;
  const gs = Number(pos.gs_kt);
  if (Number.isFinite(gs) && gs > 50) return false;
  return true;
}

// The previous flight of the same aircraft has landed at this flight's departure airport and
// is still open (GSX deboarding not finished). The release of this flight can then already be
// signed - the aircraft is at the arrival / departure airport of the next flight - even
// though this flight itself only goes LIVE once that deboarding is complete.
function previousFlightLandedHere(f) {
  if (!f || !f.aircraft?.reg) return false;
  const reg = String(f.aircraft.reg || '').toUpperCase();
  const orig = String(f.origin?.icao || '').toUpperCase();
  if (!orig) return false;
  // Same chain order as the backend (filed_etd_utc, id) and the IMMEDIATELY preceding
  // non-cancelled flight of this aircraft - never an arbitrary earlier flight.
  const legs = (state.flights || [])
    .filter((x) => x && x.status !== 'cancelled'
      && String(x.aircraft?.reg || '').toUpperCase() === reg)
    .sort((a, b) => {
      const sa = String(a.filed_etd_utc || a.etd_utc || '');
      const sb = String(b.filed_etd_utc || b.etd_utc || '');
      if (sa !== sb) return sa < sb ? -1 : 1;
      return Number(a.id) - Number(b.id);
    });
  const idx = legs.findIndex((x) => Number(x.id) === Number(f.id));
  if (idx <= 0) return false;
  const prev = legs[idx - 1];
  if (String(prev.dest?.icao || '').toUpperCase() !== orig) return false;
  if (!['live', 'upcoming'].includes(prev.status)) return false;
  const t = prev.track || {};
  return Boolean(prev.actual_on_utc || prev.actual_in_utc || t.on_utc || t.in_utc
    || ['landed', 'in_block'].includes(String(t.status || '').toLowerCase()));
}

// The flight release window opens once the aircraft is detected LIVE on stand (tracker sees
// the flight loaded in the sim at the gate, before pushback), or once the previous flight of
// the same aircraft has landed here and is still deboarding. Upcoming flights with no landed
// previous flight and flights that already pushed back never show the signing button.
function releaseWindowAllowed(f) {
  if (!f || f.status === 'cancelled') return false;
  if (f.status === 'completed') return Boolean(f.released); // view signed release after landing
  // Once the flight is LIVE the pilot must still be able to sign & release it (even if
  // pushback / taxi already started); there is a dedicated Sign & Release pill for this.
  if (f.status === 'live') return true;
  return aircraftOnStandLive(f) || previousFlightLandedHere(f);
}

function dropChev() {
  return (
    '<span class="drop-chev" aria-hidden="true">' +
    '<svg viewBox="0 0 12 12" width="11" height="11" fill="none" stroke="currentColor" ' +
    'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
    '<path d="M2.5 4.3 6 7.8l3.5-3.5"/></svg></span>'
  );
}

function renderTurn(f) {
  const turn = f.turn;
  if (!turn) {
    if (f.turn_pending_from) {
      return `<div class="turn-empty muted small">No turnaround planned yet for <b>${esc(f.aircraft.reg)}</b> — waiting for <b>${esc(f.turn_pending_from)}</b> to be in flight. Dispatch will plan and coordinate the turnaround once it has a live ETA.</div>`;
    }
    return `<div class="turn-empty muted small">First flight for <b>${esc(f.aircraft.reg)}</b> — no earlier flight, so your filed off-blocks time is used as entered.</div>`;
  }
  const sign = turn.slack_min >= 0 ? '+' : '';
  const extra = Number(turn.outstation_extra_min || 0);
  const custom = Number(turn.custom_min_turn || 0);
  const turnAirport = turn.turn_airport || f.origin.icao;
  const gapDetail = turn.early_turnaround
    ? `${esc(turn.early_turnaround_min != null ? turn.early_turnaround_min : turn.min_turn)}' fast departure authorized (normal minimum ${esc(turn.base_turn_min)}${extra > 0 ? ` + ${esc(extra)}' outstation` : ''})`
    : (custom > 0
      ? `${esc(fmtGroundDuration(custom))} custom ground time set after ${esc(turn.from_flight)}`
      : (turn.auto_return_turn
        ? `${esc(turn.auto_return_turn_min)}' automatic return turnaround (scheduled gap after ${esc(turn.from_flight)})`
        : (extra > 0
          ? `${turn.base_turn_min}' base + ${extra}' outstation buffer at ${esc(turnAirport)} (not a SWISS base)`
          : `${turn.base_turn_min}' base at home base ${esc(turnAirport)}`)));
  const note = turn.early_turnaround
    ? `Fast departure <b>authorized</b>: ${esc(turn.early_turnaround_min != null ? turn.early_turnaround_min : turn.min_turn)} min ground time at ${esc(turnAirport)} was confirmed by the pilot (below the normal ${esc(turn.base_turn_min)}${extra > 0 ? ` + ${esc(extra)}' outstation` : ''} minimum). Dispatch will not push this departure back.`
    : (turn.coordinated
      ? `Your filed time was <b>${turn.shift_min} min too early</b> for the previous flight, so Dispatch moved it to <b>${fmtZ(turn.earliest_push_utc)}</b> (previous landing + ${turn.min_turn} min gap at ${esc(turnAirport)}${custom ? ', custom ground time' : turn.auto_return_turn ? ', automatic return turnaround' : extra ? `, incl. +${extra}' outstation` : ''}).`
      : `There is <b>${sign}${turn.slack_min} min</b> of spare time after the previous flight.`);

  return `
    <div class="turn-box ${turn.coordinated ? 'warn' : 'ok'}">
      <div class="turn-grid">
        <div>
          <span>Previous lands</span>
          <strong class="mono">${fmtZ(turn.in_utc)}</strong>
          <small>${esc(turn.basis_label || turn.basis)}</small>
        </div>
        <div>
          <span>Minimum gap</span>
          <strong class="mono">${turn.min_turn}'</strong>
          <small>${gapDetail}</small>
        </div>
        <div>
          <span>Earliest off-blocks</span>
          <strong class="mono">${fmtZ(turn.earliest_push_utc)}</strong>
          <small>${fmtTime(turn.earliest_push_utc, f.origin.tz || 'UTC')} ${esc(f.origin.iata || '')} LT</small>
        </div>
        <div>
          <span>Spare time</span>
          <strong class="mono">${sign}${turn.slack_min}'</strong>
          <small>after minimum gap</small>
        </div>
      </div>
      <div class="turn-note">${note}</div>
    </div>`;
}

function fmtRunway(r) {
  const pair = r.le_ident && r.he_ident
    ? `${r.le_ident}/${r.he_ident}`
    : (r.le_ident || r.he_ident || 'N/A');
  const bits = [pair];
  if (r.length_ft) bits.push(`${Number(r.length_ft).toLocaleString('en-US')} ft`);
  if (r.surface) bits.push(r.surface);
  return bits.join(' · ');
}

function renderTurnSection(f) {
  const ownTurn = f.turn || null;
  let meta = `first flight for ${f.aircraft?.reg || 'this aircraft'}`;
  if (ownTurn) {
    const sign = Number(ownTurn.slack_min) >= 0 ? '+' : '';
    meta = `after ${ownTurn.from_flight} · ${sign}${ownTurn.slack_min}' spare`;
  } else if (f.turn_pending_from) {
    meta = `waiting for ${f.turn_pending_from} to be in flight`;
  }
  return `
    <section class="fcard" data-card="turnaround">
      <header class="fcard-head">
        <h4>Turnaround before departure <span class="fsec-airport">${esc(f.origin.iata || f.origin.icao)}</span></h4>
        <span class="fcard-meta">${esc(meta)}</span>
      </header>
      ${renderTurn(f)}
    </section>`;
}

function notamPlainText(value) {
  return String(value || '')
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<[^>]+>/g, '')
    .replace(/&nbsp;/gi, ' ')
    .replace(/&amp;/gi, '&')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&quot;/gi, '"')
    .split('\n').map((line) => line.replace(/\s+$/g, '')).join('\n').trim();
}

function notamWhen(iso) {
  const text = String(iso || '').trim();
  if (!text) return '';
  const d = new Date(text);
  if (!Number.isFinite(d.getTime())) return text;
  return `${d.toISOString().slice(0, 16).replace('T', ' ')}Z`;
}

// Readable NOTAM list: summary first (plain English from SimBrief), then the raw NOTAM
// in a collapsible block with ID, type, Q-code and validity on one flat header row.
function renderNotamList(notams) {
  const list = Array.isArray(notams) ? notams.filter(Boolean) : [];
  if (!list.length) return '';
  return list.map((n) => {
    if (typeof n === 'string' || !n || typeof n !== 'object') {
      const raw = notamPlainText(n);
      if (!raw) return '';
      return `<article class="notam-item"><pre class="notam-raw-text">${esc(raw)}</pre></article>`;
    }
    const kind = String(n.kind || 'NOTAM').toUpperCase();
    const id = String(n.id || '').trim();
    const raw = notamPlainText(n.text || '');
    const summary = notamPlainText(n.report || '');
    const validFrom = notamWhen(n.effective);
    const validTo = notamWhen(n.expire);
    const metaBits = [n.nrc, n.qcode].filter(Boolean).join(' ');
    const headBits = [kind, metaBits, n.name].filter(Boolean).join(' \u00b7 ');
    const rawBlock = raw
      ? `<details class="notam-raw"><summary>Raw NOTAM text</summary><pre class="notam-raw-text">${esc(raw)}</pre></details>`
      : '';
    return `<article class="notam-item">
      <div class="notam-head">
        <b class="notam-id mono">${esc(id || kind)}</b>
        <span class="notam-meta">${esc(headBits)}</span>
        <span class="notam-valid mono">${esc(validFrom)}${validTo ? ` \u2192 ${esc(validTo)}` : ''}</span>
      </div>
      ${summary ? `<p class="notam-summary">${esc(summary)}</p>` : ''}
      ${rawBlock || (!summary ? `<pre class="notam-raw-text">${esc(raw)}</pre>` : '')}
    </article>`;
  }).join('');
}

function briefingDropdownsHtml(f, briefing, side) {
  const runways = briefing.runways || [];
  const runwayChips = runways.map((r) => `<span class="ops-runway">${esc(fmtRunway(r))}</span>`).join('');
  const fkey = side === 'arrival' ? 'dest' : 'orig';
  const ils = f.ofp_plan?.freqs?.[fkey]?.ils || [];
  const freqChips = ils.map((x) =>
    `<span class="ops-runway ops-freq">RWY ${esc(x.rwy)} · ${esc(x.freq)} MHz</span>`).join('');
  const rwSec = `${side}-runways`;
  const frSec = `${side}-freqs`;
  const ntSec = `${side}-notams`;
  const notams = (Array.isArray(briefing.notams) ? briefing.notams : []).filter(Boolean);
  const notamHtml = renderNotamList(notams);
  return `
      <div class="ops-drops">
        <details class="ops-more fdrop" data-sec="${rwSec}"${detailOpenAttr(rwSec, false)}>
          <summary>
            <span class="ops-more-label">Runways</span>
            <span class="ops-more-count">${runways.length || 'N/A'}</span>
            ${dropChev()}
          </summary>
          <div class="ops-more-body">
            <div class="ops-runway-list">${runwayChips || '<span class="muted small">No open runway data on file.</span>'}</div>
          </div>
        </details>
        <details class="ops-more fdrop" data-sec="${frSec}"${detailOpenAttr(frSec, false)}>
          <summary>
            <span class="ops-more-label">ILS / LOC frequencies</span>
            <span class="ops-more-count">${ils.length || 'N/A'}</span>
            ${dropChev()}
          </summary>
          <div class="ops-more-body">
            <div class="ops-runway-list">${freqChips || '<span class="muted small">No ILS / LOC frequencies in the SimBrief OFP yet - generate or import the OFP first.</span>'}</div>
          </div>
        </details>
        <details class="ops-more fdrop" data-sec="${ntSec}"${detailOpenAttr(ntSec, false)}>
          <summary>
            <span class="ops-more-label">NOTAMs</span>
            <span class="ops-more-count">${notams.length || 'N/A'}</span>
            ${dropChev()}
          </summary>
          <div class="ops-more-body ops-notes">${notamHtml || '<span class="muted small">No NOTAMs in the imported SimBrief OFP for this airport - regenerate or refresh the OFP to include them.</span>'}</div>
        </details>
      </div>`;
}

function briefingAirportCard(f, side) {
  const isArrival = side === 'arrival';
  const briefing = isArrival ? f.arrival_briefing : f.departure_briefing;
  if (!briefing || !briefing.airport) return '';
  const ap = briefing.airport || {};
  const fallback = isArrival ? f.dest : f.origin;
  const icao = ap.icao || fallback?.icao || '';
  const iata = ap.iata || fallback?.iata || icao;
  const tz = ap.tz || fallback?.tz || 'UTC';
  const place = [ap.city, ap.country].filter(Boolean).join(', ');
  const elev = ap.elevation_ft != null
    ? `${Number(ap.elevation_ft).toLocaleString('en-US')} ft elev`
    : '';
  const isHome = Boolean(ap.is_home_base ?? briefing.turnaround?.is_home_base);
  const gate = isArrival ? f.gates?.arrival : f.gates?.departure;
  const localNow = fmtTime(new Date().toISOString(), tz);
  return `
    <section class="fcard ops-box" data-ops-icao="${esc(icao)}" data-card="${isArrival ? 'arrival' : 'departure'}">
      <header class="fcard-head">
        <h4>${isArrival ? 'Arrival' : 'Departure'} <span class="fsec-airport">${esc(iata)}</span></h4>
        ${isHome ? '<span class="badge green">HOME BASE</span>' : '<span class="badge amber">OUTSTATION</span>'}
        <span class="fcard-meta">${esc(icao)}${ap.iata ? ` / ${esc(ap.iata)}` : ''} · ${esc(tz)}</span>
      </header>
      <div class="ops-airport">
        <strong>${esc(ap.name || fallback?.name || icao)}</strong>
        <div class="ops-meta">
          <span>${esc(icao)}${ap.iata ? ` / ${esc(ap.iata)}` : ''}</span>
          ${place ? `<span>${esc(place)}</span>` : ''}
          <span>${esc(localNow)} local</span>
          ${elev ? `<span>${esc(elev)}</span>` : ''}
          ${ap.type_label ? `<span>${esc(ap.type_label)}</span>` : ''}
        </div>
      </div>
      <div class="ops-facts single">
        <div class="ops-fact">
          <span class="label">${isArrival ? 'Arrival gate / stand' : 'Departure gate / stand'}</span>
          <strong class="mono">${esc(gate || 'N/A')}</strong>
        </div>
      </div>
      ${briefingDropdownsHtml(f, briefing, side)}
    </section>`;
}

function renderArrivalBriefing(f) {
  return briefingAirportCard(f, 'arrival');
}

// "My flight" only: the turnaround services + handling notes for the destination (private
// working detail — the public Arrival briefing stays compact).
function turnaroundOpsData(f) {
  const briefing = f.arrival_briefing;
  if (!briefing) return { needsHtml: '', serviceCount: '', notes: '', notesList: [] };
  const plan = briefing.turnaround_plan || null;
  const requiredList = briefing.tasks || [];
  const optionalList = briefing.tasks_as_required || [];
  let needsHtml = '';
  let serviceCount = '';
  const gsx = gsxGroundStatus();
  if (plan?.groups?.length) {
    needsHtml = plan.groups.map((group) => {
      const items = (group.items || []).map((item) => {
        const notReq = item.required === false;
        const gids = gsxServiceIdsForPlanName(item.name);
        const gs = gsx ? gids.map((id) => gsx.byId[id]).find(Boolean) : null;
        const gsxTip = gs ? [gs.operator, gs.progress || gs.state_text].filter(Boolean).join(' · ') : '';
        const gsxBadge = gs
          ? `<span class="svc-gsx ${gsxStateBadgeClass(gs) === 'green' ? 'done' : 'on'}" title="${esc(gsxTip)}">GSX · ${esc(gs.state)}</span>`
          : '';
        return `<li class="${notReq ? 'is-not-required' : ''}">
          <span class="svc-name">${esc(item.name)}${notReq ? ' <em>· not required</em>' : ''}${gsxBadge}</span>
          ${item.equipment ? `<span class="svc-equip"><i>Equipment</i> ${esc(item.equipment)}</span>` : ''}
          ${item.detail ? `<small>${esc(item.detail)}</small>` : ''}
        </li>`;
      }).join('');
      if (!items) return '';
      return `<div class="ops-task-group ${group.key === 'additional' ? 'ops-task-optional' : ''}">
        <span class="label">${esc(group.label)}</span>
        <ul>${items}</ul>
      </div>`;
    }).join('');
    const standardCount = plan.groups[0]?.items?.length || 0;
    const additionalCount = (plan.groups[1]?.items || []).filter((i) => i.required !== false).length;
    serviceCount = standardCount
      ? `${standardCount} standard${additionalCount ? ` · ${additionalCount} additional` : ''}`
      : `${additionalCount} additional`;
  } else {
    const requiredTasks = requiredList.map((t) => `<li><span class="svc-name">${esc(t)}</span></li>`).join('');
    const optionalTasks = optionalList.map((t) => `<li><span class="svc-name">${esc(t)}</span></li>`).join('');
    needsHtml = (requiredTasks || optionalTasks) ? `
      <div class="ops-needs">
        ${requiredTasks ? `<div class="ops-task-group">
          <span class="label">Standard services</span>
          <ul>${requiredTasks}</ul>
        </div>` : ''}
        ${optionalTasks ? `<div class="ops-task-group ops-task-optional">
          <span class="label">Additional services (as required)</span>
          <ul>${optionalTasks}</ul>
        </div>` : ''}
      </div>` : '';
    serviceCount = requiredList.length
      ? `${requiredList.length} standard${optionalList.length ? ` · ${optionalList.length} additional` : ''}`
      : optionalList.length ? `${optionalList.length} additional` : '';
  }
  const notesList = (plan?.notes || briefing.notes || []).filter((n) => {
    const s = String(n || '');
    if (/^Home base /i.test(s)) return false;
    if (/^Planning minimums/i.test(s)) return false;
    if (/is an outstation \(not one of the SWISS home bases/i.test(s)) return false;
    return true;
  });
  const notes = notesList.map((n) => `<div class="ops-note-line">${esc(n)}</div>`).join('');
  return { needsHtml, serviceCount, notes, notesList };
}

function renderTurnaroundServicesCard(f) {
  if (!f.arrival_briefing) return '';
  const { needsHtml, serviceCount, notes, notesList } = turnaroundOpsData(f);
  const icao = f.arrival_briefing.airport?.icao || f.dest?.iata || f.dest?.icao || '';
  if (!needsHtml && !notes) return '';
  return `
    <section class="fcard ops-more-card" data-card="ops-services">
      <header class="fcard-head">
        <h4>Turnaround services <span class="fsec-airport">${esc(icao)}</span></h4>
        <span class="fcard-meta">${esc(serviceCount || (notesList.length ? `${notesList.length} notes` : ''))}</span>
      </header>
      ${needsHtml ? `
      <details class="ops-more fdrop" data-sec="services"${detailOpenAttr('services')}>
        <summary>
          <span class="ops-more-label">Standard &amp; additional services</span>
          <span class="ops-more-count">${esc(serviceCount)}</span>
          ${dropChev()}
        </summary>
        <div class="ops-more-body">
          <div class="ops-needs">${needsHtml}</div>
        </div>
      </details>` : ''}
      ${notes ? `<details class="ops-more fdrop" data-sec="notes"${detailOpenAttr('notes')}>
        <summary>
          <span class="ops-more-label">Handling notes</span>
          <span class="ops-more-count">${notesList.length}</span>
          ${dropChev()}
        </summary>
        <div class="ops-more-body ops-notes">${notes}</div>
      </details>` : ''}
    </section>`;
}

// Required handling / services for the turnaround before departure (origin airport), with
// GSX live states when GSX is on the ground. Shown as a nested dropdown under Turnaround.
function renderServicesDropdown(f) {
  const plan = f.departure_briefing?.turnaround_plan || f.arrival_briefing?.turnaround_plan || null;
  if (!plan) return '';
  const items = [];
  const seen = new Set();
  (plan.groups || []).forEach((group) => {
    (group.items || []).forEach((item) => {
      if (item.required === false) return;
      const key = String(item.name || '').trim().toLowerCase();
      if (!key || seen.has(key)) return;
      seen.add(key);
      items.push(item);
    });
  });
  if (!items.length) return '';
  const itemHtml = items.map((item) => `<li><span class="svc-name">${esc(item.name)}</span></li>`).join('');
  const icao = f.origin?.iata || f.origin?.icao || '';
  const sec = 'turnaround-services';
  return `
      <details class="ops-more fdrop mf-services-drop" data-card="turnaround-services" data-sec="${sec}"${detailOpenAttr(sec, false)}>
        <summary>
          <span class="ops-more-label">Services <span class="fsec-airport">${esc(icao)}</span></span>
          <span class="ops-more-count">${items.length || 'N/A'}</span>
          ${dropChev()}
        </summary>
        <div class="ops-more-body mf-services-body">
          <ul class="ops-required-list">${itemHtml}</ul>
        </div>
      </details>`;
}

// My flight: one collapsible Turnaround dropdown in the Briefing (right) column holding
// everything about the turnaround before departure, after this flight and the services.
function renderTurnaroundDropdown(f) {
  const orig = f.origin.iata || f.origin.icao;
  const dest = f.dest.iata || f.dest.icao;
  const nextLeg = nextAircraftLeg(f);
  if (f.full_stop || !nextLeg) {
    const isFullStop = Boolean(f.full_stop);
    return `
    <details class="fcard mf-turnaround-card fdrop" data-card="turnaround-main" data-sec="turnaround-main"${detailOpenAttr('turnaround-main', true)}>
      <summary class="mf-turnaround-summary">
        <span class="mf-turnaround-title">Turnaround</span>
        <span class="mf-turnaround-route mono">${esc(orig)} → ${esc(dest)}</span>
        <span class="mf-turnaround-meta muted small">${isFullStop ? 'FULL STOP · no turnaround planned' : 'NO RETURN FLIGHT FILED · turnaround not planned'}</span>
        ${dropChev()}
      </summary>
      <div class="mf-turnaround-body">
        <div class="full-stop-card">
          <b>${isFullStop ? `Full stop at ${esc(dest)}` : `No return / next flight filed for ${esc(f.aircraft?.reg || 'this aircraft')}`}</b>
          <small>${isFullStop
            ? `No turnaround or return flight is planned for ${esc(f.aircraft?.reg || 'this aircraft')} at ${esc(dest)}. Turnaround ground time, next-sector planning and turnaround services are not planned for this flight.`
            : `Dispatch does not anticipate a turnaround without a filed return/next flight. File the return or next flight on ${esc(f.aircraft?.reg || 'this aircraft')} to plan the turnaround at ${esc(dest)}.`}</small>
          <button type="button" class="btn small ghost" data-turn-change="turnaround" data-flight-id="${f.id}">${isFullStop ? 'File return flight' : 'File return / next flight'}</button>
        </div>
      </div>
    </details>`;
  }
  const before = renderTurnSection(f);
  const after = renderGroundTimeCard(f);
  const services = renderServicesDropdown(f);
  const parts = [before, after, services].filter(Boolean);
  if (!parts.length) return '';
  const own = Number(f.turn_min || 0);
  const ruleMin = f.arrival_briefing?.turnaround?.min_turn;
  const meta = own > 0
    ? `${fmtGroundDuration(own)} ground time`
    : (ruleMin != null ? `${ruleMin} min minimum` : 'standard turnaround');
  return `
    <details class="fcard mf-turnaround-card fdrop" data-card="turnaround-main" data-sec="turnaround-main"${detailOpenAttr('turnaround-main', false)}>
      <summary class="mf-turnaround-summary">
        <span class="mf-turnaround-title">Turnaround</span>
        <span class="mf-turnaround-route mono">${esc(orig)} → ${esc(dest)}</span>
        <span class="mf-turnaround-meta muted small">${esc(meta)} · before departure + after this flight + services</span>
        ${dropChev()}
      </summary>
      <div class="mf-turnaround-body">
        ${parts.join('')}
      </div>
    </details>`;
}

async function loadStationMetar(icao) {
  const code = String(icao || '').trim().toUpperCase();
  if (!code) return;
  const fill = (text, title) => {
    document.querySelectorAll(`.ops-box[data-ops-icao="${code}"] .ops-metar, [data-ops-metar="${code}"]`).forEach((el) => {
      el.textContent = text;
      if (title) el.title = title;
    });
  };
  if (state.stationMetar[code]) {
    fill(state.stationMetar[code]);
    return;
  }
  try {
    const data = await api(`/api/metar?station=${encodeURIComponent(code)}`);
    const text = data.raw || data.error || 'METAR unavailable';
    state.stationMetar[code] = text;
    if (!state.metarData[code] && data.weather && data.raw) state.metarData[code] = data;
    fill(text, data.error || data.raw || '');
  } catch (e) {
    fill(`METAR unavailable: ${e.message}`);
  }
}

function renderFlightDataCard(f) {
  const t = f.track || {};
  const pos = t.position || {};
  const num = (value) => (value === null || value === undefined || value === '' ? NaN : Number(value));
  const status = String(t.status || '').toLowerCase();
  const airborne = pos.on_ground === false
    || ['airborne', 'landed', 'in_block'].includes(status)
    || Boolean(t.off_utc || t.on_utc);

  // Altitude: live MSL altitude when tracking, otherwise the planned cruise level.
  const altLive = num(pos.alt_ft);
  let altFt = altLive;
  let altPlanned = false;
  if (!Number.isFinite(altFt)) {
    const m = /^FL(\d{1,3})$/i.exec(String(f.flight_level || '').trim());
    if (m) { altFt = Number(m[1]) * 100; altPlanned = true; }
  }
  const gsKt = num(pos.gs_kt);
  const vsFpm = num(pos.vs_fpm);
  const hdg = num(pos.hdg);
  const windDir = num(pos.wind_dir);
  const windKt = num(pos.wind_kt);
  const oatC = num(pos.oat_c);
  const xpdr = pos.xpdr != null && String(pos.xpdr).trim() !== '' ? String(pos.xpdr).trim() : '';

  // Field elevation of the airport the aircraft is at (on the ground) or flying to (airborne).
  const elevFt = num(f?.[airborne ? 'arrival_briefing' : 'departure_briefing']?.airport?.elevation_ft);
  const elevLabel = airborne ? 'ELEV · DEST' : 'ELEV · DEP';

  const hasAny = [altFt, elevFt, gsKt, vsFpm, hdg, windDir, windKt, oatC].some(Number.isFinite) || xpdr;
  if (!hasAny) return '';

  const fmt = (v, digits = 0) => Number(v).toLocaleString('en-US', {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
  const withUnit = (value, unit) => `${esc(value)} <small>${esc(unit)}</small>`;
  const unitCell = (label, title, primaryHtml, altHtml) => `
        <div class="tk-cell fd-cell" title="${esc(title)}">
          <span class="tk-label">${esc(label)}</span>
          <span class="fd-val mono">
            <span class="fd-face fd-a">${primaryHtml}</span>
            <span class="fd-face fd-b">${altHtml}</span>
          </span>
        </div>`;
  const singleCell = (label, title, html) => `
        <div class="tk-cell fd-cell${html ? '' : ' tk-unknown'}" title="${esc(title)}">
          <span class="tk-label">${esc(label)}</span>
          <span class="fd-val mono"><span class="fd-face fd-single">${html || 'N/A'}</span></span>
        </div>`;

  const altCell = Number.isFinite(altFt)
    ? unitCell(
      'ALT',
      altPlanned ? 'Planned cruise altitude (no live altitude yet)' : 'Live altitude (MSL)',
      withUnit(fmt(altFt), 'ft'),
      withUnit(fmt(altFt * 0.3048), 'm'),
    )
    : singleCell('ALT', 'Live altitude (MSL)', '');
  const elevCell = Number.isFinite(elevFt)
    ? unitCell(
      elevLabel,
      airborne ? 'Destination airport field elevation' : 'Departure airport field elevation',
      withUnit(fmt(elevFt), 'ft'),
      withUnit(fmt(elevFt * 0.3048), 'm'),
    )
    : singleCell(elevLabel, 'Airport field elevation', '');
  const spdCell = Number.isFinite(gsKt)
    ? unitCell(
      'SPEED', 'Live ground speed',
      withUnit(fmt(gsKt * 1.852), 'km/h'),
      withUnit(fmt(gsKt * 1.150779), 'mph'),
    )
    : singleCell('SPEED', 'Live ground speed', '');
  const vsCell = Number.isFinite(vsFpm)
    ? unitCell(
      'V/S', 'Live vertical speed (climb +, descent −)',
      withUnit(`${vsFpm > 0 ? '+' : ''}${fmt(vsFpm)}`, 'fpm'),
      withUnit(`${vsFpm > 0 ? '+' : ''}${fmt(vsFpm * 0.00508, 1)}`, 'm/s'),
    )
    : singleCell('V/S', 'Live vertical speed', '');
  const hdgCell = singleCell(
    'HDG', 'Heading as reported by the tracker',
    Number.isFinite(hdg) ? `${String(Math.round(hdg) % 360).padStart(3, '0')}°` : '',
  );
  const windCell = singleCell(
    'WIND', 'Wind at the aircraft (direction / speed)',
    Number.isFinite(windDir) || Number.isFinite(windKt)
      ? `${Number.isFinite(windDir) ? `${String(Math.round(windDir)).padStart(3, '0')}°` : 'N/A'} / ${Number.isFinite(windKt) ? Math.round(windKt) : 'N/A'} kt`
      : '',
  );
  const oatCell = singleCell(
    'OAT', 'Outside air temperature',
    Number.isFinite(oatC) ? `${oatC > 0 ? '+' : ''}${Math.round(oatC)} °C` : '',
  );
  const sqkCell = singleCell('SQUAWK', 'Transponder squawk', xpdr);

  return `
    <section class="fcard fd-card${state.fdUnits ? ' units-alt' : ''}" data-card="flight-data">
      <header class="fcard-head">
        <h4>Flight data</h4>
        <span class="fcard-meta">units fade · ft ↔ m · km/h ↔ mph</span>
      </header>
      <div class="tk-grid tk-grid-fd">
        ${altCell}${elevCell}${spdCell}${vsCell}
        ${hdgCell}${windCell}${oatCell}${sqkCell}
      </div>
    </section>`;
}

/* Clean, flat Live tab block: actual OOOI times + live telemetry in one place.
   Completed flights never show live altitude/speed/etc — those fields read N/A. */
function renderLiveDataCard(f) {
  const t = f.track || {};
  const pos = t.position || {};
  const done = f.status === 'completed';
  const num = (value) => (value === null || value === undefined || value === '' ? NaN : Number(value));
  const known = {
    AOBT: [t.out_utc, f.origin.tz || 'UTC', 'Actual off-blocks'],
    ATOT: [t.off_utc, f.origin.tz || 'UTC', 'Actual take-off'],
    ALDT: [t.on_utc, f.dest.tz || 'UTC', 'Actual landing'],
    AIBT: [t.in_utc, f.dest.tz || 'UTC', 'Actual in-block'],
  };
  const hasTimes = Object.values(known).some(([v]) => v);
  const posBits = [];
  if (!done && pos.lat != null && pos.lon != null) {
    posBits.push(`${Number(pos.lat).toFixed(2)}, ${Number(pos.lon).toFixed(2)}`);
  }
  if (!done && pos.on_ground != null) posBits.push(pos.on_ground ? 'ON GROUND' : 'AIRBORNE');
  const effStatus = t.in_utc ? 'in_block' : t.status;
  const status = effStatus ? (TRACK_STATUS_LABEL[effStatus] || effStatus) : null;
  const cls = done ? 'green' : (effStatus === 'in_block' ? 'green' : (effStatus && effStatus !== 'scheduled' ? 'red' : 'dim'));
  const observed = t.updated_at ? `observed ${fmtClockUtc(t.updated_at)}Z` : 'no observation yet';
  const hasData = done || hasTimes || posBits.length > 0 || (t.status && t.status !== 'scheduled');
  if (!hasData) return '';

  const timesHtml = ['AOBT', 'ATOT', 'ALDT', 'AIBT'].map((code) => {
    const [raw, tz, title] = known[code];
    const big = raw ? showTime(raw, tz) : 'N/A';
    const small = raw ? (isZuluMode() ? `${fmtTime(raw, tz)} ${tz === (f.origin.tz || 'UTC') ? 'origin' : 'dest'} LT` : fmtZulu(raw)) : '';
    return `
      <div class="lv-time${raw ? '' : ' is-na'}" title="${esc(title)}">
        <span class="lv-label">${code}</span>
        <strong class="mono">${esc(big)}</strong>
        <small class="mono">${esc(small)}</small>
      </div>`;
  }).join('');

  const fmt = (v, digits = 0) => Number(v).toLocaleString('en-US', {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
  const withUnit = (value, unit) => `${esc(value)} <small>${esc(unit)}</small>`;
  const val = (v) => (done ? NaN : num(v));
  const altFt = val(pos.alt_ft);
  const elevFt = val(f?.[flightIsAirborne(f) || done ? 'arrival_briefing' : 'departure_briefing']?.airport?.elevation_ft);
  const elevLabel = (flightIsAirborne(f) || done) ? 'ELEV · DEST' : 'ELEV · DEP';
  const gsKt = val(pos.gs_kt);
  const vsFpm = val(pos.vs_fpm);
  const hdg = val(pos.hdg);
  const windDir = val(pos.wind_dir);
  const windKt = val(pos.wind_kt);
  const oatC = val(pos.oat_c);
  const xpdr = !done && pos.xpdr != null && String(pos.xpdr).trim() !== '' ? String(pos.xpdr).trim() : '';

  const cell = (label, title, html) => `
      <div class="lv-cell${html ? '' : ' is-na'}" title="${esc(title)}">
        <span class="lv-label">${esc(label)}</span>
        <span class="lv-val mono">${html || 'N/A'}</span>
      </div>`;
  const altHtml = Number.isFinite(altFt) ? withUnit(fmt(altFt), 'ft') : '';
  const elevHtml = Number.isFinite(elevFt) ? withUnit(fmt(elevFt), 'ft') : '';
  const spdHtml = Number.isFinite(gsKt) ? withUnit(fmt(gsKt), 'kt') : '';
  const vsHtml = Number.isFinite(vsFpm) ? withUnit(`${vsFpm > 0 ? '+' : ''}${fmt(vsFpm)}`, 'fpm') : '';
  const hdgHtml = Number.isFinite(hdg) ? `${String(Math.round(hdg) % 360).padStart(3, '0')}°` : '';
  const windHtml = (Number.isFinite(windDir) || Number.isFinite(windKt))
    ? `${Number.isFinite(windDir) ? `${String(Math.round(windDir)).padStart(3, '0')}°` : 'N/A'} / ${Number.isFinite(windKt) ? Math.round(windKt) : 'N/A'} kt`
    : '';
  const oatHtml = Number.isFinite(oatC) ? `${oatC > 0 ? '+' : ''}${Math.round(oatC)} °C` : '';

  return `
    <section class="fcard lv-card" data-card="flight-data">
      <header class="fcard-head">
        <h4>Live data</h4>
        <span class="badge ${cls}">${esc(done ? 'COMPLETED' : (status || 'no signal'))}</span>
        <span class="fcard-meta">${esc(done ? 'flight finished' : `${t.source || trackerShortName()} · ${observed}`)}</span>
      </header>
      <div class="lv-sec">
        <div class="lv-sec-title">Actual times</div>
        <div class="lv-times">${timesHtml}</div>
      </div>
      <div class="lv-sec">
        <div class="lv-sec-title">Telemetry${done ? ' · not available after landing' : ''}</div>
        <div class="lv-grid">
          ${cell('ALT', 'Live altitude (MSL)', altHtml)}
          ${cell(elevLabel, 'Airport field elevation', elevHtml)}
          ${cell('SPEED', 'Live ground speed', spdHtml)}
          ${cell('V/S', 'Live vertical speed', vsHtml)}
          ${cell('HDG', 'Heading as reported by the tracker', hdgHtml)}
          ${cell('WIND', 'Wind at the aircraft (direction / speed)', windHtml)}
          ${cell('OAT', 'Outside air temperature', oatHtml)}
          ${cell('SQUAWK', 'Transponder squawk', xpdr)}
        </div>
      </div>
      ${posBits.length ? `<div class="lv-pos mono">${esc(posBits.join(' · '))}</div>` : ''}
    </section>`;
}

function renderTracker(f) {
  const oTz = f.origin.tz || 'UTC';
  const dTz = f.dest.tz || 'UTC';
  const t = f.track || {};

  const pos = t.position || {};
  const posBits = [];
  if (pos.lat != null && pos.lon != null) {
    posBits.push(`${Number(pos.lat).toFixed(2)}, ${Number(pos.lon).toFixed(2)}`);
  }
  if (pos.on_ground != null) posBits.push(pos.on_ground ? 'ON GROUND' : 'AIRBORNE');

  const known = {
    AOBT: [t.out_utc, oTz],
    ATOT: [t.off_utc, oTz],
    ALDT: [t.on_utc, dTz],
    AIBT: [t.in_utc, dTz],
  };
  const hasTimes = Object.values(known).some(([v]) => v);
  // An in-block actual wins over the tracker's word (e.g. GSX completed the flight at the
  // stand while the tracker still only says "landed").
  const effStatus = t.in_utc ? 'in_block' : t.status;
  const status = effStatus ? (TRACK_STATUS_LABEL[effStatus] || effStatus) : null;
  const cls = effStatus === 'in_block'
    ? 'green'
    : (effStatus && effStatus !== 'scheduled' ? 'red' : 'dim');
  const observed = t.updated_at
    ? `observed ${fmtClockUtc(t.updated_at)}Z`
    : 'no observation yet';

  // Nothing to show until the tracker has an actual time, a position or a live status.
  const hasTrack = hasTimes || posBits.length > 0 || (t.status && t.status !== 'scheduled');
  if (!hasTrack) return '';

  const cells = ['AOBT', 'ATOT', 'ALDT', 'AIBT'].map((code) => {
    const [raw, tz] = known[code];
    const big = raw ? showTime(raw, tz) : 'N/A';
    const small = raw ? (isZuluMode() ? `${fmtTime(raw, tz)} ${tz === oTz ? 'origin' : 'dest'} LT` : fmtZulu(raw)) : '';
    return `
        <div class="tk-cell${raw ? '' : ' tk-unknown'}" title="${esc(TRACK_FIELD_TITLES[code] || code)}">
          <span class="tk-label">${code}</span>
          <strong class="mono">${esc(big)}</strong>
          <small class="mono">${esc(small)}</small>
        </div>`;
  }).join('');

  return `
    <section class="fcard tk-card" data-card="tracking">
      <header class="fcard-head">
        <h4>Live tracking</h4>
        <span class="badge ${cls}">${esc(status || 'no signal')}</span>
        <span class="fcard-meta">${esc(t.source || trackerShortName())} · ${esc(observed)}</span>
      </header>
      <div class="tk-grid">${cells}</div>
      ${posBits.length ? `<div class="tk-pos tk-geo mono">${esc(posBits.join(' · '))}</div>` : ''}
    </section>`;
}

function trackerShortName() {
  const name = state.tracker?.name || 'elevatex';
  return name === 'volanta' ? 'Volanta' : (name === 'elevatex' ? 'ElevateX' : name);
}

/* ---------- live ETA & top-of-descent forecast (SimBrief navlog + winds + ElevateX) ---------- */

// Planar projection of a point onto the leg a→b (degrees → nautical miles, local flat approx.).
function _legProjection(lat, lon, a, b) {
  const kx = Math.cos((((a.lat + b.lat) / 2) * Math.PI) / 180) * 60.04;
  const ky = 60.04;
  const ax = (b.lon - a.lon) * kx, ay = (b.lat - a.lat) * ky;
  const px = (lon - a.lon) * kx, py = (lat - a.lat) * ky;
  const len2 = ax * ax + ay * ay;
  let t = len2 > 0 ? (px * ax + py * ay) / len2 : 0;
  t = Math.max(0, Math.min(1, t));
  const dx = px - t * ax, dy = py - t * ay;
  return { t, cross: Math.sqrt(dx * dx + dy * dy) };
}

function _planAt(fixes, key, dNm) {
  if (!fixes.length) return NaN;
  if (dNm <= Number(fixes[0].d || 0)) {
    const v = Number(fixes[0][key]);
    return Number.isFinite(v) ? v : NaN;
  }
  for (let i = 1; i < fixes.length; i++) {
    const a = fixes[i - 1], b = fixes[i];
    if (Number(b.d) >= dNm) {
      const span = Number(b.d) - Number(a.d);
      const frac = span > 0 ? (dNm - Number(a.d)) / span : 0;
      const va = Number(a[key]), vb = Number(b[key]);
      const fa = Number.isFinite(va), fb = Number.isFinite(vb);
      if (!fa && !fb) return NaN;
      if (!fa) return vb;
      if (!fb) return va;
      return va + frac * (vb - va);
    }
  }
  const v = Number(fixes[fixes.length - 1][key]);
  return Number.isFinite(v) ? v : NaN;
}

function _minutesUntil(ms, nowMs) {
  return Math.max(0, Math.round((ms - nowMs) / 60000));
}

// Wind-aware ETA and top-of-descent forecast:
//  - the SimBrief OFP navlog (fixes, planned ground speed, winds, TOD) is the baseline;
//  - the live aircraft position is projected onto the route to get the distance flown;
//  - the remaining plan time is scaled by live ground speed / planned ground speed on the
//    current segment (actual winds/conditions), so ETA and TOD move earlier or later;
//  - descent/approach is only lightly scaled; ElevateX's own eibt is shown as a cross-check;
//  - before take-off (and without a navlog) the SimBrief plan / rule-of-thumb TOD is used.
function _windVec(dirDeg, speedKt) {
  if (!Number.isFinite(dirDeg) || !Number.isFinite(speedKt) || speedKt < 0) return null;
  const r = (dirDeg * Math.PI) / 180;
  // Meteorological wind "from" direction -> drift vector (towards) in east/north knots.
  return { east: -speedKt * Math.sin(r), north: -speedKt * Math.cos(r) };
}
function _routeBearingDeg(lat1, lon1, lat2, lon2) {
  const toRad = Math.PI / 180;
  const p1 = lat1 * toRad, p2 = lat2 * toRad;
  let dlon = lon2 - lon1;
  if (dlon > 180) dlon -= 360;
  if (dlon < -180) dlon += 360;
  const dl = dlon * toRad;
  const y = Math.sin(dl) * Math.cos(p2);
  const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
  return (Math.atan2(y, x) / toRad + 360) % 360;
}
function _windAtDistance(fixes, dNm) {
  if (!Array.isArray(fixes) || !fixes.length) return null;
  let a = fixes[0], b = fixes[0], frac = 0;
  const first = Number(fixes[0].d), last = Number(fixes[fixes.length - 1].d);
  if (dNm > first && dNm < last) {
    for (let i = 1; i < fixes.length; i += 1) {
      if (Number(fixes[i].d) >= dNm) {
        a = fixes[i - 1]; b = fixes[i];
        const span = Number(b.d) - Number(a.d);
        frac = span > 0 ? Math.max(0, Math.min(1, (dNm - Number(a.d)) / span)) : 0;
        break;
      }
    }
  } else if (dNm >= last) { a = b = fixes[fixes.length - 1]; }
  const awd = Number(a.wd), aws = Number(a.ws), bwd = Number(b.wd), bws = Number(b.ws);
  const aok = a.wd != null && a.ws != null && Number.isFinite(awd) && Number.isFinite(aws);
  const bok = b.wd != null && b.ws != null && Number.isFinite(bwd) && Number.isFinite(bws);
  if (!aok && !bok) return null;
  let dir, spd;
  if (aok && bok) {
    let diff = ((bwd - awd + 540) % 360) - 180;
    dir = (awd + diff * frac + 360) % 360;
    spd = aws + (bws - aws) * frac;
  } else if (aok) { dir = awd; spd = aws; } else { dir = bwd; spd = bws; }
  const vec = _windVec(dir, spd);
  if (!vec) return null;
  return { dir, speed: spd, east: vec.east, north: vec.north };
}
function _legPlanGs(fixes, i) {
  const a = fixes[i - 1], b = fixes[i];
  const dd = Number(b.d) - Number(a.d), dt = Number(b.t) - Number(a.t);
  let gs = dt > 0 && dd > 0 ? (dd / dt) * 3600 : (Number(a.gs) + Number(b.gs)) / 2;
  if (!Number.isFinite(gs) || gs < 40) gs = Number(b.gs) || Number(a.gs) || 400;
  return gs;
}
function _legTas(fixes, i) {
  const a = fixes[i - 1], b = fixes[i];
  const gs = _legPlanGs(fixes, i);
  let headwind = 0;
  if ([a.lat, a.lon, b.lat, b.lon].every((v) => Number.isFinite(Number(v)))) {
    const brg = _routeBearingDeg(Number(a.lat), Number(a.lon), Number(b.lat), Number(b.lon));
    const w = _windAtDistance(fixes, (Number(a.d) + Number(b.d)) / 2);
    if (w) {
      const uE = Math.sin((brg * Math.PI) / 180), uN = Math.cos((brg * Math.PI) / 180);
      headwind = -(w.east * uE + w.north * uN);
    }
  }
  return Math.max(70, Math.min(620, gs + headwind));
}
// Wind-adjusted remaining time over [startNm, endNm]: planned leg times are corrected by
// (a) the difference between planned leg TAS and the live TAS performance ratio and
// (b) the live-vs-planned wind vector anomaly, decaying along the remaining route.
function _windAdjustedSeconds(fixes, startNm, endNm, opts) {
  let totalSec = 0;
  for (let i = 1; i < fixes.length; i += 1) {
    const a = fixes[i - 1], b = fixes[i];
    const d0 = Number(a.d), d1 = Number(b.d);
    if (!(d1 > d0)) continue;
    const s = Math.max(startNm, d0), e = Math.min(endNm, d1);
    if (!(e > s)) continue;
    const frac = (e - s) / (d1 - d0);
    const planDt = Math.max(0, Number(b.t) - Number(a.t));
    const planGs = _legPlanGs(fixes, i);
    let adjGs = planGs;
    if (opts.hasLiveWind) {
      const brgValid = [a.lat, a.lon, b.lat, b.lon].every((v) => Number.isFinite(Number(v)));
      const brg = brgValid ? _routeBearingDeg(Number(a.lat), Number(a.lon), Number(b.lat), Number(b.lon)) : 0;
      const midD = (Number(a.d) + Number(b.d)) / 2;
      const w = _windAtDistance(fixes, midD) || { east: 0, north: 0 };
      const deltaNm = Math.max(0, midD - opts.fromNm);
      const decay = Math.exp(-deltaNm / Math.max(120, opts.decayNm || 900));
      const east = w.east + opts.anomalyE * decay;
      const north = w.north + opts.anomalyN * decay;
      const uE = Math.sin((brg * Math.PI) / 180), uN = Math.cos((brg * Math.PI) / 180);
      const tailwind = east * uE + north * uN;
      const modelGs = _legTas(fixes, i) * opts.perfRatio * (opts.tempFactor || 1) + tailwind;
      if (Number.isFinite(modelGs) && modelGs > 80) {
        adjGs = Math.max(planGs * 0.6, Math.min(planGs * 1.5, modelGs));
      }
    } else {
      adjGs = planGs * opts.fallbackRatio;
    }
    if (!Number.isFinite(adjGs) || adjGs < 40) adjGs = planGs;
    totalSec += planDt * frac * (planGs / adjGs);
  }
  return totalSec;
}

function flightForecast(f, nowMs = Date.now()) {
  const t = (f && f.track) || {};
  const pos = t.position || {};
  const plan = (f && f.ofp_plan) || null;
  const fixes = plan && Array.isArray(plan.fixes) ? plan.fixes : [];
  const offMs = t.off_utc ? Date.parse(t.off_utc) : NaN;
  const onMs = t.on_utc ? Date.parse(t.on_utc) : NaN;
  const inMs = t.in_utc ? Date.parse(t.in_utc) : NaN;
  const trackStatus = String(t.status || '').toLowerCase();
  const completed = !f || f.status === 'completed' || Number.isFinite(inMs) || Number.isFinite(onMs)
    || ['landed', 'in_block'].includes(trackStatus);
  const etaPlannedMs = Date.parse(f?.eta_utc || '');
  const estOnMs = pos.est_on_utc ? Date.parse(pos.est_on_utc) : NaN;
  const estInMs = pos.est_in_utc ? Date.parse(pos.est_in_utc) : NaN;
  const lat = Number(pos.lat), lon = Number(pos.lon);
  const gsLive = Number(pos.gs_kt);
  const altFt = Number(pos.alt_ft);
  const windKt = Number(pos.wind_kt);
  const windDir = Number(pos.wind_dir);
  const oatC = Number(pos.oat_c);
  const vsFpm = Number(pos.vs_fpm);
  const hasPos = pos.lat != null && pos.lon != null && Number.isFinite(lat) && Number.isFinite(lon)
    && Math.abs(lat) <= 90 && Math.abs(lon) <= 180 && !(Math.abs(lat) < 1e-9 && Math.abs(lon) < 1e-9);
  const ogRawNow = pos.on_ground;
  const onGroundNow = ogRawNow === true || ogRawNow === 1 || ogRawNow === '1' || ogRawNow === 'true';
  const airborne = !completed && !onGroundNow && (Number.isFinite(offMs) || trackStatus === 'airborne'
    || (Number.isFinite(altFt) && ogRawNow === 0));
  const out = {
    completed, airborne, hasPlan: fixes.length > 1,
    plannedEtaMs: Number.isFinite(etaPlannedMs) ? etaPlannedMs : NaN,
    estInMs: Number.isFinite(estInMs) ? estInMs : NaN,
    estOnMs: Number.isFinite(estOnMs) ? estOnMs : NaN,
    gsLive: Number.isFinite(gsLive) ? gsLive : NaN,
    windKt: Number.isFinite(windKt) ? windKt : NaN,
    windDir: Number.isFinite(windDir) ? windDir : NaN,
    oatC: Number.isFinite(oatC) ? oatC : NaN,
    altFt: Number.isFinite(altFt) ? altFt : NaN,
    vsFpm: Number.isFinite(vsFpm) ? vsFpm : NaN,
    etaMs: NaN, etaSource: '', todMs: NaN, todSource: '', todPassed: false, todIdent: '',
    todDistNm: NaN, distToTodNm: NaN, remainingNm: NaN, flownNm: NaN, totalNm: NaN, eteMin: NaN, todInMin: NaN,
    gsPlan: NaN, gsRatio: 1, crossNm: NaN, stage: '', simWind: null,
    landingMs: NaN, taxiInMin: NaN,
  };
  const gcRouteNm = () => {
    const olat = Number(f?.origin?.lat), olon = Number(f?.origin?.lon);
    const dlat = Number(f?.dest?.lat), dlon = Number(f?.dest?.lon);
    if (![olat, olon, dlat, dlon].every((v) => Number.isFinite(v))) return NaN;
    if (Math.abs(olat) > 90 || Math.abs(dlat) > 90 || Math.abs(olon) > 180 || Math.abs(dlon) > 180) return NaN;
    if ((Math.abs(olat) < 1e-9 && Math.abs(olon) < 1e-9) || (Math.abs(dlat) < 1e-9 && Math.abs(dlon) < 1e-9)) return NaN;
    return liveMapDistanceNm(olat, olon, dlat, dlon);
  };
  if (completed) {
    const actual = Number.isFinite(inMs) ? inMs : (Number.isFinite(onMs) ? onMs : etaPlannedMs);
    const done = { ...out, etaMs: actual, etaSource: 'actual' };
    let doneNm = fixes.length > 1 ? Number(fixes[fixes.length - 1].d) || 0 : NaN;
    if (!(doneNm > 0)) doneNm = gcRouteNm();
    if (Number.isFinite(doneNm) && doneNm > 0) {
      done.totalNm = doneNm;
      done.alongNm = doneNm;
      done.flownNm = doneNm;
      done.remainingNm = 0;
    }
    return done;
  }
  // Anchor position-based ETA/TOD to when the tracker position was observed, so a stale
  // feed counts down to a fixed arrival instead of re-adding the same remaining/GS forever.
  const trackMs = Number.isFinite(Date.parse(t.updated_at || '')) ? Date.parse(t.updated_at) : NaN;
  const anchorMs = Number.isFinite(trackMs) && trackMs <= nowMs ? trackMs : nowMs;
  if (fixes.length < 2) {
    // Friend / shared flights often arrive without a SimBrief navlog. Use the great-circle
    // origin->dest distance plus the live position (or elapsed time) so progress, remaining
    // distance, live ETA and TOD still work. TOD is the point where the remaining distance
    // equals the descent distance; never an altitude-only timer that fires after climb-out.
    const totalNm = gcRouteNm();
    let remNm = NaN;
    let alongNm = NaN;
    const dLat = Number(f?.dest?.lat), dLon = Number(f?.dest?.lon);
    if (airborne && hasPos && Number.isFinite(dLat) && Number.isFinite(dLon)) {
      remNm = liveMapDistanceNm(lat, lon, dLat, dLon);
    }
    if (Number.isFinite(totalNm) && totalNm > 0) {
      if (Number.isFinite(remNm)) {
        alongNm = Math.max(0, Math.min(totalNm, totalNm - remNm));
      } else if (airborne) {
        let planDurS = NaN;
        if (Number.isFinite(etaPlannedMs) && Number.isFinite(offMs) && etaPlannedMs > offMs) {
          planDurS = (etaPlannedMs - offMs) / 1000;
        } else {
          const blockMin = Number(f?.air_time_min) > 0 ? Number(f.air_time_min) : Number(f?.block_min);
          if (Number.isFinite(blockMin) && blockMin > 0) planDurS = blockMin * 60;
        }
        if (Number.isFinite(planDurS) && planDurS > 0 && Number.isFinite(offMs)) {
          alongNm = totalNm * Math.max(0, Math.min(1, ((nowMs - offMs) / 1000) / planDurS));
        }
      } else {
        alongNm = 0;
      }
      if (Number.isFinite(alongNm)) {
        out.totalNm = totalNm;
        out.alongNm = alongNm;
        out.flownNm = alongNm;
        out.remainingNm = Math.max(0, totalNm - alongNm);
      }
    }
    let etaMs = etaPlannedMs;
    out.etaSource = 'plan';
    if (airborne) {
      // Always use the live position + actual ground speed once the aircraft is airborne
      // (including the initial climb): great-circle remaining distance / current GS is the
      // same flight-time-remaining formula ElevateX shows. The tracker's EIBT/ELDT can be
      // stale (computed from the scheduled ETD + planned duration) and must never shorten
      // the remaining time below what the aircraft can physically fly.
      if (Number.isFinite(remNm) && remNm >= 0 && Number.isFinite(gsLive) && gsLive > 80) {
        const remS = (remNm / gsLive) * 3600;
        etaMs = anchorMs + remS * 1000;
        out.etaSource = 'live';
        out.eteMin = (etaMs - nowMs) / 60000;
      } else {
        const trackerEta = Number.isFinite(estInMs) ? estInMs : estOnMs;
        const minEta = Number.isFinite(remNm) && remNm > 0
          ? anchorMs + (remNm / 700) * 3600 * 1000 : -Infinity;
        if (Number.isFinite(trackerEta) && trackerEta > nowMs + 30000 && trackerEta >= minEta) {
          etaMs = trackerEta;
          out.etaSource = 'tracker';
        }
        if (Number.isFinite(etaMs) && etaMs > nowMs) out.eteMin = (etaMs - nowMs) / 60000;
      }
    }
    out.etaMs = etaMs;
    out.landingMs = etaMs;
    if (airborne && hasPos && !((Number.isFinite(vsFpm) && vsFpm > 400) || String(t.trend || '').toLowerCase() === 'climb')
      && Number.isFinite(remNm) && remNm >= 0 && Number.isFinite(altFt) && Number.isFinite(gsLive) && gsLive > 80) {
      let destElev = Number(f?.arrival_briefing?.airport?.elevation_ft);
      if (!Number.isFinite(destElev)) destElev = Number(f?.dest?.elevation_ft);
      if (!Number.isFinite(destElev)) destElev = 0;
      const toDescend = altFt - destElev;
      if (toDescend > 4000) {
        let descentNm = Math.max(20, (toDescend / 1000) * 3 + 8);
        if (altFt < 30000) descentNm = Math.max(descentNm, 80);
        const distToTod = remNm - descentNm;
        if (Number.isFinite(totalNm)) out.todDistNm = Math.max(0, totalNm - descentNm);
        if (distToTod <= 0.5) {
          out.todMs = nowMs;
          out.todSource = 'passed';
          out.todPassed = true;
          out.distToTodNm = 0;
          out.todInMin = 0;
        } else {
          const todS = (distToTod / gsLive) * 3600;
          const todMs = anchorMs + todS * 1000;
          out.todMs = todMs;
          out.todSource = 'rule';
          out.distToTodNm = distToTod;
          out.todInMin = (todMs - nowMs) / 60000;
        }
      }
    }
    return out;
  }

  const last = fixes[fixes.length - 1];
  const totalNm = Number(last.d) || 0;
  const totalS = Number(last.t) || 0;
  const plannedOffMs = plan.off_utc ? Date.parse(plan.off_utc) : NaN;
  const refOffMs = Number.isFinite(offMs) ? offMs : plannedOffMs;
  let todIdx = Number.isInteger(plan.tod) ? plan.tod : fixes.findIndex((x) => x.st === 'TOD' || x.id === 'TOD');
  if (!(todIdx > 0)) todIdx = -1;

  // 1) Distance flown along the route: project the live position on the route legs (airborne
  //    only — on the ground the position is the gate, not a point on the route); fall back to
  //    elapsed time since take-off, or the planned position before departure.
  let alongNm = NaN, crossNm = NaN, alongFromPos = false;
  if (hasPos && airborne) {
    let best = null;
    for (let i = 1; i < fixes.length; i++) {
      const a = fixes[i - 1], b = fixes[i];
      if (![a.lat, a.lon, b.lat, b.lon].every((v) => Number.isFinite(Number(v)))) continue;
      const pr = _legProjection(lat, lon,
        { lat: Number(a.lat), lon: Number(a.lon) }, { lat: Number(b.lat), lon: Number(b.lon) });
      if (!best || pr.cross < best.cross) best = { ...pr, i };
    }
    if (best && best.cross <= 220) {
      const a = fixes[best.i - 1], b = fixes[best.i];
      alongNm = Number(a.d) + best.t * (Number(b.d) - Number(a.d));
      crossNm = best.cross;
      alongFromPos = true;
    }
  }
  const elapsedS = Number.isFinite(offMs) ? (nowMs - offMs) / 1000 : NaN;
  const usingLive = airborne && (Number.isFinite(alongNm) || Number.isFinite(elapsedS));
  let planElapsedS;
  if (!Number.isFinite(alongNm)) {
    if (!airborne) {
      // On the ground (on stand / boarding / pushback / taxi / landed at the gate) the route
      // has not started: progress stays at the departure end and NEVER advances with the
      // clock. Only an airborne flight moves along the route.
      planElapsedS = 0;
    } else if (Number.isFinite(elapsedS)) {
      planElapsedS = Math.max(0, Math.min(totalS, elapsedS));
    } else {
      // Airborne without a take-off time yet: planned position at "now" along the timeline.
      planElapsedS = Number.isFinite(refOffMs)
        ? Math.max(0, Math.min(totalS, (nowMs - refOffMs) / 1000)) : 0;
    }
    alongNm = 0;
    for (let i = 1; i < fixes.length; i++) {
      const a = fixes[i - 1], b = fixes[i];
      if (Number(b.t) >= planElapsedS) {
        const span = Number(b.t) - Number(a.t);
        const frac = span > 0 ? (planElapsedS - Number(a.t)) / span : 0;
        alongNm = Number(a.d) + frac * (Number(b.d) - Number(a.d));
        break;
      }
      alongNm = Number(b.d);
    }
  } else {
    planElapsedS = _planAt(fixes, 't', alongNm);
  }
  alongNm = Math.max(0, Math.min(totalNm, alongNm));

  // 2) Wind-aware ground speed model. SimBrief gives planned wind (direction/speed) and
  //    altitude at every navlog fix; the tracker gives the actual wind and ground speed at
  //    the aircraft. We compare live wind with the planned wind at the current position and
  //    propagate that wind anomaly along the remaining route (decaying over distance), and
  //    scale planned leg TAS by the live performance ratio. This corrects ETA and TOD leg by
  //    leg instead of applying one uniform cruise speed ratio.
  const gsPlanNow = _planAt(fixes, 'gs', alongNm);
  const todDNm = todIdx > 0 ? Number(fixes[todIdx].d) : NaN;
  const beforeTod = Number.isFinite(todDNm) ? alongNm < todDNm : true;
  // Initial climb: right after take-off GS is still low and building; raw distance/GS
  // would balloon to hours. Keep the planned navlog climb profile until established.
  let initialClimb = false;
  if (airborne) {
    const offRaw = t.off_utc || plan.off_utc;
    const offRawMs = offRaw ? Date.parse(offRaw) : NaN;
    if (Number.isFinite(offRawMs)) {
      const elapsedMin = (nowMs - offRawMs) / 60000;
      initialClimb = (elapsedMin < 20 && ((Number.isFinite(altFt) && altFt < 15000)
        || (Number.isFinite(vsFpm) && vsFpm > 600)))
        || (elapsedMin < 12 && Number.isFinite(gsLive) && gsLive < 250);
    }
  }
  const liveOk = !initialClimb && Number.isFinite(gsLive) && gsLive > 90 && Number.isFinite(gsPlanNow) && gsPlanNow > 90;
  const gsRatio = liveOk ? Math.max(0.7, Math.min(1.4, gsLive / gsPlanNow)) : 1;
  const cruiseScale = beforeTod ? gsRatio : 1 + (gsRatio - 1) * 0.3;
  const hasLiveWind = airborne && !initialClimb && Number.isFinite(windDir) && Number.isFinite(windKt) && windKt >= 2;
  let perfRatio = 1, anomalyE = 0, anomalyN = 0, windDeltaKt = NaN, tempFactor = 1;
  let liveModelGs = NaN;
  if (hasLiveWind) {
    const liveVec = _windVec(windDir, windKt);
    const planNow = _windAtDistance(fixes, alongNm);
    if (liveVec) {
      const planE = planNow ? planNow.east : 0, planN = planNow ? planNow.north : 0;
      anomalyE = liveVec.east - planE;
      anomalyN = liveVec.north - planN;
      let curLeg = fixes.length - 1;
      for (let i = 1; i < fixes.length; i += 1) {
        if (Number(fixes[i].d) > alongNm) { curLeg = i; break; }
      }
      const ca = fixes[curLeg - 1], cb = fixes[curLeg];
      const coordsOk = [ca.lat, ca.lon, cb.lat, cb.lon].every((v) => Number.isFinite(Number(v)));
      const curBrg = coordsOk
        ? _routeBearingDeg(Number(ca.lat), Number(ca.lon), Number(cb.lat), Number(cb.lon)) : 0;
      const uE = Math.sin((curBrg * Math.PI) / 180), uN = Math.cos((curBrg * Math.PI) / 180);
      const tailPlanNow = planE * uE + planN * uN;
      const tailLiveNow = liveVec.east * uE + liveVec.north * uN;
      windDeltaKt = tailLiveNow - tailPlanNow;
      const tasNow = Number.isFinite(gsPlanNow) ? gsPlanNow - tailPlanNow : _legTas(fixes, curLeg);
      const planOat = _planAt(fixes, 'oat', alongNm);
      if (Number.isFinite(oatC) && Number.isFinite(planOat) && oatC > -80 && planOat > -80) {
        // Constant-Mach TAS scales with sqrt(temperature): apply live-vs-planned OAT deviation.
        tempFactor = Math.max(0.97, Math.min(1.03, Math.sqrt((oatC + 273.15) / (planOat + 273.15))));
      }
      liveModelGs = tasNow * tempFactor + tailLiveNow;
      if (liveOk && Number.isFinite(liveModelGs) && liveModelGs > 90) {
        perfRatio = Math.max(0.82, Math.min(1.18, gsLive / liveModelGs));
      }
    }
  }
  const windOpts = {
    hasLiveWind: Boolean(hasLiveWind && Number.isFinite(anomalyE)),
    anomalyE, anomalyN, perfRatio, tempFactor, fallbackRatio: gsRatio,
    fromNm: alongNm, decayNm: 900,
  };

  // 3) ETA & TOD. The navlog's last fix is touchdown at the destination airport; SimBrief's
  //    on-blocks ETA adds the taxi-in (plan.taxi_in_s === est_in - est_on).
  let taxiInS = Number(plan.taxi_in_s);
  if (!Number.isFinite(taxiInS)) {
    const pIn = plan.in_utc ? Date.parse(plan.in_utc) : NaN;
    const pOn = plan.on_utc ? Date.parse(plan.on_utc) : NaN;
    taxiInS = Number.isFinite(pIn) && Number.isFinite(pOn) ? Math.max(0, (pIn - pOn) / 1000) : 0;
  }
  taxiInS = Math.max(0, taxiInS);
  let taxiOutS = Number(plan.taxi_out_s);
  if (!Number.isFinite(taxiOutS)) {
    const pOut = plan.out_utc ? Date.parse(plan.out_utc) : NaN;
    const pOff = plan.off_utc ? Date.parse(plan.off_utc) : NaN;
    taxiOutS = Number.isFinite(pOut) && Number.isFinite(pOff) ? Math.max(0, (pOff - pOut) / 1000) : 0;
  }
  taxiOutS = Math.max(0, taxiOutS);
  let etaMs, todMs, todSource = '', todPassed = false, todInMin = NaN, todDistNm = NaN;
  let effectiveRatio = 1;
  if (usingLive) {
    const remPlanS = Math.max(0, totalS - planElapsedS);
    let remS = windOpts.hasLiveWind
      ? _windAdjustedSeconds(fixes, alongNm, totalNm, windOpts)
      : remPlanS / cruiseScale;
    if (!(remS > 0) && remPlanS > 0) remS = remPlanS / cruiseScale;
    // Exact ElevateX ETE/ETA formula (from their live map client): great-circle distance
    // from the live aircraft position to the destination airport / current ground speed.
    // This is the same "remaining" value ElevateX displays, never depends on the stale
    // planned eibt/eldt, and cannot hit 0 while the aircraft is still short of destination.
    let liveEteS = NaN;
    let remDistNow = NaN;
    if (hasPos) {
      const dLatNow = Number(f?.dest?.lat), dLonNow = Number(f?.dest?.lon);
      if (Number.isFinite(dLatNow) && Number.isFinite(dLonNow)) {
        const dNm = liveMapDistanceNm(lat, lon, dLatNow, dLonNow);
        if (Number.isFinite(dNm)) {
          remDistNow = dNm;
          if (Number.isFinite(gsLive) && gsLive >= 80) liveEteS = (dNm / gsLive) * 3600;
        }
      }
    }
    // Always use the ACTUAL live ground speed the aircraft is flying right now - also in
    // the initial climb. When the aircraft slows for approach/landing, the live GS drops
    // and the ETE automatically extends; no planned-speed assumption is needed.
    if (Number.isFinite(liveEteS) && liveEteS > 0) remS = liveEteS;
    if (remS > 0 && remPlanS > 0) effectiveRatio = remPlanS / remS;
    // Anchor to the position observation time (not now): a stale tracker feed must not
    // keep pushing the estimated on-blocks time later while the aircraft is not moving.
    etaMs = anchorMs + remS * 1000 + taxiInS * 1000;
    out.etaSource = 'live';
    // Tracker EIBT/ELDT is only a fallback when no live position+GS distance estimate is
    // available, it is still in the future, and it is physically plausible (an aircraft
    // cannot average more than ~700 kt over the remaining distance).
    const trackerEtaMs = Number.isFinite(estInMs)
      ? estInMs
      : (Number.isFinite(estOnMs) ? estOnMs + taxiInS * 1000 : NaN);
    const minTrackerEtaMs = Number.isFinite(remDistNow) && remDistNow > 0
      ? anchorMs + (remDistNow / 700) * 3600 * 1000 + taxiInS * 1000 : -Infinity;
    if (!Number.isFinite(liveEteS) && Number.isFinite(trackerEtaMs) && trackerEtaMs > nowMs + 30000
      && trackerEtaMs >= minTrackerEtaMs) {
      etaMs = trackerEtaMs;
      out.etaSource = 'tracker';
    }
    if (todIdx > 0) {
      todDistNm = todDNm;
      if (alongNm >= todDNm - 0.5) {
        todPassed = true;
        todMs = nowMs;
        todSource = 'passed';
      } else {
        const remToTodS = Math.max(0, Number(fixes[todIdx].t) - planElapsedS);
        let toTodS = windOpts.hasLiveWind
          ? _windAdjustedSeconds(fixes, alongNm, todDNm, windOpts)
          : remToTodS / cruiseScale;
        if (!(toTodS > 0) && remToTodS > 0) toTodS = remToTodS / cruiseScale;
        todMs = anchorMs + toTodS * 1000;
        todSource = 'live';
        todInMin = toTodS / 60;
      }
    }
  } else {
    // Not airborne yet: shift the planned take-off for a delayed schedule or an actual
    // pushback, so the forecast on-blocks time already reflects the departure delay.
    let baseOffMs = refOffMs;
    const outMs = t.out_utc ? Date.parse(t.out_utc) : NaN;
    const etdMsNow = Date.parse(f?.etd_utc || '');
    const takeoffCandidates = [];
    if (Number.isFinite(refOffMs)) takeoffCandidates.push(refOffMs);
    if (Number.isFinite(etdMsNow)) takeoffCandidates.push(etdMsNow + taxiOutS * 1000);
    if (Number.isFinite(outMs)) takeoffCandidates.push(outMs + taxiOutS * 1000);
    if (takeoffCandidates.length) baseOffMs = Math.max(...takeoffCandidates);
    etaMs = Number.isFinite(baseOffMs) ? baseOffMs + totalS * 1000 + taxiInS * 1000 : etaPlannedMs;
    out.etaSource = 'plan';
    if (todIdx > 0) {
      todDistNm = todDNm;
      todMs = Number.isFinite(baseOffMs) ? baseOffMs + Number(fixes[todIdx].t) * 1000 : NaN;
      todSource = 'plan';
      todInMin = Number.isFinite(todMs) ? Math.max(0, (todMs - nowMs) / 60000) : NaN;
    }
  }
  out.gsRatio = Number.isFinite(effectiveRatio) ? effectiveRatio : 1;
  out.perfRatio = perfRatio;
  out.windAdjusted = Boolean(windOpts.hasLiveWind);
  out.windDeltaKt = windDeltaKt;
  out.tempFactor = tempFactor;
  out.liveModelGs = liveModelGs;

  // 4) Wind at the current point (live ElevateX wind preferred; planned winds otherwise).
  const pwd = _planAt(fixes, 'wd', alongNm), pws = _planAt(fixes, 'ws', alongNm);
  const simWind = Number.isFinite(pwd) || Number.isFinite(pws)
    ? { dir: Number.isFinite(pwd) ? Math.round(pwd) : null, kt: Number.isFinite(pws) ? Math.round(pws) : null }
    : null;
  const nextFix = fixes.find((x) => Number(x.d) > alongNm) || last;
  const result = {
    ...out,
    etaMs,
    todMs, todSource, todPassed, todInMin, todDistNm,
    todIdent: todIdx > 0 ? String(fixes[todIdx].id || 'TOD') : '',
    remainingNm: Math.max(0, totalNm - alongNm),
    flownNm: alongNm,
    totalNm,
    eteMin: Number.isFinite(etaMs) ? Math.max(0, (etaMs - nowMs) / 60000) : NaN,
    gsPlan: Number.isFinite(gsPlanNow) ? gsPlanNow : NaN,
    gsRatio: out.gsRatio,
    crossNm,
    landingMs: Number.isFinite(etaMs) ? etaMs - taxiInS * 1000 : NaN,
    taxiInMin: taxiInS / 60,
    stage: String(nextFix.st || ''),
    simWind,
  };
  return result;
}

// Forecast time in the selected mode (Zulu → "0941Z", LT → "04:41 LT").
function _fcTime(ms, tz) {
  if (!Number.isFinite(ms)) return 'N/A';
  const iso = new Date(ms).toISOString();
  return isZuluMode() ? fmtZulu(iso) : `${fmtTime(iso, tz || 'UTC')} LT`;
}

function _forecastRel(ms, nowMs) {
  const diff = ms - nowMs;
  const abs = Math.abs(diff);
  const h = Math.floor(abs / 3600000);
  const m = Math.floor((abs % 3600000) / 60000);
  const txt = `${h}h ${String(m).padStart(2, '0')}m`;
  return diff >= 0 ? `in ${txt}` : `${txt} ago`;
}

function renderForecastCard(f) {
  if (!f || f.status === 'completed') return '';
  const now = Date.now();
  const fc = flightForecast(f, now);
  const dTz = f.dest.tz || 'UTC';
  const destIata = f.dest.iata || f.dest.icao || '';
  const etaOk = Number.isFinite(fc.etaMs);
  const etaZ = etaOk ? _fcTime(fc.etaMs, dTz) : 'N/A';
  const etaLocal = etaOk ? fmtTime(new Date(fc.etaMs).toISOString(), dTz) : 'N/A';
  const sbEta = f.eta_utc ? fmtZulu(f.eta_utc) : null;
  const trkEta = Number.isFinite(fc.estInMs) ? fmtZulu(new Date(fc.estInMs).toISOString()) : null;
  const sourceLabel = fc.etaSource === 'live' ? 'live position & speed'
    : (fc.etaSource === 'tracker' ? 'tracker estimate' : 'SimBrief plan');
  const badgeCls = fc.etaSource === 'live' ? 'blue' : 'dim';
  const metaBits = [];
  if (sbEta) metaBits.push(`SimBrief ${sbEta}`);
  if (trkEta) metaBits.push(`ElevateX ${trkEta}`);
  const todOk = Number.isFinite(fc.todMs) && !fc.todPassed;
  const todTimeZ = todOk ? _fcTime(fc.todMs, dTz) : '';
  const todLocal = todOk ? fmtTime(new Date(fc.todMs).toISOString(), dTz) : '';
  const todAlt = todOk ? (isZuluMode() ? `${todLocal} ${destIata} LT` : fmtZulu(new Date(fc.todMs).toISOString())) : '';
  const windBits = [];
  if (Number.isFinite(fc.windDir) && Number.isFinite(fc.windKt)) {
    windBits.push(`Wind ${String(Math.round(fc.windDir)).padStart(3, '0')}° / ${Math.round(fc.windKt)} kt`);
  } else if (fc.simWind) {
    windBits.push(`Wind ${fc.simWind.dir != null ? String(fc.simWind.dir).padStart(3, '0') : 'N/A'}° / ${fc.simWind.kt != null ? fc.simWind.kt : 'N/A'} kt (plan)`);
  }
  if (Number.isFinite(fc.oatC)) windBits.push(`OAT ${Math.round(fc.oatC)} °C`);
  if (Number.isFinite(fc.gsLive)) windBits.push(`GS ${Math.round(fc.gsLive)} kt`);
  if (Number.isFinite(fc.gsPlan) && fc.etaSource === 'live') windBits.push(`plan ${Math.round(fc.gsPlan)} kt`);
  const ratioOk = fc.hasPlan && Number.isFinite(fc.gsRatio) && Math.abs(fc.gsRatio - 1) >= 0.02 && fc.etaSource === 'live';
  const etaSub = [];
  if (etaOk && isZuluMode()) etaSub.push(`<span data-fc-eta-local>${esc(etaLocal)} ${esc(destIata)} LT</span>`);
  if (etaOk && !isZuluMode()) etaSub.push(`<span data-fc-eta-zulu class="mono">${esc(fmtZulu(new Date(fc.etaMs).toISOString()))}</span>`);
  etaSub.push(`<span data-fc-eta-in>${etaOk ? esc(_forecastRel(fc.etaMs, now)) : 'N/A'}</span>`);
  if (fc.etaSource === 'live' && Number.isFinite(fc.landingMs)) {
    etaSub.push(`<span data-fc-landing>touchdown ${esc(fmtZulu(new Date(fc.landingMs).toISOString()))}${Number.isFinite(fc.taxiInMin) && fc.taxiInMin > 0 ? ` + ${Math.round(fc.taxiInMin)}m taxi-in` : ''}</span>`);
  }
  const aheadNm = fc.hasPlan && !fc.todPassed && Number.isFinite(fc.todDistNm) && Number.isFinite(fc.flownNm)
    ? Math.max(0, Math.round(fc.todDistNm - fc.flownNm)) : NaN;
  const todBlock = fc.todPassed
    ? `<strong class="mono fc-passed">PASSED</strong><small>TOD passed — landing ETA on the left</small>`
    : (todOk
      ? `<strong class="mono" data-fc-tod-time>${esc(todTimeZ)}</strong>
         <small><span data-fc-tod-in>${esc(_forecastRel(fc.todMs, now))}</span> · ${esc(todAlt)}${Number.isFinite(aheadNm) ? ` · ${aheadNm} nm ahead` : ''}</small>`
      : `<strong class="mono">—</strong><small>no SimBrief navlog for this flight — import/open the OFP first</small>`);
  return `
    <section class="fcard fc-card" data-card="forecast">
      <header class="fcard-head">
        <h4>Flight forecast</h4>
        <span class="badge ${badgeCls}">${esc(sourceLabel)}</span>
        <span class="fcard-meta">${esc(metaBits.join(' · ') || 'winds included')}</span>
      </header>
      <div class="fc-grid">
        <div class="fc-cell fc-eta">
          <span class="tk-label">ESTIMATED ON-BLOCKS${fc.etaSource === 'plan' ? ' · PLAN' : ''}</span>
          <strong class="mono" data-fc-eta-time>${esc(etaZ)}</strong>
          <small>${etaSub.join(' · ')}</small>
        </div>
        <div class="fc-cell fc-tod">
          <span class="tk-label">TOP OF DESCENT${fc.todSource === 'plan' ? ' · PLAN' : ''}</span>
          ${todBlock}
        </div>
      </div>
      <div class="fc-notes">
        ${windBits.length ? `<span class="fc-wind mono">${esc(windBits.join(' · '))}</span>` : ''}
        ${Number.isFinite(fc.remainingNm)
          ? `<span class="fc-rem mono">${esc(`${Math.round(fc.remainingNm)} nm to run`)}${Number.isFinite(fc.eteMin) ? ` · ${esc(fmtFlightMinutes(fc.eteMin))} air time left` : ''}${ratioOk ? ` · ${fc.gsRatio > 1 ? 'faster' : 'slower'} than plan ×${fc.gsRatio.toFixed(2)}` : ''}</span>`
          : ''}
      </div>
    </section>`;
}

// Refreshes the ticking parts of the forecast card and the live ETA line in the countdown card.
function updateForecastTickers(card, f, now) {
  const fc = flightForecast(f, now);
  const set = (sel, text) => { const el = card.querySelector(sel); if (el) el.textContent = text; };
  const dTz = f.dest.tz || 'UTC';
  const destIata = f.dest.iata || f.dest.icao || '';
  if (Number.isFinite(fc.etaMs)) {
    set('[data-fc-eta-time]', _fcTime(fc.etaMs, dTz));
    set('[data-fc-eta-local]', `${fmtTime(new Date(fc.etaMs).toISOString(), dTz)} ${destIata} LT`);
    set('[data-fc-eta-zulu]', fmtZulu(new Date(fc.etaMs).toISOString()));
    set('[data-fc-eta-in]', _forecastRel(fc.etaMs, now));
    if (fc.etaSource === 'live' && Number.isFinite(fc.landingMs)) {
      set('[data-fc-landing]', `touchdown ${isZuluMode() ? fmtZulu(new Date(fc.landingMs).toISOString()) : `${fmtTime(new Date(fc.landingMs).toISOString(), dTz)} LT`}${Number.isFinite(fc.taxiInMin) && fc.taxiInMin > 0 ? ` + ${Math.round(fc.taxiInMin)}m taxi-in` : ''}`);
    }
  }
  if (Number.isFinite(fc.todMs) && !fc.todPassed) {
    set('[data-fc-tod-time]', _fcTime(fc.todMs, dTz));
    set('[data-fc-tod-in]', _forecastRel(fc.todMs, now));
  }
  const liveEta = card.querySelector('[data-eta-live]');
  if (liveEta) {
    const changes = countdownTimeChanges(f, now);
    if (f.status !== 'completed' && f.status !== 'cancelled' && fc.etaSource === 'live'
      && Number.isFinite(fc.etaMs) && !Number.isFinite(changes.onMs)) {
      liveEta.textContent = `live ETA ${_fcTime(fc.etaMs, dTz)}`;
      liveEta.hidden = false;
    } else {
      liveEta.hidden = true;
    }
  }
}

/* ---------- GSX ground status (local GSX Remote API, Couatl log fallback) ---------- */

function renderGsx(f) {
  const g = state.gsx;
  if (!g || !g.installed) return '';
  if (f && f.status === 'completed' && !g.available && !g.running) return '';
  const services = Array.isArray(g.services) ? g.services : [];
  const active = services.filter((s) => s.active);
  const phase = gsxDisplayPhase(g.phase) || 'GSX';
  const badgeCls = active.length ? 'amber' : (g.available ? 'green' : 'dim');
  const metaBits = [];
  if (g.available) {
    metaBits.push(`GSX ${g.running ? 'running' : 'idle'}`);
    if (g.aircraft) metaBits.push(g.aircraft);
    if (services.length) metaBits.push(`${services.length} service${services.length === 1 ? '' : 's'}`);
  } else {
    metaBits.push(g.running ? 'GSX session running' : 'GSX idle');
  }
  const meta = metaBits.join(' · ');
  const chips = services.map((s) => {
    const sub = s.progress || s.state_text || '';
    const statusDetail = String(s.status_text || '').split(/\s*\n\s*/).filter(Boolean).join(' · ');
    const tip = [s.operator, s.state, statusDetail || s.progress || s.state_text].filter(Boolean).join(' · ');
    return `
        <span class="gsx-chip ${s.active ? 'on' : 'done'}" title="${esc(tip)}">
          <b>${esc(s.name)}</b><em>${esc(s.state)}</em>${sub ? `<small>${esc(sub)}</small>` : ''}
        </span>`;
  }).join('');
  const operators = g.operators && typeof g.operators === 'object' ? g.operators : {};
  const opBits = [
    operators.handling ? `Handling ${operators.handling}` : '',
    operators.fuel ? `Fuel ${operators.fuel}` : '',
  ].filter(Boolean);
  // Just the headline (GSX status sentence / running service progress) and the handler line;
  // the raw statusHtml lines stay in the API payload but are too noisy for the card.
  const detail = g.detail
    ? `<div class="gsx-detail">
        <strong>${esc(g.detail)}</strong>
        ${opBits.length ? `<small>${esc(opBits.join(' · '))}</small>` : ''}
        ${!g.available && g.message_time ? `<small class="mono">${esc(g.message_time)}</small>` : ''}
      </div>`
    : '';
  const note = g.note ? `<div class="gsx-note">${esc(g.note)}</div>` : '';
  return `
    <section class="fcard gsx-card" data-card="gsx">
      <header class="fcard-head">
        <h4>GSX ground status</h4>
        <span class="badge ${badgeCls}">${esc(phase.toUpperCase())}</span>
        <span class="fcard-meta">${esc(meta)}</span>
      </header>
      <div class="gsx-body">
        ${detail}
        ${chips ? `<div class="gsx-services">${chips}</div>` : ''}
        ${note}
      </div>
    </section>`;
}

function refreshGsxSlot() {
  const slot = $('#gsx-slot');
  if (!slot) return;
  slot.innerHTML = renderGsx(selectedFlight());
}

// GSX is only relevant on the ground. Skip GSX polling while the current flight is in
// the climb / cruise / descent phase (it resumes automatically for approach, landing and
// ground operations).
function gsxPollingNeeded() {
  const own = (f) => (typeof isMyFlight === 'function' ? isMyFlight(f) : true);
  const liveFlights = (state.flights || []).filter((f) => f && f.status === 'live');
  const live = liveFlights.find((f) => own(f)) || liveFlights[0];
  let target = live || (typeof pickMyFlight === 'function' ? pickMyFlight() : null);
  if (!target || target.status === 'completed' || target.status === 'cancelled') {
    // Keep reading GSX briefly after landing so the arrival gate is filled from the
    // stand selected in GSX even if the flight has already moved to Completed.
    const now = Date.now();
    const recent = (state.flights || [])
      .map(withEffectiveStatus)
      .filter((f) => gsxRecentArrival(f, now))
      .sort((a, b) => gsxArrivalTimeMs(b) - gsxArrivalTimeMs(a));
    if (!recent.length) return false;
    target = recent[0];
  }
  const phase = typeof flightPhaseFor === 'function' ? flightPhaseFor(target, Date.now()) : 'on_stand';
  if (['climbing', 'cruise', 'descent'].includes(phase)) return false;
  const g = state.gsx;
  if (g && g.available && /^(airborne|cruising|departing|in flight)/i.test(String(g.phase || '').trim())) {
    const pos = target.track?.position || {};
    const onGround = pos.on_ground === true || pos.on_ground === 1 || pos.on_ground === '1';
    if (!onGround && !['approach', 'landing', 'taxi_in', 'at_stand'].includes(phase)) return false;
  }
  return true;
}

// The gate/stand currently selected in GSX, mapped onto a flight's departure or
// arrival side using the airport GSX reports and whether the flight has landed.
function gsxGateForFlight(f) {
  const g = state.gsx;
  if (!g || !g.available || !g.gate || !f) return null;
  const ap = String(g.airport?.icao || '').trim().toUpperCase();
  if (!ap) return null;
  const orig = String(f.origin?.icao || '').trim().toUpperCase();
  const dest = String(f.dest?.icao || '').trim().toUpperCase();
  const trackStatus = String(f.track?.status || '').toLowerCase();
  const landed = Boolean(f.actual_on_utc || f.track?.on_utc || ['landed', 'in_block'].includes(trackStatus));
  const finished = f.status === 'completed';
  // Only the flight the pilot is actually flying (LIVE: on stand at its origin before pushback,
  // or at its destination after landing) follows the GSX stand. Upcoming flights never inherit
  // a stand/gate from the aircraft's current position — no gate is copied between flights.
  if (!finished && f.status !== 'live') return null;
  let side = null;
  if (orig === dest) {
    if (landed) side = 'arrival';
    else if (!finished) side = 'departure';
  } else if (ap === dest) {
    side = 'arrival';
  } else if (ap === orig) {
    // A completed flight's departure gate is history; only an active/upcoming departure
    // should follow the stand GSX currently has selected at its origin.
    if (!finished) side = 'departure';
  }
  if (!side) return null;
  return {
    gate: String(g.gate).trim().slice(0, 12),
    raw: String(g.gate_raw || g.gate).trim(),
    airport: ap,
    side,
  };
}

function gsxArrivalTimeMs(f) {
  return Date.parse(
    f.actual_in_utc || f.actual_on_utc || f.track?.in_utc || f.track?.on_utc || f.eta_utc || '',
  );
}

function gsxRecentArrival(f, now = Date.now()) {
  if (!f || f.status !== 'completed') return false;
  const at = gsxArrivalTimeMs(f);
  if (!Number.isFinite(at)) return false;
  return now - at >= -3600000 && now - at <= 24 * 3600000;
}

function markGsxGateApplied(slotKey, appliedKey) {
  state.gsxGateApplied[slotKey] = appliedKey;
  try { localStorage.setItem('lx_gsx_gate_applied', JSON.stringify(state.gsxGateApplied)); } catch { /* ignore */ }
}

// Auto-apply the GSX-selected gate to the relevant live/upcoming flight, and to the
// most recent completed arrival at GSX's current airport (so the arrival gate is also
// filled straight from GSX once the flight has landed and GSX is at the stand). It only
// fills an EMPTY gate slot: a gate that is already set (manually or previously) is never
// overwritten by GSX. It also never touches the gate form while the pilot is typing.
async function syncGateFromGsx() {
  const g = state.gsx;
  if (!g || !g.available || !g.gate || state.gsxGateSyncing) return;
  if (state.activeTab === 'myflight' && myFlightFormBusy()) return;
  const now = Date.now();
  const all = (state.flights || [])
    .map(withEffectiveStatus)
    .filter((f) => f.status !== 'cancelled' && isMyFlight(f));
  // Only the LIVE flight (the one the pilot is flying right now) gets its stand from GSX;
  // upcoming flights keep their gates empty until the pilot fills them.
  const matches = all
    .filter((f) => f.status === 'live')
    .map((f) => ({ f, info: gsxGateForFlight(f) }))
    .filter((x) => x.info);
  matches.sort((a, b) => (a.f.status === 'live' ? 0 : 1) - (b.f.status === 'live' ? 0 : 1)
    || Date.parse(a.f.etd_utc || 0) - Date.parse(b.f.etd_utc || 0));
  // Only the latest completed flight landed at this GSX airport can claim the selected
  // stand as its arrival gate.
  const recent = all
    .filter((f) => gsxRecentArrival(f, now))
    .map((f) => ({ f, info: gsxGateForFlight(f) }))
    .filter((x) => x.info && x.info.side === 'arrival')
    .sort((a, b) => gsxArrivalTimeMs(b.f) - gsxArrivalTimeMs(a.f))[0];
  if (recent && !matches.some((x) => x.f.id === recent.f.id)) matches.push(recent);
  if (!matches.length) return;
  for (const { f, info } of matches) {
    const slotKey = `${f.id}:${info.side}`;
    const appliedKey = `${info.airport}:${info.gate.toUpperCase()}`;
    const current = String((f.gates || {})[info.side] || '').trim();
    // A gate that is already set always wins - GSX only auto-fills an empty slot.
    if (current) {
      if (current.toUpperCase() === info.gate.toUpperCase()) {
        markGsxGateApplied(slotKey, appliedKey);
      }
      continue;
    }
    state.gsxGateSyncing = true;
    try {
      const payload = info.side === 'departure' ? { dep_gate: info.gate } : { arr_gate: info.gate };
      const res = await api(`/api/flights/${f.id}`, { method: 'PATCH', body: JSON.stringify(payload) });
      markGsxGateApplied(slotKey, appliedKey);
      await loadFlights();
      toast(`${f.flight_number} ${info.side === 'departure' ? 'departure' : 'arrival'} gate set from GSX: ${info.gate}`, 'ok');
      if (res.cloud_error) toast(`Cloud sync: ${res.cloud_error}`);
    } catch {
      /* best effort - the next GSX poll retries */
    } finally {
      state.gsxGateSyncing = false;
    }
    return;
  }
}

async function loadGsxStatus() {
  if (uiSuspended()) return;
  if (!gsxPollingNeeded()) return;
  try {
    const data = await api('/api/gsx');
    const sig = JSON.stringify({ ...data, observed_at: null });
    state.gsx = data;
    syncGateFromGsx().catch(() => {});
      if (sig !== state.gsxSig) {
      state.gsxSig = sig;
      refreshGsxSlot();
      if (state.activeTab === 'myflight' && !holdCancelButton) renderMyFlightPage();
      if (state.appStarted) schedulePoll();
    }
  } catch {
    /* GSX status is best-effort */
  }
}

// NOTE: the OFP / Flight review & sign popup is never opened automatically — the pilot opens
// it from the Sign & Release pill / release card / OFP button when ready.

// Kept only as a harmless no-op: the old "you forgot to release" toast was removed in favour
// of the always-visible Sign & Release pill on live flights.
function maybeWarnPushbackWithoutRelease() {
  return;
  const g = state.gsx;
  const kind = typeof gsxPhaseKind === 'function' ? gsxPhaseKind() : '';
  if (!g || !g.available || g.running === false || !['pushback', 'taxi'].includes(kind)) return;
  const ap = String(g.airport?.icao || '').trim().toUpperCase();
  const candidates = myFlightsList()
    .map(withEffectiveStatus)
    .filter((f) => f && f.status === 'live' && isMyFlight(f) && !f.released
      && (!ap || String(f.origin?.icao || '').trim().toUpperCase() === ap));
  if (!candidates.length) return;
  candidates.sort((a, b) => flightDepartureMs(a) - flightDepartureMs(b) || Number(a.id) - Number(b.id));
  const f = candidates[0];
  const token = `${f.id}:${kind}`;
  if (state.gsxPushbackWarned === token) return;
  state.gsxPushbackWarned = token;
  toast(`Release not signed - ${f.flight_number} has started ${kind === 'pushback' ? 'pushback' : 'taxi'} without a signed flight release. The release must be signed on stand before pushback.`, 'error');
}

function renderEvents(f) {
  const events = f.events || [];
  if (!events.length) return '';
  const items = events.map((e) => `
    <li>
      <span class="badge dim">${esc(EVENT_LABEL[e.kind] || e.kind)}</span>
      <span class="ev-time mono">${fmtClockUtc(e.at_utc)}Z</span>
      <span class="ev-detail">${esc(e.detail || '')}</span>
    </li>`).join('');
  return `
    <details class="events" data-sec="events"${detailOpenAttr('events')}>
      <summary>Flight plan log · ${events.length} recent</summary>
      <ul>${items}</ul>
    </details>`;
}

/* ---------- flight release modal (OFP review + PIC signature) ---------- */

function cleanupReleasePdf() {
  const pdf = state.releasePdf;
  state.releasePdf = null;
  if (pdf?.doc) {
    try { pdf.doc.destroy(); } catch { /* already destroyed */ }
  }
}

function closeReleaseModal() {
  cleanupReleasePdf();
  sigPad = null;
  $('#release-modal')?.classList.add('hidden');
  state.releaseId = null;
  state.releaseMode = 'release';
}

// mode: 'release' = OFP review + PIC signature, 'ofp' = read-only in-app OFP viewer.
function showReviewModal(flightId, mode) {
  const f = findFlight(flightId);
  if (!f) return;
  if (mode === 'release' && !isMyFlight(f)) {
    toast('Only the pilot flying this flight can sign its release.');
    return;
  }
  if (mode === 'release' && f.status === 'completed') {
    toast('This flight is already completed — a release can no longer be signed.');
    return;
  }
  if (mode === 'release' && !releaseWindowAllowed(f)) {
    toast('The flight release opens once the flight is live or boarding.');
    return;
  }
  state.releaseId = f.id;
  state.releaseMode = mode;
  sigPad = null;
  renderReleaseModal(f);
  if (mode !== 'ofp') signaturePadInit(f);
  $('#release-modal')?.classList.remove('hidden');
  loadReleaseBriefing(f);
  setTimeout(() => {
    const focusEl = mode === 'ofp'
      ? $('#release-modal [data-close-release]')
      : $('#sig-pad');
    focusEl?.focus();
  }, 40);
}

function openReleaseModal(flightId) {
  showReviewModal(flightId, 'release');
}

/* Opens the SimBrief OFP / briefing PDF inside Dispatch (never a SimBrief window). */
function openOfpModal(flightId) {
  showReviewModal(flightId, 'ofp');
}

function renderReleaseModal(f) {
  const body = $('#release-body');
  if (!body) return;
  const orig = f.origin.iata || f.origin.icao;
  const dest = f.dest.iata || f.dest.icao;
  const pilot = state.meta?.auth?.user?.display_name || state.meta?.pilot_name || '';
  const now = new Date().toISOString();
  const facts = [
    ['Flight', `${f.flight_number}${f.callsign ? ` · ${f.callsign}` : ''}`],
    ['Route', `${f.origin.icao} → ${f.dest.icao} (${orig} → ${dest})`],
    ['Aircraft', `${f.aircraft.reg} · ${f.aircraft.type_name || f.aircraft.type_icao}`],
    ['Off-blocks', `${f.etd_local} ${orig} LT · ${fmtZulu(f.etd_utc)}`],
    ['On-blocks', `${f.eta_local} ${dest} LT · ${fmtZulu(f.eta_utc)}`],
    ['Estimated block time', fmtFlightMinutes(f.block_min)],
  ];
  if (f.flight_level) facts.push(['Initial altitude', f.flight_level]);
  if (f.cost_index) facts.push(['Cost index', f.cost_index]);
  if (f.pax != null) facts.push(['Passengers', f.pax]);
  if (f.alternate) facts.push(['Alternate', f.alternate]);
  const releaseGates = f.gates || {};
  if (releaseGates.departure || releaseGates.arrival) {
    facts.push(['Gates', `${orig} ${releaseGates.departure || 'N/A'} → ${dest} ${releaseGates.arrival || 'N/A'}`]);
  }
  const isOfp = state.releaseMode === 'ofp';
  const links = [];
  if (f.simbrief_url) {
    links.push(`<a class="btn tiny ghost" href="${esc(f.simbrief_url)}" target="_blank" rel="noopener" title="Open this flight's OFP on SimBrief">${f.ofp_plan ? 'Open OFP on SimBrief ↗' : 'Generate / refresh on SimBrief ↗'}</a>`);
  }
  const linkNote = isOfp
    ? 'This is the SimBrief OFP briefing. Use the tools to write on it — notes stay on this device.'
    : 'Review the SimBrief OFP briefing before signing.';
  const ofpFooter = `
      <footer class="modal-actions">
        <button type="button" class="btn ghost" data-close-release>Close</button>
        ${f.status !== 'completed' && releaseWindowAllowed(f) ? `<button type="button" class="btn primary" data-release-from-ofp="${f.id}">Review &amp; sign release</button>` : ''}
      </footer>`;
  const releaseFooter = `
      <div class="release-sign-block">
        <div class="release-sign-step">
          <div class="release-sign-label"><span class="release-step-no">1</span> Signature — sign below or paste an image</div>
          <div class="sig-pad" id="sig-pad" tabindex="0" role="img" aria-label="Signature pad: draw with the mouse, pen or finger, or paste a signature image">
            <canvas id="sig-canvas" width="640" height="160"></canvas>
            <span class="sig-placeholder" id="sig-placeholder">Sign here — draw with mouse, pen or finger, or paste a signature image (Ctrl+V)</span>
          </div>
          <div class="sig-pad-tools">
            <button type="button" class="btn tiny ghost" data-sig-clear>Clear</button>
            <button type="button" class="btn tiny ghost" data-sig-paste>Paste image</button>
            <span class="muted small">Mouse / pen / finger · Ctrl+V pastes a copied signature image</span>
          </div>
        </div>
        <div class="release-sign-step">
          <label class="release-sign-label" for="release-signature"><span class="release-step-no">2</span> Then enter your name</label>
          <input id="release-signature" name="signature" type="text" maxlength="80" spellcheck="false" autocomplete="off" autocapitalize="words" placeholder="Sign above first, then enter your full name" value="${f.released ? esc(f.released_by || '') : ''}" aria-describedby="release-sign-hint" required disabled />
        </div>
        <div class="release-sign-meta">
          <span>Date / time (UTC)</span>
          <strong class="mono">${esc(now.slice(0, 10))} · ${esc(fmtZulu(now))}</strong>
        </div>
      </div>
      <div class="release-sign-hint" id="release-sign-hint">
        Sign first, then enter your name as Pilot-in-Command${pilot ? ` — signed in as <b>${esc(pilot)}</b>` : ''}. The name must match your pilot profile name.
      </div>
      <label class="release-confirm">
        <input type="checkbox" id="release-confirm" />
        <span>I have reviewed the SimBrief OFP briefing, weather and flight plan, and accept this flight release as Pilot-in-Command.</span>
      </label>
      <div id="release-status" class="release-status small" aria-live="polite"></div>
      <footer class="modal-actions">
        <button type="button" class="btn ghost" data-close-release>Cancel</button>
        <button type="submit" class="btn primary" id="release-submit" disabled>Sign &amp; release</button>
      </footer>`;
  body.innerHTML = `
    <header class="release-head">
      <div>
        <span class="page-eyebrow">SWISS Dispatch · ${isOfp ? 'SimBrief operational flight plan' : 'Operational flight plan'}</span>
        <h2 id="release-title">${isOfp ? 'Operational flight plan' : 'Flight release'} <span class="release-flt">${flightNoHtml(f.flight_number)}</span></h2>
      </div>
      <button type="button" class="btn ghost icon-btn" data-close-release aria-label="${isOfp ? 'Close OFP' : 'Close flight release'}">✕</button>
    </header>
    <form id="release-form" class="release-form" autocomplete="off" data-flight-id="${f.id}">
      <div class="release-sheet">
        <div class="release-sheet-top">
          <span>${isOfp ? 'Operational flight plan · SimBrief OFP' : 'Dispatch release · OFP acceptance'}</span>
          <span class="mono">${esc(f.static_id || '')}</span>
        </div>
        <dl class="release-grid">${facts.map(([k, v]) =>
          `<div><dt>${esc(k)}</dt><dd class="mono">${esc(v)}</dd></div>`).join('')}</dl>
        ${f.route ? `<div class="release-line"><span>Route</span><p class="mono">${esc(f.route)}</p></div>` : ''}
        ${f.notes ? `<div class="release-line"><span>Remarks</span><p>${esc(f.notes)}</p></div>` : ''}
      </div>
      ${(links.length || isOfp) ? `<div class="release-links">${links.join('')}<span class="muted small">${esc(linkNote)}</span></div>` : ''}
      <div class="release-pdf" id="release-pdf">
        <div class="release-pdf-head">
          <div>
            <span class="label">${isOfp ? 'OFP · SimBrief briefing PDF' : 'SimBrief briefing · full PDF'}</span>
            <span id="release-pdf-meta" class="muted small">Fetching the SimBrief briefing PDF…</span>
          </div>
          <div class="release-pdf-pager">
            <span id="release-pdf-page" class="mono small">– / –</span>
          </div>
        </div>
        <div class="release-pdf-toolbar" role="toolbar" aria-label="Briefing page and annotation tools">
          <span class="label">Page</span>
          <button type="button" class="pdf-tool active" data-pdf-tool="turn" aria-pressed="true" title="Drag the page sideways, use the side arrows or ← / → to turn pages">Turn page</button>
          <span class="pdf-tool-sep" aria-hidden="true"></span>
          <span class="label">Write</span>
          <button type="button" class="pdf-tool" data-pdf-tool="pen" aria-pressed="false">Pen</button>
          <button type="button" class="pdf-tool" data-pdf-tool="eraser" aria-pressed="false">Erase</button>
          <button type="button" class="pdf-swatch active" data-pdf-color="#E60005" style="--sw:#E60005" title="Red pen" aria-label="Red pen"></button>
          <button type="button" class="pdf-swatch" data-pdf-color="#1d4ed8" style="--sw:#1d4ed8" title="Blue pen" aria-label="Blue pen"></button>
          <button type="button" class="pdf-swatch" data-pdf-color="#111827" style="--sw:#111827" title="Black pen" aria-label="Black pen"></button>
          <button type="button" class="btn tiny ghost" data-pdf-undo>Undo</button>
          <button type="button" class="btn tiny ghost" data-pdf-clear>Clear page</button>
          <span class="muted small pdf-hint">Drag the page or use the arrows to turn · notes stay on this device.</span>
        </div>
        <div class="release-pdf-viewport" id="release-pdf-viewport">
          <div class="release-pdf-stage" id="release-pdf-stage">
            <div id="release-pdf-status" class="release-pdf-status muted small">Loading briefing PDF…</div>
            <div id="release-pdf-page-wrap" class="release-pdf-page hidden">
              <div id="release-pdf-sheet" class="release-pdf-sheet">
                <canvas id="release-pdf-canvas"></canvas>
                <canvas id="release-pdf-draw" class="release-pdf-draw"></canvas>
              </div>
            </div>
          </div>
          <button type="button" class="pdf-nav pdf-nav-prev" data-pdf-prev aria-label="Previous page" title="Previous page (←)" disabled>
            <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><path d="M15 4.5 8 12l7 7.5" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </button>
          <button type="button" class="pdf-nav pdf-nav-next" data-pdf-next aria-label="Next page" title="Next page (→)" disabled>
            <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true"><path d="M9 4.5 16 12l-7 7.5" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </button>
        </div>
        <div id="release-pdf-error" class="release-pdf-error small" aria-live="polite"></div>
      </div>
      ${isOfp ? ofpFooter : releaseFooter}
    </form>`;
  updateReleaseSubmitState();
}

/* ---------- SimBrief briefing PDF viewer + pen notes ---------- */

const BRIEFING_MARKS_KEY = 'swissDispatch.briefingMarks.v1';

function briefingMarksKey(f) {
  return String(f?.cloud_id || f?.static_id || f?.id || 'flight');
}

function loadBriefingMarks() {
  if (state.briefingMarks) return state.briefingMarks;
  try {
    state.briefingMarks = JSON.parse(localStorage.getItem(BRIEFING_MARKS_KEY) || '{}') || {};
  } catch {
    state.briefingMarks = {};
  }
  return state.briefingMarks;
}

function saveBriefingMarks() {
  try {
    localStorage.setItem(BRIEFING_MARKS_KEY, JSON.stringify(state.briefingMarks || {}));
  } catch {
    /* storage may be unavailable/full — annotations still work for this view */
  }
}

function briefingPageMarks(f, page) {
  const marks = loadBriefingMarks();
  const key = briefingMarksKey(f);
  marks[key] = marks[key] || {};
  marks[key][page] = marks[key][page] || [];
  return marks[key][page];
}

async function loadReleaseBriefing(f) {
  cleanupReleasePdf();
  const pdf = {
    flightId: f.id,
    flight: f,
    doc: null,
    page: 0,
    total: 0,
    tool: 'turn',
    color: '#E60005',
    loading: true,
    error: null,
    activeStroke: null,
    drag: null,
    turning: false,
  };
  state.releasePdf = pdf;
  const meta = $('#release-pdf-meta');
  const status = $('#release-pdf-status');
  const errEl = $('#release-pdf-error');
  if (errEl) errEl.textContent = '';
  updatePdfNav();
  syncPdfToolUi();
  try {
    const info = await api(`/api/flights/${f.id}/briefing`);
    if (state.releasePdf !== pdf) return;
    if (meta) {
      if (info.source === 'flight') {
        meta.textContent = `This flight's SimBrief briefing · ${info.label || ''}`;
        meta.classList.remove('warn');
      } else if (info.matches) {
        meta.textContent = `Latest SimBrief briefing · ${info.label || ''}`;
        meta.classList.remove('warn');
      } else {
        meta.textContent = `Latest SimBrief briefing (${info.label || 'unknown route'}) — check it matches ${f.origin.icao} → ${f.dest.icao}`;
        meta.classList.add('warn');
      }
    }
    if (!window.pdfjsLib) throw new Error('The PDF viewer library did not load (refresh the page).');
    window.pdfjsLib.GlobalWorkerOptions.workerSrc = '/static/vendor/pdf.worker.min.js';
    const resp = await fetch(info.pdf_url, { cache: 'no-store' });
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        detail = data.detail || detail;
      } catch { /* not JSON */ }
      throw new Error(detail);
    }
    const bytes = await resp.arrayBuffer();
    if (state.releasePdf !== pdf) return;
    const doc = await window.pdfjsLib.getDocument({ data: bytes }).promise;
    if (state.releasePdf !== pdf) {
      try { doc.destroy(); } catch { /* ignore */ }
      return;
    }
    pdf.doc = doc;
    pdf.total = doc.numPages;
    pdf.loading = false;
    if (status) status.classList.add('hidden');
    await renderReleasePdfPage(1);
  } catch (e) {
    if (state.releasePdf !== pdf) return;
    pdf.loading = false;
    pdf.error = e.message || String(e);
    if (status) {
      status.classList.remove('hidden');
      status.textContent = 'SimBrief briefing PDF unavailable.';
    }
    if (meta) meta.textContent = 'SimBrief briefing PDF unavailable';
    if (errEl) {
      errEl.textContent = `${pdf.error} You can still review the sheet on this page.`;
    }
    updatePdfNav();
  }
}

async function renderReleasePdfPage(pageNumber) {
  const pdf = state.releasePdf;
  if (!pdf?.doc || !pdf.flight) return;
  const pageNum = Math.min(Math.max(1, pageNumber), pdf.total);
  pdf.page = pageNum;
  const stage = $('#release-pdf-stage');
  const wrap = $('#release-pdf-page-wrap');
  const canvas = $('#release-pdf-canvas');
  const overlay = $('#release-pdf-draw');
  updatePdfNav();
  try {
    const page = await pdf.doc.getPage(pageNum);
    if (state.releasePdf !== pdf || pdf.page !== pageNum) return;
    const base = page.getViewport({ scale: 1 });
    // Leave room for the side arrows (stage padding) and the scrollbar.
    const stageCs = stage ? getComputedStyle(stage) : null;
    const padX = stageCs ? (parseFloat(stageCs.paddingLeft) || 0) + (parseFloat(stageCs.paddingRight) || 0) : 24;
    const maxWidth = Math.max(240, Math.min(760, (stage?.clientWidth || 700) - padX - 4));
    const cssScale = maxWidth / base.width;
    const cssW = Math.round(base.width * cssScale);
    const cssH = Math.round(base.height * cssScale);
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const viewport = page.getViewport({ scale: cssScale * dpr });
    canvas.width = viewport.width;
    canvas.height = viewport.height;
    canvas.style.width = `${cssW}px`;
    canvas.style.height = `${cssH}px`;
    overlay.width = viewport.width;
    overlay.height = viewport.height;
    overlay.style.width = `${cssW}px`;
    overlay.style.height = `${cssH}px`;
    const ctx = canvas.getContext('2d');
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    await page.render({ canvasContext: ctx, viewport }).promise;
    if (state.releasePdf !== pdf || pdf.page !== pageNum) return;
    wrap.classList.remove('hidden');
    if (stage) stage.scrollTop = 0;
    pdf.activeStroke = null;
    redrawReleaseAnnotations();
    attachReleaseDrawHandlers();
    syncPdfToolUi();
    attachReleaseTurnHandlers();
  } catch (e) {
    const errEl = $('#release-pdf-error');
    if (errEl) errEl.textContent = `Could not render briefing page: ${e.message || e}`;
  }
}

/* ---------- briefing page turning: side arrows, drag/swipe, ← / → keys ---------- */

function updatePdfNav() {
  const pdf = state.releasePdf;
  const ready = Boolean(pdf?.doc && pdf.total);
  const prev = $('#release-modal [data-pdf-prev]');
  const next = $('#release-modal [data-pdf-next]');
  if (prev) prev.disabled = !ready || pdf.page <= 1;
  if (next) next.disabled = !ready || pdf.page >= pdf.total;
  const label = $('#release-pdf-page');
  if (label) label.textContent = ready ? `${pdf.page} / ${pdf.total}` : '– / –';
  $('#release-modal')?.classList.toggle('pdf-ready', ready);
}

// Keeps the toolbar buttons, the ink overlay and the drag layer in sync with pdf.tool.
function syncPdfToolUi() {
  const pdf = state.releasePdf;
  if (!pdf) return;
  const modal = $('#release-modal');
  if (!modal) return;
  $$('[data-pdf-tool]', modal).forEach((b) => {
    const on = b.dataset.pdfTool === pdf.tool;
    b.classList.toggle('active', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
  const overlay = $('#release-pdf-draw');
  if (overlay) {
    overlay.classList.toggle('erasing', pdf.tool === 'eraser');
    overlay.style.pointerEvents = pdf.tool === 'turn' ? 'none' : '';
  }
  const sheet = $('#release-pdf-sheet');
  if (sheet) {
    sheet.classList.toggle('can-turn', pdf.tool === 'turn');
    sheet.classList.toggle('can-draw', pdf.tool !== 'turn');
  }
}

function setPdfTool(tool) {
  const pdf = state.releasePdf;
  if (!pdf) return;
  pdf.tool = tool === 'eraser' ? 'eraser' : tool === 'pen' ? 'pen' : 'turn';
  if (pdf.tool !== 'turn' && pdf.drag) cancelPdfDrag();
  syncPdfToolUi();
}

// Clears any drag offset / transition left on the page sheet.
function resetPdfSheetStyles() {
  const sheet = $('#release-pdf-sheet');
  if (!sheet) return;
  sheet.classList.remove('dragging');
  sheet.style.transition = '';
  sheet.style.transform = '';
  sheet.style.opacity = '';
}

function cancelPdfDrag() {
  const pdf = state.releasePdf;
  const sheet = $('#release-pdf-sheet');
  if (pdf) {
    const d = pdf.drag;
    pdf.drag = null;
    if (d?.pointerId != null) {
      try { sheet?.releasePointerCapture(d.pointerId); } catch { /* ignore */ }
    }
  }
  resetPdfSheetStyles();
}

// Resolves when a slide animation ends, or after a short fallback. Background tabs
// throttle animations, which would otherwise leave anim.finished pending forever.
function waitPdfAnim(anim, fallbackMs) {
  return new Promise((resolve) => {
    let settled = false;
    const done = () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(done, fallbackMs);
    try { anim.finished.then(done, done); } catch { done(); }
  });
}

// Slide the current sheet out, render the next/previous page, then slide it in.
async function turnPdfPage(dir) {
  const pdf = state.releasePdf;
  if (!pdf?.doc || pdf.turning) return;
  const target = pdf.page + dir;
  if (target < 1 || target > pdf.total) return;
  const sheet = $('#release-pdf-sheet');
  // Skip the slide when the tab is hidden or reduced motion is requested; just swap the page.
  const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
  const canAnimate = Boolean(sheet && !document.hidden && !reduceMotion && typeof sheet.animate === 'function');
  if (!canAnimate) {
    pdf.turning = true;
    try {
      if (pdf.drag) cancelPdfDrag();
      resetPdfSheetStyles(); // drop the drag offset before swapping pages
      await renderReleasePdfPage(target);
    } finally {
      pdf.turning = false;
    }
    return;
  }
  pdf.turning = true;
  if (pdf.drag) cancelPdfDrag();
  try {
    if (sheet) {
      const cs = getComputedStyle(sheet);
      const w = sheet.getBoundingClientRect().width || 600;
      const fromTransform = cs.transform && cs.transform !== 'none' ? cs.transform : 'translateX(0px)';
      const out = sheet.animate(
        [
          { transform: fromTransform, opacity: cs.opacity || '1' },
          { transform: `translateX(${-dir * (w * 0.55 + 80)}px)`, opacity: '0.1' },
        ],
        { duration: 150, easing: 'cubic-bezier(0.5, 0, 0.9, 0.55)', fill: 'forwards' },
      );
      await waitPdfAnim(out, 230);
      sheet.style.transition = 'none';
      sheet.style.transform = '';
      sheet.style.opacity = '';
      out.cancel();
      await renderReleasePdfPage(target);
      const inn = sheet.animate(
        [
          { transform: `translateX(${dir * (w * 0.35 + 60)}px)`, opacity: '0.1' },
          { transform: 'translateX(0px)', opacity: '1' },
        ],
        { duration: 210, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' },
      );
      await waitPdfAnim(inn, 300);
      inn.cancel();
      sheet.style.transition = '';
    } else {
      await renderReleasePdfPage(target);
    }
  } finally {
    pdf.turning = false;
  }
}

// Horizontal drag / swipe on the page (Turn page tool) with edge resistance.
function attachReleaseTurnHandlers() {
  const pdf = state.releasePdf;
  const wrap = $('#release-pdf-page-wrap');
  const sheet = $('#release-pdf-sheet');
  if (!pdf || !wrap || !sheet) return;
  sheet.draggable = false;
  wrap.onpointerdown = (ev) => {
    const cur = state.releasePdf;
    if (!cur || cur !== pdf || cur.tool !== 'turn' || !cur.doc || cur.turning) return;
    if (ev.button != null && ev.button !== 0) return;
    cur.drag = { pointerId: ev.pointerId, startX: ev.clientX, startY: ev.clientY, dx: 0, shift: 0, active: false, cancelled: false };
    try { sheet.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
  };
  wrap.onpointermove = (ev) => {
    const cur = state.releasePdf;
    const d = cur?.drag;
    if (!cur || cur !== pdf || !d || d.pointerId !== ev.pointerId || d.cancelled) return;
    const dx = ev.clientX - d.startX;
    const dy = ev.clientY - d.startY;
    if (!d.active) {
      // A mostly vertical gesture is a scroll, not a page turn.
      if (Math.abs(dy) > 12 && Math.abs(dy) > Math.abs(dx)) { d.cancelled = true; return; }
      if (Math.abs(dx) < 6) return;
      d.active = true;
      sheet.classList.add('dragging');
    }
    ev.preventDefault();
    const atStart = cur.page <= 1 && dx > 0;
    const atEnd = cur.page >= cur.total && dx < 0;
    const shift = (atStart || atEnd) ? dx * 0.22 : dx;
    d.dx = dx;
    d.shift = shift;
    const w = sheet.offsetWidth || 600;
    sheet.style.transition = 'none';
    sheet.style.transform = `translateX(${shift}px)`;
    sheet.style.opacity = String(Math.max(0.45, 1 - (Math.abs(shift) / w) * 0.55));
  };
  const finish = (ev) => {
    const cur = state.releasePdf;
    const d = cur?.drag;
    if (!cur || cur !== pdf || !d) return;
    if (ev?.pointerId != null && d.pointerId !== ev.pointerId) return;
    cur.drag = null;
    try { if (ev?.pointerId != null) sheet.releasePointerCapture(ev.pointerId); } catch { /* ignore */ }
    if (!d.active) return;
    sheet.classList.remove('dragging');
    const w = sheet.offsetWidth || 600;
    const threshold = Math.max(54, w * 0.16);
    const wantNext = d.dx <= -threshold && cur.page < cur.total;
    const wantPrev = d.dx >= threshold && cur.page > 1;
    if ((wantNext || wantPrev) && !ev?.type?.includes('cancel')) {
      turnPdfPage(wantNext ? 1 : -1);
      return;
    }
    // Not far enough (or no page in that direction): spring back.
    sheet.style.transition = 'transform 180ms cubic-bezier(0.2, 0.8, 0.2, 1), opacity 180ms ease';
    sheet.style.transform = '';
    sheet.style.opacity = '';
  };
  wrap.onpointerup = finish;
  wrap.onpointercancel = finish;
}

function drawReleaseStroke(ctx, stroke, overlay) {
  const pts = stroke.points || [];
  if (!pts.length) return;
  const w = overlay.width;
  const h = overlay.height;
  ctx.save();
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.strokeStyle = stroke.color || '#E60005';
  const dprScale = overlay.width / Math.max(1, overlay.clientWidth || 1);
  ctx.lineWidth = Math.max(1.2, (stroke.width || 2.6) * dprScale);
  ctx.beginPath();
  ctx.moveTo(pts[0][0] * w, pts[0][1] * h);
  if (pts.length === 1) {
    ctx.lineTo(pts[0][0] * w + 0.1, pts[0][1] * h + 0.1);
  } else {
    for (let i = 1; i < pts.length; i += 1) ctx.lineTo(pts[i][0] * w, pts[i][1] * h);
  }
  ctx.stroke();
  ctx.restore();
}

function redrawReleaseAnnotations() {
  const pdf = state.releasePdf;
  const overlay = $('#release-pdf-draw');
  if (!pdf || !overlay) return;
  const ctx = overlay.getContext('2d');
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, overlay.width, overlay.height);
  briefingPageMarks(pdf.flight, pdf.page).forEach((stroke) => drawReleaseStroke(ctx, stroke, overlay));
}

function attachReleaseDrawHandlers() {
  const pdf = state.releasePdf;
  const overlay = $('#release-pdf-draw');
  if (!pdf || !overlay) return;
  overlay.style.touchAction = 'none';
  overlay.classList.toggle('erasing', pdf.tool === 'eraser');
  const point = (ev) => {
    const rect = overlay.getBoundingClientRect();
    return [
      Math.min(1, Math.max(0, (ev.clientX - rect.left) / (rect.width || 1))),
      Math.min(1, Math.max(0, (ev.clientY - rect.top) / (rect.height || 1))),
    ];
  };
  const eraseAt = (x, y) => {
    const strokes = briefingPageMarks(pdf.flight, pdf.page);
    let changed = false;
    for (let i = strokes.length - 1; i >= 0; i -= 1) {
      if ((strokes[i].points || []).some(([px, py]) => Math.hypot(px - x, py - y) < 0.03)) {
        strokes.splice(i, 1);
        changed = true;
      }
    }
    if (changed) {
      saveBriefingMarks();
      redrawReleaseAnnotations();
    }
  };
  overlay.onpointerdown = (ev) => {
    const current = state.releasePdf;
    if (!current || current !== pdf) return;
    if (ev.button != null && ev.button !== 0) return;
    ev.preventDefault();
    try { overlay.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
    const [x, y] = point(ev);
    if (current.tool === 'eraser') {
      overlay.dataset.erasing = '1';
      eraseAt(x, y);
      return;
    }
    const stroke = { color: current.color, width: 2.6, points: [[x, y]] };
    briefingPageMarks(pdf.flight, pdf.page).push(stroke);
    current.activeStroke = stroke;
    redrawReleaseAnnotations();
  };
  overlay.onpointermove = (ev) => {
    const current = state.releasePdf;
    if (!current || current !== pdf) return;
    if (current.tool === 'eraser') {
      if (overlay.dataset.erasing !== '1') return;
      ev.preventDefault();
      const [x, y] = point(ev);
      eraseAt(x, y);
      return;
    }
    const stroke = current.activeStroke;
    if (!stroke) return;
    ev.preventDefault();
    const [x, y] = point(ev);
    const pts = stroke.points;
    const last = pts[pts.length - 1];
    if (last && Math.hypot(x - last[0], y - last[1]) < 0.0012) return;
    pts.push([x, y]);
    // Draw just the new segment for smooth feedback; stored points are redrawn on page change.
    const ctx = overlay.getContext('2d');
    const dprScale = overlay.width / Math.max(1, overlay.clientWidth || 1);
    ctx.save();
    ctx.strokeStyle = stroke.color || '#E60005';
    ctx.lineWidth = Math.max(1.2, (stroke.width || 2.6) * dprScale);
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    ctx.moveTo(last[0] * overlay.width, last[1] * overlay.height);
    ctx.lineTo(x * overlay.width, y * overlay.height);
    ctx.stroke();
    ctx.restore();
  };
  const endStroke = (ev) => {
    const current = state.releasePdf;
    if (!current || current !== pdf) return;
    if (pdf.activeStroke) {
      pdf.activeStroke = null;
      saveBriefingMarks();
    }
    delete overlay.dataset.erasing;
    try { if (ev?.pointerId != null) overlay.releasePointerCapture(ev.pointerId); } catch { /* ignore */ }
  };
  overlay.onpointerup = endStroke;
  overlay.onpointercancel = endStroke;
  overlay.onpointerleave = (ev) => {
    if (ev && ev.buttons === 0) endStroke(ev);
  };
}

/* ---------- flight release sign-off: PIC name is mandatory and must match the pilot ---------- */

function releasePicName() {
  return String(state.meta?.auth?.user?.display_name || state.meta?.pilot_name || '').trim();
}

function normalizePicName(value) {
  return String(value || '').replace(/\s+/g, ' ').trim();
}

/* ---------- release signature pad: sign first (draw or paste), then type your name ---------- */

let sigPad = null; // { canvas, ctx, hasInk, drawing, lastX, lastY }

function signaturePadHasInk() {
  return Boolean(sigPad && sigPad.hasInk);
}

function signaturePadClear(silent = false) {
  if (!sigPad) return;
  sigPad.ctx.clearRect(0, 0, sigPad.canvas.width, sigPad.canvas.height);
  sigPad.hasInk = false;
  sigPad.drawing = false;
  $('#sig-placeholder')?.classList.remove('hidden');
  if (!silent) updateReleaseSubmitState();
}

function signaturePadDrawImage(dataUrl, silent = false) {
  if (!sigPad) return;
  const canvas = sigPad.canvas;
  const img = new Image();
  img.onload = () => {
    if (!sigPad || sigPad.canvas !== canvas) return;
    const ctx = sigPad.ctx;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const maxW = canvas.width * 0.92;
    const maxH = canvas.height * 0.88;
    const scale = Math.min(maxW / img.width, maxH / img.height, 1);
    const w = Math.max(1, img.width * scale);
    const h = Math.max(1, img.height * scale);
    ctx.drawImage(img, (canvas.width - w) / 2, (canvas.height - h) / 2, w, h);
    sigPad.hasInk = true;
    $('#sig-placeholder')?.classList.add('hidden');
    if (!silent) updateReleaseSubmitState();
  };
  img.onerror = () => {
    if (!silent) toast('Could not read that image as a signature — try a PNG or JPEG.');
  };
  img.src = dataUrl;
}

function signaturePadDataUrl() {
  if (!sigPad || !sigPad.hasInk) return '';
  return sigPad.canvas.toDataURL('image/png');
}

function signaturePadInit(f) {
  const canvas = $('#sig-canvas');
  if (!canvas) {
    sigPad = null;
    return;
  }
  const ctx = canvas.getContext('2d');
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.strokeStyle = '#111111';
  ctx.fillStyle = '#111111';
  ctx.lineWidth = 2.6;
  sigPad = { canvas, ctx, hasInk: Boolean(f?.released && f?.release_signature), drawing: false, lastX: 0, lastY: 0 };
  const pos = (ev) => {
    const rect = canvas.getBoundingClientRect();
    return [
      (ev.clientX - rect.left) * (canvas.width / Math.max(1, rect.width)),
      (ev.clientY - rect.top) * (canvas.height / Math.max(1, rect.height)),
    ];
  };
  const start = (ev) => {
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    ev.preventDefault();
    sigPad.drawing = true;
    [sigPad.lastX, sigPad.lastY] = pos(ev);
    ctx.beginPath();
    ctx.arc(sigPad.lastX, sigPad.lastY, ctx.lineWidth / 2, 0, Math.PI * 2);
    ctx.fill();
    try { canvas.setPointerCapture(ev.pointerId); } catch { /* not capturable */ }
    sigPad.hasInk = true;
    $('#sig-placeholder')?.classList.add('hidden');
    updateReleaseSubmitState();
  };
  const move = (ev) => {
    if (!sigPad?.drawing) return;
    ev.preventDefault();
    const [x, y] = pos(ev);
    ctx.beginPath();
    ctx.moveTo(sigPad.lastX, sigPad.lastY);
    ctx.lineTo(x, y);
    ctx.stroke();
    sigPad.lastX = x;
    sigPad.lastY = y;
  };
  const end = (ev) => {
    if (!sigPad?.drawing) return;
    sigPad.drawing = false;
    try { canvas.releasePointerCapture(ev.pointerId); } catch { /* not captured */ }
    updateReleaseSubmitState();
  };
  canvas.addEventListener('pointerdown', start);
  canvas.addEventListener('pointermove', move);
  canvas.addEventListener('pointerup', end);
  canvas.addEventListener('pointercancel', end);
  // A signature on file for an already-released flight is loaded as the starting ink.
  if (f?.released && f?.release_signature) {
    signaturePadDrawImage(f.release_signature, true);
  } else if (sigPad.hasInk) {
    sigPad.hasInk = false;
  }
}

function signaturePadHandlePaste(ev) {
  const items = ev.clipboardData?.items || [];
  for (const item of items) {
    if (item.kind === 'file' && /^image\//.test(item.type)) {
      const file = item.getAsFile();
      if (!file) continue;
      ev.preventDefault();
      const reader = new FileReader();
      reader.onload = () => signaturePadDrawImage(String(reader.result || ''));
      reader.readAsDataURL(file);
      return;
    }
  }
}

async function signaturePadPasteFromClipboard() {
  try {
    if (!navigator.clipboard?.read) {
      toast('Press Ctrl+V on the signature box to paste a signature image.', 'ok');
      return;
    }
    const items = await navigator.clipboard.read();
    for (const item of items) {
      const type = item.types.find((t) => /^image\/(png|jpeg|webp)$/.test(t));
      if (!type) continue;
      const blob = await item.getType(type);
      const reader = new FileReader();
      reader.onload = () => signaturePadDrawImage(String(reader.result || ''));
      reader.readAsDataURL(blob);
      return;
    }
    toast('No image on the clipboard — copy a signature image first, or draw it above.');
  } catch {
    toast('Clipboard image access was blocked — press Ctrl+V on the signature box to paste.', 'ok');
  }
}

function releaseFormState() {
  const input = $('#release-signature');
  const name = normalizePicName(input?.value);
  const pic = normalizePicName(releasePicName());
  const signed = signaturePadHasInk();
  const hasName = name.length >= 2;
  const matches = !pic || name.toLowerCase() === pic.toLowerCase();
  const confirmed = Boolean($('#release-confirm')?.checked);
  return { pic, name, signed, hasName, matches, confirmed, valid: signed && hasName && matches && confirmed };
}

// Order: 1) sign (draw or paste), 2) type your name (enabled once signed), 3) tick the review box.
function updateReleaseSubmitState() {
  const btn = $('#release-submit');
  if (!btn) return; // read-only OFP mode has no signing form
  const st = releaseFormState();
  const status = $('#release-status');
  const input = $('#release-signature');
  if (input) {
    input.disabled = !st.signed;
    input.placeholder = st.signed ? 'Enter your full name' : 'Sign above first, then enter your full name';
  }
  const mismatch = st.signed && st.hasName && !st.matches;
  input?.classList.toggle('is-invalid', mismatch);
  $('#sig-pad')?.classList.toggle('is-signed', st.signed);
  if (status && !btn.dataset.busy) {
    status.classList.remove('error', 'ok');
    if (!st.signed) {
      status.textContent = 'Please sign first — draw your signature in the box above or paste a signature image (Ctrl+V).';
    } else if (mismatch) {
      status.textContent = `Please enter your name exactly as it appears on your pilot profile (${st.pic}).`;
      status.classList.add('error');
    } else if (!st.hasName) {
      status.textContent = st.pic
        ? `Signature captured — now enter your name as Pilot-in-Command: ${st.pic}.`
        : 'Signature captured — now enter your name as Pilot-in-Command.';
    } else if (!st.confirmed) {
      status.textContent = 'Please tick the confirmation box to enable signing.';
    } else {
      status.textContent = 'Ready to sign the release.';
      status.classList.add('ok');
    }
  }
  btn.disabled = Boolean(btn.dataset.busy) || !st.valid;
}

async function submitReleaseForm(ev) {
  ev.preventDefault();
  if (state.releaseMode === 'ofp') return; // the read-only OFP viewer never signs.
  const form = ev.currentTarget;
  const fid = Number(form.dataset.flightId || state.releaseId);
  const status = $('#release-status');
  const st = releaseFormState();
  const fail = (msg, focusSel) => {
    if (status) {
      status.classList.remove('ok');
      status.classList.add('error');
      status.textContent = msg;
    }
    $(focusSel)?.focus();
  };
  if (!st.signed) {
    fail('Please sign first — draw your signature in the box or paste a signature image (Ctrl+V).', '#sig-pad');
    return;
  }
  if (!st.hasName) {
    fail('Please enter your name as Pilot-in-Command after signing.', '#release-signature');
    return;
  }
  if (!st.matches) {
    fail(`Please enter your name exactly as it appears on your pilot profile (${st.pic}).`, '#release-signature');
    return;
  }
  if (!st.confirmed) {
    fail('Please tick the confirmation box to confirm you have reviewed the OFP before signing.', '#release-confirm');
    return;
  }
  const btn = $('#release-submit');
  if (btn) {
    btn.dataset.busy = '1';
    btn.disabled = true;
  }
  if (status) {
    status.classList.remove('error', 'ok');
    status.textContent = 'Signing flight release…';
  }
  try {
    const data = await api(`/api/flights/${fid}/release`, {
      method: 'POST',
      body: JSON.stringify({ signature: st.name, signature_image: signaturePadDataUrl() }),
    });
    const flight = data.flight || {};
    closeReleaseModal();
    await loadFlights();
    toast(`${flight.flight_number || 'Flight'} released — signed by PIC ${flight.released_by || st.name}`, 'ok');
    if (data.cloud_error) toast(`Cloud sync: ${data.cloud_error}`);
  } catch (e) {
    if (btn) delete btn.dataset.busy;
    updateReleaseSubmitState();
    if (status) {
      status.classList.remove('ok');
      status.classList.add('error');
      status.textContent = e.message;
    }
  }
}

async function voidRelease(flightId) {
  const f = findFlight(flightId);
  if (!f) return;
  if (!isMyFlight(f)) {
    toast('Only the pilot flying this flight can void its release.');
    return;
  }
  const ok = window.confirm(
    `Void the flight release for ${f.flight_number}? It will need to be reviewed and signed again.`,
  );
  if (!ok) return;
  try {
    const data = await api(`/api/flights/${flightId}/release`, { method: 'DELETE' });
    await loadFlights();
    toast(`${f.flight_number} release voided — sign again before off-blocks`);
    if (data.cloud_error) toast(`Cloud sync: ${data.cloud_error}`);
  } catch (e) {
    toast(e.message);
  }
}

function renderGatesSection(f, editable = isMyFlight(f)) {
  const g = f.gates || {};
  const dep = g.departure || '';
  const arr = g.arrival || '';
  const orig = f.origin.iata || f.origin.icao;
  const dest = f.dest.iata || f.dest.icao;
  const gsxGate = gsxGateForFlight(f);
  return `
    <section class="fcard gates-box" data-card="gates">
      <header class="fcard-head">
        <h4>Gates</h4>
        <span class="fcard-meta gate-summary">${esc(orig)} <b>${esc(dep || 'N/A')}</b> <i>→</i> ${esc(dest)} <b>${esc(arr || 'N/A')}</b></span>
      </header>
      ${gsxGate ? `<div class="gate-gsx-note" title="${esc(gsxGate.raw || '')}">GSX selected gate at ${esc(gsxGate.airport)}: <b class="mono">${esc(gsxGate.gate)}</b> <span>(${gsxGate.side === 'departure' ? 'departure' : 'arrival'} gate)</span></div>` : ''}
      ${editable ? `
      <div class="gates-body">
        <form class="gates-form" id="gates-form" data-flight-id="${f.id}" autocomplete="off">
          <label class="gate-field"><span>Departure gate / stand · ${esc(orig)}</span>
            <input name="dep_gate" type="text" maxlength="12" spellcheck="false" placeholder="e.g. A48" value="${esc(dep)}" />
          </label>
          <label class="gate-field"><span>Arrival gate / stand · ${esc(dest)}</span>
            <input name="arr_gate" type="text" maxlength="12" spellcheck="false" placeholder="e.g. B12" value="${esc(arr)}" />
          </label>
          <div class="gates-actions">
            <button type="submit" class="btn small primary" data-gates-save>Save gates</button>
          </div>
        </form>
        <div id="gates-status" class="release-status small" aria-live="polite"></div>
      </div>` : `
      <div class="gates-body gates-readonly">
        <div class="gate-ro"><span>Departure gate / stand · ${esc(orig)}</span><strong class="mono">${esc(dep || 'N/A')}</strong></div>
        <div class="gate-ro"><span>Arrival gate / stand · ${esc(dest)}</span><strong class="mono">${esc(arr || 'N/A')}</strong></div>
        <div class="muted small gates-ro-note">Gates are entered by the pilot flying this flight — others see them here.</div>
      </div>`}
    </section>`;
}

async function saveFlightGates(ev) {
  ev.preventDefault();
  const form = ev.target?.elements ? ev.target : $('#gates-form');
  if (!form?.elements) return;
  const fid = Number(form.dataset.flightId || state.selectedId);
  const gateFlight = findFlight(fid);
  if (gateFlight && !isMyFlight(gateFlight)) {
    toast('Only the pilot flying this flight can edit its gates.');
    return;
  }
  const dep = String(form.elements.dep_gate.value || '').trim();
  const arr = String(form.elements.arr_gate.value || '').trim();
  const status = $('#gates-status');
  const btn = form.querySelector('[data-gates-save]');
  if (btn) btn.disabled = true;
  state.mfHoldUntil = Date.now() + 5000;
  try {
    const data = await api(`/api/flights/${fid}`, {
      method: 'PATCH',
      body: JSON.stringify({ dep_gate: dep, arr_gate: arr }),
    });
    // A manual gate correction overrides the current GSX default readout; it stays until
    // GSX selects a different stand (persisted across restarts).
    if (gateFlight) {
      const gsxInfo = gsxGateForFlight(gateFlight);
      if (gsxInfo) markGsxGateApplied(`${gateFlight.id}:${gsxInfo.side}`, `${gsxInfo.airport}:${gsxInfo.gate.toUpperCase()}`);
    }
    await loadFlights();
    state.mfHoldUntil = 0;
    if (state.activeTab === 'myflight') {
      const host = $('#myflight-page');
      if (host) host.dataset.rendered = '0';
      renderMyFlightPage();
    }
    const st = $('#gates-status');
    if (st) {
      st.classList.remove('error');
      st.classList.add('ok');
      st.textContent = 'Gates saved.';
    }
    toast(`${data.flight?.flight_number || 'Flight'} gates saved`, 'ok');
    if (data.cloud_error) toast(`Cloud sync: ${data.cloud_error}`);
  } catch (e) {
    const st = $('#gates-status');
    if (st) {
      st.classList.remove('ok');
      st.classList.add('error');
      st.textContent = e.message;
    }
  } finally {
    state.mfHoldUntil = 0;
    const again = $('#gates-form [data-gates-save]');
    if (again) again.disabled = false;
  }
}

/* ---------- actual flight phase: On stand -> Pushback -> Taxi -> Takeoff -> Airborne ->
   Landing -> Taxi -> At stand ---------- */

const FLIGHT_PHASES = [
  ['on_stand', 'ON STAND'],
  ['pushback', 'PUSHBACK'],
  ['taxi_out', 'TAXI'],
  ['takeoff', 'TAKEOFF'],
  ['climbing', 'CLIMBING'],
  ['cruise', 'CRUISE'],
  ['descent', 'DESCENT'],
  ['approach', 'APPROACH'],
  ['landing', 'LANDED'],
  ['taxi_in', 'TAXI'],
  ['at_stand', 'AT STAND'],
];
const TAKEOFF_PHASE_MS = 45 * 1000;     // initial lift-off window after ATOT
const LANDING_ROLLOUT_MS = 2 * 60000;   // Landing stays until the aircraft slows / taxies in

// GSX's headline folded into the phase words we need (pushback / taxi / air / landing /
// blocks / stand). Only a live GSX answer counts.
function gsxPhaseKind() {
  const g = state.gsx;
  if (!g || !g.available) return '';
  const p = String(g.phase || '').trim().toLowerCase();
  if (!p) return '';
  if (p === 'pushback' || p === 'push-back') return 'pushback';
  if (p === 'taxiing' || p === 'taxi') return 'taxi';
  if (p === 'airborne' || p === 'departing' || p === 'cruising') return 'air';
  if (p === 'landing') return 'landing';
  if (p === 'on blocks') return 'blocks';
  if (['on stand', 'boarding', 'deboarding', 'refueling', 'catering', 'cleaning', 'lavatory',
       'water', 'de-icing', 'services completed', 'gsx ready', 'gpu', 'jetway', 'stairs'].includes(p)) return 'stand';
  return '';
}

function gsxDisplayPhase(phase) {
  const raw = String(phase || '').trim();
  if (!raw) return '';
  const lower = raw.toLowerCase();
  if (lower === 'services completed' || lower === 'gsx ready') return 'Pre-boarding';
  return raw;
}

// GSX's live ground phase word for the current flight (e.g. BOARDING while boarding).
// Only applies to the active/next flight shown on My flight, never to unrelated flights.
function gsxGroundPhaseLabelFor(f) {
  if (!f || f.status === 'completed' || f.status === 'cancelled') return '';
  const g = state.gsx;
  if (!g || !g.available || !g.running) return '';
  const phase = String(g.phase || '').trim();
  if (!phase) return '';
  if (gsxPhaseKind() !== 'stand') return '';
  const mine = pickMyFlight();
  const current = f.status === 'live' || (mine && Number(mine.id) === Number(f.id));
  if (!current) return '';
  if (flightPhaseFor(f) !== 'on_stand') return '';
  return gsxDisplayPhase(phase).toUpperCase();
}

// True while GSX is actively deboarding THIS pilot's flight at its destination stand.
function gsxDeboardingLabelFor(f) {
  if (!f || f.status === 'completed' || f.status === 'cancelled') return '';
  const g = state.gsx;
  if (!g || !g.available || !g.running) return '';
  if (typeof isMyFlight === 'function' && !isMyFlight(f)) return '';
  const ap = String(g.airport?.icao || '').trim().toUpperCase();
  const dest = String(f.dest?.icao || '').trim().toUpperCase();
  if (ap && dest && ap !== dest) return '';
  const phase = String(g.phase || '').trim();
  if (/deboard/i.test(phase)) return 'DEBOARDING';
  const services = Array.isArray(g.services) ? g.services : [];
  const deb = services.find((s) => String(s && s.id || '') === 'Deboarding');
  const st = String(deb && deb.state || '').toLowerCase();
  if (deb && (deb.active || ['requested', 'in progress', 'completing'].includes(st))) return 'DEBOARDING';
  return '';
}

/* ---------- departure-card operational statuses (SWISS ground sequence) ----------
   Time-based go to gate -> GSX refueling / ground services -> SWISS boarding
   groups ordered by boarding time remaining -> last call -> gate closed.
   Everything disappears once the aircraft has left the blocks. */
const SWISS_BOARDING_STAGES = {
  continental: ['Pre-boarding', 'Group 1', 'Group 2', 'Group 3', 'Group 4', 'Group 5'],
  intercontinental: ['Pre-boarding', 'Group 1', 'Group 2', 'Group 3', 'Group 4', 'Group 5', 'Group 6'],
};
const DEPARTURE_OPS_SERVICE_PRIORITY = ['Refueling', 'DeIce', 'Catering', 'Cleaning', 'Lavatory', 'Water', 'GPU'];
const DEPARTURE_OPS_SERVICE_META = {
  Refueling: ['REFUELING', 'Refueling'],
  DeIce: ['DE-ICING', 'De-icing'],
  Catering: ['CATERING', 'Catering'],
  Cleaning: ['CLEANING', 'Cleaning'],
  Lavatory: ['LAVATORY', 'Lavatory'],
  Water: ['WATER', 'Water'],
  GPU: ['GPU', 'GPU'],
};
const DEPARTURE_OPS_PHASE_SERVICE = {
  refueling: 'Refueling', 'de-icing': 'DeIce', deicing: 'DeIce', catering: 'Catering',
  cleaning: 'Cleaning', lavatory: 'Lavatory', water: 'Water', gpu: 'GPU',
  jetway: '__services__', stairs: '__services__',
};
const DEPARTURE_OPS_LEFT_PHASES = new Set([
  'pushback', 'push-back', 'taxiing', 'taxi', 'airborne', 'departing', 'cruising',
  'landing', 'on blocks', 'in_block', 'landed',
]);

function departureOpsMilestoneMin(f, code, fallback) {
  const item = (f && Array.isArray(f.milestones) ? f.milestones : [])
    .find((m) => m && String(m.code || '').toUpperCase() === code);
  const value = item ? Number(item.offset_min) : NaN;
  return Number.isFinite(value) ? value : fallback;
}

function departureOpsIntercontinental(f) {
  const ac = (f && f.aircraft) || {};
  if (['heavy', 'widebody', 'super'].includes(String(ac.category || '').toLowerCase())) return true;
  const type = String(ac.type_icao || ac.type_name || '').toUpperCase();
  if (/^(A33|A34|A35|A38|B74|B76|B77|B78)/.test(type)) return true;
  return Number(f && f.block_min) >= 300;
}

function departureOpsServiceStatusFor(f) {
  const g = state.gsx;
  if (!g || !g.available || g.running === false) return null;
  if (typeof gsxKindForFlight === 'function' && gsxKindForFlight(f) !== 'stand') return null;
  const phase = String(g.phase || '').trim().toLowerCase();
  if (DEPARTURE_OPS_LEFT_PHASES.has(phase)) return null;
  const activeIds = new Set();
  for (const s of (Array.isArray(g.services) ? g.services : [])) {
    if (!s) continue;
    const st = String(s.state || '').trim().toLowerCase();
    const active = Boolean(s.active) || st === 'requested' || st === 'in progress' || st === 'completing';
    if (!active) continue;
    if (s.id && DEPARTURE_OPS_SERVICE_META[String(s.id)]) activeIds.add(String(s.id));
    const name = String(s.name || '');
    if (name && DEPARTURE_OPS_SERVICE_META[name]) activeIds.add(name);
  }
  let picked = DEPARTURE_OPS_SERVICE_PRIORITY.find((id) => activeIds.has(id)) || null;
  if (!picked && activeIds.size) {
    return { kind: 'ops_services', key: 'services', caption: 'GSX', label: 'GROUND SERVICES', service: 'Ground services' };
  }
  if (!picked) {
    picked = DEPARTURE_OPS_PHASE_SERVICE[phase] || null;
    if (!picked) return null;
    if (picked === '__services__') {
      return { kind: 'ops_services', key: 'services', caption: 'GSX', label: 'GROUND SERVICES', service: 'Ground services' };
    }
  }
  const meta = DEPARTURE_OPS_SERVICE_META[picked] || ['GROUND SERVICES', 'Ground services'];
  return {
    kind: picked === 'Refueling' ? 'ops_refuel' : 'ops_services',
    key: picked.toLowerCase(),
    caption: 'GSX',
    label: meta[0],
    service: meta[1],
  };
}

function departureOpsStatusFor(f, nowMs = Date.now()) {
  if (!f || f.status === 'completed' || f.status === 'cancelled' || f.status === 'diverted') return null;
  const t = f.track || {};
  if (t.out_utc || t.off_utc || t.on_utc || t.in_utc) return null;
  const trackStatus = String(t.status || '').trim().toLowerCase();
  if (DEPARTURE_OPS_LEFT_PHASES.has(trackStatus)) return null;
  const g = state.gsx;
  const gsxPhase = g && g.available ? String(g.phase || '').trim().toLowerCase() : '';
  if (DEPARTURE_OPS_LEFT_PHASES.has(gsxPhase)) return null;
  const etdMs = Date.parse(f.etd_utc || '');
  if (!Number.isFinite(etdMs)) return null;
  const ofpOff = departureOpsMilestoneMin(f, 'OFP', -60);
  const boardOff = departureOpsMilestoneMin(f, 'BOARD', -35);
  const closeOff = departureOpsMilestoneMin(f, 'CLOSE', -10);
  const goToGateMs = etdMs + ofpOff * 60000;
  const boardingStart = etdMs + boardOff * 60000;
  let gateClose = etdMs + closeOff * 60000;
  if (gateClose <= boardingStart) gateClose = boardingStart + 60000;
  const lastCallStart = Math.max(boardingStart + 60000, gateClose - 3 * 60000);
  const stages = SWISS_BOARDING_STAGES[departureOpsIntercontinental(f) ? 'intercontinental' : 'continental'];
  if (nowMs < goToGateMs) return null;
  if (nowMs < boardingStart) {
    const service = departureOpsServiceStatusFor(f);
    if (service) return service;
    if (gsxPhase.includes('boarding')) {
      return {
        kind: 'ops_boarding', key: 'boarding', caption: 'BOARDING',
        label: stages[0].toUpperCase(), stage: 0, group: stages[0],
      };
    }
    return { kind: 'ops_gate', key: 'go_to_gate', caption: 'STATUS', label: 'GO TO GATE' };
  }
  if (nowMs < lastCallStart) {
    const span = Math.max(1, lastCallStart - boardingStart);
    const frac = Math.max(0, Math.min(0.999999, (nowMs - boardingStart) / span));
    const idx = Math.min(stages.length - 1, Math.floor(frac * stages.length));
    return {
      kind: 'ops_boarding', key: 'boarding', caption: 'BOARDING',
      label: stages[idx].toUpperCase(), stage: idx, group: stages[idx],
    };
  }
  if (nowMs < gateClose) {
    return { kind: 'ops_lastcall', key: 'last_call', caption: 'BOARDING', label: 'LAST CALL' };
  }
  return { kind: 'ops_gateclosed', key: 'gate_closed', caption: 'STATUS', label: 'GATE CLOSED' };
}

function offBlocksCountdownHtml(f, nowMs) {
  const etdMs = Date.parse((f && f.etd_utc) || '');
  if (!Number.isFinite(etdMs)) return '';
  const diff = etdMs - nowMs;
  const late = diff < 0;
  const orig = (f.origin && (f.origin.iata || f.origin.icao)) || '';
  const etdTxt = showTime(f.etd_utc, (f.origin && f.origin.tz) || 'UTC');
  return `${late ? 'Departure overdue' : 'Departure in'} <b class="mono">${esc(fmtDur(Math.abs(diff)))}</b> · ETD ${esc(etdTxt)}${orig ? ` ${esc(orig)}` : ''}`;
}

/* ---------- GSX live ground services for the turnaround cards ---------- */

const GSX_SERVICE_NAMES = {
  Boarding: 'Boarding', Deboarding: 'Deboarding', Catering: 'Catering', Refueling: 'Refueling',
  Cleaning: 'Cleaning', Lavatory: 'Lavatory', Water: 'Water', GPU: 'GPU', DeIce: 'De-icing',
  Departure: 'Pushback', OperateJetways: 'Jetway', OperateStairs: 'Stairs',
};

// GSX is live on the ground (stand / pushback / taxi) -> use its service states in the
// turnaround cards instead of only the static planning rules.
function gsxGroundStatus() {
  const g = state.gsx;
  if (!g || !g.available || !g.running) return null;
  const kind = gsxPhaseKind();
  if (!['stand', 'pushback', 'taxi', 'blocks'].includes(kind)) return null;
  const services = Array.isArray(g.services) ? g.services : [];
  const byId = {};
  services.forEach((s) => {
    const id = String(s && s.id || '');
    if (id) byId[id] = s;
  });
  return { g, services, byId };
}

function gsxServiceName(s) {
  return GSX_SERVICE_NAMES[String(s && s.id || '')] || s.name || String(s && s.id || 'GSX');
}

function gsxStateBadgeClass(s) {
  const state = String(s && s.state || '').toLowerCase();
  if (state.includes('complete')) return 'green';
  if (state === 'requested') return 'blue';
  return 'orange';
}

function gsxServiceTagHtml(s) {
  const name = gsxServiceName(s);
  const sub = s.progress || s.state_text || '';
  const tip = ['GSX', s.operator, s.state, sub].filter(Boolean).join(' · ');
  return `<span class="badge ${gsxStateBadgeClass(s)} gsx-live-tag" title="${esc(tip)}">${esc(name)} · ${esc(s.state)}</span>`;
}

function gsxServiceIdsForPlanName(name) {
  const n = String(name || '').toLowerCase();
  const ids = [];
  if (/cater/.test(n)) ids.push('Catering');
  if (/refuel|fuel/.test(n)) ids.push('Refueling');
  if (/de-?ic/.test(n)) ids.push('DeIce');
  if (/lav/.test(n)) ids.push('Lavatory');
  if (/water/.test(n)) ids.push('Water');
  if (/clean|tidy/.test(n)) ids.push('Cleaning');
  if (/deboard|board/.test(n)) ids.push('Deboarding', 'Boarding');
  if (/push/.test(n)) ids.push('Departure');
  if (/jetway/.test(n)) ids.push('OperateJetways');
  if (/stair/.test(n)) ids.push('OperateStairs');
  if (/gpu|power/.test(n)) ids.push('GPU');
  return ids;
}

// Turnaround service tags: planned rule badges, with any service GSX is handling
// (Catering, Refueling, Cleaning, Lavatory, Water, ...) replaced by its live GSX state.
function turnaroundPlanTags(f, forcedPlan = null) {
  const plan = forcedPlan || f.departure_briefing?.turnaround_plan || f.arrival_briefing?.turnaround_plan || null;
  if (!plan) return { html: '', gsxNote: '' };
  const gsx = gsxGroundStatus();
  const byId = gsx?.byId || {};
  const used = new Set();
  const pick = (id, fallbackHtml) => {
    const s = byId[id];
    if (s) { used.add(id); return gsxServiceTagHtml(s); }
    return fallbackHtml;
  };
  const plannedBaggage = `<span class="badge dim" title="${esc(plan.baggage.detail)}">${esc(plan.baggage.method === 'ULD' ? 'ULD cargo' : 'Bulk hold')}</span>`;
  const tags = [
    pick('Catering', `<span class="badge dim" title="${esc(plan.catering.detail)}">${esc(plan.catering.badge)}</span>`),
    pick('Cleaning', `<span class="badge dim" title="${esc(plan.cleaning.detail)}">${esc(plan.cleaning.label)}</span>`),
    pick('Lavatory', `<span class="badge dim" title="${esc(plan.lavatory.detail)}">${esc(plan.lavatory.badge)}</span>`),
    pick('Water', `<span class="badge dim" title="${esc(plan.potable_water.detail)}">${esc(plan.potable_water.badge)}</span>`),
    pick('Refueling', `<span class="badge dim" title="${esc(plan.fuel.detail)}">${esc(plan.fuel.badge)}</span>`),
    plannedBaggage,
  ];
  if (gsx) {
    gsx.services.forEach((s) => {
      const id = String(s && s.id || '');
      if (id && !used.has(id)) { used.add(id); tags.push(gsxServiceTagHtml(s)); }
    });
  }
  let gsxNote = '';
  if (gsx) {
    const ops = gsx.g.operators && typeof gsx.g.operators === 'object' ? gsx.g.operators : {};
    const bits = [];
    if (gsx.g.phase) bits.push(gsx.g.phase);
    if (ops.handling) bits.push(`Handling ${ops.handling}`);
    if (ops.fuel) bits.push(`Fuel ${ops.fuel}`);
    if (!gsx.services.length) bits.push('no services in play');
    gsxNote = `<div class="gt-gsx-note muted small">Ground services from GSX${bits.length ? ` · ${esc(bits.join(' · '))}` : ''}</div>`;
  }
  return { html: `<div class="ops-tags">${tags.join('')}</div>`, gsxNote };
}


// Actual phase of the flight. The tracker actuals (AOBT/ATOT/ALDT/AIBT) and live status
// drive it; GSX's phase is what tells Pushback from plain Taxi, Taxi-in from Landing and
// At stand once the aircraft is parked. Time-only windows cover Takeoff (the first minutes
// after ATOT) and, without GSX, the Landing rollout right after ALDT.
// Live flight phase from tracker telemetry: ground speed > 50 kt on the ground is TAKEOFF,
// vertical speed / altitude / destination distance drive CLIMBING, CRUISE, DESCENT,
// APPROACH and LANDING. Falls back to GSX / actual times when telemetry is missing.
function flightPhase({ status, trackStatus, outMs, offMs, onMs, inMs, nowMs, gsxKind, pos, flight }) {
  const g = gsxKind || '';
  const track = String(trackStatus || '').toLowerCase();
  const p = pos || {};
  const num = (v) => (v === null || v === undefined || v === '' ? NaN : Number(v));
  const gs = num(p.gs_kt != null ? p.gs_kt : p.ground_speed_kt);
  const vs = num(p.vs_fpm != null ? p.vs_fpm : p.vertical_speed_fpm);
  const alt = num(p.alt_ft != null ? p.alt_ft : p.altitude_ft);
  const lat = num(p.lat), lon = num(p.lon);
  const ogRaw = p.on_ground;
  const onGroundKnown = ogRaw === true || ogRaw === false || ogRaw === 0 || ogRaw === 1 || ogRaw === '0' || ogRaw === '1';
  const onGround = ogRaw === true || ogRaw === 1 || ogRaw === '1' || ogRaw === 'true';
  const landedCue = Number.isFinite(onMs) || track === 'landed' || g === 'landing' || g === 'blocks';
  const airCue = Number.isFinite(offMs) || track === 'airborne' || landedCue || g === 'air'
    || (onGroundKnown && !onGround);

  if (status === 'completed' || Number.isFinite(inMs) || track === 'in_block') return 'at_stand';
  // On the ground without an airborne cue yet: rolling above 50 kt = TAKEOFF.
  if (onGround && !landedCue) {
    if (Number.isFinite(gs) && gs > 45) return 'takeoff';
  }
  // Landing roll / after landing: Landing -> Taxi in -> At stand.
  if (landedCue || (onGround && airCue)) {
    if (g === 'taxi') return 'taxi_in';
    if (g === 'stand' || g === 'blocks') return 'at_stand';
    if (Number.isFinite(onMs) && nowMs - onMs < LANDING_ROLLOUT_MS) {
      if (Number.isFinite(gs) && gs <= 30) return 'taxi_in';
      return 'landing';
    }
    if (track === 'landed' && !(Number.isFinite(gs) && gs <= 30)) return 'landing';
    if (onGround && Number.isFinite(gs) && gs > 50 && !Number.isFinite(onMs)) return 'landing';
    return 'taxi_in';
  }
  if (airCue) {
    // Initial lift-off right after ATOT reads as Takeoff, then Climbing once established.
    if (Number.isFinite(offMs) && nowMs - offMs < TAKEOFF_PHASE_MS) {
      if (!(Number.isFinite(vs) && vs <= 0)) return 'takeoff';
    }
    let agl = NaN;
    let distNm = NaN;
    const destElev = Number(flight?.arrival_briefing?.airport?.elevation_ft);
    if (Number.isFinite(alt)) agl = Number.isFinite(destElev) ? alt - destElev : alt;
    const dLat = Number(flight?.dest?.lat), dLon = Number(flight?.dest?.lon);
    if (Number.isFinite(lat) && Number.isFinite(lon) && Number.isFinite(dLat) && Number.isFinite(dLon)) {
      distNm = liveMapDistanceNm(lat, lon, dLat, dLon);
    }
    const lowNear = (Number.isFinite(agl) && agl <= 6000
        && (!Number.isFinite(distNm) || distNm <= 35))
      || (Number.isFinite(distNm) && distNm <= 15
        && (!Number.isFinite(agl) || agl <= 12000));
    const stageNow = String(flight?.forecast?.stage || '').toUpperCase();
    const todPassedNow = Boolean(flight?.forecast?.todPassed);
    const under10k = Number.isFinite(alt) ? alt < 10000
      : (Number.isFinite(agl) && agl < 10000);
    // Touchdown / rollout: slowing below 100 kt close to the destination is LANDED.
    if (Number.isFinite(gs) && gs <= 100 && (onGround || lowNear
      || (Number.isFinite(agl) && agl <= 1500)
      || (Number.isFinite(distNm) && distNm <= 10))) {
      return 'landing';
    }
    // Phase changes only follow a sustained altitude trend (backend track_snapshot
    // window over ~45 s), never a single instantaneous V/S sample. A stable cruise
    // level stays CRUISE; DESCENT only once a stable descent has been recorded.
    const trend = String(flight?.track?.trend || '').toLowerCase();
    const sustainedClimb = trend === 'climb'
      || (!trend && Number.isFinite(vs) && vs > 500);
    const sustainedDescent = trend === 'descent';
    if (sustainedDescent) return under10k ? 'approach' : 'descent';
    // Published cruise altitude (OFP, else flight level). Above ~11,000 ft with no
    // published level counts as cruise terrain; reaching the level captures CRUISE
    // even while the V/S settles from the final climb.
    let cruiseAltFt = Number(flight?.ofp_plan?.briefing?.cruise_alt_ft);
    const flMatch = /^FL\s*(\d{1,3})$/i.exec(String(flight?.flight_level || '').trim());
    if (flMatch && Number.isFinite(Number(flMatch[1]))) cruiseAltFt = Number(flMatch[1]) * 100;
    const hasCruiseAlt = Number.isFinite(cruiseAltFt) && cruiseAltFt > 0;
    const atOrAboveCruise = Number.isFinite(alt)
      && (hasCruiseAlt ? alt >= cruiseAltFt - 400 : alt >= 11000);
    if (sustainedClimb && !atOrAboveCruise) return 'climbing';
    if (lowNear && under10k) return 'approach';
    if (atOrAboveCruise) return 'cruise';
    // Below the published cruise level without a sustained climb or descent: show
    // cruise rather than a false CLIMBING (level step-climb / brief level-off).
    return 'cruise';
  }
  // Outbound: PUSHBACK only from GSX's active pushback service. TAXI needs tracker evidence
  // (off-blocks AOBT / tracker status "taxi") AND must not be contradicted by GSX saying the
  // aircraft is still parked/boarding/serviced ("stand").
  if (g === 'pushback') return 'pushback';
  if (Number.isFinite(outMs) || track === 'taxi') {
    if (g !== 'stand') {
      if (onGround && Number.isFinite(gs) && gs > 45) return 'takeoff';
      return 'taxi_out';
    }
  }
  if (onGround && Number.isFinite(gs) && gs > 45) return 'takeoff';
  return 'on_stand';
}

// GSX belongs to the pilot's current sim aircraft only. Scope its live phase to a flight
// that is actually at GSX's airport: its origin before landing, or destination after landing.
function gsxKindForFlight(f) {
  const kind = typeof gsxPhaseKind === 'function' ? gsxPhaseKind() : '';
  const g = state.gsx;
  if (!kind || !f || !g || !g.available || !g.running) return '';
  if (typeof isMyFlight === 'function' && !isMyFlight(f)) return '';
  if (f.status === 'completed' || f.status === 'cancelled') return '';
  const ap = String(g.airport?.icao || '').trim().toUpperCase();
  if (!ap) return '';
  const orig = String(f.origin?.icao || '').trim().toUpperCase();
  const dest = String(f.dest?.icao || '').trim().toUpperCase();
  const track = String(f.track?.status || '').toLowerCase();
  const landed = Boolean(
    f.track?.on_utc || f.track?.in_utc || ['landed', 'in_block'].includes(track)
  );
  if (landed && dest && ap !== dest) return '';
  if (!landed && orig && ap !== orig) return '';
  return kind;
}

// Phase guard rails: once a sustained descent has started, never flicker back to CRUISE
// or CLIMBING on a noisy/level V/S sample. The same hysteresis protects CLIMBING from
// dropping back to CRUISE during a brief level-off below the published cruise level.
function stabilizeAirbornePhase(f, phase, nowMs = Date.now()) {
  const guarded = ['climbing', 'cruise', 'descent', 'approach'];
  const id = String(f && f.id != null ? f.id : '');
  if (!state.airPhaseMem) state.airPhaseMem = {};
  if (!guarded.includes(phase) || !id) {
    if (id) delete state.airPhaseMem[id];
    return phase;
  }
  const mem = state.airPhaseMem[id];
  if (!mem) {
    state.airPhaseMem[id] = { phase, since: nowMs, pending: '', pendingSince: 0 };
    return phase;
  }
  const prev = mem.phase;
  const t = f.track || {};
  const pos = t.position || {};
  const trend = String(t.trend || '').toLowerCase();
  const alt = Number(pos.alt_ft != null ? pos.alt_ft : pos.altitude_ft);
  let cruiseAlt = Number(f?.ofp_plan?.briefing?.cruise_alt_ft);
  const fl = /^FL\s*(\d{1,3})$/i.exec(String(f?.flight_level || '').trim());
  if (fl && Number.isFinite(Number(fl[1]))) cruiseAlt = Number(fl[1]) * 100;
  const hasCruiseAlt = Number.isFinite(cruiseAlt) && cruiseAlt > 0;
  const atCruise = Number.isFinite(alt) && (hasCruiseAlt ? alt >= cruiseAlt - 400 : alt >= 11000);
  let next = phase;
  let holding = false;
  if (prev === 'descent' || prev === 'approach') {
    if (phase === 'approach') {
      next = 'approach';
    } else if (phase === 'cruise' || phase === 'climbing') {
      // Only leave descent for a sustained climb (go-around / step climb), never for noise.
      if (trend === 'climb') {
        next = phase;
      } else {
        next = prev === 'approach' && phase === 'approach' ? 'approach' : prev;
        holding = true;
      }
    } else {
      next = phase;
    }
  } else if (prev === 'climbing' && phase === 'cruise') {
    if (atCruise) {
      next = 'cruise';
    } else {
      // Brief level-off below cruise: hold CLIMBING for 20 s before showing CRUISE.
      if (mem.pending !== 'cruise') {
        mem.pending = 'cruise';
        mem.pendingSince = nowMs;
        holding = true;
      } else if (nowMs - mem.pendingSince < 20000) {
        holding = true;
      }
      next = holding ? 'climbing' : 'cruise';
    }
  }
  if (next !== prev) {
    mem.phase = next;
    mem.since = nowMs;
    mem.pending = '';
    mem.pendingSince = 0;
  } else if (!holding) {
    mem.pending = '';
    mem.pendingSince = 0;
  }
  return next;
}

function flightPhaseFor(f, nowMs = Date.now()) {
  if (!f) return 'on_stand';
  const t = f.track || {};
  const phase = flightPhase({
    status: f.status,
    trackStatus: t.status,
    outMs: t.out_utc ? Date.parse(t.out_utc) : NaN,
    offMs: t.off_utc ? Date.parse(t.off_utc) : NaN,
    onMs: t.on_utc ? Date.parse(t.on_utc) : NaN,
    inMs: t.in_utc ? Date.parse(t.in_utc) : NaN,
    nowMs,
    gsxKind: gsxKindForFlight(f),
    pos: t.position || {},
    flight: f,
  });
  return stabilizeAirbornePhase(f, phase, nowMs);
}

function phaseLabel(key) {
  return (FLIGHT_PHASES.find(([k]) => k === key) || FLIGHT_PHASES[0])[1];
}

// Header status chip for the current flight: live phase word (BOARDING / TAKEOFF / CLIMBING
// / CRUISE / DESCENT / APPROACH / LANDING / TAXI ...) instead of ACTIVE / SCHEDULED.
function liveFlightStatusLabel(f, nowMs = Date.now()) {
  if (!f) return '';
  if (f.status === 'completed') return STATUS_LABEL.completed || 'COMPLETED';
  if (f.status === 'cancelled') return STATUS_LABEL.cancelled || 'CANCELLED';
  const mine = pickMyFlight();
  const current = f.status === 'live' || (mine && Number(mine.id) === Number(f.id));
  if (!current) return '';
  const phase = flightPhaseFor(f, nowMs);
  if (phase === 'at_stand') {
    return gsxDeboardingLabelFor(f) || 'AT STAND';
  }
  if (phase === 'on_stand') {
    const ground = gsxGroundPhaseLabelFor(f);
    return ground || (f.status === 'live' ? 'ON STAND' : '');
  }
  return phaseLabel(phase);
}

// Is this flight the signed-in pilot's own?  "My flight" (full ops detail, release, ground
// time, OFP) is private to the owner; other pilots only see the public Flight details.
// In single-pilot local mode (no cloud/auth) every flight is "mine".
function isMyFlight(f) {
  if (!f) return false;
  const auth = state.meta?.auth || {};
  if (!auth.configured || !auth.authenticated || !auth.user) return true;
  const owner = String(f.pilot?.id || '');
  const me = String(auth.user.id || '');
  return !owner || !me || owner === me;
}

function fmtGroundDuration(minutes) {
  const m = Math.max(0, Math.round(Number(minutes) || 0));
  if (m >= 1440) {
    const d = Math.floor(m / 1440);
    const h = Math.floor((m % 1440) / 60);
    return `${d} day${d === 1 ? '' : 's'}${h ? ` ${h}h` : ''}`;
  }
  if (m >= 60) {
    const h = Math.floor(m / 60);
    const r = m % 60;
    return `${h}h${r ? ` ${r}m` : ''}`;
  }
  return `${m} min`;
}

function groundTimeParts(minutes) {
  const m = Math.max(1, Math.round(Number(minutes) || 0));
  if (m >= 1440 && m % 1440 === 0 && m / 1440 <= 7) return [m / 1440, 'days'];
  if (m >= 60 && m % 60 === 0) return [m / 60, 'hours'];
  return [m, 'minutes'];
}

// "My flight": configurable minimum turnaround (ground time) after this flight — any value
// from 1 minute up to 7 days, overriding the aircraft/airport rule for the next leg.
function renderGroundTimeCard(f) {
  const own = Number(f.turn_min || 0);
  const hasOwn = own > 0;
  const dest = f.dest.iata || f.dest.icao;
  const briefing = f.arrival_briefing || {};
  const arrivalTurn = briefing.turnaround || {};
  const ruleMin = arrivalTurn.min_turn != null ? arrivalTurn.min_turn : null;
  const autoReturn = Number(arrivalTurn.auto_return_turn_min || 0);
  const effectiveMin = autoReturn > 0 ? autoReturn : ruleMin;
  const autoNext = arrivalTurn.auto_return_next_flight || briefing.turnaround_plan?.basis?.next_flight_number || 'return flight';
  const [val, unit] = hasOwn ? groundTimeParts(own) : groundTimeParts(effectiveMin != null ? effectiveMin : 45);
  const ap = briefing.airport || {};
  const isHome = Boolean(ap.is_home_base ?? arrivalTurn.is_home_base);
  const extra = Number(arrivalTurn.outstation_extra_min || 0);
  const turnIcao = ap.icao || f.dest.icao || '';
  const turnDetail = (autoReturn > 0 && !hasOwn)
    ? `Automatic return turnaround: ${autoNext} departs ${autoReturn} min after scheduled arrival`
    : (ruleMin == null
      ? ''
      : (isHome
        ? `${arrivalTurn.base_turn_min} min base · home base`
        : (extra > 0
          ? `${arrivalTurn.base_turn_min} min base + ${extra} min outstation buffer`
          : `${arrivalTurn.base_turn_min} min base · outstation`)));
  const roleBadge = isHome
    ? `<span class="badge green" title="SWISS home base (ZRH or GVA): full SWISS ground handling, engineering and crew support, so no extra buffer is added.">HOME BASE</span>`
    : `<span class="badge amber" title="Outstation = any airport other than the SWISS home bases Zurich (LSZH) and Geneva (LSGG). Local handling is not SWISS's own, so Dispatch adds a buffer to the minimum turnaround.">OUTSTATION${extra > 0 ? ` · +${esc(extra)}′` : ''}</span>`;
  const roleNote = ruleMin != null && !isHome
    ? `<div class="ops-role-note"><b>Outstation</b> means ${esc(turnIcao)} is not one of the SWISS home bases (ZRH / GVA), so local handling ${extra > 0 ? `adds a ${esc(extra)} min buffer to` : 'applies to'} the base turnaround${extra > 0 ? '' : ' (no extra buffer for this turnaround)'}.</div>`
    : '';
  const plan = briefing.turnaround_plan || null;
  const basis = plan?.basis || null;
  const nextLine = basis ? `
      <div class="ops-next">
        <span class="label">${basis.estimated ? 'Turnaround planning' : 'Next sector'}</span>
        ${basis.estimated
          ? `<strong>${esc(basis.label)}</strong>`
          : `<div class="ops-next-text"><strong><span class="mono">${esc(basis.next_flight_number || 'Next')}</span> ${esc(basis.from_icao)} → ${esc(basis.to_iata || basis.to_icao || 'N/A')}</strong><span class="muted small">${esc(basis.sector)} block · departs ${esc(basis.departure_local)} LT · ${esc(basis.time_of_day_label)}</span></div>`}
      </div>` : '';
  const badgeLabel = hasOwn ? 'CUSTOM' : (autoReturn > 0 ? 'AUTO' : 'RULE');
  const badgeCls = hasOwn || autoReturn > 0 ? 'blue' : 'dim';
  const metaText = hasOwn
    ? `${esc(fmtGroundDuration(own))} ground time`
    : (autoReturn > 0 ? `${autoReturn} min return` : (ruleMin != null ? `${ruleMin} min minimum` : 'standard turnaround'));
  const hint = hasOwn
    ? `Custom ground time: ${esc(f.aircraft.reg)} cannot depart ${esc(dest)} again before this flight is in-blocks plus <b>${esc(fmtGroundDuration(own))}</b>.`
    : (autoReturn > 0
      ? `Automatic return turnaround: ${esc(autoNext)} departs ${autoReturn} min after scheduled arrival on ${esc(f.aircraft.reg)} · no manual ground time needed.`
      : `Using the aircraft/airport rule (${ruleMin != null ? `${ruleMin} min` : 'standard turnaround'}). Set any ground time from 1 minute to 7 days.`);
  return `
    <section class="fcard gt-card" data-card="ground-time">
      <header class="fcard-head">
        <h4>Turnaround after this flight <span class="fsec-airport">${esc(dest)}</span></h4>
        <span class="badge ${badgeCls}">${badgeLabel}</span>
        ${ruleMin != null ? roleBadge : ''}
        <span class="fcard-meta">${metaText}</span>
      </header>
      ${ruleMin != null ? `
      <div class="ops-facts single">
        <div class="ops-fact">
          <span class="label">Turnaround there</span>
          <strong class="mono">${esc(effectiveMin)} min</strong>
          <small>${esc(turnDetail)}</small>
        </div>
      </div>` : ''}
      ${roleNote}
      ${nextLine}
      <form class="gt-form" id="ground-time-form" data-flight-id="${f.id}" autocomplete="off">
        <label class="gate-field gt-value"><span>Ground time</span>
          <input name="turn_value" type="number" min="1" max="10080" step="1" value="${esc(String(val))}" />
        </label>
        <label class="gate-field gt-unit"><span>Unit</span>
          <select name="turn_unit">
            <option value="minutes"${unit === 'minutes' ? ' selected' : ''}>minutes</option>
            <option value="hours"${unit === 'hours' ? ' selected' : ''}>hours</option>
            <option value="days"${unit === 'days' ? ' selected' : ''}>days</option>
          </select>
        </label>
        <div class="gates-actions">
          <button type="submit" class="btn small primary" data-gt-save>Save ground time</button>
          ${hasOwn ? '<button type="button" class="btn small ghost" data-gt-reset>Use rule</button>' : ''}
        </div>
      </form>
      <div class="gt-hint muted small" id="ground-time-status" aria-live="polite">${hint}</div>
    </section>`;
}

async function saveGroundTime(fid, minutes) {
  const st = $('#ground-time-status');
  const body = { turn_min: minutes == null ? null : Number(minutes) };
  try {
    const data = await api(`/api/flights/${fid}`, { method: 'PATCH', body: JSON.stringify(body) });
    await loadFlights();
    const msg = minutes == null ? 'Ground time reset to the rule' : `Ground time saved: ${fmtGroundDuration(minutes)}`;
    toast(`${data.flight?.flight_number || 'Flight'} — ${msg}`, 'ok');
    if (data.cloud_error) toast(`Cloud sync: ${data.cloud_error}`);
  } catch (e) {
    if (st) { st.classList.remove('ok'); st.classList.add('error'); st.textContent = e.message; }
    toast(e.message);
  }
}

async function submitGroundTime(ev) {
  ev.preventDefault();
  const form = ev.target;
  const fid = Number(form.dataset.flightId || state.selectedId);
  const gtFlight = findFlight(fid);
  if (gtFlight && !isMyFlight(gtFlight)) {
    toast('Only the pilot flying this flight can change its ground time.');
    return;
  }
  const raw = Number(form.elements.turn_value.value);
  const unit = String(form.elements.turn_unit.value || 'minutes');
  const factor = unit === 'days' ? 1440 : (unit === 'hours' ? 60 : 1);
  const minutes = Math.round(raw * factor);
  const st = $('#ground-time-status');
  if (!Number.isFinite(raw) || raw <= 0 || !Number.isInteger(minutes) || minutes < 1 || minutes > 10080) {
    if (st) { st.classList.remove('ok'); st.classList.add('error'); st.textContent = 'Ground time must be between 1 minute and 7 days (10080 minutes).'; }
    return;
  }
  await saveGroundTime(fid, minutes);
}

// Fetches the SimBrief OFP navlog for own flights imported before the plan snapshot existed.
async function ensureOfpPlan(f) {
  const hasFixes = Boolean(f?.ofp_plan && Array.isArray(f.ofp_plan.fixes) && f.ofp_plan.fixes.length > 1);
  const hasFreqs = Boolean(f?.ofp_plan?.freqs);
  const hasBriefing = Boolean(f?.ofp_plan?.briefing && f.ofp_plan.briefing.fuel && f.ofp_plan.briefing.weights);
  const hasPerf = Boolean(f?.ofp_plan?.perf && f.ofp_plan.perf.takeoff && f.ofp_plan.perf.landing);
  if (!f || (hasFixes && hasFreqs && hasBriefing && hasPerf)) return;
  // A manual filing has no filed route / SimBrief OFP yet; do not poll SimBrief until an
  // OFP exists or the route is imported. Imported flights always carry a route.
  if (!f.route && !hasFixes) return;
  if (state.planFetch[f.id]) return;
  const auth = state.meta?.auth || {};
  if (auth.configured && auth.authenticated && !isMyFlight(f)) return;
  if (!f.ofp_url) return;  // no SimBrief Pilot ID configured
  const nowMs = Date.now();
  if (nowMs < (state.planTried[f.id] || 0)) return;
  state.planTried[f.id] = nowMs + 25000;
  state.planFetch[f.id] = true;
  try {
    await api(`/api/flights/${f.id}/ofp-plan`, { method: 'POST' });
    delete state.planFetch[f.id];
    delete state.planTried[f.id];
    delete state.planTries[f.id];
    await loadFlights();
  } catch (e) {
    // No matching SimBrief OFP yet: exponential backoff 25 s -> 50 s -> ... max 10 min.
    const tries = Math.min(8, (state.planTries[f.id] || 0) + 1);
    state.planTries[f.id] = tries;
    state.planTried[f.id] = Date.now() + Math.min(600000, 25000 * (2 ** (tries - 1)));
    delete state.planFetch[f.id];
  }
}

function setDetailTab(key) {
  const tabs = $$('#watch-body [data-watch-tab]').map((b) => b.dataset.watchTab);
  state.detailTab = tabs.includes(key) ? key : (tabs.includes('mine') ? 'mine' : 'live');
  $$('#watch-body [data-watch-tab]').forEach((btn) => {
    const on = btn.dataset.watchTab === state.detailTab;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  $$('#watch-body [data-watch-panel]').forEach((panel) => {
    panel.hidden = panel.dataset.watchPanel !== state.detailTab;
  });
}

/* ---------- Flights tracker details: tabs (Live / Weather) ---------- */

const WATCH_TABS = ['live', 'weather', 'connections'];
let watchCycleTimer = null;
let fdUnitTimer = null;

function stopFdUnitCycle() {
  if (fdUnitTimer) { clearInterval(fdUnitTimer); fdUnitTimer = null; }
}
function scheduleFdUnitCycle() {
  if (fdUnitTimer) return;
  fdUnitTimer = setInterval(() => {
    if (uiSuspended()) return;
    const cards = $$('#watch-body .fd-card');
    if (!cards.length) return;
    state.fdUnits = state.fdUnits ? 0 : 1;
    cards.forEach((card) => card.classList.toggle('units-alt', Boolean(state.fdUnits)));
  }, 3800);
}

function stopWatchCycle() {
  if (watchCycleTimer) { clearInterval(watchCycleTimer); watchCycleTimer = null; }
}
function scheduleWatchCycle() {
  stopWatchCycle();
  watchCycleTimer = setInterval(() => {
    if (uiSuspended() || state.activeTab !== 'rotation') return;
    if (!document.querySelector('#watch-body .watch-card')) return;
    const idx2 = WATCH_TABS.indexOf(state.watchTab);
    setWatchTab(WATCH_TABS[(idx2 + 1) % WATCH_TABS.length], { manual: false, fade: true });
  }, 20000);
}
function setWatchTab(key, { manual = true, fade = true } = {}) {
  if (!WATCH_TABS.includes(key)) key = 'live';
  state.watchTab = key;
  if (key === 'weather') scheduleWeatherCycle(); else stopWeatherCycle();
  const body = $('#watch-body');
  if (!body) return;
  $$('[data-watch-tab]', body).forEach((btn) => {
    const on = btn.dataset.watchTab === key;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  $$('[data-watch-panel]', body).forEach((panel) => {
    const on = panel.dataset.watchPanel === key;
    panel.hidden = !on;
    if (on && fade) {
      panel.classList.remove('wd-fade');
      void panel.offsetWidth;
      panel.classList.add('wd-fade');
    }
  });
  if (manual) scheduleWatchCycle();
}

/* ---------- Weather tab: arrival & departure METAR boards, cross-fading every 12 s ---------- */

const WEATHER_SIDE_MS = 12000;
let weatherCycleTimer = null;

function stopWeatherCycle() {
  if (weatherCycleTimer) { clearInterval(weatherCycleTimer); weatherCycleTimer = null; }
}
function scheduleWeatherCycle() {
  if (weatherCycleTimer) return;
  weatherCycleTimer = setInterval(() => {
    if (uiSuspended()) return;
    const tabOk = state.activeTab === 'myflight'
      || (state.activeTab === 'rotation' && state.watchTab === 'weather');
    if (!tabOk) return;
    if (!document.querySelector('.wx-card [data-wx-pane]')) return;
    setWeatherSide(state.weatherSide === 'arrival' ? 'departure' : 'arrival');
  }, WEATHER_SIDE_MS);
}
function setWeatherSide(side) {
  if (!['arrival', 'departure'].includes(side)) side = 'arrival';
  state.weatherSide = side;
  $$('.wx-card').forEach((card) => {
    $$('[data-wx-pane]', card).forEach((pane) => {
      pane.classList.toggle('is-active', pane.dataset.wxPane === side);
    });
  });
}

/* ---------- countdown card (shared by Flights details and My flight) ---------- */

// When the actual off-blocks / in-blocks time (or the live forecast on-blocks) differs from
// the estimated time by at least a minute, the card shows the estimate struck out in grey
// with the new time next to it.
function countdownTimeChanges(f, nowMs = Date.now()) {
  const t = (f && f.track) || {};
  const etaMs = Date.parse((f && f.eta_utc) || '');
  const filedOffMs = Date.parse((f && f.filed_etd_utc) || '');
  const offBaseMs = Date.parse((f && f.etd_utc) || '');
  const fc = flightForecast(f, nowMs);
  let offMs = NaN;
  const fidKey = String((f && f.id) || '');
  if (t.out_utc) {
    offMs = Date.parse(t.out_utc);
    if (fidKey && state.offBlockSeen) delete state.offBlockSeen[fidKey];
  } else if (['taxi', 'airborne', 'landed', 'in_block'].includes(String(t.status || '').toLowerCase())) {
    // Tracker already shows movement (pushback/taxi) but no AOBT yet: pin the first
    // observed movement timestamp once. Never use the live-updating tracker timestamp
    // here, otherwise the off-blocks time changes every poll/sec and flickers.
    if (!state.offBlockSeen) state.offBlockSeen = {};
    let movedAt = Number(state.offBlockSeen[fidKey]);
    if (!Number.isFinite(movedAt) || movedAt <= 0) {
      movedAt = Date.parse(t.updated_at || '') || nowMs;
      if (fidKey) state.offBlockSeen[fidKey] = movedAt;
    }
    offMs = movedAt;
  } else if (Number.isFinite(filedOffMs) && Number.isFinite(offBaseMs) && Math.abs(offBaseMs - filedOffMs) >= 60000) {
    // Coordinated departure (next flight after a delayed turnaround): strike the original
    // filed off-blocks and show the new estimated departure time.
    offMs = offBaseMs;
  }
  const differs = (a, b) => Number.isFinite(a) && Number.isFinite(b) && Math.abs(a - b) >= 60000;
  // A live estimate updates the estimated ETA (shown as the live ETA line) but never
  // strikes out the scheduled arrival time. The old scheduled time is only struck out
  // once an actual touchdown/in-block time exists after landing and differs from it.
  let onMs = NaN;
  if (t.in_utc) onMs = Date.parse(t.in_utc);
  else if (fc.completed && t.on_utc) onMs = Date.parse(t.on_utc);
  return {
    offMs: Number.isFinite(offMs) ? offMs : NaN,
    onMs: differs(onMs, etaMs) ? onMs : NaN,
    etaMs: fc.etaMs,
    etaSource: fc.etaSource,
  };
}

function countdownTimeCellHtml(baseIso, newMs, tz, code) {
  const baseBig = showTime(baseIso, tz);
  const baseSub = isZuluMode()
    ? `${fmtTime(baseIso, tz)} ${code} LT · ${dateInTz(baseIso, tz)}`
    : `${fmtZulu(baseIso)} · ${dateInTz(baseIso, tz)}`;
  if (!Number.isFinite(newMs)) {
    return { row: `<strong class="mono">${esc(baseBig)}</strong>`, sub: baseSub };
  }
  const newIso = new Date(newMs).toISOString();
  const newBig = showTime(newIso, tz);
  const newSub = isZuluMode()
    ? `${fmtTime(newIso, tz)} ${code} LT · ${dateInTz(newIso, tz)}`
    : `${fmtZulu(newIso)} · ${dateInTz(newIso, tz)}`;
  return {
    row: `<span class="cd-old-time mono" title="Estimated ${esc(baseBig)}">${esc(baseBig)}</span><strong class="mono cd-new-time" title="Updated time">${esc(newBig)}</strong>`,
    sub: newSub,
  };
}


function renderCountdownCard(f, { wide = false } = {}) {
  const t = f.track || {};
  const orig = f.origin.iata || f.origin.icao;
  const destIata = f.dest.iata || f.dest.icao;
  const oTz = f.origin.tz || 'UTC';
  const dTz = f.dest.tz || 'UTC';
  const watchTimingCode = ['on_time', 'delayed', 'late'].includes(f.timing?.code) ? f.timing.code : 'on_time';
  const watchTimingClass = watchTimingCode.replace('_', '-');
  const nowMs = Date.now();
  const forecast = flightForecast(f, nowMs);
  const initialPhase = flightPhaseFor(f, nowMs);
  const isDone = f.status === 'completed';
  const isCancelled = f.status === 'cancelled';
  const groundPhase = gsxGroundPhaseLabelFor(f);
  const opsStatus = !isDone && !isCancelled ? departureOpsStatusFor(f, nowMs) : null;
  const timeChanges = countdownTimeChanges(f, nowMs);
  const liveEtaActive = !isDone && !isCancelled && forecast.etaSource === 'live'
    && Number.isFinite(forecast.etaMs) && !Number.isFinite(timeChanges.onMs);
  const etdIso = f.etd_utc;
  const etdBaseIso = f.filed_etd_utc || f.etd_utc;
  const etaIso = f.eta_utc;
  const bigEtd = showTime(etdIso, oTz);
  const bigEta = showTime(etaIso, dTz);
  const subEtd = isZuluMode()
    ? `${fmtTime(etdIso, oTz)} ${orig} LT · ${dateInTz(etdIso, oTz)}`
    : `${fmtZulu(etdIso)} · ${dateInTz(etdIso, oTz)}`;
  const subEta = isZuluMode()
    ? `${fmtTime(etaIso, dTz)} ${destIata} LT · ${dateInTz(etaIso, dTz)}`
    : `${fmtZulu(etaIso)} · ${dateInTz(etaIso, dTz)}`;
  const air = airTimeMin(f, nowMs);
  const offCell = countdownTimeCellHtml(etdBaseIso, timeChanges.offMs, oTz, orig);
  const onCell = countdownTimeCellHtml(etaIso, timeChanges.onMs, dTz, destIata);
  const hasLeftBlocks = Boolean(t.out_utc || t.off_utc || ['taxi', 'airborne', 'landed', 'in_block'].includes(String(t.status || '').toLowerCase()));
  const showFlightTimePrimary = !isDone && !isCancelled && (f.status === 'live' || hasLeftBlocks);
  const showOffBlocksLine = !isDone && !isCancelled && showFlightTimePrimary && !hasLeftBlocks;
  const airborneInit = typeof flightIsAirborne === 'function' && flightIsAirborne(f);
  const card = `
      <div class="watch-cd timing-${watchTimingClass}" data-cd-flight="${f.id}">
        <div class="cd-main">
          <span class="cd-label" data-cd-label>${isDone ? 'STATUS' : isCancelled ? 'FLIGHT' : showFlightTimePrimary ? (airborneInit ? 'FLIGHT TIME REMAINING' : 'ESTIMATED FLIGHT TIME') : 'DEPARTURE IN'}</span>
          <strong class="cd mono${isDone || isCancelled ? ' is-text' : ''}" data-countdown>${isDone ? 'COMPLETED' : isCancelled ? 'CANCELLED' : '--:--:--'}</strong>
          <div class="cd-offblocks" data-cd-offblocks${showOffBlocksLine ? '' : ' hidden'}>${showOffBlocksLine ? offBlocksCountdownHtml(f, nowMs) : ''}</div>
        </div>
        <div class="cd-next">
          <span class="label" data-phase-caption>${isDone ? 'PROGRESS' : (opsStatus ? esc(opsStatus.caption) : 'STATUS')}</span>
          <span data-phase-label class="next-label phase-label">${isDone ? 'DONE' : isCancelled ? 'CANCELLED' : esc(opsStatus ? opsStatus.label : (groundPhase || phaseLabel(initialPhase)))}</span>
        </div>
        ${(() => {
          const g = f.gates || {};
          if (!g.departure && !g.arrival) return '';
          return `<div class="cd-gates"><span><i>Gate ${esc(orig)}</i><b>${esc(g.departure || 'N/A')}</b></span><em>→</em><span><i>Gate ${esc(destIata)}</i><b>${esc(g.arrival || 'N/A')}</b></span></div>`;
        })()}
        <div class="cd-times">
          <div>
            <span title="Off-blocks (ETD) from the filed plan">Off-blocks · ${esc(orig)}</span>
            <div class="cd-time-row" data-cd-off-row>${offCell.row}</div>
            <small class="mono" data-cd-off-sub>${esc(offCell.sub)}</small>
            ${f.coordinated ? `<em>filed ${esc(isZuluMode() ? fmtZulu(f.filed_etd_utc) : `${f.filed_etd_local} LT`)}</em>` : ''}
          </div>
          <div>
            <span title="On-blocks (ETA) from the filed plan">On-blocks · ${esc(destIata)}</span>
            <div class="cd-time-row" data-cd-on-row>${onCell.row}</div>
            <small class="mono" data-cd-on-sub>${esc(onCell.sub)}</small>
            <em class="cd-live-eta" data-eta-live${liveEtaActive ? '' : ' hidden'}>${liveEtaActive ? `live ETA ${esc(_fcTime(forecast.etaMs, dTz))}` : ''}</em>
          </div>
          <div>
            <span title="Air time: current airborne time since take-off (or planned air time before departure)">Air time</span>
            <strong class="mono" data-cd-air>${esc(fmtFlightMinutes(air))}</strong>
            <small>${Number(f.block_min) ? `${esc(fmtFlightMinutes(f.block_min))} block` : ''}</small>
          </div>
        </div>
      </div>`;
  const photo = aircraftPhotoInfo(f);
  const wideCls = wide ? ' cd-wide' : '';
  if (!photo.src) return `<div class="cd-hero${wideCls} timing-${watchTimingClass}">${card}</div>`;
  return `
    <div class="cd-hero has-photo${wideCls} timing-${watchTimingClass}">
      <img class="cd-hero-bg" src="${esc(photo.src)}" alt="${esc(photo.alt)}" loading="lazy" referrerpolicy="no-referrer"
           onerror="this.closest('.cd-hero')?.classList.remove('has-photo'); this.remove();" />
      ${photo.creditHtml}
      ${card}
    </div>`;
}

// Aircraft photo behind the countdown card (from the fleet airframe profile).
function aircraftPhotoInfo(f) {
  const reg = f.aircraft?.reg || '';
  const fleetAc = (typeof findFleetAircraft === 'function' && findFleetAircraft(reg)) || null;
  const ac = { ...(f.aircraft || {}), ...(fleetAc || {}) };
  const src = ac.photo_url || ac.photo_thumb_url || '';
  if (!src) return { src: '', alt: '', creditHtml: '' };
  const typeName = ac.type_name || f.aircraft?.type_name || ac.type_icao || f.aircraft?.type_icao || '';
  const creditText = ac.photo_credit ? `Photo: ${ac.photo_credit}` : '';
  const creditHtml = creditText
    ? (ac.photo_page_url
      ? `<a class="cd-hero-credit" href="${esc(ac.photo_page_url)}" target="_blank" rel="noopener">${esc(creditText)}</a>`
      : `<span class="cd-hero-credit">${esc(creditText)}</span>`)
    : '';
  return { src, alt: `${reg} ${typeName}`.trim(), creditHtml };
}

/* ---------- timeline: whole flight, coloured by delay, offsets in minutes ---------- */

function _timelineTaxiMin(f) {
  const sb = f.simbrief_params || {};
  const out = Number(sb.taxiout), inn = Number(sb.taxiin);
  const block = Math.max(1, Number(f.block_min) || 0);
  return {
    out: Number.isFinite(out) && out > 0 ? out : Math.min(15, Math.max(5, Math.round(block * 0.3))),
    inn: Number.isFinite(inn) && inn > 0 ? inn : Math.min(10, Math.max(3, Math.round(block * 0.2))),
  };
}

// Whole-flight timeline with actual / forecast times and the delay colour of each step:
// green = on time, orange = delayed 15-44 min, red = late 45+ min.
function timelineItems(f, forecast, nowMs = Date.now()) {
  const t = f.track || {};
  const filedMs = Date.parse(f.filed_etd_utc || f.etd_utc);
  const etdMs = Date.parse(f.etd_utc);
  const blockMs = Math.max(1, Number(f.block_min) || 0) * 60000;
  const taxi = _timelineTaxiMin(f);
  const outMs = t.out_utc ? Date.parse(t.out_utc) : NaN;
  const offMs = t.off_utc ? Date.parse(t.off_utc) : NaN;
  const onMs = t.on_utc ? Date.parse(t.on_utc) : NaN;
  const inMs = t.in_utc ? Date.parse(t.in_utc) : NaN;
  const fc = forecast || flightForecast(f, nowMs);
  const trackStatus = String(t.status || '').toLowerCase();
  const committed = Number.isFinite(outMs) || ['airborne', 'landed', 'in_block'].includes(trackStatus) || f.status === 'completed';
  const depProjected = committed ? (Number.isFinite(outMs) ? outMs : etdMs) : etdMs;
  const depDelay = Math.max(0, Math.round((depProjected - filedMs) / 60000));
  const arrDelay = (Number.isFinite(fc.etaMs) && fc.airborne)
    ? Math.max(0, Math.round((fc.etaMs - (filedMs + blockMs)) / 60000))
    : Math.max(0, Number(f.timing?.delay_min || 0));
  const items = [];
  const blockMin = Math.round(blockMs / 60000);
  const add = (code, label, atMs, actualCode, delayMin, plannedOffsetMin) => {
    const delay = Math.round(Number(delayMin) || 0);
    items.push({
      code, label, atMs, actualCode,
      offsetMin: Math.round(plannedOffsetMin != null ? plannedOffsetMin : (atMs - etdMs) / 60000),
      delayMin: delay,
      cls: delay >= 45 ? 'late' : delay >= 15 ? 'delayed' : 'ok',
    });
  };
  // The timeline always starts at the release / OFP review milestone. No turnaround step
  // is shown here (a turnaround is planned only once the previous flight is in flight).
  for (const m of (f.milestones || [])) {
    const offset = Number(m.offset_min);
    const planned = filedMs + offset * 60000;
    const at = etdMs + offset * 60000;
    let delay = depDelay;
    if (m.code === 'OFP' && f.released_at_utc) {
      delay = Math.max(0, Math.round((Date.parse(f.released_at_utc) - planned) / 60000));
    }
    add(m.code || '', m.label, at, '', delay, offset);
  }
  const plannedTakeoff = filedMs + taxi.out * 60000;
  const takeoffAt = Number.isFinite(offMs) ? offMs : (Number.isFinite(outMs) ? outMs + taxi.out * 60000 : etdMs + taxi.out * 60000);
  add('TAKEOFF', 'Take-off', takeoffAt, Number.isFinite(offMs) ? 'ATOT' : '',
    Math.max(0, Math.round((takeoffAt - plannedTakeoff) / 60000)), taxi.out);
  // Top of descent: live forecast when airborne, else the SimBrief plan TOD shifted by the
  // actual take-off (so completed / landed flights keep their TOD step).
  let todAt = fc.todMs;
  let todOffset = Number.isFinite(todAt) ? Math.round((todAt - etdMs) / 60000) : null;
  if (!(Number.isFinite(todAt) && todAt > Math.min(takeoffAt, etdMs) + 60000)) {
    const plan = f.ofp_plan;
    const pIdx = plan && Number.isInteger(plan.tod) ? plan.tod : -1;
    if (plan && pIdx > 0 && plan.fixes && plan.fixes[pIdx]) {
      const todT = Number(plan.fixes[pIdx].t) || 0;
      todOffset = Math.round(taxi.out + todT / 60);
      if (Number.isFinite(offMs) && offMs > 0) todAt = offMs + todT * 1000;
      else if (plan.off_utc) todAt = Date.parse(plan.off_utc) + todT * 1000;
      else todAt = NaN;
    } else {
      todAt = NaN;
    }
  }
  if (Number.isFinite(todAt) && todAt > Math.min(takeoffAt, etdMs) + 60000) {
    add('TOD', 'Top of descent', todAt, '', fc.etaSource === 'live' ? arrDelay : depDelay, todOffset);
  }
  const plannedLanding = filedMs + blockMs - taxi.inn * 60000;
  let landingAt, landingCode = '';
  if (Number.isFinite(onMs)) { landingAt = onMs; landingCode = 'ALDT'; }
  else if (Number.isFinite(fc.landingMs) && fc.airborne) landingAt = fc.landingMs;
  else landingAt = committed ? (Number.isFinite(outMs) ? outMs : etdMs) + blockMs - taxi.inn * 60000 : etdMs + blockMs - taxi.inn * 60000;
  add('LANDING', 'Landing', landingAt, landingCode,
    Math.max(0, Math.round((landingAt - plannedLanding) / 60000)), Math.round(blockMin - taxi.inn));
  const plannedOn = filedMs + blockMs;
  let onAt, onCode = '';
  if (Number.isFinite(inMs)) { onAt = inMs; onCode = 'AIBT'; }
  else if (Number.isFinite(onMs)) onAt = onMs + taxi.inn * 60000;
  else if (Number.isFinite(fc.etaMs) && fc.airborne) onAt = fc.etaMs;
  else onAt = (Number.isFinite(outMs) ? outMs : etdMs) + blockMs;
  add('ONBLOCK', 'On blocks', onAt, onCode, Math.max(0, Math.round((onAt - plannedOn) / 60000)), blockMin);
  // Deboarding: GSX reports the actual completion time; while GSX deboarding is still
  // required and pending, show the planned/estimated step after on-blocks.
  const deboardDoneMs = f.deboarding_done_utc
    ? Date.parse(f.deboarding_done_utc)
    : (t.deboarding_done_utc ? Date.parse(t.deboarding_done_utc) : NaN);
  const deboardRequired = Boolean(f.deboarding_required || t.deboarding_required);
  const plannedDeboard = filedMs + (blockMin + 15) * 60000;
  if (Number.isFinite(deboardDoneMs)) {
    add('DEBOARDING', 'Deboarding', deboardDoneMs, 'GSX',
      Math.max(0, Math.round((deboardDoneMs - plannedDeboard) / 60000)), blockMin + 15);
  } else if (deboardRequired) {
    const pendingAt = onAt + 15 * 60000;
    add('DEBOARDING', 'Deboarding', pendingAt, '',
      Math.max(0, Math.round((pendingAt - plannedDeboard) / 60000)), blockMin + 15);
  }
  items.sort((a, b) => a.atMs - b.atMs);
  const ofpItem = items.find((item) => item.code === 'OFP');
  if (ofpItem) {
    // Never show any step before the release / OFP review, even with custom milestones.
    return items.filter((item) => item.code === 'OFP' || item.atMs >= ofpItem.atMs);
  }
  return items;
}

function renderTimelineCard(f, forecast) {
  const oTz = f.origin.tz || 'UTC';
  const orig = f.origin.iata || f.origin.icao;
  const items = timelineItems(f, forecast || flightForecast(f), Date.now());
  const list = items.map((it) => {
    const iso = new Date(it.atMs).toISOString();
    const big = isZuluMode() ? fmtZulu(iso) : fmtTime(iso, oTz);
    const delayTxt = it.delayMin > 0 ? `+${it.delayMin} min` : 'on time';
    return `
      <li class="milestone ms-${it.cls}" data-at="${it.atMs}" data-code="${esc(it.code)}" data-label="${esc(it.label)}"
          title="${esc(it.label)} · ${esc(big)} ${esc(isZuluMode() ? '' : `${orig} LT`)} · ${esc(fmtOffsetMin(it.offsetMin))} from ETD · ${esc(delayTxt)}${it.actualCode ? ` · ${it.actualCode} actual` : ''}">
        <span class="dot"></span>
        <span class="ms-time mono">${esc(big)}</span>
        <span class="ms-label">${esc(it.label)}${it.actualCode ? ` <em class="ms-actual">${esc(it.actualCode)}</em>` : ''}</span>
        <span class="ms-off mono">${esc(fmtOffsetMin(it.offsetMin))}</span>
      </li>`;
  }).join('');
  return `
      <section class="fcard" data-card="timeline">
        <header class="fcard-head">
          <h4>Timeline</h4>
          <span class="fcard-meta">${items.length} steps · ${isZuluMode() ? 'Zulu (UTC)' : `${esc(orig)} local time`} · offsets in min</span>
        </header>
        <ul class="milestones">${list}</ul>
        <div class="ms-legend small muted"><span class="ms-key ms-key-ok">on time</span><span class="ms-key ms-key-delayed">delayed 15–44 min</span><span class="ms-key ms-key-late">late 45+ min</span></div>
        ${f.recalc_note ? `<div class="note-line"><span class="note-ico">↻</span><span>${esc(f.recalc_note)}</span></div>` : ''}
      </section>`;
}

/* ---------- release card + OFP links (used on the My flight page) ---------- */

const DELAY_REASON_OPTIONS = [
  'Late inbound aircraft',
  'Air traffic control',
  'Weather',
  'Technical',
  'Ground handling',
  'Crew',
  'Airport congestion',
  'Security',
  'De-icing',
  'Other',
];

// Planned delay input: accepts whole minutes ("30", "30 min") or a duration ("0:45",
// "1:15", "1h 15m", "1.5h"); returns minutes (0 = clear / no planned delay), NaN = invalid.
function parsePlannedDelayInput(raw) {
  const text = String(raw ?? '').trim().toLowerCase().replace(/\s+/g, ' ');
  if (!text) return 0;
  if (/^\d+$/.test(text)) return Number(text);
  let m = /^(\d+)\s*m(?:in(?:ute)?s?)?$/.exec(text);
  if (m) return Number(m[1]);
  m = /^(\d{1,2})\s*[:h]\s*(\d{1,2})\s*m?$/.exec(text);
  if (m) return Number(m[1]) * 60 + Number(m[2]);
  m = /^(\d+)\s*h\s*(\d+)?\s*m?$/.exec(text);
  if (m) return Number(m[1]) * 60 + Number(m[2] || 0);
  m = /^(\d+(?:\.\d+)?)\s*h$/.exec(text);
  if (m) return Math.round(Number(m[1]) * 60);
  return NaN;
}

// "30 min" / "1 h 15 min" for a planned delay in minutes ('' when not set).
function fmtPlannedDelay(min) {
  const n = Math.round(Number(min));
  if (!Number.isFinite(n) || n <= 0) return '';
  if (n >= 60) {
    const h = Math.floor(n / 60), m = n % 60;
    return m ? `${h} h ${String(m).padStart(2, '0')} min` : `${h} h`;
  }
  return `${n} min`;
}

function renderDelayReasonCard(f) {
  if (!f || f.status === 'completed' || f.status === 'cancelled') return '';
  const timing = f.timing || {};
  const code = String(timing.code || '');
  const isDelayed = code === 'delayed' || code === 'late';
  const current = String(f.delay_reason || '').trim();
  const options = [...DELAY_REASON_OPTIONS];
  if (current && !options.includes(current)) options.push(current);
  const delay = Number(timing.delay_min || 0);
  const badge = isDelayed
    ? `${String(timing.label || code).toUpperCase()}${delay > 0 ? ` +${delay}'` : ''}`
    : 'Not delayed';
  const plannedRaw = Number(f.planned_delay_min);
  const planned = Number.isFinite(plannedRaw) && plannedRaw > 0 ? Math.round(plannedRaw) : 0;
  return `
    <section class="fcard delay-reason-card" data-card="delay-reason">
      <header class="fcard-head">
        <h4>Delay</h4>
        <span class="fcard-meta">${esc(badge)}</span>
      </header>
      <div class="delay-reason-row">
        <label class="delay-reason-label" for="mf-planned-delay">Planned delay <span class="muted">— minutes or h:mm (e.g. 30 or 0:45)</span></label>
        <div class="delay-planned-row">
          <input id="mf-planned-delay" data-planned-delay="${f.id}" type="text" inputmode="text" autocomplete="off" spellcheck="false" maxlength="12" placeholder="e.g. 30 or 0:45" value="${planned || ''}" aria-label="Planned delay in minutes or hours:minutes" />
          <button type="button" class="btn small primary" data-planned-delay-save="${f.id}">Save</button>
          ${planned ? `<span class="delay-planned-badge" title="Planned delay saved for this flight">Planned: ${esc(fmtPlannedDelay(planned))}</span>` : ''}
        </div>
        <span class="muted small">Shown on the flight review next to the actual departure and arrival delay.</span>
      </div>
      <div class="delay-reason-row">
        <label class="delay-reason-label" for="mf-delay-reason">Delay reason</label>
        <select id="mf-delay-reason" data-delay-reason="${f.id}" aria-label="Delay reason">
          <option value="">Not specified</option>
          ${options.map((o) => `<option value="${esc(o)}"${o === current ? ' selected' : ''}>${esc(o)}</option>`).join('')}
        </select>
        <span class="muted small">Shown on the flight, in phone delay / late alerts and on the flight review.</span>
      </div>
    </section>`;
}

async function savePlannedDelay(fid, raw, btn = null) {
  const id = Number(fid || 0);
  if (!id) return;
  const minutes = parsePlannedDelayInput(raw);
  if (!Number.isFinite(minutes) || minutes < 0 || minutes > 1440) {
    toast('Enter the planned delay as minutes (e.g. 30) or h:mm (e.g. 0:45) — up to 24 hours.', 'error');
    return;
  }
  if (btn) btn.disabled = true;
  try {
    await api(`/api/flights/${id}`, {
      method: 'PATCH',
      body: JSON.stringify({ planned_delay_min: minutes }),
    });
    await loadFlights();
    toast(minutes > 0 ? `Planned delay saved: ${fmtPlannedDelay(minutes)}` : 'Planned delay cleared', 'ok');
  } catch (e) {
    toast(`Could not save planned delay: ${e.message}`, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
  const host = $('#myflight-page');
  if (host) host.dataset.rendered = '0';
  refreshMyFlightIfVisible();
}

function renderReleaseCard(f) {
  const oTz = f.origin.tz || 'UTC';
  const releaseDueNow = !f.released && releaseDue(f) && f.status !== 'completed' && f.status !== 'cancelled';
  let releaseTag = '', releaseMeta = '', releaseBody = '';
  if (f.released) {
    releaseTag = '<span class="badge green">RELEASED</span>';
    releaseMeta = `PIC ${esc(f.released_by)} · ${fmtZ(f.released_at_utc)}`;
    releaseBody = `
      <div class="release-box signed">
        <div class="release-sign-line">
          ${f.release_signature ? `<img class="release-sign-img" src="${esc(f.release_signature)}" alt="Signature of ${esc(f.released_by)}" title="Signature drawn / pasted by ${esc(f.released_by)}" />` : ''}
          <div class="release-sign-name">${esc(f.released_by)}</div>
          <div class="release-sign-role">Pilot-in-Command signature</div>
        </div>
        <div class="release-signed-meta">
          <span class="muted small">Signed ${esc(fmtZ(f.released_at_utc))} · ${esc(dateInTz(f.released_at_utc, oTz))}</span>
        </div>
        <div class="release-actions">
          ${releaseWindowAllowed(f) ? `<button type="button" class="btn small primary" data-release-open="${f.id}">View release</button>` : ''}
          ${f.status !== 'completed' && f.status !== 'cancelled' ? `<button type="button" class="btn small ghost danger" data-release-void="${f.id}">Void</button>` : ''}
        </div>
      </div>`;
  } else if (f.status === 'cancelled') {
    releaseTag = '<span class="badge dim">CANCELLED</span>';
    releaseMeta = 'Restore the flight to sign a release';
    releaseBody = `<p class="release-text muted small">This flight was cancelled. Restore it first, then review and sign the release.</p>`;
  } else if (f.status === 'completed') {
    releaseTag = '<span class="badge dim">NOT RELEASED</span>';
    releaseMeta = 'No release was signed';
    releaseBody = `<p class="release-text muted small">No flight release was signed for this flight.</p>`;
  } else if (!releaseWindowAllowed(f)) {
    releaseTag = '<span class="badge dim">PENDING</span>';
    releaseMeta = 'Opens when the aircraft is LIVE on stand';
    releaseBody = `
      <div class="release-box">
        <p class="release-text muted small">The flight release opens once the aircraft is detected LIVE on stand in the sim (tracker active with this flight loaded at the departure gate). It cannot be signed before detection or after pushback.</p>
      </div>`;
  } else {
    releaseTag = releaseDueNow ? '<span class="badge red">RELEASE DUE</span>' : '<span class="badge dim">PENDING</span>';
    releaseMeta = 'Review OFP & sign as PIC';
    releaseBody = `
      <div class="release-box">
        <p class="release-text muted small">The flight release is your signed acceptance of the SimBrief OFP briefing. Review the OFP, then sign as Pilot-in-Command before off-blocks.</p>
        <div class="release-actions">
          <button type="button" class="btn small primary" data-release-open="${f.id}">Review &amp; sign release</button>
        </div>
      </div>`;
  }
  return `
      <section class="fcard release-card" data-card="release">
        <header class="fcard-head">
          <h4>Flight release</h4>
          ${releaseTag}
          <span class="fcard-meta">${releaseMeta}</span>
        </header>
        ${releaseBody}
      </section>`;
}

function renderOfpLinks(f) {
  const links = [];
  const plan = f.ofp_plan && typeof f.ofp_plan === 'object' ? f.ofp_plan : null;
  const imported = Boolean(plan && (
    (Array.isArray(plan.fixes) && plan.fixes.length > 1)
    || plan.briefing || plan.perf || plan.freqs
  ));
  if (f.ofp_url) {
    links.push(`<button type="button" class="btn small primary" data-ofp-open="${f.id}" title="Open the SimBrief OFP and briefing PDF inside Dispatch">Open OFP</button>`);
  } else {
    links.push('<span class="muted small">Set your SimBrief Pilot ID in Settings to open the OFP.</span>');
  }
  const open = f.status !== 'completed' && f.status !== 'cancelled';
  if (f.simbrief_url && open && imported) {
    links.push(`<a class="btn small ghost" href="${esc(f.simbrief_url)}" target="_blank" rel="noopener" title="Open this flight's OFP on SimBrief">Open OFP on SimBrief ↗</a>`);
  }
  const generating = Boolean(state.simbriefGen && Number(state.simbriefGen.fid) === Number(f.id));
  if (f.simbrief_url && open && !imported) {
    links.push(generating
      ? `<button type="button" class="btn small ghost" disabled title="Waiting for the SimBrief OFP generated for this flight"><span class="spinner-dot"></span> Waiting for SimBrief OFP...</button>
         <button type="button" class="btn small ghost" data-cancel-simbrief-gen="${f.id}" title="Stop waiting for SimBrief">Cancel</button>`
      : `<button type="button" class="btn small primary" data-generate-simbrief="${f.id}" title="Open SimBrief prefilled, generate the OFP there and import it automatically into Dispatch">Generate OFP &amp; auto-import</button>`);
  }
  if (open && !imported) {
    links.push(`<button type="button" class="btn small ghost" data-import-simbrief="${f.id}" title="Import the latest SimBrief OFP route into this scheduled flight - updates only the route">Import SimBrief OFP</button>`);
  }
  const notice = state.ofpImportNotice && Number(state.ofpImportNotice.fid) === Number(f.id)
    ? `<span class="ofp-import-status ${state.ofpImportNotice.ok ? 'ok' : 'error'}" role="status">${esc(state.ofpImportNotice.text)}</span>`
    : '';
  return links.join('') + notice;
}

async function importSimbriefIntoFlight(fid) {
  const flight = findFlight(fid);
  if (!flight) return;
  if (state.simbriefGen && Number(state.simbriefGen.fid) === Number(fid)) stopSimbriefAutoImport();
  if (!isMyFlight(flight)) {
    toast('Only the pilot flying this flight can change it.');
    return;
  }
  if (flight.status === 'completed') {
    toast('Completed flights cannot be amended - they are kept as flown.');
    return;
  }
  try {
    const res = await api(`/api/flights/${fid}/import-simbrief`, { method: 'POST' });
    state.ofpImportNotice = { fid, ok: true, text: 'Flight plan imported from SimBrief' };
    await loadFlights();
    if (state.activeTab === 'myflight') renderMyFlightPage();
    if (state.activeTab === 'myschedule') renderMySchedulePage();
    if (res.release_voided) {
      toast(`${flight.flight_number} release voided - the SimBrief OFP route changed, review and sign again`);
    }
    toast(`SimBrief flight plan imported into ${flight.flight_number}`, 'ok');
  } catch (e) {
    state.ofpImportNotice = { fid, ok: false, text: `Import failed: ${e.message}` };
    if (state.activeTab === 'myflight') renderMyFlightPage();
    if (state.activeTab === 'myschedule') renderMySchedulePage();
    toast(`Could not import SimBrief flight plan: ${e.message}`, 'error');
  }
}

/* ---------- Flights tracker cards: registration, departure briefing, weather boards ---------- */

function renderRegistrationCard(f) {
  const reg = f.aircraft?.reg;
  if (!reg) return '';
  const now = Date.now();
  const others = (state.flights || [])
    .map(withEffectiveStatus)
    .filter((x) => x.id !== f.id && x.aircraft?.reg === reg
      && (x.status === 'live' || x.status === 'upcoming'))
    .sort((a, b) => Date.parse(a.filed_etd_utc) - Date.parse(b.filed_etd_utc));
  if (!others.length) return '';
  const rowHtml = (x) => {
    const o = x.origin.iata || x.origin.icao;
    const d = x.dest.iata || x.dest.icao;
    const oTz = x.origin.tz || 'UTC';
    const dTz = x.dest.tz || 'UTC';
    const gate = (x.gates?.departure || x.gates?.arrival)
      ? `<span class="leg-gate"><i>Gate</i> ${esc(x.gates?.departure || 'N/A')} <em>→</em> ${esc(x.gates?.arrival || 'N/A')}</span>` : '';
    return `
      <div class="reg-row ${esc(x.status)}" data-open-reg-flight="${x.id}" role="button" tabindex="0" title="Open ${esc(x.flight_number)} in Flight details">
        <span class="mono reg-flt">${flightNoHtml(x.flight_number)}</span>
        <span class="mono reg-route">${esc(o)} → ${esc(d)}</span>
        <span class="mono reg-time">${esc(showTime(x.etd_utc, oTz))} → ${esc(showTime(x.eta_utc, dTz))}</span>
        <span class="chip ${esc(x.status)}">${STATUS_LABEL[x.status] || esc(x.status)}</span>
        ${timingChip(x)}
        ${gate}
      </div>`;
  };
  return `
    <section class="fcard reg-card" data-card="registration">
      <header class="fcard-head">
        <h4>Upcoming flights on ${esc(reg)}</h4>
        <span class="fcard-meta">${others.length} flight${others.length === 1 ? '' : 's'}</span>
      </header>
      <div class="reg-rows">${others.map(rowHtml).join('')}</div>
    </section>`;
}

function renderDepartureBriefing(f) {
  return briefingAirportCard(f, 'departure');
}

// Weather board: the same METAR look as the top bar, full size, for any station.
function weatherBoardHtml(data, icao, name) {
  if (!data) return `<div class="wx-loading muted small">Loading ${esc(icao)} weather…</div>`;
  const w = data.weather || null;
  if (!w || !data.raw) {
    return `<div class="wx-error muted small">${esc(icao)} weather unavailable${data.error ? `: ${esc(data.error)}` : ''}.</div>`;
  }
  const details = (typeof weatherDetails === 'function' ? weatherDetails(w) : []);
  const temp = w.temperature_c == null ? '--°C' : `${Math.round(Number(w.temperature_c))}°C`;
  return `
      <div class="wx-board" data-wx-icao="${esc(icao)}">
        <span class="wx-icon">${weatherIcon(w.condition || 'unknown')}</span>
        <div class="wx-info">
          <div class="wx-top">
            <div class="wx-temp">${esc(temp)}</div>
            <div class="wx-main">
              <div class="wx-cond"><b>${esc(icao)}</b>${name ? ` · ${esc(name)}` : ''} · ${esc(w.label || 'Weather')}</div>
            </div>
          </div>
          <div class="wx-details">${details.map((d) => `<div class="wx-detail"><span>${esc(d.k)}</span><b>${esc(d.v)}</b></div>`).join('')}</div>
          ${data.raw ? `<div class="wx-raw mono">${esc(data.raw)}</div>` : ''}
          <div class="wx-obs muted small">${data.observed_at ? `Observed ${esc(fmtZulu(data.observed_at))}` : ''}${data.stale ? ' · cached' : ''} · METAR via aviationweather.gov</div>
        </div>
      </div>`;
}

async function ensureStationWeather(icao) {
  const code = String(icao || '').trim().toUpperCase();
  if (!code || state.metarData[code] || state.metarPending[code]) return;
  state.metarPending[code] = true;
  try {
    state.metarData[code] = await api(`/api/metar?station=${encodeURIComponent(code)}`);
  } catch (e) {
    state.metarData[code] = { station: code, raw: '', weather: null, error: e.message };
  } finally {
    delete state.metarPending[code];
  }
  $$(`[data-wx-slot="${code}"]`).forEach((slot) => {
    slot.innerHTML = weatherBoardHtml(state.metarData[code], code, slot.dataset.wxName || '');
  });
}

function weatherSlotHtml(icao, name) {
  const code = String(icao || '').trim().toUpperCase();
  if (!code) return '';
  if (!state.metarData[code]) ensureStationWeather(code);
  return `<div class="wx-slot" data-wx-slot="${esc(code)}" data-wx-name="${esc(name || '')}">${weatherBoardHtml(state.metarData[code], code, name || '')}</div>`;
}

/* ---------- My flight page (owner only) ---------- */

function myFlightsList() {
  return (state.flights || []).filter((f) => isMyFlight(f));
}
function rankOfFlight(f) {
  return ({ live: 0, upcoming: 1, completed: 2, cancelled: 3 }[f.status] ?? 1);
}
function flightDepartureMs(f) {
  const ms = Date.parse(f?.etd_utc || f?.filed_etd_utc || '');
  return Number.isFinite(ms) ? ms : Infinity;
}
function pickMyFlight() {
  // The active flight is always the EARLIEST of my flights that is still open — i.e. neither
  // completed nor cancelled. A later flight flagged live must never jump ahead of an earlier
  // flight that has not completed yet: running late for ZRH->BEG with the return BEG->ZRH
  // already filed keeps ZRH->BEG as My flight until it actually completes (or is cancelled).
  const open = myFlightsList()
    .filter((f) => f.status === 'live' || f.status === 'upcoming')
    .sort((a, b) => flightDepartureMs(a) - flightDepartureMs(b) || Number(a.id) - Number(b.id));
  return open[0] || null;
}

function myFlightWeatherCard(f, orig, destIata) {
  const ws = state.weatherSide === 'departure' ? 'departure' : 'arrival';
  return `
      <section class="fcard wx-card" data-card="weather">
        <header class="fcard-head">
          <h4>Weather</h4>
        </header>
        <div class="wx-stage">
          <div class="wx-pane${ws === 'arrival' ? ' is-active' : ''}" data-wx-pane="arrival">
            <div class="wx-pane-title"><span>Arrival</span> <b class="mono">${esc(f.dest.icao || '')}</b>${f.dest.name ? ` · ${esc(f.dest.name)}` : ''}</div>
            ${weatherSlotHtml(f.dest.icao || '', f.dest.city || f.dest.name || '')}
          </div>
          <div class="wx-pane${ws === 'departure' ? ' is-active' : ''}" data-wx-pane="departure">
            <div class="wx-pane-title"><span>Departure</span> <b class="mono">${esc(f.origin.icao || '')}</b>${f.origin.name ? ` · ${esc(f.origin.name)}` : ''}</div>
            ${weatherSlotHtml(f.origin.icao || '', f.origin.city || f.origin.name || '')}
          </div>
        </div>
      </section>`;
}

function renderFullRouteStrip(f) {
  const route = String(f.route || '').trim();
  return `
    <div class="mf-route-strip" title="Full filed route">
      <span class="mf-route-strip-label">Full route</span>
      <span class="mf-route-strip-text mono">${route ? esc(route) : '<span class="muted">No route filed</span>'}</span>
    </div>`;
}

function myFlightFormBusy() {
  const active = document.activeElement;
  const typing = Boolean(active && active.closest && active.closest('#myflight-page')
    && ['INPUT', 'SELECT', 'TEXTAREA'].includes(active.tagName));
  // Keep the page stable for a moment after any click/keypress inside My flight so a
  // background GSX/poll refresh can never swap the gate form out from under the pilot.
  return typing || state.mfMapHover || Date.now() < (state.mfHoldUntil || 0);
}

function nextAircraftLeg(f) {
  if (!f) return null;
  const reg = String(f.aircraft?.reg || '').toUpperCase();
  const filed = Date.parse(f.filed_etd_utc || f.etd_utc || '');
  if (!reg || !Number.isFinite(filed)) return null;
  return (state.flights || []).find((x) => x.id !== f.id
    && x.status !== 'cancelled'
    && String(x.aircraft?.reg || '').toUpperCase() === reg
    && Date.parse(x.filed_etd_utc || x.etd_utc || '') > filed) || null;
}

function previousOpenLegFor(f) {
  if (!f) return null;
  const reg = String(f.aircraft?.reg || '').toUpperCase();
  const filed = Date.parse(f.filed_etd_utc || f.etd_utc || '');
  if (!reg || !Number.isFinite(filed)) return null;
  return (state.flights || [])
    .map(withEffectiveStatus)
    .filter((x) => x.id !== f.id
      && ['live', 'upcoming'].includes(x.status)
      && String(x.aircraft?.reg || '').toUpperCase() === reg
      && Date.parse(x.filed_etd_utc || x.etd_utc || '') < filed)
    .sort((a, b) => Date.parse(b.filed_etd_utc || b.etd_utc || '') - Date.parse(a.filed_etd_utc || a.etd_utc || ''))[0] || null;
}

function closeTurnChoice() {
  $('#turn-choice-modal')?.classList.add('hidden');
}

function maybePromptTurnaround(f) {
  if (!f || state.editingId || !isMyFlight(f)) return;
  if (!['upcoming', 'live'].includes(f.status)) return;
  if (f.full_stop) return;
  if (nextAircraftLeg(f)) return;
  if (state.turnPromptFlight === f.id) return;
  state.turnPromptFlight = f.id;
  const modal = $('#turn-choice-modal');
  if (!modal) return;
  const sub = $('#turn-choice-sub');
  const body = $('#turn-choice-body');
  if (sub) sub.textContent = `${f.flight_number} ${f.origin.iata || f.origin.icao} → ${f.dest.iata || f.dest.icao} on ${f.aircraft?.reg || 'your aircraft'} has no return/next flight filed.`;
  if (body) {
    body.innerHTML = `
      <div class="tf-row"><span>Flight</span><b>${esc(f.flight_number)}</b></div>
      <div class="tf-row"><span>Aircraft</span><b>${esc(f.aircraft?.reg || 'N/A')}</b></div>
      <div class="tf-row"><span>Arrival</span><b>${esc(f.dest?.name || f.dest?.icao || '')} · ${esc(fmtZ(f.eta_utc))}</b></div>
      <div style="margin-top:4px" class="muted small">Planning a turnaround? Dispatch needs the actual return/next flight on <b>${esc(f.aircraft?.reg || 'this aircraft')}</b>. Choose <b>File return / next flight</b> to pre-fill and file it, or <b>No — full stop</b>. Dispatch will not anticipate a turnaround without a filed flight.</div>`;
  }
  modal.dataset.flightId = String(f.id);
  modal.classList.remove('hidden');
}

async function startReturnFlight(flight) {
  if (!flight) return;
  if (flight.status === 'cancelled') return;
  // If this flight was marked full stop, clear that so the newly filed return leg is planned.
  if (flight.full_stop) {
    try {
      await api(`/api/flights/${flight.id}`, { method: 'PATCH', body: JSON.stringify({ full_stop: false }) });
      await loadFlights();
    } catch (e) {
      toast(e.message);
      return;
    }
  }
  const current = findFlight(flight.id) || flight;
  const f = $('#flight-form').elements;
  const panel = $('#file-panel');
  if (panel) panel.open = true;
  const blockMin = Number(current.block_min) || 60;
  const turnMin = (current.turn?.early_turnaround
    ? (Number(current.turn?.base_turn_min || 0) + Number(current.turn?.outstation_extra_min || 0))
    : 0)
    || Number(current.turn?.min_turn)
    || Number(current.arrival_briefing?.turnaround?.min_turn)
    || Number(current.aircraft?.min_turn) || 45;
  const etaMs = Date.parse(current.eta_utc || current.filed_eta_utc || '');
  let depMs = Number.isFinite(etaMs) ? etaMs + turnMin * 60000 : Date.now() + 60 * 60000;
  depMs = Math.ceil(depMs / 300000) * 300000;
  const depIso = new Date(depMs).toISOString();
  resetForm({ aircraft: current.aircraft?.reg || '', origin: current.dest.icao, date: depIso.slice(0, 10) });
  const airlineCode = String(current.airline?.icao || '').toUpperCase();
  if (airlineCode && f.airline) setSelectValue(f.airline, airlineCode);
  refreshFleetSelects();
  if (current.aircraft?.reg) setSelectValue(f.aircraft, current.aircraft.reg);
  f.flight_number.value = '';
  if (f.dep_gate) f.dep_gate.value = '';
  if (f.callsign) { f.callsign.value = ''; f.callsign.dataset.autoCallsign = '1'; }
  f.date.value = depIso.slice(0, 10);
  f.etd_local.value = depIso.slice(11, 16);
  setBlockTime(blockMin);
  setAirportPicker('origin', current.dest.icao, current.dest, { desiredRunway: '' });
  setAirportPicker('dest', current.origin.icao, current.origin, { desiredRunway: '' });
  setAirportPicker('alternate', '', null);
  updateCallsignPlaceholder();
  updateTypeField();
  updateEtdHint();
  updateFormMode();
  setTab('flightplan');
  requestAnimationFrame(() => {
    $('#file-panel')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    $('#f-flight-number')?.focus({ preventScroll: true });
  });
  toast(`${current.dest.iata || current.dest.icao} → ${current.origin.iata || current.origin.icao} return form ready on ${current.aircraft?.reg || 'the same aircraft'} · file it to plan the turnaround`, 'ok');
}

async function answerTurnChoice(choice) {
  const modal = $('#turn-choice-modal');
  const fid = Number(modal?.dataset.flightId || 0);
  if (!fid) return;
  const flight = findFlight(fid);
  closeTurnChoice();
  if (choice === 'file_return') {
    await startReturnFlight(flight);
    return;
  }
  try {
    const data = await api(`/api/flights/${fid}`, { method: 'PATCH', body: JSON.stringify({ full_stop: true }) });
    if (data.cloud_error) toast(`Cloud sync: ${data.cloud_error}`);
    await loadFlights();
    const host = $('#myflight-page');
    if (host) host.dataset.rendered = '0';
    renderMyFlightPage();
    toast(`${flight?.flight_number || 'Flight'} set as FULL STOP - no turnaround planned`, 'ok');
  } catch (e) {
    toast(e.message);
  }
}

function mfValueOr(value, fallback = 'N/A') {
  return value === null || value === undefined || String(value).trim() === '' ? fallback : String(value);
}

function mfDetailItem(label, value, cls = '') {
  return `<div class="mf-detail-item"><span>${esc(label)}</span><b class="${cls}">${esc(mfValueOr(value))}</b></div>`;
}

function mfBriefNum(value, unit = '') {
  const n = Number(value);
  if (value === null || value === undefined || value === '' || !Number.isFinite(n)) return 'N/A';
  const text = Math.abs(n) >= 100 ? Math.round(n).toLocaleString('en-US') : (Math.round(n * 10) / 10).toLocaleString('en-US');
  return unit ? `${text} ${unit}` : text;
}

function mfHms(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h > 0 ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m ${String(sec).padStart(2, '0')}s`;
}

function mfStat(label, value, sub = '') {
  return `<div class="mf-detail-item mf-brief-stat"><span>${esc(label)}</span><b>${esc(mfValueOr(value))}</b>${sub ? `<small>${esc(sub)}</small>` : ''}</div>`;
}

function mfPerfNum(value, unit = '') {
  const n = Number(value);
  if (value === null || value === undefined || value === '' || !Number.isFinite(n)) return 'N/A';
  const text = Math.abs(n) >= 1000 ? Math.round(n).toLocaleString('en-US') : String(Math.round(n * 10) / 10);
  return unit ? `${text} ${unit}` : text;
}

function mfPerfSpeed(value) {
  const n = Number(value);
  if (value === null || value === undefined || value === '' || !Number.isFinite(n)) return 'N/A';
  return String(Math.round(n));
}

function mfPerfWind(dir, speed) {
  const d = Number(dir), s = Number(speed);
  if (dir == null || speed == null || !Number.isFinite(d) || !Number.isFinite(s)) return 'N/A';
  return `${String(Math.round(d)).padStart(3, '0')}\u00b0 / ${Math.round(s)} kt`;
}

function mfPerfHeading(active, initial) {
  if (!state.detailOpen) state.detailOpen = {};
  if (state.detailOpen[initial] === undefined) state.detailOpen[initial] = true;
  return `<details class="fcard mf-detail-card fdrop" data-sec="${initial}"${state.detailOpen[initial] ? ' open' : ''}>
    <summary class="mf-perf-summary"><h4>${active}</h4><span class="drop-chev">&#9662;</span></summary>
    <div class="mf-perf-body">`;
}

function renderMyFlightPerfView(f, side) {
  const perf = f.ofp_plan?.perf || null;
  const isDep = side !== 'arrival';
  const data = perf ? (isDep ? perf.takeoff : perf.landing) : null;
  const cond = data?.conditions || {};
  const runways = Array.isArray(data?.runways) ? data.runways : [];
  const unit = f.ofp_plan?.briefing?.units || (String(f.simbrief_params?.pounds || '0') === '1' ? 'lbs' : 'kg');
  const ap = isDep ? f.origin : f.dest;
  const apName = isDep ? (f.ofp_plan?.briefing?.origin?.name || ap?.name || '') : (f.ofp_plan?.briefing?.dest?.name || ap?.name || '');
  const refreshBtn = `<button type="button" class="btn tiny ghost" data-ofp-refresh="${f.id}" title="Recalculate the SimBrief OFP performance for this flight">Refresh from SimBrief</button>`;
  const toolsBtn = `<button type="button" class="btn tiny ghost" data-open-simbrief-tools title="Open SimBrief Performance &amp; Tools inside Dispatch for custom takeoff/landing calculations">SimBrief Performance &amp; Tools</button>`;
  const title = isDep ? 'Takeoff performance' : 'Landing performance';
  if (!data || (!cond.airport && !runways.length) || (!isDep && !data.dry && !data.wet && !runways.length)) {
    return `<div class="mf-section-view mf-perf2">
      <header class="perf2-head">
        <div><span class="mf-perf-eyebrow">${isDep ? 'DEPARTURE PERFORMANCE' : 'ARRIVAL PERFORMANCE'} \u00b7 ${esc(ap?.icao || '')}</span><h2>${esc(title)}</h2><p class="perf2-sub">${esc(apName || '')}</p></div>
        <div class="perf2-actions">${toolsBtn}${refreshBtn}</div>
      </header>
      <section class="perf2-section perf2-empty"><p>No SimBrief performance data on file for this flight.</p><p class="muted small">Generate the OFP on SimBrief for this flight, then press <b>Refresh from SimBrief</b>. Dispatch reads SimBrief's exact takeoff and landing performance (V-speeds, flex/thrust, runway lengths and landing distances).</p></section>
    </div>`;
  }
  const plannedId = String(cond.runway || runways[0]?.id || '');
  const pickKey = `${f.id}:${side}`;
  let selectedId = String((state.mfPerfPick || {})[pickKey] || plannedId || runways[0]?.id || '');
  if (!runways.some((r) => String(r.id) === selectedId)) selectedId = plannedId;
  const selected = runways.find((r) => String(r.id) === selectedId) || runways[0] || {};
  const surface = String(cond.surface || '').toLowerCase();
  const landingDist = isDep ? null : ((surface.includes('wet') || surface.includes('ice') || surface.includes('snow')) && data.wet ? data.wet : (data.dry || data.wet || {}));
  const rwyButtons = runways.map((r) => {
    const id = String(r.id || '');
    const isSel = id === selectedId;
    const isPlan = id === plannedId;
    return `<button type="button" class="perf2-rwy-btn${isSel ? ' active' : ''}${isPlan ? ' planned' : ''}" data-mf-perf-runway="${isDep ? 'departure' : 'arrival'}" data-runway="${esc(id)}" title="${isPlan ? 'SimBrief planned runway' : 'Show SimBrief data for this runway'}">
      <b class="mono">RWY ${esc(id)}</b>${isPlan ? '<small>PLANNED</small>' : ''}</button>`;
  }).join('');
  const row = (label, value) => `<div class="perf2-row"><span>${esc(label)}</span><b class="mono">${esc(value)}</b></div>`;
  const windTxt = `${selected.headwind_kt != null && Number(selected.headwind_kt) >= 0 ? 'HW' : 'TW'} ${Math.abs(Number(selected.headwind_kt) || 0)} kt \u00b7 XW ${Math.abs(Number(selected.crosswind_kt) || 0)} kt`;
  const windDir = mfPerfWind(cond.wind_dir, cond.wind_kt);
  const tempTxt = cond.temp_c != null ? `${mfPerfNum(cond.temp_c)}\u00b0C` : 'N/A';
  const altimTxt = cond.altimeter ? `${cond.altimeter} inHg` : 'N/A';
  const courseTxt = selected.mag_course ? `${selected.mag_course}\u00b0` : 'N/A';
  const ilsTxt = selected.ils ? `${selected.ils} MHz` : 'N/A';
  let metrics = '';
  let conditionRows = '';
  let runwayRows = '';
  let configRows = '';
  let landingTable = '';
  if (isDep) {
    metrics = [
      ['V1', mfPerfSpeed(selected.v1), 'Decision speed'],
      ['VR', mfPerfSpeed(selected.vr), 'Rotate'],
      ['V2', mfPerfSpeed(selected.v2), 'Takeoff safety'],
      ['Flap', selected.flap || 'N/A', 'Takeoff setting'],
      ['Thrust', selected.thrust || 'N/A', 'Derated / TO'],
      ['Flex temp', selected.flex_temp != null ? `${mfPerfNum(selected.flex_temp)}\u00b0C` : 'N/A', selected.max_temp != null ? `Max ${mfPerfNum(selected.max_temp)}\u00b0C` : 'Assumed temp'],
    ].map(([label, value, sub]) => `<div class="perf2-metric"><span>${esc(label)}</span><b class="mono">${esc(value)}</b><small>${esc(sub)}</small></div>`).join('');
    conditionRows = [
      row('Takeoff weight', mfPerfNum(cond.weight, unit)),
      row('Wind', windDir),
      row('Temperature', tempTxt),
      row('Altimeter', altimTxt),
      row('Surface', String(cond.surface || 'N/A').toUpperCase()),
      row('Planned runway', plannedId ? `RWY ${plannedId}` : 'N/A'),
      row('Runway wind', windTxt),
      row('Field elevation / slope', `${mfPerfNum(selected.elev_ft, 'ft')} / ${selected.gradient != null ? mfPerfNum(selected.gradient) + '%' : 'N/A'}`),
    ].join('');
    runwayRows = [
      row('TORA', mfPerfNum(selected.tora_ft, 'ft')),
      row('TODA', mfPerfNum(selected.toda_ft, 'ft')),
      row('ASDA', mfPerfNum(selected.asda_ft, 'ft')),
      row('LDA', mfPerfNum(selected.lda_ft, 'ft')),
      row('Runway length', mfPerfNum(selected.length_ft, 'ft')),
      row('Magnetic course', courseTxt),
      row('ILS / LOC', ilsTxt),
      row('Accelerate-stop / V1', mfPerfNum(selected.dist_decide, 'ft')),
      row('Accelerate-reject', mfPerfNum(selected.dist_reject, 'ft')),
      row('Continue distance', mfPerfNum(selected.dist_continue, 'ft')),
      row('Stop margin', mfPerfNum(selected.dist_margin, 'ft')),
    ].join('');
    configRows = [
      row('Flap setting', selected.flap || 'N/A'),
      row('Thrust setting', selected.thrust || 'N/A'),
      row('Flex temperature', selected.flex_temp != null ? `${mfPerfNum(selected.flex_temp)}\u00b0C` : 'N/A'),
      row('Max temperature', selected.max_temp != null ? `${mfPerfNum(selected.max_temp)}\u00b0C` : 'N/A'),
      row('Bleed', selected.bleed || 'N/A'),
      row('Anti-ice', selected.anti_ice || 'N/A'),
      row('Max takeoff weight', mfPerfNum(selected.max_weight, unit)),
      row('Limit code', selected.limit_code || 'N/A'),
      row('Thrust value', [selected.thrust_value, selected.thrust_id].filter(Boolean).join(' ') || 'N/A'),
    ].join('');
  } else {
    const vref = landingDist?.vref ?? data.dry?.vref ?? data.wet?.vref ?? selected.vref;
    metrics = [
      ['VREF', mfPerfSpeed(vref), `${String(cond.flap || landingDist?.flap || 'Landing')} flap`],
      ['Dry factored', mfPerfNum(data.dry?.factored_ft), 'ft'],
      ['Wet factored', mfPerfNum(data.wet?.factored_ft), 'ft'],
      ['LDA', mfPerfNum(selected.lda_ft), 'ft available'],
      ['Flap', cond.flap || landingDist?.flap || 'N/A', 'Landing setting'],
      ['Surface', String(cond.surface || 'N/A').toUpperCase(), 'Runway condition'],
    ].map(([label, value, sub]) => `<div class="perf2-metric"><span>${esc(label)}</span><b class="mono">${esc(value)}</b><small>${esc(sub)}</small></div>`).join('');
    conditionRows = [
      row('Landing weight', mfPerfNum(cond.weight, unit)),
      row('Wind', windDir),
      row('Temperature', tempTxt),
      row('Altimeter', altimTxt),
      row('Surface', String(cond.surface || 'N/A').toUpperCase()),
      row('Planned runway', plannedId ? `RWY ${plannedId}` : 'N/A'),
      row('Landing flap', cond.flap || selected.flap || 'N/A'),
      row('Runway wind', windTxt),
    ].join('');
    runwayRows = [
      row('LDA', mfPerfNum(selected.lda_ft, 'ft')),
      row('TORA', mfPerfNum(selected.tora_ft, 'ft')),
      row('TODA', mfPerfNum(selected.toda_ft, 'ft')),
      row('ASDA', mfPerfNum(selected.asda_ft, 'ft')),
      row('Runway length', mfPerfNum(selected.length_ft, 'ft')),
      row('Elevation / slope', `${mfPerfNum(selected.elev_ft, 'ft')} / ${selected.gradient != null ? mfPerfNum(selected.gradient) + '%' : 'N/A'}`),
      row('Magnetic course', courseTxt),
      row('ILS / LOC', ilsTxt),
    ].join('');
    configRows = [
      row('Planned landing weight', mfPerfNum(cond.weight, unit)),
      row('Landing flap', cond.flap || 'N/A'),
      row('Selected landing distance', landingDist === data.wet ? 'Wet' : (landingDist === data.dry ? 'Dry' : 'N/A')),
      row('VREF (selected)', mfPerfNum(landingDist?.vref, 'kt')),
      row('Max landing weight dry', mfPerfNum(selected.max_weight_dry, unit)),
      row('Max landing weight wet', mfPerfNum(selected.max_weight_wet, unit)),
    ].join('');
    const dCell = (v, unitTxt = '') => (v == null || v === '' ? '\u2014' : mfPerfNum(v, unitTxt));
    landingTable = `<section class="perf2-section">
      <div class="perf2-section-head"><h3>Landing distance \u2014 runway ${esc(selectedId)}</h3><span>SimBrief TLR \u00b7 ${esc(unit)}</span></div>
      <div class="mf-wp-table-wrap perf2-table-wrap">
        <table class="mf-wp-table perf2-table perf2-dist-table">
          <thead><tr><th>Landing data</th><th>Dry runway</th><th>Wet runway</th></tr></thead>
          <tbody>
            <tr><td>Landing weight</td><td class="mono">${esc(dCell(data.dry?.weight, unit))}</td><td class="mono">${esc(dCell(data.wet?.weight, unit))}</td></tr>
            <tr><td>Flap</td><td class="mono">${esc(data.dry?.flap || '\u2014')}</td><td class="mono">${esc(data.wet?.flap || '\u2014')}</td></tr>
            <tr><td>Brake setting</td><td class="mono">${esc(data.dry?.brake || '\u2014')}</td><td class="mono">${esc(data.wet?.brake || '\u2014')}</td></tr>
            <tr><td>Reverser credit</td><td class="mono">${esc(data.dry?.reverser || '\u2014')}</td><td class="mono">${esc(data.wet?.reverser || '\u2014')}</td></tr>
            <tr><td>VREF</td><td class="mono">${esc(dCell(data.dry?.vref, 'kt'))}</td><td class="mono">${esc(dCell(data.wet?.vref, 'kt'))}</td></tr>
            <tr><td>Actual landing distance</td><td class="mono">${esc(dCell(data.dry?.actual_ft, 'ft'))}</td><td class="mono">${esc(dCell(data.wet?.actual_ft, 'ft'))}</td></tr>
            <tr><td>Factored landing distance</td><td class="mono">${esc(dCell(data.dry?.factored_ft, 'ft'))}</td><td class="mono">${esc(dCell(data.wet?.factored_ft, 'ft'))}</td></tr>
            <tr><td>Runway length available (LDA)</td><td class="mono" colspan="2">${esc(dCell(selected.lda_ft, 'ft'))}</td></tr>
          </tbody>
        </table>
      </div>
    </section>`;
  }
  const rwyTableRows = runways.map((r) => {
    const id = String(r.id || '');
    const isSel = id === selectedId;
    const isPlan = id === plannedId;
    const cls = `${isSel ? 'selected' : ''}${isPlan ? ' planned' : ''}`;
    const btn = `<button type="button" class="perf2-rwy-link" data-mf-perf-runway="${isDep ? 'departure' : 'arrival'}" data-runway="${esc(id)}"><b class="mono">RWY ${esc(id)}</b>${isPlan ? ' <em>PLAN</em>' : ''}</button>`;
    if (isDep) {
      return `<tr class="${cls}">
        <td>${btn}</td>
        <td class="mono">${esc(mfPerfNum(r.tora_ft))}</td><td class="mono">${esc(mfPerfNum(r.toda_ft))}</td><td class="mono">${esc(mfPerfNum(r.asda_ft))}</td><td class="mono">${esc(mfPerfNum(r.lda_ft))}</td>
        <td class="mono">${esc(mfPerfNum(r.elev_ft))}</td>
        <td class="mono">${esc(mfPerfSpeed(r.v1))} / ${esc(mfPerfSpeed(r.vr))} / ${esc(mfPerfSpeed(r.v2))}</td>
        <td class="mono">${esc(r.flap || '-')}</td>
        <td class="mono">${r.flex_temp != null ? esc(mfPerfNum(r.flex_temp)) + '\u00b0C' : '-'}</td>
        <td class="mono">${esc(mfPerfNum(r.max_weight))}</td>
      </tr>`;
    }
    return `<tr class="${cls}">
      <td>${btn}</td>
      <td class="mono">${esc(mfPerfNum(r.lda_ft))}</td><td class="mono">${esc(mfPerfNum(r.length_ft))}</td><td class="mono">${esc(mfPerfNum(r.elev_ft))}</td>
      <td class="mono">${esc(String(r.headwind_kt != null && Number(r.headwind_kt) >= 0 ? 'HW' : 'TW'))} ${esc(Math.abs(Number(r.headwind_kt) || 0))} / XW ${esc(Math.abs(Number(r.crosswind_kt) || 0))}</td>
      <td class="mono">${r.ils ? esc(r.ils) : '-'}</td>
      <td class="mono">${esc(mfPerfNum(r.max_weight_dry))}</td>
      <td class="mono">${esc(mfPerfNum(r.max_weight_wet))}</td>
    </tr>`;
  }).join('');
  return `<div class="mf-section-view mf-perf2">
    <header class="perf2-head">
      <div><span class="mf-perf-eyebrow">${isDep ? 'DEPARTURE PERFORMANCE' : 'ARRIVAL PERFORMANCE'} \u00b7 ${esc(ap?.icao || cond.airport || '')}</span><h2>${esc(title)}</h2><p class="perf2-sub">${esc(apName || '')} \u00b7 SimBrief TLR \u00b7 exact OFP performance</p></div>
      <div class="perf2-actions">${toolsBtn}${refreshBtn}</div>
    </header>
    <div class="perf2-metrics">${metrics}</div>
    <section class="perf2-section">
      <div class="perf2-section-head"><h3>Runway selection</h3><span>SimBrief planned RWY ${esc(plannedId)} highlighted</span></div>
      <div class="perf2-rwy-list">${rwyButtons}</div>
    </section>
    <div class="perf2-grid">
      <section class="perf2-section"><div class="perf2-section-head"><h3>Conditions</h3></div><div class="perf2-rows">${conditionRows}</div></section>
      <section class="perf2-section"><div class="perf2-section-head"><h3>Runway ${esc(selectedId)}</h3><span>Distances in feet</span></div><div class="perf2-rows">${runwayRows}</div></section>
    </div>
    ${landingTable}
    <section class="perf2-section"><div class="perf2-section-head"><h3>${isDep ? 'Takeoff configuration' : 'Landing configuration'}</h3><span>Runway ${esc(selectedId)}</span></div><div class="perf2-rows perf2-rows-2">${configRows}</div></section>
    <section class="perf2-section" id="perf-rwy-table">
      <div class="perf2-section-head"><h3>All runways</h3><span>${runways.length} runways \u00b7 click a runway to select it above</span></div>
      <div class="mf-wp-table-wrap perf2-table-wrap">
        <table class="mf-wp-table perf2-table">
          <thead><tr>${isDep
            ? '<th>Runway</th><th>TORA ft</th><th>TODA ft</th><th>ASDA ft</th><th>LDA ft</th><th>Elev ft</th><th>V1 / VR / V2</th><th>Flap</th><th>Flex</th><th>Max weight</th>'
            : '<th>Runway</th><th>LDA ft</th><th>Length ft</th><th>Elev ft</th><th>Head / crosswind kt</th><th>ILS</th><th>Max dry</th><th>Max wet</th>'}</tr></thead>
          <tbody>${rwyTableRows}</tbody>
        </table>
      </div>
    </section>
    <p class="perf2-note">All speeds, weights and distances are SimBrief's TLR calculations for this OFP. Select another runway to view its performance; press <b>Refresh from SimBrief</b> after changing the plan.</p>
  </div>`;
}
function openSimbriefTools() {
  const modal = $('#simbrief-tools-modal');
  const frame = $('#simbrief-tools-frame');
  const loading = $('#simbrief-tools-loading');
  if (!modal || !frame) return;
  if (!frame.dataset.loaded) {
    frame.dataset.loaded = '1';
    if (loading) loading.hidden = false;
    frame.src = 'https://dispatch.simbrief.com/tools';
  }
  modal.classList.remove('hidden');
}

function closeSimbriefTools() {
  const modal = $('#simbrief-tools-modal');
  const frame = $('#simbrief-tools-frame');
  modal?.classList.add('hidden');
  if (frame) {
    frame.dataset.loaded = '0';
    frame.src = 'about:blank';
  }
}

// Refresh OFP: ask SimBrief for the OFP matching this flight. When it matches, the WHOLE
// OFP is reloaded (route, navlog plan, briefing, PERF/weights, gates/NOTAM data) without
// opening SimBrief; if SimBrief has no matching OFP the current one is left untouched.
async function refreshOfpPerf(fid) {
  if (!fid || state.planFetch[fid]) return;
  state.planFetch[fid] = true;
  try {
    const data = await api(`/api/flights/${fid}/import-simbrief`, { method: 'POST' });
    if (data.cloud_error) toast(`Cloud sync: ${data.cloud_error}`);
    await loadFlights();
    const host = $('#myflight-page');
    if (host) host.dataset.rendered = '0';
    renderMyFlightPage();
    if (data.release_voided) {
      toast('SimBrief OFP reloaded - the route changed, release voided: review and sign again');
    }
    toast('SimBrief OFP refreshed - whole OFP reloaded (route, navlog, briefing & PERF)', 'ok');
  } catch (e) {
    toast(`SimBrief OFP refresh failed (kept the current OFP): ${e.message}`, 'error');
  } finally {
    delete state.planFetch[fid];
  }
}

// ---------- My flight: clean SimBrief OFP briefing + departure/arrival weather boxes ----------

function mfBriefVal(value, unit = '') {
  const text = mfBriefNum(value, unit);
  return text === 'N/A' ? '' : text;
}

function mfDurSec(seconds) {
  const s = Number(seconds);
  if (!Number.isFinite(s) || s <= 0) return '';
  return mfHms(s).replace(/ 00s$/, '');
}

function mfOfpRow(label, value, sub = '') {
  const text = value === null || value === undefined ? '' : String(value).trim();
  if (!text || text === 'N/A') return '';
  return `<div class="mf-ofp-row"><dt>${esc(label)}</dt><dd><b>${esc(text)}</b>${sub ? `<small>${esc(sub)}</small>` : ''}</dd></div>`;
}

function mfOfpGroup(title, rows) {
  const html = rows.filter(Boolean).join('');
  if (!html) return '';
  return `<section class="mf-ofp-group"><h5>${esc(title)}</h5><dl>${html}</dl></section>`;
}

// SimBrief OFP briefing in four clean categories (Flight, Fuel, Weights, Route & times).
// Only values that actually exist in the imported OFP are shown; filed values are used
// as a fallback for the basic flight fields when no OFP briefing is available yet.
function renderOfpBriefingCard(f) {
  const plan = f?.ofp_plan && typeof f.ofp_plan === 'object' ? f.ofp_plan : {};
  const b = plan.briefing && typeof plan.briefing === 'object' ? plan.briefing : null;
  const hasAny = Boolean(b || f?.cost_index || f?.pax != null || f?.flight_level || f?.block_min);
  if (!hasAny) return '';
  const fuel = b?.fuel || {};
  const w = b?.weights || {};
  const tm = b?.times || {};
  const unit = b?.units === 'lbs' ? 'lbs' : 'kg';
  const cruiseFt = Number(b?.cruise_alt_ft);
  const cruiseTxt = Number.isFinite(cruiseFt) && cruiseFt > 0
    ? `FL${Math.round(cruiseFt / 100)} · ${Math.round(cruiseFt).toLocaleString('en-US')} ft`
    : (f?.flight_level || '');
  const speedTxt = [
    b?.cruise_mach ? `Mach ${String(b.cruise_mach).replace(/^\./, '0.')}` : '',
    b?.cruise_tas_kt ? `${Math.round(Number(b.cruise_tas_kt))} kt TAS` : '',
  ].filter(Boolean).join(' · ');
  const rulesTxt = [b?.flight_rules, b?.flight_type].filter(Boolean).join(' · ');
  const sidStarTxt = [b?.sid, b?.star].filter(Boolean).join(' · ');
  const altn = b?.alternate && typeof b.alternate === 'object'
    ? (b.alternate.icao || b.alternate.iata || '')
    : String(b?.alternate || f?.alternate || '');
  const stepTxt = Array.isArray(b?.stepclimb) && b.stepclimb.length
    ? b.stepclimb.map((s) => (typeof s === 'object' ? (s.text || s.altitude || s.to || '') : String(s))).filter(Boolean).join(' · ')
    : '';
  const windDir = Number(b?.avg_wind_dir), windKt = Number(b?.avg_wind_kt), windComp = Number(b?.avg_wind_comp_kt);
  const windTxt = [
    Number.isFinite(windDir) && b?.avg_wind_dir != null ? `${String(Math.round(windDir)).padStart(3, '0')}\u00b0` : '',
    Number.isFinite(windKt) && b?.avg_wind_kt != null ? `${Math.round(windKt)} kt` : '',
    Number.isFinite(windComp) && b?.avg_wind_comp_kt != null ? `component ${windComp > 0 ? '+' : ''}${Math.round(windComp)} kt` : '',
  ].filter(Boolean).join(' / ');
  const paxRaw = b?.passengers ?? b?.pax_actual ?? w.pax_count ?? f?.pax;
  const bagsTxt = w.bag_count != null ? `${mfBriefNum(w.bag_count)} bags` : '';
  const cargoTxt = w.cargo != null ? `Cargo ${mfBriefVal(w.cargo, unit)}` : '';
  const maxTxt = (v) => (v != null ? `Max ${mfBriefVal(v, unit)}` : '');
  const reserveTxt = mfDurSec(tm.reserve_s);
  const schedEnr = mfDurSec(tm.sched_enroute_s);
  const blockTxt = b ? mfDurSec(tm.block_s) : (f?.block_min ? fmtFlightMinutes(f.block_min) : '');

  const flightRows = [
    mfOfpRow('Rules / type', rulesTxt),
    mfOfpRow('Cruise', cruiseTxt),
    mfOfpRow('Speed', speedTxt),
    mfOfpRow('Cost index', (b?.cost_index ?? f?.cost_index) !== '' ? String(b?.cost_index ?? f?.cost_index ?? '') : ''),
    mfOfpRow('SID / STAR', sidStarTxt),
    mfOfpRow('Alternate', altn),
    mfOfpRow('Endurance', mfDurSec(tm.endurance_s), reserveTxt ? `Reserve ${reserveTxt}` : ''),
    mfOfpRow('Step climb', stepTxt),
  ];
  const fuelRows = [
    mfOfpRow('Ramp', mfBriefVal(fuel.ramp, unit)),
    mfOfpRow('Taxi', mfBriefVal(fuel.taxi, unit)),
    mfOfpRow('Takeoff', mfBriefVal(fuel.takeoff, unit), fuel.min_takeoff != null ? `Min ${mfBriefVal(fuel.min_takeoff, unit)}` : ''),
    mfOfpRow('Trip', mfBriefVal(fuel.trip ?? b?.total_burn, unit), fuel.avg_flow != null ? `Avg ${mfBriefVal(fuel.avg_flow, `${unit}/h`)}` : ''),
    mfOfpRow('Contingency', mfBriefVal(fuel.contingency, unit)),
    mfOfpRow('Alternate fuel', mfBriefVal(fuel.alternate, unit)),
    mfOfpRow('Reserve', mfBriefVal(fuel.reserve, unit), reserveTxt ? `${reserveTxt} at avg flow` : ''),
    mfOfpRow('Landing', mfBriefVal(fuel.landing, unit)),
  ];
  const weightRows = [
    mfOfpRow('Passengers', mfBriefVal(paxRaw), bagsTxt),
    mfOfpRow('Payload', mfBriefVal(w.payload, unit), cargoTxt),
    mfOfpRow('OEW', mfBriefVal(w.oew, unit)),
    mfOfpRow('ZFW', mfBriefVal(w.est_zfw, unit), maxTxt(w.max_zfw)),
    mfOfpRow('TOW', mfBriefVal(w.est_tow, unit), maxTxt(w.max_tow)),
    mfOfpRow('LDW', mfBriefVal(w.est_ldw, unit), maxTxt(w.max_ldw)),
  ];
  const routeRows = [
    mfOfpRow('Route distance', mfBriefVal(b?.route_distance_nm, 'nm')),
    mfOfpRow('Air distance', mfBriefVal(b?.air_distance_nm, 'nm')),
    mfOfpRow('Great circle', mfBriefVal(b?.gc_distance_nm, 'nm')),
    mfOfpRow('Avg wind', windTxt),
    mfOfpRow('Taxi out', mfDurSec(tm.taxi_out_s ?? plan.taxi_out_s)),
    mfOfpRow('Enroute', mfDurSec(tm.enroute_s), schedEnr ? `Sched ${schedEnr}` : ''),
    mfOfpRow('Taxi in', mfDurSec(tm.taxi_in_s ?? plan.taxi_in_s)),
    mfOfpRow('Block time', blockTxt),
  ];
  const groups = [
    mfOfpGroup('Flight', flightRows),
    mfOfpGroup('Fuel', fuelRows),
    mfOfpGroup('Weights', weightRows),
    mfOfpGroup('Route & times', routeRows),
  ].filter(Boolean).join('');
  const meta = `${b?.airline || f.airline?.name || 'Flight plan'}${b ? ` · weights in ${unit}` : ' · filed values'}`;
  return `
    <section class="fcard ops-box mf-ofp-card" data-card="ofp-briefing">
      <header class="fcard-head">
        <h4>SimBrief OFP</h4>
        <span class="fcard-meta">${esc(meta)}</span>
      </header>
      ${groups ? `<div class="mf-ofp-groups">${groups}</div>` : '<p class="muted small mf-ofp-empty">No SimBrief OFP briefing imported yet. Import or generate the OFP to fill fuel, weights, winds and detailed planning data.</p>'}
      ${!b && groups ? '<p class="muted small mf-ofp-empty">Basic filed values shown. Import the SimBrief OFP for fuel, weights, winds and detailed planning data.</p>' : ''}
      <footer class="mf-ofp-links">${renderOfpLinks(f)}</footer>
    </section>`;
}

// Detailed route spot (SimBrief navlog) placed lower in the Flight plan & operations
// section instead of the plain full-route strip at the top of My flight. Compact table:
// waypoint, via, distance, planned altitude, planned GS, wind and OAT. No bubbles.
function renderRouteBriefingCard(f) {
  const plan = f?.ofp_plan && typeof f.ofp_plan === 'object' ? f.ofp_plan : {};
  const b = plan.briefing && typeof plan.briefing === 'object' ? plan.briefing : null;
  const route = String(b?.route || b?.route_ifps || f?.route || '').trim();
  const fixes = (Array.isArray(plan.fixes) ? plan.fixes : [])
    .filter((x) => x && typeof x === 'object' && String(x.id || '').trim());
  if (!route && !fixes.length) return '';
  const fmtAlt = (v) => {
    const n = Number(v);
    if (v === null || v === undefined || v === '' || !Number.isFinite(n)) return '\u2014';
    if (n >= 18000) return `FL${Math.round(n / 100)}`;
    return `${Math.round(n).toLocaleString('en-US')} ft`;
  };
  const fmtWind = (wd, ws) => {
    const d = Number(wd), s = Number(ws);
    if (wd == null || ws == null || !Number.isFinite(d) || !Number.isFinite(s)) return '\u2014';
    return `${String(Math.round(d)).padStart(3, '0')}\u00b0 / ${Math.round(s)} kt`;
  };
  const fmtOat = (v) => {
    const n = Number(v);
    if (v === null || v === undefined || v === '' || !Number.isFinite(n)) return '\u2014';
    return `${Math.round(n)}\u00b0C`;
  };
  const fmtDist = (v) => {
    const n = Number(v);
    if (v === null || v === undefined || v === '' || !Number.isFinite(n)) return '\u2014';
    return Number.isInteger(n) ? `${n} nm` : `${n.toFixed(1)} nm`;
  };
  const rows = fixes.map((x) => {
    const gs = Number(x.gs);
    const speedTxt = x.gs != null && Number.isFinite(gs) ? `${Math.round(gs)} kt` : '\u2014';
    const altTxt = fmtAlt(x.alt);
    const viaTxt = String(x.via || '').trim() || 'DCT';
    const stage = String(x.st || '').trim();
    return `<tr>
      <td class="mono mf-route-wp">${esc(String(x.id || ''))}</td>
      <td class="mono">${esc(viaTxt)}</td>
      <td class="mono num">${esc(fmtDist(x.d))}</td>
      <td class="mono num" title="${esc(altTxt === '\u2014' ? 'No planned altitude' : altTxt)}">${esc(altTxt)}</td>
      <td class="mono num">${esc(speedTxt)}</td>
      <td class="mono num">${esc(fmtWind(x.wd, x.ws))}</td>
      <td class="mono num">${esc(fmtOat(x.oat))}</td>
    </tr>`;
  }).join('');
  const metaBits = [];
  if (b?.route_distance_nm != null) metaBits.push(`${mfBriefNum(b.route_distance_nm)} nm`);
  const cruiseFt = Number(b?.cruise_alt_ft);
  if (Number.isFinite(cruiseFt) && cruiseFt > 0) metaBits.push(`FL${Math.round(cruiseFt / 100)}`);
  if (b?.cruise_mach) metaBits.push(`Mach ${String(b.cruise_mach).replace(/^\./, '0.')}`);
  if (fixes.length) metaBits.push(`${fixes.length} waypoints`);
  return `
    <section class="fcard mf-route-card" data-card="route-briefing">
      <header class="fcard-head">
        <h4>Planned route &amp; navlog</h4>
        <span class="fcard-meta">${esc(metaBits.join(' \u00b7 ') || 'Filed route')}</span>
      </header>
      ${route ? `<div class="mf-route-line"><span class="mf-route-label">Planned route</span><span class="mf-route-text mono">${esc(route)}</span></div>` : ''}
      ${fixes.length ? `
      <div class="mf-route-table-wrap" tabindex="0" aria-label="SimBrief route navlog with planned altitude and speed">
        <table class="mf-route-table">
          <thead><tr>
            <th>Waypoint</th><th>Via</th><th class="num">Dist</th><th class="num">Plan alt</th><th class="num">Plan GS</th><th class="num">Wind</th><th class="num">OAT</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>` : `<p class="muted small mf-route-empty">No SimBrief navlog fixes on file yet. Generate or import the OFP to see planned altitude, speed, wind and OAT for every waypoint.</p>`}
      <p class="mf-route-note muted small">Planned values only &mdash; from the SimBrief OFP briefing / navlog; they do not update with live tracking.${b?.stepclimb ? ` Step climb: ${esc(Array.isArray(b.stepclimb) ? b.stepclimb.join(' \u00b7 ') : String(b.stepclimb))}.` : ''}</p>
    </section>`;
}

// One box per airport side: weather + airport facts + runways/ILS/NOTAMs. Replaces the
// old single weather card that swapped between departure and arrival.
function renderAirportWeatherBox(f, side) {
  const isArr = side === 'arrival';
  const ap = isArr ? (f.dest || {}) : (f.origin || {});
  const icao = String(ap.icao || '').trim().toUpperCase();
  if (!icao) return '';
  const iata = ap.iata || icao;
  const briefing = isArr ? f.arrival_briefing : f.departure_briefing;
  const hasBrief = Boolean(briefing && briefing.airport);
  const ba = hasBrief ? briefing.airport : {};
  const tz = ba.tz || ap.tz || 'UTC';
  const gate = isArr ? f.gates?.arrival : f.gates?.departure;
  const elev = ba.elevation_ft ?? ap.elevation_ft;
  const isHome = hasBrief ? Boolean(ba.is_home_base ?? briefing.turnaround?.is_home_base) : ['LSZH', 'LSGG'].includes(icao);
  const facts = [
    ['Airport', `${icao}${ap.iata ? ` / ${ap.iata}` : ''}${ba.name || ap.name ? ` \u00b7 ${ba.name || ap.name}` : ''}`],
    ['Local time', `${fmtTime(new Date().toISOString(), tz)} \u00b7 ${tz}`],
    elev != null && Number.isFinite(Number(elev)) ? ['Elevation', `${Number(elev).toLocaleString('en-US')} ft`] : null,
    ['Gate / stand', gate || 'Not set'],
  ].filter(Boolean);
  return `
    <section class="fcard mf-ap-card" data-card="${side}-airport">
      <header class="fcard-head">
        <h4>${isArr ? 'Arrival' : 'Departure'} \u00b7 ${esc(iata)}</h4>
        <span class="fcard-meta">${isHome ? 'Home base' : 'Outstation'} \u00b7 ${esc(icao)}</span>
      </header>
      <div class="mf-ap-weather">${weatherSlotHtml(icao, ap.city || ap.name || '')}</div>
      <dl class="mf-ap-facts">${facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>
      ${hasBrief
        ? briefingDropdownsHtml(f, briefing, side)
        : '<p class="muted small mf-ap-note">Runways, frequencies and NOTAMs appear after the SimBrief OFP is imported.</p>'}
    </section>`;
}

function renderMyFlightPage() {
  const host = $('#myflight-page');
  if (!host) return;
  if (host.dataset.rendered === '1' && myFlightFormBusy()) return;
  const signedIn = !!(state.meta?.auth?.configured && state.meta?.auth?.authenticated);
  // My flight ALWAYS shows the active flight: the earliest own flight that is neither
  // completed nor cancelled (see pickMyFlight). It is never pinned to whatever was last
  // filed or clicked, and a later flight flagged live never takes over — e.g. running late
  // for ZRH->BEG with the return BEG->ZRH already filed keeps ZRH->BEG as My flight.
  const pickedFlight = pickMyFlight();
  const f = pickedFlight ? withEffectiveStatus(pickedFlight) : null;
  const canCompleteNow = Boolean(f && f.status === 'live' && flightHasLanded(f));
  const head = `
    <header class="page-head mf-head">
      <div>
        <span class="page-eyebrow">SWISS &middot; Crew operations</span>
          <h1>My flight</h1>
          <p class="page-sub">${signedIn ? 'Your active flight &mdash; departure and arrival weather, SimBrief OFP, release and turnaround.' : 'Local single-pilot mode &mdash; every flight is yours.'}</p>
      </div>
      <div class="mf-head-actions">
        ${f && f.status === 'live' && !f.released && isMyFlight(f) ? `<button type="button" class="btn small primary release-pill" data-release-open="${f.id}" title="Review the OFP and sign the flight release">Sign &amp; Release</button>` : ''}
        <button type="button" class="btn small primary" data-mf-new>File a flight plan</button>
        ${canCompleteNow ? `<button type="button" class="btn small green" data-complete-now="${f.id}" title="Complete this flight now instead of waiting for GSX deboarding — only available after landing is detected">Complete now</button>` : ''}
      </div>
    </header>`;
  if (!f) {
    updateMyFlightRouteMap(null);
    host.innerHTML = `${head}<div class="empty">No upcoming flights.<br><span class="muted">Completed flights leave My flight - use File a flight plan to plan your next flight.</span></div>`;
    host.dataset.rendered = '1';
    return;
  }
  const orig = f.origin.iata || f.origin.icao;
  const destIata = f.dest.iata || f.dest.icao;
  const oTz = f.origin.tz || 'UTC';
  const dTz = f.dest.tz || 'UTC';
  const forecast = flightForecast(f, Date.now());
  const t = f.track || {};
  const isCancelled = f.status === 'cancelled';
  const liveStatus = liveFlightStatusLabel(f);
  const mfView = ['overview', 'departure', 'arrival'].includes(state.mfView) ? state.mfView : 'overview';
  const opsCol = `
      ${renderOfpBriefingCard(f)}
      ${renderRouteBriefingCard(f)}
      ${renderTimelineCard(f, forecast)}`;
  const sideCol = `
      ${renderReleaseCard(f)}
      ${renderGatesSection(f, true)}
      ${renderForecastCard(f)}
      ${renderTracker(f)}
      ${renderDelayReasonCard(f)}
      ${renderTurnaroundDropdown(f)}
      ${renderEvents(f)}`;
  const airportRow = `
      <div class="mf-airport-grid">
        ${renderAirportWeatherBox(f, 'departure')}
        ${renderAirportWeatherBox(f, 'arrival')}
      </div>`;
  const overviewView = `
      ${renderCountdownCard(f, { wide: true })}
      ${airportRow}
      <div class="mf-grid">
        <div class="mf-col mf-col-main">
          <h2 class="mf-col-title"><span>Flight plan &amp; operations</span><small>SimBrief OFP, timeline, delay and events</small></h2>
          ${opsCol}
        </div>
        <aside class="mf-col mf-col-side">
          <h2 class="mf-col-title"><span>Release, live &amp; turnaround</span><small>Sign-off, gates, tracking and ground plan</small></h2>
          ${sideCol}
        </aside>
      </div>`;
  const viewHtml = mfView === 'departure'
    ? renderMyFlightPerfView(f, 'departure')
    : (mfView === 'arrival' ? renderMyFlightPerfView(f, 'arrival') : overviewView);
  const mfTab = (key, label, sub) => `<button type="button" class="mf-nav-btn${mfView === key ? ' active' : ''}" data-mf-view="${key}" aria-pressed="${mfView === key}">
      <b>${label}</b><small>${sub}</small></button>`;
  host.innerHTML = `
    ${head}
    <article class="watch-card mf-card" data-flight-id="${f.id}" data-etd="${esc(f.etd_utc)}" data-eta="${esc(f.eta_utc)}"
             data-in="${esc(t.in_utc || '')}" data-out="${esc(t.out_utc || '')}" data-off="${esc(t.off_utc || '')}"
             data-on="${esc(t.on_utc || '')}" data-track="${esc(t.status || '')}" data-tz="${esc(oTz)}"
             data-status="${esc(f.status)}" data-released="${f.released ? '1' : '0'}">
      <header class="watch-head mf-ident">
        <div class="watch-title">
          <div class="watch-ident">
            <span class="flt">${flightNoHtml(f.flight_number)}</span>
            ${f.callsign ? `<span class="watch-callsign mono" title="Callsign imported from SimBrief">${esc(f.callsign)}</span>` : ''}
            <span class="route">${esc(orig)} <i>&rarr;</i> ${esc(destIata)}</span>
            <span class="chip ${liveStatus ? 'live gsx-phase-chip' : esc(f.status)}">${liveStatus ? esc(liveStatus) : (STATUS_LABEL[f.status] || esc(f.status))}</span>
            ${!isCancelled ? timingChip(f) : ''}
            ${f.coordinated && Number(f.timing?.delay_min || 0) > 0 && !isCancelled && f.status !== 'completed'
              ? `<span class="delay-note">Expected delay ${Number(f.timing.delay_min)} min</span>` : ''}
            ${f.coordinated ? `<span class="muted small">filed ${esc(isZuluMode() ? fmtZulu(f.filed_etd_utc) : `${f.filed_etd_local} LT`)}</span>` : ''}
          </div>
          <div class="watch-sub">
            <span class="badge dim mono">${esc(f.aircraft.reg)}</span>
            <span>${esc(f.aircraft.type_name || f.aircraft.type_icao || '')}</span>
            <span>&middot; ${esc(f.origin.icao)} ${esc(f.origin.name || '')} &rarr; ${esc(f.dest.icao)} ${esc(f.dest.name || '')}</span>
          </div>
        </div>
        <div class="watch-btns">
          ${f.status === 'live' && !f.released && isMyFlight(f) ? `<button type="button" class="btn small primary release-pill" data-release-open="${f.id}" title="Review the OFP and sign the flight release">Sign &amp; Release</button>` : ''}
          ${f.status === 'cancelled'
            ? '<span class="badge red" title="Cancelled flights are view-only">CANCELLED · VIEW ONLY</span>'
            : (f.status !== 'completed'
              ? `<button type="button" class="btn small ghost" data-edit-watch="${f.id}">Amend</button><button type="button" class="btn small ghost danger" data-cancel-flight="${f.id}" data-cancel="1" title="Press and hold for 3 seconds to cancel">Cancel flight</button>`
              : (isMyFlight(f)
                ? `<button type="button" class="btn small ghost" data-edit-completed="${f.id}" title="Change flight number, callsign, gates or notes of this completed flight">Amend</button>`
                : '<span class="badge dim" title="Another pilot completes this flight - view only">VIEW ONLY</span>'))}
        </div>
      </header>
      <nav class="mf-nav" role="tablist" aria-label="My flight sections">
        ${mfTab('overview', 'Overview', 'Live, timeline &amp; operations')}
        ${mfTab('departure', 'Departure PERF', 'Takeoff, V-speeds &amp; field')}
        ${mfTab('arrival', 'Arrival PERF', 'Landing, VREF &amp; distances')}
      </nav>
      ${viewHtml}
    </article>`;
  host.dataset.rendered = '1';
  maybePromptTurnaround(f);
  ensureOfpPlan(f);
  updateMyFlightRouteMap(f);
  if (state.activeTab === 'myflight') scheduleWeatherCycle();
  tickCountdowns();
}

/* ---------- My flight route map: Leaflet + Protomaps black map, route + all waypoints in blue ---------- */

let MF_ROUTE_MAP = null;
let MF_ROUTE_LAYER = null;
let MF_TRAIL_LAYER = null;
let MF_TRAIL_SIG = '';
let MF_ROUTE_RENDERER = null;
let MF_ROUTE_SIG = '';
let MF_ROUTE_FITTED = false;
let MF_ROUTE_SIZE = '';
let MF_ROUTE_LABELS = true;

function ensureMyFlightRouteMap() {
  if (MF_ROUTE_MAP) return MF_ROUTE_MAP;
  const el = $('#mf-route-map');
  if (!el || !window.L) return null;
  const map = L.map(el, {
    zoomControl: false,
    attributionControl: true,
    worldCopyJump: true,
    maxBounds: [[-85, -180], [85, 180]],
    maxBoundsViscosity: 1.0,
    minZoom: 1,
    maxZoom: 16,
    center: [26, 6],
    zoom: 2,
    zoomSnap: 1,
    zoomDelta: 1,
    wheelPxPerZoomLevel: 120,
    wheelDebounceTime: 100,
    // Match the ElevateX map configuration: keep Leaflet's default zoom/fade
    // animations and tile loading behaviour. Disabling them removed the old
    // tiles during a dezoom before the async Protomaps canvas tiles were ready,
    // leaving a blank map until repaint.
  });
  if (map.attributionControl) map.attributionControl.setPrefix(false);
  if (window.protomapsL && typeof protomapsL.leafletLayer === 'function') {
    protomapsL.leafletLayer({
      url: FLIGHT_MAP_TILE_URL,
      flavor: 'black',
      lang: 'en',
      attribution: FLIGHT_MAP_ATTRIBUTION,
      maxDataZoom: 15,
      updateWhenZooming: false,
      updateWhenIdle: true,
      keepBuffer: 4,
      tileDelay: 0,
    }).addTo(map);
  }
  MF_ROUTE_RENDERER = L.canvas({ padding: 0.4 });
  MF_ROUTE_LAYER = L.layerGroup().addTo(map);
  MF_TRAIL_LAYER = L.layerGroup().addTo(map);
  MF_ROUTE_MAP = map;
  // While the pilot is wheel-zooming / dragging the map, pause My flight background
  // re-renders so the page does not blink and the zoom stays smooth.
  const hold = (ms = 1600) => { state.mfHoldUntil = Math.max(state.mfHoldUntil || 0, Date.now() + ms); };
  const enter = () => { state.mfMapHover = true; hold(3000); };
  const leave = () => { state.mfMapHover = false; hold(1200); };
  el.addEventListener('pointerenter', enter);
  el.addEventListener('pointerleave', leave);
  el.addEventListener('mouseenter', enter);
  el.addEventListener('mouseleave', leave);
  ['mousedown', 'touchstart', 'pointerdown'].forEach((evt) => {
    el.addEventListener(evt, () => { state.mfMapHover = true; hold(3000); }, { passive: true });
  });
  el.addEventListener('wheel', (ev) => {
    // Keep the page still while the map zooms under the cursor.
    if (ev.cancelable) ev.preventDefault();
    state.mfMapHover = true;
    hold(3000);
  }, { passive: false });
  ['zoomstart', 'zoom', 'zoomend', 'movestart', 'move', 'moveend', 'dragstart', 'drag', 'dragend'].forEach((evt) => {
    map.on(evt, () => hold(3000));
  });
  ['pointerup', 'mouseup', 'touchend', 'touchcancel'].forEach((evt) => {
    el.addEventListener(evt, () => hold(2000), { passive: true });
  });
  if ('ResizeObserver' in window) {
    const ro = new ResizeObserver(() => {
      const sizeKey = `${el.clientWidth}x${el.clientHeight}`;
      if (sizeKey === MF_ROUTE_SIZE) return;
      MF_ROUTE_SIZE = sizeKey;
      try { map.invalidateSize(); } catch (e) { /* ignore */ }
    });
    ro.observe(el);
  }
  return map;
}

function addMyFlightRouteWaypoints(layer, pts, { labels = true } = {}) {
  const fixes = pts.filter((p) => p.id);
  fixes.forEach((wp) => {
    const isAirport = Boolean(wp.airport);
    const marker = L.circleMarker([wp.lat, wp.lon], {
      renderer: MF_ROUTE_RENDERER || undefined,
      radius: isAirport ? 4.6 : 2.6,
      color: isAirport ? '#d6ecff' : '#06121c',
      weight: isAirport ? 1.6 : 0.8,
      fillColor: isAirport ? '#2f8fff' : '#4fb0ff',
      fillOpacity: 1,
      interactive: Boolean(labels),
      keyboard: false,
    });
    if (labels) {
      marker.bindTooltip(esc(wp.id), {
        permanent: true, direction: 'top', offset: [0, -4],
        className: isAirport ? 'mf-route-ap-tip' : 'mf-route-wp-tip', opacity: 1,
      });
    }
    marker.addTo(layer);
  });
}

function updateMyFlightRouteMap(f) {
  const wrap = $('#myflight-route-wrap');
  if (!wrap) return;
  if (!f || (state.mfView || 'overview') !== 'overview') {
    wrap.hidden = true;
    // Release the route map when another My flight view is shown; it rebuilds on Overview.
    if (MF_ROUTE_MAP) destroyMyFlightRouteMap();
    MF_ROUTE_SIG = '';
    MF_TRAIL_SIG = '';
    MF_ROUTE_FITTED = false;
    return;
  }
  wrap.hidden = false;
  const visible = wrap.offsetParent !== null;
  const fixes = Array.isArray(f.ofp_plan?.fixes) ? f.ofp_plan.fixes : [];
  const meta = $('#mf-route-meta');
  const mapEl = $('#mf-route-map');
  const emptyEl = $('#mf-route-empty');
  // Only draw the real SimBrief OFP navlog route through all waypoints - never a
  // made-up great-circle fallback line.
  const pts = flightMapRoutePoints({ ref: f, origin: f.origin, dest: f.dest }, { allowFallback: false });
  const hasRoute = fixes.length > 1 && pts.length > 1;
  if (!hasRoute) {
    MF_ROUTE_SIG = JSON.stringify([f.id, f.route || '', 'no-route']);
    MF_ROUTE_FITTED = false;
    if (MF_ROUTE_LAYER) MF_ROUTE_LAYER.clearLayers();
    if (mapEl) mapEl.hidden = true;
    if (emptyEl) emptyEl.hidden = false;
    if (meta) meta.textContent = `${f.flight_number} \u00b7 ${f.origin?.icao || ''} \u2192 ${f.dest?.icao || ''} \u00b7 no SimBrief OFP route yet`;
    return;
  }
  if (mapEl) mapEl.hidden = false;
  if (emptyEl) emptyEl.hidden = true;
  const labelBtn = document.querySelector('[data-mf-route-labels]');
  if (labelBtn) {
    labelBtn.classList.toggle('active', MF_ROUTE_LABELS);
    labelBtn.setAttribute('aria-pressed', MF_ROUTE_LABELS ? 'true' : 'false');
    labelBtn.textContent = MF_ROUTE_LABELS ? 'Labels on' : 'Labels off';
  }
  if (meta) meta.textContent = `${f.flight_number} \u00b7 ${f.origin?.icao || ''} \u2192 ${f.dest?.icao || ''} \u00b7 ${fixes.length} waypoints`;
  const map = ensureMyFlightRouteMap();
  if (!map) return;
  const sig = JSON.stringify([f.id, f.route || '', f.origin?.icao || '', f.dest?.icao || '',
    MF_ROUTE_LABELS ? 'labels' : 'nolabels', pts.map((p) => [p.id || '', p.lat, p.lon])]);
  const changed = sig !== MF_ROUTE_SIG;
  if (changed) {
    MF_ROUTE_SIG = sig;
    MF_ROUTE_FITTED = false;
    MF_ROUTE_LAYER.clearLayers();
    addFlightMapRoute(MF_ROUTE_LAYER, pts, {
      color: '#4fb0ff', weight: 2.4, opacity: 0.95, lineCap: 'round', lineJoin: 'round', interactive: false,
    });
    addMyFlightRouteWaypoints(MF_ROUTE_LAYER, pts, { labels: MF_ROUTE_LABELS });
  }
  // My flight map is route-only: never draw live trail or aircraft position here.
  if (MF_TRAIL_LAYER) MF_TRAIL_LAYER.clearLayers();
  MF_TRAIL_SIG = '';
  if (!visible) return;
  const sizeKey = `${mapEl?.clientWidth || 0}x${mapEl?.clientHeight || 0}`;
  if (sizeKey !== MF_ROUTE_SIZE && mapEl?.clientWidth) {
    MF_ROUTE_SIZE = sizeKey;
    map.invalidateSize();
  }
  if (changed || !MF_ROUTE_FITTED) {
    const latlngs = pts.map((p) => [p.lat, p.lon]);
    map.fitBounds(L.latLngBounds(latlngs), { padding: [8, 8], maxZoom: 8, animate: false });
    MF_ROUTE_FITTED = true;
  }
}
/* ---------- Flight recap (completed flights, all pilots) ---------- */

async function loadFlightRecap(id, { force = false } = {}) {
  const key = String(id);
  const cached = state.recapCache[key];
  if (!force && cached && Date.now() - cached.at < 30000) return cached.data;
  if (state.recapLoading[key]) return null;
  state.recapLoading[key] = true;
  try {
    const data = await api(`/api/flights/${key}/recap`, { timeout: 20000 });
    state.recapCache[key] = { at: Date.now(), data, error: '' };
    const recapKeys = Object.keys(state.recapCache).sort((a, b) => (state.recapCache[b].at || 0) - (state.recapCache[a].at || 0));
    recapKeys.slice(4).forEach((k) => { delete state.recapCache[k]; });
    if (state.activeTab === 'recap' && Number(state.recapId) === Number(id)) renderRecapPage();
    return data;
  } catch (e) {
    state.recapCache[key] = { at: Date.now(), data: null, error: e.message || 'Could not load flight recap' };
    if (state.activeTab === 'recap' && Number(state.recapId) === Number(id)) renderRecapPage();
    return null;
  } finally {
    delete state.recapLoading[key];
  }
}

function openFlightRecap(id, fromTab = null) {
  const fid = Number(id);
  const f = findFlight(fid);
  if (!f || f.status !== 'completed') {
    toast('Flight recap is available for completed flights only.');
    return;
  }
  const from = fromTab || (state.activeTab !== 'recap' ? state.activeTab : state.recapReturnTab);
  if (from && from !== 'recap') state.recapReturnTab = from;
  state.recapId = fid;
  setTab('recap');
  loadFlightRecap(fid);
}

function recapSignedMin(min) {
  if (min == null || !Number.isFinite(Number(min))) return 'N/A';
  const n = Math.round(Number(min));
  if (n === 0) return '0 min';
  return `${n > 0 ? '+' : ''}${n} min`;
}

function recapWindHtml(wind) {
  if (!wind || (wind.dir == null && wind.speed_kt == null)) return { value: 'N/A', sub: '' };
  const dir = wind.dir != null ? `${String(Math.round(wind.dir) % 360).padStart(3, '0')}°` : 'N/A';
  const spd = wind.speed_kt != null ? `${Math.round(wind.speed_kt)} kt` : 'N/A';
  const sub = wind.source === 'tracker' ? 'recorded wind' : (wind.source === 'plan' ? 'planned wind' : '');
  return { value: `${dir} / ${spd}`, sub };
}

function recapChartSvg(flight, points) {
  const t = flight.track || {};
  const startMs = Date.parse(t.out_utc || t.off_utc || '');
  const endMs = Date.parse(t.in_utc || t.on_utc || '');
  const parseT = (p) => Date.parse(p?.t || '');
  let pts = points
    .map((p) => ({
      ms: parseT(p),
      alt: Number.isFinite(Number(p.alt_ft)) && p.alt_ft !== null ? Number(p.alt_ft) : NaN,
      gs: Number.isFinite(Number(p.gs_kt)) && p.gs_kt !== null ? Number(p.gs_kt) : NaN,
    }))
    .filter((p) => Number.isFinite(p.ms));
  let domainStart = null;
  let domainEnd = null;
  if (Number.isFinite(startMs) && Number.isFinite(endMs)) {
    const from = Math.min(startMs, endMs) - 5 * 60000;
    const to = Math.max(startMs, endMs) + 10 * 60000;
    domainStart = from;
    domainEnd = to;
    pts = pts.filter((p) => p.ms >= from && p.ms <= to);
  }
  pts.sort((a, b) => a.ms - b.ms);
  const altPts = pts.filter((p) => Number.isFinite(p.alt));
  const gsPts = pts.filter((p) => Number.isFinite(p.gs));
  if (!pts.length || (!altPts.length && !gsPts.length)) return '';
  // Downsample very dense tracks; keep first/last so the shape stays accurate.
  const stride = Math.max(1, Math.ceil(pts.length / 260));
  if (stride > 1) {
    const keep = [];
    for (let i = 0; i < pts.length; i += stride) keep.push(pts[i]);
    if (keep[keep.length - 1] !== pts[pts.length - 1]) keep.push(pts[pts.length - 1]);
    pts = keep;
    altPts.length = 0; gsPts.length = 0;
    pts.forEach((p) => { if (Number.isFinite(p.alt)) altPts.push(p); if (Number.isFinite(p.gs)) gsPts.push(p); });
  }
  const W = 920, H = 320, ml = 58, mr = 58, mt = 18, mb = 38;
  const plotW = W - ml - mr, plotH = H - mt - mb;
  // Always chart the full off-blocks to in-block window (same de-zoomed scale for
  // every flight). A friend's flight may only have a partial trail synced, which
  // must not stretch that segment across the whole chart (too zoomed).
  const tMin = domainStart != null ? Math.min(domainStart, pts[0].ms) : pts[0].ms;
  const tMax = domainEnd != null ? Math.max(domainEnd, pts[pts.length - 1].ms) : pts[pts.length - 1].ms;
  const span = Math.max(1, tMax - tMin);
  const altMax = Math.max(1000, Math.ceil((Math.max(...altPts.map((p) => p.alt), 0) + 1) / 1000) * 1000);
  const gsMax = Math.max(100, Math.ceil((Math.max(...gsPts.map((p) => p.gs), 0) + 1) / 50) * 50);
  const xOf = (ms) => ml + ((ms - tMin) / span) * plotW;
  const yAlt = (v) => mt + plotH - Math.max(0, Math.min(1, v / altMax)) * plotH;
  const yGs = (v) => mt + plotH - Math.max(0, Math.min(1, v / gsMax)) * plotH;
  const altLine = altPts.length ? altPts.map((p, i) => `${i ? 'L' : 'M'}${xOf(p.ms).toFixed(1)},${yAlt(p.alt).toFixed(1)}`).join(' ') : '';
  const gsLine = gsPts.length ? gsPts.map((p, i) => `${i ? 'L' : 'M'}${xOf(p.ms).toFixed(1)},${yGs(p.gs).toFixed(1)}`).join(' ') : '';
  const altArea = altPts.length
    ? `${altLine} L${xOf(altPts[altPts.length - 1].ms).toFixed(1)},${(mt + plotH).toFixed(1)} L${xOf(altPts[0].ms).toFixed(1)},${(mt + plotH).toFixed(1)} Z`
    : '';
  const tz = flight.origin?.tz || 'UTC';
  const grid = [];
  const ticks = 4;
  for (let i = 0; i <= ticks; i += 1) {
    const y = mt + (plotH * i) / ticks;
    const altVal = Math.round(altMax * (1 - i / ticks));
    const gsVal = Math.round(gsMax * (1 - i / ticks));
    grid.push(`<line x1="${ml}" y1="${y.toFixed(1)}" x2="${W - mr}" y2="${y.toFixed(1)}" class="rc-grid"/>`);
    grid.push(`<text x="${ml - 8}" y="${(y + 3).toFixed(1)}" text-anchor="end" class="rc-axis-text">${altVal.toLocaleString('en-US')}</text>`);
    grid.push(`<text x="${W - mr + 8}" y="${(y + 3).toFixed(1)}" text-anchor="start" class="rc-axis-text">${gsVal}</text>`);
  }
  const xTickCount = 5;
  const xLabels = [];
  for (let i = 0; i < xTickCount; i += 1) {
    const ms = tMin + (span * i) / (xTickCount - 1);
    const iso = new Date(ms).toISOString();
    const label = fmtTime(iso, tz);
    const x = xOf(ms);
    xLabels.push(`<line x1="${x.toFixed(1)}" y1="${mt + plotH}" x2="${x.toFixed(1)}" y2="${mt + plotH + 5}" class="rc-grid"/>`);
    xLabels.push(`<text x="${x.toFixed(1)}" y="${H - 12}" text-anchor="${i === 0 ? 'start' : (i === xTickCount - 1 ? 'end' : 'middle')}" class="rc-axis-text">${esc(label)}</text>`);
  }
  return `
    <div class="rc-legend">
      <span><i class="rc-dot rc-dot-alt"></i>Altitude (ft)</span>
      <span><i class="rc-dot rc-dot-gs"></i>Ground speed (kt)</span>
      <span class="muted">Times in ${esc(isZuluMode() ? 'UTC' : `${flight.origin?.iata || flight.origin?.icao || 'origin'} local`)}</span>
    </div>
    <svg class="recap-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Altitude and ground speed over time for ${esc(flight.flight_number)}" preserveAspectRatio="xMidYMid meet">
      ${grid.join('')}
      ${altArea ? `<path d="${altArea}" class="rc-alt-area"/>` : ''}
      ${altLine ? `<path d="${altLine}" class="rc-alt-line"/>` : ''}
      ${gsLine ? `<path d="${gsLine}" class="rc-gs-line"/>` : ''}
      ${xLabels.join('')}
      <text x="${ml}" y="12" class="rc-axis-title">ALT ft</text>
      <text x="${W - mr}" y="12" text-anchor="end" class="rc-axis-title">GS kt</text>
    </svg>`;
}

function renderRecapPage() {
  const host = $('#recap-page');
  if (!host) return;
  const fid = Number(state.recapId || 0);
  const cached = state.recapCache[String(fid)] || null;
  const data = cached?.data || null;
  const f = data?.flight || (fid ? findFlight(fid) : null);
  const backLabel = state.recapReturnTab === 'myschedule' ? 'Back to My schedule' : 'Back to Flights';
  const backBtn = `<button type="button" class="btn tiny ghost recap-back" data-recap-back>← ${esc(backLabel)}</button>`;
  if (!f) {
    host.innerHTML = `<header class="page-head mf-head"><div>${backBtn}<span class="page-eyebrow">SWISS · Flight recap</span><h1>Flight recap</h1></div></header>
      <div class="empty">Select a completed flight from Flights or My schedule to view its recap.</div>`;
    return;
  }
  if (!cached) {
    // Show the page immediately from the flight payload while the recap data loads.
    if (!state.recapLoading[String(fid)]) {
      loadFlightRecap(fid);
    }
  }
  const points = Array.isArray(data?.points) ? data.points : [];
  const stats = data?.stats || {};
  const tr = f.track || {};
  const orig = f.origin.iata || f.origin.icao;
  const destIata = f.dest.iata || f.dest.icao;
  const oTz = f.origin.tz || 'UTC';
  const dTz = f.dest.tz || 'UTC';
  const pilot = flightPilotName(f);
  const dateLabel = dateInTz(tr.out_utc || f.etd_utc, oTz);

  const timeItem = (label, iso, tz, actual = false) => {
    const ok = Boolean(iso);
    return `
      <div class="recap-time${ok ? '' : ' is-na'}">
        <span class="recap-k">${esc(label)}</span>
        <strong class="mono">${ok ? esc(showTime(iso, tz)) : 'N/A'}</strong>
        <small class="mono">${ok ? esc(isZuluMode() ? `${fmtTime(iso, tz)} LT` : fmtZulu(iso)) : ''}</small>
        ${actual ? '<em>actual</em>' : ''}
      </div>`;
  };

  const item = (label, value, sub = '') => `
    <div class="recap-item${value === 'N/A' || value === '' ? ' is-na' : ''}">
      <span class="recap-k">${esc(label)}</span>
      <strong class="recap-v mono">${value === '' || value == null ? 'N/A' : value}</strong>
      ${sub ? `<small>${esc(sub)}</small>` : ''}
    </div>`;

  const airMin = stats.air_time_min != null ? stats.air_time_min : (Number.isFinite(airTimeMin(f)) ? airTimeMin(f) : null);
  const blockMin = stats.block_time_min != null ? stats.block_time_min : f.block_min;
  const taxiOut = (tr.out_utc && tr.off_utc)
    ? Math.max(0, Math.round((Date.parse(tr.off_utc) - Date.parse(tr.out_utc)) / 60000)) : null;
  const taxiIn = (tr.on_utc && tr.in_utc)
    ? Math.max(0, Math.round((Date.parse(tr.in_utc) - Date.parse(tr.on_utc)) / 60000)) : null;
  const fpm = stats.fpm != null ? `${stats.fpm} <small>fpm</small>` : 'N/A';
  const landingG = stats.landing_g != null ? `${Number(stats.landing_g).toFixed(2)} <small>G</small>` : 'N/A';
  const landingSpd = stats.landing_speed_kt != null ? `${Math.round(stats.landing_speed_kt)} <small>kt</small>` : 'N/A';
  const depWind = recapWindHtml(stats.wind_departure);
  const landWind = recapWindHtml(stats.wind_landing);
  const gates = f.gates || {};
  const fuel = f.fuel_burn_kg != null && Number.isFinite(Number(f.fuel_burn_kg)) ? fmtFuelKg(f.fuel_burn_kg) : 'N/A';
  const dist = f.distance_nm != null && Number.isFinite(Number(f.distance_nm)) ? fmtNm(f.distance_nm) : 'N/A';
  const cruiseRaw = f.flight_level || (f.ofp_plan?.briefing?.cruise_alt_ft ? `FL${Math.round(Number(f.ofp_plan.briefing.cruise_alt_ft) / 100)}` : '');
  const cruise = cruiseRaw ? (/^FL\d/i.test(String(cruiseRaw)) ? String(cruiseRaw).toUpperCase() : `FL${cruiseRaw}`) : 'N/A';
  const chartHtml = recapChartSvg(f, points);
  const chartBlock = chartHtml
    ? `<section class="fcard recap-chart-card" data-card="recap-chart">
        <header class="fcard-head"><h4>Speed &amp; altitude</h4><span class="fcard-meta">${points.length} samples · ${esc(dateLabel)}</span></header>
        ${chartHtml}
      </section>`
    : `<section class="fcard recap-chart-card" data-card="recap-chart">
        <header class="fcard-head"><h4>Speed &amp; altitude</h4><span class="fcard-meta">${cached ? `${points.length} samples` : 'loading…'}</span></header>
        <div class="recap-chart-empty">${cached
          ? 'No recorded track data for this flight — the chart is available when the flight was tracked live by ElevateX / Volanta.'
          : 'Loading flight track…'}</div>
      </section>`;

  host.innerHTML = `
    <header class="page-head mf-head recap-head">
      <div>
        ${backBtn}
        <span class="page-eyebrow">SWISS · Flight recap</span>
        <h1>${flightNoHtml(f.flight_number)} <span class="recap-route">${esc(orig)} <i>→</i> ${esc(destIata)}</span></h1>
        <p class="page-sub recap-sub">${esc(dateLabel)} · ${esc(f.aircraft.type_name || f.aircraft.type_icao || '')} · <strong class="recap-pilot">Pilot · ${esc(pilot)}</strong></p>
      </div>
      <div class="mf-head-actions recap-badges">
        ${isMyFlight(f) ? `<button type="button" class="btn small ghost" data-edit-completed="${f.id}" title="Change flight number, callsign, gates or notes of this completed flight">Amend</button>` : ''}
        <span class="badge green">COMPLETED</span>
        ${timingChip(f)}
      </div>
    </header>

    <article class="watch-card mf-card recap-card" data-flight-id="${f.id}" data-recap-flight="${f.id}">
      ${renderFullRouteStrip(f)}

      <section class="recap-hero">
        <div class="recap-hero-route">
          <span class="recap-k">Flight</span>
          <strong class="mono">${flightNoHtml(f.flight_number)}</strong>
          <span class="recap-hero-pilot">Pilot · <b>${esc(pilot)}</b></span>
        </div>
        <div class="recap-times">
          ${timeItem(`Off-blocks · ${orig}`, tr.out_utc, oTz, true)}
          ${timeItem(`Take-off · ${orig}`, tr.off_utc, oTz, true)}
          ${timeItem(`Landing · ${destIata}`, tr.on_utc, dTz, true)}
          ${timeItem(`In-block · ${destIata}`, tr.in_utc, dTz, true)}
        </div>
      </section>

      <div class="recap-sections">
        <section class="recap-section">
          <h3>Flight</h3>
          <div class="recap-grid">
            ${item('Pilot', esc(pilot))}
            ${item('Aircraft', esc(`${f.aircraft.reg} · ${f.aircraft.type_name || f.aircraft.type_icao || ''}`))}
            ${item('Airline', esc(flightAirlineLabel(f)))}
            ${item('Callsign', esc(f.callsign || 'N/A'))}
            ${item('Route', `${esc(f.origin.icao)} → ${esc(f.dest.icao)}`)}
            ${item('Distance', esc(dist))}
            ${item('Cruise level', esc(cruise))}
            ${item('Alternate', esc(f.alternate || 'N/A'))}
            ${item('Gates', gates.departure || gates.arrival ? `${esc(orig)} ${esc(gates.departure || 'N/A')} → ${esc(destIata)} ${esc(gates.arrival || 'N/A')}` : 'N/A')}
            ${item('Passengers', stats.pax != null ? esc(String(stats.pax)) : (f.pax != null ? esc(String(f.pax)) : 'N/A'))}
          </div>
        </section>

        <section class="recap-section">
          <h3>Times &amp; performance</h3>
          <div class="recap-grid">
            ${item('Air time', airMin != null ? esc(fmtFlightMinutes(airMin)) : 'N/A', tr.off_utc && tr.on_utc ? 'take-off to landing' : '')}
            ${item('Block time', blockMin != null ? esc(fmtFlightMinutes(blockMin)) : 'N/A', tr.out_utc && tr.in_utc ? 'off-blocks to in-block' : '')}
            ${item('Taxi out', taxiOut != null ? `${taxiOut} min` : 'N/A')}
            ${item('Taxi in', taxiIn != null ? `${taxiIn} min` : 'N/A')}
            ${item('Planned delay', f.planned_delay_min ? esc(fmtPlannedDelay(f.planned_delay_min)) : 'None planned', f.planned_delay_min ? 'entered in My flight' : '')}
            ${item('Actual departure delay', recapSignedMin(stats.departure_delay_min), 'actual off-blocks vs filed ETD')}
            ${item('Actual arrival delay', recapSignedMin(stats.arrival_delay_min), 'actual in-block vs scheduled ETA')}
            ${item('Delay reason', f.delay_reason ? esc(f.delay_reason) : 'N/A', f.delay_reason ? 'selected by pilot' : 'not specified')}
            ${item('Landing FPM', fpm, stats.fpm != null ? 'vertical speed at touchdown' : 'not recorded')}
            ${item('Landing G', landingG, stats.landing_g != null ? 'vertical load at touchdown' : 'not recorded')}
            ${item('Landing speed', landingSpd, stats.landing_speed_kt != null ? 'ground speed at touchdown' : 'not recorded')}
            ${item('Wind departure', esc(depWind.value), depWind.sub)}
            ${item('Wind landing', esc(landWind.value), landWind.sub)}
            ${item('Max altitude', stats.max_alt_ft != null ? `${Number(stats.max_alt_ft).toLocaleString('en-US')} <small>ft</small>` : 'N/A')}
            ${item('Average GS', stats.avg_gs_kt != null ? `${Math.round(stats.avg_gs_kt)} <small>kt</small>` : 'N/A')}
            ${item('Max GS', stats.max_gs_kt != null ? `${Math.round(stats.max_gs_kt)} <small>kt</small>` : 'N/A')}
            ${item('Fuel burned (est.)', esc(fuel))}
            ${item('Route waypoints', Array.isArray(f.ofp_plan?.fixes) && f.ofp_plan.fixes.length ? String(f.ofp_plan.fixes.length) : 'N/A')}
          </div>
        </section>
      </div>

      ${chartBlock}
      ${renderTimelineCard(f, flightForecast(f))}
    </article>`;
}

/* ---------- My schedule page (owner only): agenda + amend/cancel ---------- */

async function completeFlightNow(fid, btn = null) {
  if (btn) { btn.disabled = true; btn.textContent = 'Completing...'; }
  try {
    await api(`/api/flights/${fid}/complete`, { method: 'POST' });
    await loadFlights({ force: true });
    const host = $('#myflight-page');
    if (host) host.dataset.rendered = '0';
    renderMyFlightPage();
    renderChain();
    renderWatch();
    if (state.activeTab === 'myschedule') renderMySchedulePage();
    toast('Flight completed', 'ok');
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = 'Complete now'; }
    toast(e.message);
  }
}

let holdCancelTimer = 0;
let holdCancelButton = null;
let holdCancelCleanup = null;

function resetHoldCancel() {
  if (holdCancelTimer) clearTimeout(holdCancelTimer);
  holdCancelTimer = 0;
  if (holdCancelCleanup) {
    try { holdCancelCleanup(); } catch { /* ignore */ }
    holdCancelCleanup = null;
  }
  if (holdCancelButton) {
    holdCancelButton.classList.remove('is-holding');
    holdCancelButton.removeAttribute('aria-busy');
  }
  holdCancelButton = null;
}

function bindHoldCancelButtons() {
  document.addEventListener('pointerdown', (ev) => {
    if (ev.button != null && ev.button !== 0) return;
    const btn = ev.target.closest?.('[data-cancel-flight][data-cancel="1"]');
    if (!btn) return;
    ev.preventDefault();
    resetHoldCancel();
    holdCancelButton = btn;
    btn.classList.add('is-holding');
    btn.setAttribute('aria-busy', 'true');
    try { btn.setPointerCapture?.(ev.pointerId); } catch { /* ignore */ }
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      if (holdCancelTimer) clearTimeout(holdCancelTimer);
      holdCancelTimer = 0;
      if (holdCancelCleanup) {
        try { holdCancelCleanup(); } catch { /* ignore */ }
        holdCancelCleanup = null;
      }
      const b = holdCancelButton;
      holdCancelButton = null;
      if (!b) return;
      b.classList.remove('is-holding');
      b.removeAttribute('aria-busy');
      b.classList.add('hold-done');
      b.dataset.holdJustDone = '1';
      const id = Number(b.dataset.cancelFlight);
      // Bar has reached 100%: cancel immediately at animation end.
      if (id) cancelFlight(id, true);
    };
    const onAnimEnd = (e) => {
      if (e && e.animationName && e.animationName !== 'holdCancelProgress') return;
      finish();
    };
    btn.addEventListener('animationend', onAnimEnd);
    holdCancelCleanup = () => btn.removeEventListener('animationend', onAnimEnd);
    // Fallback only if the animationend event never arrives.
    holdCancelTimer = setTimeout(finish, 3300);
  });
  ['pointerup', 'pointercancel'].forEach((name) => {
    document.addEventListener(name, () => { if (holdCancelButton) resetHoldCancel(); });
  });
  window.addEventListener('blur', () => { if (holdCancelButton) resetHoldCancel(); });
  document.addEventListener('contextmenu', (ev) => {
    if (ev.target.closest?.('[data-cancel-flight][data-cancel="1"]')) ev.preventDefault();
  });
  document.addEventListener('dragstart', (ev) => {
    if (ev.target.closest?.('[data-cancel-flight][data-cancel="1"]')) ev.preventDefault();
  });
}

async function cancelFlight(fid, cancel) {
  const f = findFlight(fid);
  if (!f) return;
  if (!isMyFlight(f)) { toast('Only the pilot flying this flight can change it.'); return; }
  if (!cancel) { toast('Cancelled flights cannot be restored.'); return; }
  // Optimistic UI: cancellation is immediate at the end of the hold bar; reconcile after
  // the server responds (restore on error).
  const prev = { status: f.status, cancelled: f.cancelled };
  f.cancelled = true;
  f.status = 'cancelled';
  const rerender = () => {
    try { renderChain(); } catch { /* ignore */ }
    try { if (state.activeTab === 'myschedule') renderMySchedulePage(); } catch { /* ignore */ }
    try {
      if (state.activeTab === 'myflight') {
        const host = $('#myflight-page');
        if (host) host.dataset.rendered = '0';
        renderMyFlightPage();
      }
    } catch { /* ignore */ }
    try { if (state.activeTab === 'rotation') renderWatch(); } catch { /* ignore */ }
  };
  rerender();
  try {
    const data = await api(`/api/flights/${fid}`, {
      method: 'PATCH', body: JSON.stringify({ cancelled: Boolean(cancel) }),
    });
    await loadFlights();
    toast(cancel
      ? `${f.flight_number} cancelled — it stays on file in red and no longer blocks the aircraft`
      : `${f.flight_number} restored`, cancel ? undefined : 'ok');
    if (data.cloud_error) toast(`Cloud sync: ${data.cloud_error}`);
  } catch (e) {
    f.status = prev.status;
    f.cancelled = prev.cancelled;
    rerender();
    toast(e.message);
  }
}

function renderMySchedulePage() {
  const host = $('#myschedule-page');
  if (!host) return;
  const mine = myFlightsList().map(withEffectiveStatus);
  const liveList = mine.filter((f) => f.status === 'live')
    .sort((a, b) => Date.parse(a.filed_etd_utc) - Date.parse(b.filed_etd_utc));
  const upcoming = mine.filter((f) => f.status === 'upcoming')
    .sort((a, b) => Date.parse(a.filed_etd_utc) - Date.parse(b.filed_etd_utc));
  const done = mine.filter((f) => f.status === 'completed').sort(compareRecentPast);
  const cancelled = mine.filter((f) => f.status === 'cancelled').sort(compareRecentPast);
  const rowHtml = (f) => {
    const orig = f.origin.iata || f.origin.icao;
    const dest = f.dest.iata || f.dest.icao;
    const oTz = f.origin.tz || 'UTC';
    const dTz = f.dest.tz || 'UTC';
    const gates = f.gates || {};
    const isCancelled = f.status === 'cancelled';
    const filedEtdMs = Date.parse(f.filed_etd_utc || f.etd_utc || '');
    const etdMs = Date.parse(f.etd_utc || '');
    const etdChanged = Number.isFinite(filedEtdMs) && Number.isFinite(etdMs) && Math.abs(etdMs - filedEtdMs) >= 60000;
    const delayMin = Number(f.timing?.delay_min || 0);
    const delayNote = etdChanged && delayMin > 0 && f.status !== 'completed' && !isCancelled
      ? `<span class="delay-note">Expected delay ${delayMin} min</span>` : '';
    const gateText = (gates.departure || gates.arrival)
      ? `<span class="leg-gate"><i>Gate</i> ${esc(gates.departure || 'N/A')} <em>→</em> ${esc(gates.arrival || 'N/A')}</span>` : '';
    return `
      <article class="ms-row ${esc(f.status)} timing-${timingClassOf(f)}" data-ms-flight="${f.id}">
        <div class="ms-time">
          <strong class="mono">${esc(showTime(f.etd_utc, oTz))}</strong>
          ${etdChanged ? `<span class="ms-old-etd mono" title="Original filed ${esc(f.filed_etd_local || '')} ${esc(orig)} LT">${esc(showTime(f.filed_etd_utc, oTz))}</span>` : ''}
          <span class="mono ms-eta">→ ${esc(showTime(f.eta_utc, dTz))}</span>
          <small class="mono">${esc(dateInTz(f.etd_utc, oTz))} · ${esc(fmtFlightMinutes(airTimeMin(f)))} air</small>
        </div>
        <div class="ms-main">
          <div class="ms-head">
            <span class="mono ms-flt">${flightNoHtml(f.flight_number)}</span>
            <span class="ms-route">${esc(orig)} <i>→</i> ${esc(dest)}</span>
            <span class="muted small">${esc(f.dest.city || f.dest.name || '')}</span>
          </div>
          <div class="ms-sub">
            ${statusTimingPill(f)}
            ${delayNote}
            <span class="muted small mono">${esc(f.aircraft.reg)} · ${esc(f.aircraft.type_icao || '')}</span>
            ${gateText}
          </div>
        </div>
        <div class="ms-actions">
          ${isCancelled
            ? '<span class="badge red" title="Cancelled flights cannot be opened, amended or restored">CANCELLED · VIEW ONLY</span>'
            : (f.status === 'completed'
              ? `<button type="button" class="btn tiny ghost" data-open-recap="${f.id}" title="Open the Flight recap for this completed flight">Open recap</button>`
              : `<button type="button" class="btn tiny ghost" data-ms-open="${f.id}" title="Open the full My flight briefing">Open</button>`)}
          ${f.status !== 'completed' && !isCancelled ? `<button type="button" class="btn tiny ghost" data-import-simbrief="${f.id}" title="Import the latest SimBrief OFP route into this scheduled flight">Import OFP</button>` : ''}
          ${state.ofpImportNotice && Number(state.ofpImportNotice.fid) === Number(f.id) ? `<span class="ofp-import-status ${state.ofpImportNotice.ok ? 'ok' : 'error'}" role="status">${esc(state.ofpImportNotice.text)}</span>` : ''}
          ${isCancelled
            ? ''
            : (f.status !== 'completed'
              ? `<button type="button" class="btn tiny ghost" data-edit="${f.id}" title="Amend ${esc(f.flight_number)}">Amend</button><button type="button" class="btn tiny ghost danger" data-cancel-flight="${f.id}" data-cancel="1" title="Press and hold for 3 seconds to cancel">Cancel</button>`
              : `<button type="button" class="btn tiny ghost" data-edit-completed="${f.id}" title="Change flight number, callsign, gates or notes of this completed flight">Amend</button>`)}
        </div>
      </article>`;
  };
  const section = (title, sub, list, emptyText) => `
      <section class="panel ms-panel">
        <div class="panel-head">
          <h2>${esc(title)}</h2>
          <span class="muted small">${esc(sub)}</span>
        </div>
        ${list.length ? `<div class="ms-rows">${list.map(rowHtml).join('')}</div>` : `<div class="empty small">${esc(emptyText)}</div>`}
      </section>`;
  host.innerHTML = `
    <header class="page-head mf-head">
      <div>
        <span class="page-eyebrow">SWISS · Crew agenda</span>
        <h1>My schedule</h1>
        <p class="page-sub">Your flights in agenda order - amend times or route, or cancel a flight (it stays on file in red and leaves the aircraft chain, view-only). New flights are filed with "+ File a flight".</p>
      </div>
      <div class="mf-head-actions">
        <button type="button" class="btn small primary" data-ms-new>+ File a flight</button>
      </div>
    </header>
    ${!mine.length ? '<div class="empty">No flights of your own yet.<br><span class="muted">File a flight plan — it appears here and on the Flights tracker.</span></div>' : `
      ${liveList.length ? section('Live now', `${liveList.length} live`, liveList, '') : ''}
      ${section('Upcoming', `${upcoming.length} scheduled`, upcoming, 'No upcoming flights. Use “+ File a flight” to plan the next one.')}
      ${section('Completed', `${done.length} completed`, done, 'No completed flights yet.')}
      ${cancelled.length ? section('Cancelled', `${cancelled.length} cancelled`, cancelled, '') : ''}`}`;
}

// Flights tab → Live: the same flight-card layout as the phone map card, with the
// same Flight data / Speed & alt graph / More info dropdowns.
function renderWatchFlightCard(f) {
  const now = Date.now();
  const fc = flightForecast(f, now);
  const t = f.track || {};
  const timing = f.timing || {};
  const timingCode = ['on_time', 'delayed', 'late'].includes(timing.code) ? timing.code : 'on_time';
  const timeColor = (typeof LIVE_MAP_TIMING_COLORS !== 'undefined' && LIVE_MAP_TIMING_COLORS[timingCode])
    || '#29CE1F';
  const acReg = f.aircraft?.reg || '';
  const ac = { ...(f.aircraft || {}), ...(findFleetAircraft(acReg) || {}) };
  const orig = f.origin || {};
  const dest = f.dest || {};
  const origC = orig.iata || orig.icao || '—';
  const destC = dest.iata || dest.icao || '—';
  const oTz = orig.tz || 'UTC';
  const dTz = dest.tz || 'UTC';
  const done = f.status === 'completed' || Boolean(t.on_utc || t.in_utc);
  const totalNm = Number(fc.totalNm);
  const flownNm = Number(fc.flownNm);
  let progress = done ? 100 : (Number.isFinite(totalNm) && totalNm > 0 && Number.isFinite(flownNm)
    ? Math.max(0, Math.min(100, (flownNm / totalNm) * 100))
    : Math.max(0, Math.min(100, Number(f.progress || 0) * 100)));
  const remainingNm = Number.isFinite(Number(fc.remainingNm))
    ? Math.max(0, Number(fc.remainingNm))
    : (Number.isFinite(totalNm) ? totalNm * (1 - progress / 100) : NaN);
  let remMin = Number(fc.eteMin);
  if (!Number.isFinite(remMin)) {
    const eta = Number(fc.etaMs);
    if (Number.isFinite(eta)) remMin = Math.max(0, (eta - now) / 60000);
  }
  const depIso = f.filed_etd_utc || f.etd_utc || '';
  const schedArrIso = mapScheduledArrivalIso(f);
  const actualDepIso = t.off_utc || t.out_utc || '';
  const inBlockIso = t.in_utc || '';
  const hasActualArrival = Boolean(inBlockIso);
  const estIso = Number.isFinite(Number(fc.etaMs)) ? new Date(Number(fc.etaMs)).toISOString() : (f.eta_utc || '');
  const elapsedDep = actualDepIso && Number.isFinite(Date.parse(actualDepIso))
    ? `${fmtFlightMinutes(Math.max(0, (now - Date.parse(actualDepIso)) / 60000))} ago` : '';
  const frTime = (iso, tz) => {
    if (!iso) return '--';
    return isZuluMode() ? fmtZulu(iso) : mapHm(iso, tz);
  };
  const frZone = (code) => (isZuluMode() ? 'UTC' : `${code} LT`);
  const actualDep = frTime(actualDepIso, oTz);
  const arrTimeIso = hasActualArrival ? inBlockIso : estIso;
  const arrTime = frTime(arrTimeIso, dTz);
  const arrLabel = hasActualArrival ? 'Actual' : 'Estimated';
  const depSchedOld = Boolean(actualDepIso) && timesDiffer(depIso, actualDepIso);
  const arrSchedOld = Boolean(arrTimeIso) && timesDiffer(schedArrIso, arrTimeIso);
  const gates = f.gates || {};
  const depGate = String(gates.departure || '').trim();
  const arrGate = String(gates.arrival || '').trim();
  const origCity = String(orig.city || orig.name || '').toUpperCase();
  const destCity = String(dest.city || dest.name || '').toUpperCase();
  const pos = t.position || {};
  const altNum = pos.alt_ft != null && pos.alt_ft !== '' ? Number(pos.alt_ft) : NaN;
  const gsNum = pos.gs_kt != null && pos.gs_kt !== '' ? Number(pos.gs_kt) : NaN;
  const altTxt = Number.isFinite(altNum) ? `${Math.round(altNum).toLocaleString('en-US')} ft` : 'N/A';
  const gsTxt = Number.isFinite(gsNum) ? `${Math.round(gsNum)} kt` : 'N/A';
  const hdgNum = pos.hdg != null && pos.hdg !== '' ? Number(pos.hdg) : NaN;
  const hdgTxt = Number.isFinite(hdgNum) ? `${String(((Math.round(hdgNum) % 360) + 360) % 360).padStart(3, '0')}°` : 'N/A';
  const vsNum = pos.vs_fpm != null && pos.vs_fpm !== '' ? Number(pos.vs_fpm) : NaN;
  const vsTxt = Number.isFinite(vsNum) ? `${vsNum > 0 ? '+' : ''}${Math.round(vsNum)} fpm` : 'N/A';
  const squawk = pos.xpdr != null && String(pos.xpdr).trim() !== '' ? String(pos.xpdr).trim() : 'N/A';
  const trailPoints = (LIVE_MAP.trailCache[String(f.id)] || {}).points || [];
  if (f.id && (f.status === 'live' || f.status === 'completed' || t.off_utc || t.on_utc || t.in_utc)) {
    ensureFlightMapTrail(f.id);
  }
  const landed = Boolean(t.on_utc || t.in_utc || f.status === 'completed');
  const landingFpm = landed
    ? (f.landing_fpm != null && Number.isFinite(Number(f.landing_fpm))
      ? Number(f.landing_fpm)
      : landingFpmFromPoints(trailPoints, Date.parse(t.on_utc || t.in_utc || '')))
    : null;
  const open = state.watchDropOpen || {};
  const statusLabel = STATUS_LABEL[f.status] || String(f.status || '');
  const statusChip = statusTimingPill(f);
  return `
    <section class="fcard watch-live-card" data-card="watch-live">
      <div class="fr-top">
        <div class="fr-top-left">
          <b class="fr-flight mono">${flightNoHtml(f.flight_number || '')}</b>
          ${f.callsign ? `<span class="fr-callsign mono">${esc(f.callsign)}</span>` : ''}
        </div>
        <div class="chip-row">${f.ferry ? '<span class="chip ferry">FERRY</span>' : ''}${statusChip}</div>
      </div>
      <div class="fr-sub"><span>${esc(flightAirlineLabel(f))}</span></div>
      ${mapPhotoHtml(ac)}
      <div class="fr-route">
        <div class="fr-ap">
          <div class="fr-ap-code"><b>${esc(origC)}</b>${depGate ? `<span class="fr-gate">${esc(depGate)}</span>` : ''}</div>
          <span>${esc(origCity)}</span><small>${esc(mapTzOffset(oTz, depIso))}</small>
        </div>
        <div class="fr-ap-plane">${frPlaneSvg()}</div>
        <div class="fr-ap right">
          <div class="fr-ap-code">${arrGate ? `<span class="fr-gate">${esc(arrGate)}</span>` : ''}<b>${esc(destC)}</b></div>
          <span>${esc(destCity)}</span><small>${esc(mapTzOffset(dTz, schedArrIso))}</small>
        </div>
      </div>
      <div class="fr-progress-wrap">
        <div class="fr-progress-track"><span style="width:${progress.toFixed(1)}%"></span><i style="left:${progress.toFixed(1)}%">${frPlaneSvg()}</i></div>
        <div class="fr-progress-meta">
          <span>${Number.isFinite(totalNm) ? `${Math.round(totalNm).toLocaleString('en-US')} NM total` : ''}${elapsedDep ? ` · ${esc(elapsedDep)}` : ''}</span>
          <span>${Number.isFinite(remainingNm) ? `${Math.round(remainingNm).toLocaleString('en-US')} NM remaining` : ''}${Number.isFinite(remMin) ? ` · in ${esc(fmtFlightMinutes(remMin))}` : ''}</span>
        </div>
      </div>
      <div class="fr-times">
        <div><span>Scheduled</span><b${depSchedOld ? ' class="time-old"' : ''}>${esc(frTime(depIso, oTz))}</b><small>${esc(frZone(origC))}</small></div>
        <div class="right"><span>Scheduled</span><b${arrSchedOld ? ' class="time-old"' : ''}>${esc(frTime(schedArrIso, dTz))}</b><small>${esc(frZone(destC))}</small></div>
        <div><span>Actual</span><b>${esc(actualDep)}</b><small>${esc(frZone(origC))}</small></div>
        <div class="right"><span>${esc(arrLabel)}</span><b>${esc(arrTime)}</b><small>${esc(frZone(destC))}</small></div>
      </div>
      ${frDropHtml('data', 'Flight data', `<div class="fr-stats">
        <div><span>ALT</span><b>${esc(altTxt)}</b></div>
        <div><span>GS</span><b>${esc(gsTxt)}</b></div>
        <div><span>HDG</span><b>${esc(hdgTxt)}</b></div>
        <div><span>V/S</span><b>${esc(vsTxt)}</b></div>
        <div><span>SQUAWK</span><b>${esc(squawk)}</b></div>
      </div>`, open.data !== false)}
      ${frDropHtml('graph', 'Speed & alt graph', frGraphSvg(trailPoints, oTz), open.graph === true)}
      ${mapMoreInfoHtml(f, ac, landingFpm, open.more === true, f.landing_g)}
    </section>`;
}

// Flights tab → Connections: onward flights departing from the arrival airport after
// this flight's estimated arrival, taken from all flights on file in Dispatch.
function renderConnectionsPanel(f) {
  const dest = f.dest || {};
  const destIcao = String(dest.icao || '').toUpperCase();
  const destIata = dest.iata || dest.icao || 'N/A';
  const t = f.track || {};
  const fc = flightForecast(f, Date.now());
  const fcEta = Number(fc.etaMs);
  const arrivalMs = Number.isFinite(fcEta) && fcEta > 0
    ? fcEta
    : Date.parse(t.in_utc || t.on_utc || f.eta_utc || '');
  const onward = (state.flights || [])
    .filter((x) => x && Number(x.id) !== Number(f.id) && x.status !== 'cancelled'
      && String(x.origin?.icao || '').toUpperCase() === destIcao)
    .filter((x) => {
      if (!Number.isFinite(arrivalMs)) return true;
      const etd = Date.parse(x.etd_utc || '');
      return Number.isFinite(etd) && etd >= arrivalMs - 10 * 60000;
    })
    .sort((a, b) => Date.parse(a.etd_utc || 0) - Date.parse(b.etd_utc || 0));
  const arrTxt = Number.isFinite(arrivalMs)
    ? `${fmtZulu(new Date(arrivalMs).toISOString())}${dest.tz ? ` · ${fmtTime(new Date(arrivalMs).toISOString(), dest.tz)} ${destIata} LT` : ''}`
    : 'N/A';
  const rows = onward.map((x) => {
    const etdMs = Date.parse(x.etd_utc || '');
    const connMin = Number.isFinite(arrivalMs) && Number.isFinite(etdMs) ? Math.round((etdMs - arrivalMs) / 60000) : null;
    const tight = connMin != null && connMin < 45;
    const xDest = x.dest?.iata || x.dest?.icao || 'N/A';
    const gate = x.gates?.departure || 'N/A';
    return `<button type="button" class="conn-row${tight ? ' tight' : ''}" data-open-reg-flight="${esc(x.id)}" title="Open ${esc(x.flight_number)} in Flights">
      <span class="conn-time mono"><b>${esc(showTime(x.etd_utc, x.origin?.tz || 'UTC'))}</b><small>${esc(fmtZulu(x.etd_utc))}</small></span>
      <span class="conn-main">
        <b class="mono">${esc(x.flight_number || 'Flight')}</b>
        <span class="conn-route mono">${esc(destIata)} → ${esc(xDest)}</span>
        <small>${esc(x.dest?.city || x.dest?.name || '')}${x.aircraft?.reg ? ` · ${esc(x.aircraft.reg)}` : ''} · Gate ${esc(gate)}</small>
      </span>
      <span class="conn-side">
        ${connMin != null ? `<b class="mono">${connMin >= 0 ? fmtFlightMinutes(connMin) : 'Now'}</b><small>${connMin >= 0 ? 'connection' : 'departing'}</small>` : ''}
        ${tight ? '<em>TIGHT</em>' : ''}
      </span>
    </button>`;
  }).join('');
  return `
    <section class="fcard conn-card" data-card="connections">
      <header class="fcard-head">
        <h4>Connections <span class="fsec-airport">${esc(destIata)}</span></h4>
        <span class="fcard-meta">${esc(dest.icao || '')}${dest.name ? ` · ${esc(dest.name)}` : ''}${arrivalMs ? ` · arrival ${esc(arrTxt)}` : ''}</span>
      </header>
      ${onward.length
        ? `<div class="conn-list">${rows}</div>`
        : `<div class="wd-empty">No onward flights from ${esc(destIcao || destIata)} on file in Dispatch after your estimated arrival${arrivalMs ? ` (${esc(arrTxt)})` : ''}.</div>`}
    </section>`;
}

function renderWatch() {
  const selected = selectedFlight();
  const f = selected ? withEffectiveStatus(selected) : selected;
  const tracker = state.tracker || {};
  const trackerName = tracker.name || 'elevatex';
  const badge = $('#watch-badge');
  const timingEl = $('#watch-timing');
  const banner = $('#watch-banner');
  const body = $('#watch-body');
  if (!body || !banner || !badge) return;
  if (f && f.status === 'cancelled') {
    badge.className = 'badge red';
    badge.textContent = 'CANCELLED';
    if (timingEl) timingEl.innerHTML = '';
    banner.innerHTML = '';
    body.innerHTML = '<div class="empty">Cancelled flights cannot be opened.<br><span class="muted">They stay on file in red and are view-only.</span></div>';
    stopWatchCycle();
    stopWeatherCycle();
    stopFdUnitCycle();
    return;
  }

  // Tracker status lives in the top-bar pill; the detail panel never shows a popup/warning banner.
  banner.innerHTML = '';

  if (!f) {
    badge.className = 'badge dim';
    badge.textContent = 'no flight plan';
    if (timingEl) timingEl.innerHTML = '';
    body.innerHTML =
      '<div class="empty">No flight plan on file.<br>' +
      '<span class="muted">File a flight plan or select a flight on the left to see its details here.</span></div>';
    stopWatchCycle();
    stopWeatherCycle();
    stopFdUnitCycle();
    return;
  }

  const watchLiveStatus = liveFlightStatusLabel(f);
  badge.className = watchLiveStatus ? 'chip live gsx-phase-chip' : `chip ${esc(f.status)}`;
  badge.textContent = watchLiveStatus || STATUS_LABEL[f.status] || f.status;
  if (timingEl) timingEl.innerHTML = f.status === 'cancelled' ? '<span class="badge red">CANCELLED</span>' : timingChip(f);

  const orig = f.origin.iata || f.origin.icao;
  const destIata = f.dest.iata || f.dest.icao;
  const oTz = f.origin.tz || 'UTC';
  const t = f.track || {};
  const forecast = flightForecast(f, Date.now());
  const destIcao = f.dest?.icao || '';
  const depIcao = f.origin?.icao || '';

  // Live tab — same flight-card format as the phone map card (photo, route, timing-coloured
  // times, progress and the Flight data / Speed & alt graph / More info dropdowns), followed
  // by the timeline and the other flights on this registration.
  const watchCard = renderWatchFlightCard(f);
  const timelineCard = renderTimelineCard(f, forecast);
  const regCard = renderRegistrationCard(f);
  const livePanel = `
      ${watchCard}
      ${timelineCard}
      ${regCard}
      ${(!watchCard && !timelineCard) ? '<div class="wd-empty">No live data yet — the forecast and tracking appear here once the flight is moving.</div>' : ''}`;

  // Weather tab — full-size METAR boards for the arrival and departure airports, cross-fading
  // in and out every 12 s (the pane title says which airport is on show).
  const ws = state.weatherSide === 'departure' ? 'departure' : 'arrival';
  const weatherPanel = `
      <section class="fcard wx-card" data-card="weather">
        <header class="fcard-head">
          <h4>Weather</h4>
        </header>
        <div class="wx-stage">
          <div class="wx-pane${ws === 'arrival' ? ' is-active' : ''}" data-wx-pane="arrival">
            <div class="wx-pane-title"><span>Arrival</span> <b class="mono">${esc(destIcao)}</b>${f.dest?.name ? ` · ${esc(f.dest.name)}` : ''}</div>
            ${weatherSlotHtml(destIcao, f.dest?.city || f.dest?.name || '')}
          </div>
          <div class="wx-pane${ws === 'departure' ? ' is-active' : ''}" data-wx-pane="departure">
            <div class="wx-pane-title"><span>Departure</span> <b class="mono">${esc(depIcao)}</b>${f.origin?.name ? ` · ${esc(f.origin.name)}` : ''}</div>
            ${weatherSlotHtml(depIcao, f.origin?.city || f.origin?.name || '')}
          </div>
        </div>
      </section>`;

  const connectionsPanel = renderConnectionsPanel(f);
  const wt = WATCH_TABS.includes(state.watchTab) ? state.watchTab : 'live';
  const tabBtn = (key, label) => `
        <button type="button" class="wd-tab${wt === key ? ' active' : ''}" role="tab" id="wd-tab-${key}"
                data-watch-tab="${key}" aria-controls="wd-panel-${key}" aria-selected="${wt === key ? 'true' : 'false'}">${label}</button>`;
  const tabPanel = (key, html) => `
      <div class="wd-panel" id="wd-panel-${key}" role="tabpanel" aria-labelledby="wd-tab-${key}" data-watch-panel="${key}"${wt === key ? '' : ' hidden'}>
        ${html}
      </div>`;

  body.innerHTML = `
    <article class="watch-card" data-flight-id="${f.id}" data-etd="${esc(f.etd_utc)}" data-eta="${esc(f.eta_utc)}"
             data-in="${esc(t.in_utc || '')}" data-out="${esc(t.out_utc || '')}" data-off="${esc(t.off_utc || '')}"
             data-on="${esc(t.on_utc || '')}" data-track="${esc(t.status || '')}" data-tz="${esc(oTz)}"
             data-status="${esc(f.status)}" data-released="${f.released ? '1' : '0'}">
      <header class="watch-head">
        <div class="watch-title">
          <div class="watch-ident">
            <span class="flt">${flightNoHtml(f.flight_number)}</span>
            ${f.callsign ? `<span class="watch-callsign mono" title="Callsign imported from SimBrief">${esc(f.callsign)}</span>` : ''}
            <span class="route">${esc(orig)} <i>→</i> ${esc(destIata)}</span>
            ${f.status === 'completed' ? `<button type="button" class="badge blue watch-mine" data-open-recap="${f.id}" title="Open the full Flight recap for this completed flight">FLIGHT RECAP ↗</button>${isMyFlight(f) ? `<button type="button" class="btn small ghost" data-edit-completed="${f.id}" title="Change flight number, callsign, gates or notes of this completed flight">Amend</button>` : ''}` : ''}
            ${isMyFlight(f) && f.status !== 'completed' ? `<button type="button" class="badge blue watch-mine" data-open-myflight="${f.id}" title="Your flight — open the full briefing on the My flight tab">MY FLIGHT ↗</button>` : ''}
            ${isMyFlight(f) && f.status === 'live' && !f.released ? `<button type="button" class="btn small primary release-pill" data-release-open="${f.id}" title="Review the OFP and sign the flight release">Sign &amp; Release</button>` : ''}
            ${f.coordinated && Number(f.timing?.delay_min || 0) > 0 && !f.cancelled && f.status !== 'completed'
              ? `<span class="delay-note" title="Expected delay from the delayed inbound turnaround + return flight estimate + 5 min margin">Expected delay ${Number(f.timing.delay_min)} min</span>` : ''}
            ${f.cancelled ? '<span class="badge red">CANCELLED</span>' : ''}
          </div>
          <div class="watch-sub">
            <span class="badge dim mono">${esc(f.aircraft.reg)}</span>
            <span>${esc(f.aircraft.type_name || f.aircraft.type_icao || '')}</span>
            <span class="watch-pilot">Pilot · <strong>${esc(flightPilotName(f))}</strong></span>
            ${isMyFlight(f) ? '' : '<span class="badge dim watch-preview" title="This flight belongs to another pilot — this is the read-only tracker view.">READ-ONLY</span>'}
          </div>
        </div>
      </header>
      ${renderCountdownCard(f)}
      <nav class="wd-tabs wd-tabs-3" role="tablist" aria-label="Flight details sections">
        ${tabBtn('live', 'Live')}
        ${tabBtn('weather', 'Weather')}
        ${tabBtn('connections', 'Connections')}
      </nav>
      ${tabPanel('live', livePanel)}
      ${tabPanel('weather', weatherPanel)}
      ${tabPanel('connections', connectionsPanel)}
    </article>`;
  loadStationMetar(destIcao);
  loadStationMetar(depIcao);
  ensureOfpPlan(f);
  tickCountdowns();
  scheduleWatchCycle();
  scheduleFdUnitCycle();
  if (wt === 'weather') scheduleWeatherCycle(); else stopWeatherCycle();
}

function tickCountdowns() {
  if (uiSuspended()) return;
  const now = Date.now();
  $$('.watch-card').forEach((card) => {
    const etd = Date.parse(card.dataset.etd);
    const eta = Date.parse(card.dataset.eta);
    const inUtc = card.dataset.in ? Date.parse(card.dataset.in) : null;
    const outUtc = card.dataset.out ? Date.parse(card.dataset.out) : NaN;   // AOBT (off-blocks)
    const offUtc = card.dataset.off ? Date.parse(card.dataset.off) : NaN;   // ATOT (take-off)
    const onUtc = card.dataset.on ? Date.parse(card.dataset.on) : NaN;      // ALDT (landing)
    const trackStatus = String(card.dataset.track || '').toLowerCase();
    const flightStatus = String(card.dataset.status || '');
    const released = card.dataset.released === '1';
    const cancelled = flightStatus === 'cancelled';
    // Trust the backend status so LIVE sections, Past sections and this card agree.
    const completed = flightStatus === 'completed';
    const leftBlocks = completed || Number.isFinite(outUtc) || Number.isFinite(offUtc)
      || ['airborne', 'landed', 'in_block'].includes(trackStatus);
    const airborne = Number.isFinite(offUtc) || ['airborne', 'landed', 'in_block'].includes(trackStatus);
    const cdEl = card.querySelector('[data-countdown]');
    const labelEl = card.querySelector('[data-cd-label]');
    const flight = (state.flights || []).find((x) => x.id === Number(card.dataset.flightId));
    const primaryIsFlightTime = !completed && !cancelled && (leftBlocks || flightStatus === 'live');
    const airborneNow = Boolean(flight && typeof flightIsAirborne === 'function' && flightIsAirborne(flight));
    let flightRemMs = NaN;
    if (flight && primaryIsFlightTime) {
      if (!airborneNow) {
        // On the ground (preflight, boarding, taxi or delayed turnaround): show the
        // planned/estimated flight time and DO NOT count down. Live calculations start
        // only once the aircraft is actually airborne.
        const estMin = Number(flight.air_time_min) > 0 ? Number(flight.air_time_min) : Number(flight.block_min);
        if (Number.isFinite(estMin) && estMin > 0) flightRemMs = estMin * 60000;
      } else {
        const fcNow = flightForecast(flight, now);
        // Flight time remaining = live time to touchdown (from ElevateX/Volanta position
        // + GS). Never zero until landing/on-blocks is actually detected.
        const targetMs = Number.isFinite(fcNow.landingMs) ? fcNow.landingMs
          : (Number.isFinite(fcNow.etaMs) ? fcNow.etaMs : eta);
        flightRemMs = targetMs - now;
        const arrived = Boolean(flight?.track?.on_utc) || Boolean(flight?.track?.in_utc);
        if (arrived) flightRemMs = 0;
        else if (!(flightRemMs > 0)) flightRemMs = 1000;
        flightRemMs = Math.max(0, flightRemMs);
      }
    }

    // A completed flight stops counting up: the card reads STATUS / COMPLETED / PROGRESS / DONE.
    // A cancelled flight reads FLIGHT / CANCELLED. Once live/left blocks the big countdown is
    // FLIGHT TIME REMAINING (or ESTIMATED FLIGHT TIME on the ground); before departure it is
    // the DEPARTURE countdown. No scheduled arrival countdown is shown.
    if (cdEl) {
      cdEl.classList.toggle('is-text', completed || cancelled);
      if (completed) cdEl.textContent = 'COMPLETED';
      else if (cancelled) cdEl.textContent = 'CANCELLED';
      else if (primaryIsFlightTime) cdEl.textContent = Number.isFinite(flightRemMs) ? fmtDur(flightRemMs) : '--:--:--';
      else if (now < etd && !Number.isFinite(outUtc) && !Number.isFinite(offUtc)) cdEl.textContent = fmtDur(etd - now);
      else cdEl.textContent = `+${fmtDur(Math.max(0, now - etd))}`;
    }
    if (labelEl) {
      if (completed) labelEl.textContent = 'STATUS';
      else if (cancelled) labelEl.textContent = 'FLIGHT';
      else if (primaryIsFlightTime) labelEl.textContent = airborneNow ? 'FLIGHT TIME REMAINING' : 'ESTIMATED FLIGHT TIME';
      else if (now < etd && !Number.isFinite(outUtc) && !Number.isFinite(offUtc)) labelEl.textContent = 'DEPARTURE IN';
      else labelEl.textContent = 'DEPARTURE OVERDUE';
    }

    // Milestones are never struck out just because the clock passed them: the OFP one is
    // done when the release is signed, the ground ones only once the aircraft actually moved
    // (off-blocks / take-off reported by the tracker), and the post-departure ones from the
    // actual take-off / landing / on-blocks times (or when the flight is completed).
    const landed = completed || Number.isFinite(onUtc);
    let nextFound = false;
    $$('.milestone', card).forEach((li) => {
      const code = li.dataset.code || '';
      let done;
      if (code === 'OFP') done = completed || released;
      else if (code === 'TAKEOFF') done = completed || airborne;
      else if (code === 'TOD') done = completed || landed || (airborne && now >= Number(li.dataset.at));
      else if (code === 'LANDING') done = landed;
      else if (code === 'ONBLOCK') done = completed;
      else if (code === 'DEBOARDING') done = completed;
      else done = completed || leftBlocks;   // Boarding, Doors closed, Pushback
      li.classList.toggle('done', done);
      const isNext = !done && !nextFound;
      if (isNext) nextFound = true;
      li.classList.toggle('next', isNext);
    });

    // The countdown card shows the ACTUAL phase of the flight (not the next milestone):
    // On stand -> Pushback -> Taxi -> Takeoff -> Airborne -> Landing -> Taxi -> At stand.
    // Before off-blocks the right-hand status follows the SWISS ground sequence instead
    // (go to gate, GSX services, boarding groups, last call, gate closed).
    const phaseEl = card.querySelector('[data-phase-label]');
    const cardFlight = findFlight(Number(card.dataset.flightId));
    const cardOps = (cardFlight && !completed && !cancelled)
      ? departureOpsStatusFor(cardFlight, now) : null;
    const phase = (completed || cancelled) ? 'at_stand'
      : (cardFlight ? flightPhaseFor(cardFlight, now) : flightPhase({
        status: flightStatus,
        trackStatus,
        outMs: outUtc,
        offMs: offUtc,
        onMs: onUtc,
        inMs: inUtc == null ? NaN : inUtc,
        nowMs: now,
        gsxKind: gsxPhaseKind(),
      }));
    const livePhase = cardFlight ? gsxGroundPhaseLabelFor(cardFlight) : '';
    if (phaseEl) phaseEl.textContent = completed ? 'DONE' : cancelled ? 'CANCELLED' : (cardOps ? cardOps.label : (livePhase || phaseLabel(phase)));
    const phaseCaption = card.querySelector('[data-phase-caption]');
    if (phaseCaption) phaseCaption.textContent = completed ? 'PROGRESS' : (cardOps ? cardOps.caption : 'STATUS');
    const offBlocksEl = card.querySelector('[data-cd-offblocks]');
    if (offBlocksEl) {
      const showOffLine = Boolean(flight && !completed && !cancelled && primaryIsFlightTime && !leftBlocks);
      offBlocksEl.hidden = !showOffLine;
      offBlocksEl.innerHTML = showOffLine ? offBlocksCountdownHtml(flight, now) : '';
    }
    // Wind-aware forecast card + the live ETA line in the countdown card tick every second.
    if (flight) {
      const changes = countdownTimeChanges(flight, now);
      const oTzF = flight.origin.tz || 'UTC';
      const dTzF = flight.dest.tz || 'UTC';
      const origF = flight.origin.iata || flight.origin.icao;
      const destF = flight.dest.iata || flight.dest.icao;
      const offCell = countdownTimeCellHtml(flight.filed_etd_utc || flight.etd_utc, changes.offMs, oTzF, origF);
      const onCell = countdownTimeCellHtml(flight.eta_utc, changes.onMs, dTzF, destF);
      const setHtml = (sel, html) => { const el = card.querySelector(sel); if (el && el.innerHTML !== html) el.innerHTML = html; };
      setHtml('[data-cd-off-row]', offCell.row);
      setHtml('[data-cd-off-sub]', esc(offCell.sub));
      setHtml('[data-cd-on-row]', onCell.row);
      setHtml('[data-cd-on-sub]', esc(onCell.sub));
      const airEl = card.querySelector('[data-cd-air]');
      if (airEl) {
        const airNow = fmtFlightMinutes(airTimeMin(flight, now));
        if (airEl.textContent !== airNow) airEl.textContent = airNow;
      }
      updateForecastTickers(card, flight, now);
    }
  });
  updateLegProgress();
  updateLegStripLive();
}

/* ---------- fleet ---------- */

const FLEET_PLANE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.6 13.4 4 11.7V9.1l6.6 1.3V5.1a1.4 1.4 0 0 1 2.8 0v5.3L20 9.1v2.6l-6.6 1.7v3.2l2.1 1.5v1.2L12 18.2l-3.5 1.1v-1.2l2.1-1.5z"/></svg>';

function fmtFlightMinutes(minutes) {
  const total = Math.max(0, Math.round(Number(minutes) || 0));
  const h = Math.floor(total / 60);
  const m = total % 60;
  return `${h}h ${String(m).padStart(2, '0')}m`;
}

function fmtNm(value) {
  const n = Math.max(0, Math.round(Number(value) || 0));
  return `${n.toLocaleString('en-US')} nm`;
}

function fmtFuelKg(value) {
  const n = Math.max(0, Math.round(Number(value) || 0));
  if (n >= 100000) {
    return `${(n / 1000).toLocaleString('en-US', { maximumFractionDigits: 1 })} t`;
  }
  return `${n.toLocaleString('en-US')} kg`;
}

function regFlightStats(regFlights) {
  let totalMin = 0;
  let totalNm = 0;
  let totalFuel = 0;
  for (const f of regFlights) {
    totalMin += Number(f.block_min) || 0;
    totalNm += Number(f.distance_nm) || 0;
    totalFuel += Number(f.fuel_burn_kg) || 0;
  }
  return { totalMin, totalNm, totalFuel };
}

function renderFleet() {
  const board = $('#fleet-board');
  const airlineFiltersEl = $('#fleet-airline-filters');
  const mapViewEl = $('#fleet-map-view');
  if (!board) return;
  const view = ['map', 'maintenance'].includes(state.fleetView) ? state.fleetView : 'list';
  if (view !== 'map' && FLEET_MAP_STATE) destroyFleetMap();
  $$('[data-fleet-view]').forEach((btn) => {
    const on = btn.dataset.fleetView === view;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const setFleetViewState = () => {
    board.classList.toggle('hidden', view !== 'list');
    mapViewEl?.classList.toggle('hidden', view !== 'map');
    $('#fleet-maintenance-view')?.classList.toggle('hidden', view !== 'maintenance');
  };
  const airlines = fleetAirlines();
  const fleet = allFleetAircraft();

  if (view === 'maintenance') {
    setFleetViewState();
    renderMaintenance();
    return;
  }

  if (!fleet.length) {
    if (airlineFiltersEl) airlineFiltersEl.innerHTML = '';
    setFleetViewState();
    if (view === 'map') renderFleetMap([], $('#fleet-map-side'));
    else board.innerHTML = '<div class="empty">No airframes in your fleet yet. Use <strong>+ Register airframe</strong> above to add your first aircraft.</div>';
    if (state.fleetQuery && $('#fleet-search')) $('#fleet-search').value = '';
    return;
  }

  const flights = state.flights || [];
  const cards = fleet.map((ac) => {
    const regFlights = flights.filter((f) => f.aircraft.reg === ac.reg);
    const overrideLoc = aircraftLocationOverride(ac.reg);
    const loc = locationSummary(regFlights, ac.reg);
    const sorted = [...regFlights].sort((a, b) => Date.parse(a.etd_utc) - Date.parse(b.etd_utc));
    const liveAir = sorted.find((f) => flightIsAirborne(f)) || null;
    const liveGround = sorted.find((f) => f.status === 'live' && !flightIsAirborne(f)) || null;
    const live = liveAir || liveGround || null;
    const upcoming = sorted.find((f) => f.status === 'upcoming') || null;
    const completed = sorted
      .filter((f) => f.status === 'completed')
      .sort((a, b) => Date.parse(b.eta_utc) - Date.parse(a.eta_utc));
    const last = completed[0] || null;
    const todayCount = regFlights.filter(isTodayFlight).length;
    const stats = regFlightStats(regFlights);
    const category = String(ac.category || 'medium').toLowerCase();
    const extra = OUTSTATION_EXTRA[category] || 10;
    const minTurnText = ac.min_turn != null ? `${ac.min_turn}'` : 'N/A';
    const fuelFlow = Number(regFlights[0]?.fuel_flow_kg_h) || 0;
    const fuelHint = fuelFlow
      ? `Estimated: block time × typical ${ac.type_icao || 'aircraft'} fuel flow (${fuelFlow} kg/h). Not a flight-plan figure.`
      : 'Estimated from block time and typical fuel flow for this aircraft type. Not a flight-plan figure.';

    let chip;
    let stateKey;
    if (liveAir) {
      chip = '<span class="chip live">IN FLIGHT</span>';
      stateKey = 'live';
    } else if (liveGround) {
      chip = '<span class="chip completed">ON STAND</span>';
      stateKey = 'ground';
    } else if (upcoming) {
      chip = '<span class="chip upcoming">SCHEDULED</span>';
      stateKey = 'scheduled';
    } else if (last) {
      chip = '<span class="chip completed">ON STAND</span>';
      stateKey = 'ground';
    } else if (overrideLoc) {
      chip = '<span class="chip completed">ON STAND</span>';
      stateKey = 'ground';
    } else {
      chip = '<span class="badge dim">IDLE</span>';
      stateKey = 'idle';
    }

    let nextMain = 'N/A';
    let nextSub = 'Nothing scheduled';
    if (upcoming) {
      const orig = upcoming.origin.iata || upcoming.origin.icao;
      const dest = upcoming.dest.iata || upcoming.dest.icao;
      nextMain = `${esc(upcoming.flight_number)} · ${esc(upcoming.etd_local)} ${esc(orig)} → ${esc(dest)}`;
      nextSub = `${esc(upcoming.eta_local)} ${esc(dest)} LT · ${esc(dateInTz(upcoming.etd_utc, upcoming.origin.tz || 'UTC'))}`;
    } else if (liveAir) {
      const orig = liveAir.origin.iata || liveAir.origin.icao;
      const dest = liveAir.dest.iata || liveAir.dest.icao;
      nextMain = `${esc(liveAir.flight_number)} · ${esc(orig)} → ${esc(dest)}`;
      nextSub = `ETA ${esc(liveAir.eta_local)} ${esc(dest)} LT`;
    } else if (liveGround) {
      nextSub = `Last flight ${esc(liveGround.flight_number)} · on stand at ${esc(liveGround.dest.iata || liveGround.dest.icao)}`;
    } else if (last) {
      nextSub = `Last flight ${esc(last.flight_number)}`;
    } else if (overrideLoc) {
      nextMain = `Moved to ${esc(overrideLoc)}`;
      nextSub = 'Manual current location - clears when next flight is filed';
    }

    const baseSet = new Set((state.homeBases || ['LSZH', 'LSGG']).map((b) => String(b).toUpperCase()));
    const baseReturnFlight = sorted.find((f) =>
      (f.status === 'live' || f.status === 'upcoming') && baseSet.has(String(f.dest?.icao || '').toUpperCase()));
    let baseReturn = '';
    if (baseReturnFlight) {
      const baseCode = baseReturnFlight.dest.iata || baseReturnFlight.dest.icao;
      const baseDate = shortDateInTz(baseReturnFlight.eta_utc, baseReturnFlight.dest.tz || 'UTC');
      baseReturn = `Back ${baseCode} ${baseReturnFlight.eta_local} LT${baseDate ? ` · ${baseDate}` : ''}`;
    }
    const locSub = loc.kind === 'home' ? 'Home base · ZRH / GVA' : loc.sub;
    const timingFlight = liveAir || liveGround || upcoming;
    const pilotName = timingFlight?.pilot?.name || last?.pilot?.name || '';
    // Prefer the full-size airframe photo in the wide strip (crisp with cover); fall back
    // to the thumbnail when only that is available. CSS uses object-fit: cover so the
    // natural aspect ratio is preserved (centre-cropped, never stretched).
    const stripPhoto = ac.photo_url || ac.photo_thumb_url || '';
    const thumb = `<span class="fleet-thumb">${FLEET_PLANE_SVG}${stripPhoto ? `<img src="${esc(stripPhoto)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="if(this.dataset.fb){this.remove();}else{this.dataset.fb='1';this.src='${esc(ac.photo_thumb_url || '')}';}" />` : ''}</span>`;
    // Fleet map is airport-only: NO live tracker position on this map (aircraft never move on
    // it). An airborne flight stays at its departure airport; it appears at the destination
    // once it has arrived there. Upcoming flights sit at their departure airport, idle ones
    // at the destination of their last flight (hidden entirely when idle).
    let mapLat = NaN, mapLon = NaN;
    {
      let ap = overrideLoc ? (airportByIcao(overrideLoc) || airportByCode(overrideLoc)) : null;
      if (!ap) {
        if (liveAir) ap = liveAir.origin;
        else if (liveGround) {
          const tr = liveGround.track || {};
          const arrived = tr.on_utc || tr.in_utc || ['landed', 'in_block'].includes(String(tr.status || '').toLowerCase());
          ap = arrived ? liveGround.dest : liveGround.origin;
        } else if (upcoming) ap = upcoming.origin;
        else if (last) ap = last.dest;
      }
      const aLat = Number(ap && ap.lat), aLon = Number(ap && ap.lon);
      if (Number.isFinite(aLat) && Number.isFinite(aLon)) { mapLat = aLat; mapLon = aLon; }
    }
    const mapStatusText = liveAir ? 'IN FLIGHT' : liveGround ? 'ON STAND' : upcoming ? 'SCHEDULED' : (last || overrideLoc) ? 'ON STAND' : 'IDLE';
    const mapInfo = stateKey !== 'idle' && Number.isFinite(mapLat) && Number.isFinite(mapLon)
      ? {
          reg: ac.reg, airlineIcao: ac.airline_icao, stateKey,
          lat: mapLat, lon: mapLon, statusText: mapStatusText,
          title: loc.title, sub: loc.sub, airlineName: ac.airline_name,
          type: ac.type_icao || ac.type_name || '',
        }
      : null;
    return {
      stateKey,
      airlineIcao: ac.airline_icao,
      airlineName: ac.airline_name,
      mapInfo,
      search: [
        ac.reg, ac.type_icao, ac.type_name, ac.msn,
        ac.manufacturer, ac.model, ac.operator, ac.owner, ac.icao24,
        ac.airline_name, ac.airline_icao, ac.airline_iata,
      ].filter(Boolean).join(' ').toLowerCase(),
      html: `
        <article class="fleet-row ${stateKey === 'live' ? 'is-live' : ''}" data-fleet-reg="${esc(ac.reg)}" tabindex="0" aria-label="Open airframe profile for ${esc(ac.reg)}">
          ${thumb}
          <div class="fleet-row-content">
            <div class="fleet-row-top">
              <div class="fleet-row-id-text">
                <span class="fleet-reg mono">${esc(ac.reg)}</span>
                <span class="fleet-model">${esc(ac.type_name || ac.type_icao)}</span>
                <span class="fleet-code mono">${esc(ac.type_icao)}${ac.msn ? ` · MSN ${esc(ac.msn)}` : ''}</span>
              </div>
              <div class="fleet-row-status">${chip}${timingFlight ? timingChip(timingFlight) : ''}</div>
              <div class="fleet-row-loc">
                <span class="label">Location</span>
                <strong>${esc(loc.title)}</strong>
                <small>${esc(locSub)}</small>
              </div>
              <div class="fleet-row-next">
                <span class="label">Next flight</span>
                <strong class="mono">${nextMain}</strong>
                <small>${nextSub}</small>
                ${pilotName ? `<small class="fleet-pilot">Pilot · ${esc(pilotName)}</small>` : ''}
                ${baseReturn ? `<small class="fleet-base-return">↩ ${esc(baseReturn)}</small>` : ''}
              </div>
              <div class="fleet-row-actions">
                <button type="button" class="btn tiny ghost" data-fleet-profile="${esc(ac.reg)}" title="Open profile for ${esc(ac.reg)}">Profile</button>
                <button type="button" class="btn tiny ghost" data-fleet-schedule="${esc(ac.reg)}" title="Open aircraft schedule for ${esc(ac.reg)}">Schedule</button>
                <button type="button" class="btn tiny ghost" data-fleet-rotation="${esc(ac.reg)}" title="View flights for ${esc(ac.reg)}">Flights</button>
                <button type="button" class="btn tiny ghost" data-fleet-file="${esc(ac.reg)}" title="File a flight with ${esc(ac.reg)}">File flight</button>
              </div>
            </div>
            <div class="fleet-row-stats">
              <div>
                <span class="label">Total flight time</span>
                <strong class="mono">${esc(fmtFlightMinutes(stats.totalMin))}</strong>
                <small>${regFlights.length} ${regFlights.length === 1 ? 'flight' : 'flights'} · ${todayCount} today</small>
              </div>
              <div>
                <span class="label">Total distance</span>
                <strong class="mono">${esc(fmtNm(stats.totalNm))}</strong>
                <small>great-circle total</small>
              </div>
              <div>
                <span class="label">Est. fuel burn</span>
                <strong class="mono" title="${esc(fuelHint)}">${esc(fmtFuelKg(stats.totalFuel))}</strong>
                <small>block-time estimate</small>
              </div>
              <div>
                <span class="label">Min gap</span>
                <strong class="mono">${esc(minTurnText)}</strong>
                <small title="Outstation = any airport other than the SWISS home bases ZRH / GVA">+${extra}' at outstations (non-base)</small>
              </div>
            </div>
          </div>
        </article>`,
    };
  });

  const liveCount = cards.filter((c) => c.stateKey === 'live').length;
  const schedCount = cards.filter((c) => c.stateKey === 'scheduled').length;
  const groundCount = cards.filter((c) => c.stateKey === 'ground').length;
  const idleCount = cards.filter((c) => c.stateKey === 'idle').length;
  const airlineCounts = {};
  airlines.forEach((al) => { airlineCounts[al.icao] = 0; });
  cards.forEach((c) => { airlineCounts[c.airlineIcao] = (airlineCounts[c.airlineIcao] || 0) + 1; });

  if (airlineFiltersEl) {
    const airlineDefs = [
      ['all', 'All airlines', fleet.length],
      ...airlines.map((al) => [al.icao, airlineDisplayName(al), airlineCounts[al.icao] || 0]),
    ];
    airlineFiltersEl.innerHTML = airlineDefs.map(([key, label, count]) =>
      `<button type="button" class="fleet-filter airline-filter${state.fleetAirline === key ? ' active' : ''}" data-fleet-airline-filter="${esc(key)}" aria-pressed="${state.fleetAirline === key}">${esc(label)} <span>${count}</span></button>`).join('');
  }

  const query = (state.fleetQuery || '').trim().toLowerCase();
  const visible = cards.filter((c) => {
    if (state.fleetAirline !== 'all' && c.airlineIcao !== state.fleetAirline) return false;
    if (query && !c.search.includes(query)) return false;
    return true;
  });

  if (view === 'map') {
    setFleetViewState();
    renderFleetMap(visible.map((c) => c.mapInfo).filter(Boolean), $('#fleet-map-side'));
    return;
  }
  setFleetViewState();
  if (!visible.length) {
    const msg = query
      ? `No aircraft match “${esc(state.fleetQuery.trim())}”.`
      : 'No aircraft match the selected airline filter.';
    board.innerHTML = `<div class="empty">${msg}</div>`;
    return;
  }

  const html = [];
  airlines.forEach((al) => {
    const airlineCards = visible.filter((c) => c.airlineIcao === al.icao);
    if (!airlineCards.length) return;
    const airlineLogo = AIRLINE_LOGOS[String(al.icao || '').toUpperCase()];
    const airlineBrand = airlineLogo
      ? `<span class="fleet-airline-logo"><img src="${esc(airlineLogo.src)}" alt="${esc(airlineLogo.name)}" /></span>`
      : `<span class="airline-dot" aria-hidden="true"></span>
            <div>
              <h2>${esc(airlineDisplayName(al))}</h2>
              <span class="fleet-airline-sub">${esc(al.name)} · ${esc(al.iata || '')} ${esc(al.icao)}</span>
            </div>`;
    html.push(`
      <section class="fleet-airline airline-${esc(String(al.icao).toLowerCase())}" aria-label="${esc(al.name)} fleet">
        <header class="fleet-airline-head">
          <div class="fleet-airline-title">
            ${airlineBrand}
          </div>
          <span class="fleet-airline-count">${airlineCards.length} ${airlineCards.length === 1 ? 'aircraft' : 'aircraft'}</span>
        </header>
        <div class="fleet-rows">${airlineCards.map((c) => c.html).join('')}</div>
      </section>`);
  });
  board.innerHTML = html.join('');
}

/* ---------- Fleet maintenance tab: periodic checks per aircraft ---------- */

let MAINTENANCE_CACHE = null;
let MAINTENANCE_FETCHING = null;

// Concurrent callers share the SAME in-flight request (they must never receive a null or
// stale cache while the refresh is still running).
function fetchMaintenance() {
  if (MAINTENANCE_FETCHING) return MAINTENANCE_FETCHING;
  MAINTENANCE_FETCHING = api('/api/maintenance').then((data) => {
    MAINTENANCE_CACHE = data;
    return data;
  }).finally(() => {
    MAINTENANCE_FETCHING = null;
  });
  return MAINTENANCE_FETCHING;
}

// ---------- Maintenance glossary pop-up tips ----------
// Definitions shown when clicking a term, status chip or the Maintenance guide button.
const MAINT_GLOSSARY = {
  upcoming: { group: 'Overview', title: 'Upcoming maintenance', body: 'Shows active aircraft that have a check due (check due / due now / overdue) or a check coming due within the next 10 days. Idle aircraft with no live, scheduled or completed flight are hidden. Rows are sorted with the most urgent/earliest check first.' },
  status_ok: { group: 'Status', title: 'AIRWORTHY', body: 'No maintenance check is due. The aircraft is within all check limits and can be dispatched normally.' },
  status_warning: { group: 'Status', title: 'CHECK DUE', body: 'A check is due soon (within the upcoming window or inside its limit). Keep flying is possible in Dispatch, but plan maintenance at the check location; the row appears here so you can prepare early.' },
  status_critical: { group: 'Status', title: 'DUE NOW', body: 'The check limit has been reached. The aircraft needs that check now; press Service now / Complete check once it has been carried out in the sim.' },
  status_expired: { group: 'Status', title: 'OVERDUE', body: 'The check is past its due limit. It should be serviced immediately; Dispatch highlights it in red and the aircraft remains listed here until the check is completed.' },
  weekly: { group: 'Check types', title: 'Weekly check', body: 'A line check repeated every week. It is normally done at a served line station (ZRH / GVA) on a normal scheduled flight; completing it resets the weekly interval.' },
  a: { group: 'Check types', title: 'A check', body: 'A light line-maintenance check (letter check A) performed at a served station during a normal scheduled flight. Due by flight hours and/or landings depending on the type.' },
  c: { group: 'Check types', title: 'C check', body: 'A heavy maintenance check done at the airline C/D base (for example EHBK Maastricht, LMML Malta or VHHH Hong Kong). If the base is not served by the schedule, position the aircraft there with an empty ferry flight.' },
  d: { group: 'Check types', title: 'D check', body: 'The most extensive heavy check (hangar check). It follows the same C/D base and ferry rules as a C check and is always listed last in the checks list.' },
  flight_hours: { group: 'Check types', title: 'Flight hours (FH)', body: 'Accumulated flight time used for maintenance intervals. Flight hours are added from completed flights; the checks show how many hours remain until the next due point.' },
  landings: { group: 'Check types', title: 'Landings', body: 'Number of landings counted since the last check. Some checks are due by landings and/or flight hours; the check card shows the count since it was last done.' },
  remaining: { group: 'Status', title: 'Remaining', body: 'Time left until the check is due, shown in calendar days or flight hours. When it reaches zero (or goes negative) the check is due now / overdue.' },
  due_within: { group: 'Status', title: 'Due within 10 days', body: 'The check is still AIRWORTHY, but its calendar due date or projected flight-hour date falls inside the next 10 days. It is included in Upcoming maintenance so it can be planned before it becomes due.' },
  check_location: { group: 'Locations', title: 'Check location', body: 'The airport where this check must be carried out. If the airline serves it, fly a normal flight and stop there; if it is marked FERRY the station is not served and the aircraft must be positioned with an empty ferry flight.' },
  ferry: { group: 'Locations', title: 'FERRY (empty positioning)', body: 'The maintenance station is not served by the airline regular network. Position the aircraft there on an empty ferry flight: file a flight with this aircraft departing from its current airport to the maintenance airport.' },
  current_location: { group: 'Locations', title: 'Current location', body: 'Where the aircraft is now. It follows the aircraft last flight, or a manual location set with Move aircraft in the airframe profile (Fleet -> aircraft -> Fleet settings -> Current location).' },
  base: { group: 'Locations', title: 'C/D base', body: 'The maintenance base for heavy C and D checks. Aircraft must be positioned at this airport for those checks.' },
  line: { group: 'Locations', title: 'Weekly / A line', body: 'The station where weekly and A line checks are carried out - a served line station, normally ZRH or GVA.' },
  hangar: { group: 'Locations', title: 'Hangar / stand', body: 'Optional parking note for where the aircraft stays during maintenance (for example Hangar 7 - Stand 42). It is shown on maintenance strips and in the detail drawer.' },
  action_complete: { group: 'Actions', title: 'Complete check / Service now', body: 'Press after the check has been carried out in the sim. Dispatch resets that check interval (flight hours, landings and calendar due date) and removes it from the upcoming list if no other check is due.' },
  swap: { group: 'Planning', title: 'Swap plan', body: 'Plans C/D check deliveries so a replacement aircraft arrives on the day another aircraft comes out of the hangar. Deliveries are never late and up to 60 days early; otherwise the crew deadheads home. Each delivery can be assigned to a pilot.' },
  activity: { group: 'Overview', title: 'Aircraft activity', body: 'IN FLIGHT / ON STAND / SCHEDULED comes from the aircraft filed flights. Idle aircraft (no live, scheduled or recent completed flight) are hidden from the Upcoming maintenance board.' },
  guide: { group: 'Overview', title: 'Maintenance guide', body: 'Click any highlighted term, status chip or check name for its definition. This guide lists every term used on the Maintenance tab.' },
};

function maintTip(key, text, cls = '') {
  const item = MAINT_GLOSSARY[key];
  if (!item) return esc(text || '');
  return `<span class="maint-tip-term ${cls}" data-maint-tip="${esc(key)}" role="button" tabindex="0" title="Click for definition: ${esc(item.title)}">${esc(text || item.title)}</span>`;
}

function maintTipBtn(key, label = '?') {
  const item = MAINT_GLOSSARY[key];
  return `<button type="button" class="maint-tip-btn" data-maint-tip="${esc(key)}" aria-label="Definition: ${esc(item ? item.title : key)}" title="What is this?">${esc(label)}</button>`;
}

function closeMaintTip() {
  const pop = document.getElementById('maint-tip-pop');
  if (!pop) return;
  pop.classList.add('hidden');
  pop.dataset.tipKey = '';
}

function openMaintTip(key, anchor) {
  const pop = document.getElementById('maint-tip-pop');
  if (!pop) return;
  const item = MAINT_GLOSSARY[key];
  if (!item) return;
  if (pop.dataset.tipKey === key && !pop.classList.contains('hidden')) { closeMaintTip(); return; }
  if (key === 'guide') {
    const groups = [];
    for (const [k, v] of Object.entries(MAINT_GLOSSARY)) {
      if (k === 'guide') continue;
      let g = groups.find((x) => x.name === v.group);
      if (!g) { g = { name: v.group, items: [] }; groups.push(g); }
      g.items.push(v);
    }
    pop.innerHTML = `<div class="maint-tip-head"><b>Maintenance guide</b><button type="button" class="maint-tip-close" data-close-maint-tip aria-label="Close tips">&times;</button></div>
      <div class="maint-tip-body">${groups.map((g) => `<div class="maint-tip-group"><h5>${esc(g.name)}</h5>${g.items.map((v) => `<div class="maint-tip-item"><b>${esc(v.title)}</b><span>${esc(v.body)}</span></div>`).join('')}</div>`).join('')}</div>`;
  } else {
    pop.innerHTML = `<div class="maint-tip-head"><b>${esc(item.title)}</b><button type="button" class="maint-tip-close" data-close-maint-tip aria-label="Close tip">&times;</button></div>
      <div class="maint-tip-body"><p>${esc(item.body)}</p></div>`;
  }
  pop.dataset.tipKey = key;
  pop.classList.remove('hidden');
  const r = anchor && anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : { left: 20, right: 20, top: 80, bottom: 80, width: 0, height: 0 };
  const pw = pop.offsetWidth || 360, ph = pop.offsetHeight || 160;
  let left = Math.min(window.innerWidth - pw - 12, Math.max(12, r.left + r.width / 2 - pw / 2));
  let top = r.bottom + 8;
  if (top + ph > window.innerHeight - 12) top = Math.max(12, r.top - ph - 8);
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
}

function checkStatusChip(status) {
  const map = {
    ok: { label: 'AIRWORTHY', class: 'chip ok' },
    warning: { label: 'CHECK DUE', class: 'chip warning' },
    critical: { label: 'DUE NOW', class: 'chip critical' },
    expired: { label: 'OVERDUE', class: 'chip expired' },
  };
  const m = map[status] || map.ok;
  const tipKey = `status_${status in map ? status : 'ok'}`;
  return `<span class="${m.class} maint-tip-term" data-maint-tip="${tipKey}" title="Click for definition: ${m.label}">${m.label}</span>`;
}

function fmtRemaining(c) {
  if (c.remaining_fh !== null && c.remaining_fh !== undefined) {
    return `${Math.max(0, Number(c.remaining_fh)).toFixed(1)} flight hours`;
  }
  if (c.remaining_seconds !== null && c.remaining_seconds !== undefined) {
    const diffH = Math.max(0, Number(c.remaining_seconds) / 3600);
    if (diffH < 24) return `${diffH.toFixed(1)} h`;
    const diffD = diffH / 24;
    if (diffD < 30) return `${Math.floor(diffD)} d`;
    return `${(diffD / 30).toFixed(1)} mo`;
  }
  return '—';
}

const MAINT_BASE_NAMES = {
  EHBK: 'Maastricht', LMML: 'Malta', VHHH: 'Hong Kong',
  LZIB: 'Bratislava', EGSH: 'Norwich', LSZH: 'Zurich',
};
// Short station labels for maintenance locations (weekly/A line + C/D base).
const MAINT_LOC_LABELS = {
  LSZH: 'ZRH', LSGG: 'GVA',
  EHBK: 'EHBK · Maastricht', LMML: 'LMML · Malta', VHHH: 'VHHH · Hong Kong',
  LZIB: 'LZIB · Bratislava', EGSH: 'EGSH · Norwich',
};
const MAINT_TYPE_NAMES = { weekly: 'Weekly', a: 'A', c: 'C', d: 'D' };
const MAINT_STATUS_WORDS = { expired: 'overdue', critical: 'due now', warning: 'check due' };
const MAINT_STATUS_ORDER = { expired: 4, critical: 3, warning: 2, ok: 1 };
// Checks are always listed from the smallest to the heaviest: Weekly, A, C, D check — the
// D check sits at the bottom of the list (even when its due date is far away).
const MAINT_CHECK_ORDER = { weekly: 0, a: 1, c: 2, d: 3 };
function orderMaintChecks(checks) {
  return (checks || []).slice().sort((a, b) => {
    const oa = MAINT_CHECK_ORDER[a.check_type] ?? 9;
    const ob = MAINT_CHECK_ORDER[b.check_type] ?? 9;
    if (oa !== ob) return oa - ob;
    return maintCheckDueMs(a) - maintCheckDueMs(b);
  });
}

function maintLocLabel(locations) {
  const list = locations || [];
  if (!list.length) return '';
  return list.map((l) => MAINT_LOC_LABELS[l] || l).join(' / ');
}

function maintDueText(c) {
  if (c.due_fh !== null && c.due_fh !== undefined) {
    return `Due at ${Math.max(0, Math.round(Number(c.due_fh)))} flight hours`;
  }
  if (c.due_utc) return `Due ${shortDateTime(c.due_utc)}`;
  return '';
}

// Chronological ordering key for a check: its due moment (calendar due date, or the
// projected due time of a flight-hour check).  Soonest first, unknown last.
function maintCheckDueMs(c) {
  const iso = (c && (c.est_due_utc || c.due_utc)) || '';
  const t = iso ? Date.parse(iso) : NaN;
  return Number.isFinite(t) ? t : Number.POSITIVE_INFINITY;
}

function maintEarliestDueMs(entry) {
  let best = Number.POSITIVE_INFINITY;
  for (const c of (entry && entry.checks) || []) best = Math.min(best, maintCheckDueMs(c));
  return best;
}

// Upcoming maintenance: the Maintenance tab lists aircraft with a check that is already due
// (check due / due now / overdue) OR whose next check falls due within the next 10 days —
// calendar due date, or the projected date of a flight-hour check.
const MAINT_UPCOMING_DAYS = 10;
function maintCheckUpcomingSoon(c, nowMs = Date.now()) {
  if (!c) return false;
  if (c.status && c.status !== 'ok') return true;
  const rem = c.remaining_seconds;
  if (rem !== null && rem !== undefined && Number.isFinite(Number(rem))) {
    return Number(rem) <= MAINT_UPCOMING_DAYS * 86400;
  }
  const dueMs = maintCheckDueMs(c);
  return Number.isFinite(dueMs) && dueMs - nowMs <= MAINT_UPCOMING_DAYS * 86400 * 1000;
}
function maintUpcomingSoon(entry) {
  return ((entry && entry.checks) || []).some((c) => maintCheckUpcomingSoon(c));
}

function maintWorstStatus(checks) {
  let worst = 'ok';
  for (const c of checks || []) {
    if ((MAINT_STATUS_ORDER[c.status] || 0) > (MAINT_STATUS_ORDER[worst] || 0)) worst = c.status;
  }
  return worst;
}

// Same activity classification as the Fleet list: LIVE / ON STAND / SCHEDULED / IDLE.
// IDLE = no live, scheduled or completed flight at all.
function maintAircraftActivity(reg) {
  const flights = (state.flights || []).filter((f) => f.aircraft && f.aircraft.reg === reg);
  const sorted = [...flights].sort((a, b) => Date.parse(a.etd_utc) - Date.parse(b.etd_utc));
  const liveAir = sorted.find((f) => flightIsAirborne(f)) || null;
  const liveGround = sorted.find((f) => f.status === 'live' && !flightIsAirborne(f)) || null;
  const upcoming = sorted.find((f) => f.status === 'upcoming') || null;
  const last = sorted.filter((f) => f.status === 'completed')
    .sort((a, b) => Date.parse(b.eta_utc) - Date.parse(a.eta_utc))[0] || null;
  const live = liveAir || liveGround || null;
  return { liveAir, liveGround, live, upcoming, last, sorted, flights, active: Boolean(live || upcoming || last) };
}

function maintStateChip(activity) {
  if (activity.liveAir) return '<span class="chip live">IN FLIGHT</span>';
  if (activity.liveGround) return '<span class="chip completed">ON STAND</span>';
  if (activity.upcoming) return '<span class="chip upcoming">SCHEDULED</span>';
  return '<span class="chip completed">ON STAND</span>';
}

function maintNextFlight(activity) {
  const { upcoming, liveAir, liveGround, last } = activity;
  if (upcoming) {
    const orig = upcoming.origin.iata || upcoming.origin.icao;
    const dest = upcoming.dest.iata || upcoming.dest.icao;
    return {
      main: `${esc(upcoming.flight_number)} · ${esc(upcoming.etd_local)} ${esc(orig)} → ${esc(dest)}`,
      sub: `${esc(upcoming.eta_local)} ${esc(dest)} LT · ${esc(dateInTz(upcoming.etd_utc, upcoming.origin.tz || 'UTC'))}`,
    };
  }
  if (liveAir) {
    const orig = liveAir.origin.iata || liveAir.origin.icao;
    const dest = liveAir.dest.iata || liveAir.dest.icao;
    return {
      main: `${esc(liveAir.flight_number)} · ${esc(orig)} → ${esc(dest)}`,
      sub: `ETA ${esc(liveAir.eta_local)} ${esc(dest)} LT`,
    };
  }
  if (liveGround) {
    return {
      main: 'N/A',
      sub: `Last flight ${esc(liveGround.flight_number)} · on stand at ${esc(liveGround.dest.iata || liveGround.dest.icao)}`,
    };
  }
  if (last) return { main: 'N/A', sub: `Last flight ${esc(last.flight_number)}` };
  return { main: 'N/A', sub: 'Nothing scheduled' };
}

// One check as a clean card inside the maintenance drawer.
function maintCheckCard(c, acReg) {
  const blocked = c.status === 'expired' || c.status === 'critical';
  const canComplete = c.status !== 'ok';
  const name = `${MAINT_TYPE_NAMES[c.check_type] || c.check_type} check`;
  const remaining = fmtRemaining(c);
  const due = maintDueText(c);
  const loc = maintLocLabel(c.locations) || '—';
  const modes = c.location_modes || [];
  const primaryMode = modes.length ? (modes[0].mode || 'normal') : 'normal';
  const modeTag = primaryMode === 'ferry'
    ? '<span class="mcheck-mode mcheck-mode--ferry">Ferry · empty flight</span>'
    : '<span class="mcheck-mode mcheck-mode--normal">Normal flight</span>';
  let note;
  if (primaryMode === 'ferry') {
    note = 'Station not served by the airline — position the aircraft on an empty ferry flight.';
  } else if (c.check_type === 'c' || c.check_type === 'd') {
    note = 'Station served by the airline — fly a normal flight and stop the aircraft for maintenance on arrival.';
  } else {
    note = 'Line check at a served station — normal scheduled flight.';
  }
  const since = `${c.fh_since != null ? c.fh_since : 0} flight hours · ${c.landings_since != null ? c.landings_since : 0} landings since last check`;
  const last = c.last_done_utc ? shortDateTime(c.last_done_utc) : 'Never';
  const btn = canComplete
    ? `<button type="button" class="btn small ${blocked ? 'primary' : 'ghost'}" data-maint-complete="${esc(acReg)}|${esc(c.check_type)}">${c.status === 'warning' ? 'Complete check' : 'Service now'}</button>`
    : '';
  return `
    <div class="mcheck mcheck--${c.status}" data-check="${c.check_type}" data-reg="${esc(acReg)}">
      <div class="mcheck-head">
        <span class="mcheck-name">${maintTip(c.check_type, name)}</span>
        ${checkStatusChip(c.status)}
      </div>
      <div class="mcheck-main">
        <span class="mcheck-remaining">${maintTip('remaining', `${remaining} left`)}</span>
        ${due ? `<span class="mcheck-due">${esc(due)}</span>` : ''}
      </div>
      <dl class="mcheck-facts">
        <div><dt>${maintTip('check_location', 'Check location')}</dt><dd>${esc(loc)} ${modeTag}</dd></div>
        <div><dt>Last done</dt><dd>${esc(last)} · ${esc(since)}</dd></div>
      </dl>
      <p class="mcheck-note">${esc(note)}</p>
      ${btn ? `<div class="mcheck-action"><span class="maint-tip-inline">${maintTipBtn('action_complete')}</span>${btn}</div>` : ''}
    </div>`;
}

function shortDateTime(isoStr) {
  if (!isoStr) return '—';
  try {
    const d = new Date(String(isoStr).replace('Z', '+00:00'));
    return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  } catch { return String(isoStr); }
}

// Minimal maintenance strip: 300px photo slot + only the essentials
// (registration, type, status, which check is due with time left, due date,
// current location and where the check needs to be done).
// Full details live in the slide-in drawer opened when the strip is clicked.
function maintTopDue(entry) {
  const checks = entry.checks || [];
  const due = checks.filter((c) => c.status !== 'ok');
  // Already-due checks win; otherwise (AIRWORTHY aircraft listed because a check is due within
  // the next 10 days) show the check that comes due soonest.
  const pool = (due.length ? due : checks).slice();
  if (!pool.length) return null;
  pool.sort((a, b) => {
    const da = maintCheckDueMs(a);
    const db = maintCheckDueMs(b);
    if (da !== db) return da - db;
    return (MAINT_STATUS_ORDER[b.status] || 0) - (MAINT_STATUS_ORDER[a.status] || 0);
  });
  return pool[0];
}

const AIRLINE_LOGOS = {
  SWR: { src: '/static/swiss-logo-official.svg', name: 'SWISS' },
  EDW: { src: '/static/airline-edelweiss.svg', name: 'Edelweiss' },
  OAW: { src: '/static/airline-helvetic.svg', name: 'Helvetic' },
  CSW: { src: '/static/airline-chair.svg', name: 'Chair' },
};

function airlineLogoChip(ac) {
  const code = String((ac && ac.airline_icao) || '').toUpperCase();
  const logo = AIRLINE_LOGOS[code];
  if (!logo) return '';
  return `<span class="airline-logo-chip" title="${esc(logo.name)}"><img src="${esc(logo.src)}" alt="${esc(logo.name)}" /></span>`;
}

function maintDueInfo(top) {
  const statusWord = { expired: 'Overdue', critical: 'Due now', warning: 'Check due' }[top.status] || '';
  const due = maintDueText(top);
  return [statusWord, due].filter(Boolean).join(' · ');
}

function maintStrip(entry, ac) {
  const reg = entry.reg;
  const activity = maintAircraftActivity(reg);
  const stripPhoto = ac.photo_url || ac.photo_thumb_url || '';
  const thumb = `<span class="fleet-thumb">${FLEET_PLANE_SVG}${stripPhoto ? `<img src="${esc(stripPhoto)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="if(this.dataset.fb){this.remove();}else{this.dataset.fb='1';this.src='${esc(ac.photo_thumb_url || '')}';}" />` : ''}</span>`;
  const typeName = ac.type_name || ac.type_icao || entry.type_icao || '';
  const top = maintTopDue(entry);
  const dueCount = (entry.checks || []).filter((c) => c.status !== 'ok').length;
  const nowLoc = locationSummary(activity.flights || []);
  const nowLabel = nowLoc?.title || '—';
  const checkName = top ? (MAINT_TYPE_NAMES[top.check_type] || top.check_type) : '';
  const remaining = top ? fmtRemaining(top) : '—';
  const info = top ? maintDueInfo(top) : '';
  const more = dueCount > 1 ? ` · +${dueCount - 1} more` : '';
  const checkLoc = maintLocLabel(top?.locations)
    || (entry.maintenance_base ? (MAINT_LOC_LABELS[entry.maintenance_base] || entry.maintenance_base) : '—');
  const topMode = (top?.location_modes || [])[0]?.mode || 'normal';
  const modeTag = topMode === 'ferry' ? ' <span class="maint-mode maint-mode--ferry">FERRY</span>' : '';
  const hangar = String(ac.maint_location || '').trim();
  return `
    <article class="fleet-row maint-strip maint-strip--${entry.worst}" data-maint-reg="${esc(reg)}" tabindex="0" role="button" aria-label="Open maintenance details for ${esc(reg)}">
      ${thumb}
      <div class="maint-strip-main">
        <div class="maint-strip-id">
          <span class="maint-strip-idline">${airlineLogoChip(ac)}<span class="fleet-reg mono">${esc(reg)}</span></span>
          <span class="fleet-model">${esc(typeName)}</span>
        </div>
        <div class="maint-strip-status">${checkStatusChip(entry.worst)}${maintStateChip(activity)}</div>
        <span class="maint-strip-chevron" aria-hidden="true">&#8250;</span>
        <div class="maint-strip-body">
          <div class="maint-strip-check">
            <div class="maint-strip-check-line">
              <span class="maint-strip-checkname">${top ? maintTip(top.check_type, `${checkName} check`) : esc(`${checkName} check`)}</span>
              <span class="maint-strip-arrow" aria-hidden="true">→</span>
              <span class="maint-strip-remaining">${top ? maintTip('remaining', `${remaining} left`) : esc(`${remaining} left`)}</span>
            </div>
            <div class="maint-strip-info">${esc(info)}${esc(more)}</div>
            <div class="maint-strip-loc"><span class="maint-k">${maintTip('check_location', 'Check location')}</span> <span>${esc(checkLoc)}</span>${modeTag}</div>
          </div>
          <div class="maint-strip-now">
            <span class="maint-k">${maintTip('current_location', 'Current location')}</span>
            <span class="maint-strip-now-value">${esc(nowLabel)}</span>
            ${hangar ? `<span class="maint-strip-now-sub"><span class="maint-k">${maintTip('hangar', 'Hangar / stand')}</span> ${esc(hangar)}</span>` : ''}
          </div>
        </div>
      </div>
    </article>`;
}

/* ---------- Maintenance detail drawer (slides in when a strip is clicked) ---------- */

let MAINT_ITEMS_BY_REG = new Map();
let MAINT_DRAWER_REG = null;

function renderMaintDrawer(item) {
  const body = $('#maint-drawer-body');
  const title = $('#maint-drawer-title');
  const sub = $('#maint-drawer-sub');
  if (!body || !item) return;
  const ac = item.ac || {};
  const reg = item.reg;
  const activity = item.activity || maintAircraftActivity(reg);
  const base = item.maintenance_base || '';
  const baseName = MAINT_BASE_NAMES[base] || (base ? 'Maintenance base' : 'No C/D base');
  const typeName = ac.type_name || ac.type_icao || item.type_icao || '';
  const typeCode = ac.type_icao || item.type_icao || '';
  const next = maintNextFlight(activity);
  const photo = ac.photo_url || ac.photo_thumb_url || '';
  const nowLoc = locationSummary(activity.flights || []);
  const nowLabel = nowLoc?.title || '—';
  const weeklyCheck = (item.checks || []).find((c) => c.check_type === 'weekly');
  const lineLoc = maintLocLabel(weeklyCheck?.locations) || 'ZRH';
  const hangar = String(ac.maint_location || '').trim();
  if (title) title.textContent = `${reg} · ${typeName}`;
  if (sub) sub.textContent = `${typeCode}${ac.msn ? ` · MSN ${ac.msn}` : ''}`;
  const orderedChecks = orderMaintChecks(item.checks || []);
  const checksHtml = orderedChecks.map((c) => maintCheckCard(c, reg)).join('');
  body.innerHTML = `
    ${photo ? `<div class="maint-drawer-photo"><img src="${esc(photo)}" alt="" referrerpolicy="no-referrer" onerror="this.parentElement.remove()" /></div>` : ''}
    <div class="maint-drawer-status">${airlineLogoChip(ac)}${checkStatusChip(item.worst)}${maintStateChip(activity)}</div>
    <section class="maint-drawer-section">
      <h3 class="maint-drawer-section-title">Location &amp; next flight ${maintTipBtn('upcoming')}</h3>
      <dl class="maint-drawer-meta">
        <div class="is-wide"><dt>${maintTip('current_location', 'Current location')}</dt><dd><strong>${esc(nowLabel)}</strong>${nowLoc?.sub ? `<br><span class="muted">${esc(nowLoc.sub)}</span>` : ''}</dd></div>
        <div class="is-wide"><dt>Next flight</dt><dd><strong class="mono">${next.main}</strong><br><span class="muted">${next.sub}</span></dd></div>
        <div><dt>${maintTip('line', 'Weekly / A line')}</dt><dd>${esc(lineLoc)}</dd></div>
        <div><dt>${maintTip('base', 'C/D base')}</dt><dd>${esc(base || '—')} · ${esc(baseName)}</dd></div>
        <div class="is-wide maint-hangar-row">
          <dt>Hangar / stand</dt>
          <dd>
            <div class="maint-hangar-edit">
              <input type="text" id="maint-hangar-input" class="maint-hangar-input" maxlength="80" placeholder="e.g. Hangar 7 · Stand 42" value="${esc(hangar)}" autocomplete="off" spellcheck="false" aria-label="Hangar or parking stand" />
              <button type="button" class="btn small ghost" id="maint-hangar-save" data-maint-hangar-save="${esc(reg)}">Save</button>
            </div>
          </dd>
        </div>
      </dl>
    </section>
    <section class="maint-drawer-section">
      <h3 class="maint-drawer-section-title">Checks ${maintTipBtn('weekly')}</h3>
      <div class="maint-drawer-checks">${checksHtml}</div>
    </section>
    <section class="maint-drawer-section" id="maint-drawer-swap">
      <h3 class="maint-drawer-section-title">Swap plan ${maintTipBtn('swap')}</h3>
      ${maintSwapSectionInner(reg)}
    </section>
    <div class="maint-drawer-actions">
      <button type="button" class="btn small ghost" data-fleet-profile="${esc(reg)}">Open profile</button>
      <button type="button" class="btn small ghost" data-fleet-schedule="${esc(reg)}">Schedule</button>
    </div>`;
}

function openMaintDrawer(reg) {
  const item = MAINT_ITEMS_BY_REG.get(String(reg || '').toUpperCase());
  const drawer = $('#maint-drawer');
  const backdrop = $('#maint-drawer-backdrop');
  if (!item || !drawer) return;
  MAINT_DRAWER_REG = item.reg;
  renderMaintDrawer(item);
  drawer.classList.add('open');
  drawer.setAttribute('aria-hidden', 'false');
  backdrop?.classList.remove('hidden');
  refreshMaintDrawerSwap().catch(() => {});
}

function closeMaintDrawer() {
  const drawer = $('#maint-drawer');
  const backdrop = $('#maint-drawer-backdrop');
  if (!drawer) return;
  drawer.classList.remove('open');
  drawer.setAttribute('aria-hidden', 'true');
  backdrop?.classList.add('hidden');
  MAINT_DRAWER_REG = null;
}

async function maintCompleteCheck(btn) {
  const [reg, checkType] = String(btn.dataset.maintComplete || '').split('|');
  if (!reg || !checkType) return;
  btn.disabled = true;
  btn.textContent = 'Working…';
  try {
    await api(`/api/maintenance/${encodeURIComponent(reg)}/check/${encodeURIComponent(checkType)}`, { method: 'POST' });
    MAINTENANCE_CACHE = null;
    MAINT_SWAP_CACHE = null;
    await renderMaintenance();
    if (MAINT_DRAWER_REG === reg) {
      const updated = MAINT_ITEMS_BY_REG.get(reg);
      if (updated) renderMaintDrawer(updated);
      else closeMaintDrawer(); // check reset — aircraft no longer due
      refreshMaintDrawerSwap().catch(() => {});
    }
    if ($('#airframe-modal') && !$('#airframe-modal').classList.contains('hidden')) {
      loadAirframeChecks(reg).catch(() => {});
    }
  } catch (err) {
    btn.disabled = false;
    btn.textContent = 'Retry';
    clientLog('ERROR', `Maintenance complete failed for ${reg}/${checkType}`, String(err));
  }
}

async function saveMaintHangar(reg, value) {
  if (!reg) return;
  const clean = String(value || '').trim().slice(0, 80);
  try {
    await api(`/api/aircraft/${encodeURIComponent(reg)}`, {
      method: 'PATCH',
      body: JSON.stringify({ maint_location: clean }),
    });
    await refreshMeta();
    MAINTENANCE_CACHE = null;
    await renderMaintenance();
    toast(clean ? `Hangar / stand saved for ${reg}` : `Hangar / stand cleared for ${reg}`, 'ok');
  } catch (err) {
    toast(String(err && err.message ? err.message : err));
  }
}

async function renderMaintenance() {
  const board = $('#maint-board');
  if (!board) return;
  const title = $('#maint-title');
  const sub = $('#maint-sub');
  renderMaintSwapPlan().catch(() => {});
  try {
    const data = await fetchMaintenance();
    const all = data.aircraft || [];
    const fleetByReg = new Map(allFleetAircraft().map((ac) => [ac.reg, ac]));
    // Show aircraft with a check due soon (check due / due now / overdue) OR a check coming
    // due within the next 10 days (still AIRWORTHY), and never idle aircraft (no live,
    // scheduled or completed flight).
    const items = all.map((a) => ({
      ...a,
      ac: fleetByReg.get(a.reg) || { reg: a.reg, type_icao: a.type_icao },
      worst: maintWorstStatus(a.checks),
      activity: maintAircraftActivity(a.reg),
    })).filter((x) => (x.worst !== 'ok' || maintUpcomingSoon(x)) && x.activity.active);
    items.sort((a, b) => {
      const da = maintEarliestDueMs(a);
      const db = maintEarliestDueMs(b);
      if (da !== db) return da - db;
      return (MAINT_STATUS_ORDER[b.worst] || 0) - (MAINT_STATUS_ORDER[a.worst] || 0);
    });
    MAINT_ITEMS_BY_REG = new Map(items.map((x) => [x.reg, x]));

    const expiredCount = items.filter((x) => x.worst === 'expired').length;
    const criticalCount = items.filter((x) => x.worst === 'critical').length;
    const warnCount = items.filter((x) => x.worst === 'warning').length;
    if (title) title.innerHTML = `Upcoming maintenance (${items.length}) ${maintTipBtn('guide')}`;
    if (sub) {
      const parts = [];
      if (expiredCount) parts.push(`<strong>${expiredCount} overdue</strong>`);
      if (criticalCount) parts.push(`<strong>${criticalCount} due now</strong>`);
      if (warnCount) parts.push(`<strong>${warnCount} check due</strong>`);
      const upcomingCount = items.length - expiredCount - criticalCount - warnCount;
      if (upcomingCount > 0) parts.push(`${upcomingCount} due within ${MAINT_UPCOMING_DAYS} days`);
      sub.innerHTML = items.length
        ? `${parts.join(' · ')} · idle aircraft hidden.`
        : `No active aircraft have a check due in the next ${MAINT_UPCOMING_DAYS} days · idle aircraft hidden.`;
    }
    if (MAINT_DRAWER_REG) {
      const cur = MAINT_ITEMS_BY_REG.get(MAINT_DRAWER_REG);
      if (cur) renderMaintDrawer(cur);
      else closeMaintDrawer();
    }
    if (!items.length) {
      board.innerHTML = `<div class="empty">No active aircraft have a check due in the next ${MAINT_UPCOMING_DAYS} days. Everything is current.</div>`;
      return;
    }
    board.innerHTML = items.map((x) => maintStrip(x, x.ac)).join('');
  } catch (err) {
    board.innerHTML = `<div class="empty error">Failed to load maintenance status: ${esc(String(err))}</div>`;
  }
}

/* ---------- Maintenance swap plan (deliveries timed with hangar exits) ---------- */

let MAINT_SWAP_CACHE = null;
let MAINT_PILOTS_CACHE = null;

async function fetchMaintPilots() {
  if (MAINT_PILOTS_CACHE) return MAINT_PILOTS_CACHE;
  try {
    const data = await api('/api/pilots');
    MAINT_PILOTS_CACHE = Array.isArray(data && data.pilots) ? data.pilots : [];
  } catch {
    MAINT_PILOTS_CACHE = [];
  }
  return MAINT_PILOTS_CACHE;
}

function swapAssignSelect(row, pilots) {
  const current = String(row.assigned_to || '');
  const list = Array.isArray(pilots) ? pilots : [];
  const seen = new Set();
  const options = ['<option value="">— Unassigned —</option>'];
  for (const p of list) {
    const name = String(p.name || '').trim();
    if (!name) continue;
    const key = name.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    const sb = String(p.simbrief || '').trim();
    const label = sb ? `${sb} - ${name}` : name;
    const sel = name === current ? ' selected' : '';
    options.push(`<option value="${esc(name)}" data-uid="${esc(p.id || '')}" data-simbrief="${esc(sb)}"${sel}>${esc(label)}</option>`);
  }
  if (current && !seen.has(current.toLowerCase())) {
    options.push(`<option value="${esc(current)}" data-uid="${esc(row.assigned_user_id || '')}" selected>${esc(current)}</option>`);
  }
  return `<select class="swap-assign-select" data-swap-assign="${esc(row.reg)}|${esc(row.check_type)}" aria-label="Assign pilot for ${esc(row.reg)}">${options.join('')}</select>`;
}

function swapAssignHtml(row, pilots) {
  return `<div class="swap-event-assign"><span class="maint-k">Assigned to</span>${swapAssignSelect(row, pilots)}</div>`;
}

async function assignSwapFlight(sel) {
  const [reg, checkType] = String(sel.dataset.swapAssign || '').split('|');
  if (!reg || !checkType) return;
  const name = sel.value || '';
  const opt = sel.options[sel.selectedIndex];
  const userId = name && opt ? (opt.dataset.uid || '') : '';
  sel.disabled = true;
  try {
    await api('/api/maintenance/assignments', {
      method: 'POST',
      body: JSON.stringify({ reg, check_type: checkType, user_id: userId, user_name: name }),
    });
    MAINT_SWAP_CACHE = null;
    await renderMaintSwapPlan();
    if (MAINT_DRAWER_REG) await refreshMaintDrawerSwap();
    toast(name ? `${reg} delivery assigned to ${name}` : `${reg} delivery unassigned`, 'ok');
  } catch (err) {
    sel.disabled = false;
    toast(String(err && err.message ? err.message : err));
  }
}

async function fetchSwapPlan() {
  if (MAINT_SWAP_CACHE) return MAINT_SWAP_CACHE;
  MAINT_SWAP_CACHE = await api('/api/maintenance/swaps');
  return MAINT_SWAP_CACHE;
}

function fmtSwapDate(isoDate) {
  if (!isoDate) return '—';
  try {
    const d = new Date(`${isoDate}T00:00:00Z`);
    const now = new Date();
    const opts = { day: 'numeric', month: 'short', timeZone: 'UTC' };
    if (d.getUTCFullYear() !== now.getUTCFullYear()) opts.year = 'numeric';
    return d.toLocaleDateString(undefined, opts);
  } catch { return String(isoDate); }
}

function swapDays(n) {
  const value = Number(n) || 0;
  return `${value} day${value === 1 ? '' : 's'}`;
}

function swapCrewLine(row) {
  return row.brings_home
    ? `The crew fly ${row.reg} in and take ${row.brings_home} home.`
    : 'No aircraft comes out of the hangar that day, so the crew deadhead home.';
}

function maintSwapRowFor(reg) {
  const plan = MAINT_SWAP_CACHE;
  if (!plan || !plan.groups) return null;
  for (const g of plan.groups) {
    for (const ch of (g.chains || [])) {
      for (const row of ch) {
        if (row.reg === reg) return { row, group: g, chain: ch };
      }
    }
  }
  return null;
}

// Per-aircraft swap-plan block inside the slide-in maintenance drawer.
function maintSwapSectionInner(reg) {
  if (!MAINT_SWAP_CACHE) return '<p class="muted small">Loading swap plan…</p>';
  const found = maintSwapRowFor(reg);
  if (!found) {
    return '<p class="muted small">Not part of a C/D maintenance period — no C/D check with an estimable due date.</p>';
  }
  const { row, group, chain } = found;
  const flags = [];
  if (row.overdue) flags.push('<span class="chip expired">OVERDUE</span>');
  else if (row.early_days > 0) flags.push(`<span class="swap-early">${row.early_days} d early</span>`);
  const camp = (group.chains || []).indexOf(chain) + 1;
  const goesIn = `${esc(fmtSwapDate(row.go_in_date))}${row.brings_home ? ` — the day ${esc(row.brings_home)} comes out of the hangar` : ''}${row.early_days > 0 ? ` <span class="muted">(${swapDays(row.early_days)} early)</span>` : ''}`;
  return `
    <div class="mcheck mdrawer-swap">
      <div class="mcheck-head">
        <span class="mcheck-name">${esc(row.check_name)} · ${esc(row.type_icao || '')} · ${esc(group.base)}${group.base_name ? ` · ${esc(group.base_name)}` : ''}</span>
        <span>${flags.join(' ')}</span>
      </div>
      <dl class="mcheck-facts">
        <div><dt>Due</dt><dd>${esc(fmtSwapDate(row.due_date))} <span class="muted">· Maintenance period ${camp}</span></dd></div>
        <div><dt>Goes in</dt><dd>${goesIn}</dd></div>
        <div><dt>Comes out</dt><dd>${esc(fmtSwapDate(row.out_date))} <span class="muted">· ${swapDays(row.duration_days)} in the hangar</span></dd></div>
        <div><dt>Crew</dt><dd>${esc(swapCrewLine(row))}</dd></div>
        <div><dt>Assigned to</dt><dd>${swapAssignSelect(row, MAINT_PILOTS_CACHE || [])}</dd></div>
      </dl>
    </div>`;
}

async function refreshMaintDrawerSwap() {
  const reg = MAINT_DRAWER_REG;
  if (!reg) return;
  try { await Promise.all([fetchSwapPlan(), fetchMaintPilots()]); } catch { return; }
  if (MAINT_DRAWER_REG !== reg) return;
  const el = $('#maint-drawer-swap');
  if (el) el.innerHTML = maintSwapSectionInner(reg);
}

// Build the plain-English, chronological story of one maintenance period.
function swapCampaignEvents(chain, group) {
  const baseName = group.base_name || group.base || 'the base';
  const events = [];
  chain.forEach((row, i) => {
    const prev = i > 0 ? chain[i - 1] : null;
    const check = String(row.check_name || 'check');
    const typeTxt = row.type_icao ? ` (${row.type_icao})` : '';
    const dueTxt = fmtSwapDate(row.due_date);
    const head = prev
      ? `${row.reg}${typeTxt} goes in for its ${check} — the same day ${prev.reg}${prev.type_icao ? ` (${prev.type_icao})` : ''} comes out of the hangar.`
      : `${row.reg}${typeTxt} flies to ${baseName} for its ${check}.`;
    const lines = [];
    if (row.overdue) lines.push(`Check is overdue — it was due ${dueTxt}.`);
    else if (row.early_days > 0) lines.push(`${swapDays(row.early_days)} before its due date (${dueTxt}).`);
    else lines.push(`On its due date (${dueTxt}).`);
    lines.push(`${swapDays(row.duration_days)} in the hangar — ready again ${fmtSwapDate(row.out_date)}.`);
    events.push({
      date: row.go_in_date,
      head,
      lines,
      crew: swapCrewLine(row),
      kind: 'in',
      reg: row.reg,
      check_type: row.check_type,
      assigned_to: row.assigned_to || '',
      assigned_user_id: row.assigned_user_id || '',
    });
  });
  const last = chain[chain.length - 1];
  events.push({
    date: last.out_date,
    head: `${last.reg}${last.type_icao ? ` (${last.type_icao})` : ''} comes out of the hangar — maintenance period complete.`,
    lines: [],
    crew: '',
    kind: 'out',
  });
  return events;
}

let SWAP_AIRPORT = null;

function swapGroupSectionHtml(g, pilots) {
  const chainsInGroup = g.chains || [];
  const periods = chainsInGroup.length;
  const checkNames = [...new Set(chainsInGroup.flat().map((r) => r.check_name))].join(' / ');
  const campaigns = chainsInGroup.map((chain, idx) => {
    const order = chain.map((r) => `${r.reg}${r.type_icao ? ` (${r.type_icao})` : ''}`).join(' → ');
    const names = [...new Set(chain.map((r) => r.check_name))].join(' / ');
    const durs = [...new Set(chain.map((r) => r.duration_days))].join(' / ');
    const each = chain.length > 1 ? ' each' : '';
    const camMeta = `${order} · ${names} · ${durs} days in the hangar${each}`;
    const events = swapCampaignEvents(chain, g);
    const evHtml = events.map((ev) => `
      <li class="swap-event swap-event--${ev.kind}">
        <div class="swap-event-date">${esc(fmtSwapDate(ev.date))}</div>
        <div class="swap-event-body">
          <div class="swap-event-head">${esc(ev.head)}</div>
          ${ev.lines.map((l) => `<div class="swap-event-line">${esc(l)}</div>`).join('')}
          ${ev.crew ? `<div class="swap-event-line swap-event-crew">${esc(ev.crew)}</div>` : ''}
          ${ev.kind === 'in' ? swapAssignHtml(ev, pilots) : ''}
        </div>
      </li>`).join('');
    return `
      <div class="swap-campaign">
        <div class="swap-campaign-head">
          <span class="swap-campaign-title">Maintenance period ${idx + 1}</span>
          <span class="swap-campaign-meta">${esc(camMeta)}</span>
        </div>
        <ol class="swap-timeline" aria-label="Maintenance period ${idx + 1} timeline">${evHtml}</ol>
      </div>`;
  }).join('');
  return `
    <section class="swap-group" id="swap-group-${esc(g.base)}" aria-label="${esc(g.base)} maintenance">
      <header class="swap-group-head">
        <h4>${esc(g.base)} · ${esc(g.base_name || '')}</h4>
        <span class="swap-group-meta">${esc(checkNames)} · ${esc(String(g.aircraft_count || 0))} aircraft · ${periods} maintenance period${periods === 1 ? '' : 's'}</span>
      </header>
      <div class="swap-group-body">${campaigns}</div>
    </section>`;
}

async function renderMaintSwapPlan() {
  const board = $('#maint-swap-board');
  if (!board) return;
  try {
    const plan = await fetchSwapPlan();
    const pilots = await fetchMaintPilots();
    const groups = plan.groups || [];
    if (!groups.length) {
      board.innerHTML = '<div class="empty">No upcoming C/D checks can be planned yet (idle aircraft are excluded).</div>';
      return;
    }
    if (!groups.some((g) => g.base === SWAP_AIRPORT)) SWAP_AIRPORT = groups[0].base;
    const tabs = `<div class="swap-airport-tabs fleet-view-tabs" role="tablist" aria-label="Maintenance airports">
      ${groups.map((g) => {
        const on = g.base === SWAP_AIRPORT;
        const periods = (g.chains || []).length;
        return `<button type="button" class="fleet-view-tab swap-airport-tab${on ? ' active' : ''}" role="tab" aria-selected="${on ? 'true' : 'false'}" data-swap-airport="${esc(g.base)}">${esc(g.base)} · ${esc(g.base_name || '')}<span class="swap-airport-count">${esc(String(g.aircraft_count || 0))} aircraft · ${periods} period${periods === 1 ? '' : 's'}</span></button>`;
      }).join('')}
    </div>`;
    const active = groups.find((g) => g.base === SWAP_AIRPORT) || groups[0];
    board.innerHTML = tabs + swapGroupSectionHtml(active, pilots);
  } catch (err) {
    board.innerHTML = `<div class="empty error">Failed to load swap plan: ${esc(String(err))}</div>`;
  }
}

/* ---------- Fleet map tab: active aircraft positions ---------- */

let FLEET_MAP_STATE = null;

function ensureFleetMap() {
  if (FLEET_MAP_STATE) return FLEET_MAP_STATE;
  const el = $('#fleet-map');
  if (!el || !window.L) return null;
  const map = L.map(el, {
    zoomControl: true,
    attributionControl: true,
    maxBounds: [[-85, -180], [85, 180]],
    maxBoundsViscosity: 1.0,
    minZoom: 1,
    maxZoom: 16,
    center: [47.5, 8.5],
    zoom: 5,
    zoomSnap: 1,
    zoomDelta: 1,
    wheelPxPerZoomLevel: 120,
    wheelDebounceTime: 100,
  });
  if (map.attributionControl) map.attributionControl.setPrefix(false);
  if (window.protomapsL && typeof protomapsL.leafletLayer === 'function') {
    protomapsL.leafletLayer({
      url: FLIGHT_MAP_TILE_URL,
      flavor: 'black',
      lang: 'en',
      attribution: FLIGHT_MAP_ATTRIBUTION,
      maxDataZoom: 15,
      keepBuffer: 2,
      tileDelay: 0,
    }).addTo(map);
  }
  const markersLayer = L.layerGroup().addTo(map);
  FLEET_MAP_STATE = { map, markersLayer, cache: new Map(), fitted: false, points: [] };
  map.on('zoomend', () => { try { applyFleetMapSpread(FLEET_MAP_STATE); } catch { /* ignore */ } });
  return FLEET_MAP_STATE;
}

// Aircraft parked at the same airport share identical coordinates and used to stay stacked
// on one another. When zoomed in (zoom >= 8) fan co-located markers out in a compact grid
// proportional to zoom so every aircraft is visible and clickable; zoomed out they stay
// together at the airport.
function applyFleetMapSpread(fm) {
  if (!fm || !fm.map) return;
  const zoom = Number(fm.map.getZoom()) || 0;
  const spread = zoom >= 8 ? Math.min(1, (zoom - 7) / 2) : 0;
  const groups = new Map();
  for (const p of fm.points || []) {
    const key = `${Number(p.lat).toFixed(5)},${Number(p.lon).toFixed(5)}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(p);
  }
  for (const group of groups.values()) {
    const n = group.length;
    const cols = Math.max(1, Math.ceil(Math.sqrt(n)));
    const rows = Math.max(1, Math.ceil(n / cols));
    group.forEach((p, i) => {
      const marker = fm.cache.get(String(p.reg));
      const el = marker && marker.getElement && marker.getElement();
      const inner = el && el.querySelector ? el.querySelector('.fleet-map-marker') : null;
      if (!inner) return;
      let dx = 0, dy = 0;
      if (n > 1 && spread > 0) {
        const row = Math.floor(i / cols);
        const col = i % cols;
        const rowCount = Math.min(cols, n - row * cols);
        dx = (col - (rowCount - 1) / 2) * 104 * spread;
        dy = (row - (rows - 1) / 2) * 30 * spread;
      }
      inner.style.setProperty('--fleet-dx', `${dx}px`);
      inner.style.setProperty('--fleet-dy', `${dy}px`);
    });
  }
}

function renderFleetMap(points, sideEl) {
  const fm = ensureFleetMap();
  if (!fm) return;
  fm.points = points;
  const cache = fm.cache;
  const keep = new Set(points.map((p) => String(p.reg)));
  for (const [reg, marker] of Array.from(cache.entries())) {
    if (keep.has(reg)) continue;
    try { fm.markersLayer.removeLayer(marker); } catch { /* ignore */ }
    cache.delete(reg);
  }
  for (const p of points) {
    const key = String(p.reg);
    const iconKey = `${p.stateKey}|${p.statusText}`;
    let marker = cache.get(key);
    if (!marker || marker._fleetIconKey !== iconKey) {
      const icon = L.divIcon({
        className: 'fleet-map-icon',
        html: `<div class="fleet-map-marker ${esc(p.stateKey)}">${FLEET_PLANE_SVG}<span>${esc(p.reg)}</span></div>`,
        iconSize: [112, 28],
        iconAnchor: [18, 14],
        tooltipAnchor: [0, -14],
      });
      if (marker) marker.setIcon(icon);
      else {
        marker = L.marker([p.lat, p.lon], { icon, zIndexOffset: p.stateKey === 'live' ? 1000 : 500 });
        marker.bindTooltip('', { direction: 'top', offset: [0, -8], opacity: 1, className: 'fmap-tip' });
        marker.on('click', () => openAirframeProfile(p.reg));
        marker.addTo(fm.markersLayer);
        cache.set(key, marker);
      }
      marker._fleetIconKey = iconKey;
    }
    marker.setLatLng([p.lat, p.lon]);
    marker.setTooltipContent(
      `<b>${esc(p.reg)}</b>${p.type ? ` &middot; ${esc(p.type)}` : ''}<br>` +
      `<span>${esc(p.statusText)}</span> &middot; ${esc(p.title)}<br><small>${esc(p.sub)}</small>`
    );
  }
  if (sideEl) {
    const active = [...points].sort((a, b) => {
      const rank = { live: 0, scheduled: 1, ground: 2 };
      return (rank[a.stateKey] ?? 3) - (rank[b.stateKey] ?? 3) || String(a.reg).localeCompare(String(b.reg));
    });
    const html = `<div class="fleet-map-side-head"><b>Active aircraft</b><small>${active.length} stationed</small></div>` +
      (active.length
        ? active.map((p) => `<button type="button" class="fleet-map-side-card" data-fleet-profile="${esc(p.reg)}">
            <span class="fms-top"><span class="fms-reg">${esc(p.reg)}</span><span class="fms-state ${esc(p.stateKey)}">${esc(p.statusText)}</span></span>
            <small>${esc(p.type || p.airlineName || '')} &middot; ${esc(p.title)}</small>
            <small>${esc(p.sub)}</small>
          </button>`).join('')
        : '<div class="fleet-map-empty">No active aircraft to show. Idle aircraft are hidden.</div>');
    if (sideEl.dataset.fleetMapSig !== html) {
      sideEl.dataset.fleetMapSig = html;
      sideEl.innerHTML = html;
    }
  }
  requestAnimationFrame(() => {
    try { fm.map.invalidateSize(); } catch { /* ignore */ }
    if (!fm.fitted && points.length) {
      fm.fitted = true;
      try {
        const bounds = L.latLngBounds(points.map((p) => [p.lat, p.lon]));
        fm.map.fitBounds(bounds.pad(0.2), { maxZoom: 7, animate: false });
      } catch { /* ignore */ }
    }
    applyFleetMapSpread(fm);
  });
}

/* ---------- airframe profile & registration ---------- */

function airframePhotoHtml(ac, { editable = false } = {}) {
  const src = ac.photo_url || ac.photo_thumb_url || '';
  const isCustom = Boolean(ac.photo_custom);
  const creditText = isCustom ? 'Custom photo' : (ac.photo_credit ? `Photo: ${ac.photo_credit}` : '');
  const credit = src && creditText
    ? (!isCustom && ac.photo_page_url
      ? `<a class="airframe-photo-credit" href="${esc(ac.photo_page_url)}" target="_blank" rel="noopener">${esc(creditText)}</a>`
      : `<span class="airframe-photo-credit">${esc(creditText)}</span>`)
    : '';
  const tools = editable
    ? `<div class="airframe-photo-tools">
        <button type="button" class="btn small airframe-photo-btn" data-airframe-photo-edit>${src ? 'Change photo' : 'Upload photo'}</button>
        ${isCustom ? '<button type="button" class="btn small ghost airframe-photo-btn" data-airframe-photo-clear title="Remove the uploaded photo and show the database photo again">Use database photo</button>' : ''}
      </div>`
    : '';
  return `<figure class="airframe-photo${editable ? ' is-editable' : ''}">
    <span class="airframe-photo-empty">${FLEET_PLANE_SVG}<span>${src ? 'No photo' : 'No photo yet'}</span></span>
    ${src ? `<img src="${esc(src)}" alt="${esc(ac.reg || '')} ${esc(ac.type_name || '')}" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()" />` : ''}
    ${credit}
    ${tools}
  </figure>`;
}

function specTile(label, value, cls = '') {
  const text = value != null && String(value).trim() ? String(value) : 'N/A';
  const valueClass = cls.includes('mono') ? 'mono' : '';
  return `<div class="airframe-spec ${cls}"><span>${esc(label)}</span><strong class="${valueClass}">${esc(text)}</strong></div>`;
}

function airframeSpecTiles(ac, { airline = '', airlineCode = '', minTurn = null, extra = null } = {}) {
  const hex = ac.icao24 ? String(ac.icao24).toUpperCase() : null;
  return [
    airline ? specTile('Airline', `${airline}${airlineCode ? ` (${airlineCode})` : ''}`, 'wide') : '',
    specTile('Manufacturer', ac.manufacturer),
    specTile('Model / variant', ac.model),
    specTile('ICAO type', ac.type_icao, 'mono'),
    specTile('MSN', ac.msn, 'mono'),
    specTile('ICAO24 hex', hex, 'mono'),
    specTile('Aircraft class', ac.aircraft_type, 'mono'),
    specTile('Engines', ac.engines, 'wide'),
    minTurn != null ? specTile('Min. turnaround', `${minTurn} min at base${extra != null ? ` (+${extra} at outstations)` : ''}`, 'wide') : '',
    specTile('Built', ac.built),
    specTile('First flight', ac.first_flight),
    specTile('Registered', ac.registered),
    specTile('Country', ac.country),
    specTile('Line number', ac.line_number, 'mono'),
    specTile('Owner', ac.owner, 'wide'),
    specTile('Operator', ac.operator, 'wide'),
  ].filter(Boolean).join('');
}

function airframeFleetStatus(regFlights) {
  const sorted = [...regFlights].sort((a, b) => Date.parse(a.etd_utc) - Date.parse(b.etd_utc));
  if (sorted.some((f) => flightIsAirborne(f))) return { label: 'IN FLIGHT', cls: 'red' };
  if (sorted.some((f) => f.status === 'live' && !flightIsAirborne(f))) return { label: 'ON STAND', cls: 'green' };
  const upcoming = sorted.find((f) => f.status === 'upcoming');
  if (upcoming) return { label: 'SCHEDULED', cls: 'dim' };
  if (sorted.some((f) => f.status === 'completed')) return { label: 'ON STAND', cls: 'green' };
  return { label: 'IDLE', cls: 'dim' };
}

function airframeLinksHtml(ac) {
  return [
    ac.airfleets_url ? `<a href="${esc(ac.airfleets_url)}" target="_blank" rel="noopener">Airfleets profile ↗</a>` : '',
    ac.photo_page_url ? `<a href="${esc(ac.photo_page_url)}" target="_blank" rel="noopener">Photo on Planespotters ↗</a>` : '',
  ].filter(Boolean).join('');
}

function airframeAirlineOptions(selected) {
  const current = String(selected || 'SWR').toUpperCase();
  const airlines = fleetAirlines();
  return airlines.map((al) => {
    const icao = String(al.icao || '').toUpperCase();
    const code = [al.iata, icao].filter(Boolean).join(' / ');
    return `<option value="${esc(icao)}"${icao === current ? ' selected' : ''}>${esc(airlineDisplayName(al))}${code ? ` (${esc(code)})` : ''}</option>`;
  }).join('');
}

function airframeAirlineField(selected) {
  return `<label title="Changing the airline moves this airframe to that airline's fleet list">Airline
              <select name="airline_icao" aria-label="Operating airline">${airframeAirlineOptions(selected)}</select>
              <small class="airframe-field-hint">Moves this airframe to the selected airline's fleet.</small>
            </label>`;
}

function renderAirframeProfile(ac) {
  const body = $('#airframe-modal-body');
  if (!body || !ac) return;
  const reg = ac.reg;
  const flights = (state.flights || []).filter((f) => f.aircraft.reg === reg);
  const status = airframeFleetStatus(flights);
  const profileBases = new Set((state.homeBases || ['LSZH', 'LSGG']).map((b) => String(b).toUpperCase()));
  const profileReturn = [...flights]
    .sort((a, b) => Date.parse(a.etd_utc) - Date.parse(b.etd_utc))
    .find((f) => (f.status === 'live' || f.status === 'upcoming') && profileBases.has(String(f.dest?.icao || '').toUpperCase()));
  const category = String(ac.category || ac.suggested_category || 'medium').toLowerCase();
  const extra = OUTSTATION_EXTRA[category] || 10;
  const minTurn = ac.min_turn != null ? ac.min_turn : (ac.suggested_min_turn || 45);
  const opLine = [ac.operator || ac.airline_name, ac.country].filter(Boolean).join(' \u00b7 ') || 'Operator not recorded';
  const links = airframeLinksHtml(ac);
  const source = ac.profile_source || 'Local fleet entry';
  const refreshed = ac.profile_updated_at ? ` \u00b7 refreshed ${fmtZulu(ac.profile_updated_at)}` : '';
  const refreshing = state.profileHydrating ? 'Refreshing.' : 'Refresh data';
  const airlineTitle = airlineDisplayName({ icao: ac.airline_icao, name: ac.airline_name });
  const airlineCode = [ac.airline_iata, ac.airline_icao].filter(Boolean).join(' / ');
  const locOverride = String(ac.location_override || '').trim().toUpperCase();
  const overrideAp = locOverride ? (airportByIcao(locOverride) || airportByCode(locOverride) || { icao: locOverride }) : null;
  const overrideTxt = locOverride
    ? `${locOverride}${overrideAp?.name ? ` - ${overrideAp.name}` : ''}`
    : 'Automatic - follows the aircraft flights';
  const tabs = [
    ['overview', 'Overview'],
    ['checks', 'Maintenance checks'],
    ['settings', 'Fleet settings'],
  ];
  const activeTab = tabs.some(([key]) => key === state.profileTab) ? state.profileTab : 'overview';
  const tabHtml = tabs.map(([key, label]) =>
    `<button type="button" class="airframe-tab${key === activeTab ? ' active' : ''}" data-airframe-tab="${key}" role="tab" aria-selected="${key === activeTab ? 'true' : 'false'}">${esc(label)}</button>`
  ).join('');
  const panelCls = (key) => `airframe-panel${key === activeTab ? '' : ' hidden'}`;
  body.innerHTML = `
    <header class="airframe-modal-head">
      <div>
        <span class="page-eyebrow">${esc(airlineTitle)} \u00b7 Airframe profile</span>
        <h2 id="airframe-modal-title">${esc(reg)} <span class="airframe-title-type">${esc(ac.type_name || ac.type_icao || '')}</span></h2>
        <div class="airframe-head-badges">
          <span class="badge ${status.cls}">${status.label}</span>
          ${airlineCode ? `<span class="badge dim">${esc(airlineCode)}</span>` : ''}
          ${ac.msn ? `<span class="badge dim">MSN ${esc(ac.msn)}</span>` : ''}
          ${profileReturn ? `<span class="badge green">\u21a9 BACK ${esc(profileReturn.dest.iata || profileReturn.dest.icao)} ${esc(profileReturn.eta_local)} LT</span>` : ''}
        </div>
      </div>
      <button type="button" class="btn ghost icon-btn" data-close-airframe aria-label="Close airframe profile">&times;</button>
    </header>
    <div class="airframe-hero">
      ${airframePhotoHtml(ac, { editable: true })}
    </div>
    <nav class="airframe-tabs" role="tablist" aria-label="Airframe sections">${tabHtml}</nav>
    <div class="airframe-profile-body">
      <section class="${panelCls('overview')}" data-airframe-panel="overview" role="tabpanel" aria-label="Aircraft overview">
        <div class="airframe-panel-head">
          <strong>Aircraft overview</strong>
          <span class="muted small">${esc(ac.type_name || ac.type_icao || 'Aircraft')} \u00b7 ${esc(airlineTitle)}</span>
        </div>
        <div class="airframe-overview-card">
          <div class="airframe-identity">
            <p class="airframe-type-line">${esc(ac.type_name || ac.type_icao || 'Unknown aircraft')}</p>
            <p class="airframe-op-line">${esc(opLine)}</p>
            <div class="airframe-links">${links || '<span class="muted small">No external profile links yet</span>'}</div>
          </div>
          <div class="airframe-specs">${airframeSpecTiles(ac, { airline: airlineTitle, airlineCode, minTurn, extra })}</div>
        </div>
      </section>
      <section class="${panelCls('checks')}" data-airframe-panel="checks" role="tabpanel" aria-label="Maintenance checks">
        <div class="airframe-panel-head">
          <strong>Maintenance checks</strong>
          <span class="muted small">Weekly \u2192 A \u2192 C \u2192 D check \u2014 D check last</span>
        </div>
        <div id="airframe-checks" class="maint-drawer-checks" data-reg="${esc(reg)}"><div class="muted small">Loading checks\u2026</div></div>
      </section>
      <section class="${panelCls('settings')}" data-airframe-panel="settings" role="tabpanel" aria-label="Fleet settings">
        <div class="airframe-panel-head">
          <strong>Fleet settings</strong>
          <span class="muted small">Turnaround limits and remarks used by Dispatch</span>
        </div>
        <form id="airframe-profile-form" class="airframe-fleet-form" data-reg="${esc(reg)}" autocomplete="off">
          <div class="airframe-form-grid">
            <div class="field-wide airframe-move-box">
              <span class="airframe-move-title">Current location</span>
              <div class="airframe-move-current mono">${esc(overrideTxt)}</div>
              <div class="airframe-move-row">
                <input id="airframe-move-search" type="search" placeholder="Move aircraft: search airport by ICAO, IATA or city..." aria-label="Search airport to move aircraft" autocomplete="off" spellcheck="false" />
                <button type="button" class="btn small ghost" data-airframe-move-clear ${locOverride ? '' : 'disabled'} title="Clear the manual location and follow the aircraft flights again">Use flights (auto)</button>
              </div>
              <div id="airframe-move-results" class="airframe-move-results hidden" role="listbox" aria-label="Airport results"></div>
              <small class="airframe-field-hint">Manually place this aircraft at an airport (for example move it back to LSZH). The move overrides its current location for the fleet list, fleet map and flight filing, and clears automatically when its next flight is filed.</small>
            </div>
            ${airframeAirlineField(ac.airline_icao)}
            <label>Minimum gap at base (min)
              <input name="min_turn" type="number" min="10" max="240" step="1" value="${esc(String(minTurn))}" />
            </label>
            <label title="Extra minutes added at any airport that is not a SWISS home base (ZRH / GVA)">Outstation buffer (non-base)
              <input class="outstation-extra" type="text" value="+${extra} min" disabled />
            </label>
            <label>Aircraft category
              <input type="text" value="${esc(category.charAt(0).toUpperCase() + category.slice(1))}" disabled />
            </label>
            <label class="field-wide">Dispatcher notes
              <textarea name="notes" rows="3" maxlength="500" placeholder="e.g. Based ZRH, hangar 3; preferred short-haul frame">${esc(ac.notes || '')}</textarea>
            </label>
          </div>
          <div class="airframe-form-actions">
            <span class="muted small">Data: ${esc(source)}${esc(refreshed)}</span>
            <div>
              <button type="button" class="btn ghost" data-airframe-refresh ${state.profileHydrating ? 'disabled' : ''}>${refreshing}</button>
              <button type="submit" class="btn primary">Save settings</button>
            </div>
          </div>
        </form>
      </section>
    </div>
    <footer class="airframe-modal-actions airframe-footer">
      <button type="button" class="btn ghost danger" data-airframe-delete>Remove from fleet</button>
      <div>
        <button type="button" class="btn ghost" data-airframe-schedule>Schedule</button>
        <button type="button" class="btn ghost" data-airframe-flights>View flights</button>
        <button type="button" class="btn ghost" data-airframe-file>File flight</button>
        <button type="button" class="btn ghost" data-close-airframe>Close</button>
      </div>
    </footer>`;
  loadAirframeChecks(reg).catch(() => {});
}

// Switch between the Overview / Maintenance checks / Fleet settings sections of the
// airframe profile without re-rendering (keeps loaded checks and form input intact).
function switchAirframeTab(tab) {
  const allowed = ['overview', 'checks', 'settings'];
  const key = allowed.includes(tab) ? tab : 'overview';
  state.profileTab = key;
  $$('#airframe-modal [data-airframe-tab]').forEach((btn) => {
    const on = btn.dataset.airframeTab === key;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  $$('#airframe-modal [data-airframe-panel]').forEach((panel) => {
    panel.classList.toggle('hidden', panel.dataset.airframePanel !== key);
  });
  const scroll = $('#airframe-modal .airframe-profile-body');
  if (scroll) scroll.scrollTop = 0;
}

// All four checks (Weekly, A, C, D) for the aircraft profile modal, loaded from /api/maintenance.
async function loadAirframeChecks(reg) {
  const host = $('#airframe-checks');
  if (!host) return;
  const want = String(reg || '').toUpperCase();
  const stillSame = () => {
    const t = document.getElementById('airframe-checks');
    return t && String(t.dataset.reg || '').toUpperCase() === want
      && String(state.profileReg || '').toUpperCase() === want ? t : null;
  };
  try {
    const data = await fetchMaintenance();
    const target = stillSame();
    if (!target) return; // modal was closed, re-rendered or switched to another aircraft
    const entry = (data.aircraft || []).find((a) => String(a.reg || '').toUpperCase() === want);
    if (!entry) {
      target.innerHTML = '<div class="muted small">No maintenance data for this aircraft.</div>';
      return;
    }
    target.innerHTML = orderMaintChecks(entry.checks || []).map((c) => maintCheckCard(c, reg)).join('');
  } catch (err) {
    const target = stillSame();
    if (target) target.innerHTML = `<div class="muted small">Checks unavailable: ${esc(String(err && err.message ? err.message : err))}</div>`;
  }
}

function closeAirframeProfile() {
  const modal = $('#airframe-modal');
  if (modal) modal.classList.add('hidden');
  state.profileReg = null;
}

/* ---------- airframe photo upload / resize / crop ---------- */

const AIRFRAME_PHOTO_OUT = { w: 1280, h: 512 }; // 2.5:1 - matches the profile banner and the fleet card strip
const PHOTO_CROP = {
  reg: null, img: null, zoom: 1, base: 1, offX: 0, offY: 0, drag: null, busy: false,
};

function photoCropEls() {
  return {
    modal: $('#airframe-photo-modal'),
    stage: $('#photo-crop-stage'),
    img: $('#photo-crop-img'),
    file: $('#photo-crop-file'),
    zoom: $('#photo-crop-zoom'),
    save: $('#photo-crop-save'),
    empty: $('#photo-crop-empty'),
    editor: $('#photo-crop-editor'),
  };
}

function openAirframePhotoModal(reg) {
  const ac = findFleetAircraft(reg);
  if (!ac) return;
  const els = photoCropEls();
  if (!els.modal) return;
  PHOTO_CROP.reg = ac.reg;
  PHOTO_CROP.img = null;
  PHOTO_CROP.zoom = 1;
  PHOTO_CROP.base = 1;
  PHOTO_CROP.offX = 0;
  PHOTO_CROP.offY = 0;
  PHOTO_CROP.drag = null;
  PHOTO_CROP.busy = false;
  if (els.file) els.file.value = '';
  if (els.img) els.img.removeAttribute('src');
  if (els.zoom) els.zoom.value = '1';
  els.editor?.classList.add('hidden');
  els.empty?.classList.remove('hidden');
  els.empty?.classList.remove('is-drag');
  if (els.save) { els.save.disabled = true; els.save.textContent = 'Save photo'; }
  const title = $('#airframe-photo-title');
  if (title) title.textContent = `${ac.reg} — resize & crop photo`;
  const sub = $('#airframe-photo-sub');
  if (sub) sub.textContent = `Choose a photo of ${ac.reg}. Drag it into place, zoom to fit the banner frame, then save.`;
  els.modal.classList.remove('hidden');
}

function closeAirframePhotoModal() {
  const els = photoCropEls();
  els.modal?.classList.add('hidden');
  PHOTO_CROP.reg = null;
  PHOTO_CROP.img = null;
  PHOTO_CROP.drag = null;
  PHOTO_CROP.busy = false;
}

function photoCropStageSize() {
  const stage = $('#photo-crop-stage');
  if (!stage) return { w: 0, h: 0 };
  const rect = stage.getBoundingClientRect();
  return { w: Math.max(1, rect.width), h: Math.max(1, rect.height) };
}

function photoCropBaseScale() {
  const img = PHOTO_CROP.img;
  const { w, h } = photoCropStageSize();
  if (!img || !w || !h) return 1;
  // Cover the frame: the photo always fills the whole banner at zoom 1.
  return Math.max(w / img.naturalWidth, h / img.naturalHeight);
}

function photoCropClamp() {
  const img = PHOTO_CROP.img;
  const { w, h } = photoCropStageSize();
  if (!img || !w || !h) return;
  const scale = PHOTO_CROP.base * PHOTO_CROP.zoom;
  const maxX = Math.max(0, (img.naturalWidth * scale - w) / 2);
  const maxY = Math.max(0, (img.naturalHeight * scale - h) / 2);
  PHOTO_CROP.offX = Math.max(-maxX, Math.min(maxX, PHOTO_CROP.offX));
  PHOTO_CROP.offY = Math.max(-maxY, Math.min(maxY, PHOTO_CROP.offY));
}

function photoCropRender() {
  const img = PHOTO_CROP.img;
  const stageImg = $('#photo-crop-img');
  const { w, h } = photoCropStageSize();
  if (!img || !stageImg || !w || !h) return;
  const scale = PHOTO_CROP.base * PHOTO_CROP.zoom;
  const dw = img.naturalWidth * scale;
  const dh = img.naturalHeight * scale;
  const left = (w - dw) / 2 + PHOTO_CROP.offX;
  const top = (h - dh) / 2 + PHOTO_CROP.offY;
  stageImg.style.width = `${dw}px`;
  stageImg.style.height = `${dh}px`;
  stageImg.style.transform = `translate(${left}px, ${top}px)`;
}

function loadPhotoCropFile(file) {
  if (!file) return;
  if (!/^image\//.test(String(file.type || ''))) {
    toast('Please choose an image file (JPG, PNG or WebP).');
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    const img = new Image();
    img.onload = () => {
      if (!img.naturalWidth || !img.naturalHeight) { toast('That image could not be read.'); return; }
      PHOTO_CROP.img = img;
      PHOTO_CROP.zoom = 1;
      PHOTO_CROP.offX = 0;
      PHOTO_CROP.offY = 0;
      const els = photoCropEls();
      if (els.img) els.img.src = img.src;
      els.empty?.classList.add('hidden');
      els.editor?.classList.remove('hidden');
      if (els.zoom) els.zoom.value = '1';
      if (els.save) { els.save.disabled = false; els.save.textContent = 'Save photo'; }
      // The stage can only be measured once the editor is visible.
      requestAnimationFrame(() => {
        PHOTO_CROP.base = photoCropBaseScale();
        photoCropClamp();
        photoCropRender();
      });
    };
    img.onerror = () => toast('That image could not be loaded.');
    img.src = String(reader.result || '');
  };
  reader.onerror = () => toast('That file could not be read.');
  reader.readAsDataURL(file);
}

function photoCropZoomBy(factor) {
  if (!PHOTO_CROP.img) return;
  PHOTO_CROP.zoom = Math.max(1, Math.min(4, PHOTO_CROP.zoom * factor));
  const zoom = $('#photo-crop-zoom');
  if (zoom) zoom.value = String(Math.round(PHOTO_CROP.zoom * 100) / 100);
  photoCropClamp();
  photoCropRender();
}

function photoCropExportDataUrl() {
  const img = PHOTO_CROP.img;
  if (!img) return '';
  const { w, h } = photoCropStageSize();
  const scale = PHOTO_CROP.base * PHOTO_CROP.zoom;
  // Source rectangle currently visible inside the crop frame (in natural image pixels).
  const sw = w / scale;
  const sh = h / scale;
  const sx = img.naturalWidth / 2 - (w / 2 + PHOTO_CROP.offX) / scale;
  const sy = img.naturalHeight / 2 - (h / 2 + PHOTO_CROP.offY) / scale;
  const canvas = document.createElement('canvas');
  canvas.width = AIRFRAME_PHOTO_OUT.w;
  canvas.height = AIRFRAME_PHOTO_OUT.h;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#0b0e14';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = 'high';
  ctx.drawImage(img, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL('image/jpeg', 0.86);
}

async function saveAirframePhotoCrop() {
  const reg = PHOTO_CROP.reg;
  if (!reg || PHOTO_CROP.busy) return;
  const data = photoCropExportDataUrl();
  if (!data) { toast('Choose a photo first.'); return; }
  const els = photoCropEls();
  PHOTO_CROP.busy = true;
  if (els.save) { els.save.disabled = true; els.save.textContent = 'Saving…'; }
  try {
    const saved = await api(`/api/aircraft/${encodeURIComponent(reg)}/photo`, {
      method: 'PUT',
      body: JSON.stringify({ data }),
    });
    PHOTO_CROP.busy = false;
    closeAirframePhotoModal();
    await refreshMeta();
    refreshFleetSelects();
    renderFleet();
    if (state.profileReg === reg && !$('#airframe-modal')?.classList.contains('hidden')) {
      const updated = findFleetAircraft(reg);
      if (updated) renderAirframeProfile(updated);
    }
    toast(saved?.cloud_error
      ? `Photo saved locally for ${reg} - shared fleet sync failed: ${saved.cloud_error}`
      : `Photo saved for ${reg} - shared with the fleet, pilots and phone`, saved?.cloud_error ? '' : 'ok');
  } catch (e) {
    toast(e.message || 'Photo could not be saved');
    PHOTO_CROP.busy = false;
    const cur = photoCropEls();
    if (cur.save) { cur.save.disabled = !PHOTO_CROP.img; cur.save.textContent = 'Save photo'; }
  }
}

async function clearAirframePhoto(reg) {
  const target = String(reg || '').toUpperCase();
  if (!target) return;
  try {
    const cleared = await api(`/api/aircraft/${encodeURIComponent(target)}/photo`, {
      method: 'PUT',
      body: JSON.stringify({ data: '' }),
    });
    await refreshMeta();
    refreshFleetSelects();
    renderFleet();
    if (state.profileReg === target && !$('#airframe-modal')?.classList.contains('hidden')) {
      const updated = findFleetAircraft(target);
      if (updated) renderAirframeProfile(updated);
    }
    toast(cleared?.cloud_error
      ? `Custom photo removed locally - shared fleet sync failed: ${cleared.cloud_error}`
      : `Custom photo removed from ${target} - default photo restored for everyone`, cleared?.cloud_error ? '' : 'ok');
  } catch (e) {
    toast(e.message || 'Photo could not be removed');
  }
}

function initAirframePhotoCrop() {
  const modal = $('#airframe-photo-modal');
  if (!modal) return;
  const stage = $('#photo-crop-stage');
  const file = $('#photo-crop-file');
  const zoom = $('#photo-crop-zoom');
  modal.addEventListener('click', (ev) => {
    if (ev.target === modal || ev.target.closest('[data-close-photo-crop]')) {
      closeAirframePhotoModal();
      return;
    }
    if (ev.target.closest('[data-photo-pick]')) {
      file?.click();
      return;
    }
    if (ev.target.closest('[data-photo-zoom-in]')) { photoCropZoomBy(1.15); return; }
    if (ev.target.closest('[data-photo-zoom-out]')) { photoCropZoomBy(1 / 1.15); return; }
    if (ev.target.closest('[data-photo-center]')) {
      PHOTO_CROP.offX = 0;
      PHOTO_CROP.offY = 0;
      photoCropClamp();
      photoCropRender();
    }
  });
  file?.addEventListener('change', () => {
    loadPhotoCropFile(file.files && file.files[0]);
    file.value = '';
  });
  let dragDepth = 0;
  modal.addEventListener('dragover', (ev) => ev.preventDefault());
  modal.addEventListener('dragenter', (ev) => {
    ev.preventDefault();
    dragDepth += 1;
    $('#photo-crop-empty')?.classList.add('is-drag');
  });
  modal.addEventListener('dragleave', () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) $('#photo-crop-empty')?.classList.remove('is-drag');
  });
  modal.addEventListener('drop', (ev) => {
    ev.preventDefault();
    dragDepth = 0;
    $('#photo-crop-empty')?.classList.remove('is-drag');
    const f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
    if (f) loadPhotoCropFile(f);
  });
  zoom?.addEventListener('input', () => {
    if (!PHOTO_CROP.img) return;
    PHOTO_CROP.zoom = Math.max(1, Math.min(4, Number(zoom.value) || 1));
    photoCropClamp();
    photoCropRender();
  });
  stage?.addEventListener('wheel', (ev) => {
    if (!PHOTO_CROP.img) return;
    ev.preventDefault();
    photoCropZoomBy(ev.deltaY < 0 ? 1.08 : 1 / 1.08);
  }, { passive: false });
  stage?.addEventListener('pointerdown', (ev) => {
    if (!PHOTO_CROP.img) return;
    ev.preventDefault();
    PHOTO_CROP.drag = { id: ev.pointerId, x: ev.clientX, y: ev.clientY, ox: PHOTO_CROP.offX, oy: PHOTO_CROP.offY };
    try { stage.setPointerCapture(ev.pointerId); } catch { /* ignore */ }
    stage.classList.add('is-dragging');
  });
  stage?.addEventListener('pointermove', (ev) => {
    const d = PHOTO_CROP.drag;
    if (!d || d.id !== ev.pointerId) return;
    PHOTO_CROP.offX = d.ox + (ev.clientX - d.x);
    PHOTO_CROP.offY = d.oy + (ev.clientY - d.y);
    photoCropClamp();
    photoCropRender();
  });
  const endDrag = (ev) => {
    const d = PHOTO_CROP.drag;
    if (!d || (ev && d.id !== ev.pointerId)) return;
    PHOTO_CROP.drag = null;
    stage?.classList.remove('is-dragging');
    try { if (ev?.pointerId != null) stage.releasePointerCapture(ev.pointerId); } catch { /* ignore */ }
  };
  stage?.addEventListener('pointerup', endDrag);
  stage?.addEventListener('pointercancel', endDrag);
  $('#photo-crop-save')?.addEventListener('click', saveAirframePhotoCrop);
  window.addEventListener('resize', () => {
    const m = $('#airframe-photo-modal');
    if (!m || m.classList.contains('hidden') || !PHOTO_CROP.img) return;
    PHOTO_CROP.base = photoCropBaseScale();
    photoCropClamp();
    photoCropRender();
  });
}

/* ---------- individual aircraft schedule ---------- */

function closeAircraftSchedule() {
  $('#schedule-modal')?.classList.add('hidden');
  state.scheduleReg = null;
}

function openAircraftSchedule(reg) {
  const ac = findFleetAircraft(reg);
  if (!ac) {
    toast(`Unknown registration: ${reg}`);
    return;
  }
  state.scheduleReg = ac.reg;
  renderAircraftSchedule(ac);
  $('#schedule-modal')?.classList.remove('hidden');
  const body = $('#schedule-body');
  if (body) body.scrollTop = 0;
}

function renderAircraftSchedule(ac) {
  const body = $('#schedule-body');
  if (!body) return;
  const flights = (state.flights || [])
    .filter((f) => f.aircraft?.reg === ac.reg)
    .sort((a, b) => Date.parse(a.etd_utc) - Date.parse(b.etd_utc) || a.id - b.id);
  const airlineName = ac.airline_name || ac.operator || 'Aircraft';
  const days = new Map();
  flights.forEach((f) => {
    const key = dateInTz(f.etd_utc, f.origin.tz || 'UTC');
    if (!days.has(key)) days.set(key, []);
    days.get(key).push(f);
  });
  let html = `
    <header class="schedule-head">
      <div>
        <span class="page-eyebrow">${esc(airlineName)} · Aircraft schedule</span>
        <h2 id="schedule-title">${esc(ac.reg)} <span class="schedule-type">${esc(ac.type_name || ac.type_icao || '')}</span></h2>
      </div>
      <button type="button" class="btn ghost icon-btn" data-close-schedule aria-label="Close aircraft schedule">✕</button>
    </header>
    <div class="schedule-body">
      <p class="schedule-intro">Every flight locks ${esc(ac.reg)} from off-blocks to in-block. Another flight overlapping a locked block cannot be filed on this aircraft. Ground gaps show the minimum turnaround applied by Dispatch.</p>`;
  if (!flights.length) {
    html += `<div class="empty schedule-empty">No flights planned for ${esc(ac.reg)} yet — the aircraft is available.</div>`;
  } else {
    [...days.entries()].forEach(([day, dayFlights]) => {
      html += `<section class="schedule-day">
        <header class="schedule-day-head"><span>${esc(formatDay(day) || day)}</span><span>${dayFlights.length} flight${dayFlights.length === 1 ? '' : 's'}</span></header>`;
      dayFlights.forEach((f) => {
        const orig = f.origin.iata || f.origin.icao;
        const dest = f.dest.iata || f.dest.icao;
        const liveAir = f.status === 'live' && flightIsAirborne(f);
        const statusLabel = f.status === 'live' ? (liveAir ? 'IN FLIGHT' : 'ON STAND') : f.status === 'completed' ? 'COMPLETED' : f.status === 'cancelled' ? 'CANCELLED' : 'SCHEDULED';
        const statusCls = f.status === 'live' ? (liveAir ? 'red' : 'green') : f.status === 'completed' ? 'green' : f.status === 'cancelled' ? 'red' : 'dim';
        const pilot = flightPilotName(f) ? ` · Pilot · ${esc(flightPilotName(f))}` : '';
        const coord = f.coordinated ? ` · ETD coordinated from ${esc(f.filed_etd_local)} LT` : '';
        html += `
          <article class="schedule-item ${esc(f.status || 'upcoming')}">
            <div class="schedule-time">
              <strong class="mono">${esc(f.etd_local)}</strong>
              <span>${esc(orig)} LT</span>
              <small class="mono">${esc(fmtZulu(f.etd_utc))}</small>
            </div>
            <div class="schedule-main">
              <div class="schedule-line">
                <span class="flt mono">${flightNoHtml(f.flight_number)}</span>
                <span class="route">${esc(orig)} → ${esc(dest)}</span>
                <span class="badge ${statusCls}">${statusLabel}</span>
                ${timingChip(f)}
              </div>
              <div class="schedule-meta">ETA ${esc(f.eta_local)} ${esc(dest)} LT (${esc(fmtZulu(f.eta_utc))}) · ${esc(String(f.block_min))}' block${pilot}${coord}</div>
              ${f.notes ? `<div class="schedule-meta">RMK · ${esc(f.notes)}</div>` : ''}
            </div>
          </article>`;
        const iv = flightLockInterval(f);
        const next = flights[flights.indexOf(f) + 1];
        if (!iv) return;
        const arrivalTurn = Number(f.arrival_briefing?.turnaround?.min_turn) || 0;
        if (next) {
          const gapMin = Math.round((Date.parse(next.etd_utc) - iv.end) / 60000);
          const req = next.turn ? Number(next.turn.min_turn) : arrivalTurn;
          const where = next.origin.iata || next.origin.icao;
          const reqText = req ? ` · min ${req}' ${next.turn?.is_home_base ? 'home base' : 'outstation'} turnaround` : '';
          const slack = next.turn ? ` · slack ${esc(String(next.turn.slack_min))}'` : '';
          html += `<div class="schedule-gap ${gapMin >= req ? 'lock-free' : ''}"><strong>${gapMin} min on ground at ${esc(where)}</strong>${esc(reqText)}${slack}</div>`;
        } else if (arrivalTurn) {
          const earliest = new Date(iv.end + arrivalTurn * 60000).toISOString().slice(11, 16);
          const role = f.arrival_briefing?.turnaround?.is_home_base ? 'home base' : 'outstation';
          html += `<div class="schedule-gap"><strong>Earliest next off-blocks ${earliest}Z</strong> · ${arrivalTurn}' ${role} turnaround at ${esc(dest)}</div>`;
        }
      });
      html += '</section>';
    });
  }
  html += `
      <div class="schedule-actions">
        <span class="muted small">Aircraft schedules are shared across all pilots.</span>
        <div>
          <button type="button" class="btn ghost" data-schedule-file="${esc(ac.reg)}">File flight with ${esc(ac.reg)}</button>
          <button type="button" class="btn ghost" data-close-schedule>Close</button>
        </div>
      </div>
    </div>`;
  body.innerHTML = html;
}

function airframeNeedsHydration(ac) {
  if (!ac) return false;
  if (!ac.profile_updated_at) return true;
  // Older cached profiles can be missing first-flight / construction details;
  // opening them retries the online lookup so the missing fields fill in.
  return !String(ac.first_flight || '').trim()
    || !String(ac.built || '').trim()
    || !String(ac.msn || '').trim()
    || !String(ac.model || '').trim();
}

function openAirframeProfile(reg) {
  const ac = findFleetAircraft(reg);
  if (!ac) {
    toast(`Unknown registration: ${reg}`);
    return;
  }
  state.profileReg = ac.reg;
  state.profileTab = 'overview';
  renderAirframeProfile(ac);
  $('#airframe-modal')?.classList.remove('hidden');
  if (airframeNeedsHydration(ac) && !state.profileHydrating) {
    hydrateAirframeProfile(ac.reg, false);
  }
}

async function hydrateAirframeProfile(reg, force = false) {
  if (state.profileHydrating) return;
  state.profileHydrating = true;
  const btn = $('#airframe-profile-form [data-airframe-refresh]');
  if (btn) { btn.disabled = true; btn.textContent = 'Refreshing…'; }
  try {
    const data = await api(`/api/airframes/lookup?reg=${encodeURIComponent(reg)}${force ? '&force=true' : ''}`);
    await refreshMeta();
    refreshFleetSelects();
    renderFleet();
    if (state.profileReg === reg && !$('#airframe-modal')?.classList.contains('hidden')) {
      const updated = findFleetAircraft(reg);
      if (updated) renderAirframeProfile(updated);
    }
    if (force) {
      toast(data.airframe?.photo_url ? 'Airframe data and photo refreshed' : 'Airframe data refreshed', 'ok');
    }
  } catch (e) {
    if (force) toast(e.message);
  } finally {
    state.profileHydrating = false;
    const liveBtn = $('#airframe-profile-form [data-airframe-refresh]');
    if (liveBtn) { liveBtn.disabled = false; liveBtn.textContent = 'Refresh data'; }
  }
}

async function saveAirframeProfile(ev) {
  ev.preventDefault();
  const form = ev.target;
  const reg = form?.dataset?.reg;
  if (!reg) return;
  const existing = findFleetAircraft(reg);
  const oldAirline = String(existing?.airline_icao || '').toUpperCase();
  const fd = new FormData(form);
  const airlineIcao = String(fd.get('airline_icao') || '').toUpperCase();
  const payload = {
    notes: String(fd.get('notes') || ''),
  };
  if (airlineIcao) payload.airline_icao = airlineIcao;
  const turn = String(fd.get('min_turn') || '').trim();
  if (turn !== '') payload.min_turn = Number(turn);
  const btn = form.querySelector('button[type="submit"]');
  if (btn) btn.disabled = true;
  try {
    const data = await api(`/api/aircraft/${encodeURIComponent(reg)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
    await refreshMeta();
    refreshFleetSelects();
    await loadFlights();
    renderFleet();
    const updated = findFleetAircraft(reg);
    if (updated && state.profileReg === reg) renderAirframeProfile(updated);
    const shifts = Array.isArray(data.shifts) ? data.shifts.length : 0;
    const moved = airlineIcao && oldAirline && airlineIcao !== oldAirline;
    const newAirline = updated || existing || {};
    toast(
      moved
        ? `Saved — ${reg} moved to ${airlineDisplayName({ icao: airlineIcao, name: newAirline.airline_name })}`
        : shifts
          ? `Saved — ${shifts} downstream flight${shifts === 1 ? '' : 's'} recalculated`
          : 'Airframe settings saved',
      'ok',
    );
  } catch (e) {
    toast(e.message);
    if (btn) btn.disabled = false;
  }
}

async function searchAirframeMoveAirports(reg, query) {
  const box = $('#airframe-move-results');
  if (!box) return;
  const q = String(query || '').trim();
  if (q.length < 2) {
    box.classList.add('hidden');
    box.innerHTML = '';
    return;
  }
  const seq = (state.airframeMoveSeq || 0) + 1;
  state.airframeMoveSeq = seq;
  try {
    const data = await api(`/api/airports?q=${encodeURIComponent(q)}&limit=8`);
    if (seq !== state.airframeMoveSeq || state.profileReg !== reg) return;
    const list = Array.isArray(data?.airports) ? data.airports : [];
    if (!list.length) {
      box.innerHTML = '<div class="airframe-move-empty">No airports found.</div>';
      box.classList.remove('hidden');
      return;
    }
    box.innerHTML = list.map((ap) => `<button type="button" class="airframe-move-option" data-move-airport="${esc(ap.icao)}" role="option">
      <b class="mono">${esc(ap.icao)}</b>
      <span>${esc([ap.iata, ap.name, ap.city, ap.country].filter(Boolean).join(' \u00b7 '))}</span>
    </button>`).join('');
    box.classList.remove('hidden');
  } catch {
    if (seq === state.airframeMoveSeq) { box.classList.add('hidden'); box.innerHTML = ''; }
  }
}

async function moveAirframeToAirport(reg, icao) {
  const target = String(icao || '').trim().toUpperCase();
  try {
    await api(`/api/aircraft/${encodeURIComponent(reg)}`, {
      method: 'PATCH',
      body: JSON.stringify({ location_override: target }),
    });
    await refreshMeta();
    refreshFleetSelects();
    await loadFlights();
    renderFleet();
    const updated = findFleetAircraft(reg);
    if (updated && state.profileReg === reg) renderAirframeProfile(updated);
    if (target) {
      const ap = airportByIcao(target) || airportByCode(target) || {};
      toast(`${reg} moved to ${target}${ap.name ? ` - ${ap.name}` : ''}`, 'ok');
    } else {
      toast(`${reg} location now follows its flights`, 'ok');
    }
  } catch (e) {
    toast(e.message || 'Aircraft could not be moved');
  }
}

async function removeAirframeFromFleet(reg) {
  if (!window.confirm(`Remove ${reg} from your SWISS fleet?\n\nFiled flights on this airframe must be cancelled first.`)) return;
  try {
    await api(`/api/aircraft/${encodeURIComponent(reg)}`, { method: 'DELETE' });
    closeAirframeProfile();
    await refreshMeta();
    refreshFleetSelects();
    renderFleet();
    toast(`${reg} removed from the fleet`, 'ok');
  } catch (e) {
    toast(e.message);
  }
}

function openFleetFlights(reg) {
  closeAirframeProfile();
  state.chainFilter = reg;
  const filter = $('#chain-filter');
  if (filter) filter.value = reg;
  const regFlights = (state.flights || []).filter((f) => f.aircraft.reg === reg);
  const pick = regFlights.find((f) => f.status === 'live')
    || regFlights.find((f) => f.status === 'upcoming')
    || regFlights[regFlights.length - 1];
  if (pick) state.selectedId = pick.id;
  setTab('rotation');
  renderChain();
  renderWatch();
}

function openFleetFile(reg) {
  closeAirframeProfile();
  setTab('flightplan');
  resetForm({ aircraft: reg });
  requestAnimationFrame(() => {
    $('#file-panel')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    $('#f-flight-number')?.focus({ preventScroll: true });
  });
}

/* ---------- register airframe modal ---------- */

function setRegisterStatus(text, isError = false) {
  const el = $('#airframe-register-status');
  if (!el) return;
  el.textContent = text || '';
  el.classList.toggle('error', !!isError);
}

function openRegisterModal() {
  const modal = $('#register-modal');
  if (!modal) return;
  state.registerResults = [];
  state.registerPreview = null;
  state.registerManual = false;
  state.registerBusy = false;
  state.registerSeq += 1;
  if (state.registerSearchTimer) {
    clearTimeout(state.registerSearchTimer);
    state.registerSearchTimer = null;
  }
  const input = $('#airframe-search-input');
  if (input) input.value = '';
  const results = $('#airframe-search-results');
  if (results) results.innerHTML = '';
  const preview = $('#airframe-preview');
  if (preview) preview.innerHTML = '';
  setRegisterStatus('');
  modal.classList.remove('hidden');
  setTimeout(() => input?.focus(), 30);
}

function closeRegisterModal() {
  const modal = $('#register-modal');
  if (!modal) return;
  modal.classList.add('hidden');
  state.registerSeq += 1;
  state.registerResults = [];
  state.registerPreview = null;
  state.registerManual = false;
  state.registerBusy = false;
}

function renderAirframeSearchResults() {
  const host = $('#airframe-search-results');
  if (!host) return;
  host.innerHTML = state.registerResults.map((a) => `
    <button type="button" class="airframe-result" role="option" data-airframe-pick="${esc(a.reg)}">
      <span class="airframe-result-reg">${esc(a.reg)}</span>
      <span class="airframe-result-main">
        <strong>${esc(a.type_name || a.type_icao || 'Unknown type')}${a.msn ? ` · MSN ${esc(a.msn)}` : ''}</strong>
        <small>${esc([a.operator, a.built ? `built ${String(a.built).slice(0, 4)}` : '', a.type_icao].filter(Boolean).join(' · ') || 'No operator recorded')}</small>
      </span>
      <span class="airframe-result-side">${a.in_fleet ? '<span class="badge green">IN FLEET</span>' : '<span class="badge dim">SELECT</span>'}</span>
    </button>`).join('');
}

async function searchAirframesLocal(query) {
  const q = String(query || '').trim();
  const resultsEl = $('#airframe-search-results');
  if (!resultsEl) return;
  if (!q) {
    state.registerResults = [];
    resultsEl.innerHTML = '';
    return;
  }
  const seq = ++state.registerSeq;
  let data;
  try {
    data = await api(`/api/airframes/search?q=${encodeURIComponent(q)}&limit=10`);
  } catch (e) {
    if (seq === state.registerSeq) setRegisterStatus(e.message, true);
    return;
  }
  if (seq !== state.registerSeq) return;
  state.registerResults = data.airframes || [];
  renderAirframeSearchResults();
  if (state.registerResults.length) setRegisterStatus('');
  else setRegisterStatus(`No local matches for “${q}”. Press Enter or click Look up to search online.`);
}

async function lookupAirframeRegistration(value) {
  const reg = String(value || '').trim().toUpperCase().replace(/\s+/g, '');
  if (!reg || state.registerBusy) return;
  const seq = ++state.registerSeq;
  state.registerManual = false;
  state.registerPreview = null;
  const previewEl = $('#airframe-preview');
  if (previewEl) previewEl.innerHTML = '';
  setRegisterStatus(`Looking up ${reg}…`);
  const btn = $('#airframe-lookup-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Looking up…'; }
  try {
    const data = await api(`/api/airframes/lookup?reg=${encodeURIComponent(reg)}`);
    if (seq !== state.registerSeq) return;
    state.registerPreview = data.airframe;
    setRegisterStatus('');
    renderAirframePreview();
  } catch (e) {
    if (seq !== state.registerSeq) return;
    state.registerPreview = { notFound: true, reg, error: e.message };
    state.registerManual = false;
    setRegisterStatus(e.message, true);
    renderAirframePreview();
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Look up'; }
  }
}

function renderAirframePreview() {
  const host = $('#airframe-preview');
  if (!host) return;
  const preview = state.registerPreview;
  if (!preview) {
    host.innerHTML = '';
    return;
  }
  if (preview.notFound) {
    if (state.registerManual) {
      renderManualAirframeForm(preview.reg || '');
      return;
    }
    host.innerHTML = `
      <div class="airframe-preview-card">
        <div class="airframe-preview-actions">
          <span class="muted small">No aircraft matched <strong class="mono">${esc(preview.reg || '')}</strong> in the database or online lookup.</span>
          <div><button type="button" class="btn ghost" data-register-manual="${esc(preview.reg || '')}">Register manually</button></div>
        </div>
      </div>`;
    return;
  }

  const ac = preview;
  const inFleet = !!ac.in_fleet;
  const category = ac.suggested_category || 'medium';
  const extra = OUTSTATION_EXTRA[category] || 10;
  const links = airframeLinksHtml(ac);
  const source = ac.profile_source || 'Local database';
  const opLine = [ac.operator, ac.country].filter(Boolean).join(' · ') || 'Operator not recorded';
  host.innerHTML = `
    <div class="airframe-preview-card">
      <div class="airframe-preview-top">
        ${airframePhotoHtml(ac)}
        <div class="airframe-identity">
          <div class="airframe-badges">
            ${inFleet ? '<span class="badge green">ALREADY IN FLEET</span>' : '<span class="badge dim">READY TO REGISTER</span>'}
            ${ac.operator_icao ? `<span class="badge dim">${esc(ac.operator_icao)}</span>` : ''}
            ${ac.age_years != null ? `<span class="badge dim">${ac.age_years} yrs</span>` : ''}
          </div>
          <p class="airframe-type-line">${esc(ac.type_name || ac.type_icao || 'Unknown aircraft')}</p>
          <p class="airframe-op-line">${esc(opLine)}</p>
          <div class="airframe-links">${links || '<span class="muted small">No external profile links yet</span>'}</div>
        </div>
      </div>
      <div class="airframe-specs">${airframeSpecTiles(ac)}</div>
      ${inFleet ? `
        <div class="airframe-preview-actions">
          <span class="muted small"><strong class="mono">${esc(ac.reg)}</strong> is already registered in your fleet.</span>
          <div><button type="button" class="btn primary" data-open-fleet-profile="${esc(ac.reg)}">Open profile</button></div>
        </div>` : `
        <form id="register-preview-form" class="airframe-preview-form" data-reg="${esc(ac.reg)}" autocomplete="off">
          <label>Airline
            <select name="airline_icao" aria-label="Operating airline">${airframeAirlineOptions('SWR')}</select>
          </label>
          <label>Minimum gap at base (min)
            <input name="min_turn" type="number" min="10" max="240" step="1" value="${esc(String(ac.suggested_min_turn || 45))}" />
          </label>
          <label title="Extra minutes added at any airport that is not a SWISS home base (ZRH / GVA)">Outstation buffer (non-base)
            <input class="outstation-extra" type="text" value="+${extra} min" disabled />
          </label>
          <label class="field-wide">Dispatcher notes (optional)
            <textarea name="notes" rows="2" maxlength="500" placeholder="e.g. First A220 for short SWISS rotations"></textarea>
          </label>
          <div class="field-wide airframe-preview-actions">
            <span class="muted small">Data: ${esc(source)}${ac.profile_updated_at ? ` · refreshed ${esc(fmtZulu(ac.profile_updated_at))}` : ''}</span>
            <div><button type="submit" class="btn primary" id="register-confirm-btn">Register ${esc(ac.reg)}</button></div>
          </div>
        </form>`}
    </div>`;
}

function renderManualAirframeForm(reg) {
  const host = $('#airframe-preview');
  if (!host) return;
  host.innerHTML = `
    <form id="register-manual-form" class="airframe-manual-form" autocomplete="off">
      <label>Registration
        <input name="reg" type="text" value="${esc(reg || '')}" placeholder="HB-…" required maxlength="10" spellcheck="false" />
      </label>
      <label>Airline
        <select name="airline_icao" aria-label="Operating airline">${airframeAirlineOptions('SWR')}</select>
      </label>
      <label>ICAO type code (required)
        <input name="type_icao" type="text" placeholder="e.g. A320" required maxlength="8" spellcheck="false" />
      </label>
      <label>Type name
        <input name="type_name" type="text" placeholder="e.g. Airbus A320-214" maxlength="60" />
      </label>
      <label>Manufacturer
        <input name="manufacturer" type="text" placeholder="e.g. Airbus" maxlength="60" />
      </label>
      <label>Model / variant
        <input name="model" type="text" placeholder="e.g. A320-214" maxlength="60" />
      </label>
      <label>MSN
        <input name="msn" type="text" placeholder="e.g. 545" maxlength="20" spellcheck="false" />
      </label>
      <label>Minimum gap at base (min)
        <input name="min_turn" type="number" min="10" max="240" step="1" value="45" />
      </label>
      <label title="Extra minutes added at any airport that is not a SWISS home base (ZRH / GVA)">Outstation buffer (non-base)
        <input class="outstation-extra" type="text" value="+10 min" disabled />
      </label>
      <label class="field-wide">Dispatcher notes (optional)
        <textarea name="notes" rows="2" maxlength="500" placeholder="Optional remarks"></textarea>
      </label>
      <div class="field-wide airframe-preview-actions">
        <span class="muted small">Manual airframes are saved to the local database. You can refresh data online later from the profile card.</span>
        <div><button type="submit" class="btn primary" id="register-manual-submit">Register manually</button></div>
      </div>
    </form>`;
}

async function submitAirframeRegistration(payload, btn) {
  if (state.registerBusy) return;
  state.registerBusy = true;
  if (btn) btn.disabled = true;
  setRegisterStatus('Registering airframe…');
  try {
    const data = await api('/api/aircraft', { method: 'POST', body: JSON.stringify(payload) });
    state.registerBusy = false;
    await refreshMeta();
    refreshFleetSelects();
    renderFleet();
    closeRegisterModal();
    const ac = data.aircraft || {};
    toast(`${ac.reg} registered · ${ac.type_name || ac.type_icao}`, 'ok');
    openAirframeProfile(ac.reg);
  } catch (e) {
    state.registerBusy = false;
    setRegisterStatus(e.message, true);
    if (btn) btn.disabled = false;
  }
}

/* ---------- auto-update pill (GET /api/update, POST /api/update/apply) ---------- */

function closeUpdateReadyModal() {
  $('#update-ready-modal')?.classList.add('hidden');
}

function showUpdateReadyModal(u) {
  const modal = $('#update-ready-modal');
  const body = $('#update-ready-body');
  if (!modal || !body || !u) return;
  const ver = u.version || u.latest || '';
  const notes = String(u.notes || '').trim();
  body.innerHTML = `<p class="gate-suggest-line">SWISS Dispatch <b>v${esc(ver)}</b> has been downloaded and is ready to install.</p>
    ${notes ? `<p class="muted small">${esc(notes)}</p>` : ''}
    <p class="muted small">Restart now, or choose Later and the update will be installed automatically the next time Dispatch starts. Your flight data is untouched.</p>`;
  modal.classList.remove('hidden');
}

function renderUpdatePill() {
  const u = state.update;
  const btn = $('#settings-install-update');
  if (btn) {
    if (u && u.ready) {
      btn.classList.remove('hidden');
      btn.disabled = false;
      const notes = u.notes ? `\n${u.notes}` : '';
      btn.title = `SWISS Dispatch ${u.version} has been downloaded and will be installed when Dispatch restarts.${notes}`;
      btn.textContent = `Install update v${u.version || u.latest || ''} & restart`;
    } else {
      btn.classList.add('hidden');
      btn.disabled = true;
    }
  }
  if (u && u.ready && u.version && state.updateReadyAnnounced !== u.version) {
    state.updateReadyAnnounced = u.version;
    showUpdateReadyModal(u);
  }
}

async function refreshUpdateStatus(force = false, options = {}) {
  try {
    const timeout = Number(options.timeout) > 0 ? Number(options.timeout) : 30000;
    const data = force
      ? await api('/api/update/check', { method: 'POST', timeout })
      : await api('/api/update', { timeout: Math.min(timeout, 15000) });
    state.update = data;
    renderUpdatePill();
    return data;
  } catch (e) {
    return null;   // updates are best-effort; never disturb the app
  }
}

async function autoCheckUpdatesOnLaunch() {
  if (uiSuspended()) return;
  const data = await refreshUpdateStatus(true, { timeout: 45000 });
  if (!data) return;
  if (data.checking || data.downloading) {
    await waitForUpdateIdle(180000);
  }
}

async function waitForUpdateIdle(maxMs = 240000) {
  const deadline = Date.now() + maxMs;
  while (Date.now() < deadline) {
    const cur = state.update;
    if (cur && !cur.checking && !cur.downloading) return cur;
    await new Promise((resolve) => setTimeout(resolve, 1200));
    const next = await refreshUpdateStatus(false);
    if (!next) return null;
  }
  return state.update || null;
}

async function installUpdate() {
  const u = state.update;
  if (!u || !u.ready) return;
  const btn = $('#settings-install-update');
  if (btn) { btn.disabled = true; btn.textContent = 'Restarting...'; }
  toast(`Restarting SWISS Dispatch ${u.version}...`);
  try {
    await api('/api/update/apply', { method: 'POST' });
  } catch (e) {
    toast(e.message);
    refreshUpdateStatus(true);
  }
}

/* ---------- polling & settings ---------- */

async function poll() {
  if (!state.appStarted || state.polling) return;
  state.polling = true;
  try {
    await loadFlights();
  } catch (e) {
    /* transient errors are surfaced by loadFlights / the next successful poll */
  } finally {
    state.polling = false;
  }
}

// Poll every 30 s only while a flight is actually moving, otherwise every 60 s.
let pollTimer = null;

const LIVE_TRACK_STALE_MS = 12 * 60 * 1000;
// Freshness is used only to decide poll cadence; flight status and following stay as-is.
function liveTrackIsFresh(f, nowMs = Date.now()) {
  const updated = Date.parse((f && f.track && f.track.updated_at) || '');
  return Number.isFinite(updated) && (nowMs - updated) <= LIVE_TRACK_STALE_MS;
}
function livePollingActive() {
  const g = state.gsx;
  const gsxBusy = Boolean(g && g.available && g.running && (
    (Array.isArray(g.services) && g.services.some((s) => s && s.active))
    || ['boarding', 'deboarding', 'refueling', 'catering', 'cleaning', 'de-icing',
        'pushback', 'taxiing', 'taxi', 'landing'].includes(String(g.phase || '').toLowerCase())
  ));
  // Only poll fast while a flight is actually live/moving with FRESH tracker data, or
  // GSX is busy. A stale live flight stays displayed live but no longer burns the 2 s loop.
  return gsxBusy || (state.flights || []).some((f) => {
    if (f.status === 'completed' || f.status === 'cancelled') return false;
    const trackStatus = String((f.track && f.track.status) || '').toLowerCase();
    const moving = f.status === 'live'
      || ['airborne', 'landed', 'taxi', 'boarding'].includes(trackStatus);
    return moving && liveTrackIsFresh(f);
  });
}
function schedulePoll(delay = null) {
  if (pollTimer) clearTimeout(pollTimer);
  pollTimer = null;
  // No desktop polling at all while the window is hidden/minimised; resumeUiWork()
  // polls immediately when the window becomes visible again. The server-side phone
  // relay keeps running independently.
  if (uiSuspended()) return;
  const wait = delay != null ? delay : (livePollingActive() ? 2000 : 60000);
  pollTimer = setTimeout(async () => {
    pollTimer = null;
    if (uiSuspended()) return;
    await poll();
    schedulePoll();
  }, wait);
}

async function refreshMeta() {
  state.meta = await api('/api/meta');
  syncClockFromMeta(state.meta);
  applyMetaToChrome();
}

// Custom home background: draft is null (unchanged), '' (remove) or a resized data URL.
let homeBgDraft = null;
let homeBgExisting = '';

function toggleHomeBgSettings() {
  const sel = $('#settings-welcome-background');
  const row = $('#settings-welcome-custom');
  if (!sel) return;
  row?.classList.toggle('hidden', sel.value !== 'custom');
}

function updateHomeBgPreview() {
  const img = $('#settings-welcome-preview img');
  const box = $('#settings-welcome-preview');
  const status = $('#settings-welcome-status');
  const src = homeBgDraft != null ? homeBgDraft : homeBgExisting;
  if (box && img) {
    if (src) { img.src = src; box.classList.remove('hidden'); }
    else { img.removeAttribute('src'); box.classList.add('hidden'); }
  }
  if (status) {
    if (homeBgDraft) status.textContent = 'New custom image ready - click Save settings to apply it.';
    else if (homeBgDraft === '') status.textContent = 'Custom image will be removed when you save.';
    else if (homeBgExisting) status.textContent = 'Custom image saved. Choose another file to replace it.';
    else status.textContent = 'Choose a custom background image (JPG, PNG or WebP).';
  }
}

function loadHomeBgFile(file) {
  if (!file) return;
  if (!/^image\//.test(String(file.type || ''))) {
    toast('Please choose an image file (JPG, PNG or WebP).', 'error');
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    const img = new Image();
    img.onload = () => {
      const scale = Math.min(1, 1920 / Math.max(1, img.naturalWidth));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
      const ctx = canvas.getContext('2d');
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      let data = canvas.toDataURL('image/jpeg', 0.85);
      // Stay under the backend limit by stepping quality/size down.
      let quality = 0.8;
      while (data.length > 4_200_000 && quality >= 0.4) {
        data = canvas.toDataURL('image/jpeg', quality);
        quality -= 0.1;
      }
      if (data.length > 4_200_000) {
        const c2 = document.createElement('canvas');
        c2.width = Math.max(1, Math.round(canvas.width * 0.7));
        c2.height = Math.max(1, Math.round(canvas.height * 0.7));
        c2.getContext('2d').drawImage(canvas, 0, 0, c2.width, c2.height);
        data = c2.toDataURL('image/jpeg', 0.75);
      }
      if (data.length > 4_500_000) {
        toast('That image is too large even after resizing - please choose a smaller one.', 'error');
        return;
      }
      homeBgDraft = data;
      updateHomeBgPreview();
    };
    img.onerror = () => toast('That image could not be loaded.', 'error');
    img.src = String(reader.result || '');
  };
  reader.onerror = () => toast('That file could not be read.', 'error');
  reader.readAsDataURL(file);
}

async function openSettings() {
  const modal = $('#settings-modal');
  const form = $('#settings-form');
  const status = $('#settings-status');
  let data;
  try {
    data = await api('/api/settings');
  } catch (e) {
    toast(e.message);
    return;
  }
  const values = data.values || {};
  const env = data.env_defaults || {};
  const f = form.elements;

  f.elevatex_user_id.value = values.elevatex_user_id || '';
  f.tracker.value = (data.tracker || state.meta?.tracker) === 'volanta' ? 'volanta' : 'elevatex';
  f.volanta_username.value = values.volanta_username || '';
  if (f.app_close_behavior) f.app_close_behavior.value = values.app_close_behavior === 'tray' ? 'tray' : 'exit';
  if (f.window_mode) {
    const wm = values.window_mode === 'windowed' ? 'windowed'
      : (values.window_mode === 'fullscreen_nobar' ? 'fullscreen_nobar' : 'fullscreen');
    f.window_mode.value = wm;
  }
  if (f.discord_rpc) f.discord_rpc.checked = data.discord_rpc !== false;
  if (f.welcome_background) {
    const wbg = ['photo', 'custom'].includes(String(values.welcome_background || '').toLowerCase())
      ? values.welcome_background : 'video';
    f.welcome_background.value = wbg;
  }
  homeBgDraft = null;
  homeBgExisting = String(values.welcome_bg || '');
  const wfile = $('#settings-welcome-file');
  if (wfile) wfile.value = '';
  toggleHomeBgSettings();
  updateHomeBgPreview();
  const drs = $('#discord-rpc-status');
  if (drs) {
    const st = data.discord_rpc_status || {};
    if (data.discord_rpc === false) drs.textContent = 'Discord Rich Presence is off.';
    else if (st.connected) drs.textContent = `Connected to Discord${st.details ? ` - ${st.details}${st.state ? ` - ${st.state}` : ''}` : ''}`;
    else drs.textContent = `Waiting for the Discord desktop app${st.last_error ? ` (${st.last_error})` : ''}.`;
  }

  f.elevatex_user_id.placeholder = env.elevatex_user_id
    ? `env: ${env.elevatex_user_id}` : 'your ElevateX username';
  f.volanta_username.placeholder = env.volanta_username
    ? `env: ${env.volanta_username}` : 'your Volanta username';
  form.dataset.envVolanta = env.volanta_username ? '1' : '';
  toggleTrackerSettings();
  $$('[data-clear-secret]', form).forEach((btn) => btn.classList.add('hidden'));

  const updateStatus = $('#settings-update-status');
  if (updateStatus) updateStatus.textContent = 'Checks GitHub for a newer SWISS Dispatch build.';
  status.textContent = '';
  status.classList.remove('error');
  modal.classList.remove('hidden');
  refreshUpdateStatus().then((u) => {
    const manualBtn = $('#settings-check-update');
    if (!updateStatus || !u || $('#settings-modal').classList.contains('hidden') || manualBtn?.disabled) return;
    if (u.ready) updateStatus.textContent = `Update v${u.version || u.latest || ''} is ready - click Install update below.`;
    else if (u.available) updateStatus.textContent = `Update v${u.latest || u.version || ''} available - downloading in the background.`;
    else if (u.error) updateStatus.textContent = `Update check failed: ${u.error}`;
    else updateStatus.textContent = `Up to date (v${u.current || state.meta?.version || ''}).`;
  }).catch(() => {});
  if (f.tracker.value === 'volanta') f.volanta_username.focus();
  else f.elevatex_user_id.focus();
}

function toggleTrackerSettings() {
  const select = $('#settings-tracker');
  const value = select?.value === 'volanta' ? 'volanta' : 'elevatex';
  $('#tracker-elevatex')?.classList.toggle('hidden', value !== 'elevatex');
  $('#tracker-volanta')?.classList.toggle('hidden', value !== 'volanta');
}

function normalizeWindowMode(mode) {
  const raw = String(mode || '').trim().toLowerCase();
  if (raw === 'windowed') return 'windowed';
  if (raw === 'fullscreen_nobar' || raw === 'fullscreen-no-bar') return 'fullscreen_nobar';
  return 'fullscreen';
}

function windowModeLabel(mode) {
  const m = normalizeWindowMode(mode);
  return m === 'windowed' ? 'Windowed' : (m === 'fullscreen_nobar' ? 'Fullscreen no bar' : 'Fullscreen');
}

async function applyWindowModeLive(mode) {
  const normalized = normalizeWindowMode(mode);
  try {
    const apiBridge = window.pywebview && window.pywebview.api;
    if (apiBridge && typeof apiBridge.set_window_mode === 'function') {
      await apiBridge.set_window_mode(normalized);
      return true;
    }
    if (apiBridge && typeof apiBridge.set_fullscreen === 'function') {
      await apiBridge.set_fullscreen(normalized === 'fullscreen');
      return true;
    }
  } catch (e) { /* setting still applies next launch */ }
  return false;
}

function closeSettings() {
  $('#settings-modal').classList.add('hidden');
}

async function saveSettings(ev) {
  ev.preventDefault();
  const form = $('#settings-form');
  const f = form.elements;
  const status = $('#settings-status');
  const tracker = f.tracker.value === 'volanta' ? 'volanta' : 'elevatex';
  const volantaUsername = f.volanta_username.value.trim().replace(/^@+/, '');
  if (tracker === 'volanta' && !volantaUsername && form.dataset.envVolanta !== '1') {
    status.textContent = 'Enter your Volanta username to use Volanta tracking.';
    status.classList.add('error');
    f.volanta_username.focus();
    return;
  }
  const welcomeMode = ['video', 'photo', 'custom'].includes(String(f.welcome_background?.value || ''))
    ? f.welcome_background.value : 'video';
  if (welcomeMode === 'custom' && homeBgDraft === null && !homeBgExisting) {
    status.textContent = 'Choose a custom background image first (or pick Video / Photo).';
    status.classList.add('error');
    return;
  }
  const prevWelcomeMode = ['video', 'photo', 'custom'].includes(String(state.meta?.welcome_background || ''))
    ? state.meta.welcome_background : 'video';
  const bgChanged = welcomeMode !== prevWelcomeMode || homeBgDraft !== null;
  const payload = {
    tracker,
    elevatex_user_id: f.elevatex_user_id.value.trim(),
    volanta_username: volantaUsername,
    discord_rpc: f.discord_rpc ? f.discord_rpc.checked : undefined,
    app_close_behavior: f.app_close_behavior ? f.app_close_behavior.value : 'exit',
    window_mode: normalizeWindowMode(f.window_mode ? f.window_mode.value : 'fullscreen'),
    welcome_background: welcomeMode,
  };
  if (homeBgDraft !== null) payload.welcome_bg = homeBgDraft;
  status.textContent = 'Saving...';
  status.classList.remove('error');
  // Selecting Photo / Custom closes the video right away - never keep it running while
  // the new background is being saved and the page reloads.
  if (welcomeMode !== 'video') closeHeroVideo({ remove: true });
  try {
    await api('/api/settings', { method: 'PATCH', body: JSON.stringify(payload) });
  } catch (e) {
    status.textContent = e.message;
    status.classList.add('error');
    toast(e.message);
    return;
  }
  try {
    await refreshMeta();
    await refreshSettingsCache();
    await applyWindowModeLive(normalizeWindowMode(payload.window_mode));
  } catch (e) {
    toast(e.message);
  }
  closeSettings();
  toast('Settings saved', 'ok');
  if (bgChanged) {
    // Reload so the hero applies exactly ONE background source cleanly (no stacking).
    setTimeout(() => window.location.reload(), 250);
    return;
  }
  await loadFlights({ force: true });
}

async function clearSavedSecret(key) {
  try {
    await api('/api/settings', { method: 'PATCH', body: JSON.stringify({ [key]: '' }) });
    await refreshMeta();
    await refreshSettingsCache();
    toast('Saved key cleared', 'ok');
    await openSettings();
  } catch (e) {
    toast(e.message);
  }
}

/* ---------- pilot auth (Supabase profiles) ---------- */

function setAuthStatus(text, isError = false, isOk = false) {
  const el = $('#auth-status');
  if (!el) return;
  el.textContent = text || '';
  el.classList.toggle('error', !!isError);
  el.classList.toggle('ok', !!isOk);
  const resend = $('#auth-resend');
  if (resend) resend.classList.toggle('hidden', !/confirm|verif/i.test(String(text || '')));
}

/* ---------- pilot profile modal: SWISS identity card (photo, full name, age, SimBrief ID) ---------- */

let profilePhotoDraft = null; // null = unchanged, string = new data URL, '' = photo removed
let profileSignatureDraft = null; // null = unchanged, string = new data URL, '' = signature cleared
let profileSignPad = null;
let profileCardFlipped = false; // identity card front/back state

function initialsFromName(name) {
  const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return 'P';
  const first = parts[0][0] || '';
  const last = parts.length > 1 ? parts[parts.length - 1][0] : '';
  return `${first}${last}`.toUpperCase() || 'P';
}

function profileAge(dob) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dob || '').trim());
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  const day = Number(m[3]);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const birth = new Date(year, month - 1, day);
  if (Number.isNaN(birth.getTime()) || birth > today) return null;
  let age = today.getFullYear() - year;
  if (today.getMonth() < month - 1 || (today.getMonth() === month - 1 && today.getDate() < day)) age -= 1;
  return age >= 0 && age <= 130 ? age : null;
}

const PROFILE_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function profileDobLabel(dob) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dob || '').trim());
  if (!m) return '';
  const month = PROFILE_MONTHS[Number(m[2]) - 1] || m[2];
  return `${String(Number(m[3])).padStart(2, '0')} ${month} ${m[1]}`;
}

function currentProfile() {
  const meta = state.meta || {};
  const p = meta.profile || {};
  const user = meta.auth?.configured && meta.auth?.authenticated ? meta.auth.user : null;
  const display = String(p.display_name || user?.display_name || meta.pilot_name || 'Pilot').trim() || 'Pilot';
  return {
    signed_in: Boolean(p.signed_in ?? user),
    id: p.id || user?.id || '',
    email: p.email || user?.email || '',
    display_name: display,
    full_name: String(p.full_name || user?.full_name || display).trim(),
    date_of_birth: p.date_of_birth || user?.date_of_birth || '',
    simbrief_user: p.simbrief_user || user?.simbrief_user || '',
    photo: p.photo || '',
    signature: p.signature || '',
    home_bases: p.home_bases || meta.home_bases || ['LSZH', 'LSGG'],
  };
}

function idCardDigits(p) {
  return String(p.id || '').replace(/[^a-zA-Z0-9]/g, '').slice(0, 8).toUpperCase() || 'LOCAL';
}

function idCardValidThru() {
  const now = new Date();
  const year = now.getFullYear() + 2;
  return `${String(now.getMonth() + 1).padStart(2, '0')}/${String(year).slice(-2)}`;
}

// Machine-readable-zone style name: SURNAME<<GIVEN<NAMES, A-Z and '<' only.
function mrzName(fullName) {
  const parts = String(fullName || '')
    .normalize('NFD').replace(/[\u0300-\u036f]/g, '')
    .toUpperCase().replace(/[^A-Z ]/g, ' ').trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return 'PILOT';
  if (parts.length === 1) return parts[0];
  return `${parts[parts.length - 1]}<<${parts.slice(0, -1).join('<')}`;
}

function mrzPad(text, length = 44) {
  const clean = String(text || '').toUpperCase().replace(/[^A-Z0-9<]/g, '<');
  return (clean + '<'.repeat(length)).slice(0, length);
}

function safeProfileAsset(value) {
  const s = String(value || '').trim();
  return /^data:image\/(?:png|jpeg|jpg|webp);base64,/i.test(s) ? s : '';
}

function profileCardHtml() {
  const p = currentProfile();
  const photo = profilePhotoDraft != null ? profilePhotoDraft : p.photo;
  const signature = safeProfileAsset(profileSignatureDraft != null ? profileSignatureDraft : p.signature);
  const name = p.full_name || p.display_name || 'Pilot';
  const age = profileAge(p.date_of_birth);
  const dobLabel = profileDobLabel(p.date_of_birth);
  const homeBases = (p.home_bases || []).join(' / ') || 'LSZH / LSGG';
  const digits = idCardDigits(p);
  const cardNo = `CH-${digits}`;
  const validThru = idCardValidThru();
  const simbrief = p.simbrief_user || '';
  const dobDigits = (p.date_of_birth || '').replace(/-/g, '').slice(2);
  const mrzLine1 = mrzPad(`IDCHEDISPATCH<<${mrzName(name)}`);
  const mrzLine2 = mrzPad(`${digits}<${simbrief ? `SIM${simbrief}` : ''}<<CH${dobDigits || ''}<<${validThru.replace('/', '')}`);
  // Long names step down in size (and clamp to two lines) so they never collide with the data grid.
  const nameClass = name.length > 34 ? ' is-xlong' : name.length > 21 ? ' is-long' : '';
  return `
    <section class="id-card${profileCardFlipped ? ' flipped' : ''}" id="id-card" aria-label="SWISS pilot identity card" title="Click to flip the card">
      <div class="id-card-inner">
        <div class="id-face id-front">
          <svg class="idf-deco" viewBox="0 0 520 330" preserveAspectRatio="none" aria-hidden="true">
            <path d="M226 -8 L548 -8 L548 204 C 432 170, 322 96, 226 -8 Z" fill="#E60005"/>
            <path d="M312 -8 L548 -8 L548 128 C 472 102, 386 56, 312 -8 Z" fill="#990000" opacity="0.5"/>
          </svg>
          <header class="idf-head">
            <img class="idf-logo" src="/static/swiss-logo-official.svg" alt="SWISS" />
            <div class="idf-head-right">
              <span class="idf-doc">Crew identification card</span>
              <span class="idf-doc-sub">Swiss International Air Lines Ltd</span>
            </div>
          </header>
          <div class="idf-body">
            <figure class="idf-photo${photo ? '' : ' is-empty'}">
              ${photo ? `<img src="${esc(photo)}" alt="Pilot photo" />` : `<span class="idf-photo-initials" aria-hidden="true">${esc(initialsFromName(name))}</span>`}
              <span class="idf-holo" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z" fill="#fff" fill-opacity="0.85"/></svg></span>
            </figure>
            <div class="idf-info">
              <span class="idf-role">Pilot · Flight Dispatch</span>
              <strong class="idf-name${nameClass}" title="${esc(name)}">${esc(name)}</strong>
              <dl class="idf-facts">
                <div><dt>Date of birth</dt><dd class="mono">${dobLabel ? esc(dobLabel.toUpperCase()) : 'N/A'}</dd></div>
                <div><dt>Age</dt><dd>${age != null ? `${age} years` : 'N/A'}</dd></div>
                <div><dt>Pilot ID · SimBrief</dt><dd class="mono">${simbrief ? esc(simbrief) : 'Not set'}</dd></div>
                <div><dt>Home base</dt><dd>${esc(homeBases)}</dd></div>
              </dl>
            </div>
          </div>
          <footer class="idf-foot">
            <span class="idf-barcode" aria-hidden="true"></span>
            <span class="idf-cardno mono">${esc(cardNo)}</span>
            <span class="idf-valid">Valid thru <b class="mono">${esc(validThru)}</b></span>
          </footer>
          <div class="idf-mrz" aria-hidden="true"><span>${esc(mrzLine1)}</span><span>${esc(mrzLine2)}</span></div>
        </div>
        <div class="id-face id-back" aria-hidden="true">
          <div class="idb-top"><span>SWISS Dispatch · Crew ID</span><span class="mono">${esc(cardNo)}</span></div>
          <div class="idb-mag"></div>
          <div class="idb-body">
            <div class="idb-sign-row">
              <div class="idb-sign">
                ${signature ? `<img class="idb-sign-img" src="${esc(signature)}" alt="Pilot signature" />` : `<span class="idb-sign-name mono">${esc(simbrief || 'N/A')}</span>`}
                <span class="idb-sign-label">Pilot ID / signature</span>
              </div>
              <div class="idb-holo"><svg viewBox="0 0 24 24"><path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z" fill="#fff" fill-opacity="0.9"/></svg></div>
            </div>
            <div class="idb-fine">
              <p>This card is the property of Swiss International Air Lines Ltd. and must be surrendered on request.</p>
              <p>Issued by SWISS Dispatch · Operations Control · Zurich (LSZH) / Geneva (LSGG)</p>
              <p>Pilot ID (SimBrief) <b class="mono">${simbrief ? esc(simbrief) : 'N/A'}</b> · Home base <b>${esc(homeBases)}</b> · Valid thru <b class="mono">${esc(validThru)}</b></p>
              <p><b>For flight simulation use only</b> — not valid for real-world travel or identification.</p>
            </div>
            <div class="idb-code-row">
              <span class="idb-barcode" aria-hidden="true"></span>
              <span class="idb-code mono">${esc(mrzLine2.slice(0, 22))}</span>
            </div>
          </div>
        </div>
      </div>
    </section>
    <div class="id-card-tools">
      <span class="muted small">SWISS pilot identity card · click the card to flip</span>
      <button type="button" class="btn tiny ghost" data-card-flip aria-pressed="${profileCardFlipped ? 'true' : 'false'}">${profileCardFlipped ? 'Show front' : 'Flip card'}</button>
    </div>`;
}

function refreshProfileCard() {
  const slot = $('#profile-card-slot');
  if (slot) slot.innerHTML = profileCardHtml();
  const p = currentProfile();
  const photo = profilePhotoDraft != null ? profilePhotoDraft : p.photo;
  const removeBtn = $('#profile-photo-remove');
  if (removeBtn) removeBtn.disabled = !photo;
}

function renderProfileModal() {
  const wrap = $('#profile-body');
  if (!wrap) return;
  const p = currentProfile();
  const photo = profilePhotoDraft != null ? profilePhotoDraft : p.photo;
  const today = new Date().toISOString().slice(0, 10);
  wrap.innerHTML = `
    <header class="release-head profile-head">
      <div>
        <span class="page-eyebrow">SWISS Dispatch · Pilot profile</span>
        <h2 id="profile-title">My profile</h2>
      </div>
      <button type="button" class="btn ghost icon-btn" data-close-profile aria-label="Close profile">✕</button>
    </header>
    <div class="profile-scroll">
      <div id="profile-card-slot">${profileCardHtml()}</div>
      <form id="profile-form" class="profile-form" autocomplete="off">
        <div class="profile-photo-row">
          <label class="btn small ghost profile-upload-btn">Upload photo
            <input type="file" id="profile-photo-input" accept="image/png,image/jpeg,image/webp" hidden />
          </label>
          <button type="button" class="btn small ghost" id="profile-photo-remove"${photo ? '' : ' disabled'}>Remove photo</button>
          <span class="muted small">JPG, PNG or WebP — resized automatically and kept on this device.</span>
        </div>
        <div class="profile-sign-wrap">
          <div class="profile-sign-head">
            <strong>ID card signature</strong>
            <span class="muted small">Sign for the back of your pilot ID card - draw with mouse, pen or finger, then Save profile.</span>
          </div>
          <div class="profile-sign-pad">
            <canvas id="profile-sign-canvas" width="640" height="150"></canvas>
            <span class="profile-sign-ph" id="profile-sign-ph">Sign here</span>
          </div>
          <div class="profile-sign-tools">
            <button type="button" class="btn tiny ghost" id="profile-sign-clear">Clear signature</button>
            <span class="muted small" id="profile-sign-status"></span>
          </div>
        </div>
        <div class="profile-grid">
          <label>Full name
            <input name="full_name" type="text" maxlength="80" autocomplete="name" spellcheck="false" placeholder="e.g. Alex Muster" value="${esc(p.full_name || '')}" required />
          </label>
          <label>Date of birth
            <input name="date_of_birth" type="date" autocomplete="bday" max="${today}" value="${esc(p.date_of_birth || '')}" required />
          </label>
          <label>SimBrief Pilot ID
            <input name="simbrief_user" type="text" inputmode="numeric" maxlength="15" autocomplete="off" spellcheck="false" placeholder="e.g. 123456" value="${esc(p.simbrief_user || '')}" />
          </label>
        </div>
        <div class="profile-account">
          ${p.signed_in
            ? `<span class="muted small">Signed in as <b>${esc(p.email || p.display_name)}</b> · shared pilot profile</span>`
            : '<span class="muted small">Local profile on this device (not signed in to a shared pilot account).</span>'}
        </div>
        <div id="profile-status" class="release-status small" aria-live="polite"></div>
        <footer class="modal-actions profile-actions">
          ${p.signed_in ? '<button type="button" class="btn ghost danger" id="profile-signout">Sign out</button>' : ''}
          <span class="profile-actions-spacer"></span>
          <button type="button" class="btn ghost" id="profile-settings-open">Settings &amp; API keys</button>
          <button type="submit" class="btn primary" id="profile-save">Save profile</button>
        </footer>
      </form>
    </div>`;
  profileSignPadInit();
}

/* Drawn pilot signature for the crew ID card (separate from the flight-release pad). */
function profileSignDrawImage(dataUrl) {
  const pad = profileSignPad;
  if (!pad || !dataUrl) return;
  const img = new Image();
  img.onload = () => {
    if (profileSignPad !== pad) return;
    const c = pad.canvas, ctx = pad.ctx;
    ctx.clearRect(0, 0, c.width, c.height);
    const maxW = c.width * 0.9, maxH = c.height * 0.82;
    const scale = Math.min(maxW / img.width, maxH / img.height, 1);
    const w = Math.max(1, img.width * scale), h = Math.max(1, img.height * scale);
    ctx.drawImage(img, (c.width - w) / 2, (c.height - h) / 2, w, h);
    pad.hasInk = true;
    $('#profile-sign-ph')?.classList.add('hidden');
  };
  img.src = dataUrl;
}

function profileSignPadInit() {
  const canvas = $('#profile-sign-canvas');
  if (!canvas) { profileSignPad = null; return; }
  const ctx = canvas.getContext('2d');
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.strokeStyle = '#111111';
  ctx.fillStyle = '#111111';
  ctx.lineWidth = 2.6;
  profileSignPad = { canvas, ctx, hasInk: false, drawing: false, lastX: 0, lastY: 0 };
  const pos = (ev) => {
    const rect = canvas.getBoundingClientRect();
    return [
      (ev.clientX - rect.left) * (canvas.width / Math.max(1, rect.width)),
      (ev.clientY - rect.top) * (canvas.height / Math.max(1, rect.height)),
    ];
  };
  const setDraft = (url) => {
    profileSignatureDraft = url;
    refreshProfileCard();
    const st = $('#profile-sign-status');
    if (st) st.textContent = 'Signature updated - click Save profile to keep it.';
  };
  canvas.addEventListener('pointerdown', (ev) => {
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    ev.preventDefault();
    profileSignPad.drawing = true;
    [profileSignPad.lastX, profileSignPad.lastY] = pos(ev);
    ctx.beginPath();
    ctx.arc(profileSignPad.lastX, profileSignPad.lastY, ctx.lineWidth / 2, 0, Math.PI * 2);
    ctx.fill();
    try { canvas.setPointerCapture(ev.pointerId); } catch { /* not capturable */ }
    profileSignPad.hasInk = true;
    $('#profile-sign-ph')?.classList.add('hidden');
  });
  canvas.addEventListener('pointermove', (ev) => {
    if (!profileSignPad?.drawing) return;
    ev.preventDefault();
    const [x, y] = pos(ev);
    ctx.beginPath();
    ctx.moveTo(profileSignPad.lastX, profileSignPad.lastY);
    ctx.lineTo(x, y);
    ctx.stroke();
    profileSignPad.lastX = x;
    profileSignPad.lastY = y;
  });
  const endStroke = (ev) => {
    if (!profileSignPad?.drawing) return;
    profileSignPad.drawing = false;
    try { canvas.releasePointerCapture(ev.pointerId); } catch { /* not captured */ }
    if (profileSignPad.hasInk) setDraft(canvas.toDataURL('image/png'));
  };
  canvas.addEventListener('pointerup', endStroke);
  canvas.addEventListener('pointercancel', endStroke);
  const existing = safeProfileAsset(profileSignatureDraft != null ? profileSignatureDraft : (currentProfile().signature || ''));
  if (existing) profileSignDrawImage(existing);
}

function closeProfile() {
  $('#profile-modal')?.classList.add('hidden');
  profilePhotoDraft = null;
  profileSignatureDraft = null;
  profileSignPad = null;
}

async function openProfile() {
  profilePhotoDraft = null;
  profileSignatureDraft = null;
  profileCardFlipped = false;
  renderProfileModal();
  $('#profile-modal')?.classList.remove('hidden');
  try {
    await refreshMeta();
    // Update the card (never the form the pilot may already be typing in).
    if (!$('#profile-modal')?.classList.contains('hidden')) refreshProfileCard();
    applyMetaToChrome();
  } catch (e) { /* keep the already-rendered profile */ }
  // Focus the first field without scrolling the identity card out of view.
  setTimeout(() => $('#profile-form [name="full_name"]')?.focus({ preventScroll: true }), 40);
}

// Reads an image file, downscales it to a small square-ish JPEG data URL for the ID card.
function readProfilePhoto(file) {
  return new Promise((resolve, reject) => {
    if (!file) { reject(new Error('No file selected.')); return; }
    if (!/^image\/(png|jpeg|webp)$/.test(file.type)) { reject(new Error('Choose a JPG, PNG or WebP image.')); return; }
    if (file.size > 12 * 1024 * 1024) { reject(new Error('That image is too large (maximum 12 MB).')); return; }
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      try {
        const maxSide = 480;
        const scale = Math.min(1, maxSide / Math.max(img.naturalWidth || 1, img.naturalHeight || 1));
        const w = Math.max(1, Math.round((img.naturalWidth || 1) * scale));
        const h = Math.max(1, Math.round((img.naturalHeight || 1) * scale));
        const canvas = document.createElement('canvas');
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        const dataUrl = canvas.toDataURL('image/jpeg', 0.84);
        URL.revokeObjectURL(url);
        resolve(dataUrl);
      } catch (err) {
        URL.revokeObjectURL(url);
        reject(err);
      }
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('Could not read that image.')); };
    img.src = url;
  });
}

async function saveProfileForm(ev) {
  ev.preventDefault();
  const form = ev.target?.elements ? ev.target : $('#profile-form');
  if (!form?.elements) return;
  const status = $('#profile-status');
  const fullName = String(form.elements.full_name.value || '').replace(/\s+/g, ' ').trim();
  const dob = String(form.elements.date_of_birth.value || '').trim();
  const simbrief = String(form.elements.simbrief_user.value || '').trim();
  const todayIso = new Date().toISOString().slice(0, 10);
  const fail = (msg, el) => {
    if (status) {
      status.classList.remove('ok');
      status.classList.add('error');
      status.textContent = msg;
    }
    el?.focus();
  };
  if (fullName.length < 2) { fail('Please enter your full name.', form.elements.full_name); return; }
  if (!dob) { fail('Please enter your date of birth.', form.elements.date_of_birth); return; }
  if (dob > todayIso) { fail('Date of birth cannot be in the future.', form.elements.date_of_birth); return; }
  if (simbrief && !/^\d{1,15}$/.test(simbrief)) { fail('SimBrief Pilot ID must be numeric (e.g. 123456).', form.elements.simbrief_user); return; }
  const payload = { full_name: fullName, date_of_birth: dob, simbrief_user: simbrief };
  if (profilePhotoDraft != null) payload.photo = profilePhotoDraft;
  if (profileSignatureDraft != null) payload.signature = profileSignatureDraft;
  const btn = $('#profile-save');
  if (btn) btn.disabled = true;
  if (status) {
    status.classList.remove('error', 'ok');
    status.textContent = 'Saving profile…';
  }
  try {
    const res = await api('/api/auth/profile', { method: 'PATCH', body: JSON.stringify(payload) });
    profilePhotoDraft = null;
    profileSignatureDraft = null;
    if (res.profile) state.meta = { ...(state.meta || {}), profile: res.profile };
    applyMetaToChrome();
    renderProfileModal();
    const savedStatus = $('#profile-status');
    if (savedStatus) {
      savedStatus.classList.remove('error');
      savedStatus.classList.add('ok');
      savedStatus.textContent = 'Profile saved.';
    }
    toast('Pilot profile saved', 'ok');
    try {
      await refreshMeta();
      await refreshSettingsCache?.();
    } catch (e) { /* non-fatal: local profile is already saved */ }
    if (!$('#profile-modal')?.classList.contains('hidden')) refreshProfileCard();
    applyMetaToChrome();
    loadFlights({ force: true }).catch(() => {});
  } catch (e) {
    if (status) {
      status.classList.remove('ok');
      status.classList.add('error');
      status.textContent = e.message;
    }
  } finally {
    if ($('#profile-save')) $('#profile-save').disabled = false;
  }
}

function setAuthMode(mode) {
  state.authMode = mode === 'signup' ? 'signup' : 'login';
  $$('.auth-tab').forEach((btn) => btn.classList.toggle('active', btn.dataset.authMode === state.authMode));
  const signup = state.authMode === 'signup';
  $('#auth-title').textContent = signup ? 'Create your pilot profile' : 'Sign in to Dispatch';
  $('#auth-sub').textContent = signup
    ? 'Register with your full name, date of birth, email and password to join the shared SWISS / Edelweiss / Helvetic / Chair fleet.'
    : 'Sign in with your pilot email and password to fly on the shared SWISS / Edelweiss / Helvetic / Chair fleet.';
  $('#auth-submit').textContent = signup ? 'Create profile' : 'Sign in';
  $('#auth-resend')?.classList.add('hidden');
  // Registration asks for full name + date of birth so the identity card is accurate.
  $('#auth-identity-fields')?.classList.toggle('hidden', !signup);
  const full = $('#auth-form [name="full_name"]');
  const dob = $('#auth-form [name="date_of_birth"]');
  if (full) full.required = signup;
  if (dob) {
    dob.required = signup;
    dob.max = new Date().toISOString().slice(0, 10);
  }
  const pass = $('#auth-form [name="password"]');
  if (pass) pass.autocomplete = signup ? 'new-password' : 'current-password';
  setAuthStatus('');
}

function showAuthScreen() {
  const screen = $('#auth-screen');
  if (!screen) return;
  screen.classList.remove('hidden');
  setAuthMode('login');
  setTimeout(() => $('#auth-form [name="email"]')?.focus(), 40);
}

async function enterAppAfterAuth() {
  $('#auth-screen')?.classList.add('hidden');
  setAuthStatus('');
  $('#auth-form')?.reset();
  await refreshMeta();
  applyMetaToChrome();
  populateStatic();
  refreshFleetSelects();
  await startAppData();
}

async function submitAuthForm(ev) {
  ev.preventDefault();
  if (state.authBusy) return;
  const form = ev.currentTarget;
  const fd = new FormData(form);
  const email = String(fd.get('email') || '').trim().toLowerCase();
  const password = String(fd.get('password') || '');
  const fullName = String(fd.get('full_name') || '').replace(/\s+/g, ' ').trim();
  const dateOfBirth = String(fd.get('date_of_birth') || '').trim();
  const todayIso = new Date().toISOString().slice(0, 10);
  if (state.authMode === 'signup') {
    if (fullName.length < 2) {
      setAuthStatus('Please enter your full name.', true);
      form.elements.full_name?.focus();
      return;
    }
    if (!dateOfBirth) {
      setAuthStatus('Please enter your date of birth.', true);
      form.elements.date_of_birth?.focus();
      return;
    }
    if (dateOfBirth > todayIso) {
      setAuthStatus('Date of birth cannot be in the future.', true);
      form.elements.date_of_birth?.focus();
      return;
    }
  }
  state.authBusy = true;
  const btn = $('#auth-submit');
  if (btn) btn.disabled = true;
  setAuthStatus(state.authMode === 'signup' ? 'Creating your pilot profile…' : 'Signing in…');
  try {
    if (state.authMode === 'signup') {
      const res = await api('/api/auth/signup', {
        method: 'POST',
        body: JSON.stringify({ email, password, full_name: fullName, date_of_birth: dateOfBirth }),
      });
      if (res.needs_confirmation) {
        setAuthMode('login');
        form.elements.email.value = email;
        setAuthStatus(res.message || 'Account created — check your email to confirm, then sign in.', false, true);
        return;
      }
    } else {
      await api('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email, password }),
      });
    }
    setAuthStatus('Loading your fleet…', false, true);
    await enterAppAfterAuth();
    const name = state.meta?.auth?.user?.display_name || state.meta?.pilot_name || 'pilot';
    toast(`Signed in as ${name}`, 'ok');
  } catch (e) {
    setAuthStatus(e.message, true);
  } finally {
    state.authBusy = false;
    if (btn) btn.disabled = false;
  }
}

async function signOutPilot() {
  try {
    await api('/api/auth/logout', { method: 'POST' });
  } catch (e) {
    toast(e.message);
    return;
  }
  closeSettings();
  closeProfile();
  closeAirframeProfile();
  closeAircraftSchedule();
  closeReleaseModal();
  closeRegisterModal();
  state.appStarted = false;
  state.flights = [];
  state.selectedId = null;
  try {
    await refreshMeta();
  } catch (e) {
    toast(e.message);
  }
  applyMetaToChrome();
  populateStatic();
  refreshFleetSelects();
  renderFleet();
  renderHome();
  renderChain();
  renderWatch();
  showAuthScreen();
  toast('Signed out', 'ok');
}

/* ---------- What's New popup (shown once after each update) ---------- */

const WHATS_NEW_SEEN_KEY = 'swissDispatch.whatsNewSeen';
let WHATS_NEW_SHOWN = false;
let WHATS_NEW_PAYLOAD = null;

function whatsNewSeenVersion() {
  try { return localStorage.getItem(WHATS_NEW_SEEN_KEY) || ''; } catch { return ''; }
}

function markWhatsNewSeen(version) {
  try { localStorage.setItem(WHATS_NEW_SEEN_KEY, String(version || '')); } catch { /* ignore */ }
}

function hideWhatsNew() {
  const modal = $('#whats-new-modal');
  if (modal) modal.classList.add('hidden');
  if (WHATS_NEW_PAYLOAD?.version) markWhatsNewSeen(WHATS_NEW_PAYLOAD.version);
}

function renderWhatsNew(payload) {
  const entries = (payload?.entries || []).slice().reverse(); // newest first
  if (!entries.length) return false;
  const current = payload?.version || '';
  const seen = whatsNewSeenVersion();
  const titleEl = $('#whats-new-title');
  const msgEl = $('#whats-new-message');
  const listEl = $('#whats-new-list');
  const verEl = $('#whats-new-version');
  if (verEl) verEl.textContent = current ? `v${current}` : '';
  if (titleEl) titleEl.textContent = 'Thanks for updating!';
  if (msgEl) {
    msgEl.textContent = entries.length === 1
      ? (entries[0].message || 'A new version of SWISS Dispatch has been installed.')
      : `Here's everything new since ${seen ? `v${seen}` : 'your last version'}.`;
  }
  const kindLabel = { new: 'New', improved: 'Improved', fixed: 'Fixed' };
  const html = entries.map((entry) => {
    const items = (entry.highlights || []).map((h) => {
      const kind = String(h.kind || 'new').toLowerCase();
      return `<li class="whats-new-item"><span class="whats-new-kind kind-${esc(kind)}">${esc(kindLabel[kind] || 'New')}</span><span class="whats-new-text">${esc(h.text)}</span></li>`;
    }).join('');
    const head = `<div class="whats-new-entry-head"><strong>${esc(entry.title || 'Release notes')}</strong><span class="mono">v${esc(entry.version || '')}</span></div>`;
    return `<div class="whats-new-entry">${head}<ul class="whats-new-items">${items}</ul></div>`;
  }).join('');
  if (listEl) listEl.innerHTML = html;
  const modal = $('#whats-new-modal');
  if (modal) modal.classList.remove('hidden');
  WHATS_NEW_SHOWN = true;
  return true;
}

async function maybeShowWhatsNew() {
  if (WHATS_NEW_SHOWN) return;
  const seen = whatsNewSeenVersion();
  let payload = null;
  try {
    payload = await api(`/api/whats-new${seen ? `?since=${encodeURIComponent(seen)}` : ''}`);
  } catch { return; }
  const current = String(payload?.version || state.meta?.version || '');
  if (!current) return;
  if (seen === current) return; // already shown for this version
  WHATS_NEW_PAYLOAD = payload;
  if (!(payload?.entries || []).length) { markWhatsNewSeen(current); return; }
  renderWhatsNew(payload);
}

async function startAppData() {
  if (state.appStarted) return;
  state.appStarted = true;
  const hashTab = (window.location.hash || '').replace('#', '').toLowerCase();
  state.activeTab = TAB_IDS.includes(hashTab) ? hashTab : 'home';
  setTab(state.activeTab, { push: false });
  if (!state.homeRevealInit) {
    state.homeRevealInit = true;
    initHomeReveal();
  }
  await Promise.all([refreshSettingsCache(), loadFlights({ force: true }), loadMetar()]);
  refreshUpdateStatus().catch(() => {});
  maybeShowWhatsNew().catch(() => {});
}

/* ---------- wiring ---------- */

function bindEvents() {
  bindHoldCancelButtons();
  $('#whats-new-ok')?.addEventListener('click', hideWhatsNew);
  $('#whats-new-modal')?.addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) hideWhatsNew();
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !$('#whats-new-modal')?.classList.contains('hidden')) hideWhatsNew();
  });
  $$('.nav-tab').forEach((btn) => {
    btn.addEventListener('click', () => setTab(btn.dataset.tab));
  });
  $$('[data-goto]').forEach((btn) => {
    btn.addEventListener('click', () => setTab(btn.dataset.goto));
  });
  $$('[data-hero-period]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const period = btn.dataset.heroPeriod;
      if (!['today', 'week', 'month'].includes(period)) return;
      state.heroStatsPeriod = period;
      state.heroCycleIndex = 1; // jump straight back to this period's stats panel
      renderHeroStats((state.flights || []).map(withEffectiveStatus));
      if (state.heroCycleTimer) {
        clearInterval(state.heroCycleTimer);
        state.heroCycleTimer = setInterval(cycleDesktopHero, 4200);
      }
    });
  });

  $('#auto-complete-keep')?.addEventListener('click', () => {
    const modal = $('#auto-complete-modal');
    if (!modal) return;
    dismissAutoComplete(modal.dataset.flightId || '');
    modal.classList.add('hidden');
  });
  $('#auto-complete-confirm')?.addEventListener('click', async (ev) => {
    const modal = $('#auto-complete-modal');
    const fid = Number(modal?.dataset.flightId || 0);
    if (!fid) return;
    const btn = ev.currentTarget;
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      await api(`/api/flights/${fid}/complete`, { method: 'POST' });
      modal.classList.add('hidden');
      await loadFlights();
      toast('Flight completed', 'ok');
    } catch (e) {
      toast(e.message || 'Could not complete the flight', 'error');
    } finally {
      btn.disabled = false;
    }
  });
  $('#home-schedule-board').addEventListener('click', (ev) => {
    const row = ev.target.closest('[data-open-flight]');
    if (row) openFlightInRotation(row.dataset.openFlight);
  });
  $('#zrh-live-board')?.addEventListener('click', (ev) => {
    const tab = ev.target.closest('[data-zrh-view]');
    if (tab) {
      state.zrhBoardView = tab.dataset.zrhView === 'arrivals' ? 'arrivals' : 'departures';
      saveZrhPrefs();
      renderZrhBoard();
    }
  });
  $('#zrh-carrier-filters')?.addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-zrh-carrier]');
    if (!btn) return;
    state.zrhBoardCarrier = ['all', 'LX', 'WK', '2L', 'CS'].includes(btn.dataset.zrhCarrier) ? btn.dataset.zrhCarrier : 'all';
    saveZrhPrefs();
    renderZrhBoard();
  });
  $('#zrh-flight-search')?.addEventListener('input', (ev) => {
    state.zrhBoardQuery = String(ev.target.value || '');
    saveZrhPrefs();
    renderZrhBoard();
  });
  $('#zrh-time-filter')?.addEventListener('change', (ev) => {
    state.zrhBoardTimeFilter = ['all', 'now', 'time'].includes(ev.target.value) ? ev.target.value : 'all';
    saveZrhPrefs();
    renderZrhBoard();
  });
  const onZrhTime = (ev) => {
    state.zrhBoardTimeValue = String(ev.target.value || '');
    saveZrhPrefs();
    if (state.zrhBoardTimeFilter === 'time') renderZrhBoard();
  };
  $('#zrh-time-input')?.addEventListener('input', onZrhTime);
  $('#zrh-time-input')?.addEventListener('change', onZrhTime);
  $('#news-page')?.addEventListener('click', (ev) => {
    const tab = ev.target.closest('[data-news-airline]');
    if (tab) {
      state.newsAirline = NEWS_AIRLINES.some((a) => a.key === tab.dataset.newsAirline) ? tab.dataset.newsAirline : 'swiss';
      renderNewsPage();
      return;
    }
    const card = ev.target.closest('[data-news-index]');
    if (card) {
      const item = newsItems()[Number(card.dataset.newsIndex)];
      if (item) openNewsArticle(item);
    }
  });
  $('#hw-city-tabs')?.addEventListener('click', (ev) => {
    const tab = ev.target.closest('[data-hw-city]');
    if (!tab) return;
    state.homeWeatherIndex = Number(tab.dataset.hwCity) || 0;
    state.homeWeatherMode = 'now';
    state.homeWeatherTimerKey = '';
    renderHomeWeather();
  });
  $('#home-news-slider')?.addEventListener('click', (ev) => {
    const dot = ev.target.closest('[data-home-news-dot]');
    if (dot) {
      selectHomeNews(Number(dot.dataset.homeNewsDot));
      return;
    }
    const slide = ev.target.closest('[data-home-news]');
    if (!slide) return;
    const idx = Number(slide.dataset.newsIndex);
    const item = newsItems()[idx];
    setTab('news');
    state.newsAirline = item ? (item.source || '').toLowerCase() : state.newsAirline;
    if (!NEWS_AIRLINES.some((a) => a.key === state.newsAirline)) state.newsAirline = 'swiss';
    renderNewsPage();
    if (item) openNewsArticle(item);
  });
  $('#news-article-close')?.addEventListener('click', closeNewsArticle);
  $('#news-article-done')?.addEventListener('click', closeNewsArticle);
  $('#news-article-modal')?.addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) closeNewsArticle();
  });

  $('#f-airline')?.addEventListener('change', () => {
    const fnEl = $('#f-flight-number');
    if (fnEl) {
      const raw = String(fnEl.value || '').trim().toUpperCase();
      if (/^(?:SWR|EDW|OAW|CSW|LX|WK|2L|CS)?\d+$/.test(raw)) fnEl.value = normalizeFlightNumberForAirline(raw);
    }
    refreshFleetSelects();
    updateCallsignPlaceholder();
    updateTypeField();
    scheduleFilingAssist();
  });
  $('#f-flight-number')?.addEventListener('input', scheduleGateSuggestion);
  $('#f-flight-number')?.addEventListener('blur', () => {
    const fnEl = $('#f-flight-number');
    if (fnEl) {
      const raw = String(fnEl.value || '').trim().toUpperCase();
      if (raw) fnEl.value = normalizeFlightNumberForAirline(raw);
    }
    updateCallsignPlaceholder();
    scheduleFilingAssist();
  });
  $('#f-origin')?.addEventListener('change', () => { state.gateSuggestionKey = ''; scheduleFilingAssist(); });
  $('#f-origin-search')?.addEventListener('change', () => { state.gateSuggestionKey = ''; scheduleFilingAssist(); });
  $('#f-dest')?.addEventListener('change', scheduleFilingAssist);
  $('#f-dest-search')?.addEventListener('change', scheduleFilingAssist);
  $('#f-date')?.addEventListener('change', () => { state.gateSuggestionKey = ''; scheduleFilingAssist(); });
  $('#gate-suggest-use')?.addEventListener('click', () => {
    const data = state.gateSuggestion;
    if (data && data.gate && $('#f-dep-gate')) $('#f-dep-gate').value = data.gate;
    closeGateSuggestion();
  });
  $('#gate-suggest-ignore')?.addEventListener('click', closeGateSuggestion);
  $('#gate-suggest-close')?.addEventListener('click', closeGateSuggestion);
  $('#autofill-suggest-use')?.addEventListener('click', () => {
    const data = state.autofillSuggestion;
    if (data) applyAutofillSuggestion(data);
  });
  $('#autofill-suggest-ignore')?.addEventListener('click', () => closeAutofillSuggestion(true));
  $('#autofill-suggest-close')?.addEventListener('click', () => closeAutofillSuggestion(true));
  $('#autofill-suggest-modal')?.addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) closeAutofillSuggestion(true);
  });
  $('#filing-error-ok')?.addEventListener('click', hideFilingError);
  $('#filing-error-close')?.addEventListener('click', hideFilingError);
  $('#filing-error-modal')?.addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) hideFilingError();
  });
  $('#early-turn-confirm')?.addEventListener('click', () => resolveEarlyTurnaround(true));
  $('#early-turn-cancel')?.addEventListener('click', () => resolveEarlyTurnaround(false));
  $('#early-turn-close')?.addEventListener('click', () => resolveEarlyTurnaround(false));
  $('#early-turn-modal')?.addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) resolveEarlyTurnaround(false);
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !$('#early-turn-modal')?.classList.contains('hidden')) resolveEarlyTurnaround(false);
  });
  $('#gate-suggest-modal')?.addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) closeGateSuggestion();
  });
  $('#home-schedule-board').addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter' && ev.key !== ' ') return;
    const row = ev.target.closest('[data-open-flight]');
    if (!row) return;
    ev.preventDefault();
    openFlightInRotation(row.dataset.openFlight);
  });

  $('#fleet-board').addEventListener('click', (ev) => {
    const schedule = ev.target.closest('[data-fleet-schedule]');
    if (schedule) {
      openAircraftSchedule(schedule.dataset.fleetSchedule);
      return;
    }
    const profile = ev.target.closest('[data-fleet-profile]');
    if (profile) {
      openAirframeProfile(profile.dataset.fleetProfile);
      return;
    }
    const rot = ev.target.closest('[data-fleet-rotation]');
    if (rot) {
      openFleetFlights(rot.dataset.fleetRotation);
      return;
    }
    const file = ev.target.closest('[data-fleet-file]');
    if (file) {
      openFleetFile(file.dataset.fleetFile);
      return;
    }
    const row = ev.target.closest('.fleet-row');
    if (row && !ev.target.closest('button')) openAirframeProfile(row.dataset.fleetReg);
  });
  $('#fleet-board').addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter' && ev.key !== ' ') return;
    if (ev.target.closest('button')) return;
    const row = ev.target.closest('.fleet-row');
    if (!row) return;
    ev.preventDefault();
    openAirframeProfile(row.dataset.fleetReg);
  });

  /* ---------- Maintenance tab: strips open the detail drawer ---------- */
  document.addEventListener('click', (ev) => {
    const pop = document.getElementById('maint-tip-pop');
    if (ev.target.closest && ev.target.closest('[data-close-maint-tip]')) { closeMaintTip(); return; }
    const trigger = ev.target.closest && ev.target.closest('[data-maint-tip]');
    if (trigger) {
      if (trigger.closest('#maint-tip-pop')) return;
      ev.preventDefault();
      openMaintTip(trigger.dataset.maintTip, trigger);
      return;
    }
    if (pop && !pop.classList.contains('hidden') && !(ev.target.closest && ev.target.closest('#maint-tip-pop'))) closeMaintTip();
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') closeMaintTip();
    if ((ev.key === 'Enter' || ev.key === ' ') && ev.target && ev.target.closest) {
      const trigger = ev.target.closest('[data-maint-tip]');
      if (trigger && !trigger.closest('#maint-tip-pop')) { ev.preventDefault(); openMaintTip(trigger.dataset.maintTip, trigger); }
    }
  });
  $('#maint-board')?.addEventListener('click', (ev) => {
    if (ev.target.closest('[data-maint-tip]')) return;
    const row = ev.target.closest('.maint-strip');
    if (!row) return;
    openMaintDrawer(row.dataset.maintReg);
  });
  $('#maint-board')?.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter' && ev.key !== ' ') return;
    if (ev.target.closest('[data-maint-tip]')) return;
    const row = ev.target.closest('.maint-strip');
    if (!row) return;
    ev.preventDefault();
    openMaintDrawer(row.dataset.maintReg);
  });
  $('#maint-drawer-close')?.addEventListener('click', closeMaintDrawer);
  $('#maint-drawer-backdrop')?.addEventListener('click', closeMaintDrawer);
  $('#maint-drawer')?.addEventListener('click', (ev) => {
    const schedule = ev.target.closest('[data-fleet-schedule]');
    if (schedule) {
      openAircraftSchedule(schedule.dataset.fleetSchedule);
      return;
    }
    const profile = ev.target.closest('[data-fleet-profile]');
    if (profile) {
      openAirframeProfile(profile.dataset.fleetProfile);
      return;
    }
    const hangarBtn = ev.target.closest('[data-maint-hangar-save]');
    if (hangarBtn) {
      const input = $('#maint-hangar-input');
      saveMaintHangar(hangarBtn.dataset.maintHangarSave, input ? input.value : '');
      return;
    }
    const btn = ev.target.closest('[data-maint-complete]');
    if (btn) maintCompleteCheck(btn);
  });
  $('#maint-drawer')?.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter') return;
    const target = ev.target;
    if (target && target.id === 'maint-hangar-input') {
      ev.preventDefault();
      if (MAINT_DRAWER_REG) saveMaintHangar(MAINT_DRAWER_REG, target.value);
    }
  });
  $('#maint-drawer')?.addEventListener('change', (ev) => {
    const sel = ev.target.closest('[data-swap-assign]');
    if (sel) assignSwapFlight(sel);
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && $('#maint-drawer')?.classList.contains('open')) {
      closeMaintDrawer();
    }
  });
  $('#maint-refresh')?.addEventListener('click', () => {
    MAINTENANCE_CACHE = null;
    MAINT_SWAP_CACHE = null;
    MAINT_PILOTS_CACHE = null;
    renderMaintenance();
  });
  $('#maint-swap-refresh')?.addEventListener('click', () => {
    MAINT_SWAP_CACHE = null;
    MAINT_PILOTS_CACHE = null;
    renderMaintSwapPlan();
  });
  $('#maint-swap-board')?.addEventListener('click', (ev) => {
    const tab = ev.target.closest('[data-swap-airport]');
    if (!tab) return;
    SWAP_AIRPORT = tab.dataset.swapAirport;
    renderMaintSwapPlan();
  });
  $('#maint-swap-board')?.addEventListener('change', (ev) => {
    const sel = ev.target.closest('[data-swap-assign]');
    if (sel) assignSwapFlight(sel);
  });

  $$('[data-fleet-view]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const wanted = btn.dataset.fleetView;
      state.fleetView = ['map', 'maintenance'].includes(wanted) ? wanted : 'list';
      renderFleet();
    });
  });
  $('#fleet-map-view')?.addEventListener('click', (ev) => {
    const profile = ev.target.closest('[data-fleet-profile]');
    if (profile) openAirframeProfile(profile.dataset.fleetProfile);
  });
  $('#fleet-add').addEventListener('click', openRegisterModal);
  $('#fleet-airline-filters').addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-fleet-airline-filter]');
    if (!btn) return;
    state.fleetAirline = btn.dataset.fleetAirlineFilter;
    renderFleet();
  });
  $('#fleet-search').addEventListener('input', (ev) => {
    state.fleetQuery = ev.target.value;
    renderFleet();
  });

  /* ----- airframe profile modal ----- */
  initAirframePhotoCrop();
  $('#airframe-modal').addEventListener('input', (ev) => {
    if (ev.target && ev.target.id === 'airframe-move-search') {
      searchAirframeMoveAirports(state.profileReg, ev.target.value);
    }
  });
  $('#airframe-modal').addEventListener('keydown', (ev) => {
    if (ev.target && ev.target.id === 'airframe-move-search' && ev.key === 'Enter') ev.preventDefault();
  });
  $('#airframe-modal').addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) {
      closeAirframeProfile();
      return;
    }
    if (ev.target.closest('[data-close-airframe]')) {
      closeAirframeProfile();
      return;
    }
    if (ev.target.closest('[data-airframe-refresh]')) {
      const reg = state.profileReg;
      if (reg) hydrateAirframeProfile(reg, true);
      return;
    }
    const profileTabBtn = ev.target.closest('[data-airframe-tab]');
    if (profileTabBtn) {
      switchAirframeTab(profileTabBtn.dataset.airframeTab);
      return;
    }
    if (ev.target.closest('[data-airframe-photo-edit]')) {
      const reg = state.profileReg;
      if (reg) openAirframePhotoModal(reg);
      return;
    }
    if (ev.target.closest('[data-airframe-photo-clear]')) {
      const reg = state.profileReg;
      if (reg) clearAirframePhoto(reg);
      return;
    }
    if (ev.target.closest('[data-airframe-delete]')) {
      const reg = state.profileReg;
      if (reg) removeAirframeFromFleet(reg);
      return;
    }
    const moveOpt = ev.target.closest('[data-move-airport]');
    if (moveOpt) {
      const reg = state.profileReg;
      if (reg) moveAirframeToAirport(reg, moveOpt.dataset.moveAirport);
      return;
    }
    if (ev.target.closest('[data-airframe-move-clear]')) {
      const reg = state.profileReg;
      if (reg) moveAirframeToAirport(reg, '');
      return;
    }
    if (ev.target.closest('[data-airframe-flights]')) {
      const reg = state.profileReg;
      if (reg) openFleetFlights(reg);
      return;
    }
    if (ev.target.closest('[data-airframe-file]')) {
      const reg = state.profileReg;
      if (reg) openFleetFile(reg);
      return;
    }
    if (ev.target.closest('[data-airframe-schedule]')) {
      const reg = state.profileReg;
      if (reg) {
        closeAirframeProfile();
        openAircraftSchedule(reg);
      }
    }
  });
  $('#schedule-modal').addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) {
      closeAircraftSchedule();
      return;
    }
    if (ev.target.closest('[data-close-schedule]')) {
      closeAircraftSchedule();
      return;
    }
    const file = ev.target.closest('[data-schedule-file]');
    if (file) {
      const reg = file.dataset.scheduleFile;
      closeAircraftSchedule();
      openFleetFile(reg);
    }
  });
  $('#airframe-modal').addEventListener('submit', (ev) => {
    if (ev.target && ev.target.id === 'airframe-profile-form') saveAirframeProfile(ev);
  });
  $('#airframe-modal').addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-maint-complete]');
    if (btn) { ev.preventDefault(); maintCompleteCheck(btn); }
  });
  /* ----- register airframe modal ----- */
  $('#register-close').addEventListener('click', closeRegisterModal);
  $('#airframe-manual-btn')?.addEventListener('click', () => {
    const raw = String($('#airframe-search-input')?.value || '').trim().toUpperCase().replace(/\s+/g, '');
    const looksLikeReg = raw.length >= 3 && raw.length <= 10
      && (raw.includes('-') || /^HB[A-Z0-9]/.test(raw) || /^N\d/.test(raw));
    const reg = looksLikeReg ? raw : '';
    state.registerResults = [];
    const resultsEl = $('#airframe-search-results');
    if (resultsEl) resultsEl.innerHTML = '';
    state.registerPreview = { notFound: true, reg };
    state.registerManual = true;
    setRegisterStatus('');
    renderAirframePreview();
    setTimeout(() => $('#register-manual-form [name="' + (reg ? 'type_icao' : 'reg') + '"]')?.focus(), 20);
  });
  $('#register-search-form').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const input = $('#airframe-search-input');
    const value = String(input?.value || '').trim();
    if (!value) {
      input?.focus();
      return;
    }
    const exact = state.registerResults.find((a) =>
      a.reg.toUpperCase() === value.toUpperCase()
      || (a.msn && String(a.msn) === value));
    if (exact) {
      lookupAirframeRegistration(exact.reg);
      return;
    }
    const compact = value.toUpperCase().replace(/\s+/g, '');
    const prefixMatch = state.registerResults.some((a) => a.reg.toUpperCase().startsWith(compact));
    const registrationLike = compact.includes('-')
      || /^HB[A-Z0-9]{3,5}$/.test(compact)
      || /^N\d/.test(compact);
    if (registrationLike && !prefixMatch) {
      lookupAirframeRegistration(value);
      return;
    }
    if (state.registerResults.length) {
      lookupAirframeRegistration(state.registerResults[0].reg);
      return;
    }
    if (compact.length >= 3 && compact.length <= 10) {
      lookupAirframeRegistration(value);
      return;
    }
    setRegisterStatus('Type a registration (e.g. HB-JLQ), MSN, type or operator to search.', true);
  });
  $('#airframe-search-input').addEventListener('input', (ev) => {
    const q = ev.target.value;
    state.registerSeq += 1;
    state.registerManual = false;
    state.registerPreview = null;
    const preview = $('#airframe-preview');
    if (preview) preview.innerHTML = '';
    setRegisterStatus('');
    if (state.registerSearchTimer) clearTimeout(state.registerSearchTimer);
    state.registerSearchTimer = setTimeout(() => searchAirframesLocal(q), 160);
  });
  $('#register-modal').addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) {
      closeRegisterModal();
      return;
    }
    const pick = ev.target.closest('[data-airframe-pick]');
    if (pick) {
      lookupAirframeRegistration(pick.dataset.airframePick);
      return;
    }
    const manual = ev.target.closest('[data-register-manual]');
    if (manual) {
      const reg = manual.dataset.registerManual || '';
      state.registerPreview = { notFound: true, reg };
      state.registerManual = true;
      setRegisterStatus('');
      renderAirframePreview();
      setTimeout(() => $('#register-manual-form [name="type_icao"]')?.focus(), 20);
      return;
    }
    const openProfile = ev.target.closest('[data-open-fleet-profile]');
    if (openProfile) {
      const reg = openProfile.dataset.openFleetProfile;
      closeRegisterModal();
      openAirframeProfile(reg);
    }
  });
  $('#register-modal').addEventListener('submit', (ev) => {
    const form = ev.target;
    if (!form || form.id === 'register-search-form') return;
    ev.preventDefault();
    const fd = new FormData(form);
    if (form.id === 'register-preview-form') {
      const payload = {
        reg: form.dataset.reg,
        airline_icao: String(fd.get('airline_icao') || 'SWR').toUpperCase(),
        notes: String(fd.get('notes') || '').trim(),
        skip_lookup: true,
      };
      const turn = String(fd.get('min_turn') || '').trim();
      if (turn !== '') payload.min_turn = Number(turn);
      submitAirframeRegistration(payload, form.querySelector('button[type="submit"]'));
    } else if (form.id === 'register-manual-form') {
      const payload = {
        reg: String(fd.get('reg') || '').trim(),
        airline_icao: String(fd.get('airline_icao') || 'SWR').toUpperCase(),
        type_icao: String(fd.get('type_icao') || '').trim().toUpperCase(),
        type_name: String(fd.get('type_name') || '').trim() || null,
        manufacturer: String(fd.get('manufacturer') || '').trim() || null,
        model: String(fd.get('model') || '').trim() || null,
        msn: String(fd.get('msn') || '').trim() || null,
        notes: String(fd.get('notes') || '').trim(),
        skip_lookup: true,
      };
      const turn = String(fd.get('min_turn') || '').trim();
      if (turn !== '') payload.min_turn = Number(turn);
      submitAirframeRegistration(payload, form.querySelector('button[type="submit"]'));
    }
  });
  // Turnaround classification (light / medium / heavy) is kept in Dispatch's
  // logic only; the fleet forms no longer expose category selectors.

  $('#flight-form').addEventListener('submit', submitFlight);
  $('#flight-form').addEventListener('reset', (ev) => ev.preventDefault());
  ['#f-origrwy', '#f-destrwy'].forEach((sel) => {
    $(sel)?.addEventListener('change', (ev) => {
      ev.target.dataset.desired = String(ev.target.value || '').trim().toUpperCase();
    });
  });
  initAircraftPicker();
  $('#f-aircraft').addEventListener('change', () => {
    updateTypeField();
    applyAircraftSimBriefInfo({ force: true });
    applyAircraftOrigin({ force: true });
    updateAircraftAvailability();
    syncAircraftPickerDisplay();
    closeAircraftPicker();
  });
  $('#f-callsign')?.addEventListener('input', (ev) => {
    if (ev.isTrusted) ev.target.dataset.autoCallsign = '0';
  });
  $('#f-callsign')?.addEventListener('blur', scheduleFilingAssist);
  $('#f-block-h').addEventListener('input', updateAircraftAvailability);
  $('#f-block-m').addEventListener('input', updateAircraftAvailability);
  $('#f-block-h').addEventListener('change', updateAircraftAvailability);
  $('#f-block-m').addEventListener('change', updateAircraftAvailability);
  $('#f-flight-number').addEventListener('input', updateCallsignPlaceholder);
  AIRPORT_PICKERS.forEach(bindAirportPicker);
  $('#f-date').addEventListener('input', updateEtdHint);
  $('#f-date').addEventListener('change', updateEtdHint);
  $('#f-etd').addEventListener('input', updateEtdHint);
  $('#f-etd').addEventListener('change', () => { const n = normalizeTime24($('#f-etd').value); if (n) $('#f-etd').value = n; updateEtdHint(); });
  $('#f-etd').addEventListener('blur', () => { const n = normalizeTime24($('#f-etd').value); if (n) $('#f-etd').value = n; updateEtdHint(); });
  $('#f-cancel').addEventListener('click', () => resetForm());

  $('#sb-import-btn').addEventListener('click', importFromSimbrief);
  $('#sb-pilot').addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      importFromSimbrief();
    }
  });
  $('#sb-preview').addEventListener('click', (ev) => {
    if (ev.target.closest('#sb-file-btn')) {
      fileImportedPlan();
      return;
    }
    if (ev.target.closest('#sb-edit-btn')) {
      const preview = state.simbriefPreview;
      if (preview) {
        fillManualFromImport(preview);
        toast('Imported plan loaded into the manual form', 'ok');
      }
    }
  });

  $('#chain-filter').addEventListener('change', (ev) => {
    state.chainFilter = ev.target.value;
    renderChain();
  });

  $('#chain-summary').addEventListener('click', (ev) => {
    const chip = ev.target.closest('[data-chain-status]');
    if (!chip) return;
    state.chainStatus = chip.dataset.chainStatus;
    renderChain();
  });
  $('#chain-summary').addEventListener('change', (ev) => {
    if (ev.target && ev.target.id === 'chain-status-select') {
      state.chainStatus = CHAIN_STATUS_FILTERS.includes(ev.target.value) ? ev.target.value : 'all';
      renderChain();
    }
  });

  const board = $('#chain-board');
  board.addEventListener('click', (ev) => {
    const statusBtn = ev.target.closest('[data-chain-status]');
    if (statusBtn) {
      state.chainStatus = statusBtn.dataset.chainStatus;
      renderChain();
      return;
    }
    const edit = ev.target.closest('[data-edit]');
    if (edit) {
      const flight = findFlight(edit.dataset.edit);
      if (flight) startEdit(flight);
      return;
    }
    const del = ev.target.closest('[data-delete]');
    if (del) {
      const flight = findFlight(del.dataset.delete);
      if (flight) removeFlight(flight);
      return;
    }
    const watch = ev.target.closest('[data-watch]');
    if (watch) {
      selectFlight(Number(watch.dataset.watch));
      return;
    }
    const row = ev.target.closest('[data-flight-id]');
    if (row) {
      const fid = Number(row.dataset.flightId);
      const flight = findFlight(fid);
      if (flight && flight.status === 'cancelled') {
        toast('Cancelled flights cannot be opened.');
      } else if (flight && flight.status === 'completed') openFlightRecap(fid, 'rotation');
      else selectFlight(fid);
    }
  });

  $('#watch-body')?.addEventListener('click', (ev) => {
    const watchTab = ev.target.closest('[data-watch-tab]');
    if (watchTab) {
      setWatchTab(watchTab.dataset.watchTab, { manual: true, fade: true });
      return;
    }
    const frToggle = ev.target.closest('#watch-body [data-fr-toggle]');
    if (frToggle) {
      const drop = frToggle.closest('[data-fr-drop]');
      const key = frToggle.dataset.frToggle;
      const isOpen = !(drop && drop.classList.contains('open'));
      if (!state.watchDropOpen) state.watchDropOpen = { data: true, graph: false, more: false };
      state.watchDropOpen[key] = isOpen;
      if (drop) drop.classList.toggle('open', isOpen);
      frToggle.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      const frBody = drop?.querySelector('.fr-drop-body');
      if (frBody) frBody.hidden = !isOpen;
      return;
    }
    const regRow = ev.target.closest('[data-open-reg-flight]');
    if (regRow) {
      selectFlight(Number(regRow.dataset.openRegFlight));
      return;
    }
    const openRecap = ev.target.closest('[data-open-recap]');
    if (openRecap) {
      openFlightRecap(Number(openRecap.dataset.openRecap), state.activeTab);
      return;
    }
    const openMine = ev.target.closest('[data-open-myflight]');
    if (openMine) {
      state.myFlightId = Number(openMine.dataset.openMyflight);
      setTab('myflight');
      return;
    }
    const edit = ev.target.closest('[data-edit-watch]');
    if (edit) {
      const flight = findFlight(edit.dataset.editWatch);
      if (flight) startEdit(flight);
      return;
    }
    const del = ev.target.closest('[data-delete-watch]');
    if (del) {
      const flight = findFlight(del.dataset.deleteWatch);
      if (flight) removeFlight(flight);
      return;
    }
    const relOpen = ev.target.closest('[data-release-open]');
    if (relOpen) {
      openReleaseModal(Number(relOpen.dataset.releaseOpen));
      return;
    }
    const ofpOpen = ev.target.closest('[data-ofp-open]');
    if (ofpOpen) {
      openOfpModal(Number(ofpOpen.dataset.ofpOpen));
      return;
    }
    const relVoid = ev.target.closest('[data-release-void]');
    if (relVoid) voidRelease(Number(relVoid.dataset.releaseVoid));
    if (ev.target.closest('[data-gt-reset]')) {
      const form = ev.target.closest('#ground-time-form');
      saveGroundTime(Number(form?.dataset.flightId || state.selectedId), null);
    }
  });
  document.addEventListener('submit', (ev) => {
    if (ev.target?.id === 'gates-form') { ev.preventDefault(); saveFlightGates(ev); }
    else if (ev.target?.id === 'ground-time-form') { ev.preventDefault(); submitGroundTime(ev); }
  });
  // <details> toggle does not bubble; capture it so dropdown state survives re-renders.
  document.addEventListener('toggle', (ev) => {
    const target = ev.target;
    if (target?.matches?.('details[data-sec]')) {
      state.detailOpen[target.dataset.sec] = target.open;
    }
  }, true);

  // Pop-up tooltips: tap / click a .tip element to pin its tooltip open (hover/focus already show it).
  document.addEventListener('click', (ev) => {
    const tip = ev.target.closest('.tip');
    document.querySelectorAll('.tip.tip-open').forEach((el) => {
      if (el !== tip) el.classList.remove('tip-open');
    });
    if (tip && tip.dataset.tip) tip.classList.toggle('tip-open');
  });

  // My flight / My schedule pages: actions outside the Flights details panel.
  document.addEventListener('click', (ev) => {
    if (ev.target.closest('#watch-body')) return;   // handled by the watch-body listeners
    const pick = ev.target.closest('[data-mf-pick]');
    if (pick) {
      state.myFlightId = Number(pick.dataset.mfPick);
      renderMyFlightPage();
      return;
    }
    const mfEdit = ev.target.closest('#myflight-page [data-edit-watch]');
    if (mfEdit) {
      const flight = findFlight(mfEdit.dataset.editWatch);
      if (flight) startEdit(flight);
      return;
    }
    if (ev.target.closest('[data-mf-new]') || ev.target.closest('[data-ms-new]')) {
      const panel = $('#file-panel');
      if (panel) panel.open = true;
      setTab('flightplan');
      return;
    }
    if (ev.target.closest('[data-live-autofill]')) {
      applyLiveDetectionAutofill();
      return;
    }
    if (ev.target.closest('[data-live-dismiss]')) {
      state.liveDetectDismissedKey = state.liveDetectKey || '1';
      $('#live-detect-banner')?.classList.add('hidden');
      return;
    }
    const openRecap = ev.target.closest('[data-open-recap]');
    if (openRecap) {
      openFlightRecap(Number(openRecap.dataset.openRecap), state.activeTab);
      return;
    }
    if (ev.target.closest('[data-recap-back]')) {
      setTab(state.recapReturnTab || 'rotation');
      return;
    }
    const completeBtn = ev.target.closest('[data-complete-now]');
    if (completeBtn) {
      completeFlightNow(Number(completeBtn.dataset.completeNow), completeBtn);
      return;
    }
    const msOpen = ev.target.closest('[data-ms-open]');
    if (msOpen) {
      const msFlight = findFlight(Number(msOpen.dataset.msOpen));
      if (msFlight && msFlight.status === 'completed') {
        openFlightRecap(msFlight.id, 'myschedule');
        return;
      }
      state.myFlightId = Number(msOpen.dataset.msOpen);
      setTab('myflight');
      return;
    }
    const genBtn = ev.target.closest('[data-generate-simbrief]');
    if (genBtn) {
      generateSimbriefOfp(Number(genBtn.dataset.generateSimbrief));
      return;
    }
    const cancelGen = ev.target.closest('[data-cancel-simbrief-gen]');
    if (cancelGen) {
      stopSimbriefAutoImport();
      state.ofpImportNotice = { fid: Number(cancelGen.dataset.cancelSimbriefGen), ok: true, text: 'Stopped waiting for SimBrief.' };
      refreshMyFlightIfVisible();
      if (state.activeTab === 'myschedule') renderMySchedulePage();
      return;
    }
    const importBtn = ev.target.closest('[data-import-simbrief]');
    if (importBtn) {
      importSimbriefIntoFlight(Number(importBtn.dataset.importSimbrief));
      return;
    }
    const toolsOpen = ev.target.closest('[data-open-simbrief-tools]');
    if (toolsOpen) {
      openSimbriefTools();
      return;
    }
    const toolsClose = ev.target.closest('[data-close-simbrief-tools]');
    if (toolsClose) {
      closeSimbriefTools();
      return;
    }
    const mfViewBtn = ev.target.closest('[data-mf-view]');
    if (mfViewBtn) {
      const next = mfViewBtn.dataset.mfView;
      if (['overview', 'departure', 'arrival'].includes(next)) {
        state.mfView = next;
        const host = $('#myflight-page');
        if (host) host.dataset.rendered = '0';
        renderMyFlightPage();
      }
      return;
    }
    const ofpRefresh = ev.target.closest('[data-ofp-refresh]');
    if (ofpRefresh) {
      refreshOfpPerf(Number(ofpRefresh.dataset.ofpRefresh));
      return;
    }
    const perfRwy = ev.target.closest('[data-mf-perf-runway]');
    if (perfRwy) {
      const side = perfRwy.dataset.mfPerfRunway === 'arrival' ? 'arrival' : 'departure';
      const pf = pickMyFlight();
      if (pf) {
        if (!state.mfPerfPick) state.mfPerfPick = {};
        state.mfPerfPick[`${pf.id}:${side}`] = perfRwy.dataset.runway || '';
        const host = $('#myflight-page');
        if (host) host.dataset.rendered = '0';
        renderMyFlightPage();
      }
      return;
    }
    if (ev.target.closest('[data-mf-route-labels]')) {
      MF_ROUTE_LABELS = !MF_ROUTE_LABELS;
      const lf = pickMyFlight();
      if (lf) updateMyFlightRouteMap(lf);
      return;
    }
    const turnChange = ev.target.closest('[data-turn-change]');
    if (turnChange) {
      const fid = Number(turnChange.dataset.flightId || 0);
      if (fid) {
        const flight = findFlight(fid);
        if (flight) startReturnFlight(flight);
      }
      return;
    }
    const turnChoice = ev.target.closest('[data-turn-choice]');
    if (turnChoice) {
      answerTurnChoice(turnChoice.dataset.turnChoice);
      return;
    }
    const schedEdit = ev.target.closest('#myschedule-page [data-edit]');
    if (schedEdit) {
      const flight = findFlight(schedEdit.dataset.edit);
      if (flight) startEdit(flight);
      return;
    }
    const cancelBtn = ev.target.closest('[data-cancel-flight]');
    if (cancelBtn) {
      if (cancelBtn.dataset.holdJustDone === '1') {
        delete cancelBtn.dataset.holdJustDone;
        return;
      }
      if (cancelBtn.dataset.cancel === '1') {
        resetHoldCancel();
        toast('Press and hold the cancel button for 3 seconds to confirm');
        return;
      }
      cancelFlight(Number(cancelBtn.dataset.cancelFlight), false);
      return;
    }
    const relOpen = ev.target.closest('[data-release-open]');
    if (relOpen) { openReleaseModal(Number(relOpen.dataset.releaseOpen)); return; }
    const ofpOpen = ev.target.closest('[data-ofp-open]');
    if (ofpOpen) { openOfpModal(Number(ofpOpen.dataset.ofpOpen)); return; }
    const relVoid = ev.target.closest('[data-release-void]');
    if (relVoid) { voidRelease(Number(relVoid.dataset.releaseVoid)); return; }
    if (ev.target.closest('[data-gt-reset]')) {
      const form = ev.target.closest('#ground-time-form');
      saveGroundTime(Number(form?.dataset.flightId || state.selectedId), null);
    }
  });

  // Amend completed flight (flight number, callsign, gates, notes) - works from Flights,
  // My schedule and the Flight recap.
  document.addEventListener('click', (ev) => {
    const editDone = ev.target.closest?.('[data-edit-completed]');
    if (editDone) {
      ev.preventDefault();
      openCompletedEdit(editDone.dataset.editCompleted);
      return;
    }
    if (ev.target?.id === 'completed-edit-modal' || ev.target.closest?.('[data-close-completed-edit]')) {
      closeCompletedEdit();
    }
  });
  document.addEventListener('submit', (ev) => {
    if (ev.target?.id === 'completed-edit-form') saveCompletedEdit(ev);
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !$('#completed-edit-modal')?.classList.contains('hidden')) closeCompletedEdit();
  });

  // Planned delay input (My flight -> Delay): saved as an ops-only field, never voids the release.
  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest?.('[data-planned-delay-save]');
    if (!btn) return;
    const row = btn.closest('.delay-planned-row');
    const input = row?.querySelector('[data-planned-delay]');
    savePlannedDelay(btn.dataset.plannedDelaySave, input ? input.value : '', btn);
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter') return;
    const input = ev.target.closest?.('#mf-planned-delay');
    if (!input) return;
    ev.preventDefault();
    const btn = input.closest('.delay-planned-row')?.querySelector('[data-planned-delay-save]');
    savePlannedDelay(input.dataset.plannedDelay, input.value, btn);
  });

  // Delay reason selector (My flight): saved as an ops-only field, never voids the release.
  document.addEventListener('change', async (ev) => {
    const sel = ev.target.closest?.('[data-delay-reason]');
    if (!sel) return;
    const fid = Number(sel.dataset.delayReason || 0);
    if (!fid) return;
    const value = sel.value || '';
    try {
      await api(`/api/flights/${fid}`, {
        method: 'PATCH',
        body: JSON.stringify({ delay_reason: value || null }),
      });
      await loadFlights();
      toast(value ? `Delay reason saved: ${value}` : 'Delay reason cleared', 'ok');
    } catch (e) {
      toast(`Could not save delay reason: ${e.message}`, 'error');
    }
    const host = $('#myflight-page');
    if (host) host.dataset.rendered = '0';
    refreshMyFlightIfVisible();
  });

  // Any pointer/keyboard interaction inside My flight briefly pauses full-page
  // re-renders (GSX/poll refreshes) so inputs, especially the gate fields, stay put.
  ['pointerdown', 'keydown', 'input', 'focusin'].forEach((type) => {
    document.addEventListener(type, (ev) => {
      if (!ev.target?.closest?.('#myflight-page')) return;
      state.mfHoldUntil = Date.now() + 2500;
    }, true);
  });
  document.addEventListener('focusout', (ev) => {
    if (!ev.target?.closest?.('#myflight-page')) return;
    const wait = Math.max(60, (state.mfHoldUntil || 0) - Date.now() + 50);
    setTimeout(() => { if (!myFlightFormBusy()) renderMyFlightPage(); }, wait);
  });
  const toolsFrame = $('#simbrief-tools-frame');
  toolsFrame?.addEventListener('load', () => {
    const loading = $('#simbrief-tools-loading');
    if (loading) loading.hidden = true;
  });
  $('#simbrief-tools-modal')?.addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) closeSimbriefTools();
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !$('#simbrief-tools-modal')?.classList.contains('hidden')) closeSimbriefTools();
  });
  $('#tz-toggle')?.addEventListener('click', toggleTimeMode);
  $('#settings-install-update')?.addEventListener('click', installUpdate);
  $('#update-ready-install')?.addEventListener('click', () => { closeUpdateReadyModal(); installUpdate(); });
  $('#update-ready-later')?.addEventListener('click', closeUpdateReadyModal);
  $('#update-ready-close')?.addEventListener('click', closeUpdateReadyModal);
  $('#update-ready-modal')?.addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) closeUpdateReadyModal();
  });
  $('#settings-save-close-behavior')?.addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    const select = $('#settings-close-behavior');
    const statusEl = $('#settings-close-behavior-status');
    const choice = select?.value === 'tray' ? 'tray' : 'exit';
    if (btn.disabled) return;
    btn.disabled = true;
    const oldLabel = btn.textContent;
    btn.textContent = 'Saving...';
    if (statusEl) statusEl.textContent = 'Saving...';
    try {
      const data = await api('/api/settings', { method: 'PATCH', body: JSON.stringify({ app_close_behavior: choice }) });
      const saved = data?.values?.app_close_behavior === 'tray' ? 'tray' : 'exit';
      if (select) select.value = saved;
      if (statusEl) statusEl.textContent = saved === 'tray'
        ? 'Saved: closing Dispatch minimizes to the system tray.'
        : 'Saved: closing Dispatch exits completely.';
      toast(saved === 'tray' ? 'Close behavior saved: minimize to tray' : 'Close behavior saved: exit completely', 'ok');
    } catch (e) {
      if (statusEl) statusEl.textContent = e.message || 'Could not save close behavior.';
      toast(e.message || 'Could not save close behavior', 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = oldLabel || 'Save close behavior';
    }
  });
  $('#settings-save-window-mode')?.addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    const select = $('#settings-window-mode');
    const statusEl = $('#settings-window-mode-status');
    const mode = normalizeWindowMode(select?.value);
    if (btn.disabled) return;
    btn.disabled = true;
    const oldLabel = btn.textContent;
    btn.textContent = 'Saving...';
    if (statusEl) statusEl.textContent = 'Saving...';
    try {
      const data = await api('/api/settings', { method: 'PATCH', body: JSON.stringify({ window_mode: mode }) });
      const saved = normalizeWindowMode(data?.values?.window_mode);
      if (select) select.value = saved;
      const live = await applyWindowModeLive(saved);
      const label = windowModeLabel(saved);
      if (statusEl) statusEl.textContent = live ? `Saved: ${label} (applied now).` : `Saved: ${label}. Reopen Dispatch if it did not change now.`;
      toast(`Window mode saved: ${label}`, 'ok');
    } catch (e) {
      if (statusEl) statusEl.textContent = e.message || 'Could not save window mode.';
      toast(e.message || 'Could not save window mode', 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = oldLabel || 'Save window mode';
    }
  });
  $('#settings-check-update')?.addEventListener('click', async (ev) => {
    const btn = ev.currentTarget;
    const statusEl = $('#settings-update-status');
    if (btn.disabled) return;
    btn.disabled = true;
    const oldLabel = btn.textContent;
    btn.textContent = 'Checking...';
    if (statusEl) statusEl.textContent = 'Checking GitHub for a newer SWISS Dispatch build...';
    let data = null;
    let poll = null;
    try {
      poll = setInterval(async () => {
        try {
          const live = await api('/api/update', { timeout: 8000 });
          state.update = live;
          renderUpdatePill();
          if (!statusEl) return;
          if (live.downloading) statusEl.textContent = `Downloading update v${live.version || live.latest || ''}...`;
          else if (live.checking) statusEl.textContent = 'Checking GitHub for a newer SWISS Dispatch build...';
        } catch { /* keep the main request result */ }
      }, 1200);
      data = await refreshUpdateStatus(true, { timeout: 240000 });
      if (data && (data.checking || data.downloading)) {
        data = await waitForUpdateIdle(240000);
      }
    } finally {
      if (poll) clearInterval(poll);
      btn.disabled = false;
      btn.textContent = oldLabel || 'Check for updates';
    }
    if (!statusEl) return;
    if (!data) {
      statusEl.textContent = 'Could not check for updates right now.';
      toast('Could not check for updates right now', 'error');
      return;
    }
    if (data.error) {
      statusEl.textContent = `Update check failed: ${data.error}`;
      toast(`Update check failed: ${data.error}`, 'error');
      return;
    }
    if (data.configured === false) {
      statusEl.textContent = 'This build has no update feed configured.';
      toast('This build has no update feed configured', 'error');
      return;
    }
    if (data.ready) {
      statusEl.textContent = `Update v${data.version || data.latest || ''} is ready - click Install update.`;
      toast(`Update v${data.version || data.latest || ''} is ready - click Install update`, 'ok');
      return;
    }
    if (data.available) {
      statusEl.textContent = `Update v${data.latest || data.version || ''} available - downloading in the background.`;
      toast(`Update v${data.latest || data.version || ''} available - downloading in the background`, 'ok');
      return;
    }
    statusEl.textContent = `Up to date (v${data.current || state.meta?.version || ''}).`;
    toast(`SWISS Dispatch is up to date (v${data.current || state.meta?.version || ''})`, 'ok');
  });
  $$('.auth-tab').forEach((btn) => {
    btn.addEventListener('click', () => setAuthMode(btn.dataset.authMode));
  });
  $('#auth-form')?.addEventListener('submit', submitAuthForm);
  $('#auth-resend')?.addEventListener('click', async () => {
    const email = String($('#auth-form')?.elements?.email?.value || '').trim().toLowerCase();
    if (!email) {
      setAuthStatus('Enter your email address first, then tap Resend verification email.', true);
      $('#auth-form')?.elements?.email?.focus();
      return;
    }
    try {
      setAuthStatus('Sending verification email...');
      const res = await api('/api/auth/resend', { method: 'POST', body: JSON.stringify({ email }) });
      setAuthStatus(res.message || 'Verification email sent. Check your inbox and spam folder.', false, true);
      toast('Verification email sent', 'ok');
    } catch (e) {
      setAuthStatus(e.message, true);
    }
  });
  $('#pilot-chip')?.addEventListener('click', openProfile);

  // Profile modal (SWISS identity card + edit form)
  $('#profile-modal')?.addEventListener('click', async (ev) => {
    if (ev.target === ev.currentTarget || ev.target.closest('[data-close-profile]')) {
      closeProfile();
      return;
    }
    if (ev.target.closest('#profile-settings-open')) {
      closeProfile();
      openSettings();
      return;
    }
    if (ev.target.closest('#profile-signout')) {
      await signOutPilot();
      return;
    }
    if (ev.target.closest('[data-card-flip]') || ev.target.closest('.id-card')) {
      profileCardFlipped = !profileCardFlipped;
      $('#id-card')?.classList.toggle('flipped', profileCardFlipped);
      const flipBtn = $('#profile-modal [data-card-flip]');
      if (flipBtn) {
        flipBtn.textContent = profileCardFlipped ? 'Show front' : 'Flip card';
        flipBtn.setAttribute('aria-pressed', profileCardFlipped ? 'true' : 'false');
      }
      return;
    }
    if (ev.target.closest('#profile-photo-remove')) {
      profilePhotoDraft = '';
      refreshProfileCard();
      const st = $('#profile-status');
      if (st) {
        st.classList.remove('error', 'ok');
        st.textContent = 'Photo removed — click Save profile to keep this change.';
      }
    }
    if (ev.target.closest('#profile-sign-clear')) {
      if (profileSignPad) {
        profileSignPad.ctx.clearRect(0, 0, profileSignPad.canvas.width, profileSignPad.canvas.height);
        profileSignPad.hasInk = false;
      }
      profileSignatureDraft = '';
      $('#profile-sign-ph')?.classList.remove('hidden');
      refreshProfileCard();
      const sigSt = $('#profile-sign-status');
      if (sigSt) sigSt.textContent = 'Signature cleared - click Save profile to keep this change.';
    }
  });
  $('#profile-modal')?.addEventListener('submit', (ev) => {
    if (ev.target?.id === 'profile-form') saveProfileForm(ev);
  });
  $('#profile-modal')?.addEventListener('change', async (ev) => {
    if (ev.target?.id !== 'profile-photo-input') return;
    const file = ev.target.files?.[0];
    if (!file) return;
    const st = $('#profile-status');
    try {
      profilePhotoDraft = await readProfilePhoto(file);
      refreshProfileCard();
      if (st) {
        st.classList.remove('error', 'ok');
        st.textContent = 'Photo ready — click Save profile to keep this change.';
      }
    } catch (e) {
      if (st) {
        st.classList.remove('ok');
        st.classList.add('error');
        st.textContent = e.message;
      }
    }
    ev.target.value = '';
  });

  $('#settings-open').addEventListener('click', openSettings);
  $('#settings-close').addEventListener('click', closeSettings);
  $('#settings-cancel').addEventListener('click', closeSettings);
  $('#settings-form').addEventListener('submit', saveSettings);
  $('#settings-tracker')?.addEventListener('change', toggleTrackerSettings);
  $('#settings-welcome-background')?.addEventListener('change', toggleHomeBgSettings);
  $('#settings-welcome-file')?.addEventListener('change', (ev) => {
    const file = ev.target.files && ev.target.files[0];
    loadHomeBgFile(file);
    ev.target.value = '';
  });
  $('#settings-welcome-clear')?.addEventListener('click', () => {
    homeBgDraft = '';
    const sel = $('#settings-welcome-background');
    if (sel) sel.value = 'photo';
    const wfile = $('#settings-welcome-file');
    if (wfile) wfile.value = '';
    toggleHomeBgSettings();
    updateHomeBgPreview();
  });
  $('#settings-form').addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-clear-secret]');
    if (btn) clearSavedSecret(btn.dataset.clearSecret);
  });
  $('#settings-modal').addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) closeSettings();
  });
  $('#tracker-alert-close')?.addEventListener('click', () => {
    const info = liveTrackerMissing();
    if (info) state.trackerAlertDismissedKey = `${info.name}|${info.error}`;
    $('#tracker-alert-modal')?.classList.add('hidden');
  });
  $('#tracker-alert-settings')?.addEventListener('click', () => {
    const info = liveTrackerMissing();
    if (info) state.trackerAlertDismissedKey = `${info.name}|${info.error}`;
    $('#tracker-alert-modal')?.classList.add('hidden');
    openSettings();
  });
  $('#release-modal').addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) {
      closeReleaseModal();
      return;
    }
    if (ev.target.closest('[data-close-release]')) {
      closeReleaseModal();
      return;
    }
    const fromOfp = ev.target.closest('[data-release-from-ofp]');
    if (fromOfp) {
      openReleaseModal(Number(fromOfp.dataset.releaseFromOfp));
      return;
    }
    if (ev.target.closest('[data-sig-clear]')) {
      signaturePadClear();
      return;
    }
    if (ev.target.closest('[data-sig-paste]')) {
      signaturePadPasteFromClipboard();
      return;
    }
    const pdf = state.releasePdf;
    const prevPage = ev.target.closest('[data-pdf-prev]');
    if (prevPage) {
      if (pdf?.doc) turnPdfPage(-1);
      return;
    }
    const nextPage = ev.target.closest('[data-pdf-next]');
    if (nextPage) {
      if (pdf?.doc) turnPdfPage(1);
      return;
    }
    const toolBtn = ev.target.closest('[data-pdf-tool]');
    if (toolBtn && pdf) {
      setPdfTool(toolBtn.dataset.pdfTool);
      return;
    }
    const swatch = ev.target.closest('[data-pdf-color]');
    if (swatch && pdf) {
      pdf.color = swatch.dataset.pdfColor || '#E60005';
      $$('[data-pdf-color]', ev.currentTarget).forEach((b) => b.classList.toggle('active', b === swatch));
      // Choosing a colour always returns to the pen.
      if (pdf.tool !== 'pen') setPdfTool('pen');
      return;
    }
    const undoBtn = ev.target.closest('[data-pdf-undo]');
    if (undoBtn && pdf) {
      const strokes = briefingPageMarks(pdf.flight, pdf.page);
      if (strokes.length) {
        strokes.pop();
        saveBriefingMarks();
        redrawReleaseAnnotations();
      }
      return;
    }
    const clearBtn = ev.target.closest('[data-pdf-clear]');
    if (clearBtn && pdf) {
      if (!window.confirm('Clear your notes on this briefing page?')) return;
      const marks = loadBriefingMarks();
      const key = briefingMarksKey(pdf.flight);
      marks[key] = marks[key] || {};
      marks[key][pdf.page] = [];
      saveBriefingMarks();
      redrawReleaseAnnotations();
    }
  });
  $('#release-modal').addEventListener('submit', (ev) => {
    if (ev.target?.id === 'release-form') submitReleaseForm(ev);
  });
  // Live validation: the PIC name field and review checkbox gate the Sign & release button.
  $('#release-modal').addEventListener('input', (ev) => {
    if (ev.target?.id === 'release-signature') updateReleaseSubmitState();
  });
  $('#release-modal').addEventListener('change', (ev) => {
    if (ev.target?.id === 'release-confirm') updateReleaseSubmitState();
  });
  // Pasting a copied signature image into the signing form puts it on the signature pad.
  $('#release-modal').addEventListener('paste', (ev) => {
    if (ev.target?.closest?.('#release-form') && sigPad) signaturePadHandlePaste(ev);
  });
  document.addEventListener('keydown', (ev) => {
    // ← / → turn the briefing page while the OFP / release viewer is open.
    if ((ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') && !$('#release-modal').classList.contains('hidden')) {
      const tag = ev.target?.tagName || '';
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
      if (state.releasePdf?.doc) {
        ev.preventDefault();
        turnPdfPage(ev.key === 'ArrowRight' ? 1 : -1);
      }
      return;
    }
    if (ev.key !== 'Escape') return;
    if (!$('#release-modal').classList.contains('hidden')) {
      closeReleaseModal();
      return;
    }
    if (!$('#profile-modal').classList.contains('hidden')) {
      closeProfile();
      return;
    }
    if (!$('#news-article-modal').classList.contains('hidden')) {
      closeNewsArticle();
      return;
    }
    if (!$('#settings-modal').classList.contains('hidden')) {
      closeSettings();
      return;
    }
    if (!$('#airframe-modal').classList.contains('hidden')) {
      closeAirframeProfile();
      return;
    }
    if (!$('#schedule-modal').classList.contains('hidden')) {
      closeAircraftSchedule();
      return;
    }
    if (!$('#register-modal').classList.contains('hidden')) closeRegisterModal();
  });
}

/* ---------- Home flight map: our filed SWISS flights on the ElevateX map source (Protomaps) ---------- */

const LIVE_MAP = {
  flights: [],
  builtAt: 0,
  statusFilter: 'all', // all | live | upcoming | completed
  selectedId: null,
  query: '',
  dropOpen: { data: true, graph: false, more: false },
  fitted: false,
  inView: false, // lazy: the Home map only exists while its section is near the viewport
  map: null,
  trailCache: {},
  trailPending: {},
  baseLayer: null,
  satelliteLayer: null,
  satelliteLabelsLayer: null,
  weatherLayer: null,
  weatherFetchedAt: 0,
  showWeather: false,
  showSatellite: false,
  showTimezones: false,
  timezoneLayer: null,
  cityWeatherLayer: null,
  welcomeDests: [],
  welcomeSig: '',
  welcomeWeatherPending: {},
  lastSize: '',
  routesLayer: null,
  markersLayer: null,
  selectedLayer: null,
  sync: {}, // per-flight animation anchors for continuously advancing Home-map planes
  animRaf: 0,
  animTs: 0,
};

// Same vector tile source and black flavour as the ElevateX public map (map.elevatex.app).
const FLIGHT_MAP_TILE_URL = 'https://api.protomaps.com/tiles/v4/{z}/{x}/{y}.mvt?key=c912aee6cdb088e7';
const FLIGHT_MAP_ATTRIBUTION = '&copy; <a href="https://protomaps.com" target="_blank" rel="noopener">Protomaps</a> &copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>';
const LIVE_MAP_TIMING_COLORS = { on_time: '#29CE1F', delayed: '#ff7400', late: '#e60005' };
const FLIGHT_MAP_ALT_STOPS = [
  [0, '#e60005'], [5000, '#f5a623'], [10000, '#f7e26b'], [18000, '#6fe08a'],
  [26000, '#4fb0ff'], [34000, '#7c6cff'], [42000, '#c26bff'],
];

function liveMapDistanceNm(lat1, lon1, lat2, lon2) {
  const radiusNm = 3440.065;
  const toRad = Math.PI / 180;
  const p1 = lat1 * toRad, p2 = lat2 * toRad;
  const dp = (lat2 - lat1) * toRad, dl = (lon2 - lon1) * toRad;
  const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
  return 2 * radiusNm * Math.asin(Math.min(1, Math.sqrt(a)));
}

function liveMapSlerp(lat1, lon1, lat2, lon2, f) {
  const toRad = Math.PI / 180;
  const p1 = lat1 * toRad, l1 = lon1 * toRad, p2 = lat2 * toRad, l2 = lon2 * toRad;
  const d = 2 * Math.asin(Math.min(1, Math.sqrt(
    Math.sin((p2 - p1) / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin((l2 - l1) / 2) ** 2,
  )));
  if (!(d > 1e-6)) return [lat1, lon1];
  const A = Math.sin((1 - f) * d) / Math.sin(d);
  const B = Math.sin(f * d) / Math.sin(d);
  const x = A * Math.cos(p1) * Math.cos(l1) + B * Math.cos(p2) * Math.cos(l2);
  const y = A * Math.cos(p1) * Math.sin(l1) + B * Math.cos(p2) * Math.sin(l2);
  const z = A * Math.sin(p1) + B * Math.sin(p2);
  return [Math.atan2(z, Math.sqrt(x * x + y * y)) / toRad, Math.atan2(y, x) / toRad];
}

function liveMapArcPoint(lat1, lon1, lat2, lon2, f) {
  return liveMapSlerp(lat1, lon1, lat2, lon2, Math.max(0, Math.min(1, f)));
}

function liveMapGreatCircle(lat1, lon1, lat2, lon2, steps = 64) {
  const pts = [];
  for (let i = 0; i <= steps; i += 1) {
    pts.push(liveMapSlerp(lat1, lon1, lat2, lon2, i / steps));
  }
  return pts;
}

function liveMapPolylineLengthNm(points) {
  let nm = 0;
  for (let i = 1; i < points.length; i += 1) {
    nm += liveMapDistanceNm(points[i - 1][0], points[i - 1][1], points[i][0], points[i][1]);
  }
  return nm;
}

function liveMapCurveAt(points, frac) {
  if (!Array.isArray(points) || points.length < 2) return null;
  const f = Math.max(0, Math.min(1, Number(frac) || 0));
  const pos = f * (points.length - 1);
  const i0 = Math.floor(pos);
  const i1 = Math.min(points.length - 1, i0 + 1);
  const mix = pos - i0;
  const a = points[i0], b = points[i1];
  return [a[0] + (b[0] - a[0]) * mix, a[1] + (b[1] - a[1]) * mix];
}

function liveMapNearestCurveFrac(points, lat, lon) {
  if (!Array.isArray(points) || points.length < 2) return 0;
  const cosLat = Math.cos((lat * Math.PI) / 180);
  const px = lon * cosLat, py = lat;
  let bestD = Infinity, bestFrac = 0;
  for (let i = 1; i < points.length; i += 1) {
    const ax = points[i - 1][1] * cosLat, ay = points[i - 1][0];
    const bx = points[i][1] * cosLat, by = points[i][0];
    const dx = bx - ax, dy = by - ay;
    const len2 = dx * dx + dy * dy;
    let tt = len2 > 0 ? ((px - ax) * dx + (py - ay) * dy) / len2 : 0;
    tt = Math.max(0, Math.min(1, tt));
    const qx = ax + dx * tt, qy = ay + dy * tt;
    const d = (px - qx) * (px - qx) + (py - qy) * (py - qy);
    if (d < bestD) {
      bestD = d;
      bestFrac = (i - 1 + tt) / (points.length - 1);
    }
  }
  return bestFrac;
}

function liveMapDestination(lat, lon, bearingDeg, distNm) {
  const radiusNm = 3440.065;
  const toRad = Math.PI / 180;
  const brg = (Number(bearingDeg) || 0) * toRad;
  const d = Math.max(0, Number(distNm) || 0) / radiusNm;
  const p1 = (Number(lat) || 0) * toRad, l1 = (Number(lon) || 0) * toRad;
  const p2 = Math.asin(Math.min(1, Math.sin(p1) * Math.cos(d) + Math.cos(p1) * Math.sin(d) * Math.cos(brg)));
  const l2 = l1 + Math.atan2(Math.sin(brg) * Math.sin(d) * Math.cos(p1), Math.cos(d) - Math.sin(p1) * Math.sin(p2));
  let lon2 = l2 / toRad;
  if (lon2 > 180) lon2 -= 360;
  if (lon2 < -180) lon2 += 360;
  return [p2 / toRad, lon2];
}

function liveMapBearing(lat1, lon1, lat2, lon2) {
  const toRad = Math.PI / 180;
  const p1 = lat1 * toRad, p2 = lat2 * toRad;
  let dlon = lon2 - lon1;
  if (dlon > 180) dlon -= 360;
  if (dlon < -180) dlon += 360;
  const dl = dlon * toRad;
  const y = Math.sin(dl) * Math.cos(p2);
  const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
  return (Math.atan2(y, x) / toRad + 360) % 360;
}

function liveMapRecordFromFlight(f, now = Date.now()) {
  const o = f.origin || {}, d = f.dest || {};
  const pos = f.track?.position || {};
  const oLat = Number.isFinite(Number(o.lat)) ? Number(o.lat) : null;
  const oLon = Number.isFinite(Number(o.lon)) ? Number(o.lon) : null;
  const dLat = Number.isFinite(Number(d.lat)) ? Number(d.lat) : null;
  const dLon = Number.isFinite(Number(d.lon)) ? Number(d.lon) : null;
  if (oLat == null || oLon == null) return null;
  const pLat = Number(pos.lat), pLon = Number(pos.lon);
  const hasPos = Number.isFinite(pLat) && Number.isFinite(pLon);
  // Home map: the real SimBrief OFP navlog route when the flight has one (no waypoint
  // labels or dots here - just the white route line). Only fall back to a great circle
  // when a flight genuinely has no OFP navlog stored.
  const ofpPts = flightMapRoutePoints({
    ref: f,
    origin: { lat: oLat, lon: oLon, iata: o.iata || null, icao: o.icao || null },
    dest: dLat != null && dLon != null
      ? { lat: dLat, lon: dLon, iata: d.iata || null, icao: d.icao || null }
      : null,
  }, { allowFallback: false });
  let routeCurve = ofpPts
    .map((p) => [Number(p.lat), Number(p.lon)])
    .filter(([la, lo]) => Number.isFinite(la) && Number.isFinite(lo));
  const routeHasOfp = routeCurve.length > 1;
  if (!routeHasOfp && dLat != null && dLon != null) {
    routeCurve = liveMapGreatCircle(oLat, oLon, dLat, dLon, 96);
  }
  const gcNm = dLat != null && dLon != null ? liveMapDistanceNm(oLat, oLon, dLat, dLon) : 0;
  const totalNm = routeCurve.length > 1 ? liveMapPolylineLengthNm(routeCurve) : gcNm;
  let lat = oLat, lon = oLon, frac = 0, heading = 0, airborne = false;

  if (f.status === 'completed') {
    frac = 1;
    if (routeCurve.length) [lat, lon] = liveMapCurveAt(routeCurve, 0.99);
    else if (dLat != null && dLon != null) { lat = dLat; lon = dLon; }
  } else if (f.status === 'live' && hasPos) {
    // The airplane icon follows the real in-game position (lat/lon), even on the ground
    // during pushback/taxi and when the pilot flies direct-to or deviates from the route.
    // The route line itself stays exactly as filed. The progress fraction only advances
    // once airborne - ground movement must never move the progress bar.
    lat = pLat; lon = pLon;
    const trackStatus = String(f.track?.status || '').toLowerCase();
    const og = pos.on_ground;
    const posGround = og === 1 || og === true || og === '1' || og === 'true';
    const posAir = og === 0 || og === false || og === '0' || og === 'false';
    const onGround = posGround || ['scheduled', 'boarding', 'taxi', 'on_stand'].includes(trackStatus)
      || (!posAir && !f.track?.off_utc && !['airborne', 'landed', 'in_block'].includes(trackStatus));
    airborne = !onGround;
    if (airborne) {
      if (routeCurve.length) frac = liveMapNearestCurveFrac(routeCurve, pLat, pLon);
      else frac = totalNm > 0 ? Math.max(0, Math.min(1, liveMapDistanceNm(oLat, oLon, pLat, pLon) / totalNm)) : 0;
    } else {
      frac = 0;
    }
  } else if (f.status === 'live') {
    // No live tracker position yet: stay at the last known position (or the departure
    // airport). Never fabricate movement along the route from the clock.
    const prev = (LIVE_MAP.flights || []).find((x) => Number(x.flightId) === Number(f.id));
    if (prev && Number.isFinite(Number(prev.lat)) && Number.isFinite(Number(prev.lon))) {
      lat = Number(prev.lat); lon = Number(prev.lon); frac = Number(prev.frac) || 0; heading = Number(prev.heading) || 0;
    } else {
      lat = oLat; lon = oLon; frac = 0;
    }
    airborne = false;
  } else if (routeCurve.length) {
    [lat, lon] = liveMapCurveAt(routeCurve, 0);
  }

  // Heading: live flights always use the tracker's actual heading (or keep the last
  // known actual heading if a sample is missing). Never rotate a live aircraft from
  // the planned route tangent. Only planned/completed flights use the route tangent.
  const exactPos = f.status === 'live' && hasPos;
  const posHeading = Number(pos.hdg);
  const prevHeading = (LIVE_MAP.flights || [])
    .filter((x) => Number(x.flightId) === Number(f.id) && Number.isFinite(Number(x.heading)))
    .map((x) => Number(x.heading))[0];
  if (f.status === 'live') {
    if (Number.isFinite(posHeading)) heading = posHeading;
    else if (Number.isFinite(prevHeading)) heading = prevHeading;
    else heading = 0;
  } else {
    if (routeCurve.length) {
      const a = liveMapCurveAt(routeCurve, Math.max(0, frac - 0.01));
      const b = liveMapCurveAt(routeCurve, Math.min(1, frac + 0.01));
      if (a && b && (a[0] !== b[0] || a[1] !== b[1])) {
        heading = liveMapBearing(a[0], a[1], b[0], b[1]);
      }
    }
    if (Number.isFinite(posHeading)) heading = posHeading;
  }

  const timingCode = ['on_time', 'delayed', 'late'].includes(f.timing?.code) ? f.timing.code : 'on_time';
  return {
    id: `f:${f.id}`,
    flightId: f.id,
    ref: f,
    flight: f.flight_number,
    callsign: f.callsign,
    reg: f.aircraft?.reg || '',
    type: f.aircraft?.type_icao || '',
    status: f.status,
    timing: timingCode,
    color: LIVE_MAP_TIMING_COLORS[timingCode] || LIVE_MAP_TIMING_COLORS.on_time,
    lat: Math.round(lat * 100000) / 100000,
    lon: Math.round(lon * 100000) / 100000,
    heading: Number.isFinite(heading) ? Math.round(heading * 10) / 10 : 0,
    frac,
    totalNm,
    routeHasOfp,
    airborne,
    actual: Boolean(f.status === 'live' && hasPos),
    curve: routeCurve,
    origin: { icao: o.icao || null, iata: o.iata || null, name: o.name || null, city: o.city || null, lat: oLat, lon: oLon },
    dest: dLat != null && dLon != null
      ? { icao: d.icao || null, iata: d.iata || null, name: d.name || null, city: d.city || null, lat: dLat, lon: dLon }
      : null,
    alt_ft: Number.isFinite(Number(pos.alt_ft)) ? Number(pos.alt_ft) : null,
    gs_kt: Number.isFinite(Number(pos.gs_kt)) ? Number(pos.gs_kt) : null,
    vertical_fpm: Number.isFinite(Number(pos.vs_fpm)) ? Number(pos.vs_fpm) : null,
  };
}

const LIVE_MAP_MAX_LIVE_FRAC = 0.998;
// Never let an active plane freeze on the Home map: if the tracker goes quiet, keep
// creeping forward at 2.5% of the route per hour (full route in ~40 hours).
const LIVE_MAP_MIN_FRAC_RATE = 0.025 / 3600000;
const LIVE_MAP_FRESH_MS = 20000;

function liveMapCurveHeading(points, frac) {
  if (!Array.isArray(points) || points.length < 2) return 0;
  const f = Math.max(0, Math.min(1, Number(frac) || 0));
  const a = liveMapCurveAt(points, Math.max(0, f - 0.004));
  const b = liveMapCurveAt(points, Math.min(1, f + 0.004));
  if (!a || !b || (a[0] === b[0] && a[1] === b[1])) return 0;
  return liveMapBearing(a[0], a[1], b[0], b[1]);
}

function liveMapPlaceAircraft(a) {
  if (!a) return;
  // Live flights always stay on the tracker position/heading. Only planned/completed
  // flights (no live tracker) use the route curve to place the icon.
  if (!a.actual && a.status !== 'live') {
    if (!Array.isArray(a.curve) || a.curve.length < 2) return;
    const f = Math.max(0, Math.min(1, Number(a.frac) || 0));
    const [lat, lon] = liveMapCurveAt(a.curve, f);
    a.lat = lat;
    a.lon = lon;
    a.heading = Math.round(liveMapCurveHeading(a.curve, f) * 10) / 10;
  }
  for (const marker of [a._marker, a._selectedMarker]) {
    if (!marker) continue;
    marker.setLatLng([a.lat, a.lon]);
    const svg = marker.getElement()?.querySelector('svg');
    if (svg) svg.style.transform = `rotate(${a.heading}deg)`;
  }
}

// Anchor each active plane to the live tracker position, then let it advance
// continuously along the route between polls. Position is monotonic forward: a
// backwards tracker jitter can never pull the icon backwards.
function liveMapPrepareAnimation(records, now) {
  // Exact tracker positions only: the map icon never dead-reckons or creeps along the
  // route. On the ground (pushback / taxi) it stays exactly where the tracker says.
  const nextSync = {};
  for (const a of records) {
    if (a.status !== 'live') continue;
    const track = a.ref?.track || {};
    const pos = track.position || {};
    nextSync[a.flightId] = {
      actual: Boolean(a.actual),
      lat: a.lat,
      lon: a.lon,
      at: now,
      heading: Number(a.heading) || 0,
      gs: Number.isFinite(Number(a.gs_kt)) ? Number(a.gs_kt) : 0,
      ground: pos.on_ground === 1 || pos.on_ground === true || pos.on_ground === '1',
    };
    liveMapPlaceAircraft(a);
  }
  LIVE_MAP.sync = nextSync;
}

function liveMapAnimationTick(ts) {
  LIVE_MAP.animRaf = 0;
  if (uiSuspended() || state.activeTab !== 'home' || !LIVE_MAP.map) return;
  if (ts - LIVE_MAP.animTs < 40) {
    LIVE_MAP.animRaf = requestAnimationFrame(liveMapAnimationTick);
    return;
  }
  LIVE_MAP.animTs = ts;
  let anyLive = false;
  for (const a of LIVE_MAP.flights) {
    if (a.status !== 'live') continue;
    anyLive = true;
    const cache = LIVE_MAP.sync[a.flightId];
    if (!cache) continue;
    if (a.actual) {
      // Pin to the exact receiver position; no extrapolation between polls.
      a.lat = cache.lat;
      a.lon = cache.lon;
      a.heading = Math.round((cache.heading || 0) * 10) / 10;
      liveMapPlaceAircraft(a);
    }
  }
  if (anyLive && state.activeTab === 'home' && !uiSuspended()) {
    LIVE_MAP.animRaf = requestAnimationFrame(liveMapAnimationTick);
  }
}

function ensureLiveMapAnimation() {
  // Positions are pinned to the exact tracker sample and refreshed on each poll, so
  // there is no continuous rAF loop burning CPU/GPU between polls.
  if (LIVE_MAP.animRaf) {
    cancelAnimationFrame(LIVE_MAP.animRaf);
    LIVE_MAP.animRaf = 0;
  }
}

function liveMapFiltered() {
  const filter = LIVE_MAP.statusFilter;
  if (filter === 'all') return LIVE_MAP.flights;
  return LIVE_MAP.flights.filter((a) => a.status === filter);
}

/* ---------- Leaflet + Protomaps map ----- */

function ensureFlightMap() {
  if (state.activeTab !== 'home' || !LIVE_MAP.inView || uiSuspended()) return LIVE_MAP.map;
  if (LIVE_MAP.map || !window.L) return LIVE_MAP.map;
  const el = $('#live-map');
  if (!el) return null;
  const map = L.map(el, {
    zoomControl: false,
    attributionControl: true,
    worldCopyJump: true,
    maxBounds: [[-85, -180], [85, 180]],
    maxBoundsViscosity: 1.0,
    minZoom: 1,
    maxZoom: 16,
    center: [47.46, 8.55],
    zoom: 5,
    zoomSnap: 1,
    zoomDelta: 1,
    wheelPxPerZoomLevel: 120,
    wheelDebounceTime: 100,
    // Match ElevateX / Leaflet defaults: keep zoom/fade animations and tile
    // loading behaviour so old tiles stay visible while dezoomed tiles render.
  });
  if (map.attributionControl) map.attributionControl.setPrefix(false);
  if (window.protomapsL && typeof protomapsL.leafletLayer === 'function') {
    LIVE_MAP.baseLayer = protomapsL.leafletLayer({
      url: FLIGHT_MAP_TILE_URL,
      flavor: 'black',
      lang: 'en',
      attribution: FLIGHT_MAP_ATTRIBUTION,
      maxDataZoom: 15,
    });
    LIVE_MAP.baseLayer.addTo(map);
  }
  LIVE_MAP.map = map;
  LIVE_MAP.routesLayer = L.layerGroup().addTo(map);
  LIVE_MAP.markersLayer = L.layerGroup().addTo(map);
  LIVE_MAP.selectedLayer = L.layerGroup().addTo(map);
  LIVE_MAP.timezoneLayer = L.layerGroup().addTo(map);
  try { el.style.background = '#1e1e1e'; } catch { /* ignore */ }
  map.on('zoomend', () => {
    // Welcome map is static: keep the route arcs/markers intact. The legacy live-map
    // helpers clear LIVE_MAP.routesLayer, which wiped the welcome routes after zoom.
    drawWelcomeTimezoneGrid(map);
  });
  map.on('click', () => {
    if (!LIVE_MAP.selectedId) return;
    LIVE_MAP.selectedId = null;
    renderLiveMapSide();
    drawFlightMapSelection();
    redrawFlightMap();
  });
  updateFlightMapMinZoom();
  if ('ResizeObserver' in window) {
    const ro = new ResizeObserver(() => {
      if (LIVE_MAP.map !== map) return;
      const sizeKey = `${el.clientWidth}x${el.clientHeight}`;
      if (sizeKey === LIVE_MAP.lastSize) return;
      LIVE_MAP.lastSize = sizeKey;
      try { map.invalidateSize(); } catch (e) { /* ignore */ }
      updateFlightMapMinZoom();
    });
    ro.observe(el);
    LIVE_MAP.resizeObserver = ro;
  }
  return map;
}

// Lock the map to the world bounds and never let it zoom out smaller than the map area.
function updateFlightMapMinZoom() {
  const map = LIVE_MAP.map;
  if (!map) return;
  const size = map.getSize();
  if (size.x < 20 || size.y < 20) return;
  const world = L.latLngBounds([[-85, -180], [85, 180]]);
  map.setMaxBounds(world);
  const fitZoom = map.getBoundsZoom(world, true);
  map.setMinZoom(fitZoom);
  if (map.getZoom() < fitZoom) map.setZoom(fitZoom);
}

async function ensureWeatherLayer() {
  if (LIVE_MAP.weatherLayer && Date.now() - LIVE_MAP.weatherFetchedAt < 5 * 60000) {
    return LIVE_MAP.weatherLayer;
  }
  const res = await fetch('https://api.rainviewer.com/public/weather-maps.json');
  if (!res.ok) throw new Error(`RainViewer HTTP ${res.status}`);
  const data = await res.json();
  const past = data?.radar?.past || [];
  const latest = past[past.length - 1];
  if (!latest || !latest.path) throw new Error('RainViewer returned no radar frames');
  const host = data.host || 'https://tilecache.rainviewer.com';
  if (LIVE_MAP.weatherLayer && LIVE_MAP.map) LIVE_MAP.map.removeLayer(LIVE_MAP.weatherLayer);
  LIVE_MAP.weatherLayer = L.tileLayer(`${host}${latest.path}/256/{z}/{x}/{y}/2/1_1.png`, {
    opacity: 0.62,
    zIndex: 5,
    maxNativeZoom: 7,
    maxZoom: 12,
    attribution: 'Radar &copy; RainViewer',
  });
  LIVE_MAP.weatherFetchedAt = Date.now();
  return LIVE_MAP.weatherLayer;
}

function applyFlightMapBase() {
  const map = LIVE_MAP.map;
  if (!map) return;
  try {
    const host = map.getContainer && map.getContainer();
    if (host) host.classList.toggle('map-satellite', Boolean(LIVE_MAP.showSatellite));
  } catch { /* ignore */ }
  if (LIVE_MAP.baseLayer && !map.hasLayer(LIVE_MAP.baseLayer)) LIVE_MAP.baseLayer.addTo(map);
  if (LIVE_MAP.showWeather && LIVE_MAP.weatherLayer) {
    if (map.hasLayer(LIVE_MAP.weatherLayer)) map.removeLayer(LIVE_MAP.weatherLayer);
    LIVE_MAP.weatherLayer.addTo(map);
  }
}

async function toggleFlightMapLayer(layer) {
  const map = LIVE_MAP.map;
  if (!map) return;
  if (layer === 'timezones') {
    LIVE_MAP.showTimezones = !LIVE_MAP.showTimezones;
    if (LIVE_MAP.timezoneLayer) {
      LIVE_MAP.timezoneLayer.clearLayers();
      if (LIVE_MAP.showTimezones) drawWelcomeTimezoneGrid(map);
    }
    updateLiveMapChrome();
    return;
  }
  if (layer === 'weather') {
    if (LIVE_MAP.showWeather) {
      LIVE_MAP.showWeather = false;
      if (LIVE_MAP.weatherLayer && map.hasLayer(LIVE_MAP.weatherLayer)) map.removeLayer(LIVE_MAP.weatherLayer);
      updateLiveMapChrome();
      return;
    }
    const btn = $('#map-weather-toggle');
    btn?.classList.add('is-loading');
    try {
      const wl = await ensureWeatherLayer();
      wl.addTo(map);
      LIVE_MAP.showWeather = true;
    } catch (e) {
      toast(`Weather layer unavailable: ${e.message}`);
    } finally {
      btn?.classList.remove('is-loading');
      updateLiveMapChrome();
    }
    return;
  }
}

/* ---------- Welcome static destination map: curved base-to-destination routes ---------- */

const WELCOME_BASES = {
  LSZH: { lat: 47.4647, lon: 8.5492, code: 'ZRH', name: 'Zurich Airport', city: 'Zurich' },
  LSGG: { lat: 46.2381, lon: 6.1089, code: 'GVA', name: 'Geneva Airport', city: 'Geneva' },
};

function welcomeBaseFor(flight) {
  const o = flight.origin || {};
  const icao = String(o.icao || '').toUpperCase();
  if (WELCOME_BASES[icao]) return { icao, ...WELCOME_BASES[icao] };
  const dLat = Number(o.lat), dLon = Number(o.lon);
  if (Number.isFinite(dLat) && Number.isFinite(dLon)) {
    let best = null, bestD = Infinity;
    Object.entries(WELCOME_BASES).forEach(([key, base]) => {
      const d = liveMapDistanceNm(dLat, dLon, base.lat, base.lon);
      if (d < bestD) { bestD = d; best = { icao: key, ...base }; }
    });
    if (best && bestD < 350) return best;
  }
  return { icao: 'LSZH', ...WELCOME_BASES.LSZH };
}

function welcomeRouteData() {
  const flights = (state.flights || []).map(withEffectiveStatus);
  const routes = new Map();
  const dests = new Map();
  let flightCount = 0;
  flights.forEach((f) => {
    if (!f || f.status === 'cancelled') return;
    const flown = f.status === 'completed';
    if (!flown) return;
    const d = f.dest || {};
    const dLat = Number(d.lat), dLon = Number(d.lon);
    const code = String(d.icao || d.iata || '').toUpperCase();
    if (!code || !Number.isFinite(dLat) || !Number.isFinite(dLon)) return;
    const base = welcomeBaseFor(f);
    const rkey = `${base.icao}>${code}`;
    const route = routes.get(rkey) || { base, dest: { code, iata: d.iata || code, city: d.city || d.name || '', name: d.name || d.city || code, tz: d.tz || '', country: String(d.country || '').toUpperCase(), lat: dLat, lon: dLon }, count: 0, flights: [] };
    route.count += 1;
    const flightDate = newsDateText(f.filed_etd_utc || f.etd_utc || '');
    route.flights.push({
      id: f.id, flight_number: f.flight_number || '', date: flightDate, recency: flightRecencyMs(f),
      reg: (f.aircraft && f.aircraft.reg) || '', pilot: (f.pilot && f.pilot.name) || '',
    });
    routes.set(rkey, route);
    const prevDest = dests.get(code) || route.dest;
    const recency = flightRecencyMs(f);
    const latest = (!prevDest.latestMs || recency >= prevDest.latestMs)
      ? { latestMs: recency, latestFlightId: f.id, latestFlightNumber: f.flight_number || '', latestDate: flightDate }
      : { latestMs: prevDest.latestMs, latestFlightId: prevDest.latestFlightId, latestFlightNumber: prevDest.latestFlightNumber, latestDate: prevDest.latestDate };
    dests.set(code, { ...route.dest, ...prevDest, ...latest, count: (prevDest.count || 0) + 1 });
    flightCount += 1;
  });
  return { routes: [...routes.values()], dests: [...dests.values()], flightCount };
}

function mapAirportTooltipHtml(info) {
  const name = info.name || info.city || info.code || '';
  const code = String(info.code || '').toUpperCase();
  const iata = String(info.iata || '').toUpperCase();
  const swiss = code.startsWith('LS') || String(info.country || '').toUpperCase() === 'CH';
  const cc = String(info.country || '').toLowerCase();
  const flag = (!swiss && /^[a-z]{2}$/.test(cc))
    ? `<img class="airport-map-flag" src="https://flagcdn.com/w40/${cc}.png" alt="${esc(info.country)}" loading="lazy" referrerpolicy="no-referrer" />`
    : '';
  const icon = swiss
    ? `<span class="airport-map-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z" fill="currentColor"/></svg></span>`
    : (flag || `<span class="airport-map-icon is-pin"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21s7-6.1 7-11a7 7 0 1 0-14 0c0 4.9 7 11 7 11Z"/><circle cx="12" cy="10" r="2.4" fill="currentColor" stroke="none"/></svg></span>`);
  const codes = [iata, code].filter(Boolean).join(' / ');
  return `<div class="airport-map-tip"><div class="airport-map-name">${esc(name)}</div><div class="airport-map-codes">${icon}<span>${esc(codes)}</span></div></div>`;
}

function bindAirportTooltip(marker, info) {
  marker.bindTooltip(mapAirportTooltipHtml(info), {
    direction: 'top', offset: [0, -10], className: 'airport-tip', opacity: 1, interactive: false,
  });
  marker.on('click', () => {
    const fid = Number(info.latestFlightId || 0);
    if (fid) openFlightRecap(fid, 'home');
  });
}

// Curved flight-map arcs: a quadratic B?zier bowed toward the pole so every route
// visibly climbs away from the base and comes back down into the destination.
function welcomeRouteArc(lat1, lon1, lat2, lon2, steps = 64) {
  let l2 = lon2;
  if (l2 - lon1 > 180) l2 -= 360;
  else if (lon1 - l2 > 180) l2 += 360;
  const dx = l2 - lon1;
  const dy = lat2 - lat1;
  const len = Math.hypot(dx, dy) || 0.001;
  // Perpendicular in lat/lon space, flipped so the bow goes north/upward.
  let px = -dy / len;
  let py = dx / len;
  if (py < 0 || (Math.abs(py) < 0.05 && px < 0)) { px = -px; py = -py; }
  const lift = Math.min(14, Math.max(0.4, len * 0.19));
  const ctrlLat = (lat1 + lat2) / 2 + py * lift;
  const ctrlLon = (lon1 + l2) / 2 + px * lift;
  const pts = [];
  for (let i = 0; i <= steps; i += 1) {
    const u = i / steps;
    const v = 1 - u;
    let lon = v * v * lon1 + 2 * v * u * ctrlLon + u * u * l2;
    if (lon > 180) lon -= 360;
    else if (lon < -180) lon += 360;
    pts.push([v * v * lat1 + 2 * v * u * ctrlLat + u * u * lat2, lon]);
  }
  return pts;
}

function welcomeRouteTooltipHtml(route) {
  const flights = (Array.isArray(route.flights) ? route.flights : [])
    .slice()
    .sort((a, b) => Number(b.recency || 0) - Number(a.recency || 0) || Number(b.id || 0) - Number(a.id || 0));
  const items = flights.map((fl) => {
    const meta = [fl.reg, fl.pilot, fl.date].filter(Boolean).join(' \u00b7 ');
    return `<button type="button" class="wrt-flight" data-welcome-flight="${esc(fl.id)}" title="Open the Flight recap for ${esc(fl.flight_number || 'this flight')}"><b>${esc(fl.flight_number || 'Flight')}</b><span class="wrt-meta">${esc(meta)}</span><em class="wrt-open">Flight recap \u2192</em></button>`;
  }).join('');
  return `<div class="wrt"><div class="wrt-head">${esc(route.base.code)} \u2192 ${esc(route.dest.iata || route.dest.code)} <span>${route.count} flight${route.count === 1 ? '' : 's'}</span></div><div class="wrt-list">${items}</div></div>`;
}

function welcomeRouteHoverHtml(route) {
  const base = route.base || {};
  const dest = route.dest || {};
  const baseCode = String(base.code || base.icao || '').toUpperCase();
  const destCode = String(dest.iata || dest.code || '').toUpperCase();
  const baseCity = base.city || base.name || '';
  const destCity = dest.city || dest.name || '';
  let distanceNm = NaN;
  if (Number.isFinite(Number(base.lat)) && Number.isFinite(Number(base.lon))
      && Number.isFinite(Number(dest.lat)) && Number.isFinite(Number(dest.lon))) {
    distanceNm = Math.round(liveMapDistanceNm(Number(base.lat), Number(base.lon), Number(dest.lat), Number(dest.lon)));
  }
  const distanceTxt = Number.isFinite(distanceNm) ? `${distanceNm.toLocaleString('en-US')} nm` : '';
  const count = Number(route.count) || 0;
  const swapIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8h14m0 0-4-4m4 4-4 4M20 16H6m0 0 4-4m-4 4 4 4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  return `<div class="wrh">
    <div class="wrh-top">
      <div class="wrh-end left"><b>${esc(baseCode)}</b><span>${esc(baseCity)}</span></div>
      <span class="wrh-swap" aria-hidden="true">${swapIcon}</span>
      <div class="wrh-end right"><b>${esc(destCode)}</b><span>${esc(destCity)}</span></div>
    </div>
    <div class="wrh-divider"></div>
    <div class="wrh-stats">
      <span><b>${count}</b> flight${count === 1 ? '' : 's'}</span>
      <strong>${esc(distanceTxt)}</strong>
    </div>
    <div class="wrh-cta">Click to show these flights</div>
  </div>`;
}

function openWelcomeRouteModal(route) {
  const modal = $('#welcome-route-modal');
  if (!modal || !route) return;
  const base = route.base || {};
  const dest = route.dest || {};
  const title = $('#welcome-route-title');
  const sub = $('#welcome-route-sub');
  const list = $('#welcome-route-list');
  const destCode = dest.iata || dest.code || '';
  const destName = dest.name || dest.city || dest.code || '';
  if (title) title.textContent = `${base.code || ''} \u2192 ${destCode}`;
  if (sub) sub.textContent = `${base.name || base.city || base.code || ''} to ${destName} \u00b7 ${route.count} completed flight${route.count === 1 ? '' : 's'}`;
  if (list) list.innerHTML = welcomeRouteTooltipHtml(route);
  modal.classList.remove('hidden');
}

function closeWelcomeRouteModal() {
  $('#welcome-route-modal')?.classList.add('hidden');
}

function drawWelcomeRoutesMap() {
  const map = ensureFlightMap();
  if (!map) return;
  const data = welcomeRouteData();
  LIVE_MAP.welcomeDests = data.dests;
  const sig = JSON.stringify([data.routes.map((r) => [
    r.base.icao, r.dest.code, r.count,
    r.flights.map((x) => [x.id, x.flight_number, x.date, x.reg, x.pilot]),
  ]), data.dests.length]);
  if (sig !== LIVE_MAP.welcomeSig) {
    LIVE_MAP.welcomeSig = sig;
    LIVE_MAP.routesLayer.clearLayers();
    LIVE_MAP.markersLayer.clearLayers();
    LIVE_MAP.selectedLayer.clearLayers();
    const points = [];
    data.routes.forEach((r) => {
      const curve = welcomeRouteArc(r.base.lat, r.base.lon, r.dest.lat, r.dest.lon, 64);
      const baseStyle = {
        // ElevateX-style neutral light arcs; airport dots stay SWISS red.
        color: '#cfd4da', weight: Math.min(2.1, 1 + r.count * 0.15), opacity: Math.min(0.76, 0.4 + r.count * 0.08),
        lineCap: 'round', lineJoin: 'round', interactive: true,
      };
      const hoverStyle = {
        color: '#ff2d2d', weight: Math.max(2.2, baseStyle.weight + 0.6), opacity: 1,
        lineCap: 'round', lineJoin: 'round', interactive: true,
      };
      const line = L.polyline(curve, baseStyle).addTo(LIVE_MAP.routesLayer);
      line.bindTooltip(welcomeRouteHoverHtml(r), {
        sticky: true, direction: 'top', offset: [0, -10], className: 'welcome-route-hover-tip', opacity: 1, interactive: false,
      });
      line.on('mouseover', () => {
        line.setStyle(hoverStyle);
        try { line.bringToFront(); } catch { /* ignore */ }
      });
      line.on('mouseout', () => {
        line.setStyle(baseStyle);
      });
      line.on('click', (ev) => {
        if (ev && ev.originalEvent) L.DomEvent.stopPropagation(ev);
        openWelcomeRouteModal(r);
      });
      curve.forEach((pt) => points.push(pt));
    });
    Object.entries(WELCOME_BASES).forEach(([icao, base]) => {
      const info = { code: icao, iata: base.code, name: base.name, city: base.city || '', role: 'SWISS home base', tz: 'Europe/Zurich', country: 'CH' };
      const marker = L.circleMarker([base.lat, base.lon], {
        radius: 3.6, color: '#210708', weight: 0.8, fillColor: '#B40004', fillOpacity: 1,
      }).addTo(LIVE_MAP.markersLayer);
      bindAirportTooltip(marker, info);
    });
    data.dests.forEach((dest) => {
      // Zurich and Geneva already have their dark-red base marker: never draw a grey
      // destination dot inside/overlapping them.
      if (WELCOME_BASES[String(dest.code || '').toUpperCase()]) return;
      const info = {
        code: dest.code, iata: dest.iata || dest.code, name: dest.name || dest.city || dest.code,
        city: dest.city || '', tz: dest.tz || '', country: dest.country || '', count: dest.count || 0,
        latestFlightId: dest.latestFlightId, latestFlightNumber: dest.latestFlightNumber,
        latestDate: dest.latestDate,
      };
      const marker = L.circleMarker([dest.lat, dest.lon], {
        radius: 3.6, color: '#210708', weight: 0.8, fillColor: '#B40004', fillOpacity: 1,
      }).addTo(LIVE_MAP.markersLayer);
      bindAirportTooltip(marker, info);
    });
    // Keep the default view focused on Zurich/Switzerland. Users can zoom out to
    // see the full destination network; we do not auto-fit to all routes on load.
  }
  drawWelcomeTimezoneGrid(map);
}

function drawWelcomeTimezoneGrid(map) {
  if (!LIVE_MAP.timezoneLayer) return;
  LIVE_MAP.timezoneLayer.clearLayers();
  if (!LIVE_MAP.showTimezones) return;
  for (let lon = -180; lon <= 180; lon += 15) {
    const offset = Math.round(lon / 15);
    const label = offset === 0 ? 'UTC' : `UTC${offset > 0 ? '+' : ''}${offset}`;
    L.polyline([[-80, lon], [80, lon]], {
      color: 'rgba(225,235,245,0.2)', weight: 1, dashArray: '4 6', interactive: false,
    }).addTo(LIVE_MAP.timezoneLayer);
    [0, 55].forEach((lat) => {
      L.marker([lat, lon], {
        icon: L.divIcon({ className: 'map-tz-label', html: `<span>${esc(label)}</span>`, iconSize: [48, 14], iconAnchor: [24, 7] }),
        interactive: false, keyboard: false,
      }).addTo(LIVE_MAP.timezoneLayer);
    });
  }
}

function mapTipPair(a, b) {
  const first = String(a ?? '').trim();
  const second = String(b ?? '').trim();
  const swap = Boolean(second && second !== first);
  return `<span class="tip-pair${swap ? ' two' : ''}"><span>${esc(first)}</span>${swap ? `<span>${esc(second)}</span>` : ''}</span>`;
}

function flightMapTipHtml(a) {
  const o = a.origin, d = a.dest;
  const orig = o?.iata || o?.icao || '';
  const dest = d?.iata || d?.icao || '';
  const time = showTime(a.ref.etd_utc, a.ref.origin?.tz || 'UTC');
  const ac = a.ref?.aircraft || {};
  const typeTxt = String(ac.type_icao || ac.type_name || '').trim().toUpperCase();
  const statusLine = [STATUS_LABEL[a.status] || a.status, a.ref.timing?.label || ''].filter(Boolean).join(' · ');
  const altLine = [statusLine, a.alt_ft != null ? liveMapAltitudeText(a) : ''].filter(Boolean).join(' · ');
  const gs = Number(a.gs_kt), hdg = Number(a.heading), vs = Number(a.vertical_fpm);
  const motion = [];
  if (Number.isFinite(gs)) motion.push(`GS ${Math.round(gs)} kt`);
  if (Number.isFinite(hdg)) motion.push(`HDG ${String(Math.round(hdg) % 360).padStart(3, '0')}°`);
  if (Number.isFinite(vs)) motion.push(`VS ${vs > 0 ? '+' : ''}${Math.round(vs)} fpm`);
  const motionLine = [statusLine, ...motion].filter(Boolean).join(' · ');
  return `<b>${mapTipPair(a.flight, a.callsign)}</b>${a.reg ? ` <span class="mono">${mapTipPair(a.reg, typeTxt)}</span>` : ''}`
    + `<span>${orig && dest ? `${esc(orig)} &rarr; ${esc(dest)}` : 'N/A'}${time ? ` &middot; ${esc(time)}` : ''}</span>`
    + `<small>${mapTipPair(altLine, motionLine)}</small>`;
}

// White airliner silhouette with a red stripe on the tail/rudder (no outline).
// Optional `label` HTML (callsign / flight level + trend arrow / speed / squawk) rides inside the
// icon box, so it stays glued to the aircraft and moves with the marker — no extra layer or DOM node.
function flightMapPlaneIcon(a, { size = 24, selected = false, label = '' } = {}) {
  const html = `<div class="fmap-plane fmap-${a.status}${selected ? ' is-selected' : ''}">`
    + `<svg viewBox="0 0 24 24" width="${size}" height="${size}" aria-hidden="true" style="transform:rotate(${Number(a.heading) || 0}deg)">`
    + '<path class="fp-body" d="M12 0.9c1.05 0 1.7 1.45 1.7 3.7v4.25l8.9 5.3v2.15l-8.9-2.65v5.15l2.65 1.9v1.8L12 21.45l-4.35 1.05v-1.8l2.65-1.9v-5.15L1.4 16.3v-2.15l8.9-5.3V4.6C10.3 2.35 10.95 0.9 12 0.9z"/>'
    + '<path class="fp-tail" d="M8.85 20.05 12 18.9l3.15 1.15 1.35 1.75-4.5-.75-4.5.75z"/>'
    + '</svg>'
    + (label || '')
    + '</div>';
  return L.divIcon({
    className: 'fmap-icon',
    html,
    iconSize: [size, size],
    iconAnchor: [size / 2, size / 2],
  });
}

function flightMapHexRgb(hex) {
  const h = String(hex || '').replace('#', '');
  if (h.length !== 6) return [255, 255, 255];
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

// Altitude colour ramp for the flown trail (low red/amber -> green -> blue -> purple).
function flightMapAltColor(alt) {
  const a = Number(alt);
  if (!Number.isFinite(a)) return '#9aa5ad';
  const stops = FLIGHT_MAP_ALT_STOPS;
  if (a <= stops[0][0]) return stops[0][1];
  if (a >= stops[stops.length - 1][0]) return stops[stops.length - 1][1];
  for (let i = 1; i < stops.length; i += 1) {
    const [a0, c0] = stops[i - 1], [a1, c1] = stops[i];
    if (a <= a1) {
      const t = (a - a0) / (a1 - a0);
      const r0 = flightMapHexRgb(c0), r1 = flightMapHexRgb(c1);
      const mix = r0.map((v, idx) => Math.round(v + (r1[idx] - v) * t));
      return `rgb(${mix[0]},${mix[1]},${mix[2]})`;
    }
  }
  return stops[stops.length - 1][1];
}

// Split a route point list into segments that do not cross the antimeridian.
function flightMapArcSegments(points) {
  const segments = [];
  let current = [];
  let prevLon = null;
  for (const p of points) {
    const lat = Array.isArray(p) ? p[0] : p.lat;
    const lon = Array.isArray(p) ? p[1] : p.lon;
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
    if (prevLon !== null && Math.abs(lon - prevLon) > 180) {
      if (current.length > 1) segments.push(current);
      current = [];
    }
    current.push([lat, lon]);
    prevLon = lon;
  }
  if (current.length > 1) segments.push(current);
  return segments;
}

// Route of a flight: the whole SimBrief OFP navlog through its waypoints when available,
// otherwise a great-circle fallback between origin and destination.
function flightMapRoutePoints(a, { allowFallback = true } = {}) {
  const f = a.ref || {};
  const o = a.origin, d = a.dest;
  const fixes = f.ofp_plan && Array.isArray(f.ofp_plan.fixes) ? f.ofp_plan.fixes : [];
  const airportIds = new Set([o?.iata, o?.icao, d?.iata, d?.icao]
    .filter(Boolean).map((v) => String(v).toUpperCase()));
  const valid = fixes
    .map((x) => {
      const id = String(x.id || '');
      return {
        lat: Number(x.lat), lon: Number(x.lon), id, via: x.via || '', st: x.st || '',
        airport: airportIds.has(id.toUpperCase()),
      };
    })
    .filter((x) => Number.isFinite(x.lat) && Number.isFinite(x.lon) && x.lat !== 0 && x.lon !== 0);
  if (valid.length >= 2) {
    const pts = [];
    if (o && liveMapDistanceNm(o.lat, o.lon, valid[0].lat, valid[0].lon) > 2) {
      pts.push({ lat: o.lat, lon: o.lon, id: o.iata || o.icao || '', airport: true });
    }
    for (const wp of valid) pts.push(wp);
    const last = valid[valid.length - 1];
    if (d && liveMapDistanceNm(d.lat, d.lon, last.lat, last.lon) > 2) {
      pts.push({ lat: d.lat, lon: d.lon, id: d.iata || d.icao || '', airport: true });
    }
    return pts;
  }
  if (!allowFallback || !o || !d) return [];
  return liveMapGreatCircle(o.lat, o.lon, d.lat, d.lon, 72).map(([lat, lon]) => ({ lat, lon }));
}

function addFlightMapRoute(layer, points, options) {
  for (const seg of flightMapArcSegments(points)) {
    L.polyline(seg, options).addTo(layer);
  }
}

function addFlightMapWaypoints(layer, points, { labelled = false, map = null } = {}) {
  const fixPts = points.filter((p) => !p.airport && p.id);
  if (!fixPts.length) return;
  const zoom = map ? map.getZoom() : 2;
  const showAll = labelled && zoom >= 4;
  const labelEvery = Math.max(1, Math.ceil(fixPts.length / 7));
  fixPts.forEach((wp, idx) => {
    const isKey = idx === 0 || idx === fixPts.length - 1 || /TOC|TOD/i.test(wp.id) || idx % labelEvery === 0;
    const showLabel = labelled && (showAll || isKey);
    const cm = L.circleMarker([wp.lat, wp.lon], {
      radius: showLabel ? 2.1 : (labelled ? 1.6 : 1.25),
      color: 'rgba(6,12,18,0.85)',
      weight: 0.8,
      fillColor: '#ffffff',
      fillOpacity: 1,
      interactive: labelled,
    });
    if (labelled) {
      cm.bindTooltip(
        `${esc(wp.id)}${wp.via ? ` <span class="fmap-wp-via">${esc(wp.via)}</span>` : ''}`,
        { permanent: showLabel, direction: 'top', offset: [0, -4], className: 'fmap-waypoint-tip', opacity: 1 },
      );
    }
    cm.addTo(layer);
  });
}

// Waypoint triangles + names (and airway/procedure labels) along the selected route,
// like a flight-tracker route display.
function addSelectedFlightWaypoints(layer, pts, map) {
  if (!map) return;
  const fixes = pts.filter((p) => !p.airport && p.id);
  if (!fixes.length) return;
  const zoom = map.getZoom();
  const showAll = zoom >= 4;
  const labelEvery = Math.max(1, Math.ceil(fixes.length / 10));
  fixes.forEach((wp, idx) => {
    const isKey = idx === 0 || idx === fixes.length - 1 || /TOC|TOD/i.test(wp.id) || idx % labelEvery === 0;
    const showLabel = showAll || isKey;
    const marker = L.marker([wp.lat, wp.lon], {
      icon: L.divIcon({
        className: 'fmap-wp-icon',
        html: '<svg viewBox="0 0 8 8" width="8" height="8" aria-hidden="true"><path d="M4 0.7 7.4 7.1H0.6Z" fill="#aeb8c0" stroke="#0b1117" stroke-width="0.8"/></svg>',
        iconSize: [8, 8],
        iconAnchor: [4, 4],
      }),
      interactive: true,
      keyboard: false,
      zIndexOffset: 300,
    });
    marker.bindTooltip(
      `${esc(wp.id)}${wp.via ? ` \u00b7 ${esc(wp.via)}` : ''}`,
      { permanent: showLabel, direction: 'top', offset: [0, -6], className: 'fmap-waypoint-tip', opacity: 1 },
    );
    marker.addTo(layer);
  });
  // Airway / procedure labels along consecutive fixes using the same via.
  const groups = [];
  let current = null;
  for (const p of pts) {
    if (!p.id || p.airport) continue;
    const via = String(p.via || '').trim();
    if (!via || via.toUpperCase() === 'DCT') { current = null; continue; }
    if (!current || current.via !== via) { current = { via, pts: [p] }; groups.push(current); }
    else current.pts.push(p);
  }
  for (const g of groups) {
    if (g.pts.length < 2) continue;
    if (zoom < 3 && g.pts.length < 4) continue;
    const a = g.pts[0], b = g.pts[g.pts.length - 1];
    const mid = [(a.lat + b.lat) / 2, (a.lon + b.lon) / 2];
    L.marker(mid, {
      icon: L.divIcon({
        className: 'fmap-via-icon',
        html: `<span>${esc(g.via)}</span>`,
        iconSize: [44, 14],
        iconAnchor: [22, 7],
      }),
      interactive: false,
      keyboard: false,
      zIndexOffset: 250,
    }).addTo(layer);
  }
}

async function ensureFlightMapTrail(flightId, { force = false } = {}) {
  if (!flightId) return;
  const key = String(flightId);
  const cached = LIVE_MAP.trailCache[key];
  if (!force && cached && Date.now() - cached.at < 12000) return;
  if (LIVE_MAP.trailPending[key]) return;
  LIVE_MAP.trailPending[key] = true;
  try {
    const data = await api(`/api/flights/${key}/track`);
    LIVE_MAP.trailCache[key] = { at: Date.now(), points: Array.isArray(data.points) ? data.points : [] };
  } catch (e) {
    LIVE_MAP.trailCache[key] = { at: Date.now(), points: [] };
  } finally {
    delete LIVE_MAP.trailPending[key];
  }
  if (LIVE_MAP.selectedId === `f:${key}`) {
    drawFlightMapSelection();
    renderLiveMapSelected();
  }
  if (state.activeTab === 'livemap') {
    try { updateLiveTab(); } catch { /* ignore */ }
  }
  if (state.activeTab === 'rotation' && Number(state.selectedId) === Number(key)) {
    try { renderWatch(); } catch (e) { /* ignore */ }
  }
  if (state.activeTab === 'myflight' && Number(pickMyFlight()?.id) === Number(key)) {
    try {
      const mf = pickMyFlight();
      if (mf) updateMyFlightRouteMap(mf);
    } catch (e) { /* ignore */ }
  }
}

function flightMapSimpleCurve(a) {
  if (Array.isArray(a?.curve) && a.curve.length > 1) {
    return a.curve.map(([lat, lon]) => ({ lat, lon }));
  }
  const o = a?.origin, d = a?.dest;
  if (!o || !d) return [];
  const lat1 = Number(o.lat), lon1 = Number(o.lon), lat2 = Number(d.lat), lon2 = Number(d.lon);
  if (![lat1, lon1, lat2, lon2].every(Number.isFinite)) return [];
  return liveMapGreatCircle(lat1, lon1, lat2, lon2, 96).map(([lat, lon]) => ({ lat, lon }));
}

function addHomeAirportMarker(layer, ap, seen) {
  if (!ap) return;
  const lat = Number(ap.lat), lon = Number(ap.lon);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
  const key = `${lat.toFixed(3)},${lon.toFixed(3)}`;
  if (seen.has(key)) return;
  seen.add(key);
  // Grey circle with a small red dot inside: departure / arrival marker.
  L.circleMarker([lat, lon], {
    radius: 5, stroke: false, fill: true, fillColor: '#8b9299', fillOpacity: 0.95, interactive: false,
  }).addTo(layer);
  L.circleMarker([lat, lon], {
    radius: 2.0, stroke: false, fill: true, fillColor: '#e60005', fillOpacity: 1, interactive: false,
  }).addTo(layer);
}

function redrawFlightMapWaypoints() {
  const map = LIVE_MAP.map;
  const layer = LIVE_MAP.routesLayer;
  if (!map || !layer) return;
  layer.clearLayers();
  const flights = liveMapFiltered();
  const seenAirports = new Set();
  // Only the selected flight's own SimBrief OFP route is drawn — never another
  // flight's route or a route snap for the aircraft icon.
  const selected = LIVE_MAP.selectedId
    ? LIVE_MAP.flights.find((x) => x.id === LIVE_MAP.selectedId)
    : null;
  if (selected) {
    const pts = flightMapSimpleCurve(selected);
    if (pts.length > 1) {
      addFlightMapRoute(layer, pts, {
        color: '#ffffff', weight: 1.5, opacity: 0.78,
        lineCap: 'round', lineJoin: 'round', interactive: false,
      });
    }
  }
  for (const a of flights) {
    addHomeAirportMarker(layer, a.origin, seenAirports);
    addHomeAirportMarker(layer, a.dest, seenAirports);
  }
}

function drawFlightMapSelection() {
  redrawFlightMapWaypoints();
  for (const x of LIVE_MAP.flights) {
    x._selectedMarker = null;
    x._selectedHalo = null;
  }
  const map = LIVE_MAP.map;
  if (!map || !LIVE_MAP.selectedLayer) return;
  const layer = LIVE_MAP.selectedLayer;
  layer.clearLayers();
  const a = LIVE_MAP.selectedId ? LIVE_MAP.flights.find((x) => x.id === LIVE_MAP.selectedId) : null;
  if (!a) return;
  const o = a.origin, d = a.dest;
  const trailEntry = LIVE_MAP.trailCache[String(a.flightId)];
  const trailPts = (trailEntry?.points || []).filter((p) => Number.isFinite(Number(p.lat)) && Number.isFinite(Number(p.lon)));

  // Altitude-coloured flown trail from the tracker snapshots (low red/amber -> high purple).
  if (trailPts.length > 1) {
    const maxPts = 420;
    const step = Math.max(1, Math.ceil(trailPts.length / maxPts));
    const sampled = [];
    for (let i = 0; i < trailPts.length; i += step) sampled.push(trailPts[i]);
    if (sampled[sampled.length - 1] !== trailPts[trailPts.length - 1]) sampled.push(trailPts[trailPts.length - 1]);
    for (let i = 1; i < sampled.length; i += 1) {
      const p1 = sampled[i - 1], p2 = sampled[i];
      const lat1 = Number(p1.lat), lon1 = Number(p1.lon), lat2 = Number(p2.lat), lon2 = Number(p2.lon);
      if (![lat1, lon1, lat2, lon2].every(Number.isFinite)) continue;
      const alt1 = Number(p1.alt_ft), alt2 = Number(p2.alt_ft);
      const alt = Number.isFinite(alt1) && Number.isFinite(alt2)
        ? (alt1 + alt2) / 2
        : (Number.isFinite(alt1) ? alt1 : (Number.isFinite(alt2) ? alt2 : null));
      L.polyline([[lat1, lon1], [lat2, lon2]], {
        color: flightMapAltColor(alt), weight: 3, opacity: 0.95,
        lineCap: 'round', lineJoin: 'round', interactive: false,
      }).addTo(layer);
    }
  }

  if (o) {
    L.circleMarker([o.lat, o.lon], {
      radius: 5, color: '#ffffff', weight: 2, fillColor: '#07111a', fillOpacity: 1,
    }).addTo(layer).bindTooltip(o.iata || o.icao || '', {
      permanent: true, direction: 'top', offset: [0, -6], className: 'fmap-airport-tip',
    });
  }
  if (d) {
    L.circleMarker([d.lat, d.lon], {
      radius: 5, color: '#ffffff', weight: 2, fillColor: '#07111a', fillOpacity: 1,
    }).addTo(layer).bindTooltip(d.iata || d.icao || '', {
      permanent: true, direction: 'bottom', offset: [0, 6], className: 'fmap-airport-tip',
    });
  }

  // The selected plane highlight is applied to the single cached marker in redrawFlightMap
  // so there is never a second ghost plane drawn on top of the moving aircraft.
}

function redrawFlightMap() {
  const map = ensureFlightMap();
  if (!map) return;
  const flights = liveMapFiltered();
  const selected = LIVE_MAP.selectedId
    ? LIVE_MAP.flights.find((x) => x.id === LIVE_MAP.selectedId)
    : null;
  if (!LIVE_MAP.markerCache) LIVE_MAP.markerCache = new Map();
  const keep = new Set(flights.map((a) => String(a.id)));
  for (const [id, marker] of Array.from(LIVE_MAP.markerCache.entries())) {
    if (keep.has(id)) continue;
    try { LIVE_MAP.markersLayer.removeLayer(marker); } catch { /* ignore */ }
    LIVE_MAP.markerCache.delete(id);
  }
  for (const a of flights) {
    const key = String(a.id);
    const live = a.status === 'live';
    const isSel = Boolean(selected && selected.id === a.id);
    const size = isSel ? 32 : (live ? 27 : 23);
    const iconKey = `${size}:${live ? 1 : 0}:${isSel ? 1 : 0}`;
    let marker = LIVE_MAP.markerCache.get(key);
    if (!marker) {
      marker = L.marker([a.lat, a.lon], {
        icon: flightMapPlaneIcon(a, { size, selected: isSel }),
        zIndexOffset: isSel ? 2000 : (live ? 1000 : 500),
        riseOnHover: true,
        keyboard: false,
      });
      marker.bindTooltip(flightMapTipHtml(a), {
        direction: 'top', offset: [0, -(size / 2 + 2)], opacity: 1, className: 'fmap-tip',
      });
      marker.on('click', () => liveMapPick(a.id, { center: false }));
      marker.on('tooltipopen', () => {
        if (marker._record) marker.setTooltipContent(flightMapTipHtml(marker._record));
      });
      marker.on('tooltipclose', () => {
        if (marker._record) marker.setTooltipContent(flightMapTipHtml(marker._record));
      });
      marker.addTo(LIVE_MAP.markersLayer);
      marker._iconKey = iconKey;
      LIVE_MAP.markerCache.set(key, marker);
    } else {
      // Update the same marker in place: never clear/recreate every poll, so the plane
      // glides to the new position instead of vanishing and reappearing.
      marker.setLatLng([a.lat, a.lon]);
      marker.setZIndexOffset(isSel ? 2000 : (live ? 1000 : 500));
      if (marker._iconKey !== iconKey) {
        marker.setIcon(flightMapPlaneIcon(a, { size, selected: isSel }));
        marker._iconKey = iconKey;
      } else {
        const svg = marker.getElement()?.querySelector('svg');
        if (svg) svg.style.transform = `rotate(${Number(a.heading) || 0}deg)`;
      }
      // Do not rebuild the tooltip while it is open: its value pairs cross-fade on hover.
      if (!(typeof marker.isTooltipOpen === 'function' && marker.isTooltipOpen())) {
        marker.setTooltipContent(flightMapTipHtml(a));
      }
    }
    marker._record = a;
    a._marker = marker;
  }
  LIVE_MAP.selectedMarker = null;
  LIVE_MAP.selectedMarkerFlight = selected ? selected.id : null;
  const selKey = selected
    ? `${selected.id}:${selected.routeHasOfp}:${selected.curve?.length || 0}`
    : '';
  if (selKey !== LIVE_MAP.selKey) {
    LIVE_MAP.selKey = selKey;
    drawFlightMapSelection();
  }
  if (selected) ensureFlightMapTrail(selected.flightId);
  if (!LIVE_MAP.fitted && LIVE_MAP.flights.length) {
    LIVE_MAP.fitted = true;
    fitFlightMap({ animate: false });
  }
}

function fitFlightMap({ animate = true } = {}) {
  const map = LIVE_MAP.map;
  if (!map) return;
  const points = [];
  for (const a of LIVE_MAP.flights) {
    const route = flightMapRoutePoints(a);
    if (route.length) route.forEach((p) => points.push([p.lat, p.lon]));
    else if (a.origin) points.push([a.origin.lat, a.origin.lon]);
  }
  if (!points.length) {
    map.setView([26, 6], 2, { animate });
    return;
  }
  const bounds = L.latLngBounds(points);
  if (bounds.getNorth() - bounds.getSouth() < 0.2 && bounds.getEast() - bounds.getWest() < 0.2) {
    map.setView(points[0], 5, { animate });
  } else {
    map.fitBounds(bounds.pad(0.12), { maxZoom: 6, animate });
  }
}

/* ---------- Side panel: list, selected flight, search ----- */

function liveMapAltitudeText(a) {
  const alt = Number(a.alt_ft);
  if (a.alt_ft == null || !Number.isFinite(alt)) return '\u2014';
  return `${Math.round(alt).toLocaleString('en-US')} ft`;
}

function mapHm(iso, tz) {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '--';
  try {
    return new Intl.DateTimeFormat('en-GB', { timeZone: tz || 'UTC', hour: '2-digit', minute: '2-digit', hour12: false }).format(d);
  } catch { return fmtZulu(iso).replace('Z', ''); }
}

function mapTzOffset(tz, iso) {
  try {
    const d = iso ? new Date(iso) : new Date();
    if (Number.isNaN(d.getTime())) return '';
    const parts = new Intl.DateTimeFormat('en-US', { timeZone: tz || 'UTC', timeZoneName: 'longOffset' }).formatToParts(d);
    const name = (parts.find((p) => p.type === 'timeZoneName') || {}).value || '';
    return name.replace('GMT', 'UTC');
  } catch { return ''; }
}

function mapScheduledArrivalIso(f) {
  if (f.filed_eta_utc) return f.filed_eta_utc;
  const dep = Date.parse(f.filed_etd_utc || '');
  const block = Number(f.block_min);
  if (Number.isFinite(dep) && Number.isFinite(block) && block > 0) {
    return new Date(dep + block * 60000).toISOString();
  }
  return f.eta_utc || '';
}

// True when an actual/estimated time exists and differs from the scheduled time by >= 1 min.
function timesDiffer(aIso, bIso) {
  const a = Date.parse(aIso || ''), b = Date.parse(bIso || '');
  return Number.isFinite(a) && Number.isFinite(b) && Math.abs(a - b) >= 60000;
}

function mapAgeLabel(built) {
  if (!built) return 'N/A';
  const m = String(built).match(/(\d{4})/);
  if (!m) return 'N/A';
  const yrs = new Date().getFullYear() - Number(m[1]);
  if (!Number.isFinite(yrs) || yrs < 0) return 'N/A';
  return `${yrs} yr${yrs === 1 ? '' : 's'}`;
}

function ensureAircraftAge(ac) {
  const reg = String((ac && ac.reg) || '').trim().toUpperCase();
  if (!ac || !reg) return;
  if (ac.age_years != null || ac.built || ac.first_flight || ac.registered) return;
  if (!state.ageLookups) state.ageLookups = new Set();
  if (state.ageLookups.has(reg) || state.profileHydrating) return;
  state.ageLookups.add(reg);
  api(`/api/airframes/lookup?reg=${encodeURIComponent(reg)}`).then(async () => {
    await refreshMeta();
    try { if (state.activeTab === 'home') renderLiveMapSelected(); } catch { /* ignore */ }
    try { if (state.activeTab === 'livemap') liveTabRenderCard(true); } catch { /* ignore */ }
    try { if (state.activeTab === 'rotation') renderWatch(); } catch { /* ignore */ }
    try { renderFleet(); } catch { /* ignore */ }
  }).catch(() => {});
}

function mapPhotoHtml(ac) {
  const httpUrl = (value) => {
    const s = String(value || '').trim();
    return /^https?:\/\//i.test(s) ? s : '';
  };
  const src = httpUrl(ac && (ac.photo_url || ac.photo_thumb_url));
  if (!src) return '';
  const credit = String((ac && ac.photo_credit) || '').trim();
  const page = httpUrl(ac && ac.photo_page_url);
  const creditHtml = credit
    ? (page
      ? `<a class="fr-photo-credit" href="${esc(page)}" target="_blank" rel="noopener">Photo: ${esc(credit)}</a>`
      : `<span class="fr-photo-credit">Photo: ${esc(credit)}</span>`)
    : '';
  return `<div class="fr-photo">
    <img src="${esc(src)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.closest('.fr-photo')?.remove()" />
    ${creditHtml}
  </div>`;
}

function frGraphSvg(points, tz) {
  const num = (v) => (v === null || v === undefined || v === '' ? NaN : Number(v));
  let pts = (Array.isArray(points) ? points : [])
    .map((p) => ({ ms: Date.parse(p && p.t ? p.t : ''), alt: num(p && p.alt_ft), gs: num(p && p.gs_kt) }))
    .filter((p) => Number.isFinite(p.ms) && (Number.isFinite(p.alt) || Number.isFinite(p.gs)))
    .sort((a, b) => a.ms - b.ms);
  if (pts.length > 120) {
    const stride = Math.ceil(pts.length / 120);
    const keep = [];
    for (let i = 0; i < pts.length; i += stride) keep.push(pts[i]);
    if (keep[keep.length - 1] !== pts[pts.length - 1]) keep.push(pts[pts.length - 1]);
    pts = keep;
  }
  const altPts = pts.filter((p) => Number.isFinite(p.alt));
  const gsPts = pts.filter((p) => Number.isFinite(p.gs));
  const empty = pts.length < 2 || (!altPts.length && !gsPts.length);
  const W = 360, H = 190, ml = 38, mr = 38, mt = 10, mb = 24;
  const plotW = W - ml - mr, plotH = H - mt - mb;
  const tMin = empty ? 0 : pts[0].ms, tMax = empty ? 1 : pts[pts.length - 1].ms, span = Math.max(1, tMax - tMin);
  const altMax = empty ? 40000 : Math.max(1000, Math.ceil((Math.max(...altPts.map((p) => p.alt), 0) + 1) / 1000) * 1000);
  const gsMax = empty ? 500 : Math.max(100, Math.ceil((Math.max(...gsPts.map((p) => p.gs), 0) + 1) / 50) * 50);
  const xOf = (ms) => ml + ((ms - tMin) / span) * plotW;
  const yAlt = (v) => mt + plotH - Math.max(0, Math.min(1, v / altMax)) * plotH;
  const yGs = (v) => mt + plotH - Math.max(0, Math.min(1, v / gsMax)) * plotH;
  const altLine = empty ? '' : altPts.map((p, i) => `${i ? 'L' : 'M'}${xOf(p.ms).toFixed(1)},${yAlt(p.alt).toFixed(1)}`).join(' ');
  const gsLine = empty ? '' : gsPts.map((p, i) => `${i ? 'L' : 'M'}${xOf(p.ms).toFixed(1)},${yGs(p.gs).toFixed(1)}`).join(' ');
  const altArea = !empty && altPts.length
    ? `${altLine} L${xOf(altPts[altPts.length - 1].ms).toFixed(1)},${(mt + plotH).toFixed(1)} L${xOf(altPts[0].ms).toFixed(1)},${(mt + plotH).toFixed(1)} Z`
    : '';
  const grid = [];
  for (let i = 0; i <= 3; i += 1) {
    const y = mt + (plotH * i) / 3;
    grid.push(`<line x1="${ml}" y1="${y.toFixed(1)}" x2="${W - mr}" y2="${y.toFixed(1)}" class="fg-grid"/>`);
    grid.push(`<text x="${ml - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end" class="fg-text">${Math.round(altMax * (1 - i / 3)).toLocaleString('en-US')}</text>`);
    grid.push(`<text x="${W - mr + 6}" y="${(y + 3).toFixed(1)}" text-anchor="start" class="fg-text">${Math.round(gsMax * (1 - i / 3))}</text>`);
  }
  const xLabels = [];
  if (!empty) {
    for (let i = 0; i < 4; i += 1) {
      const ms = tMin + (span * i) / 3;
      const x = xOf(ms);
      const label = mapHm(new Date(ms).toISOString(), tz);
      xLabels.push(`<text x="${x.toFixed(1)}" y="${H - 6}" text-anchor="${i === 0 ? 'start' : (i === 3 ? 'end' : 'middle')}" class="fg-text">${esc(label)}</text>`);
    }
  }
  return `<div class="fr-graph${empty ? ' fr-graph-empty-state' : ''}">
    <div class="fr-graph-legend"><span><i class="fg-dot fg-dot-alt"></i>Altitude ft</span><span><i class="fg-dot fg-dot-gs"></i>Speed kt</span></div>
    <svg class="fr-graph-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Altitude and speed over time">
      ${grid.join('')}
      ${altArea ? `<path d="${altArea}" class="fg-area"/>` : ''}
      ${altLine ? `<path d="${altLine}" class="fg-alt-line"/>` : ''}
      ${gsLine ? `<path d="${gsLine}" class="fg-gs-line"/>` : ''}
      ${xLabels.join('')}
    </svg>
    ${empty ? '<div class="fr-graph-empty">Waiting for live altitude/speed samples\u2026</div>' : ''}
  </div>`;
}

function frPlaneSvg() {
  return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12c-.8-1.1-2.4-1.1-3.4-1.1h-4.2L9.2 3.4C9 3.1 8.6 3 8.2 3H7c-.3 0-.5.3-.4.6l3 7.3H5.4L4.1 8.9c-.11-.15-.3-.2-.5-.2h-.7c-.2 0-.4.2-.3.4l.8 2.9-.8 2.9c-.1.2.1.4.3.4h.7c.2 0 .39-.05.5-.2l1.3-2h4.2l-3 7.3c-.1.3.1.6.4.6h1.2c.4 0 .8-.1 1-.4l5.2-7.5h4.2c1 0 2.6 0 3.4-1.1z"/></svg>';
}

function frDropHtml(key, title, bodyHtml, open) {
  const isOpen = open !== false;
  return `<div class="fr-more fr-drop${isOpen ? ' open' : ''}" data-fr-drop="${esc(key)}">
    <button type="button" class="fr-more-head" data-fr-toggle="${esc(key)}" aria-expanded="${isOpen ? 'true' : 'false'}">
      <span class="fr-more-ico">${frPlaneSvg()}</span><span>${esc(title)}</span><span class="fr-drop-chev">\u2304</span>
    </button>
    <div class="fr-more-body fr-drop-body"${isOpen ? '' : ' hidden'}>${bodyHtml}</div>
  </div>`;
}

function landingFpmFromPoints(points, onMs) {
  if (!Number.isFinite(onMs)) return null;
  const num = (v) => (v === null || v === undefined || v === '' ? NaN : Number(v));
  const pts = [];
  let lastExplicit = null;
  for (const p of Array.isArray(points) ? points : []) {
    const t = Date.parse(p && p.t ? p.t : '');
    if (!Number.isFinite(t)) continue;
    const vs = num(p && p.vs_fpm);
    if (Number.isFinite(vs) && Math.abs(vs) >= 20 && t >= onMs - 240000 && t <= onMs + 90000) {
      lastExplicit = vs;
    }
    const alt = num(p && p.alt_ft);
    if (Number.isFinite(alt) && t >= onMs - 360000 && t <= onMs + 60000) pts.push([t, alt]);
  }
  if (lastExplicit != null) return Math.round(lastExplicit);
  pts.sort((a, b) => a[0] - b[0]);
  let best = null;
  for (let i = 1; i < pts.length; i += 1) {
    const dtMin = (pts[i][0] - pts[i - 1][0]) / 60000;
    if (!(dtMin >= 1 / 30 && dtMin <= 3)) continue;
    const drop = pts[i - 1][1] - pts[i][1];
    if (drop < 20) continue;
    const fpm = Math.round(-drop / dtMin);
    if (fpm >= -6500 && fpm <= -20) best = fpm;
  }
  return best;
}

function mapMoreInfoHtml(f, ac, landingFpm = null, open = LIVE_MAP.dropOpen?.more === true, landingG = null) {
  const flightNo = f.flight_number || f.callsign || '';
  ensureAircraftAge(ac);
  const typeName = ac.type_name || ac.model || ac.type_icao || 'N/A';
  const typeSub = [ac.manufacturer, ac.type_icao].filter(Boolean).join(' \u00b7 ');
  const reg = ac.reg || '';
  const msn = ac.msn || ac.line_number || '';
  const ageYears = ac.age_years != null && Number.isFinite(Number(ac.age_years)) ? Number(ac.age_years) : null;
  const age = ageYears != null
    ? `${ageYears} yr${ageYears === 1 ? '' : 's'}`
    : mapAgeLabel(ac.built || ac.first_flight || ac.registered || '');
  const category = ac.category_label || ac.aircraft_type || ac.category || '';
  const pilot = f.pilot?.name || '';
  const landed = Boolean(f.status === 'completed' || f.track?.on_utc || f.track?.in_utc);
  const fpmTxt = landingFpm != null && Number.isFinite(Number(landingFpm))
    ? `${Math.round(Number(landingFpm))} fpm` : 'N/A';
  const gVal = landingG != null && Number.isFinite(Number(landingG)) ? Number(landingG) : null;
  const gTxt = gVal != null ? `${gVal.toFixed(2)} G` : 'N/A';
  const mg = f.gates || {};
  const mgOrig = f.origin?.iata || f.origin?.icao || '';
  const mgDest = f.dest?.iata || f.dest?.icao || '';
  const gateRow = (mg.departure || mg.arrival)
    ? `<div class="fr-more-wide"><span>GATES</span><b class="fr-more-gates">${esc(mgOrig)} ${esc(mg.departure || 'N/A')} → ${esc(mgDest)} ${esc(mg.arrival || 'N/A')}</b></div>`
    : '';
  const body = `${gateRow}
      <div class="fr-more-wide"><span>AIRCRAFT TYPE</span><b>${esc(typeName)}</b>${typeSub ? `<small>${esc(typeSub)}</small>` : ''}</div>
      ${landed ? `<div class="fr-more-wide"><span>LANDING RATE</span><b>${esc(fpmTxt)}</b></div>` : ''}
      ${landed ? `<div class="fr-more-wide"><span>LANDING G</span><b>${esc(gTxt)}</b></div>` : ''}
      <div class="fr-more-grid">
        <div><span>REGISTRATION</span><b class="mono">${esc(reg || 'N/A')}</b></div>
        <div><span>PILOT</span><b>${esc(pilot || 'N/A')}</b></div>
        <div><span>SERIAL NUMBER (MSN)</span><b class="mono">${esc(msn || 'N/A')}</b></div>
        <div><span>AGE</span><b>${esc(age)}</b></div>
      </div>
      <div class="fr-more-wide"><span>AIRCRAFT CATEGORY</span><b>${esc(category || 'N/A')}</b></div>
      ${f.route ? `<div class="fr-more-wide"><span>ROUTE</span><b class="mono" style="white-space:normal">${esc(f.route)}</b></div>` : ''}`;
  return frDropHtml('more', `More ${flightNo} information`, body, open);
}

function liveMapRowHtml(a) {
  const f = a.ref;
  const o = a.origin, d = a.dest;
  const orig = o?.iata || o?.icao || '';
  const dest = d?.iata || d?.icao || '';
  const route = orig && dest ? `${orig} &rarr; ${dest}` : (orig || dest || 'route n/a');
  const tz = f.origin?.tz || 'UTC';
  const dep = f.etd_utc ? showTime(f.etd_utc, tz) : '';
  const subParts = [a.reg, a.type].filter(Boolean).join(' \u00b7 ');
  const statusTxt = a.status === 'live' ? 'LIVE' : a.status === 'completed' ? 'DONE' : 'SCHED';
  const delay = Number(f.timing?.delay_min || 0);
  const suffix = a.timing === 'on_time' ? '' : (delay > 0 ? ` +${delay}'` : '');
  return `
    <button type="button" class="map-row${a.id === LIVE_MAP.selectedId ? ' active' : ''}" data-map-pick="${esc(a.id)}"
            title="${esc(f.flight_number)} ${esc(route)} \u00b7 ${esc(f.timing?.label || a.timing)}">
      <i class="map-dot" style="background:${a.color}"></i>
      <span class="map-row-main">
        <b>${esc(a.flight)}${subParts ? ` <small>${esc(subParts)}</small>` : ''}</b>
        <span>${route}${dep ? ` &middot; ${esc(dep)}` : ''}</span>
      </span>
      <span class="map-row-meta mono" title="${esc(f.timing?.label || '')}${suffix}">${statusTxt}</span>
    </button>`;
}

function renderLiveMapList() {
  const host = $('#map-list');
  if (!host) return;
  const all = liveMapFiltered();
  if (!(state.flights || []).length && !LIVE_MAP.builtAt) {
    host.innerHTML = '<div class="map-list-empty">Loading your flights\u2026</div>';
    return;
  }
  const q = LIVE_MAP.query.trim().toLowerCase();
  let list = all;
  if (q) {
    list = all.filter((a) => [
      a.flight, a.callsign, a.reg, a.type,
      a.origin?.icao, a.origin?.iata, a.origin?.name, a.origin?.city,
      a.dest?.icao, a.dest?.iata, a.dest?.name, a.dest?.city,
      a.ref?.gates?.departure, a.ref?.gates?.arrival,
    ].some((value) => String(value || '').toLowerCase().includes(q)));
  }
  const rank = { live: 0, upcoming: 1, completed: 2 };
  list = [...list].sort((x, y) => (rank[x.status] ?? 1) - (rank[y.status] ?? 1)
    || Date.parse(x.ref?.etd_utc || 0) - Date.parse(y.ref?.etd_utc || 0));
  const head = q
    ? `${list.length.toLocaleString('en-US')} match${list.length === 1 ? '' : 'es'}`
    : `${all.length} flight${all.length === 1 ? '' : 's'}${LIVE_MAP.statusFilter === 'all' ? '' : ' shown'}`;
  const html = `
    <div class="map-list-head">${head}</div>
    ${list.map(liveMapRowHtml).join('')}
    ${!list.length ? `<div class="map-list-empty">${q ? `No flights match &ldquo;${esc(LIVE_MAP.query)}&rdquo;.` : ((state.flights || []).length ? 'No active flights. Scheduled and completed flights are not shown on the map.' : 'No flights filed yet. Import or file a flight plan on the Flight Plan tab.')}</div>` : ''}`;
  if (host.dataset.mapSig === html) return;
  host.dataset.mapSig = html;
  host.innerHTML = html;
}

function renderLiveMapSelected() {
  const host = $('#map-info-card');
  if (!host) return;
  const a = LIVE_MAP.selectedId ? LIVE_MAP.flights.find((x) => x.id === LIVE_MAP.selectedId) : null;
  if (!a) {
    host.classList.add('hidden');
    if (host.dataset.mapSelSig !== 'none') {
      host.dataset.mapSelSig = 'none';
      host.innerHTML = '';
    }
    return;
  }
  const selectedHtml = liveMapCardHtml(a, LIVE_MAP.dropOpen);
  if (host.dataset.mapSelSig === selectedHtml) return;
  host.dataset.mapSelSig = selectedHtml;
  host.innerHTML = selectedHtml;
  host.classList.remove('hidden');
}

// Flightradar-style flight card for a map record (shared by the Home map, My flight route map and the Live map tab).
function liveMapCardHtml(a, dropOpen = LIVE_MAP.dropOpen) {
  const f = a.ref;
  const o = a.origin, d = a.dest;
  const origC = o?.iata || o?.icao || '\u2014';
  const destC = d?.iata || d?.icao || '\u2014';
  const oTz = f.origin?.tz || 'UTC', dTz = f.dest?.tz || 'UTC';
  const fc = flightForecast(f, Date.now());
  const statusLabel = STATUS_LABEL[f.status] || String(f.status);
  const track = f.track || {};
  const pos = track.position || {};
  const ac = { ...(f.aircraft || {}), ...(findFleetAircraft(a.reg) || {}) };
  const progress = Math.max(0, Math.min(100, Number(a.frac || 0) * 100));
  const totalNm = Number.isFinite(Number(fc.totalNm)) ? Number(fc.totalNm) : Number(a.totalNm);
  const remainingNm = Number.isFinite(Number(fc.remainingNm))
    ? Math.max(0, Number(fc.remainingNm))
    : (Number.isFinite(totalNm) ? totalNm * (1 - progress / 100) : NaN);
  let remMin = Number(fc.eteMin);
  if (!Number.isFinite(remMin)) {
    const eta = Number(fc.etaMs);
    if (Number.isFinite(eta)) remMin = Math.max(0, (eta - Date.now()) / 60000);
  }
  const depIso = f.filed_etd_utc || f.etd_utc || '';
  const schedArrIso = mapScheduledArrivalIso(f);
  const actualDepIso = track.off_utc || track.out_utc || '';
  const inBlockIso = track.in_utc || '';
  const hasActualArrival = Boolean(inBlockIso);
  const estIso = Number.isFinite(Number(fc.etaMs)) ? new Date(Number(fc.etaMs)).toISOString() : (f.eta_utc || '');
  const elapsedDep = actualDepIso && Number.isFinite(Date.parse(actualDepIso))
    ? `${fmtFlightMinutes(Math.max(0, (Date.now() - Date.parse(actualDepIso)) / 60000))} ago` : '';
  const frTime = (iso, tz) => (!iso ? '--' : (isZuluMode() ? fmtZulu(iso) : mapHm(iso, tz)));
  const frZone = (code) => (isZuluMode() ? 'UTC' : `${code} LT`);
  const actualDep = frTime(actualDepIso, oTz);
  const arrTimeIso = hasActualArrival ? inBlockIso : estIso;
  const arrTime = frTime(arrTimeIso, dTz);
  const arrLabel = hasActualArrival ? 'Actual' : 'Estimated';
  const depSchedOld = Boolean(actualDepIso) && timesDiffer(depIso, actualDepIso);
  const arrSchedOld = Boolean(arrTimeIso) && timesDiffer(schedArrIso, arrTimeIso);
  const gates = f.gates || {};
  const depGate = String(gates.departure || '').trim();
  const arrGate = String(gates.arrival || '').trim();
  const altRaw = a.alt_ft != null && a.alt_ft !== '' ? a.alt_ft : pos.alt_ft;
  const altNum = altRaw != null && altRaw !== '' ? Number(altRaw) : NaN;
  const altFt = Number.isFinite(altNum) ? altNum : NaN;
  const altTxt = Number.isFinite(altFt) && altFt >= 0 ? `${Math.round(altFt).toLocaleString('en-US')} ft` : 'N/A';
  const gsRaw = a.gs_kt != null && a.gs_kt !== '' ? a.gs_kt : pos.gs_kt;
  const gsNum = gsRaw != null && gsRaw !== '' ? Number(gsRaw) : NaN;
  const gs = Number.isFinite(gsNum) ? gsNum : NaN;
  const gsTxt = Number.isFinite(gs) && gs >= 0 ? `${Math.round(gs)} kt` : 'N/A';
  const hdgNum = pos.hdg != null && pos.hdg !== '' ? Number(pos.hdg) : NaN;
  const hdgTxt = Number.isFinite(hdgNum) ? `${String(((Math.round(hdgNum) % 360) + 360) % 360).padStart(3, '0')}°` : 'N/A';
  const vsNum = pos.vs_fpm != null && pos.vs_fpm !== '' ? Number(pos.vs_fpm) : NaN;
  const vsTxt = Number.isFinite(vsNum) ? `${vsNum > 0 ? '+' : ''}${Math.round(vsNum)} fpm` : 'N/A';
  const squawk = pos.xpdr != null && String(pos.xpdr).trim() !== '' ? String(pos.xpdr).trim() : 'N/A';
  const origCity = String(o?.city || o?.name || '').toUpperCase();
  const destCity = String(d?.city || d?.name || '').toUpperCase();
  const pilot = flightPilotName(f);
  const trailPoints = (LIVE_MAP.trailCache[String(a.flightId)] || {}).points || [];
  const landed = Boolean(track.on_utc || track.in_utc || f.status === 'completed');
  const landingFpm = landed
    ? (f.landing_fpm != null && Number.isFinite(Number(f.landing_fpm))
      ? Number(f.landing_fpm)
      : landingFpmFromPoints(trailPoints, Date.parse(track.on_utc || track.in_utc || '')))
    : null;
  return `
    <div class="fr-top">
      <div class="fr-top-left">
        <b class="fr-flight mono">${flightNoHtml(f.flight_number || '')}</b>
        ${f.callsign ? `<span class="fr-callsign mono">${esc(f.callsign)}</span>` : ''}
      </div>
      <div class="chip-row">${statusTimingPill(f)}</div>
    </div>
    <div class="fr-sub"><span>${esc(flightAirlineLabel(f))}</span></div>
    ${mapPhotoHtml(ac)}
    <div class="fr-route">
      <div class="fr-ap">
        <div class="fr-ap-code"><b>${esc(origC)}</b>${depGate ? `<span class="fr-gate">${esc(depGate)}</span>` : ''}</div>
        <span>${esc(origCity)}</span><small>${esc(mapTzOffset(oTz, depIso))}</small>
      </div>
      <div class="fr-ap-plane">${frPlaneSvg()}</div>
      <div class="fr-ap right">
        <div class="fr-ap-code">${arrGate ? `<span class="fr-gate">${esc(arrGate)}</span>` : ''}<b>${esc(destC)}</b></div>
        <span>${esc(destCity)}</span><small>${esc(mapTzOffset(dTz, schedArrIso))}</small>
      </div>
    </div>
    <div class="fr-progress-wrap">
      <div class="fr-progress-track"><span style="width:${progress.toFixed(1)}%"></span><i style="left:${progress.toFixed(1)}%">${frPlaneSvg()}</i></div>
      <div class="fr-progress-meta">
        <span>${Number.isFinite(totalNm) ? `${Math.round(totalNm).toLocaleString('en-US')} NM total` : ''}${elapsedDep ? ` \u00b7 ${esc(elapsedDep)}` : ''}</span>
        <span>${Number.isFinite(remainingNm) ? `${Math.round(remainingNm).toLocaleString('en-US')} NM remaining` : ''}${Number.isFinite(remMin) ? ` \u00b7 in ${esc(fmtFlightMinutes(remMin))}` : ''}</span>
      </div>
    </div>
    <div class="fr-times">
      <div><span>Scheduled</span><b${depSchedOld ? ' class="time-old"' : ''}>${esc(frTime(depIso, oTz))}</b><small>${esc(frZone(origC))}</small></div>
      <div class="right"><span>Scheduled</span><b${arrSchedOld ? ' class="time-old"' : ''}>${esc(frTime(schedArrIso, dTz))}</b><small>${esc(frZone(destC))}</small></div>
      <div><span>Actual</span><b>${esc(actualDep)}</b><small>${esc(frZone(origC))}</small></div>
      <div class="right"><span>${esc(arrLabel)}</span><b>${esc(arrTime)}</b><small>${esc(frZone(destC))}</small></div>
    </div>
    ${frDropHtml('data', 'Flight data', `<div class="fr-stats">
      <div><span>ALT</span><b>${esc(altTxt)}</b></div>
      <div><span>GS</span><b>${esc(gsTxt)}</b></div>
      <div><span>HDG</span><b>${esc(hdgTxt)}</b></div>
      <div><span>V/S</span><b>${esc(vsTxt)}</b></div>
      <div><span>SQUAWK</span><b>${esc(squawk)}</b></div>
    </div>`, dropOpen?.data !== false)}
    ${frDropHtml('graph', 'Speed & alt graph', frGraphSvg(trailPoints, oTz), dropOpen?.graph === true)}
    ${mapMoreInfoHtml(f, ac, landingFpm, dropOpen?.more === true, f.landing_g)}
    <div class="map-sel-actions">
      <button type="button" class="btn tiny ${state.followFlightId != null && String(state.followFlightId) === String(f.id) ? 'primary' : 'ghost'}" data-map-follow="${f.id}">${state.followFlightId != null && String(state.followFlightId) === String(f.id) ? 'Following \u2713 \u00b7 Stop' : 'Follow'}</button>
      <button type="button" class="btn tiny ghost" data-map-open-flight="${f.id}">Open flight \u2192</button>
    </div>`;
}

function renderLiveMapSide() {
  renderLiveMapSelected();
  renderLiveMapList();
}

function updateLiveMapChrome() {
  const countEl = $('#map-count');
  const routeData = welcomeRouteData();
  if (countEl) {
    countEl.textContent = LIVE_MAP.builtAt
      ? `${routeData.dests.length} destination${routeData.dests.length === 1 ? '' : 's'}`
      : '';
  }
  const statusEl = $('#map-status');
  if (statusEl) {
    const t = LIVE_MAP.builtAt ? fmtZulu(new Date(LIVE_MAP.builtAt).toISOString()) : '';
    const activeLayers = [];
    if (LIVE_MAP.showWeather) activeLayers.push('Radar');
    if (LIVE_MAP.showTimezones) activeLayers.push('Time zones');
    statusEl.textContent = LIVE_MAP.builtAt
      ? `Updated ${t} \u00b7 ${routeData.flightCount} flown flight${routeData.flightCount === 1 ? '' : 's'} \u00b7 ${routeData.dests.length} destination${routeData.dests.length === 1 ? '' : 's'}${activeLayers.length ? ` \u00b7 ${activeLayers.join(' + ')}` : ''}`
      : 'Loading flight history\u2026';
    statusEl.classList.remove('is-error');
  }
  const layerState = {
    weather: LIVE_MAP.showWeather,
    timezones: LIVE_MAP.showTimezones,
  };
  $$('[data-map-layer]').forEach((btn) => {
    const on = Boolean(layerState[btn.dataset.mapLayer]);
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
}

function refreshLiveMapAfterFlights() {
  const now = Date.now();
  // Welcome map is a static destination history map: curved base-to-destination
  // routes only, no live aircraft positions.
  LIVE_MAP.flights = [];
  LIVE_MAP.builtAt = now;
  LIVE_MAP.selectedId = null;
  const map = ensureFlightMap();
  if (map) {
    const el = $('#live-map');
    const sizeKey = el ? `${el.clientWidth}x${el.clientHeight}` : '';
    if (sizeKey && sizeKey !== LIVE_MAP.lastSize) {
      LIVE_MAP.lastSize = sizeKey;
      try { map.invalidateSize(); } catch (e) { /* ignore */ }
      updateFlightMapMinZoom();
    }
  }
  if (state.activeTab !== 'home') return;  // isolate map work to the visible Home tab
  drawWelcomeRoutesMap();
  updateLiveMapChrome();
  ensureLiveMapAnimation();
}

async function toggleFollowFlight(id) {
  const fid = Number(id);
  if (!Number.isFinite(fid)) return;
  const stopping = state.followFlightId != null && String(state.followFlightId) === String(fid);
  try {
    const res = await api('/api/follow', {
      method: 'POST',
      body: JSON.stringify({ flight_id: stopping ? null : fid }),
    });
    state.followFlightId = res.flight_id != null ? String(res.flight_id) : null;
    LIVE_MAP.followCenterKey = '';
    if (state.followFlightId) {
      const f = findFlight(fid);
      const label = f ? (f.callsign || f.flight_number || 'flight') : 'flight';
      toast(`Following ${label} \u00b7 map locked, phone notifications on`, 'ok');
      const rec = LIVE_MAP.flights.find((x) => x.id === `f:${fid}`);
      if (rec) {
        LIVE_MAP.selectedId = rec.id;
        if (LIVE_MAP.map) LIVE_MAP.map.setView([rec.lat, rec.lon], Math.max(LIVE_MAP.map.getZoom(), 6), { animate: true });
      }
    } else {
      toast('Stopped following', 'ok');
    }
    renderLiveMapSide();
    updateLiveMapChrome();
    redrawFlightMap();
    if (state.activeTab === 'livemap') updateLiveTab();
  } catch (e) {
    toast(e.message || 'Could not update follow mode', 'error');
  }
}

function liveMapPick(id, { center = false } = {}) {
  const a = LIVE_MAP.flights.find((x) => x.id === id);
  if (!a) return;
  LIVE_MAP.selectedId = a.id;
  if (a.ref) ensureOfpPlan(a.ref);
  renderLiveMapSide();
  drawFlightMapSelection();
  if (center && LIVE_MAP.map) {
    if (a.dest) {
      const bounds = L.latLngBounds([[a.origin.lat, a.origin.lon], [a.dest.lat, a.dest.lon]]);
      LIVE_MAP.map.fitBounds(bounds.pad(0.12), { maxZoom: 7, animate: true });
    } else {
      LIVE_MAP.map.setView([a.lat, a.lon], Math.max(LIVE_MAP.map.getZoom(), 4), { animate: true });
    }
  }
  if (LIVE_MAP.markersLayer) {
    // keep selected plane on top of the routes layer without rebuilding markers
    redrawFlightMap();
  }
}

// Immediately stop and tear down the hero video + canvas. Used when an image/custom
// background is selected (and before saving settings) so the video never plays or stays
// loaded in the background while it is not the selected background.
function closeHeroVideo({ remove = false } = {}) {
  const video = document.getElementById('hero-video');
  if (video) {
    try { video.pause(); } catch { /* ignore */ }
    try { video.removeAttribute('src'); video.srcObject = null; video.load(); } catch { /* ignore */ }
  }
  document.getElementById('hero-video-canvas')?.remove();
  const heroEl = document.querySelector('.hero');
  if (heroEl) heroEl.classList.remove('hero-video-active');
  if (remove && video) video.remove();
}

function initWelcomeVideo() {
  const video = document.getElementById('hero-video');
  if (!video) return;
  // Background modes: video (default), built-in photo, or the pilot's custom image.
  // Exactly ONE source is loaded; the others are never fetched/shown on top.
  const heroEl = document.querySelector('.hero');
  const bgMode = String(state.meta?.welcome_background || 'video').toLowerCase();
  const hasCustomBg = Boolean(state.meta?.welcome_has_custom);
  const initialVideoUrl = String(state.meta?.welcome_video_url || '').trim();
  let appliedMode = 'video';
  if (bgMode === 'custom' && hasCustomBg) appliedMode = 'custom';
  else if (bgMode === 'photo' || bgMode === 'custom' || !initialVideoUrl) appliedMode = 'photo';
  if (heroEl) {
    heroEl.classList.toggle('hero-mode-video', appliedMode === 'video');
    heroEl.classList.toggle('hero-mode-photo', appliedMode === 'photo');
    heroEl.classList.toggle('hero-mode-custom', appliedMode === 'custom');
    heroEl.classList.remove('hero-video-active');
    if (appliedMode === 'custom') heroEl.style.setProperty('--welcome-bg', `url("/api/welcome-bg?t=${Date.now()}")`);
    else heroEl.style.removeProperty('--welcome-bg');
  }
  if (appliedMode !== 'video') {
    // Photo / custom: never load the video (or its canvas) at all - remove the video
    // element from the DOM so it cannot play or buffer in the background.
    closeHeroVideo({ remove: true });
    return;
  }
  video.preload = 'auto';
  let started = false;
  let loaded = false;
  let videoUrl = '';
  let heroVisible = true;
  let raf = 0;
  let lastPaint = 0;
  let unloadTimer = 0;
  const host = video.parentElement;
  let canvas = document.getElementById('hero-video-canvas');
  if (!canvas) {
    canvas = document.createElement('canvas');
    canvas.id = 'hero-video-canvas';
    canvas.className = 'hero-video-canvas';
    canvas.setAttribute('aria-hidden', 'true');
    video.insertAdjacentElement('afterend', canvas);
  }
  const ctx = canvas.getContext('2d', { alpha: false });
  let windowFocused = true;
  const clearUnload = () => {
    if (unloadTimer) { clearTimeout(unloadTimer); unloadTimer = 0; }
  };
  const hide = () => {
    try { canvas.classList.remove('is-ready'); host?.classList.remove('hero-video-active'); } catch { /* ignore */ }
  };
  const unloadVideo = () => {
    unloadTimer = 0;
    const shouldPlay = heroVisible && !document.hidden && windowFocused && state.activeTab === 'home' && !uiSuspended();
    if (!loaded || shouldPlay) return;
    try { if (!video.paused) video.pause(); } catch { /* ignore */ }
    loaded = false;
    try { video.removeAttribute('src'); video.load(); } catch { /* ignore */ }
    hide();
  };
  const scheduleUnload = () => {
    clearUnload();
    if (!loaded) return;
    unloadTimer = setTimeout(unloadVideo, 8000);
  };
  const show = () => {
    if (!loaded) return;
    try { canvas.classList.add('is-ready'); host?.classList.add('hero-video-active'); } catch { /* ignore */ }
    if (!raf) raf = requestAnimationFrame(paint);
  };
  const loadVideo = () => {
    if (!videoUrl || loaded) return;
    loaded = true;
    video.src = videoUrl;
    try { video.load(); } catch { /* ignore */ }
    if (video.readyState >= 2) show();
  };
  // Pause immediately when scrolled away, then unload the media pipeline after a short
  // grace period if it stays out of view (reclaimed RAM; reloads seamlessly when visible).
  const syncPlayback = () => {
    if (!started) return;
    const shouldPlay = heroVisible && !document.hidden && windowFocused && state.activeTab === 'home' && !uiSuspended();
    try {
      if (shouldPlay) {
        clearUnload();
        if (!loaded) loadVideo();
        if (video.paused) {
          const p = video.play();
          if (p && typeof p.catch === 'function') p.catch(() => {});
        }
      } else {
        if (!video.paused) video.pause();
        scheduleUnload();
      }
    } catch { /* ignore */ }
  };
  // Full 1280x720 canvas so the hero stays as sharp as the source video. The video is
  // 25 fps, so ~30 fps canvas copies lose no frames while avoiding redundant 60 Hz copies.
  const paint = (ts) => {
    raf = 0;
    const nowMs = typeof ts === 'number' ? ts : performance.now();
    if (nowMs - lastPaint >= 33) {
      lastPaint = nowMs;
      try {
        if (loaded && video.readyState >= 2 && video.videoWidth && video.videoHeight) {
          const vw = video.videoWidth, vh = video.videoHeight;
          const boxW = Math.max(1, host?.clientWidth || 1200);
          const boxH = Math.max(1, host?.clientHeight || 700);
          const scale = Math.max(boxW / vw, boxH / vh);
          const sw = Math.min(vw, boxW / scale);
          const sh = Math.min(vh, boxH / scale);
          const sx = (vw - sw) / 2;
          const sy = (vh - sh) * 0.42;
          const cw = 1280, ch = 720;
          if (canvas.width !== cw) canvas.width = cw;
          if (canvas.height !== ch) canvas.height = ch;
          ctx.drawImage(video, sx, sy, sw, sh, 0, 0, cw, ch);
          if (video.currentTime > 0.02) {
            canvas.classList.add('is-ready');
            host?.classList.add('hero-video-active');
          }
        }
      } catch { /* ignore */ }
    }
    if (loaded && !video.paused && !video.ended) raf = requestAnimationFrame(paint);
  };
  video.addEventListener('play', () => { if (!raf) raf = requestAnimationFrame(paint); });
  video.addEventListener('loadeddata', show);
  video.addEventListener('canplay', () => { show(); syncPlayback(); });
  video.addEventListener('playing', show);
  video.addEventListener('timeupdate', () => { if (video.currentTime > 0.02) show(); });
  video.addEventListener('error', hide, true);
  if ('IntersectionObserver' in window && host) {
    try {
      const io = new IntersectionObserver((entries) => {
        const e = entries[0];
        heroVisible = Boolean(e && e.isIntersecting && e.intersectionRatio >= 0.08);
        syncPlayback();
      }, { threshold: [0, 0.08, 0.25, 0.5] });
      io.observe(host);
    } catch { /* ignore */ }
  }
  document.addEventListener('visibilitychange', syncPlayback);
  window.addEventListener('focus', () => { windowFocused = true; syncPlayback(); });
  window.addEventListener('blur', () => { windowFocused = false; syncPlayback(); });
  window.addEventListener('lx-tab-change', syncPlayback);
  window.addEventListener('dispatch:window-state', syncPlayback);
  window.addEventListener('pagehide', () => {
    clearUnload();
    try { video.pause(); } catch { /* ignore */ }
    loaded = false;
    try { video.removeAttribute('src'); video.load(); } catch { /* ignore */ }
  });
  window.addEventListener('pageshow', syncPlayback);

  const start = (url) => {
    if (!url || started) return;
    started = true;
    videoUrl = url;
    video.muted = true;
    video.defaultMuted = true;
    video.volume = 0;
    video.playsInline = true;
    loadVideo();
    syncPlayback();
    setTimeout(() => { try { if (video.readyState >= 2) show(); } catch { /* ignore */ } }, 900);
  };
  const url = String(state.meta?.welcome_video_url || '').trim();
  if (url) { start(url); return; }
  // Re-check metadata once in case the boot meta was cached from an older server build.
  api('/api/meta', { timeout: 8000 }).then((meta) => {
    const fresh = String(meta?.welcome_video_url || '').trim();
    if (fresh) { try { state.meta = { ...(state.meta || {}), ...meta }; syncClockFromMeta(state.meta); } catch { /* ignore */ } start(fresh); }
  }).catch(() => {});
}

function initLiveMap() {
  const root = $('#home-live-map');
  if (!root) return;
  if (root.dataset.mapInit === '1') return;
  root.dataset.mapInit = '1';

  const gearBtn = $('#map-gear-btn');
  const menu = $('#map-menu');
  const closeMapMenu = () => {
    if (!menu || menu.hidden) return;
    menu.hidden = true;
    gearBtn?.setAttribute('aria-expanded', 'false');
    gearBtn?.classList.remove('active');
  };
  gearBtn?.addEventListener('click', (ev) => {
    ev.stopPropagation();
    if (!menu) return;
    const open = menu.hidden;
    menu.hidden = !open;
    gearBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    gearBtn.classList.toggle('active', open);
  });
  document.addEventListener('click', (ev) => {
    if (!menu || menu.hidden) return;
    if (ev.target.closest('#map-menu') || ev.target.closest('#map-gear-btn')) return;
    closeMapMenu();
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') { closeMapMenu(); closeWelcomeRouteModal(); }
  });
  $('#welcome-route-close')?.addEventListener('click', closeWelcomeRouteModal);
  $('#welcome-route-modal')?.addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) { closeWelcomeRouteModal(); return; }
    const flightBtn = ev.target.closest('[data-welcome-flight]');
    if (!flightBtn) return;
    const fid = Number(flightBtn.dataset.welcomeFlight);
    closeWelcomeRouteModal();
    if (fid) openFlightRecap(fid, 'home');
  });

  root.addEventListener('click', (ev) => {
    const welcomeFlight = ev.target.closest('[data-welcome-flight]');
    if (welcomeFlight) {
      const fid = Number(welcomeFlight.dataset.welcomeFlight);
      if (fid) openFlightRecap(fid, 'home');
      return;
    }
    const layerBtn = ev.target.closest('[data-map-layer]');
    if (layerBtn) {
      toggleFlightMapLayer(layerBtn.dataset.mapLayer);
      return;
    }
    const zoomBtn = ev.target.closest('[data-map-zoom]');
    if (zoomBtn && LIVE_MAP.map) {
      const action = zoomBtn.dataset.mapZoom;
      if (action === 'in') LIVE_MAP.map.zoomIn();
      else if (action === 'out') LIVE_MAP.map.zoomOut();
      else fitFlightMap({ animate: true });
      return;
    }
    const dropBtn = ev.target.closest('[data-fr-toggle]');
    if (dropBtn) {
      const drop = dropBtn.closest('[data-fr-drop]');
      const key = dropBtn.dataset.frToggle;
      const isOpen = !(drop && drop.classList.contains('open'));
      if (LIVE_MAP.dropOpen) LIVE_MAP.dropOpen[key] = isOpen;
      if (drop) drop.classList.toggle('open', isOpen);
      dropBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      const body = drop?.querySelector('.fr-drop-body');
      if (body) body.hidden = !isOpen;
      return;
    }
    const pick = ev.target.closest('[data-map-pick]');
    if (pick) {
      liveMapPick(pick.dataset.mapPick, { center: true });
      return;
    }
    const followBtn = ev.target.closest('[data-map-follow]');
    if (followBtn) {
      toggleFollowFlight(followBtn.dataset.mapFollow);
      return;
    }
    const openBtn = ev.target.closest('[data-map-open-flight]');
    if (openBtn) {
      openFlightInRotation(openBtn.dataset.mapOpenFlight);
    }
  });


  // Lazy Home map: the map sits below the fold, so only build Leaflet/Protomaps
  // canvases while its section is near the viewport, and release them again when
  // scrolled far away, the window is hidden/minimised or another tab is open.
  const syncMapVisibility = () => {
    const onHome = state.activeTab === 'home';
    if (!onHome || uiSuspended()) {
      LIVE_MAP.inView = false;
      if (LIVE_MAP.map) destroyHomeFlightMap();
      return;
    }
    const rect = root.getBoundingClientRect();
    const near = rect.bottom >= -320 && rect.top <= (window.innerHeight || 900) + 320;
    LIVE_MAP.inView = near;
    if (near) {
      ensureFlightMap();
      refreshLiveMapAfterFlights();
    } else if (LIVE_MAP.map) {
      destroyHomeFlightMap();
    }
  };
  if ('IntersectionObserver' in window) {
    try {
      const io = new IntersectionObserver((entries) => {
        const e = entries[0];
        if (e && e.isIntersecting) {
          syncMapVisibility();
        } else {
          LIVE_MAP.inView = false;
          if (LIVE_MAP.map) destroyHomeFlightMap();
        }
      }, { rootMargin: '320px 0px' });
      io.observe(root);
      LIVE_MAP.mapObserver = io;
    } catch { /* ignore */ }
  }
  window.addEventListener('scroll', () => { if (state.activeTab === 'home' && !uiSuspended()) syncMapVisibility(); }, { passive: true });
  LIVE_MAP.syncMapVisibility = syncMapVisibility;
  syncMapVisibility();
  refreshLiveMapAfterFlights();
}

function destroyHomeFlightMap() {
  try { if (LIVE_MAP.animRaf) cancelAnimationFrame(LIVE_MAP.animRaf); } catch { /* ignore */ }
  LIVE_MAP.animRaf = 0;
  try { if (LIVE_MAP.resizeObserver) LIVE_MAP.resizeObserver.disconnect(); } catch { /* ignore */ }
  LIVE_MAP.resizeObserver = null;
  try { if (LIVE_MAP.map) LIVE_MAP.map.remove(); } catch { /* ignore */ }
  LIVE_MAP.map = null;
  LIVE_MAP.baseLayer = null;
  LIVE_MAP.routesLayer = null;
  LIVE_MAP.markersLayer = null;
  LIVE_MAP.selectedLayer = null;
  LIVE_MAP.timezoneLayer = null;
  LIVE_MAP.cityWeatherLayer = null;
  LIVE_MAP.welcomeSig = '';
  LIVE_MAP.welcomeDests = [];
  LIVE_MAP.markerCache = null;
  LIVE_MAP.selectedMarker = null;
  LIVE_MAP.selectedMarkerFlight = null;
  LIVE_MAP.selKey = '';
  LIVE_MAP.sync = {};
  LIVE_MAP.trailCache = {};
  LIVE_MAP.fitted = false;
  LIVE_MAP.lastSize = '';
}

function destroyMyFlightRouteMap() {
  try { if (MF_ROUTE_MAP) MF_ROUTE_MAP.remove(); } catch { /* ignore */ }
  MF_ROUTE_MAP = null;
  MF_ROUTE_LAYER = null;
  MF_TRAIL_LAYER = null;
  MF_TRAIL_SIG = '';
  MF_ROUTE_RENDERER = null;
  MF_ROUTE_SIG = '';
  MF_ROUTE_FITTED = false;
  MF_ROUTE_SIZE = '';
}
function destroyFleetMap() {
  try { if (FLEET_MAP_STATE && FLEET_MAP_STATE.map) FLEET_MAP_STATE.map.remove(); } catch { /* ignore */ }
  FLEET_MAP_STATE = null;
}

// Stop map tile loading / free map resources when the page/window closes.
function disposeDesktopMaps() {
  destroyHomeFlightMap();
  destroyLiveTabMap();
  destroyMyFlightRouteMap();
  destroyFleetMap();
}
window.addEventListener('pagehide', disposeDesktopMaps);
window.addEventListener('beforeunload', disposeDesktopMaps);

/* ---------- Live map tab: live flights only + weather radar overlay (mirrors the phone Live map) ---------- */

const LIVE_TAB = {
  map: null,
  baseLayer: null,
  trailsLayer: null,
  routesLayer: null,
  selectedLayer: null,
  markersLayer: null,
  markerCache: null,
  trailLayers: null,
  resizeObserver: null,
  flights: [],
  selectedId: null,
  builtAt: 0,
  fitKey: '',
  lastSize: '',
  dropOpen: { data: true, graph: false, more: false },
  radarOn: false,
  radarData: null,
  radarDataAt: 0,
  radarFrames: [],
  radarIdx: 0,
  radarLayer: null,
  radarLayers: null,
  radarFront: 0,
  radarSwapToken: 0,
  radarTimer: 0,
};

const LIVE_WX_REFRESH_MS = 5 * 60000;
const LIVE_RADAR_OPACITY = 0.68;

function liveTabLiveFlights() {
  return (state.flights || []).map(withEffectiveStatus).filter((f) => f && f.status === 'live');
}

function liveTabRecords() {
  const now = Date.now();
  const records = [];
  for (const f of liveTabLiveFlights()) {
    try {
      const rec = liveMapRecordFromFlight(f, now);
      if (rec) records.push(rec);
    } catch { /* skip malformed flight */ }
  }
  return records;
}

function updateLiveTabMinZoom() {
  const map = LIVE_TAB.map;
  if (!map) return;
  const size = map.getSize();
  if (size.x < 20 || size.y < 20) return;
  const world = L.latLngBounds([[-85, -180], [85, 180]]);
  map.setMaxBounds(world);
  const fitZoom = map.getBoundsZoom(world, true);
  map.setMinZoom(fitZoom);
  if (map.getZoom() < fitZoom) map.setZoom(fitZoom);
}

function ensureLiveTabMap() {
  if (LIVE_TAB.map) return LIVE_TAB.map;
  // Never build the map while the tab is not visible / the window is hidden or minimised.
  if (state.activeTab !== 'livemap' || document.hidden || uiSuspended() || !window.L) return null;
  const el = $('#lv-map');
  if (!el) return null;
  const map = L.map(el, {
    zoomControl: false,
    attributionControl: true,
    worldCopyJump: true,
    maxBounds: [[-85, -180], [85, 180]],
    maxBoundsViscosity: 1.0,
    minZoom: 1,
    maxZoom: 16,
    center: [47.46, 8.55],
    zoom: 5,
    zoomSnap: 1,
    zoomDelta: 1,
    wheelPxPerZoomLevel: 120,
    wheelDebounceTime: 100,
  });
  if (map.attributionControl) map.attributionControl.setPrefix(false);
  // Panes: satellite tiles (tilePane, 200) -> weather radar (420) -> routes/trails (430) -> planes (markerPane, 600).
  map.createPane('lvRadar');
  map.getPane('lvRadar').style.zIndex = 420;
  map.getPane('lvRadar').style.pointerEvents = 'none';
  map.createPane('lvRoutes');
  map.getPane('lvRoutes').style.zIndex = 430;
  map.getPane('lvRoutes').style.pointerEvents = 'none';
  // Satellite imagery only (Esri World Imagery): plain raster tiles, no vector canvas, so the tab stays light on CPU/GPU.
  LIVE_TAB.baseLayer = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
    maxZoom: 18,
    maxNativeZoom: 18,
    attribution: 'Tiles &copy; Esri &mdash; Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community',
  });
  LIVE_TAB.baseLayer.addTo(map);
  LIVE_TAB.map = map;
  LIVE_TAB.trailsLayer = L.layerGroup().addTo(map);
  LIVE_TAB.routesLayer = L.layerGroup().addTo(map);
  LIVE_TAB.selectedLayer = L.layerGroup().addTo(map);
  LIVE_TAB.markersLayer = L.layerGroup().addTo(map);
  LIVE_TAB.markerCache = new Map();
  LIVE_TAB.trailLayers = {};
  try { el.style.background = '#0c1015'; } catch { /* ignore */ }
  map.on('zoomend', updateLiveTabLabels);
  updateLiveTabMinZoom();
  updateLiveTabLabels();
  if ('ResizeObserver' in window) {
    const ro = new ResizeObserver(() => {
      if (LIVE_TAB.map !== map) return;
      const sizeKey = `${el.clientWidth}x${el.clientHeight}`;
      if (sizeKey === LIVE_TAB.lastSize) return;
      LIVE_TAB.lastSize = sizeKey;
      try { map.invalidateSize(); } catch { /* ignore */ }
      updateLiveTabMinZoom();
    });
    ro.observe(el);
    LIVE_TAB.resizeObserver = ro;
  }
  return map;
}

function destroyLiveTabMap() {
  closeLiveTabMenu();
  if (LIVE_TAB.radarTimer) { clearInterval(LIVE_TAB.radarTimer); LIVE_TAB.radarTimer = 0; }
  try { if (LIVE_TAB.resizeObserver) LIVE_TAB.resizeObserver.disconnect(); } catch { /* ignore */ }
  LIVE_TAB.resizeObserver = null;
  try { if (LIVE_TAB.map) LIVE_TAB.map.remove(); } catch { /* ignore */ }
  LIVE_TAB.map = null;
  LIVE_TAB.baseLayer = null;
  LIVE_TAB.trailsLayer = null;
  LIVE_TAB.routesLayer = null;
  LIVE_TAB.selectedLayer = null;
  LIVE_TAB.markersLayer = null;
  LIVE_TAB.markerCache = null;
  LIVE_TAB.trailLayers = null;
  LIVE_TAB.radarLayer = null;
  LIVE_TAB.radarLayers = null;
  LIVE_TAB.radarFront = 0;
  LIVE_TAB.radarSwapToken += 1;
  LIVE_TAB.flights = [];
  LIVE_TAB.builtAt = 0;
  LIVE_TAB.fitKey = '';
  LIVE_TAB.lastSize = '';
}

/* ---------- weather radar overlay (RainViewer frames, animated loop) ---------- */

function liveTabFrameLabel(frame) {
  if (!frame) return '';
  try { return `${fmtZulu(new Date(frame.time * 1000).toISOString()).replace('Z', '')} UTC`; } catch { return ''; }
}

async function liveTabLoadWeather() {
  if (LIVE_TAB.radarData && Date.now() - LIVE_TAB.radarDataAt < LIVE_WX_REFRESH_MS) return LIVE_TAB.radarData;
  const res = await fetch('https://api.rainviewer.com/public/weather-maps.json');
  if (!res.ok) throw new Error(`RainViewer HTTP ${res.status}`);
  const data = await res.json();
  const host = data.host || 'https://tilecache.rainviewer.com';
  const past = (data?.radar?.past || []).filter((f) => f && f.path);
  const nowcast = (data?.radar?.nowcast || []).filter((f) => f && f.path);
  const frames = [
    ...past.map((f) => ({ time: f.time, path: f.path, nowcast: false })),
    ...nowcast.map((f) => ({ time: f.time, path: f.path, nowcast: true })),
  ];
  if (!frames.length) throw new Error('RainViewer returned no radar frames');
  LIVE_TAB.radarData = { host };
  LIVE_TAB.radarDataAt = Date.now();
  LIVE_TAB.radarFrames = frames;
  // Start on the latest observed frame (not the forecast).
  LIVE_TAB.radarIdx = Math.max(0, past.length - 1);
  return LIVE_TAB.radarData;
}

function liveTabRadarFrame() {
  const frames = LIVE_TAB.radarFrames;
  if (!frames.length) return null;
  return frames[((LIVE_TAB.radarIdx % frames.length) + frames.length) % frames.length];
}

function liveTabRadarTileUrl(frame) {
  const host = (LIVE_TAB.radarData && LIVE_TAB.radarData.host) || 'https://tilecache.rainviewer.com';
  return `${host}${frame.path}/256/{z}/{x}/{y}/2/1_1.png`;
}

function liveTabDetachRadar() {
  LIVE_TAB.radarSwapToken += 1;
  const layers = LIVE_TAB.radarLayers || [];
  for (const layer of layers) {
    try {
      if (LIVE_TAB.map && LIVE_TAB.map.hasLayer(layer)) LIVE_TAB.map.removeLayer(layer);
    } catch { /* ignore */ }
  }
  LIVE_TAB.radarLayers = null;
  LIVE_TAB.radarFront = 0;
}

// Double-buffered radar frame change: load the next frame into the HIDDEN layer, and only
// once every tile has loaded swap the layers (CSS cross-fades their opacity). The old
// frame stays visible while the next one downloads, so the overlay never blinks or
// flashes blank between animation frames.
function liveTabRenderRadarFrame() {
  const frame = liveTabRadarFrame();
  const layers = LIVE_TAB.radarLayers;
  if (!frame || !layers || layers.length < 2) return;
  const front = layers[LIVE_TAB.radarFront];
  const back = layers[1 - LIVE_TAB.radarFront];
  const token = ++LIVE_TAB.radarSwapToken;
  const finish = () => {
    if (token !== LIVE_TAB.radarSwapToken) return;
    back.off('load', finish);
    if (!LIVE_TAB.radarLayers || LIVE_TAB.radarLayers[1 - LIVE_TAB.radarFront] !== back) return;
    // Instant double-buffer swap in the same tick: the new frame is already fully loaded
    // and placed on top, so there is no blank frame and no opacity cross-fade pulse.
    back.setZIndex(6);
    front.setZIndex(5);
    back.setOpacity(LIVE_RADAR_OPACITY);
    front.setOpacity(0);
    LIVE_TAB.radarFront = 1 - LIVE_TAB.radarFront;
  };
  back.off('load', finish);
  back.on('load', finish);
  back.setUrl(liveTabRadarTileUrl(frame), false);
  liveTabUpdateWxLabel();
}

function liveTabUpdateWxLabel() {
  const label = $('#lv-wx-time');
  if (!label) return;
  if (!LIVE_TAB.radarOn) { label.textContent = ''; label.classList.remove('on'); return; }
  const frame = liveTabRadarFrame();
  label.textContent = frame ? `Radar ${liveTabFrameLabel(frame)}${frame.nowcast ? ' \u00b7 forecast' : ''}` : 'Radar';
  label.classList.add('on');
}

function liveTabScheduleRadar() {
  if (LIVE_TAB.radarTimer) { clearInterval(LIVE_TAB.radarTimer); LIVE_TAB.radarTimer = 0; }
  if (!LIVE_TAB.radarOn) return;
  LIVE_TAB.radarTimer = setInterval(() => {
    if (!LIVE_TAB.radarOn || state.activeTab !== 'livemap' || document.hidden || uiSuspended()) return;
    const frames = LIVE_TAB.radarFrames;
    if (frames.length < 2 || !LIVE_TAB.radarLayers) return;
    LIVE_TAB.radarIdx = (LIVE_TAB.radarIdx + 1) % frames.length;
    liveTabRenderRadarFrame();
  }, 750);
}

function liveTabAttachRadar() {
  if (!LIVE_TAB.map || !LIVE_TAB.radarData) return;
  liveTabDetachRadar();
  const frame = liveTabRadarFrame();
  if (!frame) return;
  const url = liveTabRadarTileUrl(frame);
  const baseOpts = {
    pane: 'lvRadar',
    opacity: 0,
    maxNativeZoom: 7,
    maxZoom: 12,
    zIndex: 5,
    className: 'lv-radar-tiles',
  };
  const front = L.tileLayer(url, {
    ...baseOpts,
    opacity: LIVE_RADAR_OPACITY,
    attribution: 'Radar &copy; <a href="https://www.rainviewer.com/" target="_blank" rel="noopener">RainViewer</a>',
  });
  const back = L.tileLayer(url, baseOpts);
  front.addTo(LIVE_TAB.map);
  back.addTo(LIVE_TAB.map);
  LIVE_TAB.radarLayers = [front, back];
  LIVE_TAB.radarFront = 0;
  LIVE_TAB.radarSwapToken += 1;
  LIVE_TAB.radarLayer = front;
  liveTabUpdateWxLabel();
}

async function liveTabEnsureRadar() {
  if (!LIVE_TAB.radarOn) return;
  try {
    await liveTabLoadWeather();
  } catch (e) {
    LIVE_TAB.radarOn = false;
    toast(`Weather overlay unavailable: ${e.message || e}`);
    liveTabUpdateChrome();
    liveTabUpdateWxLabel();
    return;
  }
  if (!LIVE_TAB.radarOn || !LIVE_TAB.map || state.activeTab !== 'livemap' || document.hidden || uiSuspended()) {
    liveTabUpdateChrome();
    return;
  }
  liveTabAttachRadar();
  liveTabScheduleRadar();
  liveTabUpdateChrome();
  liveTabUpdateWxLabel();
}

function toggleLiveTabRadar() {
  LIVE_TAB.radarOn = !LIVE_TAB.radarOn;
  const btn = $('#lv-radar-btn');
  if (LIVE_TAB.radarOn) {
    btn?.classList.add('is-loading');
    liveTabEnsureRadar().finally(() => btn?.classList.remove('is-loading'));
    liveTabUpdateChrome();
    return;
  }
  if (LIVE_TAB.radarTimer) { clearInterval(LIVE_TAB.radarTimer); LIVE_TAB.radarTimer = 0; }
  liveTabDetachRadar();
  LIVE_TAB.radarLayer = null;
  liveTabUpdateWxLabel();
  liveTabUpdateChrome();
}

function liveTabUpdateChrome() {
  const btn = $('#lv-radar-btn');
  if (btn) {
    btn.classList.toggle('active', LIVE_TAB.radarOn);
    btn.setAttribute('aria-pressed', LIVE_TAB.radarOn ? 'true' : 'false');
  }
  const upd = $('#lv-updated');
  if (upd) {
    const n = LIVE_TAB.flights.length;
    upd.textContent = `${n} live flight${n === 1 ? '' : 's'} \u00b7 updated ${LIVE_TAB.builtAt ? fmtZulu(new Date(LIVE_TAB.builtAt).toISOString()) : 'N/A'}`;
  }
}

/* ---------- live map: zoom-in flight labels + Flightradar-style hover card ---------- */

// Labels only appear once zoomed in a bit, so a continent-wide view stays clean.
const LIVE_LABEL_MIN_ZOOM = 6;

function updateLiveTabLabels() {
  const el = $('#lv-map');
  if (!el) return;
  el.classList.toggle('lv-labels-on', Boolean(LIVE_TAB.map && LIVE_TAB.map.getZoom() >= LIVE_LABEL_MIN_ZOOM));
}

function liveTabSquawk(a) {
  const x = a.ref?.track?.position?.xpdr;
  const s = x != null && String(x).trim() !== '' ? String(x).trim() : '';
  return s || '\u2014\u2014\u2014\u2014';
}

// Always-on label next to a live plane: callsign / flight level + climb-descend arrow + speed / squawk.
function liveTabLabelHtml(a) {
  const alt = Number(a.alt_ft);
  if (a.alt_ft == null || !Number.isFinite(alt)) return '';
  const fl = alt >= 1000 ? `FL${String(Math.max(0, Math.round(alt / 100))).padStart(3, '0')}` : `${Math.round(alt)} ft`;
  const vs = Number(a.vertical_fpm);
  const arrow = Number.isFinite(vs) ? (vs > 100 ? '\u2191' : (vs < -100 ? '\u2193' : '')) : '';
  const gs = Number(a.gs_kt);
  const spd = a.gs_kt != null && Number.isFinite(gs) ? ` ${Math.round(gs)} KT` : '';
  const cs = a.callsign || a.flight || '';
  return `<span class="fmap-label" aria-hidden="true"><i class="fmap-label-line"></i><span class="fmap-label-txt">`
    + `<b>${esc(cs)}</b>`
    + `<span>${esc(fl)}${arrow ? `<em class="fmap-label-arr">${arrow}</em>` : ''}${esc(spd)}</span>`
    + `<span>${esc(liveTabSquawk(a))}</span>`
    + `</span></span>`;
}

// Hover card over a live plane: flight + callsign/reg, airline logo + type, route, timing + distance to go,
// ALT / GS / XPDR and "Click for details".
function liveTabTipHtml(a) {
  const f = a.ref || {};
  const o = a.origin || {}, d = a.dest || {};
  const orig = o.iata || o.icao || '?';
  const dest = d.iata || d.icao || '?';
  const ac = { ...(f.aircraft || {}), ...(findFleetAircraft(a.reg) || {}) };
  const timingCode = ['on_time', 'delayed', 'late'].includes(f.timing?.code) ? f.timing.code : 'on_time';
  const timingLabel = f.timing?.label || 'ON TIME';
  let totalNm = NaN;
  let remainingNm = NaN;
  try {
    const fc = flightForecast(f, Date.now());
    totalNm = Number(fc.totalNm);
    remainingNm = Number(fc.remainingNm);
  } catch { /* forecast is best effort */ }
  if (!Number.isFinite(totalNm)) totalNm = Number(a.totalNm);
  if (!Number.isFinite(remainingNm) && Number.isFinite(totalNm)) {
    remainingNm = totalNm * (1 - Math.max(0, Math.min(1, Number(a.frac) || 0)));
  }
  const togo = Number.isFinite(remainingNm) ? `${Math.round(Math.max(0, remainingNm)).toLocaleString('en-US')} nm to go` : '';
  const alt = a.alt_ft != null && Number.isFinite(Number(a.alt_ft)) ? `${Math.round(Number(a.alt_ft)).toLocaleString('en-US')} ft` : '\u2014';
  const gs = a.gs_kt != null && Number.isFinite(Number(a.gs_kt)) ? `${Math.round(Number(a.gs_kt))} kt` : '\u2014';
  const xpdr = liveTabSquawk(a);
  const flightNo = a.flight || f.flight_number || a.callsign || '';
  const callsign = a.callsign || f.callsign || '';
  const reg = a.reg || ac.reg || '';
  const typeTxt = String(ac.type_icao || a.type || ac.type_name || '').trim().toUpperCase();
  const sub = [callsign && callsign !== flightNo ? callsign : '', reg].filter(Boolean).join(' \u00b7 ');
  const logo = airlineLogoChip(ac);
  return `<div class="lvt">`
    + `<div class="lvt-top"><div class="lvt-id"><b>${esc(flightNo)}</b><span>${esc(sub || '\u2014')}</span></div>`
    + `<div class="lvt-right">${logo ? `<span class="lvt-logo">${logo}</span>` : ''}<span class="lvt-type">${esc(typeTxt || '\u2014')}</span></div></div>`
    + `<div class="lvt-route"><b>${esc(orig)}</b><div class="lvt-mid"><span class="lvt-status lvt-${esc(timingCode)}">${esc(timingLabel)}</span>${togo ? `<span class="lvt-togo">${esc(togo)}</span>` : ''}</div><b>${esc(dest)}</b></div>`
    + `<div class="lvt-stats"><div><span>ALT</span><b>${esc(alt)}</b></div><div><span>GS</span><b>${esc(gs)}</b></div><div><span>XPDR</span><b class="lvt-sq">${esc(xpdr)}</b></div></div>`
    + `<div class="lvt-foot">Click for details</div>`
    + `</div>`;
}

function addLiveTabAirportLabel(layer, ap, dir) {
  const lat = Number(ap && ap.lat), lon = Number(ap && ap.lon);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
  L.circleMarker([lat, lon], {
    pane: 'lvRoutes', radius: 5, color: '#ffffff', weight: 2, fillColor: '#07111a', fillOpacity: 1, interactive: false,
  }).addTo(layer).bindTooltip(ap.iata || ap.icao || '', {
    permanent: true, direction: dir, offset: [0, dir === 'top' ? -6 : 6], className: 'fmap-airport-tip',
  });
}

function liveTabDraw() {
  const map = LIVE_TAB.map;
  const trails = LIVE_TAB.trailsLayer;
  const routes = LIVE_TAB.routesLayer;
  const selLayer = LIVE_TAB.selectedLayer;
  const markers = LIVE_TAB.markersLayer;
  if (!map || !trails || !routes || !selLayer || !markers) return;
  routes.clearLayers();
  selLayer.clearLayers();
  if (!LIVE_TAB.trailLayers) LIVE_TAB.trailLayers = {};
  const records = LIVE_TAB.flights;
  const selected = records.find((r) => r.id === LIVE_TAB.selectedId) || null;

  // Flown trails (altitude-coloured path from the tracker snapshots): one layer group per flight,
  // rebuilt only when that flight's trail snapshot, point count or selected weight actually changes —
  // polls that don't bring a new trail snapshot leave the polylines untouched.
  const trailKeep = new Set(records.map((r) => String(r.flightId)));
  for (const id of Object.keys(LIVE_TAB.trailLayers)) {
    if (trailKeep.has(id)) continue;
    try { trails.removeLayer(LIVE_TAB.trailLayers[id].layer); } catch { /* ignore */ }
    delete LIVE_TAB.trailLayers[id];
  }
  for (const rec of records) {
    const isSel = Boolean(selected && rec.id === selected.id);
    const key = String(rec.flightId);
    const trailEntry = LIVE_MAP.trailCache[key];
    const trailPts = (trailEntry?.points || []).filter((p) => p && Number.isFinite(Number(p.lat)) && Number.isFinite(Number(p.lon)));
    const sig = `${trailEntry?.at || 0}:${trailPts.length}:${isSel ? 1 : 0}`;
    const prev = LIVE_TAB.trailLayers[key];
    if (prev && prev.sig === sig) continue;
    if (prev) { try { trails.removeLayer(prev.layer); } catch { /* ignore */ } }
    const layer = L.layerGroup();
    if (trailPts.length > 1) {
      const maxPts = 420;
      const step = Math.max(1, Math.ceil(trailPts.length / maxPts));
      const sampled = [];
      for (let i = 0; i < trailPts.length; i += step) sampled.push(trailPts[i]);
      if (sampled[sampled.length - 1] !== trailPts[trailPts.length - 1]) sampled.push(trailPts[trailPts.length - 1]);
      for (let i = 1; i < sampled.length; i += 1) {
        const p1 = sampled[i - 1], p2 = sampled[i];
        const lat1 = Number(p1.lat), lon1 = Number(p1.lon), lat2 = Number(p2.lat), lon2 = Number(p2.lon);
        if (![lat1, lon1, lat2, lon2].every(Number.isFinite)) continue;
        const alt1 = Number(p1.alt_ft), alt2 = Number(p2.alt_ft);
        const alt = Number.isFinite(alt1) && Number.isFinite(alt2)
          ? (alt1 + alt2) / 2
          : (Number.isFinite(alt1) ? alt1 : (Number.isFinite(alt2) ? alt2 : null));
        L.polyline([[lat1, lon1], [lat2, lon2]], {
          pane: 'lvRoutes', color: flightMapAltColor(alt), weight: isSel ? 3.4 : 2.4, opacity: 0.95,
          lineCap: 'round', lineJoin: 'round', interactive: false,
        }).addTo(layer);
      }
    }
    layer.addTo(trails);
    LIVE_TAB.trailLayers[key] = { sig, layer };
  }

  for (const rec of records) {
    const isSel = Boolean(selected && rec.id === selected.id);
    // Airports: grey circle with a small red dot (departure / arrival).
    for (const ap of [rec.origin, rec.dest]) {
      const lat = Number(ap && ap.lat), lon = Number(ap && ap.lon);
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
      L.circleMarker([lat, lon], { pane: 'lvRoutes', radius: 5, stroke: false, fill: true, fillColor: '#8b9299', fillOpacity: 0.95, interactive: false }).addTo(routes);
      L.circleMarker([lat, lon], { pane: 'lvRoutes', radius: 2, stroke: false, fill: true, fillColor: '#e60005', fillOpacity: 1, interactive: false }).addTo(routes);
    }
    if (!isSel) continue;
    // Selected flight: its SimBrief OFP route in white, with airport code labels.
    const pts = flightMapSimpleCurve(rec);
    if (pts.length > 1) {
      addFlightMapRoute(routes, pts, {
        pane: 'lvRoutes', color: '#ffffff', weight: 2.4, opacity: 0.95,
        lineCap: 'round', lineJoin: 'round', interactive: false,
      });
    }
    if (rec.origin) addLiveTabAirportLabel(selLayer, rec.origin, 'top');
    if (rec.dest) addLiveTabAirportLabel(selLayer, rec.dest, 'bottom');
  }
  // Planes: one cached marker per flight, moved in place between polls (never cleared/recreated).
  if (!LIVE_TAB.markerCache) LIVE_TAB.markerCache = new Map();
  const keep = new Set(records.map((r) => r.id));
  for (const [id, marker] of Array.from(LIVE_TAB.markerCache.entries())) {
    if (keep.has(id)) continue;
    try { markers.removeLayer(marker); } catch { /* ignore */ }
    LIVE_TAB.markerCache.delete(id);
  }
  for (const a of records) {
    const isSel = Boolean(selected && selected.id === a.id);
    const size = isSel ? 32 : 25;
    const iconKey = `${size}:${isSel ? 1 : 0}`;
    const labelHtml = liveTabLabelHtml(a);
    let marker = LIVE_TAB.markerCache.get(a.id);
    if (!marker) {
      marker = L.marker([a.lat, a.lon], {
        icon: flightMapPlaneIcon(a, { size, selected: isSel, label: labelHtml }),
        zIndexOffset: isSel ? 2000 : 1000,
        riseOnHover: false,
        keyboard: false,
      });
      // Content is a function so every hover renders the latest poll data without rebuilding the tooltip.
      marker.bindTooltip(() => liveTabTipHtml(marker._record || a), {
        direction: 'top', offset: [0, -(size / 2 + 12)], opacity: 1, className: 'lv-plane-tip',
      });
      marker.on('click', () => { LIVE_TAB.selectedId = a.id; updateLiveTab(); });
      marker.addTo(markers);
      marker._lvIconKey = iconKey;
      marker._lvLabelHtml = labelHtml;
      LIVE_TAB.markerCache.set(a.id, marker);
    } else {
      marker.setLatLng([a.lat, a.lon]);
      marker.setZIndexOffset(isSel ? 2000 : 1000);
      if (marker._lvIconKey !== iconKey || marker._lvLabelHtml !== labelHtml) {
        marker.setIcon(flightMapPlaneIcon(a, { size, selected: isSel, label: labelHtml }));
        marker._lvIconKey = iconKey;
        marker._lvLabelHtml = labelHtml;
      } else {
        const svg = marker.getElement()?.querySelector('svg');
        if (svg) svg.style.transform = `rotate(${Number(a.heading) || 0}deg)`;
      }
    }
    marker._record = a;
  }
  updateLiveTabLabels();
}

function fitLiveTabMap({ animate = true } = {}) {
  const map = LIVE_TAB.map;
  if (!map) return;
  const points = [];
  for (const a of LIVE_TAB.flights) {
    const route = flightMapRoutePoints(a);
    if (route.length) route.forEach((p) => points.push([p.lat, p.lon]));
    else if (a.origin) points.push([a.origin.lat, a.origin.lon]);
    if (a.dest) points.push([a.dest.lat, a.dest.lon]);
  }
  if (!points.length) { map.setView([47.46, 8.55], 5, { animate }); updateLiveTabLabels(); return; }
  const bounds = L.latLngBounds(points);
  if (bounds.getNorth() - bounds.getSouth() < 0.2 && bounds.getEast() - bounds.getWest() < 0.2) {
    map.setView(points[0], 5, { animate });
  } else {
    map.fitBounds(bounds.pad(0.12), { maxZoom: 6, animate });
  }
  updateLiveTabLabels();
}

function liveTabRenderCard(force = false) {
  const host = $('#lv-card');
  if (!host) return;
  const a = LIVE_TAB.flights.find((x) => x.id === LIVE_TAB.selectedId) || null;
  const html = a
    ? liveMapCardHtml(a, LIVE_TAB.dropOpen)
    : '<div class="lv-empty-card"><b>No live flights right now</b><span>When a flight goes live, its live position, route and flight card appear here automatically.</span></div>';
  if (!force && host.dataset.html === html) return;
  host.dataset.html = html;
  host.innerHTML = html;
}

function updateLiveTab(forceFit = false) {
  if (state.activeTab !== 'livemap' || document.hidden || uiSuspended()) return;
  const map = ensureLiveTabMap();
  if (!map) return;
  const records = liveTabRecords();
  LIVE_TAB.flights = records;
  LIVE_TAB.builtAt = Date.now();
  if (!records.some((r) => r.id === LIVE_TAB.selectedId)) {
    LIVE_TAB.selectedId = records.length ? records[0].id : null;
  }
  const selected = records.find((r) => r.id === LIVE_TAB.selectedId) || null;
  const chips = $('#lv-chips');
  if (chips) {
    const chipsHtml = records.map((r) => {
      const o = r.origin?.iata || r.origin?.icao || '?';
      const d = r.dest?.iata || r.dest?.icao || '?';
      const on = Boolean(selected && r.id === selected.id);
      return `<button type="button" class="lv-chip${on ? ' active' : ''}" data-lv-select="${esc(r.id)}" role="tab" aria-selected="${on ? 'true' : 'false'}"><b class="mono">${esc(r.flight || r.callsign || 'Flight')}</b><span>${esc(o)} &rarr; ${esc(d)}</span></button>`;
    }).join('');
    if (chips.dataset.html !== chipsHtml) { chips.dataset.html = chipsHtml; chips.innerHTML = chipsHtml; }
  }
  for (const r of records) {
    ensureFlightMapTrail(r.flightId);   // altitude trail (flown path) for every live flight
    if (r.ref) ensureOfpPlan(r.ref);    // SimBrief OFP navlog route when missing
  }
  liveTabDraw();
  const fitKey = records.map((r) => r.id).join(',');
  if (forceFit || fitKey !== LIVE_TAB.fitKey) {
    LIVE_TAB.fitKey = fitKey;
    if (records.length) setTimeout(() => { if (LIVE_TAB.map === map && state.activeTab === 'livemap') fitLiveTabMap({ animate: false }); }, 90);
    else map.setView([47.46, 8.55], 5, { animate: false });
  }
  liveTabRenderCard();
  liveTabUpdateChrome();
  liveTabUpdateWxLabel();
  updateLiveTabLabels();
}

function renderLiveMapTab() {
  if (state.activeTab !== 'livemap' || document.hidden || uiSuspended()) return;
  const map = ensureLiveTabMap();
  if (!map) return;
  try { map.invalidateSize(); } catch { /* ignore */ }
  updateLiveTab(true);
  if (LIVE_TAB.radarOn && !LIVE_TAB.radarLayers) {
    $('#lv-radar-btn')?.classList.add('is-loading');
    liveTabEnsureRadar().finally(() => $('#lv-radar-btn')?.classList.remove('is-loading'));
  }
  setTimeout(() => {
    if (LIVE_TAB.map !== map) return;
    try { map.invalidateSize(); } catch { /* ignore */ }
    updateLiveTabMinZoom();
  }, 80);
  liveTabUpdateChrome();
  liveTabUpdateWxLabel();
}

function closeLiveTabMenu() {
  const menu = $('#lv-menu');
  const gear = $('#lv-gear-btn');
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  gear?.setAttribute('aria-expanded', 'false');
  gear?.classList.remove('active');
}

(function initLiveTabEvents() {
  const root = $('#tab-livemap');
  if (!root) return;
  root.addEventListener('click', (ev) => {
    const gearBtn = ev.target.closest('#lv-gear-btn');
    if (gearBtn) {
      const menu = $('#lv-menu');
      if (!menu) return;
      const open = menu.hidden;
      menu.hidden = !open;
      gearBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      gearBtn.classList.toggle('active', open);
      return;
    }
    const selectBtn = ev.target.closest('[data-lv-select]');
    if (selectBtn) {
      closeLiveTabMenu();
      LIVE_TAB.selectedId = selectBtn.dataset.lvSelect;
      updateLiveTab();
      return;
    }
    const zoomBtn = ev.target.closest('[data-lv-zoom]');
    if (zoomBtn && LIVE_TAB.map) {
      const action = zoomBtn.dataset.lvZoom;
      if (action === 'in') LIVE_TAB.map.zoomIn();
      else if (action === 'out') LIVE_TAB.map.zoomOut();
      else { fitLiveTabMap({ animate: true }); closeLiveTabMenu(); }
      return;
    }
    const layerBtn = ev.target.closest('[data-lv-layer]');
    if (layerBtn) {
      if (layerBtn.dataset.lvLayer === 'radar') { toggleLiveTabRadar(); closeLiveTabMenu(); }
      return;
    }
    const dropBtn = ev.target.closest('[data-fr-toggle]');
    if (dropBtn) {
      const drop = dropBtn.closest('[data-fr-drop]');
      const key = dropBtn.dataset.frToggle;
      const isOpen = !(drop && drop.classList.contains('open'));
      if (LIVE_TAB.dropOpen) LIVE_TAB.dropOpen[key] = isOpen;
      if (drop) drop.classList.toggle('open', isOpen);
      dropBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      const body = drop?.querySelector('.fr-drop-body');
      if (body) body.hidden = !isOpen;
      return;
    }
    const followBtn = ev.target.closest('[data-map-follow]');
    if (followBtn) { toggleFollowFlight(followBtn.dataset.mapFollow); return; }
    const openBtn = ev.target.closest('[data-map-open-flight]');
    if (openBtn) { openFlightInRotation(openBtn.dataset.mapOpenFlight); return; }
  });
  // Close the gear menu on any click outside it, or on Escape.
  document.addEventListener('click', (ev) => {
    const menu = $('#lv-menu');
    if (!menu || menu.hidden) return;
    if (ev.target.closest('#lv-menu') || ev.target.closest('#lv-gear-btn')) return;
    closeLiveTabMenu();
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') closeLiveTabMenu();
  });
})();

/* ---------- In-flight music player: floating bubble, marquee pill and YouTube Music / Audiomack panel ---------- */

const MUSIC_STORE_KEY = 'swiss_dispatch_music_v1';
const MUSIC_MAX_QUEUE = 60;
const MUSIC_MAX_FAVORITES = 100;
const MUSIC_PROVIDER_LABEL = { youtube: 'YouTube Music', audiomack: 'Audiomack' };
const MUSIC_PROVIDER_SHORT = { youtube: 'YT Music', audiomack: 'Audiomack' };

const MUSIC_STATE = {
  queue: [],
  favorites: [],
  libraryTab: '',
  index: -1,
  volume: 70,
  expanded: false,
  playing: false,
  ytPlayer: null,
  ytReady: false,
  ytLoading: false,
  ytLoadedVideoId: '',
  ytApiPromise: null,
  ytPending: null,
  ytMetaTimers: [],
  amLoadedKey: '',
  progressTimer: null,
  marqueeRaf: 0,
  resolvingMissing: false,
  searchQuery: '',
  searchResults: [],
  searchError: '',
  searching: false,
  searchSeq: 0,
  presenceSig: null,
  initialized: false,
};

function musicSafeDecode(value) {
  try { return decodeURIComponent(String(value || '')); } catch (e) { return String(value || ''); }
}

function musicTitleCase(value) {
  return musicSafeDecode(value).replace(/[-_]+/g, ' ').trim().split(/\s+/).filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1)).join(' ');
}

function musicYoutubeTrack(videoId) {
  return {
    provider: 'youtube',
    url: `https://music.youtube.com/watch?v=${videoId}`,
    videoId,
    embedSrc: '',
    title: 'YouTube Music track',
    artist: 'YouTube Music',
    thumbnail: `https://i.ytimg.com/vi/${videoId}/mqdefault.jpg`,
    resolved: false,
  };
}

function parseMusicLink(rawInput) {
  let raw = String(rawInput || '').trim();
  if (!raw) return null;
  const iframe = raw.match(/<iframe[^>]+src=["']([^"']+)["']/i);
  if (iframe) raw = iframe[1].trim();
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(raw)) {
    if (/^(javascript|data|file|vbscript):/i.test(raw)) return null;
    raw = `https://${raw}`;
  }
  let u;
  try { u = new URL(raw); } catch (e) { return null; }
  if (!/^https?:$/.test(u.protocol)) return null;
  const host = u.hostname.toLowerCase().replace(/^www\./, '');
  if (['youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtube-nocookie.com', 'youtu.be'].includes(host)) {
    let id = '';
    if (host === 'youtu.be') {
      const short = u.pathname.match(/^\/([A-Za-z0-9_-]{11})(?:[/?]|$)/);
      if (short) id = short[1];
    } else {
      id = u.searchParams.get('v') || '';
      if (!/^[A-Za-z0-9_-]{11}$/.test(id)) {
        const pathMatch = u.pathname.match(/^\/(?:shorts|embed|live|v)\/([A-Za-z0-9_-]{11})(?:[/?]|$)/);
        id = pathMatch ? pathMatch[1] : '';
      }
    }
    return /^[A-Za-z0-9_-]{11}$/.test(id) ? musicYoutubeTrack(id) : null;
  }
  if (host === 'audiomack.com') {
    const segments = u.pathname.split('/').filter(Boolean).map(musicSafeDecode);
    let kind = '';
    let artist = '';
    let slug = '';
    if (segments.length >= 4 && segments[0].toLowerCase() === 'embed') {
      kind = segments[1].toLowerCase();
      artist = segments[2];
      slug = segments[3];
    } else if (segments.length >= 3) {
      artist = segments[0];
      kind = segments[1].toLowerCase();
      slug = segments[2];
    }
    if (!['song', 'album', 'playlist'].includes(kind) || !artist || !slug) return null;
    const encArtist = encodeURIComponent(artist);
    const encSlug = encodeURIComponent(slug);
    return {
      provider: 'audiomack',
      url: `https://audiomack.com/${encArtist}/${kind}/${encSlug}`,
      videoId: '',
      embedSrc: `https://audiomack.com/embed/${kind}/${encArtist}/${encSlug}`,
      title: musicTitleCase(slug) || 'Audiomack track',
      artist: musicTitleCase(artist) || 'Audiomack',
      thumbnail: '',
      resolved: false,
    };
  }
  return null;
}

function musicExtractLinks(text) {
  const raw = String(text || '').trim();
  if (!raw) return [];
  const iframeRe = /<iframe[^>]+src=["']([^"']+)["'][^>]*>/gi;
  const fromIframes = [];
  let match;
  while ((match = iframeRe.exec(raw))) fromIframes.push(match[1]);
  if (fromIframes.length) return fromIframes;
  return raw.split(/[\s,]+/).map((part) => part.trim()).filter(Boolean);
}

function musicLooksLikeLink(text) {
  const raw = String(text || '').trim();
  if (!raw) return false;
  if (/<iframe[^>]+src=/i.test(raw)) return true;
  return /(?:https?:\/\/|(?:www\.|music\.|m\.)?youtube\.com\/|youtu\.be\/|(?:www\.)?audiomack\.com\/)/i.test(raw);
}

function musicTrackKey(track) {
  if (!track) return '';
  return track.provider === 'youtube' ? `yt:${track.videoId}` : `am:${track.embedSrc}`;
}

function musicCurrent() {
  return MUSIC_STATE.queue[MUSIC_STATE.index] || null;
}

function musicHeartIcons() {
  return '<svg class="music-ic ic-heart-on" aria-hidden="true" focusable="false"><use href="#music-ic-heart"></use></svg>'
    + '<svg class="music-ic ic-heart-off" aria-hidden="true" focusable="false"><use href="#music-ic-heart-o"></use></svg>';
}

function musicFavoriteIndex(track) {
  if (!track) return -1;
  const key = musicTrackKey(track);
  return MUSIC_STATE.favorites.findIndex((fav) => musicTrackKey(fav) === key);
}

function musicIsFavorite(track) {
  return musicFavoriteIndex(track) >= 0;
}

function musicToggleFavorite(track) {
  if (!track) return;
  const key = musicTrackKey(track);
  const index = MUSIC_STATE.favorites.findIndex((fav) => musicTrackKey(fav) === key);
  if (index >= 0) {
    MUSIC_STATE.favorites.splice(index, 1);
    if (!MUSIC_STATE.favorites.length && MUSIC_STATE.libraryTab === 'favorites') MUSIC_STATE.libraryTab = '';
  } else {
    if (MUSIC_STATE.favorites.length >= MUSIC_MAX_FAVORITES) {
      toast(`Favorites is full (${MUSIC_MAX_FAVORITES} songs).`, 'error');
      return;
    }
    MUSIC_STATE.favorites.push({ ...track, duration: '' });
  }
  musicPersist();
  musicUpdateUi();
}

function musicEffectiveTab() {
  const tab = MUSIC_STATE.libraryTab;
  if (tab === 'favorites') return 'favorites';
  if (tab === 'queue') return 'queue';
  if (!MUSIC_STATE.queue.length && MUSIC_STATE.favorites.length) return 'favorites';
  return 'queue';
}

function musicPlayFavorite(index) {
  const favorite = MUSIC_STATE.favorites[index];
  if (!favorite) return;
  const key = musicTrackKey(favorite);
  let found = MUSIC_STATE.queue.findIndex((track) => musicTrackKey(track) === key);
  if (found < 0) {
    if (MUSIC_STATE.queue.length >= MUSIC_MAX_QUEUE) {
      toast(`The music queue is full (${MUSIC_MAX_QUEUE} tracks).`, 'error');
      return;
    }
    MUSIC_STATE.queue.push({ ...favorite, duration: '' });
    found = MUSIC_STATE.queue.length - 1;
  }
  MUSIC_STATE.index = found;
  musicPersist();
  musicPlayCurrent(true);
  musicUpdateUi();
}

function musicStoredTrack(track) {
  return {
    provider: track.provider,
    url: track.url,
    videoId: track.videoId || '',
    embedSrc: track.embedSrc || '',
    title: track.title,
    artist: track.artist,
    thumbnail: track.thumbnail || '',
    resolved: !!track.resolved,
  };
}

function musicRestoreTrack(item) {
  if (!item || typeof item !== 'object') return null;
  const parsed = parseMusicLink(item.url || item.embedSrc || item.videoId || '');
  if (!parsed) return null;
  if (item.provider && parsed.provider !== item.provider) return null;
  if (parsed.provider === 'youtube' && item.videoId && parsed.videoId !== item.videoId) return null;
  if (parsed.provider === 'audiomack' && item.embedSrc && parsed.embedSrc !== item.embedSrc) return null;
  parsed.title = String(item.title || parsed.title).trim() || parsed.title;
  parsed.artist = String(item.artist || parsed.artist).trim() || parsed.artist;
  parsed.thumbnail = String(item.thumbnail || parsed.thumbnail || '').trim();
  parsed.resolved = !!item.resolved;
  return parsed;
}

function musicSyncFavoriteMeta(key, source) {
  if (!key || !source) return;
  MUSIC_STATE.favorites.forEach((fav) => {
    if (musicTrackKey(fav) !== key) return;
    if (source.title) fav.title = source.title;
    if (source.artist) fav.artist = source.artist;
    if (source.thumbnail) fav.thumbnail = source.thumbnail;
    fav.resolved = true;
  });
}

function musicPersist() {
  try {
    const queue = MUSIC_STATE.queue.map(musicStoredTrack);
    const favorites = MUSIC_STATE.favorites.map(musicStoredTrack);
    localStorage.setItem(MUSIC_STORE_KEY, JSON.stringify({
      queue, favorites, index: MUSIC_STATE.index, volume: MUSIC_STATE.volume,
    }));
  } catch (e) { /* storage blocked */ }
}

function musicLoadSaved() {
  try {
    const raw = localStorage.getItem(MUSIC_STORE_KEY);
    if (!raw) return;
    const saved = JSON.parse(raw);
    const list = Array.isArray(saved && saved.queue) ? saved.queue : [];
    const favList = Array.isArray(saved && saved.favorites) ? saved.favorites : [];
    const savedVolume = Number(saved && saved.volume);
    MUSIC_STATE.volume = Number.isFinite(savedVolume) ? Math.max(0, Math.min(100, Math.round(savedVolume))) : 70;
    for (const item of list) {
      if (MUSIC_STATE.queue.length >= MUSIC_MAX_QUEUE) break;
      const parsed = musicRestoreTrack(item);
      if (!parsed) continue;
      if (MUSIC_STATE.queue.some((track) => musicTrackKey(track) === musicTrackKey(parsed))) continue;
      MUSIC_STATE.queue.push(parsed);
    }
    for (const item of favList) {
      if (MUSIC_STATE.favorites.length >= MUSIC_MAX_FAVORITES) break;
      const parsed = musicRestoreTrack(item);
      if (!parsed) continue;
      if (MUSIC_STATE.favorites.some((track) => musicTrackKey(track) === musicTrackKey(parsed))) continue;
      MUSIC_STATE.favorites.push(parsed);
    }
    const savedIndex = Number(saved && saved.index);
    MUSIC_STATE.index = MUSIC_STATE.queue.length
      ? Math.max(0, Math.min(MUSIC_STATE.queue.length - 1, Number.isFinite(savedIndex) ? Math.trunc(savedIndex) : 0))
      : -1;
  } catch (e) {
    MUSIC_STATE.queue = [];
    MUSIC_STATE.favorites = [];
    MUSIC_STATE.index = -1;
  }
}

async function musicResolveMeta(track) {
  if (!track || track.resolved || track.resolving) return;
  const key = musicTrackKey(track);
  track.resolving = true;
  try {
    const data = await api(`/api/music/resolve?url=${encodeURIComponent(track.url)}`, { timeout: 9000 });
    const live = MUSIC_STATE.queue.find((item) => musicTrackKey(item) === key);
    if (!live) return;
    if (data && data.title) live.title = String(data.title).trim() || live.title;
    if (data && data.artist) live.artist = String(data.artist).trim() || live.artist;
    if (data && data.thumbnail) live.thumbnail = String(data.thumbnail).trim() || live.thumbnail;
    live.resolved = true;
    musicSyncFavoriteMeta(key, live);
    musicPersist();
    musicUpdateUi();
  } catch (e) {
    track.resolved = true;
  } finally {
    track.resolving = false;
  }
}

async function musicResolveMissingMeta() {
  if (MUSIC_STATE.resolvingMissing) return;
  MUSIC_STATE.resolvingMissing = true;
  try {
    for (const track of [...MUSIC_STATE.queue]) {
      if (!MUSIC_STATE.queue.includes(track)) continue;
      if (!track.resolved && !track.resolving) await musicResolveMeta(track);
    }
  } finally {
    MUSIC_STATE.resolvingMissing = false;
  }
}

function musicFormatTime(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
}

function musicLoadYouTubeApi() {
  if (window.YT && typeof window.YT.Player === 'function') return Promise.resolve(window.YT);
  if (MUSIC_STATE.ytApiPromise) return MUSIC_STATE.ytApiPromise;
  MUSIC_STATE.ytApiPromise = new Promise((resolve, reject) => {
    const previousReady = window.onYouTubeIframeAPIReady;
    window.onYouTubeIframeAPIReady = () => {
      try { if (typeof previousReady === 'function') previousReady(); } catch (e) { /* ignore */ }
      if (window.YT && typeof window.YT.Player === 'function') resolve(window.YT);
      else reject(new Error('The YouTube player did not initialise.'));
    };
    const script = document.createElement('script');
    script.src = 'https://www.youtube.com/iframe_api';
    script.async = true;
    script.onerror = () => {
      MUSIC_STATE.ytApiPromise = null;
      reject(new Error('Could not load the YouTube player. Check your internet connection.'));
    };
    document.head.appendChild(script);
  });
  return MUSIC_STATE.ytApiPromise;
}

function musicClearYtTimers() {
  MUSIC_STATE.ytMetaTimers.forEach((id) => clearTimeout(id));
  MUSIC_STATE.ytMetaTimers = [];
}

function musicScheduleYtMeta() {
  musicClearYtTimers();
  MUSIC_STATE.ytMetaTimers = [400, 1400, 3200].map((ms) => setTimeout(musicSyncYtMeta, ms));
}

function musicSyncYtMeta() {
  const track = musicCurrent();
  if (!track || track.provider !== 'youtube' || !MUSIC_STATE.ytReady || !MUSIC_STATE.ytPlayer) return;
  let data = null;
  try { data = MUSIC_STATE.ytPlayer.getVideoData && MUSIC_STATE.ytPlayer.getVideoData(); } catch (e) { data = null; }
  if (!data) return;
  if (data.video_id && data.video_id !== track.videoId) return;
  const title = String(data.title || '').trim();
  const artist = String(data.author || '').trim();
  let changed = false;
  if (title && title !== track.title) { track.title = title; changed = true; }
  if (artist && artist !== 'YouTube' && artist !== track.artist) { track.artist = artist; changed = true; }
  if (!changed) return;
  track.resolved = true;
  musicSyncFavoriteMeta(musicTrackKey(track), track);
  musicPersist();
  musicUpdateUi();
}

function musicUpdateStage(track) {
  const stage = $('#music-stage');
  const ytHost = $('#music-yt-host');
  const amHost = $('#music-am-host');
  const empty = $('#music-stage-empty');
  if (!stage || !ytHost || !amHost || !empty) return;
  const isYt = !!track && track.provider === 'youtube';
  const isAm = !!track && track.provider === 'audiomack';
  stage.classList.toggle('is-audiomack', isAm);
  ytHost.hidden = !isYt;
  amHost.hidden = !isAm;
  const emptyTitle = $('#music-stage-empty-title');
  const emptyText = $('#music-stage-empty-text');
  if (!track) {
    empty.hidden = false;
    if (emptyTitle) emptyTitle.textContent = 'Ready when you are';
    if (emptyText) emptyText.textContent = 'Paste a YouTube Music or Audiomack link to set the mood.';
    return;
  }
  if (isYt && MUSIC_STATE.ytPlayer && MUSIC_STATE.ytLoadedVideoId === track.videoId) {
    empty.hidden = true;
    return;
  }
  if (isAm && amHost.querySelector('iframe')) {
    empty.hidden = true;
    return;
  }
  empty.hidden = false;
  if (isYt) {
    const loading = MUSIC_STATE.playing || !!MUSIC_STATE.ytPending;
    if (emptyTitle) emptyTitle.textContent = loading ? 'Tuning in…' : 'Cued up';
    if (emptyText) emptyText.textContent = loading
      ? 'Getting your track ready — playback starts as soon as the player has loaded.'
      : 'Press play to start this track.';
  } else {
    const loading = MUSIC_STATE.playing;
    if (emptyTitle) emptyTitle.textContent = loading ? 'Opening Audiomack…' : 'Ready when you are';
    if (emptyText) emptyText.textContent = loading
      ? 'The player will appear here in a moment.'
      : 'Use the play button in the Audiomack player above.';
  }
}

function musicStopAudiomack() {
  const host = $('#music-am-host');
  if (host) {
    host.replaceChildren();
    host.hidden = true;
  }
  MUSIC_STATE.amLoadedKey = '';
}

function musicLoadAudiomack(track, autoplay) {
  const host = $('#music-am-host');
  if (!host) return;
  const iframe = document.createElement('iframe');
  iframe.src = `${track.embedSrc}${autoplay ? '?autoplay=1' : ''}`;
  iframe.title = 'Audiomack player';
  iframe.setAttribute('scrolling', 'no');
  iframe.setAttribute('frameborder', '0');
  iframe.setAttribute('allow', 'autoplay; encrypted-media; fullscreen');
  iframe.setAttribute('allowfullscreen', '');
  host.replaceChildren(iframe);
  host.hidden = false;
  MUSIC_STATE.amLoadedKey = musicTrackKey(track);
  musicUpdateStage(track);
}

function musicOnYtReady(ev) {
  MUSIC_STATE.ytReady = true;
  MUSIC_STATE.ytLoading = false;
  const pending = MUSIC_STATE.ytPending;
  MUSIC_STATE.ytPending = null;
  try { ev.target.setVolume(MUSIC_STATE.volume); } catch (e) { /* ignore */ }
  const track = musicCurrent();
  if (pending && track && track.provider === 'youtube') {
    if (pending.videoId !== track.videoId) {
      MUSIC_STATE.ytLoadedVideoId = track.videoId;
      try {
        if (MUSIC_STATE.playing) ev.target.loadVideoById({ videoId: track.videoId, startSeconds: 0 });
        else ev.target.cueVideoById({ videoId: track.videoId });
      } catch (e) { /* ignore */ }
    } else {
      MUSIC_STATE.ytLoadedVideoId = track.videoId;
      if (pending.autoplay) {
        try { ev.target.playVideo(); } catch (e) { /* ignore */ }
        MUSIC_STATE.playing = true;
      }
    }
  } else if (!track || track.provider !== 'youtube') {
    try { ev.target.stopVideo(); } catch (e) { /* ignore */ }
  }
  musicUpdateStage(track);
  musicSyncYtMeta();
  musicScheduleYtMeta();
  musicUpdateUi();
}

function musicOnYtState(ev) {
  const track = musicCurrent();
  if (!track || track.provider !== 'youtube') return;
  const state = Number(ev && ev.data);
  if (state === 1 || state === 3) {
    MUSIC_STATE.playing = true;
    if (state === 1) musicScheduleYtMeta();
  } else if (state === -1 || state === 2 || state === 5) {
    MUSIC_STATE.playing = false;
  } else if (state === 0) {
    MUSIC_STATE.playing = false;
    if (MUSIC_STATE.index < MUSIC_STATE.queue.length - 1) {
      MUSIC_STATE.index += 1;
      musicPersist();
      musicPlayCurrent(true);
      return;
    }
  }
  musicUpdateProgressTimer();
  musicUpdateUi();
}

function musicOnYtError() {
  MUSIC_STATE.playing = false;
  const track = musicCurrent();
  toast(`This YouTube track cannot be embedded${track && track.title ? `: ${track.title}` : ''}. Try another version of the song.`, 'error');
  musicUpdateStage(track);
  musicUpdateUi();
}

async function musicStartYoutube(track, autoplay) {
  const videoId = track.videoId;
  if (MUSIC_STATE.ytReady && MUSIC_STATE.ytPlayer) {
    try {
      if (autoplay) MUSIC_STATE.ytPlayer.loadVideoById({ videoId, startSeconds: 0 });
      else MUSIC_STATE.ytPlayer.cueVideoById({ videoId });
      MUSIC_STATE.ytLoadedVideoId = videoId;
      MUSIC_STATE.playing = !!autoplay;
      musicScheduleYtMeta();
      musicUpdateUi();
    } catch (e) {
      MUSIC_STATE.playing = false;
      musicUpdateUi();
      toast('Could not start YouTube Music playback.', 'error');
    }
    return;
  }
  MUSIC_STATE.ytPending = { videoId, autoplay: !!autoplay };
  musicUpdateStage(track);
  let YT;
  try {
    YT = await musicLoadYouTubeApi();
  } catch (e) {
    MUSIC_STATE.ytPending = null;
    if (musicCurrent() === track) {
      MUSIC_STATE.playing = false;
      musicUpdateUi();
      toast((e && e.message) || 'Could not load the YouTube player.', 'error');
    }
    return;
  }
  if (musicCurrent() !== track || track.provider !== 'youtube') return;
  if (MUSIC_STATE.ytPlayer) return; // another start call is already creating the player
  const host = $('#music-yt-host');
  if (!host) return;
  host.innerHTML = '<div id="music-yt-frame"></div>';
  try {
    MUSIC_STATE.ytLoading = true;
    MUSIC_STATE.ytPlayer = new YT.Player('music-yt-frame', {
      width: '100%',
      height: '100%',
      videoId,
      playerVars: {
        autoplay: autoplay ? 1 : 0,
        playsinline: 1,
        rel: 0,
        iv_load_policy: 3,
        fs: 0,
        controls: 0, // one set of controls only: the lounge deck below the video window
        disablekb: 1,
        modestbranding: 1,
        origin: location.origin,
      },
      events: { onReady: musicOnYtReady, onStateChange: musicOnYtState, onError: musicOnYtError },
    });
  } catch (e) {
    MUSIC_STATE.ytLoading = false;
    MUSIC_STATE.ytPending = null;
    MUSIC_STATE.ytPlayer = null;
    MUSIC_STATE.playing = false;
    host.replaceChildren();
    musicUpdateUi();
    toast('Could not start YouTube Music playback.', 'error');
    return;
  }
  MUSIC_STATE.ytLoadedVideoId = videoId;
  MUSIC_STATE.playing = !!autoplay;
  musicUpdateUi();
}

function musicPlayCurrent(autoplay) {
  const track = musicCurrent();
  if (!track) return;
  if (!track.resolved && !track.resolving) musicResolveMeta(track);
  musicUpdateStage(track);
  if (track.provider === 'youtube') {
    musicStopAudiomack();
    MUSIC_STATE.playing = !!autoplay;
    musicUpdateUi();
    musicStartYoutube(track, !!autoplay);
    return;
  }
  musicClearYtTimers();
  MUSIC_STATE.ytPending = null;
  if (MUSIC_STATE.ytReady && MUSIC_STATE.ytPlayer) {
    try { MUSIC_STATE.ytPlayer.stopVideo(); } catch (e) { /* ignore */ }
  }
  MUSIC_STATE.playing = !!autoplay;
  musicLoadAudiomack(track, !!autoplay);
  musicUpdateUi();
}

function musicTogglePlay() {
  const track = musicCurrent();
  if (!track) return;
  if (track.provider === 'audiomack') {
    const loaded = !!$('#music-am-host')?.querySelector('iframe');
    if (!loaded) musicPlayCurrent(true);
    musicSetExpanded(true);
    return;
  }
  if (MUSIC_STATE.playing) {
    if (MUSIC_STATE.ytReady && MUSIC_STATE.ytPlayer) {
      try { MUSIC_STATE.ytPlayer.pauseVideo(); } catch (e) { /* ignore */ }
    }
    MUSIC_STATE.playing = false;
    musicUpdateUi();
    return;
  }
  let state = -1;
  try { state = MUSIC_STATE.ytReady && MUSIC_STATE.ytPlayer ? Number(MUSIC_STATE.ytPlayer.getPlayerState()) : -1; } catch (e) { state = -1; }
  if (state === 2 && MUSIC_STATE.ytLoadedVideoId === track.videoId) {
    try {
      MUSIC_STATE.ytPlayer.playVideo();
      MUSIC_STATE.playing = true;
      musicScheduleYtMeta();
      musicUpdateUi();
      return;
    } catch (e) { /* fall through to reload */ }
  }
  musicPlayCurrent(true);
}

function musicStep(delta) {
  if (MUSIC_STATE.queue.length < 2) return;
  const count = MUSIC_STATE.queue.length;
  MUSIC_STATE.index = (MUSIC_STATE.index + delta + count) % count;
  musicPersist();
  musicPlayCurrent(true);
}

function musicRemoveAt(index) {
  const queue = MUSIC_STATE.queue;
  if (!Number.isInteger(index) || index < 0 || index >= queue.length) return;
  const wasCurrent = index === MUSIC_STATE.index;
  const wasPlaying = MUSIC_STATE.playing;
  queue.splice(index, 1);
  if (!queue.length) {
    MUSIC_STATE.index = -1;
    MUSIC_STATE.playing = false;
    musicClearYtTimers();
    MUSIC_STATE.ytPending = null;
    if (MUSIC_STATE.ytReady && MUSIC_STATE.ytPlayer) {
      try { MUSIC_STATE.ytPlayer.stopVideo(); } catch (e) { /* ignore */ }
    }
    musicStopAudiomack();
    musicUpdateStage(null);
    musicPersist();
    musicUpdateUi();
    return;
  }
  if (index < MUSIC_STATE.index) MUSIC_STATE.index -= 1;
  if (wasCurrent) {
    MUSIC_STATE.index = Math.min(Math.max(MUSIC_STATE.index, 0), queue.length - 1);
    if (wasPlaying) {
      musicPersist();
      musicPlayCurrent(true);
      return;
    }
    musicClearYtTimers();
    MUSIC_STATE.ytPending = null;
    if (MUSIC_STATE.ytReady && MUSIC_STATE.ytPlayer) {
      try { MUSIC_STATE.ytPlayer.stopVideo(); } catch (e) { /* ignore */ }
    }
    musicStopAudiomack();
    MUSIC_STATE.playing = false;
    musicUpdateStage(musicCurrent());
  }
  musicPersist();
  musicUpdateUi();
}

function musicClearQueue() {
  if (!MUSIC_STATE.queue.length) return;
  MUSIC_STATE.queue = [];
  MUSIC_STATE.index = -1;
  MUSIC_STATE.playing = false;
  musicClearYtTimers();
  MUSIC_STATE.ytPending = null;
  if (MUSIC_STATE.ytReady && MUSIC_STATE.ytPlayer) {
    try { MUSIC_STATE.ytPlayer.stopVideo(); } catch (e) { /* ignore */ }
  }
  musicStopAudiomack();
  musicUpdateStage(null);
  musicPersist();
  musicUpdateUi();
}

function musicUpdateMarquee() {
  const root = $('#music-player');
  const pill = $('#music-pill');
  const marquee = pill && pill.querySelector('.music-pill-marquee');
  const trackEl = $('#music-pill-track');
  if (!root || !pill || !marquee || !trackEl || root.dataset.mode !== 'pill') return;
  const textEl = trackEl.querySelector('.music-pill-text');
  const boxWidth = marquee.clientWidth;
  if (!textEl || !boxWidth) {
    pill.classList.remove('is-overflowing');
    return;
  }
  const textWidth = Math.ceil(textEl.getBoundingClientRect().width);
  const overflow = textWidth > boxWidth - 2;
  pill.classList.toggle('is-overflowing', overflow);
  if (overflow) {
    const seconds = Math.max(7, Math.min(28, Math.round((textWidth + 48) / 28)));
    pill.style.setProperty('--music-marquee-duration', `${seconds}s`);
  }
}

function musicUpdateProgress() {
  const track = musicCurrent();
  const fill = $('#music-progress-fill');
  const curEl = $('#music-time-cur');
  const durEl = $('#music-time-dur');
  if (!fill || !curEl || !durEl) return;
  let current = 0;
  let duration = 0;
  if (track && track.provider === 'youtube' && MUSIC_STATE.ytReady && MUSIC_STATE.ytPlayer) {
    try { current = Number(MUSIC_STATE.ytPlayer.getCurrentTime()) || 0; } catch (e) { current = 0; }
    try { duration = Number(MUSIC_STATE.ytPlayer.getDuration()) || 0; } catch (e) { duration = 0; }
  }
  const pct = duration > 0 ? Math.max(0, Math.min(100, (current / duration) * 100)) : 0;
  fill.style.width = `${pct}%`;
  curEl.textContent = musicFormatTime(current);
  durEl.textContent = musicFormatTime(duration);
}

function musicUpdateProgressTimer() {
  const track = musicCurrent();
  const should = MUSIC_STATE.expanded && MUSIC_STATE.playing && !!track
    && track.provider === 'youtube' && !uiSuspended();
  if (should) {
    musicUpdateProgress();
    if (!MUSIC_STATE.progressTimer) MUSIC_STATE.progressTimer = setInterval(musicUpdateProgress, 1000);
  } else if (MUSIC_STATE.progressTimer) {
    clearInterval(MUSIC_STATE.progressTimer);
    MUSIC_STATE.progressTimer = null;
  }
}

function musicQueueHtml() {
  return MUSIC_STATE.queue.map((track, index) => {
    const active = index === MUSIC_STATE.index;
    const num = active && MUSIC_STATE.playing ? '&#9835;' : String(index + 1);
    const favorite = musicIsFavorite(track);
    const favLabel = favorite ? 'Remove from favorites' : 'Add to favorites';
    return `<li class="music-queue-item${active ? ' active' : ''}">
      <button type="button" class="music-queue-pick" data-music-queue="${index}" title="Play ${esc(track.title)}">
        <span class="music-queue-num">${num}</span>
        <span class="music-queue-copy"><strong>${esc(track.title)}</strong><small>${esc(track.artist)}</small></span>
      </button>
      <span class="music-queue-provider">${esc(MUSIC_PROVIDER_SHORT[track.provider] || 'Music')}</span>
      <span class="music-row-actions">
        <button type="button" class="music-row-heart music-heart${favorite ? ' is-fav' : ''}" data-music-favorite="${index}" data-music-favorite-scope="queue" aria-label="${favLabel} for ${esc(track.title)}" title="${favLabel}">
          ${musicHeartIcons()}
        </button>
        <button type="button" class="music-queue-remove" data-music-remove="${index}" aria-label="Remove ${esc(track.title)}" title="Remove track">
          <svg class="music-ic" aria-hidden="true" focusable="false"><use href="#music-ic-close"></use></svg>
        </button>
      </span>
    </li>`;
  }).join('');
}

function musicFavoritesHtml() {
  const currentKey = musicTrackKey(musicCurrent());
  return MUSIC_STATE.favorites.map((track, index) => {
    const active = !!currentKey && musicTrackKey(track) === currentKey;
    const num = active && MUSIC_STATE.playing ? '&#9835;' : String(index + 1);
    return `<li class="music-queue-item${active ? ' active' : ''}">
      <button type="button" class="music-queue-pick" data-music-favorite-pick="${index}" title="Play ${esc(track.title)}">
        <span class="music-queue-num">${num}</span>
        <span class="music-queue-copy"><strong>${esc(track.title)}</strong><small>${esc(track.artist)}</small></span>
      </button>
      <span class="music-queue-provider">${esc(MUSIC_PROVIDER_SHORT[track.provider] || 'Music')}</span>
      <span class="music-row-actions">
        <button type="button" class="music-row-heart music-heart is-fav" data-music-favorite="${index}" data-music-favorite-scope="favorites" aria-label="Remove ${esc(track.title)} from favorites" title="Remove from favorites">
          ${musicHeartIcons()}
        </button>
      </span>
    </li>`;
  }).join('');
}

function musicSyncDiscordPresence() {
  const track = musicCurrent();
  const playing = !!(MUSIC_STATE.playing && track && track.title);
  const payload = playing
    ? { playing: true, title: track.title, artist: track.artist || '', provider: track.provider || '' }
    : { playing: false, title: '', artist: '', provider: '' };
  const sig = playing ? `${payload.title}\u001f${payload.artist}\u001f${payload.provider}` : '';
  if (sig === MUSIC_STATE.presenceSig) return;
  MUSIC_STATE.presenceSig = sig;
  // Local API only: remembers the song for Discord "Listening to ..." while no flight is live.
  // It fires only when the playing song or play/pause state changes, never on progress ticks.
  fetch('/api/music/presence', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    keepalive: true,
  }).then((res) => {
    if (!res.ok && MUSIC_STATE.presenceSig === sig) MUSIC_STATE.presenceSig = null;
  }).catch(() => {
    if (MUSIC_STATE.presenceSig === sig) MUSIC_STATE.presenceSig = null;
  });
}

function musicUpdateUi() {
  const root = $('#music-player');
  if (!root) return;
  const track = musicCurrent();
  const queue = MUSIC_STATE.queue;
  const hasQueue = !!track;
  const expanded = MUSIC_STATE.expanded;
  const mode = expanded ? 'panel' : (hasQueue ? 'pill' : 'bubble');
  root.dataset.mode = mode;
  root.classList.toggle('is-expanded', expanded);
  const panel = $('#music-panel');
  if (panel) panel.setAttribute('aria-hidden', expanded ? 'false' : 'true');

  root.querySelectorAll('[data-music-action="prev"], [data-music-action="next"]').forEach((btn) => {
    btn.disabled = !hasQueue || queue.length < 2;
  });
  root.querySelectorAll('[data-music-action="toggle"]').forEach((btn) => {
    const inPanel = !!btn.closest('#music-panel');
    const isAm = !!track && track.provider === 'audiomack';
    if (inPanel) btn.hidden = isAm;
    btn.classList.toggle('is-audiomack', isAm && !inPanel);
    btn.classList.toggle('is-playing', !!MUSIC_STATE.playing && !(isAm && !inPanel));
    const label = isAm && !inPanel ? 'Open Audiomack player' : (MUSIC_STATE.playing ? 'Pause' : 'Play');
    btn.setAttribute('aria-label', label);
    btn.title = label;
    btn.disabled = !hasQueue;
  });

  const pill = $('#music-pill');
  if (pill) {
    pill.classList.toggle('is-playing', !!MUSIC_STATE.playing);
    const titleText = track ? [track.title, track.artist].filter(Boolean).join(' — ') : 'Nothing playing';
    pill.querySelectorAll('.music-pill-text').forEach((el) => { el.textContent = titleText; });
    const provider = $('#music-pill-provider');
    if (provider) provider.textContent = track ? (MUSIC_PROVIDER_LABEL[track.provider] || 'Music') : 'Music';
    const art = $('#music-pill-art');
    const img = $('#music-pill-art-img');
    if (img && art) {
      const thumb = track && track.thumbnail ? track.thumbnail : '';
      if (thumb) {
        if (img.getAttribute('src') !== thumb) {
          art.classList.remove('has-art');
          img.setAttribute('src', thumb);
        } else if (img.complete && img.naturalWidth > 0) {
          art.classList.add('has-art');
        } else if (img.complete && img.naturalWidth === 0) {
          art.classList.remove('has-art');
        }
      } else {
        art.classList.remove('has-art');
        img.removeAttribute('src');
      }
    }
  }

  const nowTitle = $('#music-now-title');
  const nowArtist = $('#music-now-artist');
  if (nowTitle) nowTitle.textContent = track ? track.title : 'Nothing playing yet';
  if (nowArtist) nowArtist.textContent = track ? track.artist : 'Your in-flight soundtrack';
  const nowProvider = $('#music-now-provider');
  if (nowProvider) {
    nowProvider.hidden = !track;
    nowProvider.textContent = track ? (MUSIC_PROVIDER_LABEL[track.provider] || 'Music') : '';
  }
  const panelSub = $('#music-panel-sub');
  if (panelSub) panelSub.textContent = MUSIC_STATE.playing ? 'Now playing' : (track ? 'Paused' : 'In-flight lounge');

  const favToggle = $('#music-fav-toggle');
  if (favToggle) {
    const isFavorite = !!track && musicIsFavorite(track);
    favToggle.hidden = !track;
    favToggle.classList.toggle('is-fav', isFavorite);
    const favLabel = isFavorite ? 'Remove from favorites' : 'Add to favorites';
    favToggle.setAttribute('aria-label', favLabel);
    favToggle.title = favLabel;
  }

  const favorites = MUSIC_STATE.favorites;
  const libraryActive = queue.length > 0 || favorites.length > 0;
  const library = $('#music-library');
  if (library) library.hidden = !libraryActive;
  const activeTab = musicEffectiveTab();
  root.querySelectorAll('[data-music-tab]').forEach((btn) => {
    const on = btn.dataset.musicTab === activeTab;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const queueCount = $('#music-tab-queue-count');
  if (queueCount) queueCount.textContent = String(queue.length);
  const favoritesCount = $('#music-tab-favorites-count');
  if (favoritesCount) favoritesCount.textContent = String(favorites.length);

  const queueEl = $('#music-queue');
  if (queueEl) {
    const scroll = queueEl.scrollTop;
    queueEl.innerHTML = musicQueueHtml();
    queueEl.scrollTop = scroll;
  }
  const favoritesEl = $('#music-favorites');
  if (favoritesEl) {
    const favScroll = favoritesEl.scrollTop;
    favoritesEl.innerHTML = musicFavoritesHtml();
    favoritesEl.scrollTop = favScroll;
  }
  const queueSection = $('#music-queue-section');
  if (queueSection) queueSection.hidden = activeTab !== 'queue';
  const favoritesSection = $('#music-favorites-section');
  if (favoritesSection) favoritesSection.hidden = activeTab !== 'favorites';
  const queueEmptyTab = $('#music-queue-empty-tab');
  if (queueEmptyTab) queueEmptyTab.hidden = !(activeTab === 'queue' && !queue.length);
  const favoritesEmpty = $('#music-favorites-empty');
  if (favoritesEmpty) favoritesEmpty.hidden = !(activeTab === 'favorites' && !favorites.length);
  const clearBtn = $('#music-clear');
  if (clearBtn) clearBtn.hidden = !(activeTab === 'queue' && queue.length > 0);

  const searchActive = MUSIC_STATE.searching || !!MUSIC_STATE.searchError || MUSIC_STATE.searchResults.length > 0;
  const searchSection = $('#music-search-section');
  if (searchSection) searchSection.hidden = !searchActive;
  const searchTitle = $('#music-search-title');
  if (searchTitle) {
    if (MUSIC_STATE.searching) searchTitle.textContent = 'Searching…';
    else if (MUSIC_STATE.searchQuery) searchTitle.textContent = `Results for “${MUSIC_STATE.searchQuery}”`;
    else searchTitle.textContent = 'Search results';
  }
  const searchResultsEl = $('#music-search-results');
  if (searchResultsEl) {
    const searchScroll = searchResultsEl.scrollTop;
    searchResultsEl.innerHTML = musicSearchHtml();
    searchResultsEl.scrollTop = searchScroll;
    searchResultsEl.hidden = !MUSIC_STATE.searchResults.length;
  }
  const searchStatus = $('#music-search-status');
  if (searchStatus) {
    const statusText = MUSIC_STATE.searching ? 'Looking for songs…' : MUSIC_STATE.searchError;
    searchStatus.textContent = statusText || '';
    searchStatus.hidden = !statusText;
    searchStatus.classList.toggle('error', !MUSIC_STATE.searching && !!MUSIC_STATE.searchError);
  }

  musicUpdateAddButton();
  const volume = $('#music-volume');
  if (volume && document.activeElement !== volume) volume.value = String(MUSIC_STATE.volume);
  const volumeWrap = $('#music-volume-wrap');
  if (volumeWrap) volumeWrap.hidden = !track || track.provider === 'audiomack';

  const progressRow = $('#music-progress-row');
  if (progressRow) progressRow.hidden = !track || track.provider === 'audiomack';
  const amNote = $('#music-am-note');
  if (amNote) amNote.hidden = !(track && track.provider === 'audiomack');

  musicUpdateStage(track);
  musicUpdateProgressTimer();
  musicSyncDiscordPresence();
  if (mode === 'pill') {
    if (MUSIC_STATE.marqueeRaf) cancelAnimationFrame(MUSIC_STATE.marqueeRaf);
    MUSIC_STATE.marqueeRaf = requestAnimationFrame(() => {
      MUSIC_STATE.marqueeRaf = 0;
      musicUpdateMarquee();
    });
  }
}

function musicSetExpanded(expanded, focusAfter = true) {
  const next = !!expanded;
  if (MUSIC_STATE.expanded === next) return;
  const active = document.activeElement;
  const hadFocusInside = !!(active && active.closest && active.closest('#music-player'));
  MUSIC_STATE.expanded = next;
  if (next) {
    const track = musicCurrent();
    if (track && track.provider === 'audiomack') {
      const loaded = !!$('#music-am-host')?.querySelector('iframe');
      if (!loaded) musicPlayCurrent(false);
    }
    musicResolveMissingMeta();
  }
  musicUpdateUi();
  if (focusAfter) {
    setTimeout(() => {
      if (next) {
        if (MUSIC_STATE.expanded) $('#music-minimize')?.focus({ preventScroll: true });
      } else if (hadFocusInside) {
        const target = MUSIC_STATE.queue.length ? $('.music-pill-meta') : $('#music-fab');
        target?.focus({ preventScroll: true });
      }
    }, 30);
  }
}

function musicClearSearch(clearInput = false) {
  MUSIC_STATE.searchSeq += 1;
  MUSIC_STATE.searchQuery = '';
  MUSIC_STATE.searchResults = [];
  MUSIC_STATE.searchError = '';
  MUSIC_STATE.searching = false;
  if (clearInput) {
    const input = $('#music-url-input');
    if (input) input.value = '';
  }
  musicUpdateAddButton();
}

function musicNormalizeSearchResult(item) {
  if (!item || typeof item !== 'object') return null;
  const provider = String(item.provider || '').toLowerCase();
  let parsed = null;
  if (provider === 'audiomack') {
    parsed = parseMusicLink(item.url || item.embedSrc || '');
    if (item.embedSrc) {
      const fromEmbed = parseMusicLink(item.embedSrc);
      if (fromEmbed && fromEmbed.provider === 'audiomack') parsed = fromEmbed;
    }
    if (!parsed || parsed.provider !== 'audiomack') return null;
  } else {
    const videoId = String(item.videoId || '');
    if (!/^[A-Za-z0-9_-]{11}$/.test(videoId)) return null;
    parsed = parseMusicLink(`https://music.youtube.com/watch?v=${videoId}`);
    if (!parsed) return null;
  }
  parsed.title = String((item && item.title) || parsed.title).trim() || parsed.title;
  parsed.artist = String((item && item.artist) || parsed.artist).trim() || parsed.artist;
  parsed.thumbnail = String((item && item.thumbnail) || parsed.thumbnail || '').trim();
  parsed.duration = String((item && item.duration) || '').trim();
  parsed.resolved = true;
  return parsed;
}

function musicSearchHtml() {
  return MUSIC_STATE.searchResults.map((track, index) => {
    const favorite = musicIsFavorite(track);
    const favLabel = favorite ? 'Remove from favorites' : 'Add to favorites';
    const providerTag = track.provider === 'audiomack' ? 'Audiomack' : 'YT Music';
    const providerText = track.duration ? `${providerTag} · ${track.duration}` : providerTag;
    return `<li class="music-queue-item music-search-item">
      <button type="button" class="music-queue-pick" data-music-search-result="${index}" title="Play ${esc(track.title)}">
        <span class="music-queue-num">${index + 1}</span>
        <span class="music-queue-copy"><strong>${esc(track.title)}</strong><small>${esc(track.artist)}</small></span>
      </button>
      <span class="music-queue-provider" title="${esc(MUSIC_PROVIDER_LABEL[track.provider] || 'Music')}">${esc(providerText)}</span>
      <span class="music-row-actions">
        <button type="button" class="music-row-heart music-heart${favorite ? ' is-fav' : ''}" data-music-favorite="${index}" data-music-favorite-scope="search" aria-label="${favLabel} for ${esc(track.title)}" title="${favLabel}">
          ${musicHeartIcons()}
        </button>
        <button type="button" class="music-queue-remove music-search-add" data-music-search-result="${index}" aria-label="Play ${esc(track.title)} now" title="Play now">
          <svg class="music-ic" aria-hidden="true" focusable="false"><use href="#music-ic-plus"></use></svg>
        </button>
      </span>
    </li>`;
  }).join('');
}

async function musicRunSearch(query) {
  const clean = String(query || '').split(/\s+/).filter(Boolean).join(' ');
  if (clean.length < 2) {
    toast('Type at least 2 characters to search for a song.', 'error');
    return;
  }
  const seq = ++MUSIC_STATE.searchSeq;
  MUSIC_STATE.searchQuery = clean;
  MUSIC_STATE.searchResults = [];
  MUSIC_STATE.searchError = '';
  MUSIC_STATE.searching = true;
  musicUpdateUi();
  try {
    const data = await api(`/api/music/search?q=${encodeURIComponent(clean)}`, { timeout: 12000 });
    if (seq !== MUSIC_STATE.searchSeq) return;
    const results = Array.isArray(data && data.results) ? data.results : [];
    MUSIC_STATE.searchResults = results.map(musicNormalizeSearchResult).filter(Boolean);
    if (!MUSIC_STATE.searchResults.length) MUSIC_STATE.searchError = `No songs found for “${clean}”.`;
  } catch (e) {
    if (seq !== MUSIC_STATE.searchSeq) return;
    MUSIC_STATE.searchResults = [];
    MUSIC_STATE.searchError = (e && e.message) || 'Search failed. Please try again.';
  }
  MUSIC_STATE.searching = false;
  musicUpdateUi();
}

function musicAddSearchResult(index) {
  const result = MUSIC_STATE.searchResults[index];
  if (!result) return;
  const key = musicTrackKey(result);
  let found = MUSIC_STATE.queue.findIndex((track) => musicTrackKey(track) === key);
  if (found < 0) {
    if (MUSIC_STATE.queue.length >= MUSIC_MAX_QUEUE) {
      toast(`The music queue is full (${MUSIC_MAX_QUEUE} tracks).`, 'error');
      return;
    }
    MUSIC_STATE.queue.push({ ...result, duration: '' });
    found = MUSIC_STATE.queue.length - 1;
  }
  MUSIC_STATE.index = found;
  musicClearSearch(true);
  musicPersist();
  musicPlayCurrent(true);
  musicUpdateUi();
}

function musicUpdateAddButton() {
  const input = $('#music-url-input');
  const btn = $('#music-add-btn');
  if (!input || !btn) return;
  const raw = input.value.trim();
  if (raw && !musicLooksLikeLink(raw)) {
    btn.textContent = 'Search';
    btn.title = 'Search YouTube Music for this song or artist';
  } else {
    btn.textContent = MUSIC_STATE.queue.length ? 'Add' : 'Add & play';
    btn.title = 'Add a pasted YouTube Music or Audiomack link';
  }
}

function musicHandleAdd(ev) {
  ev.preventDefault();
  const input = $('#music-url-input');
  if (!input) return;
  const raw = input.value.trim();
  if (!raw) return;
  // Plain text searches YouTube Music; a link is queued straight away.
  if (!musicLooksLikeLink(raw)) {
    musicRunSearch(raw);
    return;
  }
  musicClearSearch(false);
  const links = musicExtractLinks(raw);
  if (!links.length) return;
  const wasEmpty = MUSIC_STATE.queue.length === 0;
  const added = [];
  let rejected = 0;
  let duplicates = 0;
  for (const link of links) {
    const parsed = parseMusicLink(link);
    if (!parsed) { rejected += 1; continue; }
    if (MUSIC_STATE.queue.some((track) => musicTrackKey(track) === musicTrackKey(parsed))) { duplicates += 1; continue; }
    if (MUSIC_STATE.queue.length >= MUSIC_MAX_QUEUE) {
      toast(`The music queue is full (${MUSIC_MAX_QUEUE} tracks).`, 'error');
      break;
    }
    MUSIC_STATE.queue.push(parsed);
    added.push(parsed);
  }
  input.value = '';
  if (!added.length) {
    if (rejected) toast('Unsupported link. Paste a YouTube Music, YouTube or Audiomack song link.', 'error');
    else if (duplicates) toast('Those tracks are already in the queue.', 'ok');
    return;
  }
  if (wasEmpty) {
    MUSIC_STATE.index = 0;
    musicPersist();
    musicPlayCurrent(true);
    added.slice(1).forEach((track) => musicResolveMeta(track));
    if (rejected) toast(`${rejected} unsupported link${rejected === 1 ? '' : 's'} skipped.`, 'ok');
    return;
  }
  musicPersist();
  musicUpdateUi();
  added.forEach((track) => musicResolveMeta(track));
  const skipped = rejected + duplicates;
  toast(`${added.length} track${added.length === 1 ? '' : 's'} added to the music queue${skipped ? ` (${skipped} skipped)` : ''}.`, 'ok');
}

function musicHandleRootClick(ev) {
  const root = $('#music-player');
  if (!root) return;
  const favBtn = ev.target.closest('[data-music-favorite]');
  if (favBtn) {
    const scope = favBtn.dataset.musicFavoriteScope || 'queue';
    const list = scope === 'favorites'
      ? MUSIC_STATE.favorites
      : (scope === 'search' ? MUSIC_STATE.searchResults : MUSIC_STATE.queue);
    const entry = list[Number(favBtn.dataset.musicFavorite)];
    if (entry) musicToggleFavorite(entry);
    return;
  }
  if (ev.target.closest('[data-music-favorite-current]')) {
    const current = musicCurrent();
    if (current) musicToggleFavorite(current);
    return;
  }
  const favPick = ev.target.closest('[data-music-favorite-pick]');
  if (favPick) {
    musicPlayFavorite(Number(favPick.dataset.musicFavoritePick));
    return;
  }
  const removeBtn = ev.target.closest('[data-music-remove]');
  if (removeBtn) {
    ev.stopPropagation();
    musicRemoveAt(Number(removeBtn.dataset.musicRemove));
    return;
  }
  const searchBtn = ev.target.closest('[data-music-search-result]');
  if (searchBtn) {
    musicAddSearchResult(Number(searchBtn.dataset.musicSearchResult));
    return;
  }
  const pickBtn = ev.target.closest('[data-music-queue]');
  if (pickBtn) {
    const index = Number(pickBtn.dataset.musicQueue);
    if (Number.isInteger(index) && index >= 0 && index < MUSIC_STATE.queue.length) {
      if (index !== MUSIC_STATE.index || !MUSIC_STATE.playing) {
        MUSIC_STATE.index = index;
        musicPersist();
        musicPlayCurrent(true);
      }
    }
    return;
  }
  const tabBtn = ev.target.closest('[data-music-tab]');
  if (tabBtn) {
    MUSIC_STATE.libraryTab = tabBtn.dataset.musicTab === 'favorites' ? 'favorites' : 'queue';
    musicUpdateUi();
    return;
  }
  const actionBtn = ev.target.closest('[data-music-action]');
  if (actionBtn) {
    const action = actionBtn.dataset.musicAction;
    if (action === 'prev') musicStep(-1);
    else if (action === 'next') musicStep(1);
    else if (action === 'toggle') musicTogglePlay();
    return;
  }
  if (ev.target.closest('[data-music-expand]')) { musicSetExpanded(true); return; }
  // Only move focus back to the pill for keyboard activation (detail 0); mouse users keep the clean pill.
  if (ev.target.closest('#music-minimize')) musicSetExpanded(false, ev.detail === 0);
}

function initMusicPlayer() {
  const root = $('#music-player');
  if (!root || MUSIC_STATE.initialized) return;
  MUSIC_STATE.initialized = true;
  musicLoadSaved();

  const artImg = $('#music-pill-art-img');
  const art = $('#music-pill-art');
  if (artImg && art) {
    artImg.addEventListener('load', () => art.classList.add('has-art'));
    artImg.addEventListener('error', () => art.classList.remove('has-art'));
  }
  root.addEventListener('click', musicHandleRootClick);
  $('#music-add-form')?.addEventListener('submit', musicHandleAdd);
  $('#music-url-input')?.addEventListener('input', musicUpdateAddButton);
  $('#music-search-close')?.addEventListener('click', () => { musicClearSearch(false); musicUpdateUi(); });
  $('#music-clear')?.addEventListener('click', musicClearQueue);
  $('#music-volume')?.addEventListener('input', (ev) => {
    MUSIC_STATE.volume = Math.max(0, Math.min(100, Math.round(Number(ev.target.value) || 0)));
    if (MUSIC_STATE.ytReady && MUSIC_STATE.ytPlayer) {
      try { MUSIC_STATE.ytPlayer.setVolume(MUSIC_STATE.volume); } catch (e) { /* ignore */ }
    }
    musicPersist();
  });
  document.addEventListener('click', (ev) => {
    if (!MUSIC_STATE.expanded) return;
    // composedPath still knows the original ancestors even when a queue click re-rendered the list.
    const path = typeof ev.composedPath === 'function' ? ev.composedPath() : [];
    if (path.includes(root)) return;
    if (ev.target && ev.target.closest && ev.target.closest('#music-player')) return;
    musicSetExpanded(false, false);
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape' || !MUSIC_STATE.expanded) return;
    if (document.querySelector('.modal:not(.hidden)')) return;
    musicSetExpanded(false);
  });
  document.addEventListener('visibilitychange', () => { musicUpdateProgressTimer(); });
  window.addEventListener('resize', () => {
    if ($('#music-player')?.dataset.mode === 'pill') musicUpdateMarquee();
  });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => {
      if ($('#music-player')?.dataset.mode === 'pill') musicUpdateMarquee();
    }).catch(() => {});
  }
  musicUpdateUi();
}

async function init() {
  clientLog('INFO', 'UI boot start', `href=${location.href}`);
  try {
    state.meta = await api('/api/meta', { timeout: 15000 });
    const skewMs = syncClockFromMeta(state.meta);
    if (Math.abs(skewMs) >= 15000) {
      const mins = Math.round(Math.abs(skewMs) / 60000);
      const dir = skewMs > 0 ? 'behind' : 'ahead of';
      clientLog('WARN', 'PC clock corrected from network', `${mins} min ${dir} real time`);
      setTimeout(() => toast(
        `Your PC clock is ${mins} min ${dir} real time — times now use corrected network time. Enable Windows Time sync to fix the system clock.`,
        'error',
      ), 800);
    }
  } catch (e) {
    clientLog('ERROR', 'UI meta failed', e && (e.stack || e.message || String(e)));
    document.body.insertAdjacentHTML(
      'afterbegin',
      `<div class="fatal">Cannot reach the API: ${esc(e.message)}</div>`,
    );
    return;
  }
  applyTheme();
  applyTimeMode();
  applyMetaToChrome();
  populateStatic();
  updateFormMode();
  bindEvents();
  initMusicPlayer();
  initWelcomeVideo();
  try { initLiveMap(); } catch (e) { console.error('Map init failed', e); }
  syncSuspendedUi();
  updateClocks();
  appInterval(updateClocks, 1000);
  appInterval(tickCountdowns, 1000);
  appInterval(cycleHomeNews, 5500);
  schedulePoll(); // adaptive: 30 s while a flight is live, otherwise 60 s
  appInterval(() => loadMetar().catch(() => {}), 60000);
  appInterval(() => {
    if (state.activeTab === 'zrhboard') loadZrhBoard().catch(() => {});
  }, 60000);
  // GSX ground status: refresh every 5 s while the window is visible (backend caches).
  appInterval(() => loadGsxStatus().catch(() => {}), 3000);
  // Automatic update check as soon as the app is opened; the server also keeps
  // checking every few hours and downloads newer builds in the background.
  setTimeout(() => { autoCheckUpdatesOnLaunch(); }, 2500);
  appInterval(() => refreshUpdateStatus(), 15000);

  const auth = state.meta?.auth || {};
  if (auth.configured && !auth.authenticated) {
    showAuthScreen();
    return;
  }
  try {
    await startAppData();
    clientLog('INFO', 'UI startup data loaded', `flights=${(state.flights || []).length}`);
  } catch (e) {
    clientLog('ERROR', 'UI startup data failed', e && (e.stack || e.message || String(e)));
    toast(e.message || String(e));
    try { renderHome(); renderChain(); renderWatch(); } catch { /* ignore */ }
  }
  loadGsxStatus().catch(() => {});
}

init().catch((e) => {
  clientLog('ERROR', 'UI init failed', e && (e.stack || e.message || String(e)));
  document.body.insertAdjacentHTML(
    'afterbegin',
    `<div class="fatal">SWISS Dispatch could not finish loading: ${esc((e && e.message) || e)}</div>`,
  );
});
