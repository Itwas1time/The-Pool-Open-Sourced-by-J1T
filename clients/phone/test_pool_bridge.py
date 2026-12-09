"""The phone bridge's protocol, with a fake phone on a socket pair and a throwaway book (no Bluetooth, no network).

    python clients/phone/test_pool_bridge.py
"""
import ipaddress
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE)]
import pool  # noqa: E402
import pool_bridge  # noqa: E402


class FakePhone:
    def __init__(self, sock):
        self.sock = sock
        self.sock.settimeout(10)
        self.seen = []

    def send(self, obj):
        self.sock.sendall(pool_bridge.frame(obj))

    def next(self):
        size = int.from_bytes(pool_bridge.read_exact(self.sock, 2), "big")
        msg = json.loads(pool_bridge.read_exact(self.sock, size).decode("utf-8"))
        self.seen.append(msg)
        return msg

    def expect(self, kind, test=lambda m: True):
        while True:
            m = self.next()
            if m.get("t") == kind and test(m):
                return m

    def quiet_for(self, seconds, kind):
        """Nothing of this kind arrives for a while (other frames are allowed)."""
        self.sock.settimeout(seconds)
        try:
            while True:
                m = self.next()
                if m.get("t") == kind:
                    return m
        except (socket.timeout, TimeoutError):
            return None
        finally:
            self.sock.settimeout(10)


def write_entry(who, machine, to, text):
    pool.receive({"from": machine, "who": who, "to": to, "text": text,
                  "sent_at": datetime.now().isoformat(timespec="seconds")})


