"""Read-only Lite dialogs for the Pi Swarm board and stall triage."""

from datetime import datetime
from pathlib import Path

from core import ui
from extensions import input as box

from . import board as posts
from . import store, view

PAGE = 40


async def _choose(title, run, choices):
    label = f"{title} · {run['id']}\n{view.compact(run)}\nType to filter · Enter to inspect · Esc to close"
    return await box.run(box.Box(label=view.clean(label), choices=choices, note="No matching entries"))


async def board(directory: Path):
    """Keep a stable page while browsing history, even when new posts arrive."""
    end = None
    while True:
        with store.transaction(directory, write=False) as tx:
            run = tx.run
            last = run["seq"] if end is None else end
            start = max(0, last - PAGE)
            page = {f"#{p['seq']}": p for p in reversed(tx.posts(start, last - start))}
        choices = []
        for number, post in page.items():
            stamp = datetime.fromtimestamp(post["ts"]).strftime("%H:%M")
            preview = view.flat(posts.line(post).removeprefix(number))
            choices.append((number, f"{stamp}  {preview[:240]}"))
        if start:
            choices.append(("Older", f"Through #{start}"))
        if last < run["seq"]:
            choices.append(("Newer", f"After #{last}"))
        choices.append(("Refresh", "Show latest posts" if page else "No posts yet"))
        choice = await _choose("Board", run, choices)
        if not choice:
            return
        if choice in page:
            post = page[choice]
            stamp = datetime.fromtimestamp(post["ts"]).isoformat(sep=" ", timespec="seconds")
            ui.write(view.clean(f"{run['id']} · {stamp}\n{posts.line(post)}"))
            if await box.run(box.Box(label="Board", choices=[("Back", "Browse posts"), ("Close", "")])) != "Back":
                return
            end = last
        elif choice == "Older":
            end = start
        elif choice == "Newer":
            end = min(last + PAGE, run["seq"])
        else:
            end = None


async def triage(directory: Path):
    """Show blocked members first. Selecting a member never starts work."""
    while True:
        run = store.snapshot(directory)
        priority = {"review": 0, "failed": 1, "working": 2}
        roster = sorted(run["members"].items(), key=lambda pair: priority.get(pair[1]["state"], 3))
        choices = []
        for name, member in roster:
            detail = f"{member['state']} · read through #{member['cursor']} · {member['activity'] or member['brief']}"
            choices.append((f"@{name}", view.flat(detail)[:240]))
        choices.append(("Refresh", "Check for changes"))
        choice = await _choose("Triage", run, choices)
        if not choice:
            return
        if choice == "Refresh":
            continue
        name = choice.removeprefix("@")
        with store.transaction(directory, write=False) as tx:
            detail = view.triage(tx, name)
        ui.write(f"{directory.name}\n{detail}")
        return
