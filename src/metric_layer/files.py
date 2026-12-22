"""Reading a project's YAML files, and the errors ml prints.

Every file ml parses (ml.yml, jobs.yml, predictions.yml, dashboards, formats.yml)
goes through `load_yaml`, so each one:

- keeps the line of every mapping and of each of its keys, so an error can point
  at the right line (`__line__` and `__lines__` in every mapping);
- refuses YAML anchors and aliases (& and *). A few hundred bytes of aliases
  expand to hundreds of megabytes when a server walks or serializes the result;
  the security review turned a 374-byte dashboard into 52 MB of JSON;
- refuses explicit tags other than plain values (no !!binary, !!set or
  !!timestamp, which JSON can't carry), keys starting with `__` (ml's own
  bookkeeping), and nesting deeper than a person would write.

This module imports nothing heavy, so every other module can use it.
"""

from __future__ import annotations

import difflib
import re
from typing import Callable, Sequence

import yaml

from . import __version__

ALIASES_REFUSED = "YAML anchors and aliases (& and *) aren't allowed. Write the value out."
# A DuckDB file name a bundle can carry: DuckDB names the database after it, and
# compiled SQL refers to that name (project.py checks ml.yml with it, bundle.py bundles).
WAREHOUSE_FILE = re.compile(r"^[A-Za-z0-9_.-]+\.duckdb\Z")
# What str.splitlines() splits on, and the other characters no file name or value
# ml writes may hold.
LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
_NOT_IN_NAMES = (frozenset(chr(code) for code in (*range(32), *range(0x7F, 0xA0)))  # C0 and C1 controls
                 | frozenset("\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")  # bidi
                 | {"/", "\\"} | LINE_BREAKS)
MAX_FILE_NAME = 200
NAME_RULE = ("a file name can't hold a slash, a backslash, a line break or another control character, "
             "or be longer than 200 characters. Rename it.")
# Dashboards, queries/*.sql and formats.yml: about MAX_YAML's 100,000 characters at
# 4 bytes each. The build refuses a larger file, so no bundle carries one, and
# bundle readers refuse one before parsing it.
MAX_TEXT_FILE = 400_000


def safe_segment(name: object) -> bool:
    """A file name bundles carry and every server shows as it is: one path segment
    (spaces and accents are fine), with no slash, control character or line break,
    not . or .., at most 200 characters. The build, ml bundle and bundle readers use
    this one rule, so a bundle ml makes is one ml reads."""
    return (isinstance(name, str) and 0 < len(name) <= MAX_FILE_NAME and name not in (".", "..")
            and not any(ch in _NOT_IN_NAMES for ch in name))
PLAIN_TAGS = {f"tag:yaml.org,2002:{name}" for name in ("str", "int", "float", "bool", "null", "seq", "map")}
MAX_DEPTH = 50


class ProjectError(Exception):
    """A problem the user can fix: printed as is, without a traceback, exit code 1."""

    exit_code = 1


class UsageError(ProjectError):
    """A bad command line: exit code 2.

    `ml run` also raises it for an unknown job, an invalid jobs.yml or job file, or
    a --from-step out of range, so the cloud's runner can tell "this commit can't
    run this job" from "a step failed" (rule 8 of the contract's 2.0)."""

    exit_code = 2


class FileError(ProjectError):
    """A problem inside a project file, printed with the file and the line:

        jobs.yml, line 7
        Unknown setting shedule. Did you mean schedule?
    """

    def __init__(self, file: str, line: int, message: str):
        file = _part_name(file)
        super().__init__(f"{file}, line {line}\n{message}")
        self.file, self.line, self.message = file, line, message


def _part_name(file: str) -> str:
    """A file inside a part from another repository, named by that repository
    (D21.5: acme/analytics-dbt:dbt/models/fct_orders.sql, never its folder under
    data/parts/); any other file as it is."""
    if "parts" not in str(file):  # most files: no import
        return file
    from . import parts

    name = getattr(parts, "display_name", None)  # PP-parts'; F0-seams-11's stub has none
    return name(file) if name else file


class Refused(yaml.YAMLError):
    """Raised by LineLoader for what ml's files don't allow; load_yaml names the file."""

    def __init__(self, line: int, message: str):
        super().__init__(message)
        self.line, self.message = line, message


AliasRefused = Refused  # its first name


