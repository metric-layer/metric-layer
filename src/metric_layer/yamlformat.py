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
SKIPPED_FOLDERS = frozenset({"target", "dbt_packages", "logs", ".git", "node_modules", "__pycache__"})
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
    if parent == "dashboards" and len(parts) == 2:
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
    if any(data.get(key) for key in ("semantic_models", "metrics", "saved_queries")):
        return True
    for model in data.get("models") or []:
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
    lowercased", "spacing"). Raises FileError, with the line, for a file that
    doesn't parse, a duplicate key, or (in ml's own files) an anchor or alias."""
    if kind not in KINDS:
        raise ValueError(f"{kind!r} isn't a kind ml format knows: {', '.join(KINDS)}.")
    original = text
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    data = yamlio.read_for_format(text, name, aliases=kind == "dbt")
    if not isinstance(data, (CommentedMap, CommentedSeq)):
        return _spaced(text, kind), ("spacing",) if _spaced(text, kind) != text else ()
    plain = yamlio.dump_formatted(data)  # before lowercasing: what spacing alone changes
    spacing = _spaced(plain, kind) != text
    lowered = _lowercase(data) if kind == "dbt" else 0
    written = yamlio.dump_formatted(data) if lowered else plain
    formatted, reordered = _ordered(written, kind)
    formatted = _spaced(formatted, kind)
    if not _same_meaning(text, formatted, kind):
        formatted, reordered = _spaced(written, kind), False  # keys stay as written (an anchor below its alias)
        if not _same_meaning(text, formatted, kind):
            raise FileError(name or "This file", 1, "ml format would change what this file means, so it leaves "
                            "it as it is. Nothing in this file was changed.")
    changes = []
    if reordered:
        changes.append("key order")
    if lowered:
        changes.append(f"{lowered} value{'s' * (lowered != 1)} lowercased")
    if formatted != text and (spacing or not changes):
        changes.append("spacing")
    if original != text:
        changes.append("line endings")
    return formatted, tuple(changes)


def assert_formatted(text: str, kind: str) -> None:
    """Every writer's tests call it: the writer's text must be what ml format
    writes, so `ml format --check` passes on it. Raises AssertionError with the diff."""
    formatted, changes = format_text(text, kind)
    if formatted != text:
        diff = "".join(difflib.unified_diff(text.splitlines(keepends=True), formatted.splitlines(keepends=True),
                                            "written", "formatted"))
        raise AssertionError(f"This {kind} text isn't formatted ({', '.join(changes)}):\n{diff}")


def _lowercase(node: Any) -> int:
    """Lowercases dbt's enum values in place; returns how many changed."""
    count = 0
    if isinstance(node, CommentedMap):
        for key, value in node.items():
            words = ENUMS.get(key) if isinstance(key, str) else None
            if words and isinstance(value, str) and value != value.lower() and value.lower() in words:
                node[key] = type(value)(value.lower()) if type(value) is not str else value.lower()
                count += 1
            else:
                count += _lowercase(value)
    elif isinstance(node, CommentedSeq):
        for item in node:
            count += _lowercase(item)
    return count


def _same_meaning(before: str, after: str, kind: str) -> bool:
    """Whether the formatted text reads back to the same data (dbt's enums
    lowercased), read by PyYAML for both. A file PyYAML can't read (a tag only
    ruamel takes) is trusted to ruamel, which read it already."""
    try:
        old = yaml.load(before, Loader=_Loader)
        new = yaml.load(after, Loader=_Loader)
    except yaml.YAMLError:
        return True
    return _lowered(old) == new if kind == "dbt" else old == new


def _lowered(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: (value.lower() if isinstance(key, str) and key in ENUMS and isinstance(value, str)
                      and value.lower() in ENUMS[key] else _lowered(value))
                for key, value in node.items()}
    if isinstance(node, list):
        return [_lowered(item) for item in node]
    return node


# ---- key order: whole lines, moved from the structure of the text ------------------------


