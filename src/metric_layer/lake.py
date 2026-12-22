"""Lake sources (contract Part 12, 12.3.7 NEW-24a; track CC4): `ml ingest` loads Parquet, CSV,
JSON Lines, Iceberg and Delta tables from S3, Google Cloud Storage, Azure or a folder in the
project into the raw store. No Python is needed: a lake source is `ingestion/<source>.yml` with a
`lake:` key and no `ingestion/<source>.py`.

    version: 1
    lake:
      url: s3://acme-lake/events/       # or gs://, az://, abfss://, or a folder in the project
      region: us-east-1
    tables:
      page_views: {path: page_views/*.parquet, load: new_files, primary_key: [view_id]}
      orders: {path: warehouse/orders, format: iceberg, load: cursor, cursor: updated_at}
      customers: {path: exports/customers.csv, load: replace}

How it fits PP-ingest's seams (12.5.3):

- `find(project)` is registered with `ingest.register_source_kind("lake", ...)`: it lists the
  .yml files in ingestion/ with a top-level `lake:` key, reading only their text.
- `lake` and `tables` are settings keys (`ingest_settings.register_keys`), so D22's own settings
  (start, lookback, schema, freshness, checks) work on a lake source unchanged, and every mistake
  names the file and the line.
- `make()` runs only in `ml ingest`'s child process. Before anything loads it checks every table:
  the credentials, the listing, an Iceberg table's metadata/, DuckDB's extensions. It returns a
  dlt source whose `ml_notes()` words the ingest line ("2 new files, 1,204 rows").

Each table is a dlt resource of its own. A `cursor` table declares dlt's incremental as a
parameter, so ml's backfills (`--start`), lookbacks and history floor (`start:`) set it as they set
any source's. A `new_files` table keeps the newest modification time it has read, and the files
at that time, in dlt's state under "incremental", so a full refresh rereads every file.

Builds never read the lake (Q-CC8): `ml ingest` copies it into the raw store. Importing this module
is cheap (no dlt, fsspec or DuckDB), because `ml build` and `ml freshness` find sources too.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Iterator, Mapping

from .files import FileError, ProjectError, check_keys, items, line_of, load_yaml, plain, suggestion

if TYPE_CHECKING:
    from .ingest import SourceFile
    from .ingest_settings import SourceSettings
    from .project import Project

__all__ = ["KIND", "LakeSource", "LakeTable", "Location", "check", "find", "make", "parse"]

KIND = "lake"
STORES = {"s3": "S3", "gs": "Google Cloud Storage", "az": "Azure", "abfss": "Azure"}
FILE_FORMATS = ("parquet", "csv", "jsonl")
TABLE_FORMATS = ("iceberg", "delta")
FORMATS = FILE_FORMATS + TABLE_FORMATS
EXTENSIONS = {".parquet": "parquet", ".csv": "csv", ".jsonl": "jsonl", ".ndjson": "jsonl"}
FOLDER_GLOBS = {"parquet": "*.parquet", "csv": "*.csv", "jsonl": "*.jsonl"}
LOADS = ("new_files", "cursor", "replace")
LAKE_KEYS = ("url", "region", "endpoint", "catalog")
TABLE_KEYS = ("path", "format", "load", "cursor", "primary_key", "columns", "csv")
CSV_KEYS = ("delimiter", "header", "quote", "encoding")
CATALOG_KEYS = ("type", "uri", "warehouse", "namespace")
ENCODINGS = ("utf-8", "utf-16", "latin-1")  # the CSV encodings a lake file may name
MAX_TABLES = 100
BATCH_ROWS = 100_000  # Iceberg and Delta: Arrow batches of at most this many rows (12.3.7)
FILE_BATCH_ROWS = 10_000
CSV_BLOCK_BYTES = 16 << 20  # pyarrow guesses each CSV column's type from its first block
COLUMN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
TABLE_NAME = re.compile(r"^[a-z](?:_?[a-z0-9]){0,62}\Z")  # rawstore.TABLE_NAME: dlt keeps it as it is
REGION = re.compile(r"^[a-z]{2,}(?:-[a-z0-9]+){1,4}\Z")
NAMESPACE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
LOCAL_ENDPOINT = re.compile(r"^http://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?/?\Z")
LAKE_KEY = re.compile(r"^lake[ \t]*:", re.MULTILINE)
EXTRA_MISSING = "Lake sources need the lake extra. Re-run the installer with ML_EXTRAS=lake."
EXTENSION_MB = {"httpfs": 19, "iceberg": 46, "delta": 80, "azure": 40, "aws": 10}  # measured (12.3.0)
# Whether ml downloads a DuckDB extension it needs (Iceberg and Delta tables only). Off until the
# user's yes (A-CC2): until then ml loads an extension only when it is already in ML_CACHE_DIR.
# ML_DUCKDB_EXTENSION_DOWNLOADS=0 keeps it off either way (tests, machines without the internet).
EXTENSION_DOWNLOADS = False
# A table's cursor before its first load: the shape of its values, older than any row ml loads.
FIRST_DAY = date(1900, 1, 1)
EMPTY_CURSOR = datetime(1900, 1, 1, tzinfo=timezone.utc)  # a cursor table with no file yet


# ---- what a lake file says --------------------------------------------------------------------


@dataclass(frozen=True)
class Catalog:
    """An Iceberg REST catalog (Polaris, Glue's REST endpoint, Unity, Nessie)."""

    uri: str
    warehouse: str
    namespace: str


@dataclass(frozen=True)
class Location:
    url: str  # as written: s3://acme-lake/events/, or ./lake/events
    scheme: str  # s3, gs, az, abfss, or file for a folder in the project
    region: str | None = None
    endpoint: str | None = None
    catalog: Catalog | None = None

    @property
    def remote(self) -> bool:
        return self.scheme != "file"


@dataclass(frozen=True)
class CsvOptions:
    delimiter: str = ","
    header: bool = True
    quote: str = '"'
    encoding: str = "utf-8"


@dataclass(frozen=True)
class LakeTable:
    name: str  # raw.<source>.<name>
    path: str  # as written: a glob, a folder or a file under url; namespace.table with a catalog
    format: str
    load: str
    cursor: str | None = None
    primary_key: tuple[str, ...] = ()
    columns: tuple[str, ...] = ()  # () keeps every column
    csv: CsvOptions | None = None
    line: int = 1

    @property
    def glob(self) -> str:
        """The files the table reads, under url: a folder means every file of its format in it."""
        if self.format not in FILE_FORMATS or _has_glob(self.path) or PurePosixPath(self.path).suffix:
            return self.path
        return f"{self.path.rstrip('/')}/**/{FOLDER_GLOBS[self.format]}"


@dataclass(frozen=True)
class LakeSource:
    name: str
    file: str  # ingestion/events.yml
    location: Location
    tables: tuple[LakeTable, ...]
    root: Path | None = field(default=None, compare=False)  # the project's folder, for a url that is a folder


def parse(settings: Mapping, file: str, line: int = 1) -> LakeSource:
    """The lake source a settings file describes. `settings` is load_yaml's mapping, whose
    mistakes are named at their own lines, or plain values, named at `line`. Raises FileError."""
    name = PurePosixPath(file).stem
    if not isinstance(settings, Mapping) or "lake" not in settings:
        raise FileError(file, line_of(settings, "tables", line),
                        "tables: goes with lake:, in a lake source. A Python source names its own tables.")
    location = _location(settings["lake"], file, line_of(settings, "lake", line))
    if settings.get("tables") is None:
        raise FileError(file, line_of(settings, "lake", line),
                        "A lake source needs tables:, the tables to load, like\n"
                        "tables:\n  page_views:\n    path: page_views/*.parquet")
    tables = _tables(settings["tables"], location, file, line_of(settings, "tables", line))
    return LakeSource(name, file, location, tables)


def _fail(file: str, line: int, message: str):
    raise FileError(file, line, message)


def _keys(mapping: Mapping, allowed: tuple[str, ...], file: str, line: int) -> None:
    def fail(key: str, message: str):
        _fail(file, line_of(mapping, key, line), message)

    check_keys(mapping, allowed, fail)


def _location(value: object, file: str, line: int) -> Location:
    if not isinstance(value, Mapping):
        _fail(file, line, "lake: holds the lake's url:, like\nlake:\n  url: s3://acme-lake/events/")
    _keys(value, LAKE_KEYS, file, line)
    url = value.get("url")
    if not isinstance(url, str) or not url.strip():
        _fail(file, line, "lake: needs url:, like url: s3://acme-lake/events/ or url: ./lake/events.")
    at = line_of(value, "url", line)
    scheme = _scheme(url, file, at)
    region = value.get("region")
    if region is not None:
        if scheme != "s3":
            _fail(file, line_of(value, "region", line), "region: is for S3 lakes (s3:// urls).")
        if not isinstance(region, str) or not REGION.match(region):
            _fail(file, line_of(value, "region", line), f"region: must be an AWS region, like us-east-1, not {region}.")
    endpoint = value.get("endpoint")
    if endpoint is not None:
        where = line_of(value, "endpoint", line)
        if scheme != "s3":
            _fail(file, where, "endpoint: is for S3-compatible stores, with an s3:// url (MinIO, Cloudflare R2, "
                               "or Google Cloud Storage's S3 endpoint with HMAC keys).")
        if not isinstance(endpoint, str) or not (endpoint.startswith("https://") or LOCAL_ENDPOINT.match(endpoint)):
            _fail(file, where, "endpoint: must be an https:// address (http:// only for this computer, like "
                               "http://localhost:9000).")
        if any(ch.isspace() for ch in endpoint) or "'" in endpoint or "\\" in endpoint:
            _fail(file, where, "endpoint: must be an address, with no spaces, quotes or backslashes.")
    catalog = _catalog(value["catalog"], file, line_of(value, "catalog", line)) if value.get("catalog") is not None \
        else None
    return Location(url=url, scheme=scheme, region=region, endpoint=endpoint, catalog=catalog)


def _scheme(url: str, file: str, line: int) -> str:
    if any(ch.isspace() for ch in url) or "\\" in url or "'" in url or '"' in url:
        _fail(file, line, "url: can't hold spaces, quotes or backslashes. Write folders with /, like ./lake/events.")
    match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://(.*)\Z", url)
    if match is None:
        if url.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", url):
            _fail(file, line, f"url: must be a folder in the project, like ./lake/events, not {url}.")
        if ".." in PurePosixPath(url).parts:
            _fail(file, line, "url: must be a folder in the project: .. would leave it.")
        return "file"
    scheme, rest = match.group(1).lower(), match.group(2)
    if scheme == "file":
        _fail(file, line, "file:// urls aren't allowed: give a folder in the project, like ./lake/events.")
    if scheme not in STORES:
        _fail(file, line, f"url: must be s3://, gs://, az:// or abfss://, or a folder in the project, not {scheme}://."
                          f"{suggestion(scheme, list(STORES))}")
    bucket = rest.split("/", 1)[0]
    if not bucket:
        _fail(file, line, f"url: needs a {'container' if scheme in ('az', 'abfss') else 'bucket'}, like "
                          f"{scheme}://{'container' if scheme in ('az', 'abfss') else 'bucket'}/prefix/.")
    if scheme == "abfss" and not re.match(r"^[^@/]+@[a-z0-9]{3,24}\.dfs\.core\.windows\.net\Z", bucket):
        _fail(file, line, "abfss:// urls are abfss://container@account.dfs.core.windows.net/prefix/.")
    if ".." in PurePosixPath(rest).parts:
        _fail(file, line, "url: can't hold .. segments.")
    return scheme


def _catalog(value: object, file: str, line: int) -> Catalog:
    if not isinstance(value, Mapping):
        _fail(file, line, "catalog: is an Iceberg REST catalog: {type: rest, uri: https://…, warehouse: …, namespace: …}.")
    _keys(value, CATALOG_KEYS, file, line)
    if value.get("type") != "rest":
        _fail(file, line_of(value, "type", line), "catalog: type: must be rest (an Iceberg REST catalog).")
    uri = value.get("uri")
    if not isinstance(uri, str) or not (uri.startswith("https://") or LOCAL_ENDPOINT.match(uri)) or \
            any(ch.isspace() for ch in uri) or "'" in uri:
        _fail(file, line_of(value, "uri", line), "catalog: uri: must be the catalog's https:// address.")
    warehouse = value.get("warehouse")
    if not isinstance(warehouse, str) or not warehouse.strip() or "'" in warehouse or "\\" in warehouse:
        _fail(file, line_of(value, "warehouse", line), "catalog: needs warehouse:, the catalog's warehouse name.")
    namespace = value.get("namespace")
    if not isinstance(namespace, str) or not NAMESPACE.match(namespace):
        _fail(file, line_of(value, "namespace", line), "catalog: needs namespace:, letters, digits and _.")
    return Catalog(uri, warehouse, namespace)


def _tables(value: object, location: Location, file: str, line: int) -> tuple[LakeTable, ...]:
    if not isinstance(value, Mapping) or not items(value):
        _fail(file, line, "tables: lists the tables to load, like\ntables:\n  page_views:\n    path: page_views/*.parquet")
    entries = items(value)
    if len(entries) > MAX_TABLES:
        _fail(file, line, f"A lake source loads at most {MAX_TABLES} tables; this one lists {len(entries)}.")
    found = []
    for name, spec in entries:
        at = line_of(value, str(name), line)
        if not isinstance(name, str) or not TABLE_NAME.match(name):
            _fail(file, at, f"{name} can't be a table name: lowercase letters and digits, words joined by single _, "
                            "starting with a letter, at most 63 characters.")
        found.append(_table(name, spec if spec is not None else {}, location, file, at))
    return tuple(found)


def _table(name: str, spec: object, location: Location, file: str, line: int) -> LakeTable:
    if not isinstance(spec, Mapping):
        _fail(file, line, f"{name}: holds the table's settings, like\n{name}:\n  path: {name}/*.parquet")
    _keys(spec, TABLE_KEYS, file, line)

    def at(key: str) -> int:
        return line_of(spec, key, line)

    path = spec.get("path", name)
    if not isinstance(path, str) or not path.strip():
        _fail(file, at("path"), f"{name}: path: must be a glob, a folder or a file under the lake's url.")
    path = path.strip()
    if location.catalog is not None:
        if not re.match(r"^(?:[A-Za-z_][A-Za-z0-9_]{0,127}\.)?[A-Za-z_][A-Za-z0-9_]{0,127}\Z", path):
            _fail(file, at("path"), f"{name}: with a catalog, path: is the table's name in it, like "
                                    f"{location.catalog.namespace}.{name}.")
    else:
        _relative_path(name, path, file, at("path"))
    format_ = spec.get("format")
    if format_ is None:
        format_ = "iceberg" if location.catalog is not None else EXTENSIONS.get(PurePosixPath(path).suffix.lower())
        if format_ is None:
            _fail(file, at("path"), f"{name}: give its format: (parquet, csv, jsonl, iceberg or delta). Its path "
                                    f"{path} doesn't end in a file extension that says.")
    elif format_ not in FORMATS:
        _fail(file, at("format"), f"{name}: format: must be parquet, csv, jsonl, iceberg or delta, not {format_}."
                                  f"{suggestion(str(format_), list(FORMATS))}")
    if location.catalog is not None and format_ != "iceberg":
        _fail(file, at("format"), f"{name}: a catalog holds Iceberg tables, so format: must be iceberg.")
    cursor = spec.get("cursor")
    if cursor is not None and (not isinstance(cursor, str) or not COLUMN.match(cursor)):
        _fail(file, at("cursor"), f"{name}: cursor: must be a column's name, like updated_at.")
    load = spec.get("load")
    if load is None:
        load = "cursor" if cursor else ("new_files" if format_ in FILE_FORMATS else "replace")
    elif load not in LOADS:
        _fail(file, at("load"), f"{name}: load: must be new_files, cursor or replace, not {load}."
                                f"{suggestion(str(load), list(LOADS))}")
    if load == "new_files" and format_ not in FILE_FORMATS:
        _fail(file, at("load"), f"{name} is an {format_} table, so load: new_files doesn't apply: it is for files. "
                                "Use cursor or replace.")
    if load == "cursor" and not cursor:
        _fail(file, at("load"), f"{name}: load: cursor needs cursor:, the column that grows, like cursor: updated_at.")
    if cursor and load != "cursor":
        _fail(file, at("cursor"), f"{name}: cursor: goes with load: cursor.")
    primary_key = _columns(spec.get("primary_key"), f"{name}: primary_key:", file, at("primary_key"))
    columns = _columns(spec.get("columns"), f"{name}: columns:", file, at("columns"))
    if columns:
        for kept, what in [(c, "primary_key") for c in primary_key] + ([(cursor, "cursor")] if cursor else []):
            if kept not in columns:
                _fail(file, at("columns"), f"{name}: columns: must keep its {what} {kept}.")
    csv = None
    if spec.get("csv") is not None:
        if format_ != "csv":
            _fail(file, at("csv"), f"{name}: csv: is for CSV tables.")
        csv = _csv(spec["csv"], name, file, at("csv"))
    elif format_ == "csv":
        csv = CsvOptions()
    return LakeTable(name=name, path=path, format=format_, load=load, cursor=cursor, primary_key=primary_key,
                     columns=columns, csv=csv, line=line)


def _relative_path(name: str, path: str, file: str, line: int) -> None:
    if "://" in path:
        _fail(file, line, f"{name}: path: is under the lake's url, so it has no scheme like s3://.")
    if path.startswith("/") or "\\" in path or re.match(r"^[A-Za-z]:", path):
        _fail(file, line, f"{name}: path: is under the lake's url: no leading /, and folders written with /.")
    if ".." in PurePosixPath(path).parts:
        _fail(file, line, f"{name}: path: can't leave the lake's url (..).")
    if any(ch in path for ch in "'\"\n\r\t"):
        _fail(file, line, f"{name}: path: can't hold quotes or line breaks.")


def _columns(value: object, what: str, file: str, line: int) -> tuple[str, ...]:
    if value is None:
        return ()
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and COLUMN.match(n) for n in names):
        _fail(file, line, f"{what} must be a list of column names, like [view_id].")
    if len(set(names)) != len(names):
        _fail(file, line, f"{what} names a column twice.")
    return tuple(names)


