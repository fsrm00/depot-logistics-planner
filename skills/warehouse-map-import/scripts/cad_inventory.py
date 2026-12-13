"""Turn a native AutoCAD entity census into the map skill's review inventory."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re


GROUP = re.compile(r'\((\d+) (?:\. )?("(?:[^"\\]|\\.)*"|[^()"]*)\)')
ROW = re.compile(r'\(("HEADER"|"LAYER"|"XREF"|"END") (.*)\)')
ATOM = re.compile(r'"(?:[^"\\]|\\.)*"|[^\s]+')


def digest(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + '\n').encode('utf-8')


def write_json(path, value):
    data = json_bytes(value)
    with path.open('xb') as output:
        output.write(data)


def cad_string(value):
    if value.startswith('"') and value.endswith('"'):
        return re.sub(r'\\(["\\])', r'\1', value[1:-1])
    return value


def point(value):
    values = tuple(float(part) for part in value.split())
    if len(values) not in (2, 3) or not all(map(math.isfinite, values)):
        raise ValueError('invalid CAD point')
    return values


def known_geometry(kind, fields):
    normal = fields.get(210, ['0 0 1'])[0]
    if point(normal) != (0, 0, 1):
        return None
    if kind in ('TEXT', 'MTEXT', 'POINT'):
        return {'type': 'point', 'at': point(fields[10][0])[:2]}
    if kind == 'LINE':
        return {'type': 'line', 'points': [point(fields[code][0])[:2] for code in (10, 11)]}
    if kind != 'LWPOLYLINE':
        return None
    if any(float(n) != 0 for code in (38, 39, 40, 41, 42, 43) for n in fields.get(code, [])):
        return None
    vertices = [point(value)[:2] for value in fields[10]]
    closed = bool(int(fields.get(70, ['0'])[0]) & 1)
    if len(vertices) == 4 and closed:
        xs, ys = map(set, zip(*vertices))
        edges = zip(vertices, vertices[1:] + vertices[:1])
        if len(set(vertices)) == 4 and len(xs) == len(ys) == 2 and all(
            (a[0] == b[0]) != (a[1] == b[1]) for a, b in edges
        ):
            return {'type': 'rect', 'bounds': [min(xs), min(ys), max(xs), max(ys)]}
    return {'type': 'polyline', 'points': vertices, 'closed': closed}


def inventory(source, extract, encoding, filtered):
    entities, layers, references = [], {}, []
    header = end_count = None
    identities = set()
    for line in extract.read_text(encoding=encoding).splitlines():
        if end_count is not None:
            raise ValueError('records found after extraction footer')
        row = ROW.fullmatch(line)
        if row:
            tag, body = row.groups()
            values = list(map(cad_string, ATOM.findall(body)))
            if tag == '"HEADER"':
                header = {'cad_version': values[0], 'insunits_raw': int(values[1])}
            elif tag == '"LAYER"':
                name, flags, color = values
                flags, color = int(flags), int(color)
                layers[name] = dict(on=color >= 0, frozen=bool(flags & 1), locked=bool(flags & 4))
            elif tag == '"XREF"':
                references.append(dict(name=values[0], path=values[1], status='uninspected'))
            else:
                end_count = int(values[0])
            continue
        matches = list(GROUP.finditer(line))
        if '(' + ' '.join(match[0] for match in matches) + ')' != line:
            raise ValueError(f'unsupported extraction record at entity index {len(entities)}')
        fields = defaultdict(list)
        for match in matches:
            fields[int(match[1])].append(cad_string(match[2]))
        kind, handle, layer = [fields[key][0] for key in (0, 5, 8)]
        if handle in identities:
            raise ValueError(f'duplicate CAD handle {handle}')
        identities.add(handle)
        entities.append(dict(
            id=handle, handle=handle, layer=layer, type=kind,
            geometry=known_geometry(kind, fields), text=''.join(fields.get(3, []) + fields.get(1, []))
            if kind in ('TEXT', 'MTEXT') else None,
            cad_groups=[[int(m[1]), cad_string(m[2])] for m in matches],
        ))
    if not filtered and (header is None or end_count != len(entities)):
        raise ValueError('native extraction missing a valid header or footer')
    counts = defaultdict(Counter)
    for entity in entities:
        counts[entity['layer']][entity['type']] += 1
    return dict(
        version='0.1', source=dict(file_name=source.name, sha256=digest(source)),
        capture=dict(space='Model', coverage='filtered' if filtered else 'top_level',
                     extract_sha256=digest(extract), encoding=encoding, **(header or {})),
        layers=[dict(name=name, kinds=dict(counts[name]), **layers.get(name, {}))
                for name in sorted(layers.keys() | counts.keys())],
        entities=sorted(entities, key=lambda item: item['id']), references=references,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--extract', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--encoding', default='utf-8-sig')
    parser.add_argument('--filtered', action='store_true', help='old selected-entity extracts, review only')
    args = parser.parse_args()
    try:
        write_json(args.output, inventory(args.source, args.extract, args.encoding, args.filtered))
    except (OSError, IndexError, KeyError, ValueError) as error:
        parser.exit(2, f'CAD_EXTRACT_INVALID: {error}\n')


if __name__ == '__main__':
    main()
