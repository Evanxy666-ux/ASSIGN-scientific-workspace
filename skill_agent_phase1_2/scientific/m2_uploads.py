"""Bounded unpacking for a user's research files. No uploaded content is executed."""
import ast
import io
import json
import math
import re
import stat
import struct
import zipfile
from pathlib import PureWindowsPath

MIB = 1024 * 1024
PART_BYTES = 2 * MIB
TRANSFER_BYTES = 256 * MIB
FILE_BYTES = 128 * MIB
EXPANDED_BYTES = 512 * MIB
FILE_COUNT = 2048


def safe_name(name):
    if not isinstance(name, str) or not 0 < len(name) <= 240:
        raise ValueError("INVALID_MEMBER_PATH")
    parts = name.split("/")
    if (any(ord(c) < 32 or c in '\\:*?"<>|' for c in name)
            or any(p in ("", ".", "..") or p.endswith((" ", "."))
                   or re.fullmatch(r'(?i:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])',p.split('.')[0].rstrip(' ')) for p in parts)):
        raise ValueError("INVALID_MEMBER_PATH")
    return name


def strict_json(raw):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("DUPLICATE_JSON_KEY")
            result[key] = value
        return result

    def invalid(_):
        raise ValueError("NONFINITE_JSON")

    def finite_float(value):
        number = float(value)
        return number if math.isfinite(number) else invalid(value)

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid,
                      parse_float=finite_float)


class Expansion:
    def __init__(self):
        self.bytes = 0
        self.entries = 0

    def charge(self, size):
        self.bytes += size
        self.entries += 1
        if not 0 <= size <= FILE_BYTES or self.bytes > EXPANDED_BYTES or self.entries > FILE_COUNT:
            raise ValueError("IMPORT_EXPANSION_LIMIT")


def zip_members(container, budget):
    seen = set()
    for info in container.infolist():
        name = safe_name(info.filename.rstrip("/") if info.is_dir() else info.filename)
        if name.casefold() in seen:
            raise ValueError("DUPLICATE_MEMBER_PATH")
        seen.add(name.casefold())
        mode = stat.S_IFMT(info.external_attr >> 16)
        if (info.flag_bits & 1 or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            raise ValueError("UNSUPPORTED_ARCHIVE_MEMBER")
        budget.charge(info.file_size)
        if info.is_dir():
            if info.file_size:
                raise ValueError("INVALID_ARCHIVE_DIRECTORY")
            continue
        with container.open(info) as stream:
            value = stream.read(info.file_size + 1)
        if len(value) != info.file_size:
            raise ValueError("ARCHIVE_SIZE_MISMATCH")
        yield name, value


def check_array(data):
    if data[:6] != b"\x93NUMPY" or len(data) < 12:
        raise ValueError("INVALID_NPY")
    version = tuple(data[6:8])
    if version not in ((1, 0), (2, 0), (3, 0)):
        raise ValueError("INVALID_NPY_VERSION")
    prefix = 10 if version == (1, 0) else 12
    length = int.from_bytes(data[8:prefix], "little")
    if not 0 < length <= 16384 or prefix + length > len(data):
        raise ValueError("INVALID_NPY_HEADER")
    header = ast.literal_eval(data[prefix:prefix + length].decode("ascii").strip())
    if not isinstance(header, dict) or set(header) != {"shape", "descr", "fortran_order"}:
        raise ValueError("INVALID_NPY_HEADER")
    shape = header["shape"]
    if (not isinstance(shape, tuple) or len(shape) > 8 or type(header["fortran_order"]) is not bool
            or any(type(n) is not int or not 0 <= n <= FILE_BYTES for n in shape)):
        raise ValueError("INVALID_ARRAY_DIMENSIONS")
    match = re.fullmatch(r"([<>=|])([biuf])([1248])", str(header["descr"]))
    if not match:
        raise ValueError("UNSUPPORTED_ARRAY_DTYPE")
    endian, kind, width = match.groups()
    width = int(width)
    if (kind == "b" and width != 1) or (kind == "f" and width not in (2, 4, 8)):
        raise ValueError("UNSUPPORTED_ARRAY_DTYPE")
    payload = memoryview(data)[prefix + length:]
    if len(payload) != math.prod(shape) * width:
        raise ValueError("ARRAY_SIZE_MISMATCH")
    if kind == "f":
        fmt = (endian if endian in "<>" else "=") + {2: "e", 4: "f", 8: "d"}[width]
        if any(not math.isfinite(v) for (v,) in struct.iter_unpack(fmt, payload)):
            raise ValueError("NONFINITE_ARRAY")


def validate_inputs(uploads):
    """Unpack a transport ZIP or accept browser-selected files. Keep NPZ containers intact."""
    result = {}
    names = set()
    budget = Expansion()

    def add(name, value):
        safe_name(name)
        key = name.casefold()
        if key in names:
            raise ValueError("DUPLICATE_MEMBER_PATH")
        names.add(key)
        suffix = name.lower().rsplit(".", 1)[-1]
        if suffix in ("zip", "gz", "bz2", "rar", "7z", "tar", "xz"):
            raise ValueError("UNSUPPORTED_NESTED_CONTAINER")
        if suffix == "npz":
            with zipfile.ZipFile(io.BytesIO(value)) as archive:
                for internal, array in zip_members(archive, budget):
                    if not internal.lower().endswith(".npy"):
                        raise ValueError("INVALID_NPZ_MEMBER")
                    check_array(array)
        elif suffix == "npy":
            check_array(value)
        elif suffix == "json":
            strict_json(value)
        result[name] = value

    try:
        for name, data in uploads:
            safe_name(name)
            if name.lower().endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    for path, value in zip_members(archive, budget):
                        add(path, value)
            else:
                budget.charge(len(data))
                add(name, data)
    except (zipfile.BadZipFile, UnicodeError, SyntaxError, RecursionError, struct.error) as exc:
        raise ValueError("INVALID_RESEARCH_FILE") from exc
    if not result:
        raise ValueError("EMPTY_IMPORT")
    return result
