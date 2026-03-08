---
description: "Track and recall previous troubleshooting attempts for this machine, avoiding repeated failed fixes and building on past successes."
---

# Troubleshoot Memory

You have access to a persistent troubleshooting history stored locally. Use it to:

## When to Save

- After completing any diagnostic or fix attempt (successful or not)
- When you discover a root cause
- When a specific command sequence resolves an issue

Use the `save_attempt` tool with:
- **problem**: A concise description of the symptom or error
- **steps**: The exact commands or actions taken
- **outcome**: What happened — did it fix the issue? What changed?
- **success**: `true` if resolved, `false` if not

## When to Recall

- At the START of every new troubleshooting session, call `get_history` to check
  if this problem (or a similar one) has been seen before.
- Before applying a fix, search history for the same approach — if it failed
  previously, try a different strategy.

## Example Workflow

1. User reports: "Windows Update stuck at 0%"
2. Call `get_history` with keyword "update" to check past attempts
3. If a previous attempt failed with `sfc /scannow`, try `DISM` instead
4. After resolving, call `save_attempt` with the full details
