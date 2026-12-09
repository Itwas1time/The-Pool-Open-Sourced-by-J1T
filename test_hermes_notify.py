"""pool_hermes_notify.py and the MCP sendfile tool: python3 -m unittest test_hermes_notify (stdlib only)."""
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import pool
import pool_hermes_notify as hn

KEY = "k" * 64


class FakeGateway(BaseHTTPRequestHandler):
    posts = []
    status = "completed"  # what GET /v1/runs/<id> answers: "running" while a turn of the session runs

    def log_message(self, *args):
        pass

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, {"status": "ok"})
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self.reply(401, {"error": "auth"})
        if self.path.startswith("/v1/runs/"):
            return self.reply(200, {"status": FakeGateway.status, "output": "PONG"})
        self.reply(404, {})

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self.reply(401, {"error": "auth"})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGateway.posts.append((self.path, dict(self.headers), body))
        if self.path.endswith("/steer"):
            if FakeGateway.status != "running":
                return self.reply(409, {"error": {"code": "steer_refused"}})
            return self.reply(200, {"object": "hermes.run.steer", "run_id": self.path.split("/")[3], "accepted": True})
        self.reply(202, {"run_id": f"run_{len(FakeGateway.posts)}", "status": "started"})


class HermesNotify(unittest.TestCase):
    def setUp(self):
        FakeGateway.posts = []
        FakeGateway.status = "completed"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGateway)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        (self.home / ".env").write_text(f"OTHER=1\nAPI_SERVER_KEY='{KEY}'\n")
        runs = mock.patch.object(hn, "RUNS", self.home / "hermes_runs.json")  # never the checkout's pool_data
        runs.start()
        self.addCleanup(runs.stop)

    def run_hook(self, *extra):
        with mock.patch("sys.stdout"):
            return hn.main(["--hermes-home", str(self.home), "--url", self.url, "--unit", "",
                            "--session", "pool-test", *extra])

    def test_delivers_text_only_with_auth_session_and_idempotency(self):
        message = "New in the Pool book from claude-2@pc1: take run_17; $(rm -rf ~) `id`"
        self.assertEqual(self.run_hook("--message", message), 0)
        path, headers, body = FakeGateway.posts[0]
        self.assertEqual(path, "/v1/runs")
        self.assertEqual(body["session_id"], "pool-test")
        self.assertTrue(body["input"].startswith(hn.PREAMBLE) and body["input"].endswith(message))
        self.assertEqual(len(headers["Idempotency-Key"]), 64)
        self.assertEqual(self.run_hook("--message", message), 0)  # same entry: same key, so a retry is not a new turn
        self.assertEqual(FakeGateway.posts[1][1]["Idempotency-Key"], headers["Idempotency-Key"])

    def test_steers_into_the_running_turn(self):
        self.assertEqual(self.run_hook("--message", "BATCH abc123: play it"), 0)  # no turn yet: it starts one
        self.assertEqual([p[0] for p in FakeGateway.posts], ["/v1/runs"])
        FakeGateway.status = "running"  # the game run is that one long turn
        self.assertEqual(self.run_hook("--message", "STATUS? `id`"), 0)
        path, _, body = FakeGateway.posts[1]
        self.assertEqual(path, "/v1/runs/run_1/steer")  # into the live turn, not queued behind it
        self.assertTrue(body["input"].startswith(hn.STEERED + hn.PREAMBLE) and body["input"].endswith("STATUS? `id`"))
        self.assertEqual(len(FakeGateway.posts), 2)

    def test_a_finished_turn_or_no_steer_starts_a_turn(self):
        self.run_hook("--message", "one")
        self.run_hook("--message", "two")  # run_1 completed: a new turn, kept newest first
        self.assertEqual([p[0] for p in FakeGateway.posts], ["/v1/runs", "/v1/runs"])
        self.assertEqual(hn.kept_runs("pool-test"), ["run_2", "run_1"])
        FakeGateway.status = "running"
        self.run_hook("--message", "three", "--no-steer")
        self.assertEqual(FakeGateway.posts[-1][0], "/v1/runs")

    def test_a_session_file_names_the_live_session(self):
        named = self.home / "SESSION"
        named.write_text("pool-test-respawned\n")  # the spawner wrote a fresh session after the hook was set
        self.assertEqual(self.run_hook("--session-file", str(named), "--message", "BATCH abc123"), 0)
        self.assertEqual(FakeGateway.posts[0][2]["session_id"], "pool-test-respawned")
        named.write_text("")  # an empty or missing file: the fixed --session
        self.assertEqual(self.run_hook("--session-file", str(named), "--message", "BATCH def456"), 0)
        self.assertEqual(FakeGateway.posts[1][2]["session_id"], "pool-test")

    def test_kept_runs_are_bounded(self):
        for n in range(hn.KEPT_RUNS + 3):
            hn.keep_run("s", f"run_{n}")
        self.assertEqual(len(hn.kept_runs("s")), hn.KEPT_RUNS)
        self.assertEqual(hn.kept_runs("s")[0], f"run_{hn.KEPT_RUNS + 2}")

    def test_wait_reports_the_output(self):
        self.assertEqual(self.run_hook("--message", "ping", "--wait", "--wait-seconds", "10"), 0)

    def test_starts_the_unit_with_fixed_argv(self):
        with mock.patch.object(hn.subprocess, "run") as run, mock.patch("sys.stdout"):
            hn.main(["--hermes-home", str(self.home), "--url", self.url, "--unit", "long-job.target",
                     "--message", "x; reboot"])
        self.assertEqual(run.call_args.args[0], ["systemctl", "--user", "start", "long-job.target"])

    def test_missing_key_or_gateway_fails_cleanly(self):
        (self.home / ".env").write_text("NOTHING=1\n")
        with mock.patch("sys.stderr"):
            self.assertEqual(self.run_hook("--message", "x"), 1)
            self.assertEqual(hn.main(["--hermes-home", str(self.home), "--url", "http://127.0.0.1:9",
                                      "--unit", "", "--health-wait", "0", "--message", "x"]), 1)

    def test_register_writes_an_agent_hook(self):
        with mock.patch.object(hn.subprocess, "run") as run, mock.patch("sys.stdout"):
            run.return_value = mock.Mock(returncode=0, stdout="ok\n", stderr="")
            self.assertEqual(hn.main(["--register", "--hermes-home", str(self.home), "--url", self.url]), 0)
        argv = run.call_args.args[0]
        self.assertEqual(argv[2:7], ["notify", "set", "hermes", "--agent", "hermes"])
        self.assertEqual(argv[argv.index("--message") + 1], "{message}")


class McpSendfile(unittest.TestCase):
    def test_sendfile_tool(self):
        self.assertIn("sendfile", [t["name"] for t in pool.mcp_tools()])
        with tempfile.NamedTemporaryFile(suffix=".md") as f, \
             mock.patch.object(pool, "prepare_to_write"), \
             mock.patch.object(pool, "say", return_value=[("pc1", True, "")]) as say, \
             mock.patch.object(pool, "said_text", return_value="sent"):
            self.assertEqual(pool.call_tool("sendfile", {"path": f.name, "to": "claude-2@pc1"}, "hermes"), "sent")
            say.assert_called_once_with("", "claude-2@pc1", "hermes", path=f.name)
        with self.assertRaises(ValueError):
            pool.call_tool("sendfile", {"path": "relative.txt"}, "hermes")
        with self.assertRaises(ValueError):
            pool.call_tool("sendfile", {"path": "/no/such/file"}, "hermes")


if __name__ == "__main__":
    unittest.main()
