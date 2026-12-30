"""Color in what ml prints, for a person at a terminal only.

A pipe, a file, a CI log and NO_COLOR=1 stay plain, so nothing that reads ml's
output ever meets a color code. Pad text before painting it: the codes take no
room on screen, but they count in len().

Imports nothing heavy.
"""

from __future__ import annotations

import os
import sys

from .oscompat import WINDOWS

# Violet reads on a dark and on a light background. Quiet and strong change the
# terminal's own text color, so they suit any theme.
CODES = {"metric": "1;38;5;99", "quiet": "2", "strong": "1"}


def colored(stream=None) -> bool:
    stream = sys.stdout if stream is None else stream
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    if WINDOWS and not (os.environ.get("WT_SESSION") or os.environ.get("TERM_PROGRAM")):
        return False  # an old console prints the codes as text
    try:
        return stream.isatty()
    except (AttributeError, OSError, ValueError):
        return False


def paint(text: str, kind: str, stream=None) -> str:
    return f"\033[{CODES[kind]}m{text}\033[0m" if text and colored(stream) else text
