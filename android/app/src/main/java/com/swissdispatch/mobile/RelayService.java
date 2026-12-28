package com.swissdispatch.mobile;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.media.AudioAttributes;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.view.View;

import org.json.JSONArray;
import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/** Foreground relay poller + native notifications/alarms for the Android wrapper. */
public class RelayService extends Service {
    static final String CH_SERVICE = "lx_service";
    static final String CH_ALERTS = "lx_alerts";
    static final String CH_ALARM = "lx_alarm";
    static final String CH_FOLLOW = "flight_follow";
    private static final int SERVICE_NOTIF_ID = 1001;
    private static volatile JSONObject lastState = null;
    private boolean firstPollPrimed = false;
    private static volatile boolean running = false;
    private static volatile long lastPollAt = 0L;
    private static volatile long lastAlertAt = 0L;
    private static volatile int lastStateFlights = 0;
    private static volatile String lastPollError = "";
    private static volatile String lastAlertTitle = "";
    private static volatile String lastAlertError = "";
    private static volatile long lastStateFetchAt = 0L;
    private static volatile int lastOwnActiveCount = -1;
    private static volatile boolean lastOwnHasLive = false;
    private static volatile boolean lastOwnOnlyUpcoming = false;
    private ScheduledExecutorService executor;
    private boolean scheduled = false;
    private PowerManager.WakeLock wakeLock = null;

    static boolean isRunning() {
        return running;
    }

    static void start(Context ctx) {
        if (!RelayApi.hasSession(ctx) || running) return;
        // Battery saver ON: never run native monitoring while the app is in the background.
        if (batterySaverEnabled(ctx) && !MainActivity.isAppVisible()) return;
        Intent i = new Intent(ctx, RelayService.class);
        if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i);
        else ctx.startService(i);
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createChannels(this);
        executor = Executors.newSingleThreadScheduledExecutor();
        running = true;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        boolean following = !RelayApi.prefs(this).getString("follow_flight_id", "").isEmpty();
        if (!following && batterySaverEnabled(this) && !MainActivity.isAppVisible()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(SERVICE_NOTIF_ID, buildServiceNotification(),
                    android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(SERVICE_NOTIF_ID, buildServiceNotification());
        }
        if (!scheduled && executor != null && !executor.isShutdown()) {
            scheduled = true;
            scheduleNextPoll(0L);
        }
        // Keep the CPU awake while monitoring so locked-screen / doze does not stall the
        // relay poller and drop landing or flight-follow notifications.
        try {
            if (wakeLock == null && (!batterySaverEnabled(this) || following)) {
                PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                if (pm != null) {
                    wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "SWISSDispatch:relay");
                    wakeLock.setReferenceCounted(false);
                    wakeLock.acquire();
                }
            }
        } catch (Exception ignored) {
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        scheduled = false;
        try {
            if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        } catch (Exception ignored) {
        }
        wakeLock = null;
        if (executor != null) {
            executor.shutdownNow();
            executor = null;
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    static final String[] PREF_KEYS = {
            "departure", "boarding", "takeoff",
            "ops_gate", "ops_lastcall", "ops_gateclosed",
            "tod10", "tod", "landing", "gate", "delay", "digest", "aircraft", "idle"
    };

    /** Notification types that can each have their own sound (TOD alarm is separate). */
    static final String[] SOUND_KEYS = {
            "digest", "idle", "departure", "boarding", "takeoff",
            "ops_gate", "ops_lastcall", "ops_gateclosed",
            "tod10", "landing", "gate", "delay", "aircraft"
    };

    static String soundTypeLabel(String type) {
        if ("digest".equals(type)) return "Daily Ops digest";
        if ("idle".equals(type)) return "Idle reminder";
        if ("departure".equals(type)) return "Before your flight";
        if ("boarding".equals(type)) return "Boarding & gate closed";
        if ("takeoff".equals(type)) return "Flight departed";
        if ("ops_gate".equals(type)) return "Go to gate";
        if ("ops_lastcall".equals(type)) return "Last call";
        if ("ops_gateclosed".equals(type)) return "Gate closed";
        if ("tod10".equals(type)) return "TOD heads-up";
        if ("landing".equals(type)) return "Landing";
        if ("gate".equals(type)) return "Gate assigned or changed";
        if ("delay".equals(type)) return "Delays & schedule changes";
        if ("aircraft".equals(type)) return "Aircraft delayed";
        return "Flight alerts";
    }

    static final String[] INT_PREF_KEYS = {
            "departure_min", "tod10_nm", "delay_min", "digest_hour", "aircraft_min"
    };

    static final int[] INT_PREF_DEFAULTS = {0, 10, 15, 8, 15};

    static boolean prefEnabled(Context ctx, String key) {
        return RelayApi.prefs(ctx).getBoolean("pref_" + key, true);
    }

    static int intPref(Context ctx, String key, int def) {
        return RelayApi.prefs(ctx).getInt("pref_" + key, def);
    }

    static int departureMinute(Context ctx) {
        int v = intPref(ctx, "departure_min", 0);
        for (int allowed : new int[]{0, 60, 45, 30, 20, 15, 10, 5}) if (v == allowed) return v;
        return 0;
    }

    static final int[] PREFLIGHT_ALLOWED = {1440, 720, 480, 360, 240, 180, 120, 90, 60, 45, 30, 15, 10, 5};

    /** Selected pre-flight reminders in minutes before ETD, ascending (empty = none). */
    static int[] preflightTimes(Context ctx) {
        SharedPreferences sp = RelayApi.prefs(ctx);
        if (!sp.contains("pref_preflight_times")) {
            int legacy = departureMinute(ctx);
            int[] vals = legacy == 0 ? new int[]{10, 30, 60} : new int[]{legacy};
            java.util.Arrays.sort(vals);
            return vals;
        }
        String raw = sp.getString("pref_preflight_times", "");
        List<Integer> vals = new ArrayList<>();
        if (!raw.isEmpty()) {
            for (String part : raw.split(",")) {
                try {
                    int v = Integer.parseInt(part.trim());
                    boolean allowed = false;
                    for (int a : PREFLIGHT_ALLOWED) if (a == v) { allowed = true; break; }
                    if (allowed && !vals.contains(v)) vals.add(v);
                } catch (Exception ignored) {
                }
            }
        }
        java.util.Collections.sort(vals, java.util.Collections.reverseOrder());
        int max = Math.min(4, vals.size());
        int[] out = new int[max];
        for (int i = 0; i < max; i++) out[i] = vals.get(max - 1 - i);
        return out;
    }

    static String preflightTimesCsv(Context ctx) {
        int[] times = preflightTimes(ctx);
        StringBuilder sb = new StringBuilder();
        for (int i = times.length - 1; i >= 0; i--) {
            if (sb.length() > 0) sb.append(',');
            sb.append(times[i]);
        }
        return sb.toString();
    }

    static String airportCity(JSONObject ap, String fallback) {
        if (ap == null) return fallback;
        for (String key : new String[]{"city", "name", "iata", "icao"}) {
            String v = jstr(ap, key);
            if (!v.isEmpty()) return v;
        }
        return fallback;
    }

    static String fmtPreflightWait(double minutes) {
        int m = (int) Math.max(0, Math.round(minutes));
        if (m < 1) return "in less than a minute";
        if (m < 60) return "in " + m + (m == 1 ? " minute" : " minutes");
        int h = m / 60;
        int rem = m % 60;
        String s = "in " + h + (h == 1 ? " hour" : " hours");
        if (rem > 0) s += " " + rem + (rem == 1 ? " minute" : " minutes");
        return s;
    }

    /** SWISS-style passenger pre-flight message; wording adapts to how far ahead it is. */
    static String[] buildPreflightNotification(String flt, String originCity, String destCity,
                                               String depGate, double remainingMin, int variantIndex) {
        String bucket;
        if (remainingMin >= 240) bucket = "far";
        else if (remainingMin >= 90) bucket = "mid";
        else if (remainingMin >= 30) bucket = "soon";
        else bucket = "close";
        String[] titles;
        String[] bodies;
        if ("far".equals(bucket)) {
            titles = new String[]{"Your upcoming flight", "Your flight to " + destCity, "Coming up: " + flt};
            bodies = new String[]{
                "Your flight " + flt + " to " + destCity + " is scheduled to depart from " + originCity + " {when}. {gate} "
                    + "We hope you have a pleasant flight with SWISS. Tap for more information on your upcoming flight.",
                "Your upcoming flight " + flt + " to " + destCity + " is scheduled to depart from " + originCity + " {when}. {gate} "
                    + "We look forward to welcoming you on board. Tap for more information on your upcoming flight.",
                "Your flight " + flt + " to " + destCity + " leaves " + originCity + " {when}. {gate} "
                    + "We wish you a pleasant journey with SWISS. Tap for more information on your upcoming flight."
            };
        } else if ("mid".equals(bucket)) {
            titles = new String[]{"Your flight to " + destCity, "Your upcoming flight " + flt, "Flight " + flt + " is coming up"};
            bodies = new String[]{
                "Your flight to " + destCity + " is scheduled to depart from " + originCity + " {when}. {gate} "
                    + "We hope you have a pleasant flight with SWISS. Tap for more information on your upcoming flight.",
                "Your flight " + flt + " from " + originCity + " to " + destCity + " is scheduled to depart {when}. {gate} "
                    + "We look forward to seeing you on board. Tap for more information on your upcoming flight.",
                "Get ready for your flight to " + destCity + ": " + flt + " is scheduled to depart from " + originCity + " {when}. {gate} "
                    + "We wish you a pleasant flight with SWISS. Tap for more information on your upcoming flight."
            };
        } else if ("soon".equals(bucket)) {
            titles = new String[]{"Your flight departs soon", "Your flight to " + destCity + " is coming up", "Departure reminder"};
            bodies = new String[]{
                "Your flight to " + destCity + " is scheduled to depart from " + originCity + " {when}. {gate} "
                    + "Please make your way to the airport. We hope you have a pleasant flight with SWISS. "
                    + "Tap for more information on your upcoming flight.",
                "Your flight " + flt + " from " + originCity + " to " + destCity + " departs {when}. {gate} "
                    + "We look forward to welcoming you on board. Tap for more information on your upcoming flight.",
                "Your flight to " + destCity + " departs {when}. {gate} "
                    + "We wish you a pleasant flight with SWISS. Tap for more information on your upcoming flight."
            };
        } else {
            titles = new String[]{"Your flight is departing soon", "Your flight to " + destCity + " departs soon", "Departure reminder"};
            bodies = new String[]{
                "Your flight to " + destCity + " is departing from " + originCity + " {when}. {gate} "
                    + "Please make your way to the gate. We hope you have a pleasant flight with SWISS. "
                    + "Tap for more information on your upcoming flight.",
                "Your flight " + flt + " to " + destCity + " departs {when}. {gate} "
                    + "Please have your boarding pass ready. We wish you a pleasant flight with SWISS. "
                    + "Tap for more information on your upcoming flight.",
                "Final reminder: your flight from " + originCity + " to " + destCity + " departs {when}. {gate} "
                    + "We look forward to welcoming you on board. Tap for more information on your upcoming flight."
            };
        }
        int idx = Math.floorMod(Math.max(0, variantIndex), bodies.length);
        String gate = depGate == null ? "" : depGate.trim();
        String gateLine;
        if (gate.isEmpty()) {
            gateLine = "Please keep an eye on the information screens for the Gate number.";
        } else {
            String[] gateLines = {"Departure gate " + gate + ".", "Gate " + gate + ".", "Please proceed to gate " + gate + "."};
            gateLine = gateLines[idx % gateLines.length];
        }
        String when = fmtPreflightWait(remainingMin);
        String body = bodies[idx].replace("{when}", when).replace("{gate}", gateLine).replaceAll("\\s+", " ").trim();
        return new String[]{titles[idx % titles.length], body};
    }

    static int tod10Nm(Context ctx) {
        int v = intPref(ctx, "tod10_nm", 10);
        for (int allowed : new int[]{30, 20, 15, 10, 5}) if (v == allowed) return v;
        return 10;
    }

    static int delayMinute(Context ctx) {
        int v = intPref(ctx, "delay_min", 15);
        for (int allowed : new int[]{60, 45, 30, 20, 15}) if (v == allowed) return v;
        return 15;
    }

    static int digestHour(Context ctx) {
        int v = intPref(ctx, "digest_hour", 8);
        for (int allowed : new int[]{11, 10, 9, 8, 7, 6, 5}) if (v == allowed) return v;
        return 8;
    }

    static int aircraftMinute(Context ctx) {
        int v = intPref(ctx, "aircraft_min", 15);
        for (int allowed : new int[]{60, 45, 30, 20, 15, 10}) if (v == allowed) return v;
        return 15;
    }

    static boolean batterySaverEnabled(Context ctx) {
        return RelayApi.prefs(ctx).getBoolean("pref_battery_saver", true);
    }

    static boolean vibrationEnabled(Context ctx) {
        return RelayApi.prefs(ctx).getBoolean("pref_vibrate", true);
    }

    static int snoozeMinutes(Context ctx) {
        int v = RelayApi.prefs(ctx).getInt("pref_snooze_min", 5);
        return (v == 5 || v == 10 || v == 15 || v == 20) ? v : 5;
    }

    static int snoozeMax(Context ctx) {
        int v = RelayApi.prefs(ctx).getInt("pref_snooze_max", 3);
        return (v == 1 || v == 2 || v == 3 || v == 5) ? v : 3;
    }

    static boolean puzzleEnabled(Context ctx) {
        return RelayApi.prefs(ctx).getBoolean("pref_puzzle", false);
    }

    static String puzzleLevel(Context ctx) {
        String v = RelayApi.prefs(ctx).getString("pref_puzzle_level", "medium");
        if ("easy".equals(v) || "hard".equals(v)) return v;
        return "medium";
    }

    static String puzzleKind(Context ctx) {
        String v = RelayApi.prefs(ctx).getString("pref_puzzle_kind", "word");
        if ("math".equals(v) || "word".equals(v)) return v;
        return "word";
    }

    static Uri soundUriForKey(Context ctx, String prefKey, int defaultType) {
        String v = RelayApi.prefs(ctx).getString(prefKey, "");
        if (v == null || v.isEmpty()) return RingtoneManager.getDefaultUri(defaultType);
        if ("silent".equals(v)) return null;
        try { return Uri.parse(v); } catch (Exception e) { return RingtoneManager.getDefaultUri(defaultType); }
    }

    /** Sound URI for a notification type; falls back to the legacy global alert sound. */
    static Uri soundUriForType(Context ctx, String type) {
        if ("tod".equals(type)) return soundUriForKey(ctx, "alarm_sound_uri", RingtoneManager.TYPE_ALARM);
        if (type == null || type.isEmpty() || "default".equals(type)) {
            return soundUriForKey(ctx, "alert_sound_uri", RingtoneManager.TYPE_NOTIFICATION);
        }
        String v = RelayApi.prefs(ctx).getString("sound_" + type + "_uri", "");
        if (v == null || v.isEmpty()) {
            return soundUriForKey(ctx, "alert_sound_uri", RingtoneManager.TYPE_NOTIFICATION);
        }
        if ("silent".equals(v)) return null;
        try { return Uri.parse(v); } catch (Exception e) {
            return soundUriForKey(ctx, "alert_sound_uri", RingtoneManager.TYPE_NOTIFICATION);
        }
    }

    static String soundLabel(Context ctx, String prefKey, int ringerType) {
        String v = RelayApi.prefs(ctx).getString(prefKey, "");
        if ("silent".equals(v)) return "Silent";
        Uri uri = soundUriForKey(ctx, prefKey, ringerType);
        if (uri == null) return "Silent";
        try {
            RingtoneManager rm = new RingtoneManager(ctx);
            rm.setType(ringerType);
            int idx = rm.getRingtonePosition(uri);
            if (idx >= 0) {
                String name = rm.getRingtone(idx).getTitle(ctx);
                if (name != null && name.length() > 16) name = name.substring(0, 14) + "...";
                if (name != null) return name;
            }
        } catch (Exception ignored) {
        }
        return v.isEmpty() ? "Default" : "Custom";
    }

    /** Dynamic channel id matching the notification type + chosen sound + vibration. */
    static String channelForType(Context ctx, String type) {
        boolean alarm = "tod".equals(type);
        String t = (type == null || type.isEmpty()) ? "default" : type;
        Uri sound = soundUriForType(ctx, t);
        String prefix = alarm ? "lx_alarm_" : ("lx_alerts_" + t.replaceAll("[^a-z0-9_]", "") + "_");
        String hash = sound == null ? "silent" : String.valueOf(sound.toString().hashCode());
        if (vibrationEnabled(ctx)) hash += "_v"; else hash += "_nv";
        String id = prefix + hash;
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null && nm.getNotificationChannel(id) == null) {
                String channelName = alarm ? "TOD alarm" : ("Flight alerts - " + soundTypeLabel(t));
                String channelDesc = alarm
                        ? "Full-screen wake-up alarm at top of descent."
                        : ("Flight notifications: " + soundTypeLabel(t));
                NotificationChannel ch = new NotificationChannel(id, channelName, NotificationManager.IMPORTANCE_HIGH);
                ch.setDescription(channelDesc);
                boolean vib = vibrationEnabled(ctx);
                ch.enableVibration(vib);
                if (vib && alarm) ch.setVibrationPattern(new long[]{500, 180, 500, 180, 750, 300});
                if (sound != null) {
                    AudioAttributes attrs = new AudioAttributes.Builder()
                            .setUsage(alarm ? AudioAttributes.USAGE_ALARM : AudioAttributes.USAGE_NOTIFICATION).build();
                    ch.setSound(sound, attrs);
                }
                if (alarm) ch.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
                nm.createNotificationChannel(ch);
            }
        }
        return id;
    }

