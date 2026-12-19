# Contributing

Open an issue for a reproducible bug or a proposal. Include the Lite, Python, Git and plugin versions, the workspace mode and the smallest synthetic example that shows the problem. Remove credentials, private file paths and personal data. Keep real run databases, chat transcripts and provider responses out of public issues.

## Working locally

Use a disposable project and a fresh Lite home. From a checkout of this repository, run the following in a POSIX shell.

```sh
(
  set -eu
  scratch=$(mktemp -d)
  export HOME="$scratch/home" A0LITE_HOME="$scratch/lite"
  unset A0LITE_SESSION
  mkdir -p "$HOME" "$scratch/project"
  python3 scripts/install-local.py
  cd "$scratch/project"
  a0lite swarm help
)
```

The example uses an isolated home and leaves the scratch directory available for inspection. For a change involving scheduling, recovery or Git handoffs, use the [host scenarios](docs/verification.md) with their local scripted provider. Keep checks focused on the changed behavior. No account keys are needed.

Propose changes in a pull request to this repository. Describe the failure or use case, how the change handles it, what you verified and any limits that remain. Preserve the upstream license and attribution.

## Release checklist

1. Keep the root manifest, version, Lite compatibility and [index badge](https://github.com/agent0ai/a0lite/blob/main/CONTRIBUTING.md) current. The Hub reads the default branch.
2. Confirm that a clean Lite home can install the GitHub source and discover the command. Verify that the resulting install record points at the intended revision.
3. Tag the reviewed commit with `v<version>`. Package that tree with `git archive`, including the installer, license and notices. Attach the ZIP and SHA-256 checksum to the release.
4. Check that the public index entry, release tag and default branch point to the reviewed commit. Indexing is independent of GitHub Releases.