def _csv(value: object, name: str, file: str, line: int) -> CsvOptions:
    if not isinstance(value, Mapping):
        _fail(file, line, f"{name}: csv: holds delimiter:, header:, quote: and encoding:.")
    _keys(value, CSV_KEYS, file, line)
    options = CsvOptions()
    delimiter = value.get("delimiter", options.delimiter)
    if not isinstance(delimiter, str) or len(delimiter) != 1 or delimiter in "\r\n\"'":
        _fail(file, line_of(value, "delimiter", line), f"{name}: csv: delimiter: must be one character, like ; or \"\\t\".")
    header = value.get("header", options.header)
    if not isinstance(header, bool):
        _fail(file, line_of(value, "header", line), f"{name}: csv: header: must be true or false.")
    quote = value.get("quote", options.quote)
    if not isinstance(quote, str) or len(quote) != 1 or quote in "\r\n":
        _fail(file, line_of(value, "quote", line), f"{name}: csv: quote: must be one character, like \".")
    encoding = str(value.get("encoding", options.encoding)).lower().replace("_", "-")
    encoding = {"utf8": "utf-8", "utf16": "utf-16", "latin1": "latin-1", "iso-8859-1": "latin-1"}.get(encoding, encoding)
    if encoding not in ENCODINGS:
        _fail(file, line_of(value, "encoding", line), f"{name}: csv: encoding: must be utf-8, utf-16 or latin-1.")
    return CsvOptions(delimiter=delimiter, header=header, quote=quote, encoding=encoding)


