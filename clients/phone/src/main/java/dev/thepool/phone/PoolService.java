package dev.thepool.phone;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothServerSocket;
import android.bluetooth.BluetoothSocket;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.os.VibrationEffect;
import android.os.Vibrator;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.Closeable;
import java.io.DataInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Date;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Set;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Holds the Bluetooth link to the computer's Pool bridge, keeps the book, and pings on every entry. */
public class PoolService extends Service {
    static final UUID SERVICE = UUID.fromString("5c0f61f6-3f3c-4b8e-9d2a-7b51c3a0e0f1"); // as in pool_bridge.py
    static final String LINK = "link", MESSAGES = "messages";
    static final int LINK_ID = 1, MESSAGE_ID = 2, KEEP = 300;

    interface Listener { void changed(); }

    static final List<JSONObject> book = new ArrayList<>();  // guarded by itself
    static long added;                                        // entries ever added, guarded by book
    static boolean loaded;                                    // guarded by book
    static final List<String> unseen = new ArrayList<>();
    static volatile String status = "Starting";
    static volatile boolean linked;
    static volatile String showing;  // what is on screen: a machine's wave thread, Waves.ALL, "" (no thread), null (none)
    static volatile Listener listener;
    static volatile PoolService running;
    static volatile JSONObject roster;                       // machines and agents, for the To lists
    static volatile int waiting;                             // messages written here, not yet confirmed
    static volatile boolean online = true, statusPending;    // the operator at the phone; a change not yet sent

    final ExecutorService writer = Executors.newSingleThreadExecutor();
    final ConcurrentLinkedQueue<String[]> outbox = new ConcurrentLinkedQueue<>();  // {id, text, to or null}
    final Set<String> sentOnLink = Collections.synchronizedSet(new HashSet<String>());
    volatile BluetoothServerSocket server;
    volatile BluetoothSocket peer;
    volatile boolean stopping;

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public void onCreate() {
        super.onCreate();
        channels();
        try {
            Notification n = linkNotification("Waiting for the computer");
            if (Build.VERSION.SDK_INT >= 29) startForeground(LINK_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
            else startForeground(LINK_ID, n);
        } catch (RuntimeException e) {  // no Bluetooth permission yet (Android 14+ refuses the service)
            status = "Allow Nearby devices, then open the Pool again";
            changed();
            stopSelf();
            return;
        }
        running = this;
        loadBook(this);
        loadOutbox();
        new Thread(this::listen, "pool-link").start();
    }

    @Override public int onStartCommand(Intent intent, int flags, int id) { return START_STICKY; }

    @Override public void onDestroy() {
        stopping = true;
        if (running == this) running = null;
        close(server);
        close(peer);
        writer.shutdownNow();
        linked = false;
        status = "Stopped";
        changed();
        super.onDestroy();
    }

    // ---- the link ----

    void listen() {
        BluetoothAdapter adapter = BluetoothAdapter.getDefaultAdapter();
        while (!stopping) {
            try {
                if (adapter == null) { setStatus("This device has no Bluetooth", false); return; }
                if (!adapter.isEnabled()) { setStatus("Bluetooth is off", false); pause(5000); continue; }
                setStatus("Waiting for the computer", false);
                server = adapter.listenUsingRfcommWithServiceRecord("The Pool", SERVICE);
                BluetoothSocket socket = server.accept();
                close(server);
                server = null;
                serve(socket);
            } catch (Exception e) {  // IOException, SecurityException
                close(server);
                server = null;
                if (!stopping) { setStatus("Waiting for the computer (" + e.getMessage() + ")", false); pause(5000); }
            }
        }
    }

    void serve(BluetoothSocket socket) {
        peer = socket;
        String name = "the computer";
        try { name = socket.getRemoteDevice().getName(); } catch (RuntimeException ignored) {}
        setStatus("Linked to " + name, true);
        sentOnLink.clear();  // whatever was not confirmed on the last link goes again (the bridge never writes it twice)
        flush();
        try {
            DataInputStream in = new DataInputStream(socket.getInputStream());
            while (!stopping) {
                byte[] data = new byte[in.readUnsignedShort()];
                in.readFully(data);
                try { handle(new JSONObject(new String(data, StandardCharsets.UTF_8))); }
                catch (org.json.JSONException ignored) {}
            }
        } catch (Exception ignored) {  // the link ended
        } finally {
            close(socket);
            peer = null;
            if (!stopping) setStatus("Waiting for the computer", false);
        }
    }

    void handle(JSONObject m) {
        String t = m.optString("t");
        if (t.equals("hello")) {
            setStatus("Linked to " + m.optString("machine") + " as " + m.optString("me"), true);
        } else if (t.equals("entry")) {
            add(this, m);
            if (Waves.news(m)) ping(m);  // a wave machine's agent list, or what a tap did, is not news
        } else if (t.equals("sent")) {
            String id = m.optString("id");
            if (id.isEmpty() || confirmed(id)) add(this, m);  // a repeated answer is not shown twice
        } else if (t.equals("error")) {
            String id = m.optString("id");
            if (!id.isEmpty()) confirmed(id);
            add(this, note(m.optString("text")));
        } else if (t.equals("status")) {
            if (!statusPending) {  // a change made here and not sent yet wins
                online = m.optBoolean("online", true);
                prefs(this).edit().putBoolean("online", online).apply();
                changed();
            }
        } else if (t.equals("roster")) {
            roster = m;
            getSharedPreferences("pool", MODE_PRIVATE).edit().putString("roster", m.toString()).apply();
            changed();
        }
    }

    /** Called by the screen: the text goes now, or as soon as the computer links. to: an address,
     *  "" for the whole pool, or null to let the bridge read an "@name" at the start of the text. */
    static boolean say(String text, String to) {
        PoolService s = running;
        if (s == null) return false;
        s.outbox.add(new String[]{UUID.randomUUID().toString(), text, to});
        s.saveOutbox();
        s.flush();
        return true;
    }

    /** Messages written here and not yet confirmed by the computer, oldest first (shown as waiting). */
    static List<String[]> pending() {
        PoolService s = running;
        return s == null ? new ArrayList<String[]>() : new ArrayList<>(s.outbox);
    }

    /** Operator online/offline, set on the phone: kept here and sent when linked. */
    static void setOnline(Context c, boolean value) {
        online = value;
        statusPending = true;
        prefs(c).edit().putBoolean("online", value).putBoolean("statusPending", true).apply();
        PoolService s = running;
        if (s != null) s.flush();
        changed();
    }

    static android.content.SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("pool", MODE_PRIVATE);
    }

