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
import android.view.View;
import android.widget.RemoteViews;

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
    static final String CH_FOLLOW = "lx_follow";
    private static final int SERVICE_NOTIF_ID = 1001;
    private static final int FOLLOW_NOTIF_ID = 1002;
    private static volatile JSONObject lastState = null;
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
        if (batterySaverEnabled(this) && !MainActivity.isAppVisible()) {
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
            executor.scheduleWithFixedDelay(this::pollOnce, 0, 10, TimeUnit.SECONDS);
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        scheduled = false;
        cancelFollow(this);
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
            "departure", "boarding", "takeoff", "tod10", "tod", "approach", "landing", "gate", "delay", "digest", "aircraft", "idle"
    };

    static final String[] INT_PREF_KEYS = {
            "departure_min", "tod10_nm", "approach_min", "delay_min", "digest_hour", "aircraft_min"
    };

    static final int[] INT_PREF_DEFAULTS = {0, 10, 20, 15, 8, 15};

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

    static int tod10Nm(Context ctx) {
        int v = intPref(ctx, "tod10_nm", 10);
        for (int allowed : new int[]{30, 20, 15, 10, 5}) if (v == allowed) return v;
        return 10;
    }

    static int approachMinute(Context ctx) {
        int v = intPref(ctx, "approach_min", 20);
        for (int allowed : new int[]{30, 25, 20, 15, 10, 5}) if (v == allowed) return v;
        return 20;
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

    /** Dynamic channel id matching the currently chosen sound + vibration preference. */
    static String channelFor(Context ctx, boolean alarm) {
        Uri sound = soundUriForKey(ctx, alarm ? "alarm_sound_uri" : "alert_sound_uri",
                alarm ? RingtoneManager.TYPE_ALARM : RingtoneManager.TYPE_NOTIFICATION);
        String prefix = alarm ? "lx_alarm_" : "lx_alerts_";
        String hash = sound == null ? "silent" : String.valueOf(sound.toString().hashCode());
        if (vibrationEnabled(ctx)) hash += "_v"; else hash += "_nv";
        String id = prefix + hash;
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null && nm.getNotificationChannel(id) == null) {
                NotificationChannel ch = new NotificationChannel(
                        id, alarm ? "TOD alarm" : "Flight alerts", NotificationManager.IMPORTANCE_HIGH);
                ch.setDescription(alarm ? "Full-screen wake-up alarm at top of descent." : "Flight notifications and reminders.");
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
                CH_FOLLOW, "Followed flight", NotificationManager.IMPORTANCE_LOW);
        follow.setDescription("Live progress notification for a flight you follow on the map.");
        follow.setShowBadge(false);
        nm.createNotificationChannel(follow);
        // Create the currently selected customizable alert/alarm channels.
        channelFor(ctx, false);
        channelFor(ctx, true);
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

    private void pollOnce() {
        if (batterySaverEnabled(this) && !MainActivity.isAppVisible()) {
            stopSelf();
            return;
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
            if (batterySaverEnabled(this) && lastOwnOnlyUpcoming && !lastOwnHasLive
                    && lastStateFetchAt > 0 && nowMs - lastStateFetchAt < 60000L) {
                return;
            }
            JSONObject state = RelayApi.fetchState(this);
            lastStateFetchAt = System.currentTimeMillis();
            if (state != null) {
                handleState(state);
                lastStateFlights = state.optJSONArray("flights") == null ? 0 : state.optJSONArray("flights").length();
                lastPollError = "";
                if (batterySaverEnabled(this) && lastOwnActiveCount == 0) {
                    // No live or upcoming own flights: stop monitoring to save battery.
                    stopSelf();
                    return;
                }
            } else {
                lastPollError = "No live state row for this pairing code yet";
            }
            lastPollAt = System.currentTimeMillis();
        } catch (Exception exc) {
            lastPollError = exc.getClass().getSimpleName() + ": " + String.valueOf(exc.getMessage());
            lastPollAt = System.currentTimeMillis();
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

    static String hhmmZ(long ms) {
        if (ms <= 0) return "N/A";
        SimpleDateFormat f = new SimpleDateFormat("HH:mm'Z'", Locale.US);
        f.setTimeZone(TimeZone.getTimeZone("UTC"));
        return f.format(new Date(ms));
    }

    private static String localDay(long ms) {
        SimpleDateFormat f = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        return f.format(new Date(ms));
    }

    static String airportCode(JSONObject ap) {
        if (ap == null) return "N/A";
        String s = ap.optString("iata", "");
        if (s.isEmpty()) s = ap.optString("icao", "");
        return s.isEmpty() ? "N/A" : s;
    }

    static int notifId(String key) {
        return (key.hashCode() & 0x7fffffff) % 80000 + 1000;
    }

    static int alarmRequestCode(String key) {
        return (key.hashCode() & 0x7fffffff) % 80000 + 20000;
    }

    private void sendAlert(String key, String title, String body) {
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
            Notification n = new Notification.Builder(this, channelFor(this, false))
                    .setSmallIcon(R.drawable.ic_stat_swiss)
                    .setLargeIcon(BitmapFactory.decodeResource(getResources(), R.mipmap.ic_launcher))
                    .setContentTitle(title)
                    .setContentText(body)
                    .setStyle(new Notification.BigTextStyle().bigText(body))
                    .setAutoCancel(true)
                    .setContentIntent(pi)
                    .setCategory(Notification.CATEGORY_STATUS)
                    .build();
            String channelId = channelFor(this, false);
            if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(channelId) != null
                    && nm.getNotificationChannel(channelId).getImportance() == NotificationManager.IMPORTANCE_NONE) {
                lastAlertError = "The Flight alerts notification channel is blocked in Android settings";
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

    // ---------- followed-flight progress notification ----------
    static void cancelFollow(Context ctx) {
        try {
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.cancel(FOLLOW_NOTIF_ID);
        } catch (Exception ignored) {
        }
    }

    static void refreshFollowNow(Context ctx) {
        JSONObject state = lastState;
        if (state != null) {
            try {
                updateFollowNotification(ctx, state);
            } catch (Exception ignored) {
            }
        }
    }

    private static String followMinutes(double mins) {
        if (Double.isNaN(mins) || Double.isInfinite(mins)) return "N/A";
        long total = Math.max(0L, Math.round(mins));
        long h = total / 60;
        long m = total % 60;
        if (h > 0) return String.format(Locale.US, "%dh %02dm", h, m);
        return m + "m";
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
        String city = ap.optString("city", "");
        if (city.isEmpty()) city = ap.optString("name", "");
        if (city.isEmpty()) city = ap.optString("iata", ap.optString("icao", ""));
        return city.toUpperCase(Locale.US);
    }

    static String agoText(long ms, long now) {
        if (ms <= 0) return "N/A";
        long mins = Math.max(0L, (now - ms) / 60000L);
        if (mins < 1) return "just now";
        if (mins < 60) return mins + "m ago";
        long h = mins / 60;
        long m = mins % 60;
        return m > 0 ? h + "h " + m + "m ago" : h + "h ago";
    }

    static void updateFollowNotification(Context ctx, JSONObject state) {
        try {
            SharedPreferences prefs = RelayApi.prefs(ctx);
            String followId = prefs.getString("follow_flight_id", "");
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            if (followId.isEmpty()) {
                nm.cancel(FOLLOW_NOTIF_ID);
                return;
            }
            if (state == null) return;
            JSONArray flights = state.optJSONArray("flights");
            JSONObject flight = null;
            if (flights != null) {
                for (int i = 0; i < flights.length(); i++) {
                    JSONObject f = flights.optJSONObject(i);
                    if (f != null && followId.equals(String.valueOf(f.opt("id")))) {
                        flight = f;
                        break;
                    }
                }
            }
            if (flight == null) {
                nm.cancel(FOLLOW_NOTIF_ID);
                return;
            }
            String status = flight.optString("status", "");
            JSONObject orig = flight.optJSONObject("origin");
            JSONObject dest = flight.optJSONObject("dest");
            String dep = airportCode(orig);
            String arr = airportCode(dest);
            String flt = flight.optString("flight_number", "Flight");
            String callsign = flight.optString("callsign", "");
            if (callsign.isEmpty()) callsign = flt;
            Intent open = new Intent(ctx, MainActivity.class);
            open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            PendingIntent pi = PendingIntent.getActivity(ctx, 3, open,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            if (!"live".equals(status)) {
                String title = callsign + " · " + dep + " → " + arr;
                String body = "completed".equals(status)
                        ? "Landed at " + arr + " · flight completed"
                        : "Flight " + status;
                Notification n = new Notification.Builder(ctx, CH_FOLLOW)
                        .setSmallIcon(R.drawable.ic_stat_swiss)
                        .setLargeIcon(BitmapFactory.decodeResource(ctx.getResources(), R.mipmap.ic_launcher))
                        .setContentTitle(title)
                        .setContentText(body)
                        .setStyle(new Notification.BigTextStyle().bigText(title + "\n" + body))
                        .setContentIntent(pi)
                        .setCategory(Notification.CATEGORY_STATUS)
                        .setAutoCancel(true)
                        .setOngoing(false)
                        .build();
                nm.notify(FOLLOW_NOTIF_ID, n);
                prefs.edit().remove("follow_flight_id").apply();
                return;
            }
            JSONObject fc = flight.optJSONObject("forecast");
            if (fc == null) fc = new JSONObject();
            double progress = flight.optDouble("progress", 0.0);
            if (Double.isNaN(progress) || Double.isInfinite(progress)) progress = 0.0;
            progress = Math.max(0.0, Math.min(1.0, progress));
            int pct = (int) Math.round(progress * 100.0);
            double remNmVal = fc.optDouble("remainingNm", Double.NaN);
            String remNm = (!Double.isNaN(remNmVal) && !Double.isInfinite(remNmVal))
                    ? Math.max(0, Math.round(remNmVal)) + " NM" : "N/A";
            double eteMin = fc.optDouble("eteMin", Double.NaN);
            if (Double.isNaN(eteMin) || Double.isInfinite(eteMin)) {
                long etaMs = parseIso(flight.optString("eta_utc", ""));
                if (etaMs > 0) eteMin = Math.max(0.0, (etaMs - System.currentTimeMillis()) / 60000.0);
            }
            String remTime = followMinutes(eteMin);
            JSONObject track = flight.optJSONObject("track");
            if (track == null) track = new JSONObject();
            JSONObject aircraft = flight.optJSONObject("aircraft");
            String reg = aircraft == null ? "" : aircraft.optString("reg", "");
            String origTz = orig == null ? "UTC" : orig.optString("tz", "UTC");
            String destTz = dest == null ? "UTC" : dest.optString("tz", "UTC");
            String depCity = airportCity(orig);
            String arrCity = airportCity(dest);
            long nowMs = System.currentTimeMillis();
            long offMs = parseIso(track.optString("off_utc", ""));
            boolean actualDep = offMs > 0;
            if (offMs <= 0) offMs = parseIso(track.optString("out_utc", ""));
            if (offMs <= 0) offMs = parseIso(flight.optString("etd_utc", ""));
            double etaNum = fc.optDouble("etaMs", Double.NaN);
            long etaMs = (!Double.isNaN(etaNum) && !Double.isInfinite(etaNum))
                    ? Math.round(etaNum) : parseIso(flight.optString("eta_utc", ""));
            String title = callsign + " · " + dep + " → " + arr;
            String content = pct + "% · " + remTime + " remaining · " + remNm + " remaining";
            String actualLine = (actualDep ? "Actual " : "ETD ") + hhmmLocal(offMs, origTz);
            String etaLine = "Estimated " + hhmmLocal(etaMs, destTz);
            String departedLine = actualDep
                    ? "Departed " + agoText(offMs, nowMs)
                    : "Scheduled " + hhmmLocal(offMs, origTz);
            double arriveMin = etaMs > 0 ? Math.max(0.0, (etaMs - nowMs) / 60000.0) : eteMin;
            String arrivingLine = "Arriving in " + followMinutes(arriveMin);
            String extraLine = pct + "% flown · " + remNm + " remaining · "
                    + remTime + " remaining";
            RemoteViews views = new RemoteViews(ctx.getPackageName(), R.layout.notification_follow);
            views.setTextViewText(R.id.follow_callsign, callsign);
            views.setTextViewText(R.id.follow_flight, flt);
            views.setTextViewText(R.id.follow_reg, reg);
            views.setViewVisibility(R.id.follow_reg, reg.isEmpty() ? View.GONE : View.VISIBLE);
            views.setTextViewText(R.id.follow_origin_code, dep);
            views.setTextViewText(R.id.follow_origin_city, depCity);
            views.setTextViewText(R.id.follow_dest_code, arr);
            views.setTextViewText(R.id.follow_dest_city, arrCity);
            views.setProgressBar(R.id.follow_progress, 100, pct, false);
            views.setTextViewText(R.id.follow_actual, actualLine);
            views.setTextViewText(R.id.follow_eta, etaLine);
            views.setTextViewText(R.id.follow_departed, departedLine);
            views.setTextViewText(R.id.follow_arriving, arrivingLine);
            views.setTextViewText(R.id.follow_extra, extraLine);
            Notification n = new Notification.Builder(ctx, CH_FOLLOW)
                    .setSmallIcon(R.drawable.ic_stat_swiss)
                    .setColor(0xFFE60005)
                    .setContentTitle(title)
                    .setContentText(content)
                    .setStyle(new Notification.DecoratedCustomViewStyle())
                    .setCustomContentView(views)
                    .setCustomBigContentView(views)
                    .setContentIntent(pi)
                    .setCategory(Notification.CATEGORY_STATUS)
                    .setOnlyAlertOnce(true)
                    .setShowWhen(false)
                    .setOngoing(true)
                    .setProgress(100, pct, false)
                    .build();
            nm.notify(FOLLOW_NOTIF_ID, n);
        } catch (Exception ignored) {
        }
    }

    // ---------- state processing ----------
    private void handleState(JSONObject state) {
        lastState = state;
        JSONArray flights = state.optJSONArray("flights");
        if (flights == null) return;
        updateFollowNotification(this, state);
        SharedPreferences prefs = RelayApi.prefs(this);
        SharedPreferences.Editor ed = prefs.edit();
        String pair = prefs.getString("pair", "");
        String userId = prefs.getString("userId", "");
        String desktopUid = state.optString("desktop_user_id", "");
        boolean first = !prefs.getBoolean("primed_" + pair, false);
        JSONObject gsx = state.optJSONObject("gsx");
        long now = System.currentTimeMillis();

        List<JSONObject> own = new ArrayList<>();
        for (int i = 0; i < flights.length(); i++) {
            JSONObject f = flights.optJSONObject(i);
            if (f == null) continue;
            if ("cancelled".equals(f.optString("status", ""))) continue;
            JSONObject pilot = f.optJSONObject("pilot");
            String pid = pilot == null ? "" : pilot.optString("id", "");
            if (!pid.isEmpty() && !userId.isEmpty() && !pid.equals(userId)) continue;
            own.add(f);
        }

        int liveOwn = 0;
        int upcomingOwn = 0;
        for (JSONObject f : own) {
            String st = f.optString("status", "");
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
                        "No live or upcoming flights in your schedule - file a flight when you're ready.");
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
                    long etd = parseIso(f.optString("etd_utc", ""));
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
                                    .append(" at ").append(hhmmZ(parseIso(f.optString("etd_utc", ""))))
                                    .append(" from ").append(airportCode(f.optJSONObject("origin")))
                                    .append(" to ").append(airportCode(f.optJSONObject("dest")));
                        }
                    }
                    if (todays.size() > 3) body.append(" · +").append(todays.size() - 3).append(" more");
                    if (block > 0) body.append(String.format(Locale.US, " · %dh %02dm block", block / 60, block % 60));
                    if (!first) {
                        sendAlert(digestKey, "Today's flights - " + todays.size() + " scheduled", body.toString());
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
        for (JSONObject f : own) {
            try {
                processFlight(f, gsx, prefs, ed, first, now, allFlights);
            } catch (Exception ignored) {
            }
        }
        if (first) ed.putBoolean("primed_" + pair, true);
        ed.apply();
    }

    private void processFlight(JSONObject f, JSONObject gsx, SharedPreferences prefs,
                               SharedPreferences.Editor ed, boolean first, long now,
                               List<JSONObject> allFlights) throws Exception {
        String fid = String.valueOf(f.opt("id"));
        String status = f.optString("status", "");
        String flt = f.optString("flight_number", "Flight");
        String origin = airportCode(f.optJSONObject("origin"));
        String dest = airportCode(f.optJSONObject("dest"));
        String etdStr = f.optString("etd_utc", "");
        long etdMs = parseIso(etdStr);
        JSONObject track = f.optJSONObject("track");
        JSONObject fc = f.optJSONObject("forecast");
        JSONObject gates = f.optJSONObject("gates");
        JSONObject timing = f.optJSONObject("timing");
        if (track == null) track = new JSONObject();
        if (fc == null) fc = new JSONObject();
        if (gates == null) gates = new JSONObject();
        if (timing == null) timing = new JSONObject();
        String offUtc = track.optString("off_utc", "");
        String onUtc = track.optString("on_utc", "");
        String inUtc = track.optString("in_utc", "");
        long etaMs = fc.optLong("etaMs", parseIso(f.optString("eta_utc", "")));
        long todMs = fc.optLong("todMs", 0L);
        boolean airborne = fc.optBoolean("airborne", false);
        boolean todPassed = fc.optBoolean("todPassed", false);
        boolean completed = "completed".equals(status) || fc.optBoolean("completed", false);
        String depGate = gates.optString("departure", "");
        String arrGate = gates.optString("arrival", "");

        // 1) Future departure alarms (configurable lead time, or legacy 60/30/10).
        if (prefEnabled(this, "departure") && ("upcoming".equals(status) || "live".equals(status)) && offUtc.isEmpty() && etdMs > 0) {
            int depOption = departureMinute(this);
            int[] thresholds = depOption == 0 ? new int[]{10, 30, 60} : new int[]{depOption};
            for (int t : thresholds) {
                long at = etdMs - t * 60000L;
                String schedKey = "sched:dep:" + fid + ":" + t + ":" + etdStr;
                if (at > now + 5000L && !prefs.getBoolean(schedKey, false)) {
                    JSONObject info = new JSONObject();
                    info.put("key", schedKey);
                    info.put("fired_key", "dep:" + fid + ":" + t + ":" + etdStr);
                    info.put("flight_id", f.opt("id"));
                    info.put("type", "departure");
                    info.put("threshold", t);
                    info.put("flight_number", flt);
                    info.put("origin", origin);
                    info.put("dest", dest);
                    info.put("etd_ms", etdMs);
                    info.put("dep_gate", depGate);
                    scheduleAlarm(this, at, "departure", info);
                    ed.putBoolean(schedKey, true);
                }
            }
            // Catch-up reminder when the service was offline at the threshold.
            double mins = (etdMs - now) / 60000.0;
            int chosen = 0;
            for (int t : thresholds) {
                if (mins >= 0 && mins <= t) { chosen = t; break; }
            }
            if (chosen > 0) {
                String firedKey = "dep:" + fid + ":" + chosen + ":" + etdStr;
                long alarmAt = etdMs - chosen * 60000L;
                // Only catch up if the exact alarm time was missed by more than ~90 seconds;
                // otherwise the native alarm receiver handles it without duplication.
                if (!first && now > alarmAt + 90000L && !prefs.getBoolean("fired:" + firedKey, false)) {
                    String body = flt + " " + origin + " -> " + dest + " - ETD " + hhmmZ(etdMs)
                            + (depGate.isEmpty() ? "" : " - Gate " + depGate);
                    sendAlert(firedKey, "Departure in " + Math.max(0, Math.round(mins)) + " min", body);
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
                String body = flt + " " + origin + " -> " + dest + " - top of descent at " + hhmmZ(todMs)
                        + ". Open LX Dispatch to pause MSFS.";
                sendAlert(key, todNm + " NM from TOD", body);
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
                        sendAlert(key, "Boarding started", flt + " " + origin + " -> " + dest
                                + " - boarding at gate " + (depGate.isEmpty() ? "N/A" : depGate)
                                + ". ETD " + hhmmZ(etdMs) + ".");
                        markFired(ed, key);
                    }
                }
                if ((phase.contains("pushback") || phase.contains("push-back")) && !first) {
                    String key = "pushback:" + fid + ":" + etdStr;
                    if (!prefs.getBoolean("fired:" + key, false)) {
                        sendAlert(key, "Pushback started", flt + " " + origin + " -> " + dest
                                + " - doors closed and pushback underway. Next: take-off.");
                        markFired(ed, key);
                    }
                }
            }
        }

        // 5) Take-off / airborne.
        if (prefEnabled(this, "takeoff") && "live".equals(status) && !offUtc.isEmpty()) {
            String key = "takeoff:" + fid + ":" + offUtc;
            if (!prefs.getBoolean("fired:" + key, false)) {
                if (!first) {
                    String body = flt + " " + origin + " -> " + dest + " - ETA " + hhmmZ(etaMs)
                            + (todMs > 0 ? " - TOD " + hhmmZ(todMs) : "") + ". Live tracking active.";
                    sendAlert(key, "Airborne - wheels up", body);
                }
                markFired(ed, key);
            }
        }

        // 6) Approach soon (configurable minutes before landing).
        if (prefEnabled(this, "approach") && !first && "live".equals(status) && airborne && !completed && etaMs > 0) {
            double minsToLand = (etaMs - now) / 60000.0;
            int appMin = approachMinute(this);
            if (minsToLand > 0 && minsToLand <= appMin + 2) {
                String key = "approach:" + fid + ":" + (offUtc.isEmpty() ? etdStr : offUtc) + ":" + appMin;
                if (!prefs.getBoolean("fired:" + key, false)) {
                    String body = flt + " landing at " + dest + " in about " + Math.max(1, Math.round(minsToLand))
                            + " min - ETA " + hhmmZ(etaMs)
                            + " - Arrival gate " + (arrGate.isEmpty() ? "N/A" : arrGate) + ".";
                    sendAlert(key, "Approach soon - " + dest, body);
                    markFired(ed, key);
                }
            }
        }

        // 7) Landed / on blocks.
        String trackStatus = track.optString("status", "").toLowerCase(Locale.US);
        if (prefEnabled(this, "landing") && !inUtc.isEmpty()) {
            String key = "arrived:" + fid + ":" + inUtc;
            if (!prefs.getBoolean("fired:" + key, false)) {
                if (!first) {
                    sendAlert(key, "On blocks - " + dest, flt + " " + origin + " -> " + dest
                            + " - flight complete at gate " + (arrGate.isEmpty() ? "N/A" : arrGate)
                            + ". Block time " + f.optInt("block_min", 0) + " min.");
                }
                markFired(ed, key);
            }
        } else if (prefEnabled(this, "landing") && (!onUtc.isEmpty() || trackStatus.equals("landed") || trackStatus.equals("in_block"))) {
            String anchor = onUtc.isEmpty() ? f.optString("eta_utc", "") : onUtc;
            String key = "landed:" + fid + ":" + anchor;
            if (!prefs.getBoolean("fired:" + key, false)) {
                if (!first) {
                    sendAlert(key, "Landed at " + dest, flt + " " + origin + " -> " + dest
                            + " touched down at " + (onUtc.isEmpty() ? hhmmZ(etaMs) : hhmmZ(parseIso(onUtc)))
                            + " - taxi to gate " + (arrGate.isEmpty() ? "N/A" : arrGate) + ".");
                }
                markFired(ed, key);
            }
        }

        // 8) Gate assigned / changed.
        if (prefEnabled(this, "gate") && ("upcoming".equals(status) || "live".equals(status))) {
            String[][] gatePairs = {{"departure", depGate, origin}, {"arrival", arrGate, dest}};
            for (String[] gp : gatePairs) {
                String side = gp[0], gate = gp[1], ap = gp[2];
                if (gate.isEmpty()) continue;
                String seenKey = "gate_seen:" + fid + ":" + side;
                String prev = prefs.getString(seenKey, "");
                if (!prev.equalsIgnoreCase(gate)) {
                    String key = "gate:" + side + ":" + fid + ":" + gate;
                    if (!first && !prefs.getBoolean("fired:" + key, false)) {
                        String label = "departure".equals(side) ? "Departure" : "Arrival";
                        String what = prev.isEmpty() ? "assigned" : "changed to";
                        sendAlert(key, label + " gate " + what + " " + gate,
                                flt + " " + origin + " -> " + dest + " - " + side + " gate at " + ap + " is " + gate + ".");
                    }
                    markFired(ed, key);
                    ed.putString(seenKey, gate);
                }
            }
        }

        // 9) Delays above the chosen threshold.
        double delay = timing.optDouble("delay_min", Double.NaN);
        int delayThreshold = delayMinute(this);
        if (prefEnabled(this, "delay") && !first && ("upcoming".equals(status) || "live".equals(status)) && !Double.isNaN(delay) && delay >= delayThreshold) {
            int d = (int) Math.round(delay);
            String key = "delay:" + fid + ":" + etdStr + ":" + d + ":" + delayThreshold;
            if (!prefs.getBoolean("fired:" + key, false)) {
                sendAlert(key, "Flight delayed +" + d + " min", flt + " " + origin + " -> " + dest
                        + " - new ETD " + hhmmZ(etdMs) + " - Gate " + (depGate.isEmpty() ? "N/A" : depGate) + ".");
                markFired(ed, key);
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
                    String key = "aircraft:" + fid + ":" + prev.opt("id") + ":" + prevEtd + ":" + (d / 5) + ":" + acMin;
                    if (!prefs.getBoolean("fired:" + key, false)) {
                        String prevNum = prev.optString("flight_number", "Previous flight");
                        String prevOrig = airportCode(prev.optJSONObject("origin"));
                        String prevDest = airportCode(prev.optJSONObject("dest"));
                        sendAlert(key, reg + " running late +" + d + " min", flt + " " + origin + " -> " + dest
                                + " may be affected - earlier flight " + prevNum + " (" + prevOrig + " -> " + prevDest
                                + ", ETD " + hhmmZ(bestEtd) + ") is delayed +" + d + " min.");
                        markFired(ed, key);
                    }
                }
            }
        }
    }
}
