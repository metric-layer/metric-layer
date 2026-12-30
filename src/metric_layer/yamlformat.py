"""`ml format`: one style for every YAML file ml reads, comments kept (contract
Part 12, NEW-21).

The rules (NEW-21.3): mappings indented 2 spaces and lists 4 with the dash at 2;
the keys of each kind in KEY_ORDERS' order (yamlio.KEY_ORDERS; keys a kind doesn't
list stay after the listed ones, in their order; flow mappings and lists keep
theirs); in dbt's semantic YAML only, enum values lowercased and one blank line
between the items of its top-level lists; in every file, runs of blank lines
become one, none at the start and one line break at the end. Comments, quotes,
spellings, anchors in dbt files and long lines stay. A comment moves with the key
or item directly below it.

How: yamlio reads the file in any style and writes it in the template's
(re-indented, enums lowercased); then the keys of each block mapping are put in
order as whole lines, from the structure and line numbers of that text (each key
with the comment lines and blank lines directly above it, its value with its own
keys in order); then the spacing rules. Formatting is checked before anything is
written: the result must read back to the same data (enums lowercased), or the
file is left alone with a message.

Every writer's tests call assert_formatted() (PD6, XC-api, CC2, CC5), and
tests/test_writers_format.py checks each writer's output with `ml format --check`.
No project code, no network, no lock, no delegation: it only reads and writes YAML.
"""

from __future__ import annotations

import difflib
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

import yaml
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from . import oscompat, yamlio
from .files import FileError, ProjectError, UsageError

__all__ = ["FileResult", "KINDS", "detect_kind", "format_text", "format_paths", "assert_formatted", "run"]

# The kinds of file ml format formats, and the YAML it leaves alone (None).
KINDS = ("dbt", "ml.yml", "jobs", "formats", "catalog", "predictions", "dashboard", "ingestion", "plans")
ML_FILES = {"ml.yml": "ml.yml", "jobs.yml": "jobs", "formats.yml": "formats", "catalog.yml": "catalog"}

# dbt's enum values, lowercased in dbt's semantic YAML only (NEW-21.3)
ENUMS = {
    "type": frozenset({"simple", "ratio", "cumulative", "derived", "conversion", "primary", "foreign", "unique",
                       "natural", "categorical", "time"}),
    "agg": frozenset({"sum", "max", "min", "count", "count_distinct", "sum_boolean", "average", "percentile",
                      "median"}),
    "granularity": frozenset({"hour", "day", "week", "month", "quarter", "year"}),
    "time_granularity": frozenset({"hour", "day", "week", "month", "quarter", "year"}),
}
# dbt's top-level lists: one blank line between their items
SPACED_LISTS = ("models", "semantic_models", "metrics", "saved_queries")
# Never formatted: dbt's and ml's own output (NEW-21.2)
SKIPPED_FOLDERS = frozenset({"target", "dbt_packages", "dbt_modules", "logs", ".git", "node_modules", "__pycache__"})
DBT_SETTINGS = frozenset({"dbt_project.yml", "profiles.yml", "packages.yml", "dependencies.yml", "selectors.yml"})
GENERATED_MODELS = ("predictions", "ingestion", "plans")  # pipeline/models/<these>/ is ml's own output
LEFT_ALONE = "{file} has no semantic models or metrics, so ml format leaves it alone."
_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)  # PyYAML's C loader when installed: fast
_ANY = object()  # a path step that matches any key of a mapping (jobs.<name>, tables.<name>)
# Where each kind's mappings are: the path of keys from the top ("*" is any list item).
ORDERS: dict[str, list[tuple[tuple, str]]] = {
    "dbt": [(("models", "*"), "dbt_model"), (("models", "*", "columns", "*"), "dbt_column"),
            (("models", "*", "metrics", "*"), "dbt_metric"), (("metrics", "*"), "dbt_metric"),
            (("semantic_models", "*"), "semantic_model"), (("semantic_models", "*", "entities", "*"), "entity"),
            (("semantic_models", "*", "measures", "*"), "measure"),
            (("semantic_models", "*", "dimensions", "*"), "dimension"), (("saved_queries", "*"), "saved_query")],
    "ml.yml": [((), "ml.yml")],
    "jobs": [(("jobs", _ANY), "job")],
    "dashboard": [((), "dashboard"), (("blocks", "*"), "block")],
    "formats": [(("rules", "*"), "format_rule")],
    "catalog": [((), "catalog.yml")],
    "ingestion": [((), "ingestion"), (("tables", _ANY), "lake_table")],
}


@dataclass(frozen=True)
class FileResult:
    path: str
    changed: bool
    changes: tuple[str, ...]  # "key order", "2 values lowercased", "spacing"
    error: str | None
    diff: str | None
    line: int | None = None  # the error's line, when it has one
    skipped: bool = False  # YAML with nothing to format (sources.yml); its message is `error`
    stage: str = "read"  # an error's: the file couldn't be "read", "formatted" or "written"


# ---- which files ----------------------------------------------------------------------


def detect_kind(path: str, data: Any) -> str | None:
    """"dbt", "ml.yml", "jobs", "dashboard", …, from the file's place in a project
    (as the project's folders are by default) and, for dbt, what it holds; None: a
    file ml format leaves alone, such as a sources.yml with tests only."""
    parts = PurePosixPath(str(path).replace("\\", "/")).parts
    name = parts[-1] if parts else ""
    parent = parts[-2] if len(parts) > 1 else ""
    if name in ML_FILES and len(parts) == 1:
        return ML_FILES[name]
    if parts[:1] == ("dashboards",) and len(parts) > 1:  # in its folders too
        return "dashboard"
    if parent == "ingestion" and len(parts) == 2:
        return "ingestion"
    if (parent, name) == ("predictions", "predictions.yml") and len(parts) == 2:
        return "predictions"
    if (parent, name) == ("plans", "plans.yml") and len(parts) == 2:
        return "plans"
    return "dbt" if semantic(data) else None


