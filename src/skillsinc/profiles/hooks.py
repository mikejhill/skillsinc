"""Convert Copilot CLI hook files into Claude-style hook groups.

Claude Code (``settings.json``) and Codex (``hooks.json``) read the same shape:
events holding matcher groups of command handlers. They differ in the events
they define, so each is a ``HookTarget``.
"""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from skillsinc.models import JsonValue

# Copilot CLI camelCase events and the Claude Code event each one maps to
CAMEL_EVENTS: Final[Mapping[str, str]] = {
    "sessionStart": "SessionStart",
    "sessionEnd": "SessionEnd",
    "userPromptSubmitted": "UserPromptSubmit",
    "preToolUse": "PreToolUse",
    "postToolUse": "PostToolUse",
    "postToolUseFailure": "PostToolUseFailure",
    "permissionRequest": "PermissionRequest",
    "notification": "Notification",
    "agentStop": "Stop",
    "subagentStart": "SubagentStart",
    "subagentStop": "SubagentStop",
    "preCompact": "PreCompact",
}
# Every event Claude Code defines (code.claude.com/docs/en/hooks, 2026-12-18)
CLAUDE_EVENTS: Final = frozenset(
    {
        "SessionStart",
        "Setup",
        "UserPromptSubmit",
        "UserPromptExpansion",
        "PreSkillShellCommand",
        "PreToolUse",
        "PermissionRequest",
        "PermissionDenied",
        "PostToolUse",
        "PostToolUseFailure",
        "PostToolBatch",
        "Notification",
        "MessageDisplay",
        "SubagentStart",
        "SubagentStop",
        "TaskCreated",
        "TaskCompleted",
        "Stop",
        "StopFailure",
        "Interrupt",
        "TeammateIdle",
        "InstructionsLoaded",
        "ConfigChange",
        "CwdChanged",
        "DirectoryAdded",
        "FileChanged",
        "WorktreeCreate",
        "WorktreeRemove",
        "PreCompact",
        "PostCompact",
        "PreModelSwitch",
        "PostModelSwitch",
        "Elicitation",
        "ElicitationResult",
        "SessionEnd",
    }
)
# Every event Codex defines (learn.chatgpt.com/docs/hooks, 2026-12-18)
CODEX_EVENTS: Final = frozenset(
    {
        "SessionStart",
        "SessionEnd",
        "PreToolUse",
        "PermissionRequest",
        "PostToolUse",
        "PreCompact",
        "PostCompact",
        "UserPromptSubmit",
        "SubagentStart",
        "SubagentStop",
        "Stop",
        "Interrupt",
        "PreModelRequest",
        "PostModelRequest",
    }
)
# camelCase events whose matcher Copilot tests against its own tool names
TOOL_EVENTS: Final = frozenset(
    {"preToolUse", "postToolUse", "postToolUseFailure", "permissionRequest"}
)
CARRIED_FIELDS: Final = frozenset(
    {
        "type",
        "bash",
        "command",
        "powershell",
        "exec",
        "args",
        "timeoutSec",
        "timeout",
        "matcher",
    }
)
DEFAULT_TIMEOUT: Final = 30
# Events Copilot CLI also runs whose stdout JSON Claude Code and Codex read
# differently from Copilot CLI (for example permissionDecision inside
# hookSpecificOutput); Stop, SubagentStop, SessionEnd, and PreCompact agree.
# Events only the target runs are written for its protocol, so they lose nothing
OUTPUT_EVENTS: Final = frozenset(
    {
        "SessionStart",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "PermissionRequest",
        "Notification",
        "SubagentStart",
    }
)


@dataclass(frozen=True, slots=True)
class LossMessages:
    """One target's loss messages, in report order."""

    missing: str
    camel: str
    output: str
    matched: str
    dropped: str
    skipped: str

    def ordered(self) -> tuple[str, ...]:
        """Return every message in report order."""
        return (
            self.missing,
            self.camel,
            self.output,
            self.matched,
            self.dropped,
            self.skipped,
        )


