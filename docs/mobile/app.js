/* SWISS Dispatch mobile companion PWA.
 * Talks to Supabase (pilot login + flight_events relay) and receives Web Push alerts
 * from the running desktop app. No direct connection to the PC is needed. */
(() => {
  'use strict';

  // Forecast numbers arrive as JSON numbers or null. Number(null) is 0 in JS, which
  // would turn a missing forecast into a 1970 timestamp, 0 NM remaining or a 0m 01s
  // countdown; treat null/empty/boolean as missing (NaN).
  function fcNum(value) {
    if (value == null || value === '' || typeof value === 'boolean') return NaN;
    const n = Number(value);
    return Number.isFinite(n) ? n : NaN;
  }

  const CFG = window.LX_MOBILE_CONFIG || {};
  const SB_URL = String(CFG.supabaseUrl || '').replace(/\/+$/, '');
  const SB_ANON = String(CFG.supabaseAnonKey || '');
  const LS = {
    session: 'lx_mobile_session_v1',
    pair: 'lx_mobile_pair_v1',
    prefs: 'lx_mobile_prefs_v1',
    device: 'lx_mobile_device_v1',
    follow: 'lx_mobile_follow_v1',
    theme: 'lx_mobile_theme_v1',
    testPush: 'lx_mobile_test_push_seen_v1',
  };
  const DEFAULT_PREFS = {
    departure: true, departure_min: 0, preflight_times: [60, 30, 10], boarding: true, takeoff: true,
    ops_gate: true, ops_lastcall: true, ops_gateclosed: true,
    tod10: true, tod10_nm: 10, tod: true, landing: true,
    gate: true, delay: true, delay_min: 15, digest: true, digest_hour: 8,
    aircraft: true, aircraft_min: 15, idle: true, news: true, auto_update: false, battery_saver: true,
    puzzle: false, puzzle_kind: 'word', puzzle_level: 'medium', snooze_min: 5, snooze_max: 3, vibrate: true,
  };
  const PREF_OPTIONS = {
    digest: {
      key: 'digest_hour', values: [11, 10, 9, 8, 7, 6, 5], default: 8,
      label: (v) => `${String(v).padStart(2, '0')}:00 local`,
    },
    departure: {
      key: 'departure_min', values: [0, 60, 45, 30, 20, 15, 10, 5], default: 0,
      label: (v) => (Number(v) === 0 ? 'All (60 / 30 / 10)' : `${v} min before ETD`),
    },
    tod10: {
      key: 'tod10_nm', values: [30, 20, 15, 10, 5], default: 10,
      label: (v) => `${v} NM before TOD`,
    },
    delay: {
      key: 'delay_min', values: [60, 45, 30, 20, 15], default: 15,
      label: (v) => `+${v} min or more`,
    },
    aircraft: {
      key: 'aircraft_min', values: [60, 45, 30, 20, 15, 10], default: 15,
      label: (v) => `+${v} min aircraft delay`,
    },
  };
  const PREFLIGHT_CHOICES = [
    [1440, '1 day (24 h)'], [720, '12 hours'], [480, '8 hours'], [360, '6 hours'],
    [240, '4 hours'], [180, '3 hours'], [120, '2 hours'], [90, '1 h 30 min'],
    [60, '1 hour'], [45, '45 minutes'], [30, '30 minutes'], [15, '15 minutes'],
    [10, '10 minutes'], [5, '5 minutes'],
  ];
  const PREFLIGHT_ALLOWED = PREFLIGHT_CHOICES.map(([v]) => Number(v));
  function normalizePreflightTimes(raw) {
    let arr = [];
    if (Array.isArray(raw)) arr = raw;
    else if (typeof raw === 'string') arr = raw.replace(/;/g, ',').split(',').map((s) => s.trim()).filter(Boolean);
    else if (typeof raw === 'number') arr = [raw];
    const out = [];
    for (const item of arr) {
      const n = Number(item);
      if (Number.isFinite(n) && PREFLIGHT_ALLOWED.includes(n) && !out.includes(n)) out.push(n);
    }
    return out.sort((a, b) => b - a).slice(0, 4);
  }
  function preflightLeadLabel(v) {
    const n = Number(v);
    if (n === 1440) return '24 hours before';
    if (n >= 60) {
      const h = Math.floor(n / 60);
      const m = n % 60;
      return `${h} h${m ? ` ${m} min` : ''} before`;
    }
    return `${n} min before`;
  }
  const PREF_GROUPS = [
    ['Daily briefing', 'Quiet daily summaries and friendly reminders.', [
      ['digest', 'Daily Ops digest', 'Morning summary of today’s flights at your chosen time'],
      ['idle', 'Idle reminder', 'A friendly nudge when you have no live or upcoming flights'],
    ]],
    ['News', 'Official SWISS Group newsroom stories.', [
      ['news', 'Latest news', 'Notify when SWISS, Edelweiss, Helvetic or Chair publish a new story'],
    ]],
    ['Departure & take-off', 'Everything around leaving the gate and getting airborne.', [
      ['departure', 'Before your flight', 'SWISS-style reminder before departure - choose up to four lead times'],
      ['boarding', 'Boarding & gate closed', 'Boarding started, then gate closed and pushback / taxi'],
      ['takeoff', 'Flight departed', 'When telemetry shows the aircraft is airborne'],
    ]],
    ['Departure statuses', 'Gate and boarding milestones from GSX or the schedule.', [
      ['ops_gate', 'Go to gate', 'Heads-up when it is time to head to the gate'],
      ['ops_lastcall', 'Last call', 'Final boarding call before the gate closes'],
      ['ops_gateclosed', 'Gate closed', 'Doors / gate closed, waiting for pushback'],
    ]],
    ['TOD alarm', 'Top-of-descent heads-up and wake-up alarm.', [
      ['tod10', 'TOD heads-up', 'Heads-up before top of descent — choose how many NM before'],
      ['tod', 'TOD wake-up alarm', 'Full-screen alarm, looping ringtone, snooze & puzzle (Android)'],
    ]],
    ['Landing', 'Arrival confirmation once the flight is down.', [
      ['landing', 'Landing', 'When the aircraft has landed and will park at its arrival gate'],
    ]],
    ['Operations', 'Schedule and aircraft changes that affect your flight.', [
      ['gate', 'Gate assigned or changed', 'When GSX or Dispatch sets a new departure / arrival gate'],
      ['delay', 'Delays & schedule changes', 'When your ETD slips by your chosen threshold'],
      ['aircraft', 'Aircraft delayed for my flight', 'When the earlier flight on your aircraft is running late and may affect yours'],
    ]],
  ];
  function sanitizePrefs(raw) {
    const rawObj = raw && typeof raw === 'object' ? raw : {};
    const out = { ...DEFAULT_PREFS, ...rawObj };
    for (const k of ['approach', 'approach_min', 'ops_refuel', 'ops_services', 'ops_boarding']) delete out[k];
    for (const opt of Object.values(PREF_OPTIONS)) {
      const allowed = opt.values.map(Number);
      const n = Number(out[opt.key]);
      if (!allowed.includes(n)) out[opt.key] = opt.default;
    }
    if (Object.prototype.hasOwnProperty.call(rawObj, 'preflight_times')) {
      out.preflight_times = normalizePreflightTimes(rawObj.preflight_times);
    } else {
      const legacy = Number(rawObj.departure_min);
      out.preflight_times = !Number.isFinite(legacy) || legacy === 0
        ? [...DEFAULT_PREFS.preflight_times]
        : normalizePreflightTimes([legacy]);
    }
    out.preflight_times = normalizePreflightTimes(out.preflight_times);
    if (out.puzzle_kind !== 'word' && out.puzzle_kind !== 'math') out.puzzle_kind = 'word';
    if (!['easy', 'medium', 'hard'].includes(out.puzzle_level)) out.puzzle_level = 'medium';
    if (![5, 10, 15, 20].includes(Number(out.snooze_min))) out.snooze_min = 5;
    if (![1, 2, 3, 5].includes(Number(out.snooze_max))) out.snooze_max = 3;
    out.puzzle = out.puzzle === true;
    return out;
  }
  const state = {
    session: null,
    pair: '',
    pairScanStream: null,
    pairScanRaf: 0,
    pairScanLast: 0,
    snap: null,
    tab: 'home',
    scheduleView: 'scheduled',
    selectedId: null,
    detailId: null,
    detailFrom: 'schedule',
    alertsDropOpen: false,
    alertsPage: 'notifications',
    heroSlide: 0,
    theme: (() => { try { return localStorage.getItem('lx_mobile_theme_v1') === 'light' ? 'light' : 'dark'; } catch { return 'dark'; } })(),
    timeMode: (() => { try { return localStorage.getItem('lx_mobile_time_mode_v1') === 'zulu' ? 'zulu' : 'lt'; } catch { return 'lt'; } })(),
    nativePrefsSig: '',
    nativeSessionSig: '',
    weatherIndex: 0,
    weatherMode: 'now',
    weatherTimer: null,
    weatherInfoTimer: null,
    flightFilter: 'all',
    newsAirline: 'swiss',
    newsArticleUrl: null,
    homeNewsIndex: 0,
    installPrompt: null,
    profileDetail: null,
    profileHash: '',
    profileCardFlipped: false,
    progressPrev: {},
    routePrev: null,
    pillShowStatus: false,
    pillPhaseAlt: false,
    speedShowAirspeed: false,
    followId: (() => { try { return localStorage.getItem('lx_mobile_follow_v1') || null; } catch { return null; } })(),
    snapFollowId: null,
    desktopFollow: false,
    pendingUnfollowId: null,
    alarm: { ctx: null, timer: null, active: false, flightId: null, wakeLock: null, answer: '', kind: 'word' },
    todAlarmFired: {},
    pendingAlarm: false,
    pendingAlarmFlight: null,
    map: null,
    mapRoutes: null,
    mapMarkers: null,
    mapMarkerCache: new Map(),
    mapSelId: null,
    mapFitKey: '',
    mapPos: {},
    mapDropOpen: { data: true, graph: false, more: false },
    query: '',
    prefs: loadPrefs(),
    syncAt: 0,
    syncError: '',
    pollTimer: null,
    tickTimer: null,
    cmdBusy: false,
    cmdStatus: '',
    simPaused: (() => { try { return localStorage.getItem('lx_mobile_sim_paused_v1') === '1'; } catch { return false; } })(),
    pushBusy: false,
    pushSub: null,
    pushMessage: '',
    firstStateLoaded: false,
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  function flightNoHtml(value) {
    const raw = String(value ?? '').trim();
    const m = /^(SWR|EDW|OAW|CSW|CS|LX|WK|2L)\s*(\d.*)$/i.exec(raw);
    if (!m) return `<span class="flt-num">${esc(raw)}</span>`;
    return `<span class="flt-num">${esc(m[1].toUpperCase())}${esc(m[2])}</span>`;
  }
  const SPLASH_STARTED = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
  function hideSplash(minMs = 1550) {
    const el = $('#splash');
    if (!el || el.dataset.hiding === '1') return;
    el.dataset.hiding = '1';
    const now = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
    const wait = Math.max(0, minMs - (now - SPLASH_STARTED));
    setTimeout(() => {
      el.classList.add('hide');
      setTimeout(() => { try { el.remove(); } catch { /* ignore */ } }, 480);
    }, wait);
  }

  function isNativeApp() { return Boolean(window.AndroidAlarm); }
  function toast(text, type = '') {
    const el = $('#toast');
    if (!el) return;
    el.textContent = text;
    el.className = `toast show${type === 'error' ? ' error' : ''}`;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => { el.className = 'toast'; }, 3200);
  }

  function applyTheme() {
    const light = state.theme === 'light';
    document.documentElement.dataset.theme = light ? 'light' : 'dark';
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', light ? '#f2f4f7' : '#0b0e14');
  }
  function setTheme(light) {
    state.theme = light ? 'light' : 'dark';
    try { localStorage.setItem(LS.theme, state.theme); } catch { /* ignore */ }
    applyTheme();
    render();
  }
  function loadPrefs() {
    try {
      const raw = JSON.parse(localStorage.getItem(LS.prefs) || '{}');
      return sanitizePrefs(raw);
    } catch { return sanitizePrefs({}); }
  }
  function savePrefs() {
    try { localStorage.setItem(LS.prefs, JSON.stringify(state.prefs)); } catch { /* ignore */ }
  }
  function deviceId() {
    let id = '';
    try { id = localStorage.getItem(LS.device) || ''; } catch { /* ignore */ }
    if (!id) {
      id = (crypto.randomUUID ? crypto.randomUUID() : `d${Date.now()}${Math.random().toString(36).slice(2)}`).replace(/[^a-zA-Z0-9]/g, '').slice(0, 16);
      try { localStorage.setItem(LS.device, id); } catch { /* ignore */ }
    }
    return id;
  }

  // ---------- time / formatting helpers ----------
  function fmtZ(iso) {
    if (!iso) return 'N/A';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return 'N/A';
    return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}Z`;
  }
  function fmtLocal(iso, tz) {
    if (!iso) return 'N/A';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return 'N/A';
    try {
      return `${new Intl.DateTimeFormat('en-GB', { timeZone: tz || 'UTC', hour: '2-digit', minute: '2-digit', hour12: false }).format(d)} LT`;
    } catch { return fmtZ(iso); }
  }
  function mobileZuluTime() { return state.timeMode === 'zulu'; }
  function setMobileTimeMode(mode) {
    state.timeMode = mode === 'zulu' ? 'zulu' : 'lt';
    try { localStorage.setItem('lx_mobile_time_mode_v1', state.timeMode); } catch { /* ignore */ }
    render();
  }
  function timeModeToggleHtml() {
    const z = mobileZuluTime();
    return `<div class="time-mode-row"><span class="time-mode-label">Times</span><div class="segmented mini" role="tablist" aria-label="Time format">
      <button type="button" role="tab" class="${!z ? 'active' : ''}" data-time-mode="lt" aria-selected="${!z}">Local time</button>
      <button type="button" role="tab" class="${z ? 'active' : ''}" data-time-mode="zulu" aria-selected="${z}">Zulu (UTC)</button>
    </div></div>`;
  }
  function flightTimePair(iso, tz) {
    const z = mobileZuluTime();
    const zulu = fmtZ(iso);
    const local = fmtLocal(iso, tz);
    return { primary: z ? zulu : local, alt: z ? local : zulu };
  }
  function fmtDuration(ms, { short = false } = {}) {
    const totalSec = Math.max(0, Math.round(ms / 1000));
    const h = Math.floor(totalSec / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    const s = totalSec % 60;
    if (short) return h > 0 ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m`;
    if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m ${String(s).padStart(2, '0')}s`;
    return `${m}m ${String(s).padStart(2, '0')}s`;
  }
  function fmtMs(ms) {
    if (ms == null || !Number.isFinite(Number(ms))) return 'N/A';
    return fmtZ(new Date(Number(ms)).toISOString());
  }
  function fmtMsLocal(ms, tz) {
    if (ms == null || !Number.isFinite(Number(ms))) return 'N/A';
    return fmtLocal(new Date(Number(ms)).toISOString(), tz);
  }
  function iata(ap) { return (ap && (ap.iata || ap.icao)) || 'N/A'; }
  function airportName(ap) { return (ap && (ap.name || ap.city || ap.icao)) || 'N/A'; }
  function statusLabel(s) { return ({ live: 'LIVE', upcoming: 'Upcoming', completed: 'Completed', cancelled: 'Cancelled' }[s] || String(s || '')); }
  function timingLabel(t) { return t && t.label ? t.label : ({ on_time: 'ON TIME', delayed: 'DELAYED', late: 'LATE' }[String(t && t.code || 'on_time')] || ''); }
  function mobileGsxPhaseKind() {
    const g = state.snap && state.snap.gsx;
    if (!g || g.available === false) return '';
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

  function mobileNmBetween(lat1, lon1, lat2, lon2) {
    const toRad = Math.PI / 180;
    const p1 = lat1 * toRad, p2 = lat2 * toRad;
    const dp = (lat2 - lat1) * toRad, dl = (lon2 - lon1) * toRad;
    const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
    return 2 * 3440.065 * Math.asin(Math.min(1, Math.sqrt(a)));
  }

  // Same hysteresis guard rails as the desktop: no CRUISE <-> DESCENT / CLIMBING flicker.
  function stabilizeMobileAirPhase(f, phase, nowMs = Date.now()) {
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
    const t = (f && f.track) || {};
    const p = t.position || {};
    const trend = String(t.trend || '').toLowerCase();
    const alt = Number(p.alt_ft != null ? p.alt_ft : p.altitude_ft);
    let cruiseAlt = Number(f && f.ofp_plan && f.ofp_plan.briefing && f.ofp_plan.briefing.cruise_alt_ft);
    const fl = /^FL\s*(\d{1,3})$/i.exec(String((f && f.flight_level) || '').trim());
    if (fl && Number.isFinite(Number(fl[1]))) cruiseAlt = Number(fl[1]) * 100;
    const hasCruiseAlt = Number.isFinite(cruiseAlt) && cruiseAlt > 0;
    const atCruise = Number.isFinite(alt) && (hasCruiseAlt ? alt >= cruiseAlt - 400 : alt >= 11000);
    let next = phase;
    let holding = false;
    if (prev === 'descent' || prev === 'approach') {
      if (phase === 'approach') {
        next = 'approach';
      } else if (phase === 'cruise' || phase === 'climbing') {
        if (trend === 'climb') {
          next = phase;
        } else {
          next = prev;
          holding = true;
        }
      } else {
        next = phase;
      }
    } else if (prev === 'climbing' && phase === 'cruise') {
      if (atCruise) {
        next = 'cruise';
      } else {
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

  function mobileFlightPhaseLabel(f, nowMs = Date.now()) {
    const status = String((f && f.status) || 'upcoming');
    if (status === 'completed') return 'COMPLETED';
    if (status === 'cancelled') return 'CANCELLED';
    const t = (f && f.track) || {};
    const p = t.position || {};
    const fc = (f && f.forecast) || {};
    const g = mobileGsxPhaseKind();
    const gsxRaw = String((state.snap && state.snap.gsx && state.snap.gsx.phase) || '').trim();
    const track = String(t.status || '').toLowerCase();
    const num = (v) => (v === null || v === undefined || v === '' ? NaN : Number(v));
    const gs = num(p.gs_kt != null ? p.gs_kt : p.ground_speed_kt);
    const vs = num(p.vs_fpm != null ? p.vs_fpm : p.vertical_speed_fpm);
    const alt = num(p.alt_ft != null ? p.alt_ft : p.altitude_ft);
    const lat = num(p.lat), lon = num(p.lon);
    const ogRaw = p.on_ground;
    const onGroundKnown = ogRaw === true || ogRaw === false || ogRaw === 0 || ogRaw === 1 || ogRaw === '0' || ogRaw === '1';
    const onGround = ogRaw === true || ogRaw === 1 || ogRaw === '1' || ogRaw === 'true';
    const outMs = t.out_utc ? Date.parse(t.out_utc) : NaN;
    const offMs = t.off_utc ? Date.parse(t.off_utc) : NaN;
    const onMs = t.on_utc ? Date.parse(t.on_utc) : NaN;
    const inMs = t.in_utc ? Date.parse(t.in_utc) : NaN;
    const TAKEOFF_MS = 45000;
    const ROLLOUT_MS = 120000;
    const landedCue = Number.isFinite(onMs) || track === 'landed' || g === 'landing' || g === 'blocks';
    const airCue = Number.isFinite(offMs) || track === 'airborne' || landedCue || g === 'air'
      || (onGroundKnown && !onGround);
    const labels = {
      on_stand: 'ON STAND', pushback: 'PUSHBACK', taxi_out: 'TAXI', takeoff: 'TAKEOFF',
      climbing: 'CLIMBING', cruise: 'CRUISE', descent: 'DESCENT', approach: 'APPROACH',
      landing: 'LANDED', taxi_in: 'TAXI', at_stand: 'AT STAND',
    };
    let phase = 'on_stand';
    if (Number.isFinite(inMs) || track === 'in_block') phase = 'at_stand';
    else if (onGround && !landedCue && Number.isFinite(gs) && gs > 50) phase = 'takeoff';
    else if (landedCue || (onGround && airCue)) {
      if (g === 'taxi') phase = 'taxi_in';
      else if (g === 'stand' || g === 'blocks') phase = 'at_stand';
      else if (Number.isFinite(onMs) && nowMs - onMs < ROLLOUT_MS) phase = (Number.isFinite(gs) && gs <= 30) ? 'taxi_in' : 'landing';
      else if (track === 'landed' && !(Number.isFinite(gs) && gs <= 30)) phase = 'landing';
      else if (onGround && Number.isFinite(gs) && gs > 50 && !Number.isFinite(onMs)) phase = 'landing';
      else phase = 'taxi_in';
    } else if (airCue) {
      if (Number.isFinite(offMs) && nowMs - offMs < TAKEOFF_MS) {
        phase = (Number.isFinite(vs) && vs <= 0) ? 'cruise' : 'takeoff';
      } else {
        let agl = Number.isFinite(alt) ? alt : NaN;
        let distNm = NaN;
        const dLat = Number(f && f.dest && f.dest.lat), dLon = Number(f && f.dest && f.dest.lon);
        if (Number.isFinite(lat) && Number.isFinite(lon) && Number.isFinite(dLat) && Number.isFinite(dLon)) {
          distNm = mobileNmBetween(lat, lon, dLat, dLon);
        }
        const lowNear = (Number.isFinite(agl) && agl <= 6000 && (!Number.isFinite(distNm) || distNm <= 35))
          || (Number.isFinite(distNm) && distNm <= 15 && (!Number.isFinite(agl) || agl <= 12000));
        const stageNow = String(fc.stage || '').toUpperCase();
        const todPassedNow = Boolean(fc.todPassed);
        const under10k = Number.isFinite(alt) ? alt < 10000 : (Number.isFinite(agl) && agl < 10000);
        // Sustained trend only (backend ~45 s altitude window), not one V/S sample.
        // Stable cruise stays CRUISE; DESCENT only after a stable descent is recorded.
        const trend = String(t.trend || '').toLowerCase();
        const sustainedClimb = trend === 'climb' || (!trend && Number.isFinite(vs) && vs > 500);
        const sustainedDescent = trend === 'descent';
        let cruiseAlt = Number(f && f.ofp_plan && f.ofp_plan.briefing && f.ofp_plan.briefing.cruise_alt_ft);
        const fl = /^FL\s*(\d{1,3})$/i.exec(String((f && f.flight_level) || '').trim());
        if (fl && Number.isFinite(Number(fl[1]))) cruiseAlt = Number(fl[1]) * 100;
        const hasCruiseAlt = Number.isFinite(cruiseAlt) && cruiseAlt > 0;
        const atOrAboveCruise = Number.isFinite(alt)
          && (hasCruiseAlt ? alt >= cruiseAlt - 400 : alt >= 11000);
        if (Number.isFinite(gs) && gs <= 100 && (onGround || lowNear
          || (Number.isFinite(agl) && agl <= 1500)
          || (Number.isFinite(distNm) && distNm <= 10))) phase = 'landing';
        else if (sustainedDescent) phase = under10k ? 'approach' : 'descent';
        else if (sustainedClimb && !atOrAboveCruise) phase = 'climbing';
        else if (lowNear && under10k) phase = 'approach';
        else phase = 'cruise';
      }
    } else {
      if (g === 'pushback') phase = 'pushback';
      else if (Number.isFinite(outMs) || track === 'taxi') {
        if (g !== 'stand') phase = (onGround && Number.isFinite(gs) && gs > 45) ? 'takeoff' : 'taxi_out';
      } else if (onGround && Number.isFinite(gs) && gs > 45) phase = 'takeoff';
    }
    phase = stabilizeMobileAirPhase(f, phase, nowMs);
    if (phase === 'on_stand' || phase === 'at_stand') {
      if (mobileIsDeboarding(f)) return 'DEBOARDING';
      if (g === 'stand' && gsxRaw) {
        const gsxLower = gsxRaw.toLowerCase();
        if (gsxLower === 'services completed' || gsxLower === 'gsx ready') return 'PRE-BOARDING';
        return gsxRaw.toUpperCase();
      }
      if (phase === 'at_stand') return 'AT STAND';
      if (status === 'live') return 'ON STAND';
      return 'SCHEDULED';
    }
    return labels[phase] || phase.toUpperCase();
  }

  // ---------- departure-card operational status (SWISS ground sequence) ----------
  const SWISS_BOARDING_STAGES = {
    continental: ['Pre-boarding', 'Group 1', 'Group 2', 'Group 3', 'Group 4', 'Group 5'],
    intercontinental: ['Pre-boarding', 'Group 1', 'Group 2', 'Group 3', 'Group 4', 'Group 5', 'Group 6'],
  };
  const MOBILE_OPS_SERVICE_PRIORITY = ['Refueling', 'DeIce', 'Catering', 'Cleaning', 'Lavatory', 'Water', 'GPU'];
  const MOBILE_OPS_SERVICE_META = {
    Refueling: ['REFUELING', 'Refueling'], DeIce: ['DE-ICING', 'De-icing'],
    Catering: ['CATERING', 'Catering'], Cleaning: ['CLEANING', 'Cleaning'],
    Lavatory: ['LAVATORY', 'Lavatory'], Water: ['WATER', 'Water'], GPU: ['GPU', 'GPU'],
  };
  const MOBILE_OPS_PHASE_SERVICE = {
    refueling: 'Refueling', 'de-icing': 'DeIce', deicing: 'DeIce', catering: 'Catering',
    cleaning: 'Cleaning', lavatory: 'Lavatory', water: 'Water', gpu: 'GPU',
    jetway: '__services__', stairs: '__services__',
  };
  const MOBILE_OPS_LEFT_PHASES = new Set([
    'pushback', 'push-back', 'taxiing', 'taxi', 'airborne', 'departing', 'cruising',
    'landing', 'on blocks', 'in_block', 'landed',
  ]);
  function mobileOpsMilestoneMin(f, code, fallback) {
    const item = ((f && Array.isArray(f.milestones)) ? f.milestones : [])
      .find((m) => m && String(m.code || '').toUpperCase() === code);
    const value = item ? Number(item.offset_min) : NaN;
    return Number.isFinite(value) ? value : fallback;
  }
  function mobileOpsIntercontinental(f) {
    const ac = (f && f.aircraft) || {};
    if (['heavy', 'widebody', 'super'].includes(String(ac.category || '').toLowerCase())) return true;
    const type = String(ac.type_icao || ac.type_name || '').toUpperCase();
    if (/^(A33|A34|A35|A38|B74|B76|B77|B78)/.test(type)) return true;
    return Number(f && f.block_min) >= 300;
  }
  function mobileOpsServiceStatusFor(f) {
    const g = state.snap && state.snap.gsx;
    if (!g || g.available === false || g.running === false) return null;
    if (mobileGsxPhaseKind() !== 'stand') return null;
    const ap = String(g.airport || '').trim().toUpperCase();
    const orig = String((f && f.origin && f.origin.icao) || '').trim().toUpperCase();
    if (ap && orig && ap !== orig) return null;
    const phase = String(g.phase || '').trim().toLowerCase();
    if (MOBILE_OPS_LEFT_PHASES.has(phase)) return null;
    const active = new Set();
    for (const s of (Array.isArray(g.services) ? g.services : [])) {
      if (!s) continue;
      const st = String(s.state || '').trim().toLowerCase();
      const isOn = Boolean(s.active) || st === 'requested' || st === 'in progress' || st === 'completing';
      if (!isOn) continue;
      if (s.id && MOBILE_OPS_SERVICE_META[String(s.id)]) active.add(String(s.id));
      const name = String(s.name || '');
      if (name && MOBILE_OPS_SERVICE_META[name]) active.add(name);
    }
    let picked = MOBILE_OPS_SERVICE_PRIORITY.find((id) => active.has(id)) || null;
    if (!picked && active.size) {
      return { kind: 'ops_services', key: 'services', caption: 'GSX', label: 'GROUND SERVICES' };
    }
    if (!picked) {
      picked = MOBILE_OPS_PHASE_SERVICE[phase] || null;
      if (!picked) return null;
      if (picked === '__services__') {
        return { kind: 'ops_services', key: 'services', caption: 'GSX', label: 'GROUND SERVICES' };
      }
    }
    const meta = MOBILE_OPS_SERVICE_META[picked] || ['GROUND SERVICES', 'Ground services'];
    return {
      kind: picked === 'Refueling' ? 'ops_refuel' : 'ops_services',
      key: picked.toLowerCase(), caption: 'GSX', label: meta[0],
    };
  }
  function mobileOpsStatusFor(f, nowMs = Date.now()) {
    if (!f || ['completed', 'cancelled', 'diverted'].includes(String(f.status || ''))) return null;
    const t = f.track || {};
    if (t.out_utc || t.off_utc || t.on_utc || t.in_utc) return null;
    if (MOBILE_OPS_LEFT_PHASES.has(String(t.status || '').trim().toLowerCase())) return null;
    const g = state.snap && state.snap.gsx;
    const gsxPhase = g && g.available !== false ? String(g.phase || '').trim().toLowerCase() : '';
    if (MOBILE_OPS_LEFT_PHASES.has(gsxPhase)) return null;
    const etdMs = Date.parse(f.etd_utc || '');
    if (!Number.isFinite(etdMs)) return null;
    const ofpOff = mobileOpsMilestoneMin(f, 'OFP', -60);
    const boardOff = mobileOpsMilestoneMin(f, 'BOARD', -35);
    const closeOff = mobileOpsMilestoneMin(f, 'CLOSE', -10);
    const goToGateMs = etdMs + ofpOff * 60000;
    const boardingStart = etdMs + boardOff * 60000;
    let gateClose = etdMs + closeOff * 60000;
    if (gateClose <= boardingStart) gateClose = boardingStart + 60000;
    const lastCallStart = Math.max(boardingStart + 60000, gateClose - 3 * 60000);
    const stages = SWISS_BOARDING_STAGES[mobileOpsIntercontinental(f) ? 'intercontinental' : 'continental'];
    if (nowMs < goToGateMs) return null;
    if (nowMs < boardingStart) {
      const service = mobileOpsServiceStatusFor(f);
      if (service) return service;
      if (gsxPhase.includes('boarding')) {
        return { kind: 'ops_boarding', key: 'boarding', caption: 'BOARDING', label: stages[0].toUpperCase() };
      }
      return { kind: 'ops_gate', key: 'go_to_gate', caption: 'STATUS', label: 'GO TO GATE' };
    }
    if (nowMs < lastCallStart) {
      const span = Math.max(1, lastCallStart - boardingStart);
      const frac = Math.max(0, Math.min(0.999999, (nowMs - boardingStart) / span));
      const idx = Math.min(stages.length - 1, Math.floor(frac * stages.length));
      return { kind: 'ops_boarding', key: 'boarding', caption: 'BOARDING', label: stages[idx].toUpperCase() };
    }
    if (nowMs < gateClose) {
      return { kind: 'ops_lastcall', key: 'last_call', caption: 'BOARDING', label: 'LAST CALL' };
    }
    return { kind: 'ops_gateclosed', key: 'gate_closed', caption: 'STATUS', label: 'GATE CLOSED' };
  }
  function mobileHeroOpsHtml(f, nowMs = Date.now()) {
    const ops = mobileOpsStatusFor(f, nowMs);
    if (!ops) return '';
    return `<div class="hero-ops" data-hero-ops title="${esc(`${ops.caption} · ${ops.label}`)}"><span>${esc(ops.caption)}</span><b>${esc(ops.label)}</b></div>`;
  }
  function offBlocksLineHtml(f, now) {
    const t = (f && f.track) || {};
    if (!f || ['completed', 'cancelled'].includes(String(f.status || ''))) return '';
    if (t.out_utc || t.off_utc) return '';
    if (['taxi', 'airborne', 'landed', 'in_block'].includes(String(t.status || '').toLowerCase())) return '';
    const etdMs = Date.parse(f.etd_utc || '');
    if (!Number.isFinite(etdMs)) return '';
    const diff = etdMs - now;
    const late = diff < 0;
    return `<div class="countdown-offblocks">${late ? 'Departure overdue' : 'Departure in'} <b class="mono">${esc(fmtDuration(Math.abs(diff)))}</b> &middot; ETD ${esc(fmtZ(f.etd_utc))}</div>`;
  }

  function flightStatusChip(f) {
    const status = String((f && f.status) || 'upcoming');
    if (status === 'cancelled') return '';
    return `<span class="chip ${esc(status)}">${esc(statusLabel(status))}</span>`;
  }

  function statusTimingPill(f) {
    const status = String((f && f.status) || 'upcoming');
    const timing = (f && f.timing) || {};
    const code = ['on_time', 'delayed', 'late'].includes(timing.code) ? timing.code : 'on_time';
    const timingCls = code === 'on_time' ? 'on-time' : code;
    const delay = Number(timing.delay_min || 0);
    const suffix = code === 'on_time' ? '' : (delay > 0 ? ` +${delay}'` : '');
    const timingText = `${timingLabel(timing)}${suffix}`;
    const rawStatusText = mobileFlightPhaseLabel(f);
    if (status === 'cancelled') {
      return `<span class="st-pill st-status-cancelled st-timing-late" title="Flight cancelled"><span class="st-face">CANCELLED</span></span>`;
    }
    const deboarding = mobileIsDeboarding(f) && ['DEBOARDING', 'AT STAND', 'ON STAND'].includes(rawStatusText);
    const statusText = deboarding ? 'DEBOARDING' : rawStatusText;
    const statusAlt = deboarding ? 'AT STAND' : '';
    const showStatus = deboarding || Boolean(state.pillShowStatus);
    const face = deboarding
      ? (state.pillPhaseAlt ? statusAlt : statusText)
      : (showStatus ? statusText : timingText);
    const title = deboarding ? 'Status: DEBOARDING / AT STAND' : `Timing: ${timingText} · Status: ${statusText}`;
    const aria = deboarding ? 'Status DEBOARDING or AT STAND' : `Timing ${timingText}, status ${statusText}`;
    return `<span class="st-pill st-status-${esc(status)} st-timing-${esc(timingCls)}${showStatus ? ' show-status' : ''}" data-st-cycle="1" data-timing="${esc(timingText)}" data-status="${esc(statusText)}"${statusAlt ? ` data-status-alt="${esc(statusAlt)}"` : ''} title="${esc(title)}" aria-label="${esc(aria)}"><span class="st-face">${esc(face)}</span></span>`;
  }
  function cycleStatusPills() {
    const pills = $$('.st-pill[data-st-cycle]');
    const speedCells = $$('.stat-strip[data-gs]');
    if (!pills.length && !speedCells.length) return;
    const target = !Boolean(state.pillShowStatus);
    const targetSpeed = !Boolean(state.speedShowAirspeed);
    const targetPhaseAlt = !Boolean(state.pillPhaseAlt);
    pills.forEach((el) => el.classList.add('is-swapping'));
    speedCells.forEach((el) => {
      const val = el.querySelector('[data-speed-value]');
      if (val) val.classList.add('is-swapping');
    });
    setTimeout(() => {
      state.pillShowStatus = target;
      state.speedShowAirspeed = targetSpeed;
      state.pillPhaseAlt = targetPhaseAlt;
      const current = $$('.st-pill[data-st-cycle]');
      current.forEach((el) => {
        const face = el.querySelector('.st-face');
        const alt = el.dataset.statusAlt || '';
        if (alt) {
          if (face) face.textContent = targetPhaseAlt ? alt : (el.dataset.status || '');
          el.classList.toggle('show-status', true);
        } else {
          if (face) face.textContent = target ? (el.dataset.status || '') : (el.dataset.timing || '');
          el.classList.toggle('show-status', target);
        }
      });
      $$('.stat-strip[data-gs]').forEach((strip) => {
        const label = strip.querySelector('[data-speed-label]');
        const val = strip.querySelector('[data-speed-value]');
        if (label) label.textContent = targetSpeed ? 'AIRSPEED' : 'GS';
        if (val) val.textContent = targetSpeed ? (strip.dataset.airspeed || 'N/A') : (strip.dataset.gs || 'N/A');
      });
      requestAnimationFrame(() => {
        $$('.st-pill[data-st-cycle]').forEach((el) => {
          if (el.isConnected) el.classList.remove('is-swapping');
        });
        $$('.stat-strip[data-gs] [data-speed-value]').forEach((el) => {
          if (el.isConnected) el.classList.remove('is-swapping');
        });
      });
    }, 230);
  }
  setInterval(cycleStatusPills, 3600);

  // ---------- Supabase auth + REST ----------
  async function authRequest(path, body, method = 'POST') {
    const res = await fetch(`${SB_URL}/auth/v1/${path}`, {
      method,
      headers: { apikey: SB_ANON, 'Content-Type': 'application/json', Authorization: `Bearer ${SB_ANON}` },
      body: body == null ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.msg || data.error_description || data.error || `Sign in failed (${res.status})`);
    return data;
  }
  function saveSession(data) {
    const session = {
      access_token: data.access_token,
      refresh_token: data.refresh_token,
      expires_at: Date.now() + (Number(data.expires_in) || 3600) * 1000,
      user: data.user || (state.session && state.session.user) || null,
    };
    state.session = session;
    try { localStorage.setItem(LS.session, JSON.stringify(session)); } catch { /* ignore */ }
    syncNativeBridge();
  }
  function loadSession() {
    try {
      const s = JSON.parse(localStorage.getItem(LS.session) || 'null');
      if (s && s.access_token && s.refresh_token) state.session = s;
    } catch { state.session = null; }
  }
  function clearSession() {
    state.session = null;
    state.snap = null;
    try { localStorage.removeItem(LS.session); } catch { /* ignore */ }
    try { window.AndroidAlarm?.clearSession?.(); } catch { /* ignore */ }
  }
  let refreshPromise = null;
  async function refreshSession() {
    if (refreshPromise) return refreshPromise;
    refreshPromise = (async () => {
      if (!state.session || !state.session.refresh_token) throw new Error('Session expired - sign in again.');
      const data = await authRequest('token?grant_type=refresh_token', { refresh_token: state.session.refresh_token });
      saveSession(data);
    })();
    try { await refreshPromise; } finally { refreshPromise = null; }
  }
  async function ensureFreshSession() {
    if (!state.session) throw new Error('Not signed in');
    if (Date.now() > (state.session.expires_at || 0) - 60000) await refreshSession();
  }
  async function signIn(email, password) {
    const data = await authRequest('token?grant_type=password', { email, password });
    saveSession(data);
  }
  async function rest(path, { method = 'GET', body = null, headers = {}, retry = true } = {}) {
    await ensureFreshSession();
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = controller ? setTimeout(() => { try { controller.abort(); } catch { /* ignore */ } }, 20000) : null;
    let res;
    try {
      res = await fetch(`${SB_URL}/rest/v1/${path}`, {
        method,
        cache: 'no-store',
        signal: controller ? controller.signal : undefined,
        headers: {
          apikey: SB_ANON,
          Authorization: `Bearer ${state.session.access_token}`,
          'Content-Type': 'application/json',
          Accept: 'application/json',
          ...headers,
        },
        body: body == null ? undefined : JSON.stringify(body),
      });
    } catch (e) {
      if (timer) clearTimeout(timer);
      // Transient network drop: retry idempotent reads once before surfacing an error.
      if (retry && method === 'GET') {
        await sleep(700);
        return rest(path, { method, body, headers, retry: false });
      }
      throw e;
    }
    if (timer) clearTimeout(timer);
    if (res.status === 401 && retry) {
      await refreshSession();
      return rest(path, { method, body, headers, retry: false });
    }
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = text; }
    if (!res.ok) {
      const detail = data && (data.message || data.detail || data.hint) ? (data.message || data.detail || data.hint) : `Request failed (${res.status})`;
      const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  // ---------- state polling ----------
  function pairHashFromUrl() {
    const m = String(location.hash || '').match(/pair=([^&]+)/);
    if (!m) return '';
    try { return decodeURIComponent(m[1]); } catch { return m[1]; }
  }
  function pairCodeCandidates() {
    // ONLY the signed-in pilot's own account id: a phone can never connect to
    // another pilot's desktop/account.
    const uid = ownUid ? String(ownUid() || '').trim() : '';
    if (!uid) return [];
    return [...new Set([uid, uid.toLowerCase()])];
  }
  async function fetchSnapshot() {
    // While a flight is live the snapshot changes every ~10 s anyway: fetch the detail in
    // the SAME request (1 Worker request per poll instead of 2, and one round trip faster).
    // Idle keeps the tiny metadata poll and downloads the big detail only when it changed.
    const liveKnown = Boolean(state.snap && (state.snap.flights || []).some((f) => f && f.status === 'live'));
    for (const token of pairCodeCandidates()) {
      const kind = `mobile_state_${token}`;
      const select = liveKnown ? 'id,at_utc,detail' : 'id,at_utc';
      const rows = await rest(`flight_events?kind=eq.${encodeURIComponent(kind)}&select=${select}&order=id.desc&limit=1`);
      if (!Array.isArray(rows) || !rows.length) continue;
      if (token !== state.pair) {
        state.pair = token;
        try { localStorage.setItem(LS.pair, token); } catch { /* ignore */ }
      }
      const atUtc = String(rows[0].at_utc || '');
      if (token === state.pair && state.snap && state.snapAt === atUtc) return state.snap;
      let rawDetail = liveKnown && rows[0].detail != null ? rows[0].detail : null;
      if (rawDetail == null) {
        const detailRows = await rest(`flight_events?id=eq.${encodeURIComponent(rows[0].id)}&select=detail&limit=1`);
        if (!Array.isArray(detailRows) || !detailRows.length) continue;
        rawDetail = detailRows[0].detail;
      }
      try {
        const detail = typeof rawDetail === 'string' ? JSON.parse(rawDetail) : rawDetail;
        if (!detail || typeof detail !== 'object') continue;
        // Hard account isolation: the desktop snapshot must belong to this phone's
        // signed-in pilot account, otherwise reject it.
        const owner = String(detail.desktop_user_id || '').trim().toLowerCase();
        const mine = String(ownUid() || '').trim().toLowerCase();
        if (!mine || !owner || owner !== mine) continue;
        // Always use the verified account id as the relay key for state/commands/push.
        if (mine !== String(state.pair || '').toLowerCase()) {
          state.pair = ownUid();
          try { localStorage.setItem(LS.pair, state.pair); } catch { /* ignore */ }
        }
        state.snapAt = atUtc;
        return detail;
      } catch { /* try next */ }
    }
    return null;
  }
  function maybeFireTestPush(snap) {
    const tp = snap && snap.test_push;
    const tid = tp && typeof tp === 'object' ? String(tp.id || '') : '';
    if (!tid) return;
    let seen = '';
    try { seen = localStorage.getItem(LS.testPush) || ''; } catch { /* ignore */ }
    // One-shot per device: remember the signal permanently. On the first launch
    // after upgrading, remember the current signal silently so an old test never
    // pops again; genuinely new test signals still notify once.
    if (!seen) {
      state.lastTestPushId = tid;
      try { localStorage.setItem(LS.testPush, tid); } catch { /* ignore */ }
      return;
    }
    if (tid === seen || tid === state.lastTestPushId) return;
    state.lastTestPushId = tid;
    try { localStorage.setItem(LS.testPush, tid); } catch { /* ignore */ }
    const title = String(tp.title || 'SWISS Dispatch test');
    const body = String(tp.body || 'Notifications are working.');
    if (isNativeApp() && window.AndroidAlarm?.testNotification) {
      try { window.AndroidAlarm.testNotification(); } catch { /* ignore */ }
    } else if ('Notification' in window && Notification.permission === 'granted') {
      try { new Notification(title, { body, tag: `lx-test-${tid}` }); } catch { /* ignore */ }
    }
    toast(body, 'ok');
  }

  async function registerClientPresence(force = false) {
    if (!state.session || state.presenceBusy) return;
    const uid = ownUid ? String(ownUid() || '').trim() : '';
    if (!uid) return;
    const now = Date.now();
    // Presence only needs to prove the phone is connected: one small request every 5 min.
    if (!force && now - Number(state.lastPresenceAt || 0) < 300000) return;
    state.lastPresenceAt = now;
    state.presenceBusy = true;
    try {
      const device = deviceId();
      const tokenKey = uid;
      const kind = `mobile_client_${tokenKey}_${device}`;
      const detail = {
        token: tokenKey,
        device_id: device,
        label: (navigator.userAgent || '').slice(0, 180),
        platform: isNativeApp() ? 'android' : 'web',
        app_version: CFG.version || '',
        user_id: uid,
        updated_at: new Date().toISOString(),
      };
      const body = { kind, detail: JSON.stringify(detail), at_utc: new Date().toISOString() };
      const rowKey = `lx_mobile_presence_row_${uid}`;
      let cached = 0;
      try { cached = Number(localStorage.getItem(rowKey) || 0); } catch { cached = 0; }
      if (cached > 0) {
        const patched = await rest(`flight_events?id=eq.${cached}`, { method: 'PATCH', body });
        if (Array.isArray(patched) && patched.length) return;
      }
      const existing = await rest(`flight_events?kind=eq.${encodeURIComponent(kind)}&select=id&limit=10`);
      if (Array.isArray(existing) && existing.length) {
        await rest(`flight_events?id=eq.${existing[0].id}`, { method: 'PATCH', body });
        try { localStorage.setItem(rowKey, String(existing[0].id)); } catch { /* ignore */ }
        // Remove duplicate presence rows left by older versions / concurrent starts.
        for (const extra of existing.slice(1)) {
          if (extra && extra.id != null) {
            try { await rest(`flight_events?id=eq.${extra.id}`, { method: 'DELETE' }); } catch { /* ignore */ }
          }
        }
      } else {
        const created = await rest('flight_events', { method: 'POST', body });
        const row = Array.isArray(created) ? created[0] : created;
        if (row && row.id != null) {
          try { localStorage.setItem(rowKey, String(row.id)); } catch { /* ignore */ }
        }
      }
    } catch { /* presence is best effort */ }
    finally { state.presenceBusy = false; }
  }

  function snapshotRenderKey(snap) {
    try {
      const copy = { ...(snap || {}) };
      delete copy.updated_at;
      return JSON.stringify(copy);
    } catch { return String(Date.now()); }
  }
  async function pollState({ quiet = false } = {}) {
    if (!state.session || (!state.pair && !ownUid())) return null;
    if (state.polling) return null;
    state.polling = true;
    try {
      const snap = await fetchSnapshot();
      if (!snap) {
        state.syncError = 'No live data for this pairing code yet. Check that Dispatch desktop is running.';
        if (!quiet) updateChrome();
        return null;
      }
      state.snap = snap;
      if (typeof snap.sim_paused === 'boolean') {
        state.simPaused = snap.sim_paused;
        try { localStorage.setItem('lx_mobile_sim_paused_v1', state.simPaused ? '1' : '0'); } catch { /* ignore */ }
      }
      maybeFireTestPush(snap);
      registerClientPresence().catch(() => {});
      syncDesktopFollow(snap);
      state.syncAt = Date.now();
      state.syncError = '';
      syncNativeBridge();
      syncTrackerAlertOverlay();
      if (isNativeApp() && snapshotHasOwnActive(snap)) {
        try { window.AndroidAlarm.ensureMonitoring?.(); } catch { /* ignore */ }
      }
      state.firstStateLoaded = true;
      const renderKey = snapshotRenderKey(snap);
      const changed = renderKey !== state.lastRenderKey;
      const profileHash = String(snap.profile_hash || '');
      const profileStale = Boolean(profileHash) && state.profileHash !== profileHash;
      if (changed || profileStale) {
        if (changed) state.lastRenderKey = renderKey;
        if (profileStale) await fetchProfileDetail().catch(() => {});
        updateChrome();
        const typingSearch = document.activeElement && document.activeElement.id === 'flight-search';
        if (!typingSearch) render();
      } else {
        updateChrome();
      }
      syncPushRegistration().catch(() => {});
      if (state.pendingAlarm) {
        state.pendingAlarm = false;
        const fid = state.pendingAlarmFlight;
        const af = allFlights().find((x) => String(x.id) === String(fid)) || pickLiveFlight();
        if (af) {
          const afFc = af.forecast || {};
          const afArr = Number.isFinite(Number(afFc.etaMs)) ? fmtMs(afFc.etaMs) : fmtZ(af.eta_utc);
          startAlarm({
            title: 'TOD reached - start descent',
            body: `Flight ${af.flight_number} from ${iata(af.origin)} to ${iata(af.dest)} - You will arrive at ${iata(af.dest)} at ${afArr}. At the TOD, tap to pause the flight.`,
            flight_id: af.id,
          });
        }
      }
      return snap;
    } catch (e) {
      state.syncError = e.message || 'Sync error';
      updateChrome();
      return null;
    } finally {
      state.polling = false;
    }
  }
  function startPolling() {
    clearInterval(state.pollTimer);
    clearInterval(state.tickTimer);
    clearInterval(state.weatherTimer);
    // Returning to the app / regaining network: sync right away instead of waiting
    // for the next background-throttled timer tick (shows the freshest desktop state).
    if (!state.resumeHooksBound) {
      state.resumeHooksBound = true;
      const wake = () => {
        if (document.hidden) return;
        state.lastPollTryAt = 0;
        pollState({ quiet: true });
      };
      document.addEventListener('visibilitychange', () => { if (!document.hidden) wake(); });
      window.addEventListener('focus', wake);
      window.addEventListener('online', wake);
    }
    // Adaptive cadence: 10 s while a flight is live (good live tracking), 15 s within
    // 20 min of an upcoming departure, 60 s when idle. The timer itself ticks every 5 s
    // and only spends a Worker request when the current cadence is due.
    state.pollTimer = setInterval(() => {
      // Battery saver ON = stop background polling; OFF keeps syncing even when the app
      // is not the active window (browsers may still throttle timers in the background).
      if (document.hidden && state.prefs.battery_saver !== false) return;
      const now = Date.now();
      const flights = (state.snap && state.snap.flights) || [];
      let minGap = 60000;
      if (flights.some((f) => f && f.status === 'live')) minGap = 10000;
      else if (flights.some((f) => {
        if (!f || f.status !== 'upcoming') return false;
        const etd = Date.parse(f.etd_utc || '');
        return Number.isFinite(etd) && Math.abs(etd - now) <= 20 * 60000;
      })) minGap = 15000;
      if (state.lastPollTryAt && now - state.lastPollTryAt < minGap) return;
      state.lastPollTryAt = now;
      pollState({ quiet: true });
    }, 5000);
    state.weatherTimer = setInterval(toggleWeatherPane, 5500);
    state.tickTimer = setInterval(() => {
      if (document.hidden) return;
      if (state.tab === 'home' || state.tab === 'detail') tickHomeCountdown();
      tickLocalAlarmCheck();
    }, 1000);
  }
  function stopPolling() {
    clearInterval(state.pollTimer);
    clearInterval(state.tickTimer);
    clearInterval(state.weatherTimer);
  }

  // ---------- data selectors ----------
  function ownUid() { return state.session && state.session.user ? state.session.user.id : null; }

  function androidStatus() {
    try {
      const raw = window.AndroidAlarm && window.AndroidAlarm.getStatus ? window.AndroidAlarm.getStatus() : '';
      const obj = raw ? JSON.parse(raw) : {};
      return obj && typeof obj === 'object' ? obj : {};
    } catch { return {}; }
  }
  function androidUpdateStatus() {
    try {
      const raw = window.AndroidAlarm && window.AndroidAlarm.getUpdateStatus ? window.AndroidAlarm.getUpdateStatus() : '';
      const obj = raw ? JSON.parse(raw) : {};
      return obj && typeof obj === 'object' ? obj : {};
    } catch { return {}; }
  }

  // Android wrapper bridge: hands the Supabase session/pairing to the native foreground
  // service so exact AlarmManager TOD alarms and notifications keep working in background.
  function syncNativeBridge() {
    if (!window.AndroidAlarm || !state.session || !state.pair) return;
    try {
      // Keep alert toggles in sync between the PWA UI and the native Android settings screen.
      if (window.AndroidAlarm.getPrefs) {
        const np = JSON.parse(window.AndroidAlarm.getPrefs() || '{}');
        if (np.initialized) {
          let changed = false;
          for (const k of Object.keys(DEFAULT_PREFS)) {
            if (typeof np[k] === 'boolean' && typeof state.prefs[k] === 'boolean' && state.prefs[k] !== np[k]) {
              state.prefs[k] = np[k];
              changed = true;
            }
          }
          for (const opt of Object.values(PREF_OPTIONS)) {
            const n = Number(np[opt.key]);
            if (Number.isFinite(n) && opt.values.map(Number).includes(n) && state.prefs[opt.key] !== n) {
              state.prefs[opt.key] = n;
              changed = true;
            }
          }
          if (Object.prototype.hasOwnProperty.call(np, 'preflight_times')) {
            const nativeTimes = normalizePreflightTimes(np.preflight_times);
            const curTimes = normalizePreflightTimes(state.prefs.preflight_times);
            if (JSON.stringify(nativeTimes) !== JSON.stringify(curTimes)) {
              state.prefs.preflight_times = nativeTimes;
              changed = true;
            }
          }
          if ((np.puzzle_kind === 'word' || np.puzzle_kind === 'math') && state.prefs.puzzle_kind !== np.puzzle_kind) {
            state.prefs.puzzle_kind = np.puzzle_kind;
            changed = true;
          }
          if (['easy', 'medium', 'hard'].includes(np.puzzle_level) && state.prefs.puzzle_level !== np.puzzle_level) {
            state.prefs.puzzle_level = np.puzzle_level;
            changed = true;
          }
          for (const key of ['snooze_min', 'snooze_max']) {
            const n = Number(np[key]);
            const allowed = key === 'snooze_min' ? [5, 10, 15, 20] : [1, 2, 3, 5];
            if (allowed.includes(n) && Number(state.prefs[key]) !== n) {
              state.prefs[key] = n;
              changed = true;
            }
          }
          if (changed) {
            savePrefs();
            updatePrefsOnRelay().catch(() => {});
          }
          if (state.prefs.tod === false) stopAlarm();
        }
      }
      const prefsSig = JSON.stringify(state.prefs);
      if (window.AndroidAlarm.setPrefs && state.nativePrefsSig !== prefsSig) {
        state.nativePrefsSig = prefsSig;
        window.AndroidAlarm.setPrefs(prefsSig);
      }
      const uid = ownUid() || '';
      const email = (state.session.user && state.session.user.email) || '';
      const sessionPayload = {
        supabaseUrl: SB_URL,
        anonKey: SB_ANON,
        accessToken: state.session.access_token || '',
        refreshToken: state.session.refresh_token || '',
        expiresAt: state.session.expires_at || 0,
        userId: uid,
        pair: state.pair,
        email,
      };
      const sessSig = JSON.stringify(sessionPayload);
      if (state.nativeSessionSig !== sessSig) {
        state.nativeSessionSig = sessSig;
        window.AndroidAlarm.syncSession(sessSig);
      }
      const nst = androidStatus();
      if (nst && typeof nst.followId === 'string') {
        const fid = nst.followId || null;
        if (String(state.followId || '') !== String(fid || '')) {
          state.followId = fid;
          try {
            if (fid) localStorage.setItem(LS.follow, fid);
            else localStorage.removeItem(LS.follow);
          } catch { /* ignore */ }
          if (state.tab === 'map') updateMobileMap();
        }
      }
    } catch { /* bridge unavailable */ }
  }

  // ---------- pilot profile (top-bar chip + identity card) ----------
  function profileInfo() {
    const p = (state.snap && state.snap.profile) || {};
    const d = state.profileDetail || {};
    const email = d.email || p.email || (state.session && state.session.user && state.session.user.email) || '';
    const full = d.full_name || p.full_name || d.name || p.name || (state.snap && state.snap.pilot_name) || (email ? email.split('@')[0] : 'Pilot');
    const name = (state.snap && state.snap.pilot_name) || d.name || p.name || full;
    return {
      name,
      full_name: full,
      email,
      simbrief_user: d.simbrief_user || p.simbrief_user || '',
      date_of_birth: d.date_of_birth || p.date_of_birth || '',
      photo: d.photo || p.photo || '',
      signature: d.signature || p.signature || '',
      hash: (state.snap && state.snap.profile_hash) || '',
    };
  }
  function shortPilotName(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return 'Pilot';
    if (parts.length === 1) return parts[0];
    const last = parts[parts.length - 1];
    return `${parts[0]} ${last[0].toUpperCase()}.`;
  }
  function initialsFor(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return 'P';
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
  }
  function safePhoto(value) {
    const s = String(value || '').trim();
    return /^data:image\/(?:png|jpeg|jpg|webp);base64,/i.test(s) ? s : '';
  }
  function updateTopProfile() {
    const prof = profileInfo();
    const shortEl = $('#profile-short');
    const avEl = $('#profile-avatar');
    if (shortEl) shortEl.textContent = shortPilotName(prof.full_name || prof.name);
    if (avEl) {
      const photo = safePhoto(prof.photo);
      if (photo) avEl.innerHTML = `<img src="${photo}" alt="" />`;
      else avEl.textContent = initialsFor(prof.full_name || prof.name);
    }
  }
  function profileInitialsFromName(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return 'P';
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
  }
  function profileAge(dob) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dob || '').trim());
    if (!m) return null;
    const y = Number(m[1]), mo = Number(m[2]), d = Number(m[3]);
    const now = new Date();
    let age = now.getFullYear() - y;
    if (now.getMonth() + 1 < mo || (now.getMonth() + 1 === mo && now.getDate() < d)) age -= 1;
    return age >= 0 && age < 130 ? age : null;
  }
  function profileDobLabel(dob) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dob || '').trim());
    if (!m) return '';
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return `${String(Number(m[3])).padStart(2, '0')} ${months[Number(m[2]) - 1] || m[2]} ${m[1]}`;
  }
  function idCardDigits(p) {
    return String(p.id || '').replace(/[^a-zA-Z0-9]/g, '').slice(0, 8).toUpperCase() || 'LOCAL';
  }
  function idCardValidThru() {
    const now = new Date();
    return `${String(now.getMonth() + 1).padStart(2, '0')}/${String(now.getFullYear() + 2).slice(-2)}`;
  }
  function mrzName(fullName) {
    const parts = String(fullName || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toUpperCase()
      .replace(/[^A-Z ]/g, ' ').trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return 'PILOT';
    if (parts.length === 1) return parts[0];
    return `${parts[parts.length - 1]}<<${parts.slice(0, -1).join('<')}`;
  }
  function mrzPad(text, length = 44) {
    const clean = String(text || '').toUpperCase().replace(/[^A-Z0-9<]/g, '<');
    return (clean + '<'.repeat(length)).slice(0, length);
  }
  function renderProfileModal() {
    const prof = profileInfo();
    const d = state.profileDetail || {};
    const snapProf = (state.snap && state.snap.profile) || {};
    const photo = safePhoto(prof.photo);
    const signature = safePhoto(prof.signature);
    const name = prof.full_name || prof.name || 'Pilot';
    const email = prof.email || '';
    const simbrief = prof.simbrief_user || '';
    const dob = prof.date_of_birth || '';
    const age = profileAge(dob);
    const dobLabel = profileDobLabel(dob);
    const bases = Array.isArray(d.home_bases) ? d.home_bases : (Array.isArray(snapProf.home_bases) ? snapProf.home_bases : ['LSZH', 'LSGG']);
    const homeBases = bases.join(' / ') || 'LSZH / LSGG';
    const uid = ownUid() || (state.session && state.session.user && state.session.user.id) || '';
    const digits = idCardDigits({ id: uid });
    const cardNo = `CH-${digits}`;
    const validThru = idCardValidThru();
    const dobDigits = String(dob || '').replace(/-/g, '').slice(2);
    const mrzLine1 = mrzPad(`IDCHEDISPATCH<<${mrzName(name)}`);
    const mrzLine2 = mrzPad(`${digits}<${simbrief ? `SIM${simbrief}` : ''}<<CH${dobDigits || ''}<<${validThru.replace('/', '')}`);
    const nameClass = name.length > 34 ? ' is-xlong' : name.length > 21 ? ' is-long' : '';
    const flipped = state.profileCardFlipped ? ' flipped' : '';
    const host = $('#profile-content');
    if (!host) return;
    host.innerHTML = `
      <section class="id-card${flipped}" id="id-card" aria-label="SWISS pilot identity card" title="Click to flip the card">
        <div class="id-card-inner">
          <div class="id-face id-front">
            <svg class="idf-deco" viewBox="0 0 520 330" preserveAspectRatio="none" aria-hidden="true">
              <path d="M226 -8 L548 -8 L548 204 C 432 170, 322 96, 226 -8 Z" fill="#E60005"/>
              <path d="M312 -8 L548 -8 L548 128 C 472 102, 386 56, 312 -8 Z" fill="#990000" opacity="0.5"/>
            </svg>
            <header class="idf-head">
              <img class="idf-logo" src="../assets/swiss-logo-official.svg" alt="SWISS" />
              <div class="idf-head-right">
                <span class="idf-doc">Crew identification card</span>
                <span class="idf-doc-sub">Swiss International Air Lines Ltd</span>
              </div>
            </header>
            <div class="idf-body">
              <figure class="idf-photo${photo ? '' : ' is-empty'}">
                ${photo ? `<img src="${photo}" alt="Pilot photo" />` : `<span class="idf-photo-initials" aria-hidden="true">${esc(profileInitialsFromName(name))}</span>`}
                <span class="idf-holo" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z" fill="#fff" fill-opacity="0.85"/></svg></span>
              </figure>
              <div class="idf-info">
                <span class="idf-role">Pilot · Flight Dispatch</span>
                <strong class="idf-name${nameClass}" id="profile-card-name" title="${esc(name)}">${esc(name)}</strong>
                <dl class="idf-facts">
                  <div><dt>Date of birth</dt><dd class="mono">${dobLabel ? esc(dobLabel.toUpperCase()) : 'N/A'}</dd></div>
                  <div><dt>Age</dt><dd>${age != null ? `${age} years` : 'N/A'}</dd></div>
                  <div><dt>Pilot ID ? SimBrief</dt><dd class="mono">${simbrief ? esc(simbrief) : 'Not set'}</dd></div>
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
                  ${signature ? `<img class="idb-sign-img" src="${signature}" alt="Pilot signature" />` : `<span class="idb-sign-name mono">${esc(simbrief || 'N/A')}</span>`}
                  <span class="idb-sign-label">Pilot ID / signature</span>
                </div>
                <div class="idb-holo"><svg viewBox="0 0 24 24"><path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z" fill="#fff" fill-opacity="0.9"/></svg></div>
              </div>
              <div class="idb-fine">
                <p>This card is the property of Swiss International Air Lines Ltd. and must be surrendered on request.</p>
                <p>Issued by SWISS Dispatch · Operations Control · Zurich (LSZH) / Geneva (LSGG)</p>
                <p>Pilot ID (SimBrief) <b class="mono">${simbrief ? esc(simbrief) : 'N/A'}</b> ? Home base <b>${esc(homeBases)}</b> ? Valid thru <b class="mono">${esc(validThru)}</b></p>
                <p><b>For flight simulation use only</b> ? not valid for real-world travel or identification.</p>
              </div>
              <div class="idb-code-row">
                <span class="idb-barcode" aria-hidden="true"></span>
                <span class="idb-code mono">${esc(mrzLine2.slice(0, 22))}</span>
              </div>
            </div>
          </div>
        </div>
      </section>`;
    $('#id-card', host)?.addEventListener('click', () => {
      state.profileCardFlipped = !state.profileCardFlipped;
      renderProfileModal();
    });
  }
  function openProfileModal() {
    renderProfileModal();
    $('#profile-modal')?.classList.remove('hidden');
  }
  function closeProfileModal() {
    $('#profile-modal')?.classList.add('hidden');
  }
  async function fetchProfileDetail(force = false) {
    if (!state.pair) return;
    const hash = (state.snap && state.snap.profile_hash) || '';
    if (!force && state.profileDetail && state.profileHash === hash) return;
    try {
      const kind = `mobile_profile_${state.pair}`;
      const rows = await rest(`flight_events?kind=eq.${encodeURIComponent(kind)}&select=id,detail&order=id.desc&limit=1`);
      if (Array.isArray(rows) && rows.length) {
        try {
          const detail = typeof rows[0].detail === 'string' ? JSON.parse(rows[0].detail) : rows[0].detail;
          if (detail && typeof detail === 'object') {
            state.profileDetail = detail;
            // Only remember the hash once the matching profile row was actually read;
            // if the desktop has not published it yet, retry on the next poll.
            state.profileHash = hash;
          }
        } catch { /* ignore malformed profile */ }
      }
    } catch { /* profile photo is best effort */ }
  }
  function ownFlights() {
    const fs = (state.snap && state.snap.flights) || [];
    const uid = ownUid();
    return fs.filter((f) => {
      const pid = f.pilot && f.pilot.id;
      if (!pid || !uid) return true; // local/unowned flight on this desktop
      return pid === uid;            // signed-in pilot's own flights only
    });
  }
  function snapshotHasOwnActive(snap) {
    if (!snap || !Array.isArray(snap.flights)) return false;
    const uid = ownUid();
    return snap.flights.some((f) => {
      if (!f || !['live', 'upcoming'].includes(f.status)) return false;
      const pid = f.pilot && f.pilot.id;
      if (!pid || !uid) return true;
      return pid === uid;
    });
  }
  function allFlights() { return (state.snap && state.snap.flights) || []; }
  function sortByEtd(list) { return [...list].sort((a, b) => Date.parse(a.etd_utc || 0) - Date.parse(b.etd_utc || 0)); }
  // Most recent completed/past flight first across all pilots (actual arrival/completion).
  function flightRecencyMs(f) {
    const t = (f && f.track) || {};
    const candidates = f && f.status === 'cancelled'
      ? [f.etd_utc, f.filed_etd_utc, f.eta_utc]
      : [t.in_utc, t.on_utc, f && f.eta_utc, f && f.etd_utc, f && f.filed_etd_utc];
    for (const value of candidates) {
      const ms = Date.parse(value || '');
      if (Number.isFinite(ms)) return ms;
    }
    return 0;
  }
  function compareRecentPast(a, b) {
    const diff = flightRecencyMs(b) - flightRecencyMs(a);
    return diff || Number((b && b.id) || 0) - Number((a && a.id) || 0);
  }
  // The active own flight is always the EARLIEST one still open (live or upcoming). A later
  // flight flagged live must never jump ahead of an earlier flight that is not completed or
  // cancelled yet (e.g. running late for ZRH->BEG with the return BEG->ZRH already filed).
  function pickOpenOwnFlight(mine) {
    return sortByEtd(mine.filter((f) => f.status === 'live' || f.status === 'upcoming'))[0] || null;
  }
  function pickLiveFlight() {
    const mine = ownFlights();
    if (state.selectedId != null) {
      const picked = mine.find((f) => String(f.id) === String(state.selectedId)) || allFlights().find((f) => String(f.id) === String(state.selectedId));
      if (picked) return picked;
    }
    return pickOpenOwnFlight(mine)
      || sortByEtd(mine.filter((f) => f.status === 'completed')).slice(-1)[0]
      || null;
  }

  // ---------- screens ----------
  function showScreen(which) {
    if (which !== 'pair') stopPairScanner();
    $('#auth-screen').classList.toggle('hidden', which !== 'auth');
    $('#pair-screen').classList.toggle('hidden', which !== 'pair');
    $('#app-shell').classList.toggle('hidden', which !== 'app');
  }
  function liveTrackerMissing() {
    const tr = (state.snap && state.snap.tracker) || null;
    if (!tr || tr.detected !== false) return null;
    // MSFS paused: ElevateX stops publishing a frozen aircraft, so an empty feed is
    // expected - never show the "start ElevateX" alarm while the sim is paused.
    if (state.simPaused || (state.snap && state.snap.sim_paused)) return null;
    const live = ownFlights().filter((f) => {
      if (f.status !== 'live') return false;
      const tr = f.track || {};
      if (tr.on_utc || tr.in_utc) return false;
      return !['landed', 'in_block', 'cancelled', 'diverted'].includes(String(tr.status || '').toLowerCase());
    });
    if (!live.length) return null;
    const name = String(tr.name || '').toLowerCase() === 'volanta' ? 'Volanta' : 'ElevateX';
    return { name, error: tr.error || '', flights: live };
  }
  function syncTrackerAlertOverlay() {
    const overlay = document.getElementById('tracker-alert-overlay');
    if (!overlay) return;
    if (!state.session || !state.pair) { overlay.classList.add('hidden'); return; }
    const info = liveTrackerMissing();
    if (!info) {
      overlay.classList.add('hidden');
      state.trackerAlertDismissedKey = null;
      return;
    }
    const key = `${info.name}|${info.error}`;
    if (state.trackerAlertDismissedKey === key) return;
    const title = document.getElementById('mobile-tracker-alert-title');
    const body = document.getElementById('mobile-tracker-alert-body');
    const err = document.getElementById('mobile-tracker-alert-error');
    const flt = info.flights[0] || {};
    if (title) title.textContent = 'Make sure the flight is active in ElevateX / Volanta!';
    if (body) body.textContent = `${flt.flight_number || 'Your flight'} cannot go until live tracking is detected. Please start ElevateX / Volanta and make sure this flight is active in your tracker, connected to your simulator.`;
    if (err) {
      if (info.error) { err.textContent = info.error; err.classList.remove('hidden'); }
      else { err.textContent = ''; err.classList.add('hidden'); }
    }
    overlay.classList.remove('hidden');
  }

  function render() {
    if (!state.session) { showScreen('auth'); return; }
    if (!state.pair) { showScreen('pair'); return; }
    showScreen('app');
    syncTrackerAlertOverlay();
    updateTopProfile();
    const view = $('#view');
    if (!state.snap && !state.firstStateLoaded) {
      view.innerHTML = `<div class="card empty-card">Loading live data from the desktop…</div>`;
      updateChrome();
      return;
    }
    if (state.tab === 'detail') {
      destroyMobileMap();
      view.innerHTML = renderFlightDetailPage();
      bindViewEvents(view);
      animateProgressBars();
      animateRoutePlane();
      updateChrome();
      return;
    }
    if (state.tab === 'map') {
      if (state.map && state.map.getContainer() === $('#mobile-map')) {
        updateMobileMap();
        updateChrome();
        return;
      }
      destroyMobileMap();
      view.innerHTML = renderMapTabShell();
      bindViewEvents(view);
      initMobileMap();
      updateChrome();
      return;
    }
    destroyMobileMap();
    // Keep the welcome video element alive across Home re-renders (polling updates), otherwise
    // replacing innerHTML reloads the <video> and restarts it from the beginning.
    let keepHeroVideo = null;
    let keepWeatherCard = null;
    if (state.tab === 'home') {
      keepHeroVideo = view.querySelector('.hero-bg-video');
      keepWeatherCard = view.querySelector('.wx-mobile-card');
    }
    if (state.tab === 'home') {
      view.innerHTML = renderHomeTab();
      if (keepHeroVideo) {
        const freshVideo = view.querySelector('.hero-bg-video');
        if (freshVideo && freshVideo.parentNode) {
          keepHeroVideo.muted = true;
          try { keepHeroVideo.currentTime = Number(keepHeroVideo.currentTime) || 0; } catch { /* ignore */ }
          freshVideo.replaceWith(keepHeroVideo);
          if (keepHeroVideo.paused) {
            try {
              const playing = keepHeroVideo.play();
              if (playing && playing.catch) playing.catch(() => {});
            } catch { /* ignore */ }
          }
        }
      }
      let weatherKept = false;
      if (keepWeatherCard) {
        const freshWeather = view.querySelector('.wx-mobile-card');
        if (freshWeather && freshWeather.dataset.wxSig === keepWeatherCard.dataset.wxSig) {
          freshWeather.replaceWith(keepWeatherCard);
          weatherKept = true;
        }
      }
      if (!weatherKept) {
        const list = (state.snap && Array.isArray(state.snap.weather)) ? state.snap.weather : [];
        const cur = list[state.weatherIndex] || null;
        if (cur && state.weatherMode === 'now') startMobileWeatherInfoTicker(mobileWeatherInfoItems(cur));
        else {
          clearInterval(state.weatherInfoTimer);
          state.weatherInfoTimer = null;
        }
      }
    }
    else if (state.tab === 'schedule') view.innerHTML = renderScheduleTab();
    else if (state.tab === 'flights') view.innerHTML = renderFlightsTab();
    else if (state.tab === 'news') view.innerHTML = renderNewsTab();
    else if (state.tab === 'settings') view.innerHTML = renderSettingsTab();
    else view.innerHTML = renderAlertsTab();
    bindViewEvents(view);
    animateProgressBars();
    if (state.tab === 'home') animateRoutePlane();
    updateChrome();
  }
  function updateChrome() {
    const navTab = state.tab === 'detail' ? state.detailFrom : state.tab;
    $$('.nav-btn').forEach((b) => b.classList.toggle('active', b.dataset.mtab === navTab));
    const bell = $('#alerts-btn');
    if (bell) {
      bell.classList.toggle('active', state.tab === 'alerts');
      const pushReady = isNativeApp() || ('Notification' in window && Notification.permission === 'granted' && state.pushSub);
      $('#alerts-dot')?.classList.toggle('hidden', Boolean(pushReady));
    }
    const pauseBtn = $('#pause-btn');
    if (pauseBtn) {
      pauseBtn.classList.toggle('active', Boolean(state.simPaused));
      pauseBtn.disabled = Boolean(state.cmdBusy);
      const label = state.simPaused ? 'Resume MSFS' : 'Pause MSFS';
      pauseBtn.title = label;
      pauseBtn.setAttribute('aria-label', label);
      const icon = state.simPaused
        ? '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>'
        : '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>';
      if (pauseBtn.dataset.icon !== (state.simPaused ? 'play' : 'pause')) {
        pauseBtn.dataset.icon = state.simPaused ? 'play' : 'pause';
        pauseBtn.innerHTML = icon;
      }
    }
    const pill = $('#sync-pill');
    if (!pill) return;
    pill.classList.remove('live', 'error');
    if (state.syncError) {
      pill.textContent = 'Offline / no data';
      pill.classList.add('error');
    } else if (state.syncAt) {
      const age = Math.round((Date.now() - state.syncAt) / 1000);
      pill.textContent = `Live · ${age < 6 ? 'now' : `${age}s`}`;
      pill.classList.add('live');
    } else {
      pill.textContent = 'Connecting…';
    }
  }
  // ---------- timing-coloured, smoothly animated progress bars ----------
  const TIMING_COLORS = { on_time: '#29CE1F', delayed: '#ff7400', late: '#e60005' };
  function timingColor(code) { return TIMING_COLORS[String(code || 'on_time')] || TIMING_COLORS.on_time; }
  function timingColorStops(f, pct) {
    const p = Math.max(0, Math.min(100, Number(pct) || 0));
    const current = String((f.timing || {}).code || 'on_time');
    const base = timingColor(current);
    const marks = (Array.isArray(f.timing_marks) ? f.timing_marks : [])
      .filter((m) => m && typeof m.code === 'string' && Number.isFinite(Number(m.at)))
      .map((m) => ({ at: Math.max(0, Math.min(1, Number(m.at))), code: m.code }))
      .sort((a, b) => a.at - b.at);
    if (!marks.length || p <= 0.05) return [{ offset: 0, color: base }, { offset: 1, color: base }];
    const stops = [];
    const add = (offset, color) => stops.push({ offset: Math.max(0, Math.min(1, offset)), color });
    let color = timingColor(marks[0].code);
    add(0, color);
    for (let i = 1; i < marks.length; i += 1) {
      const m = marks[i];
      if (m.at > p / 100 + 0.0005) break;
      const nextColor = timingColor(m.code);
      if (nextColor === color) continue;
      const pos = (m.at * 100) / p;
      const fade = 0.032;
      add(pos - fade, color);
      add(pos + fade, nextColor);
      color = nextColor;
    }
    add(1, color);
    if (timingColor(current) !== color) {
      add(0.92, color);
      add(1, timingColor(current));
    }
    return stops;
  }
  function progressGradient(f) {
    const pct = Math.max(0, Math.min(100, Number(f.progress || 0) * 100));
    const stops = timingColorStops(f, pct);
    return `linear-gradient(90deg, ${stops.map((s) => `${s.color} ${(s.offset * 100).toFixed(1)}%`).join(', ')})`;
  }
  function progressTrackHtml(f, pct, key) {
    const p = Math.max(0, Math.min(100, Number(pct) || 0));
    const prev = state.progressPrev[key];
    const from = Number.isFinite(Number(prev)) ? Math.max(0, Math.min(100, Number(prev))) : 0;
    return `<div class="progress-track" aria-label="Flight progress"><span class="progress-fill" data-progress-key="${esc(key)}" data-pct="${p.toFixed(2)}" style="width:${from.toFixed(2)}%;background:#e60005"></span></div>`;
  }
  function animateProgressBars() {
    $$('.progress-fill').forEach((el) => {
      const target = Math.max(0, Math.min(100, Number(el.dataset.pct) || 0));
      const key = el.dataset.progressKey || '';
      requestAnimationFrame(() => {
        requestAnimationFrame(() => { el.style.width = `${target.toFixed(2)}%`; });
      });
      if (key) state.progressPrev[key] = target;
    });
  }
  // ---------- in-app alarm mode (looping sound + vibration + full-screen overlay) ----------
  function alarmBeep(ctx) {
    const now = ctx.currentTime;
    [0, 0.26, 0.52].forEach((off, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'square';
      osc.frequency.value = i % 2 === 0 ? 880 : 1175;
      gain.gain.setValueAtTime(0.0001, now + off);
      gain.gain.exponentialRampToValueAtTime(0.16, now + off + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + off + 0.2);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + off);
      osc.stop(now + off + 0.22);
    });
  }
  function ensureAlarmAudio() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      if (!state.alarm.ctx) state.alarm.ctx = new AC();
      if (state.alarm.ctx.state === 'suspended') state.alarm.ctx.resume().catch(() => {});
      return state.alarm.ctx;
    } catch { return null; }
  }
  function newPwaPuzzle() {
    const kind = state.prefs.puzzle_kind === 'math' ? 'math' : 'word';
    state.alarm.kind = kind;
    const title = document.querySelector('#alarm-puzzle-title');
    const q = document.querySelector('#alarm-puzzle-question');
    const input = document.querySelector('#alarm-puzzle-input');
    const err = document.querySelector('#alarm-puzzle-error');
    if (err) err.textContent = '';
    if (input) {
      input.value = '';
      input.setAttribute('inputmode', kind === 'math' ? 'numeric' : 'text');
      input.setAttribute('placeholder', kind === 'math' ? 'Answer' : 'Type the word shown');
      input.setAttribute('autocapitalize', kind === 'math' ? 'off' : 'characters');
      try { input.focus(); } catch { /* ignore */ }
    }
    if (kind === 'math') {
      const a = 11 + Math.floor(Math.random() * 19);
      const b = 3 + Math.floor(Math.random() * 7);
      const c = 2 + Math.floor(Math.random() * 5);
      const d = 5 + Math.floor(Math.random() * 21);
      state.alarm.answer = String((a + b) * c - d);
      if (title) title.textContent = 'SOLVE THE MATHS PUZZLE TO STOP THE ALARM';
      if (q) q.textContent = `(${a} + ${b}) x ${c} - ${d} = ?`;
    } else {
      const words = ['SWISS', 'CABIN', 'CLIMB', 'ZURICH', 'ALPINE', 'CLEARED', 'RUNWAY', 'DESCENT', 'ALTITUDE', 'APPROACH', 'CHECKLIST', 'DISPATCH', 'TAKEOFF', 'CROSSWIND'];
      const word = words[Math.floor(Math.random() * words.length)];
      state.alarm.answer = word;
      if (title) title.textContent = 'TYPE THIS WORD TO STOP THE ALARM';
      if (q) q.textContent = word;
    }
  }

  function checkPwaPuzzle() {
    const input = document.querySelector('#alarm-puzzle-input');
    const err = document.querySelector('#alarm-puzzle-error');
    const raw = String((input && input.value) || '').trim();
    if (!raw) {
      if (err) err.textContent = state.alarm.kind === 'math' ? 'Enter the answer to stop the alarm.' : 'Type the word shown to stop the alarm.';
      return;
    }
    const ok = state.alarm.kind === 'math'
      ? raw.replace(/\s+/g, '') === state.alarm.answer
      : raw.toUpperCase() === state.alarm.answer;
    if (!ok) {
      newPwaPuzzle();
      const errNow = document.querySelector('#alarm-puzzle-error');
      if (errNow) errNow.textContent = 'Wrong answer - the alarm keeps ringing. A new challenge was generated.';
      return;
    }
    stopAlarm();
  }

  function setupPwaAlarmChallenge() {
    const puzzleOn = state.prefs.puzzle === true;
    const puzzle = document.querySelector('#alarm-puzzle');
    const slideWrap = document.querySelector('#alarm-slide-wrap');
    const slide = document.querySelector('#alarm-slide');
    const dismiss = document.querySelector('#alarm-dismiss');
    if (dismiss) dismiss.classList.add('hidden');
    if (puzzleOn) {
      slideWrap?.classList.add('hidden');
      puzzle?.classList.remove('hidden');
      newPwaPuzzle();
    } else {
      puzzle?.classList.add('hidden');
      slideWrap?.classList.remove('hidden');
      if (slide) slide.value = '0';
    }
  }

  function startAlarm(payload = {}) {
    if (state.prefs.tod === false) { stopAlarm(); return; }
    if (state.alarm.active) return;
    const title = payload.title || 'TOD reached - start descent';
    const body = payload.body || 'Top of descent reached. Start your descent checks now.';
    const flightId = payload.flight_id != null ? payload.flight_id : null;
    state.alarm.active = true;
    state.alarm.flightId = flightId;
    const titleEl = $('#alarm-title'), bodyEl = $('#alarm-body'), timeEl = $('#alarm-time');
    if (titleEl) titleEl.textContent = title.replace(/\s*-\s*start descent/i, '').trim() || 'TOD reached';
    if (bodyEl) bodyEl.textContent = body;
    if (timeEl) timeEl.textContent = fmtZ(new Date().toISOString());
    setupPwaAlarmChallenge();
    $('#alarm-overlay')?.classList.remove('hidden');
    try {
      if (navigator.wakeLock && navigator.wakeLock.request) {
        navigator.wakeLock.request('screen').then((lock) => { state.alarm.wakeLock = lock; }).catch(() => {});
      }
    } catch { /* ignore */ }
    const ring = () => {
      const ctx = ensureAlarmAudio();
      if (ctx && ctx.state === 'running') {
        try { alarmBeep(ctx); } catch { /* ignore */ }
      }
      try { navigator.vibrate?.([500, 180, 500, 180, 750]); } catch { /* ignore */ }
    };
    if (state.alarm.timer) clearInterval(state.alarm.timer);
    ring();
    state.alarm.timer = setInterval(ring, 1700);
    if (state.alarm.ctx && state.alarm.ctx.state !== 'running') {
      state.alarm.ctx.resume().then(() => { try { alarmBeep(state.alarm.ctx); } catch { /* ignore */ } }).catch(() => {});
    }
  }
  function stopAlarm() {
    if (state.alarm.timer) clearInterval(state.alarm.timer);
    state.alarm.timer = null;
    state.alarm.active = false;
    state.alarm.flightId = null;
    state.alarm.answer = '';
    try { navigator.vibrate?.(0); } catch { /* ignore */ }
    try { state.alarm.wakeLock?.release?.(); } catch { /* ignore */ }
    state.alarm.wakeLock = null;
    $('#alarm-overlay')?.classList.add('hidden');
    try {
      const slide = document.querySelector('#alarm-slide');
      if (slide) slide.value = '0';
      const input = document.querySelector('#alarm-puzzle-input');
      if (input) input.value = '';
    } catch { /* ignore */ }
    try {
      if (state.alarm.ctx) {
        const old = state.alarm.ctx;
        state.alarm.ctx = null;
        old.close?.().catch?.(() => {});
      }
    } catch { /* ignore */ }
  }
  function tickLocalAlarmCheck() {
    if (state.prefs.tod === false || state.alarm.active || !state.snap) return;
    const live = ownFlights().filter((f) => f.status === 'live');
    for (const f of live) {
      const fc = f.forecast || {};
      if (!fc.airborne || !fc.todPassed || !Number.isFinite(fcNum(fc.todMs))) continue;
      const key = `${f.id}:${(f.track || {}).off_utc || f.etd_utc || ''}`;
      if (state.todAlarmFired[key]) continue;
      state.todAlarmFired[key] = true;
      const arrTxt = Number.isFinite(fcNum(fc.etaMs)) ? fmtMs(fc.etaMs) : fmtZ(f.eta_utc);
      startAlarm({
        title: 'TOD reached - start descent',
        body: `Flight ${f.flight_number} from ${iata(f.origin)} to ${iata(f.dest)} - You will arrive at ${iata(f.dest)} at ${arrTxt}. At the TOD, tap to pause the flight.`,
        flight_id: f.id,
      });
      break;
    }
  }
  function tickHomeCountdown() {
    if (!['home', 'detail'].includes(state.tab) || document.hidden) return;
    const box = document.querySelector('.countdown-box');
    const f = state.tab === 'detail' ? findFlightAny(state.detailId) : pickHomeFlight();
    if (!box || !f) return;
    const now = Date.now();
    box.innerHTML = countdownBlock(f);
    const opsSlot = document.querySelector('[data-hero-ops-slot]');
    if (opsSlot) opsSlot.innerHTML = mobileHeroOpsHtml(f, now);
  }
  function pageHead(eyebrow, titleHtml, sub, badge = '') {
    return `<div class="page-head">
      <div><span class="eyebrow">${esc(eyebrow)}</span><h2>${titleHtml}</h2><p>${esc(sub)}</p></div>
      ${badge ? `<span class="head-badge">${esc(badge)}</span>` : ''}
    </div>`;
  }

  // ---------- Live tab ----------
  function countdownForecastText(f, etaMs) {
    const fc = f.forecast || {};
    const src = fc.etaSource === 'live'
      ? (fc.windAdjusted ? 'wind-adjusted live forecast' : 'live forecast')
      : (fc.etaSource === 'actual' ? 'actual' : (fc.etaSource === 'tracker' ? 'tracker forecast' : 'SimBrief plan'));
    const parts = [`Estimated on-blocks ${fmtMs(etaMs)}`, fmtMsLocal(etaMs, f.dest && f.dest.tz), src];
    if (fc.todPassed) parts.push('TOD passed');
    const wd = fcNum(fc.windDeltaKt);
    if (Number.isFinite(wd) && Math.abs(wd) >= 3) parts.push(`${wd > 0 ? 'tailwind' : 'headwind'} ${Math.abs(Math.round(wd))} kt vs plan`);
    return parts.join(' · ');
  }
  function countdownRemainingHtml(f, now, schedMs, { primary = false } = {}) {
    const t = f.track || {};
    const fc = f.forecast || {};
    let etaMs = fcNum(fc.etaMs);
    if (!Number.isFinite(etaMs)) etaMs = schedMs;
    let targetMs = fcNum(fc.landingMs);
    if (!Number.isFinite(targetMs)) targetMs = etaMs;
    const arrived = f.status === 'completed' || Boolean(t.on_utc) || Boolean(t.in_utc);
    const trackStatus = String(t.status || '').toLowerCase();
    const pos = t.position || {};
    const posGround = pos.on_ground === 1 || pos.on_ground === true || pos.on_ground === '1' || pos.on_ground === 'true';
    const posAir = pos.on_ground === 0 || pos.on_ground === false || pos.on_ground === '0' || pos.on_ground === 'false';
    const airborne = !arrived && f.status === 'live' && !['landed', 'in_block'].includes(trackStatus)
      && (Boolean(t.off_utc) || trackStatus === 'airborne' || posAir) && !posGround;
    if (!airborne && !arrived) {
      // On the ground (preflight / delayed turnaround / boarding / taxi): show the planned
      // estimated flight time as a fixed value, never a live countdown.
      const estMin = Number(f.air_time_min) > 0 ? Number(f.air_time_min) : Number(f.block_min);
      const estMs = Number.isFinite(estMin) && estMin > 0 ? estMin * 60000 : 0;
      return `<div class="${primary ? 'countdown-main-flight' : 'countdown-secondary'}"><div class="countdown-label">Estimated flight time</div><div class="countdown">${esc(fmtDuration(estMs))}</div><div class="countdown-sub">Planned flight time — live countdown starts airborne</div>${offBlocksLineHtml(f, now)}</div>`;
    }
    let remMs = arrived ? 0 : targetMs - now;
    if (!arrived && !(remMs > 0)) remMs = 1000;
    const cls = primary ? 'countdown-main-flight' : 'countdown-secondary';
    return `<div class="${cls}"><div class="countdown-label">Flight time remaining</div><div class="countdown">${esc(fmtDuration(remMs))}</div><div class="countdown-sub">${esc(countdownForecastText(f, etaMs))}</div></div>`;
  }
  function countdownBlock(f) {
    const now = Date.now();
    const t = f.track || {};
    const fc = f.forecast || {};
    if (f.status === 'completed') {
      const inMs = Date.parse(t.in_utc || '');
      const offMs = Date.parse(t.off_utc || '');
      const block = Number.isFinite(inMs) && Number.isFinite(offMs) ? `<div class="countdown-sub">Block time ${esc(fmtDuration(inMs - offMs, { short: true }))}</div>` : '';
      return `<div class="countdown-label">Flight complete</div><div class="countdown">${esc(t.in_utc ? fmtZ(t.in_utc) : 'Done')}</div>${block}`;
    }
    if (f.status === 'cancelled') return `<div class="countdown-label">Flight cancelled</div><div class="countdown">-</div>`;
    if (!t.off_utc) {
      const etd = Date.parse(f.etd_utc || '');
      const diff = etd - now;
      const late = diff < 0;
      if (f.status === 'live') {
        const schedMs = Date.parse(f.eta_utc || '');
        return countdownRemainingHtml(f, now, schedMs, { primary: true });
      }
      const sub = 'Scheduled departure';
      return `<div class="countdown-label">${late ? 'ETD passed by' : 'Departure in'}</div><div class="countdown">${esc(fmtDuration(Math.abs(diff)))}</div><div class="countdown-sub">${esc(sub)} · ETD ${esc(fmtZ(f.etd_utc))} · ${esc(fmtLocal(f.etd_utc, f.origin && f.origin.tz))}</div>`;
    }
    const schedMs = Date.parse(f.eta_utc || '');
    const fallbackMs = Number.isFinite(fcNum(fc.etaMs)) ? fcNum(fc.etaMs) : schedMs;
    return countdownRemainingHtml(f, now, fallbackMs, { primary: true });
  }

  function todayOpsHtml() {
    const mine = ownFlights().filter((f) => f.status !== 'cancelled');
    const todayKey = new Date().toDateString();
    const today = sortByEtd(mine.filter((f) => f.etd_utc && new Date(f.etd_utc).toDateString() === todayKey));
    const nextUp = sortByEtd(mine.filter((f) => ['live', 'upcoming'].includes(f.status)))[0];
    if (!today.length) {
      const nextTxt = nextUp
        ? `Next: <b>${esc(nextUp.flight_number)}</b> · ${esc(new Date(nextUp.etd_utc).toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' }))} · ${esc(fmtZ(nextUp.etd_utc))} · ${esc(iata(nextUp.origin))} → ${esc(iata(nextUp.dest))}`
        : 'No upcoming flights filed.';
      return `<div class="card today-ops"><div class="card-head"><h3>Today's operations</h3><span class="chip completed">No flights today</span></div><div class="muted small">${nextTxt}</div></div>`;
    }
    const live = today.filter((f) => f.status === 'live').length;
    const done = today.filter((f) => f.status === 'completed').length;
    const block = today.reduce((sum, f) => sum + (Number(f.block_min) || 0), 0);
    const blockTxt = block > 0 ? `${Math.floor(block / 60)}h ${String(block % 60).padStart(2, '0')}m` : 'N/A';
    const rows = today.slice(0, 5).map((f) => `<button type="button" class="today-row" data-pick-flight="${esc(f.id)}">
        <b>${flightNoHtml(f.flight_number)}</b>
        <span class="mono">${esc(fmtZ(f.etd_utc))} · ${esc(iata(f.origin))} → ${esc(iata(f.dest))}</span>
        <span class="chip ${esc(f.status)}">${esc(statusLabel(f.status))}</span>
      </button>`).join('');
    return `<div class="card today-ops">
      <div class="card-head"><h3>Today's operations</h3><span class="chip upcoming">${today.length} flight${today.length === 1 ? '' : 's'}</span></div>
      <div class="today-stats">
        <div><b>${today.length}</b><span>Flights</span></div>
        <div><b>${live}</b><span>Live</span></div>
        <div><b>${done}</b><span>Done</span></div>
        <div><b>${esc(blockTxt)}</b><span>Block</span></div>
      </div>
      <div class="today-list">${rows}${today.length > 5 ? `<div class="muted small" style="padding:4px 2px 0">+${today.length - 5} more today in Schedule</div>` : ''}</div>
    </div>`;
  }
  function todNotificationsReady() {
    if (isNativeApp()) {
      const st = androidStatus() || {};
      return st.notifications === true;
    }
    return ('Notification' in window) && Notification.permission === 'granted' && Boolean(state.pushSub);
  }
  function todCard(f) {
    const fc = f.forecast || {};
    const t = f.track || {};
    const todMs = fcNum(fc.todMs);
    if ((f.status !== 'live' && f.status !== 'upcoming') || !Number.isFinite(todMs)) return '';
    const reached = f.status === 'live' && Boolean(fc.todPassed);
    const airborne = f.status === 'live' && Boolean(fc.airborne);
    const todEnabled = state.prefs.tod !== false && todNotificationsReady();
    const dist = fcNum(fc.distToTodNm);
    const mins = fcNum(fc.todInMin);
    let detail = '';
    if (reached) detail = 'Start descent now. Tap the pause button in the top bar if you want to hold at TOD.';
    else if (airborne) {
      const bits = [];
      if (Number.isFinite(dist)) bits.push(`${dist.toFixed(1)} NM to go`);
      if (Number.isFinite(mins)) bits.push(`in ${Math.max(0, Math.round(mins))} min`);
      detail = bits.join(' · ') || 'Top of descent estimate from SimBrief OFP';
    } else detail = 'Before take-off: planned TOD from SimBrief OFP.';
    if (!todEnabled && !reached) detail = 'TOD alert is off. Enable the TOD alarm in Alerts to get the wake-up.';
    else if (airborne && todEnabled) detail += ' · TOD alarm armed';
    else if (!t.off_utc && todEnabled) detail = 'TOD alert arms automatically once airborne.';
    const chip = reached ? 'TOD reached' : (airborne ? (todEnabled ? 'TOD alarm armed' : 'TOD alert off') : 'Planned TOD');
    const chipCls = reached ? 'late' : (airborne && todEnabled ? 'delayed' : 'upcoming');
    return `
      <div class="card tod-card${reached ? ' reached' : ''}">
        <div class="card-head"><h3>TOD · Top of descent</h3><span class="chip ${chipCls}">${chip}</span></div>
        <div class="tod-big">${reached ? 'DESCEND NOW' : esc(fmtMs(todMs))} <span class="muted small mono">${reached ? '' : esc(fmtMsLocal(todMs, f.dest && f.dest.tz))}</span></div>
        <div class="muted small" style="margin-top:4px">${esc(detail)}</div>
      </div>`;
  }
  function estimatedAirspeedKt(f) {
    const pos = (f.track && f.track.position) || {};
    const gs = Number(pos.gs_kt);
    if (!Number.isFinite(gs) || pos.gs_kt == null) return NaN;
    const hdg = Number(pos.hdg), wd = Number(pos.wind_dir), wk = Number(pos.wind_kt);
    if (Number.isFinite(hdg) && Number.isFinite(wd) && Number.isFinite(wk) && wk >= 0) {
      // Wind direction is where the wind comes from: headwind slows ground speed,
      // so TAS = GS + headwind component.
      const headwind = wk * Math.cos(((wd - hdg) * Math.PI) / 180);
      const tas = gs + headwind;
      if (Number.isFinite(tas) && tas > 0) return Math.round(tas);
    }
    return Math.max(0, Math.round(gs));
  }
  function mobileIsDeboarding(f) {
    if (!f || String(f.status || '') !== 'live') return false;
    const t = f.track || {};
    if (t.deboarding_done_utc) return false;
    if (t.deboarding_required) return true;
    const g = state.snap && state.snap.gsx;
    if (!g || g.available === false) return false;
    const phase = String(g.phase || '').trim().toLowerCase();
    if (!phase.includes('deboard')) return false;
    const ap = String(typeof g.airport === 'string' ? g.airport : (g.airport && g.airport.icao) || '').trim().toUpperCase();
    const dest = String((f.dest && f.dest.icao) || '').trim().toUpperCase();
    return !ap || !dest || ap === dest;
  }
  function flightStats(f) {
    const pos = (f.track && f.track.position) || {};
    const alt = Number(pos.alt_ft);
    const gs = Number(pos.gs_kt);
    const hdgRaw = Number(pos.hdg);
    const hdgTxt = Number.isFinite(hdgRaw) && pos.hdg != null
      ? `${String(((Math.round(hdgRaw) % 360) + 360) % 360).padStart(3, '0')}°` : 'N/A';
    const xpdr = pos.xpdr != null && String(pos.xpdr).trim() !== '' ? String(pos.xpdr).trim() : 'N/A';
    const gsTxt = Number.isFinite(gs) && pos.gs_kt != null ? `${Math.round(gs)} kt` : 'N/A';
    const tas = estimatedAirspeedKt(f);
    const aspTxt = Number.isFinite(tas) ? `${tas} kt` : 'N/A';
    const showAsp = Boolean(state.speedShowAirspeed);
    const speedCell = `<div class="stat stat-speed" title="Ground speed / estimated airspeed"><span data-speed-label>${showAsp ? 'AIRSPEED' : 'GS'}</span><b data-speed-value>${esc(showAsp ? aspTxt : gsTxt)}</b></div>`;
    const cells = [
      `<div class="stat"><span>ALT</span><b class="txt">${esc(Number.isFinite(alt) && pos.alt_ft != null ? `${Math.round(alt).toLocaleString('en-US')} ft` : 'N/A')}</b></div>`,
      speedCell,
      `<div class="stat"><span>HDG</span><b class="txt">${esc(hdgTxt)}</b></div>`,
      `<div class="stat"><span>SQUAWK</span><b class="txt">${esc(xpdr)}</b></div>`,
    ];
    return `<div class="stat-strip" data-gs="${esc(gsTxt)}" data-airspeed="${esc(aspTxt)}">${cells.join('')}</div>`;
  }
  function pilotName() {
    return (state.snap && state.snap.pilot_name)
      || (state.session && state.session.user && (state.session.user.email || '').split('@')[0])
      || 'Pilot';
  }
  function heroFlight() {
    return pickOpenOwnFlight(ownFlights());
  }
  function pickHomeFlight() {
    return pickOpenOwnFlight(ownFlights());
  }
  function heroWeekStats() {
    const s = (state.snap && state.snap.pilot_stats) || {};
    const period = s.period || 'this week';
    const n = (v, dec = 0) => Number(v || 0).toLocaleString('en-US', { minimumFractionDigits: dec, maximumFractionDigits: dec });
    return [
      { value: n(s.pax), unit: '', label: `passengers carried ${period}` },
      { value: n(s.dist), unit: 'nm', label: `travelled ${period}` },
      { value: n(s.fuel), unit: 'kg', label: `burnt ${period}` },
      { value: n(s.cargo), unit: 'kg', label: `payload carried ${period}` },
      { value: n(s.hours, 1), unit: 'h', label: `flown ${period}` },
    ];
  }
  function welcomeHeroHtml() {
    const stats = heroWeekStats();
    const welcomeHtml = `<h1><span class="hero-welcome-red">Welcome,</span><br /><b>${esc(pilotName())}</b></h1>`;
    const slides = [{ kind: 'welcome', html: welcomeHtml }];
    stats.forEach((st, idx) => {
      slides.push({
        kind: 'stat',
        html: `<span class="hero-slide-kicker">${esc((state.snap && state.snap.pilot_stats && state.snap.pilot_stats.period) || 'this week')}</span>
          <div class="hero-stat-value">${esc(st.value)}${st.unit ? `<span class="unit">${esc(st.unit)}</span>` : ''}</div>
          <div class="hero-stat-label">${esc(st.label)}</div>`,
      });
      if (idx < stats.length - 1) slides.push({ kind: 'welcome', html: welcomeHtml });
    });
    const active = ((state.heroSlide % slides.length) + slides.length) % slides.length;
    return `
      <section class="welcome-hero" aria-label="Welcome">
        <div class="hero-photo" aria-hidden="true"></div>
        <video class="hero-bg-video" autoplay muted loop playsinline preload="metadata" poster="../assets/hero.jpg" aria-hidden="true">
          <source src="../assets/welcome-hero.mp4" type="video/mp4" />
        </video>
        <div class="hero-shade" aria-hidden="true"></div>
        <div class="hero-content">
          <div class="hero-slides" id="hero-slides">
            ${slides.map((s, i) => `<div class="hero-slide${s.kind === 'stat' ? ' hero-slide-stat' : ' hero-slide-welcome'}${i === active ? ' active' : ''}" data-hero-slide="${i}">${s.html}</div>`).join('')}
          </div>
        </div>
      </section>`;
  }
  function cycleWelcomeHero() {
    if (document.hidden || state.tab !== 'home') return;
    const slides = $$('#hero-slides .hero-slide');
    if (slides.length < 2) return;
    const cur = Math.max(0, slides.findIndex((s) => s.classList.contains('active')));
    const nextIdx = (cur + 1) % slides.length;
    state.heroSlide = nextIdx;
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
  function heroGatesHtml(f) {
    const g = (f && f.gates) || {};
    return `<div class="hero-gates">
      <span>Departure gate <b>${esc(g.departure || 'N/A')}</b></span>
      <span>Arrival gate <b>${esc(g.arrival || 'N/A')}</b></span>
    </div>`;
  }
  function heroRegHtml(f) {
    const ac = (f && f.aircraft) || {};
    const reg = ac.reg || 'N/A';
    const type = [ac.type_icao, ac.type_name].filter(Boolean).join(' · ');
    return `<div class="hero-reg"><b>${esc(reg)}</b><span class="hero-reg-type">${esc(type)}</span></div>`;
  }

  function distanceRemainingHtml(f) {
    const fc = f.forecast || {};
    let rem = fcNum(fc.remainingNm);
    if (!Number.isFinite(rem)) {
      const total = fcNum(fc.totalNm), flown = fcNum(fc.flownNm);
      rem = Number.isFinite(total) && Number.isFinite(flown) ? Math.max(0, total - flown) : NaN;
    }
    if (!Number.isFinite(rem) || rem < 0) {
      return '<span class="dist-cycle"><span class="dist-face dist-nm">-- NM remaining</span></span>';
    }
    const nm = Math.round(rem);
    const km = Math.round(rem * 1.852);
    const mi = Math.round(rem * 1.150779);
    return `<span class="dist-cycle" aria-label="${esc(nm.toLocaleString('en-US'))} NM remaining">
      <span class="dist-face dist-nm">${esc(nm.toLocaleString('en-US'))} NM remaining</span>
      <span class="dist-face dist-km">${esc(km.toLocaleString('en-US'))} km remaining</span>
      <span class="dist-face dist-mi">${esc(mi.toLocaleString('en-US'))} mi remaining</span>
    </span>`;
  }
  function routeVisualHtml(f, progress) {
    const pct = Math.max(0, Math.min(100, Number(progress) || 0));
    const x1 = 14, x2 = 336, y = 18;
    const planeX = x1 + (x2 - x1) * (pct / 100);
    return `<div class="route-visual" aria-hidden="true">
      <svg class="rv-svg" viewBox="0 0 350 46" preserveAspectRatio="none">
        <line class="rv-track" x1="${x1}" y1="${y}" x2="${x2}" y2="${y}" stroke-width="2.4" stroke-linecap="round" />
        ${pct > 0.05 ? `<line class="rv-progress-line" x1="${x1}" y1="${y}" x2="${planeX.toFixed(1)}" y2="${y}" stroke="#e60005" stroke-width="3.2" stroke-linecap="round" />` : ''}
        <g class="rv-plane-group" data-flight="${esc(f.id)}" data-tx="${planeX.toFixed(1)}" data-ty="${y}" data-ang="90" data-pct="${pct.toFixed(2)}" transform="translate(${planeX.toFixed(1)} ${y}) rotate(90) scale(0.78) translate(-12 -12)">
          <path d="${PLANE_PATH}" fill="#ffffff" stroke="none" />
        </g>
      </svg>
      <span class="rv-end start">${esc(iata(f.origin))}</span>
      <span class="rv-end end">${esc(iata(f.dest))}</span>
    </div>`;
  }
  function animateRoutePlane() {
    const g = document.querySelector('.rv-plane-group');
    if (!g) { state.routePrev = null; return; }
    const target = {
      flight: g.dataset.flight || '',
      x: Number(g.dataset.tx) || 0,
      y: Number(g.dataset.ty) || 0,
      ang: Number(g.dataset.ang) || 0,
      pct: Number(g.dataset.pct) || 0,
    };
    const prev = state.routePrev;
    const setTransform = (x, y, ang) => {
      g.setAttribute('transform', `translate(${x.toFixed(1)} ${y.toFixed(1)}) rotate(${ang.toFixed(1)}) scale(0.78) translate(-12 -12)`);
    };
    if (prev && String(prev.flight) === String(target.flight) && Math.abs(prev.pct - target.pct) > 0.01) {
      let da = target.ang - prev.ang;
      while (da > 180) da -= 360;
      while (da < -180) da += 360;
      const start = performance.now();
      const duration = 950;
      const frame = (now) => {
        const tt = Math.min(1, (now - start) / duration);
        const ease = 1 - Math.pow(1 - tt, 3);
        setTransform(prev.x + (target.x - prev.x) * ease, prev.y + (target.y - prev.y) * ease, prev.ang + da * ease);
        if (tt < 1 && g.isConnected) requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
    }
    state.routePrev = target;
  }
  const HOME_WEATHER_LINE_SETS = {
    snow_cold: [
      'Snowy and cold today \u2014 a perfect excuse for a hot chocolate while the runway lights glow.',
      'Snow is falling and the air is crisp \u2014 wrap up warm and enjoy the winter wonderland.',
      'Cold and snowy \u2014 take it slow on the roads and keep a warm drink close by.',
    ],
    snow_mild: [
      'Snow is falling \u2014 take it slow, stay warm and enjoy the winter view.',
      'Light snow in the air \u2014 a beautiful day to watch the flakes drift past the window.',
    ],
    storm: [
      'Thunderstorms around \u2014 stay safe, keep dry and watch the storm roll by.',
      'Stormy skies today \u2014 maybe wait it out with a hot drink before heading out.',
      'Thunder is rumbling nearby \u2014 stay indoors if you can and enjoy the show from the window.',
    ],
    rain_cold: [
      'Rainy and chilly \u2014 grab a warm coat and a cup of tea before heading out.',
      'Cold rain outside \u2014 perfect weather for a blanket, a book and something warm to drink.',
      'Wet and cool today \u2014 take an umbrella and give yourself extra time on the way to the airport.',
    ],
    rain_mild: [
      'Rain is moving through \u2014 take an umbrella and enjoy the sound of it on the windows.',
      'A little rain never stopped a good flight \u2014 keep dry and enjoy the fresh air.',
      'Showers on and off today \u2014 pack a light rain jacket just in case.',
    ],
    mist: [
      'Misty and calm \u2014 visibility is low, so take your time and travel safely.',
      'Foggy start to the day \u2014 drive carefully and let the world wake up slowly.',
      'Soft mist in the air \u2014 a quiet, mysterious kind of morning.',
    ],
    freezing: [
      'Freezing cold today! Wrap up warm, grab a hot chocolate and keep your gloves handy.',
      'Brr \u2014 it is properly freezing out there. Hat, scarf and a hot drink are essential!',
      'Very cold today \u2014 layer up and treat yourself to a warm drink before the flight.',
    ],
    cold: [
      'Cold weather today! Make sure to grab a cup of hot chocolate and stay warm.',
      'Cold weather today! A warm scarf and a cup of hot chocolate sound like a great idea.',
      'Chilly and crisp \u2014 perfect weather for a hot drink and a cozy jacket.',
    ],
    chilly: [
      'Chilly out there \u2014 a warm jacket and a hot drink before the flight are a good idea.',
      'A bit chilly today \u2014 grab a sweater and enjoy the crisp fresh air.',
      'Cool morning \u2014 a light jacket will keep you comfortable while you travel.',
    ],
    cool: [
      'Cool and crisp \u2014 perfect flying weather with a light jacket.',
      'Fresh and cool today \u2014 great conditions for a smooth climb into clear skies.',
      'A crisp, cool day \u2014 the kind of weather that makes flying feel wonderful.',
    ],
    mild: [
      'Mild and pleasant today \u2014 ideal conditions for a smooth flight.',
      'Lovely mild weather today \u2014 perfect for a walk on the apron before departure.',
      'Comfortable temperatures and calm skies \u2014 a great day to travel.',
    ],
    warm: [
      'Warm and sunny \u2014 bring some water and enjoy the clear skies.',
      'Warm sunshine today \u2014 stay hydrated and enjoy the bright blue sky.',
      'A beautifully warm day \u2014 grab a cold drink and take in the view.',
    ],
    hot: [
      'Hot day! Stay hydrated and keep cool before heading to the airport.',
      'It is scorching today \u2014 plenty of water, shade and maybe an ice cream before the flight.',
      'Very hot outside \u2014 take it easy and stay cool until departure.',
    ],
    clear: [
      'Clear skies today \u2014 a gorgeous day for flying.',
      'Blue skies all the way \u2014 visibility is fantastic and the views will be stunning.',
      'Not a cloud in sight \u2014 enjoy a beautiful day in the air.',
    ],
    cloudy: [
      'Soft clouds overhead \u2014 calm skies and a great day to be in the air.',
      'Partly cloudy skies today \u2014 smooth conditions and pleasant temperatures for flying.',
      'A blanket of clouds overhead \u2014 cozy weather and a calm day ahead.',
    ],
    default: [
      'A lovely day to be in the air.',
      'Blue skies and smooth flying ahead.',
      'The sky is waiting \u2014 enjoy your flight.',
    ],
  };

  function homeWeatherLine(w, seed = '') {
    if (!w) return 'The sky is waiting \u2014 have a great flight.';
    // Stable per station / conditions / day so a background re-render never changes the line.
    const stamp = new Date().toISOString().slice(0, 10);
    const keyText = `${seed}|${stamp}|${w.condition || ''}|${w.temperature_c ?? ''}|${w.label || ''}`;
    let h = 0;
    for (let i = 0; i < keyText.length; i += 1) h = ((h * 31) + keyText.charCodeAt(i)) >>> 0;
    const pick = (key) => {
      const list = HOME_WEATHER_LINE_SETS[key] || HOME_WEATHER_LINE_SETS.default;
      return list[h % list.length];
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

  // ---------- Welcome weather tab: Zurich <-> Geneva cross-fade from live METAR ----------
  function weatherKind(w) {
    const cond = String((w && w.condition) || '').toLowerCase();
    const label = String((w && w.label) || '').toLowerCase();
    const ph = ((w && w.phenomena) || []).join(' ').toLowerCase();
    if (ph.includes('ts') || cond.includes('thunder') || ph.includes('lt')) return 'storm';
    if (cond.includes('snow') || ph.includes('sn') || ph.includes('sg') || ph.includes('pl')) return 'snow';
    if (cond.includes('rain') || cond.includes('drizzle') || ph.includes('ra') || ph.includes('dz') || ph.includes('sh')) return 'rain';
    if (cond.includes('fog') || ph.includes('fg') || cond.includes('mist') || ph.includes('br') || ph.includes('hz')) return 'fog';
    if (cond.includes('clear') || cond.includes('sun') || label.includes('clear') || label.includes('sunny')) return 'clear';
    if (cond.includes('partly') || label.includes('partly')) return 'partly';
    return 'cloud';
  }
  function weatherIconSvg(w) {
    const kind = weatherKind(w);
    const cloud = '<path d="M20 44h26a9 9 0 0 0 1-18 14 14 0 0 0-27-3A10 10 0 0 0 20 44z" fill="#d7e0ea"/>';
    if (kind === 'clear') {
      return '<svg viewBox="0 0 64 64" aria-hidden="true"><circle cx="32" cy="32" r="12" fill="#f5c542"/><g stroke="#f5c542" stroke-width="3" stroke-linecap="round"><path d="M32 8v6M32 50v6M8 32h6M50 32h6M15 15l4 4M45 45l4 4M49 15l-4 4M19 45l-4 4"/></g></svg>';
    }
    if (kind === 'partly') {
      return '<svg viewBox="0 0 64 64" aria-hidden="true"><circle cx="42" cy="20" r="9" fill="#f5c542"/><g stroke="#f5c542" stroke-width="2.4" stroke-linecap="round"><path d="M42 5v4M42 31v4M27 20h4M53 20h4M31 9l3 3M50 28l3 3M53 9l-3 3M34 28l-3 3"/></g>' + cloud + '</svg>';
    }
    if (kind === 'rain') {
      return '<svg viewBox="0 0 64 64" aria-hidden="true">' + cloud + '<g stroke="#4fb0ff" stroke-width="3" stroke-linecap="round"><path d="M23 49l-2 7M33 49l-2 7M43 49l-2 7"/></g></svg>';
    }
    if (kind === 'snow') {
      return '<svg viewBox="0 0 64 64" aria-hidden="true">' + cloud + '<g fill="#e8f4ff"><circle cx="23" cy="52" r="2.4"/><circle cx="33" cy="55" r="2.4"/><circle cx="43" cy="52" r="2.4"/></g></svg>';
    }
    if (kind === 'storm') {
      return '<svg viewBox="0 0 64 64" aria-hidden="true">' + cloud + '<path d="M34 45l-6 10h6l-3 9 11-12h-6l4-7z" fill="#f5c542"/></svg>';
    }
    if (kind === 'fog') {
      return '<svg viewBox="0 0 64 64" aria-hidden="true"><path d="M22 34h22a8 8 0 0 0 1-16 13 13 0 0 0-25-3A9 9 0 0 0 22 34z" fill="#d7e0ea"/><g stroke="#9aa6b6" stroke-width="3" stroke-linecap="round"><path d="M12 42h40M16 49h34M21 56h24"/></g></svg>';
    }
    return '<svg viewBox="0 0 64 64" aria-hidden="true">' + cloud + '</svg>';
  }
  function wxDailyList(s) {
    return (s && Array.isArray(s.daily)) ? s.daily.filter((d) => d && d.condition) : [];
  }
  function wxForecastDayLabel(dateStr, index = 0) {
    if (index === 0) return 'Today';
    if (index === 1) return 'Tomorrow';
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(dateStr || ''));
    if (!m) return `Day ${index + 1}`;
    const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    if (Number.isNaN(d.getTime())) return dateStr;
    return d.toLocaleDateString('en-GB', { weekday: 'short' });
  }
  function mobileWeatherInfoItems(s) {
    const w = (s && s.weather) || {};
    if (!s || !s.raw || !s.weather) return ['Weather unavailable'];
    const windDir = w.wind_dir;
    const windSpd = w.wind_speed_kt != null && Number.isFinite(Number(w.wind_speed_kt)) ? Math.round(Number(w.wind_speed_kt)) : null;
    const windGust = w.wind_gust_kt != null && Number.isFinite(Number(w.wind_gust_kt)) ? Math.round(Number(w.wind_gust_kt)) : null;
    const windTxt = windDir != null
      ? `${typeof windDir === 'number' ? `${String(Math.round(windDir)).padStart(3, '0')}\u00b0` : String(windDir)} ${windSpd != null ? windSpd : 'N/A'} kt${windGust != null ? ` G${windGust}` : ''}`
      : (windSpd === 0 || (windSpd == null && windGust == null) ? 'calm' : `${windSpd != null ? `${windSpd} kt` : 'N/A'}${windGust != null ? ` G${windGust}` : ''}`);
    const visNum = Number(w.visibility_km);
    const visTxt = w.visibility_km != null && Number.isFinite(visNum) ? (visNum >= 9.95 && visNum <= 10.05 ? '10 km+' : `${visNum} km`) : 'N/A';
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
    if (w.dewpoint_c != null && Number.isFinite(Number(w.dewpoint_c))) items.push(`Dew point ${Math.round(Number(w.dewpoint_c))}\u00b0C`);
    return items;
  }
  function weatherPaneHtml(s, idx, mode = 'now') {
    const w = (s && s.weather) || {};
    const station = (s && s.station) || 'N/A';
    const name = (s && s.name) || station;
    const cat = String((s && s.flight_category) || w.flight_category || 'N/A').toUpperCase();
    const temp = Number(w.temperature_c);
    const tempTxt = Number.isFinite(temp) && w.temperature_c != null ? `${Math.round(temp)}\u00b0C` : 'N/A';
    const cozy = homeWeatherLine(s && s.raw ? w : null, station);
    const daily = wxDailyList(s);
    if (mode === 'forecast' && daily.length) {
      return `<div class="wx-mobile-pane active wx-slide-up" data-wx-index="${idx}" data-wx-mode="forecast">
        <div class="wx-mobile-forecast">
          <div class="wx-mobile-top">
            <div><span class="wx-mobile-city">${esc(name)}</span><b class="mono">${esc(station)}</b></div>
            <span class="wx-forecast-kicker">Next few days</span>
          </div>
          <div class="wx-mobile-days">${daily.slice(0, 4).map((d, i) => `
            <div class="wx-mobile-day">
              <span class="wx-day-icon">${weatherIconSvg(d)}</span>
              <b class="wx-day-name">${esc(wxForecastDayLabel(d.date, i))}</b>
              <span class="wx-day-temp"><strong>${d.tmax_c != null ? `${Math.round(Number(d.tmax_c))}\u00b0` : '--'}</strong><i>${d.tmin_c != null ? `${Math.round(Number(d.tmin_c))}\u00b0` : '--'}</i></span>
            </div>`).join('')}</div>
        </div>
        <p class="wx-mobile-cozy">${esc(cozy)}</p>
      </div>`;
    }
    const infoItems = mobileWeatherInfoItems(s);
    return `<div class="wx-mobile-pane active wx-slide-up" data-wx-index="${idx}" data-wx-mode="now">
      <div class="wx-mobile-body">
        <div class="wx-mobile-icon">${s && s.raw ? weatherIconSvg(w) : '<span class="muted small">N/A</span>'}</div>
        <div class="wx-mobile-info">
          <div class="wx-mobile-top">
            <div><span class="wx-mobile-city">${esc(name)}</span><b class="mono">${esc(station)}</b></div>
            <span class="wx-cat wx-cat-${esc(cat.toLowerCase())}">${esc(cat)}</span>
          </div>
          <div class="wx-mobile-temp"><b>${esc(tempTxt)}</b><span>${esc(w.label || (s && s.error) || 'Weather unavailable')}</span></div>
          <div class="wx-info-line" aria-live="polite"><span class="wx-info-item">${esc(infoItems[0] || '')}</span></div>
        </div>
      </div>
      <p class="wx-mobile-cozy">${esc(cozy)}</p>
    </div>`;
  }
  function mobileWeatherSig(list, idx, mode) {
    return list.map((s) => {
      const w = (s && s.weather) || {};
      const daily = wxDailyList(s).map((d) => `${d.date}:${d.condition}:${d.tmax_c}:${d.tmin_c}`).join(',');
      return [s && s.station, s && s.observed_at, w.condition, w.temperature_c, w.label, w.wind_speed_kt, w.visibility_km, w.qnh_hpa, w.humidity_pct, daily].join(':');
    }).join('|') + `|${idx}|${mode}`;
  }
  function weatherWidgetHtml() {
    const list = (state.snap && Array.isArray(state.snap.weather)) ? state.snap.weather : [];
    if (!list.length) return '';
    if (state.weatherIndex >= list.length) state.weatherIndex = 0;
    const idx = state.weatherIndex;
    const daily = wxDailyList(list[idx]);
    const mode = state.weatherMode === 'forecast' && daily.length ? 'forecast' : 'now';
    state.weatherMode = mode;
    const sig = mobileWeatherSig(list, idx, mode);
    return `<div class="card wx-mobile-card" data-card="weather" data-wx-sig="${esc(sig)}">
      <div class="card-head"><h3>Weather \u00b7 Switzerland</h3><span class="wx-mobile-dots">${list.map((_, i) => `<i class="${i === idx ? 'active' : ''}" data-wx-dot="${i}"></i>`).join('')}</span></div>
      <div class="wx-mobile-stage" id="wx-mobile-stage">${weatherPaneHtml(list[idx], idx, mode)}</div>
    </div>`;
  }
  function startMobileWeatherInfoTicker(items) {
    clearInterval(state.weatherInfoTimer);
    state.weatherInfoTimer = null;
    const slot = document.querySelector('.wx-info-line');
    if (!slot || !items || !items.length) return;
    let i = 0;
    const paint = () => { slot.innerHTML = `<span class="wx-info-item">${esc(items[i])}</span>`; };
    if (items.length < 2) { paint(); return; }
    state.weatherInfoTimer = setInterval(() => {
      if (document.hidden || state.tab !== 'home') return;
      const liveSlot = document.querySelector('.wx-info-line');
      if (!liveSlot) return;
      i = (i + 1) % items.length;
      liveSlot.innerHTML = `<span class="wx-info-item">${esc(items[i])}</span>`;
    }, 2300);
  }
  function updateMobileWeatherStage() {
    const list = (state.snap && Array.isArray(state.snap.weather)) ? state.snap.weather : [];
    if (!list.length || state.tab !== 'home') return;
    if (state.weatherIndex >= list.length) state.weatherIndex = 0;
    const idx = state.weatherIndex;
    const s = list[idx];
    const daily = wxDailyList(s);
    const mode = state.weatherMode === 'forecast' && daily.length ? 'forecast' : 'now';
    state.weatherMode = mode;
    const stage = document.querySelector('#wx-mobile-stage');
    if (stage) stage.innerHTML = weatherPaneHtml(s, idx, mode);
    $$('.wx-mobile-dots i').forEach((d) => d.classList.toggle('active', Number(d.dataset.wxDot) === idx));
    const card = document.querySelector('.wx-mobile-card');
    if (card) card.dataset.wxSig = mobileWeatherSig(list, idx, mode);
    if (mode === 'now') startMobileWeatherInfoTicker(mobileWeatherInfoItems(s));
    else { clearInterval(state.weatherInfoTimer); state.weatherInfoTimer = null; }
  }
  function toggleWeatherPane() {
    const list = (state.snap && Array.isArray(state.snap.weather)) ? state.snap.weather : [];
    if (!list.length || document.hidden || state.tab !== 'home') return;
    const cur = list[state.weatherIndex] || {};
    const daily = wxDailyList(cur);
    if (state.weatherMode === 'now' && daily.length) {
      state.weatherMode = 'forecast';
    } else {
      state.weatherMode = 'now';
      if (list.length > 1) state.weatherIndex = (state.weatherIndex + 1) % list.length;
    }
    updateMobileWeatherStage();
  }
  function nextUpCardHtml(current) {
    const next = sortByEtd(ownFlights().filter((f) => f.status === 'upcoming'));
    const n = next.find((x) => !current || String(x.id) !== String(current.id));
    if (!n) return '';
    const mins = Math.max(0, Math.round((Date.parse(n.etd_utc || '') - Date.now()) / 60000));
    return `<div class="card next-card">
      <div class="card-head"><h3>Next up</h3><span class="chip upcoming">Upcoming</span></div>
      <div class="flt-no">${flightNoHtml(n.flight_number)}</div>
      <div class="route-big">${esc(iata(n.origin))}<i>→</i>${esc(iata(n.dest))}</div>
      <div class="countdown-sub">Departs in ${esc(fmtDuration(mins * 60000, { short: true }))} · ETD ${esc(fmtZ(n.etd_utc))} · Gate ${esc((n.gates || {}).departure || 'N/A')}</div>
      <div class="actions-row"><button type="button" class="btn ghost small" data-pick-flight="${esc(n.id)}">Open flight</button></div>
    </div>`;
  }
  function findFlightAny(id) {
    if (id == null) return null;
    return ownFlights().find((f) => String(f.id) === String(id))
      || allFlights().find((f) => String(f.id) === String(id)) || null;
  }
  function openFlightDetail(id) {
    const target = findFlightAny(id);
    if (target && target.status === 'cancelled') {
      toast('Cancelled flights cannot be opened.');
      return;
    }
    state.detailId = id;
    state.detailFrom = state.tab === 'detail' ? state.detailFrom : state.tab;
    state.tab = 'detail';
    render();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  function renderFlightDetailPage() {
    const backNames = { home: 'Home', schedule: 'Schedule', flights: 'Flights', map: 'Live map', news: 'News', alerts: 'Alerts' };
    const backName = backNames[state.detailFrom] || 'Back';
    const backBtn = `<button type="button" class="detail-back-btn" data-detail-back="1">← Back to ${esc(backName)}</button>`;
    const f = findFlightAny(state.detailId);
    if (!f) return `${backBtn}<div class="card empty-card"><b>Flight not found</b><br><span class="small">It may have been removed from Dispatch.</span></div>`;
    if (f.status === 'completed') return `${backBtn}${renderFlightReviewPage(f)}`;
    const timing = f.timing || {};
    const tColor = timingColor(timing.code);
    const fc = f.forecast || {};
    const orig = f.origin || {};
    const dest = f.dest || {};
    const ac = f.aircraft || {};
    const totalNm = fcNum(fc.totalNm);
    const flownNm = fcNum(fc.flownNm);
    const progress = Math.max(0, Math.min(100, Number(f.progress || 0) * 100));
    const gates = f.gates || {};
    const depGate = gates.departure || 'N/A';
    const arrGate = gates.arrival || 'N/A';
    const schedDepIso = f.filed_etd_utc || f.etd_utc || '';
    const schedArrIso = mapScheduledArrivalIso(f);
    const detailTrack = f.track || {};
    const actualDepIso = detailTrack.out_utc || detailTrack.off_utc || '';
    const arrActualIso = detailTrack.in_utc || detailTrack.on_utc || '';
    const fcEtaMs = fcNum(fc.etaMs);
    const estArrIso = arrActualIso || (Number.isFinite(fcEtaMs) ? new Date(fcEtaMs).toISOString() : (f.eta_utc || ''));
    const depTargetIso = actualDepIso || f.etd_utc || schedDepIso;
    const arrTargetIso = estArrIso || f.eta_utc || schedArrIso;
    const depChanged = Boolean(depTargetIso) && timesDiffer(schedDepIso, depTargetIso);
    const arrChanged = Boolean(arrTargetIso) && timesDiffer(schedArrIso, arrTargetIso);
    const depPrimaryIso = depChanged ? depTargetIso : schedDepIso;
    const arrPrimaryIso = arrChanged ? arrTargetIso : schedArrIso;
    const depLocal = fmtLocal(depPrimaryIso, orig.tz);
    const arrLocal = fmtLocal(arrPrimaryIso, dest.tz);
    const depSchedLocal = fmtLocal(schedDepIso, orig.tz);
    const arrSchedLocal = fmtLocal(schedArrIso, dest.tz);
    const blockTxt = f.block_min ? `${Math.floor(Number(f.block_min) / 60)}h ${String(Number(f.block_min) % 60).padStart(2, '0')}m` : 'N/A';
    const typeTxt = [ac.type_icao, ac.type_name].filter(Boolean).join(' · ') || 'N/A';
    const photo = safeAircraftPhotoUrl(ac.photo_url || ac.photo_thumb_url);
    const photoCredit = ac.photo_credit || '';
    const progressMeta = distanceRemainingHtml(f);
    return `${backBtn}
      <section class="detail-top-card detail-top-card-full">
        <div class="detail-photo-box detail-photo-wide">
          ${photo ? `<img src="${esc(photo)}" alt="${esc(ac.reg || 'Aircraft')}" loading="lazy" referrerpolicy="no-referrer" />` : '<span class="detail-photo-ph">No aircraft photo</span>'}
          ${photoCredit ? `<small>${esc(photoCredit)}</small>` : ''}
        </div>
        <div class="detail-route-block">
          <div class="detail-codes">
            <div class="detail-code"><b>${esc(iata(orig))}</b><span>${esc(airportName(orig))}</span><em>Gate ${esc(depGate)}</em></div>
            <i class="detail-route-arrow">\u2192</i>
            <div class="detail-code right"><b>${esc(iata(dest))}</b><span>${esc(airportName(dest))}</span><em>Gate ${esc(arrGate)}</em></div>
          </div>
          <div class="detail-flight-line"><b class="mono">${flightNoHtml(f.flight_number || 'Flight')}</b><span class="mono">${esc(ac.reg || 'N/A')}${ac.type_icao ? ` \u00b7 ${esc(ac.type_icao)}` : ''}</span></div>
        </div>
      </section>
      <article class="hero-flight detail-progress-card">
        <div class="hero-top">
          <div class="chip-row">
            ${flightStatusChip(f)}${statusTimingPill(f)}
          </div>
          <div class="hero-top-right">
            <div data-hero-ops-slot>${mobileHeroOpsHtml(f)}</div>
            ${heroRegHtml(f)}
          </div>
        </div>
        <div class="countdown-box timing-${esc(timing.code || 'on_time')}">${countdownBlock(f)}</div>
        ${routeVisualHtml(f, progress)}
        <div class="progress-meta"><span>${progressMeta}</span><span>${progress.toFixed(0)}% &middot; ${esc(fmtZ(f.eta_utc))} ETA</span></div>
        <div style="margin-top:12px">${flightStats(f)}</div>
      </article>
      <div class="card">
        <div class="card-head"><h3>Flight information</h3><span class="chip ${esc(f.status)}">${esc(statusLabel(f.status))}</span></div>
        <div class="grid-2">
          <div class="stat"><span>DEPARTURE</span><b style="color:${tColor}">${esc(fmtZ(depPrimaryIso))}</b>${depChanged ? `<small class="time-old-line"><s>${esc(depSchedLocal)} LT · ${esc(iata(orig))}</s></small><small>${esc(depLocal)} LT · ${esc(iata(orig))}</small>` : `<small>${esc(depLocal)} LT · ${esc(iata(orig))}</small>`}</div>
          <div class="stat"><span>ARRIVAL</span><b style="color:${tColor}">${esc(fmtZ(arrPrimaryIso))}</b>${arrChanged ? `<small class="time-old-line"><s>${esc(arrSchedLocal)} LT · ${esc(iata(dest))}</s></small><small>${esc(arrLocal)} LT · ${esc(iata(dest))}</small>` : `<small>${esc(arrLocal)} LT · ${esc(iata(dest))}</small>`}</div>
          <div class="stat"><span>AIRCRAFT</span><b class="txt">${esc(ac.reg || 'N/A')}</b><small>${esc((f.airline && f.airline.name) || ac.operator || ac.manufacturer || 'Fleet aircraft')}</small></div>
          <div class="stat"><span>TYPE</span><b class="txt">${esc(typeTxt)}</b></div>
          <div class="stat"><span>CALLSIGN</span><b>${esc(f.callsign || 'N/A')}</b></div>
          <div class="stat"><span>BLOCK TIME</span><b>${esc(blockTxt)}</b></div>
          <div class="stat"><span>DEPARTURE GATE</span><b class="txt">${esc(depGate)} · ${esc(iata(orig))}</b></div>
          <div class="stat"><span>ARRIVAL GATE</span><b class="txt">${esc(arrGate)} · ${esc(iata(dest))}</b></div>
          <div class="stat"><span>FLIGHT LEVEL</span><b>${esc(f.flight_level || 'N/A')}</b></div>
          <div class="stat"><span>ALTERNATE</span><b>${esc(f.alternate || 'N/A')}</b></div>
        </div>
        <div class="stat" style="margin-top:8px"><span>ROUTE</span><b class="txt mono" style="white-space:normal;overflow:visible">${esc(f.route || 'N/A')}</b></div>
      </div>
      `;
  }

  function fmtReviewTime(iso, tz) {
    if (!iso) return 'N/A';
    return `${fmtZ(iso)} \u00b7 ${fmtLocal(iso, tz)}`;
  }
  function minutesBetween(aIso, bIso) {
    const a = Date.parse(aIso || ''), b = Date.parse(bIso || '');
    if (!Number.isFinite(a) || !Number.isFinite(b) || b < a) return null;
    return Math.round((b - a) / 60000);
  }
  function fmtMinutesShort(min) {
    if (min == null || !Number.isFinite(Number(min))) return 'N/A';
    const m = Math.max(0, Math.round(Number(min)));
    return m >= 60 ? `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, '0')}m` : `${m}m`;
  }
  function reviewAirlineLabel(flightNumber) {
    const fn = String(flightNumber || '').toUpperCase();
    if (fn.startsWith('WK') || fn.startsWith('EDW')) return 'Edelweiss';
    if (fn.startsWith('2L') || fn.startsWith('OAW')) return 'Helvetic';
    if (fn.startsWith('CS') || fn.startsWith('CSW') || fn.startsWith('EIGER')) return 'Chair';
    return 'SWISS';
  }
  function renderFlightReviewPage(f) {
    const timing = f.timing || {};
    const t = f.track || {};
    const ac = f.aircraft || {};
    const orig = f.origin || {};
    const dest = f.dest || {};
    const gates = f.gates || {};
    const plan = f.plan || {};
    const planFuel = plan.fuel || {};
    const planWeights = plan.weights || {};
    const photo = safeAircraftPhotoUrl(ac.photo_url || ac.photo_thumb_url);
    const photoCredit = ac.photo_credit || '';
    const typeTxt = [ac.manufacturer, ac.type_name || ac.type_icao].filter(Boolean).join(' ') || 'N/A';
    const series = Array.isArray(f.track_series) ? f.track_series : [];
    const alts = series.map((p) => Number(p.alt_ft)).filter((v) => Number.isFinite(v));
    const gsList = series.map((p) => Number(p.gs_kt)).filter((v) => Number.isFinite(v));
    const maxAlt = alts.length ? Math.max(...alts) : null;
    const avgGs = gsList.length ? gsList.reduce((a, b) => a + b, 0) / gsList.length : null;
    const maxGs = gsList.length ? Math.max(...gsList) : null;
    const fpm = f.landing_fpm != null && Number.isFinite(Number(f.landing_fpm)) ? `${Math.round(Number(f.landing_fpm))} fpm` : 'N/A';
    const landG = f.landing_g != null && Number.isFinite(Number(f.landing_g)) ? `${Number(f.landing_g).toFixed(2)} G` : 'N/A';
    const landSpd = f.landing_speed_kt != null && Number.isFinite(Number(f.landing_speed_kt)) ? `${Math.round(Number(f.landing_speed_kt))} kt` : 'N/A';
    const blockMin = minutesBetween(t.out_utc, t.in_utc) ?? (f.block_min != null ? Number(f.block_min) : null);
    const airMin = minutesBetween(t.off_utc, t.on_utc) ?? (f.air_time_min != null ? Number(f.air_time_min) : null);
    const taxiOut = minutesBetween(t.out_utc, t.off_utc);
    const taxiIn = minutesBetween(t.on_utc, t.in_utc);
    const routeText = f.route || '';
    const waypoints = Array.isArray(f.waypoints) ? f.waypoints.filter(Boolean) : [];
    const cell = (label, value, sub = '') => `<div class="rev-cell"><span>${esc(label)}</span><b>${value == null || value === '' ? 'N/A' : value}</b>${sub ? `<small>${esc(sub)}</small>` : ''}</div>`;
    const timeRow = (label, iso, tz) => `<div class="rev-time-row"><span>${esc(label)}</span><b class="mono">${esc(fmtReviewTime(iso, tz))}</b></div>`;
    const num = (v) => { const n = Number(v); return Number.isFinite(n) ? n : null; };
    const intNum = (v) => { const n = Number(v); return Number.isFinite(n) ? Math.round(n) : null; };
    const fmtInt = (n) => n == null ? 'N/A' : Number(n).toLocaleString('en-US');
    const pilotName = (f.pilot && f.pilot.name) || '';
    const dateIso = f.etd_utc || t.out_utc;
    const dateTxt = dateIso ? new Date(dateIso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : 'N/A';

    const paxRaw = f.pax != null ? num(f.pax) : (num(plan.pax_actual) ?? num(plan.passengers) ?? num(planWeights.pax_count));
    const pax = paxRaw != null ? Math.max(0, Math.round(paxRaw)) : null;
    const maxPax = num(plan.aircraft && plan.aircraft.max_passengers);
    const seatFactor = pax != null && maxPax && maxPax > 0 ? Math.round((pax / maxPax) * 100) : null;

    const flow = num(f.fuel_flow_kg_h);
    let usedKg = intNum(f.fuel_burn_kg);
    if (flow != null && flow > 0 && blockMin != null && blockMin > 0) usedKg = Math.round(flow * blockMin / 60);
    const plannedTrip = intNum(planFuel.trip);
    const plannedBurn = plannedTrip != null && plannedTrip > 0
      ? plannedTrip
      : (intNum(plan.total_burn) != null && intNum(plan.total_burn) > 0 ? intNum(plan.total_burn) : null);
    const fuelDelta = usedKg != null && plannedBurn != null ? plannedBurn - usedKg : null;
    const co2Used = usedKg != null ? Math.round(usedKg * 3.16) : null;
    const co2Saved = fuelDelta != null && fuelDelta > 0 ? Math.round(fuelDelta * 3.16) : null;
    const fuelPerPax = usedKg != null && pax != null && pax > 0 ? Math.round(usedKg / pax) : null;
    const co2PerPax = co2Used != null && pax != null && pax > 0 ? Math.round(co2Used / pax) : null;

    const distRaw = num(f.distance_nm);
    const planDist = num(plan.route_distance_nm) ?? num(plan.air_distance_nm);
    const distNm = distRaw != null && distRaw > 0 ? distRaw : (planDist != null && planDist > 0 ? planDist : null);
    const distKm = distNm != null ? Math.round(distNm * 1.852) : null;
    const distMiles = distNm != null ? Math.round(distNm * 1.150779) : null;
    const avgSpeed = distNm != null && airMin != null && airMin > 0
      ? Math.round(distNm / (airMin / 60))
      : (avgGs != null ? Math.round(avgGs) : null);
    const montBlancFt = 15781;
    const altCompare = maxAlt != null && maxAlt > 0 ? Math.round((maxAlt / montBlancFt) * 10) / 10 : null;
    const blockPlan = num(f.block_min);
    const blockDelta = blockMin != null && blockPlan != null && blockPlan > 0 ? Math.round(blockMin - blockPlan) : null;
    // Delay review: pilot-planned delay, actual departure/arrival delay and the reason.
    const plannedDelayRaw = num(f.planned_delay_min);
    const plannedDelay = plannedDelayRaw != null && plannedDelayRaw > 0 ? Math.round(plannedDelayRaw) : null;
    const plannedDelayText = plannedDelay == null ? 'N/A' : (plannedDelay >= 60 ? `${Math.floor(plannedDelay / 60)} h ${String(plannedDelay % 60).padStart(2, '0')} min` : `${plannedDelay} min`);
    const actualDepDelay = t.off_utc && f.filed_etd_utc ? Math.round((Date.parse(t.off_utc) - Date.parse(f.filed_etd_utc)) / 60000) : null;
    const actualArrDelay = t.in_utc && f.eta_utc ? Math.round((Date.parse(t.in_utc) - Date.parse(f.eta_utc)) / 60000) : null;
    const signedDelay = (v) => v == null || !Number.isFinite(v) ? 'N/A' : `${v > 0 ? '+' : ''}${v} min`;
    const delayReasonText = String(f.delay_reason || '').trim();

    const leafSvg = '<svg class="rev-leaf" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 4C10 4 4 10 4 19c9 0 15-6 16-15Z" fill="currentColor"/><path d="M6 18 14 10" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linecap="round"/></svg>';
    let fuelSavedCell = cell('Fuel saved', 'N/A', 'SimBrief plan vs flight');
    if (fuelDelta != null && fuelDelta > 0) {
      fuelSavedCell = cell('Fuel saved', `<span class="rev-eco">${leafSvg}${fmtInt(fuelDelta)} kg</span>`, 'less than the SimBrief trip fuel');
    } else if (fuelDelta != null && fuelDelta < 0) {
      fuelSavedCell = cell('Fuel over plan', `${fmtInt(Math.abs(fuelDelta))} kg`, 'more than the SimBrief trip fuel');
    } else if (fuelDelta === 0) {
      fuelSavedCell = cell('Fuel saved', `<span class="rev-eco">${leafSvg}0 kg</span>`, 'spot on the SimBrief trip fuel');
    }

    const funFacts = [];
    if (altCompare != null) funFacts.push(cell('Mont Blanc check', `${altCompare}\u00d7`, 'your highest altitude vs Mont Blanc (15,781 ft)'));
    if (distKm != null) funFacts.push(cell('Distance in kilometres', `${fmtInt(distKm)} km`, distMiles != null ? `${fmtInt(distMiles)} miles flown` : ''));
    if (seatFactor != null) funFacts.push(cell('Seat factor', `${seatFactor}%`, maxPax ? `${fmtInt(pax)} of ${fmtInt(Math.round(maxPax))} seats` : ''));
    if (co2PerPax != null) funFacts.push(cell('CO\u2082 per passenger', `${fmtInt(co2PerPax)} kg`, 'estimated for this flight'));
    if (avgSpeed != null) funFacts.push(cell('Average speed', `${fmtInt(avgSpeed)} kt`, `${fmtInt(Math.round(avgSpeed * 1.852))} km/h`));
    if (blockDelta != null) funFacts.push(cell('Block time vs plan', blockDelta === 0 ? 'On plan' : `${blockDelta > 0 ? '+' : ''}${blockDelta} min`, blockDelta < 0 ? 'faster than the filed block time' : (blockDelta > 0 ? 'longer than the filed block time' : 'exactly the filed block time')));

    return `<div class="review-page">
      ${photo
        ? `<figure class="rev-photo"><img src="${esc(photo)}" alt="${esc(ac.reg || 'Aircraft')}" loading="lazy" referrerpolicy="no-referrer" />${photoCredit ? `<figcaption>${esc(photoCredit)}</figcaption>` : ''}</figure>`
        : `<div class="rev-photo rev-photo-empty"><span>No aircraft photo</span></div>`}
      <header class="rev-head">
        <span class="rev-eyebrow">FLIGHT REVIEW</span>
        <h1>${flightNoHtml(f.flight_number || 'Flight')}</h1>
        <div class="rev-route">${esc(iata(orig))} <i>\u2192</i> ${esc(iata(dest))}</div>
        <div class="rev-route-names">${esc(airportName(orig))} \u2192 ${esc(airportName(dest))}</div>
        <div class="rev-chips">${statusTimingPill(f)}</div>
      </header>
      <section class="rev-section">
        <h2>Flight</h2>
        <div class="rev-grid">
          ${cell('Date', esc(dateTxt))}
          ${cell('Pilot', esc(pilotName || 'N/A'))}
          ${cell('Airline', esc((f.airline && (f.airline.name || f.airline.iata)) || reviewAirlineLabel(f.flight_number)))}
          ${cell('Callsign', esc(f.callsign || 'N/A'))}
          ${cell('Aircraft', `<span class="mono">${esc(ac.reg || 'N/A')}</span>`, typeTxt)}
          ${cell('Flight level', esc(f.flight_level || 'N/A'))}
          ${cell('Alternate', esc(f.alternate || 'N/A'))}
          ${cell('Passengers', pax != null ? esc(fmtInt(pax)) : 'N/A')}
          ${cell('Departure gate', `${esc(gates.departure || 'N/A')} \u00b7 ${esc(iata(orig))}`)}
          ${cell('Arrival gate', `${esc(gates.arrival || 'N/A')} \u00b7 ${esc(iata(dest))}`)}
        </div>
      </section>
      <section class="rev-section">
        <h2>Times</h2>
        <div class="rev-times">
          ${timeRow('Off-blocks \u00b7 ' + iata(orig), t.out_utc, orig.tz)}
          ${timeRow('Take-off \u00b7 ' + iata(orig), t.off_utc, orig.tz)}
          ${timeRow('Landing \u00b7 ' + iata(dest), t.on_utc, dest.tz)}
          ${timeRow('In-block \u00b7 ' + iata(dest), t.in_utc, dest.tz)}
        </div>
        <div class="rev-grid rev-grid-top">
          ${cell('Block time', esc(fmtMinutesShort(blockMin)))}
          ${cell('Air time', esc(fmtMinutesShort(airMin)))}
          ${cell('Taxi out', taxiOut != null ? `${taxiOut} min` : 'N/A')}
          ${cell('Taxi in', taxiIn != null ? `${taxiIn} min` : 'N/A')}
        </div>
      </section>
      <section class="rev-section">
        <h2>Delay</h2>
        <div class="rev-grid">
          ${cell('Planned delay', esc(plannedDelayText), plannedDelay != null ? 'entered by the pilot' : 'no planned delay')}
          ${cell('Actual departure delay', esc(signedDelay(actualDepDelay)), actualDepDelay != null ? 'actual off-blocks vs filed ETD' : 'off-blocks not recorded')}
          ${cell('Actual arrival delay', esc(signedDelay(actualArrDelay)), actualArrDelay != null ? 'actual in-block vs scheduled ETA' : 'in-block not recorded')}
          ${cell('Delay reason', esc(delayReasonText || 'N/A'), delayReasonText ? 'selected by the pilot' : 'not specified')}
        </div>
      </section>
      <section class="rev-section">
        <h2>Landing &amp; performance</h2>
        <div class="rev-grid">
          ${cell('Landing rate', esc(fpm))}
          ${cell('Landing G', esc(landG))}
          ${cell('Landing speed', esc(landSpd))}
          ${cell('Max altitude', maxAlt != null ? `${fmtInt(Math.round(maxAlt))} ft` : 'N/A', altCompare != null ? `${altCompare}\u00d7 Mont Blanc` : '')}
          ${cell('Top ground speed', maxGs != null ? `${fmtInt(Math.round(maxGs))} kt` : 'N/A')}
          ${cell('Average ground speed', avgGs != null ? `${fmtInt(Math.round(avgGs))} kt` : 'N/A')}
          ${cell('Average speed', avgSpeed != null ? `${fmtInt(avgSpeed)} kt` : 'N/A', distNm != null && airMin != null && airMin > 0 ? 'distance \u00f7 air time' : '')}
        </div>
      </section>
      <section class="rev-section">
        <h2>Fuel &amp; efficiency</h2>
        <div class="rev-grid">
          ${cell('Fuel used (est.)', usedKg != null ? `${fmtInt(usedKg)} kg` : 'N/A', co2Used != null ? `~${fmtInt(co2Used)} kg CO\u2082` : '')}
          ${cell('Planned trip fuel', plannedBurn != null ? `${fmtInt(plannedBurn)} kg` : 'N/A', plannedBurn != null ? 'SimBrief OFP' : '')}
          ${fuelSavedCell}
          ${cell('CO\u2082 saved', co2Saved != null ? `<span class="rev-eco">${leafSvg}${fmtInt(co2Saved)} kg</span>` : 'N/A', co2Saved != null ? 'vs the SimBrief plan' : '')}
          ${cell('Fuel per passenger', fuelPerPax != null ? `${fmtInt(fuelPerPax)} kg` : 'N/A', pax != null && pax > 0 ? `${fmtInt(pax)} passengers` : '')}
          ${cell('Average fuel flow', flow != null && flow > 0 ? `${fmtInt(Math.round(flow))} kg/h` : 'N/A', 'typ. cruise burn')}
        </div>
      </section>
      ${funFacts.length ? `<section class="rev-section">
        <h2>Fun facts</h2>
        <div class="rev-grid">${funFacts.join('')}</div>
      </section>` : ''}
      ${series.length > 1 ? `<section class="rev-section"><h2>Speed &amp; altitude</h2><div class="rev-graph">${frGraphSvg(series, orig.tz)}</div></section>` : ''}
      <section class="rev-section">
        <h2>Route &amp; distance</h2>
        <div class="rev-grid">
          ${cell('Distance flown', distNm != null ? `${fmtInt(Math.round(distNm))} NM` : 'N/A', distKm != null ? `${fmtInt(distKm)} km \u00b7 ${fmtInt(distMiles)} mi` : '')}
          ${cell('Planned distance', planDist != null && planDist > 0 ? `${fmtInt(Math.round(planDist))} NM` : 'N/A', planDist != null && planDist > 0 ? 'SimBrief OFP' : '')}
        </div>
        ${routeText ? `<p class="rev-route-text mono">${esc(routeText)}</p>` : ''}
        ${waypoints.length ? `<div class="rev-waypoints">${waypoints.map((w) => `<span>${esc(w)}</span>`).join('')}</div>` : ''}
      </section>
    </div>`;
  }
  const EMPTY_WELCOME_MESSAGES = [
    'Ready to fly? Time to go!',
    'The cockpit is ready — where are we heading, captain?',
    'Clear skies ahead — pick a route and take off!',
    'Coffee is ready, captain. Time to fly!',
    'No flights on the board — the sky is waiting.',
  ];
  function emptyWelcomeMessage() {
    const now = new Date();
    const day = Math.floor(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()) / 86400000);
    return EMPTY_WELCOME_MESSAGES[Math.abs(day) % EMPTY_WELCOME_MESSAGES.length];
  }

  function renderHomeTab() {
    const f = pickHomeFlight();
    const welcome = welcomeHeroHtml();
    if (!f) {
      return `${welcome}
        <div class="card empty-card"><b>No live or upcoming flight</b><br><span class="small">${esc(emptyWelcomeMessage())}</span></div>
        ${weatherWidgetHtml()}
        ${homeNewsSliderHtml()}`;
    }
    const t = f.track || {};
    const fc = f.forecast || {};
    const totalNm = fcNum(fc.totalNm);
    const flownNm = fcNum(fc.flownNm);
    const progress = Math.max(0, Math.min(100, Number(f.progress || 0) * 100));
    const timing = f.timing || {};
    const airborne = f.status === 'live' && Boolean(fc.airborne);
    const progressMeta = distanceRemainingHtml(f);
    return `
      ${welcome}
      <article class="hero-flight">
        <div class="hero-top">
          <div class="chip-row">
            ${flightStatusChip(f)}${statusTimingPill(f)}
          </div>
          <div class="hero-top-right">
            <div data-hero-ops-slot>${mobileHeroOpsHtml(f)}</div>
            ${heroRegHtml(f)}
          </div>
        </div>
        <div class="flt-no">${flightNoHtml(f.flight_number || 'Flight')}</div>
        <div class="route-big">${esc(iata(f.origin))}<i>→</i>${esc(iata(f.dest))}</div>
        <div class="route-names">${esc(airportName(f.origin))} → ${esc(airportName(f.dest))}</div>
        ${heroGatesHtml(f)}
        <div class="countdown-box timing-${esc(timing.code || 'on_time')}">${countdownBlock(f)}</div>
        ${routeVisualHtml(f, progress)}
        <div class="progress-meta"><span>${progressMeta}</span><span>${progress.toFixed(0)}% &middot; ${esc(fmtZ(f.eta_utc))} ETA</span></div>
        <div style="margin-top:12px">${flightStats(f)}</div>
      </article>
      ${nextUpCardHtml(f)}
      ${weatherWidgetHtml()}
      ${homeNewsSliderHtml()}`;
  }
  // ---------- Schedule tab ----------
  function flightRowHtml(f, { activeNow = false } = {}) {
    const timing = f.timing || {};
    const t = f.track || {};
    const gates = f.gates || {};
    const isSelected = state.selectedId != null && String(state.selectedId) === String(f.id);
    const isCancelled = f.status === 'cancelled';
    const depPair = flightTimePair(f.etd_utc, (f.origin && f.origin.tz) || 'UTC');
    const arrPair = flightTimePair(f.eta_utc, (f.dest && f.dest.tz) || 'UTC');
    const filedPair = f.filed_etd_utc ? flightTimePair(f.filed_etd_utc, (f.origin && f.origin.tz) || 'UTC') : null;
    const filedEtdMs = Date.parse(f.filed_etd_utc || f.etd_utc || '');
    const etdMs = Date.parse(f.etd_utc || '');
    const etdChanged = Number.isFinite(filedEtdMs) && Number.isFinite(etdMs) && Math.abs(etdMs - filedEtdMs) >= 60000;
    const delayMin = Number(timing.delay_min || 0);
    const delayNote = etdChanged && delayMin > 0 && f.status !== 'completed' && !isCancelled
      ? `<span class="delay-note">Expected delay ${delayMin} min</span>` : '';
    const actualTime = t.in_utc ? { label: 'AIBT', iso: t.in_utc, tz: (f.dest && f.dest.tz) || 'UTC' }
      : (t.off_utc ? { label: 'ATOT', iso: t.off_utc, tz: (f.origin && f.origin.tz) || 'UTC' } : null);
    const actual = actualTime ? `${actualTime.label} ${fmtZ(actualTime.iso)} \u00b7 ${fmtLocal(actualTime.iso, actualTime.tz)}` : '';
    const origCity = airportName(f.origin);
    const destCity = airportName(f.dest);
    const showStatusChip = f.status !== 'completed' && !isCancelled;
    return `<button type="button" class="flight-row timing-${isCancelled ? 'cancelled' : esc(timing.code || 'on_time')} ${f.status} ${activeNow ? 'active-now' : ''} ${isSelected ? 'selected' : ''}"${isCancelled ? ' disabled' : ` data-pick-flight="${esc(f.id)}"`}>
      <div class="fr-top"><b class="fr-flight-no">${flightNoHtml(f.flight_number)}</b><span class="fr-top-chips">${showStatusChip ? flightStatusChip(f) : ''}${statusTimingPill(f)}</span></div>
      <div class="fr-row-route">
        <span class="fr-ap"><b>${esc(iata(f.origin))}</b><small>${esc(origCity && origCity !== 'N/A' ? origCity : '')}</small></span>
        <span class="fr-route-arrow">\u2192</span>
        <span class="fr-ap right"><b>${esc(iata(f.dest))}</b><small>${esc(destCity && destCity !== 'N/A' ? destCity : '')}</small></span>
      </div>
      <div class="fr-row-line"><span class="mono">${esc(depPair.primary)} \u2192 ${esc(arrPair.primary)}</span><span class="time-alt">${esc(depPair.alt)} \u2192 ${esc(arrPair.alt)}</span></div>
      <div class="fr-row-line"><span>${esc((f.aircraft && f.aircraft.reg) || '')}</span><span>Gate ${esc(gates.departure || 'N/A')} \u2192 ${esc(gates.arrival || 'N/A')}</span></div>
      ${actual || delayNote ? `<div class="fr-row-line fr-row-foot"><span class="time-alt">${esc(actual)}</span>${delayNote}</div>` : ''}
    </button>`;
  }
  function dayHeading(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return 'Upcoming';
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const day = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    const diff = Math.round((day - today) / 86400000);
    const label = d.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' });
    if (diff === 0) return `Today · ${label}`;
    if (diff === 1) return `Tomorrow · ${label}`;
    return label;
  }
  function groupUpcomingByDay(list) {
    const groups = new Map();
    for (const f of list) {
      const d = new Date(f.etd_utc || '');
      const key = Number.isNaN(d.getTime()) ? 'unknown' : `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(f);
    }
    let html = '';
    for (const items of groups.values()) {
      html += `<div class="day-title">${esc(dayHeading(items[0].etd_utc))} · ${items.length} flight${items.length === 1 ? '' : 's'}</div>`;
      html += items.map((f) => flightRowHtml(f)).join('');
    }
    return html;
  }
  function renderScheduleTab() {
    const mine = ownFlights();
    const live = sortByEtd(mine.filter((f) => f.status === 'live'));
    const upcoming = sortByEtd(mine.filter((f) => f.status === 'upcoming'));
    const completed = [...mine.filter((f) => f.status === 'completed')].sort(compareRecentPast);
    const cancelled = [...mine.filter((f) => f.status === 'cancelled')].sort(compareRecentPast);
    const view = state.scheduleView === 'completed' ? 'completed' : 'scheduled';
    const head = pageHead(
      'MY SCHEDULE',
      'Schedule',
      view === 'scheduled'
        ? 'Live and upcoming flights. Flown flights move automatically to Completed flights.'
        : 'Flights you have already flown, kept separate from your scheduled flights.',
      view === 'scheduled' ? `${live.length + upcoming.length} scheduled` : `${completed.length} completed`,
    );
    const tabs = `<div class="segmented" role="tablist" aria-label="Schedule views">
      <button type="button" role="tab" class="${view === 'scheduled' ? 'active' : ''}" data-sched-view="scheduled">Scheduled <span class="count">${live.length + upcoming.length}</span></button>
      <button type="button" role="tab" class="${view === 'completed' ? 'active' : ''}" data-sched-view="completed">Completed flights <span class="count">${completed.length + cancelled.length}</span></button>
    </div>`;
    if (view === 'scheduled') {
      let body = '';
      if (live.length) body += `<div class="section-title">Live now <span class="count">${live.length}</span></div>${live.map((f) => flightRowHtml(f, { activeNow: true })).join('')}`;
      if (upcoming.length) body += `<div class="section-title">Upcoming <span class="count">${upcoming.length}</span></div>${groupUpcomingByDay(upcoming)}`;
      if (!body) body = `<div class="card empty-card"><b>No scheduled flights</b><br><span class="small">Flights that have been flown move automatically to <b>Completed flights</b>. File your next flight on the desktop app.</span></div>`;
      return head + tabs + timeModeToggleHtml() + body;
    }
    let body = '';
    if (completed.length) body += `<div class="section-title">Completed flights <span class="count">${completed.length}</span></div>${completed.map((f) => flightRowHtml(f)).join('')}`;
    if (cancelled.length) body += `<div class="section-title">Cancelled flights <span class="count">${cancelled.length}</span></div>${cancelled.map((f) => flightRowHtml(f)).join('')}`;
    if (!body) body = `<div class="card empty-card"><b>No completed flights yet</b><br><span class="small">Flights appear here as soon as they have been flown.</span></div>`;
    return head + tabs + timeModeToggleHtml() + body;
  }

  // ---------- Flights tab ----------
  function renderFlightsTab() {
    const all = allFlights();
    const q = state.query.trim().toLowerCase();
    let rows = [...all].sort((a, b) => Date.parse(b.etd_utc || 0) - Date.parse(a.etd_utc || 0));
    if (state.flightFilter !== 'all') rows = rows.filter((f) => f.status === state.flightFilter);
    if (q) {
      rows = rows.filter((f) => [f.flight_number, f.callsign, iata(f.origin), iata(f.dest), airportName(f.origin), airportName(f.dest), f.aircraft && f.aircraft.reg, f.aircraft && f.aircraft.type_icao, f.route]
        .some((v) => String(v || '').toLowerCase().includes(q)));
    }
    const filters = [['all', 'All'], ['live', 'Live'], ['upcoming', 'Upcoming'], ['completed', 'Completed'], ['cancelled', 'Cancelled']];
    const ownIds = new Set(ownFlights().map((f) => String(f.id)));
    const ownFirst = (a, b) => (ownIds.has(String(a.id)) ? 0 : 1) - (ownIds.has(String(b.id)) ? 0 : 1);
    const liveRows = rows.filter((f) => f.status === 'live')
      .sort((a, b) => ownFirst(a, b) || Date.parse(a.etd_utc || 0) - Date.parse(b.etd_utc || 0));
    const upcomingRows = rows.filter((f) => f.status === 'upcoming')
      .sort((a, b) => ownFirst(a, b) || Date.parse(a.etd_utc || 0) - Date.parse(b.etd_utc || 0));
    const pastRows = rows.filter((f) => f.status === 'completed' || f.status === 'cancelled')
      .sort(compareRecentPast);
    const sections = [
      { key: 'live', title: 'LIVE flights', items: liveRows },
      { key: 'upcoming', title: 'Upcoming flights', items: upcomingRows },
      { key: 'past', title: 'Past flights', items: pastRows },
    ].filter((sec) => sec.items.length);
    const board = sections.length
      ? sections.map((sec) => `<div class="section-title">${sec.title} <span class="count">${sec.items.length}</span></div>${sec.items.map((f) => flightRowHtml(f, { activeNow: f.status === 'live' })).join('')}`).join('')
      : `<div class="card empty-card">No flights match this view.</div>`;
    return `
      ${pageHead('FLIGHT BOARD', 'Flights', 'Every flight known to Dispatch · search or filter by status', `${all.length} total`)}
      <div class="search-row"><input id="flight-search" type="search" placeholder="Search flight, route, registration or type" value="${esc(state.query)}" autocomplete="off" spellcheck="false" /></div>
      <div class="filter-row">${filters.map(([k, l]) => `<button type="button" class="filter-btn${state.flightFilter === k ? ' active' : ''}" data-ffilter="${k}">${l}</button>`).join('')}</div>
      ${timeModeToggleHtml()}
      ${board}`;
  }

  // ---------- News tab (Simple Flying RSS via desktop relay) ----------
  function safeHttpUrl(value) {
    const s = String(value || '').trim();
    return /^https?:\/\//i.test(s) ? s : '';
  }
  // Aircraft photos can be normal web URLs OR a custom fleet photo uploaded on the PC
  // (stored in the shared snapshot as a data:image/...;base64,... URL). Accept only
  // https/http or a real image data URL (never javascript:/data:text/html/etc.).
  function safeAircraftPhotoUrl(value) {
    const s = String(value || '').trim();
    if (/^https?:\/\//i.test(s)) return s;
    if (s.length <= 1600000 && /^data:image\/(?:png|jpe?g|webp);base64,[A-Za-z0-9+/=\s]+$/i.test(s)) return s;
    return '';
  }
  function timeAgo(isoOrRfc) {
    const t = Date.parse(isoOrRfc || '');
    if (!Number.isFinite(t)) return '';
    const s = Math.max(0, Math.round((Date.now() - t) / 1000));
    if (s < 60) return 'just now';
    const m = Math.round(s / 60);
    if (m < 60) return `${m}m ago`;
    const h = Math.round(m / 60);
    if (h < 24) return `${h}h ago`;
    const d = Math.round(h / 24);
    if (d < 7) return `${d}d ago`;
    return new Date(t).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
  }
  function newsCardHtml(item, idx, { feature = false } = {}) {
    const source = esc(item.source || 'SWISS Group');
    const title = esc(item.title || source);
    const summary = esc(_stripClient(item.summary || '', 210));
    const image = safeHttpUrl(item.image);
    const cats = Array.isArray(item.categories) ? item.categories.filter(Boolean).slice(0, 2) : [];
    const when = timeAgo(item.published);
    return `<button type="button" class="news-card${feature ? ' news-feature' : ''}" data-open-news="${idx}">
      ${image ? `<img class="thumb" src="${esc(image)}" alt="" loading="lazy" referrerpolicy="no-referrer" />` : ''}
      <span class="news-body">
        <span class="news-meta">${cats.length ? `<span class="cat">${esc(cats[0])}</span>` : ''}<span>${source}</span>${when ? `<span>\u00b7 ${esc(when)}</span>` : ''}</span>
        <span class="news-title">${title}</span>
        ${summary ? `<span class="news-summary">${summary}</span>` : ''}
        <span class="read">Read in app \u2192</span>
      </span>
    </button>`;
  }
  const NEWS_AIRLINES = [
    { key: 'swiss', name: 'SWISS', source: 'SWISS' },
    { key: 'edelweiss', name: 'Edelweiss', source: 'Edelweiss' },
    { key: 'helvetic', name: 'Helvetic', source: 'Helvetic' },
    { key: 'chair', name: 'Chair', source: 'Chair' },
  ];
  function newsMatchesAirline(item, key) {
    const cfg = NEWS_AIRLINES.find((a) => a.key === key) || NEWS_AIRLINES[0];
    const source = String(item && item.source || '').trim().toLowerCase();
    const link = String(item && item.link || '').toLowerCase();
    if (source === cfg.source.toLowerCase()) return true;
    if (key === 'swiss') return /newsroom\.swiss\.com|swiss\.com/.test(link) && source !== 'edelweiss' && source !== 'helvetic' && source !== 'chair';
    if (key === 'edelweiss') return /flyedelweiss\.com/.test(link);
    if (key === 'helvetic') return /helvetic\.com/.test(link);
    if (key === 'chair') return /chair\.ch/.test(link);
    return false;
  }
  function _stripClient(value, limit) {
    let text = String(value || '').replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
    if (text.length > limit) text = `${text.slice(0, limit - 1).trimEnd()}\u2026`;
    return text;
  }
  function renderNewsArticle(items) {
    const item = items.find((x) => safeHttpUrl(x.link) === state.newsArticleUrl) || null;
    const back = `<button type="button" class="news-back" data-news-back>\u2190 All news</button>`;
    if (!item) {
      return `${back}<div class="card empty-card"><b>Article unavailable</b><br><span class="small">This story is no longer in the current news feed.</span></div>`;
    }
    const img = safeHttpUrl(item.image);
    const link = safeHttpUrl(item.link);
    const cats = Array.isArray(item.categories) ? item.categories.filter(Boolean).slice(0, 2) : [];
    const when = timeAgo(item.published);
    return `${back}
      <article class="news-article">
        ${img ? `<img class="news-article-img" src="${esc(img)}" alt="" referrerpolicy="no-referrer" />` : ''}
        <div class="news-meta">${cats.length ? `<span class="cat">${esc(cats[0])}</span>` : ''}<span>${esc(item.source || 'SWISS Group')}</span>${when ? `<span>\u00b7 ${esc(when)}</span>` : ''}</div>
        <h2 class="news-article-title">${esc(item.title || '')}</h2>
        ${item.summary ? `<p class="news-article-lead">${esc(item.summary)}</p>` : ''}
        <p class="news-article-note small muted">The full story is published on the official ${esc(item.source || 'SWISS Group')} newsroom. Open it below to read the complete release.</p>
        ${link ? `<a class="btn primary block" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Open full story on ${esc(item.source || 'newsroom')} \u2197</a>` : ''}
      </article>`;
  }
  function renderNewsTab() {
    const items = (state.snap && Array.isArray(state.snap.news)) ? state.snap.news : [];
    if (state.newsArticleUrl) return `<div class="news-page">${renderNewsArticle(items)}</div>`;
    const key = NEWS_AIRLINES.some((a) => a.key === state.newsAirline) ? state.newsAirline : 'swiss';
    const header = `<div class="page-head news-head"><div><span class="eyebrow">OFFICIAL AIRLINE NEWS</span><h2>SWISS <b>Group</b></h2></div></div>`;
    const tabs = `<div class="news-tabs" role="tablist" aria-label="News by airline">${NEWS_AIRLINES.map((a) => `<button type="button" role="tab" aria-selected="${a.key === key ? 'true' : 'false'}" class="news-tab${a.key === key ? ' active' : ''}" data-news-airline="${a.key}">${esc(a.name)}</button>`).join('')}</div>`;
    if (!items.length) {
      const err = state.snap && state.snap.news_error ? `<br><span class="small">Last feed error: ${esc(state.snap.news_error)}</span>` : '';
      return `${header}${tabs}<div class="card empty-card"><b>No headlines yet</b><br><span class="small">The desktop Dispatch app fetches the official SWISS, Edelweiss, Helvetic and Chair newsrooms and publishes them here automatically while it is running and online.</span>${err}</div>`;
    }
    const indexed = items.map((item, idx) => ({ item, idx })).filter(({ item }) => newsMatchesAirline(item, key));
    if (!indexed.length) {
      return `${header}${tabs}<div class="card empty-card"><b>No stories right now</b><br><span class="small">This airline's newsroom has no current stories in the feed.</span></div>`;
    }
    return `${header}${tabs}${indexed.map(({ item, idx }, pos) => newsCardHtml(item, idx, { feature: pos === 0 })).join('')}`;
  }

  function homeNewsSliderHtml() {
    const items = (state.snap && Array.isArray(state.snap.news)) ? state.snap.news : [];
    if (!items.length) return '';
    const slides = items.slice(0, 8);
    const active = ((state.homeNewsIndex % slides.length) + slides.length) % slides.length;
    return `<section class="home-news" aria-label="Latest news">
      <div class="home-news-head">
        <div><span class="eyebrow">OFFICIAL AIRLINE NEWS</span><h3>Latest news</h3></div>
        <button type="button" class="home-news-all" data-open-news-tab>All news \u2192</button>
      </div>
      <div class="home-news-track">
        ${slides.map((item, i) => {
          const img = safeHttpUrl(item.image);
          const when = timeAgo(item.published);
          return `<button type="button" class="home-news-slide${i === active ? ' active' : ''}" data-home-news="${i}" aria-label="${esc(item.title || 'News story')}">
            ${img ? `<span class="home-news-bg" style="background-image:url('${esc(img)}')"></span>` : '<span class="home-news-bg"></span>'}
            <span class="home-news-shade"></span>
            <span class="home-news-content">
              <span class="home-news-meta"><b>${esc(item.source || 'SWISS Group')}</b>${when ? ` \u00b7 ${esc(when)}` : ''}</span>
              <span class="home-news-title">${esc(item.title || '')}</span>
              ${item.summary ? `<span class="home-news-summary">${esc(_stripClient(item.summary, 170))}</span>` : ''}
              <span class="home-news-read">Read in app \u2192</span>
            </span>
          </button>`;
        }).join('')}
      </div>
      <div class="home-news-dots" aria-hidden="true">${slides.map((_, i) => `<span${i === active ? ' class="active"' : ''}></span>`).join('')}</div>
    </section>`;
  }
  function cycleHomeNews() {
    if (document.hidden || state.tab !== 'home') return;
    const slides = $$('#view .home-news-slide');
    if (slides.length < 2) return;
    const cur = Math.max(0, slides.findIndex((s) => s.classList.contains('active')));
    const nextIdx = (cur + 1) % slides.length;
    state.homeNewsIndex = nextIdx;
    slides.forEach((el, i) => el.classList.toggle('active', i === nextIdx));
    $$('#view .home-news-dots span').forEach((dot, i) => dot.classList.toggle('active', i === nextIdx));
  }

  // ---------- Alerts / settings tab ----------
  function nextAlarmSummary() {
    const mine = ownFlights();
    const live = mine.find((f) => f.status === 'live' && f.forecast && f.forecast.airborne && Number.isFinite(fcNum(f.forecast.todMs)) && !f.forecast.todPassed);
    if (live) return `TOD wake-up alarm armed for <b>${esc(live.flight_number)}</b> at <b class="mono">${esc(fmtMs(live.forecast.todMs))}</b> (${esc(fmtMsLocal(live.forecast.todMs, live.dest && live.dest.tz))}).`;
    const up = sortByEtd(mine.filter((f) => f.status === 'upcoming'))[0];
    if (up) return `Next departure reminder: <b>${esc(up.flight_number)}</b> at <b class="mono">${esc(fmtZ(up.etd_utc))}</b> (${esc(prefOptionText('departure'))}). TOD alarm arms automatically once airborne.`;
    return 'No upcoming flight yet. Alerts arm automatically when a flight goes live.';
  }
  function prefOptionValue(key) {
    const opt = PREF_OPTIONS[key];
    if (!opt) return null;
    const n = Number(state.prefs[opt.key]);
    return opt.values.map(Number).includes(n) ? n : opt.default;
  }
  function prefOptionText(key) {
    if (key === 'departure') {
      const times = normalizePreflightTimes(state.prefs.preflight_times);
      if (!times.length) return 'no reminders selected';
      return times.map(preflightLeadLabel).join(' · ');
    }
    const opt = PREF_OPTIONS[key];
    if (!opt) return '';
    return opt.label(prefOptionValue(key));
  }
  function prefOptionHtml(key) {
    const opt = PREF_OPTIONS[key];
    if (!opt) return '';
    const cur = prefOptionValue(key);
    return `<select class="pref-select" data-pref-opt="${esc(key)}" aria-label="Timing for this notification">${opt.values.map((v) => {
      const n = Number(v);
      return `<option value="${n}"${n === cur ? ' selected' : ''}>${esc(opt.label(n))}</option>`;
    }).join('')}</select>`;
  }
  function preflightSlotsHtml() {
    const times = normalizePreflightTimes(state.prefs.preflight_times);
    const selects = [0, 1, 2, 3].map((i) => {
      const cur = times[i] || 0;
      const options = [`<option value="0"${cur === 0 ? ' selected' : ''}>Off</option>`, ...PREFLIGHT_CHOICES.map(([val, label]) => {
        const n = Number(val);
        return `<option value="${n}"${cur === n ? ' selected' : ''}>${esc(label)} before</option>`;
      })].join('');
      return `<label class="preflight-slot"><span>Reminder ${i + 1}</span><select class="pref-select" data-preflight-slot="${i}" aria-label="Pre-flight reminder ${i + 1}">${options}</select></label>`;
    }).join('');
    return `<div class="preflight-slots">${selects}</div>
      <small class="preflight-note">Choose up to four reminders. Each message is worded like a SWISS passenger notification and adapts to how far ahead it is sent.</small>`;
  }
  function toggleRowHtml(key, label, desc) {
    const optionHtml = key === 'departure' ? preflightSlotsHtml() : prefOptionHtml(key);
    const rowClass = key === 'departure' ? 'toggle-row preflight-row' : 'toggle-row';
    return `<div class="${rowClass}">
      <div><b>${esc(label)}</b><small>${esc(desc)}</small>${optionHtml}</div>
      <label class="switch"><input type="checkbox" data-pref="${esc(key)}" ${state.prefs[key] !== false ? 'checked' : ''} /><i></i></label>
    </div>`;
  }
  function androidSoundLabels() {
    try {
      const raw = window.AndroidAlarm && window.AndroidAlarm.getSoundLabels ? window.AndroidAlarm.getSoundLabels() : '';
      const obj = raw ? JSON.parse(raw) : {};
      return obj && typeof obj === 'object' ? obj : {};
    } catch { return {}; }
  }
  function alarmChoiceRow(label, desc, prefKey, options) {
    const cur = String(state.prefs[prefKey] ?? '');
    return `<div class="toggle-row">
      <div><b>${esc(label)}</b><small>${esc(desc)}</small>
        <div class="pref-choice-row">${options.map(([val, text]) => `<button type="button" class="pref-choice${String(val) === cur ? ' active' : ''}" data-alarm-choice="${esc(prefKey)}" data-value="${esc(val)}">${esc(text)}</button>`).join('')}</div>
      </div>
    </div>`;
  }
  function renderAlertsTab() {
    const nativeApp = isNativeApp();
    const nativeSt = nativeApp ? androidStatus() : {};
    const supported = nativeApp || ('serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window);
    const perm = nativeApp
      ? (nativeSt.notificationPermission === false ? 'denied' : (nativeSt.notifications ? 'granted' : 'default'))
      : (supported ? Notification.permission : 'unsupported');
    const pushOk = nativeApp ? Boolean(nativeSt.notifications) : (perm === 'granted' && Boolean(state.pushSub));
    const alarmPushCard = `<div class="card">
        <div class="card-head"><h3>Alarm permissions</h3><span class="chip ${pushOk ? 'live' : (perm === 'denied' ? 'late' : 'upcoming')}">${pushOk ? 'Enabled' : (perm === 'denied' ? 'Blocked' : 'Not enabled')}</span></div>
        <p class="muted small pref-card-desc">Allow notifications so the TOD wake-up alarm can ring even with the screen locked. The background service must be running.</p>
        <button type="button" id="enable-push" class="btn ${pushOk ? 'ghost' : 'primary'} block" style="margin-top:9px" ${!supported || state.pushBusy ? 'disabled' : ''}>${nativeApp ? 'Allow alarm notifications' : (pushOk ? 'Refresh alarm permission' : (perm === 'denied' ? 'Notifications blocked in browser settings' : 'Enable alarm notifications'))}</button>
      </div>`;

    const todEnabled = state.prefs.tod !== false;
    const tod10Enabled = state.prefs.tod10 !== false;
    const puzzleOn = state.prefs.puzzle === true;
    const otherGroups = PREF_GROUPS.filter(([group]) => group !== 'TOD alarm');
    const page = state.alertsPage === 'alarm' ? 'alarm' : 'notifications';
    const soundLabels = nativeApp ? androidSoundLabels() : {};
    const alarmSoundName = soundLabels.alarm || 'Default';

    const alarmPage = `
      ${alarmPushCard}
      <div class="card tod-section">
        <div class="card-head"><h3>TOD wake-up alarm</h3><span class="chip ${todEnabled ? 'live' : 'completed'}">${todEnabled ? 'ON' : 'OFF'}</span></div>
        <p class="muted small pref-card-desc">Everything for the top-of-descent wake-up: alarm, ringtone, snooze and puzzle.</p>
        <div class="toggle-row">
          <div><b>TOD wake-up alarm</b><small>Ring and show the full-screen alarm at top of descent</small></div>
          <label class="switch"><input type="checkbox" data-pref="tod" ${todEnabled ? 'checked' : ''} /><i></i></label>
        </div>
        <div class="toggle-row">
          <div><b>TOD heads-up</b><small>Send a heads-up before top of descent — choose how far before</small>${prefOptionHtml('tod10')}</div>
          <label class="switch"><input type="checkbox" data-pref="tod10" ${tod10Enabled ? 'checked' : ''} /><i></i></label>
        </div>
        ${nativeApp ? `<div class="toggle-row">
          <div><b>Alarm ringtone</b><small>Loops on the full-screen wake-up alarm</small></div>
          <button type="button" id="choose-alarm-sound" class="btn tiny ghost">${esc(alarmSoundName)}</button>
        </div>` : ''}
        ${alarmChoiceRow('Snooze duration', 'How long snooze delays the next alarm', 'snooze_min', [[5, '5 min'], [10, '10 min'], [15, '15 min'], [20, '20 min']])}
        ${alarmChoiceRow('Maximum snoozes', 'How many times you can snooze this alarm', 'snooze_max', [[1, '1'], [2, '2'], [3, '3'], [5, '5']])}
        <div class="toggle-row">
          <div><b>Puzzle to stop alarm</b><small>ON = solve a quick wake-up challenge; OFF = slide to stop</small></div>
          <label class="switch"><input type="checkbox" data-pref="puzzle" ${puzzleOn ? 'checked' : ''} /><i></i></label>
        </div>
        <div class="toggle-row">
          <div><b>Vibration</b><small>Vibrate for flight notifications and the TOD alarm</small></div>
          <label class="switch"><input type="checkbox" data-pref="vibrate" ${state.prefs.vibrate !== false ? 'checked' : ''} /><i></i></label>
        </div>
        ${puzzleOn ? `<div class="toggle-row">
          <div><b>Puzzle type</b><small>Choose what you have to solve to silence the alarm</small></div>
          <div class="pref-choice-row">
            <button type="button" class="pref-choice${state.prefs.puzzle_kind !== 'math' ? ' active' : ''}" data-puzzle-kind="word">Type the word</button>
            <button type="button" class="pref-choice${state.prefs.puzzle_kind === 'math' ? ' active' : ''}" data-puzzle-kind="math">Maths puzzle</button>
          </div>
        </div>
        ${alarmChoiceRow('Puzzle difficulty', 'Word: easy = short, medium = longer, hard = two words. Maths: hard = two puzzles', 'puzzle_level', [['easy', 'Easy'], ['medium', 'Medium'], ['hard', 'Hard']])}` : '<div class="notice" style="margin-top:8px">Puzzle is OFF ? the alarm rings with a normal <b>slide-to-stop</b> switch.</div>'}
        ${nativeApp ? '<button type="button" id="test-tod-alarm" class="btn ghost block" style="margin-top:10px">Test TOD alarm</button>' : '<div class="notice" style="margin-top:8px">In-app alarm: full-screen overlay, looping sound, vibration, slide-to-stop and word/maths puzzles.</div>'}
        <div class="notice" style="margin-top:10px">${nextAlarmSummary()}</div>
      </div>`;

    const soundCard = nativeApp ? `<div class="card">
        <div class="card-head"><h3>Notification sounds</h3><span class="chip upcoming">Per notification</span></div>
        <p class="muted small pref-card-desc">Choose a custom sound for each notification separately. Sounds are saved on this phone.</p>
        <button type="button" id="customize-sounds" class="btn ghost block">Customize notification sounds</button>
      </div>` : `<div class="card">
        <div class="card-head"><h3>Notification sounds</h3><span class="chip completed">System</span></div>
        <p class="muted small pref-card-desc" style="margin:0">This browser version uses your phone's system notification sound. Install the Android app to set a custom sound for each notification.</p>
      </div>`;

    const notificationsPage = `
      ${soundCard}
      ${otherGroups.map(([group, gdesc, items]) => {
        const onCount = items.filter(([k]) => state.prefs[k] !== false).length;
        return `<section class="card pref-card">
          <div class="card-head"><h3>${esc(group)}</h3><span class="chip ${onCount ? 'live' : 'completed'}">${onCount}/${items.length} on</span></div>
          <p class="muted small pref-card-desc">${esc(gdesc)}</p>
          ${items.map(([key, label, desc]) => toggleRowHtml(key, label, desc)).join('')}
        </section>`;
      }).join('')}`;

    return `
      ${pageHead('ALERTS', 'Alerts', 'Notifications and Alarm settings')}
      <div class="alerts-pager" role="tablist" aria-label="Alerts settings pages">
        <button type="button" role="tab" aria-selected="${page === 'notifications' ? 'true' : 'false'}" class="${page === 'notifications' ? 'active' : ''}" data-alerts-page="notifications">Notifications</button>
        <button type="button" role="tab" aria-selected="${page === 'alarm' ? 'true' : 'false'}" class="${page === 'alarm' ? 'active' : ''}" data-alerts-page="alarm">Alarm</button>
      </div>
      ${page === 'alarm' ? alarmPage : notificationsPage}`;
  }

  function renderSettingsTab() {
    const nativeApp = isNativeApp();
    const standalone = nativeApp || window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
    const isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent || '');
    const upd = nativeApp ? androidUpdateStatus() : {};
    const updReady = Boolean(upd.ready);
    const updChip = updReady ? 'Ready' : (upd.downloading ? 'Downloading' : (upd.checking ? 'Checking' : (upd.available ? 'Available' : 'Up to date')));
    const updChipCls = updReady ? 'live' : (upd.available || upd.downloading || upd.checking ? 'delayed' : 'completed');
    const updateCard = nativeApp ? `<div class="card">
        <div class="card-head"><h3>App updates</h3><span class="chip ${updChipCls}">${esc(updChip)}</span></div>
        <p class="muted small" style="margin:0 0 9px">Installed v${esc(upd.current || CFG.version || '')}${upd.latest && upd.latest !== upd.current ? ` · latest v${esc(upd.latest)}` : ''}. Check for a new Android build below, or turn on automatic checks.</p>
        <div class="toggle-row">
          <div><b>Automatic update checks</b><small>Check GitHub in the background and download new APKs automatically. Off = manual checks only.</small></div>
          <label class="switch"><input type="checkbox" data-pref="auto_update" ${state.prefs.auto_update ? 'checked' : ''} /><i></i></label>
        </div>
        ${upd.error ? `<div class="notice warn">${esc(upd.error)}</div>` : ''}
        ${updReady ? `<div class="notice ok">Update v${esc(upd.version || upd.latest || '')} is downloaded and ready to install.</div>` : ''}
        <button type="button" id="android-update-action" class="btn ${updReady ? 'primary' : 'ghost'} block" style="margin-top:10px" ${upd.downloading || upd.checking ? 'disabled' : ''}>${upd.downloading ? 'Downloading update...' : (upd.checking ? 'Checking for updates...' : (updReady ? `Install update v${esc(upd.version || upd.latest || '')}` : 'Check for updates'))}</button>
      </div>` : `<div class="card">
        <div class="card-head"><h3>App updates</h3><span class="chip completed">Web app</span></div>
        <p class="muted small" style="margin:0">The web app updates automatically from GitHub Pages. Install the Android app for background notifications and manual APK update checks.</p>
      </div>`;
    const installCard = !standalone ? `<div class="card install-card">
        <div class="card-head"><h3>Install on your phone</h3><span class="chip upcoming">Home screen</span></div>
        <p class="muted small" style="margin:0 0 9px">${isIOS
          ? `In Safari tap <b>Share → Add to Home Screen</b>. Open the installed SWISS Dispatch app, then enable notifications. (iOS 16.4+ required for Web Push).`
          : 'Add SWISS Dispatch to your home screen for a full-screen app experience and reliable notifications.'}</p>
        ${!isIOS && state.installPrompt ? '<button type="button" id="install-app" class="btn primary block">Install SWISS Dispatch app</button>' : ''}
        ${!isIOS && !state.installPrompt ? `<div class="notice">Open this page in Chrome, then use the browser menu <b>${String.fromCharCode(0x22EE)} → Install app / Add to Home screen</b>.</div>` : ''}
      </div>` : '';
    const batteryCard = `<div class="card">
        <div class="card-head"><h3>Battery saver</h3><span class="chip ${state.prefs.battery_saver !== false ? 'live' : 'completed'}">${state.prefs.battery_saver !== false ? 'ON' : 'OFF'}</span></div>
        <p class="muted small" style="margin:0 0 8px">When ON, Dispatch stops polling and background monitoring as soon as the app is not on screen (screen off or another app open). Turn OFF to keep background monitoring and alerts running while the app is in the background.</p>
        <div class="toggle-row">
          <div><b>Battery saver</b><small>Stop polling and background monitoring when the app is in the background</small></div>
          <label class="switch"><input type="checkbox" data-pref="battery_saver" ${state.prefs.battery_saver !== false ? 'checked' : ''} /><i></i></label>
        </div>
      </div>`;
    const lightOn = state.theme === 'light';
    const themeCard = `<div class="card theme-card">
        <div class="card-head"><h3>Appearance</h3><span class="chip ${lightOn ? 'upcoming' : 'completed'}">${lightOn ? 'Light' : 'Dark'}</span></div>
        <p class="muted small pref-card-desc">Choose the app theme. Light mode uses a bright background with dark text for daylight flying.</p>
        <div class="toggle-row">
          <div><b>Light mode</b><small>Switch between the dark cockpit theme and the light theme</small></div>
          <label class="switch"><input type="checkbox" id="theme-light-toggle" ${lightOn ? 'checked' : ''} /><i></i></label>
        </div>
      </div>`;
    const syncAtMs = Number(state.syncAt) || 0;
    const desktopOnline = !state.syncError && syncAtMs > 0 && (Date.now() - syncAtMs) < 30000;
    const desktopCard = `<div class="card desktop-conn-card">
        <div class="card-head"><h3>Desktop connection</h3><span class="conn-status ${desktopOnline ? 'on' : 'off'}"><i></i>${desktopOnline ? 'Connected' : 'Offline'}</span></div>
        <p class="muted small" style="margin:0 0 8px">${desktopOnline
          ? 'SWISS Dispatch on your PC is connected and sending live flight data to this phone.'
          : 'No live connection to SWISS Dispatch on your PC. Make sure the desktop app is open, signed in with this account and connected to the internet.'}</p>
        <div class="pair-mini"><span class="muted small">Desktop last update</span><span class="small mono">${esc(state.snap && state.snap.updated_at ? fmtZ(state.snap.updated_at) : 'N/A')}</span></div>
      </div>`;
    return `
      ${pageHead('SETTINGS', 'Settings', 'Appearance, app updates, battery, phone install, pairing and account')}
      ${themeCard}
      ${updateCard}
      ${batteryCard}
      ${installCard}
      ${desktopCard}
      <div class="card">
        <div class="card-head"><h3>Companion</h3><span class="chip completed">Paired</span></div>
        <div class="pair-mini"><span class="muted small">Pairing code</span><code>${esc(state.pair)}</code></div>
        <div class="pair-mini" style="margin-top:8px"><span class="muted small">Pilot account</span><span class="small">${esc((state.session.user && state.session.user.email) || '')}</span></div>
        <div class="actions-row">
          <button type="button" id="repair-btn" class="btn ghost small">Change pairing code</button>
          <button type="button" id="signout-btn" class="btn danger small">Sign out</button>
        </div>
      </div>
      <div class="muted small" style="text-align:center;padding:4px 8px">SWISS Dispatch ${esc(CFG.version || '')} · SWISS Virtual Operations</div>`;
  }

  // ---------- Web Push subscription ----------
  function urlBase64ToUint8Array(base64String) {
    const padding = '='.repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
    const raw = atob(base64);
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
    return out;
  }
  function pushKind() { return `mobile_push_${state.pair}_${deviceId()}`; }
  async function savePushSubscription(sub) {
    const kind = pushKind();
    const detail = {
      token: state.pair,
      subscription: sub.toJSON ? sub.toJSON() : sub,
      prefs: state.prefs,
      label: (navigator.userAgent || '').slice(0, 180),
      updated_at: new Date().toISOString(),
      user_id: ownUid(),
    };
    const existing = await rest(`flight_events?kind=eq.${encodeURIComponent(kind)}&select=id&limit=1`);
    if (Array.isArray(existing) && existing.length) {
      await rest(`flight_events?id=eq.${existing[0].id}`, { method: 'PATCH', body: { detail: JSON.stringify(detail), at_utc: new Date().toISOString() } });
    } else {
      await rest('flight_events', { method: 'POST', body: { kind, detail: JSON.stringify(detail), at_utc: new Date().toISOString() } });
    }
    state.pushSub = sub;
  }
  async function updatePrefsOnRelay() {
    if (!state.pushSub) return;
    try { await savePushSubscription(state.pushSub); } catch { /* retry on next poll */ }
  }
  async function enablePush({ silent = false } = {}) {
    if (isNativeApp()) {
      try { window.AndroidAlarm.requestPermissions?.(); } catch { /* ignore */ }
      syncNativeBridge();
      state.pushMessage = 'Android notification / alarm permissions requested. Allow them so alerts and TOD alarms work with the screen locked.';
      if (!silent) toast('Android alarm permissions requested', 'ok');
      setTimeout(() => { if (state.tab === 'alerts') render(); }, 1500);
      render();
      return;
    }
    if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
      state.pushMessage = 'Push notifications are not supported in this browser. On iPhone, install the app to your Home Screen first.';
      if (!silent) toast('Push not supported here', 'error');
      render();
      return;
    }
    const key = state.snap && state.snap.vapid_public_key;
    if (!key) {
      state.pushMessage = 'Waiting for the desktop app to publish its notification key. Make sure Dispatch is running.';
      if (!silent) toast('Desktop app not ready yet', 'error');
      render();
      return;
    }
    state.pushBusy = true;
    render();
    try {
      if (!silent) {
        const perm = await Notification.requestPermission();
        if (perm !== 'granted') {
          state.pushMessage = 'Notifications were not allowed. Enable them for this app in your phone/browser settings and try again.';
          state.pushBusy = false;
          render();
          return;
        }
      } else if (Notification.permission !== 'granted') {
        state.pushBusy = false;
        return;
      }
      const reg = await navigator.serviceWorker.register('./sw.js');
      await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlBase64ToUint8Array(key) });
      await savePushSubscription(sub);
      state.pushMessage = 'Notifications are enabled on this device. Test alerts and live flight notifications will arrive here.';
      if (!silent) toast('Phone notifications enabled', 'ok');
    } catch (e) {
      state.pushMessage = `Could not enable notifications: ${e.message || e}`;
      if (!silent) toast(state.pushMessage, 'error');
    } finally {
      state.pushBusy = false;
      render();
    }
  }
  async function syncPushRegistration() {
    if (isNativeApp()) return;
    if (!state.snap || !state.snap.vapid_public_key) return;
    if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) return;
    if (Notification.permission !== 'granted') return;
    const reg = await navigator.serviceWorker.register('./sw.js');
    const sub = await reg.pushManager.getSubscription();
    if (sub) {
      const known = state.pushSub && state.pushSub.endpoint === sub.endpoint;
      state.pushSub = sub;
      // Re-save the push subscription only when it is new/changed or every 6 hours (this
      // used to hit the Worker every 30 s while the app was open).
      if (!known || !state.pushSavedAt || Date.now() - state.pushSavedAt > 6 * 3600000) {
        await savePushSubscription(sub);
        state.pushSavedAt = Date.now();
        state.pushMessage = 'Notifications are enabled on this device.';
      }
    }
  }

  // ---------- Live map ----------
  const PLANE_PATH = 'M12 0.9c1.05 0 1.7 1.45 1.7 3.7v4.25l8.9 5.3v2.15l-8.9-2.65v5.15l2.65 1.9v1.8L12 21.45l-4.35 1.05v-1.8l2.65-1.9v-5.15L1.4 16.3v-2.15l8.9-5.3V4.6C10.3 2.35 10.95 0.9 12 0.9z';
  function curvePointAt(curve, frac) {
    if (!Array.isArray(curve) || curve.length < 2) return null;
    const f = Math.max(0, Math.min(1, Number(frac) || 0));
    const pos = f * (curve.length - 1);
    const i0 = Math.floor(pos);
    const i1 = Math.min(curve.length - 1, i0 + 1);
    const mix = pos - i0;
    const a = curve[i0], b = curve[i1];
    return [a[0] + (b[0] - a[0]) * mix, a[1] + (b[1] - a[1]) * mix];
  }
  function curveBearing(curve, frac) {
    if (!Array.isArray(curve) || curve.length < 2) return 0;
    const f = Math.max(0, Math.min(1, Number(frac) || 0));
    const a = curvePointAt(curve, Math.max(0, f - 0.002));
    const b = curvePointAt(curve, Math.min(1, f + 0.002));
    if (!a || !b || (a[0] === b[0] && a[1] === b[1])) return 0;
    const toRad = Math.PI / 180;
    const p1 = a[0] * toRad, p2 = b[0] * toRad;
    let dlon = b[1] - a[1];
    if (dlon > 180) dlon -= 360;
    if (dlon < -180) dlon += 360;
    const dl = dlon * toRad;
    const y = Math.sin(dl) * Math.cos(p2);
    const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
    return (Math.atan2(y, x) / toRad + 360) % 360;
  }
  // Altitude colour ramp for the flown trail (same as desktop: low red -> high purple).
  const MAP_ALT_STOPS = [
    [0, '#e60005'], [5000, '#f5a623'], [10000, '#f7e26b'], [18000, '#6fe08a'],
    [26000, '#4fb0ff'], [34000, '#7c6cff'], [42000, '#c26bff'],
  ];
  function mapHexRgb(hex) {
    const h = String(hex || '').replace('#', '');
    if (h.length !== 6) return [255, 255, 255];
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  }
  function mapAltColor(alt) {
    const a = Number(alt);
    if (!Number.isFinite(a)) return '#9aa5ad';
    if (a <= MAP_ALT_STOPS[0][0]) return MAP_ALT_STOPS[0][1];
    if (a >= MAP_ALT_STOPS[MAP_ALT_STOPS.length - 1][0]) return MAP_ALT_STOPS[MAP_ALT_STOPS.length - 1][1];
    for (let i = 1; i < MAP_ALT_STOPS.length; i += 1) {
      const [a0, c0] = MAP_ALT_STOPS[i - 1], [a1, c1] = MAP_ALT_STOPS[i];
      if (a <= a1) {
        const t = (a - a0) / (a1 - a0);
        const r0 = mapHexRgb(c0), r1 = mapHexRgb(c1);
        const mix = r0.map((v, idx) => Math.round(v + (r1[idx] - v) * t));
        return `rgb(${mix[0]},${mix[1]},${mix[2]})`;
      }
    }
    return MAP_ALT_STOPS[MAP_ALT_STOPS.length - 1][1];
  }
  function isFollowing(f) {
    return Boolean(f && state.followId != null && String(f.id) === String(state.followId));
  }
  function followPayload(f) {
    return {
      id: f.id,
      flight_number: f.flight_number || '',
      callsign: f.callsign || '',
      status: f.status || '',
      progress: f.progress || 0,
      origin: f.origin || {},
      dest: f.dest || {},
      etd_utc: f.etd_utc || '',
      eta_utc: f.eta_utc || '',
      updated_at: f.updated_at || '',
      track: f.track || {},
      forecast: f.forecast || {},
      aircraft: f.aircraft || {},
      gates: f.gates || {},
    };
  }
  async function postRelayCommand(command, flightId = null) {
    try {
      if (!state.session || !state.pair) return;
      const detail = {
        token: state.pair,
        command,
        flight_id: flightId,
        status: 'pending',
        at: new Date().toISOString(),
        user_id: ownUid(),
      };
      await rest('flight_events', {
        method: 'POST',
        headers: { Prefer: 'return=representation' },
        body: { kind: `mobile_cmd_${state.pair}`, detail: JSON.stringify(detail), at_utc: new Date().toISOString() },
      });
    } catch { /* follow sync is best effort */ }
  }
  function activateFollowLocal(f, { fromDesktop = false } = {}) {
    if (!f) return false;
    if (isNativeApp() && window.AndroidAlarm?.followFlight) {
      let ok = false;
      try { ok = window.AndroidAlarm.followFlight(JSON.stringify(followPayload(f))) !== false; } catch { ok = false; }
      if (!ok && !fromDesktop) {
        toast('Could not start follow notification', 'error');
        return false;
      }
    }
    state.followId = String(f.id);
    try { localStorage.setItem(LS.follow, state.followId); } catch { /* ignore */ }
    return true;
  }
  function setFollowFlight(f) {
    if (!f) return;
    if (!activateFollowLocal(f)) return;
    state.desktopFollow = false;
    state.pendingUnfollowId = null;
    state.snapFollowId = String(f.id);
    postRelayCommand('follow', f.id);
    toast(`Following ${f.callsign || f.flight_number} · live notifications on`, 'ok');
    if (state.tab === 'map') updateMobileMap(); else render();
  }
  function clearFollowFlight({ silent = false } = {}) {
    if (isNativeApp() && window.AndroidAlarm?.unfollowFlight) {
      try { window.AndroidAlarm.unfollowFlight(); } catch { /* ignore */ }
    }
    const had = state.followId != null;
    const activeDesktopFollow = state.desktopFollow || Boolean(state.snapFollowId);
    const prevSnap = state.snapFollowId;
    state.followId = null;
    state.snapFollowId = null;
    state.desktopFollow = false;
    try { localStorage.removeItem(LS.follow); } catch { /* ignore */ }
    if (activeDesktopFollow) {
      state.pendingUnfollowId = prevSnap;
      postRelayCommand('unfollow', null);
    }
    if (had && !silent) toast('Stopped following', 'ok');
    if (state.tab === 'map') updateMobileMap(); else render();
  }
  function syncDesktopFollow(snap) {
    const raw = snap && snap.follow_flight_id;
    const deskFollow = raw != null && raw !== '' ? String(raw) : null;
    if (deskFollow) {
      if (state.pendingUnfollowId && state.pendingUnfollowId === deskFollow) return;
      if (String(state.followId || '') !== deskFollow) {
        const f = (snap.flights || []).find((x) => String(x.id) === deskFollow);
        if (!f || f.status === 'completed' || f.status === 'cancelled') return;
        state.desktopFollow = true;
        state.snapFollowId = deskFollow;
        if (activateFollowLocal(f, { fromDesktop: true })) {
          toast(`Following ${f.callsign || f.flight_number} from desktop · live notifications on`, 'ok');
        }
      } else {
        state.desktopFollow = true;
        state.snapFollowId = deskFollow;
      }
      return;
    }
    if (state.pendingUnfollowId) state.pendingUnfollowId = null;
    if (state.desktopFollow) {
      state.desktopFollow = false;
      state.snapFollowId = null;
      clearFollowFlight({ silent: true });
    }
    state.snapFollowId = null;
  }
  function mapCurveFor(f) {
    if (Array.isArray(f.curve) && f.curve.length > 1) return f.curve.filter((p) => Array.isArray(p) && Number.isFinite(Number(p[0])) && Number.isFinite(Number(p[1]))).map((p) => [Number(p[0]), Number(p[1])]);
    const o = f.origin || {}, d = f.dest || {};
    if ([o.lat, o.lon, d.lat, d.lon].every((v) => Number.isFinite(Number(v)))) return [[Number(o.lat), Number(o.lon)], [Number(d.lat), Number(d.lon)]];
    return [];
  }
  function renderMapTabShell() {
    return `
      ${pageHead('LIVE TRACKING', 'Live <b>map</b>', 'Live flights only · live positions on real SimBrief OFP routes')}
      <div class="map-wrap">
        <div class="map-flight-chips" id="map-flight-chips"></div>
        <div class="map-shell">
          <div id="mobile-map" aria-label="Live flight map"></div>
          <div class="map-empty hidden" id="map-empty"><b>No live flights right now</b><span>Live map shows live flights only. Scheduled flights are in Schedule; flown flights are in Completed flights.</span></div>
          <div class="map-controls">
            <button type="button" class="map-ctl" data-map-zoom="in" aria-label="Zoom in">+</button>
            <button type="button" class="map-ctl" data-map-zoom="out" aria-label="Zoom out">−</button>
            <button type="button" class="map-ctl fit" data-map-zoom="fit" aria-label="Fit live flights">Fit</button>
          </div>
        </div>
        <div id="map-flight-card" class="map-card"></div>
        <div class="map-updated" id="map-updated"></div>
      </div>`;
  }
  function initMobileMap() {
    if (!window.L) {
      const el = $('#mobile-map');
      if (el) el.innerHTML = '<div class="map-empty"><b>Map library could not load</b><span>Check your connection and reopen the app.</span></div>';
      return;
    }
    const el = $('#mobile-map');
    if (!el) return;
    const map = L.map(el, {
      zoomControl: false,
      attributionControl: true,
      minZoom: 2,
      maxZoom: 18,
      maxBounds: [[-85, -180], [85, 180]],
      maxBoundsViscosity: 1.0,
      center: [48, 8],
      zoom: 4,
      zoomSnap: 0.25,
      wheelPxPerZoomLevel: 90,
      worldCopyJump: false,
    });
    map.attributionControl.setPrefix(false);
    map.createPane('mapLabels');
    map.getPane('mapLabels').style.zIndex = 250;
    map.getPane('mapLabels').style.pointerEvents = 'none';
    L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}', {
      maxZoom: 18,
      maxNativeZoom: 16,
      attribution: 'Tiles &copy; Esri &mdash; Esri, DeLorme, NAVTEQ',
    }).addTo(map);
    L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}', {
      maxZoom: 18,
      maxNativeZoom: 16,
      pane: 'mapLabels',
    }).addTo(map);
    state.map = map;
    state.mapRoutes = L.layerGroup().addTo(map);
    state.mapMarkers = L.layerGroup().addTo(map);
    state.mapMarkerCache = new Map();
    state.mapFitKey = '';
    $('#map-flight-chips')?.addEventListener('click', (ev) => {
      const btn = ev.target.closest('[data-map-select]');
      if (!btn) return;
      state.mapSelId = btn.dataset.mapSelect;
      updateMobileMap();
    });
    $('#map-flight-card')?.addEventListener('click', (ev) => {
      const btn = ev.target.closest('[data-pick-flight]');
      if (!btn) return;
      openFlightDetail(btn.dataset.pickFlight);
    });
    // Collapsible sections and Follow/Unfollow actions on the dynamic map card.
    el.closest('.map-wrap')?.addEventListener('click', (ev) => {
      const dropBtn = ev.target.closest('[data-fr-toggle]');
      if (dropBtn) {
        const drop = dropBtn.closest('[data-fr-drop]');
        const key = dropBtn.dataset.frToggle;
        const isOpen = !(drop && drop.classList.contains('open'));
        if (state.mapDropOpen) state.mapDropOpen[key] = isOpen;
        if (drop) drop.classList.toggle('open', isOpen);
        dropBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
        const body = drop?.querySelector('.fr-drop-body');
        if (body) body.hidden = !isOpen;
        return;
      }
      const fbtn = ev.target.closest('[data-follow-flight]');
      if (fbtn) {
        const f = allFlights().find((x) => String(x.id) === String(fbtn.dataset.followFlight));
        if (f) setFollowFlight(f);
        return;
      }
      if (ev.target.closest('[data-unfollow-flight]')) {
        clearFollowFlight();
      }
    });
    $$('[data-map-zoom]', el.closest('.map-shell') || document).forEach((btn) => {
      btn.addEventListener('click', () => {
        if (!state.map) return;
        const action = btn.dataset.mapZoom;
        if (action === 'in') state.map.zoomIn();
        else if (action === 'out') state.map.zoomOut();
        else fitMobileMap();
      });
    });
    setTimeout(() => {
      if (!state.map) return;
      try { map.invalidateSize(); } catch { /* ignore */ }
      updateMobileMap(true);
    }, 80);
  }
  function destroyMobileMap() {
    if (state.map) {
      try { state.map.remove(); } catch { /* ignore */ }
    }
    state.map = null;
    state.mapRoutes = null;
    state.mapMarkers = null;
    state.mapMarkerCache = new Map();
    state.mapFitKey = '';
  }
  function fitMobileMap() {
    if (!state.map) return;
    const active = allFlights().filter((f) => f.status === 'live');
    const pts = [];
    for (const f of active) mapCurveFor(f).forEach((p) => pts.push(p));
    if (!pts.length) { state.map.setView([25, 6], 2, { animate: false }); return; }
    const bounds = L.latLngBounds(pts);
    if (bounds.getNorth() - bounds.getSouth() < 0.25 && bounds.getEast() - bounds.getWest() < 0.25) {
      state.map.setView(pts[0], 6, { animate: false });
    } else {
      state.map.fitBounds(bounds.pad(0.12), { maxZoom: 7, animate: false });
    }
  }
  function mapHm(iso, tz) {
    if (!iso) return '--';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '--';
    try {
      return new Intl.DateTimeFormat('en-GB', { timeZone: tz || 'UTC', hour: '2-digit', minute: '2-digit', hour12: false }).format(d);
    } catch { return fmtZ(iso).replace('Z', ''); }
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
  function mapPhotoHtml(ac) {
    const src = safeAircraftPhotoUrl(ac && (ac.photo_url || ac.photo_thumb_url));
    if (!src) return '';
    const credit = String((ac && ac.photo_credit) || '').trim();
    const page = safeHttpUrl(ac && ac.photo_page_url);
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
  function frPlaneSvg() {
    return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12c-.8-1.1-2.4-1.1-3.4-1.1h-4.2L9.2 3.4C9 3.1 8.6 3 8.2 3H7c-.3 0-.5.3-.4.6l3 7.3H5.4L4.1 8.9c-.11-.15-.3-.2-.5-.2h-.7c-.2 0-.4.2-.3.4l.8 2.9-.8 2.9c-.1.2.1.4.3.4h.7c.2 0 .39-.05.5-.2l1.3-2h4.2l-3 7.3c-.1.3.1.6.4.6h1.2c.4 0 .8-.1 1-.4l5.2-7.5h4.2c1 0 2.6 0 3.4-1.1z"/></svg>';
  }
  function flightDataHtml(f) {
    const pos = (f.track && f.track.position) || {};
    const alt = Number(pos.alt_ft);
    const gs = Number(pos.gs_kt);
    const xpdr = pos.xpdr != null && String(pos.xpdr).trim() !== '' ? String(pos.xpdr).trim() : 'N/A';
    const altTxt = Number.isFinite(alt) && pos.alt_ft != null ? `${Math.round(alt).toLocaleString('en-US')} ft` : 'N/A';
    const gsTxt = Number.isFinite(gs) && pos.gs_kt != null ? `${Math.round(gs)} kt` : 'N/A';
    return `<div class="fr-stats">
      <div><span>ALT</span><b>${esc(altTxt)}</b></div>
      <div><span>GS</span><b>${esc(gsTxt)}</b></div>
      <div><span>SQUAWK</span><b>${esc(xpdr)}</b></div>
    </div>`;
  }
  function frDropHtml(key, title, bodyHtml, open) {
    const isOpen = open !== false;
    return `<div class="fr-more fr-drop${isOpen ? ' open' : ''}" data-fr-drop="${esc(key)}">
      <button type="button" class="fr-more-head" data-fr-toggle="${esc(key)}" aria-expanded="${isOpen ? 'true' : 'false'}">
        <span class="fr-more-ico">${frPlaneSvg()}</span><span>${esc(title)}</span><span class="fr-drop-chev">⌄</span>
      </button>
      <div class="fr-more-body fr-drop-body"${isOpen ? '' : ' hidden'}>${bodyHtml}</div>
    </div>`;
  }
  function mapMoreInfoHtml(f) {
    const ac = f.aircraft || {};
    const flightNo = f.flight_number || f.callsign || '';
    const typeName = ac.type_name || ac.model || ac.type_icao || 'N/A';
    const typeSub = [ac.manufacturer, ac.type_icao].filter(Boolean).join(' · ');
    const reg = ac.reg || '';
    const msn = ac.msn || ac.line_number || '';
    const age = mapAgeLabel(ac.built || ac.first_flight || '');
    const category = ac.category_label || ac.aircraft_type || ac.category || '';
    const pilot = (f.pilot && f.pilot.name) || '';
    const track = f.track || {};
    const landed = Boolean(f.status === 'completed' || track.on_utc || track.in_utc);
    const fpm = f.landing_fpm != null && Number.isFinite(Number(f.landing_fpm)) ? Number(f.landing_fpm) : null;
    const landG = f.landing_g != null && Number.isFinite(Number(f.landing_g)) ? Number(f.landing_g) : null;
    const landGTxt = landG != null ? `${landG.toFixed(2)} G` : 'N/A';
    const body = `
      <div class="fr-more-wide"><span>AIRCRAFT TYPE</span><b>${esc(typeName)}</b>${typeSub ? `<small>${esc(typeSub)}</small>` : ''}</div>
      ${landed ? `<div class="fr-more-wide"><span>LANDING RATE</span><b>${fpm != null ? `${esc(String(Math.round(fpm)))} fpm` : 'N/A'}</b></div>` : ''}
      ${landed ? `<div class="fr-more-wide"><span>LANDING G</span><b>${esc(landGTxt)}</b></div>` : ''}
      <div class="fr-more-grid">
        <div><span>REGISTRATION</span><b class="mono">${esc(reg || 'N/A')}</b></div>
        <div><span>PILOT</span><b>${esc(pilot || 'N/A')}</b></div>
        <div><span>SERIAL NUMBER (MSN)</span><b class="mono">${esc(msn || 'N/A')}</b></div>
        <div><span>AGE</span><b>${esc(age)}</b></div>
      </div>
      <div class="fr-more-wide"><span>AIRCRAFT CATEGORY</span><b>${esc(category || 'N/A')}</b></div>
      ${f.route ? `<div class="fr-more-wide"><span>ROUTE</span><b class="mono" style="white-space:normal">${esc(f.route)}</b></div>` : ''}`;
    return frDropHtml('more', `More ${flightNo} information`, body, state.mapDropOpen?.more === true);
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

function mapCardHtml(f) {
    const fc = f.forecast || {};
    const timing = f.timing || {};
    const timingCode = String(timing.code || 'on_time');
    const timeColor = timingColor(timingCode);
    const progress = Math.max(0, Math.min(100, Number(f.progress || 0) * 100));
    const totalNm = fcNum(fc.totalNm);
    const remainingNm = Number.isFinite(fcNum(fc.remainingNm))
      ? Math.max(0, fcNum(fc.remainingNm))
      : (Number.isFinite(totalNm) ? totalNm * (1 - progress / 100) : NaN);
    let remMin = fcNum(fc.eteMin);
    if (!Number.isFinite(remMin)) {
      const eta = fcNum(fc.etaMs);
      if (Number.isFinite(eta)) remMin = Math.max(0, (eta - Date.now()) / 60000);
    }
    const timingHtml = timing.label ? `<span class="chip ${esc(timingCode)}">${esc(timingLabel(timing))}</span>` : '';
    const following = isFollowing(f);
    const followBtn = following
      ? '<button type="button" class="btn primary small" data-unfollow-flight="1">Following ✓ · Stop</button>'
      : `<button type="button" class="btn primary small" data-follow-flight="${esc(f.id)}">Follow flight</button>`;
    const ac = f.aircraft || {};
    const track = f.track || {};
    const orig = f.origin || {};
    const dest = f.dest || {};
    const depIso = f.filed_etd_utc || f.etd_utc || '';
    const schedArrIso = mapScheduledArrivalIso(f);
    const actualDepIso = track.out_utc || track.off_utc || '';
    const estIso = Number.isFinite(fcNum(fc.etaMs)) ? new Date(fcNum(fc.etaMs)).toISOString() : (f.eta_utc || '');
    const elapsedDep = actualDepIso && Number.isFinite(Date.parse(actualDepIso))
      ? `${fmtDuration(Math.max(0, Date.now() - Date.parse(actualDepIso)), { short: true })} ago` : '';
    const airline = (f.airline && (f.airline.name || f.airline.icao)) || '';
    const origCity = String(orig.city || orig.name || '').toUpperCase();
    const destCity = String(dest.city || dest.name || '').toUpperCase();
    const actualDep = mapHm(actualDepIso, orig.tz);
    const estArr = mapHm(estIso, dest.tz);
    const depSchedOld = Boolean(actualDepIso) && timesDiffer(depIso, actualDepIso);
    const arrSchedOld = Boolean(estIso) && timesDiffer(schedArrIso, estIso);
    const gates = f.gates || {};
    const depGate = String(gates.departure || '').trim();
    const arrGate = String(gates.arrival || '').trim();
    return `<div class="fr-top">
        <div class="fr-top-left">
          <b class="fr-flight mono">${flightNoHtml(f.flight_number || '')}</b>
          ${f.callsign ? `<span class="fr-callsign mono">${esc(f.callsign)}</span>` : ''}
        </div>
        <div class="chip-row">${statusTimingPill(f)}${following ? '<span class="chip following">FOLLOWING</span>' : ''}</div>
      </div>
      ${airline ? `<div class="fr-sub"><span>${esc(airline)}</span></div>` : ''}
      ${mapPhotoHtml(ac)}
      <div class="fr-route">
        <div class="fr-ap">
          <div class="fr-ap-code"><b>${esc(iata(orig))}</b>${depGate ? `<span class="fr-gate">${esc(depGate)}</span>` : ''}</div>
          <span>${esc(origCity)}</span><small>${esc(mapTzOffset(orig.tz, depIso))}</small>
        </div>
        <div class="fr-ap-plane">${frPlaneSvg()}</div>
        <div class="fr-ap right">
          <div class="fr-ap-code">${arrGate ? `<span class="fr-gate">${esc(arrGate)}</span>` : ''}<b>${esc(iata(dest))}</b></div>
          <span>${esc(destCity)}</span><small>${esc(mapTzOffset(dest.tz, schedArrIso))}</small>
        </div>
      </div>
      <div class="fr-times">
        <div><span>Scheduled</span><b${depSchedOld ? ' class="old-time"' : ''} style="color:${timeColor}">${esc(mapHm(depIso, orig.tz))}</b><small>${esc(iata(orig))} LT · ${esc(fmtZ(depIso))}</small></div>
        <div class="right"><span>Scheduled</span><b${arrSchedOld ? ' class="old-time"' : ''} style="color:${timeColor}">${esc(mapHm(schedArrIso, dest.tz))}</b><small>${esc(iata(dest))} LT · ${esc(fmtZ(schedArrIso))}</small></div>
        <div><span>Actual</span><b style="color:${timeColor}">${esc(actualDep)}</b><small>${esc(iata(orig))} LT</small></div>
        <div class="right"><span>Estimated</span><b style="color:${timeColor}">${esc(estArr)}</b><small>${esc(iata(dest))} LT</small></div>
      </div>
      <div class="fr-progress-wrap">
        <div class="fr-progress-track"><span style="width:${progress.toFixed(1)}%;background:#e60005"></span><i style="left:${progress.toFixed(1)}%">${frPlaneSvg()}</i></div>
        <div class="fr-progress-meta">
          <span>${Number.isFinite(totalNm) ? `${Math.round(totalNm).toLocaleString('en-US')} NM total` : ''}${elapsedDep ? ` · ${esc(elapsedDep)}` : ''}</span>
          <span>${Number.isFinite(remainingNm) ? `${Math.round(remainingNm).toLocaleString('en-US')} NM remaining` : ''}${Number.isFinite(remMin) ? ` · in ${esc(fmtDuration(remMin * 60000, { short: true }))}` : ''}</span>
        </div>
      </div>
      ${frDropHtml('data', 'Flight data', flightDataHtml(f), state.mapDropOpen?.data !== false)}
      ${frDropHtml('graph', 'Speed & alt graph', frGraphSvg(f.track_series, f.origin?.tz), state.mapDropOpen?.graph === true)}
      ${mapMoreInfoHtml(f)}
      <div class="actions-row">${followBtn}<button type="button" class="btn ghost small" data-pick-flight="${esc(f.id)}">Open flight details</button></div>`;
  }
  function updateMobileMap(forceFit = false) {
    if (!state.map || !state.mapRoutes || !state.mapMarkers) return;
    const active = allFlights().filter((f) => f.status === 'live');
    if (!active.some((f) => String(f.id) === String(state.mapSelId))) state.mapSelId = active[0] ? active[0].id : null;
    const selected = active.find((f) => String(f.id) === String(state.mapSelId)) || null;
    const chips = $('#map-flight-chips');
    if (chips) {
      chips.style.display = active.length ? 'flex' : 'none';
      chips.innerHTML = active.map((f) => `<button type="button" class="map-chip${selected && String(f.id) === String(selected.id) ? ' active' : ''}" data-map-select="${esc(f.id)}"><b>${flightNoHtml(f.flight_number)}</b>${esc(iata(f.origin))} → ${esc(iata(f.dest))}</button>`).join('');
    }
    $('#map-empty')?.classList.toggle('hidden', active.length > 0);
    state.mapRoutes.clearLayers();
    if (!state.mapPos) state.mapPos = {};
    if (!state.mapMarkerCache) state.mapMarkerCache = new Map();
    const alive = new Set(active.map((f) => String(f.id)));
    for (const k of Object.keys(state.mapPos)) {
      if (!alive.has(k)) delete state.mapPos[k];
    }
    // Reuse the existing plane marker for each flight so each poll moves the same icon
    // instead of clearing the marker layer (which made the plane vanish/reappear).
    for (const [id, marker] of Array.from(state.mapMarkerCache.entries())) {
      if (alive.has(id)) continue;
      try { state.mapMarkers.removeLayer(marker); } catch { /* ignore */ }
      state.mapMarkerCache.delete(id);
    }
    for (const f of active) {
      const curve = mapCurveFor(f);
      const isSel = selected && String(f.id) === String(selected.id);
      // The route line is only the planned SimBrief OFP route. The selected flight's
      // own route is shown clearly; other live routes stay hidden to avoid confusion.
      if (curve.length >= 2 && (!selected || isSel)) {
        L.polyline(curve, {
          color: '#ffffff',
          weight: isSel ? 2.2 : 1.5,
          opacity: isSel ? 0.95 : 0.78,
          lineCap: 'round',
          lineJoin: 'round',
          interactive: false,
        }).addTo(state.mapRoutes);
      }
      // Altitude-coloured actual flown path (same ramp as the desktop map).
      const trailPts = (Array.isArray(f.trail) ? f.trail : [])
        .filter((p) => p && Number.isFinite(Number(p.lat)) && Number.isFinite(Number(p.lon)));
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
            color: mapAltColor(alt),
            weight: isSel ? 3.4 : 2.4,
            opacity: 0.95,
            lineCap: 'round',
            lineJoin: 'round',
            interactive: false,
          }).addTo(state.mapRoutes);
        }
      }
      for (const ap of [f.origin, f.dest]) {
        const lat = Number(ap && ap.lat), lon = Number(ap && ap.lon);
        if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
        L.circleMarker([lat, lon], { radius: 5, stroke: false, fill: true, fillColor: '#8b9299', fillOpacity: 0.95, interactive: false }).addTo(state.mapRoutes);
        L.circleMarker([lat, lon], { radius: 2, stroke: false, fill: true, fillColor: '#e60005', fillOpacity: 1, interactive: false }).addTo(state.mapRoutes);
      }
      const frac = Math.max(0, Math.min(1, Number(f.progress) || 0));
      const trackPos = (f.track && f.track.position) || {};
      const pLat = Number(trackPos.lat), pLon = Number(trackPos.lon);
      const hasActual = Number.isFinite(pLat) && Number.isFinite(pLon);
      const fKey = String(f.id);
      const prevPos = state.mapPos[fKey];
      let pos = null;
      let heading = 0;
      if (hasActual) {
        pos = [pLat, pLon];
        const hdg = Number(trackPos.hdg);
        heading = Number.isFinite(hdg) ? hdg : (prevPos && Number.isFinite(Number(prevPos.hdg)) ? Number(prevPos.hdg) : 0);
        state.mapPos[fKey] = { lat: pLat, lon: pLon, hdg: heading };
      } else if (prevPos && Number.isFinite(Number(prevPos.lat)) && Number.isFinite(Number(prevPos.lon))) {
        // No tracker fix on this poll: keep the last real tracker position/heading.
        pos = [Number(prevPos.lat), Number(prevPos.lon)];
        heading = Number.isFinite(Number(prevPos.hdg)) ? Number(prevPos.hdg) : 0;
      } else if (trailPts.length) {
        // Position temporarily missing (e.g. parked on stand): keep the plane at the
        // last known point of its flown trail instead of teleporting back to the origin.
        const lastTrail = trailPts[trailPts.length - 1];
        const tLat = Number(lastTrail.lat), tLon = Number(lastTrail.lon);
        if (Number.isFinite(tLat) && Number.isFinite(tLon)) {
          pos = [tLat, tLon];
          heading = Number.isFinite(Number(trackPos.hdg)) ? Number(trackPos.hdg) : 0;
          state.mapPos[fKey] = { lat: tLat, lon: tLon, hdg: heading };
        }
      } else if (curve.length >= 2) {
        // No tracker fix or trail yet: park at origin (planned position only).
        pos = curve[0];
        heading = Number.isFinite(Number(trackPos.hdg)) ? Number(trackPos.hdg) : 0;
      }
      if (!pos) continue;
      const size = isSel ? 30 : 23;
      const makeIcon = (hdg) => L.divIcon({
        className: 'lx-map-icon',
        html: `<div class="lx-plane${isSel ? ' selected' : ''}"><svg viewBox="0 0 24 24" style="transform:rotate(${Number(hdg).toFixed(1)}deg)"><path class="lx-body" d="${PLANE_PATH}"/><path class="lx-tail" d="M8.85 20.05 12 18.9l3.15 1.15 1.35 1.75-4.5-.75-4.5.75z"/></svg></div>`,
        iconSize: [size, size],
        iconAnchor: [size / 2, size / 2],
      });
      const iconKey = `${size}:${isSel ? 1 : 0}`;
      let marker = state.mapMarkerCache.get(fKey);
      if (!marker) {
        marker = L.marker(pos, { icon: makeIcon(heading), zIndexOffset: isSel ? 1000 : 500, keyboard: false }).addTo(state.mapMarkers);
        marker._iconKey = iconKey;
        marker._flightId = f.id;
        marker.on('click', () => {
          state.mapSelId = marker._flightId;
          updateMobileMap();
        });
        state.mapMarkerCache.set(fKey, marker);
      } else {
        marker._flightId = f.id;
        marker.setLatLng(pos);
        marker.setZIndexOffset(isSel ? 1000 : 500);
        if (marker._iconKey !== iconKey) {
          marker.setIcon(makeIcon(heading));
          marker._iconKey = iconKey;
        } else {
          const svg = marker.getElement()?.querySelector('.lx-plane svg');
          if (svg) svg.style.transform = `rotate(${Number(heading).toFixed(1)}deg)`;
        }
      }
    }
    const fitKey = active.map((f) => f.id).join(',');
    if (forceFit || fitKey !== state.mapFitKey) {
      state.mapFitKey = fitKey;
      if (active.length) setTimeout(() => { if (state.map) fitMobileMap(); }, 90);
      else if (state.map) state.map.setView([25, 6], 2, { animate: false });
    }
    const card = $('#map-flight-card');
    if (card) {
      card.innerHTML = selected
        ? mapCardHtml(selected)
        : '<div class="map-sub" style="margin:0">No live flights to show right now. When a flight goes live, its live position and route appear on the map automatically.</div>';
      animateProgressBars();
    }
    const updated = $('#map-updated');
    if (updated) {
      const count = `${active.length} live flight${active.length === 1 ? '' : 's'}`;
      updated.innerHTML = `${esc(count)} · updated ${esc(state.snap && state.snap.updated_at ? fmtZ(state.snap.updated_at) : 'N/A')} · <span class="map-legend-line"><i></i>SimBrief route</span>`;
    }
  }

  // ---------- Phone -> desktop commands ----------
  async function sendCommand(command, flightId = null) {
    if (state.cmdBusy) return;
    state.cmdBusy = true;
    state.cmdStatus = command === 'test_push' ? 'Sending test notification…' : 'Sending command to the desktop…';
    render();
    try {
      const detail = {
        token: state.pair,
        command,
        flight_id: flightId,
        status: 'pending',
        at: new Date().toISOString(),
        user_id: ownUid(),
      };
      const created = await rest('flight_events', {
        method: 'POST',
        headers: { Prefer: 'return=representation' },
        body: { kind: `mobile_cmd_${state.pair}`, detail: JSON.stringify(detail), at_utc: new Date().toISOString() },
      });
      const row = Array.isArray(created) ? created[0] : created;
      if (!row || row.id == null) throw new Error('Command was not accepted by the relay');
      let result = null;
      for (let i = 0; i < 14; i += 1) {
        await sleep(1200);
        const rows = await rest(`flight_events?id=eq.${row.id}&select=id,detail`);
        if (!Array.isArray(rows) || !rows.length) continue;
        let d = {};
        try { d = JSON.parse(rows[0].detail || '{}'); } catch { d = {}; }
        if (d.status === 'done' || d.status === 'error') { result = d; break; }
      }
      if (result) {
        state.cmdStatus = result.result || (result.status === 'done' ? 'Command completed' : 'Command failed');
        if (result.status === 'done' && (command === 'pause' || command === 'resume')) {
          state.simPaused = command === 'pause';
          try { localStorage.setItem('lx_mobile_sim_paused_v1', state.simPaused ? '1' : '0'); } catch { /* ignore */ }
          updateChrome();
        }
        toast(state.cmdStatus, result.status === 'done' ? 'ok' : 'error');
      } else {
        state.cmdStatus = 'Command sent, waiting for the desktop app.';
        toast(state.cmdStatus);
      }
    } catch (e) {
      state.cmdStatus = `Command failed: ${e.message || e}`;
      toast(state.cmdStatus, 'error');
    } finally {
      state.cmdBusy = false;
      render();
    }
  }

  // ---------- Events ----------
  function bindViewEvents(view) {
    $$('[data-open-news-tab]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        state.tab = 'news';
        state.newsArticleUrl = null;
        render();
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });
    });
    $$('[data-home-news]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        const items = (state.snap && Array.isArray(state.snap.news)) ? state.snap.news : [];
        const item = items[Number(btn.dataset.homeNews)];
        state.tab = 'news';
        state.newsArticleUrl = item ? safeHttpUrl(item.link) : null;
        render();
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });
    });
    $$('[data-news-airline]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        state.newsAirline = btn.dataset.newsAirline;
        state.newsArticleUrl = null;
        render();
      });
    });
    $$('[data-open-news]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        const items = (state.snap && Array.isArray(state.snap.news)) ? state.snap.news : [];
        const item = items[Number(btn.dataset.openNews)];
        state.newsArticleUrl = item ? safeHttpUrl(item.link) : null;
        render();
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });
    });
    $$('[data-news-back]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        state.newsArticleUrl = null;
        render();
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });
    });
    $$('[data-pick-flight]', view).forEach((btn) => {
      btn.addEventListener('click', () => openFlightDetail(btn.dataset.pickFlight));
    });
    $$('[data-detail-back]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        state.detailId = null;
        state.tab = state.detailFrom || 'schedule';
        render();
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });
    });
    $$('[data-sched-view]', view).forEach((btn) => {
      btn.addEventListener('click', () => { state.scheduleView = btn.dataset.schedView; render(); });
    });
    $$('[data-hero-schedule]', view).forEach((btn) => {
      btn.addEventListener('click', () => { state.tab = 'schedule'; state.scheduleView = 'scheduled'; render(); });
    });
    $$('[data-hero-completed]', view).forEach((btn) => {
      btn.addEventListener('click', () => { state.tab = 'schedule'; state.scheduleView = 'completed'; render(); });
    });
    $('#install-app', view)?.addEventListener('click', async () => {
      if (!state.installPrompt) return;
      try {
        state.installPrompt.prompt();
        await state.installPrompt.userChoice;
      } catch { /* ignore */ }
      state.installPrompt = null;
      render();
    });
    $$('[data-cmd]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        const f = state.tab === 'detail' ? findFlightAny(state.detailId) : pickLiveFlight();
        sendCommand(btn.dataset.cmd, f ? f.id : null);
      });
    });
    const search = $('#flight-search', view);
    if (search) {
      search.addEventListener('input', () => {
        state.query = search.value || '';
        const pos = search.selectionStart;
        render();
        const again = $('#flight-search');
        if (again) { again.focus(); try { again.setSelectionRange(pos, pos); } catch { /* ignore */ } }
      });
    }
    $$('[data-ffilter]', view).forEach((btn) => {
      btn.addEventListener('click', () => { state.flightFilter = btn.dataset.ffilter; render(); });
    });
    $$('[data-time-mode]', view).forEach((btn) => {
      btn.addEventListener('click', () => { if (state.timeMode !== btn.dataset.timeMode) setMobileTimeMode(btn.dataset.timeMode); });
    });
    $('#enable-push', view)?.addEventListener('click', () => enablePush({ silent: false }));
    $('#theme-light-toggle', view)?.addEventListener('change', (ev) => setTheme(Boolean(ev.target.checked)));
    $$('[data-alerts-page]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        const target = btn.dataset.alertsPage === 'alarm' ? 'alarm' : 'notifications';
        if (state.alertsPage === target) return;
        state.alertsPage = target;
        render();
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });
    });
    $('#customize-sounds', view)?.addEventListener('click', () => { try { window.AndroidAlarm.openNotificationSettings?.(); } catch { /* ignore */ } });
    $('#choose-alarm-sound', view)?.addEventListener('click', () => { try { window.AndroidAlarm.pickSound?.('alarm_sound_uri'); } catch { /* ignore */ } });
    $('#test-tod-alarm', view)?.addEventListener('click', () => { try { window.AndroidAlarm.testAlarm?.(); } catch { /* ignore */ } });
    $$('[data-alarm-choice]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.alarmChoice;
        const raw = btn.dataset.value;
        if (!key || raw == null) return;
        const num = Number(raw);
        state.prefs[key] = Number.isFinite(num) && ['snooze_min', 'snooze_max'].includes(key) ? num : raw;
        savePrefs();
        state.nativePrefsSig = JSON.stringify(state.prefs);
        try { window.AndroidAlarm?.setPrefs?.(state.nativePrefsSig); } catch { /* ignore */ }
        updatePrefsOnRelay().catch(() => {});
        render();
      });
    });
    $('#android-update-action', view)?.addEventListener('click', () => {
      try {
        const st = androidUpdateStatus();
        if (st.ready) {
          window.AndroidAlarm.installUpdate?.();
        } else {
          window.AndroidAlarm.checkUpdate?.();
          toast('Checking for app update...', 'ok');
        }
        setTimeout(() => { if (state.tab === 'settings' || state.tab === 'alerts') render(); }, 1200);
        setTimeout(() => { if (state.tab === 'settings' || state.tab === 'alerts') render(); }, 4000);
        setTimeout(() => { if (state.tab === 'settings' || state.tab === 'alerts') render(); }, 9000);
      } catch { /* ignore */ }
    });
    $$('[data-puzzle-kind]', view).forEach((btn) => {
      btn.addEventListener('click', () => {
        const kind = btn.dataset.puzzleKind === 'math' ? 'math' : 'word';
        state.prefs.puzzle_kind = kind;
        savePrefs();
        state.nativePrefsSig = JSON.stringify(state.prefs);
        try { window.AndroidAlarm?.setPrefs?.(state.nativePrefsSig); } catch { /* ignore */ }
        updatePrefsOnRelay().catch(() => {});
        render();
      });
    });
    $$('[data-pref]', view).forEach((input) => {
      input.addEventListener('change', () => {
        state.prefs[input.dataset.pref] = input.checked;
        savePrefs();
        state.nativePrefsSig = JSON.stringify(state.prefs);
        try { window.AndroidAlarm?.setPrefs?.(state.nativePrefsSig); } catch { /* ignore */ }
        if (input.dataset.pref === 'tod' && !input.checked) {
          stopAlarm();
          try { window.AndroidAlarm?.cancelTodAlarms?.(); } catch { /* ignore */ }
        }
        updatePrefsOnRelay().catch(() => {});
        if (input.dataset.pref === 'auto_update' && input.checked) {
          try { window.AndroidAlarm?.checkUpdate?.(); } catch { /* ignore */ }
          setTimeout(() => { if (state.tab === 'settings') render(); }, 1800);
          setTimeout(() => { if (state.tab === 'settings') render(); }, 6000);
        }
        render();
      });
    });
    $$('[data-pref-opt]', view).forEach((select) => {
      select.addEventListener('change', () => {
        const group = PREF_OPTIONS[select.dataset.prefOpt];
        if (!group) return;
        state.prefs[group.key] = Number(select.value);
        savePrefs();
        state.nativePrefsSig = JSON.stringify(state.prefs);
        try { window.AndroidAlarm?.setPrefs?.(state.nativePrefsSig); } catch { /* ignore */ }
        updatePrefsOnRelay().catch(() => {});
        render();
      });
    });
    $$('[data-preflight-slot]', view).forEach((select) => {
      select.addEventListener('change', () => {
        const picked = $$('[data-preflight-slot]', view).map((el) => Number(el.value));
        state.prefs.preflight_times = normalizePreflightTimes(picked);
        savePrefs();
        state.nativePrefsSig = JSON.stringify(state.prefs);
        try { window.AndroidAlarm?.setPrefs?.(state.nativePrefsSig); } catch { /* ignore */ }
        updatePrefsOnRelay().catch(() => {});
        render();
      });
    });
    $('#repair-btn', view)?.addEventListener('click', () => {
      state.pair = '';
      state.snap = null;
      state.selectedId = null;
      state.firstStateLoaded = false;
      try { localStorage.removeItem(LS.pair); } catch { /* ignore */ }
      stopPolling();
      showScreen('pair');
    });
    $('#signout-btn', view)?.addEventListener('click', signOut);
  }

  function signOut() {
    if (!window.confirm('Sign out of the mobile companion on this phone?')) return;
    stopPolling();
    clearSession();
    showScreen('auth');
  }

  function extractPairToken(raw) {
    const text = String(raw || '').trim();
    if (!text) return '';
    try {
      const url = new URL(text);
      const m = String(url.hash || '').match(/pair=([^&]+)/);
      if (m) { try { return decodeURIComponent(m[1]); } catch { return m[1]; } }
    } catch { /* not a URL */ }
    const m = text.match(/pair=([^&]+)/);
    if (m) { try { return decodeURIComponent(m[1]); } catch { return m[1]; } }
    if (/^[A-Za-z0-9_-]{6,80}$/.test(text)) return text;
    return '';
  }

  function stopPairScanner() {
    if (state.pairScanRaf) {
      try { cancelAnimationFrame(state.pairScanRaf); } catch { /* ignore */ }
    }
    state.pairScanRaf = 0;
    const stream = state.pairScanStream;
    state.pairScanStream = null;
    if (stream) {
      try { stream.getTracks().forEach((tr) => tr.stop()); } catch { /* ignore */ }
    }
    const video = $('#pair-scan-video');
    if (video) {
      try { video.pause(); } catch { /* ignore */ }
      video.srcObject = null;
      video.classList.add('hidden');
    }
    const btn = $('#pair-scan-btn');
    if (btn) btn.textContent = 'Open camera & scan QR code';
  }

  async function startPairScanner() {
    const btn = $('#pair-scan-btn');
    const video = $('#pair-scan-video');
    const status = $('#pair-scan-status');
    const setStatus = (text) => { if (status) status.textContent = text || ''; };
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setStatus('Camera is not available in this browser. Enter the pairing code manually below.');
      return;
    }
    if (typeof window.jsQR !== 'function') {
      setStatus('QR scanner failed to load. Check your connection and try again, or enter the code manually.');
      return;
    }
    try {
      setStatus('Opening camera...');
      if (btn) btn.disabled = true;
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
      state.pairScanStream = stream;
      video.srcObject = stream;
      video.classList.remove('hidden');
      try { await video.play(); } catch { /* autoplay may still start */ }
      if (btn) { btn.disabled = false; btn.textContent = 'Close camera'; }
      setStatus('Point the camera at the QR code shown in SWISS Dispatch on your PC.');
      const canvas = document.createElement('canvas');
      const ctx = canvas.getContext('2d', { willReadFrequently: true });
      const tick = () => {
        if (!state.pairScanStream) return;
        const now = performance.now();
        if (now - state.pairScanLast > 180 && video.readyState >= 2 && video.videoWidth) {
          state.pairScanLast = now;
          try {
            const w = Math.min(480, video.videoWidth);
            const scale = w / video.videoWidth;
            const h = Math.max(1, Math.round(video.videoHeight * scale));
            canvas.width = w;
            canvas.height = h;
            ctx.drawImage(video, 0, 0, w, h);
            const img = ctx.getImageData(0, 0, w, h);
            const found = window.jsQR(img.data, w, h, { inversionAttempts: 'attemptBoth' });
            if (found && found.data) {
              const token = extractPairToken(found.data);
              if (token) {
                stopPairScanner();
                setStatus('QR code found - pairing phone...');
                pairWithCode(token, { fromScanner: true });
                return;
              }
              setStatus('That QR code is not a SWISS Dispatch pairing code.');
            }
          } catch { /* keep scanning */ }
        }
        state.pairScanRaf = requestAnimationFrame(tick);
      };
      state.pairScanRaf = requestAnimationFrame(tick);
    } catch (e) {
      if (btn) btn.disabled = false;
      stopPairScanner();
      const msg = e && e.name === 'NotAllowedError'
        ? 'Camera permission was denied. Allow camera access for SWISS Dispatch, or enter the pairing code manually.'
        : `Could not open the camera: ${(e && e.message) || 'unknown error'}. You can still enter the pairing code manually.`;
      setStatus(msg);
    }
  }

  async function pairWithCode(rawCode, { fromScanner = false } = {}) {
    const code = String(rawCode || '').trim().toUpperCase().replace(/[^A-Z0-9]/g, '');
    const err = $('#pair-error');
    if (err) err.textContent = '';
    if (!code) {
      if (err) err.textContent = 'Enter the pairing code from the desktop app.';
      return;
    }
    stopPairScanner();
    state.pair = code;
    showScreen('app');
    const view = $('#view');
    const startedAt = Date.now();
    let snap = null;
    // Wait up to 25 s for the desktop to publish its first state (worker may still be starting).
    for (let i = 0; i < 25; i += 1) {
      if (view) {
        view.innerHTML = `<div class="card empty-card"><b>Connecting to your desktop…</b><br><span class="small mono">Code ${esc(code)} · attempt ${i + 1}/25</span></div>`;
      }
      snap = await pollState().catch(() => null);
      if (snap) break;
      await sleep(1000);
    }
    if (!snap) {
      state.pair = '';
      state.snap = null;
      if (err) {
        err.textContent = `Could not find live data for code ${code} after ${Math.round((Date.now() - startedAt) / 1000)}s. On the desktop open Settings → Mobile companion and check that Dispatch is updated, signed in, and the status says "Relay configured" — then try this code again.`;
      }
      showScreen('pair');
      return;
    }
    try { localStorage.setItem(LS.pair, code); } catch { /* ignore */ }
    syncNativeBridge();
    startPolling();
    render();
    toast(fromScanner ? 'QR code scanned - phone paired automatically' : 'Phone paired with SWISS Dispatch', 'ok');
  }

  async function boot() {
    applyTheme();
    setInterval(cycleWelcomeHero, 4200);
    setInterval(cycleHomeNews, 5500);
    if (!SB_URL || !SB_ANON) {
      document.body.innerHTML = '<div class="screen"><div class="screen-inner"><div class="panel"><b>Mobile configuration missing.</b><p class="muted small">config.js has no Supabase URL/key.</p></div></div></div>';
      hideSplash(300);
      return;
    }
    loadSession();
    try {
      const qs = new URLSearchParams(location.search);
      if (qs.get('alarm') === '1') {
        state.pendingAlarm = true;
        state.pendingAlarmFlight = qs.get('flight');
        history.replaceState(null, '', location.pathname + location.hash);
      }
    } catch { /* ignore */ }
    const hashPair = pairHashFromUrl();
    if (hashPair) {
      state.pair = hashPair;
      try { localStorage.setItem(LS.pair, hashPair); } catch { /* ignore */ }
      try { history.replaceState(null, '', location.pathname + location.search); } catch { /* ignore */ }
    } else {
      try { state.pair = localStorage.getItem(LS.pair) || ''; } catch { state.pair = ''; }
    }

    // Auth form
    $('#auth-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const err = $('#auth-error');
      const btn = $('#auth-submit');
      err.textContent = '';
      btn.disabled = true;
      btn.textContent = 'Signing in…';
      try {
        await signIn($('#auth-email').value.trim(), $('#auth-password').value);
        startAfterAuth();
      } catch (e) {
        err.textContent = e.message || 'Sign in failed';
      } finally {
        btn.disabled = false;
        btn.textContent = 'Sign in';
      }
    });

    // Automatic connection: retry button simply polls the account relay again.
    $('#pair-retry-btn')?.addEventListener('click', async () => {
      const wait = $('#pair-wait-text');
      if (wait) wait.textContent = 'Checking for your desktop…';
      const snap = await pollState().catch(() => null);
      if (snap) {
        try { if (state.pair) localStorage.setItem(LS.pair, state.pair); } catch { /* ignore */ }
        registerClientPresence(true).catch(() => {});
        syncNativeBridge();
        startPolling();
        render();
      } else if (wait) {
        wait.textContent = 'Still waiting for the desktop app. Make sure it is open and signed in with this same pilot account.';
      }
    });
    $('#pair-signout').addEventListener('click', signOut);

    // Bottom navigation + top alerts button
    $$('.nav-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.tab = btn.dataset.mtab;
        state.detailId = null;
        render();
        window.scrollTo({ top: 0, behavior: 'smooth' });
      });
    });
    $('#alerts-btn')?.addEventListener('click', () => {
      state.tab = state.tab === 'alerts' ? 'home' : 'alerts';
      state.detailId = null;
      render();
      window.scrollTo({ top: 0, behavior: 'smooth' });
    });
    $('#pause-btn')?.addEventListener('click', () => {
      if (state.cmdBusy) return;
      const command = state.simPaused ? 'resume' : 'pause';
      const f = state.tab === 'detail' ? findFlightAny(state.detailId) : pickLiveFlight();
      sendCommand(command, f ? f.id : null);
    });
    $('#profile-btn')?.addEventListener('click', openProfileModal);
    $('#profile-close')?.addEventListener('click', closeProfileModal);
    $('#tracker-alert-dismiss')?.addEventListener('click', () => {
      const info = liveTrackerMissing();
      if (info) state.trackerAlertDismissedKey = `${info.name}|${info.error}`;
      $('#tracker-alert-overlay')?.classList.add('hidden');
    });
    $('#profile-modal')?.addEventListener('click', (ev) => {
      if (ev.target === ev.currentTarget) closeProfileModal();
    });
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') closeProfileModal();
    });

    window.addEventListener('lx-sound-changed', () => { if (state.tab === 'alerts') render(); });

    // Notification click from service worker
    $('#alarm-dismiss')?.addEventListener('click', stopAlarm);
    $('#alarm-puzzle-submit')?.addEventListener('click', checkPwaPuzzle);
    $('#alarm-puzzle-input')?.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); checkPwaPuzzle(); }
    });
    $('#alarm-slide')?.addEventListener('input', (ev) => {
      if (Number(ev.target.value) >= 95) stopAlarm();
    });
    $('#alarm-slide')?.addEventListener('change', (ev) => {
      if (state.alarm.active && Number(ev.target.value) < 95) ev.target.value = '0';
    });
    document.addEventListener('pointerdown', () => {
      if (!state.alarm.active) return;
      const ctx = ensureAlarmAudio();
      if (ctx && ctx.state === 'suspended') {
        ctx.resume().then(() => { try { alarmBeep(ctx); } catch { /* ignore */ } }).catch(() => {});
      }
    }, true);

    // Open external links (news articles / Simple Flying) in the phone browser or app.
    document.addEventListener('click', (ev) => {
      const link = ev.target.closest && ev.target.closest('a[href]');
      if (!link) return;
      const href = link.getAttribute('href') || '';
      if (!/^https?:\/\//i.test(href)) return;
      if (link.target === '_blank' || !href.startsWith(location.origin)) {
        if (isNativeApp() && window.AndroidAlarm.openExternal) {
          ev.preventDefault();
          window.AndroidAlarm.openExternal(href);
        }
      }
    }, true);

    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.addEventListener('message', (ev) => {
        const msg = ev.data || {};
        if (msg.type === 'alarm') {
          startAlarm(msg.payload || { title: 'TOD reached - start descent', flight_id: msg.flightId });
          return;
        }
        if (msg.payload && msg.payload.kind === 'news' && msg.payload.news_url) {
          if (isNativeApp() && window.AndroidAlarm.openExternal) {
            try { window.AndroidAlarm.openExternal(msg.payload.news_url); } catch { /* ignore */ }
          } else {
            window.open(msg.payload.news_url, '_blank', 'noopener');
          }
          return;
        }
        if (msg.type === 'open-flight' && msg.flightId != null) {
          state.selectedId = msg.flightId;
          state.tab = 'home';
          render();
          if (msg.alarm) startAlarm(msg.payload || { title: 'TOD reached - start descent', flight_id: msg.flightId });
        }
      });
    }
    // Resume immediately when the app comes back to the foreground.
    document.addEventListener('visibilitychange', () => {
      const saverOn = state.prefs.battery_saver !== false;
      if (document.hidden) {
        if (saverOn) stopPolling();
        return;
      }
      if (state.session && state.pair) {
        if (saverOn) startPolling();
        pollState({ quiet: true });
      }
    });
    window.addEventListener('resize', () => {
      if (state.map) { try { state.map.invalidateSize(); } catch { /* ignore */ } }
    });
    window.addEventListener('beforeinstallprompt', (ev) => {
      ev.preventDefault();
      state.installPrompt = ev;
      if (state.tab === 'alerts') render();
    });
    window.addEventListener('appinstalled', () => {
      state.installPrompt = null;
      toast('SWISS Dispatch installed', 'ok');
      render();
    });

    startAfterAuth().catch(() => {});
    hideSplash(1600);
  }

  async function startAfterAuth() {
    if (!state.session) { showScreen('auth'); return; }
    showScreen('app');
    $('#view').innerHTML = '<div class="card empty-card"><b>Connecting to your desktop…</b><br><span class="small">Using your signed-in pilot account</span></div>';
    // Automatic pairing: both devices are signed into the same pilot account, so the
    // desktop state row is keyed by that account id. No QR / manual code needed.
    let snap = null;
    for (let i = 0; i < 6; i += 1) {
      snap = await pollState().catch(() => null);
      if (snap) break;
      await sleep(500);
    }
    if (!snap) {
      showScreen('pair');
      const wait = $('#pair-wait-text');
      if (wait) wait.textContent = 'Waiting for the desktop SWISS Dispatch app to come online with your pilot account…';
      const err = $('#pair-error');
      if (err) err.textContent = '';
    }
    try { if (state.pair) localStorage.setItem(LS.pair, state.pair); } catch { /* ignore */ }
    if (snap) registerClientPresence(true).catch(() => {});
    syncNativeBridge();
    startPolling();
    if (snap) render();
  }

  boot();
})();
