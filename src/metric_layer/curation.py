"""Featured metrics and categories: catalog.yml (contract Part 12, NEW-5 and NEW-14).

What the Metrics page, every metric picker, `ml metrics` and the AI see first. It
is presentation only: it never changes a number or a query, and every metric
stays queryable by name.

A metric says it itself, where it is defined, so renaming it breaks nothing: its dbt
tag is its category (`tags: [customer_success]` shows under Customer Success), and
`featured: true` in its `config.meta` bookmarks it. That needs no other file.

catalog.yml at the project root (ml.yml's `catalog:` key can move it) is for what a
metric can't say. A list puts the categories in order:

    version: 1
    categories: [sales, marketing]              # tags; the others follow by name

A mapping decides everything about them instead: their names and what is in each. Then
only what it lists, a metric's own meta or its dbt group makes a category, and a tag doesn't:

    version: 1
    featured: [gross_adds, spend, cpa]          # all; a list of patterns; or {include, exclude}
    categories:
      Growth: [gross_adds, predicted_gross_adds]
      Marketing: [spend*, tag:marketing]

A pattern is a metric's name, a glob (spend*, *_rate), tag:<tag>, group:<group>
or kind:<kind>. Which value wins: a cloud override ("Apply now", while it
exists), the metric's own meta, catalog.yml (exact names before patterns,
exclude before include), then not featured. Categories: an override, the meta,
catalog.yml's mapping (an exact name anywhere before patterns; among patterns the
first category in the file), for a forecast the category of the metric it predicts,
the metric's dbt group made readable, its tag made readable (_tag_of), then Other. A
hidden metric is never featured.

`resolve(ws)` is read when asked, never at build, so an edit to catalog.yml shows
in `ml dev` at once; `check` runs in `ml build`'s check step and in `ml check`.
"""

from __future__ import annotations

import fnmatch
import json
import re
import sys
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .files import FileError, ProjectError, suggestion

if TYPE_CHECKING:
    from .project import Project

OTHER = "Other"
VERSION = 1
KEYS = ("version", "featured", "categories")
CATEGORY_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 &/,\-]{0,39}$")
CATEGORY_RULE = "Use letters, digits, spaces and & - / , (at most 40)."
PATTERN_KINDS = ("tag", "group", "kind")
FEATURED_SHAPE = "featured is all, a list of metrics, or include and exclude lists."


@dataclass(frozen=True)
class Placement:
    """Where one metric shows on the Metrics page."""

    featured: bool = False
    featured_from: str | None = None  # "override", "meta", "catalog" or None
    category: str = OTHER
    category_from: str | None = None  # "override", "meta", "catalog", "group", "tag" or None


@dataclass(frozen=True)
class Curation:
    metrics: dict[str, Placement] = field(default_factory=dict)
    categories: tuple[str, ...] = (OTHER,)  # in the order the page shows them
    order: dict[str, tuple] = field(default_factory=dict)  # metric -> its place in the Metrics page's list


@dataclass(frozen=True)
class Pattern:
    text: str
    line: int

    @property
    def exact(self) -> bool:
        return ":" not in self.text and not any(c in self.text for c in "*?[")

    def matches(self, entry: dict) -> bool:
        text = self.text
        if ":" in text:
            kind, _, value = text.partition(":")
            value = value.strip().lower()
            if kind == "tag":
                return value in {str(t).lower() for t in entry.get("tags") or []}
            if kind == "group":
                return str(entry.get("group") or "").lower() == value
            if kind == "kind":
                return str(entry.get("kind") or "").lower() == value
            return False
        if self.exact:
            return entry.get("name") == text
        return fnmatch.fnmatchcase(str(entry.get("name") or ""), text)


@dataclass(frozen=True)
class Settings:
    """catalog.yml, read."""

    file: str = "catalog.yml"
    featured_all: bool = False
    include: tuple[Pattern, ...] = ()
    exclude: tuple[Pattern, ...] = ()
    categories: tuple[tuple[str, int, tuple[Pattern, ...]], ...] = ()  # (name, line, patterns), in file order
    order: tuple[tuple[str, int], ...] = ()  # categories as a list: (tag or category, line), in the order to show them


NONE = Settings()


# ---- reading catalog.yml ----------------------------------------------------------------------------


