# Using a0lite-swarms

[Installation and first run](../README.md) · [Sample plan](../examples/smoke-plan.json) · [Verification](verification.md)

## Start a team

`/swarm <goal>` authorizes provider requests and shell commands under your account. Lite saves the goal, provider route, project, policy and prompts, then returns control while the detached planner chooses a roster. Workers can run in parallel. A separate verifier checks the combined deliverable, and the coordinator keeps moving work forward without waiting for the chat.

Try `/swarm Write a CLI that counts rows in a CSV file and verify it on a header-only file and a file with quoted newlines.`

The regular Lite agent also knows the plugin. Ask it to run a team, read the board, send a correction to a named worker or investigate a stall. Its native tools are `swarm_plan`, `swarm_status` and `swarm_manage`. You can keep working in the same chat while a team runs. Closing the terminal leaves the supervisor running. When you reopen Lite in the same project, it can deliver an outstanding question or final report. A one-shot shell command prints a run ID so you can also inspect it later.

## Follow and steer

| Command | Action |
| --- | --- |
| `/swarm <goal>` | Start background planning and execution immediately. |
| `/swarm -- <goal>` | Start a goal whose first word matches a subcommand. |
| `/swarm plan <file.json>` | Preview a saved plan without a planning request. |
| `/swarm start <id>` | Approve a pending plan and allow background model and shell access. |
| `/swarm list` | Find saved runs in this project. |
| `/swarm status [id]` | Follow member activity, turns, tokens, estimated cost when available and recovery state live. |
| `/swarm status pin [id]` | Keep a compact live panel above Lite’s status line in this chat. |
| `/swarm status unpin` | Hide the panel and clear the chat preference. |
| `/swarm status once [id]` | Print a single snapshot and return to the prompt. |
| `/swarm board [id]` | Follow the live board and inspect posts. Noninteractive calls print one snapshot. |
| `/swarm @member <text>` | Send a message to a known member of the selected run. |
| `/swarm post [id] <text>` | Address one or more `@members`. Unaddressed instructions go to the coordinator. |
| `/swarm answer [id] <reply>` | Supply the missing decision and continue. A clear answer in Lite chat also works. |
| `/swarm triage [id] [@member]` | Inspect a member’s recent replies, pending command and work folder. |
| `/swarm nudge [id] @member [note]` | Wake a parked member with a reminder. |
| `/swarm deliver [id] @member` | Wake a member to read the board. |
| `/swarm compact [id] @member` | Ask the model to summarize the saved context and continue. |
| `/swarm replace [id] @member` | Archive the old conversation and re-brief in the same workspace. |
| `/swarm stop [id] [@member]` | Stop a worker, the verifier or the whole run and retain evidence. The coordinator is required while the team runs. |
| `/swarm resume <id>` | Reattach to approved work, including an older run that used manual recovery. |
| `/swarm retry [id] @member` | Start a new turn after a confirmed failure. |
| `/swarm resolve [id] @member <observed outcome>` | Record what actually happened after inspecting an uncertain tool effect. |
| `/swarm result [id]` | Read the saved verdict, checked revision, command and output location. |

Use full IDs when several runs exist. The active chat remembers the selected run. Without a selection, read commands default to the newest run. Commands also work from a shell by replacing `/swarm` with `a0lite swarm`. The status line shows activity for one attached team or a count when several run together. Routine handoffs, retries and alerts stay on the board. Use Lite’s `/statusline` to change its visibility.

## If a result looks garbled

In a shell on the same machine, use the same account, project and Lite home as the original run. Replace `<id>` with the run ID from `a0lite swarm list`.

```sh
PYTHONIOENCODING=ascii:backslashreplace a0lite swarm result <id>
```

This reads the full report without restarting the team. It shows non-ASCII characters as escapes for this command only. Use the original UTF-8 report when copying paths or commands. The short chat notification uses plain separators and puts any workspace warning on its own line. A checkout warning can mean that something changed or that Lite could not complete the comparison.

