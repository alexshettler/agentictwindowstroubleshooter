# Windows Troubleshooting Multi-Agent System — Execution Plan

## 1. Architecture Overview

```
User CLI Input
      |
      v
+-------------------+
|   main.py         |  Entry point: agentic loop + interactive CLI
+-------------------+
      |
      v
+-------------------+       +---------------------+
| Lead Dispatcher   |------>| AgentDefinition     |
| (main agent)      |       | configs (agents.py) |
+-------------------+       +---------------------+
      |         |
      |  Task   |  Task
      v         v
+---------+  +----------------+
|PS_Expert|  |Web_Researcher  |
+---------+  +----------------+
      |              |
      v              v
+----------+   +-----------+
|Custom MCP|   |Built-in   |
|Tools     |   |WebFetch/  |
|(tools.py)|   |WebSearch  |
+----------+   +-----------+
```

## 2. Dependency Graph

```
plan.md            (this file — no deps)
    |
tools.py           (depends on: claude_agent_sdk, asyncio, subprocess)
    |
agents.py          (depends on: tools.py for MCP server reference)
    |
main.py            (depends on: agents.py, tools.py)
    |
.claude/skills/    (filesystem artifacts — loaded at runtime)
```

### Install dependencies

```
pip install claude-agent-sdk aiohttp
```

## 3. Tool Definitions (tools.py)

| Tool Name              | MCP Server     | Purpose                                            |
|------------------------|----------------|----------------------------------------------------|
| `run_powershell`       | `ps-tools`     | Execute PowerShell commands with What-If/Confirm   |
| `run_powershell_whatif`| `ps-tools`     | Dry-run a state-changing command with `-WhatIf`    |
| `parse_output`         | `ps-tools`     | Parse structured PS output (JSON/CSV/table)        |
| `read_event_log`       | `ps-tools`     | Read Windows Event Log entries                     |
| `search_error`         | `web-tools`    | Search the web for a Windows error code/message    |
| `fetch_doc`            | `web-tools`    | Fetch and summarize a documentation URL            |
| `save_attempt`         | `memory-tools` | Persist a troubleshooting attempt to a JSON log    |
| `get_history`          | `memory-tools` | Retrieve past troubleshooting attempts             |

### Safety Rails for `run_powershell`

1. Commands matching a **deny-list regex** (e.g., `Format-Volume`, `Remove-Item -Recurse /`,
   `Stop-Computer`) are **blocked outright**.
2. Commands matching a **state-change heuristic** (verbs: `Set-`, `Remove-`, `Stop-`, `Disable-`,
   `Enable-`, `New-`, `Restart-`) trigger the **What-If gate**:
   - The tool first runs the command with `-WhatIf` and returns the preview.
   - Only after the user (or Dispatcher) explicitly confirms does the tool execute for real.
3. Read-only commands (`Get-`, `Test-`, `Measure-`, `Select-`, etc.) execute immediately.

## 4. Agent Communication Protocol

### Lead Dispatcher (main agent)

- **System prompt**: Dynamic template referencing current OS version, hostname, and
  available subagents. No hardcoded decision tree — the model decides delegation
  based on the task description fields of each subagent.
- **Tools**: `Task` (to invoke subagents), plus all custom MCP tools.
- **Behavior**: Receives user problem description → decides autonomously:
  - Unknown error codes / need external info → delegate to `Web_Researcher`
  - System state analysis / command execution → delegate to `PS_Expert`
  - Simple queries → answer directly

### PS_Expert (subagent)

- **Description**: "Windows PowerShell and system diagnostics specialist. Use for
  running commands, reading event logs, checking services, registry, disk, and
  network state."
- **Tools**: `mcp__ps-tools__*`, `mcp__memory-tools__*`, `Read`, `Grep`
- **Model**: `inherit` (uses whatever the main agent uses)

### Web_Researcher (subagent)

- **Description**: "Web research specialist for finding solutions to Windows errors,
  driver issues, and OS behaviors. Use when the error is unfamiliar or external
  documentation is needed."
- **Tools**: `mcp__web-tools__*`, `mcp__memory-tools__*`, `WebFetch`, `WebSearch`
- **Model**: `haiku` (faster/cheaper for web research tasks)

## 5. Skills (Persistent Task Memory)

### `.claude/skills/troubleshoot-memory/SKILL.md`

- **Description**: "Track and recall previous troubleshooting attempts for the
  current machine, avoiding repeated failed fixes."
- **Behavior**: Uses the `save_attempt` and `get_history` custom tools to
  maintain a JSON log at `.claude/troubleshoot_history.json`.

## 6. File Manifest

| File                                          | Role                              |
|-----------------------------------------------|-----------------------------------|
| `plan.md`                                     | This execution plan               |
| `tools.py`                                    | Custom MCP tool definitions       |
| `agents.py`                                   | Subagent factory + definitions    |
| `main.py`                                     | Entry point / agentic loop        |
| `requirements.txt`                            | Python dependencies               |
| `.claude/skills/troubleshoot-memory/SKILL.md` | Persistent memory skill           |
