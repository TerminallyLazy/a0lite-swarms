"""Plan an approved goal under the detached Lite supervisor's lease."""

import asyncio
import json
import re
import time
from pathlib import Path

from . import control, plan, store

ATTEMPTS = 3
CORRECTIONS = {
    "json": "The previous answer was malformed. Return one valid JSON object with double-quoted keys and no commentary.",
    "members": "The previous roster was invalid. Give each member only a unique id, role and nonempty brief. "
               "Use role worker for every contributor and role verifier for exactly one separate reviewer. "
               "Include at least one worker. Omit the built-in coordinator and monitor.",
}


def _state(run):
    # A terminal may attach while the detached planner is waiting for Lite.
    return {key: value for key, value in run.items() if key != "delivery"}


def _validate(answer, run):
    content = answer.get("content") if isinstance(answer, dict) else None
    if not isinstance(content, str):
        return None, "json"
    try:
        raw = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.I))
    except (ValueError, RecursionError):
        return None, "json"
    if not isinstance(raw, dict):
        return None, "json"
    raw["goal"] = run["goal"]
    try:
        return plan.validate(raw, Path(run["root"])), ""
    except ValueError:
        return None, "members"


async def prepare(directory):
    """Persist each attempt before I/O. Only the validated roster can change the approved plan."""
    from extensions import llm

    previous = None
    while True:
        with store.transaction(directory) as tx:
            run = tx.run
            if (run["phase"] != "planning" or not run.get("approved") or not run.get("autonomous")
                    or run.get("question") or run.get("error")):
                return
            if previous is not None and previous != _state(run):
                return
            issue = run.get("planning_issue")
            if issue == "pending":  # An interrupted request may have been billed.
                run["unknown_cost"] = True
            if control.budget_spent(run):
                control.stop(tx, "Cost limit reached or planner usage unavailable")
                return
            attempt = run.get("planning_attempts", 0) + 1
            if attempt > ATTEMPTS:
                raise RuntimeError("Planning retry limit reached. Check the model and clarify the goal.")
            prompt = plan.planning_prompt(run["goal"], run["git"])
            if guidance := run.get("clarification"):
                prompt += "\nAdditional user guidance follows.\n" + json.dumps(guidance, ensure_ascii=False)
            if issue in CORRECTIONS:
                prompt += "\n" + CORRECTIONS[issue]
            run.update(planning_attempts=attempt, planning_issue="pending")
            tx.event("planning", attempt=attempt)

        llm.usage.clear()
        try:
            async with asyncio.timeout(min(120, run["policy"]["turnSeconds"])):
                answer = await llm.complete([{"role": "user", "content": prompt}], lambda _: None, None)
        except Exception as exc:
            validated = None
            transient = isinstance(exc, (OSError, *getattr(llm, "LOST", ())))
            issue = "transient" if transient else "provider"
        else:
            validated, issue = _validate(answer, run)

        with store.transaction(directory) as tx:
            if _state(tx.run) != _state(run):
                return
            run = tx.run
            run.pop("planning_issue")
            control.account(run, "coordinator", llm.usage)
            if control.budget_spent(run):
                control.stop(tx, "Cost limit reached or planner usage unavailable")
                return
            if validated:
                now = time.time()
                members = store.roster(validated["members"], now)
                members["coordinator"] = run["members"]["coordinator"]
                run.update(members=members, phase="preparing", last_progress=now)
                tx.event("planned", attempt=attempt, members=len(validated["members"]))
                return
            run["planning_issue"] = issue
            tx.event("planning_failed", attempt=attempt, reason=issue)
            previous = _state(run)

        if issue == "provider" or (attempt == ATTEMPTS and issue == "transient"):
            raise RuntimeError("The planner could not get a reply. Check the approved provider and model.")
        if attempt == ATTEMPTS:
            raise RuntimeError("The planner could not produce a valid team. Can you clarify the deliverables?")
        if issue == "transient":
            await asyncio.sleep(2 ** (attempt - 1))
