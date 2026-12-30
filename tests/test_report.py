"""Test readable summaries, verbose details, and versioned JSON results."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from skillsinc.applier import DestinationResult
from skillsinc.config import DestinationConfig
from skillsinc.plan import Action, Change, DestinationPlan, Plan, Skip
from skillsinc.report import Reporter


class TestReporter:
    """Reports preserve actionable detail while collapsing repetitive skill entries."""

    @staticmethod
    def plan(tmp_path: Path) -> Plan:
        """Build a mixed report with changes, warnings, and conversion losses."""
        destination = DestinationConfig("target", "generic", tmp_path)
        changes = (
            Change(Action.CREATE, "skills/sample/SKILL.md", None),
            Change(Action.CREATE, "skills/sample/ref.md", None),
            Change(
                Action.UPDATE,
                "AGENTS.md",
                "old",
                block=True,
                note="overwrites local edits",
            ),
        )
        skipped = (
            Skip("unsupported", "no location"),
            Skip("lossy", "drops tools", lossy=True),
        )
        return Plan(
            (
                DestinationPlan(
                    destination,
                    changes=changes,
                    skipped=skipped,
                    notes=("accepted loss",),
                ),
            ),
            {},
        )

    def test_plan_warnings_appear_in_text_and_json(self, tmp_path: Path) -> None:
        """Duplicate-load warnings reach both people and programs."""
        plan = Plan(self.plan(tmp_path).destinations, {}, warnings=("twice",))

        text = Reporter().plan_text(plan, applied=False)
        data = json.loads(Reporter().plan_json(plan))

        assert "warning: twice" in text, f"Expected warning line, got {text!r}"
        assert data["warnings"] == ["twice"], f"Expected warnings key, got {data!r}"

    @pytest.mark.parametrize("verbose", [False, True])
    def test_verbose_controls_collapsing_and_unsupported_details(
        self, tmp_path: Path, *, verbose: bool
    ) -> None:
        """Expand files and show conversion details only in verbose output."""
        plan = self.plan(tmp_path)

        result = Reporter(verbose=verbose).plan_text(plan, applied=False)

        expected_path = (
            "skills/sample/SKILL.md" if verbose else "skills/sample/ (2 files)"
        )
        assert expected_path in result, (
            f"Expected skill detail and warnings, got {result!r}"
        )
        assert "skipped (lossy) lossy" in result, (
            f"Expected skill detail and warnings, got {result!r}"
        )
        assert "[managed block]" in result, (
            f"Expected skill detail and warnings, got {result!r}"
        )
        assert ("skipped unsupported" in result) is verbose, (
            f"Expected verbose details {verbose}, got {result!r}"
        )
        assert ("note: accepted loss" in result) is verbose, (
            f"Expected verbose details {verbose}, got {result!r}"
        )
        assert "Run `skillsinc sync` to apply" in result, (
            f"Expected preview apply guidance, got {result!r}"
        )

    def test_applied_summary_omits_preview_guidance(self, tmp_path: Path) -> None:
        """Applied reports describe actions without asking the user to apply again."""
        result = Reporter().plan_text(self.plan(tmp_path), applied=True)

        assert "Run `skillsinc sync`" not in result, (
            f"Expected applied counts only, got {result!r}"
        )
        assert "2 create, 1 update" in result, (
            f"Expected applied counts only, got {result!r}"
        )

    def test_empty_plan_explains_configuration(self) -> None:
        """An empty destination list tells the user to enable destinations."""
        result = Reporter().plan_text(Plan((), {}), applied=False)

        assert "No enabled destinations" in result, (
            f"Expected empty configuration guidance, got {result!r}"
        )
        assert "Summary: no changes." in result, (
            f"Expected empty configuration guidance, got {result!r}"
        )

    def test_blocked_errors_are_collapsed_and_counted(self, tmp_path: Path) -> None:
        """Collapse repeated skill conflicts while retaining source failure detail."""
        destination = DestinationPlan(
            DestinationConfig("target", "generic", tmp_path),
            errors=(
                "skills/sample/SKILL.md: conflict",
                "skills/sample/ref.md: conflict",
                "root failure",
            ),
        )

        result = Reporter().plan_text(
            Plan((destination,), {"library": "missing source"}), applied=False
        )

        assert "skills/sample/ (2 files): conflict" in result, (
            f"Expected collapsed destination and source errors, got {result!r}"
        )
        assert "root failure" in result, (
            f"Expected collapsed destination and source errors, got {result!r}"
        )
        assert "error: missing source" in result, (
            f"Expected collapsed destination and source errors, got {result!r}"
        )
        assert "1 destination(s) blocked" in result, (
            f"Expected collapsed destination and source errors, got {result!r}"
        )

    @staticmethod
    def change_lines(
        tmp_path: Path, *changes: Change, verbose: bool = False
    ) -> list[str]:
        """Return the lines a plan of ``changes`` prints below its destination."""
        plan = DestinationPlan(
            DestinationConfig("target", "generic", tmp_path), changes=changes
        )
        text = Reporter(verbose=verbose).plan_text(Plan((plan,), {}), applied=True)
        _, _, body = text.partition(f"-> {tmp_path}\n")
        return body.partition("\n\n")[0].splitlines()

    def test_mixed_actions_in_one_skill_share_a_line(self, tmp_path: Path) -> None:
        """Interleaved creates, updates, and later deletes never repeat a skill."""
        lines = self.change_lines(
            tmp_path,
            Change(Action.UPDATE, "skills/one/SKILL.md", "old"),
            Change(Action.CREATE, "skills/one/a.md", None),
            Change(Action.UPDATE, "skills/one/b.md", "old"),
            Change(Action.CREATE, "skills/two/SKILL.md", None),
            Change(Action.DELETE, "skills/one/c.md", "old"),
        )

        assert lines == [
            "  ~ update skills/one/ (4 files: 1 create, 2 update, 1 delete)",
            "  + create skills/two/ (1 file)",
        ], f"Expected one line per skill, got {lines!r}"

    def test_verbose_lists_every_file_of_a_mixed_skill(self, tmp_path: Path) -> None:
        """Verbose output keeps each file with its own action."""
        lines = self.change_lines(
            tmp_path,
            Change(Action.UPDATE, "skills/one/SKILL.md", "old"),
            Change(Action.CREATE, "skills/one/a.md", None),
            verbose=True,
        )

        assert lines == [
            "  ~ update skills/one/SKILL.md",
            "  + create skills/one/a.md",
        ], f"Expected one line per file, got {lines!r}"

    def test_note_on_some_files_is_kept_below_the_skill(self, tmp_path: Path) -> None:
        """Collapsing never hides that some files overwrite local edits."""
        note = "overwrites local edits"
        lines = self.change_lines(
            tmp_path,
            Change(Action.UPDATE, "skills/one/SKILL.md", "old", note=note),
            Change(Action.UPDATE, "skills/one/a.md", "old"),
        )

        assert lines == [
            "  ~ update skills/one/ (2 files)",
            "      overwrites local edits (1 file)",
        ], f"Expected the note below the skill, got {lines!r}"

    def test_note_on_every_file_stays_on_the_line(self, tmp_path: Path) -> None:
        """A note that all files share needs no line of its own."""
        note = "overwrites local edits"
        lines = self.change_lines(
            tmp_path,
            Change(Action.UPDATE, "skills/one/SKILL.md", "old", note=note),
            Change(Action.UPDATE, "skills/one/a.md", "old", note=note),
        )

        assert lines == [
            "  ~ update skills/one/ (2 files)  (overwrites local edits)"
        ], f"Expected the shared note inline, got {lines!r}"

    @pytest.mark.parametrize(
        ("actions", "label"),
        [
            ((Action.UPDATE, Action.ADOPT), "! adopt "),
            ((Action.DELETE, Action.FORGET), "- delete"),
            ((Action.TRACK, Action.FORGET), "= track "),
            ((Action.DELETE, Action.TRACK), "~ update"),
        ],
    )
    def test_mixed_skill_label_describes_the_whole_skill(
        self, tmp_path: Path, actions: tuple[Action, Action], label: str
    ) -> None:
        """Takeovers stand out, and removals do not read as updates."""
        lines = self.change_lines(
            tmp_path,
            *(
                Change(action, f"skills/one/{index}.md", "old")
                for index, action in enumerate(actions)
            ),
        )

        assert len(lines) == 1, f"Expected one line, got {lines!r}"
        assert lines[0].startswith(f"  {label} skills/one/ (2 files: "), (
            f"Expected label {label!r}, got {lines!r}"
        )

    def test_interleaved_errors_in_one_skill_are_merged(self, tmp_path: Path) -> None:
        """The same error is not repeated when another one falls in between."""
        plan = DestinationPlan(
            DestinationConfig("target", "generic", tmp_path),
            errors=(
                "skills/one/a.md: conflict",
                "skills/one/b.md: unreadable",
                "skills/one/c.md: conflict",
            ),
        )

        text = Reporter().plan_text(Plan((plan,), {}), applied=False)

        assert text.count("conflict") == 1, f"Expected one conflict, got {text!r}"
        assert "skills/one/ (2 files): conflict" in text, (
            f"Expected both conflicts counted, got {text!r}"
        )

    def test_json_includes_apply_failure_and_actual_count(self, tmp_path: Path) -> None:
        """Report application failures and successful prefixes in JSON."""
        plan = self.plan(tmp_path)
        results = (DestinationResult("target", 1, "changed since planning"),)

        output = Reporter().plan_json(plan, results)

        result = json.loads(output)
        assert (
            result["version"],
            result["ok"],
            result["applied"],
            result["destinations"][0]["applied"],
            result["destinations"][0]["errors"],
        ) == (1, False, True, 1, ["changed since planning"]), (
            f"Expected versioned apply failure and count, got {output}"
        )

    def test_json_preview_has_no_applied_results(self, tmp_path: Path) -> None:
        """Preview JSON distinguishes planning from application."""
        output = Reporter().plan_json(self.plan(tmp_path))

        result = json.loads(output)
        assert result["applied"] is False, f"Expected unapplied preview, got {output}"
        assert result["destinations"][0]["applied"] == 0, (
            f"Expected unapplied preview, got {output}"
        )

    def test_results_text_reports_only_failures(self) -> None:
        """Text results omit successful destinations and explain stopped failures."""
        result = Reporter().results_text(
            (DestinationResult("okay", 2), DestinationResult("failed", 1, "disk error"))
        )

        assert result == "error: failed: stopped after 1 change(s): disk error\n", (
            f"Expected one failure line, got {result!r}"
        )