def book_count(text):
    return pool.BOOK.read_text(encoding="utf-8").count(text) if pool.BOOK.exists() else 0


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pool.KEY, pool.NAMES, pool.NAME = b"test key", {}, "pc1"  # no pool_config.json read or written
        pool.notify_here = lambda to, message: None                     # no notify hooks run
        pool.DATA = Path(self.tmp.name)
        pool.BOOK = pool.DATA / "pool.txt"
        pool.peers.clear()
        pool.wired = [ipaddress.IPv4Interface("127.0.0.1/8")]
        pool.BOOK.touch()  # a live Pool has its book (test_no_book_yet takes it away)
        pool.new_entries(pool_bridge.READER, first_time="skip")  # the bridge's bookmark exists before it reads
        self.bridge = pool_bridge.Bridge(pool, "00:11:22:33:44:55")
        self.bridge.refresh_wire = lambda: None
        self.bridge.announce = lambda: None  # nothing goes on the wire
        here, there = socket.socketpair()
        self.phone = FakePhone(there)
        self.serving = threading.Thread(target=self.bridge.serve, args=(here,), daemon=True)
        self.serving.start()
        self.assertEqual(self.phone.expect("hello")["me"], "operator@phone")
        self.phone.expect("roster")
        self.assertTrue(self.phone.expect("status")["online"])

    def tearDown(self):
        self.bridge.stop_path.touch()
        self.serving.join(timeout=10)
        self.phone.sock.close()
        self.tmp.cleanup()

    def test_message_written_once_and_answered_with_its_id(self):
        self.phone.send({"t": "say", "id": "m1", "text": "hello from the phone", "to": ""})
        answer = self.phone.expect("sent")
        self.assertEqual((answer["id"], answer["who"], answer["to"]), ("m1", "operator@phone", ""))
        self.phone.send({"t": "say", "id": "m1", "text": "hello from the phone", "to": ""})  # resent after a dropped link
        self.assertEqual(self.phone.expect("sent")["id"], "m1")
        self.assertEqual(book_count("hello from the phone"), 1)
        self.assertIn("] operator@phone\n", pool.BOOK.read_text(encoding="utf-8"))

    def test_to_list_and_at_name_address(self):
        self.phone.send({"t": "say", "id": "m2", "text": "to one", "to": "tester@pc1"})
        self.assertEqual(self.phone.expect("sent")["to"], "tester@pc1")
        self.phone.send({"t": "say", "id": "m3", "text": "@claude-2 by name"})
        answer = self.phone.expect("sent")
        self.assertEqual((answer["to"], answer["text"]), ("claude-2@pc1", "by name"))
        self.phone.send({"t": "say", "id": "m4", "text": "@claude-2"})  # nothing left to send: answered, not kept
        self.assertEqual(self.phone.expect("error")["id"], "m4")

    def test_what_reaches_the_phone(self):
        write_entry("tester", "pc1", "operator@phone", "for operator")
        write_entry("claude-2", "pc1", "claude@pc1", "not for operator")
        write_entry("hermes", "pc3", "", "for everyone")
        first = self.phone.expect("entry")
        second = self.phone.expect("entry")
        self.assertEqual([first["text"], second["text"]], ["for operator", "for everyone"])
        self.assertEqual(first["who"], "tester@pc1")
        self.assertIsNone(self.phone.quiet_for(3, "entry"))

    def test_offline_from_the_phone(self):
        self.phone.send({"t": "status", "online": False})
        self.assertFalse(self.phone.expect("status")["online"])
        self.assertFalse(json.loads((pool.DATA / "operator_status.json").read_text())["online"])
        write_entry("tester", "pc1", "operator@phone", "while away")
        write_entry("hermes", "pc3", "", "pool while away")
        self.assertEqual(self.phone.expect("entry")["text"], "pool while away")  # quiet on the phone, still in its book
        self.assertIsNone(self.phone.quiet_for(3, "entry"))

    def test_window_sets_operator_and_the_phone_learns(self):
        (pool.DATA / "operator_status.json").write_text(json.dumps({"online": False, "since": "12:00", "by": "window"}))
        self.assertFalse(self.phone.expect("status")["online"])
        (pool.DATA / "operator_status.json").write_text(json.dumps({"online": True, "since": "12:01", "by": "window"}))
        self.assertTrue(self.phone.expect("status")["online"])

    def test_offline_goes_quiet_on_the_wire(self):
        said = []
        self.bridge.announce = lambda: said.append(self.bridge.operator()["online"])
        tick = self.bridge.announce_tick
        tick(1000), tick(1001), tick(1031)
        self.assertEqual(said, [True, True])                  # at once, then every 30 s
        self.bridge.set_operator(False, "test")
        tick(1032), tick(1100), tick(5000)
        self.assertEqual(said, [True, True, False])           # says offline once, then quiet
        self.bridge.set_operator(True, "test")
        tick(5001)
        self.assertEqual(said, [True, True, False, True])     # back at once

    def test_no_book_yet(self):
        pool.BOOK.unlink()
        time.sleep(pool_bridge.POLL + 1)  # a poll with no book: the link stays up
        (pool.DATA / "operator_status.json").write_text(json.dumps({"online": False}))
        self.assertFalse(self.phone.expect("status")["online"])

    def test_deliveries_on_the_phone_port(self):
        def deliver(body):
            here, there = socket.socketpair()
            with here, there:
                taker = threading.Thread(target=self.bridge.take, args=(here, "127.0.0.1"))
                taker.start()
                there.sendall(pool.pack(dict(body, sent_at=datetime.now().isoformat(timespec="seconds"))))
                there.settimeout(10)
                reply = there.makefile("rb").readline().decode().strip()
                taker.join(timeout=10)
                return reply

        self.assertEqual(deliver({"from": "pc3", "who": "hermes", "to": "operator@phone", "text": "remote ping"}), "OK")
        self.assertEqual(deliver({"from": "pc3", "who": "hermes", "to": "", "text": "remote pool copy"}), "OK")
        self.assertEqual(deliver({"from": "pc1", "who": "tester", "to": "operator@phone", "text": "local copy"}), "OK")
        self.assertEqual(book_count("remote ping"), 1)
        self.assertEqual(book_count("remote pool copy"), 0)  # this machine's own Pool has that one
        self.assertEqual(book_count("local copy"), 0)        # its writer already put it in the book
        self.bridge.set_operator(False, "test")
        reply = deliver({"from": "pc3", "who": "hermes", "to": "operator@phone", "text": "refused ping"})
        self.assertTrue(reply.startswith("ERR the operator is offline"), reply)
        self.assertEqual(book_count("refused ping"), 0)

    def test_a_delivery_from_off_the_wire_is_dropped(self):
        here, there = socket.socketpair()  # this end on the wire (127.0.0.1/8 here), the sender not
        with here, there:
            there.sendall(pool.pack({"from": "pc3", "who": "hermes", "to": "operator@phone", "text": "off the wire",
                                     "sent_at": datetime.now().isoformat(timespec="seconds")}))
            taker = threading.Thread(target=self.bridge.take, args=(here, "198.51.100.7"))
            taker.start()
            there.settimeout(10)
            try:
                reply = there.makefile("rb").readline()
            except ConnectionResetError:  # Windows resets a connection closed with its data unread
                reply = b""
            self.assertEqual(reply, b"")  # closed unanswered
            taker.join(timeout=10)
        self.assertEqual(book_count("off the wire"), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
