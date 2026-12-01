from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path


DOMAIN_TYPES = {0: "keyword", 1: "regex", 2: "suffix", 3: "full"}


class DatFormatError(ValueError):
    pass


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if pos >= len(data):
            raise DatFormatError("unexpected end of protobuf")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7f) << shift
        if byte < 0x80:
            return value, pos
    raise DatFormatError("invalid protobuf varint")


def _fields(data: bytes):
    pos = 0
    while pos < len(data):
        key, pos = _varint(data, pos)
        number, wire = key >> 3, key & 7
        if not number:
            raise DatFormatError("invalid protobuf field")
        if wire == 0:
            value, pos = _varint(data, pos)
        elif wire == 2:
            length, pos = _varint(data, pos)
            end = pos + length
            if end > len(data):
                raise DatFormatError("truncated protobuf field")
            value, pos = data[pos:end], end
        elif wire == 1:
            value, pos = data[pos:pos + 8], pos + 8
        elif wire == 5:
            value, pos = data[pos:pos + 4], pos + 4
        else:
            raise DatFormatError(f"unsupported protobuf wire type {wire}")
        yield number, wire, value


def read_dat(path: Path, kind: str) -> list[dict]:
    if kind not in {"geosite", "geoip"}:
        raise DatFormatError("unknown DAT kind")
    result = []
    for number, wire, raw in _fields(path.read_bytes()):
        if number != 1 or wire != 2:
            continue
        category = _site(raw) if kind == "geosite" else _ip(raw)
        if category["id"]:
            result.append(category)
    return result


def read_dat_cached(path: Path, kind: str) -> list[dict]:
    stat = path.stat()
    return _read_cached(str(path.resolve()), stat.st_mtime_ns, stat.st_size, kind)


@lru_cache(maxsize=4)
def _read_cached(path: str, _mtime: int, _size: int, kind: str) -> list[dict]:
    return read_dat(Path(path), kind)


def _site(data: bytes) -> dict:
    category = {"id": "", "entries": []}
    for number, wire, raw in _fields(data):
        if number == 1 and wire == 2:
            category["id"] = raw.decode("utf-8", "replace")
        elif number == 2 and wire == 2:
            dtype, value = 0, ""
            for n, w, v in _fields(raw):
                if n == 1 and w == 0:
                    dtype = v
                elif n == 2 and w == 2:
                    value = v.decode("utf-8", "replace")
            if value:
                category["entries"].append({"type": DOMAIN_TYPES.get(dtype, str(dtype)), "value": value})
    return category


def _ip(data: bytes) -> dict:
    category = {"id": "", "entries": []}
    for number, wire, raw in _fields(data):
        if number == 1 and wire == 2:
            category["id"] = raw.decode("utf-8", "replace")
        elif number == 3 and wire == 0 and raw:
            category["inverse"] = True
        elif number == 2 and wire == 2:
            packed, prefix = b"", 0
            for n, w, v in _fields(raw):
                if n == 1 and w == 2:
                    packed = v
                elif n == 2 and w == 0:
                    prefix = v
            try:
                value = f"{ipaddress.ip_address(packed)}/{prefix}"
            except ValueError:
                value = packed.hex() + f"/{prefix}"
            category["entries"].append({"type": "cidr", "value": value})
    return category
