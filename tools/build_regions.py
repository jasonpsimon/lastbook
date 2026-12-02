#!/usr/bin/env python3
"""Build the offline world region outlines from local Natural Earth GeoJSON.

  python3 tools/build_regions.py --admin0 countries.geojson --admin1 states.geojson --out web/regions.json

Reads Natural Earth 1:10m admin 0 countries and admin 1 states/provinces, both
public domain. Writes simplified country and region rings, boxes, map ids and
land neighbors as UTF-8 JSON. Reads local files only; Python 3.11+ stdlib only.

Shared boundary chains are simplified once, in either direction, with their
junctions fixed. This keeps adjacent outlines together after rounding. Neighbors
come from unsimplified vertices snapped to 0.00001 degrees, not display rings.
Two shared vertices are required, so a single corner is not a land border.
Tiny rings that collapse at hundredth-degree precision are omitted. If a place
would disappear entirely, its outward-rounded box supplies a small outline.

Only ISO-coded places are included, with XK for Kosovo. Natural Earth's extra
non-ISO disputed units are skipped, as is Mexico's unnamed MX-X01~ unit. Features
with the same country ISO code are combined rather than overwriting one another.
Puerto Rico remains country PR and is also US-PR, in addition to the 50 states
and DC. Both Puerto Rico entries share manifest id PR. GU, VI, AS and MP also
use their upper-case territory ids. European country map ids use eu-; other
whole-country ids are proposals.
Non-US subdivision map ids keep their upper-case ISO 3166-2 spelling.
"""
import argparse
from collections import defaultdict
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from itertools import combinations
import json
from pathlib import Path
import re

SCALE = 100000
TOLERANCE = 0.02 * SCALE
MAX_BYTES = 1500000
CONTINENTS = ('Africa', 'Asia', 'Europe', 'North America', 'Oceania', 'South America')
NORTH_AMERICA_FIRST = ('US', 'CA', 'MX', 'GT', 'BZ', 'SV', 'HN', 'NI', 'CR', 'PA')
WITH_CHILDREN = {'US', 'CA', 'MX', 'BR'}
COUNTRY_FIXES = {'France': 'FR', 'Norway': 'NO', 'Kosovo': 'XK'}


def continent_id(name):
    return name.lower().replace(' ', '-')


def read_features(path):
    return json.loads(path.read_text(encoding='utf-8'))['features']


def geometry_rings(geometry):
    if geometry['type'] == 'Polygon':
        return geometry['coordinates']
    if geometry['type'] == 'MultiPolygon':
        return [ring for polygon in geometry['coordinates'] for ring in polygon]
    raise ValueError('Expected Polygon or MultiPolygon')


def snapped_ring(ring):
    points = []
    for x, y, *_ in ring:
        point = (round(x * SCALE), round(y * SCALE))
        if not points or points[-1] != point:
            points.append(point)
    if points and points[0] == points[-1]:
        points.pop()
    if len(set(points)) < 3:
        return []
    # Canonical rotation also makes isolated closed rings independent of start.
    start = min(range(len(points)), key=points.__getitem__)
    points = points[start:] + points[:start]
    reverse = [points[0]] + list(reversed(points[1:]))
    return min(points, reverse)


def bounding_box(rings):
    points = [point for ring in rings for point in ring]
    west = min(point[0] for point in points)
    south = min(point[1] for point in points)
    east = max(point[0] for point in points)
    north = max(point[1] for point in points)
    # Multiplying a binary float such as 0.29 by 100 can drift below 29.
    return [float(Decimal(str(value)).quantize(Decimal('0.01'), rounding=direction))
            for value, direction in [(west, ROUND_FLOOR), (south, ROUND_FLOOR),
                                     (east, ROUND_CEILING), (north, ROUND_CEILING)]]


def map_ids(key, continent=None):
    if key in {'PR', 'GU', 'VI', 'AS', 'MP'}:
        return [key]
    if key.startswith('US-'):
        return [key.split('-', 1)[1]]
    if '-' in key:
        return [key]
    return [('eu-' if continent == 'europe' else '') + key.lower()]


