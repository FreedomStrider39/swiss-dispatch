package com.swissdispatch.mobile;

import android.app.Activity;
import android.app.KeyguardManager;
import android.app.NotificationManager;
import android.content.Context;
import android.content.Intent;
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
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.SeekBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.Random;

/** Full-screen native TOD alarm with looping ringtone, snooze and puzzle-to-stop. */
public class AlarmActivity extends Activity {
    private Ringtone ringtone;
    private Vibrator vibrator;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private TextView timeView;
    private boolean stopped = false;
    private Object flightId;
    private JSONObject alarmInfo = new JSONObject();
    private LinearLayout puzzleBox;
    private LinearLayout slideBox;
    private TextView puzzleTitle;
    private TextView puzzleQuestion;
    private TextView puzzleError;
    private EditText puzzleInput;
    private SeekBar slideToStop;
    private Button stopButton;
    private String puzzleWord = "";
    private int puzzleAnswer = 0;
    private int puzzlesRemaining = 1;
    private final Random random = new Random();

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
        if (getIntent() != null && getIntent().getBooleanExtra("stop_alarm", false)) {
            stopAlarm();
            finish();
            return;
        }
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
            alarmInfo = new JSONObject(getIntent().getStringExtra("info") == null
                    ? "{}" : getIntent().getStringExtra("info"));
            flightId = alarmInfo.opt("flight_id");
            flt = alarmInfo.optString("flight_number", "Flight");
            origin = alarmInfo.optString("origin", "N/A");
            dest = alarmInfo.optString("dest", "N/A");
        } catch (Exception ignored) {
        }
        if (!"test-tod".equals(alarmInfo.optString("key", "")) && !RelayService.prefEnabled(this, "tod")) {
            stopAlarm();
            finish();
            return;
        }
        final boolean puzzleOn = RelayService.puzzleEnabled(this);
        final int snoozeCount = alarmInfo.optInt("snooze_count", 0);
        final int snoozeMax = RelayService.snoozeMax(this);
        final int snoozeMin = RelayService.snoozeMinutes(this);

        ScrollViewWrapper scrollWrap = new ScrollViewWrapper(this);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(dp(22), dp(30), dp(22), dp(24));
        GradientDrawable bg = new GradientDrawable(
                GradientDrawable.Orientation.TL_BR,
                new int[]{0xFF26070B, 0xFF070A0F, 0xFF111823});
        root.setBackground(bg);
        scrollWrap.addView(root);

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
        title.setPadding(0, dp(14), 0, dp(4));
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
        flight.setPadding(0, dp(14), 0, dp(6));
        root.addView(flight);

        timeView = new TextView(this);
        timeView.setTextColor(Color.WHITE);
        timeView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 44);
        timeView.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        timeView.setGravity(Gravity.CENTER);
        timeView.setPadding(0, dp(2), 0, dp(14));
        root.addView(timeView);

        stopButton = new Button(this);
        stopButton.setText(puzzleOn ? "TYPE WORD TO STOP ALARM" : "STOP ALARM");
        stopButton.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        stopButton.setTextColor(Color.WHITE);
        stopButton.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable stopBg = new GradientDrawable();
        stopBg.setColor(0xFFE60005);
        stopBg.setCornerRadius(dp(14));
        stopButton.setBackground(stopBg);
        LinearLayout.LayoutParams btnLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(58));
        btnLp.setMargins(0, 0, 0, dp(10));
        stopButton.setLayoutParams(btnLp);
        stopButton.setOnClickListener(v -> {
            if (RelayService.puzzleEnabled(this)) {
                showPuzzle();
            } else {
                stopAlarm();
                finish();
            }
        });
        root.addView(stopButton);
        stopButton.setVisibility(View.GONE);

        // Normal slide-to-stop control (shown when puzzle mode is OFF).
        slideBox = new LinearLayout(this);
        slideBox.setOrientation(LinearLayout.VERTICAL);
        slideBox.setGravity(Gravity.CENTER_HORIZONTAL);
        slideBox.setPadding(dp(4), dp(4), dp(4), dp(10));
        TextView slideLabel = new TextView(this);
        slideLabel.setText("SLIDE TO STOP ALARM");
        slideLabel.setTextColor(0xFFFF8F92);
        slideLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        slideLabel.setTypeface(Typeface.DEFAULT_BOLD);
        slideLabel.setLetterSpacing(0.1f);
        slideLabel.setGravity(Gravity.CENTER);
        slideLabel.setPadding(0, 0, 0, dp(10));
        slideBox.addView(slideLabel);
        slideToStop = new SeekBar(this);
        slideToStop.setMax(100);
        slideToStop.setProgress(0);
        slideToStop.setPadding(dp(8), dp(8), dp(8), dp(8));
        slideToStop.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                if (fromUser && progress >= 95) {
                    stopAlarm();
                    finish();
                }
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) { }
            @Override public void onStopTrackingTouch(SeekBar seekBar) {
                if (seekBar.getProgress() < 95 && !stopped) seekBar.setProgress(0);
            }
        });
        slideBox.addView(slideToStop);
        if (!puzzleOn) slideBox.setVisibility(View.VISIBLE); else slideBox.setVisibility(View.GONE);
        root.addView(slideBox);

        // Puzzle challenge (shown immediately while ringing when puzzle mode is enabled).
        puzzleBox = new LinearLayout(this);
        puzzleBox.setOrientation(LinearLayout.VERTICAL);
        puzzleBox.setGravity(Gravity.CENTER_HORIZONTAL);
        puzzleBox.setPadding(dp(12), dp(12), dp(12), dp(12));
        GradientDrawable boxBg = new GradientDrawable();
        boxBg.setColor(0xFF131A24);
        boxBg.setCornerRadius(dp(14));
        boxBg.setStroke(dp(1), 0xFFE60005);
        puzzleBox.setBackground(boxBg);
        LinearLayout.LayoutParams boxLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        boxLp.setMargins(0, 0, 0, dp(10));
        puzzleBox.setLayoutParams(boxLp);
        puzzleBox.setVisibility(View.GONE);

        puzzleTitle = new TextView(this);
        puzzleTitle.setText("TYPE THE WORD BELOW TO SWITCH OFF THE ALARM");
        puzzleTitle.setTextColor(0xFFFF8F92);
        puzzleTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        puzzleTitle.setTypeface(Typeface.DEFAULT_BOLD);
        puzzleTitle.setLetterSpacing(0.08f);
        puzzleTitle.setGravity(Gravity.CENTER);
        puzzleBox.addView(puzzleTitle);

        puzzleQuestion = new TextView(this);
        puzzleQuestion.setTextColor(Color.WHITE);
        puzzleQuestion.setTextSize(TypedValue.COMPLEX_UNIT_SP, 26);
        puzzleQuestion.setTypeface(Typeface.MONOSPACE, Typeface.BOLD);
        puzzleQuestion.setGravity(Gravity.CENTER);
        puzzleQuestion.setPadding(0, dp(10), 0, dp(10));
        puzzleBox.addView(puzzleQuestion);

        puzzleInput = new EditText(this);
        puzzleInput.setInputType(InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
                | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS);
        puzzleInput.setTextColor(Color.WHITE);
        puzzleInput.setHintTextColor(0xFF8E99A8);
        puzzleInput.setHint("Type the word");
        puzzleInput.setTextSize(TypedValue.COMPLEX_UNIT_SP, 22);
        puzzleInput.setGravity(Gravity.CENTER);
        puzzleInput.setSingleLine(true);
        puzzleBox.addView(puzzleInput);

        puzzleError = new TextView(this);
        puzzleError.setTextColor(0xFFFF8F92);
        puzzleError.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        puzzleError.setGravity(Gravity.CENTER);
        puzzleError.setPadding(0, dp(4), 0, dp(4));
        puzzleBox.addView(puzzleError);

        Button submit = new Button(this);
        submit.setText("UNLOCK ALARM");
        submit.setTextColor(Color.WHITE);
        submit.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable submitBg = new GradientDrawable();
        submitBg.setColor(0xFF2E8B3D);
        submitBg.setCornerRadius(dp(12));
        submit.setBackground(submitBg);
        submit.setOnClickListener(v -> checkPuzzle());
        puzzleBox.addView(submit);
        root.addView(puzzleBox);

        if (snoozeCount < snoozeMax) {
            Button snooze = new Button(this);
            snooze.setText("SNOOZE " + snoozeMin + " MIN  (" + snoozeCount + "/" + snoozeMax + " used)");
            snooze.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
            snooze.setTextColor(Color.WHITE);
            snooze.setTypeface(Typeface.DEFAULT_BOLD);
            GradientDrawable snoozeBg = new GradientDrawable();
            snoozeBg.setColor(0xFF33240A);
            snoozeBg.setCornerRadius(dp(14));
            snoozeBg.setStroke(dp(1), 0xFFE39A1F);
            snooze.setBackground(snoozeBg);
            LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, dp(54));
            slp.setMargins(0, 0, 0, dp(10));
            snooze.setLayoutParams(slp);
            snooze.setOnClickListener(v -> {
                try {
                    int next = snoozeCount + 1;
                    alarmInfo.put("snooze_count", next);
                    RelayService.scheduleAlarm(this, System.currentTimeMillis() + snoozeMin * 60000L, "tod", alarmInfo);
                    Toast.makeText(this, "Snoozed for " + snoozeMin + " min (" + next + "/" + snoozeMax + ")",
                            Toast.LENGTH_LONG).show();
                } catch (Exception ignored) {
                }
                stopAlarm();
                finish();
            });
            root.addView(snooze);
        }

        Button pause = new Button(this);
        pause.setText("PAUSE MSFS (ALARM CONTINUES)");
        pause.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        pause.setTextColor(Color.WHITE);
        pause.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable pauseBg = new GradientDrawable();
        pauseBg.setColor(0xFF1C2430);
        pauseBg.setCornerRadius(dp(14));
        pauseBg.setStroke(dp(1), 0xFF3A4657);
        pause.setBackground(pauseBg);
        pause.setLayoutParams(new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(50)));
        pause.setOnClickListener(v -> {
            pause.setEnabled(false);
            pause.setText("MSFS PAUSE SENT");
            final Object fid = flightId;
            new Thread(() -> RelayApi.sendCommand(getApplicationContext(), "pause", fid)).start();
        });
        root.addView(pause);

        TextView hint = new TextView(this);
        hint.setText(puzzleOn
                ? "Solve the challenge shown above to switch off the alarm. A wrong answer keeps the alarm ringing."
                : "Slide the red control all the way to the right to switch off the alarm, or use Snooze.");
        hint.setTextColor(0xFF8E99A8);
        hint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        hint.setGravity(Gravity.CENTER);
        hint.setPadding(dp(8), dp(14), dp(8), 0);
        root.addView(hint);

        setContentView(scrollWrap);
        if (puzzleOn) showPuzzle();
        startAlarmSound();
        handler.post(ticker);
    }

    private static class ScrollViewWrapper extends android.widget.ScrollView {
        ScrollViewWrapper(Context context) {
            super(context);
            setBackgroundColor(0xFF070A0F);
            setFillViewport(true);
        }
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    private void showPuzzle() {
        getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_VISIBLE
                | WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        if (slideBox != null) slideBox.setVisibility(View.GONE);
        if (stopButton != null) stopButton.setVisibility(View.GONE);
        puzzleBox.setVisibility(View.VISIBLE);
        String level = RelayService.puzzleLevel(this);
        puzzlesRemaining = "hard".equals(level) ? 2 : 1;
        newPuzzle();
    }

    private void newPuzzle() {
        if ("math".equals(RelayService.puzzleKind(this))) newMathPuzzle(); else newWordPuzzle();
    }

    private void newWordPuzzle() {
        String level = RelayService.puzzleLevel(this);
        String[] easy = {"SWISS", "CABIN", "CLIMB", "ZURICH", "ALPINE", "CLEARED", "RUNWAY"};
        String[] medium = {"DESCENT", "ALTITUDE", "BOARDING", "APPROACH", "CHECKLIST", "DISPATCH", "TAXIWAY", "HEADING"};
        String[] hard = {"TURNAROUND", "CROSSWIND", "AVIONICS", "FLIGHTPLAN", "STABILISED", "CLEARANCE", "PUSHBACK"};
        String[] pool = easy;
        if ("hard".equals(level)) pool = hard;
        else if (!"easy".equals(level)) pool = medium;
        puzzleWord = pool[random.nextInt(pool.length)];
        puzzleQuestion.setText(puzzlesRemaining > 1 ? "(" + puzzlesRemaining + " words to type) " + puzzleWord : puzzleWord);
        puzzleTitle.setText("TYPE THE WORD BELOW TO SWITCH OFF THE ALARM");
        puzzleInput.setInputType(InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
                | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS);
        puzzleInput.setHint("Type the word");
        puzzleError.setText("");
        puzzleInput.setText("");
        puzzleInput.requestFocus();
    }

    private void newMathPuzzle() {
        String level = RelayService.puzzleLevel(this);
        String question;
        if ("easy".equals(level)) {
            int a = 10 + random.nextInt(40);
            int b = 10 + random.nextInt(40);
            puzzleAnswer = a + b;
            question = a + " + " + b;
        } else if ("hard".equals(level)) {
            int a = 11 + random.nextInt(19);
            int b = 3 + random.nextInt(7);
            int c = 2 + random.nextInt(5);
            int d = 5 + random.nextInt(21);
            puzzleAnswer = (a + b) * c - d;
            question = "(" + a + " + " + b + ") x " + c + " - " + d;
        } else {
            int a = 3 + random.nextInt(10);
            int b = 3 + random.nextInt(10);
            int c = 5 + random.nextInt(26);
            puzzleAnswer = a * b + c;
            question = a + " x " + b + " + " + c;
        }
        puzzleQuestion.setText((puzzlesRemaining > 1 ? "(" + puzzlesRemaining + " to solve) " : "") + question + " = ?");
        puzzleTitle.setText("SOLVE THE MATHS PUZZLE TO SWITCH OFF THE ALARM");
        puzzleInput.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_SIGNED);
        puzzleInput.setHint("Answer");
        puzzleError.setText("");
        puzzleInput.setText("");
        puzzleInput.requestFocus();
    }

    private void checkPuzzle() {
        String raw = puzzleInput.getText() == null ? "" : puzzleInput.getText().toString().trim();
        if (raw.isEmpty()) {
            puzzleError.setText("math".equals(RelayService.puzzleKind(this))
                    ? "Enter the answer to stop the alarm." : "Type the word shown to stop the alarm.");
            return;
        }
        boolean correct;
        if ("math".equals(RelayService.puzzleKind(this))) {
            int value;
            try {
                value = Integer.parseInt(raw);
            } catch (Exception e) {
                puzzleError.setText("Enter a number to stop the alarm.");
                return;
            }
            correct = value == puzzleAnswer;
        } else {
            correct = raw.toUpperCase().equals(puzzleWord);
        }
        if (!correct) {
            newPuzzle();
            puzzleError.setText("Wrong answer - the alarm keeps ringing. A new challenge was generated.");
            return;
        }
        puzzlesRemaining -= 1;
        if (puzzlesRemaining > 0) {
            newPuzzle();
            puzzleError.setText("Correct! Solve one more to switch off the alarm.");
            return;
        }
        stopAlarm();
        finish();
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
        try {
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.cancel(9010);
        } catch (Exception ignored) {
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (intent != null && intent.getBooleanExtra("stop_alarm", false)) {
            stopAlarm();
            finish();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (!"test-tod".equals(alarmInfo.optString("key", "")) && !RelayService.prefEnabled(this, "tod")) {
            stopAlarm();
            finish();
        }
    }

    @Override
    public void onBackPressed() {
        // Prevent accidentally dismissing the alarm with Back; use STOP/Snooze/puzzle.
    }

    @Override
    protected void onDestroy() {
        stopAlarm();
        super.onDestroy();
    }
}
