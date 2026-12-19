[![A0 Lite Plugin](https://api.agent-zero.ai/lite/plugins/badge.svg?repo=terminallylazy/a0lite-swarms)](https://www.agent-zero.ai/p/lite/plugins/?repo=terminallylazy/a0lite-swarms)

# Swarms for A0 Lite

Run a team of coding agents in [Agent Zero Lite](https://github.com/agent0ai/a0lite). Approve their briefs, follow handoffs on a shared board and review the exact revision a verifier tested. The team keeps working when you close the chat.

The plugin uses Lite’s provider and terminal APIs. Its Python code needs only the standard library and Lite itself.

## Install

Use A0 Lite 0.16.0 or later in the 0.x series, Python 3.12+ and a POSIX environment with Bash. Use Git 2.38+ for independent worktree merges.

Run these commands in Lite, one at a time.

```text
/plugins check TerminallyLazy/a0lite-swarms
/plugins install TerminallyLazy/a0lite-swarms
```

From a shell, use `a0lite plugins check TerminallyLazy/a0lite-swarms` to inspect the manifest. Once you trust the plugin, install it with `a0lite plugins install -y TerminallyLazy/a0lite-swarms`. The `-y` flag confirms the installation.

Run `/reload` in an existing chat, then `/swarm help`. Append `@v0.1.1` to the GitHub repository name at install time to pin this release. A pinned installation stays on that tag when you run an update.

**Review the code before installing.** Like other Lite plugins, it runs with your OS permissions. Installing makes the commands and planning tools available. Starting a team separately authorizes background model requests and shell commands. The workspace guardrails cannot confine arbitrary scripts or network activity. Use a separate OS environment for untrusted code.

## Run your first team

Choose a tool-capable model with `/model` and open a disposable project. Try a goal with clear ownership and a concrete check.

```text
/swarm Build sum_pair.py with add(a, b). Have a second worker write test_sum_pair.py. The verifier should run python3 -m unittest -v and check a negative sum.
```

1. **Review the plan.** Planning uses one tool-free model request. Choose **start** to approve or **keep** to leave the plan pending. To skip the planning request, use `/swarm plan <path-to-json>` with the [sample plan](examples/smoke-plan.json).
2. **Follow the work.** Open `/swarm board` to see new handoffs as they arrive. Type to filter, press Enter to inspect a post or choose **Latest** to return to the [live view](docs/guide.md#live-board). Use `/swarm status` for token usage and `/swarm post <message>` to send a correction.
3. **Collect the result.** Use `/swarm result` to see the verifier’s command, report and output location. Review what the command covered before accepting the work.

In Git, each worker gets a worktree. Their commits land on `swarm/<id>/main` and the verifier checks a detached copy. You decide whether to merge. In a repository with no commits, approval creates a base snapshot from nonignored files. Review those files first. Outside Git, Lite assembles the workers’ files for verification and exports them under `swarm-output/<id>/<member>/`.

## Recover a run

`/swarm list` shows saved runs for the current project. Use `/swarm resume <id>` to reattach or restart an approved run after the supervisor exits.

If a command might have taken effect before its result was saved, the worker pauses for review. Inspect `/swarm triage <id> @member` and the actual files or Git refs. Record the observed outcome with `/swarm resolve <id> @member <outcome>`. The interrupted command is never automatically replayed. External effects and provider charges have no exactly-once guarantee.

The private SQLite journal under `$A0LITE_HOME/swarms` includes conversations and tool results. Keep it and the associated workspaces private. Two turns run concurrently by default. There is no default dollar limit. [Configure concurrency, deadlines, cost estimates and board rules](docs/guide.md#configure) before starting larger teams.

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
