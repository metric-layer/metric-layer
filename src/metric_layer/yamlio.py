"""The one ruamel.yaml set-up every ml writer of YAML uses (contract Part 12,
12.3.4 and 12.1.3 rules 9 and 16).

The promise: load() and then dump() with no edit gives the file back byte for
byte, and an edit changes only what it edits. Comments, quotes, flow style and key
order survive, and so does the way the file itself is written: how it indents
mappings and lists (load() reads that from the file), a "---" line and the comment
lines above it, null and booleans spelled ~, Null or True, a byte order mark, a
missing final line break, Windows line endings. Long lines are never re-wrapped.
Data that wasn't loaded is written as the template writes: mappings indented 2
spaces, lists 4 with the dash at 2.

load() checks the promise before it returns: it writes the data back and compares.
A file it can't give back unchanged is refused with a FileError that names the
line ("ml can't edit this file safely"), never quietly rewritten: lists or
mappings indented two different ways, spaces at the end of a line, mixed line
endings, a spelling ruamel normalizes (+1). YAML anchors, aliases and merge keys
are refused too, as everywhere in ml.

Line endings: give load() the file's text as it is on disk (open it with
newline="" or decode its bytes; Python's default read turns "\\r\\n" into "\\n"),
and dump() gives the text back with the file's own line endings; write that with
newline="" (or "\\n") so Python doesn't translate them again. newline(data) says
which one the file uses.

Two things ruamel doesn't do on its own, and every writer needs:

- set_in() puts a new key before the blank line and the comment lines that
  separate a block from the next one (ruamel keeps those with the block's last
  key, so a plain insert would land below them).
- move_block() moves a list item together with the comment lines directly above
  it (ruamel stores them with the item before it).

F0-seams-11 created this module complete; CC1 owns it from then on and adds
KEY_ORDERS and the two functions `ml format` uses (yamlformat.py): read_for_format()
reads a file in any style, and dump_formatted() writes it in the template's.
Writers keep calling the others unchanged.
"""

from __future__ import annotations

import hashlib
import io
import re
import sys
from collections import Counter
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedBase, CommentedMap, CommentedSeq, LineCol
from ruamel.yaml.composer import Composer
from ruamel.yaml.constructor import DuplicateKeyError, RoundTripConstructor
from ruamel.yaml.emitter import Emitter, Indents
from ruamel.yaml.error import CommentMark, MarkedYAMLError, YAMLError
from ruamel.yaml.events import AliasEvent, CollectionEndEvent
from ruamel.yaml.nodes import MappingNode, ScalarNode, SequenceNode
from ruamel.yaml.representer import RoundTripRepresenter
from ruamel.yaml.scalarstring import FoldedScalarString, LiteralScalarString
from ruamel.yaml.tokens import CommentToken

from .files import ALIASES_REFUSED, FileError

__all__ = ["load", "dump", "newline", "set_in", "move_block", "sha", "KEY_ORDERS", "read_for_format", "dump_formatted",
           "dump_formatted_parts"]

MERGE_REFUSED = "YAML merge keys (<<) aren't allowed. Write the settings out."
_MERGE_TAG = "tag:yaml.org,2002:merge"
_NULLS = ("~", "null", "Null", "NULL", "")

# The key order of each kind of mapping ml format puts in order (contract Part 12,
# NEW-21.3). Keys a kind doesn't list stay after the listed ones, in their order.
KEY_ORDERS: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "dbt_model": ("name", "description", "config", "semantic_model", "agg_time_dimension", "time_spine",
                  "derived_semantics", "columns", "metrics"),
    "dbt_column": ("name", "description", "data_type", "granularity", "entity", "dimension"),
    "dbt_metric": ("name", "label", "description", "type", "agg", "expr", "agg_params", "numerator", "denominator",
                   "window", "grain_to_date", "input_metrics", "metrics", "type_params", "filter", "config"),
    "semantic_model": ("name", "label", "description", "model", "defaults", "primary_entity", "entities", "measures",
                       "dimensions"),
    "entity": ("name", "type", "expr"),
    "measure": ("name", "label", "description", "agg", "expr", "agg_params", "non_additive_dimension"),
    "dimension": ("name", "label", "description", "type", "type_params", "expr"),
    "saved_query": ("name", "label", "description", "query_params", "exports"),
    "ml.yml": ("version", "name", "title", "timezone", "warehouse", "targets", "target", "profiles", "dbt", "pipeline", "predictions",
               "dashboards", "ingestion", "queries", "formats", "catalog", "plans", "calendar"),
    "job": ("title", "steps", "schedule", "timezone", "on_push", "after", "environments", "retries", "timeout"),
    "dashboard": ("version", "title", "description", "filters", "dates", "grain", "compare", "time", "refresh", "blocks"),
    "format_rule": ("match", "format", "decimals", "currency", "scale", "pattern"),
    "catalog.yml": ("version", "featured", "categories"),
    "ingestion": ("version", "lake", "tables", "start", "lookback", "schema", "freshness", "checks"),
    "lake_table": ("path", "format", "load", "cursor", "primary_key", "columns", "csv"),
})


@dataclass
class _Style:
    """How one file is written. load() keeps it on the data it returns (on the
    root's LineCol, which ruamel copies along with the data)."""

    mapping: int = 2  # a nested mapping's keys, from its parent key
    sequence: int = 4  # a list item's content, from the key that holds the list
    offset: int = 2  # a list's dash, from the key that holds the list
    newline: str = "\n"
    bom: str = ""
    head: str = ""  # the comment lines and the "---" line above the data, as they are
    tail: str = ""  # a "..." line and what follows it, as they are
    empty: str | None = None  # a file with no data: its text (blank lines and comments)
    final_newline: bool = True
    votes: dict = field(default_factory=dict, compare=False)  # what load() saw, for its messages


