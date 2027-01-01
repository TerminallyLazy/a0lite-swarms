"""One A0 Lite process per active turn, using the host's provider and tool dispatcher.

Lite's default agent batches tool calls concurrently and keeps their results after
the batch. Swarm instead checkpoints the assistant message first and runs its
tools in order. A receipt is durable before another tool is allowed to start.
"""

import asyncio
import inspect
import json
import os
import time
from pathlib import Path

from core.extensions import after, wrap
from extensions import agent, chat, compact, llm, terminal, tools

from . import control, effects, guard, host, member, orchestrator, plan, store, workspace

TEXT = {"type": "string"}
SCHEMAS = {
    "post_message": ({"text": TEXT, "kind": {"type": "string", "enum": ["message", "result"]},
                      "to": {"type": "array", "items": TEXT}, "ref": {"type": "integer"}}, ["text"]),
    "read_board": ({"after": {"type": "integer"}}, []),
    "swarm_wait": ({}, []),
    "swarm_land": ({}, []),
    "swarm_finish": ({"summary": TEXT, "blocker": TEXT}, ["summary"]),
    "swarm_manage": ({"action": {"type": "string", "enum": list(orchestrator.ACTIONS)},
                      "member": TEXT, "text": TEXT}, ["action"]),
    "terminal": ({"command": TEXT}, ["command"]),
}


def _validate(tool, args):
    fields, required = SCHEMAS[tool]
    if not isinstance(args, dict) or args.keys() - fields.keys() or any(key not in args for key in required):
        raise ValueError(f"Use {tool} with these fields: {', '.join(fields) or 'none'}")
    for key, value in args.items():
        if fields[key] == TEXT and not isinstance(value, str):
            raise ValueError(f"{key} must be text")


def _evidence(run):
    try:
        return workspace.evidence(run), ""
    except (RuntimeError, ValueError, OSError) as error:
        return "", str(error)


