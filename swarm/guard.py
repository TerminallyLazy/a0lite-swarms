"""Best-effort Bash checks adapted from huggingface/pi-swarm src/guard.ts (Apache-2.0).

This port uses A0 Lite's terminal and a narrower Git allowlist. Each command
starts in a fresh shell. Only the controller can land work on the team branch.
This is a guard against mistakes. It cannot confine arbitrary programs, inspect
their file access, predict all shell expansions or prevent filesystem races.
"""

import os
import re
from pathlib import Path


def environment(env: dict, workspace: Path, scratch: Path, git_dir: str) -> dict:
    """Pass a small shell environment, without inheriting agent credentials or Git overrides."""
    keep = {
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PS1", "PS2", "TERM", "COLORTERM",
        "LANG", "LC_ALL", "LC_CTYPE", "TZ", "VIRTUAL_ENV", "PYTHONUTF8", "NO_COLOR",
    }
    result = {key: value for key, value in env.items() if key in keep}
    result.update(
        PWD=str(workspace), TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch),
        HISTFILE=os.devnull, PAGER="cat", GIT_PAGER="cat", GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
        GIT_CEILING_DIRECTORIES=os.pathsep.join([str(workspace.parent), str(scratch.parent)]),
    )
    # Set options for the process tree, without editing any repository or user configuration.
    # They also apply when a test launches its own Git command in a nested fixture.
    overrides = (
        ("core.hooksPath", os.devnull), ("core.fsmonitor", "false"), ("commit.gpgsign", "false"),
        ("submodule.recurse", "false"), ("gc.auto", "0"),
    )
    result["GIT_CONFIG_COUNT"] = str(len(overrides))
    for index, (key, value) in enumerate(overrides):
        result[f"GIT_CONFIG_KEY_{index}"] = key
        result[f"GIT_CONFIG_VALUE_{index}"] = value
    if git_dir:
        result.update(GIT_DIR=git_dir, GIT_WORK_TREE=str(workspace))
        for role in ("AUTHOR", "COMMITTER"):
            result[f"GIT_{role}_NAME"] = "A0 Lite Swarm"
            result[f"GIT_{role}_EMAIL"] = "swarm@localhost"
    return result


_READ_GIT = set("""
    status log show show-ref shortlog blame diff diff-tree diff-index diff-files
    rev-parse rev-list describe name-rev merge-base cat-file check-attr check-ignore
    ls-files ls-tree grep for-each-ref version
""".split())
_WRITE_GIT = {"add", "commit", "mv", "rm", "restore"}
_WRITE_ALL = set("""
    mkdir rmdir rm mv touch truncate shred unlink chmod tee mkfifo
""".split())
_COPY = {"cp", "install", "rsync", "ln"}
_BLOCKED = set("""
    a0 a0lite sudo su doas runuser pkexec chown chgrp chroot mount umount
    kill killall pkill shutdown reboot launchctl systemctl crontab
    eval exec alias disown nohup trap popd
""".split())
_RESERVED = {"!", "{", "}", "if", "then", "else", "elif", "fi", "while", "until", "do", "done"}
_SHELL = {"sh", "bash", "dash", "zsh", "ksh"}
_PROTECTED = re.compile(r"^(?:GIT_\w+|A0(?:LITE|_SWARM)_\w+|PATH|CDPATH|HOME|TMPDIR|TMP|TEMP|PWD|BASH_ENV|ENV)(?:[+]?=|$)")
_REDIR = re.compile(r"(?:\d*|&)(<<<|<<-|<<|<>|>>|>\||[<>]&?)")
_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
_DEVICE = re.compile(r"/dev/(?:null|stdout|stderr|tty|fd/\d+)")
_ASSIGN = re.compile(r"^[a-zA-Z_]\w*\+?=")


def _operands(args: list[str]) -> list[str]:
    """Skip flags up to --, retaining paths that look like flags after it."""
    files = []
    flags = True
    for arg in args:
        if flags and arg == "--":
            flags = False
        elif not flags or not arg.startswith("-") or arg == "-":
            files.append(arg)
    return files