def semantic(data: Any) -> bool:
    """Whether YAML is dbt's semantic YAML (NEW-21.2): a model with semantic_model,
    metrics or time_spine, or a column with an entity or a dimension (dbt's current
    YAML); or semantic_models, top-level metrics or saved_queries (the older style)."""
    if not isinstance(data, dict):
        return False
    if any(isinstance(data.get(key), list) and data.get(key) for key in ("semantic_models", "metrics", "saved_queries")):
        return True
    models = data.get("models")
    for model in models if isinstance(models, list) else []:
        if not isinstance(model, dict):
            continue
        if any(key in model for key in ("semantic_model", "metrics", "time_spine")):
            return True
        if any(isinstance(column, dict) and ("entity" in column or "dimension" in column)
               for column in model.get("columns") or []):
            return True
    return False


# ---- one text -------------------------------------------------------------------------


def format_text(text: str, kind: str, name: str = "") -> tuple[str, tuple[str, ...]]:
    """The text formatted for its kind, and what changed ("key order", "2 values
    lowercased", "spacing", "line endings"). Raises FileError, with the line, for a
    file that doesn't parse, a duplicate key, an anchor or alias in one of ml's own
    files, or a file ml format can't format without changing what it means or
    losing a comment."""
    if kind not in KINDS:
        raise ValueError(f"{kind!r} isn't a kind ml format knows: {', '.join(KINDS)}.")
    normalized = _newlines(text)
    data = yamlio.read_for_format(normalized, name, aliases=kind == "dbt")
    return _format(text, normalized, data, kind, name)


def _newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _format(original: str, text: str, data: Any, kind: str, name: str) -> tuple[str, tuple[str, ...]]:
    """format_text's work, on the text with "\n" line endings and its data."""
    where = name or "This file"
    if not isinstance(data, (CommentedMap, CommentedSeq)):  # empty, comments only, or one value
        formatted = _spaced(text, kind) if _plain_lines(text) else text
        return formatted, _changes(original, text, formatted, False, 0, formatted != text)
    try:
        bom, head, plain, tail = yamlio.dump_formatted_parts(data)
        lowered = _lowercase(data, set()) if kind == "dbt" else 0
        body = yamlio.dump_formatted_parts(data)[2] if lowered else plain
    except RecursionError:
        raise FileError(where, 1, "This file nests too deeply, or an alias refers to itself.") from None
    source = _body_of(text, bom, head, tail)
    directives = _directives(source, where)  # ruamel reads %YAML and %TAG lines and writes neither
    source, head = source[len(directives):], head + directives
    body, plain = _placed(source, body), _placed(source, plain)
    formatted, reordered = _arranged(bom, head, body, tail, kind, reorder=True)
    if formatted != text:
        problem = _problem(text, formatted, kind, name)
        if problem and reordered:  # keys stay as written instead (an alias above its anchor, …)
            formatted, reordered = _arranged(bom, head, body, tail, kind, reorder=False)
            problem = _problem(text, formatted, kind, name) if formatted != text else None
        if problem:
            raise FileError(where, 1, problem)
    spacing = formatted != text and _arranged(bom, head, plain, tail, kind, reorder=False)[0] != text
    return formatted, _changes(original, text, formatted, reordered, lowered, spacing)


def _changes(original: str, text: str, formatted: str, reordered: bool, lowered: int, spacing: bool) -> tuple[str, ...]:
    changes = []
    if reordered:
        changes.append("key order")
    if lowered:
        changes.append(f"{lowered} value{'s' * (lowered != 1)} lowercased")
    if formatted != text and (spacing or not changes):
        changes.append("spacing")
    if original != text:
        changes.append("line endings")
    return tuple(changes)


def _arranged(bom: str, head: str, body: str, tail: str, kind: str, reorder: bool) -> tuple[str, bool]:
    """The file's text: its data's lines in order (when they can be moved safely)
    and spaced; the byte order mark, the lines around "---" and after "..." as they are."""
    reordered = False
    if _plain_lines(body):
        if reorder and not _keeps_blank_lines(body):
            body, reordered = _ordered(body, kind)
        body = _spaced(body, kind)
    if not (bom + head).strip():
        head = head.lstrip("\n")  # no blank lines at the start
    elif head and body.startswith("\n"):
        body = body.lstrip("\n")
    return bom + head + body + tail, reordered


_DOCUMENT_START = re.compile(r"---[ \t]*(?:#.*)?")


def _directives(text: str, where: str) -> str:
    """The lines down to the "---" below %YAML or %TAG lines, kept as they are; "" without any."""
    lines = text.split("\n")
    seen = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line.startswith("%"):
            seen = True
            continue
        if seen and _DOCUMENT_START.fullmatch(line):
            return "\n".join(lines[: index + 1]) + "\n"
        if seen:  # data on the "---" line: the directives can't be kept apart from it
            raise FileError(where, index + 1, "ml format keeps a %YAML or %TAG line only above a --- line of its own.")
        return ""
    return ""


def _body_of(text: str, bom: str, head: str, tail: str) -> str:
    """The original text's data lines: without its byte order mark and the lines around "---" and "..."."""
    body = text[len(bom):] if bom and text.startswith(bom) else text
    body = body[len(head):] if head and body.startswith(head) else body
    return body[: len(body) - len(tail)] if tail and body.endswith(tail) else body