def _has_glob(path: str) -> bool:
    return any(ch in path for ch in "*?[")


# ---- the settings keys (ingest_settings.register_keys) ----------------------------------------

_seen: dict[str, Path] = {}  # "ingestion/events.yml" -> its path, from the last find(): exact lines


def _parse_key(key: str, value: object, file: str, line: int) -> object:
    """lake: and tables: as the file gives them; _check_settings parses them together."""
    if not isinstance(value, Mapping):
        _fail(file, line, "lake: holds the lake's url:, like\nlake:\n  url: s3://acme-lake/events/" if key == "lake" else
                          "tables: lists the tables to load, like\ntables:\n  page_views:\n    path: page_views/*.parquet")
    return value


def _check_settings(settings: SourceSettings) -> None:
    """The whole lake source, when a settings file has lake: or tables: (D22's keys included)."""
    file = settings.file or f"ingestion/{settings.source}.yml"
    raw = _annotated(settings)
    if raw is None:  # plain values: every mistake at its top-level key's line
        raw = {key: settings.extra[key] for key in ("lake", "tables") if key in settings.extra}
        raw["__lines__"] = {key: settings.line(key) for key in ("lake", "tables")}
        raw["__line__"] = 1
    source = parse(raw, file)
    if settings.lookback is not None:
        if not any(table.load == "cursor" for table in source.tables):
            _fail(file, settings.line("lookback"), f"lookback: re-reads rows of tables with load: cursor, and "
                                                   f"{source.name} has none.")
        for table in source.tables:
            if table.load == "cursor" and not table.primary_key:
                _fail(file, table.line, _keyless(table.name, "lookback: re-reads rows"))


def _keyless(table: str, what: str) -> str:
    return (f"{table}: {what}, so it needs a primary_key, the columns that make a row the same row, for the rows "
            "read again to replace the old ones.")


def _annotated(settings: SourceSettings) -> dict | None:
    """The settings file as load_yaml reads it, for exact lines: only when it holds the very
    values being checked (the file find() saw, unchanged)."""
    path = _seen.get(settings.file or "")
    if path is None:
        return None
    try:
        raw = load_yaml(path.read_text(encoding="utf-8"), settings.file)
    except (OSError, UnicodeDecodeError, ProjectError):
        return None
    if not isinstance(raw, dict):
        return None
    for key in ("lake", "tables"):
        if plain(raw.get(key)) != (plain(settings.extra.get(key)) if key in settings.extra else None):
            return None
    return raw


# ---- finding lake sources (ingest.register_source_kind) ---------------------------------------


def find(project: Project) -> list[SourceFile]:
    """Every ingestion/<source>.yml with a top-level lake: key, in name order. Reads text only."""
    from .ingest import SourceFile, _sample_tables

    folder = project.ingestion
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.yml")):
        if path.name.startswith(("_", ".")) or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue  # ingest_settings says what is wrong when it reads the file
        text = text.removeprefix("\ufeff")  # Notepad's byte order mark
        key = LAKE_KEY.search(text)
        if key is None:
            continue
        file = path.relative_to(project.root).as_posix()
        _seen[file] = path
        python = path.with_suffix(".py")
        if python.is_file():
            raise FileError(file, text.count("\n", 0, key.start()) + 1,
                            f"{path.stem} has a Python source (ingestion/{python.name}) and a lake: key. Keep one.")
        samples = folder / "samples" / path.stem
        found.append(SourceFile(path.stem, path, samples, _sample_tables(project, samples), KIND))
    return found


def check(project: Project) -> list[str]:
    """What ml check says about the project's lake sources: each mistake with its file and line,
    a missing lake extra, a folder that isn't there."""
    try:
        files = find(project)
    except ProjectError as error:
        return [str(error)]
    problems = []
    for found in files:
        file = found.path.relative_to(project.root).as_posix()
        try:
            raw = load_yaml(found.path.read_text(encoding="utf-8"), file)
            source = replace(parse(raw if isinstance(raw, dict) else {}, file), root=project.root)
        except (ProjectError, OSError, UnicodeDecodeError) as error:
            problems.append(str(error))
            continue
        if _missing_packages(source):
            problems.append(f"{file}: {EXTRA_MISSING}")
        if source.location.scheme == "file" and not _folder(source).is_dir():
            problems.append(f"{file}: {source.location.url} isn't a folder in the project (lake.url).")
    return problems