def _ordered(text: str, kind: str) -> tuple[str, bool]:
    """The text with the keys of each block mapping in its kind's order, and
    whether any moved. The text is in the template's style already."""
    rules = ORDERS.get(kind)
    if not rules:
        return text, False
    try:
        root = yaml.compose(text, Loader=_Loader)
    except yaml.YAMLError:
        return text, False
    if root is None:
        return text, False
    lines = text.split("\n")
    end = len(lines) - 1 if lines and lines[-1] == "" else len(lines)
    state = {"moved": False}
    out = _render(root, (), lines, 0, end, rules, None, state)
    out += lines[end:]
    return "\n".join(out), state["moved"]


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
    # What is above the first key stays at the top: a file's or a block's own
    # comment lines (and an item's first key is on the dash's line).
    starts = [pairs[0][0].start_mark.line if dash is None else lo]
    for previous, (key, _) in zip(pairs, pairs[1:]):
        starts.append(_above(lines, key.start_mark.line, column, _end_line(previous[1], lines)))
    head = lines[lo:starts[0]]
    chunks = []
    for index, (key, value) in enumerate(pairs):
        start, stop = starts[index], starts[index + 1] if index + 1 < len(pairs) else hi
        key_line = key.start_mark.line
        name = key.value if isinstance(key, yaml.ScalarNode) else None
        if isinstance(value, (yaml.MappingNode, yaml.SequenceNode)) and not value.flow_style and value.value \
                and value.start_mark.line > key_line:
            body = lines[start:key_line + 1] + _render(value, path + (name,), lines, key_line + 1, stop, rules, None,
                                                       state)
        elif isinstance(value, yaml.SequenceNode) and not value.flow_style and value.value:
            body = lines[start:stop]  # a list on its key's line (rare): left as it is
        else:
            body = lines[start:stop]
        chunks.append((name, key_line - start, body))
    order = _order_of(path, rules)
    if order is None:
        return head + [line for _, _, body in chunks for line in body]
    names = [name for name, _, _ in chunks]
    if order == "block":
        from .dashboards import BLOCK_TYPES, BLOCKS

        types = set(BLOCK_TYPES) | set(BLOCKS)
        first = next((n for n in names if n in types), None)
        wanted = ([first] if first is not None else []) + [n for n in names if n != first]
    else:
        listed = yamlio.KEY_ORDERS[order]
        wanted = [n for n in listed if n in names] + [n for n in names if n not in listed]
    if wanted == names or len(set(names)) != len(names):
        return head + [line for _, _, body in chunks for line in body]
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
    return out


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
    stripped = len(line) - len(line.lstrip(" "))
    return stripped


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
    mark = node.end_mark
    if mark.column == 0:
        return mark.line
    return mark.line + 1


# ---- spacing --------------------------------------------------------------------------


def _spaced(text: str, kind: str) -> str:
    """Blank lines: one between the items of dbt's top-level lists; elsewhere runs
    become one, none at the start, and one line break at the end. Lines inside a |
    or > text are never touched."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    try:
        root = yaml.compose(text, Loader=_Loader)
    except yaml.YAMLError:
        root = None
    kept = _text_lines(root)
    before: set[int] = set()  # lines that get one blank line above them (dbt's list items)
    if kind == "dbt":
        before = _spaced_items(root, lines)
    out: list[str] = []
    for index, line in enumerate(lines):
        if index in kept:
            out.append(line)
            continue
        if not line.strip():
            if out and out[-1].strip() == "" and (index - 1) not in kept:
                continue  # a run of blank lines becomes one
            if not out:
                continue  # none at the start
            out.append("")
            continue
        if index in before:
            while out and out[-1] == "" and len(out) - 1 not in kept:
                out.pop()
            out.append("")
        out.append(line)
    while out and out[-1].strip() == "" and len(out) - 1 not in kept:
        out.pop()
    return "\n".join(out) + "\n" if out else ""


def _text_lines(root: Any) -> set[int]:
    """The lines inside | and > texts, whose blank lines are the text's own."""
    kept: set[int] = set()
    stack = [root] if root is not None else []
    while stack:
        node = stack.pop()
        if isinstance(node, yaml.ScalarNode):
            if node.style in ("|", ">"):
                kept.update(range(node.start_mark.line + 1, _end_line(node, [])))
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


def format_paths(root: Path, paths: list[Path] | None, check: bool, diff: bool) -> list[FileResult]:
    """Formats each file (nothing is written with `check`). `paths` are files or
    folders; None: every YAML file ml reads in the project at `root` (NEW-21.2)."""
    root = Path(root)
    named = paths is not None
    targets = _named_files(root, paths) if named else _project_files(root)
    results = []
    for path, kind in targets:
        results.append(_format_file(root, path, kind, check, diff, named))
    return results


def _format_file(root: Path, path: Path, kind: str | None, check: bool, diff: bool, named: bool) -> FileResult:
    shown = _shown(root, path)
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
        if kind is None:
            kind = detect_kind(shown, _quick(text))
            if kind is None:
                return FileResult(shown, False, (), LEFT_ALONE.format(file=shown) if named else None, None, None, True)
        formatted, changes = format_text(text, kind, shown)
    except FileError as error:
        return FileResult(shown, False, (), _lower_first(error.message), None, error.line)
    changed = formatted != text
    shown_diff = None
    if diff and changed:
        shown_diff = "".join(difflib.unified_diff(text.replace("\r\n", "\n").splitlines(keepends=True),
                                                  formatted.splitlines(keepends=True), shown,
                                                  f"{shown} (formatted)"))
    if changed and not check:
        _write(path, formatted)
    return FileResult(shown, changed, changes if changed else (), None, shown_diff)


def _quick(text: str) -> Any:
    """The data, read by PyYAML's C loader, to tell which kind a file is; a file it
    can't read is dbt's to format, which reports its line."""
    try:
        return yaml.load(text, Loader=_Loader)
    except yaml.YAMLError:
        return {"metrics": [None]}


