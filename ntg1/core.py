"""ISO9660/Joliet + FLDB archive parsing, damage-map handling, MD5 manifest
verification (originally ported from the removed Swift explorer).

Full verification hashes every payload file (~4.7 GB). Successful results are
cached per (path, size, mtime) in ``$NTG1_CACHE_DIR`` (default
``~/.cache/ntg1``) so later opens of the unchanged image are instant.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from typing import Optional


class InvalidError(Exception):
    pass


def demand(condition: bool, message: str) -> None:
    if not condition:
        raise InvalidError(message)


def uint(data: bytes, offset: int, length: int = 4, big: bool = False) -> int:
    if offset < 0 or length > 4 or offset + length > len(data):
        return 0
    part = data[offset:offset + length]
    return int.from_bytes(part, "big" if big else "little")


def signed32(data: bytes, offset: int) -> int:
    v = uint(data, offset, 4, big=True)
    return v - 0x100000000 if v >= 0x80000000 else v


def ascii_str(data: bytes) -> str:
    end = data.find(0)
    raw = data if end == -1 else data[:end]
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError:
        return ""


def hex_str(n: int) -> str:
    return "0x%08X" % (n & 0xFFFFFFFFFFFFFFFF if n < 0 else n)


def pretty(n: int) -> str:
    step = 1000.0
    units = ["bytes", "KB", "MB", "GB", "TB"]
    if n < step:
        return f"{n} bytes"
    v = float(n)
    for unit in units[1:]:
        v /= step
        if v < step:
            return f"{v:.0f} {unit}" if v >= 100 else f"{v:.1f} {unit}"
    return f"{v:.1f} PB"


@dataclass
class Damage:
    start: int
    size: int
    status: str

    @property
    def end(self) -> int:
        return self.start + self.size


@dataclass
class Item:
    id: str
    name: str
    parent: str
    offset: int
    size: int
    directoryOffset: int
    storedWord: Optional[int]
    missing: int

    @property
    def kind(self) -> str:
        _, _, ext = self.name.rpartition(".")
        return ext.lower() if "." in self.name else ""

    def to_json(self) -> dict:
        return {
            "id": self.id, "name": self.name, "parent": self.parent,
            "offset": self.offset, "size": self.size,
            "directoryOffset": self.directoryOffset, "storedWord": self.storedWord,
            "missing": self.missing, "kind": self.kind,
        }


@dataclass
class Section:
    name: str
    offset: int
    size: int
    versionWord: int
    missing: int

    def to_json(self) -> dict:
        return {"name": self.name, "offset": self.offset, "size": self.size,
                "versionWord": self.versionWord, "missing": self.missing}


@dataclass
class Inspection:
    sections: list = field(default_factory=list)
    consumed: int = 0
    explanation: str = ""


@dataclass
class StringHit:
    offset: int
    text: str


# root files the vendor manifest does not list: the manifest itself, and the text files a
# build adds (the OpenStreetMap licence notice, ntg1/odbl.py)
UNLISTED_KINDS = ("md5", "txt")


_disc_reopen_lock = threading.Lock()


def _reset_disc_reopen_lock():
    global _disc_reopen_lock
    _disc_reopen_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_disc_reopen_lock)


def _close_inherited(reader):
    # A thread absent after fork may have held the buffered reader's lock.
    # Only close the child's copy of the underlying read-only descriptor.
    if reader is not None:
        getattr(reader, "raw", reader).close()


class Disc:
    def __init__(self, path: str, map_path: Optional[str] = None, require_full_integrity: bool = True):
        self.path = os.path.realpath(path)
        self.file = open(self.path, "rb")
        self.size = os.path.getsize(self.path)
        self.lock = threading.Lock()
        self.pid = os.getpid()
        self.damage: list[Damage] = []
        self.containers: list[Item] = []
        self.members: list[Item] = []
        self.expectedMD5: dict[str, str] = {}
        self.verifiedMD5Count = 0
        self.mapExtent = 0
        self.knownMap = False
        self.descriptor = ""
        self.mapStamp = ""

        automatic = os.path.splitext(self.path)[0] + ".map"
        self.map_path = map_path or (automatic if os.path.exists(automatic) else None)
        try:
            if self.map_path:
                self.load_map(self.map_path)
            self.parse_iso()
            self.parse_archives()
            if require_full_integrity:
                self.verify_full_integrity()
        except BaseException:
            # Close the image when it is rejected, or Windows keeps it locked until GC.
            self.file.close()
            raise

    @property
    def content_is_verified(self) -> bool:
        return self.verifiedMD5Count > 0

    def close(self):
        if getattr(self, "pid", None) == os.getpid():
            self.file.close()
        else:  # an inherited view can still hold the original reader
            _close_inherited(getattr(self, "file", None))

    def read(self, start: int, count: int) -> bytes:
        demand(start >= 0 and count >= 0 and start <= self.size and count <= self.size - start,
               "Read outside ISO bounds")
        pid = os.getpid()
        if getattr(self, "pid", None) != pid:
            # Child threads may race on first use. Neither inherited lock is safe here.
            with _disc_reopen_lock:
                if getattr(self, "pid", None) != pid:
                    inherited = getattr(self, "file", None)
                    self.file, self.lock, self.pid = open(self.path, "rb"), threading.Lock(), pid
                    _close_inherited(inherited)
        with self.lock:
            self.file.seek(start)
            data = self.file.read(count)
        demand(len(data) == count, "Short read: source may have changed")
        return data

    def missing(self, start: int, length: int) -> int:
        total = 0
        for d in self.damage:
            total += max(0, min(start + length, d.end) - max(start, d.start))
        return total

    def load_map(self, path: str) -> None:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        self.mapStamp = "Timestamp not present"
        for line in content.splitlines():
            if line.startswith("# Current time:"):
                self.mapStamp = line.replace("# Current time:", "").strip()
                break
        next_start = 0
        for line in content.splitlines():
            if line.strip().startswith("#"):
                continue
            parts = line.split()
            if len(parts) != 3 or parts[2] not in ("+", "-", "/", "*", "?"):
                continue

            def number(s: str) -> Optional[int]:
                try:
                    return int(s, 16) if s.lower().startswith("0x") else int(s)
                except ValueError:
                    return None

            start, length = number(parts[0]), number(parts[1])
            demand(start is not None and length is not None, "Invalid map number")
            demand(start == next_start and length > 0 and start <= self.size and length <= self.size - start,
                   "Map has gaps, overlaps or ranges outside the ISO")
            if parts[2] != "+":
                self.damage.append(Damage(start, length, parts[2]))
            next_start = start + length
        demand(next_start == self.size, "Map extent differs from ISO size; choose the matching map")
        self.mapExtent = next_start
        self.knownMap = True

    def parse_iso(self) -> None:
        chosen = None
        joliet = False
        terminated = False
        for sector in range(16, 80):
            d = self.read(sector * 2048, 2048)
            demand(d[1:6] == b"CD001", "Invalid ISO volume descriptor")
            demand(self.missing(sector * 2048, 2048) == 0, "Volume descriptor overlaps unresolved sectors")
            if d[0] == 1:
                chosen = d
            if d[0] == 2 and d[88] == 0x25 and d[89] == 0x2f and d[90] in (0x40, 0x43, 0x45):
                chosen = d
                joliet = True
            if d[0] == 255:
                terminated = True
                break
        demand(terminated, "ISO volume-descriptor sequence has no terminator")
        demand(chosen is not None, "No supported ISO directory")
        d = chosen
        demand(uint(d, 128, 2) == 2048, "Only 2048-byte ISO logical blocks are supported")
        demand(uint(d, 80) * 2048 <= self.size, "Truncated ISO volume")
        self.descriptor = f"{'Joliet' if joliet else 'ISO9660'} · {uint(d, 80)} sectors · root LBA {uint(d, 158)}"

        visited: set[int] = set()

        def walk(offset: int, length: int, parent: str, depth: int) -> None:
            demand(depth < 24 and length <= 16 * 1024 * 1024, "Directory limits exceeded")
            demand(self.missing(offset, length) == 0, "Directory overlaps unresolved sectors")
            if offset in visited:
                return
            visited.add(offset)
            data = self.read(offset, length)
            p = 0
            while p < len(data):
                n = data[p]
                if n == 0:
                    p = (p // 2048 + 1) * 2048
                    continue
                demand(n >= 34 and p + n <= len(data), "Malformed directory record")
                r = data[p:p + n]
                record_offset = offset + p
                p += n
                name_size = r[32]
                demand(33 + name_size <= n, "Invalid ISO filename")
                nb = r[33:33 + name_size]
                if nb in (b"\x00", b"\x01"):
                    continue
                try:
                    name = nb.decode("utf-16-be" if joliet else "ascii")
                except UnicodeDecodeError:
                    name = "unknown"
                start = uint(r, 2) * 2048
                nbytes = uint(r, 10)
                demand(uint(r, 2) == uint(r, 6, big=True) and nbytes == uint(r, 14, big=True),
                       "ISO endian fields disagree")
                demand(start <= self.size and nbytes <= self.size - start, "ISO file extent out of bounds")
                demand(r[1] == 0 and r[26] == 0 and r[27] == 0 and (r[25] & 128) == 0,
                       "Unsupported extended, interleaved or multi-extent file")
                if r[25] & 2 != 0:
                    walk(start, nbytes, parent + name + "/", depth + 1)
                else:
                    self.containers.append(Item(
                        id=f"iso:{start}:{name}", name=name, parent=parent, offset=start,
                        size=nbytes, directoryOffset=record_offset, storedWord=None,
                        missing=self.missing(start, nbytes)))

        walk(uint(d, 158) * 2048, uint(d, 166), "", 0)

        for item in self.containers:
            if item.kind == "md5" and item.size < 1024 * 1024:
                try:
                    text = self.read(item.offset, item.size).decode("utf-8")
                except UnicodeDecodeError:
                    text = ""
                for line in text.splitlines():
                    parts = line.split()
                    if len(parts) < 2:
                        continue
                    digest = parts[0].lower()
                    filename = parts[1].strip("*")
                    if len(digest) == 32 and all(c in "0123456789abcdef" for c in digest) and filename:
                        self.expectedMD5[filename.lower()] = digest

    def parse_archives(self) -> None:
        for item in self.containers:
            if item.size < 544:
                continue
            h = self.read(item.offset, 544)
            if ascii_str(h[20:24]) != "FLDB":
                continue
            demand(self.missing(item.offset, 544) == 0, "FLDB header is unresolved")
            table, count, stride = uint(h, 0), uint(h, 12), uint(h, 16)
            demand(table == 544 and stride == 36 and count <= 100000 and table + count * stride <= item.size,
                   "Unsupported FLDB table layout")
            demand(self.missing(item.offset + table, count * stride) == 0,
                   "FLDB directory overlaps missing sectors")
            data = self.read(item.offset + table, count * stride)
            end = table + count * stride
            for i in range(count):
                r = data[i * stride:(i + 1) * stride]
                off, length, name = uint(r, 0), uint(r, 4), ascii_str(r[8:32])
                demand(name != "" and off >= end and off <= item.size and length <= item.size - off,
                       f"Invalid or overlapping FLDB member {i} in {item.name}")
                abs_off = item.offset + off
                self.members.append(Item(
                    id=f"member:{abs_off}:{name}", name=name, parent=item.name, offset=abs_off,
                    size=length, directoryOffset=item.offset + table + i * stride,
                    storedWord=uint(r, 32), missing=self.missing(abs_off, length)))
                end = off + length

    def inspect(self, item: Item) -> Inspection:
        result = Inspection()
        pos = 0
        while pos + 20 <= item.size and len(result.sections) < 50000:
            if self.missing(item.offset + pos, 20) > 0:
                result.explanation = f"Stopped at an unresolved section header at {hex_str(pos)}."
                break
            h = self.read(item.offset + pos, min(24, item.size - pos))
            name_bytes = h[0:16]
            if not all(32 <= b <= 95 for b in name_bytes) or not any(65 <= b <= 90 for b in name_bytes):
                break
            name = ascii_str(name_bytes).strip()
            length = uint(h, 16, big=True)
            if length < 4 or length > item.size - pos - 20:
                break
            result.sections.append(Section(name=name, offset=pos, size=length + 20,
                                            versionWord=uint(h, 20, 2, big=True),
                                            missing=self.missing(item.offset + pos, length + 20)))
            pos += length + 20
        result.consumed = pos
        if not result.explanation:
            if pos == item.size:
                result.explanation = "Section boundaries account for every byte of this file."
            else:
                result.explanation = f"{pos} of {item.size} bytes accounted for by the observed section framing. Remaining bytes are undecoded."
        return result

    def strings(self, item: Item, offset: int, count: int = 65536) -> list[StringHit]:
        data = self.read(item.offset + offset, min(count, item.size - offset))
        hits: list[StringHit] = []
        start = 0
        run = bytearray()

        def flush():
            if len(run) >= 6:
                hits.append(StringHit(offset=offset + start, text=run.decode("ascii", errors="replace")))
            run.clear()

        for i, b in enumerate(data):
            if 32 <= b <= 126 and self.missing(item.offset + offset + i, 1) == 0:
                if not run:
                    start = i
                if len(run) < 512:
                    run.append(b)
            else:
                flush()
        flush()
        return hits[:1000]

    def md5(self, item: Item, progress=None) -> str:
        """MD5 of an item. ``progress(done, total, detail)`` is called after every chunk
        with the bytes hashed so far; it may raise to stop."""
        hasher = hashlib.md5()
        p = 0
        while p < item.size:
            n = min(4 * 1024 * 1024, item.size - p)
            hasher.update(self.read(item.offset + p, n))
            p += n
            if progress:
                progress(p, item.size, item.name)
        return hasher.hexdigest()

    def _verification_cache(self) -> tuple[str, str]:
        directory = os.environ.get("NTG1_CACHE_DIR") or os.path.join(os.path.expanduser("~"), ".cache", "ntg1")
        st = os.stat(self.path)
        return os.path.join(directory, "verified.json"), f"{self.path}|{st.st_size}|{st.st_mtime_ns}"

    def _load_verified(self) -> Optional[dict]:
        try:
            cache, key = self._verification_cache()
            with open(cache) as f:
                return json.load(f).get(key)
        except (OSError, ValueError):
            return None

    def _store_verified(self, md5s: dict) -> None:
        try:
            cache, key = self._verification_cache()
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            try:
                with open(cache) as f:
                    data = json.load(f)
            except (OSError, ValueError):
                data = {}
            data[key] = md5s
            tmp = cache + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f, indent=1, sort_keys=True)
            os.replace(tmp, cache)
        except OSError:
            pass  # caching is best effort

    def verify_full_integrity(self, use_cache: bool = True, progress=None) -> None:
        """Check every payload file against the vendor MD5 manifest.

        With ``use_cache`` a previous successful verification of the same
        path/size/mtime is reused, provided the manifest still lists exactly
        the same digests. ``progress(done, total, detail)`` reports bytes hashed over all
        payload files (``detail`` = the file name); a cache hit reports ``(total, total)``
        once. It may raise to stop.
        """
        if use_cache and not self.damage:
            cached = self._load_verified()
            if cached and cached == self.expectedMD5:
                self.verifiedMD5Count = len(cached)
                if progress:
                    total = sum(c.size for c in self.containers if c.kind not in UNLISTED_KINDS)
                    progress(total, total, "")
                return
        demand(not self.damage, "ISO is not fully recovered: the selected ddrescue map marks "
               f"{sum(d.size for d in self.damage)} unresolved bytes")
        payloads = [c for c in self.containers if c.kind not in UNLISTED_KINDS]
        demand(bool(payloads), "ISO has no payload files to validate")
        demand(bool(self.expectedMD5), "ISO has no readable MD5 manifest; full-content validation is required")
        checked = 0
        total, before = sum(c.size for c in payloads), 0
        for item in payloads:
            expected = self.expectedMD5.get(item.name.lower())
            demand(expected is not None, f"MD5 manifest does not cover ISO file: {item.name}")
            step = None
            if progress:
                def step(done, _n, detail, _base=before):
                    progress(_base + done, total, detail)
            actual = self.md5(item, step)
            before += item.size
            demand(actual == expected, f"MD5 mismatch for ISO file: {item.name}")
            checked += 1
        demand(len(self.expectedMD5) == checked, "MD5 manifest contains entries that do not correspond to ISO files")
        self.verifiedMD5Count = checked
        if use_cache:
            self._store_verified(dict(self.expectedMD5))

    def extract(self, item: Item, destination: str) -> None:
        dest = os.path.realpath(destination)
        demand(dest != self.path and dest != (os.path.realpath(self.map_path) if self.map_path else None),
               "Cannot overwrite recovery inputs")
        demand(not os.path.exists(dest), "Choose a new filename; existing files are never overwritten")
        with open(dest, "wb") as target:
            p = 0
            while p < item.size:
                n = min(4 * 1024 * 1024, item.size - p)
                target.write(self.read(item.offset + p, n))
                p += n
