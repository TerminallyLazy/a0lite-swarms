"""Text views shared by the command, status line and native read tool."""

from . import board, control, store


def clean(value):
    return "".join(ch for ch in str(value) if ch.isprintable() or ch == "\n")


def flat(value):
    return " ".join(clean(value).split())


def phase(run):
    if run.get("question"):
        return "awaiting answer"
    if run.get("error"):
        return "paused"
    if run["phase"] == "running":
        if any(m["state"] in {"failed", "review"} for m in run["members"].values()):
            return "recovering" if run.get("autonomous") else "needs attention"
        if run.get("idle_alert"):
            return "recovering" if run.get("autonomous") else "parked"
    return run["phase"]


def compact(run):
    posts = "1 post" if run["seq"] == 1 else f"{run['seq']} posts"
    if run["phase"] == "planning":
        attempt = run.get("planning_attempts", 0)
        detail = f" · attempt {attempt}" if attempt else ""
        return f"◇ {phase(run)}{detail} · {posts}"
    working = sum(m["state"] in store.ACTIVE for m in run["members"].values())
    return f"◇ {phase(run)} · {working}/{len(run['members'])} active · {posts}"


def count(value, unit):
    return f"{value:,} {unit}{'s' if value != 1 else ''}"


def usage(run):
    tokens = sum(m["input"] + m["output"] for m in run["members"].values())
    priced = {"inputUsdPerMillion", "outputUsdPerMillion"} <= run["policy"].keys()
    cost = f"~{run['cost']:.5f} USD" if priced and not run.get("unknown_cost") else ""
    return tokens, cost


def supervised(directory):
    # Reading status should not create missing lock files for an offline run.
    return any((directory / f"{key}.lock").exists() and store.live(directory, key)
               for key in ("supervisor", "monitor"))


def reply(run):
    question = run.get("question")
    if not question:
        return ""
    if question.get("effect") and question.get("member"):
        return f"/swarm resolve {run['id']} @{question['member']} <observed outcome>"
    return f"/swarm answer {run['id']} <reply>"


def preview(run):
    p = run["policy"]
    active = f"Up to {p['maxActiveTurns']} concurrent turns" if p.get("maxActiveTurns") else "No concurrency cap"
    turns = f"Up to {p['maxTurns']} turns" if p.get("maxTurns") else "No total turn cap"
    basis = (f"Worktrees from {run['base']}. Uncommitted edits stay in the original checkout."
             if run["base"] else "Unborn Git repository. Snapshot non-ignored files in a private index before branching."
             if run["git"] else "Separate folders. Export worker files under swarm-output/" + run["id"] + "/.")
    lines = [
        f"Swarm plan · {run['id']}",
        run["goal"], "",
        f"{run['model']['provider']} / {run['model']['model']}   ·   {active}",
        f"{turns} · {p['maxSteps']} steps per turn · {p['turnSeconds']:g}s per turn",
        f"Project  {run['root']}", basis, "",
    ]
    for name, m in run["members"].items():
        lines.append(f"@{name} · {m['role']}\n  {m['brief']}")
    lines += ["", "Workers and the verifier run shell commands with your OS permissions.",
              "The team keeps running after you exit. You decide what to merge."]
    if p.get("timeLimitMinutes"):
        lines.append(f"Time limit {p['timeLimitMinutes']:g} min plus {p['finalMinutes']:g} min to finish.")
    if p.get("budgetUsd"):
        lines.append(f"Estimated cost limit {p['budgetUsd']:g} USD. In-flight requests can exceed it.")
    else:
        lines.append("No dollar limit. Your provider may charge for usage.")
    lines += [f"Prompts  {run['prompts']['hash'][:12]}", *run["prompts"]["sources"][1:],
              f"To approve, run /swarm start {run['id']}"]
    return clean("\n".join(lines))


def status(run, directory):
    if run["phase"] == "planned":
        return preview(run)
    tokens, cost = usage(run)
    lines = [f"{run['id']}  {compact(run)}", run["goal"]]
    if question := run.get("question"):
        lines.extend([question["text"], reply(run)])
    elif run.get("error"):
        lines.extend([run["error"], f"/swarm resume {run['id']}"])
    elif run["phase"] not in store.FINAL:
        if not run.get("autonomous"):
            lines.append(f"Manual recovery. Enable background recovery with /swarm resume {run['id']}")
        elif not supervised(directory):
            lines.append("Supervisor offline. Lite retries while attached." if run.get("delivery", {}).get("chat")
                         else f"Supervisor offline. Reattach with /swarm resume {run['id']}")
        elif run["phase"] == "planning":
            lines.append("Lite is assigning workers and a verifier in the background.")
    lines.append(f"{count(run['turns'], 'turn')}   {count(tokens, 'token')}   cost {cost or 'unavailable'}")
    if run["phase"] != "planning":
        for name, m in run["members"].items():
            lines.append(f"@{name:<15} {m['state']:<9} {count(m['turns'], 'turn')} · {count(m['input'] + m['output'], 'token')}"
                         + (f" · {m['recoveries']} recovered" if m["recoveries"] else "")
                         + (f" · retries {m['repairs']}" if m.get("repairs") else "")
                         + (f" · {flat(m['activity'])[:120]}" if m["activity"] else ""))
    if run["phase"] in store.FINAL:
        lines.append(result(run, directory))
    else:
        lines.append(f"Run files  {directory}")
    return clean("\n".join(lines))


