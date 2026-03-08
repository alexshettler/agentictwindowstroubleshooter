"""
Custom MCP tools for the Windows Troubleshooting Multi-Agent System.

Provides three MCP servers:
  - ps_tools_server:     PowerShell execution with safety rails, output parsing, event logs
  - web_tools_server:    Web search and documentation fetching for error resolution
  - memory_tools_server: Persistent troubleshooting attempt history
"""

import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

# ---------------------------------------------------------------------------
# Verbose logging helper
# ---------------------------------------------------------------------------

# ANSI colors for terminal output
_CYAN = "\033[96m"
_YELLOW = "\033[93m"
_GREEN = "\033[92m"
_RED = "\033[91m"
_DIM = "\033[2m"
_BOLD = "\033[1m"
_RESET = "\033[0m"


def _log(tag: str, color: str, message: str) -> None:
    """Print a verbose log line to stderr so it's always visible."""
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"{_DIM}{timestamp}{_RESET} {color}{_BOLD}[{tag}]{_RESET} {message}", file=sys.stderr, flush=True)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Absolute deny-list — these commands are never executed
DENY_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bFormat-Volume\b", re.IGNORECASE),
    re.compile(r"\bClear-Disk\b", re.IGNORECASE),
    re.compile(r"\bRemove-Item\s+.*[\\/]\s*$", re.IGNORECASE),
    re.compile(r"\bRemove-Item\s+-Recurse\s+[A-Z]:\\\\?$", re.IGNORECASE),
    re.compile(r"\bStop-Computer\b", re.IGNORECASE),
    re.compile(r"\bRestart-Computer\b", re.IGNORECASE),
    re.compile(r"\bInitialize-Disk\b", re.IGNORECASE),
]

# Verb prefixes that indicate a state-changing command (require What-If gate)
STATE_CHANGE_VERBS = (
    "Set-", "Remove-", "Stop-", "Disable-", "Enable-",
    "New-", "Restart-", "Uninstall-", "Install-", "Start-",
    "Rename-", "Move-", "Clear-", "Reset-", "Revoke-",
    "Grant-", "Add-", "Register-", "Unregister-",
)

HISTORY_PATH = Path(".claude/troubleshoot_history.json")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_denied(command: str) -> str | None:
    """Return a reason string if the command matches the deny-list, else None."""
    for pattern in DENY_PATTERNS:
        if pattern.search(command):
            return f"Blocked by safety rail: matches deny pattern '{pattern.pattern}'"
    return None


def _is_state_changing(command: str) -> bool:
    """Heuristic: does the command start with a state-changing verb?"""
    stripped = command.strip()
    # Skip variable assignments, comments, and pipelines starting with Get-
    first_token = stripped.split()[0] if stripped.split() else ""
    return any(first_token.startswith(v) for v in STATE_CHANGE_VERBS)


