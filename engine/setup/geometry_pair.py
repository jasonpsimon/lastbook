"""Verify the compact spatial index and feature blocks in a staged map."""

import hashlib
import json
import sqlite3
from contextlib import closing
import zlib
from math import inf
from struct import Struct


INDEX = 'derived/geo/national.lbix'
BLOCKS = 'derived/geo/national.lbgeom'
LEGACY = 'derived/geo/national.sqlite'
FILES = frozenset((INDEX, BLOCKS))
LAYOUT = 'spatial-block-v2'

HEADER = Struct('<4sIIQIQ')
DIRECTORY = Struct('<QI')
LEAF = Struct('<ffffBBI')
NODE = Struct('<ffffBBIH')
RECORD = Struct('<IHHIII')
U32 = Struct('<I')
MAX_BLOCK = 4 * 1024**2


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError('Truncated compact geometry')
    return data


def _hash(stream):
    result = hashlib.file_digest(stream, 'sha256').hexdigest()
    stream.seek(0)
    return result


def _check_bounds(record):
    if not (-inf < record[0] <= record[1] < inf and -inf < record[2] <= record[3] < inf
            and record[4] <= record[5]):
        raise ValueError('Invalid spatial index bounds')


def index_layout(index, length, features):
    magic_and_version = _read(index, 6)
    levels = int.from_bytes(_read(index, 2), 'little')
    if magic_and_version != b'LBIX\x01\x00' or not 1 <= levels <= 32:
        raise ValueError('Invalid spatial index version or depth')
    lengths = [U32.unpack(_read(index, U32.size))[0] for _ in range(levels)]
    if lengths[0] != features * LEAF.size or any(not n or n % NODE.size for n in lengths[1:]):
        raise ValueError('Invalid spatial index level sizes or feature count')
    if index.tell() + NODE.size + sum(lengths) != length:
        raise ValueError('Incorrect spatial index length')
    root = NODE.unpack(_read(index, NODE.size))
    _check_bounds(root)
    stride = NODE.size if levels > 1 else LEAF.size
    if root[-2] != 0 or root[-1] * stride != lengths[-1]:
        raise ValueError('Invalid spatial index root')
    return lengths, root[-2], root[-1]


