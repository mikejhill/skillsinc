"""The best-effort copy of a logged run to the standard streams."""

from __future__ import annotations

import io
from typing import override

from skillsinc.echo import Echo, EchoedLog


class _Broken(io.StringIO):
    """A stream whose reader has gone away."""

    @override
    def flush(self) -> None:
        """Fail as a broken pipe does."""
        raise BrokenPipeError


class TestEcho:
    """The copy is UTF-8 and never fails the run."""

    def test_writes_utf8_at_once(self) -> None:
        """A cp1252 stream is switched to UTF-8 and flushed per write."""
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252", newline="\n")

        Echo(stream).write("café → 日本\n")

        assert raw.getvalue().decode("utf-8") == "café → 日本\n"

    def test_missing_stream_is_ignored(self) -> None:
        """Without a stream only the log receives text."""
        log = io.StringIO()

        EchoedLog(log, Echo(None)).write("report\n")

        assert log.getvalue() == "report\n"

    def test_broken_stream_is_closed_and_ignored(self) -> None:
        """After a failed write the copy ends and the log continues."""
        log, stream = io.StringIO(), _Broken()
        echoed = EchoedLog(log, Echo(stream))

        echoed.writelines(["one\n", "two\n"])

        assert log.getvalue() == "one\ntwo\n"
        assert stream.closed, "Expected the broken stream closed"

    def test_closed_stream_is_ignored(self) -> None:
        """A stream closed before the run is treated as missing."""
        stream = io.TextIOWrapper(io.BytesIO())
        stream.close()
        log = io.StringIO()

        EchoedLog(log, Echo(stream)).write("report\n")

        assert log.getvalue() == "report\n"
