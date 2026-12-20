"""Roster-driven scheduling, stall monitoring and recovery of detached turns."""

import secrets
import time

from . import board, control, orchestrator, plan, store, workspace

START_GRACE = 15
MAX_RECOVERIES = 3


def _recover(tx, directory, now, exited):
    for name, m in tx.run["members"].items():
        if m["state"] not in store.ACTIVE:
            continue
        if m["state"] == "starting" and now - m["claim"] < START_GRACE and m["token"] not in exited:
            continue
        if store.live(directory, name) or store.executing(directory, m):
            continue
        if m["inflight"] and (m["inflight"]["tool"] not in {"terminal", "swarm_land"}
                              or m["inflight"].get("dispatched") is False):
            # A board effect and its reply share a transaction. A missing reply
            # therefore means no effect committed. A new terminal intent is
            # also safe to replay until the dispatch marker has been saved.
            m["inflight"] = None
        if m["inflight"]:
            control.hold(tx, name, "Interrupted tool. Inspect its effect before resolving.")
        elif m["recoveries"] >= MAX_RECOVERIES:
            control.hold(tx, name, "Member repeatedly exited without a checkpoint.")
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
    window = run["policy"]["stallSeconds"]
    managed = run.get("autonomous")
    for name, m in run["members"].items():
        if m["state"] == "working":
            quiet = now - max(m["last_progress"], m["started"])
            if quiet > window and m.get("alerted") != m["last_progress"]:
                m["alerted"] = m["last_progress"]
                recipients = ["coordinator"] if managed and name != "coordinator" else []
                board.post(tx, "system", f"@{name} appears stalled during {m['activity']}. "
                           "Inspect status and coordinate other work while the supervisor monitors it.",
                           "alert", recipients)
            if managed and quiet > 2 * window and not m["inflight"]:
                # Revoke ownership. No new turn may start until the old process
                # releases its lease. Leave a live shell command to finish.
                control.hold(tx, name, "No model progress for two stall windows")
        elif m["state"] == "waiting" and m["wake"] > m["served"]:
            m["state"] = "queued"
    if not managed or run.get("question") or run.get("signoff"):
        return
    # A stream of handoffs can keep everyone awake without advancing the goal.
    # Use lack of concrete work across the team, independent of its size.
    last_work = run.setdefault("last_work", now)
    if (run["last_progress"] > last_work and now - last_work > window
            and not any(m["inflight"] for m in run["members"].values())):
        if not run.get("stalled"):
            run["stalled"] = now
            board.post(tx, "system", "The board is active but work has stalled. Inspect each blocker, "
                       "assign a concrete next step and avoid repeating handoffs.", "alert", ["coordinator"])
        elif now - run["stalled"] > window:
            orchestrator.question(tx, "The team is exchanging messages without advancing the work. "
                                  "What decision or missing input would unblock it?", cause="progress")


def _paused(run, member):
    question = run.get("question")
    return bool(question and (member["role"] == "coordinator" or question["cause"] == "progress"))


def _idle(tx, now):
    run = tx.run
    policy = run["policy"]
    if any(m["state"] in store.ACTIVE or (m["state"] == "queued" and not _paused(run, m))
           for m in run["members"].values()):
        run.pop("idle_alert", None)
        return True
    if run.get("question"):
        return False
    if not run.get("autonomous") and any(m["state"] in ("review", "failed") for m in run["members"].values()):
        return False
    if run.get("deadline"):
        if (policy["keepGoing"] and now < run["deadline"] and now - run.get("nudged", 0) >= 60
                and run["members"]["coordinator"]["state"] == "waiting"):
            run["nudged"] = now
            text = plan.render(run, "coordinator", "keep-going")
            if text:
                board.post(tx, "system", text, "system", ["coordinator"])
                return True
        if not run.get("autonomous"):
            return True
    if run.get("autonomous"):
        return orchestrator.idle(tx, now)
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
    if run.get("autonomous"):
        orchestrator.intervene(tx, directory, now)
    policy, members = run["policy"], run["members"]
    active = sum(m["state"] in store.ACTIVE for m in members.values())
    launches = []
    # Oldest handoff first. A verifier needs the most recent combined deliverable.
    for name, m in sorted(members.items(), key=lambda pair: pair[1]["wake"]):
        if m["state"] != "queued" or now < m.get("repair_after", 0):
            continue
        if policy["maxActiveTurns"] is not None and active >= policy["maxActiveTurns"]:
            break
        if _paused(run, m):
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
            if policy["maxTurns"] is not None and run["turns"] >= policy["maxTurns"]:
                if not active:
                    control.stop(tx, "Turn limit reached")
                break
            try:
                workspace.prepare(run, name)
            except (RuntimeError, OSError, ValueError) as exc:
                control.hold(tx, name, f"Workspace not ready. {exc}")
                continue
            run["turns"] += 1
            m.update(turns=m["turns"] + 1, steps=0, started=now, served=m["wake"], recoveries=0,
                     prompted=False, reads=0, writes=0, last_page=None, last_progress=now)
        m.pop("repair_after", None)
        token = secrets.token_hex(16)
        m.update(state="starting", claim=now, token=token, activity="Starting")
        tx.event("dispatch", name, turn=m["turns"], recovery=m["recoveries"])
        launches.append((name, token))
        active += 1
    return launches, run["phase"] == "running" and _idle(tx, now)
