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
            # Lite yields after a quiet question. The runner must wait on the same
            # session and preserve both chunks without resending the command.
            command = ("echo two >> records && echo 'second record?' && "
                       "python3 -c 'import time; time.sleep(4)' && echo 'both committed'")
            return [("terminal", {"command": command})]
        if len(results) == 2:
            self.assertIn("second record?\nboth committed", results[-1])
            return [("post_message", {"text": "@verifier check records"})]
        return [("swarm_wait", {})]

    def test_recover_checkpoint_and_finish_live_command_after_worker_loss(self):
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
        # No terminal or chat is attached. The monitor must recover the supervisor.
        original_pid = run["supervisor"]
        run = self.wait(directory, lambda s: s.get("supervisor") and s["supervisor"] != original_pid
                        and path.read_text() == "one\ntwo\n")
        current = run["members"]["writer"]
        self.assertEqual((current["turns"], current["recoveries"]), (1, 1))
        self.assertEqual(current["inflight"]["tool"], "terminal")
        self.assertTrue(store.executing(directory, current))
        os.kill(current["pid"], signal.SIGKILL)
        run = self.wait(directory, lambda r: r["phase"] in store.FINAL or r.get("question"))
        self.assertFalse(run.get("question"))
        self.assertEqual(run["phase"], "done", run["summary"])
        self.assertEqual((Path(run["output"]) / "writer/records").read_text(), "one\ntwo\n")