def parse(text: str, file: str = "catalog.yml") -> Settings:
    """catalog.yml's text, read with files.load_yaml's rules (no anchors, aliases
    or tags) and duplicate keys refused, every mistake with its line."""
    from .files import items, load_yaml

    root = _node(text, file)
    data = load_yaml(text, file)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise FileError(file, 1, "catalog.yml is a mapping: version, featured and categories.")
    lines = data.get("__lines__", {})
    for key, _ in items(data):
        if key not in KEYS:
            raise FileError(file, lines.get(key, 1), f"Unknown setting {key}.{suggestion(str(key), list(KEYS))}")
    version = data.get("version")
    if version is None:
        raise FileError(file, 1, "Set version: 1 at the top of catalog.yml.")
    if isinstance(version, bool) or version != VERSION:
        raise FileError(file, lines.get("version", 1), f"This ml reads catalog.yml version 1, not {version}.")
    featured_all, include, exclude = False, [], []
    if "featured" in data:
        featured_all, include, exclude = _featured(data["featured"], _child(root, "featured"), file,
                                                   lines.get("featured", 1))
    categories, order = [], []
    if isinstance(data.get("categories"), list):
        order = _order(data["categories"], _child(root, "categories"), file, lines.get("categories", 1))
    elif "categories" in data:
        categories = _categories(data["categories"], _child(root, "categories"), file, lines.get("categories", 1))
    return Settings(file=file, featured_all=featured_all, include=tuple(include), exclude=tuple(exclude),
                    categories=tuple(categories), order=tuple(order))


def _node(text: str, file: str):
    """The text's node tree (lines for every list item), with duplicate keys refused."""
    import yaml

    from .files import LineLoader, Refused

    try:
        loader = LineLoader(text)
        try:
            root = loader.get_single_node()
        finally:
            loader.dispose()
    except Refused as error:
        raise FileError(file, error.line, error.message) from None
    except yaml.YAMLError:
        return None  # load_yaml says what, with its line
    stack = [root] if root is not None else []
    while stack:
        node = stack.pop()
        if isinstance(node, yaml.MappingNode):
            seen: dict = {}
            for key, value in node.value:
                if isinstance(key, yaml.ScalarNode):
                    line = key.start_mark.line + 1
                    if key.value in seen:
                        raise FileError(file, line, f"{key.value} is set twice, on lines {seen[key.value]} and {line}. Keep one.")
                    seen[key.value] = line
                stack.append(value)
        elif isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)
    return root


def _child(node, key: str):
    import yaml

    if isinstance(node, yaml.MappingNode):
        for k, value in node.value:
            if isinstance(k, yaml.ScalarNode) and k.value == key:
                return value
    return None


def _item_lines(node, count: int, line: int) -> list[int]:
    import yaml

    if isinstance(node, yaml.SequenceNode) and len(node.value) == count:
        return [item.start_mark.line + 1 for item in node.value]
    return [line] * count


def _patterns(value: object, node, file: str, line: int, what: str) -> list[Pattern]:
    if not isinstance(value, list):
        raise FileError(file, line, f"{what} is a list of metrics and patterns, like [gross_adds, spend*, tag:growth].")
    found = []
    for item, item_line in zip(value, _item_lines(node, len(value), line)):
        if not isinstance(item, str) or not item.strip():
            raise FileError(file, item_line, f"{what} lists metric names and patterns as text, like gross_adds or tag:growth.")
        text = item.strip()
        if ":" in text and text.split(":", 1)[0] not in PATTERN_KINDS:
            raise FileError(file, item_line, f"{text} isn't a pattern ml knows: use a name, a glob like spend*, "
                                             "tag:<tag>, group:<group> or kind:<kind>.")
        if ":" in text and not text.split(":", 1)[1].strip():
            raise FileError(file, item_line, f"{text} needs a value after the colon, like tag:growth.")
        found.append(Pattern(text, item_line))
    return found


def _featured(value: object, node, file: str, line: int) -> tuple[bool, list[Pattern], list[Pattern]]:
    if value == "all":
        return True, [], []
    if isinstance(value, list):
        return False, _patterns(value, node, file, line, "featured"), []
    if isinstance(value, dict):
        lines = value.get("__lines__", {})
        unknown = [k for k in value if not str(k).startswith("__") and k not in ("include", "exclude")]
        if unknown:
            raise FileError(file, lines.get(unknown[0], line), FEATURED_SHAPE)
        everything, include = False, []
        if value.get("include") == "all":
            everything = True
        elif "include" in value:
            include = _patterns(value["include"], _child(node, "include"), file, lines.get("include", line), "include")
        exclude = _patterns(value["exclude"], _child(node, "exclude"), file, lines.get("exclude", line), "exclude") \
            if "exclude" in value else []
        return everything, include, exclude
    raise FileError(file, line, FEATURED_SHAPE)


