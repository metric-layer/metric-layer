"""Relationships: the semantic layer's tables and joins, read from the build and
written into dbt's YAML from the Relationships page (contract Part 11, D15; track PD6).

GET /relationships draws the map from catalog.json's models (D25.3): each semantic
model's table, entities, dimensions and metrics; the links between them (a foreign
entity joins the model whose primary entity has its name: many to one); and the
tables that aren't in the semantic layer yet. map(ws) is public: Generate's marts
(CC5) read it too.

A change is one of three kinds (D15.4):

    {"kind": "link", "from": {"model": "fct_orders", "column": "customer_id"},
     "to": {"model": "dim_customers", "column": "customer_id"}, "entity": "customer",
     "addSemanticModel": {"name": "customers", "dimensions": [{"column": "country", "label": "Country"}]}}
    {"kind": "dimensions", "model": "dim_channels", "add": [{"column": "region", "label": "Region"}],
     "remove": [], "addSemanticModel": {"name": "channels", "entity": "channel", "key": "channel_id"}}
    {"kind": "unlink", "from": {"model": "fct_orders", "column": "customer_id"}}

(`addSemanticModel` on a dimensions change is how the page's Add a table says which
column is the table's key.) POST /relationships/check runs two fixed queries for a
link: is the column it points to unique, and how many rows have no match.
/preview gives each file's diff and base hash; /apply (ml dev only) writes the
files, refusing one that changed since its preview. /suggestions finds likely
links by name and data, within 20 queries and 30 seconds.

What ml writes (D15.2): each file is read with files.load_yaml first (anchors and
aliases refused, 100 KB at most), then edited through yamlio, Part 12's one YAML
writer: comments, order, flow style and line endings stay, the diff shows only the
change, and the output passes `ml format --check` when the file did. A model with
no YAML entry gets one in the file that describes its neighbours, or a new
_<model>.yml next to its SQL. Names follow dbt's rules, and labels are plain text
(rule 22): dbt renders Jinja inside YAML properties. ml never runs dbt from here:
the next build makes the change true.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Callable, Iterable, Iterator, Sequence

import yaml
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import SingleQuotedScalarString

from . import oscompat, yamlio
from .files import ALIASES_REFUSED, LINE_BREAKS, FileError, ProjectError, load_yaml

if TYPE_CHECKING:
    from .project import Project

KINDS = ("link", "dimensions", "unlink")
MAX_FILE_BYTES = 100 * 1024  # the cap jobs.yml has (D15.2)
MAX_LABEL = 80
SUFFIXES = ("_id", "_key", "_code", "_name")  # columns a suggestion looks at (D15.3)
SUGGESTION_QUERIES = 20
SUGGESTION_SECONDS = 30.0
CHECK_QUERIES = 2  # what the dialog says a check runs (AR-PD4)
# dbt's rule for semantic names: lowercase letters, digits and _, starting with a
# letter, not ending in _, never __ (that joins an entity to a dimension).
NAME = re.compile(r"^[a-z](?:[a-z0-9_]*[a-z0-9])?\Z")
# A column ml writes into YAML as it is: dbt quotes nothing, so a name with a space
# or a quote would break the SQL dbt writes from it.
PLAIN_COLUMN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
MODEL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,199}\Z")  # a dbt model, seed or snapshot
ALIASES_HERE = ("This file uses YAML anchors or aliases (& and *), so ml can't edit it safely. "
                "Write the values out, or edit it by hand.")
TOO_LARGE = "{file} is over 100 KB, so ml won't edit it. Split it, or edit it by hand."
LABEL_JINJA = "Labels can't contain {{ or {%."
NEXT = "Run ml build to use it."
# What no label may hold besides line breaks: C0 and C1 controls, and the marks that reorder text.
CONTROLS = frozenset(chr(code) for code in (*range(32), *range(0x7F, 0xA0))) | frozenset(
    "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
NUMBER_TYPES = ("int", "integer", "bigint", "smallint", "tinyint", "hugeint", "ubigint", "uinteger", "usmallint",
                "utinyint", "decimal", "numeric", "number", "double", "float", "real")
TEXT_TYPES = ("varchar", "text", "string", "char", "character", "nvarchar", "bpchar")
TIME_TYPES = ("date", "timestamp", "datetime", "timestamptz", "timestamp_ntz", "timestamp_ltz", "timestamp_tz")


class Stale(ProjectError):
    """A file changed since its preview: the page shows the change again (422, with the path)."""

    def __init__(self, path: str):
        super().__init__(f"{path} changed since the preview, so ml didn't save. Look at the change again, then save.")
        self.path = path


# ---- the map (GET /relationships) ------------------------------------------------------------------------------


def map(ws: Any) -> dict:  # noqa: A001 - the contract's name (D15.4)
    """The map the Relationships page draws, from catalog.json's models."""
    from . import catalog

    found = catalog.load(ws)
    models, unmodelled, not_addable = [], [], []
    for model in found.models:
        name = model.get("name")
        if not isinstance(name, str) or not name or _time_spine(model):
            continue
        columns = [dict(column) for column in model.get("columns") or []]
        if model.get("semanticModel"):
            models.append({
                "name": name,
                "semanticModel": model.get("semanticModel"),
                "description": model.get("description") or "",
                "relation": model.get("relation"),
                "sqlFile": model.get("sqlFile"),
                "madeBy": model.get("madeBy"),
                "yamlFile": _yaml_file(model),
                "style": model.get("style") or "models",
                "tableType": model.get("tableType"),
                "rowsAbout": model.get("rowsAbout"),
                "primaryEntity": model.get("primaryEntity"),
                "entities": [dict(entity) for entity in model.get("entities") or []],
                "dimensions": [dict(dimension) for dimension in model.get("dimensions") or []],
                "metrics": list(model.get("metrics") or []),
                "columns": columns,
                "parents": list(model.get("parents") or []),
            })
        elif (model.get("resourceType") or "model") != "model":  # dbt adds only models to the semantic layer
            not_addable.append({"name": name, "resourceType": model.get("resourceType")})
        else:
            unmodelled.append({"name": name, "relation": model.get("relation"), "columns": columns,
                               "sqlFile": model.get("sqlFile"), "yamlFile": model.get("yamlFile"),
                               "resourceType": model.get("resourceType"), "tableType": model.get("tableType"),
                               "role": model.get("role") or catalog.role_of(model.get("resourceType"), model),
                               "rowsAbout": model.get("rowsAbout"), "parents": list(model.get("parents") or [])})
    links, dangling = _links(models)
    return {"models": models, "links": links, "unmodelled": unmodelled, "dangling": dangling,
            "notAddable": not_addable}


def _time_spine(model: dict) -> bool:
    return "time_spine" in str(model.get("name"))


def _yaml_file(model: dict) -> str | None:
    """The file ml edits for a model: its semantic model's file (an older project's
    semantic_models: list can live anywhere), else the model's YAML entry's."""
    return model.get("semanticModelFile") or model.get("yamlFile")


KEY_TYPES = ("primary", "unique", "natural")


def _links(models: list[dict]) -> tuple[list[dict], list[dict]]:
    """Each foreign entity joined to the model whose key has its name (many to one),
    and keys two models share (one to one); foreign entities nothing has as a key
    are `dangling`."""
    keys: dict[str, list[tuple[dict, dict]]] = {}
    for model in models:
        for entity in model["entities"]:
            if entity.get("type") in KEY_TYPES:
                keys.setdefault(str(entity.get("name")), []).append((model, entity))
    links, dangling, pairs = [], [], set()
    for model in models:
        for entity in model["entities"]:
            name, kind = str(entity.get("name")), entity.get("type")
            targets = [(m, e) for m, e in keys.get(name, []) if m is not model]
            if kind == "foreign":
                if not targets:
                    dangling.append({"model": model["name"], "column": entity.get("column"), "entity": name})
                for target, key in targets:
                    links.append({"from": {"model": model["name"], "column": entity.get("column")},
                                  "to": {"model": target["name"], "column": key.get("column")},
                                  "entity": name, "kind": "many_to_one"})
            elif kind in KEY_TYPES:
                for target, key in targets:
                    pair = (name, *sorted((model["name"], target["name"])))
                    if pair in pairs:
                        continue
                    pairs.add(pair)
                    first, second = ((model, entity), (target, key)) if model["name"] <= target["name"] \
                        else ((target, key), (model, entity))
                    links.append({"from": {"model": first[0]["name"], "column": first[1].get("column")},
                                  "to": {"model": second[0]["name"], "column": second[1].get("column")},
                                  "entity": name, "kind": "one_to_one"})
    return links, dangling


# ---- a change, checked (rule 22 and dbt's names) ---------------------------------------------------------------


@dataclass(frozen=True)
class Column:
    model: str
    column: str


@dataclass(frozen=True)
class NewDimension:
    column: str
    label: str | None = None
    name: str | None = None  # dbt's name for it, when the page gives one
    time: bool = False  # a date or time column: a time dimension, by day


@dataclass(frozen=True)
class NewModel:
    """A table added to the semantic layer: its semantic model's name, the key
    column and its entity (a link's are its `to` and its entity), and dimensions."""

    name: str
    key: str | None = None
    entity: str | None = None
    dimensions: tuple[NewDimension, ...] = ()


@dataclass(frozen=True)
class Change:
    kind: str
    source: Column | None = None  # link and unlink: "from"
    target: Column | None = None  # link: "to"
    entity: str | None = None
    model: str | None = None  # dimensions
    add: tuple[NewDimension, ...] = ()
    remove: tuple[str, ...] = ()
    new_model: NewModel | None = None

    def models(self) -> list[str]:
        """The models whose YAML the change edits, in order."""
        if self.kind == "dimensions":
            return [str(self.model)]
        names = [self.source.model] if self.source else []
        if self.kind == "link" and self.target and self.target.model not in names:
            names.append(self.target.model)
        return names


def bad(message: str, suggestions: Sequence[str] = ()) -> ProjectError:
    from .dashboard_api import BadRequest

    return BadRequest(message, list(suggestions))


