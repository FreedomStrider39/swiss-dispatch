package com.swissdispatch.mobile;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Restarts the relay monitor after reboot/update when a pilot session is paired. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        try {
            if (RelayApi.hasSession(context)) RelayService.start(context);
        } catch (Exception ignored) {
        }
    }
}
