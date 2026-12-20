"""Last-resort observations when a terminal and its receipt writer were both lost.

Never run a saved command. A matching postcondition can release a held member
but supplies neither a terminal exit status nor verification of the deliverable.
"""

import hashlib
import os
import re
import shlex
import stat
import subprocess
from itertools import islice
from pathlib import Path

from . import workspace

_LIMIT = 1024 * 1024
_WORD = r"""(?:[-a-zA-Z0-9_./:%,=@+]+|'[^']*'|"[^"$\x60\\]*")"""
_SIMPLE = re.compile(rf"({_WORD}(?:[ \t]+{_WORD})*)(?:[ \t]+(>>?)[ \t]*({_WORD}))?")
_UNKNOWN = ("unknown", "", b"")
_ERRORS = (OSError, ValueError, RuntimeError, TypeError, LookupError, AttributeError, subprocess.SubprocessError)


def _parse(command):
    # Whitelist literal words before unquoting. No expansion, pipelines, extra
    # redirects, file descriptors, options that run programs, or shell wrappers.
    if len(command) > 8192 or "\0" in command or not (match := _SIMPLE.fullmatch(command.strip(" \t"))):
        return _UNKNOWN
    words, redirect, dest = match.groups()
    cmd, *args = shlex.split(words)
    if redirect:
        if cmd == "echo" and not any("\\" in a or a.startswith("-") for a in args):
            text = " ".join(args) + "\n"
        elif cmd == "printf" and len(args) == 2 and args[0] in ("%s", r"%s\n"):
            text = args[1] + ("\n" if args[0].endswith("n") else "")
        elif (cmd == "printf" and len(args) == 1 and not args[0].startswith("-")
              and "%" not in args[0] and not re.search(r"\\(?!n)", args[0])):
            text = args[0].replace(r"\n", "\n")
        else:
            return _UNKNOWN
        return redirect, shlex.split(dest)[0], text.encode()
    if (cmd == "pwd" and not args or cmd == "ls" and args in ([], ["-l"], ["-la"], ["-a"])
            or cmd in ("cat", "head", "tail", "wc") and len(args) == 1 and not args[0].startswith("-")
            or cmd == "git" and args in (["rev-parse", "HEAD"], ["status"], ["status", "--short"], ["ls-files"])):
        return "read", "", b""
    if cmd == "git" and args[:1] == ["commit"] and len(args) == 3 and args[1] in ("-m", "-qm", "--message"):
        return "commit", "", args[2].encode()
    if cmd == "git" and args[:1] == ["add"]:
        cmd, args = "add", args[1:]
    elif cmd == "mkdir" and args[:1] == ["-p"]:
        args = args[1:]
    elif cmd not in ("mkdir", "touch"):
        return _UNKNOWN
    if args[:1] == ["--"]:
        args = args[1:]
    return (cmd, args[0], b"") if len(args) == 1 and not args[0].startswith("-") else _UNKNOWN


def _file(root, target):
    path = Path(target)
    if (not path.name or path.is_absolute() or ".." in path.parts or target.endswith(("/", "/."))
            or any(p.lower() == ".git" for p in path.parts) or not re.fullmatch(r"[-\w .+/]{1,240}", target)):
        raise ValueError("Unsafe target")
    try:
        with workspace._dirfd(root, path.parent) as fd:
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                return {"directory": True}, b""
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _LIMIT:
                raise ValueError("Unsupported target")
            with workspace._read(fd, path.name) as stream:
                data = stream.read(_LIMIT + 1)
                end = os.fstat(stream.fileno())
                if (len(data) != info.st_size or not os.path.samestat(info, end)
                        or info.st_ctime_ns != end.st_ctime_ns or end.st_nlink != 1):
                    raise ValueError("Target changed while reading")
            return dict(inode=info.st_ino, time=info.st_mtime_ns, executable=bool(info.st_mode & 0o111),
                        digest=hashlib.sha256(data).hexdigest()), data
    except FileNotFoundError:
        return {}, b""


def _git(member, *args):
    """Fixed plumbing queries only. Pin the registered Git directory and disable lazy network fetches."""
    gitdir = workspace._directory(Path(member["git_dir"]))
    root = Path(member["path"])
    if member.get("branch"):
        with workspace._dirfd(gitdir) as fd, workspace._read(fd, "HEAD") as head:
            if head.read(512).strip() != f"ref: refs/heads/{member['branch']}".encode():
                raise ValueError("Worktree branch changed")
    env = dict(PATH=os.defpath, GIT_DIR=str(gitdir), GIT_WORK_TREE=str(root), GIT_OPTIONAL_LOCKS="0",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1",
               GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_LITERAL_PATHSPECS="1")
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args],
                          cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=True, timeout=0.5).stdout


