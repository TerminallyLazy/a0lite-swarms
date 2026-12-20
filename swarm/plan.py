"""Native A0 Lite plans, policy and immutable prompt snapshots.

Adapted from huggingface/pi-swarm (Apache-2.0), src/{plan,policy,prompts}.ts
and src/controller/controller.ts. The Lite host owns model selection, isolated
workspaces and tool permissions. Plans can assign work, never change them.
"""

import hashlib
import json
import math
import re
import time
from pathlib import Path


def _fields(value, name, allowed):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object")
    for key in value:
        if key not in allowed:
            raise ValueError(f"Unknown {name} field {key!r}")


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]", value):
        raise ValueError(f"Invalid character in {name}")
    return value.strip()


def goal_text(value):
    return _text(value, "goal")


def _relative(text, root):
    """Keep an absolute path in a brief from directing edits to the user's checkout."""
    base = str(root).rstrip("/")
    if not base:
        return text
    prefix = rf"(?<![\w./-]){re.escape(base)}"
    text = re.sub(prefix + r"/+(?=[\w.\-])", "", text)
    return re.sub(prefix + r"/*(?![\w./-])", "the workspace root", text)


def validate(raw: dict, root: Path) -> dict:
    """Validate member assignments before the host can stage or start a plan."""
    _fields(raw, "plan", {"id", "goal", "members"})
    goal = goal_text(raw.get("goal"))
    label = _text(raw.get("id", goal), "plan id")
    slug = re.sub("[^a-z0-9]+", "-", label.lower()).strip("-")[:32].rstrip("-") or "swarm"
    if not isinstance(raw.get("members"), list):
        raise ValueError("members must be a list of workers and one verifier")
    seen = {"coordinator", "user", "system", "main", "monitor", "supervisor"}
    members = []
    for member in raw["members"]:
        _fields(member, "member", {"id", "role", "brief"})
        name = _text(member.get("id"), "member id").lower()
        if not re.fullmatch("[a-z][a-z0-9-]{0,31}", name):
            raise ValueError("Member ids must start with a letter and use up to 32 ASCII letters, digits or hyphens")
        role = member.get("role")
        if role not in ("worker", "verifier"):
            raise ValueError(f"@{name} must be a worker or verifier")
        if name in seen or (name == "verifier" and role != "verifier"):
            raise ValueError(f"Duplicate or reserved member id @{name}")
        seen.add(name)
        brief = _text(member.get("brief"), f"@{name} brief")
        members.append({"id": name, "role": role, "brief": _relative(brief, root)})
    roles = [member["role"] for member in members]
    if "worker" not in roles or roles.count("verifier") != 1:
        raise ValueError("A swarm requires at least one worker and exactly one verifier")
    return {"id": slug, "goal": goal, "members": members}


def planning_prompt(goal: str, git: bool) -> str:
    """A single native completion proposes data. It gets no tools or launch authority."""
    goal = goal_text(goal)
    artifact = "team commit SHA" if git else "saved paths"
    example = {
        "id": "fix-parser",
        "goal": "Fix parsing of quoted fields",
        "members": [
            {"id": "parser", "role": "worker", "brief": f"Own parser.py. Handle quoted commas. Send the {artifact} to @verifier."},
            {"id": "verifier", "role": "verifier", "brief": "Run the parser tests and try a quoted comma. Report passing evidence to @coordinator."},
        ],
    }
    location = (
        "Workers each have a Git worktree. They commit and call swarm_land. The verifier tests the latest team commit."
        if git else
        "Workers each have a folder. The verifier tests the assembled files. Use distinct output paths."
    )
    return "\n".join((
        "Plan the requested work. Return only a JSON object with id, goal and members. No Markdown, tools or implementation.",
        "Keep the original goal. Choose the number of parallel workers based on the independent deliverables. "
        "There is no fixed worker quota. Use one worker for indivisible work and add workers only for distinct contributions.",
        "Give each worker sole ownership of specific relative paths, a concrete acceptance check and a handoff recipient. "
        "Define interfaces between dependent tasks. For research or analysis, assign distinct written artifacts.",
        "Include at least one worker and exactly one verifier. The coordinator and monitor are automatic.",
        "Use unique member ids of up to 32 lowercase ASCII letters, digits or hyphens, starting with a letter. "
        "Reserve coordinator, monitor, supervisor, main, system and user. Use verifier only for the verifier.",
        "The verifier must run the actual tests unchanged and check each requirement on the real deliverable.",
        location,
        "Use this JSON shape. Choose the roster for the actual goal.",
        json.dumps(example),
        "The user supplied this goal.",
        json.dumps(goal, ensure_ascii=False),
    ))


