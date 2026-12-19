"""Regression cases adapted from pi-swarm test/guard.test.ts (Apache-2.0)."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from swarm.guard import check, environment


class GuardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.workspace = root / "run" / "work" / "worker"
        self.scratch = root / "run" / "scratch" / "worker"
        for path in (self.workspace, self.scratch):
            path.mkdir(parents=True)
        (self.workspace / "outside").symlink_to(root, target_is_directory=True)

    def check_all(self, commands, *, allow=False, verifier=False):
        for command in commands:
            with self.subTest(command=command, verifier=verifier):
                if allow:
                    check(command, self.workspace, self.scratch, verifier=verifier)
                else:
                    with self.assertRaises(ValueError):
                        check(command, self.workspace, self.scratch, verifier=verifier)

    def test_common_workflows(self):
        self.check_all([
            "mkdir -p src && cd src && touch 'a b.py' && cd .. && chmod +x 'src/a b.py'",
            "echo '2 > 1' > local.txt 2>&1 | head -20 # sleep 10",
            "cat > script.py <<'PY'\nprint('$(git push)')\n# cd ../other\nPY\npython3 script.py",
            "cat <<-EOF >>notes\n\tsleep 5\n\tEOF",
            "python3 - <<'PY'\nprint('swarm')\nPY",
            "cp ../teammate/a.py . && python3 -m unittest -v 2>&1 | tail",
            "cat /etc/hosts > \"$TMPDIR/a\" && cd \"${TEMP}\" && rm a",
            "printf 'a\\nb' > \"$PWD/file\" && head file > /dev/null",
            "command -v sleep && rg 'sleep 5' .",
            "git -C . --no-pager status && git diff --stat && git branch --show-current",
            "git log --oneline --max-count=3 && echo \"$(git rev-parse --short HEAD)\"",
        ], allow=True, verifier=True)

    def test_no_branch_movement_or_git_config(self):
        updates = [
            "git add -A && git commit -m 'add CLI; sleep test'",
            "git merge --no-edit swarm/run/main",
            "git merge --abort",
        ]
        self.check_all(updates, allow=True)
        self.check_all(updates, verifier=True)
        self.check_all([
            "git merge --no-edit swarm/other/main",
            "git push . HEAD:swarm/run/main", "git fetch origin", "git worktree remove ../other",
            "git branch -D main", "git -c a=b status", "git checkout --detach main",
            "git config user.name other", "git stash", "git remote add example ../sibling",
            "unset GIT_DIR", "export GIT_INDEX_FILE=index", "env -u GIT_WORK_TREE git status",
            "GIT_CONFIG_COUNT=0 git commit -m unsafe", "unset GIT_CONFIG_VALUE_0",
            "GIT_DIR=../other git add .", "git --work-tree=/ status", "git -C .. status",
            "git log --output=../escape", "echo data >.git", "rm -rf .git/refs",
        ])

    def test_visible_escapes(self):
        self.check_all([
            "cd", "cd -", "cd .. && git status", "cd outside && mkdir x", "echo x > outside/new",
            "cd sub && cd .. && rm ../other", "(cd sub && touch x) && mv ../a .",
            "echo $((1 + 2)) >> ../escaped", "tee -a /tmp/dump", "touch ~", "cp x -t /tmp",
            "echo x 2>&1 >/tmp/out", "echo x &>/tmp/out", "echo x >| /tmp/out",
            "chmod 777 ../file", "ln -s /tmp outside", "sed -i 's/a/b/' ../f", "dd of=../f",
            "rm -rf $PWD", "curl -o ../file example.test", "wget --output-document=../file example.test",
            "find .. -delete", "printf x | xargs -n 1 git push",
            "cat <<'EOF'\nexample\nEOF\nrm ../escaped", "cat <<EOF\n$(cd ..)\nEOF",
            "bash -lc 'cd .. && rm file'", "echo \"$(git push)\"", "ls `cd .. && pwd`",
            "while :; do sleep 2; done", "command -- sleep 30", "env X=test /bin/sleep 5",
            "sudo rm local", "a0lite swarm status", "uv run a0", "python3 -m a0lite",
            "python3 script.py &", "echo 'unterminated", "cat <<EOF\nmissing",
        ])

    @unittest.skipUnless(shutil.which("git"), "Git is needed to check the actual worktree pin")
    def test_fresh_native_terminal_environment(self):
        inherited = {
            "PS1": "[a0:marker:$?]", "A0_SWARM_RUN": "run", "A0LITE_SESSION": "session",
            "OPENAI_API_KEY": "synthetic", "GIT_INDEX_FILE": "other-index", "GIT_DIR": "unrelated",
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "other",
            "PATH": os.environ["PATH"], "HOME": str(self.scratch),
        }
        clean = environment(inherited, self.workspace, self.scratch, "")
        self.assertEqual(clean["PS1"], inherited["PS1"])
        self.assertEqual(clean["TMPDIR"], str(self.scratch))
        self.assertFalse(set(clean) & {"A0LITE_SESSION", "A0_SWARM_RUN", "GIT_DIR", "GIT_INDEX_FILE", "OPENAI_API_KEY"})
        subprocess.run(["git", "init", "-q", self.workspace], check=True, env=clean)
        pinned = environment(inherited, self.workspace, self.scratch, str(self.workspace / ".git"))
        found = subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"], env=pinned, cwd=self.scratch, text=True
        )
        self.assertEqual(Path(found.strip()).resolve(), self.workspace)
        self.assertEqual(pinned["GIT_AUTHOR_EMAIL"], "swarm@localhost")
        # A child Git inherits all three options even in a separate test repository.
        fixture = self.scratch / "nested"
        subprocess.run(["git", "init", "-q", fixture], env=clean, check=True)
        settings = subprocess.check_output(
            ["sh", "-c", "git config --get-regexp '^(core\\.(hookspath|fsmonitor)|commit\\.gpgsign)$'"],
            env=clean, cwd=fixture, text=True,
        ).splitlines()
        for setting in ("core.hookspath /dev/null", "core.fsmonitor false", "commit.gpgsign false"):
            self.assertIn(setting, settings)