def report(run):
    """Use plain labels for both the notification and a reread of a saved run."""
    label = "verified" if run["phase"] == "done" else "stopped, unverified"
    summary = run.get("summary", "")
    # The journal includes the controller's label in the summary itself.
    if run["phase"] == "stopped" and summary.startswith("Blocked · "):
        summary = "Blocked - " + summary.removeprefix("Blocked · ")
    return f"{run['id']} - {label}", summary


def result(run, directory):
    if run["phase"] not in store.FINAL:
        if question := run.get("question"):
            return clean(f"{run['id']} is awaiting an answer.\n{question['text']}\n{reply(run)}")
        return f"{run['id']} is {phase(run)}. No final result yet."
    lines = list(report(run))
    if run["phase"] == "done":
        proof = run["signoff"]["proof"]
        lines += [f"Output  {run['output']}", f"Checked  {proof['revision']}", f"Command  {proof['command']}",
                  f"Report #{run['signoff']['seq']}  {run['signoff']['text']}"]
        if run["git"]:
            lines.append(f"Review the exact changes with git diff {run['base']} {proof['revision']}")
    if run.get("warning"):
        lines.append(run["warning"])
    for name, m in run["members"].items():
        if m["inflight"]:
            lines.append(f"@{name} has an unconfirmed {m['inflight']['tool']} effect. Inspect its workspace.")
    lines.append(f"Run files  {directory}")
    return clean("\n".join(lines))


def posts(tx, after=0):
    data = tx.posts(after)
    return clean("\n\n".join(board.line(p) for p in data)) or "No posts yet."


def activity(member):
    detail = flat(member["activity"] or member["brief"])
    if member["state"] == "review" and member.get("inflight"):
        detail = f"Unconfirmed {member['inflight']['tool']} · {detail}"
    return f"{member['state']} · read through #{member['cursor']} · {detail}"


def triage(tx, name="", *, agent=False):
    """Summarize the roster without moving a cursor or waking a member."""
    run = tx.run
    if name and name not in run["members"]:
        raise ValueError("Unknown member")
    lines = [compact(run)]
    if not agent and run.get("question"):
        lines.extend([run["question"]["text"], reply(run)])
    if run["phase"] == "planning":
        return clean("\n".join(lines))
    for key, m in run["members"].items():
        if name and key != name:
            continue
        detail = activity(m)
        lines.append(f"@{key} · {detail[:220] if agent else detail}")
        if agent and not name:
            continue
        if not agent and m.get("path"):
            lines.append(f"  {m['path']}")
        if m["inflight"] or name:
            history = tx.history(key)
            if outstanding := control.pending(history):
                call = outstanding[0]["function"]
                args = flat(call["arguments"])[:400] if agent else call["arguments"]
                lines.append(f"  Pending {call['name']} {args}")
                if observed := (m.get("inflight") or {}).get("observation"):
                    lines.append("  Observed · " + flat(observed))
            for row in history[-4:]:
                if row["role"] in ("assistant", "tool") and row.get("content"):
                    lines.append(f"  {row['role']} · {flat(row['content'])[:300]}")
    if not agent and run["phase"] == "running" and not run.get("question"):
        if run.get("error"):
            lines.extend([run["error"], f"/swarm resume {run['id']}"])
        elif run.get("autonomous"):
            lines.append("Recovery is automatic. Lite will ask if it needs a decision.")
        else:
            target = "@" + (name or "member")
            lines.extend([f"Enable background recovery with /swarm resume {run['id']}",
                          f"Manual controls · /swarm nudge|deliver|compact|retry|replace|stop {run['id']} {target}"])
            if any(m["state"] == "review" for k, m in run["members"].items() if not name or k == name):
                lines.append(f"After inspecting the outcome, use /swarm resolve {run['id']} {target} <observed outcome>")
    return clean("\n".join(lines))
