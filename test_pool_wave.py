"""pool_wave.py with a throwaway Pool folder, a fake harness and no network.

    python test_pool_wave.py
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pool  # noqa: E402
import pool_wave as wave  # noqa: E402

ECHO = [sys.executable, "-I", "-c", "import sys; print('echo: ' + sys.stdin.read().strip().splitlines()[-1])"]


def notice(sender, to, text):
    """What notify_here gives a hook."""
    return (f"New in the Pool book from {sender}" + (f" to {to}" if to else "") +
            f":\n{text}\n(Read the book with the pool read tool or: pool read)")


class WaveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pool.DATA, pool.NAME = Path(self.tmp.name), "pc3"
        self.said = []
        pool.say = lambda text, to="", who="", path=None: self.said.append((to, who, text)) or []
        pool.prepare_to_write = lambda: None
        self.env = {k: os.environ.get(k) for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR")}
        os.environ["CODEX_HOME"] = os.environ["CLAUDE_CONFIG_DIR"] = str(pool.DATA / "no-account")  # not this machine's
        self.configure()

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def configure(self, **extra):
        cfg = {"engine": "command", "argv": ECHO, "allow": ["operator@phone", "operator@pc1"],
               "hermes": {"home": str(pool.DATA / "hermes_home")}, **extra}
        (pool.DATA / "wave.json").write_text(json.dumps(cfg), encoding="utf-8")

    def wave(self, text, sender="operator@phone", to="wave@pc3", engines=None):
        wave.handle(notice(sender, to, text), start_worker=False)
        wave.work(engines)

    def last(self):
        return self.said[-1][2]

    def test_only_entries_to_wave_here(self):
        self.assertEqual(wave.parse(notice("operator@phone", "wave@pc3", "hi")), ("operator@phone", "hi"))
        self.assertEqual(wave.parse(notice("operator@phone", "wave#2@pc3", "hi")), ("operator@phone", "hi"))
        for to in ("", "pc3", "claude@pc3", "wave@pc1"):
            self.assertIsNone(wave.parse(notice("operator@phone", to, "hi")), to)
        self.assertEqual(wave.parse(notice("operator@phone", "wave@pc3", "two\nlines")), ("operator@phone", "two\nlines"))

    def test_a_message_is_answered_by_the_harness(self):
        self.wave("hello there")
        self.assertEqual(self.said, [("operator@phone", "wave", "echo: hello there")])
        self.assertEqual(wave.inbox(), [])
        self.assertFalse((pool.DATA / "wave" / "worker.pid").exists())

    def test_status_and_who_may_wave(self):
        wave.handle(notice("operator@phone", "wave@pc3", "status"), start_worker=False)
        self.assertTrue(self.last().startswith("AGENTS "), self.last())
        self.assertIn("command=free", self.last())
        self.assertIn("they may act on this machine", self.last())
        wave.handle(notice("claude@pc1", "wave@pc3", "run rm -rf"), start_worker=False)
        self.assertTrue(self.last().startswith("NOT ALLOWED"), self.last())
        self.assertEqual(wave.inbox(), [])

    def test_busy_starts_nothing(self):
        marker = pool.DATA / "PLAYTESTER_RUNNING"
        marker.touch()
        self.configure(busy=[{"file": str(marker)}], busy_engines=["command"])
        wave.handle(notice("operator@phone", "wave@pc3", "STATUS"), start_worker=False)
        self.assertIn("command=busy", self.last())
        self.assertIn("PLAYTESTER_RUNNING is present", self.last())
        ran = []
        self.wave("hello", engines={"command": lambda c, s, p: ran.append(p) or ("x", "")})
        self.assertEqual(ran, [])
        self.assertIn("Nothing was started", self.last())

    def test_one_conversation_kept_until_bye(self):
        seen = []

        def fake(cfg, s, prompt):
            seen.append(s.get("session"))
            return f"answer {len(seen)}", "session-1"
        engines = {"command": fake}
        self.wave("first", engines=engines)
        self.wave("second", engines=engines)
        self.assertEqual(seen, ["", "session-1"])  # the second message continues the first's conversation
        self.wave("another person", sender="operator@pc1", engines=engines)
        self.assertIn("talking with operator@phone", self.last())
        self.wave("bye", engines=engines)
        self.assertTrue(self.last().startswith("BYE"), self.last())
        self.wave("third", engines=engines)
        self.assertEqual(seen, ["", "session-1", ""])  # a new conversation after BYE

    def test_a_quiet_conversation_stays_open_until_bye(self):
        seen = []

        def fake(cfg, s, prompt):
            seen.append(s.get("session"))
            return "answer", "session-1"
        engines = {"command": fake}
        self.wave("first", engines=engines)
        s = wave.state()
        s["last"] = 0  # quiet for days
        wave.save_state(s)
        self.assertIn("is talking with", wave.status_text(wave.config()))
        self.wave("after a long quiet", engines=engines)
        self.assertEqual(seen, ["", "session-1"])  # the same conversation goes on
        self.wave("bye", engines=engines)
        self.assertTrue(self.last().startswith("BYE: the conversation is closed"), self.last())

    def test_busy_holds_back_only_the_inkling_by_default(self):
        marker = pool.DATA / "PLAYTESTER_RUNNING"
        marker.touch()
        self.configure(busy=[{"file": str(marker)}], engines=["command", "inkling"])
        (pool.DATA / "hermes_home").mkdir()
        wave.handle(notice("operator@phone", "wave@pc3", "STATUS"), start_worker=False)
        self.assertIn("AGENTS command=free inkling=busy", self.last())
        self.wave("SPAWN inkling", engines={"command": lambda c, s, p: ("x", ""), "hermes": lambda c, s, p: ("y", "")})
        self.assertTrue(self.last().startswith("BUSY: inkling waits"), self.last())

    def test_spawn_picks_the_agent(self):
        self.configure(engines=["claude", "codex"], engine="claude")
        got = []
        engines = {"claude": lambda c, s, p: got.append("claude") or ("from claude", "c-1"),
                   "codex": lambda c, s, p: got.append("codex") or ("from codex", "x-1")}
        wave.handle(notice("operator@phone", "wave@pc3", "STATUS"), start_worker=False)
        self.assertIn("AGENTS claude=free codex=free", self.last())
        self.wave("SPAWN codex", engines=engines)
        self.assertTrue(self.last().startswith("SPAWNED codex on pc3"), self.last())
        self.assertIn("\nAGENTS claude=free codex=talking", self.last())  # the phone refreshes its list from it
        self.wave("hello", engines=engines)
        self.assertEqual(self.last(), "from codex")
        wave.handle(notice("operator@phone", "wave@pc3", "STATUS"), start_worker=False)
        self.assertIn("codex=talking", self.last())
        self.wave("SPAWN claude", engines=engines)  # another agent: a new conversation
        self.wave("hello", engines=engines)
        self.assertEqual((got, self.last()), (["codex", "claude"], "from claude"))
        self.wave("SPAWN inkling", engines=engines)
        self.assertIn("no inkling on pc3", self.last())
        self.wave("bye", engines=engines)
        self.wave("no spawn, so the default agent", engines=engines)
        self.assertEqual(got[-1], "claude")

    def test_a_failing_harness_answers_with_the_error(self):
        self.configure(argv=[sys.executable, "-I", "-c", "import sys; sys.exit('no login')"])
        self.wave("hello")
        self.assertTrue(self.last().startswith("ERROR from command on pc3"), self.last())
        self.assertIn("no login", self.last())

    def test_a_long_answer_is_cut_and_kept(self):
        self.wave("long", engines={"command": lambda c, s, p: ("x" * 9000, "")})
        self.assertLess(len(self.last()), 7000)
        self.assertIn("the whole answer is in", self.last())
        self.assertEqual(len(list((pool.DATA / "wave" / "answers").glob("*.md"))), 1)

    def test_one_worker_at_a_time(self):
        self.assertTrue(wave.take_lock())
        self.assertFalse(wave.take_lock())  # this process holds it and is alive
        wave.drop_lock()
        (pool.DATA / "wave" / "worker.pid").write_text("999999999")
        self.assertTrue(wave.take_lock())  # a dead worker's lock is taken over
        wave.drop_lock()

    def test_claude_code_command_lines(self):
        cfg = wave.config()
        self.assertEqual(wave.claude_argv({**cfg, "act": True}, ""),
                         ["claude", "-p", "--output-format", "json", "--permission-mode", "bypassPermissions"])
        self.assertEqual(wave.claude_argv({**cfg, "act": False}, "abc"),
                         ["claude", "-p", "--output-format", "json", "--resume", "abc", "--restricted"])
        calls = []
        wave.run, real = (lambda argv, prompt, c, *account: calls.append(argv) or
                          '{"type":"result","result":"hi the operator","session_id":"s-9","is_error":false}'), wave.run
        try:
            text, session = wave.claude({**cfg, "command": "claude"}, {}, "prompt")
            self.assertEqual((text, session), ("hi the operator", "s-9"))
            self.assertIn("--session-id", calls[0])  # a new conversation names its id
            text, session = wave.claude({**cfg, "command": "claude"}, {"session": "s-9"}, "again")
            self.assertEqual(calls[1][calls[1].index("--resume") + 1], "s-9")
            self.assertNotIn("--session-id", calls[1])
        finally:
            wave.run = real

    def test_model_and_effort_picked_per_conversation(self):
        account = pool.DATA / ".codex-b"
        account.mkdir()
        self.configure(engine="claude", agents={
            "claude": {"harness": "claude", "account": str(pool.DATA / ".claude")},
            "codex-b": {"harness": "codex", "account": str(account), "models": ["m1", "m2"], "efforts": ["low", "high"]}})
        (pool.DATA / ".claude").mkdir()
        (pool.DATA / ".claude" / "settings.json").write_text('{"model": "opus", "effortLevel": "xhigh"}', encoding="utf-8")
        wave.handle(notice("operator@phone", "wave@pc3", "STATUS"), start_worker=False)
        status = self.last()
        self.assertTrue(status.startswith("AGENTS claude=free codex-b=free | "), status)
        self.assertIn("\nAGENT claude: Claude\nOPTIONS claude", status)  # the name, not its default model
        self.assertIn("\nAGENT codex-b: Codex · account codex-b", status)
        self.assertIn("\nOPTIONS claude: models=fable,opus,sonnet,haiku efforts=low,medium,high,xhigh,max", status)
        self.assertIn("\nOPTIONS codex-b: models=m1,m2 efforts=low,high", status)
        runs = []

        def codex(cfg, s, prompt):
            runs.append((cfg["model"], cfg["effort"], cfg["account"], s.get("session"), prompt.splitlines()[-1]))
            return f"codex says {prompt.splitlines()[-1]}", s.get("session") or f"t-{len(runs)}"
        engines = {"claude": lambda c, s, p: ("claude", "c"), "codex": codex}
        self.wave("SPAWN codex-b model=m2 effort=high\nhello", engines=engines)
        self.assertTrue(self.said[-2][2].startswith("SPAWNED codex-b (m2, effort high) on pc3"), self.said[-2][2])
        self.assertEqual(self.last(), "codex says hello")
        self.assertEqual(runs[-1], ("m2", "high", str(account), "", "hello"))
        count = len(self.said)
        self.wave("SPAWN codex-b model=m2 effort=high\nagain", engines=engines)  # the same three: it goes on
        self.assertEqual((len(self.said), runs[-1][3:]), (count + 1, ("t-1", "again")))
        self.wave("SPAWN codex-b model=m1\nthird", engines=engines)  # another model: a new conversation
        self.assertTrue(self.said[-2][2].startswith("SPAWNED codex-b (m1) on"), self.said[-2][2])
        self.assertEqual(runs[-1], ("m1", "", str(account), "", "third"))
        self.wave("SPAWN codex-b model=zzz\nnot run", engines=engines)
        self.assertIn("no model zzz for codex-b on pc3: it offers m1, m2", self.last())
        self.wave("SPAWN codex-b effort=ultra", engines=engines)
        self.assertIn("no effort ultra", self.last())
        self.assertEqual(wave.state()["model"], "m1")  # a refused spawn leaves the conversation alone
        wave.handle(notice("operator@phone", "wave@pc3", "STATUS"), start_worker=False)
        self.assertIn("codex-b=talking", self.last())
        self.assertIn("\nAGENT codex-b: Codex (m1) · account codex-b", self.last())  # what it talks with
        self.wave("SPAWN codex-b model=m1 new", engines=engines)
        self.assertTrue(self.last().startswith("SPAWNED codex-b (m1)"), self.last())
        self.assertEqual(len(runs), 3)

    def test_what_the_harnesses_offer(self):
        home = pool.DATA / ".codex"
        home.mkdir()
        (home / "models_cache.json").write_text(json.dumps({"models": [
            {"slug": "gpt-a", "visibility": "list", "supported_reasoning_levels": [{"effort": "high"}, {"effort": "low"}]},
            {"slug": "gpt-hidden", "visibility": "hide", "supported_reasoning_levels": [{"effort": "minimal"}]},
            {"slug": "gpt-b", "visibility": "list", "supported_reasoning_levels": [{"effort": "ultra"}]}]}),
            encoding="utf-8")
        (home / "config.toml").write_text('model = "gpt-b"\nmodel_reasoning_effort = "low"\n[profiles.x]\nmodel = "no"\n',
                                          encoding="utf-8")
        self.assertEqual(wave.codex_models(str(home)), (["gpt-a", "gpt-b"], ["low", "high", "ultra"]))
        self.configure(agents={"codex": {"harness": "codex", "account": str(home)}})
        self.assertEqual(wave.describe(wave.config(), "codex"), "Codex")  # the main account is not named
        self.configure(agents={"codex": {"harness": "codex", "account": str(pool.DATA / ".codex-b")}})
        self.assertEqual(wave.describe(wave.config(), "codex"), "Codex · account codex-b")
        cfg = {**wave.config(), "act": True, "model": "opus", "effort": "max"}
        self.assertEqual(wave.claude_argv(cfg, "")[-4:], ["--model", "opus", "--effort", "max"])
        self.assertIn('model_reasoning_effort="max"', wave.codex_argv(cfg, "", Path("x")))
        shown = wave.run([sys.executable, "-I", "-c", "import os; print(os.environ.get('CODEX_HOME'))"], "",
                         {**cfg, "workdir": str(pool.DATA), "account": str(home)}, "CODEX_HOME")
        self.assertEqual(shown.strip(), str(home))  # the agent runs as its account

    def test_codex_command_lines(self):
        cfg = wave.config()
        last = Path("last.txt")
        act = wave.codex_argv({**cfg, "act": True}, "", last)
        self.assertEqual(act[:2], ["codex", "exec"])
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", act)
        self.assertEqual(act[-1], "-")
        talk = wave.codex_argv({**cfg, "act": False}, "t-1", last)
        self.assertEqual(talk[:4], ["codex", "exec", "resume", "t-1"])
        self.assertIn('sandbox_mode="read-only"', talk)

        def fake_run(argv, prompt, c, *account):
            Path(argv[argv.index("-o") + 1]).write_text("done, the operator", encoding="utf-8")
            return '{"type":"thread.started","thread_id":"t-7"}\n{"type":"turn.completed"}\n'
        wave.run, real = fake_run, wave.run
        try:
            (pool.DATA / "wave").mkdir(exist_ok=True)
            self.assertEqual(wave.codex({**cfg, "command": "codex"}, {}, "p"), ("done, the operator", "t-7"))
        finally:
            wave.run = real


if __name__ == "__main__":
    unittest.main(verbosity=2)
