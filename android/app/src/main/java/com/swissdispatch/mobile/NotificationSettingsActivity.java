package com.swissdispatch.mobile;

import android.app.Activity;
import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.BitmapFactory;
import android.graphics.Typeface;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.Switch;
import android.widget.TextView;

import org.json.JSONObject;

/** Native customization screen for notification types, sounds, vibration and alarm ringtone. */
public class NotificationSettingsActivity extends Activity {
    private static final int REQ_ALERT_SOUND = 5101;
    private static final int REQ_ALARM_SOUND = 5102;
    private Button alertSoundBtn;
    private Button alarmSoundBtn;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        RelayService.createChannels(this);
        buildUi();
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    private void buildUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(0xFF080B10);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(18), dp(26), dp(18), dp(30));
        scroll.addView(root);

        TextView eyebrow = new TextView(this);
        eyebrow.setText("LX DISPATCH · ANDROID");
        eyebrow.setTextColor(0xFFE60005);
        eyebrow.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        eyebrow.setTypeface(Typeface.DEFAULT_BOLD);
        eyebrow.setLetterSpacing(0.14f);
        root.addView(eyebrow);

        TextView title = new TextView(this);
        title.setText("Notification settings");
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 26);
        title.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        title.setPadding(0, dp(4), 0, dp(6));
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("Choose alerts, flight sounds, alarm ringtone and vibration. SWISS cross icon is used on every notification.");
        sub.setTextColor(0xFF9AA6B6);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        sub.setPadding(0, 0, 0, dp(16));
        root.addView(sub);

        addSection(root, "TOD alarm");
        alarmSoundBtn = addSoundRow(root, "TOD alarm ringtone", "loops on the full-screen wake-up alarm", "alarm_sound_uri",
                RingtoneManager.TYPE_ALARM, REQ_ALARM_SOUND);
        addSwitchRow(root, "TOD wake-up alarm", "Full-screen alarm and looping ringtone", "pref_tod", true);
        addSwitchRow(root, "TOD heads-up", "Heads-up before top of descent", "pref_tod10", true);
        addSpinnerRow(root, "Heads-up distance", "How far before top of descent", "pref_tod10_nm",
                new int[]{30, 20, 15, 10, 5},
                new String[]{"30 NM before TOD", "20 NM before TOD", "15 NM before TOD", "10 NM before TOD", "5 NM before TOD"}, 10);
        addIntChoiceRow(root, "Snooze duration", "How long snooze delays the next alarm", "pref_snooze_min",
                new int[]{5, 10, 15, 20}, " min", 5);
        addIntChoiceRow(root, "Maximum snoozes", "Maximum times you can snooze this alarm", "pref_snooze_max",
                new int[]{1, 2, 3, 5}, "", 3);
        addSwitchRow(root, "Puzzle to stop alarm", "OFF = normal slide-to-stop switch. ON = solve the selected challenge while the alarm rings", "pref_puzzle", false);
        addPuzzleKindRow(root);
        addPuzzleLevelRow(root);
        addSwitchRow(root, "Vibration", "Vibrate for notifications and the TOD alarm", "pref_vibrate", true);

        addSection(root, "Other notifications");
        final LinearLayout alertsBox = new LinearLayout(this);
        alertsBox.setOrientation(LinearLayout.VERTICAL);
        alertsBox.setVisibility(View.GONE);
        int otherOn = 0;
        for (String key : new String[]{"digest", "departure", "boarding", "takeoff", "approach", "landing", "gate", "delay", "aircraft"}) {
            if (RelayService.prefEnabled(this, key)) otherOn++;
        }
        final String collapsedLabel = "Show notification types  (" + otherOn + "/9 on)  ?";
        final String expandedLabel = "Hide notification types  ?";
        Button notifyToggle = makeButton(collapsedLabel, false);
        notifyToggle.setAllCaps(false);
        notifyToggle.setOnClickListener(v -> {
            boolean show = alertsBox.getVisibility() != View.VISIBLE;
            alertsBox.setVisibility(show ? View.VISIBLE : View.GONE);
            notifyToggle.setText(show ? expandedLabel : collapsedLabel);
        });
        root.addView(notifyToggle);
        root.addView(alertsBox);
        alertSoundBtn = addSoundRow(alertsBox, "Flight alert sound", "departure, gate, takeoff, approach...", "alert_sound_uri",
                RingtoneManager.TYPE_NOTIFICATION, REQ_ALERT_SOUND);
        addSwitchRow(alertsBox, "Daily Ops digest", "Morning summary of today's flights", "pref_digest", true);
        addSpinnerRow(alertsBox, "Daily Ops digest time", "When the morning summary arrives", "pref_digest_hour",
                new int[]{11, 10, 9, 8, 7, 6, 5},
                new String[]{"11:00 local", "10:00 local", "09:00 local", "08:00 local", "07:00 local", "06:00 local", "05:00 local"}, 8);
        addSwitchRow(alertsBox, "Departure reminders", "How early to remind you before ETD", "pref_departure", true);
        addSpinnerRow(alertsBox, "Departure reminder timing", "Lead time before scheduled ETD", "pref_departure_min",
                new int[]{0, 60, 45, 30, 20, 15, 10, 5},
                new String[]{"All (60 / 30 / 10)", "60 min before ETD", "45 min before ETD", "30 min before ETD",
                        "20 min before ETD", "15 min before ETD", "10 min before ETD", "5 min before ETD"}, 0);
        addSwitchRow(alertsBox, "Boarding & pushback", "GSX boarding started / pushback", "pref_boarding", true);
        addSwitchRow(alertsBox, "Take-off / airborne", "Wheels up with ETA and TOD", "pref_takeoff", true);
        addSwitchRow(alertsBox, "Approach soon", "Reminder before estimated landing", "pref_approach", true);
        addSpinnerRow(alertsBox, "Approach reminder timing", "How early before landing", "pref_approach_min",
                new int[]{30, 25, 20, 15, 10, 5},
                new String[]{"30 min before landing", "25 min before landing", "20 min before landing",
                        "15 min before landing", "10 min before landing", "5 min before landing"}, 20);
        addSwitchRow(alertsBox, "Landing & on blocks", "Touchdown and arrival at the gate", "pref_landing", true);
        addSwitchRow(alertsBox, "Gate assigned / changed", "Departure or arrival gate updates", "pref_gate", true);
        addSwitchRow(alertsBox, "Delays & schedule changes", "ETD slips by the chosen threshold", "pref_delay", true);
        addSpinnerRow(alertsBox, "Delay threshold", "How much delay triggers an alert", "pref_delay_min",
                new int[]{60, 45, 30, 20, 15},
                new String[]{"+60 min or more", "+45 min or more", "+30 min or more", "+20 min or more", "+15 min or more"}, 15);
        addSwitchRow(alertsBox, "Aircraft delayed for my flight", "Earlier flight on your aircraft is running late", "pref_aircraft", true);
        addSpinnerRow(alertsBox, "Aircraft delay threshold", "How late before warning you", "pref_aircraft_min",
                new int[]{60, 45, 30, 20, 15, 10},
                new String[]{"+60 min delay", "+45 min delay", "+30 min delay", "+20 min delay", "+15 min delay", "+10 min delay"}, 15);

        addSection(root, "Test");
        Button testAlert = makeButton("Send test flight notification", false);
        testAlert.setOnClickListener(v -> sendTestNotification());
        root.addView(testAlert);
        Button testAlarm = makeButton("Open test TOD alarm screen", true);
        testAlarm.setOnClickListener(v -> {
            try {
                JSONObject info = new JSONObject();
                info.put("key", "test-tod");
                info.put("flight_id", JSONObject.NULL);
                info.put("type", "tod");
                info.put("flight_number", "LX777");
                info.put("origin", "ZRH");
                info.put("dest", "GVA");
                Intent i = new Intent(this, AlarmActivity.class);
                i.putExtra("info", info.toString());
                startActivity(i);
            } catch (Exception ignored) {
            }
        });
        root.addView(testAlarm);

        Button reset = makeButton("Reset notification settings to defaults", false);
        reset.setOnClickListener(v -> {
            SharedPreferences.Editor ed = RelayApi.prefs(this).edit();
            for (String key : RelayService.PREF_KEYS) ed.putBoolean("pref_" + key, true);
            for (int i = 0; i < RelayService.INT_PREF_KEYS.length; i++) {
                ed.putInt("pref_" + RelayService.INT_PREF_KEYS[i], RelayService.INT_PREF_DEFAULTS[i]);
            }
            ed.putBoolean("pref_vibrate", true);
            ed.putBoolean("pref_puzzle", false);
            ed.putString("pref_puzzle_kind", "word");
            ed.putString("pref_puzzle_level", "medium");
            ed.putInt("pref_snooze_min", 5);
            ed.putInt("pref_snooze_max", 3);
            ed.remove("alert_sound_uri");
            ed.remove("alarm_sound_uri");
            ed.apply();
            recreate();
        });
        root.addView(reset);

        TextView note = new TextView(this);
        note.setText("Sounds use Android's system ringtone picker. The status bar uses the SWISS cross icon. Exact TOD alarms need Alarms & reminders and Full-screen alarm permissions granted from the Alerts tab.");
        note.setTextColor(0xFF8E99A8);
        note.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        note.setPadding(0, dp(16), 0, 0);
        root.addView(note);

        setContentView(scroll);
    }

    private void addSection(LinearLayout root, String text) {
        TextView tv = new TextView(this);
        tv.setText(text.toUpperCase());
        tv.setTextColor(0xFFE60005);
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setLetterSpacing(0.08f);
        tv.setPadding(0, dp(16), 0, dp(6));
        root.addView(tv);
    }

    private LinearLayout rowContainer() {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(dp(12), dp(10), dp(10), dp(10));
        row.setBackgroundColor(0xFF111823);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.setMargins(0, 0, 0, dp(6));
        row.setLayoutParams(lp);
        return row;
    }

    private void addSwitchRow(LinearLayout root, String label, String desc, String prefKey, boolean def) {
        LinearLayout row = rowContainer();
        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        texts.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        TextView title = new TextView(this);
        title.setText(label);
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        texts.addView(title);
        TextView sub = new TextView(this);
        sub.setText(desc);
        sub.setTextColor(0xFF9AA6B6);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        texts.addView(sub);
        row.addView(texts);
        Switch sw = new Switch(this);
        sw.setChecked(RelayApi.prefs(this).getBoolean(prefKey, def));
        sw.setOnCheckedChangeListener((buttonView, isChecked) ->
                RelayApi.prefs(this).edit().putBoolean(prefKey, isChecked).apply());
        row.addView(sw);
        root.addView(row);
    }

    private void addIntChoiceRow(LinearLayout root, String label, String desc, String prefKey,
                                 int[] values, String suffix, int def) {
        LinearLayout row = rowContainer();
        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        texts.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        TextView title = new TextView(this);
        title.setText(label);
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        texts.addView(title);
        TextView sub = new TextView(this);
        sub.setText(desc);
        sub.setTextColor(0xFF9AA6B6);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        texts.addView(sub);
        row.addView(texts);
        Button btn = new Button(this);
        btn.setAllCaps(false);
        btn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        int current = RelayApi.prefs(this).getInt(prefKey, def);
        btn.setText(current + suffix);
        btn.setOnClickListener(v -> {
            int cur = RelayApi.prefs(this).getInt(prefKey, def);
            int next = values[0];
            for (int i = 0; i < values.length; i++) {
                if (values[i] == cur) { next = values[(i + 1) % values.length]; break; }
            }
            RelayApi.prefs(this).edit().putInt(prefKey, next).apply();
            btn.setText(next + suffix);
        });
        row.addView(btn);
        root.addView(row);
    }

    private void addSpinnerRow(LinearLayout root, String label, String desc, String prefKey,
                               int[] values, String[] labels, int def) {
        LinearLayout row = rowContainer();
        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        texts.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        TextView title = new TextView(this);
        title.setText(label);
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        texts.addView(title);
        TextView sub = new TextView(this);
        sub.setText(desc);
        sub.setTextColor(0xFF9AA6B6);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        texts.addView(sub);
        row.addView(texts);
        Spinner sp = new Spinner(this);
        ArrayAdapter<String> adapter = new ArrayAdapter<String>(this, android.R.layout.simple_spinner_item, labels) {
            @Override
            public View getView(int position, View convertView, ViewGroup parent) {
                TextView tv = (TextView) super.getView(position, convertView, parent);
                tv.setTextColor(0xFFFFFFFF);
                tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
                tv.setPadding(dp(8), dp(6), dp(8), dp(6));
                return tv;
            }
            @Override
            public View getDropDownView(int position, View convertView, ViewGroup parent) {
                TextView tv = (TextView) super.getDropDownView(position, convertView, parent);
                tv.setTextColor(0xFFFFFFFF);
                tv.setBackgroundColor(0xFF111823);
                tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
                tv.setPadding(dp(12), dp(10), dp(12), dp(10));
                return tv;
            }
        };
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        sp.setAdapter(adapter);
        int current = RelayApi.prefs(this).getInt(prefKey, def);
        int selected = 0;
        for (int i = 0; i < values.length; i++) {
            if (values[i] == current) { selected = i; break; }
        }
        sp.setSelection(selected, false);
        sp.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                RelayApi.prefs(NotificationSettingsActivity.this).edit().putInt(prefKey, values[position]).apply();
            }
            @Override
            public void onNothingSelected(AdapterView<?> parent) {
            }
        });
        row.addView(sp);
        root.addView(row);
    }

    private void addPuzzleKindRow(LinearLayout root) {
        final String[] kinds = {"word", "math"};
        LinearLayout row = rowContainer();
        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        texts.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        TextView title = new TextView(this);
        title.setText("Puzzle type");
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        texts.addView(title);
        TextView sub = new TextView(this);
        sub.setText("Type the displayed word, or solve a maths puzzle");
        sub.setTextColor(0xFF9AA6B6);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        texts.addView(sub);
        row.addView(texts);
        Button btn = new Button(this);
        btn.setAllCaps(false);
        btn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        btn.setText("word".equals(RelayService.puzzleKind(this)) ? "Type the word" : "Maths puzzle");
        btn.setOnClickListener(v -> {
            String cur = RelayService.puzzleKind(this);
            String next = "word".equals(cur) ? "math" : "word";
            RelayApi.prefs(this).edit().putString("pref_puzzle_kind", next).apply();
            btn.setText("word".equals(next) ? "Type the word" : "Maths puzzle");
        });
        row.addView(btn);
        root.addView(row);
    }

    private void addPuzzleLevelRow(LinearLayout root) {
        final String[] levels = {"easy", "medium", "hard"};
        LinearLayout row = rowContainer();
        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        texts.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        TextView title = new TextView(this);
        title.setText("Puzzle difficulty");
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        texts.addView(title);
        TextView sub = new TextView(this);
        sub.setText("Word: easy = short, medium = longer, hard = two words. Maths: hard = two puzzles");
        sub.setTextColor(0xFF9AA6B6);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        texts.addView(sub);
        row.addView(texts);
        Button btn = new Button(this);
        btn.setAllCaps(false);
        btn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        btn.setText(RelayService.puzzleLevel(this));
        btn.setOnClickListener(v -> {
            String cur = RelayService.puzzleLevel(this);
            String next = "easy";
            for (int i = 0; i < levels.length; i++) {
                if (levels[i].equals(cur)) { next = levels[(i + 1) % levels.length]; break; }
            }
            RelayApi.prefs(this).edit().putString("pref_puzzle_level", next).apply();
            btn.setText(next);
        });
        row.addView(btn);
        root.addView(row);
    }

    private Button addSoundRow(LinearLayout root, String label, String desc, String prefKey, int ringerType, int reqCode) {
        LinearLayout row = rowContainer();
        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        texts.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        TextView title = new TextView(this);
        title.setText(label);
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        texts.addView(title);
        TextView sub = new TextView(this);
        sub.setText(desc);
        sub.setTextColor(0xFF9AA6B6);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        texts.addView(sub);
        row.addView(texts);
        Button pick = new Button(this);
        pick.setText(soundLabel(prefKey, ringerType));
        pick.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        pick.setAllCaps(false);
        pick.setOnClickListener(v -> openPicker(prefKey, ringerType, reqCode));
        row.addView(pick);
        root.addView(row);
        return pick;
    }

    private void openPicker(String prefKey, int ringerType, int reqCode) {
        Intent i = new Intent(RingtoneManager.ACTION_RINGTONE_PICKER);
        i.putExtra(RingtoneManager.EXTRA_RINGTONE_TYPE, ringerType);
        i.putExtra(RingtoneManager.EXTRA_RINGTONE_TITLE, "alarm_sound_uri".equals(prefKey) ? "TOD alarm ringtone" : "Flight alert sound");
        i.putExtra(RingtoneManager.EXTRA_RINGTONE_SHOW_DEFAULT, true);
        i.putExtra(RingtoneManager.EXTRA_RINGTONE_SHOW_SILENT, true);
        Uri current = RelayService.soundUriForKey(this, prefKey, ringerType);
        if (current != null) i.putExtra(RingtoneManager.EXTRA_RINGTONE_EXISTING_URI, current);
        try {
            startActivityForResult(i, reqCode);
        } catch (Exception ignored) {
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (resultCode != RESULT_OK || data == null) return;
        String prefKey = requestCode == REQ_ALARM_SOUND ? "alarm_sound_uri" : "alert_sound_uri";
        int ringerType = requestCode == REQ_ALARM_SOUND ? RingtoneManager.TYPE_ALARM : RingtoneManager.TYPE_NOTIFICATION;
        Uri picked = data.getParcelableExtra(RingtoneManager.EXTRA_RINGTONE_PICKED_URI);
        if (picked == null) RelayApi.prefs(this).edit().putString(prefKey, "silent").apply();
        else RelayApi.prefs(this).edit().putString(prefKey, picked.toString()).apply();
        RelayService.createChannels(this);
        Button btn = requestCode == REQ_ALARM_SOUND ? alarmSoundBtn : alertSoundBtn;
        if (btn != null) btn.setText(soundLabel(prefKey, ringerType));
    }

    private String soundLabel(String prefKey, int ringerType) {
        String v = RelayApi.prefs(this).getString(prefKey, "");
        if ("silent".equals(v)) return "Silent";
        Uri uri = RelayService.soundUriForKey(this, prefKey, ringerType);
        if (uri == null) return "Silent";
        try {
            RingtoneManager rm = new RingtoneManager(this);
            rm.setType(ringerType);
            int idx = rm.getRingtonePosition(uri);
            if (idx >= 0) {
                String name = rm.getRingtone(idx).getTitle(this);
                if (name != null && name.length() > 16) name = name.substring(0, 14) + "…";
                if (name != null) return name;
            }
        } catch (Exception ignored) {
        }
        return v.isEmpty() ? "Default" : "Custom";
    }

    private Button makeButton(String text, boolean primary) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextColor(0xFFFFFFFF);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        android.graphics.drawable.GradientDrawable bg = new android.graphics.drawable.GradientDrawable();
        bg.setColor(primary ? 0xFFE60005 : 0xFF1C2430);
        bg.setCornerRadius(dp(12));
        if (!primary) bg.setStroke(dp(1), 0xFF3A4657);
        b.setBackground(bg);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(52));
        lp.setMargins(0, 0, 0, dp(8));
        b.setLayoutParams(lp);
        return b;
    }

    private void sendTestNotification() {
        try {
            RelayService.createChannels(this);
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            Intent open = new Intent(this, MainActivity.class);
            open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            PendingIntent pi = PendingIntent.getActivity(this, 5, open,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            Notification n = new Notification.Builder(this, RelayService.channelFor(this, false))
                    .setSmallIcon(R.drawable.ic_stat_swiss)
                    .setLargeIcon(BitmapFactory.decodeResource(getResources(), R.mipmap.ic_launcher))
                    .setContentTitle("LX Dispatch test notification")
                    .setContentText("SWISS cross icon + your selected flight alert sound are working.")
                    .setStyle(new Notification.BigTextStyle().bigText(
                            "SWISS cross icon + your selected flight alert sound are working."))
                    .setAutoCancel(true)
                    .setContentIntent(pi)
                    .build();
            nm.notify(8888, n);
        } catch (Exception ignored) {
        }
    }
}