@dataclass(frozen=True, slots=True)
class HookTarget:
    """A harness that reads Claude-style hook groups, and its loss messages."""

    harness: str
    """The harness's full name, such as ``Claude Code``."""
    short: str
    """The name used inside loss messages, such as ``Claude``."""
    events: frozenset[str]
    tools: str
    """Example tool names its matchers are tested against."""

    @property
    def messages(self) -> LossMessages:
        """Return the loss messages for this target."""
        return LossMessages(
            missing=f"drops events {self.harness} lacks",
            camel=f"scripts get {self.short}'s snake_case input, not Copilot's"
            " camelCase input, for",
            output=f"{self.short} reads hook output JSON differently (for"
            " example, permissionDecision belongs inside hookSpecificOutput), for",
            matched=f"matchers are tested against {self.short} tool names"
            f" ({self.tools}), not Copilot's, for",
            dropped="drops hook fields",
            skipped="drops hooks with no bash, command, or exec command for",
        )


CLAUDE_CODE: Final = HookTarget("Claude Code", "Claude", CLAUDE_EVENTS, "Bash, Edit")
CODEX: Final = HookTarget("Codex", "Codex", CODEX_EVENTS, "Bash, apply_patch")


@dataclass(slots=True)
class ConvertedHooks:
    """The hook groups for one Copilot hook file in one target, plus what was lost."""

    events: dict[str, list[JsonValue]] = field(default_factory=dict)
    losses: list[str] = field(default_factory=list)

    @classmethod
    def convert(
        cls, hooks: Mapping[str, JsonValue], target: HookTarget = CLAUDE_CODE
    ) -> ConvertedHooks:
        """Convert the ``hooks`` object of a Copilot CLI hook file for ``target``.

        A ``matcher`` is carried as written. On a camelCase tool event it was
        meant for Copilot's tool names, so that is reported as a loss.
        """
        result = cls()
        losses = target.messages
        found: dict[str, set[str]] = {message: set() for message in losses.ordered()}
        for event, entries in hooks.items():
            mapped = CAMEL_EVENTS.get(event, event)
            if mapped not in target.events:
                found[losses.missing].add(event)
                continue
            if event in CAMEL_EVENTS:
                found[losses.camel].add(event)
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, dict):
                    continue
                group = cls._group(event, mapped, entry, found, losses)
                if group is not None:
                    result.events.setdefault(mapped, []).append(group)
        result.losses = [
            f"{message}: {', '.join(sorted(names))}"
            for message, names in found.items()
            if names
        ]
        return result

    # Internals

    @classmethod
    def _group(
        cls,
        event: str,
        target: str,
        entry: Mapping[str, JsonValue],
        found: dict[str, set[str]],
        losses: LossMessages,
    ) -> dict[str, JsonValue] | None:
        """Return the matcher group for one entry, recording its losses."""
        handler = cls._handler(entry)
        if handler is None:
            found[losses.skipped].add(event)
            return None
        found[losses.dropped].update(key for key in entry if key not in CARRIED_FIELDS)
        if "powershell" in entry:
            found[losses.dropped].add("powershell")
        if target in OUTPUT_EVENTS:
            found[losses.output].add(event)
        group: dict[str, JsonValue] = {"hooks": [handler]}
        matcher = entry.get("matcher")
        if isinstance(matcher, str) and matcher:
            group = {"matcher": matcher, **group}
            if event in TOOL_EVENTS:
                found[losses.matched].add(event)
        return group

    @staticmethod
    def _handler(entry: Mapping[str, JsonValue]) -> dict[str, JsonValue] | None:
        """Return the Claude command handler for one entry, or None if it has none."""
        if entry.get("type", "command") != "command":
            return None
        command = entry.get("bash", entry.get("command"))
        executable = entry.get("exec")
        if not isinstance(command, str) and isinstance(executable, str):
            args = entry.get("args", [])
            words = [str(arg) for arg in args] if isinstance(args, list) else []
            command = shlex.join([executable, *words])
        if not isinstance(command, str) or not command:
            return None
        timeout = entry.get("timeoutSec", entry.get("timeout", DEFAULT_TIMEOUT))
        return {"type": "command", "command": command, "timeout": timeout}