def _lower_first(message: str) -> str:
    """ruamel's sentence in the board's words: "a mapping value isn't allowed here."."""
    known = {"Mapping values are not allowed here.": "a mapping value isn't allowed here."}
    return known.get(message, message)


def _write(path: Path, text: str) -> None:
    """Atomic: a new file next to it, then a rename (oscompat); UTF-8, "\\n"; the file's mode kept."""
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
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _project_files(root: Path) -> list[tuple[Path, str | None]]:
    """Every YAML file ml reads in the project, with its kind (None: a pipeline
    file, dbt if it holds semantic YAML)."""
    folders = _folders(root)
    found: list[tuple[Path, str | None]] = []
    pipeline = folders["pipeline"]
    for path in _yaml_in(pipeline, recursive=True):  # dbt's YAML first, as the board lists them
        relative = path.relative_to(pipeline).parts
        if len(relative) > 2 and relative[0] == "models" and relative[1] in GENERATED_MODELS:
            continue
        found.append((path, None))
    for name, kind in ML_FILES.items():
        if (root / name).is_file():
            found.append((root / name, kind))
    for path in _yaml_in(folders["dashboards"], recursive=False):
        found.append((path, "dashboard"))
    for path in _yaml_in(folders["ingestion"], recursive=False):
        found.append((path, "ingestion"))
    for folder, name, kind in ((folders["predictions"], "predictions.yml", "predictions"),
                               (folders["plans"], "plans.yml", "plans")):
        if (folder / name).is_file():
            found.append((folder / name, kind))
    seen, unique = set(), []
    for path, kind in found:
        if path.resolve() not in seen and _inside(path, root):
            seen.add(path.resolve())
            unique.append((path, kind))
    return unique


def _named_files(root: Path, paths: Iterable[Path]) -> list[tuple[Path, str | None]]:
    """The files of the paths given: a folder's YAML files (none of dbt's or ml's
    output folders), each file with its kind from its place in the project."""
    project = _project_kinds(root) if (root / "ml.yml").is_file() else {}
    found: list[tuple[Path, str | None]] = []
    for given in paths:
        given = Path(given)
        if not given.exists():
            raise UsageError(f"{given.as_posix()} doesn't exist.")
        files = [given] if given.is_file() else _yaml_in(given, recursive=True)
        for path in files:
            found.append((path, project.get(path.resolve())))
    return found


def _project_kinds(root: Path) -> dict[Path, str | None]:
    return {path.resolve(): kind for path, kind in _project_files(root)}


def _folders(root: Path) -> dict[str, Path]:
    """The project's folders from ml.yml (read leniently: a broken ml.yml is
    formatting's to report, not to stop it), else the defaults."""
    settings: dict = {}
    try:
        loaded = yaml.load((root / "ml.yml").read_text(encoding="utf-8"), Loader=_Loader)
        settings = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError, yaml.YAMLError):
        pass
    folders = {}
    for key in ("pipeline", "predictions", "dashboards", "ingestion", "plans"):
        value = settings.get(key)
        folders[key] = (root / value).resolve() if isinstance(value, str) and value else (root / key).resolve()
    return folders


def _yaml_in(folder: Path, recursive: bool) -> list[Path]:
    if not folder.is_dir():
        return []
    found = []
    walker = os.walk(folder) if recursive else [(str(folder), [], os.listdir(folder))]
    for current, dirs, names in walker:
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED_FOLDERS and not d.startswith("."))
        for name in sorted(names):
            if name.endswith((".yml", ".yaml")) and not name.startswith("."):
                path = Path(current) / name
                if path.is_file():
                    found.append(path)
    return found


def _inside(path: Path, root: Path) -> bool:
    try:
        relative = path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return not relative.parts or relative.parts[0] != "data"  # data/ is ml's own (parts, builds)


# ---- ml format --------------------------------------------------------------------------


def run(args: Any) -> None:
    """`ml format [PATH ...] [--check] [--diff]`: exit 0 done or nothing to change;
    1 a file would change (--check) or couldn't be read; 2 a bad command line."""
    root = _root()
    paths = [Path(p) for p in args.paths] if args.paths else None
    results = format_paths(root, paths, check=args.check, diff=args.diff)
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
    if failed:
        parts.append(f"{len(failed)} file{'s' * (len(failed) != 1)} couldn't be read")
    done = f"Done. {', '.join(parts)}." if parts else "Done. Nothing to change."
    if failed:
        raise ProjectError(done)
    print(f"\n  {done}\n")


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
        lines.append(f"{len(failed)} file{'s' * (len(failed) != 1)} couldn't be read.")
    raise ProjectError(" ".join(lines))


def _indented(diff: str) -> str:
    return "\n".join(f"  {line}" for line in diff.rstrip("\n").split("\n")) + "\n"
