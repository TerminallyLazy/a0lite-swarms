"""Text views shared by the command, status line and native read tool."""

from . import board, control, store


def clean(value):
    return "".join(ch for ch in str(value) if ch.isprintable() or ch == "\n")


def flat(value):
    return " ".join(clean(value).split())


def phase(run):
    if run.get("error"):
        return "paused"
    if run["phase"] == "running":
        if any(m["state"] in {"failed", "review"} for m in run["members"].values()):
            return "needs attention"
        if run.get("idle_alert"):
            return "parked"
    return run["phase"]


def compact(run):
    working = sum(m["state"] in store.ACTIVE for m in run["members"].values())
    return f"◇ {phase(run)} · {working}/{len(run['members'])} active · {run['seq']} posts"


def preview(run):
    p = run["policy"]
    basis = (f"Worktrees from {run['base']}. Uncommitted edits stay in the original checkout."
             if run["base"] else "Unborn Git repository. Snapshot non-ignored files in a private index before branching."
             if run["git"] else "Separate folders. Export worker files under swarm-output/" + run["id"] + "/.")
    lines = [
        f"Swarm plan · {run['id']}",
        run["goal"], "",
        f"{run['model']['provider']} / {run['model']['model']}   ·   {p['maxActiveTurns']} concurrent turns",
        f"Up to {p['maxTurns']} turns, {p['maxSteps']} steps per turn, {p['turnSeconds']:g}s each.",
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
    tokens = sum(m["input"] + m["output"] for m in run["members"].values())
    cost = "unavailable" if run.get("unknown_cost") or not {"inputUsdPerMillion", "outputUsdPerMillion"} <= run["policy"].keys() else f"~{run['cost']:.5f} USD"
    lines = [f"{run['id']}  {compact(run)}", run["goal"],
             f"{run['turns']} turns   {tokens:,} tokens   cost {cost}"]
    for name, m in run["members"].items():
        lines.append(f"@{name:<15} {m['state']:<9} {m['turns']} turns · {m['input'] + m['output']:,} tokens"
                     + (f" · {m['recoveries']} recovered" if m['recoveries'] else "")
                     + (f" · {flat(m['activity'])[:120]}" if m["activity"] else ""))
    if run.get("error"):
        lines.append(run["error"])
    if run["phase"] not in store.FINAL and not store.live(directory):
        lines.append(f"Supervisor idle. /swarm triage or /swarm resume {run['id']}")
    if run["phase"] in store.FINAL:
        lines.append(result(run, directory))
    else:
        lines.append(f"Run files  {directory}")
    return clean("\n".join(lines))


def result(run, directory):
    if run["phase"] not in store.FINAL:
        return f"{run['id']} is {phase(run)}. No final result yet."
    lines = [f"{run['id']} · " + ("verified" if run["phase"] == "done" else "stopped, unverified"),
             run["summary"]]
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


def triage(tx, name=""):
    lines = []
    if name and name not in tx.run["members"]:
        raise ValueError("Unknown member")
    for key, m in tx.run["members"].items():
        if name and key != name:
            continue
        lines.append(f"@{key} · {m['state']} · {flat(m['activity'])}")
        lines.append(f"  {m.get('path', '')}")
        if m["inflight"] or name:
            history = tx.history(key)
            if outstanding := control.pending(history):
                call = outstanding[0]["function"]
                lines.append(f"  Pending {call['name']} {call['arguments']}")
            for row in history[-4:]:
                if row["role"] in ("assistant", "tool") and row.get("content"):
                    lines.append(f"  {row['role']} · {flat(row['content'])[:300]}")
    lines += ["", "Use /swarm nudge, deliver, compact, retry, replace or stop followed by @member.",
              "After inspecting an interrupted effect, use /swarm resolve @member <observed outcome>."]
    return clean("\n".join(lines))
