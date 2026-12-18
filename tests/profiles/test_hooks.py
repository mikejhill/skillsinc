"""Test Copilot CLI to Claude Code hook conversion and its loss reports."""

from __future__ import annotations

from skillsinc.models import JsonValue
from skillsinc.profiles.hooks import CODEX, ConvertedHooks

PAYLOAD = "scripts get Claude's snake_case input, not Copilot's camelCase input, for"
OUTPUT = (
    "Claude reads hook output JSON differently (for example, permissionDecision"
    " belongs inside hookSpecificOutput), for"
)


class TestConvertedHooks:
    """Each Copilot hook entry becomes one Claude matcher group."""

    def test_camel_case_events_map_to_claude_events(self) -> None:
        """Rename events, carry bash and timeoutSec, and report payload changes."""
        hooks: dict[str, JsonValue] = {
            "sessionStart": [{"type": "command", "bash": "start.sh", "timeoutSec": 5}],
            "agentStop": [{"command": "stop.sh"}],
        }

        result = ConvertedHooks.convert(hooks)

        assert result.events == {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": "start.sh", "timeout": 5}]}
            ],
            "Stop": [
                {"hooks": [{"type": "command", "command": "stop.sh", "timeout": 30}]}
            ],
        }, f"Expected renamed events with timeouts, got {result.events!r}"
        assert result.losses == [
            f"{PAYLOAD}: agentStop, sessionStart",
            f"{OUTPUT}: sessionStart",
        ], f"Expected payload and output losses, got {result.losses!r}"

    def test_pascal_case_events_with_shared_output_carry_exactly(self) -> None:
        """Claude-format events whose output both harnesses read alike lose nothing."""
        hooks: dict[str, JsonValue] = {
            "Stop": [{"matcher": "x", "bash": "stop.sh", "timeout": 9}]
        }

        result = ConvertedHooks.convert(hooks)

        assert (result.events, result.losses) == (
            {
                "Stop": [
                    {
                        "matcher": "x",
                        "hooks": [
                            {"type": "command", "command": "stop.sh", "timeout": 9}
                        ],
                    }
                ]
            },
            [],
        ), f"Expected exact carry, got {result!r}"

    def test_pascal_case_pre_tool_use_reports_output_protocol(self) -> None:
        """A permission guard never syncs silently; Claude reads verdicts elsewhere."""
        hooks: dict[str, JsonValue] = {
            "PreToolUse": [{"matcher": "Bash", "bash": "guard.sh"}]
        }

        result = ConvertedHooks.convert(hooks)

        assert result.losses == [f"{OUTPUT}: PreToolUse"], (
            f"Expected output-protocol loss, got {result.losses!r}"
        )

    def test_unrepresentable_parts_are_reported(self) -> None:
        """Report missing events, foreign matchers, dropped fields, skipped hooks."""
        hooks: dict[str, JsonValue] = {
            "errorOccurred": [{"bash": "err.sh"}],
            "preToolUse": [
                {
                    "matcher": "bash",
                    "bash": "a.sh",
                    "cwd": "x",
                    "env": {"A": "1"},
                },
                {"powershell": "only.ps1"},
                {"type": "http", "url": "https://hooks.example"},
                "not an object",
            ],
            "sessionEnd": "not a list",
        }

        result = ConvertedHooks.convert(hooks)

        assert result.events == {
            "PreToolUse": [
                {
                    "matcher": "bash",
                    "hooks": [{"type": "command", "command": "a.sh", "timeout": 30}],
                }
            ]
        }, f"Expected one converted hook, got {result.events!r}"
        assert result.losses == [
            "drops events Claude Code lacks: errorOccurred",
            f"{PAYLOAD}: preToolUse, sessionEnd",
            f"{OUTPUT}: preToolUse",
            (
                "matchers are tested against Claude tool names (Bash, Edit), not"
                " Copilot's, for: preToolUse"
            ),
            "drops hook fields: cwd, env",
            "drops hooks with no bash, command, or exec command for: preToolUse",
        ], f"Expected every loss reported, got {result.losses!r}"

    def test_powershell_override_is_reported_beside_command(self) -> None:
        """Keep ``command`` and report the dropped Windows override."""
        hooks: dict[str, JsonValue] = {
            "Stop": [{"command": "stop.sh", "powershell": "stop.ps1"}]
        }

        result = ConvertedHooks.convert(hooks)

        assert result.losses == ["drops hook fields: powershell"], (
            f"Expected powershell loss, got {result.losses!r}"
        )

    def test_exec_becomes_a_quoted_command(self) -> None:
        """Join ``exec`` and ``args`` into one shell-safe command."""
        hooks: dict[str, JsonValue] = {
            "Stop": [{"exec": "my tool", "args": ["--flag", "a b"]}]
        }

        result = ConvertedHooks.convert(hooks)

        handler = result.events["Stop"][0]
        assert handler == {
            "hooks": [
                {
                    "type": "command",
                    "command": "'my tool' --flag 'a b'",
                    "timeout": 30,
                }
            ]
        }, f"Expected quoted exec command, got {handler!r}"


