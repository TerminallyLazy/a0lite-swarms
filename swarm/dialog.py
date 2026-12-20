"""Read-only Lite dialogs for the live swarm board and stall triage."""

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

from core import ui
from extensions import input as box

from . import board as posts
from . import store, view

PAGE = 40
POLL_SECONDS = 0.5


def _summary(run):
    return "\n".join(filter(None, (view.compact(run), view.reply(run))))


async def _choose(title, run, choices):
    label = f"{title} · {run['id']}\n{_summary(run)}\nType to filter · Enter to inspect · Esc to close"
    return await box.run(box.Box(label=view.clean(label), choices=choices, note="No matching entries"))


def _read_page(directory, end, shown):
    """Read one consistent frame. Posts are append-only, so unchanged pages cost no post reads."""
    with store.transaction(directory, write=False, timeout=0.25) as tx:
        total = tx.run["seq"]
        last = total if end is None else min(end, total)
        page = None
        if last != shown:
            start = max(0, last - PAGE)
            page = {f"#{p['seq']}": p for p in reversed(tx.posts(start, last - start))}
        return _summary(tx.run), total, last, page


def _select(menu, name):
    """Lite indexes the filtered choices, so restore the post by its sequence number."""
    menu.pick = next((i for i, (key, _) in enumerate(box.completions(menu)) if key == name), None)


class _Board:
    def __init__(self, directory):
        self.directory = directory
        self.end = None  # None follows the latest page. An integer pins a page of history.
        self.last = self.total = 0
        self.page = {}
        self.query = ""

    def choices(self):
        rows = []
        for number, post in self.page.items():
            stamp = datetime.fromtimestamp(post["ts"]).strftime("%H:%M")
            preview = view.flat(posts.line(post).removeprefix(number))
            rows.append((number, f"{stamp}  {preview[:240]}"))
        if self.last > PAGE:
            rows.append(("Older", f"Through #{self.last - PAGE}"))
        if self.last < self.total:
            rows.append(("Newer", f"After #{self.last}"))
        rows.append(("Latest", "Follow new posts" if rows else "Waiting for the first post"))
        return rows

    def key(self, menu, key):
        if key == "enter":
            self.query = menu.text  # Lite replaces the text with the chosen row on submission.
        if key == "ctrl+end":
            menu.result, menu.done = "Latest", True
            return True
        return False

    async def update(self, menu, detail):
        end = self.last if detail else self.end
        try:
            summary, total, last, page = await asyncio.to_thread(_read_page, self.directory, end, self.last)
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            menu.label = "Board temporarily unavailable · Retrying · Esc to close"
            return
        if menu.done:
            return
        previous = self.total
        self.total = total
        if not detail and (page is not None or total != previous):
            # An untouched first row follows the newest match. Explicit navigation
            # keeps its target, even when a burst would push it off the page.
            selected = box.completions(menu)[menu.pick][0] if menu.pick is not None else None
            if page is not None:
                if selected in self.page and selected not in page:
                    self.end = self.last
                else:
                    self.page, self.last = page, last
            menu.choices = self.choices()
            _select(menu, selected)
        newer = self.total - self.last
        mode = f"{newer} newer" if newer else "Live"
        label = f"Board · {self.directory.name} · {mode}\n{summary}"
        if not detail:
            label += "\nType to filter · Enter to inspect · Ctrl+End latest · Esc close"
        menu.label = view.clean(label)

    async def follow(self, menu, detail):
        while not menu.done:
            await asyncio.sleep(POLL_SECONDS)
            before = menu.label, menu.choices
            await self.update(menu, detail)
            if not menu.done and before != (menu.label, menu.choices):
                box.refresh()

    async def choose(self, menu, *, detail=False):
        await self.update(menu, detail)
        async with asyncio.TaskGroup() as tasks:
            listener = tasks.create_task(self.follow(menu, detail))
            try:
                return await box.run(menu)
            finally:
                listener.cancel()


async def board(directory: Path):
    board = _Board(directory)
    selected = None
    while True:
        menu = box.Box(choices=board.choices(), note="No matching entries", on_key=board.key)
        menu.reset(board.query)
        _select(menu, selected)
        choice = await board.choose(menu)
        if not choice:
            return
        if choice in board.page:
            post = board.page[choice]
            stamp = datetime.fromtimestamp(post["ts"]).isoformat(sep=" ", timespec="seconds")
            ui.write(view.clean(f"{directory.name} · {stamp}\n{posts.line(post)}"))
            detail = box.Box(choices=[("Back", "Browse posts"), ("Latest", "Follow new posts"), ("Close", "")])
            action = await board.choose(detail, detail=True)
            if action == "Back":
                selected = choice
                continue
            if action != "Latest":
                return
        selected = None
        board.query = ""
        if choice == "Older":
            board.end = board.last - PAGE
        elif choice == "Newer" and board.last + PAGE < board.total:
            board.end = board.last + PAGE
        else:
            board.end = None


async def triage(directory: Path):
    """Show blocked members first. Selecting a member never starts work."""
    while True:
        run = store.snapshot(directory)
        if run["phase"] == "planning":
            ui.write(view.status(run, directory))
            return
        priority = {"review": 0, "failed": 1, "working": 2}
        target = run.get("question", {}).get("member")
        roster = sorted(run["members"].items(), key=lambda pair: (pair[0] != target, priority.get(pair[1]["state"], 3)))
        choices = [(f"@{name}", view.activity(member)[:240]) for name, member in roster]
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
