"""Native /swarm, plan and inspection tools, and the Lite status line."""

import asyncio
import json
import os
import re
import sqlite3
from pathlib import Path

from core import config, kernel, paths, ui
from core.commands import command
from core.extensions import after
from extensions import agent, chat, llm, session, tools
from extensions import input as box
from extensions.statusline import Item

from ..swarm import board, control, host, plan, store, view, workspace

OPTIONS = {
    "plan": "Preview a JSON plan from a file",
    "start": "Approve a saved plan by its full id",
    "list": "List this project's runs",
    "status": "Show members, usage and recovery state",
    "board": "Follow the live message board",
    "post": "Send an instruction to the coordinator or address members",
    "triage": "Inspect activity and unconfirmed commands",
    "nudge": "Send a reminder to @member",
    "deliver": "Wake @member with unread posts",
    "compact": "Summarize @member's context and wake it",
    "replace": "Re-brief @member with its workspace and board",
    "retry": "Continue @member from a confirmed checkpoint",
    "resolve": "Record what happened after an interrupted command",
    "resume": "Reattach or restart an approved run",
    "stop": "Stop the run or @member and keep all files",
    "result": "Collect saved evidence and the output location",
    "help": "Show usage",
}
HELP = """Swarm
  /swarm <goal>                      Ask the current model to plan a team
  /swarm plan <file.json>            Preview a saved plan
  /swarm start <id>                  Approve background work and shell access
  /swarm list                        Find runs for this project
  /swarm board [id]                  Follow new posts and inspect handoffs
  /swarm status|result [id]          Inspect a run
  /swarm post [id] <text>            Send instructions
  /swarm triage [id] [@member]       Inspect a stalled member
  /swarm nudge|deliver|compact|retry|replace [id] @member
  /swarm resolve [id] @member <observed outcome>
  /swarm resume <id>                 Recover a supervisor or attach here
  /swarm stop [id] [@member]         Preserve the board, results and files"""
CHAT_KEY = "a0lite_swarms"
tray = ""
watcher = None


def saved_run():
    # Chats saved under the original plugin ID still point to the same run journal.
    return chat.meta.get(CHAT_KEY) or chat.meta.get("pi_swarm", "")


def base():
    root = workspace.discover(Path.cwd())["root"]
    return store.project(paths.HOME.resolve(), Path(root))


def catalog(root):
    return sorted((store.snapshot(d) for d in store.runs(root)), key=lambda r: r["created"], reverse=True)


def select(root, requested="", *, reading=False):
    if requested:
        return store.locate(root, requested)
    saved = saved_run()
    if saved and (root / saved).is_dir():
        return store.locate(root, saved)
    runs = catalog(root)
    if not runs:
        raise ValueError("No swarm here. Start with /swarm <goal>.")
    if len(runs) > 1 and not reading:
        raise ValueError("Choose a run id from /swarm list.")
    return store.locate(root, runs[0]["id"])


async def watch(directory):
    global tray
    while True:
        try:
            state = store.snapshot(directory)
            tray = view.compact(state)
            box.refresh()
            if state["phase"] in store.FINAL:
                ui.write(view.result(state, directory))
                return
            if state.get("error") or not store.live(directory):
                if state.get("error"):
                    ui.write(view.clean(state["error"]), error=True)
                tray += " · /swarm triage" if view.phase(state) in ("parked", "needs attention") else " · /swarm resume " + directory.name
                box.refresh()
                return
        except (ValueError, OSError, sqlite3.Error):
            tray = "◇ Swarm unavailable"
            return
        await asyncio.sleep(1)


def attach(directory):
    global watcher, tray
    if session.local() and chat.meta:
        if not chat.saved:
            chat.save()
        chat.update(CHAT_KEY, directory.name)
        if watcher:
            watcher.cancel()
        tray = ""
        if store.snapshot(directory)["phase"] not in store.FINAL | {"planned"}:
            watcher = chat.start(watch(directory))
        box.refresh()


def stage(raw, project):
    root = Path(project["root"])
    approved = plan.validate(raw, root)
    settings = config.load().get("swarm", {})
    files = []
    if override := config.started.get("A0_SWARM_MD"):
        files = [Path(f).expanduser() for f in override.split(os.pathsep)]
    elif paths.trust(root):
        for path in (root / ".a0lite/SWARM.md", root / "SWARM.md"):
            if path.is_file() and path.resolve().is_relative_to(root):
                files.append(path)
                break
    data = dict(approved, **project, policy=plan.policy(settings), prompts=plan.prompts(files),
                cwd=str(Path.cwd()), model=host.binding())
    return store.create(store.project(paths.HOME.resolve(), root), data)


async def propose(goal):
    if kernel.busy() or agent.working:
        raise ValueError("Wait for the current model turn to finish before planning a swarm.")
    project = workspace.discover(Path.cwd())
    prompt = plan.planning_prompt(goal, project["git"])
    try:
        async with asyncio.timeout(120):
            answer = await llm.complete([{"role": "user", "content": prompt}], lambda _: None, None)
    except TimeoutError:
        raise ValueError("Planner timed out. Check the model or use /swarm plan <file.json>.") from None
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", answer["content"].strip())
    try:
        raw = json.loads(text)
    except ValueError:
        raise ValueError("Planner returned invalid JSON. No run started. Use /swarm plan <file.json>.") from None
    if isinstance(raw, dict):
        raw["goal"] = goal
    return stage(raw, project)


async def start(directory):
    with store.transaction(directory) as tx:
        host.require_binding(tx.run)
        control.approve(tx)
    await host.ensure(directory)
    attach(directory)
    ui.write(f"Approved {directory.name}. Follow with /swarm status or /swarm board.")


