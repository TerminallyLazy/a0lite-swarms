"""Private workspaces and revision-bound verification for A0 Lite.

Adapted from Hugging Face pi-swarm, src/controller/{git,folders,controller}.ts
(Apache-2.0). This port lands through Git's object and ref APIs, records each
worker's tip atomically with the team ref and assembles verifier inputs itself.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path


_CACHES = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def _name(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", value):
        raise ValueError(f"Invalid workspace name {value!r}")
    return value


def _git(path, *args, stdin=None, index=None, ok=(0,)) -> str:
    """Ignore the caller's worktree pins. Never refresh the user's index or run hooks."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "XDG_CONFIG_HOME")}
    env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
               GIT_LFS_SKIP_SMUDGE="1")
    for who in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{who}_NAME"] = "A0 Lite Swarm"
        env[f"GIT_{who}_EMAIL"] = "swarm@localhost"
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    try:
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0",
             "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false", *args],
            cwd=path, env=env, capture_output=True, input=(stdin or "").encode(), timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Cannot run git {args[0]} in {path}") from exc
    if result.returncode not in ok:
        message = result.stderr.decode(errors="replace").strip()[:500]
        raise RuntimeError(f"git {args[0]} failed in {path}: {message or 'exit ' + str(result.returncode)}")
    return os.fsdecode(result.stdout).removesuffix("\n")


def _head(path) -> str:
    return _git(path, "rev-parse", "-q", "--verify", "HEAD^{commit}", ok=(0, 1))


def discover(cwd: Path) -> dict:
    """Find the approved project boundary. An empty Git repository is still Git."""
    cwd = cwd.resolve(strict=True)
    if not cwd.is_dir():
        raise ValueError("Expected a project directory")
    marker = any(os.path.lexists(p / ".git") for p in (cwd, *cwd.parents))
    if not marker and not shutil.which("git"):
        return {"root": str(cwd), "git": False, "base": ""}
    root = _git(cwd, "rev-parse", "--show-toplevel", ok=(0,) if marker else (0, 128))
    if not root:
        if _git(cwd, "rev-parse", "--is-bare-repository", ok=(0, 128)) == "true":
            raise ValueError("Run the swarm in a checkout, outside the bare repository")
        return {"root": str(cwd), "git": False, "base": ""}
    return {"root": str(Path(root).resolve()), "git": True, "base": _head(root)}


def _snapshot(root: Path, directory: Path) -> str:
    """Initial commit for an unborn repository. Leave HEAD and the real index alone."""
    omit = [".pi/swarms/**", "swarm-output/**", ".a0lite/**", ".env", ".env.*", "*.pem", "*.p8", "*.key"]
    excludes = [f":(exclude,glob)**/{pattern}" for pattern in omit]
    if directory.is_relative_to(root):
        excludes.append(f":(exclude,literal){directory.relative_to(root)}")
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        index = Path(temp) / "index"
        _git(root, "add", "-A", "--", ".", *excludes, index=index)
        tree = _git(root, "write-tree", index=index)
        return _git(root, "commit-tree", tree, "-m", "Swarm base snapshot", index=index)


def _digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _fingerprint(path: Path) -> str:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return "absent"
    if stat.S_ISLNK(mode):
        return "link:" + _digest(os.readlink(path))
    if stat.S_ISDIR(mode) and (path / ".git").exists():
        return _digest([_head(path), _git(path, "status", "--porcelain", "-z", "-uall")])
    if not stat.S_ISREG(mode):
        return f"special:{mode}"
    with path.open("rb") as source:
        return _signature(source)