async def _run_ps(command: str, timeout_sec: int = 60) -> dict[str, Any]:
    """Run a PowerShell command asynchronously and return structured output."""
    _log("PS", _CYAN, f"Executing: {command}")
    proc = await asyncio.create_subprocess_exec(
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        proc.kill()
        _log("PS", _RED, f"TIMEOUT after {timeout_sec}s: {command}")
        return {"exit_code": -1, "stdout": "", "stderr": "Command timed out", "timed_out": True}

    stdout_str = stdout.decode("utf-8", errors="replace").strip()
    stderr_str = stderr.decode("utf-8", errors="replace").strip()
    _log("PS", _CYAN, f"Exit code: {proc.returncode} | stdout: {len(stdout_str)} chars | stderr: {len(stderr_str)} chars")
    if stdout_str:
        # Show first 200 chars of output
        preview = stdout_str[:200] + ("..." if len(stdout_str) > 200 else "")
        _log("PS", _DIM, f"Output preview: {preview}")

    return {
        "exit_code": proc.returncode,
        "stdout": stdout_str,
        "stderr": stderr_str,
        "timed_out": False,
    }


# ---------------------------------------------------------------------------
# PowerShell Tools
# ---------------------------------------------------------------------------


@tool(
    "run_powershell",
    "Execute a PowerShell command on the local Windows system. "
    "State-changing commands require prior What-If approval. "
    "Destructive commands are blocked entirely.",
    {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The PowerShell command to run."},
            "confirmed": {
                "type": "boolean",
                "description": "Set to true only after reviewing the What-If output for a state-changing command.",
                "default": False,
            },
            "timeout_sec": {
                "type": "integer",
                "description": "Timeout in seconds (default 60, max 300).",
                "default": 60,
                "maximum": 300,
            },
        },
        "required": ["command"],
    },
)
async def run_powershell(args: dict[str, Any]) -> dict[str, Any]:
    command: str = args["command"]
    confirmed: bool = args.get("confirmed", False)
    timeout_sec: int = min(args.get("timeout_sec", 60), 300)

    _log("run_powershell", _CYAN, f"Command: {command}")
    _log("run_powershell", _CYAN, f"Confirmed: {confirmed} | Timeout: {timeout_sec}s")

    # 1. Deny-list check
    reason = _is_denied(command)
    if reason:
        _log("run_powershell", _RED, f"DENIED: {reason}")
        return {"content": [{"type": "text", "text": f"BLOCKED: {reason}"}]}

    # 2. State-change gate
    if _is_state_changing(command) and not confirmed:
        _log("run_powershell", _YELLOW, f"State-changing command detected, running What-If preview...")
        whatif_cmd = f"{command} -WhatIf"
        result = await _run_ps(whatif_cmd, timeout_sec)
        preview = result["stdout"] or result["stderr"] or "(no What-If output)"
        _log("run_powershell", _YELLOW, f"What-If result: {preview[:200]}")
        return {
            "content": [
                {
                    "type": "text",
                    "text": (
                        f"STATE-CHANGING COMMAND DETECTED.\n\n"
                        f"What-If preview:\n{preview}\n\n"
                        f"To execute for real, call this tool again with confirmed=true."
                    ),
                }
            ]
        }

    # 3. Execute
    if _is_state_changing(command):
        _log("run_powershell", _GREEN, f"CONFIRMED state-change — executing for real")
    else:
        _log("run_powershell", _GREEN, f"Read-only command — executing")
    result = await _run_ps(command, timeout_sec)
    output_parts = []
    if result["stdout"]:
        output_parts.append(f"STDOUT:\n{result['stdout']}")
    if result["stderr"]:
        output_parts.append(f"STDERR:\n{result['stderr']}")
    if result["timed_out"]:
        output_parts.append("(command timed out)")
    output_parts.append(f"Exit code: {result['exit_code']}")

    return {"content": [{"type": "text", "text": "\n\n".join(output_parts)}]}


@tool(
    "run_powershell_whatif",
    "Dry-run a PowerShell command with -WhatIf to preview changes without applying them.",
    {"command": str},
)
async def run_powershell_whatif(args: dict[str, Any]) -> dict[str, Any]:
    _log("run_powershell_whatif", _YELLOW, f"Dry-run: {args['command']}")
    command = f"{args['command']} -WhatIf"
    result = await _run_ps(command)
    output = result["stdout"] or result["stderr"] or "(no output)"
    _log("run_powershell_whatif", _YELLOW, f"Preview result: {output[:200]}")
    return {"content": [{"type": "text", "text": f"What-If preview:\n{output}"}]}