def parse_change(change: Any) -> Change:
    """A change from the page, its shape and every name and label checked. The
    labels' rule (rule 22) is checked here, so apply_to_text checks it wherever it
    runs: in ml dev and in the cloud's proposals."""
    if isinstance(change, Change):
        return change
    if not isinstance(change, dict):
        raise bad('Send a change, like {"kind": "link", "from": …, "to": …}.')
    kind = change.get("kind")
    if kind not in KINDS:
        raise bad("A change's kind is link, dimensions or unlink.")
    new_model = _new_model(change.get("addSemanticModel"))
    if kind == "dimensions":
        model = _model_name(change.get("model"), "model")
        add = tuple(_new_dimension(item) for item in _list(change.get("add"), "add"))
        remove = tuple(_removed(item) for item in _list(change.get("remove"), "remove"))
        if not add and not remove and new_model is None:
            raise bad("Say which dimensions to add or remove.")
        return Change("dimensions", model=model, add=add, remove=remove, new_model=new_model)
    source = _column(change.get("from"), "from")
    if kind == "unlink":
        return Change("unlink", source=source)
    target = _column(change.get("to"), "to")
    if source == target:
        raise bad("A column can't link to itself.")
    entity = change.get("entity")
    if entity is not None:
        entity = _name(entity, "an entity")
    return Change("link", source=source, target=target, entity=entity, new_model=new_model)