def _order(value: list, node, file: str, line: int) -> list[tuple[str, int]]:
    """categories as a list: tags (or the categories' names) in the order the page shows them."""
    found: list[tuple[str, int]] = []
    for item, item_line in zip(value, _item_lines(node, len(value), line)):
        if not isinstance(item, str) or not item.strip():
            raise FileError(file, item_line, "categories lists tags in the order to show them, like [sales, marketing].")
        first = next((at for name, at in found if _same(name, item)), None)
        if first is not None:
            raise FileError(file, item_line, f"{item.strip()} is in categories twice, on lines {first} and {item_line}. Keep one."
                            if first != item_line else f"{item.strip()} is in categories twice. Keep one.")
        found.append((item.strip(), item_line))
    return found


def _categories(value: object, node, file: str, line: int) -> list[tuple[str, int, tuple[Pattern, ...]]]:
    import yaml

    from .files import items

    if not isinstance(value, dict):
        raise FileError(file, line, "categories maps each category to its metrics, like Growth: [gross_adds, spend]. Or it "
                                    "lists the metrics' tags in the order to show them, like [sales, marketing].")
    lines = value.get("__lines__", {})
    # Each name as written and its line, from the nodes: YAML makes 2025 a number and On true.
    written = [(k.value, k.start_mark.line + 1) for k, _ in node.value] if isinstance(node, yaml.MappingNode) else []
    found = []
    for position, (name, patterns) in enumerate(items(value)):
        text, name_line = written[position] if position < len(written) else (str(name), lines.get(name, line))
        if not isinstance(name, str):
            what = "true or false" if isinstance(name, bool) else "a number" if isinstance(name, (int, float)) else "nothing"
            raise FileError(file, name_line, f'{text} isn\'t a category name: YAML reads it as {what}. Quote it, '
                                             f'like "{text}": [gross_adds].')
        if not CATEGORY_NAME.match(name) or name.strip() != name:
            raise FileError(file, name_line, f'"{name}" isn\'t a category name. {CATEGORY_RULE}')
        found.append((name, name_line, tuple(_patterns(patterns, _child(node, name), file, name_line, name))))
    return found


_settings_cache: dict[str, tuple[object, Settings]] = {}
_settings_lock = threading.Lock()


def read(path: Path | None, file: str = "catalog.yml") -> Settings:
    """catalog.yml at `path`, cached until it changes; NONE when there is none.
    A file that can't be read is the check's to report: here it features nothing."""
    if path is None:
        return NONE
    from .workspace import _stamp

    stamp = _stamp(Path(path))
    if stamp is None:
        return NONE
    key = str(path)
    with _settings_lock:
        found = _settings_cache.get(key)
        if found is not None and found[0] == stamp:
            return found[1]
    try:
        settings = parse(Path(path).read_text(encoding="utf-8"), file)
    except (OSError, UnicodeDecodeError, ProjectError):
        settings = NONE
    with _settings_lock:
        _settings_cache[key] = (stamp, settings)
    return settings


# ---- where a workspace's catalog.yml is -----------------------------------------------------------------

_roots: dict[str, tuple[object, Path | None]] = {}


def file_for(ws: Any) -> tuple[Path | None, str]:
    """(catalog.yml's path, its name in messages): a bundle's own copy, else the
    project's (ml.yml's catalog: key), found from the folder the build serves."""
    folder = getattr(ws, "folder", None)
    if folder is not None:
        return Path(folder) / "catalog.yml", "catalog.yml"
    root = project_root(ws)
    if root is None:
        return None, "catalog.yml"
    project = _project(root)
    path = Path(project.catalog_file) if project is not None else root / "catalog.yml"
    try:
        name = path.relative_to(root).as_posix()
    except ValueError:
        name = path.name
    return path, name


def project_root(ws: Any) -> Path | None:
    """The project a workspace serves: the folder above data/ that holds ml.yml."""
    manifest = Path(getattr(ws, "manifest", "") or ".")
    for parent in manifest.parents:
        if (parent / "ml.yml").is_file():
            return parent
    return None


