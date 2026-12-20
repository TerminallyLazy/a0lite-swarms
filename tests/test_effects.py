"""Observed workspace effects after loss of both terminal processes."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from swarm import control, effects, member, plan, scheduler, store, workspace


class Effects(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.home / "work"
        self.root.mkdir()
        self.run = dict(git=False, members={"impl": {"path": str(self.root), "role": "worker"}})

    def observe(self, command):
        before = json.dumps(effects.capture(self.run, "impl", command))
        self.assertNotIn("private contents", before)
        return lambda: effects.inspect(self.run, "impl", command, json.loads(before))

    def test_only_exact_append_matches(self):
        file = self.root / "out"
        file.write_text("private contents")
        inspect = self.observe(r"printf '%s\n' 'next' >> out")
        self.assertFalse(inspect()[0])
        file.write_text("private contentsnext\n")
        self.assertTrue(inspect()[0])
        file.write_text("private contentsnext\nnext\n")
        self.assertFalse(inspect()[0])

    def test_opaque_and_escaped_writes_stay_held(self):
        (self.root / "link").symlink_to(self.home)
        escaped = self.observe("echo x > link/out")
        opaque = self.observe("echo x > out && ./publish")
        for root in (self.home, self.root):
            (root / "out").write_text("x\n")
        self.assertFalse(escaped()[0])
        ok, note = opaque()
        self.assertFalse(ok)
        self.assertIn("out", note)

    def test_scheduler_reconciles_or_routes_to_coordinator_before_asking(self):
        # Simulate loss of both the member and the terminal after an append.
        commands = {"writer": "echo next >> out", "other": "echo next >> out && ./publish"}
        members = [dict(id=name, role="worker", brief="Write out") for name in commands]
        members.append(dict(id="review", role="verifier", brief="Check output"))
        team = dict(workspace.discover(self.root), id="lost", goal="Write once", members=members, policy=plan.policy({}))
        directory = store.create(store.project(self.home, self.root), team, start=True)
        with store.transaction(directory) as tx:
            scheduler.tick(tx, directory)
            for name, command in commands.items():
                m = tx.run["members"][name]
                m["state"] = "working"
                call = {"id": "first", "function": {"name": "terminal", "arguments": json.dumps({"command": command})}}
                tx.save(name, [{"role": "assistant", "tool_calls": [call, dict(call, id="later")]}])
                action = member.intent(tx, name, call)
                action.update(dispatched=True, before=effects.capture(tx.run, name, command))
                (Path(m["path"]) / "out").write_text("next\n")
        with store.transaction(directory) as tx:
            launches, _ = scheduler.tick(tx, directory)
            self.assertEqual({n for n, _ in launches}, {"writer", "coordinator"})
            history = tx.history("writer")
            self.assertIn("Recorded evidence", history[-2]["content"])
            self.assertIn("Skipped", history[-1]["content"])
            self.assertFalse(control.pending(history))
            self.assertEqual(tx.run["members"]["other"]["state"], "review")
            self.assertNotIn("question", tx.run)

    @unittest.skipUnless(shutil.which("git"), "Git required")
    def test_index_and_commit_are_checked_in_the_pinned_worktree(self):
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "PATH": os.defpath}, clear=True))
        workspace._git(self.root, "init", "-q", "-b", "main")
        workspace._git(self.root, "commit", "--allow-empty", "-qm", "base")
        self.run.update(workspace.discover(self.root), id="fixture")
        workspace.setup(self.home / "run", self.run)
        tree = Path(self.run["members"]["impl"]["path"])
        (tree / "out").write_text("private contents")
        add = self.observe("git add out")
        workspace._git(tree, "add", "out")
        self.assertTrue(add()[0])
        commit, wrong = self.observe("git commit -m changed"), self.observe("git commit -m other")
        workspace._git(tree, "commit", "-qm", "changed")
        self.assertTrue(commit()[0])
        self.assertFalse(wrong()[0])