If Lite’s own status icons are also garbled, run `printf 'before \302\267 after\n'` in the terminal and again inside SSH. Each line should show `before · after`. A difference helps locate where the text changes. Share only the test output and client versions when reporting the problem. Saved reports can contain private project data.

## Live status

Open `/swarm status` in chat or run `a0lite swarm status <id>` in a second terminal. The view checks the local journal every half second and redraws in place when the status changes. Use **↑** and **↓** to scroll, **Home** and **End** to jump, **Esc** to close or **Enter** to leave a snapshot in the terminal. Closing the view leaves the team running.

In chat, press **P** to pin the summary and return to typing. You can also run `/swarm status pin` before starting a team. The panel shows the phase, active count, board post count and usage. When space allows, it lists members who need attention first, then active members. It leaves out goals, tool arguments and replies. Open the full view to inspect details.

Lite remembers the panel when you resume or reload this chat in the same project. It clears the rows when the team finishes. An unnamed pin follows the next team you select. Use `/swarm status pin <id>` to keep the panel on a specific run. Press **P** again in the pinned run’s live view or run `/swarm status unpin` to switch it off.

For scripts, `a0lite swarm status` prints one snapshot when input or output is redirected. Use `a0lite swarm status once` to get the same behavior in an interactive shell. Reading status makes no model requests, leaves board cursors unchanged and does not transfer control of a team.

## Live board

Open `/swarm board` in Lite or run `a0lite swarm board <id>` in a second terminal in the same project. The newest 40 posts appear first, with the latest at the top. The board checks the local journal every half second while open. It tracks the run even when another process writes the posts. Viewing the board makes no model requests and leaves members’ read positions alone.

- Type to filter the current page. Move with the arrow keys and press Enter to read a full post. **Back** restores your filter and selection.
- New posts appear automatically. If a burst of posts would move your selection off the page, the board holds your place and shows how many newer posts are available. The count also updates while you inspect a post or read older pages.
- Use **Older** and **Newer** to page through history. Choose **Latest** or press **Ctrl+End** in the list to clear the filter and follow new posts again. Press **Esc** to close.

## What you get

**Git** — Each worker starts from the approved HEAD in a private worktree. Existing uncommitted edits stay in the original checkout. In a repository with no commits, starting work creates a base snapshot of nonignored files using a separate index. Common secret files and Lite state are excluded, but review what is present before you start.

Workers commit locally and call `swarm_land`. The controller integrates independent commits on `swarm/<id>/main`. Conflicts return to the owner. The verifier checks a detached copy of the combined revision. Review the exact SHA printed by `/swarm result` before merging it yourself. Branches and worktrees are retained. Changes detected in the original checkout are reported separately.

**Plain folders** — Each worker writes into its own folder and the verifier receives a combined copy. Conflicting paths, changed content, execute-bit changes and unsupported links prevent sign-off. Verified files are exported to `swarm-output/<id>/<member>/`. Generated caches and recognized Python virtual environments are excluded. Put temporary files under `$TMPDIR` and keep deliverables outside virtual environments.

**Completion** — The verifier runs a successful command against the same inputs before and after execution, then posts a result to `@coordinator`. The controller checks the proof again at finish and collection. The command and the verifier’s report are available for review. A passing exit code alone cannot establish that the test was adequate. A named blocker stops the run as unverified.

## Recovery and privacy

Runs belong to the local Lite home and canonical project path. Each active turn uses a separate Lite process. The coordinator has board and management tools, with shell access reserved for workers and the verifier. The supervisor schedules the work and checks for failures. The monitor waits for that supervisor even after the chat closes.

