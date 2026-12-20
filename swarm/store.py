"""Private per-run database, process leases and durable conversation checkpoints."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

ACTIVE = {"starting", "working"}
FINAL = {"done", "stopped"}
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,48}")
SCHEMA = """
CREATE TABLE state (id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL);
CREATE TABLE history (member TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE posts (seq INTEGER PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE events (seq INTEGER PRIMARY KEY, ts REAL, member TEXT, kind TEXT, data TEXT);
PRAGMA user_version=1;
"""


def _private(path):
    path.mkdir(exist_ok=True, mode=0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError(f"Expected a private directory owned by you at {path}")


def project(home: Path, root: Path) -> Path:
    """Do not let repository content supply a run database, lock or supervisor path."""
    return home / "swarms" / hashlib.sha256(os.fsencode(root.resolve())).hexdigest()[:24]


def locate(base: Path, name: str) -> Path:
    if not ID.fullmatch(name):
        raise ValueError("Invalid swarm id")
    directory = base / name
    for path in (base.parent, base, directory):
        if not path.is_dir():
            raise ValueError(f"No such swarm in this project: {name}")
        _private(path)
    info = (directory / "run.db").lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError("Unsafe swarm database")
    return directory


def runs(base: Path):
    if base.is_dir():
        for child in base.iterdir():
            if ID.fullmatch(child.name) and (child / "run.db").exists():
                yield locate(base, child.name)


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def roster(members, now):
    coordinator = {"id": "coordinator", "role": "coordinator", "brief": "Coordinate the team and report verified work."}
    return {m["id"]: dict(m, state="waiting", cursor=0, wake=0, served=0, turns=0, steps=0,
                          recoveries=0, input=0, output=0, activity="", token="", started=0,
                          inflight=None, last_progress=now) for m in [coordinator, *members]}


def create(base: Path, plan: dict, *, start=False) -> Path:
    base.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(base.parent)
    _private(base)
    run_id = f"{plan['id'][:32]}-{secrets.token_hex(5)}"
    if not ID.fullmatch(run_id):
        raise ValueError("Invalid plan id")
    directory = Path(tempfile.mkdtemp(prefix=".staging-", dir=base))
    now = time.time()
    run = dict(plan, id=run_id, created=now, phase="planned", members=roster(plan["members"], now),
               turns=0, cost=0, seq=0, summary="", last_progress=now)
    if start:
        run.update(approved=now, autonomous=True, phase="preparing" if plan["members"] else "planning")
    file = directory / "run.db"
    file.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(file)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        db.execute("INSERT INTO state VALUES(1,?)", (encode(run),))
        if start:
            Tx(db).event("approved", source="goal" if run["phase"] == "planning" else "team")
        db.commit()
    return directory.rename(base / run_id)


@contextmanager
def lease(directory: Path, key: str):
    """A kernel lock survives parent death, and vanishes with the actual owner."""
    if not ID.fullmatch(key):
        raise ValueError("Invalid lease")
    fd = os.open(directory / (key + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def live(directory: Path, key="supervisor") -> bool:
    with lease(directory, key) as acquired:
        return not acquired


def executing(directory: Path, member: dict) -> bool:
    """An interrupted member's terminal runner may still own its pending call."""
    invocation = (member.get("inflight") or {}).get("invocation")
    return bool(invocation and live(directory, "command-" + invocation))


class LostLease(RuntimeError):
    pass


class Tx:
    def __init__(self, db):
        self.db = db
        self.run = json.loads(db.execute("SELECT data FROM state WHERE id=1").fetchone()[0])

    def event(self, kind, member="system", **data):
        self.db.execute("INSERT INTO events(ts,member,kind,data) VALUES(?,?,?,?)",
                        (time.time(), member, kind, encode(data)))

    def history(self, name):
        row = self.db.execute("SELECT data FROM history WHERE member=?", (name,)).fetchone()
        return json.loads(row[0]) if row else []

    def save(self, name, messages):
        self.db.execute("INSERT OR REPLACE INTO history VALUES(?,?)", (name, encode(messages)))

    def posts(self, after=0, limit=-1):
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT data FROM posts WHERE seq>? ORDER BY seq LIMIT ?", (after, limit))]


@contextmanager
def transaction(directory: Path, owner=None, *, write=True, timeout=30):
    """Fence every child write. One commit covers a post, its wakes and the tool receipt."""
    uri = (directory / "run.db").as_uri() + ("?mode=rw" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None)) as db:
        db.execute("PRAGMA synchronous=FULL")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise RuntimeError("Unsupported swarm database version")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        tx = Tx(db)
        run = tx.run
        if run["id"] != directory.name:
            raise ValueError("Swarm directory and database do not match")
        if owner:
            name, token = owner
            member = run["members"][name]
            if (not token or member["token"] != token or member["state"] not in ACTIVE
                    or run["phase"] != "running"):
                raise LostLease("This turn no longer owns the member")
        before = encode(run) if write else None
        yield tx
        if write and (data := encode(run)) != before:
            db.execute("UPDATE state SET data=? WHERE id=1", (data,))
        db.commit()


def snapshot(directory: Path):
    with transaction(directory, write=False) as tx:
        return tx.run
