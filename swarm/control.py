"""Run transitions. All functions here run under a single SQLite transaction."""

import hashlib
import re
import time

from . import board, workspace
from .store import ACTIVE, FINAL


def approve(tx):
    run = tx.run
    if run["phase"] != "planned":
        raise ValueError("Only a pending plan can be approved")
    run.update(phase="preparing", approved=time.time(), autonomous=True)
    tx.event("approved")


def initialize(tx, directory):
    run = tx.run
    if run["phase"] != "preparing":
        return
    workspace.setup(directory, run)
    now = time.time()
    run.update(phase="running", started=now, last_progress=now, last_work=now, summary="")
    if minutes := run["policy"].get("timeLimitMinutes"):
        run["deadline"] = now + 60 * minutes
    for name, m in run["members"].items():
        if m["role"] != "coordinator":
            # The verifier is briefed here, but need not spend tokens waiting for a handoff.
            board.post(tx, "system", m["brief"], "brief", [name], notify=m["role"] == "worker")
    board.post(tx, "system", "Started " + (run["branch"] or "private member folders"), "system")
    tx.event("started")


def park(tx, name, text=""):
    m = tx.run["members"][name]
    queued = m["wake"] > m["served"]
    m.update(state="queued" if queued else "waiting", started=0, token="", activity=text[:240],
             inflight=None, pid=None)
    for key in ("repairs", "alerts", "incident"):
        m.pop(key, None)
    tx.event("parked", name, queued=queued)


def hold(tx, name, reason):
    """An unreceipted action may have succeeded, even if the process died."""
    m = tx.run["members"][name]
    action = m["inflight"]
    if action and (action["tool"] not in ("terminal", "swarm_land") or action.get("dispatched") is False):
        m["inflight"] = None  # No independently committed effect to reconcile.
    state = "review" if m["inflight"] else "failed"
    m.update(state=state, token="", activity=reason, pid=None, held_at=time.time())
    m.pop("escalated", None)
    tx.event(state, name, reason=reason, action=m["inflight"])
    board.post(tx, "system", f"@{name} · {reason}", "alert", notify=False)


def stop(tx, reason, name=""):
    run = tx.run
    if run["phase"] in FINAL:
        return
    if name == "coordinator":
        raise ValueError("The coordinator is required. To stop the team use /swarm stop " + run["id"])
    run.pop("error", None)
    if name and (name not in run["members"] or run["phase"] != "running"):
        raise ValueError("Name a member of a running swarm")
    for key, m in run["members"].items():
        if not name or key == name:
            m.update(state="stopped", token="", activity=reason)
    if not name:
        run.update(phase="stopped", summary=reason, ended=time.time())
        run.pop("question", None)
    board.post(tx, "system", (f"@{name} " if name else "") + reason, "system", notify=False)
    tx.event("stopped", name or "system", reason=reason)


def pending(messages):
    """Call position in the last reply, independent of provider reuse of call IDs."""
    end = len(messages)
    while end and messages[end - 1]["role"] == "tool":
        end -= 1
    calls = messages[end - 1].get("tool_calls", []) if end else []
    return calls[len(messages) - end:]


def triage(tx, name, action, note="", *, evidence=False):
    run = tx.run
    if run["phase"] != "running" or name not in run["members"]:
        raise ValueError("Choose a member of a running swarm")
    m = run["members"][name]
    if m["state"] in ACTIVE:
        raise ValueError("Member still active. Post a message or stop this member first.")
    if name == "coordinator" and m["state"] == "stopped":
        run.pop("error", None)
    if m["inflight"]:
        if action != "resolve" or not note.strip():
            raise ValueError("Inspect the effect, then resolve with a description of its actual outcome")
        messages = tx.history(name)
        for index, call in enumerate(pending(messages)):
            source = "Recorded evidence" if evidence else "User inspected the effect"
            result = ("Interrupted. " + source + ": " + note if not index
                      else "Skipped after interruption. This call was not run.")
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        tx.save(name, messages)
        m["inflight"] = None
        m.pop("tested", None)
        run.pop("idle_rounds", None)
    elif action == "replace":
        # Archive before re-briefing. Preserve workspace, usage, journal and board.
        tx.event("archived", name, messages=tx.history(name))
        tx.save(name, [])
        m.update(cursor=0, served=0)
        m.pop("tested", None)
    elif action == "compact":
        m["compact"] = True
    elif action not in ("nudge", "deliver", "retry"):
        raise ValueError("Choose nudge, deliver, compact, retry, replace or resolve")
    # Do not silently run remaining calls after an operator changes direction.
    messages = tx.history(name)
    for call in pending(messages):
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": "Skipped during triage."})
    tx.save(name, messages)
    m.update(state="queued", started=0, activity=action, failures=0)
    m.pop("escalated", None)
    m.pop("held_at", None)
    run.pop("idle_alert", None)
    run["last_progress"] = time.time()
    board.post(tx, "system", f"@{name} · {action}. {note}".strip(), "system", [name])
    tx.event(action, name)