def _plain_lines(text: str) -> bool:
    """Whether lines are what PyYAML counts as lines: it also breaks on U+0085,
    U+2028 and U+2029, so a text holding one is only re-indented, never moved."""
    return not any(ch in text for ch in "\x85\u2028\u2029")


def _problem(before: str, after: str, kind: str, name: str) -> str | None:
    """Why the formatted text can't be written, or None: it must read back to the
    same data (dbt's enums lowercased) and keep every comment."""
    if not _same_meaning(before, after, kind, name):
        return "ml format would change what this file means."
    if _comments(before) != _comments(after):
        return "ml format would lose a comment in this file (one inside a {…} or […] that spans lines)."
    return None


def assert_formatted(text: str, kind: str) -> None:
    """Every writer's tests call it: the writer's text must be what ml format
    writes, so `ml format --check` passes on it. Raises AssertionError with the diff."""
    formatted, changes = format_text(text, kind)
    if formatted != text:
        diff = "".join(difflib.unified_diff(text.splitlines(keepends=True), formatted.splitlines(keepends=True),
                                            "written", "formatted"))
        raise AssertionError(f"This {kind} text isn't formatted ({', '.join(changes)}):\n{diff}")


def _lowercase(node: Any, seen: set) -> int:
    """Lowercases dbt's enum values in place; returns how many changed. A mapping's
    own keys only (not what a merge key brings in), and never inside `meta`,
    which is the project's own data."""
    if id(node) in seen:
        return 0
    seen.add(id(node))
    count = 0
    if isinstance(node, CommentedMap):
        own = node._ok if getattr(node, "merge", None) else None
        for key in list(node.keys()):
            if own is not None and key not in own:
                continue
            value = node[key]
            if key == "meta":
                continue
            words = ENUMS.get(key) if isinstance(key, str) else None
            if words and isinstance(value, str) and value != value.lower() and value.lower() in words:
                node[key] = type(value)(value.lower()) if type(value) is not str else value.lower()
                count += 1
            else:
                count += _lowercase(value, seen)
    elif isinstance(node, CommentedSeq):
        for item in node:
            count += _lowercase(item, seen)
    return count


def _same_meaning(before: str, after: str, kind: str, name: str) -> bool:
    """Whether the formatted text reads back to the same data (dbt's enums
    lowercased). PyYAML reads both; a file only ruamel reads (a tag of its own) is
    compared as ruamel reads it. Output that can't be read never matches."""
    try:
        old = yaml.load(before, Loader=_Loader)
    except Exception:  # noqa: BLE001 - PyYAML's errors aren't all YAMLError (a date that doesn't exist)
        old = _UNREAD
    try:
        if old is not _UNREAD:
            try:
                new = yaml.load(after, Loader=_Loader)
            except Exception:  # noqa: BLE001
                return False
        else:
            old = _plain(yamlio.read_for_format(before, name, aliases=kind == "dbt"))
            new = _plain(yamlio.read_for_format(after, name, aliases=kind == "dbt"))
        return (_lowered(old) if kind == "dbt" else old) == new
    except (FileError, RecursionError):
        return False


_UNREAD = object()


