"""Printing what a run also writes to its log file (``--echo``)."""

from __future__ import annotations

import contextlib
import io
from typing import TextIO, override


class Echo:
    """A best-effort copy of text to a standard stream.

    The log file is the record; the copy is for whoever started the run. A
    missing, closed, or broken stream therefore ends the copy, never the run.
    """

    def __init__(self, stream: TextIO | None) -> None:
        # pythonw.exe sets the standard streams to None unless redirected
        self._stream = stream
        if isinstance(stream, io.TextIOWrapper):
            # Redirected output defaults to the ANSI code page on Windows
            with contextlib.suppress(OSError, ValueError):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")

    def write(self, text: str) -> None:
        """Print ``text`` now, so the two streams stay in order."""
        if self._stream is None:
            return
        try:
            self._stream.write(text)
            self._stream.flush()
        except (OSError, ValueError):
            # Python flushes the standard streams at exit and turns a failure
            # into exit code 120; closing drops the text that cannot be sent
            with contextlib.suppress(OSError, ValueError):
                self._stream.close()
            self._stream = None


class EchoedLog(io.TextIOBase):
    """A writer that sends text to a log file and an :class:`Echo`."""

    def __init__(self, log: TextIO, echo: Echo) -> None:
        super().__init__()
        self._log = log
        self._echo = echo

    @override
    def write(self, text: str, /) -> int:
        """Write ``text`` to the log, then print it."""
        written = self._log.write(text)
        self._echo.write(text)
        return written
