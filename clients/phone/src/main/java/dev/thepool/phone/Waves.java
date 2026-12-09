package dev.thepool.phone;

import android.content.Context;
import android.content.SharedPreferences;
import android.widget.Button;
import android.widget.LinearLayout;
import org.json.JSONObject;

import java.text.ParseException;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/** Open waves and unread messages, worked out on the phone from its own book: no machine is asked anything (a STATUS
 *  to every machine wrote two entries per machine into the book each time the Waves screen opened). */
final class Waves {
    static final String POOL = "pool", ALL = "all";

    private Waves() {}

    /** A wave the book says is open: the agent (or "" for the machine's default), model, effort, when it began,
     *  when it last moved, and whether a message of the operator's still waits for its answer. */
    static class Open {
        String machine, agent = "", model = "", effort = "", since = "", last = "";
        boolean working;

        Open(String machine) { this.machine = machine; }

        boolean same(String a, String m, String e) { return agent.equals(a) && model.equals(m) && effort.equals(e); }

        /** "Codex (gpt-6.2-astra, effort xhigh)" */
        String label() {
            String name = agent.isEmpty() ? "default agent" : MainActivity.agentLabel(agent);
            String with = model + (effort.isEmpty() ? "" : (model.isEmpty() ? "" : ", ") + "effort " + effort);
            return name + (with.isEmpty() ? "" : " (" + with + ")");
        }
    }

