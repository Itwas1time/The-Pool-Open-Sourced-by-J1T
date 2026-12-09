package dev.thepool.phone;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Build;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** After Home's Wave: what came for the operator, the waves open now (each to Continue or Close), and Start a new wave.
 *  Everything here is read from the phone's own book (Waves.open, Waves.unread): opening it writes nothing. */
public class WavesActivity extends Activity implements PoolService.Listener {
    static final String AGENT = "agent", MODEL = "model", EFFORT = "effort";
    static final long ASK_AGAIN_MS = 60_000;  // a machine asked this recently is not asked again
    static final Map<String, Long> askedAt = new HashMap<>();  // machine -> when the app last asked its STATUS

    /** One machine's newest entry with an AGENTS line: its agents {name, state, description, models, efforts}. */
    static class Status {
        String machine, text, time;
        final List<String[]> agents = new ArrayList<>();
    }

    TextView status, note;
    LinearLayout rows, fresh;
    String shown = "";

    int dp(float v) {
        return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, getResources().getDisplayMetrics());
    }

    // ---- what the machines said (shared with MainActivity's agent list) ----

    /** The agents in an AGENTS line and the AGENT/OPTIONS lines under it; empty if the text has none. */
    static List<String[]> parseAgents(String text) {
        List<String[]> found = new ArrayList<>();
        Map<String, String> described = new HashMap<>(), options = new HashMap<>();
        for (String line : text.split("\n")) {
            int colon = line.indexOf(':');
            if (line.startsWith("AGENT ") && colon > 6)
                described.put(line.substring(6, colon).trim(), line.substring(colon + 1).trim());
            if (line.startsWith("OPTIONS ") && colon > 8)
                options.put(line.substring(8, colon).trim(), line.substring(colon + 1).trim());
            if (!line.startsWith("AGENTS ") || !found.isEmpty()) continue;
            for (String token : line.substring(7).split(" \\| ", 2)[0].trim().split(" ")) {
                int eq = token.indexOf('=');
                if (eq > 0) found.add(new String[]{token.substring(0, eq), token.substring(eq + 1), "", "", ""});
            }
        }
        for (String[] a : found) {
            if (described.containsKey(a[0])) a[2] = described.get(a[0]);
            for (String part : (options.containsKey(a[0]) ? options.get(a[0]) : "").split(" ")) {
                if (part.startsWith("models=")) a[3] = part.substring(7);
                if (part.startsWith("efforts=")) a[4] = part.substring(8);
            }
        }
        return found;
    }

    /** wave@machine's newest entry with an AGENTS line (STATUS, SPAWNED and BYE answers carry one), or null. */
    static Status newest(String machine) {
        synchronized (PoolService.book) {
            for (int i = PoolService.book.size() - 1; i >= 0; i--) {
                JSONObject m = PoolService.book.get(i);
                if (!m.optString("t").equals("entry") || !m.optString("who").equals("wave@" + machine)) continue;
                List<String[]> found = parseAgents(m.optString("text"));
                if (found.isEmpty()) continue;
                Status s = new Status();
                s.machine = machine;
                s.text = m.optString("text");
                s.time = m.optString("time");
                s.agents.addAll(found);
                return s;
            }
        }
        return null;
    }

    /** Machines with wave: their wave@ wrote in the book here, or the computer saw it in the last days (roster). */
    static List<String> waveMachines() {
        Set<String> found = new LinkedHashSet<>();
        JSONObject roster = PoolService.roster;
        JSONArray list = roster == null ? null : roster.optJSONArray("machines");
        JSONObject agents = roster == null ? null : roster.optJSONObject("agents");
        for (int i = 0; list != null && i < list.length(); i++) {
            String name = list.optJSONObject(i) == null ? "" : list.optJSONObject(i).optString("name");
            JSONArray seen = agents == null ? null : agents.optJSONArray(name);
            for (int j = 0; seen != null && j < seen.length(); j++) if (seen.optString(j).equals("wave")) found.add(name);
        }
        synchronized (PoolService.book) {
            for (JSONObject m : PoolService.book) {
                String who = m.optString("who");
                if (m.optString("t").equals("entry") && who.startsWith("wave@")) found.add(who.substring(5));
            }
        }
        found.remove("");
        return new ArrayList<>(found);
    }

    /** STATUS to wave@machine, unless the app asked it within the last minute. False if not sent. */
    static boolean askStatus(String machine) {
        Long last = askedAt.get(machine);
        if (last != null && System.currentTimeMillis() - last < ASK_AGAIN_MS) return false;
        if (!PoolService.say("STATUS", "wave@" + machine)) return false;
        askedAt.put(machine, System.currentTimeMillis());
        return true;
    }

    /** {model, effort} an open conversation runs with, read from its description: "Codex (gpt-6.2-astra, effort
     *  xhigh)" (pool_wave.describe + picked); "" where the harness's default is used. */
    static String[] picked(String description) {
        String model = "", effort = "";
        int open = description.indexOf(" ("), close = open < 0 ? -1 : description.indexOf(')', open);
        if (close > open) {
            for (String part : description.substring(open + 2, close).split(", ")) {
                if (part.startsWith("effort ")) effort = part.substring(7).trim();
                else model = part.trim();
            }
        }
        return new String[]{model, effort};
    }

    static boolean isOpen(String state) { return state.equals("talking") || state.equals("working"); }

    // ---- the screen ----

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(MainActivity.BG);
        getWindow().setNavigationBarColor(MainActivity.BG);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(MainActivity.BG);

        FrameLayout header = new FrameLayout(this);
        ImageView banner = new ImageView(this);
        banner.setImageResource(R.drawable.banner);
        banner.setScaleType(ImageView.ScaleType.CENTER_CROP);
        header.addView(banner, new FrameLayout.LayoutParams(-1, -1));
        TextView title = new TextView(this);
        title.setText("Wave");
        title.setTextColor(Color.WHITE);
        title.setTextSize(24);
        title.setTypeface(Typeface.SERIF, Typeface.BOLD);
        title.setShadowLayer(8, 0, 0, Color.BLACK);
        FrameLayout.LayoutParams at = new FrameLayout.LayoutParams(-2, -2, Gravity.END | Gravity.CENTER_VERTICAL);
        at.rightMargin = dp(16);
        header.addView(title, at);
        root.addView(header, new LinearLayout.LayoutParams(-1, dp(72)));

        status = new TextView(this);
        status.setTextSize(13);
        status.setBackgroundColor(MainActivity.PANEL);
        status.setPadding(dp(12), dp(6), dp(12), dp(6));
        root.addView(status, new LinearLayout.LayoutParams(-1, -2));
        root.addView(newRow(), new LinearLayout.LayoutParams(-1, -2));

        ScrollView scroll = new ScrollView(this);
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(16), dp(12), dp(16), dp(12));
        TextView heading = new TextView(this);
        heading.setText("Open waves");
        heading.setTextColor(MainActivity.TEXT);
        heading.setTextSize(18);
        heading.setTypeface(Typeface.DEFAULT_BOLD);
        content.addView(heading);
        rows = new LinearLayout(this);
        rows.setOrientation(LinearLayout.VERTICAL);
        content.addView(rows);
        note = new TextView(this);
        note.setTextColor(MainActivity.DIM);
        note.setTextSize(13);
        note.setPadding(0, dp(8), 0, 0);
        content.addView(note);
        scroll.addView(content);
        root.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));

        LinearLayout bottom = new LinearLayout(this);
        bottom.setPadding(dp(24), dp(8), dp(24), dp(24));
        Button start = new Button(this);
        start.setText("Start a new wave");
        start.setTextSize(20);
        start.setAllCaps(false);
        start.setOnClickListener(v -> startActivity(new Intent(this, MainActivity.class)
                .putExtra(MainActivity.MODE, MainActivity.WAVE)));
        bottom.addView(start, new LinearLayout.LayoutParams(-1, dp(72)));
        root.addView(bottom, new LinearLayout.LayoutParams(-1, -2));
        setContentView(root);
    }

    /** The "new for you" row (Waves.fillNew fills it): a tap opens that machine's thread or the Public Pool. */
    HorizontalScrollView newRow() {
        fresh = new LinearLayout(this);
        fresh.setOrientation(LinearLayout.HORIZONTAL);
        fresh.setBackgroundColor(MainActivity.PANEL);
        fresh.setPadding(dp(8), 0, dp(8), 0);
        HorizontalScrollView holder = new HorizontalScrollView(this);
        holder.addView(fresh);
        return holder;
    }

    void openPlace(String place) {
        Intent open = new Intent(this, MainActivity.class).putExtra(MainActivity.MODE,
                place.equals(Waves.POOL) ? MainActivity.PUBLIC : MainActivity.WAVE);
        if (!place.equals(Waves.POOL)) open.putExtra(MainActivity.MACHINE, place);
        startActivity(open);
    }

    @Override protected void onResume() {
        super.onResume();
        PoolService.showing = "";  // no thread: every answer notifies
        PoolService.listener = this;
        PoolService.seen(this);
        PoolService.loadBook(this);
        startLink();
        shown = null;
        render();
    }

    @Override protected void onPause() {
        PoolService.showing = null;
        PoolService.listener = null;
        super.onPause();
    }

    @Override public void changed() { runOnUiThread(this::render); }

    /** The link's service, if Bluetooth is allowed (the wave screen asks for it when it is not). */
    void startLink() {
        if (PoolService.running != null) return;
        if (Build.VERSION.SDK_INT >= 31
                && checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) return;
        Intent service = new Intent(this, PoolService.class);
        if (Build.VERSION.SDK_INT >= 26) startForegroundService(service);
        else startService(service);
    }

    void render() {
        int waiting = PoolService.waiting;
        status.setText((PoolService.linked ? "●  " : "○  ") + PoolService.status
                + (waiting > 0 ? "   ·  " + waiting + " waiting to send" : ""));
        status.setTextColor(PoolService.linked ? MainActivity.LINKED : MainActivity.DIM);
        Map<String, Integer> unread = Waves.unread(this);
        List<Waves.Open> open = Waves.open();
        Set<String> closing = new LinkedHashSet<>();  // Close tapped, the BYE not yet written by the computer
        for (String[] item : PoolService.pending())
            if ("BYE".equals(item[1]) && item[2] != null && item[2].startsWith("wave@")) closing.add(item[2].substring(5));
        StringBuilder key = new StringBuilder().append(unread).append(closing);
        for (Waves.Open o : open) key.append(o.machine).append(o.label()).append(o.last).append(o.working);
        if (key.toString().equals(shown)) return;
        shown = key.toString();
        Waves.fillNew(this, fresh, "", this::openPlace);
        rows.removeAllViews();
        for (Waves.Open o : open)
            rows.addView(row(o, unread.containsKey(o.machine) ? unread.get(o.machine) : 0, closing.contains(o.machine)));
        note.setText((open.isEmpty() ? "No open waves.\n" : "")
                + "A wave stays open until you close it.");
    }

    /** One open wave: the machine, its agent, since when and its last message, news unread, Continue and Close. */
    LinearLayout row(Waves.Open o, int news, boolean closing) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(0, dp(12), 0, dp(4));
        TextView about = new TextView(this);
        about.setTextColor(MainActivity.TEXT);
        about.setTextSize(15);
        about.setText(o.machine + (news > 0 ? "   ·  " + news + " new" : "") + "\n" + o.label()
                + "\nsince " + Waves.hhmm(o.since) + "  ·  last " + Waves.hhmm(o.last)
                + (closing ? "  ·  closing (when the phone is in reach of the computer)"
                : o.working ? "  ·  working on your message" : ""));
        box.addView(about);
        if (closing) return box;
        LinearLayout buttons = new LinearLayout(this);
        Button go = new Button(this);
        go.setText("Continue");
        go.setAllCaps(false);
        go.setOnClickListener(v -> startActivity(new Intent(this, MainActivity.class).putExtra(MainActivity.MODE,
                MainActivity.WAVE).putExtra(MainActivity.MACHINE, o.machine).putExtra(AGENT, o.agent)
                .putExtra(MODEL, o.model).putExtra(EFFORT, o.effort)));
        buttons.addView(go, new LinearLayout.LayoutParams(0, -2, 1));
        Button close = new Button(this);
        close.setText("Close");
        close.setAllCaps(false);
        close.setOnClickListener(v -> PoolService.say("BYE", "wave@" + o.machine));
        buttons.addView(close, new LinearLayout.LayoutParams(0, -2, 1));
        box.addView(buttons);
        return box;
    }
}