def _number(value, name, *, zero=False):
    if type(value) in (int, float) and 0 <= value < math.inf and (zero or value > 0):
        return
    raise ValueError(f"{name} must be a finite {'nonnegative' if zero else 'positive'} number")


def policy(raw: dict) -> dict:
    """An omitted concurrency or run limit leaves scheduling to the roster."""
    counts = {"maxActiveTurns": None, "maxTurns": None, "maxSteps": 32}
    times = {"stallSeconds": 300, "turnSeconds": 1800, "warnMinutes": 10, "finalMinutes": 3}
    rates = {"inputUsdPerMillion", "outputUsdPerMillion"}
    defaults = {**counts, **times, "keepGoing": False, "userPosts": "direct", "board": {}}
    _fields(raw, "policy", set(defaults) | rates | {"budgetUsd", "timeLimitMinutes", "$schema"})
    result = defaults | raw
    result.pop("$schema", None)
    board = result["board"]
    _fields(board, "board", {"wake", "maxLen", "maxPosts", "minPostGapS"})
    for settings, keys in ((result, counts), (board, ("maxLen", "maxPosts"))):
        for key in keys:
            if key in ("maxActiveTurns", "maxTurns") and settings[key] is None:
                continue  # Explicit null also clears a limit inherited from another Lite config.
            if key in settings and (type(settings[key]) is not int or settings[key] < 1):
                raise ValueError(f"{key} must be a positive integer")
    for key in (set(times) | rates | {"timeLimitMinutes", "budgetUsd"}) & result.keys():
        _number(result[key], key, zero=key in rates)
    if "budgetUsd" in result and (not rates <= result.keys() or not any(result[key] for key in rates)):
        raise ValueError("budgetUsd requires inputUsdPerMillion and outputUsdPerMillion with at least one positive rate")
    if type(result["keepGoing"]) is not bool:
        raise ValueError("keepGoing must be a boolean")
    if result["userPosts"] not in ("via-coordinator", "direct"):
        raise ValueError("userPosts must be via-coordinator or direct")
    _number(board.get("minPostGapS", 0), "board.minPostGapS", zero=True)
    wake = board.get("wake", ["mention"])
    if not isinstance(wake, list) or not wake or any(w not in ("mention", "thread", "channel") for w in wake):
        raise ValueError("board.wake must list at least one of mention, thread or channel")
    result["board"] = {**board, "wake": list(dict.fromkeys(wake))}
    return result


_BUNDLED = Path(__file__).resolve().parents[1] / "prompts" / "SWARM.md"
_SECTIONS = {
    "team", "board", "role: coordinator", "role: worker", "role: verifier",
    "wake", "wake: coordinator", "keep-going", "time-warning", "final",
}
_TOOLS = {"post_message", "read_board", "swarm_wait", "swarm_land", "swarm_finish"}
_VARS = {
    "id", "role", "n", "others", "goal", "brief", "workspace", "branch", "own_branch",
    "example", "coordinator", "verifier", "workers", "minutes", "finish", "finish_now",
}
_PLACEHOLDER = re.compile(r"\{\{\s*([\w-]+)\s*\}\}")


def _headings(text, level):
    for part in re.split(rf"^{level}[ \t]+", text, flags=re.MULTILINE)[1:]:
        name, _, body = part.partition("\n")
        yield name.strip().lower(), body.strip()


