"""One real-process recovery drill with a disposable project and scripted provider."""

import json
import os
import signal
import threading
from pathlib import Path

from swarm import store
from tests.test_host import HostCase


class Recovery(HostCase):
    def response(self, body):
        name = self.member(body)
        history = body["messages"]
        results = [r["content"] for r in history if r["role"] == "tool"]
        if name == "coordinator":
            return [("swarm_finish", {"summary": "Both records verified."})]
        if name == "verifier":
            if not results:
                return [("terminal", {"command": """test "$(cat records)" = "$(printf 'one\\ntwo')" """})]
            if len(results) == 1:
                self.assertIn("Checked revision", results[-1])
                return [("post_message", {"text": "@coordinator checked records with cat and test", "kind": "result"})]
            return [("swarm_wait", {})]
        if not results:
            return [("terminal", {"command": "echo one >> records && echo confirmed"})]
        if len(results) == 1:
            self.assertIn("confirmed", results[-1])
            if not self.requested.is_set():
                # The completed terminal receipt is already committed. Interrupt
                # inference here, before it hands any more work to the terminal.
                self.requested.set()
                self.release.wait(15)
            return [("terminal", {"command": """echo two >> records && python3 -c 'import time; time.sleep(20)'"""})]
        if len(results) == 2:
            self.assertIn("observed both lines", results[-1])
            return [("post_message", {"text": "@verifier check records"})]
        return [("swarm_wait", {})]

    def test_recover_confirmed_and_hold_ambiguous_effect(self):
        self.requested, self.release = threading.Event(), threading.Event()
        self.addCleanup(self.release.set)
        file = self.project / "plan.json"
        file.write_text(json.dumps({
            "id": "restart", "goal": "Write records once.",
            "members": [{"id": "writer", "role": "worker", "brief": "Write records."},
                        {"id": "verifier", "role": "verifier", "brief": "Check records."}],
        }))
        self.cli("plan", str(file))
        directory, = store.runs(self.base)
        self.cli("start", directory.name)
        self.assertTrue(self.requested.wait(10))
        run = store.snapshot(directory)
        writer = run["members"]["writer"]
        path = Path(writer["path"]) / "records"
        self.assertEqual(path.read_text(), "one\n")
        os.kill(run["supervisor"], signal.SIGKILL)
        os.kill(writer["pid"], signal.SIGKILL)
        self.release.set()
        self.wait(directory, lambda _: not store.live(directory) and not store.live(directory, "writer"))
        self.cli("resume", directory.name)
        run = self.wait(directory, lambda _: path.read_text() == "one\ntwo\n")
        current = run["members"]["writer"]
        self.assertEqual((current["turns"], current["recoveries"]), (1, 1))
        self.assertEqual(current["inflight"]["tool"], "terminal")
        os.kill(current["pid"], signal.SIGKILL)
        self.wait(directory, lambda r: r["members"]["writer"]["state"] == "review")
        self.assertIn("echo two", self.cli("triage", directory.name, "@writer"))
        self.cli("resolve", directory.name, "@writer", "observed both lines, do not repeat")
        run = self.wait(directory, lambda r: r["phase"] in store.FINAL)
        self.assertEqual(run["phase"], "done", run["summary"])
        self.assertEqual((Path(run["output"]) / "writer/records").read_text(), "one\ntwo\n")