    /** The computer wrote this message: it leaves the outbox. False if it had already left. */
    boolean confirmed(String id) {
        boolean found = false;
        for (Iterator<String[]> it = outbox.iterator(); it.hasNext(); ) {
            if (it.next()[0].equals(id)) {
                it.remove();
                found = true;
            }
        }
        if (found) saveOutbox();
        return found;
    }

    void flush() {
        try {
            writer.execute(() -> {
                BluetoothSocket p = peer;
                if (p == null) return;
                try {
                    OutputStream out = p.getOutputStream();
                    if (statusPending) {
                        boolean value = online;
                        write(out, new JSONObject().put("t", "status").put("online", value));
                        if (online == value) {
                            statusPending = false;
                            prefs(this).edit().putBoolean("statusPending", false).apply();
                        }
                    }
                    for (String[] item : outbox) {  // each message once per link, kept until confirmed
                        if (!sentOnLink.add(item[0])) continue;
                        JSONObject m = new JSONObject().put("t", "say").put("id", item[0]).put("text", item[1]);
                        if (item[2] != null) m.put("to", item[2]);
                        write(out, m);
                    }
                } catch (Exception e) {
                    close(p);
                }
            });
        } catch (RuntimeException ignored) {}  // shutting down
    }

    static void write(OutputStream out, JSONObject m) throws java.io.IOException {
        byte[] data = m.toString().getBytes(StandardCharsets.UTF_8);
        byte[] frame = new byte[data.length + 2];
        frame[0] = (byte) (data.length >> 8);
        frame[1] = (byte) data.length;
        System.arraycopy(data, 0, frame, 2, data.length);
        out.write(frame);
        out.flush();
    }