def collect(admin0, admin1):
    grouped = defaultdict(list)
    for feature in admin0:
        props = feature['properties']
        if props.get('CONTINENT') not in CONTINENTS:
            continue
        key = props.get('ISO_A2_EH')
        if not isinstance(key, str) or not re.fullmatch(r'[A-Z]{2}', key):
            key = COUNTRY_FIXES.get(props.get('NAME'))
        if key:
            grouped[key].append(feature)

    countries, regions, raw = {}, {}, {}
    for key, features in sorted(grouped.items()):
        # Main feature supplies the label/continent; all matching outlines stay.
        features.sort(key=lambda f: (-sum(map(len, geometry_rings(f['geometry']))),
                                     f['properties'].get('NAME') or ''))
        props = features[0]['properties']
        name = 'United States' if key == 'US' else props['NAME']
        continent = continent_id(props['CONTINENT'])
        countries[key] = {'name': name, 'continent': continent,
                          'map_ids': map_ids(key, continent), 'children': []}
        raw[key] = [ring for f in features for ring in geometry_rings(f['geometry'])]

    for feature in admin1:
        props = feature['properties']
        key = props.get('iso_3166_2') or ''
        country = key.split('-', 1)[0]
        if (country not in WITH_CHILDREN or country not in countries
                or not re.fullmatch(r'[A-Z]{2}-[A-Z0-9]+', key)):
            continue
        name = props.get('name_en') or props.get('name') or key
        if key not in regions:
            regions[key] = {'name': name, 'country': country, 'map_ids': map_ids(key)}
            countries[country]['children'].append(key)
            raw[key] = []
        raw[key].extend(geometry_rings(feature['geometry']))

    if 'US' in countries and 'PR' in countries:
        regions['US-PR'] = {'name': countries['PR']['name'], 'country': 'US',
                            'map_ids': ['PR']}
        if 'US-PR' not in countries['US']['children']:
            countries['US']['children'].append('US-PR')
        raw['US-PR'] = raw['PR']
    for country in countries.values():
        country['children'].sort()
    return countries, regions, raw


def neighbors(keys, rings):
    """Find land contacts on source geometry, excluding corner-only contacts."""
    owners = defaultdict(set)
    for key in sorted(keys):
        for ring in rings[key]:
            for point in ring:
                owners[point].add(key)
    contacts = defaultdict(int)
    for places in owners.values():
        for pair in combinations(sorted(places), 2):
            contacts[pair] += 1
    result = {key: set() for key in keys}
    for (left, right), count in contacts.items():
        if count >= 2:
            result[left].add(right)
            result[right].add(left)
    return {key: sorted(values) for key, values in result.items()}


def douglas_peucker(points):
    """Simplify an open chain with fixed ends, without recursion depth limits."""
    keep = {0, len(points) - 1}
    pending = [(0, len(points) - 1)]
    threshold = TOLERANCE ** 2
    while pending:
        first, last = pending.pop()
        ax, ay = points[first]
        bx, by = points[last]
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        farthest, distance = None, threshold
        for index in range(first + 1, last):
            x, y = points[index]
            t = max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / length)) if length else 0
            squared = (x - ax - t * dx) ** 2 + (y - ay - t * dy) ** 2
            if squared > distance:
                farthest, distance = index, squared
        if farthest is not None:
            keep.add(farthest)
            pending.extend([(first, farthest), (farthest, last)])
    return [points[index] for index in sorted(keep)]


