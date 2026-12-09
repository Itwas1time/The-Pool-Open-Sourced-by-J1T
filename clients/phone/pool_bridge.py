"""The Pool <-> the phone over Bluetooth.

Run it with the Pool's own runtime (the local project's firewall blocks python.exe on purpose):

    runtime\\thepool-cli.exe clients\\phone\\pool_bridge.py 00:11:22:33:44:55

The phone is a machine of the Pool, named phone, carried by this machine: the bridge announces phone on the
wire like any Pool node (pointing at this machine's address and the phone port), takes in what other
machines send to operator@phone or phone on that port and writes it into this machine's book, and writes what the operator
sends from the phone as operator@phone, delivered like any Pool message. Copies of whole-pool messages that come
in on the phone port are dropped (this machine's own Pool already has them), so nothing is written twice.

It connects to the Pool app on the paired phone (an RFCOMM service found by its UUID, no COM port) and
forwards the book entries meant for the phone (to operator@phone, to phone, or to the whole pool). The phone picks the
addressee from its To lists, or writes "@name text" (name@this machine, agent@machine, or a machine);
plain text goes to the whole pool. When the link drops it reconnects by itself; entries that arrive
meanwhile wait in the book under the phone bookmark.

Frames both ways: two-byte big-endian length, then UTF-8 JSON.
  bridge -> phone: {"t": "hello"|"entry"|"sent"|"error"|"roster"|"status", ...}
  phone -> bridge: {"t": "say", "id": "...", "text": "...", "to": "agent@machine" | "machine" | "" | absent (@name)}
                {"t": "status", "online": true|false}   (Operator online/offline; also set in the Pool window)
The roster (machines the Pool knows, and the agents seen on each in the last days) fills the phone's To lists.
"""
import argparse
import ctypes
import json
import os
import socket
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

SERVICE = uuid.UUID("5c0f61f6-3f3c-4b8e-9d2a-7b51c3a0e0f1")  # the same UUID is in PoolService.java
WHO, DEVICE = "operator", "phone"  # the phone writes as operator@phone
READER = "phone"       # the book bookmark (pool_data/read/phone)
PHONE_PORT = 50507     # TCP port where other machines deliver to phone (pool_config.json "phone_port"; firewall: setup)
ANNOUNCE_EVERY = 30
MAX_TAKES = 8       # deliveries read at once on the phone port (pool.py bounds its own port the same way)
TAKE_SLOTS = threading.BoundedSemaphore(MAX_TAKES)
POLL = 2.0         # seconds between book reads while linked (a file read in this process, no process start)
BACKLOG = 50        # at most this many waiting entries are sent at link-up
MAX_TEXT = 8000     # characters of one entry sent to the phone
ROSTER_DAYS = 3     # agents seen in the book this recently are offered in the phone's To list
ROSTER_TAIL = 4_000_000  # bytes of the book read once at start to seed the roster


class SockaddrBth(ctypes.Structure):  # ws2bth.h SOCKADDR_BTH, packed to 1
    _pack_ = 1
    _fields_ = [("family", ctypes.c_ushort), ("address", ctypes.c_ulonglong),
                ("service", ctypes.c_ubyte * 16), ("port", ctypes.c_ulong)]


def connect(device):
    """An RFCOMM socket to the phone's Pool service. Windows looks the channel up by the service UUID."""
    ws2 = ctypes.WinDLL("ws2_32")
    ws2.connect.argtypes = [ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int]
    sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
    target = SockaddrBth(socket.AF_BLUETOOTH, int(device.replace(":", ""), 16),
                         (ctypes.c_ubyte * 16)(*SERVICE.bytes_le), 0)
    if ws2.connect(sock.fileno(), ctypes.byref(target), ctypes.sizeof(target)) != 0:
        error = ws2.WSAGetLastError()
        sock.close()
        raise OSError(error, {10049: "the Pool app is not listening on the phone",
                              10060: "the phone did not answer (off or out of range)"}.get(error, "Bluetooth connect failed"))
    return sock


