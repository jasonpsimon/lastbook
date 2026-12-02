"""Installed map units in stable order. No active-map selection is used for reading."""
from dataclasses import dataclass
import json
import math
import sqlite3
import threading
from pathlib import Path

from engine.paths import ro_uri
from engine.setup import install


@dataclass(frozen=True)
class MapSet:
    name: str
    unit: Path

    @property
    def geo(self):
        return self.unit / 'derived/geo'

    @property
    def atlas(self):
        return self.unit / 'library-data/geography/resources/atlas.sqlite'


_tls = threading.local()


def stamp(path):
    try:
        s = path.stat()
        return s.st_mtime_ns, s.st_size, s.st_ino
    except OSError:
        return None


def _state(lib):
    lib = Path(lib).resolve()
    token = (lib, stamp(lib / install.REGISTRY), stamp(lib / 'map-set.json'))
    if getattr(_tls, 'token', None) != token:
        for _, db in getattr(_tls, 'connections', {}).values():
            db.close()
        _tls.connections = {}
        _tls.token = token
        names = sorted(install.map_dirs(lib))
        _tls.sets = tuple(MapSet(name, install.map_unit(lib, name)) for name in names) or (MapSet('base', lib),)
    return _tls


def installed_geo_dirs(lib):
    """Every registered map, or the flat map in a library without a registry."""
    return _state(lib).sets


def connection(lib, path):
    """A read-only connection owned by this thread, reopened after install/remove/replacement."""
    state = _state(lib)
    path = Path(path).resolve()
    sig = stamp(path)
    old_sig, db = state.connections.get(path, (None, None))
    if db is not None and old_sig != sig:
        db.close()
        db = None
        del state.connections[path]
    if sig is None:
        return None
    if db is None:
        db = sqlite3.connect(ro_uri(path), uri=True, check_same_thread=False)
        db.execute('PRAGMA query_only=ON')
        state.connections[path] = (sig, db)
    return db


def databases(lib, filename):
    return [db for unit in installed_geo_dirs(lib)
            if (db := connection(lib, unit.geo / filename)) is not None]


def union_rows(dbs, sql, args=(), key=lambda row: row[0], later_sql=None):
    """Union by a global key, preserving the first row and stable source order.

    later_sql can omit shared low-zoom rows in all but the first database.
    """
    out, seen = [], set()
    for index, db in enumerate(dbs):
        for row in db.execute(later_sql if index and later_sql else sql, args):
            k = key(row)
            if k not in seen:
                seen.add(k)
                out.append(row)
    return out


def first_tile(lib, filename, z, x, y, column='png'):
    """First tile found, preferring units whose optional map-set box contains its centre."""
    lon = (x + .5) / 2 ** z * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + .5) / 2 ** z))))

    def preference(unit):
        try:
            box = json.loads((unit.unit / 'map-set.json').read_text(encoding='utf-8')).get('box')
            return not (box and box[0] <= lon <= box[2] and box[1] <= lat <= box[3])
        except (OSError, ValueError, TypeError, IndexError):
            return True

    if column not in ('png', 'jpg'):
        raise ValueError('Unknown tile column')
    for unit in sorted(installed_geo_dirs(lib), key=preference):
        db = connection(lib, unit.geo / filename)
        if db is not None:
            try:
                row = db.execute(f'SELECT {column} FROM tile WHERE z=? AND x=? AND y=?', (z, x, y)).fetchone()
                if row:
                    return row[0]
            except sqlite3.OperationalError:
                pass  # optional layer still being built
    return None


def data_token(lib):
    """Sorted names and exact database stamps, including WALs while a builder runs."""
    return tuple((s.name, str(s.unit), tuple((p.name, stamp(p)) for p in sorted(s.geo.glob('*.sqlite*'))),
                  stamp(s.atlas), stamp(s.geo / 'national-status.json')) for s in installed_geo_dirs(lib))