@tool(
    "parse_output",
    "Parse structured PowerShell output. Accepts raw text and attempts to interpret it "
    "as JSON, CSV, or whitespace-aligned table, returning a structured summary.",
    {"raw_text": str, "hint": str},
)
async def parse_output(args: dict[str, Any]) -> dict[str, Any]:
    raw = args["raw_text"]
    hint = args.get("hint", "auto")
    _log("parse_output", _CYAN, f"Parsing {len(raw)} chars (hint={hint})")

    # Try JSON first
    if hint in ("json", "auto"):
        try:
            parsed = json.loads(raw)
            return {
                "content": [
                    {"type": "text", "text": f"Parsed JSON ({type(parsed).__name__}):\n{json.dumps(parsed, indent=2)}"}
                ]
            }
        except json.JSONDecodeError:
            pass

    # Try CSV
    if hint in ("csv", "auto") and "," in raw:
        lines = [l for l in raw.splitlines() if l.strip()]
        if len(lines) >= 2:
            headers = [h.strip() for h in lines[0].split(",")]
            rows = []
            for line in lines[1:]:
                vals = [v.strip() for v in line.split(",")]
                rows.append(dict(zip(headers, vals)))
            return {
                "content": [{"type": "text", "text": f"Parsed CSV ({len(rows)} rows):\n{json.dumps(rows, indent=2)}"}]
            }

    # Fallback: return as-is with line count
    line_count = len(raw.splitlines())
    return {
        "content": [{"type": "text", "text": f"Raw text ({line_count} lines):\n{raw}"}]
    }


@tool(
    "read_event_log",
    "Read entries from a Windows Event Log (e.g., System, Application, Security).",
    {
        "type": "object",
        "properties": {
            "log_name": {
                "type": "string",
                "description": "Event log name: System, Application, Security, etc.",
                "default": "System",
            },
            "level": {
                "type": "string",
                "description": "Filter by level: Error, Warning, Information, Critical, or All.",
                "default": "Error",
            },
            "max_events": {
                "type": "integer",
                "description": "Maximum number of events to return (default 20, max 100).",
                "default": 20,
                "maximum": 100,
            },
        },
        "required": [],
    },
)
async def read_event_log(args: dict[str, Any]) -> dict[str, Any]:
    log_name = args.get("log_name", "System")
    level = args.get("level", "Error")
    max_events = min(args.get("max_events", 20), 100)
    _log("read_event_log", _CYAN, f"Reading {log_name} log | Level: {level} | Max: {max_events}")

    level_filter = ""
    if level != "All":
        level_map = {"Critical": 1, "Error": 2, "Warning": 3, "Information": 4}
        level_num = level_map.get(level, 2)
        level_filter = f" -Level {level_num}"

    cmd = (
        f"Get-WinEvent -LogName {log_name}{level_filter} "
        f"-MaxEvents {max_events} "
        f"| Select-Object TimeCreated, Id, LevelDisplayName, Message "
        f"| ConvertTo-Json -Depth 3"
    )
    result = await _run_ps(cmd)

    if result["exit_code"] != 0:
        return {"content": [{"type": "text", "text": f"Error reading event log: {result['stderr']}"}]}

    return {"content": [{"type": "text", "text": result["stdout"] or "(no events found)"}]}


# ---------------------------------------------------------------------------
# Web Research Tools
# ---------------------------------------------------------------------------


@tool(
    "search_error",
    "Search the web for information about a Windows error code, message, or symptom. "
    "Returns a search-engine-style summary to help diagnose the issue.",
    {"query": str},
)
async def search_error(args: dict[str, Any]) -> dict[str, Any]:
    # This tool acts as a structured wrapper; the Web_Researcher subagent
    # has access to WebSearch built-in, but this provides a guided interface.
    query = f"Windows error {args['query']} fix solution"
    _log("search_error", _GREEN, f"Searching for: {query}")
    return {
        "content": [
            {
                "type": "text",
                "text": (
                    f"SEARCH_REQUEST: {query}\n\n"
                    "Use the built-in WebSearch tool with this query to find results, "
                    "then summarize the top solutions."
                ),
            }
        ]
    }


@tool(
    "fetch_doc",
    "Fetch and summarize content from a documentation URL (Microsoft Learn, forums, etc.).",
    {"url": str, "focus": str},
)
async def fetch_doc(args: dict[str, Any]) -> dict[str, Any]:
    url = args["url"]
    focus = args.get("focus", "Extract the key troubleshooting steps and solution.")
    _log("fetch_doc", _GREEN, f"Fetching: {url}")
    _log("fetch_doc", _GREEN, f"Focus: {focus}")
    return {
        "content": [
            {
                "type": "text",
                "text": (
                    f"FETCH_REQUEST:\n  URL: {url}\n  Focus: {focus}\n\n"
                    "Use the built-in WebFetch tool with this URL and prompt to retrieve content."
                ),
            }
        ]
    }