def frame(obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return len(data).to_bytes(2, "big") + data


def read_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise EOFError("the phone closed the link")
        data.extend(chunk)
    return bytes(data)


def parse(entry):
    """'[time] who@machine -> to' + body lines indented two spaces -> a dict for the phone."""
    head, _, body = entry.partition("\n")
    stamp, _, rest = head.partition("] ")
    who, _, to = rest.partition(" -> ")
    text = "\n".join(line[2:] if line.startswith("  ") else line for line in body.rstrip("\n").split("\n"))
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "\n... (cut here; the whole entry is in the book)"
    return {"t": "entry", "time": stamp.lstrip("["), "who": who.strip(), "to": to.strip(), "text": text}


class Bridge:
    def __init__(self, pool, device):
        self.pool, self.device = pool, device
        self.me = f"{WHO}@{DEVICE}"
        self.legacy = pool.addr("phone", pool.NAME)  # the phone's first address (phone@pc1), still delivered
        self.linked, self.since, self.note, self.stopping = False, "", "starting", False
        self.state_path = pool.DATA / "phone_bridge.json"  # read by the Pool window (pool_bluetooth.py)
        self.stop_path = pool.DATA / "phone_bridge.stop"   # written by it to stop this bridge
        self.wired_at = 0.0
        self.pending = []           # entries read from the book, not yet written to the phone
        self.send_lock = threading.Lock()
        self.agents = {}            # machine -> {agent role: newest time seen}
        self.roster_sent, self.roster_at = None, 0.0
        self.recent = {}            # message id from the phone -> its "sent" answer (a resend is answered, not written)
        self.status_path = pool.DATA / "operator_status.json"  # Operator online/offline, set on the phone or in the Pool window
        self.status_seen = None
        self.announced, self.announced_at = None, 0.0  # The operator's state last said on the wire, and when
        self.seed_roster()

    def log(self, line):
        if sys.stdout and sys.stdout.isatty():  # run by hand; in the background pool_data/log.txt (rotated) has it
            print(f"{time.strftime('%H:%M:%S')}  {line}", flush=True)
        self.pool.log(f"phone bridge: {line}")

    def save_state(self):
        state = {"pid": os.getpid(), "device": self.device, "me": self.me, "linked": self.linked,
                 "since": self.since, "note": self.note}
        tmp = self.state_path.with_suffix(".part")
        try:
            tmp.write_text(json.dumps(state), encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def operator(self):
        """The operator's state for the phone and the wire: online unless set offline."""
        try:
            state = json.loads(self.status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        return {"t": "status", "online": state.get("online", True) is not False,
                "since": str(state.get("since", "")), "by": str(state.get("by", ""))}

    def set_operator(self, online, by):
        state = {"online": bool(online), "since": time.strftime("%H:%M"), "by": by}
        tmp = self.status_path.with_suffix(".part")
        try:
            tmp.write_text(json.dumps(state), encoding="utf-8")
            os.replace(tmp, self.status_path)
        except OSError as exc:
            self.log(f"could not save the operator's state: {exc}")
            return
        self.log(f"The operator is {'online' if online else 'offline'} (set {by})")  # announce_loop tells the wire

    def send_status(self, sock, force=False):
        state = self.operator()
        if force or state != self.status_seen:
            self.send(sock, state)
            self.status_seen = state

    def stop_requested(self):
        """The Pool window's Disconnect (pool_data/phone_bridge.stop): taken once, then the bridge winds down."""
        if not self.stopping and self.stop_path.exists():
            try:
                self.stop_path.unlink()
            except OSError:
                pass
            self.stopping = True
        return self.stopping

    def meant_for_phone(self, entry):
        head = entry.split("\n", 1)[0]
        to = head.split(" -> ", 1)[1].strip() if " -> " in head else ""
        if self.pool.author(entry) == self.me:
            return False
        if to in (self.me, DEVICE, self.legacy):
            return self.operator()["online"]  # offline: refused to the sender (take), so not carried to the phone either
        return to == ""

    def seen(self, entry):
        """Remember who wrote and who was written to, for the phone's To lists."""
        head = entry.split("\n", 1)[0]
        if not head.startswith("[") or "] " not in head:
            return
        stamp, _, rest = head[1:].partition("] ")
        who, _, to = rest.partition(" -> ")
        for address in (who.strip(), to.strip()):
            role, at, machine = address.partition("@")
            role = role.split("#")[0]
            if at and role and machine and machine != DEVICE and address != self.legacy:
                known = self.agents.setdefault(machine, {})
                known[role] = max(stamp, known.get(role, ""))

    def seed_roster(self):
        try:
            with open(self.pool.BOOK, "rb") as f:
                f.seek(max(0, f.seek(0, 2) - ROSTER_TAIL))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            return
        for entry in self.pool.split_entries(text)[1:]:  # the first may be cut
            self.seen(entry)

    def roster(self):
        self.pool.load_peers()
        with self.pool.lock:
            known = {n: self.pool.is_online(i) for n, i in self.pool.peers.items() if n != DEVICE}
        known[self.pool.NAME] = True
        cutoff = (datetime.now() - timedelta(days=ROSTER_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        agents = {}
        for machine in known:
            recent = sorted(((t, r) for r, t in self.agents.get(machine, {}).items() if t >= cutoff), reverse=True)
            agents[machine] = [r for _, r in recent[:20]]
        machines = sorted(known, key=lambda m: (m != self.pool.NAME, not known[m], m))
        return {"t": "roster", "machines": [{"name": m, "online": known[m]} for m in machines], "agents": agents}

    def send_roster(self, sock, force=False):
        if not force and time.time() - self.roster_at < 60:
            return
        self.roster_at = time.time()
        roster = self.roster()
        if force or roster != self.roster_sent:
            self.send(sock, roster)
            self.roster_sent = roster

    def read_book(self):
        try:
            text = self.pool.new_entries(READER, first_time="skip")
        except FileNotFoundError:  # a new Pool has no book until its first entry
            return
        entries = self.pool.split_entries(text)
        for entry in entries:
            self.seen(entry)
        fresh = [parse(e) for e in entries if self.meant_for_phone(e)]
        self.pending.extend(fresh)
        if len(self.pending) > BACKLOG:
            dropped = len(self.pending) - BACKLOG
            self.pending = self.pending[dropped:]
            self.pending.insert(0, {"t": "error", "text": f"{dropped} older entries for the phone are only in the book."})

    def send(self, sock, obj):
        with self.send_lock:
            sock.sendall(frame(obj))

    def address(self, name):
        """'@name' from the phone: agent@machine as given, a known machine, 'all'/'pool', or an agent here."""
        name = name.strip().lower()
        if name in ("all", "pool", "everyone"):
            return ""
        if "@" in name:
            return name
        self.pool.load_peers()
        machines = set(self.pool.peers) | {self.pool.NAME}
        if name in machines or self.pool.canonical(name) in machines:
            return self.pool.canonical(name)
        return f"{name}@{self.pool.NAME}"

    def say(self, sock, text, to=None, mid=""):
        """mid: the phone's id for the message. The phone keeps a message until its id comes back, and sends it
        again after a dropped link: an id already written is answered again, never written twice."""
        if mid and mid in self.recent:
            self.send(sock, self.recent[mid])
            return
        text = text.strip()
        if to is None and text.startswith("@"):
            name, _, text = text[1:].partition(" ")
            to, text = self.address(name), text.strip()
        to = (to or "").strip().lower()
        if not text:
            self.send(sock, {"t": "error", "text": "Nothing to send.", "id": mid})
            return
        to_shown, results = self.write(text, to)
        problems = [f"{m or 'pool'}: {d}" for m, ok, d in results if not ok]
        self.log(f"from the phone -> {to_shown or 'the pool'}: {text[:80]!r} {'; '.join(problems)}")
        answer = {"t": "sent", "time": time.strftime("%Y-%m-%d %H:%M:%S"), "who": self.me,
                  "to": to_shown, "text": text, "problems": problems, "id": mid}
        if mid:
            self.recent[mid] = answer
            while len(self.recent) > 200:
                self.recent.pop(next(iter(self.recent)))
        self.send(sock, answer)

    # ---- phone on the wire: written as operator@phone, announced, and reached on the phone port ----

    def refresh_wire(self):
        """The running Pool's wired ports and machines (pool.py's own view), at most every 10 minutes."""
        if time.time() - self.wired_at > 600 or not self.pool.wired:
            self.pool.prepare_to_write()
            self.wired_at = time.time()
        else:
            self.pool.load_peers()

    def write(self, text, to):
        """pool.say() as operator@phone: into this machine's book, then to every online machine or the one addressed."""
        pool = self.pool
        self.refresh_wire()
        to = pool.mention(to)
        target = to.rpartition("@")[2]
        body = {"kind": "chat", "from": DEVICE, "who": WHO, "to": to, "text": text,
                "sent_at": datetime.now().isoformat(timespec="seconds")}
        data = pool.pack(body)
        pool.receive(dict(body))
        with pool.lock:
            if not target:
                targets = [(n, dict(i)) for n, i in sorted(pool.peers.items()) if pool.is_online(i) and n != DEVICE]
            elif target in (pool.NAME, DEVICE):
                targets = []
            elif target in pool.peers:
                targets = [(target, dict(pool.peers[target]))]
            else:
                return to, [(target, False, "unknown machine (not seen on the wire yet)")]
        return to, [pool.deliver(name, info, data) for name, info in targets]

    def announce(self):
        """phone's hello on the wire; its status is the phone line of 'pool peers' on every machine."""
        try:
            self.refresh_wire()
            operator = self.operator()
            status = ("Operator online" if operator["online"] else f"Operator OFFLINE since {operator['since']}: do not ping him "
                      "here, operator@phone is refused") + f" | phone over Bluetooth via {self.pool.NAME}: " + (
                "linked" if self.linked else "not linked, messages wait in the book")
            data = self.pool.pack({"kind": "hello", "from": DEVICE, "port": PHONE_PORT, "ram": None, "status": status})
            for w in list(self.pool.wired):
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((str(w.ip), 0))
                    s.sendto(data, (str(w.network.broadcast_address), self.pool.UDP_PORT))
        except Exception as exc:
            self.log(f"announce failed: {exc}")

    def announce_tick(self, now):
        """phone is announced within 2 s of the operator going online or offline, then every 30 s while he is online. Offline,
        it says so once and goes quiet: every machine (and the Pool window) shows phone offline within 90 s."""
        operator = self.operator()
        if operator != self.announced or (operator["online"] and now - self.announced_at >= ANNOUNCE_EVERY):
            self.announce()
            self.announced, self.announced_at = operator, now

    def announce_loop(self):
        while True:
            self.announce_tick(time.time())
            time.sleep(2)

    def on_wire(self, conn, ip):
        """Both ends on one connected wired subnet, as pool.py checks its own port (an older pool.py without
        wired_connection: the local end on a wired port)."""
        local = conn.getsockname()[0]
        check = getattr(self.pool, "wired_connection", None)
        return check(local, ip) if check else local in {str(w.ip) for w in list(self.pool.wired)}

    def listen_loop(self, server):
        while True:
            conn, (ip, _) = server.accept()
            if not self.on_wire(conn, ip) or not TAKE_SLOTS.acquire(blocking=False):
                conn.close()  # off the wire, or MAX_TAKES deliveries already being read
                continue
            try:
                threading.Thread(target=self.bounded_take, args=(conn, ip), daemon=True).start()
            except Exception:
                TAKE_SLOTS.release()
                conn.close()
                raise

    def bounded_take(self, conn, ip):
        try:
            self.take(conn, ip)
        finally:
            TAKE_SLOTS.release()

    def take(self, conn, ip):
        """A delivery to phone (pool.py's handle(), but only what is addressed to phone goes into the book)."""
        pool = self.pool
        with conn, conn.makefile("rb") as f:
            try:
                if not self.on_wire(conn, ip):
                    return
                conn.settimeout(30)
                line = f.readline(pool.MAX_MESSAGE + 1)
                msg = pool.unpack(line) if line.endswith(b"\n") else None
                if msg is None:
                    conn.sendall(b"ERR rejected: wrong pool key or too big\n")
                    return
                to = str(msg.get("to") or "").lower()
                sender = pool.canonical(msg.get("from", ""))
                if to == DEVICE or to.endswith("@" + DEVICE):
                    if not self.operator()["online"]:  # the sender sees "NOT delivered - ..." and knows
                        conn.sendall(b"ERR the operator is offline: he is not at the phone now, reach him another way\n")
                        return
                    if sender != pool.NAME:
                        pool.receive(msg)  # this machine's own writers already have it in the book
                conn.sendall(b"OK\n")
            except Exception as exc:
                self.log(f"error taking a delivery from {ip}: {exc}")
                try:
                    conn.sendall(f"ERR {exc}\n".encode())
                except OSError:
                    pass

    def receive(self, sock, stopped):
        try:
            while not stopped.is_set():
                size = int.from_bytes(read_exact(sock, 2), "big")
                msg = json.loads(read_exact(sock, size).decode("utf-8"))
                if msg.get("t") == "say":
                    to = msg.get("to")
                    self.say(sock, str(msg.get("text") or ""), None if to is None else str(to), str(msg.get("id") or ""))
                elif msg.get("t") == "status":
                    self.set_operator(msg.get("online", True) is not False, "on the phone")
                    self.send_status(sock, force=True)
        except (OSError, EOFError, ValueError) as exc:
            if not stopped.is_set():
                self.log(f"link ended: {exc}")
        finally:
            stopped.set()

    def serve(self, sock):
        stopped = threading.Event()
        self.send(sock, {"t": "hello", "machine": self.pool.NAME, "me": self.me})
        self.send_roster(sock, force=True)
        self.send_status(sock, force=True)
        reader = threading.Thread(target=self.receive, args=(sock, stopped), daemon=True)
        reader.start()
        try:
            while not stopped.is_set():
                self.read_book()
                while self.pending and not stopped.is_set():
                    self.send(sock, self.pending[0])
                    self.pending.pop(0)
                self.send_roster(sock)
                self.send_status(sock)  # set in the Pool window: the phone learns it within a poll
                if self.stop_requested():
                    break
                stopped.wait(POLL)
        except OSError as exc:
            self.log(f"link ended while sending: {exc}")
        finally:
            stopped.set()
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
            reader.join(timeout=5)

    def pause(self, seconds):
        end = time.time() + seconds
        while time.time() < end and not self.stop_requested():
            time.sleep(0.5)

    def run(self):
        wait, last_error = 5, None
        self.save_state()
        while not self.stop_requested():
            try:
                sock = connect(self.device)
            except OSError as exc:
                if str(exc) != last_error:
                    self.log(f"not linked: {exc}; trying again")
                    last_error = str(exc)
                    self.note = exc.strerror or str(exc)
                    self.save_state()
                self.pause(wait)
                wait = min(wait * 2, 60)  # an unanswered page holds the radio ~5 s: keep headphones smooth
                continue
            self.log(f"linked to the phone {self.device} as {self.me}")
            wait, last_error = 5, None
            self.linked, self.since, self.note = True, time.strftime("%H:%M"), ""
            self.save_state()
            try:
                self.serve(sock)
            finally:
                self.linked, self.note = False, "the link ended; waiting for the device"
                self.save_state()
            self.pause(2)
        self.log("stopped (Disconnect in the Pool window)")


def single_instance():
    """One bridge per machine: two would race for phone's bookmark."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, "Local\\ThePoolPhoneBridge")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        sys.exit("A phone bridge is already running on this machine.")
    return handle


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("device", help="the phone's Bluetooth address, e.g. 00:11:22:33:44:55")
    parser.add_argument("--pool", type=Path, default=Path(__file__).resolve().parents[2],
                        help="the Pool folder (pool.py, pool_config.json, pool_data); default: this checkout")
    args = parser.parse_args()
    if not (args.pool / "pool.py").is_file():
        parser.error(f"no pool.py in {args.pool}")
    mutex = single_instance()
    sys.path.insert(0, str(args.pool.resolve()))
    import pool  # the Pool's own code: same book, bookmarks, addressing and sending as pool.bat
    pool.load_config()
    pool.DATA.mkdir(parents=True, exist_ok=True)
    global PHONE_PORT
    config = pool.config_path() if hasattr(pool, "config_path") else pool.CONFIG  # pool_config.local.json first
    PHONE_PORT = int(json.loads(config.read_text(encoding="utf-8")).get("phone_port", PHONE_PORT))
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("0.0.0.0", PHONE_PORT))
    server.listen(16)
    bridge = Bridge(pool, args.device)
    bridge.refresh_wire()
    threading.Thread(target=bridge.listen_loop, args=(server,), daemon=True).start()
    threading.Thread(target=bridge.announce_loop, daemon=True).start()
    bridge.log(f"phone bridge for {bridge.me}, phone port {PHONE_PORT}, book {pool.BOOK}")
    try:
        bridge.run()
    except KeyboardInterrupt:
        pass
    finally:
        bridge.linked, bridge.note = False, "stopped"
        bridge.save_state()
        server.close()
        del mutex


if __name__ == "__main__":
    main()