    static long millis(String stamp) {
        try {
            return new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).parse(stamp).getTime();
        } catch (ParseException | NullPointerException e) {
            return 0;
        }
    }

    static String hhmm(String stamp) { return stamp.length() >= 16 ? stamp.substring(11, 16) : stamp; }

    static String hhmm(long ms) { return new SimpleDateFormat("HH:mm", Locale.US).format(new java.util.Date(ms)); }

    /** The waves open now, newest first: the book replayed as pool_wave.py keeps a conversation. The operator's SPAWN opens
     *  one (the same agent, model and effort goes on; another replaces the old), his message moves it, only BYE
     *  closes it (12-08: never for being quiet); the machine's refusals undo a SPAWN, and an AGENTS line
     *  (its own word: STATUS, SPAWNED and BYE answers carry one) says whether one is open. */
    static List<Open> open() {
        Map<String, Open> now = new LinkedHashMap<>(), before = new LinkedHashMap<>();
        Map<String, Boolean> spawning = new LinkedHashMap<>();
        List<JSONObject> copy;
        synchronized (PoolService.book) { copy = new ArrayList<>(PoolService.book); }
        for (JSONObject m : copy) {
            String kind = m.optString("t"), time = m.optString("time"), text = m.optString("text").trim();
            if (kind.equals("sent") && m.optString("to").startsWith("wave@")) {
                String machine = m.optString("to").substring(5), first = text.split("\n", 2)[0].trim();
                boolean more = text.contains("\n") && !text.substring(text.indexOf('\n') + 1).trim().isEmpty();
                String head = first.split("\\s+", 2)[0].toUpperCase(Locale.US);
                Open cur = now.get(machine);
                if (head.equals("STATUS")) continue;
                if (head.equals("BYE")) { now.remove(machine); continue; }
                if (head.equals("SPAWN")) {
                    String agent = "", model = "", effort = "";
                    boolean fresh = false;
                    for (String w : first.split("\\s+")) {
                        if (w.equalsIgnoreCase("SPAWN")) continue;
                        if (w.equalsIgnoreCase("new")) fresh = true;
                        else if (w.startsWith("model=")) model = w.substring(6);
                        else if (w.startsWith("effort=")) effort = w.substring(7).toLowerCase(Locale.US);
                        else if (agent.isEmpty()) agent = w.toLowerCase(Locale.US);
                    }
                    before.put(machine, cur);
                    spawning.put(machine, true);
                    if (cur == null || fresh || !cur.same(agent, model, effort)) {
                        cur = new Open(machine);
                        cur.agent = agent;
                        cur.model = model;
                        cur.effort = effort;
                        cur.since = time;
                        now.put(machine, cur);
                    }
                    cur.last = time;
                    cur.working = more;
                    continue;
                }
                if (cur == null) {  // a message with no agent picked: the machine's default agent
                    cur = new Open(machine);
                    cur.since = time;
                    now.put(machine, cur);
                }
                cur.last = time;
                cur.working = true;
            } else if (kind.equals("entry") && m.optString("who").startsWith("wave@")) {
                String machine = m.optString("who").substring(5);
                Open cur = now.get(machine);
                boolean wasSpawn = Boolean.TRUE.equals(spawning.remove(machine));
                if (text.startsWith("BYE:")) { now.remove(machine); continue; }
                if (text.startsWith("BUSY:") || text.startsWith("NOT ALLOWED") || text.startsWith("no ")) {
                    if (wasSpawn) {  // nothing was started: the open one, if any, goes on
                        Open was = before.get(machine);
                        if (was == null) now.remove(machine); else now.put(machine, was);
                    } else if (cur != null) cur.working = false;
                    continue;
                }
                if (text.startsWith("SPAWNED")) {
                    if (cur != null) cur.last = time;
                    continue;
                }
                if (text.startsWith("AGENTS ")) {  // a STATUS answer: the machine's own word on what is open
                    String[] talking = null;
                    for (String[] a : WavesActivity.parseAgents(text)) if (WavesActivity.isOpen(a[1])) talking = a;
                    if (talking == null) { now.remove(machine); continue; }
                    if (cur == null || (!cur.agent.isEmpty() && !cur.agent.equals(talking[0]))) {
                        String[] p = WavesActivity.picked(talking[2]);
                        cur = new Open(machine);
                        cur.agent = talking[0];
                        cur.model = p[0];
                        cur.effort = p[1];
                        cur.since = cur.last = time;
                        now.put(machine, cur);
                    }
                    cur.working = talking[1].equals("working");
                    continue;
                }
                if (cur == null) {  // an answer whose start this phone did not keep
                    cur = new Open(machine);
                    cur.since = time;
                    now.put(machine, cur);
                }
                cur.last = time;
                cur.working = false;
            }
        }
        List<Open> out = new ArrayList<>();
        for (Open o : now.values()) out.add(0, o);
        return out;
    }

    /** The wave open on this machine, or null. */
    static Open openOn(String machine) {
        for (Open o : open()) if (o.machine.equals(machine)) return o;
        return null;
    }

    // ---- unread: what came for the operator since he last looked at its thread ----

    /** An entry that pings: anything written to him, except a wave machine's agent list or what a tap did. */
    static boolean news(JSONObject m) {
        if (!m.optString("t").equals("entry")) return false;
        String said = m.optString("text");
        return !(m.optString("who").startsWith("wave")
                && (said.startsWith("AGENTS ") || said.startsWith("SPAWNED ") || said.startsWith("BYE:")));
    }

    /** Where an entry is read: its machine's wave thread ("wave@pc3" -> "pc3"), else the Public Pool. */
    static String where(JSONObject m) {
        String who = m.optString("who");
        int at = who.lastIndexOf('@');
        return who.startsWith("wave") && at > 0 ? who.substring(at + 1) : POOL;
    }

    static SharedPreferences seenPrefs(Context c) { return c.getSharedPreferences("seen", Context.MODE_PRIVATE); }

    /** Everything up to the newest entry is seen where the operator looks now: a machine's wave thread, or ALL (the Public
     *  Pool shows every entry). */
    static void seen(Context c, String place) {
        String newest = newestTime();
        if (newest.isEmpty()) return;
        SharedPreferences p = seenPrefs(c);
        if (newest.compareTo(p.getString(place, "")) > 0) p.edit().putString(place, newest).apply();
    }

    static String newestTime() {
        synchronized (PoolService.book) {
            for (int i = PoolService.book.size() - 1; i >= 0; i--) {
                String t = PoolService.book.get(i).optString("time");
                if (!t.isEmpty()) return t;
            }
        }
        return "";
    }

    /** {place: count} of news not yet seen there, places in the order their newest came. The first look starts
     *  the count (what the book held before this version is not news). */
    static Map<String, Integer> unread(Context c) {
        SharedPreferences p = seenPrefs(c);
        String start = p.getString("start", "");
        if (start.isEmpty()) {
            start = newestTime();
            if (start.isEmpty()) return new LinkedHashMap<>();
            p.edit().putString("start", start).apply();
        }
        String all = p.getString(ALL, "");
        if (all.compareTo(start) > 0) start = all;
        Map<String, Integer> out = new LinkedHashMap<>();
        synchronized (PoolService.book) {
            for (JSONObject m : PoolService.book) {
                if (!news(m)) continue;
                String place = where(m), time = m.optString("time");
                if (time.compareTo(start) <= 0 || time.compareTo(p.getString(place, "")) <= 0) continue;
                Integer had = out.remove(place);
                out.put(place, had == null ? 1 : had + 1);
            }
        }
        return out;
    }

    interface Pick { void open(String place); }

    /** The "new for you" row: one button per place with news, newest last; hidden when there is none. */
    static void fillNew(Context c, LinearLayout strip, String except, Pick pick) {
        strip.removeAllViews();
        for (Map.Entry<String, Integer> e : unread(c).entrySet()) {
            if (e.getKey().equals(except)) continue;
            String place = e.getKey();
            Button b = new Button(c);
            b.setAllCaps(false);
            b.setTextSize(13);
            b.setTextColor(MainActivity.MINE);
            b.setText((place.equals(POOL) ? "Public Pool" : place) + "  " + e.getValue() + " new");
            b.setOnClickListener(v -> pick.open(place));
            strip.addView(b, new LinearLayout.LayoutParams(-2, -2));
        }
        strip.setVisibility(strip.getChildCount() == 0 ? android.view.View.GONE : android.view.View.VISIBLE);
    }
}