class OutlineSimplifier:
    def __init__(self, rings):
        adjacent = defaultdict(set)
        for place in rings.values():
            for ring in place:
                for left, right in zip(ring, ring[1:] + ring[:1]):
                    adjacent[left].add(right)
                    adjacent[right].add(left)
        self.junctions = {point for point, other in adjacent.items() if len(other) != 2}
        self.cache = {}

    def chain(self, points):
        key = tuple(points)
        reverse = key[::-1]
        canonical = min(key, reverse)
        if canonical not in self.cache:
            self.cache[canonical] = douglas_peucker(canonical)
        result = self.cache[canonical]
        return result if key == canonical else result[::-1]

    def ring(self, points):
        cuts = [index for index, point in enumerate(points) if point in self.junctions]
        if not cuts:
            cuts = [0]
        if len(cuts) == 1:
            ax, ay = points[cuts[0]]
            farthest = max(range(len(points)),
                           key=lambda i: (points[i][0] - ax) ** 2 + (points[i][1] - ay) ** 2)
            cuts = sorted([cuts[0], farthest])
        extended = points + points
        simplified = []
        for index, first in enumerate(cuts):
            last = cuts[index + 1] if index + 1 < len(cuts) else cuts[0] + len(points)
            simplified.extend(self.chain(extended[first:last + 1])[:-1])
        quantized = []
        for x, y in simplified:
            point = (round(x / (SCALE / 100)), round(y / (SCALE / 100)))
            if not quantized or point != quantized[-1]:
                quantized.append(point)
        if quantized and quantized[0] == quantized[-1]:
            quantized.pop()
        # A small island can simplify to two points. Retain it when its original
        # rounded ring still has area, without introducing a made-up boundary.
        if len(set(quantized)) < 3:
            quantized = []
            for x, y in points:
                point = (round(x / (SCALE / 100)), round(y / (SCALE / 100)))
                if not quantized or point != quantized[-1]:
                    quantized.append(point)
            if quantized and quantized[0] == quantized[-1]:
                quantized.pop()
        area = sum(a[0] * b[1] - b[0] * a[1]
                   for a, b in zip(quantized, quantized[1:] + quantized[:1]))
        if not area:
            return []
        return quantized + quantized[:1]


def encode(points):
    result = list(points[0])
    for previous, current in zip(points, points[1:]):
        result.extend([current[0] - previous[0], current[1] - previous[1]])
    return result


def build(admin0, admin1):
    countries, regions, raw = collect(admin0, admin1)
    rings = {key: sorted(ring for ring in (snapped_ring(r) for r in place) if ring)
             for key, place in raw.items()}
    country_neighbors = neighbors(countries, rings)
    # Whole-country leaves meet subdivisions across international borders too.
    leaves = set(regions) | {key for key, value in countries.items() if not value['children']}
    # PR and US-PR are the same place, not each other's neighbors.
    if 'US-PR' in leaves:
        leaves.discard('PR')
    leaf_neighbors = neighbors(leaves, rings)
    simplifier = OutlineSimplifier(rings)
    for key, place in {**countries, **regions}.items():
        place['box'] = bounding_box(raw[key])
        shapes = [shape for ring in rings[key] if (shape := simplifier.ring(ring))]
        if not shapes:
            w, s, e, n = [round(value * 100) for value in place['box']]
            e, n = max(w + 1, e), max(s + 1, n)
            shapes = [[(w, s), (e, s), (e, n), (w, n), (w, s)]]
        place['shape'] = sorted(encode(shape) for shape in shapes)
        place['neighbors'] = (country_neighbors if key in countries else leaf_neighbors)[key]
    continents = []
    for name in CONTINENTS:
        key = continent_id(name)
        members = sorted((code for code, country in countries.items() if country['continent'] == key),
                         key=lambda code: (countries[code]['name'].casefold(), code))
        if key == 'north-america':
            first = [code for code in NORTH_AMERICA_FIRST if code in members]
            members = first + [code for code in members if code not in first]
        continents.append({'id': key, 'name': name, 'countries': members})
    return {'version': 1,
            'source': 'Natural Earth 1:10m cultural vectors (public domain), simplified',
            'continents': continents, 'countries': countries, 'regions': regions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--admin0', type=Path, required=True)
    parser.add_argument('--admin1', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    result = build(read_features(args.admin0), read_features(args.admin1))
    text = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n'
    size = len(text.encode('utf-8'))
    if size >= MAX_BYTES:
        parser.error('region asset must be smaller than 1.5 MB')
    if re.search(r'http|www\.', text, re.IGNORECASE):
        parser.error('region asset must not contain a web address')
    args.out.write_text(text, encoding='utf-8')
    print(f'{len(result["countries"])} countries, {len(result["regions"])} regions; {size} bytes')


if __name__ == '__main__':
    main()