def _project(root: Path):
    from .project import load_project
    from .workspace import _stamp

    stamp = _stamp(root / "ml.yml")
    key = str(root)
    found = _roots.get(key)
    if found is not None and found[0] == stamp:
        return found[1]
    try:
        project = load_project(root)
    except Exception:  # noqa: BLE001 - ml.yml's mistakes are ml check's to report
        project = None
    _roots[key] = (stamp, project)
    return project


# ---- resolving (NEW-5.2, NEW-14.2) ----------------------------------------------------------------------

def resolve(ws: Any, metrics: Iterable[str] | None = None, *, catalog: Any = None) -> Curation:
    """Each metric's featured flag and category, with where each came from, the
    categories in the order the page shows them, and each metric's place in the
    list. Kept on the catalog (so it lives as long as the catalog does) for each
    catalog.yml and overrides, and made again when catalog.yml is read again: read()
    gives one Settings object per version of the file, which is what is compared."""
    from . import catalog as catalogs

    catalog = catalog if catalog is not None else catalogs.load(ws)
    path, name = file_for(ws)
    settings = read(path, name)
    overrides = getattr(ws, "overrides", None)
    key = (str(path), getattr(overrides, "id", ""))
    cache = catalog.__dict__.get("_curations")
    if cache is None:
        cache = {}
        object.__setattr__(catalog, "_curations", cache)  # a frozen dataclass: its fields never change
    cached = cache.get(key)
    found = cached[1] if cached is not None and cached[0] is settings else None
    if found is None:
        found = _resolve_all(catalog, settings, getattr(overrides, "settings", None) or {})
        if len(cache) >= 16:
            cache.clear()
        cache[key] = (settings, found)
    if metrics is None:
        return found
    wanted = [m for m in metrics if m in found.metrics]
    return Curation(metrics={m: found.metrics[m] for m in wanted}, categories=found.categories, order=found.order)


def _resolve_all(catalog: Any, settings: Settings, overrides: Any) -> Curation:
    entries = list(catalog.metrics)
    placements: dict[str, Placement] = {}
    listed: dict[str, int] = {}  # category -> its index in catalog.yml
    for i, (name, _, _) in enumerate(settings.categories):
        listed.setdefault(name, i)
    exact_category: dict[str, tuple[str, int]] = {}  # metric -> (category, its place in that list)
    for name, _, patterns in settings.categories:
        for position, pattern in enumerate(patterns):
            if pattern.exact and pattern.text not in exact_category:
                exact_category[pattern.text] = (name, position)
    every = overrides.get("*") or {}
    by_name = {entry["name"]: entry for entry in entries}
    shared = _shared_tags(entries)
    for entry in entries:
        metric = entry["name"]
        own = {**every, **(overrides.get(metric) or {})}
        featured, featured_from = _featured_of(entry, own, settings)
        category, category_from = _category_of(entry, own, settings, exact_category, shared)
        predicts = by_name.get(entry.get("predicts") or "")
        if predicts is not None and category_from in (None, "group", "tag"):  # nobody placed the forecast: beside its metric
            category, category_from = _category_of(predicts, {**every, **(overrides.get(predicts["name"]) or {})}, settings,
                                                   exact_category, shared)
        placements[metric] = Placement(featured, featured_from, category, category_from)
    used = {p.category for m, p in placements.items() if not (catalog.metric(m) or {}).get("hidden")}
    ordered = list(dict.fromkeys(name for name, _, _ in settings.categories if name in used))
    ordered += [c for name, _ in settings.order for c in sorted(used) if _same(name, c) and c not in ordered]
    ordered += sorted(c for c in used if c not in ordered and c != OTHER)
    if (OTHER in used and OTHER not in ordered) or not ordered:  # catalog.yml may place Other itself
        ordered.append(OTHER)
    index = {name: i for i, name in enumerate(ordered)}
    order = {}
    for position, entry in enumerate(entries):
        place = placements[entry["name"]]
        found = exact_category.get(entry["name"])
        within = found[1] if found and found[0] == place.category else len(entries) + position
        order[entry["name"]] = (index.get(place.category, len(ordered)), not place.featured, within, position)
    return Curation(metrics=placements, categories=tuple(ordered), order=order)


def _featured_of(entry: dict, own: dict, settings: Settings) -> tuple[bool, str | None]:
    if entry.get("hidden"):
        return False, None
    if isinstance(own.get("featured"), bool):
        return own["featured"], "override"
    if isinstance(entry.get("metaFeatured"), bool):
        return entry["metaFeatured"], "meta"
    name = entry["name"]
    if any(p.exact and p.text == name for p in settings.exclude):
        return False, "catalog"
    if any(p.exact and p.text == name for p in settings.include):
        return True, "catalog"
    if any(not p.exact and p.matches(entry) for p in settings.exclude):
        return False, "catalog"
    if settings.featured_all or any(not p.exact and p.matches(entry) for p in settings.include):
        return True, "catalog"
    return False, None