def _plain(node: Any) -> Any:
    """ruamel's data as plain Python, to compare."""
    if isinstance(node, dict):
        return {_plain(key): _plain(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_plain(item) for item in node]
    tag = getattr(getattr(node, "tag", None), "value", None)
    if tag is not None and hasattr(node, "value"):
        return ("tag", tag, _plain(node.value))
    for kind in (bool, int, float, str):
        if isinstance(node, kind):
            return kind(node)
    return node


def _lowered(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: (value if key == "meta" else
                      value.lower() if isinstance(key, str) and key in ENUMS and isinstance(value, str)
                      and value.lower() in ENUMS[key] else _lowered(value))
                for key, value in node.items()}
    if isinstance(node, list):
        return [_lowered(item) for item in node]
    return node


# ---- comments -----------------------------------------------------------------------

_BLOCK_HEADER = re.compile(r"(?:^\s*|:\s+|-\s+)([|>][1-9]?[+-]?[1-9]?)\s*(?:#.*)?$")


def _block_lines(lines: list[str]) -> set[int]:
    """The lines of | and > texts, read from the text (cheap; for the comment
    checks): after a line ending in | or >, every blank line and every line deeper
    than it, up to the first that isn't."""
    found: set[int] = set()
    index = 0
    while index < len(lines):
        line = lines[index]
        if _BLOCK_HEADER.search(line) and not line.lstrip(" ").startswith("#"):
            depth = len(line) - len(line.lstrip(" "))
            index += 1
            while index < len(lines) and (not lines[index].strip()
                                          or len(lines[index]) - len(lines[index].lstrip(" ")) > depth):
                found.add(index)
                index += 1
            continue
        index += 1
    return found


def _keeps_blank_lines(text: str) -> bool:
    """A |+ or >+ text keeps its blank lines at the end: moved, it would need a
    "..." line, so files holding one keep their keys where they are."""
    return any((match := _BLOCK_HEADER.search(line)) and "+" in match.group(1) for line in text.split("\n"))


def _comments(text: str) -> list[str]:
    """Every comment in the text, sorted: what formatting must keep."""
    lines = text.removeprefix("\ufeff").split("\n")
    skipped = _block_lines(lines)
    found = []
    quote = None
    for index, line in enumerate(lines):
        if index in skipped and quote is None:
            continue
        previous, position = " ", 0
        while position < len(line):
            character = line[position]
            if quote == "'":
                if character == "'" and line[position + 1:position + 2] == "'":
                    position += 2
                    continue
                if character == "'":
                    quote = None
            elif quote == '"':
                if character == "\\":
                    position += 2
                    continue
                if character == '"':
                    quote = None
            elif character == "#" and previous in " \t":
                found.append(line[position:].strip())
                break
            elif character in "'\"" and previous in " \t[{,:-":
                quote = character
            previous = character
            position += 1
    return sorted(found)


def _placed(source: str, body: str) -> str:
    """The written lines with each comment line indented as the original placed it:
    level with the line below it when it was no deeper than that line (it is that
    key's or item's), else as much deeper as it was (it ends the block above).
    ruamel keeps a comment's column when it re-indents the lines around it."""
    old_lines, new_lines = source.split("\n"), body.split("\n")
    old = _comment_lines(old_lines)
    new = _comment_lines(new_lines)
    if [old_lines[i].strip() for i in old] != [new_lines[i].strip() for i in new]:
        return body  # ruamel moved or merged some: they stay as it wrote them
    for old_index, new_index in zip(old, new):
        old_next, new_next = _next_content(old_lines, old_index), _next_content(new_lines, new_index)
        if old_next is None or new_next is None:
            continue
        column = _indent(old_lines[old_index])
        target = new_next if column <= old_next else new_next + (column - old_next)
        new_lines[new_index] = " " * target + new_lines[new_index].lstrip(" ")
    return "\n".join(new_lines)


def _comment_lines(lines: list[str]) -> list[int]:
    skipped = _block_lines(lines)
    return [i for i, line in enumerate(lines) if i not in skipped and line.lstrip(" ").startswith("#")]


def _next_content(lines: list[str], index: int) -> int | None:
    """The indentation of the first line below `index` that is neither blank nor a comment."""
    for line in lines[index + 1:]:
        stripped = line.lstrip(" ")
        if stripped and not stripped.startswith("#"):
            return len(line) - len(stripped)
    return None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


# ---- key order: whole lines, moved from the structure of the text ------------------------


def _ordered(text: str, kind: str) -> tuple[str, bool]:
    """The text with the keys of each block mapping in its kind's order, and
    whether any moved. The text is in the template's style already. A file with
    aliases keeps its keys where they are (an alias must stay below its anchor)."""
    rules = ORDERS.get(kind)
    if not rules:
        return text, False
    try:
        root = yaml.compose(text, Loader=_Loader)
    except Exception:  # noqa: BLE001
        return text, False
    if root is None or _has_aliases(root):
        return text, False
    lines = text.split("\n")
    end = len(lines) - 1 if lines and lines[-1] == "" else len(lines)
    state = {"moved": False}
    out = _render(root, (), lines, 0, end, rules, None, state)
    out += lines[end:]
    return "\n".join(out), state["moved"]


def _has_aliases(root: Any) -> bool:
    """Whether a node appears twice in the tree: PyYAML gives an alias its anchor's node."""
    seen: set[int] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if id(node) in seen:
            return True
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                stack += [key, value]
        elif isinstance(node, yaml.SequenceNode):
            stack += node.value
    return False


def _order_of(path: tuple, rules: list[tuple[tuple, str]]) -> str | None:
    for pattern, order in rules:
        if len(pattern) == len(path) and all(p is _ANY or p == q for p, q in zip(pattern, path)):
            return order
    return None


def _render(node: Any, path: tuple, lines: list[str], lo: int, hi: int, rules: list, dash: int | None,
            state: dict) -> list[str]:
    """The lines lo..hi, which hold `node` (and the comment lines and blank lines
    around it), with every block mapping inside put in order."""
    if isinstance(node, yaml.MappingNode) and not node.flow_style and node.value:
        return _render_mapping(node, path, lines, lo, hi, rules, dash, state)
    if isinstance(node, yaml.SequenceNode) and not node.flow_style and node.value:
        return _render_sequence(node, path, lines, lo, hi, rules, state)
    return lines[lo:hi]


def _render_mapping(node: yaml.MappingNode, path: tuple, lines: list[str], lo: int, hi: int, rules: list,
                    dash: int | None, state: dict) -> list[str]:
    pairs = node.value
    column = pairs[0][0].start_mark.column
    # The comment lines above a file's first key are the file's own and stay at the
    # top; in a block they are its first key's and move with it (and an item's
    # first key is on the dash's line, below the item's own comment lines).
    first = pairs[0][0].start_mark.line
    starts = [lo if dash is not None else first if not path else _above(lines, first, column, lo)]
    for previous, (key, _) in zip(pairs, pairs[1:]):
        starts.append(_above(lines, key.start_mark.line, column, _end_line(previous[1], lines)))
    # What follows the last value at this block's depth (comment lines, blank lines)
    # ends the block, and stays at its end.
    trailer = hi
    floor = max(_end_line(pairs[-1][1], lines), starts[-1] + 1)
    while trailer - 1 >= floor:
        line = lines[trailer - 1]
        stripped = line.lstrip(" ")
        if stripped and not (stripped.startswith("#") and len(line) - len(stripped) <= column):
            break
        trailer -= 1
    head = lines[lo:starts[0]]
    chunks = []
    for index, (key, value) in enumerate(pairs):
        start, stop = starts[index], starts[index + 1] if index + 1 < len(pairs) else trailer
        key_line = key.start_mark.line
        name = key.value if isinstance(key, yaml.ScalarNode) else None
        if isinstance(value, (yaml.MappingNode, yaml.SequenceNode)) and not value.flow_style and value.value \
                and value.start_mark.line > key_line:
            body = lines[start:key_line + 1] + _render(value, path + (name,), lines, key_line + 1, stop, rules, None,
                                                       state)
        else:
            body = lines[start:stop]
        chunks.append((name, key_line - start, body))
    tail = lines[trailer:hi]
    order = _order_of(path, rules)
    names = [name for name, _, _ in chunks]
    if order is None or len(set(names)) != len(names) or None in names:
        return head + [line for _, _, body in chunks for line in body] + tail
    if order == "block":
        from .dashboards import BLOCK_TYPES, BLOCKS

        types = set(BLOCK_TYPES) | set(BLOCKS)
        first = next((n for n in names if n in types), None)
        wanted = ([first] if first is not None else []) + [n for n in names if n != first]
    else:
        listed = yamlio.KEY_ORDERS[order]
        wanted = [n for n in listed if n in names] + [n for n in names if n not in listed]
    if wanted == names:
        return head + [line for _, _, body in chunks for line in body] + tail
    state["moved"] = True
    by_name = {name: (offset, body) for name, offset, body in chunks}
    out = list(head)
    for position, name in enumerate(wanted):
        offset, body = by_name[name]
        body = list(body)
        if dash is not None:  # the dash goes with the first key, wherever it came from
            line = body[offset]
            mark = "- " if position == 0 else "  "
            body[offset] = line[:dash] + mark + line[dash + 2:]
        out += body
    return out + tail


def _render_sequence(node: yaml.SequenceNode, path: tuple, lines: list[str], lo: int, hi: int, rules: list,
                     state: dict) -> list[str]:
    items = node.value
    dash = _dash_column(lines, items[0])
    starts = [_above(lines, items[0].start_mark.line, dash, lo)]
    for previous, item in zip(items, items[1:]):
        starts.append(_above(lines, item.start_mark.line, dash, _end_line(previous, lines)))
    out = lines[lo:starts[0]]
    for index, item in enumerate(items):
        start, stop = starts[index], starts[index + 1] if index + 1 < len(items) else hi
        line = item.start_mark.line
        if isinstance(item, yaml.MappingNode) and not item.flow_style and item.value \
                and lines[line][dash:dash + 2] == "- ":
            out += lines[start:line] + _render(item, path + ("*",), lines, line, stop, rules, dash, state)
        else:
            out += lines[start:stop]
    return out


def _dash_column(lines: list[str], item: Any) -> int:
    """The column of an item's dash: two before its content in the template's style."""
    line = lines[item.start_mark.line]
    column = item.start_mark.column - 2
    if column >= 0 and line[column:column + 2] == "- ":
        return column
    return len(line) - len(line.lstrip(" "))


def _above(lines: list[str], line: int, column: int, floor: int) -> int:
    """The first line of what belongs to the key or item on `line`: the blank
    lines and the comment lines no deeper than it, directly above it, down to `floor`."""
    start = line
    while start - 1 >= floor:
        previous = lines[start - 1]
        stripped = previous.lstrip(" ")
        if stripped and not (stripped.startswith("#") and len(previous) - len(stripped) <= column):
            break
        start -= 1
    return start


def _end_line(node: Any, lines: list[str]) -> int:
    """The line after the last line of a node's own text."""
    if isinstance(node, (yaml.MappingNode, yaml.SequenceNode)) and not node.flow_style and node.value:
        last = node.value[-1]
        return _end_line(last[1] if isinstance(node, yaml.MappingNode) else last, lines)
    if isinstance(node, yaml.ScalarNode) and node.style in ("|", ">") and lines:
        return _text_end(node, lines)
    mark = node.end_mark
    if mark.column == 0:
        return mark.line
    return mark.line + 1


def _text_end(node: yaml.ScalarNode, lines: list[str]) -> int:
    """The line after a | or > text: after its last line that isn't blank, unless
    it keeps its blank lines (|+), whose blank lines are its own."""
    header = lines[node.start_mark.line][node.start_mark.column:] if node.start_mark.line < len(lines) else ""
    end = node.end_mark.line if node.end_mark.column == 0 else node.end_mark.line + 1
    if "+" in header.split("#")[0][:4]:
        return end
    last = node.start_mark.line + 1
    for index in range(node.start_mark.line + 1, min(end, len(lines))):
        if lines[index].strip():
            last = index + 1
    return last


# ---- spacing --------------------------------------------------------------------------


def _spaced(text: str, kind: str) -> str:
    """Blank lines: one between the items of dbt's top-level lists; elsewhere runs
    become one, none at the start, and one line break at the end. The lines of a
    | or > text are never touched."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    try:
        root = yaml.compose(text, Loader=_Loader)
    except Exception:  # noqa: BLE001
        root = None
    kept = _text_lines(root, lines)
    before: set[int] = set()  # lines that get one blank line above them (dbt's list items)
    if kind == "dbt" and root is not None and not _has_aliases(root):
        before = _spaced_items(root, lines)
    out: list[tuple[str, int | None]] = []  # each line, and the line of the text it came from
    for index, line in enumerate(lines):
        if index in kept:
            out.append((line, index))
            continue
        if not line.strip():
            if not out or (not out[-1][0].strip() and out[-1][1] not in kept):
                continue  # none at the start; a run of blank lines becomes one
            out.append(("", index))
            continue
        if index in before:
            while out and not out[-1][0].strip() and out[-1][1] not in kept:
                out.pop()
            out.append(("", None))
        out.append((line, index))
    while out and not out[-1][0].strip() and out[-1][1] not in kept:
        out.pop()
    return "\n".join(line for line, _ in out) + "\n" if out else ""


def _text_lines(root: Any, lines: list[str]) -> set[int]:
    """The lines of | and > texts that are the text's own: its lines down to its
    last that isn't blank (all of them for |+, which keeps its blank lines)."""
    kept: set[int] = set()
    stack = [root] if root is not None else []
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, yaml.ScalarNode):
            if node.style in ("|", ">"):
                kept.update(range(node.start_mark.line + 1, _text_end(node, lines)))
        elif isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                stack += [key, value]
        elif isinstance(node, yaml.SequenceNode):
            stack += node.value
    return kept