    /** Backwards-compatible helper: alarm channel or the global flight alert channel. */
    static String channelFor(Context ctx, boolean alarm) {
        return channelForType(ctx, alarm ? "tod" : "default");
    }

    static void createChannels(Context ctx) {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        NotificationChannel service = new NotificationChannel(
                CH_SERVICE, "LX Dispatch monitoring", NotificationManager.IMPORTANCE_LOW);
        service.setDescription("Keeps the LX Dispatch relay connected for live flights and alarms.");
        service.setShowBadge(false);
        nm.createNotificationChannel(service);
        NotificationChannel follow = new NotificationChannel(
                CH_FOLLOW, "Followed flights", NotificationManager.IMPORTANCE_DEFAULT);
        follow.setDescription("Live progress notification for a flight you follow on the map.");
        follow.setShowBadge(false);
        nm.createNotificationChannel(follow);
        // Create the currently selected customizable channels (per notification + alarm).
        for (String key : SOUND_KEYS) channelForType(ctx, key);
        channelForType(ctx, "default");
        channelForType(ctx, "tod");
    }

    private Notification buildServiceNotification() {
        Intent open = new Intent(this, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(this, 1, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CH_SERVICE)
                .setSmallIcon(R.drawable.ic_stat_swiss)
                .setLargeIcon(BitmapFactory.decodeResource(getResources(), R.mipmap.ic_launcher))
                .setContentTitle("LX Dispatch")
                .setContentText("Monitoring flights for alerts and TOD alarms")
                .setContentIntent(pi)
                .setOngoing(true)
                .build();
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        // Keep monitoring; START_STICKY brings the service back if Android kills it.
        super.onTaskRemoved(rootIntent);
    }

    /** Adaptive relay cadence: 15 s live/following, 30 s with an own upcoming flight, 60 s idle. */
    private long nextPollDelaySeconds() {
        boolean following = !RelayApi.prefs(this).getString("follow_flight_id", "").isEmpty();
        if (following || lastOwnHasLive) return 15L;
        if (lastOwnOnlyUpcoming) return 30L;
        return 60L;
    }

    private void scheduleNextPoll(long delaySeconds) {
        if (!running || !scheduled || executor == null || executor.isShutdown()) return;
        try {
            executor.schedule(() -> {
                try {
                    pollOnce();
                } catch (Exception ignored) {
                } finally {
                    scheduleNextPoll(nextPollDelaySeconds());
                }
            }, Math.max(0L, delaySeconds), TimeUnit.SECONDS);
        } catch (Exception ignored) {
        }
    }

    private void pollOnce() {
        boolean followingNow = !RelayApi.prefs(this).getString("follow_flight_id", "").isEmpty();
        if (!followingNow && batterySaverEnabled(this) && !MainActivity.isAppVisible()) {
            stopSelf();
            return;
        }
        try {
            if (wakeLock == null && (!batterySaverEnabled(this) || followingNow)) {
                PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                if (pm != null) {
                    wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "SWISSDispatch:relay");
                    wakeLock.setReferenceCounted(false);
                    wakeLock.acquire();
                }
            }
        } catch (Exception ignored) {
        }
        try {
            AppUpdater.backgroundCheck(this);
        } catch (Exception ignored) {
        }
        try {
            if (!RelayApi.hasSession(this)) {
                lastPollError = "Not paired / signed in";
                return;
            }
            long nowMs = System.currentTimeMillis();
            boolean following = !RelayApi.prefs(this).getString("follow_flight_id", "").isEmpty();
            if (!following && batterySaverEnabled(this) && lastOwnOnlyUpcoming && !lastOwnHasLive
                    && lastStateFetchAt > 0 && nowMs - lastStateFetchAt < 60000L) {
                return;
            }
            JSONObject state = RelayApi.fetchState(this);
            lastStateFetchAt = System.currentTimeMillis();
            if (state != null) {
                handleState(state);
                lastStateFlights = state.optJSONArray("flights") == null ? 0 : state.optJSONArray("flights").length();
                lastPollError = "";
                if (!following && batterySaverEnabled(this) && lastOwnActiveCount == 0) {
                    // No live or upcoming own flights: stop monitoring to save battery.
                    stopSelf();
                    return;
                }
            } else {
                lastPollError = "No live state row for this pairing code yet";
                try {
                    updateFollowNotification(this, lastState);
                } catch (Exception ignored) {
                }
            }
            lastPollAt = System.currentTimeMillis();
        } catch (Exception exc) {
            lastPollError = exc.getClass().getSimpleName() + ": " + String.valueOf(exc.getMessage());
            lastPollAt = System.currentTimeMillis();
            try {
                updateFollowNotification(this, lastState);
            } catch (Exception ignored) {
            }
        }
    }