# ---- credentials ------------------------------------------------------------------------------


def credentials_for(project: Project, name: str, given: Mapping[str, str]) -> dict[str, str]:
    """SOURCES__<SOURCE>__CREDENTIALS__* (what ml ingest gives make) over .dlt/secrets.toml's
    [sources.<source>.credentials], with upper-case keys (AWS_ACCESS_KEY_ID)."""
    found: dict[str, str] = {}
    sources = _toml(project).get("sources")
    table = sources.get(name) if isinstance(sources, dict) else None
    for section, prefix in (("credentials", ""), ("catalog", "CATALOG__")):
        values = table.get(section) if isinstance(table, dict) else None
        if isinstance(values, dict):
            found.update({prefix + str(k).upper(): str(v) for k, v in values.items() if not isinstance(v, (dict, list))})
    found.update({str(k).upper(): str(v) for k, v in given.items() if v})
    catalog = f"SOURCES__{name.upper()}__CATALOG__"
    found.update({"CATALOG__" + k[len(catalog):]: v for k, v in os.environ.items() if k.startswith(catalog) and v})
    return found


def _toml(project: Project) -> dict:
    path = project.root / ".dlt" / "secrets.toml"
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}  # dlt says what is wrong with it


def _needs(source: str, key: str) -> ProjectError:
    return ProjectError(f"{source} needs {key}. Set SOURCES__{source.upper()}__CREDENTIALS__{key}, or add it to "
                        ".dlt/secrets.toml. In the cloud, add it as a secret variable on the environment.")


def store_options(source: LakeSource, credentials: Mapping[str, str]) -> dict[str, Any]:
    """The fsspec filesystem's options for the lake's store, from the credentials (12.3.7's
    table). No network: the filesystem connects when it first lists."""
    scheme, name = source.location.scheme, source.name
    if scheme == "s3":
        options: dict[str, Any] = {}
        key, secret = credentials.get("AWS_ACCESS_KEY_ID"), credentials.get("AWS_SECRET_ACCESS_KEY")
        if key or secret:
            if not key:
                raise _needs(name, "AWS_ACCESS_KEY_ID")
            if not secret:
                raise _needs(name, "AWS_SECRET_ACCESS_KEY")
            options.update(key=key, secret=secret)
            if credentials.get("AWS_SESSION_TOKEN"):
                options["token"] = credentials["AWS_SESSION_TOKEN"]
        client = {k: v for k, v in (("region_name", source.location.region),
                                    ("endpoint_url", source.location.endpoint)) if v}
        if client:
            options["client_kwargs"] = client
        return options  # without keys: the machine's AWS profile (AWS_PROFILE), as the AWS tools read it
    if scheme == "gs":
        email, private = credentials.get("CLIENT_EMAIL"), credentials.get("PRIVATE_KEY")
        if email or private:
            for needed in ("PROJECT_ID", "CLIENT_EMAIL", "PRIVATE_KEY"):
                if not credentials.get(needed):
                    raise _needs(name, needed)
            return {"project": credentials["PROJECT_ID"], "token": {
                "type": "service_account", "project_id": credentials["PROJECT_ID"], "client_email": email,
                "private_key": private.replace("\\n", "\n"), "token_uri": "https://oauth2.googleapis.com/token"}}
        return {}  # without them: the machine's Google credentials
    if scheme in ("az", "abfss"):
        account = credentials.get("AZURE_STORAGE_ACCOUNT_NAME") or _abfss_account(source.location.url)
        if not account:
            raise _needs(name, "AZURE_STORAGE_ACCOUNT_NAME")
        options = {"account_name": account}
        if credentials.get("AZURE_STORAGE_ACCOUNT_KEY"):
            options["account_key"] = credentials["AZURE_STORAGE_ACCOUNT_KEY"]
        elif credentials.get("AZURE_STORAGE_SAS_TOKEN"):
            options["sas_token"] = credentials["AZURE_STORAGE_SAS_TOKEN"]
        else:
            raise _needs(name, "AZURE_STORAGE_ACCOUNT_KEY")
        return options
    return {}


def _abfss_account(url: str) -> str | None:
    match = re.match(r"^abfss://[^@/]+@([a-z0-9]+)\.dfs\.core\.windows\.net", url)
    return match.group(1) if match else None


# ---- the store: an fsspec filesystem and the lake's folder in it ------------------------------


def _missing_packages(source: LakeSource) -> list[str]:
    """The lake extra's packages this source needs: pyarrow always (every table loads Arrow
    batches, or reads them to find its cursor's type), and the store's fsspec library."""
    needed = {"pyarrow"}
    needed.update({"s3": ["s3fs"], "gs": ["gcsfs"], "az": ["adlfs"], "abfss": ["adlfs"]}.get(source.location.scheme, []))
    return sorted(name for name in needed if importlib.util.find_spec(name) is None)


def _folder(source: LakeSource) -> Path:
    if source.root is None:
        raise ProjectError(f"{source.name}: the lake's folder needs the project's folder.")
    return (source.root / source.location.url).resolve()


def _store(source: LakeSource, credentials: Mapping[str, str]):
    """(filesystem, the lake's folder in it, with no scheme and no trailing /)."""
    location = source.location
    if location.scheme == "file":
        import fsspec

        folder = _folder(source)
        root = source.root.resolve()
        if folder != root and root not in folder.parents:
            raise ProjectError(f"{source.name}: {location.url} leaves the project through a link (lake.url in "
                               f"{source.file}).")
        if not folder.is_dir():
            raise ProjectError(f"{source.name}: {location.url} isn't a folder in the project (lake.url in "
                               f"{source.file}).")
        return fsspec.filesystem("file"), folder.as_posix().rstrip("/")
    options = store_options(source, credentials)
    rest = location.url.split("://", 1)[1].strip("/")
    if location.scheme == "s3":
        import s3fs

        return s3fs.S3FileSystem(skip_instance_cache=True, **options), rest
    if location.scheme == "gs":
        import gcsfs

        return gcsfs.GCSFileSystem(skip_instance_cache=True, **options), rest
    import adlfs

    container, _, prefix = rest.partition("/")
    container = container.split("@", 1)[0]  # abfss://container@account.dfs.core.windows.net/prefix
    return adlfs.AzureBlobFileSystem(skip_instance_cache=True, **options), f"{container}/{prefix}".rstrip("/")


def _listed(source: LakeSource, error: BaseException) -> ProjectError | None:
    """The contract's sentence for a store that refused or found no credentials, or None."""
    names = {type(item).__name__ for item in _chain(error)}
    url = source.location.url
    if names & {"NoCredentialsError", "PartialCredentialsError", "DefaultCredentialsError", "CredentialRetrievalError"}:
        return _needs(source.name, {"s3": "AWS_ACCESS_KEY_ID", "gs": "CLIENT_EMAIL"}.get(source.location.scheme,
                                                                                          "AZURE_STORAGE_ACCOUNT_KEY"))
    status = next((getattr(item, "status", None) or getattr(item, "code", None) for item in _chain(error)
                   if isinstance(getattr(item, "status", None) or getattr(item, "code", None), int)), None)
    if isinstance(error, PermissionError) or status == 403 or "AccessDenied" in str(error) or \
            "ClientAuthenticationError" in names:
        need = {"s3": "The key needs s3:ListBucket and s3:GetObject on it.",
                "gs": "The service account needs storage.objects.list and storage.objects.get on it."}.get(
            source.location.scheme, "The key needs read and list access to it.")
        return ProjectError(f"{url} answered 403 Access Denied. {need}")
    if isinstance(error, FileNotFoundError) and source.location.remote:
        return ProjectError(f"{url} doesn't exist, or the key can't see it.")
    return None


