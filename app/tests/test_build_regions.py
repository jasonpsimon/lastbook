"""Check the offline region asset and rebuild small local GeoJSON fixtures.

  python3 -B -m unittest app.tests.test_build_regions
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / 'tools' / 'build_regions.py'
ASSET = ROOT / 'web' / 'regions.json'


def decode(ring):
    """Return hundredth-degree points from an absolute pair and deltas."""
    points = [tuple(ring[:2])]
    for index in range(2, len(ring), 2):
        x, y = points[-1]
        points.append((x + ring[index], y + ring[index + 1]))
    return points


def feature(properties, ring):
    return {'type': 'Feature', 'properties': properties,
            'geometry': {'type': 'Polygon', 'coordinates': [ring]}}


class BuildRegionsFixture(unittest.TestCase):
    def build(self, countries, regions):
        self.assertTrue(TOOL.is_file(), 'the local GeoJSON generator must exist')
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            for name, features in [('admin0', countries), ('admin1', regions)]:
                (folder / (name + '.json')).write_text(json.dumps(
                    {'type': 'FeatureCollection', 'features': features},
                    ensure_ascii=False), encoding='utf-8')
            command = [sys.executable, '-B', str(TOOL),
                       '--admin0', str(folder / 'admin0.json'),
                       '--admin1', str(folder / 'admin1.json'),
                       '--out', str(folder / 'regions.json')]
            result = subprocess.run(command, capture_output=True, text=True,
                                    encoding='utf-8', check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            first = (folder / 'regions.json').read_bytes()
            subprocess.run(command, check=True, capture_output=True, text=True,
                           encoding='utf-8')
            self.assertEqual(first, (folder / 'regions.json').read_bytes())
            return json.loads(first)

    def test_two_squares_decode_and_share_a_border(self):
        country = feature({'ISO_A2_EH': 'US', 'NAME': 'United States',
                           'CONTINENT': 'North America'},
                          [[0, 0], [2, 0], [2, 1], [0, 1], [0, 0]])
        left = feature({'iso_a2': 'US', 'iso_3166_2': 'US-AA', 'name': 'Álpha'},
                       [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]])
        right = feature({'iso_a2': 'US', 'iso_3166_2': 'US-BB', 'name': 'Beta'},
                        [[1, 0], [2, 0], [2, 1], [1, 1], [1, 0]])
        data = self.build([country], [left, right])
        self.assertEqual(data['countries']['US']['children'], ['US-AA', 'US-BB'])
        for key, x in [('US-AA', 0), ('US-BB', 100)]:
            region = data['regions'][key]
            points = decode(region['shape'][0])
            self.assertEqual(points[0], points[-1])
            self.assertEqual(set(points), {(x, 0), (x + 100, 0),
                                           (x + 100, 100), (x, 100)})
            self.assertEqual(region['box'], [x / 100, 0, x / 100 + 1, 1])
        self.assertEqual(data['regions']['US-AA']['name'], 'Álpha')
        self.assertEqual(data['regions']['US-AA']['neighbors'], ['US-BB'])
        self.assertEqual(data['regions']['US-BB']['neighbors'], ['US-AA'])

    def test_simplified_shared_chain_has_identical_edges_in_both_regions(self):
        shared = [[1, 0], [1.01, 0.25], [0.99, 0.5], [1.15, 0.75],
                  [1.16, 1], [1.14, 1.25], [1, 1.5], [1.01, 1.75], [1, 2]]
        country = feature({'ISO_A2_EH': 'CA', 'NAME': 'Canada', 'CONTINENT': 'North America'},
                          [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]])
        left = feature({'iso_3166_2': 'CA-AA', 'name': 'Left'},
                       [[0, 0]] + shared + [[0, 2], [0, 0]])
        right = feature({'iso_3166_2': 'CA-BB', 'name': 'Right'},
                        [[2, 0], [2, 2]] + shared[::-1] + [[2, 0]])
        data = self.build([country], [left, right])
        seams = []
        for key in ['CA-AA', 'CA-BB']:
            region = data['regions'][key]
            self.assertEqual(region['map_ids'], [key])
            points = decode(region['shape'][0])
            edges = {tuple(sorted((a, b))) for a, b in zip(points, points[1:])
                     if 90 <= a[0] <= 120 and 90 <= b[0] <= 120}
            seams.append(edges)
        self.assertEqual(seams[0], seams[1])
        self.assertGreater(len(seams[0]), 1)
        self.assertLess(len(seams[0]), len(shared) - 1)

    def test_box_rounds_source_extents_outward_without_binary_float_drift(self):
        country = feature({'ISO_A2_EH': 'SV', 'NAME': 'El Salvador',
                           'CONTINENT': 'North America'},
                          [[0.29, -0.291], [1.291, -0.291], [1.291, 1.29],
                           [0.29, 1.29], [0.29, -0.291]])
        data = self.build([country], [])
        self.assertEqual(data['countries']['SV']['box'], [0.29, -0.3, 1.3, 1.29])

    def test_us_territory_ids_are_shared_with_country_aliases(self):
        codes = ['PR', 'GU', 'VI', 'AS', 'MP']
        countries = [feature({'ISO_A2_EH': code, 'NAME': code,
                               'CONTINENT': 'North America'},
                              [[i, 0], [i + 1, 0], [i + 1, 1], [i, 1], [i, 0]])
                     for i, code in enumerate(['US'] + codes)]
        data = self.build(countries, [])
        for code in codes:
            self.assertEqual(data['countries'][code]['map_ids'], [code])
        self.assertEqual(data['regions']['US-PR']['map_ids'], ['PR'])
        self.assertEqual(data['regions']['US-PR']['shape'], data['countries']['PR']['shape'])
        self.assertNotIn('PR', data['regions']['US-PR']['neighbors'])

    def test_a_single_shared_corner_is_not_a_neighbor(self):
        country = feature({'ISO_A2_EH': 'US', 'NAME': 'United States',
                           'CONTINENT': 'North America'},
                          [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]])
        left = feature({'iso_3166_2': 'US-AA', 'name': 'Left'},
                       [[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]])
        right = feature({'iso_3166_2': 'US-BB', 'name': 'Right'},
                        [[1, 1], [2, 1], [2, 2], [1, 2], [1, 1]])
        data = self.build([country], [left, right])
        self.assertEqual(data['regions']['US-AA']['neighbors'], [])
        self.assertEqual(data['regions']['US-BB']['neighbors'], [])


class ShippedRegions(unittest.TestCase):
    def test_schema_and_required_places(self):
        self.assertTrue(ASSET.is_file(), 'the generated offline region asset must exist')
        content = ASSET.read_text(encoding='utf-8')
        self.assertLess(len(content.encode('utf-8')), 1500000)
        for forbidden in ('http', 'https', 'www.'):
            self.assertNotIn(forbidden, content.lower())
        data = json.loads(content)
        self.assertEqual(set(data), {'version', 'source', 'continents', 'countries', 'regions'})
        self.assertEqual(data['version'], 1)
        self.assertIn('Natural Earth', data['source'])
        self.assertIn('public domain', data['source'])
        countries, regions = data['countries'], data['regions']
        self.assertTrue(countries)
        self.assertTrue(regions)
        continent_ids = {continent['id'] for continent in data['continents']}
        self.assertEqual(continent_ids, {'africa', 'asia', 'europe', 'north-america',
                                         'oceania', 'south-america'})
        listed = []
        for continent in data['continents']:
            self.assertEqual(set(continent), {'id', 'name', 'countries'})
            self.assertTrue(continent['name'])
            for key in continent['countries']:
                self.assertEqual(countries[key]['continent'], continent['id'])
                listed.append(key)
        self.assertEqual(sorted(listed), sorted(countries))
        all_places = set(countries) | set(regions)
        for collection, is_country in [(countries, True), (regions, False)]:
            for key, place in collection.items():
                with self.subTest(place=key):
                    shared = {'name', 'map_ids', 'shape', 'box', 'neighbors'}
                    self.assertEqual(set(place), shared | (
                        {'continent', 'children'} if is_country else {'country'}))
                    self.assertRegex(key, r'^[A-Z]{2}$' if is_country else r'^[A-Z]{2}-[A-Z0-9]+$')
                    self.assertIsInstance(place['name'], str)
                    self.assertTrue(place['name'])
                    self.assertIsInstance(place['map_ids'], list)
                    self.assertTrue(place['map_ids'])
                    for map_id in place['map_ids']:
                        self.assertIsInstance(map_id, str)
                        self.assertTrue(map_id)
                    box = place['box']
                    self.assertEqual(len(box), 4)
                    self.assertTrue(all(isinstance(value, (int, float)) for value in box))
                    self.assertLessEqual(-180, box[0])
                    self.assertLessEqual(box[0], box[2])
                    self.assertLessEqual(box[2], 180)
                    self.assertLessEqual(-90, box[1])
                    self.assertLessEqual(box[1], box[3])
                    self.assertLessEqual(box[3], 90)
                    self.assertTrue(place['shape'])
                    for ring in place['shape']:
                        self.assertGreaterEqual(len(ring), 8)
                        self.assertEqual(len(ring) % 2, 0)
                        self.assertTrue(all(type(value) is int for value in ring))
                        points = decode(ring)
                        self.assertEqual(points[0], points[-1])
                        self.assertGreaterEqual(len(set(points)), 3)
                        self.assertTrue(all(-18000 <= x <= 18000 and -9000 <= y <= 9000
                                            for x, y in points))
                    self.assertEqual(place['neighbors'], sorted(set(place['neighbors'])))
                    self.assertNotIn(key, place['neighbors'])
                    self.assertTrue(set(place['neighbors']) <= all_places)
                    if is_country:
                        self.assertIn(place['continent'], continent_ids)
                        prefix = 'eu-' if place['continent'] == 'europe' else ''
                        self.assertEqual(place['map_ids'], [key if key in
                                         {'PR', 'GU', 'VI', 'AS', 'MP'} else prefix + key.lower()])
                        self.assertEqual(place['children'], sorted(set(place['children'])))
                        if place['children']:
                            self.assertIn(key, {'US', 'CA', 'MX', 'BR'})
                        for child in place['children']:
                            self.assertEqual(regions[child]['country'], key)
                        for neighbor in place['neighbors']:
                            self.assertIn(key, countries[neighbor]['neighbors'])
                    else:
                        self.assertEqual(place['map_ids'], [key[3:] if key.startswith('US-') else key])
                        self.assertIn(key, countries[place['country']]['children'])
                        for neighbor in place['neighbors']:
                            if neighbor in regions:
                                self.assertIn(key, regions[neighbor]['neighbors'])
        states = countries['US']['children']
        self.assertEqual(len(set(states) - {'US-PR'}), 51)
        self.assertIn('US-DC', states)
        self.assertIn('US-PR', states)
        self.assertIn('PR', countries)
        self.assertEqual(regions['US-PR']['shape'], countries['PR']['shape'])
        for key in states:
            self.assertEqual(regions[key]['map_ids'], [key[3:]])
        self.assertEqual(len(countries['CA']['children']), 13)
        self.assertEqual(len(countries['MX']['children']), 32)
        self.assertEqual(len(countries['BR']['children']), 27)
        self.assertEqual(set(regions['US-KS']['neighbors']),
                         {'US-MO', 'US-NE', 'US-OK', 'US-CO'})
        self.assertNotIn('US-TX', regions['US-KS']['neighbors'])
        self.assertTrue({'MX-CHH', 'MX-COA', 'MX-NLE', 'MX-TAM'}
                        <= set(regions['US-TX']['neighbors']))
        self.assertEqual(countries['SV']['continent'], 'north-america')
        self.assertEqual(countries['TH']['continent'], 'asia')
        self.assertEqual(countries['SV']['map_ids'], ['sv'])
        self.assertEqual(countries['TH']['map_ids'], ['th'])
        self.assertEqual(countries['FR']['map_ids'], ['eu-fr'])
        self.assertEqual(countries['NO']['map_ids'], ['eu-no'])
        self.assertEqual(countries['XK']['map_ids'], ['eu-xk'])
        north_america = next(continent for continent in data['continents']
                             if continent['id'] == 'north-america')
        self.assertEqual(north_america['countries'][:10],
                         ['US', 'CA', 'MX', 'GT', 'BZ', 'SV', 'HN', 'NI', 'CR', 'PA'])


if __name__ == '__main__':
    unittest.main()