def _check_nodes(index, lengths):
    children = lengths[0] // LEAF.size
    for length in lengths[1:]:
        # Parents can be reordered. Toggle one bit at each endpoint of [start, end).
        # Matching [0, children) means every child is covered an odd number of times.
        # With exactly 'children' visits in total, each child is covered once.
        boundaries = bytearray(children // 8 + 1)
        boundaries[0] = 1
        boundaries[children // 8] ^= 1 << (children % 8)
        seen = 0
        for _ in range(length // NODE.size):
            node = NODE.unpack(_read(index, NODE.size))
            _check_bounds(node)
            start, count = node[-2:]
            end = start + count
            if not count or end > children:
                raise ValueError('Invalid spatial index child range')
            boundaries[start // 8] ^= 1 << (start % 8)
            boundaries[end // 8] ^= 1 << (end % 8)
            seen += count
        if seen != children or boundaries.count(0) != len(boundaries):
            raise ValueError('Invalid spatial index child ranges')
        del boundaries
        children = length // NODE.size


def inflate_block(blocks, size):
    decoder = zlib.decompressobj(-zlib.MAX_WBITS)
    raw = decoder.decompress(_read(blocks, size), MAX_BLOCK + 1)
    if len(raw) > MAX_BLOCK or decoder.unconsumed_tail:
        raise ValueError('Oversized inflated geometry block')
    if not decoder.eof or decoder.unused_data:
        raise ValueError('Invalid compressed geometry block')
    return raw


def _check_block(index, raw, count, style_count):
    name_base = RECORD.size * count
    if len(raw) < name_base:
        raise ValueError('Truncated geometry block records')
    geometry_base = RECORD.unpack_from(raw)[4]
    if not name_base <= geometry_base <= len(raw):
        raise ValueError('Invalid geometry payload start')
    next_name, next_geometry = name_base, geometry_base
    leaves = _read(index, count * LEAF.size)
    for row, leaf in enumerate(LEAF.iter_unpack(leaves)):
        ident, style, name_size, name, geometry, size = RECORD.unpack_from(raw, row * RECORD.size)
        _check_bounds(leaf)
        if ident != leaf[-1] or style >= style_count:
            raise ValueError('Spatial leaf does not match its block record')
        name_end = name if name_size == 65535 else name + name_size
        if name != next_name or name_end > geometry_base or geometry != next_geometry or not size or geometry + size > len(raw):
            raise ValueError('Invalid geometry record pointers')
        raw[name:name_end].decode('utf-8')
        next_name, next_geometry = name_end, geometry + size
    if next_name != geometry_base or next_geometry != len(raw):
        raise ValueError('Unexpected data in geometry block')


def read_styles(blocks, length, count, directory, style_length):
    style_start = directory + count * DIRECTORY.size
    if not HEADER.size <= directory or style_length > MAX_BLOCK or style_start + style_length != length:
        raise ValueError('Invalid geometry directory')
    blocks.seek(style_start)
    styles = json.loads(_read(blocks, style_length))
    if not isinstance(styles, list) or not all(
        isinstance(s, list) and len(s) == 3 and isinstance(s[0], str)
        and (isinstance(s[1], str) or s[1] is None) and type(s[2]) is int and 0 <= s[2] <= 255
        for s in styles
    ):
        raise ValueError('Invalid geometry styles')
    return styles


def block_header(blocks):
    magic, capacity, count, directory, style_length, features = HEADER.unpack(_read(blocks, HEADER.size))
    if magic != b'LBG2' or not features or not 1 <= capacity <= 1023 or count != (features + capacity - 1) // capacity:
        raise ValueError('Invalid geometry block header or feature count')
    return capacity, count, directory, style_length, features


def _check_blocks(index, blocks, length, capacity, count, directory, style_length, features):
    styles = read_styles(blocks, length, count, directory, style_length)
    end = HEADER.size
    # Read a page of entries at a time instead of seeking to the directory for every block.
    for first in range(0, count, 1024):
        blocks.seek(directory + first * DIRECTORY.size)
        entries = _read(blocks, min(1024, count - first) * DIRECTORY.size)
        blocks.seek(end)
        for n, (offset, size) in enumerate(DIRECTORY.iter_unpack(entries), first):
            if offset != end or not 0 < size <= MAX_BLOCK or offset + size > directory:
                raise ValueError('Invalid or oversized compressed geometry block')
            _check_block(index, inflate_block(blocks, size), min(capacity, features - n * capacity), len(styles))
            end = offset + size
    if end != directory:
        raise ValueError('Unexpected data before geometry directory')


def verify(unit, manifest):
    """Check a pair only when it is present in the staged map."""
    files = manifest['files']
    if 'geometry' not in manifest and not FILES.intersection(files) and not any((unit / name).exists() for name in FILES):
        return
    marker = manifest.get('geometry')
    if not isinstance(marker, dict) or marker.get('layout') != LAYOUT:
        raise ValueError('Unsupported geometry layout')
    if not FILES <= files.keys():
        raise ValueError('The geometry pair is incomplete')
    with (unit / INDEX).open('rb') as index, (unit / BLOCKS).open('rb') as blocks:
        if _hash(index) != marker.get('index_sha256'):
            raise ValueError('Spatial index checksum mismatch')
        if _hash(blocks) != marker.get('blocks_sha256'):
            raise ValueError('Geometry blocks checksum mismatch')
        capacity, count, directory, style_length, features = block_header(blocks)
        lengths, _, _ = index_layout(index, files[INDEX], features)
        _check_blocks(index, blocks, files[BLOCKS], capacity, count, directory, style_length, features)
        _check_nodes(index, lengths)
    _check_legacy(unit, files)


def _check_legacy(unit, files):
    # This version still draws land and searches for nearby services in SQLite.
    if LEGACY not in files:
        raise ValueError('This Lastbook version requires national.sqlite alongside the geometry pair')

    try:
        uri = (unit / LEGACY).resolve().as_uri() + '?mode=ro&immutable=1'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            # A region can have no services. Pins still use rowid to match overlapping maps.
            db.execute('SELECT rowid,cls,name,lon,lat FROM poi LIMIT 0')
            # Sample one joined row without loading the geometry blob into Python.
            row = db.execute('SELECT typeof(f.geom),length(f.geom),f.id,f.layer,f.cls,f.name,f.minz,'
                             'i.minx,i.maxx,i.miny,i.maxy,i.minz '
                             'FROM feat_idx i JOIN feat f ON f.id=i.id LIMIT 1').fetchone()
            if row is None:
                raise ValueError('Empty national.sqlite feature tables')
            if row[0] != 'blob' or row[1] < 4 or row[1] % 4:
                raise ValueError('Invalid national.sqlite feature geometry')
    except sqlite3.Error as error:
        raise ValueError('Unreadable national.sqlite map tables') from error