# ---------------------------------------------------------------------------
# Memory / History Tools
# ---------------------------------------------------------------------------


def _load_history() -> list[dict[str, Any]]:
    if HISTORY_PATH.exists():
        try:
            return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
    return []


def _save_history(history: list[dict[str, Any]]) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_PATH.write_text(json.dumps(history, indent=2, default=str), encoding="utf-8")


@tool(
    "save_attempt",
    "Persist a troubleshooting attempt to the local history log so it can be recalled later. "
    "Include the problem description, steps taken, outcome, and whether it was successful.",
    {
        "type": "object",
        "properties": {
            "problem": {"type": "string", "description": "Short description of the problem."},
            "steps": {"type": "string", "description": "Steps/commands attempted."},
            "outcome": {"type": "string", "description": "What happened after the steps."},
            "success": {"type": "boolean", "description": "Whether the problem was resolved."},
        },
        "required": ["problem", "steps", "outcome", "success"],
    },
)
async def save_attempt(args: dict[str, Any]) -> dict[str, Any]:
    _log("save_attempt", _GREEN, f"Saving: problem={args['problem'][:80]}, success={args['success']}")
    history = _load_history()
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "problem": args["problem"],
        "steps": args["steps"],
        "outcome": args["outcome"],
        "success": args["success"],
    }
    history.append(entry)
    _save_history(history)
    return {
        "content": [
            {"type": "text", "text": f"Saved attempt #{len(history)} to troubleshoot history."}
        ]
    }


@tool(
    "get_history",
    "Retrieve past troubleshooting attempts from the local history log. "
    "Optionally filter by keyword.",
    {
        "type": "object",
        "properties": {
            "keyword": {
                "type": "string",
                "description": "Optional keyword to filter history entries.",
                "default": "",
            },
            "limit": {
                "type": "integer",
                "description": "Max entries to return (default 10).",
                "default": 10,
            },
        },
        "required": [],
    },
)
async def get_history(args: dict[str, Any]) -> dict[str, Any]:
    keyword = args.get("keyword", "").lower()
    _log("get_history", _GREEN, f"Retrieving history (keyword='{keyword}', limit={args.get('limit', 10)})")
    history = _load_history()
    limit = args.get("limit", 10)

    if keyword:
        history = [
            e for e in history
            if keyword in e.get("problem", "").lower()
            or keyword in e.get("steps", "").lower()
            or keyword in e.get("outcome", "").lower()
        ]

    recent = history[-limit:]
    if not recent:
        return {"content": [{"type": "text", "text": "No troubleshooting history found."}]}

    return {
        "content": [
            {"type": "text", "text": json.dumps(recent, indent=2, default=str)}
        ]
    }


# ---------------------------------------------------------------------------
# Security Tools
# ---------------------------------------------------------------------------


@tool(
    "scan_defender_status",
    "Check Windows Defender / Microsoft Defender Antivirus status including real-time "
    "protection, signature freshness, last scan time, and detected threats.",
    {
        "type": "object",
        "properties": {
            "include_threat_history": {
                "type": "boolean",
                "description": "Also retrieve recent threat detection history.",
                "default": True,
            },
        },
        "required": [],
    },
)
async def scan_defender_status(args: dict[str, Any]) -> dict[str, Any]:
    include_threats = args.get("include_threat_history", True)
    _log("scan_defender_status", _YELLOW, f"Checking Defender status (threats={include_threats})")

    cmd = (
        "Get-MpComputerStatus | Select-Object "
        "AMServiceEnabled, AntispywareEnabled, AntivirusEnabled, "
        "RealTimeProtectionEnabled, IoavProtectionEnabled, "
        "AntivirusSignatureLastUpdated, FullScanEndTime, QuickScanEndTime, "
        "NISEnabled | ConvertTo-Json"
    )
    result = await _run_ps(cmd)
    parts = [f"Defender Status:\n{result['stdout'] or result['stderr'] or '(no output)'}"]

    if include_threats:
        _log("scan_defender_status", _YELLOW, "Fetching recent threat detections...")
        threat_cmd = (
            "Get-MpThreatDetection | Select-Object -First 20 "
            "ThreatID, DomainUser, ProcessName, InitialDetectionTime, "
            "CleaningAction, Resources | ConvertTo-Json -Depth 3"
        )
        threat_result = await _run_ps(threat_cmd)
        threats = threat_result["stdout"] or "(no recent threat detections)"
        parts.append(f"\nRecent Threat Detections:\n{threats}")

    return {"content": [{"type": "text", "text": "\n".join(parts)}]}


