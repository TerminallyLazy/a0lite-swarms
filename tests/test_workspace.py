"""Real Git and filesystem acceptance checks. All repositories are disposable."""

import copy
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from swarm import workspace as ws


def git(path, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", *args], cwd=path, text=True
    ).strip()


class Workspaces(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        self.enterContext(patch.dict(os.environ, dict(PATH=os.environ["PATH"], HOME=str(home)), clear=True))
        self.root = home / "project with spaces"
        self.root.mkdir()
        self.directory = home / "private"

    def plan(self, mode="git"):
        if mode != "folder":
            git(self.root, "init", "-q", "-b", "main")
            (self.root / "note").write_text("initial")
            git(self.root, "add", "note")
            if mode == "git":
                git(self.root, "commit", "-qm", "base")
        members = {"coordinator": {"role": "coordinator"}, "verify": {"role": "verifier"},
                   "impl": {"role": "worker"}, "tests": {"role": "worker"}}
        self.run_data = dict(ws.discover(self.root), members=members, id="example-12")
        return self.run_data

    def path(self, name):
        return Path(self.run_data["members"][name]["path"])

    def commit(self, name, file, content):
        path = self.path(name)
        (path / file).write_text(content)
        git(path, "add", file)
        git(path, "commit", "-qm", name)
        return git(path, "rev-parse", "HEAD")

    @unittest.skipUnless(shutil.which("git"), "requires git")
    def test_parallel_landings_recovery_and_latest_evidence(self):
        run = self.plan()
        (self.root / "note").write_text("staged")
        git(self.root, "add", "note")
        (self.root / "note").write_text("dirty")
        before = (self.root / ".git/index").read_bytes()
        approved = copy.deepcopy(run)
        with patch.object(ws, "_worktree", side_effect=RuntimeError("interrupt")), self.assertRaisesRegex(RuntimeError, "interrupt"):
            ws.setup(self.directory, approved)
        ws.setup(self.directory, run)
        ws.prepare(run, "verify")
        first = self.commit("impl", "impl.py", "answer = 42")
        self.assertEqual("", ws.landed_revision(run, "impl"))
        self.assertEqual(first, ws.land(run, "impl"))
        ws.prepare(run, "verify")
        with self.assertRaisesRegex(RuntimeError, "@tests"):
            ws.evidence(run)
        second = self.commit("tests", "test_impl.py", "from impl import answer")
        merged = ws.land(run, "tests")
        self.assertEqual(git(self.root, "show", "-s", "--format=%P", merged), f"{first} {second}")
        self.assertEqual(merged, ws.landed_revision(run, "impl"))
        code = self.path("impl") / "impl.py"
        code.write_text("pending amendment")
        self.assertEqual("", ws.landed_revision(run, "impl"))
        code.write_text("answer = 42")
        self.assertEqual(merged, ws.land(run, "impl"))
        with self.assertRaisesRegex(RuntimeError, "clean checkout"):
            ws.evidence(run)
        ws.prepare(run, "verify")
        self.assertEqual(merged, ws.evidence(run))
        run["members"]["verify"]["tested"] = {"revision": merged}
        (self.path("verify") / "impl.py").write_text("pass")
        with self.assertRaisesRegex(RuntimeError, "clean checkout"):
            ws.evidence(run)
        ws.prepare(copy.deepcopy(run), "verify")  # Crash before committing the replacement Git directory.
        ws.prepare(run, "verify")
        self.assertNotIn("tested", run["members"]["verify"])
        self.assertEqual(merged, ws.evidence(run))
        self.assertTrue(any((self.directory / "retired").glob("*/work/impl.py")))
        ws.setup(self.directory, run)
        self.assertEqual(ws.collect(run), "swarm/example-12/main")
        self.assertEqual(before, (self.root / ".git/index").read_bytes())
        self.assertEqual("", ws.checkout_changes(run))
        (self.root / "note").write_text("other user edit")
        self.assertIn("note", ws.checkout_changes(run))
        self.commit("tests", "test_impl.py", "assert False")
        self.assertEqual("", ws.landed_revision(run, "tests"))
        with self.assertRaisesRegex(RuntimeError, "@tests"):
            ws.evidence(run)

    @unittest.skipUnless(shutil.which("git"), "requires git")
    def test_conflict_keeps_both_tips_and_never_moves_user_branch(self):
        run = self.plan()
        ws.setup(self.directory, run)
        first = self.commit("impl", "note", "left")
        ws.land(run, "impl")
        other = self.commit("tests", "note", "right")
        with self.assertRaisesRegex(RuntimeError, "conflict"):
            ws.land(run, "tests")
        self.assertEqual(first, git(self.root, "rev-parse", run["branch"]))
        self.assertEqual(other, git(self.path("tests"), "rev-parse", "HEAD"))
        self.assertEqual(run["base"], git(self.root, "rev-parse", "HEAD"))
        with self.assertRaisesRegex(RuntimeError, "already exist"):
            ws.setup(self.directory.parent / "foreign", run)

    @unittest.skipUnless(shutil.which("git"), "requires git")
    def test_unborn_snapshot_has_private_index(self):
        run = self.plan("unborn")
        (self.root / "note").write_text("working")
        (self.root / ".env").write_text("excluded")
        (self.root / "temp.key").write_text("excluded")
        ws.setup(self.directory, run)
        ws.setup(self.directory, run)
        self.assertEqual(git(self.root, "ls-tree", "-r", "--name-only", run["base"]), "note")
        self.assertEqual("working", (self.path("impl") / "note").read_text())
        self.assertEqual("initial", git(self.root, "show", ":note"))
        self.assertEqual("", ws.discover(self.root)["base"])
        self.assertEqual("", ws.checkout_changes(run))

    def test_folder_proof_covers_modes_conflicts_and_content(self):
        run = self.plan("folder")
        ws.setup(self.directory, run)
        ws.prepare(run, "verify")
        cache = self.path("tests") / "__pycache__"
        cache.mkdir()
        (cache / "empty.pyc").touch()
        code = self.path("impl") / "start.sh"
        code.write_text("echo hello")
        with self.assertRaisesRegex(RuntimeError, "@tests"):
            ws.evidence(run)
        (self.path("tests") / "test.sh").write_text("sh start.sh")
        ws.prepare(run, "verify")
        proof = ws.evidence(run)
        code.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, "differ"):
            ws.evidence(run)
        ws.prepare(run, "verify")
        self.assertNotEqual(proof, ws.evidence(run))
        self.assertEqual(0o111, (self.path("verify") / "start.sh").stat().st_mode & 0o111)
        (self.path("tests") / "start.sh").write_text("different")
        with self.assertRaisesRegex(RuntimeError, "@impl and @tests.*conflict.*start.sh"):
            ws.evidence(run)

    def test_custom_python_environment_is_not_a_deliverable(self):
        run = self.plan("folder")
        ws.setup(self.directory, run)
        worker = self.path("impl")
        env = worker / ".build-tools"
        (env / "bin").mkdir(parents=True)
        (env / "pyvenv.cfg").write_text("home = /opt/python\n")
        (env / "bin" / "python3").symlink_to("/opt/python/bin/python3")
        (worker / "env").mkdir()
        (worker / "env" / "settings.py").write_text("enabled = True")
        (self.path("tests") / "test.py").write_text("from env import settings")
        ws.prepare(run, "verify")
        self.assertTrue(ws.evidence(run))
        output = Path(ws.collect(run)) / "impl"
        for destination in (self.path("verify"), output):
            self.assertFalse((destination / env.name).exists())
            self.assertTrue((destination / "env" / "settings.py").is_file())
        # A symlink masquerading as an environment marker cannot hide worker files.
        (env / "pyvenv.cfg").unlink()
        (env / "pyvenv.cfg").symlink_to(worker / "env" / "settings.py")
        with self.assertRaisesRegex(RuntimeError, "@impl.*build-tools/pyvenv.cfg.*regular file"):
            ws.prepare(run, "verify")

    def test_collection_confines_sources_and_targets_and_is_repeatable(self):
        run = self.plan("folder")
        ws.setup(self.directory, run)
        nested = self.path("impl") / "folder"
        nested.mkdir()
        (nested / "file").write_text("data")
        (self.root / "swarm-output").symlink_to(self.root.parent)
        with self.assertRaisesRegex(RuntimeError, "safely"):
            ws.collect(run)
        self.assertFalse((self.root.parent / run["id"]).exists())
        (self.root / "swarm-output").unlink()
        output = Path(ws.collect(run))
        self.assertEqual(str(output), ws.collect(run))
        delivered = output / "impl" / "folder" / "file"
        self.assertEqual("data", delivered.read_text())
        delivered.write_text("existing")
        with self.assertRaisesRegex(RuntimeError, "replace"):
            ws.collect(run)
        self.assertEqual("existing", delivered.read_text())
        (nested / "link").symlink_to(delivered)
        with self.assertRaisesRegex(RuntimeError, "regular file"):
            ws.collect(run)