def _chain(error: BaseException) -> list[BaseException]:
    found, current = [], error
    while current is not None and current not in found and len(found) < 20:
        found.append(current)
        current = current.__cause__ or current.__context__
    return found


@dataclass(frozen=True)
class _File:
    path: str  # in the store, no scheme
    relative: str  # under the lake's url, with /: what a new_files table's state keeps
    modified: datetime
    size: int | None = None


def _files(source: LakeSource, table: LakeTable, fs, base: str) -> list[_File]:
    """The table's files now, oldest first. Files under a name that starts with . or _ are left
    out, folders too (Spark's _SUCCESS and _temporary/, .crc files). A path that names a folder
    with an extension (Spark's page_views.parquet/) means the files in it."""
    pattern = table.glob
    if table.format in FILE_FORMATS and not _has_glob(table.path) and PurePosixPath(table.path).suffix:
        try:
            if fs.isdir(f"{base}/{table.path.strip('/')}"):
                pattern = f"{table.path.strip('/')}/**/{FOLDER_GLOBS[table.format]}"
        except Exception as error:  # noqa: BLE001 - the store's own errors, said in the contract's words
            raise (_listed(source, error) or error) from None
    try:
        found = fs.glob(f"{base}/{pattern}", detail=True)
    except Exception as error:  # noqa: BLE001
        listed = _listed(source, error)
        if listed is not None:
            raise listed from None
        raise
    folder = _folder(source).resolve() if source.location.scheme == "file" else None
    files = []
    for path, info in (found.items() if isinstance(found, dict) else []):
        relative = _under(base, str(path))
        link = folder is not None and info.get("islink") is True  # fsspec lists a linked file as "other"
        if (info.get("type", "file") != "file" and not link) or relative is None or \
                any(part.startswith((".", "_")) for part in PurePosixPath(relative).parts):
            continue
        if folder is not None:  # a link, of a file or of a folder above it, must stay inside the lake's folder
            real = Path(str(path)).resolve()
            if folder not in real.parents:
                raise ProjectError(f"{source.name}.{table.name}: {relative} leads out of {source.location.url} "
                                   "through a link.")
            if not real.is_file():
                continue
        size = info.get("size")
        files.append(_File(str(path), relative, _modified(info), size if isinstance(size, int) else None))
    return sorted(files, key=lambda f: (f.modified, f.relative))


def _under(base: str, path: str) -> str | None:
    """A listed path under the lake's url, with /; None for one outside it."""
    base, path = base.replace("\\", "/").rstrip("/"), path.replace("\\", "/")
    if path.startswith(base + "/"):
        return path[len(base) + 1:]
    return None


def _modified(info: Mapping) -> datetime:
    for key in ("mtime", "LastModified", "last_modified", "updated", "modified"):
        value = info.get(key)
        if value is None:
            continue
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, tz=timezone.utc)
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return datetime(1970, 1, 1, tzinfo=timezone.utc)


# ---- reading files ------------------------------------------------------------------------------


def _batches(source: LakeSource, table: LakeTable, fs, path: str) -> Iterator[Any]:
    """One file's rows: Arrow batches (Parquet, CSV) or lists of dicts (JSON Lines), with only
    the table's columns when it names them."""
    shown = f"{source.name}.{table.name}: {_shown(source, path)}"
    with fs.open(path, "rb") as handle:
        if table.format == "parquet":
            import pyarrow.parquet as pq

            parquet = pq.ParquetFile(handle)
            missing = [c for c in table.columns if c not in parquet.schema_arrow.names]
            if missing:
                raise ProjectError(f"{shown} has no column {missing[0]} (columns: in {source.file}).")
            yield from parquet.iter_batches(batch_size=FILE_BATCH_ROWS, columns=list(table.columns) or None)
        elif table.format == "csv":
            yield from _csv_batches(source, table, handle, shown)
        else:
            yield from _jsonl_batches(table, handle, shown)


def _csv_batches(source: LakeSource, table: LakeTable, handle, shown: str) -> Iterator[Any]:
    """Arrow batches from pyarrow's CSV reader, streaming, in the file's encoding."""
    import pyarrow as pa
    import pyarrow.csv as pa_csv

    options = table.csv or CsvOptions()
    read = pa_csv.ReadOptions(encoding=options.encoding, autogenerate_column_names=not options.header,
                              block_size=CSV_BLOCK_BYTES)
    parse = pa_csv.ParseOptions(delimiter=options.delimiter, quote_char=options.quote)
    convert = pa_csv.ConvertOptions(include_columns=list(table.columns) or None)
    try:
        reader = pa_csv.open_csv(handle, read_options=read, parse_options=parse, convert_options=convert)
        while True:
            try:
                yield reader.read_next_batch()
            except StopIteration:
                return
    except (pa.ArrowInvalid, pa.ArrowKeyError, UnicodeDecodeError) as error:
        text = str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
        missing = re.search(r"Column '([^']+)' in include_columns does not exist", text)
        if missing:
            raise ProjectError(f"{shown} has no column {missing.group(1)} (columns: in {source.file}).") from None
        raise ProjectError(f"{shown} can't be read as CSV ({text[:160]}).") from None


def _jsonl_batches(table: LakeTable, handle, shown: str) -> Iterator[list[dict]]:
    rows: list[dict] = []
    for number, line in enumerate(io.TextIOWrapper(handle, encoding="utf-8"), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            raise ProjectError(f"{shown}, line {number} isn't JSON.") from None
        if not isinstance(row, dict):
            raise ProjectError(f"{shown}, line {number} isn't a JSON object.")
        rows.append({column: row.get(column) for column in table.columns} if table.columns else row)
        if len(rows) >= FILE_BATCH_ROWS:
            yield rows
            rows = []
    if rows:
        yield rows


def _quoted(name: str) -> str:
    if not COLUMN.match(name):
        raise ProjectError(f"{name} isn't a column name ml can write into SQL.")
    return f'"{name}"'


def _shown(source: LakeSource, path: str) -> str:
    """A file as people name it: under the lake's url."""
    if source.location.scheme == "file" and source.root is not None:
        try:
            return Path(path).resolve().relative_to(source.root.resolve()).as_posix()
        except ValueError:
            return PurePosixPath(path).name
    scheme = source.location.scheme
    return f"{scheme}://{path}" if scheme != "abfss" else path


# ---- a cursor's first value ---------------------------------------------------------------------


def _first_value(kind: str, example: object) -> object:
    """A value older than any row, in the shape of the cursor's own values (so ml's backfills
    and floors write theirs the same way, ingest_resources._value_like)."""
    if kind == "date":
        return FIRST_DAY
    if kind == "timestamp":
        aware = isinstance(example, datetime) and example.tzinfo is not None
        return datetime(1900, 1, 1, tzinfo=timezone.utc) if aware else datetime(1900, 1, 1)
    if kind == "number":  # the type's own least value (_arrow_kind), else a Python int's or float's
        return example if example is not None else -(2 ** 62)
    if kind == "date_text":
        return "1900-01-01"
    if kind == "timestamp_text":  # the example's own layout and offset: 2026-12-17T08:00:00Z
        text = str(example)
        fraction = re.match(r"\.\d+", text[19:])
        tail = text[19 + (fraction.end() if fraction else 0):]
        return "1900-01-01" + text[10] + "00:00:00" + ("." + "0" * (fraction.end() - 1) if fraction else "") + tail
    raise ProjectError("unknown cursor kind")


def _kind_of(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return "timestamp"
    if isinstance(value, date):
        return "date"
    if isinstance(value, (int, float)):
        return "number_float" if isinstance(value, float) else "number"
    if isinstance(value, str):
        text = value.strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}\Z", text):
            return "date_text"
        if re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}", text):
            try:
                datetime.fromisoformat(text.replace("Z", "+00:00"))
                return "timestamp_text"
            except ValueError:
                return None
    return None


