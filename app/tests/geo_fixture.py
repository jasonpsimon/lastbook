"""Independent stdlib fixture for the published LBIX v1 and spatial-block-v2 proposal."""
import hashlib
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import struct
import zlib

INDEX = 'derived/geo/national.lbix'
BLOCKS = 'derived/geo/national.lbgeom'
LEGACY = 'derived/geo/national.sqlite'
ROWS = 768


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(unit, name='RI', paired=True):
    files = {f.relative_to(unit).as_posix(): f.stat().st_size
             for f in sorted((unit / 'derived/geo').iterdir()) if f.is_file()}
    doc = {'name': name, 'files': files}
    if paired:
        doc['geometry'] = {'layout': 'spatial-block-v2',
                           'index_sha256': digest(unit / INDEX), 'blocks_sha256': digest(unit / BLOCKS)}
    (unit / 'map-set.json').write_text(json.dumps(doc), encoding='utf-8')
    return doc


def encode(*values):
    result = bytearray()
    for signed in values:
        n = (signed << 1) ^ (signed >> 31)
        while n >= 128:
            result.append(128 | (n & 127))
            n >>= 7
        result.append(n)
    return bytes(result)


def envelope(rows):
    return tuple(func(row[i] for row in rows) for i, func in enumerate((min, max, min, max, min, max)))


def write_pair(unit, features, leaves):
    # This two-level fixture has 24 nodes of 32 leaves. A block covers 128 leaves.
    leaves.sort(key=lambda r: (r[0] + r[1], r[2] + r[3]))
    nodes = [(*envelope(leaves[n:n+32]), n, 32) for n in range(0, ROWS, 32)]
    root = struct.pack('<ffffBBIH', *envelope(nodes), 0, len(nodes))
    index = struct.pack('<4sHHII', b'LBIX', 1, 2, ROWS*22, len(nodes)*24) + root
    index += b''.join(struct.pack('<ffffBBI', *r) for r in leaves)
    index += b''.join(struct.pack('<ffffBBIH', *r) for r in nodes)
    (unit / INDEX).write_bytes(index)
    styles, blocks = [], []
    for n in range(0, ROWS, 128):
        names, geometry, table = bytearray(), bytearray(), bytearray()
        for *_, ident in leaves[n:n+128]:
            layer, cls, title, zoom, payload = features[ident]
            style = [layer, cls, zoom]
            if style not in styles:
                styles.append(style)
            name = b'' if title is None else title.encode()
            table += struct.pack('<IHHIII', ident, styles.index(style), 65535 if title is None else len(name),
                                 128*20+len(names), len(geometry), len(payload))
            names += name
            geometry += payload
        for off in range(12, len(table), 20):
            start, = struct.unpack_from('<I', table, off)
            struct.pack_into('<I', table, off, start + len(table) + len(names))
        blocks.append(zlib.compress(table + names + geometry, level=1, wbits=-15))
    pack_blocks(unit, blocks, json.dumps(styles, separators=(',', ':')).encode())


def pack_blocks(unit, blocks, styles):
    directory, offset = bytearray(), 32
    for block in blocks:
        directory += struct.pack('<QI', offset, len(block))
        offset += len(block)
    header = struct.pack('<4sIIQIQ', b'LBG2', 128, len(blocks), offset, len(styles), ROWS)
    (unit / BLOCKS).write_bytes(header + b''.join(blocks) + directory + styles)


def build(unit: Path, name='RI', variant=0, paired=True, place=None) -> Path:
    unit = Path(unit)
    (unit / LEGACY).parent.mkdir(parents=True, exist_ok=True)
    features = {}
    with closing(sqlite3.connect(unit / LEGACY)) as db, db:
        db.executescript('CREATE TABLE poi(cls TEXT,name TEXT,lon REAL,lat REAL);'
                         'CREATE TABLE feat(id INTEGER PRIMARY KEY,layer TEXT,cls TEXT,name TEXT,minz INTEGER,geom BLOB);'
                         'CREATE VIRTUAL TABLE feat_idx USING rtree(id,minx,maxx,miny,maxy,minz,maxz);')
        for ident in range(1, ROWS+1):
            x = -71418000 + ((ident * 197) % 512) * 32
            y = 41816000 + ((ident * 251) % 384) * 32
            dx, dy = 64 + ident % 17, -32 - ident % 13
            zoom = 17 if ident == 1 and variant else 8 + ident % 9
            title = f'Road {ident}' if ident % 4 else None
            if ident == 1 and variant:
                title = 'Changed road'
            features[ident] = ('road', 'residential' if ident % 2 else 'primary', title, zoom,
                               encode(1, 2, x, y, dx, dy))
            if ident == ROWS and place:
                title, lat, lon = place
                x, y, dx, dy, zoom = round(lon*1e6), round(lat*1e6), 0, 0, 8
                features[ident] = ('place', 'city', title, zoom, encode(1, 1, x, y))
            payload = (1, 1, x, y) if ident == ROWS and place else (1, 2, x, y, dx, dy)
            db.execute('INSERT INTO feat VALUES (?,?,?,?,?,?)',
                       (ident, *features[ident][:-1], struct.pack(f'<{len(payload)}i', *payload)))
            db.execute('INSERT INTO feat_idx VALUES (?,?,?,?,?,?,?)',
                       (ident, x/1e6, (x+dx)/1e6, (y+dy)/1e6, y/1e6, zoom, 20))
        leaves = db.execute('SELECT minx,maxx,miny,maxy,CAST(minz AS INT),CAST(maxz AS INT),id FROM feat_idx').fetchall()
    if paired:
        write_pair(unit, features, leaves)
    manifest(unit, name, paired)
    return unit