    /** Unsent messages survive the phone going out of reach or being switched off. */
    void saveOutbox() {
        synchronized (outbox) {
            StringBuilder all = new StringBuilder();
            for (String[] item : outbox) {
                try {
                    JSONObject m = new JSONObject().put("id", item[0]).put("text", item[1]);
                    if (item[2] != null) m.put("to", item[2]);
                    all.append(m.toString()).append('\n');
                } catch (org.json.JSONException ignored) {}
            }
            try (FileOutputStream out = new FileOutputStream(new File(getFilesDir(), "outbox.jsonl"), false)) {
                out.write(all.toString().getBytes(StandardCharsets.UTF_8));
            } catch (Exception ignored) {}
            waiting = outbox.size();
        }
        changed();
    }

    void loadOutbox() {
        File file = new File(getFilesDir(), "outbox.jsonl");
        if (!file.exists()) return;
        try (BufferedReader in = new BufferedReader(new InputStreamReader(new FileInputStream(file), StandardCharsets.UTF_8))) {
            for (String line; (line = in.readLine()) != null; ) {
                try {
                    JSONObject m = new JSONObject(line);
                    String id = m.optString("id");  // 0.4 kept no id
                    outbox.add(new String[]{id.isEmpty() ? UUID.randomUUID().toString() : id, m.optString("text"),
                            m.has("to") ? m.optString("to") : null});
                } catch (org.json.JSONException ignored) {}
            }
        } catch (Exception ignored) {}
        waiting = outbox.size();
    }

    // ---- the ping ----