def _protected(word: str) -> None:
    if _PROTECTED.match(word):
        raise ValueError("Keep the pinned workspace, scratch folder and shell environment unchanged.")


def _unwrap(words: list[str]) -> tuple[str, list[str]]:
    """Find the actual command, including in 'if ...', 'env NAME=x ...' and similar wrappers."""
    while words:
        head, *args = words
        name = head.rsplit("/", 1)[-1].lower()
        if head in _RESERVED or _ASSIGN.match(head):
            _protected(head)
        elif name == "env":
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag == "--":
                    break
                if flag in ("-u", "--unset") and args:
                    _protected(args.pop(0))
                else:
                    raise ValueError("Use env NAME=value without replacing the shell environment.")
        elif name in ("command", "builtin", "time", "nice", "timeout", "xargs"):
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if name == "command" and re.fullmatch(r"-p*[vV]", flag):
                    return "", []
                if flag in ("-n", "-k", "-s", "--signal", "--kill-after", "-I", "-P", "-L", "-d") and args:
                    args.pop(0)
            if name == "timeout":
                args = args[1:]
        elif name in ("uv", "poetry", "pipx") and args[:1] == ["run"]:
            args = args[1:]
            while args and args[0].startswith("-"):
                args.pop(0)
        else:
            return name, args
        words = args
    return "", []