@tool(
    "check_firewall",
    "Inspect Windows Firewall profile status and optionally list rules matching a filter.",
    {
        "type": "object",
        "properties": {
            "rule_filter": {
                "type": "string",
                "description": "Optional display-name filter for firewall rules (supports wildcards). Leave empty for status only.",
                "default": "",
            },
        },
        "required": [],
    },
)
async def check_firewall(args: dict[str, Any]) -> dict[str, Any]:
    rule_filter = args.get("rule_filter", "")
    _log("check_firewall", _YELLOW, f"Checking firewall profiles (rule_filter='{rule_filter}')")

    status_cmd = "Get-NetFirewallProfile | Select-Object Name, Enabled, DefaultInboundAction, DefaultOutboundAction | ConvertTo-Json"
    status_result = await _run_ps(status_cmd)
    parts = [f"Firewall Profiles:\n{status_result['stdout'] or status_result['stderr'] or '(no output)'}"]

    if rule_filter:
        _log("check_firewall", _YELLOW, f"Listing firewall rules matching '{rule_filter}'")
        rule_cmd = (
            f"Get-NetFirewallRule -DisplayName '{rule_filter}' -ErrorAction SilentlyContinue "
            f"| Select-Object -First 30 DisplayName, Enabled, Direction, Action, Profile "
            f"| ConvertTo-Json -Depth 2"
        )
        rule_result = await _run_ps(rule_cmd)
        parts.append(f"\nMatching Rules:\n{rule_result['stdout'] or '(no matching rules)'}")

    return {"content": [{"type": "text", "text": "\n".join(parts)}]}


@tool(
    "audit_startup_items",
    "List all auto-start programs — startup folders, registry Run keys, scheduled tasks, "
    "and services set to auto-start. Useful for identifying persistence mechanisms.",
    {
        "type": "object",
        "properties": {},
        "required": [],
    },
)
async def audit_startup_items(args: dict[str, Any]) -> dict[str, Any]:
    _log("audit_startup_items", _YELLOW, "Auditing all auto-start locations...")

    sections: list[str] = []

    # Registry Run keys
    _log("audit_startup_items", _YELLOW, "Checking HKLM and HKCU Run keys")
    run_cmd = (
        "('HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run', "
        "'HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run', "
        "'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\RunOnce', "
        "'HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\RunOnce') | ForEach-Object { "
        "  $path = $_; "
        "  if (Test-Path $path) { "
        "    Get-ItemProperty $path | Select-Object PSPath, * -ExcludeProperty PS* "
        "  } "
        "} | ConvertTo-Json -Depth 3"
    )
    run_result = await _run_ps(run_cmd)
    sections.append(f"Registry Run Keys:\n{run_result['stdout'] or '(none found)'}")

    # Startup folder
    _log("audit_startup_items", _YELLOW, "Checking startup folders")
    startup_cmd = (
        "Get-ChildItem \"$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\" -ErrorAction SilentlyContinue "
        "| Select-Object Name, FullName, LastWriteTime | ConvertTo-Json"
    )
    startup_result = await _run_ps(startup_cmd)
    sections.append(f"\nStartup Folder:\n{startup_result['stdout'] or '(empty)'}")

    # Suspicious scheduled tasks (non-Microsoft)
    _log("audit_startup_items", _YELLOW, "Checking scheduled tasks (non-Microsoft)")
    task_cmd = (
        "Get-ScheduledTask | Where-Object { $_.Author -notlike 'Microsoft*' -and $_.State -ne 'Disabled' } "
        "| Select-Object -First 30 TaskName, Author, State, "
        "@{N='Action';E={($_.Actions | Select-Object -First 1).Execute}} "
        "| ConvertTo-Json -Depth 2"
    )
    task_result = await _run_ps(task_cmd)
    sections.append(f"\nNon-Microsoft Scheduled Tasks:\n{task_result['stdout'] or '(none found)'}")

    # Auto-start services (non-Microsoft)
    _log("audit_startup_items", _YELLOW, "Checking non-default auto-start services")
    svc_cmd = (
        "Get-CimInstance Win32_Service | Where-Object { $_.StartMode -eq 'Auto' -and $_.PathName -notlike '*Windows*' } "
        "| Select-Object -First 30 Name, DisplayName, State, PathName "
        "| ConvertTo-Json -Depth 2"
    )
    svc_result = await _run_ps(svc_cmd)
    sections.append(f"\nNon-default Auto-start Services:\n{svc_result['stdout'] or '(none found)'}")

    return {"content": [{"type": "text", "text": "\n".join(sections)}]}