_STYLE = "yamlio_style"  # on a loaded root's LineCol
_SPELLING = "yamlio_spelling"  # on a container's LineCol: {key or index: "~", "True", ...}


def _kept(container: Any, name: str) -> Any:
    return getattr(getattr(container, LineCol.attrib, None), name, None)


def _keep(container: CommentedBase, name: str, value: Any) -> None:
    setattr(container.lc, name, value)


# ---- the ruamel set-up --------------------------------------------------------------------


class _Refusal(Exception):
    """What load() refuses while ruamel reads; load() names the file."""

    def __init__(self, mark: Any, message: str):
        super().__init__(message)
        self.line, self.message = mark.line, message


class _Composer(Composer):
    def compose_node(self, parent: Any, index: Any) -> Any:
        event = self.parser.peek_event()
        if isinstance(event, AliasEvent) or getattr(event, "anchor", None):
            raise _Refusal(event.start_mark, ALIASES_REFUSED)
        return super().compose_node(parent, index)

    # A flow list or mapping that is a list item and ends in a comment ("- [a]  # c")
    # gets that comment from its end; ruamel puts it in place of the blank and
    # comment lines above the item, which its start had, and they were lost.
    def compose_sequence_node(self, anchor: Any) -> Any:
        above = self.parser.peek_event().comment
        return _keep_above(super().compose_sequence_node(anchor), above)

    def compose_mapping_node(self, anchor: Any) -> Any:
        above = self.parser.peek_event().comment
        return _keep_above(super().compose_mapping_node(anchor), above)


def _keep_above(node: Any, above: Any) -> Any:
    if node.flow_style and above and len(above) > 1 and above[1] and node.comment is not above:
        if node.comment is None:
            node.comment = [None, None]
        if len(node.comment) > 1 and node.comment[1] is None:
            node.comment[1] = above[1]
    return node


class _Constructor(RoundTripConstructor):
    """Keeps the document's nodes: load() reads from them what the data forgets
    (how null and true were spelled, the column of each block)."""

    root: Any = None
    value_line: int = 0  # the line of the value being built, for one Python can't build (2026-02-30)

    def construct_document(self, node: Any) -> Any:
        self.root = node
        return super().construct_document(node)

    def construct_object(self, node: Any, deep: bool = False) -> Any:
        self.value_line = node.start_mark.line
        return super().construct_object(node, deep=deep)

    def flatten_mapping(self, node: Any) -> Any:  # ruamel deletes merge keys from the nodes here
        for key_node, _ in node.value:
            if key_node.tag == _MERGE_TAG:
                raise _Refusal(key_node.start_mark, MERGE_REFUSED)
        return super().flatten_mapping(node)


class _Representer(RoundTripRepresenter):
    def represent_mapping(self, tag: Any, mapping: Any, flow_style: Any = None) -> Any:
        node = super().represent_mapping(tag, mapping, flow_style)
        if isinstance(mapping, CommentedMap) and len(node.value) == len(mapping):
            spelling = _kept(mapping, _SPELLING) or {}
            for (_, value_node), (key, value) in zip(node.value, mapping.items()):
                _respell(value_node, value, spelling.get(key))
                if isinstance(value, CommentedSeq):
                    _keep_pre(value_node, value)
        return node

    def represent_sequence(self, tag: Any, sequence: Any, flow_style: Any = None) -> Any:
        node = super().represent_sequence(tag, sequence, flow_style)
        spelling = _kept(sequence, _SPELLING)
        if spelling and len(node.value) == len(sequence):
            for index, (item_node, item) in enumerate(zip(node.value, sequence)):
                _respell(item_node, item, spelling.get(index))
        if node.comment and len(node.comment) > 1 and not _written(node.comment[1]):
            node.comment[1] = None  # (a copy of the list's comments: the data keeps its own)
        return node


def _respell(node: Any, value: Any, spelling: str | None) -> None:
    """Writes null and booleans the way the file spelled them (~, Null, True)."""
    if spelling is None or not isinstance(node, ScalarNode) or node.style:
        return
    if value is None and spelling in _NULLS:
        node.value = spelling
    elif type(value) is bool and spelling.lower() in ("true", "false"):
        word = "true" if value else "false"
        node.value = word.upper() if spelling.isupper() else word.capitalize() if spelling[0].isupper() else word


def _keep_pre(node: Any, seq: CommentedSeq) -> None:
    """ruamel writes the comment lines above a block list's first item from the
    mapping entry that holds the list, and an entry without them wins over the
    list's own; move_block() can give a list new ones on the list itself. An empty
    list of them breaks ruamel's emitter (the first dash lands on the key's line),
    so the node gets None instead."""
    if not node.comment or len(node.comment) < 2:
        return
    if node.comment[1] is None and _written(_pre_tokens(seq)):
        node.comment[1] = _pre_tokens(seq)
    elif not _written(node.comment[1]):
        node.comment[1] = None


def _written(tokens: Any) -> bool:
    """Comment tokens that write something."""
    return bool(tokens) and any(token is not None and token.value for token in tokens)