def _list(value: Any, key: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise bad(f"{key} is a list.")
    return value


def _text_field(value: Any, key: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 200 or any(c in LINE_BREAKS for c in value):
        raise bad(f"{key} is a name, like fct_orders.")
    return value


def _column(value: Any, key: str) -> Column:
    if not isinstance(value, dict):
        raise bad(f'{key} is a column, like {{"model": "fct_orders", "column": "customer_id"}}.')
    return Column(_model_name(value.get("model"), f"{key}.model"), _text_field(value.get("column"), f"{key}.column"))


def _model_name(value: Any, key: str) -> str:
    """A model's name as dbt allows it, so nothing else ever reaches the YAML (rule 22)."""
    if not isinstance(value, str) or not MODEL_NAME.match(value):
        raise bad(f"{key} is a model's name, like fct_orders.")
    return value


def _name(value: Any, what: str) -> str:
    if not isinstance(value, str) or not NAME.match(value) or "__" in value or len(value) > 250:
        shown = str(value)[:60]
        raise bad(f"{shown} can't be {what}'s name: use lowercase letters, digits and _, starting with a letter, "
                  "without __.")
    return value


def label(value: Any) -> str | None:
    """A label from the page as plain text (rule 22), or None for none. Public so
    the other writers of labels (plans.apply_rows) can use the same rule."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise bad("A label is text.")
    if "{{" in value or "{%" in value or "{#" in value:
        raise bad(LABEL_JINJA)
    if any(c in LINE_BREAKS for c in value):
        raise bad("A label is one line.")
    if any(c in CONTROLS for c in value):
        raise bad("A label is plain text: it can't hold control characters.")
    if len(value) > MAX_LABEL:
        raise bad(f"Labels are at most {MAX_LABEL} characters.")
    return value.strip()


def _new_dimension(item: Any) -> NewDimension:
    if isinstance(item, str):
        item = {"column": item}
    if not isinstance(item, dict):
        raise bad('A dimension is {"column": "country", "label": "Country"}.')
    name = item.get("name")
    if item.get("type") not in (None, "categorical", "time"):
        raise bad("A dimension's type is categorical or time.")
    return NewDimension(_text_field(item.get("column"), "column"), label(item.get("label")),
                        _name(name, "a dimension") if name is not None else None, item.get("type") == "time")


def _removed(item: Any) -> str:
    if isinstance(item, dict):
        item = item.get("column")
    return _text_field(item, "remove")


def _new_model(value: Any) -> NewModel | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise bad('addSemanticModel is {"name": "customers", "dimensions": […]}.')
    key, entity = value.get("key"), value.get("entity")
    return NewModel(_name(value.get("name"), "a semantic model"),
                    _text_field(key, "addSemanticModel.key") if key is not None else None,
                    _name(entity, "an entity") if entity is not None else None,
                    tuple(_new_dimension(item) for item in _list(value.get("dimensions"), "dimensions")))


# ---- reading a file safely (D15.2) -----------------------------------------------------------------------------


def checked(text: str, name: str) -> None:
    """Refuses a file over 100 KB, or one with YAML anchors or aliases, before
    ruamel reads it: a walk over ruamel's preserved aliases could grow without end."""
    if len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise ProjectError(TOO_LARGE.format(file=name))
    try:
        load_yaml(text, name)
    except FileError as error:
        if error.message == ALIASES_REFUSED:
            raise FileError(name, error.line, ALIASES_HERE) from None
        raise


def read_file(path: Path, name: str) -> str:
    """A project file's text as it is on disk (line endings kept), checked."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ProjectError(TOO_LARGE.format(file=name))
        data = path.read_bytes()
    except OSError as error:
        raise ProjectError(f"{name} can't be read: {error.strerror or error}.") from None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ProjectError(f"{name} isn't UTF-8 text, so ml won't edit it.") from None
    checked(text, name)
    return text


# ---- the YAML edits (pure) ---------------------------------------------------------------------------------------


def apply_to_text(yaml_text: str, change: Any, style: str | None = None, *, only: Iterable[str] | None = None,
                  create: Iterable[str] = (), name: str = "This file") -> str:
    """The file's text with the change made: pure, so the cloud runs it on the file
    it reads from GitHub. `style` ("models" or "semantic_models") is how a semantic
    model new to this file is written; None reads it from the file. `only` names the
    change's models this file describes (None: all of them), and `create` those of
    them that get a new entry here. Everything else in the file stays as it was,
    byte for byte, line endings included."""
    parsed = parse_change(change)
    checked(yaml_text, name)
    data = yamlio.load(yaml_text, name)
    if data is None:
        data = CommentedMap()
    if not isinstance(data, CommentedMap):
        raise FileError(name, 1, "This file isn't a mapping of dbt properties, so ml can't edit it.")
    wanted = parsed.models() if only is None else [m for m in parsed.models() if m in set(only)]
    if not wanted:
        raise ProjectError(f"{name} describes none of the models this change edits.")
    new = set(create)
    style = style or _file_style(data)
    entries = {}
    for model in wanted:
        entry = _entry(data, model)
        if entry is None:
            if model not in new:
                raise ProjectError(f"{name} no longer describes {model}. Run ml build, then try again.")
            # an older project's new semantic model is a semantic_models: item, with no models: entry
            entry = Entry(model, legacy=True) if style == "semantic_models" else _new_entry(data, model)
        entries[model] = entry
    for model, entry in entries.items():
        _edit(parsed, model, entry, data, style, name)
    return yamlio.dump(data)


def _file_style(data: CommentedMap) -> str:
    return "semantic_models" if isinstance(data.get("semantic_models"), list) and not any(
        isinstance(item, dict) and item.get("semantic_model") for item in data.get("models") or []) else "models"


_REF = re.compile(r"""ref\(\s*['"]([^'"]+)['"](?:\s*,\s*['"]([^'"]+)['"])?""")  # ref('model'), ref('package', 'model')


@dataclass
class Entry:
    """Where a model's semantics are in one file: its models: item (new style) and,
    in an older project, its semantic_models: item."""

    model: str
    item: CommentedMap | None = None  # models: - name: <model>
    semantic: CommentedMap | None = None  # semantic_models: - model: ref('<model>')
    legacy: bool = False

    @property
    def has_semantics(self) -> bool:
        if self.legacy:
            return self.semantic is not None
        value = self.item.get("semantic_model") if self.item is not None else None
        return bool(value) and not (isinstance(value, dict) and value.get("enabled") is False)


def _entry(data: CommentedMap, model: str) -> Entry | None:
    for item in data.get("semantic_models") or []:
        if isinstance(item, CommentedMap) and isinstance(item.get("model"), str):
            found = _REF.search(item["model"])
            if found and (found.group(2) or found.group(1)) == model:
                return Entry(model, _model_item(data, model), item, legacy=True)
    item = _model_item(data, model)
    return Entry(model, item) if item is not None else None


def _model_item(data: CommentedMap, model: str) -> CommentedMap | None:
    for item in data.get("models") or []:
        if isinstance(item, CommentedMap) and item.get("name") == model:
            return item
    return None


def _new_entry(data: CommentedMap, model: str) -> Entry:
    """A models: item for a model the file doesn't describe yet, at the list's end
    (version: 2 first in a new file)."""
    if not data:
        yamlio.set_in(data, ["version"], 2)
    item = CommentedMap([("name", _scalar(model))])
    models = data.get("models")
    if isinstance(models, CommentedSeq):
        yamlio.set_in(data, ["models", len(models)], item)
    else:
        yamlio.set_in(data, ["models"], CommentedSeq([item]))
    return Entry(model, _model_item(data, model))


def _edit(change: Change, model: str, entry: Entry, data: CommentedMap, style: str, name: str) -> None:
    if change.kind == "unlink":
        _drop_entity(entry, change.source.column, name)
        return
    if change.kind == "dimensions":
        if change.new_model is not None and not entry.has_semantics:
            key = change.new_model.key
            if key is None or change.new_model.entity is None:
                raise bad("Adding a table needs its key column and the entity's name.")
            _add_semantic_model(entry, data, style, change.new_model.name, key, change.new_model.entity, name)
        elif not entry.has_semantics:
            raise ProjectError(f"{model} isn't in the semantic layer yet. Add it as a table first.")
        for dimension in change.add:
            _add_dimension(entry, dimension, name)
        for column in change.remove:
            _drop_dimension(entry, column, name)
        return
    # a link: the side or sides this file describes
    if model == change.target.model:
        if not entry.has_semantics:
            new = change.new_model or NewModel(_semantic_name(model))
            _add_semantic_model(entry, data, style, new.name, change.target.column, change.entity, name)
            for dimension in new.dimensions:
                _add_dimension(entry, dimension, name)
        elif _entity_at(entry, change.target.column) is None:
            kind = "unique" if _primary(entry) else "primary"
            _set_entity(entry, change.target.column, change.entity, kind)
        else:
            found = _entity_at(entry, change.target.column)
            if change.entity and found["name"] != change.entity:
                raise bad(f"{model}.{change.target.column} is already the {found['name']} entity, so the link "
                          f"uses that name.", [found["name"]])
    if model == change.source.model:
        if not entry.has_semantics:
            raise ProjectError(f"{model} isn't in the semantic layer yet. Add it as a table first.")
        found = _entity_at(entry, change.source.column)
        if found is not None:
            if found["type"] == "foreign" and found["name"] == change.entity:
                raise ProjectError(f"{model}.{change.source.column} already links to {change.entity}.")
            raise ProjectError(f"{model}.{change.source.column} is already the {found['name']} entity "
                               f"({found['type']}). Remove that link first.")
        twin = next((e for e in _entities(entry) if e["name"] == change.entity), None)
        if twin is not None:  # dbt allows one entity of a name in a semantic model
            raise ProjectError(f"{model} already has the {change.entity} entity ({twin['column']}). A table joins "
                               "another one through one column.")
        _set_entity(entry, change.source.column, change.entity, "foreign")


def _semantic_name(model: str) -> str:
    """A semantic model's name from its model's: dim_customers → customers."""
    base = re.sub(r"^(dim|fct|fact|stg|int|mart)_", "", model.lower())
    base = re.sub(r"[^a-z0-9_]+", "_", base).strip("_")
    base = re.sub(r"_+", "_", base)
    return base if base and NAME.match(base) else f"sm_{base or 'table'}"


FLOW_MARKS = re.compile(r"""[,\[\]{}#&*!|>'"%@`?:]""")  # what means something inside {…}


def _scalar(value: str, flow: bool = False) -> Any:
    """A string as dbt's YAML reader (PyYAML, YAML 1.1) will read it back: quoted
    when it would otherwise be read as something else (yes, on, 1e3, null), and
    inside {…} also when it holds a character that means something there
    (Is paid?, :x, a, b)."""
    if flow and (FLOW_MARKS.search(value) or value != value.strip()):
        return SingleQuotedScalarString(value)
    try:
        read = yaml.safe_load(value)
    except yaml.YAMLError:
        read = None
    return value if read == value and isinstance(read, str) else SingleQuotedScalarString(value)


def _flow(*items: tuple[str, Any]) -> CommentedMap:
    mapping = CommentedMap([(key, _scalar(value, flow=True) if isinstance(value, str) else value)
                            for key, value in items])
    mapping.fa.set_flow_style()
    return mapping


def _block(*items: tuple[str, Any]) -> CommentedMap:
    return CommentedMap([(key, _scalar(value) if isinstance(value, str) else value) for key, value in items])


def _like(siblings: Any, *items: tuple[str, Any]) -> CommentedMap:
    """A new list item written the way its siblings are: {flow} or block."""
    flow = isinstance(siblings, CommentedSeq) and len(siblings) and isinstance(siblings[-1], CommentedMap) \
        and siblings[-1].fa.flow_style()
    return _flow(*items) if flow else _block(*items)


def _plain_column(column: str, name: str) -> str:
    """The column's name as ml writes it into YAML: as the warehouse spells it,
    lower case when the warehouse folded it to upper case (Snowflake)."""
    if not PLAIN_COLUMN.match(column):
        raise ProjectError(f"{column} isn't a plain column name, so ml can't write it into {name}. Rename the "
                           "column in the model's SQL (letters, digits and _), or edit the YAML by hand.")
    return column.lower() if column.isupper() else column


def _same(a: Any, b: str) -> bool:
    return isinstance(a, str) and a.lower() == b.lower()


# -- new style: a column's entity: and dimension: keys --


def _columns(entry: Entry) -> CommentedSeq | None:
    columns = entry.item.get("columns") if entry.item is not None else None
    return columns if isinstance(columns, CommentedSeq) else None


def _column_item(entry: Entry, column: str, name: str, make: bool) -> CommentedMap | None:
    columns = _columns(entry)
    for item in columns or []:
        if isinstance(item, CommentedMap) and _same(item.get("name"), column):
            return item
    if not make:
        return None
    if entry.item is None:
        raise ProjectError(f"{name} has no entry for {entry.model} to add the column to.")
    item = CommentedMap([("name", _scalar(_plain_column(column, name)))])
    if columns is None:
        yamlio.set_in(entry.item, ["columns"], CommentedSeq([item]), order=yamlio.KEY_ORDERS["dbt_model"])
    else:
        yamlio.set_in(entry.item, ["columns", len(columns)], item)
    return _column_item(entry, column, name, make=False)


def _entities(entry: Entry) -> list[dict]:
    """The entities this file gives the model: [{"name", "type", "column"}]."""
    found = []
    if entry.legacy:
        for item in (entry.semantic or {}).get("entities") or []:
            if isinstance(item, CommentedMap):
                found.append({"name": str(item.get("name")), "type": str(item.get("type")).lower(),
                              "column": str(item.get("expr") or item.get("name"))})
        return found
    for item in _columns(entry) or []:
        if not isinstance(item, CommentedMap) or item.get("entity") is None:
            continue
        value = item["entity"]
        if isinstance(value, dict):
            found.append({"name": str(value.get("name") or item.get("name")), "type": str(value.get("type")).lower(),
                          "column": str(item.get("name"))})
        else:
            found.append({"name": str(item.get("name")), "type": str(value).lower(), "column": str(item.get("name"))})
    derived = (entry.item.get("derived_semantics") or {}) if entry.item is not None else {}
    for item in derived.get("entities") or [] if isinstance(derived, dict) else []:
        if isinstance(item, dict):
            found.append({"name": str(item.get("name")), "type": str(item.get("type")).lower(),
                          "column": str(item.get("expr") or item.get("name"))})
    return found


def _entity_at(entry: Entry, column: str) -> dict | None:
    return next((e for e in _entities(entry) if _same(e["column"], column)), None)


def _primary(entry: Entry) -> bool:
    if entry.legacy and (entry.semantic or {}).get("primary_entity"):
        return True
    if not entry.legacy and entry.item is not None and entry.item.get("primary_entity"):
        return True
    return any(e["type"] == "primary" for e in _entities(entry))


def _set_entity(entry: Entry, column: str, entity: str | None, kind: str) -> None:
    if entity is None:
        raise bad("Name the link's entity, like customer.")
    if entry.legacy:
        entities = entry.semantic.get("entities")
        written = _plain_column(column, "the file")
        items = [("name", entity), ("type", kind)] + ([("expr", written)] if written != entity else [])
        item = _like(entities, *items)
        if isinstance(entities, CommentedSeq):
            yamlio.set_in(entry.semantic, ["entities", len(entities)], item)
        else:
            yamlio.set_in(entry.semantic, ["entities"], CommentedSeq([item]), order=yamlio.KEY_ORDERS["semantic_model"])
        return
    item = _column_item(entry, column, "the file", make=True)
    yamlio.set_in(item, ["entity"], _flow(("type", kind), ("name", entity)), order=yamlio.KEY_ORDERS["dbt_column"])


def _drop_entity(entry: Entry, column: str, name: str) -> None:
    found = _entity_at(entry, column)
    if found is None or found["type"] != "foreign":
        raise ProjectError(f"{entry.model}.{column} doesn't link to another table in {name}.")
    if entry.legacy:
        entities = entry.semantic["entities"]
        index = next(i for i, item in enumerate(entities) if isinstance(item, CommentedMap)
                     and _same(item.get("expr") or item.get("name"), column) and str(item.get("type")).lower() == "foreign")
        _delete_item(entry.semantic, "entities", index)
        return
    item = _column_item(entry, column, name, make=False)
    if item is None or item.get("entity") is None:  # a derived entity (an expression): the YAML is the place
        raise ProjectError(f"{entry.model}'s {found['name']} entity is an expression in {name}. Edit it there.")
    _delete(item, "entity")


def _add_semantic_model(entry: Entry, data: CommentedMap, style: str, semantic: str, key: str, entity: str | None,
                        name: str) -> None:
    if entity is None:
        raise bad("Name the table's entity, like customer.")
    if style == "semantic_models":
        written = _plain_column(key, name)
        entities = CommentedSeq([_block(("name", entity), ("type", "primary"),
                                        *([("expr", written)] if written != entity else []))])
        item = _block(("name", semantic), ("model", f"ref('{entry.model}')"), ("entities", entities))
        existing = data.get("semantic_models")
        if isinstance(existing, CommentedSeq):
            yamlio.set_in(data, ["semantic_models", len(existing)], item)
        else:
            yamlio.set_in(data, ["semantic_models"], CommentedSeq([item]))
        entry.semantic, entry.legacy = data["semantic_models"][-1], True
        return
    if entry.item is None:
        raise ProjectError(f"{name} has no entry for {entry.model}.")
    existing = entry.item.get("semantic_model")
    if isinstance(existing, CommentedMap):  # {enabled: false, …}: turned on, its other settings kept
        yamlio.set_in(entry.item, ["semantic_model", "enabled"], True)
        if not existing.get("name"):
            yamlio.set_in(entry.item, ["semantic_model", "name"], _scalar(semantic, flow=existing.fa.flow_style()))
    else:
        yamlio.set_in(entry.item, ["semantic_model"], _flow(("enabled", True), ("name", semantic)),
                      order=yamlio.KEY_ORDERS["dbt_model"])
    _set_entity(entry, key, entity, "primary")


def _dimension_at(entry: Entry, column: str) -> tuple[Any, Any] | None:
    """(container, key) of the dimension on `column`, wherever this file keeps it."""
    if entry.legacy:
        dimensions = entry.semantic.get("dimensions")
        for index, item in enumerate(dimensions or []):
            if isinstance(item, CommentedMap) and _same(item.get("expr") or item.get("name"), column):
                return dimensions, index
        return None
    item = _column_item(entry, column, "", make=False)
    if item is not None and item.get("dimension") is not None:
        return item, "dimension"
    derived = entry.item.get("derived_semantics") if entry.item is not None else None
    dimensions = derived.get("dimensions") if isinstance(derived, CommentedMap) else None
    for index, item in enumerate(dimensions or []):
        if isinstance(item, CommentedMap) and _same(item.get("expr") or item.get("name"), column):
            return dimensions, index
    return None


def _add_dimension(entry: Entry, dimension: NewDimension, name: str) -> None:
    if _dimension_at(entry, dimension.column) is not None:
        raise ProjectError(f"{entry.model}.{dimension.column} is a dimension already.")
    written = _plain_column(dimension.column, name)
    dimension_name = dimension.name or written.lower()
    if not NAME.match(dimension_name) or "__" in dimension_name:
        raise bad(f"{written} can't be a dimension's name as it is. Give the dimension a name, like "
                  f"{_semantic_name(written)}.")
    if dimension_name in _dimension_names(entry):  # dbt refuses two dimensions of a name in one semantic model
        raise bad(f"{entry.model} already has a dimension called {dimension_name}. Give this one another name.",
                  [_free(dimension_name, {n: 1 for n in _dimension_names(entry)})])
    time_like = dimension.time
    if entry.legacy:
        dimensions = entry.semantic.get("dimensions")
        items: list[tuple[str, Any]] = [("name", dimension_name)]
        if dimension.label:
            items.append(("label", dimension.label))
        items.append(("type", "time" if time_like else "categorical"))
        if time_like:
            items.append(("type_params", _block(("time_granularity", "day"))))
        if written != dimension_name:
            items.append(("expr", written))
        item = _like(dimensions, *items)
        if isinstance(dimensions, CommentedSeq):
            yamlio.set_in(entry.semantic, ["dimensions", len(dimensions)], item)
        else:
            yamlio.set_in(entry.semantic, ["dimensions"], CommentedSeq([item]), order=yamlio.KEY_ORDERS["semantic_model"])
        return
    item = _column_item(entry, dimension.column, name, make=True)
    if time_like and item.get("granularity") is None:
        yamlio.set_in(item, ["granularity"], "day", order=yamlio.KEY_ORDERS["dbt_column"])
    values: list[tuple[str, Any]] = [("type", "time" if time_like else "categorical")]
    if dimension_name != written:
        values.append(("name", dimension_name))
    if dimension.label:
        values.append(("label", dimension.label))
    yamlio.set_in(item, ["dimension"], _flow(*values), order=yamlio.KEY_ORDERS["dbt_column"])


def _dimension_names(entry: Entry) -> set[str]:
    """The names of the dimensions this file gives the model."""
    if entry.legacy:
        return {str(d.get("name")) for d in (entry.semantic or {}).get("dimensions") or [] if isinstance(d, dict)}
    names = set()
    for item in _columns(entry) or []:
        if isinstance(item, CommentedMap) and item.get("dimension") is not None:
            value = item["dimension"]
            names.add(str(value.get("name") or item.get("name")) if isinstance(value, dict) else str(item.get("name")))
    derived = entry.item.get("derived_semantics") if entry.item is not None else None
    for item in (derived.get("dimensions") or []) if isinstance(derived, dict) else []:
        if isinstance(item, dict):
            names.add(str(item.get("name")))
    return names


def _drop_dimension(entry: Entry, column: str, name: str) -> None:
    found = _dimension_at(entry, column)
    if found is None:
        raise ProjectError(f"{entry.model}.{column} isn't a dimension in {name}.")
    container, key = found
    if not isinstance(container, CommentedSeq):
        _delete(container, key)
        return
    if entry.legacy:
        _delete_item(entry.semantic, "dimensions", key)
        return
    derived = entry.item["derived_semantics"]
    if len(container) == 1 and list(derived.keys()) == ["dimensions"]:  # nothing left in derived_semantics
        _delete(entry.item, "derived_semantics")
        return
    _delete_item(derived, "dimensions", key)


# -- deleting a key or a list item, keeping the text around it --


def _delete(container: CommentedMap, key: str) -> None:
    """Deletes container[key]: its line and the comment lines directly above it go;
    the blank lines and comments after it stay where they were."""
    keys = list(container.keys())
    index = keys.index(key)
    if index == 0:
        raise ProjectError(f"ml can't remove {key}, the first key of its entry. Edit the YAML by hand.")
    text, _ = yamlio._take(container, key)
    _first, middle, above = yamlio._split(text)
    yamlio._take_pre_item(container, key)
    previous = keys[index - 1]
    before, column = yamlio._take(container, previous)
    first = yamlio._split(before)[0]
    del container[key]
    yamlio._put(container, previous, yamlio._join(first, middle, above) if (first or middle or above) else "", column)


def _delete_item(parent: CommentedMap, key: str, index: int) -> None:
    """Deletes parent[key][index], keeping the text around it; the key goes too
    when its list is left empty."""
    seq = parent[key]
    if len(seq) == 1:
        _delete(parent, key)
        return
    text, _ = yamlio._take(seq, index)
    _first, middle, above = yamlio._split(text)
    if index == 0:
        del seq[0]
        pre = yamlio._pre_tokens(seq)
        kept = yamlio._tokens_text(pre) if pre else ""
        # the comment lines above the deleted item go with it; those above the next one stay above it
        yamlio._set_pre(seq, _blank_prefix(kept) + above)
        return
    before, column = yamlio._take(seq, index - 1)
    first = yamlio._split(before)[0]
    del seq[index]
    yamlio._put(seq, index - 1, yamlio._join(first, middle, above) if (first or middle or above) else "", column)


def _blank_prefix(text: str) -> str:
    """The lines of `text` before its last run of comment lines directly above an
    item: what separates the list from what came before it."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    while lines and lines[-1].strip().startswith("#"):
        lines.pop()
    return "".join(line + "\n" for line in lines)


# ---- which files a change edits ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class FileEdit:
    """One file a change writes: its path in the project (with /), the change's
    models it describes, those that get a new entry there, and its style."""

    path: str
    models: tuple[str, ...]
    create: tuple[str, ...] = ()
    style: str = "models"


def plan_files(relationship_map: dict, change: Any) -> list[FileEdit]:
    """The files a change edits, from the map: pure, for the cloud's proposals too."""
    parsed = parse_change(change)
    models = {m["name"]: m for m in relationship_map.get("models") or []}
    tables = {m["name"]: m for m in relationship_map.get("unmodelled") or []}
    everything = {**tables, **models}
    # a new semantic model is written like the table it links to, else like most of the project's
    source_style = (models.get(parsed.source.model) or {}).get("style") if parsed.kind == "link" else None
    style = source_style or _project_style(relationship_map)
    files: dict[str, dict] = {}

    def add(path: str, model: str, create: bool, file_style: str) -> None:
        entry = files.setdefault(path, {"models": [], "create": [], "style": file_style})
        entry["models"].append(model)
        if create:
            entry["create"].append(model)

    for model in parsed.models():
        known = everything.get(model)
        if known is None:
            raise _not_addable(model, relationship_map) or _unknown_model(model, everything)
        # F: a link to a table that has the key already leaves that table's file alone, wherever it is
        if parsed.kind == "link" and model == parsed.target.model and model in models and any(
                _same(e.get("column"), parsed.target.column) and e.get("type") in KEY_TYPES
                for e in models[model].get("entities") or []):
            continue
        if model in models:
            path = models[model].get("yamlFile")
            if not path:
                raise ProjectError(f"ml can't tell which file describes {model}. Run ml build, then try again.")
            add(_editable(path), model, False, models[model].get("style") or "models")
            continue
        # a table not in the semantic layer yet: a link's target, or Add a table
        if parsed.kind == "unlink" or (parsed.kind == "link" and model == parsed.source.model):
            raise ProjectError(f"{model} isn't in the semantic layer yet. Add it as a table first.")
        if parsed.kind == "dimensions" and parsed.new_model is None:
            raise ProjectError(f"{model} isn't in the semantic layer yet. Add it as a table first.")
        if style == "semantic_models":  # a new semantic_models: item, beside the link's other table's
            source = models.get(parsed.source.model) if parsed.kind == "link" else None
            add(_editable((source or {}).get("yamlFile") or known.get("yamlFile") or _neighbour(known, everything)),
                model, True, "semantic_models")
            continue
        if known.get("yamlFile"):
            add(_editable(known["yamlFile"]), model, False, "models")
        else:
            source = models.get(parsed.source.model) if parsed.kind == "link" else None
            add(_neighbour(known, everything, (source or {}).get("yamlFile")), model, True, "models")
    return [FileEdit(path, tuple(e["models"]), tuple(e["create"]), e["style"]) for path, e in files.items()]


def _project_style(relationship_map: dict) -> str:
    styles = Counter(m.get("style") or "models" for m in relationship_map.get("models") or [])
    return "semantic_models" if styles.get("semantic_models", 0) > styles.get("models", 0) else "models"


OWN_MODELS = "ml_generated"  # project.OWN_MODELS
GENERATED = ("predictions", "ingestion", "plans")  # pipeline/models/<these>/: ml writes them at each build


def _editable(path: str) -> str:
    """A file ml may write: a YAML file inside the project, not a part from another
    repository, and not one ml itself writes at each build."""
    if not isinstance(path, str) or not path or ":" in path or "\\" in path:
        raise ProjectError(f"{path} is in another repository, so ml can't edit it here. Edit it there.")
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or pure.suffix not in (".yml", ".yaml"):
        raise ProjectError(f"ml won't write {path}: it isn't a YAML file in this project.")
    if _generated(pure.as_posix()):
        raise ProjectError(f"ml writes {path} at each build, so a change there wouldn't last. Change "
                           f"{pure.parts[2]}/ instead.")
    return pure.as_posix()


def _generated(path: str | None) -> bool:
    parts = PurePosixPath(path or "").parts
    if OWN_MODELS in parts:  # in a dbt project people already had
        return True
    return len(parts) > 3 and parts[0] == "pipeline" and parts[1] == "models" and parts[2] in GENERATED


def _neighbour(model: dict, everything: dict, prefer: str | None = None) -> str:
    """Where a model with no YAML entry gets one (D15.2): the file that already
    describes its neighbours (the models next to its SQL): the link's other table's
    file when it is one of them, else the one describing the most; else a new
    _<model>.yml next to the SQL."""
    sql = model.get("sqlFile")
    if not sql or ":" in str(sql):
        raise ProjectError(f"ml can't tell where {model.get('name')}'s SQL is. Run ml build, then try again.")
    folder = PurePosixPath(sql).parent
    if prefer and PurePosixPath(prefer).parent == folder and not _generated(prefer):
        return _editable(prefer)
    family = set(model.get("parents") or [])  # the tables it's made from, and those made from it, count first
    family |= {name for name, other in everything.items() if model.get("name") in (other.get("parents") or [])}
    counts: Counter = Counter()
    for name, other in everything.items():
        path = other.get("semanticModelFile") or other.get("yamlFile")
        if path and other.get("sqlFile") and PurePosixPath(other["sqlFile"]).parent == folder:
            counts[path] += 100 if name in family else 1
    for path, _ in sorted(counts.items(), key=lambda item: (-item[1], str(item[0]))):
        if PurePosixPath(path).parent == folder and not _generated(path):
            return _editable(path)
    return (folder / f"_{model.get('name')}.yml").as_posix()


def _not_addable(name: str, relationship_map: dict) -> ProjectError | None:
    """A seed or snapshot named in a change: dbt adds only models to the semantic layer."""
    for other in relationship_map.get("notAddable") or []:
        if other.get("name") == name:
            return ProjectError(f"{name} is a {other.get('resourceType') or 'table'}, and dbt adds only models to the "
                                "semantic layer. Make a model that selects from it, then add that.")
    return None


def _unknown_model(name: str, everything: dict) -> ProjectError:
    from .dashboard_api import NotFound
    from .files import suggestion

    return NotFound(f"No model named {name[:60]}.{suggestion(name, list(everything))}")


# ---- checks against the data (POST /relationships/check) ------------------------------------------------------


def _model_and_column(found: Any, ref: Column) -> tuple[dict, dict]:
    from .dashboard_api import NotFound
    from .files import suggestion

    model = found.model(ref.model)
    if model is None or _time_spine(model):
        names = [str(m.get("name")) for m in found.models]
        raise NotFound(f"No model named {ref.model[:60]}.{suggestion(ref.model, names)}")
    columns = model.get("columns") or []
    column = next((c for c in columns if c.get("name") == ref.column), None) \
        or next((c for c in columns if _same(c.get("name"), ref.column)), None)
    if column is None:
        if not columns:
            raise ProjectError(f"ml doesn't know {ref.model}'s columns yet. Run ml build, then try again.")
        names = [str(c.get("name")) for c in columns]
        raise bad(f"{ref.model} has no column {ref.column[:60]}.{suggestion(ref.column, names)}")
    return model, column


def quote(name: str, dialect: str = "duckdb") -> str:
    """A column's name quoted for the warehouse, as catalog.json spells it (Snowflake
    keeps upper case there): quotes inside are doubled."""
    if not isinstance(name, str) or not name or any(c in LINE_BREAKS or c == "\x00" for c in name):
        raise ProjectError(f"{str(name)[:60]!r} isn't a column ml can query.")
    return '"' + name.replace('"', '""') + '"'


def _relation(model: dict) -> str:
    relation = model.get("relation")
    if not isinstance(relation, str) or not relation.strip() or ";" in relation:
        raise ProjectError(f"{model.get('name')} isn't a table or view in the warehouse, so ml can't check it.")
    return relation


def _family(type_name: Any) -> str | None:
    text = str(type_name or "").lower()
    base = re.split(r"[\s(]", text, maxsplit=1)[0]
    if not base:
        return None
    if base in NUMBER_TYPES or base.startswith(("int", "decimal", "numeric", "number")):
        return "number"
    if base in TEXT_TYPES or base.startswith(("varchar", "char", "text", "string")):
        return "text"
    if base in TIME_TYPES or base.startswith("timestamp"):
        return "time"
    if base in ("bool", "boolean"):
        return "boolean"
    return base


def _limits(ws: Any, seconds: float):
    from .warehouse import ServingLimits

    limits = getattr(ws, "limits", None) or ServingLimits()
    timeout = limits.timeout_seconds or 30
    return replace(limits, timeout_seconds=max(1, int(min(timeout, seconds))), max_rows=0)


def _numbers(frame: Any) -> list[int]:
    row = frame.iloc[0].tolist() if len(frame) else []
    return [int(value) if value is not None and value == value else 0 for value in row]


def check(ws: Any, change: Any) -> dict:
    """POST /relationships/check: what a link's data says, in two fixed queries
    with bound names (rule 21: through Warehouse.query, with the serving limits)."""
    from . import catalog

    if isinstance(change, dict) and change.get("from") is None and change.get("to") is not None:
        return check_key(ws, change)
    parsed = _link_of(change)
    found = catalog.load(ws)
    source_model, source = _model_and_column(found, parsed.source)
    target_model, target = _model_and_column(found, parsed.target)
    if source_model is target_model and source is target:
        raise bad("A column can't link to itself.")
    started = time.monotonic()
    dialect = getattr(ws.warehouse, "dialect", "duckdb")
    to_relation, from_relation = _relation(target_model), _relation(source_model)
    k, c = quote(target["name"], dialect), quote(source["name"], dialect)
    families = (_family(source.get("type")), _family(target.get("type")))
    type_match = None in families or families[0] == families[1]
    to_rows, to_values, to_nulls = _numbers(ws.warehouse.query(
        f"select count(*), count(distinct t.{k}), count(*) - count(t.{k}) from {to_relation} t", (),
        _limits(ws, 30)))
    unmatched = None
    if type_match:
        from_rows, from_nulls, unmatched = _numbers(ws.warehouse.query(
            f"select count(*), count(*) - count(f.{c}), (select count(*) from {from_relation} f2 where f2.{c} is not null "
            f"and not exists (select 1 from {to_relation} t where t.{k} = f2.{c})) from {from_relation} f", (),
            _limits(ws, 30)))
    else:
        from_rows, from_nulls = _numbers(ws.warehouse.query(
            f"select count(*), count(*) - count(f.{c}) from {from_relation} f", (), _limits(ws, 30)))
    unique = to_values == to_rows - to_nulls
    entity, kinds, problem, suggested = _entity_for(found, parsed, target_model, target)
    warnings = []
    shown_to, shown_from = f"{target_model['name']}.{target['name']}", f"{source_model['name']}.{source['name']}"
    if not unique:
        warnings.append(f"{shown_to} has {to_rows - to_nulls - to_values:,} repeated values, so it can't be the "
                        "column a link points to.")
    if to_nulls:
        warnings.append(f"{to_nulls:,} {target_model['name']} rows have no {target['name']}.")
    if not type_match:
        warnings.append(f"{shown_from} is {source.get('type')} and {shown_to} is {target.get('type')}, so their "
                        "values can't match.")
    if unmatched:
        warnings.append(f"{unmatched:,} of {from_rows:,} {source_model['name']} rows have no match.")
    summary = (f"{shown_to} is unique ({to_values:,} values)." if unique
               else f"{shown_to} isn't unique ({to_values:,} values in {to_rows - to_nulls:,} rows).")
    if unmatched == 0:
        summary += f" Every {source_model['name']} row with a {source['name']} has a match."
    elif unmatched is not None:
        summary += f" {unmatched:,} of {from_rows:,} {source_model['name']} rows have no match."
    answer = {"toUnique": unique, "toValues": to_values, "toRows": to_rows, "fromRows": from_rows,
              "unmatched": unmatched, "nulls": from_nulls, "toNulls": to_nulls, "typeMatch": type_match, "entity": entity,
              "types": kinds, "newDimensions": _new_dimensions(source_model, target_model, entity, parsed.new_model),
              "warnings": warnings, "summary": summary, "queries": CHECK_QUERIES,
              "ms": int((time.monotonic() - started) * 1000)}
    if problem:  # the dialog shows it under the name; preview and apply refuse the name (400)
        answer.update(entityProblem=problem, suggestions=suggested)
    return answer


def check_key(ws: Any, change: dict) -> dict:
    """POST /relationships/check with `to` alone: Add a table's key, in one query
    (is the column unique), with the entity's name the same way a link's is."""
    from . import catalog

    if not isinstance(change, dict):
        raise bad('Send {"to": {"model": …, "column": …}}.')
    target_ref = _column(change.get("to"), "to")
    asked = change.get("entity")
    asked = _name(asked, "an entity") if asked is not None else None
    found = catalog.load(ws)
    model, column = _model_and_column(found, target_ref)
    started = time.monotonic()
    k = quote(column["name"], getattr(ws.warehouse, "dialect", "duckdb"))
    rows, values, nulls = _numbers(ws.warehouse.query(
        f"select count(*), count(distinct t.{k}), count(*) - count(t.{k}) from {_relation(model)} t", (),
        _limits(ws, 30)))
    unique = values == rows - nulls
    change_for_name = Change("link", Column(model["name"], column["name"]), Column(model["name"], column["name"]),
                             asked)
    entity, kinds, problem, suggested = _entity_for(found, change_for_name, model, column)
    shown = f"{model['name']}.{column['name']}"
    warnings = []
    if not unique:
        warnings.append(f"{shown} has {rows - nulls - values:,} repeated values, so it can't be the table's key.")
    if nulls:
        warnings.append(f"{nulls:,} {model['name']} rows have no {column['name']}.")
    summary = (f"{shown} is unique ({values:,} values)." if unique
               else f"{shown} isn't unique ({values:,} values in {rows - nulls:,} rows).")
    answer = {"toUnique": unique, "toValues": values, "toRows": rows, "toNulls": nulls, "entity": entity,
              "types": kinds[1:], "warnings": warnings, "summary": summary, "queries": 1,
              "ms": int((time.monotonic() - started) * 1000)}
    if problem:
        answer.update(entityProblem=problem, suggestions=suggested)
    return answer


def _link_of(change: Any) -> Change:
    if isinstance(change, dict) and "kind" not in change:
        change = {**change, "kind": "link"}
    parsed = parse_change(change)
    if parsed.kind != "link":
        raise bad("A check is for a link: send from and to.")
    return parsed


def _entity_for(found: Any, change: Change, target_model: dict, target: dict) -> tuple[str, list, str | None, list]:
    """The link's entity, its two types, and a problem with the name asked for (with
    a free name): the target column's own entity when it has one; else the name
    asked for, or one made from the column or the table."""
    existing = next((e for e in target_model.get("entities") or [] if _same(e.get("column"), target["name"])), None)
    if existing is not None:
        return str(existing.get("name")), ["foreign", str(existing.get("type"))], None, []
    has_primary = any(e.get("type") == "primary" for e in target_model.get("entities") or [])
    kind = "unique" if target_model.get("semanticModel") and has_primary else "primary"
    taken = _taken(found, target_model["name"])
    elements = _elements(m for m in found.models if m.get("semanticModel"))
    free = _free(_entity_name(target["name"], target_model["name"]), {**{n: 1 for n in elements}, **taken})
    if change.entity is not None:
        if change.entity in taken:
            return (change.entity, ["foreign", kind],
                    f"{change.entity} is already the key of {taken[change.entity]}. Pick another name.", [free])
        clash = elements.get(change.entity)
        if clash is not None and clash["kind"] == "dimension":
            return (change.entity, ["foreign", kind],
                    f"{change.entity} is already a dimension of {clash['where']}. Pick another name.", [free])
        return change.entity, ["foreign", kind], None, []
    return free, ["foreign", kind], None, []


def _taken(found: Any, besides: str) -> dict[str, str]:
    """Entity names other models already use as their key, and which model."""
    names = {}
    for model in found.models:
        if model.get("name") == besides:
            continue
        for entity in model.get("entities") or []:
            if entity.get("type") in KEY_TYPES:
                names.setdefault(str(entity.get("name")), str(model.get("name")))
    return names


def _entity_name(column: str, model: str) -> str:
    base = column.lower()
    for suffix in SUFFIXES:
        if base.endswith(suffix) and len(base) > len(suffix):
            base = base[: -len(suffix)]
            break
    else:
        base = _semantic_name(model)
        base = base[:-1] if base.endswith("s") and not base.endswith("ss") and len(base) > 3 else base
    base = re.sub(r"[^a-z0-9_]+", "_", base).strip("_")
    base = re.sub(r"_+", "_", base)
    return base if base and NAME.match(base) else "key"


def _free(name: str, taken: dict) -> str:
    if name not in taken:
        return name
    number = 2
    while f"{name}_{number}" in taken:
        number += 1
    return f"{name}_{number}"


def _new_dimensions(source_model: dict, target_model: dict, entity: str, new_model: NewModel | None) -> dict:
    """What the source's metrics can be grouped by after the next build: the target's
    dimensions through the link's entity (D15.1)."""
    names = []
    for dimension in target_model.get("dimensions") or []:
        short = str(dimension.get("name")).split("__")[-1]
        names.append(f"{entity}__{short}")
    for dimension in (new_model.dimensions if new_model else ()):
        names.append(f"{entity}__{dimension.name or dimension.column.lower()}")
    semantic = source_model.get("semanticModel") or source_model.get("name")
    return {str(semantic): list(dict.fromkeys(names))}


# ---- suggestions (GET /relationships/suggestions) ---------------------------------------------------------------


def suggestions(ws: Any) -> dict:
    """Likely links found by name and data (D15.3): a column ending in _id, _key,
    _code or _name, not linked yet, with the same name as a column of another table;
    one query each (is that column unique, how many values have no match), at most
    20 queries and 30 seconds, keys first."""
    from . import catalog

    found = catalog.load(ws)
    cache = (_cache_key(ws), SUGGESTION_QUERIES, SUGGESTION_SECONDS)
    kept = found.__dict__.get("_suggestions")
    if kept is not None and kept[0] == cache:  # the same build: the same suggestions, without the queries again
        return kept[1]
    models = [m for m in found.models if m.get("name") and not _time_spine(m) and m.get("relation")
              and not _generated(_yaml_file(m)) and (m.get("resourceType") or "model") == "model"
              and (m.get("role") or catalog.role_of(m.get("resourceType"), m)) != "step"]  # what is built from it is linked instead
    upstream = _ancestors(found.models)
    # Every table's _id, _key, _code and _name columns, by name, keys apart from the others.
    keys: dict[str, list[tuple[dict, dict]]] = {}
    others: dict[str, list[tuple[dict, dict]]] = {}
    for target in sorted(models, key=lambda model: model["name"]):
        for column in target.get("columns") or []:
            name = str(column.get("name"))
            if name.lower().endswith(SUFFIXES):
                key = any(_same(e.get("column"), name) and e.get("type") in KEY_TYPES for e in target.get("entities") or [])
                (keys if key else others).setdefault(name.lower(), []).append((target, column))
    sources = []  # each column that could link somewhere, by its table's name and its own
    for source in models:
        if not source.get("semanticModel"):
            continue
        linked = {str(e.get("column")).lower() for e in source.get("entities") or []}
        for column in source.get("columns") or []:
            name = str(column.get("name"))
            if name.lower() not in linked and name.lower().endswith(SUFFIXES):
                sources.append((source["name"], name, source, column))
    sources.sort(key=lambda item: item[:2])

    def candidates() -> Iterator[tuple[dict, dict, dict, dict]]:
        """Pairs of columns with one name, keys first, made as they are asked for: hundreds of tables
        that share an _id column have millions of pairs, and only the first few are looked at."""
        for by_name in (keys, others):
            for _, name, source, column in sources:
                for target, match in by_name.get(name.lower(), ()):
                    if target is source or target["name"] in upstream.get(source["name"], ()) \
                            or source["name"] in upstream.get(target["name"], ()):
                        continue  # a table and what it's made from (dim_brands and sample_brands) share their keys
                    yield source, column, target, match

    dialect = getattr(ws.warehouse, "dialect", "duckdb")
    started, queries, stopped, found_links = time.monotonic(), 0, False, []
    elements = _elements(m for m in found.models if m.get("semanticModel"))
    for source, column, target, match in candidates():
        left = SUGGESTION_SECONDS - (time.monotonic() - started)
        if queries >= SUGGESTION_QUERIES or left <= 0:
            stopped = True
            break
        families = (_family(column.get("type")), _family(match.get("type")))
        if None not in families and families[0] != families[1]:
            continue
        try:
            k, c = quote(match["name"], dialect), quote(column["name"], dialect)
            to_relation, from_relation = _relation(target), _relation(source)
            queries += 1
            rows, values, nulls, present, unmatched = _numbers(ws.warehouse.query(
                f"select (select count(*) from {to_relation}), (select count(distinct t.{k}) from {to_relation} t), "
                f"(select count(*) - count(t.{k}) from {to_relation} t), (select count(f.{c}) from {from_relation} f), "
                f"(select count(*) from {from_relation} f where f.{c} is not null and not exists "
                f"(select 1 from {to_relation} t where t.{k} = f.{c}))", (), _limits(ws, left)))
        except Exception as error:  # noqa: BLE001 - a timeout, a table that went away, a value the warehouse can't compare
            if _gone(error):
                raise
            continue
        if values != rows - nulls or not present:
            continue
        share = (present - unmatched) / present
        if share < 0.5:
            continue
        existing = next((e for e in target.get("entities") or [] if _same(e.get("column"), match["name"])), None)
        entity = str(existing.get("name")) if existing else _free(
            _entity_name(match["name"], target["name"]), {**{n: 1 for n in elements}, **_taken(found, target["name"])})
        why = "same name; every value matches" if unmatched == 0 else \
            f"same name; {share:.0%} of values match ({unmatched:,} don't)"
        found_links.append({"from": {"model": source["name"], "column": column["name"]},
                            "to": {"model": target["name"], "column": match["name"]}, "entity": entity,
                            "match": round(share, 4), "why": why, "toInSemanticLayer": bool(target.get("semanticModel"))})
    found_links.sort(key=lambda s: (-s["match"], s["from"]["model"], s["from"]["column"], s["to"]["model"]))
    answer = {"suggestions": found_links, "queries": queries, "stopped": stopped,
              "ms": int((time.monotonic() - started) * 1000)}
    object.__setattr__(found, "_suggestions", (cache, answer))  # lives as long as this build's catalog
    return answer


def _cache_key(ws: Any) -> Any:
    try:
        return ws.warehouse.cache_key()
    except Exception:  # noqa: BLE001 - a warehouse that can't say: one entry per catalog
        return None


def _gone(error: BaseException) -> bool:
    """The page that asked went away (dashboard_api.Gone): stop, don't skip."""
    from .dashboard_api import Gone

    return isinstance(error, Gone)


def _ancestors(models: Sequence[dict]) -> dict[str, set[str]]:
    """Every model's upstream models, seeds and snapshots, by name (catalog.json's parents)."""
    parents = {str(m.get("name")): set(m.get("parents") or []) for m in models}
    found: dict[str, set[str]] = {}
    for name in parents:
        seen, pending = set(), list(parents[name])
        while pending:
            current = pending.pop()
            if current not in seen:
                seen.add(current)
                pending.extend(parents.get(current, ()))
        found[name] = seen
    return found


# ---- preview and apply -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Written:
    path: str
    before: str | None  # None: a new file
    after: str


# Readers another module registers: read(ws, path) gives a project file's text, or None when there
# is no such file. The cloud (PDC) registers one that reads the branch head from GitHub, so
# POST /relationships/preview shows the diff where the project's folder isn't there (a bundle).
READERS: list[Callable[[Any, str], str | None]] = []


def register_reader(read: Callable[[Any, str], str | None]) -> None:
    """Adds a reader of project files for workspaces that serve a bundle."""
    READERS.append(read)


def _local(ws: Any) -> tuple[Path, Any] | None:
    """The project folder a workspace serves, with its Project; None for a bundle."""
    from . import curation

    root = curation.project_root(ws)
    if root is None or getattr(ws, "folder", None) is not None:
        return None
    return root, curation._project(root)


def _project_of(ws: Any) -> tuple[Path, Any]:
    found = _local(ws)
    if found is None:
        raise ProjectError("Relationships are saved from ml dev, in the project's folder.")
    return found


def _read_elsewhere(ws: Any, path: str) -> str | None:
    for read in READERS:
        text = read(ws, path)
        if text is not None:
            checked(text, path)  # 100 KB at most, no anchors or aliases, wherever the file comes from
            return text
    if not READERS:
        raise ProjectError("ml can't read this project's YAML files here, so it can't show the change.")
    return None


def _file_path(root: Path, project: Any, path: str) -> Path:
    """pipeline/models/x.yml in the project, under the folder ml.yml's pipeline:
    key names (catalog.json says pipeline/ for it)."""
    pure = PurePosixPath(path)
    base = root
    if pure.parts and pure.parts[0] == "pipeline" and project is not None and getattr(project, "pipeline", None):
        base, pure = Path(project.pipeline), PurePosixPath(*pure.parts[1:])
    found = (base / Path(*pure.parts)).resolve()
    if not found.is_relative_to(root.resolve()):
        raise ProjectError(f"ml won't write {path}: it isn't in this project.")
    return found


def changes(ws: Any, change: Any, root: Path | None = None, project: Any = None) -> list[Written]:
    """Each file the change edits, before and after: from the files on disk, or from
    a registered reader where the workspace serves a bundle."""
    relationship_map = map(ws)
    parsed = resolved(relationship_map, change)
    if root is None:
        local = _local(ws)
        root, project = local if local is not None else (None, None)
    written = []
    for edit in plan_files(relationship_map, parsed):
        if root is None:  # a bundle: the files come from a reader (the cloud's, at the branch head)
            before = _read_elsewhere(ws, edit.path)
        else:
            file = _file_path(root, project, edit.path)
            before = read_file(file, edit.path) if file.exists() else None
        if before is None and not edit.create:
            raise ProjectError(f"{edit.path} isn't there any more. Run ml build, then try again.")
        after = apply_to_text(before or "", parsed, edit.style, only=edit.models,
                              create=edit.create if before is not None else edit.models, name=edit.path)
        if after != before:  # a link to a table that has its key already leaves that table's file alone
            written.append(Written(edit.path, before, after))
    return written


def resolved(relationship_map: dict, change: Any) -> Change:
    """The change checked against the map, with what the page may leave out filled
    in: every column it names is one of its model's (catalog.json's); a link's
    entity is the target column's own, else the one asked for, else one made from
    the column; a table new to the semantic layer gets a free name; date and time
    columns become time dimensions. Names the build would refuse are refused here,
    each with a free one: an entity named like another table's key or like a
    dimension, a dimension named like an entity or like another kind of dimension,
    and a semantic model's name twice (MetricFlow's rules). Pure, for the cloud's
    proposals too."""
    parsed = parse_change(change)
    models = {m["name"]: m for m in relationship_map.get("models") or []}
    everything = {**{m["name"]: m for m in relationship_map.get("unmodelled") or []}, **models}

    def column_of(model: str, column: str) -> dict:
        from .files import suggestion

        found = everything.get(model)
        if found is None:
            raise _not_addable(model, relationship_map) or _unknown_model(model, everything)
        columns = found.get("columns") or []
        match = next((c for c in columns if _same(c.get("name"), column)), None)
        if match is None:
            if not columns:
                raise ProjectError(f"ml doesn't know {model}'s columns yet. Run ml build, then try again.")
            names = [str(c.get("name")) for c in columns]
            raise bad(f"{model} has no column {column[:60]}.{suggestion(column, names)}")
        return match

    def timed(model: str, dimensions: Sequence[NewDimension]) -> tuple[NewDimension, ...]:
        return tuple(replace(d, time=d.time or _family(column_of(model, d.column).get("type")) == "time")
                     for d in dimensions)

    taken = {str(e.get("name")): m["name"] for m in models.values() for e in m.get("entities") or []
             if e.get("type") in KEY_TYPES}
    elements = _elements(models.values())
    avoid = {**{name: 1 for name in elements}, **taken}
    semantic = {str(m["semanticModel"]): m["name"] for m in models.values() if m.get("semanticModel")}

    def entity_named(entity: str, owner: str, base: str) -> None:
        """A new key's name: not another table's key, not a dimension's."""
        if taken.get(entity, owner) != owner:
            raise bad(f"{entity} is already the key of {taken[entity]}. Pick another name.", [_free(base, avoid)])
        found = elements.get(entity)
        if found is not None and found["kind"] == "dimension":
            raise bad(f"{entity} is already a dimension of {found['where']}. Pick another name.", [_free(base, avoid)])

    def dimensions_named(dimensions: Sequence[NewDimension]) -> None:
        for dimension in dimensions:
            name = dimension.name or dimension.column.lower()
            found = elements.get(name)
            if found is None:
                continue
            if found["kind"] == "entity":
                raise bad(f"{name} is already an entity of {found['where']}. Give the dimension another name.",
                          [_free(name, avoid)])
            kind = "time" if dimension.time else "categorical"
            if found["type"] != kind:
                raise bad(f"{name} is already a {found['type']} dimension of {found['where']}. Give this one "
                          "another name.", [_free(name, avoid)])

    def model_named(new_model: NewModel, owner: str) -> None:
        if semantic.get(new_model.name, owner) != owner:
            raise bad(f"{new_model.name} is already a semantic model ({semantic[new_model.name]}). Pick another name.",
                      [_free(new_model.name, semantic)])

    if parsed.kind == "unlink":
        column_of(parsed.source.model, parsed.source.column)
        return parsed
    if parsed.kind == "dimensions":
        model = str(parsed.model)
        new_model = parsed.new_model
        if new_model is not None:
            if new_model.key is not None:
                column_of(model, new_model.key)
            if new_model.entity:
                entity_named(new_model.entity, model, _entity_name(new_model.key or new_model.entity, model))
            model_named(new_model, model)
            new_model = replace(new_model, dimensions=timed(model, new_model.dimensions))
            dimensions_named(new_model.dimensions)
        add = timed(model, parsed.add)
        dimensions_named(add)
        return replace(parsed, add=add, new_model=new_model,
                       remove=tuple(str(column_of(model, c).get("name")) for c in parsed.remove))
    column_of(parsed.source.model, parsed.source.column)
    target_column = column_of(parsed.target.model, parsed.target.column)
    target = everything[parsed.target.model]
    own = next((e for e in target.get("entities") or [] if _same(e.get("column"), target_column.get("name"))), None)
    entity = parsed.entity
    base = _entity_name(str(target_column.get("name")), parsed.target.model)
    if own is not None:
        if entity is not None and entity != own.get("name"):
            raise bad(f"{parsed.target.model}.{parsed.target.column} is already the {own.get('name')} entity, so "
                      "the link uses that name.", [str(own.get("name"))])
        entity = str(own.get("name"))
    elif entity is not None:
        entity_named(entity, parsed.target.model, base)
    else:
        entity = _free(base, avoid)
    new_model = parsed.new_model
    if parsed.target.model not in models:  # the target joins the semantic layer: a free name unless one is given
        new_model = new_model or NewModel(_free(_semantic_name(parsed.target.model), semantic))
        model_named(new_model, parsed.target.model)
    if new_model is not None:
        new_model = replace(new_model, dimensions=timed(parsed.target.model, new_model.dimensions))
        dimensions_named(new_model.dimensions)
    return replace(parsed, entity=entity, new_model=new_model)


def _elements(models: Iterable[dict]) -> dict[str, dict]:
    """The semantic layer's entity and dimension names, which MetricFlow keeps one
    kind each (an entity, or a categorical or a time dimension): name → {"kind",
    "type", "where": the semantic model}."""
    found: dict[str, dict] = {}
    for model in models:
        where = str(model.get("semanticModel") or model.get("name"))
        for entity in model.get("entities") or []:
            name, kind = str(entity.get("name")), str(entity.get("type"))
            if name not in found or (found[name]["kind"] == "entity" and found[name]["type"] == "foreign"
                                     and kind in KEY_TYPES):  # named by the table that has it as its key
                found[name] = {"kind": "entity", "type": kind, "where": where}
        for dimension in model.get("dimensions") or []:
            short = str(dimension.get("name")).split("__")[-1]
            found.setdefault(short, {"kind": "dimension", "type": str(dimension.get("type") or "categorical"),
                                     "where": where})
    return found


def preview(ws: Any, change: Any) -> dict:
    """POST /relationships/preview: each file's diff and base hash, and a summary."""
    parsed = parse_change(change)
    written = changes(ws, parsed)
    return {"files": [{"path": w.path, "diff": _diff(w), "baseSha": yamlio.sha(w.before) if w.before is not None else None,
                       "new": w.before is None} for w in written],
            "summary": summary(resolved(map(ws), parsed)), **_uses(ws, parsed), "next": NEXT}


def _diff(written: Written) -> str:
    before = (written.before or "").replace("\r\n", "\n").splitlines(keepends=True)
    after = written.after.replace("\r\n", "\n").splitlines(keepends=True)
    old = written.path if written.before is not None else "/dev/null"
    return "".join(difflib.unified_diff(before, after, old, written.path))


def summary(change: Any) -> str:
    """One sentence for a change: the preview's, and the cloud's commit and pull
    request title."""
    parsed = parse_change(change)
    if parsed.kind == "link":
        entity = f" ({parsed.entity})" if parsed.entity else ""
        return f"Links {parsed.source.model}.{parsed.source.column} to {parsed.target.model}{entity}."
    if parsed.kind == "unlink":
        return f"Removes the link from {parsed.source.model}.{parsed.source.column}."
    model = str(parsed.model)
    added = ", ".join(d.column for d in parsed.add)
    if parsed.new_model is not None:
        sentence = f"Adds {model} to the semantic layer as {parsed.new_model.name}"
        if parsed.add:
            sentence += f", with {_count(len(parsed.add), 'dimension')}: {added}"
        return sentence + "."
    parts = []
    if parsed.add:
        parts.append(f"Adds {_count(len(parsed.add), 'dimension')} to {model}: {added}.")
    if parsed.remove:
        parts.append(f"Removes {_count(len(parsed.remove), 'dimension')} from {model}: {', '.join(parsed.remove)}.")
    return " ".join(parts)


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _uses(ws: Any, change: Change) -> dict:
    """What breaks when a link or dimensions go (D15.1): the dashboards and metrics
    that use dimensions through them, as {"warnings": [sentences], "uses":
    {"dashboards": [{name, title}], "metrics": [{name, label}], "dimensions": [names]}}."""
    from . import catalog

    found = catalog.load(ws)
    if change.kind == "unlink":
        source = found.model(change.source.model) or {}
        entity = next((e.get("name") for e in source.get("entities") or []
                       if _same(e.get("column"), change.source.column)), None)
        if not entity:
            return _use_warnings(ws, found, [], [], pattern=None)
        pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(str(entity)) + r"__[a-z0-9_]+")
        # only where the dimension meets this table's metrics: another table's link to the same key stays
        own = _metrics_of(found, source.get("semanticModel"))
        uses = re.compile("|".join(r"(?<![A-Za-z0-9_])" + re.escape(m) + r"(?![A-Za-z0-9_])" for m in own) or r"(?!)")
        dashboards = [name for name in _dashboard_names(ws)
                      if pattern.search(_dashboard_text(ws, name)) and uses.search(_dashboard_text(ws, name))]
        metrics = sorted(name for name, text in _metric_texts(ws).items() if name in own and pattern.search(text))
        return _use_warnings(ws, found, dashboards, metrics, pattern)
    elif change.kind == "dimensions" and change.remove:
        model = found.model(str(change.model)) or {}
        names = [str(d.get("name")) for d in model.get("dimensions") or []
                 if any(_same(d.get("column"), column) for column in change.remove)]
        if not names:
            return _use_warnings(ws, found, [], [], pattern=None)
        # entity__name, and any entity's path to it (customer__country through order__customer__country)
        shorts = sorted({name.split("__")[-1] for name in names})
        entities = sorted({e.get("name") for e in model.get("entities") or [] if e.get("type") in KEY_TYPES})
        pattern = re.compile("|".join(r"(?<![A-Za-z0-9_])" + re.escape(f"{e}__{s}") + r"(?![A-Za-z0-9_])"
                                      for e in entities for s in shorts) or r"(?!)")
    else:
        return {"warnings": [], "uses": {"dashboards": [], "metrics": [], "dimensions": []}}
    dashboards = [name for name in _dashboard_names(ws) if pattern.search(_dashboard_text(ws, name))]
    metrics = sorted(name for name, text in _metric_texts(ws).items() if pattern.search(text))
    return _use_warnings(ws, found, dashboards, metrics, pattern)


def _metrics_of(found: Any, semantic_model: Any) -> set[str]:
    """The metrics a semantic model's data makes, and those built on them (a ratio,
    a derived metric), by name."""
    own = {str(m.get("name")) for m in found.metrics if semantic_model and m.get("semanticModel") == semantic_model}
    grew = True
    while grew:
        grew = False
        for metric in found.metrics:
            name = str(metric.get("name"))
            inputs = {str(i.get("name") if isinstance(i, dict) else i) for i in metric.get("inputs") or []}
            if name not in own and inputs & own:
                own.add(name)
                grew = True
    return own


def _use_warnings(ws: Any, found: Any, dashboards: list[str], metrics: list[str], pattern: Any) -> dict:
    dimensions = set()
    for name in dashboards:
        dimensions |= set(pattern.findall(_dashboard_text(ws, name))) if pattern is not None else set()
    texts = _metric_texts(ws) if metrics else {}
    for name in metrics:
        dimensions |= set(pattern.findall(texts.get(name, ""))) if pattern is not None else set()
    uses = {"dashboards": [{"name": name, "title": _dashboard_title(ws, name)} for name in dashboards],
            "metrics": [{"name": name, "label": (found.metric(name) or {}).get("label") or name} for name in metrics],
            "dimensions": sorted(dimensions)}
    return {"warnings": _sentences(dashboards, metrics), "uses": uses}


def _dashboard_title(ws: Any, name: str) -> str:
    try:
        data = load_yaml(_dashboard_text(ws, name), f"dashboards/{name}.yml")
    except ProjectError:
        return name
    title = data.get("title") if isinstance(data, dict) else None
    return title if isinstance(title, str) and title.strip() else name


def _sentences(dashboards: list[str], metrics: list[str]) -> list[str]:
    warnings = []
    if dashboards:
        warnings.append(f"Used by {_count(len(dashboards), 'dashboard')}: {_listed(dashboards)}. They'll show an "
                        "error until you change them.")
    if metrics:
        warnings.append(f"Used by {_count(len(metrics), 'metric')}: {_listed(metrics)}. The next build fails until "
                        "you change them.")
    return warnings


def _listed(names: list[str]) -> str:
    return ", ".join(names[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else "")


def _dashboard_names(ws: Any) -> list[str]:
    store = getattr(ws, "store", None)
    try:
        return sorted(store.names()) if store is not None else []
    except Exception:  # noqa: BLE001 - a store that can't list says nothing here
        return []


def _dashboard_text(ws: Any, name: str) -> str:
    try:
        text = ws.store.read(name)
    except Exception:  # noqa: BLE001
        return ""
    return text if isinstance(text, str) else ""


def _metric_texts(ws: Any) -> dict[str, str]:
    """Each metric's definition in the semantic manifest, as text: its filters and
    inputs name the dimensions it uses."""
    try:
        semantic = json.loads(Path(ws.manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    metrics = semantic.get("metrics") if isinstance(semantic, dict) else None
    return {str(m.get("name")): json.dumps(m, ensure_ascii=False) for m in metrics or [] if isinstance(m, dict)}


def apply(project: Project | None, change: Any, *, ws: Any = None, base: dict | None = None) -> list[str]:
    """Writes the change's files (ml dev's POST /relationships/apply): each file is
    checked against `base` ({path: baseSha} from the preview) and refused when it
    changed since; a link's column is checked to be unique first. Returns the paths
    written. ml doesn't run dbt: the next build makes it true."""
    parsed = parse_change(change)
    with _APPLYING:  # two saves in one ml dev never interleave their reads and writes
        return _apply(project, parsed, ws, base)


_APPLYING = threading.Lock()


def _apply(project: Project | None, parsed: Change, ws: Any, base: dict | None) -> list[str]:
    opened = None
    if ws is None:
        from .workspace import Workspace

        opened = ws = Workspace.for_project(project, locked=True)
    try:
        if project is not None:
            root = Path(project.root)
        else:
            root, project = _project_of(ws)
        if parsed.kind == "link":
            result = check(ws, parsed)
            if not result["toUnique"]:
                raise ProjectError(result["warnings"][0])
            if not result["typeMatch"]:
                raise ProjectError(next(w for w in result["warnings"] if "can't match" in w))
        elif parsed.kind == "dimensions" and parsed.new_model is not None and parsed.new_model.key:
            result = check_key(ws, {"to": {"model": parsed.model, "column": parsed.new_model.key}})
            if not result["toUnique"]:
                raise ProjectError(result["warnings"][0])
        written = changes(ws, parsed, root, project)
    finally:
        if opened is not None:
            opened.close()
    for item in written:
        if base is None:
            continue
        expected = base.get(item.path, "missing")
        actual = yamlio.sha(item.before) if item.before is not None else None
        if expected != actual:
            raise Stale(item.path)
    _write_all(root, project, written)  # every file is checked before any is written
    return [item.path for item in written]


def _write_all(root: Path, project: Any, written: list[Written]) -> None:
    """Writes every file or none: each new text goes to a temporary file beside its
    target first; then they replace their targets, and a failure puts back the ones
    already replaced."""
    staged: list[tuple[Written, Path, str]] = []
    try:
        for item in written:
            path = _file_path(root, project, item.path)
            staged.append((item, path, _stage(path, item.after)))
        done: list[tuple[Written, Path]] = []
        try:
            for item, path, temporary in staged:
                oscompat.replace(temporary, path)  # rule 18: Windows retries a file another program holds
                done.append((item, path))
        except BaseException:
            for item, path in reversed(done):
                if item.before is None:
                    path.unlink(missing_ok=True)
                else:
                    _write(path, item.before)
            raise
    finally:
        for _, _, temporary in staged:
            Path(temporary).unlink(missing_ok=True)


def _stage(path: Path, text: str) -> str:
    """The text in a temporary file beside `path`, with the file's permissions (a new
    file gets the ones open() would give it); returns the temporary file's path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else oscompat.new_file_mode()
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(text.encode("utf-8"))
        os.chmod(temporary, mode)  # mkstemp makes it 0600
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return temporary


def _write(path: Path, text: str) -> None:
    """Writes the file in one step: a reader sees the old text or the new."""
    temporary = _stage(path, text)
    try:
        oscompat.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


# ---- routes (D15.4) ----------------------------------------------------------------------------------------------


def map_route(ws: Any) -> dict:
    return map(ws)


def check_route(ws: Any, body: Any = None) -> dict:
    return check(ws, body)


def preview_route(ws: Any, body: Any = None) -> dict:
    return preview(ws, _change_of(body))


def apply_route(ws: Any, body: Any = None) -> dict:
    """POST /relationships/apply (ml dev only): the change and the preview's files."""
    change = _change_of(body)
    files = body.get("files") if isinstance(body, dict) else None
    if not isinstance(files, list) or not all(isinstance(f, dict) and isinstance(f.get("path"), str) for f in files):
        raise bad('Send the change with the preview\'s files: {"change": …, "files": [{"path": …, "baseSha": …}]}.')
    base = {f["path"]: f.get("baseSha") for f in files}
    written = apply(None, change, ws=ws, base=base)
    return {"written": written, "next": NEXT}


def _change_of(body: Any) -> Any:
    if isinstance(body, dict) and isinstance(body.get("change"), dict):
        return body["change"]
    return body


def suggestions_route(ws: Any) -> dict:
    return suggestions(ws)


def _register() -> None:
    from .dashboard_api import Route, register_route

    for route in (Route("GET", "/relationships", map_route, "local and cloud", "explore"),
                  Route("POST", "/relationships/check", check_route, "local and cloud", "explore"),
                  Route("POST", "/relationships/preview", preview_route, "local and cloud", "explore"),
                  Route("POST", "/relationships/apply", apply_route, "local", "explore"),
                  Route("GET", "/relationships/suggestions", suggestions_route, "local and cloud", "explore")):
        register_route(route)


_register()
