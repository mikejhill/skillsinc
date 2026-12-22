"""Rename files and directories that another program may briefly hold open."""

from __future__ import annotations

import logging
from pathlib import Path
from time import sleep
from typing import Final

logger = logging.getLogger(__name__)

# Windows: access denied, sharing violation, lock violation. A directory cannot
# be renamed while any file inside it is open, and reports access denied.
HELD_OPEN: Final = frozenset({5, 32, 33})
# Seconds between attempts, about ten in all: security scanners and indexers
# open files as soon as they are written and usually let go within a second
RETRY_DELAYS: Final = (0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 3.0)


def replace_when_free(source: Path, target: Path) -> None:
    """Rename ``source`` to ``target``, waiting out programs that hold it open.

    Only Windows refuses such a rename, so elsewhere every error is final.

    Raises:
        OSError: If the rename fails for another reason or is still refused
            after the last attempt.
    """
    for delay in RETRY_DELAYS:
        try:
            source.replace(target)
        except PermissionError as err:
            if getattr(err, "winerror", None) not in HELD_OPEN:
                raise
            logger.debug("%s; trying again in %g seconds", err, delay)
            sleep(delay)
        else:
            return
    source.replace(target)