def account(run, name, usage):
    m, policy = run["members"][name], run["policy"]
    incoming = usage.get("prompt_tokens", usage.get("input_tokens"))
    outgoing = usage.get("completion_tokens", usage.get("output_tokens"))
    if any(type(n) is not int or n < 0 for n in (incoming, outgoing)):
        run["unknown_cost"] = True
        return
    m["input"] += incoming
    m["output"] += outgoing
    cost = (incoming * policy.get("inputUsdPerMillion", 0) + outgoing * policy.get("outputUsdPerMillion", 0)) / 1e6
    run["cost"] += cost
    run["reserve"] = max(run.get("reserve", 0), cost)


def budget_spent(run, active=0):
    budget = run["policy"].get("budgetUsd")
    return bool(budget and (run.get("unknown_cost") or run["cost"] + active * run.get("reserve", 0) >= budget))


def signoff(run, member, text, to):
    if member["role"] != "verifier":
        return None
    if "coordinator" not in board.mentions(text, run["members"]) and not (
        isinstance(to, list) and any(t in ("coordinator", "@coordinator") for t in to)
    ):
        raise ValueError("Address the verifier result to @coordinator")
    proof = member.get("tested")
    if not proof or proof["revision"] != workspace.evidence(run):
        raise ValueError("Run the checks successfully on the latest work first. Report failures as messages.")
    if run["git"] and not any(proof["revision"].startswith(s.lower()) for s in re.findall(
            r"(?<![a-fA-F0-9])[a-fA-F0-9]{7,64}(?![a-fA-F0-9])", text)):
        raise ValueError("Name the tested commit in the result, at least seven hex digits")
    return proof


def finish(tx, summary, blocker=""):
    run = tx.run
    if not isinstance(summary, str) or not summary.strip() or not isinstance(blocker, str):
        raise ValueError("Provide a summary and, if blocked, a reason")
    if run.get("question"):
        raise ValueError("Wait for the outstanding answer before finishing")
    if blocker.strip():
        if any(m.get("inflight") for n, m in run["members"].items() if n != "coordinator"):
            raise ValueError("Let the active commands finish and reconcile interrupted actions first.")
        stop(tx, "Blocked · " + blocker.strip() + "\n" + summary.strip())
        return
    coordinator = run["members"]["coordinator"]
    if coordinator["wake"] > coordinator["served"]:
        raise ValueError("There are new messages. Read the board before finishing.")
    busy = [f"@{name}" for name, m in run["members"].items()
            if name != "coordinator" and (m["state"] not in ("waiting", "stopped") or m["inflight"])]
    if busy:
        raise ValueError("Still active or unresolved: " + ", ".join(busy))
    if (deadline := run.get("deadline")) and deadline - time.time() > run["policy"]["warnMinutes"] * 60:
        raise ValueError("The timed run is not yet in its warning window")
    signed = run.get("signoff")
    if not signed or signed["proof"]["revision"] != workspace.evidence(run):
        raise ValueError("A verifier result covering the latest work is required")
    if run["members"][signed["from"]].get("tested") != signed["proof"]:
        raise ValueError("The verifier must sign off again after its latest check")
    run.update(phase="collecting", summary=summary.strip())
    tx.event("accepted", "coordinator", post=signed["seq"])


def collect(tx):
    run = tx.run
    if run["phase"] != "collecting":
        return
    try:
        if run["signoff"]["proof"]["revision"] != workspace.evidence(run):
            raise ValueError("The work changed after verification")
    except (RuntimeError, ValueError, OSError):
        if not run.get("autonomous") or run.get("refreshes", 0) >= 2:
            raise
        verifier = run.pop("signoff")["from"]
        run["members"][verifier].pop("tested", None)
        run.update(phase="running", summary="", refreshes=run.get("refreshes", 0) + 1)
        board.post(tx, "system", "The work changed before collection. Check the current deliverables again.",
                   "alert", [verifier, "coordinator"])
        tx.event("recheck", verifier)
        return
    output = workspace.collect(run)
    if run["signoff"]["proof"]["revision"] != workspace.evidence(run):
        raise ValueError("The work changed during collection")
    run.update(phase="done", output=output, ended=time.time())
    board.post(tx, "system", f"Verified · {output}\n{run['summary']}", "system", notify=False)
    tx.event("done")


def tool_status(tx, name, tool, arguments, ok):
    m = tx.run["members"][name]
    signature = hashlib.sha256(f"{tool} {arguments}".encode()).hexdigest()
    repeated = m.get("failures", 0) if m.get("signature") == signature else 0
    m.update(signature=signature, failures=0 if ok else repeated + 1, last_progress=time.time())
    if m["failures"] >= 3:
        hold(tx, name, f"Three identical {tool} failures. Try a different approach.")