def _shared_tags(entries: list[dict]) -> set[str]:
    """Tags every metric has, like one set for the whole project in dbt_project.yml: they group nothing."""
    tags = [{str(tag) for tag in entry.get("tags") or []} for entry in entries if not entry.get("predicts")]
    return set.intersection(*tags) if len(tags) > 1 else set()


def _tag_of(entry: dict, settings: Settings, shared: set[str]) -> str | None:
    """The tag that is a metric's category: the first of catalog.yml's list that it has, else its
    first tag that not every metric has, else its first."""
    tags = [str(tag) for tag in entry.get("tags") or [] if str(tag).strip()]
    for name, _ in settings.order:
        for tag in tags:
            if _same(name, tag):
                return tag
    return next((tag for tag in tags if tag not in shared), tags[0] if tags else None)


def _category_of(entry: dict, own: dict, settings: Settings, exact: dict, shared: set[str] = frozenset()) -> tuple[str, str | None]:
    if isinstance(own.get("category"), str) and own["category"].strip():
        return own["category"].strip(), "override"
    if isinstance(entry.get("metaCategory"), str) and entry["metaCategory"].strip():
        return entry["metaCategory"].strip(), "meta"
    if entry["name"] in exact:
        return exact[entry["name"]][0], "catalog"
    for name, _, patterns in settings.categories:
        if any(not p.exact and p.matches(entry) for p in patterns):
            return name, "catalog"
    group = entry.get("group")
    if isinstance(group, str) and group.strip():
        return readable(group), "group"
    tag = None if settings.categories else _tag_of(entry, settings, shared)
    return (readable(tag), "tag") if tag else (OTHER, None)


def readable(name: str) -> str:
    """A tag or a dbt group as a category: growth_team, growth-team and growthTeam are Growth Team."""
    from .project import friendly_title

    return friendly_title(name.strip())[:40] if name.strip(" _-") else OTHER


def _same(one: str, other: str) -> bool:
    """Whether two spellings are one category: customer_success and "Customer Success"."""
    return readable(one).lower() == readable(other).lower()


# ---- checks (NEW-5.3, NEW-14.4) -------------------------------------------------------------------------


def check(project: Project, engine: Any) -> None:
    """catalog.yml against the build's metrics, and the featured, category and
    table_type settings in the project's YAML: ml build's check step and ml check.
    A pattern that matches nothing is printed and the build goes on; every other
    mistake fails it with its file and line."""
    for line in problems(project, engine):
        print(line, file=sys.stdout, flush=True)


def problems(project: Project, engine: Any) -> list[str]:
    """What check() prints (patterns that match nothing); raises for the rest."""
    from .catalog import build_catalog

    dbt = _dbt_manifest(project)
    semantic = _semantic(engine, project)
    entries = build_catalog(semantic, dbt, engine, ranges=False, warehouse=False)["metrics"] if semantic else []
    by_name = {e["name"]: e for e in entries}
    _check_meta(dbt, by_name)
    _check_table_types(dbt)
    path = Path(project.catalog_file) if getattr(project, "catalog_file", None) else project.root / "catalog.yml"
    if not path.is_file():
        return []
    try:
        name = path.relative_to(project.root).as_posix()
    except ValueError:
        name = path.name
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise FileError(name, 1, "catalog.yml isn't UTF-8 text. Save it as UTF-8.") from None
    settings = parse(text, name)
    names = list(by_name)
    printed = []
    said = [text for e in entries for text in (*(e.get("tags") or []), e.get("group"), e.get("metaCategory")) if text]
    for listed, line in settings.order:
        if not any(_same(listed, str(text)) for text in said) and not _same(listed, OTHER):
            printed.append(f"  ! {name}, line {line}: no metric has the tag {listed}.")
    seen_in: dict[str, tuple[str, int]] = {}
    groups = [("featured", p) for p in (*settings.include, *settings.exclude)] + \
        [(category, p) for category, _, patterns in settings.categories for p in patterns]
    for where, pattern in groups:
        if pattern.exact:
            if pattern.text not in by_name:
                raise FileError(name, pattern.line, f"No metric named {pattern.text}.{suggestion(pattern.text, names)}")
            entry = by_name[pattern.text]
            if where == "featured" and entry.get("hidden") and pattern in settings.include:
                raise FileError(name, pattern.line, f"{pattern.text} is hidden ({entry.get('file') or 'its file'}), so it "
                                                    "can't be featured. Remove it here, or unhide it.")
            if where != "featured":
                if pattern.text in seen_in and seen_in[pattern.text][0] != where:
                    first, first_line = seen_in[pattern.text]
                    raise FileError(name, pattern.line, f"{pattern.text} is in {first} (line {first_line}) and {where} "
                                                        f"(line {pattern.line}). Keep one.")
                seen_in.setdefault(pattern.text, (where, pattern.line))
        elif not any(pattern.matches(e) for e in entries):
            printed.append(f"  ! {name}, line {pattern.line}: {pattern.text} matches no metric.")
    return printed


