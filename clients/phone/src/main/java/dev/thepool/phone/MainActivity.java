package dev.thepool.phone;

import android.Manifest;
import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Build;
import android.os.Bundle;
import android.text.InputFilter;
import android.text.InputType;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.style.ForegroundColorSpan;
import android.text.style.RelativeSizeSpan;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** The Pool on the phone: the book, a line to write in, and the link's state. */
public class MainActivity extends Activity implements PoolService.Listener {
    static final int BG = 0xFF0E1116, PANEL = 0xFF181D25, TEXT = 0xFFE8E8E8, DIM = 0xFF8C95A3,
            THEIRS = 0xFF82BCFF, MINE = 0xFFE7A85F, NOTE = 0xFFB794FF, LINKED = 0xFF5BD18B;
    static final String MODE = "mode", WAVE = "wave", PUBLIC = "public", MACHINE = "machine";

    boolean wave;              // Wave: one machine's wave@ thread; else the Public Pool
    String threadShown = "";   // the machine whose wave thread the list shows
    String agentsShown = "";   // the machine and AGENTS line the agent list was filled from
    Spinner modelSpin, effortSpin;  // wave: the model and effort the picked agent runs with
    final List<String> models = new ArrayList<>(), efforts = new ArrayList<>();
    String choicesFor = "";    // the agent and option lists the pickers were filled from
    final java.util.Set<String> asked = new java.util.HashSet<>();  // machines asked STATUS since this screen opened

    TextView status;
    LinearLayout list, waitingList, newsRow;  // newsRow: news waiting in other threads (wave)
    Button presence, star;
    String waitingShown = "";
    ScrollView scroll;
    EditText draft;
    FrameLayout header;  // the banner: folded away while the keyboard is up
    LinearLayout root, draftRow;
    final List<View> folds = new ArrayList<>();  // the rows folded away while the keyboard is up
    int fitted;      // the height fit() last fitted the screen to
    Spinner machineSpin, agentSpin;
    final List<String> machines = new ArrayList<>(), agents = new ArrayList<>();
    JSONObject rosterShown;
    String lastMachine = "";
    long shownTotal;
    boolean asking, askedNotifications, deniedBluetooth;

    /** Large fonts: the fixed rows and a tall draft can outgrow the space above the keyboard, and what does not fit
     *  is cut off at the bottom: the draft's last line under the keyboard (12-08, the wave screen, whose model,
     *  effort, Status/New/Bye and news rows the Public Pool does not have). While the keyboard is up everything but
     *  the To row, the thread and the draft folds away, and the draft takes the height the rows that stay leave
     *  (at most 4 lines, a little of the thread kept in view), scrolling inside itself. */
    void fit(int height) {
        int full = getWindow().getDecorView().getHeight();
        if (height <= 0 || full <= 0 || height == fitted) return;
        fitted = height;
        boolean keyboard = height < full * 3 / 4;
        int line = draft.getLineHeight(), pad = draft.getCompoundPaddingTop() + draft.getCompoundPaddingBottom();
        int cap = 4 * line + pad;
        if (keyboard) {  // the rows that stay up are on screen now, so their heights are the ones they will have
            int used = draftRow.getPaddingTop() + draftRow.getPaddingBottom() + Math.min(2 * line, height / 6);
            for (int i = 0; i < root.getChildCount(); i++) {
                View c = root.getChildAt(i);
                if (c != scroll && c != draftRow && !folds.contains(c) && c.getVisibility() != View.GONE)
                    used += c.getHeight();
            }
            cap = Math.max(line + pad, Math.min(cap, height - used));
        }
        int fitTo = cap;
        header.post(() -> {
            for (View f : folds) f.setVisibility(keyboard ? View.GONE : View.VISIBLE);
            draft.setMaxHeight(fitTo);
        });
    }

    int dp(float v) {
        return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, getResources().getDisplayMetrics());
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        wave = WAVE.equals(getIntent().getStringExtra(MODE));
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(BG);