class TestSkillMatchers:
    """Tool matchers survive conversion, so a hook fires only on skill loads."""

    def test_claude_skill_matcher_and_prompt_expansion_carry(self) -> None:
        """PostToolUse keeps ``Skill``; UserPromptExpansion is Claude-only and exact."""
        hooks: dict[str, JsonValue] = {
            "PostToolUse": [{"matcher": "Skill", "command": "uvx ctx hook"}],
            "UserPromptExpansion": [{"command": "uvx ctx hook"}],
        }

        result = ConvertedHooks.convert(hooks)

        handler: JsonValue = {
            "type": "command",
            "command": "uvx ctx hook",
            "timeout": 30,
        }
        assert result.events == {
            "PostToolUse": [{"matcher": "Skill", "hooks": [handler]}],
            "UserPromptExpansion": [{"hooks": [handler]}],
        }, f"Expected the matcher kept, got {result.events!r}"
        assert result.losses == [f"{OUTPUT}: PostToolUse"], (
            f"Expected only the shared-event output loss, got {result.losses!r}"
        )

    def test_codex_bash_matcher_and_codex_events(self) -> None:
        """Codex keeps ``Bash``, maps camelCase events, and drops events it lacks."""
        hooks: dict[str, JsonValue] = {
            "PostToolUse": [{"matcher": "Bash", "bash": "hook", "timeoutSec": 5}],
            "userPromptSubmitted": [{"bash": "hook"}],
            "PostCompact": [{"bash": "reset"}],
            "UserPromptExpansion": [{"bash": "hook"}],
            "notification": [{"bash": "n"}],
        }

        result = ConvertedHooks.convert(hooks, CODEX)

        def handler(command: str, timeout: int = 30) -> JsonValue:
            return {"type": "command", "command": command, "timeout": timeout}

        assert result.events == {
            "PostToolUse": [{"matcher": "Bash", "hooks": [handler("hook", 5)]}],
            "UserPromptSubmit": [{"hooks": [handler("hook")]}],
            "PostCompact": [{"hooks": [handler("reset")]}],
        }, f"Expected Codex groups, got {result.events!r}"
        assert result.losses == [
            "drops events Codex lacks: UserPromptExpansion, notification",
            "scripts get Codex's snake_case input, not Copilot's camelCase input,"
            " for: userPromptSubmitted",
            "Codex reads hook output JSON differently (for example,"
            " permissionDecision belongs inside hookSpecificOutput), for:"
            " PostToolUse, userPromptSubmitted",
        ], f"Expected Codex losses, got {result.losses!r}"

    def test_camel_tool_matcher_is_a_loss(self) -> None:
        """A Copilot ``skill`` matcher is kept but reported for Claude's names."""
        hooks: dict[str, JsonValue] = {
            "postToolUse": [{"matcher": "skill", "bash": "hook"}]
        }

        result = ConvertedHooks.convert(hooks)

        assert result.events["PostToolUse"][0] == {
            "matcher": "skill",
            "hooks": [{"type": "command", "command": "hook", "timeout": 30}],
        }, f"Expected the matcher carried, got {result.events!r}"
        assert any(
            loss.startswith("matchers are tested against Claude tool names")
            for loss in result.losses
        ), f"Expected a matcher loss, got {result.losses!r}"