def _spaced_items(root: Any, lines: list[str]) -> set[int]:
    """The first line of each item but the first of dbt's top-level lists (its
    comment lines above it included): one blank line goes above each."""
    found: set[int] = set()
    if not isinstance(root, yaml.MappingNode):
        return found
    for key, value in root.value:
        if not (isinstance(key, yaml.ScalarNode) and key.value in SPACED_LISTS):
            continue
        if not (isinstance(value, yaml.SequenceNode) and not value.flow_style and value.value):
            continue
        dash = _dash_column(lines, value.value[0])
        for previous, item in zip(value.value, value.value[1:]):
            start = _above(lines, item.start_mark.line, dash, _end_line(previous, lines))
            while start < item.start_mark.line and not lines[start].strip():
                start += 1  # the blank lines are made again; the comments stay with the item
            found.add(start)
    return found


# ---- files ----------------------------------------------------------------------------

POOL_FROM = 64  # files: with `parallel`, more than this are formatted by a pool of processes


def format_paths(root: Path, paths: list[Path] | None, check: bool, diff: bool,
                 parallel: bool = False) -> list[FileResult]:
    """Formats each file (nothing is written with `check`). `paths` are files or
    folders; None: every YAML file ml reads in the project at `root` (NEW-21.2).
    `parallel` (the CLI's): many files are formatted by a pool of processes, as
    black does, and one at a time where processes can't be started."""
    root = Path(root)
    if paths is not None:
        targets = _named_files(root, paths)
    elif not (root / "ml.yml").is_file():
        raise UsageError("ml format needs an ml project here, or the files or folders to format, like "
                         "ml format models/.")
    else:
        targets = [(path, kind, False) for path, kind in _project_files(root)]
    jobs = [(root, path, kind, check, diff, named) for path, kind, named in targets]
    if parallel and len(jobs) > POOL_FROM and (os.cpu_count() or 1) > 1:
        try:
            from concurrent.futures import ProcessPoolExecutor

            with ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
                return list(pool.map(_format_job, jobs, chunksize=16))
        except (OSError, RuntimeError, ImportError, NotImplementedError):  # no processes here: one at a time
            pass
    return [_format_job(job) for job in jobs]


