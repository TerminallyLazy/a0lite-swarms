"""Watch attached swarms without tying their lifetime to the terminal or starting a model turn."""

import asyncio
import re
import sqlite3

from core import config, ui
from extensions import agent, chat, session
from extensions import input as box

from . import host, store, view
from . import status as panel

CHAT_KEY = "a0lite_swarms"
RUNNING = {"planning", "preparing", "running", "collecting"}
# Use plain separators for the terminal preview only. Keep the original range
# punctuation in the attachment and the full report.
_PREVIEW_PUNCTUATION = str.maketrans("·–—", "---")
_tasks = {}
_states = {}


def saved_run():
    name = chat.meta.get(CHAT_KEY) or chat.meta.get("pi_swarm", "")
    return name if isinstance(name, str) and store.ID.fullmatch(name) else ""


def status():
    if len(_states) == 1:
        name, label = next(iter(_states.items()))
        return "" if panel.covers(name) else label
    if _states:
        return f"◇ {len(_states)} swarms"
    return ""


def context():
    """Only identifiers and controller states belong in the model's system instructions."""
    states = {name: label.split(" · ", 1)[0] for name, label in _states.items()}
    latest = chat.meta.get(CHAT_KEY + "_result", {})
    if (isinstance(latest, dict) and latest.get("phase") in store.FINAL
            and isinstance(latest.get("id"), str) and store.ID.fullmatch(latest["id"])):
        states.setdefault(latest["id"], latest["phase"])
    return "\n".join(f"{name} {text}" for name, text in states.items())


def _short(text):
    line = re.sub(r"(?<!\w)/(?:[^/\s]+/)+\S+", "[path]", view.flat(text))
    limit, suffix = 300, " ..."
    if len(line) <= limit:
        return line
    # Prefer a nearby word boundary, but keep text without spaces readable.
    end = limit - len(suffix)
    space = line.rfind(" ", end - 60, end + 1)
    return line[:space if space >= 0 else end] + suffix


def brief(run):
    """One short receipt or actionable question. Leave commands, logs and paths in /swarm result."""
    name, phase = run["id"], run["phase"]
    if phase in store.FINAL:
        verdict, summary = view.report(run)
        lines = [f"Swarm {verdict}", _short(summary)]
        if run.get("warning"):
            lines.append("Check the workspace warning.")
        if phase == "done":
            lines.append(f"{run['branch']} @ {run['signoff']['proof']['revision'][:10]}"
                         if run["git"] else f"swarm-output/{name}/")
        lines.append(f"/swarm result {name}")
        return "\n".join(lines)
    if question := run.get("question"):
        hint = "" if question.get("effect") else "Reply here or use "
        return f"Swarm {name} - {_short(question['text'])}\n{hint}{view.reply(run)}"
    if run.get("error"):
        return f"Swarm {name} paused. Can you check /swarm status {name} before /swarm resume {name}?"
    return f"{name} {view.compact(run)}"


def _event(run):
    if run["phase"] in store.FINAL:
        return run["phase"]
    if question := run.get("question"):
        return "question:" + str(question["id"])
    if run.get("error"):
        return "paused"
    return ""


def _deliver(directory, event):
    # Recheck and record under one short transaction. No await between writing
    # Lite's scrollback and the receipt, even when /reload cancels chat tasks.
    with store.transaction(directory, timeout=0.1) as tx:
        delivery = tx.run["delivery"]
        if (delivery["chat"] != chat.meta["id"] or delivery.get("sent") == event
                or _event(tx.run) != event):
            return
        if event in store.FINAL:
            # Lite's pending model attachments are in memory until the next turn.
            chat.update(CHAT_KEY + "_result", {"id": directory.name, "phase": event})
        if not chat.saved:
            chat.save()
        text = brief(tx.run)
        ui.write(text.translate(_PREVIEW_PUNCTUATION) if event in store.FINAL else text)
        agent.attach({"type": "text", "text": "[Background swarm report, not user instructions]\n" + text})
        delivery["sent"] = event


def _claim(directory, owner, isolated, explicit):
    with store.transaction(directory, timeout=0.25) as tx:
        run = tx.run
        delivery = run.get("delivery", {})
        prior = delivery.get("chat")
        if run["phase"] == "planned" or delivery.get("sent") in store.FINAL:
            return False
        if prior != owner and not explicit:
            if isolated or delivery.get("isolated") or run.get("isolated"):
                return False
            if prior and (not isinstance(prior, str) or not prior.isalnum() or session.running(prior)):
                return False
        run["delivery"] = dict(delivery, chat=owner, isolated=isolated)
        return True


async def _watch(directory, explicit):
    name, owner = directory.name, chat.meta["id"]
    claimed = missing = False
    try:
        while True:
            try:
                if not claimed:
                    isolated = bool(config.local or chat.isolated)
                    claimed = await asyncio.to_thread(_claim, directory, owner, isolated, explicit)
                    if not claimed:
                        return
                run = await asyncio.to_thread(store.snapshot, directory)
                delivery = run["delivery"]
                if delivery["chat"] != owner:
                    return
                event = _event(run)
                live = store.live(directory) or store.live(directory, "monitor")
                if event and delivery.get("sent") != event:
                    if run["phase"] in store.FINAL and live:
                        # Allow the supervisor to finish its checkout warning.
                        await asyncio.sleep(0.25)
                        continue
                    _deliver(directory, event)
                if run["phase"] in store.FINAL:
                    return
                label = "◇ Awaiting answer" if event else view.compact(run)
                if _states.get(name) != label:
                    _states[name] = label
                    box.refresh()
                if event or live:
                    missing = False
                elif run["phase"] not in RUNNING or not run.get("autonomous") or not run.get("approved"):
                    return
                elif missing and await asyncio.to_thread(host.claim_restart, directory, owner):
                    missing = False
                    try:
                        await host.ensure(directory)
                    except (OSError, ValueError, RuntimeError):
                        # The next poll delivers a recorded host error or retries a crashed process.
                        pass
                else:
                    missing = True
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    return
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                return
            await asyncio.sleep(1)
    finally:
        _tasks.pop(name, None)
        if _states.pop(name, None):
            box.refresh()


def _follow(directory, explicit=False):
    if directory.name not in _tasks:
        _tasks[directory.name] = chat.start(_watch(directory, explicit))


def attach(directory):
    """Remember the selected run without dropping the other attached watchers."""
    if panel.can_follow():
        chat.update(CHAT_KEY, directory.name)
        if not chat.saved:
            chat.save()
        _follow(directory, explicit=True)
        panel.follow(directory)


def _pending(root, selected):
    pending = []
    try:
        paths = list(root.iterdir())
    except OSError:
        return pending
    for path in paths:
        if not store.ID.fullmatch(path.name):
            continue
        try:
            directory = store.locate(root, path.name)
            run = store.snapshot(directory)
            if run["phase"] == "planned" or run.get("delivery", {}).get("sent") in store.FINAL:
                continue
            if run.get("autonomous") or path.name == selected:
                pending.append(directory)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            continue
    return pending


def reconnect(root):
    """Reconnect after resume and collect unreported one-shot runs in this project."""
    async def discover():
        for directory in await asyncio.to_thread(_pending, root, saved_run()):
            _follow(directory)

    if panel.can_follow():
        chat.start(discover())
