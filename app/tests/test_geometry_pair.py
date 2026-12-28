"""Offline checks for #627. Uses real Setup staging and map replacement."""
import json
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

from engine import map_sets
from engine.setup import api, download, geometry_pair as geo, install
from app.tests import geo_fixture as fixture


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def edit(path, offset, fmt, value):
    with path.open('r+b') as f:
        f.seek(offset)
        f.write(struct.pack(fmt, value))


def rewrite(unit, change):
    data = (unit / fixture.BLOCKS).read_bytes()
    _, _, count, offset, _, _ = struct.unpack_from('<4sIIQIQ', data)
    directory = data[offset:offset+count*12]
    blocks = [data[start:start+n] for start, n in struct.iter_unpack('<QI', directory)]
    blocks[0] = change(blocks[0])
    fixture.pack_blocks(unit, blocks, data[offset+count*12:])


def large_record(block, point_count):
    """Keep offsets valid. Replace only the last geometry with a long repeated point."""
    raw = bytearray(zlib.decompress(block, -15))
    pos = 127 * 20
    start, = struct.unpack_from('<I', raw, pos + 12)
    geometry = fixture.encode(1, point_count) + bytes(2 * point_count)
    struct.pack_into('<I', raw, pos + 16, len(geometry))
    return zlib.compress(raw[:start] + geometry, wbits=-15)


def repack(packed, offset, fmt, value):
    raw = bytearray(zlib.decompress(packed, wbits=-15))
    struct.pack_into(fmt, raw, offset, value)
    return zlib.compress(raw, wbits=-15)