def _format_job(job: tuple) -> FileResult:
    return _format_file(*job)


def _format_file(root: Path, path: Path | str, kind: str | None, check: bool, diff: bool, named: bool) -> FileResult:
    path = Path(path)
    shown = _shown(root, path)
    if path.is_symlink():
        return FileResult(shown, False, (), f"{shown} is a link, so ml format leaves it alone." if named else None,
                          None, None, True)
    try:
        raw = path.read_bytes()
    except OSError as error:
        return FileResult(shown, False, (), f"This file can't be read: {error.strerror or error}.", None, 1)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        line = raw[: error.start].count(b"\n") + 1
        return FileResult(shown, False, (), "This file isn't UTF-8 text. Save it as UTF-8.", None, line)
    try:
        normalized = _newlines(text)
        data = yamlio.read_for_format(normalized, shown, aliases=kind in (None, "dbt"))
        if kind is None:
            kind = detect_kind(shown, data)
            if kind is None:
                return FileResult(shown, False, (), LEFT_ALONE.format(file=shown) if named else None, None, None,
                                  True)
            if kind != "dbt":  # one of ml's own files, found by its name: anchors and aliases refused
                data = yamlio.read_for_format(normalized, shown)
    except FileError as error:
        return FileResult(shown, False, (), _lower_first(error.message), None, error.line)
    except Exception as error:  # noqa: BLE001 - one file's trouble never stops the others
        return FileResult(shown, False, (), f"ml format couldn't read this file ({_first_line(error)}).", None, 1)
    try:
        formatted, changes = _format(text, normalized, data, kind, shown)
    except FileError as error:
        return FileResult(shown, False, (), error.message, None, None, stage="formatted")  # no one line
    except Exception as error:  # noqa: BLE001
        return FileResult(shown, False, (), f"ml format couldn't format this file ({_first_line(error)}).", None, 1,
                          stage="formatted")
    changed = formatted != text
    shown_diff = None
    if diff and changed:
        lines = difflib.unified_diff(normalized.splitlines(keepends=True), formatted.splitlines(keepends=True),
                                     shown, f"{shown} (formatted)")
        shown_diff = "".join(lines) or f"--- {shown}\n+++ {shown} (formatted)\n(line endings only: \\r\\n becomes \\n)\n"
    if changed and not check:
        try:
            _write(path, formatted)
        except OSError as error:
            return FileResult(shown, False, (), f"This file can't be written: {error.strerror or error}.", shown_diff,
                              None, stage="written")
    return FileResult(shown, changed, changes if changed else (), None, shown_diff)


def _first_line(error: Exception) -> str:
    return (str(error).strip().splitlines() or [type(error).__name__])[0][:120]


def _lower_first(message: str) -> str:
    """ruamel's sentence in the board's words: "a mapping value isn't allowed here."."""
    known = {"Mapping values are not allowed here.": "a mapping value isn't allowed here."}
    return known.get(message, message)