def _arrow_kind(arrow_type) -> tuple[str | None, object]:
    """(kind, example) for an Arrow type."""
    import pyarrow as pa

    if pa.types.is_timestamp(arrow_type):
        return "timestamp", datetime(2000, 1, 1, tzinfo=timezone.utc) if arrow_type.tz else datetime(2000, 1, 1)
    if pa.types.is_date(arrow_type):
        return "date", None
    if pa.types.is_integer(arrow_type):  # the type's least value: dlt compares in the column's own type
        return "number", 0 if pa.types.is_unsigned_integer(arrow_type) else -(2 ** (arrow_type.bit_width - 1))
    if pa.types.is_floating(arrow_type):
        return "number", float("-inf")
    if pa.types.is_decimal(arrow_type):
        from decimal import Decimal

        digits = arrow_type.precision - arrow_type.scale
        return "number", -Decimal(("9" * digits or "0") + ("." + "9" * arrow_type.scale if arrow_type.scale else ""))
    return None, None


def _cursor_start(source: LakeSource, table: LakeTable, fs, files: list[_File]) -> object:
    """The cursor's first value, read from the first file's own type for the column."""
    for item in files:
        with fs.open(item.path, "rb") as handle:
            if table.format == "parquet":
                import pyarrow.parquet as pq

                schema = pq.ParquetFile(handle).schema_arrow
                if table.cursor not in schema.names:
                    raise ProjectError(f"{source.name}.{table.name}: {_shown(source, item.path)} has no column "
                                       f"{table.cursor} (cursor: in {source.file}).")
                kind, example = _arrow_kind(schema.field(table.cursor).type)
            elif table.format == "csv":
                batch = next(iter(_csv_batches(source, replace(table, columns=(table.cursor,)), handle,
                                               f"{source.name}.{table.name}: {_shown(source, item.path)}")), None)
                if batch is None:
                    continue
                kind, example = _arrow_kind(batch.schema.field(table.cursor).type)
            else:
                rows = next(iter(_jsonl_batches(replace(table, columns=()), handle, item.path)), [])
                values = [row.get(table.cursor) for row in rows if row.get(table.cursor) is not None]
                if not values:
                    continue
                kind, example = _kind_of(values[0]), values[0]
                if kind == "number_float":  # JSON's numbers are Python's: an int's least is any int
                    kind, example = "number", float("-inf")
                elif kind == "number":
                    example = None
        if kind is None:
            raise ProjectError(f"{source.name}.{table.name}'s cursor {table.cursor} holds values ml can't order as "
                               "dates, times or numbers.")
        return _first_value(kind, example)
    # No file yet: nothing loads, and the cursor stands in as a timestamp, so a lookback or a
    # backfill of the source isn't refused for want of its type (the next file shows the real one).
    return EMPTY_CURSOR


# ---- the dlt source (ml ingest's child process only) -------------------------------------------


@dataclass
class _Tally:
    """What each table read on this load, for its words in the ingest line."""

    source: LakeSource
    files: dict[str, int] = field(default_factory=dict)  # new_files tables: files read
    after: dict[str, object] = field(default_factory=dict)  # cursor tables: where this load started
    empty: list[LakeTable] = field(default_factory=list)  # file tables no file matches

    def notes(self) -> dict:
        try:
            import dlt

            trace = dlt.current.pipeline().last_trace
            counts = dict(trace.last_normalize_info.row_counts) if trace and trace.last_normalize_info else {}
        except Exception:  # noqa: BLE001 - no counts: the words say files and where they started
            counts = {}
        tables, warnings = {}, []
        for table in self.source.tables:
            for child in (name for name in counts if name.startswith(f"{table.name}__")):  # JSON's nested lists
                tables[child] = _plural(int(counts[child]), "row")
            if table in self.empty:
                warnings.append(f"{self.source.name}.{table.name}: no files match {table.path}.")
                tables[table.name] = "no files, nothing changed"  # shown when the table is there from before
                continue
            rows = _plural(int(counts.get(table.name, 0)), "row")
            if table.load == "new_files":
                tables[table.name] = f"{_plural(self.files.get(table.name, 0), 'new file')}, {rows}"
            elif table.load == "cursor":
                after = self.after.get(table.name)
                tables[table.name] = rows + (f" after {_when(after)}" if after is not None else "")
            else:
                tables[table.name] = f"{rows} (replaced)"
        return {"tables": tables, "warnings": warnings}


def _plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def _when(value: object) -> str:
    """17 Dec 08:00 UTC (a time with a zone, in UTC), 17 Dec 08:00, 17 Dec, or the value as it is."""
    text = value.isoformat() if hasattr(value, "isoformat") else str(value)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    zone = ""
    if moment.tzinfo is not None:
        moment, zone = moment.astimezone(timezone.utc), " UTC"
    day = f"{moment.day} {moment:%b}" + ("" if moment.year == datetime.now().year else f" {moment.year}")
    if isinstance(value, date) and not isinstance(value, datetime) or re.match(r"^\d{4}-\d{2}-\d{2}\Z", text):
        return day
    return f"{day} {moment:%H:%M}{zone}"


FILE_TIME = "_ml_file_modified"  # a new_files table with a key: the time of the file each row came from


def _hints(table: LakeTable) -> dict:
    """The resource's dlt hints. A table that merges keeps a key's newest row when one load reads
    it twice: by its cursor (a restated row, a lookback's window), or, for new files, by the
    time of the file it came from (the first load, a full refresh), in FILE_TIME."""
    hints = {"name": table.name, "write_disposition": _disposition(table), "primary_key": list(table.primary_key) or None}
    if table.primary_key and table.load == "cursor":
        hints["columns"] = {table.cursor: {"dedup_sort": "desc"}}
    elif table.primary_key and table.load == "new_files":
        hints["columns"] = {FILE_TIME: {"data_type": "timestamp", "dedup_sort": "desc"}}
    return hints


def _with_file_time(batch, modified: datetime):
    """The batch with the time of the file it came from, in FILE_TIME."""
    if isinstance(batch, list):
        return [{**row, FILE_TIME: modified} for row in batch]
    import pyarrow as pa

    return batch.append_column(FILE_TIME, pa.array([modified] * batch.num_rows, pa.timestamp("us", tz="UTC")))


def _new_files(source: LakeSource, fs, files: list[_File], state: dict) -> list[_File]:
    """The files this load reads. A folder in the project: each file's size, time and content
    (a checkout that rewrites every file's time, as the cloud's runner does, rereads only
    files whose bytes changed). A store: the files newer than the newest read before, and new
    ones that share its time (dlt's modification_date incremental, the contract's)."""
    if source.location.scheme == "file":
        known = state.get("files") if isinstance(state.get("files"), dict) else {}
        new = []
        for item in files:
            seen = known.get(item.relative)
            if _known(seen) and seen[0] == item.size and seen[1] == item.modified.isoformat():
                continue  # unchanged: not even read
            if _known(seen) and seen[0] == item.size and seen[2] and seen[2] == _digest(fs, item.path):
                continue  # a new time, the same bytes
            new.append(item)
        return new
    last = datetime.fromisoformat(state["last_value"]) if state.get("last_value") else None
    at_last = set(state.get("files_at_last_value") or [])
    return [f for f in files if last is None or f.modified > last or (f.modified == last and f.relative not in at_last)]


def _known(entry: object) -> bool:
    return isinstance(entry, list) and len(entry) == 3


def _remember(source: LakeSource, fs, files: list[_File], new: list[_File], state: dict) -> None:
    """What the next load compares with. Paths are under the lake's url, so a moved project, or a
    run in a folder of its own, still knows its files."""
    previous = datetime.fromisoformat(state["last_value"]) if state.get("last_value") else None
    if new:
        newest = max(f.modified for f in new)
        state["last_value"] = (max(newest, previous) if previous else newest).isoformat()
    if source.location.scheme == "file":
        known = state.get("files") if isinstance(state.get("files"), dict) else {}
        read = {f.relative for f in new}
        current = {}
        for item in files:  # the files there now; one gone from the lake leaves the state
            seen = known.get(item.relative)
            digest = seen[2] if _known(seen) and seen[2] and item.relative not in read else _digest(fs, item.path)
            current[item.relative] = [item.size, item.modified.isoformat(), digest]
        state["files"] = current
        return
    if new:
        last = datetime.fromisoformat(state["last_value"])
        kept = set(state.get("files_at_last_value") or []) if previous == last else set()
        state["files_at_last_value"] = sorted(kept | {f.relative for f in files if f.modified == last})


