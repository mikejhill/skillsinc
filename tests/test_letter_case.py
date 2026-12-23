"""A source path renamed only in letter case, on file systems of both kinds."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path, PureWindowsPath

import pytest
from tests.conftest import Sandbox

from skillsinc.applier import Applier
from skillsinc.diff import DestinationDiff
from skillsinc.manifest import Manifest, ManifestStore
from skillsinc.models import Digest, FileOutput
from skillsinc.paths import DiskSpelling
from skillsinc.plan import Action, Change

OLD, NEW = "Notes.md", "notes.md"


def ignores_case(folder: Path) -> bool:
    """Return True if ``folder`` is on a file system that ignores letter case."""
    probe = folder / "Probe"
    probe.touch()
    try:
        return (folder / "probe").exists()
    finally:
        probe.unlink()


def fold(monkeypatch: pytest.MonkeyPatch, spelled: Path, *others: Path) -> None:
    """Make ``others`` open ``spelled`` too, unlisted, as Windows and macOS do."""
    if others[0].exists():
        return
    for other in others:
        os.link(spelled, other)
    entries = Path.iterdir

    def listed(folder: Path) -> Iterator[Path]:
        return (entry for entry in entries(folder) if entry not in others)

    monkeypatch.setattr(Path, "iterdir", listed)


def link(path: Path, target: Path) -> None:
    """Create a symbolic link, or skip where that needs a permission."""
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("needs permission to create links")


class TestRespelledFile:
    """Both spellings are settled in one change."""

    @staticmethod
    def compare(
        root: Path,
        *,
        content: bytes = b"new",
        protect: frozenset[str] = frozenset(),
        owned: dict[str, str] | None = None,
    ) -> tuple[tuple[Change, ...], tuple[str, ...]]:
        """Compare a desired ``notes.md`` with an owned ``Notes.md``."""
        manifest = Manifest("target", str(root), owned or {OLD: Digest.of(b"old")})
        return DestinationDiff(
            root, manifest, adopt=False, protect_edits=protect
        ).compare({NEW: FileOutput(NEW, content)}, {})

    @pytest.mark.parametrize(
        ("found", "note"),
        [
            (b"old", "renames Notes.md"),
            (b"new", "renames Notes.md"),
            (b"edited", "renames Notes.md and overwrites local edits"),
        ],
    )
    def test_is_renamed_without_adoption(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        found: bytes,
        note: str,
    ) -> None:
        """The old spelling is released by the change that writes the new one."""
        (tmp_path / OLD).write_bytes(found)
        fold(monkeypatch, tmp_path / OLD, tmp_path / NEW)

        changes, errors = self.compare(tmp_path)

        assert errors == (), f"Expected no conflict, got {errors!r}"
        assert [
            (item.action, item.path, item.respells, item.note) for item in changes
        ] == [(Action.UPDATE, NEW, (OLD,), note)], f"Got {changes!r}"

    def test_already_renamed_file_is_only_tracked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Nothing is written when the disk has the new spelling and content."""
        (tmp_path / NEW).write_bytes(b"old")
        (tmp_path / NEW).chmod(0o644)
        fold(monkeypatch, tmp_path / NEW, tmp_path / OLD)

        changes, _ = self.compare(tmp_path, content=b"old")

        assert [(item.action, item.respells) for item in changes] == [
            (Action.TRACK, (OLD,))
        ], f"Got {changes!r}"

    def test_both_spellings_owned_keeps_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """State left by an earlier ``--adopt`` does not delete the file."""
        (tmp_path / NEW).write_bytes(b"new")
        (tmp_path / NEW).chmod(0o644)
        fold(monkeypatch, tmp_path / NEW, tmp_path / OLD)
        digest = Digest.of(b"new")

        changes, _ = self.compare(tmp_path, owned={OLD: digest, NEW: digest})

        assert [item.action for item in changes] == [Action.TRACK], f"Got {changes!r}"

    @pytest.mark.parametrize("protected", [OLD, NEW, "NOTES.md"])
    def test_edit_a_disabled_item_wrote_is_kept(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protected: str
    ) -> None:
        """Protection covers the edit under either spelling."""
        (tmp_path / OLD).write_bytes(b"edited")
        fold(monkeypatch, tmp_path / OLD, tmp_path / NEW, tmp_path / "NOTES.md")

        changes, errors = self.compare(tmp_path, protect=frozenset({protected}))

        assert len(errors) == 1, f"Expected one refusal, got {errors!r}"
        assert "while disabling resources" in errors[0], f"Got {errors!r}"
        assert not any(change.writes for change in changes), f"Got {changes!r}"

    def test_missing_file_is_created_under_the_new_name(self, tmp_path: Path) -> None:
        """A copy the user deleted leaves nothing of the old name to release."""
        changes, errors = self.compare(tmp_path)

        assert errors == (), f"Expected no conflict, got {errors!r}"
        assert [(item.action, item.respells) for item in changes] == [
            (Action.CREATE, (OLD,))
        ], f"Got {changes!r}"

    def test_unmanaged_hard_link_is_not_taken_over(self, tmp_path: Path) -> None:
        """Two listed names are two files, even when they share their content."""
        if ignores_case(tmp_path):
            pytest.skip("needs a file system that tells the two names apart")
        (tmp_path / OLD).write_bytes(b"old")
        os.link(tmp_path / OLD, tmp_path / NEW)

        _, errors = self.compare(tmp_path)

        assert len(errors) == 1, f"Expected one conflict, got {errors!r}"
        assert "not managed by SkillSinc" in errors[0], f"Got {errors!r}"

    def test_separate_names_are_a_new_file_and_a_removed_one(
        self, tmp_path: Path
    ) -> None:
        """Where letter case matters, nothing special happens."""
        if ignores_case(tmp_path):
            pytest.skip("needs a file system that tells the two names apart")
        (tmp_path / OLD).write_bytes(b"old")

        changes, _ = self.compare(tmp_path)

        assert [(item.action, item.path) for item in changes] == [
            (Action.CREATE, NEW),
            (Action.DELETE, OLD),
        ], f"Got {changes!r}"

    def test_hard_link_below_a_renamed_folder_is_not_taken_over(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each folder is compared by itself, as Windows can set case per folder."""
        if ignores_case(tmp_path):
            pytest.skip("needs a file system that tells the two names apart")
        folder = tmp_path / "Sub"
        folder.mkdir()
        (folder / OLD).write_bytes(b"old")
        os.link(folder / OLD, folder / NEW)
        link(tmp_path / "sub", folder)
        lstat, entries = Path.lstat, Path.iterdir
        monkeypatch.setattr(
            Path,
            "lstat",
            lambda path: lstat(folder if path == tmp_path / "sub" else path),
        )
        monkeypatch.setattr(
            Path,
            "iterdir",
            lambda path: (item for item in entries(path) if item.name != "sub"),
        )

        same = tuple(
            DiskSpelling().path(tmp_path, path) for path in (f"sub/{NEW}", f"Sub/{OLD}")
        )

        assert same == (f"Sub/{NEW}", f"Sub/{OLD}"), f"Got {same}"

    def test_name_no_listing_shows_is_not_taken_over(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Two files whose folder opens under a short name stay two files."""
        if ignores_case(tmp_path):
            pytest.skip("needs a file system that tells the two names apart")
        (tmp_path / OLD).write_bytes(b"old")
        (tmp_path / NEW).write_bytes(b"mine")
        monkeypatch.setattr(DiskSpelling, "path", lambda *_: None)

        _, errors = self.compare(tmp_path)

        assert len(errors) == 1, f"Expected one conflict, got {errors!r}"
        assert "not managed by SkillSinc" in errors[0], f"Got {errors!r}"

    def test_protection_minds_letter_case_where_the_disk_does(
        self, tmp_path: Path
    ) -> None:
        """A disabled item's other file does not block this one."""
        if ignores_case(tmp_path):
            pytest.skip("needs a file system that tells the two names apart")
        (tmp_path / NEW).write_bytes(b"edited")

        changes, errors = self.compare(
            tmp_path, protect=frozenset({OLD}), owned={NEW: Digest.of(b"old")}
        )

        assert errors == (), f"Expected no refusal, got {errors!r}"
        assert [item.action for item in changes] == [Action.UPDATE], f"Got {changes!r}"

    def test_ordinary_edit_needs_no_folder_listing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A folder that may be opened but not listed syncs as before."""
        (tmp_path / NEW).write_bytes(b"edited")

        def denied(folder: Path) -> Iterator[Path]:
            raise PermissionError(folder)

        monkeypatch.setattr(Path, "iterdir", denied)

        changes, errors = self.compare(
            tmp_path, protect=frozenset({"other"}), owned={NEW: Digest.of(b"old")}
        )

        assert errors == (), f"Expected no refusal, got {errors!r}"
        assert [item.action for item in changes] == [Action.UPDATE], f"Got {changes!r}"

    def test_sibling_folders_are_listed_separately(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Windows paths compare equal in any letter case; folders may differ."""
        listing = {"A": "one", "a": "two"}
        monkeypatch.setattr(
            PureWindowsPath,
            "iterdir",
            lambda folder: iter([folder / listing[folder.name]]),
            raising=False,
        )
        disk = DiskSpelling()

        found = [
            disk._names(PureWindowsPath(name))  # ty: ignore[invalid-argument-type]
            for name in listing
        ]

        assert found == [{"one": ["one"]}, {"two": ["two"]}], f"Got {found}"

    def test_folder_is_listed_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A renamed folder with many files must not take quadratic time."""
        for number in range(20):
            (tmp_path / f"{number}.txt").touch()
        entries, listed = Path.iterdir, []

        def count(folder: Path) -> Iterator[Path]:
            listed.append(folder)
            return entries(folder)

        monkeypatch.setattr(Path, "iterdir", count)
        disk = DiskSpelling()

        for number in range(20):
            disk.path(tmp_path, f"{number}.TXT")

        assert listed == [tmp_path], f"Expected one listing, got {len(listed)}"

    def test_link_in_place_of_the_old_copy_blocks(self, tmp_path: Path) -> None:
        """A link is never written through or silently released."""
        link(tmp_path / OLD, tmp_path / "nowhere")

        _, errors = self.compare(tmp_path)

        assert errors, "Expected the link refused"
        assert "through a link or junction" in errors[0], f"Got {errors!r}"

    @pytest.mark.parametrize("path", ["absent/a", "file/a", "absent"])
    def test_missing_path_has_no_spelling(self, tmp_path: Path, path: str) -> None:
        """Neither a missing root nor a file used as a folder is an error."""
        (tmp_path / "file").touch()
        root = tmp_path if path != "absent" else tmp_path / "gone"

        assert DiskSpelling().path(root, path) is None, f"Expected {path} to be absent"


class TestRespelledJourney:
    """A sync after such a rename settles in one run."""

    @staticmethod
    def start(sandbox: Sandbox) -> tuple[Path, Path]:
        """Sync ``files/pack/Sub/Guide.txt`` and return its source and copy."""
        source = sandbox.library / "files/pack/Sub/Guide.txt"
        source.parent.mkdir(parents=True)
        source.write_text("text")
        sandbox.configure("files")
        assert sandbox.run("sync")[0] == 0, "Expected the first sync to work"
        return source, sandbox.root / "pack/Sub/Guide.txt"

    @staticmethod
    def owned(sandbox: Sandbox) -> list[str]:
        """Return the paths the saved state records."""
        store = ManifestStore(sandbox.environment.state_directory)
        return list(store.load("target", sandbox.root).files)

    def test_file_is_renamed_and_the_next_plan_is_clean(
        self, sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The copy survives without ``--adopt``."""
        source, copy = self.start(sandbox)
        source.rename(source.with_name("guide.txt"))
        renamed = copy.with_name("guide.txt")
        fold(monkeypatch, copy, renamed)

        status, output = sandbox.run("sync")

        assert status == 0, f"Expected a rename, got {output}"
        assert renamed.read_text() == "text", output
        assert self.owned(sandbox) == ["pack/Sub/guide.txt"], output
        plan = json.loads(sandbox.run("plan", "--json")[1])
        assert plan["destinations"][0]["changes"] == [], f"Got {plan}"

    def test_disk_takes_the_new_spelling_of_folders_too(self, sandbox: Sandbox) -> None:
        """The real thing, where the system running the tests ignores case."""
        if not ignores_case(sandbox.environment.home):
            pytest.skip("needs a file system that ignores letter case")
        source, copy = self.start(sandbox)
        source.rename(source.with_name("guide.txt"))
        source.parent.rename(source.parent.with_name("sub"))

        status, output = sandbox.run("sync")

        assert status == 0, f"Expected a rename, got {output}"
        folder = copy.parent.parent
        assert os.listdir(folder) == ["sub"], output  # noqa: PTH208 - exact names
        assert os.listdir(folder / "sub") == ["guide.txt"], output  # noqa: PTH208
        plan = json.loads(sandbox.run("plan", "--json")[1])
        assert plan["destinations"][0]["changes"] == [], f"Got {plan}"

    def test_folder_the_source_did_not_rename_keeps_its_spelling(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The user may have named that folder."""
        (tmp_path / "Pack").mkdir()
        (tmp_path / "Pack/Guide.txt").touch()
        renamed: list[str] = []
        monkeypatch.setattr(
            "skillsinc.applier.DiskSpelling.name", lambda *names: names[-1].capitalize()
        )
        monkeypatch.setattr(
            Path, "rename", lambda _, target: renamed.append(target.name)
        )

        Applier._respell(tmp_path, "pack/guide.txt", ("pack/Guide.txt",))

        assert renamed == ["guide.txt"], f"Got {renamed}"

    def test_name_in_use_does_not_fail_the_sync(
        self,
        sandbox: Sandbox,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """An open folder keeps its spelling, which still opens it."""
        source, copy = self.start(sandbox)
        source.rename(source.with_name("guide.txt"))
        fold(monkeypatch, copy, copy.with_name("guide.txt"))

        def busy(path: Path, _target: Path) -> Path:
            raise PermissionError(path)

        monkeypatch.setattr(Path, "rename", busy)

        status, output = sandbox.run("sync")

        assert status == 0, f"Expected the sync to go on, got {output}"
        assert "letter case not changed" in capsys.readouterr().err, output
        assert self.owned(sandbox) == ["pack/Sub/guide.txt"], output

    def test_deleted_copy_is_restored_once(self, sandbox: Sandbox) -> None:
        """The folder may be gone as well."""
        source, copy = self.start(sandbox)
        source.rename(source.with_name("guide.txt"))
        copy.unlink()
        copy.parent.rmdir()

        status, output = sandbox.run("sync")

        assert status == 0, f"Expected the copy restored, got {output}"
        assert self.owned(sandbox) == ["pack/Sub/guide.txt"], output

    def test_interrupted_rename_is_repeated(
        self, sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A run stopped before it recorded the rename owns the old name only."""
        source, copy = self.start(sandbox)
        source.rename(source.with_name("guide.txt"))
        fold(monkeypatch, copy, copy.with_name("guide.txt"))
        write = Applier._write

        def stop(target: Path, change: Change) -> None:
            write(target, change)
            if not copy.samefile(target):
                # Replacing one imitated name must replace the other
                copy.unlink()
                os.link(target, copy)
            raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(Applier, "_write", staticmethod(stop))
            assert sandbox.run("sync")[0] != 0, "Expected the run interrupted"
        assert self.owned(sandbox) == ["pack/Sub/Guide.txt"], "Expected no half record"

        status, output = sandbox.run("sync")

        assert status == 0, f"Expected the rename finished, got {output}"
        assert copy.with_name("guide.txt").read_text() == "text", output
        assert self.owned(sandbox) == ["pack/Sub/guide.txt"], output
