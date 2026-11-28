"""Pure-Python MS-CFB v3 (OLE Compound File) Packager for MathType Equation.DSMT4.

Fixes OUT-04:
  - Supports multi-FAT sector chains up to all 109 header DIFAT slots (~7 MB per equation OLE!),
    raising FormulaTooLargeError cleanly if exceeded.
"""

from __future__ import annotations
import math
import struct

from .ast_nodes import FormulaTooLargeError

CFB_SIGNATURE = bytes.fromhex("d0cf11e0a1b11ae1")
DSMT4_CLSID_LE = bytes.fromhex("03ce020000000000c000000000000046")

STREAM_COMPOBJ = bytes.fromhex(
    "0100feff030a0000ffffffff"
    "03ce020000000000c000000000000046"
    "160000004d6174685479706520372e30204571756174696f6e00"
    "0c0000004d6174685479706520454600"
    "0f0000004571756174696f6e2e44534d543400"
    "f439b271000000000000000000000000"
)
STREAM_OLE = bytes.fromhex("0100000208000000000000000000000000000000")
STREAM_OBJINFO = bytes.fromhex("000003000400")

FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
FATSECT = 0xFFFFFFFD
NOSTREAM = 0xFFFFFFFF

SECTOR_SIZE = 512
MINI_SECTOR_SIZE = 64
MINI_CUTOFF = 4096
MAX_HEADER_DIFAT_SLOTS = 109  # 109 FAT sectors * 128 entries * 512 B = ~7.1 MB


def pack_equation_native(mtef_bytes: bytes) -> bytes:
    """Wrap raw MTEF v5 bytes with the 28-byte EQNOLEFILEHDR header."""
    hdr = struct.pack("<HIHIIIII", 28, 0x00020000, 0xC3F3, len(mtef_bytes), 0, 0, 0, 0)
    return hdr + mtef_bytes


def _pad(data: bytes, multiple: int, fill: int = 0) -> bytes:
    rem = len(data) % multiple
    if rem == 0:
        return data
    return data + bytes([fill]) * (multiple - rem)


def _dir_entry(
    name: str,
    obj_type: int,
    color: int,
    left_id: int,
    right_id: int,
    child_id: int,
    clsid: bytes,
    start_sect: int,
    size: int,
) -> bytes:
    if not name:
        return bytes(128)
    name_utf16 = name.encode("utf-16-le") + b"\x00\x00"
    if len(name_utf16) > 64:
        raise ValueError(f"Directory entry name too long: {name!r}")
    name_buf = name_utf16.ljust(64, b"\x00")
    buf = bytearray(128)
    buf[0:64] = name_buf
    struct.pack_into("<HBBIII", buf, 64, len(name_utf16), obj_type, color, left_id, right_id, child_id)
    buf[80:96] = clsid
    struct.pack_into("<II", buf, 116, start_sect, size & 0xFFFFFFFF)
    return bytes(buf)


