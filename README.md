[![A0 Lite Plugin](https://api.agent-zero.ai/lite/plugins/badge.svg?repo=terminallylazy/a0lite-swarms)](https://www.agent-zero.ai/p/lite/plugins/?repo=terminallylazy/a0lite-swarms)

# Swarms for A0 Lite

Give [Agent Zero Lite](https://github.com/agent0ai/a0lite) a goal with `/swarm`. Lite chooses how many workers to run, coordinates their handoffs and verifies their combined work. You can use the chat for something else or close it. The team asks when it needs a decision and sends a brief report when it finishes.

The plugin uses Lite’s provider and terminal APIs. Its Python code needs only the standard library and Lite itself.

## Install

Use A0 Lite 0.16.0 or later in the 0.x series, Python 3.12+ and a POSIX environment with Bash. Use Git 2.38+ for independent worktree merges.

Run these commands in Lite, one at a time.

```text
/plugins check TerminallyLazy/a0lite-swarms
/plugins install TerminallyLazy/a0lite-swarms
```

From a shell, use `a0lite plugins check TerminallyLazy/a0lite-swarms` to inspect the manifest. Once you trust the plugin, install it with `a0lite plugins install -y TerminallyLazy/a0lite-swarms`. The `-y` flag confirms the installation.

Run `/reload` in an existing chat, then `/swarm help`. Append `@v0.2.3` to the GitHub repository name at install time to pin this release. A pinned installation stays on that tag when you run an update.

**Review the code before installing.** Like other Lite plugins, it runs with your OS permissions. **Entering `/swarm <goal>` starts work immediately** and authorizes background model requests and shell commands. There is no default worker, total turn or dollar cap. Set [optional limits](docs/guide.md#configure) before starting if needed. The workspace guardrails cannot confine arbitrary scripts or network activity. Use a separate OS environment for untrusted code.

## Run your first team

Choose a tool-capable model with `/model` and open a disposable project. Try a goal with clear ownership and a concrete check.

```text
/swarm Build sum_pair.py with add(a, b). Have a second worker write test_sum_pair.py. The verifier should run python3 -m unittest -v and check a negative sum.
```

That one command is enough. A detached supervisor plans and starts the team. The coordinator can read the board, nudge a worker, route a fix, retry a failed turn or request fresh verification. Routine messages stay on the board.

- **Reply in chat.** If Lite asks for a decision, answer in plain language or use `/swarm answer <id> <reply>`. To steer the work, tell Lite what to pass on or use `/swarm @member <instruction>`.
- **Follow progress.** Open [`/swarm status`](docs/guide.md#live-status) for live activity and usage. Press **P** or run `/swarm status pin` to keep a summary above Lite’s status line while you type. Hide it with `/swarm status unpin`.
- **Read handoffs.** Open the [live board](docs/guide.md#live-board) with `/swarm board`. Type to filter, press Enter to inspect a post or choose **Latest** to follow new posts.
- **Review the result.** The brief report points to the output. Use `/swarm result` for the verifier’s command, report and tested revision. If the terminal shows garbled characters, [read the saved report using ASCII](docs/guide.md#if-a-result-looks-garbled). Use `/swarm stop` to end a run early.

For a preview, use `/swarm plan <path-to-json>` with the [sample plan](examples/smoke-plan.json). A saved plan stays pending until `/swarm start <id>`.

In Git, each worker gets a worktree. Their commits land on `swarm/<id>/main` and the verifier checks a detached copy. You decide whether to merge. In a repository with no commits, starting work creates a base snapshot from nonignored files. Review those files first. Outside Git, Lite assembles the workers’ files for verification and exports them under `swarm-output/<id>/<member>/`.

## Recover a run

A monitor restarts a lost supervisor even after you close the terminal. Members resume from journaled checkpoints. A separate Lite process finishes each shell command and saves its result if the requesting worker disappears.

When a result is missing, Lite checks local evidence first. It can confirm specific file changes, Git index entries, commits and landed revisions without replaying the action. The coordinator investigates inconclusive evidence. If an outcome still needs your confirmation, use `/swarm triage <id> @member` and `/swarm resolve <id> @member <observed outcome>`. An observed file change alone never counts as a passing test. External effects and provider charges have no exactly-once guarantee.

`/swarm list` shows this project’s runs. Use `/swarm resume <id>` to take over approved work saved by an earlier version or to recover manually if needed. The private SQLite journal under `$A0LITE_HOME/swarms` includes conversations and tool results. Keep it and the associated workspaces private.

## Updates and offline installation

Finish or stop active teams before updating, disabling or removing the plugin. The installed plugin ID is `terminallylazy/a0lite_swarms`.

```text
/plugins update terminallylazy/a0lite_swarms
```

To use a local copy instead, download the [release ZIP and checksum](https://github.com/TerminallyLazy/a0lite-swarms/releases/latest), verify the ZIP against `SHA256SUMS`, unpack it and run `python3 scripts/install-local.py` from the extracted folder. The script leaves existing installations untouched. Local copies have no remote update source.

## Documentation

- [Commands, settings and recovery](docs/guide.md)
- [Architecture, upstream comparison and deliberate differences](docs/research.md)
- [Real-host checks and their limits](docs/verification.md)
- [Contributing](CONTRIBUTING.md)

Licensed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE) for upstream attribution and changes.