class _Indents(Indents):
    """ruamel's indent stack, except that a flow list or mapping inside another one
    gets no alignment spaces: ruamel writes [[1], 2] as "[ [1], 2]"."""

    def __init__(self, emitter: Emitter):
        super().__init__()
        self.emitter = emitter

    def seq_flow_align(self, seq_indent: int, column: int, pre_comment: Any = False) -> int:
        if self.emitter.flow_level:
            return 0
        return super().seq_flow_align(seq_indent, column, pre_comment)


class _Emitter(Emitter):
    # ruamel writes a key longer than 128 characters as "? key"; readers take plain
    # keys up to 1024 characters, and this leaves room for quotes
    MAX_SIMPLE_KEY_LENGTH = 1000
    _bare = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.indents = _Indents(self)

    def process_scalar(self) -> None:
        # A null list item is "-" alone: ruamel pads it to the item's column, which
        # leaves a space at the end of the line.
        if self.sequence_context and not self.flow_level and self.event.value == "":
            if self.style is None:
                self.style = self.choose_scalar_style()
            self._bare = not self.style
        super().process_scalar()

    def write_line_break(self, data: Any = None) -> None:
        super().write_line_break(data)
        if not self.flow_level and isinstance(self.event, CollectionEndEvent):
            # The line of a flow collection ([a] or {}) is done. ruamel forgets to reset
            # this after a comment there or after an empty one, and the stale value
            # joins two lines of the next item ("- a: f: 1").
            self.no_newline = False

    def write_indent(self) -> None:
        if not self._bare:
            return super().write_indent()
        self._bare = False  # Emitter.write_indent's line break, without the spaces after it
        indent = self.indent or 0
        if not self.indention or self.column > indent or (self.column == indent and not self.whitespace):
            if self.no_newline:
                self.no_newline = False
            else:
                self.write_line_break()


def _yaml(style: _Style | None = None) -> YAML:
    style = style or _Style()
    yaml = YAML(typ="rt")
    yaml.Composer = _Composer
    yaml.Constructor = _Constructor
    yaml.Representer = _Representer
    yaml.Emitter = _Emitter
    yaml.indent(mapping=style.mapping, sequence=style.sequence, offset=style.offset)
    yaml.width = sys.maxsize  # never re-wrap a long line
    yaml.preserve_quotes = True
    yaml.brace_single_entry_mapping_in_flow_sequence = True  # [a, {b: c}], not [a, b: c]
    return yaml


def _sentence(problem: str) -> str:
    problem = " ".join(problem.split())
    if not problem:
        return "This isn't valid YAML."
    return problem[0].upper() + problem[1:] + ("" if problem.endswith(".") else ".")


# ---- load, dump ---------------------------------------------------------------------------


def load(text: str, name: str = "") -> CommentedMap:
    """Parses `text` for a round trip. An empty document is an empty mapping.
    ruamel's errors become FileError with the line (`name` is the file's path,
    for the message), and so does a file this module can't give back unchanged
    (see the module's docstring)."""
    data, style, body, above = _read(text, name)
    if not isinstance(data, (CommentedMap, CommentedSeq)):
        return data  # a lone scalar: nothing to edit
    written = _body(data, style)
    if written != body:
        _refuse(name, body, written, style, above)
    return data


def read_for_format(text: str, name: str = "", aliases: bool = False) -> Any:
    """The data of `text` for `ml format`: as load() reads it, except that the
    file needn't be written in ml's style (that is what formatting changes) and its
    line endings may be mixed (dump_formatted() writes "\n"). With `aliases`
    (dbt's own YAML), anchors, aliases and merge keys are kept; otherwise they are
    refused, as in every ml file. Errors are FileErrors with the line."""
    data, _, _, _ = _read(text, name, aliases=aliases, any_newlines=True)
    return data


def dump_formatted(data: Any) -> str:
    """The text of data from read_for_format() in the template's style: mappings
    indented 2 spaces, lists 4 with the dash at 2, "\n" line endings, one line break
    at the end. Comments, quotes, flow style, spellings, a byte order mark and the
    lines around "---" and "..." stay."""
    return "".join(dump_formatted_parts(data))


def dump_formatted_parts(data: Any) -> tuple[str, str, str, str]:
    """dump_formatted()'s text in its four parts: (the byte order mark, the comment
    lines and "---" above the data, the data, a "..." line and what follows it), so
    `ml format` moves lines of the data alone."""
    style = _kept(data, _STYLE)
    if style is None:
        return "", "", dump(data), ""
    house = replace(style, mapping=2, sequence=4, offset=2, newline="\n", final_newline=True)
    body = _body(data, house)
    if style.tail.lstrip("\n").startswith("...") and body.endswith("...\n") and \
            (body == "...\n" or body[:-4].endswith("\n")):
        body = body[:-4]  # ruamel's own "..." after a |+ text, and the file's: one is enough
    return style.bom, style.head, body, style.tail


