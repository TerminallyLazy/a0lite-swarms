"""Project-bound interventions shared by Lite, the background coordinator and the operator.

All decisions run inside the journal transaction. Only the scheduler grants a member
a turn. A model's description of a side effect is never evidence that it happened.
"""

import json
import secrets
import time

from . import board, control, effects, store, view, workspace

ACTIONS = ("status", "triage", "nudge", "deliver", "retry", "compact", "replace", "resolve", "ask")
COORDINATOR_HELP = (
    "Manage this team in the background. Use status or triage (optional member), nudge with text, "
    "deliver unread work, retry after a known failure, compact, or replace a stuck conversation. "
    "Use resolve to recheck actual evidence of an interrupted action. Never invent a result. Use ask alone with one "
    "specific question in text only when the user's decision is essential. Send routine instructions "
    "via post_message with @mentions. Leave stopped members alone."
)


def question(tx, text, member="", *, effect=False, cause="decision"):
    run = tx.run
    if run.get("question") or run["phase"] in store.FINAL:
        return
    text = view.flat(text)[:600]
    if not text:
        raise ValueError("Supply one concrete question")
    run["question"] = dict(id=secrets.token_hex(8), text=text, member=member, effect=effect, cause=cause)
    tx.event("question", member or "coordinator", id=run["question"]["id"], cause=cause)
    board.post(tx, "system", text, "question", notify=False)


def _clear_question(tx):
    q = tx.run.pop("question", None)
    if q:
        tx.event("answered", id=q["id"])
    tx.run.pop("error", None)
    tx.run.pop("idle_alert", None)
    tx.run.pop("idle_rounds", None)
    tx.run.pop("stalled", None)
    tx.run["last_work"] = time.time()
    tx.run.pop("restarts", None)


def resume(tx):
    run = tx.run
    if run["phase"] == "planned":
        raise ValueError("This plan needs /swarm start " + run["id"])
    if run["phase"] in store.FINAL:
        return
    if run.get("question") and run["question"].get("cause") not in ("host", "progress"):
        raise ValueError("Answer the pending question first. See /swarm status " + run["id"])
    run["autonomous"] = True
    _clear_question(tx)
    if run["phase"] == "planning":
        run.pop("planning_attempts", None)
    for m in run["members"].values():
        if m["state"] == "failed":
            m.pop("escalated", None)
            m.pop("repairs", None)
            m.pop("alerts", None)
    tx.event("resumed")


def answer(tx, text, *, agent=False):
    run = tx.run
    q = run.get("question")
    if not q or not isinstance(text, str) or not text.strip() or len(text) > 12000:
        raise ValueError("A pending question and a nonempty reply are required")
    if q.get("effect"):
        raise ValueError("This requires an observed outcome. Use /swarm resolve " + run["id"] + " @" + q["member"] + " <outcome>")
    _clear_question(tx)
    if run["phase"] == "planning":
        run["clarification"] = text
        run.pop("planning_attempts", None)
    target = q.get("member")
    recipients = ["coordinator"]
    if target and target != "coordinator" and run["members"][target]["state"] not in {"stopped", "review"}:
        recipients.append(target)
    for name in recipients:
        m = run["members"][name]
        if m["state"] == "failed":
            m.pop("escalated", None)
            m.pop("repairs", None)
            m.pop("alerts", None)
    label = "Lite relayed the answer" if agent else "User answered"
    board.post(tx, "system", f"{label}: {text}", "answer", recipients)
    return "Answer delivered."


def post(tx, text, *, agent=False):
    if tx.run["phase"] != "running":
        raise ValueError("Post only to a running swarm")
    if not text.strip() or len(text) > 12000:
        raise ValueError("Post between 1 and 12000 characters")
    if agent:
        targets = board.mentions(text, tx.run["members"]) or ["coordinator"]
        entry = board.post(tx, "system", "Lite · " + text, "instruction", targets)
    else:
        entry = board.post(tx, "user", text)
        tx.run.pop("idle_rounds", None)
    return f"Posted #{entry['seq']} to {tx.run['id']}."