        header = new FrameLayout(this);
        ImageView banner = new ImageView(this);
        banner.setImageResource(R.drawable.banner);
        banner.setScaleType(ImageView.ScaleType.CENTER_CROP);
        header.addView(banner, new FrameLayout.LayoutParams(-1, -1));
        TextView title = new TextView(this);
        title.setText(wave ? "Wave" : "The Pool");
        title.setTextColor(Color.WHITE);
        title.setTextSize(24);
        title.setTypeface(Typeface.SERIF, Typeface.BOLD);
        title.setShadowLayer(8, 0, 0, Color.BLACK);
        FrameLayout.LayoutParams at = new FrameLayout.LayoutParams(-2, -2, Gravity.END | Gravity.CENTER_VERTICAL);
        at.rightMargin = dp(16);
        header.addView(title, at);
        root.addView(header, new LinearLayout.LayoutParams(-1, dp(72)));
        folds.add(header);

        status = new TextView(this);
        status.setTextSize(13);
        status.setBackgroundColor(PANEL);
        status.setPadding(dp(12), dp(6), dp(12), dp(6));
        status.setOnClickListener(v -> ensureLink(true));
        LinearLayout statusRow = new LinearLayout(this);
        statusRow.setOrientation(LinearLayout.HORIZONTAL);
        statusRow.setGravity(Gravity.CENTER_VERTICAL);
        statusRow.setBackgroundColor(PANEL);
        statusRow.addView(status, new LinearLayout.LayoutParams(0, -2, 1));
        presence = new Button(this);  // Operator online/offline: offline, Claude knows not to ping the phone
        presence.setTextSize(12);
        presence.setOnClickListener(v -> PoolService.setOnline(this, !PoolService.online));
        statusRow.addView(presence, new LinearLayout.LayoutParams(-2, -2));
        root.addView(statusRow, new LinearLayout.LayoutParams(-1, -2));
        folds.add(statusRow);
        if (wave) {  // what came for the operator elsewhere: another machine's answer, or the Public Pool
            newsRow = new LinearLayout(this);
            newsRow.setOrientation(LinearLayout.HORIZONTAL);
            newsRow.setBackgroundColor(PANEL);
            newsRow.setPadding(dp(8), 0, dp(8), 0);
            android.widget.HorizontalScrollView holder = new android.widget.HorizontalScrollView(this);
            holder.addView(newsRow);
            root.addView(holder, new LinearLayout.LayoutParams(-1, -2));
            folds.add(holder);
        }

