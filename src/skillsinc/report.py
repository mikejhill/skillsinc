"""Render plans, results, and profile tables as text or versioned JSON."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence, Set
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final

from skillsinc.applier import DestinationResult
from skillsinc.config import SourceConfig
from skillsinc.history import SyncRecord
from skillsinc.layers import NAMED, ROUTES, Layers, MergedEntry
from skillsinc.models import Kind
from skillsinc.plan import Action, Change, DestinationPlan, Plan
from skillsinc.profiles.base import Profile
from skillsinc.remote import RemoteCache
from skillsinc.selection import Origin, Selection
from skillsinc.upgrades import ConfigChange

REPORT_VERSION: Final = 1
SKILL_FILE_DEPTH: Final = 3  # skills/<name>/<file>
SYMBOLS: Final = {
    Action.CREATE: "+",
    Action.UPDATE: "~",
    Action.DELETE: "-",
    Action.ADOPT: "!",
    Action.TRACK: "=",
    Action.FORGET: "?",
}


@dataclass(frozen=True, slots=True)
class SourceStatus:
    """One source's health for ``skillsinc status``."""

    name: str
    type: str
    """``local``, ``github``, or ``git``."""
    location: str
    state: str
    """``ok``, ``missing``, ``not-fetched``, or ``failing``."""
    library: str | None = None
    ref: str | None = None
    commit: str | None = None
    updated_at: str | None = None
    checked_at: str | None = None
    succeeded_at: str | None = None
    failures: int = 0
    error: str | None = None
    category: str | None = None
    hint: str | None = None

    @property
    def healthy(self) -> bool:
        """Return True unless the source is missing or its last refresh failed."""
        return self.state in {"ok", "not-fetched"}

    @classmethod
    def of(cls, source: SourceConfig, cache: RemoteCache) -> SourceStatus:
        """Describe ``source`` from disk alone, without contacting a remote."""
        remote = source.remote
        if remote is None:
            found = source.path.is_dir()
            return cls(
                source.name,
                "local",
                str(source.path),
                "ok" if found else "missing",
                library=str(source.path),
            )
        stored = cache.state(source)
        library = cache.library(source)
        if stored.failing:
            state = "failing"
        elif library is None:
            state = "not-fetched"
        else:
            state = "ok"
        return cls(
            source.name,
            "github" if remote.github else "git",
            remote.label,
            state,
            library=None if library is None else str(library),
            ref=remote.ref,
            commit=stored.commit,
            updated_at=stored.updated_at,
            checked_at=stored.checked_at,
            succeeded_at=stored.succeeded_at,
            failures=stored.failures,
            error=stored.error,
            category=stored.category,
            hint=stored.hint,
        )