def _write(path: Path, text: str) -> None:
    """Atomic: a new file next to it, then a rename (oscompat); UTF-8, "\n"; the file's mode kept."""
    mode = stat.S_IMODE(path.stat().st_mode)
    handle, partial = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".formatting")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text)
        os.chmod(partial, mode)
        oscompat.replace(partial, path)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise


def _shown(root: Path, path: Path) -> str:
    try:
        return path.absolute().relative_to(root.absolute()).as_posix()
    except ValueError:
        return path.as_posix()


def _project_files(root: Path) -> list[tuple[Path, str | None]]:
    """Every YAML file ml reads in the project, with its kind (None: a pipeline
    file, dbt's if it holds semantic YAML). dbt's YAML first, as the board lists them."""
    settings = _settings(root)
    found: list[tuple[Path, str | None]] = []
    pipeline = settings["pipeline"]
    if pipeline is not None:
        skipped = _dbt_output(pipeline)
        for path in _yaml_in(pipeline, recursive=True, skipped=skipped):
            relative = path.relative_to(pipeline).parts
            if "ml_generated" in relative or len(relative) > 2 and relative[0] == "models" and relative[1] in GENERATED_MODELS:
                continue
            if path.name in DBT_SETTINGS:
                continue
            found.append((path, None))
    for key, kind in (("ml.yml", "ml.yml"), ("jobs.yml", "jobs"), ("formats", "formats"), ("catalog", "catalog")):
        path = settings[key]
        if path is not None and path.is_file():
            found.append((path, kind))
    for key, name, kind in (("predictions", "predictions.yml", "predictions"), ("plans", "plans.yml", "plans")):
        folder = settings[key]
        if folder is not None and (folder / name).is_file():
            found.append((folder / name, kind))
    for key, kind in (("dashboards", "dashboard"), ("ingestion", "ingestion")):
        folder = settings[key]
        if folder is not None:
            found += [(path, kind) for path in _yaml_in(folder, recursive=key == "dashboards")]
    seen, unique = set(), []
    for path, kind in found:
        key = path.absolute()
        if key not in seen and _inside(path, root) and not path.is_symlink():
            seen.add(key)
            unique.append((path, kind))
    return unique


def _named_files(root: Path, paths: Iterable[Path]) -> list[tuple[Path, str | None, bool]]:
    """(file, kind, named) for the paths given. A file named is formatted as its place
    in the project says (else by what it holds), and says so when it is left alone. A
    folder gives its YAML files, as the project's walk finds them (data/, ml's
    generated models, dbt's output and settings left out): the project's own with
    their kinds, the rest by what they hold, quietly left alone when not semantic."""
    in_project = (root / "ml.yml").is_file()
    project = {path.absolute(): kind for path, kind in _project_files(root)} if in_project else {}
    skipped = _skipped(root) if in_project else set()
    found: list[tuple[Path, str | None, bool]] = []
    for given in paths:
        given = Path(given)
        if not given.exists() and not given.is_symlink():
            raise UsageError(f"{given.as_posix()} doesn't exist.")
        if not given.is_dir():
            kind = project.get(given.absolute())
            if kind is None and not in_project and given.name in ML_FILES:
                kind = ML_FILES[given.name]
            found.append((given, kind, True))
            continue
        folder = given.absolute()
        if folder in skipped or skipped & set(folder.parents):
            continue  # data/, ml's generated models, dbt's output: nothing to format
        for path in _yaml_in(given, recursive=True, skipped=skipped | _dbt_output(given)):
            if path.name not in DBT_SETTINGS:
                found.append((path, project.get(path.absolute()), False))
    seen, unique = set(), []
    for path, kind, named in found:
        if path.absolute() not in seen:
            seen.add(path.absolute())
            unique.append((path, kind, named))
    return unique


def _skipped(root: Path) -> set[Path]:
    """The folders a project's walk leaves alone: data/, ml's generated models, dbt's output."""
    settings = _settings(root)
    skipped = {(root / "data").absolute()}
    pipeline = settings["pipeline"]
    if pipeline is not None:
        skipped |= _dbt_output(pipeline)
        skipped |= {(pipeline / "models" / name).absolute() for name in GENERATED_MODELS}
        skipped |= {path.absolute() for path in pipeline.glob("*/ml_generated")}
    return skipped


def _settings(root: Path) -> dict[str, Path | None]:
    """The project's folders and files, from ml.yml as project.py reads it (read
    leniently: a broken ml.yml is formatting's to report, not to stop it), else the
    defaults. None: a part in another repository (D21), which is that repository's
    to format."""
    settings: dict = {}
    try:
        loaded = yaml.load((root / "ml.yml").read_text(encoding="utf-8"), Loader=_Loader)
        settings = loaded if isinstance(loaded, dict) else {}
    except Exception:  # noqa: BLE001
        pass
    found: dict[str, Path | None] = {"ml.yml": root / "ml.yml", "jobs.yml": root / "jobs.yml"}
    for key, default in (("pipeline", "pipeline"), ("predictions", "predictions"), ("dashboards", "dashboards"),
                         ("ingestion", "ingestion"), ("plans", "plans"), ("formats", "formats.yml"),
                         ("catalog", "catalog.yml")):
        value = settings.get(key)
        if isinstance(value, dict):
            found[key] = None
        else:
            found[key] = root / (value if isinstance(value, str) and value.strip() else default)
    return found


