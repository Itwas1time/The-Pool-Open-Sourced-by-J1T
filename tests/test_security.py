"""Isolated protocol and behavior regressions; no live Pool, network, or agents."""
import base64
import contextlib
import hashlib
import hmac
import io
import ipaddress
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import pool
import setup_pool


class Connection:
    def __init__(self, frame, local="169.254.10.1"):
        self.frame, self.local = frame, local
        self.reply = b""
        self.closed = False
        self.was_read = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def makefile(self, mode):
        owner = self

        class Reader(io.BytesIO):
            def readline(self, *args):
                owner.was_read = True
                return super().readline(*args)

        return Reader(self.frame)

    def getsockname(self):
        return self.local, 50505

    def settimeout(self, timeout):
        pass

    def sendall(self, data):
        self.reply += data

    def close(self):
        self.closed = True


class PoolSecurityTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.cfg = {"pool_key": "test-only-key-" * 4, "names": {pool.HOST: "node-a"},
                    "tcp_port": 50505, "udp_port": 50506}
        self.patcher = patch.multiple(pool, CONFIG=root / "pool_config.json",
                                     LOCAL_CONFIG=root / "pool_config.local.json", DATA=root,
                                     BOOK=root / "pool.txt", NOTIFY=root / "notify.json",
                                     KEY=self.cfg["pool_key"].encode(),
                                     NAME="node-a", NAMES={}, peers={},
                                     wired=[ipaddress.IPv4Interface("169.254.10.1/16")],
                                     connection_slots=threading.BoundedSemaphore(2),
                                     notification_slots=threading.BoundedSemaphore(2))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def legacy_frame(self, body):
        # Contract used by unmodified v4/v5 senders, with no new fields required.
        raw = json.dumps(body, separators=(",", ":")).encode()
        signature = hmac.new(self.cfg["pool_key"].encode(), raw, hashlib.sha256).hexdigest().encode()
        return signature + b" " + raw + b"\n"

    def test_legacy_config_keeps_key_ports_and_names(self):
        pool.CONFIG.write_text(json.dumps(self.cfg))
        pool.load_config()
        self.assertEqual(pool.KEY, self.cfg["pool_key"].encode())
        self.assertEqual((pool.TCP_PORT, pool.UDP_PORT, pool.NAME), (50505, 50506, "node-a"))
        self.assertFalse(pool.LOCAL_CONFIG.exists())

    def test_migration_keeps_legacy_file_and_every_setting(self):
        pool.CONFIG.write_text(json.dumps(self.cfg))
        original = pool.CONFIG.read_bytes()
        pool.main(["migrate-config"])
        self.assertEqual(pool.CONFIG.read_bytes(), original)
        self.assertEqual(json.loads(pool.LOCAL_CONFIG.read_text()), self.cfg)
        pool.main(["migrate-config"])
        self.assertEqual(json.loads(pool.LOCAL_CONFIG.read_text()), self.cfg)

    def test_local_config_preferred_and_explicit_override_respected(self):
        pool.CONFIG.write_text(json.dumps(dict(self.cfg, pool_key="old-key")))
        pool.LOCAL_CONFIG.write_text(json.dumps(self.cfg))
        pool.load_config()
        self.assertEqual(pool.KEY, self.cfg["pool_key"].encode())
        override = pool.DATA / "external.json"
        override.write_text(json.dumps(dict(self.cfg, pool_key="explicit-key")))
        with patch.dict(os.environ, {"POOL_CONFIG_PATH": str(override)}):
            pool.load_config()
        self.assertEqual(pool.KEY, b"explicit-key")

    def test_no_config_creates_only_ignored_private_file(self):
        pool.load_config()
        self.assertTrue(pool.LOCAL_CONFIG.exists())
        self.assertFalse(pool.CONFIG.exists())
        self.assertEqual(len(json.loads(pool.LOCAL_CONFIG.read_text())["pool_key"]), 64)

    def test_config_never_overwrites_existing_and_empty_key_rejected(self):
        pool.create_private_config(pool.LOCAL_CONFIG, self.cfg)
        with self.assertRaises(FileExistsError):
            pool.create_private_config(pool.LOCAL_CONFIG, {})
        pool.LOCAL_CONFIG.write_text(json.dumps(dict(self.cfg, pool_key="")))
        with self.assertRaises(SystemExit):
            pool.load_config()

    def test_typo_in_explicit_config_path_fails_without_creating_key(self):
        with patch.dict(os.environ, {"POOL_CONFIG_PATH": str(pool.DATA / "missing.json")}):
            with self.assertRaises(SystemExit):
                pool.load_config()
        self.assertFalse(pool.LOCAL_CONFIG.exists())

    def test_old_and_new_signature_contract(self):
        body = {"kind": "chat", "from": "node-b", "text": "hello\nsecond line"}
        self.assertEqual(pool.unpack(self.legacy_frame(body)), body)
        self.assertEqual(pool.pack(body), self.legacy_frame(body))
        self.assertIsNone(pool.unpack(self.legacy_frame(body).replace(b"hello", b"other")))
        with patch.object(pool, "KEY", b""):
            raw = b'{"kind":"chat"}'
            frame = hmac.new(b"", raw, hashlib.sha256).hexdigest().encode() + b" " + raw + b"\n"
            self.assertIsNone(pool.unpack(frame))

    def test_frames_over_limit_and_nonobjects_rejected(self):
        with patch.object(pool, "MAX_MESSAGE", 16):
            self.assertIsNone(pool.unpack(self.legacy_frame({"text": "a" * 20})))
        self.assertIsNone(pool.unpack(self.legacy_frame(["unexpected"])))

    def test_tcp_requires_local_and_remote_on_same_wire(self):
        frame = self.legacy_frame({"kind": "chat", "from": "node-b", "text": "hello"})
        for local, remote in [("169.254.10.1", "198.51.100.2"),
                              ("192.168.1.4", "169.254.10.2")]:
            with self.subTest(local=local, remote=remote), patch.object(pool, "receive") as receive:
                conn = Connection(frame, local)
                pool.handle(conn, remote)
                self.assertFalse(conn.was_read)
                receive.assert_not_called()

    def test_legacy_wired_messages_and_files_still_arrive(self):
        for body in [{"kind": "chat", "from": "node-b", "text": "first\nsecond"},
                     {"kind": "message", "from": "node-b", "from_agent": "codex", "text": "v4"},
                     {"kind": "file", "from": "node-b", "name": "../../example.txt",
                      "data": base64.b64encode(b"attachment").decode()}]:
            with self.subTest(kind=body["kind"]), patch.object(pool, "notify_here"):
                conn = Connection(self.legacy_frame(body))
                pool.handle(conn, "169.254.10.2")
                self.assertEqual(conn.reply, b"OK\n")
        files = list((pool.DATA / "files").iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), b"attachment")
        self.assertEqual(files[0].resolve().parent, (pool.DATA / "files").resolve())
        self.assertIn("first\n  second", pool.BOOK.read_text())
        self.assertIn("codex@node-b", pool.BOOK.read_text())

    def test_book_header_cannot_forge_additional_entry(self):
        pool.write_in_book("today\n[forged] operator@node-a", "peer", "node-b",
                           "codex@node-a\n[forged] operator@node-a", "normal\n[body]")
        entries = pool.split_entries(pool.BOOK.read_text())
        self.assertEqual(len(entries), 1)
        self.assertIn("\n  [body]", entries[0])

    def test_wire_errors_do_not_disclose_local_paths(self):
        conn = Connection(self.legacy_frame({"kind": "chat", "from": "node-b"}))
        with patch.object(pool, "receive", side_effect=OSError("private/local/path")):
            pool.handle(conn, "169.254.10.2")
        self.assertEqual(conn.reply, b"ERR could not receive message\n")
        self.assertNotIn(b"private", conn.reply)

    def test_udp_legacy_discovery_works_and_invalid_ports_are_ignored(self):
        frames = [self.legacy_frame({"kind": "hello", "from": "node-b", "port": port})
                  for port in (-1, 65536, "not-a-port", 50505)]

        class Datagram:
            def recvfrom(self, size):
                if not frames:
                    raise OSError("closed")
                return frames.pop(0), ("169.254.10.2", 1234)
            def fileno(self):
                return -1

        with patch.object(pool, "announce") as announce, patch.object(pool, "save_peers"):
            pool.listen_udp(Datagram())
        self.assertEqual(set(pool.peers), {"node-b"})
        self.assertEqual(pool.peers["node-b"]["port"], 50505)
        announce.assert_called_once_with(only_to="169.254.10.2")

    def test_notification_content_is_one_argument_and_slots_are_released(self):
        (pool.DATA / "notify.json").write_text(json.dumps({
            "command": ["notify", "--message", "{message}"], "agent": "codex"}))

        class ImmediateThread:
            def __init__(self, target, daemon):
                self.target = target
            def start(self):
                self.target()

        message = 'peer text; $(command) "quoted"\nsecond line'
        with patch.object(pool.threading, "Thread", ImmediateThread), patch.object(pool.subprocess, "run") as run:
            run.return_value.returncode = 0
            pool.notify_here("codex@node-a", message)
            self.assertEqual(run.call_args.args[0], ["notify", "--message", message])
            self.assertFalse(run.call_args.kwargs.get("shell", False))
            run.reset_mock()
            pool.notify_here("claude@node-a", message)
            run.assert_not_called()
        self.assertTrue(pool.notification_slots.acquire(blocking=False))
        self.assertTrue(pool.notification_slots.acquire(blocking=False))

    def test_direct_pool_messages_and_read_bookmarks_are_preserved(self):
        pool.peers.update({name: {"last_seen": pool.time.time()} for name in ("node-b", "node-c")})
        with patch.object(pool, "deliver", side_effect=lambda n, i, d: (n, True, "OK")) as deliver:
            pool.say("everyone", who="codex")
            self.assertEqual({call.args[0] for call in deliver.call_args_list}, {"node-b", "node-c"})
            deliver.reset_mock()
            pool.say("only b", to="codex@node-b", who="codex")
            self.assertEqual([call.args[0] for call in deliver.call_args_list], ["node-b"])
        self.assertIn("everyone", pool.new_entries("reader"))
        self.assertEqual(pool.new_entries("reader"), "")
        self.assertIn("only b", pool.last_entries(1))

    def test_connection_capacity_is_bounded_without_starting_threads(self):
        conns = [Connection(b"") for _ in range(5)]

        class Server:
            def __init__(self):
                self.remaining = list(conns)
            def accept(self):
                if not self.remaining:
                    raise OSError("closed")
                return self.remaining.pop(0), ("169.254.10.2", 1234)
            def fileno(self):
                return -1

        with patch.object(pool.threading, "Thread") as thread:
            pool.serve_tcp(Server())
            self.assertEqual(thread.call_count, 2)
            self.assertTrue(all(conn.closed for conn in conns[2:]))
            for call in thread.call_args_list:
                with patch.object(pool, "handle"):
                    call.kwargs["target"](*call.kwargs["args"])
        self.assertTrue(pool.connection_slots.acquire(blocking=False))
        self.assertTrue(pool.connection_slots.acquire(blocking=False))
        self.assertFalse(pool.connection_slots.acquire(blocking=False))

    def test_busy_notifications_keep_entry_and_invoke_no_command(self):
        (pool.DATA / "notify.json").write_text(json.dumps({"command": ["test", "{message}"]}))
        self.assertTrue(pool.notification_slots.acquire(blocking=False))
        self.assertTrue(pool.notification_slots.acquire(blocking=False))
        with patch.object(pool.subprocess, "run") as run:
            pool.receive({"kind": "chat", "from": "node-b", "text": "retained"})
            run.assert_not_called()
        self.assertIn("retained", pool.BOOK.read_text())

    def test_windows_rule_generation_only_changes_pool_and_limits_wire(self):
        pool.LOCAL_CONFIG.write_text(json.dumps(self.cfg))
        with patch.object(setup_pool.subprocess, "run") as run:
            run.return_value.stdout = ""
            run.return_value.returncode = 0
            setup_pool.add_firewall_rules()
        script = run.call_args.args[0][-1]
        self.assertEqual(script.count("-InterfaceType Wired"), 4)
        self.assertEqual(script.count("-EdgeTraversalPolicy Block"), 4)
        self.assertIn("-RemoteAddress LocalSubnet", script)
        self.assertIn("Remove-NetFirewallRule -Group 'The Pool'", script)
        self.assertNotIn("the local project", script)


if __name__ == "__main__":
    unittest.main()
