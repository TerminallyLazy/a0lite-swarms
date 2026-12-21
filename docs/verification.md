# Verification

The development host ran A0 Lite 0.16.0 with Python 3.15.1 on macOS and Git 2.56. The installed Lite runtime files matched the [upstream checkout](https://github.com/agent0ai/a0lite/tree/337aef887aacca1792befcd205d1d37d19d8d333/a0lite). The plugin was loaded in disposable Lite homes, separate from the user's installation, chats, provider credentials and projects.

## What was exercised

**Git handoff.** [The host scenario](../tests/test_host.py) runs the Lite CLI with a loopback HTTP server returning scripted chat-completion events. The foreground command returns a run ID while the detached planner’s reply is still blocked. Releasing the planner starts the team without a second command. Two real worker processes meet at a barrier and use Lite terminals to write and commit separate Python files. The controller lands both changes. A verifier runs the tests and a negative-sum check on the combined revision. The coordinator finishes, and two fresh CLI reads return the same saved result. The original branch, HEAD, status and uncommitted edit remain intact.

**Recovery.** [The interruption scenario](../tests/test_recovery.py) uses a plain directory and the same native host. After a confirmed write, it kills the detached supervisor and writer during inference. The independent monitor restarts the supervisor with no terminal attached, and the new worker continues the same logical turn. The next write reaches disk, then the replacement writer is killed before it receives a command result. The surviving terminal process commits the actual receipt. No user command is sent after the initial start. The verifier and coordinator finish, and the exported file contains exactly one of each line.

**Independent observations.** [The evidence checks](../tests/test_effects.py) compare a recorded baseline with exact and duplicate appends, a symlink, a compound command and real Git index and commit changes. They check what can be concluded when both a worker and the command runner have disappeared.

**Unattended handoff.** [The background scenario](../tests/test_autonomy.py) requires three real worker processes to be active together. One omits its handoff. When everyone parks, the coordinator wakes, inspects the board and nudges the right member. The verifier checks all three files and the coordinator finishes.

**Foreground agent.** [The question scenario](../tests/test_autonomy.py) starts a separate Lite chat with a plain-language reply. The scripted model sees the swarm instructions and native tools, reads the board and status and supplies the current question ID with the reply. The team completes and exports the verified file.

**Live board.** The [terminal scenario](../tests/test_host.py) opens the Lite board in a pseudo-terminal. A separate process commits synthetic messages to the same journal. The test checks that the open board receives new posts, keeps a filtered selection on the intended message and shows a count when 42 more posts arrive during inspection. It returns to the original page, jumps to the latest post and closes with Escape. No model call is needed.

**Live status.** The [status scenario](../tests/test_host.py) opens a real Lite chat on a synthetic run created outside the chat. It changes member activity and token counts without posting to the board, pins the panel above Lite’s status line, checks that a draft survives an update and reloads the chat. It compares noninteractive and explicit snapshots, checks that the journal state stayed unchanged and confirms the panel disappears when the run stops. No provider requests are needed.

**Narrow terminal.** The [report scenario](../tests/test_host.py) opens a 47-column Lite terminal with a stopped synthetic run. It checks the verdict, a long summary with a post range, the workspace warning and the result command. It also reads the full multilingual summary back and checks the saved text for changes. This tests what Lite sends to a terminal. It cannot establish how a particular SSH client or browser renders those bytes.

Run the terminal scenarios from the repository root with an installed Lite runtime.

```sh
A0LITE_ENTRY="$HOME/.a0lite/app/a0lite/__main__.py" \
  "$HOME/.a0lite/app/.venv/bin/python" -m unittest -v tests.test_host.LiveStatus tests.test_host.LiveBoard tests.test_host.LiveReport
```

**Terminal delivery.** In a separate disposable Lite pseudo-terminal, a single goal started the team. The only additional user input was a plain-language answer. The saved chat scrollback contained one locale question and one final report with the output directory. The activation dialog and routine board posts were absent.

**Focused checks.** The smaller checks cover plan and prompt validation, shell guardrails, Git conflicts and partial setup, stale verifier inputs, unborn repositories, path conflicts, Python virtual environments and repeatable folder export.

## Reproduce

From the plugin root, point the suite at the A0 Lite entry point. The host tests require a loopback socket, Bash, Git, and a POSIX system. The process-kill scenario targets only subprocesses launched in its temporary instance.

```sh
A0LITE_ENTRY="$HOME/.a0lite/app/a0lite/__main__.py" \
  "$HOME/.a0lite/app/.venv/bin/python" -m unittest discover -v
```

With a source checkout, use that checkout's `a0lite/__main__.py` and a compatible Python interpreter. Without `A0LITE_ENTRY`, unittest skips the real-host scenarios.

## Evidence limits

These checks used no live hosted model, paid request, physical reboot or power-loss simulation. The scripted provider exercises real host dispatch, tools, terminal processes and recovery. It cannot establish model quality or account compatibility. Local locks and SQLite require an intact local filesystem. External services may repeat or charge for interrupted requests. Read the saved verification command and the delivered changes before accepting a result.
