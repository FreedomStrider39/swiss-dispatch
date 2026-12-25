package com.swissdispatch.mobile;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Typeface;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/**
 * Notification sounds screen: ONLY chooses a custom sound for each notification
 * type. Alarm ringtone and every TOD alarm setting live in the Alerts → Alarm tab.
 */
public class NotificationSettingsActivity extends Activity {
    private static final int REQ_SOUND_BASE = 5200;

    private static final String[] LABELS = {
            "Daily Ops digest", "Idle reminder", "Departure reminders",
            "Boarding & gate closed", "Flight departed", "Go to gate",
            "Last call", "Gate closed", "TOD heads-up",
            "Landing", "Gate assigned or changed", "Delays & schedule changes",
            "Aircraft delayed for my flight"
    };
    private static final String[] DESCS = {
            "Morning summary of today's flights", "Friendly nudge when there are no live or upcoming flights",
            "Reminder before scheduled ETD", "Boarding started / gate closed",
            "Wheels up with ETA and TOD", "Time to head to the gate",
            "Final boarding call before the gate closes", "Gate closed, waiting for pushback",
            "Heads-up before top of descent", "Aircraft has landed",
            "Departure or arrival gate updates", "ETD slips by your chosen threshold",
            "Earlier flight on your aircraft is running late"
    };
    private final Button[] soundButtons = new Button[RelayService.SOUND_KEYS.length];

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
        title.setText("Notification sounds");
        title.setTextColor(0xFFFFFFFF);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 26);
        title.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        title.setPadding(0, dp(4), 0, dp(6));
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("Choose a custom sound for each notification. Sounds are saved on this phone. TOD alarm settings and ringtone are in the Alarm tab.");
        sub.setTextColor(0xFF9AA6B6);
        sub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        sub.setPadding(0, 0, 0, dp(14));
        root.addView(sub);

        for (int i = 0; i < RelayService.SOUND_KEYS.length && i < LABELS.length; i++) {
            String key = RelayService.SOUND_KEYS[i];
            String label = i < LABELS.length ? LABELS[i] : key;
            String desc = i < DESCS.length ? DESCS[i] : "";
            soundButtons[i] = addSoundRow(root, label, desc, "sound_" + key + "_uri",
                    RingtoneManager.TYPE_NOTIFICATION, REQ_SOUND_BASE + i);
        }

        TextView note = new TextView(this);
        note.setText("Sounds use Android's system ringtone picker. Each notification type uses its own notification channel, so changing one sound never changes the others. The SWISS cross icon is used on every notification.");
        note.setTextColor(0xFF8E99A8);
        note.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        note.setPadding(0, dp(16), 0, 0);
        root.addView(note);

        setContentView(scroll);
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

    private Button addSoundRow(LinearLayout root, String label, String desc, String prefKey,
                               int ringerType, int reqCode) {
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
        pick.setText(RelayService.soundLabel(this, prefKey, ringerType));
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
        i.putExtra(RingtoneManager.EXTRA_RINGTONE_TITLE, "Notification sound");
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
        int idx = requestCode - REQ_SOUND_BASE;
        if (resultCode != RESULT_OK || data == null || idx < 0 || idx >= RelayService.SOUND_KEYS.length) return;
        String key = RelayService.SOUND_KEYS[idx];
        String prefKey = "sound_" + key + "_uri";
        Uri picked = data.getParcelableExtra(RingtoneManager.EXTRA_RINGTONE_PICKED_URI);
        if (picked == null) RelayApi.prefs(this).edit().putString(prefKey, "silent").commit();
        else RelayApi.prefs(this).edit().putString(prefKey, picked.toString()).commit();
        RelayService.createChannels(this);
        Button btn = idx < soundButtons.length ? soundButtons[idx] : null;
        if (btn != null) btn.setText(RelayService.soundLabel(this, prefKey, RingtoneManager.TYPE_NOTIFICATION));
    }
}