def _dbt_output(folder: Path) -> set[Path]:
    """dbt's own folders under a dbt project: target, packages and logs, wherever
    its dbt_project.yml puts them."""
    skipped: set[Path] = set()
    try:
        loaded = yaml.load((folder / "dbt_project.yml").read_text(encoding="utf-8"), Loader=_Loader)
    except Exception:  # noqa: BLE001
        return skipped
    if isinstance(loaded, dict):
        for key in ("target-path", "packages-install-path", "log-path", "modules-path"):
            value = loaded.get(key)
            if isinstance(value, str) and value.strip():
                skipped.add((folder / value).absolute())
    return skipped


def _yaml_in(folder: Path, recursive: bool, skipped: set[Path] | None = None) -> list[Path]:
    if not folder.is_dir():
        return []
    skipped = skipped or set()
    found = []
    walker = os.walk(folder) if recursive else [(str(folder), [], os.listdir(folder))]
    for current, dirs, names in walker:
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED_FOLDERS and not d.startswith(".")
                         and (Path(current) / d).absolute() not in skipped and not (Path(current) / d).is_symlink())
        for name in sorted(names):
            if name.endswith((".yml", ".yaml")) and not name.startswith("."):
                path = Path(current) / name
                if path.is_file() and not path.is_symlink():
                    found.append(path)
    return found


def _inside(path: Path, root: Path) -> bool:
    try:
        relative = path.absolute().relative_to(root.absolute())
    except ValueError:
        return False
    return not relative.parts or relative.parts[0] != "data"  # data/ is ml's own (parts, builds)


# ---- ml format --------------------------------------------------------------------------


def run(args: Any) -> None:
    """`ml format [PATH ...] [--check] [--diff]`: exit 0 done or nothing to change;
    1 a file would change (--check) or couldn't be read; 2 a bad command line."""
    root = _root()
    paths = [Path(p) for p in args.paths] if args.paths else None
    results = format_paths(root, paths, check=args.check, diff=args.diff, parallel=True)
    files = [r for r in results if not r.skipped]
    left_alone = [r for r in results if r.skipped and r.error]
    if paths is not None and len(results) == 1 and (left_alone or results[0].error):
        result = results[0]
        if result.skipped:
            print(f"\n  {result.error}\n")
            return
        raise ProjectError(_error_line(result))
    if args.check:
        _report_check(files, args.diff)
    else:
        _report(files, args.diff)
    for result in left_alone:
        print(f"  {result.error}")


def _root() -> Path:
    """The project's root, or the current folder outside a project (any dbt project)."""
    from .project import find_project

    try:
        return find_project().root
    except ProjectError:
        return Path.cwd()


def _error_line(result: FileResult) -> str:
    if result.error and result.error.startswith("Duplicate key"):
        return f"✗ {result.path}: {result.error}"
    if result.line is not None:
        return f"✗ {result.path}, line {result.line}: {result.error} Nothing in this file was changed."
    return f"✗ {result.path}: {result.error} Nothing in this file was changed."


def _report(results: list[FileResult], diff: bool) -> None:
    count = len(results)
    if not count:
        print("\n  ml format · 0 files\n\n  Nothing here for ml format: it formats ml's own YAML and dbt's semantic YAML.\n")
        return
    print(f"\n  ml format · {count} file{'s' * (count != 1)}\n")
    if diff:
        for result in results:
            if result.diff:
                print(_indented(result.diff))
    width = max((len(r.path) for r in results if r.changed), default=0)
    changed = [r for r in results if r.changed]
    failed = [r for r in results if r.error]
    for result in results:
        if result.error:
            print(f"  {_error_line(result)}")
        elif result.changed:
            print(f"  ✓ formatted   {result.path.ljust(width)}     {'; '.join(result.changes)}")
    unchanged = count - len(changed) - len(failed)
    if unchanged:
        print(f"  · unchanged   {unchanged} file{'s' * (unchanged != 1)}")
    parts = []
    if changed:
        parts.append(f"{len(changed)} file{'s' * (len(changed) != 1)} changed")
    parts += _failures(failed)
    done = f"Done. {', '.join(parts)}." if parts else "Done. Nothing to change."
    if failed:
        sys.stdout.flush()  # the files' lines before the summary on stderr, in a CI log too
        raise ProjectError(done)
    print(f"\n  {done}\n")


def _failures(failed: list[FileResult]) -> list[str]:
    """ "1 file couldn't be read", "2 files couldn't be formatted", … for the summary line."""
    words = []
    for stage in ("read", "formatted", "written"):
        count = sum(1 for r in failed if r.stage == stage)
        if count:
            words.append(f"{count} file{'s' * (count != 1)} couldn't be {stage}")
    return words


def _report_check(results: list[FileResult], diff: bool) -> None:
    would = [r for r in results if r.changed]
    failed = [r for r in results if r.error]
    if not would and not failed:
        count = len(results)
        print(f"\n  ✓ {count} file{'s are' if count != 1 else ' is'} formatted.\n")
        return
    print()
    if diff:
        for result in would:
            print(_indented(result.diff or ""))
    for result in results:
        if result.error:
            print(f"  {_error_line(result)}")
        elif result.changed:
            print(f"  ✗ {result.path} would change ({', '.join(result.changes)})")
    lines = []
    if would:
        many = len(would) != 1
        lines.append(f"{len(would)} file{'s' * many} {'aren' if many else 'isn'}'t formatted. "
                     f"Run ml format to fix {'them' if many else 'it'}.")
    if failed:
        words = _failures(failed)
        lines.append(f"{', '.join(words)}.")
    sys.stdout.flush()  # the files' lines before the summary on stderr, in a CI log too
    raise ProjectError(" ".join(lines))


def _indented(diff: str) -> str:
    return "\n".join(f"  {line}" for line in diff.rstrip("\n").split("\n")) + "\n"
