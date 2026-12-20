"""Board semantics adapted from pi-swarm src/board/{mentions,store}.ts (Apache-2.0)."""

import math
import re
import time

from .store import encode

CODE = re.compile(r"```[\s\S]*?(?:```|$)|`[^`\n]*`")
MENTION = re.compile(r"(?<![\w@./-])@([a-z][\w-]*)", re.I | re.ASCII)


def mentions(text, roster):
    return list(dict.fromkeys(name for word in MENTION.findall(CODE.sub(" ", text))
                              if (name := word.lower()) in roster))


def wake(member, seq):
    member["wake"] = seq
    if member["state"] == "waiting":
        member["state"] = "queued"


def post(tx, author, text, kind="message", to=None, ref=None, *, notify=True, proof=None):
    run = tx.run
    roster = run["members"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Provide a nonempty message")
    text = text.strip()
    if to is None:
        to = []
    if not isinstance(to, list) or not all(isinstance(t, str) for t in to):
        raise ValueError("to must be a list of member names")
    if ref is not None and (type(ref) is not int or not 1 <= ref <= run["seq"]):
        raise ValueError("ref must name an existing post number")
    targets = [name.removeprefix("@").lower() for name in to]
    if unknown := set(targets) - roster.keys():
        raise ValueError("Unknown members: " + ", ".join(sorted(unknown)))
    if author in roster and kind not in ("message", "result"):
        raise ValueError("Use kind message or result")
    now = time.time()
    rules = run["policy"]["board"]
    if author in roster:
        member = roster[author]
        if len(text) > min(12000, rules.get("maxLen", 12000)):
            raise ValueError("Post too long. Shorten the message.")
        if member.get("posts", 0) >= rules.get("maxPosts", math.inf):
            raise ValueError("Member post limit reached")
        delay = rules.get("minPostGapS", 0) + member.get("posted", 0) - now
        if delay > 0:
            raise ValueError(f"Post again in {math.ceil(delay)}s")
        member.update(posts=member.get("posts", 0) + 1, posted=now, last_progress=now)
    if author in roster or author == "user":
        run["last_progress"] = now
    direct = [name for name in dict.fromkeys([*targets, *mentions(text, roster)]) if name != author]
    wakes = set(direct)
    if "channel" in rules["wake"]:
        wakes.update(roster)
    seq = run["seq"] + 1
    thread = seq
    if ref:
        thread = tx.posts(ref - 1, 1)[0]["thread"]
        if "thread" in rules["wake"]:
            wakes.update(p["from"] for p in tx.posts(thread - 1) if p["thread"] == thread)
    if author == "system":
        wakes = set(targets)
    if author == "user" and (run["policy"]["userPosts"] == "via-coordinator" or (not direct and not wakes)):
        direct = ["coordinator"]
        wakes = set(direct)
    recipients = [name for name in roster if notify and name in wakes and name != author]
    entry = {"seq": seq, "ts": now, "from": author, "kind": kind, "to": direct,
             "wake": recipients, "text": text, "ref": ref, "thread": thread}
    if proof:
        entry["proof"] = proof
    tx.db.execute("INSERT INTO posts VALUES(?,?)", (seq, encode(entry)))
    run["seq"] = seq
    for name in recipients:
        if name in direct:
            roster[name]["handoff"] = seq
        wake(roster[name], seq)
    return entry


def line(p):
    reply = f" ↩#{p['ref']}" if p["ref"] else ""
    targets = " ".join("@" + t for t in p["to"] if t not in mentions(p["text"], p["to"]))
    body = f"{targets} {p['text']}" if targets else p["text"]
    return f"#{p['seq']}{reply} @{p['from']} [{p['kind']}] {body}"


def read(tx, name, after=None):
    member = tx.run["members"][name]
    if after is None:
        after = member["cursor"]
    if type(after) is not int or after < 0 or after > tx.run["seq"]:
        raise ValueError("after must be between 0 and the last post number")
    lines, size, last = [], 0, after
    for entry in tx.posts(after, 50):
        item = line(entry)
        if lines and size + len(item) > 16000:
            break
        lines.append(item)
        size += len(item)
        last = entry["seq"]
    if after <= member["cursor"]:
        member["cursor"] = max(member["cursor"], last)
        if member["role"] != "verifier":
            member["served"] = max(member["served"], last)
    if last < tx.run["seq"]:
        lines.append(f"More posts available after #{last}")
    return "\n".join(lines) or "No new posts."
