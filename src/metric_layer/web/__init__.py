"""The dashboards page: plain ES modules and CSS, with no build step and no Node.

ml.js exports mount(root, options), which draws the page inside a shadow root.
`ml dev` serves this folder at /assets/ and mounts it from index.html; Metric
Layer Cloud serves its own installed copy at /api/assets/ml/<asset_id()>/ and
mounts the same module in its app (contracts.md 2.5.8). The id is a hash of the
files, so a changed page gets a new address and a year-long cache stays right.

Importing this module reads no file and imports nothing heavy (contracts.md 2.0
rule 12): the hash is worked out on the first call.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path, PurePosixPath

FOLDER = Path(__file__).parent

# What the page is made of. Python files, caches and hidden files are never served.
SERVED = frozenset({".html", ".js", ".mjs", ".css", ".woff2", ".woff", ".ttf", ".svg", ".png", ".ico", ".json",
                    ".map", ".txt"})


def servable(path: str) -> bool:
    """Whether a path inside FOLDER, like blocks/line.js, is part of the page."""
    parts = PurePosixPath(path).parts
    return (bool(parts) and PurePosixPath(path).suffix.lower() in SERVED
            and not any(part.startswith((".", "__")) for part in parts))


def files(folder: Path = FOLDER) -> list[Path]:
    """The page's files, sorted by their path inside the folder."""
    found = [p for p in folder.rglob("*") if p.is_file() and servable(p.relative_to(folder).as_posix())]
    return sorted(found, key=lambda p: p.relative_to(folder).as_posix())


def digest(folder: Path = FOLDER) -> str:
    """The first 12 hex characters of a sha256 over the files' paths and bytes."""
    hash = hashlib.sha256()
    for path in files(folder):
        hash.update(path.relative_to(folder).as_posix().encode() + b"\0")
        hash.update(path.read_bytes() + b"\0")
    return hash.hexdigest()[:12]


@lru_cache(maxsize=None)
def asset_id() -> str:
    """The page's id, for the address it is served at. Computed once."""
    return digest(FOLDER)


def static_app():
    """A Starlette app serving the page's files from FOLDER, and nothing else
    there. Mount it at "/api/assets/ml/" + asset_id() (the cloud) or "/assets"."""
    from starlette.exceptions import HTTPException
    from starlette.staticfiles import StaticFiles

    class PageFiles(StaticFiles):
        async def get_response(self, path, scope):
            if not servable(path):
                raise HTTPException(status_code=404)
            return await super().get_response(path, scope)

    return PageFiles(directory=FOLDER)