class _OpenComposer(_Composer):
    """Keeps anchors and aliases: dbt's own YAML may use them, and ml format leaves them."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        return Composer.compose_node(self, parent, index)


class _OpenConstructor(_Constructor):
    def flatten_mapping(self, node: Any) -> Any:  # merge keys stay, as dbt wrote them
        return RoundTripConstructor.flatten_mapping(self, node)


def _read(text: str, name: str, aliases: bool = False, any_newlines: bool = False) -> tuple[Any, _Style, str, int]:
    """(the data, how the file is written, its text without the lines around "---"
    and "...", how many lines come before that text)."""
    style = _Style()
    if text.startswith("\ufeff"):
        style.bom, text = "\ufeff", text[1:]
    if any_newlines:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    else:
        text = _one_newline(text, style, name)
    style.head, body, style.tail = _frame(text)
    above = style.head.count("\n")  # lines before the body, for error messages
    style.final_newline = body == "" or body.endswith("\n")
    yaml = _yaml()
    if aliases:
        yaml.Composer, yaml.Constructor = _OpenComposer, _OpenConstructor
    try:
        data = yaml.load(body)
    except _Refusal as error:
        raise FileError(name, error.line + 1 + above, error.message) from None
    except DuplicateKeyError as error:
        key = _duplicate_key(error)
        first = _first_key_line(body.split("\n"), key, error)
        first = first + 1 + above if first is not None else None
        second = (error.problem_mark.line + 1 if error.problem_mark else 1) + above
        where = f"lines {first} and {second}" if first and first != second else f"line {second}"
        raise FileError(name, second, f"Duplicate key {key} on {where}.") from None
    except MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        raise FileError(name, (mark.line + 1 if mark else 1) + above,
                        _sentence(error.problem or error.context or "")) from None
    except YAMLError as error:
        raise FileError(name, 1 + above, _sentence(str(error))) from None
    except RecursionError:
        raise FileError(name, 1 + above, "This file nests too deeply, or an alias refers to itself.") from None
    except (ValueError, TypeError, AttributeError, LookupError) as error:  # a value Python can't build (2026-02-30)
        lines = str(error).strip().splitlines()
        why = lines[0][:120] if lines else type(error).__name__
        line = getattr(yaml.constructor, "value_line", 0)
        raise FileError(name, line + 1 + above, f"A value in this file can't be read ({why}).") from None
    if data is None:
        data = CommentedMap()
        if all(not line.strip() or line.lstrip().startswith("#") for line in body.split("\n")):
            style.empty = body  # comments and blank lines: written back as they are
    elif not isinstance(data, (CommentedMap, CommentedSeq)):
        return data, style, body, above  # a lone scalar
    else:
        votes = {"mapping": Counter(), "sequence": Counter(), "offset": Counter()}
        _inspect(yaml.constructor.root, data, body.split("\n"), votes, 0, "root")
        style.mapping, style.sequence, style.offset = _indentation(votes)
        style.votes = votes
        _normalize(data)
    _keep(data, _STYLE, style)
    return data, style, body, above


def _first_key_line(lines: list[str], key: str, error: DuplicateKeyError) -> int | None:
    """The line the key was first written on: ruamel names the mapping's first line."""
    start, problem = error.context_mark, error.problem_mark
    if start is None or problem is None:
        return None
    written = re.compile(r"(?:- )?" + re.escape(key) + r"""\s*:|["']""" + re.escape(key) + r"""["']\s*:""")
    for number in range(start.line, problem.line):
        line = lines[number] if number < len(lines) else ""
        if written.match(line, min(problem.column, len(line))) and line[:problem.column].strip(" -") == "":
            return number
    return start.line


def _duplicate_key(error: DuplicateKeyError) -> str:
    # ruamel's problem reads 'found duplicate key "name" with value "x" (original value: "y")'
    problem = error.problem or ""
    if '"' in problem:
        return problem.split('"')[1]
    return "name"


def dump(data: Any) -> str:
    """The YAML text of `data`. Data from load() comes back the way its file is
    written, line endings included; anything else is written in the template's
    style with "\\n" line endings."""
    style = _kept(data, _STYLE)
    if style is None:
        stream = io.StringIO()
        _yaml().dump(data, stream)
        return stream.getvalue()
    text = style.head + _body(data, style) + style.tail
    if style.newline != "\n":
        text = text.replace("\n", style.newline)
    return style.bom + text


def newline(data: Any) -> str:
    """The line ending of the file `data` was loaded from ("\\r\\n" or "\\n"),
    which dump() writes."""
    style = _kept(data, _STYLE)
    return style.newline if style is not None else "\n"


def sha(text: str) -> str:
    """The sha256 of the text's UTF-8 bytes, as hex: a file's base hash."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _body(data: Any, style: _Style) -> str:
    """The text of the data alone, with "\\n" line endings (no head, no tail)."""
    if style.empty is not None and not data:
        return style.empty
    stream = io.StringIO()
    _yaml(style).dump(data, stream)
    text = stream.getvalue()
    if style.empty:  # comment lines of a file that had no data yet, then the new data
        text = style.empty + ("" if style.empty.endswith("\n") else "\n") + text
    if not style.final_newline and text.endswith("\n") and not _ends_in_block_scalar(data):
        text = text[:-1]
    return text


def _ends_in_block_scalar(data: Any) -> bool:
    """Whether the data's last line is a line of a | or > scalar, whose value
    keeps that line's line break."""
    if not _is_block(data):
        return False
    entry, position, value = _slot(data, _last(data))
    return entry[position] is None and _block_scalar(value)


def _one_newline(text: str, style: _Style, name: str) -> str:
    """The text with "\\n" line endings; the file's own one goes on `style`. YAML
    reads "\\r\\n", "\\r" and "\\n" as line breaks, so a file mixing them is refused."""
    if "\r" not in text:
        return text
    endings = re.findall(r"\r\n|\r|\n", text)
    for line, ending in enumerate(endings, 1):
        if ending != endings[0]:
            raise FileError(name, line, "This file mixes Windows and Unix line endings, so ml can't edit it "
                            "safely without changing lines it doesn't touch. Save it with one kind first.")
    style.newline = endings[0]
    return text.replace(endings[0], "\n")