def prompts(files: list[Path]) -> dict:
    """Freeze the bundled prompt and ordered, trusted overrides into the run."""
    sections, tools, sources, hashes = {}, {}, [], {}
    checksum = hashlib.sha256()
    for path in [_BUNDLED, *files]:
        path = path.absolute()
        if not path.is_file():
            raise ValueError(f"Missing prompt file {path}")
        try:
            data = path.read_bytes()
        except OSError as error:
            raise ValueError(f"Cannot read prompt file {path}") from error
        text = data.decode("utf-8").replace("\r\n", "\n")
        sources.append(str(path))
        hashes[str(path)] = hashlib.sha256(data).hexdigest()
        checksum.update(len(data).to_bytes(8) + data)
        for name, body in _headings(text, "##"):
            for key in _PLACEHOLDER.findall(body):
                if key not in _VARS:
                    raise ValueError(f"{path} has unknown placeholder {{{{{key}}}}} in {name}")
            if name.removesuffix(" (no git)") in _SECTIONS:
                sections[name] = body  # An explicit empty body switches the section off.
                continue
            tool = name.removeprefix("tool:").strip()
            if not name.startswith("tool:") or tool not in _TOOLS:
                raise ValueError(f"{path} has unknown section {name!r}")
            description = re.split(r"^###[ \t]+", body, maxsplit=1, flags=re.MULTILINE)[0].strip()
            if not description:
                raise ValueError(f"{path} needs a description for {tool}")
            info = tools.setdefault(tool, {})
            info["description"] = description
            for key, value in _headings(body, "###"):
                if key == "snippet":
                    info[key] = value
                elif key == "guidelines":
                    info[key] = [re.sub(r"^\s*[-*]\s*", "", s.strip()) for s in value.splitlines() if s.strip()]
                else:
                    raise ValueError(f"{path} has unknown subsection {key!r} in {name}")
    return {"sections": sections, "tools": tools, "sources": sources, "sourceHashes": hashes, "hash": checksum.hexdigest()}


def render(run: dict, member_id: str, section: str = "member", **extra) -> str:
    """Render a member, wake, notice or tool description from the approved snapshot."""
    members = run["members"]
    member, policy = members[member_id], run["policy"]
    role = member["role"]
    others = [name for name in members if name != member_id]
    verifier = next(name for name, m in members.items() if m["role"] == "verifier")
    workers = [name for name, m in members.items() if m["role"] == "worker"]
    git = run["git"]
    branch, path = run.get("branch", ""), member.get("path", "")
    if role == "coordinator":
        workspace = "the board. You have no terminal."
    elif not git:
        workspace = f"your own folder at {path}. The source folder at {run['root']} is read-only."
    elif role == "verifier":
        workspace = f"a detached checkout at {path}, refreshed from {branch} on every wake."
    else:
        workspace = f"your worktree at {path}. Stay on your own branch {member['branch']}."
    minutes = extra.pop("minutes", None)
    if minutes is None:
        minutes = policy.get("timeLimitMinutes", 0)
        if run.get("deadline"):
            minutes = max(0, (run["deadline"] - time.time()) / 60)
    target = f"the latest commit on {branch}" if git else "the current files of every worker"
    finish = f"Call swarm_finish only when all other members are idle and @{verifier} has signed off on {target}."
    finish_now = "call swarm_finish when the other members are idle"
    if policy.get("timeLimitMinutes") and minutes > policy["warnMinutes"]:
        finish += f" Wait until the last {policy['warnMinutes']} minutes before finishing."
        finish_now = "delegate further checks or wait for the final window"
    values = {
        "id": member_id, "role": role, "n": len(members), "example": others[0],
        "others": ", ".join(f"@{name} ({members[name]['role']})" for name in others),
        "goal": _relative(run["goal"], run["root"]), "brief": member.get("brief", ""),
        "workspace": workspace, "branch": branch, "own_branch": member.get("branch", ""),
        "coordinator": "coordinator", "verifier": verifier, "workers": ", ".join(f"@{w}" for w in workers),
        "minutes": math.ceil(minutes), "finish": finish, "finish_now": finish_now, **extra,
    }
    snapshot = run["prompts"]
    if section.startswith("tool:"):
        name = section[5:].strip()
        if name not in snapshot["tools"]:
            raise ValueError(f"Unknown swarm tool {name!r}")
        tool = snapshot["tools"][name]
        text = "\n".join((tool["description"], *tool.get("guidelines", [])))
    else:
        sections = snapshot["sections"]
        names = ["team", "board", f"role: {role}"] if section == "member" else [section]
        parts = []
        for name in names:
            if name not in _SECTIONS:
                raise ValueError(f"Unknown swarm section {name!r}")
            key = name if git or f"{name} (no git)" not in sections else f"{name} (no git)"
            if sections.get(key):
                parts.append(sections[key])
        if section == "member":
            board = policy["board"]
            limits = []
            if "maxLen" in board:
                limits.append(f"Keep posts within {board['maxLen']} characters.")
            if "maxPosts" in board:
                limits.append(f"You have {board['maxPosts']} posts for this run. Reserve one for a handoff.")
            if board.get("minPostGapS"):
                limits.append(f"Leave {board['minPostGapS']} seconds between posts.")
            if limits:
                parts.append(" ".join(limits))
        text = "\n\n".join(parts)
    return _PLACEHOLDER.sub(lambda m: str(values[m[1]]), text)