class Reporter:
    """Format SkillSinc output for people (text) or programs (JSON)."""

    def __init__(self, *, verbose: bool = False) -> None:
        self._verbose = verbose

    # Plans

    def plan_text(  # noqa: PLR0913 - independent parts of one report
        self,
        plan: Plan,
        *,
        applied: bool,
        configuration: Sequence[ConfigChange] = (),
        configuration_warnings: Sequence[str] = (),
        selection: Selection | None = None,
        layers: Layers | None = None,
    ) -> str:
        """Return a readable plan, one section per destination.

        ``configuration`` lists changes to the configuration file and the
        schema beside it: planned for ``plan``, made for ``sync``. ``layers``
        gives the files merged into the configuration, if it has includes.
        """
        lines: list[str] = [f"Project: {plan.project}"] if plan.project else []
        if layers is not None:
            # A scheduled sync would repeat the whole merge in every log entry
            full = self._verbose or not applied
            lines.extend(
                self._layers_text(layers)
                if full
                else [f"Includes: {', '.join(map(str, layers.files[:-1])) or 'none'}"]
            )
        if selection is not None and selection.origin is not Origin.NONE:
            active = ", ".join(selection.active) or "none"
            lines.append(f"Profiles: {active} (from {selection.origin.value})")
            if selection.inactive_destinations:
                skipped = ", ".join(selection.inactive_destinations)
                lines.append(f"Left alone by profiles: {skipped}")
        lines.extend(f"error: {message}" for message in plan.source_errors.values())
        lines.extend(f"warning: {message}" for message in plan.source_warnings.values())
        for destination in plan.destinations:
            lines.extend(self._destination_text(destination))
        if not plan.destinations:
            lines.append("No enabled destinations are routed. Edit the configuration.")
        if configuration:
            lines.append("Configuration:")
            lines.extend(f"  + {change.describe()}" for change in configuration)
        warnings = [
            *plan.warnings,
            *configuration_warnings,
            *(selection.warnings if selection is not None else ()),
        ]
        if warnings:
            lines.append("")
            lines.extend(f"warning: {warning}" for warning in warnings)
        lines.append("")
        lines.append(self._summary(plan, applied=applied, configuration=configuration))
        return "\n".join(lines) + "\n"

    def plan_json(  # noqa: PLR0913 - independent parts of one report
        self,
        plan: Plan,
        results: Sequence[DestinationResult] | None = None,
        *,
        configuration: Sequence[ConfigChange] = (),
        configuration_warnings: Sequence[str] = (),
        selection: Selection | None = None,
        layers: Layers | None = None,
    ) -> str:
        """Return the plan (and, after a sync, the results) as versioned JSON."""
        outcome = {result.name: result for result in results or ()}
        data = {
            "version": REPORT_VERSION,
            "ok": plan.ok and all(result.error is None for result in outcome.values()),
            "applied": results is not None,
            "project": plan.project or None,
            "source_errors": dict(plan.source_errors),
            "source_warnings": dict(plan.source_warnings),
            "warnings": [
                *plan.warnings,
                *configuration_warnings,
                *(selection.warnings if selection is not None else ()),
            ],
            "profiles": Reporter._profiles_summary(selection),
            "configuration": [
                {"action": change.action.value, "path": str(change.path)}
                for change in configuration
            ],
            "includes": None if layers is None else self._layers_json(layers),
            "destinations": [
                self._destination_json(
                    destination, outcome.get(destination.destination.name)
                )
                for destination in plan.destinations
            ],
        }
        return json.dumps(data, indent=2) + "\n"

    def results_text(self, results: Sequence[DestinationResult]) -> str:
        """Return one line per destination that failed while applying."""
        return "".join(
            f"error: {result.name}: stopped after {result.applied} change(s):"
            f" {result.error}\n"
            for result in results
            if result.error is not None
        )

    # Includes

    @classmethod
    def _layers_text(cls, layers: Layers) -> list[str]:
        """Return the merged configuration: every entry and the file it is from."""
        number = {file: f"[{at}]" for at, file in enumerate(layers.files, start=1)}
        lines = ["Configuration files, later ones override earlier ones:"]
        lines.extend(f"  {label} {file}" for file, label in number.items())
        reached: dict[bool, set[str]] = {True: set(), False: set()}
        for route in layers.entries(ROUTES):
            reached[route.enabled].update(route.names("destinations"))
        frozen = reached[False] - reached[True]
        for section in (*NAMED, ROUTES):
            entries = list(layers.entries(section))
            if entries:
                lines.append(f"  {section}:")
            for entry in entries:
                note = ""
                if section == ROUTES:
                    ends = ("sources", "destinations")
                    note = ": " + " -> ".join(", ".join(entry.names(e)) for e in ends)
                if not entry.enabled:
                    note += " (disabled)"
                elif section == "destinations" and entry.label in frozen:
                    note += " (left alone, only disabled routes reach it)"
                lines.append(cls._entry_text(entry, number, note))
        if layers.removed:
            lines.append("  removed:")
            lines.extend(
                f"    {'.'.join(key)} by {number[file]}"
                for key, file in layers.removed.items()
            )
        return lines

    @staticmethod
    def _entry_text(entry: MergedEntry, number: Mapping[Path, str], note: str) -> str:
        """Return one merged entry, its file, and what other files set in it."""
        changed: dict[Path, list[str]] = {}
        for key, file in entry.overrides.items():
            changed.setdefault(file, []).append(key)
        sets = "".join(
            f"; {number[file]} sets {', '.join(keys)}" for file, keys in changed.items()
        )
        return f"    {entry.label} {number[entry.file]}{note}{sets}"

    @staticmethod
    def _layers_json(layers: Layers) -> dict[str, object]:
        """Return the merged files, and each entry's origin, for the JSON report."""
        return {
            "files": [str(file) for file in layers.files],
            **{
                section: [
                    {
                        "name": entry.label,
                        "file": str(entry.file),
                        "overrides": {
                            key: str(file) for key, file in entry.overrides.items()
                        },
                    }
                    for entry in layers.entries(section)
                ]
                for section in (*NAMED, ROUTES)
            },
            "removed": [
                {"key": ".".join(key), "file": str(file)}
                for key, file in layers.removed.items()
            ],
        }

    # Profiles

    @staticmethod
    def status_text(states: Sequence[SourceStatus]) -> str:
        """Return each source's state, with the error and remedy when failing."""
        lines: list[str] = []
        for status in states:
            ref = f" (ref {status.ref})" if status.ref is not None else ""
            lines.append(f"{status.name}: {status.type} {status.location}{ref}")
            details: list[tuple[str, str | None]] = [
                ("state", Reporter._state_label(status))
            ]
            if status.type != "local":
                commit = status.commit[:12] if status.commit is not None else None
                details += [
                    ("commit", commit),
                    ("updated", status.updated_at),
                    ("last checked", status.checked_at),
                    ("last success", status.succeeded_at),
                    ("error", status.error),
                    ("fix", status.hint),
                ]
            lines.extend(
                f"  {label}: {value}" for label, value in details if value is not None
            )
        if not states:
            lines.append("No sources are configured.")
        failing = [status.name for status in states if not status.healthy]
        lines.append("")
        lines.append(
            f"Needs attention: {', '.join(failing)}."
            if failing
            else "All sources are healthy."
        )
        return "\n".join(lines) + "\n"

    @staticmethod
    def status_json(states: Sequence[SourceStatus]) -> str:
        """Return each source's state as versioned JSON."""
        data = {
            "version": REPORT_VERSION,
            "ok": all(status.healthy for status in states),
            "sources": [
                {**asdict(status), "healthy": status.healthy} for status in states
            ],
        }
        return json.dumps(data, indent=2) + "\n"

    @staticmethod
    def _state_label(status: SourceStatus) -> str:
        """Return a readable state."""
        if status.state == "failing":
            plural = "es" if status.failures != 1 else ""
            serving = (
                "serving the cached copy"
                if status.library is not None
                else "nothing cached yet"
            )
            return f"failing ({status.failures} failed refresh{plural}; {serving})"
        if status.state == "not-fetched":
            return "not fetched yet; `skillsinc sync` fetches it"
        if status.state == "missing":
            return "directory not found"
        return "ok"

    @staticmethod
    def selection_text(selection: Selection) -> str:
        """Return each sync profile, whether it applies here, and why."""
        if selection.origin is Origin.NONE:
            return (
                "No sync profiles are defined; every route applies.\n"
                "Define them under profiles and tag routes with them; see"
                " docs/guides/configuration.md#profiles.\n"
            )
        header = ["profile", "active", "routes", "reason", "description"]
        rows = [
            [
                state.profile.name,
                "yes" if state.active else "no",
                str(state.routes),
                state.reason,
                state.profile.description,
            ]
            for state in selection.states
        ]
        lines = [Reporter._table([header, *rows])]
        lines.append(f"\nSelected by: {selection.origin.value}\n")
        if selection.inactive_destinations:
            skipped = ", ".join(selection.inactive_destinations)
            lines.append(f"Left alone: {skipped}\n")
        lines.extend(f"warning: {warning}\n" for warning in selection.warnings)
        return "".join(lines)

    @staticmethod
    def history_text(records: Sequence[SyncRecord]) -> str:
        """Return recent syncs as a table, newest first."""
        if not records:
            return "No syncs recorded yet.\n"
        rows = [("STARTED", "TRIGGER", "RESULT", "TIME", "PROFILES", "SUMMARY")]
        for record in records:
            profiles = record.profiles
            rows.append(
                (
                    record.started.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                    record.trigger.value,
                    "ok" if record.ok else "FAILED",
                    f"{record.duration:.1f}s",
                    ", ".join(profiles) if profiles is not None and profiles else "-",
                    record.summary(),
                )
            )
        widths = [max(len(row[column]) for row in rows) for column in range(5)]
        lines = [
            "  ".join(
                cell.ljust(width) for cell, width in zip(row, widths, strict=False)
            )
            + "  "
            + row[5]
            for row in rows
        ]
        return "\n".join(lines) + "\n"

    @staticmethod
    def history_json(records: Sequence[SyncRecord]) -> str:
        """Return recent syncs as versioned JSON, newest first."""
        data = {
            "version": REPORT_VERSION,
            "runs": [record.to_json() for record in records],
        }
        return json.dumps(data, indent=2) + "\n"

    @staticmethod
    def selection_json(selection: Selection) -> str:
        """Return the sync profiles and their states as versioned JSON."""
        data = {
            "version": REPORT_VERSION,
            "origin": selection.origin.value,
            "active": list(selection.active),
            "inactive_destinations": list(selection.inactive_destinations),
            "warnings": list(selection.warnings),
            "profiles": [
                {
                    "name": state.profile.name,
                    "description": state.profile.description,
                    "active": state.active,
                    "reason": state.reason,
                    "routes": state.routes,
                }
                for state in selection.states
            ],
        }
        return json.dumps(data, indent=2) + "\n"

    @staticmethod
    def _profiles_summary(selection: Selection | None) -> dict[str, object] | None:
        """Return the plan report's ``profiles`` member, or None without profiles."""
        if selection is None or selection.origin is Origin.NONE:
            return None
        return {
            "origin": selection.origin.value,
            "active": list(selection.active),
            "inactive_destinations": list(selection.inactive_destinations),
        }

    @staticmethod
    def _table(rows: Sequence[Sequence[str]]) -> str:
        """Return ``rows`` as left-aligned columns, the first row a header."""
        widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
        return "".join(
            "  ".join(
                cell.ljust(width) for cell, width in zip(row, widths, strict=True)
            ).rstrip()
            + "\n"
            for row in rows
        )

    @staticmethod
    def profiles_text(profiles: Sequence[Profile]) -> str:
        """Return a table of profiles and what each kind becomes."""
        header = ["profile", *[kind.value for kind in Kind], "description"]
        rows = [
            [
                profile.name,
                *[profile.support[kind].value for kind in Kind],
                profile.summary,
            ]
            for profile in profiles
        ]
        widths = [
            max(len(row[i]) for row in [header, *rows]) for i in range(len(header))
        ]
        return "".join(
            "  ".join(
                cell.ljust(width) for cell, width in zip(row, widths, strict=True)
            ).rstrip()
            + "\n"
            for row in [header, *rows]
        )

    # Internals

    def _destination_text(self, plan: DestinationPlan) -> list[str]:
        """Return the lines describing one destination."""
        destination = plan.destination
        kind = "removed from configuration" if plan.retired else destination.profile
        lines = ["", f"{destination.name} ({kind}) -> {destination.path}"]
        lines.extend(
            f"  error: {error}" for error in self._collapse_errors(plan.errors)
        )
        lines.extend(self._changes_text(plan.changes))
        for skip in plan.skipped:
            if skip.lossy:
                lines.append(f"  skipped (lossy) {skip.item}: {skip.reason}")
            elif self._verbose:
                lines.append(f"  skipped {skip.item}: {skip.reason}")
        lines.extend(self._withheld_text(plan))
        if self._verbose:
            lines.extend(f"  note: {note}" for note in plan.notes)
        if not plan.errors and not plan.changes:
            lines.append("  up to date")
        return lines

    def _withheld_text(self, plan: DestinationPlan) -> list[str]:
        """Return a line per item with files left out; likely secrets always show."""
        lines: list[str] = []
        for entry in plan.withheld:
            sensitive = [file.path for file in entry.files if file.sensitive]
            others = [file.path for file in entry.files if not file.sensitive]
            if sensitive:
                names = ", ".join(sensitive)
                lines.append(f"  withheld (may hold secrets) {entry.item}: {names}")
            if others and self._verbose:
                lines.append(f"  withheld {entry.item}: {', '.join(others)}")
        return lines

    def _changes_text(self, changes: Sequence[Change]) -> list[str]:
        """Return a line per change, or per skill unless verbose."""
        groups: dict[str, list[Change]] = {}
        for change in changes:
            # Blocks and entries share one path, so each keeps its own line.
            whole_file = not (change.block or change.entry)
            skill = self._skill_directory(change.path) if whole_file else None
            key = skill or f"{change.path}\0{change.entry}"
            groups.setdefault(key, []).append(change)

        lines: list[str] = []
        for key, members in groups.items():
            if key.endswith("/"):
                lines.extend(self._skill_text(key, members))
            else:
                lines.extend(
                    f"  {self._action_label(change.action)} {change.path}"
                    f"{self._change_suffix(change)}"
                    for change in members
                )
        return lines

    @classmethod
    def _skill_text(cls, skill: str, changes: Sequence[Change]) -> list[str]:
        """Return one line for a skill's files, then any notes only some of them have.

        Mixed actions are counted like the closing summary counts them.
        """
        actions = Counter(change.action for change in changes)
        files = cls._file_count(len(changes))
        if len(actions) > 1:
            counts = ", ".join(
                f"{actions[action]} {action.value}"
                for action in Action
                if action in actions
            )
            files = f"{files}: {counts}"
        label = cls._action_label(cls._skill_action(actions.keys()))
        line = f"  {label} {skill} ({files})"

        notes = Counter(change.note for change in changes if change.note)
        if len(notes) == 1 and notes.total() == len(changes):
            return [f"{line}  ({changes[0].note})"]
        return [
            line,
            *(
                f"      {note} ({cls._file_count(count)})"
                for note, count in notes.items()
            ),
        ]

    @staticmethod
    def _skill_action(actions: Set[Action]) -> Action:
        """Return the action that describes a skill whose files have ``actions``."""
        if len(actions) == 1:
            return next(iter(actions))
        if Action.ADOPT in actions:  # Taking over unowned files must stand out.
            return Action.ADOPT
        if actions == {Action.DELETE, Action.FORGET}:
            return Action.DELETE
        if actions == {Action.TRACK, Action.FORGET}:  # Writes no files.
            return Action.TRACK
        return Action.UPDATE

    @staticmethod
    def _action_label(action: Action) -> str:
        """Return the symbol and action column for a change."""
        return f"{SYMBOLS[action]} {action.value:<6}"

    @staticmethod
    def _file_count(count: int) -> str:
        """Return ``count`` with the matching form of "file"."""
        return f"{count} file{'' if count == 1 else 's'}"

    @staticmethod
    def _change_suffix(change: Change) -> str:
        """Return the block marker and note shown after a change's path."""
        suffix = " [managed block]" if change.block else ""
        if change.entry:
            suffix = f" [{change.entry}]"
        return suffix + (f"  ({change.note})" if change.note else "")

    def _collapse_errors(self, errors: Sequence[str]) -> list[str]:
        """Merge per-file errors with the same message inside one skill."""
        merged: Counter[tuple[str, str]] = Counter()
        for error in errors:
            path, separator, message = error.partition(": ")
            merged[self._skill_directory(path) or path, separator + message] += 1
        return [
            f"{path} ({self._file_count(count)}){message}"
            if path.endswith("/")
            else f"{path}{message}"
            for (path, message), count in merged.items()
        ]

    def _skill_directory(self, path: str) -> str | None:
        """Return ``skills/<name>/`` for a file inside a skill, unless verbose."""
        parts = path.split("/")
        if self._verbose or parts[0] != "skills" or len(parts) < SKILL_FILE_DEPTH:
            return None
        return f"skills/{parts[1]}/"

    @staticmethod
    def _summary(
        plan: Plan, *, applied: bool, configuration: Sequence[ConfigChange] = ()
    ) -> str:
        """Return the closing summary line, counting configuration changes too."""
        counts = dict.fromkeys(Action, 0)
        for destination in plan.destinations:
            if destination.blocked:
                continue
            for change in destination.changes:
                counts[change.action] += 1
        parts = [f"{count} {action.value}" for action, count in counts.items() if count]
        skipped = sum(len(destination.skipped) for destination in plan.destinations)
        blocked = sum(1 for destination in plan.destinations if destination.blocked)
        if skipped:
            parts.append(f"{skipped} skipped")
        accepted = sum(len(destination.notes) for destination in plan.destinations)
        if accepted:
            parts.append(
                f"{accepted} note(s) on accepted losses or names; -v lists them"
            )
        if blocked:
            parts.append(f"{blocked} destination(s) blocked")
        if configuration:
            parts.append(f"{len(configuration)} configuration change(s)")
        summary = ", ".join(parts) if parts else "no changes"
        if applied or not (plan.has_changes or configuration):
            return f"Summary: {summary}."
        return f"Summary: {summary}. Run `skillsinc sync` to apply."

    @staticmethod
    def _destination_json(
        plan: DestinationPlan, result: DestinationResult | None
    ) -> dict[str, object]:
        """Return one destination as a JSON-ready mapping."""
        destination = plan.destination
        return {
            "name": destination.name,
            "profile": destination.profile or None,
            "path": str(destination.path),
            "retired": plan.retired,
            "blocked": plan.blocked,
            "errors": list(plan.errors)
            + (
                [result.error]
                if result is not None and result.error is not None
                else []
            ),
            "changes": [
                {
                    "action": change.action.value,
                    "path": change.path,
                    "block": change.block,
                    "entry": change.entry or None,
                    "note": change.note,
                }
                for change in plan.changes
            ],
            "skipped": [
                {"item": skip.item, "reason": skip.reason, "lossy": skip.lossy}
                for skip in plan.skipped
            ],
            "withheld": [
                {"item": entry.item, "path": file.path, "sensitive": file.sensitive}
                for entry in plan.withheld
                for file in entry.files
            ],
            "notes": list(plan.notes),
            "applied": result.applied if result else 0,
        }
