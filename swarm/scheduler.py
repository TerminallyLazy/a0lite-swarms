"""Bounded admission, stall monitoring and restart recovery, ported from Pi's controller."""

import secrets
import time

from . import board, control, plan, store, workspace

START_GRACE = 15
MAX_RECOVERIES = 3


def _recover(tx, directory, now, exited):
    for name, m in tx.run["members"].items():
        if m["state"] not in store.ACTIVE:
            continue
        if m["state"] == "starting" and now - m["claim"] < START_GRACE and m["token"] not in exited:
            continue
        if store.live(directory, name):
            continue
        if m["inflight"] and m["inflight"]["tool"] not in {"terminal", "swarm_land"}:
            # A board effect and its reply share a transaction. A missing reply
            # therefore means no effect committed, even for post_message.
            m["inflight"] = None
        if m["inflight"]:
            control.hold(tx, name, "Interrupted tool. Inspect its effect before resolving.")
        elif m["recoveries"] >= MAX_RECOVERIES:
            control.hold(tx, name, "Automatic recovery limit reached. Check the host and retry.")
        else:
            # A process which starts late cannot proceed with the revoked token.
            m.update(state="queued", token="", pid=None, recoveries=m["recoveries"] + 1)
            tx.event("recovered", name, turn=m["turns"], count=m["recoveries"])
            board.post(tx, "system", f"Recovering @{name} from its saved checkpoint.", "system", notify=False)


def _clock(tx, now):
    run = tx.run
    deadline = run.get("deadline")
    if not deadline:
        return
    policy = run["policy"]
    left = (deadline - now) / 60
    if left <= -policy["finalMinutes"]:
        control.stop(tx, "Time limit and final round elapsed")
        return
    section = "final" if left <= 0 else "time-warning" if left <= policy["warnMinutes"] else ""
    if section and not run.get(section):
        run[section] = True
        text = plan.render(run, "coordinator", section, minutes=max(0, left))
        if text:
            board.post(tx, "system", text, "system", list(run["members"]))


def _monitor(tx, now):
    run = tx.run
    for name, m in run["members"].items():
        if m["state"] in store.ACTIVE:
            if now - max(m["last_progress"], m["started"]) > run["policy"]["stallSeconds"]:
                if m.get("alerted") != m["last_progress"]:
                    m["alerted"] = m["last_progress"]
                    board.post(tx, "system", f"@{name} appears stalled during {m['activity']}.", "alert", notify=False)
        elif m["state"] == "waiting" and m["wake"] > m["served"]:
            m["state"] = "queued"


def _idle(tx, now):
    run = tx.run
    policy = run["policy"]
    if any(m["state"] in store.ACTIVE | {"queued"} for m in run["members"].values()):
        run.pop("idle_alert", None)
        return True
    if any(m["state"] in ("review", "failed") for m in run["members"].values()):
        return False
    if run.get("deadline"):
        if (policy["keepGoing"] and now < run["deadline"] and now - run.get("nudged", 0) >= 60
                and run["members"]["coordinator"]["state"] == "waiting"):
            run["nudged"] = now
            text = plan.render(run, "coordinator", "keep-going")
            if text:
                board.post(tx, "system", text, "system", ["coordinator"])
        return True
    if not run.get("idle_alert"):
        run["idle_alert"] = True
        board.post(tx, "system", "All members parked. Post a handoff or use /swarm triage.", "alert", notify=False)
    return False


def tick(tx, directory, exited=(), now=None):
    """Reserve each launch before handing its token to an OS process."""
    now = time.time() if now is None else now
    run = tx.run
    if run["phase"] == "preparing":
        control.initialize(tx, directory)
    if run["phase"] == "collecting":
        control.collect(tx)
    if run["phase"] != "running":
        return [], False
    _recover(tx, directory, now, exited)
    _clock(tx, now)
    if run["phase"] != "running":
        return [], False
    _monitor(tx, now)
    policy, members = run["policy"], run["members"]
    active = sum(m["state"] in store.ACTIVE for m in members.values())
    launches = []
    # Oldest handoff first. A verifier needs the most recent combined deliverable.
    for name, m in sorted(members.items(), key=lambda pair: pair[1]["wake"]):
        if m["state"] != "queued" or active >= policy["maxActiveTurns"]:
            continue
        if m["role"] == "verifier" and any(
            other["role"] == "worker" and other["state"] in store.ACTIVE | {"queued"}
            for other in members.values()
        ):
            continue
        if m["role"] == "coordinator" and run.get("signoff") and any(
            other["role"] == "verifier" and other["state"] in store.ACTIVE for other in members.values()
        ):
            continue
        if control.budget_spent(run, active):
            if not active:
                control.stop(tx, "Cost limit reached or provider usage unavailable")
            break
        if store.live(directory, name):
            continue
        if not m["started"]:
            if run["turns"] >= policy["maxTurns"]:
                if not active:
                    control.stop(tx, "Turn limit reached")
                break
            try:
                workspace.prepare(run, name)
            except (RuntimeError, OSError, ValueError) as exc:
                control.hold(tx, name, f"Workspace not ready. {exc}")
                continue
            run["turns"] += 1
            m.update(turns=m["turns"] + 1, steps=0, started=now, served=m["wake"],
                     prompted=False, reads=0, writes=0, last_page=None, last_progress=now)
        token = secrets.token_hex(16)
        m.update(state="starting", claim=now, token=token, activity="Starting")
        tx.event("dispatch", name, turn=m["turns"], recovery=m["recoveries"])
        launches.append((name, token))
        active += 1
    return launches, run["phase"] == "running" and _idle(tx, now)
