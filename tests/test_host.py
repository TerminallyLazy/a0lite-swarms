"""Opt-in smoke tests using real A0 Lite processes and a loopback-only SSE provider."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from swarm import board, control, store

ROOT = Path(__file__).resolve().parents[1]
ENTRY = os.environ.get("A0LITE_ENTRY")
PLAN = json.loads((ROOT / "examples/smoke-plan.json").read_text())


class Provider(BaseHTTPRequestHandler):
    """A script returns either assistant text or a batch of tool calls."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        try:
            answer = self.server.case.response(body)
        except Exception as exc:
            self.server.case.errors.append(exc)
            self.send_error(400)
            return
        if isinstance(answer, str):
            delta = {"content": answer}
        else:
            # Repeat call IDs across model rounds, as some native providers do.
            calls = [{"index": i, "id": f"call_{i}", "function": {"name": name, "arguments": json.dumps(args)}}
                     for i, (name, args) in enumerate(answer)]
            delta = {"tool_calls": calls}
        event = {"choices": [{"delta": delta}], "usage": {"prompt_tokens": 100, "completion_tokens": 10}}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            self.wfile.write(f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n".encode())
        except (BrokenPipeError, ConnectionResetError):
            pass  # A recovery test may have interrupted the client.

    def log_message(self, *args):
        pass


@unittest.skipUnless(ENTRY, "Set A0LITE_ENTRY to the host's a0lite/__main__.py")
class HostCase(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = root / ".a0lite"
        self.project = root / "project"
        self.project.mkdir()
        self.base = store.project(self.home, self.project)
        self.env = {"HOME": str(root), "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"],
                    "A0LITE_HOME": str(self.home),
                    "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C"}
        self.entry = str(Path(ENTRY).resolve(strict=True))
        self.errors = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.server.case = self
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.stop_children)
        config = self.home / "config/.a0lite"
        plugin = config / "plugins" / json.loads((ROOT / "plugin.json").read_text())["name"]
        plugin.mkdir(parents=True)
        for folder in ("extensions", "swarm", "prompts"):
            shutil.copytree(ROOT / folder, plugin / folder, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "plugin.json", plugin)
        settings = {"model": "script", "provider": "stub", "update": "off",
                    "providers": {"stub": {"url": f"http://127.0.0.1:{self.server.server_port}", "key": ""}}}
        (config / "config.json").write_text(json.dumps(settings))

    def stop_children(self):
        for directory in store.runs(self.base):
            with store.transaction(directory) as tx:
                if tx.run["phase"] not in store.FINAL:
                    control.stop(tx, "Test teardown")
                owners = ["monitor", "supervisor", *tx.run["members"]]
            self.wait(directory, lambda _: not any(store.live(directory, key) for key in owners), 8, check=False)

    def cli(self, *args):
        result = subprocess.run([sys.executable, self.entry, "swarm", *args], env=self.env, cwd=self.project,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("failed to load", result.stderr)
        return result.stdout

    def wait(self, directory, predicate, timeout=30, check=True):
        end = time.monotonic() + timeout
        while True:
            if check and self.errors:
                raise self.errors[0]
            state = store.snapshot(directory)
            if predicate(state):
                return state
            if time.monotonic() > end or (check and state.get("error")):
                members = {name: (m["state"], m["activity"]) for name, m in state["members"].items()}
                self.fail(f"{state['phase']} {state.get('error', '')} {members}")
            time.sleep(.05)

    def member(self, body):
        return re.search(r"You are @([\w-]+), the ", body["messages"][0]["content"])[1]

    def terminal(self, *args, columns=110):
        """Exercise the real Lite input box in a private terminal."""
        import select
        import termios

        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        termios.tcsetwinsize(slave, (32, columns))
        process = subprocess.Popen([sys.executable, self.entry, *args],
                                   env=self.env, cwd=self.project, stdin=slave, stdout=slave, stderr=slave)
        self.addCleanup(process.wait, 5)
        self.addCleanup(process.kill)

        def visible(*markers, after=None):
            data = b""
            until = time.monotonic() + 5
            while True:
                frame = data.partition(after)[2] if after else data
                if all(marker in frame for marker in markers):
                    return frame
                if not select.select([master], [], [], max(0, until - time.monotonic()))[0]:
                    self.fail(f"Lite did not display {markers!r}: {data[-500:]!r}")
                data = re.sub(rb"\x1b\[[0-9;]*m", b"", data + os.read(master, 65536))

        return master, process, visible


class LiveReport(HostCase):
    def test_blocked_report_on_narrow_terminal(self):
        """A clipped summary must not swallow the verdict, warning or command."""
        self.cli("plan", str(ROOT / "examples/smoke-plan.json"))
        directory, = store.runs(self.base)
        summary = "See posts #6–#8. " + "Details follow. " * 24 + "Résumé 日本語"
        with store.transaction(directory) as tx:
            tx.run.update(phase="running", autonomous=True)
            control.finish(tx, summary, "Read-only review.")
            tx.run["warning"] = "Could not recheck the original checkout."
        stored = tx.run["summary"]
        _, _, visible = self.terminal(columns=47)
        command = f"/swarm result {directory.name}"
        screen = visible(command.encode()).decode("utf-8")
        receipt = screen[screen.index(f"Swarm {directory.name}"):screen.index(command)]
        rows = [line.strip() for line in receipt.replace("\x1b[K", "").splitlines() if line.strip()]
        self.assertEqual(rows[0], f"Swarm {directory.name} - stopped, unverified")
        self.assertIn("Blocked - Read-only review. See posts #6-#8.", rows[1])
        self.assertTrue(rows[-2].endswith("..."))
        self.assertEqual(rows[-1], "Check the workspace warning.")
        self.assertTrue(receipt.isascii())
        result = self.cli("result", directory.name)
        self.assertIn(f"{directory.name} - stopped, unverified\nBlocked - Read-only review.", result)
        self.assertIn(summary, result)
        self.assertIn(tx.run["warning"], result)
        self.assertEqual(store.snapshot(directory)["summary"], stored)


class LiveStatus(HostCase):
    def test_refresh_pin_and_reload(self):
        """An externally created run updates in place, even without a new board post."""
        self.cli("plan", str(ROOT / "examples/smoke-plan.json"))
        directory, = store.runs(self.base)
        master, _, visible = self.terminal()
        visible(b"Commands")
        os.write(master, b"/swarm status\r")
        visible(b"Swarm status", b"Swarm plan")
        with store.transaction(directory) as tx:
            tx.run.update(phase="running", turns=7)
            tx.run["members"]["impl"].update(state="working", input=1234, activity="Inspecting results")
        visible(b"1,234 tokens", b"Inspecting results")
        os.write(master, b"p")
        visible(b"@impl working")
        os.write(master, b"keep this draft")
        visible(b"keep this draft")
        with store.transaction(directory) as tx:
            tx.run["members"]["impl"]["input"] = 5678
        screen = visible(b"5,678 tokens", b"script", b"keep this draft")
        self.assertLess(screen.index(b"5,678 tokens"), screen.rindex(b"script"))
        self.assertLess(screen.rindex(b"script"), screen.rindex(b"keep this draft"))
        os.write(master, b"\x03")
        visible(b"Commands")
        os.write(master, b"/reload\r")
        # Ignore panel redraws buffered before the new process printed its banner.
        visible(b"@impl working", b"5,678 tokens", after=b"Run /info")
        self.assertEqual(self.cli("status"), self.cli("status", "once", directory.name))
        self.assertEqual(store.snapshot(directory), tx.run)
        with store.transaction(directory) as tx:
            control.stop(tx, "Status test complete")
        self.assertNotIn(b"@impl working", visible(b"Commands"))


class LiveBoard(HostCase):
    def test_follow_and_inspect(self):
        """Keep a real Lite terminal open while another process commits posts."""
        self.cli("plan", str(ROOT / "examples/smoke-plan.json"))
        directory, = store.runs(self.base)
        master, process, visible = self.terminal("swarm", "board", directory.name)
        visible(b"Waiting for the first post")
        with store.transaction(directory) as tx:
            board.post(tx, "impl", "review target")
            board.post(tx, "tests", "review followup")
        visible(b"review target")
        os.write(master, b"review\x1b[B")  # filter, then select the older post
        visible(b"review target")
        with store.transaction(directory) as tx:
            board.post(tx, "tests", "review newest")
            board.post(tx, "tests", "unrelated")
        self.assertNotIn(b"unrelated", visible(b"review newest"))
        os.write(master, b"\r")
        self.assertIn(b"#1 @impl [message] review target", visible(b"Browse posts"))
        with store.transaction(directory) as tx:
            for n in range(1, 43):
                board.post(tx, "impl", f"burst-{n}")
        visible(b"42 newer")
        os.write(master, b"\r")  # Back keeps the old page rather than losing the selection
        visible(b"review target")
        os.write(master, b"\x1b[1;5F")  # Ctrl+End returns to the latest post
        visible(b"burst-42")
        os.write(master, b"\x1b")
        visible(b"\x1b[?25h")  # Read through cursor restoration so the PTY can drain on exit.
        self.assertEqual(process.wait(timeout=5), 0)


class HostSmoke(HostCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.project, env=self.env, text=True).strip()

    def response(self, body):
        self.assertEqual(body["model"], "script")
        messages = body["messages"]
        if not body.get("tools"):
            self.assertIn(PLAN["goal"], messages[-1]["content"])
            self.assertTrue(self.release_plan.wait(10), "The CLI waited for the planner")
            return json.dumps(PLAN)
        member = self.member(body)
        tools = {t["function"]["name"] for t in body["tools"]}
        self.assertEqual("terminal" in tools, member != "coordinator")
        self.assertEqual("swarm_finish" in tools, member == "coordinator")
        self.assertEqual("swarm_land" in tools, member in ("impl", "tests"))
        done = [m["content"] for m in messages if m["role"] == "tool"]
        if not done:
            if member in ("impl", "tests"):
                self.overlap.wait(timeout=10)
            return [("read_board", {})]
        if member == "coordinator":
            self.assertIn("checks passed", done[0])
            return [("swarm_finish", {"summary": "Both addition cases passed."})]
        if member == "verifier":
            checks = "python3 -m unittest -v test_sum_pair && python3 -c 'from sum_pair import add; assert add(-2,-3)==-5'"
            if len(done) == 1:
                return [("terminal", {"command": checks + " && git rev-parse HEAD"})]
            if len(done) == 2:
                self.assertIn("OK", done[-1])
                artifact = re.search(r"\b[0-9a-f]{40,64}\b", done[-1])[0]
                text = f"@coordinator checks passed for {artifact} with {checks}"
                return [("post_message", {"kind": "result", "text": text})]
        elif len(done) == 1:
            file, source = self.files[member]
            command = f"printf '%s\\n' {shlex.quote(source)} > {file}"
            command += f" && git add {file} && git commit -m {member}"
            return [("terminal", {"command": command}), ("swarm_land", {})]
        elif len(done) == 3:
            self.assertRegex(done[-1], r"\b[0-9a-f]{40,64}\b")
            return [("post_message", {"text": f"@verifier check {self.files[member][0]} {done[-1]}"})]
        self.assertIn("Posted #", done[-1])
        return [("swarm_wait", {})]

    @unittest.skipUnless(shutil.which("git"), "Git required")
    def test_git_handoff(self):
        self.git("init", "-q", "-b", "main")
        original = self.project / "existing.txt"
        original.write_text("base\n")
        self.git("add", "existing.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "base")
        original.write_text("uncommitted\n")
        before = self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")
        self.overlap = threading.Barrier(2)
        self.release_plan = threading.Event()
        self.addCleanup(self.release_plan.set)
        self.files = {
            "impl": ("sum_pair.py", "def add(a, b): return a + b"),
            "tests": ("test_sum_pair.py", "import unittest\nfrom sum_pair import add\n"
                      "class Cases(unittest.TestCase):\n    def test_add(self):\n"
                      "        self.assertEqual(add(2, 3), 5)\n        self.assertEqual(add(-1, 1), 0)"),
        }
        launched = self.cli(PLAN["goal"])
        directory, = store.runs(self.base)
        self.assertIn(directory.name, launched)
        self.assertEqual(store.snapshot(directory)["phase"], "planning")
        self.assertFalse((directory / "work").exists())
        self.release_plan.set()  # The original process has exited. No second command starts this run.
        run = self.wait(directory, lambda s: s["phase"] in store.FINAL)
        self.assertEqual(run["phase"], "done", run["summary"])
        self.assertEqual(run["turns"], 4)
        self.assertIn("checks passed", self.cli("board", directory.name))
        result = self.cli("result", directory.name)
        self.assertIn(run["summary"], result)
        self.assertIn(run["output"], result)
        self.assertEqual(self.cli("result", directory.name), result)
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), before)
        self.assertEqual(original.read_text(), "uncommitted\n")
        self.assertEqual(self.git("rev-parse", run["branch"]), run["signoff"]["proof"]["revision"])
        for file, contents in self.files.values():
            self.assertEqual(self.git("show", run["branch"] + ":" + file), contents)