def _sample(root):
    # Metadata only, bounded even in a directory with millions of files.
    with workspace._dirfd(root) as fd, os.scandir(fd) as entries:
        sample = {}
        for entry in islice(entries, 25):
            if not re.fullmatch(r"[\w-][\w .-]{0,63}", entry.name) or workspace._generated(Path(entry.name)):
                continue
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                sample[entry.name] = [info.st_size, info.st_mtime_ns, info.st_ino]
        return sample


def capture(run, name, command):
    """Capture a small, JSON-safe baseline. Unsupported observations never prevent dispatch."""
    try:
        member = run["members"][name]
        root = workspace._directory(Path(member["path"]))
        info = root.stat()
        kind, target, data = _parse(command)
        state = {"key": workspace._digest([command, name, info.st_dev, info.st_ino])}
        if kind == "unknown":
            state["sample"] = _sample(root)
        elif target:
            state["file"], original = _file(root, target)
            if kind in (">", ">>"):
                state["expected"] = hashlib.sha256((original if kind == ">>" else b"") + data).hexdigest()
        if run.get("git") and kind in ("add", "commit", "unknown"):
            tip = _git(member, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
            if not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", tip):
                return {}
            state["head"] = tip
            if kind == "add" and state["file"].get("digest"):
                blob = hashlib.new("sha1" if len(tip) == 40 else "sha256", b"blob %d\0" % len(original) + original)
                mode = "100755" if state["file"]["executable"] else "100644"
                expected = f"{mode} {blob.hexdigest()} 0\t{Path(target)}\0".encode()
                state["staged"] = _git(member, "ls-files", "--stage", "-z", "--", target) == expected
        return state
    except _ERRORS:
        return {}


def inspect(run, name, command, before):
    """Return (safe to continue, observed evidence). Never assert an interrupted command succeeded."""
    unknown = "No conclusive local evidence. Exit status unavailable. Do not replay the command."
    try:
        kind, _, message = _parse(command)
        if kind == "read":
            return True, "Read-only request interrupted. Its output and exit status are unavailable."
        after = capture(run, name, command)
        if not before or before["key"] != after["key"]:
            return False, unknown
        old, new = (before["file"], after["file"]) if "file" in after else ({}, {})
        evidence = ""
        if kind == "mkdir" and not old and new.get("directory"):
            evidence = "The requested directory now exists."
        elif kind == "touch" and new.get("digest"):
            if not old and new["digest"] == hashlib.sha256(b"").hexdigest():
                evidence = "An empty file now exists at the requested location."
            elif (old and old["inode"] == new["inode"] and old["time"] != new["time"]
                  and old["digest"] == new["digest"]):
                evidence = "The requested file's timestamp changed with its content preserved."
        elif kind in (">", ">>") and new.get("digest") == before["expected"] != old.get("digest"):
            if not old or old["inode"] == new["inode"]:
                evidence = "The entire file matches the expected literal write, including any preserved prefix."
        elif (kind == "add" and before["head"] == after["head"] and old == new
              and before["staged"] is False and after["staged"] is True):
            evidence = "The index now contains the exact workspace file captured before dispatch."
        elif kind == "commit" and before["head"] != after["head"]:
            member, tip = run["members"][name], after["head"]
            if int(_git(member, "cat-file", "-s", tip)) <= 65536:
                header, _, body = _git(member, "cat-file", "commit", tip).partition(b"\n\n")
                parents = [line[7:] for line in header.splitlines() if line.startswith(b"parent ")]
                if parents == [before["head"].encode()] and body == message + b"\n":
                    evidence = f"HEAD is now {tip}, a direct child of the prior commit with the requested message."
        if evidence:
            return True, evidence + " Exit status unavailable. Do not replay."
        if kind == "unknown":
            seen = before["sample"]
            changed = [p for p, value in after["sample"].items() if seen.get(p) != value]
            if changed:
                unknown += " New or changed in the workspace sample: " + ", ".join(sorted(changed)[:5]) + "."
            if after.get("head") and after["head"] != before.get("head"):
                unknown += " HEAD is now " + after["head"] + "."
    except _ERRORS:
        pass
    return False, unknown