class _Shell:
    """Read simple commands in order. Nested shells start at the parent's current directory."""

    def __init__(self, text: str, workspace: Path, scratch: Path, verifier: bool):
        self.text, self.i = text, 0
        self.workspace, self.scratch = workspace, scratch
        self.verifier = verifier

    def path(self, raw: str, cwd: Path, *, device: bool = False) -> Path:
        if device and _DEVICE.fullmatch(raw):
            return Path(raw)
        variables = dict.fromkeys(("TMPDIR", "TMP", "TEMP"), str(self.scratch))
        variables["PWD"] = str(cwd)
        text = _VAR.sub(lambda m: variables.get(m[1] or m[2], m[0]), raw)
        if not text or text.startswith("~") or any(c in text for c in "$`*?[{"):
            raise ValueError("Use explicit file paths relative to your workspace or under $TMPDIR.")
        target = cwd / text
        try:
            real = target.resolve()
        except (OSError, RuntimeError) as error:
            raise ValueError("Cannot resolve this workspace path.") from error
        if any(part.lower() == ".git" for part in (*target.parts, *real.parts)):
            raise ValueError("Do not change Git metadata directly.")
        if not (real.is_relative_to(self.workspace) or real.is_relative_to(self.scratch)):
            raise ValueError("That path leaves your workspace. Use relative paths and put temporary files in $TMPDIR.")
        return real

    def git(self, args: list[str], cwd: Path) -> None:
        while args:
            sub = args.pop(0)
            if sub in ("--no-pager", "--no-optional-locks", "--literal-pathspecs"):
                continue
            if sub == "-C" and args:
                cwd = self.path(args.pop(0), cwd)
                continue
            if any(arg.startswith(("--output=", "--exec-path", "--ext-diff", "--open-files-in-pager"))
                   or arg == "--output" or (sub == "grep" and arg.startswith("-O")) for arg in args):
                break
            if sub in _READ_GIT or sub == "--version":
                return
            if sub == "branch" and all(arg in {"-a", "-r", "--all", "--list", "--show-current", "-v", "-vv"} for arg in args):
                return
            if sub == "worktree" and args == ["list"]:
                return
            if not self.verifier:
                if sub in _WRITE_GIT:
                    return
                # Only an own-branch merge of this run's integration branch may resolve a rejected landing.
                team = f"swarm/{self.workspace.parent.parent.name}/main"
                if sub == "merge" and args in (["--no-edit", team], ["--abort"]):
                    return
            break
        if self.verifier:
            raise ValueError("Use read-only Git commands. The controller updates your detached checkout.")
        raise ValueError("Work on your pinned branch. Use git add and git commit, then call swarm_land.")

    def command(self, words: list[str], cwd: Path, depth: int) -> Path:
        name, args = _unwrap(words)
        if not name:
            return cwd
        if name in _BLOCKED or "$" in name:
            raise ValueError("This command is unavailable to swarm members. Run the task directly in your workspace.")
        if name == "sleep":
            raise ValueError("Call swarm_wait to wait for a board message.")
        if name in ("unset", "export", "declare", "typeset", "readonly"):
            for arg in args:
                _protected(arg)
        if name in ("cd", "pushd"):
            targets = _operands(args)
            if len(targets) != 1 or targets[0] == "-":
                raise ValueError("Use cd with a directory inside your workspace.")
            return self.path(targets[0], cwd)
        if name == "git":
            self.git(args, cwd)
        elif name in _SHELL:
            for index, flag in enumerate(args):
                if not flag.startswith("-"):
                    break
                if re.fullmatch(r"-\w*c\w*", flag):
                    if index + 1 >= len(args):
                        raise ValueError("Missing shell command.")
                    _Shell(args[index + 1], self.workspace, self.scratch, self.verifier).run(cwd, depth + 1)
                    break
            else:
                raise ValueError("Run an explicit command instead of starting an interactive shell.")
        elif name.startswith("python") and any(
            arg in ("a0lite", "-ma0lite", "a0lite.__main__") or ("/" + arg).endswith("/a0lite/__main__.py") for arg in args
        ):
            raise ValueError("Swarm members cannot start another A0 Lite session.")
        elif name in _WRITE_ALL or name in _COPY:
            files = _operands(args)
            if name == "mv" or name in _COPY:
                for index, arg in enumerate(args):
                    if arg in ("-t", "--target-directory") and index + 1 < len(args):
                        self.path(args[index + 1], cwd)
                    elif arg.startswith(("--target-directory=", "-t")) and arg != "-t":
                        self.path(arg.split("=", 1)[1] if "=" in arg else arg[2:], cwd)
            if name == "chmod" and files and re.search(r"[+=].*s|^[2467][0-7]{3}$", files[0]):
                raise ValueError("Set ordinary permissions only.")
            # Copy sources may belong to another folder. Links must stay inside for both ends.
            if name in _COPY and name != "ln":
                files = files[-1:]
            for index, path in enumerate(files):
                target = self.path(path, cwd, device=name == "tee")
                if name in ("rm", "rmdir", "mv") and target in (self.workspace, self.scratch):
                    if name != "mv" or index != len(files) - 1:
                        raise ValueError("Keep the workspace and scratch directories in place.")
        elif name == "sed" and any(arg.startswith(("-i", "--in-place")) for arg in args):
            for path in _operands(args)[1:]:
                if path:
                    self.path(path, cwd)
        elif name == "dd":
            for arg in args:
                if arg.startswith("of="):
                    self.path(arg[3:], cwd, device=True)
        elif name in ("curl", "wget"):
            flags = ("-o", "--output", "--output-dir") if name == "curl" else (
                "-O", "-o", "-P", "--output-document", "--output-file", "--directory-prefix",
            )
            for i, arg in enumerate(args):
                option, _, value = arg.partition("=")
                if option in flags:
                    self.path(value or (args[i + 1] if i + 1 < len(args) else ""), cwd, device=True)
        elif name == "find" and any(arg in {"-delete", "-exec", "-execdir", "-ok", "-okdir"} for arg in args):
            raise ValueError("Use find for inspection. Make changes with explicit workspace paths.")
        return cwd

    def word(self, cwd: Path, depth: int, end: str) -> tuple[str, bool]:
        """Remove quotes, inspecting command substitutions only where Bash evaluates them."""
        src, chars, quote, quoted = self.text, [], "", False
        while self.i < len(src):
            c = src[self.i]
            if not quote and (c in " \t\n;&|()<>" or c == end):
                break
            self.i += 1
            if quote == c:
                quote = ""
            elif not quote and c in "'\"":
                quoted, quote = True, c
            elif quote != "'" and c == "\\" and self.i < len(src):
                if quote and src[self.i] not in '$`"\\\n':
                    chars.append(c)
                else:
                    if src[self.i] != "\n":
                        chars.append(src[self.i])
                    self.i += 1
            elif quote != "'" and (c == "`" or (c == "$" and src.startswith("(", self.i))):
                if c == "$":
                    self.i += 1
                self.run(cwd, depth + 1, ")" if c == "$" else "`")
                chars.append("$()")
            else:
                chars.append(c)
        if quote:
            raise ValueError("Unclosed quote in shell command.")
        return "".join(chars), quoted

    def heredoc(self, tag: str, strip: bool, quoted: bool, cwd: Path, depth: int) -> None:
        """Skip literal here-documents. An unquoted body may still run substitutions."""
        start = self.i
        while self.i < len(self.text):
            before = self.i
            end = self.text.find("\n", before)
            if end == -1:
                end = len(self.text)
            line = self.text[before:end]
            self.i = end + 1
            if (line.lstrip("\t") if strip else line) == tag:
                if not quoted:
                    body = self.text[start:before]
                    nested = _Shell(body, self.workspace, self.scratch, self.verifier)
                    while match := re.search(r"(?<!\\)(?:\$\(|`)", body[nested.i:]):
                        nested.i += match.end()
                        nested.run(cwd, depth + 1, ")" if match[0] == "$(" else "`")
                return
        raise ValueError("Unterminated here-document.")

    def run(self, cwd: Path, depth: int = 0, end: str = "") -> None:
        if depth > 16:
            raise ValueError("Too many nested shell commands.")
        src, words, documents = self.text, [], []
        piped = False
        while self.i < len(src):
            c = src[self.i]
            if c in " \t":
                self.i += 1
            elif c == "#":
                self.i = src.find("\n", self.i)
                if self.i == -1:
                    self.i = len(src)
            elif src.startswith("\\\n", self.i):
                self.i += 2
            elif redir := _REDIR.match(src, self.i):
                self.i = redir.end()
                while self.i < len(src) and src[self.i] in " \t":
                    self.i += 1
                op = redir[1]
                path, quoted = self.word(cwd, depth, end)
                if not path:
                    raise ValueError("Use a literal redirection target.")
                if op in ("<<", "<<-"):
                    documents.append((path, op == "<<-", quoted))
                elif ">" in op and not (op == ">&" and (path.isdigit() or path == "-")):
                    self.path(path, cwd, device=True)
            elif c in ";&|()\n" or c == end:
                op = src[self.i:self.i + 2]
                if op not in ("&&", "||", "|&", ";;"):
                    op = c
                self.i += len(op)
                if op == "&":
                    raise ValueError("Run commands in the foreground so the worker can record the outcome.")
                changed = self.command(words, cwd, depth)
                words.clear()
                if not piped and op not in ("|", "|&"):
                    cwd = changed
                piped = op in ("|", "|&")
                if c == end:
                    return
                if c == "(":
                    self.run(cwd, depth + 1, ")")
                elif c == ")":
                    raise ValueError("Unexpected closing parenthesis.")
                elif c == "\n":
                    for tag, strip, quoted in documents:
                        self.heredoc(tag, strip, quoted, cwd, depth)
                    documents.clear()
            else:
                words.append(self.word(cwd, depth, end)[0])
        if end or documents:
            raise ValueError("Unclosed shell command or here-document.")
        self.command(words, cwd, depth)


def check(command: str, workspace: Path, scratch: Path, *, verifier: bool = False) -> None:
    """Reject visible workspace escapes and commands that interfere with other members."""
    if not isinstance(command, str) or not command.strip() or "\0" in command:
        raise ValueError("Supply a nonempty terminal command.")
    workspace, scratch = workspace.resolve(), scratch.resolve()
    _Shell(command, workspace, scratch, verifier).run(workspace)