    static long lastPollAt() { return lastPollAt; }
    static long lastAlertAt() { return lastAlertAt; }
    static int lastStateFlights() { return lastStateFlights; }
    static String lastPollError() { return lastPollError; }
    static String lastAlertTitle() { return lastAlertTitle; }
    static String lastAlertError() { return lastAlertError; }

    // ---------- helpers ----------
    static long parseIso(String iso) {
        if (iso == null) return 0L;
        String s = iso.trim();
        if (s.isEmpty()) return 0L;
        int dot = s.indexOf('.');
        if (dot >= 0) s = s.substring(0, dot);
        s = s.replace("Z", "").replace("z", "");
        try {
            SimpleDateFormat f = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.US);
            f.setTimeZone(TimeZone.getTimeZone("UTC"));
            Date d = f.parse(s);
            return d == null ? 0L : d.getTime();
        } catch (Exception e) {
            return 0L;
        }
    }

    /** Android org.json optString can return "null" for JSON null; treat it as empty. */
    static String jstr(JSONObject o, String key) {
        if (o == null || !o.has(key) || o.isNull(key)) return "";
        String v = o.optString(key, "");
        return "null".equals(v) ? "" : v;
    }

    static String hhmmZ(long ms) {
        if (ms <= 0) return "N/A";
        SimpleDateFormat f = new SimpleDateFormat("HH:mm'Z'", Locale.US);
        f.setTimeZone(TimeZone.getTimeZone("UTC"));
        return f.format(new Date(ms));
    }

    static String fmtDelayAmount(double minutes) {
        int m = Math.max(1, (int) Math.round(minutes));
        if (m >= 120) {
            int h = m / 60;
            int rem = m % 60;
            String out = h + (h == 1 ? " hour" : " hours");
            if (rem > 0) out += " " + rem + " minutes";
            return out;
        }
        return m + " minutes";
    }

    static String etaMessage(long ms, String tz) {
        if (ms <= 0) return "N/A";
        String z = hhmmZ(ms);
        String tzText = tz == null ? "" : tz.trim();
        if (!tzText.isEmpty()) {
            try {
                SimpleDateFormat f = new SimpleDateFormat("HH:mm", Locale.US);
                f.setTimeZone(TimeZone.getTimeZone(tzText));
                String local = f.format(new Date(ms));
                if (!local.equals(z.substring(0, Math.min(5, z.length())))) {
                    return local + " local (" + z + ")";
                }
            } catch (Exception ignored) {
            }
        }
        return z;
    }

    private static String localDay(long ms) {
        SimpleDateFormat f = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        return f.format(new Date(ms));
    }

    static String airportCode(JSONObject ap) {
        if (ap == null) return "N/A";
        String s = jstr(ap, "iata");
        if (s.isEmpty()) s = jstr(ap, "icao");
        return s.isEmpty() ? "N/A" : s;
    }

    static int notifId(String key) {
        return (key.hashCode() & 0x7fffffff) % 80000 + 1000;
    }

    static int alarmRequestCode(String key) {
        return (key.hashCode() & 0x7fffffff) % 80000 + 20000;
    }

    private void sendAlert(String key, String title, String body) {
        sendAlert(key, title, body, "default");
    }

    private void sendAlert(String key, String title, String body, String type) {
        try {
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            lastAlertAt = System.currentTimeMillis();
            lastAlertTitle = title;
            if (!nm.areNotificationsEnabled()) {
                lastAlertError = "Notifications are disabled for LX Dispatch in Android settings";
                return;
            }
            Intent open = new Intent(this, MainActivity.class);
            open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            PendingIntent pi = PendingIntent.getActivity(this, 2, open,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            String channelId = channelForType(this, type);
            Notification n = new Notification.Builder(this, channelId)
                    .setSmallIcon(R.drawable.ic_stat_swiss)
                    .setLargeIcon(BitmapFactory.decodeResource(getResources(), R.mipmap.ic_launcher))
                    .setContentTitle(title)
                    .setContentText(body)
                    .setStyle(new Notification.BigTextStyle().bigText(body))
                    .setAutoCancel(true)
                    .setContentIntent(pi)
                    .setCategory(Notification.CATEGORY_STATUS)
                    .build();
            if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(channelId) != null
                    && nm.getNotificationChannel(channelId).getImportance() == NotificationManager.IMPORTANCE_NONE) {
                lastAlertError = "The " + soundTypeLabel(type) + " notification channel is blocked in Android settings";
                return;
            }
            nm.notify(notifId(key), n);
            lastAlertError = "";
        } catch (Exception exc) {
            lastAlertError = exc.getClass().getSimpleName() + ": " + String.valueOf(exc.getMessage());
        }
    }

    private void markFired(SharedPreferences.Editor ed, String key) {
        ed.putBoolean("fired:" + key, true);
    }

    static void scheduleAlarm(Context ctx, long atMs, String type, JSONObject info) {
        if (atMs <= System.currentTimeMillis() + 1000L) return;
        Intent intent = new Intent(ctx, AlarmReceiver.class);
        intent.putExtra("type", type);
        intent.putExtra("info", info.toString());
        int req = alarmRequestCode(type + ":" + info.optString("key", ""));
        PendingIntent pi = PendingIntent.getBroadcast(ctx, req, intent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        android.app.AlarmManager am = (android.app.AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        try {
            if (Build.VERSION.SDK_INT >= 31 && !am.canScheduleExactAlarms()) {
                am.setAndAllowWhileIdle(android.app.AlarmManager.RTC_WAKEUP, atMs, pi);
            } else {
                am.setExactAndAllowWhileIdle(android.app.AlarmManager.RTC_WAKEUP, atMs, pi);
            }
        } catch (SecurityException e) {
            try { am.setAndAllowWhileIdle(android.app.AlarmManager.RTC_WAKEUP, atMs, pi); }
            catch (Exception ignored) {}
        }
    }

    static void cancelAlarm(Context ctx, String type, JSONObject info) {
        Intent intent = new Intent(ctx, AlarmReceiver.class);
        int req = alarmRequestCode(type + ":" + info.optString("key", ""));
        PendingIntent pi = PendingIntent.getBroadcast(ctx, req, intent,
                PendingIntent.FLAG_NO_CREATE | PendingIntent.FLAG_IMMUTABLE);
        android.app.AlarmManager am = (android.app.AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
        if (am != null && pi != null) {
            am.cancel(pi);
            pi.cancel();
        }
    }

    static void cancelScheduledTodAlarms(Context ctx) {
        try {
            SharedPreferences prefs = RelayApi.prefs(ctx);
            SharedPreferences.Editor ed = prefs.edit();
            for (String k : new ArrayList<>(prefs.getAll().keySet())) {
                if (k != null && k.startsWith("sched:tod:")) {
                    String fid = k.substring("sched:tod:".length());
                    try {
                        JSONObject info = new JSONObject();
                        info.put("key", "tod:" + fid);
                        cancelAlarm(ctx, "tod", info);
                    } catch (Exception ignored) {
                    }
                    ed.remove(k);
                }
            }
            ed.apply();
        } catch (Exception ignored) {
        }
    }

    static void cancelAllTodAlarms(Context ctx) {
        cancelScheduledTodAlarms(ctx);
        try {
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.cancel(9010);
        } catch (Exception ignored) {
        }
        try {
            Intent stop = new Intent(ctx, AlarmActivity.class);
            stop.putExtra("stop_alarm", true);
            stop.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP
                    | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            ctx.startActivity(stop);
        } catch (Exception ignored) {
        }
    }

    // ---------- followed-flight live notification (Supabase relay snapshot) ----------
    static int followNotifId(String flightId) {
        int id = Math.abs((flightId == null ? "" : flightId).hashCode());
        if (id == 0 || id == SERVICE_NOTIF_ID || id == 1002) id += 101;
        return id;
    }

    static void cancelFollowById(Context ctx, String flightId) {
        try {
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null && flightId != null && !flightId.isEmpty()) nm.cancel(followNotifId(flightId));
        } catch (Exception ignored) {
        }
    }

    static void cancelFollow(Context ctx) {
        try {
            SharedPreferences prefs = RelayApi.prefs(ctx);
            String followId = prefs.getString("follow_flight_id", "");
            int notifId = prefs.getInt("follow_notif_id", 0);
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) {
                if (!followId.isEmpty()) nm.cancel(followNotifId(followId));
                if (notifId != 0) nm.cancel(notifId);
                nm.cancel(1002);
            }
        } catch (Exception ignored) {
        }
    }

    static void refreshFollowNow(Context ctx) {
        JSONObject state = null;
        try {
            SharedPreferences prefs = RelayApi.prefs(ctx);
            String seed = prefs.getString("follow_seed_json", "");
            if (!seed.isEmpty()) {
                state = new JSONObject();
                state.put("flights", new JSONArray().put(new JSONObject(seed)));
                if (lastState != null && lastState.has("gsx")) {
                    state.put("gsx", lastState.opt("gsx"));
                }
            }
        } catch (Exception ignored) {
        }
        if (state == null) state = lastState;
        if (state != null) {
            try {
                updateFollowNotification(ctx, state);
            } catch (Exception ignored) {
            }
        }
    }

    static String hhmmLocal(long ms, String tz) {
        if (ms <= 0) return "N/A";
        try {
            SimpleDateFormat f = new SimpleDateFormat("HH:mm", Locale.US);
            f.setTimeZone(TimeZone.getTimeZone(tz == null || tz.isEmpty() ? "UTC" : tz));
            return f.format(new Date(ms));
        } catch (Exception e) {
            return hhmmZ(ms);
        }
    }

    static String airportCity(JSONObject ap) {
        if (ap == null) return "";
        String city = jstr(ap, "city");
        if (city.isEmpty()) city = jstr(ap, "name");
        if (city.isEmpty()) city = jstr(ap, "iata");
        if (city.isEmpty()) city = jstr(ap, "icao");
        return city.toUpperCase(Locale.US);
    }

    private static String followRemaining(long etaMs, long now) {
        if (etaMs <= 0) return "N/A remaining";
        long mins = Math.max(0L, Math.round((etaMs - now) / 60000.0));
        long h = mins / 60;
        long m = mins % 60;
        if (h > 0) return h + "h " + String.format(Locale.US, "%02dm", m) + " remaining";
        return m + "m remaining";
    }

    private static String followPhase(JSONObject f, JSONObject state) {
        JSONObject track = f.optJSONObject("track");
        if (track == null) track = new JSONObject();
        JSONObject pos = track.optJSONObject("position");
        if (pos == null) pos = new JSONObject();
        JSONObject fc = f.optJSONObject("forecast");
        if (fc == null) fc = new JSONObject();
        JSONObject orig = f.optJSONObject("origin");
        String origIcao = orig == null ? "" : orig.optString("icao", "");
        String ts = jstr(track, "status").toLowerCase(Locale.US);
        JSONObject gsx = state == null ? null : state.optJSONObject("gsx");
        String gp = jstr(gsx, "phase").toLowerCase(Locale.US);
        String gAirport = jstr(gsx, "airport");
        double gs = pos.optDouble("gs_kt", Double.NaN);
        double vs = pos.optDouble("vs_fpm", Double.NaN);
        double alt = pos.optDouble("alt_ft", Double.NaN);
        boolean onGround = pos.optBoolean("on_ground", false);
        boolean off = !jstr(track, "off_utc").isEmpty();
        boolean airborne = fc.optBoolean("airborne", false) || ts.equals("airborne") || off;
        if (airborne) {
            if (onGround || ts.equals("taxi")) return "Taxiing";
            String trend = jstr(track, "trend").toLowerCase(Locale.US);
            boolean sustainedClimb = trend.equals("climb")
                    || (trend.isEmpty() && !Double.isNaN(vs) && vs > 500);
            boolean sustainedDescent = trend.equals("descent")
                    || (trend.isEmpty() && !Double.isNaN(vs) && vs < -400);
            JSONObject plan = f.optJSONObject("ofp_plan");
            JSONObject brief = plan == null ? null : plan.optJSONObject("briefing");
            double cruiseAlt = brief == null ? Double.NaN : brief.optDouble("cruise_alt_ft", Double.NaN);
            if (Double.isNaN(cruiseAlt)) {
                java.util.regex.Matcher m = java.util.regex.Pattern
                        .compile("^FL\\s*(\\d{1,3})$", java.util.regex.Pattern.CASE_INSENSITIVE)
                        .matcher(jstr(f, "flight_level").trim());
                if (m.find()) cruiseAlt = Double.parseDouble(m.group(1)) * 100.0;
            }
            boolean hasCruiseAlt = !Double.isNaN(cruiseAlt) && cruiseAlt > 0;
            boolean atOrAboveCruise = !Double.isNaN(alt)
                    && (hasCruiseAlt ? alt >= cruiseAlt - 400 : alt >= 11000);
            if (sustainedDescent) return alt > 0 && alt < 10000 ? "Approaching" : "Descending";
            if (sustainedClimb && !atOrAboveCruise) return "Climbing";
            if (!Double.isNaN(alt) && alt < 4000) return "Approaching";
            return "Cruise";
        }
        if (ts.equals("taxi")) return "Taxiing";
        if (ts.equals("boarding") || gp.contains("boarding")) return "Boarding";
        if (ts.equals("landed")) return "Landed";
        if (!gp.isEmpty() && (gAirport.isEmpty() || gAirport.equalsIgnoreCase(origIcao))) {
            if (gp.equals("pushback")) return "Pushback";
            if (gp.equals("boarding")) return "Boarding";
            if (gp.equals("on stand") && "upcoming".equals(jstr(f, "status"))) return "Scheduled";
            if (gp.equals("refueling") || gp.equals("catering") || gp.equals("cleaning")
                    || gp.equals("de-icing") || gp.equals("services completed")) return "On stand";
        }
        if ("live".equals(jstr(f, "status"))) return "On stand";
        return "Scheduled";
    }

    private static void postFollowNotification(
            Context ctx, SharedPreferences prefs, String followId, String title, String content,
            int pct, boolean ongoing, boolean promoted, boolean ended, String sig
    ) {
        try {
            if (Build.VERSION.SDK_INT >= 33
                    && ctx.checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)
                    != android.content.pm.PackageManager.PERMISSION_GRANTED) {
                return;  // wait for the runtime permission grant, then refreshFollowNow retries
            }
            Intent open = new Intent(ctx, MainActivity.class);
            open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            PendingIntent pi = PendingIntent.getActivity(ctx, followNotifId(followId), open,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            Intent del = new Intent(ctx, FollowDismissReceiver.class);
            del.setAction("com.swissdispatch.mobile.FOLLOW_DISMISSED");
            del.putExtra("flight_id", followId);
            PendingIntent di = PendingIntent.getBroadcast(ctx, followNotifId(followId), del,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            Notification.Builder b = new Notification.Builder(ctx, CH_FOLLOW)
                    .setSmallIcon(R.drawable.ic_stat_swiss)
                    .setContentTitle(title)
                    .setContentText(content)
                    .setStyle(new Notification.BigTextStyle().bigText(title + "\n" + content))
                    .setContentIntent(pi)
                    .setDeleteIntent(di)
                    .setCategory(Notification.CATEGORY_STATUS)
                    .setOnlyAlertOnce(true)
                    .setShowWhen(false)
                    .setOngoing(ongoing)
                    .setAutoCancel(ended && !ongoing)
                    .setProgress(100, Math.max(0, Math.min(100, pct)), false);
            if (promoted) {
                try {
                    Notification.Builder.class.getMethod("setRequestPromotedOngoing", boolean.class).invoke(b, true);
                } catch (Exception ignored) {
                }
                try {
                    Notification.Builder.class.getMethod("setShortCriticalText", CharSequence.class).invoke(b, pct + "%");
                } catch (Exception ignored) {
                    try {
                        Notification.Builder.class.getMethod("setShortCriticalText", String.class).invoke(b, pct + "%");
                    } catch (Exception ignored2) {
                    }
                }
            }
            Notification n = b.build();
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            nm.notify(followNotifId(followId), n);
            prefs.edit()
                    .putInt("follow_notif_id", followNotifId(followId))
                    .putLong("follow_last_post_ms", System.currentTimeMillis())
                    .putString("follow_last_sig", sig)
                    .apply();
        } catch (Exception ignored) {
        }
    }

    static void updateFollowNotification(Context ctx, JSONObject state) {
        try {
            SharedPreferences prefs = RelayApi.prefs(ctx);
            String followId = prefs.getString("follow_flight_id", "");
            if (followId.isEmpty()) return;
            if (followId.equals(prefs.getString("follow_dismissed_id", ""))) return;
            if (state == null) return;
            JSONObject flight = null;
            JSONArray flights = state.optJSONArray("flights");
            if (flights != null) {
                for (int i = 0; i < flights.length(); i++) {
                    JSONObject f = flights.optJSONObject(i);
                    if (f != null && followId.equals(String.valueOf(f.opt("id")))) {
                        flight = f;
                        break;
                    }
                }
            }
            if (flight == null) return;
            JSONObject orig = flight.optJSONObject("origin");
            if (orig == null) orig = new JSONObject();
            JSONObject dest = flight.optJSONObject("dest");
            if (dest == null) dest = new JSONObject();
            String dep = airportCode(orig);
            String arr = airportCode(dest);
            String flt = jstr(flight, "flight_number");
            if (flt.isEmpty()) flt = "Flight";
            String callsign = jstr(flight, "callsign");
            if (callsign.isEmpty()) callsign = flt;
            JSONObject track = flight.optJSONObject("track");
            if (track == null) track = new JSONObject();
            JSONObject pos = track.optJSONObject("position");
            if (pos == null) pos = new JSONObject();
            JSONObject fc = flight.optJSONObject("forecast");
            if (fc == null) fc = new JSONObject();
            String status = jstr(flight, "status");
            String ts = jstr(track, "status").toLowerCase(Locale.US);
            boolean landed = "completed".equals(status) || "landed".equals(status)
                    || !jstr(track, "on_utc").isEmpty() || !jstr(track, "in_utc").isEmpty()
                    || ts.equals("landed") || ts.equals("in_block");
            long now = System.currentTimeMillis();
            long lastUpdate = Math.max(parseIso(jstr(track, "updated_at")), parseIso(jstr(flight, "updated_at")));
            long started = prefs.getLong("follow_started_ms", now);
            if (lastUpdate <= 0) lastUpdate = started;
            boolean lost = !landed && "live".equals(status) && now - lastUpdate > 5L * 60L * 1000L;
            double prog = flight.optDouble("progress", 0.0);
            if (Double.isNaN(prog) || Double.isInfinite(prog)) prog = 0.0;
            int pct = landed ? 100 : (int) Math.max(0, Math.min(100, Math.round(prog * 100.0)));
            String kind = landed ? "landed" : (lost ? "lost" : "active");
            String phase = landed ? "Landed" : (lost ? "Signal lost" : followPhase(flight, state));
            double etaNum = fc.optDouble("etaMs", Double.NaN);
            long etaMs = (!Double.isNaN(etaNum) && !Double.isInfinite(etaNum))
                    ? Math.round(etaNum) : parseIso(jstr(flight, "eta_utc"));
            // Match the desktop flight-details countdown: it counts down to touchdown
            // (landingMs), not to on-blocks (etaMs, which adds taxi-in).
            double landNum = fc.optDouble("landingMs", Double.NaN);
            long landMs = (!Double.isNaN(landNum) && !Double.isInfinite(landNum))
                    ? Math.round(landNum) : etaMs;
            long showMs = landMs > 0 ? landMs : etaMs;
            String destTz = jstr(dest, "tz");
            if (destTz.isEmpty()) destTz = "UTC";
            String eta = showMs > 0 ? hhmmLocal(showMs, destTz) : "N/A";
            String routeTitle = callsign + "  " + dep + " \u2192 " + arr;
            String title = routeTitle + (landed ? " \u00b7 Landed"
                    : (lost ? " \u00b7 Signal lost" : " \u00b7 " + followRemaining(showMs, now)));
            double altNum = pos.optDouble("alt_ft", Double.NaN);
            double gsNum = pos.optDouble("gs_kt", Double.NaN);
            String alt = (!Double.isNaN(altNum) && !Double.isInfinite(altNum)) ? String.valueOf(Math.round(altNum)) : "N/A";
            String speed = (!Double.isNaN(gsNum) && !Double.isInfinite(gsNum)) ? String.valueOf(Math.round(gsNum)) : "N/A";
            double remNum = fc.optDouble("remainingNm", Double.NaN);
            String remTxt = (!Double.isNaN(remNum) && !Double.isInfinite(remNum) && remNum >= 0)
                    ? String.valueOf(Math.round(remNum)) + " NM left" : "";
            String content;
            if (landed) content = "Landed";
            else if (lost) content = "Signal lost";
            else content = phase + " \u00b7 " + alt + " ft \u00b7 " + speed + " kt"
                    + (remTxt.isEmpty() ? "" : " \u00b7 " + remTxt) + " \u00b7 ETA " + eta;
            int altStep = (!Double.isNaN(altNum) && !Double.isInfinite(altNum)) ? (int) Math.round(altNum / 100.0) : -1;
            int gsStep = (!Double.isNaN(gsNum) && !Double.isInfinite(gsNum)) ? (int) Math.round(gsNum / 5.0) : -1;
            String sig = followId + "|" + kind + "|" + phase + "|" + eta + "|" + dep + "|" + arr
                    + "|" + pct + "|" + altStep + "|" + gsStep;
            long lastPost = prefs.getLong("follow_last_post_ms", 0L);
            String lastSig = prefs.getString("follow_last_sig", "");
            boolean due = !sig.equals(lastSig) || (now - lastPost >= 15000L);
            if (!due) return;
            boolean ongoing = !landed && !lost;
            postFollowNotification(ctx, prefs, followId, title, content, pct, ongoing, ongoing, landed || lost, sig);
            if (landed) {
                prefs.edit().remove("follow_flight_id").remove("follow_seed_json").apply();
            }
        } catch (Exception ignored) {
        }
    }

    // ---------- state processing ----------
    private void handleState(JSONObject state) {
        lastState = state;
        try {
            updateFollowNotification(this, state);
        } catch (Exception ignored) {
        }
        JSONArray flights = state.optJSONArray("flights");
        if (flights == null) return;
        SharedPreferences prefs = RelayApi.prefs(this);
        SharedPreferences.Editor ed = prefs.edit();
        String pair = prefs.getString("pair", "");
        String userId = prefs.getString("userId", "");
        String desktopUid = state.optString("desktop_user_id", "");
        // Always treat the first poll after the service (re)starts as a quiet prime:
        // missed alerts while battery saver had the service stopped must not all pop
        // up at once when the pilot opens the app.
        boolean first = !firstPollPrimed || !prefs.getBoolean("primed_" + pair, false);
        JSONObject gsx = state.optJSONObject("gsx");
        long now = System.currentTimeMillis();
        // Alarm switched off: drop every pending TOD alarm so nothing can ring later.
        if (!prefEnabled(this, "tod")) cancelScheduledTodAlarms(this);

        List<JSONObject> own = new ArrayList<>();
        for (int i = 0; i < flights.length(); i++) {
            JSONObject f = flights.optJSONObject(i);
            if (f == null) continue;
            if ("cancelled".equals(jstr(f, "status"))) continue;
            JSONObject pilot = f.optJSONObject("pilot");
            String pid = pilot == null ? "" : pilot.optString("id", "");
            if (!pid.isEmpty() && !userId.isEmpty() && !pid.equals(userId)) continue;
            own.add(f);
        }

        int liveOwn = 0;
        int upcomingOwn = 0;
        for (JSONObject f : own) {
            String st = jstr(f, "status");
            if ("live".equals(st)) liveOwn++;
            else if ("upcoming".equals(st)) upcomingOwn++;
        }
        lastOwnActiveCount = liveOwn + upcomingOwn;
        lastOwnHasLive = liveOwn > 0;
        lastOwnOnlyUpcoming = liveOwn == 0 && upcomingOwn > 0;

        // Idle reminder: once a day (daytime) when there are no live/upcoming own flights.
        try {
            java.util.Calendar calIdle = java.util.Calendar.getInstance();
            int hourIdle = calIdle.get(java.util.Calendar.HOUR_OF_DAY);
            String todayIdle = localDay(now);
            String idleKey = "idle:" + todayIdle;
            if (prefEnabled(this, "idle") && liveOwn == 0 && upcomingOwn == 0
                    && hourIdle >= 8 && hourIdle < 22
                    && !prefs.getBoolean("fired:" + idleKey, false)) {
                String[] msgs = {
                        "Where are we going, captain?",
                        "Time to fly!",
                        "No flights on the board - where to next, captain?",
                        "The cockpit is ready - time to fly!"
                };
                String msg = msgs[Math.abs(calIdle.get(java.util.Calendar.DAY_OF_YEAR)) % msgs.length];
                sendAlert(idleKey, msg,
                        "No live or upcoming flights in your schedule - file a flight when you're ready.", "idle");
                markFired(ed, idleKey);
            }
        } catch (Exception ignored) {
        }

        // Daily digest around 08:00 local time.
        try {
            java.util.Calendar cal = java.util.Calendar.getInstance();
            String today = localDay(now);
            int digestHour = digestHour(this);
            String digestKey = "digest:" + today + ":" + digestHour;
            if (prefEnabled(this, "digest") && cal.get(java.util.Calendar.HOUR_OF_DAY) >= digestHour && !prefs.getBoolean("fired:" + digestKey, false)) {
                List<JSONObject> todays = new ArrayList<>();
                for (JSONObject f : own) {
                    long etd = parseIso(jstr(f, "etd_utc"));
                    if (etd > 0 && localDay(etd).equals(today)) todays.add(f);
                }
                if (!todays.isEmpty()) {
                    todays.sort((a, b) -> Long.compare(parseIso(a.optString("etd_utc", "")), parseIso(b.optString("etd_utc", ""))));
                    StringBuilder body = new StringBuilder();
                    int shown = Math.min(3, todays.size());
                    int block = 0;
                    for (int i = 0; i < todays.size(); i++) {
                        JSONObject f = todays.get(i);
                        block += f.optInt("block_min", 0);
                        if (i < shown) {
                            if (body.length() > 0) body.append(" · ");
                            body.append(f.optString("flight_number", "Flight"))
                                    .append(" at ").append(hhmmZ(parseIso(jstr(f, "etd_utc"))))
                                    .append(" from ").append(airportCode(f.optJSONObject("origin")))
                                    .append(" to ").append(airportCode(f.optJSONObject("dest")));
                        }
                    }
                    if (todays.size() > 3) body.append(" · +").append(todays.size() - 3).append(" more");
                    if (block > 0) body.append(String.format(Locale.US, " · %dh %02dm block", block / 60, block % 60));
                    if (!first) {
                        sendAlert(digestKey, "Today's flights - " + todays.size() + " scheduled", body.toString(), "digest");
                    }
                    markFired(ed, digestKey);
                }
            }
        } catch (Exception ignored) {
        }

        List<JSONObject> allFlights = new ArrayList<>();
        for (int i = 0; i < flights.length(); i++) {
            JSONObject f = flights.optJSONObject(i);
            if (f != null) allFlights.add(f);
        }
        // Own flights plus the followed flight (which may be another pilot's shared flight).
        List<JSONObject> watchFlights = new ArrayList<>(own);
        String followId = prefs.getString("follow_flight_id", "");
        if (!followId.isEmpty()) {
            boolean already = false;
            for (JSONObject f : watchFlights) {
                if (f != null && followId.equals(String.valueOf(f.opt("id")))) { already = true; break; }
            }
            if (!already) {
                for (JSONObject f : allFlights) {
                    if (f != null && followId.equals(String.valueOf(f.opt("id")))
                            && !"cancelled".equals(jstr(f, "status"))) {
                        watchFlights.add(f);
                        break;
                    }
                }
            }
        }
        String gsxTargetId = gsxTargetFlightId(own, gsx, now, userId);
        for (JSONObject f : watchFlights) {
            try {
                JSONObject flightGsx = (gsx != null && gsxTargetId != null
                        && gsxTargetId.equals(String.valueOf(f.opt("id")))) ? gsx : null;
                processFlight(f, flightGsx, prefs, ed, first, now, allFlights);
            } catch (Exception ignored) {
            }
        }
        firstPollPrimed = true;
        if (first) ed.putBoolean("primed_" + pair, true);
        ed.apply();
    }

    // ---------- departure-card operational status helpers ----------
    private static double opsMilestoneMin(JSONObject f, String code, double fallback) {
        JSONArray ms = f.optJSONArray("milestones");
        if (ms == null) return fallback;
        for (int i = 0; i < ms.length(); i++) {
            JSONObject m = ms.optJSONObject(i);
            if (m != null && code.equalsIgnoreCase(m.optString("code", ""))) {
                return m.optDouble("offset_min", fallback);
            }
        }
        return fallback;
    }

    private static boolean opsLeftPhase(String p) {
        return "pushback".equals(p) || "push-back".equals(p) || "taxiing".equals(p) || "taxi".equals(p)
                || "airborne".equals(p) || "departing".equals(p) || "cruising".equals(p)
                || "landing".equals(p) || "on blocks".equals(p) || "in_block".equals(p) || "landed".equals(p);
    }

    private static JSONObject opsStatus(String kind, String key, String caption, String label, String service) throws Exception {
        JSONObject o = new JSONObject();
        o.put("kind", kind);
        o.put("key", key);
        o.put("caption", caption);
        o.put("label", label);
        o.put("service", service);
        return o;
    }

    private static JSONObject opsServiceStatus(JSONObject f, JSONObject gsx) throws Exception {
        if (gsx == null || !gsx.optBoolean("available", false)) return null;
        if (gsx.has("running") && !gsx.optBoolean("running", true)) return null;
        String phase = gsx.optString("phase", "").trim().toLowerCase(Locale.US);
        if (opsLeftPhase(phase)) return null;
        String gap = "";
        JSONObject gAp = gsx.optJSONObject("airport");
        if (gAp != null) gap = gAp.optString("icao", "");
        else gap = gsx.optString("airport", "");
        JSONObject origAp = f.optJSONObject("origin");
        String origIcao = origAp == null ? "" : origAp.optString("icao", "");
        if (!gap.isEmpty() && !origIcao.isEmpty() && !gap.equalsIgnoreCase(origIcao)) return null;
        String[] order = {"Refueling", "DeIce", "Catering", "Cleaning", "Lavatory", "Water", "GPU"};
        ArrayList<String> active = new ArrayList<>();
        JSONArray services = gsx.optJSONArray("services");
        if (services != null) {
            for (int i = 0; i < services.length(); i++) {
                JSONObject s = services.optJSONObject(i);
                if (s == null) continue;
                String st = s.optString("state", "").trim().toLowerCase(Locale.US);
                boolean on = s.optBoolean("active", false) || "requested".equals(st)
                        || "in progress".equals(st) || "completing".equals(st);
                if (!on) continue;
                String sid = s.optString("id", "");
                String name = s.optString("name", "");
                if (!sid.isEmpty() && java.util.Arrays.asList(order).contains(sid) && !active.contains(sid)) active.add(sid);
                if (!name.isEmpty() && java.util.Arrays.asList(order).contains(name) && !active.contains(name)) active.add(name);
            }
        }
        String picked = null;
        for (String id : order) {
            if (active.contains(id)) { picked = id; break; }
        }
        if (picked == null) {
            if (phase.contains("refuel")) picked = "Refueling";
            else if (phase.contains("de-ic") || phase.contains("deic")) picked = "DeIce";
            else if (phase.contains("cater")) picked = "Catering";
            else if (phase.contains("clean")) picked = "Cleaning";
            else if (phase.contains("lav")) picked = "Lavatory";
            else if (phase.contains("water")) picked = "Water";
            else if (phase.contains("gpu")) picked = "GPU";
            else if (phase.contains("jetway") || phase.contains("stairs")) {
                return opsStatus("ops_services", "services", "GSX", "GROUND SERVICES", "Ground services");
            } else {
                return null;
            }
        }
        if ("Refueling".equals(picked)) return opsStatus("ops_refuel", "refueling", "GSX", "REFUELING", "Refueling");
        if ("DeIce".equals(picked)) return opsStatus("ops_services", "deice", "GSX", "DE-ICING", "De-icing");
        if ("Catering".equals(picked)) return opsStatus("ops_services", "catering", "GSX", "CATERING", "Catering");
        if ("Cleaning".equals(picked)) return opsStatus("ops_services", "cleaning", "GSX", "CLEANING", "Cleaning");
        if ("Lavatory".equals(picked)) return opsStatus("ops_services", "lavatory", "GSX", "LAVATORY", "Lavatory");
        if ("Water".equals(picked)) return opsStatus("ops_services", "water", "GSX", "WATER", "Water");
        return opsStatus("ops_services", "gpu", "GSX", "GPU", "GPU");
    }

    private static JSONObject opsStatusFor(JSONObject f, JSONObject gsx, long now) throws Exception {
        String status = jstr(f, "status");
        if ("completed".equals(status) || "cancelled".equals(status) || "diverted".equals(status)) return null;
        JSONObject t = f.optJSONObject("track");
        if (t == null) t = new JSONObject();
        if (!t.optString("out_utc", "").isEmpty() || !t.optString("off_utc", "").isEmpty()
                || !t.optString("on_utc", "").isEmpty() || !t.optString("in_utc", "").isEmpty()) return null;
        if (opsLeftPhase(t.optString("status", "").trim().toLowerCase(Locale.US))) return null;
        String gphase = gsx == null ? "" : gsx.optString("phase", "").trim().toLowerCase(Locale.US);
        if (opsLeftPhase(gphase)) return null;
        long etd = parseIso(jstr(f, "etd_utc"));
        if (etd <= 0) return null;
        double ofp = opsMilestoneMin(f, "OFP", -60);
        double board = opsMilestoneMin(f, "BOARD", -35);
        double close = opsMilestoneMin(f, "CLOSE", -10);
        long goGate = etd + (long) (ofp * 60000.0);
        long boardStart = etd + (long) (board * 60000.0);
        long gateClose = etd + (long) (close * 60000.0);
        if (gateClose <= boardStart) gateClose = boardStart + 60000L;
        long lastCallStart = Math.max(boardStart + 60000L, gateClose - 3 * 60000L);
        JSONObject ac = f.optJSONObject("aircraft");
        String cat = ac == null ? "" : ac.optString("category", "").toLowerCase(Locale.US);
        String type = ac == null ? "" : ac.optString("type_icao", ac.optString("type_name", "")).toUpperCase(Locale.US);
        boolean inter = "heavy".equals(cat) || "widebody".equals(cat) || "super".equals(cat)
                || type.matches("^(A33|A34|A35|A38|B74|B76|B77|B78).*")
                || f.optDouble("block_min", 0) >= 300;
        String[] stages = inter
                ? new String[]{"Pre-boarding", "Group 1", "Group 2", "Group 3", "Group 4", "Group 5", "Group 6"}
                : new String[]{"Pre-boarding", "Group 1", "Group 2", "Group 3", "Group 4", "Group 5"};
        if (now < goGate) return null;
        if (now < boardStart) {
            JSONObject svc = opsServiceStatus(f, gsx);
            if (svc != null) {
                svc.put("board_start", boardStart);
                svc.put("gate_close", gateClose);
                return svc;
            }
            if (gphase.contains("boarding")) {
                JSONObject o = opsStatus("ops_boarding", "boarding", "BOARDING", stages[0].toUpperCase(Locale.US), stages[0]);
                o.put("stage", 0);
                o.put("group", stages[0]);
                o.put("board_start", boardStart);
                o.put("gate_close", gateClose);
                return o;
            }
            JSONObject o = opsStatus("ops_gate", "go_to_gate", "STATUS", "GO TO GATE", "");
            o.put("board_start", boardStart);
            o.put("gate_close", gateClose);
            return o;
        }
        if (now < lastCallStart) {
            double span = Math.max(1.0, (double) (lastCallStart - boardStart));
            double frac = Math.max(0.0, Math.min(0.999999, (double) (now - boardStart) / span));
            int idx = Math.min(stages.length - 1, (int) (frac * stages.length));
            JSONObject o = opsStatus("ops_boarding", "boarding", "BOARDING", stages[idx].toUpperCase(Locale.US), stages[idx]);
            o.put("stage", idx);
            o.put("group", stages[idx]);
            o.put("gate_close", gateClose);
            return o;
        }
        if (now < gateClose) {
            JSONObject o = opsStatus("ops_lastcall", "last_call", "BOARDING", "LAST CALL", "");
            o.put("gate_close", gateClose);
            return o;
        }
        JSONObject o = opsStatus("ops_gateclosed", "gate_closed", "STATUS", "GATE CLOSED", "");
        o.put("gate_close", gateClose);
        return o;
    }

    /** The single own flight GSX belongs to (live / nearest at the GSX airport, gate match preferred). */
    private static String gsxTargetFlightId(List<JSONObject> flights, JSONObject gsx, long now, String userId) {
        if (gsx == null || !gsx.optBoolean("available", false)) return null;
        JSONObject airport = gsx.optJSONObject("airport");
        String gsxAp = airport == null ? "" : airport.optString("icao", "").trim().toUpperCase(Locale.US);
        String gsxGate = gsx.optString("gate", "").replaceAll("[^A-Za-z0-9]", "").toUpperCase(Locale.US);
        String bestId = null;
        int bestLive = 2, bestGate = 2;
        long bestDiff = Long.MAX_VALUE;
        for (JSONObject sf : flights) {
            if (sf == null) continue;
            String status = sf.optString("status", "");
            if ("cancelled".equals(status) || "completed".equals(status)) continue;
            JSONObject pilot = sf.optJSONObject("pilot");
            String pid = pilot == null ? "" : pilot.optString("id", "");
            if (!userId.isEmpty() && !pid.isEmpty() && !pid.equals(userId)) continue;
            JSONObject track = sf.optJSONObject("track");
            if (track == null) track = new JSONObject();
            String ts = track.optString("status", "").toLowerCase(Locale.US);
            boolean landed = !jstr(track, "on_utc").isEmpty() || !jstr(track, "in_utc").isEmpty()
                    || "landed".equals(ts) || "in_block".equals(ts);
            JSONObject ap = sf.optJSONObject(landed ? "dest" : "origin");
            String sfAp = ap == null ? "" : ap.optString("icao", "").trim().toUpperCase(Locale.US);
            if (!gsxAp.isEmpty() && !sfAp.equals(gsxAp)) continue;
            int live = "live".equals(status) ? 0 : 1;
            int gateRank = 1;
            if (!gsxGate.isEmpty()) {
                JSONObject gates = sf.optJSONObject("gates");
                String gate = gates == null ? "" : gates.optString(landed ? "arrival" : "departure", "")
                        .replaceAll("[^A-Za-z0-9]", "").toUpperCase(Locale.US);
                if (!gate.isEmpty() && gate.equals(gsxGate)) gateRank = 0;
            }
            long etd = parseIso(jstr(sf, "etd_utc"));
            long diff = etd > 0 ? Math.abs(etd - now) : Long.MAX_VALUE;
            boolean better = bestId == null || live < bestLive
                    || (live == bestLive && gateRank < bestGate)
                    || (live == bestLive && gateRank == bestGate && diff < bestDiff);
            if (better) {
                bestId = String.valueOf(sf.opt("id"));
                bestLive = live;
                bestGate = gateRank;
                bestDiff = diff;
            }
        }
        return bestId;
    }

    private void processGateAlerts(JSONObject f, SharedPreferences prefs,
                                   SharedPreferences.Editor ed, boolean first) {
        if (!prefEnabled(this, "gate")) return;
        String status = jstr(f, "status");
        if (!"upcoming".equals(status) && !"live".equals(status)) return;
        String fid = String.valueOf(f.opt("id"));
        String flt = jstr(f, "flight_number");
        if (flt.isEmpty()) flt = "Flight";
        String origin = airportCode(f.optJSONObject("origin"));
        String dest = airportCode(f.optJSONObject("dest"));
        JSONObject gates = f.optJSONObject("gates");
        if (gates == null) gates = new JSONObject();
        String depGate = jstr(gates, "departure");
        String arrGate = jstr(gates, "arrival");
        String pair = prefs.getString("pair", "");
        boolean previouslyPrimed = !pair.isEmpty() && prefs.getBoolean("primed_" + pair, false);
        String[][] gatePairs = {{"departure", depGate, origin}, {"arrival", arrGate, dest}};
        for (String[] gp : gatePairs) {
            String side = gp[0], gate = gp[1], ap = gp[2];
            if (gate.isEmpty()) continue;
            String seenKey = "gate_seen:" + fid + ":" + side;
            String prev = prefs.getString(seenKey, "");
            if (prev.equalsIgnoreCase(gate)) continue;
            String key = "gate:" + side + ":" + fid + ":" + gate;
            boolean canSend = prev.isEmpty() ? !first : (!first || previouslyPrimed);
            if (canSend && !prefs.getBoolean("fired:" + key, false)) {
                if (prev.isEmpty()) {
                    sendAlert(key, "Gate assigned",
                            "Flight " + flt + " has been assigned gate " + gate + " in " + ap + ".", "gate");
                } else {
                    sendAlert(key, "Gate changed",
                            "The gate for flight " + flt + " has changed. The new gate is gate " + gate + ".", "gate");
                }
            }
            markFired(ed, key);
            ed.putString(seenKey, gate);
        }
    }

    private void processFlight(JSONObject f, JSONObject gsx, SharedPreferences prefs,
                               SharedPreferences.Editor ed, boolean first, long now,
                               List<JSONObject> allFlights) throws Exception {
        String fid = String.valueOf(f.opt("id"));
        String status = jstr(f, "status");
        String flt = f.optString("flight_number", "Flight");
        String origin = airportCode(f.optJSONObject("origin"));
        String dest = airportCode(f.optJSONObject("dest"));
        String originCity = airportCity(f.optJSONObject("origin"), origin);
        String destCity = airportCity(f.optJSONObject("dest"), dest);
        String etdStr = jstr(f, "etd_utc");
        long etdMs = parseIso(etdStr);
        JSONObject track = f.optJSONObject("track");
        JSONObject fc = f.optJSONObject("forecast");
        JSONObject gates = f.optJSONObject("gates");
        JSONObject timing = f.optJSONObject("timing");
        if (track == null) track = new JSONObject();
        if (fc == null) fc = new JSONObject();
        if (gates == null) gates = new JSONObject();
        if (timing == null) timing = new JSONObject();
        String offUtc = jstr(track, "off_utc");
        String onUtc = jstr(track, "on_utc");
        String inUtc = jstr(track, "in_utc");
        long etaMs = fc.optLong("etaMs", parseIso(jstr(f, "eta_utc")));
        long todMs = fc.optLong("todMs", 0L);
        boolean airborne = fc.optBoolean("airborne", false);
        boolean todPassed = fc.optBoolean("todPassed", false);
        boolean completed = "completed".equals(status) || fc.optBoolean("completed", false);
        String depGate = jstr(gates, "departure");
        String arrGate = jstr(gates, "arrival");

        // Terminal handling first: a landed/completed flight only gets its single recent
        // landing alert (if any) and never gate/delay/departure alerts afterwards.
        String trackStatus = jstr(track, "status").toLowerCase(Locale.US);
        boolean stillAirborne = "live".equals(status) && fc.optBoolean("airborne", false)
                && onUtc.isEmpty() && inUtc.isEmpty();
        boolean landedNow = !stillAirborne && (completed || "landed".equals(status)
                || !onUtc.isEmpty() || !inUtc.isEmpty()
                || trackStatus.equals("landed") || trackStatus.equals("in_block"));
        if (landedNow) {
            if (prefEnabled(this, "landing")) {
                String legacyAnchor = !onUtc.isEmpty() ? onUtc : jstr(f, "eta_utc");
                String key = "landed:" + fid + ":" + legacyAnchor;
                String altAnchor = !onUtc.isEmpty() ? onUtc : (!inUtc.isEmpty() ? inUtc : jstr(f, "eta_utc"));
                String legacyAltKey = "landed:" + fid + ":" + altAnchor;
                long eventMs = parseIso(onUtc);
                if (eventMs <= 0) eventMs = parseIso(inUtc);
                if (eventMs <= 0) eventMs = parseIso(jstr(track, "updated_at"));
                if (eventMs <= 0) eventMs = parseIso(jstr(f, "eta_utc"));
                boolean recent = eventMs > 0 && now - eventMs <= 3L * 3600L * 1000L
                        && eventMs <= now + 10L * 60L * 1000L;
                if (!prefs.getBoolean("fired:" + key, false) && !prefs.getBoolean("fired:" + legacyAltKey, false)) {
                    // Landing is a terminal event: send it even on the first poll after the
                    // service restarts, as long as the touchdown is recent.
                    if (recent) {
                        sendAlert(key, "Flight " + flt + " has landed", "Flight " + flt + " from " + origin + " to " + dest
                                + " has landed, flight will park at gate " + (arrGate.isEmpty() ? "N/A" : arrGate) + ".", "landing");
                    }
                    markFired(ed, key);
                }
            }
            if ("live".equals(status)) processGateAlerts(f, prefs, ed, first);
            return;
        }

        // 1) Future pre-flight reminders (multiple selectable lead times before ETD).
        if (prefEnabled(this, "departure") && ("upcoming".equals(status) || "live".equals(status)) && offUtc.isEmpty() && etdMs > 0) {
            int[] thresholds = preflightTimes(this);
            for (int i = 0; i < thresholds.length; i++) {
                int t = thresholds[i];
                int variantIndex = thresholds.length - 1 - i; // descending rank, matches desktop wording order
                long at = etdMs - t * 60000L;
                String schedKey = "sched:dep:" + fid + ":" + t + ":" + etdStr;
                if (at > now + 5000L && !prefs.getBoolean(schedKey, false)) {
                    JSONObject info = new JSONObject();
                    info.put("key", schedKey);
                    info.put("fired_key", "dep:" + fid + ":" + t + ":" + etdStr);
                    info.put("flight_id", f.opt("id"));
                    info.put("type", "departure");
                    info.put("threshold", t);
                    info.put("variant_index", variantIndex);
                    info.put("flight_number", flt);
                    info.put("origin", origin);
                    info.put("dest", dest);
                    info.put("origin_city", originCity);
                    info.put("dest_city", destCity);
                    info.put("etd_ms", etdMs);
                    info.put("dep_gate", depGate);
                    scheduleAlarm(this, at, "departure", info);
                    ed.putBoolean(schedKey, true);
                }
            }
            // Catch-up reminder when the service was offline at the threshold.
            double mins = (etdMs - now) / 60000.0;
            int chosen = 0;
            int chosenIdx = -1;
            for (int i = 0; i < thresholds.length; i++) {
                int t = thresholds[i];
                if (mins >= 0 && mins <= t) { chosen = t; chosenIdx = i; break; }
            }
            if (chosen > 0) {
                String firedKey = "dep:" + fid + ":" + chosen + ":" + etdStr;
                long alarmAt = etdMs - chosen * 60000L;
                // Only catch up if the exact alarm time was missed by more than ~90 seconds;
                // otherwise the native alarm receiver handles it without duplication.
                if (!first && now > alarmAt + 90000L && !prefs.getBoolean("fired:" + firedKey, false)) {
                    int variantIndex = thresholds.length - 1 - Math.max(0, chosenIdx);
                    String[] msg = buildPreflightNotification(flt, originCity, destCity, depGate, mins, variantIndex);
                    sendAlert(firedKey, msg[0], msg[1], "departure");
                    markFired(ed, firedKey);
                }
            }
        }

        // 2) Exact TOD alarm (native AlarmManager + full-screen alarm).
        if (prefEnabled(this, "tod") && "live".equals(status) && airborne && !todPassed && todMs > now + 5000L) {
            String schedKey = "sched:tod:" + fid;
            long prev = prefs.getLong(schedKey, 0L);
            if (Math.abs(prev - todMs) > 60000L) {
                JSONObject info = new JSONObject();
                info.put("key", "tod:" + fid);
                info.put("flight_id", f.opt("id"));
                info.put("type", "tod");
                info.put("flight_number", flt);
                info.put("origin", origin);
                info.put("dest", dest);
                scheduleAlarm(this, todMs, "tod", info);
                ed.putLong(schedKey, todMs);
            }
        } else if (!("live".equals(status) && airborne) || "completed".equals(status) || "cancelled".equals(status)) {
            // Flight no longer airborne: cancel any pending TOD alarm. When TOD has simply
            // passed, keep a snoozed alarm scheduled by AlarmActivity untouched.
            long prev = prefs.getLong("sched:tod:" + fid, 0L);
            if (prev != 0L) {
                JSONObject info = new JSONObject();
                info.put("key", "tod:" + fid);
                cancelAlarm(this, "tod", info);
                ed.remove("sched:tod:" + fid);
            }
        }

        // 3) Heads-up before TOD (configurable distance).
        double distTod = fc.optDouble("distToTodNm", Double.NaN);
        int todNm = tod10Nm(this);
        if (prefEnabled(this, "tod10") && !first && "live".equals(status) && airborne && !todPassed
                && !Double.isNaN(distTod) && distTod > 0.5 && distTod <= todNm) {
            String key = "tod10:" + fid + ":" + offUtc + ":" + todNm;
            if (!prefs.getBoolean("fired:" + key, false)) {
                String body = "Flight " + flt + " from " + origin + " to " + dest
                        + " - You will arrive at " + dest + " at " + hhmmZ(etaMs)
                        + ". At the TOD, tap to pause the flight.";
                sendAlert(key, todNm + " NM from TOD", body, "tod10");
                markFired(ed, key);
            }
        }

        // 4) GSX boarding / pushback.
        if (prefEnabled(this, "boarding") && gsx != null && gsx.optBoolean("available", false) && ("upcoming".equals(status) || "live".equals(status))
                && offUtc.isEmpty()) {
            String phase = gsx.optString("phase", "").toLowerCase(Locale.US);
            JSONObject gsxAp = gsx.optJSONObject("airport");
            String gap = gsxAp == null ? "" : gsxAp.optString("icao", "");
            JSONObject origAp = f.optJSONObject("origin");
            String origIcao = origAp == null ? "" : origAp.optString("icao", "");
            if (gap.isEmpty() || origIcao.isEmpty() || gap.equalsIgnoreCase(origIcao)) {
                if (phase.contains("boarding") && !first) {
                    String key = "boarding:" + fid + ":" + etdStr;
                    if (!prefs.getBoolean("fired:" + key, false)) {
                        sendAlert(key, "Boarding started", "Flight " + flt + " from " + origin + " to " + dest
                                + " - boarding at gate " + (depGate.isEmpty() ? "N/A" : depGate)
                                + ". ETD " + hhmmZ(etdMs) + ".", "boarding");
                        markFired(ed, key);
                    }
                }
                if ((phase.contains("pushback") || phase.contains("push-back")) && !first) {
                    // Same dedupe key as the departure-card Gate closed status: one Gate closed alert.
                    String key = "ops:gate_closed:" + fid + ":" + etdStr;
                    if (!prefs.getBoolean("fired:" + key, false)) {
                        sendAlert(key, "Gate closed - " + flt, "Flight " + flt + " from " + origin + " to " + dest
                                + " - gate " + (depGate.isEmpty() ? "N/A" : depGate)
                                + " closed; doors closed and pushback is starting.", "ops_gateclosed");
                        markFired(ed, key);
                    }
                }
            }
        }

        // 4b) Departure-card operational statuses: go to gate, GSX refueling/services,
        // SWISS boarding groups (ordered by boarding time remaining), last call, gate closed.
        // They disappear once off-blocks is reported.
        if (!first && ("upcoming".equals(status) || "live".equals(status)) && offUtc.isEmpty()) {
            try {
                JSONObject ops = opsStatusFor(f, gsx, now);
                if (ops != null) {
                    String kind = ops.optString("kind", "");
                    boolean gateReady = !"ops_gate".equals(kind) || !depGate.isEmpty();
                    if (gateReady && ("ops_gate".equals(kind) || "ops_lastcall".equals(kind) || "ops_gateclosed".equals(kind))) {
                        String opKey = "ops:" + ops.optString("key", "") + ":" + fid + ":" + etdStr;
                        if (prefEnabled(this, kind) && !prefs.getBoolean("fired:" + opKey, false)) {
                            String gateTxt = depGate.isEmpty() ? "N/A" : depGate;
                            String base = "Flight " + flt + " from " + origin + " to " + dest;
                            String title;
                            String body;
                            if ("ops_gate".equals(kind)) {
                                title = "Go to gate";
                                body = base + " - Your flight is departing soon! Please head over to gate " + gateTxt + ".";
                            } else if ("ops_lastcall".equals(kind)) {
                                title = "Last call - boarding closing";
                                body = base + " - final boarding call at gate " + gateTxt + "; gate closes "
                                        + hhmmZ(ops.optLong("gate_close", 0L)) + ".";
                            } else {
                                title = "Gate closed - " + flt;
                                body = base + " - gate " + gateTxt + " closed at "
                                        + hhmmZ(ops.optLong("gate_close", 0L)) + "; waiting for pushback.";
                            }
                            sendAlert(opKey, title, body, kind);
                            markFired(ed, opKey);
                        }
                    }
                }
            } catch (Exception ignored) {
            }
        }

        // 5) Flight departed (wheels up).
        if (prefEnabled(this, "takeoff") && "live".equals(status) && !offUtc.isEmpty()) {
            String key = "takeoff:" + fid + ":" + offUtc;
            if (!prefs.getBoolean("fired:" + key, false)) {
                if (!first) {
                    String body = "Flight " + flt + " from " + origin + " to " + dest + " - ETA " + hhmmZ(etaMs)
                            + (todMs > 0 ? " - TOD " + hhmmZ(todMs) : "") + ". Live tracking is active.";
                    sendAlert(key, "Flight departed", body, "takeoff");
                }
                markFired(ed, key);
            }
        }

        // 8) Gate assigned / changed (also while live and deboarding at the stand).
        processGateAlerts(f, prefs, ed, first);

        // 9) Delays above the chosen threshold (passenger wording).
        double delay = timing.optDouble("delay_min", Double.NaN);
        int delayThreshold = delayMinute(this);
        if (prefEnabled(this, "delay") && !first && ("upcoming".equals(status) || "live".equals(status)) && !Double.isNaN(delay) && delay >= delayThreshold) {
            int d = (int) Math.round(delay);
            // Stable per filed schedule/threshold so a moving live delay value or
            // coordinated ETD drift does not re-fire every few seconds during climb.
            String filedAnchor = jstr(f, "filed_etd_utc");
            if (filedAnchor.isEmpty()) filedAnchor = etdStr;
            String key = "delay:" + fid + ":" + filedAnchor + ":" + delayThreshold;
            String stateKey = "delay_last:" + fid + ":" + filedAnchor + ":" + delayThreshold;
            boolean alreadyFired = prefs.getBoolean("fired:" + key, false);
            int lastDelay = prefs.getInt(stateKey, -1);
            boolean shouldSend = !alreadyFired;
            if (!shouldSend) {
                if (lastDelay < 0) lastDelay = d;  // legacy dedupe entry
                else if (d >= lastDelay + 30) shouldSend = true;  // controlled worsening follow-up
            }
            if (shouldSend) {
                String timingCode = timing.optString("code", "").toLowerCase(Locale.US);
                boolean late = "late".equals(timingCode) || d >= 45;
                long msgEtaMs = offUtc.isEmpty() ? parseIso(jstr(f, "eta_utc")) : etaMs;
                if (msgEtaMs <= 0) msgEtaMs = etaMs;
                JSONObject destAp = f.optJSONObject("dest");
                String destTz = destAp == null ? "" : destAp.optString("tz", "");
                String etaMsg = etaMessage(msgEtaMs, destTz);
                String route = "Flight " + flt + " from " + origin + " to " + dest;
                String title = "Flight " + flt + (late ? " late" : " delayed");
                String lead;
                String body;
                if (late) {
                    lead = route + (offUtc.isEmpty() ? " will be late by approximately "
                            : " is late by approximately ") + d + " minutes.";
                    body = lead + " The new estimated time of arrival (ETA) is " + etaMsg + ". "
                            + "We apologize for the inconvenience. For passengers with connections, "
                            + "please check the SWISS App for more information. In case of tight "
                            + "connections, free rebookings will be available.";
                } else {
                    lead = route + (offUtc.isEmpty() ? " will have a delay of approximately "
                            : " has a delay of approximately ") + d + " minutes.";
                    body = lead + " The new estimated time of arrival (ETA) is " + etaMsg + ". "
                            + "We apologize for the inconvenience. For passengers with a connection flight, "
                            + "please check the SWISS App for more information regarding connections.";
                }
                sendAlert(key, title, body, "delay");
                markFired(ed, key);
                ed.putInt(stateKey, d);
            }
        }

        // 10) Aircraft rotation: earlier flight on the same registration is running late.
        JSONObject acObj = f.optJSONObject("aircraft");
        String reg = acObj == null ? "" : acObj.optString("reg", "");
        if (prefEnabled(this, "aircraft") && !first && !reg.isEmpty() && etdMs > 0
                && ("upcoming".equals(status) || "live".equals(status))) {
            JSONObject prev = null;
            long bestEtd = Long.MIN_VALUE;
            for (JSONObject o : allFlights) {
                if (o == null || o == f) continue;
                if (String.valueOf(o.opt("id")).equals(fid)) continue;
                if ("cancelled".equals(o.optString("status", ""))) continue;
                JSONObject oac = o.optJSONObject("aircraft");
                String oreg = oac == null ? "" : oac.optString("reg", "");
                if (!reg.equalsIgnoreCase(oreg)) continue;
                long oetd = parseIso(o.optString("etd_utc", ""));
                if (oetd <= 0 || oetd >= etdMs) continue;
                if (oetd > bestEtd) { bestEtd = oetd; prev = o; }
            }
            if (prev != null) {
                JSONObject pt = prev.optJSONObject("timing");
                double pd = pt == null ? Double.NaN : pt.optDouble("delay_min", Double.NaN);
                int acMin = aircraftMinute(this);
                if (!Double.isNaN(pd) && pd >= acMin) {
                    int d = (int) Math.round(pd);
                    String prevEtd = prev.optString("etd_utc", "");
                    String key = "aircraft:" + fid + ":" + prev.opt("id") + ":" + prevEtd + ":" + acMin;
                    if (!prefs.getBoolean("fired:" + key, false)) {
                        String amount = fmtDelayAmount(pd);
                        sendAlert(key, reg + " running late",
                                reg + " is running late and will have a delay of about " + amount + ". "
                                + "The next flight operating as " + flt + " to " + dest + " with ETD "
                                + hhmmZ(etdMs) + " may be affected.", "aircraft");
                        markFired(ed, key);
                    }
                }
            }
        }
    }
}