def reconcile(tx, name):
    """Resolve only actions with local proof. Leave genuinely uncertain effects held."""
    run = tx.run
    member = run["members"][name]
    action = member.get("inflight")
    if not action or member["state"] != "review":
        return False
    prior = action.get("observation")
    note = ""
    if action["tool"] == "swarm_land" and run["git"]:
        if revision := workspace.landed_revision(run, name):
            member["landed"] = revision
            note = f"Your latest commit is landed on {run['branch']} at {revision}. Send the handoff."
    elif action["tool"] == "terminal":
        pending = control.pending(tx.history(name))
        if pending and pending[0]["function"]["name"] == "terminal":
            args = json.loads(pending[0]["function"]["arguments"])
            verified, observed = effects.inspect(run, name, args["command"], action.get("before", {}))
            if verified:
                note = observed + " Continue from the observed state. Do not replay the interrupted command."
            else:
                action["observation"] = observed
    if note:
        control.triage(tx, name, "resolve", note, evidence=True)
        tx.event("reconciled", name, tool=action["tool"], evidence=note)
        q = run.get("question", {})
        if q.get("member") == name and q.get("effect"):
            _clear_question(tx)
        return True
    if prior != action.get("observation"):
        tx.event("inspected", name, observation=action["observation"])
    return False


def observed(tx, name, text):
    """A direct CLI report is reserved for outcomes beyond what Lite can verify."""
    control.triage(tx, name, "resolve", text)
    q = tx.run.get("question", {})
    if q.get("member") == name and q.get("effect"):
        _clear_question(tx)


def manage(tx, directory, action, member="", text="", *, actor="coordinator"):
    """Coordinator and parent agent control. No model can forge a manual resolution."""
    run = tx.run
    if not all(isinstance(v, str) for v in (action, member, text)) or len(text) > 12000:
        raise ValueError("Use strings for action, member and text (up to 12000 characters)")
    name = member.removeprefix("@").lower()
    if name and name not in run["members"]:
        raise ValueError("Unknown member. Read status for the roster.")
    if action == "status":
        return view.status(run, directory)
    if action == "triage":
        return view.triage(tx, name, agent=True)
    if run["phase"] != "running" or not run.get("approved"):
        raise ValueError("Choose a running team")
    if action == "ask":
        if actor != "coordinator":
            raise ValueError("Only the background coordinator can ask a new question")
        if run.get("question"):
            raise ValueError("A question is already waiting for an answer")
        effect = bool(name and run["members"][name]["state"] == "review")
        if effect:
            if store.live(directory, name) or store.executing(directory, run["members"][name]):
                raise ValueError("The command runner is still active. Wait for its result.")
            if reconcile(tx, name):
                return f"Recorded evidence resolved @{name}. No question was necessary."
        question(tx, text, name, effect=effect)
        return "Question saved. Wait for the answer."
    if not name or action not in ACTIONS:
        raise ValueError("Use a valid action and the member id from status")
    m = run["members"][name]
    if m["state"] == "stopped":
        raise ValueError("This member was explicitly stopped")
    if m["state"] in store.ACTIVE or store.live(directory, name) or store.executing(directory, m):
        raise ValueError("Member is active. Send an @mention on the board instead.")
    if action == "resolve":
        if not reconcile(tx, name):
            detail = (m.get("inflight") or {}).get("observation", "")
            return f"No conclusive recorded outcome. {detail} Do not guess or repeat this action."
    else:
        if m["state"] == "queued":
            raise ValueError("Already queued. Use a board message to add instructions.")
        if m.get("inflight"):
            raise ValueError("An unresolved effect must be reconciled first")
        control.triage(tx, name, action, text)
    tx.event("managed", actor, target=name, action=action)
    return f"@{name} queued · {action}."


