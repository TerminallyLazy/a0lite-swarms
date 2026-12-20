"""A0 Lite process boundary. Import only from within a loaded Lite plugin."""

import asyncio
import hashlib
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from core import config, paths
from extensions import llm

from . import board, control, orchestrator, planner, scheduler, store, workspace


def binding():
    provider, model = llm.current()
    route = hashlib.sha256(store.encode([provider.api, provider.url]).encode()).hexdigest()
    return {"provider": provider.name, "model": model, "route": route}


def require_binding(run):
    if run["model"] != binding():
        raise ValueError("The approved model or provider endpoint changed. Restore it or create a new plan.")


def launch(directory, run, member="", token="", *, invocation="", monitor=False):
    """Load plugins from the original trusted cwd, never a worker-generated checkout."""
    env = {k: v for k, v in config.started.items() if k != "A0LITE_SESSION" and not k.startswith("A0_SWARM_")}
    env.update(A0LITE_HOME=str(paths.HOME.resolve()), A0_SWARM_RUN=directory.name,
               A0_SWARM_MEMBER=member, A0_SWARM_TOKEN=token, A0_SWARM_INVOCATION=invocation)
    if monitor:
        env["A0_SWARM_MONITOR"] = "1"
    overrides = {key: run["model"][key] for key in ("provider", "model")}
    return subprocess.Popen(
        [sys.executable, "-I", str(paths.ROOT / "__main__.py"), "--config=" + store.encode(overrides), "swarm-internal"],
        cwd=run["cwd"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True, umask=0o077,
    )


def _ready(run):
    return (run["phase"] not in store.FINAL | {"planned"} and run.get("approved")
            and not run.get("error") and not run.get("question"))


async def ensure(directory):
    # An idle supervisor clears its registration atomically with the decision
    # to exit. A post arriving just after that decision must start a replacement.
    for _ in range(100):
        run = store.snapshot(directory)
        if not _ready(run):
            return
        live = store.live(directory)
        if live and run.get("supervisor"):
            return
        if not live and not store.live(directory, "monitor"):
            break
        await asyncio.sleep(.05)
    else:
        raise RuntimeError("Supervisor is still closing. Use /swarm resume.")
    try:
        process = launch(directory, run, monitor=bool(run.get("autonomous")))
    except OSError as exc:
        report_error(directory, f"Unable to start Lite ({exc.strerror}).")
        raise RuntimeError("Lite could not start the supervisor.") from exc
    # Reap the background process if the interactive parent stays open.
    threading.Thread(target=process.wait, daemon=True).start()
    # Detect exit before the plugin took ownership (e.g. disabled in the child).
    for _ in range(100):
        await asyncio.sleep(.05)
        current = store.snapshot(directory)
        if not _ready(current) or (store.live(directory) and current.get("supervisor")):
            return
        if process.returncode is not None:
            if process.returncode:
                message = store.snapshot(directory).get("error")
                raise RuntimeError(message or "Supervisor could not start. Check plugin discovery and provider settings.")
            return
    raise RuntimeError("Supervisor has not reported in yet. Inspect /swarm status before resuming.")


def report_error(directory, error):
    with store.transaction(directory) as tx:
        if tx.run["phase"] in store.FINAL:
            return
        tx.run["error"] = error
        prompt = error if error.endswith("?") else error + " What should change before another attempt?"
        orchestrator.question(tx, prompt, cause="host")


def claim_restart(directory, owner=""):
    """Bound unattended retries at a checkpoint, including across terminal reloads."""
    with store.transaction(directory, timeout=.25 if owner else 30) as tx:
        run = tx.run
        if owner and (run.get("delivery", {}).get("chat") != owner or store.live(directory, "monitor")):
            return False
        if not _ready(run) or not run.get("autonomous") or store.live(directory):
            return False
        point = [run["phase"], run["turns"]]
        previous = run.get("restarts", {})
        attempts = previous.get("attempts", 0) if previous.get("point") == point else 0
        if attempts >= 2:
            run["error"] = "The supervisor repeatedly exited at the same checkpoint."
            orchestrator.question(tx, "The supervisor repeatedly exited. Can you check Lite and confirm when to retry?",
                                  cause="host")
            return False
        run.update(restarts=dict(point=point, attempts=attempts + 1), supervisor=None)
        tx.event("supervisor_restart", attempt=attempts + 1)
        return True


async def monitor(directory):
    """A detached parent waits on the supervisor, even after the initiating CLI exits."""
    with store.lease(directory, "monitor") as acquired:
        if not acquired:
            return 0
        while True:
            run = store.snapshot(directory)
            if not _ready(run) or store.live(directory):
                return 0
            try:
                process = launch(directory, run)
                await asyncio.to_thread(process.wait)
            except OSError:
                pass  # The same retry budget applies if Lite could not fork.
            if not claim_restart(directory):
                return 0
            await asyncio.sleep(.5)


def _defer(directory, name, token, error):
    """A host under load can refuse a fork. Keep unrelated turns running."""
    with store.transaction(directory) as tx:
        m = tx.run["members"][name]
        if m["token"] != token or m["state"] != "starting":
            return
        attempts = m.get("spawn_failures", 0) + 1
        m.update(spawn_failures=attempts, token="", state="queued", activity="Waiting for host resources",
                 repair_after=time.time() + 2 ** min(5, attempts))
        tx.event("deferred", name, attempt=attempts, errno=error.errno)
        if attempts >= 4:
            control.hold(tx, name, f"Lite cannot start a member process ({error.strerror})")


async def supervise(directory):
    with store.lease(directory, "supervisor") as acquired:
        if not acquired:
            return 0
        children = {}
        try:
            with store.transaction(directory) as tx:
                if not _ready(tx.run):
                    return 0
                require_binding(tx.run)
                tx.run.pop("error", None)
                tx.run.update(supervisor=os.getpid())
                tx.event("supervisor", pid=os.getpid())
            if tx.run["phase"] == "planning":
                await planner.prepare(directory)
            while True:
                exited = {token for token, p in children.items() if p.poll() is not None}
                for token in exited:
                    del children[token]
                with store.transaction(directory) as tx:
                    launches, running = scheduler.tick(tx, directory, exited)
                    run = tx.run
                    if not running:
                        run["supervisor"] = None
                for name, token in launches:
                    try:
                        children[token] = launch(directory, run, name, token)
                    except OSError as exc:
                        _defer(directory, name, token, exc)
                if not running:
                    if run["phase"] in store.FINAL and run.get("checkout"):
                        warning = workspace.checkout_changes(run)
                        if warning:
                            with store.transaction(directory) as tx:
                                tx.run["warning"] = warning
                                board.post(tx, "system", warning, "alert", notify=False)
                    break
                await asyncio.sleep(.25 if children else 1)
        except Exception as exc:
            # Workspace setup and publication both have restart-safe receipts.
            # The monitor can retry a transient I/O failure before asking for help.
            if isinstance(exc, (OSError, sqlite3.OperationalError, RuntimeError)) and store.live(directory, "monitor"):
                state = store.snapshot(directory)
                retries = state.get("restarts", {})
                if (state["phase"] in ("preparing", "collecting") and _ready(state)
                        and (retries.get("point") != [state["phase"], state["turns"]] or retries["attempts"] < 2)):
                    return 1
            reason = str(exc)[:500] if isinstance(exc, (ValueError, RuntimeError, OSError)) else type(exc).__name__
            report_error(directory, f"Supervisor paused · {reason}")
            return 1
        finally:
            with store.transaction(directory) as tx:
                tx.run["supervisor"] = None
            # Reap only children of this process. Detached survivors poll for stop.
            for process in children.values():
                process.poll()
    return 0


async def internal(args):
    """Hidden command registered only in the plugin's subprocesses."""
    root = Path(workspace.discover(Path.cwd())["root"])
    directory = store.locate(store.project(paths.HOME.resolve(), root), os.environ["A0_SWARM_RUN"])
    run = store.snapshot(directory)
    if run["cwd"] != str(Path.cwd()) or run["root"] != str(root):
        raise ValueError("The approved project moved")
    if os.environ.get("A0_SWARM_MONITOR"):
        return await monitor(directory)
    if name := os.environ["A0_SWARM_MEMBER"]:
        from .worker import execute
        return await execute(directory, name, os.environ["A0_SWARM_TOKEN"], os.environ.get("A0_SWARM_INVOCATION", ""))
    return await supervise(directory)