def build_mathtype_ole(mtef_bytes: bytes) -> bytes:
    """Package MTEF v5 bytes into a complete Equation.DSMT4 OLE Compound File (.bin / .ole)."""
    if len(mtef_bytes) > 6 * 1024 * 1024:
        raise FormulaTooLargeError(f"MTEF payload ({len(mtef_bytes)} bytes) exceeds 6 MB single-OLE limit")

    eq_native = pack_equation_native(mtef_bytes)

    streams = [
        ("\x01Ole", STREAM_OLE),
        ("\x01CompObj", STREAM_COMPOBJ),
        ("\x03ObjInfo", STREAM_OBJINFO),
        ("Equation Native", eq_native),
    ]

    mini_fat: list[int] = []
    mini_blob = bytearray()
    stream_locs: list[tuple[int, int, bool]] = []

    for _, sdata in streams:
        if len(sdata) < MINI_CUTOFF:
            n_mini = max(1, math.ceil(len(sdata) / MINI_SECTOR_SIZE))
            first_mini = len(mini_fat)
            for k in range(n_mini - 1):
                mini_fat.append(first_mini + k + 1)
            mini_fat.append(ENDOFCHAIN)
            mini_blob.extend(_pad(sdata, MINI_SECTOR_SIZE))
            stream_locs.append((first_mini, len(sdata), True))
        else:
            stream_locs.append((0, len(sdata), False))

    sectors: list[bytes] = [b"", b""]
    fat: list[int] = [1, ENDOFCHAIN]

    def alloc_chain(raw_bytes: bytes) -> int:
        if not raw_bytes:
            return ENDOFCHAIN
        padded = _pad(raw_bytes, SECTOR_SIZE)
        n_sec = len(padded) // SECTOR_SIZE
        start = len(sectors)
        for i in range(n_sec):
            sectors.append(padded[i * SECTOR_SIZE : (i + 1) * SECTOR_SIZE])
            fat.append(start + i + 1 if i + 1 < n_sec else ENDOFCHAIN)
        return start

    minifat_raw = b"".join(struct.pack("<I", x) for x in mini_fat)
    if minifat_raw:
        minifat_padded = _pad(minifat_raw, SECTOR_SIZE, fill=0xFF)
        num_minifat_sectors = len(minifat_padded) // SECTOR_SIZE
        first_minifat_sect = alloc_chain(minifat_padded)
    else:
        num_minifat_sectors = 0
        first_minifat_sect = ENDOFCHAIN

    ministream_size = len(mini_blob)
    first_ministream_sect = alloc_chain(bytes(mini_blob)) if ministream_size > 0 else ENDOFCHAIN

    final_locs: list[tuple[int, int]] = []
    for (_, sdata), (loc, slen, is_mini) in zip(streams, stream_locs):
        if is_mini:
            final_locs.append((loc, slen))
        else:
            reg_start = alloc_chain(sdata)
            final_locs.append((reg_start, slen))

    # Multi-FAT sector allocation (supports up to 109 FAT sectors in CFB header DIFAT)
    num_fat_sectors = max(1, math.ceil((len(fat) + 1) / 128))
    while math.ceil((len(fat) + num_fat_sectors) / 128) > num_fat_sectors:
        num_fat_sectors += 1
    if num_fat_sectors > MAX_HEADER_DIFAT_SLOTS:
        raise FormulaTooLargeError(f"Equation OLE exceeded {MAX_HEADER_DIFAT_SLOTS} FAT sectors")

    fat_sector_indices: list[int] = []
    base_fat_sec = len(sectors)
    for k_fat in range(num_fat_sectors):
        fat_sector_indices.append(base_fat_sec + k_fat)
        fat.append(FATSECT)

    total_fat_entries = num_fat_sectors * 128
    fat_padded = fat + [FREESECT] * (total_fat_entries - len(fat))
    for fs_i in range(num_fat_sectors):
        chunk_entries = fat_padded[fs_i * 128 : (fs_i + 1) * 128]
        sectors.append(struct.pack("<128I", *chunk_entries))

    e0 = _dir_entry("Root Entry", 5, 1, NOSTREAM, NOSTREAM, 2, DSMT4_CLSID_LE, first_ministream_sect, ministream_size)
    e1 = _dir_entry(streams[0][0], 2, 1, NOSTREAM, NOSTREAM, NOSTREAM, bytes(16), final_locs[0][0], final_locs[0][1])
    e2 = _dir_entry(streams[1][0], 2, 1, 1, 3, NOSTREAM, bytes(16), final_locs[1][0], final_locs[1][1])
    e3 = _dir_entry(streams[2][0], 2, 1, NOSTREAM, 4, NOSTREAM, bytes(16), final_locs[2][0], final_locs[2][1])
    e4 = _dir_entry(streams[3][0], 2, 0, NOSTREAM, NOSTREAM, NOSTREAM, bytes(16), final_locs[3][0], final_locs[3][1])
    empty = _dir_entry("", 0, 0, NOSTREAM, NOSTREAM, NOSTREAM, bytes(16), 0, 0)

    dir_bytes = e0 + e1 + e2 + e3 + e4 + empty * 3
    sectors[0] = dir_bytes[:SECTOR_SIZE]
    sectors[1] = dir_bytes[SECTOR_SIZE : 2 * SECTOR_SIZE]

    hdr = bytearray(SECTOR_SIZE)
    hdr[0:8] = CFB_SIGNATURE
    struct.pack_into("<HHHHH", hdr, 24, 0x003E, 0x0003, 0xFFFE, 9, 6)
    struct.pack_into(
        "<IIIIIIIII",
        hdr,
        40,
        0,
        num_fat_sectors,
        0,
        0,
        MINI_CUTOFF,
        first_minifat_sect,
        num_minifat_sectors,
        ENDOFCHAIN,
        0,
    )
    hdr[76:512] = b"\xff" * (512 - 76)
    for idx_slot, f_sec in enumerate(fat_sector_indices):
        struct.pack_into("<I", hdr, 76 + idx_slot * 4, f_sec)

    return bytes(hdr) + b"".join(sectors)