class Turn:
    def __init__(self, directory, name, token):
        self.directory, self.name, self.owner = directory, name, (name, token)
        self.run = store.snapshot(directory)
        self.m = self.run["members"][name]
        self.cwd = Path(self.m["path"])
        self.scratch = directory / "scratch" / name
        self.scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.scratch.resolve() != self.scratch or self.cwd.resolve() != self.cwd:
            raise RuntimeError("Unsafe working directory")
        self.limit = self.m["started"] + self.run["policy"]["turnSeconds"]
        if "deadline" in self.run:
            self.limit = min(self.limit, self.run["deadline"] + self.run["policy"]["finalMinutes"] * 60)
        self.verifier = self.m["role"] == "verifier"
        self.finished = False
        self.allowed = {"post_message", "read_board", "swarm_wait"}
        if self.m["role"] == "coordinator":
            self.allowed.update(("swarm_finish", "swarm_manage"))
        else:
            self.allowed.add("terminal")
            if not self.verifier and self.run["git"]:
                self.allowed.add("swarm_land")

    def tx(self):
        return store.transaction(self.directory, self.owner)

    def check_time(self):
        if time.time() >= self.limit:
            raise TimeoutError("Turn timed out")

    def bind(self):
        """The CLI loaded the original project's trusted extensions before we got here."""
        native = tools.list_tools().get("terminal")

        @after("extensions.agent.sections", order=10000)
        def sections(call):
            call.result["cwd"] = str(self.cwd)
            call.result["swarm"] = plan.render(self.run, self.name)

        @after("extensions.terminal.spawn", order=10000)
        def pin(call):
            argv, env = call.result
            call.result = argv, guard.environment(env, self.cwd, self.scratch, self.m["git_dir"])

        @wrap("extensions.terminal.create_shell")
        def in_workspace(call, proceed):
            # Only the forked PTY uses this cwd. Host config roots remain stable.
            original = Path.cwd()
            try:
                if self.cwd.resolve() != self.cwd:
                    raise ValueError("Workspace moved")
                os.chdir(self.cwd)
                return proceed()
            finally:
                os.chdir(original)

        async def run_terminal(command):
            guard.check(command, self.cwd, self.scratch, verifier=self.verifier)
            # Check both calls before a signature mismatch can look like a lost PTY result.
            resume = {"session": 0}
            start = dict(resume, command=command, reset=True)
            try:
                signature = inspect.signature(native.run)
                signature.bind(**start)
                signature.bind(**resume)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Incompatible Lite terminal: {exc}") from exc
            before, gap = _evidence(self.run) if self.verifier else ("", "")
            observation = effects.capture(self.run, self.name, command)
            # Fresh foreground sessions give every command a known working directory.
            with self.tx() as tx:
                self.check_time()
                action = tx.run["members"][self.name]["inflight"]
                if not action or action.get("invocation") != self.invocation or action["dispatched"]:
                    raise store.LostLease("Terminal call is no longer pending")
                action.update(dispatched=True, before=observation, runner=os.getpid())
                tx.event("dispatch_terminal", self.name, invocation=self.invocation, pid=os.getpid())
            self.dispatched = True
            previous = ""
            result = await native.run(**start)
            while isinstance(result, tools.Result) and result.ok is None:
                # Lite returns only newly received bytes on each wait. Drop its
                # trailing continuation hint while preserving bounded output.
                previous = tools.shorten(previous + result.text.rpartition("\n")[0] + "\n")
                result = await native.run(**resume)
            if previous and isinstance(result, tools.Result):
                result.text = tools.shorten(previous + result.text)
            if self.verifier and isinstance(result, tools.Result) and result.ok:
                after_revision, reason = _evidence(self.run)
                if before and before == after_revision:
                    self.tested = {"revision": before, "command": command, "at": time.time()}
                    result.text += f"\nChecked revision {before}"
                else:
                    result.text += f"\nCannot sign off yet. {gap or reason or 'Inputs changed.'}"
            return result

        def make_tool(key):
            fields, required = SCHEMAS[key]
            schema = {"type": "object", "properties": fields, "required": required, "additionalProperties": False}
            if key == "terminal":
                return tools.Tool(key, "Run one foreground Bash command in a fresh shell in your workspace. "
                                  "No background, interactive input or sleep.", schema, run_terminal)

            async def action(**args):
                _validate(key, args)
                with self.tx() as tx:
                    if key == "swarm_manage":
                        result = orchestrator.manage(tx, self.directory, **args)
                    else:
                        result = member.board_call(tx, self.name, key, args)
                    message = self.record(tx, result, True)
                    if key == "swarm_wait" or (key == "swarm_manage" and args["action"] == "ask"):
                        control.park(tx, self.name)
                    if key == "swarm_finish" and tx.run["phase"] == "collecting":
                        control.park(tx, self.name, "Collecting")
                    state = tx.run["members"][self.name]["state"]
                self.messages.append(message)
                self.recorded = True
                self.finished = state not in store.ACTIVE
                return result

            description = (orchestrator.COORDINATOR_HELP if key == "swarm_manage"
                           else plan.render(self.run, self.name, "tool: " + key))
            return tools.Tool(key, description, schema, action)

        if "terminal" in self.allowed and not native:
            raise RuntimeError("A0 Lite terminal is not available")
        self.tools = {key: make_tool(key) for key in sorted(self.allowed)}

        @after("extensions.tools.list_tools", order=10000)
        def limited(call):
            call.result = dict(self.tools)

    def record(self, tx, result, ok):
        m = tx.run["members"][self.name]
        if self.tested and ok:
            m["tested"] = self.tested
        message = member.receipt(tx, self.name, self.messages, self.call, tools.shorten(result), ok)
        if m["state"] in store.ACTIVE and (m["reads"] >= 3 or self.name == "coordinator" and m["writes"] >= 5):
            # Finish a multi-call reply with paired tool messages before parking.
            rest = control.pending([*self.messages, message])
            if rest:
                skipped = [{"role": "tool", "tool_call_id": c["id"], "content": "Turn limit reached."} for c in rest]
                tx.save(self.name, [*self.messages, message, *skipped])
            control.park(tx, self.name, "Parked at board limit")
        return message

    async def wait_command(self, action):
        """The runner owns the shell and saves its receipt even if this process dies."""
        child = host.launch(self.directory, self.run, *self.owner, invocation=action["invocation"])
        while child.poll() is None:
            await asyncio.sleep(.1)
        with store.transaction(self.directory, self.owner, write=False) as tx:
            history = tx.history(self.name)
            if (tx.run["members"][self.name]["inflight"] or len(history) != action["position"] + 1
                    or history[-1].get("tool_call_id") != self.call["id"]):
                raise RuntimeError("Terminal runner exited without a receipt")
            self.messages[:] = history

    async def command(self, invocation):
        """Read the one authorized call from the journal, never from argv or the environment."""
        with store.transaction(self.directory, self.owner, write=False) as tx:
            action = tx.run["members"][self.name]["inflight"]
            self.messages = tx.history(self.name)
            calls = control.pending(self.messages)
            if (not action or action.get("invocation") != invocation or action["dispatched"]
                    or action["position"] != len(self.messages) or not calls
                    or calls[0]["function"]["name"] != "terminal"):
                raise store.LostLease("This invocation has already been claimed")
        host.require_binding(self.run)
        self.bind()
        await self.invoke(calls[0], invocation=invocation)

    async def invoke(self, call, *, invocation=""):
        self.call, self.recorded, self.tested = call, False, None
        self.invocation = invocation
        self.dispatched = False
        function = call["function"]
        key = function["name"]
        if not invocation:
            with self.tx() as tx:
                action = member.intent(tx, self.name, call)
            if key == "terminal" and key in self.allowed:
                return await self.wait_command(action)
        try:
            if key not in self.allowed:
                raise ValueError("Unknown tool. Choose from " + ", ".join(sorted(self.allowed)))
            args = json.loads(function["arguments"] or "{}")
            _validate(key, args)
            if key == "swarm_wait" and len(control.pending(self.messages)) != 1:
                raise ValueError("Park only after the last action in your reply")
            alone = key == "swarm_finish" or (key == "swarm_manage" and args["action"] == "ask")
            if alone and (
                self.messages[-1]["role"] != "assistant" or len(self.messages[-1]["tool_calls"]) != 1
            ):
                raise ValueError("Call this tool alone")
            result = await tools.invoke(self.tools[key], args)
            if self.recorded:
                return
            if not isinstance(result, tools.Result):
                result = tools.Result(str(result))
        except (TypeError, ValueError, OSError, RuntimeError) as exc:
            if self.recorded:
                return
            if self.dispatched:
                # An exception after PTY dispatch is not evidence of failure.
                raise
            prefix = "Post not sent" if key == "post_message" else "Tool failed"
            result = tools.Result(f"{prefix}: {exc}", False)
        with self.tx() as tx:
            message = self.record(tx, result.text, result.ok is True)
            self.finished = tx.run["members"][self.name]["state"] not in store.ACTIVE
        self.messages.append(message)

    async def work(self):
        host.require_binding(self.run)
        self.bind()
        with self.tx() as tx:
            self.messages = member.begin(tx, self.name, agent.opening())
        agent.messages[:] = self.messages
        self.messages = agent.messages
        while not self.finished:
            self.check_time()
            if calls := control.pending(self.messages):
                await self.invoke(calls[0])
                continue
            with self.tx() as tx:
                m = tx.run["members"][self.name]
                if m["steps"] >= tx.run["policy"]["maxSteps"]:
                    control.hold(tx, self.name, "Step limit reached. Summarize progress and focus the next turn.")
                    return
                if control.budget_spent(tx.run):
                    control.stop(tx, "Cost limit reached or provider usage unavailable")
                    return
                compact_now = m.get("compact") or compact.size() >= compact.limits()["compact"]
            if compact_now and len(self.messages) > 2:
                await compact.compact()
                with self.tx() as tx:
                    control.account(tx.run, self.name, llm.usage)
                    tx.save(self.name, self.messages)
                    tx.run["members"][self.name].pop("compact", None)
                continue
            llm.usage.clear()
            response = await llm.complete(self.messages, lambda _: None, tools.schemas())
            agent.count(llm.usage)
            agent.keep(response)
            with self.tx() as tx:
                self.finished = member.remember(tx, self.name, self.messages, llm.usage)


async def execute(directory, name, token, invocation=""):
    """The member lock prevents duplicate workers across supervisor restarts."""
    with store.lease(directory, "command-" + invocation if invocation else name) as acquired:
        if not acquired:
            return 0
        try:
            with store.transaction(directory, (name, token), write=False):
                worker = Turn(directory, name, token)
                worker.check_time()
            task = asyncio.create_task(worker.command(invocation) if invocation else worker.work())
            try:
                while not task.done():
                    await asyncio.wait([task], timeout=.35)
                    if not task.done():
                        with store.transaction(directory, (name, token), write=False):
                            worker.check_time()
                await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        except store.LostLease:
            pass
        except Exception as exc:
            # Avoid showing provider bodies, headers and tool output on the board.
            reason = "Turn timed out" if isinstance(exc, TimeoutError) else f"{type(exc).__name__} during member turn"
            try:
                with store.transaction(directory, (name, token)) as tx:
                    control.hold(tx, name, reason + ". Check model settings, tools and workspace.")
            except store.LostLease:
                pass
            return 1
        finally:
            chat.end()
    return 0
