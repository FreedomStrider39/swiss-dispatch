package com.swissdispatch.mobile;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;

/** Remembers a swiped-away followed-flight notification so it is not re-posted. */
public class FollowDismissReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        try {
            String id = intent == null ? "" : intent.getStringExtra("flight_id");
            if (id == null || id.isEmpty()) return;
            SharedPreferences prefs = RelayApi.prefs(context);
            SharedPreferences.Editor ed = prefs.edit();
            ed.putString("follow_dismissed_id", id);
            if (id.equals(prefs.getString("follow_flight_id", ""))) {
                ed.remove("follow_flight_id");
            }
            ed.apply();
            RelayService.cancelFollowById(context, id);
        } catch (Exception ignored) {
        }
    }
}