def extract_mtef_from_ole(ole_bytes: bytes) -> bytes:
    """Pure-Python extractor to read MTEF bytes back from an Equation.DSMT4 OLE file."""
    if ole_bytes[:8] != CFB_SIGNATURE:
        raise ValueError("Not a valid MS-CFB OLE file")
    num_fat_sectors = struct.unpack_from("<I", ole_bytes, 44)[0]
    first_dir, _, cutoff, first_minifat, _, _, _ = struct.unpack_from("<IIIIIII", ole_bytes, 48)
    difat = [
        x
        for x in struct.unpack_from(f"<{min(MAX_HEADER_DIFAT_SLOTS, num_fat_sectors)}I", ole_bytes, 76)
        if x != FREESECT
    ]

    def read_sector(sec_id: int) -> bytes:
        off = (sec_id + 1) * SECTOR_SIZE
        return ole_bytes[off : off + SECTOR_SIZE]

    fat: list[int] = []
    for f_sec in difat:
        fat.extend(struct.unpack("<128I", read_sector(f_sec)))

    def read_chain(start_sec: int) -> bytes:
        out = bytearray()
        cur = start_sec
        seen = set()
        while cur not in (ENDOFCHAIN, FREESECT) and cur not in seen:
            seen.add(cur)
            out.extend(read_sector(cur))
            cur = fat[cur]
        return bytes(out)

    dir_data = read_chain(first_dir)
    root_start, root_size = struct.unpack_from("<II", dir_data, 116)
    ministream = read_chain(root_start)[:root_size] if root_size else b""
    minifat_bytes = read_chain(first_minifat) if first_minifat != ENDOFCHAIN else b""
    minifat = list(struct.unpack(f"<{len(minifat_bytes)//4}I", minifat_bytes)) if minifat_bytes else []

    for pos in range(0, len(dir_data), 128):
        entry = dir_data[pos : pos + 128]
        nlen = struct.unpack_from("<H", entry, 64)[0]
        if nlen <= 2:
            continue
        name = entry[: nlen - 2].decode("utf-16-le", errors="ignore")
        if name == "Equation Native":
            start, size = struct.unpack_from("<II", entry, 116)
            if size < cutoff:
                raw = bytearray()
                cur = start
                while cur not in (ENDOFCHAIN, FREESECT):
                    raw.extend(ministream[cur * 64 : (cur + 1) * 64])
                    cur = minifat[cur]
                eq_stream = bytes(raw[:size])
            else:
                eq_stream = read_chain(start)[:size]
            hdr_len = struct.unpack_from("<H", eq_stream, 0)[0]
            mtef_len = struct.unpack_from("<I", eq_stream, 8)[0]
            return eq_stream[hdr_len : hdr_len + mtef_len]
    raise KeyError("Equation Native stream not found")
