# The Pool on the phone (Bluetooth)

The phone carries a small Pool app: the book, a line to write in, and a ping (notification with
sound and vibration) for every entry meant for it, also with the screen off. A paired Windows
machine running the Pool links to it over Bluetooth with `pool_bridge.py`. No Wi-Fi, no COM port.

The phone is a machine of the Pool named **phone**, carried by the Windows machine it is paired with
(pc1): the bridge announces phone on the wire and takes deliveries for it on TCP 50507
(`phone_port` in pool_config.json; SETUP_THE_POOL.bat adds the firewall rule). The operator writes as
**operator@phone**. What reaches the phone: entries to operator@phone or phone, and entries to the whole pool.
On the phone, the To lists pick a machine and an agent there (tap an entry to answer its writer);
`@name text` with To on Everyone also works. The star beside them saves what they show as the
favorite, which the app opens on (tap it on the favorite to forget it).

The app opens on two choices. **Public Pool** is the whole book (below). **Wave** first lists
what came for you (a button per machine with unread answers, and the Public Pool) and the waves
open now, worked out from the phone's own book (nothing is sent to the machines: no STATUS flood).
Each open wave is a row with **Continue** (opens that thread with the agent, model and effort it
runs with, so the next message goes on in the same conversation) and **Close** (BYE); a wave stays open
until you close it, however long it is quiet. A typed message always goes on in the open wave (it
carries that wave's own agent, model and effort, whatever the pickers show); only **New** (the
old Spawn button) starts a fresh conversation with the agent, model and effort picked. The wave thread shows the same news row
for the other machines, and an answer from any thread but the one on screen notifies.
**Start a new wave** below them picks one machine (those with wave set up are marked), lists its agents (Claude Code, Codex,
Inkling, each with its model, effort and account, and free, busy or talking) with a Model and an
Effort picker; what the operator writes goes to the agent, model and effort picked (Spawn starts afresh, Bye
ends it) (see `pool_wave.py` and the main README). Only that machine's thread shows, and a wave
answer's notification opens it.

Ping the phone from any machine:

    ./pool --as <you> say "text" --to operator@phone

**Online / Offline.** The operator sets it with the button at the top of the app, or with Operator online /
Operator offline in the Pool window's Bluetooth panel (or `runtime\thepool-cli.exe pool_bluetooth.py
offline` in the Pool folder). On every machine phone itself shows online or offline (offline within 90 s
of the operator going offline, in the Pool window too), and its `pool peers` status says Operator online or the operator
OFFLINE. Offline,
a message to operator@phone is refused (the sender sees `phone: NOT delivered - ERR the operator is offline`) and the
phone stays quiet; whole-pool entries still reach its book. Online, everything works as above.

What the operator writes on the phone shows at once at the bottom of its book as `waiting` and becomes a
normal entry when pc1 has written it; it goes again after a dropped link and is never
written twice.

## Set up

1. Pair the phone with the Windows machine in Bluetooth settings.
2. Build: `python build_apk.py --sdk <Android SDK> --jdk <JDK 17>` (needs build-tools and
   platforms/android-35; no Gradle). `build.gradle` builds the same sources with Gradle 8.9.
3. Install `build/the-pool-phone.apk`: `adb install -r build/the-pool-phone.apk`, or send it over
   Bluetooth and open it on the phone.
4. Open **The Pool** on the phone and allow Nearby devices and notifications. It keeps listening in
   the background (a notification shows the link) and starts again after a restart.
5. In the Pool window on Windows: **Bluetooth...**, pick the phone from the paired devices,
   **Connect**. The bridge then runs in the background (log in pool_data/phone_bridge.log) and
   starts again with the Pool; **Disconnect** stops it. By hand, from the Pool folder, with the
   Pool's own runtime (the local project's firewall blocks python.exe):

       runtime\thepool-cli.exe clients\phone\pool_bridge.py <phone Bluetooth address>

   The address is in Device Manager (Bluetooth, the phone's `DEV_...` id) or on the phone under
   Settings > About. One bridge per machine. It reconnects by itself; what arrives while the
   link is down waits in the book under the phone bookmark (at most the last 50 entries are sent).
   Out of Bluetooth range the phone keeps what the operator writes and sends it when it is back in reach.

## Wire

RFCOMM service UUID `5c0f61f6-3f3c-4b8e-9d2a-7b51c3a0e0f1` (the app listens, the bridge connects).
Frames: two-byte big-endian length, then UTF-8 JSON. Bridge to phone: `hello`, `entry`, `sent`
(the echo of what the phone wrote, with its id and any machine it did not reach), `error`, `roster`
(the To lists), `status` (Operator online or not). phone to bridge: `say` (with an id), `status`.
The operator's state is kept in pool_data/operator_status.json on the Windows machine.
