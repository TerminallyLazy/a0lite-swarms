# Implementation plan

1. Pin and inspect both sources. Trace the upstream planner, controller, board, guard, workspaces and finish tests, then match them to Lite’s extension loader, provider, tools, terminal, trust and process boundaries.
2. Port plans, prompts, workspace and command safeguards in parallel. Treat a direct goal as authorization for background work. Keep file-based previews pending until started.
3. Persist run state, messages, actions, verification evidence and wake delivery transactionally. Separate the user session from the scheduler and each active member. Fence writes by owner and hold ambiguous effects for inspection.
4. Give Lite and the detached coordinator native control over board delivery, triage, retries and evidence-based recovery. Ask the user only for essential decisions. Leave merging into the original checkout to the user.
5. Exercise both workspace modes and real host subprocesses with a deterministic provider. Interrupt the parent, supervisor and a worker at controlled boundaries. Inspect output and checkout state and record behavior and limitations.