class LineLoader(yaml.SafeLoader):
    """A safe loader that keeps line numbers and refuses anchors, aliases, explicit
    tags other than plain values, and deep nesting.

    Each mapping gets `__line__` (the line it starts on) and `__lines__` (the line
    of each of its keys). Callers skip keys that start with `__`."""

    def compose_node(self, parent, index):
        event = self.peek_event()
        line = event.start_mark.line + 1
        if isinstance(event, yaml.events.AliasEvent) or getattr(event, "anchor", None):
            raise Refused(line, ALIASES_REFUSED)
        tag = getattr(event, "tag", None)
        if tag and tag not in ("!", *PLAIN_TAGS):
            raise Refused(line, f"YAML tags like {tag.replace('tag:yaml.org,2002:', '!!')} aren't allowed. Write a plain value.")
        self._depth = getattr(self, "_depth", 0) + 1
        try:
            if self._depth > MAX_DEPTH:
                raise Refused(line, f"This file nests more than {MAX_DEPTH} levels deep.")
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1

    def construct_object(self, node, deep=False):
        # The line of the value being built: PyYAML's errors for a value it can't
        # build (the date 2026-02-30, !!int "") don't say where it is.
        self.value_line = node.start_mark.line + 1
        return super().construct_object(node, deep)


def _mapping_with_lines(loader: LineLoader, node: yaml.MappingNode) -> dict:
    for key, _ in node.value:
        if key.tag == "tag:yaml.org,2002:merge" or key.value == "<<":
            raise Refused(key.start_mark.line + 1, "YAML merge keys (<<) aren't allowed. Write the settings out.")
        if isinstance(key.value, str) and key.value.startswith("__"):
            raise Refused(key.start_mark.line + 1, f"Settings can't start with __, like {key.value}.")
    mapping = loader.construct_mapping(node, deep=True)
    mapping["__line__"] = node.start_mark.line + 1
    mapping["__lines__"] = {key.value: key.start_mark.line + 1 for key, _ in node.value}
    return mapping


LineLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping_with_lines)


def load_yaml(text: str, file: str) -> object:
    """Parses one file's text. `file` is what errors call it, such as ml.yml or
    dashboards/growth.yml, so text kept in a database still gets line numbers."""
    loader = LineLoader(text)
    try:
        return loader.get_single_data()
    except Refused as error:
        raise FileError(file, error.line, error.message) from None
    except RecursionError:
        raise FileError(file, 1, f"This file nests more than {MAX_DEPTH} levels deep.") from None
    except (ValueError, TypeError, AttributeError, LookupError) as error:
        if isinstance(error, ValueError) and "integer string conversion" in str(error):  # Python's limit on digits
            long = re.search(r"\d{4000,}", text)
            raise FileError(file, text[: long.start()].count("\n") + 1 if long else 1, "This number is too long.") from None
        # a value PyYAML can't build (the date 2026-02-30, !!int "", !!timestamp hello,
        # !!bool maybe), at the line of that value, in the words the dashboard API uses
        lines = str(error).strip().splitlines()
        why = lines[0] if lines else type(error).__name__
        why = why if len(why) <= 120 else why[:119] + "…"
        raise FileError(file, getattr(loader, "value_line", 1), f"A value in this file can't be read ({why}).") from None
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None) or getattr(error, "context_mark", None)
        line = getattr(mark, "line", 0) + 1
        raise FileError(file, line, "This isn't valid YAML.") from error
    finally:
        loader.dispose()


def lines_of(mapping: object) -> dict:
    """The key lines of a mapping load_yaml made, or {} for anything else."""
    return mapping.get("__lines__", {}) if isinstance(mapping, dict) else {}


def line_of(mapping: object, key: str | None = None, default: int = 1) -> int:
    """The line of `key` in a mapping load_yaml made, else the mapping's own line."""
    if not isinstance(mapping, dict):
        return default
    if key is not None and key in mapping.get("__lines__", {}):
        return mapping["__lines__"][key]
    return mapping.get("__line__", default)


def items(mapping: dict) -> list[tuple[object, object]]:
    """The mapping's own keys and values, without the line bookkeeping."""
    return [(k, v) for k, v in mapping.items() if not (isinstance(k, str) and k.startswith("__"))]


def plain(value: object) -> object:
    """A loaded value without the line bookkeeping, for storing or printing."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in items(value)}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def suggestion(name: str, known: Sequence[str]) -> str:
    """' Did you mean X?' for the closest known name, or ''."""
    close = difflib.get_close_matches(str(name), [str(k) for k in known], n=1)
    return f" Did you mean {close[0]}?" if close else ""


def newer_ml_note() -> str:
    """Added to every unknown-setting error, so a file written for a newer ml
    explains itself."""
    return f"(If this is a new setting, it may need a newer ml; you have {__version__}.)"


def unknown_setting(key: object, allowed: Sequence[str]) -> str:
    return f"Unknown setting {key}.{suggestion(str(key), list(allowed))}\n{newer_ml_note()}"


def check_keys(mapping: dict, allowed: Sequence[str], fail: Callable[[str, str], None]) -> None:
    """Calls fail(key, message) for the first key that isn't allowed."""
    for key, _ in items(mapping):
        if key not in allowed:
            fail(key, unknown_setting(key, allowed))