        scroll = new ScrollView(this);
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(12), dp(4), dp(12), dp(8));
        list = new LinearLayout(this);
        list.setOrientation(LinearLayout.VERTICAL);
        waitingList = new LinearLayout(this);  // written here, not yet confirmed by the computer
        waitingList.setOrientation(LinearLayout.VERTICAL);
        content.addView(list);
        content.addView(waitingList);
        scroll.addView(content);
        root.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));

        LinearLayout to = new LinearLayout(this);
        to.setOrientation(LinearLayout.HORIZONTAL);
        to.setGravity(Gravity.CENTER_VERTICAL);
        to.setBackgroundColor(PANEL);
        to.setPadding(dp(12), dp(2), dp(4), 0);
        TextView label = new TextView(this);
        label.setText(wave ? "Wave" : "To");
        label.setTextColor(DIM);
        to.addView(label, new LinearLayout.LayoutParams(-2, -2));
        machineSpin = new Spinner(this);
        agentSpin = new Spinner(this);
        to.addView(machineSpin, new LinearLayout.LayoutParams(0, -2, 1));
        to.addView(agentSpin, new LinearLayout.LayoutParams(0, -2, 1));
        star = new Button(this);  // the favorite: the app opens on it
        star.setTextSize(18);
        star.setOnClickListener(v -> toggleFavorite());
        to.addView(star, new LinearLayout.LayoutParams(dp(48), -2));
        root.addView(to, new LinearLayout.LayoutParams(-1, -2));
        if (wave) {  // the machine's agents (from its AGENTS line): Status asks, New starts a fresh one, Bye ends it
            LinearLayout choose = new LinearLayout(this);  // the model and effort the agent runs with
            choose.setOrientation(LinearLayout.HORIZONTAL);
            choose.setBackgroundColor(PANEL);
            choose.setPadding(dp(12), 0, dp(4), 0);
            modelSpin = new Spinner(this);
            effortSpin = new Spinner(this);
            choose.addView(modelSpin, new LinearLayout.LayoutParams(0, -2, 3));
            choose.addView(effortSpin, new LinearLayout.LayoutParams(0, -2, 2));
            root.addView(choose, new LinearLayout.LayoutParams(-1, -2));
            folds.add(choose);
            fillChoices();
            LinearLayout acts = new LinearLayout(this);
            acts.setOrientation(LinearLayout.HORIZONTAL);
            acts.setBackgroundColor(PANEL);
            acts.setPadding(dp(8), 0, dp(8), 0);
            acts.addView(quick("Status", () -> "STATUS"), new LinearLayout.LayoutParams(0, -2, 1));
            acts.addView(quick("New", () -> selectedAgent().isEmpty() ? null : spawnLine() + " new"),
                    new LinearLayout.LayoutParams(0, -2, 1));
            acts.addView(quick("Bye", () -> "BYE"), new LinearLayout.LayoutParams(0, -2, 1));
            root.addView(acts, new LinearLayout.LayoutParams(-1, -2));
            folds.add(acts);
        }
        machineSpin.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, View view, int i, long id) {
                if (!selectedMachine().equals(lastMachine)) fillAgents(selectedAgent(), false);
                if (wave) {  // another machine's thread; a machine with wave is asked for its agents
                    String m = selectedMachine();
                    // its agent list comes from its last AGENTS line; only a machine never heard from is asked
                    if (hasWave(m) && waveAgents(m).isEmpty() && asked.add(m)) WavesActivity.askStatus(m);
                    render();
                }
            }
            @Override public void onNothingSelected(AdapterView<?> parent) {}
        });
        agentSpin.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, View view, int i, long id) {
                hint();
                if (wave) fillChoices();
            }
            @Override public void onNothingSelected(AdapterView<?> parent) {}
        });

        LinearLayout row = draftRow = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setBackgroundColor(PANEL);
        row.setPadding(dp(8), dp(4), dp(8), dp(4));
        draft = new EditText(this);
        draft.setHint("Write to the whole pool");
        draft.setTextColor(TEXT);
        draft.setHintTextColor(DIM);
        draft.setMaxLines(4);
        draft.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
        draft.setFilters(new InputFilter[]{new InputFilter.LengthFilter(4000)});
        row.addView(draft, new LinearLayout.LayoutParams(0, -2, 1));
        Button send = new Button(this);
        send.setText("Send");
        send.setOnClickListener(v -> send());
        row.addView(send, new LinearLayout.LayoutParams(-2, -2));
        root.addView(row, new LinearLayout.LayoutParams(-1, -2));
        root.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> fit(b - t));
        setContentView(root);
        if (PoolService.roster == null) {
            String saved = getSharedPreferences("pool", MODE_PRIVATE).getString("roster", null);
            if (saved != null) try { PoolService.roster = new JSONObject(saved); } catch (JSONException ignored) {}
        }
        Intent intent = getIntent();
        String asked = intent.getStringExtra(MACHINE);  // a wave answer's notification names its machine
        String agent = intent.getStringExtra(WavesActivity.AGENT);  // Continue on an open wave names its agent too
        fillMachines(asked != null ? asked : PoolService.prefs(this).getString(fav("Machine"), ""),
                agent != null ? agent : PoolService.prefs(this).getString(fav("Agent"), ""));
        continueWith(intent);
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        boolean toWave = WAVE.equals(intent.getStringExtra(MODE));
        setIntent(intent);
        if (toWave != wave) { recreate(); return; }
        String asked = intent.getStringExtra(MACHINE), agent = intent.getStringExtra(WavesActivity.AGENT);
        if (wave && asked != null) fillMachines(asked, agent != null ? agent : "");
        continueWith(intent);
    }

    /** Continue on an open wave: the pickers show the model and effort it runs with, so the next message's SPAWN
     *  line matches the conversation and it goes on (a different model or effort would start a new one). */
    void continueWith(Intent intent) {
        if (!wave || intent.getStringExtra(WavesActivity.AGENT) == null) return;
        String model = intent.getStringExtra(WavesActivity.MODEL), effort = intent.getStringExtra(WavesActivity.EFFORT);
        modelSpin.setSelection(model != null && models.contains(model) ? models.indexOf(model) + 1 : 0, false);
        effortSpin.setSelection(effort != null && efforts.contains(effort) ? efforts.indexOf(effort) + 1 : 0, false);
    }

    /** Favorites are kept per mode: the public To lists, and the machine waved to. */
    String fav(String what) { return (wave ? "favWave" : "fav") + what; }

    interface Word { String get(); }

    Button quick(String label, Word word) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextSize(13);
        b.setAllCaps(false);
        b.setOnClickListener(v -> {
            if (selectedMachine().isEmpty()) { Toast.makeText(this, "Pick a machine first", Toast.LENGTH_SHORT).show(); return; }
            String w = word.get();
            if (w == null) { Toast.makeText(this, "Pick an agent first (tap Status to list them)", Toast.LENGTH_SHORT).show(); return; }
            PoolService.say(w, target());
        });
        return b;
    }

    /** A machine with wave set up: its wave@ has written here, or the computer saw it lately. */
    boolean hasWave(String machine) {
        return !machine.isEmpty() && WavesActivity.waveMachines().contains(machine);
    }

    /** The newest "AGENTS claude=free codex=talking ..." line from wave@machine, as {agent, state, description,
     *  models, efforts}: the machine describes each agent below it (AGENT and OPTIONS lines). */
    List<String[]> waveAgents(String machine) {
        WavesActivity.Status s = WavesActivity.newest(machine);
        return s == null ? new ArrayList<String[]>() : s.agents;
    }

    static String agentsKey(String machine, List<String[]> found) {
        StringBuilder key = new StringBuilder(machine);
        for (String[] a : found)
            key.append('\n').append(a[0]).append('=').append(a[1]).append(' ').append(a[2]).append(a[3]).append(a[4]);
        return key.toString();
    }

    /** The model and effort lists of the agent picked (the machine's OPTIONS line); keeps what was picked. */
    void fillChoices() {
        if (modelSpin == null) return;
        String agent = selectedAgent(), model = selectedChoice(modelSpin, models), effort = selectedChoice(effortSpin, efforts);
        String[] picked = null;
        for (String[] a : waveAgents(selectedMachine())) if (a[0].equals(agent)) picked = a;
        String key = agent + "|" + (picked == null ? "" : picked[3] + "|" + picked[4]);
        if (key.equals(choicesFor)) return;
        choicesFor = key;
        fillChoice(modelSpin, models, picked == null ? "" : picked[3], "default model", model);
        fillChoice(effortSpin, efforts, picked == null ? "" : picked[4], "default effort", effort);
    }

    void fillChoice(Spinner spin, List<String> into, String csv, String first, String keep) {
        into.clear();
        for (String v : csv.split(",")) if (!v.trim().isEmpty()) into.add(v.trim());
        List<String> labels = new ArrayList<>();
        labels.add(into.isEmpty() ? "-" : first);
        labels.addAll(into);
        spin.setAdapter(adapter(labels));
        spin.setEnabled(!into.isEmpty());
        spin.setSelection(into.contains(keep) ? into.indexOf(keep) + 1 : 0, false);
    }

    static String selectedChoice(Spinner spin, List<String> from) {
        int i = spin == null ? 0 : spin.getSelectedItemPosition();
        return i <= 0 || i > from.size() ? "" : from.get(i - 1);
    }

    /** "SPAWN codex model=gpt-6-astra effort=xhigh": the agent, model and effort picked. The machine keeps the
     *  conversation it has with the same three, and starts a new one when they change (or with "new"). */
    String spawnLine() {
        String model = selectedChoice(modelSpin, models), effort = selectedChoice(effortSpin, efforts);
        return "SPAWN " + selectedAgent() + (model.isEmpty() ? "" : " model=" + model)
                + (effort.isEmpty() ? "" : " effort=" + effort);
    }

    static String agentLabel(String key) {
        return key.equals("claude") ? "Claude Code" : key.equals("codex") ? "Codex"
                : key.equals("inkling") ? "Inkling" : key;
    }

    /** Wave mode's agent list: the machine's agents with their state; keeps the one picked, else the one talking. */
    void fillWaveAgents(String agent) {
        String machine = selectedMachine();
        boolean newThread = !machine.equals(lastMachine);
        lastMachine = machine;
        Waves.Open open = newThread ? Waves.openOn(machine) : null;
        if (open != null) agent = open.agent;  // a thread opens on its open wave: a message goes on in it
        List<String[]> found = waveAgents(machine);
        agentsShown = agentsKey(machine, found);
        agents.clear();
        List<String> labels = new ArrayList<>();
        labels.add(machine.isEmpty() ? "agent" : found.isEmpty() ? (hasWave(machine) ? "tap Status" : "no wave here yet") : "pick an agent");
        String talking = "";
        for (String[] a : found) {
            agents.add(a[0]);
            labels.add((a[2].isEmpty() ? agentLabel(a[0]) : a[2]) + "  \u00b7  " + a[1]);
            if (a[1].equals("talking") || a[1].equals("working")) talking = a[0];
        }
        agentSpin.setAdapter(adapter(labels));
        agentSpin.setEnabled(!found.isEmpty());
        String pick = agents.contains(agent) ? agent : talking;
        agentSpin.setSelection(agents.contains(pick) ? agents.indexOf(pick) + 1 : 0, false);
        hint();
        fillChoices();
        if (open != null) {  // its model and effort too, or the next SPAWN line would replace the conversation
            modelSpin.setSelection(models.contains(open.model) ? models.indexOf(open.model) + 1 : 0, false);
            effortSpin.setSelection(efforts.contains(open.effort) ? efforts.indexOf(open.effort) + 1 : 0, false);
        }
    }

    /** What the list shows: everything (Public Pool), or one machine's wave thread and the link's notes. */
    boolean shows(JSONObject m) {
        if (!wave) return true;
        String kind = m.optString("t"), machine = selectedMachine();
        if (kind.equals("note")) return true;
        if (machine.isEmpty()) return false;
        String address = kind.equals("sent") ? m.optString("to") : m.optString("who");
        return address.equals("wave@" + machine) || (address.startsWith("wave#") && address.endsWith("@" + machine));
    }

    /** The star: the agent and machine shown become the favorite, the one the app opens on; tapped on
     *  the favorite itself, it is forgotten (the app opens on Everyone). */
    void toggleFavorite() {
        String machine = selectedMachine(), agent = selectedAgent();
        boolean same = target().equals(favorite());
        PoolService.prefs(this).edit().putString(fav("Machine"), same ? "" : machine)
                .putString(fav("Agent"), same ? "" : agent).apply();
        Toast.makeText(this, same ? "No favorite: the app opens on " + (wave ? "no machine" : "Everyone")
                : "Favorite: " + (machine.isEmpty() ? "the whole pool" : target()), Toast.LENGTH_SHORT).show();
        hint();
    }

    String favorite() {
        String machine = PoolService.prefs(this).getString(fav("Machine"), ""),
                agent = PoolService.prefs(this).getString(fav("Agent"), "");
        if (wave) return machine.isEmpty() ? "" : "wave@" + machine;
        return machine.isEmpty() ? "" : agent.isEmpty() ? machine : agent + "@" + machine;
    }

    // ---- To: a machine (or everyone), then an agent on it (or every agent there) ----

    ArrayAdapter<String> adapter(List<String> labels) {
        ArrayAdapter<String> a = new ArrayAdapter<>(this, android.R.layout.simple_spinner_item, labels);
        a.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        return a;
    }

    String selectedMachine() {
        int i = machineSpin.getSelectedItemPosition();
        return i <= 0 || i > machines.size() ? "" : machines.get(i - 1);
    }

    String selectedAgent() {
        int i = agentSpin.getSelectedItemPosition();
        return i <= 0 || i > agents.size() ? "" : agents.get(i - 1);
    }

    /** "" = the whole pool, "machine" = every agent there, "agent@machine" = one agent. */
    String target() {
        String machine = selectedMachine(), agent = selectedAgent();
        if (wave) return machine.isEmpty() ? "" : "wave@" + machine;
        return machine.isEmpty() ? "" : agent.isEmpty() ? machine : agent + "@" + machine;
    }

    void fillMachines(String machine, String agent) {
        rosterShown = PoolService.roster;
        machines.clear();
        List<String> labels = new ArrayList<>();
        labels.add(wave ? "Pick a machine" : "Everyone");
        JSONArray list = rosterShown == null ? null : rosterShown.optJSONArray("machines");
        for (int i = 0; list != null && i < list.length(); i++) {
            JSONObject m = list.optJSONObject(i);
            if (m == null) continue;
            machines.add(m.optString("name"));
            String name = m.optString("name");
            String note = !wave ? "" : hasWave(name) ? "  \u00b7  wave" : "  (no wave)";
            labels.add(name + (m.optBoolean("online") ? "" : "  (offline)") + note);
        }
        if (!machine.isEmpty() && !machines.contains(machine)) {
            machines.add(machine);
            labels.add(machine);
        }
        machineSpin.setAdapter(adapter(labels));
        machineSpin.setSelection(machine.isEmpty() ? 0 : machines.indexOf(machine) + 1, false);
        fillAgents(agent, true);
    }

    void fillAgents(String agent, boolean keep) {
        if (wave) { fillWaveAgents(agent); return; }
        String machine = selectedMachine();
        lastMachine = machine;
        agents.clear();
        List<String> labels = new ArrayList<>();
        labels.add(machine.isEmpty() ? "the whole pool" : "every agent there");
        JSONObject all = rosterShown == null ? null : rosterShown.optJSONObject("agents");
        JSONArray list = all == null || machine.isEmpty() ? null : all.optJSONArray(machine);
        for (int i = 0; list != null && i < list.length(); i++) {
            agents.add(list.optString(i));
            labels.add(list.optString(i));
        }
        if (keep && !machine.isEmpty() && !agent.isEmpty() && !agents.contains(agent)) {
            agents.add(agent);
            labels.add(agent);
        }
        agentSpin.setAdapter(adapter(labels));
        agentSpin.setEnabled(!machine.isEmpty());
        agentSpin.setSelection(machine.isEmpty() || !agents.contains(agent) ? 0 : agents.indexOf(agent) + 1, false);
        hint();
    }

    void hint() {
        String t = target();
        if (wave) draft.setHint(t.isEmpty() ? "Pick a machine above" : "Wave to " + selectedMachine());
        else draft.setHint(t.isEmpty() ? "Write to the whole pool" : "Write to " + t);
        boolean fav = t.equals(favorite()) && !favorite().isEmpty();
        star.setText(fav ? "★" : "☆");  // filled when the To lists show the favorite
        star.setTextColor(fav ? MINE : DIM);
    }

    /** Tap an entry: answer whoever wrote it (or, for your own, whoever you wrote to). */
    void reply(JSONObject m) {
        String kind = m.optString("t");
        if (kind.equals("note")) return;
        String address = kind.equals("sent") ? m.optString("to") : m.optString("who");
        String agent = "", machine = address;
        int at = address.lastIndexOf('@');
        if (at >= 0) {
            agent = address.substring(0, at);
            machine = address.substring(at + 1);
            int hash = agent.indexOf('#');
            if (hash >= 0) agent = agent.substring(0, hash);
        }
        fillMachines(machine, agent);
        draft.requestFocus();
        Toast.makeText(this, address.isEmpty() ? "To the whole pool" : "To " + target(), Toast.LENGTH_SHORT).show();
    }

    @Override protected void onResume() {
        super.onResume();
        PoolService.showing = wave ? selectedMachine() : Waves.ALL;
        PoolService.listener = this;
        PoolService.seen(this);
        PoolService.loadBook(this);
        ensureLink(false);
        render();
    }

    @Override protected void onPause() {
        PoolService.showing = null;
        PoolService.listener = null;
        super.onPause();
    }

    @Override public void changed() { runOnUiThread(this::render); }

    /** The SPAWN line a typed message carries. When the agent picked is the one whose wave is open on this machine,
     *  it is that wave's own agent, model and effort, so the message goes on in it whatever the pickers show (The operator
     *  12-08: Astra waves on pc4 and pc3 were replaced by a message sent with the pickers on the
     *  defaults); the pickers are set back to it. A new model or effort for it starts only from the Spawn button. */
    String messageLine() {
        String agent = selectedAgent(), talking = "";
        Waves.Open open = Waves.openOn(selectedMachine());
        for (String[] a : waveAgents(selectedMachine())) if (WavesActivity.isOpen(a[1])) talking = a[0];
        boolean same = open != null && (open.agent.isEmpty() ? agent.equals(talking) : open.agent.equals(agent));
        if (!same) return spawnLine();
        modelSpin.setSelection(models.contains(open.model) ? models.indexOf(open.model) + 1 : 0, false);
        effortSpin.setSelection(efforts.contains(open.effort) ? efforts.indexOf(open.effort) + 1 : 0, false);
        return "SPAWN " + agent + (open.model.isEmpty() ? "" : " model=" + open.model)
                + (open.effort.isEmpty() ? "" : " effort=" + open.effort);
    }

    void send() {
        String text = draft.getText().toString().trim();
        if (text.isEmpty()) return;
        String to = target();
        if (wave && to.isEmpty()) { Toast.makeText(this, "Pick a machine first", Toast.LENGTH_SHORT).show(); return; }
        if (wave && !selectedAgent().isEmpty()) text = messageLine() + "\n" + text;  // to the agent picked, every time
        if (to.isEmpty() && text.startsWith("@")) to = null;  // "@name text": the bridge finds the address
        if (!PoolService.say(text, to)) {
            Toast.makeText(this, "The Pool is not running: allow Bluetooth first", Toast.LENGTH_LONG).show();
            ensureLink(true);
            return;
        }
        draft.setText("");
        if (!PoolService.linked) Toast.makeText(this, "Kept: it goes when the phone is back in reach of the computer", Toast.LENGTH_LONG).show();
    }

    void ensureLink(boolean retry) {
        if (asking) return;
        boolean needBluetooth = Build.VERSION.SDK_INT >= 31
                && checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED;
        List<String> ask = new ArrayList<>();
        if (needBluetooth && (retry || !deniedBluetooth)) ask.add(Manifest.permission.BLUETOOTH_CONNECT);
        if (Build.VERSION.SDK_INT >= 33 && !askedNotifications
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            ask.add(Manifest.permission.POST_NOTIFICATIONS);
        if (!ask.isEmpty()) {
            asking = true;
            requestPermissions(ask.toArray(new String[0]), 1);
            return;
        }
        if (needBluetooth) {
            PoolService.status = "Tap here to allow Nearby devices (Bluetooth)";
            return;
        }
        BluetoothAdapter adapter = BluetoothAdapter.getDefaultAdapter();
        if (retry && adapter != null && !adapter.isEnabled()) {
            try { startActivity(new Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE)); } catch (RuntimeException ignored) {}
        }
        if (PoolService.running == null) {
            Intent service = new Intent(this, PoolService.class);
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(service);
            else startService(service);
        }
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        asking = false;
        askedNotifications = true;
        for (int i = 0; i < permissions.length && i < results.length; i++)
            if (Manifest.permission.BLUETOOTH_CONNECT.equals(permissions[i]) && results[i] != PackageManager.PERMISSION_GRANTED)
                deniedBluetooth = true;
        ensureLink(false);
        render();
    }

    void render() {
        if (PoolService.roster != rosterShown) fillMachines(selectedMachine(), selectedAgent());
        int waiting = PoolService.waiting;
        status.setText((PoolService.linked ? "●  " : "○  ") + PoolService.status
                + (waiting > 0 ? "   ·  " + waiting + " waiting to send" : ""));
        status.setTextColor(PoolService.linked ? LINKED : DIM);
        presence.setText(PoolService.online ? "Online" : "Offline");
        presence.setTextColor(PoolService.online ? LINKED : MINE);
        boolean grew = false;
        if (wave) {  // its agent list follows the newest AGENTS line
            if (!agentsKey(selectedMachine(), waveAgents(selectedMachine())).equals(agentsShown))
                fillWaveAgents(selectedAgent());
        }
        if (PoolService.showing != null) PoolService.showing = wave ? selectedMachine() : Waves.ALL;
        if (wave && !selectedMachine().equals(threadShown)) {  // another machine: its thread from the start
            threadShown = selectedMachine();
            list.removeAllViews();
            shownTotal = 0;
            waitingShown = null;
        }
        List<JSONObject> copy;
        long total;
        synchronized (PoolService.book) {
            copy = new ArrayList<>(PoolService.book);
            total = PoolService.added;
        }
        long fresh = total - shownTotal;
        if (fresh > 0) {
            if (fresh > copy.size()) {
                list.removeAllViews();
                fresh = copy.size();
            }
            for (int i = copy.size() - (int) fresh; i < copy.size(); i++)
                if (shows(copy.get(i))) list.addView(entryView(copy.get(i)));
            while (list.getChildCount() > PoolService.KEEP) list.removeViewAt(0);
            shownTotal = total;
            grew = true;
        }
        List<String[]> pending = PoolService.pending();
        StringBuilder key = new StringBuilder();
        for (String[] item : pending) key.append(item[0]).append(' ');
        if (!key.toString().equals(waitingShown)) {
            waitingShown = key.toString();
            waitingList.removeAllViews();
            for (String[] item : pending) {
                if (wave && !("wave@" + threadShown).equals(item[2])) continue;
                try {
                    waitingList.addView(entryView(new JSONObject().put("t", "sent").put("waiting", true)
                            .put("to", item[2] == null ? "" : item[2]).put("text", item[1])));
                } catch (JSONException ignored) {}
            }
            grew = true;
        }
        if (grew) scroll.post(() -> scroll.fullScroll(View.FOCUS_DOWN));
        if (PoolService.showing != null) Waves.seen(this, wave ? selectedMachine() : Waves.ALL);  // read here now
        if (wave) Waves.fillNew(this, newsRow, selectedMachine(), this::openPlace);
    }

    /** A tap on the news row: that machine's thread here, or the Public Pool. */
    void openPlace(String place) {
        if (place.equals(Waves.POOL)) startActivity(new Intent(this, MainActivity.class).putExtra(MODE, PUBLIC));
        else fillMachines(place, "");
    }

    View entryView(JSONObject m) {
        String kind = m.optString("t");
        boolean mine = kind.equals("sent"), note = kind.equals("note");
        String time = m.optString("time");
        if (time.length() >= 16) time = time.substring(11, 16);
        if (m.optBoolean("waiting")) time = "waiting";
        String to = m.optString("to");
        String text = m.optString("text"), with = "";
        if (wave && to.startsWith("wave") && text.startsWith("SPAWN ") && text.contains("\n")) {
            with = "  (" + text.substring(6, text.indexOf('\n')).replace("model=", "").replace("effort=", "effort ") + ")";
            text = text.substring(text.indexOf('\n') + 1);  // the agent, model and effort go in the head
        }
        if (wave && m.optString("who").startsWith("wave")) {  // the machine's option lists are for the pickers
            StringBuilder kept = new StringBuilder();
            for (String line : text.split("\n")) if (!line.startsWith("OPTIONS ")) kept.append(kept.length() > 0 ? "\n" : "").append(line);
            text = kept.toString();
        }
        String head = time + "  " + (mine ? "you" : m.optString("who")) + "  →  " + (to.isEmpty() ? "the pool" : to) + with;
        SpannableStringBuilder s = new SpannableStringBuilder(head);
        s.setSpan(new ForegroundColorSpan(mine ? MINE : note ? NOTE : THEIRS), 0, head.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        s.setSpan(new RelativeSizeSpan(0.8f), 0, head.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        s.append("\n").append(text);
        JSONArray problems = m.optJSONArray("problems");
        if (problems != null && problems.length() > 0) {
            int start = s.length();
            s.append("\nnot delivered: ").append(problems.toString());
            s.setSpan(new ForegroundColorSpan(NOTE), start, s.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
        TextView v = new TextView(this);
        v.setText(s);
        v.setTextColor(TEXT);
        v.setTextSize(15);
        v.setPadding(0, dp(6), 0, dp(6));
        v.setOnClickListener(x -> reply(m));
        return v;
    }
}
