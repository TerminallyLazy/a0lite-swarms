"""A0 Lite process boundary. Import only from within a loaded Lite plugin."""

import asyncio
import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path

from core import config, paths
from extensions import llm

from . import board, scheduler, store, workspace


def binding():
    provider, model = llm.current()
    route = hashlib.sha256(store.encode([provider.api, provider.url]).encode()).hexdigest()
    return {"provider": provider.name, "model": model, "route": route}


def require_binding(run):
    if run["model"] != binding():
        raise ValueError("The approved model or provider endpoint changed. Restore it or create a new plan.")


def launch(directory, run, member="", token=""):
    """Load plugins from the original trusted cwd, never a worker-generated checkout."""
    env = {k: v for k, v in config.started.items() if k != "A0LITE_SESSION" and not k.startswith("A0_SWARM_")}
    env.update(A0LITE_HOME=str(paths.HOME.resolve()), A0_SWARM_RUN=directory.name,
               A0_SWARM_MEMBER=member, A0_SWARM_TOKEN=token)
    overrides = {key: run["model"][key] for key in ("provider", "model")}
    return subprocess.Popen(
        [sys.executable, "-I", str(paths.ROOT / "__main__.py"), "--config=" + store.encode(overrides), "swarm-internal"],
        cwd=run["cwd"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True, umask=0o077,
    )


async def ensure(directory):
    run = store.snapshot(directory)
    if run["phase"] in store.FINAL or run["phase"] == "planned":
        return
    # An idle supervisor clears its registration atomically with the decision
    # to exit. A post arriving just after that decision must start a replacement.
    for _ in range(100):
        if not store.live(directory):
            break
        if store.snapshot(directory).get("supervisor"):
            return
        await asyncio.sleep(.05)
    else:
        raise RuntimeError("Supervisor is still closing. Use /swarm resume.")
    process = launch(directory, run)
    # Reap the background process if the interactive parent stays open.
    threading.Thread(target=process.wait, daemon=True).start()
    # Detect exit before the plugin took ownership (e.g. disabled in the child).
    for _ in range(100):
        await asyncio.sleep(.05)
        if store.live(directory) and store.snapshot(directory).get("supervisor"):
            return
        if process.returncode is not None:
            if process.returncode:
                message = store.snapshot(directory).get("error")
                raise RuntimeError(message or "Supervisor could not start. Check plugin discovery and provider settings.")
            return
    raise RuntimeError("Supervisor has not reported in yet. Inspect /swarm status before resuming.")


def report_error(directory, error):
    with store.transaction(directory) as tx:
        tx.run["error"] = error
        board.post(tx, "system", error, "alert", notify=False)


async def supervise(directory):
    with store.lease(directory, "supervisor") as acquired:
        if not acquired:
            return 0
        children = {}
        try:
            with store.transaction(directory) as tx:
                require_binding(tx.run)
                tx.run.pop("error", None)
                tx.run.update(supervisor=os.getpid())
                tx.event("supervisor", pid=os.getpid())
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
                    children[token] = launch(directory, run, name, token)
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
            report_error(directory, f"Supervisor paused · {str(exc)[:500]}. Inspect the run before /swarm resume.")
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
    if name := os.environ["A0_SWARM_MEMBER"]:
        from .worker import execute
        return await execute(directory, name, os.environ["A0_SWARM_TOKEN"])
    return await supervise(directory)
