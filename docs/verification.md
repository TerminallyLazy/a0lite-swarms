# Verification

The development host ran A0 Lite 0.16.0 with Python 3.15.1 on macOS and Git 2.56. The installed Lite runtime files matched the [upstream checkout](https://github.com/agent0ai/a0lite/tree/337aef887aacca1792befcd205d1d37d19d8d333/a0lite). The plugin was loaded in disposable Lite homes, separate from the user's installation, chats, provider credentials and projects.

## What was exercised

**Git handoff.** [The host scenario](../tests/test_host.py) runs the Lite CLI with a loopback HTTP server returning scripted chat-completion events. The plan stays pending without a workspace until explicitly started. Two real worker processes meet at a barrier and use Lite terminals to write and commit separate Python files. The controller lands both changes. A verifier runs the tests and a negative-sum check on the combined revision. The coordinator finishes, and two fresh CLI reads return the same saved result. The original branch, HEAD, status and uncommitted edit remain intact.

**Recovery.** [The interruption scenario](../tests/test_recovery.py) uses a plain directory and the same native host. After a confirmed write, it kills the detached supervisor and writer during inference. A fresh CLI resumes the same logical turn. The next write reaches disk, then the writer is killed before it receives a command result. The scheduler holds that action for inspection. The scenario records the observed outcome through the user command, then checks that the verifier and coordinator complete and the exported file contains exactly one of each line.

**Operator controls.** In a disposable terminal session the local installer made the command available to Lite. Choosing **keep** left the preview pending. A separate board check used two synthetic posts and opened a reply in the native dialog. The dialogs used a dummy endpoint and did not require a model call.

**Focused checks.** The smaller checks cover plan and prompt validation, shell guardrails, Git conflicts and partial setup, stale verifier inputs, unborn repositories, path conflicts and repeatable folder export.

## Reproduce

From the plugin root, point the suite at the A0 Lite entry point. The host tests require a loopback socket, Bash, Git, and a POSIX system. The process-kill scenario targets only subprocesses launched in its temporary instance.

```sh
A0LITE_ENTRY="$HOME/.a0lite/app/a0lite/__main__.py" \
  "$HOME/.a0lite/app/.venv/bin/python" -m unittest discover -v
```

With a source checkout, use that checkout's `a0lite/__main__.py` and a compatible Python interpreter. Without `A0LITE_ENTRY`, unittest skips the real-host scenarios.

## Evidence limits

These checks used no live hosted model, paid request, physical reboot or power-loss simulation. The scripted provider exercises real host dispatch, tools, terminal processes and recovery. It cannot establish model quality or account compatibility. Local locks and SQLite require an intact local filesystem. External services may repeat or charge for interrupted requests. Read the saved verification command and the delivered changes before accepting a result.
