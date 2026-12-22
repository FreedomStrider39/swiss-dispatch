package com.swissdispatch.mobile;

import android.app.Activity;
import android.app.KeyguardManager;
import android.app.NotificationManager;
import android.content.Context;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioAttributes;
import android.media.Ringtone;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/** Full-screen native TOD alarm with looping ringtone, vibration, Stop alarm and Pause MSFS. */
public class AlarmActivity extends Activity {
    private Ringtone ringtone;
    private Vibrator vibrator;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private TextView timeView;
    private boolean stopped = false;
    private Object flightId;

    private final Runnable ticker = new Runnable() {
        @Override
        public void run() {
            if (stopped) return;
            if (timeView != null) {
                timeView.setText(new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date()));
            }
            handler.postDelayed(this, 1000);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
            try {
                KeyguardManager km = (KeyguardManager) getSystemService(Context.KEYGUARD_SERVICE);
                if (km != null) km.requestDismissKeyguard(this, null);
            } catch (Exception ignored) {
            }
        }
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
                | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
                | WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                | WindowManager.LayoutParams.FLAG_FULLSCREEN);

        String flt = "Flight";
        String origin = "N/A";
        String dest = "N/A";
        try {
            JSONObject info = new JSONObject(getIntent().getStringExtra("info") == null
                    ? "{}" : getIntent().getStringExtra("info"));
            flightId = info.opt("flight_id");
            flt = info.optString("flight_number", "Flight");
            origin = info.optString("origin", "N/A");
            dest = info.optString("dest", "N/A");
        } catch (Exception ignored) {
        }

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(dp(22), dp(36), dp(22), dp(26));
        GradientDrawable bg = new GradientDrawable(
                GradientDrawable.Orientation.TL_BR,
                new int[]{0xFF26070B, 0xFF070A0F, 0xFF111823});
        root.setBackground(bg);

        TextView badge = new TextView(this);
        badge.setText("●  LX DISPATCH ALARM");
        badge.setTextColor(0xFFFF8F92);
        badge.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        badge.setTypeface(Typeface.DEFAULT_BOLD);
        badge.setLetterSpacing(0.14f);
        badge.setGravity(Gravity.CENTER);
        root.addView(badge);

        TextView title = new TextView(this);
        title.setText("TOD REACHED");
        title.setTextColor(Color.WHITE);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 34);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setGravity(Gravity.CENTER);
        title.setPadding(0, dp(18), 0, dp(6));
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("START DESCENT NOW");
        sub.setTextColor(0xFFFFA3A6);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        sub.setTypeface(Typeface.DEFAULT_BOLD);
        sub.setLetterSpacing(0.08f);
        sub.setGravity(Gravity.CENTER);
        root.addView(sub);

        TextView flight = new TextView(this);
        flight.setText(flt + "  " + origin + " → " + dest);
        flight.setTextColor(0xFFE7EDF5);
        flight.setTextSize(TypedValue.COMPLEX_UNIT_SP, 19);
        flight.setTypeface(Typeface.DEFAULT_BOLD);
        flight.setGravity(Gravity.CENTER);
        flight.setPadding(0, dp(20), 0, dp(10));
        root.addView(flight);

        timeView = new TextView(this);
        timeView.setTextColor(Color.WHITE);
        timeView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 44);
        timeView.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        timeView.setGravity(Gravity.CENTER);
        timeView.setPadding(0, dp(6), 0, dp(22));
        root.addView(timeView);

        Button stop = new Button(this);
        stop.setText("STOP ALARM");
        stop.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        stop.setTextColor(Color.WHITE);
        stop.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable stopBg = new GradientDrawable();
        stopBg.setColor(0xFFE60005);
        stopBg.setCornerRadius(dp(14));
        stop.setBackground(stopBg);
        LinearLayout.LayoutParams btnLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(58));
        btnLp.setMargins(0, 0, 0, dp(12));
        stop.setLayoutParams(btnLp);
        stop.setOnClickListener(v -> {
            stopAlarm();
            finish();
        });
        root.addView(stop);

        Button pause = new Button(this);
        pause.setText("PAUSE MSFS");
        pause.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        pause.setTextColor(Color.WHITE);
        pause.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable pauseBg = new GradientDrawable();
        pauseBg.setColor(0xFF1C2430);
        pauseBg.setCornerRadius(dp(14));
        pauseBg.setStroke(dp(1), 0xFF3A4657);
        pause.setBackground(pauseBg);
        pause.setLayoutParams(new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(58)));
        pause.setOnClickListener(v -> {
            pause.setEnabled(false);
            final Object fid = flightId;
            stopAlarm();
            new Thread(() -> RelayApi.sendCommand(getApplicationContext(), "pause", fid)).start();
            finish();
        });
        root.addView(pause);

        TextView hint = new TextView(this);
        hint.setText("Sound and vibration loop until you stop the alarm.\nKeep LX Dispatch installed and the PC Dispatch app online for SimConnect actions.");
        hint.setTextColor(0xFF8E99A8);
        hint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        hint.setGravity(Gravity.CENTER);
        hint.setPadding(dp(8), dp(18), dp(8), 0);
        root.addView(hint);

        setContentView(root);
        try {
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.cancel(9010);
        } catch (Exception ignored) {
        }
        startAlarmSound();
        handler.post(ticker);
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    private void startAlarmSound() {
        try {
            Uri uri = RelayService.soundUriForKey(this, "alarm_sound_uri", RingtoneManager.TYPE_ALARM);
            if (uri != null) {
                ringtone = RingtoneManager.getRingtone(this, uri);
                if (ringtone != null) {
                    if (Build.VERSION.SDK_INT >= 21) {
                        ringtone.setAudioAttributes(new AudioAttributes.Builder()
                                .setUsage(AudioAttributes.USAGE_ALARM)
                                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                                .build());
                    }
                    if (Build.VERSION.SDK_INT >= 28) ringtone.setLooping(true);
                    ringtone.play();
                }
            }
        } catch (Exception ignored) {
        }
        try {
            vibrator = (Vibrator) getSystemService(Context.VIBRATOR_SERVICE);
            if (RelayService.vibrationEnabled(this) && vibrator != null && vibrator.hasVibrator()) {
                long[] pattern = {0, 600, 250, 600, 250, 900};
                if (Build.VERSION.SDK_INT >= 26) {
                    vibrator.vibrate(VibrationEffect.createWaveform(pattern, 0));
                } else {
                    vibrator.vibrate(pattern, 0);
                }
            }
        } catch (Exception ignored) {
        }
    }

    private void stopAlarm() {
        stopped = true;
        handler.removeCallbacksAndMessages(null);
        try {
            if (ringtone != null && ringtone.isPlaying()) ringtone.stop();
        } catch (Exception ignored) {
        }
        try {
            if (vibrator != null) vibrator.cancel();
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onBackPressed() {
        stopAlarm();
        finish();
    }

    @Override
    protected void onDestroy() {
        stopAlarm();
        super.onDestroy();
    }
}