def intervene(tx, directory, now):
    """Repair transient failures, otherwise bring a concrete incident to the coordinator."""
    run = tx.run
    for name, m in run["members"].items():
        if (m["state"] not in ("failed", "review")
                or store.live(directory, name) or store.executing(directory, m)):
            continue
        if m.get("escalated"):
            if m["state"] == "failed" and m.get("handoff", 0) > m["escalated"]:
                control.triage(tx, name, "deliver", "A new handoff arrived after a failed turn.")
            continue
        if m["state"] == "review":
            if reconcile(tx, name):
                continue
            m["escalated"] = run["seq"] + 1
            action = m["inflight"]
            board.post(tx, "system", f"@{name} lost the result of {action['tool']}. "
                       f"{action.get('observation', '')} Inspect with swarm_manage triage. "
                       "Use independent evidence and resolve to recheck. Never repeat the original command. "
                       "Only if still essential, ask one specific question and include the affected member.",
                       "alert", ["coordinator"])
            continue
        if now < m.get("repair_after", 0):
            continue
        reason = m["activity"]
        attempts = m.get("repairs", 0)
        if attempts < 2:
            m["repairs"] = attempts + 1
            m["repair_after"] = now + 2 ** (attempts + 1)
            action = "compact" if "Step limit" in reason else "retry"
            control.triage(tx, name, action, "Recover from the saved checkpoint. " + reason)
            tx.event("repair", name, attempt=attempts + 1, reason=reason)
            continue
        m["escalated"] = run["seq"] + 1
        if name == "coordinator":
            question(tx, f"The coordinator cannot continue ({reason[:140]}). What should change before retrying?",
                     name, cause="host")
        elif m.get("incident") == reason and m.get("alerts", 0) >= 2:
            question(tx, f"@{name} still cannot continue after two coordinator interventions ({reason[:180]}). "
                     "What should change before retrying?", name, cause="progress")
        else:
            m["alerts"] = m.get("alerts", 0) + 1 if m.get("incident") == reason else 1
            m["incident"] = reason
            board.post(tx, "system", f"@{name} needs a repair: {reason}. Triage the failure with swarm_manage. "
                       "Direct a fix to its owner, then retry the affected member.", "alert", ["coordinator"])


def idle(tx, now):
    """An idle team needs an owner for the next decision, not a silent supervisor exit."""
    run = tx.run
    if run.get("question"):
        return False
    if any(m["state"] in ("failed", "review") and not m.get("escalated") for m in run["members"].values()):
        return True
    for name, m in run["members"].items():
        if m["state"] == "review":
            if reconcile(tx, name):
                return True
            question(tx, f"@{name}'s {m['inflight']['tool']} result is still uncertain after checking the "
                     f"workspace. What outcome can you confirm? See /swarm triage {run['id']} @{name}.",
                     name, effect=True, cause="effect")
            return False
    coordinator = run["members"]["coordinator"]
    if coordinator["state"] == "stopped":
        # A legacy run can have a deliberately stopped coordinator. Do not restart it on a timer.
        run["error"] = "The coordinator is stopped. Restore it with /swarm retry " + run["id"] + " @coordinator"
        return False
    if run.get("deadline") and run["deadline"] - now > run["policy"]["warnMinutes"] * 60 and run.get("signoff"):
        return True
    count = run.get("idle_rounds", 0)
    if count >= 3:
        question(tx, "The team cannot make further progress after several recovery attempts. "
                 "What direction or missing information would unblock it?", cause="progress")
        return False
    run["idle_rounds"] = count + 1
    failed = [f"@{n}: {m['activity'][:160]}" for n, m in run["members"].items() if m["state"] == "failed"]
    hint = " ".join(failed) if failed else "Check whether the verifier received every handoff."
    if run.get("signoff") and not failed:
        hint = "Check the verifier's latest evidence and finish if it covers the goal."
    board.post(tx, "system", "No active work remains. " + hint + " Use swarm_manage to inspect and steer the team. "
               "Do not just wait. Ask one question only if you need the user's decision.",
               "alert", ["coordinator"])
    tx.event("idle_recovery", attempt=count + 1)
    return True
