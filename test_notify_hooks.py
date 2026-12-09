"""Per-agent notify hooks: python3 -m unittest test_notify_hooks (standard library only; never touches pool_data)."""
import argparse
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pool
import pool_codex_notify

HERE = Path(__file__).resolve().parent


class HookTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name) / "pool_data"
        self.data.mkdir()
        patches = [mock.patch.object(pool, "DATA", self.data),
                   mock.patch.object(pool, "NOTIFY", self.data / "notify.json"),
                   mock.patch.object(pool, "NAME", "pc2")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.temp.cleanup)

    def write(self, value):
        (self.data / "notify.json").write_text(json.dumps(value), encoding="utf-8")

    def woken(self, to):
        return sorted(h["command"][0] for h in pool.hooks_for(to, pool.notify_hooks()))


class Routing(HookTest):
    def test_legacy_catch_all_wakes_for_everything_meant_here(self):
        self.write({"command": ["codex", "{message}"]})
        for to in ("", "pc2", "codex@pc2", "hermes@pc2", "sol@pc2"):
            self.assertEqual(self.woken(to), ["codex"], to)

    def test_legacy_agent_hook_keeps_its_filter(self):
        self.write({"command": ["codex", "{message}"], "agent": "codex"})
        self.assertEqual(self.woken("codex@pc2"), ["codex"])
        self.assertEqual(self.woken("pc2"), ["codex"])
        self.assertEqual(self.woken("hermes@pc2"), [])

    def test_per_agent_hooks(self):
        self.write({"hooks": {"codex": {"command": ["codex", "{message}"]},
                              "hermes": {"command": ["hermes", "{message}"], "agent": "hermes"}}})
        self.assertEqual(self.woken(""), ["codex", "hermes"])
        self.assertEqual(self.woken("pc2"), ["codex", "hermes"])
        self.assertEqual(self.woken("hermes@pc2"), ["hermes"])   # Codex is not woken for Hermes's mail
        self.assertEqual(self.woken("codex@pc2"), ["codex"])
        self.assertEqual(self.woken("sol@pc2"), ["codex"])       # unclaimed agents still reach the catch-all

    def test_bad_or_missing_file_wakes_nobody(self):
        self.assertEqual(self.woken(""), [])
        (self.data / "notify.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.woken(""), [])
        self.write({"hooks": {"x": {"command": []}, "y": "nope"}})
        self.assertEqual(self.woken(""), [])

    def test_notify_here_passes_message_as_one_argument(self):
        self.write({"hooks": {"a": {"command": ["echo", "--text={message}"]}, "b": {"command": ["cat"], "agent": "b"}}})
        ran = []
        with mock.patch.object(pool.subprocess, "run", side_effect=lambda args, **kw: ran.append(args) or
                               subprocess.CompletedProcess(args, 0)), \
             mock.patch.object(pool.threading, "Thread", side_effect=lambda target, daemon: mock.Mock(start=target)):
            pool.notify_here("", "hi; rm -rf $HOME")
        self.assertEqual(sorted(map(tuple, ran)), [("cat",), ("echo", "--text=hi; rm -rf $HOME")])


class Command(HookTest):
    def run_notify(self, action, name=None, agent="", command=()):
        return pool.notify_command(argparse.Namespace(action=action, name=name, agent=agent, command=[c for c in command if c != "--"]))

    def test_set_keeps_other_hooks_and_migrates_legacy(self):
        self.write({"command": ["codex", "{message}"]})
        code, _ = self.run_notify("set", "hermes", "hermes", ["--", "hermes-notify", "{message}"])
        self.assertEqual(code, 0)
        saved = json.loads((self.data / "notify.json").read_text())
        self.assertEqual(saved, {"hooks": {"default": {"command": ["codex", "{message}"]},
                                           "hermes": {"command": ["hermes-notify", "{message}"], "agent": "hermes"}}})
        self.assertEqual(self.woken("hermes@pc2"), ["hermes-notify"])
        self.assertEqual(self.woken("codex@pc2"), ["codex"])

    def test_set_needs_message_placeholder_and_remove(self):
        self.assertEqual(self.run_notify("set", "x", "", ["--", "true"])[0], 2)
        self.run_notify("set", "x", "", ["--", "echo", "{message}"])
        self.assertEqual(self.run_notify("remove", "x")[0], 0)
        self.assertEqual(self.run_notify("remove", "x")[0], 1)
        self.assertEqual(pool.notify_hooks(), {})

    def test_cli_parses(self):
        result = subprocess.run([sys.executable, "-c", "import sys, pool; pool.DATA = pool.Path(sys.argv[1]); "
                                 "pool.NOTIFY = pool.DATA / 'notify.json'; pool.load_config = lambda: None; "
                                 "sys.exit(pool.main(sys.argv[2:]))", str(self.data),
                                 "notify", "set", "hermes", "--agent", "hermes", "--", "x", "--flag", "{message}"],
                                cwd=HERE, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("hermes: wakes for entries to hermes", result.stdout)
        saved = json.loads((self.data / "notify.json").read_text())
        self.assertEqual(saved["hooks"]["hermes"]["command"], ["x", "--flag", "{message}"])


class CodexRegister(HookTest):
    def register(self):
        args = argparse.Namespace(thread="t-1", socket=None, proxy=None, pool_dir=Path(self.temp.name))
        with mock.patch("sys.stdout"):
            pool_codex_notify.register(args)
        return json.loads((self.data / "notify.json").read_text())["hooks"]

    def test_register_replaces_own_legacy_hook(self):
        script = str(Path(pool_codex_notify.__file__).resolve())
        self.write({"command": [sys.executable, script, "--thread", "old", "--message", "{message}"]})
        hooks = self.register()
        self.assertEqual(list(hooks), ["codex"])
        self.assertIn("t-1", hooks["codex"]["command"])

    def test_register_keeps_other_agents(self):
        self.write({"hooks": {"hermes": {"command": ["h", "{message}"], "agent": "hermes"}}})
        hooks = self.register()
        self.assertEqual(sorted(hooks), ["codex", "hermes"])
        self.assertEqual(hooks["hermes"], {"command": ["h", "{message}"], "agent": "hermes"})
        self.assertNotIn("agent", hooks["codex"])

    def test_register_keeps_a_foreign_legacy_hook(self):
        self.write({"command": ["someone-else", "{message}"]})
        self.assertEqual(sorted(self.register()), ["codex", "default"])


if __name__ == "__main__":
    unittest.main()
