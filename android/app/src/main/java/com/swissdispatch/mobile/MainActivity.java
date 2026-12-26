package com.swissdispatch.mobile;

import android.Manifest;
import android.app.Activity;
import android.app.AlarmManager;
import android.app.AlertDialog;
import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.BitmapFactory;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.ViewGroup;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONArray;
import org.json.JSONObject;

/** LX Dispatch Android wrapper: hosts the mobile PWA and bridges its session to native monitoring. */
public class MainActivity extends Activity {
    private static final String MOBILE_URL = "https://freedomstrider39.github.io/swiss-dispatch/mobile/";
    private WebView webView;
    private String lastUpdatePrompted = "";
    private boolean autoInstallPending = false;
    private boolean pendingOtherPermissions = false;
    private PermissionRequest pendingWebPermission;
    private String pendingSoundKey = "";
    private static final int REQ_SOUND_PICK = 6201;
    private static volatile boolean appVisible = false;

    static boolean isAppVisible() {
        return appVisible;
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        appVisible = true;
        webView = new WebView(this);
        webView.setBackgroundColor(0xFF080B10);
        webView.setLayoutParams(new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(webView);

        WebSettings s = webView.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setSupportMultipleWindows(true);
        s.setJavaScriptCanOpenWindowsAutomatically(true);
        if (Build.VERSION.SDK_INT >= 21) {
            s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        }
        s.setUserAgentString(s.getUserAgentString() + " LXDispatchAndroid/1.0");

        webView.addJavascriptInterface(new Bridge(), "AndroidAlarm");
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onCreateWindow(WebView view, boolean isDialog, boolean isUserGesture, android.os.Message resultMsg) {
                // Links with target="_blank" (e.g. Simple Flying news cards) must open in the
                // phone's browser/app rather than being dropped by the WebView.
                try {
                    WebView.HitTestResult result = view.getHitTestResult();
                    String url = result != null ? result.getExtra() : null;
                    if (url != null && (url.startsWith("http://") || url.startsWith("https://"))) {
                        openExternalUrl(url);
                        return false;
                    }
                } catch (Exception ignored) {
                }
                try {
                    final WebView temp = new WebView(MainActivity.this);
                    temp.setWebViewClient(new WebViewClient() {
                        @Override
                        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                            openExternalUrl(request.getUrl().toString());
                            return true;
                        }
                    });
                    WebView.WebViewTransport transport = (WebView.WebViewTransport) resultMsg.obj;
                    transport.setWebView(temp);
                    resultMsg.sendToTarget();
                    return true;
                } catch (Exception ignored) {
                    return false;
                }
            }

            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> {
                    boolean wantsCamera = false;
                    for (String resource : request.getResources()) {
                        if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(resource)) {
                            wantsCamera = true;
                            break;
                        }
                    }
                    if (!wantsCamera) {
                        request.deny();
                        return;
                    }
                    if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                        request.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                    } else {
                        pendingWebPermission = request;
                        requestPermissions(new String[]{Manifest.permission.CAMERA}, 4102);
                    }
                });
            }
        });
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String url = uri.toString();
                if (url.startsWith("https://freedomstrider39.github.io/swiss-dispatch/")) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Exception ignored) {
                }
                return true;
            }
        });

        if (RelayApi.hasSession(this)) {
            RelayService.start(this);
        }
        handleUpdateIntent(getIntent());
        webView.loadUrl(mobileUrlFromIntent(getIntent()));
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4101);
        }
        if (AppUpdater.autoUpdateEnabled(this)) {
            AppUpdater.checkAsync(this, false, this::maybePromptUpdate);
        }
    }

    private void openExternalUrl(String url) {
        if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) return;
        runOnUiThread(() -> {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
            } catch (Exception ignored) {
            }
        });
    }

    private void handleUpdateIntent(Intent intent) {
        if (intent != null && intent.getBooleanExtra("auto_install_update", false)) {
            intent.removeExtra("auto_install_update");
            autoInstallPending = true;
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        appVisible = true;
        if (webView != null) {
            try {
                webView.onResume();
                webView.resumeTimers();
            } catch (Exception ignored) {
            }
        }
        if (RelayApi.hasSession(this) && !RelayService.isRunning()) RelayService.start(this);
        if (AppUpdater.consumePendingInstall(this)) {
            AppUpdater.installDownloaded(this);
            return;
        }
        if (autoInstallPending) {
            autoInstallPending = false;
            AppUpdater.installDownloaded(this);
            return;
        }
        if (AppUpdater.autoUpdateEnabled(this)) maybePromptUpdate();
    }

    @Override
    protected void onPause() {
        appVisible = false;
        if (RelayService.batterySaverEnabled(this)) {
            // Battery saver ON: do not poll or run native monitoring in the background.
            try {
                stopService(new Intent(this, RelayService.class));
            } catch (Exception ignored) {
            }
            if (webView != null) {
                try {
                    webView.onPause();
                    webView.pauseTimers();
                } catch (Exception ignored) {
                }
            }
        }
        super.onPause();
    }

    private void maybePromptUpdate() {
        if (isFinishing()) return;
        org.json.JSONObject st = AppUpdater.status(this);
        if (!st.optBoolean("ready", false)) return;
        String version = st.optString("version", "");
        if (version.isEmpty() || version.equals(lastUpdatePrompted)) return;
        lastUpdatePrompted = version;
        new AlertDialog.Builder(this)
                .setTitle("Update ready")
                .setMessage("LX Dispatch v" + version + " has been auto-downloaded. Install it now?")
                .setPositiveButton("Install update", (dialog, which) -> AppUpdater.installDownloaded(MainActivity.this))
                .setNegativeButton("Later", null)
                .show();
    }

    private static String mobileUrlFromIntent(Intent intent) {
        if (intent == null) return MOBILE_URL;
        Uri data = intent.getData();
        if (data == null) return MOBILE_URL;
        String scheme = data.getScheme();
        String host = data.getHost();
        String path = data.getPath();
        if ("https".equals(scheme) && "freedomstrider39.github.io".equals(host)
                && path != null && path.startsWith("/swiss-dispatch/mobile")) {
            StringBuilder url = new StringBuilder(MOBILE_URL);
            if (data.getQuery() != null) url.append('?').append(data.getQuery());
            if (data.getFragment() != null) url.append('#').append(data.getFragment());
            return url.toString();
        }
        return MOBILE_URL;
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleUpdateIntent(intent);
        if (webView != null) webView.loadUrl(mobileUrlFromIntent(intent));
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == 4102) {
            PermissionRequest pending = pendingWebPermission;
            pendingWebPermission = null;
            if (pending != null) {
                try {
                    boolean granted = grantResults.length > 0
                            && grantResults[0] == PackageManager.PERMISSION_GRANTED;
                    if (granted) {
                        pending.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                    } else {
                        pending.deny();
                    }
                } catch (Exception ignored) {
                }
            }
            return;
        }
        if (requestCode == 4101) {
            if (grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                try {
                    if (!RelayApi.prefs(this).getString("follow_flight_id", "").isEmpty()) {
                        RelayService.refreshFollowNow(this);
                    }
                } catch (Exception ignored) {
                }
            }
            if (pendingOtherPermissions) {
                pendingOtherPermissions = false;
                requestOtherDispatchPermissions();
            }
        }
    }

    private void requestDispatchPermissions() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            pendingOtherPermissions = true;
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4101);
            return;
        }
        requestOtherDispatchPermissions();
    }

    private void requestOtherDispatchPermissions() {
        if (Build.VERSION.SDK_INT >= 31) {
            AlarmManager am = (AlarmManager) getSystemService(Context.ALARM_SERVICE);
            if (am != null && !am.canScheduleExactAlarms()) {
                try {
                    Intent i = new Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                            Uri.parse("package:" + getPackageName()));
                    startActivity(i);
                } catch (Exception ignored) {
                }
            }
        }
        if (Build.VERSION.SDK_INT >= 34) {
            try {
                NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
                if (nm != null && !nm.canUseFullScreenIntent()) {
                    Intent i = new Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT,
                            Uri.parse("package:" + getPackageName()));
                    startActivity(i);
                }
            } catch (Exception ignored) {
            }
        }
        try {
            Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:" + getPackageName()));
            startActivity(i);
        } catch (Exception ignored) {
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_SOUND_PICK) return;
        String key = pendingSoundKey;
        pendingSoundKey = "";
        if (resultCode != RESULT_OK || data == null || key == null || key.isEmpty()) return;
        Uri picked = data.getParcelableExtra(RingtoneManager.EXTRA_RINGTONE_PICKED_URI);
        if (picked == null) RelayApi.prefs(this).edit().putString(key, "silent").commit();
        else RelayApi.prefs(this).edit().putString(key, picked.toString()).commit();
        RelayService.createChannels(this);
        if (webView != null) {
            webView.evaluateJavascript("window.dispatchEvent(new Event('lx-sound-changed'))", null);
        }
    }

    private class Bridge {
        @JavascriptInterface
        public void syncSession(String json) {
            try {
                JSONObject o = new JSONObject(json == null ? "{}" : json);
                SharedPreferences.Editor ed = RelayApi.prefs(MainActivity.this).edit();
                ed.putString("supabaseUrl", o.optString("supabaseUrl", ""));
                ed.putString("anonKey", o.optString("anonKey", ""));
                ed.putString("accessToken", o.optString("accessToken", ""));
                ed.putString("refreshToken", o.optString("refreshToken", ""));
                ed.putLong("expiresAt", o.optLong("expiresAt", 0L));
                ed.putString("userId", o.optString("userId", ""));
                ed.putString("pair", o.optString("pair", ""));
                ed.putString("email", o.optString("email", ""));
                ed.apply();
                if (RelayApi.hasSession(MainActivity.this)) RelayService.start(MainActivity.this);
            } catch (Exception ignored) {
            }
        }

        @JavascriptInterface
        public void ensureMonitoring() {
            if (RelayApi.hasSession(MainActivity.this)) RelayService.start(MainActivity.this);
        }

        @JavascriptInterface
        public boolean openExternal(String url) {
            if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) return false;
            openExternalUrl(url);
            return true;
        }

        @JavascriptInterface
        public boolean followFlight(String json) {
            try {
                JSONObject o = new JSONObject(json == null ? "{}" : json);
                String id = o.optString("id", "");
                if (id.isEmpty()) return false;
                SharedPreferences prefs = RelayApi.prefs(MainActivity.this);
                String prev = prefs.getString("follow_flight_id", "");
                if (!prev.isEmpty() && !prev.equals(id)) {
                    RelayService.cancelFollowById(MainActivity.this, prev);
                }
                prefs.edit()
                        .putString("follow_flight_id", id)
                        .remove("follow_dismissed_id")
                        .putLong("follow_started_ms", System.currentTimeMillis())
                        .putString("follow_seed_json", o.toString())
                        .remove("follow_last_sig")
                        .remove("follow_last_post_ms")
                        .apply();
                if (Build.VERSION.SDK_INT >= 33
                        && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    runOnUiThread(() -> MainActivity.this.requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4101));
                }
                RelayService.createChannels(MainActivity.this);
                RelayService.refreshFollowNow(MainActivity.this);
                if (RelayApi.hasSession(MainActivity.this)) RelayService.start(MainActivity.this);
                return true;
            } catch (Exception ignored) {
                return false;
            }
        }

        @JavascriptInterface
        public void unfollowFlight() {
            try {
                RelayService.cancelFollow(MainActivity.this);
                RelayApi.prefs(MainActivity.this).edit()
                        .remove("follow_flight_id")
                        .remove("follow_seed_json")
                        .remove("follow_dismissed_id")
                        .remove("follow_last_sig")
                        .remove("follow_last_post_ms")
                        .apply();
            } catch (Exception ignored) {
            }
        }

        @JavascriptInterface
        public void clearSession() {
            RelayApi.prefs(MainActivity.this).edit().clear().apply();
            stopService(new Intent(MainActivity.this, RelayService.class));
        }

        @JavascriptInterface
        public void requestPermissions() {
            runOnUiThread(() -> requestDispatchPermissions());
        }

        @JavascriptInterface
        public boolean testNotification() {
            try {
                RelayService.createChannels(MainActivity.this);
                NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
                if (nm == null) return false;
                if (!nm.areNotificationsEnabled()) return false;
                if (Build.VERSION.SDK_INT >= 33
                        && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    runOnUiThread(() -> MainActivity.this.requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4101));
                    return false;
                }
                Intent open = new Intent(MainActivity.this, MainActivity.class);
                PendingIntent pi = PendingIntent.getActivity(MainActivity.this, 4, open,
                        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
                Notification n = new Notification.Builder(MainActivity.this, RelayService.channelFor(MainActivity.this, false))
                        .setSmallIcon(R.drawable.ic_stat_swiss)
                        .setLargeIcon(BitmapFactory.decodeResource(getResources(), R.mipmap.ic_launcher))
                        .setContentTitle("LX Dispatch Android test")
                        .setContentText("Native notifications are working. TOD alarms will ring on this phone.")
                        .setStyle(new Notification.BigTextStyle().bigText(
                                "Native notifications are working. TOD alarms will ring on this phone even when the app is closed."))
                        .setAutoCancel(true)
                        .setContentIntent(pi)
                        .build();
                nm.notify(7777, n);
                return true;
            } catch (Exception ignored) {
                return false;
            }
        }

        @JavascriptInterface
        public void openNotificationSettings() {
            runOnUiThread(() -> startActivity(new Intent(MainActivity.this, NotificationSettingsActivity.class)));
        }

        @JavascriptInterface
        public void pickSound(String prefKey) {
            if (prefKey == null) return;
            final boolean alarm = "alarm_sound_uri".equals(prefKey);
            boolean valid = alarm || "alert_sound_uri".equals(prefKey);
            if (!valid && prefKey.startsWith("sound_") && prefKey.endsWith("_uri")) {
                String type = prefKey.substring(6, prefKey.length() - 4);
                for (String k : RelayService.SOUND_KEYS) {
                    if (k.equals(type)) { valid = true; break; }
                }
            }
            if (!valid) return;
            final String key = prefKey;
            runOnUiThread(() -> {
                try {
                    pendingSoundKey = key;
                    Intent i = new Intent(RingtoneManager.ACTION_RINGTONE_PICKER);
                    i.putExtra(RingtoneManager.EXTRA_RINGTONE_TYPE,
                            alarm ? RingtoneManager.TYPE_ALARM : RingtoneManager.TYPE_NOTIFICATION);
                    i.putExtra(RingtoneManager.EXTRA_RINGTONE_TITLE, alarm ? "TOD alarm ringtone" : "Notification sound");
                    i.putExtra(RingtoneManager.EXTRA_RINGTONE_SHOW_DEFAULT, true);
                    i.putExtra(RingtoneManager.EXTRA_RINGTONE_SHOW_SILENT, true);
                    Uri current = RelayService.soundUriForKey(MainActivity.this, key,
                            alarm ? RingtoneManager.TYPE_ALARM : RingtoneManager.TYPE_NOTIFICATION);
                    if (current != null) i.putExtra(RingtoneManager.EXTRA_RINGTONE_EXISTING_URI, current);
                    startActivityForResult(i, REQ_SOUND_PICK);
                } catch (Exception ignored) {
                    pendingSoundKey = "";
                }
            });
        }

        @JavascriptInterface
        public String getSoundLabels() {
            JSONObject o = new JSONObject();
            try {
                for (String k : RelayService.SOUND_KEYS) {
                    o.put(k, RelayService.soundLabel(MainActivity.this, "sound_" + k + "_uri",
                            RingtoneManager.TYPE_NOTIFICATION));
                }
                o.put("alarm", RelayService.soundLabel(MainActivity.this, "alarm_sound_uri",
                        RingtoneManager.TYPE_ALARM));
            } catch (Exception ignored) {
            }
            return o.toString();
        }

        @JavascriptInterface
        public void testAlarm() {
            runOnUiThread(() -> {
                try {
                    JSONObject info = new JSONObject();
                    info.put("key", "test-tod");
                    info.put("flight_id", JSONObject.NULL);
                    info.put("type", "tod");
                    info.put("flight_number", "LX777");
                    info.put("origin", "ZRH");
                    info.put("dest", "GVA");
                    Intent i = new Intent(MainActivity.this, AlarmActivity.class);
                    i.putExtra("info", info.toString());
                    startActivity(i);
                } catch (Exception ignored) {
                }
            });
        }

        @JavascriptInterface
        public void setPrefs(String json) {
            try {
                JSONObject o = new JSONObject(json == null ? "{}" : json);
                SharedPreferences.Editor ed = RelayApi.prefs(MainActivity.this).edit();
                for (String key : RelayService.PREF_KEYS) {
                    if (o.has(key)) ed.putBoolean("pref_" + key, o.optBoolean(key, true));
                }
                for (int i = 0; i < RelayService.INT_PREF_KEYS.length; i++) {
                    String key = RelayService.INT_PREF_KEYS[i];
                    if (o.has(key)) ed.putInt("pref_" + key, o.optInt(key, RelayService.INT_PREF_DEFAULTS[i]));
                }
                if (o.has("preflight_times")) {
                    StringBuilder csv = new StringBuilder();
                    JSONArray arr = o.optJSONArray("preflight_times");
                    if (arr != null) {
                        for (int i = 0; i < arr.length(); i++) {
                            int v = arr.optInt(i, 0);
                            if (v <= 0) continue;
                            if (csv.length() > 0) csv.append(',');
                            csv.append(v);
                        }
                    } else {
                        String raw = o.optString("preflight_times", "");
                        if (!raw.isEmpty()) csv.append(raw);
                    }
                    ed.putString("pref_preflight_times", csv.toString());
                }
                if (o.has("auto_update")) ed.putBoolean("pref_auto_update", o.optBoolean("auto_update", false));
                if (o.has("battery_saver")) ed.putBoolean("pref_battery_saver", o.optBoolean("battery_saver", true));
                if (o.has("vibrate")) ed.putBoolean("pref_vibrate", o.optBoolean("vibrate", true));
                if (o.has("puzzle")) ed.putBoolean("pref_puzzle", o.optBoolean("puzzle", false));
                if (o.has("puzzle_kind")) {
                    String pk = o.optString("puzzle_kind", "word");
                    if ("math".equals(pk) || "word".equals(pk)) ed.putString("pref_puzzle_kind", pk);
                }
                if (o.has("puzzle_level")) {
                    String pl = o.optString("puzzle_level", "medium");
                    if ("easy".equals(pl) || "medium".equals(pl) || "hard".equals(pl)) ed.putString("pref_puzzle_level", pl);
                }
                if (o.has("snooze_min")) {
                    int v = o.optInt("snooze_min", 5);
                    if (v == 5 || v == 10 || v == 15 || v == 20) ed.putInt("pref_snooze_min", v);
                }
                if (o.has("snooze_max")) {
                    int v = o.optInt("snooze_max", 3);
                    if (v == 1 || v == 2 || v == 3 || v == 5) ed.putInt("pref_snooze_max", v);
                }
                ed.commit();
                if (o.has("tod") && !o.optBoolean("tod", true)) {
                    runOnUiThread(() -> RelayService.cancelAllTodAlarms(MainActivity.this));
                }
            } catch (Exception ignored) {
            }
        }

        @JavascriptInterface
        public void cancelTodAlarms() {
            runOnUiThread(() -> RelayService.cancelAllTodAlarms(MainActivity.this));
        }

        @JavascriptInterface
        public String getPrefs() {
            JSONObject o = new JSONObject();
            try {
                for (String key : RelayService.PREF_KEYS) {
                    o.put(key, RelayService.prefEnabled(MainActivity.this, key));
                }
                for (int i = 0; i < RelayService.INT_PREF_KEYS.length; i++) {
                    String key = RelayService.INT_PREF_KEYS[i];
                    o.put(key, RelayService.intPref(MainActivity.this, key, RelayService.INT_PREF_DEFAULTS[i]));
                }
                o.put("preflight_times", RelayService.preflightTimesCsv(MainActivity.this));
                o.put("auto_update", RelayApi.prefs(MainActivity.this).getBoolean("pref_auto_update", false));
                o.put("battery_saver", RelayApi.prefs(MainActivity.this).getBoolean("pref_battery_saver", true));
                o.put("vibrate", RelayService.vibrationEnabled(MainActivity.this));
                o.put("puzzle", RelayService.puzzleEnabled(MainActivity.this));
                o.put("puzzle_kind", RelayService.puzzleKind(MainActivity.this));
                o.put("puzzle_level", RelayService.puzzleLevel(MainActivity.this));
                o.put("snooze_min", RelayService.snoozeMinutes(MainActivity.this));
                o.put("snooze_max", RelayService.snoozeMax(MainActivity.this));
                o.put("initialized", RelayApi.prefs(MainActivity.this).contains("pref_departure"));
            } catch (Exception ignored) {
            }
            return o.toString();
        }

        @JavascriptInterface
        public String getUpdateStatus() {
            return AppUpdater.status(MainActivity.this).toString();
        }

        @JavascriptInterface
        public void checkUpdate() {
            runOnUiThread(() -> AppUpdater.checkAsync(MainActivity.this, true, MainActivity.this::maybePromptUpdate));
        }

        @JavascriptInterface
        public void installUpdate() {
            runOnUiThread(() -> AppUpdater.installDownloaded(MainActivity.this));
        }

        @JavascriptInterface
        public String getStatus() {
            boolean notif = Build.VERSION.SDK_INT < 33
                    || checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED;
            boolean exact = true;
            if (Build.VERSION.SDK_INT >= 31) {
                AlarmManager am = (AlarmManager) getSystemService(Context.ALARM_SERVICE);
                exact = am != null && am.canScheduleExactAlarms();
            }
            JSONObject o = new JSONObject();
            try {
                o.put("native", true);
                NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
                boolean enabled = nm == null || nm.areNotificationsEnabled();
                o.put("notifications", notif && enabled);
                o.put("notificationPermission", notif);
                o.put("notificationsEnabled", enabled);
                o.put("exactAlarms", exact);
                o.put("serviceRunning", RelayService.isRunning());
                o.put("paired", RelayApi.hasSession(MainActivity.this));
                o.put("lastPollAt", RelayService.lastPollAt());
                o.put("lastPollError", RelayService.lastPollError());
                o.put("lastStateFlights", RelayService.lastStateFlights());
                o.put("lastAlertAt", RelayService.lastAlertAt());
                o.put("lastAlertTitle", RelayService.lastAlertTitle());
                o.put("lastAlertError", RelayService.lastAlertError());
                o.put("followId", RelayApi.prefs(MainActivity.this).getString("follow_flight_id", ""));
                o.put("version", "1.0.0");
            } catch (Exception ignored) {
            }
            return o.toString();
        }
    }
}