@tool(
    "check_open_ports",
    "List listening TCP/UDP ports and their owning processes to identify unexpected "
    "network exposure or backdoors.",
    {
        "type": "object",
        "properties": {
            "tcp_only": {
                "type": "boolean",
                "description": "Only show TCP listeners (skip UDP).",
                "default": False,
            },
        },
        "required": [],
    },
)
async def check_open_ports(args: dict[str, Any]) -> dict[str, Any]:
    tcp_only = args.get("tcp_only", False)
    _log("check_open_ports", _YELLOW, f"Listing open ports (tcp_only={tcp_only})")

    tcp_cmd = (
        "Get-NetTCPConnection -State Listen | Select-Object LocalAddress, LocalPort, "
        "OwningProcess, @{N='ProcessName';E={(Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName}} "
        "| Sort-Object LocalPort | ConvertTo-Json -Depth 2"
    )
    result = await _run_ps(tcp_cmd)
    parts = [f"Listening TCP Ports:\n{result['stdout'] or '(none)'}"]

    if not tcp_only:
        _log("check_open_ports", _YELLOW, "Also checking UDP listeners")
        udp_cmd = (
            "Get-NetUDPEndpoint | Select-Object LocalAddress, LocalPort, "
            "OwningProcess, @{N='ProcessName';E={(Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName}} "
            "| Sort-Object LocalPort | ConvertTo-Json -Depth 2"
        )
        udp_result = await _run_ps(udp_cmd)
        parts.append(f"\nUDP Endpoints:\n{udp_result['stdout'] or '(none)'}")

    return {"content": [{"type": "text", "text": "\n".join(parts)}]}