- **Lost process.** The monitor can restart the supervisor twice at the same checkpoint. A live chat can reconnect when both processes disappear. Surviving members keep their locks. A lost member can resume a turn from a confirmed checkpoint up to three times. The scheduler can also retry a failed turn, compact its context or ask the coordinator to repair it.
- **Stalled work.** The supervisor alerts the coordinator about a quiet member, revokes an unresponsive model turn after two stall intervals and waits for its lease to clear. A running shell gets time to finish. If everyone parks with work outstanding, the coordinator wakes to check handoffs, unblock the team or finish. Repeated failures without progress can prompt a question.
- **Interrupted commands.** A separate Lite terminal process owns one saved invocation and writes its receipt. If the member dies, the supervisor waits for that receipt. If the terminal dies too, Lite inspects pre-dispatch observations and current files or Git state. Checks include literal writes and appends, simple staging and commits, and the worker and team refs for a landing. Opaque commands can produce hints such as changed filenames, which the coordinator can inspect. An observation never creates a successful exit status or verifier proof.
- **User decisions.** Routine posts leave questions open. Answer in chat or with `/swarm answer`. For a genuinely uncertain effect, report the actual outcome using `/swarm resolve` after inspection. The journal records that observation and skips unstarted calls from the interrupted batch. The scheduler never automatically replays an uncertain action. External effects and provider charges have no exactly-once guarantee.
- **Older runs.** Use `/swarm resume <id>` once to enable automatic recovery on approved work from an earlier version. The original prompts and limits remain frozen. Pending plans still require `/swarm start <id>`. Stopped and completed runs stay closed.

Private run data is under `$A0LITE_HOME/swarms/<project-hash>/<id>/`, separate from chat cleanup. It can contain prompts, provider metadata, tool output and source files. Keep it private. Restore the same project, run directory, plugin and provider settings to resume. Avoid moving or deleting worktrees while a run exists. This is local recovery without replication or reboot autostart.

## Configure

Use the `swarm` key in Lite’s `config.json` hierarchy. A saved plan freezes its limits. This optional example sets an estimated dollar ceiling and leaves parallelism and total turns to Lite. The rates are illustrative. Supply your provider’s prices in USD per million tokens.

```json
{
  "swarm": {
    "maxActiveTurns": null,
    "maxTurns": null,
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

- Lite chooses the roster for each goal. There is no plugin-imposed default limit on worker count, simultaneous turns or total turns. The host and provider have their own capacity limits. Set `maxActiveTurns` or `maxTurns` to a positive integer to impose a limit, or `null` to clear an inherited limit. The coordinator and verifier count as active when running.
- Each turn defaults to 32 model steps and 1,800 seconds, with a 300-second stall interval. Parked members make no model calls.
- The default `userPosts` is `direct`. Set `via-coordinator` to have the coordinator relay user messages. A member’s explicit recipients and roster mentions wake teammates. Inline and fenced code are ignored. Add `thread` or `channel` to `board.wake` for broader delivery.
- No default dollar ceiling applies. A budget requires both rates. The controller uses reported tokens and a reserve for concurrent work. Missing usage stops budgeted work. The detached planner’s reported usage counts toward the estimate. Unreported retries and charges in flight can exceed it. Set account-level limits for a hard spending cap.
- For a timed run set `timeLimitMinutes`. The warning defaults to `warnMinutes: 10`, the final grace period to `finalMinutes: 3`. Enable `keepGoing` to nudge a parked team while time remains. Expiry never substitutes for verification.
- The active provider and model identifiers are passed to children. Their endpoint must match the approved route. Configure credentials and custom providers in settings available from the original working directory. Chat-only secrets are never copied to workers by this plugin.

### Customize the team

Use the same `id`, `goal` and `members` shape as [the example](../examples/smoke-plan.json). Assign distinct files to one or more workers and exactly one verifier. The coordinator and rule-based monitor are automatic. The controller owns workspace selection.

The [bundled SWARM.md](../prompts/SWARM.md) supports section overlays, including separate `(no git)` variants. Lite-trusted project roots use `.a0lite/SWARM.md` or `SWARM.md` in that order. Alternatively, set `A0_SWARM_MD` before launching Lite to an ordered, colon-separated list of files. Each section replaces the corresponding default. Unknown sections and placeholders fail planning. The approved template text and source hashes stay with the run.
