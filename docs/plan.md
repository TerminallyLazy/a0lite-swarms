# Implementation plan

1. Pin and inspect both sources. Trace the upstream planner, controller, board, guard, workspaces and finish tests, then match them to Lite’s extension loader, provider, tools, terminal, trust and process boundaries.
2. Port plans, prompts, workspace and command safeguards in parallel. Make the approval screen the boundary before creating branches, files or member turns.
3. Persist run state, messages, actions, verification evidence and wake delivery transactionally. Separate the user session from the scheduler and each active member. Fence writes by owner and hold ambiguous effects for inspection.
4. Bind native commands and tools, status and triage. Keep authority over approval, interruption recovery and checkout integration with the user.
5. Exercise both workspace modes and real host subprocesses with a deterministic provider. Interrupt the parent, supervisor and a worker at controlled boundaries. Inspect output and checkout state and record behavior and limitations.