def _semantic(engine: Any, project: Project) -> dict | None:
    for candidate in (getattr(engine, "manifest", None), getattr(project, "dbt_manifest", None)):
        if candidate is None:
            continue
        try:
            found = json.loads(Path(candidate).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(found, dict) and "metrics" in found:
            return found
    return None


def _dbt_manifest(project: Project) -> dict:
    for candidate in (Path(project.dbt_target) / "manifest.json", Path(project.data) / "dbt_manifest.json"):
        try:
            found = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(found, dict):
            return found
    return {}


def _check_meta(dbt: dict, entries: dict) -> None:
    """featured: yes in a metric's meta (NEW-5.3), and a category that can't be one."""
    for node in (dbt.get("metrics") or {}).values():
        if not isinstance(node, dict):
            continue
        meta = (node.get("config") or {}).get("meta") or node.get("meta") or {}
        if not isinstance(meta, dict):
            continue
        file = (entries.get(node.get("name")) or {}).get("file") or f"pipeline/{node.get('original_file_path') or 'models'}"
        if "featured" in meta and not isinstance(meta["featured"], bool):
            raise ProjectError(f"{file}: featured on {node.get('name')} must be true or false.")
        category = meta.get("category")
        if category is not None and (not isinstance(category, str) or not CATEGORY_NAME.match(category.strip())):
            raise ProjectError(f"{file}: category on {node.get('name')} must be a category name. {CATEGORY_RULE}")


def _check_table_types(dbt: dict) -> None:
    """table_type on a dbt model (NEW-14.4) is fact, dimension or other."""
    from .catalog import TABLE_TYPES, _file

    for node in (dbt.get("nodes") or {}).values():
        if not isinstance(node, dict) or node.get("resource_type") not in ("model", "seed", "snapshot"):
            continue
        meta = (node.get("config") or {}).get("meta") or node.get("meta") or {}
        if isinstance(meta, dict) and "table_type" in meta and meta["table_type"] not in TABLE_TYPES:
            where = _file(str(node.get("patch_path") or "").split("://", 1)[-1] or None) or \
                _file(node.get("original_file_path")) or "pipeline/models"
            raise ProjectError(f"{where}: table_type on {node.get('name')} must be fact, dimension or other.")


# ---- what curation registers: list_metrics' fields and the Models routes ------------------------------------


def _metric_fields(workspace: Any, info: Any) -> dict:
    """list_metrics' entries gain featured and category (Part 12, NEW-5.4)."""
    place = resolve(workspace).metrics.get(info.name)
    return {"featured": bool(place and place.featured), "category": place.category if place else OTHER}


FEATURED_GUIDE = "When a request doesn't name metrics, start with the featured ones (featured: true)."


def _register() -> None:
    from . import catalog, dashboard_api, tools
    from .dashboard_api import Route

    if _metric_fields not in tools.METRIC_FIELDS:
        tools.register_metric_fields(_metric_fields)
    # The featured guide sentence rides on describe_metric's registration (one paragraph per tool).
    tools.register_tool(catalog.describe_metric, read_only=True, guide=FEATURED_GUIDE)
    dashboard_api.register_route(Route("GET", "/models", catalog.models_route, "local and cloud", "explore"))
    dashboard_api.register_route(Route("GET", "/models/{name}", catalog.model_route, "local and cloud", "explore"))
    dashboard_api.register_route(Route("GET", "/models/{name}/sql", catalog.model_sql, "local and cloud", "explore"))
    dashboard_api.register_route(Route("POST", "/models/{name}/open", catalog.open_model, "local", "explore"))


_register()
