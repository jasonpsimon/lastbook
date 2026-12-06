"""Offline union of installed map units, using tiny overlapping SQLite sets."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from engine.setup import install


class MapSetsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lib = Path(self.tmp.name).resolve()
        for name in ('beta', 'alpha'):
            unit = self.lib / 'derived/geo/maps' / name
            (unit / 'derived/geo').mkdir(parents=True)
            (unit / 'map-set.json').write_text(json.dumps({'name': name}), encoding='utf-8')
        self.registry({'beta': {}, 'alpha': {}})

    def registry(self, maps):
        (self.lib / install.REGISTRY).write_text(
            json.dumps({'active': next(iter(maps), 'base'), 'maps': maps}), encoding='utf-8')

    def test_setup_checks_geographic_pair_before_replacing_an_installed_map(self):
        from contextlib import closing
        import hashlib
        import shutil
        from unittest import mock
        import zlib

        from engine import map_sets
        from engine.setup import geometry_pair as geo
        import server

        lib = self.lib / 'paired-map-library'
        self.addCleanup(map_sets.close_all, lib)

        def unit(label, map_name='RI'):
            root = self.lib / label
            national = root / geo.LEGACY
            national.parent.mkdir(parents=True)
            with closing(sqlite3.connect(national)) as db:
                db.execute('CREATE TABLE feat(id INTEGER PRIMARY KEY,layer TEXT,cls TEXT,name TEXT,minz INTEGER,geom BLOB)')
                db.execute('CREATE VIRTUAL TABLE feat_idx USING rtree(id,minx,maxx,miny,maxy,minz,maxz)')
            places = national.with_name('places.sqlite')
            title = f'{label} inventory'
            with closing(sqlite3.connect(places)) as db, db:
                db.executescript('CREATE TABLE place(id INTEGER PRIMARY KEY,name,kind,detail,lat,lon,rank,source); '
                                 'CREATE VIRTUAL TABLE place_fts USING fts5(name,detail);')
                db.execute("INSERT INTO place VALUES (1,?,'Town',?,40,-71,1,'fixture')", (title, map_name))
                db.execute('INSERT INTO place_fts(rowid,name,detail) VALUES (1,?,?)', (title, map_name))
            return root

        def marker(root):
            return {'layout': geo.LAYOUT, 'index_sha256': hashlib.sha256((root / geo.INDEX).read_bytes()).hexdigest(),
                    'blocks_sha256': hashlib.sha256((root / geo.BLOCKS).read_bytes()).hexdigest()}

        def manifest(root, name='RI', geometry=None):
            files = {path.relative_to(root).as_posix(): path.stat().st_size
                     for path in (root / 'derived/geo').iterdir()}
            data = {'name': name, 'files': files}
            if geometry is not None:
                data['geometry'] = geometry
            (root / 'map-set.json').write_text(json.dumps(data), encoding='utf-8')

        def write_pair(root, ident, payload):
            bounds = (-71., -70., 40., 41., 4, 17)
            index = b'LBIX\x01\x00\x01\x00' + geo.U32.pack(geo.LEAF.size)
            index += geo.NODE.pack(*bounds, 0, 1) + geo.LEAF.pack(*bounds, ident)
            (root / geo.INDEX).write_bytes(index)
            compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
            raw = geo.RECORD.pack(ident, 0, 65535, geo.RECORD.size, geo.RECORD.size, len(payload)) + payload
            block = compressor.compress(raw) + compressor.flush()
            styles = b'[["road","residential",4]]'
            header = geo.HEADER.pack(b'LBG2', 128, 1, geo.HEADER.size + len(block), len(styles), 1)
            (root / geo.BLOCKS).write_bytes(header + block + geo.DIRECTORY.pack(geo.HEADER.size, len(block)) + styles)

        def snapshot():
            return {p.relative_to(lib).as_posix(): p.read_bytes() for p in lib.rglob('*') if p.is_file()}

        def search():
            with mock.patch.object(server.lastbook_paths, 'DATA', lib):
                return {r['name'] for r in server.places('inventory', near=(40, -71))}

        ri, de = unit('original'), unit('Delaware', 'DE')
        manifest(ri)
        manifest(de, 'DE')
        install.add_map(lib, 'RI', ri)
        install.add_map(lib, 'DE', de)
        self.assertEqual(search(), {'original inventory', 'Delaware inventory'})
        before = snapshot()

        good, other, oversized, no_reader = (unit(name) for name in ('updated', 'other', 'oversized', 'no reader'))
        small = bytes((2, 4, 0, 0, 2, 2))
        write_pair(good, 1, small)
        write_pair(other, 2, small)
        write_pair(oversized, 1, bytes(geo.MAX_BLOCK))
        write_pair(no_reader, 1, small)
        (no_reader / geo.LEGACY).unlink()
        manifest(good, geometry=marker(good))
        manifest(oversized, geometry=marker(oversized))
        manifest(no_reader, geometry=marker(no_reader))
        bad = [(oversized, 'Oversized inflated'), (no_reader, 'requires national.sqlite')]
        for field in (geo.INDEX, geo.BLOCKS):
            crossed = unit(Path(field).suffix)
            for name in (geo.INDEX, geo.BLOCKS):
                shutil.copyfile((other if field == name else good) / name, crossed / name)
            manifest(crossed, geometry=marker(good))
            bad.append((crossed, 'checksum mismatch'))

        for src, error in bad:
            with self.subTest(case=src.name), mock.patch.object(install, 'swap_map') as swap:
                with self.assertRaisesRegex(install.Refused, error):
                    install.add_map(lib, 'RI', src)
                swap.assert_not_called()
                self.assertEqual(snapshot(), before)
        install.add_map(lib, 'RI', good)
        self.assertTrue((install.map_unit(lib, 'RI') / geo.BLOCKS).is_file())
        self.assertEqual(search(), {'updated inventory', 'Delaware inventory'})
        map_sets.close_all(lib)
        self.assertEqual(search(), {'updated inventory', 'Delaware inventory'})
        self.assertEqual({k: v for k, v in snapshot().items() if '/maps/DE/' in k},
                         {k: v for k, v in before.items() if '/maps/DE/' in k})

    def test_update_releases_only_the_updated_maps_sqlite_files(self):
        from contextlib import closing
        from unittest import mock
        from engine import map_sets
        import os
        import server

        # Both the legacy flat layout and namespaced maps can be updated live.
        for flat in (False, True):
            with self.subTest(flat=flat):
                lib = self.lib / ('flat' if flat else 'namespaced')
                lib.mkdir()
                self.addCleanup(map_sets.close_all, lib)
                relatives = ('derived/geo/national.sqlite', 'derived/geo/buildings.sqlite',
                             'library-data/geography/resources/atlas.sqlite', 'derived/geo/places.sqlite')

                def unit(root, name, value):
                    files = {}
                    for rel in relatives:
                        path = root / rel
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with closing(sqlite3.connect(path)) as db:
                            db.execute('CREATE TABLE item(value)')
                            db.execute('INSERT INTO item VALUES (?)', (value,))
                            if path.name == 'places.sqlite':
                                db.executescript('CREATE TABLE place(id INTEGER PRIMARY KEY,name,kind,detail,lat,lon,rank,source); '
                                                 'CREATE VIRTUAL TABLE place_fts USING fts5(name,detail);')
                                title = f'{value} {name} Inventory'
                                db.execute('INSERT INTO place VALUES (1,?,?,?,?,?,?,?)',
                                           (title, 'Town', name, 41 if name == 'RI' else 39, -71, 1, 'survey'))
                                db.execute('INSERT INTO place_fts(rowid,name,detail) VALUES (1,?,?)', (title, name))
                            db.commit()
                        files[rel] = path.stat().st_size
                    (root / 'map-set.json').write_text(json.dumps({'name': name, 'files': files}), encoding='utf-8')
                    return root

                if flat:
                    unit(lib, 'RI', 'old')
                else:
                    install.add_map(lib, 'RI', unit(lib.parent / 'src-ri', 'RI', 'old'),
                                    source_files={'Lastbook-Map-RI.zip': 'a' * 64})
                install.add_map(lib, 'DE', unit(lib.parent / ('src-de-' + str(flat)), 'DE', 'Delaware'),
                                source_files={'Lastbook-Map-DE.zip': 'b' * 64})
                roots = {name: install.map_unit(lib, name) for name in ('RI', 'DE')}

                def search():
                    with mock.patch.object(server.lastbook_paths, 'DATA', lib):
                        return server.places('Inventory', near=(40, -71))

                self.assertEqual({r['name'] for r in search()}, {'old RI Inventory', 'Delaware DE Inventory'})
                handles = {name: [map_sets.connection(lib, roots[name] / rel) for rel in relatives]
                           for name in roots}
                for name in handles:
                    for handle in handles[name]:
                        handle.execute('SELECT * FROM item').fetchall()  # open real SQLite FDs, not just wrappers
                raw = {name: [(h.path, h.db) for h in handles[name]] for name in handles}
                de_files = {rel: (roots['DE'] / rel).read_bytes() for rel in install.map_files(roots['DE'])}
                de_receipt = install._registry(lib)['maps']['DE'].copy()
                replacement = unit(lib.parent / ('replacement-' + str(flat)), 'RI', 'updated')
                real_replace, real_rename = os.replace, os.rename
                moved = []

                def live(db):
                    try:
                        db.execute('SELECT 1')
                        return True
                    except sqlite3.ProgrammingError:
                        return False

                def windows_move(move, src, dst, *args, **kwargs):
                    paths = (Path(src).resolve(), Path(dst).resolve())
                    for entries in raw.values():
                        for path, db in entries:
                            if path in paths and live(db):
                                raise PermissionError(13, 'WinError 32: file is being used by another process', str(path))
                    if paths[0].is_relative_to(roots['RI']):
                        self.assertTrue(all(not live(db) for _, db in raw['RI']),
                                        'all RI files must close before the first replacement')
                        self.assertTrue(all(live(db) for _, db in raw['DE']))
                        moved.append(paths[0])
                    return move(src, dst, *args, **kwargs)

                with mock.patch.object(os, 'replace', side_effect=lambda *a, **k: windows_move(real_replace, *a, **k)), \
                        mock.patch.object(os, 'rename', side_effect=lambda *a, **k: windows_move(real_rename, *a, **k)):
                    try:
                        install.replace_map_in(lib, replacement, {'Lastbook-Map-RI.zip': 'c' * 64})
                    except install.Refused as error:
                        self.fail(error.message)
                self.assertTrue(moved)
                self.assertTrue(all(not live(db) for _, db in raw['RI']))
                for handle in handles['RI']:
                    self.assertTrue(handle.closed)
                for index, handle in enumerate(handles['DE']):
                    self.assertIs(map_sets.connection(lib, roots['DE'] / relatives[index]), handle)
                    self.assertEqual(handle.execute('SELECT * FROM item').fetchall(), [('Delaware',)])
                for rel in relatives:
                    reopened = map_sets.connection(lib, roots['RI'] / rel)
                    self.assertNotIn(reopened, handles['RI'])
                    self.assertEqual(reopened.execute('SELECT * FROM item').fetchall(), [('updated',)])
                updated = search()
                self.assertEqual({r['name'] for r in updated}, {'updated RI Inventory', 'Delaware DE Inventory'})
                self.assertEqual(install._registry(lib)['maps']['DE'], de_receipt)
                self.assertEqual({rel: (roots['DE'] / rel).read_bytes() for rel in de_files}, de_files)

                # Restart: discard all cached readers, then search the installed files again.
                map_sets.close_all(lib)
                self.assertTrue(all(handle.closed for group in handles.values() for handle in group))
                self.assertEqual(search(), updated)
                self.assertEqual(install._registry(lib)['maps']['DE'], de_receipt)
                self.assertEqual({rel: (roots['DE'] / rel).read_bytes() for rel in de_files}, de_files)

    def test_discovery_is_sorted_and_does_not_follow_active(self):
        from engine import map_sets
        sets = map_sets.installed_geo_dirs(self.lib)
        self.assertEqual([s.name for s in sets], ['alpha', 'beta'])
        self.assertEqual(sets[0].geo, self.lib / 'derived/geo/maps/alpha/derived/geo')
        self.assertEqual(sets[0].atlas, self.lib / 'derived/geo/maps/alpha/library-data/geography/resources/atlas.sqlite')
        self.registry({'alpha': {}, 'beta': {}})
        self.assertEqual([s.name for s in map_sets.installed_geo_dirs(self.lib)], ['alpha', 'beta'])


    def worker(self, call, *args):
        """A deadlocked query fails this test instead of hanging unittest shutdown."""
        import threading
        from concurrent.futures import Future
        future = Future()
        def run():
            try:
                future.set_result(call(*args))
            except BaseException as error:
                future.set_exception(error)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        def joined():
            thread.join(timeout=6)
            self.assertFalse(thread.is_alive(), 'map reader/remover deadlocked')
        self.addCleanup(joined)
        return future

    def database(self, name, filename='national.sqlite'):

        path = self.lib / 'derived/geo/maps' / name / 'derived/geo' / filename
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE item(id INTEGER PRIMARY KEY, value TEXT)')
            db.executemany('INSERT INTO item VALUES (?,?)', [(1, 'shared'), (2 if name == 'alpha' else 3, name)])
            db.execute('CREATE TABLE tile(z INT,x INT,y INT,png BLOB)')
            db.execute('INSERT INTO tile VALUES (12,1,2,?)', (name.encode(),))
        return path

    def test_connections_are_readonly_cached_per_thread_and_invalidated(self):
        from engine import map_sets
        import concurrent.futures
        a = self.database('alpha')
        db = map_sets.connection(self.lib, a)
        self.assertIs(db, map_sets.connection(self.lib, a))
        with self.assertRaises(sqlite3.OperationalError):
            db.execute('DELETE FROM item')
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            other = pool.submit(map_sets.connection, self.lib, a).result(timeout=5)
        self.assertIsNot(other, db)
        self.registry({'alpha': {}})
        self.assertIs(db, map_sets.connection(self.lib, a))
        self.assertEqual(db.execute('SELECT 1').fetchone(), (1,))

    def test_union_and_raster_fallback(self):
        from engine import map_sets
        self.database('alpha')
        self.database('beta')
        dbs = map_sets.databases(self.lib, 'national.sqlite')
        self.assertEqual(map_sets.union_rows(dbs, 'SELECT id,value FROM item'), [(1, 'shared'), (2, 'alpha'), (3, 'beta')])
        self.assertEqual(map_sets.first_tile(self.lib, 'national.sqlite', 12, 1, 2), b'alpha')
        with sqlite3.connect(self.lib / 'derived/geo/maps/alpha/derived/geo/national.sqlite') as db:
            db.execute('DELETE FROM tile')
        self.assertEqual(map_sets.first_tile(self.lib, 'national.sqlite', 12, 1, 2), b'beta')
        self.assertIsNone(map_sets.first_tile(self.lib, 'national.sqlite', 12, 2, 2))

    def test_server_unions_features_and_pois_before_clustering(self):
        import server
        from unittest import mock
        from array import array
        for name, extra, lon in [('alpha', 2, -94.612), ('beta', 3, -94.60)]:
            geo = self.lib / 'derived/geo/maps' / name / 'derived/geo'
            with sqlite3.connect(geo / 'national.sqlite') as db:
                db.executescript('CREATE TABLE feat(id INTEGER PRIMARY KEY,layer,cls,name,minz,geom); '
                                 'CREATE VIRTUAL TABLE feat_idx USING rtree(id,minx,maxx,miny,maxy,minz,maxz); '
                                 'CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat);')
                for id_, x, minz in [(1, -94.61, 8), (extra, lon, 13)]:
                    geom = array('i', [1, 2, round(x * 1e6), 39100000, 100, 100]).tobytes()
                    db.execute('INSERT INTO feat VALUES (?,?,?,?,?,?)', (id_, 'road', 'residential', str(id_), minz, geom))
                    db.execute('INSERT INTO feat_idx VALUES (?,?,?,?,?,?,?)', (id_, x, x+.0001, 39.1, 39.1001, minz, 18))
                    db.execute('INSERT INTO poi VALUES (?,?,?,?,?)', (id_, 'hospital', str(id_), x, 39.1))
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            # A tile covering both sides. Features include a global id shared by both sets.
            tile = json.loads(server.map_tile(13, 1943, 3127))
            names = [r[1] for r in tile.get('layers', {}).get('road', [])]
            self.assertEqual(set(names), {'1', '2', '3'})
            self.assertEqual(len(names), 3)
            args = (-94.7, 39.0, -94.5, 39.2)
            self.assertEqual(server.pins(*args, 14, ['hospital'])['sites'], 3)
            self.assertEqual(server.members(*args, ['hospital'], 39.1, -94.61)['total'], 3)
            self.assertEqual(len(server.near(39.1, -94.61, ['hospital'])), 3)


    def test_resources_are_unioned_before_counts(self):
        import server
        from unittest import mock
        for name, extra in [('alpha', 2), ('beta', 3)]:
            path = self.lib / 'derived/geo/maps' / name / 'library-data/geography/resources/atlas.sqlite'
            path.parent.mkdir(parents=True)
            with sqlite3.connect(path) as db:
                db.executescript('CREATE TABLE resource(id INTEGER PRIMARY KEY,kind,name,lat,lon,detail,source,source_id); '
                                 'CREATE VIRTUAL TABLE spatial USING rtree(id,minx,maxx,miny,maxy);')
                for id_ in (1, extra):
                    db.execute('INSERT INTO resource VALUES (?,?,?,?,?,?,?,?)',
                               (id_, 'mineral', str(id_), 39.1, -94.61 + id_*.001, '{}', 'survey', str(id_)))
                    db.execute('INSERT INTO spatial VALUES (?,?,?,?,?)', (id_, -94.61+id_*.001, -94.61+id_*.001, 39.1, 39.1))
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            args = (-94.7, 39, -94.5, 39.2)
            self.assertEqual(server.resource_view(*args, 14, ['mineral'])['records'], 3)
            self.assertEqual(server.pins(*args, 14, ['mineral'])['sites'], 3)
            self.assertEqual(server.members(*args, ['mineral'], 39.1, -94.61)['total'], 3)
            self.assertEqual(len(server.resource_near(39.1, -94.61, 'mineral', 8)), 3)

    def test_buildings_merge_records_not_whole_buckets(self):
        import server
        import struct
        import zlib
        from unittest import mock
        from array import array
        for name, extra in [('alpha', 2), ('beta', 3)]:
            path = self.lib / 'derived/geo/maps' / name / 'derived/geo/buildings.sqlite'
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE bldg(x,y,data)')
                packed = array('i', [3, 40, 1, 1, 2, 0, 0, 2, 3, 40, extra, extra, 2, 0, 0, 2]).tobytes()
                db.execute('INSERT INTO bldg VALUES (1,2,?)', (zlib.compress(packed),))
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            self.assertEqual(len(server.ms_bucket(1, 2, server.data_version())), 3)
            blob = server.bldg3d(1, 2)
            self.assertEqual(struct.unpack('<i', blob[:4])[0], 24)

    def test_server_rasters_and_info_include_nonactive_sets(self):
        import server
        from unittest import mock
        self.database('alpha', 'terrain.sqlite')
        self.database('beta', 'crops.sqlite')
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib), mock.patch.object(server, 'pack_info', return_value={'name': 'small'}):
            self.assertEqual(server.terrain_tile(12, 1, 2), b'alpha')
            self.assertEqual(server.crop_tile(12, 1, 2), b'beta')
            self.assertEqual([m['name'] for m in server.map_info()['maps']], ['alpha', 'beta'])
            before = server.data_version()
            self.registry({'alpha': {}, 'beta': {}})
            self.assertEqual(server.data_version(), before)
            self.registry({'beta': {}})
            self.assertNotEqual(server.data_version(), before)

    def test_addresses_search_every_unit_and_shared_indexes(self):
        import server
        from unittest import mock
        for index, name in enumerate(('alpha', 'beta')):
            geo = self.lib / 'derived/geo/maps' / name / 'derived/geo'
            (geo / 'addresses').mkdir()
            with sqlite3.connect(geo / 'addresses' / 'KS.sqlite') as db:
                db.execute('CREATE TABLE addr(num,street,city,state,zip,lat,lon,norm)')
                db.execute('INSERT INTO addr VALUES (?,?,?,?,?,?,?,?)',
                           ('10', 'Main Street', name, 'KS', '00000', 39.1, -94.61 + index*.01, 'main st'))
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            self.assertEqual(len(server.places('10 Main St', near=(39.1, -94.60))), 2)
            self.assertTrue(server.places('10 Main St', near=(39.1, -94.60))[0]['detail'].startswith('beta'))


    def test_bad_building_record_is_rejected(self):
        import server
        import struct
        import zlib
        from unittest import mock
        path = self.lib / 'derived/geo/maps/alpha/derived/geo/buildings.sqlite'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE bldg(x,y,data)')
            db.execute('INSERT INTO bldg VALUES (1,2,?)', (zlib.compress(struct.pack('<i',100)),))
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            with self.assertRaises(ValueError):
                server._building_records('bldg', 1, 2)

    def test_flat_library_and_registry_removal_fall_back_to_base(self):
        from engine import map_sets
        (self.lib / install.REGISTRY).unlink()
        self.assertEqual(map_sets.installed_geo_dirs(self.lib)[0].geo, self.lib / 'derived/geo')
        self.registry({})
        self.assertEqual(map_sets.installed_geo_dirs(self.lib)[0].name, 'base')

    def test_raster_prefers_covering_box_then_falls_back(self):
        from engine import map_sets
        self.database('alpha')
        self.database('beta')
        # Tile 0/0/0 has its centre at 0,0. Only beta advertises that box.
        unit = self.lib / 'derived/geo/maps/beta'
        (unit / 'map-set.json').write_text('{"name":"beta","box":[-1,-1,1,1]}', encoding='utf-8')
        for name in ('alpha', 'beta'):
            with sqlite3.connect(self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite') as db:
                db.execute('INSERT INTO tile VALUES (0,0,0,?)', (name.encode(),))
        self.assertEqual(map_sets.first_tile(self.lib, 'national.sqlite', 0, 0, 0), b'beta')

    def test_replaced_database_reopens_and_changes_tile_version(self):
        from engine import map_sets
        import server
        from unittest import mock
        path = self.database('alpha')
        db = map_sets.connection(self.lib, path)
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            version = server.data_version()
            replacement = path.with_suffix('.new')
            with sqlite3.connect(replacement) as new:
                new.execute('CREATE TABLE changed(value)')
            replacement.replace(path)
            self.assertNotEqual(server.data_version(), version)
            self.assertIsNot(map_sets.connection(self.lib, path), db)
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute('SELECT 1')

    def test_independent_low_zoom_bases_survive_colliding_ids(self):
        import server
        from unittest import mock
        from array import array
        for name, label, lon in [('alpha', 'US base', -94.61), ('beta', 'Thailand base', 100.5)]:
            path = self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite'
            with sqlite3.connect(path) as db:
                db.executescript('CREATE TABLE feat(id INTEGER PRIMARY KEY,layer,cls,name,minz,geom); '
                                 'CREATE VIRTUAL TABLE feat_idx USING rtree(id,minx,maxx,miny,maxy,minz,maxz);')
                for id_, title, x in [(1, label, lon), (2, 'shared base', 0)]:
                    db.execute('INSERT INTO feat VALUES (?,?,?,?,?,?)',
                               (id_, 'road', 'primary', title, 8, array('i', [1,1,round(x*1e6),13000000]).tobytes()))
                    db.execute('INSERT INTO feat_idx VALUES (?,?,?,?,?,?,?)', (id_, x,x,13,13,8,18))
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib), mock.patch.object(server, 'tile_bounds', return_value=(-180,-85,180,85)):
            rows = server.vector_rows(8,0,0)
            self.assertEqual({r[4] for r in rows}, {'US base', 'Thailand base', 'shared base'})
            self.assertEqual(len(rows), 3)

    @unittest.skipUnless(Path('/proc/self/fd').is_dir(), 'Linux FD lifetime check')
    def test_exited_reader_connections_close_before_rename_without_gc(self):
        from engine import map_sets
        from contextlib import closing
        from unittest import mock
        import gc
        import os
        import weakref
        path = self.lib / 'derived/geo/maps/alpha/derived/geo/national.sqlite'
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE item(value)')
            db.execute('INSERT INTO item VALUES (1)')
            db.commit()
        def fds():
            found = []
            for entry in Path('/proc/self/fd').iterdir():
                try:
                    target = os.readlink(entry)
                except OSError:
                    continue
                if str(self.lib) in target and 'national.sqlite' in target:
                    found.append(target)
            return found
        refs = []
        def query():
            handle = map_sets.connection(self.lib,path)
            refs.append(weakref.ref(handle))
            return handle.execute('SELECT value FROM item').fetchone()
        enabled = gc.isenabled()
        gc.disable()
        try:
            import threading
            reader = threading.Thread(target=query, daemon=True)
            reader.start()
            reader.join(timeout=5)
            self.assertFalse(reader.is_alive())
            replace, rmtree = install.os.replace, install.shutil.rmtree
            checked = []
            def move(src,dst):
                if Path(src) == path:
                    checked.append('rename')
                    self.assertEqual(fds(), [], 'exited worker FD survived to rename')
                return replace(src,dst)
            def delete(target,*args,**kwargs):
                checked.append('delete')
                self.assertEqual(fds(), [], 'exited worker FD survived to deletion')
                return rmtree(target,*args,**kwargs)
            with mock.patch.object(install.os,'replace',side_effect=move), \
                    mock.patch.object(install.shutil,'rmtree',side_effect=delete):
                install.remove_map(self.lib,'alpha')
            self.assertEqual(checked, ['rename','delete'])
            self.assertEqual(fds(), [])
            self.assertTrue(all(ref() is None for ref in refs), 'cache leaked thread wrappers')
        finally:
            map_sets.close_all(self.lib)
            if enabled:
                gc.enable()

    def test_worker_queries_release_sqlite_handles_before_removal(self):
        from engine import map_sets
        from concurrent.futures import ThreadPoolExecutor
        from unittest import mock
        import shutil
        path = self.database('alpha')
        handles = []
        class Tracked(sqlite3.Connection):
            closed = False
            def close(self):
                self.closed = True
                super().close()
        connect = sqlite3.connect
        def track(*args, **kwargs):
            db = connect(*args, **kwargs, factory=Tracked)
            handles.append(db)
            return db
        def query():
            db = map_sets.connection(self.lib, path)
            cursor = db.execute('SELECT * FROM item')
            cursor.fetchone()  # even an incompletely consumed result must hold no file lock
            return db
        with mock.patch.object(map_sets.sqlite3, 'connect', side_effect=track):
            with ThreadPoolExecutor(1) as pool:
                db = pool.submit(query).result(timeout=5)
                self.assertTrue(handles)
                self.assertFalse(all(h.closed for h in handles), 'read connection was not cached')
                def remove():
                    with map_sets.releasing(self.lib):
                        with self.assertRaises(sqlite3.ProgrammingError):
                            db.execute('SELECT 1')
                        # Model Windows: rmtree is allowed only after ALL worker handles closed.
                        self.assertTrue(all(h.closed for h in handles))
                        shutil.rmtree(path.parents[2])
                self.worker(remove).result(timeout=5)
                self.registry({'beta': {}})
                self.assertIsNone(pool.submit(map_sets.connection, self.lib, path).result(timeout=5))
        self.assertFalse(path.exists())

    def test_poi_content_dedupes_overlap_without_colliding_rowids(self):
        import server
        from unittest import mock
        for name, rows in [('alpha', [(1, 'shared', -94.6), (2, 'US clinic', -94.5)]),
                           ('beta', [(1, 'Thailand clinic', 100.5), (3, 'shared', -94.6)])]:
            with sqlite3.connect(self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite') as db:
                db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                db.executemany('INSERT INTO poi VALUES (?, ?, ?, ?, ?)',
                               [(id_, 'hospital', title, lon, 13) for id_, title, lon in rows])
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            args = (-100, 12, 110, 14)
            self.assertEqual({r[1] for r in server._service_rows(*args, ['hospital'])},
                             {'shared', 'US clinic', 'Thailand clinic'})
            self.assertEqual(server.pins(*args, 14, ['hospital'])['sites'], 3)
            self.assertEqual(server.members(*args, ['hospital'], 13, 0)['total'], 3)

    def resource_fixture(self, name, rows, water=False):
        from contextlib import closing
        path = self.lib / 'derived/geo/maps' / name / ('derived/geo/water.sqlite' if water else 'library-data/geography/resources/atlas.sqlite')
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.executescript('CREATE TABLE resource(id INTEGER PRIMARY KEY,kind,name,lat,lon,detail,source,source_id); '
                             'CREATE VIRTUAL TABLE spatial USING rtree(id,minx,maxx,miny,maxy);')
            db.executemany('INSERT INTO resource VALUES (?,?,?,?,?,?,?,?)', rows)
            db.executemany('INSERT INTO spatial VALUES (?,?,?,?,?)',
                           [(r[0],r[4],r[4],r[3],r[3]) for r in rows])
            db.commit()
        return path

    def shared_atlas_fixture(self, rows):
        path = self.resource_fixture('shared-fixture', rows)
        root = self.lib / 'library-data/geography/resources/atlas.sqlite'
        root.parent.mkdir(parents=True, exist_ok=True)
        path.replace(root)
        return root

    def assert_mineral_count(self, count):
        import server
        box = (-96, 38, -94, 40)
        self.assertEqual(server.resource_view(*box, 8, ['mineral'])['records'], count)
        self.assertEqual(server.pins(*box, 8, ['mineral'])['sites'], count)
        self.assertEqual(server.members(*box, ['mineral'], 39, -95)['total'], count)
        self.assertEqual(len(server.near(39, -95, ['mineral'], 8)), count)

    def test_shared_root_atlas_is_visible_beside_namespaced_maps(self):
        import server
        self.shared_atlas_fixture([(1, 'mineral', 'Root mine', 39, -95, '{}', 'survey', 'root')])
        with self.server_library():
            self.assert_mineral_count(1)
            self.assertIn('mineral', server.map_contents()['layers'])

    def test_shared_root_atlas_duplicates_use_existing_resource_rules(self):
        import server
        rows = [(1, 'mineral', 'Mine', 39, -95, '{}', 'survey', 'id'),
                (2, 'mineral', 'No ID', 39, -94.99, '{}', '', None)]
        self.shared_atlas_fixture(rows)
        self.resource_fixture('alpha', rows)
        with self.server_library():
            self.assert_mineral_count(2)
            self.assertEqual({p['name'] for p in server.near(39, -95, ['mineral'], 8)}, {'Mine', 'No ID'})

    def test_flat_and_legacy_atlas_is_read_once(self):
        import server
        from engine import map_sets
        path = self.shared_atlas_fixture([(1, 'mineral', 'Mine', 39, -95, '{}', '', None)])
        (self.lib / 'map-set.json').write_text('{"name":"flat","files":{}}', encoding='utf-8')
        for registered in (False, True):
            with self.subTest(registered=registered):
                if registered:
                    self.registry({'flat': {'flat': True}})
                else:
                    (self.lib / install.REGISTRY).unlink()
                with self.server_library():
                    self.assertIsNone(map_sets.shared_atlas(self.lib))
                    self.assertEqual(server.resource_dbs(['mineral']), [path.resolve()])
                    from unittest import mock
                    with mock.patch.object(map_sets, 'connection', wraps=map_sets.connection) as opened:
                        self.assertEqual(len(list(server._resource_queries(-96, 38, -94, 40, ['mineral']))), 1)
                    self.assertEqual(len(opened.call_args_list), 1)
                    self.assert_mineral_count(1)

    def test_atlas_paths_are_deduplicated_after_resolving_links(self):
        import server
        root = self.shared_atlas_fixture([(1, 'mineral', 'Mine', 39, -95, '{}', '', None)])
        for name in ('alpha', 'beta'):
            alias = self.lib / 'derived/geo/maps' / name / 'library-data/geography/resources/atlas.sqlite'
            alias.parent.mkdir(parents=True)
            try:
                alias.symlink_to(root)
            except OSError:
                self.skipTest('File links are not available')
        with self.server_library():
            self.assertEqual(server.resource_dbs(['mineral']), [root.resolve()])
            self.assert_mineral_count(1)
        # The root name may itself be a link to a unit atlas.
        from engine import map_sets
        map_sets.close_all(self.lib)
        atlas = self.lib / 'derived/geo/maps/alpha/library-data/geography/resources/atlas.sqlite'
        atlas.unlink()
        root.replace(atlas)
        root.symlink_to(atlas)
        self.registry({'alpha': {}})
        with self.server_library():
            self.assertIsNone(map_sets.shared_atlas(self.lib))
            self.assertEqual(server.resource_dbs(['mineral']), [atlas.resolve()])
            self.assert_mineral_count(1)

    def test_shared_atlas_survives_namespaced_map_removal(self):
        from engine import map_sets
        root = self.shared_atlas_fixture([(1, 'mineral', 'Mine', 39, -95, '{}', 'survey', 'id')])
        before = root.read_bytes()
        with self.server_library():
            self.assert_mineral_count(1)
            handle = map_sets.connection(self.lib, root)
            for name in ('alpha', 'beta'):
                install.remove_map(self.lib, name)
                self.assertEqual(root.read_bytes(), before)
                self.assert_mineral_count(1)
            self.assertEqual(map_sets.connection(self.lib, root).execute('SELECT COUNT(*) FROM resource').fetchone(), (1,))
            self.assertFalse(handle.retired)

    def test_flat_map_atlas_not_owned_by_pack_disappears_on_removal(self):
        root = self.shared_atlas_fixture([(1, 'mineral', 'State mine', 39, -95, '{}', 'survey', 'state')])
        rel = 'library-data/geography/resources/atlas.sqlite'
        (self.lib / 'map-set.json').write_text(
            json.dumps({'name': 'flat', 'files': {rel: root.stat().st_size}}), encoding='utf-8')
        (self.lib / 'pack.json').write_text('{"map":"base"}', encoding='utf-8')
        (self.lib / 'pack-manifest.tsv').write_text(
            'path\tbytes\tsha256\npack.json\t14\t' + '0' * 64 + '\n', encoding='utf-8')
        self.registry({'flat': {'flat': True}, 'alpha': {}})
        with self.server_library():
            self.assert_mineral_count(1)
            install.remove_map(self.lib, 'flat')
            self.assertFalse(root.exists())
            self.assert_mineral_count(0)
            self.assertEqual(install.map_dirs(self.lib), {'alpha'})

    def test_flat_removal_keeps_pack_atlas_and_unknown_manifest_ownership(self):
        from engine import map_sets
        root = self.shared_atlas_fixture([(1, 'mineral', 'Pack mine', 39, -95, '{}', 'survey', 'pack')])
        before = root.read_bytes()
        rel = 'library-data/geography/resources/atlas.sqlite'
        for manifest in ('path\tbytes\tsha256\n' + rel + '\t' + str(len(before)) + '\t' + '0' * 64 + '\n',
                         'unreadable manifest', None):
            with self.subTest(manifest=manifest):
                (self.lib / 'map-set.json').write_text(
                    json.dumps({'name': 'flat', 'files': {rel: len(before)}}), encoding='utf-8')
                (self.lib / 'pack.json').write_text('{"map":"base"}', encoding='utf-8')
                path = self.lib / 'pack-manifest.tsv'
                if manifest is None:
                    path.unlink()
                else:
                    path.write_text(manifest, encoding='utf-8')
                self.registry({'flat': {'flat': True}, 'alpha': {}})
                with self.server_library():
                    self.assert_mineral_count(1)
                    install.remove_map(self.lib, 'flat')
                    self.assertEqual(root.read_bytes(), before)
                    self.assert_mineral_count(1)
                map_sets.close_all(self.lib)

    def test_atlas_wal_only_commits_change_data_token(self):
        from contextlib import closing
        from engine import map_sets
        rows = [(1, 'mineral', 'Mine', 39, -95, '{}', '', None)]
        paths = [self.resource_fixture('alpha', rows), self.shared_atlas_fixture(rows)]
        for path in paths:
            with self.subTest(atlas=path.relative_to(self.lib)), closing(sqlite3.connect(path)) as db:
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('PRAGMA wal_autocheckpoint=0')
                db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                before = map_sets.data_token(self.lib)
                main_stamp = map_sets.stamp(path)
                db.execute("UPDATE resource SET name='Changed mine'")
                db.commit()
                self.assertEqual(map_sets.stamp(path), main_stamp, 'test must change only the WAL')
                self.assertNotEqual(map_sets.data_token(self.lib), before)

    def test_shared_atlas_changes_invalidate_contents_info_and_pin_caches(self):
        import server
        from engine import map_sets
        from unittest import mock
        with self.server_library(), mock.patch.object(server, 'pack_info', return_value={'name': 'small'}):
            before = server.data_version()
            self.assertNotIn('mineral', server.map_info()['layers'])
            self.assert_mineral_count(0)
            root = self.shared_atlas_fixture([(1, 'mineral', 'Mine', 39, -95, '{}', '', None)])
            self.assertNotEqual(server.data_version(), before)
            self.assertIn('mineral', server.map_info()['layers'])
            self.assert_mineral_count(1)
            map_sets.close_all(self.lib)
            root.unlink()
            self.assertNotIn('mineral', server.map_info()['layers'])
            self.assert_mineral_count(0)

    def test_resource_duplicates_within_one_database_do_not_consume_slots(self):
        import server
        self.resource_fixture('alpha', [(1,'mineral','Mine repeat',39,-95,'{}','survey','same'),
                                        (2,'mineral','Mine repeat',39,-95,'{}','survey','same'),
                                        (3,'mineral','Other mine',39,-94.99,'{}','survey','other')])
        with self.server_library():
            self.assertEqual([p['name'] for p in server.resource_near(39,-95,'mineral',2)],
                             ['Mine repeat','Other mine'])
            self.assertEqual(server.resource_view(-96,38,-94,40,8,['mineral'])['records'], 2)
            self.assertEqual(server.pins(-96,38,-94,40,8,['mineral'])['sites'], 2)
            self.assertEqual(server.members(-96,38,-94,40,['mineral'],39,-95)['total'], 2)

    def test_fish_nearest_cross_map_duplicates_do_not_consume_slots(self):
        import server
        # Duplicate-heavy SQL batches must continue until the display limit.
        for name in ('alpha', 'beta'):
            rows = [
                (i + 1, 'fish_stocking', f'Lake {i:03}', 39, -95 + i * .001,
                 '{"FishType":"Trout"}', 'survey', f'{name}-{i}')
                for i in range(70)]
            rows += [(i + 100, 'fish_stocking', 'Lake 000', 39, -95,
                      '{"FishType":"Trout"}', 'survey', f'{name}-repeat-{i}')
                     for i in range(300)]
            self.resource_fixture(name, rows)
        with self.server_library():
            for limit in (2, 65):
                with self.subTest(limit=limit):
                    self.assertEqual([p['name'] for p in server.resource_near(39,-95,'fish_stocking',limit)],
                                     [f'Lake {i:03}' for i in range(limit)])

    def test_fish_nearest_same_name_cross_map_locations_match_combined(self):
        rows = [(1,'fish_stocking','Lake',39,-95,'{"FishType":"Trout"}','survey','a'),
                (2,'fish_stocking','Lake',39,-94.99998,'{"FishType":"Trout"}','survey','b')]
        args = ((-96,38,-94,40), (39,-95), ['fish_stocking'])
        combined = self.split_inventory_snapshot([rows], *args)
        # The upstream nearest key rounds coordinates to .001 degrees, even
        # when the records are more than a metre apart. Map splits cannot undo it.
        self.assertEqual(len(combined['nearest']['fish_stocking']), 1)
        self.assertEqual(self.split_inventory_snapshot([rows[:1],rows[1:]], *args), combined)

    def test_fish_records_across_maps_count_one_named_location(self):
        import server
        for name, source_id in [('alpha','first'),('beta','second')]:
            self.resource_fixture(name, [(1,'fish_stocking','Lake',39,-95,
                                          '{"FishType":"Trout"}','survey',source_id)])
        with self.server_library():
            view = server.resource_view(-96,38,-94,40,8,['fish_stocking'])
            self.assertEqual(view['records'], 2)
            self.assertEqual(view['points'][0]['count'], 1)
            self.assertEqual(view['points'][0]['name'], 'Lake')
            self.assertEqual(view['points'][0]['detail'], {'FishType':'Trout'})
            pins = server.pins(-96,38,-94,40,8,['fish_stocking'])
            self.assertEqual(pins['sites'], 1)
            self.assertEqual(pins['points'][0]['records'], 2)
            self.assertEqual(pins['points'][0]['name'], 'Lake')
            self.assertEqual(pins['points'][0]['detail'], {'FishType':'Trout'})

    def split_inventory_snapshot(self, partitions, box, centre, kinds, zoom=8, nearest_limit=50, member_limit=100):
        """Query the same inventory through the public APIs, without a real library."""
        import server
        from contextlib import closing
        from engine import map_sets
        paths = []
        try:
            for name, rows in zip(('alpha', 'beta', 'gamma'), partitions):
                geo = self.lib / 'derived/geo/maps' / name / 'derived/geo'
                geo.mkdir(parents=True, exist_ok=True)
                unit = geo.parents[1]
                (unit / 'map-set.json').write_text(json.dumps({'name': name}), encoding='utf-8')
                resources = [r for r in rows if r[1] not in ('hospital','lake')]
                paths.append(self.resource_fixture(name, resources))
                paths.append(self.resource_fixture(name, [r for r in rows if r[1] == 'lake'], water=True))
                path = geo / 'national.sqlite'
                paths.append(path)
                with closing(sqlite3.connect(path)) as db:
                    db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                    db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)',
                                   [(r[0],r[1],r[2],r[4],r[3]) for r in rows if r[1] == 'hospital'])
                    db.commit()
            self.registry({name: {} for name in ('alpha', 'beta', 'gamma')[:len(partitions)]})
            with self.server_library():
                resources = [k for k in kinds if k != 'hospital']
                west,south,east,north = box
                lat,lon = centre
                result = {'view': server.resource_view(west,south,east,north,zoom,resources),
                          'pins': server.pins(west,south,east,north,zoom,kinds),
                          'members': server.members(west,south,east,north,kinds,lat,lon,limit=member_limit),
                          'nearest': {k: server.near(lat,lon,[k],nearest_limit) for k in kinds}}
            # SQL/map discovery order is not part of these unordered collections.
            # Arithmetic regrouping can change only the final floating-point bits.
            from typing import Any
            def canonical(value, collection='') -> Any:
                if isinstance(value, float):
                    return round(value, 10)
                if isinstance(value, dict):
                    return {k: canonical(v, k) for k,v in value.items()}
                if isinstance(value, list):
                    values = [canonical(v) for v in value]
                    return (sorted(values, key=lambda v: json.dumps(v, sort_keys=True))
                            if collection in ('points', 'items') else values)
                return value
            return canonical(result)
        finally:
            map_sets.close_all(self.lib)
            server._pins.cache_clear()
            for path in paths:
                path.unlink()

    def test_distinct_submetre_services_and_exact_overlap_copies(self):
        # R7-ACCEPT-01: local poi ids are build counters, not OSM identities.
        for name in (None, ''):
            rows = [(1,'hospital',name,39,-95,'{}','survey','a'),
                    (2,'hospital',name,39 + .9/111194.92664455874,-95,'{}','survey','b')]
            args = ((-96,38,-94,40), (39,-95), ['hospital'])
            with self.subTest(name=name):
                combined = self.split_inventory_snapshot([rows], *args)
                self.assertEqual(combined['pins']['sites'], 2)
                self.assertEqual(combined['members']['total'], 2)
                self.assertEqual(len(combined['nearest']['hospital']), 2)
                self.assertEqual(self.split_inventory_snapshot([rows[:1],rows[1:]], *args), combined)
                self.assertEqual(self.split_inventory_snapshot([rows,rows], *args), combined)

    def test_nearest_stream_stops_before_transferring_the_window(self):
        import server
        from unittest import mock
        self.dense_fixture(count=10000)
        original = server._query_rows
        transferred = []
        def record(db, sql, args):
            for row in original(db, sql, args):
                if 'FROM poi WHERE' in sql:
                    transferred.append(row)
                yield row
        with self.server_library(), mock.patch.object(server, '_query_rows', record):
            self.assertEqual(len(server.near(39, -95, ['hospital'], 8)), 8)
        self.assertLess(len(transferred), 200, 'nearest transferred the entire 10,000-row window')

    def test_nearest_duplicate_tail_sorts_once_and_forgets_finished_buckets(self):
        import server
        from unittest import mock
        self.dense_fixture(count=10000, same_name=True)
        peak = [0]
        calls = [0]
        class Seen(set):
            def add(self, key):
                super().add(key)
                peak[0] = max(peak[0], len(self))
        original = server._distance_from
        def distance(*centre):
            callback = original(*centre)
            def counted(y, x):
                calls[0] += 1
                return callback(y, x)
            return counted
        with self.server_library(), mock.patch.object(server, 'set', Seen, create=True), \
                mock.patch.object(server, '_distance_from', distance):
            rows = server._nearest_services(-96, 38, -94, 40, ['hospital'], (39, -95), 50)
        self.assertGreater(len(rows), 1)
        self.assertLessEqual(calls[0], 20000, 'duplicate tails repeatedly re-sort the same window')
        self.assertLess(peak[0], 200, 'finished round-five buckets grow Python memory with the window')

    def test_nearest_names_preserve_embedded_nuls(self):
        rows = [(1, 'hospital', 'A\x00one', 39, -95, '{}', '', None),
                (2, 'hospital', 'A\x00two', 39, -95, '{}', '', None)]
        args = ((-96, 38, -94, 40), (39, -95), ['hospital'])
        combined = self.split_inventory_snapshot([rows], *args)['nearest']
        self.assertEqual([p['name'] for p in combined['hospital']], ['A\x00one', 'A\x00two'])
        self.assertEqual(self.split_inventory_snapshot([rows[:1], rows[1:]], *args)['nearest'], combined)

    def test_nearest_names_distinguish_null_from_empty(self):
        rows = [(1, 'hospital', None, 39, -95, '{}', '', None),
                (2, 'hospital', '', 39, -95, '{}', '', None)]
        args = ((-96, 38, -94, 40), (39, -95), ['hospital'])
        combined = self.split_inventory_snapshot([rows], *args)['nearest']
        self.assertEqual([p['name'] for p in combined['hospital']], [None, ''])
        self.assertEqual(self.split_inventory_snapshot([rows[1:], rows[:1]], *args)['nearest'], combined)

    def test_nearest_service_partitions_keep_distance_and_proximity_order(self):
        import math
        import random
        rng = random.Random(201516)
        rows = []
        names = (None, '', 'Clinic', 'CLINIC', 'A\x00one', 'A\x00two')
        for i in range(180):
            # Adjacent round-five buckets and strict proximity thresholds.
            y = 39 + (i % 20) * .0007
            x = -95 + (i // 20) * .0009
            x = math.nextafter(x, rng.choice((-math.inf, math.inf)))
            rows.append((i+1, 'hospital', names[i % len(names)], y, x, '{}', '', None))
        args = ((-96, 38, -94, 40), (39, -95), ['hospital'])
        for limit in (1, 8, 50):
            expected = self.split_inventory_snapshot([rows], *args, nearest_limit=limit)['nearest']
            for count in (1, 2, 3):
                shuffled = rows[:]
                rng.shuffle(shuffled)
                parts = [shuffled[i::count] for i in range(count)]
                with self.subTest(limit=limit, maps=count):
                    self.assertEqual(self.split_inventory_snapshot(parts, *args,
                                     nearest_limit=limit)['nearest'], expected)

    def test_nearest_round_five_collapse_precedes_limit_and_matches_partitions(self):
        # Upstream collapses this display key even inside one POI source.
        # Keep the closest member, not the last row or the first map.
        rows = [(i, 'hospital', '', 37.7170687, -97.2960476, '{}', '', None)
                for i in range(1, 131)]
        rows += [(200, 'hospital', '', 37.7170696, -97.2960459, '{}', '', None),
                 (201, 'hospital', '', 37.7176037, -97.2959407, '{}', '', None)]
        args = ((-98, 37, -97, 38), (37.6872, -97.3301), ['hospital'])
        combined = self.split_inventory_snapshot([rows], *args, nearest_limit=2)['nearest']
        self.assertEqual([(p['lat'], p['lon']) for p in combined['hospital']],
                         [(37.7170687, -97.2960476), (37.7176037, -97.2959407)])
        for partitions in ([rows[::-1]], [rows[:130], rows[130:]],
                           [rows[130:], rows[:130]], [rows, rows]):
            with self.subTest(sizes=[len(part) for part in partitions]):
                actual = self.split_inventory_snapshot(partitions, *args, nearest_limit=2)['nearest']
                self.assertEqual(actual, combined)

    def test_nearest_round_five_representative_is_closest_to_query_centre(self):
        rows = [(1, 'hospital', None, 39, -95.000001, '{}', '', None),
                (2, 'hospital', None, 39, -95.000002, '{}', '', None)]
        for centre, expected in (((39, -95), -95.000001), ((39, -95.01), -95.000002)):
            args = ((-96, 38, -94, 40), centre, ['hospital'])
            combined = self.split_inventory_snapshot([rows], *args, nearest_limit=1)['nearest']
            self.assertEqual(combined['hospital'][0]['lon'], expected)
            self.assertEqual(self.split_inventory_snapshot([rows[1:], rows[:1]], *args,
                                                          nearest_limit=1)['nearest'], combined)

    def test_nearest_round_five_exact_distance_ties_choose_content(self):
        rows = [(1, 'hospital', None, 39, -94.999999, '{}', '', None),
                (2, 'hospital', None, 39, -95.000001, '{}', '', None)]
        args = ((-96, 38, -94, 40), (39, -95), ['hospital'])
        expected = self.split_inventory_snapshot([rows], *args, nearest_limit=1)['nearest']
        self.assertEqual(expected['hospital'][0]['lon'], -95.000001)
        for parts in ([rows[::-1]], [rows[:1], rows[1:]], [rows[1:], rows[:1]]):
            self.assertEqual(self.split_inventory_snapshot(parts, *args,
                             nearest_limit=1)['nearest'], expected)

    def test_nearest_exact_ties_choose_content_not_map_or_row_order(self):
        # R7-ACCEPT-02 includes display-key ties and distinct limit=1 picks.
        for kind in ('fish_stocking', 'mineral', 'lake'):
            rows = [(99,kind,'Tie Lake' if kind == 'fish_stocking' else 'Alpha',39,-95,'{"FishType":"Trout","Counties":"A"}','survey','a'),
                    (1,kind,'Tie Lake' if kind == 'fish_stocking' else 'Other',39,-95,
                     '{"FishType":"Trout","Counties":"B"}','survey','b')]
            args = ((-96,38,-94,40), (39,-95), [kind])
            with self.subTest(kind=kind):
                combined = self.split_inventory_snapshot([rows], *args, nearest_limit=1)
                for parts in ([rows[::-1]], [rows[1:],rows[:1]], [rows[:1],rows[1:]]):
                    self.assertEqual(self.split_inventory_snapshot(parts, *args, nearest_limit=1), combined)
                self.assertIn('A', combined['nearest'][kind][0]['detail'] if kind == 'fish_stocking'
                              else combined['nearest'][kind][0]['name'])

    def test_same_name_group_representative_uses_content_not_max_latitude(self):
        # R7-ACCEPT-03: upstream's first/last row and SQL's MAX row are accidental.
        rows = [(9,'fish_stocking','Clear Lake',39.01,-94.99,
                 '{"FishType":"Trout","Counties":"A"}','survey','z'),
                (1,'fish_stocking','Clear Lake',39.02,-94.98,
                 '{"FishType":"Trout","Counties":"B"}','survey','a')]
        args = ((-96,38,-94,40), (39,-95), ['fish_stocking'])
        combined = self.split_inventory_snapshot([rows], *args)
        self.assertEqual(combined['view']['points'][0]['detail']['Counties'], 'A')
        self.assertEqual(combined['pins']['points'][0]['detail']['Counties'], 'A')
        for parts in ([rows[::-1]], [rows[:1],rows[1:]], [rows[1:],rows[:1]]):
            self.assertEqual(self.split_inventory_snapshot(parts, *args), combined)

    def place_snapshot(self, partitions, limit=1):
        import server
        from contextlib import closing
        from engine import map_sets
        paths = []
        try:
            for name, rows in zip(('alpha','beta','gamma'), partitions):
                geo = self.lib / 'derived/geo/maps' / name / 'derived/geo'
                geo.mkdir(parents=True, exist_ok=True)
                (geo.parents[1] / 'map-set.json').write_text(json.dumps({'name':name}), encoding='utf-8')
                path = geo / 'places.sqlite'
                paths.append(path)
                with closing(sqlite3.connect(path)) as db:
                    db.executescript('CREATE TABLE place(id INTEGER PRIMARY KEY,name,kind,detail,lat,lon,rank,source);'
                                     'CREATE VIRTUAL TABLE place_fts USING fts5(name,detail);')
                    db.executemany('INSERT INTO place VALUES (?,?,?,?,?,?,?,?)', rows)
                    db.executemany('INSERT INTO place_fts(rowid,name,detail) VALUES (?,?,?)',
                                   [(r[0],r[1],r[3]) for r in rows])
                    db.commit()
            self.registry({name:{} for name in ('alpha','beta','gamma')[:len(partitions)]})
            with self.server_library():
                return server.places('Inventory', limit=limit, near=(39,-95))
        finally:
            map_sets.close_all(self.lib)
            for path in paths:
                path.unlink()

    def test_r8_no_id_overlap_uses_seven_decimal_coordinates(self):
        import server
        for kind in ('mineral', 'lake'):
            with self.subTest(kind=kind):
                rows = [(1,kind,'Inventory',39.250000011,-94.75,'{}','survey',None),
                        (2,kind,'Inventory',39.250000021,-94.75,'{}','survey',None)]
                snapshot = self.split_inventory_snapshot([[rows[0]],[rows[1]]],
                    (-96,38,-94,40),(39.25,-94.75),[kind])
                # The view reads atlases only; the lake fixture is in water.sqlite.
                self.assertEqual(snapshot['view']['records'], 0 if kind == 'lake' else 1)
                self.assertEqual(snapshot['pins']['sites'], 1)
                self.assertEqual(snapshot['members']['total'], 1)
                self.assertEqual(len(snapshot['nearest'][kind]), 1)

    def test_r9_members_empty_and_invalid_detail_matches_legacy_parser(self):
        import server
        from engine import map_sets
        for raw in (None, '', '{}', '   ', '{invalid'):
            with self.subTest(detail=raw):
                path = self.resource_fixture('alpha', [(1,'mineral','Mine',39,-95,raw,'survey','id')])
                try:
                    with self.server_library():
                        if raw in ('   ', '{invalid'):
                            with self.assertRaises(json.JSONDecodeError):
                                server.members(-96,38,-94,40,['mineral'],39,-95)
                        else:
                            result = server.members(-96,38,-94,40,['mineral'],39,-95)
                            self.assertEqual(result['total'], 1)
                            self.assertEqual(result['items'][0]['detail'], {})
                finally:
                    map_sets.close_all(self.lib)
                    path.unlink()

    def test_r9_places_display_cap_boundaries(self):
        # A raw prefix full of one display key must not hide Zulu.
        for count in (199, 200, 201):
            rows = [(1,'Zulu Inventory','Town','Inventory',39,-95,1,'survey')]
            rows += [(i+2,'Alpha Inventory','Town',f'Inventory {i:04}',39,-95,1,'survey')
                     for i in range(count-1)]
            with self.subTest(count=count):
                combined = self.place_snapshot([rows], limit=20)
                self.assertEqual([r['name'] for r in combined], ['Alpha Inventory','Zulu Inventory'])
                self.assertEqual(self.place_snapshot([rows[::3],rows[1::3],rows[2::3]], limit=20), combined)

    def test_r8_places_cap_uses_final_rank_then_content(self):
        rows = [(i+1,f'Zulu {i:03}','Town','Inventory',39,-95,1,'survey') for i in range(205)]
        rows.append((999,'Alpha 000','Town','Inventory',39,-95,1,'survey'))
        combined = self.place_snapshot([rows], limit=50)
        self.assertEqual(combined[0]['name'], 'Alpha 000')
        self.assertEqual(self.place_snapshot([rows[::3],rows[1::3],rows[2::3]], limit=50), combined)
        # The SQL prefix must honor proximity before rank, not just fix alphabetic ties.
        rows[-1] = (999,'Alpha 000','Town','Inventory',39,-95,9,'survey')
        rows[:-1] = [(r[0],r[1],r[2],r[3],45,-100,r[6],r[7]) for r in rows[:-1]]
        combined = self.place_snapshot([rows])
        self.assertEqual(combined[0]['name'], 'Alpha 000')
        self.assertEqual(self.place_snapshot([rows[::2],rows[1::2]]), combined)

    def water_snapshot(self, partitions, indexed=False, limit=20):
        import server
        from contextlib import closing
        from engine import map_sets
        paths = []
        try:
            for name, rows in zip(('alpha','beta','gamma'), partitions):
                paths.append(self.resource_fixture(name, rows, water=True))
                if indexed:
                    with closing(sqlite3.connect(paths[-1])) as db:
                        db.execute('CREATE VIRTUAL TABLE water_fts USING fts5(name)')
                        db.executemany('INSERT INTO water_fts(rowid,name) VALUES (?,?)', [(r[0],r[2]) for r in rows])
                        db.commit()
            self.registry({n:{} for n in ('alpha','beta','gamma')[:len(partitions)]})
            with self.server_library():
                return server.water_places('Inventory', limit=limit, near=(39,-95))
        finally:
            map_sets.close_all(self.lib)
            for path in paths:
                path.unlink()

    def test_r9_water_display_cap_boundaries(self):
        for indexed, cap in ((False,300),(True,6000)):
            for count in (cap-1,cap,cap+1):
                rows = [(1,'lake','Zulu Inventory Lake',39,-95,'{}','survey','z')]
                rows += [(i+2,'lake','Alpha Inventory Lake',39,-95,json.dumps({'state':str(i)}),'survey',str(i))
                         for i in range(count-1)]
                with self.subTest(indexed=indexed,count=count):
                    combined = self.water_snapshot([rows], indexed)
                    self.assertEqual([r['name'] for r in combined], ['Alpha Inventory Lake','Zulu Inventory Lake'])
                    self.assertEqual(self.water_snapshot([rows[::3],rows[1::3],rows[2::3]], indexed), combined)
                    if not indexed:
                        self.assertEqual(self.water_snapshot([rows], True), combined)

    def test_r9_water_builds_each_candidate_once(self):
        import server
        from unittest import mock
        rows = [(i+1,'lake',f'Inventory Lake {i:04}',39,-95,'{}','survey',str(i)) for i in range(350)]
        loads = json.loads
        for indexed in (False,True):
            calls = []
            def counted(raw, *args, **kwargs):
                if raw == '{}':
                    calls.append(raw)
                return loads(raw, *args, **kwargs)
            with self.subTest(indexed=indexed), mock.patch.object(server.json,'loads',side_effect=counted):
                result = self.water_snapshot([rows], indexed)
                self.assertEqual(len(result),20)
                self.assertLessEqual(len(calls),len(rows),'SQL ranking rebuilds each water candidate')

    def test_r8_water_cap_uses_score_then_content(self):
        import server
        from engine import map_sets
        def snapshot(partitions, indexed=False, near=None):
            paths = []
            try:
                for name, rows in zip(('alpha','beta','gamma'), partitions):
                    path = self.resource_fixture(name, rows, water=True)
                    paths.append(path)
                    if indexed:
                        with sqlite3.connect(path) as db:
                            db.execute('CREATE VIRTUAL TABLE water_fts USING fts5(name)')
                            db.executemany('INSERT INTO water_fts(rowid,name) VALUES (?,?)', [(r[0],r[2]) for r in rows])
                self.registry({name:{} for name in ('alpha','beta','gamma')[:len(partitions)]})
                with self.server_library():
                    return server.water_places('Inventory', limit=50, near=near)
            finally:
                map_sets.close_all(self.lib)
                for path in paths:
                    path.unlink()
        for indexed, count in ((False,305),(True,6005)):
            with self.subTest(indexed=indexed):
                rows = [(i+1,'lake',f'Zulu Inventory Lake {i:04}',39,-95,'{}','water',str(i)) for i in range(count)]
                rows.append((count+1,'lake','Alpha Inventory Lake',39,-95,'{}','water','last'))
                combined = snapshot([rows], indexed)
                self.assertEqual(combined[0]['name'], 'Alpha Inventory Lake')
                self.assertEqual(snapshot([rows[::3],rows[1::3],rows[2::3]], indexed), combined)
        rows[-1] = (count+1,'lake','ZZZ Inventory Lake',40,-95,'{}','water','last')
        combined = snapshot([rows], near=(40,-95))
        self.assertEqual(combined[0]['name'], 'ZZZ Inventory Lake')
        self.assertEqual(snapshot([rows[::3],rows[1::3],rows[2::3]], near=(40,-95)), combined)

    def test_r9_members_display_cap_boundaries(self):
        # Named-service display dedup is proximity-based, not resource identity.
        # The late distinct clinic must survive a raw prefix of repeated clinics.
        for count in (1999,2000,2001):
            rows = [(1,'hospital','Zulu clinic',39.0006,-95,'{}','survey','z')]
            rows += [(i+2,'hospital','Alpha clinic',39+i*.0000002,-95,'{}','survey',str(i)) for i in range(count-1)]
            args = ((-96,38,-94,40),(39,-95),['hospital'])
            with self.subTest(count=count):
                combined = self.split_inventory_snapshot([rows],*args,nearest_limit=1)
                self.assertEqual({r['name'] for r in combined['members']['items']},{'Alpha clinic','Zulu clinic'})
                self.assertEqual(combined['members']['total'],2)
                split = self.split_inventory_snapshot([rows[::3],rows[1::3],rows[2::3]],*args,nearest_limit=1)
                self.assertEqual(split['members'],combined['members'])

    def test_r9_resource_member_identity_cap_boundaries(self):
        for count in (1999,2000,2001):
            rows = [(1,'mineral','Alpha mine',39,-95,'{}','survey','same'),
                    (2,'mineral','Alpha mine',39,-95,'{"Inventory":1}','survey','same')]
            rows += [(i+3,'mineral',f'Mine {i:04}',39,-95,'{}','survey',str(i)) for i in range(count-2)]
            args = ((-96,38,-94,40),(39,-95),['mineral'])
            with self.subTest(count=count):
                combined = self.split_inventory_snapshot([rows],*args,nearest_limit=1,member_limit=2000)['members']
                self.assertEqual(combined['total'],count-1)
                self.assertEqual({r['name'] for r in combined['items']},
                                 {'Alpha mine'} | {f'Mine {i:04}' for i in range(count-2)})
                self.assertEqual(self.split_inventory_snapshot([rows[::3],rows[1::3],rows[2::3]],*args,
                                                             nearest_limit=1,member_limit=2000)['members'],combined)

    def test_r9_unique_member_names_keep_bounded_row_transfer(self):
        import server
        from unittest import mock
        self.dense_fixture(count=10000)
        query_rows = server._query_rows
        transferred = []
        def record(db,sql,args):
            for row in query_rows(db,sql,args):
                if sql.startswith('SELECT cls,name,lon,lat,'):
                    transferred.append(row)
                yield row
        with self.server_library(), mock.patch.object(server,'_query_rows',record):
            self.assertEqual(server.members(-96,38,-94,40,['hospital'],39,-95)['total'],2000)
        self.assertLessEqual(len(transferred),2001,
                             'unique names cannot display-collapse; do not spill/transfer the full inventory')

    def test_r9_members_round_distance_once_before_map_merge(self):
        import server
        from engine import map_sets
        from unittest import mock
        for part,name in enumerate(('alpha','beta')):
            self.resource_fixture(name,[(i+1,'mineral',f'Mine {part}-{i}',39,-95,'{}','survey',f'{part}-{i}')
                                        for i in range(100)])
        original = map_sets._ReadOnly.create_function
        rounds = []
        def register(db,name,n,func,*args,**kwargs):
            callback = func
            if name == 'member_round':
                def rounded(km):
                    rounds.append(km)
                    return func(km)
                callback = rounded
            return original(db,name,n,callback,*args,**kwargs)
        from contextlib import contextmanager
        group_store = server._group_store
        class Store:
            def __init__(self,db):
                self.db = db
            def __getattr__(self,name):
                return getattr(self.db,name)
            def create_function(self,name,n,func,*args,**kwargs):
                callback = func
                if name == 'member_round':
                    def rounded(km):
                        rounds.append(km)
                        return func(km)
                    callback = rounded
                return self.db.create_function(name,n,callback,*args,**kwargs)
        @contextmanager
        def merged_store():
            with group_store() as db:
                yield Store(db)
        with self.server_library(), mock.patch.object(map_sets._ReadOnly,'create_function',register), \
                mock.patch.object(server,'_group_store',merged_store):
            self.assertEqual(server.members(-96,38,-94,40,['mineral'],39,-95)['total'],200)
        self.assertEqual(len(rounds),200)

    def test_r9_nearest_overlap_does_not_execute_a_wrapped_select_per_row(self):
        import server
        from engine import map_sets
        from unittest import mock
        for name in ('alpha','beta'):
            self.resource_fixture(name,[(1,'mineral','Mine',39,-95,'{}','survey','same')])
        original = map_sets._ReadOnly.execute
        statements = []
        def record(db,sql,*args,**kwargs):
            statements.append(sql)
            return original(db,sql,*args,**kwargs)
        with self.server_library(), mock.patch.object(map_sets._ReadOnly,'execute',record):
            self.assertEqual(len(server.resource_near(39,-95,'mineral',8)),1)
        self.assertFalse(any('SELECT other_resource(' in sql for sql in statements),
                         'overlap already has a Python callback; do not execute it through another read gate')

    def test_r8_members_cap_uses_distance_date_then_content(self):
        import server
        from engine import map_sets
        from contextlib import closing
        for kind in ('hospital','mineral','fish_stocking'):
            with self.subTest(kind=kind):
                geo = self.lib / 'derived/geo/maps/alpha/derived/geo'
                rows = [(i+1,kind,f'Alpha {i:04}',39,-94.98,'{}','survey',str(i)) for i in range(2100)]
                rows.append((9999,kind,'Zulu nearest',39,-95,'{}','survey','last'))
                path = geo / 'national.sqlite' if kind == 'hospital' else None
                try:
                    if path:
                        with closing(sqlite3.connect(path)) as db:
                            db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                            db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)',[(r[0],r[1],r[2],r[4],r[3]) for r in rows])
                            db.commit()
                    else:
                        path = self.resource_fixture('alpha', rows)
                    with self.server_library():
                        result = server.members(-96,38,-94,40,[kind],39,-95)
                    self.assertEqual(result['items'][0]['name'], 'Zulu nearest')
                    self.assertEqual(result['items'][0]['km'], 0)
                    self.assertTrue(result['capped'])
                finally:
                    map_sets.close_all(self.lib)
                    path.unlink()
        # Within a rounded-distance bucket newest stocking precedes content.
        rows = [(i+1,'fish_stocking',f'Alpha {i:04}',39,-95,
                 '{"WeekOfPlantStart":"2020-01-01"}','survey',str(i)) for i in range(2100)]
        rows.append((9999,'fish_stocking','Zulu newest',39,-94.999999,
                     '{"WeekOfPlantStart":"2026-01-01"}','survey','last'))
        path = self.resource_fixture('alpha', rows)
        with self.server_library():
            self.assertEqual(server.members(-96,38,-94,40,['fish_stocking'],39,-95)['items'][0]['name'], 'Zulu newest')

    def test_r8_dense_resources_do_not_build_window_or_row_json_keys(self):
        import server
        from engine import map_sets
        from unittest import mock
        self.dense_fixture(count=1000)
        sql = []
        rows = map_sets._ReadOnly.rows
        def record(db, statement, *args, **kwargs):
            sql.append(statement.upper())
            return rows(db, statement, *args, **kwargs)
        with self.server_library(), mock.patch.object(map_sets._ReadOnly,'rows',record), \
                mock.patch.object(server.json,'dumps',wraps=json.dumps) as dumps:
            self.assertEqual(server.resource_view(-96,38,-94,40,8,['mineral'])['records'],1000)
            server._pins.cache_clear()
            self.assertEqual(server.pins(-96,38,-94,40,8,['mineral'])['sites'],1000)
            self.assertEqual(len(server.resource_near(39,-95,'mineral',8)),8)
            native = server.members(-96,38,-94,40,['mineral'],39,-95)
            self.assertEqual(native['total'],1000)
            # SQLite math functions are optional in packaged Python builds.
            for db,where,args in server._resource_queries(-96,38,-94,40,['mineral']):
                setattr(db,'map_math',False)
            self.assertEqual(server.members(-96,38,-94,40,['mineral'],39,-95),native)
        self.assertFalse(any('ROW_NUMBER() OVER' in q or 'FIRST_VALUE(' in q for q in sql),
                         'resource queries sort full windows to select representatives')
        self.assertLess(dumps.call_count,50,'content ordering serializes every member row')

    def address_snapshot(self, partitions, query, german=False):
        import server
        from contextlib import closing
        from engine import map_sets
        paths = []
        try:
            for name, rows in zip(('alpha','beta','gamma'), partitions):
                geo = self.lib / 'derived/geo/maps' / name / 'derived/geo'
                geo.mkdir(parents=True,exist_ok=True)
                (geo.parents[1] / 'map-set.json').write_text(json.dumps({'name':name}),encoding='utf-8')
                path = geo / ('addresses/DE.sqlite' if german else 'addresses.sqlite')
                path.parent.mkdir(parents=True,exist_ok=True)
                paths.append(path)
                with closing(sqlite3.connect(path)) as db:
                    db.execute('CREATE TABLE addr(num,street,city,state,zip,lat,lon,norm' + (',district)' if german else ')'))
                    if german:
                        db.executescript("CREATE TABLE meta(key,value); INSERT INTO meta VALUES ('norm','de-1'),('source','Berlin open data')")
                    db.executemany('INSERT INTO addr VALUES (' + ','.join('?' * (9 if german else 8)) + ')',rows)
                    db.commit()
            self.registry({n:{} for n in ('alpha','beta','gamma')[:len(partitions)]})
            with self.server_library():
                return server.places(query,limit=8,near=(52.5,13.4))
        finally:
            map_sets.close_all(self.lib)
            for path in paths:
                path.unlink()

    def test_r9_address_display_cap_boundaries(self):
        from engine import address_search
        for german, cap in ((False,24),(True,500)):
            street = 'Lindenstraße' if german else 'Cedar Street'
            norm = address_search.normalize_de(street) if german else address_search.normalize(street)
            for qualified in (False,True):
                query = ('Lindenstraße 12' if german else '12 Cedar') + (' Zielstadt' if qualified else '')
                for count in (cap-1,cap,cap+1):
                    target = ('12',street,'Zielstadt','BE','10117',52.9,13.4,norm)
                    other = ('12',street,'Andere Stadt','BE','10117',52.5,13.4,norm)
                    rows = [target + (('Mitte',) if german else ())]
                    rows += [other + (('Andere',) if german else ())] * (count-1)
                    with self.subTest(german=german,qualified=qualified,count=count):
                        combined = self.address_snapshot([rows],query,german)
                        self.assertEqual(len(combined),1 if qualified else 2)
                        self.assertEqual(combined[-1]['lat'],52.9)
                        self.assertEqual(self.address_snapshot([rows[::3],rows[1::3],rows[2::3]],query,german),combined)

    def test_r9_german_qualifier_precedes_nearer_unrelated_addresses(self):
        from engine import address_search
        norm = address_search.normalize_de('Lindenstraße')
        rows = [('12','Lindenstraße','Zielstadt','BE','10117',52.9,13.4,norm,'Mitte')]
        rows += [('12','Lindenstraße','Andere Stadt','BE','10117',52.5+i*.000001,13.4,norm,'Andere') for i in range(500)]
        for q in ('Lindenstraße 12 Zielstadt','12 Lindenstraße Zielstadt',
                  'Lindenstraße 12 10117 Zielstadt','Lindenstraße 12 Mitte'):
            with self.subTest(query=q):
                combined = self.address_snapshot([rows],q,True)
                self.assertEqual(len(combined),1)
                self.assertEqual(combined[0]['detail'],'10117 Zielstadt-Mitte')
                self.assertEqual(self.address_snapshot([rows[::3],rows[1::3],rows[2::3]],q,True),combined)

    def test_r8_address_representative_precedes_local_cap(self):
        import server
        from contextlib import closing
        from engine import map_sets, address_search
        def snapshot(partitions):
            paths = []
            try:
                for name, zips in zip(('alpha', 'beta'), partitions):
                    geo = self.lib / 'derived/geo/maps' / name / 'derived/geo'
                    path = geo / 'addresses.sqlite'
                    paths.append(path)
                    with closing(sqlite3.connect(path)) as db:
                        db.execute('CREATE TABLE addr(num,street,city,state,zip,lat,lon,norm)')
                        db.executemany('INSERT INTO addr VALUES (?,?,?,?,?,?,?,?)',
                            [('12','Cedar Street','Inventory','KS',z,39,-95,
                              address_search.normalize('Cedar Street')) for z in zips])
                        db.commit()
                self.registry({name:{} for name in ('alpha','beta')[:len(partitions)]})
                with self.server_library():
                    return server.places('12 Cedar', limit=1, near=(39,-95))
            finally:
                map_sets.close_all(self.lib)
                for path in paths:
                    path.unlink()
        combined = snapshot([['99999'] * 30 + ['00000']])
        self.assertEqual(combined[0]['detail'], 'Inventory, KS, 00000')
        self.assertEqual(snapshot([['99999'] * 30, ['00000']]), combined)

    def test_search_rank_ties_choose_content_before_limit(self):
        # R7-ACCEPT-04: equal effective rank used to retain map/row discovery order.
        rows = [(1,'Zulu','Town','Inventory B',39,-95,1,'survey'),
                (99,'Alpha','Town','Inventory A',39,-95,1,'survey')]
        expected = self.place_snapshot([rows])
        self.assertEqual(expected[0]['name'], 'Alpha')
        for parts in ([rows[::-1]], [rows[:1],rows[1:]], [rows[1:],rows[:1]]):
            self.assertEqual(self.place_snapshot(parts), expected)

    def test_source_identity_representative_is_content_based(self):
        rows = [(1,'mineral','Zulu',39,-95,'{"commod1":"zinc"}','survey','same'),
                (2,'mineral','Alpha',39.01,-95,'{"commod1":"gold"}','survey','same')]
        args = ((-96,38,-94,40), (39,-95), ['mineral'])
        combined = self.split_inventory_snapshot([rows], *args)
        self.assertEqual(combined['nearest']['mineral'][0]['name'], 'Alpha')
        for parts in ([rows[::-1]], [rows[:1],rows[1:]], [rows[1:],rows[:1]]):
            self.assertEqual(self.split_inventory_snapshot(parts, *args), combined)

    def test_missing_source_identity_preserves_null_empty_and_local_multiplicity(self):
        rows = [(1,'mineral','Mine',39,-95,'{}','survey',None),
                (2,'mineral','Mine',39,-95,'{}','survey','')]
        args = ((-96,38,-94,40), (39,-95), ['mineral'])
        combined = self.split_inventory_snapshot([rows], *args)
        self.assertEqual(combined['view']['records'], 2)
        self.assertEqual(self.split_inventory_snapshot([rows[:1],rows[1:]], *args), combined)
        # Two local records without source ids and the same content stay two
        # when one map has only a sparse overlapping copy of that content.
        rows[1] = (*rows[1][:-1], None)
        combined = self.split_inventory_snapshot([rows], *args)
        self.assertEqual(combined['view']['records'], 2)
        self.assertEqual(self.split_inventory_snapshot([rows[:1],rows], *args), combined)

    def content_partition_property(self):
        import random
        rows = [(1,'hospital',None,39,-95,'{}','survey','h1'),
                (2,'hospital',None,39 + .9/111194.92664455874,-95,'{}','survey','h2'),
                (3,'fish_stocking','Tie Lake',39,-95,'{"FishType":"Trout","Counties":"B"}','survey','f2'),
                (4,'fish_stocking','Tie Lake',39,-95,'{"FishType":"Trout","Counties":"A"}','survey','f1'),
                (5,'fish_stocking','Group Lake',39.01,-94.99,'{"FishType":"Bass","Counties":"A"}','survey','g1'),
                (6,'fish_stocking','Group Lake',39.02,-94.98,'{"FishType":"Bass","Counties":"B"}','survey','g2'),
                (7,'mineral','Zulu',39,-95,'{"commod1":"zinc"}','survey','m1'),
                (8,'mineral','Alpha',39,-95,'{"commod1":"gold"}','survey','m2'),
                (9,'lake','Zulu Lake',39,-95,'{"state":"MO"}','water','w1'),
                (10,'lake','Alpha Lake',39,-95,'{"state":"KS"}','water','w2')]
        box, centre = (-96,38,-94,40), (39,-95)
        kinds = ['hospital','fish_stocking','mineral','lake']
        combined = self.split_inventory_snapshot([rows],box,centre,kinds,nearest_limit=1)
        places = [(1,'Zulu','Town','Inventory B',39,-95,1,'survey'),
                  (2,'Alpha','Town','Inventory A',39,-95,1,'survey')]
        search = self.place_snapshot([places])
        rng = random.Random(770239)
        for count in (2,3):
            for trial in range(4):
                assignment = [rng.randrange(count) for _ in rows]
                parts = [[r for r,a in zip(rows,assignment) if a == n] for n in range(count)]
                for duplicate in (False,True):
                    copied = [part[:] for part in parts]
                    if duplicate:
                        for i in (0,3,6,8):
                            copied[(assignment[i]+1) % count].append(rows[i])
                    with self.subTest(count=count,trial=trial,duplicate=duplicate):
                        self.assertEqual(self.split_inventory_snapshot(copied,box,centre,kinds,nearest_limit=1),combined)
                self.assertEqual(self.place_snapshot([[places[1]],[places[0]]]),search)
        # Upstream's longitude candidate omission is deliberately excluded.
        return {'inventory':combined,'search':search}

    def test_content_partition_property(self):
        self.content_partition_property()

    def test_content_partition_property_under_two_hash_seeds(self):
        import os
        import subprocess
        import sys
        code = ('import json; from app.tests.test_map_sets import MapSetsTest; '
                'case=MapSetsTest(); case.setUp(); '
                'print(json.dumps(case.content_partition_property(),sort_keys=True)); case.doCleanups()')
        outputs = []
        for seed in ('0','1'):
            env = {k:v for k,v in os.environ.items() if k not in ('PYTHONPATH','LASTBOOK_DATA')}
            env['PYTHONHASHSEED'] = seed
            run = subprocess.run([sys.executable,'-B','-c',code],cwd=Path(__file__).resolve().parents[2],
                                 env=env,capture_output=True,text=True,encoding='utf-8',timeout=120)
            self.assertEqual(run.returncode,0,run.stderr)
            outputs.append(json.loads(run.stdout))
        self.assertEqual(outputs[0],outputs[1])

    def test_single_map_non_ties_match_fixed_d7d3967_outputs(self):
        # Captured by executing d7d3967 server.py, not inferred from this engine.
        rows = [(1,'fish_stocking','Clear Lake',39,-95,'{"FishType":"Trout","Counties":"KS"}','survey','fish'),
                (2,'mineral','Gold Mine',39.02,-94.98,'{"commod1":"gold"}','survey','mineral'),
                (3,'hospital','Clinic',39.01,-94.99,'{}','survey','hospital')]
        actual = self.split_inventory_snapshot([rows],(-96,38,-94,40),(39,-95),
                                               ['fish_stocking','mineral','hospital'],zoom=17)
        actual['search'] = self.place_snapshot([[(1,'Nearby','Town','Inventory',39,-95,1,'survey'),
                                                (2,'Faraway','Town','Inventory',40,-95,2,'survey')]],limit=2)
        expected = {'view': {'points': [{'cls': 'fish_stocking',
                              'lat': 39.0,
                              'lon': -95.0,
                              'count': 1,
                              'record_count': 1,
                              'name': 'Clear Lake',
                              'label': 'Fish-stocking record',
                              'detail': {'FishType': 'Trout', 'Counties': 'KS'},
                              'source': 'survey'},
                             {'cls': 'mineral',
                              'lat': 39.02,
                              'lon': -94.98,
                              'count': 1,
                              'record_count': 1,
                              'name': 'Gold Mine',
                              'label': 'Recorded mineral / mine',
                              'detail': {'commod1': 'gold'},
                              'source': 'survey'}],
                  'records': 2,
                  'truncated': False},
         'pins': {'points': [{'kinds': {'mineral': 1},
                              'count': 1,
                              'records': 1,
                              'lat': 39.02,
                              'lon': -94.98,
                              'bbox': [-94.98, 39.02, -94.98, 39.02],
                              'name': 'Gold Mine',
                              'detail': {'commod1': 'gold'},
                              'source': 'survey',
                              'cls': 'mineral',
                              'label': 'Recorded mineral / mine',
                              'summary': 'gold',
                              'spot': False},
                             {'kinds': {'hospital': 1},
                              'count': 1,
                              'records': 1,
                              'lat': 39.01,
                              'lon': -94.99,
                              'bbox': [-94.99, 39.01, -94.99, 39.01],
                              'name': 'Clinic',
                              'detail': {},
                              'source': '',
                              'cls': 'hospital',
                              'label': 'Hospital',
                              'summary': '',
                              'spot': False},
                             {'kinds': {'fish_stocking': 1},
                              'count': 1,
                              'records': 1,
                              'lat': 39.0,
                              'lon': -95.0,
                              'bbox': [-95, 39, -95, 39],
                              'name': 'Clear Lake',
                              'detail': {'FishType': 'Trout', 'Counties': 'KS'},
                              'source': 'survey',
                              'cls': 'fish_stocking',
                              'label': 'Fish-stocking record',
                              'summary': 'Trout · KS',
                              'spot': False}],
                  'sites': 3,
                  'truncated': False,
                  'cell': [1e-06, 1e-06]},
         'members': {'items': [{'cls': 'fish_stocking',
                                'label': 'Fish-stocking record',
                                'name': 'Clear Lake',
                                'lat': 39,
                                'lon': -95,
                                'detail': {'FishType': 'Trout', 'Counties': 'KS'},
                                'summary': 'Trout · KS',
                                'source': 'survey',
                                'km': 0.0,
                                'dir': 'north'},
                               {'cls': 'hospital',
                                'label': 'Hospital',
                                'name': 'Clinic',
                                'lon': -94.99,
                                'lat': 39.01,
                                'summary': '',
                                'detail': {},
                                'source': '',
                                'km': 1.4082171193,
                                'dir': 'north-east'},
                               {'cls': 'mineral',
                                'label': 'Recorded mineral / mine',
                                'name': 'Gold Mine',
                                'lat': 39.02,
                                'lon': -94.98,
                                'detail': {'commod1': 'gold'},
                                'summary': 'gold',
                                'source': 'survey',
                                'km': 2.8163592731,
                                'dir': 'north-east'}],
                     'total': 3,
                     'capped': False},
         'nearest': {'fish_stocking': [{'cls': 'fish_stocking',
                                        'label': 'Fish-stocking record',
                                        'name': 'Clear Lake',
                                        'lat': 39,
                                        'lon': -95,
                                        'km': 0.0,
                                        'dir': 'north',
                                        'detail': 'Trout · KS · historical stocking record',
                                        'source': 'survey'}],
                     'mineral': [{'cls': 'mineral',
                                  'label': 'Recorded mineral / mine',
                                  'name': 'Gold Mine',
                                  'lat': 39.02,
                                  'lon': -94.98,
                                  'km': 2.82,
                                  'dir': 'north-east',
                                  'detail': 'gold',
                                  'source': 'survey'}],
                     'hospital': [{'cls': 'hospital',
                                   'label': 'Hospital',
                                   'name': 'Clinic',
                                   'lat': 39.01,
                                   'lon': -94.99,
                                   'km': 1.41,
                                   'dir': 'north-east'}]},
         'search': [{'name': 'Nearby',
                     'kind': 'Town',
                     'detail': 'Inventory',
                     'lat': 39,
                     'lon': -95,
                     'source': 'survey',
                     'onMap': False},
                    {'name': 'Faraway',
                     'kind': 'Town',
                     'detail': 'Inventory',
                     'lat': 40,
                     'lon': -95,
                     'source': 'survey',
                     'onMap': False}]}
        self.assertEqual(actual, expected)

    def test_member_limit_ties_choose_content(self):
        rows = [(1,'hospital','Zulu',39,-95,'{}','survey','z'),
                (99,'hospital','Alpha',39,-95,'{}','survey','a')]
        args = ((-96,38,-94,40),(39,-95),['hospital'])
        combined = self.split_inventory_snapshot([rows],*args,member_limit=1)
        self.assertEqual(combined['members']['items'][0]['name'],'Alpha')
        self.assertEqual(self.split_inventory_snapshot([rows[1:],rows[:1]],*args,member_limit=1),combined)

    def test_mixed_cluster_kind_ties_choose_content(self):
        import server
        from contextlib import closing
        from engine import map_sets
        for kinds in (('pharmacy','hospital'),('hospital','pharmacy')):
            paths = []
            try:
                for name,kind in zip(('alpha','beta'),kinds):
                    path = self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite'
                    paths.append(path)
                    with closing(sqlite3.connect(path)) as db:
                        db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                        db.execute('INSERT INTO poi VALUES (1,?,?,?,?)',(kind,kind,-95,39))
                        db.commit()
                with self.server_library():
                    self.assertEqual(server.pins(-96,38,-94,40,8,['hospital','pharmacy'])['points'][0]['cls'],
                                     'hospital')
            finally:
                map_sets.close_all(self.lib)
                server._pins.cache_clear()
                for path in paths:
                    path.unlink()

    def test_fish_centroid_drift_split_maps_matches_combined_inventory(self):
        rows = [(1,'fish_stocking','Clear Lake',39,-95,'{"FishType":"Trout"}','survey','a1'),
                (2,'fish_stocking','Clear Lake',39,-94.9998,'{"FishType":"Trout"}','survey','a2'),
                (3,'fish_stocking','Clear Lake',39,-95,'{"FishType":"Trout"}','survey','b1')]
        args = ((-96,38,-94,40), (39,-95), ['fish_stocking'])
        combined = self.split_inventory_snapshot([rows], *args)
        self.assertEqual(combined['view']['records'], 3)
        self.assertEqual(combined['view']['points'][0]['count'], 1)
        self.assertEqual(combined['view']['points'][0]['name'], 'Clear Lake')
        self.assertEqual(combined['view']['points'][0]['detail'], {'FishType': 'Trout'})
        self.assertEqual(combined['pins']['sites'], 1)
        self.assertEqual(self.split_inventory_snapshot([rows[:2], rows[2:]], *args), combined)

    def test_seeded_inventory_is_invariant_under_map_splits(self):
        import random
        rng = random.Random(601)
        rows = []
        for i in range(36):
            cell = i % 3
            name = ('Clear Lake', None if i % 2 else '', 'Pond')[cell]
            detail = json.dumps({'FishType': rng.choice(('Trout', 'Bass')),
                                 'WeekOfPlantStart': f'2025-01-{i % 28 + 1:02}'})
            rows.append((i+1, 'fish_stocking', name, 39.02 if cell == 0 else 39.02 + rng.random()*.0003,
                         -94.98 + cell*.71 + rng.random()*.0003, detail, 'survey', f'fish-{i:02}'))
        # Exercise both seam cells in full-world counts, pins and members.
        # Public nearest candidate windows do not wrap the antimeridian in
        # d7d3967 either (R5-ADV-04/R6-ADV-02). Do not assert cross-seam reachability.
        for i, lon in enumerate((179.9998, 179.9999, -179.9998, -179.9999), 37):
            rows.append((i,'fish_stocking','Seam lake',0,lon,
                         '{"FishType":"Trout"}','survey',f'fish-{i:02}'))
        for i in range(8):
            for kind in ('mineral', 'hospital'):
                id_ = len(rows) + 1
                rows.append((id_,kind,f'{kind} {i}',39.01 + i*.002,-94.97 + i*.015,
                             '{}','survey',f'{kind}-{i}'))
        box, centre = (-180,-1,180,40), (39.02,-94.97)
        kinds = ['fish_stocking', 'mineral', 'hospital']
        combined = self.split_inventory_snapshot([rows], box, centre, kinds)
        self.assertEqual(combined['view']['records'], 48)
        self.assertEqual(combined['members']['total'], len(rows))
        assignments = [('alternating-2', [i % 2 for i in range(len(rows))], 2),
                       ('alternating-3', [i % 3 for i in range(len(rows))], 3),
                       ('random-2', [rng.randrange(2) for _ in rows], 2),
                       ('random-3', [rng.randrange(3) for _ in rows], 3)]
        for label, assignment, count in assignments:
            for duplicate in (False, True):
                with self.subTest(split=label, duplicated_border=duplicate):
                    parts = [[r for r,owner in zip(rows,assignment) if owner == n]
                             for n in range(count)]
                    if duplicate:
                        # Exact source+source_id border copies, with colliding
                        # local rowids in otherwise independently partitioned maps.
                        for index in (0, 5, 36, 38, 40, 41):
                            parts[(assignment[index]+1) % count].append(rows[index])
                    actual = self.split_inventory_snapshot(parts, box, centre, kinds)
                    self.assertEqual(actual, combined)

    def test_fish_same_name_separate_maps_match_combined_sites(self):
        rows = [(1,'fish_stocking','Clear Lake',39.01,-94.99,'{"FishType":"Trout"}','survey','a'),
                (2,'fish_stocking','Clear Lake',39.02,-94.98,'{"FishType":"Trout"}','survey','b')]
        args = ((-96,38,-94,40), (39,-95), ['fish_stocking'])
        combined = self.split_inventory_snapshot([rows], *args)
        # R5-ADV-02: upstream groups these distinct same-name lakes in one cell.
        # Keep the case, but require combined-map parity rather than two sites.
        self.assertEqual(combined['view']['records'], 2)
        self.assertEqual(combined['view']['points'][0]['count'], 1)
        self.assertEqual(combined['view']['points'][0]['name'], 'Clear Lake')
        self.assertEqual(combined['pins']['sites'], 1)
        self.assertEqual(self.split_inventory_snapshot([rows[:1],rows[1:]], *args), combined)

    def test_fish_cross_map_cell_and_display_keys_match_combined(self):
        cases = [(39,-95,39,-94.999999,'Lake','b',1,2),  # under one metre
                 (39,-95,39,-94.99998,'Lake','b',1,2),  # same cell/display key
                 (0,179.999999,0,-179.999999,'Lake','b',2,2),  # distinct seam cells
                 (39,-95,39,-95,'Other lake','b',2,2),
                 (0,179.999999,0,-179.999999,'Lake','a',1,1)]  # same source record
        for index, (lat,lon,y,x,name,key,sites,records) in enumerate(cases):
            with self.subTest(case=index):
                rows = [(1,'fish_stocking','Lake',lat,lon,'{"FishType":"Trout"}','survey','a'),
                        (2,'fish_stocking',name,y,x,'{"FishType":"Trout"}','survey',key)]
                args = ((-180,-1 if lat == 0 else 38,180,40), (lat,lon), ['fish_stocking'])
                combined = self.split_inventory_snapshot([rows], *args)
                self.assertEqual(combined['view']['records'], records)
                self.assertEqual(sum(p['count'] for p in combined['view']['points']), sites)
                self.assertEqual(combined['pins']['sites'], sites)
                self.assertEqual(self.split_inventory_snapshot([rows[:1],rows[1:]], *args), combined)

    def test_fish_same_map_name_grouping_keeps_upstream_behavior(self):
        import server
        # d7d3967 groups same-name records within a cell even at distinct coordinates.
        self.resource_fixture('alpha', [(1,'fish_stocking','Clear Lake',39.01,-94.99,
                                        '{"FishType":"Trout"}','survey','a'),
                                       (2,'fish_stocking','Clear Lake',39.02,-94.98,
                                        '{"FishType":"Trout"}','survey','b')])
        with self.server_library():
            view = server.resource_view(-96,38,-94,40,8,['fish_stocking'])
            self.assertEqual(view['records'], 2)
            self.assertEqual(view['points'][0]['count'], 1)
            self.assertEqual(view['points'][0]['name'], 'Clear Lake')
            self.assertEqual(server.pins(-96,38,-94,40,8,['fish_stocking'])['sites'], 1)

    def test_outside_resource_copy_cannot_hide_viewport_candidate(self):
        import server
        self.resource_fixture('alpha', [(1,'mineral','Mine',39,-94.9999,'{}','survey','same')])
        self.resource_fixture('beta', [(1,'mineral','Mine',39,-95.0001,'{}','survey','same')])
        with self.server_library():
            rows = server._resource_rows(-96,38,-95,40,['mineral'])
            self.assertEqual([r[4] for r in rows], [-95.0001])
            self.assertEqual(server.resource_view(-96,38,-95,40,8,['mineral'])['records'], 1)

    def test_resource_sites_preserve_nullable_empty_and_namespaced_ids(self):
        import server
        cases = [('null', [(1,None,'survey')], 1),
                 ('empty', [(1,'','survey'),(2,'','survey')], 2),
                 ('sources', [(1,'same','survey-A'),(2,'same','survey-B')], 2),
                 ('local-vs-source', [(1,None,'survey'),(2,1,'survey')], 2)]
        for label, identities, expected in cases:
            with self.subTest(identity=label):
                path = self.resource_fixture('alpha',
                    [(i,'mineral',str(i),39,-95,'{}',source,key) for i,key,source in identities])
                try:
                    with self.server_library():
                        view = server.resource_view(-96,38,-94,40,8,['mineral'])
                        self.assertEqual(view['points'][0]['count'], expected)
                        self.assertEqual(server.pins(-96,38,-94,40,8,['mineral'])['sites'], expected)
                finally:
                    from engine import map_sets
                    map_sets.close_all(self.lib)
                    path.unlink()

    def test_resource_grouping_distinguishes_local_and_source_ids(self):
        import server
        from unittest import mock
        atlas = self.lib / 'derived/geo/maps/alpha/library-data/geography/resources/atlas.sqlite'
        atlas.parent.mkdir(parents=True)
        with sqlite3.connect(atlas) as db:
            db.executescript('CREATE TABLE resource(id INTEGER PRIMARY KEY,kind,name,lat,lon,detail,source,source_id); '
                             'CREATE VIRTUAL TABLE spatial USING rtree(id,minx,maxx,miny,maxy);')
            for id_, source_id in [(1, None), (2, 1)]:
                db.execute('INSERT INTO resource VALUES (?,?,?,?,?,?,?,?)',
                           (id_, 'mineral', str(id_), 39, -95, '{}', 'survey', source_id))
                db.execute('INSERT INTO spatial VALUES (?,?,?,?,?)', (id_, -95, -95, 39, 39))
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            self.assertEqual(len(server._resource_rows(-96, 38, -94, 40, ['mineral'])), 2)

    def test_viewport_queries_and_merged_rows_are_bounded(self):
        import server
        from engine import map_sets
        from unittest import mock
        for name in ('alpha', 'beta'):
            unit = self.lib / 'derived/geo/maps' / name
            with sqlite3.connect(unit / 'derived/geo/national.sqlite') as db:
                db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)',
                               [(i, 'hospital', f'{name}-{i}', -95 + i*.0001, 39) for i in range(2105)])
            atlas = unit / 'library-data/geography/resources/atlas.sqlite'
            atlas.parent.mkdir(parents=True)
            with sqlite3.connect(atlas) as db:
                db.executescript('CREATE TABLE resource(id INTEGER PRIMARY KEY,kind,name,lat,lon,detail,source,source_id); '
                                 'CREATE VIRTUAL TABLE spatial USING rtree(id,minx,maxx,miny,maxy);')
                db.executemany('INSERT INTO resource VALUES (?,?,?,?,?,?,?,?)',
                               [(i, 'mineral', str(i), 39, -95+i*.0001, '{}', name, str(i)) for i in range(2105)])
                db.executemany('INSERT INTO spatial VALUES (?,?,?,?,?)',
                               [(i, -95+i*.0001, -95+i*.0001, 39, 39) for i in range(2105)])
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            args = (-96, 38, -94, 40)
            self.assertEqual(len(server._service_rows(*args, ['hospital'])), 2000)
            with mock.patch.object(map_sets._ReadOnly, 'rows', autospec=True, side_effect=map_sets._ReadOnly.rows) as query:
                self.assertEqual(len(server._service_rows(*args, ['hospital'])), 2000)
                self.assertEqual(len(server._resource_rows(*args, ['mineral'])), 2000)
            selects = [call.args[1] for call in query.call_args_list if ' WHERE ' in call.args[1]]
            self.assertGreaterEqual(len(selects), 2)
            for sql in selects:
                self.assertIn('LIMIT ?', sql)
            self.assertTrue(server.members(*args, ['hospital', 'mineral'], 39, -95)['capped'])
            self.assertEqual(server.pins(*args, 8, ['hospital', 'mineral'])['sites'], 8420)
            self.assertFalse(server.pins(*args, 8, ['hospital', 'mineral'])['truncated'])
            self.assertEqual(server.resource_view(*args, 8, ['mineral'])['records'], 4210)
            self.assertFalse(server.resource_view(*args, 8, ['mineral'])['truncated'])

    def test_combined_distant_bounds_do_not_frame_most_of_the_world(self):
        import server
        from unittest import mock
        for name, lon in [('alpha', -104), ('beta', 100)]:
            with sqlite3.connect(self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite') as db:
                db.execute('CREATE TABLE poi(cls,name,lon,lat)')
                db.execute('INSERT INTO poi VALUES (?,?,?,?)', ('hospital', name, lon, 13))
        with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
            self.assertIsNone(server.map_contents()['bounds'])
            self.assertTrue(server.map_contents()['detail'])
            self.registry({'alpha': {}})
            self.assertEqual(server.map_contents()['bounds'], [-104, 13, -104, 13])

    def test_raster_boxes_are_cached_and_file_changes_invalidate(self):
        from engine import map_sets
        from unittest import mock
        self.database('alpha')
        self.database('beta')
        for name in ('alpha', 'beta'):
            with sqlite3.connect(self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite') as db:
                db.execute('INSERT INTO tile VALUES (0,0,0,?)', (name.encode(),))
        map_sets.installed_geo_dirs(self.lib)
        reads = []
        read_text = Path.read_text
        def read(path, *args, **kwargs):
            if path.name == 'map-set.json':
                reads.append(path)
            return read_text(path, *args, **kwargs)
        with mock.patch.object(Path, 'read_text', autospec=True, side_effect=read):
            self.assertEqual(map_sets.first_tile(self.lib, 'national.sqlite', 0, 0, 0), b'alpha')
            count = len(reads)
            self.assertGreater(count, 0)
            for _ in range(3):
                self.assertEqual(map_sets.first_tile(self.lib, 'national.sqlite', 0, 0, 0), b'alpha')
            self.assertEqual(len(reads), count, 'map-set.json reread for each raster tile')
            path = self.lib / 'derived/geo/maps/beta/map-set.json'
            path.write_text('{"name":"beta","box":[-1,-1,1,1]}', encoding='utf-8')
            self.assertEqual(map_sets.first_tile(self.lib, 'national.sqlite', 0, 0, 0), b'beta')
            self.assertEqual(len(reads), count + 1)

    def test_corrupt_registry_degrades_repeatedly_without_stale_units(self):
        import server
        from engine import map_sets
        from unittest import mock
        path = self.database('alpha')
        old = map_sets.connection(self.lib, path)
        for raw in ('{broken', '{"maps": {"../bad": {}}}'):
            (self.lib / install.REGISTRY).write_text(raw, encoding='utf-8')
            with mock.patch.object(server.lastbook_paths, 'DATA', self.lib):
                for _ in range(2):
                    self.assertEqual([s.unit for s in map_sets.installed_geo_dirs(self.lib)], [self.lib])
                    self.assertEqual(server.maps_public(), [])
                    self.assertIsInstance(server.map_info(), dict)
            self.assertEqual((self.lib / install.REGISTRY).read_text(encoding='utf-8'), raw)
        with self.assertRaises(sqlite3.ProgrammingError):
            old.execute('SELECT 1')
        self.registry({'alpha': {}, 'beta': {}})
        self.assertIn('alpha', [s.name for s in map_sets.installed_geo_dirs(self.lib)])

    def test_map_ui_describes_union_without_active_map_radios(self):
        text = (Path(__file__).resolve().parents[2] / 'web/map.js').read_text(encoding='utf-8')
        self.assertIn('Detailed maps:', text)
        self.assertNotIn('name="mapact"', text)
        self.assertIn('All installed maps are drawn together.', text)

    def dense_fixture(self, name='alpha', count=2105, same_name=False):
        unit = self.lib / 'derived/geo/maps' / name
        with sqlite3.connect(unit / 'derived/geo/national.sqlite') as db:
            db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
            db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)',
                           [(i, 'hospital', 'Clinic' if same_name else f'{name}-{i}',
                             -95 + i*.000001 if i < count else -94.98, 39) for i in range(1, count+1)])
        atlas = unit / 'library-data/geography/resources/atlas.sqlite'
        atlas.parent.mkdir(parents=True)
        with sqlite3.connect(atlas) as db:
            db.executescript('CREATE TABLE resource(id INTEGER PRIMARY KEY,kind,name,lat,lon,detail,source,source_id); '
                             'CREATE VIRTUAL TABLE spatial USING rtree(id,minx,maxx,miny,maxy);')
            for i in range(1, count+1):
                x = -95 + i*.000001 if i < count else -94.98
                db.execute('INSERT INTO resource VALUES (?,?,?,?,?,?,?,?)',
                           (i, 'mineral', str(i), 39, x, '{}', name, str(i)))
                db.execute('INSERT INTO spatial VALUES (?,?,?,?,?)', (i, x,x,39,39))

    def server_library(self):
        import server
        from contextlib import ExitStack
        from unittest import mock
        stack = ExitStack()
        stack.enter_context(mock.patch.object(server, 'HERE', self.lib))
        stack.enter_context(mock.patch.object(server.lastbook_paths, 'DATA', self.lib))
        return stack

    def test_nearest_ranks_before_limit_in_each_map(self):
        import server
        self.dense_fixture()
        self.dense_fixture('beta')
        with self.server_library():
            self.assertEqual(server.near(39, -94.98, ['hospital'], 1)[0]['km'], 0)
            self.assertEqual(server.resource_near(39, -94.98, 'mineral', 1)[0]['km'], 0)

    def test_nearest_cross_map_names_do_not_spend_result_slots(self):
        import server
        from contextlib import closing
        for name, rows in [('alpha', [(1,'hospital','Clinic',0,0),
                                      (2,'hospital','Other clinic',.01,0)]),
                           ('beta', [(1,'hospital','Clinic',.0001,0)])]:
            path = self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)', rows)
                db.commit()
        with self.server_library():
            self.assertEqual([p['name'] for p in server.near(0,0,['hospital'],2)],
                             ['Clinic','Other clinic'])

    def test_nearest_overlap_checks_do_not_query_per_candidate(self):
        import server
        from engine import map_sets
        from contextlib import closing
        from unittest import mock
        for name in ('alpha','beta'):
            path = self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)',
                               [(i,'hospital',str(i),i*.001,0) for i in range(1,21)])
                db.commit()
        with self.server_library(), mock.patch.object(map_sets._ReadOnly, 'rows', autospec=True,
                side_effect=map_sets._ReadOnly.rows) as queries:
            self.assertEqual(len(server.near(0,0,['hospital'],8)), 8)
            self.assertLessEqual(len(queries.call_args_list), 4,
                                 'nearest overlap ran a nested SQL query for each candidate')

    def test_nearest_named_deduplication_does_not_hide_next_location(self):
        import server
        path = self.lib / 'derived/geo/maps/alpha/derived/geo/national.sqlite'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
            db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)',
                           [(i,'hospital','Clinic',-95+i*.000001,39) for i in range(1,201)] +
                           [(201,'hospital','Other clinic',-94.99,39)])
        with self.server_library():
            self.assertEqual([p['name'] for p in server.near(39,-95,['hospital'],2)], ['Clinic','Other clinic'])

    def test_resource_view_reads_only_atlases_for_every_kind(self):
        import server
        root = self.shared_atlas_fixture([
            (1, 'lake', 'Root lake', 39, -95, '{}', 'survey', 'root')])
        self.resource_fixture('alpha', [
            (1, 'pond', 'Unit pond', 39, -94.99, '{}', 'survey', 'unit')])
        # beta aliases the root, so the same resolved atlas must be read once.
        alias = self.lib / 'derived/geo/maps/beta/library-data/geography/resources/atlas.sqlite'
        alias.parent.mkdir(parents=True)
        alias.symlink_to(root)
        self.resource_fixture('alpha', [
            (1, 'lake', 'Derived lake', 39, -94.98, '{}', 'water', 'derived')], water=True)
        with self.server_library():
            for kinds in (['lake', 'pond'], sorted(server.RESOURCE_KINDS)):
                view = server.resource_view(-96, 38, -94, 40, 10, kinds)
                self.assertEqual(view['records'], 2)
                self.assertEqual({p['name'] for p in view['points']}, {'Root lake', 'Unit pond'})
            # These routes intentionally keep their existing derived coverage.
            self.assertEqual(server.near(39, -95, ['lake'], 8)[0]['name'], 'Derived lake')
            self.assertEqual(server.pins(-96, 38, -94, 40, 10, ['lake'])['sites'], 1)
            self.assertEqual(server.members(-96, 38, -94, 40, ['lake'], 39, -95)['total'], 1)
            self.assertEqual(server.water_places('Derived')[0]['name'], 'Derived lake')

    def test_resource_view_without_an_atlas_matches_upstream(self):
        import server
        self.resource_fixture('alpha', [
            (1, 'lake', 'Derived lake', 39, -95, '{}', 'water', 'derived')], water=True)
        with self.server_library():
            self.assertEqual(server.resource_view(-96, 38, -94, 40, 10, ['lake']),
                             {'points': [], 'records': 0})

    def test_resource_view_keeps_upstream_crop_grid(self):
        import server
        unit = self.lib / 'derived/geo/maps/alpha'
        atlas = unit / 'library-data/geography/resources/atlas.sqlite'
        atlas.parent.mkdir(parents=True)
        with sqlite3.connect(atlas) as db:
            db.executescript('CREATE TABLE resource(id INTEGER PRIMARY KEY,kind,name,lat,lon,detail,source,source_id); '
                             'CREATE VIRTUAL TABLE spatial USING rtree(id,minx,maxx,miny,maxy);')
            for i, x in enumerate((0.1,0.8),1):
                db.execute('INSERT INTO resource VALUES (?,?,?,?,?,?,?,?)',
                           (i,'orchard',str(i),0,x,'{}','crop',str(i)))
                db.execute('INSERT INTO spatial VALUES (?,?,?,?,?)',(i,x,x,0,0))
        with self.server_library():
            self.assertEqual(len(server.resource_view(-1,-1,2,1,8,['orchard'])['points']), 2)

    def test_clusters_aggregate_all_records_before_limit(self):
        import server
        self.dense_fixture(count=6001)
        self.dense_fixture('beta', count=3001)
        with self.server_library():
            for kinds, count in [(['hospital'], 9002), (['mineral'], 9002), (['hospital','mineral'], 18004)]:
                r = server.pins(-96,38,-94,40,8,kinds)
                self.assertEqual(r['sites'], count)
                self.assertFalse(r['truncated'])
            r = server.resource_view(-96,38,-94,40,8,['mineral'])
            self.assertEqual(r['records'], 9002)
            self.assertFalse(r['truncated'])

    def test_members_preserves_source_cap_after_named_deduplication(self):
        import server
        self.dense_fixture(same_name=True)
        with self.server_library():
            r = server.members(-96,38,-94,40,['hospital'],39,-95)
            self.assertLess(r['total'], 2000)
            self.assertTrue(r['capped'])

    def test_same_map_submetre_unnamed_pois_remain_distinct(self):
        import server
        path = self.lib / 'derived/geo/maps/alpha/derived/geo/national.sqlite'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
            db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)',
                           [(1,'drinking_water','',10.000001,40), (2,'drinking_water','',10.000004,40)])
        with self.server_library():
            self.assertEqual(len(server._service_rows(9,39,11,41,['drinking_water'])), 2)
            self.assertEqual(server.pins(9,39,11,41,14,['drinking_water'])['sites'], 2)

    def test_cross_map_deduplication_cannot_consume_two_rows_from_one_set(self):
        import server
        for name, xs in [('alpha',[10.000001]), ('beta',[10.000001,10.000004]), ('gamma',[10.000001,10.000004])]:
            unit = self.lib / 'derived/geo/maps' / name
            (unit / 'derived/geo').mkdir(parents=True,exist_ok=True)
            (unit / 'map-set.json').write_text(json.dumps({'name':name}),encoding='utf-8')
            with sqlite3.connect(unit / 'derived/geo/national.sqlite') as db:
                db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)',
                               [(i,'drinking_water','',x,40) for i,x in enumerate(xs,1)])
        self.registry({'alpha':{},'beta':{},'gamma':{}})
        with self.server_library():
            self.assertEqual(len(server._service_rows(9,39,11,41,['drinking_water'])), 2)
            self.assertEqual(server.pins(9,39,11,41,14,['drinking_water'])['sites'], 2)

    def test_distinct_seam_content_is_not_a_duplicate(self):
        import server
        from contextlib import closing
        for name,x in [('alpha',179.999999),('beta',-179.999999)]:
            path = self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite'
            with closing(sqlite3.connect(path)) as db:
                db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                db.execute('INSERT INTO poi VALUES (1,?,?,?,0)', ('drinking_water','',x))
                db.commit()
        self.assertLess(server.haversine(0,179.999999,0,-179.999999)[0]*1000, 1)
        with self.server_library():
            # X8 had no stable source identity, and these coordinates are not
            # equal at 1e-7 degrees. Proximity across the seam is not identity.
            self.assertEqual(len(server._service_rows(-180,-1,180,1,['drinking_water'])), 2)
            self.assertEqual(server.pins(-180,-1,180,1,8,['drinking_water'])['sites'], 2)

    def test_cross_map_metric_deduplication_crosses_rounding_boundary(self):
        import server
        for name, x in [('alpha', -95.40000499), ('beta', -95.40000501)]:
            with sqlite3.connect(self.lib / 'derived/geo/maps' / name / 'derived/geo/national.sqlite') as db:
                db.execute('CREATE TABLE poi(id INTEGER PRIMARY KEY,cls,name,lon,lat)')
                db.executemany('INSERT INTO poi VALUES (?,?,?,?,?)',
                               [(1,'hospital','shared',x,39), (2,'hospital','separate',x + (0 if name=='alpha' else .00004),39)])
        with self.server_library():
            self.assertEqual(len(server._service_rows(-96,38,-94,40,['hospital'])), 3)
            self.assertEqual(server.pins(-96,38,-94,40,8,['hospital'])['sites'], 3)

    def test_unrelated_read_completes_during_active_query(self):
        from engine import map_sets
        from concurrent.futures import ThreadPoolExecutor
        import threading
        path = self.database('alpha', 'terrain.sqlite')
        started, release = threading.Event(), threading.Event()
        def pause():
            started.set()
            self.assertTrue(release.wait(5))
            return 1
        def slow():
            db = map_sets.connection(self.lib, path)
            db.create_function('pause', 0, pause)
            return db.execute('SELECT pause()').fetchone()
        pending = self.worker(slow)
        self.assertTrue(started.wait(5))
        tile = self.worker(map_sets.first_tile, self.lib, 'terrain.sqlite',12,1,2)
        try:
            self.assertEqual(tile.result(timeout=1), b'alpha')
        finally:
            release.set()
        self.assertEqual(pending.result(timeout=5), (1,))

    def test_removing_beta_keeps_acquired_alpha_handle_usable(self):
        from engine import map_sets
        from concurrent.futures import ThreadPoolExecutor
        import threading
        path = self.database('alpha')
        self.database('beta')
        acquired, resume = threading.Event(), threading.Event()
        def query():
            db = map_sets.connection(self.lib, path)
            acquired.set()
            self.assertTrue(resume.wait(5))
            return db.execute('SELECT value FROM item WHERE id=2').fetchone()
        pending = self.worker(query)
        self.assertTrue(acquired.wait(5))
        try:
            self.worker(install.remove_map, self.lib, 'beta').result(timeout=5)
        finally:
            resume.set()
        self.assertEqual(pending.result(timeout=5), ('alpha',))


class MemberPerformanceTest(unittest.TestCase):
    def service_representatives(self, rows):
        import server
        from contextlib import closing
        class Connection(sqlite3.Connection):
            pass  # production connections also retain the map_math capability
        with closing(sqlite3.connect(':memory:', factory=Connection)) as db:
            db.execute('CREATE TABLE poi(cls,name,lon,lat)')
            db.executemany('INSERT INTO poi VALUES (?,?,?,?)', rows)
            return server._member_services([(db, 'FROM poi', ())], (0, 0), limit=len(rows))

    @staticmethod
    def linear_member_services(queries, centre, limit=2000, single_source=False):
        """Pre-bucket ordered greedy reference, including round(NULL km)."""
        import heapq
        import server
        raw = []
        for db, where, args in queries:
            km = server._distance_sql(db, 'lat,lon', centre)
            raw.extend(db.execute('SELECT cls,name,lon,lat,' + km + ' ' + where, args))
        raw.sort(key=lambda r: ((r[1] or '').lower(), r[1] is not None,
                               r[1] or '', r[0], r[3], r[2]))
        group, positions, kept = None, [], []
        for cls, name, x, y, km in raw:
            key = (name or '').lower()
            if key != group:
                group, positions = key, []
            if name:
                if any(abs(y-oy)<.0007 and abs(x-ox)<.0009 for oy, ox in positions):
                    continue
                positions.append((y, x))
            kept.append((cls, name, x, y, round(km, 3), ''))
        rows = heapq.nsmallest(limit+1, kept, key=lambda r: (
            r[4], server._content_order((r[1], r[0], r[3], r[2], None, None, None))))
        out = server._MapRows(rows[:limit])
        out.capped = len(raw)>limit or len(rows)>limit
        return out

    def test_nonfinite_members_preserve_linear_exception_and_http_body(self):
        import server
        from contextlib import closing
        from unittest import mock
        class Capture(server.Handler):
            def __init__(self, path):
                self.path, self.response = path, None
            def host_ok(self): return True
            def lan_ok(self): return True
            def path_ok(self, path): return True
            def send_json(self, data, status=200, **kwargs):
                self.response = status, data
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp)
            geo = lib / 'derived/geo'
            geo.mkdir(parents=True)
            (lib / 'map-set.json').write_text('{"name":"KS","files":{}}', encoding='utf-8')
            for axis in (2, 3):
                for value in (float('inf'), -float('inf'), float('nan')):
                    with self.subTest(axis=axis, value=value):
                        with closing(sqlite3.connect(geo / 'national.sqlite')) as db:
                            db.executescript('DROP TABLE IF EXISTS poi; CREATE TABLE poi('
                                             'id INTEGER PRIMARY KEY,cls TEXT,name TEXT,lon REAL,lat REAL);')
                            row = ['hospital', 'Clinic', -94.75, 39.25]
                            row[axis] = value
                            db.executemany('INSERT INTO poi(cls,name,lon,lat) VALUES(?,?,?,?)',
                                           [('hospital', 'Clinic', -94.75, 39.25), row])
                            db.commit()
                        path = ('/api/map/members?west=-inf&south=-inf&east=inf&north=inf'
                                '&kinds=hospital&lat=39.25&lon=-94.75')
                        with mock.patch.object(server.lastbook_paths, 'DATA', lib):
                            with mock.patch.object(server, '_member_services', self.linear_member_services):
                                reference = Capture(path)
                                reference.do_GET()
                            actual = Capture(path)
                            actual.do_GET()
                            self.assertEqual(actual.response, reference.response)
                            if value == value:
                                self.assertEqual(reference.response, (
                                    500, {'error': 'Server error (TypeError).'}))
                                queries = list(server._service_queries(
                                    -float('inf'), -float('inf'), float('inf'), float('inf'), ['hospital']))
                                with self.assertRaises(TypeError):
                                    self.linear_member_services(queries, (39.25, -94.75))
                                with self.assertRaises(TypeError):
                                    server._member_services(queries, (39.25, -94.75))
                            else:  # sqlite binds NaN as NULL, excluded by BETWEEN
                                self.assertEqual(reference.response[0], 200)
                        server.map_sets.close_all(lib)

    def test_member_representatives_match_linear_scan(self):
        import math
        import random
        import server
        from contextlib import closing
        rng = random.Random(101027613)
        cases = []
        # Strict boundaries, including the adjacent representable floats, on
        # both axes and either side of zero. Anonymous rows never collapse.
        for threshold, axis in ((.0007, 3), (.0009, 2)):
            for sign in (-1, 1):
                for distance in (math.nextafter(threshold, 0), threshold,
                                 math.nextafter(threshold, math.inf)):
                    first = ['hospital', 'Clinic', 0., 0.]
                    second = first.copy()
                    second[axis] = sign * distance
                    cases.append([tuple(first), tuple(second)])
        for _ in range(16):
            rows = []
            for i in range(450):
                name = rng.choice(('Clinic', 'CLINIC', 'clinic', 'Other', '', None))
                y, x = rng.choice(((-39., -95.), (0., 0.), (39., 95.)))
                rows.append((rng.choice(('hospital', 'pharmacy')), name,
                             x + rng.randrange(-30, 31)*.0003,
                             y + rng.randrange(-30, 31)*.0002))
            rng.shuffle(rows)
            cases.append(rows)
        # Greedy chains are not transitive. A skipped point must not suppress
        # a later point, even across class or case-variant name boundaries.
        cases.append([('hospital', 'Clinic', 0., i*.0004) for i in range(12)] +
                     [('pharmacy', 'clinic', .0001, i*.0004) for i in range(12)] +
                     [('hospital', name, 0., 0.) for name in ('', '', None, None)])
        # Values around bucket edges, not just around the distance threshold.
        # Include tiny negative coordinates where rounded division can put a
        # true neighbour two buckets away from floor(value / threshold).
        for threshold, axis in ((.0007, 3), (.0009, 2)):
            for k in (-100000, -100, -2, -1, 0, 1, 2, 100, 100000):
                edge = k * threshold
                for value in (math.nextafter(edge, -math.inf), edge,
                              math.nextafter(edge, math.inf)):
                    rows = []
                    for offset in (0., threshold, -threshold,
                                   math.nextafter(threshold, 0),
                                   math.nextafter(-threshold, 0)):
                        row = ['hospital', 'Clinic', 0., 0.]
                        row[axis] = value + offset
                        rows.append(tuple(row))
                    cases.append(rows)
            a = ['hospital', 'Clinic', 0., 0.]
            b = a.copy()
            a[axis] = -math.ulp(threshold)/4
            b[axis] = math.nextafter(threshold, 0)
            cases.append([tuple(a), tuple(b)])
        for index, rows in enumerate(cases):
            with self.subTest(case=index), closing(sqlite3.connect(':memory:')) as db:
                db.execute('CREATE TABLE poi(cls,name,lon,lat)')
                db.executemany('INSERT INTO poi VALUES (?,?,?,?)', rows)
                db.create_function('service_name', 1, lambda n: (n or '').lower())
                group, positions, expected = None, [], []
                for cls, name, x, y in db.execute(
                        'SELECT * FROM poi ORDER BY service_name(name),name,cls,lat,lon'):
                    key = (name or '').lower()
                    if key != group:
                        group, positions = key, []
                    if name:
                        if any(abs(y-oy)<.0007 and abs(x-ox)<.0009 for oy,ox in positions):
                            continue
                        positions.append((y, x))
                    km = round(server.haversine(0, 0, y, x)[0], 3)
                    expected.append((cls, name, x, y, km, ''))
                expected.sort(key=lambda r: (r[4], server._content_order(
                    (r[1], r[0], r[3], r[2], None, None, None))))
                actual = self.service_representatives(rows)
                self.assertEqual(actual, expected)

    def test_exact_duplicate_members_match_linear_reference(self):
        import math
        import random
        import server
        from unittest import mock
        rng = random.Random(11120301)
        cases = []
        for axis, threshold in ((2, .0009), (3, .0007)):
            rows = []
            for value in (-threshold, math.nextafter(-threshold, 0), -0., 0.,
                          math.nextafter(threshold, 0), threshold,
                          math.nextafter(threshold, math.inf), 2*threshold):
                row = ['hospital', 'Clinic', 0., 0.]
                row[axis] = value
                rows.extend([tuple(row)] * 13)
            cases.append(rows + [('pharmacy', 'clinic', 0., 0.)] * 10 +
                         [('hospital', '', 0., 0.)] * 10)
        for _ in range(20):
            rows = []
            for i in range(150):
                if rows and rng.random() < .7:
                    rows.append(rng.choice(rows))
                else:
                    rows.append((rng.choice(('hospital', 'pharmacy')),
                                 rng.choice(('Clinic', 'clinic', 'CLINIC', 'Other', '', None)),
                                 rng.randrange(-10, 11)*.0003, rng.randrange(-10, 11)*.0002))
            rng.shuffle(rows)
            cases.append(rows)
        for i, rows in enumerate(cases):
            with self.subTest(case=i):
                actual = self.service_representatives(rows)
                with mock.patch.object(server, '_member_services', self.linear_member_services):
                    expected = self.service_representatives(rows)
                self.assertEqual(actual, expected)
                self.assertEqual(actual.capped, expected.capped)

    def test_exact_duplicate_members_bound_bucket_computations(self):
        import sys
        calls = 0
        def profile(frame, event, arg):
            nonlocal calls
            if event == 'c_call' and getattr(arg, '__name__', '') == 'as_integer_ratio':
                calls += 1
        distinct = [('hospital', 'Clinic', -95., 39+i*.001) for i in range(40)]
        rows = distinct * 100
        previous = sys.getprofile()
        try:
            sys.setprofile(profile)
            actual = self.service_representatives(rows)
        finally:
            sys.setprofile(previous)
        self.assertEqual(len(actual), len(distinct))
        self.assertLessEqual(calls, 2 + 2*len(distinct),
                             'exact kept repeats recomputed spatial buckets')

    def test_water_fts_traverses_each_used_word_set_once(self):
        import re
        import server
        from contextlib import closing
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            geo = Path(tmp)
            with closing(sqlite3.connect(geo / 'water.sqlite')) as db:
                db.executescript(
                    'CREATE TABLE resource(id INTEGER PRIMARY KEY,kind,name,lat,lon,detail);'
                    'CREATE VIRTUAL TABLE water_fts USING fts5(name,detail);')
                names = ('Alpha Beta', 'Alpha', 'Beta', 'Gamma')
                for id_, name in enumerate(names, 1):
                    db.execute('INSERT INTO resource VALUES (?,\'lake\',?,0,0,\'{}\')', (id_, name))
                    db.execute('INSERT INTO water_fts(rowid,name,detail) VALUES (?,?,\'{}\')', (id_, name))
                statements = []
                db.set_trace_callback(statements.append)
                with mock.patch.object(server.map_sets, 'connection', return_value=db):
                    for query, traversals, expected in (
                            ('Alpha Beta', 1, {'Alpha Beta'}),  # full match breaks early
                            ('Alpha Delta', 3, {'Alpha', 'Alpha Beta'}),  # partial fallback
                            ('Missing Absent', 3, set()),
                            ('Gamma', 1, {'Gamma'})):
                        with self.subTest(query=query):
                            statements.clear()
                            result = server._water_places(geo, query)
                            self.assertEqual({r['name'] for score, r in result}, expected)
                            count = sum(len(re.findall(r'\bwater_fts MATCH\b', sql))
                                        for sql in statements)
                            self.assertEqual(count, traversals,
                                             'FTS existence probe repeated the MATCH traversal')
                # The original existence probe propagated released-handle
                # errors. Materializing rowids must preserve that contract.
                from types import SimpleNamespace
                removed = SimpleNamespace(execute=mock.Mock(
                    side_effect=server.map_sets.MapRemoved('removed')))
                with mock.patch.object(server.map_sets, 'connection', return_value=removed):
                    with self.assertRaises(server.map_sets.MapRemoved):
                        server._water_places(geo, 'Gamma')

    def test_water_fts_streams_rowids_without_eager_execute(self):
        import server
        from contextlib import closing
        from unittest import mock
        class StreamingConnection:
            def __init__(self, db):
                self.db = db
            def execute(self, sql, args=()):
                self_test.assertNotIn('water_fts MATCH', sql,
                                     'FTS rowids materialized by cached execute')
                return self.db.execute(sql, args)
            def rows(self, sql, args=()):
                with closing(self.db.execute(sql, args)) as cursor:
                    yield from cursor
        self_test = self
        with tempfile.TemporaryDirectory() as tmp:
            geo = Path(tmp)
            with closing(sqlite3.connect(geo / 'water.sqlite')) as db:
                db.executescript('CREATE TABLE resource(id INTEGER PRIMARY KEY,kind,name,lat,lon,detail);'
                                 'CREATE VIRTUAL TABLE water_fts USING fts5(name,detail);')
                # Dropped-word matches and exact signed 64-bit rowids must
                # survive JSON transport without float conversion.
                for id_, name in ((-9223372036854775808, 'Alpha'),
                                  (9007199254740993, 'Beta'), (9223372036854775807, 'Alpha Beta')):
                    db.execute('INSERT INTO resource VALUES (?,\'lake\',?,0,0,\'{}\')', (id_, name))
                    db.execute('INSERT INTO water_fts(rowid,name,detail) VALUES (?,?,\'{}\')', (id_, name))
                with mock.patch.object(server.map_sets, 'connection', return_value=StreamingConnection(db)):
                    for query, expected in (
                            ('Alpha Beta Missing', {'Alpha Beta'}),
                            ('Alpha Missing', {'Alpha', 'Alpha Beta'}),
                            ('Beta Missing', {'Beta', 'Alpha Beta'})):
                        with self.subTest(query=query):
                            result = server._water_places(geo, query)
                            self.assertEqual({row['name'] for score, row in result}, expected)

    def test_spread_members_use_subquadratic_proximity_work(self):
        import server
        from unittest import mock
        rows = [('hospital', 'Clinic', -95., 39+i*.001) for i in range(10000)]
        comparisons = 0
        def counted_abs(value):
            nonlocal comparisons
            comparisons += 1
            return abs(value)
        with mock.patch.object(server, 'abs', counted_abs, create=True):
            result = self.service_representatives(rows)
        self.assertEqual(len(result), 10000)
        self.assertLess(comparisons, 100000,
                        'same-name spread scanned all previously kept positions')


if __name__ == '__main__':
    unittest.main()
