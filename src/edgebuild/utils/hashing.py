"""File hashing helpers.

Used to stamp modules with a content_hash in Project metadata. Not required
for Phase 1 correctness, but cheap to add now and useful later for build
caching (skip recompiling unchanged modules) and for provenance tracking
(matching a deployed company_core/ back to the exact source that produced
it).
"""

from __future__ import annotations

import hashlib
from pathlib import Path


def sha256_of_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_of_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
