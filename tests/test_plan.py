import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from swarm import plan


ROOT = Path("/work/app")
SMOKE = Path(__file__).resolve().parents[1] / "examples" / "smoke-plan.json"


def sample(git=True):
    proposal = plan.validate(json.loads(SMOKE.read_text()), ROOT)
    members = {"coordinator": {"role": "coordinator"}}
    for item in proposal["members"]:
        name = item["id"]
        members[name] = dict(item, path=f"/work/run/{name}", branch=f"swarm/run/{name}" if git else "")
    return dict(proposal, root=str(ROOT), members=members, git=git, branch="swarm/run/main" if git else "",
                policy=plan.policy({}), prompts=plan.prompts([]))


class PlanTests(unittest.TestCase):
    def test_planner_json_example_is_runnable_and_paths_are_relative(self):
        for git in (False, True):
            prompt = plan.planning_prompt('Fix "csv"\nwith commas', git)
            example = json.loads(next(line for line in prompt.splitlines() if line.startswith("{")))
            example["id"] = "  Parse Csv! "
            example["members"][0]["brief"] = "Edit /work/app/src/csv.py and leave /work/app-v2/ alone."
            validated = plan.validate(example, ROOT)
            self.assertEqual(validated["id"], "parse-csv")
            self.assertEqual(validated["members"][0]["brief"], "Edit src/csv.py and leave /work/app-v2/ alone.")
            self.assertEqual("swarm_land" in prompt, git)

    def test_malformed_roles_and_authority_overrides_are_refused(self):
        proposal = json.loads(SMOKE.read_text())
        worker, peer, verifier = proposal["members"]
        invalid = [[worker], [verifier], [worker, verifier, dict(verifier, id="checker")],
                   [worker, dict(peer, id="Impl"), verifier], [worker, dict(verifier, role="coordinator")]]
        for fields in ({"brief": " "}, {"workspace": "shared"}, {"id": "../path"}, {"id": "MAIN"},
                       {"id": "supervisor"}, {"id": "user"}, {"brief": "\x1b[31mhidden"}):
            invalid.append([dict(worker, **fields), verifier])
        for members in invalid:
            with self.subTest(members=members), self.assertRaises(ValueError):
                plan.validate(dict(proposal, members=members), ROOT)
        with self.assertRaises(ValueError):
            plan.validate(dict(proposal, policy={"budgetUsd": 8}), ROOT)

    def test_roster_drives_parallelism_unless_user_sets_a_limit(self):
        defaults = plan.policy({})
        self.assertIsNone(defaults["maxActiveTurns"])
        self.assertIsNone(defaults["maxTurns"])
        self.assertEqual(defaults["userPosts"], "direct")
        self.assertEqual(defaults["board"]["wake"], ["mention"])
        self.assertEqual(plan.policy({"maxActiveTurns": None, "maxTurns": None}), defaults)
        limits = {"maxActiveTurns": 2, "maxTurns": 64, "userPosts": "via-coordinator"}
        self.assertEqual(plan.policy(limits), defaults | limits)
        valid = plan.policy({"board": {"wake": ["thread", "mention", "thread"], "maxPosts": 5},
                             "budgetUsd": 2, "inputUsdPerMillion": 1, "outputUsdPerMillion": 3.5})
        self.assertEqual(valid["board"], {"wake": ["thread", "mention"], "maxPosts": 5})
        for settings in ({"maxTurns": False}, {"maxActiveTurns": 0}, {"maxSteps": None},
                         {"maxSteps": 0}, {"board": {"wake": []}}, {"board": {"maxPost": 3}},
                         {"board": {"minPostGapS": -1}}, {"budgetUsd": 2}, {"timeLimitMinutes": float("inf")},
                         {"budgetUsd": 3, "inputUsdPerMillion": 1, "outputUsdPerMillion": float("nan")}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                plan.policy(settings)

    def test_prompt_snapshot_survives_edits_and_restores_defaults(self):
        run = sample()
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "A.md", Path(tmp) / "B.md"
            first.write_text("## team\nHi @{{id}}\n## board\n\n## tool: post_message\nHello {{role}}")
            second.write_text("## team\n{{workers}} join @{{verifier}}")
            run["prompts"] = json.loads(json.dumps(plan.prompts([first, second])))
            second.write_text("## team\nChanged")
            self.assertNotEqual(run["prompts"]["hash"], plan.prompts([first, second])["hash"])
            for text in ("## wake\n{{typo}}", "## role: rogue\nTest", "## tool: terminal\nTest",
                         "## tool: read_board\nRead\n### wrong\nTest"):
                first.write_text(text)
                with self.assertRaisesRegex(ValueError, "A.md"):
                    plan.prompts([first])
        rendered = plan.render(run, "impl")
        self.assertIn("@impl, @tests join @verifier", rendered)
        self.assertIn("swarm_land", rendered)
        self.assertNotIn("Read new posts", rendered)
        self.assertIn("Hello worker", plan.render(run, "impl", "tool: post_message"))

    def test_git_and_folder_verification_are_distinct(self):
        for git in (False, True):
            run = sample(git)
            worker = plan.render(run, "impl")
            verifier = plan.render(run, "verifier")
            self.assertEqual("swarm_land" in worker, git)
            self.assertEqual("git rev-parse HEAD" in verifier, git)
            self.assertEqual("their combined files" in verifier, not git)
            self.assertIn('kind="result"', verifier)
            self.assertIn("@coordinator", verifier)
            coordinator = plan.render(run, "coordinator")
            self.assertIn("no terminal", coordinator)
            self.assertIn("swarm_manage", coordinator)
            self.assertNotIn("swarm_manage", worker)

    @patch("swarm.plan.time.time", return_value=1000)
    def test_after_restart_the_finish_window_uses_the_original_deadline(self, _):
        run = sample()
        run.update(policy=plan.policy({"timeLimitMinutes": 30, "warnMinutes": 5}), deadline=1600)
        self.assertIn("last 5 minutes", plan.render(run, "coordinator", "wake: coordinator"))
        self.assertIn("10 minutes", plan.render(run, "impl", "time-warning"))
        run["deadline"] = 1300
        self.assertNotIn("last 5 minutes", plan.render(run, "coordinator", "wake: coordinator"))
