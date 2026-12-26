package com.swissdispatch.mobile;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;

/** Tiny Supabase REST/relay helper shared by the foreground service and alarm activity. */
final class RelayApi {
    static final String PREFS = "lx_dispatch_native";
    private static final String LEGACY_SUPABASE = "https://pzvdjaaayjvnwkmodrhf.supabase.co";
    private static final String EDGE_RELAY = "https://swiss-dispatch-relay.swissdispatch.workers.dev";

    private RelayApi() {}

    /** Existing paired installs keep the old Supabase URL in prefs; route them via the edge. */
    private static String baseUrl(SharedPreferences p) {
        return str(p, "supabaseUrl").replace(LEGACY_SUPABASE, EDGE_RELAY);
    }

    static SharedPreferences prefs(Context ctx) {
        return ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static boolean hasSession(Context ctx) {
        SharedPreferences p = prefs(ctx);
        return !str(p, "pair").isEmpty() && !str(p, "supabaseUrl").isEmpty();
    }

    static String str(SharedPreferences p, String key) {
        String v = p.getString(key, "");
        return v == null ? "" : v;
    }

    private static String isoNow() {
        SimpleDateFormat f = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        f.setTimeZone(TimeZone.getTimeZone("UTC"));
        return f.format(new Date());
    }

    private static String readAll(InputStream in) throws Exception {
        if (in == null) return "";
        StringBuilder sb = new StringBuilder();
        try (BufferedReader br = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8))) {
            String line;
            while ((line = br.readLine()) != null) sb.append(line);
        }
        return sb.toString();
    }

    private static JSONObject parseOrNull(String text) {
        try { return new JSONObject(text); } catch (Exception e) { return null; }
    }

    private static JSONObject request(
            String method, String urlStr, String apiKey, String bearer, JSONObject body, int timeoutMs
    ) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(urlStr).openConnection();
        conn.setRequestMethod(method);
        conn.setConnectTimeout(timeoutMs);
        conn.setReadTimeout(timeoutMs);
        conn.setRequestProperty("apikey", apiKey);
        conn.setRequestProperty("Authorization", "Bearer " + bearer);
        conn.setRequestProperty("Accept", "application/json");
        if (body != null) {
            conn.setRequestProperty("Content-Type", "application/json");
            conn.setDoOutput(true);
            byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
            try (OutputStream os = conn.getOutputStream()) { os.write(bytes); }
        }
        int code = conn.getResponseCode();
        InputStream stream = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
        String text = readAll(stream);
        conn.disconnect();
        if (code >= 400) {
            throw new HttpStatusException(code, text);
        }
        return parseOrNull(text);
    }

    static class HttpStatusException extends Exception {
        final int code;
        HttpStatusException(int code, String body) {
            super("HTTP " + code + ": " + (body == null ? "" : body));
            this.code = code;
        }
    }

    private static boolean refresh(Context ctx, SharedPreferences p) {
        String url = baseUrl(p);
        String anon = str(p, "anonKey");
        String refresh = str(p, "refreshToken");
        if (url.isEmpty() || refresh.isEmpty()) return false;
        try {
            JSONObject body = new JSONObject().put("refresh_token", refresh);
            JSONObject data = request("POST", url + "/auth/v1/token?grant_type=refresh_token", anon, anon, body, 15000);
            if (data == null || !data.has("access_token")) return false;
            String access = data.optString("access_token", "");
            String newRefresh = data.optString("refresh_token", refresh);
            long expiresIn = data.optLong("expires_in", 3600);
            p.edit()
                    .putString("accessToken", access)
                    .putString("refreshToken", newRefresh)
                    .putLong("expiresAt", System.currentTimeMillis() + expiresIn * 1000L)
                    .apply();
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    private static String ensureAccessToken(Context ctx, SharedPreferences p) {
        String access = str(p, "accessToken");
        long expiresAt = p.getLong("expiresAt", 0L);
        if (expiresAt > 0 && expiresAt < System.currentTimeMillis() + 90000L) {
            refresh(ctx, p);
            access = str(p, "accessToken");
        }
        return access;
    }

    static JSONObject fetchState(Context ctx) throws Exception {
        SharedPreferences p = prefs(ctx);
        String url = baseUrl(p);
        String anon = str(p, "anonKey");
        String pair = str(p, "pair");
        if (url.isEmpty() || pair.isEmpty()) return null;
        String kind = "mobile_state_" + pair;
        String endpoint = url + "/rest/v1/flight_events?kind=eq."
                + URLEncoder.encode(kind, "UTF-8") + "&select=detail&order=id.desc&limit=1";
        String access = ensureAccessToken(ctx, p);
        try {
            return fetchDetail(endpoint, anon, access);
        } catch (HttpStatusException e) {
            if (e.code == 401 && refresh(ctx, p)) {
                access = str(p, "accessToken");
                return fetchDetail(endpoint, anon, access);
            }
            throw e;
        }
    }

    private static JSONObject fetchDetail(String endpoint, String anon, String access) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(endpoint).openConnection();
        conn.setRequestMethod("GET");
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(15000);
        conn.setRequestProperty("apikey", anon);
        conn.setRequestProperty("Authorization", "Bearer " + access);
        conn.setRequestProperty("Accept", "application/json");
        int code = conn.getResponseCode();
        InputStream stream = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
        String text = readAll(stream);
        conn.disconnect();
        if (code >= 400) throw new HttpStatusException(code, text);
        JSONArray arr = new JSONArray(text);
        if (arr.length() == 0) return null;
        JSONObject row = arr.optJSONObject(0);
        if (row == null) return null;
        String detail = row.optString("detail", "");
        if (detail.isEmpty()) return null;
        return new JSONObject(detail);
    }

    static void sendCommand(Context ctx, String command, Object flightId) {
        try {
            SharedPreferences p = prefs(ctx);
            String url = baseUrl(p);
            String anon = str(p, "anonKey");
            String pair = str(p, "pair");
            if (url.isEmpty() || pair.isEmpty()) return;
            String access = ensureAccessToken(ctx, p);
            JSONObject detail = new JSONObject();
            detail.put("token", pair);
            detail.put("command", command);
            detail.put("flight_id", flightId == null ? JSONObject.NULL : flightId);
            detail.put("status", "pending");
            detail.put("at", isoNow());
            detail.put("user_id", str(p, "userId"));
            JSONObject body = new JSONObject();
            body.put("kind", "mobile_cmd_" + pair);
            body.put("detail", detail.toString());
            body.put("at_utc", isoNow());
            String endpoint = url + "/rest/v1/flight_events";
            try {
                request("POST", endpoint, anon, access, body, 15000);
            } catch (HttpStatusException e) {
                if (e.code == 401 && refresh(ctx, p)) {
                    access = str(p, "accessToken");
                    request("POST", endpoint, anon, access, body, 15000);
                }
            }
        } catch (Exception ignored) {
        }
    }
}
