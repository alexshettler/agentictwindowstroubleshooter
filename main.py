#!/usr/bin/env python3
"""
Windows Troubleshooting Multi-Agent System — Entry Point

Initializes the Lead Dispatcher agent with PS_Expert and Web_Researcher subagents,
wires up custom MCP tools, and runs an interactive troubleshooting loop.

Usage:
    python main.py                          # Interactive mode
    python main.py "My WiFi keeps dropping" # Single-shot mode
"""

import asyncio
import json
import os
import sys
from typing import Any

from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)

# ---------------------------------------------------------------------------
# ANSI helpers for verbose console output
# ---------------------------------------------------------------------------
_CYAN = "\033[96m"
_YELLOW = "\033[93m"
_GREEN = "\033[92m"
_RED = "\033[91m"
_MAGENTA = "\033[95m"
_DIM = "\033[2m"
_BOLD = "\033[1m"
_RESET = "\033[0m"

# Set to False to suppress debug output (tool calls, tool results, system messages)
VERBOSE_MODE = False

from agents import build_agents, build_dispatcher_prompt, get_all_allowed_tools
from tools import (
    create_memory_tools_server,
    create_ps_tools_server,
    create_security_tools_server,
    create_web_tools_server,
)


def build_options() -> ClaudeAgentOptions:
    """Construct the ClaudeAgentOptions wiring everything together."""
    # Verify API key is loaded from .env
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise ValueError(
            "ANTHROPIC_API_KEY not found in environment. "
            "Please set it in your .env file."
        )
    
    print(f"Using API key from .env: {api_key[:20]}...")
    
    ps_server = create_ps_tools_server()
    web_server = create_web_tools_server()
    security_server = create_security_tools_server()
    memory_server = create_memory_tools_server()

    agents = build_agents()
    dispatcher_prompt = build_dispatcher_prompt()

    # The SDK will automatically use ANTHROPIC_API_KEY from the environment
    return ClaudeAgentOptions(
        system_prompt=dispatcher_prompt,
        mcp_servers={
            "ps-tools": ps_server,
            "web-tools": web_server,
            "security-tools": security_server,
            "memory-tools": memory_server,
        },
        allowed_tools=get_all_allowed_tools(),
        agents=agents,
        permission_mode="default",
        max_turns=30,
    )


def print_banner() -> None:
    print("=" * 60)
    print("  Windows Troubleshooting Bot")
    print("  Multi-Agent System (Claude Agent SDK)")
    print("=" * 60)
    print()
    print("Describe your Windows problem and the system will")
    print("diagnose and attempt to resolve it.")
    print()
    print("Commands:")
    print("  exit / quit  — End the session")
    print("  history      — Show troubleshooting history")
    print()


async def run_single_shot(prompt: str) -> None:
    """Run a single troubleshooting query and exit."""
    from claude_agent_sdk import query

    options = build_options()

    print(f"Problem: {prompt}\n")
    print("-" * 40)

    async for message in query(prompt=prompt, options=options):
        _print_message(message)

    print()


async def run_interactive() -> None:
    """Run an interactive troubleshooting session with conversation continuity."""
    print_banner()
    options = build_options()

    async with ClaudeSDKClient(options=options) as client:
        while True:
            try:
                user_input = input("\n[You] ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye.")
                break

            if not user_input:
                continue
            if user_input.lower() in ("exit", "quit"):
                print("Goodbye.")
                break

            # "history" shortcut
            if user_input.lower() == "history":
                user_input = (
                    "Retrieve and display all past troubleshooting attempts "
                    "using the get_history tool."
                )

            await client.query(user_input)

            print()
            async for message in client.receive_response():
                _print_message(message)


def _print_message(message: Any) -> None:
    """Pretty-print a message from the agent with optional verbose logging."""
    # Track if this message comes from a subagent
    is_subagent = getattr(message, "parent_tool_use_id", None) is not None
    prefix = f"{_MAGENTA}  [subagent]{_RESET} " if is_subagent else ""

    if isinstance(message, AssistantMessage):
        for block in message.content:
            if isinstance(block, TextBlock):
                # Always show text output
                print(f"{prefix}{block.text}")

            elif isinstance(block, ToolUseBlock):
                # Only show tool calls in verbose mode
                if VERBOSE_MODE:
                    if block.name == "Task":
                        # Subagent delegation
                        agent_type = block.input.get("subagent_type", "unknown")
                        desc = block.input.get("description", "")
                        prompt_preview = block.input.get("prompt", "")[:150]
                        print(f"\n{_YELLOW}{_BOLD}>> Delegating to [{agent_type}]{_RESET}: {desc}")
                        if prompt_preview:
                            print(f"{_DIM}   Prompt: {prompt_preview}...{_RESET}")
                    else:
                        # Regular tool call — show name + key input params
                        tool_input = block.input
                        print(f"\n{_CYAN}{_BOLD}>> Tool: {block.name}{_RESET}")
                        # Show the most relevant input fields
                        for key, val in tool_input.items():
                            val_str = str(val)
                            if len(val_str) > 200:
                                val_str = val_str[:200] + "..."
                            print(f"{_DIM}   {key}: {val_str}{_RESET}")

            elif isinstance(block, ToolResultBlock):
                # Only show tool results in verbose mode
                if VERBOSE_MODE:
                    content = block.content
                    is_err = block.is_error
                    label = f"{_RED}Tool Error" if is_err else f"{_GREEN}Tool Result"
                    if isinstance(content, str):
                        preview = content[:300] + ("..." if len(content) > 300 else "")
                        print(f"{prefix}{label}{_RESET}: {preview}")
                    elif isinstance(content, list):
                        for item in content:
                            if isinstance(item, dict) and item.get("type") == "text":
                                text = item["text"]
                                preview = text[:300] + ("..." if len(text) > 300 else "")
                                print(f"{prefix}{label}{_RESET}: {preview}")

    elif isinstance(message, SystemMessage):
        # Only show system messages in verbose mode
        if VERBOSE_MODE:
            print(f"{_DIM}[system] {message.subtype}: {json.dumps(message.data, default=str)[:200]}{_RESET}")

    elif isinstance(message, ResultMessage):
        if message.is_error:
            print(f"\n{_RED}{_BOLD}[Error]{_RESET} {message.result}")
        elif message.result:
            print(f"\n{message.result}")

        # Show cost/stats in dim text (always visible but less prominent)
        cost = message.total_cost_usd
        print(f"\n{_DIM}(Turns: {message.num_turns} | Duration: {message.duration_ms}ms"
              f"{f' | Cost: ${cost:.4f}' if cost is not None else ''}){_RESET}")


def main() -> None:
    if len(sys.argv) > 1:
        prompt = " ".join(sys.argv[1:])
        asyncio.run(run_single_shot(prompt))
    else:
        asyncio.run(run_interactive())


if __name__ == "__main__":
    main()