async def preview(directory):
    ui.write(view.preview(store.snapshot(directory)))
    attach(directory)
    if box.asking():
        choice = await box.run(box.Box(label="Start this team?", choices=[
            ("start", "Approve the plan and run in the background"), ("keep", "Leave the plan pending")]))
        if choice == "start":
            await start(directory)


def _parse(root, verb, args):
    first, _, remaining = args.partition(" ")
    implicit = verb in ("post", "resolve", "stop", "triage", "nudge", "deliver", "compact", "retry", "replace")
    explicit = not implicit or (store.ID.fullmatch(first) and (root / first).is_dir())
    if verb in ("start", "resume") and not first:
        raise ValueError(f"Use /swarm {verb} <id> with an id from /swarm list")
    directory = select(root, first if explicit else "", reading=verb in ("board", "status", "result", "triage"))
    return directory, (remaining if explicit else args).strip()


def inspect(directory, verb, rest=""):
    with store.transaction(directory, write=False) as tx:
        if verb == "status":
            return view.status(tx.run, directory)
        if verb == "result":
            return view.result(tx.run, directory)
        if verb == "triage":
            return view.triage(tx, rest.removeprefix("@"))
        return view.posts(tx, int(rest or 0))


async def swarm(args):
    verb, _, tail = args.partition(" ")
    tail = tail.strip()
    if not verb or verb == "help":
        return ui.write(HELP)
    if verb == "plan":
        if not tail or not Path(tail).expanduser().is_file():
            raise ValueError("Use /swarm plan <file.json> with a readable plan file")
        return await preview(stage(config.read(Path(tail).expanduser()), workspace.discover(Path.cwd())))
    if verb not in OPTIONS:
        return await preview(await propose(args))
    root = base()
    if verb == "list":
        lines = [f"{r['id']}  {view.phase(r)}  {view.flat(r['goal'])[:90]}" for r in catalog(root)]
        return ui.write("\n".join(lines) or "No swarms in this project.")
    directory, rest = _parse(root, verb, tail)
    if verb in ("triage", "board") and box.asking() and not rest:
        from ..swarm import dialog
        return await (dialog.board if verb == "board" else dialog.triage)(directory)
    if verb in ("status", "result", "triage", "board"):
        return ui.write(inspect(directory, verb, rest))
    if session.captured.get() is not None:
        raise ValueError("Run swarm controls directly in your own session.")
    if verb == "start":
        if rest:
            raise ValueError("Use /swarm start <id>")
        return await start(directory)
    if verb == "resume":
        if rest:
            raise ValueError("Use /swarm resume <id>")
        if store.snapshot(directory)["phase"] == "planned":
            raise ValueError("This plan needs approval. Use /swarm start <id>.")
    else:
        target, _, note = rest.partition(" ")
        name = target.removeprefix("@")
        with store.transaction(directory) as tx:
            if verb == "stop":
                if note or target and (not target.startswith("@") or not name):
                    raise ValueError("Use /swarm stop [id] [@member]")
                control.stop(tx, "Stopped by user", name)
            elif verb == "post":
                if tx.run["phase"] != "running":
                    raise ValueError("Post only to a running swarm")
                if len(rest) > 12000:
                    raise ValueError("Shorten the message to 12000 characters")
                entry = board.post(tx, "user", rest)
            else:
                if name not in tx.run["members"] or not target.startswith("@"):
                    raise ValueError(f"Use /swarm {verb} [id] @member")
                if store.live(directory, name):
                    raise ValueError("Member process still active. Stop it and wait for it to exit first.")
                control.triage(tx, name, verb, note)
        if verb == "post":
            ui.write(f"Posted #{entry['seq']} to {directory.name}.")
    await host.ensure(directory)
    attach(directory)
    ui.write(inspect(directory, "status"))


if os.environ.get("A0_SWARM_RUN"):
    command("swarm-internal", "Swarm subprocess")(host.internal)
else:
    command("swarm", "Plan or follow an approved team", options=OPTIONS)(swarm)

    @after("extensions.statusline.items")
    def item(call):
        call.result["swarm"] = Item(tray, "Swarm")

    @after("core.kernel.start", order=900)
    def reconnect(call):
        global watcher
        if (name := saved_run()) and box.on_terminal():
            try:
                directory = store.locate(base(), name)
                if store.snapshot(directory)["phase"] not in store.FINAL | {"planned"}:
                    watcher = chat.start(watch(directory))
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                pass

    @tools.tool("swarm_plan", "Propose a team only when asked. Include workers and one verifier. "
                "Show the returned plan to the user for approval. Never run approval commands.", {
        "type": "object", "properties": {"id": {"type": "string"}, "goal": {"type": "string"},
        "members": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "role": {"type": "string", "enum": ["worker", "verifier"]},
            "brief": {"type": "string"}}, "required": ["id", "role", "brief"]}}},
        "required": ["id", "goal", "members"],
    })
    async def swarm_plan(id, goal, members):
        directory = stage(dict(id=id, goal=goal, members=members), workspace.discover(Path.cwd()))
        return view.preview(store.snapshot(directory))

    @tools.tool("swarm_status", "Read a saved swarm's status, board or result in this project.", {
        "type": "object", "properties": {"id": {"type": "string"},
        "view": {"type": "string", "enum": ["status", "board", "result"]}}})
    async def swarm_status(id="", view="status"):
        if view not in ("board", "status", "result"):
            raise ValueError("Use status, board or result")
        return inspect(select(base(), id, reading=True), view)