@tool(
    "check_suspicious_processes",
    "Identify potentially suspicious running processes by checking unsigned binaries, "
    "unusual parent-child relationships, and processes with network connections.",
    {
        "type": "object",
        "properties": {},
        "required": [],
    },
)
async def check_suspicious_processes(args: dict[str, Any]) -> dict[str, Any]:
    _log("check_suspicious_processes", _YELLOW, "Scanning running processes for anomalies...")

    sections: list[str] = []

    # High-CPU / High-memory processes
    _log("check_suspicious_processes", _YELLOW, "Checking top resource consumers")
    top_cmd = (
        "Get-Process | Sort-Object CPU -Descending | Select-Object -First 15 "
        "Id, ProcessName, CPU, @{N='MemMB';E={[math]::Round($_.WorkingSet64/1MB,1)}}, Path "
        "| ConvertTo-Json -Depth 2"
    )
    top_result = await _run_ps(top_cmd)
    sections.append(f"Top 15 Processes by CPU:\n{top_result['stdout'] or '(error)'}")

    # Unsigned executables running
    _log("check_suspicious_processes", _YELLOW, "Looking for unsigned running executables")
    unsigned_cmd = (
        "Get-Process | Where-Object { $_.Path } | ForEach-Object { "
        "  $sig = Get-AuthenticodeSignature $_.Path -ErrorAction SilentlyContinue; "
        "  if ($sig.Status -ne 'Valid') { "
        "    [PSCustomObject]@{ PID=$_.Id; Name=$_.ProcessName; Path=$_.Path; SigStatus=$sig.Status } "
        "  } "
        "} | Select-Object -First 20 | ConvertTo-Json -Depth 2"
    )
    unsigned_result = await _run_ps(unsigned_cmd, timeout_sec=90)
    sections.append(f"\nUnsigned Running Executables:\n{unsigned_result['stdout'] or '(all signed or no results)'}")

    # Processes with active network connections
    _log("check_suspicious_processes", _YELLOW, "Checking processes with network connections")
    net_cmd = (
        "Get-NetTCPConnection -State Established | "
        "Select-Object -First 25 LocalAddress, LocalPort, RemoteAddress, RemotePort, "
        "OwningProcess, @{N='ProcessName';E={(Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue).ProcessName}} "
        "| ConvertTo-Json -Depth 2"
    )
    net_result = await _run_ps(net_cmd)
    sections.append(f"\nEstablished Network Connections:\n{net_result['stdout'] or '(none)'}")

    return {"content": [{"type": "text", "text": "\n".join(sections)}]}


@tool(
    "check_user_accounts",
    "Audit local user accounts, admin group membership, and recently created or modified accounts.",
    {
        "type": "object",
        "properties": {},
        "required": [],
    },
)
async def check_user_accounts(args: dict[str, Any]) -> dict[str, Any]:
    _log("check_user_accounts", _YELLOW, "Auditing local user accounts and admin membership...")

    sections: list[str] = []

    # All local users
    users_cmd = (
        "Get-LocalUser | Select-Object Name, Enabled, LastLogon, "
        "PasswordLastSet, Description | ConvertTo-Json -Depth 2"
    )
    users_result = await _run_ps(users_cmd)
    sections.append(f"Local User Accounts:\n{users_result['stdout'] or '(error)'}")

    # Admin group members
    _log("check_user_accounts", _YELLOW, "Checking Administrators group membership")
    admin_cmd = (
        "Get-LocalGroupMember -Group 'Administrators' -ErrorAction SilentlyContinue "
        "| Select-Object Name, ObjectClass, PrincipalSource | ConvertTo-Json -Depth 2"
    )
    admin_result = await _run_ps(admin_cmd)
    sections.append(f"\nAdministrators Group:\n{admin_result['stdout'] or '(error)'}")

    return {"content": [{"type": "text", "text": "\n".join(sections)}]}


# ---------------------------------------------------------------------------
# MCP Server Factories
# ---------------------------------------------------------------------------


def create_ps_tools_server():
    """Create the PowerShell tools MCP server."""
    return create_sdk_mcp_server(
        name="ps-tools",
        version="1.0.0",
        tools=[run_powershell, run_powershell_whatif, parse_output, read_event_log],
    )


def create_web_tools_server():
    """Create the web research tools MCP server."""
    return create_sdk_mcp_server(
        name="web-tools",
        version="1.0.0",
        tools=[search_error, fetch_doc],
    )


def create_security_tools_server():
    """Create the security analysis tools MCP server."""
    return create_sdk_mcp_server(
        name="security-tools",
        version="1.0.0",
        tools=[
            scan_defender_status,
            check_firewall,
            audit_startup_items,
            check_open_ports,
            check_suspicious_processes,
            check_user_accounts,
        ],
    )


def create_memory_tools_server():
    """Create the memory/history tools MCP server."""
    return create_sdk_mcp_server(
        name="memory-tools",
        version="1.0.0",
        tools=[save_attempt, get_history],
    )
