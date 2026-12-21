"""Read-only live status views. Drawing and typing use cached frames."""

import asyncio
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from core import ui
from extensions import chat, session
from extensions import input as box

from . import store, view

KEY = "a0lite_swarms_panel"
POLL_SECONDS = .5
PRIORITY = {"review": 0, "failed": 1, "working": 2, "starting": 3, "queued": 4}
COLORS = {"review": "warning", "failed": "error", "working": "success", "starting": "blue", "queued": "highlight"}


@dataclass(frozen=True)
class Frame:
    text: str
    summary: str
    usage: str
    members: tuple[tuple[str, str, str], ...]
    final: bool


def _read(directory):
    """Capture a consistent frame without claiming notifications or changing a board cursor."""
    store.locate(directory.parent, directory.name)
    with store.transaction(directory, write=False, timeout=.2) as tx:
        run = tx.run
        tokens, cost = view.usage(run)
        usage = f"{view.count(run['turns'], 'turn')} · {view.count(tokens, 'token')}"
        if cost:
            usage += " · " + cost
        members = []
        if run["phase"] != "planning":
            for name, member in run["members"].items():
                state = member["state"]
                # Keep prompts, paths, command arguments and free-form replies off the pinned display.
                label = state
                if state == "working":
                    tool = (member.get("inflight") or {}).get("tool")
                    label = tool if tool in {"terminal", "swarm_land", "read_board", "post_message", "swarm_manage"} else "working"
                members.append((name, state, label))
            members.sort(key=lambda row: PRIORITY.get(row[1], 5))
        # A supervisor can still append its checkout warning after the verdict.
        final = run["phase"] in store.FINAL and not view.supervised(directory)
        return Frame(view.status(run, directory), view.compact(run), usage, tuple(members), final)


class Display:
    def __init__(self, directory: Path):
        self.directory = directory
        self.frame = None
        self.unavailable = False
        self.offset = 0
        self.task = None

    async def update(self):
        try:
            frame = await asyncio.to_thread(_read, self.directory)
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            changed = not self.unavailable
            self.unavailable = True
            return changed
        changed = self.unavailable or frame != self.frame
        self.frame, self.unavailable = frame, False
        return changed

    async def watch(self):
        while not self.frame or not self.frame.final:
            if self.frame or self.unavailable:
                await asyncio.sleep(POLL_SECONDS)
            if await self.update():
                box.refresh()

    def key(self, menu, key):
        if key in ("escape", "cancel", "q", "enter"):
            menu.done = True
            menu.result = "once" if key == "enter" else None
        elif key in ("p", "P") and can_follow() and not self.unavailable and self.frame and not self.frame.final:
            menu.done, menu.result = True, "pin"
        elif key in ("home", "ctrl+home"):
            self.offset = 0
        elif key in ("end", "ctrl+end"):
            self.offset = len(self.frame.text) if self.frame else 0
        elif key in ("up", "down"):
            self.offset += 1 if key == "down" else -1
        return True

    def label(self, width, height):
        """Keep navigation visible and fit the host's keys-only dialog, including on resize."""
        frame = self.frame
        if self.unavailable or not frame:
            return box.cut("Status unavailable · Retrying · Esc close", width)
        # Lite reserves a cursor row for a line that fits exactly.
        width = max(1, width - 1)
        rows = box.layout(frame.text, width)
        room = max(1, height - 4)
        self.offset = max(0, min(self.offset, len(rows) - room))
        title = "Swarm status · " + ("Final" if frame.final else "Live")
        hints = ["Esc close"]
        if can_follow() and not frame.final:
            hints.append("P unpin" if self is _panel else "P pin")
        if len(rows) > room:
            title += f"   {self.offset + 1}–{self.offset + room}/{len(rows)}"
            hints.append("↑↓ scroll")
        hints.append("Enter snapshot")
        header = ui.paint(box.cut(title, width), "highlight", bold=True)
        footer = ui.paint(box.cut("   ".join(hints), width), "muted")
        visible = rows[self.offset:self.offset + room]
        colors = {"@" + name: COLORS.get(state, "muted") for name, state, _ in frame.members}
        for i, row in enumerate(visible):
            member, space, detail = row.partition(" ")
            if member in colors:
                visible[i] = ui.paint(member, colors[member]) + space + detail
        return "\n".join([header, *visible, footer])

    def panel(self, width, height):
        frame = self.frame
        if height < 1:
            return []
        if self.unavailable:
            return ["◇ Swarm status unavailable · Retrying"]
        if not frame or frame.final:
            return []
        name = self.directory.name
        # Keep the phase and active count visible even in a narrow split.
        summary = frame.summary
        if box.cells(name + summary) + 3 <= width:
            summary = "◇ " + name + "  " + summary.removeprefix("◇ ")
        rows = [ui.paint(summary, "highlight")]
        if box.cells(summary + frame.usage) + 3 <= width:
            rows[0] += "   " + ui.paint(frame.usage, "muted")
        elif height > 1:
            rows.append(ui.paint(frame.usage, "muted"))
        if height <= len(rows) or not frame.members:
            return rows
        # Pack only as many members as fit, prioritizing blocked and active ones.
        parts = []
        for i, (member, state, label) in enumerate(frame.members):
            left = len(frame.members) - i - 1
            text = ui.paint(f"@{member}", COLORS.get(state, "muted")) + " " + label
            suffix = f"   +{left} more" if left else ""
            if box.cells("   ".join([*parts, text]) + suffix) > width:
                if parts:
                    parts.append(f"+{left + 1} more")
                elif width >= len(suffix) + 5:
                    parts.append(box.cut(text + ui.CUT + suffix, width))
                break
            parts.append(text)
        return [*rows, "   ".join(parts)] if parts else rows