    void ping(JSONObject m) {
        if (!online) return;  // the operator is not at the phone: it stays quiet (the entry is in the book)
        String on = showing;  // shown where he is looking: a buzz; anything else (another machine's answer) notifies
        if (on != null && (on.equals(Waves.ALL) || on.equals(Waves.where(m)))) { buzz(); return; }
        String who = m.optString("who"), text = m.optString("text");
        int count;
        List<String> lines;
        synchronized (unseen) {
            unseen.add(who + ": " + text.replace('\n', ' '));
            count = unseen.size();
            lines = new ArrayList<>(unseen.subList(Math.max(0, count - 6), count));
        }
        Notification.Builder b = builder(MESSAGES)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentIntent(openFor(who))
                .setAutoCancel(true)
                .setShowWhen(true)
                .setWhen(System.currentTimeMillis());
        if (count == 1) {
            b.setContentTitle(who).setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text));
        } else {
            Notification.InboxStyle inbox = new Notification.InboxStyle().setSummaryText(count + " new");
            for (String line : lines) inbox.addLine(line);
            b.setContentTitle(count + " new in the Pool").setContentText(who + ": " + text).setStyle(inbox);
        }
        if (Build.VERSION.SDK_INT < 26) b.setPriority(Notification.PRIORITY_HIGH).setDefaults(Notification.DEFAULT_ALL);
        try { manager().notify(MESSAGE_ID, b.build()); } catch (RuntimeException ignored) {}
    }

    static void seen(Context c) {
        synchronized (unseen) { unseen.clear(); }
        ((NotificationManager) c.getSystemService(NOTIFICATION_SERVICE)).cancel(MESSAGE_ID);
    }

    /** With the app open: the same buzz as the message notification, as a notification vibration (Android 13+
     *  may drop a vibration that names no usage). */
    void buzz() {
        Vibrator v = (Vibrator) getSystemService(VIBRATOR_SERVICE);
        if (v == null || !v.hasVibrator()) return;
        long[] pattern = {0, 300, 150, 300};  // as the "messages" channel
        if (Build.VERSION.SDK_INT >= 33) {
            v.vibrate(VibrationEffect.createWaveform(pattern, -1),
                    android.os.VibrationAttributes.createForUsage(android.os.VibrationAttributes.USAGE_NOTIFICATION));
        } else if (Build.VERSION.SDK_INT >= 26) {
            v.vibrate(VibrationEffect.createWaveform(pattern, -1), new android.media.AudioAttributes.Builder()
                    .setUsage(android.media.AudioAttributes.USAGE_NOTIFICATION)
                    .setContentType(android.media.AudioAttributes.CONTENT_TYPE_SONIFICATION).build());
        } else {
            v.vibrate(pattern, -1);
        }
    }

    void channels() {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationChannel link = new NotificationChannel(LINK, "Link to the computer", NotificationManager.IMPORTANCE_LOW);
        link.setShowBadge(false);
        NotificationChannel messages = new NotificationChannel(MESSAGES, "Pool messages", NotificationManager.IMPORTANCE_HIGH);
        messages.enableVibration(true);
        messages.setVibrationPattern(new long[]{0, 300, 150, 300});
        messages.enableLights(true);
        manager().createNotificationChannel(link);
        manager().createNotificationChannel(messages);
    }

    Notification linkNotification(String text) {
        Notification.Builder b = builder(LINK).setSmallIcon(R.drawable.ic_notify).setContentTitle("The Pool")
                .setContentText(text).setOngoing(true).setContentIntent(openFor(""));
        if (Build.VERSION.SDK_INT < 26) b.setPriority(Notification.PRIORITY_LOW);
        return b.build();
    }

    Notification.Builder builder(String channel) {
        return Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(this, channel) : new Notification.Builder(this);
    }

    /** A wave answer (wave@machine) opens that machine's wave thread; anything else opens the two choices. */
    PendingIntent openFor(String who) {
        int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_IMMUTABLE : 0);
        int at = who.lastIndexOf('@');
        if (who.startsWith("wave") && at > 0) {
            Intent open = new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    .putExtra(MainActivity.MODE, MainActivity.WAVE).putExtra(MainActivity.MACHINE, who.substring(at + 1));
            return PendingIntent.getActivity(this, 1, open, flags);
        }
        return PendingIntent.getActivity(this, 0, new Intent(this, HomeActivity.class), flags);
    }

    NotificationManager manager() { return (NotificationManager) getSystemService(NOTIFICATION_SERVICE); }

    void setStatus(String text, boolean isLinked) {
        status = text;
        linked = isLinked;
        try { manager().notify(LINK_ID, linkNotification(text)); } catch (RuntimeException ignored) {}
        changed();
    }

    // ---- the book: the last entries, kept in a file on the device ----

    static JSONObject note(String text) {
        try {
            return new JSONObject().put("t", "note").put("who", "the Pool").put("to", "").put("text", text)
                    .put("time", new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(new Date()));
        } catch (org.json.JSONException e) { return new JSONObject(); }
    }

    static void add(Context c, JSONObject m) {
        synchronized (book) {
            book.add(m);
            added++;
            while (book.size() > KEEP) book.remove(0);
            File file = new File(c.getFilesDir(), "book.jsonl");
            try (FileOutputStream out = new FileOutputStream(file, true)) {
                out.write((m.toString() + "\n").getBytes(StandardCharsets.UTF_8));
            } catch (Exception ignored) {}
            if (file.length() > 1_000_000) save(file);
        }
        changed();
    }

    static void save(File file) {  // caller holds book
        StringBuilder all = new StringBuilder();
        for (JSONObject m : book) all.append(m.toString()).append('\n');
        try (FileOutputStream out = new FileOutputStream(file, false)) {
            out.write(all.toString().getBytes(StandardCharsets.UTF_8));
        } catch (Exception ignored) {}
    }

    static void loadBook(Context c) {
        synchronized (book) {
            if (loaded) return;
            loaded = true;
            online = prefs(c).getBoolean("online", true);
            statusPending = prefs(c).getBoolean("statusPending", false);
            File file = new File(c.getFilesDir(), "book.jsonl");
            if (!file.exists()) return;
            try (BufferedReader in = new BufferedReader(new InputStreamReader(new FileInputStream(file), StandardCharsets.UTF_8))) {
                for (String line; (line = in.readLine()) != null; ) {
                    try { book.add(new JSONObject(line)); added++; } catch (org.json.JSONException ignored) {}
                    if (book.size() > KEEP) book.remove(0);
                }
            } catch (Exception ignored) {}
        }
    }

    static void changed() {
        Listener l = listener;
        if (l != null) l.changed();
    }

    static void close(Closeable c) {
        try { if (c != null) c.close(); } catch (Exception ignored) {}
    }

    void pause(long ms) {
        try { Thread.sleep(ms); } catch (InterruptedException ignored) {}
    }
}
