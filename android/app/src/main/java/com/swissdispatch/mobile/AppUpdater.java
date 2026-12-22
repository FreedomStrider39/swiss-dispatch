package com.swissdispatch.mobile;

import android.app.Activity;
import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.BitmapFactory;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Locale;

/** In-app auto-updater for the LX Dispatch Android wrapper (GitHub Releases APK). */
public final class AppUpdater {
    private static final String REPO = "FreedomStrider39/swiss-dispatch";
    private static final String API_URL = "https://api.github.com/repos/" + REPO + "/releases/latest";
    private static final String ASSET_NAME = "LX-Dispatch-android.apk";
    private static final String PREFS = "lx_updater";
    private static final long APP_CHECK_MS = 15 * 60 * 1000L;
    private static final long BACKGROUND_CHECK_MS = 6 * 60 * 60 * 1000L;
    private static final Object LOCK = new Object();
    private static volatile boolean checking = false;

    private AppUpdater() {}

    private static SharedPreferences prefs(Context ctx) {
        return ctx.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static String currentVersion(Context ctx) {
        try {
            return String.valueOf(ctx.getPackageManager().getPackageInfo(ctx.getPackageName(), 0).versionName);
        } catch (Exception e) {
            return "0.0.0";
        }
    }

    private static int[] parseVersion(String value) {
        String text = value == null ? "" : value.trim();
        if (text.startsWith("v") || text.startsWith("V")) text = text.substring(1);
        String main = text.split("[-+]", 2)[0];
        String[] pieces = main.split("\\.");
        int[] out = new int[pieces.length];
        for (int i = 0; i < pieces.length; i++) {
            try {
                out[i] = Integer.parseInt(pieces[i].replaceAll("[^0-9]", ""));
            } catch (Exception e) {
                out[i] = 0;
            }
        }
        return out;
    }

    static boolean isNewer(String candidate, String current) {
        int[] a = parseVersion(candidate);
        int[] b = parseVersion(current);
        if (a.length == 0) return false;
        int width = Math.max(a.length, b.length);
        for (int i = 0; i < width; i++) {
            int av = i < a.length ? a[i] : 0;
            int bv = i < b.length ? b[i] : 0;
            if (av != bv) return av > bv;
        }
        return false;
    }

    static boolean autoUpdateEnabled(Context ctx) {
        return RelayApi.prefs(ctx).getBoolean("pref_auto_update", false);
    }

    static boolean canInstall(Context ctx) {
        if (Build.VERSION.SDK_INT >= 26) {
            try {
                return ctx.getPackageManager().canRequestPackageInstalls();
            } catch (Exception e) {
                return false;
            }
        }
        return true;
    }

    static boolean isReady(Context ctx) {
        SharedPreferences sp = prefs(ctx);
        String path = sp.getString("apk_path", "");
        String version = sp.getString("ready_version", "");
        if (path.isEmpty() || version.isEmpty()) return false;
        if (!isNewer(version, currentVersion(ctx))) return false;
        File apk = new File(path);
        return apk.isFile() && apk.length() > 0;
    }

    static JSONObject status(Context ctx) {
        JSONObject o = new JSONObject();
        try {
            SharedPreferences sp = prefs(ctx);
            String current = currentVersion(ctx);
            String latest = sp.getString("latest", "");
            o.put("current", current);
            o.put("latest", latest);
            o.put("available", isNewer(latest, current));
            o.put("ready", isReady(ctx));
            o.put("version", sp.getString("ready_version", latest));
            o.put("downloading", sp.getBoolean("downloading", false));
            o.put("checking", checking);
            o.put("error", sp.getString("error", ""));
            o.put("can_install", canInstall(ctx));
            o.put("checked_at", sp.getLong("checked_at", 0L));
        } catch (Exception ignored) {
        }
        return o;
    }

    public static void checkAsync(final Context ctx, final boolean force, final Runnable onDone) {
        final Context app = ctx.getApplicationContext();
        synchronized (LOCK) {
            if (checking) {
                runOnUi(ctx, onDone);
                return;
            }
            SharedPreferences sp = prefs(app);
            long now = System.currentTimeMillis();
            if (!force && now - sp.getLong("checked_at", 0L) < APP_CHECK_MS) {
                runOnUi(ctx, onDone);
                return;
            }
            checking = true;
        }
        new Thread(() -> {
            try {
                doCheck(app);
            } catch (Exception e) {
                prefs(app).edit().putString("error", shortError(e)).putLong("checked_at", System.currentTimeMillis()).apply();
            } finally {
                synchronized (LOCK) {
                    checking = false;
                }
                runOnUi(ctx, onDone);
            }
        }, "lx-updater").start();
    }

    /** Called from the foreground relay service: check every few hours and download in background. */
    static void backgroundCheck(Context ctx) {
        Context app = ctx.getApplicationContext();
        if (!autoUpdateEnabled(app)) return;
        SharedPreferences sp = prefs(app);
        long now = System.currentTimeMillis();
        if (now - sp.getLong("checked_at", 0L) < BACKGROUND_CHECK_MS && !isReady(app)) return;
        if (checking) return;
        checkAsync(app, false, null);
    }

    private static void runOnUi(Context ctx, Runnable action) {
        if (action == null) return;
        if (ctx instanceof Activity) {
            Activity activity = (Activity) ctx;
            activity.runOnUiThread(action);
        } else {
            action.run();
        }
    }

    private static String shortError(Exception e) {
        String msg = e == null ? "" : String.valueOf(e.getMessage());
        return msg.length() > 180 ? msg.substring(0, 180) : msg;
    }

    private static String readText(InputStream in) throws IOException {
        BufferedInputStream bis = new BufferedInputStream(in);
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int n;
        while ((n = bis.read(buf)) > 0) out.write(buf, 0, n);
        return new String(out.toByteArray(), StandardCharsets.UTF_8);
    }

    private static String sha256(File file) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        InputStream in = new BufferedInputStream(new java.io.FileInputStream(file));
        try {
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) md.update(buf, 0, n);
        } finally {
            try { in.close(); } catch (Exception ignored) {}
        }
        StringBuilder sb = new StringBuilder();
        for (byte b : md.digest()) sb.append(String.format(Locale.US, "%02x", b & 0xff));
        return sb.toString();
    }

    private static void doCheck(Context app) throws Exception {
        SharedPreferences sp = prefs(app);
        String current = currentVersion(app);
        HttpURLConnection api = (HttpURLConnection) new URL(API_URL).openConnection();
        api.setConnectTimeout(15000);
        api.setReadTimeout(20000);
        api.setInstanceFollowRedirects(true);
        api.setRequestProperty("User-Agent", "LX-Dispatch-Android/" + current);
        api.setRequestProperty("Accept", "application/vnd.github+json");
        api.setRequestProperty("Cache-Control", "no-cache");
        String body;
        int code = api.getResponseCode();
        if (code != 200) {
            api.disconnect();
            throw new IOException("Update check HTTP " + code);
        }
        InputStream in = api.getInputStream();
        try {
            body = readText(in);
        } finally {
            try { in.close(); } catch (Exception ignored) {}
            api.disconnect();
        }
        JSONObject release = new JSONObject(body);
        String tag = release.optString("tag_name", "").trim();
        if (tag.isEmpty()) tag = release.optString("name", "").trim();
        String latest = tag.startsWith("v") || tag.startsWith("V") ? tag.substring(1) : tag;
        if (latest.isEmpty()) throw new IOException("Update feed has no version");

        JSONArray assets = release.optJSONArray("assets");
        JSONObject apkAsset = null;
        if (assets != null) {
            for (int i = 0; i < assets.length(); i++) {
                JSONObject asset = assets.optJSONObject(i);
                if (asset != null && ASSET_NAME.equals(asset.optString("name", ""))) {
                    apkAsset = asset;
                    break;
                }
            }
        }
        SharedPreferences.Editor ed = sp.edit();
        ed.putString("latest", latest).putLong("checked_at", System.currentTimeMillis());
        ed.remove("error");
        ed.apply();

        if (!isNewer(latest, current)) {
            if (!isReady(app)) ed.remove("ready_version").remove("apk_path").apply();
            return;
        }
        if (apkAsset == null) {
            ed.putString("error", "Release " + latest + " has no Android APK yet").apply();
            return;
        }
        if (isReady(app) && latest.equals(sp.getString("ready_version", ""))) return;

        String downloadUrl = apkAsset.optString("browser_download_url", "");
        if (downloadUrl.isEmpty()) throw new IOException("APK download URL missing");
        long expectedSize = apkAsset.optLong("size", 0L);
        String digest = apkAsset.optString("digest", "");
        String expectedSha = "";
        if (digest != null && digest.toLowerCase(Locale.US).startsWith("sha256:")) {
            expectedSha = digest.substring(digest.indexOf(':') + 1).trim().toLowerCase(Locale.US);
        }

        ed.putBoolean("downloading", true).apply();
        File dir = new File(app.getFilesDir(), "updates");
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("Cannot create updates folder");
        File target = new File(dir, "lx-dispatch-" + latest + ".apk");
        File part = new File(dir, "lx-dispatch-" + latest + ".apk.part");
        if (part.exists() && !part.delete()) throw new IOException("Cannot clean old partial download");

        HttpURLConnection dl = (HttpURLConnection) new URL(downloadUrl).openConnection();
        dl.setConnectTimeout(20000);
        dl.setReadTimeout(120000);
        dl.setInstanceFollowRedirects(true);
        dl.setRequestProperty("User-Agent", "LX-Dispatch-Android/" + current);
        dl.setRequestProperty("Cache-Control", "no-cache");
        int dlCode = dl.getResponseCode();
        if (dlCode != 200) {
            ed.putBoolean("downloading", false).apply();
            dl.disconnect();
            throw new IOException("APK download HTTP " + dlCode);
        }
        try (InputStream din = new BufferedInputStream(dl.getInputStream());
             FileOutputStream fos = new FileOutputStream(part)) {
            byte[] buf = new byte[65536];
            int n;
            while ((n = din.read(buf)) > 0) fos.write(buf, 0, n);
        } finally {
            try { dl.disconnect(); } catch (Exception ignored) {}
        }
        long size = part.length();
        if (expectedSize > 0 && size != expectedSize) {
            //noinspection ResultOfMethodCallIgnored
            part.delete();
            ed.putBoolean("downloading", false).apply();
            throw new IOException("APK size mismatch");
        }
        if (!expectedSha.isEmpty()) {
            String actualSha = sha256(part);
            if (!expectedSha.equals(actualSha)) {
                //noinspection ResultOfMethodCallIgnored
                part.delete();
                ed.putBoolean("downloading", false).apply();
                throw new IOException("APK checksum mismatch");
            }
        }
        if (target.exists()) {
            //noinspection ResultOfMethodCallIgnored
            target.delete();
        }
        if (!part.renameTo(target)) {
            //noinspection ResultOfMethodCallIgnored
            part.delete();
            ed.putBoolean("downloading", false).apply();
            throw new IOException("Could not save downloaded APK");
        }
        File[] old = dir.listFiles();
        if (old != null) {
            for (File f : old) {
                if (!f.equals(target)) {
                    //noinspection ResultOfMethodCallIgnored
                    f.delete();
                }
            }
        }
        ed.putBoolean("downloading", false)
          .putString("ready_version", latest)
          .putString("apk_path", target.getAbsolutePath())
          .remove("error")
          .apply();
        notifyReady(app, latest);
    }

    private static void notifyReady(Context ctx, String version) {
        try {
            RelayService.createChannels(ctx);
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            Intent open = new Intent(ctx, MainActivity.class);
            open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            open.putExtra("auto_install_update", true);
            PendingIntent pi = PendingIntent.getActivity(ctx, 77, open,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            String text = "LX Dispatch v" + version + " has been downloaded. Tap to install; Android will ask you to confirm.";
            Notification n = new Notification.Builder(ctx, RelayService.channelFor(ctx, false))
                    .setSmallIcon(R.drawable.ic_stat_swiss)
                    .setLargeIcon(BitmapFactory.decodeResource(ctx.getResources(), R.mipmap.ic_launcher))
                    .setContentTitle("LX Dispatch update ready")
                    .setContentText("Version " + version + " downloaded. Tap to install.")
                    .setStyle(new Notification.BigTextStyle().bigText(text))
                    .setAutoCancel(true)
                    .setContentIntent(pi)
                    .setCategory(Notification.CATEGORY_STATUS)
                    .build();
            nm.notify(9999, n);
        } catch (Exception ignored) {
        }
    }

    /** Open Android's installer for the downloaded APK; requests install permission first if needed. */
    static boolean installDownloaded(Activity activity) {
        if (activity == null) return false;
        SharedPreferences sp = prefs(activity);
        String path = sp.getString("apk_path", "");
        File apk = new File(path);
        if (path.isEmpty() || !apk.isFile()) return false;
        if (!canInstall(activity)) {
            sp.edit().putBoolean("pending_install", true).apply();
            try {
                Intent i = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + activity.getPackageName()));
                activity.startActivity(i);
                Toast.makeText(activity,
                        "Allow install unknown apps for LX Dispatch, then come back to install the update.",
                        Toast.LENGTH_LONG).show();
            } catch (Exception e) {
                try {
                    activity.startActivity(new Intent(Settings.ACTION_SECURITY_SETTINGS));
                } catch (Exception ignored) {
                }
            }
            return false;
        }
        try {
            Uri uri = FileProvider.getUriForFile(activity,
                    activity.getPackageName() + ".fileprovider", apk);
            Intent i = new Intent(Intent.ACTION_VIEW);
            i.setDataAndType(uri, "application/vnd.android.package-archive");
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            activity.startActivity(i);
            return true;
        } catch (Exception e) {
            sp.edit().putString("error", "Installer failed: " + shortError(e)).apply();
            return false;
        }
    }

    /** After the user grants "install unknown apps", resume the pending install once. */
    static boolean consumePendingInstall(Activity activity) {
        if (activity == null) return false;
        SharedPreferences sp = prefs(activity);
        if (!sp.getBoolean("pending_install", false)) return false;
        if (!canInstall(activity)) return false;
        sp.edit().putBoolean("pending_install", false).apply();
        return true;
    }
}
