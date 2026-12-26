package com.swissdispatch.mobile;

import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.graphics.BitmapFactory;

import org.json.JSONObject;

/** Receives exact AlarmManager broadcasts for departure reminders and the TOD alarm. */
public class AlarmReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context ctx, Intent intent) {
        try {
            if (!RelayApi.hasSession(ctx)) return;
            RelayService.createChannels(ctx);
            String type = intent.getStringExtra("type");
            JSONObject info = new JSONObject(intent.getStringExtra("info") == null ? "{}" : intent.getStringExtra("info"));
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;

            if ("tod".equals(type)) {
                if (!RelayService.prefEnabled(ctx, "tod")) return;
                String flt = info.optString("flight_number", "Flight");
                String origin = info.optString("origin", "N/A");
                String dest = info.optString("dest", "N/A");
                Intent act = new Intent(ctx, AlarmActivity.class);
                act.putExtra("info", info.toString());
                act.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP);
                PendingIntent full = PendingIntent.getActivity(ctx, 9001, act,
                        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
                Notification n = new Notification.Builder(ctx, RelayService.channelFor(ctx, true))
                        .setSmallIcon(R.drawable.ic_stat_swiss)
                        .setLargeIcon(BitmapFactory.decodeResource(ctx.getResources(), R.mipmap.ic_launcher))
                        .setContentTitle("TOD reached - start descent")
                        .setContentText("Flight " + flt + " from " + origin + " to " + dest + " - top of descent reached. Tap to open the alarm.")
                        .setStyle(new Notification.BigTextStyle().bigText(
                                "Flight " + flt + " from " + origin + " to " + dest + " — top of descent reached. Tap Stop alarm or Pause MSFS."))
                        .setCategory(Notification.CATEGORY_ALARM)
                        .setFullScreenIntent(full, true)
                        .setContentIntent(full)
                        .setAutoCancel(false)
                        .setOngoing(true)
                        .setVisibility(Notification.VISIBILITY_PUBLIC)
                        .setWhen(System.currentTimeMillis())
                        .setShowWhen(true)
                        .build();
                nm.notify(9010, n);
                try {
                    ctx.startActivity(act);
                } catch (Exception ignored) {
                }
                return;
            }

            if ("departure".equals(type)) {
                if (!RelayService.prefEnabled(ctx, "departure")) return;
                String firedKey = info.optString("fired_key", "");
                if (!firedKey.isEmpty()) {
                    if (RelayApi.prefs(ctx).getBoolean("fired:" + firedKey, false)) return;
                    RelayApi.prefs(ctx).edit().putBoolean("fired:" + firedKey, true).apply();
                }
                int t = info.optInt("threshold", 30);
                int variantIndex = info.optInt("variant_index", 0);
                String flt = info.optString("flight_number", "Flight");
                String origin = info.optString("origin", "N/A");
                String dest = info.optString("dest", "N/A");
                String originCity = info.optString("origin_city", origin);
                String destCity = info.optString("dest_city", dest);
                long etdMs = info.optLong("etd_ms", 0L);
                String gate = info.optString("dep_gate", "");
                double remainingMin = etdMs > 0 ? (etdMs - System.currentTimeMillis()) / 60000.0 : t;
                String[] msg = RelayService.buildPreflightNotification(
                        flt, originCity, destCity, gate, Math.max(0, remainingMin), variantIndex);
                String title = msg[0];
                String body = msg[1];
                Intent open = new Intent(ctx, MainActivity.class);
                open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
                PendingIntent pi = PendingIntent.getActivity(ctx, 3, open,
                        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
                Notification n = new Notification.Builder(ctx, RelayService.channelForType(ctx, "departure"))
                        .setSmallIcon(R.drawable.ic_stat_swiss)
                        .setLargeIcon(BitmapFactory.decodeResource(ctx.getResources(), R.mipmap.ic_launcher))
                        .setContentTitle(title)
                        .setContentText(body)
                        .setStyle(new Notification.BigTextStyle().bigText(body))
                        .setAutoCancel(true)
                        .setContentIntent(pi)
                        .setCategory(Notification.CATEGORY_EVENT)
                        .build();
                nm.notify(RelayService.notifId("dep:" + firedKey), n);
            }
        } catch (Exception ignored) {
        }
    }
}
