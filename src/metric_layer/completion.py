"""`ml completion zsh`: suggestions that open under a line while it is typed.

    source <(ml completion zsh)      # the line for ~/.zshrc

prints completion.zsh, which asks `ml completion --words WORD ...` what can come
after those words, once for each new word. That prints one suggestion to a line,
`name<TAB>what it is`, from ml's own commands and flags and from the last build's
catalog.json. It never opens the warehouse, and a problem means no suggestions
instead of a message in the middle of somebody's typing.

Imports nothing heavy: it runs while a person types.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Iterable

SCRIPT = Path(__file__).with_suffix(".zsh")
UNFINISHED = ("dashboards", "check", "preview", "generate")  # they only say that they aren't built yet
FILES = "/"  # a line by itself: the shell's own file names go here
Rows = Iterable["tuple[str, str]"]

HOW = """
  To see ml's commands, metrics and dates while you type, add this line to ~/.zshrc:

    source <(ml completion zsh)

  Then open a new terminal. Run the line on its own to try it in this one.
"""


def run(args) -> None:
    """`ml completion zsh`: the script for a shell to read, or how to turn it on when
    a person runs it to look."""
    print(HOW if sys.stdout.isatty() else SCRIPT.read_text(encoding="utf-8"))


def words(typed: list[str]) -> int:
    """`ml completion --words WORD ...`: what can follow the words typed after ml."""
    try:
        for name, text in suggestions(typed):
            print(f"{name}\t{' '.join(str(text or '').split())}")
    except Exception:  # noqa: BLE001  (no project here, an unreadable file: nothing to suggest)
        return 1
    return 0


def suggestions(typed: list[str]) -> Rows:
    from .cli import parser

    command, rest = parser(), list(typed)
    while (sub := _subcommands(command)) is not None:
        if not rest:
            return [(a.dest, a.help) for a in sub._choices_actions if a.dest not in UNFINISHED]
        command = sub.choices.get(rest.pop(0))
        if command is None:
            return []
    flags = {name: a for a in command._actions for name in a.option_strings}
    at = max((i for i, word in enumerate(rest) if word in flags), default=None)
    if at is not None:
        flag, given = flags[rest[at]], len(rest) - at - 1
        if flag.nargs is None and not given:
            return _values(typed[0], flag, rest, flags)
        if flag.nargs == "+":  # more values, or on to the next flag
            return [*(_flags(command, rest) if given else []), *_values(typed[0], flag, rest, flags)]
    more = []
    for action in command._actions:
        if not action.option_strings and at is None and (action.nargs in ("*", "+") or not rest):
            more = list(_values(typed[0], action, rest, flags))
    return [*_flags(command, rest), *more] if rest else [*more, *_flags(command, rest)]


def _subcommands(command: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    return next((a for a in command._actions if isinstance(a, argparse._SubParsersAction)), None)


def _flags(command: argparse.ArgumentParser, rest: list[str]) -> list[tuple[str, str]]:
    """The flags still to give, in --help's order."""
    used = {a.dest for a in command._actions if set(a.option_strings) & set(rest)}
    for group in command._mutually_exclusive_groups:  # --dates or --last, never both
        if used & {a.dest for a in group._group_actions}:
            used |= {a.dest for a in group._group_actions}
    again = (argparse._AppendAction, argparse._ExtendAction)
    return [(a.option_strings[-1], a.help) for a in command._actions
            if a.option_strings and a.dest != "help" and (a.dest not in used or type(a) in again)]


def _values(command: str, action: argparse.Action, rest: list[str], flags: dict) -> Rows:
    """What an argument takes, where ml knows it."""
    if action.choices:
        return [(str(choice), "") for choice in action.choices]
    if action.metavar in ("PATH", "DIR"):
        return [(FILES, "")]
    if action.dest == "dates":
        return _dates()
    if action.dest == "grain":
        from .ranges import FISCAL, GRAINS, SUBDAY

        return [(grain, "") for grain in GRAINS if grain not in SUBDAY + FISCAL]
    if action.dest == "target":
        from .project import find_project
        from .targets import target_names

        return [(name, "") for name in target_names(find_project(), os.environ)]
    if command == "run" and action.dest == "job":
        from .jobs import load_jobs
        from .project import find_project

        return [(name, job.title if job.title != name else "") for name, job in load_jobs(find_project()).jobs.items()]
    if command == "query":
        return _query_values(action.dest, rest, flags)
    return []


def _dates() -> Rows:
    """The page's quick list of date ranges, each with the days it means today."""
    from . import ranges
    from .project import find_project

    today = find_project().today()
    for name in ranges.presets_default():
        found = ranges.resolve(ranges.parse(name), today)
        yield name, ranges.span(found.start, found.end, today) if found.start and found.end else "every day there is"


def _query_values(dest: str, rest: list[str], flags: dict) -> Rows:
    from .project import find_project

    file = find_project().target(_after("--target", rest)).folder / "catalog.json"  # catalog.path, without its imports
    metrics = {m["name"]: m for m in json.loads(file.read_text(encoding="utf-8"))["metrics"] if not m.get("hidden")}
    ends = next((i for i, word in enumerate(rest) if word in flags), len(rest))
    picked = [word for word in rest[:ends] if word in metrics]
    if dest == "metrics":
        first = sorted(metrics.values(), key=lambda m: not m.get("metaFeatured"))
        return [(m["name"], m.get("label")) for m in first if m["name"] not in picked]
    each = [{d["name"]: d.get("label") for d in metrics[name].get("dimensions") or []} for name in picked]
    shared = {name: label for name, label in (each[0] if each else {}).items() if all(name in one for one in each)}
    if dest == "by":
        return [(name, label) for name, label in shared.items() if name not in rest]
    if dest == "filter":
        return [(f"{name}=", label) for name, label in shared.items()]
    if dest == "order":
        columns = [*picked, *(name for name in shared if name in rest)]
        return [row for name in columns for row in ((f"-{name}", "highest first"), (name, "lowest first"))]
    return []


def _after(flag: str, rest: list[str]) -> str | None:
    return next((value for name, value in zip(rest, rest[1:]) if name == flag), None)