def _digest(fs, path: str) -> str:
    import hashlib

    digest = hashlib.sha256()
    with fs.open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _disposition(table: LakeTable) -> str:
    if table.load == "replace":
        return "replace"
    return "merge" if table.primary_key else "append"


def make(source: LakeSource, credentials: Mapping[str, str], limits: Mapping | None = None):
    """The dlt source for one lake source, every table checked first: what this run's flags
    allow (limits["run"]), the lake extra, the credentials, each table's files or metadata."""
    run = (limits or {}).get("run") or {}
    if run.get("start") is not None:
        for table in source.tables:
            if table.load == "new_files":
                raise ProjectError(f"{source.name}.{table.name} loads new files, so --start doesn't apply. Use ml "
                                   f"ingest {source.name} --full-refresh to reload every file.")
    if run.get("lookback") is not None and not any(table.load == "cursor" for table in source.tables):
        raise ProjectError(f"{source.name} has no table with load: cursor, so a lookback doesn't apply: new files "
                           "load once, and replace reads everything.")
    for table in source.tables:
        if table.load == "cursor" and not table.primary_key and (run.get("start") or run.get("lookback")):
            what = "--start loads its range again" if run.get("start") else "a lookback re-reads rows"
            raise ProjectError(f"{source.name}.{_keyless(table.name, what)} Add it in {source.file}.")
    if _missing_packages(source):
        raise ProjectError(EXTRA_MISSING)
    import dlt
    from dlt.extract import DltSource

    tally = _Tally(source)
    fs = base = None
    if any(table.format in FILE_FORMATS for table in source.tables) or \
            (source.location.catalog is None and any(t.format in TABLE_FORMATS for t in source.tables)):
        fs, base = _store(source, credentials)
    resources = []
    for table in source.tables:
        if table.format in FILE_FORMATS:
            resources.append(_file_resource(source, table, fs, base, tally))
        else:
            resources.append(_scan_resource(source, table, credentials, fs, base, tally))
    made = DltSource(dlt.Schema(source.name), source.name, [r for r in resources if r is not None])
    made.ml_notes = tally.notes
    return made


def _file_resource(source: LakeSource, table: LakeTable, fs, base: str, tally: _Tally):
    import dlt

    files = _files(source, table, fs, base)  # listed now, so access and credentials fail before any load
    if not files:
        tally.empty.append(table)
        if table.load != "cursor":  # left out of this load: a replace table keeps its rows
            return None
    hints = _hints(table)

    if table.load == "cursor":
        first = _cursor_start(source, table, fs, files)
        cursor = dlt.sources.incremental(table.cursor, initial_value=first, on_cursor_value_missing="include")

        @dlt.resource(**hints)
        def rows(position=cursor):
            start = getattr(position, "start_value", None)
            tally.after[table.name] = None if start is None or start == first or start == EMPTY_CURSOR else start
            for item in files:
                yield from _batches(source, table, fs, item.path)

        return rows

    if table.load == "new_files":
        @dlt.resource(**hints)
        def rows():
            # Kept where dlt keeps an incremental's, so ml sees the source has loaded before, and a
            # full refresh, which drops the state, reads every file again.
            state = dlt.current.resource_state().setdefault("incremental", {}).setdefault("modification_date", {})
            new = _new_files(source, fs, files, state)
            tally.files[table.name] = len(new)
            for item in sorted(new, key=lambda f: (f.modified, f.relative), reverse=True):  # newest first
                for batch in _batches(source, table, fs, item.path):
                    yield _with_file_time(batch, item.modified) if table.primary_key else batch
            _remember(source, fs, files, new, state)

        return rows

    @dlt.resource(**hints)
    def rows():
        for item in files:
            yield from _batches(source, table, fs, item.path)

    return rows


# ---- Iceberg and Delta: DuckDB in memory, with its extensions (A-CC2) --------------------------


