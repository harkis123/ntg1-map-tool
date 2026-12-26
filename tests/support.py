"""Shared helpers for the test suite (works with unittest and pytest).

Tests that need real map data read it from the source ISO (default
``mbndvdca-entg1v19_valid.iso`` in the repo root, override with ``NTG1_ISO``).
Members are cached in ``tests/fixtures/`` (git-ignored: NAVTEQ data must not
be committed), so after the first run the network drive is barely touched.
Without an ISO those tests are skipped.
"""
from __future__ import annotations

import atexit
import functools
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES = ROOT / "tests" / "fixtures"
ISO = Path(os.environ.get("NTG1_ISO", ROOT / "mbndvdca-entg1v19_valid.iso"))


def require_iso() -> None:
    if not ISO.is_file():
        raise unittest.SkipTest(f"source ISO not available: {ISO}")


@functools.lru_cache(maxsize=None)
def disc():
    """The source ISO, opened without the 4.7 GB MD5 pass (tests only read members)."""
    require_iso()
    from ntg1.core import Disc
    d = Disc(str(ISO), require_full_integrity=False)
    atexit.register(d.close)
    d.verifiedMD5Count = len(d.expectedMD5)  # treat as verified for decoders; see test_iso for the real check
    return d


def member(name: str):
    return next(m for m in disc().members if m.name == name)


def member_bytes(name: str) -> bytes:
    """Raw member payload, cached under tests/fixtures/<name>."""
    path = FIXTURES / name
    if path.is_file():
        return path.read_bytes()
    m = member(name)
    data = disc().read(m.offset, m.size)
    FIXTURES.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def member_range(name: str, offset: int, size: int) -> bytes:
    """A byte range of a (large) member, cached as tests/fixtures/<name>@<offset>+<size>."""
    path = FIXTURES / f"{name}@{offset:x}+{size:x}"
    if path.is_file():
        return path.read_bytes()
    m = member(name)
    if offset < 0 or offset + size > m.size:
        raise ValueError(f"range outside {name}")
    data = disc().read(m.offset + offset, size)
    FIXTURES.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def member_info(name: str) -> dict:
    """Directory facts for a member (stored CRC word, the real padding bytes up to 4-byte alignment)."""
    path = FIXTURES / (name + ".json")
    if path.is_file():
        return json.loads(path.read_text())
    m = member(name)
    pad = (-m.size) & 3
    info = {"size": m.size, "stored_crc": m.storedWord, "parent": m.parent,
            "padding": disc().read(m.offset + m.size, pad).hex()}
    FIXTURES.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(info))
    return info


def section_bytes(member_name: str, section_name: str) -> bytes:
    """A complete framed section (label + length + payload) from a member."""
    raw = member_bytes(member_name)
    at = 0
    while at < len(raw):
        size = int.from_bytes(raw[at + 16:at + 20], "big") + 20
        if raw[at:at + 16].rstrip(b" \0").decode("ascii", "replace") == section_name:
            return raw[at:at + size]
        at += size
    raise KeyError(section_name)


def research_output(relative: str) -> str:
    """Path to a git-ignored research artefact under outputs/; skip the test if it is gone."""
    path = ROOT / relative
    if not path.exists():
        raise unittest.SkipTest(f"research output not available: {relative}")
    return str(path)
