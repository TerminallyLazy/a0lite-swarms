"""A member's durable turn, with one receipt for each call in a model reply."""

import os
import secrets
import time

from . import board, control, plan, workspace


def begin(tx, name, opening):
    run = tx.run
    member = run["members"][name]
    member.pop("spawn_failures", None)
    member.update(state="working", pid=os.getpid(), activity="Thinking")
    messages = tx.history(name)
    if not messages:
        messages.append(opening)
    if not member["prompted"]:
        section = "wake: coordinator" if name == "coordinator" else "wake"
        wake = plan.render(run, name, section)
        if name == "coordinator" and "swarm_manage" not in wake:
            # Upgraded runs retain their original immutable prompt snapshot.
            wake += "\nYou can now use swarm_manage for triage, repairs and essential user questions."
        posts = [p for p in tx.posts(member["cursor"]) if name in p["wake"]]
        if posts:
            wake += "\nBoard handoffs (read_board has full context):\n" + "\n".join(
                board.line(p)[:1400] for p in posts[-8:])
        messages.append({"role": "user", "content": wake or "Continue the agreed brief."})
        member["prompted"] = True
        tx.save(name, messages)
    tx.event("working", name, pid=os.getpid(), turn=member["turns"])
    return messages


def remember(tx, name, messages, usage):
    m = tx.run["members"][name]
    control.account(tx.run, name, usage)
    m.update(steps=m["steps"] + 1, activity="Thinking", last_progress=time.time())
    tx.save(name, messages)
    reply = messages[-1]
    tx.event("reply", name, turn=m["turns"], step=m["steps"], calls=len(reply.get("tool_calls", [])))
    if not reply.get("tool_calls"):
        control.park(tx, name, reply.get("content") or "")
        return True
    return False


def intent(tx, name, call):
    m = tx.run["members"][name]
    if m["inflight"]:
        raise RuntimeError("Previous action has no receipt")
    action = dict(turn=m["turns"], step=m["steps"], position=len(tx.history(name)),
                  tool=call["function"]["name"], time=time.time())
    if action["tool"] == "terminal":
        action.update(invocation=secrets.token_hex(16), dispatched=False)
    m.update(inflight=action, activity=action["tool"])
    if m["role"] == "verifier" and action["tool"] == "terminal":
        m.pop("tested", None)
        tx.run.pop("signoff", None)
    tx.event("intent", name, **action)
    return action


def receipt(tx, name, messages, call, text, ok=True):
    m = tx.run["members"][name]
    action = m["inflight"]
    if not action or action["position"] != len(messages):
        raise RuntimeError("Out-of-order receipt")
    function = call["function"]
    message = {"role": "tool", "tool_call_id": call["id"], "content": text}
    tx.save(name, [*messages, message])
    tx.event("receipt", name, **action, ok=ok)
    m.update(inflight=None, activity="Thinking")
    if ok and function["name"] in ("terminal", "swarm_land"):
        tx.run["last_work"] = time.time()
        tx.run.pop("stalled", None)
    control.tool_status(tx, name, function["name"], function["arguments"], ok)
    return message


def board_call(tx, name, tool, args):
    """Called in the same transaction as receipt()."""
    run = tx.run
    m = run["members"][name]
    if tool == "read_board":
        page = (args.get("after", m["cursor"]), run["seq"])
        text = board.read(tx, name, **args)
        if text == "No new posts." or list(page) == m.get("last_page"):
            m["reads"] += 1
        m["last_page"] = list(page)
        return text
    if tool == "post_message":
        proof = None
        if args.get("kind") == "result":
            proof = control.signoff(run, m, args.get("text"), args.get("to"))
        entry = board.post(tx, name, proof=proof, **args)
        m["writes"] += 1
        if proof:
            if proof["revision"] != run.get("signoff", {}).get("proof", {}).get("revision"):
                run.pop("idle_rounds", None)
            run["signoff"] = entry
        return f"Posted #{entry['seq']}."
    if tool == "swarm_land":
        revision = workspace.land(run, name)
        run["last_progress"] = time.time()
        if m.get("landed") != revision:
            run.pop("idle_rounds", None)
            run.pop("signoff", None)
        m["landed"] = revision
        return f"Landed on {run['branch']} at {revision}. Hand off to the verifier."
    if tool == "swarm_wait":
        return "Parked until the next handoff."
    if tool == "swarm_finish" and name == "coordinator":
        control.finish(tx, **args)
        return "Run ending."
    raise ValueError("Unavailable tool")