def _frame(text: str) -> tuple[str, str, str]:
    """(the comment lines and the "---" line above the data, the data, a "..."
    line and what follows it). ruamel drops a "---" and the comments above it,
    and a "...", so they are kept as text."""
    lines = text.split("\n")
    lines = [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    head = 0
    for index, line in enumerate(lines):
        if _quiet(line):
            continue
        if _marker(line, "---"):
            head = index + 1
        break
    tail = len(lines)
    for index in range(len(lines) - 1, head - 1, -1):
        if _quiet(lines[index]):
            continue
        if _marker(lines[index], "..."):
            tail = index
        break
    return "".join(lines[:head]), "".join(lines[head:tail]), "".join(lines[tail:])


def _quiet(line: str) -> bool:
    """A blank line or a comment line."""
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def _marker(line: str, marker: str) -> bool:
    """A "---" or "..." line, with at most a comment after it."""
    rest = line.rstrip("\n")
    if not rest.startswith(marker):
        return False
    rest = rest[len(marker):]
    return not rest.strip() or (rest[0] in " \t" and rest.strip().startswith("#"))


def _refuse(name: str, expected: str, written: str, style: _Style, above: int) -> None:
    """Raises the FileError for a file load() can't give back unchanged, at the
    first line that would change."""
    old_lines, new_lines = expected.split("\n"), written.split("\n")
    index = next((i for i, (old, new) in enumerate(zip(old_lines, new_lines)) if old != new),
                 min(len(old_lines), len(new_lines)))
    old = old_lines[index] if index < len(old_lines) else None
    new = new_lines[index] if index < len(new_lines) else None
    number = index + 1 + above
    mixed = dict.fromkeys("mappings" if kind == "mapping" else "lists"
                          for kind in ("mapping", "sequence", "offset") if len(style.votes.get(kind, ())) > 1)
    if old is not None and new is not None and old.rstrip(" \t") == new:
        why = f"line {number} has spaces at the end. Remove them"
    elif new is None:
        why = f"ml would leave out line {number}"
    elif mixed:
        why = (f"it indents its {' and '.join(mixed)} in more than one way, and ml would write line {number} "
               f"as `{_short(new)}`. Indent them all one way")
    else:
        why = f"ml would write line {number} as `{_short(new)}`. Write it that way"
    raise FileError(name, number, f"ml can't edit this file safely: {why}, or make the change by hand.")


def _short(line: str) -> str:
    return line if len(line) <= 60 else line[:59] + "…"


# ---- what load() reads from the nodes -----------------------------------------------------


def _inspect(node: Any, data: Any, lines: list[str], votes: dict, indent: int, parent: str | None) -> None:
    """Keeps how null and booleans are spelled; counts how far each block is
    indented from the one that holds it.

    The counts follow ruamel's emitter: a list held by a mapping key starts at the
    key's column (its dash is `offset` further), a nested mapping or a | or > value
    is `mapping` from its parent's keys, and a list item's mapping or | or > text
    is `sequence` from the list."""
    if isinstance(node, ScalarNode):
        if node.style in ("|", ">") and parent in ("map", "seq"):
            column = _block_scalar_column(node, lines, indent)
            if column is not None:
                votes["mapping" if parent == "map" else "sequence"][column - indent] += 1
        return
    block = node.flow_style is False
    column = node.start_mark.column
    if isinstance(node, MappingNode) and isinstance(data, CommentedMap):
        if block and parent in ("map", "seq"):
            votes["mapping" if parent == "map" else "sequence"][column - indent] += 1
        spelling = {}
        for (_, value_node), (key, value) in zip(node.value, data.items()):
            if isinstance(value_node, ScalarNode) and _spelled(value_node, value):
                spelling[key] = value_node.value
            _inspect(value_node, value, lines, votes, column, "map" if block else None)
        if spelling:
            _keep(data, _SPELLING, spelling)
    elif isinstance(node, SequenceNode) and isinstance(data, CommentedSeq):
        child = None
        if block and parent in ("map", "root"):
            votes["offset"][column - indent] += 1
            child = "seq"
        spelling = {}
        for index, (item_node, item) in enumerate(zip(node.value, data)):
            if isinstance(item_node, ScalarNode) and _spelled(item_node, item):
                spelling[index] = item_node.value
            _inspect(item_node, item, lines, votes, indent, child)
        if spelling:
            _keep(data, _SPELLING, spelling)


def _block_scalar_column(node: ScalarNode, lines: list[str], indent: int) -> int | None:
    """The column of a | or > scalar's text: its first line that isn't empty."""
    header = lines[node.start_mark.line] if node.start_mark.line < len(lines) else ""
    if any(character.isdigit() for character in header[node.start_mark.column:].split("#")[0]):
        return None  # an explicit indentation (|2) says it itself
    for line in lines[node.start_mark.line + 1:node.end_mark.line + 1]:
        if line.strip():
            column = len(line) - len(line.lstrip(" "))
            return column if column > indent else None  # (an empty scalar: that is the next key)
    return None


def _spelled(node: ScalarNode, value: Any) -> bool:
    """A plain null or boolean spelled other than ruamel writes it."""
    if node.style:
        return False
    return (value is None and node.value in _NULLS) or (type(value) is bool and node.value not in ("true", "false"))


def _indentation(votes: dict) -> tuple[int, int, int]:
    """(mapping, sequence, offset): what most of the file does; what it doesn't show
    follows from what it does, else the template's 2, 4, 2."""
    mapping, sequence, offset = (votes[kind].most_common(1)[0][0] if votes[kind] else None
                                 for kind in ("mapping", "sequence", "offset"))
    if offset is None:
        offset = sequence - 2 if sequence is not None and sequence >= 2 else mapping if mapping else 2
    if sequence is None:
        sequence = offset + 2
    if mapping is None:
        mapping = offset if offset >= 2 else 2
    return mapping, sequence, offset


def _normalize(data: Any) -> None:
    """After a line that ends in a flow collection ([a] or {a: 1}), ruamel keeps
    the next lines as comments before the next key or item, or at the end of the
    list or mapping. This moves them to the one place the edits read: the text
    after the last scalar above them. ruamel writes them the same from there."""
    if not _is_block(data):
        return
    keys = list(data.keys()) if isinstance(data, CommentedMap) else list(range(len(data)))
    for key in keys:
        _normalize(data[key])
        if isinstance(data, CommentedMap) and isinstance(data[key], CommentedSeq) and _is_block(data[key]):
            _unbundle(data, key)
    # (where the text goes, its token): ruamel's choice, which is the key or item after
    # the lines, or the end; but around a value that is empty ("key:" or "-" alone)
    # it can pick a later one, so the lines' own numbers decide where they go
    loose = []
    for previous, key in zip(keys, keys[1:]):
        entry = data.ca.items.get(key)
        if entry and len(entry) > 1 and entry[1]:
            loose += [(previous, token) for token in entry[1] if token is not None]
            entry[1] = None
            if not any(entry):
                del data.ca.items[key]
    loose += [(keys[-1], token) for token in data.ca.end or [] if token is not None]
    data.ca.end = []
    lines = {key: (data.lc.data or {}).get(key, [None])[0] for key in keys}
    groups: list[tuple[Any, list]] = []
    for fallback, token in loose:
        line = getattr(token.start_mark, "line", None)
        above = [key for key in keys if lines[key] is not None and line is not None and lines[key] < line]
        target = above[-1] if above else fallback
        if groups and groups[-1][0] == target:
            groups[-1][1].append(token)
        else:
            groups.append((target, [token]))
    for target, tokens in groups:
        _append(data, target, _tokens_text(tokens))


def _unbundle(mapping: CommentedMap, key: Any) -> None:
    """After "key:   # comment", ruamel keeps the lines down to the list's first
    item in that comment's token; they go to the lines above the item (shared by
    the list and the mapping entry), which move_block() moves with it."""
    entry = mapping.ca.items.get(key)
    if not entry or len(entry) < 3 or entry[2] is None:
        return
    seq, token = mapping[key], entry[2]
    first, _, rest = token.value.partition("\n")
    if not first.strip() or not rest or _written(_pre_tokens(seq)):
        return
    line = CommentToken(first + "\n", CommentMark(token.column), None)
    tokens = _text_tokens(rest)
    while len(entry) < 4:
        entry.append(None)
    entry[2] = line
    if isinstance(entry[3], list):
        entry[3][:] = tokens
    else:
        entry[3] = tokens
    seq.ca.comment = [line, entry[3]]


def _append(container: CommentedMap | CommentedSeq, key: Any, text: str) -> None:
    current, column = _take(container, key)
    _put(container, key, (current or "\n") + text, column)


# ---- where ruamel keeps the text after a node ---------------------------------------------
#
# The text after a block (the end of its last line, the blank lines after it, and
# the comment lines above the next block) is one CommentToken, kept on the block's
# deepest last scalar: a mapping keeps it at ca.items[key][2], a list at
# ca.items[index][0]. A flow container ([a, b] or {a: 1}) is one line, so the text
# after it sits on the key or index that holds it. A | or > scalar ends its own
# last line, so its token holds only the lines after it; _take() and _put() add and
# remove that line break, and everything else sees one form: "rest of the last
# line" + "\n" + the lines after it.


def _is_block(value: Any) -> bool:
    if not isinstance(value, (CommentedMap, CommentedSeq)) or len(value) == 0:
        return False
    return not value.fa.flow_style()


def _block_scalar(value: Any) -> bool:
    return isinstance(value, (LiteralScalarString, FoldedScalarString))


def _slot(container: CommentedMap | CommentedSeq, key: Any) -> tuple[list, int, Any]:
    """The comment entry and position holding the text after container[key], and
    the value whose line it ends."""
    value = container[key]
    if _is_block(value):
        return _slot(value, _last(value))
    entry = container.ca.items.setdefault(key, [None, None, None, None])
    while len(entry) < 4:
        entry.append(None)
    position = 2 if isinstance(container, CommentedMap) else 0
    if isinstance(value, (CommentedMap, CommentedSeq)) and value.ca.comment and value.ca.comment[0] is not None:
        # a flow container can hold the same token itself; keep it in one place
        if entry[position] is None:
            entry[position] = value.ca.comment[0]
        value.ca.comment[0] = None
    return entry, position, value


def _last(container: CommentedMap | CommentedSeq) -> Any:
    return list(container.keys())[-1] if isinstance(container, CommentedMap) else len(container) - 1


def _take(container: CommentedMap | CommentedSeq, key: Any) -> tuple[str, int]:
    """Removes and returns the text after container[key], with its token's column."""
    text, column = _peek(container, key), _column(container, key)
    entry, position, _ = _slot(container, key)
    entry[position] = None
    return text, column


def _peek(container: CommentedMap | CommentedSeq, key: Any) -> str:
    entry, position, value = _slot(container, key)
    token = entry[position]
    if token is None:
        return ""
    if not _block_scalar(value):
        return token.value
    # a comment line right below the scalar keeps its indentation as the token's column
    return "\n" + (" " * token.column + token.value if token.value.startswith("#") else token.value)


def _column(container: CommentedMap | CommentedSeq, key: Any) -> int:
    """The column of the comment on container[key]'s last line, if it has one."""
    entry, position, value = _slot(container, key)
    token = entry[position]
    return 0 if token is None or _block_scalar(value) else token.column


def _put(container: CommentedMap | CommentedSeq, key: Any, text: str, column: int = 0) -> None:
    entry, position, value = _slot(container, key)
    if _block_scalar(value):
        # the scalar ends its own line: what was on the line goes, and the lines after
        # it carry their own indentation; blank lines right after a scalar that keeps
        # its final line breaks (|+) would join it
        text, column = text.partition("\n")[2], 0
        if value.endswith("\n") and (len(value) == 1 or value[-2] == "\n"):
            text = text.lstrip("\n")
    elif text == "\n":
        text = ""
    entry[position] = CommentToken(text, CommentMark(column), None) if text else None


def _split(text: str) -> tuple[str, str, str]:
    """(the rest of the last line, the lines after it, the comment lines directly
    above the next node). The last line keeps its own comment; the comment lines
    directly above the next node have no blank line between them and it."""
    if not text:
        return "", "", ""
    first, newline, rest = text.partition("\n")
    if not newline:
        return first, "", ""
    lines = rest.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the text ends with a newline
    above: list[str] = []
    while lines and lines[-1].strip().startswith("#"):
        above.insert(0, lines.pop())
    middle = "".join(line + "\n" for line in lines)
    return first, middle, "".join(line + "\n" for line in above)


def _join(first: str, middle: str, above: str) -> str:
    return first + "\n" + middle + above


def _tokens_text(tokens: list | None) -> str:
    """The text of the comment tokens above a list's first item, each line with
    its own indentation."""
    text = ""
    for token in tokens or []:
        if token is None:
            continue
        value = token.value
        if value.lstrip("\n").startswith("#"):
            blank = len(value) - len(value.lstrip("\n"))
            value = "\n" * blank + " " * token.column + value.lstrip("\n")
        text += value
    return text


def _text_tokens(text: str) -> list[CommentToken]:
    tokens = []
    for line in text.split("\n")[:-1] if text.endswith("\n") else text.split("\n"):
        stripped = line.lstrip(" ")
        column = len(line) - len(stripped)
        tokens.append(CommentToken(stripped + "\n" if stripped else "\n", CommentMark(column), None))
    return tokens


def _pre_tokens(seq: CommentedSeq) -> list | None:
    comment = seq.ca.comment
    return comment[1] if comment and len(comment) > 1 else None


def _set_pre(seq: CommentedSeq, text: str) -> None:
    """Sets the comment lines above a list's first item. The list object ruamel
    shares with the parent mapping is changed in place, so both see it; the
    representer writes a new one the parent doesn't have, and none for an empty one."""
    tokens = _text_tokens(text) if text else []
    existing = _pre_tokens(seq)
    if existing is not None:
        existing[:] = tokens
    elif tokens:
        seq.ca.comment = [seq.ca.comment[0] if seq.ca.comment else None, tokens]


# ---- the two edits ---------------------------------------------------------------------


def set_in(data: Any, path: Sequence[str | int], value: Any, order: Sequence[str] | None = None) -> None:
    """Sets data[path[0]][path[1]]… to `value`, changing as little as it can.

    Missing mappings on the way are made (a null one is replaced). A new key goes
    after the mapping's last key and before the blank line and comment lines that
    follow it; with `order` (one of KEY_ORDERS, the kind of the mapping that gets
    the key), it goes where `ml format` puts it instead: before the first key that
    comes after it, with the comment lines above that key staying above it. An
    index equal to a list's length appends. Comments stay where they were:
    replacing a value keeps the comment on its line (a | or > value ends the line
    itself, so a comment on the line goes with the old value), and the text after a
    replaced block stays after the new value."""
    if not path:
        raise ValueError("set_in needs a path.")
    node = data
    for depth, key in enumerate(path[:-1]):
        child = _get(node, key)
        if child is None:
            _assign(node, key, CommentedMap())
            child = _get(node, key)
        if not isinstance(child, (CommentedMap, CommentedSeq)):
            shown = ".".join(str(part) for part in path[: depth + 1])
            raise TypeError(f"{shown} holds a {type(child).__name__}, not a mapping or a list.")
        node = child
    _assign(node, path[-1], value, order)


def _get(node: Any, key: str | int) -> Any:
    if isinstance(node, CommentedSeq):
        if not isinstance(key, int):
            raise TypeError(f"A list is indexed by a number, not {key!r}.")
        return node[key] if -len(node) <= key < len(node) else None
    if not isinstance(node, CommentedMap):
        raise TypeError(f"Can't look up {key!r} in a {type(node).__name__}.")
    return node.get(key)


def _commented(value: Any) -> Any:
    """Plain dicts and lists as ruamel's types, so their comments have a place."""
    if isinstance(value, CommentedBase):
        return value
    if isinstance(value, dict):
        result = CommentedMap()
        for key, item in value.items():
            result[key] = _commented(item)
        return result
    if isinstance(value, (list, tuple)):
        return CommentedSeq(_commented(item) for item in value)
    return value


def _assign(node: CommentedMap | CommentedSeq, key: str | int, value: Any, order: Sequence[str] | None = None) -> None:
    value = _commented(value)
    if isinstance(node, CommentedSeq):
        if not isinstance(key, int):
            raise TypeError(f"A list is indexed by a number, not {key!r}.")
        if key == len(node):  # append: before the text after the list's last item, which stays at the end
            if not node:
                node.append(value)
                return
            text, column = _take(node, len(node) - 1)
            first, middle, above = _split(text)
            gap = _split(_peek(node, len(node) - 2))[1] if len(node) > 1 else ""  # as between the last two
            node.append(value)
            _put(node, len(node) - 2, first + "\n" + gap if first or gap else "", column)
            if middle or above:
                _put(node, len(node) - 1, _join("", middle, above))
            return
        if not -len(node) <= key < len(node):
            raise IndexError(f"There is no item {key} in a list of {len(node)}.")
        key = key % len(node)
        _replace(node, key, value)
        return
    if key in node:
        _replace(node, key, value)
        return
    if not node:
        node[key] = value
        return
    position = _position(list(node.keys()), key, order) if order else len(node)
    if position < len(node):
        _insert(node, position, key, value)
        return
    last = _last(node)
    text, column = _take(node, last)
    first, middle, above = _split(text)
    node[key] = value
    _put(node, last, first + "\n" if first else "", column)
    if middle or above:
        _put(node, key, _join("", middle, above))


def _position(keys: list, key: str, order: Sequence[str]) -> int:
    """Where `ml format` puts a new key among `keys`: before the first key that comes
    after it in `order` (keys `order` doesn't list come after every listed one)."""
    if key not in order:
        return len(keys)  # an unlisted key goes after everything, in the order written
    rank = order.index(key)
    for index, existing in enumerate(keys):
        if existing not in order or order.index(existing) > rank:
            return index
    return len(keys)


def _insert(node: CommentedMap, position: int, key: str, value: Any) -> None:
    """Puts a new key before the key at `position`. The comment lines and blank
    lines above that key stay above it, so they go after the new value."""
    if position == 0:
        node.insert(0, key, value)
        return
    before = list(node.keys())[position - 1]
    text, column = _take(node, before)
    first, middle, above = _split(text)
    node.insert(position, key, value)
    _put(node, before, first + "\n" if first else "", column)
    if middle or above:
        _put(node, key, _join("", middle, above))


def _replace(node: CommentedMap | CommentedSeq, key: str | int, value: Any) -> None:
    """The text after the old value (its line's comment, the lines after it) goes
    after the new one."""
    text, column = _take(node, key)
    node[key] = value
    if text:
        _put(node, key, text, column)


def _take_pre_item(container: CommentedMap | CommentedSeq, key: Any) -> str:
    """Removes and returns the comment lines ruamel keeps on a list or mapping
    itself, just before item or key `key` (it does that after a line that ends in
    a flow collection)."""
    entry = container.ca.items.get(key)
    if not entry or len(entry) < 2 or not entry[1]:
        return ""
    text = _tokens_text(entry[1])
    entry[1] = None
    if not any(entry):
        del container.ca.items[key]
    return text


def move_block(seq: CommentedSeq, src: int, dst: int) -> None:
    """Moves seq[src] to position dst, together with the comment lines directly
    above it. Blank lines and comment lines separated from a block by a blank
    line stay where they are; the text after the list's last item stays at the
    end of the list."""
    count = len(seq)
    if not -count <= src < count or not -count <= dst < count:
        raise IndexError(f"Can't move item {src} to {dst} in a list of {count}.")
    src, dst = src % count, dst % count
    if src == dst:
        return
    order = list(range(count))
    order.insert(dst, order.pop(src))
    spelling = _kept(seq, _SPELLING)
    if spelling:  # ~ and True travel with their item
        _keep(seq, _SPELLING, {position: spelling[index] for position, index in enumerate(order) if index in spelling})
    if seq.fa.flow_style():  # [a, b, c] is one line: only the items move
        list.__setitem__(seq, slice(None), [seq[index] for index in order])
        return
    # The text after each item: the rest of its last line, then the lines before the next item.
    firsts, columns, betweens = [], [], []
    for index in range(count):
        text, column = _take(seq, index)
        first, _, rest = text.partition("\n")
        firsts.append(first)
        columns.append(column)
        betweens.append(rest)
    pres = [_take_pre_item(seq, index) for index in range(count)]
    for index in range(1, count):
        betweens[index - 1] += pres[index]
    top, above_first = _split_pre(_tokens_text(_pre_tokens(seq)) + pres[0])
    above = [above_first]
    gaps = []
    for index in range(count - 1):
        gap, above_next = _split_pre(betweens[index])
        gaps.append(gap)
        above.append(above_next)
    end = betweens[-1]  # after the list's last item: stays at the end
    # list's own setitem: CommentedSeq's would turn a plain string into the quoted kind it replaces
    list.__setitem__(seq, slice(None), [seq[index] for index in order])
    # The gaps stay with the item above them; the new last item gives its gap to the old last one.
    gap_of = {index: gaps[index] for index in range(count - 1)}
    new_last, old_last = order[-1], count - 1
    if new_last != old_last:
        gap_of[old_last] = gap_of.pop(new_last)
    for position, index in enumerate(order):
        first = firsts[index]
        if position == count - 1:
            _put(seq, position, _join(first, end, "") if (first or end) else "", columns[index])
        else:
            _put(seq, position, _join(first, gap_of[index], above[order[position + 1]]), columns[index])
    _set_pre(seq, top + above[order[0]])


def _split_pre(text: str) -> tuple[str, str]:
    """The text above a list's first item, as (what stays at the top, the comment
    lines directly above the item)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    above: list[str] = []
    while lines and lines[-1].strip().startswith("#"):
        above.insert(0, lines.pop())
    return "".join(line + "\n" for line in lines), "".join(line + "\n" for line in above)