class GeometryPair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.good = fixture.build(self.root / 'good')
        self.other = fixture.build(self.root / 'other', variant=1)
        self.lib = self.root / 'library'
        self.settings = self.root / 'settings'
        (self.lib / install.CATALOG).parent.mkdir(parents=True)
        (self.lib / install.CATALOG).write_text('[]', encoding='utf-8')
        self.addCleanup(map_sets.close_all, self.lib)
        for name in ('RI', 'DE'):
            install.add_map(self.lib, name, fixture.build(self.root / name, name, paired=False))
        self.before = snapshot(self.lib)
        self.assertIn(install.REGISTRY.as_posix(), self.before)
        self.assertEqual(install.map_dirs(self.lib), {'RI', 'DE'})

    def reject(self, unit, reason):
        with (patch.object(install, 'swap_map') as swap, patch.object(install, '_save_registry') as save,
              patch.object(map_sets, 'releasing') as release):
            with self.assertRaisesRegex(install.Refused, reason) as refusal:
                install.add_map(self.lib, 'RI', unit)
            self.assertEqual(refusal.exception.code, 'unpack')
            swap.assert_not_called()
            save.assert_not_called()
            release.assert_not_called()
        self.assertEqual(snapshot(self.lib), self.before)

    def test_equal_counts_unequal_pairs(self):
        for unit in (self.good, self.other):
            doc = install.check_map(unit)
            geo.verify(unit, doc)
            self.assertEqual(struct.unpack_from('<Q', (unit / geo.BLOCKS).read_bytes(), 24)[0], 768)
        for rel, error in ((geo.INDEX, 'index checksum mismatch'), (geo.BLOCKS, 'blocks checksum mismatch')):
            with self.subTest(member=rel):
                mixed = shutil.copytree(self.good, self.root / Path(rel).suffix)
                shutil.copyfile(self.other / rel, mixed / rel)
                # Cross one member, updating its declared size but keeping the original hashes.
                doc = install.map_set(mixed)
                doc['files'][rel] = (mixed / rel).stat().st_size
                (mixed / 'map-set.json').write_text(json.dumps(doc), encoding='utf-8')
                self.reject(mixed, error)

    def test_rehashed_structural_damage(self):
        cases = [
            ('short_stream', lambda p: rewrite(p, lambda b: b[:-1]), 'Invalid compressed'),
            ('trailing', lambda p: rewrite(p, lambda b: b+b'x'), 'Invalid compressed'),
            ('record_pointer', lambda p: rewrite(p, lambda b: repack(b, 8, '<I', 0)), 'record pointers'),
            ('geometry_pointer', lambda p: rewrite(p, lambda b: repack(b, 32, '<I', 0)), 'record pointers'),
            ('style_id', lambda p: rewrite(p, lambda b: repack(b, 4, '<H', 65535)), 'leaf does not match'),
            ('identifier', lambda p: rewrite(p, lambda b: repack(b, 0, '<I', 9999)), 'leaf does not match'),
            ('count', lambda p: edit(p / geo.BLOCKS, 24, '<Q', 767), 'feature count'),
            ('directory', lambda p: edit(p / geo.BLOCKS, 12, '<Q', 33), 'directory'),
            ('capacity', lambda p: edit(p / geo.BLOCKS, 4, '<I', 0), 'block header'),
            ('wrong_version', lambda p: edit(p / geo.INDEX, 4, '<H', 2), 'index version'),
            ('root', lambda p: edit(p / geo.INDEX, 16+18, '<I', 1), 'index root'),
            ('child', lambda p: edit(p / geo.INDEX, 40+22*768+18, '<I', 769), 'child range'),
            ('root_nan', lambda p: edit(p / geo.INDEX, 16, '<f', float('nan')), 'index bounds'),
            ('node_infinite', lambda p: edit(p / geo.INDEX, 40+22*768+12, '<f', float('inf')), 'index bounds'),
            ('leaf_reversed', lambda p: edit(p / geo.INDEX, 40, '<f', 0), 'index bounds'),
            ('leaf_zoom', lambda p: edit(p / geo.INDEX, 40+16, '<B', 21), 'index bounds'),
        ]
        for label, change, reason in cases:
            with self.subTest(case=label):
                unit = shutil.copytree(self.good, self.root / label)
                change(unit)
                fixture.manifest(unit)
                self.reject(unit, reason)

    def test_sibling_ranges_cover_each_child_once_in_any_order(self):
        # The builder sorts parents after assigning ranges. Swap the first two intact nodes.
        path = self.good / geo.INDEX
        data = path.read_bytes()
        start = 40 + 22 * fixture.ROWS
        path.write_bytes(data[:start] + data[start+24:start+48] + data[start:start+24] + data[start+48:])
        geo.verify(self.good, fixture.manifest(self.good))
        # [31,63) and [0,32) still sum to 64 but duplicate leaf 31 and lose leaf 63.
        edit(path, start + 18, '<I', 31)
        fixture.manifest(self.good)
        self.reject(self.good, 'child ranges')

    def test_inflated_limit_and_original_demo_limit(self):
        self.assertEqual(geo.MAX_BLOCK, 4 * 1024**2)
        # The original 70,000-point example only exceeds its demo's lowered 64 KiB limit.
        rewrite(self.good, lambda block: large_record(block, 70000))
        fixture.manifest(self.good)
        with patch.object(geo, 'MAX_BLOCK', 64 * 1024):
            self.reject(self.good, 'Oversized inflated')
        geo.verify(self.good, install.check_map(self.good))
        # This second block exceeds the actual 4 MiB limit even with the default unchanged.
        rewrite(self.other, lambda block: large_record(block, 2 * 1024**2))
        fixture.manifest(self.other)
        self.reject(self.other, 'Oversized inflated')

    def test_pair_is_explicit_and_needs_the_current_reader(self):
        for label, reason in [('orphan', 'Unsupported geometry'), ('layout', 'Unsupported geometry'),
                              ('partial', 'incomplete'), ('missing', 'requires national.sqlite'),
                              ('bad_sqlite', 'Unreadable national.sqlite')]:
            with self.subTest(case=label):
                unit = shutil.copytree(self.good, self.root / label)
                doc = install.map_set(unit)
                if label == 'orphan':
                    doc.pop('geometry')
                    for rel in geo.FILES:
                        doc['files'].pop(rel)
                elif label == 'layout':
                    doc['geometry']['layout'] = 'future'
                elif label == 'bad_sqlite':
                    (unit / geo.LEGACY).write_bytes(b'Not SQLite')
                    doc = fixture.manifest(unit)
                else:
                    rel = geo.INDEX if label == 'partial' else geo.LEGACY
                    (unit / rel).unlink()
                    doc['files'].pop(rel)
                (unit / 'map-set.json').write_text(json.dumps(doc), encoding='utf-8')
                self.reject(unit, reason)

    def test_paired_map_needs_the_sqlite_tables_used_by_tiles_and_nearby_search(self):
        # An empty poi table is fine. A missing table breaks searches across installed maps.
        geo.verify(self.good, install.check_map(self.good))
        for label, sql, reason in [
                ('no_poi', 'DROP TABLE poi', 'Unreadable national.sqlite'),
                ('no_rowid', 'DROP TABLE poi; CREATE TABLE poi(cls,name,lon,lat,'
                             'PRIMARY KEY(name,lon,lat)) WITHOUT ROWID', 'Unreadable national.sqlite'),
                ('empty_blob', "UPDATE feat SET geom=x''", 'feature geometry'),
                ('bad_length', "UPDATE feat SET geom=x'0102030405'", 'feature geometry')]:
            with self.subTest(case=label):
                unit = shutil.copytree(self.good, self.root / label)
                with closing(sqlite3.connect(unit / geo.LEGACY)) as db, db:
                    db.executescript(sql)
                fixture.manifest(unit)
                self.reject(unit, reason)

    def stage(self, unit):
        work = api._work_for(self.lib)
        staged = work / 'unpack-map' / install.DATA_NAME
        shutil.copytree(unit, staged)
        install.stage_switch(api._pending_file(self.settings), staged, self.lib, kind='map')
        (self.settings / 'setup.json').write_text(json.dumps({'work': str(work)}), encoding='utf-8')

    def test_bad_pair_on_startup_keeps_the_maps_and_registry(self):
        # A bad update must leave both installed maps and the raw registry byte-for-byte unchanged.
        shutil.copyfile(self.other / geo.BLOCKS, self.good / geo.BLOCKS)
        doc = install.map_set(self.good)
        doc['files'][geo.BLOCKS] = (self.good / geo.BLOCKS).stat().st_size
        (self.good / 'map-set.json').write_text(json.dumps(doc), encoding='utf-8')
        rewrite(self.other, lambda block: large_record(block, 2 * 1024**2))
        fixture.manifest(self.other)
        for unit, reason in ((self.good, 'checksum mismatch'), (self.other, 'Oversized inflated')):
            with self.subTest(reason=reason):
                self.stage(unit)
                lib, note = api.startup(self.settings)
                self.assertEqual(lib, self.lib)
                self.assertIn(reason, note['error'])
                self.assertEqual(snapshot(self.lib), self.before)
                self.assertFalse(api._pending_file(self.settings).exists())
                shutil.rmtree(api._work_for(self.lib))

    def test_find_after_live_update_and_restart(self):
        import os
        import subprocess
        import sys
        import server

        def place(name, detail, lat, lon, paired=False):
            city = ('Harbor', lat, lon) if paired else None
            unit = fixture.build(Path(tempfile.mkdtemp(dir=self.root)), name, paired=paired, place=city)
            with closing(sqlite3.connect(unit / 'derived/geo/places.sqlite')) as db, db:
                db.executescript("CREATE TABLE place(id INTEGER PRIMARY KEY,name,kind,detail,lat,lon,rank,source);"
                                 "CREATE VIRTUAL TABLE place_fts USING fts5(name,detail,content='place',content_rowid='id');")
                db.execute("INSERT INTO place VALUES (1,'Harbor','town',?,?,?,4,'fixture')", (detail, lat, lon))
                db.execute("INSERT INTO place_fts(place_fts) VALUES('rebuild')")
            fixture.manifest(unit, name, paired)
            return unit

        def add(name, detail, lat, lon, paired=False):
            install.add_map(self.lib, name, place(name, detail, lat, lon, paired))

        near = (39.16, -75.52)
        add('DE', 'Delaware', *near)
        add('RI', 'Old RI', 41.82, -71.41)
        with patch.object(server.lastbook_paths, 'DATA', self.lib), patch.object(server, 'pack_info', return_value=None):
            before = server.places('Harbor', near=near)
            self.assertEqual([r['detail'] for r in before], ['Delaware', 'Old RI'])
            # The replacement's city tag in national.sqlite should now outweigh proximity.
            add('RI', 'New RI', 41.82, -71.41, paired=True)
            after = server.places('Harbor', near=near)
            self.assertEqual([r['detail'] for r in after], ['New RI', 'Delaware'])
            self.assertEqual(before[0], after[1])

        # Stage a real replacement for the next desktop launch. No --data or LASTBOOK_DATA.
        map_sets.close_all(self.lib)
        add('RI', 'Old RI', 41.82, -71.41)
        updated = place('RI', 'Replacement', 41.82, -71.41, paired=True)
        self.stage(updated)
        probe = """
import json, os, sys, types
from pathlib import Path
assert 'LASTBOOK_DATA' not in os.environ
sys.path.insert(0, sys.argv[1])
from app import main
settings = Path(sys.argv[2])
sys.argv = ['Lastbook']
main.app_folders = lambda: (settings, settings / 'local')
sys.modules['shell_linux'] = types.SimpleNamespace(claim=lambda *_: True)

def check_library(data):
    # Stop at the boundary before UI and background startup.
    import server
    assert server.lastbook_paths.DATA == data
    print(json.dumps(server.places('Harbor', near=(39.16, -75.52))))
    raise SystemExit(0)

main.open_log = check_library
main.run_setup = lambda: sys.exit('No library selected')
main.main()
"""
        env = {k: v for k, v in os.environ.items() if not k.startswith(('LASTBOOK_', 'SURVIVAL_'))}
        fresh = subprocess.run([sys.executable, '-I', '-B', '-c', probe, str(Path(__file__).resolve().parents[2]),
                                str(self.settings)], capture_output=True, encoding='utf-8', env=env, timeout=30)
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        results = json.loads(fresh.stdout)
        self.assertEqual([r['detail'] for r in results], ['Replacement', 'Delaware'])
        self.assertEqual(results[1], before[0])
        self.assertTrue(json.loads(api._pending_file(self.settings).read_bytes())['switched'])

    def test_valid_zip_replaces_only_ri(self):
        archive = self.root / 'RI.zip'
        members = snapshot(self.other)
        with zipfile.ZipFile(archive, 'w') as package:
            for rel, payload in members.items():
                package.writestr('LastbookData/' + rel, payload)
        stage = install.unpack(archive, self.root / 'staging', sum(map(len, members.values())),
                               download.Control(), lambda *_: None, allowed=install.map_member)
        install.add_map(self.lib, 'RI', stage)
        self.assertEqual(snapshot(install.map_unit(self.lib, 'RI')), members)
        after = snapshot(self.lib)
        for rel, data in self.before.items():
            if '/maps/DE/' in rel:
                self.assertEqual(after[rel], data)
        self.assertEqual(install.map_dirs(self.lib), {'RI', 'DE'})
        self.assertFalse(install.map_member('derived/geo/random.lbix'))
        self.assertFalse(install.map_member('derived/geo/other.lbgeom'))


if __name__ == '__main__':
    unittest.main()