def cache_dir() -> Path:
    """ML_CACHE_DIR, else the platform's cache folder: DuckDB's extensions live under it."""
    if os.environ.get("ML_CACHE_DIR"):
        return Path(os.environ["ML_CACHE_DIR"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "metric-layer" / "cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "metric-layer"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "metric-layer"


def downloads_allowed() -> bool:
    """Whether ml may download a DuckDB extension now (EXTENSION_DOWNLOADS, and no
    ML_DUCKDB_EXTENSION_DOWNLOADS=0)."""
    return EXTENSION_DOWNLOADS and os.environ.get("ML_DUCKDB_EXTENSION_DOWNLOADS", "").strip() != "0"


def _extensions(source: LakeSource, table: LakeTable, credentials: Mapping[str, str]) -> list[str]:
    needed = [table.format]
    if source.location.scheme in ("s3", "gs") or source.location.catalog is not None:
        needed.insert(0, "httpfs")
    if source.location.scheme in ("az", "abfss"):
        needed.insert(0, "azure")
    if source.location.scheme == "s3" and not credentials.get("AWS_ACCESS_KEY_ID"):
        needed.insert(0, "aws")  # the machine's AWS profile: DuckDB's credential chain
    return needed


def _duckdb(source: LakeSource, table: LakeTable, credentials: Mapping[str, str]):
    """A DuckDB connection in memory from rawstore (rule 5 keeps the driver there; never the raw
    store or the warehouse), with the table's extensions loaded from
    ML_CACHE_DIR/duckdb/<version>/, installed there the first time, and the lake's secret."""
    from .literals import literal
    from .rawstore import memory_connection

    connection = memory_connection()
    try:
        version = str(connection.execute("PRAGMA version").fetchone()[0]).lstrip("v")
        folder = cache_dir() / "duckdb" / version
        folder.mkdir(parents=True, exist_ok=True)
        connection.execute(f"SET extension_directory = {literal(folder.as_posix())}")
        connection.execute("SET autoinstall_known_extensions = false")
        connection.execute("SET autoload_known_extensions = false")
        for extension in _extensions(source, table, credentials):
            try:
                connection.execute(f"LOAD {extension}")
            except Exception:  # noqa: BLE001 - not there yet: install it once, when ml may
                if not downloads_allowed():
                    raise ProjectError(f"{source.name}.{table.name} needs DuckDB's {extension} extension, which this "
                                       "version of ml doesn't download, so it can't read Iceberg or Delta tables yet. "
                                       "Parquet, CSV and JSON Lines tables load as they are.") from None
                try:
                    connection.execute(f"INSTALL {extension}")
                    connection.execute(f"LOAD {extension}")
                except Exception:  # noqa: BLE001 - no network, or no such extension for this DuckDB
                    raise ProjectError(f"{source.name}.{table.name} needs DuckDB's {extension} extension, which ml "
                                       f"downloads once (about {EXTENSION_MB.get(extension, 20)} MB) from "
                                       "extensions.duckdb.org. Connect to the internet and run ml ingest again.") from None
        for statement in _secrets(source, credentials):
            connection.execute(statement)
    except BaseException:
        connection.close()
        raise
    return connection


def _secrets(source: LakeSource, credentials: Mapping[str, str]) -> list[str]:
    """CREATE SECRET statements for the lake's store and catalog, values written by literals."""
    from .literals import literal

    def pairs(values: dict, plain: set = frozenset()) -> str:
        try:
            return ", ".join(f"{key} {value if key in plain else literal(str(value))}"
                             for key, value in values.items() if value)
        except ProjectError:
            raise ProjectError(f"{source.name}: a credential or a setting holds a backslash, a line break or {{{{, "
                               "which ml can't hand to DuckDB.") from None

    location, statements = source.location, []
    if location.scheme == "s3":
        if credentials.get("AWS_ACCESS_KEY_ID"):
            values = {"KEY_ID": credentials.get("AWS_ACCESS_KEY_ID"), "SECRET": credentials.get("AWS_SECRET_ACCESS_KEY"),
                      "SESSION_TOKEN": credentials.get("AWS_SESSION_TOKEN"), "REGION": location.region}
            if location.endpoint:
                values["ENDPOINT"] = location.endpoint.split("://", 1)[1].rstrip("/")
                values["URL_STYLE"] = "path"
                values["USE_SSL"] = "true" if location.endpoint.startswith("https://") else "false"
            statements.append(f"CREATE OR REPLACE SECRET ml_lake (TYPE s3, {pairs(values)})")
        else:  # the machine's AWS profile, through DuckDB's aws extension
            values = {"PROVIDER": "credential_chain", "REGION": location.region}
            if location.endpoint:
                values.update(ENDPOINT=location.endpoint.split("://", 1)[1].rstrip("/"), URL_STYLE="path",
                              USE_SSL="true" if location.endpoint.startswith("https://") else "false")
            statements.append(f"CREATE OR REPLACE SECRET ml_lake (TYPE s3, {pairs(values, plain={'PROVIDER'})})")
    elif location.scheme == "gs":
        raise ProjectError(f"{source.name}: Iceberg and Delta tables in Google Cloud Storage are read through its S3 "
                           "endpoint: url: s3://<bucket>/…, endpoint: https://storage.googleapis.com, and HMAC keys as "
                           "AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY.")
    elif location.scheme in ("az", "abfss"):
        options = store_options(source, credentials)
        if options.get("account_key"):
            text = (f"DefaultEndpointsProtocol=https;AccountName={options['account_name']};"
                    f"AccountKey={options['account_key']};EndpointSuffix=core.windows.net")
        else:
            text = (f"BlobEndpoint=https://{options['account_name']}.blob.core.windows.net;"
                    f"SharedAccessSignature={options['sas_token'].lstrip('?')}")
        statements.append(f"CREATE OR REPLACE SECRET ml_lake (TYPE azure, {pairs({'CONNECTION_STRING': text})})")
    if location.catalog is not None:
        if credentials.get("CATALOG__TOKEN"):
            values = {"TOKEN": credentials["CATALOG__TOKEN"]}
        elif credentials.get("CATALOG__CLIENT_ID") and credentials.get("CATALOG__CLIENT_SECRET"):
            values = {"CLIENT_ID": credentials["CATALOG__CLIENT_ID"], "CLIENT_SECRET": credentials["CATALOG__CLIENT_SECRET"],
                      "OAUTH2_SERVER_URI": location.catalog.uri.rstrip("/") + "/v1/oauth/tokens"}
        else:
            raise ProjectError(f"{source.name} needs CATALOG__TOKEN, or CATALOG__CLIENT_ID and CATALOG__CLIENT_SECRET. Set "
                               f"SOURCES__{source.name.upper()}__CATALOG__TOKEN, or add it to .dlt/secrets.toml. In "
                               "the cloud, add it as a secret variable on the environment.")
        statements.append(f"CREATE OR REPLACE SECRET ml_catalog (TYPE iceberg, {pairs(values)})")
        statements.append(f"ATTACH {literal(location.catalog.warehouse)} AS ml_catalog (TYPE iceberg, "
                          f"ENDPOINT {literal(location.catalog.uri)}, SECRET ml_catalog)")
    return statements


def _scan_target(source: LakeSource, table: LakeTable, base: str | None) -> tuple[str, list]:
    """The FROM clause and its parameters: a scan of the table's folder, or the catalog's table."""
    catalog = source.location.catalog
    if catalog is not None:
        namespace, _, name = table.path.rpartition(".")
        return f"ml_catalog.{_quoted(namespace or catalog.namespace)}.{_quoted(name)}", []
    function = "iceberg_scan" if table.format == "iceberg" else "delta_scan"
    if source.location.scheme == "file":
        place = f"{base}/{table.path.strip('/')}"
    else:
        scheme = "az" if source.location.scheme == "abfss" else source.location.scheme
        place = f"{scheme}://{base}/{table.path.strip('/')}"
    return f"{function}(?)", [place]


def _scan_resource(source: LakeSource, table: LakeTable, credentials: Mapping[str, str], fs, base, tally: _Tally):
    import dlt

    if source.location.scheme == "gs":
        _secrets(source, credentials)  # refuses, saying how: GCS through its S3 endpoint
    if source.location.catalog is None:  # the table's folder must be a table
        marker = "metadata" if table.format == "iceberg" else "_delta_log"
        try:
            present = fs.isdir(f"{base}/{table.path.strip('/')}/{marker}")
        except Exception as error:  # noqa: BLE001
            raise (_listed(source, error) or error) from None
        if not present:
            what = "Iceberg metadata/" if table.format == "iceberg" else "Delta _delta_log/"
            raise ProjectError(f"{source.name}.{table.name}: {table.path} has no {what} folder. Point path at the "
                               "table's folder.")
    connection = _duckdb(source, table, credentials)
    target, parameters = _scan_target(source, table, base)
    columns = ", ".join(_quoted(c) for c in table.columns) or "*"
    hints = _hints(table)

    def batches(where: str = "", values: tuple = ()) -> Iterator[Any]:
        """Streamed: a relation's Arrow reader holds one batch at a time (a DB-API result's would
        copy every row first)."""
        sql = f"SELECT {columns} FROM {target}" + (f" WHERE {where}" if where else "")
        try:
            yield from connection.sql(sql, params=[*parameters, *values]).to_arrow_reader(BATCH_ROWS)
        finally:
            connection.close()

    if table.load == "cursor":
        kind = connection.sql(f"SELECT {_quoted(table.cursor)} FROM {target} LIMIT 0", params=parameters or None) \
            .to_arrow_table()
        first_kind, example = _arrow_kind(kind.schema.field(table.cursor).type)
        if first_kind is None:
            raise ProjectError(f"{source.name}.{table.name}'s cursor {table.cursor} holds values ml can't order as "
                               "dates, times or numbers.")
        first = _first_value(first_kind, example)
        cursor = dlt.sources.incremental(table.cursor, initial_value=first, on_cursor_value_missing="include")

        @dlt.resource(**hints)
        def rows(position=cursor):
            start, end = getattr(position, "start_value", None), getattr(position, "end_value", None)
            tally.after[table.name] = None if start is None or start == first else start
            where, values = [], []
            if start is not None:  # dlt still filters exactly and drops the rows it has at the boundary
                where.append(f"{_quoted(table.cursor)} >= ? OR {_quoted(table.cursor)} IS NULL")
                values.append(start)
            if end is not None:
                where.append(f"{_quoted(table.cursor)} < ?")
                values.append(end)
            yield from batches(" AND ".join(f"({w})" for w in where), tuple(values))

        return rows

    @dlt.resource(**hints)
    def rows():
        yield from batches()

    return rows


# ---- registration: ml ingest finds lake sources, and their files' keys ------------------------


def _make(project: Project, found: SourceFile, settings: SourceSettings, credentials: Mapping[str, str], limits):
    """make() as PP-ingest's seam calls it: the file read again for exact lines."""
    file = found.path.relative_to(project.root).as_posix()
    try:
        raw = load_yaml(found.path.read_text(encoding="utf-8"), file)
    except (OSError, UnicodeDecodeError) as error:
        raise ProjectError(f"{file} can't be read: {error}.") from None
    source = replace(parse(raw if isinstance(raw, dict) else {}, file), root=project.root)
    return make(source, credentials_for(project, source.name, credentials), limits)


def _register() -> None:
    from . import ingest, ingest_settings

    ingest.register_source_kind(KIND, find, _make)
    ingest_settings.register_keys(("lake", "tables"), _parse_key, _check_settings)


_register()
