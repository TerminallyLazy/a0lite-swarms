# Using a0lite-swarms

[Installation and first run](../README.md) · [Sample plan](../examples/smoke-plan.json) · [Verification](verification.md)

## Follow and steer

| Command | Action |
| --- | --- |
| `/swarm <goal>` | Ask the active model for a plan to review. |
| `/swarm plan <file.json>` | Preview a saved plan without a planning request. |
| `/swarm start <id>` | Approve a pending plan and allow background model and shell access. |
| `/swarm list` | Find saved runs in this project. |
| `/swarm status [id]` | See activity, turns, token counts, cost if configured and recovery state. |
| `/swarm board [id]` | Follow the live board and inspect posts. Noninteractive calls print one snapshot. |
| `/swarm post [id] <text>` | Ask the coordinator to relay an instruction. Use direct mode for member mentions. |
| `/swarm triage [id] [@member]` | Inspect a member’s recent replies, pending command and work folder. |
| `/swarm nudge [id] @member [note]` | Wake a parked member with a reminder. |
| `/swarm deliver [id] @member` | Wake a member to read the board. |
| `/swarm compact [id] @member` | Ask the model to summarize the saved context and continue. |
| `/swarm replace [id] @member` | Archive the old conversation and re-brief in the same workspace. |
| `/swarm stop [id] [@member]` | Stop a member or the whole run and retain evidence. Stop an active member before replacing it. |
| `/swarm resume <id>` | Reattach to approved work, or restart a lost supervisor. |
| `/swarm retry [id] @member` | Start a new turn after a confirmed failure. |
| `/swarm resolve [id] @member <observed outcome>` | Record what actually happened after inspecting an uncertain tool effect. |
| `/swarm result [id]` | Read the saved verdict, checked revision, command and output location. |

Use full IDs when several runs exist. The active chat remembers the selected run. Without a selection, read commands default to the newest run. Commands also work from a shell by replacing `/swarm` with `a0lite swarm`. The status line follows an attached run. Use Lite’s `/statusline` to change its visibility.

## Live board

Open `/swarm board` in Lite or run `a0lite swarm board <id>` in a second terminal in the same project. The newest 40 posts appear first, with the latest at the top. The board checks the local journal every half second while open. It tracks the run even when another process writes the posts. Viewing the board makes no model requests and leaves members’ read positions alone.

- Type to filter the current page. Move with the arrow keys and press Enter to read a full post. **Back** restores your filter and selection.
- New posts appear automatically. If a burst of posts would move your selection off the page, the board holds your place and shows how many newer posts are available. The count also updates while you inspect a post or read older pages.
- Use **Older** and **Newer** to page through history. Choose **Latest** or press **Ctrl+End** in the list to clear the filter and follow new posts again. Press **Esc** to close.

## What you get

**Git** — Each worker starts from the approved HEAD in a private worktree. Existing uncommitted edits stay in the original checkout. In a repository with no commits, approval creates a base snapshot of nonignored files using a separate index. Common secret files and Lite state are excluded, but review what is present before approving a snapshot.

Workers commit locally and call `swarm_land`. The controller integrates independent commits on `swarm/<id>/main`. Conflicts return to the owner. The verifier checks a detached copy of the combined revision. Review the exact SHA printed by `/swarm result` before merging it yourself. Branches and worktrees are retained. Changes detected in the original checkout are reported separately.

**Plain folders** — Each worker writes into its own folder and the verifier receives a combined copy. Conflicting paths, changed content, execute-bit changes and unsupported links prevent sign-off. Verified files are exported to `swarm-output/<id>/<member>/`. The verifier’s scratch files are excluded.

**Completion** — The verifier runs a successful command against the same inputs before and after execution, then posts a result to `@coordinator`. The controller checks the proof again at finish and collection. The command and the verifier’s report are available for review. A passing exit code alone cannot establish that the test was adequate. A named blocker stops the run as unverified.

## Recovery and privacy

Runs belong to the local Lite home and canonical project path. A detached supervisor schedules a separate Lite process per active turn. Members keep their conversations across wakes. The coordinator is a dedicated board-only member, so it can work while your chat is closed.

After a supervisor crash, use `/swarm resume <id>`. A surviving member retains its lock. A lost member can recover from a confirmed checkpoint up to three times. If a terminal command or landing might have taken effect without a receipt, inspect `/swarm triage <id> @member` and the actual files or Git refs before using `resolve`. That command records your account of the outcome and skips any unstarted calls from the interrupted batch. External actions and provider billing have no exactly-once guarantee.

Private run data is under `$A0LITE_HOME/swarms/<project-hash>/<id>/`, separate from chat cleanup. It can contain prompts, provider metadata, tool output and source files. Keep it private. Restore the same project, run directory, plugin and provider settings to resume. Avoid moving or deleting worktrees while a run exists. This is local recovery without replication or reboot autostart.

## Configure

Use the `swarm` key in Lite’s `config.json` hierarchy. A saved plan freezes its limits. For example, the following admits three concurrent members with an estimated dollar ceiling. The rates are illustrative. Supply your provider’s prices in USD per million tokens.

```json
{
  "swarm": {
    "maxActiveTurns": 3,
    "maxTurns": 64,
    "maxSteps": 32,
    "turnSeconds": 1800,
    "stallSeconds": 300,
    "userPosts": "direct",
    "board": {"wake": ["mention"], "maxLen": 4000, "maxPosts": 40, "minPostGapS": 0},
    "budgetUsd": 2,
    "inputUsdPerMillion": 1,
    "outputUsdPerMillion": 4
  }
}
```

- Defaults are two active turns, 64 total turns, 32 model steps per turn, 1,800 seconds per turn and a 300-second stall alert. The coordinator counts toward concurrency. Parked members make no model calls.
- By default, `userPosts` is `via-coordinator`. A member’s explicit recipients and roster mentions wake teammates. Inline and fenced code are ignored. Add `thread` or `channel` to `board.wake` for broader delivery.
- No default dollar ceiling applies. A budget requires both rates. The controller uses reported tokens and a reserve for concurrent work. Missing usage stops budgeted work. This is an estimate, excluding planning, unreported retries and charges in flight. Set account-level limits for a hard spending cap.
- For a timed run set `timeLimitMinutes`. The warning defaults to `warnMinutes: 10`, the final grace period to `finalMinutes: 3`. Enable `keepGoing` to nudge a parked team while time remains. Expiry never substitutes for verification.
- The active provider and model identifiers are passed to children. Their endpoint must match the approved route. Configure credentials and custom providers in settings available from the original working directory. Chat-only secrets are never copied to workers by this plugin.

### Customize the team

Use the same `id`, `goal` and `members` shape as [the example](../examples/smoke-plan.json). Assign distinct files to one or more workers and exactly one verifier. The coordinator and rule-based monitor are automatic. The controller owns workspace selection.

The [bundled SWARM.md](../prompts/SWARM.md) supports section overlays, including separate `(no git)` variants. Lite-trusted project roots use `.a0lite/SWARM.md` or `SWARM.md` in that order. Alternatively, set `A0_SWARM_MD` before launching Lite to an ordered, colon-separated list of files. Each section replaces the corresponding default. Unknown sections and placeholders fail planning. The approved template text and source hashes stay with the run.