def _checkout(run: dict) -> dict:
    root = Path(run["root"])
    status = _git(root, "status", "--porcelain", "--no-renames", "-z", "-uall")
    config = Path(_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "config"
    refs = _git(root, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/tags", "refs/stash")
    return {
        "branch": _git(root, "symbolic-ref", "-q", "HEAD", ok=(0, 1)),
        "HEAD": _head(root),
        "index": _digest(_git(root, "ls-files", "--stage", "-z")),
        "config": _fingerprint(config),
        "refs": _digest([r for r in refs.splitlines() if not r.startswith(f"refs/heads/swarm/{run['id']}/")]),
        "files": {item[3:]: item[:2] + _fingerprint(root / item[3:]) for item in status.split("\0") if item},
    }


def checkout_changes(run: dict) -> str:
    """Report changes without attributing concurrent user edits to the swarm."""
    if not run.get("checkout"):
        return ""
    try:
        before = json.loads(Path(run["checkout"]).read_text(encoding="utf-8"))["checkout"]
        after = _checkout(run)
    except (RuntimeError, OSError, KeyError, ValueError) as exc:
        return f"Could not recheck the original checkout. {exc}"
    changes = [key for key in before if key != "files" and before[key] != after[key]]
    old, new = before["files"], after["files"]
    paths = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
    if paths:
        changes.append(f"{len(paths)} file(s) including {', '.join(repr(p) for p in paths[:5])}")
    return "Original checkout changed during run. Inspect " + ", ".join(changes) + "." if changes else ""


def _directory(path: Path, create=False) -> Path:
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    if path.resolve() != path or not path.is_dir():
        raise RuntimeError(f"Expected a real directory at {path}")
    return path


def _worktree(run: dict, member: dict):
    """Check identity before using a workspace, including after a restart."""
    path = _directory(Path(member["path"]))
    common = run["common"]
    top, git_dir, actual = _git(path, "rev-parse", "--show-toplevel", "--absolute-git-dir",
                                "--path-format=absolute", "--git-common-dir").splitlines()
    branch = _git(path, "symbolic-ref", "-q", "HEAD", ok=(0, 1))
    expected = f"refs/heads/{member['branch']}" if member["branch"] else ""
    if (top != str(path) or actual != common or Path(git_dir).parent != Path(common) / "worktrees"
            or branch != expected or member.get("git_dir") not in (None, "", git_dir)
            or _registered(git_dir) != path):
        raise RuntimeError(f"Worktree identity changed at {path}")
    member["git_dir"] = git_dir
    return path


def _registered(git_dir):
    """Where Git remembers this worktree, including a verifier moved before a crash."""
    link = Path(git_dir) / "gitdir"
    target = link.read_text(encoding="utf-8", errors="surrogateescape").removesuffix("\n")
    return (link.parent / target).resolve().parent


def _write_receipt(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as file:
        json.dump(data, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(file.name, path)


def setup(directory: Path, run: dict) -> None:
    """Provision once under the controller lock. A receipt precedes Git mutations."""
    directory = directory.resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = _directory(Path(run["root"]))
    work = _directory(directory / "work", create=True)
    prefix = f"swarm/{_name(run['id'])}/"
    roles = {name: member["role"] for name, member in run["members"].items()}
    if "main" in roles or any(r not in ("coordinator", "worker", "verifier") for r in roles.values()):
        raise ValueError("Invalid roster or reserved workspace 'main'")
    run["branch"] = prefix + "main" if run["git"] else ""
    for name, member in run["members"].items():
        member["path"] = str(work / _name(name))
        member["branch"] = prefix + name if run["git"] and member["role"] == "worker" else ""
        member.setdefault("git_dir", "")

    receipt = directory / "workspaces.json"
    identity = dict(id=run["id"], root=str(root), git=run["git"], roles=roles)
    if receipt.is_symlink():
        raise RuntimeError("Invalid workspace receipt")
    if receipt.exists():
        record = json.loads(receipt.read_text(encoding="utf-8"))
        if record["identity"] != identity or run["base"] not in (record["approved"], record["base"]):
            raise RuntimeError("Workspace receipt belongs to a different run")
    else:
        if discover(root) != {"root": str(root), "git": run["git"], "base": run["base"]}:
            raise RuntimeError("Project or HEAD changed. Review a new plan before starting.")
        if any(work.iterdir()):
            raise RuntimeError("Refusing to adopt an existing workspace")
        if run["git"] and _git(root, "for-each-ref", "--format=%(refname)", f"refs/heads/{prefix}", f"refs/{prefix}"):
            raise RuntimeError("Swarm refs already exist. Start a new run.")
        record = dict(identity=identity, approved=run["base"], base=run["base"], ready=False)
        if run["git"]:
            record.update(checkout=_checkout(run), common=_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
            record["base"] = run["base"] or _snapshot(root, directory)
        _write_receipt(receipt, record)

    if run["git"]:
        # Keep the potentially large dirty-file inventory out of the mutable SQLite row.
        run.update(base=record["base"], checkout=str(receipt), common=record["common"])
        if _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir") != run["common"]:
            raise RuntimeError("Repository identity changed")
        branches = [run["branch"], *(m["branch"] for m in run["members"].values() if m["branch"])]
        found = _git(root, "for-each-ref", "--format=%(refname)", f"refs/heads/{prefix}")
        expected = {f"refs/heads/{name}" for name in branches}
        if not found and not record["ready"]:
            _git(root, "update-ref", "--no-deref", "--stdin",
                 stdin="".join(f"create {ref} {run['base']}\n" for ref in sorted(expected)))
        elif not expected.issubset(found.splitlines()):
            raise RuntimeError("A swarm branch is missing. Inspect the repository before continuing.")

    for member in run["members"].values():
        path = Path(member["path"])
        if run["git"] and member["role"] != "coordinator":
            if not path.exists() and not record["ready"]:
                if member["branch"]:
                    _git(root, "worktree", "add", str(path), member["branch"])
                else:
                    _git(root, "worktree", "add", "--detach", str(path), run["base"])
            _worktree(run, member)
            if not record["ready"] and (_head(path) != run["base"] or _changes(path)):
                raise RuntimeError(f"Incomplete or modified worktree at {path}. Inspect it before resuming.")
        else:
            _directory(path, create=not record["ready"])
    if not record["ready"]:
        _write_receipt(receipt, {**record, "ready": True})


def _workers(run):
    return {name: m for name, m in run["members"].items() if m["role"] == "worker"}


def _generated(path: Path) -> bool:
    return any(part in _CACHES for part in path.parts) or path.name.endswith(".pyc") or path.name == ".DS_Store"


def _virtualenv(fd: int) -> bool:
    """Recognize a Python environment by its layout, never by a guessed project name."""
    try:
        if not stat.S_ISREG(os.stat("pyvenv.cfg", dir_fd=fd, follow_symlinks=False).st_mode):
            return False
        with _read(fd, "pyvenv.cfg") as marker:
            if not re.search(rb"^home\s*=", marker.read(4096), re.MULTILINE):
                return False
        binaries = os.open("bin", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            # uv and venv normally use links. Never open or follow their targets.
            for entry in os.listdir(binaries):
                if re.fullmatch(r"python(?:3(?:\.\d+)?)?", entry):
                    mode = os.stat(entry, dir_fd=binaries, follow_symlinks=False).st_mode
                    if stat.S_ISLNK(mode) or (stat.S_ISREG(mode) and mode & 0o111):
                        return True
        finally:
            os.close(binaries)
    except (OSError, RuntimeError):
        pass  # A missing or unsafe marker does not exempt anything from normal checks.
    return False


def _changes(path, ignored=False) -> list[str]:
    args = ["status", "--porcelain", "--no-renames", "-z", "-uall", "--ignore-submodules=none"]
    if ignored:
        args.append("--ignored=matching")
    entries = _git(path, *args).split("\0")
    environments = set()
    for entry in entries:
        if entry[:2] not in ("??", "!!") or not entry.endswith(("/pyvenv.cfg", "/")):
            continue
        rel = Path(entry[3:])
        folder = rel if entry.endswith("/") else rel.parent
        if _generated(folder):
            continue
        try:
            with _dirfd(path, folder) as fd:
                if _virtualenv(fd):
                    environments.add(folder)
        except OSError:
            pass  # Keep unrecognized paths in the change list.
    changes = []
    for entry in entries:
        if not entry:
            continue
        if entry[:2] in ("??", "!!"):  # Tracked modifications always count.
            rel = Path(entry[3:])
            if _generated(rel) or any(rel.is_relative_to(env) for env in environments):
                continue
        changes.append(entry[3:])
    return changes


def _team(run) -> str:
    ref = f"refs/heads/{run['branch']}"
    value = _git(run["root"], "for-each-ref", "--format=%(objectname) %(symref)%(worktreepath)", ref)
    sha, _, other = value.partition(" ")
    if other or not sha:
        raise RuntimeError("The team branch must exist and stay unchecked out during a run")
    return sha


def _ancestor(root, first, second) -> bool:
    return _git(root, "merge-base", first, second, ok=(0, 1)) == first


def _landed(run, name):
    ref = f"refs/swarm/{run['id']}/landed/{name}"
    fields = _git(run["root"], "for-each-ref", "--format=%(refname) %(objectname) %(symref)", ref).split()
    return fields[1] if len(fields) == 2 and fields[0] == ref else ""


def _has_work(root, base, tip) -> bool:
    return bool(base and tip and tip != base and _git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", base, tip))


def landed_revision(run: dict, member_id: str) -> str:
    """Reconcile an interrupted Git landing from its atomic ref receipt without retrying it."""
    try:
        if not run["git"] or member_id not in _workers(run):
            return ""
        path = _worktree(run, dict(run["members"][member_id]))
        root, base, tip = run["root"], run["base"], _head(path)
        if _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir") != run["common"]:
            return ""
        if not tip or _landed(run, member_id) != tip or _changes(path):
            return ""
        team = _team(run)
        if _has_work(root, base, tip) and _ancestor(root, base, tip) and _ancestor(root, tip, team):
            return team
    except (KeyError, OSError, RuntimeError, ValueError):
        pass  # Missing or inconsistent evidence leaves the effect unconfirmed.
    return ""


def land(run: dict, member_id: str) -> str:
    """Merge independent work without touching a checkout. Retry an already-landed tip safely."""
    if member_id not in _workers(run):
        raise ValueError("Only workers can land changes")
    member = run["members"][member_id]
    if not run["git"]:
        files = _files(Path(member["path"]))
        if not files:
            raise RuntimeError("Save at least one file first")
        return _digest(files)
    path = _worktree(run, member)
    root, base, old, tip = run["root"], run["base"], _team(run), _head(path)
    if _changes(path) or not _has_work(root, base, tip):
        raise RuntimeError("Commit all worker changes before landing")
    if not _ancestor(root, base, old) or not _ancestor(root, base, tip):
        raise RuntimeError("Both branches must descend from the approved base")
    if _ancestor(root, tip, old):
        if _landed(run, member_id) != tip:
            raise RuntimeError("The team already had this commit. Land your own changes.")
        return old
    if _ancestor(root, old, tip):
        new = tip
    else:
        try:
            tree = _git(root, "merge-tree", "--write-tree", "--no-messages", old, tip)
        except RuntimeError as exc:
            raise RuntimeError(
                f"Automatic merge failed. With Git 2.38+ check for conflicts. In your own worktree run "
                f"git merge --no-edit {run['branch']}, resolve conflicts, commit, then retry."
            ) from exc
        new = _git(root, "commit-tree", tree, "-p", old, "-p", tip, "-m", f"Land @{member_id} in {run['id']}")
    _git(root, "update-ref", "--no-deref", "--stdin", stdin=(
        f"verify refs/heads/{member['branch']} {tip}\n"
        f"update refs/heads/{run['branch']} {new} {old}\n"
        f"update refs/swarm/{run['id']}/landed/{member_id} {tip}\n"
    ))
    return new


@contextmanager
def _dirfd(root: Path, relative=Path("."), create=False):
    """Open each component below root separately. Never descend through a link."""
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Unsafe output path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in relative.parts:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise RuntimeError(f"Expected a regular file at {name!r}")
    return os.fdopen(fd, "rb")


def _signature(source):
    mode = os.fstat(source.fileno()).st_mode & 0o111
    return f"{hashlib.file_digest(source, 'sha256').hexdigest()}+x{mode:03o}"


def _files(path: Path) -> dict:
    """Inventory paths, bytes and executable bits. Ignore generated files."""
    files = {}

    def fail(exc):
        raise RuntimeError(f"Cannot inventory {path}") from exc

    _directory(path)
    for here, dirs, names, fd in os.fwalk(path, onerror=fail, follow_symlinks=False):
        relative = Path(here).relative_to(path)
        if relative.parts and "pyvenv.cfg" in names and _virtualenv(fd):
            dirs.clear()
            continue
        dirs[:] = [d for d in dirs if d not in _CACHES]
        for d in dirs:
            if not stat.S_ISDIR(os.stat(d, dir_fd=fd, follow_symlinks=False).st_mode):
                raise RuntimeError(f"Unsupported directory link at {str(relative / d)!r}")
        for name in names:
            if _generated(Path(name)):
                continue
            rel = str(relative / name)
            try:
                with _read(fd, name) as source:
                    files[rel] = _signature(source)
            except (OSError, RuntimeError) as exc:
                raise RuntimeError(f"Cannot open {rel!r} as a regular file") from exc
    return files


def _copy(src: Path, rel: Path, dst: Path, target: Path, expected: str):
    """Publish complete files without clobbering anything, including after a crash."""
    try:
        with _dirfd(src, rel.parent) as source, _dirfd(dst, target.parent, create=True) as output:
            temp = f".swarm-{secrets.token_hex(12)}"
            fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600, dir_fd=output)
            try:
                with os.fdopen(fd, "w+b") as file, _read(source, rel.name) as data:
                    shutil.copyfileobj(data, file)
                    os.fchmod(file.fileno(), 0o600 | (os.fstat(data.fileno()).st_mode & 0o111))
                    file.seek(0)
                    if _signature(file) != expected:
                        raise RuntimeError(f"File changed during copy: {rel}")
                    os.fsync(file.fileno())
                try:
                    os.link(temp, target.name, src_dir_fd=output, dst_dir_fd=output, follow_symlinks=False)
                except FileExistsError:
                    with _read(output, target.name) as existing:
                        if _signature(existing) != expected:
                            raise RuntimeError(f"Refusing to replace existing output at {target}")
            finally:
                os.unlink(temp, dir_fd=output)
    except OSError as exc:
        raise RuntimeError(f"Cannot copy {target} safely: {exc.strerror}") from exc


def _inputs(run: dict, require_all: bool):
    manifests, sources, merged = {}, {}, {}
    for name, worker in _workers(run).items():
        path = Path(worker["path"])
        try:
            files = manifests[name] = _files(path)
        except (OSError, RuntimeError) as exc:
            raise RuntimeError(f"@{name}: {exc}. Keep regular deliverables here and generated dependencies in $TMPDIR.") from exc
        if not files and require_all:
            raise RuntimeError(f"@{name} has no deliverable files")
        for rel, signature in files.items():
            if rel in merged and signature != merged[rel]:
                raise RuntimeError(f"@{sources[rel][0]} and @{name} have conflicting versions of {rel!r}. Decide who owns it.")
            sources[rel] = name, path
            merged[rel] = signature
    for rel in merged:
        for parent in Path(rel).parents:
            if str(parent) in merged:
                raise RuntimeError(f"File/directory conflict: @{sources[str(parent)][0]} owns {str(parent)!r}, "
                                   f"@{sources[rel][0]} owns {rel!r}.")
    return _digest(manifests), sources, merged


def _archive(path):
    parent = _directory(path.parent.parent / "retired", create=True)
    return Path(tempfile.mkdtemp(prefix=f"{path.name}-", dir=parent)) / "work"


def prepare(run: dict, member_id: str) -> None:
    """Refresh only the verifier. Preserve changed workspaces in private storage."""
    member = run["members"][member_id]
    path = Path(member["path"])
    if member["role"] != "verifier":
        if member["role"] == "worker":
            if run["git"]:
                _worktree(run, member)
            else:
                _directory(path)
        return
    _directory(path.parent)
    if run["git"]:
        team = _team(run)
        # A supervisor can die after moving a dirty verifier or after creating
        # its replacement but before committing the new Git directory to SQLite.
        moved = _registered(member["git_dir"]).parent.parent == path.parent.parent / "retired"
        if not moved:
            _worktree(run, member)
            if _changes(path, ignored=True):
                _git(run["root"], "worktree", "move", str(path), str(_archive(path)))
                moved = True
        if moved:
            member.pop("tested", None)
            if not path.exists():
                _git(run["root"], "worktree", "add", "--detach", str(path), team)
            member["git_dir"] = ""
            _worktree(run, member)
        if _head(path) != team:
            member.pop("tested", None)
            _git(path, "checkout", "--detach", "--no-overwrite-ignore", team)
        return
    _directory(path, create=True)
    _, sources, merged = _inputs(run, require_all=False)
    try:
        current = _files(path)
    except RuntimeError:
        current = None  # Archive even a verifier containing unsupported outputs.
    if current != merged:
        member.pop("tested", None)
        if any(path.iterdir()):
            path.rename(_archive(path))
            path.mkdir(mode=0o700)
        for rel, signature in merged.items():
            owner, source = sources[rel]
            try:
                _copy(source, Path(rel), path, Path(rel), signature)
            except RuntimeError as exc:
                raise RuntimeError(f"@{owner}: {exc}") from exc


def evidence(run: dict) -> str:
    """Return the tested artifact identity or explain why verification cannot count."""
    verifier = next((m for m in run["members"].values() if m["role"] == "verifier"), None)
    if not verifier or not _workers(run):
        raise ValueError("Verification requires a verifier and at least one worker")
    if not run["git"]:
        digest, _, merged = _inputs(run, require_all=True)
        if _files(Path(verifier["path"])) != merged:
            raise RuntimeError("Verifier inputs differ from the workers' files. Wake the verifier to refresh them.")
        return digest
    path = _worktree(run, verifier)
    team = _team(run)
    if _head(path) != team or _changes(path, ignored=True):
        raise RuntimeError(f"Verifier must test a clean checkout of {team}. Wake it to refresh.")
    for name, member in _workers(run).items():
        worker = _worktree(run, member)
        tip = _head(worker)
        if (not tip or tip == run["base"] or tip != _landed(run, name)
                or not _ancestor(run["root"], tip, team) or _changes(worker)):
            raise RuntimeError(f"@{name} must commit and swarm_land its latest work")
    return team


def collect(run: dict) -> str:
    """Return the branch or export worker files, keeping member subdirectories."""
    if run["git"]:
        return run["branch"]
    root = _directory(Path(run["root"]))
    output = Path("swarm-output") / _name(run["id"])
    for name, member in _workers(run).items():
        path = _directory(Path(member["path"]))
        for rel, signature in _files(path).items():
            _copy(path, Path(rel), root, output / _name(name) / rel, signature)
    return str(root / output)
