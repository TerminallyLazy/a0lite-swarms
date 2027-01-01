"""Detached Lite team with a missing handoff and no operator intervention."""

import json
import re
import subprocess
import sys
import threading
from pathlib import Path

from swarm import store
from tests.test_host import HostCase


WRITERS = ("first", "second", "third")
CHECK = " && ".join(f"grep -qx {name} {name}.txt" for name in WRITERS)
SUMMARY = "Three files verified."


class AutonomousTeam(HostCase):
    def response(self, body):
        if not body.get("tools"):
            members = [{"id": name, "role": "worker", "brief": f"Write your name in {name}.txt."} for name in WRITERS]
            members[-1]["brief"] += " Hand off the set to @verifier."
            members.append({"id": "verifier", "role": "verifier", "brief": "Check all three files."})
            return json.dumps({"id": "handoff", "goal": self.goal, "members": members})

        name = self.member(body)
        tools = {tool["function"]["name"] for tool in body["tools"]}
        self.assertEqual("swarm_manage" in tools, name == "coordinator")
        history = body["messages"]
        done = [m["content"] for m in history if m["role"] == "tool"]
        if name in WRITERS:
            if not done:
                self.overlap.wait(timeout=10)  # All three worker processes must be active together.
                return [("terminal", {"command": f"echo {name} > {name}.txt"})]
            if len(done) == 1 and name != "third":
                return [("post_message", {"text": f"{name}.txt ready"})]
            if name == "third" and len(done) == 2:  # The first turn parked without a handoff.
                self.assertIn("Send the missing handoff", history[-1]["content"])
                return [("post_message", {"text": "@verifier All three files are ready."})]
        elif name == "coordinator":
            if not done:
                return [("read_board", {})]
            if len(done) == 1:
                self.assertIn("first.txt ready", done[0])
                self.assertIn("second.txt ready", done[0])
                return [("swarm_manage", {"action": "nudge", "member": "@third", "text": "Send the missing handoff."})]
            if "verified all three" in history[-1]["content"]:
                return [("swarm_finish", {"summary": SUMMARY})]
        else:
            self.assertEqual(name, "verifier")
            if not done:
                self.assertIn("All three files are ready.", history[-1]["content"])
                return [("terminal", {"command": CHECK})]
            if len(done) == 1:
                self.assertIn("Checked revision", done[0])
                return [("post_message", {"text": f"@coordinator verified all three with {CHECK}", "kind": "result"})]
        return [("swarm_wait", {})]

    def test_coordinator_recovers_missing_handoff(self):
        self.overlap = threading.Barrier(3)
        self.goal = "Write first, second and third to separate text files and verify the contents."
        self.cli(self.goal)
        directory, = store.runs(self.base)
        run = self.wait(directory, lambda state: state["phase"] in store.FINAL or state.get("question"))
        self.assertEqual(run["phase"], "done", run.get("question") or run["summary"])
        self.assertEqual(run["summary"], SUMMARY)
        self.assertEqual(run["signoff"]["proof"]["command"], CHECK)
        for name in WRITERS:
            self.assertEqual((Path(run["output"]) / name / f"{name}.txt").read_text(), name + "\n")


class ForegroundReply(HostCase):
    goal = "Write my preferred locale to locale.txt and verify it."
    question = "Which locale should we use, en-US or en-GB?"

    def response(self, body):
        tools = {tool["function"]["name"] for tool in body.get("tools", [])}
        if not tools:
            return json.dumps({"goal": self.goal, "members": [
                {"id": "writer", "role": "worker", "brief": "Write the chosen locale."},
                {"id": "verifier", "role": "verifier", "brief": "Verify locale.txt."},
            ]})
        messages = body["messages"]
        done = [m["content"] for m in messages if m["role"] == "tool"]
        latest = messages[-1]["content"]
        if "swarm_status" in tools:  # The user's ordinary Lite chat.
            if self.goal in messages[1]["content"]:
                # An empty roster is invalid for previews but allowed for an explicit start.
                if not done:
                    return [("swarm_plan", {"goal": self.goal, "start": False, "members": []})]
                if len(done) == 1:
                    self.assertIn("at least one worker", latest)
                    return [("swarm_plan", {"goal": self.goal, "start": True, "members": []})]
                self.assertIn("started in the background", latest)
                return "Started."
            if not done:
                self.assertIn("a0lite-swarms", messages[0]["content"])
                self.assertTrue({"swarm_plan", "swarm_manage"} <= tools)
                self.assertIn("en-GB", latest)
                return [("swarm_status", {"id": self.run_id, "view": v}) for v in ("status", "board")]
            if len(done) == 2:
                self.assertIn(self.question, done[0])
                self.assertIn("Missing locale", done[1])
                token = re.search(r"Question id (\w+)", done[0])[1]
                return [("swarm_manage", {"id": self.run_id, "action": "answer", "text": "en-GB", "question": token})]
            self.assertIn("Answer delivered", latest)
            return "Relayed."

        name = self.member(body)
        if name == "writer":
            if not done:
                return [("post_message", {"text": "Missing locale for locale.txt"})]
            if len(done) == 2:
                self.assertIn("en-GB", latest)
                return [("terminal", {"command": "echo en-GB > locale.txt"}),
                        ("post_message", {"text": "@verifier Check locale.txt for en-GB."})]
        elif name == "coordinator":
            if not done:
                return [("swarm_manage", {"action": "ask", "member": "writer", "text": self.question})]
            if "locale verified" in latest:
                return [("swarm_finish", {"summary": "Verified en-GB."})]
        elif name == "verifier":
            if not done:
                return [("terminal", {"command": "grep -qx en-GB locale.txt"})]
            if len(done) == 1:
                return [("post_message", {"kind": "result", "text": "@coordinator locale verified"})]
        return [("swarm_wait", {})]

    def chat(self, message):
        chat = subprocess.run([sys.executable, self.entry], cwd=self.project, env=self.env, text=True,
                              input=message + "\n", capture_output=True, timeout=20)
        if self.errors:
            raise self.errors[0]
        self.assertEqual(chat.returncode, 0, chat.stdout + chat.stderr)

    def test_lite_relays_current_answer(self):
        self.chat(self.goal)
        directory, = store.runs(self.base)
        self.run_id = directory.name
        self.wait(directory, lambda state: state.get("question"))
        self.chat(f"Tell swarm {self.run_id} my chosen locale is en-GB.")
        run = self.wait(directory, lambda state: state["phase"] in store.FINAL or state.get("question"))
        self.assertEqual(run["phase"], "done", run.get("question") or run["summary"])
        self.assertEqual((Path(run["output"]) / "writer/locale.txt").read_text(), "en-GB\n")