_panel = None


def in_terminal():
    # Lite 0.19 renamed the input-loop flag from running to interactive.
    return getattr(chat, "interactive", getattr(chat, "running", False)) and box.on_terminal()


def can_follow():
    return in_terminal() and bool(chat.meta) and session.captured.get() is None


def _replace(display):
    global _panel
    if _panel and _panel.task:
        _panel.task.cancel()
    _panel = display
    if display:
        display.task = chat.start(display.watch())
    box.refresh()


def _remember(value):
    chat.update(KEY, value)
    if value is not None and not chat.saved:
        chat.save()


def unpin():
    if not can_follow():
        raise ValueError("Use /swarm status unpin in the Lite chat that owns the panel.")
    _remember(None)
    _replace(None)


async def pin(root, directory=None, *, fixed=False, display=None):
    """An unnamed pin follows the next selected team. An explicit id stays on that run."""
    if not can_follow():
        raise ValueError("Use /swarm status pin in a Lite chat.")
    if directory and not display:
        display = Display(directory)
        await display.update()
    if display and display.frame and display.frame.final:
        if fixed:
            raise ValueError("This run has ended. Use /swarm result " + directory.name)
        display = None
    # A run discovered in this project may have no notification owner in this chat.
    _remember({"project": root.name, "id": directory.name if directory else "", "fixed": fixed})
    _replace(display)
    if not display:
        ui.write("Swarm status will appear above the status line when a team starts.")


def follow(directory):
    """Follow a new selection without changing a pin made for a specific run."""
    pref = chat.meta.get(KEY)
    if (can_follow() and isinstance(pref, dict) and pref.get("project") == directory.parent.name
            and not pref.get("fixed") and (not _panel or _panel.directory != directory)):
        _replace(Display(directory))


def restore(root, selected):
    pref = chat.meta.get(KEY)
    if not (can_follow() and isinstance(pref, dict) and pref.get("project") == root.name):
        return
    name = pref.get("id") if pref.get("fixed") else selected or pref.get("id")
    if name and isinstance(name, str):
        _replace(Display(store.locate(root, name)))


def covers(name):
    return bool(_panel and _panel.frame and not _panel.frame.final and _panel.directory.name == name)


def above(prompt):
    """Draw cached rows only in the normal chat prompt, ahead of Lite's own status line."""
    if not _panel or (_panel.frame and _panel.frame.final) or not box.window:
        return []
    if prompt.label or prompt.choices is not None or prompt.secret:
        return []
    # Yield room to an expanding draft, command completion menu and short terminals.
    room = box.window.lines - len(box.rows(prompt.text, prompt.width)) - 7
    if prompt.text.startswith("/"):
        room -= min(box.MENU_ROWS, len(box.completions(prompt)))
    return _panel.panel(prompt.width, min(3, room))


async def show(directory, *, fixed=False):
    """A temporary dialog and a matching persistent panel share one reader."""
    shared = _panel and _panel.directory == directory and not _panel.task.done()
    display = _panel if shared else Display(directory)
    if display is not _panel:
        await display.update()
    display.offset = 0
    menu = box.Box(label="Swarm status", keys_only=True, on_key=display.key)
    menu._extras[KEY] = display
    async with asyncio.TaskGroup() as tasks:
        watcher = None if display is _panel else tasks.create_task(display.watch())
        try:
            choice = await box.run(menu)
        finally:
            if watcher:
                watcher.cancel()
    if choice == "once" and display.frame and not display.unavailable:
        ui.write(display.frame.text)
    if choice == "pin":
        if display is _panel:
            unpin()
        else:
            await pin(directory.parent, directory, fixed=fixed, display=display)
